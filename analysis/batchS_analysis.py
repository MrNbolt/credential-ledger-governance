"""Batch S analysis: sustained-load capacity (experiments/make_batchS.py).

Per run (reference node node-01, an honest node that is never stopped):
  offered_valid_rate   valid submissions sent in the steady window / window length
  sustained_rate       valid transactions that became final at node-01 in the window
                       / window length (window = from 10 s after the first submission
                       to the last submission)
  keep_up_ratio        sustained_rate / offered_valid_rate (about 1 = keeping up)
  latency_first10_s / latency_last10_s   median finality latency of transactions sent
                       in the first and in the last 10 s (growth = a backlog builds)
  drain_s              last finality at node-01 minus last submission
  final_ratio          valid transactions final on all nodes / valid expected
  node_cpu_util        mean docker CPU% of the node containers during the window,
                       divided by the 50% cap (1.0 = the cap is fully used)
  client_lag_p95_s     95th percentile of (actual - planned) send time: if large, the
                       client, not the network, limited the offered rate
  resolved_ratio       (valid + conflicting-twin) final on all nodes / valid expected;
                       conflict_races = conflicting ISSUE pairs where the later-sent twin
                       was finalised (allowed by the dataset label reject_or_one_of_pair)
A mechanism "keeps up" at a rate when keep_up_ratio >= 0.95, latency does not grow
by more than 50%, and every valid credential slot is resolved (resolved_ratio = 1).
Correction (D-014, before results were reported): sustained_rate counts finalisations
in the steady window shifted by the initial median latency; the unshifted value is
kept as sustained_unshifted.

Usage: python -m analysis.batchS_analysis
Writes analysis/out/batchS_runs.csv, batchS_summary.csv and figure F16.
"""
import csv
import json
import os
import re
import statistics as st
from collections import defaultdict

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "analysis", "out")
ORDER = ["pos", "dpos", "poa", "pbft", "hybrid_c"]
COLORS = {"pos": "#2f6db3", "dpos": "#2a9d8f", "poa": "#e9a03b", "pbft": "#9b4dca", "hybrid_c": "#6250d6"}


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))] if xs else None


def cpu_val(s):
    try:
        return float(s.strip().rstrip("%"))
    except ValueError:
        return None


def analyse(run_dir):
    exp = json.load(open(os.path.join(run_dir, "experiment.json")))
    summ = json.load(open(os.path.join(run_dir, "summary.json")))
    subs = list(csv.DictReader(open(os.path.join(run_dir, "client", "submissions.csv"))))
    sends = [float(r["t_send"]) for r in subs if r["t_send"]]
    t0, t_end = min(sends), max(sends)
    w0 = t0 + 10.0
    valid_send = {r["tx_id"]: float(r["t_send"]) for r in subs
                  if r["expected"] == "accept" and r["t_send"] and r["ok"] == "True"}
    final = {}
    with open(os.path.join(run_dir, "nodes", "node-01", "events.csv")) as f:
        next(f)
        for line in f:
            p = line.split(",", 5)
            if len(p) > 3 and p[2] == "tx_final" and p[3] not in final:
                final[p[3]] = float(p[0])
    win = t_end - w0
    offered = sum(1 for t in valid_send.values() if w0 <= t <= t_end) / win
    lat_first = [final[x] - t for x, t in valid_send.items() if x in final and t < t0 + 10]
    lat_last = [final[x] - t for x, t in valid_send.items() if x in final and t > t_end - 10]
    # Finalisations are counted in a window of the same length, shifted by the initial
    # median latency L0, so a mechanism with long but steady latency is not undercounted.
    # (Correction D-014: the unshifted window missed L0 - 10 s of finals for PoS.)
    l0 = st.median(lat_first) if lat_first else 0.0
    sustained = sum(1 for t in final.values() if w0 + l0 <= t <= t_end + l0) / win
    sustained_unshifted = sum(1 for t in final.values() if w0 <= t <= t_end) / win
    cpus = []
    ds = os.path.join(run_dir, "docker_stats.csv")
    for r in (csv.DictReader(open(ds)) if os.path.exists(ds) else []):
        if "-node-" in r["container"] and w0 <= float(r["ts"]) <= t_end:
            v = cpu_val(r["cpu_perc"])
            if v is not None:
                cpus.append(v)
    lag = [float(r["t_send"]) - float(r["t_planned"]) for r in subs if r["t_send"]]
    lf, ll = (st.median(lat_first) if lat_first else None), (st.median(lat_last) if lat_last else None)
    return {"run_id": os.path.basename(run_dir), "mechanism": "hybrid_c" if exp.get("variant") == "C"
            else exp["mechanism"], "rate": exp["rate"], "rep": exp.get("rep"),
            "n_submissions": len(subs), "offered_valid_rate": offered, "sustained_rate": sustained,
            "keep_up_ratio": sustained / offered if offered else None,
            "latency_first10_s": lf, "latency_last10_s": ll,
            "latency_growth": (ll / lf) if lf and ll else None,
            "final_latency_median_s": (summ.get("final_latency_s") or {}).get("median"),
            "final_latency_p95_s": (summ.get("final_latency_s") or {}).get("p95"),
            "drain_s": (max(final.values()) - t_end) if final else None,
            "final_ratio": summ["valid_final_on_all_nodes"] / summ["valid_expected"],
            # a conflicting ISSUE pair (dataset label reject_or_one_of_pair) is resolved when
            # exactly one of the two is final; races = pairs where the later-sent one won
            "resolved_ratio": summ["final_on_all_nodes"] / summ["valid_expected"],
            "conflict_races": (summ.get("invalid_final_on_all_nodes") or {}).get("invalid_conflicting_issue", 0),
            "sustained_unshifted": sustained_unshifted,
            "consistent": summ["consistent_final_prefix"],
            "state_hashes": summ["distinct_final_state_hashes"],
            "node_cpu_util": (st.mean(cpus) / 50.0) if cpus else None,
            "client_lag_p95_s": pct(lag, 0.95)}


