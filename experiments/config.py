"""Builds the genesis file and per-node configuration files for one run.

The same builder is used for local process tests and for Docker runs, so the
only difference between the two is how nodes are addressed and where files live.
"""
import json
import os

from framework.crypto import KeyPair

GENESIS_TIME = 1700000000.0   # fixed so that genesis is identical across runs


def node_names(n):
    return [f"node-{i:02d}" for i in range(1, n + 1)]


def build_run(run_dir, mechanism, n_nodes, dataset_dir, mech_params, seed,
              mode="docker", base_port=7100, max_block_txs=500, mempool_ttl=120,
              extra_genesis=None, node_overrides=None):
    """Write genesis.json and node configs into run_dir/config. Returns node addresses."""
    cfg_dir = os.path.join(run_dir, "config")
    os.makedirs(cfg_dir, exist_ok=True)
    with open(os.path.join(dataset_dir, "registry.json")) as f:
        registry = json.load(f)
    names = node_names(n_nodes)
    # node public keys are derived from the run seed exactly as each node derives
    # its own key (framework/node.py), so the genesis can list all validators
    validators = {n: KeyPair.from_seed_text(f"run-seed-{seed}/{n}").pub_hex for n in names}
    genesis = {"chain_id": f"phd-{mechanism}-seed{seed}", "time": GENESIS_TIME,
               "registry": registry, "validators": validators,
               "balances": ({f"stake:{n}": (mech_params.get("stake_overrides") or {}).get(
                                n, mech_params["stake_per_node"]) for n in names}
                            if "stake_per_node" in mech_params else {}),
               "mechanism": mechanism, "mech_params": mech_params}
    if mechanism == "hybrid":
        # representative bodies (H2) and the regulator's accreditation list (PoA layer)
        groups = mech_params.get("voter_groups", {"students": 3, "employers": 2, "regulator": 1})
        voters = {f"voter-{g}-{i}": g for g, k in sorted(groups.items()) for i in range(1, k + 1)}
        genesis["voters"] = {v: KeyPair.from_seed_text(f"run-seed-{seed}/{v}").pub_hex for v in voters}
        genesis["voter_groups"] = voters
        genesis["accredited"] = names[: int(mech_params.get("accredited_count", n_nodes))]
        if mech_params.get("recovery"):
            # R2 (Approach C): the honest bodies' monitor runs in the client container.
            # Captured bodies (B3 scenarios) are left out via governance_signers.
            signers = mech_params.get("governance_signers") or sorted(voters)
            with open(os.path.join(cfg_dir, "governance.json"), "w") as f:
                json.dump({"key_seed": f"run-seed-{seed}", "signers": signers,
                           "t_stall": mech_params.get("t_stall", 60)}, f, indent=2)
        if mech_params.get("gov_script"):
            # RO3 governance actions submitted by the client during the run (client/gov_script.py)
            with open(os.path.join(cfg_dir, "gov_script.json"), "w") as f:
                json.dump({"key_seed": f"run-seed-{seed}", "chain_id": f"phd-{mechanism}-seed{seed}",
                           **mech_params["gov_script"]}, f, indent=2)
    genesis.update(extra_genesis or {})
    with open(os.path.join(cfg_dir, "genesis.json"), "w") as f:
        json.dump(genesis, f, indent=2, sort_keys=True)

    if mode == "docker":
        addr = {n: (n, 7000) for n in names}
    else:
        addr = {n: ("127.0.0.1", base_port + i) for i, n in enumerate(names, start=1)}

    for n in names:
        if mode == "docker":
            out_dir, genesis_path, listen = f"/exp/nodes/{n}", "/exp/config/genesis.json", "0.0.0.0"
        else:
            out_dir = os.path.join(run_dir, "nodes", n)
            genesis_path = os.path.join(cfg_dir, "genesis.json")
            listen = "127.0.0.1"
        cfg = {"name": n, "port": addr[n][1], "listen_host": listen,
               "peers": {p: list(addr[p]) for p in names if p != n},
               "mechanism": mechanism, "mech_params": mech_params,
               "genesis_path": genesis_path, "out_dir": out_dir,
               "key_seed": f"run-seed-{seed}", "max_block_txs": max_block_txs,
               "mempool_ttl": mempool_ttl}
        if mech_params.get("net_delay_ms"):
            cfg["net_delay_ms"] = mech_params["net_delay_ms"]   # Batch H: framework/network.py
        if mech_params.get("net_loss"):
            cfg["net_loss"] = mech_params["net_loss"]           # J2 item 25: framework/network.py
        if mech_params.get("dump_chain"):
            cfg["dump_chain"] = True        # full blocks for governance/audit_chain.py
        cfg.update((node_overrides or {}).get(n, {}))
        with open(os.path.join(cfg_dir, f"{n}.json"), "w") as f:
            json.dump(cfg, f, indent=2)
    return addr
