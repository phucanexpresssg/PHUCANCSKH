@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
title Khao sat giao dien Vexere
echo Cai trinh duyet tu dong (lan dau mat vai phut)...
py -m pip install -q --disable-pip-version-check playwright
py -m playwright install chromium
py xem_vexere.py %*
if exist "data\vexere_khao_sat.txt" explorer /select,"%~dp0data\vexere_khao_sat.txt"
pause
