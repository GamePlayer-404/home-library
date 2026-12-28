@echo off
setlocal
cd /d "%~dp0"

set "DATA_DIR=%~dp0data"
set "TMP_DIR=%DATA_DIR%\tmp"
if not exist "%TMP_DIR%" mkdir "%TMP_DIR%" >nul 2>&1
set "TEMP=%TMP_DIR%"
set "TMP=%TMP_DIR%"

set "PY_EXE=%~dp0.venv\Scripts\python.exe"
set "PYW_EXE=%~dp0.venv\Scripts\pythonw.exe"
if not exist "%PY_EXE%" (
    echo [ERROR] Local .venv not found. Please run the startup .bat launcher first.
    pause
    exit /b 1
)

echo [Home Library] Stopping running server...
"%PY_EXE%" "%~dp0run.py" --stop --quiet
timeout /t 1 /nobreak >nul

echo [Home Library] Starting server in background...
if exist "%PYW_EXE%" (
    start "" /B "%PYW_EXE%" "%~dp0run.py" --open-browser
) else (
    start "" /B "%PY_EXE%" "%~dp0run.py" --open-browser
)

"%PY_EXE%" "%~dp0run.py" --wait-ready
if errorlevel 1 (
    echo [ERROR] Server did not become ready. Check data\startup.log.
    pause
    exit /b 1
)
echo [Home Library] Restart complete: http://127.0.0.1:8765
timeout /t 2 >nul
endlocal
