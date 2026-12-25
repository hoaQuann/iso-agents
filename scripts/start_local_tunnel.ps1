<#
.SYNOPSIS
    Khởi chạy trọn bộ ISO Agent Platform trên máy Local:
    1) Ollama Local LLM (NVIDIA GTX 1650 4GB VRAM + 16GB RAM DDR4, lưu model tại D:\OllamaModels)
    2) FastAPI Backend + Web UI (http://localhost:8000)
    3) Cloudflare Tunnel (cấp link HTTPS công khai cho bạn bè truy cập qua Internet)

.EXAMPLE
    # Chạy Quick Tunnel miễn phí (tự tạo link https://xxxx.trycloudflare.com):
    .\scripts\start_local_tunnel.ps1

.EXAMPLE
    # Chạy Named Tunnel cố định (nếu bạn đã tạo token trên Cloudflare Zero Trust Dashboard):
    .\scripts\start_local_tunnel.ps1 -TunnelToken "eyJhIjoi..."

.EXAMPLE
    # Chỉ chạy Local không mở ra Internet (mặc định bind 127.0.0.1):
    .\scripts\start_local_tunnel.ps1 -LocalOnly

.EXAMPLE
    # Mở toàn bộ card mạng LAN (opt-in rõ ràng, nên đặt ACCESS_PASSWORD trong .env):
    .\scripts\start_local_tunnel.ps1 -LocalOnly -BindAllInterfaces
#>

