# scheduler_gui.ps1
# msgflowtrading task scheduler manager - WinForms GUI
param([switch]$Hidden)

$ErrorActionPreference = 'Continue'
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing

$BASE_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
$CONFIG_FILE = Join-Path $BASE_DIR "sync_config.json"
$STATE_DIR = Join-Path $BASE_DIR "tmp_state"
$SCRIPT = Join-Path $BASE_DIR "msgflowtrading.ps1"
$RESET_SCRIPT = Join-Path $BASE_DIR "reset_init_time.ps1"
$STOCK_SCRIPT = Join-Path $BASE_DIR "stock_temperature.py"
$STOCK_WRAPPER = Join-Path $BASE_DIR "stock_temperature.ps1"

# Keep GUI-launched consumers on the same interpreter as msgflowtrading.ps1.
# The WindowsApps Store alias can point at a different site-packages set and
# was the direct cause of "No module named 'cv2'" in OCR consumer logs.
$PYTHON_EXE = "E:\Python\Python313\python.exe"
if (-not (Test-Path $PYTHON_EXE)) {
    $fallbacks = @(
        "D:\Python\Python313\python.exe",
        "C:\Python313\python.exe",
        "C:\Python312\python.exe",
        "C:\Python311\python.exe",
        "C:\Users\Administrator\AppData\Local\Microsoft\WindowsApps\PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0\python.exe"
    )
    foreach ($f in $fallbacks) {
        if (Test-Path $f) { $PYTHON_EXE = $f; break }
    }
}

$frm = New-Object System.Windows.Forms.Form
$frm.Text = "MsgFlow Trading Scheduler"
$frm.Size = New-Object System.Drawing.Size(720, 690)
$frm.StartPosition = "CenterScreen"
$frm.FormBorderStyle = "FixedDialog"
$frm.MaximizeBox = $false
$frm.BackColor = [System.Drawing.Color]::FromArgb(246, 248, 250)

$fontBase = New-Object System.Drawing.Font("Segoe UI", 9)
$fontSmall = New-Object System.Drawing.Font("Segoe UI", 8)
$fontBold = New-Object System.Drawing.Font("Segoe UI", 9, [System.Drawing.FontStyle]::Bold)
$fontStatus = New-Object System.Drawing.Font("Segoe UI", 10, [System.Drawing.FontStyle]::Bold)
$colorOk = [System.Drawing.Color]::FromArgb(34, 139, 83)
$colorWarn = [System.Drawing.Color]::FromArgb(184, 112, 0)
$colorMuted = [System.Drawing.Color]::FromArgb(92, 99, 112)
$colorPanel = [System.Drawing.Color]::White

# ============================================================
# Section 1: Stock Temperature Crawler (GroupBox)
# ============================================================
$gbStock = New-Object System.Windows.Forms.GroupBox
$gbStock.Text = "📊 Stock Temperature Crawler"
$gbStock.Location = New-Object System.Drawing.Point(15, 10)
$gbStock.Size = New-Object System.Drawing.Size(675, 125)
$gbStock.Font = $fontBold
$gbStock.BackColor = $colorPanel

$chkStockEnabled = New-Object System.Windows.Forms.CheckBox
$chkStockEnabled.Location = New-Object System.Drawing.Point(15, 28)
$chkStockEnabled.Size = New-Object System.Drawing.Size(160, 22)
$chkStockEnabled.Text = "Enable Stock Crawler"
$chkStockEnabled.Checked = $true
$chkStockEnabled.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 8, [System.Drawing.FontStyle]::Regular)

$lblStockInterval = New-Object System.Windows.Forms.Label
$lblStockInterval.Location = New-Object System.Drawing.Point(195, 31)
$lblStockInterval.Size = New-Object System.Drawing.Size(80, 20)
$lblStockInterval.Text = "Interval (s):"
$lblStockInterval.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 8, [System.Drawing.FontStyle]::Regular)

$txtStockInterval = New-Object System.Windows.Forms.TextBox
$txtStockInterval.Location = New-Object System.Drawing.Point(280, 28)
$txtStockInterval.Size = New-Object System.Drawing.Size(60, 24)
$txtStockInterval.TextAlign = [System.Windows.Forms.HorizontalAlignment]::Right
$txtStockInterval.Text = "60"
$txtStockInterval.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 10)

$btnStockStart = New-Object System.Windows.Forms.Button
$btnStockStart.Location = New-Object System.Drawing.Point(355, 26)
$btnStockStart.Size = New-Object System.Drawing.Size(120, 30)
$btnStockStart.Text = "▶ Start"
$btnStockStart.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 8, [System.Drawing.FontStyle]::Bold)
$btnStockStart.BackColor = [System.Drawing.Color]::FromArgb(210, 245, 224)

