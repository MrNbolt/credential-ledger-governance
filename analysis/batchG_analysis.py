"""Batch G (RO3 governance in Docker) analysis.

For every run listed as ok in results/batches/batchG_governance/progress.csv:
  * agreement and validity from summary.json (as for every batch);
  * the independent audit replay on two live honest nodes (EG1);
  * each scripted governance action: was it accepted or rejected at submission
    (client/governance_tx.csv), and did the accepted ones take effect on the
    chain at the expected height (audit replay; EG2–EG4);
  * scenario-specific outcomes (who was elected, suspended, reinstated, which
    revocation succeeded);
  * G6 control: finality latency compared with Batch 3 P1 (hybrid C, N = 10).

Usage: python -m analysis.batchG_analysis [--progress PATH] [--b3 analysis/out/final_perf_runs.csv] [--out-prefix batchG]
Writes analysis/out/batchG_runs.csv and analysis/out/batchG_report.json.
"""
import argparse
import csv
import json
import os
import re
import statistics as st

from governance.audit_chain import audit

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def committees(chain):
    """Committee in force at each height of the best chain (parent state of each block)."""
    path = chain.best_path()
    return {h: chain.state_at(chain.blocks[path[h]]["header"]["prev"]).mech_data.get("committee", [])
            for h in range(1, len(path))}


