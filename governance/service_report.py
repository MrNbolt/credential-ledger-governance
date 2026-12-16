"""Public service report per institution (GOVERNANCE_FRAMEWORK section 6, incentives).

Computed only from the chain, after the independent audit replay
(governance/audit_chain.py), so anyone can reproduce it without trusting a node:

- heights served on the committee (blocks it had to certify),
- blocks proposed,
- commit signatures included in block certificates (a certificate keeps the first
  quorum of commits collected, so this undercounts the votes actually cast),
- votes missed (the protocol's own counter, `md["missed"]`),
- final standing, suspension (with reason), recovery removals,
- governance actions concerning the institution.

The report is a reputation record, not a payment: the framework's incentives are
seats and standing, never tokens. Publishing it is a policy decision (POLICY).

Usage: python -m governance.service_report RUN_DIR [--node node-01] [--out report.md]
"""
import argparse
import csv
import os
from collections import Counter

from .audit_chain import audit


def build(chain):
    path = chain.best_path()
    proposed, signed, served = Counter(), Counter(), Counter()
    for bid in path[1:]:
        blk = chain.blocks[bid]
        proposed[blk["header"]["proposer"]] += 1
        for s in (blk.get("cert") or {}).get("commits", {}):
            signed[s] += 1
        parent = blk["header"]["prev"]
        for m in chain.state_at(parent).mech_data.get("committee", []):
            served[m] += 1
    md = chain.state_at(path[-1]).mech_data
    gov = md.get("governance", [])
    names = sorted(set(md.get("standing", {})) | set(proposed) | set(served))
    rows = []
    for n in names:
        susp = md.get("suspended", {}).get(n)
        rows.append({
            "institution": n,
            "accredited_now": n in chain.mech.accredited_list(md),
            "heights_on_committee": served[n], "blocks_proposed": proposed[n],
            "commit_signatures": signed[n], "votes_missed": md.get("missed", {}).get(n, 0),
            "standing": md.get("standing", {}).get(n, 0),
            "suspended": f"{susp['reason']}@{susp['height']}" if susp else "",
            "recovery_removals": md.get("recovery_removals", {}).get(n, 0),
            "governance_actions": ";".join(f"{g['action']}@{g['height']}"
                                           for g in gov if g["target"] == n),
        })
    return rows


def to_markdown(rows, title):
    cols = list(rows[0]) if rows else []
    out = [f"# Service report: {title}", "",
           "Computed from the audited chain (governance/audit_chain.py). Reputation record only.", "",
           "| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    out += ["| " + " | ".join(str(r[c]) for c in cols) + " |" for r in rows]
    return "\n".join(out) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--node", default="node-01")
    ap.add_argument("--out", default="")
    a = ap.parse_args()
    report, chain = audit(a.run_dir, a.node)
    if not report["ok"]:
        raise SystemExit("audit failed; no report produced: " + str(report["rejected"]))
    rows = build(chain)
    md = to_markdown(rows, report["run"])
    if a.out:
        with open(a.out, "w") as f:
            f.write(md)
        with open(os.path.splitext(a.out)[0] + ".csv", "w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)
    print(md)


if __name__ == "__main__":
    main()
