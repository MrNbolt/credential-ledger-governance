"""Helpers shared by the identity/stake-based mechanisms (PoS, DPoS, PoA, PBFT)."""
import asyncio
import hashlib
import time

from framework.crypto import verify


class SlotClock:
    """Divides time into fixed slots counted from the genesis time.

    All containers share the host clock, so they agree on the current slot.
    """

    def __init__(self, t0: float, slot_time: float):
        self.t0, self.slot_time = t0, slot_time

    def slot_at(self, t: float) -> int:
        return int((t - self.t0) // self.slot_time)

    def slot_start(self, slot: int) -> float:
        return self.t0 + slot * self.slot_time

    async def sleep_until_next_slot(self) -> int:
        nxt = self.slot_at(time.time()) + 1
        await asyncio.sleep(max(0.0, self.slot_start(nxt) - time.time()))
        # timers can wake a little early; without this loop the next call would see the
        # old slot again and return `nxt` twice, so the node produced two blocks for one
        # slot (and PoS slashed the honest node). Fixed 2026-11-23, EXPERIMENT_LOG D-007.
        while self.slot_at(time.time()) < nxt:
            await asyncio.sleep(max(0.0005, self.slot_start(nxt) - time.time()))
        return nxt


def seeded_fraction(*parts) -> float:
    """Deterministic pseudo-random number in [0, 1) from the given parts."""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode()).hexdigest()
    return int(h, 16) / 2 ** 256


def weighted_pick(weights: dict, *seed_parts):
    """Pick a key with probability proportional to its weight (deterministic)."""
    items = sorted((k, w) for k, w in weights.items() if w > 0)
    total = sum(w for _, w in items)
    if total <= 0:
        return None
    r = seeded_fraction(*seed_parts) * total
    acc = 0
    for k, w in items:
        acc += w
        if r < acc:
            return k
    return items[-1][0]


def block_sig_ok(block, validators) -> bool:
    proposer = block["header"].get("proposer")
    pub = validators.get(proposer)
    return bool(pub) and "sig" in block and verify(pub, block["id"].encode(), block["sig"])


def stakes_from_state(state) -> dict:
    return {k[len("stake:"):]: v for k, v in state.balances.items() if k.startswith("stake:")}


def distinct_proposer_final_height(chain, threshold: int) -> int:
    """Highest block that `threshold` distinct proposers have built on (itself included).

    Used for DPoS 'last irreversible block' and the PoA majority rule.
    """
    seen = set()
    cur = chain.tip
    while cur != chain.genesis_id:
        seen.add(chain.blocks[cur]["header"]["proposer"])
        if len(seen) >= threshold:
            return chain.height[cur]
        cur = chain.blocks[cur]["header"]["prev"]
    return 0


# ------------------------------------------------------------------ Byzantine
# Attack behaviours for the security experiments (Batch 2). A node misbehaves only
# if the run's mech_params contain {"byzantine": {"<node name>": "<behaviour>"}}.
# Every attack action is logged as a `byzantine_action` event so that the outcome
# can be matched to the attack in the analysis.

def byzantine_mode(mech):
    return (mech.params.get("byzantine") or {}).get(mech.node.name)


def variant_block(node, block):
    """A second, conflicting block for the same height/slot, signed by the same node
    (it drops the last transaction, or changes the timestamp if there are none)."""
    from framework.model import make_block, make_header
    h = block["header"]
    txs = block["txs"][:-1] if block["txs"] else []
    header = make_header(h["height"], h["prev"], txs, h["time"] + 0.001, h["proposer"],
                         dict(h.get("mech", {})))
    return node.sign_block(make_block(header, txs))


async def send_split(node, a, b, label):
    """Equivocate: keep block a locally, send a to half of the peers and b to the rest."""
    node.seen_blocks.update({a["id"], b["id"]})
    node._process_results(node.chain.add_block(a), "self")
    node._process_results(node.chain.add_block(b), "self")   # so it can follow either branch
    peers = sorted(node.net.peers)
    half = len(peers) // 2
    for i, p in enumerate(peers):
        await node.net.send(p, {"t": "block", "block": a if i < half else b, "from": node.name})
    node.log("byzantine_action", a["id"], a["header"]["height"], f"{label};conflict={b['id']}")
    node.counters["byzantine_actions"] = node.counters.get("byzantine_actions", 0) + 1


async def broadcast_unauthorized(node, block, label):
    """Send a block this node is not entitled to produce to every peer."""
    await node.net.broadcast({"t": "block", "block": block, "from": node.name})
    node.log("byzantine_action", block["id"], block["header"]["height"], label)
    node.counters["byzantine_actions"] = node.counters.get("byzantine_actions", 0) + 1
