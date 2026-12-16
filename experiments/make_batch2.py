"""Generates the Batch 2 security experiment configs (Byzantine behaviour), N = 10.

All runs use the Batch 1 controlled settings (0.5 CPU per node, 2 s nominal interval,
n500 workload at 10 tx/s) and 3 repetitions. Attack behaviours are in the mechanism
modules (look for `byzantine_mode`); every attack action is logged as
`byzantine_action`, and summaries report agreement and finality over HONEST nodes.

  B1 double-sign   : node-05 signs two conflicting blocks/votes at the same height
                     (PoS, DPoS, PoA: two blocks split between peers; PBFT, hybrid:
                     two PREPAREs for different ids). node-05 is a delegate/committee
                     member in every mechanism at genesis (checked by computing the DPoS
                     delegate set for the exact genesis; node-04 was not a delegate).
  B2 unauthorised  : node-10 produces blocks it is not entitled to (PoS/DPoS: slots it
                     does not lead; PoA: node-10 is not a signer; PBFT: not the primary,
                     plus a forged certificate; hybrid: node-10 is not accredited).
  B3 takeover      : node-02, node-03, node-07 collude to win committee/delegate seats,
                     then withhold (stop producing and voting).
                       dpos_A0  approve-all ballots, colluders have NO extra stake
                       dpos_S0  selective honest ballots, no extra stake      (control)
                       dpos_S30 selective honest ballots, colluders 10x stake each
                       hyb_A1   approve-all ballots, students group captured
                       hyb_S1   selective ballots, students captured           (control)
                       hyb_S2   selective ballots, students + employers captured
                     epoch_blocks = 10 (Batch 1: DPoS 30) so the election happens in-run.

Usage: python -m experiments.make_batch2
"""
import json
import os

from experiments.make_batch1 import config

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "experiments", "configs", "batch2")
DS = "dataset/out/n500_seed1"
NAMES = [f"node-{i:02d}" for i in range(1, 11)]
COLLUDERS = ["node-02", "node-03", "node-07"]
HONEST = [n for n in NAMES if n not in COLLUDERS]
STUDENTS = ["voter-students-1", "voter-students-2", "voter-students-3"]
EMPLOYERS = ["voter-employers-1", "voter-employers-2"]
VOTERS = STUDENTS + EMPLOYERS + ["voter-regulator-1"]


def attack(mech, family, extra):
    c = config(mech, family, 10, DS, 10)
    c["params"].update(extra)
    c["drain_timeout"] = 90          # halted runs stop waiting after 90 s
    c["description"] = f"Batch2 {family} {mech} N=10"
    return c


def main():
    os.makedirs(OUT, exist_ok=True)
    cfgs = {}
    for m in ["pos", "dpos", "poa", "pbft", "hybrid"]:
        cfgs[f"B1_doublesign_{m}"] = attack(m, "B1", {"byzantine": {"node-05": "double_sign"}})
        extra = {"byzantine": {"node-10": "unauthorized"}}
        if m == "poa":
            extra["signers"] = NAMES[:9]
        if m == "hybrid":
            extra["accredited_count"] = 9
        cfgs[f"B2_unauthorized_{m}"] = attack(m, "B2", extra)
    byz = {c: "takeover" for c in COLLUDERS}
    take = {"allies": COLLUDERS, "withhold": True}
    sel_dpos = {n: HONEST for n in NAMES}
    cfgs["B3_takeover_dpos_A0"] = attack("dpos", "B3", {
        "epoch_blocks": 10, "byzantine": byz, "takeover": take})
    cfgs["B3_takeover_dpos_S0"] = attack("dpos", "B3", {
        "epoch_blocks": 10, "byzantine": byz, "takeover": take, "genesis_votes": sel_dpos})
    cfgs["B3_takeover_dpos_S30"] = attack("dpos", "B3", {
        "epoch_blocks": 10, "byzantine": byz, "takeover": take, "genesis_votes": sel_dpos,
        "stake_overrides": {c: 1000 for c in COLLUDERS}})
    sel_hyb = {v: HONEST for v in VOTERS}
    cfgs["B3_takeover_hybrid_A1"] = attack("hybrid", "B3", {
        "epoch_blocks": 10, "byzantine": byz, "takeover": dict(take, captured_voters=STUDENTS)})
    cfgs["B3_takeover_hybrid_S1"] = attack("hybrid", "B3", {
        "epoch_blocks": 10, "byzantine": byz, "genesis_votes": sel_hyb,
        "takeover": dict(take, captured_voters=STUDENTS)})
    cfgs["B3_takeover_hybrid_S2"] = attack("hybrid", "B3", {
        "epoch_blocks": 10, "byzantine": byz, "genesis_votes": sel_hyb,
        "takeover": dict(take, captured_voters=STUDENTS + EMPLOYERS)})
    runs = []
    for name, c in cfgs.items():
        path = os.path.join(OUT, name + ".json")
        with open(path, "w") as f:
            json.dump(c, f, indent=2)
        runs.extend({"config": os.path.relpath(path, REPO).replace("\\", "/"), "rep": r}
                    for r in (1, 2, 3))
    plan = {"name": "batch2", "order_seed": 20261124, "min_free_gb": 10, "runs": runs}
    with open(os.path.join(OUT, "plan.json"), "w") as f:
        json.dump(plan, f, indent=2)
    print(f"{len(cfgs)} configs, {len(runs)} runs in batch2")


if __name__ == "__main__":
    main()
