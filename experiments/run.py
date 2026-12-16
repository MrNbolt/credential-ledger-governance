"""Experiment runner (runs on the Windows host; Python standard library only).

Usage (from the project folder, in Command Prompt):
    python -m experiments.run experiments\\configs\\pow_smoke_4n.json --rep 1

What one run does:
 1. checks that Docker Desktop is running;
 2. builds the node image if it does not exist yet;
 3. creates a NEW folder results\\<timestamp>_<mech>_<N>n_<tx>tx_r<rep>\\
    (an existing folder is never reused or overwritten);
 4. writes genesis + node configs + docker-compose.yml into it;
 5. records the environment: git commit, Docker version, power status,
    top processes (host_snapshot.json);
 6. starts N node containers + 1 client container on a private, internal
    Docker network (no internet access, no ports exposed to the LAN);
 7. samples `docker stats` every 5 s while the client runs (docker_stats.csv);
 8. stops containers gracefully (nodes write final_state.json), saves the
    compose log, removes the containers;
 9. computes summary.json and appends a line to results\\run_index.csv.
"""
import argparse
import csv
import json
import os
import platform
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO)
from experiments.config import build_run, node_names  # noqa: E402
from analysis.summarize_run import summarize  # noqa: E402

IMAGE = "phd-node:1"


def sh(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)


def require_docker():
    r = sh(["docker", "info", "--format", "{{.ServerVersion}}"])
    if r.returncode != 0 or not r.stdout.strip():
        sys.exit("Docker engine is not running. Start Docker Desktop and try again.")
    return r.stdout.strip()


def ensure_image():
    if sh(["docker", "image", "inspect", IMAGE]).returncode != 0:
        print("Building image", IMAGE, "(first time only) ...")
        r = subprocess.run(["docker", "build", "-t", IMAGE, "-f",
                            os.path.join(REPO, "docker", "Dockerfile"),
                            os.path.join(REPO, "docker")])
        if r.returncode != 0:
            sys.exit("docker build failed")


def ps(command):
    """Run a PowerShell command and return its text output (Windows only)."""
    if platform.system() != "Windows":
        return ""
    return sh(["powershell", "-NoProfile", "-Command", command]).stdout


def host_snapshot():
    git = sh(["git", "rev-parse", "HEAD"], cwd=REPO).stdout.strip()
    dirty = bool(sh(["git", "status", "--porcelain"], cwd=REPO).stdout.strip())
    return {
        "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "platform": platform.platform(), "host_python": sys.version.split()[0],
        "git_commit": git, "git_uncommitted_changes": dirty,
        "docker_version": sh(["docker", "version", "--format",
                              "{{.Server.Version}}"]).stdout.strip(),
        "docker_cpus_mem": sh(["docker", "info", "--format",
                               "{{.NCPU}} cpus, {{.MemTotal}} bytes"]).stdout.strip(),
        "battery": ps("Get-CimInstance Win32_Battery | Select-Object "
                      "EstimatedChargeRemaining,BatteryStatus | ConvertTo-Json"),
        "power_scheme": ps("powercfg /getactivescheme"),
        "top_processes": ps("Get-Process | Sort-Object CPU -Descending | Select-Object "
                            "-First 15 Name,CPU,@{n='MemMB';e={[math]::Round($_.WorkingSet64/1MB)}}"
                            " | ConvertTo-Json"),
    }


