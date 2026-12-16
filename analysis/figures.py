"""Thesis figures from analysis/out/<label>_summary.csv (written by analysis.aggregate).

Every figure shows run-level means with 95% CI error bars (t, n = runs) and has a
companion table (the summary CSV), because three palette colours are below 3:1
contrast on white. Mechanism colours are fixed per mechanism (never by rank) and
each mechanism also has its own marker shape, so identity is not colour-alone and
survives grayscale printing.

Usage: python -m analysis.figures --label batch1
"""
import argparse
import csv
import os

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")
ORDER = ["hybrid", "hybrid_c", "pbft", "poa", "dpos", "pos", "pow"]
LABEL = {"hybrid": "Hybrid A", "hybrid_c": "Hybrid C", "pbft": "PBFT", "poa": "PoA", "dpos": "DPoS", "pos": "PoS",
         "pow": "PoW"}
COLOR = {"hybrid": "#2a78d6", "pbft": "#eb6834", "poa": "#1baf7a", "dpos": "#eda100",
         "pos": "#e87ba4", "pow": "#008300", "hybrid_c": "#6250d6"}   # validated categorical slots 1-7
MARKER = {"hybrid": "o", "pbft": "s", "poa": "^", "dpos": "D", "pos": "v", "pow": "P", "hybrid_c": "X"}
INK, MUTED, GRID = "#0b0b0b", "#52514e", "#e4e3df"


def style(ax, title, xlabel, ylabel):
    ax.set_title(title, loc="left", fontsize=11, color=INK, pad=10)
    ax.set_xlabel(xlabel, color=MUTED, fontsize=9)
    ax.set_ylabel(ylabel, color=MUTED, fontsize=9)
    ax.grid(True, axis="y", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=MUTED, labelsize=8)


def num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def log_floor(sel, metric):
    """Axis floor for log plots: one third of the smallest mean. 95% CIs from three
    runs can reach zero; such whiskers are cut at this floor (stated in captions)."""
    means = [num(r[f"{metric}_mean"]) for r in sel if num(r[f"{metric}_mean"])]
    return min(means) / 3 if means else 1e-3


def load(label):
    with open(os.path.join(OUT, f"{label}_summary.csv"), newline="") as f:
        return list(csv.DictReader(f))


