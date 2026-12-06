@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
title Xuat hoi thoai Zalo OA
echo Dang tai lich su chat Zalo OA (che SDT, ten khach)... co the mat vai phut.
echo.
py xuat_hoi_thoai.py %*
echo.
if exist "data\hoi_thoai_zalo.txt" explorer /select,"%~dp0data\hoi_thoai_zalo.txt"
pause
