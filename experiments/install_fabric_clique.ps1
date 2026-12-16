# Installs the software for the measured Fabric / Clique comparison (Journal paper 2, item 26).
# Approved by the researcher on 2026-12-15 (RESEARCH_DECISIONS D34).
# Everything runs as Docker images; nothing is installed on Windows itself.
#   powershell -ExecutionPolicy Bypass -File C:\Users\naufi\phd-consensus-research\experiments\install_fabric_clique.ps1
# Do not run while a J2 batch is running (downloads would disturb the timing).
$ErrorActionPreference = "Stop"
$Repo = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
if (-not (Test-Path (Join-Path $Repo "experiments\batch.py"))) { $Repo = "C:\Users\naufi\phd-consensus-research" }
Set-Location $Repo
docker info --format "{{.ServerVersion}}" | Out-Null
if ($LASTEXITCODE -ne 0) { Write-Host "STOP: Docker Desktop is not running." -ForegroundColor Red; exit 1 }

# Hyperledger Fabric 2.5 LTS (peer, orderer, CLI tools incl. configtxgen/osnadmin, chaincode
# build image, base OS image) and Fabric CA 1.5. Geth v1.13.15: the last release that can seal
# Clique blocks (v1.14.0 removed Clique signing).
$images = @(
  "hyperledger/fabric-peer:2.5",
  "hyperledger/fabric-orderer:2.5",
  "hyperledger/fabric-tools:2.5",
  "hyperledger/fabric-ccenv:2.5",
  "hyperledger/fabric-baseos:2.5",
  "hyperledger/fabric-ca:1.5",
  "ethereum/client-go:v1.13.15"
)
foreach ($i in $images) {
  Write-Host "pulling $i" -ForegroundColor Cyan
  docker pull $i
  if ($LASTEXITCODE -ne 0) { Write-Host "STOP: could not pull $i" -ForegroundColor Red; exit 1 }
}

# record exactly what was installed (git-ignored results folder, so the code tree stays clean)
$out = "results\fabric_clique_install"
New-Item -ItemType Directory -Force -Path $out | Out-Null
$log = Join-Path $out "installed_versions.txt"
"installed $(Get-Date -Format s)" | Set-Content $log
foreach ($i in $images) {
  $d = docker image inspect $i --format "{{index .RepoDigests 0}}  {{.Size}} bytes  created {{.Created}}"
  "$i  $d" | Add-Content $log
}
"--- peer version" | Add-Content $log
docker run --rm hyperledger/fabric-tools:2.5 peer version | Add-Content $log
"--- orderer version" | Add-Content $log
docker run --rm hyperledger/fabric-orderer:2.5 orderer version | Add-Content $log
"--- geth version" | Add-Content $log
docker run --rm ethereum/client-go:v1.13.15 version | Add-Content $log
Get-Content $log
Write-Host "`nDone. Versions recorded in $log" -ForegroundColor Green
