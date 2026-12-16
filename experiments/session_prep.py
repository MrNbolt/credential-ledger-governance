"""Session preparation (Windows): controlled background state before a batch.

Usage:  python -m experiments.session_prep

1. shows power source (warns if on battery) and the active power plan;
2. lists running background applications from APP_LIST and asks, one by one,
   whether to close each. Nothing is closed without your 'y'. Closing uses
   `taskkill /IM <name>` (a normal close request); save your work first;
3. records what was running, what you closed and what stayed open in
   results/sessions/<timestamp>_prep.json, so every batch has a documented
   background state.
"""
import json
import os
import subprocess
import time

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_LIST = ["chrome.exe", "msedge.exe", "firefox.exe", "steam.exe", "steamwebhelper.exe",
            "ollama.exe", "ollama app.exe", "FxSound.exe", "Discord.exe", "Spotify.exe",
            "Teams.exe", "OneDrive.exe", "obs64.exe", "Resolve.exe", "EpicGamesLauncher.exe"]


def ps(cmd):
    return subprocess.run(["powershell", "-NoProfile", "-Command", cmd],
                          capture_output=True, text=True).stdout.strip()


def running(name):
    out = subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}", "/NH"],
                         capture_output=True, text=True).stdout
    return name.lower() in out.lower()


def main():
    rec = {"time": time.strftime("%Y-%m-%dT%H:%M:%S")}
    rec["battery"] = ps("Get-CimInstance Win32_Battery | Select-Object "
                        "EstimatedChargeRemaining,BatteryStatus | ConvertTo-Json")
    rec["power_plan"] = ps("powercfg /getactivescheme")
    print("Battery:", rec["battery"].replace("\n", " "))
    print("Power plan:", rec["power_plan"])
    if '"BatteryStatus":  1' in rec["battery"]:
        print("WARNING: the laptop seems to be on battery. Plug in for performance batches.")
    found = [a for a in APP_LIST if running(a)]
    rec["found"], rec["closed"], rec["left_open"] = found, [], []
    print("\nBackground apps running:", ", ".join(found) or "none from the list")
    for app in found:
        ans = input(f"Close {app}? [y/N] ").strip().lower()
        if ans == "y":
            subprocess.run(["taskkill", "/IM", app], capture_output=True)
            time.sleep(1)
            if running(app):
                ans2 = input(f"  {app} is still running. Force close (unsaved work is lost)? [y/N] ")
                if ans2.strip().lower() == "y":
                    subprocess.run(["taskkill", "/F", "/IM", app], capture_output=True)
            (rec["closed"] if not running(app) else rec["left_open"]).append(app)
        else:
            rec["left_open"].append(app)
    rec["top_processes_after"] = ps(
        "Get-Process | Sort-Object WorkingSet64 -Descending | Select-Object -First 15 "
        "Name,@{n='MemMB';e={[math]::Round($_.WorkingSet64/1MB)}} | ConvertTo-Json")
    os.makedirs(os.path.join(REPO, "results", "sessions"), exist_ok=True)
    path = os.path.join(REPO, "results", "sessions", time.strftime("%Y%m%d-%H%M%S") + "_prep.json")
    with open(path, "w") as f:
        json.dump(rec, f, indent=2)
    print("\nClosed:", rec["closed"], "\nLeft open:", rec["left_open"], "\nRecorded in", path)


if __name__ == "__main__":
    main()
