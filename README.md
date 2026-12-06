# ISO Agent Platform (v0.3.0) — Hệ Thống Multi-Agent AI Tự Tiến Hóa, Soạn Thảo Hồ Sơ ISO & Kho Tri Thức RAG (Chuẩn TCVN 6909:2001)

Hệ thống Multi-Agent AI xây dựng theo **Kiến trúc 6 Lớp (Blueprint v3.0 Hybrid — Self-Evolving Agentic Platform)**, chuyên trách tư vấn, phân tích số liệu và soạn thảo trọn bộ hồ sơ:
- **Hệ thống Quản lý Tiên tiến:** ISO 9001, 14001, 45001, 22000, HACCP, 13485, 17025, 27001, SA 8000... (hỗ trợ **tích hợp IMS / HLS Annex SL**, tự lược bỏ quy trình trùng lặp).
- **Công cụ cải tiến NSCL:** 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools (tính toán chính xác qua **Sandbox Python AST/Docker** & **Self-Growing Python Tool Vault**).
- **Đa Hợp chuẩn / Hợp quy:** TCVN, QCVN, phương thức đánh giá sự phù hợp PT1–PT8.
- **Đào tạo – Đánh giá nội bộ:** ISO 19011:2018, chương trình đào tạo, danh sách học viên, checklist.
- **Chuẩn hóa tiếng Việt 100%:** Bộ mã dựng sẵn **TCVN 6909:2001 (Unicode NFC)** & engine xuất Word `.docx` chuẩn A4/lề/phân cấp 4 tầng (`A. → I. → 1. → a.`)/Landscape Section/Banner Header-Footer.

