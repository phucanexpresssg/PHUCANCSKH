@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "NGROK_DOMAIN="
for /f "tokens=1,* delims==" %%a in ('findstr /b /c:"NGROK_DOMAIN=" .env') do set "NGROK_DOMAIN=%%b"
if "%NGROK_DOMAIN%"=="" (
  echo LOI: chua co dong NGROK_DOMAIN=... trong file .env
  pause
  exit /b
)
if not exist ngrok.exe (
  echo LOI: chua co file ngrok.exe trong thu muc bot
  pause
  exit /b
)
echo === Duong ham ngrok co dinh: https://%NGROK_DOMAIN% (dong cua so nay de tat) ===
:lap
ngrok.exe http --url=%NGROK_DOMAIN% 8000
echo Mat ket noi ngrok, tu thu lai sau 10 giay... (Ctrl+C de dung)
timeout /t 10 /nobreak >nul
goto lap
