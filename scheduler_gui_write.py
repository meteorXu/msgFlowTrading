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

$frm = New-Object System.Windows.Forms.Form
$frm.Text = "msgflowtrading task scheduler manager"
$frm.Size = New-Object System.Drawing.Size(500, 370)
$frm.StartPosition = "CenterScreen"
$frm.FormBorderStyle = "FixedDialog"
$frm.MaximizeBox = $false

$lblInterval = New-Object System.Windows.Forms.Label
$lblInterval.Location = New-Object System.Drawing.Point(20, 18)
$lblInterval.Size = New-Object System.Drawing.Size(100, 22)
$lblInterval.Text = "Refresh interval (s):"

$txtInterval = New-Object System.Windows.Forms.TextBox
$txtInterval.Location = New-Object System.Drawing.Point(125, 16)
$txtInterval.Size = New-Object System.Drawing.Size(70, 22)
$txtInterval.TextAlign = "Right"
$txtInterval.Text = "30"

$lblHint = New-Object System.Windows.Forms.Label
$lblHint.Location = New-Object System.Drawing.Point(200, 18)
$lblHint.Size = New-Object System.Drawing.Size(180, 20)
$lblHint.Text = "(must divide 60 evenly)"
$lblHint.ForeColor = [System.Drawing.Color]::Gray

$btnStart = New-Object System.Windows.Forms.Button
$btnStart.Location = New-Object System.Drawing.Point(20, 48)
$btnStart.Size = New-Object System.Drawing.Size(130, 32)
$btnStart.Text = "Start Tasks"

$btnStop = New-Object System.Windows.Forms.Button
$btnStop.Location = New-Object System.Drawing.Point(160, 48)
$btnStop.Size = New-Object System.Drawing.Size(130, 32)
$btnStop.Text = "Stop All Tasks"
$btnStop.BackColor = [System.Drawing.Color]::LightCoral

$btnAdvanced = New-Object System.Windows.Forms.Button
$btnAdvanced.Location = New-Object System.Drawing.Point(300, 48)
$btnAdvanced.Size = New-Object System.Drawing.Size(120, 32)
$btnAdvanced.Text = "Advanced"

$txtLog = New-Object System.Windows.Forms.TextBox
$txtLog.Location = New-Object System.Drawing.Point(20, 88)
$txtLog.Size = New-Object System.Drawing.Size(450, 200)
$txtLog.Multiline = $true
$txtLog.ReadOnly = $true
$txtLog.ScrollBars = "Vertical"
$txtLog.Font = New-Object System.Drawing.Font("Consolas", 9)

$lblStatus = New-Object System.Windows.Forms.Label
$lblStatus.Location = New-Object System.Drawing.Point(20, 295)
$lblStatus.Size = New-Object System.Drawing.Size(450, 20)
$lblStatus.Text = "Ready"
$lblStatus.ForeColor = [System.Drawing.Color]::DarkGreen

$frm.Controls.AddRange(@($lblInterval, $txtInterval, $lblHint, $btnStart, $btnStop, $btnAdvanced, $txtLog, $lblStatus))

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
    $txtLog.Clear()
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
    $panel.BorderStyle = "FixedSingle"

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

$timer = New-Object System.Windows.Forms.Timer
$timer.Interval = 30000
$timer.Add_Tick({
    $tasks = Get-CurrentTasks
    $statusLine = if ($tasks.Count -eq 0) { "No running tasks" } else { "mf_01=$((($tasks | Where-Object { $_.Name -eq 'mf_01' }).State)) mf_02=$((($tasks | Where-Object { $_.Name -eq 'mf_02' }).State))" }
    $lblStatus.Text = $statusLine
    $ts = Get-Date -Format "HH:mm:ss"
    $txtLog.Clear()
    $txtLog.AppendText("[$ts] Task count: $($tasks.Count)`r`n")
    $tasks | ForEach-Object {
        $txtLog.AppendText("  $($_.Name) | $($_.State) | Next:$($_.NextRun)`r`n")
    }
})
$timer.Start()

$btnStart.Add_Click({
    $interval = Validate-Interval
    if ($null -eq $interval) { return }

    Log "Installing tasks (interval=$($interval)s)..."

    Get-ScheduledTask -TaskName "mf_*" -ErrorAction SilentlyContinue |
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

    Log "Installation complete"
    Refresh-TaskList

    $timer.Stop()
    $timer.Interval = $interval * 1000
    $timer.Start()
})

$btnStop.Add_Click({
    Log "Stopping all tasks..."
    Get-ScheduledTask -TaskName "mf_*" -ErrorAction SilentlyContinue |
        Unregister-ScheduledTask -Confirm:$false
    Log "All tasks stopped"
    Refresh-TaskList
})

$btnAdvanced.Add_Click({
    Show-AdvancedDialog
})

$frm.Add_Shown({ Refresh-TaskList })

$frm.ShowDialog()