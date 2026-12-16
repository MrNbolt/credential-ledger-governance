"""Unit tests for the shared framework and the PoW mechanism.

Run: python -m unittest discover -s tests -v
"""
import time
import types
import unittest

from dataset.generate import generate
from framework.canon import hash_obj
from framework.chain import Chain
from framework.crypto import KeyPair
from framework.model import check_tx_stateless, make_block, make_header, make_tx
from framework.node import build_genesis_block
from framework.state import State
from mechanisms.pow import MAX_TARGET, Mechanism as PoW


def mine(parent, txs, mech, chain, proposer="node-01", t=None):
    target = mech.expected_target(parent, chain)
    header = make_header(parent["header"]["height"] + 1, parent["id"], txs,
                         t if t is not None else time.time(), proposer,
                         {"nonce": 0, "target": f"{target:064x}"})
    nonce = 0
    while True:
        header["mech"]["nonce"] = nonce
        if int(hash_obj(header), 16) <= target:
            return make_block(header, txs)
        nonce += 1


class Fixture(unittest.TestCase):
    def setUp(self):
        self.registry, self.docs, self.records, self.queries, _ = generate(200, seed=7)
        genesis = {"chain_id": "test", "time": 1700000000.0, "registry": self.registry,
                   "balances": {}}
        dummy = types.SimpleNamespace(cfg={"key_seed": "t"}, name="node-01")
        self.mech = PoW(dummy, {"initial_difficulty_bits": 8, "finality_k": 2,
                                "retarget_interval": 1000})
        self.genesis = build_genesis_block(genesis)
        self.chain = Chain(self.genesis, State(), self.mech, self.registry, 500)
        self.valid = [r["tx"] for r in self.records if r["kind"] == "valid_issue"]


class TestTransactions(Fixture):
    def test_valid_signature(self):
        ok, reason = check_tx_stateless(self.valid[0], self.registry)
        self.assertTrue(ok, reason)

    def test_dataset_invalid_categories_rejected_stateless(self):
        for r in self.records:
            if r["kind"] in ("invalid_bad_signature", "invalid_unknown_issuer",
                             "invalid_forged_issuer"):
                ok, reason = check_tx_stateless(r["tx"], self.registry)
                self.assertFalse(ok, r["kind"])

    def test_tampered_field_detected(self):
        tx = dict(self.valid[0], doc_hash="0" * 64)
        ok, reason = check_tx_stateless(tx, self.registry)
        self.assertEqual((ok, reason), (False, "bad_id"))

    def test_state_rules(self):
        s = State()
        tx = self.valid[0]
        self.assertTrue(s.apply_tx(tx, 1)[0])
        self.assertEqual(s.apply_tx(tx, 2), (False, "duplicate_tx"))
        conflict = next(r["tx"] for r in self.records if r["kind"] == "invalid_conflicting_issue")
        s2 = State()
        orig = next(r["tx"] for r in self.records
                    if r["kind"] == "valid_issue" and r["tx"]["cred_id"] == conflict["cred_id"])
        s2.apply_tx(orig, 1)
        self.assertEqual(s2.check_tx(conflict), (False, "conflicting_issue"))
        unk = next(r["tx"] for r in self.records if r["kind"] == "invalid_revoke_unknown")
        self.assertEqual(State().check_tx(unk), (False, "revoke_unknown"))


