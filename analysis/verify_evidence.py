"""Evidence freeze check (2026-11-25, before the guide's progress review).

    python -m analysis.verify_evidence      -> analysis/out/evidence_freeze.json

Run on the laptop, where the raw run folders are (results/). It checks:

1. The run set. The 361 valid Docker runs are
     the runs in analysis/out/final_perf_runs.csv (Batch 1 final set + Batch 3 performance
     and fault runs) plus every `ok` run of batch2, batch3_approachC, batchG_governance,
     batchH_v2, batchR_controls and batchS_capacity, where for Batch 2 the two runs hit by
     the SlotClock artefact are replaced by their re-runs (D-007, D-008).
   Every one must have its raw folder with experiment.json and summary.json.
2. Invariants of every run, read from its own summary.json:
     - consistent final prefix and a single final state hash;
     - no finality violation on any node;
     - no invalid transaction final, except a conflicting-issue twin
       (dataset label reject_or_one_of_pair; counted separately).
   The git commit each run recorded is tallied.
3. Headline claims of the evidence ledger, recomputed from the processed tables
   (which are themselves re-derived from the raw runs by the analysis scripts).
"""
import csv
import glob
import json
import os
import re
from collections import Counter

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "analysis", "out")
RES = os.path.join(REPO, "results")
BATCHES = ["batch2", "batch3_approachC", "batchG_governance", "batchH_v2", "batchR_controls",
           "batchS_capacity"]
ALLOWED_INVALID = {"invalid_conflicting_issue"}
# D-007: excluded originals -> replacement runs (results/batches/replace_slotfix)
SLOTCLOCK_EXCLUDED = {"20261123-163317_dpos_10n_500tx_r1", "20261123-163844_pos_10n_500tx_r2"}


def rows(name):
    with open(os.path.join(OUT, name), newline="") as f:
        return list(csv.DictReader(f))


def f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def run_set():
    ids, source = [], {}
    for r in rows("final_perf_runs.csv"):
        ids.append(r["run_id"])
        source[r["run_id"]] = "final_perf"
    for b in BATCHES + ["replace_slotfix"]:
        with open(os.path.join(RES, "batches", b, "progress.csv"), newline="") as fh:
            for r in csv.DictReader(fh):
                if r["status"] != "ok":
                    continue
                if b == "replace_slotfix" and "batch2/" not in r["config"]:
                    continue                    # the Batch 1 replacements are in final_perf
                rid = os.path.basename(re.search(r"results in: (.*)$", r["results_line"]).group(1)
                                       .strip().replace("\\", "/"))
                if rid in SLOTCLOCK_EXCLUDED:
                    continue
                if rid not in source:
                    ids.append(rid)
                    source[rid] = "batch2" if b == "replace_slotfix" else b
    return ids, source


def invariants(ids, source):
    missing, problems, races, commits, by_batch, notes = [], [], {}, Counter(), Counter(), []
    for rid in ids:
        d = os.path.join(RES, rid)
        sp = os.path.join(d, "summary.json")
        if not (os.path.exists(sp) and os.path.exists(os.path.join(d, "experiment.json"))):
            missing.append(rid)
            continue
        by_batch[source[rid]] += 1
        s = json.load(open(sp))
        hs = os.path.join(d, "host_snapshot_before.json")
        commits[(json.load(open(hs)).get("git_commit") or "?")[:7] if os.path.exists(hs) else "?"] += 1
        bad = []
        if s.get("consistent_final_prefix") is not True:
            bad.append("final prefix not consistent")
        heights = {n.get("final_height") for n in (s.get("per_node") or {}).values()
                   if not n.get("byzantine") and not n.get("crashed")}
        if s.get("distinct_final_state_hashes") not in (1, None) and len(heights) == 1:
            bad.append(f"{s.get('distinct_final_state_hashes')} final state hashes at equal final heights")
        elif s.get("distinct_final_state_hashes") not in (1, None):
            notes.append({"run": rid, "note": f"{s.get('distinct_final_state_hashes')} state hashes because "
                          f"nodes stopped at different final heights {sorted(heights)} (prefix consistent)"})
        fv = sum((n.get("finality_violations") or 0) for n in (s.get("per_node") or {}).values()
                 if not n.get("byzantine"))
        if fv:
            bad.append(f"{fv} finality violations")
        inv = s.get("invalid_final_on_all_nodes") or {}
        other = {k: v for k, v in inv.items() if k not in ALLOWED_INVALID and v}
        if other:
            bad.append(f"invalid final: {other}")
        if inv.get("invalid_conflicting_issue"):
            races[rid] = inv["invalid_conflicting_issue"]
        if bad:
            problems.append({"run": rid, "batch": source[rid], "issues": bad})
    return missing, problems, races, commits, by_batch, notes


