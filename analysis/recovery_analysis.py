"""Approach C (D16) per-run analysis: recovery timeline (R2) and committee turnover (R1).

For every hybrid run folder given (or found under a results folder) it reports:
  - certificates issued (client/governance.csv) and where finality stopped;
  - stall_to_certificate_s : last final block before the certificate -> certificate issued
  - certificate_to_final_s : certificate issued -> next final block at the reference node
  - committee_changes, distinct_members: from the reference node's hybrid_committee events
  - suspended / recoveries recorded in the final state
The reference node is the first live, honest node (not crashed, not Byzantine).

Usage: python -m analysis.recovery_analysis <results folder or run folders...> [--label batch3]
"""
import argparse
import csv
import glob
import json
import os

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")


def read_csv(path):
    if not os.path.exists(path):
        return []
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def analyse(run_dir):
    ep = os.path.join(run_dir, "experiment.json")
    if os.path.exists(ep):
        with open(ep) as f:
            exp = json.load(f)
    else:  # local functional test (no experiment.json): read the genesis instead
        with open(os.path.join(run_dir, "config", "genesis.json")) as f:
            g = json.load(f)
        mp = g.get("mech_params") or {}
        exp = {"mechanism": g.get("mechanism"), "params": mp, "family": "LOCAL",
               "variant": "C" if mp.get("recovery") or mp.get("rotation_share") else None,
               "run_id": os.path.basename(os.path.normpath(run_dir)),
               "description": "local " + os.path.basename(os.path.normpath(run_dir)), "rep": 1}
    if exp.get("mechanism") != "hybrid":
        return None
    byz = set((exp.get("params") or {}).get("byzantine") or {})
    nodes = sorted(glob.glob(os.path.join(run_dir, "nodes", "*")))
    live = [n for n in nodes if os.path.exists(os.path.join(n, "final_state.json"))
            and os.path.basename(n) not in byz]
    if not live:
        return None
    ref = live[0]
    ev = read_csv(os.path.join(ref, "events.csv"))
    finals = sorted(float(e["ts"]) for e in ev if e["event"] == "block_final")
    committees = [e["info"].split(";")[0] for e in ev if e["event"] == "hybrid_committee"]
    gov = read_csv(os.path.join(run_dir, "client", "governance.csv"))
    certs = [float(r["ts"]) for r in gov if r["event"] == "certificate_issued"]
    first = certs[0] if certs else None
    before = [t for t in finals if first is not None and t <= first]
    after = [t for t in finals if first is not None and t > first]
    with open(os.path.join(ref, "final_state.json")) as f:
        fs = json.load(f)
    ms = fs.get("mechanism_stats") or fs.get("mech_stats") or {}
    members = set()
    for c in committees:
        members.update(x for x in c.split(",") if x)
    label = "hybrid_c" if exp.get("variant") == "C" else "hybrid"
    return {
        "run_id": exp.get("run_id"), "family": exp.get("family"), "label": label,
        "rep": exp.get("rep"), "description": exp.get("description"),
        "certificates": len(certs),
        "stall_events": sum(1 for r in gov if r["event"].startswith("stall")),
        "stall_to_certificate_s": (first - before[-1]) if before else None,
        "certificate_to_final_s": (after[0] - first) if after else None,
        "first_certificate": next((r["detail"] for r in gov if r["event"] == "certificate_issued"), ""),
        "committee_changes": max(0, len(committees) - 1),
        "distinct_members": len(members),
        "suspended": ";".join(f"{k}:{v.get('reason') if isinstance(v, dict) else v}"
                              for k, v in sorted((ms.get("suspended") or {}).items())),
        "recoveries_on_chain": len(ms.get("recoveries") or []),
        "reference_node": os.path.basename(ref),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="+")
    ap.add_argument("--label", default="batch3")
    a = ap.parse_args()
    dirs = []
    for p in a.paths:
        is_run = lambda d: os.path.exists(os.path.join(d, "config", "genesis.json"))
        if is_run(p):
            dirs.append(p)
        else:
            dirs += [d for d in sorted(glob.glob(os.path.join(p, "*"))) if is_run(d)]
    rows = [r for r in (analyse(d) for d in dirs) if r]
    if not rows:
        raise SystemExit("no hybrid runs found")
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, f"{a.label}_recovery.csv")
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["family"] or "", r["label"], r["description"], r["rep"] or 0)))
    for r in rows:
        print(f"{r['family']:4} {r['label']:8} {r['description'][:38]:38} rep {r['rep']} certs={r['certificates']} "
              f"stall->cert={r['stall_to_certificate_s']} cert->final={r['certificate_to_final_s']} "
              f"changes={r['committee_changes']} members={r['distinct_members']} susp={r['suspended']}")
    print("written", path)


if __name__ == "__main__":
    main()
