"""Representative bodies' monitor for R2 certified recovery (Approach C, D16).

Runs beside the load generator (same client container) when the run's config has a
`governance.json`. It emulates the bodies that are NOT captured by an attacker and
holds their laboratory keys (derived from the run seed, as the nodes' keys are).

Every POLL seconds it asks each reachable node for `hybrid_info`. A stall is:
pending work on some node AND no increase of the highest final height for T_STALL s.
On a stall it:
  1. takes the nodes at the highest final height as the reference set;
  2. marks as absent the committee members that, at a majority of the committee
     members that report a round (only members prepare), did
     not sign a PREPARE for the latest proposal at the stalled height that the node
     itself prepared (signature-checked by the node, so names cannot be spoofed);
  3. asks the reference nodes for the deterministic replacement plan (`hybrid_plan`)
     and uses the majority answer;
  4. signs the certificate with the honest bodies' keys and sends it to every node.
The nodes check everything themselves (HYBRID_SPEC §11); this client only proposes.
Every step is written to governance.csv.
"""
import asyncio
import csv
import json
import os
import time
from collections import Counter

from framework.canon import canonical
from framework.crypto import KeyPair

POLL = 2.0


async def governance_loop(conns, cfg_path, out_dir, stop):
    with open(cfg_path) as f:
        cfg = json.load(f)
    keys = {v: KeyPair.from_seed_text(f"{cfg['key_seed']}/{v}") for v in cfg["signers"]}
    t_stall = float(cfg.get("t_stall", 60))
    log_path = os.path.join(out_dir, "governance.csv")
    with open(log_path, "w", newline="") as lf:
        w = csv.writer(lf)
        w.writerow(["ts", "event", "detail"])
        best, last_change, cooldown = -1, time.time(), 0.0
        while not stop.is_set():
            infos = []
            for c in conns:
                try:
                    r = await c.request({"t": "hybrid_info"}, timeout=3)
                    if isinstance(r, dict) and "final_height" in r:
                        infos.append((c, r))
                except OSError:
                    pass
            now = time.time()
            if infos:
                fh = max(r["final_height"] for _, r in infos)
                pending = any(r["mempool"] > 0 for _, r in infos)
                if fh > best:
                    best, last_change = fh, now
                elif not pending:
                    last_change = now          # idle chain is not a stall
                if now - last_change >= t_stall and now >= cooldown:
                    await _recover(infos, fh, keys, t_stall, w, now)
                    lf.flush()
                    cooldown, last_change = now + t_stall, now
            try:
                await asyncio.wait_for(stop.wait(), POLL)
            except asyncio.TimeoutError:
                pass


async def _recover(infos, fh, keys, t_stall, w, now):
    ref = [(c, r) for c, r in infos if r["final_height"] == fh]
    committee = list(Counter(tuple(r["committee"]) for _, r in ref).most_common(1)[0][0])
    # only committee members prepare, so only their reports carry a round; observers
    # and withholding members report none and are not counted
    voted = [r for _, r in ref if r.get("round_view") is not None and r["node"] in committee]
    if len(voted) < 2:
        w.writerow([f"{now:.3f}", "stall_no_round",
                    f"final_height={fh};nodes_with_round={len(voted)}/{len(ref)}"])
        return
    absent = [m for m in committee
              if sum(1 for r in voted if m not in r["participants"]) * 2 > len(voted)]
    w.writerow([f"{now:.3f}", "stall_detected",
                f"final_height={fh};committee={','.join(committee)};absent={','.join(absent)}"])
    if not absent:
        w.writerow([f"{now:.3f}", "no_absent_members", "no certificate issued"])
        return
    plans = []
    for c, _ in ref:
        try:
            plans.append(tuple((await c.request({"t": "hybrid_plan", "remove": absent}, timeout=3))["add"]))
        except (OSError, KeyError, TypeError):
            pass
    if not plans:
        w.writerow([f"{now:.3f}", "no_plan", ""])
        return
    add = list(Counter(plans).most_common(1)[0][0])
    tip = Counter(r["tip"] for _, r in ref).most_common(1)[0][0]
    cert = {"chain_id": ref[0][1]["chain_id"], "height": fh + 1, "last_final_id": tip,
            "remove": absent, "add": add, "view": max(r["view"] for _, r in infos) + 1}
    body = canonical({k: cert[k] for k in
                      ("chain_id", "height", "last_final_id", "remove", "add", "view")})
    cert["signatures"] = {v: k.sign(body) for v, k in keys.items()}
    cert["created"] = now
    w.writerow([f"{now:.3f}", "certificate_issued",
                f"height={cert['height']};remove={','.join(absent)};add={','.join(add)};"
                f"view={cert['view']};signers={','.join(sorted(keys))}"])
    results = Counter()
    for c, _ in infos:
        try:
            rep = await c.request({"t": "hybrid_recover", "cert": cert}, timeout=3)
            results[rep.get("reason", "?")] += 1
        except OSError:
            results["unreachable"] += 1
    w.writerow([f"{time.time():.3f}", "certificate_delivered", json.dumps(dict(results))])
