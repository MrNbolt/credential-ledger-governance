"""Delegated Proof of Stake, controlled experimental implementation.

Defining characteristics preserved:
- stakeholders vote (approval voting) for delegate candidates; each voter's
  ballot counts with its stake; votes are VOTE transactions on the chain;
- the top `num_delegates` candidates by stake-weighted votes form the producer
  set, recomputed every `epoch_blocks` blocks from the ledger state at the
  epoch boundary;
- delegates produce blocks in a fixed rotating order, one per slot; the order
  is re-shuffled every round with a seed all nodes can compute;
- 'last irreversible block' finality (EOSIO-style): a block is final once at
  least floor(2K/3)+1 distinct delegates have produced it or blocks on top of it;
- fork choice: longest chain.

Documented simplifications:
- stakeholders are the node operators themselves (stake set in genesis); by
  default every stakeholder approves every node, so the elected set is decided
  by a deterministic tie-break; governance scenarios change votes with VOTE txs;
- no block rewards or vote decay.
"""
import math
import time

from framework.model import make_block, make_header

from .base import Mechanism as BaseMechanism
from .common import (SlotClock, block_sig_ok, distinct_proposer_final_height,
                     seeded_fraction, stakes_from_state)
from .common import broadcast_unauthorized, byzantine_mode, send_split, variant_block

DRIFT = 1.0


class Mechanism(BaseMechanism):
    name = "dpos"

    def __init__(self, node, params):
        super().__init__(node, params)
        n = len(node.validators)
        self.slot_time = float(self.params.get("slot_time", 2.0))
        self.k_delegates = int(self.params.get("num_delegates") or min(n, math.ceil(n / 2) + 1))
        self.epoch_blocks = int(self.params.get("epoch_blocks", 30))
        self.clock = SlotClock(node.genesis["time"], self.slot_time)
        self._cache = {}
        self.takeover_sent = False

    def init_genesis_state(self, state):
        names = sorted(self.node.validators)
        ballots = self.params.get("genesis_votes") or {}   # takeover experiments only
        state.mech_data["votes"] = {v: list(ballots.get(v, names)) for v in names}

    # ----------------------------------------------------------- election
    def delegates_for_child_of(self, parent_id, chain):
        """Delegate set valid for the block built on parent_id."""
        child_h = chain.height[parent_id] + 1
        boundary_h = ((child_h - 1) // self.epoch_blocks) * self.epoch_blocks
        boundary = chain.ancestor_at(parent_id, boundary_h)
        if boundary in self._cache:
            return self._cache[boundary]
        state = chain.state_at(boundary)
        stakes = stakes_from_state(state)
        tally = {c: 0 for c in self.node.validators}
        for voter, cands in state.mech_data.get("votes", {}).items():
            w = stakes.get(voter, 0)
            for c in set(cands):
                if c in tally:
                    tally[c] += w
        ranked = sorted(tally, key=lambda c: (-tally[c], seeded_fraction(chain.genesis_id, c)))
        elected = sorted(ranked[: self.k_delegates])
        self._cache[boundary] = (elected, tally)
        return elected, tally

    def scheduled(self, slot, delegates, chain):
        rnd = slot // len(delegates)
        order = sorted(delegates, key=lambda d: seeded_fraction(chain.genesis_id, rnd, d))
        return order[slot % len(order)]

    # ---------------------------------------------------------- validation
    def verify_proof(self, block, parent, chain):
        mech = block["header"].get("mech", {})
        slot = mech.get("slot")
        if not isinstance(slot, int):
            return False, "missing_slot"
        parent_slot = parent["header"]["mech"].get("slot", -1) if parent["header"]["height"] else -1
        if slot <= parent_slot:
            return False, "slot_not_increasing"
        if self.clock.slot_start(slot) > time.time() + DRIFT:
            return False, "slot_in_future"
        delegates, _ = self.delegates_for_child_of(parent["id"], chain)
        if block["header"]["proposer"] not in delegates:
            return False, "not_a_delegate"
        if block["header"]["proposer"] != self.scheduled(slot, delegates, chain):
            return False, "not_scheduled_slot"
        if not block_sig_ok(block, self.node.validators):
            return False, "bad_block_signature"
        return True, "ok"

    def final_height(self, chain):
        delegates, _ = self.delegates_for_child_of(chain.tip, chain)
        return distinct_proposer_final_height(chain, (2 * len(delegates)) // 3 + 1)

    # -------------------------------------------------------------- production
    async def run(self):
        node = self.node
        last_set = None
        while True:
            slot = await self.clock.sleep_until_next_slot()
            delegates, tally = self.delegates_for_child_of(node.chain.tip, node.chain)
            if delegates != last_set:
                node.log("delegates_elected", "", node.chain.tip_height(),
                         ";".join(f"{d}:{tally[d]}" for d in delegates))
                last_set = delegates
            byz = byzantine_mode(self)
            if byz == "takeover" and not self.takeover_sent:
                await self._takeover_votes()
            if byz == "takeover" and self._withholding(delegates):
                continue                       # attack: elected colluders stop producing
            if self.scheduled(slot, delegates, node.chain) != node.name:
                if byz == "unauthorized":      # attack: produce in another delegate's slot
                    tip, height, txs = node.build_candidate()
                    header = make_header(height, tip, txs, time.time(), node.name, {"slot": slot})
                    await broadcast_unauthorized(node, node.sign_block(make_block(header, txs)),
                                                 "unauthorized_slot")
                continue
            tip, height, txs = node.build_candidate()
            header = make_header(height, tip, txs, time.time(), node.name, {"slot": slot})
            block = node.sign_block(make_block(header, txs))
            if byz == "double_sign":           # attack: two blocks for the same slot
                await send_split(node, block, variant_block(node, block), "double_sign")
                continue
            await node.submit_own_block(block)

    def _withholding(self, delegates):
        cfg = self.params.get("takeover") or {}
        allies = set(cfg.get("allies", [self.node.name]))
        active = bool(cfg.get("withhold")) and allies <= set(delegates)
        if active and not getattr(self, "withhold_logged", False):
            self.withhold_logged = True
            self.node.log("byzantine_action", "", self.node.chain.tip_height(),
                          "withhold_start;allies_hold_seats=" + ",".join(sorted(allies)))
        return active

    async def _takeover_votes(self):
        """Attack: a colluding node (with purchased stake, see stake_overrides) votes
        only for the colluding group, trying to win delegate seats."""
        from framework.model import make_tx
        self.takeover_sent = True
        allies = list((self.params.get("takeover") or {}).get("allies", [self.node.name]))
        body = {"type": "VOTE", "candidates": allies, "issuer": self.node.name,
                "nonce": f"takeover-{self.node.name}", "created": time.time()}
        tx = make_tx(body, self.node.keys)
        ok, reason = await self.node.receive_tx(tx, "byzantine")
        self.node.log("byzantine_action", tx["id"], self.node.chain.tip_height(),
                      f"takeover_vote;allies={','.join(allies)};accepted={ok}:{reason}")

    def stats(self):
        return {"num_delegates": self.k_delegates}
