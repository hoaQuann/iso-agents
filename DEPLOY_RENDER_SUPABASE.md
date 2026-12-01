# Hướng Dẫn Triển Khai 100% Miễn Phí: Vercel (Frontend) + Render (Docker Free) + Supabase (PostgreSQL Free)

Bộ ba kiến trúc này chạy **miễn phí trọn đời** mà vẫn có **trí nhớ trò chuyện bền vững**, **không bị trần 500 MB của Vercel** và tối ưu nhẹ RAM để không bao giờ bị OOM trên gói **Render Free (512 MB RAM)**.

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
4. Nhập **2 biến môi trường** khi Render hỏi:
   - **`GEMINI_API_KEY`**: Dán khóa API Gemini của bạn *(hệ thống tự nhận diện cả khóa Vertex AI Express `AQ.Ab8...` lẫn khóa AI Studio `AIza...`!)*.
   - **`DATABASE_URL`**: Dán chuỗi **Supabase Pooler URI** ở Bước 1.
5. Bấm **Apply** và chờ Render build Docker (~2–3 phút).
6. Khi trạng thái chuyển sang **Live**, copy URL Backend của bạn (dạng `https://iso-agent-backend.onrender.com`) và mở thử:
   ```text
   https://iso-agent-backend.onrender.com/health
   ```
   Xác nhận trả về `"status": "ok"`, `"storage_mode": "postgresql"` và `"dry_run_mode": false`!

---

## Bước 4: Nối URL Render Vào Frontend Vercel

Bạn chọn **1 trong 2 cách**:

- **Cách A (Thử ngay trong 5 giây — không cần push lại):**
  1. Mở tên miền `.vercel.app` của bạn.
  2. Góc dưới cùng Sidebar bên trái, bấm **Kết nối Backend Docker** → dán `https://iso-agent-backend.onrender.com` → bấm **Lưu & kết nối lại**.
  3. Chờ 2 badge xanh sáng lên: **`DB: Supabase/Postgres Cloud`** và **`LLM: Vertex Express Live`** (hoặc `LLM: Gemini Live`)!
- **Cách B (Cố định vĩnh viễn cho mọi máy/mọi người dùng bằng Reverse Proxy — Khuyên dùng):**
  1. Mở [vercel.proxy.example.json](vercel.proxy.example.json), thay `THAY-BANG-URL-BACKEND-CUA-BAN.a.run.app` bằng `iso-agent-backend.onrender.com` (domain Render thật của bạn).
  2. Dán nội dung đó vào [vercel.json](vercel.json) rồi `git add vercel.json && git commit -m "Connect Vercel proxy to Render backend" && git push`.

---

### Lưu ý khi dùng gói Render Free (512 MB RAM)
- **Tự ngủ sau 15 phút không có truy cập:** Khi mở lại trang web sau 15 phút nghỉ, lần đầu tiên sẽ mất ~25–45 giây để Render đánh thức container — giao diện Web đã có sẵn dòng báo *"Đang đánh thức Render Free..."* và tự thử lại mượt mà. Mọi lịch sử trò chuyện và file `.docx` đều nằm an toàn trên **Supabase PostgreSQL**, không bao giờ bị mất!
- **Khi muốn nâng cấp bật thêm LibreOffice Visual QA hoặc Docling:** Khi nâng lên gói RAM >= 2 GB (Render Starter hoặc Google Cloud Run), chỉ cần truyền Docker Build Arg `INSTALL_LIBREOFFICE=true` và `INSTALL_DOCKER_FULL=true` (và `INSTALL_DOCLING=true` nếu cần).
