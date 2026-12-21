# ISO Agent Platform (v0.3.0) — Hệ Thống Multi-Agent AI Tự Tiến Hóa, Soạn Thảo Hồ Sơ ISO & Kho Tri Thức RAG (Chuẩn TCVN 6909:2001)

Hệ thống Multi-Agent AI xây dựng theo **Kiến trúc 6 Lớp (Blueprint v3.0 Hybrid — Self-Evolving Agentic Platform)**, chuyên trách tư vấn, phân tích số liệu và soạn thảo trọn bộ hồ sơ:
- **Hệ thống Quản lý Tiên tiến:** ISO 9001, 14001, 45001, 22000, HACCP, 13485, 17025, 27001, SA 8000... (hỗ trợ **tích hợp IMS / HLS Annex SL**, tự lược bỏ quy trình trùng lặp).
- **Công cụ cải tiến NSCL:** 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools (tính toán chính xác qua **Sandbox Python AST/Docker** & **Self-Growing Python Tool Vault**).
- **Đa Hợp chuẩn / Hợp quy:** TCVN, QCVN, phương thức đánh giá sự phù hợp PT1–PT8.
- **Đào tạo – Đánh giá nội bộ:** ISO 19011:2018, chương trình đào tạo, danh sách học viên, checklist.
- **Chuẩn hóa tiếng Việt 100%:** Bộ mã dựng sẵn **TCVN 6909:2001 (Unicode NFC)** & engine xuất Word `.docx` chuẩn A4/lề/phân cấp 4 tầng (`A. → I. → 1. → a.`)/Landscape Section/Banner Header-Footer.

