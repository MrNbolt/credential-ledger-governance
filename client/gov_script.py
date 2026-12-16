"""Submit a scripted sequence of RO3 governance transactions during a run.

The script (config/gov_script.json, written by experiments/config.py from the
run's `gov_script` parameter) is:

    {"key_seed": ..., "chain_id": ..., "settle_s": 30,
     "actions": [{"at": 10, "action": "ACCREDIT", "target": "node-10",
                  "signer": "voter-regulator-1", "approvers": [...], "label": "a1"},
                 {"at": 12, "action": "VOTE", "voters": [...], "candidates": [...]},
                 ...]}

`at` is seconds after the client starts submitting credentials. A target may be
resolved when the action is due, from the live chain of the node it is sent to:

* "$committee[i]"  i-th member of the current committee,
* "$outsider[i]"   i-th accredited institution not on the committee,
* "$label:x"       the resolved target of the earlier action labelled x.

Two non-GOV actions are also supported: "VOTE" (ballots by the listed bodies) and
"REVOKE" (a coded revocation signed with an institution key from the dataset seed).

A signer of "$target" means the institution itself (WITHDRAW, SUSPEND_SELF).
Each submission and the node's reply (accepted, or the rejection reason) is
written to governance_tx.csv. Whether a GOV transaction finally took effect is
read from the chain afterwards (governance/audit_chain.py), not from this log.
"""
import asyncio
import csv
import json
import os
import re
import time

from framework.model import make_tx
from governance.txbuild import gov_tx, lab_key, revoke_tx


async def _info(conns):
    for c in conns:
        try:
            return c, await c.request({"t": "hybrid_info"}, timeout=5)
        except OSError:
            continue
    return None, None


def _resolve(spec, info, labels):
    if not isinstance(spec, str) or not spec.startswith("$"):
        return spec
    if spec.startswith("$label:"):
        return labels.get(spec[7:])
    m = re.fullmatch(r"\$(committee|outsider)\[(\d+)\]", spec)
    if not m:
        return None
    committee = info["committee"]
    pool = committee if m.group(1) == "committee" else \
        [a for a in info["accredited"] if a not in committee and a not in info["suspended"]]
    i = int(m.group(2))
    return pool[i] if i < len(pool) else None


async def run_script(conns, script_path, out_dir, t0):
    with open(script_path) as f:
        script = json.load(f)
    seed = script["key_seed"]
    rows, labels = [], {}
    for n, act in enumerate(sorted(script["actions"], key=lambda a: a["at"])):
        await asyncio.sleep(max(0.0, t0 + act["at"] - time.time()))
        conn, info = await _info(conns)
        if info is None:
            rows.append([act["at"], f"{time.time():.6f}", act["action"], "", "", "", False,
                         "no_node_reachable"])
            continue
        chain_id = info.get("chain_id", script.get("chain_id"))
        txs = []
        if act["action"] == "VOTE":
            for v in act["voters"]:
                body = {"type": "VOTE", "candidates": list(act["candidates"]), "issuer": v,
                        "nonce": f"gov-{n}-{v}", "created": round(time.time(), 6)}
                txs.append((v, make_tx(body, lab_key(seed, v))))
        elif act["action"] == "REVOKE":
            # revocation with a reason code, e.g. by a successor custodian; institution keys
            # come from the dataset seed (dataset/generate.py), given as key_seed
            issuer = act["issuer"]
            txs.append((act["cred_id"], revoke_tx(act["cred_id"], issuer,
                                                  lab_key(act["key_seed"], issuer),
                                                  f"gov-{n}", act.get("reason", "other"))))
        else:
            target = _resolve(act["target"], info, labels)
            if act.get("label"):
                labels[act["label"]] = target
            signer = target if act["signer"] == "$target" else act["signer"]
            if target is None or signer is None:
                rows.append([act["at"], f"{time.time():.6f}", act["action"], act["target"], "",
                             conn.name, False, "unresolved_target"])
                continue
            approvers = {v: lab_key(seed, v) for v in act.get("approvers", [])}
            txs.append((target, gov_tx(act["action"], target, signer, lab_key(seed, signer),
                                       chain_id, f"gov-{n}", successor=act.get("successor"),
                                       approver_keys=approvers or None)))
        for target, tx in txs:
            t_send = time.time()
            try:
                rep = await conn.request({"t": "submit", "tx": tx}, timeout=5)
            except OSError:
                rep = {"ok": False, "reason": "node_unreachable"}
            rows.append([act["at"], f"{t_send:.6f}", act["action"], target, tx["id"], conn.name,
                         rep.get("ok"), rep.get("reason")])
    await asyncio.sleep(float(script.get("settle_s", 30)))
    with open(os.path.join(out_dir, "governance_tx.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["at_s", "t_send", "action", "target", "tx_id", "node", "ok", "reason"])
        w.writerows(rows)
    return rows
