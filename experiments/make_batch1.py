"""Generates the Batch 1 experiment configs and plan (lean protocol, approved 2026-11-23).

Families per mechanism (PoW, PoS, DPoS, PoA, PBFT, hybrid):
  P1  light-load latency : N = 4, 10, 20; 500 submissions at 10/s; 3 reps
  P2  capacity           : N = 10; 1,000 submissions at 20, 80, 200/s; 3 reps
  FC  crash fault        : N = 4; node-01 killed 15 s after client start, restarted 20 s later; 2 reps
  FP  partition fault    : N = 10; node-08..10 disconnected 15 s after start for 30 s; 2 reps
Controlled: 0.5 CPU per node, 2 s nominal block interval, 500 tx/block, mempool TTL 120 s.

PoW initial difficulty: expected hashes per block = 2 s x N x 365,000 H/s. The rate
is D-001's measured ~0.73 MH/s per full core (67.1 M hashes / ~92 CPU-s) scaled
by the 0.5-CPU cap. It is an estimate; retargeting and the 60 s warm-up correct it.

Usage: python -m experiments.make_batch1
"""
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "experiments", "configs", "batch1")
POW_HASHRATE_PER_NODE = 365_000


def mech_params(mech, n):
    if mech == "pow":
        return {"target_block_time": 2.0, "retarget_interval": 10, "max_adjust": 4.0,
                "finality_k": 6, "block_reward": 50, "nonce_batch": 2000,
                "initial_expected_hashes": int(2.0 * n * POW_HASHRATE_PER_NODE)}
    if mech == "pos":
        return {"slot_time": 2.0, "finality_k": 6, "stake_per_node": 100}
    if mech == "dpos":
        return {"slot_time": 2.0, "stake_per_node": 100, "epoch_blocks": 30}
    if mech == "poa":
        return {"period": 2.0}
    if mech == "pbft":
        return {"batch_timeout": 2.0, "view_timeout": 8.0}
    if mech == "hybrid":   # documentation/HYBRID_SPEC.md suggested values (awaiting approval)
        return {"batch_timeout": 2.0, "view_timeout": 8.0, "epoch_blocks": 10,
                "min_standing": 20, "initial_standing": 50}
    raise ValueError(mech)


def config(mech, family, n, dataset, rate, fault=None):
    c = {"description": f"Batch1 {family} {mech} N={n} rate={rate}",
         "family": family, "mechanism": mech, "nodes": n, "dataset": dataset,
         "rate": rate, "seed": 1, "max_block_txs": 500, "mempool_ttl": 120,
         "node_cpus": 0.5, "warmup": 60 if mech == "pow" else 10,
         "drain_timeout": 240, "timeout": 900, "params": mech_params(mech, n)}
    if fault:
        c["fault"] = fault
    return c


def main():
    os.makedirs(OUT, exist_ok=True)
    runs = []

    def add(name, cfg, reps):
        path = os.path.join(OUT, name + ".json")
        with open(path, "w") as f:
            json.dump(cfg, f, indent=2)
        rel = os.path.relpath(path, REPO)
        runs.extend({"config": rel, "rep": r} for r in range(1, reps + 1))

    for m in ["pow", "pos", "dpos", "poa", "pbft", "hybrid"]:
        for n in [4, 10, 20]:
            add(f"P1_{m}_{n}n", config(m, "P1", n, "dataset/out/n500_seed1", 10), 3)
        for rate in [20, 80, 200]:
            add(f"P2_{m}_10n_r{rate}", config(m, "P2", 10, "dataset/out/n1000_seed1", rate), 3)
        add(f"FC_{m}_4n", config(m, "FC", 4, "dataset/out/n500_seed1", 10,
                                 {"type": "crash", "targets": ["node-01"], "at": 15,
                                  "duration": 20}), 2)
        add(f"FP_{m}_10n", config(m, "FP", 10, "dataset/out/n500_seed1", 10,
                                  {"type": "partition", "targets": ["node-08", "node-09", "node-10"],
                                   "at": 15, "duration": 30}), 2)
    plan = {"name": "batch1", "order_seed": 20261123, "min_free_gb": 10, "runs": runs}
    with open(os.path.join(OUT, "plan.json"), "w") as f:
        json.dump(plan, f, indent=2)
    smoke = {"name": "smoke_new_mechanisms", "order_seed": 1, "min_free_gb": 10, "runs": []}
    for m in ["pos", "dpos", "poa", "pbft"]:
        cfg = config(m, "SMOKE", 4, "dataset/out/n100_seed1", 10)
        path = os.path.join(OUT, f"SMOKE_{m}_4n.json")
        with open(path, "w") as f:
            json.dump(cfg, f, indent=2)
        smoke["runs"].append({"config": os.path.relpath(path, REPO), "rep": 1})
    extra = [("SMOKE_pow_4n", config("pow", "SMOKE", 4, "dataset/out/n100_seed1", 10)),
             ("SMOKE_crash_pbft_4n", config("pbft", "SMOKE", 4, "dataset/out/n500_seed1", 10,
                                            {"type": "crash", "targets": ["node-01"],
                                             "at": 15, "duration": 20})),
             ("SMOKE_partition_poa_10n", config("poa", "SMOKE", 10, "dataset/out/n500_seed1", 10,
                                                {"type": "partition",
                                                 "targets": ["node-08", "node-09", "node-10"],
                                                 "at": 15, "duration": 30}))]
    for name, cfg in extra:
        path = os.path.join(OUT, name + ".json")
        with open(path, "w") as f:
            json.dump(cfg, f, indent=2)
        smoke["runs"].append({"config": os.path.relpath(path, REPO), "rep": 1})
    with open(os.path.join(OUT, "plan_smoke.json"), "w") as f:
        json.dump(smoke, f, indent=2)
    smoke2 = {"name": "smoke_hybrid", "order_seed": 2, "min_free_gb": 10, "runs": []}
    for name, cfg in [
            ("SMOKE_hybrid_4n", config("hybrid", "SMOKE", 4, "dataset/out/n100_seed1", 10)),
            ("SMOKE_crash_hybrid_10n", config("hybrid", "SMOKE", 10, "dataset/out/n1000_seed1", 10,
                                              {"type": "crash", "targets": ["node-01"],
                                               "at": 10, "duration": 70})),
            ("SMOKE_partition_poa_10n_v2", config("poa", "SMOKE", 10, "dataset/out/n500_seed1", 10,
                                                  {"type": "partition",
                                                   "targets": ["node-08", "node-09", "node-10"],
                                                   "at": 15, "duration": 30}))]:
        path = os.path.join(OUT, name + ".json")
        with open(path, "w") as f:
            json.dump(cfg, f, indent=2)
        smoke2["runs"].append({"config": os.path.relpath(path, REPO), "rep": 1})
    with open(os.path.join(OUT, "plan_smoke2.json"), "w") as f:
        json.dump(smoke2, f, indent=2)
    print(f"{len(runs)} runs in batch1; smoke plans with {len(smoke['runs'])} and "
          f"{len(smoke2['runs'])} runs")


if __name__ == "__main__":
    main()
