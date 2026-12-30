@echo off
cd /d "%~dp0"
python sync_app.py
if errorlevel 1 pause
