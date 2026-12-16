"""Practical Byzantine Fault Tolerance (Castro & Liskov), controlled experimental implementation.

Defining characteristics preserved:
- a fixed set of n replicas tolerates f = floor((n-1)/3) Byzantine replicas;
  quorum q = 2f + 1;
- the primary of view v (replicas[v mod n]) proposes a block (PRE-PREPARE);
- replicas validate it and broadcast PREPARE; with q matching PREPAREs a
  replica is 'prepared' and broadcasts COMMIT; with q matching COMMITs the
  block is committed;
- a committed block carries its commit certificate (q signed COMMITs); any
  node can verify it, so committed blocks are FINAL immediately (no forks);
- VIEW CHANGE: if no progress within `view_timeout` while work is pending,
  replicas move to view v+1 (new primary). A replica that was prepared for the
  pending height includes that block, and the new primary must re-propose the
  prepared block with the highest view (the rule that keeps commits safe);
- every protocol message is signed by its sender (Ed25519).

Documented simplifications:
- no checkpoints / log garbage collection beyond the committed height;
- the NEW-VIEW step is implicit: each replica independently collects q
  VIEW-CHANGE messages instead of receiving a NEW-VIEW proof from the primary;
- lagging replicas catch up by fetching committed blocks (with certificates)
  from peers, rather than via the PBFT state-transfer protocol. Post-evaluation
  correction (2026-11-24, EXPERIMENT_LOG L-015): a lagging replica keeps fetching
  until its peer has no further block (it used to stop one block short), and an
  idle replica asks a peer for the next block every `idle_probe` seconds, so a
  restarted node also catches up while no new blocks are being produced;
- a block is proposed when transactions are waiting and at least
  `batch_timeout` seconds passed since the last commit (or the block is full).
"""
import asyncio
import time
from collections import defaultdict

from framework.crypto import verify
from framework.model import make_block, make_header

from .base import Mechanism as BaseMechanism
from .common import block_sig_ok, broadcast_unauthorized, byzantine_mode
from framework.canon import sha256_hex