def line_figure(rows, family, xkey, metric, title, xlabel, ylabel, fname, logy=False,
                fixed=None):
    sel = [r for r in rows if r["family"] == family and all(r[k] == str(v) for k, v in (fixed or {}).items())]
    if not sel:
        return None
    fig, ax = plt.subplots(figsize=(6.4, 3.8), dpi=200)
    xs_all = sorted({num(r[xkey]) for r in sel})
    span = (max(xs_all) - min(xs_all)) or 1.0
    present = [m for m in ORDER if any(r["mechanism"] == m for r in sel)]
    # small horizontal dodge so series with near-identical values (e.g. hybrid and PBFT)
    # stay visible; the hybrid is drawn last so it is on top
    dodge = {m: (i - (len(present) - 1) / 2) * span * 0.008 for i, m in enumerate(present)}
    for m in list(reversed(ORDER)):
        pts = sorted(((num(r[xkey]), r) for r in sel if r["mechanism"] == m and num(r[f"{metric}_mean"]) is not None),
                     key=lambda t: t[0])
        if not pts:
            continue
        xs = [p[0] + dodge.get(m, 0.0) for p in pts]
        ys = [num(p[1][f"{metric}_mean"]) for p in pts]
        lo = [y - (num(p[1][f"{metric}_ci_lo"]) if num(p[1][f"{metric}_ci_lo"]) is not None else y)
              for y, p in zip(ys, pts)]
        hi = [(num(p[1][f"{metric}_ci_hi"]) if num(p[1][f"{metric}_ci_hi"]) is not None else y) - y
              for y, p in zip(ys, pts)]
        if logy:   # log axis: whiskers are cut at the axis floor (noted in the caption)
            floor = log_floor(sel, metric)
            lo = [min(l, y - floor) for l, y in zip(lo, ys)]
        ax.errorbar(xs, ys, yerr=[lo, hi], color=COLOR[m], marker=MARKER[m], markersize=6,
                    linewidth=2, capsize=3, elinewidth=1, label=LABEL[m],
                    markeredgecolor="white", markeredgewidth=0.8,
                    zorder=5 if m == "hybrid" else 3,
                    linestyle="--" if m == "hybrid" else "-")
    if logy:
        ax.set_yscale("log")
        ax.set_ylim(bottom=log_floor(sel, metric))
        ylabel += " (log scale)"
    ax.set_xticks(xs_all)
    handles, labels = ax.get_legend_handles_labels()
    order = [labels.index(LABEL[m]) for m in ORDER if LABEL[m] in labels]
    handles, labels = [handles[i] for i in order], [labels[i] for i in order]
    style(ax, title, xlabel, ylabel)
    ax.legend(handles, labels, frameon=False, fontsize=8, ncol=3, loc="upper left",
              bbox_to_anchor=(0, -0.18))
    fig.tight_layout()
    path = os.path.join(OUT, fname)
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def bar_figure(rows, family, metric, title, ylabel, fname, fixed=None, logy=False):
    sel = [r for r in rows if r["family"] == family and all(r[k] == str(v) for k, v in (fixed or {}).items())]
    mechs = [m for m in ORDER if any(r["mechanism"] == m and num(r[f"{metric}_mean"]) is not None for r in sel)]
    if not mechs:
        return None
    fig, ax = plt.subplots(figsize=(6.4, 3.6), dpi=200)
    for i, m in enumerate(mechs):
        r = next(r for r in sel if r["mechanism"] == m)
        y = num(r[f"{metric}_mean"])
        lo, hi = num(r[f"{metric}_ci_lo"]), num(r[f"{metric}_ci_hi"])
        ax.bar(i, y, width=0.62, color=COLOR[m], edgecolor="white", linewidth=2)
        if lo is not None and hi is not None:
            ax.errorbar(i, y, yerr=[[y - max(lo, y * 0.001 if logy else lo)], [hi - y]],
                        color=INK, capsize=3, elinewidth=1)
        ax.annotate(f"{y:.3g}", (i, y), xytext=(0, 4), textcoords="offset points",
                    ha="center", fontsize=7, color=MUTED)
    ax.set_xticks(range(len(mechs)), [LABEL[m] for m in mechs])
    if logy:
        ax.set_yscale("log")
        ylabel += " (log scale)"
    style(ax, title, "", ylabel)
    fig.tight_layout()
    path = os.path.join(OUT, fname)
    fig.savefig(path, bbox_inches="tight")
    plt.close(fig)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", default="batch1")
    a = ap.parse_args()
    rows = load(a.label)
    L = a.label
    made = [
        line_figure(rows, "P1", "nodes", "final_latency_median_s",
                    "Finality latency vs network size (10 tx/s)", "Nodes (N)",
                    "Median time to finality (s)", f"{L}_F1_latency_vs_N.png", logy=True),
        line_figure(rows, "P1", "nodes", "cpu_s_per_final_tx",
                    "CPU cost per final transaction vs network size", "Nodes (N)",
                    "CPU-seconds per final tx (all nodes)", f"{L}_F2_cpu_per_tx_vs_N.png", logy=True),
        line_figure(rows, "P1", "nodes", "bytes_sent_per_final_tx",
                    "Network cost per final transaction vs network size", "Nodes (N)",
                    "Bytes sent per final tx (all nodes)", f"{L}_F3_bytes_per_tx_vs_N.png", logy=True),
        line_figure(rows, "P2", "rate", "tps_final",
                    "Achieved throughput vs offered load (N = 10)", "Offered load (tx/s)",
                    "Final transactions per second", f"{L}_F4_throughput_vs_load.png"),
        line_figure(rows, "P2", "rate", "final_latency_median_s",
                    "Finality latency vs offered load (N = 10)", "Offered load (tx/s)",
                    "Median time to finality (s)", f"{L}_F5_latency_vs_load.png", logy=True),
        bar_figure(rows, "FC", "fault_final_blocks_during_fault",
                   "Blocks finalised while one node was crashed (N = 4, 20 s)",
                   "Final blocks during the crash", f"{L}_F6_crash_progress.png"),
        bar_figure(rows, "FC", "fault_recovery_max_s",
                   "Recovery time of the crashed node after restart (N = 4)",
                   "Seconds until caught up", f"{L}_F7_crash_recovery.png"),
        bar_figure(rows, "FP", "fault_final_blocks_during_fault",
                   "Blocks finalised by the majority during a 30 s partition (N = 10)",
                   "Final blocks during the partition", f"{L}_F8_partition_progress.png"),
        bar_figure(rows, "FP", "fault_max_final_gap_s",
                   "Longest time without a new final block, 30 s partition (N = 10)",
                   "Longest finality gap (s)", f"{L}_F10_partition_gap.png"),
        bar_figure(rows, "FX", "fault_max_final_gap_s",
                   "Longest finality gap: 3 of 7 committee members crash permanently (N = 10)",
                   "Longest finality gap (s)", f"{L}_F11_permanent_crash_gap.png"),
        bar_figure(rows, "FX", "valid_final_ratio",
                   "Share of valid credentials final on all live nodes, permanent crash",
                   "Valid final / expected", f"{L}_F12_permanent_crash_final.png"),
        bar_figure(rows, "FPL", "fault_max_final_gap_s",
                   "Longest finality gap: 120 s partition of 3 committee members (N = 10)",
                   "Longest finality gap (s)", f"{L}_F13_long_partition_gap.png"),
        bar_figure(rows, "FP", "fault_recovery_max_s",
                   "Recovery of the isolated nodes after the partition (N = 10)",
                   "Seconds until caught up", f"{L}_F9_partition_recovery.png"),
    ]
    for p in made:
        if p:
            print("written", p)


if __name__ == "__main__":
    main()
