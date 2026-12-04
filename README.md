# ISO Agent Platform (v0.3.0) — Hệ Thống Multi-Agent AI Tự Tiến Hóa, Soạn Thảo Hồ Sơ ISO & Kho Tri Thức RAG (Chuẩn TCVN 6909:2001)

Hệ thống Multi-Agent AI xây dựng theo **Kiến trúc 6 Lớp (Blueprint v3.0 Hybrid — Self-Evolving Agentic Platform)**, chuyên trách tư vấn, phân tích số liệu và soạn thảo trọn bộ hồ sơ:
- **Hệ thống Quản lý Tiên tiến:** ISO 9001, 14001, 45001, 22000, HACCP, 13485, 17025, 27001, SA 8000... (hỗ trợ **tích hợp IMS / HLS Annex SL**, tự lược bỏ quy trình trùng lặp).
- **Công cụ cải tiến NSCL:** 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools (tính toán chính xác qua **Sandbox Python AST/Docker** & **Self-Growing Python Tool Vault**).
- **Đa Hợp chuẩn / Hợp quy:** TCVN, QCVN, phương thức đánh giá sự phù hợp PT1–PT8.
- **Đào tạo – Đánh giá nội bộ:** ISO 19011:2018, chương trình đào tạo, danh sách học viên, checklist.
- **Chuẩn hóa tiếng Việt 100%:** Bộ mã dựng sẵn **TCVN 6909:2001 (Unicode NFC)** & engine xuất Word `.docx` chuẩn A4/lề/phân cấp 4 tầng (`A. → I. → 1. → a.`)/Landscape Section/Banner Header-Footer.

