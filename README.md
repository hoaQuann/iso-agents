# ISO Agent Platform — Hệ Thống Multi-Agent AI Soạn Thảo Hồ Sơ ISO & Kho Tri Thức RAG (Chuẩn TCVN 6909:2001)

Hệ thống Multi-Agent AI xây dựng theo **Kiến trúc 6 Lớp (Code-Based Blueprint)**, chuyên trách tư vấn, soạn thảo bộ hồ sơ Hệ thống Quản lý Tiên tiến (**ISO 9001, 14001, 45001, 22000, HACCP, 17025, 27001... tích hợp IMS**), Công cụ cải tiến năng suất chất lượng (**5S, Kaizen, Lean, KPI, MFCA, TPM**), **Đa Hợp chuẩn / Hợp quy (TCVN/QCVN)** và **Đào tạo – Đánh giá nội bộ (ISO 19011)** — tuân thủ nghiêm ngặt bộ mã tiếng Việt 16-bit **TCVN 6909:2001** và định dạng Word `.docx` chuẩn.

Kiến trúc triển khai tách đôi gọn nhẹ (chạy miễn phí trên Cloud):
- **Frontend tĩnh (Vercel CDN):** `public/` (`https://iso-agents.vercel.app`) — không tốn Lambda Python.
- **Backend AI Docker (Render Free 512 MB RAM):** `api/main.py` + `Dockerfile` (`https://iso-agent-backend.onrender.com`) — FastAPI, LangGraph, Gemini API / Vertex AI Express, Google Drive API v3 & Engine xuất `.docx`.
- **Cơ sở dữ liệu bền vững (Supabase PostgreSQL):** Lưu 7 bảng (`conversations`, `conversation_messages`, `client_long_term_memory`, `generated_documents`, `rag_chunks`, `drive_sync_registry`, `knowledge_staging_buffer`).

---

## Mục Lục

