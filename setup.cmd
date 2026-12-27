@echo off
rem MultiTool kurucusu (Windows). Secenekler: -Reinstall -Offline -NoBrowser
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0setup.ps1" %*
pause
