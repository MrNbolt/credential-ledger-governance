"""Exhaustive check of the governance quorum (GQ) over every coalition of representative
bodies (Journal paper 2, RO3). Uses the real validation path (governance/rules.py via
State.apply_tx), not a re-implementation.

For each of the 63 non-empty subsets of the six bodies, a DEACCREDIT of a sitting committee
member is submitted with approvals from exactly that subset (signed by the regulator as issuer).
Output: analysis/out/gq_coalitions.csv and a printed summary.

Run: python -m analysis.gq_coalitions
"""
import csv
import itertools
import os
from fractions import Fraction

from tests.test_governance import GROUPS, REG, setup, submit, gtx

BODIES = sorted(GROUPS)


def main():
    rows = []
    for r in range(1, len(BODIES) + 1):
        for subset in itertools.combinations(BODIES, r):
            m, st, reg = setup()
            target = sorted(st.mech_data["committee"])[0]
            ok, why = submit(st, reg, gtx("DEACCREDIT", target, REG, approvers=subset))
            w = m.voter_weights()
            weight = sum((w[v] for v in subset), Fraction(0))
            groups = sorted({GROUPS[v] for v in subset})
            rows.append({"signers": ";".join(subset), "n_signers": len(subset),
                         "groups": ";".join(groups), "weight": str(weight),
                         "weight_float": round(float(weight), 4),
                         "regulator": REG in subset, "accepted": ok, "reason": why})
    os.makedirs("analysis/out", exist_ok=True)
    with open("analysis/out/gq_coalitions.csv", "w", newline="") as f:
        wr = csv.DictWriter(f, fieldnames=list(rows[0]))
        wr.writeheader()
        wr.writerows(rows)
    acc = [x for x in rows if x["accepted"]]
    print("coalitions:", len(rows), "accepted:", len(acc))
    print("accepted without regulator:", sum(1 for x in acc if not x["regulator"]))
    print("regulator-containing coalitions rejected:",
          sum(1 for x in rows if x["regulator"] and not x["accepted"]))
    # minimal accepted coalitions (no accepted proper subset)
    accs = [set(x["signers"].split(";")) for x in acc]
    minimal = [s for s in accs if not any(o < s for o in accs)]
    print("minimal accepted coalitions:")
    for s in sorted(minimal, key=lambda s: (len(s), sorted(s))):
        print("  ", sorted(s), "weight", sum((setup()[0].voter_weights()[v] for v in s), Fraction(0)))
    reasons = {}
    for x in rows:
        reasons[x["reason"]] = reasons.get(x["reason"], 0) + 1
    print("reasons:", reasons)
    # one-group coverage
    for g in ("students", "employers"):
        full = tuple(v for v in BODIES if GROUPS[v] == g)
        print(f"regulator + all {g}:", [x["accepted"] for x in rows
                                        if set(x["signers"].split(';')) == set(full) | {REG}])
        print(f"all {g} without regulator:", [x["accepted"] for x in rows
                                               if set(x["signers"].split(';')) == set(full)])
    print("all five non-regulator bodies:", [x["accepted"] for x in rows
          if set(x["signers"].split(';')) == set(BODIES) - {REG}])


if __name__ == "__main__":
    main()
