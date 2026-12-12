@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set VEXERE_ENABLED=1
py thu_lich_chuyen.py %*
pause
