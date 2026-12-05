@echo off
chcp 65001 >nul
setlocal EnableExtensions
title تحديث كود POS من GitHub (جهاز الاستقبال)

echo ========================================
echo   سحب آخر كود من GitHub وإعادة تشغيل السيرفر
echo   (زر طباعة ويندوز + موظف المطبخ)
echo ========================================
echo.

REM جرّب مسارات شائعة لمجلد المشروع على جهاز الاستقبال
set "APPDIR="
if exist "%~dp0..\run.py" set "APPDIR=%~dp0.."
if not defined APPDIR if exist "C:\Users\ANS\Desktop\pos2\run.py" set "APPDIR=C:\Users\ANS\Desktop\pos2"
if not defined APPDIR if exist "C:\Users\ANS\OneDrive\Desktop\pos2\run.py" set "APPDIR=C:\Users\ANS\OneDrive\Desktop\pos2"
if not defined APPDIR if exist "%USERPROFILE%\Desktop\pos2\run.py" set "APPDIR=%USERPROFILE%\Desktop\pos2"
if not defined APPDIR if exist "%USERPROFILE%\OneDrive\Desktop\pos2\run.py" set "APPDIR=%USERPROFILE%\OneDrive\Desktop\pos2"

if not defined APPDIR (
  echo [خطأ] لم يُعثر على مجلد pos2. ضع هذا الملف داخل مجلد المشروع أو عدّل المسار.
  pause
  exit /b 1
)

cd /d "%APPDIR%"
echo المجلد: %CD%
echo.

if not exist ".venv\Scripts\python.exe" (
  echo [خطأ] .venv غير موجودة
  pause
  exit /b 1
)

echo [1/3] جلب التحديثات من GitHub...
git fetch origin feat/security-and-technical-seo
if errorlevel 1 (
  echo [خطأ] فشل git fetch — تأكد من الإنترنت ووجود git
  pause
  exit /b 1
)
git stash push -u -m "auto-stash before reception update" 2>nul
git pull --ff-only origin feat/security-and-technical-seo
if errorlevel 1 (
  echo [خطأ] فشل git pull
  pause
  exit /b 1
)

echo [2/3] إيقاف السيرفر على 8011...
for /f "tokens=5" %%P in ('netstat -ano -p TCP ^| findstr ":8011" ^| findstr LISTENING') do (
  taskkill /F /PID %%P >nul 2>&1
)
timeout /t 2 /nobreak >nul

echo [3/3] تشغيل السيرفر...
set PYTHONHOME=
set PYTHONPATH=
start "POS Server 8011" /MIN cmd /c "cd /d ""%APPDIR%"" && set PYTHONHOME=&& set PYTHONPATH=&& "".venv\Scripts\python.exe"" run.py"

echo انتظار الجاهزية...
set /a _tries=0
:wait_loop
set /a _tries+=1
powershell -NoProfile -Command "try { Invoke-WebRequest -Uri 'http://127.0.0.1:8011/auth/login' -UseBasicParsing -TimeoutSec 2 | Out-Null; exit 0 } catch { exit 1 }" >nul 2>&1
if not errorlevel 1 goto ready
if %_tries% GEQ 40 (
  echo [تحذير] السيرفر لم يرد بعد — راجع نافذة POS Server 8011
  pause
  exit /b 1
)
timeout /t 2 /nobreak >nul
goto wait_loop

:ready
echo.
echo تم التحديث. افتح المطبخ:
echo   http://192.168.10.82:8011/admin/kds
echo ستجد زر «طباعة ويندوز» بجانب «طباعة عادية».
echo.
timeout /t 6
endlocal
exit /b 0
