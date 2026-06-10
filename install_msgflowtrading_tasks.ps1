# install_msgflowtrading_tasks.ps1
# 创建多个任务计划，组合实现全天固定间隔轮询
# 当前配置：mf_a(00s) + mf_b(30s) = 每 30s 一次
# 将来改为 20s：mf_a(00s) + mf_b(20s) + mf_c(40s)，改 $REFRESH_INTERVAL 即可
#
# 管理员 PowerShell 执行：
#   powershell -ExecutionPolicy Bypass -File "D:\msgflow\msgflowtrading\install_msgflowtrading_tasks.ps1"

$ErrorActionPreference = "Stop"
$BASE_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
$SCRIPT = Join-Path $BASE_DIR "msgflowtrading.ps1"

# ========== 可配置参数 ==========
$REFRESH_INTERVAL = 30

# ========== 清理旧任务 ==========
Get-ScheduledTask -TaskName "mf_*" -ErrorAction SilentlyContinue |
    Where-Object { $_.TaskName -match '^mf_\d{2}$' } |
    Unregister-ScheduledTask -Confirm:$false
Get-ScheduledTask -TaskName "msgflowtrading" -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false
Write-Host "Cleaned old tasks"

# ========== 计算错位的触发时间（秒） ==========
$slotsPerMinute = [Math]::Floor(60 / $REFRESH_INTERVAL)
Write-Host "Slots per minute: $slotsPerMinute (interval=${REFRESH_INTERVAL}s)"

# ========== 注册任务 ==========
$idx = 0
while ($idx -lt $slotsPerMinute) {
    $idx++
    $offsetSec = ($idx - 1) * $REFRESH_INTERVAL
    $at = (Get-Date "2026-05-25T00:00:00").AddSeconds($offsetSec)
    $taskName = "mf_" + [string]::Format("{0:D2}", $idx)

    $arg = "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$SCRIPT`" -Interval $REFRESH_INTERVAL"
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 20)
    $trigger = New-ScheduledTaskTrigger -Once -At $at -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration (New-TimeSpan -Days 9999)

    Register-ScheduledTask -TaskName $taskName -Trigger $trigger -Action $action -Settings $settings -Force
    Write-Host "  Created: $taskName trigger=$($at.ToString('HH:mm:ss')) refresh=${REFRESH_INTERVAL}s"
}

# ========== 验证 ==========
Write-Host ""
Write-Host "=== Created Tasks ==="
Get-ScheduledTask | Where-Object { $_.TaskName -like "mf_*" } | ForEach-Object {
    $info = $_ | Get-ScheduledTaskInfo
    Write-Host "$($_.TaskName): $($_.State) | NextRun=$($info.NextRunTime)"
}