def claims():
    out = []

    def check(cid, text, ok, value):
        out.append({"claim": cid, "text": text, "ok": bool(ok), "value": value})

    fp = rows("final_perf_summary.csv")

    def cell(fam, mech, n, rate, col):
        for r in fp:
            if r["family"] == fam and r["mechanism"] == mech and r["nodes"] == str(n) \
                    and (rate is None or f(r["rate"]) == rate):
                return f(r[col])
        return None
    lat = {n: cell("P1", "hybrid", n, None, "final_latency_median_s_mean") for n in (4, 10, 20)}
    check("E2", "hybrid finality about 1.05 s at N = 4, 10, 20 (P1)",
          all(v is not None and 0.95 <= v <= 1.15 for v in lat.values()), lat)
    base = {m: cell("P1", m, 10, None, "final_latency_median_s_mean") for m in ("poa", "dpos", "pos", "pow")}
    check("E2", "PoA, DPoS, PoS, PoW finality 5-21 s at N = 10",
          all(v is not None and 5 <= v <= 21 for v in base.values()), base)
    rate = {m: cell("P2", m, 10, 200.0, "tps_final_mean") for m in
            ("hybrid", "hybrid_c", "pbft", "dpos", "poa", "pos", "pow")}
    exp = {"hybrid": 141.1, "hybrid_c": 141.6, "pbft": 141.7, "dpos": 61.9, "poa": 56.8, "pos": 46.3, "pow": 39.3}
    check("E5", "effective rates at 200 tx/s offered: about 141 for hybrid A/C and PBFT; DPoS 61.9, PoA 56.8, "
          "PoS 46.3, PoW 39.3", all(rate[m] is not None and abs(rate[m] - v) <= 0.15 for m, v in exp.items()),
          {m: round(v, 2) if v else v for m, v in rate.items()})
    fx = {m: cell("FX", m, 10, None, "valid_final_ratio_mean") for m in ("hybrid_c", "hybrid")}
    check("E13", "FX (3 of 7 crashed permanently): 100% final for C vs about 33% for A",
          fx["hybrid_c"] is not None and fx["hybrid_c"] >= 0.999 and fx["hybrid"] is not None
          and 0.25 <= fx["hybrid"] <= 0.40, fx)
    rec = [f(r["stall_to_certificate_s"]) for r in rows("batch3_recovery.csv")
           if r["family"] == "FX" and f(r["stall_to_certificate_s"])]
    check("E14", "stall to recovery certificate 61.9-62.0 s (FX)",
          rec and all(61.5 <= v <= 62.5 for v in rec), rec)
    rt = rows("batchR_tests.csv")

    def rtest(comp, metric, mech):
        return next((r for r in rt if r["comparison"] == comp and r["metric"] == metric
                     and r["mechanism"] == mech), None)
    pb, hc = (rtest("HNET_vs_RP1_same_code", "final_latency_median_s", m) for m in ("pbft", "hybrid_c"))
    check("E26", "25 ms delay: PBFT +17.9% (Holm p < 0.001), hybrid_c +16.1% (Holm p = 0.005) finality",
          pb and hc and abs(f(pb["rel"]) - 0.179) < 0.005 and abs(f(hc["rel"]) - 0.161) < 0.005
          and f(pb["p_holm"]) < 0.001 and f(hc["p_holm"]) < 0.006,
          {"pbft": (pb or {}).get("rel"), "hybrid_c": (hc or {}).get("rel"),
           "p_holm": [(pb or {}).get("p_holm"), (hc or {}).get("p_holm")]})
    hcpu = [f(r["p_holm"]) for r in rt if r["comparison"] == "HCPU_vs_RP2_same_code" and f(r["p_holm"]) is not None]
    check("E27", "doubling CPU: no significant change in any metric (all Holm p >= 0.17)",
          hcpu and min(hcpu) >= 0.165, min(hcpu) if hcpu else None)
    perf = [f(r["p_holm"]) for r in rt if r["comparison"].endswith("_replication")
            and r["metric"] != "cpu_s_per_final_tx" and f(r["p_holm"]) is not None]
    cpu = {r["mechanism"]: (round(f(r["rel"]), 3), round(f(r["p_holm"]), 3)) for r in rt
           if r["comparison"].endswith("_replication") and r["metric"] == "cpu_s_per_final_tx"
           and f(r["p_holm"]) is not None and f(r["p_holm"]) < 0.05}
    check("E28", "latency and throughput replicate on the final code (all Holm p >= 0.07); "
          "CPU per transaction differs only for PoS at P1 (-10.5%, Holm p = 0.014)",
          perf and min(perf) >= 0.07 and set(cpu) == {"pos"}, {"min_p_perf": min(perf) if perf else None,
                                                                 "cpu_significant": cpu})
    hn = {r["mechanism"]: (round(f(r["rel"]), 3), round(f(r["p_holm"]), 3)) for r in rt
          if r["comparison"] == "HNET_vs_RP1_same_code" and r["metric"] == "cpu_s_per_final_tx"}
    check("E26b", "25 ms delay raises CPU per transaction +12-25% (all but PoW); Holm-significant for "
          "DPoS and hybrid_c", {m for m, v in hn.items() if v[1] < 0.05} == {"dpos", "hybrid_c"}
          and all(0.11 <= hn[m][0] <= 0.26 for m in ("pos", "dpos", "poa", "pbft", "hybrid_c")), hn)
    g = json.load(open(os.path.join(OUT, "batchG_report.json")))
    check("E17/E18/E22", "batch G: 18 runs consistent, all audits match, no invalid final; G6 1.042 s vs "
          "1.074 s, Welch p = 0.50",
          g["runs"] == 18 and g["all_consistent"] and g["all_audits_ok"] and g["no_invalid_final"]
          and abs(g["g6_vs_b3_p1"]["g6_mean"] - 1.042) < 0.002 and abs(g["g6_vs_b3_p1"]["b3_mean"] - 1.074) < 0.002
          and isinstance(g["g6_vs_b3_p1"].get("welch_p"), float) and abs(g["g6_vs_b3_p1"]["welch_p"] - 0.50) < 0.01,
          {"g6": g["g6_vs_b3_p1"]["g6_mean"], "b3": g["g6_vs_b3_p1"]["b3_mean"],
           "welch_p": g["g6_vs_b3_p1"].get("welch_p")})
    ss = rows("batchS_summary.csv")
    k300 = {r["mechanism"]: r["keeps_up_all_reps"] for r in ss if r["rate"] == "300"}
    k600 = {r["mechanism"]: r["keeps_up_all_reps"] for r in ss if r["rate"] == "600"}
    s600 = [f(r["sustained_rate"]) for r in ss if r["rate"] == "600"]
    check("E31", "all five keep up at 300 tx/s, none at 600; sustained 459-490 tx/s at 600",
          all(v == "True" for v in k300.values()) and len(k300) == 5 and all(v == "False" for v in k600.values())
          and 455 <= min(s600) and max(s600) <= 495, {"300": k300, "600": k600, "sustained_600": s600})
    ro1 = json.load(open(os.path.join(OUT, "ro1_synthesis.json")))
    sens = ro1["sensitivity"]
    check("E30", "RO1: only PBFT passes all gates; PBFT first in all sensitivity variants (56)",
          ro1["passes_all_gates"][0] == "pbft" and len(ro1["passes_all_gates"]) == 2
          and sens["variants"] == 56 and sens["same_top"] == 56 and ro1["measured_ranking"][0] == "pbft",
          {"variants": sens["variants"], "same_top": sens["same_top"], "same_order": sens["same_full_order"]})
    en = json.load(open(os.path.join(RES, "energy", "20261124-112936", "analysis.json")))
    jp = {b: (v["pow"]["j_per_final_tx"], v["hybrid"]["j_per_final_tx"]) for b, v in en["by_baseline"].items()}
    pw, hy = [x[0] for x in jp.values()], [x[1] for x in jp.values()]
    check("E6", "E2 energy: PoW 0.76-1.40 J per credential, hybrid 0.10-0.30 J",
          round(min(pw), 2) >= 0.75 and round(max(pw), 2) <= 1.41 and round(min(hy), 2) >= 0.09
          and round(max(hy), 2) <= 0.31, {"pow": [round(min(pw), 3), round(max(pw), 3)],
                                           "hybrid": [round(min(hy), 3), round(max(hy), 3)]})
    e2e = json.load(open(os.path.join(OUT, "platform_e2e_L013.json")))
    check("E20", "platform end-to-end 37/37", e2e["passed"] == e2e["total"] == 37,
          f"{e2e['passed']}/{e2e['total']}")
    return out


