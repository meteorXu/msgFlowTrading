# reset_init_time.ps1 - 每天凌晨01:00执行，将所有task的init_time更新为当天00:00:00
$ErrorActionPreference = 'Stop'
$configPath = 'D:\openclaw\msgflowtrading\sync_config.json'
$today = (Get-Date).ToString('yyyy-MM-dd')
$newInitTime = "${today} 00:00:00"

$json = Get-Content $configPath -Raw -Encoding UTF8
$data = $json | ConvertFrom-Json

$updated = 0
foreach ($task in $data.tasks) {
    if ($task.init_time -ne $newInitTime) {
        $task.init_time = $newInitTime
        $updated++
    }
}

$output = $data | ConvertTo-Json -Depth 10 -Compress
[System.IO.File]::WriteAllText($configPath, $output, [System.Text.Encoding]::UTF8)

Write-Host "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Updated $updated task(s) init_time -> $newInitTime"