# Hướng Dẫn Triển Khai Kiến Trúc Tách Đôi (v0.3.0): Frontend trên Vercel + Backend Docker Dung Lượng Cao (Cloud Run / Railway / Render)

Kiến trúc này dùng **chung 1 repository GitHub duy nhất**, giải quyết triệt để mọi giới hạn:
- **Vercel (Frontend tĩnh `public/`, ~50 KB):** Build trong ~3 giây, tốc độ CDN toàn cầu, **0 MB Python Lambda** → không bao giờ gặp lỗi `LAMBDA_SIZE_EXCEEDED`.
- **Docker Backend (Google Cloud Run / Railway / Render):** Không bị trần 500 MB, không bị timeout 60s, chạy trọn bộ **v0.3.0** (12 Agents, 17 Skills, 7 Kho RAG, 11 Chat Tools, Python Tool Vault), cài sẵn **LibreOffice** (bật tự động tầng **Visual QA 3** để Gemini Vision soi trực tiếp ảnh chụp Banner Header/Footer và bảng Landscape), **Font tiếng Việt Linux**, **PyMuPDF**, tùy chọn **Docling**, **Langfuse OTLP/HTTP v4**, **Telegram Bot Gateway** *(nếu container always-on)*, và **Cloud PostgreSQL** lưu vĩnh viễn trí nhớ trò chuyện + file `.docx`.

> **Tài liệu chi tiết công cụ & vận hành Agent:** Xem [docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md).

---

## Sơ Đồ Kết Nối

```text
[Trình duyệt người dùng]  /  [Telegram App (tùy chọn)]
        │                              │
        ▼ (HTTPS — *.vercel.app)       ▼ (Long Polling — container always-on)
[Vercel Global CDN] ── Giao diện Web App (public/)
        │
        ▼ (Proxy qua vercel.json hoặc public/config.js)
[Backend Docker Container] (Google Cloud Run / Railway / Render)
  ├── FastAPI (75 REST endpoints / 79 APIRoute gồm 4 static) + 17 Agent Modules (3 Tầng) + 20 Skills Markdown + 7 Kho RAG
  ├── 11 Autonomous Chat Tools + Python Tool Vault (4 built-in + AST Sandbox)
  ├── LibreOffice + Font tiếng Việt + PyMuPDF + (Tùy chọn Docling)
  ├── Gemini API (gemini-4-hydrogen + fallback chain + Vision OCR PDF chịu lỗi)
  ├── Google Drive API v3 (Tree-First — 3 trụ cột sync/export)
  └── Telemetry: JSONL Trace (tự dọn 30 ngày) + Langfuse OTLP/HTTP v4
        │
        ▼ (DATABASE_URL)
[Cloud PostgreSQL] (Neon / Supabase / Railway Postgres)
  └── 11 bảng lõi: hội thoại, trí nhớ dài hạn, HITL state, .docx, RAG chunks, Python Tool Vault, gateway KV
```

---

## Bước 1: Chuẩn bị Cơ sở dữ liệu PostgreSQL (giữ trí nhớ trò chuyện vĩnh viễn)
Tạo miễn phí 1 database PostgreSQL tại **Neon (`neon.tech`)**, **Supabase (`supabase.com`)**, hoặc **Railway Postgres** và lấy chuỗi kết nối `DATABASE_URL` (`postgresql://...`).

---

## Bước 2: Deploy Backend Docker Dung Lượng Cao (Chọn 1 trong 3 nền tảng)

