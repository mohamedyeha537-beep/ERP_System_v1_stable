@echo off
chcp 65001 >nul
title إنشاء .venv بدون تداخل ZKBioTime
cd /d "%~dp0\..\.."

echo ========================================
echo  إنشاء .venv مع تعطيل ZKBioTime مؤقتاً
echo  المجلد: %CD%
echo ========================================
echo.

REM أهم سطرين: امنع بايثون من قراءة مكتبات ZKBioTime
set "PYTHONHOME="
set "PYTHONPATH="

REM أخرج ZKBioTime من PATH لهذه النافذة فقط
powershell -NoProfile -Command ^
  "$p = ($env:PATH -split ';' | Where-Object { $_ -and ($_ -notmatch 'ZKBioTime') }) -join ';'; Set-Content -Path '%TEMP%\pos2_clean_path.txt' -Value $p -Encoding ASCII"
for /f "usebackq delims=" %%A in ("%TEMP%\pos2_clean_path.txt") do set "PATH=%%A"

echo where python:
where python
echo.
python -c "import sys; print(sys.executable); print(sys.version)"
echo.

if exist ".venv\Scripts\python.exe" (
  echo .venv موجود — سيتم حذفه وإعادة إنشائه
  rd /s /q ".venv"
)

echo إنشاء .venv ...
python -m venv .venv
if errorlevel 1 (
  echo.
  echo فشلت الطريقة العادية — تجربة المسار الكامل لـ 3.12 ...
  set "PY=%LocalAppData%\Programs\Python\Python312\python.exe"
  if not exist "%PY%" set "PY=C:\Program Files\Python312\python.exe"
  if not exist "%PY%" (
    echo لم يتم العثور على Python312
    pause
    exit /b 1
  )
  set "PYTHONHOME="
  set "PYTHONPATH="
  "%PY%" -m venv .venv
  if errorlevel 1 (
    echo فشل إنشاء .venv
    pause
    exit /b 1
  )
)

if not exist ".venv\Scripts\python.exe" (
  echo لم يظهر .venv\Scripts\python.exe
  pause
  exit /b 1
)

echo تثبيت المكتبات...
set "PYTHONHOME="
set "PYTHONPATH="
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r "tools\print_agent\requirements.txt"
if errorlevel 1 (
  echo فشل تثبيت المكتبات
  pause
  exit /b 1
)

echo.
echo ========================================
echo  تم بنجاح
echo  التالي: شغّل start-print-agent-online.bat
echo ========================================
pause
exit /b 0
