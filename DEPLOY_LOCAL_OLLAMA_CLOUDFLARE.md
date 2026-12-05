# Hướng Dẫn Triển Khai Cục Bộ (Ollama GTX 1650 + Hybrid Gemini + Telegram + Cloudflare Tunnel)

Tài liệu này hướng dẫn vận hành **ISO Agent Platform v0.3.0** trên máy cá nhân (**AMD Ryzen 5 5600H + 16 GB RAM DDR4 + NVIDIA GeForce GTX 1650 4 GB VRAM**), hỗ trợ cả **Hybrid Phương án A (Khuyên dùng)** lẫn **100% Local AI (0đ API)**, kèm **Telegram Bot Gateway**, **Langfuse Cloud OTLP/HTTP** và mở web HTTPS qua **Cloudflare Tunnel**.

---

## 1. Tối ưu phần cứng đã cấu hình sẵn

| Thành phần | Thiết lập tối ưu | Lý do kỹ thuật |
| :--- | :--- | :--- |
| **Lưu trọng số Ollama** | `OLLAMA_MODELS=D:\OllamaModels` | Giảm tải cho ổ `C:`. *(Lưu ý: kiểm tra dung lượng trống ổ `D:` trước khi `ollama pull` thêm model mới.)* |
| **Tăng tốc GPU + RAM** | `OLLAMA_FLASH_ATTENTION=1`<br>`OLLAMA_KV_CACHE_TYPE=q8_0`<br>`OLLAMA_NUM_PARALLEL=1`<br>`OLLAMA_NUM_CTX=4096` | Nén KV-Cache 8-bit, đẩy tối đa lớp vào **4 GB VRAM GTX 1650**, phần tràn chạy trên **16 GB RAM DDR4**. `HardwareProfiler` tự gán trạng thái `yellow` → chạy Sub-Agents & Specialist tuần tự để tránh OOM/swap. |
| **Model nền Local (0đ)** | `qwen2.5:7b` (~4.7 GB) | Giữ chung 1 model nóng trên VRAM/RAM cho cả `PRO` & `FLASH`, mạnh tiếng Việt & JSON Schema. |
| **Model Embedding (7 Kho RAG)** | `bge-m3` (~1.2 GB, **1024-dim**) | Embedding đa ngôn ngữ rất mạnh cho tiếng Việt; tự bỏ qua lúc chat trên GPU `yellow` (dùng FTS5 `< 40 ms` để không đẩy `qwen2.5:7b` khỏi VRAM). |
| **Chat Cloud (Phương án A)** | `gemini-4-hydrogen` → fallback `gemini-2.5-flash` → Ollama | Phản hồi nhanh, mở khóa đầy đủ **11 công cụ tự chủ** (Native Function Calling) & tri thức tổng quát tự nhiên. |
| **OCR PDF scan dấu đỏ** | `SK-14` tự chuyển Gemini Vision | Chia lô `8 → 4 → 2 → 1` trang có retry backoff, không cần tải model Vision nặng về ổ đĩa. |

---

## 2. Chọn chế độ AI trong file `.env`

```env
# (A) HYBRID — KHUYÊN DÙNG: Chat & 11 tools chạy Gemini 4 Hydrogen, tác vụ nền & embedding dùng Ollama 0đ
LLM_PROVIDER=ollama
CHAT_LLM_PROVIDER=gemini
CHAT_MODEL_TIER=gemini_flash
GEMINI_MODEL_FLASH=gemini-4-hydrogen
GEMINI_FALLBACK_MODELS=gemini-4-hydrogen,gemini-2.5-flash
ENABLE_CHAT_TOOL_CALLING=true
CHAT_MEMORY_MODE=direct_long_term
ENABLE_PROACTIVE_STAGING_REMINDERS=false

# (B) 100% LOCAL OFFLINE (0đ API, tự tắt Native Tool-Calling Gemini)
# LLM_PROVIDER=ollama
# CHAT_LLM_PROVIDER=ollama

# (C) 100% CLOUD GEMINI (nhanh nhất cho xuất nhiều file Word + Semantic QA Critic)
# LLM_PROVIDER=gemini
# CHAT_LLM_PROVIDER=auto
```