### Điểm nổi bật ở phiên bản `0.3.0`
- **Hybrid AI linh hoạt (Phương án A):** Chạy tách biệt bộ não Chat Cloud **`gemini-4-hydrogen`** *(chuẩn hóa tự động alias `gemini-4.0-* → gemini-4-*`, chuỗi tự fallback `gemini-4-hydrogen → gemini-2.5-flash → Ollama Local` khi gặp `404/429/500/503`)* song song với tác vụ nền **Ollama Local (`qwen2.5:7b` + `bge-m3`, 0đ API)** hoặc chạy 100% Cloud Gemini / 100% Local.
- **12 Module Agent & 17 Markdown Skills (`SK-01` → `SK-17`):** Progressive Disclosure + khóa băm **SHA-256 YAML Frontmatter** chống leo thang đặc quyền (`apply_skill_patch_safely` + backup `skills/_history/`).
- **11 Công cụ tự chủ (Native Function Calling `≤ 4` vòng):** Tra cứu 7 kho RAG, tìm/lưu/xóa trí nhớ dài hạn, quét cây & xem trước mẫu Google Drive, chạy Sandbox Python, liệt kê/chạy/đăng ký tool trong **Python Tool Vault**, và đề xuất kế hoạch hồ sơ **HITL #1** (dừng chờ duyệt tay).
- **Self-Growing Python Tool Vault (`call_tool`):** AI tự viết, kiểm định bắt buộc **100% AST Whitelist + 100% unit tests trong Sandbox**, tái sử dụng tức thì, hỗ trợ **Python gọi Python** (chống cycle, độ sâu `≤ 4`), tự cách ly `quarantined` sau 3 lỗi liên tiếp.
- **Corrective RAG (`≤ 3` vòng) + Semantic Compliance Critic + `SK-17` Coherence Reviewer:** Tự viết lại truy vấn khi điểm RAG `< 0.45`, rà sót điều khoản/trích dẫn pháp lý bằng `gemini_flash`, và kiểm toán đồng nhất toàn hệ thống `0..100` điểm.
- **7 Kho RAG SQLite FTS5 + Hybrid Vector (`bge-m3` 1024-dim):** Khớp tiếng Việt không dấu (`remove_diacritics 2`), RRF + Standard/Clause/Year Boost, phạt & tự lọc nhiễu Mục lục dấu chấm (`.....`), biểu mẫu template, footer PDF lặp và trùng lặp hash ngay lúc nạp.
- **OCR PDF scan chống rớt batch:** Tự fallback model + retry exponential backoff, tự chia đôi lô trang (`8 → 4 → 2 → 1`) khi lỗi/rỗng/`MAX_TOKENS`, gỡ fence ```` ```markdown ````, báo cáo `last_ocr_report`, và **không khóa `drive_sync_registry`** nếu thiếu trang.
- **Trí nhớ dài hạn trực tiếp (`direct_long_term`):** Lưu vĩnh viễn sự kiện/quy ước quan trọng vào `client_long_term_memory` + nén nền khử mâu thuẫn + tra cứu FTS5 xuyên phiên cô lập theo `client_key` (giữ 7 kho RAG sạch). Hàng chờ `knowledge_staging_buffer` giữ duyệt tay thầm lặng cho `skill_patch`.
- **Telegram Gateway di động & Web SPA:** Long polling pure-`httpx`, Fail-Closed Allowlist, **nút inline duyệt HITL #1 ký HMAC-SHA256 (`≤ 64 bytes`)**, Voice-to-Action, `/stats`, `/memory`, `/import` file đính kèm, `/digest`.
- **Observability, Eval Harness & CI/CD:** 8 loại sự kiện JSONL tại `outputs/traces/YYYY-MM-DD.jsonl` (tự dọn quá `30` ngày), tùy chọn đẩy **Langfuse Cloud chuẩn OTLP/HTTP (`POST /api/public/otel/v1/traces`, 0 SDK nặng)**, Golden QA 30 câu đo `Gate`/`Routing`/`Hit@K`/`MRR@5`, và GitHub Actions CI (`secret regex guard` + `compileall` + `pytest` + `rag_eval` + `SK-17`).

### Bản đồ tài liệu hướng dẫn
| Tài liệu | Mục đích sử dụng |
| :--- | :--- |
| [**`docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`**](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md) | **Sổ tay kỹ thuật đầy đủ nhất:** chi tiết 12 Agents, 17 Skills, 11 Chat Tools, Python Tool Vault, 38 REST/SSE APIs, 4 CLI scripts, lệnh Telegram, Langfuse OTLP/HTTP, bảng DB & checklist triển khai/mở rộng Agent. |
| [**`AGENTS.md`**](AGENTS.md) | Quy ước rút gọn cho AI Coding Agents (Antigravity, Claude Code, Cursor, Codex, Copilot). |
| [**`docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md`**](docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md) | Prompt mẫu gửi cho AI ngoài chuẩn hóa `.md`/`.docx`/Google Docs + lệnh `import_curated_kb.py`. |
| [**`DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md`**](DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md) | Triển khai máy cá nhân 1 chạm (Ollama GTX 1650 + Hybrid Chat Gemini + Telegram + Cloudflare Tunnel). |
| [**`DEPLOY_RENDER_SUPABASE.md`**](DEPLOY_RENDER_SUPABASE.md) | Triển khai Cloud miễn phí (Vercel Static + Render Docker Free + Supabase PostgreSQL Pooler). |
| [**`DEPLOY_SPLIT_ARCHITECTURE.md`**](DEPLOY_SPLIT_ARCHITECTURE.md) | Kiến trúc tách đôi nâng cao (Vercel CDN + Railway / Google Cloud Run / Render Docker + LibreOffice). |
| [**`DEPLOY_VERCEL.md`**](DEPLOY_VERCEL.md) | Triển khai nhanh trên Vercel Serverless + Neon/Supabase PostgreSQL. |

---

## Mục Lục

1. [Cài Đặt & Chạy Nhanh (Quickstart)](#1-cài-đặt--chạy-nhanh-quickstart)
2. [Hướng Dẫn Cấu Trúc Google Drive (3 Trụ Cột Chuẩn)](#2-hướng-dẫn-cấu-trúc-google-drive-3-trụ-cột-chuẩn)
3. [Hướng Dẫn Thiết Kế File Để AI Quét & Chuyển Sang Markdown Chính Xác](#3-hướng-dẫn-thiết-kế-file-để-ai-quét--chuyển-sang-markdown-chính-xác)
4. [Cấp Quyền Google Drive & Lấy Folder ID](#4-cấp-quyền-google-drive--lấy-folder-id)
5. [Pipeline Agents & Tổ Hợp Skills: Drive → Markdown → 7 Kho RAG](#5-pipeline-agents--tổ-hợp-skills-drive--markdown--7-kho-rag)
6. [Nạp Kho Tri Thức, Trí Nhớ Dài Hạn & Telegram Bot](#6-nạp-kho-tri-thức-trí-nhớ-dài-hạn--telegram-bot)
7. [Bản Đồ 7 Kho RAG, 17 Skills, 11 Chat Tools & Python Tool Vault](#7-bản-đồ-7-kho-rag-17-skills-11-chat-tools--python-tool-vault)
8. [Observability (JSONL + Langfuse OTLP), Eval Harness & CI/CD](#8-observability-jsonl--langfuse-otlp-eval-harness--cicd)
9. [Cấu Trúc Mã Nguồn & Cơ Sở Dữ Liệu](#9-cấu-trúc-mã-nguồn--cơ-sở-dữ-liệu)

---

## 1. Cài Đặt & Chạy Nhanh (Quickstart)

Yêu cầu: **Python ≥ 3.11** (đã kiểm chứng trên 3.12 & 3.14) và [`uv`](https://docs.astral.sh/uv/).

```powershell
# 1. Cài thư viện cốt lõi + bộ công cụ kiểm thử
uv sync --extra dev

# 2. Tạo file .env từ mẫu và điền GEMINI_API_KEY (AI Studio AIza... hoặc Vertex Express AQ....)
copy .env.example .env

# 3. Kiểm tra cú pháp & chạy toàn bộ bộ kiểm thử (cô lập DB tạm, KHÔNG đụng data/iso_agent.db)
uv run python -m compileall -q src api scripts evals
uv run --extra dev pytest -v

# 4a. Khởi chạy FastAPI + Web SPA cục bộ (http://localhost:8000)
uv run uvicorn api.main:app --reload --port 8000

