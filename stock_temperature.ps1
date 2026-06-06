param(
    [switch]$Force
)

$ErrorActionPreference = "Stop"
$BASE_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
$PYTHON_SCRIPT = Join-Path $BASE_DIR "stock_temperature.py"
$LOG_DIR  = Join-Path $BASE_DIR "logs"
$LOG_FILE = Join-Path $LOG_DIR "stock_temperature.log"

if (-not (Test-Path $LOG_DIR)) { New-Item -ItemType Directory -Path $LOG_DIR -Force | Out-Null }

$PYTHON_EXE = $null
$candidates = @(
    "C:\Users\Administrator\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\python.exe",
    "C:\Python313\python.exe",
    "C:\Python312\python.exe",
    "C:\Python311\python.exe"
)
foreach ($c in $candidates) {
    if (Test-Path $c) { $PYTHON_EXE = $c; break }
}
if (-not $PYTHON_EXE) { $PYTHON_EXE = "python.exe" }

$arg = "`"$PYTHON_SCRIPT`""
if ($Force) { $arg += " --force" }

$ts = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
"[${ts}] === start ===" | Out-File -FilePath $LOG_FILE -Append -Encoding UTF8

$psi = New-Object System.Diagnostics.ProcessStartInfo
$psi.FileName = $PYTHON_EXE
$psi.Arguments = $arg
$psi.WorkingDirectory = $BASE_DIR
$psi.UseShellExecute = $false
$psi.RedirectStandardOutput = $true
$psi.RedirectStandardError = $true
$psi.CreateNoWindow = $true

$proc = [System.Diagnostics.Process]::Start($psi)

# 异步读取输出，避免管道缓冲满导致子进程阻塞
$outBuf = New-Object System.Text.StringBuilder
$errBuf = New-Object System.Text.StringBuilder
$outEvent = {
    if (-not $EventArgs.Data) { return }
    [void]$Event.MessageData.AppendLine($EventArgs.Data)
    $line = "[$([DateTime]::Now.ToString('HH:mm:ss'))] " + $EventArgs.Data
    $line | Out-File -FilePath $LOG_FILE -Append -Encoding UTF8
}
Register-ObjectEvent -InputObject $proc -EventName OutputDataReceived -Action $outEvent -MessageData $outBuf | Out-Null
Register-ObjectEvent -InputObject $proc -EventName ErrorDataReceived  -Action $outEvent -MessageData $errBuf | Out-Null
$proc.BeginOutputReadLine()
$proc.BeginErrorReadLine()

# 单次执行上限 5 分钟（与 Task Scheduler 的 ExecutionTimeLimit 一致）
$exited = $proc.WaitForExit(300000)
$proc.WaitForExit()

if (-not $exited) {
    $proc.Kill()
    $proc.WaitForExit()
    $ts2 = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
    "[${ts2}] === timeout, killed ===" | Out-File -FilePath $LOG_FILE -Append -Encoding UTF8
    exit -1
}

$ts3 = Get-Date -Format "yyyy-MM-dd HH:mm:ss"
"[${ts3}] === end exit=$($proc.ExitCode) ===" | Out-File -FilePath $LOG_FILE -Append -Encoding UTF8
exit $proc.ExitCode
