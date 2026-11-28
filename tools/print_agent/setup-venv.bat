@echo off
setlocal EnableExtensions EnableDelayedExpansion
chcp 65001 >nul
title إعداد Python و .venv لوكيل الطباعة

set "AGENT_DIR=%~dp0"
if "%AGENT_DIR:~-1%"=="\" set "AGENT_DIR=%AGENT_DIR:~0,-1%"
cd /d "%AGENT_DIR%" || goto :die_cd

set "LOG=%AGENT_DIR%\setup-venv.log"
> "%LOG%" echo ==== setup-venv %DATE% %TIME% ====
call :log "مجلد الوكيل: %AGENT_DIR%"

echo.
echo ========================================
echo   إعداد بيئة الوكيل (مرة واحدة)
echo ========================================
echo.
echo مجلد الوكيل: %AGENT_DIR%
echo السجل: %LOG%
echo.

pushd "%AGENT_DIR%\..\.." || goto :die_root
set "ROOT=%CD%"
popd
call :log "جذر المشروع: %ROOT%"
echo جذر المشروع: %ROOT%
echo.

if not exist "%ROOT%\tools\print_agent\requirements.txt" (
  echo [خطأ] requirements.txt غير موجود تحت tools\print_agent
  call :log "فشل: لا يوجد requirements.txt"
  goto :end_fail
)

REM --- اكتشاف Python ---
set "PY_EXE="
for /f "delims=" %%I in ('py -3 -c "import sys; print(sys.executable)" 2^>nul') do set "PY_EXE=%%I"
if not defined PY_EXE (
  for /f "delims=" %%I in ('python -c "import sys; print(sys.executable)" 2^>nul') do set "PY_EXE=%%I"
)
if not defined PY_EXE (
  echo [خطأ] Python غير متاح.
  echo ثبّت من https://www.python.org/downloads/
  echo وفعّل: Add python.exe to PATH
  echo ثم أعد تشغيل الجهاز وشغّل هذا الملف مجدداً.
  call :log "فشل: لا يوجد Python"
  goto :end_fail
)

call :log "Python exe: %PY_EXE%"
echo Python: %PY_EXE%
"%PY_EXE%" --version
"%PY_EXE%" --version >> "%LOG%" 2>&1
echo.

REM اختبار وحدة venv
"%PY_EXE%" -c "import venv" >> "%LOG%" 2>&1
if errorlevel 1 (
  echo [خطأ] وحدة venv غير متوفرة في هذا التثبيت.
  echo أعد تثبيت Python 3.12 من python.org مع خيار pip/venv.
  call :log "فشل: import venv"
  goto :end_fail
)

set "VENV_DIR=%ROOT%\.venv"
if exist "%VENV_DIR%\Scripts\python.exe" (
  echo .venv موجود مسبقاً: %VENV_DIR%
  call :log ".venv موجود"
  goto :install_libs
)

echo حذف بقايا .venv تالفة إن وُجدت ...
if exist "%VENV_DIR%" rd /s /q "%VENV_DIR%" 2>nul

echo إنشاء .venv ...
call :log "إنشاء venv في %VENV_DIR%"
"%PY_EXE%" -m venv "%VENV_DIR%" >> "%LOG%" 2>&1
if errorlevel 1 (
  echo المحاولة فشلت — تجربة بدون pip ثم تثبيته لاحقاً...
  call :log "venv العادي فشل؛ تجربة --without-pip"
  if exist "%VENV_DIR%" rd /s /q "%VENV_DIR%" 2>nul
  "%PY_EXE%" -m venv --without-pip "%VENV_DIR%" >> "%LOG%" 2>&1
  if errorlevel 1 (
    echo.
    echo [خطأ] فشل إنشاء .venv
    echo جرّب يدوياً في CMD كمسؤول:
    echo   "%PY_EXE%" -m venv "C:\pos-agent-venv"
    echo ثم أخبرني بالنتيجة.
    call :log "فشل إنشاء venv"
    goto :end_fail
  )
)

if not exist "%VENV_DIR%\Scripts\python.exe" (
  echo [خطأ] لم يظهر Scripts\python.exe بعد الإنشاء
  call :log "فشل: لا يوجد Scripts\python.exe"
  goto :end_fail
)

:install_libs
echo ترقية/تثبيت pip والمكتبات ...
"%VENV_DIR%\Scripts\python.exe" -m ensurepip --upgrade >> "%LOG%" 2>&1
"%VENV_DIR%\Scripts\python.exe" -m pip install --upgrade pip >> "%LOG%" 2>&1
if errorlevel 1 (
  echo [تحذير] pip داخل venv لم يعمل — محاولة get-pip...
  call :log "ensurepip/pip فشل"
  "%PY_EXE%" -m pip install --upgrade pip >> "%LOG%" 2>&1
  "%PY_EXE%" -m pip install -r "%ROOT%\tools\print_agent\requirements.txt" --target "%VENV_DIR%\Lib\site-packages" >> "%LOG%" 2>&1
)

"%VENV_DIR%\Scripts\python.exe" -m pip install -r "%ROOT%\tools\print_agent\requirements.txt"
if errorlevel 1 (
  echo [خطأ] فشل تثبيت المكتبات — تأكد من الإنترنت وراجع السجل.
  call :log "فشل تثبيت المكتبات"
  goto :end_fail
)

echo.
echo ========================================
echo   تم الإعداد بنجاح
echo ========================================
echo .venv: %VENV_DIR%
echo التالي: شغّل start-print-agent-online.bat
call :log "نجاح"
goto :end_ok

:die_cd
echo [خطأ] تعذر فتح مجلد السكربت
pause
exit /b 1

:die_root
echo [خطأ] تعذر الصعود إلى جذر pos2
pause
exit /b 1

:log
>> "%LOG%" echo %~1
exit /b 0

:end_fail
echo.
echo راجع السجل: %LOG%
echo.
pause
exit /b 1

:end_ok
echo.
echo السجل: %LOG%
echo.
pause
exit /b 0
