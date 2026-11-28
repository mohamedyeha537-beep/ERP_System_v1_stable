@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"

echo.
echo ========================================
echo   تثبيت مرة واحدة — جهاز المطبخ ^(KDS^)
echo ========================================
echo.

if not exist "config_online.json" (
  echo [خطأ] config_online.json غير موجود
  pause
  exit /b 1
)
if not exist "run-agent-loop.bat" (
  echo [خطأ] run-agent-loop.bat غير موجود
  pause
  exit /b 1
)
if not exist "..\..\.venv\Scripts\python.exe" (
  echo [خطأ] لا يوجد .venv في Desktop\pos2
  echo على الفني أولاً: fix-venv-no-zkbiotime.bat ثم تثبيت requirements.txt
  pause
  exit /b 1
)

echo سيتم:
echo   1^) تشغيل تلقائي عند كل تسجيل دخول لويندوز
echo   2^) اختصار «إعادة تشغيل الطباعة» على سطح المكتب
echo   3^) تشغيل الوكيل الآن
echo.
pause

powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0_install_autostart_common.ps1" -Role kds -ShortcutName "Baytak-Print-KDS.lnk" -AgentDir "%~dp0"
if errorlevel 1 (
  echo [خطأ] فشل التثبيت
  pause
  exit /b 1
)

echo.
echo ========================================
echo   انتهى. لا تشغّل هذا الملف مرة أخرى.
echo   الموظف: يفتح الجهاز فقط — الطباعة تعمل وحدها.
echo ========================================
echo.
pause
exit /b 0
