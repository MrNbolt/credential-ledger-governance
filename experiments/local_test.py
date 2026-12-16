"""LOCAL FUNCTIONAL TEST — NOT the experimental environment.

Starts N nodes as separate operating-system processes on 127.0.0.1 (no Docker),
runs the load generator, stops the nodes and summarises the run. Used to check
that the code works before running real experiments in Docker. Results from
this script must never be reported as experimental measurements: processes
share one machine without container isolation and resource numbers are
process-level only.

Usage: python -m experiments.local_test --mechanism pow --nodes 4 --dataset dataset/out/n100_seed1
"""
import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
import time

from experiments.config import build_run

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


async def _committee(addr):
    from client.loadgen import NodeConn
    name, (h, p) = next(iter(addr.items()))
    c = NodeConn(name, h, p)
    await c.connect(time.time() + 5)
    return (await c.request({"t": "hybrid_info"}, timeout=5))["committee"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mechanism", default="pow")
    ap.add_argument("--nodes", type=int, default=4)
    ap.add_argument("--dataset", required=True)
    ap.add_argument("--params", default="{}", help="JSON mechanism parameters")
    ap.add_argument("--rate", type=float, default=20)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--max_block_txs", type=int, default=500)
    ap.add_argument("--drain_timeout", type=float, default=240)
    ap.add_argument("--out", default="local_runs")
    ap.add_argument("--crash", default="", help="node,at_s,duration_s  e.g. node-01,10,15")
    ap.add_argument("--crash_committee", default="",
                    help="count,at_s: permanently crash that many current hybrid committee members")
    args = ap.parse_args()

    run_id = time.strftime("%Y%m%d-%H%M%S") + f"_LOCAL_{args.mechanism}_{args.nodes}n"
    run_dir = os.path.abspath(os.path.join(args.out, run_id))
    os.makedirs(run_dir)
    addr = build_run(run_dir, args.mechanism, args.nodes, args.dataset,
                     json.loads(args.params), args.seed, mode="local",
                     max_block_txs=args.max_block_txs)
    procs = []
    for name in addr:
        log = open(os.path.join(run_dir, f"{name}.stdout.log"), "w")
        procs.append(subprocess.Popen(
            [sys.executable, "-m", "framework.node", "--config",
             os.path.join(run_dir, "config", f"{name}.json")],
            cwd=REPO, stdout=log, stderr=subprocess.STDOUT))
    nodes_arg = ",".join(f"{n}={h}:{p}" for n, (h, p) in addr.items())
    cmd_client = [sys.executable, "-m", "client.loadgen", "--workload",
         os.path.join(args.dataset, "workload.jsonl"), "--queries",
         os.path.join(args.dataset, "queries.jsonl"), "--nodes", nodes_arg,
         "--rate", str(args.rate), "--seed", str(args.seed),
         "--drain_timeout", str(args.drain_timeout), "--governance", os.path.join(run_dir, "config", "governance.json"),
         "--gov_script", os.path.join(run_dir, "config", "gov_script.json"),
         *(["--drain_live_only"] if args.crash_committee else []),
         "--out", os.path.join(run_dir, "client")]
    client_p = subprocess.Popen(cmd_client, cwd=REPO)
    if args.crash:
        name, at, dur = args.crash.split(",")
        idx = list(addr).index(name)
        started = os.path.join(run_dir, "client", "client_started")
        while not os.path.exists(started):
            time.sleep(0.2)
        time.sleep(float(at))
        procs[idx].kill()
        print("crashed", name)
        time.sleep(float(dur))
        log = open(os.path.join(run_dir, f"{name}.stdout.log"), "a")
        procs[idx] = subprocess.Popen(
            [sys.executable, "-m", "framework.node", "--config",
             os.path.join(run_dir, "config", f"{name}.json")],
            cwd=REPO, stdout=log, stderr=subprocess.STDOUT)
        print("restarted", name)
    if args.crash_committee:
        count, at = args.crash_committee.split(",")
        started = os.path.join(run_dir, "client", "client_started")
        while not os.path.exists(started):
            time.sleep(0.2)
        time.sleep(float(at))
        committee = asyncio.run(_committee(addr))
        victims = committee[-int(count):]
        for v in victims:
            procs[list(addr).index(v)].kill()
        print("committee", committee, "crashed permanently", victims, flush=True)
    client_p.wait()
    client = client_p
    for p in procs:
        p.send_signal(signal.SIGTERM)
    for p in procs:
        try:
            p.wait(timeout=20)
        except subprocess.TimeoutExpired:
            p.kill()
    print("client exit code:", client.returncode)
    subprocess.run([sys.executable, "-m", "analysis.summarize_run", run_dir], cwd=REPO)
    print("run directory:", run_dir)


if __name__ == "__main__":
    main()
