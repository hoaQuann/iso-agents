# ISO Agent Platform — Hệ Thống Multi-Agent AI Tư Vấn, Soạn Thảo Hồ Sơ ISO, Sales & Kho Tri Thức RAG

Hệ thống Multi-Agent AI xây dựng theo **Kiến trúc 6 Lớp (Blueprint v3.0 Hybrid — Self-Evolving Agentic Platform)**, chuyên trách tư vấn, phân tích số liệu, bán hàng và soạn thảo trọn bộ hồ sơ:
- **Hệ thống Quản lý Tiên tiến:** ISO 9001, 14001, 45001, 22000, HACCP, 13485, 17025, 27001, SA 8000, VietGAP... (hỗ trợ đa phiên bản **`2026`** & tích hợp **IMS / HLS Annex SL**).
- **Công cụ cải tiến NSCL:** 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools (tính toán chính xác qua **Sandbox Python AST/Docker** & **Python Tool Vault v2**).
- **Đa Hợp chuẩn / Hợp quy & Pháp luật VN:** TCVN, QCVN, phương thức đánh giá PT1–PT8, **SQL Multi-CTE pháp lý** & danh mục **HS-Code FTS5 (`2.424` đoạn)**.
- **Đào tạo – Đánh giá nội bộ & Biểu mẫu vận hành:** ISO 19011:2018, quy trình **HITL #1 → #2 → #3**, xuất Word/Excel chuẩn **TCVN 6909:2001 (Unicode NFC)**.
- **Tự động hóa & Giao diện thân thiện:** Giao diện **Day ↔ Night Chibi Sky Studio** (100% phông chữ `Nunito`, đồng hồ số Việt Nam, 5 khung cảnh động), **22 Chat Tools**, **25 Markdown Skills**, **OCR 500+ trang (`tesseract_ocr_mcp`)**, **Telegram Super-App** (Đa phiên `/new` & `/sessions`, Telegram Topics, Voice tiếng Việt `.ogg`, **Telegram Mini App `/tg-app`**), và **Enterprise ISO CRM Hub 4 Trụ cột** (CRM thư mục 2 tầng, AI Knowledge Hub, Năng lực đa tổ chức & So sánh giá 4 nhóm).

---

## Mục Lục 3 Phân Khu

