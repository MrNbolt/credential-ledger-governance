"""A blockchain node: one independent process (one Docker container).

Run:  python -m framework.node --config path/to/node-01.json

The node owns its identity, mempool, block tree, ledger state and logs. It
talks to other nodes only through the network. Which consensus mechanism it
runs is chosen by the config and loaded from mechanisms/<name>.py.
"""
import argparse
import asyncio
import importlib
import json
import os
import signal
import time
from collections import OrderedDict

from .canon import hash_obj
from .chain import Chain
from .crypto import KeyPair
from .metrics import Metrics
from . import SOFTWARE_VERSION
from .model import check_tx_stateless, issuer_registry, make_block, make_header
from .network import Network
from .state import TEMPORARY_REASONS, State


def build_genesis_block(genesis: dict) -> dict:
    header = make_header(0, "0" * 64, [], genesis["time"], "genesis",
                         {"chain_id": genesis["chain_id"], "config_hash": hash_obj(genesis)})
    return make_block(header, [])


class Node:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.name = cfg["name"]
        self.keys = KeyPair.from_seed_text(f"{cfg['key_seed']}/{self.name}")
        with open(cfg["genesis_path"]) as f:
            self.genesis = json.load(f)
        self.validators = self.genesis.get("validators", {})   # node name -> public key
        # signer registry: institutions (credential txs) + nodes (governance votes)
        self.registry = {**self.genesis["registry"], **self.validators,
                         **self.genesis.get("voters", {})}
        self.metrics = Metrics(cfg["out_dir"], self.name)
        mech_mod = importlib.import_module(f"mechanisms.{cfg['mechanism']}")
        self.mech = mech_mod.Mechanism(self, cfg.get("mech_params", {}))
        genesis_state = State(self.genesis.get("balances", {}))
        self.mech.init_genesis_state(genesis_state)
        self.chain = Chain(build_genesis_block(self.genesis), genesis_state,
                           self.mech, self.registry, cfg.get("max_block_txs", 500))
        self.mempool = OrderedDict()      # tx_id -> tx
        self.mempool_time = {}            # tx_id -> time added
        self.mempool_ttl = cfg.get("mempool_ttl", 120)
        self.seen_tx = set()
        self.seen_blocks = set()
        self.tx_block = {}                # tx_id -> block id on the current best chain
        self.final_height = 0
        self.final_ids = {}               # height -> block id that became final
        self.final_tx_count = 0
        self.final_cred_tx_count = 0
        self.counters = {"tx_accepted": 0, "tx_rejected": 0, "blocks_produced": 0,
                         "blocks_rejected": 0, "reorgs": 0, "finality_violations": 0}
        peers = {p: tuple(a) for p, a in cfg["peers"].items()}
        self.net = Network(self.name, cfg.get("listen_host", "0.0.0.0"), cfg["port"], peers,
                           self.handle, lambda ev, info: self.metrics.event(ev, info=info),
                           delay_s=cfg.get("net_delay_ms", 0) / 1000.0,
                           loss=cfg.get("net_loss", 0.0), loss_seed=cfg.get("key_seed", ""))
        self.stop_event = asyncio.Event()
        self.started = time.time()

    def log(self, event, obj_id="", height="", info=""):
        self.metrics.event(event, obj_id, height, info)

    # ------------------------------------------------------------------ run
    async def run(self):
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, self.stop_event.set)
            except (NotImplementedError, RuntimeError):
                pass
        if self.metrics.restarted:
            self.log("node_restart", self.keys.pub_hex, 0, "state lost; resynchronising from peers")
        self.log("node_start", self.keys.pub_hex, 0,
                 f"mechanism={self.cfg['mechanism']};genesis={self.chain.genesis_id};"
                 f"{self.metrics.diagnostics}")
        await self.net.start()
        tasks = [asyncio.create_task(self.metrics.sampler(self)),
                 asyncio.create_task(self._mempool_expiry()),
                 asyncio.create_task(self._start_mechanism())]
        await self.stop_event.wait()
        self.log("node_stop", "", self.chain.tip_height())
        for t in tasks:
            t.cancel()
        await self.net.stop()
        self.metrics.sample(self)
        self._write_final_state()
        self.metrics.close()

    async def _start_mechanism(self):
        # wait until connected to all peers (or a timeout) so all nodes start together
        deadline = time.time() + self.cfg.get("peer_wait", 30)
        while len(self.net.connected_peers()) < len(self.net.peers) and time.time() < deadline:
            await asyncio.sleep(0.2)
        self.log("mechanism_start", "", 0, f"peers={len(self.net.connected_peers())}")
        await self.mech.run()

    def _write_final_state(self):
        path = self.chain.best_path()
        final_id = path[self.final_height] if self.final_height < len(path) else ""
        out = {
            "node": self.name, "pub": self.keys.pub_hex,
            "tip": self.chain.tip, "height": self.chain.tip_height(),
            "final_height": self.final_height, "final_block": final_id,
            "state_hash_tip": self.chain.state_at(self.chain.tip).state_hash(),
            "state_hash_final": self.chain.state_at(final_id).state_hash() if final_id else "",
            "best_path_hash": hash_obj(path), "blocks_known": len(self.chain.blocks),
            "mempool": len(self.mempool), "committed_tx": len(self.tx_block),
            "final_tx": self.final_tx_count, "counters": self.counters,
            "mechanism_stats": self.mech.stats(),
            "app_bytes_sent": self.net.bytes_sent, "app_bytes_recv": self.net.bytes_recv,
            "app_msgs_dropped": self.net.msgs_dropped,
            "runtime_s": round(time.time() - self.started, 3),
        }
        with open(os.path.join(self.cfg["out_dir"], "final_state.json"), "w") as f:
            json.dump(out, f, indent=2)
        with open(os.path.join(self.cfg["out_dir"], "best_chain.json"), "w") as f:
            json.dump([{"height": self.chain.height[b], "id": b,
                        "proposer": self.chain.blocks[b]["header"]["proposer"],
                        "time": self.chain.blocks[b]["header"]["time"],
                        "n_tx": len(self.chain.blocks[b]["txs"])} for b in path], f)
        if self.cfg.get("dump_chain"):
            # full blocks of the best chain, for the independent audit tool
            # (governance/audit_chain.py). Written once at shutdown; off in earlier runs.
            with open(os.path.join(self.cfg["out_dir"], "chain_blocks.json"), "w") as f:
                json.dump([self.chain.blocks[b] for b in path[1:]], f)

    # ------------------------------------------------------------ messages
    async def handle(self, msg, reply):
        t = msg.get("t")
        if t == "tx":
            await self.receive_tx(msg.get("tx"), source=msg.get("from"))
        elif t == "submit":
            ok, reason = await self.receive_tx(msg.get("tx"), source="client")
            await reply({"ok": ok, "reason": reason, "node": self.name})
        elif t == "block":
            await self.receive_block(msg.get("block"), source=msg.get("from"))
        elif t == "getblock":
            blk = self.chain.blocks.get(msg.get("id"))
            if blk is not None and msg.get("from"):
                await self.net.send(msg["from"], {"t": "block", "block": blk, "from": self.name})
        elif t == "getheight":
            path = self.chain.best_path()
            h = msg.get("h", -1)
            if 0 < h < len(path) and msg.get("from"):
                await self.net.send(msg["from"], {"t": "block", "block": self.chain.blocks[path[h]],
                                                  "from": self.name})
        elif t == "query":
            await reply(self.query(msg.get("cred_id"), msg.get("doc_hash")))
        elif t == "status":
            await reply(self.status(full=msg.get("full", False)))
        elif t == "txstatus":
            await reply(self.tx_status(msg.get("id")))
        elif t == "recent":
            await reply(self.recent_blocks(msg.get("n", 8)))
        else:
            await self.mech.on_message(msg, reply)

    # -------------------------------------------------------- transactions
    async def receive_tx(self, tx, source):
        tid = tx.get("id") if isinstance(tx, dict) else None
        if tid in self.seen_tx:
            if source == "client":
                self.log("tx_rejected", tid, "", "duplicate_seen")
                self.counters["tx_rejected"] += 1
            return False, "duplicate_seen"
        if tid:
            self.seen_tx.add(tid)
        ok, reason = check_tx_stateless(
            tx, issuer_registry(self.registry, self.chain.state_at(self.chain.tip)),
            self.genesis["chain_id"])
        if not ok:
            self.log("tx_rejected", tid or "", "", reason)
            self.counters["tx_rejected"] += 1
            return False, reason
        ok, reason = self.chain.state_at(self.chain.tip).check_tx(tx)
        if not ok and reason not in TEMPORARY_REASONS:
            self.log("tx_rejected", tid, "", reason)
            self.counters["tx_rejected"] += 1
            return False, reason
        self.chain.sig_verified.add(tid)
        self.mempool[tid] = tx
        self.mempool_time[tid] = time.time()
        self.counters["tx_accepted"] += 1
        self.log("tx_accepted", tid, "", f"{source}{'' if ok else ';pending:' + reason}")
        await self.net.broadcast({"t": "tx", "tx": tx, "from": self.name},
                                 exclude=source)
        return True, "accepted" if ok else "pending"

    def build_candidate(self):
        """Pick mempool transactions valid on top of the current tip."""
        tip = self.chain.tip
        height = self.chain.tip_height() + 1
        state = self.chain.state_at(tip).copy()
        txs = []
        for tid, tx in list(self.mempool.items()):
            if len(txs) >= self.chain.max_block_txs:
                break
            ok, reason = state.apply_tx(tx, height)
            if ok:
                txs.append(tx)
            elif reason not in TEMPORARY_REASONS:
                self._drop(tid, reason)
        return tip, height, txs

    def _drop(self, tid, reason):
        if self.mempool.pop(tid, None) is not None:
            self.mempool_time.pop(tid, None)
            self.log("tx_dropped", tid, "", reason)

    async def _mempool_expiry(self):
        while True:
            await asyncio.sleep(5)
            now = time.time()
            for tid, t0 in list(self.mempool_time.items()):
                if now - t0 > self.mempool_ttl:
                    self._drop(tid, "expired")

    # --------------------------------------------------------------- blocks
    async def submit_own_block(self, block):
        self.counters["blocks_produced"] += 1
        self.seen_blocks.add(block["id"])
        self.log("block_produced", block["id"], block["header"]["height"],
                 f"txs={len(block['txs'])}")
        results = self.chain.add_block(block)
        accepted = self._process_results(results, "self")
        if accepted:
            await self.net.broadcast({"t": "block", "block": block, "from": self.name})

    async def deliver_block(self, block, label):
        """Insert a block decided by a voting protocol (e.g. PBFT commit). No gossip:
        every replica commits the block itself after collecting the votes."""
        self.seen_blocks.add(block["id"])
        results = self.chain.add_block(block)
        self.log("block_delivered", block["id"], block["header"]["height"], label)
        return self._process_results(results, label)

    async def receive_block(self, block, source):
        bid = block.get("id") if isinstance(block, dict) else None
        if bid in self.seen_blocks:
            prev = block.get("header", {}).get("prev")
            if source and prev and prev not in self.chain.blocks:
                # an orphan seen before: its earlier parent request may have been lost
                # (e.g. sent on a connection that died in a partition); ask again for
                # the oldest missing ancestor so catch-up cannot stall
                await self.net.send(source, {"t": "getblock",
                                             "id": self.chain.missing_ancestor(prev),
                                             "from": self.name})
            return
        if bid:
            self.seen_blocks.add(bid)
        self.log("block_received", bid or "", block.get("header", {}).get("height", ""),
                 source or "")
        self.mech.on_block_received(block)
        results = self.chain.add_block(block)
        self._process_results(results, source)
        if results[0]["status"] == "rejected" and bid:
            # forget rejected blocks: the block id does not cover a BFT certificate,
            # so a forged copy must not stop the genuine copy being accepted later
            self.seen_blocks.discard(bid)
        for r in results:
            if r["status"] in ("best", "side") and getattr(self.mech, "regossip_blocks", True):
                await self.net.broadcast({"t": "block", "block": self.chain.blocks[r["id"]],
                                          "from": self.name}, exclude=source)
        if results[0]["status"] == "orphan" and source:
            # request the oldest missing ancestor, not just the parent: every new block
            # then retries the gap, so one lost request cannot stall synchronisation
            await self.net.send(source, {"t": "getblock",
                                         "id": self.chain.missing_ancestor(block["header"]["prev"]),
                                         "from": self.name})

    def _process_results(self, results, source):
        accepted = False
        for r in results:
            st = r["status"]
            h = self.chain.height.get(r["id"], "")
            if st == "rejected":
                self.counters["blocks_rejected"] += 1
                self.log("block_rejected", r["id"], h, r["reason"])
            elif st == "orphan":
                self.log("block_orphan", r["id"], h, source or "")
            elif st == "side":
                accepted = True
                self.log("block_accepted", r["id"], h, "side")
            elif st == "best":
                accepted = True
                self.log("block_accepted", r["id"], h, "best")
                self._on_best_change(r["removed"], r["added"])
        return accepted

    def _on_best_change(self, removed, added):
        if removed:
            self.counters["reorgs"] += 1
            self.log("reorg", self.chain.tip, self.chain.tip_height(),
                     f"depth={len(removed)}")
            for bid in removed:
                h = self.chain.height[bid]
                if self.final_ids.get(h) == bid:
                    self.counters["finality_violations"] += 1
                    self.log("finality_violation", bid, h, "")
                for tx in self.chain.blocks[bid]["txs"]:
                    self.tx_block.pop(tx["id"], None)
                    self.mempool[tx["id"]] = tx
                    self.mempool_time[tx["id"]] = time.time()
                    self.log("tx_uncommit", tx["id"], h, bid)
        for bid in added:
            h = self.chain.height[bid]
            for tx in self.chain.blocks[bid]["txs"]:
                self.mempool.pop(tx["id"], None)
                self.mempool_time.pop(tx["id"], None)
                self.tx_block[tx["id"]] = bid
                self.log("tx_commit", tx["id"], h, bid)
        # drop mempool entries that the new tip made permanently invalid
        state = self.chain.state_at(self.chain.tip)
        for tid, tx in list(self.mempool.items()):
            ok, reason = state.check_tx(tx)
            if not ok and reason not in TEMPORARY_REASONS:
                self._drop(tid, reason)
        self._update_finality()
        self.mech.on_best_change(added)

    def sign_block(self, block):
        """Proposer signature over the block id (used by identity-based mechanisms)."""
        block["sig"] = self.keys.sign(block["id"].encode())
        return block

    def _update_finality(self):
        fh = min(self.mech.final_height(self.chain), self.chain.tip_height())
        if fh <= self.final_height:
            return
        path = self.chain.best_path()
        for h in range(self.final_height + 1, fh + 1):
            bid = path[h]
            self.final_ids[h] = bid
            self.log("block_final", bid, h, "")
            for tx in self.chain.blocks[bid]["txs"]:
                self.final_tx_count += 1
                if tx.get("type") in ("ISSUE", "REVOKE"):
                    self.final_cred_tx_count += 1   # credential workload only (not VOTE)
                self.log("tx_final", tx["id"], h, bid)
        self.final_height = fh

    # --------------------------------------------------------------- queries
    def tx_status(self, tx_id, depth=2000):
        """Is a transaction in the best chain, and is that block final? (used by the
        verification platform; scans the newest `depth` blocks)"""
        path = self.chain.best_path()
        for h in range(len(path) - 1, max(0, len(path) - 1 - depth), -1):
            if any(t.get("id") == tx_id for t in self.chain.blocks[path[h]]["txs"]):
                return {"id": tx_id, "height": h, "final": h <= self.final_height,
                        "node": self.name}
        return {"id": tx_id, "height": None, "final": False, "node": self.name,
                "in_mempool": tx_id in self.mempool}

    def query(self, cred_id, doc_hash):
        """Credential verification: a read of local state, not a transaction."""
        state = self.chain.state_at(self.chain.tip)
        cred = state.credentials.get(cred_id)
        if cred is None:
            result = "unknown"
        elif cred["hash"] != doc_hash:
            result = "hash_mismatch"
        elif cred["status"] == "revoked":
            result = "revoked"
        else:
            result = "valid"
        out = {"result": result, "node": self.name, "height": self.chain.tip_height(),
               "final": bool(cred) and cred["height"] <= self.final_height}
        if cred is not None and result != "hash_mismatch":
            # verification log for verifiers (GOVERNANCE_FRAMEWORK 7): who issued it, in
            # which block height, and why it was revoked (if a reason code was given)
            out["issuer"], out["issued_height"] = cred["issuer"], cred["height"]
            for k in ("ctype", "revoke_reason", "revoked_by", "revoke_height"):
                if k in cred:
                    out[k] = cred[k]
            susp = state.mech_data.get("issuer_suspended", {}).get(cred["issuer"])
            if susp:
                # the issuer's key was frozen (e.g. after a compromise): verifiers are warned
                out["issuer_suspended_at"] = susp["height"]
        return out

    def recent_blocks(self, n=8):
        """Read-only summary of the newest blocks on the best chain (platform network
        panel). Added after the experiments (D27); it does not touch consensus state."""
        n = n if isinstance(n, int) and not isinstance(n, bool) else 8
        n = max(1, min(n, 30))
        path = self.chain.best_path()
        blocks = []
        for h in range(len(path) - 1, max(0, len(path) - 1 - n), -1):
            blk = self.chain.blocks[path[h]]
            kinds = {}
            for tx in blk["txs"]:
                k = str(tx.get("type", "?"))
                kinds[k] = kinds.get(k, 0) + 1
            blocks.append({"height": h, "id": blk["id"][:12], "proposer": blk["header"].get("proposer"),
                           "time": blk["header"].get("time"), "txs": len(blk["txs"]), "kinds": kinds,
                           "final": h <= self.final_height})
        return {"node": self.name, "blocks": blocks}

    def status(self, full=False):
        out = {"node": self.name, "height": self.chain.tip_height(), "tip": self.chain.tip,
               "final_height": self.final_height, "mempool": len(self.mempool),
               "committed_tx": len(self.tx_block), "final_tx": self.final_tx_count,
               "final_cred_tx": self.final_cred_tx_count,
               "peers": len(self.net.connected_peers()), "version": SOFTWARE_VERSION}
        if full:
            out["state_hash_tip"] = self.chain.state_at(self.chain.tip).state_hash()
        return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", required=True)
    args = ap.parse_args()
    with open(args.config) as f:
        cfg = json.load(f)
    asyncio.run(Node(cfg).run())


if __name__ == "__main__":
    main()
