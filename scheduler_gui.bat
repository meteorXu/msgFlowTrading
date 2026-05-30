@echo off
:: 以管理员身份运行 PowerShell GUI
powershell -ExecutionPolicy Bypass -WindowStyle Normal -File "%~dp0scheduler_gui.ps1" -RequireAdmin

:: 如果上面没提权成功，尝试手动提权
if errorlevel 1 (
    powershell -Command "Start-Process powershell -ArgumentList '-ExecutionPolicy Bypass -WindowStyle Normal -File \"%~dp0scheduler_gui.ps1\"' -Verb RunAs"
)