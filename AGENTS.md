# AGENTS.md — Quy Ước Kỹ Thuật Cho AI Coding Agents (`iso-agent-platform`)

Tài liệu này là bản chỉ dẫn ngắn gọn giúp mọi AI Coding Agent (Antigravity, Claude Code, Cursor, Codex, Copilot) làm việc chính xác và an toàn trên kho mã nguồn `iso-agent-platform`.

## 1. Tổng Quan Kiến Trúc (6 Lớp — Blueprint v3.0 Hybrid)
- **Lớp 1 — Clients & Gateways:** `public/` (Web SPA chính), `api/gateways/` (Telegram pure-`httpx` Long Polling, Fail-Closed Allowlist, HMAC-SHA256 callbacks `<= 64 bytes`), `ui/app.py` (Streamlit cục bộ tùy chọn).
- **Lớp 2 — Multi-Agent Orchestration:** `src/graphs/main_workflow.py` (LangGraph `StateGraph`, HITL #1/#2, bỏ qua `intake->boss` khi HITL #1 đã duyệt), `src/agents/` (12 module agent gồm `boss_agent`, `specialist_agents`, `qa_critic_agent` + Semantic Compliance Critic, `sub_agent_runner` + Corrective RAG `<= 3` vòng, `chat_memory_agent` với 11 chat tools, `llm_modality_router_agent`, `skill_reflector`, `coherence_reviewer_agent` `SK-17`...).
- **Lớp 3 — Hybrid LLM Router & 17 Skills:** `src/core/llm_router.py` (Cloud Gemini `gemini-4-hydrogen` + auto-fallback `gemini-2.5-flash` + alias `4.0 -> 4` + Local Ollama/llama-server + Native Tool-Calling `<= 4` vòng + `token_budget_scope` per-run & daily rolling reset), `src/core/hardware_profiler.py` (`green/yellow/red/cloud_managed`), `skills/01..17-*.md` (Progressive Disclosure + khóa SHA-256 YAML Frontmatter).
- **Lớp 4 — 7 Kho RAG & Trí Nhớ Bền Vững:** `src/knowledge/db_adapter.py` (`DualDatabaseAdapter`: SQLite WAL + PostgreSQL), `rag_pipeline.py` (SQLite FTS5 `remove_diacritics 2` không dấu + Hybrid Vector/RRF + Standard-Code Boost), `persistent_store.py` (trí nhớ dài hạn `direct_long_term` mặc định + FTS5 cô lập `client_key`), `staging_memory.py` (duyệt tay thầm lặng cho `skill_patch`).
- **Lớp 5 — FastAPI & Giao Thức:** `api/main.py`, `src/protocols/a2a_server.py` (`/.well-known/agent.json`), `src/protocols/mcp_client.py` (Google Drive Tree-First 3 Trụ cột).
- **Lớp 6 — Guardrails, Sandbox, Telemetry & Evals:** `src/core/guardrails.py`, `src/tools/sandbox_executor.py` (`SK-16`: Docker Hardened / AST Subprocess), `src/tools/python_tool_vault.py` (Self-Growing Python Tool Vault + `call_tool` Python-gọi-Python + auto-quarantine), `src/core/telemetry.py` (JSONL trace tại `outputs/traces/`), `evals/test_suite.py`, `evals/rag_eval.py`.

## 2. 7 `bucket_id` Hợp Lệ (Dùng Chính Xác)
1. `kb_iso_standards` — Tiêu chuẩn ISO / HACCP gốc & hướng dẫn điều khoản
2. `kb_productivity_tools` — 5S, Kaizen, Lean, KPI, MFCA, TPM, Six Sigma, 7 QC Tools
3. `kb_conformity_regulations` — Hợp chuẩn (TCVN), Hợp quy (QCVN), PT1–PT8, CR/CS
4. `kb_training_audit` — Đào tạo nhận thức, đánh giá nội bộ ISO 19011, checklist
5. `kb_doc_control_and_ims` — Tích hợp IMS / HLS (Annex SL), mã hiệu & kiểm soát tài liệu
6. `kb_formatting_tcvn6909` — Chuẩn trình bày & bộ mã tiếng Việt TCVN 6909:2001
7. `kb_vietnam_laws` — Luật, Nghị định (`NĐ-CP`), Thông tư (`TT-...`) Việt Nam

## 3. Lệnh Chạy & Kiểm Thử Chuẩn (Windows PowerShell / Linux)
```powershell
# Chạy toàn bộ bộ kiểm thử (đã cô lập DB tạm, KHÔNG đụng data/iso_agent.db thật)
uv run --extra dev pytest -v

# Chạy RAG Evaluation Harness trên DB thật (chỉ đọc) hoặc DB seed sạch
uv run python evals/rag_eval.py
uv run python evals/rag_eval.py --seed-db

# Xem thống kê & nạp tài liệu Markdown / DOCX / Google Docs đã chuẩn hóa
uv run python scripts/import_curated_kb.py --stats
uv run python scripts/import_curated_kb.py "<file_hoac_link_gdoc>" --dry-run
uv run python scripts/import_curated_kb.py "<file_hoac_link_gdoc>" --save-copy

# Kiểm tra / đồng nhất vector embedding (hỗ trợ --backup & --dry-run)
uv run python scripts/reindex_embeddings.py --dry-run

# Chạy System Coherence & Harmony Reviewer (SK-17 — read-only trên RAG & skills/*.md)
uv run python scripts/run_coherence_review.py

# Khởi chạy Local Server + Ollama + Cloudflare Tunnel
.\scripts\start_local_tunnel.ps1
```

## 4. Ràng Buộc Bắt Buộc & Vùng Cấm (Non-Negotiable Rules)
- **KHÔNG BAO GIỜ** đọc/in/commit bí mật (`.env`, `secrets/*.json`, `TELEGRAM_BOT_TOKEN`, `GEMINI_API_KEY`, `GATEWAY_HMAC_SECRET`).
- **KHÔNG BAO GIỜ** chạy `ingest_all_knowledge_buckets(clear_existing=True)` hay `DELETE FROM rag_chunks` trên `data/iso_agent.db` thật nếu người dùng chưa yêu cầu rõ ràng.
- **KHÔNG** đẩy git (`git push`) trừ khi người dùng chủ động yêu cầu.
- **Giữ lõi dependency gọn (`< 120 MB`):** Không thêm `numpy`, `torch`, `pandas`, `playwright` vào `[project.dependencies]` trong `pyproject.toml` (để tương thích Vercel Serverless limit).
- **SQL tương thích kép:** Mọi truy vấn DB phải đi qua `DualDatabaseAdapter` và dùng placeholder `?` (tự chuyển thành `%s` trên PostgreSQL). Không gọi `sqlite3.connect()` thô trong `src/`.
- **Chuẩn tiếng Việt TCVN 6909:2001 (Unicode NFC):** Mọi văn bản đầu ra và tài liệu nạp RAG phải qua `normalize_tcvn6909()`.
- **Khóa bảo mật Skills (`skills/*.md`):** Mọi bản vá tự động phải qua `apply_skill_patch_safely()` (backup vào `skills/_history/` + giữ nguyên SHA-256 YAML Frontmatter).
- **Quản lý phiên bản duy nhất:** Sửa `__version__` trong `src/__init__.py` (và đồng bộ `pyproject.toml`).
- **Ngữ cảnh nạp tri thức từ AI ngoài:** Xem thêm `docs/EXTERNAL_AI_KB_INGESTION_PROMPT.md`.
