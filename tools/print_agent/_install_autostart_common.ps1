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

# 1) اختصار Startup — يعمل عند كل تسجيل دخول ويندوز
$startupLnk = Join-Path $startup $ShortcutName
$s = $w.CreateShortcut($startupLnk)
$s.TargetPath = $loopBat
$s.Arguments = $Role
$s.WorkingDirectory = $repoRoot
$s.WindowStyle = 7
$s.Description = "Baytak print agent ($Role) — auto start"
$s.Save()
Write-Host "Startup: $startupLnk"

# 2) مهمة مجدولة عند تسجيل الدخول — أوثق من اختصار Startup وحده
$taskName = "Baytak-PrintAgent-$Role"
try {
  Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
} catch {}
$action = New-ScheduledTaskAction -Execute $loopBat -Argument $Role -WorkingDirectory $repoRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet `
  -AllowStartIfOnBatteries `
  -DontStopIfGoingOnBatteries `
  -StartWhenAvailable `
  -RestartCount 3 `
  -RestartInterval (New-TimeSpan -Minutes 1) `
  -ExecutionTimeLimit (New-TimeSpan -Days 0)
$principal = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Limited
Register-ScheduledTask `
  -TaskName $taskName `
  -Action $action `
  -Trigger $trigger `
  -Settings $settings `
  -Principal $principal `
  -Description "وكيل طباعة بيتَك ($Role) — تشغيل تلقائي بعد فتح/إعادة تشغيل الجهاز" `
  -Force | Out-Null
Write-Host "ScheduledTask: $taskName (AtLogOn)"

# 3) اختصار سطح المكتب للطوارئ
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
