@echo off
title PA khoi dong
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
rem --- Cong 8000 dang bi dung (thuong la 1 cua so bot khac dang chay, vd bot tu khoi dong cung Windows) ---
set "PID="
for /f "tokens=5" %%p in ('netstat -ano ^| findstr /R /C:"127.0.0.1:8000 .*LISTENING" /C:"0.0.0.0:8000 .*LISTENING"') do set "PID=%%p"
if defined PID (
  echo.
  echo !!! DANG CO 1 BOT KHAC CHAY ^(cong 8000, ma tien trinh %PID%^) - thuong la cua so bot thu nho duoi thanh tac vu
  echo     hoac bot tu khoi dong cung Windows. 2 bot khong chay cung luc duoc.
  choice /C CK /M "Tat bot dang chay kia de chay ban o thu muc nay? (C = co, K = khong)"
  if errorlevel 2 goto :eof
  taskkill /FI "WINDOWTITLE eq Bot Phuc An*" /T /F >nul 2>&1
  taskkill /PID %PID% /T /F >nul 2>&1
  timeout /t 3 /nobreak >nul
)
title Bot Phuc An
echo Kiem tra thu vien...
py -m pip install -q --disable-pip-version-check -r requirements.txt
echo === Bot Phuc An dang chay tai http://localhost:8000 (dong cua so nay de tat bot) ===
:chay
py -m uvicorn app.main:app --host 127.0.0.1 --port 8000
echo.
netstat -ano | findstr /R /C:"127.0.0.1:8000 .*LISTENING" >nul && (
  echo Da co 1 bot khac dang chay ^(vd ban moi sau khi cap nhat^). Cua so nay tu dong sau 10 giay.
  timeout /t 10 >nul
  exit
)
echo Bot bi dung. Tu khoi dong lai sau 15 giay... (dong cua so nay de tat han)
timeout /t 15 /nobreak >nul
goto chay
