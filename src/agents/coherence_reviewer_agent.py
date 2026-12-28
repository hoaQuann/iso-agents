"""Agent 10: System Coherence & Harmony Reviewer Agent (Skill SK-17 — Pha 4B).

Kiểm định tự động sự đồng nhất, bền bỉ và khả năng phối hợp trơn tru giữa:
1. Markdown Skills (`skills/*.md`) <-> Runtime Tools <-> 7 Kho RAG (`configs/knowledge_buckets.yaml`).
2. Self-Growing Python Tool Vault (`python_tool_vault`, AST + 100% unit tests + Python-calling-Python `call_tool`).
3. Sức khỏe Kho RAG & chỉ mục FTS5 (`rag_chunks` vs `rag_chunks_fts`, `embedding_dim` / `hash_fallback_256`, kho mỏng, Golden QA eval).
4. Telemetry vận hành (`outputs/traces/*.jsonl`: fallback rate, avg/p95 latency, low-score RAG queries).

Chính sách an toàn (quyết định người dùng A2):
- 100% Read-Only đối với `rag_chunks` và `skills/*.md`.
- Khi `propose_skill_patches=True`, CHỈ đẩy `skill_patch` thầm lặng vào `knowledge_staging_buffer` chờ con người duyệt tay!
"""

from __future__ import annotations

from collections import Counter
from datetime import datetime
import json
import logging
from pathlib import Path
import time
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.core.llm_router import GeminiRouter, get_chat_router
from src.core.settings import PROJECT_ROOT, load_yaml_config
from src.core.skill_loader import SkillRegistry, validate_skill_file
from src.core.telemetry import read_recent_traces, record_trace_event
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.persistent_store import PersistentWebMemoryStore
from src.knowledge.rag_pipeline import PartitionedAgenticRAG
from src.knowledge.staging_memory import KnowledgeStagingStore
from src.tools.python_tool_vault import PythonToolVault

logger = logging.getLogger("iso_agent.coherence_reviewer")

# Danh mục toàn bộ công cụ runtime thực sự đã được cài đặt trong `src/`
KNOWN_WORKFLOW_TOOLS: frozenset[str] = frozenset(
    {
        # Native Gemini Chat Tools (SK-11)
        "search_knowledge_base",
        "search_long_term_memory",
        "save_memory_fact",
        "forget_memory_fact",
        "inspect_google_drive_tree",
        "fetch_drive_template_preview",
        "run_python_analysis",
        "list_python_tools",
        "run_saved_python_tool",
        "register_python_tool",
        "propose_iso_plan_hitl1",
        "review_learning_governance",
        "optimize_or_repair_python_tool",
        "render_chart_artifact",
        "export_chat_docx",
        "query_legal_vertical_and_matrix",
        "audit_enterprise_legal_gap",
        "scan_product_hs_and_industry_codes",
        "list_crm_companies",
        # Intake & Multimodal (SK-01)
        "parse_org_chart_pdf",
        "extract_production_flowchart",
        "parse_trainees_table",
        "validate_company_profile",
        "emit_handoff_packet",
        # Google Drive Tree-First MCP (SK-02, SK-03, SK-13)
        "drive_get_directory_tree",
        "drive_search_tree_nodes",
        "drive_fetch_and_inspect_template",
        "drive_download_file",
        # Partitioned 7-Bucket RAG (SK-03..SK-08)
        "search_kb_iso_standards",
        "search_kb_productivity_tools",
        "search_kb_conformity_regulations",
        "search_kb_training_audit",
        "search_kb_doc_control_and_ims",
        "search_kb_formatting_tcvn6909",
        "search_kb_vietnam_laws",
        "multi_bucket_rag_search",
        # Specialist AST & Formatter & QA (SK-05..SK-10)
        "emit_structured_document_ast",
        "validate_tcvn6909_charset",
        "render_docx_tcvn6909",
        "render_org_chart_diagram",
        "convert_docx_to_preview_png",
        "check_template_leakage",
        "audit_docx_xml_compliance",
        "visual_inspect_preview_images",
        # Staging & Drive Converter + External Tesseract OCR MCP (SK-12, SK-13)
        "extract_and_stage_from_chat",
        "build_weekly_digest",
        "review_candidates",
        "sync_drive_folder_to_rag",
        "convert_file_to_structured_markdown",
        "ocr_pdf_to_markdown_with_gemini",
        "tesseract_ocr_health",
        "tesseract_ocr_local_file",
        "tesseract_ocr_drive_file",
        "tesseract_ocr_ingest_to_rag",
        "tesseract_ocr_start_job",
        "tesseract_ocr_job_status",
        "classify_document_to_bucket",
        "ingest_markdown_to_rag_bucket",
        # Modality Router, Skill Reflector, Sandbox (SK-14, SK-15, SK-16)
        "inspect_file_modality",
        "route_llm_provider_by_tag",
        "split_scanned_pdf_batches",
        "inspect_qa_error_delta",
        "propose_skill_patch_to_staging",
        "run_sandboxed_analysis",
        # System Coherence Reviewer (SK-17)
        "audit_skills_parity",
        "verify_python_tool_vault",
        "audit_rag_and_fts5_health",
        "analyze_observability_traces",
        "stage_coherence_skill_patch",
        # Learning Governor & Continual Learning Gatekeeper (SK-18)
        "gov_inspect_staging_queue",
        "gov_check_policy_and_poisoning",
        "gov_validate_python_candidate",
        "gov_check_rag_and_fts_health",
        "gov_diff_approved_docx",
        # Python Tool Optimizer & Auto-Repair Agent (SK-19)
        "opt_inspect_tool_health",
        "opt_generate_regression_tests",
        "opt_benchmark_champion_challenger",
        "opt_stage_tool_upgrade",
        "opt_rollback_tool_version",
        # Read-Only Core Code & Repo Health Advisor (SK-20)
        "adv_scan_code_quality",
        "adv_correlate_trace_hotspots",
        "adv_check_config_doc_parity",
        "adv_check_dependency_budget",
        "adv_list_code_proposals",
        # Sales Domain Skills (SK-21..SK-24)
        "sales_intake_normalize",
        "sales_ocr_dkkd",
        "sales_classify_scale_industry",
        "search_sales_hs_catalog",
        "map_vsic_iaf_iso22003",
        "calculate_iso_quotation",
        "get_vietcombank_usd_rate",
        "build_sales_deck_10_slides",
        "export_sales_bundle",
        "verify_sales_invariants",
        "save_sales_memory_fact",
        "run_pdca_qc_gate",
        # Intent Dispatcher & 3-Zone Task Router (SK-25)
        "classify_user_intent_and_zone",
        "decompose_and_route_tasks",
        "dispatch_sales_subagents",
        "dispatch_chat_or_delivery_subagents",
        "enforce_client_facing_hygiene",
    }
)


