"""Security results table from Batch 2 (Docker) run summaries.

Usage: python -m analysis.security_table RESULTS_DIR PROGRESS_CSV [--exclude RUN_ID ...]
Writes analysis/out/batch2_security.csv: one row per configuration with, over its runs,
honest-node finality (valid final / expected), agreement (consistent prefix, one
state hash), attack actions, honest-node security events and the mechanism outcome
(suspended / slashed / committee or delegate seats won).
"""
import argparse
import csv
import json
import os
from collections import defaultdict

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("results")
    ap.add_argument("progress")
    ap.add_argument("--exclude", nargs="*", default=[])
    ap.add_argument("--label", default="batch2", help="output file prefix")
    a = ap.parse_args()
    groups = defaultdict(list)
    for r in csv.DictReader(open(a.progress)):
        if r["status"] != "ok":
            continue
        d = r["results_line"].split("results in:")[-1].strip().replace("\\", "/").split("/")[-1]
        if d in a.exclude:
            continue
        s = json.load(open(os.path.join(a.results, d, "summary.json")))
        groups[os.path.basename(r["config"])[:-5]].append((d, s))
    rows = []
    for name, runs in sorted(groups.items()):
        sec = defaultdict(int)
        attacks = 0
        outcome = set()
        for d, s in runs:
            for k, v in (s.get("security_events_honest") or {}).items():
                if k.startswith("byzantine_action"):
                    attacks += sum(v.values())
                else:
                    for reason, n in v.items():
                        sec[f"{k}:{reason}"] += n
            m = s.get("mechanism_stats_node") or {}
            if m.get("suspended"):
                outcome.add("suspended=" + ",".join(sorted(m["suspended"])))
            rc = (s.get("recovery") or {}).get("certificates")
            if rc:
                outcome.add(f"recovery_certificates={rc}")
            if m.get("slashed"):
                outcome.add("slashed=" + ",".join(m["slashed"]))
        rows.append({
            "config": name, "runs": len(runs),
            "valid_final_honest": ";".join(f"{s['valid_final_on_all_nodes']}/{s['valid_expected']}" for _, s in runs),
            "all_consistent": all(s["consistent_final_prefix"] and s["distinct_final_state_hashes"] == 1 for _, s in runs),
            "min_final_height": ";".join(str(s.get("min_final_height")) for _, s in runs),
            "attack_actions_total": attacks,
            "honest_security_events": "; ".join(f"{k}={v}" for k, v in sorted(sec.items())),
            "mechanism_outcome": "; ".join(sorted(outcome)) or "-",
            "run_ids": ";".join(d for d, _ in runs)})
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, f"{a.label}_security.csv")
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    for r in rows:
        print(f"{r['config']:28} n={r['runs']} final={r['valid_final_honest']:22} cons={r['all_consistent']} "
              f"attacks={r['attack_actions_total']:3} outcome={r['mechanism_outcome']}\n    events: {r['honest_security_events'][:150]}")
    print("written", path)


if __name__ == "__main__":
    main()
