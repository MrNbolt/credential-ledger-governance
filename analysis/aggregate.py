"""Aggregate experiment runs into tables and statistical comparisons.

Input : a results directory containing run folders (each with experiment.json and
        summary.json, as written by experiments/run.py). Optionally restricted to the
        runs listed as "ok" in a batch progress.csv.
Output (analysis/out/<label>_*.csv):
  runs.csv     one row per run (run-level metrics)
  summary.csv  per condition (family, mechanism, N, rate): n, mean, SD, 95% CI
  tests.csv    per condition and metric:
                 - omnibus Kruskal-Wallis across mechanisms (run-level values)
                 - hybrid vs each baseline: Welch t-test on run-level values, Holm-
                   corrected over the baselines, with mean difference and its 95% CI
               NOTE: with 3 runs per group an exact Mann-Whitney test cannot reach
               p < 0.1, so pairwise tests use Welch's t on run means (assumes roughly
               normal run means; reported together with the CIs and the raw values).

Usage: python -m analysis.aggregate RESULTS_DIR [--progress PROGRESS_CSV] [--label batch1]
       [--watts_per_cpu_s W]   (E1 energy estimate = CPU-seconds x W; omitted if not given)
"""
import argparse
import csv
import glob
import json
import math
import os
import statistics
from collections import defaultdict

from scipy import stats

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
METRICS = ["final_latency_median_s", "final_latency_p95_s", "commit_latency_median_s",
           "tps_final", "valid_final_ratio", "cpu_s_total", "cpu_s_per_final_tx",
           "bytes_sent_per_final_tx", "mem_mean_mb_per_node", "block_interval_median_s",
           "energy_E1_j_per_final_tx", "fault_recovery_max_s",
           "fault_final_blocks_during_fault", "fault_max_final_gap_s", "recovery_certificates"]
BASELINES = ["pow", "pos", "dpos", "poa", "pbft"]


def label_of(exp):
    """Analysis label: the Approach C configs (variant C) are reported as hybrid_c."""
    return "hybrid_c" if exp.get("variant") == "C" else exp["mechanism"]


def run_metrics(exp, s, watts):
    per = s.get("per_node", {})
    honest = [v for v in per.values() if not v.get("byzantine")]
    vf = s.get("valid_final_on_all_nodes") or 0
    cpu = s.get("cpu_seconds_total")
    sent = sum(v.get("app_bytes_sent") or 0 for v in honest)
    mem = [v["mem_mean_mb"] for v in honest if v.get("mem_mean_mb") is not None]
    fault = s.get("fault") or {}
    rec = fault.get("recovery_s") or {}
    rec_vals = [x for x in rec.values() if isinstance(x, (int, float))]
    return {
        "run_id": exp.get("run_id"), "family": exp.get("family"), "mechanism": label_of(exp),
        "nodes": exp["nodes"], "rate": exp.get("rate"), "rep": exp.get("rep"),
        "valid_expected": s.get("valid_expected"), "valid_final": vf,
        "consistent": s.get("consistent_final_prefix"),
        "distinct_final_state_hashes": s.get("distinct_final_state_hashes"),
        "drain_target_reached": s.get("drain_target_reached"),
        "final_latency_median_s": (s.get("final_latency_s") or {}).get("median"),
        "final_latency_p95_s": (s.get("final_latency_s") or {}).get("p95"),
        "commit_latency_median_s": (s.get("commit_latency_s") or {}).get("median"),
        "tps_final": s.get("tps_final"),
        "valid_final_ratio": vf / s["valid_expected"] if s.get("valid_expected") else None,
        "cpu_s_total": cpu,
        "cpu_s_per_final_tx": cpu / vf if cpu is not None and vf else None,
        "bytes_sent_per_final_tx": sent / vf if vf else None,
        "mem_mean_mb_per_node": statistics.fmean(mem) if mem else None,
        "block_interval_median_s": (s.get("block_interval_s") or {}).get("median"),
        "energy_E1_j_per_final_tx": (cpu * watts / vf) if (watts and cpu is not None and vf) else None,
        "fault_recovery_max_s": max(rec_vals) if rec_vals else None,
        "fault_final_blocks_during_fault": fault.get("progress_final_blocks_during_fault"),
        "fault_max_final_gap_s": fault.get("max_final_gap_s"),
        "recovery_certificates": (s.get("recovery") or {}).get("certificates"),
        "fault_commands_ok": fault.get("fault_commands_ok"),
    }


def mean_ci(xs):
    xs = [x for x in xs if x is not None]
    n = len(xs)
    if n == 0:
        return n, None, None, None, None
    m = statistics.fmean(xs)
    if n == 1:
        return n, m, None, None, None
    sd = statistics.stdev(xs)
    h = stats.t.ppf(0.975, n - 1) * sd / math.sqrt(n)
    return n, m, sd, m - h, m + h


def holm(pvals):
    order = sorted(range(len(pvals)), key=lambda i: pvals[i])
    adj = [None] * len(pvals)
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(pvals) - rank) * pvals[i]))
        adj[i] = running
    return adj


def welch(a, b):
    """Welch t-test and 95% CI of mean(a) - mean(b)."""
    ma, mb = statistics.fmean(a), statistics.fmean(b)
    va, vb = statistics.variance(a), statistics.variance(b)
    se = math.sqrt(va / len(a) + vb / len(b))
    if se == 0:
        return ma - mb, None, None, (1.0 if ma == mb else 0.0)
    df = se ** 4 / ((va / len(a)) ** 2 / (len(a) - 1) + (vb / len(b)) ** 2 / (len(b) - 1))
    t = (ma - mb) / se
    p = 2 * stats.t.sf(abs(t), df)
    h = stats.t.ppf(0.975, df) * se
    return ma - mb, ma - mb - h, ma - mb + h, p


