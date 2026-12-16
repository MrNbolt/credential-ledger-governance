"""Generates the Batch G configs: RO3 governance transactions in Docker (Approach C, N = 10).

Every run stores full blocks (dump_chain) so the independent audit tool can replay
it (criterion EG1). The governance actions are submitted by the client container
(client/gov_script.py) while the normal P1 workload runs (500 submissions, 10 tx/s).
Rejections that are expected are part of each script: they test EG2 (no unilateral
power) on every honest node, not only on the node that received the transaction.

Scenarios (3 repetitions each):
  G1  accreditation: genesis accredits node-01..09; a student body tries to ACCREDIT
      node-10 (must fail), the regulator does (must pass), the bodies add it to their
      ballots; it should be elected at a later epoch.
  G2  de-accreditation of a sitting committee member: without approvals, with the
      regulator alone (both must fail), then with GQ (regulator + employers = 2/3).
      The member must serve out its epoch and not be re-elected.
  G3  withdrawal + successor: an outside institution WITHDRAWs; the regulator names
      INST-02 successor custodian of INST-01; INST-03 tries to revoke an INST-01
      credential (must fail), INST-02 revokes it with a reason code (must pass).
  G4  self-suspension + reinstatement: a committee member SUSPEND_SELFs; REINSTATE by
      the regulator alone (must fail), then with GQ.
  G5  double-sign + reinstatement: B1's double-signing node-05 (suspended by evidence)
      is reinstated with GQ; the protocol must suspend it again if it double-signs again.
  G6  control: the same N = 10 Approach C P1 run with dump_chain and no governance
      actions (overhead comparison with Batch 3 P1, and audit of a plain run).

Usage: python -m experiments.make_batchG
"""
import copy
import json
import os

from experiments.make_batch1 import config

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "experiments", "configs", "batchG")
B3 = os.path.join(REPO, "experiments", "configs", "batch3")
C_PARAMS = {"rotation_share": 1, "recovery": True, "t_stall": 60, "dump_chain": True}
REG = "voter-regulator-1"
GQ = [REG, "voter-employers-1", "voter-employers-2"]
BODIES = ["voter-students-1", "voter-students-2", "voter-students-3",
          "voter-employers-1", "voter-employers-2", REG]
ALL_NODES = [f"node-{i:02d}" for i in range(1, 11)]
# an INST-01 credential issued early in the n500 workload that is neither queried nor
# revoked by the workload (checked when this generator was written)
SUCCESSOR_CRED = "CRED-1-000003"


def base(name, family):
    c = config("hybrid", "P1", 10, "dataset/out/n500_seed1", 10)
    c["family"] = family
    c["variant"] = "C"
    c["params"].update(C_PARAMS)
    c["description"] = f"BatchG {name} hybrid C N=10"
    return c


def script(*actions, settle=30):
    return {"settle_s": settle, "actions": list(actions)}


def main():
    os.makedirs(OUT, exist_ok=True)
    cfgs = {}

    g1 = base("G1 accreditation", "G1")
    g1["params"].update(accredited_count=9, committee_size=7)
    g1["params"]["gov_script"] = script(
        {"at": 5, "action": "ACCREDIT", "target": "node-10", "signer": "voter-students-1"},
        {"at": 6, "action": "ACCREDIT", "target": "node-10", "signer": REG},
        {"at": 8, "action": "VOTE", "voters": BODIES, "candidates": ALL_NODES})
    cfgs["G1_accredit_hybridC_10n"] = g1

    g2 = base("G2 de-accreditation of a sitting member", "G2")
    g2["params"]["gov_script"] = script(
        {"at": 10, "action": "DEACCREDIT", "target": "$committee[0]", "signer": REG, "label": "m"},
        {"at": 12, "action": "DEACCREDIT", "target": "$label:m", "signer": REG, "approvers": [REG]},
        {"at": 14, "action": "DEACCREDIT", "target": "$label:m", "signer": REG, "approvers": GQ})
    cfgs["G2_deaccredit_hybridC_10n"] = g2

    g3 = base("G3 withdrawal and successor custodian", "G3")
    g3["params"]["gov_script"] = script(
        {"at": 10, "action": "WITHDRAW", "target": "$outsider[0]", "signer": "$target"},
        {"at": 14, "action": "REVOKE", "cred_id": SUCCESSOR_CRED, "issuer": "INST-02",
         "key_seed": "dataset-1", "reason": "other"},
        {"at": 18, "action": "SUCCESSOR", "target": "INST-01", "successor": "INST-02",
         "signer": REG},
        {"at": 22, "action": "REVOKE", "cred_id": SUCCESSOR_CRED, "issuer": "INST-03",
         "key_seed": "dataset-1", "reason": "other"},
        {"at": 26, "action": "REVOKE", "cred_id": SUCCESSOR_CRED, "issuer": "INST-02",
         "key_seed": "dataset-1", "reason": "error_corrected"})
    cfgs["G3_withdraw_successor_hybridC_10n"] = g3

    g4 = base("G4 self-suspension and reinstatement", "G4")
    g4["params"]["gov_script"] = script(
        {"at": 10, "action": "SUSPEND_SELF", "target": "$committee[1]", "signer": "$target",
         "label": "s"},
        {"at": 20, "action": "REINSTATE", "target": "$label:s", "signer": REG, "approvers": [REG]},
        {"at": 22, "action": "REINSTATE", "target": "$label:s", "signer": REG, "approvers": GQ})
    cfgs["G4_suspend_reinstate_hybridC_10n"] = g4

    with open(os.path.join(B3, "B1_doublesign_hybridC.json")) as f:
        g5 = json.load(f)
    g5 = copy.deepcopy(g5)
    g5["family"], g5["description"] = "G5", "BatchG G5 double-sign then reinstatement hybrid C N=10"
    g5["params"]["dump_chain"] = True
    g5["drain_timeout"] = 120
    g5["params"]["gov_script"] = script(
        {"at": 40, "action": "REINSTATE", "target": "node-05", "signer": REG, "approvers": GQ})
    cfgs["G5_doublesign_reinstate_hybridC_10n"] = g5

    cfgs["G6_control_hybridC_10n"] = base("G6 control, no governance actions", "G6")

    runs = []
    for name, c in cfgs.items():
        path = os.path.join(OUT, name + ".json")
        with open(path, "w") as f:
            json.dump(c, f, indent=2)
        runs.extend({"config": os.path.relpath(path, REPO).replace("\\", "/"), "rep": r}
                    for r in (1, 2, 3))
    plan = {"name": "batchG_governance", "order_seed": 20261126, "min_free_gb": 10, "runs": runs}
    with open(os.path.join(OUT, "plan.json"), "w") as f:
        json.dump(plan, f, indent=2)
    smoke = {"name": "batchG_smoke", "order_seed": 1, "min_free_gb": 10,
             "runs": [{"config": "experiments/configs/batchG/G2_deaccredit_hybridC_10n.json",
                       "rep": 1}]}
    with open(os.path.join(OUT, "plan_smoke.json"), "w") as f:
        json.dump(smoke, f, indent=2)
    print(f"{len(cfgs)} configs, {len(runs)} runs in batchG")


if __name__ == "__main__":
    main()
