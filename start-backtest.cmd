@echo off
setlocal
cd /d "%~dp0"
curl.exe -fsS "http://127.0.0.1:8000/api/strategies" >nul 2>nul
if not errorlevel 1 (
    start "" "http://127.0.0.1:8000/"
    exit /b
)
if not exist ".venv\Scripts\python.exe" (
    echo Create the Python environment first. See readme.md.
    pause
    exit /b 1
)
".venv\Scripts\python.exe" -m scripts.cli serve --open
if errorlevel 1 pause
