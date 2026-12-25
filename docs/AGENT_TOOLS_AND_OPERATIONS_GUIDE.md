# Sổ Tay Chi Tiết Công Cụ, Agents & Vận Hành Triển Khai (`iso-agent-platform` v0.3.0)

Tài liệu tham chiếu kỹ thuật đầy đủ cho việc **vận hành, tích hợp, kiểm định và mở rộng** toàn bộ hệ thống Multi-Agent AI (`iso-agent-platform`, **Blueprint v3.0 Hybrid — Self-Evolving Agentic System**).

> **Cập nhật Self-Evolving v0.4 + Chat Rich Output v2 + HITL #3 + Live Agents + Sales Multi-Agent & RBAC:** hệ thống hiện có **18 module Agent** (`src/agents/`) + phân hệ **`src/sales/` (8 Sales Agents & QA Critic)**, **24 Markdown Skills (`SK-01` → `SK-24`, `v1.0.0`)**, **22 Chat Tools** *(gồm 5 Sales Tools có RBAC)*, **10 builtin ISO Python Tools**, **83 FastAPI endpoints** trong `api/main.py` (+ **`api/sales_routes.py`** cho `/api/v1/sales/*` & `/api/v1/webhooks/lead`), **25+ bảng DB** *(kèm 8 bảng `sales_*` & `sales_hs_catalog_fts`)*, **20+ loại sự kiện JSONL Telemetry v2**, **Housekeeping tự động + catch-up cron khi mở máy trễ**, và **Tab 3 Diff & Governance Studio + Tab 5 Sales Console**.

---

## Mục Lục

