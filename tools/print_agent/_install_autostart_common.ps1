param(
  [Parameter(Mandatory = $true)][string]$Role,
  [Parameter(Mandatory = $true)][string]$ShortcutName,
  [Parameter(Mandatory = $true)][string]$AgentDir
)

$ErrorActionPreference = "Stop"
$loopBat = Join-Path $AgentDir "run-agent-loop.bat"
$restartBat = Join-Path $AgentDir "إعادة-تشغيل-الطباعة.bat"
$repoRoot = Split-Path (Split-Path $AgentDir -Parent) -Parent

if (-not (Test-Path $loopBat)) {
  throw "run-agent-loop.bat غير موجود"
}

$startup = [Environment]::GetFolderPath("Startup")
$desktop = [Environment]::GetFolderPath("Desktop")
$w = New-Object -ComObject WScript.Shell

$startupLnk = Join-Path $startup $ShortcutName
$s = $w.CreateShortcut($startupLnk)
$s.TargetPath = $loopBat
$s.Arguments = $Role
$s.WorkingDirectory = $repoRoot
$s.WindowStyle = 7
$s.Description = "Baytak print agent ($Role) — auto start"
$s.Save()
Write-Host "Startup: $startupLnk"

$deskLnk = Join-Path $desktop "إعادة تشغيل الطباعة.lnk"
$d = $w.CreateShortcut($deskLnk)
$d.TargetPath = $restartBat
$d.WorkingDirectory = $AgentDir
$d.WindowStyle = 1
$d.Description = "إعادة تشغيل وكيل الطباعة عند التوقّف"
$d.Save()
Write-Host "Desktop: $deskLnk"

# اكتب الدور الحالي للطوارئ
Set-Content -Path (Join-Path $AgentDir "active_role.txt") -Value $Role -Encoding ASCII

# شغّل الآن (نافذة مستقلة مصغّرة)
Start-Process -FilePath $loopBat -ArgumentList $Role -WorkingDirectory $repoRoot -WindowStyle Minimized
Write-Host "تم تشغيل الوكيل الآن."
