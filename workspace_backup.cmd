@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Run translate_images.cmd once to install the project dependencies.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m backend.backup
if errorlevel 1 pause
