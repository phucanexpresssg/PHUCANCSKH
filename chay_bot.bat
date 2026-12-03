@echo off
title Bot Phuc An
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo === Bot Phuc An dang chay tai http://localhost:8000 (dong cua so nay de tat bot) ===
py -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
