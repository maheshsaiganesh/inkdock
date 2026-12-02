# Repairs the Windows warning "There's a problem with this drive" for the Kindle (its FAT volume was flagged as not cleanly
# unmounted). Needs admin (the .bat asks). Safe: it runs the normal Windows check on the Kindle's drive only, ejects it, and
# restarts the dashboard server that it paused so the server cannot eject the drive mid-check.
param([switch]$DryRun)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent

$vol = Get-Volume | Where-Object { $_.FileSystemLabel -eq 'Kindle' -and $_.DriveType -eq 'Removable' } | Select-Object -First 1
if (-not $vol -or -not $vol.DriveLetter) { Write-Host "No removable drive labelled 'Kindle' is mounted. Plug the Kindle in and wait for it to show up as a drive, then run this again."; exit 1 }
$d = "$($vol.DriveLetter):"
Write-Host "Kindle drive: $d  (flag before: $((fsutil dirty query $d) -join ' '))"
if ($DryRun) { Write-Host "[dry run] would stop the inkdock server, run: chkdsk $d /f, eject $d, restart the server."; exit 0 }

Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -match 'inkdock serve' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
Write-Host "Checking and repairing $d (answering N to 'convert lost chains', which just frees them) ..."
"N" | chkdsk $d /f
Write-Host "Flag after: $((fsutil dirty query $d) -join ' ')"
Write-Host "Ejecting $d ..."
(New-Object -ComObject Shell.Application).Namespace(17).ParseName("$d\").InvokeVerb("Eject")
Start-Sleep -Seconds 3
& (Join-Path $PSScriptRoot 'install-autostart.ps1')
Write-Host "Done. The Kindle is ejected; tap InkDock on it (or replug it)."
