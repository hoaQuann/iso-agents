"""Lớp 2: Đồ thị Điều phối Đa Tác Nhân LangGraph tích hợp Trí Nhớ Bền Vững trên Web & Chạy từng tài liệu chống Timeout Vercel."""

from __future__ import annotations

import logging
from pathlib import Path
import time
from typing import Any
from uuid import uuid4

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from src.agents.boss_agent import run_boss_agent
from src.agents.drive_router_agent import run_drive_rag_router_agent
from src.agents.formatter_agent import run_formatter_agent
from src.agents.intake_agent import run_intake_agent
from src.agents.qa_critic_agent import run_qa_critic_agent
from src.agents.specialist_agents import run_specialist_agents
from src.agents.sub_agent_runner import (
    route_dynamic_research_branches,
    run_research_aggregator_node,
    run_sequential_bounded_research_node,
    run_sub_agent_worker_node,
)
from src.core.live_graph_bus import trace_live_node
from src.core.llm_router import get_gemini_router, token_budget_scope
from src.core.state import CompanyProfile, HandoffMessage, ISOAgentGraphState, MasterDocumentPlan
from src.core.telemetry import emit_agent_flow, record_trace_event
from src.knowledge.memory import ClientMemoryStore
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store
from src.protocols.mcp_client import DriveMCPClient

logger = logging.getLogger("iso_agent.workflow")


def _route_start(state: ISOAgentGraphState) -> str:
    """P1.4: Khi Pha 2 (HITL #2) đã có `master_plan` được phê duyệt, nhảy thẳng vào `drive_router`
    thay vì chạy lặp lại `intake -> boss` tốn thời gian & token LLM."""
    if state.get("hitl_1_approved") and state.get("master_plan") is not None:
        return "drive_router"
    return "intake"


def _after_intake(state: ISOAgentGraphState) -> str:
    if state.get("validation_errors"):
        return END
    return "boss"


def _after_boss_hitl_1(state: ISOAgentGraphState) -> str:
    if not state.get("hitl_1_approved", False):
        return END
    return "drive_router"


def _after_qa(state: ISOAgentGraphState) -> str:
    if state.get("qa_passed_all", False):
        return "finalize"
    retry = int(state.get("retry_count", 0))
    max_retries = int(state.get("max_retries", 3))
    if retry < max_retries:
        return "specialists"
    return "finalize"


def _run_finalize_node(state: ISOAgentGraphState) -> dict[str, Any]:
    task_id = state["task_id"]
    profile = state["company_profile"]
    rendered = state.get("rendered_files", {})
    out_dir = state.get("output_directory", "")

    drive = DriveMCPClient()
    project_folder = f"{task_id}_{profile.company_short_name}"
    uploaded = drive.upload_deliverables(list(rendered.values()), project_folder_name=project_folder)

    try:
        ClientMemoryStore().save_project(
            task_id=task_id,
            profile=profile,
            status="completed" if state.get("qa_passed_all") else "completed-with-warnings",
            output_dir=out_dir,
            owner_id=str(state.get("owner_id") or "admin"),
        )
    except Exception as exc:
        logger.warning("Không thể lưu lịch sử dự án '%s' vào client_projects: %s", task_id, exc)

    return {
        "uploaded_drive_links": uploaded,
        "status": "completed",
        "handoff_log": [
            HandoffMessage(
                task_id=task_id,
                from_agent="orchestrator",
                to_agent="user",
                skill_used="SK-10",
                status="completed",
                summary_vi=f"Hoàn tất quy trình! Đã xuất {len(rendered)} tài liệu chuẩn TCVN 6909:2001.",
                artifacts=list(rendered.values()),
            )
        ],
    }