### Điểm nổi bật hiện tại (`v0.3.0` + Self-Evolving v0.4 & Auto-Housekeeping)
- **Bám sát 100% file `.docx` mẫu gốc trên Drive (*Phương án A — Clone & Edit In-Place*):** Chế độ `drive_template_clone` (bật sẵn ở Mục 2, hỗ trợ cả fallback `hls_scratch` 7 file) tự quét cây Drive sâu tới **`max_depth=10`**, tối đa **`max_files=300` file `.docx`**, tự loại file khóa/tạm MS Office (`~$*`, `*.tmp`, `Thumbs.db`), giữ nguyên **100% layout XML gốc** (font, viền bảng, ô gộp `gridSpan`/`vMerge`, Header/Footer mọi section, TextBox/Shape `w:txbxContent`, field code `PAGE`/`NUMPAGES`, nhãn đậm trước `:`, chữ IN HOA tiêu ngữ), hỗ trợ **tick chọn/bỏ chọn từng file tại HITL #1** và giữ nguyên cây thư mục con khi xuất `bundle.zip`.
- **Hỗ trợ đa phiên bản tiêu chuẩn `2026` & tùy chỉnh tự do:** Sẵn checkbox `ISO 9001:2015`, `ISO 9001:2026`, `ISO 14001:2015`, `ISO 14001:2026`, `ISO 45001:2018`, `ISO 22000:2018`, `HACCP (TCVN 5603:2023)`, `ISO 13485:2017`, `ISO/IEC 17025:2017`, `ISO/IEC 27001:2022`, `ISO 50001:2018`, `SA 8000:2026`, `VietGAP (TCVN 11892-1:2026)` + ô nhập tự do `fMgmtCustom`; bộ khớp mẫu Drive & RAG tự bỏ dấu tiếng Việt, tách CamelCase, hiểu viết tắt ISO (`qd`/`qt`/`st`/`hdkppn`) và **ưu tiên đúng năm phiên bản**.
- **Tự khởi động Windows & Bộ 4 nút nhấn `.bat` 1 chạm:** `ISO_ON.bat`, `ISO_OFF.bat` *(shut down sạch cả FastAPI + Telegram Bot + Tunnel + Ollama giải phóng RAM/VRAM, giữ nguyên lịch boot)*, `ISO_TOGGLE.bat`, `ISO_TUNNEL.bat` + `scripts/install_autostart_task.ps1` (`install/start/stop/toggle/pause/resume/restart/status/uninstall`, auto-restart khi crash, không giới hạn 72h).
- **Hybrid AI linh hoạt + Circuit Breaker `429/503`:** Chạy tách biệt bộ não Chat Cloud mặc định **`gemini-2.5-flash`** *(chuỗi tự fallback `gemini-2.5-flash → gemini-4-hydrogen → Ollama Local`, tự chuẩn hóa alias `gemini-4.0-* → gemini-4-*`, **Circuit Breaker tự nghỉ `180s` sau `2` lỗi `429/503` liên tiếp** chống kẹt deadline)* song song với tác vụ nền **Ollama Local (`qwen2.5:7b` + `bge-m3`, 0đ API, `keep_alive=15m`)** hoặc 100% Cloud Gemini / 100% Local Offline.
- **18 Module Agent (`src/agents/`) & 24 Markdown Skills (`SK-01` → `SK-24`, `v1.0.0`):** Progressive Disclosure + khóa băm **SHA-256 YAML Frontmatter** chống leo thang đặc quyền (`apply_skill_patch_safely` + backup `skills/_history/` + **rollback 1 chạm**), **Eval-Gated Skill Evolution** (`SK-15` v2 gom cụm lỗi `≥ 2` + **Shadow A/B Replay** 21 ca + **Compaction** + **Scorecard `per-doc` / `final-pass` / `per-round`**), **Agent 13 (`SK-18` Learning Governor)**, **Agent 14 (`SK-19` Python Tool Optimizer & Auto-Repair)**, **Agent 15 (`SK-20` Read-Only Core Code Advisor — `0` ghi tệp mã nguồn)**, **Secretary Reporter** & **Form Builder (HITL #3)**.`
- **22 Công cụ tự chủ (Native Function Calling `≤ 4` vòng):** Tra cứu 9 kho RAG phân tầng 2 lớp, **2 tool SQL Multi-CTE Pháp lý** (`query_legal_vertical_and_matrix`, `audit_enterprise_legal_gap`), **5 tool Sales & HS-code** (`scan_product_hs_and_industry_codes`, `calculate_iso_quotation`, `search_sales_hs_catalog` dùng chung, `get_vietcombank_usd_rate`, `list_crm_companies`), tìm/lưu/xóa trí nhớ dài hạn, quét cây & xem trước mẫu Google Drive, chạy Sandbox Python, liệt kê/chạy/đăng ký tool trong **Python Tool Vault**, đề xuất kế hoạch hồ sơ **HITL #1** (dừng chờ duyệt tay), gọi cổng kiểm duyệt tự học **`review_learning_governance` (`SK-18`)**, tối ưu/sửa lỗi/rollback Python tool **`optimize_or_repair_python_tool` (`SK-19`)**, **vẽ biểu đồ báo cáo PNG (`render_chart_artifact`)**, và **xuất trực tiếp file Word `.docx` ngay trong Chat (`export_chat_docx`)**.
- **Self-Growing Python Tool Vault v2 (`10` builtin ISO tools + `call_tool`):** AI tự viết, kiểm định bắt buộc **100% AST Whitelist** (chặn `ast.Pow` mũ `> 10.000`, nhân lặp `> 1.000.000`, giới hạn RAM tiến trình con Windows JobObject / Linux `RLIMIT_AS` `384 MB`) + **100% unit tests**, lưu lịch sử `python_tool_versions` (**Champion vs Challenger** `N=5` + **rollback 1 chạm**), ghi `tool_failure_events` ẩn PII (trần `50`/tool), hỗ trợ **Python gọi Python** (chống cycle, độ sâu `≤ 4`), tự cách ly `quarantined` sau `3` lỗi liên tiếp và tự sửa tối đa **`≤ 2` lượt/tool/ngày** qua `SK-19` → `SK-18` → duyệt tay.
- **Tab 3 Diff & Governance Studio & Tab 5 Sales Console (Web SPA 5 tab):** Tab 3 duyệt thủ công `skill_patch` *(**Shadow A/B**)*, `skill_compaction`, `tool_upgrade` *(**Champion vs Challenger**)*, **Skill Effectiveness Scorecard**, **Python Tool Vault v2**, **`SK-20` Code Advisor (`CHỈ ĐỌC`)**, giám sát **Sales Traces / 12 Golden Evals (`E01–E12`)** và **Sửa quyền RBAC động**; **Tab 5 (`public/sales_console.js`)** cung cấp quy trình tư vấn & bán hàng ISO 4 sub-tab (Intake/OCR/Quét mã HS, Chat SSE & 8 tệp, CRM & Chuyển giao `HITL #1`, Bảng giá khung).
- **9 Kho RAG Phân Tầng 2 Lớp + HS-code FTS5 (`2.424` đoạn) + SQL Multi-CTE Pháp lý:** Bảo toàn nguyên vẹn `1.819` vector cũ + 2 kho mới (`kb_org_products`, `kb_sales_playbook`) = **`1.826` chunks**, tách **Kiến thức Tổng quát** (dùng chung) và **Kiến thức Nghiệp vụ** (lọc động RBAC: Chuyên gia / Sales / Marketing dự kiến), kết hợp khớp tiếng Việt không dấu (`remove_diacritics 2`), RRF + Standard/Clause/Year Boost, **Adaptive sub-batch (`16→1`)**, **non-destructive vector guard**, và **RAM snapshot cache 2-tier**.
- **Corrective RAG (`≤ 3` vòng) + Semantic Compliance Critic + `SK-17` Coherence Reviewer:** Tự viết lại truy vấn khi điểm RAG `< 0.45`, rà sót điều khoản/trích dẫn pháp lý bằng `gemini_flash`, và kiểm toán đồng nhất toàn hệ thống `0..100` điểm.
- **OCR PDF scan chống rớt batch:** Tự fallback model + retry exponential backoff, tự chia đôi lô trang (`8 → 4 → 2 → 1`) khi lỗi/rỗng/`MAX_TOKENS`, gỡ fence ```` ```markdown ````, báo cáo `last_ocr_report`, và **không khóa `drive_sync_registry`** nếu thiếu trang.
- **Trí nhớ dài hạn trực tiếp (`direct_long_term`):** Lưu vĩnh viễn sự kiện/quy ước quan trọng vào `client_long_term_memory` + nén nền khử mâu thuẫn + tra cứu FTS5 xuyên phiên cô lập theo `client_key` (giữ 7 kho RAG sạch). Hàng chờ `knowledge_staging_buffer` giữ duyệt tay thầm lặng cho `skill_patch` / `skill_compaction` / `tool_upgrade` (và `rag_fact` tùy chọn).
- **Bảo trì tự động dài hạn (Housekeeping) & Catch-up Cron:** Tự chạy `08:30` hằng ngày **và tự chạy bù sau `15s` khi bật laptop trễ** (`cron_catchup_boot`, idempotent); tự dọn `_template_cache`, thư mục `outputs/ISO-*` tạm, giữ `2` bộ `.bak_*`, dọn log/trace/snapshot/audit quá hạn và chạy `PRAGMA wal_checkpoint(PASSIVE)` + `PRAGMA optimize`.
- **Sidecar Crawler Worker `v1.2` (tùy chọn, tách khỏi lõi Python `< 120 MB`):** Node.js / TypeScript ([`services/crawler-worker/`](services/crawler-worker/README.md)), mặc định **fail-closed (`enabled: false, sources: []`)**, tích hợp mẫu tuân thủ Crawlee v4, Scrapy v2.20 & Scrapling v0.5.2 (bắt buộc `robots.txt`, chống SSRF, AutoThrottle, 4 cầu chì CloseSpider, `.xml.gz` bomb guard, lọc HTML chống Indirect Prompt Injection, adaptive selectors, pause/resume nguyên tử, `--dev-cache`).
- **Telegram Gateway di động tương tác:** Long polling pure-`httpx`, Fail-Closed Allowlist *(tự hợp nhất `GATEWAY_ADMIN_USER_IDS` vào allowlist)*, menu đóng khung HTML + tự đăng ký lệnh `/`, **Guided Intake Wizard (`/build`, `/cancel`)** nối thẳng **HITL #1 → #2 → #3**, **phân hệ Sales (`/sales`, `/hs`, `/quote`, `/crm`) kèm nút Admin duyệt chiết khấu HMAC (`kind="q"`)**, chọn riêng từng đợt hồ sơ *(Công ty · Thời gian · Hệ thống)*, **xuất `.docx` lẻ / `.zip` trọn bộ**, **duyệt lẻ hoặc `✅ Duyệt tất cả` hàng loạt biểu mẫu HITL #3 (`.docx`/`.xlsx`)**, chat kết hợp Luật VN + ví dụ doanh nghiệp bảo mật theo RBAC, giám sát & kích hoạt Nghiên cứu/SK-18, Voice-to-Action, `/import`, `/digest`.
- **Observability, Eval Harness & CI/CD:** 18 loại sự kiện JSONL Telemetry v2 (`latency_ms` + `prompt/completion/total_tokens`) tại `outputs/traces/YYYY-MM-DD.jsonl` (tự dọn quá `30` ngày), tùy chọn đẩy **Langfuse Cloud chuẩn OTLP/HTTP (`POST /api/public/otel/v1/traces`, kèm `gen_ai.usage.*`, 0 SDK nặng)**, Golden QA 30 câu + Shadow A/B 21 ca + **12 Sales Golden Evals (`E01–E12`)**, bundle lõi chỉ **`18` core dependencies** (`18/28`, `< 120 MB` Vercel; `python-pptx` nằm ở optional extra `sales`), và GitHub Actions CI.
- **Phân quyền đa người dùng động (Granular RBAC Web + Telegram):** Quản trị viên quản lý tài khoản **`username + password`** (`platform_users`, PBKDF2-SHA256, `idx_platform_users_tg_unique`) gắn **Telegram User ID** và cấu hình từng quyền (`can_use_chat`, `can_use_delivery`, `can_use_sales`, `can_export_sales_files`, `can_handoff_to_delivery`, `can_view_pricing_catalog`, `max_discount_pct` `0..50%`) qua nút **`Sửa quyền`** tại Tab 3. Đồng bộ `canonical_owner_id = "usr:<username>"` xuyên Web & Telegram.
- **Tối ưu tốc độ tải Web & Triển khai 1 lệnh VPS Việt Nam / Singapore:** `_SelectiveGZipMiddleware` trong `api/main.py` nén JSON/HTML/CSS/JS `>= 800 B` nhưng tự bỏ qua luồng SSE (`/stream`) và tệp nhị phân (`/download`, `/artifacts/`, `/files/`, `.zip/.docx/.xlsx/.pptx/.png/.pdf`), kết hợp `Cache-Control` 7 ngày `immutable` cho tài nguyên `?v=` (`no-cache, must-revalidate` cho `/` & `/config.js`); đóng gói sẵn bộ deploy 1 lệnh **`bash scripts/deploy_vps.sh`** (`docker-compose.vps.yml`, Caddy Auto-HTTPS `flush_interval -1`, Cloudflare Tunnel, xem [`DEPLOY_VPS_VN_SG.md`](DEPLOY_VPS_VN_SG.md)).

### Bản đồ tài liệu hướng dẫn
| Tài liệu | Mục đích sử dụng |
| :--- | :--- |
| [**`docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`**](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md) | **Sổ tay kỹ thuật đầy đủ nhất:** chi tiết 18 module Agents, 24 Skills (`v1.0.0`), 22 Chat Tools *(gồm 5 Sales Tools)*, Python Tool Vault v2 (`SK-19`), Eval-Gated Skill Evolution (`SK-15` v2), cổng kiểm duyệt `SK-18`, cố vấn mã nguồn chỉ-đọc `SK-20`, 83 FastAPI endpoints (+ `api/sales_routes.py`), 6 CLI scripts, lệnh Telegram (gồm `/sales`, `/hs`, `/quote`, `/crm`), Langfuse OTLP/HTTP, bảng DB chính + FTS5 *(gồm `sales_*` & `sales_hs_catalog_fts`)* & checklist triển khai/mở rộng Agent. |
| [**`services/crawler-worker/README.md`**](services/crawler-worker/README.md) | **Sidecar Crawler Worker (Giai đoạn 2 — Node.js / Crawlee):** hướng dẫn thu thập nguồn web/RSS/Sitemap/API **được cấp phép** (fail-closed allowlist, `robots.txt`, chống SSRF) đẩy về hàng chờ duyệt `SK-18` (tách khỏi lõi Python `< 120 MB`). |
| [**`AGENTS.md`**](AGENTS.md) | Quy ước rút gọn cho AI Coding Agents (Antigravity, Claude Code, Cursor, Codex, Copilot). |
| [**`docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md`**](docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md) | **Master Prompt v2** (trích xuất chi tiết 100% tài liệu sang Markdown chuẩn RAG) + hướng dẫn 4 bước cho người dùng Non-Tech & lệnh CLI `import_curated_kb.py`. |
| [**`DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md`**](DEPLOY_LOCAL_OLLAMA_CLOUDFLARE.md) | Triển khai máy cá nhân 1 chạm (Ollama GTX 1650 + Hybrid Chat Gemini + Telegram + Cloudflare Tunnel). |
| [**`DEPLOY_VPS_VN_SG.md`**](DEPLOY_VPS_VN_SG.md) | **Triển khai 1 lệnh lên VPS Việt Nam / Singapore (`bash scripts/deploy_vps.sh`):** Docker 24/7, Caddy Auto-HTTPS hoặc Cloudflare Tunnel, tối ưu độ trễ + GZip & Cache tĩnh. |
| [**`DEPLOY_RENDER_SUPABASE.md`**](DEPLOY_RENDER_SUPABASE.md) | Triển khai Cloud miễn phí (Vercel Static + Render Docker Free + Supabase PostgreSQL Pooler). |
| [**`DEPLOY_SPLIT_ARCHITECTURE.md`**](DEPLOY_SPLIT_ARCHITECTURE.md) | Kiến trúc tách đôi nâng cao (Vercel CDN + Railway / Google Cloud Run / Render Docker + LibreOffice). |
| [**`DEPLOY_VERCEL.md`**](DEPLOY_VERCEL.md) | Triển khai nhanh trên Vercel Serverless + Neon/Supabase PostgreSQL. |

---

## Mục Lục

- [0A. Hướng Dẫn Sử Dụng Nhanh Cho Người Không Chuyên Kỹ Thuật (Non-Tech)](#0a-hướng-dẫn-sử-dụng-nhanh-cho-người-không-chuyên-kỹ-thuật-non-tech)
- [0B. Master Prompt Tổng Hợp Tài Liệu Sang Markdown Chuẩn Kho Tri Thức](#0b-master-prompt-tổng-hợp-tài-liệu-sang-markdown-chuẩn-kho-tri-thức)
1. [Cài Đặt, Chạy Nhanh & Bộ 4 Nút Nhấn 1 Chạm](#1-cài-đặt-chạy-nhanh--bộ-4-nút-nhấn-1-chạm)
2. [Cách Thức Hoạt Động, Web UI 5 Tab, Tự Tiến Hóa & Housekeeping](#2-cách-thức-hoạt-động-web-ui-4-tab-tự-tiến-hóa--housekeeping)
3. [Hướng Dẫn Cấu Trúc Google Drive (3 Trụ Cột Chuẩn)](#3-hướng-dẫn-cấu-trúc-google-drive-3-trụ-cột-chuẩn)
4. [Hướng Dẫn Thiết Kế File Để AI Quét & Chuyển Sang Markdown Chính Xác](#4-hướng-dẫn-thiết-kế-file-để-ai-quét--chuyển-sang-markdown-chính-xác)
5. [Cấp Quyền Google Drive & Lấy Folder ID](#5-cấp-quyền-google-drive--lấy-folder-id)
6. [Pipeline Agents & Tổ Hợp Skills: Drive → Markdown → 9 Kho RAG Phân Tầng](#6-pipeline-agents--tổ-hợp-skills-drive--markdown--7-kho-rag)
7. [Nạp Kho Tri Thức, Trí Nhớ Dài Hạn & Telegram Bot](#7-nạp-kho-tri-thức-trí-nhớ-dài-hạn--telegram-bot)
8. [Bản Đồ 9 Kho RAG (2 Tầng), 18+8 Agents, 24 Skills, 22 Chat Tools & Python Tool Vault](#8-bản-đồ-7-kho-rag-18-agents-24-skills-17-chat-tools--python-tool-vault)
9. [Hướng Dẫn Chỉnh Sửa, Tùy Biến & Mở Rộng Dự Án](#9-hướng-dẫn-chỉnh-sửa-tùy-biến--mở-rộng-dự-án)
10. [Observability, Eval Harness, Hiệu Năng Live & Nhật Ký Nâng Cấp](#10-observability-eval-harness-hiệu-năng-live--nhật-ký-nâng-cấp)
11. [Cấu Trúc Mã Nguồn & Cơ Sở Dữ Liệu (42 Bảng)](#11-cấu-trúc-mã-nguồn--cơ-sở-dữ-liệu-26-bảng)
12. [Nguyên Tắc An Toàn, Bảo Mật & Vận Hành Dài Hạn](#12-nguyên-tắc-an-toàn-bảo-mật--vận-hành-dài-hạn)

---

## 0A. Hướng Dẫn Sử Dụng Nhanh Cho Người Không Chuyên Kỹ Thuật (Non-Tech)

Bạn **không cần biết lập trình hay gõ dòng lệnh** vẫn có thể bật hệ thống, hỏi đáp chuyên môn, tạo trọn bộ hồ sơ ISO và nạp thêm tài liệu mới qua giao diện Web hoặc Telegram.

### 0A.1. Bật & tắt hệ thống chỉ bằng 1 cú đúp chuột (Windows)

Tại thư mục gốc của dự án, bạn chỉ cần dùng 4 tệp `.bat` sau:

| Nút bấm | Khi nào dùng? | Kết quả nhận được |
| :--- | :--- | :--- |
| [**`ISO_ON.bat`**](ISO_ON.bat) | Khi dùng trên **chính máy tính của bạn** | Tự bật AI cục bộ + máy chủ + Telegram Bot và mở sẵn màn hình Web tại `http://localhost:8000`. |
| [**`ISO_OFF.bat`**](ISO_OFF.bat) | Khi **làm việc xong**, muốn máy nhẹ và tiết kiệm pin/RAM | Tắt sạch toàn bộ chương trình đang chạy (kể cả AI nền và Tunnel), giữ nguyên cài đặt cho lần mở sau. |
| [**`ISO_TOGGLE.bat`**](ISO_TOGGLE.bat) | Công tắc **bật/tắt nhanh 1 chạm** | Đang tắt thì tự bật và mở Web; đang chạy thì tự tắt sạch. |
| [**`ISO_TUNNEL.bat`**](ISO_TUNNEL.bat) | Khi muốn **mở trên điện thoại hoặc gửi link cho đồng nghiệp** dùng từ xa | Bật đường truyền HTTPS công khai, tự copy đường link vào bộ nhớ tạm (chỉ cần `Ctrl + V` để gửi). Nếu có hỏi mật khẩu, hãy hỏi quản trị viên giá trị `ACCESS_PASSWORD` trong file cấu hình. |

> **Mẹo nhỏ:** Sau khi bấm `ISO_ON.bat`, chờ khoảng 5–10 giây để trình duyệt tự mở trang `http://localhost:8000` (nếu trình duyệt chưa tự bật, bạn gõ địa chỉ này vào Chrome/Edge).

### 0A.2. Hướng dẫn thao tác 5 Tab trên màn hình Web

1. **Tab 1 — `1. Trò chuyện (Có trí nhớ)` (Hỏi đáp, Biểu đồ & Xuất Word nhanh):**
   - Nhập câu hỏi về điều khoản ISO, luật môi trường/ATVSLĐ/ATTP, hợp chuẩn/hợp quy, hoặc tải kèm trực tiếp file PDF, Word, Excel, ảnh chụp, file ghi âm để AI đọc và trả lời.
   - Bấm chọn mức độ chi tiết **`Nhanh`** / **`Chuẩn`** / **`Chuyên sâu`** ngay phía trên khung chat để chủ động điều chỉnh độ dài và chiều sâu phân tích *(trả lời chạy dần theo thời gian thực)*.
   - Yêu cầu trực tiếp trong chat: *"vẽ biểu đồ Pareto / OEE / 5S..."*, *"vẽ lưu đồ quy trình..."* hoặc *"soạn quy trình / báo cáo kèm biểu đồ và xuất file Word (hoặc điền vào mẫu X trên Google Drive)"* — khung chat sẽ hiển thị bảng đẹp, biểu đồ tương tác (có nút tải PNG/SVG) và nút tải file Word `.docx`.
   - Có thể bấm chọn các nhãn (chip) kho tri thức để AI ưu tiên tra cứu đúng lĩnh vực; AI tự ghi nhớ thông tin doanh nghiệp bạn đã trao đổi qua các lần trò chuyện.
2. **Tab 2 — `2. Biểu mẫu 3 Khối & HITL` (Soạn trọn bộ hồ sơ ISO / NSCL / Đào tạo):**
   - **Bước 1 — Nhập thông tin doanh nghiệp:** Điền đủ Khối A/B/C, tick chọn các tiêu chuẩn cần áp dụng *(nếu cần chuẩn mới ngoài danh sách, gõ thêm vào ô chuẩn tùy chỉnh)*; tải kèm PDF sơ đồ tổ chức, ảnh lưu đồ hoặc Excel danh sách học viên nếu có. Giữ nguyên chế độ mặc định **Clone theo file mẫu Google Drive** để giữ trọn vẹn 100% bố cục Word mẫu gốc.
   - **Bước 2 — Duyệt danh mục hồ sơ (HITL #1):** Bấm nút lập kế hoạch để AI quét các file mẫu trên Drive. Khi danh sách hiện ra, bạn **tick chọn 10–15 file mỗi lượt** để AI chạy ổn định, tránh bị nghẽn do gửi quá nhiều tài liệu cùng lúc.
   - **Bước 3 — Xuất & tải bộ hồ sơ (HITL #2):** Bấm nút thực thi, đợi AI xử lý từng tài liệu và tải về tệp nén **`bundle.zip`** chứa đầy đủ cây thư mục `.docx` sẵn sàng rà soát/in ấn.
   - **Bước 4 — Tạo biểu mẫu vận hành (HITL #3):** Sau khi có ít nhất một tài liệu QA đạt, bấm **Đề xuất biểu mẫu**. Kiểm tra mã/tên, bộ phận lưu, thời hạn lưu và các trường dữ liệu; các trường gợi ý chung cần được xác nhận/chỉnh sửa. Có thể duyệt/từ chối từng form hoặc bấm nút **`Duyệt tất cả`** để duyệt hàng loạt mọi biểu mẫu đang chờ (giữ nguyên các chỉnh sửa vừa nhập trên màn hình) và xuất sẵn đồng thời `.docx` + `.xlsx`.
3. **Tab 3 — `3. Drive, RAG & Vá Skill` (Nạp thêm tài liệu mới & Duyệt đề xuất cải tiến):**
   - **Nạp nhanh từng file (khuyên dùng cho người dùng mới):** Cuộn xuống phần **Nạp lẻ từng tệp vào 7 Kho Tri Thức RAG** → chọn đúng kho trong danh sách thả xuống → bấm chọn file (`.md`, `.docx`, `.pdf`, `.xlsx`) → bấm **`Nạp vào kho RAG`**.
   - **Nạp hàng loạt từ Google Drive:** Dán link thư mục Google Drive chuẩn 3 trụ cột vào ô đồng bộ, giữ chế độ **`Tự động: Nạp Trụ cột 02 & 03, giữ 01 làm Mẫu`** rồi bấm đồng bộ.
   - **Duyệt các đề xuất AI tự cải tiến:** Nếu thấy có mục chờ duyệt ở phần diff so sánh xanh/đỏ, hãy đọc qua xem AI rút kinh nghiệm có đúng chuyên môn không rồi bấm **`Duyệt`** (áp dụng) hoặc **`Loại bỏ`**. AI không bao giờ tự thay đổi quy tắc cốt lõi nếu chưa có người bấm duyệt.
4. **Tab 4 — `4. 24 Skills & Trí nhớ dài hạn` (Xem lại ký ức & kỹ năng của AI):**
   - Dùng để xem AI đang nhớ những thông tin/quy ước gì về từng khách hàng và theo dõi danh mục **24 Skills** nghiệp vụ hiện có của hệ thống.
5. **Tab 5 — `5. Tư vấn & Bán hàng (Sales)` (Chỉ hiện khi có quyền `can_use_sales` hoặc Admin):**
   - **1. Intake & Quét mã:** Nhập 6 nhóm thông tin khách hàng (chọn quy mô Nhân sự/Phòng ban hoặc Diện tích `Ha`), tải ảnh ĐKKD OCR và quét mã HS/VSIC/IAF nhanh.
   - **2. Chat, Demo & 8 Tệp:** Tinh chỉnh báo giá/lộ trình trực tiếp qua SSE, chốt xuất bộ `MD/HTML/DOCX/PPTX/3 SVG` đạt chuẩn PDCA QC `8/8` (ẩn nút xuất nếu không có quyền `can_export_sales_files`).
   - **3. CRM & Chuyển giao:** Theo dõi mốc `M1–M10`, Admin duyệt chiết khấu vượt trần, và chuyển giao phiên đã chốt thẳng sang Tab 2 (**HITL #1**) khi có quyền `can_handoff_to_delivery`.
   - **4. Bảng Giá Khung:** Member chỉ đọc; Admin chỉnh sửa trực tiếp kèm ghi nhật ký `sales_pricing_audit_log`.

**Giao diện, Live Agents & trợ năng:**
- Dùng nút **`Live Agents`** ở góc dưới bên phải để mở sơ đồ luồng đa tác nhân trực quan (giống Swarm) theo 3 góc nhìn: **Hồ sơ ISO (LangGraph + HITL #3)**, **Chat & Deep Research**, và **Tự tiến hóa & Quản trị**. Trong ngăn kéo này bạn có thể chạy thử mô phỏng **Song song** / **GTX 1650**, bấm vào từng ô Agent để xem độ trễ & thông số phần cứng, hoặc bấm nút **`Đi tới khu vực duyệt`** khi Agent đang dừng tại **HITL #1 / #2 / #3**.
- Dùng nút mặt trời/mặt trăng ở góc trên để đổi giữa giao diện tối và sáng *(tự đồng bộ cả bảng `Live Agents`)*; lựa chọn được lưu trên thiết bị. Khi điều hướng các tab bằng bàn phím, dùng `←` / `→` hoặc `Home` / `End`; các nút và trường nhập đều có trạng thái focus rõ ràng.

### 0A.3. Bảng chọn nhanh 7 Kho Tri Thức khi nạp tài liệu mới

Khi tải tài liệu lên **Tab 3** hoặc điền `target_bucket`, hãy chọn đúng kho theo loại tài liệu:

| Tên kho hiển thị | Mã kho (`bucket_id`) | Dùng cho loại tài liệu nào? |
| :--- | :--- | :--- |
| **Tiêu chuẩn ISO** | `kb_iso_standards` | Tiêu chuẩn ISO gốc & hướng dẫn điều khoản (ISO 9001, 14001, 45001, 22000, HACCP, 13485, 17025, 27001, SA 8000...) |
| **NSCL / 5S / Lean** | `kb_productivity_tools` | Tài liệu 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools, OEE, VSM |
| **TCVN / QCVN** | `kb_conformity_regulations` | Tiêu chuẩn sản phẩm TCVN, Quy chuẩn QCVN, phương thức đánh giá PT1–PT8, công bố hợp chuẩn/hợp quy, dấu CR/CS |
| **ISO 19011 / Đào tạo** | `kb_training_audit` | Slide đào tạo nhận thức, hướng dẫn đánh giá nội bộ ISO 19011, checklist, ngân hàng câu hỏi |
| **IMS / Kiểm soát TL** | `kb_doc_control_and_ims` | Hệ thống tích hợp IMS/HLS (Annex SL), quy tắc đặt mã hiệu, quy trình kiểm soát tài liệu và hồ sơ mẫu |
| **TCVN 6909** | `kb_formatting_tcvn6909` | Thể thức văn bản hành chính (NĐ 30/2020), chuẩn tiếng Việt Unicode TCVN 6909:2001, quy chuẩn trình bày bảng/khổ giấy |
| **Pháp luật VN** | `kb_vietnam_laws` | Luật, Nghị định (`NĐ-CP`), Thông tư (`TT-...`), Quyết định của Việt Nam còn hiệu lực |

### 0A.4. Mẹo chuẩn bị tài liệu & Xử lý lỗi thường gặp (FAQ)

- **Mẹo chuẩn bị file sạch:**
  - Nếu là file Word cũ đuôi **`.doc`**, hãy mở bằng Word rồi chọn *Save As → Word Document (`.docx`)* trước khi đưa vào hệ thống hoặc tải lên Google Drive.
  - Gỡ mật khẩu file PDF trước khi nạp; các văn bản đã hết hiệu lực nên chuyển ngay vào thư mục `_HET_HIEU_LUC/` trên Drive để AI không tra nhầm luật cũ.
  - Nếu tải file mẫu công ty cũ để dùng chung, nên xóa tên/MST khách hàng cũ hoặc thay bằng `[TÊN DOANH NGHIỆP]`.
- **Xử lý nhanh 5 tình huống hay gặp:**

| Tình huống gặp phải | Cách xử lý nhanh |
| :--- | :--- |
| **Không mở được trang `http://localhost:8000`** | Nhấn đúp lại **`ISO_ON.bat`**, đợi khoảng 10 giây rồi nhấn **`F5`** tải lại trình duyệt. |
| **AI trả lời chậm hoặc báo bận quá tải** | Chờ khoảng 1–3 phút để AI tự phục hồi hạn mức, rồi gửi lại câu hỏi (nếu đang chạy Tab 2 thì giảm xuống **10–15 file/lượt**). |
| **Mở link chia sẻ từ xa bị hỏi mật khẩu** | Nhập mật khẩu đăng nhập do quản trị viên cung cấp (`ACCESS_PASSWORD` trong `.env`); tránh mở link công khai khi mật khẩu đang để trống. |
| **Tài liệu PDF scan dài, nhiều bảng nhỏ bị đọc sót** | Chuyển trước qua **Master Prompt ở Mục 0B** bằng ChatGPT/Gemini/Claude thành file `.md` sạch rồi mới nạp vào Tab 3. |
| **Nạp file `.md` nhưng AI tra không ra chi tiết** | Kiểm tra xem đầu file đã có khối `---` YAML (`target_bucket`, `keywords`) chưa và mỗi mục `###` có ghi rõ tên tiêu chuẩn/luật trong tiêu đề chưa. |

---

## 0B. Master Prompt Tổng Hợp Tài Liệu Sang Markdown Chuẩn Kho Tri Thức

Trước khi nạp tài liệu dài, bản scan PDF, bảng Excel phức tạp, slide đào tạo hoặc văn bản luật/TCVN/QCVN vào **Tab 3**, bạn nên dùng AI Web bên ngoài (ChatGPT, Gemini, Claude, NotebookLM) cùng lệnh **Master Prompt v2** dưới đây để chuyển từng tài liệu thành file `.md` chi tiết **100% không mất dữ liệu**.

### Quy trình 4 bước thực hiện (Không cần kỹ thuật)

1. **Bước 1:** Mở **ChatGPT / Gemini / Claude / NotebookLM** và đính kèm **1 tài liệu gốc** (PDF, Word, Excel, Slide, ảnh chụp...).
2. **Bước 2:** Copy toàn bộ nội dung trong khung **Master Prompt v2** ngay bên dưới và gửi kèm tài liệu. Nếu tài liệu dài và AI dừng lại với dòng `<!-- HẾT PHẦN X | Gõ "Tiếp tục" ... -->`, bạn chỉ cần gõ **`Tiếp tục`** cho đến khi AI xuất xong mục **`TỔNG HỢP KIỂM TRA ĐỘ PHỦ`**.
3. **Bước 3:** Mở **Notepad** trên Windows, dán toàn bộ kết quả (nếu có nhiều phần thì dán nối tiếp vào cùng **1 file**, chỉ giữ 1 khối YAML `---` ở đầu Phần 1) → nhấn **`Ctrl + S`** → *Save as type* chọn **`All Files (*.*)`** → đặt tên không dấu đuôi `.md` (ví dụ: `ND_08_2022_ND_CP.md`) → *Encoding* chọn **`UTF-8`** → bấm **Save**.
4. **Bước 4:** Vào **Web UI → Tab 3 (`Nạp lẻ từng tệp vào 7 Kho Tri Thức RAG`)**, chọn đúng kho theo `target_bucket` ở đầu file và bấm **`Nạp vào kho RAG`** *(hoặc gửi thẳng file `.md` vào **Telegram Bot** kèm ghi chú `/import`)*.

### Lệnh Master Prompt v2 (Copy nguyên khối bên dưới)

```text
# VAI TRÒ & NHIỆM VỤ
Bạn là Chuyên gia Kiến trúc Tri thức (Knowledge Engineer) cho hệ thống AI tư vấn ISO, Năng suất Chất lượng (NSCL), Hợp chuẩn/Hợp quy và Pháp luật Việt Nam (`iso-agent-platform`).

Nhiệm vụ của bạn: Đọc toàn bộ tài liệu gốc tôi cung cấp (PDF thường, PDF scan OCR, Word, Excel, Slide, văn bản pháp luật, tiêu chuẩn, tài liệu đào tạo hoặc quy trình nội bộ) và tổng hợp chi tiết 100% thông tin, dữ liệu, nội dung sang định dạng Markdown có cấu trúc chuẩn RAG để nạp trực tiếp vào kho tri thức cho các AI Agent.

Nguyên tắc cốt lõi: KHÔNG tóm tắt sơ sài làm mất dữ liệu gốc — KHÔNG bỏ sót số liệu, bảng biểu, điều khoản, ngoại lệ, phụ lục — KHÔNG bịa đặt thông tin ngoài tài liệu.

---

# BƯỚC 1: KHỐI METADATA YAML FRONTMATTER (BẮT BUỘC Ở ĐẦU FILE)
Đặt chính xác khối YAML sau ở dòng đầu tiên của kết quả (chỉ xuất ở Phần 1 nếu tài liệu phải chia nhiều phần). Dùng dấu ngoặc kép chuẩn `"..."`, không dùng ngoặc cong:

---
target_bucket: "<CHỌN ĐÚNG 1 TRONG 7 BUCKET ID BÊN DƯỚI>"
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

Bảng chọn `target_bucket` (CHỈ CHỌN ĐÚNG 1 MÃ):
1. `kb_iso_standards` — Tiêu chuẩn ISO/TCVN ISO/HACCP/FSSC/BRCGS/IATF gốc & hướng dẫn triển khai theo điều khoản.
2. `kb_productivity_tools` — Công cụ & phương pháp NSCL (5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools, OEE, VSM).
3. `kb_conformity_regulations` — Chứng nhận hợp chuẩn (TCVN), hợp quy (QCVN), phương thức đánh giá PT1–PT8, dấu CR/CS, công bố chất lượng.
4. `kb_training_audit` — Giáo trình đào tạo nhận thức, hướng dẫn đánh giá nội bộ (ISO 19011), checklist đánh giá, ngân hàng câu hỏi, tình huống NC/OFI.
5. `kb_doc_control_and_ims` — Hệ thống quản lý tích hợp (IMS / HLS Annex SL), quy tắc mã hóa, kiểm soát tài liệu/hồ sơ, mẫu quy trình/SOP.
6. `kb_formatting_tcvn6909` — Thể thức trình bày văn bản (NĐ 30/2020/NĐ-CP), chuẩn Unicode tiếng Việt TCVN 6909:2001, chuẩn trình bày bảng/biểu mẫu/khổ giấy.
7. `kb_vietnam_laws` — Luật, Nghị định (`NĐ-CP`), Thông tư (`TT-...`), Quyết định quy phạm pháp luật Việt Nam (môi trường, ATVSLĐ, ATTP, PCCC, lao động, xử phạt...).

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

> **Dành cho người dùng kỹ thuật / tự động hóa:** Xem thêm **Kịch bản 2** (giao Coding AI Agent tự kiểm tra và nạp hàng loạt thư mục / Google Docs) cùng bộ lệnh CLI `import_curated_kb.py` tại [`docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md`](docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md).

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

## 2. Cách Thức Hoạt Động, Web UI 4 Tab, Tự Tiến Hóa & Housekeeping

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
    OUT -->|"Đề xuất biểu mẫu từ tài liệu QA đạt"| FB["form_builder_agent\nTrích xuất .docx/AST + Gợi ý trường (HITL #3)"]
    FB --> HITL3{"Cổng duyệt HITL #3\nSửa/Duyệt biểu mẫu -> Tải DOCX/XLSX"}
```

### 2.2. Chu trình Chat / Telegram & 7 vòng lặp tự tiến hóa có kiểm duyệt (`Self-Evolving v0.4`)
1. **Hội thoại 2 kênh (Web Tab 1 & Telegram):** Mọi câu hỏi đi qua `chat_memory_agent` (`SK-11`) — nạp `hot memory` (`client_long_term_memory` + tóm tắt phiên + FTS5 xuyên phiên), hỗ trợ chọn độ sâu **`fast / standard / deep`** + **SSE Streaming**, gọi tự chủ tối đa `4` vòng trên **22 Chat Tools** (RAG, Pháp lý Multi-CTE, Sales Multi-Agent, Drive, Python Sandbox, Python Tool Vault, đề xuất `HITL #1`, `review_learning_governance`, `optimize_or_repair_python_tool`, vẽ biểu đồ PNG `render_chart_artifact` và xuất `.docx` `export_chat_docx`).
2. **7 vòng lặp tự tiến hóa & giám sát (không bao giờ tự ghi đè code lõi hay `skills/*.md` khi chưa được duyệt):**
   - **Trí nhớ khách hàng (`direct_long_term`):** tự trích & nén quy tắc/sở thích vào `client_long_term_memory` (cô lập theo `client_key`, không trộn vào 7 kho RAG).
   - **Python Tool Vault v2 & `SK-19` Optimizer/Auto-Repair:** AI tự viết tool mới → chỉ thành `verified` khi qua **100% AST Whitelist + 100% unit test** trong Sandbox (`384 MB` RAM cap, chặn `ast.Pow > 10.000`, nhân lặp `> 1.000.000`); tự `quarantined` sau `3` lỗi runtime liên tiếp; ghi `tool_failure_events` ẩn PII (trần `50`/tool). Khi có lỗi hoặc bản tốt hơn, **`SK-19`** sinh regression test, benchmark **Champion vs Challenger (`N=5`)** (trần cứng **`≤ 2` lượt/tool/ngày** trong DB), rồi đẩy `tool_upgrade` (`TUP-*`) qua `SK-18` lên Tab 3 chờ duyệt tay; hỗ trợ **rollback 1 chạm** về bản `archived` đạt `pass_rate = 100%`.
   - **Template Field-Mapping Cache (`template_slot_maps`):** tự ghi nhớ bản đồ slot theo `template_sha256` sau mỗi file `.docx` clone thành công — **tái sử dụng 0-token** cho khách hàng thứ 2+ và làm lớp fallback an toàn khi gặp `429`.
   - **DOCX Edit-Delta Learner (`docx_edit_delta.py` + `POST /api/v1/learning/edit-delta` + Tab 3):** tải cặp `.docx` *(bản bạn đã chỉnh tay + bản AI xuất, hoặc nhập `Task ID` + `doc_code` để lấy từ DB)*; hệ thống so diff, **tự ẩn PII** (tên công ty/MST/email/SĐT), cập nhật `template_slot_maps` và đề xuất `skill_patch` (`origin='user_edit_delta'`, đi qua `SK-18`).
   - **Eval-Gated Skill Evolution (`SK-15` v2 + `skill_evolution_engine.py`):**
     - **Gom cụm lỗi (`skill_failure_clusters`):** dùng Jaccard bigram (`≥ 0.55`), **chỉ đề xuất `skill_patch` (`SKP-*`) khi lỗi lặp `≥ 2` lần trên `≥ 2` tác vụ/tài liệu khác nhau** *(ngoại lệ: sửa tay trực tiếp từ người dùng `user_edit_delta` được chuyển ngay)* → loại bỏ spam từ lỗi đơn lẻ.
     - **Shadow A/B Replay (`evals/skill_shadow_cases.yaml`, 21 ca):** chấm điểm `0..100` (`score_before → score_after`, chạy trong RAM, `0` ghi đĩa), kiểm tra trùng lặp, khóa SHA-256 frontmatter, và mâu thuẫn cực tính tiếng Việt NFC.
     - **Skill Compaction (`SKC-*`):** khi file skill tích tụ `≥ 4` khối `[Skill Patch]` hoặc `> 150` dòng, tự gộp gọn, khử trùng lặp và đẩy diff chờ duyệt.
     - **Skill Effectiveness Scorecard (`skill_metrics_snapshots`):** chụp định kỳ hằng ngày lúc `08:30` (và catch-up), theo dõi **`first_pass_qa_rate_per_doc` (`(task_id, doc_code)`)**, **`final_pass_qa_rate_per_doc`**, **`per-round`**, `avg_retry`, số dòng/patch, cùng **rollback 1 chạm** từ `skills/_history/` (chống path traversal + tự lưu bản `pre_rollback`).
   - **Cổng kiểm duyệt `SK-18` (Learning Governor Gatekeeper):** tự chạy nhẹ ngay sau `SK-15` và chạy đầy đủ mỗi ngày lúc `08:30` *(kèm catch-up)*. Rulebook [`configs/learning_governance_rules.yaml`](configs/learning_governance_rules.yaml) + `strip_invisible_ai_chars()` + **8 regex chống Prompt Injection biến thể** chặn cứng Knowledge Poisoning *(VD: phủ nhận `ISO 9001:2026`)*, Secret/PII, leo thang Frontmatter; mặc định `allow_auto_apply_low_risk=False`, khóa `manual_only` cho **`SK-10`, `SK-15`, `SK-17`, `SK-18`, `SK-19`, `SK-20`**, lưu `learning_audit_reports` và gửi `HandoffMessage` về `boss_agent`.
   - **Cố vấn mã nguồn chỉ-đọc `SK-20` (`code_advisor_agent.py`, `READ_ONLY_MODE = True`):** 4 bộ phân tích tất định stdlib (`adv_scan_code_quality`, `adv_correlate_trace_hotspots`, `adv_check_config_doc_parity`, `adv_check_dependency_budget`), trong đó `adv_scan_code_quality` gồm cả **3 tiêu chí AST chức năng** (`schema_state_explosion`, `unprotected_llm_structured`, `async_blocking_io`), **`0` ghi tệp mã nguồn**, **chặn đọc `.env`**, lưu đề xuất có `unified_diff_draft` + `verify_command` vào `code_improvement_proposals` (chống trùng theo `fingerprint`, tôn trọng cờ `dismissed`).

### 2.3. Hướng dẫn nhanh Web UI 4 Tab (http://localhost:8000)

| Tab | Chức năng chính | Thao tác thường dùng |
| :--- | :--- | :--- |
| **Tab 1 — Trò chuyện (Có trí nhớ)** | Chat đa lượt qua `SK-11` (**22 Chat Tools**), SSE Streaming, chọn thủ công `Nhanh/Chuẩn/Chuyên sâu`, hiển thị Markdown/bảng/Chart.js/Mermaid & tải `.docx`/`.png`. | Tạo phiên mới, hỏi điều khoản ISO/luật VN, tính báo giá/quét mã HS, tính SPC/OEE/FMEA, vẽ biểu đồ/lưu đồ hoặc xuất trực tiếp 1 file Word (tạo mới TCVN 6909 hoặc điền mẫu Drive). |
| **Tab 2 — Biểu mẫu 3 Khối & HITL** | Nhập hồ sơ doanh nghiệp (Khối A/B/C), upload PDF sơ đồ tổ chức, ảnh lưu đồ, Excel học viên; chạy `HITL #1 → HITL #2 → HITL #3`. | Bước 1 nhập dữ liệu; Bước 2 duyệt kế hoạch; Bước 3 xuất tài liệu; Bước 4 đề xuất biểu mẫu từ danh mục trong tài liệu QA đạt, sửa/duyệt/từ chối và tải DOCX/XLSX. Các trường gợi ý chung phải được người dùng xác nhận. |
| **Tab 3 — Drive, RAG & Vá Skill *(Diff & Governance Studio)*** | Trung tâm nạp tri thức & quản trị tự tiến hóa có duyệt tay. | 1) **Diff Studio:** xem diff tô màu `+`/`-`, **Shadow A/B badge**, bảng **Champion vs Challenger** → `Duyệt` / `Loại bỏ`.<br>2) **Cổng `SK-18` & Housekeeping:** chạy kiểm duyệt ngay, xem `learning_audit_reports`, `template_slot_maps`, bấm `Xem trước (Dry-Run)` / `Dọn dẹp ngay`.<br>3) **Skill Scorecard (`SK-01..SK-20`):** xem `per-doc` / `final-pass` / `per-round`, lưu Snapshot, `Compact`, `Lịch sử & Rollback 1 chạm`.<br>4) **Python Tool Vault v2 (`SK-19`):** `Verify All`, `Quét tự sửa SK-19`, xem phiên bản/lỗi ẩn PII, `Rollback 1 chạm`.<br>5) **`SK-20` Code Advisor (`CHỈ ĐỌC`):** lọc `P0/P1/P2`, xem nháp diff + lệnh verify, bấm `Accept` / `Dismiss` *(chỉ đổi cờ DB, 0 sửa file)*.<br>6) **Edit-Delta `.docx`**, **Đồng bộ Google Drive**, **Upload RAG lẻ & Test tìm kiếm RAG**. |
| **Tab 4 — 24 Skills & Trí nhớ dài hạn** | Xem hồ sơ dài hạn của các doanh nghiệp (`client_long_term_memory`) và danh mục 24 Markdown Skills (kèm badge `v1.0.0`, `owner_agent`, `model_tier`, kho RAG, đích bàn giao). | Kiểm tra AI đã ghi nhớ đúng quy ước khách hàng chưa và đối chiếu phiên bản Skill đang nạp. |

