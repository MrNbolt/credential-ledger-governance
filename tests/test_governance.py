"""Unit tests for the RO3 governance transactions, codes and salted hash (no network)."""
import unittest
from types import SimpleNamespace

from credential_verification.salted_hash import matches, new_salt, salted_doc_hash
from framework.canon import hash_obj
from framework.crypto import KeyPair
from framework.model import check_tx_stateless, make_tx
from framework.state import State
from framework.model import issuer_registry
from governance.rules import pop_body
from governance.txbuild import gov_tx, issue_tx, revoke_tx
from mechanisms.hybrid import Mechanism

SEED = "gtest"
GROUPS = {"voter-students-1": "students", "voter-students-2": "students",
          "voter-students-3": "students", "voter-employers-1": "employers",
          "voter-employers-2": "employers", "voter-regulator-1": "regulator"}


def key(name):
    return KeyPair.from_seed_text(f"{SEED}/{name}")


def setup(n=10, accredited=9, params=None):
    names = [f"node-{i:02d}" for i in range(1, n + 1)]
    insts = ["INST-01", "INST-02", "INST-03"]
    genesis = {"chain_id": "test", "voter_groups": GROUPS, "accredited": names[:accredited],
               "voters": {v: key(v).pub_hex for v in GROUPS},
               "registry": {i: key(i).pub_hex for i in insts}}
    node = SimpleNamespace(validators={x: key(x).pub_hex for x in names}, genesis=genesis,
                           name="node-01", keys=key("node-01"))
    mech = Mechanism(node, params or {})
    state = State()
    mech.init_genesis_state(state)
    registry = {**genesis["registry"], **node.validators, **genesis["voters"]}
    return mech, state, registry


def gq_keys(*voters):
    return {v: key(v) for v in voters}


class Nonce:
    n = 0

    @classmethod
    def next(cls):
        cls.n += 1
        return cls.n


def gtx(action, target, signer, approvers=(), successor=None, nonce=None):
    return gov_tx(action, target, signer, key(signer), "test", nonce or Nonce.next(), created=1.0,
                  successor=successor, approver_keys=gq_keys(*approvers) if approvers else None)


def submit(state, registry, tx, height=5):
    ok, why = check_tx_stateless(tx, registry)
    if not ok:
        return ok, why
    return state.apply_tx(tx, height)


REG = "voter-regulator-1"
GQ = (REG, "voter-employers-1", "voter-employers-2")   # regulator 1/3 + employers 1/3 = 2/3


