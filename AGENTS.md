# AGENTS.md — Quy Ước Kỹ Thuật Cho AI Coding Agents (`iso-agent-platform` v0.3.0)

Tài liệu này là bản chỉ dẫn nhanh giúp mọi AI Coding Agent (Antigravity, Claude Code, Cursor, Codex, Copilot) làm việc chính xác và an toàn trên `iso-agent-platform`. Để xem danh mục đầy đủ tham số công cụ, 83 REST endpoints & quy trình vận hành, đọc thêm [`docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md) và [`docs/ISO_AGENT_OPERATIONAL_DESIGN_REPORT.md`](docs/ISO_AGENT_OPERATIONAL_DESIGN_REPORT.md).

## 1. Tổng Quan Kiến Trúc (6 Lớp — Blueprint v3.0 Hybrid)
- **Lớp 1 — Clients & Gateways:** `public/` (Web SPA 5 tab chính gồm **Tab 5 Tư vấn & Bán hàng Sales** `sales_console.js`, modal đăng nhập `username+password` & phân quyền động RBAC Web↔Telegram, **HITL #3 Biểu mẫu vận hành**, ngăn kéo **`Live Agents` Topology** `live_topology.js`/`css`, kèm **Tab 3 Diff & Governance Studio**, giám sát Sales/12 Golden Evals & bảng quản trị tài khoản `#adminUsersCard` chỉ dành cho Admin), `api/gateways/` (`base_gateway.py`, `telegram_adapter.py`, `telegram_ui.py`, `telegram_actions.py`, `telegram_sales.py` — Telegram pure-`httpx` Long Polling, Fail-Closed Allowlist + phân vai `GATEWAY_ADMIN_USER_IDS` vs Member cô lập theo `owner_id`, per-`chat_id` lock, offset lưu bền `gateway_kv_state`, thẻ HTML đóng khung tương tác, chọn từng đợt hồ sơ Công ty/Thời gian/Hệ thống, xuất `.docx`/`.xlsx`/`.zip`, duyệt HITL #1/#3 & duyệt chiết khấu Sales, giám sát Nghiên cứu & đề xuất Next-Step với nút inline HMAC-SHA256 `≤ 64 bytes`, lệnh `/menu`, `/projects`, `/forms`, `/sales`, `/hs`, `/quote`, `/crm`, `/research`, `/stats`, `/memory`, `/import`, `/digest`, Voice-to-Action), `ui/app.py` (Streamlit cục bộ tùy chọn).
- **Lớp 2 — Multi-Agent Orchestration:** `src/graphs/main_workflow.py` (LangGraph `StateGraph`, HITL #1/#2, `_route_start` bỏ qua `intake -> boss` khi HITL #1 đã duyệt, `execute_single_document` tự lưu `client_projects`), `src/agents/` (**19 module agent** ánh xạ 3 tầng qua `src/core/tier_architecture.py`: `intake_agent`, `drive_router_agent`, `boss_agent`, `sub_agent_runner` + **Corrective RAG `≤ 3` vòng**, `specialist_agents`, `formatter_agent`, `qa_critic_agent` + **Semantic Compliance Critic & rubric 2 cấp**, `chat_memory_agent` với **22 chat tools** *(gồm 2 tool SQL Multi-CTE Pháp lý, 5 Sales Tools có RBAC, vẽ biểu đồ PNG & xuất `.docx` trực tiếp)*, `drive_markdown_agent`, `llm_modality_router_agent`, `skill_reflector` (`SK-15` v2), `skill_evolution_engine`, `coherence_reviewer_agent` `SK-17`, `learning_governor_agent` `SK-18`, `python_tool_optimizer_agent` `SK-19`, `code_advisor_agent` `SK-20` chỉ đọc, `secretary_reporter_agent` Tầng 3 Thư ký, `form_builder_agent` trích xuất biểu mẫu HITL #3 từ `DocumentAST`/`.docx` Clone, `intent_dispatcher_agent` `SK-25` điều phối đầu vào & khoanh vùng 3 lớp), `src/formatting/operational_form_renderer.py`.
- **Lớp 3 — Hybrid LLM Router & 25 Skills (`v1.0.0`):** `src/core/llm_router.py` (Cloud Gemini `gemini-2.5-flash` / `gemini-4-hydrogen` + auto-fallback & **Circuit Breaker `429/503` `180s`** + chuẩn hóa alias `4.0 -> 4` + Local Ollama/llama-server + **Adaptive sub-batch embed `16→8→4→2→1`** + Native Tool-Calling `≤ 4` vòng + `token_budget_scope` per-run & monotonic `usage_snapshot/delta` + **Resilient OCR PDF scan** retry backoff & chia đôi lô `8→4→2→1` + gỡ fence ```` ```markdown ```` + `last_ocr_report`), `src/core/hardware_profiler.py` (`green/yellow/red/cloud_managed`), `skills/01..20-*.md` (`version`/`eval_suite_ref` + Progressive Disclosure + khóa SHA-256 YAML Frontmatter + **rollback 1 chạm** từ `skills/_history/`).
- **Lớp 4 — 7 Kho RAG & Trí Nhớ Bền Vững:** `src/knowledge/db_adapter.py` (`DualDatabaseAdapter`: SQLite WAL cached + PostgreSQL Pooler — 24 bảng chính + 2 FTS5 = 26 bảng, gồm `platform_users` RBAC & `operational_forms` cho HITL #3, cô lập dữ liệu theo `owner_id`), `ingestion.py` (`filter_noisy_rag_chunks` + non-destructive vector guard + **không khóa `drive_sync_registry` khi OCR thiếu trang/hash_fallback**), `rag_pipeline.py` (SQLite FTS5 `remove_diacritics 2` + Hybrid Vector/RRF + **RAM bucket snapshot cache 2-tier fast-tag & query-embedding LRU cache** + Standard/Clause/Year Boost), `persistent_store.py` (chế độ `direct_long_term` mặc định + nén nền khử mâu thuẫn + FTS5 cô lập `client_key`), `staging_memory.py` (auto gắn **Shadow A/B score**, duyệt tay `rag_fact` / `skill_patch` / `skill_compaction` / `tool_upgrade`), `learning_store.py` (`template_slot_maps`, `learning_audit_reports`, `skill_metrics_snapshots`, `skill_failure_clusters`, `code_improvement_proposals`), `web_staging_bridge.py` (`web_crawl_registry` + fail-closed allowlist `configs/authorized_web_sources.yaml` + SSRF guard cho sidecar `services/crawler-worker/`).
- **Lớp 5 — FastAPI & Giao Thức:** `api/main.py` (83 routes + middleware RBAC `Admin` vs `Member` & cô lập theo `owner_id`), `api/auth_routes.py` (`/api/v1/auth/{status,login,me,logout,change-password}` & `/api/v1/admin/users` CRUD), `api/sales_routes.py` (`/api/v1/sales/*` & `/api/v1/webhooks/lead` fail-closed), `src/protocols/a2a_server.py` (`/.well-known/agent.json`), `src/protocols/mcp_client.py` (Google Drive API v3 Tree-First 3 Trụ cột).
- **Lớp 6 — Guardrails, Sandbox, Vault, Telemetry & Evals:** `src/core/user_auth.py` *(RBAC, PBKDF2-SHA256, `platform_users`, session token HMAC & Fail-Closed allowlist route cho `member`)*, `src/core/guardrails.py`, `src/core/live_graph_bus.py` *(SSE Live Topology Bus thread-safe `emit_sync`)*, `src/tools/sandbox_executor.py` (`SK-16`: Docker Hardened / AST Subprocess, chặn `ast.Pow` mũ `> 10.000`, nhân lặp `> 1.000.000`, Windows JobObject / Linux `RLIMIT_AS` memory cap), `src/tools/python_tool_vault.py` (**Python Tool Vault v2**: `10` builtin ISO tools + `python_tool_versions` + `tool_failure_events` ẩn PII + `benchmark_code` + `promote`/`rollback` 1 chạm + `call_tool` + auto-quarantine sau 3 lỗi), `src/agents/python_tool_optimizer_agent.py` (**`SK-19` Python Optimizer & Auto-Repair**: trần `≤ 2` lượt/tool/ngày), `src/agents/skill_evolution_engine.py` (**Eval-Gated Skill Evolution**: gom cụm lỗi `>= 2` Jaccard bigram, **Shadow A/B Replay** 21 ca `evals/skill_shadow_cases.yaml`, kiểm tra mâu thuẫn, **Skill Compaction** `>= 4` patch / `> 150` dòng, **Scorecard per-task & per-round** định kỳ `08:30`), `src/agents/code_advisor_agent.py` (**`SK-20` Read-Only Core Code Advisor**: 4 bộ phân tích tất định stdlib, `0` ghi tệp mã nguồn, chặn đọc `.env`, chống trùng theo `fingerprint`), `src/agents/learning_governor_agent.py` (**`SK-18` Learning Governor Gatekeeper**: bảo vệ `manual_only` `SK-10/15/17/18/19/20`), `src/formatting/docx_edit_delta.py`, `src/core/telemetry.py` (**20 loại sự kiện JSONL Telemetry v2** + Langfuse OTLP/HTTP `gen_ai.usage.*`), `src/core/housekeeping.py` (**Housekeeping tự động 8 tác vụ gồm dọn `outputs/reports/` + catch-up cron khi bật máy trễ**), `evals/test_suite.py`, `evals/golden_qa.yaml` (30 câu), `evals/rag_eval.py`.

## 2. Phân Tầng Kho Tri Thức 2 Lớp (`configs/knowledge_buckets.yaml` — 9 `bucket_id` active + HS-code chung)
- **Kiến thức Tổng quát (Dùng chung — `tier: general`, `required_permission: null`):**
  1. `kb_vietnam_laws` — Luật, Nghị định (`NĐ-CP`), Thông tư (`TT-...`) Việt Nam *(kết hợp bảng `legal_documents` Multi-CTE)*
  2. `kb_iso_standards` — Tiêu chuẩn ISO / HACCP gốc & hướng dẫn điều khoản
  3. `kb_conformity_regulations` — Hợp chuẩn (TCVN), Hợp quy (QCVN), PT1–PT8, CR/CS
  4. `kb_productivity_tools` — 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools
  5. `kb_training_audit` — Đào tạo nhận thức, đánh giá nội bộ ISO 19011, checklist
  6. `kb_org_products` — Thông tin sản phẩm, dịch vụ & năng lực tổ chức (`knowledge_base/08_org_products/`)
  - *Danh mục dùng chung không nằm trong `rag_chunks`:* `sales_hs_catalog_fts` (Mã HS-code, `2.424` đoạn) + tool `search_sales_hs_catalog`.
- **Kiến thức Nghiệp vụ (`tier: domain`, lọc động RBAC theo quyền):**
  7. `kb_doc_control_and_ims` *(Chuyên gia — `can_use_delivery`)* — Tích hợp IMS / HLS (Annex SL), mã hiệu & kiểm soát tài liệu
  8. `kb_formatting_tcvn6909` *(Chuyên gia — `can_use_delivery`)* — Chuẩn trình bày & bộ mã tiếng Việt TCVN 6909:2001
  9. `kb_sales_playbook` *(Sales — `can_use_sales`)* — Bộ biểu mẫu hợp đồng, báo giá, Pitch Deck, gói SP & phương pháp luận triển khai (`knowledge_base/09_sales_playbook/`)
  - *Marketing (`status: planned`):* slot dự kiến, chưa kích hoạt.

## 3. Lệnh Chạy & Kiểm Thử Chuẩn (Windows PowerShell / Linux)
```powershell
# Kiểm tra cú pháp & chạy toàn bộ bộ kiểm thử (cô lập DB tạm & OUTPUT_DIR tạm, LANGFUSE_ENABLED=false)
uv run python -m compileall -q src api scripts evals
uv run --extra dev pytest -v

# Chạy RAG Evaluation Harness trên DB thật (chỉ đọc) hoặc cổng CI seeded
uv run python evals/rag_eval.py
uv run python evals/rag_eval.py --save-baseline outputs/rag_baseline.json
$env:ISO_AGENT_DRY_RUN='true'; uv run python evals/rag_eval.py --seed-db --min-gate-acc 0.90 --min-routing-acc 0.85 --min-hit5 0.85

# Kiểm toán đồng nhất SK-17 (read-only trên RAG & skills/*.md) & cổng CI seeded
uv run python scripts/run_coherence_review.py
$env:ISO_AGENT_DRY_RUN='true'; uv run python scripts/run_coherence_review.py --seed-db --skip-rag-eval --no-trace --min-score 85 --fail-on-high

# Kiểm duyệt tự học SK-18 (Learning Governor Gatekeeper — mặc định không tự sửa skills/*.md)
uv run python scripts/run_learning_governor.py --trigger cli --no-auto-reject
uv run python scripts/run_learning_governor.py --trigger cli --json

# Xem thống kê & nạp tài liệu Markdown / DOCX / Google Docs đã chuẩn hóa
uv run python scripts/import_curated_kb.py --stats
uv run python scripts/import_curated_kb.py "<file_hoac_link_gdoc>" --dry-run
uv run python scripts/import_curated_kb.py "<file_hoac_link_gdoc>" --save-copy

# Đồng nhất vector embedding (tự bật/tắt Ollama tạm) & dọn nhiễu tùy chọn
uv run python scripts/reindex_embeddings.py --dry-run
uv run python scripts/reindex_embeddings.py --provider ollama --only-mismatched --auto-start-ollama --backup

# Khởi chạy Local Server + Ollama + Telegram + Cloudflare Tunnel
.\scripts\start_local_tunnel.ps1
```

## 4. Ràng Buộc Bắt Buộc & Vùng Cấm (Non-Negotiable Rules)
- **KHÔNG BAO GIỜ** đọc/in/commit bí mật (`.env`, `secrets/*.json`, `TELEGRAM_BOT_TOKEN`, `GEMINI_API_KEY`, `GATEWAY_HMAC_SECRET`, `LANGFUSE_SECRET_KEY`). CI tự quét regex credential trên toàn bộ file tracked.
- **KHÔNG BAO GIỜ** chạy `ingest_all_knowledge_buckets(clear_existing=True)` hay `DELETE FROM rag_chunks` trên `data/iso_agent.db` thật nếu người dùng chưa yêu cầu rõ ràng.
- **KHÔNG** chạy `git push` trừ khi người dùng chủ động yêu cầu.
- **Giữ lõi dependency gọn (`< 120 MB`):** Không thêm `numpy`, `torch`, `pandas`, `playwright`, hay SDK Langfuse vào `[project.dependencies]` trong `pyproject.toml` (Vercel Serverless limit). Telemetry Langfuse dùng `httpx` OTLP/HTTP thuần.
- **SQL tương thích kép:** Mọi truy vấn DB phải đi qua `DualDatabaseAdapter` và dùng placeholder `?` (tự chuyển sang `%s` trên PostgreSQL). Không gọi `sqlite3.connect()` thô trong `src/`.
- **Chuẩn tiếng Việt TCVN 6909:2001 (Unicode NFC):** Mọi văn bản đầu ra và tài liệu nạp RAG phải qua `normalize_tcvn6909()`.
- **Biên an toàn tự tiến hóa:** Tool Python mới trong `python_tool_vault` chỉ tự kích hoạt `verified` sau **100% AST Whitelist + 100% unit test pass**; mọi bản vá tự động cho `skills/*.md` phải đi qua cổng kiểm duyệt **`SK-18` (`learning_governor_agent`, `allow_auto_apply_low_risk=False` mặc định, không bao giờ tự sửa `SK-10`/`SK-15`/`SK-17`/`SK-18`)** và hàng chờ **duyệt tay thầm lặng** qua `knowledge_staging_buffer` + `apply_skill_patch_safely()` (backup `skills/_history/` + khóa SHA-256 YAML Frontmatter).
- **Đồng bộ `SK-11` & số lượng Skills:** Khi thêm/đổi chat tool trong `chat_memory_agent._build_chat_tools()`, phải cập nhật đồng bộ `allowed_tools` trong `skills/11-conversational-memory-assistant.md` (CI `SK-17` sẽ bắt lệch ngay). Khi thêm Skill mới, cập nhật kiểm định số lượng skill trong `evals/test_suite.py` và `public/index.html`.
- **Quản lý phiên bản duy nhất:** Sửa `__version__` trong `src/__init__.py` (và đồng bộ `pyproject.toml`).
- **Tài liệu bổ sung:** [`docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md`](docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md) • [`docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md`](docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md).
