<#
.SYNOPSIS
    Cài đặt và quản lý Windows Task Scheduler (ISOAgentPlatform) để tự động chạy
    Ollama + FastAPI Web UI + Telegram Bot Gateway (+ tùy chọn Cloudflare Tunnel) khi đăng nhập Windows.

.EXAMPLE
    # Cài tự chạy Local (http://localhost:8000) và khởi động ngay:
    .\scripts\install_autostart_task.ps1 -Action install -Mode local -StartNow

.EXAMPLE
    # Đổi sang mở Cloudflare Quick Tunnel (tự lưu URL vào outputs\logs\tunnel_url.txt):
    .\scripts\install_autostart_task.ps1 -Action install -Mode tunnel -StartNow

.EXAMPLE
    # Kiểm tra trạng thái / Dừng sạch / Khởi động lại / Gỡ bỏ:
    .\scripts\install_autostart_task.ps1 -Action status
    .\scripts\install_autostart_task.ps1 -Action stop
    .\scripts\install_autostart_task.ps1 -Action restart
    .\scripts\install_autostart_task.ps1 -Action uninstall
#>

param(
    [ValidateSet("install", "start", "stop", "restart", "status", "uninstall")]
    [string]$Action = "install",
    [ValidateSet("local", "tunnel")]
    [string]$Mode = "local",
    [string]$TaskName = "ISOAgentPlatform",
    [int]$Port = 8000,
    [int]$DelaySeconds = 15,
    [string]$OllamaModelsDir = "D:\OllamaModels",
    [switch]$StartNow
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$LauncherPath = Join-Path $ProjectRoot "scripts\start_local_tunnel.ps1"
$LogDir = Join-Path $ProjectRoot "outputs\logs"

function Stop-IsoAgentProcesses {
    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch {}
    }

    # Dừng launcher PowerShell, uvicorn api.main:app và cloudflared trỏ đúng cổng $Port (tránh orphan process)
    $wmiProcs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
    foreach ($p in $wmiProcs) {
        $cmd = [string]$p.CommandLine
        if (-not $cmd) { continue }
        if ($p.ProcessId -eq $PID) { continue }
        if ($cmd -like "*start_local_tunnel.ps1*" -or
            ($cmd -like "*uvicorn*" -and $cmd -like "*api.main:app*" -and $cmd -like "*$Port*") -or
            ($cmd -like "*cloudflared*" -and $cmd -like "*127.0.0.1:$Port*")) {
            try {
                & taskkill /PID $p.ProcessId /T /F 2>$null | Out-Null
            } catch {}
        }
    }
}

function Show-Status {
    $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if (-not $task) {
        Write-Host "Task '$TaskName': CHƯA CÀI ĐẶT" -ForegroundColor Yellow
    } else {
        $info = Get-ScheduledTaskInfo -TaskName $TaskName
        $argStr = ($task.Actions | Select-Object -First 1).Arguments
        $modeLabel = if ($argStr -like "*-LocalOnly*") { "local (http://localhost:$Port)" } else { "tunnel (Cloudflare HTTPS)" }
        Write-Host "Task '$TaskName': $($task.State) | Chế độ: $modeLabel | Lần chạy gần nhất: $($info.LastRunTime) | LastResult: $($info.LastTaskResult)" -ForegroundColor Cyan
    }

    try {
        $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
        Write-Host "Health (:$Port): OK | v$($h.version) | Core=$($h.llm_provider)/$($h.active_model_pro) | Chat=$($h.chat_llm_provider)/$($h.active_model_chat) | Gateway=$($h.gateway_enabled) | DB=$($h.storage_mode)" -ForegroundColor Green
    } catch {
        Write-Host "Health (:$Port): KHÔNG PHẢN HỒI (chưa chạy)" -ForegroundColor DarkYellow
    }

    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2
        Write-Host "Ollama (:11434): OK" -ForegroundColor Green
    } catch {
        Write-Host "Ollama (:11434): TẮT" -ForegroundColor DarkYellow
    }

    $urlFile = Join-Path $LogDir "tunnel_url.txt"
    if (Test-Path $urlFile) {
        Write-Host "Tunnel URL gần nhất: $((Get-Content $urlFile -Raw).Trim())" -ForegroundColor Cyan
    }
    Write-Host "Thư mục log: $LogDir" -ForegroundColor DarkGray
}

