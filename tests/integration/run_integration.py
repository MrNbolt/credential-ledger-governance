"""Integration tests: real multi-process hybrid (Approach C) networks on one machine.

Each scenario starts N node processes and the client with experiments/local_test.py
(TCP between processes, signed messages, the real mechanism code), then checks
the run's summary.json and, where full blocks were stored, the independent audit.

These are functional tests, not measurements; performance evidence comes only
from the Docker batches. Network partitions need Docker networking and are tested
there (FP, FPL in Batches 1 and 3), not here.

Run one scenario at a time (they use the same ports):
    python -m tests.integration.run_integration            # all scenarios
    python -m tests.integration.run_integration I4 I5      # selected
Writes tests/integration/last_results.json.
"""
import glob
import json
import os
import shutil
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DATASET = "dataset/out/n500_seed1"
C = {"rotation_share": 1, "recovery": True, "t_stall": 30, "dump_chain": True}


def common_ok(s):
    """Agreement and validity checks every scenario must pass."""
    return [
        ("consistent final prefix", s["consistent_final_prefix"] is True),
        ("one final state hash on live honest nodes", s["distinct_final_state_hashes"] == 1),
        ("no invalid transaction final", not s["invalid_final_on_all_nodes"]),
        ("invalid submissions rejected (6 kinds)", len(s["node_rejections_by_kind"]) >= 6),
    ]


SCENARIOS = {
    "I1": {"name": "normal operation, N=10", "nodes": 10, "params": C, "args": [],
           "checks": lambda s: [("440/440 valid final", s["valid_final_on_all_nodes"] == 440),
                                ("queries correct", s["queries"]["correct"] == s["queries"]["n"])]},
    "I2": {"name": "boundary: smallest committee N=4, one node crashed 20 s and restarted",
           "nodes": 4, "params": C, "args": ["--crash", "node-01,15,20"],
           "checks": lambda s: [("440/440 valid final", s["valid_final_on_all_nodes"] == 440)]},
    "I3": {"name": "validator failure beyond f: 3 of 7 committee members crash permanently",
           "nodes": 10, "params": C, "args": ["--crash_committee", "3,15"],
           "checks": lambda s: [("recovery certificate applied", s["recovery"]["certificates"] >= 1),
                                ("440/440 valid final on live nodes",
                                 s["valid_final_on_all_nodes"] == 440),
                                ("3 nodes recorded as crashed", len(s["crashed_nodes"]) == 3)]},
    "I4": {"name": "malicious: node-05 double-signs", "nodes": 10,
           "params": {**C, "byzantine": {"node-05": "double_sign"}}, "args": [],
           "checks": lambda s: [("equivocation detected",
                                 s["security_events_honest"].get("equivocation_detected", {})
                                 .get("node-05", 0) > 0),
                                ("440/440 valid final", s["valid_final_on_all_nodes"] == 440)]},
    "I5": {"name": "malicious: non-accredited node-10 produces blocks", "nodes": 10,
           "params": {**C, "byzantine": {"node-10": "unauthorized"}, "accredited_count": 9},
           "args": [],
           "checks": lambda s: [("unauthorised blocks rejected",
                                 sum(s["security_events_honest"].get("block_rejected", {})
                                     .values()) > 0),
                                ("440/440 valid final", s["valid_final_on_all_nodes"] == 440)]},
}


def audit(run_dir, node):
    p = subprocess.run([sys.executable, "-m", "governance.audit_chain", run_dir, "--node", node],
                       cwd=REPO, capture_output=True, text=True)
    return p.returncode == 0


def run(key, scratch):
    sc = SCENARIOS[key]
    out = os.path.join(scratch, key)
    shutil.rmtree(out, ignore_errors=True)
    cmd = [sys.executable, "-m", "experiments.local_test", "--mechanism", "hybrid",
           "--nodes", str(sc["nodes"]), "--dataset", DATASET, "--rate", "10",
           "--params", json.dumps(sc["params"]), "--out", out] + sc["args"]
    t0 = time.time()
    p = subprocess.run(cmd, cwd=REPO, capture_output=True, text=True, timeout=600)
    runs = glob.glob(os.path.join(out, "*", "summary.json"))
    if p.returncode != 0 or not runs:
        return {"scenario": key, "name": sc["name"], "passed": False,
                "error": (p.stderr or p.stdout)[-800:]}
    s = json.load(open(runs[0]))
    checks = common_ok(s) + sc["checks"](s)
    live = [n for n in sorted(s["per_node"]) if n not in s.get("crashed_nodes", [])
            and n not in (s.get("byzantine_nodes") or {})]
    checks.append((f"audit matches on {live[0]}", audit(os.path.dirname(runs[0]), live[0])))
    return {"scenario": key, "name": sc["name"], "seconds": round(time.time() - t0),
            "run_dir": os.path.relpath(os.path.dirname(runs[0]), REPO),
            "checks": [{"check": c, "ok": bool(ok)} for c, ok in checks],
            "passed": all(ok for _, ok in checks)}


def main():
    keys = sys.argv[1:] or list(SCENARIOS)
    scratch = os.path.join(REPO, "local_runs", "integration")
    results = []
    for k in keys:
        r = run(k, scratch)
        results.append(r)
        print(f"{k} {'PASS' if r['passed'] else 'FAIL'}  {r['name']}")
        for c in r.get("checks", []):
            print(f"    [{'x' if c['ok'] else ' '}] {c['check']}")
        if "error" in r:
            print("    error:", r["error"])
    with open(os.path.join(REPO, "tests", "integration", "last_results.json"), "w") as f:
        json.dump(results, f, indent=2)
    sys.exit(0 if all(r["passed"] for r in results) else 1)


if __name__ == "__main__":
    main()