param(
    [int]$Port = 8000,
    [string]$OllamaModelsDir = "D:\OllamaModels",
    [string]$TunnelToken = $env:CLOUDFLARE_TUNNEL_TOKEN,
    [switch]$LocalOnly,
    [switch]$BindAllInterfaces,
    [switch]$Background,
    [switch]$SkipOllama,
    [string]$LogDir = "",
    [int]$WatchdogIntervalSeconds = 10,
    [int]$MaxBackendRestarts = 5
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot
if (-not $LogDir) {
    $LogDir = Join-Path $ProjectRoot "outputs\logs"
}

function Write-BootLog {
    param([string]$Message, [string]$Color = "White")
    $ts = (Get-Date).ToString("yyyy-MM-dd HH:mm:ss")
    $line = "[$ts] $Message"
    if ($Background) {
        New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
        Add-Content -Path (Join-Path $LogDir "autostart.log") -Value $line -Encoding UTF8
    } else {
        Write-Host $Message -ForegroundColor $Color
    }
}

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

$script:startedOllamaProc = $null
$script:ollamaAsyncStarted = $false
$script:ollamaLoggedReady = $false
$script:isDuplicateExit = $false
$backendProc = $null
$watchedBackendPid = 0
$tunnelProc = $null
$restartFatal = $false

try {
if (-not $LocalOnly -and -not $TunnelToken) {
    $TunnelToken = Read-DotEnvValue "CLOUDFLARE_TUNNEL_TOKEN"
}
$RequireNamedTunnelRaw = if ($env:CLOUDFLARE_REQUIRE_NAMED_TUNNEL) { $env:CLOUDFLARE_REQUIRE_NAMED_TUNNEL } else { Read-DotEnvValue "CLOUDFLARE_REQUIRE_NAMED_TUNNEL" }
$RequireNamedTunnel = ($RequireNamedTunnelRaw.Trim().ToLower() -in @("1", "true", "yes", "on"))
$PublicTunnelUrl = if ($env:CLOUDFLARE_PUBLIC_URL) { $env:CLOUDFLARE_PUBLIC_URL } else { Read-DotEnvValue "CLOUDFLARE_PUBLIC_URL" }
if (-not $PublicTunnelUrl) {
    $PublicTunnelUrl = if ($env:PUBLIC_URL) { $env:PUBLIC_URL } else { Read-DotEnvValue "PUBLIC_URL" }
}
$PublicTunnelUrl = $PublicTunnelUrl.Trim().TrimEnd("/")
if (-not $LocalOnly -and $RequireNamedTunnel -and -not $TunnelToken) {
    $msg = "CLOUDFLARE_REQUIRE_NAMED_TUNNEL=true nhưng thiếu CLOUDFLARE_TUNNEL_TOKEN trong .env — từ chối mở Quick Tunnel ngẫu nhiên."
    Write-BootLog "ERROR: $msg" "Red"
    Write-Error $msg
}

function Resolve-Binary {
    param([string]$Name, [string[]]$CandidatePaths)
    $cmd = Get-Command $Name -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($p in $CandidatePaths) {
        if ($p -and (Test-Path $p)) { return $p }
    }
    return $null
}

$OllamaExe = Resolve-Binary "ollama" @(
    "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe",
    "C:\Program Files\Ollama\ollama.exe"
)
$CloudflaredExe = Resolve-Binary "cloudflared" @(
    "C:\Program Files (x86)\cloudflared\cloudflared.exe",
    "C:\Program Files\cloudflared\cloudflared.exe",
    "$env:LOCALAPPDATA\Microsoft\WinGet\Links\cloudflared.exe"
)
$VenvPython = Join-Path $ProjectRoot ".venv\Scripts\python.exe"
$UvExe = Resolve-Binary "uv" @(
    "$env:USERPROFILE\.local\bin\uv.exe",
    "$env:LOCALAPPDATA\Programs\uv\uv.exe"
)

function Get-ConfigValue {
    param([string]$Key)
    $envVal = [Environment]::GetEnvironmentVariable($Key)
    if ($envVal) { return $envVal.Trim().ToLower() }
    return (Read-DotEnvValue $Key).Trim().ToLower()
}

$LlmProvCfg = Get-ConfigValue "LLM_PROVIDER"
$ChatProvCfg = Get-ConfigValue "CHAT_LLM_PROVIDER"
$EmbedProvCfg = Get-ConfigValue "EMBEDDING_PROVIDER"
$AutoOllamaCfg = Get-ConfigValue "AUTO_START_OLLAMA"

$NeedsOllama = $true
$OllamaFatal = $false
if ($SkipOllama -or ($AutoOllamaCfg -in @("0", "false", "no", "off"))) {
    $NeedsOllama = $false
} elseif ($LlmProvCfg -eq "gemini" -and ($ChatProvCfg -in @("gemini", "auto", "")) -and $EmbedProvCfg -eq "gemini") {
    $NeedsOllama = $false
} elseif (($LlmProvCfg -in @("ollama", "local", "local_ollama")) -or ($ChatProvCfg -in @("ollama", "local", "local_ollama")) -or ($EmbedProvCfg -eq "ollama")) {
    $OllamaFatal = $true
}

if ($NeedsOllama -and -not $OllamaExe) {
    $msg = "Chưa tìm thấy ollama.exe. Hãy cài bằng: winget install Ollama.Ollama"
    if ($OllamaFatal) {
        Write-BootLog "ERROR: $msg" "Red"
        Write-Error $msg
    } else {
        Write-BootLog "WARNING: $msg (tiếp tục chạy chế độ Cloud)." "Yellow"
        $NeedsOllama = $false
    }
}
if (-not $LocalOnly -and -not $CloudflaredExe) {
    $msg = "Chưa tìm thấy cloudflared.exe. Hãy cài bằng: winget install Cloudflare.cloudflared"
    Write-BootLog "ERROR: $msg" "Red"
    Write-Error $msg
}
if (-not (Test-Path $VenvPython) -and -not $UvExe) {
    $msg = "Chưa tìm thấy .venv\Scripts\python.exe hoặc uv.exe. Hãy chạy 'uv sync' trước."
    Write-BootLog "ERROR: $msg" "Red"
    Write-Error $msg
}

# Khóa host mặc định 127.0.0.1 (chỉ bind 0.0.0.0 khi truyền switch opt-in -BindAllInterfaces)
$BindHost = "127.0.0.1"
if ($BindAllInterfaces) {
    $BindHost = "0.0.0.0"
} else {
    $configuredHost = ""
    if ($env:API_HOST) {
        $configuredHost = $env:API_HOST.Trim()
    }
    if (-not $configuredHost) {
        $configuredHost = (Read-DotEnvValue "API_HOST").Trim()
    }
    if ($configuredHost) {
        if ($configuredHost -in @("0.0.0.0", "::", "[::]", "*")) {
            Write-BootLog "WARNING: API_HOST='$configuredHost' bị khóa về 127.0.0.1 để chống lộ cổng LAN (truyền -BindAllInterfaces nếu muốn mở toàn bộ card mạng)." "Yellow"
            $BindHost = "127.0.0.1"
        } else {
            $BindHost = $configuredHost
        }
    }
}
$ProbeHost = if ($BindHost -in @("0.0.0.0", "127.0.0.1", "localhost", "::", "[::]", "::1")) { "127.0.0.1" } else { $BindHost }
$pidFile = Join-Path $LogDir "backend.pid"

function Read-BackendPidMeta {
    if (-not (Test-Path $pidFile)) { return $null }
    try {
        $raw = Get-Content -Path $pidFile -Raw -Encoding UTF8 -ErrorAction SilentlyContinue
        if (-not $raw -or -not $raw.Trim()) { return $null }
        return ($raw | ConvertFrom-Json)
    } catch {
        return $null
    }
}

function Write-BackendPidFile {
    param(
        [int]$BackendPid,
        [string]$StartedAt = "",
        [switch]$Attached
    )
    try {
        New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
        $nowIso = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ss")
        $metaHash = [ordered]@{
            wrapper_pid = $PID
            backend_pid = $BackendPid
            host        = $BindHost
            port        = $Port
            mode        = if ($LocalOnly) { "local" } else { "tunnel" }
            started_at  = if ($StartedAt) { $StartedAt } else { $nowIso }
        }
        if ($Attached) {
            $metaHash["attached_at"] = $nowIso
        }
        $metaJson = $metaHash | ConvertTo-Json -Compress
        $tmpPidFile = "$pidFile.$PID.tmp"
        Set-Content -Path $tmpPidFile -Value $metaJson -Encoding UTF8
        Move-Item -LiteralPath $tmpPidFile -Destination $pidFile -Force
    } catch {
        try {
            if ($tmpPidFile -and (Test-Path $tmpPidFile)) {
                Remove-Item -LiteralPath $tmpPidFile -Force -ErrorAction SilentlyContinue
            }
        } catch {}
    }
}

function Remove-OwnBackendPidFile {
    if (-not (Test-Path $pidFile)) { return }
    try {
        $meta = Read-BackendPidMeta
        $ownerPid = 0
        if ($null -eq $meta -or $null -eq $meta.wrapper_pid -or
            -not [int]::TryParse([string]$meta.wrapper_pid, [ref]$ownerPid) -or
            $ownerPid -ne $PID) {
            return
        }
        Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
    } catch {}
}

function Test-IsWatchdogAlive {
    param([int]$WrapperPid)
    if ($WrapperPid -le 0 -or $WrapperPid -eq $PID) { return $false }
    $wp = Get-Process -Id $WrapperPid -ErrorAction SilentlyContinue
    if (-not $wp) { return $false }
    if ($wp.ProcessName -notmatch "^(powershell|pwsh)$") { return $false }
    try {
        $cim = Get-CimInstance Win32_Process -Filter "ProcessId = $WrapperPid" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($cim -and $cim.CommandLine) {
            return ($cim.CommandLine -like "*start_local_tunnel.ps1*")
        }
    } catch {}
    return $true
}

function Resolve-LiveBackendProcess {
    param([int]$RecordedPid = 0, [int]$ListenPort = 8000)
    # 1. Ưu tiên PID thực sự đang lắng nghe trên cổng $ListenPort (tránh bám nhầm trampoline shim của uv)
    try {
        $conn = Get-NetTCPConnection -LocalPort $ListenPort -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($conn -and $conn.OwningProcess -gt 0) {
            $lp = Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue
            if ($lp -and $lp.ProcessName -match "^(python|pythonw|uv)$") {
                return $lp
            }
        }
    } catch {}
    # 2. Fallback: PID ghi trong backend.pid nếu còn sống và đúng tiến trình python/uv
    if ($RecordedPid -gt 0) {
        $rp = Get-Process -Id $RecordedPid -ErrorAction SilentlyContinue
        if ($rp -and $rp.ProcessName -match "^(python|pythonw|uv)$") {
            return $rp
        }
    }
    # 3. Fallback: quét Win32_Process khớp uvicorn api.main:app và cổng $ListenPort
    try {
        $procMatches = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.Name -match "^(python|pythonw|uv)\.exe$" -and
            $_.CommandLine -like "*uvicorn*" -and
            $_.CommandLine -like "*api.main:app*" -and
            $_.CommandLine -match "--port\s+$ListenPort(\s|$)"
        }
        $pick = $procMatches | Select-Object -Last 1
        if ($pick) {
            return (Get-Process -Id $pick.ProcessId -ErrorAction SilentlyContinue)
        }
    } catch {}
    return $null
}

function Resolve-LiveTunnelProcess {
    param([int]$ListenPort = 8000)
    try {
        $tMatch = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.Name -like "cloudflared*" -and
            ($_.CommandLine -like "*127.0.0.1:$ListenPort*" -or $_.CommandLine -like "*${ProbeHost}:$ListenPort*" -or $_.CommandLine -like "*tunnel*run*")
        } | Select-Object -First 1
        if ($tMatch) {
            return (Get-Process -Id $tMatch.ProcessId -ErrorAction SilentlyContinue)
        }
    } catch {}
    return $null
}

