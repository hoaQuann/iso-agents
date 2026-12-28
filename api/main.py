"""Lớp 1 & 5: FastAPI Backend cho cả Local & Vercel Serverless — Persistent Conversation Memory, Chat RAG, HITL, Per-Doc Execution & A2A."""

from __future__ import annotations

from contextlib import asynccontextmanager
import asyncio
import json
import re
import secrets
import tempfile
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any, AsyncIterator, Literal
from urllib.parse import quote
from uuid import uuid4

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse

from api.auth_routes import auth_router
from api.forms_bulk_routes import forms_bulk_router
from api.ocr_routes import ocr_router
from api.sales_routes import sales_router
from api.telegram_webapp_routes import tg_webapp_router
from api.enterprise_routes import enterprise_router
from api.capability_routes import router as capability_router
from api.pricing_routes import router as pricing_router
from api.crm_routes import router as crm_router
from src import __version__
from src.agents.chat_memory_agent import run_chat_with_memory
from src.agents.form_builder_agent import document_ast_sha256, extract_operational_form_drafts
from src.core.live_graph_bus import live_graph_bus
from src.core.settings import PROJECT_ROOT, get_settings
from src.core.skill_loader import get_skill_registry
from src.core.state import CompanyProfile, OperationalFormDraft, OperationalFormField
from src.core.telemetry import emit_agent_flow
from src.core.user_auth import (
    ADMIN_PRINCIPAL,
    AuthPrincipal,
    get_session_signing_secret,
    get_user_auth_store,
    is_member_route_allowed,
    verify_session_token,
)
from src.formatting.operational_form_renderer import (
    render_operational_form_docx,
    render_operational_form_xlsx,
)
from src.graphs.main_workflow import get_orchestrator
from src.knowledge.ingestion import (
    ingest_all_knowledge_buckets,
    ingest_single_file_to_bucket,
    sync_drive_folder_to_rag,
)
from src.knowledge.memory import ClientMemoryStore
from src.knowledge.persistent_store import get_web_memory_store
from src.knowledge.rag_pipeline import allowed_buckets_for_principal, get_rag_pipeline
from src.knowledge.staging_memory import get_staging_store
from src.protocols.a2a_server import build_agent_card
from src.protocols.mcp_client import DriveMCPClient
from src.tools.multimodal_parsers import (
    extract_production_flowchart,
    parse_org_chart_pdf,
    parse_trainees_file,
)


_ACTIVE_GATEWAY: Any | None = None
_ACTIVE_SCHEDULER: Any | None = None


