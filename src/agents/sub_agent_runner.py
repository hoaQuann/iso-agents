"""Bounded Dynamic Sub-Agents (Đề xuất 6 — Blueprint v3.0 Hybrid).

Sử dụng mẫu Map-Reduce với LangGraph `Send()` (tối đa 3 nhánh, chỉ đọc Read-Only trên đúng kho RAG được cấp,
chung `TokenBudgetGuard`, dừng sớm khi ngân sách còn < 25%) và tự động chuyển sang chế độ Sequential Bounded
khi `HardwareProfiler` phát hiện đang chạy GPU Local VRAM nhỏ (`OLLAMA_NUM_PARALLEL=1`).
"""

from __future__ import annotations

import os
import re
from typing import Any

from langgraph.types import Send

from src.core.hardware_profiler import HardwareProfile, get_current_hardware_profile
from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.state import (
    CompanyProfile,
    DeliverableMode,
    HandoffMessage,
    ISOAgentGraphState,
    MasterDocumentPlan,
    SubAgentFinding,
    SubTaskSpec,
)
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, get_rag_pipeline

MAX_SUBAGENTS = 3
MAX_ITERATIONS_PER_SUBAGENT = 4
MIN_REMAINING_BUDGET_RATIO = 0.25


def plan_bounded_subtasks(
    profile: CompanyProfile,
    plan: MasterDocumentPlan | None = None,
    *,
    candidate_subtasks: list[SubTaskSpec] | None = None,
) -> list[SubTaskSpec]:
    """Tạo tối đa `MAX_SUBAGENTS` (3) nhánh tra cứu độc lập khi yêu cầu có >= 2 miền tri thức.
    Nếu `candidate_subtasks` được truyền vào (VD: Boss đề xuất > 3 nhánh), tự động cắt cứng về tối đa 3.
    """
    if candidate_subtasks is not None:
        return list(candidate_subtasks)[:MAX_SUBAGENTS]

    tasks: list[SubTaskSpec] = []
    scope_txt = profile.scopes.certification_scope or profile.scopes.assessment_scope

    # Nhánh 1: Tiêu chuẩn Hệ thống quản lý & Tích hợp IMS
    if profile.management_systems:
        stds = ", ".join(profile.management_systems)
        tasks.append(
            SubTaskSpec(
                sub_task_id="SUB-ISO",
                topic=f"Đối chiếu điều khoản & tích hợp IMS ({stds})",
                query=f"Điều khoản yêu cầu chính, cấu trúc HLS và tích hợp IMS cho {stds} trong lĩnh vực {scope_txt}",
                allowed_buckets=["kb_iso_standards", "kb_doc_control_and_ims"],
                max_iterations=MAX_ITERATIONS_PER_SUBAGENT,
            )
        )

    # Nhánh 2: Pháp luật Việt Nam & Hợp chuẩn / Hợp quy
    needs_law_or_conf = bool(profile.conformity_standards) or any(
        k in " ".join(profile.management_systems).upper() for k in ("14001", "45001", "22000", "HACCP")
    )
    if needs_law_or_conf:
        conf_codes = ", ".join(c.standard_code for c in profile.conformity_standards) or ", ".join(profile.management_systems)
        tasks.append(
            SubTaskSpec(
                sub_task_id="SUB-LAW",
                topic=f"Rà soát nghĩa vụ pháp lý Việt Nam & QCVN/TCVN ({conf_codes})",
                query=f"Văn bản pháp luật Việt Nam hiện hành, nghĩa vụ tuân thủ và quy định hợp chuẩn hợp quy cho {conf_codes} {scope_txt}",
                allowed_buckets=["kb_vietnam_laws", "kb_conformity_regulations"],
                max_iterations=MAX_ITERATIONS_PER_SUBAGENT,
            )
        )

    # Nhánh 3: Công cụ cải tiến NSCL & Đào tạo / Đánh giá nội bộ ISO 19011
    if profile.productivity_tools or (DeliverableMode.TRAINING_AUDIT in profile.deliverable_modes):
        extras = ", ".join(profile.productivity_tools) or "Đào tạo nhận thức & Đánh giá nội bộ ISO 19011"
        tasks.append(
            SubTaskSpec(
                sub_task_id="SUB-NSCL",
                topic=f"Tổng hợp phương pháp công cụ NSCL & Đào tạo ({extras})",
                query=f"Hướng dẫn áp dụng {extras}, tiêu chí đánh giá nội bộ ISO 19011 cho doanh nghiệp {scope_txt}",
                allowed_buckets=["kb_productivity_tools", "kb_training_audit"],
                max_iterations=MAX_ITERATIONS_PER_SUBAGENT,
            )
        )

    # Chỉ kích hoạt Sub-Agents khi có từ 2 nhánh độc lập trở lên (tránh tăng độ trễ trên tác vụ đơn giản)
    if len(tasks) < 2:
        return []
    return tasks[:MAX_SUBAGENTS]


