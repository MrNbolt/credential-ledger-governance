"""Salted document hash (GOVERNANCE_FRAMEWORK section 8, privacy).

A plain SHA-256 of a document made from a common template can sometimes be found
by hashing likely contents (a guessing attack). The issuer therefore hashes the
document together with a random 16-byte salt, puts only the hash on the chain,
and gives the salt to the student with the document. Only someone holding both
the document and the salt can check it against the chain, so the student decides
who can verify. Deleting the document and the salt off-chain leaves an on-chain
hash that can no longer be linked to anyone (a design argument, not legal advice).

The chain itself is unchanged: `doc_hash` is still a 64-hex-character SHA-256.
"""
import hashlib
import hmac
import secrets

from framework.canon import canonical


def new_salt() -> str:
    return secrets.token_hex(16)


def salted_doc_hash(document: dict, salt_hex: str) -> str:
    salt = bytes.fromhex(salt_hex)
    if len(salt) != 16:
        raise ValueError("salt must be 16 bytes (32 hex characters)")
    return hashlib.sha256(salt + canonical(document)).hexdigest()


def matches(document: dict, salt_hex: str, onchain_hash: str) -> bool:
    """True if the presented document and salt produce the on-chain hash."""
    try:
        return hmac.compare_digest(salted_doc_hash(document, salt_hex), onchain_hash)
    except ValueError:
        return False
