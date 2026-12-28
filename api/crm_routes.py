"""FastAPI router for CRM Khach hang 360 & Workspace Drive (`/api/v1/crm/*`).

Tất cả lời gọi DB/IO/Drive đồng bộ chạy qua `await asyncio.to_thread(...)` (`0 async_blocking_io`).
Phân quyền Granular RBAC fail-closed tại cả middleware (`_resolve_member_authz_path`) lẫn service layer.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Callable, TypeVar
from weakref import WeakSet

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from src.core.settings import get_settings
from src.core.user_auth import AuthPrincipal
from src.crm.analytics_service import CrmAnalyticsService
from src.crm.crm_service import (
    CrmAccountCreate,
    CrmAccountUpdate,
    CrmActivityLogCreate,
    CrmContactCreate,
    CrmContactUpdate,
    CrmEngagementCreate,
    CrmEngagementUpdate,
    CrmService,
    ensure_crm_360_schema,
)
from src.crm.unified_sync_service import get_unified_account_360, run_full_ssot_backfill
from src.crm.workspace_drive_service import WorkspaceDriveService, sanitize_workspace_filename
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.persistent_store import get_web_memory_store

logger = logging.getLogger("iso_agent.crm_routes")
router = APIRouter(prefix="/api/v1/crm", tags=["CRM 360 & Workspace"])

_T = TypeVar("_T")
_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: WeakSet[DualDatabaseAdapter] = WeakSet()
_NOT_FOUND_MARKERS: tuple[str, ...] = (
    "khong tim thay",
    "không tìm thấy",
    "not found",
)


class CrmAccountCreateRequest(CrmAccountCreate):
    """Payload tạo tài khoản CRM kèm cờ tùy chọn cấp phát workspace và upsert theo MST."""

    provision_workspace: bool = False
    upsert_by_tax_code: bool = False


class AssignExpertRequest(BaseModel):
    """Payload phân công chuyên gia phụ trách tài khoản CRM."""

    expert_user_id: str


class CrmContactCreateBody(BaseModel):
    """Payload tạo liên hệ CRM gắn theo `account_id` trên URL."""

    account_id: str = ""
    full_name: str
    role_title: str = ""
    email: str = ""
    phone: str = ""
    zalo_or_telegram: str = ""
    is_primary: bool = False
    notes_vi: str = ""


class CrmEngagementCreateBody(BaseModel):
    """Payload tạo nghiệp vụ CRM gắn theo `account_id` trên URL."""

    account_id: str = ""
    engagement_code: str = ""
    business_line: str = "CONSULTING"
    service_type: str = ""
    standards: list[str] = Field(default_factory=list)
    sales_session_id: str = ""
    delivery_task_id: str = ""
    hitl_stage: str = "NONE"
    lifecycle_status: str = "LEAD"
    assigned_expert_id: str = ""


class CrmActivityLogCreateBody(BaseModel):
    """Payload ghi nhật ký tương tác CRM gắn theo `account_id` trên URL."""

    account_id: str = ""
    engagement_id: str = ""
    activity_type: str = "NOTE"
    channel: str = "WEB"
    summary_vi: str
    details: dict[str, Any] = Field(default_factory=dict)


class WorkspaceProvisionRequest(BaseModel):
    """Payload tùy chọn khi khởi tạo 7 thư mục workspace cho khách hàng."""

    engagement_id: str = ""


class AutoLinkSalesRequest(BaseModel):
    """Payload tự động lưu/liên kết tệp Sales vào `06_Bao_Gia_Hop_Dong_Nghiem_Thu`."""

    local_file_paths: list[str] = Field(default_factory=list)
    sales_session_id: str = ""
    engagement_id: str = ""


class AutoLinkDeliveryRequest(BaseModel):
    """Payload tự động lưu/liên kết tệp Delivery vào `01_Tu_Van_Xay_Dung_He_Thong`."""

    local_file_paths: list[str] = Field(default_factory=list)
    delivery_task_id: str = ""
    hitl_stage: str = "HITL_2_DOCS"
    engagement_id: str = ""


class SsotBackfillRequest(BaseModel):
    """Payload tùy chọn khi chạy đồng bộ SSOT Backfill (Admin-only)."""

    dry_run: bool = False
    provision_local_folders: bool = True
    seed_pricing: bool = True


def get_crm_db() -> DualDatabaseAdapter:
    """Trả về adapter CSDL dùng chung (hỗ trợ monkeypatch và dependency_overrides)."""
    return get_web_memory_store().db


def _ensure_crm_once(db: DualDatabaseAdapter) -> None:
    if type(db) is not DualDatabaseAdapter:
        return
    with _INIT_LOCK:
        if db in _INITIALIZED_DBS:
            return
        ensure_crm_360_schema(db)
        _INITIALIZED_DBS.add(db)


def get_crm_service(db: DualDatabaseAdapter | None = None) -> CrmService:
    """Khởi tạo CrmService gắn với DualDatabaseAdapter."""
    resolved_db = db if db is not None else get_crm_db()
    _ensure_crm_once(resolved_db)
    return CrmService(resolved_db)


def get_workspace_service(db: DualDatabaseAdapter | None = None) -> WorkspaceDriveService:
    """Khởi tạo WorkspaceDriveService gắn với DualDatabaseAdapter."""
    resolved_db = db if db is not None else get_crm_db()
    _ensure_crm_once(resolved_db)
    return WorkspaceDriveService(resolved_db)


def _resolve_crm_service(request: Request) -> CrmService:
    app_obj = getattr(request, "app", None)
    overrides = getattr(app_obj, "dependency_overrides", None) or {}
    svc_override = overrides.get(get_crm_service)
    if svc_override is not None:
        return svc_override()
    db_override = overrides.get(get_crm_db)
    if db_override is not None:
        return get_crm_service(db_override())
    return get_crm_service()


def _resolve_workspace_service(request: Request) -> WorkspaceDriveService:
    app_obj = getattr(request, "app", None)
    overrides = getattr(app_obj, "dependency_overrides", None) or {}
    svc_override = overrides.get(get_workspace_service)
    if svc_override is not None:
        return svc_override()
    db_override = overrides.get(get_crm_db)
    if db_override is not None:
        return get_workspace_service(db_override())
    return get_workspace_service()


def _run_crm(request: Request, fn: Callable[[CrmService], _T]) -> _T:
    return fn(_resolve_crm_service(request))


def _run_ws(request: Request, fn: Callable[[WorkspaceDriveService], _T]) -> _T:
    return fn(_resolve_workspace_service(request))


def _resolve_crm_db(request: Request) -> DualDatabaseAdapter:
    app_obj = getattr(request, "app", None)
    overrides = getattr(app_obj, "dependency_overrides", None) or {}
    db_override = overrides.get(get_crm_db)
    if db_override is not None:
        resolved_db = db_override()
        _ensure_crm_once(resolved_db)
        return resolved_db
    svc_override = overrides.get(get_crm_service)
    if svc_override is not None:
        svc = svc_override()
        db_attr = getattr(svc, "db", None)
        if db_attr is not None:
            _ensure_crm_once(db_attr)
            return db_attr
    resolved_db = get_crm_db()
    _ensure_crm_once(resolved_db)
    return resolved_db


def _require_principal(request: Request) -> AuthPrincipal:
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, AuthPrincipal):
        raise HTTPException(status_code=401, detail="Cần đăng nhập để truy cập CRM 360 & Workspace.")
    return principal


def _handle_exc(exc: Exception, *, single_resource: bool = False) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, (KeyError, FileNotFoundError)):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ValueError):
        msg_low = str(exc).lower()
        if single_resource and any(marker in msg_low for marker in _NOT_FOUND_MARKERS):
            return HTTPException(status_code=404, detail=str(exc))
        return HTTPException(status_code=400, detail=str(exc))
    logger.exception("Lỗi CRM 360 API: %s", exc)
    return HTTPException(status_code=500, detail="Lỗi nội bộ khi xử lý yêu cầu CRM 360.")


def _create_account_sync(
    request: Request,
    principal: AuthPrincipal,
    payload: CrmAccountCreateRequest,
    *,
    provision_workspace: bool,
    upsert_by_tax_code: bool,
) -> dict[str, Any]:
    crm = _resolve_crm_service(request)
    core_payload = CrmAccountCreate.model_validate(
        payload.model_dump(exclude={"provision_workspace", "upsert_by_tax_code"})
    )
    should_upsert = bool(payload.upsert_by_tax_code or upsert_by_tax_code)
    account = crm.create_account(principal, core_payload, upsert_by_tax_code=should_upsert)
    result = account.model_dump()
    if payload.provision_workspace or provision_workspace:
        ws = _resolve_workspace_service(request)
        prov = ws.provision_account_workspace(principal, account.account_id)
        refreshed = crm.get_account(principal, account.account_id)
        if refreshed is not None:
            result = refreshed.model_dump()
        result["workspace"] = prov.model_dump()
    return result


# ---------------------------------------------------------------------------
# Accounts
# ---------------------------------------------------------------------------


@router.get("/accounts")
async def api_list_crm_accounts(
    request: Request,
    query: str = Query(""),
    q: str = Query(""),
    status: str = Query(""),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """Liệt kê hồ sơ khách hàng CRM 360 theo quyền sở hữu & phân công chuyên gia."""
    principal = _require_principal(request)
    search_text = query or q
    try:
        items = await asyncio.to_thread(
            _run_crm,
            request,
            lambda crm: crm.list_accounts(principal, search=search_text, status=status, limit=limit, offset=offset),
        )
        return {"items": [a.model_dump() for a in items], "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.post("/accounts")
async def api_create_crm_account(
    request: Request,
    payload: CrmAccountCreateRequest,
    provision_workspace: bool = Query(False),
    upsert_by_tax_code: bool = Query(False),
) -> dict[str, Any]:
    """Tạo mới (hoặc upsert theo MST) hồ sơ khách hàng CRM 360, tùy chọn cấp phát workspace."""
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(
            _create_account_sync,
            request,
            principal,
            payload,
            provision_workspace=provision_workspace,
            upsert_by_tax_code=upsert_by_tax_code,
        )
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.get("/accounts/{account_id}")
async def api_get_crm_account(request: Request, account_id: str) -> dict[str, Any]:
    """Xem chi tiết hồ sơ khách hàng CRM 360 theo `account_id`."""
    principal = _require_principal(request)
    try:
        account = await asyncio.to_thread(_run_crm, request, lambda crm: crm.get_account(principal, account_id))
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if account is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy khách hàng CRM '{account_id}'.")
    return account.model_dump()


@router.put("/accounts/{account_id}")
async def api_update_crm_account(
    request: Request,
    account_id: str,
    payload: CrmAccountUpdate,
) -> dict[str, Any]:
    """Cập nhật thông tin hồ sơ khách hàng CRM 360."""
    principal = _require_principal(request)
    try:
        account = await asyncio.to_thread(
            _run_crm,
            request,
            lambda crm: crm.update_account(principal, account_id, payload),
        )
        return account.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.delete("/accounts/{account_id}")
async def api_delete_crm_account(request: Request, account_id: str) -> dict[str, Any]:
    """Xóa hồ sơ khách hàng CRM 360 (chỉ Admin hoặc chủ sở hữu)."""
    principal = _require_principal(request)
    try:
        deleted = await asyncio.to_thread(_run_crm, request, lambda crm: crm.delete_account(principal, account_id))
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy khách hàng CRM '{account_id}'.")
    return {"ok": True, "deleted": True, "account_id": account_id}


@router.post("/accounts/{account_id}/assign-expert")
async def api_assign_crm_expert(
    request: Request,
    account_id: str,
    payload: AssignExpertRequest,
) -> dict[str, Any]:
    """Phân công chuyên gia Delivery phụ trách khách hàng CRM."""
    principal = _require_principal(request)
    try:
        account = await asyncio.to_thread(
            _run_crm,
            request,
            lambda crm: crm.assign_expert(principal, account_id, payload.expert_user_id),
        )
        return account.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


# ---------------------------------------------------------------------------
# Contacts
# ---------------------------------------------------------------------------


@router.get("/accounts/{account_id}/contacts")
async def api_list_crm_contacts(request: Request, account_id: str) -> dict[str, Any]:
    """Liệt kê người liên hệ thuộc khách hàng CRM."""
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(_run_crm, request, lambda crm: crm.list_contacts(principal, account_id))
        return {"items": [c.model_dump() for c in items], "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.post("/accounts/{account_id}/contacts")
async def api_create_crm_contact(
    request: Request,
    account_id: str,
    payload: CrmContactCreateBody,
) -> dict[str, Any]:
    """Thêm mới người liên hệ cho khách hàng CRM."""
    principal = _require_principal(request)
    contact_req = CrmContactCreate(account_id=account_id, **payload.model_dump(exclude={"account_id"}))
    try:
        contact = await asyncio.to_thread(_run_crm, request, lambda crm: crm.create_contact(principal, contact_req))
        return contact.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.put("/contacts/{contact_id}")
async def api_update_crm_contact(
    request: Request,
    contact_id: str,
    payload: CrmContactUpdate,
) -> dict[str, Any]:
    """Cập nhật thông tin người liên hệ CRM."""
    principal = _require_principal(request)
    try:
        contact = await asyncio.to_thread(
            _run_crm,
            request,
            lambda crm: crm.update_contact(principal, contact_id, payload),
        )
        return contact.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.delete("/contacts/{contact_id}")
async def api_delete_crm_contact(request: Request, contact_id: str) -> dict[str, Any]:
    """Xóa người liên hệ CRM theo `contact_id`."""
    principal = _require_principal(request)
    try:
        deleted = await asyncio.to_thread(_run_crm, request, lambda crm: crm.delete_contact(principal, contact_id))
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy liên hệ CRM '{contact_id}'.")
    return {"ok": True, "deleted": True, "contact_id": contact_id}


# ---------------------------------------------------------------------------
# Engagements
# ---------------------------------------------------------------------------


@router.get("/accounts/{account_id}/engagements")
async def api_list_crm_engagements(
    request: Request,
    account_id: str,
    business_line: str = Query(""),
    limit: int = Query(100, ge=1, le=500),
) -> dict[str, Any]:
    """Liệt kê nghiệp vụ/dự án (5 nhóm dịch vụ) của khách hàng CRM."""
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(
            _run_crm,
            request,
            lambda crm: crm.list_engagements(principal, account_id=account_id, business_line=business_line, limit=limit),
        )
        return {"items": [e.model_dump() for e in items], "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.post("/accounts/{account_id}/engagements")
async def api_create_crm_engagement(
    request: Request,
    account_id: str,
    payload: CrmEngagementCreateBody,
) -> dict[str, Any]:
    """Tạo mới nghiệp vụ/dự án CRM cho khách hàng."""
    principal = _require_principal(request)
    eng_req = CrmEngagementCreate(account_id=account_id, **payload.model_dump(exclude={"account_id"}))
    try:
        eng = await asyncio.to_thread(_run_crm, request, lambda crm: crm.create_engagement(principal, eng_req))
        return eng.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.get("/engagements/{engagement_id}")
async def api_get_crm_engagement(request: Request, engagement_id: str) -> dict[str, Any]:
    """Xem chi tiết nghiệp vụ CRM theo `engagement_id`."""
    principal = _require_principal(request)
    try:
        eng = await asyncio.to_thread(_run_crm, request, lambda crm: crm.get_engagement(principal, engagement_id))
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if eng is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy nghiệp vụ CRM '{engagement_id}'.")
    return eng.model_dump()


@router.put("/engagements/{engagement_id}")
async def api_update_crm_engagement(
    request: Request,
    engagement_id: str,
    payload: CrmEngagementUpdate,
) -> dict[str, Any]:
    """Cập nhật nghiệp vụ CRM (HITL stage, lifecycle, chuyên gia, Drive sync)."""
    principal = _require_principal(request)
    try:
        eng = await asyncio.to_thread(
            _run_crm,
            request,
            lambda crm: crm.update_engagement(principal, engagement_id, payload),
        )
        return eng.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


# ---------------------------------------------------------------------------
# Activity Logs
# ---------------------------------------------------------------------------


@router.get("/accounts/{account_id}/activities")
async def api_list_crm_activities(
    request: Request,
    account_id: str,
    engagement_id: str = Query(""),
    limit: int = Query(100, ge=1, le=500),
) -> dict[str, Any]:
    """Liệt kê nhật ký tương tác & bàn giao của khách hàng CRM."""
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(
            _run_crm,
            request,
            lambda crm: crm.list_activity_logs(principal, account_id, engagement_id=engagement_id, limit=limit),
        )
        return {"items": [log.model_dump() for log in items], "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.post("/accounts/{account_id}/activities")
async def api_create_crm_activity(
    request: Request,
    account_id: str,
    payload: CrmActivityLogCreateBody,
) -> dict[str, Any]:
    """Ghi mới nhật ký tương tác cho khách hàng CRM."""
    principal = _require_principal(request)
    log_req = CrmActivityLogCreate(account_id=account_id, **payload.model_dump(exclude={"account_id"}))
    try:
        log = await asyncio.to_thread(_run_crm, request, lambda crm: crm.add_activity_log(principal, log_req))
        return log.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


# ---------------------------------------------------------------------------
# Workspace Folders & Files
# ---------------------------------------------------------------------------


@router.post("/accounts/{account_id}/workspace/provision")
async def api_provision_account_workspace(
    request: Request,
    account_id: str,
    engagement_id: str = Query(""),
    payload: WorkspaceProvisionRequest | None = Body(default=None),
) -> dict[str, Any]:
    """Khởi tạo idempotent 7 thư mục chuẩn cho khách hàng trên Drive & lưu trữ nội bộ."""
    principal = _require_principal(request)
    eff_eid = engagement_id or (payload.engagement_id if payload is not None else "")
    try:
        res = await asyncio.to_thread(
            _run_ws,
            request,
            lambda ws: ws.provision_account_workspace(principal, account_id, engagement_id=eff_eid),
        )
        return res.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.get("/accounts/{account_id}/workspace/folders")
async def api_list_workspace_folders(
    request: Request,
    account_id: str,
    engagement_id: str = Query(""),
) -> dict[str, Any]:
    """Liệt kê cây thư mục workspace của khách hàng."""
    principal = _require_principal(request)
    try:
        folders = await asyncio.to_thread(
            _run_ws,
            request,
            lambda ws: ws.list_account_folders(principal, account_id, engagement_id=engagement_id),
        )
        return {"items": [f.model_dump() for f in folders], "count": len(folders)}
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.get("/accounts/{account_id}/workspace/files")
async def api_list_workspace_files(
    request: Request,
    account_id: str,
    folder_key: str = Query(""),
    engagement_id: str = Query(""),
) -> dict[str, Any]:
    """Liệt kê tệp trong workspace của khách hàng (lọc theo `folder_key` / `engagement_id`)."""
    principal = _require_principal(request)
    try:
        files = await asyncio.to_thread(
            _run_ws,
            request,
            lambda ws: ws.list_workspace_files(principal, account_id, folder_key=folder_key, engagement_id=engagement_id),
        )
        return {"items": [f.model_dump() for f in files], "count": len(files)}
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.post("/accounts/{account_id}/workspace/files/upload")
async def api_upload_workspace_file(
    request: Request,
    account_id: str,
    file: UploadFile = File(...),
    folder_key: str = Form("00_LEGAL"),
    engagement_id: str = Form(""),
) -> dict[str, Any]:
    """Tải tệp lên thư mục workspace của khách hàng (kiểm tra path traversal & giới hạn dung lượng)."""
    principal = _require_principal(request)
    try:
        safe_name = sanitize_workspace_filename(file.filename or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    limit_mb = max(1, int(get_settings().max_upload_size_mb))
    limit_bytes = limit_mb * 1024 * 1024
    content = await file.read(limit_bytes + 1)
    if len(content) > limit_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Tệp tải lên vượt quá giới hạn cho phép ({limit_mb} MB).",
        )
    mime_type = file.content_type or "application/octet-stream"
    try:
        rec = await asyncio.to_thread(
            _run_ws,
            request,
            lambda ws: ws.upload_workspace_file(
                principal,
                account_id,
                folder_key=folder_key,
                file_name=safe_name,
                content_bytes=content,
                mime_type=mime_type,
                engagement_id=engagement_id,
            ),
        )
        return rec.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.get("/files/{file_id}/download")
async def api_download_workspace_file(request: Request, file_id: str) -> Any:
    """Tải tệp workspace về máy nếu còn bản lưu cục bộ, hoặc trả liên kết Google Drive."""
    principal = _require_principal(request)
    try:
        info = await asyncio.to_thread(
            _run_ws,
            request,
            lambda ws: ws.get_file_download_info(principal, file_id),
        )
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc

    local_path = info.get("local_path")
    if local_path is not None:
        return FileResponse(
            path=local_path,
            filename=info["file_name"],
            media_type=info.get("mime_type") or "application/octet-stream",
        )
    return {
        "file_id": info["file_id"],
        "file_name": info["file_name"],
        "drive_web_link": info["drive_web_link"],
        "sync_status": info["sync_status"],
    }


@router.get("/files/{file_id}/drive-link")
async def api_get_workspace_file_drive_link(request: Request, file_id: str) -> dict[str, Any]:
    """Lấy liên kết Google Drive và trạng thái đồng bộ của tệp workspace."""
    principal = _require_principal(request)
    try:
        info = await asyncio.to_thread(
            _run_ws,
            request,
            lambda ws: ws.get_file_download_info(principal, file_id),
        )
        return {
            "file_id": info["file_id"],
            "account_id": info["account_id"],
            "folder_id": info["folder_id"],
            "file_name": info["file_name"],
            "drive_file_id": info["drive_file_id"],
            "drive_web_link": info["drive_web_link"],
            "sync_status": info["sync_status"],
        }
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.delete("/files/{file_id}")
async def api_delete_workspace_file(request: Request, file_id: str) -> dict[str, Any]:
    """Xóa mềm tệp workspace theo `file_id` (và dọn tệp cục bộ nếu không còn tham chiếu)."""
    principal = _require_principal(request)
    try:
        deleted = await asyncio.to_thread(
            _run_ws,
            request,
            lambda ws: ws.delete_workspace_file(principal, file_id),
        )
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tệp workspace '{file_id}'.")
    return {"ok": True, "deleted": True, "file_id": file_id}


@router.post("/accounts/{account_id}/workspace/auto-link-sales")
async def api_auto_link_sales_workspace_files(
    request: Request,
    account_id: str,
    payload: AutoLinkSalesRequest,
) -> dict[str, Any]:
    """Tự động lưu bộ hồ sơ đầu ra Sales vào thư mục `06_Bao_Gia_Hop_Dong_Nghiem_Thu`."""
    principal = _require_principal(request)
    try:
        files = await asyncio.to_thread(
            _run_ws,
            request,
            lambda ws: ws.auto_link_sales_outputs(
                principal,
                account_id,
                list(payload.local_file_paths),
                sales_session_id=payload.sales_session_id,
                engagement_id=payload.engagement_id,
            ),
        )
        return {"items": [f.model_dump() for f in files], "count": len(files)}
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.post("/accounts/{account_id}/workspace/auto-link-delivery")
async def api_auto_link_delivery_workspace_files(
    request: Request,
    account_id: str,
    payload: AutoLinkDeliveryRequest,
) -> dict[str, Any]:
    """Tự động lưu sản phẩm HITL #2/#3 Delivery vào thư mục `01_Tu_Van_Xay_Dung_He_Thong`."""
    principal = _require_principal(request)
    try:
        files = await asyncio.to_thread(
            _run_ws,
            request,
            lambda ws: ws.auto_link_delivery_outputs(
                principal,
                account_id,
                list(payload.local_file_paths),
                delivery_task_id=payload.delivery_task_id,
                hitl_stage=payload.hitl_stage,
                engagement_id=payload.engagement_id,
            ),
        )
        return {"items": [f.model_dump() for f in files], "count": len(files)}
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


