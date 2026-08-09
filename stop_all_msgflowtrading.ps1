# stop_all_msgflowtrading.ps1
# 停止所有 msgflowtrading 相关：Task Scheduler 任务 + Python 进程 + 全局 mutex
# 用于手动干预或通过 webchat "停止所有任务" 命令触发

$ErrorActionPreference = "SilentlyContinue"
$BASE_DIR = "D:\openclaw\msgflowtrading"
$MUTEX_NAME = "Global\msgflowtrading_singleton"

function Write-Log {
    param([string]$Message)
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    Write-Host "$ts $Message"
}

Write-Log "=== Stopping all msgflowtrading tasks ==="

# 1. 删除 Task Scheduler 任务
$mftasks = Get-ScheduledTask | Where-Object { $_.TaskName -like "mf_*" }
if ($mftasks) {
    $mftasks | Unregister-ScheduledTask -Confirm:$false
    Write-Log "Deleted $($mftasks.Count) Task Scheduler tasks: $($mftasks.TaskName -join ', ')"
} else {
    Write-Log "No Task Scheduler tasks found (mf_*)"
}

# 2. 杀掉残留的 msgflowtrading Python 进程
$procs = Get-Process | Where-Object {
    $_.ProcessName -like "python*" -and
    $_.CommandLine -match "msgflowtrading|ocr_queue_consumer"
} -ErrorAction SilentlyContinue

if ($procs) {
    foreach ($p in $procs) {
        Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue
        Write-Log "Killed PID=$($p.Id)"
    }
} else {
    Write-Log "No running msgflowtrading processes found"
}

# 3. 尝试释放 Global mutex（如果存在 abandoned mutex，手动创建再立刻释放）
try {
    $mutex = New-Object System.Threading.Mutex($false, $MUTEX_NAME)
    $mutex.Dispose()
    Write-Log "Mutex released: $MUTEX_NAME"
} catch {
    Write-Log "Mutex cleanup skipped (not found or already free)"
}

Write-Log "=== All stopped ==="
exit 0