def should_run_sequential_for_hardware(*, hw_profile: HardwareProfile | None = None) -> bool:
    """Tự động chuyển từ Parallel `Send()` sang Sequential Bounded khi chạy GPU Local VRAM nhỏ (`OLLAMA_NUM_PARALLEL=1`)."""
    hw = hw_profile or get_current_hardware_profile()
    if hw.sequential_subagents_recommended:
        return True
    if hw.local_backend in ("ollama", "llama_cpp") and os.environ.get("OLLAMA_NUM_PARALLEL", "1").strip() == "1":
        return True
    return False


def _remaining_budget_ratio(router: GeminiRouter) -> float:
    max_b = max(1, int(router.max_budget_tokens))
    used = max(0, int(router.total_tokens_used))
    return max(0.0, (max_b - used) / float(max_b))


def execute_single_subagent(
    sub_task: SubTaskSpec,
    *,
    rag: PartitionedAgenticRAG | None = None,
    router: GeminiRouter | None = None,
    execution_mode: str = "parallel_send",
) -> SubAgentFinding:
    """Thực thi 1 Sub-Agent trong hộp ngữ cảnh cô lập, chỉ đọc (Read-Only) trên đúng `allowed_buckets`."""
    llm = router or get_gemini_router()
    rag_engine = rag or get_rag_pipeline()

    # Rào chắn ngân sách token cứng: dừng sớm an toàn nếu còn dưới 25%
    if _remaining_budget_ratio(llm) < MIN_REMAINING_BUDGET_RATIO:
        return SubAgentFinding(
            sub_task_id=sub_task.sub_task_id,
            topic=sub_task.topic,
            key_facts=[],
            citations=[],
            unresolved_gaps=[
                f"Dừng sớm nhánh `{sub_task.sub_task_id}` do ngân sách token chung còn dưới {int(MIN_REMAINING_BUDGET_RATIO * 100)}%."
            ],
            execution_mode="skipped_budget",
            aborted_due_to_budget=True,
        )

    hits = rag_engine.multi_bucket_search(
        sub_task.query,
        buckets=sub_task.allowed_buckets or None,
        top_k_per_bucket=2,
    )
    citations = list(dict.fromkeys(f"[{h.bucket}] {h.source_file}" for h in hits))[:6]
    key_facts: list[str] = []
    unresolved_gaps: list[str] = []

    if not hits:
        unresolved_gaps.append(
            f"Chưa tìm thấy đoạn tài liệu trực tiếp trong các kho {', '.join(sub_task.allowed_buckets)} cho chủ đề '{sub_task.topic}'."
        )
    elif not llm.is_dry_run:
        context_block = "\n\n".join(f"[{h.bucket} | {h.source_file}]\n{h.content[:550]}" for h in hits[:4])
        prompt = (
            f"Bạn là Sub-Agent nghiên cứu Read-Only cho chủ đề: {sub_task.topic}.\n"
            f"Câu truy vấn: {sub_task.query}\n\n"
            f"Ngữ cảnh trích từ kho RAG được cấp:\n{context_block}\n\n"
            "Hãy rút ra đúng 3 ý chính ngắn gọn (mỗi dòng bắt đầu bằng `- `, chuẩn tiếng Việt TCVN 6909:2001, "
            "chỉ bám sát trích dẫn ở trên, không bịa đặt)."
        )
        try:
            synth = normalize_tcvn6909(llm.generate_text(prompt, tier="gemini_flash", temperature=0.1))
            for ln in synth.splitlines():
                cleaned = re.sub(r"^[\-\•\*]\s*", "", ln).strip()
                if len(cleaned) >= 12:
                    key_facts.append(cleaned[:260])
        except Exception:
            pass

    if not key_facts and hits:
        for h in hits[:3]:
            snippet = re.sub(r"\s+", " ", normalize_tcvn6909(h.content)).strip()[:220]
            key_facts.append(f"({h.source_file}) {snippet}")

    mode_lit = "sequential_bounded" if execution_mode == "sequential_bounded" else "parallel_send"
    return SubAgentFinding(
        sub_task_id=sub_task.sub_task_id,
        topic=sub_task.topic,
        key_facts=key_facts[:4],
        citations=citations,
        unresolved_gaps=unresolved_gaps,
        execution_mode=mode_lit,  # type: ignore[arg-type]
        aborted_due_to_budget=False,
    )


