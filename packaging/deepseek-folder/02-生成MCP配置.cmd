@echo off
chcp 65001 >nul
cd /d "%~dp0"
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File "%~dp0MCP\Generate-Config.ps1"
exit /b %errorlevel%