def build_iso_workflow_graph(checkpointer: Any | None = None) -> Any:
    """Lắp ghép đồ thị đa tác nhân hoàn chỉnh trên LangGraph StateGraph (tích hợp Bounded Dynamic Sub-Agents `Send()`)."""
    builder = StateGraph(ISOAgentGraphState)

    builder.add_node("intake", trace_live_node("intake")(run_intake_agent))
    builder.add_node("boss", trace_live_node("boss", edge_from="intake")(run_boss_agent))
    builder.add_node("drive_router", trace_live_node("drive_router", edge_from="hitl_1")(run_drive_rag_router_agent))
    builder.add_node("sub_agent_worker", run_sub_agent_worker_node)
    builder.add_node("sequential_research", run_sequential_bounded_research_node)
    builder.add_node("research_aggregator", run_research_aggregator_node)
    builder.add_node("specialists", trace_live_node("specialist", edge_from="sub_agent_2")(run_specialist_agents))
    builder.add_node("formatter", trace_live_node("formatter", edge_from="specialist")(run_formatter_agent))
    builder.add_node("qa_critic", trace_live_node("qa_critic", edge_from="formatter")(run_qa_critic_agent))
    builder.add_node("finalize", trace_live_node("hitl_2", edge_from="qa_critic")(_run_finalize_node))

    builder.add_conditional_edges(START, _route_start, {"intake": "intake", "drive_router": "drive_router"})
    builder.add_conditional_edges("intake", _after_intake, {"boss": "boss", END: END})
    builder.add_conditional_edges("boss", _after_boss_hitl_1, {"drive_router": "drive_router", END: END})
    builder.add_conditional_edges(
        "drive_router",
        route_dynamic_research_branches,
        ["sub_agent_worker", "sequential_research", "specialists"],
    )
    builder.add_edge("sub_agent_worker", "research_aggregator")
    builder.add_edge("sequential_research", "research_aggregator")
    builder.add_edge("research_aggregator", "specialists")
    builder.add_edge("specialists", "formatter")
    builder.add_edge("formatter", "qa_critic")
    builder.add_conditional_edges(
        "qa_critic",
        _after_qa,
        {"specialists": "specialists", "finalize": "finalize"},
    )
    builder.add_edge("finalize", END)

    cp = checkpointer if checkpointer is not None else MemorySaver()
    return builder.compile(checkpointer=cp)