### Điểm nổi bật ở phiên bản `0.3.0`
- **Bám sát 100% file `.docx` mẫu gốc trên Drive (*Phương án A — Clone & Edit In-Place*):** Chế độ `drive_template_clone` (bật sẵn ở Mục 2, hỗ trợ cả fallback `hls_scratch` 7 file) tự quét cây Drive sâu tới **`max_depth=10`**, tối đa **`max_files=300` file `.docx`**, tự loại file khóa/tạm MS Office (`~$*`, `*.tmp`, `Thumbs.db`), giữ nguyên **100% layout XML gốc** (font, viền bảng, ô gộp `gridSpan`/`vMerge`, Header/Footer mọi section, TextBox/Shape `w:txbxContent`, field code `PAGE`/`NUMPAGES`, nhãn đậm trước `:`, chữ IN HOA tiêu ngữ), hỗ trợ **tick chọn/bỏ chọn từng file tại HITL #1** và giữ nguyên cây thư mục con khi xuất `bundle.zip`.
- **Hỗ trợ đa phiên bản tiêu chuẩn `2026` & tùy chỉnh tự do:** Sẵn checkbox `ISO 9001:2015`, `ISO 9001:2026`, `ISO 14001:2015`, `ISO 14001:2026`, `ISO 45001:2018`, `ISO 22000:2018`, `HACCP (TCVN 5603:2023)`, `ISO 13485:2017`, `ISO/IEC 17025:2017`, `ISO/IEC 27001:2022`, `ISO 50001:2018`, `SA 8000:2026`, `VietGAP (TCVN 11892-1:2026)` + ô nhập tự do `fMgmtCustom`; bộ khớp mẫu Drive & RAG tự bỏ dấu tiếng Việt, tách CamelCase, hiểu viết tắt ISO (`qd`/`qt`/`st`/`hdkppn`) và **ưu tiên đúng năm phiên bản**.
- **Tự khởi động Windows & Bộ 4 nút nhấn `.bat` 1 chạm:** `ISO_ON.bat`, `ISO_OFF.bat` *(shut down sạch cả FastAPI + Telegram Bot + Tunnel + Ollama giải phóng RAM/VRAM, giữ nguyên lịch boot)*, `ISO_TOGGLE.bat`, `ISO_TUNNEL.bat` + `scripts/install_autostart_task.ps1` (`install/start/stop/toggle/pause/resume/restart/status/uninstall`).
- **Hybrid AI linh hoạt (Phương án A):** Chạy tách biệt bộ não Chat Cloud **`gemini-4-hydrogen`** *(chuẩn hóa tự động alias `gemini-4.0-* → gemini-4-*`, chuỗi tự fallback `gemini-4-hydrogen → gemini-2.5-flash → Ollama Local` khi gặp `404/429/500/503`)* song song với tác vụ nền **Ollama Local (`qwen2.5:7b` + `bge-m3`, 0đ API)** hoặc chạy 100% Cloud Gemini / 100% Local.
- **16 Module Agent (`src/agents/`) & 20 Markdown Skills (`SK-01` → `SK-20`, `v1.0.0`):** Progressive Disclosure + khóa băm **SHA-256 YAML Frontmatter** chống leo thang đặc quyền (`apply_skill_patch_safely` + backup `skills/_history/` + **rollback 1 chạm**), **Eval-Gated Skill Evolution** (`SK-15` v2 gom cụm lỗi `>= 2` + **Shadow A/B Replay** + **Compaction** + **Scorecard per-task/per-round**), **Agent 13 (`SK-18` Learning Governor)**, **Agent 14 (`SK-19` Python Tool Optimizer & Auto-Repair)** và **Agent 15 (`SK-20` Read-Only Core Code Advisor — 0 ghi tệp mã nguồn)**.
- **13 Công cụ tự chủ (Native Function Calling `≤ 4` vòng):** Tra cứu 7 kho RAG, tìm/lưu/xóa trí nhớ dài hạn, quét cây & xem trước mẫu Google Drive, chạy Sandbox Python, liệt kê/chạy/đăng ký tool trong **Python Tool Vault**, đề xuất kế hoạch hồ sơ **HITL #1** (dừng chờ duyệt tay), gọi cổng kiểm duyệt tự học **`review_learning_governance` (`SK-18`)**, và tối ưu/sửa lỗi/rollback Python tool **`optimize_or_repair_python_tool` (`SK-19`)**.
- **Self-Growing Python Tool Vault v2 (`10` builtin ISO tools + `call_tool`):** AI tự viết, kiểm định bắt buộc **100% AST Whitelist** (chặn `ast.Pow` mũ `> 10.000`, nhân lặp `> 1.000.000`, giới hạn RAM subprocess) + **100% unit tests**, lưu lịch sử `python_tool_versions` (**Champion vs Challenger** + **rollback 1 chạm**), ghi `tool_failure_events` ẩn PII, hỗ trợ **Python gọi Python** (chống cycle, độ sâu `≤ 4`), tự cách ly `quarantined` sau 3 lỗi liên tiếp và sửa lỗi có trần `≤ 2` lượt/tool/ngày qua `SK-19` → `SK-18` → duyệt tay.
- **Corrective RAG (`≤ 3` vòng) + Semantic Compliance Critic + `SK-17` Coherence Reviewer:** Tự viết lại truy vấn khi điểm RAG `< 0.45`, rà sót điều khoản/trích dẫn pháp lý bằng `gemini_flash`, và kiểm toán đồng nhất toàn hệ thống `0..100` điểm.
- **7 Kho RAG SQLite FTS5 + Hybrid Vector (`bge-m3` 1024-dim):** Khớp tiếng Việt không dấu (`remove_diacritics 2`), RRF + Standard/Clause/Year Boost, phạt & tự lọc nhiễu Mục lục dấu chấm (`.....`), biểu mẫu template, footer PDF lặp và trùng lặp hash ngay lúc nạp.
- **OCR PDF scan chống rớt batch:** Tự fallback model + retry exponential backoff, tự chia đôi lô trang (`8 → 4 → 2 → 1`) khi lỗi/rỗng/`MAX_TOKENS`, gỡ fence ```` ```markdown ````, báo cáo `last_ocr_report`, và **không khóa `drive_sync_registry`** nếu thiếu trang.
- **Trí nhớ dài hạn trực tiếp (`direct_long_term`):** Lưu vĩnh viễn sự kiện/quy ước quan trọng vào `client_long_term_memory` + nén nền khử mâu thuẫn + tra cứu FTS5 xuyên phiên cô lập theo `client_key` (giữ 7 kho RAG sạch). Hàng chờ `knowledge_staging_buffer` giữ duyệt tay thầm lặng cho `skill_patch`.
- **Telegram Gateway di động & Web SPA:** Long polling pure-`httpx`, Fail-Closed Allowlist, **nút inline duyệt HITL #1 ký HMAC-SHA256 (`≤ 64 bytes`)**, Voice-to-Action, `/stats`, `/memory`, `/import` file đính kèm, `/digest`.
- **Observability, Eval Harness & CI/CD:** 18 loại sự kiện JSONL Telemetry v2 (`latency_ms` + `prompt/completion/total_tokens`) tại `outputs/traces/YYYY-MM-DD.jsonl` (tự dọn quá `30` ngày, gồm `learning_governor`, `web_research`, `tool_evolution`, `python_tool_promote`, `python_tool_rollback`, `skill_shadow_eval`, `skill_scorecard`, `skill_rollback`, `code_advisor`, `housekeeping`), tùy chọn đẩy **Langfuse Cloud chuẩn OTLP/HTTP (`POST /api/public/otel/v1/traces`, kèm `gen_ai.usage.*`, 0 SDK nặng)**, Golden QA 30 câu + Shadow A/B 21 ca (`evals/skill_shadow_cases.yaml`), và GitHub Actions CI (`secret regex guard` + `compileall` + `pytest` + `rag_eval` + `SK-17`).

### Bản đồ tài liệu hướng dẫn
| Tài liệu | Mục đích sử dụng |
| :--- | :--- |
| [**`docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`**](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md) | **Sổ tay kỹ thuật đầy đủ nhất:** chi tiết 16 module Agents, 20 Skills (`v1.0.0`), 13 Chat Tools, Python Tool Vault v2 (`SK-19`), Eval-Gated Skill Evolution (`SK-15` v2), cổng kiểm duyệt `SK-18`, cố vấn mã nguồn chỉ-đọc `SK-20`, 61 REST/SSE APIs, 6 CLI scripts, lệnh Telegram, Langfuse OTLP/HTTP, 21 bảng DB (19 chính + 2 FTS5) & checklist triển khai/mở rộng Agent. |
| [**`services/crawler-worker/README.md`**](services/crawler-worker/README.md) | **Sidecar Crawler Worker (Giai đoạn 2 — Node.js / Crawlee):** hướng dẫn thu thập nguồn web/RSS/Sitemap/API **được cấp phép** (fail-closed allowlist, `robots.txt`, chống SSRF) đẩy về hàng chờ duyệt `SK-18` (tách khỏi lõi Python `< 120 MB`). |
| [**`AGENTS.md`**](AGENTS.md) | Quy ước rút gọn cho AI Coding Agents (Antigravity, Claude Code, Cursor, Codex, Copilot). |
| [**`docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md`**](docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md) | Prompt mẫu gửi cho AI ngoài chuẩn hóa `.md`/`.docx`/Google Docs + lệnh `import_curated_kb.py`. |
| [**`DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md`**](DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md) | Triển khai máy cá nhân 1 chạm (Ollama GTX 1650 + Hybrid Chat Gemini + Telegram + Cloudflare Tunnel). |
| [**`DEPLOY_RENDER_SUPABASE.md`**](DEPLOY_RENDER_SUPABASE.md) | Triển khai Cloud miễn phí (Vercel Static + Render Docker Free + Supabase PostgreSQL Pooler). |
| [**`DEPLOY_SPLIT_ARCHITECTURE.md`**](DEPLOY_SPLIT_ARCHITECTURE.md) | Kiến trúc tách đôi nâng cao (Vercel CDN + Railway / Google Cloud Run / Render Docker + LibreOffice). |
| [**`DEPLOY_VERCEL.md`**](DEPLOY_VERCEL.md) | Triển khai nhanh trên Vercel Serverless + Neon/Supabase PostgreSQL. |

---

## Mục Lục

1. [Cài Đặt, Chạy Nhanh & Bộ 4 Nút Nhấn 1 Chạm](#1-cài-đặt-chạy-nhanh--bộ-4-nút-nhấn-1-chạm)
2. [Cách Thức Hoạt Động Của Hệ Thống (2 Chế Độ Soạn Thảo, Chat & Tự Học)](#2-cách-thức-hoạt-động-của-hệ-thống-2-chế-độ-soạn-thảo-chat--tự-học)
3. [Hướng Dẫn Cấu Trúc Google Drive (3 Trụ Cột Chuẩn)](#3-hướng-dẫn-cấu-trúc-google-drive-3-trụ-cột-chuẩn)
4. [Hướng Dẫn Thiết Kế File Để AI Quét & Chuyển Sang Markdown Chính Xác](#4-hướng-dẫn-thiết-kế-file-để-ai-quét--chuyển-sang-markdown-chính-xác)
5. [Cấp Quyền Google Drive & Lấy Folder ID](#5-cấp-quyền-google-drive--lấy-folder-id)
6. [Pipeline Agents & Tổ Hợp Skills: Drive → Markdown → 7 Kho RAG](#6-pipeline-agents--tổ-hợp-skills-drive--markdown--7-kho-rag)
7. [Nạp Kho Tri Thức, Trí Nhớ Dài Hạn & Telegram Bot](#7-nạp-kho-tri-thức-trí-nhớ-dài-hạn--telegram-bot)
8. [Bản Đồ 7 Kho RAG, 20 Skills, 13 Chat Tools & Python Tool Vault](#8-bản-đồ-7-kho-rag-20-skills-13-chat-tools--python-tool-vault)
9. [Hướng Dẫn Chỉnh Sửa, Tùy Biến & Mở Rộng Dự Án](#9-hướng-dẫn-chỉnh-sửa-tùy-biến--mở-rộng-dự-án)
10. [Observability (JSONL + Langfuse OTLP), Eval Harness & CI/CD](#10-observability-jsonl--langfuse-otlp-eval-harness--cicd)
11. [Cấu Trúc Mã Nguồn & Cơ Sở Dữ Liệu](#11-cấu-trúc-mã-nguồn--cơ-sở-dữ-liệu)

---

## 1. Cài Đặt, Chạy Nhanh & Bộ 4 Nút Nhấn 1 Chạm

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

# 4b. Hoặc cài tự động chạy khi đăng nhập Windows (Task Scheduler — an toàn pin laptop, không giới hạn 72h)
.\scripts\install_autostart_task.ps1 -Action install -Mode local -StartNow -OpenBrowser
```