# 4b. Hoặc khởi chạy trọn bộ 1 chạm (Ollama Local + FastAPI + Telegram + Cloudflare Tunnel HTTPS)
.\scripts\start_local_tunnel.ps1
```

> **Lưu ý chọn chế độ AI trong `.env`:**
> - **Hybrid (Khuyên dùng trên máy cá nhân):** `LLM_PROVIDER=ollama`, `CHAT_LLM_PROVIDER=gemini`, `GEMINI_MODEL_FLASH=gemini-4-hydrogen`, `GEMINI_FALLBACK_MODELS=gemini-4-hydrogen,gemini-2.5-flash`.
> - **100% Cloud Gemini (Vercel / Render / Cloud Run):** `LLM_PROVIDER=gemini`, `CHAT_LLM_PROVIDER=auto`.
> - **100% Local Offline (0đ API):** `LLM_PROVIDER=ollama`, `CHAT_LLM_PROVIDER=ollama`.
> - **Không dùng `.0` trong ID Gemini 4:** Google API dùng `gemini-4-hydrogen` *(hệ thống cũng tự chuẩn hóa nếu bạn lỡ gõ `gemini-4.0-hydrogen`)*.

---

## 2. Hướng Dẫn Cấu Trúc Google Drive (3 Trụ Cột Chuẩn)

Để các AI Agents phân biệt chính xác **tài liệu mẫu (template)**, **tiêu chuẩn/phương pháp ISO**, và **văn bản pháp luật Việt Nam đang có hiệu lực** — đồng thời ngăn chặn trộn tên công ty mẫu cũ hoặc luật hết hiệu lực vào kho RAG — hãy tổ chức thư mục gốc trên Google Drive theo đúng **3 Trụ cột + 2 Vùng cách ly**:

### 2.1. Sơ đồ cây thư mục chuẩn

```text
ISO_AGENT_ROOT/                                          <-- Copy Folder ID dán vào GDRIVE_ROOT_FOLDER_ID / Web UI
│
├── 01_TAI_LIEU_MAU_TEMPLATES/                           [TRỤ CỘT 01 — asset_role: template]
│   │                                                    (Chỉ dùng cho Drive Navigator tái sử dụng khung biểu mẫu;
│   │                                                     mặc định KHÔNG trộn vào kho RAG để chống rò rỉ tên DN mẫu cũ)
│   ├── 01_He_Thong_IMS_Tich_Hop/                        (Sổ tay IMS, QT Kiểm soát TL/HS, QT ĐGNB, KPH-HĐKP...)
│   ├── 02_He_Thong_ISO_Don_Le/                          (ISO_9001_2015, ISO_14001_2015, ISO_45001_2018, 22000...)
│   ├── 03_Cong_Cu_NSCL/                                 (Mẫu 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma)
│   ├── 04_Ho_So_Hop_Chuan_Hop_Quy/                      (Mẫu bản công bố HQ/HC, hồ sơ PT5/PT7, phiếu lấy mẫu)
│   ├── 05_Dao_Tao_Danh_Gia_Noi_Bo/                      (Chương trình đào tạo, đề thi, điểm danh, báo cáo ĐGNB)
│   └── 06_Mau_Banner_Trinh_Bay_TCVN6909/                (Mẫu Header/Footer Banner, bảng phê duyệt chuẩn A4)
│
├── 02_TIEU_CHUAN_VA_PHUONG_PHAP_AP_DUNG/                [TRỤ CỘT 02 — asset_role: standard_methodology]
│   │                                                    (Tự chuyển sang Markdown -> Nạp vào Kho RAG 1 → 6)
│   ├── 01_Tieu_Chuan_ISO_Goc/                           --> Kho 1: kb_iso_standards
│   ├── 02_Phuong_Phap_Cong_Cu_NSCL/                     --> Kho 2: kb_productivity_tools
│   ├── 03_Tieu_Chuan_San_Pham_TCVN/                     --> Kho 3: kb_conformity_regulations
│   ├── 04_Phuong_Phap_Dao_Tao_ISO_19011/                --> Kho 4: kb_training_audit
│   ├── 05_Phuong_Phap_Tich_Hop_IMS_HLS/                 --> Kho 5: kb_doc_control_and_ims
│   └── 06_Quy_Chuan_Trinh_Bay_TCVN6909/                 --> Kho 6: kb_formatting_tcvn6909
│
├── 03_VAN_BAN_PHAP_LUAT_VIET_NAM/                       [TRỤ CỘT 03 — asset_role: vietnam_law]
│   │                                                    (Chuyển sang Markdown + gắn legal_domain -> Kho 7; QCVN -> Kho 3)
│   ├── 01_Hop_Chuan_Hop_Quy_CLSPHH/                     (Luật 68/2006, Luật 05/2007, TT 28/2012, TT 02/2017)
│   ├── 02_Quy_Chuan_Ky_Thuat_QCVN/                      --> Tự định tuyến vào Kho 3: kb_conformity_regulations
│   ├── 03_Moi_Truong_ISO14001/                          (Luật BVMT 72/2020/QH14, NĐ 08/2022, TT 02/2022/TT-BTNMT)
│   ├── 04_An_Toan_Lao_Dong_PCCC_ISO45001/               (Luật ATVSLĐ 84/2015/QH13, NĐ 44/2016, Luật PCCC)
│   ├── 05_An_Toan_Thuc_Pham_ISO22000_HACCP/             (Luật ATTP 55/2010/QH12, NĐ 15/2018/NĐ-CP)
│   └── 06_Van_Thu_Luu_Tru_Hanh_Chinh/                   (NĐ 30/2020/NĐ-CP về công tác văn thư)
│
├── _HET_HIEU_LUC/                                       [VÙNG CÁCH LY 1 — asset_role: ignored]
│   └── (Mọi thư mục bắt đầu bằng `_` đều bị AI BỎ QUA TUYỆT ĐỐI)
│
└── 99_DU_AN_KHACH_HANG_DAU_RA/                          [VÙNG CÁCH LY 2 — asset_role: ignored]
    └── (Hồ sơ `.docx` đầu ra theo khách hàng — KHÔNG đọc ngược vào RAG)
