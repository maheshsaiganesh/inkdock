@echo off
rem Serves the dashboard to the Kindle over the USB cable. Leave this window open (or run it at login).
rem Needs the one-time setup already done: Kindle USB driver installed + scripts\wired-setup.ps1 run once.
cd /d "%~dp0.."
.venv\Scripts\python.exe -m inkdock serve --wired
pause
