param([int]$Port = 8770)

$ErrorActionPreference = 'Stop'
& (Join-Path $PSScriptRoot 'scripts/start-workbench.ps1') -Port $Port
exit $LASTEXITCODE