### 1.1. Bộ 4 nút nhấn `.bat` 1 cú đúp chuột (Windows)

| Tệp tại thư mục gốc | Tác dụng |
| :--- | :--- |
| [**`ISO_ON.bat`**](ISO_ON.bat) | Bật chế độ **Local** (`Ollama + FastAPI Web UI + Telegram Bot`) và tự mở http://localhost:8000 *(đồng thời dùng để chuyển từ Tunnel về lại Local)*. |
| [**`ISO_OFF.bat`**](ISO_OFF.bat) | **Shut down sạch** toàn bộ (`FastAPI + Bot + Cloudflare Tunnel + Ollama`, xóa `tunnel_url.txt` cũ) để giải phóng 100% RAM/VRAM — **giữ nguyên** lịch tự chạy khi mở máy sau. |
| [**`ISO_TOGGLE.bat`**](ISO_TOGGLE.bat) | **Công tắc 1 chạm:** đang chạy → shut down sạch; đang tắt → bật + tự mở http://localhost:8000. |
| [**`ISO_TUNNEL.bat`**](ISO_TUNNEL.bat) | Bật **Cloudflare Tunnel (HTTPS công khai)**, tự copy link `https://*.trycloudflare.com` vào Clipboard và **cảnh báo đỏ nếu `ACCESS_PASSWORD` đang trống**. |

**Lệnh quản lý Task Scheduler mở rộng (PowerShell):**
```powershell
.\scripts\install_autostart_task.ps1 -Action status     # Xem trạng thái Task, /health, Ollama & Tunnel URL
.\scripts\install_autostart_task.ps1 -Action stop       # Shut down sạch (thêm -KeepOllama nếu muốn giữ Ollama)
.\scripts\install_autostart_task.ps1 -Action restart    # Khởi động lại nhanh (~5s sau khi sửa .env / code)
.\scripts\install_autostart_task.ps1 -Action pause      # Shut down sạch + tạm ngắt tự chạy khi mở Windows
.\scripts\install_autostart_task.ps1 -Action resume     # Bật lại tự chạy khi mở Windows + chạy ngay
.\scripts\install_autostart_task.ps1 -Action uninstall  # Gỡ hoàn toàn Task Scheduler
```

> **Lưu ý chọn chế độ AI trong `.env`:**
> - **Hybrid (Khuyên dùng trên máy cá nhân):** `LLM_PROVIDER=ollama`, `CHAT_LLM_PROVIDER=gemini`, `GEMINI_MODEL_FLASH=gemini-2.5-flash`, `GEMINI_FALLBACK_MODELS=gemini-2.5-flash,gemini-4-hydrogen` *(tạo embedding `ollama:bge-m3` 0đ đồng nhất, chat & `CLONE_TEMPLATE` tự dùng Cloud Gemini 22,000 ký tự, không đụng `429` quota)*.
> - **100% Cloud Gemini (Vercel / Render / Cloud Run):** `LLM_PROVIDER=gemini`, `CHAT_LLM_PROVIDER=auto`.
> - **100% Local Offline (0đ API):** `LLM_PROVIDER=ollama`, `CHAT_LLM_PROVIDER=ollama`.
> - **Không dùng `.0` trong ID Gemini 4:** Google API dùng `gemini-4-hydrogen` *(hệ thống cũng tự chuẩn hóa nếu bạn lỡ gõ `gemini-4.0-hydrogen`)*.

---

## 2. Cách Thức Hoạt Động Của Hệ Thống (2 Chế Độ Soạn Thảo, Chat & Tự Học)

### 2.1. Hai chế độ soạn thảo hồ sơ ISO ở Web UI — Tab 2

| Tiêu chí | `drive_template_clone` *(Mặc định trên Web UI — Phương án A)* | `hls_scratch` *(Mặc định API — Khung chuẩn HLS)* |
| :--- | :--- | :--- |
| **Cách lập kế hoạch (`SK-03`)** | Quét cây Drive (`max_depth=10`, `max_files=300`) lấy **toàn bộ `.docx` thật** trong `02_He_Thong_ISO_Don_Le/<Chuan>_<Nam>/` *(hoặc thư mục chỉ định ở `fTemplateFolder`)*, tự bỏ `~$*` & `.tmp`. | Sinh khung tích hợp **7 tài liệu chuẩn HLS** (`QD`, `ST`, `QT-01`, `QT-02`, `QT-SX`, `DT-01`, `DT-02`), tự lược bỏ quy trình trùng khi chọn ≥ 2 chuẩn. |
| **Duyệt HITL #1** | Hiển thị đường dẫn `Mẫu Drive` từng file + **checkbox chọn/bỏ chọn từng file** (khuyên chạy **10–15 file/lượt** để tránh chạm quota `429`). | Duyệt danh mục + bảng lược bỏ trùng lặp IMS trước khi chạy. |
| **Cách xử lý `.docx`** | **Clone nguyên file `.docx` gốc** (`docx_template_tailor.py`): giữ nguyên 100% font, viền bảng, ô gộp, Header/Footer, TextBox `w:txbxContent`, field `PAGE`/`NUMPAGES`, nhãn đậm trước `:`. LLM lập `TemplateEditPlan` *(đọc tới `22,000` ký tự / `360` slot)* + lớp thay thế deterministic an toàn phía sau. | AI sinh JSON `DocumentAST` (tham khảo tới `4,000` ký tự mẫu + RAG + `research_brief_vi`), `TCVN6909DocxEngine` dựng lại file Word A4 chuẩn 4 cấp mục & Landscape. |
| **Kiểm duyệt QA (`SK-10`)** | Đọc text **trực tiếp từ file `.docx` đã clone**: bắt cứng lỗi rò rỉ tên công ty cũ (`error` → tự retry) & lỗi mã TCVN 6909; **hạ lỗi lề/banner tùy chỉnh thành `warning`** để bảo toàn bố cục gốc; cho phép chuẩn đã khai báo (VD: `ISO 9001:2026`) và ký hiệu biểu mẫu Word (`□`, `«»`, `☑`, `✓`). | Kiểm định đủ 3 tầng cứng (chống rò rỉ, XML A4/Margins/Banner/TCVN 6909, Semantic QA & Visual QA nếu có LibreOffice). |
| **Đầu ra & ZIP** | Lưu SQLite/PostgreSQL + đĩa, giữ nguyên cây thư mục con (VD: `ISO_9001_2026/03. TL Nghiep vu/01. Van phong/...`) trong `bundle.zip`. *(Nếu không thấy thư mục mẫu `.docx`, tự fallback sang `hls_scratch`.)* | Gom vào các thư mục chuẩn `01_Quyet_Dinh_Va_So_Tay/`, `02_Quy_Trinh_Tich_Hop/`, `05_Dao_Tao_Danh_Gia_Noi_Bo/`... |