```

### 2.2. Quy tắc đặt tiền tố tên tệp (Naming Convention)

Đặt tên **không dấu, nối bằng dấu gạch dưới `_`**:

| Trụ cột | Tiền tố khuyên dùng | Ví dụ chuẩn | Vai trò & Kho RAG đích |
| :--- | :--- | :--- | :--- |
| **Trụ cột 01 — Mẫu** | `ST_`, `QT_`, `HD_`, `BM_`, `DT_`, `HS_` | `QT_IMS_01_Kiem_Soat_Tai_Lieu.docx` | `template` — giữ riêng cho Drive Navigator (`role_filter="template"`), **không** trộn vào RAG chuẩn |
| **Trụ cột 02 — Tiêu chuẩn & PP** | `TC_`, `PP_` | `TC_ISO_9001_2015_He_Thong_QLCL.pdf` | `standard_methodology` → **Kho 1 → Kho 6** |
| **Trụ cột 03 — Pháp luật VN** | `LUAT_`, `ND_`, `TT_`, `QD_` | `LUAT_72_2020_QH14_Bao_Ve_Moi_Truong.docx` | `vietnam_law` → **Kho 7 (`kb_vietnam_laws`)** |
| **Trụ cột 03 — QCVN** | `QCVN_` | `QCVN_16_2023_BXD_Vat_Lieu_Xay_Dung.pdf` | `vietnam_law` → **Kho 3 (`kb_conformity_regulations`)** |
| **Hết hiệu lực** | Chuyển vào `_HET_HIEU_LUC/` | `_HET_HIEU_LUC/TCVN_5603_2008_Cu.pdf` | `ignored` — loại trừ tuyệt đối |

---

## 3. Hướng Dẫn Thiết Kế File Để AI Quét & Chuyển Sang Markdown Chính Xác

| Định dạng gốc | Khuyến nghị chuẩn bị | Bộ chuyển đổi áp dụng (`SK-14` + `SK-13`) |
| :--- | :--- | :--- |
| **Word `.docx` & Google Docs** *(Khuyên dùng)* | Dùng Style `Heading 1–4`, bảng Word chuẩn (dòng 1 là tiêu đề cột), mã **Unicode dựng sẵn (TCVN 6909:2001)**, tránh font cũ `.VnTime`/VNI. | `python_docx_structured_md` — bảo toàn thứ tự heading, đoạn, bullet & bảng Markdown `\| ... \|`. |
| **Excel `.xlsx` & Google Sheets** | Đặt tên Sheet rõ nghĩa; dòng 1 là hàng tiêu đề cột duy nhất. | `openpyxl_structured_md` — mỗi Sheet thành 1 mục `## Sheet: <Tên>` + Markdown Table. |
| **PDF có lớp chữ** | Ưu tiên PDF xuất từ Word / Cổng Pháp luật Quốc gia (`≥ 120 ký tự/trang`, giữ Local 0đ). | `docling_markdown` *(Docker full)* → `pymupdf_structured_md` → `pypdf_structured_md`. |
| **PDF scan ảnh / dấu đỏ** | Scan ≥ 200 DPI, trang thẳng; hỗ trợ file dài tới ~320 trang (`max_batches=40`, mặc định 8 trang/lô). | `gemini_native_pdf_ocr_md` — **Agent 9 (`SK-14`)** tự chuyển sang Gemini Vision ngay cả khi chạy Ollama; có **retry backoff**, **tự chia đôi lô `8→4→2→1`**, gỡ fence ```` ```markdown ```` và báo cáo trang thiếu `ocr_missing_pages`. |
| **Markdown `.md` / `.txt`** | Khuyên dùng kèm YAML Frontmatter (`target_bucket`, `doc_code`, `source_title`, `keywords`). | `native_markdown` / `text_to_structured_md` — nạp thẳng độ chính xác 100%. |

**Cần tránh:** File đặt mật khẩu, định dạng Office cũ `.doc`/`.xls`, ảnh chụp bảng chèn trong Word, để lẫn văn bản hết hiệu lực ngoài `_HET_HIEU_LUC/`, hoặc giữ tên công ty khách hàng cũ trong file mẫu (nên dùng `[TÊN CÔNG TY]`, `[ĐỊA CHỈ NHÀ XƯỞNG]`, `[PHẠM VI ÁP DỤNG]`).

---

## 4. Cấp Quyền Google Drive & Lấy Folder ID

Hệ thống đọc Google Drive qua **Google Drive API v3** (`src/tools/drive_tree_tools.py`, dùng `httpx` + `google-auth`):

1. **Tạo Service Account** trên Google Cloud Console → bật **Google Drive API** → tạo khóa JSON (`client_email`, `private_key`).
2. **Chia sẻ thư mục `ISO_AGENT_ROOT/`** cho `client_email` với quyền **Viewer** *(và tùy chọn quyền **Editor** cho riêng `99_DU_AN_KHACH_HANG_DAU_RA/` nếu muốn upload đầu ra)*.
3. **Điền biến môi trường chuẩn trong `.env`** *(hoặc Dashboard Render / Railway / Vercel)*:
   - `GDRIVE_AUTH_MODE=service_account` *(chạy offline mẫu dùng `local`, OAuth máy cá nhân dùng `oauth2`)*
   - `GDRIVE_SERVICE_ACCOUNT_PATH=secrets/service_account.json` *(chạy cục bộ — **tuyệt đối không commit**)* **hoặc** `GDRIVE_SERVICE_ACCOUNT_JSON=<chuỗi JSON 1 dòng>` *(trên Cloud)*
   - `GDRIVE_ROOT_FOLDER_ID=<Folder ID nằm cuối link https://drive.google.com/drive/folders/FOLDER_ID>`
   - `GDRIVE_OUTPUT_FOLDER_ID=<Folder ID đầu ra, tùy chọn>`
   - Bạn cũng có thể **dán thẳng URL thư mục Google Drive** vào **Tab 3** trên Web UI mà không cần sửa `.env`.