class ISOAgentOrchestrator:
    """Điều phối cấp cao tương thích cả Local (SQLite) lẫn Vercel Serverless (Cloud PostgreSQL)."""

    def __init__(self, web_store: PersistentWebMemoryStore | None = None) -> None:
        self.checkpointer = MemorySaver()
        self.graph = build_iso_workflow_graph(checkpointer=self.checkpointer)
        self.store = web_store or get_web_memory_store()
        self._sessions: dict[str, dict[str, Any]] = {}

    def _persist_artifacts_to_db(self, session_id: str, state: dict[str, Any]) -> None:
        """Lưu toàn bộ file .docx đã sinh vào DB để tải về bất cứ lúc nào (ngay cả sau khi Vercel /tmp bị xóa)."""
        task_id = str(state.get("task_id", ""))
        rendered = state.get("rendered_files", {})
        asts = state.get("drafted_asts", {})
        qa_reports = state.get("qa_reports", {})
        owner_id = str(state.get("owner_id") or "").strip() or None

        for doc_code, fpath_str in rendered.items():
            p = Path(fpath_str)
            if not p.exists():
                continue
            ast = asts.get(doc_code)
            subfolder = ast.output_subfolder if ast is not None else ""
            qa = qa_reports.get(doc_code)
            qa_ok = qa.passed if qa is not None else True
            self.store.save_generated_docx(
                session_id=session_id,
                task_id=task_id,
                doc_code=doc_code,
                file_path=p,
                subfolder=subfolder,
                qa_passed=qa_ok,
                owner_id=owner_id,
            )

    @staticmethod
    def _snapshot_token_usage() -> tuple[Any, dict[str, int], Any | None, dict[str, int]]:
        from src.core.llm_router import get_chat_router

        main_r = get_gemini_router()
        main_snap = main_r.usage_snapshot()
        chat_r = get_chat_router()
        if chat_r is not main_r:
            return main_r, main_snap, chat_r, chat_r.usage_snapshot()
        return main_r, main_snap, None, {}

    @staticmethod
    def _compute_token_delta(
        snap: tuple[Any, dict[str, int], Any | None, dict[str, int]],
    ) -> dict[str, int]:
        main_r, main_before, chat_r, chat_before = snap
        d_main = main_r.usage_delta(main_before)
        if chat_r is None:
            return d_main
        d_chat = chat_r.usage_delta(chat_before)
        return {
            "prompt_tokens": d_main["prompt_tokens"] + d_chat["prompt_tokens"],
            "completion_tokens": d_main["completion_tokens"] + d_chat["completion_tokens"],
            "total_tokens": d_main["total_tokens"] + d_chat["total_tokens"],
        }

    def create_plan_hitl1(
        self,
        profile: CompanyProfile,
        *,
        task_id: str | None = None,
        session_id: str | None = None,
        hitl_1_feedback: str = "",
        owner_id: str = "admin",
    ) -> dict[str, Any]:
        """Pha 1 (Intake -> Boss -> HITL #1) kèm lưu bền vững vào PersistentWebMemoryStore."""
        t0 = time.perf_counter()
        u_snap = self._snapshot_token_usage()
        tid = task_id or f"ISO-{uuid4().hex[:8].upper()}"
        sid = session_id or f"SES-{tid}"
        clean_owner = self.store._infer_owner_id(sid, owner_id)
        self.store.ensure_session(sid, title=profile.company_full_name[:55], owner_id=clean_owner)

        initial_state: ISOAgentGraphState = {
            "task_id": tid,
            "company_profile": profile,
            "hitl_1_approved": False,
            "hitl_1_feedback": hitl_1_feedback,
            "retry_count": 0,
            "max_retries": 3,
            "handoff_log": [],
        }
        config = {"configurable": {"thread_id": tid}}
        with token_budget_scope(get_gemini_router().max_budget_tokens):
            result = dict(self.graph.invoke(initial_state, config=config))
        result["session_id"] = sid
        result["owner_id"] = clean_owner
        self._sessions[tid] = result
        self.store.save_workflow_state(sid, result)
        try:
            ClientMemoryStore(db=self.store.db).save_project(
                task_id=tid,
                profile=profile,
                status=str(result.get("status") or "hitl_1_pending"),
                owner_id=clean_owner,
            )
        except Exception as exc:
            logger.debug("Bỏ qua lưu sơ bộ client_projects cho '%s': %s", tid, exc)

        # Ghi mốc HITL #1 vào lịch sử trò chuyện để trợ lý luôn nhớ ngữ cảnh
        plan: MasterDocumentPlan | None = result.get("master_plan")
        if plan is not None:
            emit_agent_flow(
                tid,
                "hitl_1",
                "hitl_paused",
                edge_from="boss",
                edge_to="hitl_1",
                meta={"docs_count": len(plan.documents)},
            )
            self.store.append_message(
                sid,
                role="assistant",
                agent_name="boss_agent",
                content=(
                    f"[HITL #1 — Mã `{tid}`] {plan.summary_vi}\n"
                    f"Danh mục dự kiến: {', '.join(d.doc_code for d in plan.documents)}."
                ),
                metadata={"event": "hitl_1_plan", "task_id": tid},
            )
        _wf_router = get_gemini_router()
        record_trace_event(
            "workflow_plan",
            payload={
                "task_id": tid,
                "session_id": sid,
                "provider": _wf_router.provider,
                "model": _wf_router.resolve_model_name("gemini_pro"),
                "status": str(result.get("status", "")),
                "is_integrated_ims": bool(plan.is_integrated_ims) if plan is not None else False,
                "doc_count": len(plan.documents) if plan is not None else 0,
                "deduplicated_count": len(plan.deduplicated_items) if plan is not None else 0,
                "sub_tasks_count": len(result.get("sub_tasks") or []),
                "validation_errors_count": len(result.get("validation_errors") or []),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                **self._compute_token_delta(u_snap),
            },
        )
        return result

    def _resolve_task_state(self, task_id: str, updated_state: dict[str, Any] | None = None) -> tuple[str, dict[str, Any]]:
        """Khôi phục state từ RAM hoặc từ PostgreSQL/SQLite (đảm bảo chạy xuyên các Serverless Instance trên Vercel)."""
        if updated_state and "company_profile" in updated_state:
            sid = str(updated_state.get("session_id") or f"SES-{task_id}")
            return sid, dict(updated_state)
        if task_id in self._sessions and "company_profile" in self._sessions[task_id]:
            st = dict(self._sessions[task_id])
            return str(st.get("session_id") or f"SES-{task_id}"), st
        loaded = self.store.load_workflow_state_by_task(task_id)
        if loaded is not None:
            sid, st = loaded
            st["session_id"] = sid
            return sid, st
        raise KeyError(f"Không tìm thấy phiên làm việc task_id='{task_id}'.")

    def approve_and_execute(
        self,
        task_id: str,
        *,
        updated_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Pha 2 (Batch): Phê duyệt HITL #1 -> Sản xuất toàn bộ hồ sơ -> Lưu file .docx bền vững vào DB."""
        t0 = time.perf_counter()
        u_snap = self._snapshot_token_usage()
        sid, base = self._resolve_task_state(task_id, updated_state=updated_state)
        base["hitl_1_approved"] = True
        emit_agent_flow(task_id, "hitl_1", "done", meta={"approved": True})
        config = {"configurable": {"thread_id": f"{task_id}-exec"}}
        with token_budget_scope(get_gemini_router().max_budget_tokens):
            result = dict(self.graph.invoke(base, config=config))
        result["session_id"] = sid
        if base.get("owner_id"):
            result["owner_id"] = base["owner_id"]
        else:
            ses = self.store.get_session(sid)
            if ses and ses.get("owner_id"):
                result["owner_id"] = ses["owner_id"]
        emit_agent_flow(
            task_id,
            "hitl_2",
            "hitl_paused" if result.get("rendered_files") else "done",
            edge_from="qa_critic",
            edge_to="hitl_2",
            meta={"rendered_count": len(result.get("rendered_files") or {}), "qa_passed_all": bool(result.get("qa_passed_all"))},
        )

        self._sessions[task_id] = result
        self._persist_artifacts_to_db(sid, result)
        self.store.save_workflow_state(sid, result)

        self.store.append_message(
            sid,
            role="assistant",
            agent_name="qa_critic_agent",
            content=(
                f"[HITL #2 — Mã `{task_id}`] Đã hoàn tất sản xuất {len(result.get('rendered_files', {}))} tài liệu Word chuẩn TCVN 6909:2001. "
                f"Kiểm định QA 3 tầng: {'ĐẠT 100%' if result.get('qa_passed_all') else 'Cần rà soát cảnh báo'}."
            ),
            metadata={"event": "hitl_2_complete", "task_id": task_id},
        )
        _wf_router = get_gemini_router()
        record_trace_event(
            "workflow_execute",
            payload={
                "task_id": task_id,
                "session_id": sid,
                "provider": _wf_router.provider,
                "model": _wf_router.resolve_model_name("gemini_pro"),
                "is_rollup_span": True,
                "status": str(result.get("status", "")),
                "rendered_count": len(result.get("rendered_files") or {}),
                "qa_passed_all": bool(result.get("qa_passed_all", False)),
                "retry_count": int(result.get("retry_count", 0)),
                "staged_skill_patch_id": str(result.get("staged_skill_patch_id") or ""),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                **self._compute_token_delta(u_snap),
            },
        )
        return result

    def execute_single_document(self, task_id: str, doc_code: str) -> dict[str, Any]:
        """Chạy riêng lẻ 1 mã tài liệu (Drive/RAG -> Specialist -> Formatter TCVN 6909 -> QA 3 tầng -> Lưu DB).
        Thiết kế chuyên biệt để Web UI gọi từng tài liệu trên Vercel Free Plan không bao giờ bị Timeout!
        """
        t0 = time.perf_counter()
        u_snap = self._snapshot_token_usage()
        sid, base = self._resolve_task_state(task_id)
        plan: MasterDocumentPlan = base["master_plan"]
        target_doc = next((d for d in plan.documents if d.doc_code == doc_code), None)
        if target_doc is None:
            raise KeyError(f"Không tìm thấy mã tài liệu '{doc_code}' trong kế hoạch '{task_id}'.")

        # Chạy mini-pipeline đúng 1 tài liệu
        sub_plan = plan.model_copy(deep=True)
        sub_plan.documents = [target_doc]

        # Tái sử dụng kết quả Bounded Dynamic Sub-Agents nếu đã chạy 1 lần ở tài liệu đầu tiên (trong scope ngân sách riêng)
        emit_agent_flow(task_id, "hitl_1", "done", meta={"approved": True, "doc_code": doc_code})
        with token_budget_scope(get_gemini_router().max_budget_tokens):
            if not base.get("sub_agent_findings") and base.get("sub_tasks"):
                seq_upd = run_sequential_bounded_research_node(base)  # type: ignore[arg-type]
                base["sub_agent_findings"] = seq_upd.get("sub_agent_findings", [])
                agg_upd = run_research_aggregator_node(base)  # type: ignore[arg-type]
                base["research_brief_vi"] = agg_upd.get("research_brief_vi", "")

            sub_state: ISOAgentGraphState = {
                "task_id": task_id,
                "session_id": sid,
                "company_profile": base["company_profile"],
                "drive_tree_text": base.get("drive_tree_text", ""),
                "drive_tree_nodes": base.get("drive_tree_nodes", []),
                "master_plan": sub_plan,
                "sub_tasks": base.get("sub_tasks", []),
                "sub_agent_findings": base.get("sub_agent_findings", []),
                "research_brief_vi": base.get("research_brief_vi", ""),
                "hitl_1_approved": True,
                "retry_count": 0,
                "max_retries": 3,
                "prior_qa_errors": [],
                "handoff_log": [],
            }

            # 1. Drive/RAG router -> 2. Specialist -> 3. Formatter -> 4. QA (tối đa 3 vòng)
            emit_agent_flow(task_id, "drive_router", "running", edge_from="hitl_1", edge_to="drive_router", meta={"doc_code": doc_code})
            upd_route = run_drive_rag_router_agent(sub_state)
            sub_state.update(upd_route)  # type: ignore[arg-type]
            emit_agent_flow(task_id, "drive_router", "done", meta={"doc_code": doc_code})

            for attempt in range(3):
                emit_agent_flow(
                    task_id,
                    "specialist",
                    "running",
                    edge_from="qa_critic" if attempt > 0 else "drive_router",
                    edge_to="specialist",
                    meta={"doc_code": doc_code, "retry": f"{attempt}/3" if attempt > 0 else "0"},
                )
                upd_spec = run_specialist_agents(sub_state)
                sub_state.update(upd_spec)  # type: ignore[arg-type]
                emit_agent_flow(task_id, "specialist", "done", meta={"doc_code": doc_code})

                emit_agent_flow(task_id, "formatter", "running", edge_from="specialist", edge_to="formatter", meta={"doc_code": doc_code})
                upd_fmt = run_formatter_agent(sub_state)
                sub_state.update(upd_fmt)  # type: ignore[arg-type]
                emit_agent_flow(task_id, "formatter", "done", meta={"doc_code": doc_code})

                emit_agent_flow(task_id, "qa_critic", "running", edge_from="formatter", edge_to="qa_critic", meta={"doc_code": doc_code})
                upd_qa = run_qa_critic_agent(sub_state)
                sub_state.update(upd_qa)  # type: ignore[arg-type]
                if sub_state.get("qa_passed_all"):
                    emit_agent_flow(task_id, "qa_critic", "done", meta={"doc_code": doc_code, "passed": True})
                    break
                emit_agent_flow(
                    task_id,
                    "qa_critic",
                    "error",
                    meta={"doc_code": doc_code, "passed": False, "retry": f"{attempt + 1}/3"},
                )

        # Hợp nhất kết quả 1 tài liệu vào state tổng của phiên và lưu bền vững vào DB
        base.setdefault("template_contexts", {}).update(sub_state.get("template_contexts", {}))
        base.setdefault("rag_contexts", {}).update(sub_state.get("rag_contexts", {}))
        base.setdefault("drafted_asts", {}).update(sub_state.get("drafted_asts", {}))
        base.setdefault("rendered_files", {}).update(sub_state.get("rendered_files", {}))
        base.setdefault("qa_reports", {}).update(sub_state.get("qa_reports", {}))
        base["output_directory"] = sub_state.get("output_directory", base.get("output_directory", ""))
        base["hitl_1_approved"] = True

        # Cập nhật trạng thái tổng
        all_codes = {d.doc_code for d in plan.documents}
        done_codes = set(base["rendered_files"].keys())
        base["qa_passed_all"] = all(
            rep.passed for rep in base["qa_reports"].values()
        ) and done_codes.issuperset(all_codes)
        base["status"] = "completed" if done_codes.issuperset(all_codes) else "working"

        self._sessions[task_id] = base
        self._persist_artifacts_to_db(sid, sub_state)  # type: ignore[arg-type]
        self.store.save_workflow_state(sid, base)
        all_done_now = done_codes.issuperset(all_codes)
        emit_agent_flow(
            task_id,
            "hitl_2",
            "done" if all_done_now else "hitl_paused",
            edge_from="qa_critic",
            edge_to="hitl_2",
            meta={"doc_code": doc_code, "completed": len(done_codes), "total": len(all_codes)},
        )

        # Đồng bộ lịch sử dự án vào `client_projects` (khớp với nhánh batch `_run_finalize_node`)
        try:
            proj_status = (
                "completed"
                if (done_codes.issuperset(all_codes) and base["qa_passed_all"])
                else ("completed-with-warnings" if done_codes.issuperset(all_codes) else "working")
            )
            ClientMemoryStore(db=self.store.db).save_project(
                task_id=task_id,
                profile=base["company_profile"],
                status=proj_status,
                output_dir=str(base.get("output_directory", "")),
                owner_id=str(base.get("owner_id") or (self.store.get_session(sid) or {}).get("owner_id") or "admin"),
            )
        except Exception as exc:
            logger.warning("Không thể lưu lịch sử dự án '%s' vào client_projects: %s", task_id, exc)

        qa_rep = sub_state["qa_reports"][doc_code]
        _wf_router = get_gemini_router()
        record_trace_event(
            "workflow_doc",
            payload={
                "task_id": task_id,
                "session_id": sid,
                "provider": _wf_router.provider,
                "model": _wf_router.resolve_model_name("gemini_flash"),
                "is_rollup_span": True,
                "doc_code": doc_code,
                "qa_passed": bool(qa_rep.passed),
                "issues_count": len(qa_rep.issues),
                "completed_count": len(done_codes),
                "total_count": len(all_codes),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                **self._compute_token_delta(u_snap),
            },
        )
        return {
            "task_id": task_id,
            "session_id": sid,
            "doc_code": doc_code,
            "qa_report": qa_rep.model_dump(mode="json"),
            "completed_count": len(done_codes),
            "total_count": len(all_codes),
            "all_done": done_codes.issuperset(all_codes),
        }

    def run_end_to_end(
        self,
        profile: CompanyProfile,
        *,
        task_id: str | None = None,
        session_id: str | None = None,
    ) -> dict[str, Any]:
        plan_res = self.create_plan_hitl1(profile, task_id=task_id, session_id=session_id)
        return self.approve_and_execute(plan_res["task_id"], updated_state=plan_res)

    def get_session(self, task_id: str) -> dict[str, Any] | None:
        if task_id in self._sessions:
            return self._sessions[task_id]
        loaded = self.store.load_workflow_state_by_task(task_id)
        if loaded is not None:
            sid, st = loaded
            st["session_id"] = sid
            return st
        return None


_DEFAULT_ORCHESTRATOR: ISOAgentOrchestrator | None = None


def get_orchestrator() -> ISOAgentOrchestrator:
    global _DEFAULT_ORCHESTRATOR
    if _DEFAULT_ORCHESTRATOR is None:
        _DEFAULT_ORCHESTRATOR = ISOAgentOrchestrator()
    return _DEFAULT_ORCHESTRATOR