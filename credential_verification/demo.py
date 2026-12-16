"""Start a local platform: N hybrid (Approach C) nodes as processes + the gateway.

    python -m credential_verification.demo                 # runs until Ctrl+C
    python -m credential_verification.demo --e2e           # runs the end-to-end tests, then stops

Everything binds to 127.0.0.1. The run folder (config, node logs, gateway data and
SQLite file, e2e evidence) is created under local_runs/platform/.
For Docker, see credential_verification/README.md (make_compose.py).
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time

from experiments.config import build_run

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PARAMS = {"rotation_share": 1, "recovery": True, "t_stall": 60, "dump_chain": True}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nodes", type=int, default=4)
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--e2e", action="store_true")
    ap.add_argument("--out", default=os.path.join(REPO, "local_runs", "platform"))
    a = ap.parse_args()
    run_dir = os.path.join(a.out, time.strftime("%Y%m%d-%H%M%S") + f"_platform_{a.nodes}n")
    os.makedirs(run_dir)
    addr = build_run(run_dir, "hybrid", a.nodes, "dataset/out/n500_seed1", PARAMS, 1, mode="local")
    procs = []
    for name in addr:
        log = open(os.path.join(run_dir, f"{name}.stdout.log"), "w")
        procs.append(subprocess.Popen([sys.executable, "-m", "framework.node", "--config",
                                       os.path.join(run_dir, "config", f"{name}.json")],
                                      cwd=REPO, stdout=log, stderr=subprocess.STDOUT))
    nodes_arg = ",".join(f"{n}={h}:{p}" for n, (h, p) in addr.items())
    gw_log = open(os.path.join(run_dir, "gateway.stdout.log"), "w")
    gw = subprocess.Popen([sys.executable, "-m", "credential_verification.gateway", "--nodes",
                           nodes_arg, "--genesis", os.path.join(run_dir, "config", "genesis.json"),
                           "--key_seed", "run-seed-1", "--data", os.path.join(run_dir, "gateway"),
                           "--port", str(a.port)], cwd=REPO, stdout=gw_log, stderr=subprocess.STDOUT)
    procs.append(gw)
    print("run folder:", run_dir, flush=True)
    print(f"gateway: http://127.0.0.1:{a.port}/  (regulator token in gateway/regulator_token.txt)",
          flush=True)
    code = 0
    try:
        if a.e2e:
            time.sleep(8)                      # nodes connect and finish the first view
            code = subprocess.run([sys.executable, "-m", "credential_verification.e2e_test",
                                   "--url", f"http://127.0.0.1:{a.port}", "--run_dir", run_dir,
                                   "--nodes", nodes_arg], cwd=REPO).returncode
        else:
            while True:
                time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.send_signal(signal.SIGTERM)
        for p in procs:
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()
    if a.e2e:
        # independent audit of what the platform put on the chain
        r = subprocess.run([sys.executable, "-m", "governance.audit_chain", run_dir, "--node",
                            "node-02", "--json", os.path.join(run_dir, "audit_node-02.json")],
                           cwd=REPO, capture_output=True, text=True)
        print("audit of node-02:", "matches" if r.returncode == 0 else f"FAILED ({r.returncode})")
        code = code or r.returncode
    sys.exit(code)


if __name__ == "__main__":
    main()
