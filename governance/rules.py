"""RO3 governance transactions (GOV) for the hybrid — documentation/GOVERNANCE_FRAMEWORK.md.

A GOV transaction is an ordinary signed transaction (framework/model.py) whose
body is {type: "GOV", action, target, issuer, nonce, created} plus, where an
action needs it, `successor` and `approvals`.

* `issuer` signs the whole transaction (checked statelessly, like any transaction).
* `approvals` = {voter id: signature over decision_body(tx, chain_id)} from the
  representative bodies. They are needed only where the framework requires the
  governance quorum (GQ): the regulator's signature plus signers holding more than
  1/2 of the capped voting weight (the same rule as the R2 recovery certificate, D17).

Actions implemented (framework sections 4–9):

| action       | signed by (issuer)         | GQ approvals needed           | effect                                         |
|--------------|----------------------------|-------------------------------|------------------------------------------------|
| ACCREDIT     | regulator                  | no                            | target joins the accredited list; eligible at the next election |
| DEACCREDIT   | regulator                  | yes if target sits on the committee | target leaves the accredited list; a sitting member serves to the end of the epoch |
| WITHDRAW     | the institution (node key) | no                            | as DEACCREDIT, at the institution's request    |
| SUSPEND_SELF | the institution (node key) | no                            | suspended at once (precaution, e.g. key compromise) |
| REINSTATE    | regulator                  | yes                           | suspension lifted; standing set to the eligibility floor; removal count reset |
| SUCCESSOR    | regulator                  | no                            | `successor` issuer may revoke credentials of the `target` issuer |
| REGISTER_ISSUER | regulator               | no                            | new issuer id `target` with key `pubkey`; needs `pop`, a signature by that key (proof of possession). D23 |
| SUSPEND_ISSUER  | regulator               | no (urgent freeze)            | issuer key frozen: its ISSUE/REVOKE rejected; verifiers see a warning. Security test SEC-2, D25 |
| REINSTATE_ISSUER| regulator               | yes                           | lifts the freeze |

REGISTER_ISSUER (D23, P12) adds issuer keys to the chain state; nodes then accept
signatures from them (framework/model.py issuer_registry). Keys can be added, never
replaced: a registration with an existing id is rejected.

KEY_ROTATE is designed (framework section 9) but NOT implemented: every node checks
block and vote signatures against the genesis key list, so rotation needs a
state-dependent key registry throughout the framework. Recorded as future work.

Every rule is deterministic and uses only the state of the parent block, so all
honest nodes accept or reject the same GOV transaction.
"""
from fractions import Fraction

from framework.canon import canonical
from framework.crypto import verify

ACTIONS = {"ACCREDIT", "DEACCREDIT", "WITHDRAW", "SUSPEND_SELF", "REINSTATE", "SUCCESSOR",
           "REGISTER_ISSUER", "SUSPEND_ISSUER", "REINSTATE_ISSUER"}
REGULATOR_ACTIONS = {"ACCREDIT", "DEACCREDIT", "REINSTATE", "SUCCESSOR", "REGISTER_ISSUER",
                     "SUSPEND_ISSUER", "REINSTATE_ISSUER"}
HEX64 = set("0123456789abcdef")
SELF_ACTIONS = {"WITHDRAW", "SUSPEND_SELF"}


def decision_body(tx, chain_id):
    """Bytes the bodies sign to approve a decision. The nonce ties the approval to one
    transaction, so an approval cannot be replayed for a later decision."""
    return canonical({"chain_id": chain_id, "action": tx["action"], "target": tx["target"],
                      "successor": tx.get("successor"), "nonce": tx["nonce"]})


def pop_body(chain_id, target, pubkey, nonce):
    """Bytes the NEW issuer key signs to prove its holder asked for this registration."""
    return canonical({"chain_id": chain_id, "action": "REGISTER_ISSUER", "target": target,
                      "pubkey": pubkey, "nonce": nonce})


def known_issuers(mech, md):
    return set(mech.node.genesis.get("registry", {})) | set(md.get("issuer_keys", {}))


def quorum_ok(mech, approvals, body):
    """GQ: a valid regulator signature AND valid signers with capped weight > 1/2.
    Returns (ok, reason, signers)."""
    if approvals is None:
        approvals = {}
    if not isinstance(approvals, dict):
        return False, "gov_malformed_approvals", []
    signed = sorted(v for v, sg in approvals.items()
                    if v in mech.voter_keys and isinstance(sg, str)
                    and verify(mech.voter_keys[v], body, sg))
    if not any(mech.groups.get(v) == mech.regulator_group for v in signed):
        return False, "gov_no_regulator_approval", signed
    weights = mech.voter_weights()
    if sum((weights.get(v, 0) for v in signed), Fraction(0)) <= Fraction(1, 2):
        return False, "gov_insufficient_weight", signed
    return True, "ok", signed


