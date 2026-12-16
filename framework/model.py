"""Transactions and blocks.

Transaction (credential operations, signed by the issuing institution):
    body = {type, cred_id, doc_hash, issuer, nonce, created}
    id   = SHA-256(canonical(body))
    sig  = Ed25519 signature over the id, by the institution key registered
           for `issuer` in the genesis file.

What is stored on-chain: only the credential id, the SHA-256 hash of the
off-chain credential document, the issuer id and the operation. No personal
data is stored on-chain.

Block:
    header = {height, prev, merkle, time, proposer, mech}
    id     = SHA-256(canonical(header))
`mech` holds consensus-specific fields (e.g. PoW nonce and target).
"""
from collections import ChainMap

from .canon import hash_obj, merkle_root
from .crypto import verify

TX_TYPES = {
    # type: required body fields
    "ISSUE": ("cred_id", "doc_hash", "issuer", "nonce", "created"),
    "REVOKE": ("cred_id", "issuer", "nonce", "created"),
    # governance vote by a stakeholder (DPoS-style); `issuer` = the voter's id
    "VOTE": ("candidates", "issuer", "nonce", "created"),
    # RO3 governance action (documentation/GOVERNANCE_FRAMEWORK.md, D19). `issuer` = the
    # signer (regulator's voter key, or the institution's node key for WITHDRAW and
    # SUSPEND_SELF); `approvals` (optional) = the bodies' signatures for actions that need
    # the governance quorum. The rules are applied by the mechanism (governance/rules.py);
    # mechanisms without governance reject GOV transactions.
    "GOV": ("action", "target", "issuer", "nonce", "created"),
}

# Optional codes (GOVERNANCE_FRAMEWORK section 8). Absent in all earlier runs; when present
# they must be one of these values. They carry no personal data.
CREDENTIAL_TYPES = {"degree", "transcript", "certificate", "other"}
REVOKE_REASONS = {"error_corrected", "misconduct", "withdrawn_by_student", "other"}


def tx_body(tx: dict) -> dict:
    return {k: v for k, v in tx.items() if k not in ("id", "sig")}


def make_tx(body: dict, keypair) -> dict:
    """Create a signed transaction (used by the dataset generator)."""
    tx_id = hash_obj(body)
    tx = dict(body)
    tx["id"] = tx_id
    tx["sig"] = keypair.sign(tx_id.encode())
    return tx


def issuer_registry(registry, state):
    """Keys a transaction signer may use: the genesis registry plus issuer keys
    registered on the chain with GOV REGISTER_ISSUER (D23). Genesis entries win, so a
    registration can never replace an existing key."""
    keys = state.mech_data.get("issuer_keys") if state is not None else None
    return ChainMap(registry, keys) if keys else registry


def check_tx_stateless(tx: dict, registry: dict, chain_id=None):
    """Checks that do not depend on chain state.

    `chain` (optional body field, added after security test SEC-1): a transaction that
    names a chain is valid only on that chain, so it cannot be replayed on another
    network. Transactions without it (the experiment workloads) remain replayable;
    this is recorded in the vulnerability register (V1).

    Returns (ok, reason). Reasons are recorded in the logs and used to
    compute rejection statistics.
    """
    if not isinstance(tx, dict):
        return False, "malformed"
    ttype = tx.get("type")
    if ttype not in TX_TYPES:
        return False, "unknown_type"
    for field in TX_TYPES[ttype]:
        if field not in tx:
            return False, "missing_field"
    if "id" not in tx or "sig" not in tx:
        return False, "missing_field"
    if hash_obj(tx_body(tx)) != tx["id"]:
        # body altered after signing (tampered transaction)
        return False, "bad_id"
    if "chain" in tx and chain_id is not None and tx["chain"] != chain_id:
        return False, "wrong_chain"
    if ttype == "ISSUE" and "ctype" in tx and tx["ctype"] not in CREDENTIAL_TYPES:
        return False, "bad_type_code"
    if ttype == "REVOKE" and "reason" in tx and tx["reason"] not in REVOKE_REASONS:
        return False, "bad_reason_code"
    issuer = tx["issuer"]
    if issuer not in registry:
        return False, "unknown_issuer"
    if not verify(registry[issuer], tx["id"].encode(), tx["sig"]):
        return False, "bad_signature"
    return True, "ok"


def make_header(height, prev, txs, time_, proposer, mech):
    return {
        "height": height,
        "prev": prev,
        "merkle": merkle_root([t["id"] for t in txs]),
        "time": round(time_, 6),
        "proposer": proposer,
        "mech": mech,
    }


def make_block(header: dict, txs: list) -> dict:
    return {"id": hash_obj(header), "header": header, "txs": txs}


def check_block_structure(block: dict):
    """Structural checks shared by all mechanisms."""
    try:
        header = block["header"]
        txs = block["txs"]
    except (KeyError, TypeError):
        return False, "malformed"
    if hash_obj(header) != block.get("id"):
        return False, "bad_block_id"
    if merkle_root([t.get("id", "") for t in txs]) != header.get("merkle"):
        return False, "bad_merkle"
    ids = [t.get("id") for t in txs]
    if len(ids) != len(set(ids)):
        return False, "duplicate_tx_in_block"
    return True, "ok"