### 2.4. Bảo trì tự động dài hạn (`Housekeeping`) & Catch-Up Cron (`08:30`)
Module [`src/core/housekeeping.py`](src/core/housekeeping.py) chạy tự động trong [`api/scheduler.py`](api/scheduler.py) mỗi ngày lúc **`08:30`** (`CRON_DIGEST_HOUR`/`MINUTE`). Nếu laptop tắt/ngủ qua mốc `08:30`, **`ProactiveCronEngine` tự chạy bù đúng 1 lần sau `15s` khởi động** (`trigger_source='cron_catchup_boot'`, không làm chậm `/health`, restart lại trong ngày sẽ tự bỏ qua).

| Đối tượng được dọn | Ngưỡng mặc định | Biến `.env` tùy chỉnh | Cam kết bảo vệ (KHÔNG BAO GIỜ XÓA) |
| :--- | :--- | :--- | :--- |
| `outputs/_template_cache/` | `> 30` ngày hoặc tổng `> 150 MB` *(xóa cũ nhất trước)* | `HOUSEKEEPING_TEMPLATE_CACHE_DAYS`, `HOUSEKEEPING_TEMPLATE_CACHE_MAX_MB` | File mẫu mới dùng gần đây |
| `outputs/ISO-*_*` | `> 30` ngày *(file `.docx` đã lưu trong DB)* | `HOUSEKEEPING_OUTPUT_DIR_DAYS` | Thư mục không khớp tiền tố `ISO-*_*`, `logs/`, `traces/` |
| `data/<db>.bak_*` | Giữ **`2` bộ** gần nhất *(gồm `-wal`/`-shm` đi kèm)* | `HOUSEKEEPING_KEEP_DB_BACKUPS` *(tối thiểu `1`)* | `data/iso_agent.db` đang chạy (`-wal`, `-shm`) |
| `outputs/logs/*.log` | `> 14` ngày; `autostart.log > 2 MB` cắt giữ `256 KB` cuối | `HOUSEKEEPING_LOG_RETENTION_DAYS` | Log gần nhất |
| `skills/_history/*.md` | Giữ **`15` bản/skill** | `HOUSEKEEPING_KEEP_SKILL_BACKUPS` *(tối thiểu `3`)* | Toàn bộ `skills/01..20-*.md` |
| `outputs/traces/*.jsonl` | `> 30` ngày | `TRACE_RETENTION_DAYS` | Trace trong cửa sổ 30 ngày |
| Bảng DB lịch sử | `skill_metrics_snapshots` `> 90` ngày; `learning_audit_reports` `> 180` ngày; `staging` `expired/rejected` `> 60` ngày | `HOUSEKEEPING_SNAPSHOT_RETENTION_DAYS`, `HOUSEKEEPING_AUDIT_RETENTION_DAYS`, `HOUSEKEEPING_STAGING_ARCHIVE_DAYS` | Bản snapshot mới nhất mỗi skill, `10` báo cáo audit gần nhất, staging `pending`/`approved`, toàn bộ `code_improvement_proposals` *(giữ cờ `dismissed`)* |
| SQLite WAL | `PRAGMA wal_checkpoint(PASSIVE)` + `PRAGMA optimize` | `ENABLE_AUTO_HOUSEKEEPING`, `ENABLE_CRON_CATCHUP_ON_BOOT` | Không chặn reader/writer; tự bỏ qua trên PostgreSQL |

