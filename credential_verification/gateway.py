"""Verification platform gateway: HTTP API + one web page in front of the hybrid network.

Standard library only (http.server, sqlite3, asyncio); approved stack D20, D24.

The gateway is NOT a consensus participant and is not trusted for verification
results: every answer about a credential comes from a node's chain state, and the
node's reply is returned and logged verbatim. The gateway does three things:
1. keeps off-chain data (synthetic students, documents, salts, history) — store.py;
2. builds and signs transactions for the roles it serves (regulator console and
   institution accounts, lab key custody — see store.py);
3. forwards them to the nodes and reports when they are final.

Roles (bearer tokens; only token hashes are stored):
  regulator    register institutions (on-chain REGISTER_ISSUER), issue verifier tokens
  institution  register students (off-chain), issue and revoke its own credentials,
               read the verification history of its own credentials
  verifier     verify (verification is also open without a token, logged as "public")

File credentials (added for the demonstration, D27): the institution uploads the
actual document (e.g. a PDF). The gateway records the file's SHA-256 inside the
credential document, so the salted hash on the chain covers both the record and
the exact file bytes. A verifier uploads the file and the proof (cred_id, document,
salt); the gateway puts the hash of the UPLOADED file into the document before
hashing, so a changed file gives a different on-chain lookup and the node answers
hash_mismatch. The file itself never reaches a node.

Run (after the nodes are up):
  python -m credential_verification.gateway --nodes node-01=127.0.0.1:9101,... \
         --genesis RUN/config/genesis.json --key_seed run-seed-1 --data RUN/gateway
The regulator token is written to DATA/regulator_token.txt (not printed).
"""
import argparse
import asyncio
import base64
import copy
import hashlib
import json
import os
import re
import secrets
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from client.loadgen import NodeConn
from framework.canon import canonical
from framework.crypto import KeyPair
from framework.model import CREDENTIAL_TYPES, REVOKE_REASONS
from governance.txbuild import gov_tx, issue_tx, lab_key, revoke_tx
from governance.rules import pop_body

from .salted_hash import new_salt, salted_doc_hash
from .store import Store

HERE = os.path.dirname(os.path.abspath(__file__))
REGULATOR = "voter-regulator-1"
FINAL_WAIT_S = 20
FILE_MAX = 8 * 1024 * 1024                 # largest uploaded document (bytes)
FILE_PATHS = ("/api/credentials/file", "/api/verify/file")
BODY_MAX, FILE_BODY_MAX = 256 * 1024, 12 * 1024 * 1024   # base64 adds about a third


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status, self.message = status, message


class Chain:
    """Requests to the nodes, with failover, from a background asyncio loop."""

    def __init__(self, nodes):
        self.loop = asyncio.new_event_loop()
        threading.Thread(target=self.loop.run_forever, daemon=True).start()
        self.conns = [NodeConn(n, h, int(p)) for n, (h, p) in nodes.items()]
        # separate connections for the read-only network panel, so that a stopped node
        # cannot delay the requests above
        self.panel = [NodeConn(n, h, int(p)) for n, (h, p) in nodes.items()]

    def probe(self, msg, timeout=1.5):
        """Send one read-only request to every node at once; None for a node that does
        not answer."""
        async def one(c):
            try:
                return c.name, await c.request(msg, timeout=timeout)
            except OSError:
                return c.name, None
        async def go():
            return dict(await asyncio.gather(*(one(c) for c in self.panel)))
        return asyncio.run_coroutine_threadsafe(go(), self.loop).result(timeout + 15)

    def request(self, msg, timeout=10):
        async def go():
            last = None
            for c in self.conns:
                try:
                    return await c.request(msg, timeout=timeout)
                except OSError as e:
                    last = e
            raise ApiError(HTTPStatus.SERVICE_UNAVAILABLE, f"no node reachable: {last}")
        return asyncio.run_coroutine_threadsafe(go(), self.loop).result(timeout + 30)

    def submit(self, tx):
        rep = self.request({"t": "submit", "tx": tx})
        if not rep.get("ok"):
            raise ApiError(HTTPStatus.UNPROCESSABLE_ENTITY, f"rejected by {rep.get('node')}: "
                                                            f"{rep.get('reason')}")
        return rep

    def wait_final(self, tx_id, wait=FINAL_WAIT_S):
        end = time.time() + wait
        while time.time() < end:
            st = self.request({"t": "txstatus", "id": tx_id})
            if st.get("final"):
                return st
            time.sleep(0.3)
        return st


