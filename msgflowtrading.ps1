# msgflowtrading.ps1
# 鍏ㄥぉ杞锛岀敱 Task Scheduler 瑙﹀彂鏃舵満椹卞姩锛坢f_a :00 / mf_b :30 / mf_c :40 绛夛級
# 閫氳繃 -Interval 鍙傛暟鎸囧畾瀹為檯鍒锋柊闂撮殧锛堢锛夛紝榛樿 30
param(
    [int]$IntervalOverride = 0,
    [int]$Interval = 30     # 鍏ㄥ眬鍒锋柊闂撮殧锛岄€氳繃 Task Scheduler 鍙傛暟浼犲叆
)

$ErrorActionPreference = "SilentlyContinue"
$BASE_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
$LOG_DIR  = Join-Path $BASE_DIR "logs"
$LOG_FILE  = Join-Path $LOG_DIR ("msgflowtrading_" + (Get-Date -Format "yyyy-MM-dd") + ".log")

function Write-Log {
    param([string]$Message)
    $ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    $line = "$ts $Message"
    Write-Host $line
    if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR -Force | Out-Null }
    [System.IO.File]::AppendAllText($LOG_FILE, "$line`n", [System.Text.Encoding]::UTF8)
}

# --- Manual test mode: run once and exit ---
if ($IntervalOverride -gt 0) {
    Write-Log "=== start override interval=${IntervalOverride}s ==="
    $pythonExe = "D:\Python\Python313\python.exe"
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $pythonExe
    $psi.Arguments = "`"$BASE_DIR\msgflowtrading.py`" $IntervalOverride"
    $psi.WorkingDirectory = $BASE_DIR
    $psi.UseShellExecute = $false
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.CreateNoWindow = $true
    $proc = [System.Diagnostics.Process]::Start($psi)
    $proc.WaitForExit(900000)
    $exitCode = $proc.ExitCode
    Write-Log "EXEC done: exit=$exitCode"
    Write-Log "=== end ===`n"
    exit $exitCode
}

# --- Mutex: only one batch at a time (mf_a / mf_b / mf_c 鍏辩敤鍚屼竴鎶婇攣) ---
$mutexName = "Global\msgflowtrading_singleton"
try {
    $mutex = New-Object System.Threading.Mutex($false, $mutexName)
    $acquired = $mutex.WaitOne(0)
} catch {
    Write-Log "Mutex error: $_"
    exit 0
}
if (-not $acquired) {
    Write-Log "Another instance running, exiting"
    exit 0
}

# --- Run batch ---
Write-Log "=== start (interval=${Interval}s) ==="
$pythonExe = "D:\Python\Python313\python.exe"
$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $pythonExe
$psi.Arguments = "`"$BASE_DIR\msgflowtrading.py`" $Interval"
$psi.WorkingDirectory = $BASE_DIR
$psi.UseShellExecute = $false
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.CreateNoWindow = $true
$proc = [System.Diagnostics.Process]::Start($psi)

$exitCode = 0
# 鍗曚釜 batch 瓒呮椂涓婇檺 120 绉掞紙2鍒嗛挓锛屾甯?batch ~5s 璺戝畬锛屼笉浼氳Е鍙戯級
$exited = $proc.WaitForExit(900000)
if ($exited) {
    $exitCode = $proc.ExitCode
} else {
    $proc.Kill(); $proc.WaitForExit()
    $exitCode = -1
    Write-Log "Batch timed out, killed"
}

Write-Log "Batch done: exit=$exitCode"

try { $mutex.ReleaseMutex(); $mutex.Close(); $mutex.Dispose() } catch { }
Write-Log "=== stop ===`n"
exit $exitCode
