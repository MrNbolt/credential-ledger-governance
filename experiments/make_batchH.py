"""Batch H: the two experimental variables not varied in Batches 1–3.

H-NET  network condition: every node-to-node message delayed by 25 ms one way (about
       50 ms round trip, a regional WAN). Added in the node's network layer
       (framework/network.py, `net_delay_ms`), because Docker Desktop's WSL 2 kernel has
       no tc netem (smoke run 2026-11-24 09:50: "qdisc kind is unknown"). Client <-> node
       traffic is not delayed (each institution's client is local to its node). P1 workload (500 submissions at
       10 tx/s), N = 10, all six mechanisms. Compare with the same P1 runs of
       Batches 1 and 3 (0 ms added delay).
H-CPU  node resource allocation: 1.0 CPU per node instead of 0.5, at the capacity
       point P2 (1,000 submissions at 200 tx/s offered), N = 10. Compare with P2 at
       0.5 CPU. PoW is left out of H-CPU: its block interval is retargeted to the
       hash rate, so a CPU change measures the retarget, not the consensus.

3 repetitions each: 6 × 3 + 5 × 3 = 33 runs (about 70–90 minutes).
Hybrid = Approach C (D16). Hypotheses (stated before running):
  H1: with 50 ms RTT, the BFT-voting mechanisms (PBFT, hybrid) lose more finality
      time than the single-proposer ones (PoA, DPoS, PoS), because each block needs
      two all-to-all voting rounds; the hybrid and PBFT stay within ±5% of each other.
  H2: doubling CPU raises achieved throughput at 200 tx/s offered for the CPU-bound
      mechanisms; the ordering of mechanisms does not change.
"""
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "experiments", "configs", "batchH")


def load(path):
    with open(os.path.join(REPO, path)) as f:
        return json.load(f)


def main():
    os.makedirs(OUT, exist_ok=True)
    cfgs = {}
    p1 = {m: f"experiments/configs/batch1/P1_{m}_10n.json" for m in ("pow", "pos", "dpos", "poa", "pbft")}
    p1["hybridC"] = "experiments/configs/batch3/P1_hybridC_10n.json"
    for m, src in p1.items():
        c = load(src)
        c["family"] = "HNET"
        c["params"]["net_delay_ms"] = 25
        c["description"] = f"BatchH network delay 25 ms one-way, {m}, P1 N=10"
        cfgs[f"HNET_{m}_10n"] = c
    p2 = {m: f"experiments/configs/batch1/P2_{m}_10n_r200.json" for m in ("pos", "dpos", "poa", "pbft")}
    p2["hybridC"] = "experiments/configs/batch3/P2_hybridC_10n_r200.json"
    for m, src in p2.items():
        c = load(src)
        c["family"] = "HCPU"
        c["node_cpus"] = 1.0
        c["description"] = f"BatchH 1.0 CPU per node, {m}, P2 200 tx/s N=10"
        cfgs[f"HCPU_{m}_10n_r200"] = c
    runs = []
    for name, c in cfgs.items():
        path = os.path.join(OUT, name + ".json")
        with open(path, "w") as f:
            json.dump(c, f, indent=2)
        runs += [{"config": os.path.relpath(path, REPO).replace("\\", "/"), "rep": r} for r in (1, 2, 3)]
    with open(os.path.join(OUT, "plan.json"), "w") as f:
        json.dump({"name": "batchH_v2", "order_seed": 20261127, "min_free_gb": 10,
                   "runs": runs}, f, indent=2)
    with open(os.path.join(OUT, "plan_smoke.json"), "w") as f:
        json.dump({"name": "batchH_smoke_v2", "order_seed": 1, "min_free_gb": 10,
                   "runs": [{"config": "experiments/configs/batchH/HNET_hybridC_10n.json", "rep": 1}]},
                  f, indent=2)
    print(f"{len(cfgs)} configs, {len(runs)} runs")


if __name__ == "__main__":
    main()
