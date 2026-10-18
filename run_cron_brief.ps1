# run_cron_brief.ps1
# 一次性手动触发 盘前早知道 + 智库聚合
# 用法(管理员 PowerShell):
#   powershell -ExecutionPolicy Bypass -File "E:\msgflow\msgflowtrading\run_cron_brief.ps1"
# 或直接在 PowerShell 里: & "E:\msgflow\msgflowtrading\run_cron_brief.ps1"

$ErrorActionPreference = "Stop"
$envFile = "E:\msgflow\msgFlowWeb\.env.production"
$baseUrl = "https://www.msgflow.vip"

# --- 从 .env.production 读 CRON_SECRET (不进 transcript 之外) ---
$line = Get-Content $envFile | Select-String -Pattern "^CRON_SECRET="
if (-not $line) {
    Write-Error "CRON_SECRET not found in $envFile"
    exit 1
}
$secret = $line.ToString().Split("=", 2)[1].Trim().Trim('"')
if (-not $secret) {
    Write-Error "CRON_SECRET is empty in $envFile"
    exit 1
}
$env:CRON = $secret
Write-Host "[ok] secret loaded: $($secret.Length) chars"
Write-Host ""

# --- 1. 盘前早知道 ---
Write-Host "=== 1/2 盘前早知道 (force=true) ===" -ForegroundColor Cyan
$ts = Get-Date -Format "HH:mm:ss"
Write-Host "  start: $ts"
try {
    $resp = curl.exe -sS --max-time 200 -X GET "$baseUrl/api/cron/brief" `
        -H "Authorization: Bearer $env:CRON" `
        -H "Content-Type: application/json" `
        -w "`n[HTTP %{http_code} | %{time_total}s]"
    Write-Host $resp
} catch {
    Write-Warning "brief failed: $_"
}
Write-Host ""

# --- 2. 智库聚合 ---
Write-Host "=== 2/2 智库聚合 (force=true, map-reduce) ===" -ForegroundColor Cyan
$ts = Get-Date -Format "HH:mm:ss"
Write-Host "  start: $ts"
try {
    $resp = curl.exe -sS --max-time 320 -X GET "$baseUrl/api/cron/research-digest" `
        -H "Authorization: Bearer $env:CRON" `
        -H "Content-Type: application/json" `
        -w "`n[HTTP %{http_code} | %{time_total}s]"
    Write-Host $resp
} catch {
    Write-Warning "research-digest failed: $_"
}
Write-Host ""

Write-Host "=== done ===" -ForegroundColor Green
