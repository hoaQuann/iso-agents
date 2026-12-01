"""Lớp 1 & 5: FastAPI Backend mở REST API, Upload PDF/Ảnh, HITL Resume, SSE Streaming & A2A AgentCard."""

from __future__ import annotations

import json
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel
from sse_starlette.sse import EventSourceResponse

from src.core.settings import get_settings
from src.core.skill_loader import get_skill_registry
from src.core.state import CompanyProfile
from src.graphs.main_workflow import get_orchestrator
from src.knowledge.ingestion import ingest_all_knowledge_buckets
from src.knowledge.memory import ClientMemoryStore
from src.knowledge.rag_pipeline import get_rag_pipeline
from src.protocols.a2a_server import build_agent_card
from src.protocols.mcp_client import DriveMCPClient
from src.tools.multimodal_parsers import (
    extract_production_flowchart,
    parse_org_chart_pdf,
    parse_trainees_file,
)


app = FastAPI(
    title="ISO Agent Platform API",
    version="0.1.0",
    description="API Điều phối Multi-Agent AI soạn thảo hồ sơ ISO / NSCL / Hợp chuẩn - Hợp quy / Đào tạo chuẩn TCVN 6909:2001.",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class RAGSearchRequest(BaseModel):
    query: str
    buckets: list[str] | None = None
    top_k_per_bucket: int = 3


class PlanRequest(BaseModel):
    profile: CompanyProfile
    hitl_1_feedback: str = ""


@app.get("/health")
def health() -> dict[str, Any]:
    settings = get_settings()
    return {
        "status": "ok",
        "dry_run_mode": settings.effective_dry_run,
        "gdrive_mode": settings.gdrive_auth_mode,
        "rag_backend": settings.rag_backend,
    }


@app.get("/.well-known/agent.json")
def a2a_agent_card() -> dict[str, Any]:
    """Công khai AgentCard chuẩn A2A Protocol."""
    settings = get_settings()
    return build_agent_card(base_url=f"http://{settings.api_host}:{settings.api_port}")


@app.get("/api/v1/skills")
def list_skills() -> list[dict[str, Any]]:
    registry = get_skill_registry()
    return [
        {
            "skill_id": s.skill_id,
            "name": s.name,
            "owner_agent": s.owner_agent,
            "model_tier": s.model_tier,
            "allowed_tools": s.allowed_tools,
            "knowledge_buckets": s.knowledge_buckets,
            "handoff_targets": s.handoff_targets,
        }
        for s in registry.list_all()
    ]


@app.get("/api/v1/drive/tree")
def get_drive_tree(max_depth: int = 5) -> dict[str, Any]:
    """Đọc sơ đồ cây thư mục Google Drive (Tree-First)."""
    return DriveMCPClient().get_directory_tree(max_depth=max_depth)


@app.post("/api/v1/rag/ingest")
def trigger_rag_ingest() -> dict[str, Any]:
    """Nạp lại toàn bộ 6 kho tri thức phân luồng từ thư mục knowledge_base/."""
    counts = ingest_all_knowledge_buckets(clear_existing=True)
    return {"status": "ingested", "chunks_per_bucket": counts}


@app.post("/api/v1/rag/search")
def rag_search(req: RAGSearchRequest) -> dict[str, Any]:
    rag = get_rag_pipeline()
    hits = rag.multi_bucket_search(req.query, buckets=req.buckets, top_k_per_bucket=req.top_k_per_bucket)
    return {
        "query": req.query,
        "selected_buckets": req.buckets or rag.route_buckets_for_query(req.query),
        "results": [h.to_dict() for h in hits],
    }


@app.post("/api/v1/upload/org-pdf")
async def upload_org_pdf(file: UploadFile = File(...)) -> dict[str, Any]:
    """Tải PDF cơ cấu tổ chức -> scan thành cây phân cấp phòng ban (OrgTree JSON)."""
    upload_dir = get_settings().resolved_output_dir / "_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    target = upload_dir / f"{uuid4().hex[:8]}_{file.filename or 'org_chart.pdf'}"
    target.write_bytes(await file.read())
    org_tree = parse_org_chart_pdf(target)
    return {
        "saved_path": str(target),
        "org_tree": org_tree.model_dump(),
        "ascii_tree": org_tree.to_ascii_tree(),
    }


@app.post("/api/v1/upload/flowchart-image")
async def upload_flowchart_image(file: UploadFile = File(...)) -> dict[str, Any]:
    """Tải hình ảnh Lưu đồ sản xuất -> trích xuất công đoạn bằng Gemini Vision."""
    upload_dir = get_settings().resolved_output_dir / "_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    target = upload_dir / f"{uuid4().hex[:8]}_{file.filename or 'flowchart.png'}"
    target.write_bytes(await file.read())
    flow = extract_production_flowchart(target)
    return {"saved_path": str(target), "production_flow": flow.model_dump()}


@app.post("/api/v1/upload/trainees")
async def upload_trainees(file: UploadFile = File(...)) -> dict[str, Any]:
    """Tải Excel/CSV danh sách học viên."""
    upload_dir = get_settings().resolved_output_dir / "_uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    target = upload_dir / f"{uuid4().hex[:8]}_{file.filename or 'trainees.xlsx'}"
    target.write_bytes(await file.read())
    trainees = parse_trainees_file(target)
    return {"saved_path": str(target), "count": len(trainees), "trainees": [t.model_dump() for t in trainees]}


@app.post("/api/v1/plan")
def create_plan(req: PlanRequest) -> dict[str, Any]:
    """Pha 1: Chạy Intake + Boss Agent lập kế hoạch tích hợp IMS & dừng tại HITL #1."""
    orch = get_orchestrator()
    res = orch.create_plan_hitl1(req.profile, hitl_1_feedback=req.hitl_1_feedback)
    return {
        "task_id": res["task_id"],
        "status": res.get("status"),
        "validation_errors": res.get("validation_errors", []),
        "drive_tree_text": res.get("drive_tree_text", ""),
        "master_plan": res["master_plan"].model_dump() if "master_plan" in res else None,
        "handoff_log": [m.model_dump() for m in res.get("handoff_log", [])],
    }


@app.post("/api/v1/execute/{task_id}")
def approve_and_execute(task_id: str) -> dict[str, Any]:
    """Pha 2: Phê duyệt HITL #1 -> Chạy trọn luồng Drive Router, Specialists song song, Formatter TCVN 6909 & QA Critic."""
    orch = get_orchestrator()
    try:
        res = orch.approve_and_execute(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return {
        "task_id": res["task_id"],
        "status": res.get("status"),
        "qa_passed_all": res.get("qa_passed_all", False),
        "retry_count": res.get("retry_count", 0),
        "output_directory": res.get("output_directory", ""),
        "rendered_files": res.get("rendered_files", {}),
        "qa_reports": {k: v.model_dump() for k, v in res.get("qa_reports", {}).items()},
        "handoff_log": [m.model_dump() for m in res.get("handoff_log", [])],
    }


@app.get("/api/v1/stream/{task_id}")
async def stream_task_events(task_id: str) -> EventSourceResponse:
    """SSE Streaming nhật ký tương tác (Handoff Log) của từng Agent."""
    orch = get_orchestrator()
    session = orch.get_session(task_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy task_id={task_id}")

    async def event_gen():
        for msg in session.get("handoff_log", []):
            yield {"event": "handoff", "data": json.dumps(msg.model_dump(), ensure_ascii=False)}
        yield {"event": "done", "data": json.dumps({"status": session.get("status", "unknown")})}

    return EventSourceResponse(event_gen())


@app.get("/api/v1/download/{task_id}/bundle.zip")
def download_zip_bundle(task_id: str) -> StreamingResponse:
    """Nén toàn bộ bộ tài liệu .docx chuẩn TCVN 6909:2001 thành 1 file ZIP để tải về."""
    orch = get_orchestrator()
    session = orch.get_session(task_id)
    if not session or not session.get("rendered_files"):
        raise HTTPException(status_code=404, detail="Chưa có tài liệu xuất bản cho phiên này.")

    buf = BytesIO()
    out_root = Path(session.get("output_directory", ""))
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fpath_str in session["rendered_files"].values():
            p = Path(fpath_str)
            if p.exists():
                arc = str(p.relative_to(out_root)) if out_root and p.is_relative_to(out_root) else p.name
                zf.write(p, arcname=arc)
    buf.seek(0)
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{task_id}_Bo_Ho_So_ISO.zip"'},
    )


@app.get("/api/v1/projects")
def list_recent_projects() -> list[dict[str, Any]]:
    return ClientMemoryStore().list_recent_projects(limit=20)