```powershell
# Xem trước an toàn (mặc định dry_run=true, không xóa gì)
Invoke-RestMethod -Method POST "http://127.0.0.1:8000/api/v1/scheduler/housekeeping"

# Thực thi dọn dẹp ngay qua API
Invoke-RestMethod -Method POST "http://127.0.0.1:8000/api/v1/scheduler/housekeeping?dry_run=false"
```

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
    CHAT["Web & Telegram Chat\nSK-11 (13 Tools)"] --> LTM["Trí nhớ Dài hạn trực tiếp\nclient_long_term_memory + FTS5"]
    QA["QA Critic & Evolution\nSK-10 / SK-15 v2 / SK-17 / SK-19"] -->|SKP / SKC / TUP| STG["Hàng chờ kiểm duyệt\nknowledge_staging_buffer"]
    STG --> SK18["SK-18: Learning Governor\nChặn Poisoning/Injection/PII/Secret"]
    SK18 -->|Duyệt tay Tab 3 Diff Studio| SKM["skills/*.md & Vault v2\n(khóa SHA-256 + rollback 1 chạm)"]
    ADV["SK-20: Code Advisor\nCHỈ ĐỌC (0 ghi file)"] --> CIP[("code_improvement_proposals")]
```

- **Lọc nhiễu tự động lúc nạp (`filter_noisy_rag_chunks`):** Tự loại bỏ chunk chỉ là dấu phân cách (`---`), Mục lục dấu chấm (`> 22%` dấu `.` hoặc `≥ 3` cụm `.....`), footer PDF lặp/bản quyền ngắn (`< 120` ký tự), và khử trùng lặp hash trong cùng file.
- **Bảo vệ chống khóa & chống ghi đè ngược khi OCR thiếu trang:** Nếu PDF scan bị rớt bất kỳ trang nào sau khi đã fallback + chia nhỏ xuống từng 1 trang, `drive_sync_registry` **không** ghi nhận hoàn tất (gắn `ocr_is_complete: false` + `ocr_missing_pages` + `ocr_warning`) để lần đồng bộ kế tiếp tự chạy bù; đồng thời nếu kho RAG **đã có bản cũ đầy đủ hơn** (`ocr_mới < 90%` tổng số ký tự cũ), `ingestion.py` **tự bỏ qua ghi đè** để không bao giờ làm mất dữ liệu khi gặp `429`.

---

## 7. Nạp Kho Tri Thức, Trí Nhớ Dài Hạn & Telegram Bot

### 7.1. Bốn cách nạp tài liệu vào 7 Kho RAG
1. **Web UI — Tab 3 (`3. Drive, RAG & Vá Skill`):** Dán link thư mục Google Drive (giữ `sync_scope = auto`) → bấm đồng bộ, hoặc upload file lẻ `.md`/`.docx`/`.pdf`/`.xlsx` (giới hạn `MAX_UPLOAD_SIZE_MB=30`, có chống Path Traversal).
2. **CLI chuẩn hóa từ AI ngoài (Khuyên dùng cho tài liệu chất lượng cao):** Dùng ngay [Master Prompt v2 ở Mục 0B](#0b-master-prompt-tổng-hợp-tài-liệu-sang-markdown-chuẩn-kho-tri-thức) hoặc xem kịch bản cho Coding Agent tại [`docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md`](docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md) và chạy:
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

### 7.3. Lệnh nhanh & Giao diện Tương tác trên Telegram Gateway (`@your_bot`)
- `/menu`, `/start`, `/help` — Mở **Bảng điều khiển đóng khung trực quan** (hiển thị bộ hồ sơ đang chọn + 6 nút chọn chức năng nhanh; tự đăng ký menu lệnh `/` trên Telegram).
- `/projects` (`/hoso`) — Danh sách **từng đợt xây dựng tách riêng theo Công ty · Thời gian · Hệ thống ISO**, bấm chọn để xem chi tiết, tải từng file `.docx` hoặc **xuất trọn bộ `.zip`** *(gồm cả biểu mẫu HITL #3 đã duyệt)*.
- `/forms` (`/bieumau`) — Trích xuất, rà soát, **duyệt / từ chối biểu mẫu HITL #3** và nhận trực tiếp cả file `.docx` lẫn `.xlsx`.
- `/research` (`/nghiencuu`) — **Giám sát quá trình Nghiên cứu & Tự học** (hàng chờ câu hỏi, nguồn web, RAG, điểm `SK-18`) và bấm nút kích hoạt ngay `1` lượt nghiên cứu hoặc quét `SK-18`.
- `/stats` — Thống kê số chunks & số file trên 7 kho RAG trong thẻ đóng khung kèm nút đi tiếp.
- `/memory` | `/memory del <số>` | `/memory clear` — Xem, xóa 1 mục hoặc xóa toàn bộ trí nhớ dài hạn của riêng bạn.
- `/import` *(kèm file đính kèm)* — Nạp thẳng vào 1 trong 7 kho RAG *(nạp xong vẫn trả ngữ cảnh câu hỏi)*.
- `/digest` — Xem & duyệt các bản vá `skill_patch` đang chờ bằng nút inline ký HMAC-SHA256.
- **Đề xuất Next-Step & Tin nhắn thoại (Voice-to-Action):** Sau mỗi câu trả lời chat, bot tự gắn nút **Next-Step** (`Xuất Word .docx`, `Vẽ biểu đồ`, `Phân tích sâu`, `Biểu mẫu HITL #3`) ký HMAC-SHA256 (`≤ 64 bytes`); riêng tool `propose_iso_plan_hitl1` gắn thêm cặp nút `[Duyệt chạy]` / `[Hủy]`.

