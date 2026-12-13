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
    # Kiểm tra trạng thái / Bật-Tắt 1 chạm / Tạm dừng tự khởi động / Gỡ bỏ:
    .\scripts\install_autostart_task.ps1 -Action status
    .\scripts\install_autostart_task.ps1 -Action start -OpenBrowser
    .\scripts\install_autostart_task.ps1 -Action stop          # Tắt sạch FastAPI + Bot + Tunnel + Ollama
    .\scripts\install_autostart_task.ps1 -Action toggle        # Đang bật -> tắt sạch; đang tắt -> bật
    .\scripts\install_autostart_task.ps1 -Action pause         # Tắt sạch + tạm ngắt tự khởi động Windows
    .\scripts\install_autostart_task.ps1 -Action resume        # Bật lại tự khởi động + chạy ngay
    .\scripts\install_autostart_task.ps1 -Action restart
    .\scripts\install_autostart_task.ps1 -Action uninstall
#>

param(
    [ValidateSet("install", "start", "stop", "restart", "toggle", "pause", "resume", "status", "uninstall")]
    [string]$Action = "install",
    [ValidateSet("local", "tunnel")]
    [string]$Mode = "local",
    [string]$TaskName = "ISOAgentPlatform",
    [int]$Port = 8000,
    [int]$DelaySeconds = 15,
    [string]$OllamaModelsDir = "D:\OllamaModels",
    [switch]$StartNow,
    [switch]$KeepOllama,
    [switch]$OpenBrowser
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
$LauncherPath = Join-Path $ProjectRoot "scripts\start_local_tunnel.ps1"
$LogDir = Join-Path $ProjectRoot "outputs\logs"

function Test-TcpPortOpen {
    param([string]$TargetHost = "127.0.0.1", [int]$TargetPort = 8000, [int]$TimeoutMs = 200)
    $tcp = $null
    try {
        $tcp = New-Object System.Net.Sockets.TcpClient
        $iar = $tcp.BeginConnect($TargetHost, $TargetPort, $null, $null)
        $connected = $iar.AsyncWaitHandle.WaitOne($TimeoutMs, $false)
        if (-not $connected) { return $false }
        $tcp.EndConnect($iar)
        return $true
    } catch {
        return $false
    } finally {
        if ($tcp) {
            try { $tcp.Close() } catch {}
            try { $tcp.Dispose() } catch {}
        }
    }
}

function Test-BackendHealthy {
    if (-not (Test-TcpPortOpen -TargetHost "127.0.0.1" -TargetPort $Port -TimeoutMs 200)) {
        return $false
    }
    try {
        $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
        return ($h.status -eq "ok")
    } catch {
        return $false
    }
}

function Read-DotEnvValue {
    param([string]$Key)
    $dotEnv = Join-Path $ProjectRoot ".env"
    if (-not (Test-Path $dotEnv)) { return "" }
    $match = Get-Content -Path $dotEnv -ErrorAction SilentlyContinue | Where-Object { $_ -match "^\s*$Key\s*=" } | Select-Object -First 1
    if (-not $match) { return "" }
    $val = ($match -split "=", 2)[1].Trim()
    if ($val.Length -ge 2 -and (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'")))) {
        $val = $val.Substring(1, $val.Length - 2)
    } else {
        $val = ($val -replace '\s+#.*$', '').Trim()
    }
    return $val
}

function Get-ConfigValue {
    param([string]$Key)
    $envVal = [Environment]::GetEnvironmentVariable($Key)
    if ($envVal) { return $envVal.Trim().ToLower() }
    return (Read-DotEnvValue $Key).Trim().ToLower()
}

function Test-OllamaFatalConfigured {
    $autoOllama = Get-ConfigValue "AUTO_START_OLLAMA"
    if ($autoOllama -in @("0", "false", "no", "off")) { return $false }
    $llmProv = Get-ConfigValue "LLM_PROVIDER"
    $chatProv = Get-ConfigValue "CHAT_LLM_PROVIDER"
    $embedProv = Get-ConfigValue "EMBEDDING_PROVIDER"
    return (($llmProv -in @("ollama", "local", "local_ollama")) -or
            ($chatProv -in @("ollama", "local", "local_ollama")) -or
            ($embedProv -eq "ollama"))
}

function Show-RecentFailureLogs {
    param([switch]$IsTunnel)
    Write-Host ""
    $autoLog = Join-Path $LogDir "autostart.log"
    Write-Host "=== 20 dòng cuối autostart.log ===" -ForegroundColor Yellow
    if (Test-Path $autoLog) {
        Get-Content -Path $autoLog -Tail 20 -Encoding UTF8 -ErrorAction SilentlyContinue | ForEach-Object { Write-Host $_ }
    } else {
        Write-Host "(Chưa có $autoLog)" -ForegroundColor DarkGray
    }

    $latestErr = Get-ChildItem -Path $LogDir -Filter "backend_*.err.log" -File -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime -Descending | Select-Object -First 1
    Write-Host ""
    if ($latestErr) {
        Write-Host "=== 20 dòng cuối $($latestErr.Name) ===" -ForegroundColor Yellow
        $errLines = Get-Content -Path $latestErr.FullName -Tail 20 -Encoding UTF8 -ErrorAction SilentlyContinue
        if ($errLines) {
            $errLines | ForEach-Object { Write-Host $_ }
        } else {
            Write-Host "(Tệp $($latestErr.Name) trống)" -ForegroundColor DarkGray
        }
    } else {
        Write-Host "=== Không tìm thấy backend_*.err.log ===" -ForegroundColor DarkGray
    }

    if ($IsTunnel) {
        $latestTun = Get-ChildItem -Path $LogDir -Filter "tunnel_*.log" -File -ErrorAction SilentlyContinue |
            Sort-Object LastWriteTime -Descending | Select-Object -First 1
        if ($latestTun) {
            Write-Host ""
            Write-Host "=== 20 dòng cuối $($latestTun.Name) ===" -ForegroundColor Yellow
            $tunLines = Get-Content -Path $latestTun.FullName -Tail 20 -Encoding UTF8 -ErrorAction SilentlyContinue
            if ($tunLines) {
                $tunLines | ForEach-Object { Write-Host $_ }
            } else {
                Write-Host "(Tệp $($latestTun.Name) trống)" -ForegroundColor DarkGray
            }
        }
    }
}

function Get-ActiveWatchdogMeta {
    $pidFile = Join-Path $LogDir "backend.pid"
    if (-not (Test-Path $pidFile)) { return $null }
    try {
        $pm = Get-Content -Path $pidFile -Raw -Encoding UTF8 -ErrorAction SilentlyContinue | ConvertFrom-Json
        $wpid = 0
        if ($null -eq $pm -or -not [int]::TryParse([string]$pm.wrapper_pid, [ref]$wpid) -or $wpid -le 0) {
            return $null
        }
        $wp = Get-Process -Id $wpid -ErrorAction SilentlyContinue
        if (-not $wp -or $wp.ProcessName -notmatch "^(powershell|pwsh)$") {
            return $null
        }
        try {
            $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $wpid" -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($cim -and $cim.CommandLine -and ($cim.CommandLine -notlike "*start_local_tunnel.ps1*")) {
                return $null
            }
        } catch {}
        return $pm
    } catch {
        return $null
    }
}

function Stop-IsoAgentProcesses {
    param([switch]$IncludeOllama)

    $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if ($existing) {
        try { Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue } catch {}
    }

    # Dừng launcher PowerShell, uvicorn api.main:app và cloudflared (Quick & Named Tunnel)
    $wmiProcs = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue
    foreach ($p in $wmiProcs) {
        $cmd = [string]$p.CommandLine
        if (-not $cmd) { continue }
        if ($p.ProcessId -eq $PID) { continue }
        $isLauncher = ($p.Name -match "^(powershell|pwsh)\.exe$") -and ($cmd -like "*start_local_tunnel.ps1*")
        $isUvicorn = ($cmd -like "*uvicorn*") -and ($cmd -like "*api.main:app*") -and ($cmd -like "*$Port*")
        $isTunnel = ($cmd -like "*cloudflared*") -and ($cmd -like "*127.0.0.1:$Port*" -or $cmd -like "*tunnel*run*")
        if ($isLauncher -or $isUvicorn -or $isTunnel) {
            try {
                & taskkill /PID $p.ProcessId /T /F 2>$null | Out-Null
            } catch {}
        }
    }

    # Chờ tối đa 5s để Task & cổng $Port giải phóng hoàn toàn trước khi start lại (tránh race MultipleInstances IgnoreNew)
    $swStop = [System.Diagnostics.Stopwatch]::StartNew()
    while ($swStop.Elapsed.TotalSeconds -lt 5) {
        $taskRunning = $false
        if ($existing) {
            try {
                $tCur = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
                if ($tCur -and $tCur.State -eq "Running") { $taskRunning = $true }
            } catch {}
        }
        $portBusy = Test-TcpPortOpen -TargetHost "127.0.0.1" -TargetPort $Port -TimeoutMs 100
        if (-not $taskRunning -and -not $portBusy) { break }
        Start-Sleep -Milliseconds 250
    }

    # Xóa link Quick Tunnel & PID file cũ
    foreach ($staleFile in @("tunnel_url.txt", "backend.pid")) {
        $sf = Join-Path $LogDir $staleFile
        if (Test-Path $sf) {
            Remove-Item -Path $sf -Force -ErrorAction SilentlyContinue
        }
    }

    # Dừng Ollama để giải phóng toàn bộ RAM / VRAM GPU trên laptop
    if ($IncludeOllama) {
        $ollProcs = Get-Process -ErrorAction SilentlyContinue | Where-Object {
            $_.ProcessName -in @("ollama", "ollama app", "ollama_llama_server")
        }
        foreach ($op in $ollProcs) {
            try {
                & taskkill /PID $op.Id /T /F 2>$null | Out-Null
            } catch {}
        }
    }
    # Tránh rò rỉ mã lỗi native (128) từ taskkill khi tiến trình con đã thoát sẵn
    $global:LASTEXITCODE = 0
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

    $healthOk = $false
    try {
        $h = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
        $healthOk = ($h.status -eq "ok")
        Write-Host "Health (:$Port): OK | v$($h.version) | Core=$($h.llm_provider)/$($h.active_model_pro) | Chat=$($h.chat_llm_provider)/$($h.active_model_chat) | Gateway=$($h.gateway_enabled) | DB=$($h.storage_mode)" -ForegroundColor Green
    } catch {
        Write-Host "Health (:$Port): KHÔNG PHẢN HỒI (chưa chạy)" -ForegroundColor DarkYellow
    }

    $activeMeta = Get-ActiveWatchdogMeta
    $watchdogAlive = ($null -ne $activeMeta)
    if ($watchdogAlive) {
        Write-Host "Watchdog: ACTIVE (WrapperPID=$($activeMeta.wrapper_pid), BackendPID=$($activeMeta.backend_pid), Since=$($activeMeta.started_at))" -ForegroundColor Green
    }
    if ($healthOk -and $task -and $task.State -ne "Running" -and -not $watchdogAlive) {
        Write-Host "Cảnh báo: Backend đang chạy tách rời khỏi Task Scheduler/Watchdog — chạy '.\scripts\install_autostart_task.ps1 -Action start' (gắn lại) hoặc '-Action restart' để khôi phục auto-restart." -ForegroundColor Yellow
    }

    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2
        Write-Host "Ollama (:11434): OK" -ForegroundColor Green
    } catch {
        Write-Host "Ollama (:11434): TẮT" -ForegroundColor DarkYellow
    }

    $cfAlive = $null
    try {
        $cfAlive = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.Name -like "cloudflared*" -and
            ($_.CommandLine -like "*tunnel*run*" -or $_.CommandLine -like "*127.0.0.1:$Port*")
        } | Select-Object -First 1
    } catch {}
    $urlFile = Join-Path $LogDir "tunnel_url.txt"
    $savedTunnelUrl = if (Test-Path $urlFile) { (Get-Content $urlFile -Raw).Trim() } else { "" }
    if ($cfAlive) {
        $urlSuffix = if ($savedTunnelUrl) { " -> $savedTunnelUrl" } else { "" }
        Write-Host "Cloudflare Tunnel: ACTIVE (PID=$($cfAlive.ProcessId))$urlSuffix" -ForegroundColor Green
    } elseif ($savedTunnelUrl) {
        Write-Host "Tunnel URL gần nhất (tiến trình cloudflared đang tắt): $savedTunnelUrl" -ForegroundColor Yellow
    }
    Write-Host "Thư mục log: $LogDir" -ForegroundColor DarkGray
}