def compose_yaml(names, run_dir, exp):
    node_cpus = exp.get("node_cpus", 0.5)
    repo = REPO.replace("\\", "/")
    rd = run_dir.replace("\\", "/")
    lines = ["services:"]
    for n in names:
        lines += [f"  {n}:", f"    image: {IMAGE}", f"    hostname: {n}",
                  f"    command: [\"python\", \"-m\", \"framework.node\", \"--config\", "
                  f"\"/exp/config/{n}.json\"]",
                  "    volumes:", f"      - \"{repo}:/app:ro\"", f"      - \"{rd}:/exp\"",
                  "    environment: [PHD_IN_CONTAINER=1]",
                  f"    cpus: {node_cpus}",
                  "    cap_add: [NET_ADMIN]", "    stop_grace_period: 30s",
                  "    networks: [consensusnet]"]
    nodes_arg = ",".join(f"{n}={n}:7000" for n in names)
    ds = exp["dataset"].replace("\\", "/")
    lines += ["  client:", f"    image: {IMAGE}",
              "    command: [\"python\", \"-m\", \"client.loadgen\", "
              f"\"--workload\", \"/app/{ds}/workload.jsonl\", "
              f"\"--queries\", \"/app/{ds}/queries.jsonl\", \"--nodes\", \"{nodes_arg}\", "
              f"\"--rate\", \"{exp['rate']}\", \"--seed\", \"{exp['seed']}\", "
              f"\"--warmup\", \"{exp.get('warmup', 5)}\", "
              f"\"--drain_timeout\", \"{exp.get('drain_timeout', 300)}\", "
              "\"--governance\", \"/exp/config/governance.json\", "
              "\"--gov_script\", \"/exp/config/gov_script.json\", "
              + ("\"--drain_live_only\", " if exp.get("drain_live_only") else "") +
              "\"--out\", \"/exp/client\"]",
              "    volumes:", f"      - \"{repo}:/app:ro\"", f"      - \"{rd}:/exp\"",
              "    environment: [PHD_IN_CONTAINER=1]",
              "    cpus: 1.0",
              "    networks: [consensusnet]",
              "    depends_on: [" + ", ".join(names) + "]",
              "networks:", "  consensusnet:", "    driver: bridge",
              "    internal: true"]
    return "\n".join(lines) + "\n"


