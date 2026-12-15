param([int]$Port = 8770)

# 从仓库根目录启动独立受理，保留原来的工作台数据目录。
$ErrorActionPreference = 'Stop'
$workspace = Split-Path -Parent $PSScriptRoot
$candidates = @(
    $env:BOND_INTAKE_PYTHON
    (Join-Path $workspace '.venv\Scripts\python.exe')
    (Join-Path $workspace '..\bond-web\.venv\Scripts\python.exe')
)
$intakePython = $candidates | Where-Object { $_ -and (Test-Path -LiteralPath $_ -PathType Leaf) } | Select-Object -First 1
if (-not $intakePython) {
    $pythonCommand = Get-Command python -ErrorAction SilentlyContinue
    if (-not $pythonCommand) { throw '请安装 Python 3.10 和 backend/requirements.txt 中的识别依赖。' }
    $intakePython = $pythonCommand.Source
}
Push-Location -LiteralPath $workspace
try {
    & $intakePython -B -m backend.app.workbench --port $Port
    $status = $LASTEXITCODE
} finally {
    Pop-Location
}
exit $status