@asynccontextmanager
async def _app_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Khởi động & tắt sạch Messaging Gateway (Telegram Fail-Closed) và Proactive Cron Engine khi ENABLE_GATEWAY=true."""
    global _ACTIVE_GATEWAY, _ACTIVE_SCHEDULER
    settings = get_settings()
    if not settings.is_vercel:
        if settings.enable_gateway:
            from api.gateways.telegram_adapter import TelegramGatewayAdapter

            gw = TelegramGatewayAdapter.from_settings()
            gw.start_background_polling()
            _ACTIVE_GATEWAY = gw

        # Bật Cron 08:30 (kèm catch-up khi bật máy trễ) khi bật SK-18, Housekeeping, hoặc nhắc duyệt Telegram
        if (
            settings.enable_auto_learning_governor
            or settings.enable_auto_housekeeping
            or (settings.enable_proactive_staging_reminders and _ACTIVE_GATEWAY is not None)
        ):
            from api.scheduler import ProactiveCronEngine

            sched = ProactiveCronEngine(
                gateway=_ACTIVE_GATEWAY,
                digest_hour=settings.cron_digest_hour,
                digest_minute=settings.cron_digest_minute,
                run_governor=settings.enable_auto_learning_governor,
                run_vault_audit=True,
                run_housekeeping=settings.enable_auto_housekeeping,
                catchup_on_boot=settings.enable_cron_catchup_on_boot,
                catchup_delay_seconds=15.0,
                send_gateway_notifications=bool(
                    settings.enable_proactive_staging_reminders and _ACTIVE_GATEWAY is not None
                ),
            )
            sched.start()
            _ACTIVE_SCHEDULER = sched
    try:
        yield
    finally:
        if _ACTIVE_SCHEDULER is not None:
            await _ACTIVE_SCHEDULER.stop()
            _ACTIVE_SCHEDULER = None
        if _ACTIVE_GATEWAY is not None:
            await _ACTIVE_GATEWAY.stop()
            _ACTIVE_GATEWAY = None


app = FastAPI(
    title="ISO Agent Platform API",
    version=__version__,
    description="Multi-Agent AI Hồ sơ ISO / NSCL / Hợp chuẩn-Hợp quy / Đào tạo (Blueprint v3.0 Hybrid — TCVN 6909:2001).",
    lifespan=_app_lifespan,
)

class _SelectiveGZipMiddleware:
    """Nén GZip chọn lọc cho JSON/HTML/CSS/JS, bỏ qua luồng SSE và tệp nhị phân đã nén để không gây trễ buffer."""

    _SKIP_SUBSTRINGS = ("/stream", "/download", "/artifacts/", "/files/")
    _SKIP_SUFFIXES = (".zip", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".png", ".jpg", ".jpeg", ".webp", ".pdf")

    def __init__(self, app: Any, minimum_size: int = 800, compresslevel: int = 5) -> None:
        self._raw_app = app
        self._gzip_app = GZipMiddleware(app, minimum_size=minimum_size, compresslevel=compresslevel)

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") == "http":
            path = str(scope.get("path") or "").lower()
            if any(tok in path for tok in self._SKIP_SUBSTRINGS) or path.endswith(self._SKIP_SUFFIXES):
                await self._raw_app(scope, receive, send)
                return
        await self._gzip_app(scope, receive, send)


_INITIAL_CORS_ORIGINS = get_settings().parsed_cors_origins
app.add_middleware(_SelectiveGZipMiddleware, minimum_size=800, compresslevel=5)
app.add_middleware(
    CORSMiddleware,
    allow_origins=_INITIAL_CORS_ORIGINS,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition"],
)
app.include_router(auth_router)
app.include_router(forms_bulk_router)
app.include_router(ocr_router)
app.include_router(sales_router)
app.include_router(tg_webapp_router)
app.include_router(enterprise_router)
app.include_router(capability_router)
app.include_router(pricing_router)
app.include_router(crm_router)


def _safe_upload_target(
    upload_dir: Path,
    raw_filename: str | None,
    *,
    default_name: str,
    prefix: str = "",
) -> Path:
    """Chống Path Traversal (../../) và ký tự đường dẫn nguy hiểm khi lưu tệp upload từ client."""
    base_dir = upload_dir.resolve()
    base_dir.mkdir(parents=True, exist_ok=True)
    raw = str(raw_filename or "").replace("\\", "/").strip()
    leaf = Path(raw.split("/")[-1]).name.strip() if raw else ""
    leaf = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", leaf).strip(". ")
    if not leaf or leaf in (".", ".."):
        leaf = default_name
    safe_name = f"{prefix}{leaf}"[:180]
    candidate = (base_dir / safe_name).resolve()
    if not candidate.is_relative_to(base_dir):
        raise HTTPException(status_code=400, detail="Tên tệp tải lên không hợp lệ (bị chặn bởi bộ lọc bảo mật).")
    return candidate


async def _read_upload_bytes_limited(file: UploadFile, max_mb: int | None = None) -> bytes:
    """Đọc nội dung UploadFile kèm trần dung lượng cứng chống cạn RAM/đĩa."""
    limit_mb = max(1, int(max_mb if max_mb is not None else get_settings().max_upload_size_mb))
    limit_bytes = limit_mb * 1024 * 1024
    data = await file.read(limit_bytes + 1)
    if len(data) > limit_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Tệp tải lên vượt quá giới hạn cho phép ({limit_mb} MB).",
        )
    return data


def _extract_bearer_token(auth_header: str | None) -> str:
    """Trích token từ header `Authorization: Bearer <token>` (không phân biệt hoa/thường ở scheme)."""
    raw = (auth_header or "").strip()
    if len(raw) > 7 and raw[:7].lower() == "bearer ":
        return raw[7:].strip()
    return ""


def _constant_time_secret_match(supplied: str, expected: str) -> bool:
    """So sánh bí mật hằng thời gian trên UTF-8 bytes (tránh timing attack & hỗ trợ ký tự Unicode)."""
    return secrets.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))


def _resolve_request_principal(request: Request) -> AuthPrincipal | None:
    expected_pw = (get_settings().access_password or "").strip()
    bearer = _extract_bearer_token(request.headers.get("Authorization"))
    if bearer.startswith("iso1."):
        store = get_user_auth_store()
        p = verify_session_token(bearer, secret=get_session_signing_secret(store.db), store=store)
        if p is not None:
            return p
    supplied = (request.headers.get("X-Access-Password") or "").strip() or bearer
    if expected_pw and supplied and _constant_time_secret_match(supplied, expected_pw):
        return AuthPrincipal(
            user_id="admin",
            username=(get_settings().admin_username or "admin").strip() or "admin",
            display_name="Quản trị viên",
            role="admin",
            telegram_user_id="",
            owner_keys=frozenset({"admin"}),
            primary_owner_id="admin",
        )
    return None


def _req_principal(request: Request) -> AuthPrincipal:
    p = getattr(request.state, "principal", None)
    return p if isinstance(p, AuthPrincipal) else ADMIN_PRINCIPAL


def _req_owner_ids(request: Request) -> set[str] | None:
    p = _req_principal(request)
    return None if p.is_admin else set(p.owner_keys)


def _require_session_access(session_id: str, request: Request) -> None:
    owner_ids = _req_owner_ids(request)
    if owner_ids is None:
        return
    store = get_web_memory_store()
    if store.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy phiên '{session_id}'.")
    if not store.can_access_session(session_id, owner_ids):
        raise HTTPException(status_code=403, detail="Bạn không có quyền truy cập phiên của người dùng khác.")


def _require_task_access(task_id: str, request: Request) -> None:
    owner_ids = _req_owner_ids(request)
    if owner_ids is None:
        return
    if not get_web_memory_store().can_access_task(task_id, owner_ids):
        raise HTTPException(status_code=403, detail="Bạn không có quyền truy cập hồ sơ của người dùng khác.")


def _require_topology_access(entity_id: str, request: Request) -> None:
    owner_ids = _req_owner_ids(request)
    if owner_ids is None:
        return
    clean_id = str(entity_id or "").strip()
    if any(clean_id == f"sales_live_{oid}" for oid in owner_ids):
        return
    st = get_web_memory_store()
    if st.can_access_task(clean_id, owner_ids) or st.can_access_session(clean_id, owner_ids):
        return
    principal = getattr(request.state, "principal", None)
    if isinstance(principal, AuthPrincipal) and clean_id.startswith("SAL-"):
        try:
            from src.sales.repository import SalesRepository

            if SalesRepository(adapter=st.db).get_session(principal, clean_id) is not None:
                return
        except Exception as exc:
            logger.debug("Bỏ qua kiểm tra quyền topology phiên Sales '%s': %s", clean_id, exc)
    raise HTTPException(status_code=403, detail="Bạn không có quyền xem topology của người dùng khác.")


def _resolve_member_authz_path(method: str, path: str) -> str:
    """Ánh xạ đường dẫn `/api/v1/capabilities/*` và `/api/v1/pricing/*` sang policy `/api/v1/enterprise/*`."""
    norm_path = path.rstrip("/") or "/"
    m = str(method or "GET").upper()
    if norm_path == "/api/v1/capabilities" or norm_path.startswith("/api/v1/capabilities/"):
        if (
            norm_path == "/api/v1/capabilities/organizations"
            or norm_path.startswith("/api/v1/capabilities/organizations/")
        ) and m != "GET":
            return "/api/v1/enterprise/capabilities/organizations"
        return "/api/v1/enterprise" + norm_path[len("/api/v1"):]
    if norm_path == "/api/v1/pricing" or norm_path.startswith("/api/v1/pricing/"):
        if (
            norm_path == "/api/v1/pricing/catalog"
            or norm_path.startswith("/api/v1/pricing/catalog/")
        ) and m != "GET":
            return "/api/v1/enterprise/pricing/items"
        return "/api/v1/enterprise" + norm_path[len("/api/v1"):]
    if norm_path == "/api/v1/crm" or norm_path.startswith("/api/v1/crm/"):
        return "/api/v1/enterprise/crm/" if norm_path == "/api/v1/crm" else "/api/v1/enterprise" + norm_path[len("/api/v1"):]
    return path


@app.middleware("http")
async def optional_access_password_guard(request: Request, call_next: Any) -> Any:
    """Bảo vệ `/api/v1/*` & `/docs` bằng RBAC đa người dùng (`iso1.*` Bearer) hoặc `ACCESS_PASSWORD`."""
    expected_pw = (get_settings().access_password or "").strip()
    auth_required = bool(expected_pw) or get_user_auth_store().has_any_users()
    path = request.url.path
    if path in ("/api/v1/auth/status", "/api/v1/auth/login", "/api/v1/auth/logout", "/api/v1/tg-webapp/auth", "/api/v1/webhooks/lead"):
        return await call_next(request)

    principal = _resolve_request_principal(request)
    if principal is not None:
        request.state.principal = principal
    elif not auth_required:
        request.state.principal = ADMIN_PRINCIPAL

    is_protected = path.startswith("/api/v1/") or path in ("/docs", "/redoc", "/openapi.json")
    if auth_required and is_protected and request.method != "OPTIONS":
        if principal is None:
            return JSONResponse(
                status_code=401,
                content={"detail": "Cần đăng nhập (Tên đăng nhập + Mật khẩu hoặc mã ACCESS_PASSWORD) để sử dụng hệ thống ISO AI."},
            )
        authz_path = _resolve_member_authz_path(request.method, path)
        if not principal.is_admin and not is_member_route_allowed(request.method, authz_path, principal=principal):
            return JSONResponse(
                status_code=403,
                content={"detail": "Chỉ Quản trị viên (Admin) mới được phép truy cập Tab 3 / chức năng quản trị."},
            )
    return await call_next(request)


class RAGSearchRequest(BaseModel):
    query: str
    buckets: list[str] | None = None
    top_k_per_bucket: int = 3


class PlanRequest(BaseModel):
    profile: CompanyProfile
    session_id: str | None = None
    hitl_1_feedback: str = ""


class OperationalFormReviewRequest(BaseModel):
    decision: Literal["approve", "reject"]
    form_code: str | None = Field(default=None, max_length=80)
    form_title: str | None = Field(default=None, max_length=240)
    responsible_department: str | None = Field(default=None, max_length=240)
    retention_period: str | None = Field(default=None, max_length=160)
    fields: list[OperationalFormField] | None = Field(default=None, max_length=40)
    reviewer_note: str = Field(default="", max_length=2000)


class CreateConversationRequest(BaseModel):
    title: str = "Phiên tư vấn ISO mới"
    company_name: str = ""
    tax_code: str = ""


class RenameConversationRequest(BaseModel):
    title: str


class ChatRequest(BaseModel):
    message: str
    buckets: list[str] | None = None
    response_depth: str = "standard"


class DriveSyncRequest(BaseModel):
    folder_link_or_id: str = ""
    override_bucket: str | None = None
    sync_scope: str = "auto"  # "auto" | "standards_and_laws" | "all_except_ignored"
    force_resync: bool = False
    max_depth: int = 10


class StagingDecisionItem(BaseModel):
    candidate_id: str
    decision: str  # "approve" | "reject"
    target_bucket: str | None = None


class StagingReviewRequest(BaseModel):
    decisions: list[StagingDecisionItem]


class SandboxAnalysisRequest(BaseModel):
    code: str
    input_data: Any = None
    timeout_seconds: float | None = None


class RegisterPythonToolRequest(BaseModel):
    tool_name: str
    description: str
    code: str
    test_cases: list[dict[str, Any]]
    input_schema: dict[str, Any] | None = None
    category: str = "general_math"
    created_by: str = "user"


class RunPythonToolRequest(BaseModel):
    input_data: dict[str, Any] = {}
    timeout_seconds: float = 8.0


# ==============================================================================
# HEALTH, A2A AGENT CARD & METADATA
# ==============================================================================


def _is_health_request_authenticated_or_local(request: Request, expected_pw: str) -> bool:
    auth_required = bool(expected_pw) or get_user_auth_store().has_any_users()
    if not auth_required:
        return True
    if _resolve_request_principal(request) is not None:
        return True
    proxied = bool(request.headers.get("CF-Connecting-IP") or request.headers.get("X-Forwarded-For"))
    if proxied:
        return False
    client_host = (request.client.host if request.client else "").strip().lower()
    return client_host in ("127.0.0.1", "::1", "localhost", "testclient")


@app.get("/health")
def health(request: Request) -> dict[str, Any]:
    import importlib.util

    from src.core.hardware_profiler import get_current_hardware_profile
    from src.core.llm_router import get_chat_router, get_gemini_router
    from src.formatting.visual_preview import find_libreoffice
    from src.tools.sandbox_executor import is_docker_available

    settings = get_settings()
    expected_pw = (settings.access_password or "").strip()
    if not _is_health_request_authenticated_or_local(request, expected_pw):
        return {
            "version": __version__,
            "status": "ok",
            "auth_required": True,
        }

    router = get_gemini_router()
    chat_router = get_chat_router()
    hw = get_current_hardware_profile()
    libreoffice_ok = find_libreoffice() is not None
    pymupdf_ok = importlib.util.find_spec("pymupdf") is not None
    docling_ok = importlib.util.find_spec("docling") is not None
    sandbox_mode = "docker_hardened" if (settings.sandbox_prefer_docker and is_docker_available()) else "subprocess_ast"
    return {
        "version": __version__,
        "status": "ok",
        "dry_run_mode": settings.effective_dry_run,
        "llm_provider": router.provider,
        "chat_llm_provider": chat_router.provider,
        "local_backend": hw.local_backend,
        "gemini_auth_mode": router.auth_mode,
        "active_model_pro": router.resolve_model_name("gemini_pro"),
        "active_model_chat": chat_router.resolve_model_name(settings.chat_model_tier or "gemini_flash"),
        "chat_model_fallback_chain": (
            chat_router.gemini_fallback_models_for_tier(settings.chat_model_tier or "gemini_flash")
            if not chat_router.is_ollama
            else [chat_router.resolve_model_name(settings.chat_model_tier or "gemini_flash")]
        ),
        "active_model_embedding": router.resolve_model_name("gemini_embedding"),
        "hardware_fit": hw.hardware_fit,
        "gpu_name": hw.gpu_name,
        "vram_total_mb": hw.vram_total_mb,
        "vram_free_mb": hw.vram_free_mb,
        "ram_total_mb": hw.ram_total_mb,
        "ram_free_mb": hw.ram_free_mb,
        "effective_num_ctx": hw.effective_num_ctx,
        "idle_unload_minutes": hw.idle_unload_minutes,
        "hardware_recommendation": hw.recommendation_vi,
        "hybrid_gemini_ocr_ready": bool(settings.has_valid_gemini_api_key and not settings.dry_run),
        "sandbox_mode": sandbox_mode,
        "gateway_enabled": bool(settings.enable_gateway and _ACTIVE_GATEWAY is not None),
        "scheduler_enabled": bool(_ACTIVE_SCHEDULER is not None),
        "chat_memory_mode": settings.effective_chat_memory_mode,
        "proactive_staging_reminders": settings.enable_proactive_staging_reminders,
        "auto_learning_governor_enabled": settings.enable_auto_learning_governor,
        "skills_count": len(get_skill_registry().list_all()),
        "auth_required": bool((settings.access_password or "").strip()) or get_user_auth_store().has_any_users(),
        "storage_mode": settings.storage_mode,
        "storage_label": (
            "Supabase / PostgreSQL Cloud"
            if settings.storage_mode == "postgresql"
            else f"SQLite cục bộ ({settings.sqlite_db_path})"
        ),
        "is_vercel": settings.is_vercel,
        "gdrive_mode": settings.gdrive_auth_mode,
        "rag_backend": settings.rag_backend,
        "capabilities": {
            "libreoffice_visual_qa": libreoffice_ok,
            "pymupdf": pymupdf_ok,
            "docling": docling_ok,
        },
    }


@app.get("/.well-known/agent.json")
def a2a_agent_card() -> dict[str, Any]:
    settings = get_settings()
    return build_agent_card(base_url=f"http://{settings.api_host}:{settings.api_port}")


@app.get("/api/v1/skills")
def list_skills() -> list[dict[str, Any]]:
    registry = get_skill_registry()
    return [
        {
            "skill_id": s.skill_id,
            "name": s.name,
            "version": s.version,
            "eval_suite_ref": s.eval_suite_ref,
            "owner_agent": s.owner_agent,
            "model_tier": s.model_tier,
            "allowed_tools": s.allowed_tools,
            "knowledge_buckets": s.knowledge_buckets,
            "handoff_targets": s.handoff_targets,
            "instructions_md": s.instructions_md,
        }
        for s in registry.list_all()
    ]


# ==============================================================================
# PERSISTENT WEB CONVERSATION MEMORY & CHAT API
# ==============================================================================


@app.get("/api/v1/conversations")
def list_conversations(request: Request, limit: int = 30) -> list[dict[str, Any]]:
    """Liệt kê các phiên trò chuyện đã lưu bền vững thuộc quyền truy cập của người dùng hiện tại."""
    return get_web_memory_store().list_sessions(limit=limit, owner_ids=_req_owner_ids(request))


@app.post("/api/v1/conversations")
def create_conversation(req: CreateConversationRequest, request: Request) -> dict[str, Any]:
    return get_web_memory_store().create_session(
        title=req.title,
        company_name=req.company_name,
        tax_code=req.tax_code,
        owner_id=_req_principal(request).primary_owner_id,
    )


@app.get("/api/v1/conversations/{session_id}")
def get_conversation_detail(session_id: str, request: Request) -> dict[str, Any]:
    """Khôi phục trọn vẹn phiên: lịch sử trò chuyện, trạng thái HITL, hồ sơ công ty và danh sách file Word đã xuất."""
    _require_session_access(session_id, request)
    store = get_web_memory_store()
    ses = store.get_session(session_id)
    if ses is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy phiên '{session_id}'.")
    messages = store.get_messages(session_id, limit=150)
    active_task = ses.get("active_task_id", "")
    docs = store.list_generated_docs(active_task) if active_task else []
    forms = store.list_operational_forms(active_task) if active_task else []
    return {
        "session": ses,
        "messages": messages,
        "generated_documents": docs,
        "operational_forms": [form.model_dump(mode="json") for form in forms],
    }


@app.patch("/api/v1/conversations/{session_id}")
def rename_conversation(session_id: str, req: RenameConversationRequest, request: Request) -> dict[str, Any]:
    _require_session_access(session_id, request)
    store = get_web_memory_store()
    if store.get_session(session_id) is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy phiên '{session_id}'.")
    store.rename_session(session_id, req.title)
    return {"status": "renamed", "session_id": session_id, "title": req.title}


@app.delete("/api/v1/conversations/{session_id}")
def delete_conversation(session_id: str, request: Request) -> dict[str, Any]:
    _require_session_access(session_id, request)
    get_web_memory_store().delete_session(session_id)
    return {"status": "deleted", "session_id": session_id}


@app.post("/api/v1/conversations/{session_id}/chat")
def chat_in_conversation(session_id: str, req: ChatRequest, request: Request) -> dict[str, Any]:
    """Trò chuyện với ISO Agent có trí nhớ dài hạn + truy xuất 7 kho RAG phân luồng + Native Tools."""
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="Nội dung tin nhắn không được để trống.")
    _require_session_access(session_id, request)
    p = _req_principal(request)
    return run_chat_with_memory(
        session_id=session_id,
        user_message=req.message,
        selected_buckets=req.buckets,
        response_depth=req.response_depth,
        user_role=p.role,
        owner_id=p.primary_owner_id,
        owner_ids=_req_owner_ids(request),
        can_use_sales=bool(p.is_admin or p.permissions.can_use_sales),
        principal=p,
    )


@app.post("/api/v1/conversations/{session_id}/chat/stream")
async def stream_chat_in_conversation(session_id: str, req: ChatRequest, request: Request) -> EventSourceResponse:
    """SSE Streaming cho Chat Tab 1: phát trạng thái công cụ, artifact tức thì và câu trả lời theo thời gian thực."""
    if not req.message.strip():
        raise HTTPException(status_code=400, detail="Nội dung tin nhắn không được để trống.")
    _require_session_access(session_id, request)
    p = _req_principal(request)

    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    def _progress_cb(evt_type: str, data: dict[str, Any]) -> None:
        loop.call_soon_threadsafe(queue.put_nowait, (evt_type, data))

    def _worker() -> None:
        try:
            res = run_chat_with_memory(
                session_id=session_id,
                user_message=req.message,
                selected_buckets=req.buckets,
                response_depth=req.response_depth,
                progress_cb=_progress_cb,
                user_role=p.role,
                owner_id=p.primary_owner_id,
                owner_ids=_req_owner_ids(request),
                can_use_sales=bool(p.is_admin or p.permissions.can_use_sales),
                principal=p,
            )
            loop.call_soon_threadsafe(queue.put_nowait, ("_final", res))
        except Exception as exc:
            loop.call_soon_threadsafe(queue.put_nowait, ("_error", str(exc)))

    async def _event_gen() -> AsyncIterator[dict[str, str]]:
        worker_task = asyncio.create_task(asyncio.to_thread(_worker))
        try:
            while True:
                try:
                    kind, payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield {"event": "ping", "data": json.dumps({"ts": "keepalive"})}
                    continue
                if kind == "_error":
                    yield {
                        "event": "error",
                        "data": json.dumps({"detail": str(payload or "Lỗi xử lý chat")}, ensure_ascii=False),
                    }
                    break
                if kind == "_final":
                    reply_text = str((payload.get("assistant_message") or {}).get("content") or "")
                    # Stream theo đoạn nhỏ 48 ký tự để hiển thị mượt trên Web UI
                    step = 48
                    for idx in range(0, len(reply_text), step):
                        yield {
                            "event": "delta",
                            "data": json.dumps({"text": reply_text[idx : idx + step]}, ensure_ascii=False),
                        }
                        if idx % (step * 4) == 0:
                            await asyncio.sleep(0.004)
                    yield {"event": "done", "data": json.dumps(payload, ensure_ascii=False)}
                    break
                yield {"event": str(kind), "data": json.dumps(payload, ensure_ascii=False)}
        finally:
            if not worker_task.done():
                worker_task.cancel()

    return EventSourceResponse(_event_gen())


@app.get("/api/v1/memory/clients")
def list_client_long_term_memory(request: Request, q: str = "", limit: int = 15) -> list[dict[str, Any]]:
    return get_web_memory_store().get_client_memory(query_key=q, limit=limit, owner_ids=_req_owner_ids(request))


# ==============================================================================
# GOOGLE DRIVE TREE-FIRST & 6-BUCKET PARTITIONED RAG
# ==============================================================================


@app.get("/api/v1/drive/tree")
def get_drive_tree(max_depth: int = 10, folder_link_or_id: str = "") -> dict[str, Any]:
    return DriveMCPClient().get_directory_tree(max_depth=max_depth, folder_id_override=folder_link_or_id)


@app.post("/api/v1/rag/sync-from-drive")
def sync_rag_from_google_drive(req: DriveSyncRequest) -> dict[str, Any]:
    """Dán link hoặc Folder ID Google Drive -> Tự duyệt cây 3 Trụ cột, bỏ qua _HET_HIEU_LUC & 99_DAU_RA -> Nạp bền vững vào 7 kho RAG."""
    try:
        return sync_drive_folder_to_rag(
            folder_link_or_id=req.folder_link_or_id,
            override_bucket=req.override_bucket or None,
            sync_scope=req.sync_scope,
            force_resync=req.force_resync,
            max_depth=req.max_depth,
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Lỗi đồng bộ Google Drive -> RAG: {exc}") from exc


# ==============================================================================
# 7-DAY SCIENTIFIC KNOWLEDGE STAGING BUFFER (TỔNG HỢP TẠM 1 TUẦN & DUYỆT NẠP RAG)
# ==============================================================================


@app.get("/api/v1/staging/digest")
def get_staging_weekly_digest(warn_before_hours: int = 48) -> dict[str, Any]:
    """Lấy bản tóm tắt toàn bộ tri thức đang lưu tạm 7 ngày (cảnh báo mục sắp hết hạn <= 48h)."""
    return get_staging_store().build_weekly_digest(warn_before_hours=warn_before_hours)


@app.get("/api/v1/staging/items")
def list_staging_items(status: str = "pending", warn_before_hours: int = 48, limit: int = 100) -> list[dict[str, Any]]:
    return get_staging_store().list_items(status=status, warn_before_hours=warn_before_hours, limit=limit)


@app.post("/api/v1/staging/review")
def review_staging_candidates(req: StagingReviewRequest) -> dict[str, Any]:
    """Người dùng chỉ định mục nào được lưu vĩnh viễn vào Kho RAG / Vá Skill (approve) và mục nào loại bỏ (reject)."""
    if not req.decisions:
        raise HTTPException(status_code=400, detail="Chưa có quyết định duyệt nào được gửi.")
    return get_staging_store().review_candidates([d.model_dump() for d in req.decisions])


@app.post("/api/v1/tools/sandbox-analyze")
def run_sandbox_tool_endpoint(req: SandboxAnalysisRequest) -> dict[str, Any]:
    """Thực thi mã Python phân tích dữ liệu có kiểm duyệt AST + Sandbox cô lập (Đề xuất 5 / SK-16)."""
    from src.tools.sandbox_executor import run_sandboxed_analysis

    res = run_sandboxed_analysis(
        req.code,
        input_data=req.input_data,
        timeout_seconds=req.timeout_seconds,
    )
    return res.model_dump(mode="json")


@app.get("/api/v1/tools/python-vault")
def list_python_vault_tools(status: str = "") -> dict[str, Any]:
    """Liệt kê toàn bộ công cụ Python tái sử dụng trong Self-Growing Python Tool Vault."""
    from src.tools.python_tool_vault import get_python_tool_vault

    tools = get_python_tool_vault().list_tools(status_filter=status)
    return {"count": len(tools), "tools": tools}


@app.post("/api/v1/tools/python-vault/register")
def register_python_vault_tool(req: RegisterPythonToolRequest) -> dict[str, Any]:
    """Kiểm duyệt AST + chạy 100% unit tests trong Sandbox -> tự động lưu `verified` nếu đạt."""
    from src.tools.python_tool_vault import get_python_tool_vault

    res = get_python_tool_vault().register_and_verify_tool(
        tool_name=req.tool_name,
        description=req.description,
        code=req.code,
        test_cases=req.test_cases,
        input_schema=req.input_schema,
        category=req.category,
        created_by=req.created_by,
        auto_activate=True,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res)
    return res


@app.post("/api/v1/tools/python-vault/{tool_name}/run")
def run_python_vault_tool(tool_name: str, req: RunPythonToolRequest) -> dict[str, Any]:
    """Thực thi 1 tool `verified` trong Python Tool Vault (hỗ trợ Python gọi Python `call_tool`)."""
    from src.tools.python_tool_vault import get_python_tool_vault

    res = get_python_tool_vault().run_tool(
        tool_name,
        input_data=req.input_data,
        timeout_seconds=req.timeout_seconds,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res)
    return res


@app.post("/api/v1/tools/python-vault/verify-all")
def verify_all_python_vault_tools() -> dict[str, Any]:
    """Chạy kiểm định hồi quy toàn bộ unit tests của mọi tool trong Python Tool Vault."""
    from src.tools.python_tool_vault import get_python_tool_vault

    return get_python_tool_vault().verify_all_tools()


class PythonToolRepairRequest(BaseModel):
    candidate_code: str = ""
    extra_test_cases: list[dict[str, Any]] | None = None
    expected_keys: list[str] | None = None
    expected_contains: dict[str, Any] | None = None
    change_reason: str = ""
    enable_llm: bool = False
    max_llm_rounds: int = 2
    iterations: int = 5
    stage_to_hitl: bool = True


class PythonToolChallengerRequest(BaseModel):
    candidate_code: str
    extra_test_cases: list[dict[str, Any]] | None = None
    change_reason: str = ""
    iterations: int = 5
    stage_to_hitl: bool = True


class PythonToolRollbackRequest(BaseModel):
    target_version: int | None = None
    reason: str = ""


class PythonToolSweepRequest(BaseModel):
    only_quarantined: bool = False
    enable_llm: bool = False
    stage_to_hitl: bool = True


@app.post("/api/v1/tools/python-vault/sweep-repairs")
def sweep_python_vault_repairs(req: PythonToolSweepRequest | None = None) -> dict[str, Any]:
    """Quét toàn bộ `python_tool_vault` tìm tool lỗi/`quarantined` và chạy `SK-19` chẩn đoán/đề xuất vá (tối đa 2 lượt/tool/ngày)."""
    from src.agents.python_tool_optimizer_agent import run_python_tool_optimizer_sweep
    from src.tools.python_tool_vault import get_python_tool_vault

    body = req or PythonToolSweepRequest()
    return run_python_tool_optimizer_sweep(
        only_quarantined=body.only_quarantined,
        enable_llm=body.enable_llm,
        stage_to_hitl=body.stage_to_hitl,
        vault=get_python_tool_vault(),
    )


@app.get("/api/v1/tools/python-vault/{tool_name}/versions")
def list_python_vault_tool_versions(tool_name: str, limit: int = 20, failure_limit: int = 20) -> dict[str, Any]:
    """Xem lịch sử phiên bản (`python_tool_versions`) và nhật ký lỗi đã ẩn PII (`tool_failure_events`) của 1 Python tool."""
    from src.agents.python_tool_optimizer_agent import MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY
    from src.tools.python_tool_vault import get_python_tool_vault

    vault = get_python_tool_vault()
    rec = vault.get_tool(tool_name)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy Python tool '{tool_name}'.")
    versions = vault.list_tool_versions(tool_name, limit=limit)
    failures = vault.list_failure_events(tool_name, limit=failure_limit)
    return {
        "ok": True,
        "tool_name": rec["tool_name"],
        "active_version": rec["version"],
        "status": rec["status"],
        "attempts_today": vault.count_daily_sk19_attempts(tool_name),
        "daily_limit": MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY,
        "versions_count": len(versions),
        "versions": versions,
        "failures_count": len(failures),
        "failures": failures,
    }


@app.post("/api/v1/tools/python-vault/{tool_name}/repair")
def repair_python_vault_tool(tool_name: str, req: PythonToolRepairRequest | None = None) -> dict[str, Any]:
    """Chạy `SK-19` Repair-on-Failure: sinh regression test từ `tool_failure_events`, kiểm chứng bản vá & đẩy `tool_upgrade` chờ duyệt tay."""
    from src.agents.python_tool_optimizer_agent import (
        format_tool_evolution_markdown,
        repair_tool_on_failure,
    )
    from src.tools.python_tool_vault import get_python_tool_vault

    body = req or PythonToolRepairRequest()
    rep = repair_tool_on_failure(
        tool_name=tool_name,
        candidate_code=body.candidate_code,
        extra_test_cases=body.extra_test_cases,
        expected_keys=body.expected_keys,
        expected_contains=body.expected_contains,
        change_reason=body.change_reason,
        enable_llm=body.enable_llm,
        max_llm_rounds=body.max_llm_rounds,
        iterations=body.iterations,
        stage_to_hitl=body.stage_to_hitl,
        vault=get_python_tool_vault(),
    )
    if rep.decision == "not_found":
        raise HTTPException(status_code=404, detail=rep.summary_vi)
    return {
        **rep.model_dump(mode="json"),
        "markdown": format_tool_evolution_markdown(rep),
    }


@app.post("/api/v1/tools/python-vault/{tool_name}/challenger")
def evaluate_python_vault_challenger(tool_name: str, req: PythonToolChallengerRequest) -> dict[str, Any]:
    """Chạy `SK-19` Champion vs Challenger benchmark trong Sandbox; chỉ đẩy hàng chờ duyệt tay nếu pass 100% và thắng tiêu chí."""
    from src.agents.python_tool_optimizer_agent import (
        evaluate_champion_vs_challenger,
        format_tool_evolution_markdown,
    )
    from src.tools.python_tool_vault import get_python_tool_vault

    rep = evaluate_champion_vs_challenger(
        tool_name=tool_name,
        candidate_code=req.candidate_code,
        extra_test_cases=req.extra_test_cases,
        change_reason=req.change_reason,
        iterations=req.iterations,
        stage_to_hitl=req.stage_to_hitl,
        trigger_source="api_challenger",
        vault=get_python_tool_vault(),
    )
    if rep.decision == "not_found":
        raise HTTPException(status_code=404, detail=rep.summary_vi)
    return {
        **rep.model_dump(mode="json"),
        "markdown": format_tool_evolution_markdown(rep),
    }


@app.post("/api/v1/tools/python-vault/{tool_name}/rollback")
def rollback_python_vault_tool(tool_name: str, req: PythonToolRollbackRequest | None = None) -> dict[str, Any]:
    """Rollback 1 chạm Python tool về phiên bản `archived` trước đó (kiểm chứng lại AST + 100% test trước khi kích hoạt)."""
    from src.tools.python_tool_vault import get_python_tool_vault

    body = req or PythonToolRollbackRequest()
    res = get_python_tool_vault().rollback_tool_version(
        tool_name,
        target_version=body.target_version,
        reason=body.reason,
        rolled_back_by="api_human_hitl",
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res)
    return res


@app.post("/api/v1/scheduler/run-digest")
async def trigger_proactive_digest_now(
    warn_before_hours: int = 48,
    run_governor: bool | None = None,
    run_vault_audit: bool = True,
    run_housekeeping: bool | None = None,
    send_notifications: bool = True,
) -> dict[str, Any]:
    """Chạy ngay 1 chu kỳ kiểm duyệt SK-18 -> Scorecard -> Housekeeping tự động -> dọn Staging 7 ngày."""
    from api.scheduler import run_daily_staging_digest_once

    return await run_daily_staging_digest_once(
        gateway=_ACTIVE_GATEWAY,
        warn_before_hours=warn_before_hours,
        run_governor=run_governor,
        run_vault_audit=run_vault_audit,
        run_housekeeping=run_housekeeping,
        send_notifications=send_notifications,
        trigger_source="api_scheduler_run_digest",
    )


class HousekeepingRequest(BaseModel):
    dry_run: bool = True
    template_cache_days: int | None = None
    template_cache_max_mb: int | None = None
    output_dir_days: int | None = None
    keep_db_backups: int | None = None
    log_retention_days: int | None = None
    snapshot_retention_days: int | None = None
    audit_retention_days: int | None = None
    staging_archive_days: int | None = None
    keep_skill_backups: int | None = None
    run_wal_checkpoint: bool = True
    emit_trace: bool = True


@app.post("/api/v1/scheduler/housekeeping")
def run_housekeeping_endpoint(
    dry_run: bool | None = None,
    req: HousekeepingRequest | None = None,
) -> dict[str, Any]:
    """Chạy gói Housekeeping tự động (mặc định `dry_run=true` để xem trước an toàn; không bao giờ chạm DB đang chạy / `skills/*.md` / `.env`)."""
    from src.core.housekeeping import run_housekeeping

    body = req or HousekeepingRequest()
    eff_dry = body.dry_run if dry_run is None else bool(dry_run)
    return run_housekeeping(
        dry_run=eff_dry,
        template_cache_days=body.template_cache_days,
        template_cache_max_mb=body.template_cache_max_mb,
        output_dir_days=body.output_dir_days,
        keep_db_backups=body.keep_db_backups,
        log_retention_days=body.log_retention_days,
        snapshot_retention_days=body.snapshot_retention_days,
        audit_retention_days=body.audit_retention_days,
        staging_archive_days=body.staging_archive_days,
        keep_skill_backups=body.keep_skill_backups,
        run_wal_checkpoint=body.run_wal_checkpoint,
        emit_trace=body.emit_trace,
        trigger_source="api_manual_housekeeping",
    )


@app.get("/api/v1/rag/buckets")
def list_rag_buckets(request: Request) -> dict[str, Any]:
    rag = get_rag_pipeline()
    p = _req_principal(request)
    allowed = allowed_buckets_for_principal(p, rag.kb_cfg)
    return {
        "buckets": rag.list_buckets(allowed_buckets=allowed),
        "stats": rag.bucket_stats(allowed_buckets=allowed),
        "taxonomy": rag.taxonomy_summary(principal=p),
    }


@app.post("/api/v1/rag/ingest")
def trigger_rag_ingest() -> dict[str, Any]:
    counts = ingest_all_knowledge_buckets(clear_existing=True)
    return {"status": "ingested", "chunks_per_bucket": counts}


@app.post("/api/v1/rag/upload")
async def upload_knowledge_doc(
    bucket: str = Form(...),
    file: UploadFile = File(...),
) -> dict[str, Any]:
    """Cho phép tải thêm khung hồ sơ tài liệu (.docx, .doc, .xlsx, .xls, .pdf, .md, .txt, .html) trực tiếp từ Web UI vào kho RAG bền vững."""
    upload_dir = get_settings().resolved_output_dir / "_rag_uploads"
    target = _safe_upload_target(upload_dir, file.filename, default_name=f"{uuid4().hex[:8]}.md")
    allowed_rag_exts = (
        ".md",
        ".txt",
        ".docx",
        ".doc",
        ".pdf",
        ".xlsx",
        ".xls",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".bmp",
        ".tif",
        ".tiff",
        ".html",
        ".htm",
        ".yaml",
        ".yml",
        ".json",
    )
    if target.suffix.lower() not in allowed_rag_exts:
        raise HTTPException(
            status_code=400,
            detail=(
                f"Định dạng '{target.suffix}' chưa hỗ trợ nạp RAG. "
                "Hỗ trợ: .docx, .doc, .xlsx, .xls, .pdf, .png, .jpg, .webp, .tif, .md, .txt, .html."
            ),
        )
    raw_bytes = await _read_upload_bytes_limited(file)

    def _save_and_ingest() -> int:
        target.write_bytes(raw_bytes)
        return ingest_single_file_to_bucket(target, bucket_id=bucket)

    try:
        chunks_added = await asyncio.to_thread(_save_and_ingest)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"status": "ingested", "bucket": bucket, "file_name": target.name, "chunks_added": chunks_added}


@app.post("/api/v1/rag/search")
def rag_search(req: RAGSearchRequest, request: Request) -> dict[str, Any]:
    rag = get_rag_pipeline()
    p = _req_principal(request)
    allowed = set(allowed_buckets_for_principal(p, rag.kb_cfg))
    if req.buckets is not None and not p.is_admin:
        denied = [b for b in req.buckets if b not in allowed]
        if denied:
            raise HTTPException(status_code=403, detail=f"Tài khoản không có quyền truy cập kho tri thức nghiệp vụ: {', '.join(denied)}.")
    hits = rag.multi_bucket_search(
        req.query,
        buckets=req.buckets,
        top_k_per_bucket=req.top_k_per_bucket,
        allowed_buckets=allowed,
    )
    return {
        "query": req.query,
        "selected_buckets": req.buckets or rag.route_buckets_for_query(req.query, allowed_buckets=allowed),
        "results": [h.to_dict() for h in hits],
    }


# ==============================================================================
# MULTIMODAL UPLOADS (PDF ORG CHART, FLOWCHART IMAGE, EXCEL TRAINEES)
# ==============================================================================


@app.post("/api/v1/upload/org-pdf")
async def upload_org_pdf(file: UploadFile = File(...)) -> dict[str, Any]:
    upload_dir = get_settings().resolved_output_dir / "_uploads"
    target = _safe_upload_target(upload_dir, file.filename, default_name="org_chart.pdf", prefix=f"{uuid4().hex[:8]}_")
    raw_bytes = await _read_upload_bytes_limited(file)

    def _save_and_parse() -> Any:
        target.write_bytes(raw_bytes)
        return parse_org_chart_pdf(target)

    org_tree = await asyncio.to_thread(_save_and_parse)
    return {
        "saved_path": str(target),
        "org_tree": org_tree.model_dump(),
        "ascii_tree": org_tree.to_ascii_tree(),
    }


@app.post("/api/v1/upload/flowchart-image")
async def upload_flowchart_image(file: UploadFile = File(...)) -> dict[str, Any]:
    upload_dir = get_settings().resolved_output_dir / "_uploads"
    target = _safe_upload_target(upload_dir, file.filename, default_name="flowchart.png", prefix=f"{uuid4().hex[:8]}_")
    raw_bytes = await _read_upload_bytes_limited(file)

    def _save_and_extract() -> Any:
        target.write_bytes(raw_bytes)
        return extract_production_flowchart(target)

    flow = await asyncio.to_thread(_save_and_extract)
    return {"saved_path": str(target), "production_flow": flow.model_dump()}


@app.post("/api/v1/upload/trainees")
async def upload_trainees(file: UploadFile = File(...)) -> dict[str, Any]:
    upload_dir = get_settings().resolved_output_dir / "_uploads"
    target = _safe_upload_target(upload_dir, file.filename, default_name="trainees.xlsx", prefix=f"{uuid4().hex[:8]}_")
    raw_bytes = await _read_upload_bytes_limited(file)

    def _save_and_parse() -> Any:
        target.write_bytes(raw_bytes)
        return parse_trainees_file(target)

    trainees = await asyncio.to_thread(_save_and_parse)
    return {"saved_path": str(target), "count": len(trainees), "trainees": [t.model_dump() for t in trainees]}


# ==============================================================================
# MULTI-AGENT WORKFLOW: HITL #1 -> BATCH OR PER-DOC ANTI-TIMEOUT EXECUTION -> DOWNLOAD
# ==============================================================================


@app.post("/api/v1/plan")
def create_plan(req: PlanRequest, request: Request) -> dict[str, Any]:
    """Pha 1: Chạy Intake + Boss Agent lập kế hoạch tích hợp IMS & dừng tại HITL #1 (lưu vào DB)."""
    p = _req_principal(request)
    owner_ids = _req_owner_ids(request)
    if req.session_id and owner_ids is not None:
        st = get_web_memory_store()
        if st.get_session(req.session_id) is not None and not st.can_access_session(req.session_id, owner_ids):
            raise HTTPException(status_code=403, detail="Bạn không có quyền tạo kế hoạch vào phiên của người dùng khác.")
    orch = get_orchestrator()
    res = orch.create_plan_hitl1(
        req.profile,
        session_id=req.session_id,
        hitl_1_feedback=req.hitl_1_feedback,
        owner_id=p.primary_owner_id,
    )
    if res.get("task_id"):
        try:
            from src.crm.unified_sync_service import sync_delivery_project_to_crm

            org_code = str(getattr(p, "organization_code", "") or "").strip().upper() or "ISOCERT"
            prof_dict = req.profile.model_dump() if hasattr(req.profile, "model_dump") else dict(req.profile or {})
            sync_delivery_project_to_crm(
                DualDatabaseAdapter(),
                {
                    "task_id": res["task_id"],
                    "company_name": prof_dict.get("company_full_name") or prof_dict.get("company_name") or "",
                    "tax_code": prof_dict.get("tax_code") or "",
                    "owner_id": p.primary_owner_id,
                    "assigned_expert_id": p.canonical_owner_id,
                    "provider_org_code": org_code,
                    "profile": prof_dict,
                    "status": res.get("status") or "hitl_1_pending",
                },
                provision_local_folders=False,
            )
        except Exception as sync_exc:
            logger.debug("Non-fatal CRM org sync on /api/v1/plan: %s", sync_exc)
    return {
        "task_id": res["task_id"],
        "session_id": res.get("session_id"),
        "status": res.get("status"),
        "validation_errors": res.get("validation_errors", []),
        "drive_tree_text": res.get("drive_tree_text", ""),
        "master_plan": res["master_plan"].model_dump() if "master_plan" in res else None,
        "handoff_log": [m.model_dump() for m in res.get("handoff_log", [])],
    }


