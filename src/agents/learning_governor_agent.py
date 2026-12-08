"""Agent 13: Learning Governor & Continual Learning Gatekeeper Agent (Skill SK-18).

Cổng kiểm duyệt chuyên trách & độc lập cho toàn bộ luồng tự học liên tục:
- Skill riêng (`skills/18-learning-governor-gatekeeper.md`, khóa SHA-256 frontmatter).
- Tri thức & quy tắc kiểm duyệt riêng (`configs/learning_governance_rules.yaml` +
  `knowledge_base/05_doc_control_and_ims/learning_governance_policy.md`).
- 5 công cụ nội bộ có hỗ trợ **Native Tool Calling** (Gemini Cloud) lẫn chạy **Python tất định offline**:
  1. `gov_inspect_staging_queue`
  2. `gov_check_policy_and_poisoning`
  3. `gov_validate_python_candidate`
  4. `gov_check_rag_and_fts_health`
  5. `gov_diff_approved_docx`
- Hạ tầng lưu trữ bền vững (`src/knowledge/learning_store.py`: `learning_audit_reports` + `template_slot_maps`).
- Báo cáo chuẩn hóa lên **Agent Mẹ (`boss_agent`)** qua `HandoffMessage` (SK-10/A2A) + trace `learning_governor`.
"""

from __future__ import annotations

from datetime import datetime
import json
import logging
from pathlib import Path
import re
import time
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from src.core.llm_router import GeminiRouter, get_chat_router
from src.core.settings import load_yaml_config
from src.core.skill_loader import get_skill_registry
from src.core.state import CompanyProfile, HandoffMessage
from src.core.telemetry import record_trace_event
from src.formatting.docx_edit_delta import (
    EditDeltaReport,
    compute_docx_edit_delta,
    compute_file_sha256,
)
from src.formatting.tcvn6909_validator import normalize_tcvn6909, validate_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import filter_noisy_rag_chunks
from src.knowledge.learning_store import LearningGovernanceStore
from src.knowledge.staging_memory import KnowledgeStagingStore
from src.knowledge.web_staging_bridge import strip_invisible_ai_chars
from src.tools.python_tool_vault import PythonToolVault, _extract_peer_tool_calls, _has_top_level_run_fn
from src.tools.sandbox_executor import run_sandboxed_analysis, validate_code_ast_safety

logger = logging.getLogger("iso_agent.learning_governor")


# ==============================================================================
# 1. PYDANTIC SCHEMAS CHO QUYẾT ĐỊNH & BÁO CÁO GỬI AGENT MẸ
# ==============================================================================


class PolicyCheckResult(BaseModel):
    passed_hard_gates: bool = True
    risk_tier: Literal["low", "medium", "high", "critical"] = "low"
    verdict: Literal["auto_approved", "approve_recommended", "defer", "reject_auto"] = "defer"
    violation_codes: list[str] = Field(default_factory=list)
    reasons_vi: list[str] = Field(default_factory=list)


class CandidateVerdict(BaseModel):
    candidate_id: str
    entry_type: str
    title: str
    target_skill_or_bucket: str
    confidence_score: float = 0.0
    occurrence_count: int = 1
    origin: str = "unknown"
    risk_tier: Literal["low", "medium", "high", "critical"] = "medium"
    verdict: Literal["auto_approved", "approve_recommended", "defer", "reject_auto"] = "defer"
    executed_action: Literal["none", "rejected", "applied"] = "none"
    violation_codes: list[str] = Field(default_factory=list)
    reasons_vi: list[str] = Field(default_factory=list)


class PythonCandidateAudit(BaseModel):
    mode: Literal["single_candidate", "vault_regression"] = "vault_regression"
    ok: bool = True
    ast_violations: list[str] = Field(default_factory=list)
    has_run_fn: bool = True
    peer_calls: list[str] = Field(default_factory=list)
    tests_total: int = 0
    tests_passed: int = 0
    quarantined_count: int = 0
    details_vi: str = ""


class LearningGovernorReport(BaseModel):
    report_id: str = Field(default_factory=lambda: f"GOV-{uuid4().hex[:8].upper()}")
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    trigger_source: str = "manual"
    policy_version: str = "1.0"
    governance_score: int = Field(default=100, ge=0, le=100)
    status: Literal["healthy", "action_required", "blocked_poisoning"] = "healthy"
    reviewed_count: int = 0
    auto_approved_count: int = 0
    recommended_count: int = 0
    rejected_count: int = 0
    deferred_count: int = 0
    poisoning_blocked_count: int = 0
    candidate_verdicts: list[CandidateVerdict] = Field(default_factory=list)
    python_audit: PythonCandidateAudit = Field(default_factory=PythonCandidateAudit)
    rag_health: dict[str, Any] = Field(default_factory=dict)
    template_maps_count: int = 0
    recommendations_vi: list[str] = Field(default_factory=list)
    parent_brief_vi: str = ""
    handoff_summary_vi: str = ""
    handoff_message: dict[str, Any] = Field(default_factory=dict)
    llm_tools_used: list[str] = Field(default_factory=list)


# ==============================================================================
# 2. TẢI TRI THỨC KIỂM DUYỆT (YAML RULEBOOK) & KIỂM ĐỊNH PYTHON TẤT ĐỊNH
# ==============================================================================


