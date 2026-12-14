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
set "NGROK=ngrok.exe"
if not exist ngrok.exe (
  where ngrok >nul 2>nul
  if errorlevel 1 (
    echo LOI: khong tim thay ngrok. Chep file ngrok.exe vao thu muc bot, hoac cai ngrok tu Microsoft Store.
    pause
    exit /b
  )
  set "NGROK=ngrok"
)
echo === Duong ham ngrok co dinh: https://%NGROK_DOMAIN% (dong cua so nay de tat) ===
:lap
%NGROK% http --url=%NGROK_DOMAIN% http://127.0.0.1:8000
echo Mat ket noi ngrok, tu thu lai sau 10 giay... (Ctrl+C de dung)
timeout /t 10 /nobreak >nul
goto lap