---

## 5. Pipeline Agents & Tổ Hợp Skills: Drive → Markdown → 7 Kho RAG

```mermaid
flowchart LR
    GD["Google Drive\n3 Trụ cột + 2 Vùng cách ly"] --> SK02["SK-02: drive_router_agent\nQuét cây Tree-First & asset_role"]
    SK02 -->|template| TPL["Giữ riêng làm Khung Mẫu\n(không trộn RAG)"]
    SK02 -->|standard & law| SK14["SK-14: Modality Router\nChữ -> Local 0đ | Scan -> Gemini OCR"]
    SK14 --> SK13["SK-13: drive_markdown_agent\nDOCX/XLSX/PDF/OCR (8->4->2->1)\nTCVN 6909 + YAML Frontmatter"]
    SK13 --> FLT["filter_noisy_rag_chunks\nLọc Mục lục, '---', footer, trùng"]
    FLT --> SK04["SK-04: Ingestion & RAG Router\n7 Kho + FTS5 + bge-m3 1024-dim\nKhông khóa sync nếu OCR thiếu trang"]
    SK04 --> DB[("SQLite WAL / PostgreSQL\nrag_chunks + rag_chunks_fts")]
    CHAT["Web & Telegram Chat\nSK-11 (11 Tools)"] --> LTM["Trí nhớ Dài hạn trực tiếp\nclient_long_term_memory + FTS5"]
    QA["QA Critic & SK-17\nSK-10 / SK-15 / SK-17"] -->|skill_patch| STG["Hàng chờ duyệt tay thầm lặng\nknowledge_staging_buffer"]
    STG -->|Người dùng duyệt| SKM["skills/*.md\n(khóa SHA-256 + backup _history)"]
```

- **Lọc nhiễu tự động lúc nạp (`filter_noisy_rag_chunks`):** Tự loại bỏ chunk chỉ là dấu phân cách (`---`), Mục lục dấu chấm (`> 22%` dấu `.` hoặc `≥ 3` cụm `.....`), footer PDF lặp/bản quyền ngắn (`< 120` ký tự), và khử trùng lặp hash trong cùng file.
- **Bảo vệ chống khóa file OCR thiếu trang:** Nếu PDF scan bị rớt bất kỳ trang nào sau khi đã fallback + chia nhỏ xuống từng 1 trang, `drive_sync_registry` **không** ghi nhận hoàn tất (gắn `ocr_is_complete: false` + `ocr_missing_pages` + `ocr_warning`) để lần đồng bộ kế tiếp tự chạy bù.

---

## 6. Nạp Kho Tri Thức, Trí Nhớ Dài Hạn & Telegram Bot

### 6.1. Bốn cách nạp tài liệu vào 7 Kho RAG
1. **Web UI — Tab 3 (`3. Drive, RAG & Vá Skill`):** Dán link thư mục Google Drive (giữ `sync_scope = auto`) → bấm đồng bộ, hoặc upload file lẻ `.md`/`.docx`/`.pdf`/`.xlsx` (giới hạn `MAX_UPLOAD_SIZE_MB=30`, có chống Path Traversal).
2. **CLI chuẩn hóa từ AI ngoài (Khuyên dùng cho tài liệu chất lượng cao):** Xem prompt mẫu tại [`docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md`](docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md) và chạy:
   ```powershell
   uv run python scripts/import_curated_kb.py --stats
   uv run python scripts/import_curated_kb.py "<file_hoac_thu_muc_hoac_link_gdoc>" --dry-run
   uv run python scripts/import_curated_kb.py "<file_hoac_thu_muc_hoac_link_gdoc>" --save-copy
   ```
3. **Telegram Bot (`/import`):** Gửi đính kèm tệp `.md`/`.docx`/`.txt`/`.xlsx`/`.pdf` kèm caption `/import` (tự đọc `target_bucket` trong YAML Frontmatter hoặc tự phân loại) hoặc `/import kb_vietnam_laws`. Gửi file **không kèm `/import`** → hỏi đáp ngay trên nội dung file đó.
4. **REST API / Re-index & Dọn nhiễu DB:**
   ```powershell
   # Đồng nhất vector embedding sang Ollama bge-m3 (tự bật & tự tắt Ollama tạm, tự backup .bak)
   uv run python scripts/reindex_embeddings.py --provider ollama --only-mismatched --auto-start-ollama --backup

   # Dọn nhiễu tùy chọn (xem trước với --dry-run trước khi chạy thật)
   uv run python scripts/reindex_embeddings.py --clean-templates --clean-toc --clean-short --clean-dups --skip-embed --backup --vacuum
   ```

