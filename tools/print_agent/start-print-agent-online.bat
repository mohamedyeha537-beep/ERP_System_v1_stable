@echo off
chcp 65001 >nul
title وكيل الطباعة أونلاين - لا تغلق هذه النافذة
cd /d "%~dp0\..\.."

REM تعطيل Quick Edit حتى لا يتجمّد الوكيل عند النقر بالماوس
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Add-Type -TypeDefinition 'using System;using System.Runtime.InteropServices;public class C{[DllImport(\"kernel32.dll\")]public static extern IntPtr GetStdHandle(int n);[DllImport(\"kernel32.dll\")]public static extern bool GetConsoleMode(IntPtr h,out uint m);[DllImport(\"kernel32.dll\")]public static extern bool SetConsoleMode(IntPtr h,uint m);}';$h=[C]::GetStdHandle(-10);$m=0;[void][C]::GetConsoleMode($h,[ref]$m);$m=$m -band (-bnot 64);$m=$m -bor 128;[void][C]::SetConsoleMode($h,$m)" >nul 2>&1

echo.
echo ========================================
echo   وكيل الطباعة — محلي + أونلاين
echo   لا تغلق هذه النافذة
echo ========================================
echo.

REM 1) أوقف أي وكيل قديم
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'print_agent' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
timeout /t 1 /nobreak >nul

REM 2) ثبّت إعدادات السيرفرين (محلي 8011 + أونلاين)
if not exist "tools\print_agent\config_online.json" (
  echo [خطأ] ملف config_online.json غير موجود
  pause
  exit /b 1
)
copy /Y "tools\print_agent\config_online.json" "tools\print_agent\config.json" >nul
echo تم تطبيق config_online.json → config.json
echo السيرفرات: http://192.168.10.82:8011/  و  https://baytak.baytak.ly/
echo طابعة المطبخ: POS-80C ^(pasta + grill — تذكرتان منفصلتان^)
echo.

REM امنع تداخل بايثون ZKBioTime على جهاز المطعم
set "PYTHONHOME="
set "PYTHONPATH="

if exist ".venv\Scripts\python.exe" (
  ".venv\Scripts\python.exe" "tools\print_agent\print_agent.py"
) else (
  echo [خطأ] لا يوجد .venv — شغّل أولاً: fix-venv-no-zkbiotime.bat
  pause
  exit /b 1
)

echo.
echo توقف الوكيل برمز %ERRORLEVEL%
pause
