@echo off
chcp 65001 >nul
setlocal EnableExtensions
cd /d "%~dp0\..\.."

set "ROLE=%~1"
if /I "%ROLE%"=="" set "ROLE=kds"
if /I "%ROLE%"=="kitchen" set "ROLE=kds"
if /I "%ROLE%"=="pos" set "ROLE=cashier"

if /I "%ROLE%"=="kds" (
  set "ROLE_TITLE=مطبخ KDS"
  set "SRC_CFG=tools\print_agent\config_online.json"
) else if /I "%ROLE%"=="cashier" (
  set "ROLE_TITLE=كاشير / مشروبات"
  set "SRC_CFG=tools\print_agent\config_pos_cashier.json"
) else (
  echo [خطأ] الدور غير معروف: %ROLE%
  echo استخدم: kds  أو  cashier
  pause
  exit /b 1
)

title وكيل طباعة بيتَك — %ROLE_TITLE% — لا تغلق
echo.
echo ========================================
echo   وكيل الطباعة — %ROLE_TITLE%
echo   يعمل تلقائياً — لا تغلق هذه النافذة
echo ========================================
echo.

REM تعطيل Quick Edit حتى لا يتجمّد الوكيل عند النقر بالماوس
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Add-Type -TypeDefinition 'using System;using System.Runtime.InteropServices;public class C{[DllImport(\"kernel32.dll\")]public static extern IntPtr GetStdHandle(int n);[DllImport(\"kernel32.dll\")]public static extern bool GetConsoleMode(IntPtr h,out uint m);[DllImport(\"kernel32.dll\")]public static extern bool SetConsoleMode(IntPtr h,uint m);}';$h=[C]::GetStdHandle(-10);$m=0;[void][C]::GetConsoleMode($h,[ref]$m);$m=$m -band (-bnot 64);$m=$m -bor 128;[void][C]::SetConsoleMode($h,$m)" >nul 2>&1

set "PYTHONHOME="
set "PYTHONPATH="

if not exist "%SRC_CFG%" (
  echo [خطأ] ملف الإعداد غير موجود: %SRC_CFG%
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo [خطأ] لا يوجد .venv — على الفني تشغيل fix-venv-no-zkbiotime.bat مرة واحدة
  pause
  exit /b 1
)

:loop
copy /Y "%SRC_CFG%" "tools\print_agent\config.json" >nul
echo [%date% %time%] تشغيل الوكيل ^(دور=%ROLE%^)...

REM أوقف نُسخاً قديمة لنفس الوكيل فقط
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'print_agent\.py' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
timeout /t 1 /nobreak >nul

".venv\Scripts\python.exe" "tools\print_agent\print_agent.py"
set "RC=%ERRORLEVEL%"
echo.
echo [%date% %time%] توقف الوكيل برمز %RC% — إعادة التشغيل خلال 5 ثوانٍ...
timeout /t 5 /nobreak >nul
goto loop
