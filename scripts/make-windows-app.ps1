# Creates a "InkDock" Start-menu + Desktop shortcut (no admin needed). It starts the server if needed and opens the control panel.
# usage (PowerShell, from the repo):  powershell -ExecutionPolicy Bypass -File scripts\make-windows-app.ps1
$repo = Split-Path -Parent $PSScriptRoot
$py = Join-Path $repo ".venv\Scripts\pythonw.exe"; if (-not (Test-Path $py)) { $py = (Get-Command pythonw.exe).Source }
$ico = Join-Path $repo ".cache\InkDock.ico"; New-Item -ItemType Directory -Force (Split-Path $ico) | Out-Null
& (Join-Path $repo ".venv\Scripts\python.exe") (Join-Path $repo "scripts\make_icon.py") $ico
$ws = New-Object -ComObject WScript.Shell
foreach ($dir in @([Environment]::GetFolderPath("Programs"), [Environment]::GetFolderPath("Desktop"))) {
  $lnk = $ws.CreateShortcut((Join-Path $dir "InkDock.lnk"))
  $lnk.TargetPath = $py; $lnk.Arguments = "-m inkdock gui"; $lnk.WorkingDirectory = $repo; $lnk.IconLocation = $ico; $lnk.Save()
}
Write-Host "InkDock shortcuts created (Start menu + Desktop). Search 'InkDock' in the Start menu."
