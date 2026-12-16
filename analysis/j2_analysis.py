"""Batch J2 analysis (Journal paper 2, items 20, 21, 22, 25). RO3, RO4.

Pre-registered in documentation/EXPERIMENT_LOG.md D-018 before any J2 run.

For every run marked ok in results/batches/batchJ2_<plan>/progress.csv:
  validity  same git commit for every run, no uncommitted changes, laptop on mains power
            (Win32_Battery BatteryStatus 2), agreement (one final prefix, one state hash),
            no invalid credential final, audit replay ok on two live nodes;
  timing    run median and p95 finality latency (summary.json), achieved final tps;
  governance time to effect = for each accepted governance transaction, the time from
            submission (client/governance_tx.csv t_send) until the LAST live node logged it
            final (nodes/*/events.csv tx_final); run median;
  growth    final height, bytes of chain_blocks.json per block (node-01), app bytes sent;
  replay    offline audit replay time per block on the analysis machine (not in-node time);
  loss      emulated messages dropped (final_state.json app_msgs_dropped).

Overhead equivalence (item 20, plan core): unit = run; statistic = run median finality
latency; groups G6 (no governance) and GH (governance-heavy), 20 runs each. Reported:
group means and medians, difference GH - G6 with Welch 95% CI, a bootstrap 95% CI of the
difference of group medians (10,000 resamples, seed 20261216), and TOST (Schuirmann 1987)
at alpha = 0.05 with equivalence margin +/- 5% of the G6 mean: equivalent if the Welch 90%
CI of the difference lies inside the margin.

Usage: python -m analysis.j2_analysis core|net|scale [--allow-dirty] [--progress PATH]
Writes analysis/out/j2_<plan>_runs.csv and analysis/out/j2_<plan>_report.json.
"""
import argparse
import csv
import glob
import json
import os
import random
import re
import statistics as st
import sys
import time

from governance.audit_chain import audit

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def last_final_times(run_dir, live):
    """tx id -> time the last live node logged it final."""
    out = {}
    for n in live:
        p = os.path.join(run_dir, "nodes", n, "events.csv")
        seen = {}
        for r in csv.DictReader(open(p)):
            if r["event"] == "tx_final":
                seen.setdefault(r["obj_id"], float(r["ts"]))
        for tx, ts in seen.items():
            out.setdefault(tx, []).append(ts)
    return {tx: max(v) for tx, v in out.items() if len(v) == len(live)}


