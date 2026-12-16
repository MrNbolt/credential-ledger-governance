"""Property tests of the governance quorum (GQ) against the real validation path
(Journal paper 2, item 27; RO3).

Each trial draws a random voter structure (number of groups, bodies per group, size of the
regulator group), builds a genesis state with it, and submits a DEACCREDIT of a sitting
committee member through State.apply_tx -- the same path nodes use -- with approvals from a
random coalition. Some trials add approvals that must carry no weight: a forged signature
(right voter id, wrong key) and a voter id that is not in the genesis list.

The result is compared with an independent oracle written from the paper's definition:
    accept  <=>  some valid signer is in the regulator group  and
                 sum over valid signers of 1/(|G| * |V_g|)  >  1/2
Any disagreement is a counterexample and is written to the output with its full input.

Run: python -m analysis.gq_property [trials] [seed]
Output: analysis/out/gq_property_cases.csv, analysis/out/gq_property_summary.json
"""
import csv
import json
import os
import random
import sys
import time
from fractions import Fraction
from types import SimpleNamespace

from framework.crypto import KeyPair
from framework.model import check_tx_stateless
from framework.state import State
from governance.txbuild import gov_tx
from mechanisms.hybrid import Mechanism

SEED_TXT = "gqprop"


def key(name):
    return KeyPair.from_seed_text(f"{SEED_TXT}/{name}")


def random_groups(rnd):
    n_groups = rnd.randint(2, 6)
    groups = {}
    for gi in range(n_groups):
        g = "regulator" if gi == 0 else f"group{gi}"
        size = rnd.randint(1, 3) if gi == 0 else rnd.randint(1, 8)
        for j in range(size):
            groups[f"voter-{g}-{j + 1}"] = g
    return groups


def build(groups, n=10):
    names = [f"node-{i:02d}" for i in range(1, n + 1)]
    genesis = {"chain_id": "prop", "voter_groups": groups, "accredited": names[:9],
               "voters": {v: key(v).pub_hex for v in groups}, "registry": {}}
    node = SimpleNamespace(validators={x: key(x).pub_hex for x in names}, genesis=genesis,
                           name="node-01", keys=key("node-01"))
    mech = Mechanism(node, {})
    state = State()
    mech.init_genesis_state(state)
    registry = {**node.validators, **genesis["voters"]}
    return mech, state, registry


def oracle(groups, valid_signers):
    sizes = {}
    for g in groups.values():
        sizes[g] = sizes.get(g, 0) + 1
    n_groups = len(sizes)
    weight = sum((Fraction(1, n_groups * sizes[groups[v]]) for v in valid_signers), Fraction(0))
    has_reg = any(groups[v] == "regulator" for v in valid_signers)
    return has_reg and weight > Fraction(1, 2), weight, has_reg


def main(trials=1000, seed=20261215):
    rnd = random.Random(seed)
    rows, counter = [], 0
    t0 = time.time()
    for t in range(trials):
        groups = random_groups(rnd)
        voters = sorted(groups)
        mech, state, registry = build(groups)
        committee = sorted(state.mech_data["committee"])
        target = committee[0]
        n_subsets = min(16, 2 ** len(voters) - 1)
        seen = set()
        for _ in range(n_subsets):
            subset = tuple(v for v in voters if rnd.random() < 0.5) or (rnd.choice(voters),)
            if subset in seen:
                continue
            seen.add(subset)
            forged = rnd.random() < 0.25 and len(voters) > len(subset)
            outsider = rnd.random() < 0.25
            counter += 1
            approver_keys = {v: key(v) for v in subset}
            tx = gov_tx("DEACCREDIT", target, "voter-regulator-1", key("voter-regulator-1"),
                        "prop", f"p-{t}-{counter}", created=1.0, approver_keys=approver_keys)
            extra = []
            if forged:   # a real voter id whose approval is signed with the wrong key
                fv = rnd.choice([v for v in voters if v not in subset])
                extra.append(("forged", fv))
            if outsider:  # an id that is not in the genesis voter list
                extra.append(("outsider", "voter-unknown-1"))
            if extra:
                body = {k: v for k, v in tx.items() if k not in ("id", "sig")}
                from governance.rules import decision_body
                msg = decision_body(body, "prop")
                for kind, vid in extra:
                    signer = key("not-" + vid) if kind == "forged" else key(vid)
                    body["approvals"][vid] = signer.sign(msg)
                tx = gov_tx("DEACCREDIT", target, "voter-regulator-1", key("voter-regulator-1"),
                            "prop", body["nonce"], created=1.0, approver_keys=None,
                            extra={"approvals": body["approvals"]})
            ok, why = check_tx_stateless(tx, registry)
            if ok:
                ok, why = state.apply_tx(tx, 5)
                if ok:   # undo by rebuilding, so every case starts from genesis
                    mech, state, registry = build(groups)
            expect, weight, has_reg = oracle(groups, subset)
            rows.append({"trial": t, "case": counter, "n_groups": len(set(groups.values())),
                         "group_sizes": ";".join(f"{g}={list(groups.values()).count(g)}"
                                                 for g in sorted(set(groups.values()))),
                         "signers": ";".join(subset), "forged": forged, "outsider": outsider,
                         "weight": str(weight), "has_regulator": has_reg,
                         "expected": expect, "accepted": ok, "reason": why,
                         "agree": expect == ok})
    os.makedirs("analysis/out", exist_ok=True)
    with open("analysis/out/gq_property_cases.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    bad = [r for r in rows if not r["agree"]]
    acc = [r for r in rows if r["accepted"]]
    summary = {
        "trials": trials, "seed": seed, "cases": len(rows), "seconds": round(time.time() - t0, 1),
        "counterexamples": len(bad),
        "accepted": len(acc),
        "accepted_without_regulator": sum(1 for r in acc if not r["has_regulator"]),
        "accepted_at_or_below_half": sum(1 for r in acc if Fraction(r["weight"]) <= Fraction(1, 2)),
        "cases_with_forged_approval": sum(1 for r in rows if r["forged"]),
        "cases_with_outsider_approval": sum(1 for r in rows if r["outsider"]),
        "group_count_range": [min(r["n_groups"] for r in rows), max(r["n_groups"] for r in rows)],
        "reasons": {k: sum(1 for r in rows if r["reason"] == k) for k in sorted({r["reason"] for r in rows})},
    }
    with open("analysis/out/gq_property_summary.json", "w") as f:
        json.dump(summary, f, indent=1)
    print(json.dumps(summary, indent=1))
    for r in bad[:10]:
        print("COUNTEREXAMPLE", r)


if __name__ == "__main__":
    a = sys.argv[1:]
    main(int(a[0]) if a else 1000, int(a[1]) if len(a) > 1 else 20261215)
