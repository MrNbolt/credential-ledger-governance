"""Proof of Work (Nakamoto-style), controlled experimental implementation.

Defining characteristics preserved:
- the right to add a block is won by finding a nonce such that
  SHA-256(header) <= target (a real hash puzzle, real CPU work);
- every node checks the puzzle solution of every block it receives;
- fork choice = branch with the most cumulative work;
- difficulty retargeting every `retarget_interval` blocks so that the block
  interval tends towards `target_block_time`;
- probabilistic finality: a block is treated as final once `finality_k`
  blocks are built on top of it;
- the miner of a block receives a block reward in the experimental coin.

Documented simplifications (see documentation/IMPLEMENTATION_STATUS.md):
- difficulty is scaled down to laptop hash rates;
- the header is hashed once with SHA-256 (Bitcoin uses double SHA-256 over a
  binary header); this changes the constant cost per hash, not the mechanism;
- timestamp rule: block time >= parent time and <= now + 15 s (Bitcoin uses
  the median of the last 11 blocks);
- mining runs in the node's single thread, interleaved with networking.
"""
import asyncio
import hashlib
import random
import time

from framework.canon import canonical
from framework.model import make_block, make_header

from .base import Mechanism as BaseMechanism

MAX_TARGET = 2 ** 256 - 1
NONCE_SENTINEL = 987654321987654321


class Mechanism(BaseMechanism):
    name = "pow"

    def __init__(self, node, params):
        super().__init__(node, params)
        p = self.params
        if "initial_expected_hashes" in p:     # calibrated start (see methodology)
            self.initial_target = MAX_TARGET // int(p["initial_expected_hashes"])
        else:
            self.initial_target = MAX_TARGET >> int(p.get("initial_difficulty_bits", 20))
        self.block_time = float(p.get("target_block_time", 5.0))
        self.retarget_interval = int(p.get("retarget_interval", 10))
        self.max_adjust = float(p.get("max_adjust", 4.0))
        self.k = int(p.get("finality_k", 6))
        self.reward = int(p.get("block_reward", 50))
        self.batch = int(p.get("nonce_batch", 2000))
        self.refresh_s = float(p.get("template_refresh_s", 1.0))
        self.hashes = 0
        self.rng = random.Random(f"{node.cfg['key_seed']}/{node.name}/pow")

    # ---------------------------------------------------------- difficulty
    def _target_of(self, block):
        if block["header"]["height"] == 0:
            return self.initial_target
        return int(block["header"]["mech"]["target"], 16)

    def expected_target(self, parent, chain):
        """Target required for a block whose parent is `parent`."""
        height = parent["header"]["height"] + 1
        parent_target = self._target_of(parent)
        first_height = height - 1 - self.retarget_interval
        if height % self.retarget_interval != 0 or first_height < 1:
            return parent_target
        first = chain.blocks[chain.ancestor_at(parent["id"], first_height)]
        actual = max(parent["header"]["time"] - first["header"]["time"], 0.001)
        expected = self.block_time * self.retarget_interval
        ratio = min(max(actual / expected, 1 / self.max_adjust), self.max_adjust)
        new_target = int(parent_target * ratio)
        return max(1, min(new_target, MAX_TARGET))

    # ---------------------------------------------------------- validation
    def verify_proof(self, block, parent, chain):
        header = block["header"]
        mech = header.get("mech", {})
        if "nonce" not in mech or "target" not in mech:
            return False, "missing_pow_fields"
        try:
            target = int(mech["target"], 16)
        except (TypeError, ValueError):
            return False, "bad_target"
        if target != self.expected_target(parent, chain):
            return False, "wrong_difficulty"
        if int(block["id"], 16) > target:
            return False, "insufficient_work"
        if header["time"] < parent["header"]["time"]:
            return False, "time_before_parent"
        if header["time"] > time.time() + 15:
            return False, "time_in_future"
        return True, "ok"

    def block_weight(self, block) -> int:
        """Expected number of hashes needed to find the block (its 'work')."""
        return MAX_TARGET // (int(block["header"]["mech"]["target"], 16) + 1)

    def final_height(self, chain) -> int:
        return max(0, chain.tip_height() - self.k)

    def apply_block_to_state(self, state, block):
        state.credit(block["header"]["proposer"], self.reward)

    def stats(self):
        return {"hashes_computed": self.hashes}

    # -------------------------------------------------------------- mining
    async def run(self):
        node = self.node
        last_stats = time.time()
        while True:
            tip, height, txs = node.build_candidate()
            parent = node.chain.blocks[tip]
            target = self.expected_target(parent, node.chain)
            header = make_header(height, tip, txs, max(time.time(), parent["header"]["time"]),
                                 node.name, {"nonce": NONCE_SENTINEL, "target": f"{target:064x}"})
            # Split the canonical header bytes around the nonce so each attempt
            # only re-hashes, without re-serialising the whole header. The
            # result is byte-identical to canonical(header) for that nonce.
            raw = canonical(header)
            sentinel = str(NONCE_SENTINEL).encode()
            assert raw.count(sentinel) == 1
            prefix, suffix = raw.split(sentinel)
            nonce = self.rng.randrange(0, 2 ** 40)
            mempool_size = len(node.mempool)
            started = time.time()
            found = None
            while found is None:
                for _ in range(self.batch):
                    digest = hashlib.sha256(prefix + str(nonce).encode() + suffix).hexdigest()
                    if int(digest, 16) <= target:
                        found = (nonce, digest)
                        break
                    nonce += 1
                self.hashes += self.batch if found is None else 1
                await asyncio.sleep(0)   # let the node handle network messages
                if time.time() - last_stats >= 5:
                    node.log("pow_stats", "", node.chain.tip_height(),
                             f"hashes={self.hashes};target_bits={target.bit_length()}")
                    last_stats = time.time()
                if found is None and node.chain.tip != tip:
                    break                # someone else extended the chain: restart
                if (found is None and len(node.mempool) != mempool_size
                        and time.time() - started > self.refresh_s):
                    break                # include newly arrived transactions
            if found is None:
                continue
            header["mech"]["nonce"] = found[0]
            block = make_block(header, txs)
            assert block["id"] == found[1], "mined hash differs from block id"
            await node.submit_own_block(block)
