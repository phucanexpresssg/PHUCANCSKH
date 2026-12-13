@echo off
chcp 65001 >nul
rem Chay tu ban sao trong TEMP de khong bi loi khi file nay bi ghi de luc cap nhat
if not "%~1"=="--tmp" (
  copy /y "%~f0" "%TEMP%\phucan_cap_nhat.bat" >nul
  call "%TEMP%\phucan_cap_nhat.bat" --tmp "%~dp0"
  exit /b
)
cd /d "%~2"
echo === CAP NHAT BOT PHUC AN ===
where git >nul 2>nul
if errorlevel 1 (
  echo LOI: may chua cai Git. Tai va cai tai: https://git-scm.com/download/win
  echo Cai xong chay lai file cap_nhat.bat
  pause
  exit /b
)
if not exist .git (
  git init -q
  git remote add origin https://github.com/phucanexpresssg/PHUCANCSKH.git
)
echo Dang tai ban moi tu GitHub...
git fetch -q origin main
if errorlevel 1 (
  echo LOI: khong tai duoc ban moi. Kiem tra mang, hoac dang nhap GitHub khi duoc hoi.
  pause
  exit /b
)
git reset -q --hard origin/main
echo Da lay ban moi. File .env, du lieu va ngrok/cloudflared duoc giu nguyen.
py -m pip install -q -r requirements.txt
echo Dang khoi dong lai bot...
rem tat ca cua so bot cu (ca vong tu khoi dong lai) roi moi chay ban moi
taskkill /FI "WINDOWTITLE eq Bot Phuc An*" /T /F >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8000 " ^| findstr LISTENING') do taskkill /pid %%p /f >nul 2>nul
timeout /t 2 /nobreak >nul
start "Bot Phuc An" /min chay_bot.bat
echo === XONG. Bot da chay ban moi nhat. ===
timeout /t 5 >nul