function Get-BackendExitState {
    param($Proc, [int]$TargetPid = 0)
    if ($null -ne $Proc) {
        try {
            $Proc.Refresh()
            if ($Proc.HasExited) {
                $code = "unknown"
                try { $code = $Proc.ExitCode } catch {}
                return @{ Exited = $true; ExitCode = $code }
            }
            return @{ Exited = $false; ExitCode = $null }
        } catch {}
    }
    if ($TargetPid -gt 0) {
        $alive = Get-Process -Id $TargetPid -ErrorAction SilentlyContinue
        if (-not $alive) {
            return @{ Exited = $true; ExitCode = "unknown" }
        }
        return @{ Exited = $false; ExitCode = $null }
    }
    try {
        $h = Invoke-RestMethod -Uri "http://${ProbeHost}:$Port/health" -TimeoutSec 3
        if ($h.status -eq "ok") {
            return @{ Exited = $false; ExitCode = $null }
        }
    } catch {}
    return @{ Exited = $true; ExitCode = "health_unreachable" }
}

function New-TimestampedLogPair {
    param([string]$Prefix)
    New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
    $stamp = (Get-Date).ToString("yyyy-MM-dd_HHmmss")
    $outPath = Join-Path $LogDir "${Prefix}_${stamp}.out.log"
    $errPath = Join-Path $LogDir "${Prefix}_${stamp}.err.log"
    $idx = 1
    while ((Test-Path $outPath) -or (Test-Path $errPath)) {
        $outPath = Join-Path $LogDir "${Prefix}_${stamp}_${idx}.out.log"
        $errPath = Join-Path $LogDir "${Prefix}_${stamp}_${idx}.err.log"
        $idx++
    }
    return @{ Out = $outPath; Err = $errPath }
}

function New-TimestampedLogPath {
    param([string]$Prefix)
    New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
    $stamp = (Get-Date).ToString("yyyy-MM-dd_HHmmss")
    $logPath = Join-Path $LogDir "${Prefix}_${stamp}.log"
    $idx = 1
    while (Test-Path $logPath) {
        $logPath = Join-Path $LogDir "${Prefix}_${stamp}_${idx}.log"
        $idx++
    }
    return $logPath
}

