"""Regression test for the idle catch-up defect found in the Docker demonstration (L-014).

    python -m tests.integration.catchup_idle_test [--code_dir DIR]

Scenario (hybrid, Approach C parameters, N = 4, so all 4 nodes are committee members, f = 1):
  1. 5 credentials are issued; all nodes finalise them;
  2. node-04 is killed; 5 more credentials are issued (3 of 4 members keep finalising);
  3. the chain goes idle; node-04 is restarted with its state lost (as `docker start`
     after `docker stop` in the demonstration);
  A. while the chain stays idle, node-04 must reach the same final height as node-01
     within 20 s;
  B. one more credential is issued; node-04 must then be at the same final height as
     node-01 (no one-block lag) within 10 s;
  C. at that height all four nodes report the same final block id.

Before the fix (commit fe60498 and earlier) A and B fail: node-04 stays at final height 0
while idle and, after the next block, ends one block behind. `--code_dir` runs the node
processes from another checkout (e.g. a copy of the old code) to show this.
Local processes on one machine: a functional regression test, not a measurement.
"""
import argparse
import asyncio
import json
import os
import signal
import subprocess
import sys
import time

from client.loadgen import NodeConn
from experiments.config import build_run

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
PARAMS = {"rotation_share": 1, "recovery": True, "t_stall": 60, "dump_chain": True}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--code_dir", default=REPO, help="checkout whose node code is run")
    ap.add_argument("--out", default=os.path.join(REPO, "local_runs", "catchup"))
    a = ap.parse_args()
    run_dir = os.path.join(a.out, time.strftime("%Y%m%d-%H%M%S") + "_catchup_4n")
    os.makedirs(run_dir)
    addr = build_run(run_dir, "hybrid", 4, "dataset/out/n500_seed1", PARAMS, 1, mode="local")
    txs = []
    with open(os.path.join(REPO, "dataset", "out", "n500_seed1", "workload.jsonl")) as f:
        for line in f:
            r = json.loads(line)
            if r["kind"] == "valid_issue":
                txs.append(r["tx"])
            if len(txs) == 11:
                break

    procs = {}

    def start(name):
        log = open(os.path.join(run_dir, f"{name}.stdout.log"), "a")
        procs[name] = subprocess.Popen([sys.executable, "-m", "framework.node", "--config",
                                        os.path.join(run_dir, "config", f"{name}.json")],
                                       cwd=a.code_dir, stdout=log, stderr=subprocess.STDOUT)

    for name in addr:
        start(name)

    async def scenario():
        conns = {n: NodeConn(n, h, int(p)) for n, (h, p) in addr.items()}

        async def status(n):
            try:
                return await conns[n].request({"t": "status"}, timeout=2)
            except OSError:
                return None

        async def finals():
            return {n: (await status(n) or {}).get("final_height") for n in sorted(conns)}

        async def submit(batch):
            for tx in batch:
                await conns["node-01"].request({"t": "submit", "tx": tx}, timeout=5)

        async def wait_until(cond, limit):
            t0 = time.time()
            while time.time() - t0 < limit:
                f = await finals()
                if cond(f):
                    return f, time.time() - t0
                await asyncio.sleep(0.5)
            return await finals(), None

        await asyncio.sleep(6)
        await submit(txs[:5])
        f, _ = await wait_until(lambda f: all(v and v >= 1 for v in f.values()), 30)
        print("after 5 credentials:", f)
        h_before = f["node-01"]

        procs["node-04"].send_signal(signal.SIGKILL)
        procs["node-04"].wait()
        await submit(txs[5:10])
        f, _ = await wait_until(lambda f: (f["node-01"] or 0) > h_before, 30)
        print("node-04 killed, 5 more credentials:", f)
        await asyncio.sleep(3)

        start("node-04")                     # state lost, as after docker stop / start
        f, took = await wait_until(lambda f: f["node-04"] is not None
                                   and f["node-04"] == f["node-01"], 20)
        res_a = took is not None
        print(f"A idle catch-up: {'PASS' if res_a else 'FAIL'}  {f}"
              + (f"  ({took:.1f} s)" if took is not None else ""))

        await submit(txs[10:11])
        top = f["node-01"]
        f, took = await wait_until(lambda f: (f["node-01"] or 0) > top
                                   and f["node-04"] == f["node-01"], 10)
        res_b = took is not None
        print(f"B no lag after the next block: {'PASS' if res_b else 'FAIL'}  {f}")

        sts = {n: await status(n) for n in sorted(conns)}
        h = min((s or {}).get("final_height", 0) for s in sts.values())
        ids = set()
        for n, s in sts.items():
            r = await conns[n].request({"t": "recent", "n": 30}, timeout=2) if s else {}
            ids.add(next((b["id"] for b in r.get("blocks", []) if b["height"] == h), None))
        res_c = len(ids) == 1 and None not in ids
        print(f"C same final block at height {h} on all nodes: {'PASS' if res_c else 'FAIL'}  {ids}")
        for c in conns.values():
            await c.close() if hasattr(c, "close") else None
        return res_a, res_b, res_c

    try:
        res = asyncio.run(scenario())
    finally:
        for p in procs.values():
            if p.poll() is None:
                p.send_signal(signal.SIGTERM)
        for p in procs.values():
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()
    out = {"run_dir": run_dir, "code_dir": a.code_dir, "A_idle_catchup": res[0],
           "B_no_lag_after_next_block": res[1], "C_same_final_block": res[2]}
    with open(os.path.join(run_dir, "catchup_result.json"), "w") as f:
        json.dump(out, f, indent=1)
    print("RESULT:", "PASS" if all(res) else "FAIL", json.dumps(out))
    sys.exit(0 if all(res) else 1)


if __name__ == "__main__":
    main()