$btnStockStop = New-Object System.Windows.Forms.Button
$btnStockStop.Location = New-Object System.Drawing.Point(490, 26)
$btnStockStop.Size = New-Object System.Drawing.Size(120, 30)
$btnStockStop.Text = "■ Stop"
$btnStockStop.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 8, [System.Drawing.FontStyle]::Bold)
$btnStockStop.BackColor = [System.Drawing.Color]::FromArgb(255, 222, 222)

$lblStockStatus1 = New-Object System.Windows.Forms.Label
$lblStockStatus1.Location = New-Object System.Drawing.Point(15, 65)
$lblStockStatus1.Size = New-Object System.Drawing.Size(640, 22)
$lblStockStatus1.Text = "● Stopped"
$lblStockStatus1.Font = $fontStatus
$lblStockStatus1.ForeColor = [System.Drawing.Color]::Gray

$lblStockStatus2 = New-Object System.Windows.Forms.Label
$lblStockStatus2.Location = New-Object System.Drawing.Point(15, 90)
$lblStockStatus2.Size = New-Object System.Drawing.Size(640, 20)
$lblStockStatus2.Text = "Last run: —    Next run: —    Total today: —"
$lblStockStatus2.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 8)
$lblStockStatus2.ForeColor = [System.Drawing.Color]::DimGray

$gbStock.Controls.AddRange(@(
    $chkStockEnabled, $lblStockInterval, $txtStockInterval,
    $btnStockStart, $btnStockStop,
    $lblStockStatus1, $lblStockStatus2
))

# ============================================================
# Section 2: Daily init_time reset + Web channel refresh (GroupBox)
# ============================================================
$gbReset = New-Object System.Windows.Forms.GroupBox
$gbReset.Text = "⏱ Daily Reset + Channel Sync"
$gbReset.Location = New-Object System.Drawing.Point(15, 145)
$gbReset.Size = New-Object System.Drawing.Size(675, 105)
$gbReset.Font = $fontBold
$gbReset.BackColor = $colorPanel

$chkResetEnabled = New-Object System.Windows.Forms.CheckBox
$chkResetEnabled.Location = New-Object System.Drawing.Point(15, 28)
$chkResetEnabled.Size = New-Object System.Drawing.Size(150, 22)
$chkResetEnabled.Text = "Enable daily sync"
$chkResetEnabled.Checked = $false
$chkResetEnabled.Font = $fontBase

$lblResetTime = New-Object System.Windows.Forms.Label
$lblResetTime.Location = New-Object System.Drawing.Point(180, 31)
$lblResetTime.Size = New-Object System.Drawing.Size(70, 20)
$lblResetTime.Text = "Run time:"
$lblResetTime.Font = $fontBase

$dtResetTime = New-Object System.Windows.Forms.DateTimePicker
$dtResetTime.Location = New-Object System.Drawing.Point(250, 28)
$dtResetTime.Size = New-Object System.Drawing.Size(90, 24)
$dtResetTime.Format = [System.Windows.Forms.DateTimePickerFormat]::Time
$dtResetTime.ShowUpDown = $true
$dtResetTime.Value = [datetime]::Today.AddHours(1)
$dtResetTime.Font = $fontBase

$btnResetApply = New-Object System.Windows.Forms.Button
$btnResetApply.Location = New-Object System.Drawing.Point(355, 26)
$btnResetApply.Size = New-Object System.Drawing.Size(120, 30)
$btnResetApply.Text = "Save / Enable"
$btnResetApply.Font = $fontBold
$btnResetApply.BackColor = [System.Drawing.Color]::FromArgb(210, 235, 255)

$btnResetDisable = New-Object System.Windows.Forms.Button
$btnResetDisable.Location = New-Object System.Drawing.Point(490, 26)
$btnResetDisable.Size = New-Object System.Drawing.Size(90, 30)
$btnResetDisable.Text = "Disable"
$btnResetDisable.Font = $fontBold
$btnResetDisable.BackColor = [System.Drawing.Color]::FromArgb(242, 242, 242)

$btnResetRunNow = New-Object System.Windows.Forms.Button
$btnResetRunNow.Location = New-Object System.Drawing.Point(590, 26)
$btnResetRunNow.Size = New-Object System.Drawing.Size(60, 30)
$btnResetRunNow.Text = "Run"
$btnResetRunNow.Font = $fontBold
$btnResetRunNow.BackColor = [System.Drawing.Color]::FromArgb(230, 242, 220)

$lblResetStatus1 = New-Object System.Windows.Forms.Label
$lblResetStatus1.Location = New-Object System.Drawing.Point(15, 65)
$lblResetStatus1.Size = New-Object System.Drawing.Size(210, 20)
$lblResetStatus1.Text = "● Disabled"
$lblResetStatus1.Font = $fontStatus
$lblResetStatus1.ForeColor = [System.Drawing.Color]::Gray

