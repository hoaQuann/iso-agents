"""Agent 14: Python Tool Optimizer & Auto-Repair Agent (Skill SK-19 — Pha 2).

Vận hành trong Evolution Plane (an toàn tuyệt đối trong Sandbox cô lập, KHÔNG sửa mã nguồn lõi `src/`/`api/`):
1. **Repair-on-Failure:** đọc `tool_failure_events` (đã ẩn PII), sinh regression test tái hiện lỗi,
   tạo bản `candidate_repair` (LLM structured tối đa 2 vòng hoặc mã đề xuất trực tiếp), chạy 100% test cũ + test mới.
2. **Champion vs Challenger:** benchmark lặp `N=5` vòng trong Sandbox; CHỈ đẩy vào `knowledge_staging_buffer`
   (`entry_type='tool_upgrade'`) sau khi vượt cổng `SK-18` nếu pass 100% hồi quy VÀ thắng ít nhất 1 tiêu chí:
   - Vá được `>= 1` edge case / lỗi thật (hoặc tool đang `quarantined`), HOẶC
   - Giảm `p50_ms >= 20%` (với `champion.p50_ms >= 0.05 ms`), HOẶC
   - Giảm `ast_complexity` hoặc `ast_loc >= 15%` mà không chậm hơn (`<= +10%`).
3. **Anti-Runaway Invariant:** trần cứng `MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY = 2` (lưu bền vững trong DB),
   KHÔNG tự ghi đè Champion đang chạy khi chưa qua con người duyệt tay.
"""

from __future__ import annotations

from datetime import datetime
import difflib
import json
import logging
import re
import time
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from src.core.llm_router import GeminiRouter, get_chat_router
from src.core.skill_loader import get_skill_registry
from src.core.state import HandoffMessage
from src.core.telemetry import record_trace_event
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.staging_memory import KnowledgeStagingStore
from src.tools.python_tool_vault import (
    PythonToolVault,
    _has_top_level_run_fn,
    compute_python_ast_metrics,
)
from src.tools.sandbox_executor import validate_code_ast_safety

logger = logging.getLogger("iso_agent.python_tool_optimizer")

MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY = 2
MIN_SPEEDUP_GAIN_RATIO = 0.20      # Challenger nhanh hơn >= 20% (p50 <= 0.80 * champ_p50)
MIN_AST_REDUCTION_RATIO = 0.15     # Giảm LOC hoặc cyclomatic complexity >= 15%
MAX_LATENCY_REGRESSION_RATIO = 1.10  # Không chậm quá +10% khi thắng bằng độ gọn AST
MIN_BASELINE_MS_FOR_SPEEDUP = 0.05  # Ngưỡng chống nhiễu đồng hồ khi hàm chạy < 50 micro-giây


class _LLMToolRepairProposal(BaseModel):
    """Đầu ra có cấu trúc khi nhờ LLM viết bản vá cho tool bị lỗi/quarantined."""

    root_cause_vi: str = Field(..., description="Nguyên nhân gốc ngắn gọn gây lỗi (tiếng Việt).")
    change_reason_vi: str = Field(..., description="Tóm tắt cách sửa ngắn gọn, rõ ràng (1–2 câu).")
    fixed_code: str = Field(..., description="Toàn bộ mã Python sạch chứa hàm `def run(data):` tuân thủ AST Whitelist.")


class ToolBenchmarkSnapshot(BaseModel):
    ok: bool = False
    ast_safe: bool = True
    tests_passed: int = 0
    tests_total: int = 0
    pass_rate: float = 0.0
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    ast_loc: int = 0
    ast_complexity: int = 1
    error: str = ""
    test_results: list[dict[str, Any]] = Field(default_factory=list)


EvolutionDecision = Literal[
    "staged_for_approval",
    "rejected_no_gain",
    "rejected_regression",
    "rejected_ast",
    "rejected_policy",
    "quota_exceeded",
    "needs_manual_patch",
    "healthy_no_action",
    "not_found",
]


class ToolEvolutionReport(BaseModel):
    report_id: str = Field(default_factory=lambda: f"OPT-{uuid4().hex[:8].upper()}")
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    mode: Literal["repair_on_failure", "champion_vs_challenger", "inspect"] = "champion_vs_challenger"
    tool_name: str
    champion_version: int = 0
    champion_status: str = ""
    candidate_version: int = 0
    candidate_version_id: str = ""
    decision: EvolutionDecision = "rejected_no_gain"
    winning_criteria: list[str] = Field(default_factory=list)
    champion_bench: ToolBenchmarkSnapshot = Field(default_factory=ToolBenchmarkSnapshot)
    challenger_bench: ToolBenchmarkSnapshot = Field(default_factory=ToolBenchmarkSnapshot)
    regression_tests_added: int = 0
    generated_regression_tests: list[dict[str, Any]] = Field(default_factory=list)
    unified_diff: str = ""
    staged_candidate_id: str = ""
    governor_verdict: str = ""
    governor_violations: list[str] = Field(default_factory=list)
    attempts_today: int = 0
    daily_limit: int = MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY
    llm_rounds_used: int = 0
    summary_vi: str = ""
    handoff_message: dict[str, Any] = Field(default_factory=dict)


def _strip_code_fence(text: str) -> str:
    cleaned = (text or "").strip()
    m = re.match(r"^```(?:python|py)?\s*\r?\n([\s\S]*?)\r?\n```\s*$", cleaned, flags=re.IGNORECASE)
    return m.group(1).strip() if m else cleaned


def _build_unified_diff(tool_name: str, old_ver: int, old_code: str, new_code: str, new_label: str = "challenger") -> str:
    diff_lines = list(
        difflib.unified_diff(
            (old_code or "").splitlines(),
            (new_code or "").splitlines(),
            fromfile=f"{tool_name}_v{old_ver}.py",
            tofile=f"{tool_name}_{new_label}.py",
            lineterm="",
            n=3,
        )
    )
    txt = "\n".join(diff_lines)
    return txt[:8000] + ("\n... [diff đã cắt gọn]" if len(txt) > 8000 else "")


