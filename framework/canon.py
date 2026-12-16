"""Canonical encoding and hashing.

Every node must compute exactly the same hash for the same object, so objects
are serialised as JSON with sorted keys and no whitespace before hashing.
"""
import hashlib
import json


def canonical(obj) -> bytes:
    """Deterministic JSON bytes for an object (sorted keys, compact separators)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_obj(obj) -> str:
    """SHA-256 of the canonical encoding, as a 64-character hex string."""
    return sha256_hex(canonical(obj))


def merkle_root(ids):
    """Binary Merkle root over a list of hex ids (last item duplicated when odd).

    Allows any node to check that a block's transaction list matches the
    root committed in its header.
    """
    if not ids:
        return sha256_hex(b"")
    level = list(ids)
    while len(level) > 1:
        if len(level) % 2 == 1:
            level.append(level[-1])
        level = [sha256_hex((level[i] + level[i + 1]).encode()) for i in range(0, len(level), 2)]
    return level[0]