$lblResetStatus2 = New-Object System.Windows.Forms.Label
$lblResetStatus2.Location = New-Object System.Drawing.Point(230, 67)
$lblResetStatus2.Size = New-Object System.Drawing.Size(420, 20)
$lblResetStatus2.Text = "Last run: —    Next run: —"
$lblResetStatus2.Font = $fontSmall
$lblResetStatus2.ForeColor = $colorMuted

$gbReset.Controls.AddRange(@(
    $chkResetEnabled, $lblResetTime, $dtResetTime,
    $btnResetApply, $btnResetDisable, $btnResetRunNow,
    $lblResetStatus1, $lblResetStatus2
))

# ============================================================
# Section 3: Feishu Task Scheduler (GroupBox)
# ============================================================
$gbFeishu = New-Object System.Windows.Forms.GroupBox
$gbFeishu.Text = "📨 Feishu Task Scheduler"
$gbFeishu.Location = New-Object System.Drawing.Point(15, 260)
$gbFeishu.Size = New-Object System.Drawing.Size(675, 385)
$gbFeishu.Font = $fontBold
$gbFeishu.BackColor = $colorPanel

$lblInterval = New-Object System.Windows.Forms.Label
$lblInterval.Location = New-Object System.Drawing.Point(15, 30)
$lblInterval.Size = New-Object System.Drawing.Size(120, 22)
$lblInterval.Text = "Refresh interval (s):"
$lblInterval.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 8, [System.Drawing.FontStyle]::Regular)

$txtInterval = New-Object System.Windows.Forms.TextBox
$txtInterval.Location = New-Object System.Drawing.Point(140, 28)
$txtInterval.Size = New-Object System.Drawing.Size(70, 24)
$txtInterval.TextAlign = [System.Windows.Forms.HorizontalAlignment]::Right
$txtInterval.Text = "60"
$txtInterval.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 10)

$lblHint = New-Object System.Windows.Forms.Label
$lblHint.Location = New-Object System.Drawing.Point(215, 30)
$lblHint.Size = New-Object System.Drawing.Size(360, 20)
$lblHint.Text = "(must divide 60 evenly, e.g. 1,2,3,5,6,10,15,30,60)"
$lblHint.ForeColor = [System.Drawing.Color]::Gray
$lblHint.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 8)

$btnStart = New-Object System.Windows.Forms.Button
$btnStart.Location = New-Object System.Drawing.Point(15, 65)
$btnStart.Size = New-Object System.Drawing.Size(140, 34)
$btnStart.Text = "▶ Start Tasks"
$btnStart.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 8, [System.Drawing.FontStyle]::Bold)
$btnStart.BackColor = [System.Drawing.Color]::LightGreen

$btnStop = New-Object System.Windows.Forms.Button
$btnStop.Location = New-Object System.Drawing.Point(165, 65)
$btnStop.Size = New-Object System.Drawing.Size(140, 34)
$btnStop.Text = "■ Stop All Tasks"
$btnStop.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 8, [System.Drawing.FontStyle]::Bold)
$btnStop.BackColor = [System.Drawing.Color]::LightCoral

$btnAdvanced = New-Object System.Windows.Forms.Button
$btnAdvanced.Location = New-Object System.Drawing.Point(315, 65)
$btnAdvanced.Size = New-Object System.Drawing.Size(140, 34)
$btnAdvanced.Text = "Advanced…"
$btnAdvanced.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 8)

$lblFeishuStatus = New-Object System.Windows.Forms.Label
$lblFeishuStatus.Location = New-Object System.Drawing.Point(15, 110)
$lblFeishuStatus.Size = New-Object System.Drawing.Size(640, 20)
$lblFeishuStatus.Text = "● Stopped"
$lblFeishuStatus.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 10, [System.Drawing.FontStyle]::Bold)
$lblFeishuStatus.ForeColor = [System.Drawing.Color]::Gray

$txtLog = New-Object System.Windows.Forms.TextBox
$txtLog.Location = New-Object System.Drawing.Point(15, 140)
$txtLog.Size = New-Object System.Drawing.Size(640, 205)
$txtLog.Multiline = $true
$txtLog.ReadOnly = $true
$txtLog.ScrollBars = "Vertical"
$txtLog.Font = New-Object System.Drawing.Font("Consolas", 9)

$lblStatus = New-Object System.Windows.Forms.Label
$lblStatus.Location = New-Object System.Drawing.Point(15, 352)
$lblStatus.Size = New-Object System.Drawing.Size(640, 20)
$lblStatus.Text = "Ready"
$lblStatus.ForeColor = [System.Drawing.Color]::DarkGreen
$lblStatus.Font = New-Object System.Drawing.Font("Microsoft Sans Serif", 8)

$gbFeishu.Controls.AddRange(@(
    $lblInterval, $txtInterval, $lblHint,
    $btnStart, $btnStop, $btnAdvanced,
    $lblFeishuStatus, $txtLog, $lblStatus
))

# Add GroupBoxes to form (children already added above)
$frm.Controls.AddRange(@($gbStock, $gbReset, $gbFeishu))