def _merge_unique_test_cases(
    base_cases: list[dict[str, Any]],
    extra_cases: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], int]:
    """Gộp `base_cases` và `extra_cases`, loại trùng theo `(input, expected_exact, expected_contains, expected_keys)`."""
    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for tc in list(base_cases or []):
        if not isinstance(tc, dict):
            continue
        sig = json.dumps(
            {
                "input": tc.get("input") or {},
                "expected_exact": tc.get("expected_exact"),
                "expected_contains": tc.get("expected_contains") or {},
                "expected_keys": sorted(str(k) for k in (tc.get("expected_keys") or [])),
            },
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )
        if sig not in seen:
            seen.add(sig)
            merged.append(dict(tc))

    added = 0
    for idx, tc in enumerate(list(extra_cases or []), start=1):
        if not isinstance(tc, dict):
            continue
        norm_tc = dict(tc)
        norm_tc.setdefault("name", f"regression_{idx}")
        if not isinstance(norm_tc.get("input"), dict):
            norm_tc["input"] = {}
        sig = json.dumps(
            {
                "input": norm_tc.get("input") or {},
                "expected_exact": norm_tc.get("expected_exact"),
                "expected_contains": norm_tc.get("expected_contains") or {},
                "expected_keys": sorted(str(k) for k in (norm_tc.get("expected_keys") or [])),
            },
            sort_keys=True,
            ensure_ascii=False,
            default=str,
        )
        if sig not in seen:
            seen.add(sig)
            merged.append(norm_tc)
            added += 1
    return merged[:20], added


def _bench_to_snapshot(raw: dict[str, Any]) -> ToolBenchmarkSnapshot:
    return ToolBenchmarkSnapshot(
        ok=bool(raw.get("ok", False)),
        ast_safe=bool(raw.get("ast_safe", True)),
        tests_passed=int(raw.get("tests_passed", 0) or 0),
        tests_total=int(raw.get("tests_total", 0) or 0),
        pass_rate=float(raw.get("pass_rate", 0.0) or 0.0),
        p50_ms=float(raw.get("p50_ms", 0.0) or 0.0),
        p95_ms=float(raw.get("p95_ms", 0.0) or 0.0),
        ast_loc=int(raw.get("ast_loc", 0) or 0),
        ast_complexity=int(raw.get("ast_complexity", 1) or 1),
        error=str(raw.get("error") or ""),
        test_results=list(raw.get("test_results") or []),
    )


