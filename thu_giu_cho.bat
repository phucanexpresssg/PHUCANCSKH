@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
set VEXERE_HEADLESS=0
py thu_giu_cho.py
pause
