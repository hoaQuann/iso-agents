@echo off
chcp 65001 >nul
title ISO Agent Platform - BAT HE THONG (Local)
echo ============================================================
echo   BAT ISO AGENT PLATFORM (Ollama + Web UI + Telegram Bot)
echo ============================================================
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install_autostart_task.ps1" -Action install -Mode local -StartNow -OpenBrowser
if errorlevel 1 (
    echo.
    echo [LOI] Khoi dong ISO Agent that bai! Hay doc thong bao loi & log o tren.
    pause
    exit /b 1
)
echo.
echo Cua so se tu dong sau 5 giay (hoac nhan phim bat ky)...
timeout /t 5 >nul