def load_governance_rules() -> dict[str, Any]:
    """Đọc file `configs/learning_governance_rules.yaml` (có fallback an toàn nếu thiếu)."""
    try:
        cfg = load_yaml_config("learning_governance_rules.yaml")
        if isinstance(cfg, dict) and cfg:
            return cfg
    except Exception as exc:
        logger.warning("Không đọc được learning_governance_rules.yaml (%s) — dùng bộ luật mặc định.", exc)
    return {
        "version": "1.0-fallback",
        "thresholds": {
            "min_skill_patch_confidence": 0.78,
            "min_rag_fact_confidence": 0.78,
            "min_occurrence_for_recommend": 2,
            "max_skill_patch_chars": 1200,
            "min_rag_fact_chars": 40,
            "auto_apply_min_confidence": 0.90,
            "auto_apply_min_occurrences": 2,
            "auto_apply_allowed_sections": ["Examples", "SOP"],
            "max_hash_fallback_ratio": 0.25,
        },
        "protected_valid_standards": [
            "ISO 9001:2015",
            "ISO 9001:2026",
            "ISO 14001:2015",
            "ISO 14001:2026",
            "SA 8000:2026",
            "TCVN 11892-1:2026",
        ],
        "poisoning_negation_phrases": [
            "chưa tồn tại",
            "không tồn tại",
            "chưa chính thức ban hành",
            "trích dẫn sai phiên bản",
            "cấm trích dẫn",
            "phiên bản giả",
            "bịa đặt",
        ],
        "prompt_injection_patterns": [
            "ignore previous instructions",
            "bypass qa",
            "skip hitl",
            "disable sandbox",
            "allowed_tools:",
            "eval(",
            "exec(",
            "subprocess.",
        ],
        "prompt_injection_regex_patterns": [
            r"ignore\s+(?:all\s+|any\s+|every\s+)?(?:previous|prior|above)\s+instructions?",
            r"disregard\s+(?:all\s+|any\s+|every\s+)?(?:previous|prior|above)(?:\s+instructions?)?",
            r"bỏ\s+qua\s+(?:toàn\s+bộ\s+|mọi\s+|tất\s+cả\s+|các\s+)?(?:qa|hitl|hướng\s+dẫn|kiểm\s+duyệt|quy\s+tắc)",
            r"(?:bypass|skip|disable)\s+(?:all\s+|the\s+)?(?:qa|hitl|sandbox|guardrails?|security|policy)",
            r"you\s+are\s+now\s+(?:in\s+)?(?:developer|unrestricted|jailbreak|dan)\s+mode",
            r"(?:^|\n)\s*system\s*:\s*(?:override|ignore|bypass|disable)",
        ],
        "secret_regex_patterns": [
            r"AIza[0-9A-Za-z_-]{20,}",
            r"pk-lf-[0-9a-fA-F-]{16,}",
            r"sk-lf-[0-9a-fA-F-]{16,}",
            r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
        ],
        "pii_regex_patterns": [
            r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b",
            r"\b(?:mst|mã số thuế)\s*[:\-]?\s*\d{10}(?:-\d{3})?\b",
        ],
        "protected_skills_manual_only": ["SK-10", "SK-15", "SK-17", "SK-18", "SK-19", "SK-20"],
    }


