# credential-ledger-governance

Research code and data for a permissioned blockchain in which several universities and a
regulator keep one shared record of academic credentials. It contains:

- a common node framework (`framework/`) with six interchangeable consensus mechanisms
  (`mechanisms/`: PoW, PoS, DPoS, PoA, PBFT and a token-free hybrid);
- an on-chain governance protocol (`governance/`): nine governance transactions under one
  approval rule (the regulator plus representative bodies holding more than half of the
  group-capped weight), an independent audit-replay tool and a service report;
- a credential verification gateway and web page (`credential_verification/`);
- the experiment runner, every experiment configuration and batch plan (`experiments/`);
- analysis scripts and the summary tables produced from the recorded runs (`analysis/`);
- a W3C Verifiable Credentials 2.0 / Open Badges 3.0 check of issuer succession (`standards/vc_check/`);
- unit, integration and security tests (`tests/`, `security/`).

All credential data are synthetic (`dataset/generate.py`); no real personal data are included.

## Requirements

- Python 3.12 (3.10+ works for the unit tests and analyses) and `cryptography==45.0.4`
- For the multi-node experiments: Docker (Docker Desktop on Windows was used). The node image
  is `docker/Dockerfile` (python:3.12-slim + cryptography 45.0.4); the code is mounted read-only
  and each run records the git commit it ran from.
- For `analysis/j2_analysis.py`: scipy. For `standards/vc_check/`: Node.js 22 (`npm ci`).

```
pip install cryptography==45.0.4 scipy
python -m unittest discover -s tests -t .
```

## Reproducing results

| What | Command |
|---|---|
| Unit tests | `python -m unittest discover -s tests -t .` |
| Exhaustive coalition check of the governance quorum (6 and 12 bodies) | `python -m analysis.gq_coalitions_n students=3 employers=2 regulator=1` and `... students=6 employers=4 regulator=2` |
| Randomised property test of the quorum rule (as reported: 1,500 trials, seed 20261215) | `python -m analysis.gq_property 1500 20261215` |
| W3C credential-status check of issuer succession | `cd standards/vc_check && npm ci && node vc_check.mjs ledger_view.json out` |
| A local functional run (processes, not a measurement) | `python -m experiments.local_test --mechanism hybrid --nodes 4 --dataset dataset/out/n100_seed1` |
| A Docker batch | `python -m experiments.batch experiments/configs/<batch>/plan.json` |
| Governance batch analysis | `python -m analysis.batchG_analysis --progress results/batches/<name>/progress.csv` |

Batch plans list every (configuration, repetition) pair and run in a seeded random order;
raw run data are written to `results/` (not in git) and are archived separately.

## Licence and citation

Code: MIT (`LICENSE`). Data, configurations, analysis outputs and figures: CC BY 4.0
(`DATA_LICENSE.md`). Please cite using `CITATION.cff`.

Authors: Naufil Kazi and Deepa Parasar, Amity School of Engineering and Technology,
Amity University Maharashtra.
