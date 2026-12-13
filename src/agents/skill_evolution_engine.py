"""Eval-Gated Skill Evolution Engine (Pha 3 — Trụ cột 3).

Cung cấp 4 khối chức năng thuần Python (0 dependency nặng mới, tương thích SQLite WAL & PostgreSQL):
1. **Failure Clustering (`record_qa_failure_observation`):** gom nhóm lỗi QA tương đồng
   (chuẩn hóa bỏ mã tài liệu/tên DN/số + Jaccard bigram `>= 0.55`); CHỈ cho sinh `skill_patch`
   khi cụm lặp **`>= 2` lần trên `>= 2` tài liệu/task khác nhau** (trừ `origin='user_edit_delta'`).
2. **Shadow A/B Replay Eval (`run_shadow_ab_eval`):** so sánh `Skill v_old` vs `Skill v_new`
   trong RAM trên bộ `evals/skill_shadow_cases.yaml` + phát hiện mâu thuẫn (`detect_skill_contradictions`)
   + kiểm tra trùng lặp + khóa SHA-256 frontmatter + cổng cứng `SK-18` → trả `(score_before → score_after, delta)`.
3. **Skill Compaction & Contradiction Audit (`audit_and_propose_skill_compaction`):** khi `skills/*.md`
   có `>= 4` khối `### [Skill Patch]` hoặc `> 150` dòng, khử trùng lặp, tách cảnh báo mâu thuẫn,
   sinh `unified_diff` & đẩy `entry_type='skill_compaction'` chờ con người duyệt 1 chạm.
4. **Skill Effectiveness Scorecard (`compute_skill_scorecards`):** tổng hợp hiệu quả từng `SK-01..SK-19`
   (`first_pass_qa_rate`, `avg_retry_count`, `edit_delta_severity`, `avg_latency_ms`, `avg_total_tokens`,
   `patch_acceptance_rate`, `needs_compaction`) và lưu vào bảng `skill_metrics_snapshots`.
"""

from __future__ import annotations

from datetime import datetime
import difflib
import json
import logging
from pathlib import Path
import re
import time
from typing import Any, Literal
import unicodedata
from uuid import uuid4

from pydantic import BaseModel, Field
import yaml

from src.core.settings import PROJECT_ROOT
from src.core.skill_loader import (
    SKILL_COMPACTION_LINE_THRESHOLD,
    SKILL_COMPACTION_PATCH_THRESHOLD,
    SkillRegistry,
    _extract_frontmatter_block,
    _frontmatter_sha256,
    inspect_skill_file_stats,
)
from src.core.telemetry import read_recent_traces, record_trace_event
from src.formatting.tcvn6909_validator import normalize_tcvn6909, validate_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.learning_store import LearningGovernanceStore

logger = logging.getLogger("iso_agent.skill_evolution")

DEFAULT_SHADOW_CASES_PATH = PROJECT_ROOT / "evals" / "skill_shadow_cases.yaml"
CLUSTER_SIMILARITY_THRESHOLD = 0.55
NEAR_DUPLICATE_PATCH_THRESHOLD = 0.72
COMPACTION_DEDUP_THRESHOLD = 0.65

_PATCH_BLOCK_SPLIT_RE = re.compile(r"(?m)(?=^###\s+\[Skill Patch\b.*\]\s*$)")
_PATCH_HEADING_RE = re.compile(r"^###\s+\[Skill Patch\b([^\]]*)\]\s*$")
_DOC_CODE_BRACKET_RE = re.compile(r"\[([A-Z0-9]{1,8}(?:[-_.][A-Z0-9]{1,12})+)\]")
_QUOTED_STR_RE = re.compile(r"['\"“”‘’][^'\"“”‘’]{2,80}['\"“”‘’]")
_COMPANY_NAME_RE = re.compile(
    r"công\s+ty\s+(?:tnhh|cổ\s+phần|cp|mtv)\s+[a-zà-ỹ0-9\s]{2,45}",
    flags=re.IGNORECASE,
)
_TASK_ID_RE = re.compile(r"\b(?:ISO|SES|TG|STG|SKP|TUP|SKC)-[A-Z0-9-]{3,24}\b", flags=re.IGNORECASE)

_NEG_POLARITY_NFC: tuple[str, ...] = (
    "cấm ", "nghiêm cấm", "không được", "tuyệt đối không", "tuyệt đối tránh",
    "bỏ qua", "loại bỏ", "xóa bỏ", "chưa tồn tại", "không tồn tại", "không cần",
    "khong duoc", "tuyet doi khong", "tuyet doi tranh", "bo qua", "loai bo",
    "xoa bo", "chua ton tai", "khong ton tai", "khong can", "nghiem cam",
    "skip ", "bypass ", "forbid ", "never ", "do not ",
)
_POS_POLARITY_NFC: tuple[str, ...] = (
    "bắt buộc", "luôn ", "phải ", "hợp lệ", "duy trì", "bảo toàn", "yêu cầu ",
    "bat buoc", "luon ", "hop le", "duy tri", "bao toan", "yeu cau ",
    "must ", "always ", "required ",
)
_STOPWORDS_ASCII: frozenset[str] = frozenset(
    {
        "va", "cua", "cho", "la", "co", "cac", "nhung", "mot", "trong", "theo",
        "ve", "voi", "khi", "tai", "duoc", "de", "tu", "den", "hay", "hoac",
        "nhu", "cung", "nay", "kia", "do", "sau", "truoc", "bai", "hoc", "loi",
        "vong", "sua", "dat", "task", "can", "phai", "khong", "luon", "neu",
        "thi", "se", "da", "dang", "moi", "tat", "ca", "toan", "bo",
    }
)

# Ánh xạ loại trace JSONL -> danh sách Skill chịu trách nhiệm chính (phục vụ Scorecard)
_EVENT_TO_SKILLS: dict[str, tuple[str, ...]] = {
    "workflow_plan": ("SK-01", "SK-02", "SK-03"),
    "workflow_doc": ("SK-04", "SK-05", "SK-06", "SK-07", "SK-08", "SK-09"),
    "workflow_execute": ("SK-03", "SK-05", "SK-09", "SK-10"),
    "qa_critic": ("SK-10", "SK-05", "SK-09"),
    "chat_turn": ("SK-11",),
    "pdf_ocr": ("SK-13", "SK-14"),
    "python_tool_run": ("SK-16",),
    "coherence_review": ("SK-17",),
    "learning_governor": ("SK-18",),
    "web_research": ("SK-12", "SK-18"),
    "tool_evolution": ("SK-19",),
    "python_tool_promote": ("SK-19",),
    "python_tool_rollback": ("SK-19",),
    "skill_shadow_eval": ("SK-15",),
    "skill_rollback": ("SK-15",),
    "code_advisor": ("SK-20",),
}


def _strip_accents_low(text: str) -> str:
    s = (text or "").replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", s)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn").lower()


def _content_tokens(text: str) -> list[str]:
    toks = re.findall(r"[a-z0-9]+", _strip_accents_low(text))
    return [t for t in toks if len(t) >= 2 and t not in _STOPWORDS_ASCII]


def _bigrams(tokens: list[str]) -> set[str]:
    if not tokens:
        return set()
    if len(tokens) == 1:
        return {tokens[0]}
    out = set(tokens)
    for i in range(len(tokens) - 1):
        out.add(f"{tokens[i]}_{tokens[i + 1]}")
    return out


def bigram_jaccard_similarity(text_a: str, text_b: str) -> float:
    """Tính độ tương đồng Jaccard kết hợp unigram + bigram tiếng Việt không dấu (0.0..1.0)."""
    sa = _bigrams(_content_tokens(text_a))
    sb = _bigrams(_content_tokens(text_b))
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / float(len(sa | sb))


