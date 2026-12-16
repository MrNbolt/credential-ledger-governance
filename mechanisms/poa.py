"""Proof of Authority, Clique-style (EIP-225), controlled experimental implementation.

Defining characteristics preserved (EIP-225):
- only authorised signers (listed in genesis) may create blocks; each block is
  signed and every node checks the signer is authorised;
- in-turn signer for height h is signers[h mod S] and sets difficulty 2;
  other signers may seal out-of-turn after a random delay, with difficulty 1;
- a signer may seal at most one of any floor(S/2)+1 consecutive blocks;
- block time >= parent time + period;
- fork choice: highest total difficulty.

Documented deviations:
- finality: Clique itself defines none. Here a block is treated as final once
  floor(S/2)+1 distinct signers have sealed it or blocks on top of it (a
  majority of authorities would have to collude to replace it). This is a
  stated experimental rule, not part of EIP-225;
- signer add/remove voting (EIP-225 header votes) is NOT implemented in this
  baseline; the signer set is fixed by genesis.
"""
import asyncio
import random
import time

from framework.model import make_block, make_header

from .base import Mechanism as BaseMechanism
from .common import (block_sig_ok, broadcast_unauthorized, byzantine_mode,
                     distinct_proposer_final_height, send_split, variant_block)

WIGGLE_STEP = 0.5   # seconds; out-of-turn delay unit (EIP-225 uses 500 ms)


class Mechanism(BaseMechanism):
    name = "poa"

    def __init__(self, node, params):
        super().__init__(node, params)
        self.period = float(self.params.get("period", 2.0))
        self.signers = sorted(self.params.get("signers") or node.validators)
        self.limit = len(self.signers) // 2 + 1        # recent-signing window
        self.rng = random.Random(f"{node.cfg['key_seed']}/{node.name}/poa")

    def in_turn(self, height):
        return self.signers[height % len(self.signers)]

    def recently_signed(self, parent_id, chain, signer):
        """True if signer sealed one of the last (limit-1) blocks up to parent."""
        cur = parent_id
        for _ in range(self.limit - 1):
            if cur == chain.genesis_id:
                return False
            if chain.blocks[cur]["header"]["proposer"] == signer:
                return True
            cur = chain.blocks[cur]["header"]["prev"]
        return False

    # ---------------------------------------------------------- validation
    def verify_proof(self, block, parent, chain):
        h = block["header"]
        signer = h["proposer"]
        if signer not in self.signers:
            return False, "unauthorized_signer"
        if not block_sig_ok(block, self.node.validators):
            return False, "bad_block_signature"
        expected = 2 if signer == self.in_turn(h["height"]) else 1
        if h.get("mech", {}).get("difficulty") != expected:
            return False, "wrong_difficulty"
        if self.recently_signed(parent["id"], chain, signer):
            return False, "signed_recently"
        if parent["header"]["height"] > 0 and h["time"] < parent["header"]["time"] + self.period:
            return False, "too_early"
        if h["time"] > time.time() + 1.0:
            return False, "time_in_future"
        return True, "ok"

    def block_weight(self, block):
        return block["header"]["mech"]["difficulty"]

    def final_height(self, chain):
        return distinct_proposer_final_height(chain, len(self.signers) // 2 + 1)

    # -------------------------------------------------------------- production
    async def run(self):
        node = self.node
        byz = byzantine_mode(self)
        if node.name not in self.signers:
            while byz == "unauthorized":      # attack: a non-signer seals blocks anyway
                await asyncio.sleep(self.period)
                tip, height, txs = node.build_candidate()
                header = make_header(height, tip, txs, time.time(), node.name, {"difficulty": 2})
                await broadcast_unauthorized(node, node.sign_block(make_block(header, txs)),
                                             "unauthorized_signer")
            while True:                       # full node only: validates and relays
                await asyncio.sleep(3600)
        while True:
            tip = node.chain.tip
            parent = node.chain.blocks[tip]
            height = parent["header"]["height"] + 1
            if self.recently_signed(tip, node.chain, node.name):
                await self._wait_tip_change(tip, 0.2)
                continue
            ready = (parent["header"]["time"] + self.period if parent["header"]["height"]
                     else time.time())
            if node.name != self.in_turn(height):
                ready += self.rng.randint(1, len(self.signers) // 2 + 1) * WIGGLE_STEP
            if not await self._wait_until_or_tip_change(ready, tip):
                continue                      # chain moved on: start over
            tip, height, txs = node.build_candidate()
            if tip != node.chain.tip:
                continue
            diff = 2 if node.name == self.in_turn(height) else 1
            header = make_header(height, tip, txs, max(time.time(), ready), node.name,
                                 {"difficulty": diff})
            block = node.sign_block(make_block(header, txs))
            if byz == "double_sign":           # attack: two blocks at the same height
                await send_split(node, block, variant_block(node, block), "double_sign")
                continue
            await node.submit_own_block(block)

    async def _wait_until_or_tip_change(self, t_ready, tip):
        while time.time() < t_ready:
            if self.node.chain.tip != tip:
                return False
            await asyncio.sleep(min(0.05, max(0.0, t_ready - time.time())))
        return self.node.chain.tip == tip

    async def _wait_tip_change(self, tip, poll):
        while self.node.chain.tip == tip:
            await asyncio.sleep(poll)
