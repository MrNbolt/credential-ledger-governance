"""Unit tests for the hybrid's election and accountability rules (no network)."""
import unittest
from fractions import Fraction
from types import SimpleNamespace

from framework.crypto import KeyPair
from mechanisms.hybrid import Mechanism, default_committee_size


def make_mech(n=10, groups=None, params=None, accredited=None):
    names = [f"node-{i:02d}" for i in range(1, n + 1)]
    keys = {x: KeyPair.from_seed_text(f"t/{x}") for x in names}
    groups = groups or {"voter-students-1": "students", "voter-students-2": "students",
                        "voter-students-3": "students", "voter-employers-1": "employers",
                        "voter-employers-2": "employers", "voter-regulator-1": "regulator"}
    genesis = {"chain_id": "test", "voter_groups": groups,
               "accredited": accredited or names}
    node = SimpleNamespace(validators={x: k.pub_hex for x, k in keys.items()},
                           genesis=genesis, name="node-01", keys=keys["node-01"])
    return Mechanism(node, params or {}), keys


class FakeState:
    def __init__(self):
        self.mech_data = {}


class TestHybridRules(unittest.TestCase):
    def test_committee_size_rule(self):
        self.assertEqual([default_committee_size(n) for n in (4, 10, 20)], [4, 7, 13])

    def test_group_weight_cap(self):
        # 100 student councils vs 1 regulator: each group still totals exactly 1/3
        groups = {f"s{i}": "students" for i in range(100)}
        groups.update({"e1": "employers", "r1": "regulator"})
        m, _ = make_mech(groups=groups)
        w = m.voter_weights()
        totals = {}
        for v, g in groups.items():
            totals[g] = totals.get(g, 0) + w[v]
        self.assertEqual(set(totals.values()), {Fraction(1, 3)})

    def test_single_group_cannot_choose_committee(self):
        # every student council votes only for node-08..10; the other groups vote for 01..07
        groups = {f"s{i}": "students" for i in range(10)}
        groups.update({"e1": "employers", "r1": "regulator"})
        m, _ = make_mech(groups=groups)
        st = FakeState()
        m.init_genesis_state(st)
        md = st.mech_data
        md["votes"] = {**{f"s{i}": ["node-08", "node-09", "node-10"] for i in range(10)},
                       "e1": [f"node-0{i}" for i in range(1, 8)],
                       "r1": [f"node-0{i}" for i in range(1, 8)]}
        committee = m.elect(md)
        self.assertEqual(committee, [f"node-0{i}" for i in range(1, 8)])

    def test_suspended_and_low_standing_excluded(self):
        m, _ = make_mech()
        st = FakeState()
        m.init_genesis_state(st)
        md = st.mech_data
        md["suspended"]["node-01"] = {"height": 3, "reason": "double_sign:p"}
        md["standing"]["node-02"] = 5
        committee = m.elect(md)
        self.assertNotIn("node-01", committee)
        self.assertNotIn("node-02", committee)
        self.assertEqual(len(committee), 7)

    def test_non_accredited_never_elected(self):
        names = [f"node-{i:02d}" for i in range(1, 11)]
        m, _ = make_mech(accredited=names[:8])
        st = FakeState()
        m.init_genesis_state(st)
        self.assertTrue(set(st.mech_data["committee"]) <= set(names[:8]))

    def test_double_sign_evidence(self):
        m, keys = make_mech()
        st = FakeState()
        m.init_genesis_state(st)
        k = keys["node-03"]
        a = k.sign(m._content("prepare", 0, 5, "aaa"))
        b = k.sign(m._content("prepare", 0, 5, "bbb"))
        ev = {"offender": "node-03", "kind": "p", "v": 0, "h": 5, "a": ["aaa", a], "b": ["bbb", b]}
        self.assertEqual(m._check_evidence(ev, st.mech_data), (True, "ok"))
        forged = dict(ev, b=["bbb", keys["node-04"].sign(m._content("prepare", 0, 5, "bbb"))])
        self.assertFalse(m._check_evidence(forged, st.mech_data)[0])
        same = dict(ev, b=["aaa", a])
        self.assertFalse(m._check_evidence(same, st.mech_data)[0])

    def test_standing_updates_and_suspension(self):
        m, _ = make_mech(params={"epoch_blocks": 10})
        st = FakeState()
        m.init_genesis_state(st)
        md = st.mech_data
        md["last_committee"] = list(md["committee"])
        signer = md["committee"][0]
        absent = md["committee"][1]
        outsider = next(i for i in m.accredited if i not in md["committee"])
        md["standing"][outsider] = 40
        block = {"header": {"height": 3, "proposer": signer,
                            "mech": {"view": 0, "last_commit": {signer: [0, "x"]}}}}
        m.apply_block_to_state(st, block)
        self.assertEqual(md["standing"][signer], 52)     # +1 signed, +1 proposed
        self.assertEqual(md["standing"][absent], 48)     # -2 missed
        self.assertEqual(md["standing"][outsider], 41)   # passive recovery
        block["header"]["height"] = 4
        block["header"]["mech"]["evidence"] = [{"offender": absent, "kind": "p"}]
        m.apply_block_to_state(st, block)
        self.assertEqual(md["standing"][absent], 0)
        self.assertIn(absent, md["suspended"])


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------- Approach C
def make_c(params=None):
    groups = {"voter-students-1": "students", "voter-students-2": "students",
              "voter-students-3": "students", "voter-employers-1": "employers",
              "voter-employers-2": "employers", "voter-regulator-1": "regulator"}
    vkeys = {v: KeyPair.from_seed_text(f"t/{v}") for v in groups}
    names = [f"node-{i:02d}" for i in range(1, 11)]
    keys = {x: KeyPair.from_seed_text(f"t/{x}") for x in names}
    genesis = {"chain_id": "test", "voter_groups": groups, "accredited": names,
               "voters": {v: k.pub_hex for v, k in vkeys.items()}}
    node = SimpleNamespace(validators={x: k.pub_hex for x, k in keys.items()},
                           genesis=genesis, name="node-01", keys=keys["node-01"])
    p = {"rotation_share": 1, "recovery": True}
    p.update(params or {})
    m = Mechanism(node, p)
    st = FakeState()
    m.init_genesis_state(st)
    return m, st.mech_data, vkeys


