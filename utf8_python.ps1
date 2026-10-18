param(
    [string]$PythonExe = "E:\Python\Python313\python.exe",
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$PythonArgs
)

. (Join-Path $PSScriptRoot "utf8_bootstrap.ps1")
Initialize-Utf8Console

if (-not (Test-Path $PythonExe)) {
    $PythonExe = "python.exe"
}

& $PythonExe -X utf8 @PythonArgs
exit $LASTEXITCODE