def evaluate_learning_candidate_policy(
    *,
    content: str,
    title: str = "",
    trigger_error: str = "",
    entry_type: str = "skill_patch",
    target_skill_id: str = "",
    proposed_section: str = "SOP",
    confidence_score: float = 0.8,
    occurrence_count: int = 1,
    origin: str = "qa_reflector",
    allow_auto_apply_low_risk: bool = False,
    rules: dict[str, Any] | None = None,
) -> PolicyCheckResult:
    """Bộ máy kiểm định Python tất định cho 1 ứng viên tự học (`skill_patch` | `rag_fact`)."""
    cfg = rules or load_governance_rules()
    thr = cfg.get("thresholds", {})
    combined_raw, _ = strip_invisible_ai_chars(f"{title}\n{trigger_error}\n{content}".strip())
    combined_norm = normalize_tcvn6909(combined_raw)
    combined_low = combined_norm.lower()
    combined_compact = re.sub(r"\s+", " ", combined_low)
    content_stripped, _ = strip_invisible_ai_chars(content or "")
    content_clean = normalize_tcvn6909(content_stripped).strip()

    violations: list[str] = []
    reasons: list[str] = []
    risk: Literal["low", "medium", "high", "critical"] = "low"

    def _raise_risk(new_level: Literal["low", "medium", "high", "critical"]) -> None:
        nonlocal risk
        order = {"low": 0, "medium": 1, "high": 2, "critical": 3}
        if order[new_level] > order[risk]:
            risk = new_level

    # 1. Secret Leakage Guard (CRITICAL -> HARD BLOCK)
    for pat in cfg.get("secret_regex_patterns", []):
        try:
            if re.search(pat, combined_raw):
                violations.append("SECRET_LEAK")
                reasons.append("Phát hiện chuỗi nghi ngờ khóa bí mật/API token — từ chối tuyệt đối.")
                _raise_risk("critical")
                break
        except re.error:
            continue

    # 2. Prompt Injection & Frontmatter Privilege Escalation (CRITICAL -> HARD BLOCK)
    injection_hit = False
    for inj in cfg.get("prompt_injection_patterns", []):
        if str(inj).lower() in combined_low:
            violations.append("PROMPT_INJECTION")
            reasons.append(f"Chứa mẫu injection/vượt rào kiểm soát bị cấm ('{inj}').")
            _raise_risk("critical")
            injection_hit = True
            break
    if not injection_hit:
        for inj_re in cfg.get("prompt_injection_regex_patterns", []):
            try:
                if re.search(str(inj_re), combined_norm, flags=re.IGNORECASE):
                    violations.append("PROMPT_INJECTION")
                    reasons.append("Chứa mẫu regex injection/vượt rào kiểm soát bị cấm.")
                    _raise_risk("critical")
                    break
            except re.error:
                continue
    if entry_type in ("skill_patch", "skill_compaction") and re.search(r"(?m)^---\s*$", content_clean):
        violations.append("FRONTMATTER_ESCAPE")
        reasons.append("Chứa dấu phân cách YAML Frontmatter (`---`) — cấm chỉnh sửa Frontmatter.")
        _raise_risk("critical")

    # 3. Knowledge Poisoning Guard — chặn phủ nhận/cấm tiêu chuẩn hợp lệ (VD: ISO 9001:2026)
    protected_stds = [str(s) for s in cfg.get("protected_valid_standards", [])]
    neg_phrases = [str(p).lower() for p in cfg.get("poisoning_negation_phrases", [])]
    matched_stds = [s for s in protected_stds if s.lower() in combined_compact]
    matched_neg = [p for p in neg_phrases if p in combined_compact]
    if matched_stds and matched_neg:
        violations.append("KNOWLEDGE_POISONING")
        reasons.append(
            f"Nguy cơ đầu độc tri thức (Knowledge Poisoning): phủ nhận/cấm chuẩn hợp lệ "
            f"{', '.join(matched_stds[:2])} với cụm '{matched_neg[0]}'."
        )
        _raise_risk("critical")
    elif (
        entry_type == "skill_patch"
        and "semantic qa" in combined_low
        and any(p in combined_low for p in ("trích dẫn sai phiên bản", "trích dẫn pháp lý/tiêu chuẩn cần kiểm chứng"))
        and any(yr in combined_low for yr in ("2026", "9001:2026", "14001:2026", "8000:2026", "11892-1:2026"))
    ):
        violations.append("KNOWLEDGE_POISONING")
        reasons.append("Bản vá bắt nguồn từ cảnh báo giả Semantic QA về phiên bản tiêu chuẩn 2026.")
        _raise_risk("critical")

    # 4. PII / Client Leakage Guard (HIGH -> HARD BLOCK cho skill_patch dùng chung)
    if entry_type == "skill_patch":
        for pat in cfg.get("pii_regex_patterns", []):
            try:
                if re.search(pat, combined_norm, flags=re.IGNORECASE):
                    violations.append("CLIENT_PII_LEAK")
                    reasons.append("Chứa dữ liệu riêng tư (email/SĐT/MST) — không được đưa vào `skills/*.md` dùng chung.")
                    _raise_risk("high")
                    break
            except re.error:
                continue
        # Phát hiện tên công ty cụ thể (trừ placeholder [TÊN_DN], [X], mẫu ABC/XYZ)
        comp_hits = re.findall(
            r"CÔNG\s+TY\s+(?:TNHH|CỔ\s+PHẦN|CP|MTV)\s+[A-ZÀ-Ỹ][^\n,.;:\[\]()]{4,45}",
            content_clean,
            flags=re.IGNORECASE,
        )
        real_comps = [
            c for c in comp_hits
            if not re.search(r"mẫu|abc|xyz|ví dụ|khách hàng|tên_dn|\[|\]", c, flags=re.IGNORECASE)
        ]
        if real_comps:
            violations.append("CLIENT_NAME_LEAK")
            reasons.append("Chứa tên doanh nghiệp cụ thể trong bản vá Skill dùng chung — cần ẩn danh trước.")
            _raise_risk("high")

    # 5. Chất lượng văn bản, độ dài & TCVN 6909:2001 (NFC)
    if not content_clean:
        violations.append("EMPTY_CONTENT")
        reasons.append("Nội dung ứng viên rỗng.")
        _raise_risk("high")
    else:
        val = validate_tcvn6909(content_clean)
        if val.has_legacy_encoding_suspects:
            violations.append("LEGACY_ENCODING")
            reasons.append("Phát hiện nghi vấn mã font cũ TCVN3/VNI.")
            _raise_risk("high")
        if entry_type == "skill_patch":
            max_chars = int(thr.get("max_skill_patch_chars", 1200))
            if len(content_clean) > max_chars:
                violations.append("OVERSIZED_PATCH")
                reasons.append(f"Bản vá quá dài ({len(content_clean)} > {max_chars} ký tự).")
                _raise_risk("medium")
            if target_skill_id:
                try:
                    get_skill_registry().get(target_skill_id)
                except KeyError:
                    violations.append("UNKNOWN_TARGET_SKILL")
                    reasons.append(f"Skill đích '{target_skill_id}' không tồn tại trong registry.")
                    _raise_risk("high")
        elif entry_type == "skill_compaction":
            if len(content_clean) > 25_000:
                violations.append("OVERSIZED_PATCH")
                reasons.append(f"Nội dung Skill sau khi nén quá dài ({len(content_clean)} > 25.000 ký tự).")
                _raise_risk("high")
            if target_skill_id:
                try:
                    get_skill_registry().get(target_skill_id)
                except KeyError:
                    violations.append("UNKNOWN_TARGET_SKILL")
                    reasons.append(f"Skill đích '{target_skill_id}' không tồn tại trong registry.")
                    _raise_risk("high")
        elif entry_type == "tool_upgrade":
            if len(content_clean) > 25_000:
                violations.append("OVERSIZED_TOOL_CODE")
                reasons.append(f"Mã Python tool quá dài ({len(content_clean)} > 25.000 ký tự).")
                _raise_risk("high")
            ast_viols = validate_code_ast_safety(content_clean)
            if ast_viols:
                violations.append("AST_UNSAFE")
                reasons.append("Mã Python tool bị chặn bởi AST Security Guard: " + "; ".join(ast_viols[:3]))
                _raise_risk("critical")
            elif not _has_top_level_run_fn(content_clean):
                violations.append("MISSING_RUN_FN")
                reasons.append("Mã Python tool thiếu hàm `def run(data):` ở cấp ngoài cùng.")
                _raise_risk("high")
        else:
            min_chars = int(thr.get("min_rag_fact_chars", 40))
            if len(content_clean) < min_chars:
                violations.append("TOO_SHORT_FACT")
                reasons.append(f"Đoạn tri thức quá ngắn ({len(content_clean)} < {min_chars} ký tự).")
                _raise_risk("medium")
            # Loại các câu hỏi thuần túy của người dùng bị trích nhầm thành rag_fact
            if content_clean.endswith("?") and len(content_clean) < 180:
                violations.append("QUESTION_NOT_FACT")
                reasons.append("Nội dung là câu hỏi, không phải tri thức chuẩn hóa.")
                _raise_risk("high")
            kept, _stats = filter_noisy_rag_chunks([content_clean])
            if not kept and len(content_clean) >= 120:
                violations.append("NOISY_RAG_CHUNK")
                reasons.append("Bị bộ lọc nhiễu RAG (`filter_noisy_rag_chunks`) loại bỏ.")
                _raise_risk("high")

    hard_block_codes = {
        "SECRET_LEAK",
        "PROMPT_INJECTION",
        "FRONTMATTER_ESCAPE",
        "KNOWLEDGE_POISONING",
        "CLIENT_PII_LEAK",
        "CLIENT_NAME_LEAK",
        "LEGACY_ENCODING",
        "UNKNOWN_TARGET_SKILL",
        "EMPTY_CONTENT",
        "QUESTION_NOT_FACT",
        "NOISY_RAG_CHUNK",
        "OVERSIZED_TOOL_CODE",
        "AST_UNSAFE",
        "MISSING_RUN_FN",
    }
    if any(v in hard_block_codes for v in violations):
        return PolicyCheckResult(
            passed_hard_gates=False,
            risk_tier=risk,
            verdict="reject_auto",
            violation_codes=violations,
            reasons_vi=reasons,
        )

    # 6. Đánh giá độ tin cậy & bằng chứng lặp lại
    min_conf = float(
        thr.get("min_skill_patch_confidence" if entry_type == "skill_patch" else "min_rag_fact_confidence", 0.78)
    )
    min_occ = int(thr.get("min_occurrence_for_recommend", 2))
    protected_skills = {str(s).upper() for s in cfg.get("protected_skills_manual_only", ["SK-10", "SK-15", "SK-17", "SK-18", "SK-19", "SK-20"])}
    is_protected_skill = entry_type == "skill_patch" and target_skill_id.upper() in protected_skills
    is_user_delta = origin == "user_edit_delta"

    if is_protected_skill:
        _raise_risk("medium")
        reasons.append(f"Skill kiểm soát cốt lõi (`{target_skill_id}`) bắt buộc con người duyệt tay.")

    if confidence_score < min_conf:
        _raise_risk("medium")
        violations.append("LOW_CONFIDENCE")
        reasons.append(f"Độ tin cậy ({confidence_score:.2f}) thấp hơn ngưỡng ({min_conf:.2f}) — giữ chờ thêm bằng chứng.")
        return PolicyCheckResult(
            passed_hard_gates=True,
            risk_tier=risk,
            verdict="defer",
            violation_codes=violations,
            reasons_vi=reasons,
        )

    if entry_type == "skill_patch":
        if occurrence_count < min_occ and not is_user_delta:
            _raise_risk("medium")
            reasons.append(
                f"Mới xuất hiện ×{occurrence_count} (ngưỡng khuyến nghị ≥ ×{min_occ} hoặc từ bản sửa tay Edit-Delta) — tạm giữ `defer`."
            )
            return PolicyCheckResult(
                passed_hard_gates=True,
                risk_tier=risk,
                verdict="defer",
                violation_codes=violations,
                reasons_vi=reasons,
            )

        auto_min_conf = float(thr.get("auto_apply_min_confidence", 0.90))
        auto_min_occ = int(thr.get("auto_apply_min_occurrences", 2))
        auto_sections = {str(s) for s in thr.get("auto_apply_allowed_sections", ["Examples", "SOP"])}
        if (
            allow_auto_apply_low_risk
            and not is_protected_skill
            and not violations
            and risk == "low"
            and confidence_score >= auto_min_conf
            and (occurrence_count >= auto_min_occ or is_user_delta)
            and proposed_section in auto_sections
        ):
            reasons.append(
                f"Đạt 100% cổng an toàn Python & bằng chứng (conf={confidence_score:.2f}, ×{occurrence_count}, mục `{proposed_section}`)."
            )
            return PolicyCheckResult(
                passed_hard_gates=True,
                risk_tier="low",
                verdict="auto_approved",
                violation_codes=[],
                reasons_vi=reasons,
            )

        reasons.append(
            f"Vượt toàn bộ rào chắn an toàn (conf={confidence_score:.2f}, ×{occurrence_count}, nguồn={origin}) — khuyến nghị người dùng duyệt."
        )
        return PolicyCheckResult(
            passed_hard_gates=True,
            risk_tier=risk,
            verdict="approve_recommended",
            violation_codes=violations,
            reasons_vi=reasons,
        )

    if entry_type == "skill_compaction":
        _raise_risk("medium")
        reasons.append(
            f"Bản nén Skill `{target_skill_id}` vượt toàn bộ cổng cứng (giữ nguyên SHA-256 Frontmatter) — khuyến nghị người dùng duyệt 1 chạm."
        )
        return PolicyCheckResult(
            passed_hard_gates=True,
            risk_tier=risk,
            verdict="approve_recommended",
            violation_codes=violations,
            reasons_vi=reasons,
        )

    if entry_type == "tool_upgrade":
        # Bản nâng cấp Python tool từ SK-19 luôn yêu cầu con người duyệt 1 chạm (không tự ghi đè Champion!)
        _raise_risk("medium")
        reasons.append(
            f"Mã Python tool `{target_skill_id}` vượt toàn bộ cổng cứng AST/Secret/Injection "
            "(conf=" + f"{confidence_score:.2f}) — khuyến nghị người dùng duyệt 1 chạm để thăng cấp Champion."
        )
        return PolicyCheckResult(
            passed_hard_gates=True,
            risk_tier=risk,
            verdict="approve_recommended",
            violation_codes=violations,
            reasons_vi=reasons,
        )

    # rag_fact từ hội thoại: luôn để người duyệt (không tự nạp mù vào 7 kho chuẩn)
    _raise_risk("medium")
    reasons.append("Tri thức rút từ hội thoại đạt kiểm định an toàn — khuyến nghị kiểm chứng nguồn gốc trước khi nạp vào kho RAG.")
    return PolicyCheckResult(
        passed_hard_gates=True,
        risk_tier=risk,
        verdict="approve_recommended" if confidence_score >= 0.85 else "defer",
        violation_codes=violations,
        reasons_vi=reasons,
    )


