"""Validation time of one governance transaction, 6 vs 12 representative bodies
(Journal paper 2, item 22: "validation time"; RO3, RO4).

Times the node's own validation path for a REINSTATE carrying governance-quorum approvals
(check_tx_stateless = transaction signature; State.apply_tx = rules.check incl. quorum_ok,
which verifies every approval). The minimal quorum and the all-bodies case are timed for
each body set. Single process on the machine it runs on; run on mains power (the timing
depends on the CPU and power plan). Reports the median and IQR of `--reps` repetitions.

Run: python -m analysis.gov_validation_bench [--reps 2000]
Output: analysis/out/gov_validation_bench.json
"""
import argparse
import json
import os
import platform
import statistics as st
import time

from analysis.gq_property import build, key
from framework.model import check_tx_stateless
from governance.txbuild import gov_tx

SETS = {6: ({"students": 3, "employers": 2, "regulator": 1},
            ["voter-regulator-1", "voter-employers-1", "voter-employers-2"]),
        12: ({"students": 6, "employers": 4, "regulator": 2},
             ["voter-regulator-1", "voter-regulator-2", "voter-employers-1",
              "voter-employers-2", "voter-employers-3"])}


def bench(groups, approvers, reps):
    g = {f"voter-{k}-{j}": k for k, n in groups.items() for j in range(1, n + 1)}
    mech, state, registry = build(g)
    target = sorted(state.mech_data["committee"])[0]
    state.mech_data["suspended"][target] = 1        # REINSTATE needs a suspended target
    reg = approvers[0]
    tx = gov_tx("REINSTATE", target, reg, key(reg), "prop", "bench", created=1.0,
                approver_keys={v: key(v) for v in approvers})
    ok, why = check_tx_stateless(tx, registry)
    assert ok, why
    from governance import rules
    ok, why = rules.check(mech, state, tx)
    assert ok, why
    out = []
    for _ in range(reps):
        t0 = time.perf_counter()
        check_tx_stateless(tx, registry)
        rules.check(mech, state, tx)
        out.append((time.perf_counter() - t0) * 1e6)
    q = st.quantiles(out, n=4)
    return {"approvals": len(approvers), "median_us": st.median(out), "q1_us": q[0], "q3_us": q[2],
            "tx_bytes": len(json.dumps(tx, separators=(",", ":")))}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--reps", type=int, default=2000)
    a = ap.parse_args()
    res = {"machine": platform.platform(), "python": platform.python_version(), "reps": a.reps}
    for nb, (groups, gq) in SETS.items():
        allv = [f"voter-{k}-{j}" for k, n in sorted(groups.items()) for j in range(1, n + 1)]
        allv = ["voter-regulator-1"] + [v for v in allv if v != "voter-regulator-1"]
        res[f"{nb}_bodies"] = {"minimal_quorum": bench(groups, gq, a.reps),
                               "all_bodies": bench(groups, allv, a.reps)}
    os.makedirs("analysis/out", exist_ok=True)
    with open("analysis/out/gov_validation_bench.json", "w") as f:
        json.dump(res, f, indent=1)
    print(json.dumps(res, indent=1))


if __name__ == "__main__":
    main()
