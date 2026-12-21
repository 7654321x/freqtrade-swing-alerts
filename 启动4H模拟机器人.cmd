@echo off
setlocal
cd /d "%~dp0"
".venv\Scripts\python.exe" -B -X utf8 -m freqtrade trade --config user_data/config-swing4h-dryrun.json --dry-run
if errorlevel 1 pause
