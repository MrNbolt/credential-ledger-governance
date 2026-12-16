"""Ledger state: the credential registry derived from the chain.

The state after a block is computed by applying that block's transactions in
order to the state of its parent. Every honest node that holds the same chain
therefore computes the same state, and `state_hash()` lets us check this.
"""
import copy

from .canon import hash_obj

# Reasons a transaction cannot be applied *now* but might become valid later
# (for example a REVOKE that arrives before its ISSUE has been included).
TEMPORARY_REASONS = {"revoke_unknown"}


class State:
    def __init__(self, balances=None):
        self.credentials = {}   # cred_id -> {"hash", "issuer", "status", "height"}
        self.applied = set()    # ids of transactions already in the chain
        self.balances = dict(balances or {})  # experimental coin / stake, used by stake mechanisms
        self.mech_data = {}     # mechanism-specific state (e.g. DPoS votes), part of the state hash
        # rules object for GOV transactions, set by a mechanism that supports governance
        # (the hybrid). It is code, not data, so it is not part of the state hash.
        self.gov_rules = None

    def copy(self) -> "State":
        s = State()
        s.credentials = copy.deepcopy(self.credentials)
        s.applied = set(self.applied)
        s.balances = dict(self.balances)
        s.mech_data = copy.deepcopy(self.mech_data)
        s.gov_rules = self.gov_rules
        return s

    def check_tx(self, tx: dict):
        """State-dependent validity. Returns (ok, reason). Does not modify state."""
        if tx["id"] in self.applied:
            return False, "duplicate_tx"
        if tx["type"] == "VOTE":
            if not isinstance(tx["candidates"], list):
                return False, "malformed_vote"
            if self.balances.get(f"stake:{tx['issuer']}", 0) <= 0 and \
                    tx["issuer"] not in self.mech_data.get("voters", {}):
                return False, "voter_without_weight"
            return True, "ok"
        if tx["type"] == "GOV":
            if self.gov_rules is None:
                return False, "governance_unsupported"
            return self.gov_rules.check_gov_tx(self, tx)
        if tx["issuer"] in self.mech_data.get("issuer_suspended", {}):
            return False, "issuer_suspended"          # SEC-2 mitigation (SUSPEND_ISSUER)
        cred = self.credentials.get(tx["cred_id"])
        if tx["type"] == "ISSUE":
            if cred is not None:
                return False, ("duplicate_credential" if cred["hash"] == tx["doc_hash"]
                               else "conflicting_issue")
            return True, "ok"
        if tx["type"] == "REVOKE":
            if cred is None:
                return False, "revoke_unknown"
            # after withdrawal or de-accreditation the regulator may name a successor
            # custodian that revokes for the old issuer (GOVERNANCE_FRAMEWORK 8, SUCCESSOR)
            successor = self.mech_data.get("successors", {}).get(cred["issuer"])
            if tx["issuer"] not in (cred["issuer"], successor):
                return False, "unauthorized_revoke"
            if cred["status"] == "revoked":
                return False, "already_revoked"
            return True, "ok"
        return False, "unknown_type"

    def apply_tx(self, tx: dict, height: int):
        ok, reason = self.check_tx(tx)
        if not ok:
            return False, reason
        if tx["type"] == "ISSUE":
            self.credentials[tx["cred_id"]] = {
                "hash": tx["doc_hash"], "issuer": tx["issuer"],
                "status": "active", "height": height,
            }
            if "ctype" in tx:      # optional field: older states keep their exact hash
                self.credentials[tx["cred_id"]]["ctype"] = tx["ctype"]
        elif tx["type"] == "REVOKE":
            cred = self.credentials[tx["cred_id"]]
            cred["status"] = "revoked"
            if "reason" in tx:
                cred["revoke_reason"] = tx["reason"]
                cred["revoked_by"] = tx["issuer"]
                cred["revoke_height"] = height
        elif tx["type"] == "GOV":
            self.gov_rules.apply_gov_tx(self, tx, height)
        elif tx["type"] == "VOTE":
            self.mech_data.setdefault("votes", {})[tx["issuer"]] = list(tx["candidates"])
        self.applied.add(tx["id"])
        return True, "ok"

    def credit(self, account: str, amount: int):
        self.balances[account] = self.balances.get(account, 0) + amount

    def state_hash(self) -> str:
        return hash_obj({"credentials": self.credentials,
                         "balances": self.balances, "mech_data": self.mech_data,
                         "applied": sorted(self.applied)})
