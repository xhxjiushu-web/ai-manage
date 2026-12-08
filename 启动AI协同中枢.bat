@echo off
setlocal
set "APP_DIR=%~dp0"
cd /d "%APP_DIR%"

set "PY_CMD="
python --version >nul 2>nul && set "PY_CMD=python"
if not defined PY_CMD (
    py -3 --version >nul 2>nul && set "PY_CMD=py -3"
)
if not defined PY_CMD if exist "D:\pythondevelop\Python314\python.exe" (
    set "PY_CMD=D:\pythondevelop\Python314\python.exe"
)
if not defined PY_CMD (
    echo [ERROR] Python 3 not found. Please install Python 3.10+ and add it to PATH.
    pause
    exit /b 1
)

echo Starting AI-Manage v4.5 (%APP_DIR%)...
%PY_CMD% -X utf8 "%APP_DIR%web_server.py"
if errorlevel 1 (
    echo.
    echo [INFO] AI-Manage exited. Check proxy/network if it tripped.
    pause
)
