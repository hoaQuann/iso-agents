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
    [switch]$LocalOnly
)

$ErrorActionPreference = "Stop"
$ProjectRoot = Split-Path -Parent $PSScriptRoot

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

if (-not $OllamaExe) {
    Write-Error "Chưa tìm thấy ollama.exe. Hãy cài bằng: winget install Ollama.Ollama"
}
if (-not $LocalOnly -and -not $CloudflaredExe) {
    Write-Error "Chưa tìm thấy cloudflared.exe. Hãy cài bằng: winget install Cloudflare.cloudflared"
}

# Xóa các biến môi trường cũ có thể bị VS Code terminal cache từ trước để backend luôn đọc đúng .env mới nhất
foreach ($stalePrefix in @("GDRIVE_", "GEMINI_MODEL_", "GEMINI_FALLBACK_", "LLM_PROVIDER", "CHAT_LLM_", "CHAT_MODEL_", "CHAT_MEMORY_", "ENABLE_CHAT_TOOL_", "ENABLE_SEMANTIC_QA_", "ENABLE_PROACTIVE_STAGING_", "ENABLE_TRACE_", "TRACE_RETENTION_", "LANGFUSE_", "CORS_ALLOW_", "MAX_UPLOAD_SIZE_", "DAILY_TOKEN_", "LOCAL_BACKEND", "LOCAL_MODEL_", "OLLAMA_BASE_URL", "LLAMA_CPP_", "OLLAMA_MODEL_", "OLLAMA_NUM_CTX", "OLLAMA_KEEP_ALIVE", "ACCESS_PASSWORD", "ISO_AGENT_DRY_RUN", "ENABLE_GATEWAY", "TELEGRAM_", "GATEWAY_", "CRON_", "SANDBOX_")) {
    Get-ChildItem Env: | Where-Object { $_.Name -like "$stalePrefix*" } | ForEach-Object {
        Remove-Item "Env:$($_.Name)" -ErrorAction SilentlyContinue
    }
}

# Tối ưu hóa cho GTX 1650 (4 GB VRAM) + 16 GB RAM DDR4 + ổ D:
New-Item -ItemType Directory -Force -Path $OllamaModelsDir | Out-Null
$env:OLLAMA_MODELS = $OllamaModelsDir
$env:OLLAMA_FLASH_ATTENTION = "1"
$env:OLLAMA_KV_CACHE_TYPE = "q8_0"
$env:OLLAMA_NUM_PARALLEL = "1"

Write-Host "==================================================================" -ForegroundColor Cyan
Write-Host " ISO AGENT PLATFORM — LOCAL AI (GTX 1650 + RAM) & CLOUDFLARE WEB" -ForegroundColor Cyan
Write-Host "==================================================================" -ForegroundColor Cyan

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
    Write-Host "[1/3] Đang khởi động Ollama Server (OLLAMA_MODELS=$OllamaModelsDir)..." -ForegroundColor Yellow
    $startedOllamaProc = Start-Process -FilePath $OllamaExe -ArgumentList "serve" -WindowStyle Hidden -PassThru
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $null = Invoke-RestMethod -Uri "http://127.0.0.1:11434/api/tags" -TimeoutSec 2
            $ollamaReady = $true
            break
        } catch {}
    }
}
if (-not $ollamaReady) {
    Write-Error "Không thể kết nối tới Ollama tại http://127.0.0.1:11434."
}
Write-Host "[1/3] Ollama Local AI sẵn sàng (http://127.0.0.1:11434)." -ForegroundColor Green

# 2. Khởi chạy FastAPI Backend + Web UI trên cổng $Port
Write-Host "[2/3] Đang khởi động ISO Agent FastAPI Server trên cổng $Port..." -ForegroundColor Yellow
$backendProc = Start-Process -FilePath "uv" `
    -ArgumentList @("--directory", $ProjectRoot, "run", "uvicorn", "api.main:app", "--host", "0.0.0.0", "--port", "$Port") `
    -NoNewWindow -PassThru

$backendReady = $false
for ($i = 0; $i -lt 40; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
        if ($health.status -eq "ok") {
            $backendReady = $true
            Write-Host "[2/3] Backend sẵn sàng: http://localhost:$Port | Core: $($health.llm_provider)/$($health.active_model_pro) | Chat: $($health.chat_llm_provider)/$($health.active_model_chat) | Drive: $($health.gdrive_mode) | DB: $($health.storage_mode)" -ForegroundColor Green
            break
        }
    } catch {}
}

if (-not $backendReady) {
    if ($backendProc -and -not $backendProc.HasExited) { Stop-Process -Id $backendProc.Id -Force }
    Write-Error "Backend FastAPI không khởi động được trên cổng $Port."
}

try {
    if ($LocalOnly) {
        Write-Host ""
        Write-Host "Đang chạy chế độ chỉ Local tại: http://localhost:$Port" -ForegroundColor Cyan
        Write-Host "Nhấn Ctrl+C để dừng hệ thống." -ForegroundColor DarkGray
        Wait-Process -Id $backendProc.Id
    } else {
        Write-Host ""
        Write-Host "[3/3] Đang mở Cloudflare Tunnel trỏ tới http://127.0.0.1:$Port ..." -ForegroundColor Yellow
        Write-Host "      -> Chờ vài giây, sao chép link https://*.trycloudflare.com (hoặc domain riêng) gửi cho bạn bè!" -ForegroundColor Cyan
        Write-Host "      -> Mẹo: Bạn cũng có thể mở https://iso-agents.vercel.app?backend=<LINK_TUNNEL>" -ForegroundColor DarkGray
        Write-Host "      -> Nhấn Ctrl+C để dừng toàn bộ (Tunnel + Backend)." -ForegroundColor DarkGray
        Write-Host ""
        if ($TunnelToken) {
            & $CloudflaredExe tunnel run --token $TunnelToken
        } else {
            & $CloudflaredExe tunnel --url "http://127.0.0.1:$Port"
        }
    }
} finally {
    Write-Host ""
    Write-Host "Đang tắt FastAPI Backend..." -ForegroundColor Yellow
    if ($backendProc -and -not $backendProc.HasExited) {
        Stop-Process -Id $backendProc.Id -Force -ErrorAction SilentlyContinue
    }
    if ($startedOllamaProc -and -not $startedOllamaProc.HasExited) {
        Write-Host "Đang tắt tiến trình Ollama khởi chạy kèm..." -ForegroundColor Yellow
        Stop-Process -Id $startedOllamaProc.Id -Force -ErrorAction SilentlyContinue
    }
}