```mermaid
flowchart TD
    IN["Tab 2: Hồ sơ 3 Khối\n(Khối A/B/C + Org PDF + Lưu đồ)"] --> INT["SK-01: intake_agent\nChuẩn hóa & kiểm tra trường"]
    INT --> BOSS["SK-03: boss_agent\nQuét Drive Tree-First (max_depth=10)"]
    BOSS --> HITL1{"Cổng duyệt HITL #1\n(Tick chọn file muốn xuất)"}
    HITL1 -->|Phê duyệt từng file| RTE["SK-02 + SK-04: drive_router_agent\nGhim mẫu Drive & truy xuất 7 kho RAG"]
    RTE --> SUB["Bounded Sub-Agents\nCorrective RAG <= 3 vòng"]
    SUB --> SPEC{"Chế độ soạn thảo?"}
    SPEC -->|drive_template_clone| CLONE["specialist_agents + docx_template_tailor\nTemplateEditPlan -> Clone & Patch XML gốc"]
    SPEC -->|hls_scratch| AST["specialist_agents + TCVN6909DocxEngine\nDocumentAST -> Render Word chuẩn A4"]
    CLONE --> QA["SK-10: qa_critic_agent\nLeakage + TCVN 6909 + Semantic + Visual"]
    AST --> QA
    QA -->|Lỗi cứng, retry < 3| SPEC
    QA -->|Sửa đạt sau retry >= 1| SK15["SK-15: skill_reflector\nĐề xuất skill_patch -> Staging duyệt tay"]
    QA -->|Đạt / Hết vòng| OUT["Lưu DB + bundle.zip + Google Drive (tùy chọn)"]
```

### 2.2. Chu trình Chat / Telegram & Cơ chế tự học có cổng kiểm duyệt (`SK-18`)
1. **Hội thoại 2 kênh (Web Tab 1 & Telegram):** Mọi câu hỏi đi qua `chat_memory_agent` (`SK-11`) — nạp `hot memory` (`client_long_term_memory` + tóm tắt phiên + FTS5 xuyên phiên), gọi tự chủ tối đa `4` vòng trên **12 Chat Tools** (RAG, Drive, Python Sandbox, Python Tool Vault, đề xuất `HITL #1`, và `review_learning_governance`).
2. **5 vòng lặp tự học đi qua cổng kiểm duyệt `SK-18` (Learning Governor Gatekeeper):**
   - **Trí nhớ khách hàng (`direct_long_term`):** tự trích & nén quy tắc/sở thích vào `client_long_term_memory` (cô lập theo `client_key`, không trộn vào 7 kho RAG).
   - **Tự mở rộng công cụ (`python_tool_vault`):** AI tự viết tool Python mới → chỉ thành `verified` khi qua **100% AST Whitelist + 100% unit test**; tự `quarantined` sau 3 lỗi runtime liên tiếp.
   - **Template Field-Mapping Cache (`template_slot_maps`):** tự ghi nhớ bản đồ slot theo `template_sha256` sau mỗi file `.docx` clone thành công — **tái sử dụng 0-token** cho khách hàng thứ 2+ và làm lớp fallback an toàn khi gặp `429`.
   - **DOCX Edit-Delta Learner (`docx_edit_delta.py` + `POST /api/v1/learning/edit-delta` + Web UI Tab 3):** ngay trên **Tab 3**, bạn có thể tải cặp `.docx` *(bản bạn đã duyệt + bản AI xuất ra, hoặc nhập `Task ID` + `doc_code` để tự lấy bản AI từ DB)*; hệ thống so diff, **tự ẩn PII** (tên công ty/MST/email/SĐT), cập nhật `template_slot_maps` và lọc cứng qua `SK-18`.
   - **Vá kỹ năng gộp trùng (`SK-15` → `knowledge_staging_buffer`) + Bảng điều khiển kiểm duyệt `SK-18` trên Tab 3:** tự gộp `skill_patch` trùng nguyên nhân gốc theo `root_cause_hash` (`occurrence_count`, chống spam Tab 3). Với `ENABLE_AUTO_LEARNING_GOVERNOR=true` *(mặc định)*, **`SK-18` tự chạy nhẹ ngay sau `SK-15`** *(không chạy lại Python Vault)* **và tự chạy đầy đủ mỗi ngày lúc `08:30` trong `api/scheduler.py`** *(thầm lặng, trước khi gửi Telegram digest)*; ngoài ra bạn có thể bấm **«Chạy kiểm duyệt SK-18 ngay»**, xem lịch sử `learning_audit_reports` & danh sách `template_slot_maps` ngay trên **Tab 3**. Rulebook [`configs/learning_governance_rules.yaml`](configs/learning_governance_rules.yaml), chính sách [`knowledge_base/05_doc_control_and_ims/learning_governance_policy.md`](knowledge_base/05_doc_control_and_ims/learning_governance_policy.md) và 5 tool nội bộ **chặn cứng Knowledge Poisoning** *(VD: cấm nhầm `ISO 9001:2026`)*, Prompt Injection, rò rỉ Secret/PII, leo thang Frontmatter; mặc định `allow_auto_apply_low_risk=False`, **tuyệt đối không tự sửa `SK-10`/`SK-15`/`SK-17`/`SK-18`**, và gửi báo cáo `HandoffMessage` về Agent mẹ (`boss_agent`).

---

## 3. Hướng Dẫn Cấu Trúc Google Drive (3 Trụ Cột Chuẩn)

Để các AI Agents phân biệt chính xác **tài liệu mẫu (template)**, **tiêu chuẩn/phương pháp ISO**, và **văn bản pháp luật Việt Nam đang có hiệu lực** — đồng thời ngăn chặn trộn tên công ty mẫu cũ hoặc luật hết hiệu lực vào kho RAG — hãy tổ chức thư mục gốc trên Google Drive theo đúng **3 Trụ cột + 2 Vùng cách ly**:

### 3.1. Sơ đồ cây thư mục chuẩn