class TestGovernanceTransactions(unittest.TestCase):
    def test_accredit_by_regulator_makes_node_eligible(self):
        m, st, reg = setup()
        self.assertNotIn("node-10", m.rank(st.mech_data))
        ok, why = submit(st, reg, gtx("ACCREDIT", "node-10", REG))
        self.assertEqual((ok, why), (True, "ok"))
        md = st.mech_data
        self.assertIn("node-10", m.accredited_list(md))
        self.assertEqual(md["standing"]["node-10"], 50)
        self.assertIn("node-10", m.rank(md))
        self.assertEqual(md["governance"][-1]["action"], "ACCREDIT")

    def test_accredit_rejections(self):
        m, st, reg = setup()
        self.assertEqual(submit(st, reg, gtx("ACCREDIT", "node-10", "voter-students-1")),
                         (False, "gov_not_regulator"))
        self.assertEqual(submit(st, reg, gtx("ACCREDIT", "node-99", REG)),
                         (False, "gov_unknown_node"))
        self.assertEqual(submit(st, reg, gtx("ACCREDIT", "node-02", REG)),
                         (False, "gov_already_accredited"))
        self.assertEqual(submit(st, reg, gtx("KEY_ROTATE", "node-02", REG)),
                         (False, "gov_unknown_action"))

    def test_deaccredit_sitting_member_needs_quorum(self):
        m, st, reg = setup()
        member = st.mech_data["committee"][0]
        self.assertEqual(submit(st, reg, gtx("DEACCREDIT", member, REG)),
                         (False, "gov_no_regulator_approval"))
        self.assertEqual(submit(st, reg, gtx("DEACCREDIT", member, REG, approvers=(REG,))),
                         (False, "gov_insufficient_weight"))
        # employers alone (no regulator approval) are not enough either
        self.assertEqual(submit(st, reg, gtx("DEACCREDIT", member, REG,
                                             approvers=GQ[1:])),
                         (False, "gov_no_regulator_approval"))
        ok, why = submit(st, reg, gtx("DEACCREDIT", member, REG, approvers=GQ))
        self.assertTrue(ok, why)
        md = st.mech_data
        self.assertIn(member, md["committee"])            # serves to the end of the epoch
        self.assertNotIn(member, m.elect(md))             # not elected again
        self.assertEqual(md["governance"][-1]["approved_by"], sorted(GQ))

    def test_deaccredit_non_member_by_regulator_alone(self):
        m, st, reg = setup()
        outsider = [i for i in m.accredited_list(st.mech_data)
                    if i not in st.mech_data["committee"]][0]
        self.assertEqual(submit(st, reg, gtx("DEACCREDIT", outsider, REG)), (True, "ok"))
        self.assertNotIn(outsider, m.rank(st.mech_data))

    def test_withdraw_only_by_the_institution(self):
        m, st, reg = setup()
        self.assertEqual(submit(st, reg, gtx("WITHDRAW", "node-05", "node-04")),
                         (False, "gov_not_self"))
        self.assertEqual(submit(st, reg, gtx("WITHDRAW", "node-05", "node-05")), (True, "ok"))
        self.assertEqual(st.mech_data["exited"]["node-05"]["how"], "WITHDRAW")

    def test_never_fewer_than_four_institutions(self):
        m, st, reg = setup(n=4, accredited=4)
        self.assertEqual(submit(st, reg, gtx("WITHDRAW", "node-04", "node-04")),
                         (False, "gov_too_few_institutions"))

    def test_suspend_self_takes_effect_at_once(self):
        m, st, reg = setup()
        member = st.mech_data["committee"][0]
        self.assertEqual(submit(st, reg, gtx("SUSPEND_SELF", member, member)), (True, "ok"))
        m._set_members(st.mech_data)
        self.assertNotIn(member, m.replicas)
        self.assertEqual(st.mech_data["suspended"][member]["reason"], "self_suspended")

    def test_suspend_self_cannot_break_the_commit_quorum(self):
        m, st, reg = setup(accredited=10)
        c = st.mech_data["committee"]           # K = 7: f = 2, quorum 5
        for x in c[:2]:
            self.assertTrue(submit(st, reg, gtx("SUSPEND_SELF", x, x))[0])
        self.assertEqual(submit(st, reg, gtx("SUSPEND_SELF", c[2], c[2])),
                         (False, "gov_would_break_quorum"))

    def test_reinstate_needs_quorum_and_resets_to_floor(self):
        m, st, reg = setup()
        md = st.mech_data
        md["suspended"]["node-03"] = {"height": 2, "reason": "double_sign:p"}
        md["standing"]["node-03"] = 0
        md["recovery_removals"] = {"node-03": 1}
        self.assertEqual(submit(st, reg, gtx("REINSTATE", "node-03", REG, approvers=(REG,))),
                         (False, "gov_insufficient_weight"))
        self.assertEqual(submit(st, reg, gtx("REINSTATE", "node-03", REG, approvers=GQ)),
                         (True, "ok"))
        self.assertNotIn("node-03", md["suspended"])
        self.assertEqual(md["standing"]["node-03"], 20)
        self.assertNotIn("node-03", md["recovery_removals"])
        self.assertEqual(submit(st, reg, gtx("REINSTATE", "node-03", REG, approvers=GQ)),
                         (False, "gov_not_suspended"))

    def test_approvals_cannot_be_replayed_for_another_decision(self):
        m, st, reg = setup()
        md = st.mech_data
        md["suspended"]["node-03"] = {"height": 2, "reason": "double_sign:p"}
        good = gtx("REINSTATE", "node-03", REG, approvers=GQ, nonce=1001)
        # same approvals copied into a new transaction with a different nonce
        body = {k: v for k, v in good.items() if k not in ("id", "sig")}
        body["nonce"] = 1002
        forged = make_tx(body, key(REG))
        self.assertEqual(submit(st, reg, forged), (False, "gov_no_regulator_approval"))
        # and into a different target
        body = {k: v for k, v in good.items() if k not in ("id", "sig")}
        body["target"] = "node-04"
        md["suspended"]["node-04"] = {"height": 2, "reason": "double_sign:p"}
        self.assertEqual(submit(st, reg, make_tx(body, key(REG))),
                         (False, "gov_no_regulator_approval"))

    def test_successor_custodian_may_revoke(self):
        m, st, reg = setup()
        ok, _ = submit(st, reg, issue_tx("C1", "ab" * 32, "INST-01", key("INST-01"), 1, "degree"))
        self.assertTrue(ok)
        self.assertEqual(submit(st, reg, revoke_tx("C1", "INST-02", key("INST-02"), 2, "other")),
                         (False, "unauthorized_revoke"))
        self.assertEqual(submit(st, reg, gtx("SUCCESSOR", "INST-01", REG, successor="INST-02")),
                         (True, "ok"))
        self.assertEqual(submit(st, reg, revoke_tx("C1", "INST-03", key("INST-03"), 3, "other")),
                         (False, "unauthorized_revoke"))
        self.assertEqual(submit(st, reg, revoke_tx("C1", "INST-02", key("INST-02"), 4,
                                                   "error_corrected")), (True, "ok"))
        cred = st.credentials["C1"]
        self.assertEqual((cred["status"], cred["revoke_reason"], cred["revoked_by"]),
                         ("revoked", "error_corrected", "INST-02"))
        self.assertEqual(cred["ctype"], "degree")

    def test_gov_rejected_by_mechanisms_without_governance(self):
        _, _, reg = setup()
        plain = State()
        tx = gtx("ACCREDIT", "node-10", REG)
        self.assertTrue(check_tx_stateless(tx, reg)[0])
        self.assertEqual(plain.check_tx(tx), (False, "governance_unsupported"))


