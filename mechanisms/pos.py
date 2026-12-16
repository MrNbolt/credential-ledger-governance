"""Proof of Stake (chain-based, slot-leader), controlled experimental implementation.

Defining characteristics preserved:
- time is divided into slots; in each slot ONE leader may propose a block;
- the leader is drawn with probability proportional to stake, from a seed all
  nodes can compute (genesis id + slot number), using the stake recorded in the
  ledger state of the parent block;
- the block is signed by the leader; every node checks that the signer really
  was the slot leader;
- fork choice: longest chain; probabilistic finality after `finality_k` blocks;
- accountability by SLASHING: if a leader signs two different blocks for the
  same slot (equivocation), any later leader includes both signed headers as
  evidence and the offender's stake is set to zero.

Documented simplifications:
- leader randomness = SHA-256(genesis id, slot): fixed in advance, not a VRF or
  epoch randomness (Ouroboros). It is therefore predictable (a known weakness);
- stake does not grow with rewards (it changes only by slashing);
- empty slots occur when the leader is offline.
"""
import time

from framework.crypto import verify
from framework.model import make_block, make_header

from .base import Mechanism as BaseMechanism
from .common import (SlotClock, block_sig_ok, broadcast_unauthorized, byzantine_mode,
                     send_split, stakes_from_state, variant_block, weighted_pick)

DRIFT = 1.0   # seconds a block may be ahead of the local clock


class Mechanism(BaseMechanism):
    name = "pos"

    def __init__(self, node, params):
        super().__init__(node, params)
        self.slot_time = float(self.params.get("slot_time", 2.0))
        self.k = int(self.params.get("finality_k", 6))
        self.clock = SlotClock(node.genesis["time"], self.slot_time)
        self.seen_slot = {}        # (proposer, slot) -> (header, sig) first seen
        self.evidence = {}         # offender -> evidence dict waiting to be included
        self.slashed_reported = set()

    def leader(self, slot, parent_id, chain):
        stakes = stakes_from_state(chain.state_at(parent_id))
        return weighted_pick(stakes, chain.genesis_id, slot)

    # ---------------------------------------------------------- validation
    def verify_proof(self, block, parent, chain):
        h, mech = block["header"], block["header"].get("mech", {})
        slot = mech.get("slot")
        if not isinstance(slot, int):
            return False, "missing_slot"
        parent_slot = parent["header"]["mech"].get("slot", -1) if parent["header"]["height"] else -1
        if slot <= parent_slot:
            return False, "slot_not_increasing"
        if self.clock.slot_start(slot) > time.time() + DRIFT:
            return False, "slot_in_future"
        if h["proposer"] != self.leader(slot, parent["id"], chain):
            return False, "not_slot_leader"
        if not block_sig_ok(block, self.node.validators):
            return False, "bad_block_signature"
        for ev in mech.get("evidence", []):
            ok, why = self._check_evidence(ev, chain.state_at(parent["id"]))
            if not ok:
                return False, "bad_evidence:" + why
        return True, "ok"

    def _check_evidence(self, ev, state):
        try:
            a, b = ev["a"], ev["b"]
            pub = self.node.validators[ev["offender"]]
        except (KeyError, TypeError):
            return False, "malformed"
        if a["header"]["mech"]["slot"] != b["header"]["mech"]["slot"] or a["id"] == b["id"]:
            return False, "not_equivocation"
        for x in (a, b):
            if x["header"]["proposer"] != ev["offender"] or not verify(pub, x["id"].encode(), x["sig"]):
                return False, "bad_signature"
        if state.balances.get(f"stake:{ev['offender']}", 0) <= 0:
            return False, "already_slashed"
        return True, "ok"

    def apply_block_to_state(self, state, block):
        for ev in block["header"]["mech"].get("evidence", []):
            state.balances[f"stake:{ev['offender']}"] = 0

    def final_height(self, chain):
        return max(0, chain.tip_height() - self.k)

    # ---------------------------------------- equivocation detection on receipt
    def on_block_received(self, block):
        try:
            self.observe(block)
        except (KeyError, TypeError, AttributeError):
            pass   # malformed blocks are rejected by validation

    def observe(self, block):
        """Called for every received block: remember (proposer, slot) and detect double-signing."""
        h = block["header"]
        key = (h["proposer"], h["mech"].get("slot"))
        first = self.seen_slot.get(key)
        if first is None:
            self.seen_slot[key] = {"id": block["id"], "header": h, "sig": block.get("sig")}
        elif first["id"] != block["id"] and h["proposer"] not in self.slashed_reported:
            self.evidence[h["proposer"]] = {
                "offender": h["proposer"],
                "a": first, "b": {"id": block["id"], "header": h, "sig": block.get("sig")}}
            self.node.log("equivocation_detected", block["id"], h["height"], h["proposer"])

    # -------------------------------------------------------------- production
    async def run(self):
        node = self.node
        while True:
            slot = await self.clock.sleep_until_next_slot()
            tip = node.chain.tip
            byz = byzantine_mode(self)
            if self.leader(slot, tip, node.chain) != node.name:
                if byz == "unauthorized":      # attack: propose in a slot it does not lead
                    tip, height, txs = node.build_candidate()
                    header = make_header(height, tip, txs, time.time(), node.name, {"slot": slot})
                    await broadcast_unauthorized(node, node.sign_block(make_block(header, txs)),
                                                 "unauthorized_slot")
                continue
            tip, height, txs = node.build_candidate()
            state = node.chain.state_at(tip)
            evidence = [ev for off, ev in self.evidence.items()
                        if self._check_evidence(ev, state)[0]][:5]
            mech = {"slot": slot}
            if evidence:
                mech["evidence"] = evidence
            header = make_header(height, tip, txs, time.time(), node.name, mech)
            block = node.sign_block(make_block(header, txs))
            for ev in evidence:
                self.slashed_reported.add(ev["offender"])
                self.evidence.pop(ev["offender"], None)
            self.observe(block)
            if byz == "double_sign":           # attack: two blocks for the same slot
                await send_split(node, block, variant_block(node, block), "double_sign")
                continue
            await node.submit_own_block(block)

    def stats(self):
        stakes = stakes_from_state(self.node.chain.state_at(self.node.chain.tip))
        return {"evidence_pending": len(self.evidence),
                "slashed": sorted(n for n, v in stakes.items() if v <= 0)}