switch ($Action) {
    "status" {
        Show-Status
    }
    "stop" {
        Write-Host "Đang dừng Task '$TaskName' và tiến trình backend cổng $Port..." -ForegroundColor Yellow
        Stop-IsoAgentProcesses
        Start-Sleep -Seconds 1
        Show-Status
    }
    "start" {
        $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if (-not $task) {
            Write-Error "Chưa cài đặt Task '$TaskName'. Hãy chạy: .\scripts\install_autostart_task.ps1 -Action install -StartNow"
        }
        Start-ScheduledTask -TaskName $TaskName
        Write-Host "Đã kích hoạt Task '$TaskName'. Đang chờ backend sẵn sàng..." -ForegroundColor Yellow
        $ok = $false
        for ($i = 0; $i -lt 45; $i++) {
            Start-Sleep -Seconds 1
            try {
                $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
                if ($h.status -eq "ok") { $ok = $true; break }
            } catch {}
        }
        Show-Status
        if (-not $ok) {
            Write-Warning "Chưa thấy /health phản hồi sau 45 giây. Xem log tại $LogDir\autostart.log"
        }
    }
    "restart" {
        Stop-IsoAgentProcesses
        Start-Sleep -Seconds 1
        & $PSCommandPath -Action start -TaskName $TaskName -Port $Port
    }
    "uninstall" {
        Stop-IsoAgentProcesses
        $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($existing) {
            Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
            Write-Host "Đã gỡ bỏ Task '$TaskName' thành công." -ForegroundColor Green
        } else {
            Write-Host "Task '$TaskName' chưa tồn tại." -ForegroundColor DarkGray
        }
    }
    "install" {
        if (-not (Test-Path $LauncherPath)) {
            Write-Error "Không tìm thấy $LauncherPath"
        }
        New-Item -ItemType Directory -Force -Path $LogDir | Out-Null

        # Đọc chế độ & lắp tham số PowerShell an toàn
        $psArgs = "-NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$LauncherPath`" -Port $Port -OllamaModelsDir `"$OllamaModelsDir`" -Background"
        if ($Mode -eq "local") {
            $psArgs += " -LocalOnly"
        }

        $currentUser = "$env:USERDOMAIN\$env:USERNAME"
        $taskAction = New-ScheduledTaskAction -Execute "powershell.exe" -Argument $psArgs -WorkingDirectory $ProjectRoot
        $taskTrigger = New-ScheduledTaskTrigger -AtLogOn -User $currentUser
        if ($DelaySeconds -gt 0) {
            $taskTrigger.Delay = "PT${DelaySeconds}S"
        }
        $taskPrincipal = New-ScheduledTaskPrincipal -UserId $currentUser -LogonType Interactive -RunLevel Limited
        $taskSettings = New-ScheduledTaskSettingsSet `
            -AllowStartIfOnBatteries `
            -DontStopIfGoingOnBatteries `
            -StartWhenAvailable `
            -ExecutionTimeLimit ([TimeSpan]::Zero) `
            -MultipleInstances IgnoreNew `
            -RestartCount 3 `
            -RestartInterval (New-TimeSpan -Minutes 1)

        Stop-IsoAgentProcesses
        $desc = "ISO Agent Platform v0.3.0 — Auto-start Ollama + FastAPI Web UI + Telegram Gateway (Mode=$Mode, Port=$Port)"
        $null = Register-ScheduledTask `
            -TaskName $TaskName `
            -Action $taskAction `
            -Trigger $taskTrigger `
            -Principal $taskPrincipal `
            -Settings $taskSettings `
            -Description $desc `
            -Force

        Write-Host "Đã đăng ký Windows Scheduled Task '$TaskName' (User=$currentUser, Trigger=AtLogOn +${DelaySeconds}s, Mode=$Mode, BatterySafe=True, TimeLimit=Unlimited)." -ForegroundColor Green

        if ($StartNow) {
            & $PSCommandPath -Action start -TaskName $TaskName -Port $Port
        } else {
            Show-Status
        }
    }
}
