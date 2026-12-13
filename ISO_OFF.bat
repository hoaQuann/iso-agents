@echo off
chcp 65001 >nul
title ISO Agent Platform - SHUT DOWN SACH
echo ============================================================
echo   SHUT DOWN ISO AGENT (FastAPI + Bot + Tunnel + Ollama)
echo   * Giu nguyen lich Task Scheduler tu chay lan mo may sau *
echo ============================================================
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install_autostart_task.ps1" -Action stop
if errorlevel 1 (
    echo.
    echo [LOI] Tat dich vu gap loi! Hay doc thong bao o tren.
    pause
    exit /b 1
)
echo.
echo Da tat sach toan bo dich vu va giai phong RAM/GPU.
echo Cua so se tu dong sau 5 giay (hoac nhan phim bat ky)...
timeout /t 5 >nul
