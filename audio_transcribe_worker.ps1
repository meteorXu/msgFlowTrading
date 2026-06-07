$ErrorActionPreference = "Stop"

$base = Split-Path -Parent $MyInvocation.MyCommand.Path
$python = "D:\Python\Python313\python.exe"
if (-not (Test-Path $python)) {
  $python = "python"
}

$limit = 5
if ($args.Count -ge 1) {
  $limit = [int]$args[0]
}

Set-Location $base
& $python -B "$base\audio_transcribe_worker.py" --limit $limit
exit $LASTEXITCODE
