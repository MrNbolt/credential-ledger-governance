"""Off-chain storage for the verification platform (SQLite, Python standard library).

What is stored where (GOVERNANCE_FRAMEWORK section 8; P12 requirement 3):

ON THE CHAIN (every node, immutable)        OFF THE CHAIN (this database, one per gateway)
- credential id                              - synthetic student records (name, date of birth, programme)
- salted SHA-256 of the document             - the full credential document (JSON) and its salt
- issuer id, block height                    - which student a credential belongs to
- status (active / revoked) + reason code    - institution accounts and API-token hashes
- registered issuer public keys              - verification history (who checked what, result)

No name, date of birth or document content is ever sent to a node. Deleting the
document and salt here leaves an on-chain hash that cannot be linked to the person.

Institution signing keys: in this laboratory platform the gateway holds each
institution's key (simulated custody). The key is never returned by the API or
shown in the page. A deployment would keep keys with each institution (for
example in an HSM) and send only signed transactions (GOVERNANCE_FRAMEWORK 9).
"""
import hashlib
import json
import sqlite3
import threading
import time

SCHEMA = """
CREATE TABLE IF NOT EXISTS institutions (
    issuer_id   TEXT PRIMARY KEY,           -- on-chain issuer id, e.g. INST-21
    name        TEXT NOT NULL,
    pubkey      TEXT NOT NULL,
    seed_secret TEXT NOT NULL,              -- lab key custody (never returned by the API)
    register_tx TEXT,                       -- REGISTER_ISSUER transaction id
    created     REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS students (
    student_id  TEXT PRIMARY KEY,
    issuer_id   TEXT NOT NULL REFERENCES institutions(issuer_id),
    full_name   TEXT NOT NULL,              -- synthetic identities only
    birth_date  TEXT NOT NULL,
    programme   TEXT NOT NULL,
    created     REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS credentials (
    cred_id     TEXT PRIMARY KEY,
    issuer_id   TEXT NOT NULL REFERENCES institutions(issuer_id),
    student_id  TEXT NOT NULL REFERENCES students(student_id),
    ctype       TEXT NOT NULL,
    document    TEXT NOT NULL,              -- canonical JSON of the credential document
    salt        TEXT NOT NULL,
    doc_hash    TEXT NOT NULL,              -- salted SHA-256, the value on the chain
    issue_tx    TEXT NOT NULL,
    revoke_tx   TEXT,
    created     REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_credential_per_award
    ON credentials(issuer_id, student_id, ctype, document);
CREATE TABLE IF NOT EXISTS tokens (
    token_hash  TEXT PRIMARY KEY,           -- SHA-256 of the bearer token; the token is not kept
    role        TEXT NOT NULL CHECK (role IN ('regulator', 'institution', 'verifier')),
    subject     TEXT NOT NULL,              -- issuer id for institutions, a label otherwise
    created     REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS verifications (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    cred_id     TEXT NOT NULL,
    verifier    TEXT NOT NULL,
    result      TEXT NOT NULL,              -- valid / revoked / hash_mismatch / unknown / not_final
    chain_reply TEXT NOT NULL,              -- the node's reply (JSON), kept as evidence
    ts          REAL NOT NULL
);
"""


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys = ON")
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()

    def execute(self, sql, args=()):
        with self.lock, self.db:
            return self.db.execute(sql, args)

    def one(self, sql, args=()):
        with self.lock:
            r = self.db.execute(sql, args).fetchone()
        return dict(r) if r else None

    def all(self, sql, args=()):
        with self.lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    # tokens
    def add_token(self, token, role, subject):
        self.execute("INSERT INTO tokens VALUES (?,?,?,?)",
                     (token_hash(token), role, subject, time.time()))

    def who(self, token):
        return self.one("SELECT role, subject FROM tokens WHERE token_hash = ?",
                        (token_hash(token),)) if token else None

    def log_verification(self, cred_id, verifier, result, reply):
        self.execute("INSERT INTO verifications (cred_id, verifier, result, chain_reply, ts) "
                     "VALUES (?,?,?,?,?)", (cred_id, verifier, result, json.dumps(reply), time.time()))
