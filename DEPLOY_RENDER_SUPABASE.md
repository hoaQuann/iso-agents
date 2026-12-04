# Hướng Dẫn Triển Khai 100% Miễn Phí (v0.3.0): Vercel (Frontend) + Render (Docker Free) + Supabase (PostgreSQL Free)

Bộ ba kiến trúc này chạy **miễn phí trọn đời** cho **ISO Agent Platform v0.3.0** (`12 Agents`, `17 Skills`, `7 Kho RAG`, `11 Chat Tools`, `Python Tool Vault`, `11 bảng PostgreSQL`) mà vẫn có **trí nhớ trò chuyện dài hạn bền vững**, **không bị trần 500 MB của Vercel** và tối ưu nhẹ RAM để không bị OOM trên gói **Render Free (512 MB RAM)**.

> **Tài liệu kỹ thuật đầy đủ (12 Agents, 17 Skills, 11 Chat Tools, 38 API, Telemetry/Langfuse OTLP/HTTP):** Xem [docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md).

---

## Bước 1: Tạo Cơ Sở Dữ Liệu Supabase PostgreSQL (Miễn phí)

1. Đăng nhập **[supabase.com](https://supabase.com)** → bấm **New Project**:
   - Đặt tên dự án (VD: `iso-agents-db`).
   - Chọn **Region: Southeast Asia (Singapore)** (cùng vùng với Render để độ trễ cực thấp!).
   - Đặt mật khẩu Database (nhớ lưu lại mật khẩu này — tránh ký tự đặc biệt như `@`, `#`, `/` để khỏi lỗi URL).
2. Sau khi tạo xong (~1 phút), bấm nút **Connect** ở thanh trên cùng → chọn tab **ORMs / Connection String** → chọn mục **Transaction pooler** (hoặc **Session pooler**):
   - **RẤT QUAN TRỌNG:** Phải lấy chuỗi **Pooler** có dạng `aws-0-ap-southeast-1.pooler.supabase.com:6543` (hoặc `:5432`) vì Render Free dùng **IPv4**, còn chuỗi *Direct connection (`db.xxx.supabase.co`)* chỉ dùng IPv6!
   - Thay `[YOUR-PASSWORD]` bằng mật khẩu Database bạn vừa tạo.
   - Ví dụ chuỗi `DATABASE_URL` hoàn chỉnh:
     ```text
     postgresql://postgres.abcdefg12345:MatKhauCuaBan@aws-0-ap-southeast-1.pooler.supabase.com:6543/postgres
     ```
   - *(Code `src/knowledge/db_adapter.py` đã cấu hình sẵn `prepare_threshold=None` và `sslmode=require` để chạy mượt 100% với cả cổng 6543 lẫn 5432 của Supabase!)*

---

## Bước 2: Push Bản Cập Nhật Lên GitHub

Tại `C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform`, chạy:

```powershell
git add .
git commit -m "Configure Render Free Docker + Supabase Pooler + Vertex Express auto-detect"
git push
```

Ngay sau khi `git push`, **Vercel** sẽ tự build lại **Frontend Tĩnh (`public/`, ~50 KB)** thành công xanh 100% trong ~3 giây!

---

## Bước 3: Deploy Backend Docker Lên Render (Gói Free)

1. Đăng nhập **[dashboard.render.com](https://dashboard.render.com)** (dùng tài khoản GitHub).
2. Bấm **New +** → chọn **Blueprint** → chọn repo **`hoaQuann/iso-agents`**.
3. Render sẽ tự đọc file [`render.yaml`](render.yaml) đã cấu hình sẵn `plan: free`, `region: singapore`, `runtime: docker`.
4. Nhập **2 biến môi trường bắt buộc** khi Render hỏi:
   - **`GEMINI_API_KEY`**: Dán khóa API Gemini của bạn *(hệ thống tự nhận diện cả khóa Vertex AI Express lẫn khóa AI Studio)*.
   - **`DATABASE_URL`**: Dán chuỗi **Supabase Pooler URI** ở Bước 1.
5. *(Khuyên dùng cho v0.3.0)* Thêm các biến tùy chọn trong **Environment → Environment Variables** của service Render:

   | Biến | Giá trị khuyến nghị | Mục đích |
   | :--- | :--- | :--- |
   | `LLM_PROVIDER` / `CHAT_LLM_PROVIDER` | `gemini` | Dùng Gemini Cloud cho cả chat và pipeline tài liệu |
   | `GEMINI_MODEL_FLASH` | `gemini-4-hydrogen` | Model mặc định nhanh & chính xác *(tự alias `gemini-4.0-*` → `gemini-4-*`)* |
   | `GEMINI_FALLBACK_MODELS` | `gemini-2.5-flash` | Tự chuyển model dự phòng khi lỗi `429/500/503` |
   | `CHAT_MEMORY_MODE` | `direct_long_term` | Ghi trí nhớ dài hạn trực tiếp vào PostgreSQL (không hỏi duyệt staging) |
   | `ENABLE_CHAT_TOOL_CALLING` | `true` | Bật 11 autonomous Chat Tools (tra 7 kho RAG, Python Tool Vault, HITL #1...) |
   | `ENABLE_SEMANTIC_QA_CRITIC` | `true` | Bật tầng QA Critic kiểm tra ngữ nghĩa & tuân thủ điều khoản |
   | `ACCESS_PASSWORD` | `<mật khẩu mạnh>` | Khóa bảo vệ giao diện Web/API nếu public |
   | `CORS_ALLOW_ORIGINS` | `https://<app>.vercel.app` | Chặt CORS chỉ cho domain Frontend của bạn |
   | `MAX_UPLOAD_SIZE_MB` | `30` | Giới hạn upload tài liệu (trả `413` nếu vượt ngưỡng) |
   | `GDRIVE_AUTH_MODE` | `service_account` | Tùy chọn bật sync/export Google Drive *(kèm `GDRIVE_ROOT_FOLDER_ID`, `GDRIVE_OUTPUT_FOLDER_ID`, `GDRIVE_SERVICE_ACCOUNT_JSON`)* |
   | `LANGFUSE_ENABLED` | `true` | Tùy chọn gửi trace qua **OTLP/HTTP v4** (`POST /api/public/otel/v1/traces`) — kèm `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` (`https://cloud.langfuse.com` EU hoặc `https://us.cloud.langfuse.com` US) |
   | `TRACE_RETENTION_DAYS` | `30` | Tự dọn log JSONL cục bộ quá 30 ngày |

6. Bấm **Apply** và chờ Render build Docker (~2–3 phút).
7. Khi trạng thái chuyển sang **Live**, copy URL Backend của bạn (dạng `https://iso-agent-backend.onrender.com`) và kiểm tra 3 endpoint:
   ```text
   GET https://iso-agent-backend.onrender.com/health
   GET https://iso-agent-backend.onrender.com/api/v1/tools/python-vault
   GET https://iso-agent-backend.onrender.com/api/v1/observability/coherence-review
   ```
   Xác nhận `/health` trả về `"status": "ok"`, `"version": "0.3.0"`, `"storage_mode": "postgresql"`, `"dry_run_mode": false`; `python-vault` có đủ **4 tool Python built-in đã verify** (`calc_defect_rate_ppm`, `calc_process_capability_cpk`, `calc_pareto_80_20`, `calc_5s_audit_score`).

---

## Bước 4: Nối URL Render Vào Frontend Vercel

Bạn chọn **1 trong 2 cách**:

- **Cách A (Thử ngay trong 5 giây — không cần push lại):**
  1. Mở tên miền `.vercel.app` của bạn.
  2. Góc dưới cùng Sidebar bên trái, bấm **Kết nối Backend Docker** → dán `https://iso-agent-backend.onrender.com` → bấm **Lưu & kết nối lại**.
  3. Chờ 2 badge xanh sáng lên: **`DB: Supabase/Postgres Cloud`** và **`LLM: Vertex Express Live`** (hoặc `LLM: Gemini Live`)!
- **Cách B (Cố định vĩnh viễn cho mọi máy/mọi người dùng bằng Reverse Proxy — Khuyên dùng):**
  1. Mở [vercel.proxy.example.json](vercel.proxy.example.json), thay `THAY-BANG-URL-BACKEND-CUA-BAN.a.run.app` bằng `iso-agent-backend.onrender.com` (domain Render thật của bạn).
  2. Dán nội dung đó vào [vercel.json](vercel.json) rồi commit & push lên GitHub:
     ```powershell
     git add vercel.json; git commit -m "Connect Vercel proxy to Render backend"; git push
     ```

---

### Lưu ý khi dùng gói Render Free (512 MB RAM)
- **Tự ngủ sau 15 phút không có truy cập:** Khi mở lại trang web sau 15 phút nghỉ, lần đầu tiên sẽ mất ~25–45 giây để Render đánh thức container — giao diện Web đã có sẵn dòng báo *"Đang đánh thức Render Free..."* và tự thử lại mượt mà. Mọi lịch sử trò chuyện, 7 kho RAG và file `.docx` đều nằm an toàn trên **Supabase PostgreSQL**, không bao giờ bị mất.
- **KHÔNG nên bật `ENABLE_GATEWAY=true` (Telegram Bot Long Polling) trên Render Free:** Vì container tự ngủ sau 15 phút, bot Telegram sẽ ngừng nhận tin nhắn khi ngủ. Nếu cần chạy Telegram Bot 24/7, hãy triển khai trên **Railway / VPS always-on** ([DEPLOY_SPLIT_ARCHITECTURE.md](DEPLOY_SPLIT_ARCHITECTURE.md)) hoặc **Local + Cloudflare Tunnel** ([DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md](DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md)).
- **Trace cục bộ là ephemeral trên Render Free:** Nên bật **Langfuse Cloud (miễn phí)** qua `LANGFUSE_ENABLED=true` + `LANGFUSE_BASE_URL` để lưu giữ toàn bộ 8 loại trace sự kiện dài hạn ngay cả khi container restart.
- **Khi muốn nâng cấp bật thêm LibreOffice Visual QA hoặc Docling:** Khi nâng lên gói RAM >= 2 GB (Render Starter hoặc Google Cloud Run), truyền Docker Build Arg `INSTALL_LIBREOFFICE=true` và `INSTALL_DOCKER_FULL=true` (và `INSTALL_DOCLING=true` nếu cần).
