@echo off
chcp 65001 >nul
setlocal
set "DICH=C:\PhucAnBot"
set "NGUON=%~dp0"
set "TAI=%TEMP%\phucan_cai"
if not exist "%TAI%" mkdir "%TAI%"
echo === CAI BOT PHUC AN LEN VPS (thu muc %DICH%) ===
set "PATH=%PATH%;C:\Program Files\Git\cmd"
where py >nul 2>nul
if errorlevel 1 (
  echo [1/6] Dang tai va cai Python 3.12...
  powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol='Tls12'; Invoke-WebRequest -UseBasicParsing -Uri 'https://www.python.org/ftp/python/3.12.8/python-3.12.8-amd64.exe' -OutFile '%TAI%\python.exe'"
  "%TAI%\python.exe" /quiet InstallAllUsers=1 PrependPath=1 Include_launcher=1
) else echo [1/6] Da co Python.
where git >nul 2>nul
if errorlevel 1 (
  echo [2/6] Dang tai va cai Git...
  powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol='Tls12'; Invoke-WebRequest -UseBasicParsing -Uri 'https://github.com/git-for-windows/git/releases/download/v2.47.1.windows.1/Git-2.47.1-64-bit.exe' -OutFile '%TAI%\git.exe'"
  "%TAI%\git.exe" /VERYSILENT /NORESTART
) else echo [2/6] Da co Git.
where py >nul 2>nul
if errorlevel 1 if exist C:\Windows\py.exe set "PATH=%PATH%;C:\Windows"
where py >nul 2>nul
if errorlevel 1 (
  echo LOI: chua cai duoc Python. Dong cua so nay, chay lai cai_vps.bat. Neu van loi, chup man hinh gui nguoi ho tro.
  pause
  exit /b
)
where git >nul 2>nul
if errorlevel 1 (
  echo LOI: chua cai duoc Git. Dong cua so nay, chay lai cai_vps.bat. Neu van loi, chup man hinh gui nguoi ho tro.
  pause
  exit /b
)
if not exist "%DICH%\.git" (
  echo [3/6] Dang tai bot tu GitHub - neu hien cua so dang nhap GitHub thi dang nhap tai khoan GitHub cua nha xe...
  git clone https://github.com/phucanexpresssg/PHUCANCSKH.git "%DICH%"
  if errorlevel 1 (
    echo LOI: khong tai duoc bot tu GitHub.
    pause
    exit /b
  )
) else (
  echo [3/6] Da co bot, dang cap nhat ban moi...
  git -C "%DICH%" fetch -q origin main
  git -C "%DICH%" reset -q --hard origin/main
)
if exist "%NGUON%chuyen_may.zip" (
  echo [4/6] Dang giai nen du lieu tu may cu...
  tar -x -f "%NGUON%chuyen_may.zip" -C "%DICH%"
) else (
  echo [4/6] CHU Y: khong thay chuyen_may.zip canh file cai_vps.bat - bot se chua co .env va du lieu cu.
)
if exist "%DICH%\ngrok_cfg\ngrok.yml" (
  if not exist "%LOCALAPPDATA%\ngrok" mkdir "%LOCALAPPDATA%\ngrok"
  copy /y "%DICH%\ngrok_cfg\ngrok.yml" "%LOCALAPPDATA%\ngrok\ngrok.yml" >nul
)
if not exist "%DICH%\ngrok.exe" (
  echo Dang tai ngrok...
  powershell -NoProfile -Command "[Net.ServicePointManager]::SecurityProtocol='Tls12'; Invoke-WebRequest -UseBasicParsing -Uri 'https://bin.equinox.io/c/bNyj1mQVY4c/ngrok-v3-stable-windows-amd64.zip' -OutFile '%TAI%\ngrok.zip'"
  tar -x -f "%TAI%\ngrok.zip" -C "%DICH%"
)
cd /d "%DICH%"
echo [5/6] Dang cai thu vien va trinh duyet cho Vexere (vai phut)...
py -m pip install -q --disable-pip-version-check -r requirements.txt
py -m playwright install chromium
echo [6/6] Cai bot tu chay khi dang nhap Windows va khoi dong bot...
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
(
echo @echo off
echo start "Bot Phuc An" /min /d "%DICH%" chay_bot.bat
echo start "Ngrok" /min /d "%DICH%" mo_ngrok.bat
) > "%STARTUP%\phucan_bot.bat"
if not exist .env (
  copy .env.example .env >nul
  echo CHU Y: chua co .env - da tao file trong, phai dien ma vao C:\PhucAnBot\.env roi chay lai.
  notepad .env
)
start "Bot Phuc An" /min chay_bot.bat
start "Ngrok" /min mo_ngrok.bat
echo.
echo === XONG. Bot dang chay tren VPS. ===
echo Kiem tra: mo trinh duyet tren VPS vao http://localhost:8000/admin
echo Cua so Ngrok phai hien "Session Status  online".
pause