### 6.2. Trí nhớ dài hạn trực tiếp (`CHAT_MEMORY_MODE=direct_long_term`)
- **Mặc định từ v0.3.0:** Không còn lưu tạm 7 ngày hay nhắc duyệt gây phiền. Thông tin cá nhân/doanh nghiệp, sở thích và quy tắc quan trọng được lưu thẳng vào **`client_long_term_memory`** (tối đa 80 mục/khách hàng, tự hợp nhất & giải quyết mâu thuẫn ở nền bằng daemon thread khi đạt mốc `≥ 10` mục), toàn bộ hội thoại lập chỉ mục **SQLite FTS5** xuyên phiên (cô lập tuyệt đối theo `client_key`). **7 kho RAG luôn giữ sạch** chỉ chứa tài liệu/luật gốc bạn nạp.
- Hàng chờ `knowledge_staging_buffer` vẫn được giữ ở chế độ **duyệt tay thầm lặng (Tab 3 / `/digest`)** cho các đề xuất vá kỹ năng **`skill_patch`** do `SK-15` / `SK-17` tạo ra. *(Nếu muốn bật lại chế độ tạm 7 ngày cho chat, đặt `CHAT_MEMORY_MODE=staging_7d` trong `.env`.)*

### 6.3. Lệnh nhanh trên Telegram Gateway (`@your_bot`)
- `/start`, `/help` — Giới thiệu & hướng dẫn nhanh.
- `/stats` — Thống kê số chunks & số file trên 7 kho RAG (đánh dấu `[mỏng]` nếu `< 10` chunks).
- `/memory` | `/memory del <số>` | `/memory clear` — Xem, xóa 1 mục hoặc xóa toàn bộ trí nhớ dài hạn của riêng bạn.
- `/import` *(kèm file đính kèm)* — Nạp thẳng vào 1 trong 7 kho RAG.
- `/digest` — Xem & duyệt các bản vá `skill_patch` đang chờ bằng nút inline ký HMAC-SHA256.
- **Tin nhắn thoại (Voice-to-Action):** Tự phiên âm bằng Gemini Audio rồi đưa thẳng vào Chat Agent.
- **Nút inline HITL #1:** Khi AI lập kế hoạch nháp qua tool `propose_iso_plan_hitl1`, bot tự gắn cặp nút `[Duyệt chạy xuất hồ sơ]` / `[Hủy kế hoạch]` ký HMAC-SHA256 (`≤ 64 bytes`, chống giả mạo & hết hạn).

---

## 7. Bản Đồ 7 Kho RAG, 17 Skills, 11 Chat Tools & Python Tool Vault

> Xem tham số chi tiết, payload mẫu JSON và toàn bộ 38 REST endpoints trong [**`docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`**](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md).

### 7.1. 7 Kho Tri Thức Phân Luồng (`configs/knowledge_buckets.yaml`)

| # | Mã Kho (`bucket_id`) | Thư mục nguồn cục bộ | Nội dung & Phạm vi tri thức |
| :-: | :--- | :--- | :--- |
| 1 | `kb_iso_standards` | `knowledge_base/01_iso_standards` | Tiêu chuẩn ISO 9001, 14001, 45001, 22000, HACCP, 13485, 17025, 27001, SA 8000... |
| 2 | `kb_productivity_tools` | `knowledge_base/02_productivity_tools` | 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools |
| 3 | `kb_conformity_regulations` | `knowledge_base/03_conformity_regulations` | QCVN, TCVN sản phẩm, phương thức đánh giá sự phù hợp PT1–PT8, dấu CR/CS |
| 4 | `kb_training_audit` | `knowledge_base/04_training_audit` | Đào tạo nhận thức chung, ĐGNB theo ISO 19011:2018, checklist & đề thi |
| 5 | `kb_doc_control_and_ims` | `knowledge_base/05_doc_control_and_ims` | Cấu trúc bậc cao HLS/Annex SL, mã hiệu & ma trận tích hợp IMS |
| 6 | `kb_formatting_tcvn6909` | `knowledge_base/06_formatting_tcvn6909` | Chuẩn bộ mã tiếng Việt TCVN 6909:2001, lề A4, đề mục `A./I./1./a.`, Banner |
| 7 | `kb_vietnam_laws` | `knowledge_base/07_vietnam_laws` | Luật, Nghị định (`NĐ-CP`), Thông tư (`TT-...`) Việt Nam còn hiệu lực |

### 7.2. 17 Markdown Skills (`skills/01..17-*.md`)

