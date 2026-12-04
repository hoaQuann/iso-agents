# Hướng Dẫn Publish ISO Agent Platform (v0.3.0) Lên Web (GitHub → Vercel) Có Trí Nhớ Bền Vững

Tài liệu này hướng dẫn triển khai **ISO Agent Platform** lên Internet qua **GitHub + Vercel** mà vẫn giữ **100% trí nhớ trò chuyện dài hạn, hồ sơ doanh nghiệp, trạng thái HITL, 7 kho RAG, Python Tool Vault và tệp Word `.docx` đã xuất** ngay cả khi đóng trình duyệt hoặc Vercel Serverless khởi động lạnh.

> **Lưu ý kiến trúc:** Nếu bạn muốn bật thêm **LibreOffice Visual QA**, **PyMuPDF**, **Telegram Long Polling** hoặc tránh giới hạn gói Lambda, hãy xem mô hình tách đôi miễn phí tại [DEPLOY_RENDER_SUPABASE.md](DEPLOY_RENDER_SUPABASE.md) hoặc [DEPLOY_SPLIT_ARCHITECTURE.md](DEPLOY_SPLIT_ARCHITECTURE.md).

---

## 1. Tại sao giữ được trí nhớ 100% trên Vercel?

| Thách thức trên Vercel | Giải pháp tích hợp sẵn trong mã nguồn (`v0.3.0`) |
| :--- | :--- |
| **Mất trí nhớ & HITL khi serverless ngủ** | `DualDatabaseAdapter` tự chuyển sang **Cloud PostgreSQL** (Neon / Supabase) ngay khi có `DATABASE_URL` / `POSTGRES_URL` — tự khởi tạo đầy đủ các bảng bền vững (`conversations`, `conversation_messages`, `session_summaries`, `client_long_term_memory`, `client_projects`, `generated_documents`, `rag_chunks`, `drive_sync_registry`, `knowledge_staging_buffer`, `python_tool_vault`, `gateway_kv_state`). |
| **Mất file Word `.docx` khi `/tmp` bị xóa** | Nội dung nhị phân `.docx` (`BYTEA`) lưu thẳng trong PostgreSQL → tải lẻ `.docx` hoặc gói `.zip` mọi lúc. |
| **Timeout khi sinh 8–10 file ISO cùng lúc** | Web UI (`public/app.js`) gọi **`POST /api/v1/execute/{task_id}/doc/{doc_code}`** để soạn & QA từng tài liệu một (`5–15s`/request). |
| **Giới hạn dung lượng gói Python** | Giao diện tĩnh nhẹ (`public/`) phục vụ qua **Vercel CDN** + core dependency `< 120 MB` (không gồm `streamlit`, `pandas`, `torch`, `numpy`, SDK Langfuse — dùng `httpx` OTLP/HTTP thuần). |

---

## 2. Quy Trình 4 Bước Publish Lên GitHub → Vercel