```text
ISO_AGENT_ROOT/                                          <-- Copy Folder ID dán vào GDRIVE_ROOT_FOLDER_ID / Web UI
│
├── 01_TAI_LIEU_MAU_TEMPLATES/                           [TRỤ CỘT 01 — asset_role: template]
│   │                                                    (Chỉ dùng cho Drive Navigator tái sử dụng khung biểu mẫu;
│   │                                                     mặc định KHÔNG trộn vào kho RAG để chống rò rỉ tên DN mẫu cũ)
│   ├── 01_He_Thong_IMS_Tich_Hop/                        (Sổ tay IMS, QT Kiểm soát TL/HS, QT ĐGNB, KPH-HĐKP...)
│   ├── 02_He_Thong_ISO_Don_Le/                          (VD: ISO_9001_2026/, ISO_14001_2026/, ISO_45001_2018/... hỗ trợ lồng sâu 10 cấp!)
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

### 3.2. Quy tắc đặt tiền tố tên tệp (Naming Convention)

Đặt tên **không dấu, nối bằng dấu gạch dưới `_`**:

| Trụ cột | Tiền tố khuyên dùng | Ví dụ chuẩn | Vai trò & Kho RAG đích |
| :--- | :--- | :--- | :--- |
| **Trụ cột 01 — Mẫu** | `ST_`, `QT_`, `HD_`, `BM_`, `DT_`, `HS_` | `QT_IMS_01_Kiem_Soat_Tai_Lieu.docx` | `template` — giữ riêng cho Drive Navigator (`role_filter="template"`), **không** trộn vào RAG chuẩn |
| **Trụ cột 02 — Tiêu chuẩn & PP** | `TC_`, `PP_` | `TC_ISO_9001_2015_He_Thong_QLCL.pdf` | `standard_methodology` → **Kho 1 → Kho 6** |
| **Trụ cột 03 — Pháp luật VN** | `LUAT_`, `ND_`, `TT_`, `QD_` | `LUAT_72_2020_QH14_Bao_Ve_Moi_Truong.docx` | `vietnam_law` → **Kho 7 (`kb_vietnam_laws`)** |
| **Trụ cột 03 — QCVN** | `QCVN_` | `QCVN_16_2023_BXD_Vat_Lieu_Xay_Dung.pdf` | `vietnam_law` → **Kho 3 (`kb_conformity_regulations`)** |
| **Hết hiệu lực** | Chuyển vào `_HET_HIEU_LUC/` | `_HET_HIEU_LUC/TCVN_5603_2008_Cu.pdf` | `ignored` — loại trừ tuyệt đối |

**Tự động lọc rác:** Mọi file khóa/tạm MS Office (`~$*.docx`, `~WRL*.tmp`, `*.bak`, `*.lock`, `Thumbs.db`) đều tự động gắn `asset_role = "ignored"` trong `classify_drive_asset_role()`. **Lưu ý:** định dạng cũ `.doc`/`.xls` (Office 97–2003) cần mở bằng Word/Google Docs và lưu lại thành `.docx`/`.xlsx` để chế độ Clone In-Place đọc được.

---

## 4. Hướng Dẫn Thiết Kế File Để AI Quét & Chuyển Sang Markdown Chính Xác

| Định dạng gốc | Khuyến nghị chuẩn bị | Bộ chuyển đổi áp dụng (`SK-14` + `SK-13`) |
| :--- | :--- | :--- |
| **Word `.docx` & Google Docs** *(Khuyên dùng)* | Dùng Style `Heading 1–4`, bảng Word chuẩn (dòng 1 là tiêu đề cột), mã **Unicode dựng sẵn (TCVN 6909:2001)**, tránh font cũ `.VnTime`/VNI. | `python_docx_structured_md` — bảo toàn thứ tự heading, đoạn, bullet & bảng Markdown `\| ... \|`. |
| **Excel `.xlsx` & Google Sheets** | Đặt tên Sheet rõ nghĩa; dòng 1 là hàng tiêu đề cột duy nhất. | `openpyxl_structured_md` — mỗi Sheet thành 1 mục `## Sheet: <Tên>` + Markdown Table. |
| **PDF có lớp chữ** | Ưu tiên PDF xuất từ Word / Cổng Pháp luật Quốc gia (`≥ 120 ký tự/trang`, giữ Local 0đ). | `docling_markdown` *(Docker full)* → `pymupdf_structured_md` → `pypdf_structured_md`. |
| **PDF scan ảnh / dấu đỏ** | Scan ≥ 200 DPI, trang thẳng; hỗ trợ file dài tới ~320 trang (`max_batches=40`, mặc định 8 trang/lô). | `gemini_native_pdf_ocr_md` — **Agent 9 (`SK-14`)** tự chuyển sang Gemini Vision ngay cả khi chạy Ollama; có **retry backoff**, **tự chia đôi lô `8→4→2→1`**, gỡ fence ```` ```markdown ```` và báo cáo trang thiếu `ocr_missing_pages`. |
| **Markdown `.md` / `.txt`** | Khuyên dùng kèm YAML Frontmatter (`target_bucket`, `doc_code`, `source_title`, `keywords`). | `native_markdown` / `text_to_structured_md` — nạp thẳng độ chính xác 100%. |

**Cần tránh:** File đặt mật khẩu, định dạng Office cũ `.doc`/`.xls`, ảnh chụp bảng chèn trong Word, để lẫn văn bản hết hiệu lực ngoài `_HET_HIEU_LUC/`, hoặc giữ tên công ty khách hàng cũ trong file mẫu (nên dùng `[TÊN CÔNG TY]`, `[ĐỊA CHỈ NHÀ XƯỞNG]`, `[PHẠM VI ÁP DỤNG]`).

---

## 5. Cấp Quyền Google Drive & Lấy Folder ID

Hệ thống đọc Google Drive qua **Google Drive API v3** (`src/tools/drive_tree_tools.py`, dùng `httpx` + `google-auth`):

1. **Tạo Service Account** trên Google Cloud Console → bật **Google Drive API** → tạo khóa JSON (`client_email`, `private_key`).
2. **Chia sẻ thư mục `ISO_AGENT_ROOT/`** cho `client_email` với quyền **Viewer** *(và tùy chọn quyền **Editor** cho riêng `99_DU_AN_KHACH_HANG_DAU_RA/` nếu muốn upload đầu ra)*.
3. **Điền biến môi trường chuẩn trong `.env`** *(hoặc Dashboard Render / Railway / Vercel)*:
   - `GDRIVE_AUTH_MODE=service_account` *(chạy offline mẫu dùng `local`, OAuth máy cá nhân dùng `oauth2`)*
   - `GDRIVE_SERVICE_ACCOUNT_PATH=secrets/service_account.json` *(chạy cục bộ — **tuyệt đối không commit**)* **hoặc** `GDRIVE_SERVICE_ACCOUNT_JSON=<chuỗi JSON 1 dòng hoặc base64>` *(trên Cloud; nếu điền nhầm đường dẫn file `.json`, code cũng tự nhận diện an toàn)*.
   - `GDRIVE_ROOT_FOLDER_ID=<Folder ID nằm cuối link https://drive.google.com/drive/folders/FOLDER_ID>`
   - `GDRIVE_OUTPUT_FOLDER_ID=<Folder ID đầu ra, tùy chọn>`
   - Bạn cũng có thể **dán thẳng URL thư mục Google Drive** vào **Tab 3** trên Web UI mà không cần sửa `.env`.

---

## 6. Pipeline Agents & Tổ Hợp Skills: Drive → Markdown → 7 Kho RAG

```mermaid
flowchart LR
    GD["Google Drive\n3 Trụ cột + 2 Vùng cách ly"] --> SK02["SK-02: drive_router_agent\nQuét cây Tree-First & asset_role"]
    SK02 -->|template| TPL["Giữ riêng làm Khung Mẫu\n(không trộn RAG)"]
    SK02 -->|standard & law| SK14["SK-14: Modality Router\nChữ -> Local 0đ | Scan -> Gemini OCR"]
    SK14 --> SK13["SK-13: drive_markdown_agent\nDOCX/XLSX/PDF/OCR (8->4->2->1)\nTCVN 6909 + YAML Frontmatter"]
    SK13 --> FLT["filter_noisy_rag_chunks\nLọc Mục lục, '---', footer, trùng"]
    FLT --> SK04["SK-04: Ingestion & RAG Router\n7 Kho + FTS5 + bge-m3 1024-dim\nKhông khóa sync nếu OCR thiếu trang"]
    SK04 --> DB[("SQLite WAL / PostgreSQL\nrag_chunks + rag_chunks_fts")]
    CHAT["Web & Telegram Chat\nSK-11 (12 Tools)"] --> LTM["Trí nhớ Dài hạn trực tiếp\nclient_long_term_memory + FTS5"]
    QA["QA Critic & SK-17\nSK-10 / SK-15 / SK-17"] -->|skill_patch gộp trùng| STG["Hàng chờ kiểm duyệt\nknowledge_staging_buffer"]
    STG --> SK18["SK-18: Learning Governor\nChặn Poisoning/PII/Secret + Handoff boss_agent"]
    SK18 -->|Người dùng duyệt| SKM["skills/*.md\n(khóa SHA-256 + backup _history)"]
```

