@echo off
rem One-click: re-applies the Kindle USB adapter address and the firewall rule (asks for admin once).
rem Run this if the Kindle's dashboard shows no data after the cable was re-plugged.
net session >nul 2>&1 || (powershell -NoProfile -Command "Start-Process -Verb RunAs -FilePath '%~f0'" & exit /b)
cd /d "%~dp0.."
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\wired-setup.ps1
echo.
pause