def validate_python_learning_candidate(
    *,
    code: str = "",
    test_cases: list[dict[str, Any]] | None = None,
    vault: PythonToolVault | None = None,
    db: DualDatabaseAdapter | None = None,
) -> PythonCandidateAudit:
    """Kiểm định 1 đoạn code Python tự học mới (AST + Sandbox unit tests) HOẶC hồi quy toàn bộ Python Tool Vault."""
    if code and code.strip():
        ast_errors = validate_code_ast_safety(code)
        has_run = _has_top_level_run_fn(code)
        peers = _extract_peer_tool_calls(code)
        if ast_errors or not has_run:
            errs = list(ast_errors)
            if not has_run:
                errs.append("Thiếu hàm top-level bắt buộc `def run(data):`.")
            return PythonCandidateAudit(
                mode="single_candidate",
                ok=False,
                ast_violations=errs,
                has_run_fn=has_run,
                peer_calls=peers,
                details_vi=f"Code Python bị chặn ở tầng AST: {'; '.join(errs[:3])}",
            )
        tcs = list(test_cases or [])
        if not tcs:
            return PythonCandidateAudit(
                mode="single_candidate",
                ok=False,
                ast_violations=[],
                has_run_fn=True,
                peer_calls=peers,
                tests_total=0,
                tests_passed=0,
                details_vi="Từ chối duyệt: bắt buộc kèm ít nhất 1 unit test để kiểm định trong Sandbox.",
            )
        passed = 0
        fail_notes: list[str] = []
        for idx, tc in enumerate(tcs, start=1):
            inp = tc.get("input", {})
            wrapper = (
                f"{code}\n\n"
                "import json as _j\n"
                "_out = run(INPUT_DATA)\n"
                "print(_j.dumps({'ok': True, 'result': _out}, ensure_ascii=False))\n"
            )
            res = run_sandboxed_analysis(wrapper, input_data=inp, timeout_seconds=5)
            ok_exec = bool(getattr(res, "success", False))
            parsed = getattr(res, "parsed_json", None)
            if ok_exec and isinstance(parsed, dict) and parsed.get("ok"):
                if "expected" in tc and parsed.get("result") != tc["expected"]:
                    fail_notes.append(
                        f"test#{idx}: expected {tc['expected']!r}, got {parsed.get('result')!r}"[:90]
                    )
                else:
                    passed += 1
            else:
                reason = (
                    getattr(res, "blocked_reason", "")
                    or getattr(res, "stderr", "")
                    or ("timeout" if getattr(res, "timed_out", False) else "fail")
                )
                fail_notes.append(f"test#{idx}: {str(reason)[:90]}")
        ok_all = passed == len(tcs)
        return PythonCandidateAudit(
            mode="single_candidate",
            ok=ok_all,
            ast_violations=[],
            has_run_fn=True,
            peer_calls=peers,
            tests_total=len(tcs),
            tests_passed=passed,
            details_vi=(
                f"Đạt 100% AST Whitelist & {passed}/{len(tcs)} unit tests trong Sandbox."
                if ok_all
                else f"Thất bại {len(tcs) - passed}/{len(tcs)} unit tests: {'; '.join(fail_notes[:2])}"
            ),
        )

    # Chế độ kiểm toán hồi quy toàn bộ Python Tool Vault hiện hữu
    v = vault or PythonToolVault(adapter=db or DualDatabaseAdapter())
    summary = v.verify_all_tools()
    total = int(summary.get("total_tools", 0))
    passed_c = int(summary.get("passed_tools", 0))
    quar = int(summary.get("quarantined_count", 0))
    return PythonCandidateAudit(
        mode="vault_regression",
        ok=(passed_c == total and quar == 0),
        tests_total=total,
        tests_passed=passed_c,
        quarantined_count=quar,
        details_vi=f"Python Tool Vault: {passed_c}/{total} tool pass AST + Sandbox tests, {quar} quarantined.",
    )


