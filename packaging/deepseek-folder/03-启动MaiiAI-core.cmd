@echo off
setlocal
set "MAII_MCP_PROFILE=core"
cd /d "%~dp0"
start "" "%~dp0App\MaiiStudioUI.exe"
