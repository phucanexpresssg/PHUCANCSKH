@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === DONG GOI BOT PHUC AN DE CHUYEN SANG VPS ===
echo File nay se TAT bot va ngrok tren may nay, roi gom .env + du lieu + ngrok vao 1 file zip.
echo (File zip co MAT KHAU/MA BI MAT va du lieu khach: chi chep sang VPS, KHONG gui qua Zalo/email)
choice /C CK /M "Tiep tuc? (C = co, K = khong)"
if errorlevel 2 exit /b
if not exist .env (
  echo LOI: khong thay file .env trong thu muc nay. Hay chay file nay trong thu muc bot dang chay.
  pause
  exit /b
)
echo Dang tat bot va ngrok...
taskkill /FI "WINDOWTITLE eq Bot Phuc An*" /T /F >nul 2>nul
taskkill /FI "WINDOWTITLE eq Ngrok*" /T /F >nul 2>nul
taskkill /IM ngrok.exe /F >nul 2>nul
for /f "tokens=5" %%p in ('netstat -ano ^| findstr ":8000 " ^| findstr LISTENING') do taskkill /pid %%p /f >nul 2>nul
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\phucan_bot.bat" 2>nul
timeout /t 3 /nobreak >nul
echo Dang xuat phien dang nhap Vexere (cho VPS Linux)...
set PYTHONIOENCODING=utf-8
py xuat_dang_nhap_vexere.py
if errorlevel 1 echo CHU Y: chua xuat duoc phien Vexere - sau khi cai VPS chay gui_dang_nhap_vexere.bat.
rem --- chep cau hinh ngrok (ma dang nhap ngrok) vao thu muc tam ---
if not exist ngrok_cfg mkdir ngrok_cfg
if exist "%LOCALAPPDATA%\ngrok\ngrok.yml" copy /y "%LOCALAPPDATA%\ngrok\ngrok.yml" ngrok_cfg\ngrok.yml >nul
if not exist ngrok_cfg\ngrok.yml if exist "%USERPROFILE%\.ngrok2\ngrok.yml" copy /y "%USERPROFILE%\.ngrok2\ngrok.yml" ngrok_cfg\ngrok.yml >nul
if not exist ngrok_cfg\ngrok.yml if exist "%USERPROFILE%\AppData\Local\ngrok\ngrok.yml" copy /y "%USERPROFILE%\AppData\Local\ngrok\ngrok.yml" ngrok_cfg\ngrok.yml >nul
set "DS=.env data ngrok_cfg"
if exist ngrok.exe set "DS=%DS% ngrok.exe"
set "ZIP=%USERPROFILE%\Desktop\chuyen_may.zip"
if exist "%ZIP%" del "%ZIP%"
echo Dang nen du lieu (co the mat 1-2 phut)...
tar -a -c -f "%ZIP%" %DS%
if errorlevel 1 (
  echo LOI: nen that bai. Chup man hinh cua so nay gui nguoi ho tro.
  pause
  exit /b
)
del data\vexere_state.json 2>nul
if not exist ngrok_cfg\ngrok.yml echo CHU Y: khong tim thay cau hinh ngrok - tren VPS se phai dang nhap ngrok lai.
if not exist ngrok.exe echo CHU Y: khong co ngrok.exe trong thu muc bot - tren VPS cai_vps.bat se tu tai ngrok.
echo.
echo === XONG: file chuyen_may.zip nam tren Desktop ===
echo Buoc tiep: VPS Linux - chay gui_len_vps.bat. VPS Windows - chep chuyen_may.zip va cai_vps.bat sang VPS.
echo Bot tren may nay DA TAT va se khong tu chay khi bat may nua (de khong tra loi trung voi VPS).
explorer /select,"%ZIP%"
pause