switch ($Action) {
    "status" {
        Show-Status
    }
    "stop" {
        $stopOll = -not $KeepOllama
        $label = if ($stopOll) { "FastAPI + Telegram Bot + Tunnel + Ollama (giữ lịch tự khởi động)" } else { "FastAPI + Telegram Bot + Tunnel (giữ Ollama)" }
        Write-Host "Đang shut down sạch: $label..." -ForegroundColor Yellow
        Stop-IsoAgentProcesses -IncludeOllama:$stopOll
        Start-Sleep -Seconds 1
        Show-Status
    }
    "pause" {
        Write-Host "Đang shut down sạch & tạm vô hiệu hóa Task '$TaskName' (lần mở máy sau sẽ KHÔNG tự chạy)..." -ForegroundColor Yellow
        Stop-IsoAgentProcesses -IncludeOllama:(-not $KeepOllama)
        $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($existing) {
            try { Disable-ScheduledTask -TaskName $TaskName | Out-Null } catch {
                Write-Warning "Không thể vô hiệu hóa Task '$TaskName': $($_.Exception.Message)"
            }
        }
        Start-Sleep -Seconds 1
        Show-Status
    }
    "resume" {
        $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if ($existing) {
            try { Enable-ScheduledTask -TaskName $TaskName | Out-Null } catch {}
        }
        & $PSCommandPath -Action start -TaskName $TaskName -Port $Port -OpenBrowser:$OpenBrowser
    }
    "toggle" {
        if (Test-BackendHealthy) {
            Write-Host "[TOGGLE] Hệ thống ĐANG CHẠY -> thực hiện SHUT DOWN sạch..." -ForegroundColor Yellow
            & $PSCommandPath -Action stop -TaskName $TaskName -Port $Port -KeepOllama:$KeepOllama
        } else {
            Write-Host "[TOGGLE] Hệ thống ĐANG TẮT -> thực hiện KHỞI ĐỘNG..." -ForegroundColor Cyan
            $existing = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
            if (-not $existing) {
                & $PSCommandPath -Action install -Mode $Mode -TaskName $TaskName -Port $Port -OllamaModelsDir $OllamaModelsDir -StartNow -OpenBrowser:$OpenBrowser
            } else {
                & $PSCommandPath -Action start -TaskName $TaskName -Port $Port -OpenBrowser:$OpenBrowser
            }
        }
    }
    "start" {
        $task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
        if (-not $task) {
            Write-Host "Chưa có Task '$TaskName' -> tự động cài đặt chế độ '$Mode'..." -ForegroundColor Yellow
            & $PSCommandPath -Action install -Mode $Mode -TaskName $TaskName -Port $Port -OllamaModelsDir $OllamaModelsDir -StartNow -OpenBrowser:$OpenBrowser
            return
        }
        if ($task.State -eq "Disabled") {
            try { Enable-ScheduledTask -TaskName $TaskName | Out-Null } catch {}
        }
        if (Test-BackendHealthy) {
            if ($null -ne (Get-ActiveWatchdogMeta)) {
                Write-Host "Hệ thống ISO Agent đã đang chạy sẵn tại http://localhost:$Port." -ForegroundColor Green
                Show-Status
                if ($OpenBrowser) {
                    Start-Process "http://localhost:$Port"
                }
                return
            }
            Write-Host "Backend đang chạy mồ côi tại http://localhost:$Port (Watchdog đã dừng) -> kích hoạt Task '$TaskName' để gắn lại Watchdog..." -ForegroundColor Yellow
            Start-ScheduledTask -TaskName $TaskName
            for ($w = 0; $w -lt 12; $w++) {
                Start-Sleep -Seconds 1
                if ($null -ne (Get-ActiveWatchdogMeta)) { break }
            }
            Show-Status
            if ($OpenBrowser) {
                Start-Process "http://localhost:$Port"
            }
            return
        }
        $isOllamaFatal = Test-OllamaFatalConfigured
        $waitSeconds = if ($isOllamaFatal) { 65 } else { 45 }
        $launchStart = Get-Date
        Start-ScheduledTask -TaskName $TaskName
        if ($isOllamaFatal) {
            Write-Host "Đã kích hoạt Task '$TaskName'. Đang chờ Ollama (fatal) + Backend sẵn sàng (tối đa ${waitSeconds}s)..." -ForegroundColor Yellow
        } else {
            Write-Host "Đã kích hoạt Task '$TaskName'. Đang chờ Backend sẵn sàng (tối đa ${waitSeconds}s; Ollama chạy nền nếu cần)..." -ForegroundColor Yellow
        }
        $ok = $false
        $swWait = [System.Diagnostics.Stopwatch]::StartNew()
        $notRunningStreak = 0
        while ($swWait.Elapsed.TotalSeconds -lt $waitSeconds) {
            Start-Sleep -Milliseconds 500
            if (Test-BackendHealthy) { $ok = $true; break }
            if ($swWait.Elapsed.TotalSeconds -ge 4) {
                try {
                    $tNow = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
                    $tInfo = Get-ScheduledTaskInfo -TaskName $TaskName -ErrorAction SilentlyContinue
                    if ($tNow -and $tNow.State -ne "Running" -and $tInfo -and $tInfo.LastRunTime -ge $launchStart.AddSeconds(-2)) {
                        $notRunningStreak++
                        if ($notRunningStreak -ge 3) {
                            break
                        }
                    } else {
                        $notRunningStreak = 0
                    }
                } catch {}
            }
        }
        $argStr = ($task.Actions | Select-Object -First 1).Arguments
        $isTunnel = -not ($argStr -like "*-LocalOnly*")
        if ($ok -and $isTunnel) {
            $urlFile = Join-Path $LogDir "tunnel_url.txt"
            Write-Host "Đang chờ Cloudflare Tunnel cấp link HTTPS..." -ForegroundColor Yellow
            for ($j = 0; $j -lt 16; $j++) {
                if (Test-Path $urlFile) { break }
                Start-Sleep -Seconds 1
            }
            if (Test-Path $urlFile) {
                $pubUrl = (Get-Content $urlFile -Raw).Trim()
                if ($pubUrl) {
                    try { Set-Clipboard -Value $pubUrl } catch {}
                    Write-Host ">>> Link HTTPS công khai (đã copy vào Clipboard): $pubUrl" -ForegroundColor Green
                }
            }
        }
        Show-Status
        if ($ok -and $OpenBrowser) {
            Start-Process "http://localhost:$Port"
        }
        if (-not $ok) {
            $elapsedSec = [math]::Round($swWait.Elapsed.TotalSeconds, 1)
            $tFailInfo = Get-ScheduledTaskInfo -TaskName $TaskName -ErrorAction SilentlyContinue
            $tFailTask = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
            $resDec = if ($tFailInfo) { $tFailInfo.LastTaskResult } else { "unknown" }
            $resHex = if ($tFailInfo) { "0x{0:X8}" -f ([uint32]$tFailInfo.LastTaskResult) } else { "n/a" }
            $tState = if ($tFailTask) { $tFailTask.State } else { "unknown" }
            Write-Host "[ERROR] Chưa thấy /health phản hồi sau ${elapsedSec}s (TaskState=$tState, LastTaskResult=$resDec [$resHex])." -ForegroundColor Red
            Show-RecentFailureLogs -IsTunnel:$isTunnel
            exit 1
        }
    }
    "restart" {
        # Giữ Ollama ấm để restart nhanh (~5 giây), trừ khi caller muốn tắt hẳn qua -Action stop
        Stop-IsoAgentProcesses
        Start-Sleep -Seconds 1
        & $PSCommandPath -Action start -TaskName $TaskName -Port $Port -OpenBrowser:$OpenBrowser
    }
    "uninstall" {
        Stop-IsoAgentProcesses -IncludeOllama:(-not $KeepOllama)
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
            & $PSCommandPath -Action start -TaskName $TaskName -Port $Port -OpenBrowser:$OpenBrowser
        } else {
            Show-Status
        }
    }
}
