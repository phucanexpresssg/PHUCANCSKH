@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set VEXERE_ENABLED=1
py thu_tra_giuong.py %*
pause