def check(mech, state, tx):
    """State-dependent validity of a GOV transaction. Returns (ok, reason)."""
    md = state.mech_data
    action, target, issuer = tx.get("action"), tx.get("target"), tx.get("issuer")
    if action not in ACTIONS:
        return False, "gov_unknown_action"
    if not isinstance(target, str):
        return False, "gov_malformed"
    accredited = set(mech.accredited_list(md))
    if action in REGULATOR_ACTIONS and mech.groups.get(issuer) != mech.regulator_group:
        return False, "gov_not_regulator"
    if action in SELF_ACTIONS and issuer != target:
        return False, "gov_not_self"

    if action == "ACCREDIT":
        if target not in mech.node.validators:
            return False, "gov_unknown_node"      # the node key must be registered
        if target in accredited:
            return False, "gov_already_accredited"
        return True, "ok"
    if action in ("DEACCREDIT", "WITHDRAW"):
        if target not in accredited:
            return False, "gov_not_accredited"
        if len(accredited) - 1 < 4:
            return False, "gov_too_few_institutions"   # a BFT committee needs at least 4
        if action == "DEACCREDIT" and target in md["committee"]:
            ok, why, _ = quorum_ok(mech, tx.get("approvals"), decision_body(tx, mech.seed))
            if not ok:
                return False, why
        return True, "ok"
    if action == "SUSPEND_SELF":
        if target not in accredited:
            return False, "gov_not_accredited"
        if target in md["suspended"]:
            return False, "gov_already_suspended"
        live = [m for m in md["committee"] if m not in md["suspended"] and m != target]
        if target in md["committee"] and len(live) < 2 * ((len(md["committee"]) - 1) // 3) + 1:
            return False, "gov_would_break_quorum"
        return True, "ok"
    if action == "REINSTATE":
        if target not in md["suspended"]:
            return False, "gov_not_suspended"
        ok, why, _ = quorum_ok(mech, tx.get("approvals"), decision_body(tx, mech.seed))
        return (ok, why)
    if action == "SUCCESSOR":
        issuers = known_issuers(mech, md)
        succ = tx.get("successor")
        if target not in issuers or succ not in issuers or succ == target:
            return False, "gov_bad_successor"
        return True, "ok"
    if action in ("SUSPEND_ISSUER", "REINSTATE_ISSUER"):
        if target not in known_issuers(mech, md):
            return False, "gov_unknown_issuer"
        frozen = target in md.get("issuer_suspended", {})
        if action == "SUSPEND_ISSUER":
            return (False, "gov_already_suspended") if frozen else (True, "ok")
        if not frozen:
            return False, "gov_not_suspended"
        ok, why, _ = quorum_ok(mech, tx.get("approvals"), decision_body(tx, mech.seed))
        return ok, why
    if action == "REGISTER_ISSUER":
        g = mech.node.genesis
        taken = known_issuers(mech, md) | set(mech.node.validators) | set(g.get("voters", {}))
        if target in taken:
            return False, "gov_issuer_exists"
        if not (target.startswith("INST-") and 6 <= len(target) <= 40):
            return False, "gov_bad_issuer_id"
        pub = tx.get("pubkey")
        if not (isinstance(pub, str) and len(pub) == 64 and set(pub) <= HEX64):
            return False, "gov_bad_pubkey"
        pop = tx.get("pop")
        if not (isinstance(pop, str) and
                verify(pub, pop_body(mech.seed, target, pub, tx["nonce"]), pop)):
            return False, "gov_bad_pop"
        return True, "ok"
    return False, "gov_unknown_action"


def apply(mech, state, tx, height):
    """Apply a GOV transaction already accepted by check(). Every effect is recorded in
    md["governance"] so the audit tool and the service report can read it."""
    md = state.mech_data
    action, target = tx["action"], tx["target"]
    if "accredited" not in md:          # created on the first change; genesis list otherwise
        md["accredited"] = sorted(mech.accredited)
    if action == "ACCREDIT":
        md["accredited"] = sorted(set(md["accredited"]) | {target})
        md["standing"].setdefault(target, mech.init_standing)
    elif action in ("DEACCREDIT", "WITHDRAW"):
        md["accredited"] = sorted(set(md["accredited"]) - {target})
        md.setdefault("exited", {})[target] = {"height": height, "how": action}
    elif action == "SUSPEND_SELF":
        md["suspended"][target] = {"height": height, "reason": "self_suspended"}
    elif action == "REINSTATE":
        md["suspended"].pop(target, None)
        md["standing"][target] = mech.min_standing
        md.get("recovery_removals", {}).pop(target, None)
    elif action == "SUCCESSOR":
        md.setdefault("successors", {})[target] = tx["successor"]
    elif action == "REGISTER_ISSUER":
        md.setdefault("issuer_keys", {})[target] = tx["pubkey"]
    elif action == "SUSPEND_ISSUER":
        md.setdefault("issuer_suspended", {})[target] = {"height": height}
    elif action == "REINSTATE_ISSUER":
        md["issuer_suspended"].pop(target, None)
    entry = {"height": height, "action": action, "target": target, "by": tx["issuer"],
             "tx": tx["id"]}
    if tx.get("approvals"):
        entry["approved_by"] = sorted(tx["approvals"])
    if tx.get("successor"):
        entry["successor"] = tx["successor"]
    md.setdefault("governance", []).append(entry)