@app.post("/api/v1/execute/{task_id}")
def approve_and_execute(task_id: str, request: Request) -> dict[str, Any]:
    """Pha 2 (Batch): Phê duyệt HITL #1 & xuất toàn bộ bộ hồ sơ."""
    _require_task_access(task_id, request)
    orch = get_orchestrator()
    try:
        res = orch.approve_and_execute(task_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return {
        "task_id": res["task_id"],
        "session_id": res.get("session_id"),
        "status": res.get("status"),
        "qa_passed_all": res.get("qa_passed_all", False),
        "retry_count": res.get("retry_count", 0),
        "output_directory": res.get("output_directory", ""),
        "rendered_files": res.get("rendered_files", {}),
        "generated_documents": get_web_memory_store().list_generated_docs(task_id),
        "qa_reports": {k: v.model_dump() for k, v in res.get("qa_reports", {}).items()},
        "handoff_log": [m.model_dump() for m in res.get("handoff_log", [])],
    }


@app.post("/api/v1/execute/{task_id}/doc/{doc_code}")
def execute_single_doc_vercel_safe(task_id: str, doc_code: str, request: Request) -> dict[str, Any]:
    """Pha 2 (Chống Timeout Vercel): Xuất từng mã tài liệu 1 và lưu trực tiếp vào PostgreSQL/SQLite."""
    _require_task_access(task_id, request)
    orch = get_orchestrator()
    try:
        return orch.execute_single_document(task_id, doc_code)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _load_task_workflow(task_id: str) -> dict[str, Any]:
    loaded = get_web_memory_store().load_workflow_state_by_task(task_id)
    if loaded is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy task_id='{task_id}'.")
    return loaded[1]


@app.get("/api/v1/forms/{task_id}")
def list_operational_forms(task_id: str, request: Request) -> dict[str, Any]:
    _require_task_access(task_id, request)
    _load_task_workflow(task_id)
    forms = get_web_memory_store().list_operational_forms(task_id)
    return {"task_id": task_id, "forms": [form.model_dump(mode="json") for form in forms]}


@app.post("/api/v1/forms/{task_id}/drafts")
def create_operational_form_drafts(task_id: str, request: Request) -> dict[str, Any]:
    _require_task_access(task_id, request)
    workflow_state = _load_task_workflow(task_id)
    store = get_web_memory_store()
    session_id = str(workflow_state.get("session_id") or f"SES-{task_id}")
    emit_agent_flow(task_id, "form_builder", "running", edge_from="hitl_2", edge_to="form_builder")
    drafts = extract_operational_form_drafts(task_id, session_id, workflow_state, store=store)
    if not drafts:
        qa_reports = workflow_state.get("qa_reports") or {}
        if not any(
            report.passed if hasattr(report, "passed") else bool((report or {}).get("passed", False))
            for report in qa_reports.values()
        ):
            emit_agent_flow(task_id, "form_builder", "error", meta={"reason": "no_qa_passed"})
            raise HTTPException(
                status_code=409,
                detail="Chưa có tài liệu HITL #2 nào QA đạt; không thể tạo bản nháp biểu mẫu.",
            )
        emit_agent_flow(task_id, "form_builder", "error", meta={"reason": "no_form_register"})
        raise HTTPException(
            status_code=422,
            detail="Không tìm thấy danh mục biểu mẫu có mã và tên rõ ràng trong các tài liệu QA đạt.",
        )
    saved = [store.create_operational_form_draft(form) for form in drafts]
    emit_agent_flow(task_id, "form_builder", "done", meta={"forms_count": len(saved)})
    emit_agent_flow(task_id, "hitl_3", "hitl_paused", edge_from="form_builder", edge_to="hitl_3", meta={"forms_count": len(saved)})
    return {"task_id": task_id, "forms": [form.model_dump(mode="json") for form in saved]}


@app.patch("/api/v1/forms/{task_id}/{form_id}/review")
def review_operational_form(
    task_id: str,
    form_id: str,
    req: OperationalFormReviewRequest,
    request: Request,
) -> dict[str, Any]:
    _require_task_access(task_id, request)
    store = get_web_memory_store()
    form = store.get_operational_form(task_id, form_id)
    if form is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy biểu mẫu '{form_id}' trong task '{task_id}'.")
    if form.status != "pending_review":
        raise HTTPException(status_code=409, detail=f"Biểu mẫu đã ở trạng thái '{form.status}' và không thể duyệt lại.")

    workflow_state = _load_task_workflow(task_id)
    source_qa = (workflow_state.get("qa_reports") or {}).get(form.source_doc_code)
    source_ast = (workflow_state.get("drafted_asts") or {}).get(form.source_doc_code)
    source_passed = source_qa.passed if hasattr(source_qa, "passed") else bool((source_qa or {}).get("passed", False))
    if not source_passed or source_ast is None:
        raise HTTPException(status_code=409, detail="Tài liệu nguồn không còn QA đạt hoặc không còn khả dụng.")
    if document_ast_sha256(source_ast) != form.source_ast_sha256:
        raise HTTPException(
            status_code=409,
            detail="Tài liệu nguồn đã thay đổi sau khi tạo bản nháp; hãy tạo lại biểu mẫu để cập nhật truy vết.",
        )

    if req.decision == "approve" and not req.fields:
        raise HTTPException(status_code=422, detail="Hãy xác nhận hoặc bổ sung ít nhất một trường trước khi duyệt.")
    if req.decision == "approve":
        reviewed_code = (req.form_code or form.form_code).strip().casefold()
        duplicate = next(
            (
                other
                for other in store.list_operational_forms(task_id)
                if other.form_id != form_id
                and other.status != "rejected"
                and other.form_code.strip().casefold() == reviewed_code
            ),
            None,
        )
        if duplicate is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Mã biểu mẫu '{req.form_code or form.form_code}' đã được dùng trong task này.",
            )

    now = datetime.now().isoformat(timespec="seconds")
    update_data = form.model_dump(mode="python")
    update_data.update(
        {
            "form_code": req.form_code.strip() if req.form_code is not None else form.form_code,
            "form_title": req.form_title.strip() if req.form_title is not None else form.form_title,
            "responsible_department": (
                req.responsible_department.strip()
                if req.responsible_department is not None
                else form.responsible_department
            ),
            "retention_period": req.retention_period.strip() if req.retention_period is not None else form.retention_period,
            "fields": req.fields if req.fields is not None else form.fields,
            "status": "approved" if req.decision == "approve" else "rejected",
            "reviewer_note": req.reviewer_note.strip(),
            "updated_at": now,
        }
    )
    if req.decision == "approve":
        update_data["fields"] = [
            field.model_copy(update={"needs_confirmation": False})
            for field in update_data["fields"]
        ]
    reviewed = OperationalFormDraft.model_validate(update_data)

    docx_bytes: bytes | None = None
    xlsx_bytes: bytes | None = None
    if req.decision == "approve":
        output_root = get_settings().resolved_output_dir
        output_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="hitl3_", dir=output_root) as tmp_dir:
            docx_path = Path(tmp_dir) / "operational_form.docx"
            render_operational_form_docx(reviewed, docx_path)
            docx_bytes = docx_path.read_bytes()
        xlsx_bytes = render_operational_form_xlsx(reviewed)

    if not store.save_operational_form_review(reviewed, docx_bytes=docx_bytes, xlsx_bytes=xlsx_bytes):
        raise HTTPException(status_code=409, detail="Biểu mẫu đã được xử lý bởi một yêu cầu khác; hãy tải lại danh sách.")
    remaining_pending = any(f.status == "pending_review" for f in store.list_operational_forms(task_id))
    emit_agent_flow(
        task_id,
        "hitl_3",
        "hitl_paused" if remaining_pending else "done",
        meta={"form_code": reviewed.form_code, "decision": req.decision},
    )
    return {"form": reviewed.model_dump(mode="json")}


