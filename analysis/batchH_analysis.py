"""Batch H analysis: effect of network delay (HNET) and CPU allocation (HCPU).

Each Batch H condition is compared with the SAME mechanism and workload at the
default condition, taken from analysis/out/final_perf_runs.csv:
  HNET (25 ms one-way delay, P1, N = 10)  vs  P1, N = 10, 0 ms added
  HCPU (1.0 CPU per node, P2 200 tx/s)    vs  P2 200 tx/s, 0.5 CPU
Welch t-test per mechanism and metric with Holm correction over the mechanisms;
95% CI of the difference. Hypotheses H1 and H2 are stated in experiments/make_batchH.py.
Also tests H1's second part: hybrid vs PBFT under delay, against the ±5% margin (D18).

Usage: python -m analysis.batchH_analysis
Writes analysis/out/batchH_runs.csv, batchH_tests.csv, batchH_report.json and
figures F14 (delay) and F15 (CPU).
"""
import csv
import json
import os
import statistics

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from analysis.aggregate import holm, load_runs, mean_ci, run_metrics, welch  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "analysis", "out")
ORDER = ["pow", "pos", "dpos", "poa", "pbft", "hybrid_c"]
COLORS = {"pow": "#7a6a53", "pos": "#2f6db3", "dpos": "#2a9d8f", "poa": "#e9a03b",
          "pbft": "#9b4dca", "hybrid_c": "#6250d6"}
METRICS = {"HNET": ["final_latency_median_s", "final_latency_p95_s", "block_interval_median_s",
                    "tps_final"],
           "HCPU": ["tps_final", "final_latency_median_s", "cpu_s_per_final_tx", "valid_final_ratio"]}


def main():
    runs = [run_metrics(e, s, 5.6) for e, s in load_runs(
        os.path.join(REPO, "results"),
        os.path.join(REPO, "results", "batches", "batchH_v2", "progress.csv"))]
    with open(os.path.join(OUT, "batchH_runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(runs[0]))
        w.writeheader()
        w.writerows(runs)
    base = list(csv.DictReader(open(os.path.join(OUT, "final_perf_runs.csv"))))

    def baseline(fam, mech, metric):
        if fam == "HNET":
            rows = [r for r in base if r["family"] == "P1" and r["nodes"] == "10" and r["mechanism"] == mech]
        else:
            rows = [r for r in base if r["family"] == "P2" and r["nodes"] == "10"
                    and float(r["rate"]) == 200 and r["mechanism"] == mech]
        return [float(r[metric]) for r in rows if r.get(metric) not in ("", None)]

    tests, report = [], {"runs": len(runs),
                         "all_consistent": all(r["consistent"] and r["distinct_final_state_hashes"] == 1
                                               for r in runs)}
    for fam, metrics in METRICS.items():
        for metric in metrics:
            block = []
            for mech in ORDER:
                h = [r[metric] for r in runs if r["family"] == fam and r["mechanism"] == mech
                     and r[metric] is not None]
                b = baseline(fam, mech, metric)
                if len(h) < 2 or len(b) < 2:
                    continue
                d, lo, hi, p = welch(h, b)
                nb, mb, sdb, _, _ = mean_ci(b)
                nh, mh, sdh, loh, hih = mean_ci(h)
                block.append({"family": fam, "metric": metric, "mechanism": mech,
                              "n_condition": nh, "mean_condition": mh, "sd_condition": sdh,
                              "n_default": nb, "mean_default": mb, "sd_default": sdb,
                              "diff": d, "diff_ci_lo": lo, "diff_ci_hi": hi,
                              "rel_change": d / mb if mb else None, "p": p})
            for t, ph in zip(block, holm([t["p"] for t in block])):
                t["p_holm"] = ph
            tests += block
    with open(os.path.join(OUT, "batchH_tests.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(tests[0]))
        w.writeheader()
        w.writerows(tests)
    # H1 second part: hybrid vs PBFT under delay, relative to PBFT, against +-5 %
    hy = [r["final_latency_median_s"] for r in runs if r["family"] == "HNET" and r["mechanism"] == "hybrid_c"]
    pb = [r["final_latency_median_s"] for r in runs if r["family"] == "HNET" and r["mechanism"] == "pbft"]
    if len(hy) > 1 and len(pb) > 1:
        d, lo, hi, p = welch(hy, pb)
        m = statistics.fmean(pb)
        report["HNET_hybrid_vs_pbft_latency"] = {"diff_s": float(d), "ci_rel": [float(lo / m), float(hi / m)],
                                                 "p": float(p),
                                                 "within_5pct": bool(-0.05 <= lo / m and hi / m <= 0.05)}
    with open(os.path.join(OUT, "batchH_report.json"), "w") as f:
        json.dump(report, f, indent=2)

    figdir = OUT                          # same folder as F1–F13
    os.makedirs(figdir, exist_ok=True)
    for fam, metric, fname, ylab in (("HNET", "final_latency_median_s", "F14_delay_finality.png",
                                      "median finality latency (s)"),
                                     ("HCPU", "tps_final", "F15_cpu_throughput.png",
                                      "achieved throughput (tx/s)")):
        rows = [t for t in tests if t["family"] == fam and t["metric"] == metric]
        fig, ax = plt.subplots(figsize=(7, 3.6))
        xs = range(len(rows))
        ax.bar([x - 0.2 for x in xs], [t["mean_default"] for t in rows], 0.38, color="#c9ccd3",
               label="default (0 ms, 0.5 CPU)")
        ax.bar([x + 0.2 for x in xs], [t["mean_condition"] for t in rows], 0.38,
               color=[COLORS[t["mechanism"]] for t in rows],
               label="25 ms one-way delay" if fam == "HNET" else "1.0 CPU per node")
        ax.set_xticks(list(xs), [t["mechanism"] for t in rows])
        ax.set_ylabel(ylab)
        ax.spines[["top", "right"]].set_visible(False)
        ax.legend(frameon=False, fontsize=8)
        fig.tight_layout()
        fig.savefig(os.path.join(figdir, fname), dpi=160)
        plt.close(fig)
    print(json.dumps(report, indent=2))
    for t in tests:
        print(f"{t['family']} {t['metric']:24s} {t['mechanism']:9s} default {t['mean_default']:.3f} "
              f"-> {t['mean_condition']:.3f} ({100 * (t['rel_change'] or 0):+.1f}%) p_holm={t['p_holm']:.3g}")


if __name__ == "__main__":
    main()
