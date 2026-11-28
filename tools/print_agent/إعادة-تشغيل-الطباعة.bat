@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

set "ROLE="
if exist "active_role.txt" set /p ROLE=<active_role.txt
if /I "%ROLE%"=="" set "ROLE=kds"

echo.
echo إعادة تشغيل وكيل الطباعة ^(دور=%ROLE%^)...
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Get-CimInstance Win32_Process | Where-Object { ($_.Name -eq 'python.exe' -and $_.CommandLine -match 'print_agent\.py') -or ($_.Name -match 'cmd' -and $_.CommandLine -match 'run-agent-loop\.bat') } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }; Start-Sleep -Seconds 2; $loop = Join-Path '%~dp0' 'run-agent-loop.bat'; $root = Split-Path (Split-Path '%~dp0' -Parent) -Parent; Start-Process -FilePath $loop -ArgumentList '%ROLE%' -WorkingDirectory $root -WindowStyle Minimized"

echo تم. الوكيل يعمل في الخلفية.
timeout /t 2 /nobreak >nul
exit /b 0