function Log {
    param([string]$Msg)
    $ts = Get-Date -Format "HH:mm:ss"
    $txtLog.AppendText("[$ts] $Msg`r`n")
}

function Get-CurrentTasks {
    Get-ScheduledTask -ErrorAction SilentlyContinue |
        Where-Object { $_.TaskName -like "mf_*" } |
        ForEach-Object {
            $info = $_ | Get-ScheduledTaskInfo
            [PSCustomObject]@{
                Name    = $_.TaskName
                State   = $_.State
                NextRun = if ($info.NextRunTime) { $info.NextRunTime.ToString("yyyy-MM-dd HH:mm:ss") } else { "N/A" }
            }
        }
}

function Refresh-TaskList {
    $tasks = Get-CurrentTasks
    $ts = Get-Date -Format "HH:mm:ss"
    if ($tasks.Count -eq 0) {
        $txtLog.AppendText("[$ts] No mf_* tasks running`r`n")
    } else {
        $txtLog.AppendText("[$ts] Task count: $($tasks.Count)`r`n")
        $tasks | ForEach-Object {
            $txtLog.AppendText("  $($_.Name) | $($_.State) | Next:$($_.NextRun)`r`n")
        }
    }
}

function Get-MsgFlowProcesses {
    $baseEscaped = [regex]::Escape($BASE_DIR)
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object {
            $_.CommandLine -and (
                $_.CommandLine -match "$baseEscaped\\msgflowtrading\.py" -or
                $_.CommandLine -match "$baseEscaped\\ocr_queue_consumer\.py" -or
                $_.CommandLine -match "$baseEscaped\\msgflowtrading\.ps1"
            )
        } |
        Select-Object ProcessId, ParentProcessId, Name, CommandLine
}

function Stop-MsgFlowProcesses {
    param([switch]$ConsumerOnly)

    $rows = @(Get-MsgFlowProcesses)
    if ($ConsumerOnly) {
        $rows = @($rows | Where-Object { $_.CommandLine -match "ocr_queue_consumer\.py" })
    }
    foreach ($row in $rows) {
        Stop-Process -Id $row.ProcessId -Force -ErrorAction SilentlyContinue
        Log "Killed PID=$($row.ProcessId)"
    }
}

function Clear-OcrConsumerLeases {
    Get-ChildItem $STATE_DIR -Filter "ocr_queue_consumer*.lease.json" -ErrorAction SilentlyContinue |
        Remove-Item -Force -ErrorAction SilentlyContinue
}

function Get-OcrConsumerCount {
    try {
        $cfg = Get-Content $CONFIG_FILE -Raw | ConvertFrom-Json
        $count = [int]($cfg.ocr_queue_consumer_count)
        if ($count -gt 0) { return $count }
    } catch {}
    return 1
}

function Get-RunningOcrConsumers {
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object {
            $_.CommandLine -like "*ocr_queue_consumer.py*"
        }
}