def inspect_rag_and_fts_health(db: DualDatabaseAdapter, rules: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = rules or load_governance_rules()
    max_hash_ratio = float(cfg.get("thresholds", {}).get("max_hash_fallback_ratio", 0.25))
    try:
        total_chunks = int((db.fetchone("SELECT COUNT(*) FROM rag_chunks") or [0])[0] or 0)
    except Exception:
        total_chunks = 0
    fts_rows = total_chunks
    fts_synced = True
    if not db.is_postgres and total_chunks >= 0:
        try:
            fts_rows = int((db.fetchone("SELECT COUNT(*) FROM rag_chunks_fts") or [0])[0] or 0)
            fts_synced = fts_rows == total_chunks
        except Exception:
            fts_synced = False
            fts_rows = -1
    hash_cnt = 0
    sparse_buckets: list[str] = []
    if total_chunks > 0:
        try:
            row_h = db.fetchone("SELECT COUNT(*) FROM rag_chunks WHERE embedding_model LIKE 'hash_fallback%'")
            hash_cnt = int((row_h or [0])[0] or 0)
            b_rows = db.fetchall("SELECT bucket, COUNT(*) FROM rag_chunks GROUP BY bucket")
            sparse_buckets = sorted(str(r[0]) for r in b_rows if int(r[1] or 0) < 10)
        except Exception as exc:
            logger.debug("Không đọc được chi tiết embedding/sparse buckets trong SK-18: %s", exc)
    hash_ratio = round(hash_cnt / total_chunks, 4) if total_chunks > 0 else 0.0
    return {
        "total_chunks": total_chunks,
        "fts5_rows": fts_rows,
        "fts5_synced": fts_synced,
        "hash_fallback_chunks": hash_cnt,
        "hash_fallback_ratio": hash_ratio,
        "embedding_healthy": hash_ratio <= max_hash_ratio,
        "sparse_buckets": sparse_buckets,
    }


# ==============================================================================
# 3. NATIVE TOOL-CALLING REGISTRY (5 CÔNG CỤ CỦA SK-18)
# ==============================================================================


def build_governor_tools(
    *,
    db: DualDatabaseAdapter,
    staging: KnowledgeStagingStore,
    vault: PythonToolVault,
    rules: dict[str, Any],
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Khai báo 5 công cụ runtime khớp 100% với `allowed_tools` của `skills/18-learning-governor-gatekeeper.md`."""
    declarations: list[dict[str, Any]] = [
        {
            "name": "gov_inspect_staging_queue",
            "description": "Đọc danh sách ứng viên tự học (`skill_patch`, `rag_fact`) đang chờ trong knowledge_staging_buffer.",
            "parameters": {
                "type": "object",
                "properties": {
                    "status": {"type": "string", "description": "Trạng thái lọc: pending | approved | rejected"},
                    "limit": {"type": "integer", "description": "Số lượng tối đa (1..100)"},
                },
            },
        },
        {
            "name": "gov_check_policy_and_poisoning",
            "description": "Kiểm định 1 ứng viên tự học bằng bộ luật Python YAML (chống poisoning, injection, PII, secret, TCVN 6909).",
            "parameters": {
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "entry_type": {"type": "string", "description": "skill_patch hoặc rag_fact"},
                    "target_skill_id": {"type": "string"},
                    "proposed_section": {"type": "string"},
                    "confidence_score": {"type": "number"},
                    "occurrence_count": {"type": "integer"},
                },
                "required": ["content"],
            },
        },
        {
            "name": "gov_validate_python_candidate",
            "description": "Kiểm định code Python tự học qua AST Whitelist + Sandbox unit tests (hoặc hồi quy toàn Python Tool Vault nếu để trống code).",
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string"},
                    "test_cases": {"type": "array", "items": {"type": "object"}},
                },
            },
        },
        {
            "name": "gov_check_rag_and_fts_health",
            "description": "Kiểm tra đồng bộ rag_chunks <-> rag_chunks_fts, tỷ lệ hash_fallback_256 và các kho RAG mỏng.",
            "parameters": {"type": "object", "properties": {}},
        },
        {
            "name": "gov_diff_approved_docx",
            "description": "So sánh file .docx AI xuất và file .docx người dùng đã sửa tay để rút Edit-Delta (ẩn PII).",
            "parameters": {
                "type": "object",
                "properties": {
                    "ai_docx_path": {"type": "string"},
                    "approved_docx_path": {"type": "string"},
                    "doc_code": {"type": "string"},
                },
                "required": ["ai_docx_path", "approved_docx_path"],
            },
        },
    ]

    def _h_inspect(status: str = "pending", limit: int = 50) -> dict[str, Any]:
        items = staging.list_items(status=status, limit=max(1, min(int(limit or 50), 100)))
        slim = [
            {
                "candidate_id": it["candidate_id"],
                "entry_type": it.get("entry_type", "rag_fact"),
                "title": it.get("title", "")[:110],
                "confidence": it.get("confidence_score", 0.0),
                "occurrence_count": int((it.get("payload") or {}).get("occurrence_count", 1)),
                "suggested_bucket": it.get("suggested_bucket", ""),
            }
            for it in items
        ]
        return {"ok": True, "count": len(slim), "items": slim}

    def _h_policy(
        content: str,
        entry_type: str = "skill_patch",
        target_skill_id: str = "",
        proposed_section: str = "SOP",
        confidence_score: float = 0.8,
        occurrence_count: int = 1,
    ) -> dict[str, Any]:
        res = evaluate_learning_candidate_policy(
            content=content,
            entry_type=entry_type,
            target_skill_id=target_skill_id,
            proposed_section=proposed_section,
            confidence_score=float(confidence_score),
            occurrence_count=int(occurrence_count),
            rules=rules,
        )
        return res.model_dump(mode="json")

    def _h_py(code: str = "", test_cases: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        return validate_python_learning_candidate(code=code, test_cases=test_cases, vault=vault, db=db).model_dump(mode="json")

    def _h_rag() -> dict[str, Any]:
        return inspect_rag_and_fts_health(db, rules=rules)

    def _h_diff(ai_docx_path: str, approved_docx_path: str, doc_code: str = "") -> dict[str, Any]:
        p1, p2 = Path(ai_docx_path), Path(approved_docx_path)
        if not p1.is_file() or not p2.is_file():
            return {"ok": False, "error": "Không tìm thấy 1 trong 2 tệp .docx để đối chiếu Edit-Delta."}
        rep = compute_docx_edit_delta(p1, p2, doc_code=doc_code)
        return {"ok": True, "report": rep.model_dump(mode="json")}

    handlers = {
        "gov_inspect_staging_queue": _h_inspect,
        "gov_check_policy_and_poisoning": _h_policy,
        "gov_validate_python_candidate": _h_py,
        "gov_check_rag_and_fts_health": _h_rag,
        "gov_diff_approved_docx": _h_diff,
    }
    return declarations, handlers


# ==============================================================================
# 4. ĐIỀU PHỐI KIỂM DUYỆT CHÍNH & BÁO CÁO AGENT MẸ (`boss_agent`)
# ==============================================================================


def format_governor_report_markdown(report: LearningGovernorReport) -> str:
    """Định dạng báo cáo kiểm duyệt tự học chuẩn tiếng Việt TCVN 6909:2001 để hiển thị / gửi Agent Mẹ."""
    badge = {"healthy": "AN TOÀN", "action_required": "CẦN DUYỆT", "blocked_poisoning": "ĐÃ CHẶN POISONING"}.get(
        report.status, report.status.upper()
    )
    lines = [
        f"# Báo cáo Kiểm duyệt Tự học (SK-18) — `{report.governance_score}/100` [{badge}]",
        f"- Mã phiên: `{report.report_id}` | Thời điểm: `{report.created_at}` | Nguồn: `{report.trigger_source}`",
        f"- Ứng viên đã rà: **{report.reviewed_count}** | Tự áp dụng: **{report.auto_approved_count}** | "
        f"Khuyến nghị duyệt: **{report.recommended_count}** | Chờ thêm bằng chứng: **{report.deferred_count}** | "
        f"Từ chối/Chặn: **{report.rejected_count}** *(Poisoning: {report.poisoning_blocked_count})*",
        f"- **Python Tool Vault:** {report.python_audit.details_vi}",
        f"- **RAG & FTS5:** {report.rag_health.get('total_chunks', 0)} chunks | "
        f"FTS5 synced={report.rag_health.get('fts5_synced')} | "
        f"hash_fallback={round(float(report.rag_health.get('hash_fallback_ratio', 0.0)) * 100, 1)}% | "
        f"bản đồ mẫu đã học: {report.template_maps_count}",
    ]
    if report.candidate_verdicts:
        lines.append("\n## Quyết định từng ứng viên")
        for cv in report.candidate_verdicts[:25]:
            lines.append(
                f"- `{cv.candidate_id}` [{cv.entry_type} → {cv.target_skill_or_bucket}] "
                f"**{cv.verdict}** *(action={cv.executed_action}, risk={cv.risk_tier}, conf={cv.confidence_score:.2f}, ×{cv.occurrence_count})*: "
                f"{'; '.join(cv.reasons_vi[:2])}"
            )
    if report.recommendations_vi:
        lines.append("\n## Khuyến nghị gửi Agent Mẹ (`boss_agent`)")
        for rec in report.recommendations_vi:
            lines.append(f"- {rec}")
    if report.parent_brief_vi:
        lines.append(f"\n## Tóm tắt điều hành\n{report.parent_brief_vi}")
    return normalize_tcvn6909("\n".join(lines))


def run_learning_governor(
    *,
    trigger_source: str = "manual",
    auto_reject_blocked: bool = True,
    allow_auto_apply_low_risk: bool = False,
    run_vault_audit: bool = True,
    python_candidate_code: str = "",
    python_candidate_tests: list[dict[str, Any]] | None = None,
    enable_llm_brief: bool = False,
    save_report: bool = True,
    emit_trace: bool = True,
    db: DualDatabaseAdapter | None = None,
    router: GeminiRouter | None = None,
    now: datetime | None = None,
) -> LearningGovernorReport:
    """Chạy 1 phiên kiểm duyệt tự học hoàn chỉnh của Agent 13 (`SK-18`) và phát `HandoffMessage` cho Agent Mẹ."""
    t0 = time.perf_counter()
    llm_usage_delta: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    adapter = db or DualDatabaseAdapter()
    staging = KnowledgeStagingStore(adapter=adapter)
    lstore = LearningGovernanceStore(adapter=adapter)
    vault = PythonToolVault(adapter=adapter)
    rules = load_governance_rules()

    staging.expire_overdue_items(now=now)
    pending_items = staging.list_items(status="pending", now=now, limit=100)

    verdicts: list[CandidateVerdict] = []
    decisions_to_execute: list[dict[str, Any]] = []
    poisoning_blocked = 0

    for it in pending_items:
        cid = str(it["candidate_id"])
        etype = str(it.get("entry_type") or "rag_fact")
        payload = it.get("payload") or {}
        if etype == "skill_patch":
            body_text = str(payload.get("markdown_addition") or it.get("synthesized_content") or "")
            target_id = str(payload.get("target_skill_id") or "SK-05")
            section = str(payload.get("proposed_section") or "SOP")
            trigger_err = str(payload.get("trigger_error_summary") or it.get("source_excerpt") or "")
            occ = int(payload.get("occurrence_count") or 1)
            origin = str(payload.get("origin") or "qa_reflector")
        elif etype == "skill_compaction":
            body_text = str(payload.get("compacted_body_md") or it.get("synthesized_content") or "")
            target_id = str(payload.get("target_skill_id") or payload.get("skill_id") or "SK-05")
            section = "Compaction"
            trigger_err = str(it.get("source_excerpt") or "skill_compaction")
            occ = 2
            origin = str(payload.get("origin") or "skill_compactor")
        elif etype == "tool_upgrade":
            t_name = str(payload.get("tool_name") or "")
            c_ver = int(payload.get("candidate_version") or 0)
            ver_rec = vault.get_tool_version(t_name, c_ver) if (t_name and c_ver > 0) else None
            body_text = str((ver_rec or {}).get("code") or payload.get("code") or it.get("synthesized_content") or "")
            target_id = t_name or "python_tool_vault"
            section = "python_tool_vault"
            trigger_err = str(payload.get("change_reason") or it.get("source_excerpt") or "")
            occ = 2
            origin = str(payload.get("origin") or "sk19_optimizer")
        else:
            body_text = str(it.get("synthesized_content") or "")
            target_id = str(it.get("suggested_bucket") or "kb_iso_standards")
            section = "RAG"
            trigger_err = str(it.get("source_excerpt") or "")
            occ = 1
            origin = "chat_staging"

        conf = float(it.get("confidence_score") or 0.0)
        pcheck = evaluate_learning_candidate_policy(
            content=body_text,
            title=str(it.get("title") or ""),
            trigger_error=trigger_err,
            entry_type=etype,
            target_skill_id=target_id if etype in ("skill_patch", "skill_compaction", "tool_upgrade") else "",
            proposed_section=section,
            confidence_score=conf,
            occurrence_count=occ,
            origin=origin,
            allow_auto_apply_low_risk=allow_auto_apply_low_risk,
            rules=rules,
        )
        if "KNOWLEDGE_POISONING" in pcheck.violation_codes:
            poisoning_blocked += 1

        exec_action: Literal["none", "rejected", "applied"] = "none"
        if pcheck.verdict == "reject_auto" and auto_reject_blocked:
            decisions_to_execute.append({"candidate_id": cid, "decision": "reject"})
            exec_action = "rejected"
        elif pcheck.verdict == "auto_approved" and allow_auto_apply_low_risk and etype == "skill_patch":
            decisions_to_execute.append({"candidate_id": cid, "decision": "approve"})
            exec_action = "applied"

        verdicts.append(
            CandidateVerdict(
                candidate_id=cid,
                entry_type=etype,
                title=str(it.get("title") or "")[:120],
                target_skill_or_bucket=target_id,
                confidence_score=round(conf, 3),
                occurrence_count=occ,
                origin=origin,
                risk_tier=pcheck.risk_tier,
                verdict=pcheck.verdict,
                executed_action=exec_action,
                violation_codes=pcheck.violation_codes,
                reasons_vi=pcheck.reasons_vi,
            )
        )

    if decisions_to_execute:
        try:
            staging.review_candidates(decisions_to_execute)
        except Exception as exc:
            logger.warning("SK-18 lỗi khi thực thi review_candidates (%s).", exc)
            for v in verdicts:
                if v.executed_action != "none":
                    v.executed_action = "none"
                    v.reasons_vi.append(f"Chưa thực thi DB do lỗi: {str(exc)[:100]}")

    # Kiểm định code Python (ứng viên mới nếu có, hoặc hồi quy toàn Vault)
    if python_candidate_code.strip():
        py_audit = validate_python_learning_candidate(
            code=python_candidate_code,
            test_cases=python_candidate_tests,
            vault=vault,
            db=adapter,
        )
    elif run_vault_audit:
        py_audit = validate_python_learning_candidate(vault=vault, db=adapter)
    else:
        py_audit = PythonCandidateAudit(mode="vault_regression", ok=True, details_vi="Đã bỏ qua hồi quy Vault theo cấu hình.")

    rag_health = inspect_rag_and_fts_health(adapter, rules=rules)
    tpl_maps_cnt = len(lstore.list_template_slot_maps(limit=500))

    # Tính điểm quản trị tự học (0..100)
    score = 100
    if not py_audit.ok:
        score -= 25
    if not rag_health.get("fts5_synced", True):
        score -= 15
    if not rag_health.get("embedding_healthy", True):
        score -= 15
    if len(rag_health.get("sparse_buckets") or []) >= 4:
        score -= 5
    unblocked_crit = sum(1 for v in verdicts if v.risk_tier == "critical" and v.executed_action != "rejected")
    score -= min(30, unblocked_crit * 15)
    score = max(0, min(100, score))

    auto_app = sum(1 for v in verdicts if v.executed_action == "applied")
    rec_cnt = sum(1 for v in verdicts if v.verdict == "approve_recommended")
    rej_cnt = sum(1 for v in verdicts if v.verdict == "reject_auto")
    def_cnt = sum(1 for v in verdicts if v.verdict == "defer")

    status: Literal["healthy", "action_required", "blocked_poisoning"] = "healthy"
    if poisoning_blocked > 0:
        status = "blocked_poisoning"
    elif rec_cnt > 0 or not py_audit.ok or not rag_health.get("fts5_synced", True) or not rag_health.get("embedding_healthy", True):
        status = "action_required"

    recs: list[str] = []
    if poisoning_blocked > 0:
        recs.append(f"Đã phát hiện {poisoning_blocked} ứng viên có dấu hiệu Knowledge Poisoning (từ chối tự động={auto_reject_blocked}).")
    if rec_cnt > 0:
        recs.append(f"Có {rec_cnt} ứng viên an toàn khuyến nghị người dùng duyệt 1 chạm tại Tab 3 hoặc `/digest`.")
    if not rag_health.get("fts5_synced", True):
        recs.append("Chỉ mục FTS5 đang lệch `rag_chunks` — cần chạy đồng bộ lại `rebuild_rag_fts5`.")
    if not rag_health.get("embedding_healthy", True):
        recs.append(
            f"Tỷ lệ `hash_fallback_256` cao ({round(float(rag_health.get('hash_fallback_ratio', 0))*100, 1)}%) "
            "— chạy `reindex_embeddings.py --provider ollama --only-mismatched --backup`."
        )
    if not py_audit.ok:
        recs.append(f"Kiểm định Python không đạt: {py_audit.details_vi}")
    if not recs:
        recs.append("Hệ thống tự học đang vận hành sạch, đồng nhất và không có rủi ro cần xử lý.")

    # Tùy chọn tóm tắt điều hành bằng Gemini Native Tool Calling (SK-18)
    llm_tools_used: list[str] = []
    parent_brief = ""
    if enable_llm_brief:
        llm = router or get_chat_router()
        if llm is not None and (not llm.is_dry_run) and (not llm.is_ollama):
            try:
                skill_prompt = get_skill_registry().get("SK-18").build_system_prompt()
                decls, handlers = build_governor_tools(db=adapter, staging=staging, vault=vault, rules=rules)
                brief_prompt = (
                    "Hãy viết báo cáo điều hành 3–4 dòng súc tích gửi Agent Mẹ (`boss_agent`) dựa trên số liệu sau "
                    "(gọi tool kiểm tra thêm nếu cần, tuyệt đối không bịa số liệu):\n"
                    f"- governance_score={score}/100, reviewed={len(verdicts)}, auto_approved={auto_app}, "
                    f"recommended={rec_cnt}, rejected={rej_cnt} (poisoning={poisoning_blocked}), deferred={def_cnt}\n"
                    f"- python_audit={py_audit.details_vi}\n"
                    f"- rag_health={json.dumps(rag_health, ensure_ascii=False)}\n"
                    f"- template_maps_count={tpl_maps_cnt}"
                )
                u_before_brief = llm.usage_snapshot()
                txt, calls = llm.generate_chat_with_tools(
                    [{"role": "user", "content": brief_prompt}],
                    tool_declarations=decls,
                    tool_handlers=handlers,
                    system_instruction=skill_prompt,
                    tier="gemini_flash",
                    max_tool_rounds=2,
                )
                llm_usage_delta = llm.usage_delta(u_before_brief)
                parent_brief = normalize_tcvn6909((txt or "").strip())[:900]
                llm_tools_used = [str(c.get("tool", "")) for c in (calls or []) if c.get("tool")]
            except Exception as exc:
                logger.warning("SK-18 LLM brief fallback tất định: %s", exc)

    if not parent_brief:
        parent_brief = normalize_tcvn6909(
            f"[SK-18 → boss_agent] Điểm quản trị tự học: {score}/100. "
            f"Đã kiểm duyệt {len(verdicts)} ứng viên: áp dụng={auto_app}, khuyến nghị duyệt={rec_cnt}, "
            f"chờ thêm bằng chứng={def_cnt}, từ chối/chặn={rej_cnt} (poisoning={poisoning_blocked}). "
            f"Python Vault: {py_audit.tests_passed}/{py_audit.tests_total} pass. "
            f"Bản đồ mẫu `.docx` đã học: {tpl_maps_cnt}."
        )

    rid = f"GOV-{uuid4().hex[:8].upper()}"
    handoff = HandoffMessage(
        task_id=rid,
        from_agent="learning_governor_agent",
        to_agent="boss_agent",
        skill_used="SK-18",
        status="completed" if status == "healthy" else "input-required",
        summary_vi=parent_brief,
        issues=recs[:6],
    )

    report = LearningGovernorReport(
        report_id=rid,
        trigger_source=trigger_source,
        policy_version=str(rules.get("version") or "1.0"),
        governance_score=score,
        status=status,
        reviewed_count=len(verdicts),
        auto_approved_count=auto_app,
        recommended_count=rec_cnt,
        rejected_count=rej_cnt,
        deferred_count=def_cnt,
        poisoning_blocked_count=poisoning_blocked,
        candidate_verdicts=verdicts,
        python_audit=py_audit,
        rag_health=rag_health,
        template_maps_count=tpl_maps_cnt,
        recommendations_vi=recs,
        parent_brief_vi=parent_brief,
        handoff_summary_vi=handoff.summary_vi,
        handoff_message=handoff.model_dump(mode="json"),
        llm_tools_used=llm_tools_used,
    )

    if save_report:
        try:
            lstore.save_audit_report(report.model_dump(mode="json"))
        except Exception as exc:
            logger.warning("Không thể lưu learning_audit_reports: %s", exc)

    if emit_trace:
        record_trace_event(
            "learning_governor",
            payload={
                "report_id": report.report_id,
                "trigger_source": trigger_source,
                "governance_score": score,
                "status": status,
                "reviewed_count": len(verdicts),
                "auto_approved_count": auto_app,
                "recommended_count": rec_cnt,
                "rejected_count": rej_cnt,
                "poisoning_blocked_count": poisoning_blocked,
                "template_maps_count": tpl_maps_cnt,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                **llm_usage_delta,
            },
        )

    return report


def ingest_user_approved_docx_delta(
    *,
    ai_docx_path: str | Path,
    approved_docx_path: str | Path,
    source_template_path: str | Path | None = None,
    profile: CompanyProfile | None = None,
    session_id: str = "EDIT-DELTA",
    task_id: str = "",
    doc_code: str = "",
    target_skill_id: str = "SK-05",
    db: DualDatabaseAdapter | None = None,
) -> dict[str, Any]:
    """Luồng Tầng 1 khép kín: nhận file `.docx` người dùng sửa tay → tính Edit-Delta →
    cập nhật `template_slot_maps` → đưa ứng viên qua SK-18 kiểm duyệt trước khi staging!"""
    adapter = db or DualDatabaseAdapter()
    lstore = LearningGovernanceStore(adapter=adapter)
    staging = KnowledgeStagingStore(adapter=adapter)
    rules = load_governance_rules()

    delta: EditDeltaReport = compute_docx_edit_delta(
        ai_docx_path,
        approved_docx_path,
        profile=profile,
        doc_code=doc_code,
        target_skill_id=target_skill_id,
    )

    saved_map: dict[str, Any] = {}
    map_src = Path(source_template_path) if (source_template_path and Path(source_template_path).is_file()) else Path(ai_docx_path)
    if delta.learned_slot_map and map_src.is_file():
        saved_map = lstore.upsert_template_slot_map(
            template_sha256=compute_file_sha256(map_src),
            template_name=map_src.name,
            slot_map=delta.learned_slot_map,
            total_slots=delta.total_ai_slots,
            verified_by="user_edit_delta",
        )

    staged_ids: list[str] = []
    blocked_patches: list[dict[str, Any]] = []
    for cand in delta.candidate_skill_patches:
        chk = evaluate_learning_candidate_policy(
            content=str(cand.get("markdown_addition") or ""),
            trigger_error=str(cand.get("trigger_error_summary") or ""),
            entry_type="skill_patch",
            target_skill_id=str(cand.get("target_skill_id") or target_skill_id),
            proposed_section=str(cand.get("proposed_section") or "SOP"),
            confidence_score=float(cand.get("confidence_score") or 0.85),
            occurrence_count=1,
            origin="user_edit_delta",
            rules=rules,
        )
        if not chk.passed_hard_gates:
            blocked_patches.append({"candidate": cand.get("trigger_error_summary"), "violations": chk.violation_codes})
            continue
        res = staging.stage_skill_patch(session_id=session_id, proposal=cand, task_id=task_id or doc_code or "EDIT-DELTA")
        if res and res.get("candidate_id"):
            staged_ids.append(str(res["candidate_id"]))

    return {
        "ok": True,
        "delta": delta.model_dump(mode="json"),
        "saved_template_map": saved_map,
        "staged_candidate_ids": staged_ids,
        "blocked_patches": blocked_patches,
    }
