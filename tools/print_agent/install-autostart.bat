@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

REM يضع اختصاراً في مجلد Startup لويندوز — يعمل عند كل تسجيل دخول
set "START_BAT=%~dp0start-print-agent.bat"
set "STABLE=%~dp0config.stable.json"

echo.
echo === تثبيت التشغيل التلقائي لوكيل الطباعة ===
echo.

if not exist "%START_BAT%" (
  echo [خطأ] start-print-agent.bat غير موجود
  pause
  exit /b 1
)
if not exist "%STABLE%" (
  echo [خطأ] config.stable.json غير موجود
  pause
  exit /b 1
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$startup = [Environment]::GetFolderPath('Startup'); $bat = '%START_BAT%'; $lnkPath = Join-Path $startup 'POS-PrintAgent.lnk'; $w = New-Object -ComObject WScript.Shell; $lnk = $w.CreateShortcut($lnkPath); $lnk.TargetPath = $bat; $lnk.WorkingDirectory = (Split-Path (Split-Path $bat -Parent) -Parent); $lnk.WindowStyle = 7; $lnk.Description = 'وكيل طباعة POS'; $lnk.Save(); Write-Host ('تم: ' + $lnkPath)"

echo.
echo عند كل تسجيل دخول لويندوز:
echo   1^) تُستعاد الإعدادات من config.stable.json
echo   2^) يُوقف أي وكيل قديم
echo   3^) يُشغَّل وكيل واحد فقط
echo.
echo لتغيير الإعدادات لاحقاً: عدّل الملف
echo   tools\print_agent\config.stable.json
echo ثم شغّل start-print-agent.bat
echo.
pause
exit /b 0
