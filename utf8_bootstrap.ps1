function Initialize-Utf8Console {
    try {
        & "$env:ComSpec" /d /c "chcp 65001>nul" | Out-Null
    } catch {
    }

    $env:PYTHONUTF8 = "1"
    $env:PYTHONIOENCODING = "utf-8"
    $env:PYTHONLEGACYWINDOWSSTDIO = "0"

    try {
        [Console]::InputEncoding = [System.Text.Encoding]::UTF8
    } catch {
    }
    try {
        [Console]::OutputEncoding = [System.Text.Encoding]::UTF8
    } catch {
    }
    try {
        $global:OutputEncoding = [System.Text.Encoding]::UTF8
    } catch {
    }
}

function Set-Utf8ProcessEnvironment {
    param(
        [Parameter(Mandatory = $true)]
        [System.Diagnostics.ProcessStartInfo]$ProcessStartInfo
    )

    try {
        $ProcessStartInfo.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    } catch {
    }
    try {
        $ProcessStartInfo.StandardErrorEncoding = [System.Text.Encoding]::UTF8
    } catch {
    }

    $ProcessStartInfo.Environment["PYTHONUTF8"] = "1"
    $ProcessStartInfo.Environment["PYTHONIOENCODING"] = "utf-8"
    $ProcessStartInfo.Environment["PYTHONLEGACYWINDOWSSTDIO"] = "0"
}
