@echo off
chcp 65001 >nul
title وكيل طباعة الكاشير - مشروبات + فاتورة
cd /d "%~dp0\..\.."

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Add-Type -TypeDefinition 'using System;using System.Runtime.InteropServices;public class C{[DllImport(\"kernel32.dll\")]public static extern IntPtr GetStdHandle(int n);[DllImport(\"kernel32.dll\")]public static extern bool GetConsoleMode(IntPtr h,out uint m);[DllImport(\"kernel32.dll\")]public static extern bool SetConsoleMode(IntPtr h,uint m);}';$h=[C]::GetStdHandle(-10);$m=0;[void][C]::GetConsoleMode($h,[ref]$m);$m=$m -band (-bnot 64);$m=$m -bor 128;[void][C]::SetConsoleMode($h,$m)" >nul 2>&1

echo.
echo ========================================
echo   وكيل جهاز نقطة البيع
echo   drinks = أمر مشروبات للبار
echo   cashier = فاتورة نهائية
echo   لا تغلق هذه النافذة
echo ========================================
echo.

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Get-CimInstance Win32_Process -Filter \"Name='python.exe'\" | Where-Object { $_.CommandLine -match 'print_agent' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }" >nul 2>&1
timeout /t 1 /nobreak >nul

if not exist "tools\print_agent\config_pos_cashier.json" (
  echo [خطأ] ملف config_pos_cashier.json غير موجود
  pause
  exit /b 1
)
copy /Y "tools\print_agent\config_pos_cashier.json" "tools\print_agent\config.json" >nul
echo تم تطبيق config_pos_cashier.json → config.json
echo السيرفر: https://baytak.baytak.ly/
echo طابعة الكاشير: POS-80 ^(drinks + cashier^)
echo.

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
