"""Load generator: replays a pre-signed credential workload against the nodes.

Phases
 1. wait until every node is reachable and connected to all its peers;
 2. submit each workload record at a fixed rate (seeded random node choice);
 3. drain: poll node status until every node reports the expected number of
    final transactions and an empty mempool (or a timeout);
 4. send credential verification queries and record answers and latency.

Outputs (in --out): submissions.csv, queries.csv, status_polls.csv,
client_summary.json, client_done (marker read by the experiment runner).
"""
import argparse
import asyncio
import csv
import json
import os
import random
import time


DOWN_BACKOFF = 2.0   # seconds a node is skipped after a failed request


class NodeConn:
    def __init__(self, name, host, port):
        self.name, self.host, self.port = name, host, port
        self.reader = self.writer = None
        self.lock = asyncio.Lock()
        self.down_until = 0.0

    async def connect(self, deadline):
        while time.time() < deadline:
            try:
                self.reader, self.writer = await asyncio.open_connection(
                    self.host, self.port, limit=64 * 1024 * 1024)
                return True
            except OSError:
                await asyncio.sleep(0.5)
        return False

    async def request(self, msg, timeout=30):
        """Send one request and wait for the reply. Reconnects once if the node was
        restarted (crash tests); raises OSError if the node is unreachable.

        The whole call, including waiting for this connection, is bounded by about
        `timeout`; after a failure the node is treated as unreachable for
        DOWN_BACKOFF seconds so later requests fail over at once instead of queueing."""
        if time.time() < self.down_until:
            raise OSError(f"{self.name} recently unreachable")
        try:
            return await asyncio.wait_for(self._request(msg, timeout), timeout + 3)
        except asyncio.TimeoutError as e:
            self.down_until = time.time() + DOWN_BACKOFF
            raise OSError(f"{self.name} request timed out") from e
        except OSError:
            self.down_until = time.time() + DOWN_BACKOFF
            raise

    async def _request(self, msg, timeout):
        async with self.lock:
            if self.writer is None:
                try:
                    self.reader, self.writer = await asyncio.wait_for(asyncio.open_connection(
                        self.host, self.port, limit=64 * 1024 * 1024), 2)
                except (OSError, asyncio.TimeoutError) as e:
                    raise OSError(f"{self.name} unreachable") from e
            try:
                self.writer.write((json.dumps(msg, separators=(",", ":")) + "\n").encode())
                await asyncio.wait_for(self.writer.drain(), timeout)
                line = await asyncio.wait_for(self.reader.readline(), timeout)
                if not line:
                    raise ConnectionError("closed")
                return json.loads(line)
            except asyncio.CancelledError:
                self._drop()           # a reply may still arrive: never reuse this stream
                raise
            except (OSError, ConnectionError, asyncio.TimeoutError, ValueError):
                self._drop()
                raise OSError(f"{self.name} request failed")

    def _drop(self):
        try:
            self.writer.close()
        except Exception:
            pass
        self.reader = self.writer = None


def load_jsonl(path):
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