@app.get("/api/v1/forms/{task_id}/{form_id}/download/{file_format}")
def download_operational_form(task_id: str, form_id: str, file_format: Literal["docx", "xlsx"], request: Request) -> Response:
    _require_task_access(task_id, request)
    store = get_web_memory_store()
    form = store.get_operational_form(task_id, form_id)
    if form is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy biểu mẫu '{form_id}'.")
    if form.status != "approved":
        raise HTTPException(status_code=409, detail="Chỉ có thể tải biểu mẫu đã được duyệt tại HITL #3.")
    item = store.get_approved_operational_form_file(task_id, form_id, file_format)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tệp {file_format.upper()} cho biểu mẫu đã duyệt.")
    approved_form, data = item
    mime_type = (
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        if file_format == "docx"
        else "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    filename = quote(f"{approved_form.form_code}_{approved_form.form_title}.{file_format}", safe="")
    return Response(
        content=data,
        media_type=mime_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@app.get("/api/v1/stream/{task_id}")
async def stream_task_events(task_id: str, request: Request) -> EventSourceResponse:
    _require_task_access(task_id, request)
    orch = get_orchestrator()
    session = orch.get_session(task_id)
    if not session:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy task_id={task_id}")

    async def event_gen():
        for msg in session.get("handoff_log", []):
            payload = msg.model_dump() if hasattr(msg, "model_dump") else msg
            yield {"event": "handoff", "data": json.dumps(payload, ensure_ascii=False)}
        yield {"event": "done", "data": json.dumps({"status": session.get("status", "unknown")})}

    return EventSourceResponse(event_gen())


@app.get("/api/v1/download/{task_id}/doc/{doc_code}")
def download_single_docx(task_id: str, doc_code: str, request: Request) -> Response:
    """Tải 1 file Word (.docx) trực tiếp từ DB bền vững (hoạt động kể cả sau khi Vercel /tmp bị xóa)."""
    _require_task_access(task_id, request)
    item = get_web_memory_store().get_generated_docx_bytes(task_id, doc_code)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy file '{doc_code}' cho task '{task_id}'.")
    file_name, _, data = item
    encoded_name = quote(file_name)
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}"},
    )


