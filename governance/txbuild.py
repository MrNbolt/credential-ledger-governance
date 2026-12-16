"""Build signed GOV transactions and coded credential transactions (client side).

Laboratory keys are derived from the run's key seed exactly as the nodes and the
R2 monitor derive them (framework/crypto.py, `KeyPair.from_seed_text`). A deployment
would load each body's key from its own custody instead (GOVERNANCE_FRAMEWORK 9).
"""
import time

from framework.crypto import KeyPair
from framework.model import make_tx

from .rules import decision_body


def lab_key(key_seed, name):
    return KeyPair.from_seed_text(f"{key_seed}/{name}")


def gov_tx(action, target, signer_id, signer_key, chain_id, nonce, created=None,
           successor=None, approver_keys=None, extra=None):
    """A GOV transaction signed by `signer_id`; `approver_keys` = {voter id: KeyPair}
    adds the bodies' approvals for actions that need the governance quorum."""
    body = {"type": "GOV", "action": action, "target": target, "issuer": signer_id,
            "nonce": nonce, "created": round(time.time() if created is None else created, 6)}
    if successor is not None:
        body["successor"] = successor
    body.update(extra or {})            # e.g. REGISTER_ISSUER: pubkey and pop
    body["chain"] = chain_id            # governance actions are always bound to one network
    if approver_keys:
        msg = decision_body(body, chain_id)
        body["approvals"] = {v: k.sign(msg) for v, k in sorted(approver_keys.items())}
    return make_tx(body, signer_key)


def revoke_tx(cred_id, issuer_id, issuer_key, nonce, reason, created=None, chain=None):
    """REVOKE with a reason code (framework/model.py REVOKE_REASONS)."""
    body = {"type": "REVOKE", "cred_id": cred_id, "issuer": issuer_id, "nonce": nonce,
            "created": round(time.time() if created is None else created, 6), "reason": reason}
    if chain:
        body["chain"] = chain           # binds the transaction to one network (SEC-1)
    return make_tx(body, issuer_key)


def issue_tx(cred_id, doc_hash, issuer_id, issuer_key, nonce, ctype, created=None, chain=None):
    """ISSUE with a credential type code (framework/model.py CREDENTIAL_TYPES)."""
    body = {"type": "ISSUE", "cred_id": cred_id, "doc_hash": doc_hash, "issuer": issuer_id,
            "nonce": nonce, "created": round(time.time() if created is None else created, 6),
            "ctype": ctype}
    if chain:
        body["chain"] = chain
    return make_tx(body, issuer_key)
