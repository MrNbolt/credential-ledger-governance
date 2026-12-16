"""Security unit tests (SEC-1 replay across networks, SEC-2 issuer key
compromise). Each test states the attack and the observed outcome."""
import unittest

from framework.model import check_tx_stateless, issuer_registry
from governance.txbuild import gov_tx, issue_tx, revoke_tx
from tests.test_governance import GQ, REG, Nonce, key, setup


def node_accepts(state, registry, tx, chain_id, height=5):
    """The two checks every node applies, with that node's chain id."""
    ok, why = check_tx_stateless(tx, issuer_registry(registry, state), chain_id)
    return (ok, why) if not ok else state.apply_tx(tx, height)


class TestReplayAcrossNetworks(unittest.TestCase):
    """SEC-1: a transaction captured on one network is submitted to another network
    that trusts the same issuer key."""

    def test_unbound_transaction_is_replayable(self):
        # VULNERABILITY V1 (residual): transactions without `chain` (the experiment
        # workloads) are accepted by any network that knows the issuer key.
        _, a, reg = setup()
        _, b, _ = setup()
        tx = issue_tx("R1", "ab" * 32, "INST-01", key("INST-01"), 1, "degree")
        self.assertEqual(node_accepts(a, reg, tx, "chain-A"), (True, "ok"))
        self.assertEqual(node_accepts(b, reg, tx, "chain-B"), (True, "ok"))   # replay works

    def test_bound_transaction_is_rejected_elsewhere(self):
        # Mitigation: the platform (gateway) always sets `chain`; the id covers it, so it
        # cannot be removed without invalidating the signature.
        _, a, reg = setup()
        _, b, _ = setup()
        tx = issue_tx("R2", "ab" * 32, "INST-01", key("INST-01"), 2, "degree", chain="chain-A")
        self.assertEqual(node_accepts(a, reg, tx, "chain-A"), (True, "ok"))
        self.assertEqual(node_accepts(b, reg, tx, "chain-B"), (False, "wrong_chain"))
        stripped = {k: v for k, v in tx.items() if k != "chain"}
        self.assertEqual(node_accepts(b, reg, stripped, "chain-B"), (False, "bad_id"))

    def test_same_network_replay_is_rejected(self):
        _, a, reg = setup()
        tx = issue_tx("R3", "ab" * 32, "INST-01", key("INST-01"), 3, "degree", chain="chain-A")
        self.assertTrue(node_accepts(a, reg, tx, "chain-A")[0])
        self.assertEqual(node_accepts(a, reg, tx, "chain-A"), (False, "duplicate_tx"))


class TestIssuerKeyCompromise(unittest.TestCase):
    """SEC-2: an attacker holds INST-01's signing key."""

    def test_compromise_then_freeze(self):
        m, st, reg = setup()
        stolen = key("INST-01")
        # attack succeeds before anyone notices: the chain cannot tell a thief from the owner
        self.assertEqual(node_accepts(st, reg, issue_tx("FAKE1", "cd" * 32, "INST-01", stolen, 1,
                                                        "degree"), None), (True, "ok"))
        # mitigation: the regulator freezes the issuer key at once (no quorum needed)
        freeze = gov_tx("SUSPEND_ISSUER", "INST-01", REG, key(REG), "test", Nonce.next(), 1.0)
        self.assertEqual(node_accepts(st, reg, freeze, None), (True, "ok"))
        self.assertEqual(node_accepts(st, reg, issue_tx("FAKE2", "cd" * 32, "INST-01", stolen, 2,
                                                        "degree"), None),
                         (False, "issuer_suspended"))
        # the thief cannot revoke genuine credentials either
        self.assertEqual(node_accepts(st, reg, revoke_tx("FAKE1", "INST-01", stolen, 3, "other"),
                                      None), (False, "issuer_suspended"))
        # clean-up: the regulator names a successor, who revokes the fraudulent credential
        succ = gov_tx("SUCCESSOR", "INST-01", REG, key(REG), "test", Nonce.next(), 1.0,
                      successor="INST-02")
        self.assertTrue(node_accepts(st, reg, succ, None)[0])
        self.assertEqual(node_accepts(st, reg, revoke_tx("FAKE1", "INST-02", key("INST-02"), 4,
                                                         "misconduct"), None), (True, "ok"))
        # lifting the freeze needs the governance quorum
        lift = gov_tx("REINSTATE_ISSUER", "INST-01", REG, key(REG), "test", Nonce.next(), 1.0,
                      approver_keys={REG: key(REG)})
        self.assertEqual(node_accepts(st, reg, lift, None), (False, "gov_insufficient_weight"))
        lift = gov_tx("REINSTATE_ISSUER", "INST-01", REG, key(REG), "test", Nonce.next(), 1.0,
                      approver_keys={v: key(v) for v in GQ})
        self.assertEqual(node_accepts(st, reg, lift, None), (True, "ok"))

    def test_only_regulator_can_freeze(self):
        _, st, reg = setup()
        tx = gov_tx("SUSPEND_ISSUER", "INST-02", "voter-employers-1", key("voter-employers-1"),
                    "test", Nonce.next(), 1.0)
        self.assertEqual(node_accepts(st, reg, tx, None), (False, "gov_not_regulator"))


class TestSybilAndVoting(unittest.TestCase):
    """SEC-6: Sybil-style participation in the election."""

    def test_unregistered_voter_has_no_weight(self):
        _, st, reg = setup()
        sybil = key("voter-sybil-1")
        reg2 = {**reg, "voter-sybil-1": sybil.pub_hex}      # even if its key were accepted
        from framework.model import make_tx
        vote = make_tx({"type": "VOTE", "candidates": ["node-09"], "issuer": "voter-sybil-1",
                        "nonce": 1, "created": 1.0}, sybil)
        self.assertEqual(node_accepts(st, reg2, vote, None), (False, "voter_without_weight"))

    def test_more_bodies_do_not_raise_a_class_above_one_third(self):
        m, st, _ = setup()
        w = m.voter_weights()
        for cls in ("students", "employers", "regulator"):
            self.assertLessEqual(sum(v for k, v in w.items() if m.groups[k] == cls), 1 / 3 + 1e-12)


if __name__ == "__main__":
    unittest.main()