@app.get("/api/v1/chat-artifacts/{artifact_id}/download")
def download_chat_artifact(artifact_id: str, request: Request) -> Response:
    """Tải trực tiếp tệp Word (.docx) hoặc ảnh biểu đồ PNG sinh từ Chat Tab 1."""
    store = get_web_memory_store()
    item = store.get_chat_artifact(artifact_id)
    if item is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy artifact '{artifact_id}'.")
    owner_ids = _req_owner_ids(request)
    if owner_ids is not None and not store.can_access_artifact(artifact_id, owner_ids):
        raise HTTPException(status_code=403, detail="Bạn không có quyền tải tệp của người dùng khác.")
    raw = bytes(item.get("artifact_bytes") or b"")
    if not raw and item.get("file_path"):
        art_root = (get_settings().resolved_output_dir / "chat_artifacts").resolve()
        candidate = Path(str(item["file_path"])).resolve()
        if candidate.is_file() and candidate.is_relative_to(art_root):
            raw = candidate.read_bytes()
    if not raw:
        raise HTTPException(status_code=404, detail=f"Nội dung artifact '{artifact_id}' trống hoặc đã bị xóa.")
    fname = str(item.get("filename") or f"{artifact_id}.bin")
    encoded_name = quote(fname)
    mime = str(item.get("mime_type") or "application/octet-stream")
    return Response(
        content=raw,
        media_type=mime,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded_name}"},
    )


@app.get("/api/v1/download/{task_id}/bundle.zip")
def download_zip_bundle(task_id: str, request: Request) -> StreamingResponse:
    """Nén toàn bộ file .docx từ DB bền vững (hoặc đĩa cục bộ) thành 1 file ZIP."""
    _require_task_access(task_id, request)
    db_files = get_web_memory_store().get_all_generated_docx_for_task(task_id)
    buf = BytesIO()

    if db_files:
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for file_name, subfolder, raw_bytes in db_files:
                arc = f"{subfolder}/{file_name}" if subfolder else file_name
                zf.writestr(arc, raw_bytes)
    else:
        orch = get_orchestrator()
        session = orch.get_session(task_id)
        if not session or not session.get("rendered_files"):
            raise HTTPException(status_code=404, detail="Chưa có tài liệu xuất bản cho phiên này.")
        out_root = Path(session.get("output_directory", ""))
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fpath_str in session["rendered_files"].values():
                p = Path(fpath_str)
                if p.exists():
                    arc = str(p.relative_to(out_root)) if out_root and p.is_relative_to(out_root) else p.name
                    zf.write(p, arcname=arc)

    buf.seek(0)
    safe_task_id = re.sub(r"[^A-Za-z0-9_.-]", "_", str(task_id or "")).strip("._") or "task"
    return StreamingResponse(
        buf,
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{safe_task_id}_Bo_Ho_So_ISO.zip"'},
    )


@app.get("/api/v1/observability/traces")
def get_recent_observability_traces(limit: int = 25, event: str = "") -> dict[str, Any]:
    """Đọc log JSONL telemetry siêu nhẹ (độ trễ, điểm RAG, tool calls, fallback) từ outputs/traces/."""
    from src.core.telemetry import read_recent_traces

    items = read_recent_traces(limit=limit, event_type=event)
    return {"count": len(items), "traces": items}


@app.get("/api/v1/observability/coherence-review")
@app.post("/api/v1/observability/coherence-review")
def run_observability_coherence_review(
    run_rag_eval: bool = False,
    with_llm: bool = False,
    stage_patches: bool = False,
) -> dict[str, Any]:
    """Chạy System Coherence & Harmony Reviewer Agent (SK-17 — 100% read-only trên RAG & skills/*.md)."""
    from src.agents.coherence_reviewer_agent import run_system_coherence_review

    emit_agent_flow("evolution", "telemetry", "done", view="evolution")
    emit_agent_flow("evolution", "sk17_coherence", "running", view="evolution", edge_from="telemetry", edge_to="sk17_coherence")
    rep = run_system_coherence_review(
        run_rag_eval=run_rag_eval,
        llm_synthesis=with_llm,
        propose_skill_patches=stage_patches,
        record_trace=True,
    )
    emit_agent_flow("evolution", "sk17_coherence", "done", view="evolution", meta={"score": getattr(rep, "total_score", 0)})
    if stage_patches:
        emit_agent_flow("evolution", "sk18_governor", "done", view="evolution", edge_from="sk17_coherence", edge_to="sk18_governor")
    return {
        **rep.model_dump(),
        "markdown": rep.to_markdown(),
    }


class LearningGovernorRequest(BaseModel):
    trigger_source: str = "api"
    auto_reject_blocked: bool = True
    allow_auto_apply_low_risk: bool = False
    run_vault_audit: bool = True
    python_candidate_code: str = ""
    python_candidate_tests: list[dict[str, Any]] | None = None
    enable_llm_brief: bool = False


@app.post("/api/v1/learning/governor/review")
def run_learning_governor_endpoint(req: LearningGovernorRequest | None = None) -> dict[str, Any]:
    """Chạy Agent 13 (SK-18 Learning Governor): kiểm duyệt hàng chờ tự học, code Python, RAG/FTS5 và xuất HandoffMessage gửi Agent Mẹ."""
    from src.agents.learning_governor_agent import (
        format_governor_report_markdown,
        run_learning_governor,
    )

    body = req or LearningGovernorRequest()
    emit_agent_flow("evolution", "telemetry", "done", view="evolution")
    emit_agent_flow("evolution", "sk18_governor", "running", view="evolution", edge_from="sk15_evol", edge_to="sk18_governor")
    rep = run_learning_governor(
        trigger_source=body.trigger_source,
        auto_reject_blocked=body.auto_reject_blocked,
        allow_auto_apply_low_risk=body.allow_auto_apply_low_risk,
        run_vault_audit=body.run_vault_audit,
        python_candidate_code=body.python_candidate_code,
        python_candidate_tests=body.python_candidate_tests,
        enable_llm_brief=body.enable_llm_brief,
        save_report=True,
        emit_trace=True,
    )
    emit_agent_flow(
        "evolution",
        "sk18_governor",
        "done",
        view="evolution",
        meta={"governance_score": rep.governance_score, "rejected": rep.rejected_count},
    )
    emit_agent_flow(
        "evolution",
        "hitl_tab3",
        "hitl_paused" if rep.recommended_count > 0 else "done",
        view="evolution",
        edge_from="secretary",
        edge_to="hitl_tab3",
        meta={"recommended": rep.recommended_count},
    )
    return {
        **rep.model_dump(mode="json"),
        "markdown": format_governor_report_markdown(rep),
    }


@app.get("/api/v1/learning/governor/reports")
def list_learning_governor_reports(limit: int = 20, report_id: str = "") -> dict[str, Any]:
    """Xem sổ cái lịch sử báo cáo kiểm duyệt tự học (`learning_audit_reports`) gửi Agent Mẹ."""
    from src.knowledge.learning_store import get_learning_store

    store = get_learning_store()
    if report_id.strip():
        detail = store.get_audit_report(report_id.strip())
        if detail is None:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy báo cáo '{report_id}'.")
        return {"report": detail}
    items = store.list_audit_reports(limit=limit)
    return {"count": len(items), "reports": items}


@app.get("/api/v1/learning/template-maps")
def list_learned_template_slot_maps(limit: int = 100) -> dict[str, Any]:
    """Liệt kê các bản đồ vị trí slot `.docx` đã tự học theo `template_sha256`."""
    from src.knowledge.learning_store import get_learning_store

    items = get_learning_store().list_template_slot_maps(limit=limit)
    return {"count": len(items), "template_maps": items}


class SkillShadowEvalRequest(BaseModel):
    markdown_addition: str
    proposed_section: str = "SOP"
    trigger_error_summary: str = ""
    emit_trace: bool = False


class SkillCompactionRequest(BaseModel):
    force: bool = False
    stage_to_hitl: bool = True


class SkillRollbackRequest(BaseModel):
    backup_filename: str = ""
    reason: str = ""


