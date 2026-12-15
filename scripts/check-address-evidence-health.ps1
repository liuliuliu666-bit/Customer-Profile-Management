# 返回 0 表示 Worker 与账号/档案 API 均可访问；用于 NSSM 监控或部署探针。
param(
    [string]$BaseUrl = "http://127.0.0.1:8871",
    [string]$Username = "",
    [string]$Password = ""
)

$ErrorActionPreference = "Stop"
$health = Invoke-RestMethod -Uri "$BaseUrl/api/address-evidence/health" -TimeoutSec 5
if (-not $health.healthy) {
    $health | ConvertTo-Json -Compress
    exit 1
}
$null = Invoke-WebRequest -Uri "$BaseUrl/api/auth/me" -TimeoutSec 5 -SkipHttpErrorCheck
if ($Username -and $Password) {
    $session = New-Object Microsoft.PowerShell.Commands.WebRequestSession
    $csrf = Invoke-RestMethod -Uri "$BaseUrl/api/auth/csrf" -WebSession $session -TimeoutSec 5
    $body = @{ username = $Username; password = $Password } | ConvertTo-Json
    $login = Invoke-WebRequest -Method Post -Uri "$BaseUrl/api/auth/login" -WebSession $session `
        -ContentType "application/json" -Headers @{ "X-CSRF-Token" = $csrf.csrf_token } -Body $body -TimeoutSec 5
    if ($login.StatusCode -ne 200) { exit 1 }
}
$health | ConvertTo-Json -Compress
