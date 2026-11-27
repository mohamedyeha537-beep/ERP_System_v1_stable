@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0"
title تشغيل منظومة بيتك - استقبال

echo ========================================
echo   تشغيل منظومة POS - جهاز الاستقبال
echo ========================================
echo.

REM --- 1) قاعدة البيانات MariaDB ---
sc query MariaDB | findstr /I "RUNNING" >nul 2>&1
if errorlevel 1 (
  echo [1/3] تشغيل خدمة MariaDB...
  net start MariaDB >nul 2>&1
  if errorlevel 1 (
    echo       يحتاج إذن مسؤول — ستظهر نافذة تأكيد...
    powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process -FilePath net -ArgumentList 'start','MariaDB' -Verb RunAs -Wait" >nul 2>&1
  )
  timeout /t 3 /nobreak >nul
) else (
  echo [1/3] MariaDB تعمل مسبقاً.
)

sc query MariaDB | findstr /I "RUNNING" >nul 2>&1
if errorlevel 1 (
  echo [خطأ] تعذر تشغيل MariaDB. شغّل هذا الملف كمسؤول أو افتح services.msc وابدأ MariaDB.
  pause
  exit /b 1
)

REM --- 2) سيرفر POS على 8011 ---
netstat -ano -p TCP | findstr ":8011" | findstr "LISTENING" >nul 2>&1
if errorlevel 1 (
  echo [2/3] تشغيل سيرفر POS...
  if not exist ".venv\Scripts\python.exe" (
    echo [خطأ] .venv غير موجودة في %cd%
    pause
    exit /b 1
  )
  REM نافذة منفصلة تبقى مفتوحة لسجلات السيرفر — لا تغلقها
  start "POS Server 8011" /MIN cmd /c "cd /d ""%~dp0"" && set PYTHONHOME=&& set PYTHONPATH=&& set ""PATH=%PATH:C:\ZKBioTime\Python311;=;%%"" && "".venv\Scripts\python.exe"" run.py & echo. & echo توقف السيرفر. & pause"
  echo       انتظار جاهزية المنفذ 8011...
) else (
  echo [2/3] سيرفر POS يعمل مسبقاً على 8011.
)

REM انتظار حتى يرد الموقع ^(حتى دقيقتين^)
set /a _tries=0
:wait_loop
set /a _tries+=1
powershell -NoProfile -Command "try { $r=Invoke-WebRequest -Uri 'http://127.0.0.1:8011/' -UseBasicParsing -TimeoutSec 2 -MaximumRedirection 0 -ErrorAction SilentlyContinue; exit 0 } catch { if ($_.Exception.Response) { exit 0 } else { exit 1 } }" >nul 2>&1
if not errorlevel 1 goto ready
if %_tries% GEQ 60 (
  echo [خطأ] السيرفر لم يصبح جاهزاً خلال المهلة. راجع نافذة POS Server 8011.
  pause
  exit /b 1
)
timeout /t 2 /nobreak >nul
goto wait_loop

:ready
echo [3/3] فتح المنظومة في المتصفح...
start "" "http://127.0.0.1:8011/"
echo.
echo تم. للاستقبال/المطعم من أجهزة أخرى على نفس الشبكة:
echo   http://192.168.10.82:8011/
echo   المطبخ: http://192.168.10.82:8011/admin/kds
echo.
echo ملاحظة: اترك نافذة "POS Server 8011" مفتوحة أثناء العمل.
timeout /t 5
endlocal
exit /b 0
