@echo off
chcp 65001 >nul
title ISO Agent Platform - MO CLOUDFLARE TUNNEL (HTTPS)
echo ============================================================
echo   MO ISO AGENT RA INTERNET (Cloudflare Tunnel HTTPS)
echo ============================================================
powershell.exe -NoProfile -ExecutionPolicy Bypass -Command "$ep = Join-Path '%~dp0' '.env'; if (Test-Path $ep) { $m = Get-Content $ep | Where-Object { $_ -match '^ACCESS_PASSWORD=' } | Select-Object -First 1; $v = if ($m) { ($m -split '=',2)[1].Trim() } else { '' }; if (-not $v) { Write-Host '[CANH BAO] ACCESS_PASSWORD trong .env dang TRONG! Nen dat mat khau truoc khi gui link cong khai.' -ForegroundColor Red; Write-Host '' } }"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\install_autostart_task.ps1" -Action install -Mode tunnel -StartNow
if errorlevel 1 (
    echo.
    echo [LOI] Khoi dong Cloudflare Tunnel that bai! Hay doc thong bao loi & log o tren.
)
echo.
echo Luu y: Nhan ISO_ON.bat de quay ve che do chi Local, hoac ISO_OFF.bat de tat sach.
pause