function Start-OcrConsumers {
    $count = Get-OcrConsumerCount
    Stop-MsgFlowProcesses -ConsumerOnly
    Clear-OcrConsumerLeases
    $started = @()

    for ($index = 0; $index -lt $count; $index++) {
        $psi = New-Object System.Diagnostics.ProcessStartInfo
        $psi.FileName = $PYTHON_EXE
        $psi.Arguments = "`"$BASE_DIR\ocr_queue_consumer.py`""
        $psi.WorkingDirectory = $BASE_DIR
        $psi.UseShellExecute = $false
        $psi.RedirectStandardOutput = $false
        $psi.RedirectStandardError = $false
        $psi.CreateNoWindow = $true
        $psi.EnvironmentVariables["PYTHONIOENCODING"] = "utf-8"
        $psi.EnvironmentVariables["OCR_QUEUE_CONSUMER_COUNT"] = [string]$count
        $psi.EnvironmentVariables["OCR_QUEUE_CONSUMER_INDEX"] = [string]$index
        $proc = [System.Diagnostics.Process]::Start($psi)
        if ($proc) {
            $started += [PSCustomObject]@{
                Index = $index
                Proc  = $proc
            }
            Log "Started OCR consumer shard=$($index + 1)/$count pid=$($proc.Id)"
        } else {
            Log "Failed to start OCR consumer shard=$($index + 1)/$count"
        }
    }

    Start-Sleep -Milliseconds 1200
    foreach ($entry in $started) {
        $shardLabel = "$($entry.Index + 1)/$count"
        try {
            $proc = $entry.Proc
            if ($proc.HasExited) {
                Log "OCR consumer shard=$shardLabel exited immediately code=$($proc.ExitCode)"
            } else {
                Log "OCR consumer shard=$shardLabel alive pid=$($proc.Id)"
            }
        } catch {
            Log "OCR consumer shard=$shardLabel status check failed: $($_.Exception.Message)"
        }
    }

    $runningCount = @(Get-RunningOcrConsumers).Count
    if ($runningCount -lt $count) {
        Log "OCR consumer health check failed expected=$count running=$runningCount"
    }
}

function Validate-Interval {
    $val = $txtInterval.Text.Trim()
    if (-not ($val -match "^\d+$")) {
        [System.Windows.Forms.MessageBox]::Show("Please enter a positive integer", "Input Error", [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Warning)
        return $false
    }
    $interval = [int]$val
    if ($interval -lt 1 -or $interval -gt 3600) {
        [System.Windows.Forms.MessageBox]::Show("Interval must be between 1 and 3600 seconds", "Input Error", [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Warning)
        return $false
    }
    if ((60 % $interval) -ne 0) {
        [System.Windows.Forms.MessageBox]::Show("Interval must divide 60 evenly (e.g. 1,2,3,4,5,6,10,12,15,20,30,60,120,300...)", "Input Error", [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Warning)
        return $false
    }
    return $interval
}

function Load-TaskInitTimes {
    $cfg = Get-Content $CONFIG_FILE -Raw | ConvertFrom-Json
    $result = @()
    for ($i = 0; $i -lt $cfg.tasks.Count; $i++) {
        $t = $cfg.tasks[$i]
        $chatIds = @()
        foreach ($ci in $t.chat_ids) {
            if ($ci -is [string]) { $chatIds += $ci }
            else { $chatIds += $ci.chat_id }
        }
        $result += [PSCustomObject]@{
            Index     = $i
            Name      = $t.group_name
            InitTime  = $t.init_time
            ChatIds   = $chatIds
        }
    }
    return $result
}

function Show-AdvancedDialog {
    $dlg = New-Object System.Windows.Forms.Form
    $dlg.Text = "Advanced - init_time config"
    $dlg.Size = New-Object System.Drawing.Size(620, 500)
    $dlg.StartPosition = "CenterParent"
    $dlg.FormBorderStyle = "FixedDialog"
    $dlg.MaximizeBox = $false

    $lblTitle = New-Object System.Windows.Forms.Label
    $lblTitle.Location = New-Object System.Drawing.Point(20, 15)
    $lblTitle.Size = New-Object System.Drawing.Size(560, 20)
    $lblTitle.Text = "Edit init_time. Check 'Delete cursor' to reset and re-pull from new init_time."
    $lblTitle.ForeColor = [System.Drawing.Color]::Gray

    $lblCol1 = New-Object System.Windows.Forms.Label
    $lblCol1.Location = New-Object System.Drawing.Point(20, 42)
    $lblCol1.Size = New-Object System.Drawing.Size(180, 18)
    $lblCol1.Text = "Task"

    $lblCol2 = New-Object System.Windows.Forms.Label
    $lblCol2.Location = New-Object System.Drawing.Point(210, 42)
    $lblCol2.Size = New-Object System.Drawing.Size(200, 18)
    $lblCol2.Text = "init_time (yyyy-MM-dd HH:mm:ss)"

    $lblCol3 = New-Object System.Windows.Forms.Label
    $lblCol3.Location = New-Object System.Drawing.Point(420, 42)
    $lblCol3.Size = New-Object System.Drawing.Size(160, 18)
    $lblCol3.Text = "Delete cursor"

    $dlg.Controls.AddRange(@($lblTitle, $lblCol1, $lblCol2, $lblCol3))

    $panel = New-Object System.Windows.Forms.Panel
    $panel.Location = New-Object System.Drawing.Point(15, 65)
    $panel.Size = New-Object System.Drawing.Size(575, 340)
    $panel.AutoScroll = $true
    $panel.BorderStyle = [System.Windows.Forms.BorderStyle]::FixedSingle

    $tasks = Load-TaskInitTimes
    $rowControls = @()

    for ($i = 0; $i -lt $tasks.Count; $i++) {
        $t = $tasks[$i]
        $y = 10 + $i * 42

        $lbl = New-Object System.Windows.Forms.Label
        $lbl.Location = New-Object System.Drawing.Point(10, $y)
        $lbl.Size = New-Object System.Drawing.Size(185, 20)
        $lbl.Text = "$($i+1). $($t.Name)"
        $lbl.Tag = $t.Index

        $txt = New-Object System.Windows.Forms.TextBox
        $txt.Location = New-Object System.Drawing.Point(200, ($y - 2))
        $txt.Size = New-Object System.Drawing.Size(200, 22)
        $txt.Text = $t.InitTime

        $chk = New-Object System.Windows.Forms.CheckBox
        $chk.Location = New-Object System.Drawing.Point(415, ($y - 2))
        $chk.Size = New-Object System.Drawing.Size(150, 20)
        $chk.Text = "Delete cursor"
        $chk.Tag = $t.ChatIds

        $panel.Controls.AddRange(@($lbl, $txt, $chk))
        $rowControls += @{ Index = $t.Index; Txt = $txt; Chk = $chk; ChatIds = $t.ChatIds }
    }

    $dlg.Controls.Add($panel)

    $btnSave = New-Object System.Windows.Forms.Button
    $btnSave.Location = New-Object System.Drawing.Point(190, 418)
    $btnSave.Size = New-Object System.Drawing.Size(120, 32)
    $btnSave.Text = "Save"
    $btnSave.DialogResult = [System.Windows.Forms.DialogResult]::OK

    $btnCancel = New-Object System.Windows.Forms.Button
    $btnCancel.Location = New-Object System.Drawing.Point(320, 418)
    $btnCancel.Size = New-Object System.Drawing.Size(120, 32)
    $btnCancel.Text = "Cancel"
    $btnCancel.DialogResult = [System.Windows.Forms.DialogResult]::Cancel

    $dlg.Controls.AddRange(@($btnSave, $btnCancel))

    if ($dlg.ShowDialog() -eq [System.Windows.Forms.DialogResult]::OK) {
        $cfg = Get-Content $CONFIG_FILE -Raw | ConvertFrom-Json

        foreach ($row in $rowControls) {
            $newInitTime = $row.Txt.Text.Trim()
            $deleteCursor = $row.Chk.Checked

            if ($newInitTime -ne $cfg.tasks[$row.Index].init_time) {
                $cfg.tasks[$row.Index].init_time = $newInitTime
            }

            if ($deleteCursor) {
                foreach ($cid in $row.ChatIds) {
                    $cursorFile = Join-Path $STATE_DIR "${cid}_cursor.txt"
                    $bakFile = Join-Path $STATE_DIR "${cid}_cursor.txt.bak"
                    $tmpFile = Join-Path $STATE_DIR "${cid}_processed.tmp"
                    $urlsFile = Join-Path $STATE_DIR "${cid}_urls.txt"
                    foreach ($f in @($cursorFile, $bakFile, $tmpFile, $urlsFile)) {
                        if (Test-Path $f) {
                            Remove-Item $f -Force
                            Log "Deleted: $f"
                        }
                    }
                }
            }
        }

        $cfg | ConvertTo-Json -Depth 20 | Set-Content $CONFIG_FILE -Encoding UTF8
        Log "Advanced config saved"
    }
}

# ============================================================
# Stock Temperature Task Logic
# ============================================================
$script:stockLogFile = Join-Path $BASE_DIR "logs\stock_temperature.log"

function Get-StockJobStatus {
    $task = Get-ScheduledTask -TaskName "mf_stock" -ErrorAction SilentlyContinue
    if ($task) {
        $info = $task | Get-ScheduledTaskInfo -ErrorAction SilentlyContinue
        if (-not $info) {
            return @{ Exists = $true; State = "Unknown"; LastRun = $null; LastRes = $null; NextRun = $null }
        }
        $stateName = if ($info.State) { $info.State.ToString() } else { "Unknown" }
        return @{
            Exists  = $true
            State   = $stateName
            LastRun = $info.LastRunTime
            LastRes = $info.LastTaskResult
            NextRun = $info.NextRunTime
        }
    }
    return @{ Exists = $false; State = "None"; LastRun = $null; LastRes = $null; NextRun = $null }
}

function Get-StockTodayCount {
    if (-not (Test-Path $script:stockLogFile)) { return 0 }
    $today = Get-Date -Format "yyyy-MM-dd"
    $content = Get-Content $script:stockLogFile -Raw -ErrorAction SilentlyContinue
    if (-not $content) { return 0 }
    $hits = ([regex]::Matches($content, "\[$today")).Count
    return $hits
}

function Update-StockStatus {
    $s = Get-StockJobStatus
    $today = Get-StockTodayCount
    if ($s.Exists -and $s.State -eq "Running") {
        $lblStockStatus1.Text = "● Running"
        $lblStockStatus1.ForeColor = [System.Drawing.Color]::SeaGreen
    } else {
        $lblStockStatus1.Text = "● Stopped"
        $lblStockStatus1.ForeColor = [System.Drawing.Color]::Gray
    }
    $lastRun = if ($s.LastRun) { $s.LastRun.ToString("HH:mm:ss") } else { "—" }
    $lastRes = if ($s.LastRes -ne $null) {
        if ($s.LastRes -eq 0) { "OK" } else { "err=$($s.LastRes)" }
    } else { "—" }
    $nextRun = if ($s.NextRun) { $s.NextRun.ToString("HH:mm:ss") } else { "—" }
    $lblStockStatus2.Text = "Last run: $lastRun ($lastRes)    Next run: $nextRun    Today: $today pushes"
    $lblStockStatus2.ForeColor = if ($s.LastRes -eq 0) { [System.Drawing.Color]::DimGray } else { [System.Drawing.Color]::DarkRed }
}

function Get-ResetJobStatus {
    $task = Get-ScheduledTask -TaskName "mf_reset_init_time" -ErrorAction SilentlyContinue
    if ($task) {
        $info = $task | Get-ScheduledTaskInfo -ErrorAction SilentlyContinue
        if (-not $info) {
            return @{ Exists = $true; State = "Unknown"; LastRun = $null; LastRes = $null; NextRun = $null }
        }
        return @{
            Exists  = $true
            State   = if ($task.State) { $task.State.ToString() } else { "Unknown" }
            LastRun = $info.LastRunTime
            LastRes = $info.LastTaskResult
            NextRun = $info.NextRunTime
        }
    }
    return @{ Exists = $false; State = "None"; LastRun = $null; LastRes = $null; NextRun = $null }
}

function Update-ResetStatus {
    $s = Get-ResetJobStatus
    if ($s.Exists) {
        $chkResetEnabled.Checked = $true
        $lblResetStatus1.Text = "● Enabled"
        $lblResetStatus1.ForeColor = $colorOk
        if ($s.NextRun) { $dtResetTime.Value = $s.NextRun }
    } else {
        $chkResetEnabled.Checked = $false
        $lblResetStatus1.Text = "● Disabled"
        $lblResetStatus1.ForeColor = [System.Drawing.Color]::Gray
    }

    $lastRun = if ($s.LastRun) { $s.LastRun.ToString("yyyy-MM-dd HH:mm:ss") } else { "—" }
    $lastRes = if ($s.LastRes -ne $null) {
        if ($s.LastRes -eq 0) { "OK" } else { "err=$($s.LastRes)" }
    } else { "—" }
    $nextRun = if ($s.NextRun) { $s.NextRun.ToString("yyyy-MM-dd HH:mm:ss") } else { "—" }
    $lblResetStatus2.Text = "Last run: $lastRun ($lastRes)    Next run: $nextRun"
    $lblResetStatus2.ForeColor = if ($s.LastRes -eq 0 -or $s.LastRes -eq $null) { $colorMuted } else { [System.Drawing.Color]::DarkRed }
}

function Update-FeishuStatus {
    $tasks = Get-CurrentTasks
    $feishuTasks = @($tasks | Where-Object { $_.Name -notin @("mf_stock", "mf_reset_init_time") })
    if ($feishuTasks.Count -eq 0) {
        $lblFeishuStatus.Text = "● Stopped"
        $lblFeishuStatus.ForeColor = [System.Drawing.Color]::Gray
    } else {
        $running = @($feishuTasks | Where-Object { $_.State -eq "Running" }).Count
        if ($running -gt 0) {
            $lblFeishuStatus.Text = "● Running ($running/$($feishuTasks.Count) tasks)"
            $lblFeishuStatus.ForeColor = [System.Drawing.Color]::SeaGreen
        } else {
            $lblFeishuStatus.Text = "● Stopped (registered but not running)"
            $lblFeishuStatus.ForeColor = [System.Drawing.Color]::DarkOrange
        }
    }
}

$btnStockStart.Add_Click({
    $interval = $txtStockInterval.Text.Trim()
    if (-not ($interval -match "^\d+$") -or [int]$interval -lt 60) {
        [System.Windows.Forms.MessageBox]::Show("Interval must be >= 60 seconds (Windows Task Scheduler minimum)", "Input Error", [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Warning)
        return
    }

    Log "Starting stock crawler (interval=${interval}s)..."

    Get-ScheduledTask -TaskName "mf_stock" -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false

    $taskName = "mf_stock"
    $arg = "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$STOCK_WRAPPER`""
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
    $trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Seconds $interval) -RepetitionDuration (New-TimeSpan -Days 9999)

    Register-ScheduledTask -TaskName $taskName -Trigger $trigger -Action $action -Settings $settings -Force
    Log "Stock crawler task registered: $taskName"
    Update-StockStatus
})