def reg_issuer_tx(target, new_key, signer=REG, pop_key=None, nonce=None):
    nonce = nonce or Nonce.next()
    pop = (pop_key or new_key).sign(pop_body("test", target, new_key.pub_hex, nonce))
    return gov_tx("REGISTER_ISSUER", target, signer, key(signer), "test", nonce, created=1.0,
                  extra={"pubkey": new_key.pub_hex, "pop": pop})


def submit_live(state, registry, tx, height=5):
    """Like submit(), but with the keys registered on the chain (as nodes do)."""
    ok, why = check_tx_stateless(tx, issuer_registry(registry, state))
    return (ok, why) if not ok else state.apply_tx(tx, height)


class TestIssuerRegistration(unittest.TestCase):
    def test_registered_issuer_can_issue_and_revoke(self):
        m, st, reg = setup()
        new = key("INST-21")
        tx = issue_tx("N1", "ab" * 32, "INST-21", new, 1, "degree")
        self.assertEqual(submit_live(st, reg, tx), (False, "unknown_issuer"))
        self.assertEqual(submit_live(st, reg, reg_issuer_tx("INST-21", new)), (True, "ok"))
        self.assertEqual(st.mech_data["issuer_keys"]["INST-21"], new.pub_hex)
        self.assertEqual(submit_live(st, reg, tx), (True, "ok"))
        self.assertEqual(submit_live(st, reg, revoke_tx("N1", "INST-21", new, 2, "other")),
                         (True, "ok"))

    def test_registration_rules(self):
        m, st, reg = setup()
        new = key("INST-22")
        self.assertEqual(submit_live(st, reg, reg_issuer_tx("INST-22", new, signer="voter-students-1")),
                         (False, "gov_not_regulator"))
        self.assertEqual(submit_live(st, reg, reg_issuer_tx("INST-22", new, pop_key=key("x"))),
                         (False, "gov_bad_pop"))
        self.assertEqual(submit_live(st, reg, reg_issuer_tx("INST-01", new)),
                         (False, "gov_issuer_exists"))          # genesis key cannot be replaced
        self.assertEqual(submit_live(st, reg, reg_issuer_tx("node-03", new)),
                         (False, "gov_issuer_exists"))          # no clash with node names
        self.assertEqual(submit_live(st, reg, reg_issuer_tx("INST-22", new)), (True, "ok"))
        self.assertEqual(submit_live(st, reg, reg_issuer_tx("INST-22", key("INST-23"))),
                         (False, "gov_issuer_exists"))          # registered key cannot be replaced

    def test_genesis_keys_take_precedence(self):
        _, st, reg = setup()
        st.mech_data["issuer_keys"] = {"INST-01": key("attacker").pub_hex}   # forged state entry
        self.assertEqual(issuer_registry(reg, st)["INST-01"], key("INST-01").pub_hex)


class TestCodesAndPrivacy(unittest.TestCase):
    def test_bad_codes_rejected_statelessly(self):
        _, _, reg = setup()
        self.assertEqual(check_tx_stateless(
            issue_tx("C2", "cd" * 32, "INST-01", key("INST-01"), 5, "diploma-x"), reg),
            (False, "bad_type_code"))
        self.assertEqual(check_tx_stateless(
            revoke_tx("C2", "INST-01", key("INST-01"), 6, "because"), reg),
            (False, "bad_reason_code"))

    def test_uncoded_transactions_keep_the_old_record(self):
        # transactions without codes (all earlier runs) produce exactly the old record
        _, st, reg = setup()
        body = {"type": "ISSUE", "cred_id": "C3", "doc_hash": "ef" * 32, "issuer": "INST-01",
                "nonce": 7, "created": 1.0}
        self.assertEqual(submit(st, reg, make_tx(body, key("INST-01"))), (True, "ok"))
        self.assertEqual(set(st.credentials["C3"]), {"hash", "issuer", "status", "height"})

    def test_salted_hash(self):
        doc = {"name": "Synthetic Student", "degree": "BSc", "year": 2026}
        salt = new_salt()
        h = salted_doc_hash(doc, salt)
        self.assertTrue(matches(doc, salt, h))
        self.assertFalse(matches(doc, new_salt(), h))                  # wrong salt
        self.assertFalse(matches({**doc, "year": 2025}, salt, h))        # altered document
        self.assertNotEqual(h, hash_obj(doc))                            # differs from plain hash
        self.assertFalse(matches(doc, "zz", h))                          # malformed salt


if __name__ == "__main__":
    unittest.main()
