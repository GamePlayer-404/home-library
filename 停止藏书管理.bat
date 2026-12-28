@echo off
setlocal
cd /d "%~dp0"

set "PY_EXE=%~dp0.venv\Scripts\python.exe"
if not exist "%PY_EXE%" set "PY_EXE=python"

"%PY_EXE%" "%~dp0run.py" --stop %*
if errorlevel 1 (
    echo [WARN] Some ports may still be busy. Please check running processes.
    timeout /t 4 >nul
    exit /b 1
)
timeout /t 2 >nul
endlocal