def load_runs(results, progress):
    allowed = None
    if progress:
        allowed = set()
        with open(progress, newline="") as f:
            for r in csv.DictReader(f):
                if r["status"] == "ok" and r.get("results_line"):
                    allowed.add(os.path.basename(r["results_line"].split("results in:")[-1].strip()
                                                 .replace("\\", "/")))
    out = []
    for d in sorted(glob.glob(os.path.join(results, "*"))):
        if allowed is not None and os.path.basename(d) not in allowed:
            continue
        ep, sp = os.path.join(d, "experiment.json"), os.path.join(d, "summary.json")
        if os.path.exists(ep) and os.path.exists(sp):
            with open(ep) as f:
                exp = json.load(f)
            with open(sp) as f:
                out.append((exp, json.load(f)))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("results", nargs="+", help="one or more results folders")
    ap.add_argument("--include_family", action="append", default=[],
                    help="only these families (default: all)")
    ap.add_argument("--skip_runs", nargs="*", default=[], help="run folder names to leave out")
    ap.add_argument("--progress")
    ap.add_argument("--runs_from", help="CSV with a run_id column: use exactly these runs "
                    "(reproduces a processed table from the raw results/ folder)")
    ap.add_argument("--label", default="batch")
    ap.add_argument("--watts_per_cpu_s", type=float)
    ap.add_argument("--exclude_family", action="append", default=[],
                    help="families to leave out (e.g. FP runs invalidated in D-004)")
    a = ap.parse_args()
    runs = [r for res in a.results for r in load_runs(res, a.progress)]
    if a.runs_from:
        with open(a.runs_from, newline="") as f:
            wanted = {r["run_id"] for r in csv.DictReader(f)}
        runs = [(e, s) for e, s in runs if e.get("run_id") in wanted]
        found = {e.get("run_id") for e, _ in runs}
        if found != wanted:
            raise SystemExit(f"{len(wanted - found)} listed runs not found, e.g. {sorted(wanted - found)[:3]}")
    rows = [run_metrics(e, s, a.watts_per_cpu_s) for e, s in runs
            if e.get("family") not in a.exclude_family
            and (not a.include_family or e.get("family") in a.include_family)
            and e.get("run_id") not in a.skip_runs]
    os.makedirs(OUT, exist_ok=True)
    if not rows:
        raise SystemExit("no runs found")
    with open(os.path.join(OUT, f"{a.label}_runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(sorted(rows, key=lambda r: (r["family"] or "", r["mechanism"], r["nodes"],
                                                r["rate"] or 0, r["rep"] or 0)))
    groups = defaultdict(list)
    for r in rows:
        groups[(r["family"], r["mechanism"], r["nodes"], r["rate"])].append(r)
    summ = []
    for key, rs in sorted(groups.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        rec = dict(zip(("family", "mechanism", "nodes", "rate"), key))
        rec["runs"] = len(rs)
        rec["all_consistent"] = all(r["consistent"] for r in rs)
        for m in METRICS:
            n, mu, sd, lo, hi = mean_ci([r[m] for r in rs])
            rec.update({f"{m}_mean": mu, f"{m}_sd": sd, f"{m}_ci_lo": lo, f"{m}_ci_hi": hi})
        summ.append(rec)
    with open(os.path.join(OUT, f"{a.label}_summary.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summ[0]))
        w.writeheader()
        w.writerows(summ)
    tests = []
    conds = defaultdict(dict)
    for (fam, mech, n, rate), rs in groups.items():
        conds[(fam, n, rate)][mech] = rs
    for (fam, n, rate), by_mech in sorted(conds.items(), key=lambda kv: tuple(str(x) for x in kv[0])):
        for m in METRICS:
            vals = {k: [r[m] for r in v if r[m] is not None] for k, v in by_mech.items()}
            vals = {k: v for k, v in vals.items() if len(v) >= 2}
            if len(vals) >= 2:
                try:
                    kw = stats.kruskal(*vals.values())
                    tests.append({"family": fam, "nodes": n, "rate": rate, "metric": m,
                                  "test": "kruskal_wallis_all", "comparison": "all",
                                  "stat": kw.statistic, "p": kw.pvalue, "p_holm": None,
                                  "diff": None, "diff_ci_lo": None, "diff_ci_hi": None})
                except ValueError:
                    pass                      # all values identical
            # each hybrid variant against the baselines (Holm within the variant's set);
            # hybrid_c is also compared with hybrid (A): the cost or benefit of C itself
            for hv, others in (("hybrid", BASELINES), ("hybrid_c", ["hybrid"] + BASELINES)):
                if hv not in vals:
                    continue
                pairs = [b for b in others if b in vals]
                res = [welch(vals[hv], vals[b]) for b in pairs]
                ps = [r[3] if r[3] is not None else 1.0 for r in res]
                for b, r, ph in zip(pairs, res, holm(ps)):
                    tests.append({"family": fam, "nodes": n, "rate": rate, "metric": m,
                                  "test": "welch_t_run_means", "comparison": f"{hv}-{b}",
                              "stat": None, "p": r[3], "p_holm": ph, "diff": r[0],
                              "diff_ci_lo": r[1], "diff_ci_hi": r[2]})
    with open(os.path.join(OUT, f"{a.label}_tests.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(tests[0]) if tests else ["none"])
        w.writeheader()
        w.writerows(tests)
    print(f"{len(rows)} runs, {len(summ)} conditions, {len(tests)} tests -> {OUT}/{a.label}_*.csv")


if __name__ == "__main__":
    main()
