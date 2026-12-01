@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Mo duong ham Cloudflare: tim dong https://....trycloudflare.com ben duoi ===
echo (Moi lan mo lai, dia chi se doi - phai cap nhat lai PUBLIC_BASE_URL va Webhook tren Zalo)
set /a LAN=0
:thu_lai
set /a LAN+=1
echo.
echo --- Lan thu %LAN% ---
cloudflared.exe tunnel --url http://localhost:8000
if %LAN% GEQ 20 goto het
echo Duong ham bi ngat hoac Cloudflare dang ban (loi 429). Tu thu lai sau 30 giay... (bam Ctrl+C de dung)
timeout /t 30 /nobreak >nul
goto thu_lai
:het
echo Da thu 20 lan khong duoc. Thu lai sau, hoac chuyen sang Railway (xem HUONG_DAN.md).
pause
