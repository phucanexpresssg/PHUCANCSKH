@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Mo duong ham Cloudflare: tim dong https://....trycloudflare.com ben duoi ===
echo (Moi lan mo lai, dia chi se doi - phai cap nhat lai PUBLIC_BASE_URL va Webhook tren Zalo)
cloudflared.exe tunnel --url http://localhost:8000
pause