# Tránh khởi chạy trùng nếu backend đã hoạt động; nếu Watchdog đã chết (orphan) thì gắn lại (attach) thay vì exit 0
$attachedOrphan = $false
$alreadyHealth = $null
$orphanBackendProc = $null
$orphanBackendPid = 0
$orphanStartedAt = ""
$oldWrapperPid = 0
try {
    if (Test-TcpPortOpen -TargetHost $ProbeHost -TargetPort $Port -TimeoutMs 200) {
        $already = Invoke-RestMethod -Uri "http://${ProbeHost}:$Port/health" -TimeoutSec 2
        if ($already.status -eq "ok") {
            $existingMeta = Read-BackendPidMeta
            $recordedBackendPid = 0
            if ($null -ne $existingMeta) {
                if ($null -ne $existingMeta.wrapper_pid) {
                    [void][int]::TryParse([string]$existingMeta.wrapper_pid, [ref]$oldWrapperPid)
                }
                if ($null -ne $existingMeta.backend_pid) {
                    [void][int]::TryParse([string]$existingMeta.backend_pid, [ref]$recordedBackendPid)
                }
                if ($existingMeta.started_at) {
                    $orphanStartedAt = [string]$existingMeta.started_at
                }
            }
            if (Test-IsWatchdogAlive -WrapperPid $oldWrapperPid) {
                Write-BootLog "Backend ISO Agent đã chạy sẵn tại http://${ProbeHost}:$Port (version=$($already.version), WatchdogPID=$oldWrapperPid). Bỏ qua khởi chạy trùng." "Green"
                $script:isDuplicateExit = $true
                exit 0
            }
            $attachedOrphan = $true
            $alreadyHealth = $already
            $orphanBackendProc = Resolve-LiveBackendProcess -RecordedPid $recordedBackendPid -ListenPort $Port
            if ($orphanBackendProc) {
                $orphanBackendPid = $orphanBackendProc.Id
                if (-not $orphanStartedAt) {
                    try { $orphanStartedAt = $orphanBackendProc.StartTime.ToString("yyyy-MM-ddTHH:mm:ss") } catch {}
                }
            } elseif ($recordedBackendPid -gt 0) {
                $orphanBackendPid = $recordedBackendPid
            }
        }
    }
} catch {}

# Xóa các biến môi trường cũ có thể bị VS Code terminal cache từ trước để backend luôn đọc đúng .env mới nhất
foreach ($stalePrefix in @("GDRIVE_", "GEMINI_MODEL_", "GEMINI_FALLBACK_", "LLM_PROVIDER", "CHAT_LLM_", "CHAT_MODEL_", "CHAT_MEMORY_", "ENABLE_CHAT_TOOL_", "ENABLE_SEMANTIC_QA_", "ENABLE_PROACTIVE_STAGING_", "ENABLE_TRACE_", "TRACE_RETENTION_", "LANGFUSE_", "CORS_ALLOW_", "MAX_UPLOAD_SIZE_", "DAILY_TOKEN_", "LOCAL_BACKEND", "LOCAL_MODEL_", "OLLAMA_BASE_URL", "LLAMA_CPP_", "OLLAMA_MODEL_", "OLLAMA_NUM_CTX", "OLLAMA_KEEP_ALIVE", "ACCESS_PASSWORD", "ISO_AGENT_DRY_RUN", "ENABLE_GATEWAY", "TELEGRAM_", "GATEWAY_", "CRON_", "SANDBOX_", "ENABLE_AUTO_HOUSEKEEPING", "ENABLE_CRON_CATCHUP_", "HOUSEKEEPING_")) {
    Get-ChildItem Env: | Where-Object { $_.Name -like "$stalePrefix*" } | ForEach-Object {
        Remove-Item "Env:$($_.Name)" -ErrorAction SilentlyContinue
    }
}

# Dọn log tự chạy cũ > 14 ngày nếu chạy nền
if ($Background) {
    New-Item -ItemType Directory -Force -Path $LogDir | Out-Null
    Get-ChildItem -Path $LogDir -Filter "*.log" -File -ErrorAction SilentlyContinue |
        Where-Object { $_.LastWriteTime -lt (Get-Date).AddDays(-14) } |
        Remove-Item -Force -ErrorAction SilentlyContinue
}

# Tối ưu hóa cho GTX 1650 (4 GB VRAM) + 16 GB RAM DDR4 + ổ D:
New-Item -ItemType Directory -Force -Path $OllamaModelsDir | Out-Null
$env:OLLAMA_MODELS = $OllamaModelsDir
$env:OLLAMA_FLASH_ATTENTION = "1"
$env:OLLAMA_KV_CACHE_TYPE = "q8_0"
$env:OLLAMA_NUM_PARALLEL = "1"

Write-BootLog "==================================================================" "Cyan"
Write-BootLog " ISO AGENT PLATFORM — LOCAL AI (GTX 1650 + RAM) & CLOUDFLARE WEB" "Cyan"
Write-BootLog "==================================================================" "Cyan"

# 1. Helper kiểm tra / khởi động Ollama server trên 127.0.0.1:11434
function Test-OllamaListening {
    if (-not (Test-TcpPortOpen -TargetHost "127.0.0.1" -TargetPort 11434 -TimeoutMs 200)) {
        return $false
    }
    try {
        $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2
        return $true
    } catch {
        return $false
    }
}

function Start-OllamaAsync {
    if (-not $NeedsOllama -or -not $OllamaExe) { return }
    if (Test-OllamaListening) {
        $script:ollamaLoggedReady = $true
        Write-BootLog "[1/3] Ollama Local AI sẵn sàng (http://127.0.0.1:11434)." "Green"
        return
    }
    $alreadyServing = Get-Process -Name "ollama" -ErrorAction SilentlyContinue | Select-Object -First 1
    if (-not $alreadyServing) {
        Write-BootLog "[1/3] Kích hoạt Ollama Server bất đồng bộ ở nền (OLLAMA_MODELS=$OllamaModelsDir, không chặn FastAPI)..." "Yellow"
        try {
            $script:startedOllamaProc = Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden -PassThru
            $script:ollamaAsyncStarted = $true
        } catch {
            Write-BootLog "WARNING: Không thể khởi động Ollama ở nền: $($_.Exception.Message)" "Yellow"
        }
    } else {
        $script:ollamaAsyncStarted = $true
        Write-BootLog "[1/3] Phát hiện tiến trình Ollama đang khởi tạo ở nền (PID=$($alreadyServing.Id))." "DarkCyan"
    }
}

