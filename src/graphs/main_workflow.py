"""Lớp 2: Đồ thị Điều phối Đa Tác Nhân bằng LangGraph (StateGraph + Checkpointer + HITL #1/#2 + QA Reflection Loop)."""

from __future__ import annotations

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
from src.core.state import CompanyProfile, HandoffMessage, ISOAgentGraphState
from src.knowledge.memory import ClientMemoryStore
from src.protocols.mcp_client import DriveMCPClient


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
    """Lưu lịch sử dự án vào Long-term Memory và chuẩn bị phát hành (đẩy Google Drive nếu cấu hình)."""
    task_id = state["task_id"]
    profile = state["company_profile"]
    rendered = state.get("rendered_files", {})
    out_dir = state.get("output_directory", "")

    drive = DriveMCPClient()
    project_folder = f"{task_id}_{profile.company_short_name}"
    uploaded = drive.upload_deliverables(list(rendered.values()), project_folder_name=project_folder)

    memory = ClientMemoryStore()
    memory.save_project(
        task_id=task_id,
        profile=profile,
        status="completed" if state.get("qa_passed_all") else "completed-with-warnings",
        output_dir=out_dir,
    )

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
                summary_vi=f"Hoàn tất quy trình! Đã xuất {len(rendered)} tài liệu chuẩn TCVN 6909:2001 tại '{out_dir}'.",
                artifacts=list(rendered.values()),
            )
        ],
    }


def build_iso_workflow_graph(checkpointer: Any | None = None) -> Any:
    """Lắp ghép đồ thị 6 tác nhân hoàn chỉnh trên LangGraph StateGraph."""
    builder = StateGraph(ISOAgentGraphState)

    builder.add_node("intake", run_intake_agent)
    builder.add_node("boss", run_boss_agent)
    builder.add_node("drive_router", run_drive_rag_router_agent)
    builder.add_node("specialists", run_specialist_agents)
    builder.add_node("formatter", run_formatter_agent)
    builder.add_node("qa_critic", run_qa_critic_agent)
    builder.add_node("finalize", _run_finalize_node)

    builder.add_edge(START, "intake")
    builder.add_conditional_edges("intake", _after_intake, {"boss": "boss", END: END})
    builder.add_conditional_edges("boss", _after_boss_hitl_1, {"drive_router": "drive_router", END: END})
    builder.add_edge("drive_router", "specialists")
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
    """Lớp điều khiển cấp cao phục vụ cả FastAPI, Streamlit UI và kiểm thử tự động."""

    def __init__(self) -> None:
        self.checkpointer = MemorySaver()
        self.graph = build_iso_workflow_graph(checkpointer=self.checkpointer)
        self._sessions: dict[str, dict[str, Any]] = {}

    def create_plan_hitl1(
        self,
        profile: CompanyProfile,
        *,
        task_id: str | None = None,
        hitl_1_feedback: str = "",
    ) -> dict[str, Any]:
        """Pha 1 (Chạy Intake -> Boss -> Dừng tại HITL #1 để người dùng duyệt kế hoạch IMS)."""
        tid = task_id or f"ISO-{uuid4().hex[:8].upper()}"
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
        result = self.graph.invoke(initial_state, config=config)
        self._sessions[tid] = dict(result)
        return dict(result)

    def approve_and_execute(
        self,
        task_id: str,
        *,
        updated_state: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Pha 2 (Sau khi người dùng phê duyệt HITL #1 -> Chạy Drive/RAG Router -> Specialists -> Formatter -> QA -> Finalize)."""
        base = dict(updated_state or self._sessions.get(task_id, {}))
        if not base or "company_profile" not in base:
            raise KeyError(f"Không tìm thấy phiên làm việc task_id='{task_id}'.")

        base["hitl_1_approved"] = True
        # Gọi trực tiếp từ drive_router -> specialists -> formatter -> qa_critic -> finalize trên cùng StateGraph
        config = {"configurable": {"thread_id": f"{task_id}-exec"}}
        result = self.graph.invoke(base, config=config)
        self._sessions[task_id] = dict(result)
        return dict(result)

    def run_end_to_end(self, profile: CompanyProfile, *, task_id: str | None = None) -> dict[str, Any]:
        """Chạy trọn luồng tự động (tự phê duyệt HITL #1) cho kịch bản batch/test."""
        tid = task_id or f"ISO-{uuid4().hex[:8].upper()}"
        initial_state: ISOAgentGraphState = {
            "task_id": tid,
            "company_profile": profile,
            "hitl_1_approved": True,
            "retry_count": 0,
            "max_retries": 3,
            "handoff_log": [],
        }
        config = {"configurable": {"thread_id": tid}}
        result = self.graph.invoke(initial_state, config=config)
        self._sessions[tid] = dict(result)
        return dict(result)

    def get_session(self, task_id: str) -> dict[str, Any] | None:
        return self._sessions.get(task_id)


_DEFAULT_ORCHESTRATOR: ISOAgentOrchestrator | None = None


def get_orchestrator() -> ISOAgentOrchestrator:
    global _DEFAULT_ORCHESTRATOR
    if _DEFAULT_ORCHESTRATOR is None:
        _DEFAULT_ORCHESTRATOR = ISOAgentOrchestrator()
    return _DEFAULT_ORCHESTRATOR