def cert_for(m, md, vkeys, signers, remove, h=5, parent="b4", add=None):
    cert = {"chain_id": "test", "height": h, "last_final_id": parent, "remove": remove,
            "add": m.recovery_plan(md, remove) if add is None else add, "view": 3}
    body = m.recovery_body(cert)
    cert["signatures"] = {v: vkeys[v].sign(body) for v in signers}
    return cert


class TestApproachC(unittest.TestCase):
    def test_rotation_brings_in_one_newcomer(self):
        m, md, _ = make_c()
        before = set(md["committee"])
        after = set(m.elect(md))
        self.assertEqual(len(after), len(before))
        self.assertEqual(len(after - before), 1)          # exactly one new member

    def test_rotation_off_keeps_committee(self):
        m, md, _ = make_c({"rotation_share": 0})
        self.assertEqual(set(m.elect(md)), set(md["committee"]))

    def test_valid_certificate_regulator_and_employers(self):
        m, md, vk = make_c()
        rem = md["committee"][:2]
        c = cert_for(m, md, vk, ["voter-regulator-1", "voter-employers-1", "voter-employers-2"], rem)
        ok, why, new = m._check_recovery(c, md, 5, "b4")
        self.assertTrue(ok, why)
        self.assertTrue(set(rem).isdisjoint(new))
        self.assertEqual(len(new), len(md["committee"]))

    def test_certificate_needs_regulator(self):
        m, md, vk = make_c()
        signers = ["voter-students-1", "voter-students-2", "voter-students-3",
                   "voter-employers-1", "voter-employers-2"]           # 2/3 weight, no regulator
        c = cert_for(m, md, vk, signers, md["committee"][:1])
        self.assertEqual(m._check_recovery(c, md, 5, "b4")[1], "recovery_no_regulator")

    def test_certificate_needs_more_than_half_weight(self):
        m, md, vk = make_c()
        c = cert_for(m, md, vk, ["voter-regulator-1", "voter-employers-1"], md["committee"][:1])
        self.assertEqual(m._check_recovery(c, md, 5, "b4")[1], "recovery_insufficient_weight")

    def test_certificate_wrong_height_and_chosen_replacements_rejected(self):
        m, md, vk = make_c()
        s = ["voter-regulator-1", "voter-employers-1", "voter-employers-2"]
        rem = md["committee"][:1]
        self.assertEqual(m._check_recovery(cert_for(m, md, vk, s, rem), md, 6, "b4")[1],
                         "recovery_wrong_height")
        outsider = [x for x in m.accredited if x not in md["committee"]][-1]
        bad = cert_for(m, md, vk, s, rem, add=[outsider])
        if bad["add"] != m.recovery_plan(md, rem):
            self.assertEqual(m._check_recovery(bad, md, 5, "b4")[1], "recovery_add_mismatch")

    def test_state_update_and_second_removal_suspends(self):
        m, md, vk = make_c()
        s = ["voter-regulator-1", "voter-employers-1", "voter-employers-2"]
        target = md["committee"][0]
        st = FakeState()
        st.mech_data = md
        md["last_committee"] = list(md["committee"])
        c = cert_for(m, md, vk, s, [target])
        blk = {"header": {"height": 5, "proposer": c["add"][0],
                          "mech": {"view": 3, "last_commit": {}, "recovery": c}}}
        m.apply_block_to_state(st, blk)
        self.assertNotIn(target, md["committee"])
        self.assertEqual(md["standing"][target], 0)
        self.assertNotIn(target, md["suspended"])
        md["committee"] = sorted(set(md["committee"]) - {md["committee"][0]} | {target})
        c2 = cert_for(m, md, vk, s, [target], h=6, parent="b5")
        blk2 = {"header": {"height": 6, "proposer": c2["add"][0],
                           "mech": {"view": 4, "last_commit": {}, "recovery": c2}}}
        m.apply_block_to_state(st, blk2)
        self.assertEqual(md["suspended"][target]["reason"], "repeated_withholding")
