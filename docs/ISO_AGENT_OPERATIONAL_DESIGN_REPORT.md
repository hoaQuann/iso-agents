# Báo cáo Kiểm toán Hệ thống & Thiết kế Kiến trúc Vận hành Thực tế (`iso-agent-platform`)

- **Mục tiêu:** Rà soát toàn diện hiện trạng mã nguồn tại commit `d97b0927d0071ea88cbe22650434a94e347f1192` (`HEAD d97b092`, `version = "0.3.0"`), đối chiếu sai lệch với 6 tài liệu phân tích trước đó, đánh giá tái sử dụng 3 kho crawler tham chiếu, và thiết kế kiến trúc vận hành thực tế gồm **Luồng Deep Research 6 giai đoạn** (R2) và **Kiến trúc 3 Tầng chức năng chính** (R3) phù hợp laptop Windows PowerShell 5.1 (~16 GB RAM, GPU GTX 1650 4 GB VRAM).
- **Chế độ thực hiện:** Chỉ kiểm toán và thiết kế (Read-Only — không chỉnh sửa mã nguồn/cấu hình trong repo, không chạy `git push`, không đọc `.env` hoặc `secrets/`).
- **Kho mã nguồn chính:** [`iso-agent-platform`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform)

---

## Tóm tắt điều hành (Executive Summary)

1. **Hiện trạng thực tế vượt xa audit cũ ở hạ tầng lõi, nhưng lệch chuẩn vận hành:** Tại `HEAD d97b092`, [`iso-agent-platform`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform) đã có **16 agent modules**, **20 skills** (`SK-01..SK-20`), **13 chat tools**, **10 builtin Python tools** (`champion` v1), **21 bảng logic SQLite** (`19` bảng cơ sở + `2` bảng ảo FTS5), **65 route decorators / 61 unique paths** trong [`api/main.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/api/main.py), **18 loại trace event**, và **1,684/1,684 chunks RAG đã chuẩn hóa `ollama:bge-m3`** (`0` `hash_fallback`).
2. **4 lỗ hổng vận hành lớn nhất cần xử lý ở mức thiết kế:**
   - **Lệch kho tri thức nghiêm trọng:** `1,665 / 1,684` chunks (`98.87%`) tập trung ở `kb_iso_standards`; **6/7 kho còn lại chỉ có `19` chunks (`1.13%`)**; sidecar [`services/crawler-worker/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker) đang ngủ đông (`enabled: false`, `sources: []`, `web_crawl_registry = 0`, thiếu `node_modules`).
   - **3 khiếm khuyết bảo mật Web-Ingest cần vá trong thiết kế R2:** [`engine.ts`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/src/engine.ts) đang gọi `fetch(..., { redirect: 'follow' })`; [`isSafePublicUrl`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/src/policy.ts) và [`is_safe_public_url`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/web_staging_bridge.py) chưa kiểm tra phân giải DNS chặn DNS-rebinding; [`web_staging_bridge.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/web_staging_bridge.py) (L733) chỉ truyền `filtered_md[:12000]` cho cổng `SK-18` trong khi tài liệu tối đa `120,000` ký tự.
   - **Thiếu quy hoạch 3 tầng & Thư ký vận hành:** 16 agents hiện vận hành theo mô hình Hub-and-Spoke 4 vai trò kết hợp các dịch vụ tiến hóa rời rạc; `112` đề xuất `code_improvement_proposals` đang chất đống ở trạng thái `open`; `153/167` trace cũ thiếu `total_tokens` và `14/167` bằng `0`; chưa có Thư ký tổng hợp KPI/biểu đồ.
   - **Rủi ro tràn RAM trên laptop ~16 GB:** Chạy đồng thời Ollama (`qwen2.5:7b` + `bge-m3`, ~4.8–5.8 GB RAM / ~3.6 GB VRAM) với Playwright Chromium (`0.6–1.0 GB`) dễ kích hoạt ngưỡng `red` của [`hardware_profiler.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/hardware_profiler.py) và swap đĩa.
3. **Giải pháp đề xuất:**
   - **R2 (Deep Research 6 giai đoạn):** Khám phá nguồn ứng viên qua API tìm kiếm hợp pháp → Hàng đợi con người duyệt (`web_source_approval_queue`) → Thu thập fail-closed (`redirect: 'manual'` từng hop + DNS-SSRF + `robots.txt` + dừng ngay `401/403/407/451`) → Làm sạch DOM + quét `SK-18` toàn văn → Tổng hợp 3 vòng thành Evergreen Markdown chuẩn [`EXTERNAL_AI_KB_INGESTION_PROMPT.md`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md) → Làm mới định kỳ qua [`ProactiveCronEngine`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/api/scheduler.py).
   - **R3 (Kiến trúc 3 Tầng):** Chuẩn hóa 16/16 agent hiện có vào **Tầng 1 (Thủ thư — độc quyền ghi RAG)**, **Tầng 2 (Chuyên gia Dọc/Ngang theo khung `field_applicability.yaml` + Trưởng phòng QA với Cổng Chặn/Cảnh báo)**, và **Tầng 3 (Thư ký xuất báo cáo `.md`/`.json`/`.csv` + biểu đồ nhẹ giữ trần `< 120 MB` Vercel)** kèm ngân sách RAM `<= 16,384 MB`.

---

## Phần 1 (R1): Kiểm toán Toàn diện Hiện trạng `iso-agent-platform`, Đối chiếu Sai lệch & Đánh giá Tái sử dụng Crawler

### 1.1. Tổng quan kiến trúc & Bản đồ thành phần thực tế tại HEAD `d97b092`