class CoherenceFinding(BaseModel):
    """Một phát hiện cụ thể trong phiên kiểm toán đồng nhất SK-17."""

    dimension: Literal["skills_parity", "python_vault", "rag_health", "telemetry_resilience"]
    severity: Literal["high", "medium", "low"]
    code: str
    target: str = ""
    message_vi: str
    recommendation_vi: str = ""


class CoherenceReport(BaseModel):
    """Báo cáo sức khỏe & độ đồng nhất toàn hệ thống (0..100 điểm)."""

    generated_at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    coherence_score: int = Field(ge=0, le=100)
    status: Literal["healthy", "needs_attention", "degraded"]
    sub_scores: dict[str, int] = Field(default_factory=dict)
    findings: list[CoherenceFinding] = Field(default_factory=list)
    skills_summary: dict[str, Any] = Field(default_factory=dict)
    python_vault_summary: dict[str, Any] = Field(default_factory=dict)
    rag_summary: dict[str, Any] = Field(default_factory=dict)
    telemetry_summary: dict[str, Any] = Field(default_factory=dict)
    llm_synthesis_vi: str = ""
    staged_skill_patches: list[dict[str, Any]] = Field(default_factory=list)

    def to_markdown(self) -> str:
        """Xuất báo cáo gọn đẹp chuẩn TCVN 6909:2001 cho CLI / Telegram / Web."""
        icon = {"healthy": "HEALTHY", "needs_attention": "NEEDS_ATTENTION", "degraded": "DEGRADED"}[self.status]
        lines = [
            f"# Báo cáo Đồng nhất Hệ thống (SK-17) — `{self.coherence_score}/100` [{icon}]",
            f"- Thời điểm kiểm định: `{self.generated_at}`",
            (
                "- Điểm thành phần (mỗi trụ cột tối đa 25): "
                f"Skills={self.sub_scores.get('skills_parity', 0)}/25 | "
                f"PythonVault={self.sub_scores.get('python_vault', 0)}/25 | "
                f"RAG={self.sub_scores.get('rag_health', 0)}/25 | "
                f"Telemetry={self.sub_scores.get('telemetry_resilience', 0)}/25"
            ),
            (
                f"- **Skills:** {self.skills_summary.get('total_skills', 0)} tệp | "
                f"ghost tools: {len(self.skills_summary.get('ghost_tools', []))} | "
                f"SK-11 live parity: {'OK' if self.skills_summary.get('sk11_runtime_match') else 'DRIFT'}"
            ),
            (
                f"- **Python Tool Vault:** {self.python_vault_summary.get('passed_tools', 0)}/"
                f"{self.python_vault_summary.get('total_tools', 0)} pass | "
                f"quarantined: {self.python_vault_summary.get('quarantined_count', 0)}"
            ),
            (
                f"- **RAG & FTS5:** {self.rag_summary.get('total_chunks', 0)} chunks | "
                f"FTS5={self.rag_summary.get('fts_chunks', 0)} | "
                f"hash_fallback_256={self.rag_summary.get('hash_fallback_chunks', 0)} "
                f"({self.rag_summary.get('hash_fallback_pct', 0.0):.1f}%) | "
                f"kho mỏng (<10): {len(self.rag_summary.get('sparse_buckets', []))}"
            ),
            (
                f"- **Telemetry:** {self.telemetry_summary.get('total_turns', 0)} chat turns gần nhất | "
                f"fallback={self.telemetry_summary.get('fallback_rate_pct', 0.0):.1f}% | "
                f"avg={self.telemetry_summary.get('avg_latency_ms', 0.0):.0f} ms | "
                f"p95={self.telemetry_summary.get('p95_latency_ms', 0.0):.0f} ms"
            ),
        ]
        if self.rag_summary.get("golden_eval"):
            ge = self.rag_summary["golden_eval"]
            lines.append(
                f"- **Golden QA Eval (read-only):** Gate {ge.get('gate_accuracy', 0)*100:.1f}% | "
                f"Routing {ge.get('routing_accuracy', 0)*100:.1f}% | "
                f"Hit@1 {ge.get('hit_at_1', 0)*100:.1f}% | "
                f"Hit@5 {ge.get('hit_at_5', 0)*100:.1f}% | MRR@5 {ge.get('mrr_at_5', 0):.4f}"
            )

        if self.findings:
            lines.append(f"\n## Phát hiện ({len(self.findings)} mục)")
            for idx, f in enumerate(self.findings, start=1):
                lines.append(f"{idx}. **[{f.severity.upper()} | {f.dimension}]** `{f.code}` ({f.target or 'system'}): {f.message_vi}")
                if f.recommendation_vi:
                    lines.append(f"   - *Khuyến nghị:* {f.recommendation_vi}")
        else:
            lines.append("\n## Phát hiện\n- Không có lệch chuẩn nào — toàn bộ 4 trụ cột đang đồng bộ 100%!")

        if self.staged_skill_patches:
            lines.append(f"\n## Bản vá Skill đã đưa vào hàng chờ duyệt tay ({len(self.staged_skill_patches)})")
            for p in self.staged_skill_patches:
                lines.append(f"- `{p.get('candidate_id')}` -> `{p.get('target_skill_id')}`: {p.get('title')}")

        if self.llm_synthesis_vi:
            lines.append(f"\n## Tổng hợp đề xuất từ AI Reviewer\n{self.llm_synthesis_vi}")

        return normalize_tcvn6909("\n".join(lines))