- [**PHÂN KHU 1 — Hướng Dẫn Cài Đặt & Sử Dụng (Non-Code Based)**](#phân-khu-1--hướng-dẫn-cài-đặt--sử-dụng-non-code-based)
  - [1.1. Bật, tắt & tự khởi động 1 chạm (Windows)](#11-bật-tắt--tự-khởi-động-1-chạm-windows)
  - [1.2. Đăng nhập, Phân quyền & Quản lý mật khẩu](#12-đăng-nhập-phân-quyền--quản-lý-mật-khẩu)
  - [1.3. Giao diện Day ↔ Night Chibi Sky Studio & Trợ năng](#13-giao-diện-day--night-chibi-sky-studio--trợ-năng)
  - [1.4. Hướng dẫn thao tác 5 Tab (theo tên mới)](#14-hướng-dẫn-thao-tác-5-tab)
  - [1.5. Sử dụng trên Telegram Bot](#15-sử-dụng-trên-telegram-bot)
  - [1.6. Xử lý nhanh các tình huống thường gặp (FAQ)](#16-xử-lý-nhanh-các-tình-huống-thường-gặp-faq)
- [**PHÂN KHU 2 — Khu Vực Dành Cho Lập Trình Viên (Dev & Operations)**](#phân-khu-2--khu-vực-dành-cho-lập-trình-viên-dev--operations)
  - [2.1. Cài đặt môi trường Dev & Khởi chạy](#21-cài-đặt-môi-trường-dev--khởi-chạy)
  - [2.2. Cấu hình `.env` trọng yếu](#22-cấu-hình-env-trọng-yếu)
  - [2.3. Kiến trúc 6 Lớp, Luồng LangGraph & Hệ sinh thái Agents / Skills / Tools / MCP](#23-kiến-trúc-6-lớp-luồng-langgraph--hệ-sinh-thái-agents--skills--tools--mcp)
  - [2.4. Cấu trúc Mã nguồn & Cơ sở dữ liệu (42 bảng)](#24-cấu-trúc-mã-nguồn--cơ-sở-dữ-liệu-42-bảng)
  - [2.5. Tùy biến, Kiểm thử CI, Observability & Triển khai Production](#25-tùy-biến-kiểm-thử-ci-observability--triển-khai-production)
- [**PHÂN KHU 3 — Cách Lấy & Nạp Kho Tri Thức Cho Agents**](#phân-khu-3--cách-lấy--nạp-kho-tri-thức-cho-agents)
  - [3.1. Kiến trúc Kho Tri Thức 2 Tầng & Quy tắc chống Bias](#31-kiến-trúc-kho-tri-thức-2-tầng--quy-tắc-chống-bias)
  - [3.2. Cách 1 — Chuẩn hóa tài liệu bằng Master Prompt v2 (Non-Tech 4 bước)](#32-cách-1--chuẩn-hóa-tài-liệu-bằng-master-prompt-v2-non-tech-4-bước)
  - [3.3. Cách 2 — Quét OCR tài liệu dài 500+ trang (`tesseract_ocr_mcp`) & Upload đa định dạng](#33-cách-2--quét-ocr-tài-liệu-dài-500-trang-tesseract_ocr_mcp--upload-đa-định-dạng)
  - [3.4. Cách 3 — Đồng bộ hàng loạt từ Google Drive (3 Trụ cột + 2 Vùng cách ly)](#34-cách-3--đồng-bộ-hàng-loạt-từ-google-drive-3-trụ-cột--2-vùng-cách-ly)
  - [3.5. Cách 4 — Nạp qua CLI (`import_curated_kb.py`) & Telegram (`/import`)](#35-cách-4--nạp-qua-cli-import_curated_kbpy--telegram-import)
  - [3.6. Cách 5 — Deep Research tự động & Sidecar Crawler (`SK-18` duyệt tay)](#36-cách-5--deep-research-tự-động--sidecar-crawler-sk-18-duyệt-tay)
  - [3.7. Bảo trì, Chuẩn hóa Embedding & Kiểm định chất lượng RAG](#37-bảo-trì-chuẩn-hóa-embedding--kiểm-định-chất-lượng-rag)

### Bản đồ tài liệu chuyên sâu

| Tài liệu | Mục đích sử dụng |
| :--- | :--- |
| [**`docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`**](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md) | Sổ tay kỹ thuật đầy đủ: 19 module Agents, 25 Skills (`v1.0.0`), 22 Chat Tools, Python Tool Vault v2 (`SK-19`), `SK-15`/`SK-18`/`SK-20`, 83 FastAPI endpoints, lệnh Telegram, Langfuse OTLP & DB schema. |
| [**`docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md`**](docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md) | Kịch bản mở rộng cho AI bên ngoài (bao gồm kịch bản giao Coding Agent nạp hàng loạt thư mục / Google Docs). |
| [**`docs/ISO_AGENT_OPERATIONAL_DESIGN_REPORT.md`**](docs/ISO_AGENT_OPERATIONAL_DESIGN_REPORT.md) | Báo cáo thiết kế vận hành 3 tầng & Deep Research 6 giai đoạn. |
| [**`services/crawler-worker/README.md`**](services/crawler-worker/README.md) | Hướng dẫn Sidecar Node.js/TS Crawler Worker (fail-closed allowlist, `robots.txt`, chống SSRF). |
| [**`AGENTS.md`**](AGENTS.md) | Quy ước rút gọn cho AI Coding Agents (Antigravity, Claude Code, Cursor, Codex, Copilot). |
| [**`DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md`**](DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md) | Triển khai máy cá nhân 1 chạm (Ollama + Hybrid Gemini + Telegram + Cloudflare Tunnel). |
| [**`DEPLOY_VPS_VN_SG.md`**](DEPLOY_VPS_VN_SG.md) | Triển khai 1 lệnh lên VPS Việt Nam / Singapore (`bash scripts/deploy_vps.sh`, Caddy Auto-HTTPS). |
| [**`DEPLOY_RENDER_SUPABASE.md`**](DEPLOY_RENDER_SUPABASE.md) | Triển khai Cloud miễn phí (Vercel Static + Render Docker Free + Supabase PostgreSQL). |
| [**`DEPLOY_SPLIT_ARCHITECTURE.md`**](DEPLOY_SPLIT_ARCHITECTURE.md) | Kiến trúc tách đôi nâng cao (Vercel CDN + Railway / Google Cloud Run / Render Docker). |
| [**`DEPLOY_VERCEL.md`**](DEPLOY_VERCEL.md) | Triển khai nhanh trên Vercel Serverless + Neon/Supabase PostgreSQL. |

---

# PHÂN KHU 1 — HƯỚNG DẪN CÀI ĐẶT & SỬ DỤNG (NON-CODE BASED)

> Bạn **không cần biết lập trình hay gõ dòng lệnh** vẫn có thể bật hệ thống, đăng nhập, hỏi đáp, xuất trọn bộ hồ sơ ISO, bán hàng và sử dụng trên điện thoại qua Telegram.

## 1.1. Bật, tắt & tự khởi động 1 chạm (Windows)

Tại thư mục gốc của dự án, chỉ cần nhấn đúp chuột vào 4 tệp `.bat`:

| Nút bấm | Khi nào dùng? | Kết quả nhận được |
| :--- | :--- | :--- |
| [**`ISO_ON.bat`**](ISO_ON.bat) | Khi dùng trên **chính máy tính của bạn** | Tự bật AI cục bộ (`Ollama`) + máy chủ Web + Telegram Bot và mở sẵn `http://localhost:8000` *(cũng dùng để chuyển từ Tunnel về lại Local)*. |
| [**`ISO_OFF.bat`**](ISO_OFF.bat) | Khi **làm việc xong**, muốn máy nhẹ & tiết kiệm pin/RAM | Shut down sạch toàn bộ (`FastAPI + Telegram Bot + Cloudflare Tunnel + Ollama`), xóa `tunnel_url.txt` cũ — **giữ nguyên** cài đặt tự chạy lần sau. |
| [**`ISO_TOGGLE.bat`**](ISO_TOGGLE.bat) | Công tắc **bật / tắt nhanh 1 chạm** | Đang tắt thì tự bật và mở Web; đang chạy thì tự tắt sạch. |
| [**`ISO_TUNNEL.bat`**](ISO_TUNNEL.bat) | Khi muốn **mở trên điện thoại hoặc gửi link cho đồng nghiệp** dùng từ xa | Bật đường truyền **HTTPS công khai** (`https://*.trycloudflare.com`), tự copy link vào Clipboard (chỉ cần `Ctrl + V` để gửi). Sẽ cảnh báo đỏ nếu bạn chưa đặt `ACCESS_PASSWORD`. |

- **Tự khởi động cùng Windows:** Máy đã cài sẵn chế độ tự bật `ISO_ON + ISO_TUNNEL` mỗi khi mở máy tính, giúp bạn dùng ngay trên máy lẫn điện thoại mà không cần bấm thủ công *(chờ khoảng 10–15 giây sau khi đăng nhập Windows)*.
- **Mã QR & link chuyển hướng ổn định:** Quản trị viên có thể dùng bộ công cụ phụ trợ [`scripts/generate_qr.py`](scripts/generate_qr.py) và [`scripts/tunnel_redirector.py`](scripts/tunnel_redirector.py) để tạo mã QR truy cập nhanh cho đồng nghiệp hoặc khách hàng nội bộ.

> **Mẹo nhỏ:** Nếu mở `http://localhost:8000` chưa thấy trang, hãy nhấn đúp lại **`ISO_ON.bat`**, đợi khoảng 10 giây rồi nhấn **`F5`** tải lại trình duyệt.

## 1.2. Đăng nhập, Phân quyền & Quản lý mật khẩu

- **Đăng nhập bằng `username + password`:** Hệ thống phân tách rõ hai vai trò:
  - **`Admin` (Quản trị viên):** Thấy toàn bộ **5 tab** (bao gồm `3. Admin zone`), xem mọi doanh nghiệp đã xây dựng, duyệt chiết khấu vượt trần và quản lý tài khoản người dùng.
  - **`Member` (Thành viên / Whitelist):** Sử dụng `1. Chatbot`, `2. Tư vấn, đào tạo`, `4. Skills Lists`, và `5. Sales` *(tùy quyền được Admin cấp)*. **Không** truy cập được `3. Admin zone` và chỉ thấy doanh nghiệp do chính mình tạo ra (cô lập tuyệt đối cả Web lẫn Telegram).
- **Người dùng tự đổi mật khẩu:** Thành viên có thể chủ động đổi mật khẩu cá nhân khi đăng nhập.
- **Admin chỉnh sửa tài khoản trực tiếp tại Tab 3 (`3. Admin zone`):**
  - Tạo tài khoản mới, **cập nhật tên hiển thị**, **gắn / sửa Telegram User ID**, hoặc **reset đè mật khẩu trực tiếp** (không cần biết mật khẩu cũ người dùng đã đổi).
  - Bấm **`Sửa quyền`** để bật/tắt từng quyền động (`can_use_chat`, `can_use_delivery`, `can_use_sales`, `can_export_sales_files`, `can_handoff_to_delivery`, `can_view_pricing_catalog`, `is_active`) và kéo thanh trượt trần chiết khấu **`max_discount_pct` (`0%` – `50%`)**.

## 1.3. Giao diện Day ↔ Night Chibi Sky Studio & Trợ năng

- **Phông chữ `Nunito` toàn hệ thống & độ tương phản cao:** Toàn bộ bảng dữ liệu, nhãn, nút bấm và khung chat dùng phông chữ tiếng Việt `Nunito` dễ đọc trên nền kính mờ sáng/tối.
- **Đồng hồ số Việt Nam & 5 khung cảnh Chibi động trên thanh công cụ:**
  - Tự động chuyển giao diện **Ban ngày ↔ Ban đêm** theo **thời gian thực tại Việt Nam (`Asia/Ho_Chi_Minh`)** hiển thị ngay trên thanh công cụ.
  - Các bé **Chibi Agent di chuyển, sinh hoạt sống động** theo từng buổi trong ngày:
    - **Sáng:** Dạo chơi tại công viên tươi mát.
    - **Trưa:** Nghỉ ngơi cùng nhau ở `ISO CAFÉ` và băng ghế đá dưới tán cây.
    - **Chiều:** Ngồi văn phòng làm việc, đi lại, dùng máy `PHOTO`.
    - **Tối:** Cùng nhau đi bộ dưới ánh đèn đường ấm áp.
    - **Đêm:** Đi ngủ (`Zzz`) dưới bầu trời sao và sao băng.
- **Nút Chibi tròn (góc phải trên cùng):** Nhấn vào biểu tượng Chibi tròn trên cùng bên phải để mở bảng mô tả chi tiết trạng thái hiện tại và bộ sưu tập **7 Chibi Agent × 6 trạng thái**.
- **Nút `Tập trung`:** Cho phép tạm dừng chuyển động nền/bầu trời bất cứ lúc nào khi cần tập trung cao độ.
- **Nút `Live Agents` (góc dưới bên phải):** Mở sơ đồ luồng tác nhân trực quan (giống Swarm) theo dõi trực tiếp cả **3 tab/luồng** (*Hồ sơ ISO / HITL #3*, *Chat & Deep Research*, *Tự tiến hóa & Quản trị*), kèm nút **`Đi tới khu vực duyệt`** khi Agent đang dừng chờ con người.
- **Phím tắt trợ năng:** Khi focus ở thanh Tab có thể dùng `←` / `→` hoặc `Home` / `End` để chuyển tab nhanh.

## 1.4. Hướng dẫn thao tác 5 Tab

| Tab | Tên hiển thị | Đối tượng | Chức năng & thao tác chính |
| :-: | :--- | :--- | :--- |
| **1** | **`1. Chatbot`** | Admin & Member | Hỏi đáp có trí nhớ dài hạn xuyên phiên, **22 Chat Tools**, chọn độ sâu **`Nhanh / Chuẩn / Chuyên sâu`** (SSE chạy dần), đính kèm file PDF/Word/Excel/ảnh/ghi âm, bấm nhãn lọc kho tri thức, **vẽ biểu đồ PNG/SVG** và **xuất trực tiếp file Word `.docx`** ngay trong chat. |
| **2** | **`2. Tư vấn, đào tạo`** | Admin & Member *(theo quyền)* | **Bước 1:** Điền biểu mẫu 3 khối (A/B/C), tick chuẩn áp dụng (hỗ trợ cả bản `2026` và ô nhập chuẩn tùy chỉnh), tải PDF sơ đồ tổ chức / ảnh lưu đồ / Excel học viên. Giữ chế độ mặc định **Clone theo file mẫu Google Drive**.<br>**Bước 2 (HITL #1):** Lập kế hoạch và tick chọn **10–15 file/lượt** để AI chạy ổn định.<br>**Bước 3 (HITL #2):** Thực thi & tải **`bundle.zip`** giữ nguyên cây thư mục `.docx`.<br>**Bước 4 (HITL #3):** Đề xuất biểu mẫu vận hành từ tài liệu QA đạt; sửa/duyệt từng cái hoặc bấm **`Duyệt tất cả`** để xuất đồng thời `.docx` + `.xlsx`. |
| **3** | **`3. Admin zone`** | **Chỉ Admin** | Trung tâm quản trị toàn diện: **Kho tri thức 2 tầng** (Upload đa định dạng, đồng bộ Drive, **quét OCR 500+ trang** có thanh tiến độ), **Diff Studio** duyệt thủ công đề xuất `SK-15`/`SK-18`/`SK-19`, **Scorecard Skills**, **Python Tool Vault v2**, **`SK-20` Code Advisor (chỉ đọc)**, **Quản trị tài khoản / Reset mật khẩu / Telegram ID / `Sửa quyền`**, và **Housekeeping** (`Dry-Run` / `Dọn dẹp ngay`). |
| **4** | **`4. Skills Lists`** | Admin & Member | Tra cứu danh mục **25 Skills** đang nạp (kèm phiên bản, mô hình, kho RAG) và kiểm tra trí nhớ dài hạn (`client_long_term_memory`) AI đã lưu theo từng doanh nghiệp. |
| **5** | **`5. Sales`** | Admin & Member *(theo quyền)* | 4 sub-tab tư vấn & bán hàng ISO (*Intake & Quét mã*, *Chat/Demo/8 Tệp*, *CRM & Chuyển giao `HITL #1`*, *Bảng Giá Khung*) + **Enterprise ISO CRM Hub (4 Trụ cột)**:<br>• **CRM & Thư mục 2 tầng:** quản lý khách hàng/nghiệp vụ kèm cây 6 thư mục (`01_Ho_So_Sales`..`04_Ban_Ban_Giao`) đồng bộ `99_DU_AN_KHACH_HANG_DAU_RA`.<br>• **AI Knowledge Hub:** tìm tài liệu kèm tóm tắt tiếng Việt & link Google Drive + nút Admin *Đồng bộ Drive → Catalog*.<br>• **Năng lực đa tổ chức:** tra cứu FTS5 (`ISOCERT`/`ISSQ`/`QUACERT`/`TQC`/đối tác) kèm link PDF/Drive & hạn hiệu lực, import Excel 20 sheet (*Dry-Run/Import*).<br>• **So sánh giá 4 nhóm:** `TESTING`/`CERTIFICATION`/`TRAINING`/`CONSULTING` kèm tỷ giá VCB *(chỉ Admin thấy cột Giá vốn)*. |

## 1.5. Sử dụng trên Telegram Bot & Telegram Mini App (`/tg-app`)

Mở bot Telegram đã kết nối của hệ thống (phải được Admin cấp quyền Telegram User ID trước đó):

- **Lệnh nhanh & điều hướng:**
  - `/menu`, `/start`, `/help` — Mở **bảng điều khiển mobile HTML Card** sắc nét với tên phiên hiện tại, nút nhanh **`➕ Phiên mới`** / **`🗂 Đổi phiên`**, và bàn phím thân thiện ngón cái (tối đa 2 nút/hàng, ký HMAC `≤ 64 bytes`, tự lọc theo `UserPermissions`).
  - `/new [tên]` (`/moi`), `/sessions` (`/phien`), `/rename` — **Đa Phiên Chat độc lập** (cô lập ngữ cảnh & `client_key`, đồng bộ 2 chiều Web Tab 1 `SES-*` ↔ Telegram `TG-*`, lưu trữ mềm, chống IDOR cứng, hỗ trợ **Telegram Topics `message_thread_id`** tách phiên riêng cho từng Topic và giữ `channel="telegram"` khi chat trong phiên Web).
  - `/nangluc` (`/cap`), `/sosanhgia` (`/gia`), `/tailieu` (`/hub`), `/khachhang` (`/crm_folder`) — **Lệnh Enterprise ISO CRM** ngay trên Telegram (tra cứu năng lực đa tổ chức kèm link PDF/Drive, so sánh giá 4 nhóm ẩn giá vốn với non-Admin, AI Knowledge Hub kèm tóm tắt + link Drive, xem khách hàng/nghiệp vụ CRM theo đúng quyền).
  - `/build` *(hủy bằng `/cancel`)* — **Guided Intake Wizard** (hỗ trợ bước lùi `w:step:back`): tạo hồ sơ cho công ty mới hoặc xây thêm cho công ty cũ → nối thẳng **HITL #1 → #2 → #3**.
  - `/projects` (`/hoso`) — Xem từng đợt hồ sơ **tách riêng theo Công ty · Thời gian · Hệ thống ISO**, tải `.docx` lẻ hoặc **trọn bộ `.zip`**.
  - `/forms` (`/bieumau`) — Rà soát, duyệt từng biểu mẫu hoặc bấm **`✅ Duyệt tất cả`** ở HITL #3 (khóa chống bấm đúp lũy đẳng) và nhận file `.docx` + `.xlsx`.
  - `/sales`, `/hs`, `/quote`, `/crm` — Phân hệ **Sales** trên di động (thẻ ảnh so sánh báo giá 2 PA kèm tỷ giá VCB, album biểu đồ `sendMediaGroup`, nút **Admin duyệt chiết khấu vượt trần**, và **Chuyển giao HITL #1** chống bấm đúp).
  - `/research` (`/nghiencuu`) — *(Admin)* Giám sát hàng chờ nghiên cứu, RAG, **duyệt phân trang `SK-18` Staging** và xem thẻ ảnh sức khỏe `SK-17` 4 trụ cột.
  - `/stats` — Thống kê số tài liệu / chunks trên từng kho RAG kèm thẻ ảnh `SK-17`.
  - `/memory` | `/memory del <số>` | `/memory clear` — Xem / xóa trí nhớ dài hạn của riêng bạn.
  - `/import` *(kèm file đính kèm)* — *(Admin)* Nạp tài liệu thẳng vào kho RAG *(gửi file không kèm `/import` sẽ hỏi đáp ngay trên nội dung file đó)*.
  - `/digest` — *(Admin)* Xem & duyệt nhanh các bản vá `skill_patch` đang chờ.
- **Hội thoại tự nhiên & đa phương thức (Chat + Ảnh + Voice `.ogg`):**
  - Trợ lý phản hồi theo giọng **chuyên gia ISO thân thiện** (*"mình"/"em"* – *"anh/chị"* hoặc tên hiển thị), súc tích cho màn hình di động; nội dung dài `> 2.500` ký tự tự động xuất kèm file **Word `.docx`** và gợi ý nút **Next-Step** động.
  - **Hai chiều hình ảnh:** Bot tự gửi thẻ ảnh PNG (`HITL #2`, báo giá 2 PA, sức khỏe `SK-17`), biểu đồ `render_chart_artifact` và album `sendMediaGroup` (tự fallback HTML khi thiếu Pillow); người dùng gửi ảnh chụp ĐKKD, lưu đồ hoặc hiện trường để **OCR & tư vấn trực tiếp** (giới hạn `≤ 20 MB`, kiểm tra magic bytes & chống ZIP/image bomb).
  - **Tin nhắn thoại tiếng Việt (`.ogg`):** Xác thực magic bytes/kích thước `≤ 20 MB` và kiểm tra RBAC/thu hồi trước STT, lọc chống Prompt Injection **`SK-18`** trên transcript, rồi tự định tuyến theo ưu tiên **Wizard → Sales `/hs` & lệnh cấu trúc → Chat**.
- **Telegram Mini App (`/tg-app`):**
  - Mở trực tiếp trong Telegram qua nút **`web_app`** hoặc **Menu Button** *(tự ẩn trong group để tránh lỗi Telegram `BUTTON_TYPE_INVALID`)*. Xác thực chuẩn **Telegram `initData` HMAC**, ánh xạ **Granular RBAC `UserPermissions`** và thu hồi tức thì khi `is_active=False`.
  - Tối ưu cho các thao tác nặng trên điện thoại: duyệt tuần tự **76 tài liệu HITL #2**, duyệt lẻ / 1-tap `approve-all` **50 biểu mẫu HITL #3**, xem **10–12 slide Sales Pitch Deck** (kèm speaker notes & xuất file theo quyền `can_export_sales_files`), và **quản trị Admin RBAC** (CRUD tài khoản, sửa quyền, chỉnh trần chiết khấu, chặn tự khóa/xóa admin cuối).
- **Bảo vệ vận hành 24/7:** `LiveProgressMessage` chống Flood Control (`429` `retry_after`, bỏ qua `400 message is not modified`, xếp lịch gửi bù kết quả cuối), chia chuỗi HTML an toàn theo **UTF-16** (`≤ 4096` / `≤ 1024`), lọc `SK-18` tiếng Việt có/không dấu & zero-width, và giữ RAM gọn với cache có hạn mức.

## 1.6. Xử lý nhanh các tình huống thường gặp (FAQ)

| Tình huống gặp phải | Cách xử lý nhanh |
| :--- | :--- |
| **Không mở được `http://localhost:8000`** | Nhấn đúp lại **`ISO_ON.bat`**, đợi 10 giây rồi nhấn **`F5`**. |
| **Mở link công khai bị hỏi mật khẩu** | Nhập `username` + `password` được Admin cấp (hoặc mật khẩu `ACCESS_PASSWORD` nếu truy cập cổng chung). |
| **Chat trên Telegram nhưng bot không phản hồi** | Nhờ Admin kiểm tra Telegram User ID của bạn đã được gắn vào tài khoản đang hoạt động (`is_active`) trong Tab 3 hoặc `GATEWAY_ADMIN_USER_IDS` chưa. |
| **AI trả lời chậm hoặc báo bận quá tải** | Chờ 1–3 phút để AI tự phục hồi hạn mức; khi chạy Tab 2 nên tick **10–15 file/lượt**. |
| **File PDF scan dài bị đọc sót chữ** | Dùng chế độ **OCR 500+ trang (`tesseract_ocr_mcp`)** tại `3. Admin zone`, hoặc chuyển trước qua **Master Prompt v2 ở Phân khu 3**. |
| **Tạo tài khoản báo lỗi `500` / bận dữ liệu** | Hệ thống đã tối ưu lại khóa SQLite tuyến tính — nếu vẫn gặp, bấm `ISO_OFF.bat` → `ISO_ON.bat` để khởi động sạch hoặc báo Admin kiểm tra log. |

---

# PHÂN KHU 2 — KHU VỰC DÀNH CHO LẬP TRÌNH VIÊN (DEV & OPERATIONS)

## 2.1. Cài đặt môi trường Dev & Khởi chạy

Yêu cầu: **Python ≥ 3.11** (đã kiểm chứng trên 3.12 & 3.14) và [`uv`](https://docs.astral.sh/uv/).

```powershell
# 1. Cài thư viện cốt lõi + bộ công cụ kiểm thử
uv sync --extra dev

# 2. Tạo file .env từ mẫu và điền cấu hình
copy .env.example .env

# 3. Kiểm tra cú pháp & chạy bộ kiểm thử (cô lập DB tạm, KHÔNG đụng data/iso_agent.db)
uv run python -m compileall -q src api scripts evals
uv run --extra dev pytest -v

# 4a. Khởi chạy FastAPI + Web SPA cục bộ (http://localhost:8000)
uv run uvicorn api.main:app --reload --port 8000

# 4b. Hoặc quản lý Task Scheduler tự động chạy cùng Windows
.\scripts\install_autostart_task.ps1 -Action install -Mode local -StartNow -OpenBrowser
.\scripts\install_autostart_task.ps1 -Action status     # Trạng thái Task, /health, Ollama & Tunnel URL
.\scripts\install_autostart_task.ps1 -Action restart    # Khởi động lại nhanh (~5s sau khi sửa .env / code)
.\scripts\install_autostart_task.ps1 -Action stop       # Shut down sạch (thêm -KeepOllama nếu muốn giữ)
.\scripts\install_autostart_task.ps1 -Action pause      # Tạm ngắt tự chạy khi mở Windows
.\scripts\install_autostart_task.ps1 -Action resume     # Bật lại tự chạy + chạy ngay
.\scripts\install_autostart_task.ps1 -Action uninstall  # Gỡ hoàn toàn Task Scheduler
```

## 2.2. Cấu hình `.env` trọng yếu

Xem danh sách đầy đủ trong [`.env.example`](.env.example). Các nhóm biến quan trọng nhất:

- **Chế độ LLM & Embedding (QUAN TRỌNG):**
  - **Hybrid (khuyên dùng trên máy cá nhân):** `LLM_PROVIDER=ollama`, `CHAT_LLM_PROVIDER=gemini`, **`EMBEDDING_PROVIDER=ollama`** (`bge-m3` 1024d — tránh rơi về `hash_fallback_256`), `GEMINI_MODEL_FLASH=gemini-2.5-flash`, `GEMINI_FALLBACK_MODELS=gemini-2.5-flash,gemini-4-hydrogen`.
  - **100% Local Offline (Qwen/Ollama):** `LLM_PROVIDER=ollama`, `CHAT_LLM_PROVIDER=ollama`, `EMBEDDING_PROVIDER=ollama`.
  - **100% Cloud Gemini (Render / Cloud Run / Vercel):** `LLM_PROVIDER=gemini`, `CHAT_LLM_PROVIDER=auto`.
  - *Lưu ý:* Không dùng `.0` trong ID Gemini 4 (`gemini-4-hydrogen`, hệ thống tự chuẩn hóa nếu gõ `gemini-4.0-hydrogen`).
- **OCR quy mô lớn (`tesseract_ocr_mcp`):**
  - `TESSERACT_MAX_WORKERS=3`, `TESSERACT_CHECKPOINT_BATCH_PAGES=25`, `TESSERACT_ENABLE_CHECKPOINT=true`, `MAX_OCR_UPLOAD_SIZE_MB=250`.
- **Deep Research tự động & Cron `08:30`:**
  - `ENABLE_AUTO_DEEP_RESEARCH=true`, `DEEP_RESEARCH_DAILY_QUESTIONS=3` *(có thể nâng lên `5`; trần cứng code là `10`)*, `DEEP_RESEARCH_MAX_PAGES_PER_QUESTION=8`, `DEEP_RESEARCH_MAX_RUN_SECONDS=900`, `SEARCH_PROVIDER_ORDER=tavily,gemini_grounding,searxng`.
- **Bảo mật & Telegram Gateway:**
  - `ACCESS_PASSWORD` *(bắt buộc đặt khi mở Cloudflare Tunnel)*, `GATEWAY_ADMIN_USER_IDS` *(hệ thống tự hợp nhất vào allowlist Fail-Closed)*.
- **Housekeeping & Catch-up Boot:**
  - `ENABLE_AUTO_HOUSEKEEPING=true`, `ENABLE_CRON_CATCHUP_ON_BOOT=true`, `HOUSEKEEPING_TEMPLATE_CACHE_DAYS=30`, `HOUSEKEEPING_TEMPLATE_CACHE_MAX_MB=150`, `HOUSEKEEPING_OUTPUT_DIR_DAYS=30`, `HOUSEKEEPING_KEEP_DB_BACKUPS=2`, `HOUSEKEEPING_LOG_RETENTION_DAYS=14`, `HOUSEKEEPING_KEEP_SKILL_BACKUPS=15`, `TRACE_RETENTION_DAYS=30`.
- **Langfuse Cloud OTLP/HTTP (tùy chọn, 0 SDK nặng):**
  ```env
  LANGFUSE_ENABLED=true
  LANGFUSE_PUBLIC_KEY=pk-lf-...
  LANGFUSE_SECRET_KEY=sk-lf-...
  LANGFUSE_BASE_URL=https://cloud.langfuse.com   # hoặc https://us.cloud.langfuse.com
  ```

## 2.3. Kiến trúc 6 Lớp, Luồng LangGraph & Hệ sinh thái Agents / Skills / Tools / MCP

### Hai chế độ soạn thảo hồ sơ ISO (`Tab 2 — 2. Tư vấn, đào tạo`)

| Tiêu chí | `drive_template_clone` *(Mặc định Web UI — Phương án A)* | `hls_scratch` *(Mặc định API — Khung chuẩn HLS)* |
| :--- | :--- | :--- |
| **Lập kế hoạch (`SK-03`)** | Quét cây Drive (`max_depth=10`, `max_files=300`) lấy toàn bộ `.docx` thật trong `02_He_Thong_ISO_Don_Le/<Chuan>_<Nam>/`, tự bỏ `~$*` & `.tmp`. | Sinh khung tích hợp **7 tài liệu chuẩn HLS** (`QD`, `ST`, `QT-01`, `QT-02`, `QT-SX`, `DT-01`, `DT-02`), tự lược bỏ trùng khi chọn ≥ 2 chuẩn. |
| **Duyệt HITL #1** | Hiển thị đường dẫn `Mẫu Drive` + checkbox từng file (khuyên chạy **10–15 file/lượt**). | Duyệt danh mục + bảng lược bỏ trùng lặp IMS. |
| **Xử lý `.docx`** | **Clone nguyên `.docx` gốc** (`docx_template_tailor.py`): giữ 100% font, viền bảng, ô gộp, Header/Footer, TextBox `w:txbxContent`, field `PAGE`/`NUMPAGES`, nhãn đậm trước `:`. LLM lập `TemplateEditPlan` *(22,000 ký tự / 360 slot)* + lớp thay thế deterministic. | AI sinh JSON `DocumentAST` + RAG + `research_brief_vi`, `TCVN6909DocxEngine` dựng file Word A4 chuẩn 4 cấp mục & Landscape. |
| **Kiểm duyệt QA (`SK-10`)** | Đọc trực tiếp từ `.docx` đã clone: bắt cứng rò rỉ tên DN cũ & TCVN 6909; hạ lỗi lề/banner tùy chỉnh thành `warning`. | Kiểm định đủ 3 tầng cứng (chống rò rỉ, XML A4/TCVN 6909, Semantic QA & Visual QA nếu có LibreOffice). |

```mermaid
flowchart TD
    IN["Tab 2: Hồ sơ 3 Khối\n(Khối A/B/C + Org PDF + Lưu đồ)"] --> INT["SK-01: intake_agent\nChuẩn hóa & kiểm tra trường"]
    INT --> BOSS["SK-03: boss_agent\nQuét Drive Tree-First (max_depth=10)"]
    BOSS --> HITL1{"Cổng duyệt HITL #1\n(Tick chọn file muốn xuất)"}
    HITL1 -->|Phê duyệt từng file| RTE["SK-02 + SK-04: drive_router_agent\nGhim mẫu Drive & truy xuất 9 kho RAG"]
    RTE --> SUB["Bounded Sub-Agents\nCorrective RAG <= 3 vòng"]
    SUB --> SPEC{"Chế độ soạn thảo?"}
    SPEC -->|drive_template_clone| CLONE["specialist_agents + docx_template_tailor\nTemplateEditPlan -> Clone & Patch XML gốc"]
    SPEC -->|hls_scratch| AST["specialist_agents + TCVN6909DocxEngine\nDocumentAST -> Render Word chuẩn A4"]
    CLONE --> QA["SK-10: qa_critic_agent\nLeakage + TCVN 6909 + Semantic + Visual"]
    AST --> QA
    QA -->|Lỗi cứng, retry < 3| SPEC
    QA -->|Sửa đạt sau retry >= 1| SK15["SK-15: skill_reflector\nĐề xuất skill_patch -> Staging duyệt tay"]
    QA -->|Đạt / Hết vòng| OUT["Lưu DB + bundle.zip + Google Drive (tùy chọn)"]
    OUT -->|"Đề xuất biểu mẫu từ tài liệu QA đạt"| FB["form_builder_agent\nTrích xuất .docx/AST + Gợi ý trường (HITL #3)"]
    FB --> HITL3{"Cổng duyệt HITL #3\nSửa/Duyệt lẻ hoặc Duyệt tất cả -> DOCX/XLSX"}
```

### 7 vòng lặp Tự Tiến Hóa có kiểm duyệt (`Self-Evolving v0.4`)
1. **Trí nhớ khách hàng (`client_long_term_memory`):** tự trích, nén khử mâu thuẫn & tra cứu FTS5 xuyên phiên cô lập theo `client_key` (không trộn vào RAG).
2. **Python Tool Vault v2 & `SK-19` Optimizer/Auto-Repair:** kiểm định 100% AST Whitelist + unit test trong Sandbox (`384 MB` RAM cap, chặn `ast.Pow > 10.000`, nhân lặp `> 1.000.000`); tự cách ly `quarantined` sau `3` lỗi runtime liên tiếp; benchmark Champion vs Challenger (`N=5`, trần `≤ 2` lượt/tool/ngày) rồi đẩy `TUP-*` qua `SK-18` chờ duyệt tay; rollback 1 chạm.
3. **Template Field-Mapping Cache (`template_slot_maps`):** nhớ bản đồ slot theo `template_sha256` để tái sử dụng 0-token.
4. **DOCX Edit-Delta Learner (`docx_edit_delta.py`):** so diff cặp `.docx` bạn chỉnh tay vs bản AI xuất, ẩn PII, cập nhật `template_slot_maps` và đề xuất `skill_patch`.
5. **Eval-Gated Skill Evolution (`SK-15` v2 + `skill_evolution_engine.py`):** gom cụm lỗi Jaccard (`≥ 0.55`, lặp `≥ 2` tác vụ/tài liệu), **Shadow A/B Replay (`21` ca)**, **Compaction (`≥ 4` patch / `> 150` dòng)**, **Scorecard `per-doc`/`final-pass`/`per-round`**, rollback từ `skills/_history/`.
6. **Cổng kiểm duyệt `SK-18` (Learning Governor Gatekeeper):** rulebook [`configs/learning_governance_rules.yaml`](configs/learning_governance_rules.yaml) + `strip_invisible_ai_chars()` + 8 regex chống Prompt Injection biến thể; khóa `manual_only` cho `SK-10`, `SK-15`, `SK-17`, `SK-18`, `SK-19`, `SK-20`.
7. **Cố vấn mã nguồn chỉ-đọc `SK-20` (`code_advisor_agent.py`, `READ_ONLY_MODE = True`):** 4 bộ phân tích stdlib (`adv_scan_code_quality` gồm cả 3 tiêu chí AST `schema_state_explosion`, `unprotected_llm_structured`, `async_blocking_io`; `adv_correlate_trace_hotspots`; `adv_check_config_doc_parity`; `adv_check_dependency_budget`), `0` ghi file, từ chối đọc `.env*`.

### Bản đồ Agents, Skills, Chat Tools & MCP Servers

- **19 Module Agent lõi (`src/agents/`):** `boss_agent.py`, `chat_memory_agent.py`, `code_advisor_agent.py`, `coherence_reviewer_agent.py`, `drive_markdown_agent.py`, `drive_router_agent.py`, `form_builder_agent.py`, `formatter_agent.py`, `intake_agent.py`, `intent_dispatcher_agent.py`, `learning_governor_agent.py`, `llm_modality_router_agent.py`, `python_tool_optimizer_agent.py`, `qa_critic_agent.py`, `secretary_reporter_agent.py`, `skill_evolution_engine.py`, `skill_reflector.py`, `specialist_agents.py`, `sub_agent_runner.py`.
- **Phân hệ Sales (`src/sales/agents/`):** `intake_and_classifier.py`, `proposal_agents.py`, `qa_critic.py` (điều phối chuỗi 8 tác nhân Sales `SK-21..SK-24`, QA Critic 7 bất biến, 12 Golden Evals `E01–E12`, PDCA QC `8/8`).
- **25 Markdown Skills (`skills/01..25-*.md`, `version: "1.0.0"`, khóa SHA-256 frontmatter):**
  - `SK-01..SK-04`: Intake, Drive Tree Navigation, IMS Planner (`HITL #1`), Multi-Bucket & Corrective RAG.
  - `SK-05..SK-10`: Soạn thảo ISO, NSCL, Hợp chuẩn/Hợp quy, Đào tạo/ĐGNB, Formatter TCVN 6909, QA Critic (`manual-only`).
  - `SK-11..SK-14`: Conversational Memory Chat (**22 Chat Tools**), Staging Curation, Drive→Markdown, Modality Router.
  - `SK-15..SK-20`: Skill Reflector v2, Programmatic Data Analysis, Coherence Reviewer, Learning Governor, Python Tool Optimizer, Code Advisor (`manual-only`).
  - `SK-21..SK-24`: Sales Intake & Classifier, Product Codes RAG (HS/VSIC/IAF/ISO 22003), Roadmap/Quotation/Deck, Sales QA Critic 7 bất biến.
  - `SK-25`: Intent Dispatcher & 3-Zone Task Router (`intent_dispatcher_agent.py`) — đọc hiểu đầu vào, khoanh vùng 3 lớp (`fixed_deterministic` / `ai_expert_synthesis` / `client_hygiene_qa`) và phân rã task cho đúng Agent trên cả Sales, Chatbot & Delivery.
- **22 Chat Tools (`SK-11`, Native Function Calling `≤ 4` vòng):**
  - *Tri thức & trí nhớ (4):* `search_knowledge_base`, `search_long_term_memory`, `save_memory_fact`, `forget_memory_fact`.
  - *SQL Multi-CTE Pháp lý (2):* `query_legal_vertical_and_matrix`, `audit_enterprise_legal_gap`.
  - *Sales & HS-Code (5):* `scan_product_hs_and_industry_codes`, `calculate_iso_quotation`, `search_sales_hs_catalog` *(dùng chung)*, `get_vietcombank_usd_rate`, `list_crm_companies`.
  - *Google Drive (2):* `inspect_google_drive_tree`, `fetch_drive_template_preview`.
  - *Sandbox & Python Vault (4):* `run_python_analysis`, `list_python_tools`, `run_saved_python_tool`, `register_python_tool`.
  - *Workflow & Quản trị (3):* `propose_iso_plan_hitl1`, `review_learning_governance`, `optimize_or_repair_python_tool`.
  - *Biểu đồ & Tài liệu Word (2):* `render_chart_artifact` (PNG), `export_chat_docx` (`.docx` TCVN 6909 hoặc điền mẫu Drive).
- **10 Built-in Python Vault Tools (`python_tool_vault`):** `calc_defect_rate_ppm`, `calc_process_capability_cpk`, `calc_pareto_80_20`, `calc_5s_audit_score`, `calc_oee_availability_perf_qual`, `calc_hira_risk_matrix`, `calc_fmea_rpn_ap`, `calc_six_sigma_dpmo`, `calc_iso19011_audit_mandays`, `calc_aql_sampling_2859`.
- **3 MCP Servers (`configs/mcp_servers.yaml`) + A2A (`/.well-known/agent.json`):**
  - `google_drive_iso` (`src/protocols/gdrive_mcp_server.py`) — duyệt cây & đọc tài liệu Google Drive 3 Trụ cột.
  - `tesseract_ocr_mcp` (`src/protocols/tesseract_ocr_mcp_server.py`, **6 MCP tools**): `tesseract_ocr_health`, `tesseract_ocr_local_file`, `tesseract_ocr_drive_file`, `tesseract_ocr_ingest_to_rag`, `tesseract_ocr_start_job`, `tesseract_ocr_job_status`.
  - `sales_iso_mcp` — tích hợp công cụ tư vấn, báo giá & quét mã cho phân hệ Sales.

## 2.4. Cấu trúc Mã nguồn & Cơ sở dữ liệu (42 bảng)

- `ISO_ON.bat`, `ISO_OFF.bat`, `ISO_TOGGLE.bat`, `ISO_TUNNEL.bat` — Bộ 4 nút nhấn 1 chạm trên Windows.
- `api/` — `main.py` (**83 FastAPI endpoints** + RBAC middleware + `_SelectiveGZipMiddleware` bỏ qua SSE/nhị phân + `_CachedStaticFiles`), `auth_routes.py` (login/logout/đổi mật khẩu/quản trị user `400`/`503` handling), `ocr_routes.py` (upload 250 MB & 5 endpoints job OCR), `forms_bulk_routes.py`, `sales_routes.py` (16 endpoints `/api/v1/sales/*` + webhook fail-closed), **`enterprise_routes.py`** (`/api/v1/enterprise/*`), **`telegram_webapp_routes.py`** (`/api/v1/tg-webapp/*`), `index.py` (Vercel), `scheduler.py`, `gateways/` (`base_gateway.py`, `telegram_adapter.py`, **`telegram_media.py`**, **`telegram_enterprise.py`**, `telegram_ui.py`, `telegram_actions.py`, `telegram_wizard.py`, `telegram_sales.py`).
- `configs/` — `models.yaml`, `knowledge_buckets.yaml` *(2 tầng: Tổng quát vs Nghiệp vụ)*, `formatting_tcvn6909.yaml`, `field_applicability.yaml`, `mcp_servers.yaml`, `learning_governance_rules.yaml`, `authorized_web_sources.yaml`, `research_syllabus.yaml`, `sales_kb/`.
- `skills/` — **25 Markdown Skills** (`SK-01` → `SK-25`); backup tại `skills/_history/` (gitignored).
- `src/enterprise/` — 4 trụ cột Enterprise ISO CRM (`crm_service.py`, `knowledge_hub_service.py`, `capability_importer.py`, `pricing_service.py`).
- `src/sales/` — Phân hệ Sales (`repository.py`, `hs_catalog_fts.py`, `schemas.py`, `exchange_rate.py`, `pricing_calculator.py`, `orchestrator.py`, `golden_evals.py`, `delivery_handoff.py`, `agents/`, `exporters/`).
- `src/agents/` — 19 module agent lõi.
- `src/core/` — `settings.py`, `user_auth.py` (Granular RBAC `UserPermissions`, PBKDF2-SHA256, token `iso1.*`), **`enterprise_rbac.py`** (Fail-Closed giá vốn/giá bán/`max_discount_pct`/`required_permission`/grant), `guardrails_pii.py`, `state.py`, `llm_router.py`, `hardware_profiler.py`, `skill_loader.py`, `guardrails.py`, `telemetry.py`, `live_graph_bus.py`, `housekeeping.py`, `tier_architecture.py`.
- `src/graphs/` — `main_workflow.py` (LangGraph `StateGraph`, HITL #1/#2).
- `src/knowledge/` — `db_adapter.py` *(retry transient SQLite lock)*, **`schema_migrations.py`** (migration `003` + FTS5 + checksum SHA-256), `ingestion.py` *(đồng bộ FTS5 tuyến tính $O(N)$ + fast-path `COUNT(*)` tránh khóa DB)*, `rag_pipeline.py`, `legal_cte_engine.py`, `persistent_store.py` *(_init_cold_fts_index $O(N)$)*, `session_compressor.py`, `staging_memory.py`, `learning_store.py`, `web_staging_bridge.py`, `deep_research_engine.py`, `autonomous_research_loop.py`, `memory.py`.
- `src/tools/` — `drive_tree_tools.py`, `markdown_converter.py`, `multimodal_parsers.py`, `office_tools.py`, `sandbox_executor.py`, `python_tool_vault.py`, `legal_chat_tools.py`, `sales_chat_tools.py`, **`tesseract_ocr_tools.py`**, **`tesseract_ocr_jobs.py`**.
- `src/formatting/` — `docx_template_tailor.py`, `operational_form_renderer.py`, `docx_edit_delta.py`, `tcvn6909_validator.py`, `tcvn6909_docx_engine.py`, `chart_renderer.py`, `org_chart_renderer.py`, `visual_preview.py`.
- `src/protocols/` — `a2a_server.py`, `mcp_client.py`, `gdrive_mcp_server.py`, **`tesseract_ocr_mcp_server.py`**.
- `scripts/` — `deploy_vps.sh`, `start_local_tunnel.ps1`, `install_autostart_task.ps1`, `import_curated_kb.py`, **`import_issq_capabilities.py`**, `reindex_embeddings.py`, `run_coherence_review.py`, `run_learning_governor.py`, `seed_legal_matrix.py`, `ingest_sales_rag_docs.py`, **`generate_qr.py`**, **`tunnel_redirector.py`**.
- `public/` — Web SPA 5 tab (`index.html`, `styles.css`, **`sky_studio.css`**, **`chibi_cast.js`**, `app.js`, `sales_console.js`, **`enterprise_hub.js`**, `config.js`, `live_topology.js`, `live_topology.css`) + **`tg-app/`** (Telegram Mini App ES Module thuần gắn tại `/tg-app`: `index.html`, `styles.css`, `api.js`, `app.js`, `hitl2.js`, `hitl3.js`, `pitch_deck.js`, `admin_rbac.js`).
- `evals/` — `test_suite.py`, `sales_eval_suite.py`, `test_rbac_web_telegram.py`, `test_legal_cte.py`, `test_knowledge_taxonomy_rbac.py`, **`test_telegram_ux_media_persona.py`** (`32` tests), **`test_telegram_miniapp_rbac_hitl.py`** (`9` tests), **`test_milestone1_schema_migration.py`** (`8` tests), **`test_milestone2_enterprise_services.py`** (`5` tests), **`test_milestone3_enterprise_ui_and_telegram.py`** (`4` tests), `golden_qa.yaml`, `rag_eval.py`.
- `services/crawler-worker/` — Sidecar Node.js/TS tách biệt (không nằm trong bundle Python `< 120 MB`).
- **Cơ sở dữ liệu kép (`DualDatabaseAdapter` — 42 bảng nền gốc + Migration `003` Enterprise CRM):** gồm 26 bảng lõi + 6 bảng ma trận pháp lý (`001_add_legal_cte_matrix.sql`) + 9 bảng `sales_*` (`002_add_sales_domain_and_rbac.sql`) + **15 bảng Enterprise CRM + 2 FTS5** (`migrations/003_enterprise_crm_4_pillars_{up,down}.sql`: `crm_*`, `knowledge_document_catalog*`, `provider_organizations`, `capability_*`, `service_pricing_catalog`, `multi_org_quotes*`, `rbac_resource_grants`, `schema_migrations`). Báo cáo đối chiếu 21 sheet ISSQ: [`docs/PHASE1_ISSQ_CAPABILITY_AND_DB_SCHEMA_AUDIT.md`](docs/PHASE1_ISSQ_CAPABILITY_AND_DB_SCHEMA_AUDIT.md).

## 2.5. Tùy biến, Kiểm thử CI, Observability & Triển khai Production

### Bảng tùy biến nhanh ("Muốn sửa gì → Mở tệp nào?")

| Nhu cầu tùy biến | Tệp cần sửa |
| :--- | :--- |
| **Đổi model AI, OCR, Research, Telegram, mật khẩu** | `.env` (tham khảo [`.env.example`](.env.example)) → `install_autostart_task.ps1 -Action restart` |
| **Sửa quy tắc / SOP của Agent** | `skills/01..25-*.md` (giữ nguyên YAML frontmatter) hoặc duyệt bản vá ở Tab 3 |
| **Chỉnh luật kiểm duyệt `SK-18`** | [`configs/learning_governance_rules.yaml`](configs/learning_governance_rules.yaml) & [`knowledge_base/05_doc_control_and_ims/learning_governance_policy.md`](knowledge_base/05_doc_control_and_ims/learning_governance_policy.md) |
| **Thêm tiêu chuẩn checkbox ở Tab 2** | `MGMT_OPTIONS` trong [`public/app.js`](public/app.js), `_KNOWN_STD_CODES`, `_KNOWN_DRIVE_STD_CODES` (hoặc gõ thẳng ô `fMgmtCustom`) |
| **Chỉnh thay thế in-place `.docx` / QA** | [`src/formatting/docx_template_tailor.py`](src/formatting/docx_template_tailor.py), `src/formatting/tcvn6909_validator.py`, `src/agents/qa_critic_agent.py` |
| **Thêm công cụ Python vào Vault** | `POST /api/v1/tools/python-vault/register` hoặc tool chat `register_python_tool` (kèm ≥ 1 unit test) |
| **Bật nguồn web/RSS/Sitemap được phép** | [`configs/authorized_web_sources.yaml`](configs/authorized_web_sources.yaml) (mặc định `enabled: false`) |
| **Chỉnh ngưỡng Housekeeping tự động** | Các biến `HOUSEKEEPING_*` trong `.env` hoặc chạy `POST /api/v1/scheduler/housekeeping` (`dry_run=true` mặc định) |

### Lệnh kiểm chứng CI & Observability trước khi commit / push

```powershell
node --check public\app.js
node --check public\live_topology.js
node --check public\sales_console.js
node --check public\enterprise_hub.js
node --check public\chibi_cast.js
Get-ChildItem public\tg-app\*.js | ForEach-Object { node --check $_.FullName }
uv run python -m compileall -q src api scripts evals
uv run --extra dev pytest -q
uv run python evals/rag_eval.py --use-vector
uv run python scripts/run_coherence_review.py --no-trace
uv run python scripts/run_learning_governor.py --trigger cli --no-auto-reject
```

- **Telemetry v2:** Ghi 18 loại sự kiện vào `outputs/traces/YYYY-MM-DD.jsonl` (`latency_ms` + token counters, tự dọn sau `30` ngày).
- **Bảo mật & Triển khai Production:**
  - **Tuyệt đối không commit** `.env`, `secrets/*.json`, `data/*.db`, `data/*.bak_*`, `outputs/`.
  - **Triển khai VPS VN / Singapore (1 lệnh):** `bash scripts/deploy_vps.sh` (`docker-compose.vps.yml`, Caddy Auto-HTTPS `flush_interval -1`, Cloudflare Tunnel — xem [`DEPLOY_VPS_VN_SG.md`](DEPLOY_VPS_VN_SG.md)).
  - Giữ `[project].dependencies` lõi gọn nhẹ (`18/28` gói, `< 120 MB` trần Vercel Serverless; `python-pptx` nằm riêng ở optional extra `sales`).
- **Tối ưu & bảo vệ lõi gần đây:**
  - Sửa lỗi `500 Internal Server Error` (`sqlite3.OperationalError: database is locked`) khi tạo tài khoản / quét nền do truy vấn FTS5 `WHERE NOT EXISTS` trên cột `UNINDEXED` ($O(N^2)$) → chuyển sang đồng bộ $O(N)$ + fast-path `COUNT(*)` trong `ingestion.py` & `persistent_store.py`.
  - Mở rộng `tesseract_ocr_mcp` đa luồng + checkpoint/resume (đã kiểm chứng thực tế quét **1.744 trang** PDF đạt `100%` độ phủ trong 11 phút).
  - Bổ sung `_SelectiveGZipMiddleware` & `_CachedStaticFiles` (`api/main.py`), giao diện Day ↔ Night Chibi Sky Studio (`sky_studio.css`, `chibi_cast.js`, 100% `Nunito`, sửa lỗi `prefers-reduced-motion` làm đứng animation trên Windows 11).
  - Nâng cấp **Telegram Super-App & Red-Team Hardening**: giọng chuyên gia thân thiện (`SK-11`), chia chuỗi HTML theo **UTF-16**, thẻ ảnh PNG Pillow có fallback, chống `429` (`LiveProgressMessage` + gửi bù không chặn pipeline), chặn **OOXML ZIP/image bomb** & stream tải `≤ 20 MB`, lọc **`SK-18`** tiếng Việt có/không dấu & zero-width, `_EXPORT_CACHE` tái tạo nút theo RBAC & `agreed_revision`, nhận **Voice `.ogg`** (`≤ 20 MB`), và **Telegram Mini App `/tg-app`** xác thực `initData` HMAC + `UserPermissions`.
  - Bổ sung **Telegram Multi-Session & Enterprise ISO CRM (Cột mốc 1–3)**: lệnh `/new`, `/sessions`, `/rename`, **Telegram Topics** (`message_thread_id`), đồng bộ 2 chiều Web ↔ Telegram, chống IDOR, mất cập nhật `LiveProgressMessage`, `answerCallbackQuery` trước semaphore; Migration `003` (**15 bảng + 2 FTS5**, backup & rollback sạch), importer 20 sheet Viện ISSQ (`1.417` phạm vi năng lực, `17` chứng nhận, `80` văn bản pháp lý), REST API `/api/v1/enterprise/*`, **Web SPA Enterprise Hub** trong Tab 5, kết nối tóm tắt + link Drive vào `search_knowledge_base`, và 4 lệnh Telegram `/nangluc`, `/sosanhgia`, `/tailieu`, `/khachhang`.

---

# PHÂN KHU 3 — CÁCH LẤY & NẠP KHO TRI THỨC CHO AGENTS

## 3.1. Kiến trúc Kho Tri Thức 2 Tầng & Quy tắc chống Bias

Hệ thống tách bạch kho tri thức thành **2 tầng** theo [`configs/knowledge_buckets.yaml`](configs/knowledge_buckets.yaml):

| # | Mã kho / Danh mục | Tầng / Phân hệ | Quyền RBAC | Nội dung chuẩn nên nạp |
| :-: | :--- | :--- | :--- | :--- |
| 1 | `kb_vietnam_laws` *(+ `legal_documents` SQL Multi-CTE)* | **Tầng 1 — Tổng quát** | Mọi tài khoản | Luật, Nghị định (`NĐ-CP`), Thông tư (`TT-...`), Quyết định hiện hành (BVMT, ATVSLĐ, ATTP, PCCC, văn thư NĐ 30/2020...). |
| 2 | `kb_iso_standards` | **Tầng 1 — Tổng quát** | Mọi tài khoản | Tiêu chuẩn ISO/HACCP/IATF/FSSC/SA 8000/VietGAP gốc & hướng dẫn triển khai theo điều khoản. |
| 3 | `kb_conformity_regulations` | **Tầng 1 — Tổng quát** | Mọi tài khoản | Tiêu chuẩn sản phẩm TCVN, Quy chuẩn kỹ thuật QCVN, phương thức đánh giá PT1–PT8, công bố HC/HQ, dấu CR/CS. |
| 4 | `kb_productivity_tools` | **Tầng 1 — Tổng quát** | Mọi tài khoản | Công cụ NSCL: 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools, OEE, VSM. |
| 5 | `kb_training_audit` | **Tầng 1 — Tổng quát** | Mọi tài khoản | Đào tạo nhận thức, đánh giá nội bộ ISO 19011:2018, checklist, ngân hàng câu hỏi, tình huống NC/OFI. |
| 6 | `kb_org_products` | **Tầng 1 — Tổng quát** | Mọi tài khoản | Danh mục sản phẩm, dịch vụ chứng nhận/tư vấn/đào tạo, năng lực chỉ định & phạm vi phục vụ của tổ chức. |
| — | `sales_hs_catalog_fts` *(FTS5 riêng)* | **Tầng 1 — Tổng quát** | Mọi tài khoản | Danh mục mã **HS-Code** (`2.424` đoạn) — **tách riêng khỏi vector RAG**. |
| 7 | `kb_doc_control_and_ims` | **Tầng 2 — Chuyên gia** | `can_use_delivery` | Cấu trúc bậc cao HLS/Annex SL, tích hợp IMS, quy tắc mã hóa & kiểm soát tài liệu/hồ sơ. |
| 8 | `kb_formatting_tcvn6909` | **Tầng 2 — Chuyên gia** | `can_use_delivery` | Quy chuẩn trình bày văn bản A4, lề, bảng biểu & bộ mã tiếng Việt Unicode TCVN 6909:2001. |
| 9 | `kb_sales_playbook` | **Tầng 2 — Sales** | `can_use_sales` | Hợp đồng mẫu, báo giá 2 PA, Pitch Deck 10 slide, gói combo SP, PPL triển khai `M1–M10`, chính sách chiết khấu. |
| — | `marketing` *(Dự kiến)* | **Tầng 2 — Marketing** | `planned` | Slot chờ mở rộng, chưa kích hoạt. |

> **3 Quy tắc vàng chống Bias & lệch dữ liệu:**
> 1. **KHÔNG nạp danh mục mã HS-Code** (VD: `PL_TT_31_2022_BTC_Danh_Muc_Hang_Hoa_XNK_HS_Code.pdf`/`.doc`) vào `kb_iso_standards` hoặc `kb_vietnam_laws` — mã HS-Code phải nằm riêng trong **`sales_hs_catalog_fts`** để không làm nhiễu điểm BM25 khi tra điều khoản ISO hoặc luật.
> 2. **KHÔNG nạp trùng nhiều định dạng của cùng 1 văn bản** (ví dụ: không nạp cả `.doc` lẫn `.pdf` của cùng `QD_36_2025_TTg...`).
> 3. **Luôn khóa `EMBEDDING_PROVIDER=ollama`** trong `.env` (khi có Ollama chạy cục bộ) để mọi chunk mới đều dùng chung vector **`ollama:bge-m3` (`1024d`)**, tuyệt đối tránh rơi về vector giả `hash_fallback_256` hoặc trộn lẫn chiều `256d / 1024d / 3072d`.

## 3.2. Cách 1 — Chuẩn hóa tài liệu bằng Master Prompt v2 (Non-Tech 4 bước)

Trước khi nạp tài liệu dài, bản scan PDF, bảng Excel phức tạp, slide đào tạo hoặc văn bản luật/TCVN/QCVN vào **Tab 3 (`3. Admin zone`)**, bạn nên dùng AI Web bên ngoài (ChatGPT, Gemini, Claude, NotebookLM) cùng **Master Prompt v2** dưới đây để chuyển từng tài liệu thành file `.md` sạch **100% không mất dữ liệu**.

1. **Bước 1:** Mở **ChatGPT / Gemini / Claude / NotebookLM** và đính kèm **1 tài liệu gốc**.
2. **Bước 2:** Copy toàn bộ khung **Master Prompt v2** bên dưới gửi kèm tài liệu. Nếu AI dừng ở dòng `<!-- HẾT PHẦN X | Gõ "Tiếp tục" ... -->`, gõ **`Tiếp tục`** đến khi nhận được mục **`TỔNG HỢP KIỂM TRA ĐỘ PHỦ`**.
3. **Bước 3:** Mở **Notepad**, dán nối tiếp các phần vào **1 file duy nhất** (chỉ giữ 1 khối YAML `---` ở đầu Phần 1) → `Ctrl + S` → *Save as type:* **`All Files (*.*)`** → đặt tên không dấu đuôi `.md` (VD: `ND_08_2022_ND_CP.md`) → *Encoding:* **`UTF-8`**.
4. **Bước 4:** Vào **Web UI → `3. Admin zone` → Nạp lẻ từng tệp vào kho RAG**, chọn đúng `target_bucket` và bấm **`Nạp vào kho RAG`** *(hoặc gửi file `.md` vào Telegram kèm caption `/import`)*.

### Lệnh Master Prompt v2 (Copy nguyên khối)

```text
# VAI TRÒ & NHIỆM VỤ
Bạn là Chuyên gia Kiến trúc Tri thức (Knowledge Engineer) cho hệ thống AI tư vấn ISO, Năng suất Chất lượng (NSCL), Hợp chuẩn/Hợp quy và Pháp luật Việt Nam (`iso-agent-platform`).

Nhiệm vụ của bạn: Đọc toàn bộ tài liệu gốc tôi cung cấp (PDF thường, PDF scan OCR, Word, Excel, Slide, văn bản pháp luật, tiêu chuẩn, tài liệu đào tạo hoặc quy trình nội bộ) và tổng hợp chi tiết 100% thông tin, dữ liệu, nội dung sang định dạng Markdown có cấu trúc chuẩn RAG để nạp trực tiếp vào kho tri thức cho các AI Agent.

Nguyên tắc cốt lõi: KHÔNG tóm tắt sơ sài làm mất dữ liệu gốc — KHÔNG bỏ sót số liệu, bảng biểu, điều khoản, ngoại lệ, phụ lục — KHÔNG bịa đặt thông tin ngoài tài liệu.

---

# BƯỚC 1: KHỐI METADATA YAML FRONTMATTER (BẮT BUỘC Ở ĐẦU FILE)
Đặt chính xác khối YAML sau ở dòng đầu tiên của kết quả (chỉ xuất ở Phần 1 nếu tài liệu phải chia nhiều phần). Dùng dấu ngoặc kép chuẩn `"..."`, không dùng ngoặc cong:

---
target_bucket: "<CHỌN ĐÚNG 1 TRONG 9 BUCKET ID BÊN DƯỚI>"
source_title: "<Tên đầy đủ, chính xác bằng tiếng Việt của tài liệu>"
doc_code: "<Mã viết tắt ASCII không dấu, không khoảng trắng, nối bằng _>"
standard_codes: ["<Mã tiêu chuẩn / số hiệu văn bản chính>", "<Mã song song nếu có>"]
legal_doc_no: "<Số hiệu văn bản pháp luật, ví dụ: 08/2022/NĐ-CP; để "" nếu không phải văn bản luật>"
legal_domain: "<environmental | ohs_safety | food_safety | conformity | document_admin | general>"
effective_status: "<in_force | amended | superseded>"
effective_date: "<YYYY-MM-DD hoặc "" nếu tài liệu không nêu>"
keywords: ["<8 đến 15 từ khóa tra cứu thực tế, gồm cả từ viết tắt và cách hỏi thông dụng>"]
summary: "<2–3 câu mô tả rõ phạm vi áp dụng, đối tượng điều chỉnh và giá trị cốt lõi của tài liệu>"
---

Bảng chọn `target_bucket` (CHỈ CHỌN ĐÚNG 1 MÃ — KHÔNG nạp danh mục HS-Code vào các kho này):
1. `kb_iso_standards` — Tiêu chuẩn ISO/TCVN ISO/HACCP/FSSC/BRCGS/IATF gốc & hướng dẫn triển khai theo điều khoản.
2. `kb_productivity_tools` — Công cụ & phương pháp NSCL (5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools, OEE, VSM).
3. `kb_conformity_regulations` — Chứng nhận hợp chuẩn (TCVN), hợp quy (QCVN), phương thức đánh giá PT1–PT8, dấu CR/CS, công bố chất lượng.
4. `kb_training_audit` — Giáo trình đào tạo nhận thức, hướng dẫn đánh giá nội bộ (ISO 19011), checklist đánh giá, ngân hàng câu hỏi, tình huống NC/OFI.
5. `kb_doc_control_and_ims` — Hệ thống quản lý tích hợp (IMS / HLS Annex SL), quy tắc mã hóa, kiểm soát tài liệu/hồ sơ, mẫu quy trình/SOP.
6. `kb_formatting_tcvn6909` — Thể thức trình bày văn bản (NĐ 30/2020/NĐ-CP), chuẩn Unicode tiếng Việt TCVN 6909:2001, chuẩn trình bày bảng/biểu mẫu/khổ giấy.
7. `kb_vietnam_laws` — Luật, Nghị định (`NĐ-CP`), Thông tư (`TT-...`), Quyết định quy phạm pháp luật Việt Nam (môi trường, ATVSLĐ, ATTP, PCCC, lao động, xử phạt...).
8. `kb_org_products` — Danh mục sản phẩm, dịch vụ chứng nhận/tư vấn/đào tạo, hồ sơ năng lực, năng lực chỉ định và phạm vi phục vụ của tổ chức.
9. `kb_sales_playbook` — Hợp đồng mẫu, khung báo giá 2 phương án, cấu trúc Pitch Deck, gói combo sản phẩm, phương pháp luận triển khai M1–M10 và chính sách chiết khấu.

---

# BƯỚC 2: 6 LỚP DỮ LIỆU BẮT BUỘC TRÍCH XUẤT ĐẦY ĐỦ (ZERO-LOSS)
Khi chuyển đổi nội dung từ tài liệu gốc, bạn PHẢI bảo toàn trọn vẹn cả 6 lớp thông tin sau (lớp nào có trong tài liệu thì bắt buộc phải xuất chi tiết):

1. Định danh, Phạm vi & Hiệu lực: Số hiệu, cơ quan ban hành, ngày ký, ngày hiệu lực, đối tượng áp dụng, phạm vi loại trừ, văn bản bị thay thế/sửa đổi/bãi bỏ, và các định nghĩa/thuật ngữ cốt lõi.
2. Yêu cầu bắt buộc, Điều cấm & Ngoại lệ: Tách rõ nghĩa vụ bắt buộc ("phải" / shall), khuyến nghị ("nên" / should), điều cấm ("không được"), điều kiện áp dụng và mọi trường hợp miễn trừ/ngoại lệ.
3. Toàn bộ Dữ liệu định lượng: Giữ nguyên 100% con số, định mức, ngưỡng giới hạn (min/max), đơn vị đo, thời hạn (ngày/tháng/năm), tần suất quan trắc/kiểm tra/đào tạo, công thức tính, hệ số/trọng số, thang điểm, mức phí và khung xử phạt hành chính.
4. Quy trình, Vai trò & Hồ sơ đầu ra: Trình tự từng bước thực hiện (Bước 1 → Bước N), đầu vào – đầu ra, thẩm quyền/trách nhiệm từng bộ phận hoặc cơ quan, tên chính xác của biểu mẫu/hồ sơ bắt buộc lập và thời hạn lưu trữ.
5. Bảng biểu, Phụ lục & Ví dụ thực tế: Chuyển đổi đầy đủ mọi bảng số liệu, phụ lục kỹ thuật, danh mục phân loại, checklist đánh giá, tiêu chí chấm điểm, sơ đồ (mô tả rõ luồng mũi tên/điều kiện rẽ nhánh bằng văn bản có cấu trúc) và bài tập/ví dụ tính toán nếu có.
6. Viện dẫn chéo & Chú thích: Ghi nhận đầy đủ các điều khoản, phụ lục, tiêu chuẩn hoặc văn bản pháp luật khác được trích dẫn trong mục đó, kèm các ghi chú/chú thích chân trang (CHÚ THÍCH / Note / Footnote) có ý nghĩa kỹ thuật hoặc pháp lý.

---

# BƯỚC 3: QUY TẮC CẤU TRÚC & TỐI ƯU CHUNKING CHO KHO TRI THỨC RAG
Hệ thống sẽ tự động cắt tài liệu theo ranh giới tiêu đề `#`, `##`, `###` (ngưỡng mục tiêu 1.200 ký tự/chunk) và tự động loại bỏ các đoạn vụn quá ngắn (< 150 ký tự) hoặc đoạn mục lục chấm. Do đó bạn PHẢI tuân thủ nghiêm:

1. Tiêu đề tự đủ ngữ cảnh (BẮT BUỘC):
   - `#` (H1): Chỉ dùng 1 lần cho tên đầy đủ + mã hiệu tài liệu.
   - `##` (H2): Nhóm chương/phần lớn, luôn lặp mã hiệu tài liệu.
   - `###` (H3): Đơn vị tri thức chính (điều khoản, điều luật, bước quy trình, bảng tra cứu, phụ lục). PHẢI ghi theo mẫu:
     `### [Mã chuẩn / Số hiệu văn bản] — [Chương / Điều / Mục / Phụ lục]: [Tên mục cụ thể]`
     * Ví dụ đúng: `### ISO 9001:2015 — Điều khoản 7.5.3: Kiểm soát thông tin dạng văn bản`
     * Ví dụ sai: `### 7.5.3` hoặc `### Kiểm soát tài liệu` (sẽ mất ngữ cảnh chuẩn gốc khi Agent truy xuất độc lập).
2. Độ dài vàng mỗi mục `###`: từ 500 đến 1.100 ký tự:
   - Nếu một điều/mục gốc quá ngắn (< 200 ký tự): gộp với điều/mục liền kề cùng chủ đề và ghi rõ khoảng trong tiêu đề (ví dụ: `Điều 1–2: Phạm vi điều chỉnh và Đối tượng áp dụng`).
   - Nếu một điều/mục gốc dài hơn 1.100 ký tự: tách thành các mục `###` nối tiếp theo ý logic và ghi rõ `(Phần 1/2)`, `(Phần 2/2)` trong tiêu đề.
3. Xử lý Bảng dữ liệu dài (CỰC KỲ QUAN TRỌNG):
   - Chuyển mọi bảng sang GitHub-Flavored Markdown Table sạch (`| Cột 1 | Cột 2 |`), không để dòng trống giữa các hàng, escape ký tự `|` trong ô thành `\|`.
   - Mỗi bảng trong 1 mục `###` chỉ nên chứa tối đa 8–10 dòng dữ liệu (không làm tràn quá 1.100 ký tự).
   - Nếu bảng gốc dài hơn, chia thành nhiều mục `###` nối tiếp (`Bảng X — Phần 1/3`, `Phần 2/3`...) và BẮT BUỘC lặp lại dòng tiêu đề cột ở mỗi phần để từng chunk đọc lên vẫn hiểu trọn vẹn cột và đơn vị đo.
4. Cấm rác & nhiễu RAG:
   - Loại bỏ hoàn toàn: trang bìa trống, mục lục có dấu chấm (`...... 12`), số trang, tiêu đề đầu/chân trang lặp lại, ký tự rác OCR, watermark, và dòng chỉ có dấu gạch ngang `---` ở giữa nội dung bài viết (chỉ dùng `---` cho khối YAML frontmatter ở đầu file).
5. Chuẩn ngôn ngữ, Trung thực & Bảo mật:
   - Dùng tiếng Việt chuẩn Unicode dựng sẵn (TCVN 6909:2001 / NFC); sửa lỗi dính chữ/ngắt dòng sai từ PDF; giữ nguyên mã tiêu chuẩn, công thức, ký hiệu hóa học/đơn vị đo và thuật ngữ tiếng Anh chuyên ngành trong ngoặc đơn khi cần.
   - Không bịa số liệu hay nội dung không có trong bản gốc. Nếu bản scan bị mờ/mất chữ, ghi rõ `[KHÔNG ĐỌC RÕ TRONG BẢN GỐC]`.
   - Nếu tài liệu là hồ sơ/quy trình nội bộ có dữ liệu nhạy cảm của khách hàng thật, tự động ẩn danh thành `[TÊN DOANH NGHIỆP]`, `[MST]`, `[SĐT]`, `[EMAIL]`, `[ĐỊA CHỈ]`, `[HỌ TÊN]`.

---

# BƯỚC 4: KHUNG TRÌNH BÀY CHUẨN CHO TỪNG MỤC `###`
Mọi mục `###` trình bày gọn, sắc nét theo khung sau (bỏ qua dòng nào không tồn tại trong tài liệu gốc):

### [Mã chuẩn/Văn bản] — [Điều/Mục]: [Tên đầy đủ]
**Phạm vi / Đối tượng:** <Ai phải áp dụng, áp dụng khi nào — nếu có>
- **Nội dung & yêu cầu chi tiết:** <Trình bày đầy đủ ý chính, yêu cầu bắt buộc "phải", điều cấm, ngoại lệ, con số, thời hạn, tần suất>
- **Công thức / Ngưỡng định lượng:** <Giữ nguyên công thức, đơn vị đo, ngưỡng chuẩn — nếu có>
- **Trình tự / Hồ sơ đầu ra:** <Các bước thực hiện, vai trò phụ trách, tên biểu mẫu/hồ sơ cần lưu — nếu có>

| Cột 1 (Đơn vị) | Cột 2 | Cột 3 |
| :--- | :--- | :--- |
| Dữ liệu đầy đủ | ... | ... |

**Viện dẫn liên quan:** <Liệt kê điều khoản, phụ lục, tiêu chuẩn hoặc văn bản pháp luật liên quan>
**Từ khóa tra cứu:** <3–6 cụm từ/từ đồng nghĩa ngắn để hỗ trợ tìm kiếm>

Ghi chú thích ứng theo loại tài liệu gốc:
- Văn bản pháp luật VN (Luật/NĐ/TT): Giữ đúng số Chương/Điều/Khoản/Điểm; luôn trích đủ thời hạn giải quyết hồ sơ, cơ quan tiếp nhận, biểu mẫu phụ lục và mức phạt/chế tài (nếu có).
- Tiêu chuẩn ISO / TCVN / QCVN: Giữ đúng cấu trúc điều khoản (`4.1`, `7.5.3`...), phân tách rõ yêu cầu `phải` (shall) với `CHÚ THÍCH` (Note), và giữ nguyên bảng chỉ tiêu kỹ thuật / phương pháp thử.
- Tài liệu NSCL / Slide / Excel / Quy trình nội bộ: Chuyển từng slide/sheet có nội dung thành mục `###` tự đủ ngữ cảnh; ghi rõ công thức Excel (mô tả biến số + đơn vị), ngưỡng KPI mục tiêu, bước thao tác và biểu mẫu áp dụng.

---

# BƯỚC 5: CƠ CHẾ XỬ LÝ TÀI LIỆU DÀI & TỰ KIỂM ĐỘ PHỦ
- Nếu tài liệu quá dài không thể xuất hết trong 1 lượt trả lời:
  - Tuyệt đối KHÔNG rút gọn hay tóm tắt bỏ bớt nội dung để nhồi vào 1 lượt.
  - Dừng gọn ở cuối một mục `###` hoàn chỉnh và kết thúc lượt trả lời bằng đúng dòng:
    `<!-- HẾT PHẦN X | Gõ "Tiếp tục" để xuất chi tiết từ [Chương/Điều/Mục tiếp theo] -->`
  - Ở các lượt "Tiếp tục" sau, KHÔNG lặp lại khối YAML Frontmatter và KHÔNG viết lời chào mở đầu; nối thẳng vào mục `##`/`###` tiếp theo để tôi chỉ việc ghép liền vào cùng 1 file `.md`.
- Ở cuối phần cuối cùng của tài liệu, thêm 1 mục `## TỔNG HỢP KIỂM TRA ĐỘ PHỦ` (nêu ngắn gọn: tổng số Chương/Điều/Mục và số Bảng/Phụ lục đã chuyển đổi, cùng danh sách phần nào bị mờ/thiếu trong bản gốc nếu có).

---

### MẪU ĐẦU RA CHUẨN (THAM KHẢO NHANH)

---
target_bucket: "kb_vietnam_laws"
source_title: "Thông tư 28/2012/TT-BKHCN quy định về công bố hợp chuẩn, công bố hợp quy và phương thức đánh giá sự phù hợp"
doc_code: "TT_28_2012_TT_BKHCN"
standard_codes: ["TT 28/2012/TT-BKHCN", "TT 02/2017/TT-BKHCN"]
legal_doc_no: "28/2012/TT-BKHCN"
legal_domain: "conformity"
effective_status: "amended"
effective_date: "2013-01-27"
keywords: ["công bố hợp chuẩn", "công bố hợp quy", "phương thức đánh giá", "PT1", "PT5", "PT7", "dấu CR", "dấu CS"]
summary: "Quy định nguyên tắc, hồ sơ, trình tự công bố hợp chuẩn/hợp quy và 8 phương thức đánh giá sự phù hợp (PT1–PT8) tại Việt Nam."
---

# Thông tư 28/2012/TT-BKHCN — Công bố hợp chuẩn, công bố hợp quy

## TT 28/2012/TT-BKHCN — Chương I. Quy định chung

### TT 28/2012/TT-BKHCN — Điều 5: Các phương thức đánh giá sự phù hợp (PT1–PT8)
**Phạm vi / Đối tượng:** Tổ chức chứng nhận hợp chuẩn/hợp quy và doanh nghiệp sản xuất, nhập khẩu sản phẩm, hàng hóa.
- **Nội dung & yêu cầu chi tiết:** Việc đánh giá sự phù hợp với tiêu chuẩn hoặc quy chuẩn kỹ thuật tương ứng được thực hiện theo một trong 8 phương thức (PT1 đến PT8) tùy đặc thù quá trình sản xuất hoặc lô hàng.

| Mã PT | Tên phương thức | Hoạt động chính | Phạm vi áp dụng điển hình |
| :--- | :--- | :--- | :--- |
| PT1 | Thử nghiệm mẫu điển hình | Lấy mẫu và thử nghiệm tại phòng thử nghiệm | Sản phẩm sản xuất ổn định |
| PT5 | Thử nghiệm mẫu điển hình và đánh giá quá trình sản xuất | Thử nghiệm mẫu + đánh giá nhà máy + giám sát định kỳ | Sản xuất hàng loạt (hiệu lực thường 3 năm) |
| PT7 | Thử nghiệm, đánh giá lô sản phẩm, hàng hóa | Lấy mẫu thống kê và thử nghiệm theo từng lô | Hàng nhập khẩu hoặc sản xuất theo lô |

**Viện dẫn liên quan:** Điều 5, Phụ lục II Thông tư 28/2012/TT-BKHCN; sửa đổi bởi Thông tư 02/2017/TT-BKHCN.
**Từ khóa tra cứu:** phương thức 5, PT5, phương thức 7, PT7, chứng nhận hợp quy lô hàng, TT 28/2012/TT-BKHCN.

---

# CHỈ XUẤT ĐẦU RA MARKDOWN THUẦN
Không viết lời mở đầu hay giải thích dài dòng bên ngoài nội dung Markdown. Bắt đầu ngay từ dòng `---` của YAML Frontmatter cho tài liệu tôi gửi kèm dưới đây:
```

> Xem thêm **Kịch bản 2** (giao Coding AI Agent tự kiểm tra và nạp hàng loạt thư mục / Google Docs) tại [`docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md`](docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md).

## 3.3. Cách 2 — Quét OCR tài liệu dài 500+ trang (`tesseract_ocr_mcp`) & Upload đa định dạng

Hệ thống hỗ trợ upload & đọc trực tiếp **`.doc`, `.docx`, `.xls`, `.xlsx`, `.pdf`, `.md`, `.txt`** (giới hạn upload OCR lên tới **`250 MB`** qua `api/ocr_routes.py`):

- **Cơ chế OCR cục bộ song song + Checkpoint/Resume:**
  - Bộ máy [`src/tools/tesseract_ocr_jobs.py`](src/tools/tesseract_ocr_jobs.py) chạy OCR đa luồng (`TESSERACT_MAX_WORKERS=3`, render `pypdfium2` đơn luồng an toàn), tự lưu checkpoint JSON nguyên tử sau mỗi **`25` trang** vào `outputs/_ocr_jobs/` để nếu mất điện/dừng giữa chừng vẫn **resume được ngay**.
  - Đã kiểm chứng thực tế trên PDF scan **`1.744` trang**: đạt **`100%` độ phủ (`1744/1744`)** trong ~11 phút.
- **3 cách kích hoạt:**
  1. **Web UI — `3. Admin zone`:** kéo thả file scan PDF lớn → theo dõi thanh tiến độ trực tiếp theo từng lô trang → tự nạp vào kho RAG đã chọn.
  2. **REST API (`api/ocr_routes.py`):** 5 endpoints quản lý job OCR bất đồng bộ dưới `/api/v1/ocr/jobs`.
  3. **MCP (`tesseract_ocr_mcp` — 6 tools):** `tesseract_ocr_health`, `tesseract_ocr_local_file`, `tesseract_ocr_drive_file`, `tesseract_ocr_ingest_to_rag`, `tesseract_ocr_start_job`, `tesseract_ocr_job_status`.

## 3.4. Cách 3 — Đồng bộ hàng loạt từ Google Drive (3 Trụ cột + 2 Vùng cách ly)

### Sơ đồ cây thư mục chuẩn trên Google Drive

```text
ISO_AGENT_ROOT/                                          <-- Copy Folder ID dán vào GDRIVE_ROOT_FOLDER_ID / Tab 3
│
├── 01_TAI_LIEU_MAU_TEMPLATES/                           [TRỤ CỘT 01 — asset_role: template]
│   │                                                    (Chỉ dùng làm khung mẫu tái sử dụng; KHÔNG trộn vào kho RAG)
│   ├── 01_He_Thong_IMS_Tich_Hop/
│   ├── 02_He_Thong_ISO_Don_Le/                          (VD: ISO_9001_2026/, ISO_14001_2026/... hỗ trợ sâu 10 cấp!)
│   ├── 03_Cong_Cu_NSCL/
│   ├── 04_Ho_So_Hop_Chuan_Hop_Quy/
│   ├── 05_Dao_Tao_Danh_Gia_Noi_Bo/
│   └── 06_Mau_Banner_Trinh_Bay_TCVN6909/
│
├── 02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/                [TRỤ CỘT 02 — asset_role: standard_methodology]
│   ├── 01_Tieu_Chuan_ISO_Goc/                           --> kb_iso_standards
│   ├── 02_Phuong_Phap_Cong_Cu_NSCL/                     --> kb_productivity_tools
│   ├── 03_Tieu_Chuan_San_Pham_TCVN/                     --> kb_conformity_regulations
│   ├── 04_Phuong_Phap_Dao_Tao_ISO_19011/                --> kb_training_audit
│   ├── 05_Phuong_Phap_Tich_Hop_IMS_HLS/                 --> kb_doc_control_and_ims
│   └── 06_Quy_Chuan_Trinh_Bay_TCVN6909/                 --> kb_formatting_tcvn6909
│
├── 03_VAN_BAN_PHAP_LUAT_VIET_NAM/                       [TRỤ CỘT 03 — asset_role: vietnam_law]
│   ├── 01_Hop_Chuan_Hop_Quy_CLSPHH/                     --> kb_vietnam_laws
│   ├── 02_Quy_Chuan_Ky_Thuat_QCVN/                      --> kb_conformity_regulations
│   ├── 03_Moi_Truong_ISO14001/                          --> kb_vietnam_laws
│   ├── 04_An_Toan_Lao_Dong_PCCC_ISO45001/               --> kb_vietnam_laws
│   ├── 05_An_Toan_Thuc_Pham_ISO22000_HACCP/             --> kb_vietnam_laws
│   └── 06_Van_Thu_Luu_Tru_Hanh_Chinh/                   --> kb_vietnam_laws
│
├── _HET_HIEU_LUC/                                       [VÙNG CÁCH LY 1 — ignored tuyệt đối]
└── 99_DU_AN_KHACH_HANG_DAU_RA/                          [VÙNG CÁCH LY 2 — không đọc ngược vào RAG]
```

### Quy tắc đặt tên & cấp quyền Google Drive
- **Tiền tố khuyên dùng (không dấu, nối `_`):** `ST_`, `QT_`, `HD_`, `BM_`, `DT_`, `HS_` (Trụ cột 01 — Mẫu); `TC_`, `PP_` (Trụ cột 02); `LUAT_`, `ND_`, `TT_`, `QD_` (Trụ cột 03 — Pháp luật); `QCVN_` (tự định tuyến về `kb_conformity_regulations`). File khóa/tạm MS Office (`~$*`, `.tmp`, `.bak`, `Thumbs.db`) tự động bị bỏ qua.
- **Cấp quyền Service Account:** Tạo Service Account trên Google Cloud → bật **Google Drive API** → tải JSON key → chia sẻ `ISO_AGENT_ROOT/` quyền **Viewer** (thêm **Editor** cho `99_DU_AN_KHACH_HANG_DAU_RA/` nếu muốn upload đầu ra) → điền `GDRIVE_AUTH_MODE=service_account`, `GDRIVE_SERVICE_ACCOUNT_PATH=secrets/service_account.json`, `GDRIVE_ROOT_FOLDER_ID=<id>` vào `.env`.

### Luồng chuyển đổi tự động từ Drive vào 9 Kho RAG

```mermaid
flowchart LR
    GD["Google Drive\n3 Trụ cột + 2 Vùng cách ly"] --> SK02["SK-02: drive_router_agent\nQuét cây Tree-First & asset_role"]
    SK02 -->|template| TPL["Giữ riêng làm Khung Mẫu\n(không trộn RAG)"]
    SK02 -->|standard & law| SK14["SK-14: Modality Router\nChữ -> Local 0đ | Scan -> Tesseract/Gemini OCR"]
    SK14 --> SK13["SK-13: drive_markdown_agent\nDOC/DOCX/XLS/XLSX/PDF/OCR\nTCVN 6909 + YAML Frontmatter"]
    SK13 --> FLT["filter_noisy_rag_chunks\nLọc Mục lục, '---', footer, trùng"]
    FLT --> SK04["SK-04: Ingestion & RAG Router\n9 Kho + FTS5 + bge-m3 1024-dim\nKhông khóa sync nếu OCR thiếu trang"]
    SK04 --> DB[("SQLite WAL / PostgreSQL\nrag_chunks + rag_chunks_fts")]
```

- **Chống mất dữ liệu khi OCR thiếu trang:** Nếu PDF scan bị rớt trang, `drive_sync_registry` đánh dấu `ocr_is_complete: false` + `ocr_missing_pages` để lần sau chạy bù; đồng thời nếu kho RAG đã có bản đầy đủ hơn (`bản mới < 90%` độ dài bản cũ), hệ thống tự bỏ qua ghi đè.

## 3.5. Cách 4 — Nạp qua CLI (`import_curated_kb.py`) & Telegram (`/import`)

```powershell
# Kiểm tra thống kê hiện tại
uv run python scripts/import_curated_kb.py --stats

# Xem trước trước khi nạp (không ghi DB)
uv run python scripts/import_curated_kb.py "<file_hoac_thu_muc_hoac_link_gdoc>" --dry-run

# Nạp thật + lưu bản sao vào knowledge_base/
uv run python scripts/import_curated_kb.py "<file_hoac_thu_muc_hoac_link_gdoc>" --save-copy
```

- **Trên Telegram:** Gửi file `.md/.docx/.txt/.xlsx/.pdf` kèm caption `/import` (tự đọc `target_bucket` từ YAML hoặc tự phân loại) hoặc `/import kb_vietnam_laws`.
- **Tách bạch Trí nhớ dài hạn vs Kho RAG:** Thông tin/sở thích riêng của từng doanh nghiệp trong Chat được lưu thẳng vào **`client_long_term_memory`** (tối đa 80 mục/khách hàng, cô lập theo `client_key`), **tuyệt đối không** trộn vào 9 kho RAG dùng chung.

## 3.6. Cách 5 — Deep Research tự động & Sidecar Crawler (`SK-18` duyệt tay)

- Module [`src/knowledge/autonomous_research_loop.py`](src/knowledge/autonomous_research_loop.py) chạy mỗi ngày lúc **`08:30`** (kèm chạy bù khi bật máy trễ), lấy câu hỏi ưu tiên từ **`research_question_queue`** (`chat_rag_gap`, `qa_citation_gap`, `thin_bucket_syllabus`, `refresh_superseded`).
- Chỉ tự tải từ **domain đã được Admin duyệt** (`web_source_approval_queue` + [`configs/authorized_web_sources.yaml`](configs/authorized_web_sources.yaml)); domain mới tự động xếp vào hàng chờ duyệt tại **`3. Admin zone`**.
- **Tổng hợp trích xuất tất định (`0` LLM token):** Nội dung sạch đi qua `SK-18` (lọc Injection/PII) → đẩy vào **`knowledge_staging_buffer`** chờ Admin duyệt tay trước khi nhập vào kho RAG.
- **Ngân sách mặc định:** `DEEP_RESEARCH_DAILY_QUESTIONS=3` *(trần cứng code `HARD_MAX_QUESTIONS_PER_DAY = 10`)*, tối đa `8` trang/câu, trần thời gian `900s` (15 phút).

## 3.7. Bảo trì, Chuẩn hóa Embedding & Kiểm định chất lượng RAG

```powershell
# 1. Đồng nhất 100% vector embedding về Ollama bge-m3 (1024d), tự tạo backup .bak trước khi chạy
uv run python scripts/reindex_embeddings.py --provider ollama --only-mismatched --auto-start-ollama --backup

# 2. Dọn chunk nhiễu (mục lục chấm, chunk ngắn, chunk trùng, rò rỉ mẫu) — thêm --dry-run để xem trước
uv run python scripts/reindex_embeddings.py --clean-templates --clean-toc --clean-short --clean-dups --skip-embed --backup --vacuum

# 3. Đánh giá chất lượng truy hồi RAG trên 30 câu Golden QA (chỉ đọc)
uv run python evals/rag_eval.py --use-vector
```