class TestPoWChain(Fixture):
    def test_mine_and_accept(self):
        b1 = mine(self.genesis, self.valid[:5], self.mech, self.chain)
        res = self.chain.add_block(b1)
        self.assertEqual(res[0]["status"], "best")
        self.assertEqual(self.chain.tip_height(), 1)
        self.assertEqual(self.chain.state_at(b1["id"]).balances["node-01"], 50)

    def test_insufficient_work_rejected(self):
        b1 = mine(self.genesis, [], self.mech, self.chain)
        # find a nonce that does NOT satisfy the target
        header = dict(b1["header"], mech=dict(b1["header"]["mech"]))
        n = 0
        while True:
            header["mech"]["nonce"] = n
            if int(hash_obj(header), 16) > int(header["mech"]["target"], 16):
                break
            n += 1
        res = self.chain.add_block(make_block(header, []))
        self.assertEqual(res[0]["reason"], "proof:insufficient_work")

    def test_wrong_difficulty_rejected(self):
        header = make_header(1, self.genesis["id"], [], time.time(), "x",
                             {"nonce": 0, "target": f"{MAX_TARGET:064x}"})
        res = self.chain.add_block(make_block(header, []))
        self.assertEqual(res[0]["reason"], "proof:wrong_difficulty")

    def test_block_with_invalid_tx_rejected(self):
        bad = next(r["tx"] for r in self.records if r["kind"] == "invalid_bad_signature")
        b = mine(self.genesis, [bad], self.mech, self.chain)
        res = self.chain.add_block(b)
        self.assertEqual(res[0]["status"], "rejected")

    def test_fork_choice_and_reorg(self):
        a1 = mine(self.genesis, self.valid[:2], self.mech, self.chain, "A")
        b1 = mine(self.genesis, self.valid[2:4], self.mech, self.chain, "B")
        self.assertEqual(self.chain.add_block(a1)[0]["status"], "best")
        self.assertEqual(self.chain.add_block(b1)[0]["status"], "side")   # equal work: first seen wins
        b2 = mine(b1, [], self.mech, self.chain, "B")
        res = self.chain.add_block(b2)[0]
        self.assertEqual(res["status"], "best")
        self.assertEqual(res["removed"], [a1["id"]])
        self.assertEqual(res["added"], [b1["id"], b2["id"]])
        # transactions of the abandoned block are no longer in the best state
        st = self.chain.state_at(self.chain.tip)
        self.assertNotIn(self.valid[0]["cred_id"], st.credentials)
        self.assertIn(self.valid[2]["cred_id"], st.credentials)

    def test_orphan_connected_when_parent_arrives(self):
        b1 = mine(self.genesis, [], self.mech, self.chain)
        b2 = mine(b1, [], self.mech, self.chain)
        self.assertEqual(self.chain.add_block(b2)[0]["status"], "orphan")
        res = self.chain.add_block(b1)
        self.assertEqual([r["status"] for r in res], ["best", "best"])
        self.assertEqual(self.chain.tip, b2["id"])

    def test_retarget_increases_difficulty_when_blocks_too_fast(self):
        dummy = types.SimpleNamespace(cfg={"key_seed": "t"}, name="n")
        mech = PoW(dummy, {"initial_difficulty_bits": 4, "retarget_interval": 5,
                           "target_block_time": 10.0})
        chain = Chain(self.genesis, State(), mech, self.registry, 500)
        parent, t = self.genesis, 1700000100.0
        for _ in range(9):
            t += 0.1                                     # far faster than 10 s
            b = mine(parent, [], mech, chain, t=t)
            self.assertEqual(chain.add_block(b)[0]["status"], "best")
            parent = b
        new_target = mech.expected_target(parent, chain)  # height 10 retargets
        self.assertLess(new_target, mech.initial_target)


if __name__ == "__main__":
    unittest.main()


class TestOrphanAncestor(unittest.TestCase):
    def test_missing_ancestor_follows_orphan_chain(self):
        from framework.chain import Chain
        ch = Chain.__new__(Chain)
        from collections import defaultdict
        ch.orphans = defaultdict(list)
        ch.blocks = {"g": {}}
        # g <- [a missing] <- b <- c   (b and c wait as orphans)
        b = {"id": "b", "header": {"prev": "a"}}
        c = {"id": "c", "header": {"prev": "b"}}
        ch.orphans["a"].append(b)
        ch.orphans["b"].append(c)
        self.assertEqual(ch.missing_ancestor("c"), "a")
        self.assertEqual(ch.missing_ancestor("b"), "a")
        self.assertEqual(ch.missing_ancestor("a"), "a")


class TestSlotClock(unittest.TestCase):
    def test_never_returns_the_same_slot_twice_when_timers_wake_early(self):
        import asyncio
        from unittest import mock
        from mechanisms.common import SlotClock
        clock = SlotClock(1000.0, 2.0)
        now = [1001.9]                    # inside slot 0
        real_sleep = asyncio.sleep

        async def early_sleep(d):         # every sleep wakes 1 ms before its target
            now[0] += max(0.0, d - 0.001) if d > 0.001 else d + 0.0006
            await real_sleep(0)
        with mock.patch("mechanisms.common.time.time", lambda: now[0]), \
                mock.patch("mechanisms.common.asyncio.sleep", early_sleep):
            slots = asyncio.run(self._three(clock))
        self.assertEqual(slots, [1, 2, 3])

    @staticmethod
    async def _three(clock):
        return [await clock.sleep_until_next_slot() for _ in range(3)]