$btnStockStop.Add_Click({
    Log "Stopping stock crawler..."
    Get-ScheduledTask -TaskName "mf_stock" -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false
    Log "Stock crawler stopped"
    Update-StockStatus
})

$btnResetApply.Add_Click({
    if (-not (Test-Path $RESET_SCRIPT)) {
        [System.Windows.Forms.MessageBox]::Show("reset_init_time.ps1 not found", "Missing Script", [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Error)
        return
    }

    $runAt = Get-Date -Hour $dtResetTime.Value.Hour -Minute $dtResetTime.Value.Minute -Second 0
    Log "Saving daily reset + channel sync schedule at $($runAt.ToString('HH:mm:ss'))..."

    Get-ScheduledTask -TaskName "mf_reset_init_time" -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false

    if (-not $chkResetEnabled.Checked) {
        Log "Daily reset + channel sync is disabled"
        Update-ResetStatus
        return
    }

    $arg = "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$RESET_SCRIPT`""
    $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 3)
    $trigger = New-ScheduledTaskTrigger -Daily -At $runAt

    Register-ScheduledTask -TaskName "mf_reset_init_time" -Trigger $trigger -Action $action -Settings $settings -Force
    Log "Daily reset + channel sync enabled: mf_reset_init_time"
    Update-ResetStatus
})