def run_row(run_dir):
    exp = json.load(open(os.path.join(run_dir, "experiment.json")))
    s = json.load(open(os.path.join(run_dir, "summary.json")))
    snap = json.load(open(os.path.join(run_dir, "host_snapshot_before.json")))
    byz = set(s.get("byzantine_nodes") or {})
    live = [n for n in sorted(s["per_node"]) if n not in byz and n not in s.get("crashed_nodes", [])]
    t0 = time.perf_counter()
    audits, chain = {}, None
    for n in (live[0], live[-1]):
        rep, ch = audit(run_dir, n)
        audits[n] = rep["ok"]
        chain = chain or ch
    replay_s = (time.perf_counter() - t0) / 2
    height = len(chain.best_path()) - 1
    fin = last_final_times(run_dir, live)
    gpath = os.path.join(run_dir, "client", "governance_tx.csv")
    gtx = list(csv.DictReader(open(gpath))) if os.path.exists(gpath) else []
    effect = [fin[g["tx_id"]] - float(g["t_send"]) for g in gtx
              if g["ok"] == "True" and g["action"] not in ("VOTE", "REVOKE") and g["tx_id"] in fin]
    accepted_gov = sum(1 for g in gtx if g["ok"] == "True" and g["action"] not in ("VOTE", "REVOKE"))
    dropped = 0
    for n in live:
        fs = json.load(open(os.path.join(run_dir, "nodes", n, "final_state.json")))
        dropped += fs.get("app_msgs_dropped", 0)
    p = exp["params"]
    m = re.search(r"EstimatedChargeRemaining\D+(\d+).*BatteryStatus\D+(\d+)", snap.get("battery", ""), re.S)
    fl = s.get("final_latency_s") or {}
    return {
        "run": os.path.basename(run_dir), "family": exp["family"], "rep": exp.get("rep"),
        "nodes": exp["nodes"], "bodies": sum((p.get("voter_groups") or {"a": 6}).values()),
        "delay_ms": p.get("net_delay_ms", 0), "loss": p.get("net_loss", 0.0),
        "git_commit": snap["git_commit"], "dirty": snap["git_uncommitted_changes"],
        "on_mains": bool(m and m.group(2) == "2"), "docker_cpus_mem": snap.get("docker_cpus_mem"),
        "consistent": s["consistent_final_prefix"], "state_hashes": s["distinct_final_state_hashes"],
        "valid_final": s["valid_final_on_all_nodes"],
        "invalid_final": len(s["invalid_final_on_all_nodes"] or {}),
        "audit_ok": all(audits.values()),
        "final_latency_median_s": fl.get("median"), "final_latency_p95_s": fl.get("p95"),
        "tps_final": s.get("tps_final"), "final_height": height,
        "chain_bytes_per_block": round(os.path.getsize(os.path.join(
            run_dir, "nodes", live[0], "chain_blocks.json")) / max(height, 1), 1),
        "app_bytes_sent": sum(json.load(open(os.path.join(run_dir, "nodes", n, "final_state.json")))
                              .get("app_bytes_sent", 0) for n in live),
        "gov_accepted": accepted_gov, "gov_effect_n": len(effect),
        "gov_effect_median_s": st.median(effect) if effect else None,
        "gov_effect_max_s": max(effect) if effect else None,
        "replay_ms_per_block": round(1000 * replay_s / max(height, 1), 3),
        "msgs_dropped": dropped,
        "gov_tx": ";".join(f"{g['action']}:{g['ok']}:{g['reason']}" for g in gtx if g["action"] != "VOTE"),
    }


def tost(x, y, margin_frac=0.05, alpha=0.05, seed=20261216):
    from scipy import stats
    mx, my = st.mean(x), st.mean(y)
    vx, vy = st.variance(x) / len(x), st.variance(y) / len(y)
    se = (vx + vy) ** 0.5
    df = (vx + vy) ** 2 / (vx ** 2 / (len(x) - 1) + vy ** 2 / (len(y) - 1))
    d, m = my - mx, margin_frac * mx
    ci = lambda lvl: (d - stats.t.ppf(1 - (1 - lvl) / 2, df) * se,
                      d + stats.t.ppf(1 - (1 - lvl) / 2, df) * se)
    p_lower = 1 - stats.t.cdf((d + m) / se, df)
    p_upper = stats.t.cdf((d - m) / se, df)
    rng, boots = random.Random(seed), []
    for _ in range(10000):
        bx = [rng.choice(x) for _ in x]
        by = [rng.choice(y) for _ in y]
        boots.append(st.median(by) - st.median(bx))
    boots.sort()
    ci90 = ci(0.90)
    return {"n_g6": len(x), "n_gh": len(y), "mean_g6": mx, "mean_gh": my,
            "median_g6": st.median(x), "median_gh": st.median(y),
            "sd_g6": st.stdev(x), "sd_gh": st.stdev(y),
            "diff_mean": d, "diff_pct_of_g6": 100 * d / mx, "welch_df": df,
            "ci95": ci(0.95), "ci90": ci90, "margin": [-m, m], "margin_frac": margin_frac,
            "p_tost": max(p_lower, p_upper), "alpha": alpha,
            "equivalent": ci90[0] > -m and ci90[1] < m,
            "boot_ci95_diff_median": [boots[249], boots[9749]],
            "values_g6": x, "values_gh": y}


