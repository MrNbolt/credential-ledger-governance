"""Batch R (audit corrective action): same-code controls and replication.

Batch H changes one condition at a time but runs on a newer commit than its
baselines (Batches 1 and 3). Batch R runs the SAME base configurations as Batch H
without the change (0 ms added delay, 0.5 CPU), on the same commit, so that
  * HNET and HCPU can be compared with controls on identical code, and
  * the P1 (N = 10) and P2 (200 tx/s) results of Batches 1 and 3 are replicated
    on later code (a reproducibility check), adding 3 runs per mechanism to the
    hybrid_c vs PBFT comparison whose P1 N = 10 latency CI was widened by one
    outlier run (20261124-005832, all nodes about 2.6x normal CPU).
6 x 3 + 5 x 3 = 33 runs.
"""
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "experiments", "configs", "batchR")


def main():
    os.makedirs(OUT, exist_ok=True)
    runs = []
    for name in sorted(os.listdir(os.path.join(REPO, "experiments", "configs", "batchH"))):
        if not name.startswith(("HNET_", "HCPU_")):
            continue
        with open(os.path.join(REPO, "experiments", "configs", "batchH", name)) as f:
            c = json.load(f)
        c["params"].pop("net_delay_ms", None)
        c["node_cpus"] = 0.5
        fam = "RP1" if name.startswith("HNET_") else "RP2"
        c["family"] = fam
        c["description"] = c["description"].split(",", 1)[-1].strip() + " (Batch R control, same code as Batch H)"
        out = fam + "_" + name.split("_", 1)[1]
        with open(os.path.join(OUT, out), "w") as f:
            json.dump(c, f, indent=2)
        runs += [{"config": f"experiments/configs/batchR/{out}", "rep": r} for r in (1, 2, 3)]
    with open(os.path.join(OUT, "plan.json"), "w") as f:
        json.dump({"name": "batchR_controls", "order_seed": 20261128, "min_free_gb": 10,
                   "runs": runs}, f, indent=2)
    print(len(runs), "runs")


if __name__ == "__main__":
    main()
