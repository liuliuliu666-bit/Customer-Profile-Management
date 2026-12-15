# 以管理员 PowerShell 运行。示例：.\install-address-evidence-worker-nssm.ps1 `
#   -Workspace D:\bond -Python D:\bond\.venv\Scripts\python.exe
param(
    [string]$ServiceName = "BondAddressEvidenceWorker",
    [Parameter(Mandatory = $true)][string]$Workspace,
    [Parameter(Mandatory = $true)][string]$Python,
    [string]$DataRoot = "",
    [switch]$Acceptance
)

$ErrorActionPreference = "Stop"
$Workspace = (Resolve-Path -LiteralPath $Workspace).Path
$Python = (Resolve-Path -LiteralPath $Python).Path
if (-not $DataRoot) { $DataRoot = Join-Path $Workspace ".local" }
New-Item -ItemType Directory -Force $DataRoot | Out-Null
$DataRoot = (Resolve-Path -LiteralPath $DataRoot).Path
$profileDir = Join-Path $DataRoot "browser-profile"
$tempDir = Join-Path $DataRoot "browser-temp"
New-Item -ItemType Directory -Force $profileDir, $tempDir | Out-Null
$nssm = (Get-Command nssm.exe -ErrorAction Stop).Source
$logDir = Join-Path $Workspace ".local\logs"
New-Item -ItemType Directory -Force $logDir | Out-Null
$args = '-B -u -m backend.app.workers.address_evidence_worker'
if ($Acceptance) { $args += ' --acceptance' }

& $nssm stop $ServiceName 2>$null
& $nssm remove $ServiceName confirm 2>$null
& $nssm install $ServiceName $Python
& $nssm set $ServiceName AppDirectory $Workspace
& $nssm set $ServiceName AppParameters $args
& $nssm set $ServiceName AppEnvironmentExtra "BOND_EVIDENCE_WORKER_MODE=subprocess" `
  "BOND_BROWSER_DEBUG_PORT=9223" "BOND_BROWSER_HEADLESS=0" `
  ("BOND_LOCAL_ROOT=" + $DataRoot) ("BOND_BROWSER_PROFILE=" + $profileDir) `
  ("BOND_BROWSER_TEMP=" + $tempDir) "BOND_STORAGE_LIMIT_GB=100"
& $nssm set $ServiceName AppStdout (Join-Path $logDir "address-evidence-worker.log")
& $nssm set $ServiceName AppStderr (Join-Path $logDir "address-evidence-worker.log")
& $nssm set $ServiceName AppRotateFiles 1
& $nssm set $ServiceName AppRotateOnline 1
& $nssm set $ServiceName AppRestartDelay 3000
& $nssm set $ServiceName AppExit Default Restart
& $nssm set $ServiceName Start SERVICE_AUTO_START
& $nssm start $ServiceName
