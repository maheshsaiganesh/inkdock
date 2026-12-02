@echo off
rem One-click repair for the Kindle's "There's a problem with this drive" warning. Asks for admin once.
net session >nul 2>&1 || (powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'" & exit /b)
cd /d "%~dp0.."
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\fix-kindle-drive.ps1
echo.
pause