@app.get("/api/v1/learning/skills/scorecard")
def get_skills_effectiveness_scorecard(
    skill_id: str = "",
    include_history: bool = False,
    trace_limit: int = 200,
    history_limit: int = 30,
) -> dict[str, Any]:
    """Tính & trả Scorecard hiệu quả cho `SK-01..SK-20` (first-pass QA per-round & per-task, retry, edit-delta, tokens, patch acceptance, compaction)."""
    from src.agents.skill_evolution_engine import compute_skill_scorecards
    from src.knowledge.learning_store import get_learning_store

    res = compute_skill_scorecards(trace_limit=trace_limit, save_snapshot=False, emit_trace=False)
    sid = skill_id.strip().upper()
    if sid:
        filtered = [c for c in res["skills"] if c["skill_id"].upper() == sid]
        if not filtered:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy Skill '{sid}'.")
        res["skills"] = filtered
        res["total_skills"] = len(filtered)
    if include_history:
        res["snapshots_history"] = get_learning_store().list_skill_metrics_snapshots(
            skill_id=sid,
            limit=history_limit,
        )
    return res


@app.post("/api/v1/learning/skills/scorecard/snapshot")
def save_skills_scorecard_snapshot(trace_limit: int = 200) -> dict[str, Any]:
    """Tính & lưu bền ảnh chụp Scorecard toàn bộ 20 Skills vào bảng `skill_metrics_snapshots`."""
    from src.agents.skill_evolution_engine import compute_skill_scorecards

    return compute_skill_scorecards(trace_limit=trace_limit, save_snapshot=True, emit_trace=True)


@app.get("/api/v1/learning/skills/{skill_id}/history")
def get_skill_version_history(skill_id: str, limit: int = 20) -> dict[str, Any]:
    """Xem thống kê tệp Skill (version, dòng, số khối patch, SHA-256 frontmatter), backup `skills/_history/` & cụm lỗi đang gom."""
    from src.core.skill_loader import inspect_skill_file_stats, list_skill_history
    from src.knowledge.learning_store import get_learning_store

    try:
        stats = inspect_skill_file_stats(skill_id.strip().upper())
        backups = list_skill_history(skill_id.strip().upper(), limit=limit)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    clusters = get_learning_store().list_failure_clusters(target_skill_id=skill_id.strip().upper(), limit=30)
    return {
        "ok": True,
        "stats": stats,
        "backups_count": len(backups),
        "backups": backups,
        "failure_clusters_count": len(clusters),
        "failure_clusters": clusters,
    }


@app.post("/api/v1/learning/skills/{skill_id}/shadow-eval")
def run_skill_shadow_ab_eval_endpoint(skill_id: str, req: SkillShadowEvalRequest) -> dict[str, Any]:
    """Chạy Shadow A/B Replay (RAM, 0 ghi đĩa) chấm điểm `(before -> after)` cho 1 bản vá `skill_patch` ứng viên."""
    from src.agents.skill_evolution_engine import run_shadow_ab_eval

    try:
        rep = run_shadow_ab_eval(
            skill_id=skill_id.strip().upper(),
            markdown_addition=req.markdown_addition,
            proposed_section=req.proposed_section,
            trigger_error_summary=req.trigger_error_summary,
            emit_trace=req.emit_trace,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, **rep.model_dump(mode="json")}


@app.post("/api/v1/learning/skills/{skill_id}/compact")
def propose_skill_compaction_endpoint(skill_id: str, req: SkillCompactionRequest | None = None) -> dict[str, Any]:
    """Kiểm toán phình/mâu thuẫn `skills/*.md` (`>= 4` patches hoặc `> 150` dòng) & đề xuất nén vào hàng chờ duyệt tay."""
    from src.agents.skill_evolution_engine import audit_and_propose_skill_compaction

    body = req or SkillCompactionRequest()
    try:
        rep = audit_and_propose_skill_compaction(
            skill_id.strip().upper(),
            force=body.force,
            stage_to_hitl=body.stage_to_hitl,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"ok": True, **rep.model_dump(mode="json")}


@app.post("/api/v1/learning/skills/{skill_id}/rollback")
def rollback_skill_endpoint(skill_id: str, req: SkillRollbackRequest | None = None) -> dict[str, Any]:
    """Rollback 1 chạm tệp `skills/*.md` từ `skills/_history/*.md` (kiểm định `validate_skill_file()` + chống path traversal)."""
    from src.core.skill_loader import rollback_skill_from_history

    body = req or SkillRollbackRequest()
    try:
        return rollback_skill_from_history(
            skill_id.strip().upper(),
            backup_filename=body.backup_filename,
            reason=body.reason,
            rolled_back_by="api_human_hitl",
            emit_trace=True,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class CodeAdvisorScanRequest(BaseModel):
    categories: list[str] | None = None
    trace_limit: int = Field(default=200, ge=20, le=500)
    reopen_dismissed: bool = False
    persist_to_db: bool = True
    emit_trace: bool = True


class CodeProposalStatusRequest(BaseModel):
    status: str = Field(..., description="open | accepted | dismissed (CHỈ cập nhật cờ trong DB, 0 ghi tệp mã nguồn)")


@app.post("/api/v1/learning/code-advisor/scan")
def run_code_advisor_scan_endpoint(req: CodeAdvisorScanRequest | None = None) -> dict[str, Any]:
    """Chạy quét **CHỈ ĐỌC** (`SK-20`) qua 4 bộ phân tích tất định và lưu đề xuất vào `code_improvement_proposals` (0 ghi tệp)."""
    from src.agents.code_advisor_agent import run_code_advisor_scan

    body = req or CodeAdvisorScanRequest()
    emit_agent_flow("evolution", "telemetry", "done", view="evolution")
    emit_agent_flow("evolution", "sk20_advisor", "running", view="evolution", edge_from="telemetry", edge_to="sk20_advisor")
    report = run_code_advisor_scan(
        categories=body.categories,
        trace_limit=body.trace_limit,
        reopen_dismissed=body.reopen_dismissed,
        persist_to_db=body.persist_to_db,
        emit_trace=body.emit_trace,
    )
    emit_agent_flow(
        "evolution",
        "sk20_advisor",
        "done",
        view="evolution",
        meta={"score": report.advisor_score, "findings": report.total_findings},
    )
    emit_agent_flow(
        "evolution",
        "hitl_tab3",
        "hitl_paused" if report.total_findings > 0 else "done",
        view="evolution",
        edge_from="sk20_advisor",
        edge_to="hitl_tab3",
        meta={"proposals": report.total_findings},
    )
    return report.model_dump(mode="json")


@app.get("/api/v1/learning/code-advisor/proposals")
def list_code_advisor_proposals_endpoint(
    status: str = "",
    severity: str = "",
    category: str = "",
    limit: int = 100,
) -> dict[str, Any]:
    """Liệt kê đề xuất cải tiến mã nguồn CHỈ ĐỌC (`SK-20`) từ bảng `code_improvement_proposals`."""
    from src.knowledge.learning_store import get_learning_store

    lstore = get_learning_store()
    items = lstore.list_code_proposals(
        status=status,
        severity=severity,
        category=category,
        limit=limit,
    )
    return {
        "ok": True,
        "read_only_enforced": True,
        "count": len(items),
        "status_counts": lstore.count_code_proposals_by_status(),
        "proposals": items,
    }


@app.post("/api/v1/learning/code-advisor/proposals/{proposal_id}/status")
def update_code_advisor_proposal_status_endpoint(
    proposal_id: str,
    req: CodeProposalStatusRequest,
) -> dict[str, Any]:
    """Đánh dấu trạng thái đề xuất `SK-20` (`open | accepted | dismissed`) — CHỈ đổi cờ DB, tuyệt đối 0 sửa mã nguồn."""
    from src.knowledge.learning_store import get_learning_store

    lstore = get_learning_store()
    try:
        updated = lstore.update_code_proposal_status(proposal_id, req.status)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if updated is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy đề xuất '{proposal_id}'.")
    return {
        "ok": True,
        "read_only_enforced": True,
        "files_written": 0,
        "proposal": updated,
        "status_counts": lstore.count_code_proposals_by_status(),
    }


@app.post("/api/v1/learning/edit-delta")
async def upload_approved_docx_edit_delta(
    approved_file: UploadFile = File(...),
    ai_file: UploadFile | None = File(default=None),
    source_template_file: UploadFile | None = File(default=None),
    task_id: str = Form(""),
    doc_code: str = Form(""),
    target_skill_id: str = Form("SK-05"),
    company_full_name: str = Form(""),
    tax_code: str = Form(""),
) -> dict[str, Any]:
    """Nạp file `.docx` người dùng đã chỉnh tay & chốt để rút Edit-Delta, cập nhật `template_slot_maps` và gửi SK-18 kiểm duyệt.

    Hỗ trợ 2 cách truyền bản AI gốc:
    1. Upload trực tiếp `ai_file` (.docx AI xuất ra) — không bắt buộc nhớ `task_id`/`doc_code`.
    2. Nhập `task_id` + `doc_code` — hệ thống tự lấy bản `.docx` AI đã lưu trong DB cùng `CompanyProfile`.
    """
    import tempfile
    from src.agents.learning_governor_agent import ingest_user_approved_docx_delta
    from src.core.state import CompanyProfile, ScopeInfo

    max_mb = max(1, int(getattr(get_settings(), "max_upload_size_mb", 30) or 30))
    max_bytes = max_mb * 1024 * 1024

    fname = approved_file.filename or "approved.docx"
    if not fname.lower().endswith(".docx"):
        raise HTTPException(status_code=400, detail="Chỉ hỗ trợ tệp .docx đã chỉnh sửa (approved_file).")
    raw_bytes = await approved_file.read()
    if len(raw_bytes) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Tệp approved_file vượt quá giới hạn {max_mb} MB.")

    tid = task_id.strip()
    dcode = doc_code.strip()
    has_ai_upload = bool(ai_file is not None and (ai_file.filename or "").strip())

    mem_store = get_web_memory_store()
    session_id = f"SES-{tid or 'EDIT-DELTA'}"
    profile: CompanyProfile | None = None
    src_tpl_path = ""
    ai_fname = f"{dcode or 'ai_draft'}.docx"
    ai_bytes = b""

    if tid:
        loaded = await asyncio.to_thread(mem_store.load_workflow_state_by_task, tid)
        if loaded:
            session_id = loaded[0]
            st_dict = loaded[1] or {}
            profile = st_dict.get("company_profile")
            if dcode:
                ast_obj = (st_dict.get("drafted_asts") or {}).get(dcode)
                src_tpl_path = getattr(ast_obj, "source_template_local_path", "") if ast_obj is not None else ""

    if has_ai_upload and ai_file is not None:
        up_ai_name = ai_file.filename or "ai_draft.docx"
        if not up_ai_name.lower().endswith(".docx"):
            raise HTTPException(status_code=400, detail="Chỉ hỗ trợ tệp .docx cho bản AI gốc (ai_file).")
        ai_bytes = await ai_file.read()
        if len(ai_bytes) > max_bytes:
            raise HTTPException(status_code=413, detail=f"Tệp ai_file vượt quá giới hạn {max_mb} MB.")
        ai_fname = up_ai_name
    elif tid and dcode:
        stored_ai = await asyncio.to_thread(mem_store.get_generated_docx_bytes, tid, dcode)
        if stored_ai is None:
            raise HTTPException(
                status_code=404,
                detail=f"Không tìm thấy bản .docx AI đã xuất cho task_id='{tid}', doc_code='{dcode}'. Hãy tải kèm file AI gốc (.docx).",
            )
        ai_fname, _sub, ai_bytes = stored_ai
    else:
        raise HTTPException(
            status_code=400,
            detail="Vui lòng tải kèm file .docx AI gốc (ai_file) HOẶC nhập đủ cả task_id và doc_code.",
        )

    tpl_bytes = b""
    tpl_fname = ""
    if source_template_file is not None and (source_template_file.filename or "").strip():
        tpl_fname = source_template_file.filename or "template.docx"
        if not tpl_fname.lower().endswith(".docx"):
            raise HTTPException(status_code=400, detail="Chỉ hỗ trợ tệp .docx cho file mẫu gốc (source_template_file).")
        tpl_bytes = await source_template_file.read()
        if len(tpl_bytes) > max_bytes:
            raise HTTPException(status_code=413, detail=f"Tệp source_template_file vượt quá giới hạn {max_mb} MB.")

    if profile is None and (company_full_name.strip() or tax_code.strip()):
        profile = CompanyProfile(
            company_full_name=company_full_name.strip() if len(company_full_name.strip()) >= 2 else "Doanh nghiệp",
            tax_code=tax_code.strip() if len(tax_code.strip()) >= 5 else "0000000000",
            hq_address="N/A",
            scopes=ScopeInfo(assessment_scope="N/A"),
        )

    def _run_edit_delta() -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            td = Path(tmp)
            ai_path = _safe_upload_target(td, ai_fname or "ai_draft.docx", default_name="ai_draft.docx")
            ap_path = _safe_upload_target(td, f"approved_{fname}", default_name="approved.docx")
            ai_path.write_bytes(ai_bytes)
            ap_path.write_bytes(raw_bytes)
            effective_tpl: Path | str | None = src_tpl_path or None
            if tpl_bytes:
                tpl_path = _safe_upload_target(td, f"tpl_{tpl_fname}", default_name="tpl_source.docx")
                tpl_path.write_bytes(tpl_bytes)
                effective_tpl = tpl_path
            return ingest_user_approved_docx_delta(
                ai_docx_path=ai_path,
                approved_docx_path=ap_path,
                source_template_path=effective_tpl,
                profile=profile,
                session_id=session_id,
                task_id=tid or "UPLOAD-DELTA",
                doc_code=dcode or Path(ai_fname).stem[:32],
                target_skill_id=target_skill_id.strip() or "SK-05",
            )

    return await asyncio.to_thread(_run_edit_delta)


@app.get("/api/v1/learning/web-sources")
def list_authorized_web_sources() -> dict[str, Any]:
    """Đọc cấu hình allowlist nguồn web/API được cấp phép (`configs/authorized_web_sources.yaml`, fail-closed)."""
    from src.knowledge.web_staging_bridge import load_authorized_web_sources

    cfg = load_authorized_web_sources()
    enabled_sources = [s for s in cfg.get("sources", []) if s.get("enabled")]
    return {
        **cfg,
        "total_sources": len(cfg.get("sources", [])),
        "enabled_sources_count": len(enabled_sources),
    }


@app.get("/api/v1/learning/web-registry")
def list_web_crawl_registry(limit: int = 50, source_id: str = "", status: str = "") -> dict[str, Any]:
    """Xem lịch sử URL đã xử lý từ sidecar crawler worker (`web_crawl_registry`)."""
    from src.knowledge.web_staging_bridge import get_web_crawl_registry

    items = get_web_crawl_registry().list_records(limit=limit, source_id=source_id, status=status)
    return {"count": len(items), "records": items}


@app.post("/api/v1/learning/web-ingest")
def ingest_authorized_web_batch(req: dict[str, Any], request: Request) -> dict[str, Any]:
    """Cổng tiếp nhận tài liệu từ `services/crawler-worker/` (fail-closed allowlist + SSRF guard + SK-18 → Staging duyệt tay)."""
    from pydantic import ValidationError as PydanticValidationError
    from src.knowledge.web_staging_bridge import (
        WebIngestBatchRequest,
        ingest_web_candidates_to_staging,
    )

    expected_tok = (get_settings().web_ingest_token or "").strip()
    if expected_tok:
        supplied = (request.headers.get("X-Worker-Token") or "").strip()
        if not supplied or not _constant_time_secret_match(supplied, expected_tok):
            raise HTTPException(status_code=401, detail="Thiếu hoặc sai header X-Worker-Token cho crawler worker.")

    try:
        parsed = WebIngestBatchRequest.model_validate(req)
    except PydanticValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors()) from exc

    return ingest_web_candidates_to_staging(
        parsed.documents,
        worker_run_id=parsed.worker_run_id,
        emit_trace=True,
    )


