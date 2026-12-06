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
    # Chỉ chạy Local không mở ra Internet:
    .\scripts\start_local_tunnel.ps1 -LocalOnly
#>

param(
    [int]$Port = 8000,
    [string]$OllamaModelsDir = "D:\OllamaModels",
    [string]$TunnelToken = $env:CLOUDFLARE_TUNNEL_TOKEN,
    [switch]$LocalOnly,
    [switch]$Background,
    [string]$LogDir = ""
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

function Read-DotEnvValue {
    param([string]$Key)
    $dotEnv = Join-Path $ProjectRoot ".env"
    if (-not (Test-Path $dotEnv)) { return "" }
    $match = Get-Content -Path $dotEnv -ErrorAction SilentlyContinue | Where-Object { $_ -match "^\s*$Key\s*=" } | Select-Object -First 1
    if (-not $match) { return "" }
    $val = ($match -split "=", 2)[1].Trim()
    if (($val.StartsWith('"') -and $val.EndsWith('"')) -or ($val.StartsWith("'") -and $val.EndsWith("'"))) {
        $val = $val.Substring(1, $val.Length - 2)
    }
    return $val
}

if (-not $LocalOnly -and -not $TunnelToken) {
    $TunnelToken = Read-DotEnvValue "CLOUDFLARE_TUNNEL_TOKEN"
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

if (-not $OllamaExe) {
    $msg = "Chưa tìm thấy ollama.exe. Hãy cài bằng: winget install Ollama.Ollama"
    Write-BootLog "ERROR: $msg" "Red"
    Write-Error $msg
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

# Tránh khởi chạy trùng nếu backend đã hoạt động trên cổng $Port
try {
    $already = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
    if ($already.status -eq "ok") {
        Write-BootLog "Backend ISO Agent đã chạy sẵn tại http://127.0.0.1:$Port (version=$($already.version)). Bỏ qua khởi chạy trùng." "Green"
        exit 0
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

# 1. Đảm bảo Ollama server đang lắng nghe trên 127.0.0.1:11434
$ollamaReady = $false
try {
    $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2
    $ollamaReady = $true
} catch {
    $ollamaReady = $false
}

$startedOllamaProc = $null
if (-not $ollamaReady) {
    Write-BootLog "[1/3] Đang khởi động Ollama Server (OLLAMA_MODELS=$OllamaModelsDir)..." "Yellow"
    $startedOllamaProc = Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden -PassThru
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2
            $ollamaReady = $true
            break
        } catch {}
    }
}
if (-not $ollamaReady) {
    Write-BootLog "ERROR: Không thể kết nối tới Ollama tại http://127.0.0.1:11434." "Red"
    Write-Error "Không thể kết nối tới Ollama tại http://127.0.0.1:11434."
}
Write-BootLog "[1/3] Ollama Local AI sẵn sàng (http://127.0.0.1:11434)." "Green"

# 2. Khởi chạy FastAPI Backend + Web UI trên cổng $Port
Write-BootLog "[2/3] Đang khởi động ISO Agent FastAPI Server trên cổng $Port..." "Yellow"
$env:PYTHONUTF8 = "1"
if (Test-Path $VenvPython) {
    $backendExe = $VenvPython
    $backendArgs = @("-m", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "$Port")
} else {
    $backendExe = $UvExe
    $backendArgs = @("--directory", $ProjectRoot, "run", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "$Port")
}

if ($Background) {
    $stamp = (Get-Date).ToString("yyyy-MM-dd")
    $outLog = Join-Path $LogDir "backend_$stamp.log"
    $errLog = Join-Path $LogDir "backend_$stamp.err.log"
    $backendProc = Start-Process -FilePath $backendExe `
        -ArgumentList $backendArgs `
        -WorkingDirectory $ProjectRoot `
        -WindowStyle Hidden `
        -RedirectStandardOutput $outLog `
        -RedirectStandardError $errLog `
        -PassThru
} else {
    $backendProc = Start-Process -FilePath $backendExe `
        -ArgumentList $backendArgs `
        -WorkingDirectory $ProjectRoot `
        -NoNewWindow -PassThru
}

$backendReady = $false
for ($i = 0; $i -lt 60; $i++) {
    Start-Sleep -Milliseconds 500
    if ($backendProc.HasExited) { break }
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
        if ($health.status -eq "ok") {
            $backendReady = $true
            Write-BootLog "[2/3] Backend sẵn sàng (PID=$($backendProc.Id)): http://localhost:$Port | v$($health.version) | Core: $($health.llm_provider)/$($health.active_model_pro) | Chat: $($health.chat_llm_provider)/$($health.active_model_chat) | Gateway: $($health.gateway_enabled) | Drive: $($health.gdrive_mode) | DB: $($health.storage_mode)" "Green"
            break
        }
    } catch {}
}

if (-not $backendReady) {
    if ($backendProc -and -not $backendProc.HasExited) {
        & taskkill /PID $backendProc.Id /T /F 2>$null | Out-Null
    }
    Write-BootLog "ERROR: Backend FastAPI không khởi động được trên cổng $Port. Kiểm tra log tại $LogDir." "Red"
    Write-Error "Backend FastAPI không khởi động được trên cổng $Port."
}

$tunnelProc = $null
try {
    if ($LocalOnly) {
        Write-BootLog "Đang chạy chế độ chỉ Local tại: http://localhost:$Port (Gateway=$($health.gateway_enabled))." "Cyan"
        if (-not $Background) {
            Write-Host "Nhấn Ctrl+C để dừng hệ thống." -ForegroundColor DarkGray
        }
        Wait-Process -Id $backendProc.Id
    } else {
        Write-BootLog "[3/3] Đang mở Cloudflare Tunnel trỏ tới http://127.0.0.1:$Port ..." "Yellow"
        if ($TunnelToken) {
            if ($Background) {
                $cfLog = Join-Path $LogDir "tunnel_$((Get-Date).ToString('yyyy-MM-dd')).log"
                $tunnelProc = Start-Process -FilePath $CloudflaredExe -ArgumentList @("tunnel", "run", "--token", $TunnelToken) -WindowStyle Hidden -RedirectStandardError $cfLog -PassThru
                Write-BootLog "[3/3] Đã bật Named Cloudflare Tunnel (PID=$($tunnelProc.Id))." "Green"
                Wait-Process -Id $tunnelProc.Id
            } else {
                & $CloudflaredExe tunnel run --token $TunnelToken
            }
        } else {
            if ($Background) {
                $cfLog = Join-Path $LogDir "tunnel_$((Get-Date).ToString('yyyy-MM-dd')).log"
                $urlFile = Join-Path $LogDir "tunnel_url.txt"
                if (Test-Path $urlFile) { Remove-Item $urlFile -Force -ErrorAction SilentlyContinue }
                $tunnelProc = Start-Process -FilePath $CloudflaredExe -ArgumentList @("tunnel", "--url", "http://127.0.0.1:$Port") -WindowStyle Hidden -RedirectStandardError $cfLog -PassThru
                for ($j = 0; $j -lt 30; $j++) {
                    Start-Sleep -Milliseconds 500
                    if (Test-Path $cfLog) {
                        $m = Select-String -Path $cfLog -Pattern "https://[a-z0-9-]+\.trycloudflare\.com" -ErrorAction SilentlyContinue | Select-Object -Last 1
                        if ($m) {
                            $pubUrl = $m.Matches[0].Value
                            Set-Content -Path $urlFile -Value $pubUrl -Encoding UTF8
                            Write-BootLog "[3/3] Quick Tunnel URL: $pubUrl (đã lưu vào $urlFile)" "Green"
                            break
                        }
                    }
                }
                Wait-Process -Id $tunnelProc.Id
            } else {
                Write-Host "      -> Chờ vài giây, sao chép link https://*.trycloudflare.com (hoặc domain riêng) gửi cho bạn bè!" -ForegroundColor Cyan
                Write-Host "      -> Mẹo: Bạn cũng có thể mở https://iso-agents.vercel.app?backend=<LINK_TUNNEL>" -ForegroundColor DarkGray
                Write-Host "      -> Nhấn Ctrl+C để dừng toàn bộ (Tunnel + Backend)." -ForegroundColor DarkGray
                Write-Host ""
                & $CloudflaredExe tunnel --url "http://127.0.0.1:$Port"
            }
        }
    }
} finally {
    Write-BootLog "Đang tắt FastAPI Backend..." "Yellow"
    if ($tunnelProc -and -not $tunnelProc.HasExited) {
        & taskkill /PID $tunnelProc.Id /T /F 2>$null | Out-Null
    }
    if ($backendProc -and -not $backendProc.HasExited) {
        & taskkill /PID $backendProc.Id /T /F 2>$null | Out-Null
    }
    if ($startedOllamaProc -and -not $startedOllamaProc.HasExited) {
        Write-BootLog "Đang tắt tiến trình Ollama khởi chạy kèm..." "Yellow"
        Stop-Process -Id $startedOllamaProc.Id -Force -ErrorAction SilentlyContinue
    }
}