$btnResetDisable.Add_Click({
    Log "Disabling daily reset + channel sync..."
    Get-ScheduledTask -TaskName "mf_reset_init_time" -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false
    Update-ResetStatus
    Log "Daily reset + channel sync disabled"
})

$btnResetRunNow.Add_Click({
    if (-not (Test-Path $RESET_SCRIPT)) {
        [System.Windows.Forms.MessageBox]::Show("reset_init_time.ps1 not found", "Missing Script", [System.Windows.Forms.MessageBoxButtons]::OK, [System.Windows.Forms.MessageBoxIcon]::Error)
        return
    }
    $answer = [System.Windows.Forms.MessageBox]::Show(
        "Run daily reset now? This first pulls active channels from Web, then updates every task init_time to today's 00:00:00.",
        "Run reset + channel sync",
        [System.Windows.Forms.MessageBoxButtons]::YesNo,
        [System.Windows.Forms.MessageBoxIcon]::Question
    )
    if ($answer -ne [System.Windows.Forms.DialogResult]::Yes) { return }

    Log "Running reset + channel sync now..."
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = "powershell.exe"
    $psi.Arguments = "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$RESET_SCRIPT`""
    $psi.WorkingDirectory = $BASE_DIR
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $proc = [System.Diagnostics.Process]::Start($psi)
    $proc.WaitForExit()
    Log "reset + channel sync finished: exit=$($proc.ExitCode)"
    Update-ResetStatus
})

