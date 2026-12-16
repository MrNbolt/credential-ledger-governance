"""Batch J2: the runs for Journal paper 2 (CSI revision, items 20, 21, 22, 25). RO3, RO4.

All runs use ONE committed code version (recorded per run in experiment.json as
git_commit / git_uncommitted_changes; the analysis refuses mixed or dirty runs).
Hybrid = Approach C (D16), N = 10 unless stated, P1 workload (n500_seed1, 10 tx/s),
0.5 CPU per node, full blocks dumped for the audit replay.

Scenarios
  G1..G6  the Batch G scenarios, unchanged (copied from configs/batchG).
  GH      governance-heavy: 18 governance transactions (3 built to be rejected: regulator
          alone, a student body accrediting, removal of a committee member without GQ) and
          one successor revocation, plus 3 ballot rounds by every body, spread over the 50 s
          workload. Approvals use the governance quorum for the run's bodies. Local check
          2026-12-15 (not a measurement): 15 + 1 accepted, the 3 rejected as designed.

Plans (each a separate batch, resumable):
  plan_core.json   items 20 + 21: G1..G5 x 10, G6 x 20, GH x 20 (90 runs), shuffled.
                   G6 reps 1..10 also count as "G6 x 10" for item 21.
  plan_net.json    item 25: GH and G6 under one-way node-to-node delay 50/100/200 ms,
                   each without and with 1% message loss (6 conditions x 2 x 5 = 60 runs).
                   The 0 ms / 0% baseline is plan_core (same code version).
  plan_scale.json  item 22: N = 10/20/40 institution nodes x 6/12 bodies for GH, and
                   G6 with 6 bodies (3 x 3 x 5 = 45 runs). The workload (20 issuing
                   institutions) is the same at every N; submissions go round-robin to nodes.
  plan_smoke.json  one GH N=10, one GH N=40 / 12 bodies, one G6 200 ms + 1% loss.

Pre-registered analysis (stated before any J2 run): see documentation/EXPERIMENT_LOG.md
entry D-018 and analysis/j2_analysis.py.

Usage: python -m experiments.make_batchJ2
"""
import copy
import json
import os

from experiments.make_batchG import ALL_NODES, BODIES, REG, base, script

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(REPO, "experiments", "configs", "batchG")
OUT = os.path.join(REPO, "experiments", "configs", "batchJ2")
CRED = "CRED-1-000003"

BODY_SETS = {
    6: {"groups": {"students": 3, "employers": 2, "regulator": 1},
        # regulator 1/3 + two employers 1/6 + 1/6 = 2/3 > 1/2
        "gq": [REG, "voter-employers-1", "voter-employers-2"]},
    12: {"groups": {"students": 6, "employers": 4, "regulator": 2},
         # two regulators 1/3 + three employers 3 x 1/12 = 7/12 > 1/2
         "gq": ["voter-regulator-1", "voter-regulator-2", "voter-employers-1",
                "voter-employers-2", "voter-employers-3"]},
}


def bodies(groups):
    return [f"voter-{g}-{i}" for g, k in sorted(groups.items()) for i in range(1, k + 1)]


def gh(n=10, nb=6):
    """Governance-heavy scenario for n nodes and nb representative bodies."""
    bs = BODY_SETS[nb]
    gq, voters = bs["gq"], bodies(bs["groups"])
    nodes = [f"node-{i:02d}" for i in range(1, n + 1)]
    c = base(f"GH governance-heavy N={n} bodies={nb}", "GH")
    c["nodes"] = n
    if nb != 6:
        c["params"]["voter_groups"] = bs["groups"]
    c["params"]["gov_script"] = script(
        {"at": 4, "action": "SUSPEND_SELF", "target": "$outsider[0]", "signer": "$target", "label": "a"},
        {"at": 6, "action": "REINSTATE", "target": "$label:a", "signer": REG, "approvers": [REG]},
        {"at": 8, "action": "REINSTATE", "target": "$label:a", "signer": REG, "approvers": gq},
        {"at": 10, "action": "DEACCREDIT", "target": "$outsider[1]", "signer": REG, "label": "b"},
        {"at": 12, "action": "ACCREDIT", "target": "$label:b", "signer": "voter-students-1"},
        {"at": 14, "action": "ACCREDIT", "target": "$label:b", "signer": REG},
        {"at": 16, "action": "DEACCREDIT", "target": "$committee[0]", "signer": REG,
         "approvers": [REG], "label": "c"},
        {"at": 18, "action": "DEACCREDIT", "target": "$label:c", "signer": REG, "approvers": gq},
        {"at": 20, "action": "VOTE", "voters": voters, "candidates": nodes},
        {"at": 22, "action": "SUCCESSOR", "target": "INST-01", "successor": "INST-02", "signer": REG},
        {"at": 24, "action": "REVOKE", "cred_id": CRED, "issuer": "INST-02",
         "key_seed": "dataset-1", "reason": "error_corrected"},
        {"at": 26, "action": "SUSPEND_SELF", "target": "$outsider[0]", "signer": "$target", "label": "d"},
        {"at": 28, "action": "REINSTATE", "target": "$label:d", "signer": REG, "approvers": gq},
        {"at": 30, "action": "ACCREDIT", "target": "$label:c", "signer": REG},
        {"at": 32, "action": "VOTE", "voters": voters, "candidates": nodes},
        {"at": 34, "action": "WITHDRAW", "target": "$outsider[1]", "signer": "$target", "label": "e"},
        {"at": 36, "action": "ACCREDIT", "target": "$label:e", "signer": REG},
        {"at": 38, "action": "SUSPEND_SELF", "target": "$outsider[0]", "signer": "$target", "label": "f"},
        {"at": 40, "action": "REINSTATE", "target": "$label:f", "signer": REG, "approvers": gq},
        {"at": 42, "action": "DEACCREDIT", "target": "$outsider[2]", "signer": REG, "label": "g"},
        {"at": 44, "action": "ACCREDIT", "target": "$label:g", "signer": REG},
        {"at": 46, "action": "VOTE", "voters": voters, "candidates": nodes})
    return c