@app.post("/api/v1/learning/web-ingest-file")
async def ingest_authorized_web_attachment(
    request: Request,
    file: UploadFile = File(...),
    source_id: str = Form(...),
    url: str = Form(...),
    title: str = Form(""),
    parent_page_url: str = Form(""),
    published_date: str = Form(""),
    etag: str = Form(""),
    last_modified: str = Form(""),
    worker_run_id: str = Form(""),
    robots_checked: bool = Form(True),
    crawler_mode: str = Form("http_cheerio"),
) -> dict[str, Any]:
    """Tiếp nhận tệp đính kèm (`.pdf`/`.docx`/`.xlsx`/`.md`/`.txt`) từ sidecar worker -> SK-14/SK-13 Markdown -> SK-18 -> Staging duyệt tay."""
    import tempfile

    from src.knowledge.web_staging_bridge import (
        ALLOWED_ATTACHMENT_EXTS,
        ALLOWED_CRAWLER_MODES,
        ingest_web_attachment_to_staging,
    )

    expected_tok = (get_settings().web_ingest_token or "").strip()
    if expected_tok:
        supplied = (request.headers.get("X-Worker-Token") or "").strip()
        if not supplied or not _constant_time_secret_match(supplied, expected_tok):
            raise HTTPException(status_code=401, detail="Thiếu hoặc sai header X-Worker-Token cho crawler worker.")

    fname = file.filename or "attachment.pdf"
    ext = Path(fname).suffix.lower()
    if ext not in ALLOWED_ATTACHMENT_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Chỉ hỗ trợ tệp đính kèm: {', '.join(ALLOWED_ATTACHMENT_EXTS)}.",
        )

    raw_bytes = await _read_upload_bytes_limited(file)
    mode_val = crawler_mode if crawler_mode in ALLOWED_CRAWLER_MODES else "http_cheerio"

    def _save_and_ingest_attachment() -> dict[str, Any]:
        with tempfile.TemporaryDirectory() as tmp:
            target = _safe_upload_target(Path(tmp), fname, default_name=f"attachment{ext}")
            target.write_bytes(raw_bytes)
            return ingest_web_attachment_to_staging(
                target,
                source_id=source_id.strip(),
                url=url.strip(),
                title=title.strip(),
                parent_page_url=parent_page_url.strip(),
                published_date=published_date.strip(),
                etag=etag.strip(),
                last_modified=last_modified.strip(),
                worker_run_id=worker_run_id.strip(),
                robots_checked=bool(robots_checked),
                crawler_mode=mode_val,  # type: ignore[arg-type]
                emit_trace=True,
            )

    res = await asyncio.to_thread(_save_and_ingest_attachment)
    if not res.get("ok") and res.get("status") in ("rejected_allowlist", "rejected_extension"):
        raise HTTPException(status_code=403, detail=res.get("reason") or "Bị từ chối bởi allowlist.")
    return res


# ==============================================================================
# TẦNG 3 (THƯ KÝ), DEEP RESEARCH R2 (6 GIAI ĐOẠN FAIL-CLOSED) & KIẾN TRÚC 3 TẦNG
# ==============================================================================


class ProposalTriageRequest(BaseModel):
    dry_run: bool = True
    defer_p2_code_quality: bool = False


class DeepResearchDiscoverRequest(BaseModel):
    topic_query: str = Field(..., min_length=3, max_length=300)
    target_bucket: str = Field(default="kb_vietnam_laws", max_length=64)
    seed_urls: list[str] = Field(default_factory=list, max_length=20)
    max_results: int = Field(default=6, ge=1, le=10)
    provider: str = Field(default="auto", max_length=24)
    rationale: str = Field(default="", max_length=500)


class SourceQueueReviewRequest(BaseModel):
    action: str = Field(..., pattern="^(approve|reject)$")
    reviewer: str = Field(default="admin_ui", min_length=1, max_length=80)
    target_bucket: str = Field(default="", max_length=64)
    approved_mode: str = Field(default="http_cheerio", max_length=32)
    allowed_hostnames: list[str] | None = None
    include_patterns: list[str] | None = None
    exclude_patterns: list[str] | None = None
    max_depth: int = Field(default=2, ge=0, le=2)
    max_pages: int = Field(default=25, ge=1, le=30)
    refresh_interval_days: int = Field(default=30, ge=1, le=365)
    effective_until: str = Field(default="", max_length=32)
    reason: str = Field(default="", max_length=300)


class DeepResearchSynthesizeRequest(BaseModel):
    topic_query: str = Field(..., min_length=3, max_length=300)
    target_bucket: str = Field(default="kb_vietnam_laws", max_length=64)
    doc_code: str = Field(default="", max_length=80)
    stage_to_buffer: bool = False
    sources: list[dict[str, Any]] = Field(default_factory=list, max_length=15)


@app.get("/api/v1/observability/secretary-report")
def get_secretary_report(
    window_days: int = 30,
    write_files: bool = False,
    include_markdown: bool = False,
) -> dict[str, Any]:
    """Tầng 3 (Thư ký): Tổng hợp 6 nhóm KPI (kèm 4 nhãn `token_status`) ở chế độ chỉ đọc hoặc tùy chọn xuất tệp."""
    from src.agents.secretary_reporter_agent import generate_secretary_operations_report

    emit_agent_flow("evolution", "sk18_governor", "done", view="evolution")
    emit_agent_flow("evolution", "secretary", "running", view="evolution", edge_from="sk18_governor", edge_to="secretary")
    rep = generate_secretary_operations_report(
        window_days=max(1, min(365, int(window_days))),
        write_files=bool(write_files),
        emit_trace=bool(write_files),
    )
    emit_agent_flow("evolution", "secretary", "done", view="evolution", meta={"report_date": rep.get("report_date", "")})
    emit_agent_flow("evolution", "hitl_tab3", "done", view="evolution", edge_from="secretary", edge_to="hitl_tab3")
    if not include_markdown:
        rep.pop("markdown_preview", None)
    return rep


@app.post("/api/v1/observability/secretary-report/export")
def export_secretary_report(window_days: int = 30) -> dict[str, Any]:
    """Tầng 3 (Thư ký): Xuất báo cáo `.md`, `.json`, `.csv` vào `outputs/reports/` và trả tóm tắt Telegram."""
    from src.agents.secretary_reporter_agent import (
        format_secretary_telegram_brief,
        generate_secretary_operations_report,
    )

    emit_agent_flow("evolution", "sk18_governor", "done", view="evolution")
    emit_agent_flow("evolution", "secretary", "running", view="evolution", edge_from="sk18_governor", edge_to="secretary")
    rep = generate_secretary_operations_report(
        window_days=max(1, min(365, int(window_days))),
        write_files=True,
        emit_trace=True,
    )
    emit_agent_flow("evolution", "secretary", "done", view="evolution", meta={"exported": True})
    emit_agent_flow("evolution", "hitl_tab3", "done", view="evolution", edge_from="secretary", edge_to="hitl_tab3")
    return {
        "ok": True,
        "report_date": rep["report_date"],
        "exported_files": rep.get("exported_files") or {},
        "telegram_brief": format_secretary_telegram_brief(rep),
        "recommendations_vi": rep.get("recommendations_vi") or [],
    }


@app.post("/api/v1/observability/proposals/triage")
def api_triage_proposals(req: ProposalTriageRequest) -> dict[str, Any]:
    """Gom nhóm & phân loại backlog `code_improvement_proposals` (`open`) theo `P0/P1/P2` (mặc định `dry_run=true`)."""
    from src.agents.secretary_reporter_agent import triage_code_improvement_proposals

    return triage_code_improvement_proposals(
        dry_run=bool(req.dry_run),
        defer_p2_code_quality=bool(req.defer_p2_code_quality),
    )


@app.get("/api/v1/observability/architecture-tiers")
def api_architecture_tiers() -> dict[str, Any]:
    """Trả về bản đồ 17 agent theo 3 tầng (Thủ thư, Chuyên gia + QA, Thư ký), ngân sách 16 GB RAM & Resource Mutex."""
    from src.core.tier_architecture import get_three_tier_architecture_summary

    return get_three_tier_architecture_summary()


@app.post("/api/v1/librarian/query")
def api_librarian_query(payload: dict[str, Any]) -> dict[str, Any]:
    """Tầng 1 (Thủ thư): Cấp phát `KnowledgePacket` chỉ đọc theo hợp đồng `KnowledgeQuery`."""
    from src.core.tier_architecture import KnowledgeQuery, LibrarianGateway

    try:
        kq = KnowledgeQuery(**payload)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    pkt = LibrarianGateway().query(kq)
    return pkt.model_dump()


@app.post("/api/v1/deep-research/discover")
def api_deep_research_discover(req: DeepResearchDiscoverRequest) -> dict[str, Any]:
    """Deep Research R2 Giai đoạn 1: Khám phá nguồn qua API hợp pháp hoặc nạp tay `seed_urls` vào hàng chờ duyệt."""
    from src.knowledge.deep_research_engine import (
        SSRFBlockedError,
        VALID_SEARCH_PROVIDERS,
        WebSourceApprovalQueueStore,
        discover_candidate_sources,
    )

    try:
        emit_agent_flow("deep_research", "deep_research", "running", view="chat_research", edge_from="tool_dispatcher", edge_to="deep_research", meta={"topic": req.topic_query[:80]})
        if req.seed_urls:
            store = WebSourceApprovalQueueStore()
            item = store.submit_candidate(
                topic_query=req.topic_query,
                target_bucket=req.target_bucket,
                seed_urls=req.seed_urls,
                discovery_provider="manual_seed",
                rationale=req.rationale or "Người dùng đề xuất thủ công chờ duyệt.",
            )
            emit_agent_flow("deep_research", "deep_research", "done", view="chat_research", meta={"queued": 1, "mode": "manual_seed"})
            return {"ok": True, "mode": "manual_seed", "queued_count": 1, "queued": [item]}
        prov = req.provider if req.provider in VALID_SEARCH_PROVIDERS else "auto"
        emit_agent_flow("deep_research", "searxng", "waiting_tool", view="chat_research", edge_from="deep_research", edge_to="searxng", meta={"provider": prov})
        disc_res = discover_candidate_sources(
            topic_query=req.topic_query,
            target_bucket=req.target_bucket,
            max_results=req.max_results,
            provider=prov,  # type: ignore[arg-type]
        )
        emit_agent_flow("deep_research", "searxng", "done", view="chat_research", meta={"queued_count": disc_res.get("queued_count", 0)})
        emit_agent_flow("deep_research", "deep_research", "done", view="chat_research", meta={"ok": bool(disc_res.get("ok"))})
        return disc_res
    except SSRFBlockedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/v1/deep-research/source-queue")
