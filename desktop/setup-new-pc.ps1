# إعداد جهاز جديد: بيئة بايثون ثم معالج الربط بالسيرفر.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    py -3 -m venv .venv
    & $python -m pip install -r (Join-Path $root "requirements.txt")
}
& $python (Join-Path $root "tools\desktop_setup.py") @args
Write-Output "بعدها شغّل: desktop\start-desktop.ps1"