# ============================================================
# Main Timer
# ============================================================
$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 30000
$timer.Add_Tick({
    Update-StockStatus
    Update-ResetStatus
    Update-FeishuStatus

    $tasks = Get-CurrentTasks
    $ts = Get-Date -Format "HH:mm:ss"
    $feishuCount = @($tasks | Where-Object { $_.Name -notin @("mf_stock", "mf_reset_init_time") }).Count
    $txtLog.AppendText("[$ts] Check: $feishuCount feishu task(s)`r`n")
})
$timer.Start()

# ============================================================
# Feishu Task Button Events
# ============================================================
$btnStart.Add_Click({
    $interval = Validate-Interval
    if ($null -eq $interval) { return }

    Log "Installing tasks (interval=$($interval)s)..."

    Get-ScheduledTask -TaskName "mf_*" -ErrorAction SilentlyContinue |
        Where-Object { $_.TaskName -notin @("mf_stock", "mf_reset_init_time") } |
        Unregister-ScheduledTask -Confirm:$false
    Log "Cleaned old tasks"

    $slotsPerMinute = [Math]::Floor(60 / $interval)
    Log "Creating $($slotsPerMinute) task(s)..."

    for ($idx = 1; $idx -le $slotsPerMinute; $idx++) {
        $offsetSec = ($idx - 1) * $interval
        $at = (Get-Date "2026-05-25T00:00:00").AddSeconds($offsetSec)
        $taskName = "mf_" + [string]::Format("{0:D2}", $idx)

        $arg = "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$SCRIPT`" -Interval $interval"
        $action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg
        $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit (New-TimeSpan -Minutes 5)
        $trigger = New-ScheduledTaskTrigger -Once -At $at -RepetitionInterval (New-TimeSpan -Minutes 1) -RepetitionDuration (New-TimeSpan -Days 9999)

        Register-ScheduledTask -TaskName $taskName -Trigger $trigger -Action $action -Settings $settings -Force
        Log "  Created: $taskName (trigger: $($at.ToString('HH:mm:ss')))"
    }

    Start-OcrConsumers
    Log "Installation complete"
    Refresh-TaskList
    Update-FeishuStatus

    $timer.Stop()
    $timer.Interval = $interval * 1000
    $timer.Start()
})

$btnStop.Add_Click({
    Log "Stopping all tasks..."
    Get-ScheduledTask -TaskName "mf_*" -ErrorAction SilentlyContinue |
        Where-Object { $_.TaskName -notin @("mf_stock", "mf_reset_init_time") } |
        Unregister-ScheduledTask -Confirm:$false
    Stop-MsgFlowProcesses
    Log "All feishu tasks stopped"
    Refresh-TaskList
    Update-FeishuStatus
})

$btnAdvanced.Add_Click({
    Show-AdvancedDialog
})

# ============================================================
# Initialize
# ============================================================
$frm.Add_Shown({
    try {
        $cfg = Get-Content $CONFIG_FILE -Raw | ConvertFrom-Json
        if ($cfg.stock_temperature) {
            $txtStockInterval.Text = $cfg.stock_temperature.interval
            $chkStockEnabled.Checked = $cfg.stock_temperature.enabled
        }
    } catch {}

    Update-StockStatus
    Update-ResetStatus
    Update-FeishuStatus
    Refresh-TaskList
})

$frm.ShowDialog()
