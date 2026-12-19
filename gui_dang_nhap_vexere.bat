@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo === GUI PHIEN DANG NHAP VEXERE LEN VPS ===
echo (Truoc do: chay xem_vexere.bat, dang nhap Vexere, roi DONG trinh duyet do lai)
set "IP="
if exist data\vps_ip.txt set /p IP=<data\vps_ip.txt
if "%IP%"=="" set /p IP=Nhap IP cua VPS roi Enter: 
if "%IP%"=="" exit /b
echo %IP%>data\vps_ip.txt
py xuat_dang_nhap_vexere.py
if errorlevel 1 (
  pause
  exit /b
)
echo Go mat khau root cua VPS khi duoc hoi (2 lan, man hinh khong hien chu khi go).
scp -o StrictHostKeyChecking=accept-new data\vexere_state.json root@%IP%:/opt/phucan-bot/data/vexere_state.json
set "KQ=%errorlevel%"
del data\vexere_state.json 2>nul
if not "%KQ%"=="0" (
  echo LOI: khong gui duoc len VPS.
  pause
  exit /b
)
ssh -o StrictHostKeyChecking=accept-new -t root@%IP% "cd /opt/phucan-bot && systemctl stop phucan-bot && .venv/bin/python nhap_dang_nhap_vexere.py; systemctl start phucan-bot"
pause