def route_dynamic_research_branches(state: ISOAgentGraphState) -> Any:
    """Conditional edge sau `drive_router`:
    - Không đủ >= 2 nhánh nghiên cứu -> bỏ qua thẳng tới `specialists` (0 độ trễ cho tác vụ đơn giản).
    - GPU Local VRAM nhỏ (`OLLAMA_NUM_PARALLEL=1`) -> chạy `sequential_research` (tuần tự cô lập ngữ cảnh).
    - Cloud / Đa luồng -> bung song song bằng LangGraph `Send("sub_agent_worker", ...)` (tối đa 3 nhánh).
    """
    existing_findings = state.get("sub_agent_findings") or []
    if existing_findings:
        return "specialists"

    raw_tasks = state.get("sub_tasks") or []
    if not raw_tasks and state.get("company_profile") is not None:
        raw_tasks = plan_bounded_subtasks(state["company_profile"], state.get("master_plan"))

    bounded = list(raw_tasks)[:MAX_SUBAGENTS]
    if len(bounded) < 2:
        return "specialists"

    if should_run_sequential_for_hardware():
        return "sequential_research"

    return [
        Send("sub_agent_worker", {"sub_task": task, "execution_mode": "parallel_send"})
        for task in bounded
    ]


def run_sub_agent_worker_node(payload: dict[str, Any]) -> dict[str, Any]:
    """Worker node nhận từng `Send()` từ Map-Reduce fan-out của LangGraph."""
    raw_task = payload["sub_task"]
    task = raw_task if isinstance(raw_task, SubTaskSpec) else SubTaskSpec.model_validate(raw_task)
    mode = str(payload.get("execution_mode", "parallel_send"))
    finding = execute_single_subagent(task, execution_mode=mode)
    return {"sub_agent_findings": [finding]}


def run_sequential_bounded_research_node(
    state: ISOAgentGraphState,
    *,
    rag: PartitionedAgenticRAG | None = None,
    router: GeminiRouter | None = None,
) -> dict[str, Any]:
    """Chạy tuần tự tối đa 3 Sub-Agent cô lập ngữ cảnh (tối ưu cho GPU VRAM 4–8 GB tránh nghẽn hàng đợi)."""
    raw_tasks = state.get("sub_tasks") or []
    if not raw_tasks and state.get("company_profile") is not None:
        raw_tasks = plan_bounded_subtasks(state["company_profile"], state.get("master_plan"))

    bounded = list(raw_tasks)[:MAX_SUBAGENTS]
    findings: list[SubAgentFinding] = []
    for task in bounded:
        t_obj = task if isinstance(task, SubTaskSpec) else SubTaskSpec.model_validate(task)
        findings.append(
            execute_single_subagent(
                t_obj,
                rag=rag,
                router=router,
                execution_mode="sequential_bounded",
            )
        )
    return {"sub_agent_findings": findings}


def run_research_aggregator_node(state: ISOAgentGraphState) -> dict[str, Any]:
    """Hợp nhất kết quả nén từ các Sub-Agent thành `research_brief_vi` sạch trước khi giao cho `specialists`."""
    findings = list(state.get("sub_agent_findings") or [])
    lines: list[str] = []
    modes_used: set[str] = set()
    aborted_count = 0

    for f in findings:
        f_obj = f if isinstance(f, SubAgentFinding) else SubAgentFinding.model_validate(f)
        modes_used.add(f_obj.execution_mode)
        if f_obj.aborted_due_to_budget:
            aborted_count += 1
        lines.append(f"### [{f_obj.sub_task_id}] {f_obj.topic}")
        for fact in f_obj.key_facts:
            lines.append(f"- {fact}")
        if f_obj.citations:
            lines.append(f"- *Nguồn:* {', '.join(f_obj.citations)}")
        for gap in f_obj.unresolved_gaps:
            lines.append(f"- *Lưu ý:* {gap}")

    brief = normalize_tcvn6909("\n".join(lines))
    mode_label = ", ".join(sorted(modes_used)) or "none"
    return {
        "research_brief_vi": brief,
        "handoff_log": [
            HandoffMessage(
                task_id=state.get("task_id", ""),
                from_agent="research_aggregator",
                to_agent="specialist_agents",
                skill_used="SK-04",
                status="completed",
                summary_vi=(
                    f"Đã tổng hợp {len(findings)} nhánh Sub-Agent cô lập (chế độ: {mode_label}"
                    + (f", dừng sớm theo ngân sách: {aborted_count}" if aborted_count else "")
                    + ") chuyển cho Specialist Agents."
                ),
            )
        ],
    }