def api_deep_research_list_queue(status: str = "", target_bucket: str = "", limit: int = 50) -> dict[str, Any]:
    """Deep Research R2 Giai đoạn 2: Danh sách nguồn ứng viên trong `web_source_approval_queue`."""
    from src.knowledge.deep_research_engine import WebSourceApprovalQueueStore

    items = WebSourceApprovalQueueStore().list_candidates(status=status, target_bucket=target_bucket, limit=limit)
    return {"ok": True, "count": len(items), "items": items}


@app.post("/api/v1/deep-research/source-queue/{candidate_id}/review")
def api_deep_research_review_source(candidate_id: str, req: SourceQueueReviewRequest) -> dict[str, Any]:
    """Deep Research R2 Giai đoạn 2: Phê duyệt (khóa `max_depth <= 2`, `max_pages <= 30`) hoặc từ chối nguồn."""
    from src.knowledge.deep_research_engine import SSRFBlockedError, WebSourceApprovalQueueStore

    store = WebSourceApprovalQueueStore()
    try:
        if req.action == "approve":
            return store.approve_candidate(
                candidate_id,
                approved_by=req.reviewer,
                target_bucket=req.target_bucket,
                allowed_hostnames=req.allowed_hostnames,
                include_patterns=req.include_patterns,
                exclude_patterns=req.exclude_patterns,
                approved_mode=req.approved_mode,
                max_depth=req.max_depth,
                max_pages=req.max_pages,
                refresh_interval_days=req.refresh_interval_days,
                effective_until=req.effective_until,
            )
        return store.reject_candidate(candidate_id, reviewed_by=req.reviewer, reason=req.reason)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except SSRFBlockedError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/v1/deep-research/synthesize")
def api_deep_research_synthesize(req: DeepResearchSynthesizeRequest) -> dict[str, Any]:
    """Deep Research R2 Giai đoạn 5: Tổng hợp 3 vòng thành Evergreen Markdown (tùy chọn đẩy `knowledge_staging_buffer`)."""
    from src.knowledge.deep_research_engine import SynthesisSourceInput, synthesize_evergreen_markdown_bundle

    try:
        parsed_sources = [SynthesisSourceInput(**s) for s in req.sources]
        emit_agent_flow("deep_research", "deep_research", "running", view="chat_research")
        emit_agent_flow("deep_research", "rag_7_buckets", "done", view="chat_research", edge_from="rag_7_buckets", edge_to="autonomous_loop")
        syn_res = synthesize_evergreen_markdown_bundle(
            topic_query=req.topic_query,
            target_bucket=req.target_bucket,
            sources=parsed_sources,
            doc_code=req.doc_code,
            stage_to_buffer=bool(req.stage_to_buffer),
        )
        emit_agent_flow("deep_research", "autonomous_loop", "done", view="chat_research", meta={"doc_code": req.doc_code})
        return syn_res
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class ResearchQuestionCreateRequest(BaseModel):
    question_text: str = Field(default="", max_length=300)
    target_bucket: str = Field(default="kb_vietnam_laws", max_length=64)
    priority: int = Field(default=65, ge=1, le=100)
    replenish: bool = False
    max_new_questions: int = Field(default=6, ge=1, le=20)


class ResearchQuestionStatusRequest(BaseModel):
    status: str = Field(..., pattern="^(queued|skipped)$")
    priority: int | None = Field(default=None, ge=1, le=100)


class AutonomousResearchRunRequest(BaseModel):
    dry_run: bool = True
    max_questions: int | None = Field(default=None, ge=1, le=10)
    max_pages_per_question: int | None = Field(default=None, ge=1, le=10)
    use_open_search_api: bool = True
    search_provider: str = Field(default="auto", max_length=24)
    run_due_refreshes: bool = True


@app.get("/api/v1/deep-research/refresh-due")
def api_deep_research_refresh_due(limit: int = 50) -> dict[str, Any]:
    """Deep Research R2 Giai đoạn 6: Liệt kê các bản ghi `web_crawl_registry` đến hạn làm mới định kỳ."""
    from src.knowledge.deep_research_engine import scan_due_periodic_refreshes

    return scan_due_periodic_refreshes(limit=limit)


@app.get("/api/v1/deep-research/questions")
def api_deep_research_list_questions(status: str = "", target_bucket: str = "", limit: int = 50) -> dict[str, Any]:
    """Hàng đợi câu hỏi tự động nghiên cứu (`research_question_queue`) + hạn mức ngày hiện tại."""
    from datetime import datetime as _dt

    from src.knowledge.autonomous_research_loop import ResearchQuestionQueueStore
    from src.knowledge.deep_research_engine import get_configured_search_providers

    cfg = get_settings()
    store = ResearchQuestionQueueStore()
    today_prefix = _dt.now().date().isoformat()
    ran_today = store.count_runs_on_date(today_prefix)
    daily_cap = max(1, min(10, int(cfg.deep_research_daily_questions)))
    items = store.list_questions(status=status, target_bucket=target_bucket, limit=limit)
    configured_providers = get_configured_search_providers(cfg)
    return {
        "ok": True,
        "count": len(items),
        "daily_cap": daily_cap,
        "ran_today": ran_today,
        "remaining_today": max(0, daily_cap - ran_today),
        "auto_enabled": bool(cfg.enable_auto_deep_research),
        "search_api_configured": bool(configured_providers),
        "configured_search_providers": configured_providers,
        "search_provider_order": cfg.search_provider_order,
        "summary_counts": store.summary_counts(),
        "items": items,
    }


@app.post("/api/v1/deep-research/questions")
def api_deep_research_create_or_replenish_questions(req: ResearchQuestionCreateRequest) -> dict[str, Any]:
    """Thêm câu hỏi thủ công hoặc kích hoạt AI tự sinh câu hỏi từ syllabus kho mỏng & cụm lỗi QA."""
    from src.knowledge.autonomous_research_loop import (
        ResearchQuestionQueueStore,
        replenish_research_question_queue,
    )

    try:
        if req.replenish and not req.question_text.strip():
            return replenish_research_question_queue(max_new_questions=req.max_new_questions)
        if not req.question_text.strip():
            raise ValueError("Cần nhập `question_text` hoặc đặt `replenish: true`.")
        item = ResearchQuestionQueueStore().enqueue_question(
            question_text=req.question_text,
            target_bucket=req.target_bucket,
            origin="manual",
            priority=req.priority,
        )
        return {"ok": True, "item": item}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/v1/deep-research/questions/{question_id}/status")
def api_deep_research_update_question_status(question_id: str, req: ResearchQuestionStatusRequest) -> dict[str, Any]:
    """Cập nhật trạng thái (`queued` / `skipped`) hoặc độ ưu tiên cho 1 câu hỏi nghiên cứu."""
    from src.knowledge.autonomous_research_loop import ResearchQuestionQueueStore

    try:
        return ResearchQuestionQueueStore().update_status(
            question_id,
            status=req.status,  # type: ignore[arg-type]
            priority=req.priority,
            next_retry_at="" if req.status == "queued" else None,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/v1/deep-research/autonomous/run")
def api_deep_research_autonomous_run(req: AutonomousResearchRunRequest) -> dict[str, Any]:
    """Chạy 1 chu kỳ Tự đặt câu hỏi + Deep Research (mặc định `dry_run=true`; mọi kết quả đều vào Staging duyệt tay)."""
    from src.knowledge.autonomous_research_loop import run_daily_autonomous_research_cycle
    from src.knowledge.deep_research_engine import VALID_SEARCH_PROVIDERS

    prov = req.search_provider if req.search_provider in VALID_SEARCH_PROVIDERS else "auto"
    emit_agent_flow("deep_research", "deep_research", "running", view="chat_research", meta={"dry_run": bool(req.dry_run)})
    emit_agent_flow("deep_research", "searxng", "waiting_tool", view="chat_research", edge_from="deep_research", edge_to="searxng", meta={"provider": prov})
    cyc = run_daily_autonomous_research_cycle(
        dry_run=bool(req.dry_run),
        max_questions_per_day=req.max_questions,
        max_pages_per_question=req.max_pages_per_question,
        use_open_search_api=bool(req.use_open_search_api),
        search_provider=prov,  # type: ignore[arg-type]
        run_due_refreshes=bool(req.run_due_refreshes),
    )
    emit_agent_flow("deep_research", "searxng", "done", view="chat_research")
    emit_agent_flow("deep_research", "deep_research", "done", view="chat_research")
    emit_agent_flow("deep_research", "autonomous_loop", "done", view="chat_research", edge_from="deep_research", edge_to="autonomous_loop", meta={"status": cyc.get("status", ""), "processed": cyc.get("processed_count", 0)})
    return cyc


@app.get("/api/v1/projects")
def list_recent_projects(request: Request) -> list[dict[str, Any]]:
    return ClientMemoryStore(db=get_web_memory_store().db).list_recent_projects(limit=20, owner_ids=_req_owner_ids(request))


class _CachedStaticFiles(StaticFiles):
    """StaticFiles có kèm Cache-Control hợp lý cho tài nguyên tĩnh dưới /static và /tg-app."""

    def __init__(self, *args: Any, no_cache_index: bool = False, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._no_cache_index = no_cache_index

    async def get_response(self, path: str, scope: Any) -> Response:
        response = await super().get_response(path, scope)
        if response.status_code == 200:
            clean_path = str(path or "").strip("/").lower()
            scope_path = str((scope or {}).get("path") or "").rstrip("/").lower()
            if self._no_cache_index and (clean_path in ("", ".", "index.html") or scope_path.endswith("/tg-app")):
                response.headers["Cache-Control"] = "no-cache, must-revalidate"
            elif "cache-control" not in response.headers:
                response.headers["Cache-Control"] = "public, max-age=3600, must-revalidate"
        return response


def _static_file_response(
    file_path: Path,
    media_type: str | None = None,
    *,
    version: str = "",
    no_cache: bool = False,
) -> FileResponse:
    if no_cache:
        cache_control = "no-cache, must-revalidate"
    elif (version or "").strip():
        cache_control = "public, max-age=604800, immutable"
    else:
        cache_control = "public, max-age=3600, must-revalidate"
    return FileResponse(
        str(file_path),
        media_type=media_type,
        headers={"Cache-Control": cache_control},
    )


# Phục vụ giao diện Web App tĩnh (public/) khi chạy local qua uvicorn (trên Vercel do CDN phục vụ trực tiếp)
_PUBLIC_DIR = PROJECT_ROOT / "public"
if _PUBLIC_DIR.exists():
    @app.get("/", include_in_schema=False)
    def serve_web_root() -> FileResponse:
        return _static_file_response(_PUBLIC_DIR / "index.html", no_cache=True)

    @app.get("/styles.css", include_in_schema=False)
    def serve_web_css(v: str = "") -> FileResponse:
        return _static_file_response(_PUBLIC_DIR / "styles.css", media_type="text/css", version=v)

    @app.get("/app.js", include_in_schema=False)
    def serve_web_js(v: str = "") -> FileResponse:
        return _static_file_response(_PUBLIC_DIR / "app.js", media_type="application/javascript", version=v)

    @app.get("/config.js", include_in_schema=False)
    def serve_web_config_js() -> FileResponse:
        return _static_file_response(_PUBLIC_DIR / "config.js", media_type="application/javascript", no_cache=True)

    @app.get("/live_topology.js", include_in_schema=False)
    def serve_live_topology_js(v: str = "") -> FileResponse:
        return _static_file_response(_PUBLIC_DIR / "live_topology.js", media_type="application/javascript", version=v)

    @app.get("/live_topology.css", include_in_schema=False)
    def serve_live_topology_css(v: str = "") -> FileResponse:
        return _static_file_response(_PUBLIC_DIR / "live_topology.css", media_type="text/css", version=v)

    app.mount("/static", _CachedStaticFiles(directory=str(_PUBLIC_DIR)), name="static")
    if (_PUBLIC_DIR / "tg-app").is_dir():
        app.mount(
            "/tg-app",
            _CachedStaticFiles(directory=str(_PUBLIC_DIR / "tg-app"), html=True, no_cache_index=True),
            name="tg-app",
        )


@app.get("/api/v1/topology/{task_id}")
async def get_task_topology_snapshot(task_id: str, request: Request) -> dict[str, Any]:
    """Lấy ảnh chụp lịch sử sự kiện Live Topology (dùng khi F5 hoặc fallback serverless)."""
    _require_topology_access(task_id, request)
    return {
        "task_id": task_id,
        "events": live_graph_bus.get_snapshot(task_id),
    }


@app.get("/api/v1/stream/{task_id}/topology")
async def stream_task_topology(task_id: str, request: Request, once: bool = False) -> StreamingResponse:
    """Endpoint SSE phát trực tiếp dòng chảy sơ đồ Live Agent Topology (có heartbeat giữ kết nối)."""
    _require_topology_access(task_id, request)

    async def event_generator() -> AsyncIterator[str]:
        if once:
            for snap in live_graph_bus.get_snapshot(task_id):
                yield f"event: {snap['type']}\ndata: {json.dumps(snap, ensure_ascii=False)}\n\n"
            return

        subscription = live_graph_bus.subscribe(task_id, heartbeat_seconds=15.0)
        try:
            async for ev in subscription:
                if await request.is_disconnected():
                    break
                if ev is None:
                    yield ": keep-alive\n\n"
                else:
                    yield f"event: {ev['type']}\ndata: {json.dumps(ev, ensure_ascii=False)}\n\n"
        finally:
            await subscription.aclose()

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )