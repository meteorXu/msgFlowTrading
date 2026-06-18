# reset_init_time.ps1 - 每天日切：先拉取 Web 端新增 channel，再将所有 task 的 init_time 更新为当天 00:00:00
$ErrorActionPreference = 'Stop'
$baseDir = $PSScriptRoot
$pythonExe = 'D:\Python\Python313\python.exe'
$tradingScript = Join-Path $baseDir 'msgflowtrading.py'
$configPath = Join-Path $PSScriptRoot 'sync_config.json'
$today = (Get-Date).ToString('yyyy-MM-dd')
$newInitTime = "${today} 00:00:00"

if (Test-Path -LiteralPath $tradingScript) {
    & $pythonExe $tradingScript --refresh-channels
    if ($LASTEXITCODE -ne 0) {
        throw "refresh channels failed: exit=$LASTEXITCODE"
    }

    # Drop attempts>=100 OCR zombies from all outbox files.  Zombies
    # accumulate when a task never wins the global OCR lease; daily cleanup
    # here is sufficient (each zombie costs ~2 days to reach attempts=100).
    & $pythonExe $tradingScript --cleanup-zombies
    if ($LASTEXITCODE -ne 0) {
        throw "ocr zombie cleanup failed: exit=$LASTEXITCODE"
    }
}

$json = Get-Content $configPath -Raw -Encoding UTF8
$data = $json | ConvertFrom-Json

$updated = 0
foreach ($task in $data.tasks) {
    if ($task.init_time -ne $newInitTime) {
        $task.init_time = $newInitTime
        $updated++
    }
}

$output = $data | ConvertTo-Json -Depth 10
[System.IO.File]::WriteAllText($configPath, $output, [System.Text.Encoding]::UTF8)

Write-Host "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] Refreshed Web channels; updated $updated task(s) init_time -> $newInitTime"
