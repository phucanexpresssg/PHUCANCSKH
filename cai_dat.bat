@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Cai dat thu vien cho bot Phuc An ===
py -m pip install -r requirements.txt
if not exist .env (
  copy .env.example .env >nul
  echo Da tao file .env - hay mo bang Notepad va dien ANTHROPIC_API_KEY, ADMIN_TOKEN.
)
pause