### Lựa chọn A — Railway (Nhanh nhất, 1 phút từ GitHub, có sẵn Postgres chung 1 chỗ)
1. Vào [railway.com](https://railway.com) → **New Project → Deploy from GitHub repo** → chọn `hoaQuann/iso-agents`.
2. Railway tự nhận diện [railway.json](railway.json) và build từ [Dockerfile](Dockerfile) (có sẵn LibreOffice + Font Việt + PyMuPDF).
3. *(Tùy chọn)* Bấm **+ New → Database → PostgreSQL** ngay trong project Railway → nối biến `DATABASE_URL` sang service backend.
4. Thêm các biến môi trường trong tab **Variables** *(xem bảng đầy đủ v0.3.0 bên dưới mục Lựa chọn C)*:
   - Bắt buộc: `GEMINI_API_KEY`, `DATABASE_URL` *(hoặc `${{Postgres.DATABASE_URL}}` nếu dùng Postgres của Railway)*.
   - Khuyến nghị: `GEMINI_MODEL_FLASH=gemini-4-hydrogen`, `GEMINI_FALLBACK_MODELS=gemini-2.5-flash`, `CHAT_MEMORY_MODE=direct_long_term`, `ENABLE_CHAT_TOOL_CALLING=true`, `ENABLE_SEMANTIC_QA_CRITIC=true`, `ACCESS_PASSWORD`, `CORS_ALLOW_ORIGINS`.
   - Google Drive *(tùy chọn)*: `GDRIVE_AUTH_MODE=service_account`, `GDRIVE_ROOT_FOLDER_ID`, `GDRIVE_OUTPUT_FOLDER_ID`, `GDRIVE_SERVICE_ACCOUNT_JSON` *(để `local` nếu chưa dùng Drive)*.
   - Telegram Bot Gateway *(tùy chọn — phù hợp Railway always-on)*: `ENABLE_GATEWAY=true`, `TELEGRAM_BOT_TOKEN`, `GATEWAY_ALLOWED_USER_IDS`, `GATEWAY_HMAC_SECRET`.
   - Langfuse Cloud OTLP/HTTP v4 *(tùy chọn)*: `LANGFUSE_ENABLED=true`, `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` (`https://cloud.langfuse.com` EU hoặc `https://us.cloud.langfuse.com` US).
   - *(Tùy chọn cài thêm Docling nặng đọc bảng PDF phức tạp)*: đặt Build Arg `INSTALL_DOCLING=true`.
5. Vào **Settings → Networking → Generate Domain** để lấy URL Backend (VD: `https://iso-agents-production.up.railway.app`).

### Lựa chọn B — Google Cloud Run (Khuyên dùng khi chạy lớn — cùng mạng Google với Gemini & Drive, RAM tới 32GB, Timeout tới 60 phút)
Chạy 1 lệnh duy nhất bằng Google Cloud CLI (`gcloud`):

```bash
gcloud run deploy iso-agent-backend \
  --source . \
  --region asia-southeast1 \
  --memory 2Gi \
  --cpu 2 \
  --timeout 900 \
  --allow-unauthenticated \
  --set-env-vars "GEMINI_API_KEY=YOUR_KEY,GEMINI_MODEL_FLASH=gemini-4-hydrogen,GEMINI_FALLBACK_MODELS=gemini-2.5-flash,CHAT_MEMORY_MODE=direct_long_term,ENABLE_CHAT_TOOL_CALLING=true,ENABLE_SEMANTIC_QA_CRITIC=true,DATABASE_URL=YOUR_POSTGRES_URL,GDRIVE_AUTH_MODE=local,MAX_UPLOAD_SIZE_MB=30"
```
*(Nếu muốn bật thêm `Docling`, tăng `--memory 4Gi` và build với `--build-arg INSTALL_DOCLING=true`. Nếu bật **Telegram Bot Long Polling** `ENABLE_GATEWAY=true`, thêm `--min-instances 1 --no-cpu-throttling` để container không scale-to-zero; không bật polling trên multi-instance.)*
Sau khi chạy xong, Cloud Run trả về URL dạng: `https://iso-agent-backend-xxxxx-as.a.run.app`.

### Lựa chọn C — Render (Tự động từ `render.yaml`)
1. Vào [dashboard.render.com](https://dashboard.render.com) → **New → Blueprint** → chọn repo `hoaQuann/iso-agents`.
2. Render tự đọc [render.yaml](render.yaml) và [Dockerfile](Dockerfile), điền `GEMINI_API_KEY` + `DATABASE_URL` + các biến v0.3.0 (chi tiết xem [DEPLOY_RENDER_SUPABASE.md](DEPLOY_RENDER_SUPABASE.md)) rồi bấm **Apply**.
3. Lấy URL Backend dạng: `https://iso-agent-backend.onrender.com`.

### Kiểm tra nhanh sau khi Deploy Backend (v0.3.0)
Mở 3 URL sau để xác nhận toàn bộ tầng Agent đã sẵn sàng:
- `GET https://<BACKEND-URL>/health` → `"status": "ok"`, `"version": "0.3.0"`, `"storage_mode": "postgresql"`, `"capabilities": { "libreoffice_visual_qa": true, "pymupdf": true }`.
- `GET https://<BACKEND-URL>/api/v1/tools/python-vault` → đủ **4 tool Python built-in đã verify**.
- `GET https://<BACKEND-URL>/api/v1/observability/coherence-review` → kiểm tra sức khỏe **SK-17** (`Skills`, `PythonVault`, `RAG`, `Telemetry`).

> **Danh sách biến môi trường đầy đủ (bao gồm ngân sách token, Docker sandbox, Langfuse OTLP/HTTP v4 & OCR PDF scan):** Xem mục `.env` trong [docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md) và [.env.example](.env.example).

---

## Bước 3: Deploy Frontend trên Vercel & Nối vào Backend Docker

1. Đẩy code lên GitHub (`git add .; git commit -m "Split Vercel frontend + Docker backend"; git push`).
2. Trên Vercel, tệp [.vercelignore](.vercelignore) đã tự động bỏ qua toàn bộ mã Python/Docker, nên Vercel chỉ build thư mục `public/` (~50 KB) trong ~3 giây — **0 MB Lambda, không bao giờ lỗi dung lượng**.
3. **Nối Frontend Vercel với URL Backend Docker theo 1 trong 3 cách tiện nhất:**
   - **Cách 1 (Khuyên dùng cho Production — Reverse Proxy chuẩn, không cần CORS):** Mở [vercel.proxy.example.json](vercel.proxy.example.json), thay `THAY-BANG-URL-BACKEND-CUA-BAN.a.run.app` bằng URL Backend thật từ Bước 2, rồi dán vào [vercel.json](vercel.json) và push lại lên GitHub.
   - **Cách 2 (Cấu hình nhanh bằng file JS):** Sửa `API_BASE_URL` trong [public/config.js](public/config.js) thành URL Backend thật và push. *(Nhớ đặt `CORS_ALLOW_ORIGINS=https://<app>.vercel.app` ở Backend.)*
   - **Cách 3 (Thử nghiệm tức thì không cần deploy lại):** Mở thẳng trang `.vercel.app` → bấm mục **Kết nối Backend Docker** ở góc dưới bên trái Sidebar → dán URL Backend → bấm **Lưu & kết nối lại**.
