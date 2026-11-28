$log = "c:\Users\PIXEL\OneDrive\Desktop\pos2\tools\print_agent\_spool_fix.log"
function Log($m){ Add-Content $log $m }
"" | Set-Content $log
Log "begin status=$((Get-Service Spooler).Status)"
# hard kill spoolsv if stuck
Get-Process spoolsv -EA SilentlyContinue | Stop-Process -Force -EA SilentlyContinue
Start-Sleep 2
sc.exe stop Spooler | Out-Null
Start-Sleep 2
Get-ChildItem "C:\Windows\System32\spool\PRINTERS\*" -EA SilentlyContinue | Remove-Item -Force -EA SilentlyContinue
sc.exe start Spooler | Out-Null
Start-Sleep 4
Log "after status=$((Get-Service Spooler).Status)"
foreach ($name in @("pasta","drinks","Xprinter XP-80")) {
  $wmi = Get-WmiObject Win32_Printer -Filter "Name='$name'"
  if ($wmi) { $wmi.WorkOffline=$false; $wmi.Put() | Out-Null }
}
Get-Printer -Name pasta,drinks,"Xprinter XP-80" | ForEach-Object { Log "$($_.Name) $($_.PortName) $($_.PrinterStatus) jobs=$($_.JobCount)" }
Log "DONE"
