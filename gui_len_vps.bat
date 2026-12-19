@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === GUI BOT LEN VPS LINUX VA CAI DAT ===
set "ZIP=%USERPROFILE%\Desktop\chuyen_may.zip"
if not exist "%ZIP%" (
  echo LOI: chua co chuyen_may.zip tren Desktop. Chay dong_goi_chuyen_may.bat truoc.
  pause
  exit /b
)
where ssh >nul 2>nul
if errorlevel 1 (
  echo LOI: Windows chua co lenh ssh. Vao Settings - Apps - Optional features - Add a feature - OpenSSH Client.
  pause
  exit /b
)
set "IP="
if exist data\vps_ip.txt set /p IP=<data\vps_ip.txt
if "%IP%"=="" set /p IP=Nhap IP cua VPS roi Enter: 
if "%IP%"=="" exit /b
echo %IP%>data\vps_ip.txt
echo.
echo LUU Y:
echo  - Lan dau ket noi, neu hoi "Are you sure you want to continue connecting" thi go yes roi Enter.
echo  - Khi hoi password: go mat khau root cua VPS roi Enter. Luc go, man hinh KHONG hien chu nao - cu go binh thuong.
echo  - Se hoi mat khau 2 lan: 1 lan gui file, 1 lan cai dat.
echo.
echo [1/2] Dang gui chuyen_may.zip len VPS...
scp "%ZIP%" root@%IP%:/root/chuyen_may.zip
if errorlevel 1 (
  echo LOI: khong gui duoc file. Kiem tra IP, mat khau root, roi chay lai.
  pause
  exit /b
)
echo [2/2] Dang cai bot tren VPS (5-15 phut, dung tat cua so nay)...
ssh -t root@%IP% "curl -fsSL https://raw.githubusercontent.com/phucanexpresssg/PHUCANCSKH/main/cai_linux.sh -o /root/cai_linux.sh && bash /root/cai_linux.sh /root/chuyen_may.zip"
echo.
echo Chup man hinh phan cuoi cua cua so nay gui nguoi ho tro neu co dong [LOI].
pause
