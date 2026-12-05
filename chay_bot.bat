@echo off
title Bot Phuc An
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo Kiem tra thu vien...
py -m pip install -q --disable-pip-version-check -r requirements.txt
echo === Bot Phuc An dang chay tai http://localhost:8000 (dong cua so nay de tat bot) ===
:chay
py -m uvicorn app.main:app --host 127.0.0.1 --port 8000
echo.
echo Bot bi dung. Tu khoi dong lai sau 15 giay... (dong cua so nay de tat han)
timeout /t 15 /nobreak >nul
goto chay
