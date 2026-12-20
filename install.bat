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
    echo [ОШИБКА] Python 3 не найден в PATH.
    pause
    exit /b 1
)

%PY_CMD% -m pip install -r requirements.txt
if errorlevel 1 (
    echo.
    echo [ОШИБКА] Зависимости не установились.
    pause
    exit /b 1
)
echo.
echo Готово. Теперь можно запускать telegram_setup.bat или run.bat
pause