async def main_async(args):
    os.makedirs(args.out, exist_ok=True)
    rng = random.Random(args.seed)
    conns = []
    for spec in args.nodes.split(","):
        name, addr = spec.split("=")
        host, port = addr.rsplit(":", 1)
        conns.append(NodeConn(name, host, int(port)))
    deadline = time.time() + args.connect_timeout
    for c in conns:
        if not await c.connect(deadline):
            raise SystemExit(f"cannot reach {c.name}")

    async def one_status(c):
        try:
            return await c.request({"t": "status"}, timeout=5)
        except OSError:
            return None          # node down (fault experiments)

    async def statuses():
        return await asyncio.gather(*(one_status(c) for c in conns))

    # 1. wait for full peer connectivity
    while time.time() < deadline:
        st = await statuses()
        if all(s is not None and s["peers"] >= len(conns) - 1 for s in st):
            break
        await asyncio.sleep(0.5)
    await asyncio.sleep(args.warmup)
    with open(os.path.join(args.out, "client_started"), "w") as f:
        f.write(str(time.time()))       # the runner times fault injection from this

    gov_stop, gov_task = asyncio.Event(), None
    if args.governance and os.path.exists(args.governance):
        # R2 monitor (Approach C): own connections, so it never queues behind submissions
        from client.governance import governance_loop
        gconns = [NodeConn(c.name, c.host, c.port) for c in conns]
        for c in gconns:
            await c.connect(time.time() + 10)
        gov_task = asyncio.create_task(governance_loop(gconns, args.governance, args.out, gov_stop))

    script_task = None
    if args.gov_script and os.path.exists(args.gov_script):
        # RO3 governance actions (client/gov_script.py), on their own connections
        from client.gov_script import run_script
        sconns = [NodeConn(c.name, c.host, c.port) for c in conns]
        for c in sconns:
            await c.connect(time.time() + 10)
        script_task = asyncio.create_task(run_script(sconns, args.gov_script, args.out, time.time()))

    records = load_jsonl(args.workload)
    queries = load_jsonl(args.queries)
    expected_final = sum(1 for r in records if r["expected"] == "accept")

    # 2. submissions at a fixed rate
    sub_rows = []
    t0 = time.time()

    async def submit(i, rec, conn, t_planned):
        """Submit to the chosen node; if it is unreachable (crash tests), fail over
        to the next nodes in order, as a real client would. Attempts are recorded."""
        t_send = time.time()
        start = conns.index(conn)
        ok, reason, used, attempts = None, "client_error:all_nodes_unreachable", conn, 0
        for k in range(len(conns)):
            c = conns[(start + k) % len(conns)]
            attempts += 1
            try:
                rep = await c.request({"t": "submit", "tx": rec["tx"]},
                                      timeout=args.submit_timeout)
                ok, reason, used = rep.get("ok"), rep.get("reason"), c
                break
            except OSError:
                continue
        sub_rows.append([i, rec["kind"], rec["expected"], rec["tx"]["id"], used.name,
                         f"{t_planned:.6f}", f"{t_send:.6f}", f"{time.time():.6f}", ok, reason,
                         attempts])

    tasks = []
    for i, rec in enumerate(records):
        t_planned = t0 + i / args.rate
        delay = t_planned - time.time()
        if delay > 0:
            await asyncio.sleep(delay)
        tasks.append(asyncio.create_task(submit(i, rec, rng.choice(conns), t_planned)))
    await asyncio.gather(*tasks)
    t_sub_end = time.time()

    # 3. drain: wait for finality on all nodes
    poll_rows = []
    drain_deadline = time.time() + args.drain_timeout
    reached = False
    while time.time() < drain_deadline:
        all_st = await statuses()
        now = time.time()
        st = [s for s in all_st if s is not None]
        for s in st:
            poll_rows.append([f"{now:.6f}", s["node"], s["height"], s["final_height"],
                              s["mempool"], s["committed_tx"], s["final_tx"]])
        # a node that is down is not finished (old behaviour), unless the run crashes
        # nodes permanently (--drain_live_only): then a majority of reachable nodes
        # must finish. Pending-but-never-valid transactions (e.g. revoke of an unknown
        # credential) stay in mempools until they expire, so the stop condition is
        # finality of the expected valid transactions only.
        if len(st) < len(all_st) and not (args.drain_live_only and len(st) * 2 > len(all_st)):
            await asyncio.sleep(1.0)
            continue
        if all(s.get("final_cred_tx", s["final_tx"]) >= expected_final for s in st):
            reached = True
            break
        await asyncio.sleep(1.0)
    if script_task is not None:
        await script_task            # the run lasts until the last governance action settles
    t_drain_end = time.time()
    if gov_task is not None:
        gov_stop.set()
        await gov_task

    # 4. verification queries
    q_rows = []
    for q in queries:
        conn = rng.choice(conns)
        # fail over to another node if the chosen one is down (as for submissions);
        # with every node up this is the earlier single request
        order = [conn] + [c for c in conns if c is not conn]
        t1 = time.time()
        rep = {"result": "node_unreachable", "final": False}
        for cand in order:
            try:
                rep = await cand.request({"t": "query", "cred_id": q["cred_id"],
                                          "doc_hash": q["doc_hash"]}, timeout=args.submit_timeout)
                conn = cand
                break
            except OSError:
                continue
        t2 = time.time()
        q_rows.append([q["kind"], q["cred_id"], conn.name, q["expected"], rep["result"],
                       rep["result"] == q["expected"], rep["final"], f"{(t2 - t1) * 1000:.3f}"])

    with open(os.path.join(args.out, "submissions.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["idx", "kind", "expected", "tx_id", "node", "t_planned", "t_send", "t_ack",
                    "ok", "reason", "attempts"])
        w.writerows(sorted(sub_rows, key=lambda r: r[0]))
    with open(os.path.join(args.out, "status_polls.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ts", "node", "height", "final_height", "mempool", "committed_tx", "final_tx"])
        w.writerows(poll_rows)
    with open(os.path.join(args.out, "queries.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["kind", "cred_id", "node", "expected", "result", "correct", "final",
                    "latency_ms"])
        w.writerows(q_rows)
    summary = {"n_submissions": len(records), "expected_final": expected_final,
               "rate_tx_per_s": args.rate, "t_start": t0, "t_submit_end": t_sub_end,
               "t_drain_end": t_drain_end, "drain_target_reached": reached,
               "n_queries": len(q_rows),
               "queries_correct": sum(1 for r in q_rows if r[5]),
               "final_status": await statuses()}
    with open(os.path.join(args.out, "client_summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    with open(os.path.join(args.out, "client_done"), "w") as f:
        f.write(str(time.time()))
    print(json.dumps({k: v for k, v in summary.items() if k != "final_status"}, indent=2))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workload", required=True)
    ap.add_argument("--queries", required=True)
    ap.add_argument("--nodes", required=True, help="name=host:port,name=host:port,...")
    ap.add_argument("--rate", type=float, default=20.0, help="submissions per second")
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--submit_timeout", type=float, default=5.0,
                    help="seconds before a submission fails over to the next node")
    ap.add_argument("--warmup", type=float, default=5.0)
    ap.add_argument("--connect_timeout", type=float, default=120.0)
    ap.add_argument("--drain_timeout", type=float, default=300.0)
    ap.add_argument("--out", required=True)
    ap.add_argument("--drain_live_only", action="store_true",
                    help="permanent-crash runs: judge drain on reachable nodes only")
    ap.add_argument("--governance", default="", help="governance.json for the R2 monitor")
    ap.add_argument("--gov_script", default="", help="gov_script.json: RO3 governance actions")
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