---

## 8. Bản Đồ 7 Kho RAG, 18 Agents, 24 Skills, 22 Chat Tools & Python Tool Vault

> Xem tham số chi tiết, payload mẫu JSON và toàn bộ 83 REST endpoints trong [**`docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`**](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md) và thiết kế vận hành 3 tầng + Deep Research 6 giai đoạn tại [**`docs/ISO_AGENT_OPERATIONAL_DESIGN_REPORT.md`**](docs/ISO_AGENT_OPERATIONAL_DESIGN_REPORT.md).

### 8.1. Phân Tầng Kho Tri Thức 2 Lớp (`configs/knowledge_buckets.yaml` — 9 Kho Active + Danh Mục Dùng Chung)

| # | Mã Kho / Danh mục | Tầng / Phân hệ | Quyền RBAC | Thư mục / Bảng nguồn & Phạm vi |
| :-: | :--- | :--- | :--- | :--- |
| 1 | `kb_vietnam_laws` (+ `legal_documents` CTE) | Tổng quát | Mọi tài khoản | `knowledge_base/07_vietnam_laws` — Luật, NĐ, TT còn hiệu lực (`46` chunks + `15` văn bản SQL) |
| 2 | `kb_iso_standards` | Tổng quát | Mọi tài khoản | `knowledge_base/01_iso_standards` — ISO 9001, 14001, 45001, 22000, HACCP, 13485, 17025, 27001, SA 8000 (`1.664` chunks) |
| 3 | `kb_conformity_regulations` | Tổng quát | Mọi tài khoản | `knowledge_base/03_conformity_regulations` — QCVN, TCVN sản phẩm, PT1–PT8, dấu CR/CS (`54` chunks) |
| 4 | `kb_productivity_tools` | Tổng quát | Mọi tài khoản | `knowledge_base/02_productivity_tools` — 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC (`15` chunks) |
| 5 | `kb_training_audit` | Tổng quát | Mọi tài khoản | `knowledge_base/04_training_audit` — Đào tạo nhận thức, ĐGNB ISO 19011:2018 (`9` chunks) |
| 6 | `kb_org_products` *(Mới)* | Tổng quát | Mọi tài khoản | `knowledge_base/08_org_products` — Thông tin sản phẩm, dịch vụ & năng lực tổ chức (`3` chunks) |
| — | `sales_hs_catalog_fts` *(Mở dùng chung)* | Tổng quát | Mọi tài khoản (`can_use_chat`) | Danh mục mã HS-code FTS5 tách riêng vector RAG (`2.424` đoạn) |
| 7 | `kb_doc_control_and_ims` | Nghiệp vụ — Chuyên gia | `can_use_delivery` | `knowledge_base/05_doc_control_and_ims` — HLS/Annex SL, tích hợp IMS (`29` chunks) |
| 8 | `kb_formatting_tcvn6909` | Nghiệp vụ — Chuyên gia | `can_use_delivery` | `knowledge_base/06_formatting_tcvn6909` — Chuẩn trình bày & mã hóa TCVN 6909:2001 (`2` chunks) |
| 9 | `kb_sales_playbook` *(Mới)* | Nghiệp vụ — Sales | `can_use_sales` | `knowledge_base/09_sales_playbook` — Hợp đồng, báo giá, Pitch Deck, gói SP, PPL `M1–M10` (`4` chunks) |
| — | `marketing` *(Dự kiến)* | Nghiệp vụ — Marketing | `can_use_marketing` *(planned)* | Slot chờ mở rộng, chưa kích hoạt |

### 8.2. 18 Module Agent (`src/agents/`) — Đầu vào, Chức năng & Đầu ra

