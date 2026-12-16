"""E2 energy pilot analysis (D15; audit item EG-6).

Reads results/energy/<run>/samples.csv (battery discharge every 5 s) and the node
CPU-seconds of the pilot's Docker runs (rep 101-103). The idle baseline drifted
during the pilot (about 14.6 -> 18.4 W), so three baseline choices are reported
and the result is given as a RANGE, not a point value:
  idle2+3        mean of the two idle phases after the warm-up
  idle1late+2+3  also includes the last 120 s of idle_1
  adjacent       mean of the idle phases immediately before and after each workload
Energy above idle = (mean phase power - baseline) x phase duration. It includes the
Docker start/stop overhead of each run, not only the nodes' work.

Usage: python -m analysis.energy_analysis results/energy/20261124-112936
Writes <run>/analysis.json.
"""
import csv
import glob
import json
import os
import statistics as st
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
E1_W_PER_CPU_S = 5.6


def main():
    d = sys.argv[1]
    rows = list(csv.DictReader(open(os.path.join(d, "samples.csv"))))
    ph = {p["phase"]: p for p in json.load(open(os.path.join(d, "summary.json")))["phases"]}

    def w(name, t0=None):
        return [float(r["discharge_mw"]) / 1000 for r in rows
                if r["phase"] == name and r["discharge_mw"] and (t0 is None or float(r["ts"]) >= t0)]

    late = w("idle_1", ph["idle_1"]["end"] - 120)
    runs = {"pow": [], "hybrid": []}
    for rd in sorted(glob.glob(os.path.join(REPO, "results", "*_r10[1-3]"))):
        e = json.load(open(os.path.join(rd, "experiment.json")))
        s = json.load(open(os.path.join(rd, "summary.json")))
        if e["mechanism"] in runs and s.get("cpu_seconds_total") is not None:
            runs[e["mechanism"]].append((os.path.basename(rd), s["cpu_seconds_total"],
                                         s["valid_final_on_all_nodes"]))
    bases = {"idle2+3": {k: st.mean(w("idle_2") + w("idle_3")) for k in runs},
             "idle1late+2+3": {k: st.mean(late + w("idle_2") + w("idle_3")) for k in runs},
             "adjacent": {"pow": st.mean(late + w("idle_2")), "hybrid": st.mean(w("idle_2") + w("idle_3"))}}
    out = {"idle_phase_means_w": {p: round(st.mean(w(p)), 3) for p in ("idle_1", "idle_2", "idle_3")},
           "idle_1_last_120s_w": round(st.mean(late), 3), "runs": runs, "by_baseline": {}}
    for name, b in bases.items():
        res = {}
        for m, lst in runs.items():
            cpu = sum(x[1] for x in lst)
            tx = sum(x[2] for x in lst)
            above = st.mean(w(m)) - b[m]
            e = above * ph[m]["duration_s"]
            res[m] = {"baseline_w": round(b[m], 3), "power_above_idle_w": round(above, 3),
                      "energy_above_idle_j": round(e, 1), "j_per_final_tx": round(e / tx, 4),
                      "j_per_node_cpu_s": round(e / cpu, 3),
                      "e1_estimate_j_per_tx": round(cpu * E1_W_PER_CPU_S / tx, 4)}
        out["by_baseline"][name] = res
    with open(os.path.join(d, "analysis.json"), "w") as f:
        json.dump(out, f, indent=2)
    print(json.dumps(out["by_baseline"], indent=2))


if __name__ == "__main__":
    main()