def main():
    prog = os.path.join(REPO, "results", "batches", "batchS_capacity", "progress.csv")
    rows = []
    for r in csv.DictReader(open(prog)):
        if r["status"] != "ok":
            continue
        rd = os.path.basename(re.search(r"results in: (.*)$", r["results_line"]).group(1).strip()
                              .replace("\\", "/"))
        rows.append(analyse(os.path.join(REPO, "results", rd)))
    with open(os.path.join(OUT, "batchS_runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    groups = defaultdict(list)
    for r in rows:
        groups[(r["mechanism"], r["rate"])].append(r)
    summary = []
    for (m, rate), g in sorted(groups.items(), key=lambda k: (ORDER.index(k[0][0]), k[0][1])):
        mean = lambda k: st.mean([x[k] for x in g if x[k] is not None]) if any(x[k] is not None for x in g) else None
        keeps = all(x["keep_up_ratio"] >= 0.95 and (x["latency_growth"] or 1) <= 1.5 and x["resolved_ratio"] == 1.0
                    for x in g)
        summary.append({"mechanism": m, "rate": rate, "n": len(g),
                        **{k: mean(k) for k in ("offered_valid_rate", "sustained_rate", "keep_up_ratio",
                                                "latency_first10_s", "latency_last10_s", "final_ratio",
                                                "resolved_ratio", "conflict_races", "sustained_unshifted",
                                                "latency_growth", "final_latency_p95_s",
                                                "drain_s", "node_cpu_util", "client_lag_p95_s")},
                        "keeps_up_all_reps": keeps})
    with open(os.path.join(OUT, "batchS_summary.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(summary[0]))
        w.writeheader()
        w.writerows(summary)
    for s in summary:
        print(f"{s['mechanism']:9s} {s['rate']:4} offered {s['offered_valid_rate']:7.1f} sustained "
              f"{s['sustained_rate']:7.1f} keep-up {s['keep_up_ratio']:.2f} lat {s['latency_first10_s']:.2f}->"
              f"{s['latency_last10_s']:.2f} final {s['final_ratio']:.3f} resolved {s['resolved_ratio']:.3f} races {s['conflict_races']:.0f} cpu {s['node_cpu_util'] or 0:.2f} "
              f"lag95 {s['client_lag_p95_s']:.3f} keeps_up={s['keeps_up_all_reps']}")
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots(figsize=(6.5, 4))
    for m in ORDER:
        pts = [(s["offered_valid_rate"], s["sustained_rate"]) for s in summary if s["mechanism"] == m]
        if pts:
            ax.plot(*zip(*pts), marker="o", color=COLORS[m], label=m, linewidth=2)
    top = max(s["offered_valid_rate"] for s in summary) * 1.05
    ax.plot([0, top], [0, top], color="#999", linestyle="--", linewidth=1, label="keeping up")
    ax.set_xlabel("offered valid credentials (tx/s)")
    ax.set_ylabel("finalised during the load (tx/s)")
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(frameon=False, fontsize=8)
    fig.tight_layout()
    fig.savefig(os.path.join(OUT, "F16_sustained_capacity.png"), dpi=160)


if __name__ == "__main__":
    main()