def monitor(run_dir, project, done, t_start, timeout, fault_step):
    """Sample docker stats about every 5 s until the client finishes or the run times out."""
    with open(os.path.join(run_dir, "docker_stats.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ts", "container", "cpu_perc", "mem_usage", "net_io", "block_io"])
        while not os.path.exists(done) and time.time() - t_start < timeout:
            fault_step()
            st = sh(["docker", "stats", "--no-stream", "--format",
                     "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.NetIO}}|{{.BlockIO}}"])
            now = f"{time.time():.3f}"
            for line in st.stdout.splitlines():
                if line.startswith(project):
                    w.writerow([now] + line.split("|"))
            f.flush()
            for _ in range(10):          # short sleeps so faults start on time
                fault_step()
                if os.path.exists(done):
                    break
                time.sleep(0.5)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("config", help="experiment config JSON")
    ap.add_argument("--rep", type=int, default=1)
    args = ap.parse_args()
    with open(args.config) as f:
        exp = json.load(f)

    docker_ver = require_docker()
    ensure_image()
    with open(os.path.join(REPO, exp["dataset"], "manifest.json")) as f:
        n_tx = json.load(f)["n_submissions"]
    run_id = (f"{time.strftime('%Y%m%d-%H%M%S')}_{exp['mechanism']}_{exp['nodes']}n_"
              f"{n_tx}tx_r{args.rep}")
    run_dir = os.path.join(REPO, "results", run_id)
    os.makedirs(run_dir)                       # fails if it exists: never overwrite
    names = node_names(exp["nodes"])
    for n in names:
        os.makedirs(os.path.join(run_dir, "nodes", n))
    os.makedirs(os.path.join(run_dir, "client"))
    build_run(run_dir, exp["mechanism"], exp["nodes"], os.path.join(REPO, exp["dataset"]),
              exp.get("params", {}), exp["seed"], mode="docker",
              max_block_txs=exp.get("max_block_txs", 500),
              mempool_ttl=exp.get("mempool_ttl", 120))
    with open(os.path.join(run_dir, "experiment.json"), "w") as f:
        json.dump(dict(exp, rep=args.rep, run_id=run_id, image=IMAGE), f, indent=2)
    with open(os.path.join(run_dir, "host_snapshot_before.json"), "w") as f:
        json.dump(host_snapshot(), f, indent=2)
    compose = os.path.join(run_dir, "docker-compose.yml")
    with open(compose, "w") as f:
        f.write(compose_yaml(names, run_dir, exp))

    project = "phd" + run_id.split("_")[0].replace("-", "")
    base = ["docker", "compose", "-p", project, "-f", compose]
    print(f"[{run_id}] starting {exp['nodes']} nodes + client (Docker {docker_ver})")
    t_start = time.time()
    r = sh(base + ["up", "-d"])
    if r.returncode != 0:
        print(r.stdout, r.stderr)
        sys.exit("docker compose up failed")

    done = os.path.join(run_dir, "client", "client_done")
    started = os.path.join(run_dir, "client", "client_started")
    timeout = exp.get("timeout", 900)
    fault = exp.get("fault")
    fault_log = open(os.path.join(run_dir, "fault_events.csv"), "w", newline="")
    fw = csv.writer(fault_log)
    fw.writerow(["ts", "action", "target", "returncode", "detail"])
    fault_stage, t_client = 0, None
    net_name = f"{project}_consensusnet"

    def fault_step(force_end=False):
        """Apply the scheduled fault: crash (docker kill/start) or partition
        (docker network disconnect/connect). Times count from client start.
        A fault with "permanent": true is never undone (the node stays down).
        force_end=True undoes an active fault (used before shutdown)."""
        nonlocal fault_stage, t_client
        if not fault or fault_stage >= 2:
            return
        if t_client is None:
            if not os.path.exists(started):
                return
            with open(started) as sf:
                txt = sf.read().strip()
            if not txt:
                return      # the client is writing the marker right now: read it next tick
            t_client = float(txt)
        elapsed = time.time() - t_client
        targets = [f"{project}-{n}-1" for n in fault["targets"]]
        if fault_stage == 0 and elapsed >= fault["at"]:
            for c in targets:
                cmd = (["docker", "kill", c] if fault["type"] == "crash"
                       else ["docker", "network", "disconnect", net_name, c])
                r = sh(cmd)
                fw.writerow([f"{time.time():.6f}", f"{fault['type']}_start", c, r.returncode,
                             (r.stderr or r.stdout).strip()[:200]])
            fault_log.flush()
            fault_stage = 1
        elif fault_stage == 1 and fault.get("permanent"):
            return      # permanent crash (Approach C recovery runs): never restarted
        elif fault_stage == 1 and (force_end or elapsed >= fault["at"] + fault["duration"]):
            for c in targets:
                cmd = (["docker", "start", c] if fault["type"] == "crash"
                       else ["docker", "network", "connect", net_name, c])
                r = sh(cmd)
                fw.writerow([f"{time.time():.6f}", f"{fault['type']}_end", c, r.returncode,
                             (r.stderr or r.stdout).strip()[:200]])
            fault_log.flush()
            fault_stage = 2

    try:
        monitor(run_dir, project, done, t_start, timeout, fault_step)
    finally:  # always stop and remove containers, even if the runner is interrupted
        if fault_stage == 1:
            fault_step(force_end=True)
        fault_log.close()
        status = "completed" if os.path.exists(done) else "timeout"
        print(f"[{run_id}] client {status} after {time.time() - t_start:.0f} s; stopping")
        sh(base + ["stop", "-t", "30"])
        with open(os.path.join(run_dir, "compose.log"), "w", encoding="utf-8") as f:
            f.write(sh(base + ["logs", "--no-color", "--timestamps"]).stdout)
        sh(base + ["down"])
    with open(os.path.join(run_dir, "host_snapshot_after.json"), "w") as f:
        json.dump(host_snapshot(), f, indent=2)

    try:
        s = summarize(run_dir)
        brief = {k: s[k] for k in ("nodes", "valid_expected", "valid_final_on_all_nodes",
                                   "invalid_final_on_all_nodes", "tps_final",
                                   "consistent_final_prefix", "distinct_final_state_hashes")}
        brief["final_latency_median_s"] = s["final_latency_s"].get("median")
    except Exception as e:  # keep the raw data even if summarising fails
        s, brief = None, {"summary_error": repr(e)}
        status += "+summary_failed"
    index = os.path.join(REPO, "results", "run_index.csv")
    new = not os.path.exists(index)
    with open(index, "a", newline="") as f:
        w = csv.writer(f)
        if new:
            w.writerow(["run_id", "mechanism", "nodes", "tx", "rep", "status", "tps_final",
                        "final_latency_median_s", "valid_final", "valid_expected",
                        "consistent", "config"])
        w.writerow([run_id, exp["mechanism"], exp["nodes"], n_tx, args.rep, status,
                    brief.get("tps_final"), brief.get("final_latency_median_s"),
                    brief.get("valid_final_on_all_nodes"), brief.get("valid_expected"),
                    brief.get("consistent_final_prefix"), args.config])
    print(json.dumps(brief, indent=2))
    print("results in:", run_dir)
    if status != "completed":
        sys.exit(2)  # lets the batch runner record the run as failed


if __name__ == "__main__":
    main()