*(Tùy chọn **Telegram Bot** trong `.env`: đặt `ENABLE_GATEWAY=true`, `TELEGRAM_BOT_TOKEN`, `GATEWAY_ALLOWED_USER_IDS=<id_cua_ban>` — bắt buộc Fail-Closed — và `GATEWAY_HMAC_SECRET`. Tùy chọn **Langfuse Cloud**: đặt `LANGFUSE_ENABLED=true`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL=https://cloud.langfuse.com`.)*

---

## 3. Khởi chạy 1 chạm (Ollama + FastAPI + Telegram + Cloudflare Tunnel)

```powershell
cd C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform
.\scripts\start_local_tunnel.ps1
```

Script tự động:
1. Xóa các biến môi trường bị terminal cache cũ (`GEMINI_MODEL_*`, `LANGFUSE_*`, `OLLAMA_*`, `TELEGRAM_*`, `ENABLE_*`...) để luôn nạp đúng `.env` mới nhất.
2. Khởi động `ollama serve` (`OLLAMA_MODELS=D:\OllamaModels`) nếu chưa chạy.
3. Khởi động FastAPI + Web SPA (`http://localhost:8000`) + Telegram polling (nếu `ENABLE_GATEWAY=true`).
4. Mở **Cloudflare Tunnel** cấp link `https://xxxx-yyyy-zzzz.trycloudflare.com`.

- **Gửi cho bạn bè:** Gửi thẳng link `https://xxxx-yyyy-zzzz.trycloudflare.com` (hoặc `https://iso-agents.vercel.app?backend=https://xxxx-yyyy-zzzz.trycloudflare.com`).
- **Chỉ chạy nội bộ (không mở Internet):** `.\scripts\start_local_tunnel.ps1 -LocalOnly` → mở `http://localhost:8000`.
- **Kiểm tra trạng thái:** mở `http://localhost:8000/health` xác nhận `status: "ok"`, `active_model_chat`, `chat_model_fallback_chain`, `storage_mode: "local_sqlite"`.

---

## 4. Đồng nhất Embedding `bge-m3` & Bảo trì định kỳ

```powershell
# Kiểm tra phân bố vector & nhiễu (KHÔNG sửa DB)
uv run python scripts/reindex_embeddings.py --dry-run

# Đồng nhất các chunk mới/lệch sang ollama:bge-m3 (tự bật & tự tắt Ollama tạm, tự sao lưu .bak!)
uv run python scripts/reindex_embeddings.py --provider ollama --only-mismatched --auto-start-ollama --backup --batch-size 16

# Dọn nhiễu tùy chọn (template, Mục lục dấu chấm, chunk ngắn, trùng) + nén VACUUM
uv run python scripts/reindex_embeddings.py --clean-templates --clean-toc --clean-short --clean-dups --skip-embed --backup --vacuum

# Kiểm toán đồng nhất toàn hệ thống (SK-17, read-only)
uv run python scripts/run_coherence_review.py
```

---

## 5. Khóa bảo vệ khi chia sẻ link Cloudflare Tunnel

### Cách 1 — Mã truy cập tích hợp (10 giây)
Thêm vào `.env` rồi khởi động lại script:
```env
ACCESS_PASSWORD=mat-khau-nhom-cua-ban
```
*(Tùy chọn giới hạn nguồn gọi API: `CORS_ALLOW_ORIGINS=https://iso-agents.vercel.app,http://localhost:8000`.)*

### Cách 2 — Link cố định + Email OTP (Cloudflare Zero Trust)
1. Vào [Cloudflare Zero Trust Dashboard](https://one.dash.cloudflare.com) → **Networks → Tunnels → Create a tunnel → Cloudflared**, trỏ Public Hostname về `http://127.0.0.1:8000`.
2. Chạy: `.\scripts\start_local_tunnel.ps1 -TunnelToken "<TUNNEL_TOKEN>"`.
3. Bật **Zero Trust → Access → Applications → Self-hosted** để xác thực Email OTP 6 số.

---

## 6. Tự khởi động cùng Windows (Task Scheduler — `install_autostart_task.ps1`)

Dùng script [scripts/install_autostart_task.ps1](scripts/install_autostart_task.ps1) để tự bật **Ollama + FastAPI Web UI + Telegram Bot Gateway** (`AtLogOn +15s`, chạy được khi dùng pin, không giới hạn 72h, tự khởi động lại tối đa 3 lần khi lỗi, ghi log vào `outputs/logs/` và tự dọn log > 14 ngày):

```powershell
# Cài chế độ Local (http://localhost:8000) và chạy ngay:
.\scripts\install_autostart_task.ps1 -Action install -Mode local -StartNow

# Chuyển sang mở kèm Cloudflare Tunnel (đọc CLOUDFLARE_TUNNEL_TOKEN trong .env; nếu trống tự tạo Quick Tunnel và lưu link vào outputs\logs\tunnel_url.txt):
.\scripts\install_autostart_task.ps1 -Action install -Mode tunnel -StartNow

# Quản lý hằng ngày:
.\scripts\install_autostart_task.ps1 -Action status
.\scripts\install_autostart_task.ps1 -Action stop       # Shut down sạch (gồm cả Ollama, giữ lịch boot)
.\scripts\install_autostart_task.ps1 -Action toggle     # Đang bật -> tắt sạch; đang tắt -> bật
.\scripts\install_autostart_task.ps1 -Action pause      # Tắt sạch + tạm vô hiệu hóa tự chạy Windows
.\scripts\install_autostart_task.ps1 -Action resume     # Bật lại tự chạy + khởi động ngay
.\scripts\install_autostart_task.ps1 -Action restart
.\scripts\install_autostart_task.ps1 -Action uninstall
```

**Bộ 4 nút nhấn `.bat` 1 cú đúp chuột (ngay tại thư mục gốc dự án):**

| Tệp nút nhấn | Tác dụng |
| :--- | :--- |
| [ISO_ON.bat](ISO_ON.bat) | Bật chế độ Local (`Ollama + Web UI + Telegram Bot`) và tự mở http://localhost:8000 |
| [ISO_OFF.bat](ISO_OFF.bat) | **Shut down sạch** toàn bộ (`FastAPI + Bot + Tunnel + Ollama` giải phóng RAM/GPU), vẫn giữ lịch tự chạy lần mở máy sau |
| [ISO_TOGGLE.bat](ISO_TOGGLE.bat) | Công tắc 1 chạm duy nhất: đang tắt → bật + mở Web; đang bật → shut down sạch |
| [ISO_TUNNEL.bat](ISO_TUNNEL.bat) | Mở link HTTPS công khai qua Cloudflare Tunnel *(tự copy link vào Clipboard & cảnh báo nếu `ACCESS_PASSWORD` trống)* |

---

## 7. Mẹo vận hành mượt trên Laptop Windows
- **Cắm sạc & tắt Sleep:** Đặt *Power & Sleep → Put device to sleep = Never (Plugged in)* khi đang mở web/Telegram.
- **Xem phân bổ GPU/RAM:** Chạy `ollama ps` trong PowerShell khác để xem cột `PROCESSOR` (`GPU/CPU`).
- **Tài liệu đầy đủ công cụ, API & Telegram:** Xem [`docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md).