# ---------------------------------------------------------------------------
# Unified Account 360, BI Analytics & Admin SSOT Backfill
# ---------------------------------------------------------------------------


@router.get("/accounts/{account_id}/unified-360")
async def api_get_unified_account_360(request: Request, account_id: str) -> dict[str, Any]:
    """Lấy góc nhìn 360° hợp nhất (CRM + Sales + Delivery HITL + Trí nhớ dài hạn + Workspace)."""
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(
            lambda: get_unified_account_360(_resolve_crm_db(request), principal, account_id)
        )
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.get("/analytics/overview")
async def api_get_crm_analytics_overview(
    request: Request,
    year: str = Query(""),
    owner_id: str = Query(""),
) -> dict[str, Any]:
    """Thống kê BI điều hành theo phân quyền RBAC (doanh thu tháng, thế mạnh ISO, HITL, phễu)."""
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(
            lambda: CrmAnalyticsService(_resolve_crm_db(request)).get_executive_overview(
                principal, year=year, owner_filter=owner_id
            )
        )
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.get("/analytics/export")
async def api_export_crm_analytics_dataset(
    request: Request,
    dataset: str = Query("accounts_360"),
    fmt: str = Query("csv"),
) -> Response:
    """Xuất dữ liệu BI & Marketing (CSV UTF-8-BOM cho Excel hoặc JSON) theo phân quyền RBAC."""
    principal = _require_principal(request)
    try:
        payload_bytes, content_type, raw_filename = await asyncio.to_thread(
            lambda: CrmAnalyticsService(_resolve_crm_db(request)).export_analytics_dataset(
                principal, dataset=dataset, fmt=fmt
            )
        )
        safe_filename = sanitize_workspace_filename(raw_filename).replace('"', "").replace("'", "")
        return Response(
            content=payload_bytes,
            media_type=content_type,
            headers={"Content-Disposition": f'attachment; filename="{safe_filename}"'},
        )
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.get("/analytics/sql-views")
async def api_list_crm_analytics_sql_views(request: Request) -> dict[str, Any]:
    """Liệt kê danh mục 5 SQL Views BI sẵn sàng truy vấn."""
    principal = _require_principal(request)
    try:
        views = await asyncio.to_thread(
            lambda: CrmAnalyticsService(_resolve_crm_db(request)).list_sql_views_catalog(principal)
        )
        return {"items": views, "count": len(views)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.post("/sync/backfill")
async def api_run_ssot_backfill(
    request: Request,
    payload: SsotBackfillRequest | None = Body(default=None),
) -> dict[str, Any]:
    """Chạy đồng bộ SSOT Backfill Sales/Delivery/Memory/ISOCERT vào CRM 360 (chỉ Admin)."""
    principal = _require_principal(request)
    if not principal.is_admin:
        raise HTTPException(
            status_code=403,
            detail="Chỉ Quản trị viên (Admin) mới được phép chạy đồng bộ SSOT Backfill.",
        )
    opts = payload if payload is not None else SsotBackfillRequest()
    try:
        return await asyncio.to_thread(
            lambda: run_full_ssot_backfill(
                _resolve_crm_db(request),
                dry_run=opts.dry_run,
                provision_local_folders=opts.provision_local_folders,
                seed_pricing=opts.seed_pricing,
            )
        )
    except Exception as exc:
        raise _handle_exc(exc) from exc
