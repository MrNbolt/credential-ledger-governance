"""Additional metrics that the earlier aggregation did not report, computed
from the raw files every run already stored (no new runs needed).

Per run (all mechanisms):
  block_propagation_p50_s / p95_s  spread between the first and the last node that
        accepted the same block (block_accepted events; for BFT mechanisms a node
        accepts a block when it has committed it, so this also includes voting skew)
  consensus_completion_median_s    from the block's header time (when the proposer built
        it) to the median node's block_final event
  ledger_bytes_per_tx               size of the stored chain (chain_blocks.json, JSON) / transactions
        in it; only runs with dump_chain (batch G, platform) store full blocks
  peak_rss_mb_node                 highest resident memory of any node
  node_availability                share of the run each node process was up, averaged over
        nodes: every node writes one resources row per second, so gaps longer than 2 s
        (and a missing tail after a permanent crash) count as downtime. Process up-time only:
        a partitioned node is "up". (An earlier version used the client's status polls, which
        only cover the drain phase and therefore always gave 1.0; replaced 2026-11-24.)
  log_bytes_per_node               size of events.csv + resources.csv (measurement overhead)

Usage: python -m analysis.extra_metrics [--runs analysis/out/final_perf_runs.csv ...]
Writes analysis/out/extra_metrics_runs.csv and extra_metrics_summary.csv.
"""
import argparse
import csv
import glob
import json
import os
import statistics as st
from collections import defaultdict

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def pct(xs, q):
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(q * (len(xs) - 1) + 0.5))] if xs else None


def run_extra(run_dir):
    nodes = sorted(glob.glob(os.path.join(run_dir, "nodes", "*")))
    acc, fin = defaultdict(list), defaultdict(list)
    rss, logs, rows_ts = [], [], {}
    for nd in nodes:
        ev = os.path.join(nd, "events.csv")
        if os.path.exists(ev):
            seen = set()
            with open(ev) as f:
                next(f, None)
                for line in f:
                    p = line.split(",", 5)
                    if len(p) < 4:
                        continue
                    if p[2] == "block_accepted" and p[3] not in seen:
                        seen.add(p[3])
                        acc[p[3]].append(float(p[0]))
                    elif p[2] == "block_final":
                        fin[p[3]].append(float(p[0]))
        rs = os.path.join(nd, "resources.csv")
        if os.path.exists(rs):
            with open(rs) as f:
                rr = list(csv.DictReader(f))
            m = [float(x["mem_bytes"]) for x in rr if x.get("mem_bytes")]
            rows_ts[nd] = sorted(float(x["ts"]) for x in rr if x.get("ts"))
            if m:
                rss.append(max(m))
        logs.append(sum(os.path.getsize(os.path.join(nd, x)) for x in ("events.csv", "resources.csv")
                        if os.path.exists(os.path.join(nd, x))))
    spread = [max(t) - min(t) for t in acc.values() if len(t) >= max(2, len(nodes) // 2)]
    htime = {}
    for nd in nodes[:1]:
        bc = os.path.join(nd, "best_chain.json")
        if os.path.exists(bc):
            for b in json.load(open(bc)):
                if "time" in b:
                    htime[b["id"]] = b["time"]
    completion = [st.median(t) - htime[b] for b, t in fin.items() if b in htime]
    state_b = None
    cb = os.path.join(nodes[0], "chain_blocks.json") if nodes else ""
    if os.path.exists(cb):
        n = sum(len(b["txs"]) for b in json.load(open(cb)))
        state_b = os.path.getsize(cb) / n if n else None
    avail = None
    spans = [t for t in rows_ts.values() if len(t) > 1]
    if spans:
        t0, t1 = min(t[0] for t in spans), max(t[-1] for t in spans)
        per = []
        for t in rows_ts.values():
            if len(t) < 2 or t1 <= t0:
                continue
            down = sum(b - a for a, b in zip(t, t[1:]) if b - a > 2.0) + max(0.0, t1 - t[-1] - 2.0)
            per.append(1 - down / (t1 - t0))
        avail = sum(per) / len(per) if per else None
    return {"block_propagation_p50_s": pct(spread, 0.5), "block_propagation_p95_s": pct(spread, 0.95),
            "consensus_completion_median_s": st.median(completion) if completion else None,
            "ledger_bytes_per_tx": state_b,
            "peak_rss_mb_node": max(rss) / 2 ** 20 if rss else None,
            "node_availability": avail,
            "log_bytes_per_node": st.mean(logs) if logs else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--runs", nargs="+", default=[os.path.join(REPO, "analysis", "out",
                                                                "final_perf_runs.csv")])
    a = ap.parse_args()
    out = []
    for path in a.runs:
        for r in csv.DictReader(open(path)):
            rid = r.get("run_id") or r.get("run")          # batchG_runs.csv uses "run"
            d = os.path.join(REPO, "results", rid)
            if not os.path.isdir(d):
                continue
            row = {"run_id": rid, "family": r.get("family", ""),
                   "mechanism": r.get("mechanism") or "hybrid_c",   # batch G: hybrid C only
                   "nodes": r.get("nodes") or "10", "rate": r.get("rate") or "10"}
            row.update(run_extra(d))
            out.append(row)
    keys = list(out[0])
    os.makedirs(os.path.join(REPO, "analysis", "out"), exist_ok=True)
    with open(os.path.join(REPO, "analysis", "out", "extra_metrics_runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(out)
    groups = defaultdict(list)
    for r in out:
        groups[(r["family"], r["mechanism"], r["nodes"], r.get("rate", ""))].append(r)
    metrics = [k for k in keys if k not in ("run_id", "family", "mechanism", "nodes", "rate")]
    with open(os.path.join(REPO, "analysis", "out", "extra_metrics_summary.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["family", "mechanism", "nodes", "rate", "n"] + [f"{m}_{s}" for m in metrics
                                                                    for s in ("mean", "sd")])
        for g, rows in sorted(groups.items()):
            line = list(g) + [len(rows)]
            for m in metrics:
                xs = [r[m] for r in rows if r[m] is not None]
                line += [round(st.mean(xs), 6) if xs else "",
                         round(st.stdev(xs), 6) if len(xs) > 1 else ""]
            w.writerow(line)
    print(f"{len(out)} runs -> analysis/out/extra_metrics_*.csv")


if __name__ == "__main__":
    main()