1. [Kiến Trúc 6 Lớp & Luồng Phối Hợp Agents](#1-kiến-trúc-6-lớp--luồng-phối-hợp-agents)
2. [Danh Mục 18 Module Agents & 24 Markdown Skills (`SK-01` → `SK-24`)](#2-danh-mục-18-module-agents--24-markdown-skills-sk-01--sk-24)
3. [15 Công Cụ Tự Chủ Cho Gemini Chat (`SK-11` Native Function Calling)](#3-15-công-cụ-tự-chủ-cho-gemini-chat-sk-11-native-function-calling)
4. [Self-Growing Python Tool Vault v2 & Sandbox (`SK-16`, `SK-19`)](#4-self-growing-python-tool-vault-v2--sandbox-sk-16-sk-19)
5. [Công Cụ Nội Bộ Luồng Workflow, RAG, OCR & Xuất Word](#5-công-cụ-nội-bộ-luồng-workflow-rag-ocr--xuất-word)
6. [Bảng Đầy Đủ 83 API Endpoints (`api/main.py` & A2A)](#6-bảng-đầy-đủ-83-api-endpoints-apimainpy--a2a)
7. [Bảng Đầy Đủ 6 CLI Scripts & RAG Eval Harness](#7-bảng-đầy-đủ-6-cli-scripts--rag-eval-harness)
8. [Vận Hành Telegram Gateway & Xác Thực HMAC](#8-vận-hành-telegram-gateway--xác-thực-hmac)
9. [Giám Sát (JSONL Telemetry + Langfuse OTLP/HTTP) & CI/CD](#9-giám-sát-jsonl-telemetry--langfuse-otlphttp--cicd)
10. [Bảng Tham Chiếu Toàn Bộ Biến Môi Trường (`.env`)](#10-bảng-tham-chiếu-toàn-bộ-biến-môi-trường-env)
11. [Checklist Triển Khai, Mở Rộng Agent & Xử Lý Sự Cố](#11-checklist-triển-khai-mở-rộng-agent--xử-lý-sự-cố)

---

## 1. Kiến Trúc 6 Lớp & Luồng Phối Hợp Agents

```mermaid
flowchart TB
    subgraph L1["Lớp 1 — Clients & Gateways"]
        WEB["Web SPA (public/)\n4 Tabs + SSE Stream"]
        TG["Telegram Bot Gateway\nLong Polling + Allowlist + HMAC"]
        ST["Streamlit UI (ui/app.py)\nTùy chọn cục bộ"]
    end

    subgraph L2["Lớp 2 — Multi-Agent Orchestration (LangGraph)"]
        CHAT["chat_memory_agent (SK-11)\nMulti-turn + 15 Native Tools"]
        ING["intake_agent (SK-01)"] --> BOSS["boss_agent (SK-03)\nMaster Plan IMS"]
        BOSS --> HITL1{{"HITL #1\nNgười dùng duyệt"}}
        HITL1 -->|Duyệt| DR["drive_router_agent (SK-02, SK-04)"]
        DR -->|">= 2 miền"| SUB["sub_agent_runner (<= 3 nhánh)\nCorrective RAG <= 3 vòng"]
        SUB --> SPEC["specialist_agents (SK-05..08)"]
        DR -->|"< 2 miền"| SPEC
        SPEC --> FMT["formatter_agent (SK-09)\nTCVN 6909:2001 DOCX"]
        FMT --> QA["qa_critic_agent (SK-10)\n3 Tầng + Semantic Critic"]
        QA -->|"Lỗi (<= 3 vòng)"| SPEC
        QA -->|"Sửa đạt (retry >= 1)"| REFL["skill_reflector (SK-15)\nĐề xuất skill_patch"]
        QA -->|Đạt| HITL2{{"HITL #2\nTải bộ tài liệu .docx"}}
        HITL2 -->|"Tạo form từ tài liệu QA đạt"| HITL3{{"HITL #3\nDuyệt biểu mẫu vận hành"}}
        HITL3 -->|Duyệt| FORMS["Lưu & tải DOCX / XLSX"]
    end

    subgraph L3["Lớp 3 — Hybrid LLM Router & 24 Skills"]
        RTR["GeminiRouter\ngemini-2.5-flash -> gemini-4-hydrogen\nOllama qwen2.5:7b + bge-m3"]
        HWP["HardwareProfiler\ngreen / yellow / red / cloud_managed"]
        SKL["SkillRegistry (skills/01..20-*.md)\nKhóa SHA-256 Frontmatter + v1.0.0"]
    end

    subgraph L4["Lớp 4 — 7 Kho RAG & Trí Nhớ Bền Vững"]
        DB[("DualDatabaseAdapter\nSQLite WAL / PostgreSQL Pooler\n19 bảng + 2 FTS5 = 21 bảng")]
        RAG["7 Kho RAG + FTS5 + bge-m3\nRRF + Boost + RAM Cache"]
        LTM["client_long_term_memory\n+ FTS5 Cold Archive + Lineage"]
        VAULT["python_tool_vault v2 + template_slot_maps\n10 built-in + slot cache 0-token"]
    end

    subgraph L6["Lớp 6 — Guardrails, Telemetry, SK-17..SK-20"]
        SBX["sandbox_executor (SK-16)\nAST Subprocess / Docker"]
        TEL["telemetry.py\n17 JSONL events + Langfuse OTLP/HTTP"]
        COH["coherence_reviewer_agent (SK-17)\nKiểm toán 4 chiều (0..100)"]
        GOV["learning_governor_agent (SK-18)\nCổng kiểm duyệt tự học + Handoff"]
        OPT["python_tool_optimizer_agent (SK-19)\nAuto-repair + Champion/Challenger"]
        ADV["code_advisor_agent (SK-20)\nCHỈ ĐỌC — 0 ghi file mã nguồn"]
    end

    L1 --> L2
    L2 --> L3
    L2 --> L4
    L2 --> L6
```

**Tối ưu thông minh theo phần cứng (`HardwareProfiler`):**
- Khi chạy **Ollama Local trên GPU VRAM 4 GB (như GTX 1650 — trạng thái `yellow`)**: tự giữ `effective_num_ctx=4096`, chạy **Sub-Agents tuần tự (`sequential_bounded`)** và **Specialist `max_workers=1`**, bỏ qua nạp `bge-m3` lúc đang chat (dùng FTS5 `< 40 ms` để tránh Ollama đẩy `qwen2.5:7b` khỏi VRAM), và tự bỏ qua **Semantic Compliance Critic** trên Ollama để giữ tốc độ phản hồi.
- Khi chạy **Hybrid (Phương án A — `LLM_PROVIDER=ollama`, `CHAT_LLM_PROVIDER=gemini`)**: Chat & `CLONE_TEMPLATE` dùng Cloud Gemini **`gemini-2.5-flash`** (`+13 tools`, tự fallback sang `gemini-4-hydrogen`, và hạ cánh xuống Ollama Local nếu mất mạng/hết quota), còn `bge-m3` embedding chạy miễn phí cục bộ.
- Khi **HITL #1 đã duyệt (`hitl_1_approved=True` & có `master_plan`)**: `_route_start` nhảy thẳng vào `drive_router`, không chạy lặp `intake → boss`.

---

## 2. Danh Mục 18 Module Agents & 24 Markdown Skills (`SK-01` → `SK-24`)

### 2.1. 18 Module Agent (`src/agents/`)

| # | Tệp Python (`src/agents/`) | Skills sử dụng | Trách nhiệm cốt lõi |
| :-: | :--- | :---: | :--- |
| 1 | `intake_agent.py` | `SK-01` | Kiểm tra hợp lệ `CompanyProfile` 3 khối; gọi parser bóc PDF sơ đồ tổ chức, ảnh lưu đồ sản xuất, Excel học viên |
| 2 | `drive_router_agent.py` | `SK-02`, `SK-04` | Quét cây Google Drive **Tree-First**, ghép template Trụ cột 01 và truy xuất RAG đa kho |
| 3 | `boss_agent.py` | `SK-03` | Lập `MasterDocumentPlan`, phát hiện tích hợp **IMS** & lược bỏ quy trình trùng lặp, lập `sub_tasks` (`≤ 3` nhánh) |
| 4 | `sub_agent_runner.py` | `SK-04` | Chạy tối đa **3 Dynamic Sub-Agents** (Read-Only, `Send()` song song hoặc tuần tự trên GPU nhỏ), **Corrective RAG `≤ 3` vòng**, dừng sớm khi token budget `< 25%`, gộp thành `research_brief_vi` |
| 5 | `specialist_agents.py` | `SK-05`..`SK-08` | 4 chuyên gia soạn thảo `DocumentAST` (ISO/IMS, NSCL, Hợp chuẩn/Hợp quy, Đào tạo/ĐGNB); nhận `research_brief_vi`, gắn cờ `drafted_by` (`llm \| deterministic_fallback \| dry_run`) |
| 6 | `formatter_agent.py` | `SK-09` | Chuyển `DocumentAST` → file `.docx` chuẩn **TCVN 6909:2001**, tự xoay ngang Landscape cho bảng `≥ 7` cột |
| 7 | `qa_critic_agent.py` | `SK-10` | Kiểm duyệt 3 tầng (rò rỉ mẫu cũ, XML `.docx` & TCVN 6909, Gemini Vision PNG) + **Semantic Compliance Critic** (`gemini_flash`), vòng sửa tối đa 3 lần |
| 8 | `chat_memory_agent.py` | `SK-11`, `SK-12` | Trợ lý Web/Telegram multi-turn, **2 tầng tri thức**, trí nhớ dài hạn `direct_long_term` + nén nền khử mâu thuẫn + **22 native chat tools** *(chọn độ chi tiết `fast/standard/deep`, 5 Sales Tools, vẽ biểu đồ PNG & xuất `.docx` trực tiếp)* |
| 9 | `drive_markdown_agent.py` | `SK-13` | Chuyển DOCX/XLSX/PDF/OCR → Markdown chuẩn TCVN 6909 kèm YAML Frontmatter, lưu bản sao `knowledge_base/_converted_markdown/` |
| 10 | `llm_modality_router_agent.py` | `SK-14` | Nhận diện `modality_tag` (`NATIVE_MARKDOWN`, `STRUCTURED_DOCX`, `PDF_TEXT_LAYER`, `PDF_SCANNED_IMAGE`...); PDF scan tự chuyển Gemini OCR |
| 11 | `skill_reflector.py` | `SK-15` | Chỉ chạy khi `retry_count ≥ 1` & `qa_passed_all=True`; rút bài học đề xuất `skill_patch` vào `knowledge_staging_buffer` (**không tự sửa file**) |
| 12 | `coherence_reviewer_agent.py` | `SK-17` | Kiểm toán đồng nhất 4 chiều (`0..100` điểm, read-only), hỗ trợ `--stage-patches`, `--with-llm` và cổng CI `--min-score` / `--fail-on-high` |
| 13 | `learning_governor_agent.py` | `SK-18` | Cổng kiểm duyệt tự học: 5 tool nội bộ (`gov_*`), rulebook `configs/learning_governance_rules.yaml`, chặn Poisoning/Injection/Secret/PII/Frontmatter escape, kiểm định Python AST+Sandbox, lưu `learning_audit_reports` & phát `HandoffMessage` về `boss_agent` |
| 14 | `python_tool_optimizer_agent.py` | `SK-19` | Tối ưu hóa & tự sửa lỗi `python_tool_vault`: 5 tool nội bộ (`opt_*`), trần `≤ 2` lượt/tool/ngày, benchmark **Champion vs Challenger** `N=5`, đẩy `tool_upgrade` (`TUP-*`) qua `SK-18` chờ duyệt tay |
| 15 | `skill_evolution_engine.py` | `SK-15` | Động cơ tiến hóa Skill có cổng kiểm định: gom cụm lỗi `>= 2` Jaccard bigram, **Shadow A/B Replay** (21 ca `evals/skill_shadow_cases.yaml`), **Skill Compaction** (`>= 4` patch / `> 150` dòng), **Scorecard per-task & per-round** |
| 16 | `code_advisor_agent.py` | `SK-20` | **CHỈ ĐỌC TUYỆT ĐỐI (`0` ghi file, chặn `.env`):** 5 tool nội bộ (`adv_*`), 4 bộ phân tích stdlib (AST chất lượng code, điểm nóng trace, parity cấu hình/tài liệu, ngân sách `< 120 MB` Vercel), lưu `code_improvement_proposals` |
| 17 | `secretary_reporter_agent.py` | — | Báo cáo Tầng 3 Thư ký: tổng hợp digest định kỳ, `architecture-tiers`, triage đề xuất |
| 18 | `form_builder_agent.py` | — | Trích xuất bản nháp biểu mẫu vận hành **HITL #3** từ `DocumentAST` / `.docx` Clone đã đạt QA, kiểm SHA-256 nguồn |

### 2.2. 24 Markdown Skills (`skills/01..24-*.md`, `version: "1.0.0"`)

Mọi tệp Skill đều bắt buộc có khối **YAML Frontmatter** hợp lệ (`skill_id`, `name`, `owner_agent`, `model_tier`, `allowed_tools`, `knowledge_buckets`, `handoff_targets`, `max_iterations`). Khi vá tự động qua `apply_skill_patch_safely()`, hệ thống **sao lưu bản gốc vào `skills/_history/`** và **khóa cứng SHA-256 của YAML Frontmatter** (cấm tuyệt đối sửa `allowed_tools` / `knowledge_buckets` — *No Privilege Escalation*).

- `SK-01` (`01-intake-and-org-tree-scan.md`) • `gemini_flash` • `intake_agent`
- `SK-02` (`02-drive-tree-navigation.md`) • `gemini_flash` • `drive_router_agent`
- `SK-03` (`03-ims-integration-planner.md`) • `gemini_pro` • `boss_agent`
- `SK-04` (`04-rag-multi-bucket-routing.md`) • `gemini_flash` • `drive_router_agent` *(đủ cả 7 `search_kb_*` + `multi_bucket_rag_search`)*
- `SK-05` (`05-iso-document-tailoring.md`) • `gemini_pro` • `specialist_iso`
- `SK-06` (`06-productivity-tools-pack.md`) • `gemini_pro` • `specialist_productivity`
- `SK-07` (`07-conformity-tcvn-qcvn-pack.md`) • `gemini_pro` • `specialist_conformity`
- `SK-08` (`08-training-and-audit-pack.md`) • `gemini_flash` • `specialist_training`
- `SK-09` (`09-tcvn6909-docx-formatting.md`) • `gemini_flash` • `formatter_agent`
- `SK-10` (`10-qa-critic-and-agent-handoff.md`) • `gemini_pro` • `qa_critic_agent`
- `SK-11` (`11-conversational-memory-assistant.md`) • `gemini_flash` • `chat_memory_agent` *(đồng bộ 1:1 với 13 tools runtime)*
- `SK-12` (`12-knowledge-curation-staging.md`) • `gemini_flash` • `chat_memory_agent`
- `SK-13` (`13-drive-to-markdown-knowledge-pipeline.md`) • `gemini_flash` • `drive_markdown_agent`
- `SK-14` (`14-modality-detection-and-llm-routing.md`) • `gemini_flash` • `llm_modality_router_agent`
- `SK-15` (`15-skill-reflection-curation.md`) • `gemini_flash` • `skill_reflector`
- `SK-16` (`16-programmatic-data-analysis.md`) • `gemini_flash` • `specialist_productivity`
- `SK-17` (`17-system-coherence-reviewer.md`) • `gemini_flash` • `coherence_reviewer_agent`
- `SK-18` (`18-learning-governor-gatekeeper.md`) • `gemini_flash` • `learning_governor_agent` *(5 internal tools `gov_*`, khóa bảo vệ manual-only cho `SK-10`/`SK-15`/`SK-17`/`SK-18`/`SK-19`/`SK-20`)*
- `SK-19` (`19-python-tool-optimizer-repair.md`) • `gemini_pro` • `python_tool_optimizer_agent` *(5 internal tools `opt_*`, trần `≤ 2` lượt/tool/ngày, manual-only)*
- `SK-20` (`20-repo-health-code-advisor.md`) • `gemini_flash` • `code_advisor_agent` *(5 internal tools `adv_*`, **CHỈ ĐỌC**, manual-only)*

---

## 3. 15 Công Cụ Tự Chủ Cho Gemini Chat (`SK-11` Native Function Calling)

Được khai báo tại `_build_chat_tools()` trong `src/agents/chat_memory_agent.py`. Kích hoạt khi chat chạy bằng **Gemini** và `ENABLE_CHAT_TOOL_CALLING=true` (`max_tool_rounds=4`, tối đa 4 function calls/lượt).

| # | Tên Tool | Tham số chính (`*` = bắt buộc) | Hành vi & Ràng buộc an toàn |
| :-: | :--- | :--- | :--- |
| 1 | `search_knowledge_base` | `query*`, `bucket=""`, `top_k=3` (`1..5`) | Tra cứu 7 kho RAG phân luồng (chỉ đọc); tự gộp trích dẫn vào `citations` của lượt chat |
| 2 | `search_long_term_memory` | `query*` | Tìm lại hội thoại cũ (FTS5) + liệt kê `numbered_facts` kèm chỉ số `1-based`, cô lập theo `client_key` |
| 3 | `save_memory_fact` | `fact*` (`≤ 320` ký tự) | Lưu thẳng 1 sự kiện/quy ước bền vững vào `client_long_term_memory` (tự chuẩn hóa NFC & khử trùng) |
| 4 | `forget_memory_fact` | `index_1based*` | Xóa 1 mục trí nhớ dài hạn lỗi thời theo chỉ số 1-based (AI gọi `search_long_term_memory` trước) |
| 5 | `inspect_google_drive_tree` | `folder_link_or_id=""` | Đọc sơ đồ cây thư mục Google Drive (Tree-First, `max_depth=4`, tối đa 2.800 ký tự preview) |
| 6 | `fetch_drive_template_preview` | `file_id_or_keyword*` | Tìm biểu mẫu (`role_filter="template"`) và xem trước cấu trúc heading/bảng (`≤ 2.400` ký tự) |
| 7 | `run_python_analysis` | `code*`, `input_json="{}"` | Chạy mã Python dùng 1 lần trong Sandbox AST/Docker (timeout `8s`, truyền đầu vào qua `INPUT_DATA`) |
| 8 | `list_python_tools` | `category=""` | Liệt kê các tool Python `verified` trong `python_tool_vault` (kèm `input_schema`, `usage_count`, `pass_rate`) |
| 9 | `run_saved_python_tool` | `tool_name*`, `input_json="{}"` | Thực thi ngay 1 tool `verified` trong `python_tool_vault` (hỗ trợ `call_tool` Python-gọi-Python) |
| 10 | `register_python_tool` | `tool_name*`, `description*`, `code*`, `test_cases_json*`, `category="general_math"`, `input_schema_json="{}"` | AI tự đăng ký tool Python tái sử dụng mới; **CHỈ lưu `verified` nếu PASS 100% AST + 100% unit tests** |
| 11 | `propose_iso_plan_hitl1` | `company_full_name*`, `tax_code*`, `hq_address*`, `certification_scope*`, `management_systems*`, `productivity_tools=[]` | Lập kế hoạch nháp bộ hồ sơ ISO/IMS & **DỪNG TẠI HITL #1** (`hitl_1_pending=True`, không tự xuất `.docx`). Trên Telegram tự gắn nút inline HMAC `[Duyệt chạy]` / `[Hủy]` |
| 12 | `review_learning_governance` | `auto_reject_blocked=False`, `run_vault_audit=True` | Gọi Agent 13 (`SK-18` Learning Governor) kiểm duyệt hàng chờ `skill_patch`, chặn Knowledge Poisoning/PII/Secret, rà Python Vault & trả tóm tắt báo cáo gửi `boss_agent` |
| 13 | `optimize_or_repair_python_tool` | `tool_name`, `action="inspect"`, `candidate_code=""`, `target_version=0`, `reason=""` | Gọi `SK-19` kiểm tra sức khỏe/lỗi, đề xuất sửa lỗi/Challenger (qua `SK-18` → Staging), hoặc rollback 1 chạm Python tool |
| 14 | `render_chart_artifact` | `chart_type*`, `title*`, `labels_json*`, `datasets_json*`, `unit=""` | Vẽ biểu đồ NSCL/ISO (`bar`, `horizontal_bar`, `line`, `pie`, `pareto`, `radar`) thành ảnh PNG lưu `chat_artifacts` & trả `artifact_id` để tải/gửi Telegram/nhúng vào Word |
| 15 | `export_chat_docx` | `title*`, `doc_code=""`, `sections_json="[]"`, `template_keyword_or_id=""`, `custom_instructions=""`, `embedded_chart_ids_json="[]"` | Tạo 01 file `.docx` ngay trong Chat (tạo mới A4 TCVN 6909 kèm nhúng ảnh biểu đồ PNG **hoặc** điền trực tiếp file mẫu `.docx` có sẵn trên Google Drive), chạy Fast QA Tầng 1–2 & trả link tải |
| 16 | `query_legal_vertical_and_matrix` | `sector_code=""`, `iso_standard=""`, `clause_ref=""`, `as_of_date=""` | Tra cứu ma trận pháp lý SQL Multi-CTE (ngành dọc hiệu lực × ngành ngang 3 bậc kế thừa × điều khoản ISO) |
| 17 | `audit_enterprise_legal_gap` | `task_id=""`, `sector_code=""`, `iso_standards_csv=""` | Đối chiếu lỗ hổng pháp lý trên hồ sơ doanh nghiệp theo RBAC phiên |
| 18 | `scan_product_hs_and_industry_codes` | `business_description*`, `product_names_csv=""` | Quét mã HS FTS5 + ánh xạ VSIC / IAF EA / ISO 22003 (ẩn khi `can_use_sales=false`) |
| 19 | `calculate_iso_quotation` | `company_name*`, `business_description=""`, `employee_count=30`, `department_count=4`, `farming_area_ha=0`, `site_count=1`, `standards_csv="ISO 9001:2015"`, `discount_pct=0`, `include_iaf=true`, `need_layout=false`, `trainee_count=0` | Tính báo giá khung dual-scale + kiểm soát trần chiết khấu RBAC (`principal` do Python tiêm vào) |
| 20 | `search_sales_hs_catalog` | `query*`, `top_k=5` | Tìm kiếm trực tiếp FTS5 trên `sales_hs_catalog_fts` (`2.424` đoạn — **Kiến thức Tổng quát dùng chung**) |
| 21 | `get_vietcombank_usd_rate` | *(không có)* | Lấy tỷ giá bán USD/VND Vietcombank (cache/fallback an toàn offline) |
| 22 | `list_crm_companies` | `stage=""`, `limit=20` | Liệt kê doanh nghiệp CRM Sales cô lập cứng theo `owner_id` của `principal` |

> **Phân tầng Kho Tri Thức 2 Lớp (`configs/knowledge_buckets.yaml`):** 9 kho RAG active — **Tổng quát (dùng chung):** `kb_vietnam_laws` (+ `legal_documents` CTE), `kb_iso_standards`, `kb_conformity_regulations`, `kb_productivity_tools`, `kb_training_audit`, `kb_org_products` + `sales_hs_catalog_fts` (HS-code); **Nghiệp vụ (RBAC):** Chuyên gia (`can_use_delivery`: `kb_doc_control_and_ims`, `kb_formatting_tcvn6909`), Sales (`can_use_sales`: `kb_sales_playbook`), Marketing *(dự kiến)*.

---

## 4. Self-Growing Python Tool Vault v2 & Sandbox (`SK-16`, `SK-19`)

### 4.1. Cơ chế cách ly 2 tầng (`src/tools/sandbox_executor.py`)
1. **AST Whitelist Validator (luôn chạy trước — *Defense-in-Depth*):**
   - **Chỉ cho phép import 11 module chuẩn:** `json`, `math`, `statistics`, `datetime`, `re`, `csv`, `collections`, `itertools`, `decimal`, `fractions`, `io`.
   - **Chặn tuyệt đối:** `os`, `subprocess`, `sys`, `socket`, `pathlib`, `open`, `eval`, `exec`, `compile`, `__import__`, `getattr`/`setattr`/`delattr`, `globals`/`locals`/`vars`/`dir`, `type`, `object`, `super`, và mọi thuộc tính/biến dunder `__class__`/`__subclasses__`/`__globals__`.
   - **Giới hạn cứng:** mã nguồn `≤ 25.000` ký tự, timeout `≤ 10s`, cắt `stdout/stderr` tại `8.000` ký tự.
2. **Môi trường thực thi:**
   - **Mặc định (`SANDBOX_PREFER_DOCKER=false`):** Subprocess Python cô lập (`python -I`, env rỗng không lộ `.env`/API key, `reconfigure(encoding='utf-8')` cho cả `stdin/stdout/stderr` + `ensure_ascii=True` an toàn tiếng Việt trên Windows).
   - **Tùy chọn (`SANDBOX_PREFER_DOCKER=true`):** Docker container `--network none --read-only --cap-drop ALL --security-opt no-new-privileges --pids-limit 64 --memory 256m --cpus 0.5`.

### 4.2. Kho công cụ tái sử dụng (`src/tools/python_tool_vault.py`)
- Quy tắc đặt tên: `^[a-z][a-z0-9_]{2,48}$`. Bắt buộc khai báo hàm cấp ngoài `def run(data):` trả về dữ liệu JSON-serializable và kèm **ít nhất 1 `test_case`** (hỗ trợ `expected_keys`, `expected_contains`, `expected_exact` với sai số số thực `1e-3`).
- **Python gọi Python (`call_tool`):** Tool mới có thể gọi lại bất kỳ tool `verified` nào khác bằng `call_tool("ten_tool", payload)`. Hệ thống trích xuất phụ thuộc tĩnh từ AST, **chặn vòng lặp đệ quy (`cycle detection`)** và giới hạn độ sâu lồng **`MAX_CALL_TOOL_DEPTH = 4`**.
- **Auto-Quarantine:** Nếu 1 tool lỗi **`≥ 3` lần liên tiếp** khi chạy thật (`QUARANTINE_FAILURE_THRESHOLD=3`), tự chuyển `status='quarantined'` và ghi `last_error` (chặn chạy cho tới khi được sửa & vượt lại 100% unit tests).

**10 công cụ dựng sẵn (tự seed khi khởi tạo DB):**

| Tên Tool (`tool_name`) | Nhóm (`category`) | Đầu vào (`input_data`) | Đầu ra chính |
| :--- | :--- | :--- | :--- |
| `calc_defect_rate_ppm` | `quality_spc` | `{"lots": [{"lot": "L1", "defects": 4, "total": 200}]}` | `per_lot`, `total_defects`, `total_inspected`, `overall_defect_pct`, `overall_ppm` |
| `calc_process_capability_cpk` | `quality_spc` | `{"samples": [10.0, 10.1, 9.9, ...], "usl": 11.0, "lsl": 9.0}` | `n`, `mean`, `stdev`, `cp`, `cpk`, `verdict` |
| `calc_pareto_80_20` | `quality_spc` | `{"counts": {"Xước": 50, "Sai KT": 32, ...}, "threshold_pct": 80}` | `total`, `vital_few`, `ranked` (`pct`, `cum_pct`) |
| `calc_5s_audit_score` | `productivity_5s` | `{"scores": {"S1": 18, "S2": 17, "S3": 16, "S4": 15, "S5": 14}, "max_per_s": 20}` | `total_score`, `max_score`, `pct`, `grade`, `weakest_pillar` |
| `calc_oee_availability_perf_qual` | `productivity_lean` | `{"planned_time_min", "downtime_min", "ideal_cycle_sec", "total_count", "good_count"}` | `availability`, `performance`, `quality`, `oee_pct`, `world_class_gap` |
| `calc_hira_risk_matrix` | `ehs_iso45001` | `{"hazards": [{"name", "likelihood", "severity"}]}` | `items` (`score`, `level`), `high_risk_count`, `summary` |
| `calc_fmea_rpn_ap` | `quality_fmea` | `{"failure_modes": [{"mode", "s", "o", "d"}]}` | `ranked` (`rpn`, `action_priority`), `top_rpn` |
| `calc_six_sigma_dpmo` | `quality_spc` | `{"defects", "units", "opportunities_per_unit"}` | `dpmo`, `yield_pct`, `sigma_level` |
| `calc_iso19011_audit_mandays` | `audit_iso19011` | `{"headcount", "risk_level", "integrated_standards_count"}` | `base_mandays`, `adjusted_mandays`, `stage1`, `stage2` |
| `calc_aql_sampling_2859` | `quality_spc` | `{"lot_size", "inspection_level", "aql"}` | `code_letter`, `sample_size`, `ac`, `re` |

**Ví dụ đăng ký tool Python gọi Python qua API (`POST /api/v1/tools/python-vault/register`):**
```json
{
  "tool_name": "calc_lot_release_check",
  "category": "quality_spc",
  "description": "Đánh giá xuất xưởng lô hàng dựa trên PPM và Cpk.",
  "code": "def run(data):\n    p = call_tool('calc_defect_rate_ppm', {'lots': data['lots']})\n    c = call_tool('calc_process_capability_cpk', {'samples': data['samples'], 'usl': data['usl'], 'lsl': data['lsl']})\n    return {'overall_ppm': p['overall_ppm'], 'cpk': c['cpk'], 'release_ok': p['overall_defect_pct'] <= 2.0 and c['cpk'] >= 1.33}",
  "test_cases": [
    {
      "name": "pass_case",
      "input": {
        "lots": [{"lot": "A1", "defects": 1, "total": 200}],
        "samples": [10.0, 10.1, 9.9, 10.0, 10.05, 9.95],
        "usl": 11.0,
        "lsl": 9.0
      },
      "expected_contains": {"overall_ppm": 5000.0, "release_ok": true},
      "expected_keys": ["cpk"]
    }
  ]
}
```

---

## 5. Công Cụ Nội Bộ Luồng Workflow, RAG, OCR & Xuất Word

- **Google Drive Tree-First MCP (`src/protocols/mcp_client.py` + `src/tools/drive_tree_tools.py`):** Hỗ trợ 3 chế độ `local` (thư mục `sample_drive_templates/`), `oauth2`, `service_account` (qua file JSON hoặc chuỗi env `GDRIVE_SERVICE_ACCOUNT_JSON`). Tự phân loại `asset_role` (`template`, `standard_methodology`, `vietnam_law`, `ignored`).
- **Multimodal Parsers (`src/tools/multimodal_parsers.py`):**
  - `parse_org_chart_pdf` — Bóc sơ đồ tổ chức PDF → cây `OrgTree` đa cấp.
  - `extract_production_flowchart` — Đọc ảnh lưu đồ sản xuất bằng Gemini Vision / fallback.
  - `parse_trainees_file` — Đọc danh sách học viên từ Excel `.xlsx` / CSV.
- **TCVN 6909:2001 Word Engine (`src/formatting/`):**
  - `normalize_tcvn6909` / `validate_tcvn6909_text` — Ép chuẩn Unicode NFC 16-bit tiếng Việt.
  - `TCVN6909DocxEngine` — Xuất A4, lề `top/bottom=0.79"`, `left=1.18"`, `right=0.59"`, `gutter=0"`, `Times New Roman`, body `before/after=6pt`, `line_spacing=single`, 4 cấp `A. → I. → 1. → a.`, tự chèn Section Break Landscape cho bảng `≥ 7` cột, Banner Header/Footer căn giữa.
  - `audit_docx_xml_compliance` — Kiểm định ngược trực tiếp trên XML của file `.docx`.
  - `render_docx_preview_images` — Chuyển `.docx → PNG` qua LibreOffice *(nếu cài)* để Gemini Vision soi trực quan.
- **7-Bucket Agentic RAG (`src/knowledge/rag_pipeline.py` & `ingestion.py`):**
  - Chỉ mục **SQLite FTS5** (`tokenize='unicode61 remove_diacritics 2'`) khớp cả tiếng Việt có dấu & không dấu (`< 40 ms`).
  - **Hybrid Vector + BM25 + RRF** (chuẩn hóa thang điểm fallback khi lệch chiều `embedding_dim`).
  - **Standard / Law / Clause / Year Boost:** `+0.42` đúng mã chuẩn/số luật, `-0.25` sai chuẩn, `+0.14/-0.08` năm ban hành (`2026` vs `2015`), `+0.26/+0.16` khớp điều khoản gốc, chống boost chéo trong file tóm tắt đa chuẩn.
  - **Phạt & lọc nhiễu 2 tầng:** Phạt `-0.65` Mục lục dấu chấm, `-0.35` rác `< 60` ký tự & biểu mẫu template khi hỏi điều khoản; `filter_noisy_rag_chunks()` chặn ngay lúc nạp (`---`, `> 22%` dấu `.`, footer PDF ngắn, trùng hash).
  - **Corrective RAG (`sub_agent_runner.py`):** Tối đa **`3` vòng**, viết lại truy vấn bằng `gemini_flash` (Cloud) hoặc deterministic tiếng Việt (`< 1 ms`, dry-run/Ollama) khi không có hit hoặc `top_score < 0.45`.
- **Resilient Batched PDF OCR (`src/core/llm_router.py:ocr_pdf_to_markdown`):**
  - Chuỗi fallback `gemini_fallback_models_for_tier("gemini_vision")` + retry exponential backoff (`429/500/503/timeout`), dừng ngay với `401/403`.
  - Tự chia đôi lô trang **`8 → 4 → 2 → 1`** khi payload `> 15 MB`, lỗi API, trả rỗng hoặc `MAX_TOKENS`; gỡ fence ```` ```markdown ````; mặc định `max_batches=40` (~320 trang).
  - Cô lập lỗi theo từng batch, lưu `last_ocr_report` (`total_pages`, `covered_pages`, `missing_page_ranges`, `coverage_ratio`, `is_complete`, `subdivided_count`, `models_used`). Nếu thiếu trang, `sync_drive_folder_to_rag` **không khóa `drive_sync_registry`**.
- **Guardrails & Token Budget (`src/core/guardrails.py`, `llm_router.py`):** Chống prompt injection, kiểm tra rò rỉ tên doanh nghiệp mẫu cũ, `token_budget_scope` (`ContextVar` per-run `400,000` token) + trần ngày `DAILY_TOKEN_BUDGET=4,000,000` tự reset khi sang ngày mới; chặn Path Traversal & `413` vượt `MAX_UPLOAD_SIZE_MB=30`.

---

## 6. Bảng Đầy Đủ 83 API Endpoints (`api/main.py` & A2A)

> **Bảo mật & Phân quyền (`src/core/user_auth.py` + `api/auth_routes.py`):** Hỗ trợ đăng nhập **Username + Mật khẩu** (`POST /api/v1/auth/login`) hoặc `ACCESS_PASSWORD` qua header `Authorization: Bearer <token>` / `X-Access-Password`. Quản trị viên (`role=admin`) truy cập toàn bộ 4 tab & quản lý user tại `/api/v1/admin/users`; user thường (`role=member`) chỉ thấy dữ liệu doanh nghiệp thuộc `owner_id` của mình tại Tab 1 & Tab 2, bị chặn `403` với Tab 3/Admin/Swagger.

| Nhóm | Method & Đường dẫn | Chức năng |
| :--- | :--- | :--- |
| **Hệ thống & A2A** | `GET /health` | Trạng thái DB, LLM provider, model chính, `chat_model_fallback_chain`, Drive mode, Hardware profile |
| | `GET /.well-known/agent.json` | A2A AgentCard chuẩn (phiên bản `0.3.0`, 24 skills) |
| | `GET /api/v1/skills` | Danh sách đầy đủ 24 Markdown Skills (`version: "1.0.0"`) |
| | `GET /api/v1/projects` | 20 dự án gần nhất từ `client_projects` |
| **Hội thoại & Trí nhớ** | `GET /api/v1/conversations` | Liệt kê các phiên trò chuyện |
| | `POST /api/v1/conversations` | Tạo phiên mới |
| | `GET /api/v1/conversations/{session_id}` | Đọc metadata + lịch sử tin nhắn + trạng thái workflow |
| | `PATCH /api/v1/conversations/{session_id}` | Đổi tiêu đề / cập nhật phiên |
| | `DELETE /api/v1/conversations/{session_id}` | Xóa phiên trò chuyện |
| | `POST /api/v1/conversations/{session_id}/chat` | Gửi tin nhắn tới `SK-11` (trả reply, citations, `tool_calls_used`, `hitl_1_proposal`) |
| | `GET /api/v1/memory/clients` | Xem danh sách `client_long_term_memory` |
| **Google Drive & 7 Kho RAG** | `GET /api/v1/drive/tree` | Đọc sơ đồ cây Google Drive (Tree-First) |
| | `POST /api/v1/rag/sync-from-drive` | Đồng bộ Drive → Markdown (`SK-14`+`SK-13`) → 7 Kho RAG (`sync_scope`, `force_resync`) |
| | `GET /api/v1/rag/buckets` | Cấu hình & thống kê chunk của 7 kho RAG |
| | `POST /api/v1/rag/ingest` | Nạp lại thư mục `knowledge_base/` (`clear_existing=True` — thận trọng trên DB thật!) |
| | `POST /api/v1/rag/upload` | Tải 1 file lẻ vào kho RAG đích (giới hạn `MAX_UPLOAD_SIZE_MB`) |
| | `POST /api/v1/rag/search` | Tìm kiếm đa kho RAG trực tiếp |
| **Hàng chờ vá Skill** | `GET /api/v1/staging/digest` | Bản tóm tắt các mục đang chờ duyệt (`skill_patch` / `staging_7d`) |
| | `GET /api/v1/staging/items` | Liệt kê chi tiết các mục trong `knowledge_staging_buffer` |
| | `POST /api/v1/staging/review` | Phê duyệt (`approve` → vá an toàn + backup `_history/`) hoặc từ chối (`reject`) |
| | `POST /api/v1/scheduler/run-digest` | Chạy thủ công 1 chu kỳ `SK-18` → Scorecard → Housekeeping tự động → dọn & nhắc duyệt 48h (`?run_governor=&run_vault_audit=true&run_housekeeping=&send_notifications=true`) |
| | `POST /api/v1/scheduler/housekeeping` | Chạy gói bảo trì tự động (mặc định `dry_run=true` xem trước; dọn `_template_cache`, output `ISO-*` cũ, giữ 2 bộ `.bak_*`, log, `_history/`, snapshot/audit DB & `wal_checkpoint(PASSIVE)`) |
| **Sandbox & Python Vault** | `POST /api/v1/tools/sandbox-analyze` | Chạy mã Python dùng 1 lần trong Sandbox AST/Docker |
| | `GET /api/v1/tools/python-vault` | Liệt kê các tool trong `python_tool_vault` (`?status=verified\|quarantined`) |
| | `POST /api/v1/tools/python-vault/register` | Đăng ký & kiểm định (AST + 100% unit tests) tool Python mới |
| | `POST /api/v1/tools/python-vault/{tool_name}/run` | Thực thi 1 tool `verified` trong kho |
| | `POST /api/v1/tools/python-vault/verify-all` | Kiểm định hồi quy toàn bộ unit tests của mọi tool |
| | `POST /api/v1/tools/python-vault/sweep-repairs` | Quét toàn bộ Vault tìm tool lỗi/`quarantined` & chạy `SK-19` (`≤ 2` lượt/tool/ngày) |
| | `GET /api/v1/tools/python-vault/{tool_name}/versions` | Xem lịch sử `python_tool_versions` & nhật ký lỗi ẩn PII `tool_failure_events` |
| | `POST /api/v1/tools/python-vault/{tool_name}/repair` | Chạy `SK-19` sửa lỗi từ `tool_failure_events` → đẩy `TUP-*` chờ duyệt tay |
| | `POST /api/v1/tools/python-vault/{tool_name}/challenger` | Benchmark **Champion vs Challenger** `N=5` → đẩy `TUP-*` nếu thắng rõ rệt |
| | `POST /api/v1/tools/python-vault/{tool_name}/rollback` | Rollback 1 chạm về bản `archived` (`pass_rate >= 1.0`) |
| **Upload Đa phương thức** | `POST /api/v1/upload/org-pdf` | Bóc tách PDF sơ đồ tổ chức → `OrgTree` + ASCII tree |
| | `POST /api/v1/upload/flowchart-image` | Trích xuất ảnh lưu đồ sản xuất → `ProductionFlow` |
| | `POST /api/v1/upload/trainees` | Bóc bảng Excel/CSV danh sách học viên |
| **Workflow HITL & Tải file** | `POST /api/v1/plan` | Pha 1: `intake → boss` → dừng tại **HITL #1** |
| | `POST /api/v1/execute/{task_id}` | Pha 2 (Batch): Duyệt HITL #1 & xuất toàn bộ bộ hồ sơ `.docx` |
| | `POST /api/v1/execute/{task_id}/doc/{doc_code}` | Pha 2 (Chống timeout Vercel): Xuất từng tài liệu lẻ & lưu bytes vào DB |
| | `POST /api/v1/forms/{task_id}/drafts` | HITL #3: đề xuất form từ danh mục trong tài liệu QA đạt |
| | `GET /api/v1/forms/{task_id}` | Khôi phục danh sách form và trạng thái review |
| | `PATCH /api/v1/forms/{task_id}/{form_id}/review` | Sửa, duyệt hoặc từ chối từng biểu mẫu |
| | `GET /api/v1/forms/{task_id}/{form_id}/download/{file_format}` | Tải DOCX/XLSX chỉ sau khi duyệt |
| | `GET /api/v1/stream/{task_id}` | SSE stream `handoff_log` của task |
| | `GET /api/v1/download/{task_id}/doc/{doc_code}` | Tải 1 file `.docx` trực tiếp từ DB bền vững |
| | `GET /api/v1/download/{task_id}/bundle.zip` | Tải trọn bộ hồ sơ dạng `.zip` từ DB bền vững |
| **Observability & SK-17** | `GET /api/v1/observability/traces` | Đọc log JSONL (`?limit=25&event=chat_turn`) |
| | `GET` / `POST /api/v1/observability/coherence-review` | Chạy kiểm toán `SK-17` (`?run_rag_eval=false&with_llm=false&stage_patches=false`) |
| **Kiểm duyệt tự học (`SK-18`)** | `POST /api/v1/learning/governor/review` | Chạy `SK-18` rà hàng chờ học liên tục (`auto_reject_blocked`, `allow_auto_apply_low_risk=false`, `run_vault_audit`, `with_llm_brief`) |
| | `GET /api/v1/learning/governor/reports` | Xem lịch sử báo cáo kiểm toán từ `learning_audit_reports` (`?limit=20`) |
| | `GET /api/v1/learning/template-maps` | Liệt kê bản đồ slot `.docx` đã học trong `template_slot_maps` (`?limit=50`) |
| | `POST /api/v1/learning/edit-delta` | Nạp file `.docx` bạn đã duyệt (kèm `ai_file` `.docx` trực tiếp **hoặc** `task_id`+`doc_code` từ DB, tùy chọn `source_template_file`, `company_full_name`, `tax_code`) để học diff ẩn PII & gửi qua cổng `SK-18` *(có giao diện sẵn trên Web UI Tab 3)* |
| **Tiến hóa Skill (`SK-15` v2)** | `GET /api/v1/learning/skills/scorecard` | Scorecard hiệu quả `SK-01..SK-20` (first-pass QA **per-task & per-round**, retry, patch rate, compaction) |
| | `POST /api/v1/learning/skills/scorecard/snapshot` | Tính & lưu bền 20 ảnh chụp vào `skill_metrics_snapshots` |
| | `GET /api/v1/learning/skills/{skill_id}/history` | Xem thống kê tệp, SHA-256 frontmatter, backup `skills/_history/` & `skill_failure_clusters` |
| | `POST /api/v1/learning/skills/{skill_id}/shadow-eval` | Chạy **Shadow A/B Replay** (RAM, 0 ghi đĩa) chấm điểm `before → after` |
| | `POST /api/v1/learning/skills/{skill_id}/compact` | Kiểm toán nén Skill (`>= 4` patch / `> 150` dòng) → đẩy `SKC-*` chờ duyệt tay |
| | `POST /api/v1/learning/skills/{skill_id}/rollback` | Rollback 1 chạm tệp `skills/*.md` từ `skills/_history/` (chống path traversal) |
| **Cố vấn mã nguồn (`SK-20`)** | `POST /api/v1/learning/code-advisor/scan` | Quét **CHỈ ĐỌC (`0` ghi file)** qua 4 bộ phân tích stdlib → lưu `code_improvement_proposals` |
| | `GET /api/v1/learning/code-advisor/proposals` | Liệt kê đề xuất `SK-20` (`?status=open\|accepted\|dismissed&severity=P0\|P1\|P2&category=`) |
| | `POST /api/v1/learning/code-advisor/proposals/{proposal_id}/status` | Đổi cờ trạng thái `open \| accepted \| dismissed` trong DB (**0 sửa mã nguồn**) |
| **Sidecar Web Allowlist** | `GET /api/v1/learning/web-sources` | Đọc allowlist fail-closed từ `configs/authorized_web_sources.yaml` |
| | `GET /api/v1/learning/web-registry` | Xem lịch sử URL đã xử lý từ `web_crawl_registry` (`?limit=50&source_id=&status=`) |
| | `POST /api/v1/learning/web-ingest` | Tiếp nhận lô tài liệu (`≤ 50`) từ `services/crawler-worker/` (kiểm `X-Worker-Token` nếu bật + allowlist + SSRF + `SK-18` → `knowledge_staging_buffer`) |
| | `POST /api/v1/learning/web-ingest-file` | Tiếp nhận tệp đính kèm (`.pdf`/`.docx`/`.xlsx`/`.md`/`.txt`) từ `services/crawler-worker/` (kiểm `X-Worker-Token` + allowlist + khử trùng SHA-256 → `SK-14`/`SK-13` OCR/Markdown → `SK-18` → `knowledge_staging_buffer`) |
| **Live Agents Topology** | `GET /api/v1/topology/{task_id}` | Ảnh chụp sự kiện Live Topology cho REST fallback / khi tải lại trang |
| | `GET /api/v1/stream/{task_id}/topology` | SSE stream trực tiếp dòng chảy sơ đồ Multi-Agent (`?once=true` trả snapshot 1 lần) |
| **Web SPA tĩnh** | `GET /`, `/styles.css`, `/app.js`, `/config.js`, `/live_topology.js`, `/live_topology.css` | Phục vụ giao diện Web App từ `public/` khi chạy local/Docker |

---

## 7. Bảng Đầy Đủ 6 CLI Scripts & RAG Eval Harness

| Script | Cờ / Tham số chính | Công dụng |
| :--- | :--- | :--- |
| `scripts/start_local_tunnel.ps1` | `-Port 8000`, `-OllamaModelsDir "D:\OllamaModels"`, `-TunnelToken "<token>"`, `-LocalOnly` | Xóa biến env cache cũ, tự bật Ollama (tối ưu GTX 1650), chạy FastAPI + Telegram Gateway, mở Cloudflare Tunnel HTTPS |
| `scripts/install_autostart_task.ps1` | `-Action install\|start\|stop\|toggle\|pause\|resume\|restart\|status\|uninstall`, `-Mode local\|tunnel`, `-KeepOllama`, `-OpenBrowser` | Quản lý Windows Task Scheduler & shut down sạch cả FastAPI + Bot + Tunnel + Ollama (gắn với 4 nút `.bat`) |
| `scripts/import_curated_kb.py` | `<file\|dir\|gdoc_url>`, `--bucket <id>`, `--recursive`, `--dry-run`, `--save-copy`, `--stats`, `--json`, `--api <url>` | Nạp tài liệu `.md`/`.docx`/`.txt`/`.xlsx`/`.pdf` hoặc Google Docs vào 7 kho RAG; tự chuẩn hóa smart quotes YAML Frontmatter |
| `scripts/reindex_embeddings.py` | `--provider ollama\|gemini`, `--only-mismatched`, `--batch-size 16`, `--auto-start-ollama`, `--keep-ollama-running`, `--ollama-models-dir`, `--clean-templates`, `--clean-toc`, `--clean-short`, `--clean-dups`, `--min-chars 150`, `--skip-embed`, `--backup`, `--vacuum`, `--dry-run` | Đồng nhất vector embedding (`ollama:bge-m3` 1024-dim hoặc `gemini-embedding-001`), dọn nhiễu tùy chọn, rebuild FTS5 & nén SQLite |
| `scripts/run_coherence_review.py` | `--json`, `--with-llm`, `--stage-patches`, `--seed-db`, `--skip-rag-eval`, `--no-trace`, `--min-score <0..100>`, `--fail-on-high` | Chạy **SK-17** kiểm toán đồng nhất 4 chiều (100% read-only trên RAG & `skills/*.md`) |
| `scripts/run_learning_governor.py` | `--trigger`, `--no-auto-reject`, `--auto-apply-low-risk`, `--skip-vault`, `--llm-brief`, `--no-save`, `--no-trace`, `--json`, `--min-score` | Chạy **SK-18** kiểm duyệt hàng chờ tự học, xuất `HandoffMessage` về `boss_agent` & lưu `learning_audit_reports` |
| `evals/rag_eval.py` | `--dataset`, `--seed-db`, `--use-vector`, `--save-baseline <path>`, `--compare <path>`, `--judge`, `--judge-limit 5`, `--min-gate-acc`, `--min-routing-acc`, `--min-hit5`, `--json` | Chấm định lượng 30 câu `golden_qa.yaml` (Gate, Routing, Hit@1/3/5, MRR@5, Latency, optional Gemini Judge) |

---

## 8. Vận Hành Telegram Gateway & Xác Thực HMAC

1. Tạo bot qua `@BotFather` → lấy `TELEGRAM_BOT_TOKEN`.
2. Lấy Telegram User ID qua `@userinfobot` → điền danh sách được phép chat vào `GATEWAY_ALLOWED_USER_IDS` và ID quản trị viên vào `GATEWAY_ADMIN_USER_IDS` *(người dùng ngoài danh sách Admin chỉ chat hỏi đáp ISO, lập/tải hồ sơ doanh nghiệp & HITL #3 của riêng mình; bị chặn `/import`, `/research`, `/stats`, `/digest` & Staging)*.
3. Tạo chuỗi bí mật bất kỳ (≥ 24 ký tự) cho `GATEWAY_HMAC_SECRET` (dùng ký số HMAC-SHA256 cho nút inline `≤ 64 bytes`, chống giả mạo & hết hạn TTL).
4. Đặt `ENABLE_GATEWAY=true` trong `.env` và khởi động lại backend.
5. **Cơ chế an toàn, phân quyền & bền vững:**
   - Polling offset lưu bền vào bảng `gateway_kv_state` (không lặp tin nhắn cũ khi restart).
   - `asyncio.Lock` riêng theo từng `chat_id` (xử lý tuần tự đúng thứ tự lượt hỏi).
   - Tự giữ trạng thái `typing...` mỗi `4.5s` trong lúc LLM suy luận.
   - Đồng bộ chung DB phiên (`session_id = TG-<user_id>`) với Web SPA.

**Lệnh & giao diện tương tác hỗ trợ (`api/gateways/telegram_ui.py` & `api/gateways/telegram_actions.py`):**
- `/menu`, `/start`, `/help` — Mở thẻ điều khiển đóng khung HTML + 6 nút chức năng chính (tự đăng ký menu `/` qua `setMyCommands`).
- `/projects` (`/hoso`) — Chọn riêng từng đợt xây dựng theo **Công ty · Thời gian · Hệ thống ISO**; hỗ trợ tải từng file `.docx` hoặc xuất `.zip` trọn bộ *(gồm cả biểu mẫu HITL #3 đã duyệt)*.
- `/forms` (`/bieumau`) — Trích xuất, xem chi tiết, duyệt/từ chối biểu mẫu HITL #3 và nhận ngay cả `.docx` & `.xlsx`.
- `/research` (`/nghiencuu`) — Xem bảng giám sát Nghiên cứu, Web Allowlist, RAG, `SK-18` và kích hoạt ngay `1` lượt nghiên cứu hoặc quét `SK-18`.
- `/stats` — Thống kê 7 kho RAG trong thẻ đóng khung.
- `/memory`, `/memory del <số>`, `/memory clear` — Quản lý trí nhớ dài hạn cá nhân.
- `/import` *(caption khi gửi file `.md`/`.docx`/`.txt`/`.xlsx`/`.pdf`)* — Nạp thẳng vào RAG (có thể chỉ định `/import kb_vietnam_laws`).
- Gửi file **không có `/import`** → hỏi đáp ngay trên nội dung file đó.
- Gửi **Voice Note** → Gemini Audio phiên âm → trả lời tự động.
- `/digest` → duyệt nút inline HMAC cho các `skill_patch` chờ duyệt.
- **Đề xuất Next-Step & HITL #1:** Câu trả lời chat tự kèm nút Next-Step ngữ cảnh (`Xuất Word .docx`, `Vẽ biểu đồ`, `Phân tích sâu`, `Biểu mẫu`) và tự gắn `[Duyệt chạy xuất hồ sơ]` / `[Hủy kế hoạch]` khi gọi `propose_iso_plan_hitl1`.

---

## 9. Giám Sát (JSONL Telemetry + Langfuse OTLP/HTTP) & CI/CD

### 9.1. 18 loại sự kiện JSONL Telemetry v2 (`outputs/traces/YYYY-MM-DD.jsonl`)
| Sự kiện (`event`) | Nguồn phát | Trường chính được ghi (không chứa secret / tin nhắn đầy đủ) |
| :--- | :--- | :--- |
| `chat_turn` | `chat_memory_agent.py` | `channel`, `session_id`, `provider`, `model`, `latency_ms`, `routed_buckets`, `rag_hits_count`, `top_rag_score`, `tool_calls_used`, `fallback_triggered` |
| `workflow_plan` | `main_workflow.py` | `task_id`, `session_id`, `is_integrated_ims`, `doc_count`, `deduplicated_count`, `sub_tasks_count`, `latency_ms` |
| `workflow_execute` | `main_workflow.py` | `task_id`, `session_id`, `rendered_count`, `qa_passed_all`, `retry_count`, `staged_skill_patch_id`, `latency_ms` |
| `workflow_doc` | `main_workflow.py` | `task_id`, `doc_code`, `qa_passed`, `issues_count`, `completed_count`, `total_count`, `latency_ms` |
| `qa_critic` | `qa_critic_agent.py` | `task_id`, `doc_count`, `qa_passed_all`, `hard_errors_count`, `semantic_issues_count`, `retry_count`, `will_retry` |
| `pdf_ocr` | `llm_router.py` | `file_name`, `engine`, `total_pages`, `covered_pages`, `missing_page_ranges`, `is_complete`, `coverage_ratio`, `subdivided_count`, `models_used`, `latency_ms` |
| `python_tool_run` | `python_tool_vault.py` | `tool_name`, `version`, `ok`, `mode`, `dependencies`, `quarantined_now`, `latency_ms`, `error` |
| `coherence_review` | `coherence_reviewer_agent.py` | `coherence_score`, `status`, `sub_scores`, `findings_count`, `high_findings`, `staged_patches_count` |
| `learning_governor` | `learning_governor_agent.py` | `report_id`, `trigger_source`, `governance_score`, `status`, `reviewed_count`, `auto_approved_count`, `recommended_count`, `rejected_count`, `poisoning_blocked_count`, `template_maps_count` |
| `web_research` | `web_staging_bridge.py` | `worker_run_id`, `received_count`, `staged_count`, `duplicate_count`, `blocked_allowlist_count`, `blocked_policy_count`, `noise_skipped_count` |
| `tool_evolution` | `python_tool_optimizer_agent.py` | `tool_name`, `mode`, `decision`, `winning_criteria`, `staged_candidate_id`, `latency_ms` |
| `python_tool_promote` | `python_tool_vault.py` | `tool_name`, `from_version`, `to_version`, `promoted_by`, `latency_ms` |
| `python_tool_rollback` | `python_tool_vault.py` | `tool_name`, `from_version`, `to_version`, `reason`, `latency_ms` |
| `skill_shadow_eval` | `skill_evolution_engine.py` | `skill_id`, `score_before`, `score_after`, `delta`, `passed_gate`, `golden_regressions`, `latency_ms` |
| `skill_scorecard` | `skill_evolution_engine.py` | `total_skills`, `traces_analyzed`, `qa_samples`, `global_first_pass_qa_rate`, `compaction_due_count`, `saved_snapshots_count`, `latency_ms` |
| `skill_rollback` | `skill_loader.py` | `skill_id`, `restored_from`, `pre_rollback_backup`, `rolled_back_by`, `latency_ms` |
| `code_advisor` | `code_advisor_agent.py` | `scan_id`, `read_only_enforced`, `files_written`, `advisor_score`, `status`, `total_findings`, `p0_count`, `p1_count`, `p2_count`, `budget_ok`, `latency_ms` |
| `housekeeping` | `housekeeping.py` | `trigger_source`, `dry_run`, `files_removed`, `dirs_removed`, `mb_freed`, `db_rows_pruned`, `wal_checkpointed`, `latency_ms` |

- Tự động dọn file `YYYY-MM-DD.jsonl` cũ hơn `TRACE_RETENTION_DAYS` (mặc định **`30` ngày**, chạy tối đa 1 lần/ngày).

### 9.2. Cài đặt Langfuse Cloud (OTLP/HTTP — miễn phí gói Hobby, `0` SDK nặng)
> **Quan trọng:** Langfuse Cloud đã đóng API v3 `/api/public/ingestion` (trả `HTTP 410`) cho trace từ ngày **16/11/2026**. `src/core/telemetry.py` đã dùng chuẩn chính thức **OpenTelemetry OTLP/HTTP JSON (`POST /api/public/otel/v1/traces`)**.

1. Đăng ký tại `https://cloud.langfuse.com` (**EU**) hoặc `https://us.cloud.langfuse.com` (**US**).
2. Tạo Project (VD `iso-agent-platform`) → **Settings → API Keys → Create new API keys**.
3. Dán vào `.env` (**không** dán vào chat / Git):
   ```env
   LANGFUSE_ENABLED=true
   LANGFUSE_PUBLIC_KEY=pk-lf-xxxxxxxx
   LANGFUSE_SECRET_KEY=sk-lf-xxxxxxxx
   LANGFUSE_BASE_URL=https://cloud.langfuse.com   # dùng https://us.cloud.langfuse.com nếu đăng ký US (hỗ trợ cả LANGFUSE_HOST)
   ```
4. Khởi động lại server → mở **Tracing → Traces** trên Langfuse để xem các span có sẵn thanh `latency_ms`, `sessionId`, `tags` và trạng thái lỗi `ERROR` tự động.

### 9.3. GitHub Actions CI (`.github/workflows/ci.yml`)
Chạy tự động trên `push` / `pull_request` nhánh `main` (Python 3.12 + `uv`):
1. **Secret Guard:** Cấm file `.env`, `secrets/*.json`, `*.db`/`*.bak_*` + quét regex key/token trên mọi file tracked.
2. `compileall` kiểm tra cú pháp.
3. `pytest -v` (`ISO_AGENT_DRY_RUN=true`, `LANGFUSE_ENABLED=false`).
4. `evals/rag_eval.py --seed-db --min-gate-acc 0.90 --min-routing-acc 0.85 --min-hit5 0.85`.
5. `scripts/run_coherence_review.py --seed-db --skip-rag-eval --no-trace --min-score 85 --fail-on-high`.

---

## 10. Bảng Tham Chiếu Toàn Bộ Biến Môi Trường (`.env`)

| Nhóm | Biến môi trường | Mặc định | Ghi chú |
| :--- | :--- | :--- | :--- |
| **LLM Routing** | `LLM_PROVIDER` | `auto` (`gemini`) | `gemini` (Cloud) hoặc `ollama` (Local 0đ) |
| | `CHAT_LLM_PROVIDER` | `auto` | `gemini` để chạy **Hybrid Phương án A** (chat cloud + nền local) |
| | `CHAT_MODEL_TIER` | `gemini_flash` | Tier ưu tiên cho `SK-11` |
| | `ENABLE_CHAT_TOOL_CALLING` | `true` | Bật 12 công cụ tự chủ khi chat bằng Gemini |
| | `ENABLE_SEMANTIC_QA_CRITIC` | `true` | Bật Semantic Critic nhẹ (`gemini_flash`); tự skip ở dry-run/Ollama |
| | `ENABLE_AUTO_LEARNING_GOVERNOR` | `true` | Tự chạy `SK-18` ngay sau `SK-15` & cron thầm lặng `08:30` trước Telegram digest (không tự sửa `skills/*.md`) |
| | `WEB_INGEST_TOKEN` | *(trống)* | Token riêng bảo vệ `POST /api/v1/learning/web-ingest` & `/web-ingest-file` (header `X-Worker-Token`) cho `services/crawler-worker/` |
| | `ISO_AGENT_DRY_RUN` | `false` | `true` để chạy offline tất định không gọi LLM |
| **Gemini Cloud** | `GEMINI_API_KEY` | *(trống)* | Tự nhận cả AI Studio (`AIza...`) & Vertex Express (`AQ....`) |
| | `GEMINI_MODEL_PRO` | `gemini-2.5-pro` | Dùng cho `boss_agent`, `specialists`, `qa_critic` |
| | `GEMINI_MODEL_FLASH` | `gemini-4-hydrogen` | Không có `.0` (tự chuẩn hóa `4.0 → 4`) |
| | `GEMINI_FALLBACK_MODELS` | `gemini-4-hydrogen,gemini-2.5-flash` | Chuỗi tự fallback khi `404/429/500/503` |
| | `GEMINI_MODEL_EMBEDDING` | `gemini-embedding-001` | Dùng khi chạy embedding Cloud |
| **Local AI** | `LOCAL_BACKEND` | `ollama` | `ollama` hoặc `llama_cpp` (OpenAI-compatible) |
| | `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Địa chỉ Ollama server |
| | `LLAMA_CPP_BASE_URL` | `http://127.0.0.1:8080` | Khi dùng `LOCAL_BACKEND=llama_cpp` |
| | `OLLAMA_MODEL_PRO` / `_FLASH` | `qwen2.5:7b` | Nên đặt cùng model trên GPU 4 GB để tránh swap |
| | `OLLAMA_MODEL_VISION` | *(trống)* | Tùy chọn model vision local (VD `qwen2.5vl:3b`) |
| | `OLLAMA_MODEL_EMBEDDING` | `bge-m3` | 1024 chiều, tối ưu tiếng Việt |
| | `OLLAMA_NUM_CTX` / `_KEEP_ALIVE` | `4096` / `15m` | `HardwareProfiler` tự điều chỉnh theo VRAM |
| **Bảo mật & Quota** | `ACCESS_PASSWORD` / `ADMIN_USERNAME` | *(trống)* / `admin` | Mật khẩu & username tài khoản Quản trị mặc định cho Web/API |
| | `CORS_ALLOW_ORIGINS` | `*` | Danh sách domain cách nhau bằng dấu phẩy |
| | `MAX_UPLOAD_SIZE_MB` | `30` | Vượt trần trả HTTP `413` |
| | `DAILY_TOKEN_BUDGET` | `4000000` | Trần token/ngày tự reset (mỗi run vẫn có trần riêng `400k`) |
| **Trí nhớ** | `CHAT_MEMORY_MODE` | `direct_long_term` | `direct_long_term` (vĩnh viễn) hoặc `staging_7d` |
| | `ENABLE_PROACTIVE_STAGING_REMINDERS` | `false` | Tắt spam nhắc duyệt 48h (giữ duyệt tay thầm lặng `skill_patch`) |
| **Telegram** | `ENABLE_GATEWAY` | `false` | Bật/tắt Telegram bot polling |
| | `TELEGRAM_BOT_TOKEN` | *(trống)* | Token từ `@BotFather` |
| | `GATEWAY_ALLOWED_USER_IDS` | *(trống)* | **Bắt buộc** khi bật Gateway (Fail-Closed danh sách trắng) |
| | `GATEWAY_ADMIN_USER_IDS` | *(trống)* | Danh sách Telegram ID Admin (thấy hết + dùng được Tab 3/Nghiên cứu) |
| | `GATEWAY_HMAC_SECRET` | *(trống)* | Khóa ký HMAC nút inline |
| **Sandbox** | `SANDBOX_PREFER_DOCKER` | `false` | `false` = Subprocess AST nhẹ; `true` = Docker hardened |
| | `SANDBOX_TIMEOUT_SECONDS` | `10.0` | Timeout tối đa mỗi lần chạy |
| **Google Drive** | `GDRIVE_AUTH_MODE` | `local` | `local` \| `oauth2` \| `service_account` |
| | `GDRIVE_ROOT_FOLDER_ID` | *(trống)* | Folder ID thư mục `ISO_AGENT_ROOT/` |
| | `GDRIVE_OUTPUT_FOLDER_ID` | *(trống)* | Folder ID đầu ra (tùy chọn) |
| | `GDRIVE_SERVICE_ACCOUNT_PATH` | `secrets/service_account.json` | Đường dẫn JSON cục bộ (gitignored) |
| | `GDRIVE_SERVICE_ACCOUNT_JSON` | *(trống)* | Chuỗi JSON 1 dòng cho Cloud (Render/Vercel/Railway) |
| | `GDRIVE_LOCAL_MIRROR_DIR` | `sample_drive_templates` | Thư mục mẫu offline |
| **DB & Storage** | `SQLITE_DB_PATH` | `data/iso_agent.db` | Tự bật WAL mode, `busy_timeout=15000` |
| | `DATABASE_URL` / `POSTGRES_URL` | *(trống)* | Chuỗi PostgreSQL Pooler (tự chuyển sang Postgres khi có) |
| | `OUTPUT_DIR` | `outputs` | Thư mục xuất `.docx`, baseline & `traces/` |
| **Observability** | `ENABLE_TRACE_LOG` | `true` | Bật/tắt ghi JSONL trace |
| | `TRACE_RETENTION_DAYS` | `30` | Số ngày giữ file `YYYY-MM-DD.jsonl` |
| | `LANGFUSE_ENABLED` | `false` | Bật đẩy OTLP/HTTP JSON chạy nền |
| | `LANGFUSE_PUBLIC_KEY` / `_SECRET_KEY` | *(trống)* | Cặp khóa `pk-lf-...` / `sk-lf-...` |
| | `LANGFUSE_BASE_URL` / `LANGFUSE_HOST` | `http://localhost:3000` | `https://cloud.langfuse.com` (EU) / `https://us.cloud.langfuse.com` (US) |

---

## 11. Checklist Triển Khai, Mở Rộng Agent & Xử Lý Sự Cố

### 11.1. Checklist trước khi đưa hệ thống vào chạy chính thức
- [ ] Điền đủ khóa bí mật trong `.env` (không commit `.env` hay `secrets/*.json`).
- [ ] Kiểm tra `uv run --extra dev pytest -v` pass **100%** (`0` failed).
- [ ] Kiểm tra `uv run python scripts/run_coherence_review.py` đạt **`≥ 85/100`**, `0` lỗi `HIGH`, `0` ghost tools, `SK-11 live parity: OK`, `PythonVault 100% pass`.
- [ ] Kiểm tra `/health` xác nhận đúng `storage_mode`, `llm_provider`, `chat_llm_provider`, `active_model_chat = gemini-4-hydrogen`, `chat_model_fallback_chain`.
- [ ] Kiểm tra đồng nhất vector embedding: `uv run python scripts/reindex_embeddings.py --dry-run` (`0` `hash_fallback_256` trên DB production).
- [ ] Nếu nạp thêm tài liệu vào 6 kho mỏng (`kb_vietnam_laws`, `kb_conformity_regulations`, `kb_productivity_tools`, `kb_training_audit`, `kb_doc_control_and_ims`, `kb_formatting_tcvn6909`), chạy lại `evals/rag_eval.py --compare outputs/rag_baseline.json`.
- [ ] Nếu có PDF scan cũ bị thiếu trang OCR (`TC_ISO_9001_2015`, `TC_ISO_14001_2015`, `TC_TCVN_ISO_13485_2017`), đồng bộ lại Drive với `force_resync: true` để hưởng cơ chế chia đôi lô `8→4→2→1` mới.

### 11.2. Cách mở rộng thêm Agent / Skill / Tool đúng chuẩn
1. **Thêm 1 Chat Tool mới:** Khai báo schema + handler trong `chat_memory_agent.py:_build_chat_tools()` → thêm đúng tên tool vào `allowed_tools` của `skills/11-conversational-memory-assistant.md` → thêm vào `KNOWN_WORKFLOW_TOOLS` trong `coherence_reviewer_agent.py` → chạy `run_coherence_review.py` xác nhận `SK-11 live parity: OK`.
2. **Thêm 1 Markdown Skill mới (`SK-18`):** Tạo `skills/18-ten-skill.md` đủ YAML Frontmatter (`skill_id`, `name`, `owner_agent`, `model_tier`, `allowed_tools`, `knowledge_buckets`) → cập nhật số lượng skill trong `evals/test_suite.py` (`test_sixteen_markdown_skills_registry`, `test_fastapi_endpoints_and_a2a_card`) và nhãn tab 4 trong `public/index.html`.
3. **Thêm 1 Python Tool tái sử dụng:** Không cần sửa code — gọi API `POST /api/v1/tools/python-vault/register` hoặc yêu cầu trực tiếp bot chat dùng `register_python_tool` (kèm `test_cases`).

### 11.3. Xử lý sự cố thường gặp
| Triệu chứng | Nguyên nhân & Cách khắc phục |
| :--- | :--- |
| Gemini báo `404` cho `gemini-4.0-hydrogen` | API chính thức là `gemini-4-hydrogen` (không có `.0`); `normalize_gemini_model_id()` tự chuẩn hóa. |
| Gemini báo `503 UNAVAILABLE` / `429` | Hệ thống tự fallback sang `gemini-2.5-flash` (và sang Ollama Local khi chat Hybrid). Kiểm tra thêm `GEMINI_FALLBACK_MODELS`. |
| Langfuse không hiện trace / `401` / `410` | Kiểm tra `LANGFUSE_ENABLED=true`, đúng vùng **EU** (`https://cloud.langfuse.com`) vs **US** (`https://us.cloud.langfuse.com`) trong `LANGFUSE_BASE_URL`, và đảm bảo chạy bản v0.3.0 OTLP/HTTP (`/api/public/otel/v1/traces`). |
| Ollama báo `[WinError 10061]` khi re-index | Ollama chưa chạy — thêm cờ `--auto-start-ollama` vào `scripts/reindex_embeddings.py`. |
| Telegram Gateway từ chối khởi động (`FAIL-CLOSED`) | Chưa điền `GATEWAY_ALLOWED_USER_IDS` trong `.env`. |
| File PDF scan thiếu trang sau OCR | Kiểm tra trường `ocr_missing_pages` / log `pdf_ocr` trong `outputs/traces/`; đồng bộ lại (hệ thống không khóa `drive_sync_registry` khi thiếu trang) hoặc tách PDF nhỏ hơn. |
| Tool trong `python_tool_vault` bị `quarantined` | Lỗi `≥ 3` lần liên tiếp; xem `last_error` qua `GET /api/v1/tools/python-vault`, sửa code/validation và đăng ký lại để khôi phục `verified`. |