class Gateway:
    def __init__(self, nodes, genesis, key_seed, data_dir, db_path=None):
        os.makedirs(data_dir, exist_ok=True)
        self.data_dir = data_dir
        db_path = db_path or os.path.join(data_dir, "platform.sqlite3")
        os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
        self.store = Store(db_path)
        self.chain = Chain(nodes)
        self.genesis = genesis
        self.chain_id = genesis["chain_id"]
        self.regulator_key = lab_key(key_seed, REGULATOR)      # regulator console (lab)
        self.nonce = int(time.time() * 1000)
        self.nonce_lock = threading.Lock()
        tok_file = os.path.join(data_dir, "regulator_token.txt")
        if not os.path.exists(tok_file):
            tok = secrets.token_urlsafe(24)
            self.store.add_token(tok, "regulator", REGULATOR)
            fd = os.open(tok_file, os.O_WRONLY | os.O_CREAT, 0o600)
            with os.fdopen(fd, "w") as f:
                f.write(tok)

    def next_nonce(self):
        with self.nonce_lock:
            self.nonce += 1
            return f"gw-{self.nonce}"

    # ------------------------------------------------------------ helpers
    @staticmethod
    def need(who, *roles):
        if who is None or who["role"] not in roles:
            raise ApiError(HTTPStatus.FORBIDDEN if who else HTTPStatus.UNAUTHORIZED,
                           f"requires role: {' or '.join(roles)}")

    def inst_key(self, issuer_id):
        row = self.store.one("SELECT seed_secret FROM institutions WHERE issuer_id = ?",
                             (issuer_id,))
        return KeyPair.from_seed_text(row["seed_secret"])

    def next_issuer_id(self):
        taken = set(self.genesis.get("registry", {})) | {
            r["issuer_id"] for r in self.store.all("SELECT issuer_id FROM institutions")}
        n = 1
        while f"INST-{n:02d}" in taken:
            n += 1
        return f"INST-{n:02d}"

    # ------------------------------------------------------------ actions
    def register_institution(self, who, body):
        """Workflow 1: the regulator registers an institution; its new key is put on the
        chain with REGISTER_ISSUER (proof of possession included)."""
        self.need(who, "regulator")
        name = str(body.get("name", "")).strip()
        if not 2 <= len(name) <= 100:
            raise ApiError(HTTPStatus.BAD_REQUEST, "name: 2-100 characters")
        issuer_id, secret = self.next_issuer_id(), secrets.token_hex(32)
        key = KeyPair.from_seed_text(secret)
        nonce = self.next_nonce()
        pop = key.sign(pop_body(self.chain_id, issuer_id, key.pub_hex, nonce))
        tx = gov_tx("REGISTER_ISSUER", issuer_id, REGULATOR, self.regulator_key, self.chain_id,
                    nonce, extra={"pubkey": key.pub_hex, "pop": pop})
        self.chain.submit(tx)
        self.store.execute("INSERT INTO institutions VALUES (?,?,?,?,?,?)",
                           (issuer_id, name, key.pub_hex, secret, tx["id"], time.time()))
        token = secrets.token_urlsafe(24)
        self.store.add_token(token, "institution", issuer_id)
        st = self.chain.wait_final(tx["id"])
        return {"issuer_id": issuer_id, "name": name, "token": token, "register_tx": tx["id"],
                "final": bool(st.get("final")), "height": st.get("height")}

    def create_verifier(self, who, body):
        self.need(who, "regulator")
        label = re.sub(r"[^\w .-]", "", str(body.get("label", "verifier")))[:60] or "verifier"
        token = secrets.token_urlsafe(24)
        self.store.add_token(token, "verifier", label)
        return {"label": label, "token": token}

    def add_student(self, who, body):
        """Synthetic student record, off-chain only."""
        self.need(who, "institution")
        vals = [str(body.get(k, "")).strip() for k in ("full_name", "birth_date", "programme")]
        if not all(vals) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", vals[1]):
            raise ApiError(HTTPStatus.BAD_REQUEST, "full_name, birth_date (YYYY-MM-DD), programme")
        sid = f"STU-{secrets.token_hex(5)}"
        self.store.execute("INSERT INTO students VALUES (?,?,?,?,?,?)",
                           (sid, who["subject"], *vals, time.time()))
        return {"student_id": sid}

    def issue(self, who, body, file_info=None):
        """Workflows 2–5: build the document, salt and hash it, sign ISSUE, submit, wait.
        With file_info, the document also records the uploaded file's name, size and SHA-256."""
        self.need(who, "institution")
        issuer = who["subject"]
        stu = self.store.one("SELECT * FROM students WHERE student_id = ? AND issuer_id = ?",
                             (body.get("student_id"), issuer))
        if stu is None:
            raise ApiError(HTTPStatus.NOT_FOUND, "student not found for this institution")
        ctype = body.get("ctype")
        if ctype not in CREDENTIAL_TYPES:
            raise ApiError(HTTPStatus.BAD_REQUEST, f"ctype must be one of {sorted(CREDENTIAL_TYPES)}")
        inst = self.store.one("SELECT name FROM institutions WHERE issuer_id = ?", (issuer,))
        document = {"issuer_id": issuer, "issuer_name": inst["name"], "type": ctype,
                    "title": str(body.get("title", "")).strip()[:200],
                    "award_date": str(body.get("award_date", "")).strip()[:10],
                    "grade": str(body.get("grade", "")).strip()[:40],
                    "holder": {"full_name": stu["full_name"], "birth_date": stu["birth_date"],
                               "programme": stu["programme"]}}
        if not document["title"]:
            raise ApiError(HTTPStatus.BAD_REQUEST, "title required")
        if file_info:
            document["file"] = file_info
        doc_json = canonical(document).decode()
        dup = self.store.one("SELECT cred_id FROM credentials WHERE issuer_id=? AND student_id=? "
                             "AND ctype=? AND document=?", (issuer, stu["student_id"], ctype, doc_json))
        if dup:
            raise ApiError(HTTPStatus.CONFLICT, f"duplicate: already issued as {dup['cred_id']}")
        cred_id = f"CRED-{issuer}-{secrets.token_hex(6)}"
        salt = new_salt()
        doc_hash = salted_doc_hash(document, salt)
        tx = issue_tx(cred_id, doc_hash, issuer, self.inst_key(issuer), self.next_nonce(), ctype,
                      chain=self.chain_id)
        self.chain.submit(tx)
        self.store.execute("INSERT INTO credentials VALUES (?,?,?,?,?,?,?,?,?,?)",
                           (cred_id, issuer, stu["student_id"], ctype, doc_json, salt, doc_hash,
                            tx["id"], None, time.time()))
        st = self.chain.wait_final(tx["id"])
        # the "credential package" handed to the student: document + salt + id
        return {"cred_id": cred_id, "doc_hash": doc_hash, "issue_tx": tx["id"],
                "final": bool(st.get("final")), "height": st.get("height"),
                "package": {"cred_id": cred_id, "document": document, "salt": salt}}

    @staticmethod
    def decode_file(body, key="file_b64"):
        try:
            data = base64.b64decode(str(body.get(key, "")), validate=True)
        except ValueError:
            raise ApiError(HTTPStatus.BAD_REQUEST, f"{key}: base64 file content required")
        if not 0 < len(data) <= FILE_MAX:
            raise ApiError(HTTPStatus.BAD_REQUEST, f"file must be 1 byte to {FILE_MAX // 2**20} MB")
        return data

    def issue_file(self, who, body):
        """Issue a credential for an uploaded document file (D27)."""
        self.need(who, "institution")
        data = self.decode_file(body)
        name = re.sub(r"[^\w .()-]", "_", str(body.get("file_name", "document")))[:120] or "document"
        info = {"name": name, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
        out = self.issue(who, body, info)
        files = os.path.join(self.data_dir, "files")      # off-chain copy kept by the issuer
        os.makedirs(files, exist_ok=True)
        with open(os.path.join(files, f"{out['cred_id']}__{name}"), "wb") as f:
            f.write(data)
        out["file"] = info
        return out

    def revoke(self, who, cred_id, body):
        """Workflow 8."""
        self.need(who, "institution")
        row = self.store.one("SELECT * FROM credentials WHERE cred_id = ?", (cred_id,))
        if row is None or row["issuer_id"] != who["subject"]:
            raise ApiError(HTTPStatus.NOT_FOUND, "credential not found for this institution")
        reason = body.get("reason")
        if reason not in REVOKE_REASONS:
            raise ApiError(HTTPStatus.BAD_REQUEST, f"reason must be one of {sorted(REVOKE_REASONS)}")
        tx = revoke_tx(cred_id, row["issuer_id"], self.inst_key(row["issuer_id"]),
                       self.next_nonce(), reason, chain=self.chain_id)
        self.chain.submit(tx)
        self.store.execute("UPDATE credentials SET revoke_tx = ? WHERE cred_id = ?", (tx["id"], cred_id))
        st = self.chain.wait_final(tx["id"])
        return {"cred_id": cred_id, "revoke_tx": tx["id"], "final": bool(st.get("final")),
                "height": st.get("height")}

    def verify(self, who, body):
        """Workflows 6, 7, 9, 10: recompute the salted hash from what the verifier holds
        and ask a node. The gateway's own database is NOT consulted for the answer."""
        try:
            cred_id, document, salt = body["cred_id"], body["document"], body["salt"]
        except (KeyError, TypeError):
            raise ApiError(HTTPStatus.BAD_REQUEST, "package needs cred_id, document (object), "
                                                   "salt (32 hex characters)")
        return self._verify(who, cred_id, document, salt)

    def verify_file(self, who, body):
        """Verify an uploaded document file against its proof (D27). The SHA-256 of the
        UPLOADED file replaces the one recorded in the proof before the salted hash is
        computed, so only the exact issued file can match the chain."""
        proof = body.get("proof")
        if not isinstance(proof, dict) or not isinstance(proof.get("document"), dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "proof file must contain cred_id, document, salt")
        if not isinstance(proof["document"].get("file"), dict):
            raise ApiError(HTTPStatus.BAD_REQUEST, "this proof is for a credential without a file: "
                                                   "use the package (JSON) verification")
        data = self.decode_file(body)
        sha = hashlib.sha256(data).hexdigest()
        document = copy.deepcopy(proof["document"])
        document["file"]["sha256"], document["file"]["bytes"] = sha, len(data)
        out = self._verify(who, proof.get("cred_id"), document, proof.get("salt"))
        out["uploaded_file_sha256"] = sha
        out["file_matches_proof"] = sha == proof["document"]["file"].get("sha256")
        return out

    def _verify(self, who, cred_id, document, salt):
        verifier = who["subject"] if who else "public"
        try:
            doc_hash = salted_doc_hash(document, salt)
        except (KeyError, TypeError, ValueError, AttributeError):
            raise ApiError(HTTPStatus.BAD_REQUEST, "package needs cred_id, document (object), "
                                                   "salt (32 hex characters)")
        reply = self.chain.request({"t": "query", "cred_id": str(cred_id), "doc_hash": doc_hash})
        result = reply["result"]
        if result in ("valid", "revoked") and not reply.get("final"):
            result = "not_final"
        self.store.log_verification(str(cred_id), verifier, result, reply)
        return {"result": result, "cred_id": cred_id, "computed_hash": doc_hash,
                "node_reply": reply}

    def history(self, who, cred_id):
        self.need(who, "institution", "regulator")
        row = self.store.one("SELECT issuer_id FROM credentials WHERE cred_id = ?", (cred_id,))
        if who["role"] == "institution" and (row is None or row["issuer_id"] != who["subject"]):
            raise ApiError(HTTPStatus.NOT_FOUND, "credential not found for this institution")
        return {"cred_id": cred_id, "verifications": [
            {k: v for k, v in r.items() if k != "chain_reply"} for r in self.store.all(
                "SELECT * FROM verifications WHERE cred_id = ? ORDER BY id", (cred_id,))]}

    def my_credentials(self, who):
        self.need(who, "institution")
        return {"credentials": self.store.all(
            "SELECT cred_id, student_id, ctype, doc_hash, issue_tx, revoke_tx, created "
            "FROM credentials WHERE issuer_id = ? ORDER BY created", (who["subject"],))}

    def network(self):
        """Read-only view of the network for the demonstration panel (D27): every node's
        status, the committee as one node sees it, and that node's newest blocks."""
        status = self.chain.probe({"t": "status"})
        nodes = []
        for name in sorted(status):
            r = status[name]
            nodes.append({"name": name, "online": r is not None,
                          **({k: r.get(k) for k in ("height", "final_height", "peers", "mempool",
                                                    "final_tx")} if r else {})})
        info, recent = None, None
        online = [n["name"] for n in nodes if n["online"]]
        if online:
            src = online[0]
            conn = next(c for c in self.chain.panel if c.name == src)
            async def ask():
                i = await conn.request({"t": "hybrid_info"}, timeout=2)
                b = await conn.request({"t": "recent", "n": 8}, timeout=2)
                return i, b
            try:
                info, recent = asyncio.run_coroutine_threadsafe(ask(), self.chain.loop).result(20)
            except Exception:      # the panel shows what it has; a failing node is not an error
                pass
        return {"time": time.time(), "nodes": nodes, "source": online[0] if online else None,
                "committee": (info or {}).get("committee"), "view": (info or {}).get("view"),
                "suspended": (info or {}).get("suspended"),
                "accredited": (info or {}).get("accredited"),
                "blocks": (recent or {}).get("blocks", [])}

    def health(self):
        st = self.chain.request({"t": "status"})
        return {k: st.get(k) for k in ("node", "height", "final_height", "mempool", "peers",
                                       "version") if k in st}


def make_handler(gw):
    routes = [
        ("POST", r"/api/institutions", lambda w, b, m: gw.register_institution(w, b)),
        ("POST", r"/api/verifiers", lambda w, b, m: gw.create_verifier(w, b)),
        ("POST", r"/api/students", lambda w, b, m: gw.add_student(w, b)),
        ("POST", r"/api/credentials", lambda w, b, m: gw.issue(w, b)),
        ("POST", r"/api/credentials/file", lambda w, b, m: gw.issue_file(w, b)),
        ("GET", r"/api/credentials", lambda w, b, m: gw.my_credentials(w)),
        ("POST", r"/api/credentials/([\w-]+)/revoke", lambda w, b, m: gw.revoke(w, m[0], b)),
        ("GET", r"/api/credentials/([\w-]+)/history", lambda w, b, m: gw.history(w, m[0])),
        ("POST", r"/api/verify", lambda w, b, m: gw.verify(w, b)),
        ("POST", r"/api/verify/file", lambda w, b, m: gw.verify_file(w, b)),
        ("GET", r"/api/network", lambda w, b, m: gw.network()),
        ("GET", r"/api/health", lambda w, b, m: gw.health()),
    ]

    class Handler(BaseHTTPRequestHandler):
        server_version = "edu-gateway/1"

        def log_message(self, fmt, *args):      # one line per request, no bodies or tokens
            with open(os.path.join(gw_log_dir, "access.log"), "a") as f:
                f.write(f"{time.strftime('%H:%M:%S')} {self.command} {self.path.split('?')[0]} "
                        f"{args[1] if len(args) > 1 else ''}\n")

        def send(self, status, obj, ctype="application/json"):
            data = obj if isinstance(obj, bytes) else json.dumps(obj, indent=1).encode()
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(data)

        def handle_any(self, method):
            path = self.path.split("?")[0]
            if method == "GET" and path in ("/", "/index.html"):
                with open(os.path.join(HERE, "web", "index.html"), "rb") as f:
                    return self.send(200, f.read(), "text/html; charset=utf-8")
            auth = self.headers.get("Authorization", "")
            who = gw.store.who(auth[7:].strip()) if auth.startswith("Bearer ") else None
            body = {}
            if method == "POST":
                n = int(self.headers.get("Content-Length") or 0)
                if n > (FILE_BODY_MAX if path in FILE_PATHS else BODY_MAX):
                    return self.send(413, {"error": "request too large"})
                try:
                    body = json.loads(self.rfile.read(n) or b"{}")
                    assert isinstance(body, dict)
                except (ValueError, AssertionError):
                    return self.send(400, {"error": "body must be a JSON object"})
            for m, pattern, fn in routes:
                match = re.fullmatch(pattern, path)
                if m == method and match:
                    try:
                        return self.send(200, fn(who, body, match.groups()))
                    except ApiError as e:
                        return self.send(e.status, {"error": e.message})
            self.send(404, {"error": "no such endpoint"})

        def do_GET(self):
            self.handle_any("GET")

        def do_POST(self):
            self.handle_any("POST")

    return Handler


gw_log_dir = "."


def main():
    global gw_log_dir
    ap = argparse.ArgumentParser()
    ap.add_argument("--nodes", required=True, help="node-01=host:port,...")
    ap.add_argument("--genesis", required=True)
    ap.add_argument("--key_seed", required=True, help="lab key seed of the run (regulator key)")
    ap.add_argument("--data", required=True)
    ap.add_argument("--db", default=None, help="SQLite file (default DATA/platform.sqlite3); in "
                    "Docker on Windows keep it in a named volume, not a bind-mounted folder")
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    nodes = {n: tuple(hp.rsplit(":", 1)) for n, hp in (x.split("=") for x in a.nodes.split(","))}
    with open(a.genesis) as f:
        genesis = json.load(f)
    gw = Gateway(nodes, genesis, a.key_seed, a.data, a.db)
    gw_log_dir = a.data
    srv = ThreadingHTTPServer((a.bind, a.port), make_handler(gw))
    print(f"gateway on http://{a.bind}:{a.port}  data={a.data}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
