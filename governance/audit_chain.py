"""Independent chain audit (GOVERNANCE_FRAMEWORK section 7, auditability).

Replays a node's stored chain from the genesis file, WITHOUT trusting the node:

1. every block is re-validated with the same rules a node uses (block signature,
   proposer selection, commit certificate, previous-block commits, recovery
   certificates, equivocation evidence, every transaction signature and every
   state rule, including GOV transactions);
2. elections, standing, suspensions, recoveries and governance actions are
   recomputed by applying the blocks in order;
3. the recomputed state hashes are compared with the hashes the node reported in
   its final_state.json.

Any rejected block or hash mismatch is reported and the exit code is 1.

Needs `chain_blocks.json`, which nodes write only when their config has
"dump_chain": true (added 2026-11-24). Runs of Batches 1–3 did not store full
blocks, so they cannot be audited this way; this is recorded in the evidence ledger.

Usage: python -m governance.audit_chain RUN_DIR [--node node-01] [--json out.json]
"""
import argparse
import importlib
import json
import os
import sys
from collections import Counter
from types import SimpleNamespace

from framework.chain import Chain
from framework.node import build_genesis_block
from framework.state import State


def load_run(run_dir, node):
    cfg_dir = os.path.join(run_dir, "config")
    with open(os.path.join(cfg_dir, "genesis.json")) as f:
        genesis = json.load(f)
    with open(os.path.join(cfg_dir, f"{node}.json")) as f:
        cfg = json.load(f)
    nd = os.path.join(run_dir, "nodes", node)
    with open(os.path.join(nd, "chain_blocks.json")) as f:
        blocks = json.load(f)
    with open(os.path.join(nd, "final_state.json")) as f:
        final = json.load(f)
    return genesis, cfg, blocks, final


def replay(genesis, cfg, blocks):
    """Rebuild the chain with a fresh mechanism instance. Returns (chain, problems)."""
    validators = genesis.get("validators", {})
    auditor = SimpleNamespace(name="auditor", genesis=genesis, validators=validators,
                              keys=None, cfg=cfg)
    mech = importlib.import_module(f"mechanisms.{cfg['mechanism']}").Mechanism(
        auditor, cfg.get("mech_params", {}))
    state = State(genesis.get("balances", {}))
    mech.init_genesis_state(state)
    registry = {**genesis["registry"], **validators, **genesis.get("voters", {})}
    chain = Chain(build_genesis_block(genesis), state, mech, registry,
                  cfg.get("max_block_txs", 500))
    auditor.chain = chain
    problems = []
    for b in blocks:
        res = chain.add_block(b)[0]
        if res["status"] != "best":
            problems.append({"height": b.get("header", {}).get("height"), "id": b.get("id"),
                             "status": res["status"], "reason": res["reason"]})
            break
    return chain, problems


def audit(run_dir, node="node-01"):
    genesis, cfg, blocks, final = load_run(run_dir, node)
    chain, problems = replay(genesis, cfg, blocks)
    path = chain.best_path()
    report = {"run": os.path.basename(os.path.normpath(run_dir)), "node": node,
              "blocks_replayed": len(path) - 1, "blocks_stored": len(blocks),
              "rejected": problems}
    fh = final.get("final_height", 0)
    if not problems and fh < len(path):
        report["state_hash_final_match"] = (
            chain.state_at(path[fh]).state_hash() == final.get("state_hash_final"))
        report["state_hash_tip_match"] = (
            chain.state_at(path[-1]).state_hash() == final.get("state_hash_tip"))
        report["tip_match"] = path[-1] == final.get("tip")
    md = chain.state_at(path[-1]).mech_data
    txs = Counter(t["type"] for bid in path[1:] for t in chain.blocks[bid]["txs"])
    report["transactions"] = dict(sorted(txs.items()))
    report["governance_actions"] = md.get("governance", [])
    report["recoveries"] = md.get("recoveries", [])
    report["suspended"] = md.get("suspended", {})
    report["committee_at_tip"] = md.get("committee", [])
    report["ok"] = (not problems and report.get("state_hash_final_match", False)
                    and report.get("state_hash_tip_match", False) and report.get("tip_match", False))
    return report, chain


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--node", default="node-01")
    ap.add_argument("--json", default="")
    a = ap.parse_args()
    try:
        report, _ = audit(a.run_dir, a.node)
    except FileNotFoundError as e:
        # e.g. a permanently crashed node wrote no final state, or the run did not dump blocks
        print(json.dumps({"ok": False, "error": f"missing file: {e.filename}"}))
        sys.exit(2)
    text = json.dumps(report, indent=2)
    if a.json:
        with open(a.json, "w") as f:
            f.write(text)
    print(text)
    sys.exit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
