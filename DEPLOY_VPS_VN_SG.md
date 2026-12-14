# Hướng Dẫn Triển Khai 1 Lệnh Lên VPS Việt Nam / Singapore (24/7, Độ Trễ Thấp)

Tài liệu này hướng dẫn đưa **ISO Agent Platform** lên VPS đặt tại **Việt Nam (Viettel IDC, FPT, Vinahost, AZDIGI, Vultr/Cloud)** hoặc **Singapore (DigitalOcean, Vultr, Linode, AWS Lightsail)** để người dùng từ xa truy cập mượt, không bị giật lag khi gõ/stream như trên free-tier ở Mỹ/Châu Âu.

---

## 1. Cấu hình VPS đề xuất (Không cần GPU)

Khi chạy chế độ **Gemini Cloud (`LLM_PROVIDER=gemini`, `EMBEDDING_PROVIDER=gemini`)** trên VPS, bạn **không cần GPU** và **không cần cài Ollama**:

| Quy mô sử dụng | Cấu hình VPS đề xuất | Ghi chú |
| :--- | :--- | :--- |
| **Nhóm nhỏ / Thử nghiệm (1–10 người)** | 2 vCPU, **4 GB RAM**, 40 GB SSD/NVMe, Ubuntu 22.04/24.04 | Đủ chạy FastAPI + SQLite FTS5 + Telegram Gateway + xuất Word/Excel + biểu đồ PNG. |
| **Doanh nghiệp vừa (10–30 người, có LibreOffice Visual QA)** | 4 vCPU, **8 GB RAM**, 60 GB NVMe, Ubuntu 22.04/24.04 | Cho phép bật thêm `--libreoffice` để QA hình ảnh `.docx` trước khi tải về. |

> **Độ trễ thực tế:** Từ Việt Nam tới VPS VN chỉ **~5–15 ms**, tới VPS Singapore chỉ **~25–40 ms** (so với **180–300 ms** sang bờ Đông/Tây Hoa Kỳ). Kết hợp **Selective GZip + Static Cache-Control** tích hợp sẵn trong `api/main.py`, tốc độ tải Web App giảm dung lượng truyền tải 70–80% và không làm trễ luồng chat SSE.

---

## 2. Triển khai nhanh chỉ với 3 bước (1 lệnh chính)

### Bước 1 — Tải mã nguồn lên VPS

```bash
git clone <URL_REPO_CUA_BAN> iso-agent-platform
cd iso-agent-platform
```

*(Nếu dùng Google Drive Service Account, chép tệp khóa JSON vào `secrets/service_account.json`.)*

### Bước 2 — Khởi tạo & điền `.env`

Chạy thử lệnh triển khai lần đầu để script tự cài Docker (nếu thiếu) và tạo `.env` mẫu cho VPS:

```bash
bash scripts/deploy_vps.sh
```

Mở `.env` để điền ít nhất các giá trị bắt buộc:

```bash
nano .env
```

Các biến quan trọng cần có trong `.env`:

```env
# 1. AI Cloud (không dùng Ollama trên VPS không GPU)
LLM_PROVIDER=gemini
CHAT_LLM_PROVIDER=gemini
EMBEDDING_PROVIDER=gemini
ENABLE_OLLAMA_FALLBACK_ON_429=false
GEMINI_API_KEY=your_real_gemini_api_key

# 2. Bảo mật & Phân quyền Web/Telegram
ADMIN_USERNAME=admin
ACCESS_PASSWORD=MatKhauManhChoQuanTriVien_123!

# 3. Telegram Bot (tùy chọn)
ENABLE_GATEWAY=true
TELEGRAM_BOT_TOKEN=123456:ABC...
GATEWAY_ALLOWED_USER_IDS=111111111
GATEWAY_ADMIN_USER_IDS=111111111
```

### Bước 3 — Bật hệ thống 24/7 bằng 1 lệnh

Chọn **1 trong 3 cách** phù hợp với hạ tầng của bạn:

- **Cách A (Khuyên dùng khi có tên miền riêng, tự cấp HTTPS Let's Encrypt bằng Caddy):**
  Trỏ bản ghi DNS `A` của tên miền (ví dụ `iso.congtyban.vn`) về IP tĩnh của VPS, rồi chạy:
  ```bash
  bash scripts/deploy_vps.sh --domain iso.congtyban.vn
  ```
  *Caddyfile mặc định đã tắt buffer (`flush_interval -1`) để Chat SSE & Live Topology chạy mượt theo thời gian thực.*

- **Cách B (Dùng Cloudflare Tunnel / Cloudflare Zero Trust — ẩn hoàn toàn IP VPS):**
  Không cần mở cổng `80`/`443`/`8000` trên tường lửa. Chạy:
  ```bash
  bash scripts/deploy_vps.sh --localhost-only
  ```
  Sau đó chạy `cloudflared` trên VPS trỏ Public Hostname về `http://127.0.0.1:8000`.

- **Cách C (Thử nghiệm nhanh qua IP công khai cổng `8000`):**
  ```bash
  bash scripts/deploy_vps.sh
  ```

---

## 3. Tối ưu tốc độ & độ ổn định đã tích hợp sẵn

1. **Selective GZip (`api/main.py`):** Tự động nén `HTML`, `CSS`, `JS` và `JSON` lớn hơn 800 bytes; **tự động bỏ qua** luồng SSE (`/stream`) và tệp nén sẵn (`/download`, `.zip`, `.docx`, `.xlsx`, `.png`, `.pdf`) để không bị giữ buffer hay tốn CPU vô ích.
2. **Cache tài nguyên tĩnh thông minh (`Cache-Control`):**
   - `index.html` (`/`) và `config.js`: `no-cache, must-revalidate` để trình duyệt luôn nhận bản mới ngay sau khi cập nhật.
   - `styles.css`, `app.js`, `live_topology.js`, `live_topology.css` khi có `?v=...`: cache trình duyệt **7 ngày** (`public, max-age=604800, immutable`).
3. **Lưu trữ bền vững qua Volume Bind Mount:** Toàn bộ SQLite DB (`data/`), hồ sơ xuất ra (`outputs/`), kho tri thức (`knowledge_base/`), kỹ năng (`skills/`) và khóa (`secrets/`) nằm ngay trên ổ cứng VPS — cập nhật container mới không bao giờ mất dữ liệu.

---

## 4. Lệnh vận hành hằng ngày (Cập nhật, Sao lưu, Xem Log)

| Tác vụ | Lệnh chạy trên VPS |
| :--- | :--- |
| **Cập nhật phiên bản mới (1 lệnh)** | `bash scripts/deploy_vps.sh --update` *(hoặc thêm `--domain ...` / `--localhost-only` giống lúc cài)* |
| **Sao lưu SQLite + Skills trước khi sửa** | `bash scripts/deploy_vps.sh --backup` *(tạo file `.tar.gz` trong `backups/`)* |
| **Xem log chạy trực tiếp** | `docker compose -f docker-compose.vps.yml logs -f iso-agent` |
| **Bật thêm LibreOffice Visual QA** | `bash scripts/deploy_vps.sh --libreoffice --domain iso.congtyban.vn` |
| **Cấp tài khoản cho người dùng từ xa** | Đăng nhập Web bằng tài khoản Admin -> mở **Tab 3** -> mục **Quản lý Tài khoản Người dùng & Quyền** -> tạo `username` + `password` (+ Telegram ID nếu có). |
