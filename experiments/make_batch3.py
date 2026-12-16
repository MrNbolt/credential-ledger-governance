"""Generates the Batch 3 configs: evaluation of Approach C (D16) in Docker, N = 10 unless noted.

Approach C = the Approach A hybrid plus
  R1 rotation share  (rotation_share = 1: one committee seat per epoch goes to the
                      best-ranked eligible non-incumbent)
  R2 certified recovery (recovery = true, t_stall = 60 s: the representative bodies'
                      monitor issues a signed certificate that replaces committee
                      members who did not take part at a stalled height)
Configs carry "variant": "C"; analysis labels them hybrid_c. Everything else is the
Batch 1 / Batch 2 setting (0.5 CPU per node, 2 s interval, same datasets and seeds),
so hybrid_c is compared with the existing hybrid (A) and baseline runs.

Families (3 repetitions each):
  P1, P2, FC, FP  same as Batch 1, hybrid_c only       (cost of C in normal operation)
  B1, B2          same as Batch 2, hybrid_c only       (C keeps the A defences)
  B3 A1/S1/S2     same as Batch 2, hybrid_c only; the bodies' monitor holds only the
                  keys of the NOT captured bodies (A1/S1: employers + regulator = 2/3;
                  S2: regulator only = 1/3, so no certificate is possible)
  FX              NEW: committee members node-08, -09, -10 crash at 15 s and never
                  return; hybrid (A) and hybrid_c                (permanent loss)
  FPL             NEW: the same three partitioned for 120 s; hybrid (A) and hybrid_c
                  (long partition, longer than t_stall)

Usage: python -m experiments.make_batch3
"""
import copy
import json
import os

from experiments.make_batch1 import config
from experiments.make_batch2 import STUDENTS, EMPLOYERS, attack

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "experiments", "configs", "batch3")
B2 = os.path.join(REPO, "experiments", "configs", "batch2")
C_PARAMS = {"rotation_share": 1, "recovery": True, "t_stall": 60}
TARGETS = ["node-08", "node-09", "node-10"]     # committee members at genesis (seed 1)


def as_c(cfg, signers=None):
    c = copy.deepcopy(cfg)
    c["variant"] = "C"
    c["params"].update(C_PARAMS)
    if signers is not None:
        c["params"]["governance_signers"] = signers
    c["description"] = c["description"].replace("hybrid", "hybrid C", 1)
    return c


def main():
    os.makedirs(OUT, exist_ok=True)
    cfgs = {}
    for n in [4, 10, 20]:
        cfgs[f"P1_hybridC_{n}n"] = as_c(config("hybrid", "P1", n, "dataset/out/n500_seed1", 10))
    for rate in [20, 80, 200]:
        cfgs[f"P2_hybridC_10n_r{rate}"] = as_c(config("hybrid", "P2", 10, "dataset/out/n1000_seed1", rate))
    cfgs["FC_hybridC_4n"] = as_c(config("hybrid", "FC", 4, "dataset/out/n500_seed1", 10,
                                        {"type": "crash", "targets": ["node-01"], "at": 15,
                                         "duration": 20}))
    cfgs["FP_hybridC_10n"] = as_c(config("hybrid", "FP", 10, "dataset/out/n500_seed1", 10,
                                         {"type": "partition", "targets": TARGETS, "at": 15,
                                          "duration": 30}))
    for name in ["B1_doublesign_hybrid", "B2_unauthorized_hybrid"]:
        with open(os.path.join(B2, name + ".json")) as f:
            cfgs[name.replace("hybrid", "hybridC")] = as_c(json.load(f))
    honest_bodies = {"A1": EMPLOYERS + ["voter-regulator-1"],
                     "S1": EMPLOYERS + ["voter-regulator-1"],
                     "S2": ["voter-regulator-1"]}
    for sc, signers in honest_bodies.items():
        with open(os.path.join(B2, f"B3_takeover_hybrid_{sc}.json")) as f:
            c = as_c(json.load(f), signers)
        c["drain_timeout"] = 240      # room for stall (60 s) + recovery + a repeat takeover
        cfgs[f"B3_takeover_hybridC_{sc}"] = c
    for label, mk in [("hybrid", lambda c: c), ("hybridC", as_c)]:
        fx = mk(config("hybrid", "FX", 10, "dataset/out/n500_seed1", 10,
                       {"type": "crash", "targets": TARGETS, "at": 15, "duration": None,
                        "permanent": True}))
        fx["drain_live_only"] = True
        fx["drain_timeout"] = 240 if label == "hybridC" else 150   # A never finishes
        cfgs[f"FX_{label}_10n"] = fx
        cfgs[f"FPL_{label}_10n"] = mk(config("hybrid", "FPL", 10, "dataset/out/n500_seed1", 10,
                                             {"type": "partition", "targets": TARGETS,
                                              "at": 15, "duration": 120}))
    runs = []
    for name, c in cfgs.items():
        path = os.path.join(OUT, name + ".json")
        with open(path, "w") as f:
            json.dump(c, f, indent=2)
        runs.extend({"config": os.path.relpath(path, REPO).replace("\\", "/"), "rep": r}
                    for r in (1, 2, 3))
    plan = {"name": "batch3_approachC", "order_seed": 20261125, "min_free_gb": 10, "runs": runs}
    with open(os.path.join(OUT, "plan.json"), "w") as f:
        json.dump(plan, f, indent=2)
    smoke = {"name": "batch3_smoke", "order_seed": 1, "min_free_gb": 10,
             "runs": [{"config": "experiments/configs/batch3/FX_hybridC_10n.json", "rep": 1}]}
    with open(os.path.join(OUT, "plan_smoke.json"), "w") as f:
        json.dump(smoke, f, indent=2)
    print(f"{len(cfgs)} configs, {len(runs)} runs in batch3")


if __name__ == "__main__":
    main()