- **Lọc nhiễu tự động lúc nạp (`filter_noisy_rag_chunks`):** Tự loại bỏ chunk chỉ là dấu phân cách (`---`), Mục lục dấu chấm (`> 22%` dấu `.` hoặc `≥ 3` cụm `.....`), footer PDF lặp/bản quyền ngắn (`< 120` ký tự), và khử trùng lặp hash trong cùng file.
- **Bảo vệ chống khóa & chống ghi đè ngược khi OCR thiếu trang:** Nếu PDF scan bị rớt bất kỳ trang nào sau khi đã fallback + chia nhỏ xuống từng 1 trang, `drive_sync_registry` **không** ghi nhận hoàn tất (gắn `ocr_is_complete: false` + `ocr_missing_pages` + `ocr_warning`) để lần đồng bộ kế tiếp tự chạy bù; đồng thời nếu kho RAG **đã có bản cũ đầy đủ hơn** (`ocr_mới < 90%` tổng số ký tự cũ), `ingestion.py` **tự bỏ qua ghi đè** để không bao giờ làm mất dữ liệu khi gặp `429`.

---

## 7. Nạp Kho Tri Thức, Trí Nhớ Dài Hạn & Telegram Bot

### 7.1. Bốn cách nạp tài liệu vào 7 Kho RAG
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

### 7.2. Trí nhớ dài hạn trực tiếp (`CHAT_MEMORY_MODE=direct_long_term`)
- **Mặc định từ v0.3.0:** Không còn lưu tạm 7 ngày hay nhắc duyệt gây phiền. Thông tin cá nhân/doanh nghiệp, sở thích và quy tắc quan trọng được lưu thẳng vào **`client_long_term_memory`** (tối đa 80 mục/khách hàng, tự hợp nhất & giải quyết mâu thuẫn ở nền bằng daemon thread khi đạt mốc `≥ 10` mục), toàn bộ hội thoại lập chỉ mục **SQLite FTS5** xuyên phiên (cô lập tuyệt đối theo `client_key`). **7 kho RAG luôn giữ sạch** chỉ chứa tài liệu/luật gốc bạn nạp.
- Hàng chờ `knowledge_staging_buffer` vẫn được giữ ở chế độ **duyệt tay thầm lặng (Tab 3 / `/digest`)** cho các đề xuất vá kỹ năng **`skill_patch`** do `SK-15` / `SK-17` tạo ra. *(Nếu muốn bật lại chế độ tạm 7 ngày cho chat, đặt `CHAT_MEMORY_MODE=staging_7d` trong `.env`.)*

### 7.3. Lệnh nhanh trên Telegram Gateway (`@your_bot`)
- `/start`, `/help` — Giới thiệu & hướng dẫn nhanh.
- `/stats` — Thống kê số chunks & số file trên 7 kho RAG (đánh dấu `[mỏng]` nếu `< 10` chunks).
- `/memory` | `/memory del <số>` | `/memory clear` — Xem, xóa 1 mục hoặc xóa toàn bộ trí nhớ dài hạn của riêng bạn.
- `/import` *(kèm file đính kèm)* — Nạp thẳng vào 1 trong 7 kho RAG.
- `/digest` — Xem & duyệt các bản vá `skill_patch` đang chờ bằng nút inline ký HMAC-SHA256.
- **Tin nhắn thoại (Voice-to-Action):** Tự phiên âm bằng Gemini Audio rồi đưa thẳng vào Chat Agent.
- **Nút inline HITL #1:** Khi AI lập kế hoạch nháp qua tool `propose_iso_plan_hitl1`, bot tự gắn cặp nút `[Duyệt chạy xuất hồ sơ]` / `[Hủy kế hoạch]` ký HMAC-SHA256 (`≤ 64 bytes`, chống giả mạo & hết hạn).

---

## 8. Bản Đồ 7 Kho RAG, 20 Skills, 13 Chat Tools & Python Tool Vault

> Xem tham số chi tiết, payload mẫu JSON và toàn bộ 61 REST endpoints trong [**`docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`**](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md).

### 8.1. 7 Kho Tri Thức Phân Luồng (`configs/knowledge_buckets.yaml`)

| # | Mã Kho (`bucket_id`) | Thư mục nguồn cục bộ | Nội dung & Phạm vi tri thức |
| :-: | :--- | :--- | :--- |
| 1 | `kb_iso_standards` | `knowledge_base/01_iso_standards` | Tiêu chuẩn ISO 9001, 14001, 45001, 22000, HACCP, 13485, 17025, 27001, SA 8000... |
| 2 | `kb_productivity_tools` | `knowledge_base/02_productivity_tools` | 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools |
| 3 | `kb_conformity_regulations` | `knowledge_base/03_conformity_regulations` | QCVN, TCVN sản phẩm, phương thức đánh giá sự phù hợp PT1–PT8, dấu CR/CS |
| 4 | `kb_training_audit` | `knowledge_base/04_training_audit` | Đào tạo nhận thức chung, ĐGNB theo ISO 19011:2018, checklist & đề thi |
| 5 | `kb_doc_control_and_ims` | `knowledge_base/05_doc_control_and_ims` | Cấu trúc bậc cao HLS/Annex SL, mã hiệu & ma trận tích hợp IMS |
| 6 | `kb_formatting_tcvn6909` | `knowledge_base/06_formatting_tcvn6909` | Chuẩn bộ mã tiếng Việt TCVN 6909:2001, lề A4, đề mục `A./I./1./a.`, Banner |
| 7 | `kb_vietnam_laws` | `knowledge_base/07_vietnam_laws` | Luật, Nghị định (`NĐ-CP`), Thông tư (`TT-...`) Việt Nam còn hiệu lực |

### 8.2. 20 Markdown Skills (`skills/01..20-*.md`, `version: "1.0.0"`)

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
| `SK-11` | `11-conversational-memory-assistant.md` | `chat_memory_agent` | `flash` | Trợ lý Web/Telegram 2 tầng tri thức, trí nhớ dài hạn & **13 công cụ tự chủ** |
| `SK-12` | `12-knowledge-curation-staging.md` | `chat_memory_agent` | `flash` | Quản lý hàng chờ duyệt tay (`skill_patch` & tùy chọn `staging_7d`) |
| `SK-13` | `13-drive-to-markdown-knowledge-pipeline.md` | `drive_markdown_agent` | `flash` | Chuyển DOCX/XLSX/PDF/OCR → Markdown chuẩn TCVN 6909 + YAML Frontmatter |
| `SK-14` | `14-modality-detection-and-llm-routing.md` | `llm_modality_router_agent` | `flash` | Nhận diện định dạng file: văn bản giữ Local 0đ, PDF scan tự chuyển Gemini OCR |
| `SK-15` | `15-skill-reflection-curation.md` | `skill_reflector` | `flash` | Tự rút bài học sau khi QA vượt lỗi (`retry_count ≥ 1`), đề xuất `skill_patch` |
| `SK-16` | `16-programmatic-data-analysis.md` | `specialist_productivity` | `flash` | Phân tích dữ liệu & tính toán định lượng trong Sandbox AST / Docker cô lập |
| `SK-17` | `17-system-coherence-reviewer.md` | `coherence_reviewer_agent` | `flash` | Kiểm toán đồng nhất 4 chiều (`0..100` điểm): Skills ↔ Tools ↔ Vault ↔ RAG ↔ Telemetry |
| `SK-18` | `18-learning-governor-gatekeeper.md` | `learning_governor_agent` | `flash` | Cổng kiểm duyệt tự học: chặn Poisoning/Injection/Secret/PII, kiểm định Python AST+Sandbox, báo cáo `HandoffMessage` về `boss_agent` |
| `SK-19` | `19-python-tool-optimizer-repair.md` | `python_tool_optimizer_agent` | `pro` | Tối ưu & tự sửa lỗi Python Tool Vault (Champion vs Challenger, trần `≤ 2` lượt/tool/ngày, đẩy Staging duyệt tay) |
| `SK-20` | `20-repo-health-code-advisor.md` | `code_advisor_agent` | `flash` | **CHỈ ĐỌC (0 ghi file):** quét AST chất lượng code, điểm nóng trace, parity cấu hình/tài liệu & ngân sách Vercel (`< 120 MB`) |

