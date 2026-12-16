"""Exhaustive governance-quorum check for a configurable set of representative bodies
(Journal paper 2, item 22: repeat the coalition check for 12 bodies; RO3).

Same validation path as analysis/gq_coalitions.py (check_tx_stateless + State.apply_tx with
the hybrid Mechanism), via the genesis builder of analysis/gq_property.py. For every
non-empty subset of the bodies, a DEACCREDIT of a sitting committee member signed by the
regulator is submitted with approvals from exactly that subset.

Run: python -m analysis.gq_coalitions_n students=7 employers=4 regulator=1
Output: analysis/out/gq_coalitions_<total>bodies.csv and a printed summary.
"""
import csv
import itertools
import json
import os
import sys
from fractions import Fraction

from analysis.gq_property import build, key, oracle
from framework.model import check_tx_stateless
from governance.txbuild import gov_tx


def main(spec):
    groups = {}
    for g, k in spec.items():
        for j in range(1, k + 1):
            groups[f"voter-{g}-{j}"] = g
    voters = sorted(groups)
    reg = [v for v in voters if groups[v] == "regulator"][0]
    mech, state, registry = build(groups)
    target = sorted(state.mech_data["committee"])[0]
    rows, n = [], 0
    for r in range(1, len(voters) + 1):
        for subset in itertools.combinations(voters, r):
            n += 1
            tx = gov_tx("DEACCREDIT", target, reg, key(reg), "prop", f"c-{n}", created=1.0,
                        approver_keys={v: key(v) for v in subset})
            ok, why = check_tx_stateless(tx, registry)
            if ok:
                ok, why = state.apply_tx(tx, 5)
                if ok:
                    mech, state, registry = build(groups)
            expect, weight, has_reg = oracle(groups, subset)
            rows.append({"signers": ";".join(subset), "n_signers": len(subset),
                         "groups": ";".join(sorted({groups[v] for v in subset})),
                         "weight": str(weight), "regulator": has_reg, "accepted": ok,
                         "reason": why, "oracle": expect})
    total = len(voters)
    os.makedirs("analysis/out", exist_ok=True)
    out = f"analysis/out/gq_coalitions_{total}bodies.csv"
    with open(out, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    acc = [x for x in rows if x["accepted"]]
    accs = [frozenset(x["signers"].split(";")) for x in acc]
    accset = set(accs)
    minimal = [s for s in accs if not any((s - {v}) in accset for v in s)]
    sizes = {}
    for s in minimal:
        sizes[len(s)] = sizes.get(len(s), 0) + 1
    summary = {"groups": spec, "bodies": total, "coalitions": len(rows), "accepted": len(acc),
               "accepted_without_regulator": sum(1 for x in acc if not x["regulator"]),
               "disagreements_with_oracle": sum(1 for x in rows if x["accepted"] != x["oracle"]),
               "minimal_accepted": len(minimal), "minimal_sizes": sizes,
               "smallest_accepted_coalition_size": min(len(s) for s in minimal),
               "max_rejected_weight_with_regulator": str(max(
                   (Fraction(x["weight"]) for x in rows if x["regulator"] and not x["accepted"]),
                   default=Fraction(0))),
               "max_weight_without_regulator": str(max(
                   Fraction(x["weight"]) for x in rows if not x["regulator"])),
               "reasons": {k: sum(1 for x in rows if x["reason"] == k)
                           for k in sorted({x["reason"] for x in rows})}}
    with open(out.replace(".csv", "_summary.json"), "w") as f:
        json.dump(summary, f, indent=1)
    print(json.dumps(summary, indent=1))


if __name__ == "__main__":
    spec = dict(a.split("=") for a in sys.argv[1:]) or {"students": "3", "employers": "2",
                                                        "regulator": "1"}
    main({g: int(k) for g, k in spec.items()})
