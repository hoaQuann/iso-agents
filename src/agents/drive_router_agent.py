"""Agent 3: Drive Navigator & Partitioned RAG Router Agent (Skills SK-02 & SK-04)."""

from __future__ import annotations

from typing import Any

from src.core.skill_loader import get_skill_registry
from src.core.state import HandoffMessage, ISOAgentGraphState
from src.knowledge.rag_pipeline import get_rag_pipeline
from src.protocols.mcp_client import DriveMCPClient


def run_drive_rag_router_agent(state: ISOAgentGraphState) -> dict[str, Any]:
    """Khớp từng tài liệu kế hoạch với file mẫu từ cây Drive + truy xuất song song đa kho tri thức RAG."""
    task_id = state["task_id"]
    profile = state["company_profile"]
    plan = state["master_plan"]
    tree_nodes = state.get("drive_tree_nodes", [])

    skill_drive = get_skill_registry().get("SK-02")
    drive = DriveMCPClient()
    rag = get_rag_pipeline()

    if not tree_nodes:
        tree_info = drive.get_directory_tree(max_depth=10)
        tree_nodes = tree_info["nodes"]

    template_contexts: dict[str, dict[str, Any]] = {}
    rag_contexts: dict[str, list[dict[str, Any]]] = {}

    updated_plan = plan.model_copy(deep=True)

    for doc_item in updated_plan.documents:
        # 1. Nếu tài liệu đã ghim sẵn file mẫu cụ thể (chế độ CLONE_TEMPLATE — Phương án A), giữ nguyên file đó!
        if doc_item.selected_template_id:
            tpl_info = drive.fetch_and_inspect_template(doc_item.selected_template_id)
        else:
            # Chọn đúng file mẫu từ sơ đồ cây Drive đã đọc trước
            search_kws = [
                doc_item.doc_code,
                doc_item.drive_folder_hint,
                doc_item.doc_type,
                doc_item.doc_title,
            ] + doc_item.standards_covered
            candidates = drive.search_tree_nodes(tree_nodes, keywords=search_kws, top_k=3)
            if candidates:
                chosen = candidates[0]
                doc_item.selected_template_id = chosen["id"]
                doc_item.selected_template_path = chosen["path"]
                tpl_info = drive.fetch_and_inspect_template(chosen["id"])
            else:
                tpl_info = {
                    "exists": False,
                    "file_name": "(Soạn mới từ khung RAG)",
                    "legacy_company_names": [],
                    "placeholders": [],
                    "text_preview": "",
                }
        template_contexts[doc_item.doc_code] = tpl_info

        # 2. Định tuyến & gọi song song nhiều kho RAG theo phân luồng rõ ràng
        rag_query = (
            f"{doc_item.doc_title} {' '.join(doc_item.standards_covered)} "
            f"{profile.scopes.application_scope}"
        )
        chunks = rag.multi_bucket_search(
            rag_query,
            buckets=doc_item.rag_buckets or None,
            top_k_per_bucket=3,
        )
        rag_contexts[doc_item.doc_code] = [c.to_dict() for c in chunks]

    total_hits = sum(len(v) for v in rag_contexts.values())
    matched_tpls = sum(1 for d in updated_plan.documents if d.selected_template_id)

    return {
        "master_plan": updated_plan,
        "template_contexts": template_contexts,
        "rag_contexts": rag_contexts,
        "status": "working",
        "handoff_log": [
            HandoffMessage(
                task_id=task_id,
                from_agent="drive_router_agent",
                to_agent="specialist_agents",
                skill_used=f"{skill_drive.skill_id}+SK-04",
                status="completed",
                summary_vi=(
                    f"Đã ánh xạ {matched_tpls}/{len(updated_plan.documents)} mẫu tài liệu từ cây Google Drive "
                    f"và truy xuất {total_hits} đoạn tri thức từ các kho RAG phân luồng."
                ),
            )
        ],
    }