class Mechanism(BaseMechanism):
    name = "pbft"

    def __init__(self, node, params):
        super().__init__(node, params)
        self.replicas = sorted(self.params.get("replicas") or node.validators)
        self.n = len(self.replicas)
        self.f = (self.n - 1) // 3
        self.q = 2 * self.f + 1
        self.batch_timeout = float(self.params.get("batch_timeout", 2.0))
        self.view_timeout = float(self.params.get("view_timeout", 8.0))
        self.view = 0
        self.proposals = {}                      # (v, h) -> validated block
        self.prepares = defaultdict(dict)        # (v, h, id) -> {replica: sig}
        self.commits = defaultdict(dict)
        self.prepared = {}                       # h -> (v, block)
        self.sent_commit = set()
        self.proposed = set()
        self.viewchanges = defaultdict(dict)     # new view -> {replica: msg}
        self.reproposal = {}                     # h -> block the new primary must re-propose
        self.in_view_change = False
        self.vc_target = 0
        self.vc_started = 0.0
        self.last_progress = time.time()
        self.last_commit_time = 0.0
        self.max_seen_h = 0
        self.sync_peer = None
        self.last_sync_req = 0.0
        self.catching_up = False                 # L-015: fetching missed blocks from a peer
        self.idle_probe = float(self.params.get("idle_probe", 5.0))
        self.last_idle_probe = 0.0
        self.probe_i = 0
        self.counts = defaultdict(int)
        self.last_unauthorized = 0.0
        self.was_pending = False

    def primary(self, v):
        return self.replicas[v % self.n]

    @staticmethod
    def _content(kind, v, h, bid):
        return f"{kind}|{v}|{h}|{bid}".encode()

    def _sign(self, kind, v, h, bid):
        return self.node.keys.sign(self._content(kind, v, h, bid))

    def _sig_ok(self, sender, kind, v, h, bid, sig):
        pub = self.node.validators.get(sender)
        return (sender in self.replicas and bool(pub) and isinstance(sig, str)
                and verify(pub, self._content(kind, v, h, bid), sig))

    async def _broadcast(self, msg):
        msg = dict(msg, t="pbft", **{"from": self.node.name})
        await self.node.net.broadcast(msg)

    # --------------------------------------------------------- certificates
    def verify_proof(self, block, parent, chain):
        cert = block.get("cert")
        if not isinstance(cert, dict):
            return False, "missing_commit_certificate"
        if not block_sig_ok(block, self.node.validators):
            return False, "bad_block_signature"
        h, bid, v = block["header"]["height"], block["id"], cert.get("v")
        good = {s for s, sig in cert.get("commits", {}).items()
                if self._sig_ok(s, "commit", v, h, bid, sig)}
        if len(good) < self.q:
            return False, "insufficient_commits"
        return True, "ok"

    def final_height(self, chain):
        return chain.tip_height()          # committed = final

    # ------------------------------------------------------------- messages
    async def on_message(self, msg, reply):
        if msg.get("t") != "pbft":
            return
        sender, kind = msg.get("from"), msg.get("k")
        v, h, bid, sig = msg.get("v"), msg.get("h"), msg.get("id"), msg.get("sig")
        if not isinstance(h, int) or not isinstance(v, int):
            return
        tip_h = self.node.chain.tip_height()
        if h > self.max_seen_h:
            self.max_seen_h = h
        if h == tip_h + 1:
            self.catching_up = False             # live consensus traffic: at the edge again
        if h > tip_h + 1:
            await self._maybe_sync(sender)
        if kind == "pp":
            if self._sig_ok(sender, "preprepare", v, h, bid, sig):
                await self._on_preprepare(v, msg.get("block"), sender)
        elif kind == "p":
            if self._sig_ok(sender, "prepare", v, h, bid, sig):
                self.prepares[(v, h, bid)][sender] = sig
                await self._check_prepared(v, h, bid)
        elif kind == "c":
            if self._sig_ok(sender, "commit", v, h, bid, sig):
                self.commits[(v, h, bid)][sender] = sig
                await self._check_committed(v, h, bid)
        elif kind == "vc":
            if self._sig_ok(sender, "viewchange", v, h, "-", sig):
                await self._on_viewchange(v, msg, sender)

    async def _on_preprepare(self, v, block, sender):
        node = self.node
        if not isinstance(block, dict) or v != self.view or self.in_view_change:
            return
        if sender != self.primary(v):
            node.log("pbft_reject", block.get("id", ""), "", "preprepare_not_from_primary")
            return
        h = block.get("header", {}).get("height")
        if h != node.chain.tip_height() + 1:
            return
        prev = self.proposals.get((v, h))
        if prev is not None:
            if prev["id"] != block["id"]:
                self.counts["equivocations_seen"] += 1
                node.log("pbft_equivocation", block["id"], h, sender)
            return
        if not block_sig_ok(block, node.validators):
            node.log("pbft_reject", block["id"], h, "bad_block_signature")
            return
        ok, reason, _ = node.chain.check_block(block, check_proof=False)
        if not ok:
            node.log("pbft_reject", block["id"], h, reason)
            return
        self.proposals[(v, h)] = block
        node.log("pbft_preprepare", block["id"], h, f"v={v};from={sender}")
        sig = self._sign("prepare", v, h, block["id"])
        self.prepares[(v, h, block["id"])][node.name] = sig
        await self._broadcast({"k": "p", "v": v, "h": h, "id": block["id"], "sig": sig})
        if byzantine_mode(self) == "double_sign":
            # attack: also sign a PREPARE for a different block id at the same (view, height)
            fake = sha256_hex((block["id"] + "/conflict").encode())
            await self._broadcast({"k": "p", "v": v, "h": h, "id": fake,
                                   "sig": self._sign("prepare", v, h, fake)})
            node.log("byzantine_action", block["id"], h, f"double_sign_prepare;conflict={fake}")
            node.counters["byzantine_actions"] = node.counters.get("byzantine_actions", 0) + 1
        await self._check_prepared(v, h, block["id"])

    async def _check_prepared(self, v, h, bid):
        block = self.proposals.get((v, h))
        if (block is None or block["id"] != bid or (v, h) in self.sent_commit
                or len(self.prepares[(v, h, bid)]) < self.q):
            return
        self.sent_commit.add((v, h))
        self.prepared[h] = (v, block)
        self.node.log("pbft_prepared", bid, h, f"v={v}")
        sig = self._sign("commit", v, h, bid)
        self.commits[(v, h, bid)][self.node.name] = sig
        await self._broadcast({"k": "c", "v": v, "h": h, "id": bid, "sig": sig})
        await self._check_committed(v, h, bid)

    async def _check_committed(self, v, h, bid):
        node = self.node
        if h != node.chain.tip_height() + 1 or len(self.commits[(v, h, bid)]) < self.q:
            return
        block = self.proposals.get((v, h))
        if block is None:
            pv = self.prepared.get(h)
            block = pv[1] if pv and pv[1]["id"] == bid else None
        if block is None or block["id"] != bid:
            return                                  # we never saw the block: sync later
        cert = {"v": v, "commits": dict(list(self.commits[(v, h, bid)].items())[: self.q])}
        await node.deliver_block(dict(block, cert=cert), f"pbft_commit;v={v}")

    # --------------------------------------------------------- view change
    async def _start_view_change(self, nv):
        node = self.node
        self.in_view_change, self.vc_target, self.vc_started = True, nv, time.time()
        h = node.chain.tip_height() + 1
        prep = self.prepared.get(h)
        msg = {"k": "vc", "v": nv, "h": h, "id": "-", "sig": self._sign("viewchange", nv, h, "-")}
        if prep:
            msg["prep_v"], msg["prep_block"] = prep[0], prep[1]
        node.log("pbft_view_change_start", "", h, f"to_view={nv}")
        self.viewchanges[nv][node.name] = msg
        await self._broadcast(msg)
        await self._try_enter_view(nv)

    async def _on_viewchange(self, nv, msg, sender):
        if nv <= self.view:
            return
        self.viewchanges[nv][sender] = msg
        # liveness rule: join a view change that f+1 replicas already started
        if (len(self.viewchanges[nv]) >= self.f + 1 and
                not (self.in_view_change and self.vc_target >= nv)):
            await self._start_view_change(nv)
        await self._try_enter_view(nv)

    async def _try_enter_view(self, nv):
        if nv <= self.view or len(self.viewchanges[nv]) < self.q:
            return
        node = self.node
        h = node.chain.tip_height() + 1
        best = None
        for m in self.viewchanges[nv].values():
            if m.get("h") == h and isinstance(m.get("prep_block"), dict):
                if best is None or m["prep_v"] > best[0]:
                    best = (m["prep_v"], m["prep_block"])
        if best:
            self.reproposal[h] = best[1]
        self.view, self.in_view_change = nv, False
        self.last_progress = time.time()
        self.counts["view_changes"] += 1
        node.log("pbft_new_view", "", h, f"view={nv};primary={self.primary(nv)};"
                                         f"reproposal={'yes' if best else 'no'}")

    # ----------------------------------------------------------------- sync
    async def _maybe_sync(self, peer):
        now = time.time()
        if peer and now - self.last_sync_req > 0.5:
            self.last_sync_req, self.sync_peer = now, peer
            self.catching_up = True
            await self.node.net.send(peer, {"t": "getheight", "h": self.node.chain.tip_height() + 1,
                                            "from": self.node.name})

    def on_best_change(self, added):
        tip_h = self.node.chain.tip_height()
        self.last_progress = self.last_commit_time = time.time()
        self.in_view_change = False if self.view >= self.vc_target else self.in_view_change
        for d in (self.proposals,):
            for key in [k for k in d if k[1] <= tip_h]:
                d.pop(key)
        for d in (self.prepares, self.commits):
            for key in [k for k in d if k[1] <= tip_h]:
                d.pop(key)
        for hh in [x for x in self.prepared if x <= tip_h]:
            self.prepared.pop(hh)
        for hh in [x for x in self.reproposal if x <= tip_h]:
            self.reproposal.pop(hh)
        # keep fetching while behind; while catching up, also ask for the block at the
        # highest height seen and beyond, until the peer has none (L-015)
        if self.sync_peer and (self.max_seen_h > tip_h + 1 or self.catching_up):
            self.last_sync_req = 0.0
            asyncio.get_event_loop().create_task(self._maybe_sync(self.sync_peer))

    async def _unauthorized_proposal(self, h, now):
        """Attack: propose although not the primary/proposer, and also push the block
        with a forged certificate that carries only this node's own commit."""
        node = self.node
        self.last_unauthorized = now
        tip, height, txs = node.build_candidate()
        if not txs:
            return
        header = make_header(height, tip, txs, now, node.name, self.header_mech(height))
        block = node.sign_block(make_block(header, txs))
        await self._broadcast({"k": "pp", "v": self.view, "h": h, "id": block["id"], "block": block,
                               "sig": self._sign("preprepare", self.view, h, block["id"])})
        forged = dict(block, cert={"v": self.view, "commits": {
            node.name: self._sign("commit", self.view, h, block["id"])}})
        await broadcast_unauthorized(node, forged, "unauthorized_proposal+forged_certificate")

    def header_mech(self, height):
        """Consensus fields put in a proposed block header (extended by the hybrid)."""
        return {"view": self.view}

    # ------------------------------------------------------------ main loop
    async def run(self):
        node = self.node
        while True:
            await asyncio.sleep(0.05)
            now = time.time()
            h = node.chain.tip_height() + 1
            if byzantine_mode(self) == "unauthorized" and node.mempool and \
                    now - self.last_unauthorized >= self.batch_timeout:
                await self._unauthorized_proposal(h, now)
            pending = len(node.mempool) > 0 or (self.view, h) in self.proposals
            if not self.in_view_change and node.name == self.primary(self.view) \
                    and (self.view, h) not in self.proposed:
                block = self.reproposal.get(h)
                if block is None and node.mempool and (
                        now - self.last_commit_time >= self.batch_timeout
                        or len(node.mempool) >= node.chain.max_block_txs):
                    tip, height, txs = node.build_candidate()
                    if txs:
                        header = make_header(height, tip, txs, now, node.name, self.header_mech(height))
                        block = node.sign_block(make_block(header, txs))
                if block is not None:
                    self.proposed.add((self.view, h))
                    sig = self._sign("preprepare", self.view, h, block["id"])
                    node.log("block_produced", block["id"], h, f"txs={len(block['txs'])};v={self.view}")
                    node.counters["blocks_produced"] += 1
                    await self._broadcast({"k": "pp", "v": self.view, "h": h, "id": block["id"],
                                           "block": block, "sig": sig})
                    await self._on_preprepare(self.view, block, node.name)
            if pending and not self.was_pending:
                # the view-change timer starts when work appears (as in Castro & Liskov's
                # PBFT, where a backup starts its timer on receiving a request), not at
                # start-up or after an idle period; fixed 2026-11-23, see EXPERIMENT_LOG D-005
                self.last_progress = now
            self.was_pending = pending
            if pending and not self.in_view_change and now - self.last_progress > self.view_timeout:
                await self._start_view_change(self.view + 1)
            elif self.in_view_change and now - self.vc_started > self.view_timeout:
                await self._start_view_change(self.vc_target + 1)
            elif not pending and not self.in_view_change and self.idle_probe > 0 and \
                    now - max(self.last_commit_time, self.last_idle_probe) >= self.idle_probe:
                await self._idle_probe(now)

    async def _idle_probe(self, now):
        """L-015: with no committed block for `idle_probe` seconds and nothing pending,
        ask the next peer (in turn) for the block after our tip. A peer that has it
        sends it (with its certificate); one that does not, ignores the request."""
        peers = [p for p in sorted(self.node.validators) if p != self.node.name]
        if not peers:
            return
        self.last_idle_probe = now
        peer = peers[self.probe_i % len(peers)]
        self.probe_i += 1
        self.last_sync_req = 0.0
        await self._maybe_sync(peer)

    def stats(self):
        return dict(self.counts, view=self.view, n=self.n, f=self.f)
