# Hướng Dẫn Chạy AI Local (Ollama RAM + GTX 1650) & Chia Sẻ Web Qua Cloudflare Tunnel

Tài liệu này hướng dẫn vận hành **ISO Agent Platform** chạy 100% mô hình AI cục bộ (**0 đồng tiền API**) trên cấu hình máy **AMD Ryzen 5 5600H + 16 GB RAM DDR4 3200 MHz + NVIDIA GeForce GTX 1650 (4 GB VRAM)** và mở thành trang web HTTPS cho bạn bè dùng qua **Cloudflare Tunnel**.

---

## 1. Cấu trúc tối ưu phần cứng đã thiết lập sẵn trên máy

| Thành phần | Thiết lập tối ưu | Lý do kỹ thuật |
| :--- | :--- | :--- |
| **Lưu trọng số AI** | `OLLAMA_MODELS=D:\OllamaModels` | Ổ `C:` chỉ còn ~9.8 GB, chuyển toàn bộ file model sang ổ `D:` (còn >13 GB) để Windows chạy mượt. |
| **Tăng tốc GPU + RAM** | `OLLAMA_FLASH_ATTENTION=1`<br>`OLLAMA_KV_CACHE_TYPE=q8_0`<br>`OLLAMA_NUM_PARALLEL=1`<br>`OLLAMA_NUM_CTX=4096` | Nén KV-Cache 8-bit & tối ưu ngữ cảnh 4096 để đẩy tối đa lớp tính toán vào **4 GB VRAM của GTX 1650**, phần tràn tự động chạy bằng **16 GB RAM DDR4 3200 MHz** kênh đôi. |
| **Model Chat & ISO (Pro + Flash)** | `qwen2.5:7b` (~4.7 GB) | Giữ chung 1 model nóng trên VRAM/RAM để **không bị trễ swap model** khi 8 Agents chuyển tay nhau; rất mạnh tiếng Việt & JSON Schema. |
| **Model Embedding (7 Kho RAG)** | `bge-m3` (~1.2 GB) | Chuẩn Embedding đa ngôn ngữ top đầu cho tiếng Việt (1024 chiều). |
| **Model Vision/OCR (Tùy chọn)** | `qwen2.5vl:3b` (~3.2 GB) | Chỉ cần tải thêm (`ollama pull qwen2.5vl:3b`) và điền `OLLAMA_MODEL_VISION=qwen2.5vl:3b` nếu muốn OCR PDF scan dấu đỏ / ảnh lưu đồ 100% offline. |

---

## 2. Khởi chạy 1 chạm (Local AI + Web + Cloudflare Tunnel)

Mở PowerShell tại thư mục dự án và chạy:

```powershell
cd C:\Users\hoang\.gemini\antigravity\scratch\iso-agent-platform
.\scripts\start_local_tunnel.ps1
```

Sau vài giây, màn hình sẽ hiện link HTTPS dạng:
```text
https://xxxx-yyyy-zzzz.trycloudflare.com
```

- **Cách gửi cho bạn bè đơn giản nhất:** Gửi thẳng link `https://xxxx-yyyy-zzzz.trycloudflare.com` — mở lên là vào thẳng giao diện Web UI đầy đủ 4 Tab.
- **Cách mở qua trang Vercel sẵn có:** Gửi `https://iso-agents.vercel.app?backend=https://xxxx-yyyy-zzzz.trycloudflare.com`.
- **Chỉ chạy riêng trên máy mình (không mở Internet):** `.\scripts\start_local_tunnel.ps1 -LocalOnly` rồi mở `http://localhost:8000`.

---

## 3. Chuyển đổi linh hoạt giữa Local AI (0đ) và Gemini Cloud

Trong file `.env` ở thư mục gốc dự án, bạn chỉ cần sửa **đúng 1 dòng `LLM_PROVIDER`**:

- Chạy **Local LLM (0 đồng API, dùng GTX 1650 + 16 GB RAM)**:
  ```env
  LLM_PROVIDER=ollama
  ```
- Chuyển lại **Gemini Cloud API** (khi cần tốc độ cực nhanh hoặc OCR PDF scan dung lượng lớn):
  ```env
  LLM_PROVIDER=gemini
  ```

---

## 4. Khóa bảo vệ khi chia sẻ link Cloudflare Tunnel cho bạn bè

### Cách 1 — Dùng ngay mã truy cập tích hợp sẵn (10 giây, không cần tài khoản Cloudflare)
Thêm 1 dòng vào file `.env`:
```env
ACCESS_PASSWORD=iso-nhom-minh-2026
```
Khởi động lại script. Khi bạn bè mở link web, trình duyệt sẽ hỏi đúng 1 lần mã này (lưu theo phiên tab); người lạ quét thấy link không thể gọi API hay đọc dữ liệu của bạn.

### Cách 2 — Link cố định vĩnh viễn + Đăng nhập bằng Email OTP (Miễn phí, chuyên nghiệp)
*(Áp dụng nếu bạn có 1 tên miền riêng gắn vào Cloudflare — từ ~25–100k/năm)*:
1. Vào [Cloudflare Zero Trust Dashboard](https://one.dash.cloudflare.com) → **Networks → Tunnels → Create a tunnel → Cloudflared**.
2. Sao chép **Tunnel Token** rồi trỏ Public Hostname (VD: `iso.tenmienban.com`) về `http://127.0.0.1:8000`.
3. Chạy máy với link cố định không bao giờ đổi:
   ```powershell
   .\scripts\start_local_tunnel.ps1 -TunnelToken "<DAN_TOKEN_O_DAY>"
   ```
4. Vào **Zero Trust → Access → Applications → Add an application (Self-hosted)** → nhập danh sách email bạn bè được phép truy cập. Khi bạn bè mở `https://iso.tenmienban.com`, Cloudflare tự gửi mã OTP 6 số về email xác thực trước khi cho vào máy bạn.

---

## 5. Mẹo vận hành mượt trên Laptop Windows
- **Chống ngắt kết nối:** Khi đang mở web cho bạn bè dùng, hãy cắm sạc laptop (để GTX 1650 chạy đủ xung nhịp) và đặt **Power & Sleep → Put device to sleep = Never (Plugged in)**.
- **Kiểm tra phân bổ GPU/RAM trực tiếp:** Mở 1 cửa sổ PowerShell khác và gõ `ollama ps` — cột `PROCESSOR` sẽ hiển thị tỷ lệ GPU/CPU (VD: `65%/35% CPU/GPU`).
- **Tối ưu tốc độ cực đại (100% GPU VRAM):** Nếu thấy `qwen2.5:7b` hơi chậm khi soạn hồ sơ dài, bạn có thể tải thêm `ollama pull qwen2.5:3b` (~1.9 GB) và đặt `OLLAMA_MODEL_FLASH=qwen2.5:3b` hoặc `OLLAMA_MODEL_PRO=qwen2.5:3b` trong `.env` — model 3B nằm gọn **100% trong 4 GB VRAM của GTX 1650** (tốc độ ~40–60 token/giây).
