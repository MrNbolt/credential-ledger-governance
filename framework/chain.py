"""Block tree, block validation and fork choice.

Each node keeps every valid block it has seen, including blocks on side
branches. The mechanism supplies a per-block weight; the best chain is the
branch with the greatest cumulative weight (for PoW: total work), and the
first-seen branch wins ties.
"""
from collections import OrderedDict, defaultdict

from .model import check_block_structure, check_tx_stateless, issuer_registry

STATE_CACHE_SIZE = 64


class Chain:
    def __init__(self, genesis_block, genesis_state, mechanism, registry, max_block_txs):
        gid = genesis_block["id"]
        self.genesis_id = gid
        self.chain_id = genesis_block["header"].get("mech", {}).get("chain_id")
        self.blocks = {gid: genesis_block}
        self.height = {gid: 0}
        self.score = {gid: 0}
        self.children = defaultdict(list)
        self.tip = gid
        self.mech = mechanism
        self.registry = registry
        self.max_block_txs = max_block_txs
        self.orphans = defaultdict(list)      # missing parent id -> [blocks waiting for it]
        self.sig_verified = set()             # tx ids whose signature was already checked
        self._states = OrderedDict({gid: genesis_state})

    # ----- queries ---------------------------------------------------------
    def tip_height(self) -> int:
        return self.height[self.tip]

    def tip_block(self) -> dict:
        return self.blocks[self.tip]

    def path(self, block_id) -> list:
        """Block ids from genesis to block_id (inclusive)."""
        out = []
        cur = block_id
        while cur is not None:
            out.append(cur)
            cur = None if cur == self.genesis_id else self.blocks[cur]["header"]["prev"]
        out.reverse()
        return out

    def best_path(self) -> list:
        return self.path(self.tip)

    def ancestor_at(self, block_id, height):
        cur = block_id
        while self.height[cur] > height:
            cur = self.blocks[cur]["header"]["prev"]
        return cur

    def state_at(self, block_id):
        """Ledger state after block_id, replayed from the nearest cached ancestor."""
        if block_id in self._states:
            self._states.move_to_end(block_id)
            return self._states[block_id]
        chain = []
        cur = block_id
        while cur not in self._states:
            chain.append(cur)
            cur = self.blocks[cur]["header"]["prev"]
        state = self._states[cur].copy()
        for bid in reversed(chain):
            self._apply_block(state, self.blocks[bid])
        self._cache_state(block_id, state)
        return state

    # ----- block processing -----------------------------------------------
    def _cache_state(self, block_id, state):
        self._states[block_id] = state
        self._states.move_to_end(block_id)
        while len(self._states) > STATE_CACHE_SIZE:
            oldest = next(iter(self._states))
            if oldest == self.genesis_id:
                self._states.move_to_end(oldest)
                oldest = next(iter(self._states))
            self._states.pop(oldest)

    def _apply_block(self, state, block):
        h = block["header"]["height"]
        for tx in block["txs"]:
            ok, reason = state.apply_tx(tx, h)
            if not ok:
                return False, reason
        self.mech.apply_block_to_state(state, block)
        return True, "ok"

    def add_block(self, block) -> list:
        """Validate and insert a block. Returns a list of result dicts:
        one for this block plus one for each waiting orphan it connected."""
        results = [self._add_one(block)]
        if results[0]["status"] in ("best", "side"):
            queue = [block["id"]]
            while queue:
                parent_id = queue.pop()
                for child in self.orphans.pop(parent_id, []):
                    r = self._add_one(child)
                    results.append(r)
                    if r["status"] in ("best", "side"):
                        queue.append(child["id"])
        return results

    def check_block(self, block, check_proof=True):
        """Full validation of a block whose parent is known, WITHOUT inserting it.

        Returns (ok, reason, state_after). Used by add_block and by voting
        mechanisms (PBFT) that must validate a proposal before voting on it.
        """
        ok, reason = check_block_structure(block)
        if not ok:
            return False, reason, None
        header = block["header"]
        prev = header.get("prev")
        if prev not in self.blocks:
            return False, "unknown_parent", None
        if header.get("height") != self.height[prev] + 1:
            return False, "bad_height", None
        if len(block["txs"]) > self.max_block_txs:
            return False, "too_many_txs", None
        if check_proof:
            ok, reason = self.mech.verify_proof(block, self.blocks[prev], self)
            if not ok:
                return False, "proof:" + reason, None
        registry = issuer_registry(self.registry, self.state_at(prev))
        for tx in block["txs"]:
            if tx.get("id") in self.sig_verified:
                continue
            ok, reason = check_tx_stateless(tx, registry, self.chain_id)
            if not ok:
                return False, "tx:" + reason, None
            self.sig_verified.add(tx["id"])
        state = self.state_at(prev).copy()
        ok, reason = self._apply_block(state, block)
        if not ok:
            return False, "tx_state:" + reason, None
        return True, "ok", state

    def missing_ancestor(self, block_id_or_prev):
        """Follow `prev` links through the orphan pool and return the id of the oldest
        block that is still missing (neither in the tree nor waiting as an orphan)."""
        waiting = {b["id"]: b for lst in self.orphans.values() for b in lst}
        cur, steps = block_id_or_prev, 0
        while cur in waiting and steps < 10000:
            cur = waiting[cur]["header"]["prev"]
            steps += 1
        return cur

    def _add_one(self, block) -> dict:
        bid = block.get("id")
        res = {"id": bid, "status": None, "reason": "ok", "removed": [], "added": []}
        if bid in self.blocks:
            res["status"] = "duplicate"
            return res
        prev = block.get("header", {}).get("prev") if isinstance(block, dict) else None
        if prev is not None and prev not in self.blocks:
            ok, reason = check_block_structure(block)
            if not ok:
                res.update(status="rejected", reason=reason)
                return res
            if bid not in [b["id"] for b in self.orphans[prev]]:
                self.orphans[prev].append(block)
            res["status"] = "orphan"
            return res
        ok, reason, state = self.check_block(block)
        if not ok:
            res.update(status="rejected", reason=reason)
            return res
        header = block["header"]
        # accepted into the block tree
        self.blocks[bid] = block
        self.height[bid] = header["height"]
        self.score[bid] = self.score[prev] + self.mech.block_weight(block)
        self.children[prev].append(bid)
        self._cache_state(bid, state)
        if self.score[bid] > self.score[self.tip]:
            old_tip = self.tip
            self.tip = bid
            res["status"] = "best"
            res["removed"], res["added"] = self._diff(old_tip, bid)
        else:
            res["status"] = "side"
        return res

    def _diff(self, old_tip, new_tip):
        """Blocks leaving and joining the best chain when the tip changes."""
        a, b = old_tip, new_tip
        removed, added = [], []
        while self.height[a] > self.height[b]:
            removed.append(a)
            a = self.blocks[a]["header"]["prev"]
        while self.height[b] > self.height[a]:
            added.append(b)
            b = self.blocks[b]["header"]["prev"]
        while a != b:
            removed.append(a)
            added.append(b)
            a = self.blocks[a]["header"]["prev"]
            b = self.blocks[b]["header"]["prev"]
        added.reverse()
        return removed, added