def summarise(rows, keys):
    groups = {}
    for r in rows:
        groups.setdefault(tuple(r[k] for k in keys), []).append(r)
    out = []
    for k, rs in sorted(groups.items()):
        lat = [r["final_latency_median_s"] for r in rs if r["final_latency_median_s"] is not None]
        eff = [r["gov_effect_median_s"] for r in rs if r["gov_effect_median_s"] is not None]
        out.append({**dict(zip(keys, k)), "runs": len(rs),
                    "all_agree": all(r["consistent"] and r["state_hashes"] == 1 for r in rs),
                    "all_audits_ok": all(r["audit_ok"] for r in rs),
                    "no_invalid_final": all(r["invalid_final"] == 0 for r in rs),
                    "latency_median_of_runs_s": st.median(lat) if lat else None,
                    "latency_min_max_s": [min(lat), max(lat)] if lat else None,
                    "p95_median_of_runs_s": st.median([r["final_latency_p95_s"] for r in rs]),
                    "tps_median": st.median([r["tps_final"] for r in rs]),
                    "gov_effect_median_of_runs_s": st.median(eff) if eff else None,
                    "gov_accepted": sorted({r["gov_accepted"] for r in rs}),
                    "final_height_median": st.median([r["final_height"] for r in rs]),
                    "chain_bytes_per_block_median": st.median([r["chain_bytes_per_block"] for r in rs]),
                    "replay_ms_per_block_median": st.median([r["replay_ms_per_block"] for r in rs]),
                    "msgs_dropped_median": st.median([r["msgs_dropped"] for r in rs])})
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("plan", choices=["core", "net", "scale", "smoke"])
    ap.add_argument("--progress")
    ap.add_argument("--allow-dirty", action="store_true",
                    help="testing only: do not refuse runs with uncommitted changes/mixed commits")
    a = ap.parse_args()
    prog = a.progress or os.path.join(REPO, "results", "batches", f"batchJ2_{a.plan}", "progress.csv")
    rows = []
    for r in csv.DictReader(open(prog)):
        if r["status"] != "ok":
            continue
        run_dir = re.search(r"results in: (.*)$", r["results_line"]).group(1).strip()
        run_dir = os.path.join(REPO, "results", os.path.basename(run_dir.replace("\\", "/")))
        rows.append(run_row(run_dir))
        x = rows[-1]
        print(x["family"], x["nodes"], x["bodies"], x["delay_ms"], x["loss"], x["rep"],
              "agree", x["consistent"] and x["state_hashes"] == 1, "audit", x["audit_ok"],
              "lat", x["final_latency_median_s"])
    commits = sorted({r["git_commit"] for r in rows})
    validity = {"runs": len(rows), "commits": commits, "single_commit": len(commits) == 1,
                "any_dirty": any(r["dirty"] for r in rows),
                "all_on_mains": all(r["on_mains"] for r in rows),
                "docker": sorted({r["docker_cpus_mem"] or "" for r in rows})}
    if not a.allow_dirty and (not validity["single_commit"] or validity["any_dirty"]):
        print("REFUSED: runs come from more than one commit or with uncommitted changes:", validity)
        sys.exit(2)
    report = {"plan": a.plan, "validity": validity}
    if a.plan == "core":
        report["by_family"] = summarise(rows, ["family"])
        first10 = [r for r in rows if r["family"] != "GH" and int(r["rep"]) <= 10]
        report["item21_g1_g6_x10"] = summarise(first10, ["family"])
        g6 = [r["final_latency_median_s"] for r in rows if r["family"] == "G6"]
        gh = [r["final_latency_median_s"] for r in rows if r["family"] == "GH"]
        if len(g6) >= 2 and len(gh) >= 2:
            report["overhead_tost"] = tost(g6, gh)
    elif a.plan == "net":
        report["by_condition"] = summarise(rows, ["family", "delay_ms", "loss"])
    elif a.plan == "scale":
        report["by_scale"] = summarise(rows, ["family", "nodes", "bodies"])
    else:
        report["runs"] = summarise(rows, ["family", "nodes", "bodies", "delay_ms", "loss"])
    os.makedirs(os.path.join(REPO, "analysis", "out"), exist_ok=True)
    keys = list(rows[0]) if rows else []
    with open(os.path.join(REPO, "analysis", "out", f"j2_{a.plan}_runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    with open(os.path.join(REPO, "analysis", "out", f"j2_{a.plan}_report.json"), "w") as f:
        json.dump(report, f, indent=1, default=str)
    print(json.dumps({k: v for k, v in report.items() if k != "overhead_tost"}, indent=1, default=str)[:3000])
    if "overhead_tost" in report:
        t = report["overhead_tost"]
        print({k: t[k] for k in t if not k.startswith("values")})


if __name__ == "__main__":
    main()