### 8.3. Tóm tắt 13 Chat Tools tự chủ (`SK-11`) & 10 Python Vault Tools dựng sẵn
- **13 Chat Tools (Gemini Native Function Calling, `ENABLE_CHAT_TOOL_CALLING=true`):** `search_knowledge_base`, `search_long_term_memory`, `save_memory_fact`, `forget_memory_fact`, `inspect_google_drive_tree`, `fetch_drive_template_preview`, `run_python_analysis`, `list_python_tools`, `run_saved_python_tool`, `register_python_tool`, `propose_iso_plan_hitl1`, `review_learning_governance`, `optimize_or_repair_python_tool`.
- **10 Built-in Python Vault Tools (`python_tool_vault`, `status='verified'`):** `calc_defect_rate_ppm`, `calc_process_capability_cpk`, `calc_pareto_80_20`, `calc_5s_audit_score`, `calc_oee_availability_perf_qual`, `calc_hira_risk_matrix`, `calc_fmea_rpn_ap`, `calc_six_sigma_dpmo`, `calc_iso19011_audit_mandays`, `calc_aql_sampling_2859`. Tool mới AI tự tạo **chỉ tự kích hoạt `verified` khi pass 100% AST Whitelist + 100% unit tests trong Sandbox**, hỗ trợ gọi lồng nhau qua `call_tool("ten_tool", payload)` (chống cycle, độ sâu `≤ 4`), lưu lịch sử `python_tool_versions` (rollback 1 chạm), và tự cách ly `quarantined` sau `3` lỗi runtime liên tiếp.

---

## 9. Hướng Dẫn Chỉnh Sửa, Tùy Biến & Mở Rộng Dự Án

