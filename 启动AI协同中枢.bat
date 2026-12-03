@echo off
chcp 65001 >nul
title AI-Manage 联合指挥部
echo 正在启动 AI-Manage 联合指挥部（强制代理守卫已启用）...
"D:\pythondevelop\Python314\python.exe" -X utf8 "D:\ai-manage\web_server.py"
echo.
pause
