@echo off
setlocal
cd /d "%~dp0"

set "DATA_DIR=%~dp0data"
set "TMP_DIR=%DATA_DIR%\tmp"
if not exist "%TMP_DIR%" mkdir "%TMP_DIR%" >nul 2>&1
set "TEMP=%TMP_DIR%"
set "TMP=%TMP_DIR%"

set "VENV_PY=%~dp0.venv\Scripts\python.exe"
if not exist "%VENV_PY%" (
    echo [Home Library] Local .venv not found. Creating virtual environment...
    where python >nul 2>&1
    if errorlevel 1 (
        echo [ERROR] Python 3.10+ not found in PATH. Please install Python first.
        pause
        exit /b 1
    )
    python -m venv "%~dp0.venv"
    if errorlevel 1 (
        echo [ERROR] Failed to create .venv.
        pause
        exit /b 1
    )
    echo [Home Library] Installing dependencies from requirements.txt...
    "%VENV_PY%" -m pip install -r "%~dp0requirements.txt"
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies.
        pause
        exit /b 1
    )
)

"%VENV_PY%" "%~dp0run.py" --open-browser %*
if errorlevel 1 (
    echo.
    echo [ERROR] Server exited unexpectedly. Check data\startup.log for details.
    pause
    exit /b 1
)
endlocal
