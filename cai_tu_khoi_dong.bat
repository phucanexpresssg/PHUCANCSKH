@echo off
chcp 65001 >nul
set "BOTDIR=%~dp0"
set "BOTDIR=%BOTDIR:~0,-1%"
set "STARTUP=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
(
echo @echo off
echo start "Bot Phuc An" /min /d "%BOTDIR%" chay_bot.bat
echo if exist "%BOTDIR%\ngrok.exe" start "Ngrok" /min /d "%BOTDIR%" mo_ngrok.bat
) > "%STARTUP%\phucan_bot.bat"
echo === Da cai: bot Phuc An se tu chay moi khi bat may / dang nhap Windows ===
echo Thu muc bot: %BOTDIR%
echo Muon go bo: chay go_tu_khoi_dong.bat
pause
