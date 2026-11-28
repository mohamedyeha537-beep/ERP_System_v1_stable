$ErrorActionPreference = "Continue"
$log = "C:\Users\PIXEL\OneDrive\Desktop\pos2\tools\print_agent\usb_reset_log.txt"
"" | Set-Content $log
function L($m){ Add-Content $log $m; Write-Output $m }

try { Restart-Service Spooler -Force; L "spooler restarted" } catch { L "spooler: $($_.Exception.Message)" }

$targets = Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object {
  $_.FriendlyName -eq "Generic USB Hub" -or
  ($_.FriendlyName -eq "USB Printing Support" -and $_.InstanceId -match "VID_0416|VID_28E9")
}
foreach ($d in $targets) {
  try {
    Disable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false -ErrorAction Stop
    Start-Sleep -Milliseconds 500
    Enable-PnpDevice -InstanceId $d.InstanceId -Confirm:$false -ErrorAction Stop
    L "cycled: $($d.InstanceId)"
  } catch {
    # try remove then rescan
    try {
      pnputil /restart-device "$($d.InstanceId)" 2>&1 | ForEach-Object { L $_ }
    } catch { L "fail $($d.InstanceId): $($_.Exception.Message)" }
  }
}
Start-Sleep 2
pnputil /scan-devices 2>&1 | ForEach-Object { L $_ }
Start-Sleep 3
Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object { $_.FriendlyName -match "USB Printing Support|Generic USB Hub" } | ForEach-Object { L "$($_.Status) | $($_.FriendlyName) | $($_.InstanceId)" }
Get-PrinterPort | Where-Object { $_.Name -match "USB00" } | ForEach-Object { L "PORT $($_.Name)=$($_.Description)" }
Get-Printer -Name pasta,drinks,"Xprinter XP-80" | ForEach-Object { L "PRN $($_.Name) $($_.PortName) $($_.PrinterStatus)" }
