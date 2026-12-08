@echo off
chcp 65001 >nul
setlocal
set "APP_DIR=%~dp0"
cd /d "%APP_DIR%"

set "PY_CMD="
where python >nul 2>nul && set "PY_CMD=python"
if not defined PY_CMD (
    where py >nul 2>nul && set "PY_CMD=py -3"
)
if not defined PY_CMD if exist "D:\pythondevelop\Python314\python.exe" (
    set "PY_CMD=D:\pythondevelop\Python314\python.exe"
)
if not defined PY_CMD (
    echo [错误] 未检测到 Python 3，请先安装 Python 3.10+ 并勾选 Add Python to PATH。
    pause
    exit /b 1
)

echo 正在启动 AI-Manage 智能联合指挥部 (%APP_DIR%)...
%PY_CMD% -X utf8 "%APP_DIR%web_server.py"
if errorlevel 1 (
    echo.
    echo [提示] AI-Manage 已安全退出。如因代理/网络熔断退出，请检查代理后重试。
    pause
)
