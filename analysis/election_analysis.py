"""Election (committee takeover) analysis: DPoS stake voting vs the hybrid's group-capped vote.

ANALYTICAL COMPUTATION, not a network experiment: it evaluates the two election
rules deterministically for many attacker resource levels. The hybrid uses its
real election code (mechanisms/hybrid.py Mechanism.elect); the DPoS tally is the
same formula as mechanisms/dpos.py (stake-weighted approval votes, top K, seeded
tie-break). The network experiments (Batch 2, B3) check single points end to end.

Setting: N = 10 institutions, 3 of them collude (node-02, node-03, node-07).
Question: how many committee/delegate seats do the colluders win, and does that
exceed the mechanism's fault threshold?
  DPoS  : K = 6 delegates; LIB needs floor(2K/3)+1 = 5 -> colluders holding >= 2
          seats can halt finality; >= 5 can finalise alone.
  Hybrid: K = 7 committee; f = 2 -> colluders holding >= 3 seats (> f) break the
          BFT assumption (can halt; with >= 3 they can also sign conflicting
          quorums, since two quorums of 5 overlap in 3 members).

Voting scenarios for the honest side:
  approve_all : every honest voter approves all 10 institutions
  selective   : honest voters approve only the 7 non-colluding institutions
Attacker resources:
  DPoS  : colluders' total stake as a multiple of one honest node's stake (each
          honest node: 100), all of it voting only for the colluders
  Hybrid: number of voter groups captured (0..3) out of students(3 voters),
          employers(2) and regulator(1); captured voters vote only for colluders

Usage: python -m analysis.election_analysis   (writes analysis/out/election_analysis.csv)
"""
import csv
import math
import os
from types import SimpleNamespace

from framework.crypto import KeyPair
from mechanisms.common import seeded_fraction
from mechanisms.hybrid import Mechanism as Hybrid

NAMES = [f"node-{i:02d}" for i in range(1, 11)]
COLLUDERS = ["node-02", "node-03", "node-07"]
HONEST = [n for n in NAMES if n not in COLLUDERS]
GENESIS_ID = "election-analysis"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "out")


def dpos_elect(stakes, votes, k):
    """Same rule as mechanisms/dpos.py: tally = sum of voter stake over approvals."""
    tally = {c: 0 for c in NAMES}
    for voter, cands in votes.items():
        for c in set(cands):
            if c in tally:
                tally[c] += stakes.get(voter, 0)
    ranked = sorted(tally, key=lambda c: (-tally[c], seeded_fraction(GENESIS_ID, c)))
    return sorted(ranked[:k])


def dpos_rows():
    k = min(10, math.ceil(10 / 2) + 1)                 # dpos.py default: 6
    lib = (2 * k) // 3 + 1
    rows = []
    for scenario in ("approve_all", "selective"):
        for mult in (0, 0.5, 1, 2, 3, 5, 7, 10, 20, 30):
            stakes = {n: 100 for n in HONEST}
            per = 100 * mult / len(COLLUDERS)
            stakes.update({c: per for c in COLLUDERS})
            honest_ballot = NAMES if scenario == "approve_all" else HONEST
            votes = {n: honest_ballot for n in HONEST}
            votes.update({c: COLLUDERS for c in COLLUDERS})
            seats = len(set(dpos_elect(stakes, votes, k)) & set(COLLUDERS))
            rows.append({"mechanism": "dpos", "scenario": scenario,
                         "attacker_resource": f"stake={mult}x one honest node "
                                              f"({100 * mult / (700 + 100 * mult):.0%} of all stake)",
                         "seats": seats, "committee_size": k,
                         "can_halt_finality": seats > k - lib,
                         "can_finalise_alone": seats >= lib})
    return rows


def hybrid_rows():
    groups = {"voter-students-1": "students", "voter-students-2": "students",
              "voter-students-3": "students", "voter-employers-1": "employers",
              "voter-employers-2": "employers", "voter-regulator-1": "regulator"}
    node = SimpleNamespace(validators={n: KeyPair.from_seed_text(f"ea/{n}").pub_hex for n in NAMES},
                           genesis={"chain_id": GENESIS_ID, "voter_groups": groups,
                                    "accredited": NAMES},
                           name="node-01", keys=None)
    m = Hybrid(node, {})
    k = m.K
    f = (k - 1) // 3
    q = 2 * f + 1
    order = ["students", "employers", "regulator"]
    rows = []
    for scenario in ("approve_all", "selective"):
        for n_captured in range(0, 4):
            captured = set(order[:n_captured])
            state = SimpleNamespace(mech_data={})
            m.init_genesis_state(state)
            md = state.mech_data
            honest_ballot = NAMES if scenario == "approve_all" else HONEST
            md["votes"] = {v: (COLLUDERS if g in captured else honest_ballot)
                           for v, g in groups.items()}
            seats = len(set(m.elect(md)) & set(COLLUDERS))
            rows.append({"mechanism": "hybrid", "scenario": scenario,
                         "attacker_resource": f"captured groups={n_captured} "
                                              f"({','.join(sorted(captured)) or 'none'})",
                         "seats": seats, "committee_size": k,
                         "can_halt_finality": seats > k - q,
                         "can_finalise_alone": seats >= q})
    return rows


def main():
    rows = dpos_rows() + hybrid_rows()
    os.makedirs(OUT, exist_ok=True)
    path = os.path.join(OUT, "election_analysis.csv")
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    for r in rows:
        print(f"{r['mechanism']:6} {r['scenario']:11} {r['attacker_resource']:55} "
              f"seats {r['seats']}/{r['committee_size']}  halt={r['can_halt_finality']}  "
              f"alone={r['can_finalise_alone']}")
    print("written", path)


if __name__ == "__main__":
    main()
