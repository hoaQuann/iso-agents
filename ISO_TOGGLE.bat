@echo off
chcp 65001 >nul
title ISO Agent Platform - BAT / TAT 1 CHAM (Toggle)
echo ============================================================
echo   ISO AGENT PLATFORM - TOGGLE (Dang bat -> Tat | Tat -> Bat)
echo ============================================================
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install_autostart_task.ps1" -Action toggle -OpenBrowser
if errorlevel 1 (
    echo.
    echo [LOI] Thao tac Toggle that bai! Hay doc thong bao loi & log o tren.
    pause
    exit /b 1
)
echo.
echo Cua so se tu dong sau 5 giay (hoac nhan phim bat ky)...
timeout /t 5 >nul