def g6(n=10):
    c = base(f"G6 control N={n}", "G6")
    c["nodes"] = n
    return c


def net(c, delay_ms, loss):
    c = copy.deepcopy(c)
    if delay_ms:
        c["params"]["net_delay_ms"] = delay_ms
    if loss:
        c["params"]["net_loss"] = loss
    c["description"] += f", delay {delay_ms} ms one-way, loss {loss:.0%}"
    return c


def write(name, cfg):
    path = os.path.join(OUT, name + ".json")
    with open(path, "w") as f:
        json.dump(cfg, f, indent=2)
    return os.path.relpath(path, REPO).replace("\\", "/")


def plan(name, seed, runs):
    with open(os.path.join(OUT, name + ".json"), "w") as f:
        json.dump({"name": f"batchJ2_{name.replace('plan_', '')}", "order_seed": seed,
                   "min_free_gb": 10, "runs": runs}, f, indent=2)
    print(f"{name}: {len(runs)} runs")


def main():
    os.makedirs(OUT, exist_ok=True)
    assert ALL_NODES and BODIES          # imported only to keep the Batch G names in one place
    core = []
    for fam in ("G1_accredit", "G2_deaccredit", "G3_withdraw_successor", "G4_suspend_reinstate",
                "G5_doublesign_reinstate", "G6_control"):
        with open(os.path.join(SRC, f"{fam}_hybridC_10n.json")) as f:
            c = json.load(f)
        c["description"] = c["description"].replace("BatchG", "BatchJ2")
        rel = write(f"{fam}_hybridC_10n", c)
        core += [{"config": rel, "rep": r} for r in range(1, (20 if fam == "G6_control" else 10) + 1)]
    rel = write("GH_heavy_hybridC_10n_6b", gh())
    core += [{"config": rel, "rep": r} for r in range(1, 21)]
    plan("plan_core", 20261216, core)

    net_runs = []
    for d in (50, 100, 200):
        for loss in (0.0, 0.01):
            tag = f"d{d}_l{int(loss * 100)}"
            for nm, c in (("GH_heavy", gh()), ("G6_control", g6())):
                rel = write(f"NET_{nm}_{tag}_10n", net(c, d, loss))
                net_runs += [{"config": rel, "rep": r} for r in range(1, 6)]
    plan("plan_net", 20261217, net_runs)

    scale = []
    for n in (10, 20, 40):
        for nb in (6, 12):
            rel = write(f"SCALE_GH_{n}n_{nb}b", gh(n, nb))
            scale += [{"config": rel, "rep": r} for r in range(1, 6)]
        rel = write(f"SCALE_G6_{n}n_6b", g6(n))
        scale += [{"config": rel, "rep": r} for r in range(1, 6)]
    plan("plan_scale", 20261218, scale)

    plan("plan_smoke", 1, [
        {"config": "experiments/configs/batchJ2/GH_heavy_hybridC_10n_6b.json", "rep": 1},
        {"config": "experiments/configs/batchJ2/SCALE_GH_40n_12b.json", "rep": 1},
        {"config": "experiments/configs/batchJ2/NET_G6_control_d200_l1_10n.json", "rep": 1}])


if __name__ == "__main__":
    main()
