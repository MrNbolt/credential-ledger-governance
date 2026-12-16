"""Summarise one run directory into summary.json (standard library only).

Every number is computed from the raw files in the run directory:
  client/submissions.csv, client/queries.csv, client/client_summary.json,
  nodes/<node>/events.csv, nodes/<node>/resources.csv,
  nodes/<node>/final_state.json, nodes/<node>/best_chain.json

Definitions
- commit latency  : time a transaction first appears in a block on a node's
                    best chain (last tx_commit event, i.e. the one that
                    persisted) minus the client's send time. Per transaction
                    we take the median over nodes.
- final latency   : same, using the mechanism's own finality event (tx_final).
- final TPS       : transactions final on every node / (time the last of them
                    became final on its median node - first client send).
- stale blocks    : valid blocks a node knows that are not on its final best
                    chain (forks).
- consistency     : all nodes have identical best-chain block ids at every
                    height up to the lowest final height among nodes.
CPU seconds are measured; no energy figure is produced unless a power
coefficient is supplied explicitly (it would be an estimate).
"""
import csv
import glob
import json
import os
import statistics
import sys
from collections import defaultdict


def describe(values):
    values = [v for v in values if v is not None]
    if not values:
        return {"n": 0}
    vs = sorted(values)
    p95 = vs[min(len(vs) - 1, int(round(0.95 * (len(vs) - 1))))]
    return {"n": len(vs), "mean": statistics.fmean(vs), "median": statistics.median(vs),
            "sd": statistics.stdev(vs) if len(vs) > 1 else 0.0, "min": vs[0], "p95": p95,
            "max": vs[-1]}


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


