# Windows host: performance + clock + weather (+ calendar via a snapshot). Run from PowerShell, ideally elevated
# (PresentMon's ETW session needs admin or the "Performance Log Users" group).
#   First time:  py -3.11 -m venv .venv ; .\.venv\Scripts\pip install -r requirements-pc.txt
#                .\.venv\Scripts\python -m inkdock token
#                .\.venv\Scripts\python -m inkdock cert --name <this-PC-IP-the-Kindle-will-use>
#   Edit config.toml ([location], [pc] presentmon, [server] bind/tls_cert/tls_key, [calendar] snapshot).
#   Start LibreHardwareMonitor > Options > Remote Web Server > Run (leave it on localhost).
$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
if (-not (Test-Path .\.venv\Scripts\python.exe)) { throw "Create the venv first (see header)." }
& .\.venv\Scripts\python.exe -m inkdock serve