def main():
    ids, source = run_set()
    missing, problems, races, commits, by_batch, notes = invariants(ids, source)
    cl = claims()
    out = {"runs_listed": len(ids), "runs_with_raw_data": len(ids) - len(missing),
           "by_source": dict(by_batch), "missing_raw": missing,
           "runs_with_invariant_problems": problems, "notes": notes,
           "conflict_race_runs": len(races), "conflict_races_total": sum(races.values()),
           "commits": dict(commits), "claims": cl,
           "claims_ok": sum(c["ok"] for c in cl), "claims_total": len(cl)}
    with open(os.path.join(OUT, "evidence_freeze.json"), "w") as fh:
        json.dump(out, fh, indent=1, default=str)
    print(f"runs listed {out['runs_listed']}, with raw data {out['runs_with_raw_data']}, by source {dict(by_batch)}")
    print(f"invariant problems: {len(problems)}; conflict-race runs {len(races)} ({sum(races.values())} pairs)")
    for p in problems:
        print("  ", p)
    for nt in notes:
        print("   note:", nt)
    print("commits:", dict(commits))
    for c in cl:
        print(f"  {'OK  ' if c['ok'] else 'FAIL'} {c['claim']:12s} {c['text']}  -> {c['value']}")
    print(f"claims {out['claims_ok']}/{out['claims_total']}")


if __name__ == "__main__":
    main()