| Mã | Tệp Skill (`skills/*.md`) | `owner_agent` | Tier | Vai trò chính |
| :---: | :--- | :--- | :---: | :--- |
| `SK-01` | `01-intake-and-org-tree-scan.md` | `intake_agent` | `flash` | Tiếp nhận biểu mẫu 3 khối, bóc PDF sơ đồ tổ chức, ảnh lưu đồ & Excel học viên |
| `SK-02` | `02-drive-tree-navigation.md` | `drive_router_agent` | `flash` | Quét cây Google Drive 3 Trụ cột (Tree-First), chọn khung mẫu & chặn vùng cách ly |
| `SK-03` | `03-ims-integration-planner.md` | `boss_agent` | `pro` | Lập `MasterDocumentPlan` tích hợp IMS, lược bỏ tài liệu trùng (HITL #1) |
| `SK-04` | `04-rag-multi-bucket-routing.md` | `drive_router_agent` | `flash` | Định tuyến 7 kho RAG, FTS5 + Hybrid Vector/RRF & **Corrective RAG (`≤ 3` vòng)** |
| `SK-05` | `05-iso-document-tailoring.md` | `specialist_iso` | `pro` | Soạn/may đo Sổ tay, Quy trình, Hướng dẫn, Biểu mẫu ISO & IMS (nhận `research_brief_vi`) |
| `SK-06` | `06-productivity-tools-pack.md` | `specialist_productivity` | `pro` | Xây dựng bộ hồ sơ 5S, Kaizen, Lean, KPI, MFCA, TPM |
| `SK-07` | `07-conformity-tcvn-qcvn-pack.md` | `specialist_conformity` | `pro` | Lập đa bộ hồ sơ Hợp chuẩn (TCVN) & Hợp quy (QCVN) |
| `SK-08` | `08-training-and-audit-pack.md` | `specialist_training` | `flash` | Soạn gói Đào tạo nhận thức, ĐGNB ISO 19011 & danh sách học viên |
| `SK-09` | `09-tcvn6909-docx-formatting.md` | `formatter_agent` | `flash` | Render `.docx` chuẩn A4/lề/spacing/4 cấp đề mục/Landscape/Banner TCVN 6909 |
| `SK-10` | `10-qa-critic-and-agent-handoff.md` | `qa_critic_agent` | `pro` | Kiểm duyệt 3 tầng + **Semantic Compliance Critic** (`gemini_flash`), tự sửa tối đa 3 vòng |
| `SK-11` | `11-conversational-memory-assistant.md` | `chat_memory_agent` | `flash` | Trợ lý Web/Telegram 2 tầng tri thức, trí nhớ dài hạn & **11 công cụ tự chủ** |
| `SK-12` | `12-knowledge-curation-staging.md` | `chat_memory_agent` | `flash` | Quản lý hàng chờ duyệt tay (`skill_patch` & tùy chọn `staging_7d`) |
| `SK-13` | `13-drive-to-markdown-knowledge-pipeline.md` | `drive_markdown_agent` | `flash` | Chuyển DOCX/XLSX/PDF/OCR → Markdown chuẩn TCVN 6909 + YAML Frontmatter |
| `SK-14` | `14-modality-detection-and-llm-routing.md` | `llm_modality_router_agent` | `flash` | Nhận diện định dạng file: văn bản giữ Local 0đ, PDF scan tự chuyển Gemini OCR |
| `SK-15` | `15-skill-reflection-curation.md` | `skill_reflector` | `flash` | Tự rút bài học sau khi QA vượt lỗi (`retry_count ≥ 1`), đề xuất `skill_patch` |
| `SK-16` | `16-programmatic-data-analysis.md` | `specialist_productivity` | `flash` | Phân tích dữ liệu & tính toán định lượng trong Sandbox AST / Docker cô lập |
| `SK-17` | `17-system-coherence-reviewer.md` | `coherence_reviewer_agent` | `flash` | Kiểm toán đồng nhất 4 chiều (`0..100` điểm): Skills ↔ Tools ↔ Vault ↔ RAG ↔ Telemetry |

### 7.3. Tóm tắt 11 Chat Tools tự chủ (`SK-11`) & 4 Python Vault Tools dựng sẵn
- **11 Chat Tools (Gemini Native Function Calling, `ENABLE_CHAT_TOOL_CALLING=true`):** `search_knowledge_base`, `search_long_term_memory`, `save_memory_fact`, `forget_memory_fact`, `inspect_google_drive_tree`, `fetch_drive_template_preview`, `run_python_analysis`, `list_python_tools`, `run_saved_python_tool`, `register_python_tool`, `propose_iso_plan_hitl1`.
- **4 Built-in Python Vault Tools (`python_tool_vault`, `status='verified'`):** `calc_defect_rate_ppm`, `calc_process_capability_cpk`, `calc_pareto_80_20`, `calc_5s_audit_score`. Tool mới AI tự tạo **chỉ tự kích hoạt `verified` khi pass 100% AST Whitelist + 100% unit tests trong Sandbox**, hỗ trợ gọi lồng nhau qua `call_tool("ten_tool", payload)` (chống cycle, độ sâu `≤ 4`), và tự cách ly `quarantined` sau `3` lỗi runtime liên tiếp.

---

## 8. Observability (JSONL + Langfuse OTLP), Eval Harness & CI/CD

```powershell
# 1. Đánh giá RAG trên DB thật (chỉ đọc, 30 câu Golden QA) & lưu / so sánh baseline
uv run python evals/rag_eval.py
uv run python evals/rag_eval.py --save-baseline outputs/rag_baseline.json
uv run python evals/rag_eval.py --compare outputs/rag_baseline.json

# 2. Kiểm toán đồng nhất toàn hệ thống SK-17 (read-only trên RAG & skills/*.md)
uv run python scripts/run_coherence_review.py
uv run python scripts/run_coherence_review.py --seed-db --skip-rag-eval --no-trace --min-score 85 --fail-on-high
```

- **Structured JSONL Telemetry (`src/core/telemetry.py`):** Ghi 8 loại sự kiện (`chat_turn`, `workflow_plan`, `workflow_execute`, `workflow_doc`, `qa_critic`, `pdf_ocr`, `python_tool_run`, `coherence_review`) vào `outputs/traces/YYYY-MM-DD.jsonl` (tự dọn file quá `TRACE_RETENTION_DAYS=30` ngày, không ghi raw secrets/tin nhắn riêng tư). Xem qua `GET /api/v1/observability/traces`.
- **Langfuse Cloud OTLP/HTTP (tùy chọn, 0 SDK nặng):** Đặt trong `.env`:
  ```env
  LANGFUSE_ENABLED=true
  LANGFUSE_PUBLIC_KEY=pk-lf-...
  LANGFUSE_SECRET_KEY=sk-lf-...
  LANGFUSE_BASE_URL=https://cloud.langfuse.com   # hoặc https://us.cloud.langfuse.com (hỗ trợ cả LANGFUSE_HOST)
  ```
  Hệ thống tự đẩy bất đồng bộ span **OpenTelemetry OTLP/HTTP JSON** tới `POST /api/public/otel/v1/traces` (tương thích Langfuse Cloud sau mốc đóng API v3 ngày 16/11/2026).
- **GitHub Actions CI (`.github/workflows/ci.yml`):** Tự chạy trên `push` / `pull_request` vào `main`:
  1. **Secret Guard:** Chặn `.env`, `secrets/*.json`, `*.db`/`*.bak_*` và quét regex API key/token trên mọi file tracked.
  2. `compileall` kiểm tra cú pháp toàn bộ `src/`, `api/`, `scripts/`, `evals/`.
  3. `pytest -v` (29 test case cô lập DB tạm).
  4. `rag_eval.py --seed-db --min-gate-acc 0.90 --min-routing-acc 0.85 --min-hit5 0.85`.
  5. `run_coherence_review.py --seed-db --skip-rag-eval --no-trace --min-score 85 --fail-on-high`.

---

## 9. Cấu Trúc Mã Nguồn & Cơ Sở Dữ Liệu

- `api/` — `main.py` (38 FastAPI endpoints), `index.py` (entry Vercel), `scheduler.py`, `gateways/` (`base_gateway.py`, `telegram_adapter.py`).
- `configs/` — `models.yaml`, `knowledge_buckets.yaml`, `formatting_tcvn6909.yaml`, `field_applicability.yaml`, `mcp_servers.yaml`.
- `skills/` — 17 tệp Markdown Skills (`SK-01` → `SK-17`); bản sao lưu vá skill nằm tại `skills/_history/` (gitignored).
- `src/agents/` — 12 module agent: `intake_agent`, `drive_router_agent`, `boss_agent`, `sub_agent_runner`, `specialist_agents`, `formatter_agent`, `qa_critic_agent`, `chat_memory_agent`, `drive_markdown_agent`, `llm_modality_router_agent`, `skill_reflector`, `coherence_reviewer_agent`.
- `src/core/` — `settings.py`, `state.py`, `llm_router.py`, `hardware_profiler.py`, `skill_loader.py`, `guardrails.py`, `telemetry.py`.
- `src/graphs/` — `main_workflow.py` (LangGraph `StateGraph`, HITL #1/#2, per-doc execution).
- `src/knowledge/` — `db_adapter.py` (SQLite WAL / PostgreSQL Pooler), `ingestion.py`, `rag_pipeline.py`, `persistent_store.py`, `session_compressor.py`, `staging_memory.py`, `memory.py`.
- `src/tools/` — `drive_tree_tools.py`, `markdown_converter.py`, `multimodal_parsers.py`, `office_tools.py`, `sandbox_executor.py`, `python_tool_vault.py`.
- `src/formatting/` — `tcvn6909_validator.py`, `tcvn6909_docx_engine.py`, `visual_preview.py`.
- `src/protocols/` — `a2a_server.py` (`/.well-known/agent.json`), `mcp_client.py`.
- `scripts/` — `start_local_tunnel.ps1`, `import_curated_kb.py`, `reindex_embeddings.py`, `run_coherence_review.py`.
- `evals/` — `test_suite.py`, `golden_qa.yaml`, `rag_eval.py`.
- `public/` — Web SPA tĩnh 4 tab (`index.html`, `styles.css`, `app.js`, `config.js`).
- `ui/` — Giao diện Streamlit cục bộ tùy chọn (`uv sync --extra local-ui && uv run streamlit run ui/app.py`).
- `docs/` — `AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`, `EXTERNAL_AI_KB_INGESTION_PROMPT.md`.

**Cơ sở dữ liệu kép (`DualDatabaseAdapter` — 11 bảng chính + 2 bảng ảo SQLite FTS5):**
`conversations`, `conversation_messages` (+ `conversation_messages_fts`), `session_summaries`, `client_long_term_memory`, `client_projects`, `generated_documents`, `rag_chunks` (+ `rag_chunks_fts`), `drive_sync_registry`, `knowledge_staging_buffer`, `python_tool_vault`, `gateway_kv_state`.