Cấu hình dự án tại [`pyproject.toml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/pyproject.toml) (`version = "0.3.0"`, `17` core dependencies giữ trần gói Vercel `< 120 MB`, đồng bộ [`requirements.txt`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/requirements.txt)). Kiểm thử thực tế đã xác nhận:
- Python unit/integration suite: [`evals/test_suite.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/evals/test_suite.py) thu thập được **41 tests** (`--collect-only`).
- RAG benchmark: [`evals/rag_eval.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/evals/rag_eval.py).
- Node crawler suite: [`services/crawler-worker/test/worker.test.ts`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/test/worker.test.ts) đạt **16/16 tests pass** (`0` fail, `484 ms` với `node --test`).

| Phân hệ | Tệp / Thư mục xác minh | Quy mô & Ký hiệu thực tế tại `HEAD d97b092` |
| :--- | :--- | :--- |
| **Orchestration Graph** | [`src/graphs/main_workflow.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/graphs/main_workflow.py) (468 LOC) | `build_iso_workflow_graph`, `ISOAgentOrchestrator` (`_route_start`, `create_plan_hitl1`, `approve_and_execute`, `execute_single_document`); 2 chế độ `drive_template_clone` & `hls_scratch`. |
| **16 Agent Modules** | [`src/agents/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents) | `intake_agent.py` (123), `drive_router_agent.py` (94), `boss_agent.py` (437), `sub_agent_runner.py` (386), `specialist_agents.py` (753), `formatter_agent.py` (152), `qa_critic_agent.py` (419), `chat_memory_agent.py` (1149), `drive_markdown_agent.py` (149), `llm_modality_router_agent.py` (255), `skill_reflector.py` (201), `skill_evolution_engine.py` (1287), `coherence_reviewer_agent.py` (793), `learning_governor_agent.py` (1160), `python_tool_optimizer_agent.py` (1107), `code_advisor_agent.py` (1430). |
| **20 Skills (`SK-01..SK-20`)** | [`skills/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/skills) | [`01-intake-and-org-tree-scan.md`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/skills/01-intake-and-org-tree-scan.md) .. [`20-repo-health-code-advisor.md`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/skills/20-repo-health-code-advisor.md); khóa SHA-256 Frontmatter (`_frontmatter_sha256` trong [`skill_loader.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/skill_loader.py)); `protected_skills_manual_only`: `SK-10, SK-15, SK-17, SK-18, SK-19, SK-20`. |
| **13 Chat Tools (`SK-11`)** | [`chat_memory_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/chat_memory_agent.py) | `_build_chat_tools`: `search_knowledge_base`, `search_long_term_memory`, `save_memory_fact`, `forget_memory_fact`, `inspect_google_drive_tree`, `fetch_drive_template_preview`, `run_python_analysis`, `list_python_tools`, `run_saved_python_tool`, `register_python_tool`, `propose_iso_plan_hitl1`, `review_learning_governance`, `optimize_or_repair_python_tool`. |
| **10 Builtin Python Tools** | [`python_tool_vault.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/tools/python_tool_vault.py) (2078), [`sandbox_executor.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/tools/sandbox_executor.py) (546) | `calc_defect_rate_ppm`, `calc_process_capability_cpk`, `calc_pareto_80_20`, `calc_5s_audit_score`, `calc_oee_availability_perf_qual`, `calc_hira_risk_matrix`, `calc_fmea_rpn_ap`, `calc_six_sigma_dpmo`, `calc_iso19011_audit_mandays`, `calc_aql_sampling_2859`; Sandbox chặn `MAX_AST_POW_EXPONENT=10_000`, `JobObject` 384 MB trên Windows, `SANDBOX_PREFER_DOCKER=false`. |
| **Core, Telemetry & Housekeeping** | [`src/core/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core) | [`llm_router.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/llm_router.py) (1572, `GeminiRouter` Circuit Breaker `429/503` cooldown `180s` sau 2 lỗi, Adaptive Embed `16->8->4->2->1`, Batched OCR `8->4->2->1`), [`telemetry.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/telemetry.py) (306, **18 loại trace event** vào `outputs/traces/YYYY-MM-DD.jsonl` + OTLP/HTTP Langfuse), [`hardware_profiler.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/hardware_profiler.py) (329, `HardwareProfile`: `green/yellow/red/cloud_managed`), [`housekeeping.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/housekeeping.py) (568, `run_housekeeping` 7 tác vụ + WAL `PASSIVE`), [`state.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/state.py) (489), [`guardrails.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/guardrails.py) (151), [`settings.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/settings.py) (283). |
| **Knowledge, DB & Staging** | [`src/knowledge/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge) | [`db_adapter.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/db_adapter.py) (171, `DualDatabaseAdapter`), [`rag_pipeline.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/rag_pipeline.py) (1039, `PartitionedAgenticRAG` `0.6` vector + `0.4` BM25/FTS5, `_BucketVectorSnapshot` cap `16`), [`ingestion.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/ingestion.py) (`ingest_text_to_bucket`, `filter_noisy_rag_chunks`), [`staging_memory.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/staging_memory.py) (1090, `KnowledgeStagingStore`), [`web_staging_bridge.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/web_staging_bridge.py) (1031, `WebCrawlRegistryStore`, `ingest_web_candidates_to_staging`, `ingest_web_attachment_to_staging`), [`persistent_store.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/persistent_store.py) (949), [`learning_store.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/learning_store.py) (1021), [`memory.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/memory.py) (97), [`session_compressor.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/session_compressor.py). |
| **API, Scheduler, Gateway & UI** | [`api/main.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/api/main.py) (1480), [`api/scheduler.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/api/scheduler.py) (297), [`public/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/public) | **65 `@app.<method>` decorators / 61 unique paths**; `ProactiveCronEngine` thuần `asyncio`; [`telegram_adapter.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/api/gateways/telegram_adapter.py); [`src/protocols/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/protocols) (`a2a_server.py`, `gdrive_mcp_server.py`, `mcp_client.py`); Web SPA tại [`public/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/public) (`index.html`, `app.js`, `styles.css`, `config.js`); [`ui/app.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/ui/app.py); bộ launcher [`ISO_ON.bat`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/ISO_ON.bat), [`ISO_OFF.bat`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/ISO_OFF.bat), [`ISO_TOGGLE.bat`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/ISO_TOGGLE.bat), [`ISO_TUNNEL.bat`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/ISO_TUNNEL.bat) gọi [`install_autostart_task.ps1`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/scripts/install_autostart_task.ps1) & [`start_local_tunnel.ps1`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/scripts/start_local_tunnel.ps1). |
| **Sidecar Crawler Worker** | [`services/crawler-worker/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker) | [`package.json`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/package.json) (`node >= 22.15.0`, `crawlee@^3.13.0`, `js-yaml`, `turndown`, optional `playwright@^1.51.0`), `src/{index,engine,policy,robots,extract,bridge-client,dedup-and-throttle,adaptive-selector}.ts`; hỗ trợ 6 mode (`sitemap`, `rss`, `json_api`, `csv_feed`, `http_cheerio`, `playwright` với `useFingerprints: false`); **`node_modules` chưa cài**. |
| **Configs (`configs/*.yaml`)** | [`configs/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs) (7 tệp) | [`authorized_web_sources.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/authorized_web_sources.yaml) (`v1.2`, `enabled: false`, `sources: []`), [`knowledge_buckets.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/knowledge_buckets.yaml) (7 kho, `1200/200`), [`models.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/models.yaml) (`gemini-2.5-flash` trước `gemini-4-hydrogen`, `bge-m3`, `qwen2.5:7b`, `num_ctx: 4096`), [`learning_governance_rules.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/learning_governance_rules.yaml), [`field_applicability.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/field_applicability.yaml) (9 `document_types`), [`formatting_tcvn6909.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/formatting_tcvn6909.yaml), [`mcp_servers.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/mcp_servers.yaml). |

**Trạng thái dữ liệu thực tế trong [`data/iso_agent.db`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/data/iso_agent.db) (read-only):**
- **21 bảng logic:** `19` bảng cơ sở (`client_long_term_memory`, `client_projects`, `code_improvement_proposals`, `conversation_messages`, `conversations`, `drive_sync_registry`, `gateway_kv_state`, `generated_documents`, `knowledge_staging_buffer`, `learning_audit_reports`, `python_tool_vault`, `python_tool_versions`, `rag_chunks`, `session_summaries`, `skill_failure_clusters`, `skill_metrics_snapshots`, `template_slot_maps`, `tool_failure_events`, `web_crawl_registry`) + `2` bảng ảo FTS5 (`rag_chunks_fts`, `conversation_messages_fts`) (+ 10 shadow tables FTS5 và `sqlite_stat1`).
- **7 kho RAG (`1,684` chunks — 100% `ollama:bge-m3`, `0` `hash_fallback`):** `kb_iso_standards` **1,665** (`98.87%`), `kb_doc_control_and_ims` **6**, `kb_vietnam_laws` **4**, `kb_training_audit` **3**, `kb_conformity_regulations` **2**, `kb_formatting_tcvn6909` **2**, `kb_productivity_tools` **2**. Tổng `knowledge_base/` có 40 tệp `.md`.
- **Trạng thái tiến hóa & telemetry:** `web_crawl_registry`: `0` bản ghi; `knowledge_staging_buffer`: `0` pending (`rag_fact`: 1 approved, 2 rejected; `skill_patch`: 9 rejected); `python_tool_versions`: 10 tools `version=1, role='champion'`, `tool_failure_events`: `0`; `code_improvement_proposals`: **112** đề xuất ở trạng thái `open`; `skill_metrics_snapshots`: `59`; `skill_failure_clusters`: `0`; `learning_audit_reports`: 4 `action_required`, 3 `healthy`; `outputs/traces/`: 4 tệp (`2026-12-04.jsonl`: 131 dòng, `2026-12-05.jsonl`: 20, `2026-12-06.jsonl`: 13, `2026-12-07.jsonl`: 3).

---

### 1.2. Bảng đối chiếu sai lệch giữa 6 tài liệu Brain cũ và Mã nguồn thực tế tại HEAD `d97b092`

Các tài liệu phân tích trước đó tại [`brain/96384725-ff46-40d5-bcb7-4ae1d620c5bf/`](file:///C:/Users/hoang/.gemini/antigravity/brain/96384725-ff46-40d5-bcb7-4ae1d620c5bf): [`01_iso_agent_full_architecture_and_core_tech.md`](file:///C:/Users/hoang/.gemini/antigravity/brain/96384725-ff46-40d5-bcb7-4ae1d620c5bf/01_iso_agent_full_architecture_and_core_tech.md), [`02_universal_code_based_ai_agent_blueprint_v3.md`](file:///C:/Users/hoang/.gemini/antigravity/brain/96384725-ff46-40d5-bcb7-4ae1d620c5bf/02_universal_code_based_ai_agent_blueprint_v3.md), [`03_complete_python_skills_tools_and_tool_calling_catalog.md`](file:///C:/Users/hoang/.gemini/antigravity/brain/96384725-ff46-40d5-bcb7-4ae1d620c5bf/03_complete_python_skills_tools_and_tool_calling_catalog.md), [`crawlee_scrapy_scrapling_master_guide.md`](file:///C:/Users/hoang/.gemini/antigravity/brain/96384725-ff46-40d5-bcb7-4ae1d620c5bf/crawlee_scrapy_scrapling_master_guide.md), [`iso_agent_full_project_audit_and_io_matrix.md`](file:///C:/Users/hoang/.gemini/antigravity/brain/96384725-ff46-40d5-bcb7-4ae1d620c5bf/iso_agent_full_project_audit_and_io_matrix.md), [`iso_agent_v04_self_evolving_architecture.md`](file:///C:/Users/hoang/.gemini/antigravity/brain/96384725-ff46-40d5-bcb7-4ae1d620c5bf/iso_agent_v04_self_evolving_architecture.md) có các điểm lỗi thời/sai lệch sau so với mã nguồn hiện tại:

| Hạng mục | Số liệu trong Brain docs cũ | Thực tế kiểm chứng tại HEAD `d97b092` | Nguồn thực tế |
| :--- | :--- | :--- | :--- |
| **Số Agent Python (`src/agents/`)** | Audit cũ (mốc `2670584`) ghi **13 agents** | **16 agent modules** (thêm `skill_evolution_engine.py`, `python_tool_optimizer_agent.py`, `code_advisor_agent.py`) | [`src/agents/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents) |
| **Số Skills (`skills/*.md`)** | Audit cũ & `01/03` ghi **18 skills (`SK-01..SK-18`)** | **20 skills (`SK-01..SK-20`)** (đã có `SK-19` & `SK-20`) | [`skills/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/skills) |
| **Số Chat Tools (`SK-11`)** | Docstring L101 ghi `11`; `03_...` & audit ghi **12 tools** | **13 tools** (đã thêm `optimize_or_repair_python_tool`) | [`chat_memory_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/chat_memory_agent.py) |
| **Số Builtin Python Tools** | Audit cũ ghi **4**; `03_...` ghi 4 builtin + đề xuất 6 | **10 builtin tools** đều đã đăng ký `champion` v1 trong `python_tool_versions` | [`python_tool_vault.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/tools/python_tool_vault.py) |
| **Số bảng SQLite** | Audit cũ ghi **16** (`14+2`); `v04` dự kiến thêm 4 thành 20 | **21 bảng logic** (`19` bảng cơ sở + `2` bảng ảo FTS5) | [`data/iso_agent.db`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/data/iso_agent.db) |
| **Trạng thái `hash_fallback_256`** | Audit cũ & `v04` ghi **782/1,684 chunks** bị `hash_fallback_256` | **`0` chunks `hash_fallback` — 1,684/1,684 là `ollama:bge-m3`** | [`data/iso_agent.db`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/data/iso_agent.db) |
| **Thứ tự model `models.yaml`** | Audit cũ báo `gemini-4-hydrogen` đứng trước gây treo OCR | `gemini-2.5-flash` **đã đứng đầu**, kèm Circuit Breaker `429/503` `180s` | [`models.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/models.yaml), [`llm_router.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/llm_router.py) |
| **Phiên bản Crawlee trong Sidecar** | `crawler-worker/README.md` & `01_...` gọi **"Crawlee v4.0.0"** | `package.json` pin **`crawlee@^3.13.0`**, `node_modules` chưa cài; các module TS là tự cài đặt lấy cảm hứng từ Crawlee v4, Scrapy v2.20, Scrapling v0.5.2 | [`services/crawler-worker/package.json`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/package.json) |
| **Số loại Telemetry Events** | `telemetry.py` docstring ghi **8**, sơ đồ `01_...` ghi **17** | Chính xác **18 event types** đang được phát trong `src/` & `api/` | [`telemetry.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/telemetry.py), [`api/main.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/api/main.py) |
| **Số FastAPI Endpoints** | Audit cũ ghi **46 routes** | **65 `@app.<method>` decorators / 61 unique paths** *(mốc `d97b092`; hiện tại `main` đã mở rộng lên **75** `@app.*` routes / **79** `APIRoute` gồm 4 static)* | [`api/main.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/api/main.py) |
| **Vị trí Web SPA** | Một số ghi chú nhắc `ui/web_app/` | Web SPA thực tế nằm ở **`public/`** (`index.html`, `app.js`, `styles.css`, `config.js`); `ui/` chỉ có `app.py` | [`public/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/public) |
| **Số liệu 3 kho Crawler trong Master Guide** | `crawlee_scrapy_scrapling_master_guide.md` ghi Crawlee `199 .ts / 45,851 LOC`, Scrapy `14` phân hệ, Scrapling `6` gói | Crawlee `packages/` thực tế **`209` `.ts`** (`208` trừ `.d.ts`) / **`46,048` LOC**; Scrapy `scrapy/` có **`16` thư mục con**; Scrapling `scrapling/` có **`5` subpackages + `3` root `.py`** | [`crawlee-master/packages`](file:///C:/Users/hoang/.gemini/antigravity/scratch/crawlee-master/packages), [`scrapy-master/scrapy`](file:///C:/Users/hoang/.gemini/antigravity/scratch/scrapy-master/scrapy), [`Scrapling-main/scrapling`](file:///C:/Users/hoang/.gemini/antigravity/scratch/Scrapling-main/scrapling) |
| **Scheduler nền** | `pyproject.toml` `[gateway]` liệt kê `apscheduler>=3.10` | `ProactiveCronEngine` chạy **thuần `asyncio`** (`create_task` + `wait_for`), không import `apscheduler` | [`api/scheduler.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/api/scheduler.py) |
| **Kiến trúc `v0.4` & `02_blueprint_v3`** | Đề xuất như thiết kế tương lai | Đa phần cơ chế Pha 0–4 (`SK-19`, `SK-20`, Failure Clustering, Shadow A/B, Compaction, `ast.Pow`) **đã cài đặt**, NHƯNG **Deep Research đa vòng**, **Tầng 1 Thủ thư thống nhất**, **Tầng 2 Trưởng phòng QA theo khung hồ sơ**, và **Tầng 3 Thư ký báo cáo** **chưa tồn tại hoàn chỉnh** | Toàn kho `d97b092` |

---

### 1.3. Kiểm toán lỗ hổng vận hành, bảo mật & điểm nghẽn trên Windows PowerShell 5.1 (~16 GB RAM)

1. **Lỗ hổng Dữ liệu & Tri thức (Knowledge & Crawl Gaps):**
   - `98.87%` tri thức (`1,665/1,684`) dồn vào `kb_iso_standards`; 6 kho còn lại (`kb_doc_control_and_ims`, `kb_vietnam_laws`, `kb_training_audit`, `kb_conformity_regulations`, `kb_formatting_tcvn6909`, `kb_productivity_tools`) chỉ có tổng cộng `19` chunks (`2–6` chunks/kho). Hybrid Search (`0.6` vector + `0.4` BM25) vì vậy gần như mất tác dụng tra cứu pháp luật VN, TCVN/QCVN, công cụ NSCL và ISO 19011.
   - [`crawler-worker`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker) đang ngủ đông (`enabled: false`, `sources: []`, `web_crawl_registry = 0`, thiếu `node_modules`) và mới dừng ở *scrape trực tiếp từ allowlist gán tay* thành `rag_fact` thô, thiếu: (a) tìm kiếm khám phá nguồn web mở, (b) hàng đợi duyệt tay domain mới, (c) tổng hợp Deep Research đa vòng ra Evergreen Markdown, và (d) lịch làm mới định kỳ kiểm tra hiệu lực văn bản.
2. **Lỗ hổng Kiến trúc Vận hành & Quản trị Chất lượng (Hub-and-Spoke 4 vai trò):**
   - **Hiện trạng Hub-and-Spoke 4 vai trò:** Trong [`main_workflow.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/graphs/main_workflow.py), [`boss_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/boss_agent.py) và [`specialist_agents.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/specialist_agents.py), **Hub** là `ISOAgentOrchestrator` + `boss_agent` (`SK-03`) điều phối các node LangGraph (`intake` → `boss` HITL #1 → `drive_router` → `sub_agent_worker` / `sequential_research` → `research_aggregator` → `specialists` → `formatter` → `qa_critic` → `finalize`) cùng nhánh hội thoại phụ [`chat_memory_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/chat_memory_agent.py) (`SK-11`). **4 Spoke roles** nằm trong `SPECIALIST_SKILL_MAP`: `specialist_iso` (`SK-05`), `specialist_productivity` (`SK-06`), `specialist_conformity` (`SK-07`), `specialist_training` (`SK-08`). Các module còn lại (`drive_markdown_agent`, `llm_modality_router_agent`, `skill_reflector`, `skill_evolution_engine`, `coherence_reviewer_agent`, `learning_governor_agent`, `python_tool_optimizer_agent`, `code_advisor_agent`) hoạt động rời rạc, chưa quy hoạch thành 3 tầng rành mạch.
   - `112` đề xuất `code_improvement_proposals` ở trạng thái `open` không có người xử lý vì thiếu Tầng 3 Thư ký gom nhóm/ưu tiên `P0/P1/P2`.
   - `153/167` sự kiện trace cũ bị thiếu trường `total_tokens` và `14/167` có `total_tokens = 0` (chủ yếu là tác vụ không gọi LLM hoặc Ollama local chưa đo), khiến việc tính chi phí trung bình hiện tại sẽ bị sai lệch nếu chia trực tiếp.
   - [`field_applicability.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/field_applicability.yaml) (9 `document_types`) mới dùng để kiểm tra trường khi tạo hồ sơ, chưa gắn thành rubric cổng chặn/không chặn thống nhất cho Trưởng phòng QA.
3. **Lỗ hổng Bảo mật Web-Ingest đã phát hiện trong mã nguồn hiện tại:**
   - **Redirect theo sau mặc định:** [`engine.ts`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/src/engine.ts) đang gọi `fetch(..., { redirect: 'follow' })` tại `fetchPolite` (L432), sitemap (L664) và RSS (L729) — cho phép HTTP client đi qua các hop redirect trung gian trước khi kiểm tra allowlist/SSRF ở URL cuối.
   - **Thiếu phân giải DNS chống DNS-Rebinding:** [`isSafePublicUrl`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/src/policy.ts) và [`is_safe_public_url`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/web_staging_bridge.py) (L156, gọi trong `validate_url_against_allowlist` L339) mới kiểm tra chuỗi hostname/IP literal, chưa gọi `dns.lookup` / `socket.getaddrinfo` để chặn tên miền phân giải về IP nội bộ (`127.0.0.0/8`, RFC1918, `169.254.169.254`).
   - **Cắt ngắn cổng `SK-18` (`filtered_md[:12000]`):** Tại [`web_staging_bridge.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/web_staging_bridge.py) (L733), `evaluate_learning_candidate_policy` chỉ nhận `filtered_md[:12000]` trong khi `WebIngestDocument.content_markdown` cho phép tối đa `120,000` ký tự — bỏ hở vùng `12,001..120,000` trước Prompt Injection, Secret và PII.
   - **Giới hạn bộ lọc HTML (`extract.ts`):** [`sanitizeHtmlForAi`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/src/extract.ts) (L119) đã xử lý comments, `<template>`, `aria-hidden="true"`, `hidden`, CSS inline (`display:none`, `visibility:hidden`, `opacity:0`, `font-size:0`, `height/width/max-height/max-width: 0`) và zero-width chars, **nhưng chưa chặn `clip-path`**; việc gỡ `<script>`/`<style>` vẫn dựa vào regex trong `stripChromeTags` thay vì gỡ theo cây DOM ở bước sanitize đầu vào.
4. **Điểm nghẽn Tài nguyên & Môi trường Windows PowerShell 5.1 (~16 GB RAM, GTX 1650 4 GB VRAM):**
   - **Tranh chấp RAM/VRAM:** Windows OS (~3.8–4.5 GB) + Ollama (`qwen2.5:7b` Q4 + `bge-m3`: ~4.8–5.8 GB RAM, ~3.6 GB VRAM) + FastAPI (`0.4–0.8 GB`) đã dùng ~10–11 GB. Chạy đồng thời Playwright Chromium (`0.6–1.0 GB`) và Python Sandbox (`JobObject` 384 MB) dễ chạm ngưỡng `red` của `HardwareProfiler`.
   - **Rủi ro PowerShell 5.1 & Bảo trì mã:** PowerShell 5.1 không hỗ trợ `&&`/`||`, dễ lỗi encoding nếu không ép UTF-8 NFC; 5 tệp monolithic > 1,000 LOC (`python_tool_vault.py` 2078, `llm_router.py` 1572, `engine.ts` 1519, `api/main.py` 1480, `code_advisor_agent.py` 1430); `9/9` `skill_patch` cũ bị reject; [`housekeeping.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/housekeeping.py) chưa có quy tắc dọn `outputs/reports/`.

---

### 1.4. Ma trận Đánh giá Tái sử dụng 3 Kho Crawler Tham chiếu (Read-Only)

| Kho tham chiếu | (A) Giữ / Kế thừa hoặc Bọc an toàn | (B) Tránh kéo trực tiếp (nặng / sai runtime trên 16 GB RAM & Vercel `< 120 MB`) | (C) Cấm tuyệt đối theo R4 (Loại trừ hoàn toàn) |
| :--- | :--- | :--- | :--- |
| **[`crawlee-master`](file:///C:/Users/hoang/.gemini/antigravity/scratch/crawlee-master)** (`v4.0.0`, Node `>=22.15`, `209 .ts` / `46,048 LOC`) | Mẫu `normalizeHostname`, `TwoGenerationDedupCache`, `PerDomainThrottler`, phân loại lỗi retry vs non-retry, atomic JSON state checkpoint, kiến trúc HTTP-first ưu tiên trên `services/crawler-worker`. | Kéo nguyên monorepo `Crawlee` (`website/` chiếm `246.09/252.6 MB`), `stagehand-crawler`, `puppeteer-crawler`; chạy `Playwright` làm mặc định (chỉ bật opt-in khi có mutex RAM). | [`packages/impit-client`](file:///C:/Users/hoang/.gemini/antigravity/scratch/crawlee-master/packages/impit-client), `apify-node-curl-impersonate`, `camoufox`, `useFingerprints: true`, `browserforge`, mọi kỹ thuật giả mạo TLS/WAF. |
| **[`scrapy-master`](file:///C:/Users/hoang/.gemini/antigravity/scratch/scrapy-master)** (`v2.20.0`, Python, `16` subdirs / `209 .py` / `39,341 LOC`) | Mẫu `AutoThrottle` bất đối xứng, `CloseSpider` (4 cầu chì), `HttpCacheMiddleware` (RFC 9111), `Protego` (`robots.txt`), `w3lib` URL canonicalization, `defusedxml` chống XXE, `RESPONSE_MAX_ACTIVE_SIZE`, `Retry-After` HTTP-date. Phần lớn đã chuyển thể sang [`services/crawler-worker/src/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/src). | Cài nguyên bộ `Scrapy` (`Twisted>=23.10.0`, `pyOpenSSL`, `cryptography`, `lxml`) vào core Python vì xung đột mô hình `asyncio` FastAPI và có nguy cơ vượt trần `< 120 MB` của Vercel. Nên dùng `httpx` + `beautifulsoup4`/`defusedxml` hoặc sidecar TS. | Không có module né WAF mặc định; tuyệt đối không cấu hình middleware xoay proxy né chặn HTTP `401/403/407/451`. |
| **[`Scrapling-main`](file:///C:/Users/hoang/.gemini/antigravity/scratch/Scrapling-main)** (`v0.5.2`, Python, `5` subpackages + `3` root `.py` / `62 .py` / `16,307 LOC`) | Mẫu [`_sanitize_for_ai`](file:///C:/Users/hoang/.gemini/antigravity/scratch/Scrapling-main/scrapling/core/shell.py) (`shell.py` & [`custom.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/Scrapling-main/scrapling/engines/toolbelt/custom.py)), `Selector` tự định vị thích ứng (adaptive similarity), magic-bytes `gunzip`, [`spiders/{cache,checkpoint,throttle}.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/Scrapling-main/scrapling/spiders/throttle.py), `IGNORED_EXTENSIONS` ([`links.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/Scrapling-main/scrapling/spiders/links.py)). | Bộ browser automation nặng đi kèm khi chỉ cần lấy HTML tĩnh, RSS, Sitemap hoặc API JSON. | [`_stealth.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/Scrapling-main/scrapling/engines/_browsers/_stealth.py), [`stealth_chrome.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/Scrapling-main/scrapling/fetchers/stealth_chrome.py), [`fingerprints.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/Scrapling-main/scrapling/engines/toolbelt/fingerprints.py), [`proxy_rotation.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/Scrapling-main/scrapling/engines/toolbelt/proxy_rotation.py), `curl_cffi`, `patchright`, `browserforge`, `apify-fingerprint-datapoints`, Turnstile bypass. |

---

## Phần 2 (R2): Thiết kế Luồng Quét & Tổng hợp Tài liệu Deep Research làm Kho Tri thức Thường xuyên

### 2.1. Kiến trúc tổng thể & Luồng 6 giai đoạn (Fail-Closed)

Luồng Deep Research mở rộng trực tiếp [`services/crawler-worker/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker), [`web_staging_bridge.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/web_staging_bridge.py) và [`ProactiveCronEngine`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/api/scheduler.py) theo nguyên tắc **khám phá mở hợp pháp → duyệt tay trước khi thu thập → tải fail-closed → lọc sạch toàn văn → tổng hợp 3 vòng ra Evergreen Markdown → nạp có cổng kiểm định RAG**.

```mermaid
flowchart TD
    T["Trigger: Kho mỏng dưới 50 chunks\nhoặc lệnh /discover topic"] --> S1["Giai đoạn 1: DiscoveryStage\nAPI tìm kiếm chính thức hoặc SearXNG\n(Không scrape SERP)"]
    S1 --> Q1[("web_source_approval_queue\npending_approval")]
    Q1 --> S2{"Giai đoạn 2: HumanApprovalGate\nDuyệt tay qua Tab 3 / Telegram"}
    S2 -- "Từ chối" --> R0["Lưu trạng thái rejected\nKhông tải nội dung"]
    S2 -- "Phê duyệt + Khóa allowlist" --> S3["Giai đoạn 3: CompliantFetchStage\nredirect: manual + DNS-SSRF\nrobots.txt + Dừng 401/403/407/451"]
    S3 -- "Vi phạm / Restricted" --> E1["AccessRestrictedError hoặc SSRFBlocked\nDừng ngay + Ghi web_crawl_registry"]
    S3 -- "Nội dung thô hợp lệ" --> S4["Giai đoạn 4: Sanitization & SK-18\nDOM sanitize + clip-path\nSK-18 quét toàn văn 120,000 chars"]
    S4 -- "SK18InjectionHit" --> Q2["Cách ly quarantine\nChặn đưa vào tổng hợp"]
    S4 -- "Sạch" --> S5["Giai đoạn 5: MultiRoundSynthesisStage\nVòng 1 Phân rã -> Vòng 2 Đối chiếu .gov.vn\n-> Vòng 3 Evergreen Markdown"]
    S5 --> STG[("knowledge_staging_buffer\nentry_type = rag_fact")]
    STG --> H2{"Con người duyệt 1 chạm\nhoặc SK-18 Auto-Governor"}
    H2 -- "Approve" --> RAG["ingest_text_to_bucket\nollama:bge-m3 + FTS5 + rag_eval gate"]
    RAG --> S6["Giai đoạn 6: PeriodicRefreshStage\nProactiveCronEngine ETag / Last-Modified\n304 gia hạn | Đổi hash -> Chạy lại 3-5"]
```

---

### 2.2. Đặc tả chi tiết từng giai đoạn

1. **Giai đoạn 1 — Khám phá Ứng viên Nguồn Web Mở (`DiscoveryStage`):**
   - **Kích hoạt:** Kho RAG có `< 50` chunks (hiện áp dụng cho 6/7 kho), yêu cầu chuyên đề từ Tầng 1/Tầng 2, hoặc lệnh thủ công `/discover <topic>`.
   - **Cơ chế hợp pháp:** Chỉ sử dụng API tìm kiếm chính thức (Google Custom Search JSON API, Bing Web Search API, SearXNG self-hosted) hoặc truy vấn API metadata công khai của cơ quan nhà nước/tổ chức tiêu chuẩn (`vbpl.vn`, `tcvn.gov.vn`, trang mở `iso.org`). Tuyệt đối **không** scrape trang kết quả tìm kiếm (SERP) và **không** sử dụng bất kỳ kỹ thuật né bot nào.
   - **Đầu ra:** Bản ghi `DiscoveryCandidate` lưu vào bảng `web_source_approval_queue` (`status = 'pending_approval'`), chỉ chứa metadata (`seed_urls`, `snippet_preview`, `authority_tier`), **chưa** tải sâu tài liệu.
2. **Giai đoạn 2 — Hàng đợi Phê duyệt Nguồn của Con người (`HumanApprovalGate`):**
   - **Fail-Closed:** Mọi domain mới bắt buộc qua phê duyệt tại Tab 3 Web SPA hoặc Telegram inline HMAC trước khi ghi vào danh sách cấp phép runtime.
   - **Tham số khóa khi duyệt:** `approved_by`, `target_bucket` (1 trong 7 kho), `allowed_hostnames`, `include_patterns`, `exclude_patterns`, `mode` (`sitemap | rss | json_api | csv_feed | http_cheerio | playwright`), `max_depth <= 2`, `max_pages <= 30`, `refresh_interval_days` (`30` cho Luật/QCVN, `90` cho ISO/NSCL), `effective_until`.
3. **Giai đoạn 3 — Kiểm định Fail-Closed & Thu thập Lịch sự (`CompliantFetchStage`):**
   - Nâng cấp [`engine.ts`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/src/engine.ts) và [`policy.ts`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/src/policy.ts) từ `redirect: 'follow'` hiện tại sang cơ chế sau:
     - **Kiểm tra hop-by-hop (`redirect: 'manual'` / `follow_redirects=False`, tối đa 4 hop):** Trước khi gửi request và tại mỗi header `Location`, gọi `validate_url_against_allowlist` / `isUrlAllowedForSource` và `is_safe_public_url` / `isSafePublicUrl` **kèm phân giải DNS** (`dns.lookup` / `socket.getaddrinfo`) để bảo đảm mọi IP trả về đều là public unicast (`is_global`, chặn loopback, RFC1918, link-local, `169.254.169.254`, CGNAT).
     - **`robots.txt` Fail-Closed:** Sử dụng `RobotsCache` BOM-safe + `Request-rate` + `Crawl-delay`; lỗi đọc, timeout, `401/403` hoặc `>= 500` trên `/robots.txt` → từ chối tải.
     - **Throttling & Cache:** `PerDomainThrottler` (`min_crawl_delay_secs >= 2.0s`), `AutoThrottle`, tôn trọng `Retry-After`, hỗ trợ `If-None-Match` (`ETag`) & `If-Modified-Since` (RFC 9111).
     - **Dừng ngay khi bị chặn truy cập:** Gặp HTTP **`401`, `403`, `407`, `451`** → dừng ngay (`AccessRestrictedError`), không retry né tránh, ghi trạng thái `restricted_stopped` vào `web_crawl_registry` và báo về Tầng 3.
     - **Giới hạn luồng dữ liệu & đính kèm:** Trần `max_active_response_mb: 32`, kiểm tra XXE (`<!DOCTYPE`/`<!ENTITY`), magic-bytes `gunzip` tối đa `10 MB`, MIME allowlist; tệp đính kèm (`.pdf/.docx/.xlsx`) chuyển qua `ingest_web_attachment_to_staging` → `SK-14`/`SK-13`.
4. **Giai đoạn 4 — Làm sạch HTML, Chống Prompt Injection & Quét `SK-18` Toàn văn (`Sanitization & SK-18 Gate`):**
   - **Nâng cấp tiền-Turndown (`extract.ts`):** Kế thừa `sanitizeHtmlForAi` + `stripChromeTags`, nâng cấp lên xử lý theo cây DOM trước `turndown` để gỡ triệt để `<script>`, `<style>`, `<noscript>`, `<template>`, phần tử `aria-hidden="true"`, `hidden`, CSS ẩn (bổ sung **`clip-path`** vào danh sách `ZERO_HIDING_PROPERTIES`/kiểm tra inline style), và chuẩn hóa Unicode NFC trước khi chuyển Markdown.
   - **Khắc phục lỗ hổng cắt ngắn `12,000` ký tự:** Sửa thiết kế tại [`web_staging_bridge.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/web_staging_bridge.py) (L733) từ `filtered_md[:12000]` sang **quét trượt theo cửa sổ gối đầu (sliding/chunked scan: cửa sổ `10,000` ký tự, gối đầu `1,000` ký tự)** trên toàn bộ `120,000` ký tự của `content_markdown` qua `evaluate_learning_candidate_policy` (8 regex Prompt Injection, Secret regexes, PII regexes, Poisoning negation). Bất kỳ cửa sổ nào vi phạm → cách ly (`quarantine`), chặn đưa vào Giai đoạn 5.
5. **Giai đoạn 5 — Tổng hợp Deep Research Đa Vòng → Evergreen Markdown (`MultiRoundSynthesisStage`):**
   - **Vòng 1 — Phân rã & Đối chiếu nguồn (ngân sách <= 6,000 tokens/nguồn):** Trích xuất điều khoản, định mức, số liệu, ngày hiệu lực và phạm vi áp dụng; xác định khoảng trống để sinh truy vấn bổ sung *chỉ trong các nguồn đã duyệt*.
   - **Vòng 2 — Xác minh chéo & Giải quyết mâu thuẫn:** Đối chiếu `>= 2` nguồn; văn bản pháp quy/hợp quy bắt buộc ưu tiên nguồn `.gov.vn` / Bộ ban ngành hơn trang tổng hợp thứ cấp; kiểm định `effective_status` (`in_force | amended | superseded`) để không trích dẫn văn bản hết hiệu lực.
   - **Vòng 3 — Chuẩn hóa Evergreen Markdown Document:** Xuất 01 tệp `.md` khớp chính xác chuẩn [`EXTERNAL_AI_KB_INGESTION_PROMPT.md`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md) (YAML Frontmatter + mục `##`/`###` tự đủ ngữ cảnh **600–1,100 ký tự** khớp `1200/200` của [`knowledge_buckets.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/knowledge_buckets.yaml) + dòng `**Từ khóa tra cứu:** ...` + bảng GFM sạch + tiếng Việt NFC + giữ nguyên 100% điều khoản `"phải" (shall)`).
   - **Đẩy Staging & Cổng RAG Eval:** Ghi vào `knowledge_staging_buffer` (`entry_type='rag_fact'`) → `SK-18` audit → người dùng duyệt 1 chạm → Tầng 1 gọi `ingest_text_to_bucket()` (cưỡng chế `ollama:bge-m3` non-destructive guard + FTS5). Nếu đợt nạp `>= 20` chunks, tự kích hoạt `evals/rag_eval.py`: chặn xác nhận nâng cấp nếu `Hit@3` hoặc `MRR@5` giảm `> 2%`.
6. **Giai đoạn 6 — Làm mới Định kỳ (`PeriodicRefreshStage`):**
   - [`ProactiveCronEngine`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/api/scheduler.py) quét hàng ngày các bản ghi `web_crawl_registry` có `next_refresh_at <= now()`.
   - Gửi request điều kiện (`ETag` / `Last-Modified` / sitemap `<lastmod>`): HTTP `304` chỉ gia hạn `next_refresh_at` (0 token LLM); nếu `content_hash` thay đổi → chạy lại Giai đoạn 3–5 và đánh dấu tài liệu cũ là `superseded` để bảo toàn lịch sử truy vết.

---

### 2.3. Hợp đồng Dữ liệu & Ma trận Xử lý Lỗi R2

#### A. Bảng mới đề xuất: `web_source_approval_queue` (SQLite/PostgreSQL)
```sql
CREATE TABLE IF NOT EXISTS web_source_approval_queue (
    candidate_id TEXT PRIMARY KEY,
    topic_query TEXT NOT NULL,
    target_bucket TEXT NOT NULL,
    proposed_source_id TEXT NOT NULL,
    domain TEXT NOT NULL,
    seed_urls_json TEXT NOT NULL,
    snippet_preview TEXT NOT NULL DEFAULT '',
    authority_tier TEXT NOT NULL CHECK (authority_tier IN ('gov_official','standards_body','academic_vendor','community')),
    discovery_provider TEXT NOT NULL,
    rationale TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL CHECK (status IN ('pending_approval','approved','rejected','expired')),
    approved_mode TEXT DEFAULT 'http_cheerio',
    allowed_hostnames_json TEXT DEFAULT '[]',
    include_patterns_json TEXT DEFAULT '[]',
    exclude_patterns_json TEXT DEFAULT '[]',
    max_depth INTEGER DEFAULT 2,
    max_pages INTEGER DEFAULT 25,
    refresh_interval_days INTEGER DEFAULT 30,
    effective_until TEXT DEFAULT '',
    approved_by TEXT DEFAULT '',
    discovered_at TEXT NOT NULL,
    reviewed_at TEXT DEFAULT ''
);
```

#### B. Mở rộng bảng hiện có: `web_crawl_registry`
Giữ nguyên các cột hiện có tại `HEAD d97b092` và bổ sung 4 cột phục vụ vòng đời làm mới định kỳ:
- `next_refresh_at TEXT DEFAULT ''` (mốc ISO-8601 cần kiểm tra lại)
- `refresh_interval_days INTEGER DEFAULT 30`
- `effective_status TEXT DEFAULT 'in_force'` (`in_force | amended | superseded | unknown`)
- `last_http_status INTEGER DEFAULT 0` (ghi nhận `200`, `304`, hoặc `401/403/407/451` khi `restricted_stopped`)

#### C. Hợp đồng JSON: `ResearchSynthesisBundle` & Schema Evergreen Markdown
```json
{
  "bundle_id": "rsb_20261207_luat_bvmt",
  "topic_query": "Nghĩa vụ báo cáo công tác bảo vệ môi trường theo NĐ 08/2022/NĐ-CP",
  "target_bucket": "kb_vietnam_laws",
  "source_records": [
    {
      "url": "https://vbpl.vn/...",
      "authority_tier": "gov_official",
      "content_sha256": "e3b0c442...",
      "effective_status": "in_force",
      "fetched_at": "2026-12-07T03:00:00Z"
    }
  ],
  "round1_claims_count": 18,
  "round2_conflicts_resolved": 1,
  "round2_authority_winner": "gov_official",
  "evergreen_markdown_frontmatter": {
    "target_bucket": "kb_vietnam_laws",
    "source_title": "Tổng hợp nghĩa vụ báo cáo BVMT định kỳ theo Luật 72/2020/QH14 và NĐ 08/2022/NĐ-CP",
    "doc_code": "TH_BVMT_ND08_2022",
    "standard_codes": ["Luật 72/2020/QH14", "NĐ 08/2022/NĐ-CP", "TT 02/2022/TT-BTNMT"],
    "legal_doc_no": "08/2022/NĐ-CP",
    "legal_domain": "environmental",
    "effective_status": "in_force",
    "effective_date": "2022-01-10",
    "keywords": ["báo cáo BVMT", "Nghị định 08/2022", "Luật 72/2020", "quan trắc định kỳ"],
    "summary": "Tổng hợp các quy định còn hiệu lực về đối tượng, biểu mẫu và thời hạn báo cáo công tác BVMT.",
    "provenance_urls": ["https://vbpl.vn/..."],
    "verified_at": "2026-12-07T03:05:00Z",
    "refresh_interval_days": 30,
    "content_sha256": "9f86d081..."
  },
  "sk18_full_scan_passed": true,
  "rag_eval_delta": { "hit3_delta": 0.015, "mrr5_delta": 0.012 }
}
```

#### D. Ma trận Xử lý Lỗi R2 (Fail-Closed)

| Mã lỗi / Tình huống | Điều kiện kích hoạt | Hành động hệ thống (Fail-Closed) | Ghi nhận & Thông báo |
| :--- | :--- | :--- | :--- |
| **`DiscoveryUnavailable`** | Thiếu search API key, hết quota, hoặc SearXNG không phản hồi | Hạ cấp an toàn về chế độ nhập tay `seed_urls` vào `web_source_approval_queue`; **cấm** scrape SERP | Ghi trace `web_research` (`degraded`) + cảnh báo Tầng 3 |
| **`SSRFBlocked` / `DNSRebindBlocked`** | IP literal hoặc IP sau `dns.lookup`/`getaddrinfo` (kể cả sau redirect hop) không phải `is_global` | Hủy request ngay tại tầng socket/fetch, đóng stream | Ghi `web_crawl_registry` (`blocked_ssrf`) + log an toàn |
| **`RobotsDisallowed`** | `robots.txt` cấm path, timeout, `401/403` hoặc `>=500` khi đọc `robots.txt` | Từ chối toàn bộ URL thuộc tiền tố/domain đó | Tăng `stats.skippedRobots`, báo Tầng 1 |
| **`AccessRestrictedError` (`401/403/407/451`)** | Server trả mã HTTP `401`, `403`, `407` hoặc `451` | **Dừng ngay lập tức**, không retry, không đổi header/proxy | Ghi `status = 'restricted_stopped'`, `last_http_status`, gửi cảnh báo Tầng 3 |
| **`RateLimited` (`429/503`)** | Server trả `429` hoặc `503` | Tôn trọng header `Retry-After` (RFC 9110) + lùi thời gian qua `PerDomainThrottler`; quá ngưỡng `CloseSpider` (15 lỗi) thì dừng | Giảm `target_concurrency` của domain |
| **`GzipBomb` / `XXEBlocked`** | Kích thước giải nén `> 10 MB`, `> 32 MB` active stream hoặc XML chứa `<!DOCTYPE` / `<!ENTITY` | Hủy stream ngay (`readResponseBytesWithLimit`), không phân tích XML | Tăng `stats.skippedSizeLimit` / `stats.errors` |
| **`SK18InjectionHit`** | Bất kỳ cửa sổ trượt nào trong `120,000` chars khớp regex Injection / Secret / PII / Poisoning | Cách ly (`quarantine`), **không** đưa vào Giai đoạn 5 hay `knowledge_staging_buffer` | Ghi `blocked_policy` + mã vi phạm `violation_codes` |
| **`SynthesisConflictOrFailure`** | Nguồn thứ cấp mâu thuẫn `.gov.vn`, văn bản hết hiệu lực không rõ bản thay thế, hoặc LLM vòng tổng hợp lỗi một phần | **Fail-closed abort**: hủy bundle tổng hợp, giữ nguyên tri thức cũ trong DB, gắn cờ review cho Tầng 1 / con người | Không ghi `knowledge_staging_buffer`; ghi trace lỗi |
| **`OllamaTimeout`** | `bge-m3` hoặc `qwen2.5:7b` timeout / OOM trên 16 GB RAM | Kích hoạt Adaptive Embed (`16->8->4->2->1`); nếu vẫn lỗi và rơi về `hash_fallback` thì `non-destructive vector guard` chặn ghi đè | Tạm hoãn nạp RAG, giữ ở Staging |
| **`RAGEvalRegression`** | `evals/rag_eval.py` sau nạp `>= 20` chunks cho thấy `Hit@3` hoặc `MRR@5` giảm `> 2%` | Chặn xác nhận nâng cấp bộ chunk mới, đánh dấu cần Tầng 1 kiểm tra lại chunking/metadata | Báo động `CRITICAL` cho Trưởng phòng QA & Tầng 3 |

---

## Phần 3 (R3): Kiến trúc Vận hành Thực tế 3 Tầng Chức năng Chính & Ngân sách Tài nguyên

### 3.1. Ánh xạ từ mô hình Hub-and-Spoke 4 vai trò hiện có sang Kiến trúc 3 Tầng

Trong kiến trúc mới, lõi điều phối đồ thị [`ISOAgentOrchestrator`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/graphs/main_workflow.py) giữ vai trò xương sống luân chuyển gói tin giữa 3 tầng trách nhiệm rạch ròi: **Tầng 1 (Thủ thư)** giữ độc quyền kho tri thức; **Tầng 2 (Lớp Chuyên gia & Trưởng phòng QA)** soạn thảo theo khung hồ sơ và kiểm duyệt 2 cấp; **Tầng 3 (Thư ký)** tổng hợp telemetry, vận hành KPI và xuất báo cáo định kỳ.

```mermaid
flowchart LR
    subgraph T1["Tầng 1: Thủ thư (Librarian Layer)"]
        L1["Deep Research R2\n& Web Staging Bridge"]
        L2["Drive Router & Ingestion\nSK-04, SK-12, SK-13, SK-14"]
        L3[("7 Kho RAG + FTS5\n+ LTM + Staging")]
        L1 --> L2 --> L3
    end

    subgraph T2["Tầng 2: Lớp Chuyên gia + Trưởng phòng QA"]
        E1["Chuyên gia Ngang\nSK-01 Intake, SK-03 Boss/HLS\nSK-09 Formatter, SK-11 Chat, SK-16 Python"]
        E2["4 Chuyên gia Dọc\nSK-05 ISO | SK-06 NSCL\nSK-07 Pháp chế | SK-08 Đào tạo"]
        QA["Trưởng phòng QA\nSK-10 Critic | SK-17 Coherence\nSK-18 Governor | SK-15, SK-19, SK-20"]
        E1 --> E2 --> QA
        QA -- "Fail Blocking Gate\n(Tối đa 3 vòng -> Escalate)" --> E2
    end

    subgraph T3["Tầng 3: Thư ký (Secretary / Operations Reporter)"]
        S1["Thu thập Traces JSONL + SQLite\n+ rag_eval + token_status"]
        S2["Xuất Báo cáo & Biểu đồ\nops_report.md | .json | .csv\nTab 3 SPA + Telegram"]
        S1 --> S2
    end

    T1 -- "KnowledgePacket\n(Read-Only)" --> T2
    T2 -- "KnowledgeQuery\n(Yêu cầu tra cứu)" --> T1
    T1 -- "Crawl & RAG Metrics" --> T3
    T2 -- "QA, Trace & Proposal Metrics" --> T3
    T3 -- "Cảnh báo kho mỏng\n& Backlog P0/P1/P2" --> T1
```

#### Bảng ánh xạ đầy đủ 16/16 Agent Modules (`src/agents/*.py`) & 4 Spoke Roles

| STT | Tệp hiện có (`src/agents/`) | Vai trò hiện tại (Hub-and-Spoke) | Ánh xạ Kiến trúc 3 Tầng | Quyền đọc / ghi kho tri thức |
| :-: | :--- | :--- | :--- | :--- |
| 1 | [`drive_router_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/drive_router_agent.py) (`SK-04`) | Nhánh định tuyến mẫu Drive | **Tầng 1 — Thủ thư** | Đọc Drive Tree, cấp phát template cho Tầng 2 |
| 2 | [`drive_markdown_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/drive_markdown_agent.py) (`SK-13`) | Chuyển đổi tài liệu sang Markdown | **Tầng 1 — Thủ thư** | Chuẩn hóa NFC, ghi staging/RAG qua Tầng 1 |
| 3 | [`llm_modality_router_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/llm_modality_router_agent.py) (`SK-14`) | Phân luồng OCR / PDF scan | **Tầng 1 — Thủ thư** | Xuất text sạch vào pipeline nạp Tầng 1 |
| 4 | [`intake_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/intake_agent.py) (`SK-01`) | Node khởi đầu tiếp nhận hồ sơ | **Tầng 2 — Chuyên gia Ngang** | Chuẩn hóa `CompanyProfile` & `OrgTree` |
| 5 | [`boss_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/boss_agent.py) (`SK-03`) | **Hub** lập Master Plan & HITL #1 | **Lõi Điều phối + Tầng 2 (Chuyên gia Ngang HLS)** | Gắn khung `field_applicability.yaml`, khử trùng lặp HLS |
| 6 | [`sub_agent_runner.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/sub_agent_runner.py) (`SK-02`) | Nghiên cứu mẫu/tài liệu song song | **Tầng 2 — Hỗ trợ Nghiên cứu Ngang** | Chỉ gửi `KnowledgeQuery` tới Tầng 1 (không tự ghi RAG) |
| 7 | [`specialist_agents.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/specialist_agents.py) (`SK-05..08`) | **4 Spokes** (`SPECIALIST_SKILL_MAP`) | **Tầng 2 — 4 Chuyên gia Dọc** | Nhận `KnowledgePacket` từ Tầng 1 để soạn/giải đáp |
| 8 | [`formatter_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/formatter_agent.py) (`SK-09`) | Chuẩn hóa DOCX TCVN 6909 | **Tầng 2 — Chuyên gia Ngang (Trình bày)** | Đọc `template_slot_maps`, xuất `.docx` sạch |
| 9 | [`chat_memory_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/chat_memory_agent.py) (`SK-11`) | Nhánh hội thoại 13 chat tools | **Tầng 2 — Trợ lý Hội thoại Ngang** | Truy vấn Tầng 1; gọi chuyên gia Dọc & `SK-16` |
| 10 | [`qa_critic_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/qa_critic_agent.py) (`SK-10`) | Node kiểm duyệt 3 tầng + Semantic | **Tầng 2 — Trưởng phòng QA** | Cổng chặn XML, leakage, consistency, trích dẫn bịa |
| 11 | [`coherence_reviewer_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/coherence_reviewer_agent.py) (`SK-17`) | Kiểm tra đồng bộ toàn hệ thống | **Tầng 2 — Trưởng phòng QA** | Cổng kiểm định RAG Eval & liên kết kỹ năng |
| 12 | [`learning_governor_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/learning_governor_agent.py) (`SK-18`) | Kiểm duyệt tự học & an toàn | **Tầng 2 — Trưởng phòng QA** | Cổng chặn Injection, Secret/PII, SHA-256 Frontmatter |
| 13 | [`skill_reflector.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/skill_reflector.py) (`SK-15`) | Phản tư cụm lỗi | **Tầng 2 — Trưởng phòng QA** | Tạo đề xuất vá kỹ năng `skill_patch` (Non-Blocking) |
| 14 | [`skill_evolution_engine.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/skill_evolution_engine.py) (`SK-15`) | Scorecard & Shadow A/B | **Tầng 2 — Trưởng phòng QA** | Đánh giá `skill_metrics_snapshots` & Edit-Delta |
| 15 | [`python_tool_optimizer_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/python_tool_optimizer_agent.py) (`SK-19`) | Challenger/Champion tool Python | **Tầng 2 — Trưởng phòng QA** | Benchmark & rollback công cụ `python_tool_vault` |
| 16 | [`code_advisor_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/code_advisor_agent.py) (`SK-20`) | Cố vấn sức khỏe mã nguồn (read-only) | **Tầng 2 — Trưởng phòng QA** | Sinh `code_improvement_proposals` cho Tầng 3 gom |
| *Mới* | `secretary_reporter_agent.py` *(đề xuất)* | *(Chưa có)* | **Tầng 3 — Thư ký** | Chỉ đọc traces/DB/eval; ghi `outputs/reports/` |

---

### 3.2. Tầng 1 — Thủ thư (`Librarian Layer`)

- **Thành phần cấu thành:** [`drive_router_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/drive_router_agent.py), [`drive_markdown_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/drive_markdown_agent.py), [`llm_modality_router_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/llm_modality_router_agent.py), [`ingestion.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/ingestion.py), [`rag_pipeline.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/rag_pipeline.py), [`staging_memory.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/staging_memory.py), [`web_staging_bridge.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/web_staging_bridge.py), [`persistent_store.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/persistent_store.py), [`memory.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/memory.py), [`session_compressor.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/session_compressor.py), [`drive_tree_tools.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/tools/drive_tree_tools.py), [`gdrive_mcp_server.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/protocols/gdrive_mcp_server.py).
- **Trách nhiệm cốt lõi:**
  1. **Quản trị Phân loại 7 Kho + Staging + LTM:** Phân tách 7 `bucket_id` trong [`knowledge_buckets.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/knowledge_buckets.yaml), vùng đệm `knowledge_staging_buffer`, và trí nhớ khách hàng (`client_long_term_memory`, `client_projects`).
  2. **Lập chỉ mục & Bảo toàn Vector:** Cưỡng chế Hybrid Index (`0.6` vector `ollama:bge-m3` + `0.4` BM25/FTS5), giữ nguyên `non-destructive vector guard` trong [`ingest_text_to_bucket`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/ingestion.py) (chặn ghi đè chunk ngữ nghĩa bằng `hash_fallback`), chuẩn hóa Unicode NFC, giới hạn `_BucketVectorSnapshot` tối đa `16` bucket trên RAM.
  3. **Độc quyền Ghi & Hợp đồng Cấp phát Tri thức:** Tầng 1 là **chủ sở hữu duy nhất** quyền ghi vào `rag_chunks`/`rag_chunks_fts`. Tầng 2 chỉ gửi `KnowledgeQuery` và nhận `KnowledgePacket` (chỉ đọc):

```json
{
  "query_id": "kq_0192",
  "requester_agent": "specialist_conformity",
  "buckets": ["kb_conformity_regulations", "kb_vietnam_laws"],
  "top_k": 5,
  "require_in_force": true,
  "packet_items": [
    {
      "chunk_id": "9a7c...",
      "bucket": "kb_vietnam_laws",
      "source_file": "TH_TT28_2012_TT_BKHCN.md",
      "doc_code": "TT_28_2012_TT_BKHCN",
      "effective_status": "amended",
      "provenance_url": "https://vbpl.vn/...",
      "confidence": 0.89,
      "content_excerpt": "..."
    }
  ]
}
```

---

### 3.3. Tầng 2 — Lớp Chuyên gia & Trưởng phòng QA (`Experts Layer + QA Director`)

1. **Nhóm Soạn thảo theo Khung Hồ sơ (`Profile-Driven Document & Record Drafter`):**
   - Hợp đồng đầu vào bắt buộc kết hợp **3 thành phần**: `CompanyProfile` ([`state.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/state.py)) + `9 document_types` trong [`configs/field_applicability.yaml`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/configs/field_applicability.yaml) (`decision`, `ims_manual`, `procedure_common`, `procedure_production`, `productivity_tool`, `conformity_dossier`, `training_material`, `training_attendance_and_record`, `internal_audit_pack`) + `template_slot_maps`.
   - Khi tạo tài liệu, [`boss_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/boss_agent.py) (`SK-03`) ánh xạ `required_fields`, `optional_fields` (cho phép placeholder chuẩn ví dụ `"Ngày .... tháng .... năm 20...."`) và `not_applicable_fields` (cấm bịa/điền thừa); sau đó [`formatter_agent.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/formatter_agent.py) (`SK-09`), [`docx_template_tailor.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/formatting/docx_template_tailor.py) và [`tcvn6909_docx_engine.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/formatting/tcvn6909_docx_engine.py) điền slot và định dạng A4/TCVN 6909:2001.
2. **Mạng lưới Chuyên gia Dọc & Ngang:**
   - **4 Chuyên gia Dọc (`SPECIALIST_SKILL_MAP` trong [`specialist_agents.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/agents/specialist_agents.py)):**
     - `specialist_iso` (`SK-05`): ISO 9001, 14001, 45001, 22000, 13485, 27001, 50001, IATF 16949, HACCP.
     - `specialist_productivity` (`SK-06`): 5S, Kaizen, Lean, KPI, OEE, FMEA, Six Sigma, AQL.
     - `specialist_conformity` (`SK-07`): TCVN, QCVN, phương thức đánh giá PT1–PT8, Luật/Nghị định/Thông tư VN.
     - `specialist_training` (`SK-08`): ISO 19011:2018, giáo trình đào tạo, ngân hàng câu hỏi, hồ sơ điểm danh/đánh giá nội bộ.
   - **5 Chuyên gia Ngang:** `intake_agent` (`SK-01`, tiếp nhận & cây tổ chức), `boss_agent` (`SK-03`, tích hợp IMS/HLS), `python_tool_vault` (`SK-16`, tính toán định lượng với 10 builtin tools), `formatter_agent` (`SK-09`, TCVN 6909), `chat_memory_agent` (`SK-11`, hội thoại 13 chat tools).
3. **Trưởng phòng QA (`QA Director` — Thẩm quyền Kiểm duyệt & Tự gia cố Độc lập):**
   Hợp nhất `SK-10`, `SK-17`, `SK-18`, `SK-15`, `SK-19`, `SK-20` với phân định 2 loại cổng rõ ràng:

| Phân loại Cổng | Tiêu chí Kiểm tra & Ký hiệu Nguồn | Cơ chế Xử lý |
| :--- | :--- | :--- |
| **Cổng Chặn Bắt Buộc (`Blocking Gates` — `CRITICAL`)** | 1. Rò rỉ template cũ (`check_template_leakage`) hoặc sai tên/MST/địa chỉ (`verify_company_consistency`).<br>2. Vi phạm XML/TCVN 6909 nặng (`audit_docx_xml_compliance`).<br>3. Bịa đặt trích dẫn pháp lý/tiêu chuẩn (`fabricated_citation_high_confidence == True` từ `run_semantic_compliance_check`).<br>4. Vi phạm an toàn `SK-18` (Prompt Injection, Secret/PII, sai `_frontmatter_sha256`, sửa `protected_skills_manual_only`, vi phạm Sandbox AST/`JobObject`).<br>5. Suy thoái `rag_eval` (`Hit@3` hoặc `MRR@5` giảm `> 2%`). | **FAIL → Trả về Chuyên gia sửa** kèm danh sách `QAIssue`. Giới hạn **tối đa 3 vòng**; vượt quá 3 vòng → **Escalate lên con người (HITL)**, cấm tự ý phát hành. |
| **Cổng Cảnh báo / Khuyến nghị (`Non-Blocking Gates` — `WARNING/INFO`)** | 1. Mục phụ còn trống nhưng có placeholder hợp lệ theo `field_applicability.yaml`.<br>2. Đề xuất `SK-15` (cụm lỗi `>= 2` hoặc DOCX Edit-Delta từ [`docx_edit_delta.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/formatting/docx_edit_delta.py)).<br>3. Challenger benchmark của `SK-19` và danh sách `code_improvement_proposals` của `SK-20`. | **Không chặn xuất bản hồ sơ.** Ghi nhận cảnh báo vào `QAReport` và đẩy đề xuất vào hàng đợi duyệt của người dùng / Tầng 3. |

---

### 3.4. Tầng 3 — Thư ký (`Secretary / Operations Reporter`)

- **Nguồn dữ liệu đầu vào:** [`outputs/traces/YYYY-MM-DD.jsonl`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/outputs/traces) (18 event types), `skill_metrics_snapshots`, `skill_failure_clusters`, `learning_audit_reports`, `python_tool_versions`, `tool_failure_events`, `web_crawl_registry`, `code_improvement_proposals`, `generated_documents`, và kết quả `evals/rag_eval.py`.
- **Bộ 6 Nhóm KPI chuẩn & Công thức:**
  1. **Chất lượng Tạo hồ sơ:** `first_pass_qa_rate = count(qa_round == 1 and passed) / count(docs_checked)` (mục tiêu `>= 85%`) & `avg_retry_count = sum(qa_rounds) / count(docs_checked)`.
  2. **Chất lượng Thực tế Sau bàn giao:** `edit_delta_severity` (tỷ lệ thay đổi từ `.docx` người dùng tải lên lại qua `docx_edit_delta.py`).
  3. **Hiệu năng & Chi phí LLM:** `p50_ms` / `p95_ms` theo agent/event; `total_tokens` & ước tính chi phí; tỷ lệ kích hoạt Circuit Breaker `429/503`.
     - **Quy tắc xử lý bản ghi thiếu / `0`-token (`token_status`):** Kiểm toán thực tế ghi nhận `153/167` trace cũ thiếu `total_tokens` và `14/167` có `total_tokens = 0`. Tầng 3 **bắt buộc** phân loại mỗi event vào 1 trong 4 nhãn: `measured` (`total_tokens > 0` từ Cloud API), `local_ollama_unmetered` (Ollama local chi phí 0 đồng), `non_llm_event` (`housekeeping`, `python_tool_run`, v.v.), và `legacy_missing`. **Tuyệt đối không** đưa `0`/thiếu vào mẫu số tính `avg_total_tokens` hay `cost_per_doc` của Cloud LLM, đồng thời hiển thị riêng `% token_telemetry_coverage`.
  4. **Sức khỏe Tri thức RAG:** Cân bằng 7 kho (`chunks` & `%` từng kho), tỷ lệ `ollama:bge-m3` vs `hash_fallback` (mục tiêu `0%`), `Hit@3` & `MRR@5`, tỷ lệ crawl thành công vs dừng tuân thủ (`401/403/407/451/robots`).
  5. **Tiến hóa & Công cụ:** `python_tool` pass rate, số tool `quarantined`, tỷ lệ duyệt `skill_patch`, backlog `code_improvement_proposals` phân mức `P0/P1/P2` (xử lý dứt điểm tồn đọng `112` đề xuất `open`).
  6. **Sức khỏe Hạ tầng:** `%` thời gian ở mức `green/yellow/red`, dung lượng giải phóng bởi `run_housekeeping()`, số lần watchdog restart.
- **Định dạng tệp xuất & Biểu đồ (giữ trần `< 120 MB` Vercel — không cài `matplotlib`/`plotly`):**
  1. `outputs/reports/ops_report_YYYY-MM-DD.md`: Báo cáo điều hành tiếng Việt NFC kèm biểu đồ Mermaid thuần (`xychart-beta` / `pie`, tuyệt đối không thẻ HTML).
  2. `outputs/reports/ops_report_YYYY-MM-DD.json`: Payload chuẩn máy để Web SPA tại [`public/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/public) vẽ biểu đồ SVG/Canvas nhẹ trực tiếp trên trình duyệt.
  3. `outputs/reports/ops_kpis_timeseries.csv`: Chuỗi thời gian mở bằng Excel hoặc nạp vào `python_tool_vault`.

```mermaid
pie title "Phan bo 1,684 Chunks across 7 Kho RAG (HEAD d97b092)"
    "kb_iso_standards (1665)" : 1665
    "6 kho con lai (19)" : 19
```

```mermaid
xychart-beta
    title "Minh hoa Ty le Dat QA Vong 1 theo Tuan (%)"
    x-axis ["W46", "W47", "W48", "W49"]
    y-axis "Ty le (%)" 0 --> 100
    bar [78, 82, 86, 89]
    line [85, 85, 85, 85]
```

- **Chính sách Lưu trữ & Xoay vòng `outputs/reports/` (`Retention Policy`):** Vì [`housekeeping.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/housekeeping.py) hiện mới có 7 tác vụ và chưa dọn `outputs/reports/`, bổ sung **tác vụ thứ 8** vào `run_housekeeping()`: giữ tệp `ops_report_YYYY-MM-DD.{md,json}` tối đa **`REPORT_RETENTION_DAYS = 90`** ngày (luôn giữ lại ít nhất `1` bản báo cáo tuần mới nhất), và cắt cuộn `ops_kpis_timeseries.csv` theo cửa sổ **`365` ngày** (lưu trữ/tách năm nếu vượt ngưỡng).
- **Lịch chạy & Giao diện:** Tích hợp vào [`ProactiveCronEngine`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/api/scheduler.py) (tạo digest sau chu kỳ `08:30` hoặc 23:55 hằng ngày) và mở endpoint đề xuất `GET /api/v1/observability/secretary-report` (kèm xuất tệp và tóm tắt Telegram).

---

### 3.5. Ngân sách RAM/VRAM & Quy trình Vận hành PowerShell 5.1 (~16 GB RAM, GTX 1650 4 GB VRAM)

| Thành phần Tiến trình | Cấu hình Kiểm soát | RAM (MB) | VRAM (MB) | Ghi chú Bảo vệ |
| :--- | :--- | :---: | :---: | :--- |
| **1. Windows 10/11 + Dịch vụ nền** | Hệ điều hành tiêu chuẩn | 4,200 | 300 | Mức nền thực tế trên laptop cá nhân |
| **2. Ollama Local** | `qwen2.5:7b` Q4 + `bge-m3`, `num_ctx=4096`, `keep_alive=15m`, `D:\OllamaModels` | 5,400 | 3,600 | Giới hạn 1 model LLM hoạt động tại một thời điểm |
| **3. FastAPI Backend** | `uvicorn api.main:app` (1 worker) + `ProactiveCronEngine` (pure `asyncio`) + `_BucketVectorSnapshot` cap 16 + SQLite WAL | 700 | 0 | `apscheduler>=3.10` không chạy ở runtime |
| **4. Sidecar `crawler-worker` (HTTP-first)** | Node `>=22.15`, `http_cheerio`/`sitemap`/`rss`/`json_api`/`csv_feed`, `max_active_response_mb=32` | 250 | 0 | Chế độ mặc định nhẹ |
| **5. Sidecar `crawler-worker` (`playwright`)** | `maxConcurrency <= 2`, chặn ảnh/CSS/font (`disable_resources: true`) | *900 (loại trừ)* | *0* | **MUTEX LOẠI TRỪ:** Không chạy cùng Ollama local (`qwen2.5:7b` / batch `bge-m3`) |
| **6. Python Tool Sandbox + Preview** | `JobObject` cap `384 MB`/process (`SANDBOX_PREFER_DOCKER=false`) + LibreOffice tuần tự 1 file | 600 | 0 | Chỉ chạy 1 tác vụ LibreOffice tại 1 thời điểm |
| **7. Trình duyệt / IDE / Telegram + Headroom** | Dự phòng chống paging/thrashing | 4,000 | 100 | Giữ trạng thái `HardwareProfile` ở `green/yellow` |
| **Tổng đỉnh (chế độ chuẩn HTTP-first + Ollama)** | Cộng mục `1 + 2 + 3 + 4 + 6 + 7` | **15,150 MB** (`<= 16,384 MB`) | **4,000 MB** | An toàn, không tràn swap |
| **Tổng đỉnh (chế độ `playwright`, tạm dừng Ollama)** | Cộng mục `1 + 3 + 5 + 6 + 7` | **10,400 MB** (`<= 16,384 MB`) | **400 MB** | Đảm bảo mutex trước khi spawn Chromium (dư ~5,984 MB bổ sung vào headroom) |

**Quy ước Vận hành PowerShell 5.1:**
- Không dùng toán tử `&&` hoặc `||`; luôn dùng dấu `;` kết hợp kiểm tra `$LASTEXITCODE` / `$?`.
- Ép chuẩn UTF-8 NFC ở đầu phiên: `$OutputEncoding = [Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)`.
- Quản lý vòng đời thống nhất qua [`ISO_ON.bat`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/ISO_ON.bat), [`ISO_OFF.bat`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/ISO_OFF.bat) và [`install_autostart_task.ps1`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/scripts/install_autostart_task.ps1) (`Stop-IsoAgentProcesses -IncludeOllama` sử dụng `taskkill /T /F` để tránh tiến trình Node/Python/Ollama mồ côi).

---

## Phần 4 (R4): Bảng Tự Kiểm Tuân thủ An toàn & Lộ trình Triển khai Đề xuất

### 4.1. Bảng Tự kiểm Tuân thủ R4

| Hạng mục Ràng buộc | Trạng thái Kiểm chứng | Bằng chứng trong Thiết kế |
| :--- | :---: | :--- |
| Không sửa mã nguồn / cấu hình repo, không `git push` | **Đạt** | Chỉ xuất báo cáo tại thư mục teamwork; 0 tệp thay đổi trong 4 repo |
| Không đọc / trích xuất `.env` hay `secrets/` | **Đạt** | Chỉ tham chiếu `configs/*.yaml` và `.env.example` |
| Cấm `pickle.loads()` | **Đạt** | Mọi checkpoint/cache dùng JSON ghi nguyên tử hoặc SQLite |
| Không vượt CAPTCHA/Turnstile, né bot/WAF, giả mạo TLS/fingerprint, xoay proxy | **Đạt** | Loại trừ hoàn toàn `impit-client`, `curl_cffi`, `patchright`, `camoufox`, `browserforge`, `_stealth.py`, `stealth_chrome.py`, `proxy_rotation.py`; `useFingerprints: false` |
| Fail-closed web fetch (`robots.txt`, allowlist, DNS-SSRF, dừng `401/403/407/451`) | **Đạt** | Cưỡng chế `redirect: 'manual'` từng hop + `dns.lookup`/`getaddrinfo` + `AccessRestrictedError` |
| Tiếng Việt Unicode NFC, không HTML trong Mermaid, `file:///` hợp lệ | **Đạt** | Đã kiểm chứng tự động toàn tệp |

### 4.2. Lộ trình Triển khai Đề xuất (4 Bước Tuần tự — Thực hiện ở phiên code riêng)

1. **Bước 1 — Khắc phục Bảo mật Web-Ingest & Cài đặt Sidecar:** Vá `redirect: 'manual'` + kiểm tra hop-by-hop + DNS-SSRF trong [`engine.ts`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/src/engine.ts), [`policy.ts`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/src/policy.ts) và [`web_staging_bridge.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/knowledge/web_staging_bridge.py); bỏ cắt `[:12000]` cho `SK-18` bằng quét trượt toàn văn; bổ sung `clip-path` & DOM sanitization trước Turndown trong [`extract.ts`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/services/crawler-worker/src/extract.ts); cài `node_modules` cục bộ cho `services/crawler-worker`.
2. **Bước 2 — Triển khai Tầng 3 Thư ký & Housekeeping Báo cáo:** Thêm `secretary_reporter_agent.py` (tính 6 nhóm KPI kèm `token_status`), API `/api/v1/observability/secretary-report`, widget SVG/Canvas trên [`public/`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/public), tác vụ thứ 8 dọn `outputs/reports/` (`90` ngày / CSV `365` ngày) trong [`housekeeping.py`](file:///C:/Users/hoang/.gemini/antigravity/scratch/iso-agent-platform/src/core/housekeeping.py), và phân loại dứt điểm `112` `code_improvement_proposals` `open`.
3. **Bước 3 — Triển khai Deep Research R2 & Bù đắp 6/7 Kho RAG Mỏng:** Tạo bảng `web_source_approval_queue`, mở rộng 4 cột `web_crawl_registry`, triển khai `DiscoveryStage` (API tìm kiếm hợp pháp) → `HumanApprovalGate` → `MultiRoundSynthesisStage` (3 vòng ra Evergreen Markdown) → làm mới định kỳ để nâng 6 kho mỏng (`19` chunks hiện tại) lên `>= 50` chunks/kho dưới cổng `rag_eval`.
4. **Bước 4 — Chuẩn hóa Ranh giới 3 Tầng & Mutex Tài nguyên:** Ràng buộc `KnowledgeQuery`/`KnowledgePacket` (chỉ Tầng 1 ghi `rag_chunks`), gắn rubric Blocking vs Non-Blocking của Trưởng phòng QA vào `field_applicability.yaml`, và kích hoạt khóa loại trừ `Playwright` vs `Ollama` theo `HardwareProfile`.
