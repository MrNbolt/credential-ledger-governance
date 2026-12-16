"""Batch R analysis (audit actions EG-3, EG-4): same-code controls and replication.

1. HNET vs RP1 and HCPU vs RP2: Batch H effects against controls run on the SAME
   code (commit 283516a) and the same configurations without the change.
2. Replication: RP1 vs P1 N = 10 and RP2 vs P2 200 tx/s of Batches 1/3 (older code).
3. hybrid_c vs PBFT at P1 N = 10 with all available runs (Batch 1/3 + R), and a
   sensitivity analysis without the high-CPU run 20261124-005832.
Welch t-test, Holm over mechanisms, 95% CI; +-5 % margin (D18).

Usage: python -m analysis.batchR_analysis
Writes analysis/out/batchR_runs.csv, batchR_tests.csv, batchR_report.json.
"""
import csv
import json
import os
import statistics

from analysis.aggregate import holm, load_runs, mean_ci, run_metrics, welch

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "analysis", "out")
MECHS = ["pow", "pos", "dpos", "poa", "pbft", "hybrid_c"]
OUTLIER = "20261124-005832_hybrid_10n_500tx_r3"


def load(batch):
    return [run_metrics(e, s, 5.6) for e, s in load_runs(
        os.path.join(REPO, "results"), os.path.join(REPO, "results", "batches", batch, "progress.csv"))]


def vals(rows, fam, mech, metric, skip=()):
    return [float(r[metric]) for r in rows if r["family"] == fam and r["mechanism"] == mech
            and r[metric] not in (None, "") and r["run_id"] not in skip]


def compare(label, a_rows, a_fam, b_rows, b_fam, metrics, mechs):
    out = []
    for metric in metrics:
        block = []
        for m in mechs:
            a, b = vals(a_rows, a_fam, m, metric), vals(b_rows, b_fam, m, metric)
            if len(a) < 2 or len(b) < 2:
                continue
            d, lo, hi, p = welch(a, b)
            mb = statistics.fmean(b)
            block.append({"comparison": label, "metric": metric, "mechanism": m,
                          "n_a": len(a), "mean_a": statistics.fmean(a), "n_b": len(b), "mean_b": mb,
                          "diff": d, "rel": d / mb if mb else None,
                          "ci_rel_lo": lo / mb if mb else None, "ci_rel_hi": hi / mb if mb else None,
                          "p": p})
        for t, ph in zip(block, holm([t["p"] for t in block])):
            t["p_holm"] = ph
        out += block
    return out


def main():
    r = load("batchR_controls")
    h = load("batchH_v2")
    base = list(csv.DictReader(open(os.path.join(OUT, "final_perf_runs.csv"))))
    with open(os.path.join(OUT, "batchR_runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(r[0]))
        w.writeheader()
        w.writerows(r)
    lat = ["final_latency_median_s", "final_latency_p95_s", "tps_final", "cpu_s_per_final_tx"]
    tests = []
    tests += compare("HNET_vs_RP1_same_code", h, "HNET", r, "RP1", lat, MECHS)
    tests += compare("HCPU_vs_RP2_same_code", h, "HCPU", r, "RP2", lat, MECHS[1:])
    tests += compare("RP1_vs_B13_P1_replication", r, "RP1",
                     [x for x in base if x["nodes"] == "10"], "P1", lat, MECHS)
    tests += compare("RP2_vs_B13_P2_replication", r, "RP2",
                     [x for x in base if x["nodes"] == "10" and float(x["rate"] or 0) == 200], "P2",
                     lat, MECHS[1:])
    # hybrid_c vs PBFT, pooled P1 N = 10 (Batches 1/3 + R), with and without the outlier
    pooled = [dict(x, family="P1pool") for x in base if x["family"] == "P1" and x["nodes"] == "10"] + \
             [dict(x, family="P1pool") for x in r if x["family"] == "RP1"]
    report = {"runs_R": len(r),
              "R_all_consistent": all(x["consistent"] and x["distinct_final_state_hashes"] == 1 for x in r)}
    for tag, skip in (("all_runs", ()), ("without_outlier_005832", (OUTLIER,))):
        res = {}
        for metric in ("final_latency_median_s", "tps_final"):
            a = vals(pooled, "P1pool", "hybrid_c", metric, skip)
            b = vals(pooled, "P1pool", "pbft", metric, skip)
            d, lo, hi, p = welch(a, b)
            m = statistics.fmean(b)
            res[metric] = {"n_hybrid_c": len(a), "n_pbft": len(b), "diff_rel": d / m,
                           "ci_rel": [lo / m, hi / m], "p": p,
                           "within_5pct": bool(-0.05 <= lo / m and hi / m <= 0.05)}
        report[f"hybridC_vs_pbft_P1_N10_{tag}"] = res
    with open(os.path.join(OUT, "batchR_tests.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(tests[0]))
        w.writeheader()
        w.writerows(tests)
    with open(os.path.join(OUT, "batchR_report.json"), "w") as f:
        json.dump(report, f, indent=2, default=float)
    print(json.dumps(report, indent=2, default=float))
    for t in tests:
        if t["metric"] in ("final_latency_median_s", "tps_final"):
            print(f"{t['comparison']:28s} {t['metric']:22s} {t['mechanism']:9s} "
                  f"{t['mean_b']:.3f} -> {t['mean_a']:.3f} ({100 * t['rel']:+.1f}%, "
                  f"CI {100 * t['ci_rel_lo']:+.1f}..{100 * t['ci_rel_hi']:+.1f}) p_holm={t['p_holm']:.3g}")


if __name__ == "__main__":
    main()
