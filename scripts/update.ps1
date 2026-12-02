# Windows PC: bring this checkout up to date and restart the live server.
#   powershell -ExecutionPolicy Bypass -File scripts\update.ps1
# 1. git pull --ff-only (stops, changing nothing, if the checkout cannot fast-forward)
# 2. pip install -r requirements-pc.txt into .venv
# 3. inkdock doctor (prints what to compare with the other computer; it is informational)
# 4. a smoke import of the new code; if it fails the running server is left alone
# 5. stops the old 'inkdock serve --wired' processes and starts the new one with launcher.spawn_server(), the way the InkDock app does
#    (never Start-Process -WindowStyle Hidden: a server started that way had its Kindle eject refused)
# It prints the commit it started from, so a bad update can be rolled back. No elevation. Copying inkdock.sh to the Kindle is a separate,
# manual step (Menu > USB drive first); this script never touches the Kindle. The Mac equivalent is scripts/update.sh.
$ErrorActionPreference = "Stop"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root
$py = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $py)) { throw "no $py : create the venv first (python -m venv .venv ; .venv\Scripts\pip install -r requirements-pc.txt)" }

function Run-Native([scriptblock]$cmd, [string]$what) {
    & $cmd
    if ($LASTEXITCODE -ne 0) { throw "$what failed (exit $LASTEXITCODE)" }
}

$before = (git rev-parse HEAD).Trim()
"starting from commit $((git rev-parse --short HEAD).Trim())"
Run-Native { git pull --ff-only } "git pull --ff-only (the checkout cannot fast-forward; nothing was changed)"
$after = (git rev-parse HEAD).Trim()
if ($before -eq $after) { "already up to date" } else { git log --oneline "$before..$after" }

Run-Native { & $py -m pip install -q -r requirements-pc.txt } "pip install"
& $py -m inkdock doctor

& $py -c "import inkdock.hub, inkdock.__main__" 2>$null
if ($LASTEXITCODE -ne 0) {
    "the updated code does not import: NOT restarting (the running server keeps the old code)."
    "roll back with: git reset --hard $before"
    exit 1
}

Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Where-Object { $_.CommandLine -match 'inkdock serve --wired' } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force }       # the venv launcher AND its child
Start-Sleep -Seconds 2
& $py -c "from inkdock import launcher; launcher.spawn_server()"
"restarted the server (log: $root\logs\server.log; give it ~15 s, then check: netstat -ano | findstr :8443)"
"done. To roll back: git reset --hard $before, then run this script's restart lines (or the InkDock app > Restart)."
"A changed Kindle script (kindle/inkdock/inkdock.sh) still needs Menu > USB drive and a manual copy; see docs/INSTALL.md (Updating)."