function Ensure-OllamaReady {
    param([switch]$Fatal)
    if (-not $NeedsOllama -or -not $OllamaExe) {
        return $false
    }
    $ollamaReady = Test-OllamaListening
    if (-not $ollamaReady) {
        Write-BootLog "[1/3] Đang khởi động Ollama Server đồng bộ (OLLAMA_MODELS=$OllamaModelsDir)..." "Yellow"
        $script:startedOllamaProc = Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden -PassThru
        $swOll = [System.Diagnostics.Stopwatch]::StartNew()
        while ($swOll.Elapsed.TotalSeconds -lt 55) {
            Start-Sleep -Milliseconds 500
            if (Test-OllamaListening) {
                $ollamaReady = $true
                break
            }
        }
    }
    if (-not $ollamaReady) {
        if ($Fatal) {
            Write-BootLog "ERROR: Không thể kết nối tới Ollama tại http://127.0.0.1:11434 sau 55s." "Red"
            Write-Error "Không thể kết nối tới Ollama tại http://127.0.0.1:11434."
        }
        Write-BootLog "WARNING: Chưa kết nối được tới Ollama tại http://127.0.0.1:11434 (tiếp tục giám sát Backend)." "Yellow"
        return $false
    }
    $script:ollamaLoggedReady = $true
    Write-BootLog "[1/3] Ollama Local AI sẵn sàng (http://127.0.0.1:11434)." "Green"
    return $true
}

if (-not $attachedOrphan) {
    if (-not $NeedsOllama) {
        Write-BootLog "[1/3] Bỏ qua khởi động Ollama (tiết kiệm ~92 MB RAM ở chế độ 100% Cloud / -SkipOllama)." "DarkCyan"
    } elseif ($OllamaFatal) {
        $null = Ensure-OllamaReady -Fatal
    }
}

# 2. Chuẩn bị lệnh khởi chạy FastAPI Backend + Web UI trên ${BindHost}:$Port
$env:PYTHONUTF8 = "1"
if (Test-Path $VenvPython) {
    $backendExe = $VenvPython
    $backendArgs = @("-m", "uvicorn", "api.main:app", "--host", $BindHost, "--port", "$Port")
} else {
    $backendExe = $UvExe
    $backendArgs = @("--directory", $ProjectRoot, "run", "uvicorn", "api.main:app", "--host", $BindHost, "--port", "$Port")
}

