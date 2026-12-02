# InkDock: one-command install on Windows 10/11 (PowerShell, no admin needed for this script).
#
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Kindle pw3
#   powershell -ExecutionPolicy Bypass -File install.ps1 -Kindle pw5 -Lat 48.85 -Lon 2.35 -TimeZone Europe/Paris -Units metric -Autostart -App
#
# What it does:
#   1. finds Python 3.11+ (the "py" launcher or python.exe), makes .venv\ and installs requirements-pc.txt into it
#   2. python -m inkdock setup ...   -> config.toml, secrets\ (token + cable certificate), dist\ (what you copy to the Kindle)
#   3. -Autostart: a Startup-folder entry that runs the server whenever the Kindle is plugged in (scripts\install-autostart.ps1)
#   4. -App:       "InkDock" shortcuts (Start menu + Desktop) that open the control panel (scripts\make-windows-app.ps1)
# The two one-time ADMIN steps (USB network driver, cable address + firewall rule) are printed at the end; run them yourself.
# Safe to run again: config.toml, the token and the certificate are kept; dist\ is rebuilt.
param(
    [string]$Kindle = "",
    [double]$Lat = [double]::NaN,
    [double]$Lon = [double]::NaN,
    [string]$TimeZone = "",
    [ValidateSet("", "metric", "imperial")][string]$Units = "",
    [ValidateSet("landscape", "portrait")][string]$Orientation = "landscape",
    [switch]$Autostart,
    [switch]$App,
    [switch]$Models
)
$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

function Find-Python {
    foreach ($v in @("3.13", "3.12", "3.11")) {
        if (Get-Command py -ErrorAction SilentlyContinue) {
            & py "-$v" -c "import sys" 2>$null
            if ($LASTEXITCODE -eq 0) { return @("py", "-$v") }
        }
    }
    $p = Get-Command python -ErrorAction SilentlyContinue
    if ($p) {
        & $p.Source -c "import sys; sys.exit(sys.version_info < (3, 11))" 2>$null
        if ($LASTEXITCODE -eq 0) { return @($p.Source) }
    }
    return $null
}

$py = Find-Python
if (-not $py) { throw "Python 3.11 or newer is needed: install it from https://www.python.org/downloads/ (tick 'Add python.exe to PATH') or the Microsoft Store, then run this again." }
$venvPy = Join-Path $PSScriptRoot ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "==> creating .venv"
    if ($py.Count -gt 1) { & $py[0] $py[1] -m venv .venv } else { & $py[0] -m venv .venv }
}
Write-Host "==> installing dependencies (requirements-pc.txt)"
& $venvPy -m pip install --quiet --upgrade pip
& $venvPy -m pip install --quiet -r requirements-pc.txt
if ($LASTEXITCODE -ne 0) { throw "pip install failed" }

if ($Models) { & $venvPy -m inkdock models; exit 0 }

$setup = @("-m", "inkdock", "setup", "--orientation", $Orientation)
if ($Kindle) { $setup += @("--kindle", $Kindle) }
if (-not [double]::IsNaN($Lat) -and -not [double]::IsNaN($Lon)) { $setup += @("--lat", "$Lat", "--lon", "$Lon") }
if ($TimeZone) { $setup += @("--timezone", $TimeZone) }
if ($Units) { $setup += @("--units", $Units) }
Write-Host "==> setting up"
& $venvPy @setup
if ($LASTEXITCODE -ne 0) { throw "inkdock setup failed" }

if ($Autostart) {
    Write-Host "==> start with Windows"
    & powershell -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "scripts\install-autostart.ps1")
}
if ($App) {
    Write-Host "==> InkDock shortcuts"
    & powershell -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "scripts\make-windows-app.ps1")
}
Write-Host ""
Write-Host "Done. Preview any view without a Kindle:  .venv\Scripts\python -m inkdock render weather --mock -o $env:TEMP\weather.png"
Write-Host "Full guide: docs\INSTALL.md"
