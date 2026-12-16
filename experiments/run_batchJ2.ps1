# Batch J2 (Journal paper 2 revision): runs the Docker experiments of EXPERIMENT_LOG D-018.
#
# Run from ANY folder in PowerShell (the script moves into the project folder itself):
#   powershell -ExecutionPolicy Bypass -File C:\Users\naufi\phd-consensus-research\experiments\run_batchJ2.ps1 all
# or one plan at a time: smoke | core | net | scale
#
# "all" runs smoke, checks that all 3 smoke runs are ok, then core, net and scale.
# Every plan is resumable: running the same command again skips completed runs.
# Refuses to start on battery or with uncommitted changes (every J2 run must come from
# one commit). While it runs, it asks Windows not to sleep; the request ends with the script
# (no power setting is changed).
param([Parameter(Mandatory=$true)][ValidateSet("all","smoke","core","net","scale")][string]$Plan)
$ErrorActionPreference = "Stop"

# 1. move into the project folder (the folder that contains this script's "experiments" folder)
$Repo = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
if (-not (Test-Path (Join-Path $Repo "experiments\batch.py"))) { $Repo = "C:\Users\naufi\phd-consensus-research" }
Set-Location $Repo
Write-Host "Project folder: $Repo"

# 2. checks: mains power, committed code, Docker running
function Test-Mains {
    $bat = Get-CimInstance Win32_Battery
    return (-not $bat) -or ($bat.BatteryStatus -eq 2)
}
if (-not (Test-Mains)) {
    Write-Host "STOP: the laptop is on battery. Plug in and use the Balanced power plan." -ForegroundColor Red
    exit 1
}
$dirty = git status --porcelain
if ($dirty) {
    Write-Host "STOP: uncommitted changes. Run:  git add -A ; git commit -m `"Batch J2`"" -ForegroundColor Red
    $dirty | Select-Object -First 15
    exit 1
}
docker info --format "{{.NCPU}} cpus, {{.MemTotal}} bytes" | Out-Host
if ($LASTEXITCODE -ne 0) { Write-Host "STOP: Docker Desktop is not running." -ForegroundColor Red; exit 1 }
Write-Host "Commit: $(git rev-parse --short HEAD)   $(powercfg /getactivescheme)"

# 3. keep the PC awake while this script runs (ES_CONTINUOUS | ES_SYSTEM_REQUIRED)
Add-Type -Namespace J2 -Name Power -MemberDefinition '[DllImport("kernel32.dll")] public static extern uint SetThreadExecutionState(uint esFlags);'
[void][J2.Power]::SetThreadExecutionState([uint32]"0x80000001")

function Invoke-Plan($name) {
    if (-not (Test-Mains)) {
        Write-Host "STOP before plan '$name': the laptop went on battery. Plug in and run the same command again (it resumes)." -ForegroundColor Red
        exit 1
    }
    $t0 = Get-Date
    Write-Host "`n=== plan $name started $($t0.ToString('HH:mm')) ===" -ForegroundColor Cyan
    python -m experiments.batch "experiments\configs\batchJ2\plan_$name.json"
    $prog = "results\batches\batchJ2_$name\progress.csv"
    $rows = @(Import-Csv $prog)
    $bad = @($rows | Where-Object { $_.status -ne "ok" })
    $mins = [math]::Round(((Get-Date) - $t0).TotalMinutes)
    Write-Host "=== plan $name finished: $($rows.Count) runs, $($bad.Count) not ok, $mins min ===" -ForegroundColor Cyan
    return $bad.Count
}

try {
    if ($Plan -eq "all") {
        if ((Invoke-Plan "smoke") -gt 0) {
            Write-Host "STOP: a smoke run failed. Check results\batches\batchJ2_smoke\progress.csv." -ForegroundColor Red
            exit 1
        }
        foreach ($p in "core", "net", "scale") { [void](Invoke-Plan $p) }
        Write-Host "`nAll J2 plans done. Next: python -m analysis.j2_analysis core|net|scale" -ForegroundColor Green
    } else {
        [void](Invoke-Plan $Plan)
    }
} finally {
    [void][J2.Power]::SetThreadExecutionState([uint32]"0x80000000")   # back to normal
}
