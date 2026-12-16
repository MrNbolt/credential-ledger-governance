"""Unattended batch runner (Windows host, standard library only).

Usage:  python -m experiments.batch experiments\\configs\\batch1\\plan.json

- runs every (config, rep) entry of the plan in a seeded random order;
- each run is a separate `python -m experiments.run` process, so one failure
  cannot stop the batch; failures are recorded, never hidden;
- progress is written to results\\batches\\<plan name>\\progress.csv after every
  run; re-starting the same command RESUMES (completed entries are skipped);
- stops early if free disk space drops below `min_free_gb`.
"""
import csv
import json
import os
import random
import shutil
import subprocess
import sys
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def sh(cmd, timeout=180):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout).stdout.strip()
    except Exception as e:  # noqa: BLE001 - recorded, never fatal
        return f"ERROR {e!r}"


def idle_baseline(out_dir, label):
    """60 s of host CPU utilisation with no experiment running (Windows counter)."""
    txt = sh(["powershell", "-NoProfile", "-Command",
              "Get-Counter '\\Processor(_Total)\\% Processor Time' -SampleInterval 1 "
              "-MaxSamples 60 | ForEach-Object { $_.CounterSamples[0].CookedValue }"])
    vals = []
    for ln in txt.splitlines():
        try:
            vals.append(float(ln.strip().replace(",", ".")))
        except ValueError:
            pass
    rec = {"label": label, "time": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "host_cpu_percent_samples": vals,
           "host_cpu_percent_mean": sum(vals) / len(vals) if vals else None,
           "docker_ncpu_mem": sh(["docker", "info", "--format", "{{.NCPU}} {{.MemTotal}}"]),
           "raw_if_unparsed": txt if not vals else ""}
    with open(os.path.join(out_dir, f"idle_baseline_{label}.json"), "w") as f:
        json.dump(rec, f, indent=2)
    print(f"idle baseline ({label}): mean host CPU "
          f"{rec['host_cpu_percent_mean'] if vals else 'n/a'} %, docker NCPU/mem {rec['docker_ncpu_mem']}")


def clean_leftovers(out_dir):
    """Remove containers left by an aborted earlier run so they cannot load the host."""
    names = [n for n in sh(["docker", "ps", "-a", "--filter", "name=phd2",
                            "--format", "{{.Names}}"]).splitlines() if n.startswith("phd2")]
    if names:
        sh(["docker", "rm", "-f"] + names)
        with open(os.path.join(out_dir, "cleanup.log"), "a") as f:
            f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} removed leftovers: {names}\n")
        print("   removed leftover containers:", len(names))


def main():
    plan_path = sys.argv[1]
    with open(plan_path) as f:
        plan = json.load(f)
    entries = [(e["config"], e["rep"]) for e in plan["runs"]]
    random.Random(plan.get("order_seed", 1)).shuffle(entries)
    out_dir = os.path.join(REPO, "results", "batches", plan["name"])
    os.makedirs(out_dir, exist_ok=True)
    progress = os.path.join(out_dir, "progress.csv")
    done = set()
    if os.path.exists(progress):
        with open(progress, newline="") as f:
            for r in csv.DictReader(f):
                if r["status"] == "ok":
                    done.add((r["config"], int(r["rep"])))
    new_file = not os.path.exists(progress)
    t_batch = time.time()
    with open(progress, "a", newline="") as f:
        w = csv.writer(f)
        if new_file:
            w.writerow(["started", "finished", "config", "rep", "status", "returncode",
                        "seconds", "results_line"])
        todo = [e for e in entries if e not in done]
        idle_baseline(out_dir, "start_" + time.strftime("%Y%m%d-%H%M%S"))
        print(f"Batch {plan['name']}: {len(entries)} runs, {len(done)} already done, "
              f"{len(todo)} to go")
        for i, (cfg, rep) in enumerate(todo, 1):
            free_gb = shutil.disk_usage(REPO).free / 2 ** 30
            if free_gb < plan.get("min_free_gb", 10):
                print(f"STOP: only {free_gb:.1f} GB free")
                break
            clean_leftovers(out_dir)
            t0 = time.time()
            print(f"[{i}/{len(todo)}] {cfg} rep {rep}  (elapsed {(t0 - t_batch) / 60:.0f} min)",
                  flush=True)
            try:
                r = subprocess.run([sys.executable, "-m", "experiments.run", cfg, "--rep", str(rep)],
                                   cwd=REPO, capture_output=True, text=True, timeout=1500)
            except subprocess.TimeoutExpired as e:  # runner itself hung: record and move on
                dec = lambda b: b.decode(errors="replace") if isinstance(b, bytes) else (b or "")
                r = subprocess.CompletedProcess(e.cmd, -9, dec(e.stdout),
                                                dec(e.stderr) + "\nRUNNER HUNG: killed after 1500 s")
            last = [ln for ln in r.stdout.splitlines() if ln.startswith("results in:")]
            status = "ok" if r.returncode == 0 else "failed"
            with open(os.path.join(out_dir, "runner_output.log"), "a", encoding="utf-8") as lg:
                lg.write(f"\n===== {cfg} rep {rep} rc={r.returncode} =====\n{r.stdout}\n{r.stderr}\n")
            w.writerow([f"{t0:.0f}", f"{time.time():.0f}", cfg, rep, status, r.returncode,
                        f"{time.time() - t0:.0f}", last[0] if last else ""])
            f.flush()
            if status != "ok":
                print("   FAILED (recorded); continuing. See runner_output.log")
    clean_leftovers(out_dir)
    idle_baseline(out_dir, "end_" + time.strftime("%Y%m%d-%H%M%S"))
    print(f"Batch finished in {(time.time() - t_batch) / 60:.0f} min. Progress: {progress}")


if __name__ == "__main__":
    main()