def scenario_checks(fam, gtx, rep, chain):
    acts = [(r["action"], r["target"], r["ok"] == "True", r["reason"]) for r in gtx]
    md = chain.state_at(chain.best_path()[-1]).mech_data
    gov = md.get("governance", [])
    out = {}
    if fam == "G1":
        out["student_accredit_rejected"] = acts[0][2] is False and acts[0][3] == "gov_not_regulator"
        out["regulator_accredit_accepted"] = acts[1][2] is True
        com = committees(chain)
        acc_h = next((g["height"] for g in gov if g["action"] == "ACCREDIT"), None)
        first = min((h for h, c in com.items() if "node-10" in c), default=None)
        out["node10_first_committee_height"] = first
        out["node10_elected"] = first is not None and acc_h is not None and first > acc_h
    elif fam == "G2":
        out["no_approval_rejected"] = acts[0][3] == "gov_no_regulator_approval"
        out["regulator_only_rejected"] = acts[1][3] == "gov_insufficient_weight"
        out["gq_accepted"] = acts[2][2] is True
        d = next((g for g in gov if g["action"] == "DEACCREDIT"), None)
        if d:
            com = committees(chain)
            t, h = d["target"], d["height"]
            out["target"] = t
            out["served_until"] = max((x for x, c in com.items() if t in c and x > h), default=h)
            out["absent_after_next_election"] = all(t not in c for x, c in com.items()
                                                    if x > out["served_until"])
    elif fam == "G3":
        out["withdraw_accepted"] = acts[0][2] is True
        out["revoke_before_successor_rejected"] = acts[1][3] == "unauthorized_revoke"
        out["successor_accepted"] = acts[2][2] is True
        out["non_successor_revoke_rejected"] = acts[3][3] == "unauthorized_revoke"
        out["successor_revoke_accepted"] = acts[4][2] is True
        cred = chain.state_at(chain.best_path()[-1]).credentials.get("CRED-1-000003", {})
        out["final_status"] = f"{cred.get('status')}/{cred.get('revoked_by')}/{cred.get('revoke_reason')}"
    elif fam == "G4":
        out["suspend_self_accepted"] = acts[0][2] is True
        out["regulator_only_reinstate_rejected"] = acts[1][3] == "gov_insufficient_weight"
        out["gq_reinstate_accepted"] = acts[2][2] is True
        out["suspended_at_end"] = sorted(md.get("suspended", {}))
    elif fam == "G5":
        out["reinstate_submission"] = f"{acts[0][2]}:{acts[0][3]}"
        ev = [g for g in gov if g["action"] == "REINSTATE"]
        out["reinstated_height"] = ev[0]["height"] if ev else None
        s = md.get("suspended", {}).get("node-05")
        out["node05_suspended_at_end"] = f"{s['reason']}@{s['height']}" if s else "no"
        out["resuspended_after_reinstate"] = bool(s and ev and s["height"] > ev[0]["height"])
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--progress", default=os.path.join(REPO, "results", "batches",
                                                       "batchG_governance", "progress.csv"))
    ap.add_argument("--b3", default=os.path.join(REPO, "analysis", "out", "final_perf_runs.csv"))
    ap.add_argument("--out-prefix", default="batchG",
                    help="output names: <prefix>_runs.csv and <prefix>_report.json (default batchG)")
    a = ap.parse_args()
    rows = []
    for r in csv.DictReader(open(a.progress)):
        if r["status"] != "ok":
            continue
        run_dir = re.search(r"results in: (.*)$", r["results_line"]).group(1).strip()
        run_dir = os.path.join(REPO, "results", os.path.basename(run_dir.replace("\\", "/")))
        exp = json.load(open(os.path.join(run_dir, "experiment.json")))
        s = json.load(open(os.path.join(run_dir, "summary.json")))
        byz = set((s.get("byzantine_nodes") or {}))
        live = [n for n in sorted(s["per_node"]) if n not in byz and n not in s.get("crashed_nodes", [])]
        audits = {}
        chain = None
        for n in (live[0], live[-1]):
            rep, ch = audit(run_dir, n)
            audits[n] = rep["ok"]
            chain = chain or ch
        gpath = os.path.join(run_dir, "client", "governance_tx.csv")
        gtx = list(csv.DictReader(open(gpath))) if os.path.exists(gpath) else []
        row = {"run": os.path.basename(run_dir), "family": exp["family"], "rep": r["rep"],
               "consistent": s["consistent_final_prefix"],
               "state_hashes": s["distinct_final_state_hashes"],
               "valid_final": s["valid_final_on_all_nodes"],
               "invalid_final": len(s["invalid_final_on_all_nodes"] or {}),
               "final_latency_median_s": (s.get("final_latency_s") or {}).get("median"),
               "audit_ok": all(audits.values()), "audited_nodes": ";".join(audits),
               "gov_tx": ";".join(f"{x['action']}:{x['ok']}:{x['reason']}" for x in gtx)}
        row.update({f"chk_{k}": v for k, v in scenario_checks(exp["family"], gtx, r["rep"],
                                                             chain).items()})
        rows.append(row)
        print(row["family"], row["rep"], "audit", row["audit_ok"],
              {k: v for k, v in row.items() if k.startswith("chk_")})
    keys = sorted({k for r in rows for k in r}, key=lambda k: (k.startswith("chk_"), k))
    os.makedirs(os.path.join(REPO, "analysis", "out"), exist_ok=True)
    with open(os.path.join(REPO, "analysis", "out", f"{a.out_prefix}_runs.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    report = {"runs": len(rows),
              "all_consistent": all(r["consistent"] and r["state_hashes"] == 1 for r in rows),
              "all_audits_ok": all(r["audit_ok"] for r in rows),
              "no_invalid_final": all(r["invalid_final"] == 0 for r in rows)}
    g6 = [r["final_latency_median_s"] for r in rows if r["family"] == "G6"]
    if os.path.exists(a.b3) and g6:
        # same per-run statistic as Batch 3 (median finality latency of the run)
        b3 = [float(x["final_latency_median_s"]) for x in csv.DictReader(open(a.b3))
              if x["family"] == "P1" and x["mechanism"] == "hybrid_c" and x["nodes"] == "10"]
        report["g6_vs_b3_p1"] = {"g6_mean": st.mean(g6), "g6_n": len(g6),
                                 "b3_mean": st.mean(b3) if b3 else None, "b3_n": len(b3)}
        report["g6_vs_b3_p1"]["g6_values"], report["g6_vs_b3_p1"]["b3_values"] = g6, b3
        if len(b3) >= 2 and len(g6) >= 2:
            try:
                from scipy import stats
                t = stats.ttest_ind(g6, b3, equal_var=False)
                report["g6_vs_b3_p1"]["welch_p"] = float(t.pvalue)
            except ImportError:
                report["g6_vs_b3_p1"]["welch_p"] = "not computed (scipy not installed here)"
    with open(os.path.join(REPO, "analysis", "out", f"{a.out_prefix}_report.json"), "w") as f:
        json.dump(report, f, indent=2)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