function Start-BackendProcess {
    if ($Background) {
        $logPair = New-TimestampedLogPair -Prefix "backend"
        $outLog = $logPair.Out
        $errLog = $logPair.Err
        $proc = Start-Process -FilePath $backendExe `
            -ArgumentList $backendArgs `
            -WorkingDirectory $ProjectRoot `
            -WindowStyle Hidden `
            -RedirectStandardOutput $outLog `
            -RedirectStandardError $errLog `
            -PassThru
        Write-BackendPidFile -BackendPid $proc.Id
        Write-BootLog "Log phiên Backend (PID=$($proc.Id)): $(Split-Path -Leaf $outLog) / $(Split-Path -Leaf $errLog)" "DarkGray"
        return $proc
    }
    $proc = Start-Process -FilePath $backendExe `
        -ArgumentList $backendArgs `
        -WorkingDirectory $ProjectRoot `
        -NoNewWindow -PassThru
    Write-BackendPidFile -BackendPid $proc.Id
    return $proc
}

function Wait-BackendHealthy {
    param($Proc, [int]$MaxWaitSeconds = 45)
    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    while ($sw.Elapsed.TotalSeconds -lt $MaxWaitSeconds) {
        if ($Proc) {
            try {
                $Proc.Refresh()
                if ($Proc.HasExited) { return $null }
            } catch {}
        }
        if (Test-TcpPortOpen -TargetHost $ProbeHost -TargetPort $Port -TimeoutMs 200) {
            try {
                $h = Invoke-RestMethod -Uri "http://${ProbeHost}:$Port/health" -TimeoutSec 2
                if ($h.status -eq "ok") { return $h }
            } catch {}
        }
        Start-Sleep -Milliseconds 300
    }
    return $null
}

function Sync-CloudflareKvTunnel {
    param([string]$Status, [string]$TunnelUrl = "")
    $cfAccount = if ($env:CF_ACCOUNT_ID) { $env:CF_ACCOUNT_ID.Trim() } else { (Read-DotEnvValue "CF_ACCOUNT_ID").Trim() }
    $cfNamespace = if ($env:CF_KV_NAMESPACE_ID) { $env:CF_KV_NAMESPACE_ID.Trim() } else { (Read-DotEnvValue "CF_KV_NAMESPACE_ID").Trim() }
    $cfToken = if ($env:CF_API_TOKEN) { $env:CF_API_TOKEN.Trim() } else { (Read-DotEnvValue "CF_API_TOKEN").Trim() }
    if (-not $cfAccount -or -not $cfNamespace -or -not $cfToken) {
        return
    }
    $endpoint = "https://api.cloudflare.com/client/v4/accounts/$cfAccount/storage/kv/namespaces/$cfNamespace/values/ACTIVE_TUNNEL"
    $payload = @{
        status     = $Status
        url        = $TunnelUrl
        updated_at = [DateTime]::UtcNow.ToString("o")
    } | ConvertTo-Json -Compress
    try {
        $null = Invoke-RestMethod -Uri $endpoint -Method Put -Headers @{ Authorization = "Bearer $cfToken" } -ContentType "text/plain; charset=utf-8" -Body $payload -TimeoutSec 10
        $destLabel = if ($TunnelUrl) { $TunnelUrl } else { "N/A" }
        Write-BootLog "[KV SYNC OK] Trạng thái: $($Status.ToUpper()) | Đích: $destLabel" "Green"
    } catch {
        Write-BootLog "[KV SYNC WARNING] Không thể cập nhật Cloudflare KV: $($_.Exception.Message)" "Yellow"
    }
}

function Start-BackgroundTunnel {
    $cfLog = New-TimestampedLogPath -Prefix "tunnel"
    $urlFile = Join-Path $LogDir "tunnel_url.txt"
    if ($TunnelToken) {
        $prevToken = $env:TUNNEL_TOKEN
        try {
            # Truyền token qua biến môi trường TUNNEL_TOKEN thay vì CLI --token để tránh lộ trong Win32_Process.CommandLine
            $env:TUNNEL_TOKEN = $TunnelToken
            $tp = Start-Process -FilePath $CloudflaredExe -ArgumentList @("tunnel", "run") -WindowStyle Hidden -RedirectStandardError $cfLog -PassThru
        } finally {
            if ($null -ne $prevToken -and $prevToken -ne "") {
                $env:TUNNEL_TOKEN = $prevToken
            } else {
                Remove-Item Env:TUNNEL_TOKEN -ErrorAction SilentlyContinue
            }
        }
        if ($PublicTunnelUrl) {
            Set-Content -Path $urlFile -Value $PublicTunnelUrl -Encoding UTF8
            Write-BootLog "[3/3] Đã bật Named Cloudflare Tunnel -> $PublicTunnelUrl (PID=$($tp.Id), log=$(Split-Path -Leaf $cfLog))." "Green"
        } else {
            Write-BootLog "[3/3] Đã bật Named Cloudflare Tunnel (PID=$($tp.Id), log=$(Split-Path -Leaf $cfLog))." "Green"
        }
        return $tp
    }
    if ($RequireNamedTunnel) {
        Write-BootLog "ERROR: CLOUDFLARE_REQUIRE_NAMED_TUNNEL=true nhưng thiếu CLOUDFLARE_TUNNEL_TOKEN — không mở Quick Tunnel." "Red"
        return $null
    }
    if (Test-Path $urlFile) { Remove-Item -Path $urlFile -Force -ErrorAction SilentlyContinue }
    $tp = Start-Process -FilePath $CloudflaredExe -ArgumentList @("tunnel", "--url", "http://${ProbeHost}:$Port") -WindowStyle Hidden -RedirectStandardError $cfLog -PassThru
    for ($j = 0; $j -lt 30; $j++) {
        Start-Sleep -Milliseconds 500
        if ($tp.HasExited) { break }
        if (Test-Path $cfLog) {
            $m = Select-String -Path $cfLog -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" -ErrorAction SilentlyContinue | Select-Object -Last 1
            if ($m) {
                $pubUrl = $m.Matches[0].Value
                Set-Content -Path $urlFile -Value $pubUrl -Encoding UTF8
                Write-BootLog "[3/3] Quick Tunnel URL: $pubUrl (đã lưu vào $urlFile)" "Green"
                Sync-CloudflareKvTunnel -Status "online" -TunnelUrl $pubUrl
                break
            }
        }
    }
    return $tp
}

if ($attachedOrphan) {
    $backendProc = $orphanBackendProc
    $watchedBackendPid = $orphanBackendPid
    $health = $alreadyHealth
    Write-BackendPidFile -BackendPid $watchedBackendPid -StartedAt $orphanStartedAt -Attached
    $oldLabel = if ($oldWrapperPid -gt 0) { "WrapperPID=$oldWrapperPid đã dừng" } else { "không có backend.pid hợp lệ" }
    Write-BootLog "WARNING: Phát hiện Backend đang chạy mồ côi tại http://${ProbeHost}:$Port (BackendPID=$watchedBackendPid, $oldLabel). Đã gắn lại WatchdogPID=$PID (khi restart sẽ bind ${BindHost}:$Port)." "Yellow"
} else {
    Write-BootLog "[2/3] Đang khởi động ISO Agent FastAPI Server trên ${BindHost}:$Port..." "Yellow"
    $backendProc = Start-BackendProcess
    $watchedBackendPid = $backendProc.Id
    if ($NeedsOllama -and -not $OllamaFatal) {
        Start-OllamaAsync
    }
    $health = Wait-BackendHealthy -Proc $backendProc -MaxWaitSeconds 45
    if (-not $health) {
        if ($backendProc -and -not $backendProc.HasExited) {
            & taskkill /PID $backendProc.Id /T /F 2>$null | Out-Null
        }
        Remove-OwnBackendPidFile
        Write-BootLog "ERROR: Backend FastAPI không khởi động được trên ${BindHost}:$Port. Kiểm tra log tại $LogDir." "Red"
        Write-Error "Backend FastAPI không khởi động được trên ${BindHost}:$Port."
    }
    Write-BootLog "[2/3] Backend sẵn sàng (PID=$($backendProc.Id), WatchdogPID=$PID): http://${BindHost}:$Port | v$($health.version) | Core: $($health.llm_provider)/$($health.active_model_pro) | Chat: $($health.chat_llm_provider)/$($health.active_model_chat) | Gateway: $($health.gateway_enabled) | Drive: $($health.gdrive_mode) | DB: $($health.storage_mode)" "Green"
}

    if ($Background -or ($attachedOrphan -and $LocalOnly)) {
        $pollSec = [Math]::Max(3, $WatchdogIntervalSeconds)
        $maxRestarts = [Math]::Max(1, $MaxBackendRestarts)
        $maxHealthFailures = 3
        $consecutiveHealthFailures = 0
        $crashTimestamps = New-Object System.Collections.Generic.List[datetime]
        $tunnelCrashCount = 0

        if ($LocalOnly) {
            Write-BootLog "Đang chạy chế độ chỉ Local + Watchdog (${pollSec}s) tại: http://${BindHost}:$Port (Gateway=$($health.gateway_enabled))." "Cyan"
            if (-not $Background) {
                Write-Host "Nhấn Ctrl+C để dừng hệ thống." -ForegroundColor DarkGray
            }
        } else {
            if ($attachedOrphan) {
                $tunnelProc = Resolve-LiveTunnelProcess -ListenPort $Port
                if ($tunnelProc) {
                    Write-BootLog "[3/3] Đã gắn lại Cloudflare Tunnel đang chạy (PID=$($tunnelProc.Id))." "Green"
                }
            }
            if (-not $tunnelProc) {
                Write-BootLog "[3/3] Đang mở Cloudflare Tunnel trỏ tới http://${ProbeHost}:$Port ..." "Yellow"
                $tunnelProc = Start-BackgroundTunnel
            }
        }

        while ($true) {
            Start-Sleep -Seconds $pollSec

            if ($NeedsOllama -and $script:ollamaAsyncStarted -and -not $script:ollamaLoggedReady) {
                if (Test-OllamaListening) {
                    $script:ollamaLoggedReady = $true
                    Write-BootLog "[1/3] Ollama Local AI đã sẵn sàng ở nền (http://127.0.0.1:11434)." "Green"
                }
            }

            # 1. Canh tiến trình FastAPI Backend + probe /health định kỳ (kill & restart sau 3 lần fail liên tiếp)
            $exitState = Get-BackendExitState -Proc $backendProc -TargetPid $watchedBackendPid
            if (-not $exitState.Exited) {
                $probeOk = $false
                $probeErr = ""
                try {
                    $ph = Invoke-RestMethod -Uri "http://${ProbeHost}:$Port/health" -TimeoutSec 4
                    $probeOk = ($ph.status -eq "ok")
                    if (-not $probeOk) { $probeErr = "status=$($ph.status)" }
                } catch {
                    $probeErr = $_.Exception.Message
                }
                if ($probeOk) {
                    if ($consecutiveHealthFailures -gt 0) {
                        Write-BootLog "Watchdog /health probe phục hồi tại http://${ProbeHost}:$Port/health sau $consecutiveHealthFailures lần lỗi." "Green"
                    }
                    $consecutiveHealthFailures = 0
                } else {
                    $consecutiveHealthFailures++
                    Write-BootLog "WARNING: Watchdog /health probe thất bại ($consecutiveHealthFailures/$maxHealthFailures) tại http://${ProbeHost}:$Port/health: $probeErr" "Yellow"
                    if ($consecutiveHealthFailures -ge $maxHealthFailures) {
                        Write-BootLog "ERROR: Backend treo /health $consecutiveHealthFailures lần liên tiếp (PID=$watchedBackendPid) -> kill sạch để khởi động lại." "Red"
                        if ($backendProc) {
                            try {
                                $backendProc.Refresh()
                                if (-not $backendProc.HasExited) {
                                    & taskkill /PID $backendProc.Id /T /F 2>$null | Out-Null
                                }
                            } catch {}
                        }
                        if ($watchedBackendPid -gt 0 -and (-not $backendProc -or $watchedBackendPid -ne $backendProc.Id)) {
                            & taskkill /PID $watchedBackendPid /T /F 2>$null | Out-Null
                        }
                        $global:LASTEXITCODE = 0
                        $consecutiveHealthFailures = 0
                        $exitState = @{ Exited = $true; ExitCode = "health_probe_failed_${maxHealthFailures}x" }
                    }
                }
            } else {
                $consecutiveHealthFailures = 0
            }
            if ($exitState.Exited) {
                $exitCode = $exitState.ExitCode
                $nowDt = Get-Date
                $crashTimestamps.Add($nowDt)
                # Chỉ giữ các lần crash trong cửa sổ trượt 10 phút
                for ($k = $crashTimestamps.Count - 1; $k -ge 0; $k--) {
                    if (($nowDt - $crashTimestamps[$k]).TotalMinutes -gt 10) {
                        $crashTimestamps.RemoveAt($k)
                    }
                }
                if ($crashTimestamps.Count -gt $maxRestarts) {
                    Write-BootLog "ERROR: Watchdog phát hiện Backend sập $($crashTimestamps.Count) lần trong 10 phút (ExitCode=$exitCode). Thoát với mã 1 để Task Scheduler xử lý." "Red"
                    $restartFatal = $true
                    break
                }
                $backoff = [Math]::Min(30, 3 * [Math]::Pow(2, $crashTimestamps.Count - 1))
                Write-BootLog "WARNING: Watchdog phát hiện Backend thoát bất ngờ (PID=$watchedBackendPid, ExitCode=$exitCode). Tự khởi động lại lần $($crashTimestamps.Count)/$maxRestarts sau ${backoff}s (bind ${BindHost}:$Port)..." "Yellow"
                Start-Sleep -Seconds $backoff
                if ($NeedsOllama) {
                    if ($OllamaFatal) {
                        $null = Ensure-OllamaReady
                    } else {
                        Start-OllamaAsync
                    }
                }
                $backendProc = Start-BackendProcess
                $watchedBackendPid = $backendProc.Id
                $reHealth = Wait-BackendHealthy -Proc $backendProc -MaxWaitSeconds 45
                if ($reHealth) {
                    $consecutiveHealthFailures = 0
                    Write-BootLog "Watchdog đã khôi phục Backend thành công (PID=$($backendProc.Id), http://${BindHost}:$Port)." "Green"
                } else {
                    $consecutiveHealthFailures = 1
                    Write-BootLog "WARNING: Backend khởi động lại chưa phản hồi /health (1/$maxHealthFailures), sẽ tiếp tục probe ở chu kỳ sau." "Yellow"
                }
            }

            # 2. Canh tiến trình Cloudflare Tunnel nếu đang ở chế độ Tunnel
            if (-not $LocalOnly -and $tunnelProc) {
                $tExited = $false
                $tCode = "unknown"
                try {
                    $tunnelProc.Refresh()
                    if ($tunnelProc.HasExited) {
                        $tExited = $true
                        try { $tCode = $tunnelProc.ExitCode } catch {}
                    }
                } catch {
                    $tExited = -not [bool](Get-Process -Id $tunnelProc.Id -ErrorAction SilentlyContinue)
                }
                if ($tExited) {
                    $tunnelCrashCount++
                    $tBackoff = [Math]::Min(30, 3 * [Math]::Min($tunnelCrashCount, 10))
                    Write-BootLog "WARNING: Watchdog phát hiện Cloudflare Tunnel thoát (ExitCode=$tCode). Khởi động lại sau ${tBackoff}s..." "Yellow"
                    Start-Sleep -Seconds $tBackoff
                    $tunnelProc = Start-BackgroundTunnel
                }
            }
        }
    } elseif ($LocalOnly) {
        Write-BootLog "Đang chạy chế độ chỉ Local tại: http://${BindHost}:$Port (Gateway=$($health.gateway_enabled))." "Cyan"
        Write-Host "Nhấn Ctrl+C để dừng hệ thống." -ForegroundColor DarkGray
        Wait-Process -Id $backendProc.Id
    } else {
        Write-BootLog "[3/3] Đang mở Cloudflare Tunnel trỏ tới http://${ProbeHost}:$Port ..." "Yellow"
        if ($TunnelToken) {
            $prevToken = $env:TUNNEL_TOKEN
            try {
                if ($PublicTunnelUrl) {
                    Write-Host "      -> Named Cloudflare Tunnel công khai: $PublicTunnelUrl" -ForegroundColor Green
                }
                $env:TUNNEL_TOKEN = $TunnelToken
                & $CloudflaredExe tunnel run
            } finally {
                if ($null -ne $prevToken -and $prevToken -ne "") {
                    $env:TUNNEL_TOKEN = $prevToken
                } else {
                    Remove-Item Env:TUNNEL_TOKEN -ErrorAction SilentlyContinue
                }
            }
        } else {
            Write-Host "      -> Chờ vài giây, sao chép link https://*.trycloudflare.com (hoặc domain riêng) gửi cho bạn bè!" -ForegroundColor Cyan
            Write-Host "      -> Mẹo: Bạn cũng có thể mở https://iso-agents.vercel.app?backend=<LINK_TUNNEL>" -ForegroundColor DarkGray
            Write-Host "      -> Nhấn Ctrl+C để dừng toàn bộ (Tunnel + Backend)." -ForegroundColor DarkGray
            Write-Host ""
            & $CloudflaredExe tunnel --url "http://${ProbeHost}:$Port"
        }
    }
} catch {
    $errMsg = $_.Exception.Message
    $stack = $_.ScriptStackTrace
    Write-BootLog "FATAL: $errMsg | $stack" "Red"
    throw
} finally {
    if (-not $script:isDuplicateExit) {
        Write-BootLog "Đang tắt FastAPI Backend..." "Yellow"
        if ($tunnelProc) {
            try {
                Sync-CloudflareKvTunnel -Status "offline" -TunnelUrl ""
                $tunnelProc.Refresh()
                if (-not $tunnelProc.HasExited) {
                    & taskkill /PID $tunnelProc.Id /T /F 2>$null | Out-Null
                }
            } catch {}
        }
        if ($backendProc) {
            try {
                $backendProc.Refresh()
                if (-not $backendProc.HasExited) {
                    & taskkill /PID $backendProc.Id /T /F 2>$null | Out-Null
                }
            } catch {}
        } elseif ($watchedBackendPid -gt 0 -and (Get-Process -Id $watchedBackendPid -ErrorAction SilentlyContinue)) {
            & taskkill /PID $watchedBackendPid /T /F 2>$null | Out-Null
        }
        Remove-OwnBackendPidFile
        if ($script:startedOllamaProc) {
            try {
                $script:startedOllamaProc.Refresh()
                if (-not $script:startedOllamaProc.HasExited) {
                    Write-BootLog "Đang tắt tiến trình Ollama khởi chạy kèm..." "Yellow"
                    Stop-Process -Id $script:startedOllamaProc.Id -Force -ErrorAction SilentlyContinue
                }
            } catch {}
        }
        $global:LASTEXITCODE = 0
    }
}
if ($restartFatal) { exit 1 }