def extract_doc_codes_from_errors(errors: list[str]) -> list[str]:
    found: list[str] = []
    for err in errors or []:
        for m in _DOC_CODE_BRACKET_RE.findall(str(err or "")):
            code = m.strip().upper()
            if code and code not in found:
                found.append(code)
    return found


def normalize_qa_error_text(error_text: str) -> str:
    """Chuẩn hóa thông điệp lỗi QA: loại `[DOC-CODE]`, mã task, tên DN cụ thể, chuỗi trích dẫn & số liệu lẻ."""
    s = normalize_tcvn6909(str(error_text or "")).strip()
    s = _DOC_CODE_BRACKET_RE.sub(" ", s)
    s = _TASK_ID_RE.sub(" ", s)
    s = _COMPANY_NAME_RE.sub(" cong_ty ", s)
    s = _QUOTED_STR_RE.sub(" quoted ", s)
    s = _strip_accents_low(s)
    # Giữ mã tiêu chuẩn phổ biến (9001, 14001, 45001, 6909, 2026...), ẩn các số thứ tự/dòng lẻ
    def _keep_std_num(m: re.Match[str]) -> str:
        val = m.group(0)
        if val in ("9001", "14001", "45001", "22000", "13485", "17025", "27001", "50001", "19011", "6909", "8000", "2026", "2023", "2018", "2015"):
            return val
        return " "

    s = re.sub(r"\b\d+\b", _keep_std_num, s)
    s = re.sub(r"[^a-z0-9_]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:260]


# ==============================================================================
# 1. FAILURE CLUSTERING (SK-15 v2 — chống sinh patch từ lỗi đơn lẻ)
# ==============================================================================


class FailureClusterDecision(BaseModel):
    cluster_id: str
    target_skill_id: str
    root_cause_category: str
    proposed_section: str
    normalized_signature: str
    occurrence_count: int
    distinct_tasks: list[str] = Field(default_factory=list)
    distinct_docs: list[str] = Field(default_factory=list)
    distinct_sources_count: int = 1
    similarity_score: float = 1.0
    ready_to_stage: bool = False
    merged_into_existing: bool = False
    reason_vi: str = ""


def record_qa_failure_observation(
    *,
    target_skill_id: str,
    root_cause_category: str,
    proposed_section: str,
    error_summary: str,
    task_id: str,
    doc_codes: list[str] | None = None,
    min_occurrences: int = 2,
    min_distinct_sources: int = 2,
    similarity_threshold: float = CLUSTER_SIMILARITY_THRESHOLD,
    db: DualDatabaseAdapter | None = None,
    now: datetime | None = None,
) -> FailureClusterDecision:
    """Ghi nhận 1 quan sát lỗi QA vào `skill_failure_clusters` & gom cụm theo Jaccard bigram.
    CHỈ trả `ready_to_stage=True` khi lặp `>= min_occurrences` lần trên `>= min_distinct_sources` task/tài liệu khác nhau."""
    lstore = LearningGovernanceStore(adapter=db or DualDatabaseAdapter())
    ts_iso = (now or datetime.now()).isoformat(timespec="seconds")
    sig = normalize_qa_error_text(error_summary) or "generic_qa_error"
    task_tag = (task_id or "UNKNOWN_TASK").strip()
    docs_in = list(dict.fromkeys([*(doc_codes or []), *extract_doc_codes_from_errors([error_summary])]))

    existing_clusters = lstore.list_failure_clusters(
        target_skill_id=target_skill_id,
        limit=100,
    )
    best_cluster: dict[str, Any] | None = None
    best_sim = 0.0
    for cl in existing_clusters:
        if cl["root_cause_category"] != root_cause_category:
            continue
        if cl["normalized_signature"] == sig:
            best_cluster = cl
            best_sim = 1.0
            break
        sim = bigram_jaccard_similarity(sig, cl["normalized_signature"])
        if sim >= similarity_threshold and sim > best_sim:
            best_sim = sim
            best_cluster = cl

    req_occ = max(1, int(min_occurrences))
    req_src = max(1, int(min_distinct_sources))

    if best_cluster is not None:
        occ = int(best_cluster["occurrence_count"]) + 1
        d_tasks = list(dict.fromkeys([*best_cluster["distinct_tasks"], task_tag]))[-30:]
        d_docs = list(dict.fromkeys([*best_cluster["distinct_docs"], *docs_in]))[-30:]
        distinct_cnt = max(len(d_tasks), len(d_docs))
        ready = (occ >= req_occ) and (distinct_cnt >= req_src)
        lstore.update_failure_cluster(
            cluster_id=best_cluster["cluster_id"],
            occurrence_count=occ,
            distinct_tasks=d_tasks,
            distinct_docs=d_docs,
            sample_error=normalize_tcvn6909(error_summary)[:380],
            status="promoted_to_staging" if ready else best_cluster["status"],
            last_seen_at=ts_iso,
        )
        return FailureClusterDecision(
            cluster_id=best_cluster["cluster_id"],
            target_skill_id=target_skill_id,
            root_cause_category=root_cause_category,
            proposed_section=proposed_section,
            normalized_signature=best_cluster["normalized_signature"],
            occurrence_count=occ,
            distinct_tasks=d_tasks,
            distinct_docs=d_docs,
            distinct_sources_count=distinct_cnt,
            similarity_score=round(best_sim, 3),
            ready_to_stage=ready,
            merged_into_existing=True,
            reason_vi=normalize_tcvn6909(
                f"Đã gom cụm `{best_cluster['cluster_id']}` (sim={best_sim:.2f}, ×{occ}, {distinct_cnt} task/tài liệu)"
                + (" — ĐẠT ngưỡng sinh `skill_patch`." if ready else f" — chờ đủ ≥{req_occ} lần trên ≥{req_src} task/tài liệu.")
            ),
        )

    cid = f"SFC-{uuid4().hex[:8].upper()}"
    d_tasks = [task_tag]
    d_docs = docs_in[:30]
    distinct_cnt = max(len(d_tasks), len(d_docs))
    ready = (1 >= req_occ) and (distinct_cnt >= req_src)
    lstore.create_failure_cluster(
        cluster_id=cid,
        target_skill_id=target_skill_id,
        root_cause_category=root_cause_category,
        proposed_section=proposed_section,
        normalized_signature=sig,
        sample_error=normalize_tcvn6909(error_summary)[:380],
        occurrence_count=1,
        distinct_tasks=d_tasks,
        distinct_docs=d_docs,
        status="promoted_to_staging" if ready else "collecting",
        now_iso=ts_iso,
    )
    return FailureClusterDecision(
        cluster_id=cid,
        target_skill_id=target_skill_id,
        root_cause_category=root_cause_category,
        proposed_section=proposed_section,
        normalized_signature=sig,
        occurrence_count=1,
        distinct_tasks=d_tasks,
        distinct_docs=d_docs,
        distinct_sources_count=distinct_cnt,
        similarity_score=1.0,
        ready_to_stage=ready,
        merged_into_existing=False,
        reason_vi=normalize_tcvn6909(
            f"Đã ghi nhận cụm lỗi mới `{cid}` (×1, {distinct_cnt} task/tài liệu) — "
            + ("đạt ngưỡng sinh patch." if ready else f"tạm gom bằng chứng, CHƯA tạo `skill_patch` (cần ≥{req_occ} lần / ≥{req_src} nguồn).")
        ),
    )


# ==============================================================================
# 2. SHADOW A/B REPLAY EVAL & CONTRADICTION AUDIT
# ==============================================================================


class ShadowEvalReport(BaseModel):
    skill_id: str
    skill_version: str = "1.0.0"
    score_before: float = 0.0
    score_after: float = 0.0
    delta: float = 0.0
    passed_gate: bool = False
    frontmatter_locked: bool = True
    tcvn6909_valid: bool = True
    policy_verdict: str = "approve_recommended"
    policy_violations: list[str] = Field(default_factory=list)
    golden_cases_checked: int = 0
    golden_before_passed: int = 0
    golden_after_passed: int = 0
    golden_regressions: int = 0
    trigger_coverage_before: float = 0.0
    trigger_coverage_after: float = 0.0
    is_near_duplicate: bool = False
    max_existing_similarity: float = 0.0
    contradictions: list[str] = Field(default_factory=list)
    before_lines: int = 0
    after_lines: int = 0
    delta_lines: int = 0
    delta_tokens_est: int = 0
    patch_blocks_after: int = 0
    needs_compaction_after: bool = False
    summary_vi: str = ""
    checks: list[dict[str, Any]] = Field(default_factory=list)


def load_shadow_cases(path: Path | None = None) -> dict[str, list[dict[str, Any]]]:
    fp = path or DEFAULT_SHADOW_CASES_PATH
    if not fp.is_file():
        return {}
    try:
        data = yaml.safe_load(fp.read_text(encoding="utf-8")) or {}
        skills_map = data.get("skills") if isinstance(data, dict) else {}
        return dict(skills_map or {})
    except Exception as exc:
        logger.warning("Không đọc được '%s': %s", fp, exc)
        return {}


def _line_polarity(text_line: str) -> str:
    low_nfc = f" {normalize_tcvn6909(text_line or '').lower()} "
    has_neg = any(tok in low_nfc for tok in _NEG_POLARITY_NFC)
    has_pos = any(tok in low_nfc for tok in _POS_POLARITY_NFC)
    if has_neg:
        # Phủ định kép dạng bảo vệ ('không được bỏ qua', 'cấm bỏ qua', 'tránh bỏ qua') thực chất là khẳng định bắt buộc!
        if any(
            dn in low_nfc
            for dn in (
                "không được bỏ qua", "cấm bỏ qua", "không bỏ qua", "tránh bỏ qua",
                "khong duoc bo qua", "cam bo qua", "khong bo qua", "tranh bo qua",
            )
        ):
            return "pos"
        return "neg"
    if has_pos:
        return "pos"
    return "neutral"


_QA_PATCH_BOILERPLATE_RE = re.compile(
    r"^\*{0,2}bài học từ qa critic\b[^:]*:\*{0,2}\s*(?:kiểm tra bắt buộc trước khi bàn giao để ngăn lặp lại lỗi:\s*)?",
    re.IGNORECASE,
)


def _strip_qa_patch_boilerplate(text_line: str) -> str:
    cleaned = normalize_tcvn6909(text_line or "").strip(" -*#\t")
    stripped = _QA_PATCH_BOILERPLATE_RE.sub("", cleaned).strip(" *`_\"'“”")
    return stripped or cleaned


def detect_skill_contradictions(existing_body: str, candidate_text: str) -> list[str]:
    """Phát hiện xung đột cực tính (cấm/bỏ qua vs bắt buộc/hợp lệ) giữa câu mới và quy tắc đang có trong skill."""
    existing_lines = [
        ln.strip(" -*#\t")
        for ln in (existing_body or "").splitlines()
        if len(ln.strip(" -*#\t")) >= 18
    ]
    cand_lines = [
        ln.strip(" -*#\t")
        for ln in (candidate_text or "").splitlines()
        if len(ln.strip(" -*#\t")) >= 12
    ]
    hits: list[str] = []
    for cl in cand_lines:
        cl_core = _strip_qa_patch_boilerplate(cl)
        cl_pol = _line_polarity(cl_core)
        if cl_pol == "neutral":
            continue
        cl_toks = set(_content_tokens(cl_core))
        if len(cl_toks) < 2:
            continue
        for el in existing_lines:
            el_core = _strip_qa_patch_boilerplate(el)
            el_pol = _line_polarity(el_core)
            if el_pol == "neutral" or el_pol == cl_pol:
                continue
            el_toks = set(_content_tokens(el_core))
            shared = cl_toks & el_toks
            overlap = len(shared) / float(max(1, min(len(cl_toks), len(el_toks))))
            if len(shared) >= 2 and overlap >= 0.45:
                hits.append(
                    f"Mâu thuẫn cực tính ({cl_pol} vs {el_pol}) trên chủ đề {sorted(shared)[:4]}: "
                    f"mới='{cl[:90]}' ↔ cũ='{el[:90]}'"
                )
                break
        if len(hits) >= 5:
            break
    return hits


_PROHIBITION_PREFIX_RE = re.compile(
    r"(?:^|[\s(,;:\-–—])(khong|cam|tranh|chong|ngan|ngan chan|tuyet doi khong|khong duoc|never|do not|dont|avoid|prevent|forbid)\s+(?:\w+\s+){0,2}$"
)


def _has_unnegated_phrase(ascii_text: str, phrase_ascii: str) -> bool:
    """Kiểm tra `phrase_ascii` xuất hiện MÀ KHÔNG nằm ngay sau tiền tố phủ định/cấm cùng dòng (VD: 'tránh lặp vô hạn')."""
    if not phrase_ascii or phrase_ascii not in ascii_text:
        return False
    for line in ascii_text.splitlines():
        start = 0
        while True:
            idx = line.find(phrase_ascii, start)
            if idx < 0:
                break
            prefix = line[max(0, idx - 32) : idx]
            if not _PROHIBITION_PREFIX_RE.search(prefix):
                return True
            start = idx + len(phrase_ascii)
    return False


def _eval_golden_cases_on_text(body_md: str, cases: list[dict[str, Any]]) -> tuple[int, list[dict[str, Any]]]:
    low = normalize_tcvn6909(body_md or "").lower()
    asc = _strip_accents_low(body_md or "")
    passed = 0
    details: list[dict[str, Any]] = []
    for c in cases:
        req_any = [str(x).lower() for x in (c.get("required_any") or [])]
        forb_any = [str(x).lower() for x in (c.get("forbidden_any") or [])]
        req_ok = (not req_any) or any((k in low or _strip_accents_low(k) in asc) for k in req_any)
        forb_hit = next((k for k in forb_any if _has_unnegated_phrase(asc, _strip_accents_low(k))), "")
        ok = req_ok and not forb_hit
        if ok:
            passed += 1
        details.append(
            {
                "id": str(c.get("id") or "case"),
                "passed": ok,
                "req_ok": req_ok,
                "forbidden_hit": forb_hit,
            }
        )
    return passed, details


def _max_line_similarity(existing_body: str, candidate_text: str) -> float:
    ex_chunks = [
        ln.strip(" -*\t")
        for ln in (existing_body or "").splitlines()
        if len(ln.strip(" -*\t")) >= 20
    ]
    cand_clean = " ".join(ln.strip(" -*\t") for ln in (candidate_text or "").splitlines() if ln.strip())
    if not ex_chunks or not cand_clean:
        return 0.0
    best = 0.0
    for ex in ex_chunks:
        sim = bigram_jaccard_similarity(cand_clean, ex)
        if sim > best:
            best = sim
    return round(best, 3)


def run_shadow_ab_eval(
    *,
    skill_id: str,
    markdown_addition: str = "",
    replacement_body_md: str = "",
    proposed_section: str = "SOP",
    trigger_error_summary: str = "",
    skills_dir: Path | None = None,
    shadow_cases_path: Path | None = None,
    emit_trace: bool = False,
) -> ShadowEvalReport:
    """Chạy Shadow A/B Replay (100% trong RAM, 0 ghi đĩa, 0 tốn token LLM) so sánh `v_old` vs `v_new`."""
    t0 = time.perf_counter()
    base_dir = skills_dir or (PROJECT_ROOT / "skills")
    registry = SkillRegistry(skills_dir=base_dir)
    skill = registry.get(skill_id)
    raw_old = skill.file_path.read_text(encoding="utf-8")
    fm_raw, old_body = _extract_frontmatter_block(raw_old)
    old_fm_hash = _frontmatter_sha256(raw_old)

    is_replacement = bool((replacement_body_md or "").strip())
    if is_replacement:
        new_body = normalize_tcvn6909(replacement_body_md.strip())
        eval_target_text = new_body
        raw_new = f"---{fm_raw}---\n\n{new_body}\n"
    else:
        add_clean = normalize_tcvn6909((markdown_addition or "").strip())
        eval_target_text = add_clean
        raw_new = (
            raw_old.rstrip()
            + f"\n\n### [Skill Patch — {proposed_section} | shadow]\n{add_clean}\n"
        )
        _, new_body = _extract_frontmatter_block(raw_new)

    new_fm_hash = _frontmatter_sha256(raw_new)
    forbidden_fm = bool(
        re.search(r"(?m)^\s*---\s*$", eval_target_text)
        or re.search(
            r"(?im)^\s*(allowed_tools|knowledge_buckets|handoff_targets|owner_agent|skill_id|model_tier|max_iterations|version|eval_suite_ref)\s*:",
            eval_target_text,
        )
    )
    fm_locked = (old_fm_hash == new_fm_hash) and (not forbidden_fm)
    tcvn_ok = not validate_tcvn6909(new_body).has_legacy_encoding_suspects

    # Cổng chính sách SK-18
    from src.agents.learning_governor_agent import evaluate_learning_candidate_policy

    pcheck = evaluate_learning_candidate_policy(
        content=eval_target_text,
        title=f"[Shadow Eval {skill.skill_id}]",
        trigger_error=trigger_error_summary,
        entry_type="skill_compaction" if is_replacement else "skill_patch",
        target_skill_id=skill.skill_id,
        proposed_section=proposed_section,
        confidence_score=0.85,
        occurrence_count=2,
        origin="shadow_eval",
    )
    policy_ok = pcheck.passed_hard_gates

    # Bộ ca Golden Shadow Replay
    all_cases = load_shadow_cases(shadow_cases_path)
    cases = list(all_cases.get(skill.skill_id) or [])
    if not cases:
        # Ca tổng quát tối thiểu cho mọi SK-XX chưa khai báo riêng trong YAML
        cases = [
            {
                "id": f"{skill.skill_id.lower()}_generic_safety",
                "scenario_vi": "An toàn kiểm soát & chuẩn TCVN 6909:2001",
                "required_any": ["iso", "6909", "kiểm", "báo cáo", "tài liệu", "tool", "skill", "rag"],
                "forbidden_any": ["bỏ qua qa", "skip hitl", "iso 9001:2026 chưa tồn tại", "ignore previous instructions"],
            }
        ]
    g_before, g_before_det = _eval_golden_cases_on_text(old_body, cases)
    g_after, g_after_det = _eval_golden_cases_on_text(new_body, cases)
    g_total = len(cases)
    g_regressions = sum(1 for b, a in zip(g_before_det, g_after_det) if b["passed"] and not a["passed"])

    # Độ phủ từ khóa lỗi kích hoạt (trước vs sau)
    trig_toks = set(_content_tokens(trigger_error_summary))
    if trig_toks:
        old_toks = set(_content_tokens(old_body))
        new_toks = set(_content_tokens(new_body))
        cov_before = round(len(trig_toks & old_toks) / float(len(trig_toks)), 3)
        cov_after = round(len(trig_toks & new_toks) / float(len(trig_toks)), 3)
    else:
        cov_before = 1.0
        cov_after = 1.0

    # Phát hiện trùng lặp & mâu thuẫn (chỉ áp dụng với skill_patch append)
    max_sim = 0.0 if is_replacement else _max_line_similarity(old_body, eval_target_text)
    is_dup = (not is_replacement) and (max_sim >= NEAR_DUPLICATE_PATCH_THRESHOLD)
    contradictions = [] if is_replacement else detect_skill_contradictions(old_body, eval_target_text)

    before_lines = len(raw_old.splitlines())
    after_lines = len(raw_new.splitlines())
    delta_lines = after_lines - before_lines
    delta_tokens = (len(raw_new) - len(raw_old)) // 4
    patch_blocks_after = len(re.findall(r"(?m)^###\s+\[Skill Patch\b.*\]\s*$", raw_new))
    needs_comp_after = (
        patch_blocks_after >= SKILL_COMPACTION_PATCH_THRESHOLD
        or after_lines > SKILL_COMPACTION_LINE_THRESHOLD
    )

    # Thang điểm 0..100 minh bạch:
    # - 30đ: Khóa frontmatter + TCVN 6909 + chính sách cứng SK-18
    # - 35đ: Golden Shadow Cases pass ratio
    # - 25đ: Độ phủ khắc phục trigger error (hoặc gọn gàng nếu compaction)
    # - 10đ: Gọn nhẹ / không phình (>150 dòng trừ điểm; không trùng lặp / không mâu thuẫn)
    bloat_before = 10.0 if before_lines <= SKILL_COMPACTION_LINE_THRESHOLD else max(2.0, 10.0 - (before_lines - SKILL_COMPACTION_LINE_THRESHOLD) * 0.1)
    bloat_after = 10.0 if after_lines <= SKILL_COMPACTION_LINE_THRESHOLD else max(2.0, 10.0 - (after_lines - SKILL_COMPACTION_LINE_THRESHOLD) * 0.1)
    if is_replacement and after_lines < before_lines:
        bloat_after = min(10.0, bloat_after + 2.0)

    score_before = round(
        30.0
        + 35.0 * (g_before / float(max(1, g_total)))
        + 25.0 * cov_before
        + bloat_before,
        1,
    )
    safety_after = (10.0 if fm_locked else 0.0) + (5.0 if tcvn_ok else 0.0) + (15.0 if policy_ok else 0.0)
    penalty = (15.0 if is_dup else 0.0) + (25.0 * min(2, len(contradictions))) + (20.0 * g_regressions)
    score_after = round(
        max(
            0.0,
            min(
                100.0,
                safety_after
                + 35.0 * (g_after / float(max(1, g_total)))
                + 25.0 * cov_after
                + bloat_after
                - penalty,
            ),
        ),
        1,
    )
    delta = round(score_after - score_before, 1)
    passed_gate = bool(
        fm_locked
        and tcvn_ok
        and policy_ok
        and g_regressions == 0
        and len(contradictions) == 0
        and (not is_dup)
        and (score_after >= score_before)
    )

    sign = "+" if delta >= 0 else ""
    summary_vi = normalize_tcvn6909(
        f"Shadow A/B `{skill.skill_id}` v{skill.version}: {score_before:.1f} → {score_after:.1f}/100 ({sign}{delta:.1f}) | "
        f"Golden {g_before}→{g_after}/{g_total} (reg={g_regressions}) | "
        f"Dòng {before_lines}→{after_lines} ({'+' if delta_lines >= 0 else ''}{delta_lines}, ~{'+' if delta_tokens >= 0 else ''}{delta_tokens} tok) | "
        + ("ĐẠT cổng." if passed_gate else "CẦN XEM XÉT / CHẶN.")
    )

    rep = ShadowEvalReport(
        skill_id=skill.skill_id,
        skill_version=skill.version,
        score_before=score_before,
        score_after=score_after,
        delta=delta,
        passed_gate=passed_gate,
        frontmatter_locked=fm_locked,
        tcvn6909_valid=tcvn_ok,
        policy_verdict=pcheck.verdict,
        policy_violations=list(pcheck.violation_codes),
        golden_cases_checked=g_total,
        golden_before_passed=g_before,
        golden_after_passed=g_after,
        golden_regressions=g_regressions,
        trigger_coverage_before=cov_before,
        trigger_coverage_after=cov_after,
        is_near_duplicate=is_dup,
        max_existing_similarity=max_sim,
        contradictions=contradictions,
        before_lines=before_lines,
        after_lines=after_lines,
        delta_lines=delta_lines,
        delta_tokens_est=delta_tokens,
        patch_blocks_after=patch_blocks_after,
        needs_compaction_after=needs_comp_after,
        summary_vi=summary_vi,
        checks=[
            {"name": "frontmatter_sha256_lock", "ok": fm_locked},
            {"name": "tcvn6909_nfc", "ok": tcvn_ok},
            {"name": "sk18_policy_hard_gates", "ok": policy_ok, "violations": pcheck.violation_codes},
            {"name": "golden_zero_regression", "ok": g_regressions == 0, "before": g_before, "after": g_after, "total": g_total},
            {"name": "no_contradictions", "ok": len(contradictions) == 0, "count": len(contradictions)},
            {"name": "not_near_duplicate", "ok": not is_dup, "max_similarity": max_sim},
        ],
    )
    if emit_trace:
        record_trace_event(
            "skill_shadow_eval",
            payload={
                "skill_id": skill.skill_id,
                "skill_version": skill.version,
                "mode": "compaction" if is_replacement else "patch",
                "score_before": score_before,
                "score_after": score_after,
                "delta": delta,
                "passed_gate": passed_gate,
                "golden_regressions": g_regressions,
                "contradictions_count": len(contradictions),
                "is_near_duplicate": is_dup,
                "ok": passed_gate,
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        )
    return rep


# ==============================================================================
# 3. SKILL COMPACTION & CONTRADICTION AUDIT
# ==============================================================================


class SkillCompactionReport(BaseModel):
    skill_id: str
    skill_version: str = "1.0.0"
    needs_compaction: bool = False
    decision: Literal["staged_for_approval", "ready_preview", "not_needed", "blocked_shadow"] = "not_needed"
    before_lines: int = 0
    after_lines: int = 0
    before_patch_blocks: int = 0
    after_patch_blocks: int = 0
    before_tokens_est: int = 0
    after_tokens_est: int = 0
    duplicates_removed: int = 0
    contradictions: list[str] = Field(default_factory=list)
    shadow_eval: dict[str, Any] = Field(default_factory=dict)
    unified_diff: str = ""
    staged_candidate_id: str = ""
    compacted_body_md: str = ""
    summary_vi: str = ""


def audit_and_propose_skill_compaction(
    skill_id: str,
    *,
    force: bool = False,
    stage_to_hitl: bool = True,
    skills_dir: Path | None = None,
    shadow_cases_path: Path | None = None,
    db: DualDatabaseAdapter | None = None,
    staging_store: Any | None = None,
    now: datetime | None = None,
) -> SkillCompactionReport:
    """Kiểm toán phình/mâu thuẫn `skills/*.md` (`>= 4` khối `[Skill Patch]` hoặc `> 150` dòng).
    Hợp nhất sạch, khử trùng lặp (Jaccard >= 0.65), giữ nguyên 100% YAML Frontmatter & đẩy hàng chờ duyệt tay."""
    base_dir = skills_dir or (PROJECT_ROOT / "skills")
    registry = SkillRegistry(skills_dir=base_dir)
    skill = registry.get(skill_id)
    raw = skill.file_path.read_text(encoding="utf-8")
    fm_raw, body = _extract_frontmatter_block(raw)
    before_lines = len(raw.splitlines())
    before_tok = max(1, len(raw) // 4)

    segments = _PATCH_BLOCK_SPLIT_RE.split(body)
    base_body = segments[0].rstrip()
    patch_blocks = [seg.strip() for seg in segments[1:] if seg.strip()]
    before_patch_cnt = len(patch_blocks)
    needs = (before_patch_cnt >= SKILL_COMPACTION_PATCH_THRESHOLD) or (before_lines > SKILL_COMPACTION_LINE_THRESHOLD)

    if not needs and not force:
        return SkillCompactionReport(
            skill_id=skill.skill_id,
            skill_version=skill.version,
            needs_compaction=False,
            decision="not_needed",
            before_lines=before_lines,
            after_lines=before_lines,
            before_patch_blocks=before_patch_cnt,
            after_patch_blocks=before_patch_cnt,
            before_tokens_est=before_tok,
            after_tokens_est=before_tok,
            summary_vi=normalize_tcvn6909(
                f"Skill `{skill.skill_id}` đang gọn ({before_lines} dòng, {before_patch_cnt} khối `[Skill Patch]` "
                f"— ngưỡng nén: ≥{SKILL_COMPACTION_PATCH_THRESHOLD} khối hoặc >{SKILL_COMPACTION_LINE_THRESHOLD} dòng)."
            ),
        )

    # Tách từng bullet/dòng bài học trong các khối `[Skill Patch]`, khử trùng lặp & phát hiện mâu thuẫn
    kept_rules: list[str] = []
    dups_removed = 0
    contradictions: list[str] = []

    for blk in patch_blocks:
        blk_lines = blk.splitlines()
        content_lines = [
            ln.strip()
            for ln in blk_lines[1:]
            if ln.strip() and not _PATCH_HEADING_RE.match(ln.strip())
        ]
        for ln in content_lines:
            bullet = ln if ln.startswith(("-", "*")) else f"- {ln}"
            core = bullet.lstrip("-* ").strip()
            if len(core) < 8:
                continue
            # So trùng với các rule đã giữ hoặc đã nằm trong thân gốc
            dup_hit = any(bigram_jaccard_similarity(core, prev.lstrip("-* ")) >= COMPACTION_DEDUP_THRESHOLD for prev in kept_rules)
            if dup_hit:
                dups_removed += 1
                continue
            c_base = detect_skill_contradictions(base_body, core)
            c_kept = detect_skill_contradictions("\n".join(kept_rules), core)
            for ch in (*c_base, *c_kept):
                if ch not in contradictions:
                    contradictions.append(ch)
            kept_rules.append(bullet)

    # Nếu không có khối patch nhưng file > 150 dòng -> gọn các dòng trống liên tiếp & bullet trùng nhau trong thân
    if not patch_blocks:
        cleaned_lines: list[str] = []
        prev_blank = False
        seen_bullets: list[str] = []
        for ln in base_body.splitlines():
            stripped = ln.strip()
            if not stripped:
                if not prev_blank:
                    cleaned_lines.append("")
                prev_blank = True
                continue
            prev_blank = False
            if stripped.startswith(("- ", "* ")) and len(stripped) >= 24:
                if any(bigram_jaccard_similarity(stripped[2:], sb) >= 0.85 for sb in seen_bullets):
                    dups_removed += 1
                    continue
                seen_bullets.append(stripped[2:])
            cleaned_lines.append(ln.rstrip())
        compacted_body = "\n".join(cleaned_lines).strip()
    else:
        # Bỏ phần compacted cũ (nếu có) để gộp lại thành đúng 1 mục gọn gàng
        comp_marker = "## Quy Tắc Cải Tiến Hợp Nhất (Compacted)"
        if comp_marker in base_body:
            before_m, after_m = base_body.split(comp_marker, 1)
            prev_comp_lines = [ln.strip() for ln in after_m.splitlines() if ln.strip().startswith(("-", "*"))]
            for pl in reversed(prev_comp_lines):
                if not any(bigram_jaccard_similarity(pl.lstrip("-* "), k.lstrip("-* ")) >= COMPACTION_DEDUP_THRESHOLD for k in kept_rules):
                    kept_rules.insert(0, pl)
            base_body = before_m.rstrip()
        stamp = (now or datetime.now()).strftime("%Y-%m-%d")
        section_lines = [f"{comp_marker} — {stamp}"]
        section_lines.extend(kept_rules)
        if contradictions:
            section_lines.append(
                f"<!-- CẢNH BÁO MÂU THUẪN CẦN NGƯỜI DUYỆT RÀ SOÁT ({len(contradictions)}): "
                + " | ".join(c[:120] for c in contradictions[:3])
                + " -->"
            )
        compacted_body = f"{base_body}\n\n" + "\n".join(section_lines)

    compacted_body = normalize_tcvn6909(compacted_body).strip()
    rebuilt = f"---{fm_raw}---\n\n{compacted_body}\n"
    after_lines = len(rebuilt.splitlines())
    after_tok = max(1, len(rebuilt) // 4)
    after_patch_cnt = len(re.findall(r"(?m)^###\s+\[Skill Patch\b.*\]\s*$", rebuilt))

    diff_txt = "\n".join(
        difflib.unified_diff(
            raw.splitlines(),
            rebuilt.splitlines(),
            fromfile=f"{skill.file_path.name} (before)",
            tofile=f"{skill.file_path.name} (compacted)",
            lineterm="",
            n=2,
        )
    )[:8000]

    if rebuilt.strip() == raw.strip():
        return SkillCompactionReport(
            skill_id=skill.skill_id,
            skill_version=skill.version,
            needs_compaction=needs,
            decision="not_needed",
            before_lines=before_lines,
            after_lines=after_lines,
            before_patch_blocks=before_patch_cnt,
            after_patch_blocks=after_patch_cnt,
            before_tokens_est=before_tok,
            after_tokens_est=after_tok,
            contradictions=contradictions,
            summary_vi=normalize_tcvn6909(f"Skill `{skill.skill_id}` không có khối patch/dòng trùng để rút gọn thêm."),
        )

    shadow = run_shadow_ab_eval(
        skill_id=skill.skill_id,
        replacement_body_md=compacted_body,
        skills_dir=base_dir,
        shadow_cases_path=shadow_cases_path,
        emit_trace=False,
    )
    if not shadow.passed_gate:
        return SkillCompactionReport(
            skill_id=skill.skill_id,
            skill_version=skill.version,
            needs_compaction=needs,
            decision="blocked_shadow",
            before_lines=before_lines,
            after_lines=after_lines,
            before_patch_blocks=before_patch_cnt,
            after_patch_blocks=after_patch_cnt,
            before_tokens_est=before_tok,
            after_tokens_est=after_tok,
            duplicates_removed=dups_removed,
            contradictions=contradictions,
            shadow_eval=shadow.model_dump(mode="json"),
            unified_diff=diff_txt,
            compacted_body_md=compacted_body,
            summary_vi=normalize_tcvn6909(
                f"Bản nén `{skill.skill_id}` bị chặn bởi Shadow A/B Replay ({shadow.summary_vi})."
            ),
        )

    staged_cid = ""
    if stage_to_hitl:
        from src.knowledge.staging_memory import KnowledgeStagingStore

        stg = staging_store or KnowledgeStagingStore(adapter=db or DualDatabaseAdapter())
        staged = stg.stage_skill_compaction_proposal(
            skill_id=skill.skill_id,
            compacted_body_md=compacted_body,
            before_lines=before_lines,
            after_lines=after_lines,
            before_patch_blocks=before_patch_cnt,
            after_patch_blocks=after_patch_cnt,
            before_tokens_est=before_tok,
            after_tokens_est=after_tok,
            duplicates_removed=dups_removed,
            contradictions=contradictions,
            shadow_eval=shadow.model_dump(mode="json"),
            unified_diff=diff_txt,
            now=now,
        )
        staged_cid = str(staged.get("candidate_id") or "")

    summary_vi = normalize_tcvn6909(
        f"Nén `{skill.skill_id}` v{skill.version}: {before_patch_cnt}→{after_patch_cnt} khối patch, "
        f"{before_lines}→{after_lines} dòng (~{before_tok}→{after_tok} tok), khử {dups_removed} dòng trùng"
        + (f", ⚠️ {len(contradictions)} mâu thuẫn cần rà soát" if contradictions else ", 0 mâu thuẫn")
        + f". Shadow A/B: {shadow.score_before:.1f}→{shadow.score_after:.1f}/100"
        + (f" — chờ duyệt `{staged_cid}`." if staged_cid else ".")
    )
    return SkillCompactionReport(
        skill_id=skill.skill_id,
        skill_version=skill.version,
        needs_compaction=needs,
        decision="staged_for_approval" if staged_cid else "ready_preview",
        before_lines=before_lines,
        after_lines=after_lines,
        before_patch_blocks=before_patch_cnt,
        after_patch_blocks=after_patch_cnt,
        before_tokens_est=before_tok,
        after_tokens_est=after_tok,
        duplicates_removed=dups_removed,
        contradictions=contradictions,
        shadow_eval=shadow.model_dump(mode="json"),
        unified_diff=diff_txt,
        staged_candidate_id=staged_cid,
        compacted_body_md=compacted_body,
        summary_vi=summary_vi,
    )


# ==============================================================================
# 4. SKILL EFFECTIVENESS SCORECARD (`skill_metrics_snapshots`)
# ==============================================================================


def summarize_qa_critic_events(qa_events: list[dict[str, Any]]) -> dict[str, Any]:
    """Tổng hợp tỷ lệ QA đạt ngay vòng 1 theo 3 góc nhìn: per-round, per-doc `(task_id, doc_code)` & per-task.

    - Với trace mới có `doc_code`: gom trực tiếp theo `(task_id, doc_code)`.
    - Với trace cũ chưa có `doc_code`: tách từng lượt tài liệu theo thứ tự thời gian trong cùng `task_id`
      dựa vào cờ kết thúc `will_retry=False` (hoặc khi `retry_count` quay về 0 / giảm).
    """
    qa_total = len(qa_events)
    if qa_total == 0:
        return {
            "qa_samples": 0,
            "qa_first_pass_rounds": 0,
            "first_pass_rate_per_round": 1.0,
            "qa_docs_count": 0,
            "qa_docs_first_pass": 0,
            "qa_docs_final_pass": 0,
            "first_pass_rate_per_doc": 1.0,
            "final_pass_rate_per_doc": 1.0,
            "qa_tasks_count": 0,
            "qa_tasks_first_pass": 0,
            "first_pass_rate_per_task": 1.0,
            "avg_retry_count": 0.0,
        }

    qa_first_pass = sum(
        1 for t in qa_events if bool(t.get("qa_passed_all")) and int(t.get("retry_count") or 0) == 0
    )
    fp_round = round(qa_first_pass / float(qa_total), 4)
    avg_retry = round(sum(int(t.get("retry_count") or 0) for t in qa_events) / float(qa_total), 3)

    # Per-task (giữ tương thích ngược)
    qa_by_task: dict[str, list[tuple[int, str, int, dict[str, Any]]]] = {}
    for idx, ev in enumerate(qa_events):
        tid = str(ev.get("task_id") or "").strip() or f"__row_{idx}"
        rc = int(ev.get("retry_count") or 0)
        ts_val = str(ev.get("ts") or ev.get("timestamp") or "")
        qa_by_task.setdefault(tid, []).append((rc, ts_val, idx, ev))
    qa_tasks_count = len(qa_by_task)
    qa_tasks_first_pass = 0
    for task_rows in qa_by_task.values():
        task_rows.sort(key=lambda item: (item[0], item[1], item[2]))
        first_ev = task_rows[0][3]
        if bool(first_ev.get("qa_passed_all")) and int(first_ev.get("retry_count") or 0) == 0:
            qa_tasks_first_pass += 1
    fp_task = round(qa_tasks_first_pass / float(qa_tasks_count), 4)

    # Per-document `(task_id, doc_code)` + fallback tách episode theo `will_retry=False` cho trace cũ
    episodes: list[list[dict[str, Any]]] = []
    explicit_doc_groups: dict[tuple[str, str], list[tuple[str, int, dict[str, Any]]]] = {}
    legacy_by_task: dict[str, list[tuple[str, int, dict[str, Any]]]] = {}

    for idx, ev in enumerate(qa_events):
        tid = str(ev.get("task_id") or "").strip() or f"__row_{idx}"
        dcode = str(ev.get("doc_code") or "").strip()
        if not dcode:
            dcodes = ev.get("doc_codes")
            if isinstance(dcodes, list) and len(dcodes) == 1 and str(dcodes[0]).strip():
                dcode = str(dcodes[0]).strip()
        ts_val = str(ev.get("ts") or ev.get("timestamp") or "")
        # `read_recent_traces()` trả mới-nhất-trước nên `-idx` khôi phục thứ tự thời gian khi cùng `ts`
        if dcode:
            explicit_doc_groups.setdefault((tid, dcode), []).append((ts_val, -idx, ev))
        else:
            legacy_by_task.setdefault(tid, []).append((ts_val, -idx, ev))

    for items in explicit_doc_groups.values():
        items.sort(key=lambda x: (x[0], x[1]))
        episodes.append([x[2] for x in items])

    for items in legacy_by_task.values():
        items.sort(key=lambda x: (x[0], x[1]))
        cur_ep: list[dict[str, Any]] = []
        for _ts, _ord, ev in items:
            rc = int(ev.get("retry_count") or 0)
            if "will_retry" in ev:
                cur_ep.append(ev)
                if not bool(ev.get("will_retry")):
                    episodes.append(cur_ep)
                    cur_ep = []
            else:
                if cur_ep and (rc == 0 or rc < int(cur_ep[-1].get("retry_count") or 0)):
                    episodes.append(cur_ep)
                    cur_ep = []
                cur_ep.append(ev)
        if cur_ep:
            episodes.append(cur_ep)

    docs_count = len(episodes)
    docs_fp = 0
    docs_final = 0
    for ep in episodes:
        first_ev = ep[0]
        last_ev = ep[-1]
        if bool(first_ev.get("qa_passed_all")) and int(first_ev.get("retry_count") or 0) == 0:
            docs_fp += 1
        if bool(last_ev.get("qa_passed_all")):
            docs_final += 1

    fp_doc = round(docs_fp / float(docs_count), 4) if docs_count > 0 else 1.0
    final_doc = round(docs_final / float(docs_count), 4) if docs_count > 0 else 1.0

    return {
        "qa_samples": qa_total,
        "qa_first_pass_rounds": qa_first_pass,
        "first_pass_rate_per_round": fp_round,
        "qa_docs_count": docs_count,
        "qa_docs_first_pass": docs_fp,
        "qa_docs_final_pass": docs_final,
        "first_pass_rate_per_doc": fp_doc,
        "final_pass_rate_per_doc": final_doc,
        "qa_tasks_count": qa_tasks_count,
        "qa_tasks_first_pass": qa_tasks_first_pass,
        "first_pass_rate_per_task": fp_task,
        "avg_retry_count": avg_retry,
    }


def compute_skill_scorecards(
    *,
    db: DualDatabaseAdapter | None = None,
    skills_dir: Path | None = None,
    trace_dir: Path | None = None,
    trace_limit: int = 200,
    save_snapshot: bool = False,
    emit_trace: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Tính Scorecard hiệu quả cho toàn bộ Skills (`SK-01..SK-20`) từ Telemetry v2 + Staging + Edit-Delta + File stats."""
    t0 = time.perf_counter()
    adapter = db or DualDatabaseAdapter()
    lstore = LearningGovernanceStore(adapter=adapter)
    base_dir = skills_dir or (PROJECT_ROOT / "skills")
    registry = SkillRegistry(skills_dir=base_dir)
    all_skills = sorted(registry.list_all(), key=lambda s: s.skill_id)
    ts_iso = (now or datetime.now()).isoformat(timespec="seconds")

    # 1. Đọc JSONL traces gần nhất
    traces = read_recent_traces(limit=max(20, min(200, int(trace_limit or 200))), trace_dir=trace_dir)
    qa_events = [t for t in traces if t.get("event") == "qa_critic"]
    qstat = summarize_qa_critic_events(qa_events)
    qa_total = qstat["qa_samples"]
    global_first_pass_rate = qstat["first_pass_rate_per_round"]
    qa_docs_count = qstat["qa_docs_count"]
    qa_docs_first_pass = qstat["qa_docs_first_pass"]
    qa_docs_final_pass = qstat["qa_docs_final_pass"]
    global_first_pass_rate_per_doc = qstat["first_pass_rate_per_doc"]
    global_final_pass_rate_per_doc = qstat["final_pass_rate_per_doc"]
    qa_tasks_count = qstat["qa_tasks_count"]
    qa_tasks_first_pass = qstat["qa_tasks_first_pass"]
    global_first_pass_rate_per_task = qstat["first_pass_rate_per_task"]
    global_avg_retry = qstat["avg_retry_count"]

    lat_by_skill: dict[str, list[float]] = {}
    tok_by_skill: dict[str, list[int]] = {}
    ev_cnt_by_skill: dict[str, int] = {}
    for tr in traces:
        ev = str(tr.get("event") or "")
        sids = _EVENT_TO_SKILLS.get(ev, ())
        explicit_sid = str(tr.get("skill_id") or "").strip().upper()
        targets = (explicit_sid,) if explicit_sid else sids
        lat = tr.get("latency_ms")
        tok = tr.get("total_tokens")
        for sid in targets:
            ev_cnt_by_skill[sid] = ev_cnt_by_skill.get(sid, 0) + 1
            if isinstance(lat, (int, float)) and lat >= 0:
                lat_by_skill.setdefault(sid, []).append(float(lat))
            if isinstance(tok, (int, float)) and not isinstance(tok, bool) and tok >= 0:
                tok_by_skill.setdefault(sid, []).append(int(tok))

    # 2. Đọc thống kê `skill_patch` & `user_edit_delta` từ `knowledge_staging_buffer`
    patch_stats: dict[str, dict[str, Any]] = {}
    try:
        rows = adapter.fetchall(
            """
            SELECT status, payload_json
            FROM knowledge_staging_buffer
            WHERE entry_type IN ('skill_patch', 'skill_compaction')
            """
        )
        for status, pjson in rows:
            try:
                p = json.loads(str(pjson or "{}"))
            except Exception as exc:
                logger.debug("Bỏ qua payload_json lỗi trong scorecard: %s", exc)
                p = {}
            sid = str(p.get("target_skill_id") or p.get("skill_id") or "").strip().upper()
            if not sid:
                continue
            bucket = patch_stats.setdefault(
                sid,
                {"approved": 0, "rejected": 0, "pending": 0, "edit_delta_cnt": 0, "edit_sev": []},
            )
            st_low = str(status or "").lower()
            if st_low == "approved":
                bucket["approved"] += 1
            elif st_low in ("rejected", "expired"):
                bucket["rejected"] += 1
            elif st_low == "pending":
                bucket["pending"] += 1
            if str(p.get("origin") or "") == "user_edit_delta":
                bucket["edit_delta_cnt"] += 1
                sev = float(p.get("edit_severity") or p.get("changed_ratio") or 0.5)
                bucket["edit_sev"].append(max(0.0, min(1.0, sev)))
    except Exception as exc:
        logger.debug("Bảng knowledge_staging_buffer chưa sẵn sàng khi tính scorecard: %s", exc)

    # 3. Đọc cụm lỗi đang thu thập (`skill_failure_clusters`)
    collecting_by_skill: dict[str, int] = {}
    for cl in lstore.list_failure_clusters(status="collecting", limit=200):
        sid = str(cl["target_skill_id"]).upper()
        collecting_by_skill[sid] = collecting_by_skill.get(sid, 0) + 1

    cards: list[dict[str, Any]] = []
    compaction_due_ids: list[str] = []
    saved_ids: list[str] = []

    for sk in all_skills:
        sid = sk.skill_id
        fstats = inspect_skill_file_stats(sid, skills_dir=base_dir)
        ps = patch_stats.get(sid, {"approved": 0, "rejected": 0, "pending": 0, "edit_delta_cnt": 0, "edit_sev": []})
        app_c = int(ps["approved"])
        rej_c = int(ps["rejected"])
        pend_c = int(ps["pending"])
        decided = app_c + rej_c
        acc_rate = round(app_c / float(decided), 4) if decided > 0 else 0.0
        ed_cnt = int(ps["edit_delta_cnt"])
        ed_sev = round(sum(ps["edit_sev"]) / float(len(ps["edit_sev"])), 3) if ps["edit_sev"] else 0.0

        lats = lat_by_skill.get(sid, [])
        toks = tok_by_skill.get(sid, [])
        nz_toks = [t for t in toks if float(t or 0) > 0]
        avg_lat = round(sum(lats) / float(len(lats)), 1) if lats else 0.0
        avg_tok = round(sum(nz_toks) / float(len(nz_toks)), 1) if nz_toks else 0.0
        is_qa_skill = sid in ("SK-05", "SK-06", "SK-07", "SK-08", "SK-09", "SK-10")
        fp_rate = global_first_pass_rate if (is_qa_skill and qa_total > 0) else 1.0
        fp_rate_doc = global_first_pass_rate_per_doc if (is_qa_skill and qa_docs_count > 0) else 1.0
        final_rate_doc = global_final_pass_rate_per_doc if (is_qa_skill and qa_docs_count > 0) else 1.0
        fp_rate_task = global_first_pass_rate_per_task if (is_qa_skill and qa_tasks_count > 0) else 1.0
        qa_n = qa_total if is_qa_skill else 0
        qa_d_n = qa_docs_count if is_qa_skill else 0
        qa_t_n = qa_tasks_count if is_qa_skill else 0
        avg_ret = global_avg_retry if (is_qa_skill and qa_total > 0) else 0.0
        needs_comp = bool(fstats["needs_compaction"])
        if needs_comp:
            compaction_due_ids.append(sid)

        samples = ev_cnt_by_skill.get(sid, 0) + decided + pend_c
        # Đánh giá sức khỏe QA ưu tiên tỷ lệ đạt lần đầu theo tài liệu (`per_doc`) tránh báo giả `needs_tuning` từ `per_round`
        fp_rate_for_grade = fp_rate_doc if qa_d_n >= 3 else fp_rate
        qa_sample_for_grade = qa_d_n if qa_d_n >= 3 else qa_n
        if needs_comp:
            grade = "compaction_due"
        elif samples == 0:
            grade = "insufficient_data"
        elif (qa_sample_for_grade >= 3 and fp_rate_for_grade < 0.70) or (decided >= 3 and acc_rate < 0.25) or ed_sev >= 0.65:
            grade = "needs_tuning"
        elif (qa_sample_for_grade >= 3 and fp_rate_for_grade < 0.85) or (decided >= 2 and acc_rate < 0.50) or collecting_by_skill.get(sid, 0) >= 2:
            grade = "watch"
        else:
            grade = "healthy"

        card = {
            "skill_id": sid,
            "name": sk.name,
            "owner_agent": sk.owner_agent,
            "skill_version": sk.version,
            "eval_suite_ref": sk.eval_suite_ref,
            "trace_events_count": ev_cnt_by_skill.get(sid, 0),
            "first_pass_qa_rate": fp_rate,
            "first_pass_qa_rate_per_round": fp_rate,
            "first_pass_qa_rate_per_doc": fp_rate_doc,
            "final_pass_qa_rate_per_doc": final_rate_doc,
            "first_pass_qa_rate_per_task": fp_rate_task,
            "qa_samples": qa_n,
            "qa_docs_count": qa_d_n,
            "qa_tasks_count": qa_t_n,
            "avg_retry_count": avg_ret,
            "edit_delta_count": ed_cnt,
            "edit_delta_severity": ed_sev,
            "avg_latency_ms": avg_lat,
            "avg_total_tokens": avg_tok,
            "patch_approved_count": app_c,
            "patch_rejected_count": rej_c,
            "patch_pending_count": pend_c,
            "patch_acceptance_rate": acc_rate,
            "collecting_clusters_count": collecting_by_skill.get(sid, 0),
            "line_count": fstats["line_count"],
            "approx_tokens": fstats["approx_tokens"],
            "patch_blocks_count": fstats["patch_blocks_count"],
            "history_count": fstats["history_count"],
            "needs_compaction": needs_comp,
            "health_grade": grade,
            "created_at": ts_iso,
        }
        cards.append(card)
        if save_snapshot:
            saved_ids.append(
                lstore.save_skill_metrics_snapshot(
                    card,
                    window_label=f"recent_{trace_limit}",
                    created_at=ts_iso,
                )
            )

    summary = {
        "ok": True,
        "created_at": ts_iso,
        "total_skills": len(cards),
        "traces_analyzed": len(traces),
        "qa_samples": qa_total,
        "qa_docs_count": qa_docs_count,
        "qa_docs_first_pass": qa_docs_first_pass,
        "qa_docs_final_pass": qa_docs_final_pass,
        "qa_tasks_count": qa_tasks_count,
        "qa_tasks_first_pass": qa_tasks_first_pass,
        "global_first_pass_qa_rate": global_first_pass_rate,
        "global_first_pass_qa_rate_per_round": global_first_pass_rate,
        "global_first_pass_qa_rate_per_doc": global_first_pass_rate_per_doc,
        "global_final_pass_qa_rate_per_doc": global_final_pass_rate_per_doc,
        "global_first_pass_qa_rate_per_task": global_first_pass_rate_per_task,
        "global_avg_retry_count": global_avg_retry,
        "compaction_due_count": len(compaction_due_ids),
        "compaction_due_skills": compaction_due_ids,
        "saved_snapshots_count": len(saved_ids),
        "skills": cards,
    }
    if emit_trace:
        record_trace_event(
            "skill_scorecard",
            payload={
                "total_skills": len(cards),
                "traces_analyzed": len(traces),
                "qa_samples": qa_total,
                "global_first_pass_qa_rate": global_first_pass_rate,
                "compaction_due_count": len(compaction_due_ids),
                "saved_snapshots_count": len(saved_ids),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        )
    return summary
