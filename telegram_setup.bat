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

echo [1/2] Проверяю зависимости...
%PY_CMD% -m pip install -r requirements.txt
if errorlevel 1 goto :pip_fail

echo [2/2] Запускаю настройку Telegram...
%PY_CMD% telegram_setup.py
goto :end

:pip_fail
echo.
echo [ОШИБКА] Не удалось установить зависимости.
echo Попробуй открыть CMD от имени пользователя и выполнить: python -m pip install -r requirements.txt
pause
exit /b 1

:end
echo.
pause
