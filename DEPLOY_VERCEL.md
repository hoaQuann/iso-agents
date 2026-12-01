# Hướng Dẫn Publish ISO Agent Platform Lên Web (GitHub → Vercel) Có Trí Nhớ Trò Chuyện Bền Vững

Tài liệu này hướng dẫn từng bước đưa toàn bộ hệ thống **ISO Agent Platform** lên mạng internet qua **GitHub + Vercel** mà vẫn giữ **100% trí nhớ trò chuyện, hồ sơ doanh nghiệp, trạng thái HITL, kho RAG và tệp Word `.docx` đã xuất** ngay cả khi đóng trình duyệt, đổi máy tính hoặc Vercel Serverless khởi động lại.

---

## 1. Tại sao kiến trúc này giữ được trí nhớ 100% trên Vercel?

Vercel chạy Backend Python ở chế độ **Serverless (không giữ RAM và xóa `/tmp` sau khi ngủ)**, vì vậy dự án đã được thiết kế giải quyết triệt để 4 điểm nghẽn:

| Thách thức trên Vercel | Giải pháp đã tích hợp sẵn trong mã nguồn |
| :--- | :--- |
| **Mất trí nhớ trò chuyện & trạng thái HITL khi serverless ngủ** | Tự động chuyển sang **Cloud PostgreSQL** (Neon / Supabase / Vercel Postgres) ngay khi có biến `DATABASE_URL` (`src/knowledge/persistent_store.py`). Lưu vĩnh viễn 4 bảng: `conversations`, `conversation_messages`, `client_long_term_memory`, `generated_documents`. |
| **Mất file Word `.docx` khi `/tmp` bị xóa** | Nội dung nhị phân `.docx` (`BYTEA`) được lưu trực tiếp trong PostgreSQL → bấm tải lẻ `.docx` hoặc tải `.zip` lúc nào cũng hoạt động, kể cả nhiều ngày sau. |
| **Timeout Serverless khi sinh 8–10 file ISO một lúc** | Giao diện Web (`public/app.js`) tự động gọi API **`POST /api/v1/execute/{task_id}/doc/{doc_code}`** để soạn & kiểm định QA **từng tài liệu một** (chỉ 5–15 giây/request), hiển thị thanh tiến độ theo thời gian thực và không bao giờ dính lỗi Timeout. |
| **Giới hạn dung lượng gói Python 250MB & Streamlit không chạy trên Vercel** | Tách giao diện Web App tĩnh nhẹ (`public/`) chạy thẳng trên **Vercel CDN** + tệp `requirements.txt` tinh gọn (loại bỏ `streamlit`, `pandas`, `pyarrow`, `pywin32`), giữ nguyên 100% lõi FastAPI + LangGraph + Gemini + `python-docx` TCVN 6909:2001. |

---

## 2. Quy Trình 4 Bước Publish Lên GitHub → Vercel

### Bước 1: Tạo Cơ sở dữ liệu PostgreSQL miễn phí (giữ trí nhớ trò chuyện vĩnh viễn)
Chọn **1 trong 2** dịch vụ miễn phí (chỉ mất 1 phút):
- **Cách 1 (Khuyên dùng — 1 click trong Vercel):** Trong Vercel Dashboard → tab **Storage** → **Create Database** → chọn **Neon Postgres** (gói Free hào phóng) → nối trực tiếp vào project Vercel. Vercel sẽ tự động tạo biến `DATABASE_URL` / `POSTGRES_URL`!
- **Cách 2 (Supabase):** Tạo project miễn phí tại `supabase.com` → vào **Settings → Database → Connection string (Transaction/Session Pooler URI)** → copy chuỗi `postgresql://...` để dán vào biến `DATABASE_URL`.

> Không cần tạo bảng thủ công! Lần đầu hệ thống chạy lên, `PersistentWebMemoryStore` và `PartitionedAgenticRAG` sẽ tự động tạo đủ 5 bảng (`conversations`, `conversation_messages`, `client_long_term_memory`, `generated_documents`, `rag_chunks`) và nạp sẵn 6 kho tri thức RAG.