### Bước 1: Tạo PostgreSQL Cloud miễn phí
- **Neon Postgres (khuyên dùng — 1 click trên Vercel):** Vercel Dashboard → **Storage → Create Database → Neon Postgres** → nối vào project (tự cấp `DATABASE_URL` / `POSTGRES_URL`).
- **Hoặc Supabase:** Tạo project tại [supabase.com](https://supabase.com) → **Connect → Transaction/Session Pooler URI** (`postgresql://...`).

> Không cần tạo bảng thủ công! Hệ thống tự khởi tạo bảng và nạp dữ liệu khởi tạo cho **7 kho RAG** + **4 tool Python built-in** trong lần chạy đầu tiên.

### Bước 2: Đẩy mã nguồn lên GitHub
```powershell
cd C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform
git push origin main
```
*(File `.gitignore` đã chặn `.env`, `secrets/`, `.venv/`, `data/`, `outputs/`; GitHub Actions CI tại `.github/workflows/ci.yml` tự quét bí mật, chạy `pytest`, `rag_eval` và `SK-17`.)*

### Bước 3: Import lên Vercel & Cấu hình Environment Variables
1. Vào [vercel.com/new](https://vercel.com/new) → chọn repo `hoaQuann/iso-agents`, giữ Framework Preset là **Other**.
2. Thêm các biến trong **Environment Variables**:

| Biến môi trường | Bắt buộc? | Giá trị khuyến nghị |
| :--- | :---: | :--- |
| `GEMINI_API_KEY` | **Có** | Khóa AI Studio (`AIza...`) hoặc Vertex AI Express (`AQ....`) |
| `DATABASE_URL` | **Có** *(để nhớ vĩnh viễn)* | Chuỗi PostgreSQL Pooler từ Neon / Supabase |
| `LLM_PROVIDER` | Tùy chọn | `gemini` |
| `GEMINI_MODEL_PRO` | Tùy chọn | `gemini-2.5-pro` |
| `GEMINI_MODEL_FLASH` | Tùy chọn | `gemini-4-hydrogen` *(không có `.0`)* |
| `GEMINI_FALLBACK_MODELS` | Tùy chọn | `gemini-4-hydrogen,gemini-2.5-flash` |
| `CHAT_MEMORY_MODE` | Tùy chọn | `direct_long_term` *(lưu thẳng trí nhớ dài hạn, không tạm 7 ngày)* |
| `ENABLE_CHAT_TOOL_CALLING` | Tùy chọn | `true` *(bật 11 công cụ tự chủ)* |
| `ENABLE_SEMANTIC_QA_CRITIC` | Tùy chọn | `true` |
| `ACCESS_PASSWORD` | Khuyên dùng nếu mở public | Mã khóa truy cập Web/API |
| `CORS_ALLOW_ORIGINS` | Tùy chọn | `https://<ten-project>.vercel.app` |
| `MAX_UPLOAD_SIZE_MB` | Tùy chọn | `30` |
| `GDRIVE_AUTH_MODE` | Tùy chọn | `local` hoặc `service_account` |
| `GDRIVE_ROOT_FOLDER_ID` | Khi nối Drive thật | Folder ID thư mục `ISO_AGENT_ROOT/` |
| `GDRIVE_OUTPUT_FOLDER_ID` | Tùy chọn | Folder ID `99_DU_AN_KHACH_HANG_DAU_RA/` |
| `GDRIVE_SERVICE_ACCOUNT_JSON` | Khi nối Drive thật | Chuỗi JSON Service Account 1 dòng |
| `LANGFUSE_ENABLED` | Tùy chọn | `true` *(kèm `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL=https://cloud.langfuse.com`)* |

> **Lưu ý:** Không bật `ENABLE_GATEWAY=true` (Telegram Long Polling) trên Vercel Serverless vì Serverless không giữ vòng lặp nền chạy liên tục; hãy chạy Telegram Gateway trên máy Local (`DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md`) hoặc Docker Backend (`DEPLOY_SPLIT_ARCHITECTURE.md`).

3. Bấm **Deploy** và chờ ~1–2 phút.

### Bước 4: Kiểm tra xác nhận
1. Mở `https://<ten-project>.vercel.app/health` → xác nhận `status: "ok"`, `dry_run_mode: false`, `storage_mode: "postgresql"`, `active_model_chat: "gemini-4-hydrogen"`.
2. Mở trang chủ `https://<ten-project>.vercel.app/`:
   - Kiểm tra 4 tab: `1. Trò chuyện (Có trí nhớ)`, `2. Biểu mẫu 3 Khối & HITL`, **`3. Drive, RAG & Vá Skill`**, **`4. 17 Skills & Trí nhớ dài hạn`**.
   - Kiểm tra `GET /api/v1/tools/python-vault` (`count >= 4`) và `GET /api/v1/observability/coherence-review`.

---

## 3. Chạy thử giao diện Web ngay trên máy tính

```powershell
uv run uvicorn api.main:app --reload --port 8000
```
Mở trình duyệt tại `http://127.0.0.1:8000/`. Xem thêm danh mục đầy đủ 38 APIs & công cụ tại [`docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md).