1. [Hướng Dẫn Cấu Trúc Google Drive (3 Trụ Cột Chuẩn)](#1-hướng-dẫn-cấu-trúc-google-drive-3-trụ-cột-chuẩn)
2. [Hướng Dẫn Thiết Kế File Để AI Quét & Chuyển Sang Markdown Chính Xác](#2-hướng-dẫn-thiết-kế-file-để-ai-quét--chuyển-sang-markdown-chính-xác)
3. [Cấp Quyền Google Drive & Lấy Folder ID Cho Hệ Thống](#3-cấp-quyền-google-drive--lấy-folder-id-cho-hệ-thống)
4. [Thiết Kế Pipeline Agents & Tổ Hợp Skills: Drive → Markdown → 7 Kho RAG](#4-thiết-kế-pipeline-agents--tổ-hợp-skills-drive--markdown--7-kho-rag)
5. [Cách Chạy Đồng Bộ Google Drive & Bộ Nhớ Tạm 7 Ngày](#5-cách-chạy-đồng-bộ-google-drive--bộ-nhớ-tạm-7-ngày)
6. [Bản Đồ 7 Kho Tri Thức RAG & 13 Skills Markdown](#6-bản-đồ-7-kho-tri-thức-rag--13-skills-markdown)
7. [Cấu Trúc Dự Án, Cài Đặt Cục Bộ & Triển Khai Web](#7-cấu-trúc-dự-án-cài-đặt-cục-bộ--triển-khai-web)

---

## 1. Hướng Dẫn Cấu Trúc Google Drive (3 Trụ Cột Chuẩn)

Để các AI Agents phân biệt chính xác **đâu là tài liệu mẫu để tái sử dụng khung trình bày**, **đâu là tiêu chuẩn/phương pháp áp dụng ISO**, và **đâu là văn bản pháp luật Việt Nam đang có hiệu lực** — đồng thời ngăn chặn tuyệt đối việc trộn tên công ty mẫu cũ hoặc luật hết hiệu lực vào kho tri thức — hãy tổ chức thư mục gốc trên Google Drive theo đúng **3 Trụ cột + 2 Vùng cách ly** dưới đây.

### 1.1. Sơ đồ cây thư mục chuẩn (Copy-paste tạo trực tiếp trên Google Drive)

```text
ISO_AGENT_ROOT/                                          <-- Copy Folder ID của thư mục này dán vào Web UI / .env
│
├── 01_TAI_LIEU_MAU_TEMPLATES/                           [TRỤ CỘT 01 — asset_role: template]
│   │                                                    (Chỉ dùng cho Drive Navigator tái sử dụng khung biểu mẫu;
│   │                                                     mặc định KHÔNG trộn vào kho RAG để chống rò rỉ tên DN mẫu cũ)
│   ├── 01_He_Thong_IMS_Tich_Hop/                        (Sổ tay IMS, QT Kiểm soát TL/HS, QT Đánh giá NB, KPH-HĐKP...)
│   │   ├── ST_IMS_01_So_Tay_He_Thong_Tich_Hop_9001_14001_45001.docx
│   │   └── QT_IMS_01_Kiem_Soat_Tai_Lieu_Ho_So.docx
│   ├── 02_He_Thong_ISO_Don_Le/
│   │   ├── ISO_9001_2015/
│   │   ├── ISO_14001_2015/
│   │   ├── ISO_45001_2018/
│   │   ├── ISO_22000_2018_HACCP/
│   │   └── ISO_17025_27001_Khac/
│   ├── 03_Cong_Cu_NSCL/                                 (Mẫu 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma)
│   │   ├── QT_NSCL_5S_Trien_Khai_Cham_Diem_5S.docx
│   │   └── BM_NSCL_KPI_Bo_Chi_So_Phong_Ban.xlsx
│   ├── 04_Ho_So_Hop_Chuan_Hop_Quy/                      (Mẫu bản công bố HQ/HC, hồ sơ PT5/PT7, phiếu lấy mẫu)
│   │   └── HS_HCHQ_01_Ho_So_Cong_Bo_Hop_Quy_PT5.docx
│   ├── 05_Dao_Tao_Danh_Gia_Noi_Bo/                      (Chương trình đào tạo, đề thi, danh sách điểm danh, báo cáo ĐGNB)
│   │   └── DT_ISO_01_Chuong_Trinh_Dao_Tao_Nhan_Thuc_DGNB.docx
│   └── 06_Mau_Banner_Trinh_Bay_TCVN6909/                (Mẫu Header/Footer Banner, bảng phê duyệt chuẩn A4)
│
├── 02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/                [TRỤ CỘT 02 — asset_role: standard_methodology]
│   │                                                    (Tự động chuyển sang Markdown -> Nạp vào Kho RAG 1 → 6)
│   ├── 01_Tieu_Chuan_ISO_Goc/                           --> Kho 1: kb_iso_standards
│   │   ├── TC_ISO_9001_2015_He_Thong_QLCL.pdf
│   │   ├── TC_ISO_14001_2015_He_Thong_QLMT.pdf
│   │   ├── TC_ISO_45001_2018_He_Thong_ATVSLD.pdf
│   │   └── TC_ISO_22000_2018_HACCP_TCVN_5603_2023.pdf
│   ├── 02_Phuong_Phap_Cong_Cu_NSCL/                     --> Kho 2: kb_productivity_tools
│   │   ├── PP_5S_Kaizen_Lean_Huong_Dan_Ap_Dung.pdf
│   │   └── PP_KPI_MFCA_TPM_Huong_Dan_Tinh_Toan.docx
│   ├── 03_Tieu_Chuan_San_Pham_TCVN/                     --> Kho 3: kb_conformity_regulations
│   │   └── TC_TCVN_7570_2006_Cot_Lieu_Cho_Be_Tong.pdf
│   ├── 04_Phuong_Phap_Dao_Tao_ISO_19011/                --> Kho 4: kb_training_audit
│   │   └── TC_ISO_19011_2018_Huong_Dan_Danh_Gia_HTQL.pdf
│   ├── 05_Phuong_Phap_Tich_Hop_IMS_HLS/                 --> Kho 5: kb_doc_control_and_ims
│   │   └── PP_HLS_Annex_SL_Ma_Tran_Tich_Hop_IMS.md
│   └── 06_Quy_Chuan_Trinh_Bay_TCVN6909/                 --> Kho 6: kb_formatting_tcvn6909
│       └── TC_TCVN_6909_2001_Bo_Ma_Ky_Tu_16bit.pdf
│
├── 03_VAN_BAN_PHAP_LUAT_VIET_NAM/                       [TRỤ CỘT 03 — asset_role: vietnam_law]
│   │                                                    (Tự động chuyển sang Markdown + gắn legal_domain
│   │                                                     -> Nạp vào Kho 7: kb_vietnam_laws, riêng QCVN -> Kho 3)
│   ├── 01_Hop_Chuan_Hop_Quy_CLSPHH/                     (Luật Tiêu chuẩn & QCKT, Luật CLSPHH, TT 28/2012, TT 02/2017)
│   │   ├── LUAT_68_2006_QH11_Tieu_Chuan_Quy_Chuan_Ky_Thuat.pdf
│   │   ├── TT_28_2012_TT-BKHCN_Cong_Bo_Hop_Chuan_Hop_Quy.docx
│   │   └── TT_02_2017_TT-BKHCN_Sua_Doi_TT28.docx
│   ├── 02_Quy_Chuan_Ky_Thuat_QCVN/                      --> Tự định tuyến vào Kho 3: kb_conformity_regulations
│   │   └── QCVN_16_2023_BXD_San_Pham_Vat_Lieu_Xay_Dung.pdf
│   ├── 03_Moi_Truong_ISO14001/                          (Luật BVMT 72/2020/QH14, NĐ 08/2022, TT 02/2022/TT-BTNMT)
│   ├── 04_An_Toan_Lao_Dong_PCCC_ISO45001/               (Luật ATVSLĐ 84/2015/QH13, NĐ 44/2016, NĐ 39/2016, Luật PCCC)
│   ├── 05_An_Toan_Thuc_Pham_ISO22000_HACCP/             (Luật ATTP 55/2010/QH12, NĐ 15/2018/NĐ-CP)
│   └── 06_Van_Thu_Luu_Tru_Hanh_Chinh/                   (NĐ 30/2020/NĐ-CP về công tác văn thư)
│
├── _HET_HIEU_LUC/                                       [VÙNG CÁCH LY 1 — asset_role: ignored]
│   └── (Mọi thư mục bắt đầu bằng dấu `_` như `_HET_HIEU_LUC/`, `_NHAP/` đều bị AI BỎ QUA TUYỆT ĐỐI)
│
└── 99_DU_AN_KHACH_HANG_DAU_RA/                          [VÙNG CÁCH LY 2 — asset_role: ignored]
    └── (Nơi lưu bộ hồ sơ `.docx` đầu ra theo từng dự án khách hàng — TUYỆT ĐỐI KHÔNG đọc ngược vào RAG)
```

### 1.2. Quy tắc đặt tiền tố tên tệp (Naming Convention)

Đặt tên **không dấu, nối bằng dấu gạch dưới `_`** theo bảng sau để tầng phân loại tự động (`src/tools/drive_tree_tools.py` + `src/knowledge/ingestion.py`) nhận diện chính xác 100% ngay cả khi tệp nằm sâu trong nhiều thư mục con:

| Trụ cột | Tiền tố file khuyên dùng | Ví dụ chuẩn | Vai trò & Kho RAG đích |
| :--- | :--- | :--- | :--- |
| **Trụ cột 01 — Tài liệu Mẫu** | `ST_`, `QT_`, `HD_`, `BM_`, `DT_`, `HS_` | `QT_IMS_01_Kiem_Soat_Tai_Lieu.docx`<br>`BM_NSCL_5S_Phieu_Cham_Diem.xlsx` | `template` — Drive Navigator chọn làm khung mẫu (`role_filter="template"`), **không** trộn vào RAG chuẩn |
| **Trụ cột 02 — Tiêu chuẩn & Phương pháp** | `TC_` (Tiêu chuẩn), `PP_` (Phương pháp / Hướng dẫn) | `TC_ISO_9001_2015_He_Thong_QLCL.pdf`<br>`PP_HLS_Annex_SL_Tich_Hop_IMS.md` | `standard_methodology` → Tự phân luồng vào **Kho 1 → Kho 6** |
| **Trụ cột 03 — Pháp luật Việt Nam** | `LUAT_`, `ND_`, `TT_`, `QD_` | `LUAT_72_2020_QH14_Bao_Ve_Moi_Truong.docx`<br>`ND_30_2020_ND-CP_Cong_Tac_Van_Thu.pdf` | `vietnam_law` → Tự gắn `legal_domain` & nạp vào **Kho 7 (`kb_vietnam_laws`)** |
| **Trụ cột 03 — Quy chuẩn QCVN** | `QCVN_` | `QCVN_16_2023_BXD_Vat_Lieu_Xay_Dung.pdf` | `vietnam_law` → Định tuyến thẳng vào **Kho 3 (`kb_conformity_regulations`)** |
| **Tài liệu cũ / hết hiệu lực** | Chuyển vào thư mục `_HET_HIEU_LUC/` | `_HET_HIEU_LUC/TCVN_5603_2008_Cu.pdf` | `ignored` — Bị loại trừ tuyệt đối khỏi mọi Agent & RAG |

---

## 2. Hướng Dẫn Thiết Kế File Để AI Quét & Chuyển Sang Markdown Chính Xác

Để **Agent 8 (`drive_markdown_agent`, Skill `SK-13`)** chuyển đổi tài liệu từ Google Drive sang **Markdown sạch (`.md`)** mà không vỡ bảng, không mất dấu tiếng Việt và không cắt đứt giữa các Điều khoản khi nạp RAG, hãy chuẩn bị tệp nguồn theo hướng dẫn sau:

### 2.1. Quy tắc thiết kế theo từng định dạng tệp

| Định dạng gốc | Nên làm (Best Practices) | Bộ chuyển đổi AI áp dụng (`markdown_converter.py`) |
| :--- | :--- | :--- |
| **Word `.docx` & Google Docs** *(Khuyên dùng nhất)* | - Sử dụng đúng Style **`Heading 1` → `Heading 4`** cho tên Chương, Mục, Điều khoản (`4.1`, `A.`, `I.`, `Điều 1.`).<br>- Dùng **bảng Word tiêu chuẩn** (dòng đầu là tiêu đề cột; hạn chế gộp ô dọc/chéo phức tạp).<br>- Dùng bảng mã **Unicode dựng sẵn (TCVN 6909:2001)**, tránh font cũ VNI-Times / `.VnTime` (TCVN3).<br>- Google Docs trên Drive sẽ tự được export sang `.docx` qua Drive API v3 trước khi chuyển sang Markdown. | `python_docx_structured_md`<br>Giữ đúng thứ tự xen kẽ giữa đoạn văn, tiêu đề `#/##/###/####`, bullet `-` và chuyển toàn bộ bảng thành **GitHub-Flavored Markdown Table (`\| ... \|`)**. |
| **Excel `.xlsx` & Google Sheets** | - Đặt tên **Sheet rõ nghĩa** (VD: `Danh_Muc_QCVN`, `Tieu_Chi_Cham_5S`, không để `Sheet1`).<br>- **Dòng 1 của mỗi Sheet phải là hàng tiêu đề cột duy nhất**, không đặt 3–4 dòng tiêu đề lồng ghép hoặc ô trống rải rác phía trên.<br>- Google Sheets trên Drive sẽ tự export sang `.xlsx`. | `openpyxl_structured_md`<br>Mỗi Sheet thành một mục `## Sheet: <Tên>` kèm **Markdown Table** sạch từng cột. |
| **PDF có lớp chữ (Text PDF)** | - Ưu tiên bản PDF xuất trực tiếp từ Word hoặc từ Cổng Pháp luật Quốc gia (có thể bôi đen copy chữ được).<br>- Trình bày rõ các dòng `CHƯƠNG I`, `Điều 1.`, `4.1 Bối cảnh tổ chức` trên dòng riêng. | `docling_markdown` *(nếu bật Docker nặng)* → `pymupdf_structured_md` → `pypdf_structured_md`<br>Tự nhận diện Chương/Điều/Khoản/Mục ISO và nâng cấp thành tiêu đề `##` / `###`. |
| **PDF scan ảnh (văn bản đóng dấu đỏ)** | - Scan độ phân giải ≥ 200 DPI, trang thẳng không nghiêng/lộn ngược.<br>- Giữ dung lượng **≤ 15 MB/file** (nếu văn bản dài > 150 trang nên tách thành các phần theo Chương). | `gemini_native_pdf_ocr_md`<br>Khi mật độ chữ trích xuất `< 120 ký tự/trang`, Agent `SK-13` tự động gửi nguyên byte PDF lên **Gemini Native PDF Vision** để OCR tiếng Việt chuẩn TCVN 6909:2001 và tái lập bảng biểu sang Markdown. Đoạn mờ sẽ gắn `[KHÔNG ĐỌC RÕ TRÊN BẢN SCAN]`. |
| **Markdown `.md` / Text `.txt`** | - Nếu bạn đã biên soạn sẵn tài liệu hướng dẫn nội bộ, quy tắc tích hợp HLS/IMS hoặc ghi chú pháp lý dưới dạng `.md` → nạp thẳng với độ chính xác 100%, không cần OCR. | `native_markdown` / `text_to_structured_md`<br>Chuẩn hóa Unicode NFC và giữ nguyên cấu trúc đề mục + bảng. |

### 2.2. Những lỗi định dạng CẦN TRÁNH khi đưa file lên Google Drive

- ❌ **File đặt mật khẩu bảo vệ (Password-protected PDF/DOCX/XLSX):** AI không thể mở để chuyển đổi.
- ❌ **Định dạng Office 97–2003 (`.doc`, `.xls`):** Hãy dùng Google Docs/Word lưu lại thành **`.docx` / `.xlsx`** trước khi đồng bộ.
- ❌ **Chèn ảnh chụp màn hình bảng chỉ tiêu thay cho bảng chữ trong file Word:** Trình đọc `.docx` chỉ đọc văn bản & bảng XML; nếu muốn AI đọc bảng trong ảnh, hãy xuất thành PDF scan để kích hoạt nhánh Gemini Native PDF OCR hoặc gõ lại thành bảng Word chuẩn.
- ❌ **Để lẫn văn bản cũ đã bị thay thế cùng thư mục hiệu lực:** Khi có Nghị định/Thông tư mới thay thế, hãy kéo tệp cũ vào `_HET_HIEU_LUC/` rồi bấm đồng bộ lại (bật *Force re-sync* hoặc xóa bản cũ) để AI không trích dẫn luật hết hiệu lực.
- ❌ **Trộn hồ sơ đã xuất cho khách hàng A vào Trụ cột 02 hoặc 03:** Luôn để hồ sơ khách hàng tại `99_DU_AN_KHACH_HANG_DAU_RA/` (vùng tự động cách ly).

### 2.3. Thiết kế file Mẫu ở Trụ cột 01 (`01_TAI_LIEU_MAU_TEMPLATES/`)

Khi AI dùng file Mẫu trong Trụ cột 01 để soạn hồ sơ cho khách hàng mới, Guardrails chống rò rỉ dữ liệu mẫu (`src/core/guardrails.py`) sẽ kiểm tra cực kỳ gắt. Để AI may đo sạch 100%, trong các file mẫu Word ở Trụ cột 01 nên:
- Dùng biến giữ chỗ rõ ràng như `[TÊN CÔNG TY]`, `[ĐỊA CHỈ NHÀ XƯỞNG]`, `[PHẠM VI ÁP DỤNG]`, `[PHÒNG BAN PHỤ TRÁCH]` thay vì giữ tên công ty khách hàng cũ.
- Trình bày mục lục phân cấp 4 tầng đúng chuẩn (`A.` → `I.` → `1.` → `a.`) để đồng bộ hoàn hảo với Formatter Engine TCVN 6909:2001.

---

## 3. Cấp Quyền Google Drive & Lấy Folder ID Cho Hệ Thống

Hệ thống đọc Google Drive thật thông qua **Google Drive API v3** (`src/tools/drive_tree_tools.py`, dùng `httpx` + `google-auth`, không cần cài thư viện nặng) theo 3 bước:

1. **Tạo Service Account trên Google Cloud Console:**
   - Bật **Google Drive API** → tạo Service Account → tải tệp khóa JSON (`client_email`, `private_key`).
2. **Chia sẻ thư mục gốc `ISO_AGENT_ROOT/` cho Service Account:**
   - Chuột phải vào `ISO_AGENT_ROOT/` trên Google Drive → **Share (Chia sẻ)** → dán `client_email` của Service Account với quyền **Viewer (Người xem)**.
   - *(Tùy chọn nếu muốn AI upload ngược bộ hồ sơ đầu ra)*: Chia sẻ riêng thư mục con `99_DU_AN_KHACH_HANG_DAU_RA/` với quyền **Editor (Người chỉnh sửa)**.
3. **Cấu hình biến môi trường (trên Render Dashboard hoặc file `.env` cục bộ):**
   - `GOOGLE_SERVICE_ACCOUNT_JSON`: Toàn bộ nội dung JSON của Service Account (hoặc `GOOGLE_APPLICATION_CREDENTIALS` trỏ tới đường dẫn file JSON khi chạy cục bộ).
   - `GOOGLE_DRIVE_ROOT_FOLDER_ID`: Mã Folder ID nằm ở cuối link Google Drive:
     ```text
     https://drive.google.com/drive/folders/1AbCdEfGhIjKlMnOpQrStUvWxYz
                                            └───────── Folder ID ─────────┘
     ```
   - Bạn cũng có thể **dán trực tiếp nguyên link URL** của bất kỳ thư mục Google Drive nào vào ô nhập trên **Tab 3 của Web UI** mà không cần sửa lại biến môi trường!

---

## 4. Thiết Kế Pipeline Agents & Tổ Hợp Skills: Drive → Markdown → 7 Kho RAG

Khi người dùng bấm đồng bộ thư mục Google Drive (trên Web UI hoặc API), hệ thống kích hoạt **dây chuyền phối hợp 3 Skills (`SK-02` → `SK-13` → `SK-04`)** và **3 tác nhân chuyên trách**:

```mermaid
flowchart LR
    GD["Google Drive\n3 Trụ cột + 2 Vùng cách ly"] --> SK02["SK-02: drive_router_agent\nQuét sơ đồ cây & gắn asset_role\nChặn _HET_HIEU_LUC & 99_DAU_RA"]
    SK02 -->|template| TPL["Giữ riêng làm Khung Mẫu\ncho Specialist Agents"]
    SK02 -->|standard_methodology & vietnam_law| SK13["SK-13: Agent 8 (drive_markdown_agent)\nChuyển DOCX/XLSX/PDF/OCR -> Markdown\nChuẩn hóa TCVN 6909 + YAML Frontmatter"]
    SK13 --> MD["Bản sao .md sạch\nknowledge_base/_converted_markdown/"]
    SK13 --> SK04["SK-04: Ingestion & RAG Router\nPhân loại 7 Kho + Chống trùng SHA-256\nCắt Chunk theo Heading # / ## / ###"]
    SK04 --> DB[("Supabase PostgreSQL\nrag_chunks + drive_sync_registry")]
    CHAT["Hội thoại Web (Tab 1)\nSK-11 + SK-12"] --> STG["Bộ nhớ tạm 7 ngày\nknowledge_staging_buffer"]
    STG -->|Người dùng duyệt Lưu| DB
```

### 4.1. Chi tiết từng mắt xích trong tổ hợp Agents & Skills

1. **Tầng 1 — Quét cây & Phân định vai trò tài sản (`SK-02` — `skills/02-drive-tree-navigation.md`):**
   - Mã nguồn: [`src/tools/drive_tree_tools.py`](src/tools/drive_tree_tools.py) & [`src/agents/drive_router_agent.py`](src/agents/drive_router_agent.py).
   - Quét toàn bộ cấu trúc cây thư mục trước (**Tree-First**) và gán nhãn `asset_role`:
     - `template` (`01_TAI_LIEU_MAU_TEMPLATES/`) → Mặc định **không** trộn vào RAG (`sync_scope="auto"` / `"standards_and_laws"`), giữ riêng để Specialist Agents chọn khung trình bày khi soạn hồ sơ.
     - `standard_methodology` (`02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/`) → Chuyển sang Tầng 2.
     - `vietnam_law` (`03_VAN_BAN_PHAP_LUAT_VIET_NAM/`) → Chuyển sang Tầng 2.
     - `ignored` (`_HET_HIEU_LUC/`, mọi thư mục bắt đầu bằng `_`, và `99_DU_AN_KHACH_HANG_DAU_RA/`) → **Chặn ngay từ vòng quét cây**.
2. **Tầng 2 — Chuyển đổi đa định dạng sang Markdown có cấu trúc (`SK-13` — `skills/13-drive-to-markdown-knowledge-pipeline.md`):**
   - Mã nguồn: [`src/agents/drive_markdown_agent.py`](src/agents/drive_markdown_agent.py) (**Agent 8**) & [`src/tools/markdown_converter.py`](src/tools/markdown_converter.py).
   - Thực hiện 5 tác vụ chuẩn hóa:
     1. Chuyển `.docx` / `.xlsx` / `.pdf` (chữ hoặc scan ảnh dấu đỏ qua **Gemini Native PDF OCR**) / `.md` / `.txt` sang **GitHub-Flavored Markdown** giữ nguyên tiêu đề `#/##/###` và bảng biểu `| ... |`.
     2. Chuẩn hóa toàn văn sang bộ mã tiếng Việt 16-bit **Unicode NFC (TCVN 6909:2001)**.
     3. Tự động bóc tách các mã trích dẫn có trong tài liệu (`ISO 9001:2015`, `TCVN ...`, `QCVN ...`, `72/2020/QH14`, `28/2012/TT-BKHCN`...).
     4. Đóng gói khối **YAML Frontmatter** chuẩn hóa lên đầu file Markdown.
     5. Lưu bản sao `.md` kiểm chứng tại `knowledge_base/_converted_markdown/<target_bucket>/` (đã đưa vào `.gitignore` để không làm phình Git).
3. **Tầng 3 — Phân loại 7 Kho RAG, Cắt Chunk thông minh theo Heading & Lưu Supabase (`SK-04` — `skills/04-rag-multi-bucket-routing.md`):**
   - Mã nguồn: [`src/knowledge/ingestion.py`](src/knowledge/ingestion.py) & [`src/knowledge/rag_pipeline.py`](src/knowledge/rag_pipeline.py).
   - **Phân loại đa tầng (`classify_document_to_bucket`)**: Ưu tiên Trụ cột 03 (`vietnam_law` → `kb_vietnam_laws` hoặc `kb_conformity_regulations` nếu là QCVN) → khớp ngữ nghĩa thư mục/tiền tố file → chấm điểm từ khóa trên toàn văn Markdown (kể cả nội dung vừa OCR từ PDF scan).
   - **Chống nạp trùng lặp (`drive_sync_registry`)**: Tính mã băm `SHA-256` trên nội dung Markdown; tệp nào không đổi sẽ tự động bỏ qua để tiết kiệm thời gian & hạn mức API.
   - **Heading-Aware Chunking (`chunk_markdown_by_headings`)**: Tách khối theo ranh giới `#`, `##`, `###`, tự giữ lại dòng tiêu đề mục ở đầu các mảnh dài — **không cắt đứt ngang giữa bảng Markdown hoặc giữa một Điều luật**.
   - Tạo embedding và lưu bền vững vào bảng `rag_chunks` trên Supabase PostgreSQL; truy vấn bằng **Hybrid Search (0.6 Vector + 0.4 BM25)** song song trên nhiều kho.

### 4.2. Ví dụ thực tế 1 tệp Markdown sau khi Agent `SK-13` chuyển đổi

```markdown
---
drive_file_id: 1AbCdEfGhIjKlMnOpQrSt
drive_path: 03_VAN_BAN_PHAP_LUAT_VIET_NAM/01_Hop_Chuan_Hop_Quy_CLSPHH/TT_28_2012_TT-BKHCN.pdf
asset_role: vietnam_law
target_bucket: kb_vietnam_laws
converter_engine: gemini_native_pdf_ocr_md
used_gemini_ocr: true
detected_references:
  - 28/2012/TT-BKHCN
  - 02/2017/TT-BKHCN
  - ISO/IEC 17065
content_sha256: 8f4a21c9...
legal_domain: conformity
effective_status: in_force
converted_at: '2026-12-02T09:15:00'
charset_standard: TCVN 6909:2001 (Unicode NFC)
---

## CHƯƠNG II. CÔNG BỐ HỢP CHUẨN VÀ CÔNG BỐ HỢP QUY

### Điều 5. Phương thức đánh giá sự phù hợp

| Phương thức | Phạm vi áp dụng | Chu kỳ giám sát |
| --- | --- | --- |
| Phương thức 5 (PT5) | Thử nghiệm mẫu điển hình kết hợp đánh giá quá trình sản xuất | Giám sát định kỳ 12 tháng/lần |
| Phương thức 7 (PT7) | Thử nghiệm, đánh giá theo lô sản phẩm, hàng hóa | Có giá trị riêng cho từng lô |
```

---

## 5. Cách Chạy Đồng Bộ Google Drive & Bộ Nhớ Tạm 7 Ngày

### 5.1. Đồng bộ Google Drive → Markdown → 7 Kho RAG (3 cách)

1. **Cách 1 — Trực tiếp trên Web UI (`https://iso-agents.vercel.app`, Tab 3):**
   - Mở **Tab 3 — `3. Drive, RAG & Bộ nhớ tạm 7 ngày`**.
   - Dán link thư mục Google Drive `ISO_AGENT_ROOT` (hoặc để trống nếu đã cấu hình `GOOGLE_DRIVE_ROOT_FOLDER_ID`).
   - Giữ phạm vi mặc định: **`Tự động: Nạp Trụ cột 02 & 03, giữ 01 làm Mẫu (Khuyên dùng)`**.
   - Bấm **`Đồng bộ cây Google Drive → 7 Kho RAG`**. Kết quả hiển thị rõ từng file: *Trụ cột*, *Kho RAG đích*, *Bộ chuyển đổi Markdown (`SK-13` / `Gemini OCR`)* và *số chunks đã nạp*.
2. **Cách 2 — Qua REST API (`POST /api/v1/rag/sync-from-drive`):**
   ```bash
   curl -X POST "https://iso-agent-backend.onrender.com/api/v1/rag/sync-from-drive" \
     -H "Content-Type: application/json" \
     -d '{
       "folder_link_or_id": "https://drive.google.com/drive/folders/YOUR_FOLDER_ID",
       "sync_scope": "auto",
       "force_resync": false
     }'
   ```
3. **Cách 3 — Nạp thư mục `knowledge_base/` cục bộ qua CLI:**
   ```bash
   uv run python -m src.knowledge.ingestion
   ```

### 5.2. Tự động tổng hợp tri thức từ hội thoại Web — Bộ nhớ tạm 7 ngày (`SK-12`)

Song song với nguồn tài liệu chuẩn từ Google Drive, sau mỗi lượt trò chuyện trên Web UI (**Tab 1**):
1. Agent **`SK-12` (`knowledge-curation-staging`)** tự động trích lọc các tri thức giá trị (quy tắc điều khoản, giải đáp pháp lý, lưu ý tích hợp IMS...), phân loại khoa học theo **7 Kho RAG** và lưu vào bảng tạm `knowledge_staging_buffer` với thời hạn **7 ngày (TTL = 7 days)** — **không nạp bừa bãi** làm loãng kho tri thức chuẩn.
2. Khi còn **≤ 48 giờ trước khi hết hạn**, hệ thống tự động hiển thị **Banner cảnh báo** trên Web UI và gửi kèm **Bản tóm tắt các ghi nhớ sắp hết hạn** ngay trong cuộc trò chuyện.
3. Tại **Tab 3**, người dùng xem bản tóm tắt từng mục và tự quyết định **`Lưu vĩnh viễn vào Kho RAG`** (chọn/đổi kho đích) hoặc **`Không lưu (Loại bỏ)`**.

---

## 6. Bản Đồ 7 Kho Tri Thức RAG & 13 Skills Markdown

### 6.1. 7 Kho Tri Thức Phân Luồng (`configs/knowledge_buckets.yaml`)

| # | Mã Kho (`bucket_id`) | Thư mục nguồn cục bộ | Nội dung & Phạm vi tri thức |
| :-: | :--- | :--- | :--- |
| 1 | `kb_iso_standards` | `knowledge_base/01_iso_standards` | Tiêu chuẩn ISO 9001, 14001, 45001, 22000, HACCP, 17025, 27001, 50001... |
| 2 | `kb_productivity_tools` | `knowledge_base/02_productivity_tools` | Phương pháp & tiêu chí 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools |
| 3 | `kb_conformity_regulations` | `knowledge_base/03_conformity_regulations` | Quy chuẩn kỹ thuật quốc gia (QCVN), TCVN sản phẩm, phương thức đánh giá PT1–PT8 |
| 4 | `kb_training_audit` | `knowledge_base/04_training_audit` | Đào tạo nhận thức chung, đào tạo ĐGNB theo ISO 19011:2018, checklist & đề thi |
| 5 | `kb_doc_control_and_ims` | `knowledge_base/05_doc_control_and_ims` | Cấu trúc bậc cao HLS/Annex SL, quy tắc mã hiệu, ma trận gộp/lược bỏ IMS |
| 6 | `kb_formatting_tcvn6909` | `knowledge_base/06_formatting_tcvn6909` | Chuẩn bộ mã tiếng Việt 16-bit TCVN 6909:2001, lề A4, phân cấp A./I./1./a., Banner |
| 7 | `kb_vietnam_laws` | `knowledge_base/07_vietnam_laws` | Hệ thống Luật, Nghị định, Thông tư Việt Nam còn hiệu lực (BVMT, ATVSLĐ, ATTP, CLSPHH, Văn thư NĐ 30/2020...) |

### 6.2. Hệ thống 8 Agents & 13 Skills dạng Markdown (`skills/01..13.md`)

| Mã Skill | Tên Skill (`skills/*.md`) | Tác nhân sở hữu (`owner_agent`) | Vai trò chính |
| :---: | :--- | :--- | :--- |
| `SK-01` | `01-intake-and-org-tree-scan.md` | `intake_agent` | Tiếp nhận biểu mẫu 3 khối, bóc PDF sơ đồ tổ chức thành cây nhánh & ảnh lưu đồ |
| `SK-02` | `02-drive-tree-navigation.md` | `drive_router_agent` | Quét cây Google Drive 3 Trụ cột (Tree-First), chọn tài liệu Mẫu & chặn vùng cách ly |
| `SK-03` | `03-ims-integration-planner.md` | `boss_agent` | Lập Master Plan tích hợp đa hệ thống IMS, lược bỏ tài liệu trùng lặp (HITL #1) |
| `SK-04` | `04-rag-multi-bucket-routing.md` | `drive_router_agent` | Định tuyến & truy xuất song song Hybrid Search (Vector + BM25) trên 7 Kho RAG |
| `SK-05` | `05-iso-document-tailoring.md` | `specialist_iso` | Soạn thảo/may đo Sổ tay, Quy trình, Hướng dẫn, Biểu mẫu ISO & IMS |
| `SK-06` | `06-productivity-tools-pack.md` | `specialist_productivity` | Xây dựng bộ hồ sơ công cụ cải tiến NSCL (5S, Kaizen, Lean, KPI, MFCA, TPM) |
| `SK-07` | `07-conformity-tcvn-qcvn-pack.md` | `specialist_conformity` | Lập đa bộ hồ sơ chứng nhận/công bố Hợp chuẩn (TCVN) & Hợp quy (QCVN) |
| `SK-08` | `08-training-and-audit-pack.md` | `specialist_training` | Soạn gói Đào tạo nhận thức, Đánh giá nội bộ ISO 19011 & danh sách học viên |
| `SK-09` | `09-tcvn6909-docx-formatting.md` | `formatter_agent` | Render `.docx` chuẩn A4/lề/spacing/4 cấp đề mục/Landscape Section/Banner TCVN 6909 |
| `SK-10` | `10-qa-critic-and-agent-handoff.md` | `qa_critic_agent` | Kiểm định XML `.docx`, chống rò rỉ dữ liệu mẫu, tự sửa tối đa 3 vòng |
| `SK-11` | `11-conversational-memory-assistant.md` | `chat_memory_agent` | Trợ lý trò chuyện Web có trí nhớ dài hạn theo phiên & theo doanh nghiệp |
| `SK-12` | `12-knowledge-curation-staging.md` | `chat_memory_agent` | Tổng hợp tri thức từ hội thoại vào Bộ nhớ tạm 7 ngày & nhắc duyệt trước 48h |
| `SK-13` | `13-drive-to-markdown-knowledge-pipeline.md` | `drive_markdown_agent` | **Agent 8:** Chuyển DOCX/XLSX/PDF (cả scan OCR) → Markdown chuẩn TCVN 6909 + YAML Frontmatter |

---

## 7. Cấu Trúc Dự Án, Cài Đặt Cục Bộ & Triển Khai Web

### 7.1. Cấu trúc thư mục mã nguồn

- `configs/` — Cấu hình Model Routing (`models.yaml`), 7 Kho RAG (`knowledge_buckets.yaml`), chuẩn TCVN 6909 (`formatting_tcvn6909.yaml`), ma trận dữ liệu & MCP.
- `skills/` — 13 tệp Skills dạng Markdown (`SK-01` → `SK-13`).
- `public/` — Web App SPA triển khai trên Vercel CDN (`index.html`, `styles.css`, `app.js`, `config.js`).
- `api/` — FastAPI REST Server (`api/main.py`), hỗ trợ chat có trí nhớ, đồng bộ Drive → Markdown → RAG, duyệt Bộ nhớ tạm 7 ngày, HITL & tải `.docx`/`.zip`.
- `src/core/` — Pydantic Schemas, Gemini/Vertex Express Router, Skill Loader & Guardrails.
- `src/tools/` — `drive_tree_tools.py` (Google Drive API v3 + phân loại 3 Trụ cột), `markdown_converter.py` (DOCX/XLSX/PDF/OCR → Markdown + Heading Chunker), `multimodal_parsers.py`, `office_tools.py`.
- `src/agents/` & `src/graphs/` — 8 Agents chuyên môn và LangGraph `StateGraph` (`main_workflow.py`).
- `src/knowledge/` — `db_adapter.py` (SQLite/PostgreSQL Pooler), `ingestion.py`, `rag_pipeline.py`, `staging_memory.py`, `persistent_store.py`.
- `src/formatting/` — Validator TCVN 6909:2001, Word `.docx` Engine & trình vẽ sơ đồ cây tổ chức.
- `knowledge_base/` — 7 thư mục kho tri thức nguồn (`01_iso_standards` → `07_vietnam_laws`).
- `evals/` — Bộ kiểm thử tự động toàn hệ thống (`pytest`).

### 7.2. Cài đặt & chạy cục bộ

```bash
# 1. Cài đặt thư viện cốt lõi + bộ công cụ test
uv sync --extra dev

# 2. Tạo file .env từ mẫu và điền GEMINI_API_KEY (AI Studio hoặc Vertex Express)
copy .env.example .env

# 3. Nạp kho tri thức mẫu cục bộ vào 7 kho RAG
uv run python -m src.knowledge.ingestion

# 4. Chạy bộ test kiểm chứng toàn hệ thống
uv run --extra dev pytest -v

# 5. Khởi chạy FastAPI backend (mở trình duyệt tại http://localhost:8000)
uv run uvicorn api.main:app --reload --port 8000
```

### 7.3. Tính năng mở rộng & Hướng dẫn Triển khai Cloud

- **Chạy AI 100% Local bằng RAM + GPU (Ollama, 0 đồng API) & mở Web cho bạn bè qua Cloudflare Tunnel:** Xem hướng dẫn 1 chạm tại [DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md](DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md).
- **Triển khai miễn phí trọn bộ (Vercel Static + Render Docker Free + Supabase Free):** Xem hướng dẫn chi tiết từng bước tại [DEPLOY_RENDER_SUPABASE.md](DEPLOY_RENDER_SUPABASE.md).
- **Kiến trúc tách đôi nâng cao (Cloud Run / Railway / Render + Vercel):** Xem [DEPLOY_SPLIT_ARCHITECTURE.md](DEPLOY_SPLIT_ARCHITECTURE.md).
- **Chạy giao diện Streamlit cục bộ (tùy chọn):** `uv sync --extra local-ui && uv run streamlit run ui/app.py`.
- **Cài thêm Docling / PyMuPDF trên server Docker RAM lớn:** `uv sync --extra docker-full` (hoặc bật build arg `INSTALL_DOCLING=true` trong `Dockerfile`).