def summarize(run_dir, watts_per_cpu_second=None):
    subs = read_csv(os.path.join(run_dir, "client", "submissions.csv"))
    queries = read_csv(os.path.join(run_dir, "client", "queries.csv"))
    with open(os.path.join(run_dir, "client", "client_summary.json")) as f:
        client = json.load(f)
    send_time = {r["tx_id"]: float(r["t_send"]) for r in subs if r["kind"] != "invalid_duplicate_tx"}
    kind_of = {r["tx_id"]: r["kind"] for r in subs if r["kind"] != "invalid_duplicate_tx"}

    all_dirs = sorted(glob.glob(os.path.join(run_dir, "nodes", "*")))
    # a permanently crashed node (Approach C recovery runs) never writes its final
    # state; it is reported separately and left out of the live-node metrics
    node_dirs = [d for d in all_dirs if os.path.exists(os.path.join(d, "final_state.json"))]
    crashed_nodes = [os.path.basename(d) for d in all_dirs if d not in node_dirs]
    byzantine = {}
    gpath = os.path.join(run_dir, "config", "genesis.json")
    if os.path.exists(gpath):
        with open(gpath) as f:
            byzantine = (json.load(f).get("mech_params", {}).get("byzantine") or {})
    security = defaultdict(lambda: defaultdict(int))   # honest-node security events
    commit = defaultdict(dict)   # tx -> node -> t
    final = defaultdict(dict)
    rejections = defaultdict(lambda: defaultdict(int))
    per_node = {}
    finals, chains = {}, {}
    for nd in node_dirs:
        node = os.path.basename(nd)
        ev = read_csv(os.path.join(nd, "events.csv"))
        res = read_csv(os.path.join(nd, "resources.csv"))
        with open(os.path.join(nd, "final_state.json")) as f:
            finals[node] = json.load(f)
        with open(os.path.join(nd, "best_chain.json")) as f:
            chains[node] = json.load(f)
        reorg_depths = []
        produced = 0
        for e in ev:
            t, kind, obj = float(e["ts"]), e["event"], e["obj_id"]
            if kind == "tx_commit":
                commit[obj][node] = t
            elif kind == "tx_uncommit":
                commit[obj].pop(node, None)
            elif kind == "tx_final":
                final[obj][node] = t
            elif kind in ("tx_rejected", "tx_dropped"):
                k = ("invalid_duplicate_tx" if e["info"] == "duplicate_seen"
                     else kind_of.get(obj, "unlisted"))
                rejections[k][f"{kind}:{e['info']}"] += 1
            elif kind == "reorg":
                reorg_depths.append(int(e["info"].split("=")[1]))
            elif kind == "block_produced":
                produced += 1
            if node not in byzantine and kind in ("block_rejected", "pbft_reject", "hybrid_reject",
                                                  "equivocation_detected", "finality_violation"):
                security[kind][e["info"].split(";")[0]] += 1
            if kind == "byzantine_action":
                security["byzantine_action:" + node][e["info"].split(";")[0]] += 1
        cpu = [int(r["cpu_usec"]) for r in res if r["cpu_usec"] not in ("", "None")]
        # a restarted node (crash test) resets its process CPU counter: sum the
        # increments instead of last - first
        cpu_used = sum(max(0, b - a) for a, b in zip(cpu, cpu[1:])) / 1e6 if len(cpu) > 1 else None
        mem = [int(r["mem_bytes"]) for r in res if r["mem_bytes"] not in ("", "None")]
        per_node[node] = {
            "source": res[0]["source"] if res else "",
            "cpu_seconds": cpu_used,
            "restarted": any(e["event"] == "node_restart" for e in ev),
            "mem_mean_mb": statistics.fmean(mem) / 2 ** 20 if mem else None,
            "mem_max_mb": max(mem) / 2 ** 20 if mem else None,
            "app_bytes_sent": finals[node]["app_bytes_sent"],
            "app_bytes_recv": finals[node]["app_bytes_recv"],
            "blocks_produced": produced,
            "reorgs": len(reorg_depths), "max_reorg_depth": max(reorg_depths, default=0),
            "stale_blocks": finals[node]["blocks_known"] - (finals[node]["height"] + 1),
            "height": finals[node]["height"], "final_height": finals[node]["final_height"],
            "finality_violations": finals[node]["counters"]["finality_violations"],
            "mempool_at_end": finals[node]["mempool"],
        }

    for node in per_node:
        per_node[node]["byzantine"] = byzantine.get(node)
    # all agreement and finality metrics are over HONEST nodes only (attack runs)
    nodes = [n for n in per_node if n not in byzantine]
    honest_finals = {n: finals[n] for n in nodes}
    min_final = min(f["final_height"] for f in honest_finals.values())
    prefixes = {n: [b["id"] for b in chains[n][: min_final + 1]] for n in nodes}
    consistent = len({tuple(p) for p in prefixes.values()}) == 1
    valid_txs = [tx for tx in send_time if kind_of[tx] in ("valid_issue", "valid_revoke")]

    def lat(table):
        out = []
        for tx in send_time:
            times = [table[tx][n] for n in nodes if n in table.get(tx, {})]
            if len(times) == len(nodes):
                out.append(statistics.median(times) - send_time[tx])
        return out

    commit_lat, final_lat = lat(commit), lat(final)
    final_all = [tx for tx in send_time if all(n in final.get(tx, {}) for n in nodes)]
    t_first = min(float(r["t_send"]) for r in subs)
    last_final = max((statistics.median(final[tx][n] for n in nodes) for tx in final_all),
                     default=None)
    tps_final = (len(final_all) / (last_final - t_first)) if last_final else 0.0

    committed_invalid = defaultdict(int)
    for tx in final_all:
        if kind_of[tx].startswith("invalid"):
            committed_invalid[kind_of[tx]] += 1
    n_conflict = sum(1 for r in subs if r["kind"] == "invalid_conflicting_issue")

    chain_ref = chains[nodes[0]]
    times = [b["time"] for b in chain_ref[1:]]
    intervals = [b - a for a, b in zip(times, times[1:])]
    cpu_total = sum(p["cpu_seconds"] or 0 for p in per_node.values())
    ack_by_kind = defaultdict(lambda: defaultdict(int))
    for r in subs:   # what the receiving node answered at submission time
        ack_by_kind[r["kind"]][r["reason"]] += 1
    ack_by_kind = {k: dict(v) for k, v in ack_by_kind.items()}
    mech_totals = defaultdict(int)
    for f in finals.values():
        for k, v in f.get("mechanism_stats", {}).items():
            if isinstance(v, (int, float)):
                mech_totals[k] += v

    summary = {
        "run_dir": os.path.basename(run_dir),
        "nodes": len(per_node),
        "honest_nodes": len(nodes),
        "submissions": len(subs),
        "valid_expected": len(valid_txs),
        "final_on_all_nodes": len(final_all),
        "valid_final_on_all_nodes": sum(1 for tx in final_all if tx in valid_txs),
        "invalid_final_on_all_nodes": dict(committed_invalid),
        "conflicting_issue_submissions": n_conflict,
        "drain_target_reached": client["drain_target_reached"],
        "tps_final": tps_final,
        "commit_latency_s": describe(commit_lat),
        "final_latency_s": describe(final_lat),
        "block_interval_s": describe(intervals),
        "best_chain_height_node1": len(chain_ref) - 1,
        "txs_per_block": describe([b["n_tx"] for b in chain_ref[1:]]),
        "consistent_final_prefix": consistent,
        "min_final_height": min_final,
        "distinct_tips": len({f["tip"] for f in honest_finals.values()}),
        "distinct_final_state_hashes": len({f["state_hash_final"] for f in honest_finals.values()}),
        "byzantine_nodes": byzantine,
        "crashed_nodes": crashed_nodes,
        "recovery": recovery_analysis(run_dir),
        "security_events_honest": {k: dict(v) for k, v in security.items()},
        "mechanism_stats_node": finals[nodes[0]].get("mechanism_stats", {}),
        "queries": {"n": len(queries), "correct": sum(1 for q in queries if q["correct"] == "True"),
                    "latency_ms": describe([float(q["latency_ms"]) for q in queries])},
        "node_rejections_by_kind": {k: dict(v) for k, v in rejections.items()},
        "client_ack_by_kind": ack_by_kind,
        "mechanism_stats_total": mech_totals,
        "cpu_seconds_total": cpu_total,
        "energy_estimate_joules": (cpu_total * watts_per_cpu_second
                                   if watts_per_cpu_second else None),
        "per_node": per_node,
    }
    summary["fault"] = fault_analysis(run_dir, node_dirs)
    with open(os.path.join(run_dir, "summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    return summary


def recovery_analysis(run_dir):
    """R2 certified recovery (Approach C): stall detection and certificate timeline
    from the governance monitor's log, and when finality resumed."""
    rows = read_csv(os.path.join(run_dir, "client", "governance.csv")) \
        if os.path.exists(os.path.join(run_dir, "client", "governance.csv")) else []
    out = {"certificates": 0}
    for r in rows:
        if r["event"] == "certificate_issued":
            out["certificates"] += 1
            out.setdefault("first_certificate_ts", float(r["ts"]))
            out.setdefault("first_certificate", r["detail"])
        elif r["event"] == "certificate_delivered":
            out.setdefault("first_delivery", r["detail"])
        elif r["event"] in ("stall_no_round", "no_absent_members", "no_plan"):
            out[r["event"]] = out.get(r["event"], 0) + 1
    return out


def fault_analysis(run_dir, node_dirs):
    """Progress during a fault and recovery afterwards (crash / partition runs).

    - progress_final_blocks_during_fault: blocks that became final on a healthy
      (non-target) reference node between fault start and fault end;
    - recovery_s per target node: time from fault end until that node's
      final height first reaches the reference node's final height at fault end.
    """
    path = os.path.join(run_dir, "fault_events.csv")
    exp_path = os.path.join(run_dir, "experiment.json")
    if not os.path.exists(path) or not os.path.exists(exp_path):
        return None
    with open(exp_path) as f:
        fault = json.load(f).get("fault")
    rows = read_csv(path)
    if not fault or not rows:
        return None
    t0 = min(float(r["ts"]) for r in rows if r["action"].endswith("_start"))
    ends = [float(r["ts"]) for r in rows if r["action"].endswith("_end")]
    t1 = max(ends) if ends else None
    events = {os.path.basename(nd): read_csv(os.path.join(nd, "events.csv")) for nd in node_dirs}
    healthy = [n for n in events if n not in fault["targets"]]
    ref = healthy[0]

    def final_heights(node):
        return [(float(e["ts"]), int(e["height"])) for e in events[node]
                if e["event"] == "block_final"]

    ref_final = final_heights(ref)
    during = sum(1 for t, _ in ref_final if t0 <= t <= (t1 or float("inf")))
    ref_at_end = max((h for t, h in ref_final if t <= (t1 or 0)), default=0)
    # longest interval without a new final block at the reference node, from the fault
    # start to the end of its log (a halted chain counts until the run ended)
    end_ts = max((float(e["ts"]) for e in events[ref]), default=t0)
    marks = [t0] + sorted(t for t, _ in ref_final if t >= t0) + [end_ts]
    max_gap = max((b - a for a, b in zip(marks, marks[1:])), default=0.0)
    recovery = {}
    for n in fault["targets"]:
        if t1 is None:
            recovery[n] = None
            continue
        hits = [t for t, h in final_heights(n) if t >= t1 and h >= ref_at_end]
        recovery[n] = (min(hits) - t1) if hits else None
    return {"type": fault["type"], "targets": fault["targets"], "start": t0, "end": t1,
            "duration_s": (t1 - t0) if t1 else None, "reference_node": ref,
            "progress_final_blocks_during_fault": during,
            "max_final_gap_s": max_gap,
            "reference_final_height_at_fault_end": ref_at_end,
            "recovery_s": recovery,
            "fault_commands_ok": all(r["returncode"] == "0" for r in rows)}


if __name__ == "__main__":
    s = summarize(sys.argv[1])
    brief = {k: v for k, v in s.items() if k != "per_node"}
    print(json.dumps(brief, indent=2))
