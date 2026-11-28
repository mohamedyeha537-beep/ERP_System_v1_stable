# يشغّل نسخة الديسكتوب من desktop.env دون المساس بنسخة MySQL على المنفذ 8011.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$envFile = Join-Path $PSScriptRoot "desktop.env"
if (-not (Test-Path $envFile)) {
    Write-Output "شغّل الإعداد أولاً: .venv\Scripts\python.exe tools\desktop_setup.py"
    exit 1
}
Get-Content $envFile -Encoding UTF8 | ForEach-Object {
    $line = $_.Trim()
    if (-not $line -or $line.StartsWith("#")) { return }
    $parts = $line.Split("=", 2)
    if ($parts.Length -eq 2) {
        Set-Item -Path ("Env:" + $parts[0].Trim()) -Value $parts[1]
    }
}
$env:PYTHONHOME = $null
$env:PYTHONPATH = $null
$env:PATH = (($env:PATH -split ";") | Where-Object { $_ -notmatch "ZKBioTime" }) -join ";"
$port = if ($env:POS_PORT) { $env:POS_PORT } else { "8021" }
$python = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $python)) {
    Write-Output "أنشئ البيئة أولاً على هذا الجهاز: py -3 -m venv .venv ثم pip install -r requirements.txt"
    exit 1
}
Write-Output "POS desktop: http://127.0.0.1:$port/"
Start-Process "http://127.0.0.1:$port/"
& $python (Join-Path $root "run.py")
