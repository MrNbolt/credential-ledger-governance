"""Batch S (audit improvement 1a): sustained-load capacity test.

Question: up to what sustained offered rate does each mechanism keep finalising
credentials as fast as they arrive, on this test bed (N = 10, 0.5 CPU per node)?

Differences from P2 (which measured a 5 s burst, A-002):
  * sustained submission for about 40 s at 150, 300 or 600 tx/s
    (datasets n6000 / n12000 / n24000, seed 1, same generator);
  * block size limit raised from 500 to 5,000 transactions, so the configured
    ceiling (2,500 tx/s) is far above the offered load and the limit found is the
    nodes' processing capacity, not a configuration constant;
  * drain timeout 150 s, so a backlog is visible rather than cut off.
Mechanisms: PoS, DPoS, PoA, PBFT, hybrid_c. PoW is left out: its block interval is
retargeted to the hash rate, so its capacity is set by the difficulty calibration.
2 repetitions: 5 x 3 x 2 = 30 runs (about 75-90 minutes).

Prediction stated before running (from P2 CPU cost, about 1.6 ms of node CPU per
transaction, 0.5 CPU per node): saturation between 300 and 600 tx/s for all
mechanisms, earliest for those that gossip every transaction and block to all
nodes. Analysis: analysis/batchS_analysis.py.
"""
import json
import os

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(REPO, "experiments", "configs", "batchS")
RATES = {150: "dataset/out/n6000_seed1", 300: "dataset/out/n12000_seed1",
         600: "dataset/out/n24000_seed1"}
SOURCES = {"pos": "batch1/P2_pos_10n_r200", "dpos": "batch1/P2_dpos_10n_r200",
           "poa": "batch1/P2_poa_10n_r200", "pbft": "batch1/P2_pbft_10n_r200",
           "hybridC": "batch3/P2_hybridC_10n_r200"}


def main():
    os.makedirs(OUT, exist_ok=True)
    runs = []
    for m, src in SOURCES.items():
        with open(os.path.join(REPO, "experiments", "configs", src + ".json")) as f:
            base = json.load(f)
        for rate, ds in RATES.items():
            c = dict(base, family="S", rate=rate, dataset=ds, max_block_txs=5000,
                     drain_timeout=150, timeout=900,
                     description=f"BatchS sustained {rate} tx/s about 40 s, {m}, N=10, blocks<=5000")
            name = f"S_{m}_10n_r{rate}"
            with open(os.path.join(OUT, name + ".json"), "w") as f:
                json.dump(c, f, indent=2)
            runs += [{"config": f"experiments/configs/batchS/{name}.json", "rep": r} for r in (1, 2)]
    with open(os.path.join(OUT, "plan.json"), "w") as f:
        json.dump({"name": "batchS_capacity", "order_seed": 20261129, "min_free_gb": 10, "runs": runs},
                  f, indent=2)
    with open(os.path.join(OUT, "plan_smoke.json"), "w") as f:
        json.dump({"name": "batchS_smoke", "order_seed": 1, "min_free_gb": 10,
                   "runs": [{"config": "experiments/configs/batchS/S_hybridC_10n_r600.json", "rep": 1}]},
                  f, indent=2)
    print(len(runs), "runs")


if __name__ == "__main__":
    main()
