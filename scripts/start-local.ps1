# 供非沙箱 PowerShell 启动本地识别；端口占用检查由 Node 启动器统一完成。
param([switch]$Acceptance)
$root = Split-Path $PSScriptRoot -Parent
$argsList = @("scripts/local-recognition.mjs")
if ($Acceptance) { $argsList += "--acceptance" }
Set-Location $root
& node @argsList
exit $LASTEXITCODE
