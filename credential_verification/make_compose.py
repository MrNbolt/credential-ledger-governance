"""Docker deployment of the platform: N hybrid nodes + the gateway (docker compose).

    python -m credential_verification.make_compose            # writes a run folder
    docker compose -f <run folder>/docker-compose.yml -p eduplatform up -d
    # open http://127.0.0.1:8080/   regulator token: <run folder>/gateway/regulator_token.txt
    docker compose -f <run folder>/docker-compose.yml -p eduplatform down -v   (-v also removes the gateway database volume)

Uses the same image (phd-node:1, built by experiments/run.py) and the same internal
node network as the experiments. Only the gateway joins a second, non-internal
network, and its port is published on 127.0.0.1 only: nothing is reachable from
other computers.
"""
import argparse
import os
import time

from experiments.config import build_run
from experiments.run import IMAGE, ensure_image

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--nodes", type=int, default=4)
    ap.add_argument("--port", type=int, default=8080)
    a = ap.parse_args()
    ensure_image()   # builds phd-node:1 if Docker no longer has it (same as the experiment runner)
    run_dir = os.path.join(REPO, "results_platform", time.strftime("%Y%m%d-%H%M%S") + "_platform")
    os.makedirs(run_dir)
    params = {"rotation_share": 1, "recovery": True, "t_stall": 60, "dump_chain": True}
    addr = build_run(run_dir, "hybrid", a.nodes, "dataset/out/n500_seed1", params, 1, mode="docker")
    names = list(addr)
    repo, rd = REPO.replace("\\", "/"), run_dir.replace("\\", "/")
    lines = ["services:"]
    for n in names:
        lines += [f"  {n}:", f"    image: {IMAGE}", f"    hostname: {n}",
                  f"    command: [\"python\", \"-m\", \"framework.node\", \"--config\", "
                  f"\"/exp/config/{n}.json\"]",
                  "    volumes:", f"      - \"{repo}:/app:ro\"", f"      - \"{rd}:/exp\"",
                  "    environment: [PHD_IN_CONTAINER=1]", "    cpus: 0.5",
                  "    stop_grace_period: 30s", "    networks: [consensusnet]"]
    nodes_arg = ",".join(f"{n}={n}:7000" for n in names)
    dbvol = "gatewaydb_" + os.path.basename(run_dir).split("_")[0].replace("-", "_")
    lines += ["  gateway:", f"    image: {IMAGE}",
              f"    command: [\"python\", \"-m\", \"credential_verification.gateway\", \"--nodes\", "
              f"\"{nodes_arg}\", \"--genesis\", \"/exp/config/genesis.json\", \"--key_seed\", "
              f"\"run-seed-1\", \"--data\", \"/exp/gateway\", \"--db\", \"/db/platform.sqlite3\", "
              f"\"--bind\", \"0.0.0.0\", \"--port\", \"8080\"]",
              # SQLite needs file locking and journal deletion, which are unreliable on folders
              # shared from Windows; the database therefore lives in a Docker volume of its own
              "    volumes:", f"      - \"{repo}:/app:ro\"", f"      - \"{rd}:/exp\"",
              f"      - \"{dbvol}:/db\"",
              f"    ports: [\"127.0.0.1:{a.port}:8080\"]",
              "    depends_on: [" + ", ".join(names) + "]",
              "    networks: [consensusnet, gatewaynet]",
              "networks:", "  consensusnet:", "    driver: bridge", "    internal: true",
              "  gatewaynet:", "    driver: bridge",
              "volumes:", f"  {dbvol}: {{}}"]
    with open(os.path.join(run_dir, "docker-compose.yml"), "w") as f:
        f.write("\n".join(lines) + "\n")
    yml = os.path.join(run_dir, "docker-compose.yml")
    print("run folder:", run_dir)
    print("\nNext steps (see credential_verification/DEMO_GUIDE.md):")
    print(f"  1. docker compose -f \"{yml}\" -p eduplatform up -d")
    print(f"  2. python -m credential_verification.demo_setup --run \"{run_dir}\" "
          f"--url http://127.0.0.1:{a.port}")
    print(f"  3. open http://127.0.0.1:{a.port}/ in the browser")
    print(f"  stop everything: docker compose -f \"{yml}\" -p eduplatform down -v")


if __name__ == "__main__":
    main()
