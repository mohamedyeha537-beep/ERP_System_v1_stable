@echo off
chcp 65001 >nul
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$names = @('POS-PrintAgent.lnk','Baytak-Print-KDS.lnk','Baytak-Print-Cashier.lnk','إعادة تشغيل الطباعة.lnk'); $startup = [Environment]::GetFolderPath('Startup'); $desktop = [Environment]::GetFolderPath('Desktop'); foreach ($n in $names) { foreach ($dir in @($startup,$desktop)) { $p = Join-Path $dir $n; if (Test-Path $p) { Remove-Item $p -Force; Write-Host ('حُذف: ' + $p) } } }; Write-Host 'انتهى إزالة التشغيل التلقائي.'"
pause