### Bước 2: Đẩy mã nguồn lên GitHub
Tại thư mục dự án `iso-agent-platform`, mở PowerShell và chạy:

```powershell
git init
git add .
git commit -m "Initial commit: ISO Agent Platform with Persistent Web Memory for Vercel"
git branch -M main
git remote add origin https://github.com/<TEN_GITHUB_CUA_BAN>/iso-agent-platform.git
git push -u origin main
```

> File `.gitignore` đã tự động chặn không đẩy `.env`, `secrets/`, `.venv/`, `data/` và `outputs/` lên GitHub để bảo mật khóa API.

### Bước 3: Import lên Vercel & Cấu hình Biến Môi Trường (Environment Variables)
1. Truy cập [vercel.com/new](https://vercel.com/new) → chọn repository `iso-agent-platform` từ GitHub.
2. Để nguyên Framework Preset là **Other** (Vercel tự đọc `vercel.json`, phục vụ `public/` làm giao diện Web và `api/index.py` làm FastAPI Serverless).
3. Vào mục **Environment Variables**, thêm các biến sau:

| Biến môi trường | Bắt buộc? | Giá trị |
| :--- | :---: | :--- |
| `GEMINI_API_KEY` | **Có** | Khóa Gemini API của bạn từ Google AI Studio |
| `DATABASE_URL` | **Có** *(để nhớ vĩnh viễn)* | Chuỗi kết nối PostgreSQL từ Neon / Supabase (tự có nếu nối Neon trên Vercel Storage) |
| `GEMINI_MODEL_PRO` | Tùy chọn | `gemini-2.5-pro` |
| `GEMINI_MODEL_FLASH` | Tùy chọn | `gemini-2.5-flash` |
| `GDRIVE_AUTH_MODE` | Tùy chọn | `local` (mặc định) hoặc `service_account` (nếu nối Google Drive thật) |
| `GDRIVE_ROOT_FOLDER_ID` | Khi nối Drive thật | ID thư mục kho mẫu gốc trên Google Drive (nhớ Share quyền đọc cho email Service Account) |
| `GDRIVE_OUTPUT_FOLDER_ID` | Khi nối Drive thật | ID thư mục đầu ra trên Google Drive (Share quyền Editor cho Service Account) |
| `GDRIVE_SERVICE_ACCOUNT_JSON` | Khi nối Drive thật | Dán toàn bộ nội dung file JSON Service Account thành 1 chuỗi (không cần commit file lên GitHub) |

4. Bấm **Deploy** và đợi ~1–2 phút hoàn tất!

### Bước 4: Kiểm tra xác nhận hệ thống đã lên mạng & bật trí nhớ bền vững
1. Mở đường dẫn `https://<ten-project>.vercel.app/health` — xác nhận trả về:
   ```json
   {
     "status": "ok",
     "dry_run_mode": false,
     "storage_mode": "postgresql",
     "is_vercel": true
   }
   ```
2. Mở trang chủ `https://<ten-project>.vercel.app/`:
   - Nhìn góc dưới cùng thanh bên trái phải hiện 2 nhãn màu xanh: **`DB: PostgreSQL Cloud (Bền vững)`** và **`LLM: Gemini API Live`**.
   - Thử trò chuyện 2 lượt, nhấn **F5 tải lại trang** hoặc mở trên điện thoại/máy tính khác → toàn bộ lịch sử trò chuyện, hồ sơ doanh nghiệp, kế hoạch HITL và nút tải file `.docx` vẫn còn nguyên vẹn!
   - Bạn có thể vào tab **3. Google Drive & 6 Kho RAG** để tải trực tiếp khung hồ sơ tài liệu mẫu (`.docx`, `.pdf`, `.md`, `.xlsx`) vào đúng từng kho tri thức ngay trên web.

---

## 3. Chạy thử giao diện Web Vercel ngay tại máy tính (Local Preview)

Trước khi đẩy lên GitHub, bạn có thể chạy thử chính xác giao diện Web `public/` + FastAPI bằng 1 lệnh duy nhất:

```powershell
uv run uvicorn api.main:app --reload --port 8000
```
Sau đó mở trình duyệt tại `http://127.0.0.1:8000/`.