def generate_regression_tests_from_failures(
    tool_name: str,
    *,
    vault: PythonToolVault | None = None,
    db: DualDatabaseAdapter | None = None,
    max_cases: int = 3,
    expected_keys: list[str] | None = None,
    expected_contains: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Sinh tối đa `max_cases` regression test cases từ `tool_failure_events` (đã ẩn PII, khử trùng input)."""
    v = vault or PythonToolVault(adapter=db or DualDatabaseAdapter())
    events = v.list_failure_events(tool_name, limit=30)
    out: list[dict[str, Any]] = []
    seen_inputs: set[str] = set()
    cap = max(1, min(6, int(max_cases or 3)))

    for ev in events:
        inp = ev.get("sanitized_input")
        if not isinstance(inp, dict) or inp.get("_truncated"):
            continue
        sig = json.dumps(inp, sort_keys=True, ensure_ascii=False, default=str)
        if sig in seen_inputs:
            continue
        seen_inputs.add(sig)
        err_slug = re.sub(r"[^a-z0-9]+", "_", str(ev.get("error_type") or "err").lower()).strip("_")[:20] or "err"
        tc: dict[str, Any] = {
            "name": f"reg_{err_slug}_{len(out) + 1}",
            "input": inp,
        }
        if expected_keys:
            tc["expected_keys"] = list(expected_keys)
        if expected_contains:
            tc["expected_contains"] = dict(expected_contains)
        out.append(tc)
        if len(out) >= cap:
            break
    return out


def _evaluate_winning_criteria(
    *,
    champion_status: str,
    champ_base: ToolBenchmarkSnapshot,
    champ_combined: ToolBenchmarkSnapshot,
    chall_base: ToolBenchmarkSnapshot,
    chall_combined: ToolBenchmarkSnapshot,
    same_code: bool,
) -> list[str]:
    """Trả về danh sách tiêu chí thắng rõ rệt của Challenger so với Champion (chỉ xét khi Challenger pass 100%)."""
    if not chall_combined.ok or not chall_base.ok:
        return []
    wins: list[str] = []

    if champion_status == "quarantined" and not same_code:
        wins.append("recovers_quarantined_tool")
    if champ_combined.tests_passed < champ_combined.tests_total and chall_combined.tests_passed == chall_combined.tests_total:
        fixed_n = chall_combined.tests_passed - champ_combined.tests_passed
        wins.append(f"fixes_edge_cases(+{fixed_n})")

    if (
        not same_code
        and champ_base.ok
        and champ_base.p50_ms >= MIN_BASELINE_MS_FOR_SPEEDUP
        and chall_base.p50_ms <= champ_base.p50_ms * (1.0 - MIN_SPEEDUP_GAIN_RATIO)
    ):
        pct = round((1.0 - chall_base.p50_ms / champ_base.p50_ms) * 100.0, 1)
        wins.append(f"faster_p50(-{pct}%)")

    not_slower = (
        champ_base.p50_ms < MIN_BASELINE_MS_FOR_SPEEDUP
        or chall_base.p50_ms <= champ_base.p50_ms * MAX_LATENCY_REGRESSION_RATIO
    )
    if not same_code and not_slower:
        comp_reduced = (
            champ_base.ast_complexity > 1
            and chall_base.ast_complexity <= champ_base.ast_complexity * (1.0 - MIN_AST_REDUCTION_RATIO)
        )
        loc_reduced = (
            champ_base.ast_loc > 3
            and chall_base.ast_loc <= champ_base.ast_loc * (1.0 - MIN_AST_REDUCTION_RATIO)
        )
        if comp_reduced:
            pct_c = round((1.0 - chall_base.ast_complexity / champ_base.ast_complexity) * 100.0, 1)
            wins.append(f"lower_ast_complexity(-{pct_c}%)")
        elif loc_reduced:
            pct_l = round((1.0 - chall_base.ast_loc / champ_base.ast_loc) * 100.0, 1)
            wins.append(f"lower_ast_loc(-{pct_l}%)")

    return wins


def _emit_handoff_and_trace(
    report: ToolEvolutionReport,
    *,
    t0: float,
    emit_trace: bool,
    token_delta: dict[str, int] | None = None,
    provider: str = "",
    model: str = "",
) -> ToolEvolutionReport:
    tok = token_delta or {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    handoff = HandoffMessage(
        task_id=report.report_id,
        from_agent="python_tool_optimizer_agent",
        to_agent="boss_agent",
        skill_used="SK-19",
        status="input-required" if report.decision == "staged_for_approval" else "completed",
        summary_vi=report.summary_vi,
        issues=(
            [f"Chờ duyệt `{report.staged_candidate_id}`: nâng cấp `{report.tool_name}` v{report.champion_version} → v{report.candidate_version}"]
            if report.staged_candidate_id
            else ([report.challenger_bench.error] if report.challenger_bench.error else [])
        ),
    )
    report.handoff_message = handoff.model_dump(mode="json")
    if emit_trace:
        trace_payload: dict[str, Any] = {
            "report_id": report.report_id,
            "mode": report.mode,
            "tool_name": report.tool_name,
            "champion_version": report.champion_version,
            "candidate_version": report.candidate_version,
            "decision": report.decision,
            "winning_criteria": report.winning_criteria,
            "champion_p50_ms": report.champion_bench.p50_ms,
            "challenger_p50_ms": report.challenger_bench.p50_ms,
            "champion_complexity": report.champion_bench.ast_complexity,
            "challenger_complexity": report.challenger_bench.ast_complexity,
            "staged_candidate_id": report.staged_candidate_id,
            "governor_verdict": report.governor_verdict,
            "llm_rounds_used": report.llm_rounds_used,
            "ok": report.decision in ("staged_for_approval", "healthy_no_action"),
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            "prompt_tokens": int(tok.get("prompt_tokens", 0) or 0),
            "completion_tokens": int(tok.get("completion_tokens", 0) or 0),
            "total_tokens": int(tok.get("total_tokens", 0) or 0),
        }
        if provider:
            trace_payload["provider"] = provider
        if model:
            trace_payload["model"] = model
        record_trace_event("tool_evolution", payload=trace_payload)
    return report


def evaluate_champion_vs_challenger(
    *,
    tool_name: str,
    candidate_code: str,
    extra_test_cases: list[dict[str, Any]] | None = None,
    change_reason: str = "",
    iterations: int = 5,
    stage_to_hitl: bool = True,
    enforce_daily_quota: bool = True,
    mode: Literal["repair_on_failure", "champion_vs_challenger"] = "champion_vs_challenger",
    trigger_source: str = "manual",
    vault: PythonToolVault | None = None,
    staging: KnowledgeStagingStore | None = None,
    db: DualDatabaseAdapter | None = None,
    emit_trace: bool = True,
    now: datetime | None = None,
    llm_rounds_used: int = 0,
    token_delta: dict[str, int] | None = None,
    llm_provider: str = "",
    llm_model: str = "",
) -> ToolEvolutionReport:
    """So sánh Champion vs Challenger trong Sandbox cô lập; CHỈ đẩy `tool_upgrade` qua `SK-18` khi thắng rõ rệt & 0 regression."""
    t0 = time.perf_counter()
    adapter = db or (vault.db if vault is not None else DualDatabaseAdapter())
    v = vault or PythonToolVault(adapter=adapter)
    stg = staging or KnowledgeStagingStore(adapter=adapter)
    ts_now = now or datetime.now()
    day_iso = ts_now.strftime("%Y-%m-%d")
    name = (tool_name or "").strip().lower()

    champ = v.get_tool(name)
    if champ is None:
        rep = ToolEvolutionReport(
            mode=mode,
            tool_name=name,
            decision="not_found",
            summary_vi=normalize_tcvn6909(f"[SK-19] Không tìm thấy Python tool '{name}' trong `python_tool_vault`."),
        )
        return _emit_handoff_and_trace(rep, t0=t0, emit_trace=emit_trace, token_delta=token_delta, provider=llm_provider, model=llm_model)

    cur_ver = int(champ["version"])
    cur_status = str(champ["status"])
    attempts_today = v.count_daily_sk19_attempts(name, day_iso=day_iso)
    if enforce_daily_quota and attempts_today >= MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY:
        rep = ToolEvolutionReport(
            mode=mode,
            tool_name=name,
            champion_version=cur_ver,
            champion_status=cur_status,
            decision="quota_exceeded",
            attempts_today=attempts_today,
            llm_rounds_used=llm_rounds_used,
            summary_vi=normalize_tcvn6909(
                f"[SK-19] Đã chạm trần an toàn {attempts_today}/{MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY} lượt thử "
                f"trong ngày {day_iso} cho tool `{name}` — dừng tự động để tránh vòng lặp."
            ),
        )
        return _emit_handoff_and_trace(rep, t0=t0, emit_trace=emit_trace, token_delta=token_delta, provider=llm_provider, model=llm_model)

    src_new = _strip_code_fence(candidate_code)
    ast_violations = validate_code_ast_safety(src_new)
    if ast_violations or not _has_top_level_run_fn(src_new):
        err_msg = (
            "AST Security Guard chặn: " + "; ".join(ast_violations)
            if ast_violations
            else "Mã ứng viên thiếu hàm `def run(data):` ở cấp ngoài cùng."
        )
        m_new = compute_python_ast_metrics(src_new)
        rep = ToolEvolutionReport(
            mode=mode,
            tool_name=name,
            champion_version=cur_ver,
            champion_status=cur_status,
            decision="rejected_ast",
            challenger_bench=ToolBenchmarkSnapshot(
                ok=False,
                ast_safe=not bool(ast_violations),
                ast_loc=m_new["ast_loc"],
                ast_complexity=m_new["ast_complexity"],
                error=err_msg,
            ),
            attempts_today=attempts_today,
            llm_rounds_used=llm_rounds_used,
            summary_vi=normalize_tcvn6909(f"[SK-19] Từ chối ứng viên cho `{name}` v{cur_ver}: {err_msg}"),
        )
        return _emit_handoff_and_trace(rep, t0=t0, emit_trace=emit_trace, token_delta=token_delta, provider=llm_provider, model=llm_model)

    base_tests = list(champ.get("test_cases") or [])
    combined_tests, added_cnt = _merge_unique_test_cases(base_tests, extra_test_cases)
    iters = max(1, min(10, int(iterations or 5)))

    champ_base_raw = v.benchmark_code(tool_name=name, code=champ["code"], test_cases=base_tests, iterations=iters)
    chall_base_raw = v.benchmark_code(tool_name=name, code=src_new, test_cases=base_tests, iterations=iters)

    if added_cnt > 0:
        champ_comb_raw = v.benchmark_code(tool_name=name, code=champ["code"], test_cases=combined_tests, iterations=iters)
        chall_comb_raw = v.benchmark_code(tool_name=name, code=src_new, test_cases=combined_tests, iterations=iters)
    else:
        champ_comb_raw = champ_base_raw
        chall_comb_raw = chall_base_raw

    champ_base = _bench_to_snapshot(champ_base_raw)
    champ_comb = _bench_to_snapshot(champ_comb_raw)
    chall_base = _bench_to_snapshot(chall_base_raw)
    chall_comb = _bench_to_snapshot(chall_comb_raw)
    diff_txt = _build_unified_diff(
        name,
        cur_ver,
        champ["code"],
        src_new,
        new_label="repair" if mode == "repair_on_failure" else "challenger",
    )

    if not chall_comb.ok or not chall_base.ok:
        if mode == "repair_on_failure":
            v.save_candidate_version(
                tool_name=name,
                code=src_new,
                test_cases=combined_tests,
                role="rejected",
                pass_rate=chall_comb.pass_rate,
                p50_ms=chall_comb.p50_ms,
                p95_ms=chall_comb.p95_ms,
                change_reason=f"sk19_failed_regression: {chall_comb.error[:180]}",
                eval_summary={"decision": "rejected_regression", "challenger_error": chall_comb.error},
                created_by="sk19_repair_failed",
            )
            attempts_today += 1
        rep = ToolEvolutionReport(
            mode=mode,
            tool_name=name,
            champion_version=cur_ver,
            champion_status=cur_status,
            decision="rejected_regression",
            champion_bench=champ_comb,
            challenger_bench=chall_comb,
            regression_tests_added=added_cnt,
            unified_diff=diff_txt,
            attempts_today=attempts_today,
            llm_rounds_used=llm_rounds_used,
            summary_vi=normalize_tcvn6909(
                f"[SK-19] Loại bỏ ứng viên cho `{name}` (không đạt 100% test: "
                f"{chall_comb.tests_passed}/{chall_comb.tests_total} pass — {chall_comb.error}). Giữ nguyên Champion v{cur_ver}."
            ),
        )
        return _emit_handoff_and_trace(rep, t0=t0, emit_trace=emit_trace, token_delta=token_delta, provider=llm_provider, model=llm_model)

    same_code = src_new.strip() == str(champ["code"] or "").strip()
    wins = _evaluate_winning_criteria(
        champion_status=cur_status,
        champ_base=champ_base,
        champ_combined=champ_comb,
        chall_base=chall_base,
        chall_combined=chall_comb,
        same_code=same_code,
    )
    if not wins:
        rep = ToolEvolutionReport(
            mode=mode,
            tool_name=name,
            champion_version=cur_ver,
            champion_status=cur_status,
            decision="rejected_no_gain",
            champion_bench=champ_comb,
            challenger_bench=chall_comb,
            regression_tests_added=added_cnt,
            unified_diff=diff_txt,
            attempts_today=attempts_today,
            llm_rounds_used=llm_rounds_used,
            summary_vi=normalize_tcvn6909(
                f"[SK-19] Ứng viên `{name}` pass {chall_comb.tests_passed}/{chall_comb.tests_total} test nhưng "
                f"CHƯA thắng Champion v{cur_ver} theo tiêu chí (edge case / p50 -20% / AST -15%). "
                f"Đã loại bỏ thầm lặng (p50: {champ_base.p50_ms:.3f} → {chall_base.p50_ms:.3f} ms, "
                f"AST: C={champ_base.ast_complexity}→{chall_base.ast_complexity}, LOC={champ_base.ast_loc}→{chall_base.ast_loc})."
            ),
        )
        return _emit_handoff_and_trace(rep, t0=t0, emit_trace=emit_trace, token_delta=token_delta, provider=llm_provider, model=llm_model)

    # Cổng cứng SK-18 Learning Governor trước khi lưu ứng viên & staging!
    from src.agents.learning_governor_agent import evaluate_learning_candidate_policy

    reason_clean = normalize_tcvn6909(
        (change_reason or f"SK-19 ({mode}): {', '.join(wins)}").strip()
    )[:280]
    pcheck = evaluate_learning_candidate_policy(
        content=src_new,
        title=f"[Tool Upgrade {name}] v{cur_ver} → candidate ({', '.join(wins)})",
        trigger_error=reason_clean,
        entry_type="tool_upgrade",
        target_skill_id=name,
        proposed_section="python_tool_vault",
        confidence_score=0.92,
        occurrence_count=max(2, int(champ.get("failure_count", 0) or 0) + 1),
        origin="sk19_optimizer",
        allow_auto_apply_low_risk=False,
    )
    if pcheck.verdict == "reject_auto":
        rep = ToolEvolutionReport(
            mode=mode,
            tool_name=name,
            champion_version=cur_ver,
            champion_status=cur_status,
            decision="rejected_policy",
            winning_criteria=wins,
            champion_bench=champ_comb,
            challenger_bench=chall_comb,
            regression_tests_added=added_cnt,
            unified_diff=diff_txt,
            governor_verdict=pcheck.verdict,
            governor_violations=pcheck.violation_codes,
            attempts_today=attempts_today,
            llm_rounds_used=llm_rounds_used,
            summary_vi=normalize_tcvn6909(
                f"[SK-19 → SK-18] Cổng kiểm duyệt SK-18 CHẶN bản nâng cấp `{name}`: "
                f"{', '.join(pcheck.violation_codes)} — {'; '.join(pcheck.reasons_vi[:2])}"
            ),
        )
        return _emit_handoff_and_trace(rep, t0=t0, emit_trace=emit_trace, token_delta=token_delta, provider=llm_provider, model=llm_model)

    role_val = "candidate_repair" if mode == "repair_on_failure" else "challenger"
    created_by = "sk19_repair" if mode == "repair_on_failure" else "sk19_challenger"
    eval_summary = {
        "mode": mode,
        "trigger_source": trigger_source,
        "winning_criteria": wins,
        "regression_tests_added": added_cnt,
        "champion": {
            "version": cur_ver,
            "status": cur_status,
            "tests_passed": champ_comb.tests_passed,
            "tests_total": champ_comb.tests_total,
            "p50_ms": champ_base.p50_ms,
            "p95_ms": champ_base.p95_ms,
            "ast_loc": champ_base.ast_loc,
            "ast_complexity": champ_base.ast_complexity,
        },
        "challenger": {
            "tests_passed": chall_comb.tests_passed,
            "tests_total": chall_comb.tests_total,
            "p50_ms": chall_base.p50_ms,
            "p95_ms": chall_base.p95_ms,
            "ast_loc": chall_base.ast_loc,
            "ast_complexity": chall_base.ast_complexity,
        },
        "governor_verdict": pcheck.verdict,
    }
    saved = v.save_candidate_version(
        tool_name=name,
        code=src_new,
        test_cases=combined_tests,
        role=role_val,
        pass_rate=chall_comb.pass_rate,
        p50_ms=chall_base.p50_ms,
        p95_ms=chall_base.p95_ms,
        change_reason=reason_clean,
        eval_summary=eval_summary,
        created_by=created_by,
    )
    cand_ver = int(saved["version"])
    cand_vid = str(saved["version_id"])
    attempts_today += 1

    staged_cid = ""
    if stage_to_hitl:
        staged = stg.stage_tool_upgrade_proposal(
            tool_name=name,
            from_version=cur_ver,
            candidate_version=cand_ver,
            version_id=cand_vid,
            role=role_val,
            change_reason=reason_clean,
            winning_criteria=wins,
            eval_summary=eval_summary,
            unified_diff=diff_txt,
            code_sha256=str(saved["code_sha256"]),
            session_id=f"SK19-{name}",
            confidence_score=0.92,
            now=ts_now,
        )
        staged_cid = str(staged.get("candidate_id") or "")

    summary_vi = normalize_tcvn6909(
        f"[SK-19 → boss_agent] Ứng viên `{name}` v{cand_ver} ({role_val}) THẮNG Champion v{cur_ver} "
        f"({', '.join(wins)}; test {chall_comb.tests_passed}/{chall_comb.tests_total} pass; "
        f"p50 {champ_base.p50_ms:.3f}→{chall_base.p50_ms:.3f} ms; AST C={champ_base.ast_complexity}→{chall_base.ast_complexity}, "
        f"LOC={champ_base.ast_loc}→{chall_base.ast_loc}). SK-18: `{pcheck.verdict}`"
        + (f" — đã đưa vào hàng chờ duyệt tay `{staged_cid}` (chưa ghi đè Champion)." if staged_cid else " — đã lưu candidate version.")
    )
    rep = ToolEvolutionReport(
        mode=mode,
        tool_name=name,
        champion_version=cur_ver,
        champion_status=cur_status,
        candidate_version=cand_ver,
        candidate_version_id=cand_vid,
        decision="staged_for_approval",
        winning_criteria=wins,
        champion_bench=champ_comb,
        challenger_bench=chall_comb,
        regression_tests_added=added_cnt,
        unified_diff=diff_txt,
        staged_candidate_id=staged_cid,
        governor_verdict=pcheck.verdict,
        governor_violations=pcheck.violation_codes,
        attempts_today=attempts_today,
        llm_rounds_used=llm_rounds_used,
        summary_vi=summary_vi,
    )
    return _emit_handoff_and_trace(rep, t0=t0, emit_trace=emit_trace, token_delta=token_delta, provider=llm_provider, model=llm_model)


def repair_tool_on_failure(
    *,
    tool_name: str,
    candidate_code: str = "",
    extra_test_cases: list[dict[str, Any]] | None = None,
    expected_keys: list[str] | None = None,
    expected_contains: dict[str, Any] | None = None,
    change_reason: str = "",
    enable_llm: bool = False,
    max_llm_rounds: int = 2,
    iterations: int = 5,
    stage_to_hitl: bool = True,
    vault: PythonToolVault | None = None,
    staging: KnowledgeStagingStore | None = None,
    db: DualDatabaseAdapter | None = None,
    router: GeminiRouter | None = None,
    emit_trace: bool = True,
    now: datetime | None = None,
) -> ToolEvolutionReport:
    """Chế độ Repair-on-Failure của `SK-19`: đọc `tool_failure_events`, sinh regression test, kiểm chứng bản vá & staging chờ duyệt."""
    t0 = time.perf_counter()
    adapter = db or (vault.db if vault is not None else DualDatabaseAdapter())
    v = vault or PythonToolVault(adapter=adapter)
    stg = staging or KnowledgeStagingStore(adapter=adapter)
    ts_now = now or datetime.now()
    day_iso = ts_now.strftime("%Y-%m-%d")
    name = (tool_name or "").strip().lower()

    champ = v.get_tool(name)
    if champ is None:
        rep = ToolEvolutionReport(
            mode="repair_on_failure",
            tool_name=name,
            decision="not_found",
            summary_vi=normalize_tcvn6909(f"[SK-19] Không tìm thấy Python tool '{name}' trong `python_tool_vault`."),
        )
        return _emit_handoff_and_trace(rep, t0=t0, emit_trace=emit_trace)

    cur_ver = int(champ["version"])
    cur_status = str(champ["status"])
    attempts_today = v.count_daily_sk19_attempts(name, day_iso=day_iso)
    if attempts_today >= MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY:
        rep = ToolEvolutionReport(
            mode="repair_on_failure",
            tool_name=name,
            champion_version=cur_ver,
            champion_status=cur_status,
            decision="quota_exceeded",
            attempts_today=attempts_today,
            summary_vi=normalize_tcvn6909(
                f"[SK-19] Tool `{name}` đã đạt trần {attempts_today}/{MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY} "
                f"lượt tự sửa trong ngày {day_iso}."
            ),
        )
        return _emit_handoff_and_trace(rep, t0=t0, emit_trace=emit_trace)

    failures = v.list_failure_events(name, limit=10)
    gen_tests = generate_regression_tests_from_failures(
        name,
        vault=v,
        max_cases=3,
        expected_keys=expected_keys,
        expected_contains=expected_contains,
    )
    all_extra = [*gen_tests, *(extra_test_cases or [])]

    if cur_status == "verified" and not failures and not all_extra and not (candidate_code or "").strip():
        rep = ToolEvolutionReport(
            mode="repair_on_failure",
            tool_name=name,
            champion_version=cur_ver,
            champion_status=cur_status,
            decision="healthy_no_action",
            attempts_today=attempts_today,
            summary_vi=normalize_tcvn6909(
                f"[SK-19] Tool `{name}` v{cur_ver} đang khỏe (`verified`, 0 sự kiện lỗi gần đây) — không cần sửa."
            ),
        )
        return _emit_handoff_and_trace(rep, t0=t0, emit_trace=emit_trace)

    # Nhánh 1: Đã cung cấp sẵn mã vá (`candidate_code`) -> kiểm định trực tiếp qua Champion vs Challenger
    if (candidate_code or "").strip():
        rep = evaluate_champion_vs_challenger(
            tool_name=name,
            candidate_code=candidate_code,
            extra_test_cases=all_extra,
            change_reason=change_reason or f"Vá lỗi từ {len(failures)} sự kiện failure_events",
            iterations=iterations,
            stage_to_hitl=stage_to_hitl,
            enforce_daily_quota=True,
            mode="repair_on_failure",
            trigger_source="repair_candidate_supplied",
            vault=v,
            staging=stg,
            db=adapter,
            emit_trace=emit_trace,
            now=ts_now,
        )
        rep.generated_regression_tests = gen_tests
        return rep

    # Nhánh 2: Dùng LLM (tối đa 2 vòng phản hồi Sandbox) khi `enable_llm=True` và không dry_run
    tok_delta = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    rounds_used = 0
    used_provider = ""
    used_model = ""
    if enable_llm:
        llm = router or get_chat_router()
        if llm is not None and not llm.is_dry_run:
            u_before = llm.usage_snapshot()
            used_tier = "gemini_flash" if llm.is_ollama else "gemini_pro"
            used_provider = llm.provider
            used_model = llm.resolve_model_name(used_tier)
            try:
                sk19_sys = get_skill_registry().get("SK-19").build_system_prompt()
            except Exception as exc:
                logger.debug("Không nạp được system prompt SK-19 (dùng mặc định): %s", exc)
                sk19_sys = "Bạn là chuyên gia sửa lỗi Python thuần chuẩn AST Whitelist Sandbox."

            base_tests = list(champ.get("test_cases") or [])
            combined_tests, _ = _merge_unique_test_cases(base_tests, all_extra)
            rounds_cap = max(1, min(2, int(max_llm_rounds or 2)))
            prior_feedback = ""
            last_proposal_code = ""
            last_reason = change_reason

            for r_idx in range(1, rounds_cap + 1):
                rounds_used = r_idx
                fail_ctx = json.dumps(
                    [
                        {
                            "error_type": f["error_type"],
                            "error_message": f["error_message"][:220],
                            "sanitized_input": f["sanitized_input"],
                        }
                        for f in failures[:5]
                    ],
                    ensure_ascii=False,
                )
                prompt = (
                    f"Hãy sửa lỗi an toàn cho Python tool `{name}` (hiện là v{cur_ver}, status={cur_status}).\n"
                    f"Mô tả: {champ['description']}\n"
                    f"Mã nguồn hiện tại:\n```python\n{champ['code']}\n```\n"
                    f"Các test case lịch sử + regression mới cần PASS 100%:\n"
                    f"{json.dumps(combined_tests[:8], ensure_ascii=False)}\n"
                    f"Nhật ký lỗi thật (đã ẩn PII):\n{fail_ctx}\n"
                    + (f"\nPhản hồi lỗi từ vòng thử trước (bắt buộc khắc phục):\n{prior_feedback}\n" if prior_feedback else "")
                    + "\nQuy tắc bắt buộc:\n"
                    "- Giữ chữ ký `def run(data):` ở cấp ngoài cùng, trả về JSON-serializable (`dict`).\n"
                    "- Chỉ import các module stdlib cho phép (`json, math, statistics, datetime, re, csv, collections, itertools, decimal, fractions`).\n"
                    "- Không dùng `open/eval/exec/__import__/dunder`, không dùng lũy thừa mũ > 10.000.\n"
                    "- Không làm hỏng bất kỳ test case lịch sử nào."
                )
                try:
                    prop = llm.generate_structured(
                        prompt,
                        _LLMToolRepairProposal,
                        system_instruction=sk19_sys,
                        tier="gemini_flash" if llm.is_ollama else "gemini_pro",
                    )
                except Exception as exc:
                    logger.warning("SK-19 LLM repair vòng %d lỗi cho '%s': %s", r_idx, name, exc)
                    prior_feedback = f"Lỗi gọi LLM: {str(exc)[:180]}"
                    continue
                if prop is None or not (prop.fixed_code or "").strip():
                    prior_feedback = "LLM trả về mã rỗng."
                    continue
                cand_src = _strip_code_fence(prop.fixed_code)
                last_proposal_code = cand_src
                last_reason = prop.change_reason_vi or prop.root_cause_vi or last_reason
                ast_v = validate_code_ast_safety(cand_src)
                if ast_v:
                    prior_feedback = "AST Security Guard chặn: " + "; ".join(ast_v)
                    continue
                probe = v.benchmark_code(tool_name=name, code=cand_src, test_cases=combined_tests, iterations=1)
                if probe["ok"]:
                    tok_delta = llm.usage_delta(u_before)
                    used_provider = str(getattr(llm, "last_provider_used", "") or used_provider)
                    used_model = str(getattr(llm, "last_model_used", "") or used_model)
                    rep = evaluate_champion_vs_challenger(
                        tool_name=name,
                        candidate_code=cand_src,
                        extra_test_cases=all_extra,
                        change_reason=last_reason,
                        iterations=iterations,
                        stage_to_hitl=stage_to_hitl,
                        enforce_daily_quota=True,
                        mode="repair_on_failure",
                        trigger_source=f"sk19_llm_round_{r_idx}",
                        vault=v,
                        staging=stg,
                        db=adapter,
                        emit_trace=emit_trace,
                        now=ts_now,
                        llm_rounds_used=rounds_used,
                        token_delta=tok_delta,
                        llm_provider=used_provider,
                        llm_model=used_model,
                    )
                    rep.generated_regression_tests = gen_tests
                    return rep
                prior_feedback = f"Fail test ({probe['tests_passed']}/{probe['tests_total']}): {probe['error']} | {probe['test_results'][:3]}"

            tok_delta = llm.usage_delta(u_before)
            used_provider = str(getattr(llm, "last_provider_used", "") or used_provider)
            used_model = str(getattr(llm, "last_model_used", "") or used_model)
            if last_proposal_code:
                rep = evaluate_champion_vs_challenger(
                    tool_name=name,
                    candidate_code=last_proposal_code,
                    extra_test_cases=all_extra,
                    change_reason=last_reason,
                    iterations=iterations,
                    stage_to_hitl=stage_to_hitl,
                    enforce_daily_quota=True,
                    mode="repair_on_failure",
                    trigger_source="sk19_llm_exhausted",
                    vault=v,
                    staging=stg,
                    db=adapter,
                    emit_trace=emit_trace,
                    now=ts_now,
                    llm_rounds_used=rounds_used,
                    token_delta=tok_delta,
                    llm_provider=used_provider,
                    llm_model=used_model,
                )
                rep.generated_regression_tests = gen_tests
                return rep

    # Nhánh 3: Offline / chưa cung cấp candidate_code -> trả regression tests & chẩn đoán để developer/LLM vá
    base_bench = _bench_to_snapshot(
        v.benchmark_code(
            tool_name=name,
            code=champ["code"],
            test_cases=_merge_unique_test_cases(list(champ.get("test_cases") or []), all_extra)[0],
            iterations=1,
        )
    )
    last_err = failures[0]["error_message"][:160] if failures else champ.get("last_error", "")
    rep = ToolEvolutionReport(
        mode="repair_on_failure",
        tool_name=name,
        champion_version=cur_ver,
        champion_status=cur_status,
        decision="needs_manual_patch",
        champion_bench=base_bench,
        regression_tests_added=len(gen_tests),
        generated_regression_tests=gen_tests,
        attempts_today=attempts_today,
        llm_rounds_used=rounds_used,
        summary_vi=normalize_tcvn6909(
            f"[SK-19] Đã chẩn đoán tool `{name}` v{cur_ver} (`{cur_status}`, {len(failures)} lỗi gần đây; "
            f"sinh sẵn {len(gen_tests)} regression test). Lỗi mới nhất: {last_err or 'N/A'}. "
            "Cần truyền `candidate_code` hoặc bật `enable_llm=true` để sinh bản vá kiểm chứng trong Sandbox."
        ),
    )
    return _emit_handoff_and_trace(
        rep,
        t0=t0,
        emit_trace=emit_trace,
        token_delta=tok_delta,
        provider=used_provider,
        model=used_model,
    )


def run_python_tool_optimizer_sweep(
    *,
    only_quarantined: bool = False,
    enable_llm: bool = False,
    stage_to_hitl: bool = True,
    db: DualDatabaseAdapter | None = None,
    vault: PythonToolVault | None = None,
    staging: KnowledgeStagingStore | None = None,
    router: GeminiRouter | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Quét toàn bộ `python_tool_vault` tìm tool `quarantined` (hoặc có `failure_count > 0`) và chạy `SK-19` chẩn đoán/sửa."""
    adapter = db or (vault.db if vault is not None else DualDatabaseAdapter())
    v = vault or PythonToolVault(adapter=adapter)
    stg = staging or KnowledgeStagingStore(adapter=adapter)
    all_tools = v.list_tools()
    targets = [
        t for t in all_tools
        if (t["status"] == "quarantined") or (not only_quarantined and int(t.get("failure_count") or 0) > 0)
    ]
    reports: list[dict[str, Any]] = []
    staged_count = 0
    for t in targets:
        rep = repair_tool_on_failure(
            tool_name=str(t["tool_name"]),
            enable_llm=enable_llm,
            stage_to_hitl=stage_to_hitl,
            vault=v,
            staging=stg,
            db=adapter,
            router=router,
            now=now,
        )
        if rep.decision == "staged_for_approval":
            staged_count += 1
        reports.append(rep.model_dump(mode="json"))
    return {
        "ok": True,
        "scanned_tools": len(all_tools),
        "target_tools_count": len(targets),
        "staged_upgrades_count": staged_count,
        "reports": reports,
    }


def format_tool_evolution_markdown(report: ToolEvolutionReport) -> str:
    lines = [
        f"# Báo Cáo Tiến Hóa Python Tool (`{report.report_id}` — `SK-19`)",
        f"- **Tool:** `{report.tool_name}` (Champion hiện tại: `v{report.champion_version}` · `{report.champion_status or 'N/A'}`)",
        f"- **Chế độ:** `{report.mode}` | **Quyết định:** `{report.decision}`",
        f"- **Hạn mức ngày:** `{report.attempts_today}/{report.daily_limit}` lượt/tool/ngày",
    ]
    if report.candidate_version:
        lines.append(f"- **Phiên bản ứng viên:** `v{report.candidate_version}` (`{report.candidate_version_id}`)")
    if report.winning_criteria:
        lines.append(f"- **Tiêu chí thắng:** {', '.join(f'`{w}`' for w in report.winning_criteria)}")
    if report.staged_candidate_id:
        lines.append(f"- **Mã chờ duyệt tay (Tab 3 / Staging):** `{report.staged_candidate_id}` (SK-18: `{report.governor_verdict}`)")
    lines.extend(
        [
            "",
            "| Chỉ số | Champion | Challenger / Repair |",
            "| :--- | :---: | :---: |",
            f"| Unit tests pass | {report.champion_bench.tests_passed}/{report.champion_bench.tests_total} | {report.challenger_bench.tests_passed}/{report.challenger_bench.tests_total} |",
            f"| p50 / p95 (ms) | {report.champion_bench.p50_ms:.3f} / {report.champion_bench.p95_ms:.3f} | {report.challenger_bench.p50_ms:.3f} / {report.challenger_bench.p95_ms:.3f} |",
            f"| AST LOC / Complexity | {report.champion_bench.ast_loc} / {report.champion_bench.ast_complexity} | {report.challenger_bench.ast_loc} / {report.challenger_bench.ast_complexity} |",
            "",
            f"**Tóm tắt:** {report.summary_vi}",
        ]
    )
    if report.unified_diff:
        lines.extend(["", "```diff", report.unified_diff[:3000], "```"])
    return normalize_tcvn6909("\n".join(lines))


def build_optimizer_tools(
    *,
    db: DualDatabaseAdapter | None = None,
    vault: PythonToolVault | None = None,
    staging: KnowledgeStagingStore | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """5 công cụ nội bộ chuẩn khớp 100% YAML frontmatter của `skills/19-python-tool-optimizer-repair.md`."""
    adapter = db or (vault.db if vault is not None else DualDatabaseAdapter())
    v = vault or PythonToolVault(adapter=adapter)
    stg = staging or KnowledgeStagingStore(adapter=adapter)

    declarations: list[dict[str, Any]] = [
        {
            "name": "opt_inspect_tool_health",
            "description": "Xem trạng thái, lịch sử phiên bản, sự kiện lỗi gần đây và hạn mức SK-19 trong ngày của 1 Python tool.",
            "parameters": {
                "type": "object",
                "properties": {"tool_name": {"type": "string"}},
                "required": ["tool_name"],
            },
        },
        {
            "name": "opt_generate_regression_tests",
            "description": "Sinh tối đa 3 regression test cases từ `tool_failure_events` đã ẩn PII của 1 Python tool.",
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string"},
                    "max_cases": {"type": "integer"},
                },
                "required": ["tool_name"],
            },
        },
        {
            "name": "opt_benchmark_champion_challenger",
            "description": "Benchmark Champion vs Challenger trong Sandbox (chưa đẩy lên hàng chờ duyệt).",
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string"},
                    "candidate_code": {"type": "string"},
                    "iterations": {"type": "integer"},
                },
                "required": ["tool_name", "candidate_code"],
            },
        },
        {
            "name": "opt_stage_tool_upgrade",
            "description": "Kiểm định Champion vs Challenger, đi qua cổng cứng SK-18 và đẩy bản thắng vào hàng chờ duyệt tay (`tool_upgrade`).",
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string"},
                    "candidate_code": {"type": "string"},
                    "change_reason": {"type": "string"},
                },
                "required": ["tool_name", "candidate_code"],
            },
        },
        {
            "name": "opt_rollback_tool_version",
            "description": "Rollback 1 chạm 1 Python tool về phiên bản `archived` trước đó (kiểm chứng lại AST + 100% test).",
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string"},
                    "target_version": {"type": "integer"},
                    "reason": {"type": "string"},
                },
                "required": ["tool_name"],
            },
        },
    ]

    def _inspect(tool_name: str) -> dict[str, Any]:
        rec = v.get_tool(tool_name)
        if rec is None:
            return {"ok": False, "error": f"Không tìm thấy tool '{tool_name}'."}
        return {
            "ok": True,
            "tool_name": rec["tool_name"],
            "active_version": rec["version"],
            "status": rec["status"],
            "usage_count": rec["usage_count"],
            "failure_count": rec["failure_count"],
            "consecutive_failures": rec["consecutive_failures"],
            "last_error": rec["last_error"],
            "attempts_today": v.count_daily_sk19_attempts(tool_name),
            "daily_limit": MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY,
            "versions": v.list_tool_versions(tool_name, limit=10),
            "recent_failures": v.list_failure_events(tool_name, limit=10),
        }

    def _gen_reg(tool_name: str, max_cases: int = 3) -> dict[str, Any]:
        tcs = generate_regression_tests_from_failures(tool_name, vault=v, max_cases=max_cases)
        return {"ok": True, "tool_name": tool_name, "count": len(tcs), "test_cases": tcs}

    def _bench(tool_name: str, candidate_code: str, iterations: int = 5) -> dict[str, Any]:
        rep = evaluate_champion_vs_challenger(
            tool_name=tool_name,
            candidate_code=candidate_code,
            iterations=iterations,
            stage_to_hitl=False,
            enforce_daily_quota=False,
            vault=v,
            staging=stg,
            db=adapter,
            emit_trace=False,
        )
        return {"ok": True, **rep.model_dump(mode="json")}

    def _stage(tool_name: str, candidate_code: str, change_reason: str = "") -> dict[str, Any]:
        rep = evaluate_champion_vs_challenger(
            tool_name=tool_name,
            candidate_code=candidate_code,
            change_reason=change_reason,
            stage_to_hitl=True,
            enforce_daily_quota=True,
            vault=v,
            staging=stg,
            db=adapter,
            emit_trace=True,
        )
        return {"ok": rep.decision == "staged_for_approval", **rep.model_dump(mode="json")}

    def _rollback(tool_name: str, target_version: int | None = None, reason: str = "") -> dict[str, Any]:
        return v.rollback_tool_version(tool_name, target_version=target_version, reason=reason, rolled_back_by="sk19_tool")

    handlers = {
        "opt_inspect_tool_health": _inspect,
        "opt_generate_regression_tests": _gen_reg,
        "opt_benchmark_champion_challenger": _bench,
        "opt_stage_tool_upgrade": _stage,
        "opt_rollback_tool_version": _rollback,
    }
    return declarations, handlers