| # | Module (`src/agents/*.py`) | Skills | Đầu vào chính | Đầu ra / Tác động chính |
| :-: | :--- | :---: | :--- | :--- |
| 1 | `intake_agent.py` | `SK-01` | Biểu mẫu 3 khối, PDF sơ đồ tổ chức, ảnh lưu đồ, Excel học viên | `CompanyProfile` hợp lệ, cây `OrgTree`, danh sách học viên |
| 2 | `drive_router_agent.py` | `SK-02`, `SK-04` | Cây Google Drive 3 Trụ cột, chuẩn áp dụng, câu truy vấn | Ánh xạ template Trụ cột 01 + kết quả RAG đa kho |
| 3 | `boss_agent.py` | `SK-03` | `CompanyProfile`, cây mẫu Drive | `MasterDocumentPlan` (IMS lược trùng / danh mục `.docx` Clone) dừng tại **HITL #1** |
| 4 | `sub_agent_runner.py` | `SK-04` | Tối đa `3` nhánh `sub_tasks` *(read-only)* | `research_brief_vi` tổng hợp sau **Corrective RAG `≤ 3` vòng** |
| 5 | `specialist_agents.py` | `SK-05..08` | `DocumentPlanItem`, `research_brief_vi`, mẫu `.docx` | `DocumentAST` / `TemplateEditPlan` cho 4 chuyên môn (ISO, NSCL, HC/HQ, Đào tạo) |
| 6 | `formatter_agent.py` | `SK-09` | `DocumentAST` / file mẫu `.docx` | File `.docx` chuẩn **TCVN 6909:2001** (tự xoay Landscape bảng `≥ 7` cột) |
| 7 | `qa_critic_agent.py` | `SK-10` | `.docx` đã xuất, `CompanyProfile` | Báo cáo QA 3 tầng + Semantic Critic, retry `≤ 3` vòng, emit trace kèm `doc_code` |
| 8 | `chat_memory_agent.py` | `SK-11`, `SK-12` | Tin nhắn Web/Telegram, file/thoại đính kèm | Câu trả lời có trích dẫn, gọi **22 Chat Tools** *(gồm 5 Sales Tools, biểu đồ PNG & xuất `.docx`)*, lưu `client_long_term_memory` |
| 9 | `drive_markdown_agent.py` | `SK-13` | File `.docx`/`.xlsx`/`.pdf`/OCR | Markdown chuẩn TCVN 6909 + YAML Frontmatter + bản sao `_converted_markdown/` |
| 10 | `llm_modality_router_agent.py` | `SK-14` | Metadata & mẫu trang tệp | `modality_tag` (văn bản giữ Local 0đ, PDF scan chuyển Gemini Vision OCR) |
| 11 | `skill_reflector.py` | `SK-15` | Lỗi QA đã sửa đạt (`retry_count ≥ 1`) | Gom cụm lỗi (`≥ 2` tác vụ/tài liệu) → đề xuất `skill_patch` (`SKP-*`) vào Staging |
| 12 | `skill_evolution_engine.py` | `SK-15` | `skills/*.md`, 21 shadow cases, JSONL traces | **Shadow A/B** (`0..100`), **Compaction** (`SKC-*`), **Scorecard `per-doc`/`final-pass`/`per-round`** |
| 13 | `coherence_reviewer_agent.py` | `SK-17` | Skills, Vault, RAG, Traces *(read-only)* | Điểm đồng nhất `0..100` (4 chiều) + phát hiện `high/medium/low` |
| 14 | `learning_governor_agent.py` | `SK-18` | Hàng chờ Staging, Python Vault, rulebook YAML | Chặn Poisoning/Injection/Secret/PII, lưu `learning_audit_reports` + `HandoffMessage` |
| 15 | `python_tool_optimizer_agent.py` | `SK-19` | `tool_failure_events`, mã `challenger` | Regression test, benchmark **Champion vs Challenger**, đẩy `TUP-*` (`≤ 2` lượt/ngày) |
| 16 | `code_advisor_agent.py` | `SK-20` | AST `src/`/`api/`/`.ts`, traces, docs, `pyproject.toml` | **CHỈ ĐỌC (`0` ghi file):** đề xuất `P0/P1/P2` + diff nháp vào `code_improvement_proposals` |
| 17 | `secretary_reporter_agent.py` | — | Báo cáo Tầng 3, telemetry, hàng chờ duyệt | Tổng hợp digest định kỳ, `architecture-tiers` & triage đề xuất |
| 18 | `form_builder_agent.py` | — | `DocumentAST` / `.docx` Clone đã đạt QA (`HITL #2`) | Trích xuất bản nháp biểu mẫu vận hành (`HITL #3`) + kiểm SHA-256 nguồn |

### 8.3. 24 Markdown Skills (`skills/01..24-*.md`, `version: "1.0.0"`)

> `GET /api/v1/skills` trả đầy đủ `version` (`"1.0.0"`) và `eval_suite_ref` (`7` skill lõi: `SK-03/04/05/09/10/11/15`). Mọi bản vá qua Staging đều **khóa cứng SHA-256 YAML Frontmatter** và tự sao lưu vào `skills/_history/`.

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
| `SK-10` | `10-qa-critic-and-agent-handoff.md` | `qa_critic_agent` | `pro` | Kiểm duyệt 3 tầng + **Semantic Compliance Critic** (`gemini_flash`), tự sửa tối đa 3 vòng *(manual-only)* |
| `SK-11` | `11-conversational-memory-assistant.md` | `chat_memory_agent` | `flash` | Trợ lý Web/Telegram 2 tầng tri thức, trí nhớ dài hạn & **22 công cụ tự chủ** |
| `SK-12` | `12-knowledge-curation-staging.md` | `chat_memory_agent` | `flash` | Quản lý hàng chờ duyệt tay (`skill_patch`, `skill_compaction`, `tool_upgrade`, `staging_7d`) |
| `SK-13` | `13-drive-to-markdown-knowledge-pipeline.md` | `drive_markdown_agent` | `flash` | Chuyển DOCX/XLSX/PDF/OCR → Markdown chuẩn TCVN 6909 + YAML Frontmatter |
| `SK-14` | `14-modality-detection-and-llm-routing.md` | `llm_modality_router_agent` | `flash` | Nhận diện định dạng file: văn bản giữ Local 0đ, PDF scan tự chuyển Gemini OCR |
| `SK-15` | `15-skill-reflection-curation.md` | `skill_reflector` | `flash` | **v2:** gom cụm lỗi QA (`≥ 2` tác vụ/tài liệu), gắn **Shadow A/B**, đề xuất vá/nén Skill *(manual-only)* |
| `SK-16` | `16-programmatic-data-analysis.md` | `specialist_productivity` | `flash` | Phân tích dữ liệu & tính toán định lượng trong Sandbox AST / Docker cô lập |
| `SK-17` | `17-system-coherence-reviewer.md` | `coherence_reviewer_agent` | `flash` | Kiểm toán đồng nhất 4 chiều (`0..100` điểm): Skills ↔ Tools ↔ Vault ↔ RAG ↔ Telemetry *(manual-only)* |
| `SK-18` | `18-learning-governor-gatekeeper.md` | `learning_governor_agent` | `flash` | Cổng kiểm duyệt tự học: chặn Poisoning/Injection/Secret/PII, kiểm định Python Vault *(manual-only)* |
| `SK-19` | `19-python-tool-optimizer-repair.md` | `python_tool_optimizer_agent` | `pro` | Tối ưu & tự sửa lỗi Python Tool Vault (Champion vs Challenger, `≤ 2` lượt/ngày) *(manual-only)* |
| `SK-20` | `20-repo-health-code-advisor.md` | `code_advisor_agent` | `flash` | **CHỈ ĐỌC (`0` ghi file):** quét AST chất lượng code, điểm nóng trace, parity docs & ngân sách Vercel *(manual-only)* |
| `SK-21` | `21-sales-intake-classifier.md` | `sales_intake_agent` | `sales_fast` | Chuẩn hóa 6 nhóm intake, OCR ĐKKD & phân hạng quy mô kép (`EMPLOYEES_AND_DEPTS` / `FARMING_AREA_HA`) |
| `SK-22` | `22-sales-product-codes-rag.md` | `sales_product_code_agent` | `sales_fast` | Quét mã HS FTS5 (`2.424` đoạn), ánh xạ VSIC, IAF EA & ISO 22003 |
| `SK-23` | `23-sales-roadmap-quotation-deck.md` | `sales_quotation_agent` | `sales_deep` | Lộ trình PDCA `M1–M10`, báo giá 2 PA + tỷ giá VCB + Slide 10 trang + bộ 8 tệp |
| `SK-24` | `24-sales-copilot-qa-critic.md` | `sales_qa_critic_agent` | `sales_fast` | QA Critic 7 bất biến (`<= 3` vòng), PDCA QC `8/8` & lưu ký ức `sales_handoff` |

### 8.4. 22 Chat Tools tự chủ (`SK-11`) & 10 Python Vault Tools dựng sẵn

