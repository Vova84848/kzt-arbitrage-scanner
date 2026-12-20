@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

set "PY_CMD="
py -3 --version >nul 2>nul
if not errorlevel 1 (
    set "PY_CMD=py -3"
) else (
    python --version >nul 2>nul
    if not errorlevel 1 (
        set "PY_CMD=python"
    )
)

if "%PY_CMD%"=="" (
    echo [ERROR] Python 3 not found in PATH.
    pause
    exit /b 1
)

%PY_CMD% main.py %*
if errorlevel 1 (
    echo.
    echo [ERROR] Scanner stopped with an error.
)
pause
