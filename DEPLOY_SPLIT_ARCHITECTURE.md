# Hướng Dẫn Triển Khai Kiến Trúc Tách Đôi: Frontend trên Vercel + Backend Docker Dung Lượng Cao (Cloud Run / Railway / Render)

Kiến trúc này dùng **chung 1 repository GitHub duy nhất**, giải quyết triệt để mọi giới hạn:
- **Vercel (Frontend tĩnh `public/`, ~50 KB):** Build trong ~3 giây, tốc độ CDN toàn cầu, **0 MB Python Lambda** → không bao giờ gặp lỗi `LAMBDA_SIZE_EXCEEDED`.
- **Docker Backend (Google Cloud Run / Railway / Render):** Không bị trần 500 MB, không bị timeout 60s, cài sẵn **LibreOffice** (bật tự động tầng **Visual QA 3** để Gemini Vision soi trực tiếp ảnh chụp Banner Header/Footer và bảng Landscape!), **Font tiếng Việt Linux**, **PyMuPDF**, tùy chọn **Docling**, và **Cloud PostgreSQL** lưu vĩnh viễn trí nhớ trò chuyện + file `.docx`.

---

## Sơ Đồ Kết Nối

```text
[Trình duyệt người dùng]
        │
        ▼ (HTTPS — tên miền *.vercel.app)
[Vercel Global CDN] ── Phục vụ giao diện Web App (public/)
        │
        ▼ (Proxy qua vercel.json hoặc public/config.js)
[Backend Docker Container] (Google Cloud Run / Railway / Render)
  ├── FastAPI + 6-Agent LangGraph + 11 Skills Markdown + 6 Kho RAG
  ├── LibreOffice + Font tiếng Việt + PyMuPDF + (Tùy chọn Docling)
  ├── Gemini API (Pro / Flash / Vision)
  └── Google Drive API v3 (Tree-First)
        │
        ▼ (DATABASE_URL)
[Cloud PostgreSQL] (Neon / Supabase / Railway Postgres)
  └── Trí nhớ trò chuyện, Trí nhớ khách hàng dài hạn, State HITL, File .docx, RAG chunks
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
4. Thêm các biến môi trường trong tab **Variables**:
   - `GEMINI_API_KEY`: Khóa Gemini API của bạn
   - `DATABASE_URL`: Chuỗi PostgreSQL (nếu dùng Neon/Supabase hoặc `${{Postgres.DATABASE_URL}}` nếu dùng Postgres của Railway)
   - `GDRIVE_AUTH_MODE`: `local` (hoặc `service_account` kèm `GDRIVE_ROOT_FOLDER_ID`, `GDRIVE_OUTPUT_FOLDER_ID`, `GDRIVE_SERVICE_ACCOUNT_JSON`)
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
  --set-env-vars "GEMINI_API_KEY=YOUR_KEY,DATABASE_URL=YOUR_POSTGRES_URL,GDRIVE_AUTH_MODE=local"
```
*(Nếu muốn bật thêm `Docling`, tăng `--memory 4Gi` và build với `--build-arg INSTALL_DOCLING=true`.)*
Sau khi chạy xong, Cloud Run trả về URL dạng: `https://iso-agent-backend-xxxxx-as.a.run.app`.

### Lựa chọn C — Render (Tự động từ `render.yaml`)
1. Vào [dashboard.render.com](https://dashboard.render.com) → **New → Blueprint** → chọn repo `hoaQuann/iso-agents`.
2. Render tự đọc [render.yaml](render.yaml) và [Dockerfile](Dockerfile), điền `GEMINI_API_KEY` + `DATABASE_URL` rồi bấm **Apply**.
3. Lấy URL Backend dạng: `https://iso-agent-backend.onrender.com`.

> **Kiểm tra Backend đã chạy đủ sức mạnh:** Mở `https://<BACKEND-URL>/health` — bạn sẽ thấy:
> `"storage_mode": "postgresql"` và `"capabilities": { "libreoffice_visual_qa": true, "pymupdf": true }`.

---

## Bước 3: Deploy Frontend trên Vercel & Nối vào Backend Docker

1. Đẩy code lên GitHub (`git add . && git commit -m "Split Vercel frontend + Docker backend" && git push`).
2. Trên Vercel, tệp [.vercelignore](.vercelignore) đã tự động bỏ qua toàn bộ mã Python/Docker, nên Vercel chỉ build thư mục `public/` (~50 KB) trong ~3 giây — **0 MB Lambda, không bao giờ lỗi dung lượng**.
3. **Nối Frontend Vercel với URL Backend Docker theo 1 trong 3 cách tiện nhất:**
   - **Cách 1 (Khuyên dùng cho Production — Reverse Proxy chuẩn, không cần CORS):** Mở [vercel.proxy.example.json](vercel.proxy.example.json), thay `THAY-BANG-URL-BACKEND-CUA-BAN.a.run.app` bằng URL Backend thật từ Bước 2, rồi dán vào [vercel.json](vercel.json) và push lại lên GitHub.
   - **Cách 2 (Cấu hình nhanh bằng file JS):** Sửa `API_BASE_URL` trong [public/config.js](public/config.js) thành URL Backend thật và push.
   - **Cách 3 (Thử nghiệm tức thì không cần deploy lại):** Mở thẳng trang `.vercel.app` → bấm mục **Kết nối Backend Docker** ở góc dưới bên trái Sidebar → dán URL Backend → bấm **Lưu & kết nối lại**.