- **22 Chat Tools (Gemini Native Function Calling, `ENABLE_CHAT_TOOL_CALLING=true`):**
  - *Tri thức & trí nhớ (4):* `search_knowledge_base`, `search_long_term_memory`, `save_memory_fact`, `forget_memory_fact`.
  - *SQL Multi-CTE Pháp lý (2):* `query_legal_vertical_and_matrix` *(Ngành dọc hiệu lực luật × Ngành ngang 3 bậc kế thừa × điều khoản ISO; trả `must_cross_check_rag=True`)*, `audit_enterprise_legal_gap` *(đối chiếu hồ sơ/biểu mẫu dự án theo RBAC phiên)*.
  - *Sales Multi-Agent & RBAC (5):* `scan_product_hs_and_industry_codes`, `calculate_iso_quotation` *(tự áp trần chiết khấu RBAC)*, `search_sales_hs_catalog` *(Kiến thức Tổng quát dùng chung — FTS5 `2.424` đoạn)*, `get_vietcombank_usd_rate`, `list_crm_companies` *(cô lập `owner_id` tự động bởi Python; 4 tool nghiệp vụ Sales ẩn khỏi Member có `can_use_sales=false`)*.
  - *Google Drive (2):* `inspect_google_drive_tree`, `fetch_drive_template_preview`.
  - *Sandbox & Python Vault (4):* `run_python_analysis`, `list_python_tools`, `run_saved_python_tool`, `register_python_tool`.
  - *Workflow & Quản trị tự tiến hóa (3):* `propose_iso_plan_hitl1` *(dừng tại HITL #1)*, `review_learning_governance` *(`SK-18`)*, `optimize_or_repair_python_tool` *(`SK-19` inspect/repair/challenger/rollback)*.
  - *Biểu đồ & Tài liệu Word trong Chat (2):* `render_chart_artifact` *(vẽ PNG Pareto/OEE/5S/cột/đường/radar lưu DB)*, `export_chat_docx` *(xuất 01 file `.docx` TCVN 6909 có thể nhúng ảnh PNG hoặc điền trực tiếp file mẫu `.docx` Google Drive)*.
- **10 Built-in Python Vault Tools (`python_tool_vault`, `status='verified'`):**
  - `calc_defect_rate_ppm` *(tỷ lệ lỗi & PPM)*, `calc_process_capability_cpk` *(Cp/Cpk)*, `calc_pareto_80_20` *(Pareto 80/20)*, `calc_5s_audit_score` *(điểm đánh giá 5S)*, `calc_oee_availability_perf_qual` *(OEE = A × P × Q)*, `calc_hira_risk_matrix` *(ma trận rủi ro ISO 45001)*, `calc_fmea_rpn_ap` *(FMEA RPN & Action Priority)*, `calc_six_sigma_dpmo` *(DPMO / Sigma level)*, `calc_iso19011_audit_mandays` *(ngày công đánh giá ISO 19011)*, `calc_aql_sampling_2859` *(lấy mẫu AQL ISO 2859-1)*.
  - Tool mới AI tự tạo **chỉ tự kích hoạt `verified` khi pass 100% AST Whitelist + 100% unit tests trong Sandbox**, hỗ trợ gọi lồng nhau qua `call_tool("ten_tool", payload)` (chống cycle, độ sâu `≤ 4`), lưu lịch sử `python_tool_versions` (**rollback 1 chạm**), và tự cách ly `quarantined` sau `3` lỗi runtime liên tiếp.

---

## 9. Hướng Dẫn Chỉnh Sửa, Tùy Biến & Mở Rộng Dự Án

| Bạn muốn chỉnh sửa / mở rộng gì? | Tệp cần sửa | Sau khi sửa cần làm gì? |
| :--- | :--- | :--- |
| **Đổi model AI, fallback, bật/tắt Telegram, Langfuse, mật khẩu Web** | `.env` *(tham khảo [`.env.example`](.env.example))* | Chạy `.\scripts\install_autostart_task.ps1 -Action restart` |
| **Sửa hướng dẫn / SOP / quy tắc ràng buộc của Agent** | `skills/01..24-*.md` *(chỉ sửa phần thân Markdown, giữ nguyên YAML Frontmatter hoặc cập nhật đúng schema; hoặc duyệt bản vá ở Tab 3)* | Tự nhận ở lượt chạy tiếp theo (chạy `run_coherence_review.py` để kiểm tra `0` ghost tools) |
| **Tinh chỉnh quy tắc kiểm duyệt tự học `SK-18`** | [`configs/learning_governance_rules.yaml`](configs/learning_governance_rules.yaml) & [`knowledge_base/05_doc_control_and_ims/learning_governance_policy.md`](knowledge_base/05_doc_control_and_ims/learning_governance_policy.md) | Chạy `uv run python scripts/run_learning_governor.py --trigger cli --no-auto-reject` |
| **Thêm bộ biểu mẫu `.docx` mẫu mới cho chế độ Clone** | Tải thẳng lên Google Drive vào `01_TAI_LIEU_MAU_TEMPLATES/02_He_Thong_ISO_Don_Le/<CHUAN>_<NAM>/` *(chuyển `.doc` → `.docx`, tối đa 10 cấp & 300 file)* | Không cần sửa code — bấm **Bước 1 (HITL #1)** ở Tab 2 là tự quét thấy |
| **Thêm tiêu chuẩn mới vào danh sách tick ở Tab 2** | `MGMT_OPTIONS` trong [`public/app.js`](public/app.js) *(và thêm mã số vào `_KNOWN_STD_CODES` trong [`src/knowledge/rag_pipeline.py`](src/knowledge/rag_pipeline.py) + `_KNOWN_DRIVE_STD_CODES` trong [`src/tools/drive_tree_tools.py`](src/tools/drive_tree_tools.py))* | Bấm **`Ctrl + F5`** trên trình duyệt + restart backend *(hoặc gõ nhanh ngay vào ô `fMgmtCustom` không cần sửa code)* |
| **Tinh chỉnh cách thay thế in-place `.docx` (placeholder, độ dài prompt, quy tắc viết hoa)** | [`src/formatting/docx_template_tailor.py`](src/formatting/docx_template_tailor.py) | Chạy `pytest -k test_option_a_template_clone` + restart backend |
| **Nới/siết quy tắc QA (ký hiệu cho phép, kiểm tra ngữ nghĩa, lề A4)** | [`src/formatting/tcvn6909_validator.py`](src/formatting/tcvn6909_validator.py), [`src/agents/qa_critic_agent.py`](src/agents/qa_critic_agent.py), `configs/formatting_tcvn6909.yaml` | Chạy `pytest -k "tcvn6909 or semantic"` + restart backend |
| **Thêm công cụ tính toán Python mới vào Vault** | Gọi `POST /api/v1/tools/python-vault/register` hoặc nhờ Chat AI gọi tool `register_python_tool` *(kèm ít nhất 1 unit test)* | Tự verify qua AST + Sandbox ngay lập tức, dùng lại được qua `call_tool()` |
| **Rollback Skill hoặc Python Tool về bản cũ** | **Tab 3** *(nút `Lịch sử` / `Rollback`)* hoặc `POST /api/v1/learning/skills/{id}/rollback` & `/api/v1/tools/python-vault/{name}/rollback` | Skill tự backup `pre_rollback` vào `_history/`; Tool chỉ cho về bản `archived` đạt `100%` test |
| **Quét sức khỏe mã nguồn lõi (`SK-20` chỉ đọc)** | **Tab 3** *(thẻ `SK-20`)* hoặc `POST /api/v1/learning/code-advisor/scan` | Xem đề xuất `P0/P1/P2` + diff nháp; `Accept`/`Dismiss` chỉ đổi cờ DB (`0` ghi file) |
| **Tinh chỉnh ngưỡng dọn dẹp tự động (`Housekeeping`)** | Các biến `HOUSEKEEPING_*` & `ENABLE_CRON_CATCHUP_ON_BOOT` trong `.env` *(xem [`.env.example`](.env.example))* | Restart backend hoặc thử `POST /api/v1/scheduler/housekeeping` *(mặc định `dry_run=true`)* |
| **Bật thu thập web/RSS/Sitemap được cấp phép** | [`configs/authorized_web_sources.yaml`](configs/authorized_web_sources.yaml) *(mặc định `enabled: false, sources: []`)* | Đọc [`services/crawler-worker/README.md`](services/crawler-worker/README.md); chỉ bật cho nguồn có quyền hợp lệ |
| **Thêm Chat Tool mới hoặc REST API mới** | [`src/agents/chat_memory_agent.py`](src/agents/chat_memory_agent.py) + khai báo tên vào `skills/11-conversational-memory-assistant.md` / [`api/main.py`](api/main.py) | Chạy `pytest -v` & `run_coherence_review.py` để xác nhận `SK-11 live parity: OK` |
| **Nạp thêm văn bản luật / tiêu chuẩn / phương pháp vào 7 kho RAG** | Tab 3 Web UI, Telegram `/import`, hoặc `scripts/import_curated_kb.py` | Nếu có chunk lệch model embedding, chạy `scripts/reindex_embeddings.py --provider ollama --only-mismatched --backup` |

> **Quy tắc kiểm chứng trước khi commit / push:**
> ```powershell
> node --check public\app.js
> node --check public\live_topology.js
> node --check public\sales_console.js
> uv run python -m compileall -q src api scripts evals
> uv run --extra dev pytest -q
> uv run python evals/rag_eval.py --use-vector
> uv run python scripts/run_coherence_review.py --no-trace
> ```
> **Tuyệt đối không commit** `.env`, `secrets/*.json`, `data/*.db`, `data/*.bak_*` hay `outputs/`.

---

## 10. Observability, Eval Harness, Hiệu Năng Live & Nhật Ký Nâng Cấp

```powershell
# 1. Đánh giá RAG trên DB thật (chỉ đọc, 30 câu Golden QA — FTS5 & Hybrid Vector bge-m3)
uv run python evals/rag_eval.py
uv run python evals/rag_eval.py --use-vector
uv run python evals/rag_eval.py --save-baseline outputs/rag_baseline.json
uv run python evals/rag_eval.py --compare outputs/rag_baseline.json

# 2. Kiểm toán đồng nhất toàn hệ thống SK-17 (read-only trên RAG & skills/*.md)
uv run python scripts/run_coherence_review.py
uv run python scripts/run_coherence_review.py --seed-db --skip-rag-eval --no-trace --min-score 85 --fail-on-high

# 3. Kiểm duyệt tự học SK-18 (Learning Governor Gatekeeper)
uv run python scripts/run_learning_governor.py --trigger cli --no-auto-reject
uv run python scripts/run_learning_governor.py --trigger cli --json

# 4. Quét sức khỏe mã nguồn chỉ-đọc SK-20 & xem trước Housekeeping (dry-run)
Invoke-RestMethod -Method POST "http://127.0.0.1:8000/api/v1/learning/code-advisor/scan"
Invoke-RestMethod -Method POST "http://127.0.0.1:8000/api/v1/scheduler/housekeeping"
```

### 10.1. Mốc đo hiệu năng & chất lượng live *(06/12/2026 & 14/12/2026 — GTX 1650 4 GB VRAM, Hybrid Chat Gemini)*
**Mốc lịch sử (06/12/2026):**
- **RAG FTS5 (chế độ chat nhanh):** Gate `100%` · Routing `100%` · Hit@1 `92.3%` · Hit@3 `96.2%` · Hit@5 **`100%`** · MRR@5 `0.9455` · avg **`71.1 ms`** / p95 **`170.3 ms`**.
- **RAG Hybrid Vector (`1,684/1,684` `ollama:bge-m3` `1024`-dim):** Gate `100%` · Routing `100%` · Hit@1 **`96.2%`** · Hit@3 **`100%`** · Hit@5 **`100%`** · MRR@5 **`0.9808`** · warm avg **`250.1 ms`** / p95 **`284.2–339.4 ms`** *(giảm `-80.9%` avg / `-90.0%` p95 so với trước Pha 1)*.
- **Chất lượng xuất hồ sơ thực tế (`47` tài liệu):** First-pass QA `per-doc` **`72.3%` (`34/47`)**, đạt cuối cùng **`91.5%` (`43/47`)**.
- **Tài nguyên khi rỗi:** Backend Python **`~61 MB` RAM**, Ollama **`~11 MB` RAM** (`keep_alive=15m` tự giải phóng VRAM), SQLite `integrity_check = ok` (`37.05 MB`, phân mảnh `0.5%`).

**Mốc đo hiệu năng & chất lượng mới nhất (14/12/2026):**
- **RAG Hybrid Vector (`1,736/1,736` = 100% `ollama:bge-m3` `1024`-dim):** `0` fallback hash, `POST /api/v1/rag/search` (3 kho) warm **`194.81 ms`** (`9` hits), điểm `SK-17` trên DB thật **`89/100 [HEALTHY]`** (`RAG=24/25`), kiểm toán CI seed **`97/100 [HEALTHY]`**.
- **HITL #3 Biểu mẫu vận hành trên `76` tài liệu thật (`ISO-92A121AE`):** `POST /api/v1/forms/{task_id}/drafts` đạt **`12.52s`** (nhanh hơn ~7.2× so với `90.7s` trước tối ưu), **`50` biểu mẫu sạch**, `0` lỗi Gemini.
- **Khởi động Local (`start_local_tunnel.ps1`):** `uvicorn` sẵn sàng trong **`~7–10s`** (Ollama nạp nền bất đồng bộ khi chạy Hybrid Cloud), HTTP `/health` **`21.36 ms`**.
- **Telegram Interactive Workspace, Guided Wizard, RBAC, Bulk HITL #3 & GZip/Cache Live (`:8000`):** Nhận diện tách biệt đủ **`6` đợt xây dựng hồ sơ**, render trọn bộ thẻ đóng khung HTML & nút inline với kích thước `callback_data` tối đa **`56/64 bytes`** (gồm cả Wizard `/build` và nút **`✅ Duyệt tất cả`** `p:<task_id>:fall`); `GET /styles.css?v=enterprise-dark-6` trả `200 gzip` + `Cache-Control: public, max-age=604800, immutable`, `GET /` trả `200 gzip` + `no-cache, must-revalidate` (SSE `/stream` bỏ qua GZip không đệm); bộ test đầy đủ **`60 passed, 1 skipped`** (gồm RBAC đa người dùng, GZip/Cache/VPS deploy, Telegram Wizard HITL #1→#2→#3 + Chat kết hợp Luật/ví dụ RBAC, và Duyệt hàng loạt HITL #3 Web/Telegram), `SK-20` critical **`0`**, **`0`** lỗi `check_config_doc_parity`.

### 10.2. Nhật ký nâng cấp lộ trình Self-Evolving v0.4
| Giai đoạn | Nâng cấp chính |
| :--- | :--- |
| **Sidecar `v1.2`** | Node.js/TS Crawler Worker tách biệt (Crawlee v4 + Scrapy v2.20 + Scrapling v0.5.2 compliant upgrades, fail-closed `enabled: false`). |
| **Pha 0** | Adaptive embedding sub-batch (`16→8→4→2→1`), non-destructive vector guard, mặc định `gemini-2.5-flash`, đồng nhất `100%` `ollama:bge-m3`. |
| **Pha 1** | Telemetry v2 monotonic tokens + OTLP `gen_ai.usage.*`, Circuit Breaker `429/503` `180s`, RAM vector snapshot cache + LRU query-embedding, 8 regex `SK-18` + `strip_invisible_ai_chars()`, xóa toàn bộ silent `except Exception: pass` *(khóa AST guard)*. |
| **Pha 2** | Sandbox hardening (`ast.Pow`, nhân lặp, `384 MB` RAM cap), **Python Tool Vault v2** (`10` builtin ISO tools, versioning, rollback 1 chạm), **`SK-19` Optimizer & Auto-Repair** (`≤ 2` lượt/tool/ngày). |
| **Pha 3** | **Eval-Gated Skill Evolution:** `version: "1.0.0"`, `SK-15` v2 gom cụm `≥ 2`, **Shadow A/B Replay** (21 ca), **Compaction** (`≥ 4` patch / `> 150` dòng), **Scorecard**, rollback `_history/` 1 chạm. |
| **Pha 4** | **`SK-20` Read-Only Code Advisor** (4 bộ phân tích stdlib, `code_improvement_proposals`), **Tab 3 Diff & Governance Studio**, đồng bộ tài liệu toàn diện. |
| **Tinh chỉnh & Housekeeping** | Tách `first_pass_qa_rate_per_doc` + `final-pass` (emit `doc_code`), chuẩn hóa `14/14` anchor `SK-20`, trả `version` ở `GET /api/v1/skills`, **Housekeeping tự động + catch-up cron khi bật laptop trễ** (`POST /api/v1/scheduler/housekeeping`). |
| **HITL #3, Live Agents & Tối ưu 12/2026** | Cổng **HITL #3** trích xuất biểu mẫu `.docx`/AST (`operational_form_renderer.py`, bỏ schema constraints gây `too many states`, fallback JSON an toàn trong `generate_structured`, chạy song song `ThreadPoolExecutor`), ngăn kéo **Live Agents** (`live_graph_bus` SSE), tối ưu `HttpOptions` timeout/retry Gemini, TTL cache `60s` Docker/LibreOffice, `asyncio.to_thread` ở upload routes, SQLite `busy_timeout=30000` + `load_chat_workflow_context`, và bổ sung **3 tiêu chí AST chức năng** vào `SK-20`. |
| **Telegram Workspace 12/2026** | Nâng cấp Telegram Gateway thành workspace thẻ HTML đóng khung, tự đăng ký lệnh `setMyCommands`, tách riêng từng đợt hồ sơ *(Công ty · Thời gian · Hệ thống)*, tải `.docx` lẻ & `.zip` trọn bộ, duyệt & xuất **HITL #3 (`.docx`/`.xlsx`)**, giám sát & kích hoạt **Nghiên cứu / `SK-18`**, gợi ý **Next-Step HMAC (`≤ 64 bytes`)**, và tách modular `telegram_ui.py` (`794 LOC`) + `telegram_actions.py` (`441 LOC`) đạt `SK-20`. |
| **RBAC Đa người dùng & Cô lập Doanh nghiệp (12/2026)** | Bổ sung `src/core/user_auth.py` (`platform_users`, PBKDF2-SHA256, token HMAC `iso1.*`) + `api/auth_routes.py`, phân quyền `Admin` vs `Member` Whitelist xuyên Web & Telegram, cô lập doanh nghiệp theo `owner_id`, khóa cứng Tab 3 & 3 chat tools quản trị với `member`, quản lý tài khoản ngay tại Tab 3. |
| **GZip/Cache Tĩnh & VPS VN/SG 1-Command Deploy (12/2026)** | Thêm `_SelectiveGZipMiddleware` (bỏ qua SSE `/stream` & tệp nhị phân) + `_static_file_response`/`_CachedStaticFiles` trong `api/main.py`; tạo bộ deploy 1 lệnh VPS VN/Singapore (`docker-compose.vps.yml`, `deploy/Caddyfile.example` `flush_interval -1`, `scripts/deploy_vps.sh`, `DEPLOY_VPS_VN_SG.md`). |
| **Telegram Wizard, Chat Luật+Ví dụ & Duyệt Hàng Loạt HITL #3 (12/2026)** | Thêm `api/gateways/telegram_wizard.py` (`/build`, `/cancel` đủ Khối A/B/C công ty mới/cũ → HITL #1→#2→#3), tự hợp nhất `GATEWAY_ADMIN_USER_IDS` vào allowlist Fail-Closed, tách sạch ngữ cảnh chat kết hợp `_expand_combined_legal_buckets` + `_build_authorized_enterprise_examples_block` (cô lập RBAC, cập nhật `SK-11`), và bổ sung duyệt hàng loạt HITL #3 trên cả Web (`api/forms_bulk_routes.py`, `/app.js?v=enterprise-dark-7`) lẫn Telegram (`p:<task_id>:fall`). |
| **SQL Multi-CTE Pháp lý (21/12/2026)** | Thêm 6 bảng pháp lý (`migrations/001_add_legal_cte_matrix.sql`), 4 YAML seed (`15` văn bản), `src/knowledge/legal_cte_engine.py`, 2 chat tools (`query_legal_vertical_and_matrix`, `audit_enterprise_legal_gap`), `evals/test_legal_cte.py`. |
| **Tích hợp ISO Sales Multi-Agent & Dynamic RBAC (21/12/2026)** | Port sạch `src/sales/` (8 Sales Agents, QA Critic 7 bất biến, 12 Golden Evals `E01–E12`, PDCA QC `8/8`, xuất lazy `.pptx`), `api/sales_routes.py` (16 endpoints + webhook fail-closed), `api/gateways/telegram_sales.py` (`/sales`, `/hs`, `/quote`, `/crm`), Tab 5 `public/sales_console.js`, 4 Skills mới (`SK-21..24`), 5 Sales chat tools (`17 → 22`), `UserPermissions` động + nút `Sửa quyền` Tab 3. |
| **Phân Tầng Kho Tri Thức 2 Lớp & HS-code Dùng Chung (21/12/2026)** | Tổ chức `configs/knowledge_buckets.yaml` thành **Kiến thức Tổng quát** (dùng chung gồm `kb_org_products` & `sales_hs_catalog_fts` `2.424` đoạn) và **Kiến thức Nghiệp vụ** (lọc động RBAC: Chuyên gia / Sales / Marketing dự kiến), nạp không phá hủy giữ nguyên `1.819` vector cũ (`1.826` chunks tổng), nhóm chips/dropdown Web UI & `evals/test_knowledge_taxonomy_rbac.py`. |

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
  3. `pytest -v` (60 passed, 1 skipped — cô lập DB tạm).
  4. `rag_eval.py --seed-db --min-gate-acc 0.90 --min-routing-acc 0.85 --min-hit5 0.85`.
  5. `run_coherence_review.py --seed-db --skip-rag-eval --no-trace --min-score 85 --fail-on-high`.

---

## 11. Cấu Trúc Mã Nguồn & Cơ Sở Dữ Liệu (42 Bảng)

- `ISO_ON.bat`, `ISO_OFF.bat`, `ISO_TOGGLE.bat`, `ISO_TUNNEL.bat` — Bộ 4 nút nhấn 1 chạm trên Windows (bật Local + mở Web, shut down sạch gồm cả Ollama, toggle, mở Cloudflare Tunnel).

- `api/` — `main.py` (83 FastAPI endpoints + RBAC middleware + `_SelectiveGZipMiddleware` + `_CachedStaticFiles`), `auth_routes.py`, `forms_bulk_routes.py`, `sales_routes.py` (16 endpoints `/api/v1/sales/*` + `/api/v1/webhooks/lead` fail-closed), `index.py` (entry Vercel), `scheduler.py`, `gateways/` (`base_gateway.py`, `telegram_adapter.py`, `telegram_ui.py`, `telegram_actions.py`, `telegram_wizard.py`, `telegram_sales.py`).
- `configs/` — `models.yaml`, `knowledge_buckets.yaml` *(2 tầng: Tổng quát vs Nghiệp vụ)*, `formatting_tcvn6909.yaml`, `field_applicability.yaml`, `mcp_servers.yaml` *(`google_drive_iso` + `sales_iso_mcp`)*, `learning_governance_rules.yaml`, `authorized_web_sources.yaml`, `research_syllabus.yaml`, `sales_kb/` *(4 tệp YAML bảng giá, ngành & quy mô Sales)*.
- `skills/` — 24 tệp Markdown Skills (`SK-01` → `SK-24`, `version: "1.0.0"`); bản sao lưu nằm tại `skills/_history/` (gitignored).
- `src/sales/` — Phân hệ **ISO Sales Multi-Agent** (`repository.py`, `hs_catalog_fts.py`, `schemas.py`, `exchange_rate.py`, `pricing_calculator.py`, `orchestrator.py`, `golden_evals.py`, `delivery_handoff.py`, `agents/`, `exporters/`).
- `src/agents/` — 18 module agent lõi ánh xạ 3 tầng.
- `src/core/` — `settings.py`, `user_auth.py` *(Granular RBAC `UserPermissions`, PBKDF2-SHA256, `platform_users`, `canonical_owner_id`, `idx_platform_users_tg_unique`)*, `guardrails_pii.py`, `state.py`, `llm_router.py`, `hardware_profiler.py`, `skill_loader.py`, `guardrails.py`, `telemetry.py`, `live_graph_bus.py`, `housekeeping.py`, `tier_architecture.py`.
- `src/graphs/` — `main_workflow.py` (LangGraph `StateGraph`, HITL #1/#2, per-doc execution).
- `src/knowledge/` — `db_adapter.py`, `ingestion.py`, `rag_pipeline.py` *(2-tier `allowed_buckets_for_principal` & `taxonomy_summary`)*, `legal_cte_engine.py`, `persistent_store.py`, `session_compressor.py`, `staging_memory.py`, `learning_store.py`, `web_staging_bridge.py`, `deep_research_engine.py`, `autonomous_research_loop.py`, `memory.py`.
- `src/tools/` — `drive_tree_tools.py`, `markdown_converter.py`, `multimodal_parsers.py`, `office_tools.py`, `sandbox_executor.py`, `python_tool_vault.py`, `legal_chat_tools.py`, `sales_chat_tools.py`.
- `src/formatting/` — `docx_template_tailor.py` *(clone & sửa `.docx` in-place giữ layout XML + TextBox + slot cache)*, `operational_form_renderer.py` *(xuất biểu mẫu `.docx`/`.xlsx` HITL #3 sau duyệt)*, `docx_edit_delta.py` *(học chênh lệch `.docx` đã duyệt, ẩn PII)*, `tcvn6909_validator.py`, `tcvn6909_docx_engine.py`, `chart_renderer.py` *(vẽ biểu đồ NSCL/ISO sang PNG thuần Pillow)*, `org_chart_renderer.py`, `visual_preview.py`.
- `src/protocols/` — `a2a_server.py` (`/.well-known/agent.json`), `mcp_client.py`, `gdrive_mcp_server.py`.
- `scripts/` — `deploy_vps.sh` *(deploy 1 lệnh VPS VN/Singapore)*, `start_local_tunnel.ps1`, `install_autostart_task.ps1`, `import_curated_kb.py`, `reindex_embeddings.py`, `run_coherence_review.py`, `run_learning_governor.py`.
- `deploy/` & root compose — `docker-compose.vps.yml`, `deploy/Caddyfile.example`, `DEPLOY_VPS_VN_SG.md` *(triển khai VPS 24/7 VN/SG với Auto-HTTPS Caddy `flush_interval -1` hoặc Cloudflare Tunnel)*.
- `evals/` — `test_suite.py`, `sales_eval_suite.py`, `test_rbac_web_telegram.py`, `test_legal_cte.py`, `test_knowledge_taxonomy_rbac.py`, `golden_qa.yaml`, `rag_eval.py`.
- `public/` — Web SPA tĩnh 5 tab (`index.html`, `styles.css`, `app.js`, `sales_console.js`, `config.js`, `live_topology.js`, `live_topology.css`).
- `ui/` — Giao diện Streamlit cục bộ tùy chọn (`uv sync --extra local-ui && uv run streamlit run ui/app.py`).
- `services/crawler-worker/` — Sidecar **Node.js / TypeScript `v1.3`** tách biệt (`redirect: 'manual'`, DNS-SSRF, `clip-path`, `crawlee@^3.13.0` cho mode `playwright` tùy chọn, loại khỏi Vercel/Python Docker).
- `docs/` — `AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`, `EXTERNAL_AI_KB_INGESTION_PROMPT.md`, `ISO_AGENT_OPERATIONAL_DESIGN_REPORT.md`.

**Cơ sở dữ liệu kép (`DualDatabaseAdapter` — 39 bảng chính + 3 bảng ảo SQLite FTS5 = 42 bảng):** gồm 26 bảng lõi ban đầu + 6 bảng ma trận pháp lý (`migrations/001_add_legal_cte_matrix.sql`) + 8 bảng `sales_*` (`migrations/002_add_sales_domain_and_rbac.sql`) + `sales_hs_catalog_fts` (`2.424` đoạn).

---

## 12. Nguyên Tắc An Toàn, Bảo Mật & Vận Hành Dài Hạn

- **Không tự sửa mã nguồn lõi:** `SK-20` cưỡng chế `READ_ONLY_MODE = True` (`0` ghi đĩa); `SK-15`/`SK-19` chỉ đẩy đề xuất vào `knowledge_staging_buffer` qua cổng `SK-18` chờ con người duyệt tay; mọi tệp `skills/*.md` đều khóa **SHA-256 YAML Frontmatter** và sao lưu `skills/_history/`.
- **Mật khẩu khi chia sẻ Internet:** Khi chạy `ISO_TUNNEL.bat` (Cloudflare Tunnel công khai), **bắt buộc đặt `ACCESS_PASSWORD`** trong `.env` (chạy thuần `localhost:8000` có thể để trống).
- **Bảo vệ bí mật & PII:** Không bao giờ commit `.env`, `secrets/*.json`, `data/*.db*`, `outputs/`; `SK-20` từ chối đọc `.env*`; `docx_edit_delta.py` và `tool_failure_events` tự động ẩn PII (tên DN, MST, email, SĐT) & khóa API.
- **Tuân thủ khi thu thập web (Sidecar `v1.2`):** Fail-closed allowlist (`enabled: false`), bắt buộc `robots.txt`, chống SSRF; **không** hỗ trợ tự động đăng nhập tài khoản bên thứ ba, vượt tường phí, né bot/stealth hay vượt CAPTCHA.
- **Lộ trình mở rộng:** SQLite WAL + Hybrid Chat Gemini tối ưu cho **1–5 người dùng** trên máy cá nhân; khi mở rộng **10+ người dùng đồng thời**, chuyển `DATABASE_URL` sang Supabase/Neon PostgreSQL (cân nhắc bổ sung `psycopg_pool`) và nạp bổ sung tài liệu cho các kho RAG mỏng (`< 10` chunks). Giữ `[project].dependencies` lõi gọn nhẹ (`18` gói, `18/28`, `< 120 MB` trần Vercel Serverless; `python-pptx` nằm riêng trong optional extra `sales`).
