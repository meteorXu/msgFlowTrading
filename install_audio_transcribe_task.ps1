# install_audio_transcribe_task.ps1
# Register a daily local audio transcription worker before the 08:00 report jobs.

$ErrorActionPreference = "Stop"
$BASE_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
$SCRIPT = Join-Path $BASE_DIR "audio_transcribe_worker.ps1"
$TASK_NAME = "mf_audio_transcribe"
$RUN_AT = "07:20"
$LIMIT = 10

Get-ScheduledTask -TaskName $TASK_NAME -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false

$arg = "-ExecutionPolicy Bypass -WindowStyle Hidden -File `"$SCRIPT`" $LIMIT"
$action = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $arg
$trigger = New-ScheduledTaskTrigger -Daily -At $RUN_AT
$settings = New-ScheduledTaskSettingsSet `
  -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries `
  -StartWhenAvailable `
  -ExecutionTimeLimit (New-TimeSpan -Hours 2)

Register-ScheduledTask -TaskName $TASK_NAME -Trigger $trigger -Action $action -Settings $settings -Force
Write-Host "Created: $TASK_NAME at $RUN_AT limit=$LIMIT"