def _live_sk11_chat_tool_names(db: DualDatabaseAdapter, rag: PartitionedAgenticRAG, vault: PythonToolVault) -> set[str]:
    """Đọc trực tiếp danh sách tool declarations từ `_build_chat_tools` để chống trôi lệch giữa SK-11.md và code Python."""
    try:
        from src.agents.chat_memory_agent import _build_chat_tools

        store = PersistentWebMemoryStore(adapter=db)
        decls, _ = _build_chat_tools(
            rag_engine=rag,
            mem=store,
            client_key="_coherence_probe",
            rag_dicts_acc=[],
            routed_buckets_acc=[],
            vault=vault,
        )
        return {str(d["name"]) for d in decls}
    except Exception as exc:
        logger.warning("Không đọc được danh sách chat tools thực tế: %s", exc)
        return set()


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((p / 100.0) * (len(ordered) - 1)))))
    return float(ordered[idx])


def run_system_coherence_review(
    *,
    db: DualDatabaseAdapter | None = None,
    skills_dir: Path | None = None,
    trace_dir: Path | None = None,
    baseline_path: Path | None = None,
    run_rag_eval: bool = True,
    llm_synthesis: bool = False,
    propose_skill_patches: bool = False,
    record_trace: bool = True,
    router: GeminiRouter | None = None,
    staging_store: KnowledgeStagingStore | None = None,
    vault: PythonToolVault | None = None,
) -> CoherenceReport:
    """Chạy kiểm toán đồng nhất 4 chiều (100% read-only trên RAG & `skills/*.md`)."""
    t0 = time.perf_counter()
    llm_usage_delta: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    adapter = db or DualDatabaseAdapter()
    rag = PartitionedAgenticRAG(db=adapter)
    py_vault = vault or PythonToolVault(adapter=adapter)
    s_dir = skills_dir or (PROJECT_ROOT / "skills")
    findings: list[CoherenceFinding] = []

    # ------------------------------------------------------------------
    # CHIỀU 1: Skills (*.md) <-> Runtime Tools <-> 7 Kho RAG (25 điểm)
    # ------------------------------------------------------------------
    skills_score = 25
    kb_cfg = load_yaml_config("knowledge_buckets.yaml")
    valid_buckets = set((kb_cfg.get("buckets") or {}).keys())
    models_cfg = load_yaml_config("models.yaml")
    valid_tiers = set((models_cfg.get("tiers") or {}).keys())

    verified_vault_names = {t["tool_name"] for t in py_vault.list_tools(status_filter="verified")}
    live_sk11_tools = _live_sk11_chat_tool_names(adapter, rag, py_vault)
    allowed_catalog = set(KNOWN_WORKFLOW_TOOLS) | verified_vault_names | live_sk11_tools

    md_files = sorted(p for p in s_dir.glob("*.md") if p.is_file() and not p.name.startswith("_"))
    seen_ids: dict[str, str] = {}
    parsed_skills = []
    ghost_tools: list[dict[str, str]] = []
    invalid_files: list[str] = []

    for fp in md_files:
        try:
            sk = validate_skill_file(fp)
            parsed_skills.append(sk)
        except Exception as exc:
            invalid_files.append(fp.name)
            skills_score -= 8
            findings.append(
                CoherenceFinding(
                    dimension="skills_parity",
                    severity="high",
                    code="invalid_skill_frontmatter",
                    target=fp.name,
                    message_vi=f"Tệp Skill '{fp.name}' lỗi YAML Frontmatter hoặc rỗng: {exc}",
                    recommendation_vi="Sửa lại khối YAML Frontmatter (skill_id, name, owner_agent) theo chuẩn SkillRegistry.",
                )
            )
            continue

        if sk.skill_id in seen_ids:
            skills_score -= 8
            findings.append(
                CoherenceFinding(
                    dimension="skills_parity",
                    severity="high",
                    code="duplicate_skill_id",
                    target=sk.skill_id,
                    message_vi=f"Trùng lặp skill_id '{sk.skill_id}' giữa '{seen_ids[sk.skill_id]}' và '{fp.name}'.",
                    recommendation_vi="Cấp mã SK-xx duy nhất cho từng tệp Skill.",
                )
            )
        seen_ids[sk.skill_id] = fp.name

        if valid_tiers and sk.model_tier not in valid_tiers:
            skills_score -= 4
            findings.append(
                CoherenceFinding(
                    dimension="skills_parity",
                    severity="high",
                    code="invalid_model_tier",
                    target=sk.skill_id,
                    message_vi=f"{sk.skill_id} khai báo model_tier='{sk.model_tier}' không có trong configs/models.yaml.",
                    recommendation_vi=f"Đổi sang 1 trong các tier hợp lệ: {', '.join(sorted(valid_tiers))}.",
                )
            )

        for bkt in sk.knowledge_buckets:
            if bkt not in valid_buckets:
                skills_score -= 4
                findings.append(
                    CoherenceFinding(
                        dimension="skills_parity",
                        severity="high",
                        code="invalid_bucket",
                        target=sk.skill_id,
                        message_vi=f"{sk.skill_id} tham chiếu kho RAG '{bkt}' không tồn tại trong configs/knowledge_buckets.yaml.",
                        recommendation_vi="Kiểm tra chính tả hoặc thêm định nghĩa kho vào configs/knowledge_buckets.yaml.",
                    )
                )

        for tname in sk.allowed_tools:
            if tname not in allowed_catalog:
                ghost_tools.append({"skill_id": sk.skill_id, "tool": tname})
                skills_score -= 3
                findings.append(
                    CoherenceFinding(
                        dimension="skills_parity",
                        severity="medium",
                        code="ghost_tool",
                        target=sk.skill_id,
                        message_vi=f"{sk.skill_id} khai báo tool '{tname}' chưa có trong danh mục runtime hoặc Python Tool Vault.",
                        recommendation_vi="Cài đặt tool tương ứng hoặc cập nhật `allowed_tools` cho khớp mã nguồn.",
                    )
                )

        # Kiểm tra độ khớp giữa per-bucket `search_kb_*` và `knowledge_buckets`
        declared_search_bkts = {
            t[len("search_") :] for t in sk.allowed_tools if t.startswith("search_kb_")
        }
        if declared_search_bkts and len(declared_search_bkts) >= 3:
            missing_search_tools = sorted(set(sk.knowledge_buckets) - declared_search_bkts)
            if missing_search_tools:
                skills_score -= 1
                findings.append(
                    CoherenceFinding(
                        dimension="skills_parity",
                        severity="low",
                        code="skill_bucket_tool_drift",
                        target=sk.skill_id,
                        message_vi=(
                            f"{sk.skill_id} có `knowledge_buckets` chứa {', '.join(missing_search_tools)} "
                            f"nhưng thiếu khai báo `search_<bucket>` tương ứng (đã có `multi_bucket_rag_search`)."
                        ),
                        recommendation_vi="Bổ sung tên tool `search_<bucket>` vào frontmatter hoặc gom dùng `multi_bucket_rag_search`.",
                    )
                )

    # Đối khớp trực tiếp SK-11 với live chat tools của `chat_memory_agent._build_chat_tools`
    sk11_match = True
    sk11_obj = next((s for s in parsed_skills if s.skill_id == "SK-11"), None)
    if sk11_obj is not None and live_sk11_tools:
        sk11_set = set(sk11_obj.allowed_tools)
        missing_in_md = sorted(live_sk11_tools - sk11_set)
        extra_in_md = sorted(sk11_set - live_sk11_tools)
        if missing_in_md or extra_in_md:
            sk11_match = False
            skills_score -= 3
            findings.append(
                CoherenceFinding(
                    dimension="skills_parity",
                    severity="medium",
                    code="sk11_runtime_drift",
                    target="SK-11",
                    message_vi=(
                        f"SK-11.md lệch với `_build_chat_tools()`: "
                        f"thiếu trong .md={missing_in_md or '[]'}, thừa trong .md={extra_in_md or '[]'}."
                    ),
                    recommendation_vi="Đồng bộ `allowed_tools` trong `skills/11-conversational-memory-assistant.md` với runtime.",
                )
            )

    skills_score = max(0, min(25, skills_score))
    skills_summary = {
        "total_skills": len(parsed_skills),
        "skill_ids": sorted(s.skill_id for s in parsed_skills),
        "invalid_files": invalid_files,
        "ghost_tools": ghost_tools,
        "sk11_runtime_match": sk11_match,
        "live_chat_tools_count": len(live_sk11_tools),
    }

    # ------------------------------------------------------------------
    # CHIỀU 2: Python Tool Vault Health (25 điểm)
    # ------------------------------------------------------------------
    vault_score = 25
    vault_verify = py_vault.verify_all_tools()
    all_vault_meta = py_vault.list_tools()
    low_pass_tools = [
        m for m in all_vault_meta if int(m.get("usage_count", 0)) >= 3 and float(m.get("pass_rate", 1.0)) < 0.80
    ]

    for ft in vault_verify.get("failed_tools") or []:
        vault_score -= 8
        findings.append(
            CoherenceFinding(
                dimension="python_vault",
                severity="high",
                code="python_tool_test_failed",
                target=str(ft.get("tool_name", "")),
                message_vi=f"Python tool '{ft.get('tool_name')}' không vượt qua kiểm định lại: {str(ft.get('reason', ''))[:200]}",
                recommendation_vi="Sửa mã nguồn/test_cases và đăng ký lại qua `register_python_tool` hoặc `/api/v1/tools/python-vault/register`.",
            )
        )
    for m in all_vault_meta:
        if m.get("status") == "quarantined":
            vault_score -= 6
            findings.append(
                CoherenceFinding(
                    dimension="python_vault",
                    severity="high",
                    code="python_tool_quarantined",
                    target=str(m["tool_name"]),
                    message_vi=f"Python tool '{m['tool_name']}' đang bị cách ly (`quarantined`) sau {m['consecutive_failures']} lỗi liên tiếp: {str(m.get('last_error', ''))[:160]}",
                    recommendation_vi="Kiểm tra lỗi đầu vào/logic và cập nhật phiên bản mới để khôi phục `verified`.",
                )
            )
    for m in low_pass_tools:
        if m.get("status") != "quarantined":
            vault_score -= 3
            findings.append(
                CoherenceFinding(
                    dimension="python_vault",
                    severity="medium",
                    code="python_tool_low_pass_rate",
                    target=str(m["tool_name"]),
                    message_vi=f"Python tool '{m['tool_name']}' có pass_rate thấp ({float(m['pass_rate'])*100:.1f}% trên {m['usage_count']} lượt).",
                    recommendation_vi="Bổ sung kiểm tra dữ liệu đầu vào (validation) và thêm unit test cho edge cases.",
                )
            )

    vault_score = max(0, min(25, vault_score))
    python_vault_summary = {
        **vault_verify,
        "low_pass_rate_tools": [m["tool_name"] for m in low_pass_tools],
        "verified_tools": sorted(verified_vault_names),
    }

    # ------------------------------------------------------------------
    # CHIỀU 3: RAG & FTS5 Index Health (25 điểm — 100% Read-Only)
    # ------------------------------------------------------------------
    rag_score = 25
    total_chunks = 0
    fts_chunks = 0
    hash_fallback_chunks = 0
    embedding_models: dict[str, int] = {}
    embedding_dims: dict[str, int] = {}
    bucket_counts: dict[str, int] = {}

    try:
        row_cnt = adapter.fetchone("SELECT COUNT(*) FROM rag_chunks")
        total_chunks = int(row_cnt[0]) if row_cnt else 0
    except Exception:
        total_chunks = 0

    try:
        row_fts = adapter.fetchone("SELECT COUNT(*) FROM rag_chunks_fts")
        fts_chunks = int(row_fts[0]) if row_fts else 0
    except Exception:
        fts_chunks = -1

    if total_chunks > 0:
        for r in adapter.fetchall("SELECT bucket, COUNT(*) FROM rag_chunks GROUP BY bucket"):
            bucket_counts[str(r[0])] = int(r[1])
        try:
            for r in adapter.fetchall("SELECT COALESCE(embedding_model, ''), COALESCE(embedding_dim, 0), COUNT(*) FROM rag_chunks GROUP BY embedding_model, embedding_dim"):
                em = str(r[0] or "unknown")
                ed = str(int(r[1] or 0))
                cnt = int(r[2])
                embedding_models[em] = embedding_models.get(em, 0) + cnt
                embedding_dims[ed] = embedding_dims.get(ed, 0) + cnt
                if em.startswith("hash_fallback"):
                    hash_fallback_chunks += cnt
        except Exception as exc:
            logger.warning("Không đọc được metadata embedding_model/dim: %s", exc)

    if total_chunks == 0:
        rag_score -= 10
        findings.append(
            CoherenceFinding(
                dimension="rag_health",
                severity="medium",
                code="rag_empty",
                target="rag_chunks",
                message_vi="Kho RAG hiện đang trống (0 chunks).",
                recommendation_vi="Chạy `POST /api/v1/rag/ingest` hoặc `scripts/import_curated_kb.py` để nạp tài liệu gốc.",
            )
        )
    else:
        if fts_chunks >= 0 and fts_chunks != total_chunks:
            rag_score -= 8
            findings.append(
                CoherenceFinding(
                    dimension="rag_health",
                    severity="high",
                    code="fts5_out_of_sync",
                    target="rag_chunks_fts",
                    message_vi=f"Chỉ mục FTS5 lệch số dòng: `rag_chunks`={total_chunks} vs `rag_chunks_fts`={fts_chunks}.",
                    recommendation_vi="Chạy đồng bộ lại FTS5 qua `init_rag_schema(db)`.",
                )
            )
        hash_pct = (hash_fallback_chunks / total_chunks) * 100.0
        if len(embedding_dims) > 1 or hash_pct >= 20.0:
            rag_score -= 5 if hash_pct >= 50.0 else 3
            findings.append(
                CoherenceFinding(
                    dimension="rag_health",
                    severity="medium",
                    code="mixed_or_hash_embeddings",
                    target="rag_chunks",
                    message_vi=(
                        f"Có {hash_fallback_chunks}/{total_chunks} chunks ({hash_pct:.1f}%) đang dùng `hash_fallback_256` "
                        f"(phân bố chiều vector: {embedding_dims})."
                    ),
                    recommendation_vi="Chạy `uv run python scripts/reindex_embeddings.py --provider ollama --only-mismatched --backup` khi bật Ollama (hoặc `--provider gemini`) để đồng nhất vector ngữ nghĩa.",
                )
            )

    sparse_buckets = sorted(b for b in valid_buckets if bucket_counts.get(b, 0) < 10)
    if total_chunks > 0 and sparse_buckets:
        rag_score -= min(4, max(1, len(sparse_buckets) // 2))
        findings.append(
            CoherenceFinding(
                dimension="rag_health",
                severity="low",
                code="sparse_rag_buckets",
                target=", ".join(sparse_buckets[:4]),
                message_vi=f"Có {len(sparse_buckets)}/{len(valid_buckets)} kho RAG còn mỏng (< 10 chunks): {', '.join(sparse_buckets)}.",
                recommendation_vi="Nạp thêm tài liệu chuẩn hóa qua `scripts/import_curated_kb.py` hoặc lệnh `/import` trên Telegram.",
            )
        )

    golden_eval_summary: dict[str, Any] | None = None
    baseline_delta: dict[str, float] = {}
    if run_rag_eval and total_chunks > 0:
        try:
            from evals.rag_eval import evaluate_rag, load_golden_cases

            cases = load_golden_cases()
            if cases:
                ev = evaluate_rag(rag, cases, use_vector=False)
                golden_eval_summary = dict(ev.get("summary") or {})
                b_path = baseline_path or (PROJECT_ROOT / "outputs" / "rag_baseline.json")
                if b_path.exists():
                    base_data = json.loads(b_path.read_text(encoding="utf-8"))
                    base_sum = base_data.get("summary") or {}
                    for metric in ("gate_accuracy", "routing_accuracy", "hit_at_1", "hit_at_5", "mrr_at_5"):
                        if metric in base_sum and metric in golden_eval_summary:
                            baseline_delta[metric] = round(
                                float(golden_eval_summary[metric]) - float(base_sum[metric]), 4
                            )
                    if baseline_delta.get("hit_at_5", 0.0) < -0.05:
                        rag_score -= 6
                        findings.append(
                            CoherenceFinding(
                                dimension="rag_health",
                                severity="high",
                                code="rag_hit5_regression",
                                target="evals/golden_qa.yaml",
                                message_vi=f"Hit@5 tụt {baseline_delta['hit_at_5']*100:.1f}% so với baseline ({base_sum.get('hit_at_5', 0)*100:.1f}% -> {golden_eval_summary.get('hit_at_5', 0)*100:.1f}%).",
                                recommendation_vi="Kiểm tra lại tài liệu mới nạp hoặc bộ trọng số routing/boost trong `rag_pipeline.py`.",
                            )
                        )
        except Exception as exc:
            logger.warning("Không chạy được Golden QA RAG eval (read-only): %s", exc)

    rag_score = max(0, min(25, rag_score))
    rag_summary = {
        "total_chunks": total_chunks,
        "fts_chunks": fts_chunks,
        "hash_fallback_chunks": hash_fallback_chunks,
        "hash_fallback_pct": round((hash_fallback_chunks / total_chunks) * 100.0, 2) if total_chunks > 0 else 0.0,
        "embedding_models": embedding_models,
        "embedding_dims": embedding_dims,
        "bucket_counts": bucket_counts,
        "sparse_buckets": sparse_buckets,
        "golden_eval": golden_eval_summary,
        "baseline_delta": baseline_delta,
    }

    # ------------------------------------------------------------------
    # CHIỀU 4: Observability Traces Resilience (25 điểm)
    # ------------------------------------------------------------------
    tel_score = 25
    turns = read_recent_traces(limit=100, event_type="chat_turn", trace_dir=trace_dir)
    latencies = [float(t["latency_ms"]) for t in turns if isinstance(t.get("latency_ms"), (int, float))]
    fallback_turns = sum(1 for t in turns if bool(t.get("fallback_triggered")))
    rag_turns = [t for t in turns if int(t.get("rag_hits_count") or 0) > 0]
    low_rag_turns = sum(1 for t in rag_turns if float(t.get("top_rag_score") or 0.0) < 0.35)
    tool_counter: Counter[str] = Counter()
    model_counter: Counter[str] = Counter()
    for t in turns:
        for tn in t.get("tool_calls_used") or []:
            tool_counter[str(tn)] += 1
        if t.get("model"):
            model_counter[str(t["model"])] += 1

    n_turns = len(turns)
    fb_rate = (fallback_turns / n_turns) * 100.0 if n_turns > 0 else 0.0
    avg_lat = (sum(latencies) / len(latencies)) if latencies else 0.0
    p95_lat = _percentile(latencies, 95.0)
    low_rag_pct = (low_rag_turns / len(rag_turns)) * 100.0 if rag_turns else 0.0

    if n_turns >= 5 and fb_rate > 20.0:
        tel_score -= 6
        findings.append(
            CoherenceFinding(
                dimension="telemetry_resilience",
                severity="medium",
                code="high_model_fallback_rate",
                target="llm_router",
                message_vi=f"Tỷ lệ fallback model cao ({fb_rate:.1f}% = {fallback_turns}/{n_turns} lượt chat gần nhất).",
                recommendation_vi="Kiểm tra hạn mức `GEMINI_MODEL_FLASH` / độ ổn định mạng hoặc thứ tự `GEMINI_FALLBACK_MODELS`.",
            )
        )
    if n_turns >= 3 and p95_lat > 15_000.0:
        tel_score -= 4
        findings.append(
            CoherenceFinding(
                dimension="telemetry_resilience",
                severity="low",
                code="high_p95_latency",
                target="chat_memory_agent",
                message_vi=f"Độ trễ p95 hội thoại cao ({p95_lat:.0f} ms, trung bình {avg_lat:.0f} ms).",
                recommendation_vi="Kiểm tra xem có lượt rơi về Ollama Local hoặc chạy chuỗi tool-calling dài hay không.",
            )
        )
    if len(rag_turns) >= 5 and low_rag_pct > 40.0:
        tel_score -= 4
        findings.append(
            CoherenceFinding(
                dimension="telemetry_resilience",
                severity="medium",
                code="frequent_low_rag_scores",
                target="rag_pipeline",
                message_vi=f"{low_rag_turns}/{len(rag_turns)} lượt tra cứu RAG ({low_rag_pct:.1f}%) có top_rag_score < 0.35.",
                recommendation_vi="Bổ sung tài liệu vào các kho mỏng và đồng nhất embedding vector.",
            )
        )

    tel_score = max(0, min(25, tel_score))
    telemetry_summary = {
        "total_turns": n_turns,
        "fallback_turns": fallback_turns,
        "fallback_rate_pct": round(fb_rate, 2),
        "avg_latency_ms": round(avg_lat, 1),
        "p95_latency_ms": round(p95_lat, 1),
        "rag_turns": len(rag_turns),
        "low_score_rag_turns": low_rag_turns,
        "low_score_rag_pct": round(low_rag_pct, 2),
        "top_tools_used": dict(tool_counter.most_common(10)),
        "models_used": dict(model_counter.most_common(6)),
    }

    # ------------------------------------------------------------------
    # TỔNG ĐIỂM & XẾP HẠNG
    # ------------------------------------------------------------------
    sev_order = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda f: (sev_order.get(f.severity, 9), f.dimension, f.code))

    total_score = skills_score + vault_score + rag_score + tel_score
    status: Literal["healthy", "needs_attention", "degraded"] = (
        "healthy" if total_score >= 85 else ("needs_attention" if total_score >= 60 else "degraded")
    )

    # Tùy chọn: đẩy đề xuất `skill_patch` THẦM LẶNG vào hàng chờ duyệt tay (KHÔNG sửa skills/*.md!)
    staged_patches: list[dict[str, Any]] = []
    if propose_skill_patches and findings:
        from src.agents.skill_reflector import SkillPatchProposal

        stg = staging_store or KnowledgeStagingStore(adapter=adapter)
        reg = SkillRegistry(skills_dir=s_dir)
        valid_sk_ids = {s.skill_id for s in reg.list_all()}
        for f in findings:
            if len(staged_patches) >= 3:
                break
            if f.dimension != "skills_parity" or f.severity == "low":
                continue
            target_sid = f.target if f.target in valid_sk_ids else "SK-17"
            prop = SkillPatchProposal(
                target_skill_id=target_sid,
                trigger_error_summary=normalize_tcvn6909(f"[{f.code}] {f.message_vi}")[:390],
                root_cause_category="edge_case_sop",
                proposed_section="Negative Constraints",
                markdown_addition=normalize_tcvn6909(
                    f"- **Ghi chú đồng nhất từ SK-17 (`{f.code}`):** {f.message_vi} "
                    f"Khuyến nghị: {f.recommendation_vi}"
                )[:1100],
                confidence_score=0.82 if f.severity == "high" else 0.78,
            )
            staged_patches.append(stg.stage_skill_patch(session_id="SK17-COHERENCE", proposal=prop))

    # Tùy chọn: tổng hợp ngắn bằng `gemini-4-hydrogen` (chỉ chạy khi llm_synthesis=True & không dry_run)
    synthesis_vi = ""
    if llm_synthesis:
        llm = router or get_chat_router()
        if not llm.is_dry_run:
            try:
                sk17_prompt = ""
                sk17_obj = next((s for s in parsed_skills if s.skill_id == "SK-17"), None)
                if sk17_obj is not None:
                    sk17_prompt = sk17_obj.build_system_prompt()
                top_f = "\n".join(
                    f"- [{x.severity.upper()} | {x.code}] {x.message_vi}" for x in findings[:8]
                ) or "- Không có phát hiện bất thường."
                prompt = (
                    f"Điểm đồng nhất hệ thống: {total_score}/100 ({status}).\n"
                    f"Thành phần: Skills={skills_score}/25, PythonVault={vault_score}/25, RAG={rag_score}/25, Telemetry={tel_score}/25.\n"
                    f"Các phát hiện chính:\n{top_f}\n\n"
                    "Hãy viết đúng 3 gạch đầu dòng hành động ưu tiên cao nhất (ngắn gọn, cụ thể, chuẩn tiếng Việt TCVN 6909:2001)."
                )
                u_before_syn = llm.usage_snapshot()
                synthesis_vi = normalize_tcvn6909(
                    llm.generate_text(prompt, system_instruction=sk17_prompt, tier="gemini_flash", temperature=0.2, max_tokens=450)
                )
                llm_usage_delta = llm.usage_delta(u_before_syn)
            except Exception as exc:
                logger.warning("SK-17 LLM synthesis lỗi (trả về báo cáo deterministic đầy đủ): %s", exc)

    report = CoherenceReport(
        coherence_score=total_score,
        status=status,
        sub_scores={
            "skills_parity": skills_score,
            "python_vault": vault_score,
            "rag_health": rag_score,
            "telemetry_resilience": tel_score,
        },
        findings=findings,
        skills_summary=skills_summary,
        python_vault_summary=python_vault_summary,
        rag_summary=rag_summary,
        telemetry_summary=telemetry_summary,
        llm_synthesis_vi=synthesis_vi,
        staged_skill_patches=staged_patches,
    )

    if record_trace:
        record_trace_event(
            "coherence_review",
            payload={
                "coherence_score": total_score,
                "status": status,
                "sub_scores": report.sub_scores,
                "findings_count": len(findings),
                "high_findings": sum(1 for x in findings if x.severity == "high"),
                "staged_patches_count": len(staged_patches),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                **llm_usage_delta,
            },
            trace_dir=trace_dir,
        )

    return report
