# Start the Kindle USB watcher automatically at login, hidden, with no admin rights needed. The watcher (`inkdock watch-usb`) starts
# the dashboard server (`inkdock serve --wired`) when a Kindle is plugged in and stops it 60 s after the Kindle is unplugged.
# Re-run this if you ever move the project folder.
#   install:    powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1
#   uninstall:  powershell -ExecutionPolicy Bypass -File scripts\install-autostart.ps1 -Remove
param([switch]$Remove, [switch]$NoStart)
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
$lnk = Join-Path ([Environment]::GetFolderPath('Startup')) 'inkdock-server.lnk'

if ($Remove) {
    Remove-Item $lnk -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -match 'inkdock (serve --wired|watch-usb)' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    "Removed the login entry and stopped the watcher and the server."
    return
}

$py = Join-Path $root '.venv\Scripts\pythonw.exe'
if (-not (Test-Path $py)) { throw "Missing $py. Create it first: python -m venv .venv ; .venv\Scripts\pip install -r requirements-pc.txt" }

$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath = $py
$s.Arguments = '-m inkdock watch-usb'
$s.WorkingDirectory = $root
$s.WindowStyle = 7                      # minimised; pythonw has no console window anyway
$s.Description = 'inkdock: runs the PC stats server while a Kindle is on the USB cable'
$s.Save()
"Login entry written: $lnk"

if (-not $NoStart) {
    # replace any watcher/server already running (an old always-on server would otherwise keep running with no Kindle)
    Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -match 'inkdock (serve --wired|watch-usb)' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force }
    Start-Sleep -Seconds 1
    # pythonw has no window. The watcher starts the server with launcher.spawn_server() (detached), like the InkDock app does.
    Start-Process -FilePath $py -ArgumentList '-m', 'inkdock', 'watch-usb' -WorkingDirectory $root
    "Watcher started (log: $root\logs\server.log). The server starts when a Kindle is plugged in."
}
