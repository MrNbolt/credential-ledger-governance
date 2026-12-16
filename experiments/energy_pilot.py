"""E2 energy pilot (D15): whole-laptop power from the battery, on battery power only.

Usage (laptop UNPLUGGED, Docker running, background apps closed via session_prep):
    python -m experiments.energy_pilot

Phases (about 20 minutes):
    idle_1  300 s   nothing running (baseline)
    pow     P1_pow_4n rep 101       (one Docker run, about 3 min)
    idle_2  120 s
    hybrid  P1_hybrid_4n reps 101-103 (three runs back to back, about 4 min)
    idle_3  120 s

Every 5 s it samples Windows' battery sensors (WMI root/wmi BatteryStatus):
DischargeRate (mW) and RemainingCapacity (mWh), with Win32_Battery's percentage as
a fallback. Output: results/energy/<timestamp>/samples.csv and summary.json with
mean discharge power per phase, the power above idle, and the energy above idle for
each workload phase (power above idle x phase duration).

This is a MEASUREMENT of whole-laptop power (screen, Docker VM, background, etc.),
so only the difference from idle is attributed to the workload, and even that
includes the Docker VM's overhead. Rep numbers 101+ keep these runs apart from
the experiment batches.
"""
import csv
import json
import os
import statistics
import subprocess
import sys
import threading
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PS_SAMPLE = (
    "$b = Get-CimInstance -Namespace root/wmi -ClassName BatteryStatus -ErrorAction SilentlyContinue | "
    "Select-Object -First 1; $w = Get-CimInstance Win32_Battery | Select-Object -First 1; "
    "'{0};{1};{2};{3}' -f $b.DischargeRate, $b.RemainingCapacity, $b.PowerOnline, "
    "$w.EstimatedChargeRemaining")


def sample():
    out = subprocess.run(["powershell", "-NoProfile", "-Command", PS_SAMPLE],
                         capture_output=True, text=True).stdout.strip()
    parts = (out.split(";") + ["", "", "", ""])[:4]
    num = lambda x: float(x) if x.replace(".", "", 1).isdigit() else None   # noqa: E731
    return {"discharge_mw": num(parts[0]), "remaining_mwh": num(parts[1]),
            "power_online": parts[2], "percent": num(parts[3])}


class Sampler(threading.Thread):
    def __init__(self, path):
        super().__init__(daemon=True)
        self.path, self.phase, self.stop_flag = path, "start", False

    def run(self):
        with open(self.path, "w", newline="") as f:
            w = csv.writer(f)
            w.writerow(["ts", "phase", "discharge_mw", "remaining_mwh", "power_online", "percent"])
            while not self.stop_flag:
                t0 = time.time()
                s = sample()
                w.writerow([f"{t0:.1f}", self.phase, s["discharge_mw"], s["remaining_mwh"],
                            s["power_online"], s["percent"]])
                f.flush()
                time.sleep(max(0.0, 5 - (time.time() - t0)))


def main():
    first = sample()
    print("Battery check:", first)
    if str(first["power_online"]).lower() == "true":
        print("The laptop is on mains power. Unplug it and run again (E2 needs battery power).")
        sys.exit(1)
    if first["discharge_mw"] is None:
        print("WARNING: DischargeRate is not available; only the coarse percentage will be logged.")
    out = os.path.join(REPO, "results", "energy", time.strftime("%Y%m%d-%H%M%S"))
    os.makedirs(out, exist_ok=True)
    smp = Sampler(os.path.join(out, "samples.csv"))
    smp.start()
    phases = []

    def phase(name, action):
        smp.phase = name
        t0 = time.time()
        print(f"[{time.strftime('%H:%M:%S')}] phase {name} ...", flush=True)
        action()
        phases.append({"phase": name, "start": t0, "end": time.time()})

    def run_cfg(cfg, reps):
        def go():
            for rep in reps:
                subprocess.run([sys.executable, "-m", "experiments.run", cfg, "--rep", str(rep)],
                               cwd=REPO, capture_output=True, text=True)
        return go

    phase("idle_1", lambda: time.sleep(300))
    phase("pow", run_cfg("experiments/configs/batch1/P1_pow_4n.json", [101]))
    phase("idle_2", lambda: time.sleep(120))
    phase("hybrid", run_cfg("experiments/configs/batch1/P1_hybrid_4n.json", [101, 102, 103]))
    phase("idle_3", lambda: time.sleep(120))
    smp.stop_flag = True
    smp.join(timeout=15)

    rows = list(csv.DictReader(open(os.path.join(out, "samples.csv"))))
    summary = {"phases": [], "note": "whole-laptop battery discharge; workload = phase minus idle"}
    by = {}
    for p in phases:
        vals = [float(r["discharge_mw"]) for r in rows
                if r["phase"] == p["phase"] and r["discharge_mw"] not in ("", "None")]
        by[p["phase"]] = statistics.fmean(vals) / 1000 if vals else None
        summary["phases"].append(dict(p, duration_s=p["end"] - p["start"], samples=len(vals),
                                      mean_power_w=by[p["phase"]]))
    idle = [by[k] for k in ("idle_1", "idle_2", "idle_3") if by.get(k) is not None]
    summary["idle_mean_w"] = statistics.fmean(idle) if idle else None
    for p in summary["phases"]:
        if p["phase"] in ("pow", "hybrid") and p["mean_power_w"] is not None and idle:
            p["power_above_idle_w"] = p["mean_power_w"] - summary["idle_mean_w"]
            p["energy_above_idle_j"] = p["power_above_idle_w"] * p["duration_s"]
    with open(os.path.join(out, "summary.json"), "w") as f:
        json.dump(summary, f, indent=2)
    print(json.dumps(summary, indent=2))
    print("Plug the laptop back in. Results in", out)


if __name__ == "__main__":
    main()
