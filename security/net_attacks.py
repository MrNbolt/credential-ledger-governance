"""Network-level attacks on a running hybrid network (SEC-3, SEC-4, SEC-5).

Runs two local networks one after the other (processes on one machine, hybrid
Approach C, N = 4, P1 workload at 10 tx/s): a BASELINE with no attack and an
ATTACK run, in which an outside process connected to node-01's port starts
10 s after the client and for 30 s:

  SEC-3 flood     sends junk transactions as fast as one connection allows:
                  half with a wrong id (tampered), half with a correct id but a
                  forged signature (costs the node a signature check each);
  SEC-4 malformed sends 200 lines that are not JSON and one 70 MB line (over the
                  64 MB message limit);
  SEC-5 forged    sends 400 forged consensus messages claiming to be node-02:
                  PREPARE / COMMIT for the current height with random signatures,
                  and 50 with a height of 10^9 (tests the "behind, must sync" path
                  that runs before the signature check), plus 20 forged blocks.

Compared: agreement, valid transactions final, median finality latency, node-01
resident memory, rejection counters. This is a functional test on one machine,
not a Docker measurement; the two runs are directly comparable with each other.

Usage: python -m security.net_attacks   → local_runs/security/<baseline|attack>/…,
       results summary in security/net_attacks_results.json
"""
import asyncio
import glob
import json
import os
import random
import subprocess
import sys
import threading
import time

from framework.crypto import KeyPair
from framework.model import make_tx

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PARAMS = {"rotation_share": 1, "recovery": True, "t_stall": 60, "dump_chain": True}


async def attack(host, port, stats, duration=30.0):
    rogue = KeyPair.from_seed_text("attacker")
    r, w = await asyncio.open_connection(host, port, limit=2 ** 20)

    async def send(obj_or_bytes):
        data = obj_or_bytes if isinstance(obj_or_bytes, bytes) else \
            (json.dumps(obj_or_bytes, separators=(",", ":")) + "\n").encode()
        w.write(data)
        await w.drain()

    # SEC-5 first, while the network is in normal operation
    for i in range(400):
        await send({"t": "pbft", "k": random.choice(["p", "c"]), "from": "node-02", "v": 0,
                    "h": random.randint(1, 40), "id": os.urandom(32).hex(),
                    "sig": os.urandom(64).hex()})
    for i in range(50):
        await send({"t": "pbft", "k": "p", "from": "node-02", "v": 0, "h": 10 ** 9,
                    "id": os.urandom(32).hex(), "sig": os.urandom(64).hex()})
    for i in range(20):
        await send({"t": "block", "from": "node-02", "block": {"id": os.urandom(32).hex(),
                    "header": {"height": 5, "prev": os.urandom(32).hex()}, "txs": []}})
    stats["forged_consensus_msgs"] = 450
    stats["forged_blocks"] = 20
    # SEC-4
    for i in range(200):
        await send(b"{not json at all " + os.urandom(8).hex().encode() + b"\n")
    stats["malformed_lines"] = 200
    # SEC-3 flood
    t_end, n, i = time.time() + duration, 0, 0
    while time.time() < t_end:
        i += 1
        body = {"type": "ISSUE", "cred_id": f"JUNK-{i}", "doc_hash": "ab" * 32,
                "issuer": "INST-01", "nonce": i, "created": time.time()}
        tx = make_tx(body, rogue)                    # correct id, forged signature
        if i % 2:
            tx["id"] = os.urandom(32).hex()          # tampered: id does not match
        await send({"t": "tx", "tx": tx, "from": "client"})
        n += 1
    stats["flood_txs"] = n
    stats["flood_rate_per_s"] = round(n / duration, 1)
    # SEC-4 oversized line last (the node is expected to drop this connection)
    try:
        await send(b"x" * (70 * 1024 * 1024) + b"\n")
        stats["oversized_sent"] = True
    except (ConnectionError, OSError) as e:
        stats["oversized_sent"] = f"connection closed by node: {type(e).__name__}"
    w.close()


def run(label, with_attack):
    out = os.path.join(REPO, "local_runs", "security", label)
    cmd = [sys.executable, "-m", "experiments.local_test", "--mechanism", "hybrid", "--nodes", "4",
           "--dataset", "dataset/out/n500_seed1", "--rate", "10", "--params", json.dumps(PARAMS),
           "--out", out]
    p = subprocess.Popen(cmd, cwd=REPO, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    stats = {}
    if with_attack:
        def go():
            while not glob.glob(os.path.join(out, "*", "client", "client_started")):
                time.sleep(0.2)
            time.sleep(10)
            run_dir = glob.glob(os.path.join(out, "*"))[0]
            cfg = json.load(open(os.path.join(run_dir, "config", "node-01.json")))
            host, port = cfg.get("host", "127.0.0.1"), cfg["port"]
            stats["t_start"] = time.time()
            asyncio.run(attack(host, port, stats))
            stats["t_end"] = time.time()
        th = threading.Thread(target=go)
        th.start()
    log = p.communicate()[0]
    if with_attack:
        th.join()
    run_dir = glob.glob(os.path.join(out, "*"))[0]
    s = json.load(open(os.path.join(run_dir, "summary.json")))
    ev = {}
    for f in glob.glob(os.path.join(run_dir, "nodes", "node-01", "events.csv")):
        for line in open(f):
            parts = line.rstrip("\n").split(",")
            if len(parts) > 3 and parts[2] in ("tx_rejected", "bad_message"):
                key = parts[2] + (":" + parts[-1] if parts[2] == "tx_rejected" else "")
                ev[key] = ev.get(key, 0) + 1
    mem = []
    for f in glob.glob(os.path.join(run_dir, "nodes", "node-01", "resources.csv")):
        rows = [l.rstrip("\n").split(",") for l in open(f)]
        head = rows[0]
        col = next((i for i, h in enumerate(head) if "mem" in h), None)
        if col is not None:
            mem = [float(r[col]) for r in rows[1:] if len(r) > col and r[col]]
    audit = subprocess.run([sys.executable, "-m", "governance.audit_chain", run_dir, "--node",
                            "node-01"], cwd=REPO, capture_output=True, text=True).returncode
    return {"label": label, "run_dir": os.path.relpath(run_dir, REPO),
            "consistent": s["consistent_final_prefix"], "state_hashes": s["distinct_final_state_hashes"],
            "valid_final": s["valid_final_on_all_nodes"],
            "invalid_final": len(s["invalid_final_on_all_nodes"] or {}),
            "final_latency_median_s": s["final_latency_s"]["median"],
            "final_latency_p95_s": s["final_latency_s"]["p95"],
            "node01_mem_max": max(mem) if mem else None, "node01_mem_last": mem[-1] if mem else None,
            "node01_rejections": ev, "audit_exit": audit, "attack": stats,
            "node01_events_csv_bytes": os.path.getsize(os.path.join(run_dir, "nodes", "node-01",
                                                                    "events.csv")),
            "client_exit": "client exit code: 0" in log}


def main():
    res = [run("baseline", False), run("attack", True)]
    with open(os.path.join(REPO, "security", "net_attacks_results.json"), "w") as f:
        json.dump(res, f, indent=2)
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