| Bạn muốn chỉnh sửa / mở rộng gì? | Tệp cần sửa | Sau khi sửa cần làm gì? |
| :--- | :--- | :--- |
| **Đổi model AI, fallback, bật/tắt Telegram, Langfuse, mật khẩu Web** | `.env` *(tham khảo [`.env.example`](.env.example))* | Chạy `.\scripts\install_autostart_task.ps1 -Action restart` |
| **Sửa hướng dẫn / SOP / quy tắc ràng buộc của Agent** | `skills/01..20-*.md` *(chỉ sửa phần thân Markdown, giữ nguyên YAML Frontmatter hoặc cập nhật đúng schema; hoặc duyệt bản vá ở Tab 3)* | Tự nhận ở lượt chạy tiếp theo (chạy `run_coherence_review.py` để kiểm tra `0` ghost tools) |
| **Tinh chỉnh quy tắc kiểm duyệt tự học `SK-18`** | [`configs/learning_governance_rules.yaml`](configs/learning_governance_rules.yaml) & [`knowledge_base/05_doc_control_and_ims/learning_governance_policy.md`](knowledge_base/05_doc_control_and_ims/learning_governance_policy.md) | Chạy `uv run python scripts/run_learning_governor.py --trigger cli --no-auto-reject` |
| **Thêm bộ biểu mẫu `.docx` mẫu mới cho chế độ Clone** | Tải thẳng lên Google Drive vào `01_TAI_LIEU_MAU_TEMPLATES/02_He_Thong_ISO_Don_Le/<CHUAN>_<NAM>/` *(chuyển `.doc` → `.docx`, tối đa 10 cấp & 300 file)* | Không cần sửa code — bấm **Bước 1 (HITL #1)** ở Tab 2 là tự quét thấy |
| **Thêm tiêu chuẩn mới vào danh sách tick ở Tab 2** | `MGMT_OPTIONS` trong [`public/app.js`](public/app.js) *(và thêm mã số vào `_KNOWN_STD_CODES` trong [`src/knowledge/rag_pipeline.py`](src/knowledge/rag_pipeline.py) + `_KNOWN_DRIVE_STD_CODES` trong [`src/tools/drive_tree_tools.py`](src/tools/drive_tree_tools.py))* | Bấm **`Ctrl + F5`** trên trình duyệt + restart backend *(hoặc gõ nhanh ngay vào ô `fMgmtCustom` không cần sửa code)* |
| **Tinh chỉnh cách thay thế in-place `.docx` (placeholder, độ dài prompt, quy tắc viết hoa)** | [`src/formatting/docx_template_tailor.py`](src/formatting/docx_template_tailor.py) | Chạy `pytest -k test_option_a_template_clone` + restart backend |
| **Nới/siết quy tắc QA (ký hiệu cho phép, kiểm tra ngữ nghĩa, lề A4)** | [`src/formatting/tcvn6909_validator.py`](src/formatting/tcvn6909_validator.py), [`src/agents/qa_critic_agent.py`](src/agents/qa_critic_agent.py), `configs/formatting_tcvn6909.yaml` | Chạy `pytest -k "tcvn6909 or semantic"` + restart backend |
| **Thêm công cụ tính toán Python mới vào Vault** | Gọi `POST /api/v1/tools/python-vault` hoặc nhờ Chat AI gọi tool `register_python_tool` *(kèm ít nhất 1 unit test)* | Tự verify qua AST + Sandbox ngay lập tức, dùng lại được qua `call_tool()` |
| **Thêm Chat Tool mới hoặc REST API mới** | [`src/agents/chat_memory_agent.py`](src/agents/chat_memory_agent.py) + khai báo tên vào `skills/11-conversational-memory-assistant.md` / [`api/main.py`](api/main.py) | Chạy `pytest -v` & `run_coherence_review.py` để xác nhận `SK-11 live parity: OK` |
| **Nạp thêm văn bản luật / tiêu chuẩn / phương pháp vào 7 kho RAG** | Tab 3 Web UI, Telegram `/import`, hoặc `scripts/import_curated_kb.py` | Nếu có chunk lệch model embedding, chạy `scripts/reindex_embeddings.py --provider ollama --only-mismatched --backup` |

> **Quy tắc kiểm chứng trước khi commit / push:**
> ```powershell
> uv run python -m compileall -q src api scripts evals
> uv run --extra dev pytest -q
> uv run python evals/rag_eval.py --compare outputs/rag_baseline.json
> uv run python scripts/run_coherence_review.py --no-trace
> ```
> **Tuyệt đối không commit** `.env`, `secrets/*.json`, `data/*.db`, `data/*.bak_*` hay `outputs/`.

---

## 10. Observability (JSONL + Langfuse OTLP), Eval Harness & CI/CD

```powershell
# 1. Đánh giá RAG trên DB thật (chỉ đọc, 30 câu Golden QA) & lưu / so sánh baseline
uv run python evals/rag_eval.py
uv run python evals/rag_eval.py --save-baseline outputs/rag_baseline.json
uv run python evals/rag_eval.py --compare outputs/rag_baseline.json

# 2. Kiểm toán đồng nhất toàn hệ thống SK-17 (read-only trên RAG & skills/*.md)
uv run python scripts/run_coherence_review.py
uv run python scripts/run_coherence_review.py --seed-db --skip-rag-eval --no-trace --min-score 85 --fail-on-high
# 3. Kiểm duyệt tự học SK-18 (Learning Governor Gatekeeper)
uv run python scripts/run_learning_governor.py --trigger cli --no-auto-reject
uv run python scripts/run_learning_governor.py --trigger cli --json
```

- **Structured JSONL Telemetry v2 (`src/core/telemetry.py`):** Ghi 18 loại sự kiện (`chat_turn`, `workflow_plan`, `workflow_execute`, `workflow_doc`, `qa_critic`, `pdf_ocr`, `python_tool_run`, `coherence_review`, `learning_governor`, `web_research`, `tool_evolution`, `python_tool_promote`, `python_tool_rollback`, `skill_shadow_eval`, `skill_scorecard`, `skill_rollback`, `code_advisor`, `housekeeping`) kèm `latency_ms` & token counters vào `outputs/traces/YYYY-MM-DD.jsonl` (tự dọn file quá `TRACE_RETENTION_DAYS=30` ngày, không ghi raw secrets/tin nhắn riêng tư). Xem qua `GET /api/v1/observability/traces`.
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
  3. `pytest -v` (40 passed, 1 skipped — cô lập DB tạm).
  4. `rag_eval.py --seed-db --min-gate-acc 0.90 --min-routing-acc 0.85 --min-hit5 0.85`.
  5. `run_coherence_review.py --seed-db --skip-rag-eval --no-trace --min-score 85 --fail-on-high`.

---

## 11. Cấu Trúc Mã Nguồn & Cơ Sở Dữ Liệu

- `ISO_ON.bat`, `ISO_OFF.bat`, `ISO_TOGGLE.bat`, `ISO_TUNNEL.bat` — Bộ 4 nút nhấn 1 chạm trên Windows (bật Local + mở Web, shut down sạch gồm cả Ollama, toggle, mở Cloudflare Tunnel).

- `api/` — `main.py` (61 FastAPI endpoints, gồm nhóm `/api/v1/scheduler/housekeeping`, `/api/v1/tools/python-vault/*`, `/api/v1/learning/skills/*`, `/api/v1/learning/code-advisor/*`, `/api/v1/learning/web-*`), `index.py` (entry Vercel), `scheduler.py`, `gateways/` (`base_gateway.py`, `telegram_adapter.py`).
- `configs/` — `models.yaml`, `knowledge_buckets.yaml`, `formatting_tcvn6909.yaml`, `field_applicability.yaml`, `mcp_servers.yaml`, `learning_governance_rules.yaml`, `authorized_web_sources.yaml` *(allowlist fail-closed Giai đoạn 2)*.
- `skills/` — 20 tệp Markdown Skills (`SK-01` → `SK-20`, `version: "1.0.0"`); bản sao lưu vá/nén/rollback skill nằm tại `skills/_history/` (gitignored).
- `src/agents/` — 16 module agent: `intake_agent`, `drive_router_agent`, `boss_agent`, `sub_agent_runner`, `specialist_agents`, `formatter_agent`, `qa_critic_agent`, `chat_memory_agent`, `drive_markdown_agent`, `llm_modality_router_agent`, `skill_reflector`, `skill_evolution_engine`, `coherence_reviewer_agent`, `learning_governor_agent`, `python_tool_optimizer_agent`, `code_advisor_agent`.
- `src/core/` — `settings.py`, `state.py`, `llm_router.py`, `hardware_profiler.py`, `skill_loader.py`, `guardrails.py`, `telemetry.py`, `housekeeping.py`.
- `src/graphs/` — `main_workflow.py` (LangGraph `StateGraph`, HITL #1/#2, per-doc execution).
- `src/knowledge/` — `db_adapter.py` (SQLite WAL / PostgreSQL Pooler — 21 bảng: 19 chính + 2 FTS5), `ingestion.py`, `rag_pipeline.py`, `persistent_store.py`, `session_compressor.py`, `staging_memory.py`, `learning_store.py` (`template_slot_maps`, `learning_audit_reports`, `skill_metrics_snapshots`, `skill_failure_clusters`, `code_improvement_proposals`), `web_staging_bridge.py` (`web_crawl_registry` + SSRF/allowlist/SK-18 gate), `memory.py`.
- `src/tools/` — `drive_tree_tools.py`, `markdown_converter.py`, `multimodal_parsers.py`, `office_tools.py`, `sandbox_executor.py`, `python_tool_vault.py`.
- `src/formatting/` — `docx_template_tailor.py` *(clone & sửa `.docx` in-place giữ layout XML + TextBox + slot cache)*, `docx_edit_delta.py` *(học chênh lệch `.docx` đã duyệt, ẩn PII)*, `tcvn6909_validator.py`, `tcvn6909_docx_engine.py`, `org_chart_renderer.py`, `visual_preview.py`.
- `src/protocols/` — `a2a_server.py` (`/.well-known/agent.json`), `mcp_client.py`, `gdrive_mcp_server.py`.
- `scripts/` — `start_local_tunnel.ps1`, `install_autostart_task.ps1`, `import_curated_kb.py`, `reindex_embeddings.py`, `run_coherence_review.py`, `run_learning_governor.py`.
- `evals/` — `test_suite.py`, `golden_qa.yaml`, `rag_eval.py`.
- `public/` — Web SPA tĩnh 4 tab (`index.html`, `styles.css`, `app.js`, `config.js`).
- `ui/` — Giao diện Streamlit cục bộ tùy chọn (`uv sync --extra local-ui && uv run streamlit run ui/app.py`).
- `services/crawler-worker/` — Sidecar **Node.js / TypeScript (Crawlee)** Giai đoạn 2 tách biệt (loại khỏi Vercel/Python Docker), hỗ trợ `http_cheerio` / `sitemap` / `rss` / `json_api` / `playwright` chuẩn cho nguồn được cấp phép.
- `docs/` — `AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`, `EXTERNAL_AI_KB_INGESTION_PROMPT.md`.

**Cơ sở dữ liệu kép (`DualDatabaseAdapter` — 18 bảng chính + 2 bảng ảo SQLite FTS5 = 20 bảng):**
`conversations`, `conversation_messages` (+ `conversation_messages_fts`), `session_summaries`, `client_long_term_memory`, `client_projects`, `generated_documents`, `rag_chunks` (+ `rag_chunks_fts`), `drive_sync_registry`, `knowledge_staging_buffer`, `python_tool_vault`, `python_tool_versions`, `tool_failure_events`, `gateway_kv_state`, `template_slot_maps`, `learning_audit_reports`, `skill_metrics_snapshots`, `skill_failure_clusters`, `web_crawl_registry`.
