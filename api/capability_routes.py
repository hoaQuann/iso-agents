"""FastAPI router for Multi-Org Capability Registry & Fast FTS5 Search (`/api/v1/capabilities/*`).

Tất cả lời gọi DB/service chạy qua `asyncio.to_thread(...)` (`0 async_blocking_io`).
Phân quyền Granular RBAC fail-closed tại cả middleware lẫn service layer.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Callable, TypeVar
from weakref import WeakSet

from fastapi import APIRouter, HTTPException, Query, Request

from src.core.user_auth import AuthPrincipal
from src.crm.capability_service import (
    CapabilityCertificateCreate,
    CapabilityCertificateDriveLinkUpdate,
    CapabilityCertificateUpdate,
    CapabilityRegistryService,
    CapabilitySearchQuery,
    ProviderOrgCreate,
    ProviderOrgUpdate,
    ensure_registry_ready,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.persistent_store import get_web_memory_store

logger = logging.getLogger("iso_agent.capability_routes")
router = APIRouter(prefix="/api/v1/capabilities", tags=["Capability Registry"])

_T = TypeVar("_T")
_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: WeakSet[DualDatabaseAdapter] = WeakSet()
_NOT_FOUND_MARKERS: tuple[str, ...] = (
    "không tìm thấy",
    "not found",
    "chưa có chứng chỉ",
    "chưa có tổ chức",
)


def get_capability_db() -> DualDatabaseAdapter:
    """Trả về adapter CSDL dùng chung (dễ dàng monkeypatch hoặc override trong TestClient)."""
    return get_web_memory_store().db


def _ensure_registry_once(db: DualDatabaseAdapter) -> None:
    if type(db) is not DualDatabaseAdapter:
        return
    with _INIT_LOCK:
        if db in _INITIALIZED_DBS:
            return
        ensure_registry_ready(db)
        _INITIALIZED_DBS.add(db)


def get_capability_service(db: DualDatabaseAdapter | None = None) -> CapabilityRegistryService:
    """Khởi tạo CapabilityRegistryService gắn với DualDatabaseAdapter."""
    resolved_db = db if db is not None else get_capability_db()
    _ensure_registry_once(resolved_db)
    return CapabilityRegistryService(resolved_db)


def _resolve_service(request: Request) -> CapabilityRegistryService:
    app_obj = getattr(request, "app", None)
    overrides = getattr(app_obj, "dependency_overrides", None) or {}
    svc_override = overrides.get(get_capability_service)
    if svc_override is not None:
        return svc_override()
    db_override = overrides.get(get_capability_db)
    if db_override is not None:
        return get_capability_service(db_override())
    return get_capability_service()


def _run_service(request: Request, fn: Callable[[CapabilityRegistryService], _T]) -> _T:
    svc = _resolve_service(request)
    return fn(svc)


def _require_principal(request: Request) -> AuthPrincipal:
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, AuthPrincipal):
        raise HTTPException(status_code=401, detail="Cần đăng nhập để truy cập Capability Registry.")
    return principal


def _handle_exc(exc: Exception, *, single_resource: bool = False) -> HTTPException:
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, ValueError):
        msg_low = str(exc).lower()
        if single_resource and any(marker in msg_low for marker in _NOT_FOUND_MARKERS):
            return HTTPException(status_code=404, detail=str(exc))
        return HTTPException(status_code=400, detail=str(exc))
    logger.exception("Lỗi Capability Registry API: %s", exc)
    return HTTPException(status_code=500, detail="Lỗi nội bộ khi xử lý yêu cầu Capability Registry.")


@router.get("/groups")
async def api_list_capability_groups(request: Request) -> dict[str, Any]:
    """Liệt kê danh mục nhóm hoạt động năng lực (CN, GĐ, KĐ, TN, ĐT, HG, CNPH, TV)."""
    _require_principal(request)
    try:
        items = await asyncio.to_thread(_run_service, request, lambda svc: svc.list_capability_groups())
        return {"items": [g.model_dump() for g in items], "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.get("/organizations")
async def api_list_capability_organizations(
    request: Request,
    active_only: bool = Query(True),
) -> dict[str, Any]:
    """Liệt kê các tổ chức chứng nhận / phòng thử nghiệm / đối tác trong Registry."""
    _require_principal(request)
    try:
        items = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.list_organizations(active_only=active_only),
        )
        return {"items": [o.model_dump() for o in items], "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.get("/organizations/{org_code}")
async def api_get_capability_organization(request: Request, org_code: str) -> dict[str, Any]:
    """Xem chi tiết một tổ chức theo mã org_code hoặc org_id."""
    _require_principal(request)
    try:
        org = await asyncio.to_thread(_run_service, request, lambda svc: svc.get_organization(org_code))
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if org is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tổ chức '{org_code}'.")
    return org.model_dump()


@router.post("/organizations")
async def api_create_capability_organization(
    request: Request,
    payload: ProviderOrgCreate,
) -> dict[str, Any]:
    """Tạo mới hoặc cập nhật tổ chức năng lực (chỉ Admin)."""
    principal = _require_principal(request)
    try:
        org = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.create_or_update_organization(principal, payload),
        )
        return org.model_dump()
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.put("/organizations/{org_code}")
async def api_update_capability_organization(
    request: Request,
    org_code: str,
    payload: ProviderOrgUpdate,
) -> dict[str, Any]:
    """Cập nhật thông tin tổ chức năng lực (chỉ Admin)."""
    principal = _require_principal(request)
    try:
        org = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.update_organization(principal, org_code, payload),
        )
        return org.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.delete("/organizations/{org_code}")
async def api_delete_capability_organization(
    request: Request,
    org_code: str,
    hard_delete: bool = Query(False),
) -> dict[str, Any]:
    """Ngừng kích hoạt hoặc xóa hẳn tổ chức năng lực (chỉ Admin)."""
    principal = _require_principal(request)
    try:
        deleted = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.delete_organization(principal, org_code, hard_delete=hard_delete),
        )
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tổ chức '{org_code}'.")
    return {"ok": True, "deleted": True, "org_code": org_code, "hard_delete": hard_delete}


@router.get("/certificates")
async def api_list_capability_certificates(
    request: Request,
    org_code: str = Query(""),
    validity_status: str = Query(""),
    only_active: bool = Query(False),
) -> dict[str, Any]:
    """Liệt kê chứng chỉ / văn bản năng lực theo quyền RBAC của người dùng."""
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.list_certificates(
                principal,
                org_code=org_code,
                validity_status=validity_status,
                only_active=only_active,
            ),
        )
        return {"items": [c.model_dump() for c in items], "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.get("/certificates/expiring")
async def api_list_expiring_certificates(
    request: Request,
    within_days: int = Query(60, ge=0, le=3650),
    org_code: str = Query(""),
) -> dict[str, Any]:
    """Liệt kê các chứng chỉ năng lực sắp hết hạn trong vòng `within_days` ngày."""
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.list_expiring_certificates(principal, within_days=within_days, org_code=org_code),
        )
        return {"items": [c.model_dump() for c in items], "count": len(items), "within_days": within_days}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.get("/certificates/{cert_id}")
async def api_get_capability_certificate(request: Request, cert_id: str) -> dict[str, Any]:
    """Xem chi tiết một chứng chỉ / văn bản năng lực."""
    principal = _require_principal(request)
    try:
        cert = await asyncio.to_thread(_run_service, request, lambda svc: svc.get_certificate(principal, cert_id))
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if cert is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản năng lực '{cert_id}'.")
    return cert.model_dump()


@router.post("/certificates")
async def api_create_capability_certificate(
    request: Request,
    payload: CapabilityCertificateCreate,
) -> dict[str, Any]:
    """Tạo mới hoặc upsert chứng chỉ năng lực (Admin hoặc chuyên gia `can_use_delivery`)."""
    principal = _require_principal(request)
    try:
        cert = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.upsert_certificate(principal, payload),
        )
        return cert.model_dump()
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.put("/certificates/{cert_id}")
async def api_update_capability_certificate(
    request: Request,
    cert_id: str,
    payload: CapabilityCertificateUpdate,
) -> dict[str, Any]:
    """Cập nhật chứng chỉ năng lực theo `cert_id` (Admin hoặc chuyên gia `can_use_delivery`)."""
    principal = _require_principal(request)
    try:
        cert = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.update_certificate(principal, cert_id, payload),
        )
        return cert.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.delete("/certificates/{cert_id}")
async def api_delete_capability_certificate(request: Request, cert_id: str) -> dict[str, Any]:
    """Xóa chứng chỉ năng lực theo `cert_id` (Admin hoặc chuyên gia `can_use_delivery`)."""
    principal = _require_principal(request)
    try:
        deleted = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.delete_certificate(principal, cert_id),
        )
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản năng lực '{cert_id}'.")
    return {"ok": True, "deleted": True, "cert_id": cert_id}


@router.get("/certificates/{cert_id}/drive-link")
async def api_get_certificate_drive_link(request: Request, cert_id: str) -> dict[str, Any]:
    """Lấy thông tin liên kết Google Drive / PDF đính kèm của chứng chỉ."""
    principal = _require_principal(request)
    try:
        cert = await asyncio.to_thread(_run_service, request, lambda svc: svc.get_certificate(principal, cert_id))
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if cert is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy văn bản năng lực '{cert_id}'.")
    return {
        "cert_id": cert.cert_id,
        "org_id": cert.org_id,
        "org_code": cert.org_code,
        "cert_number": cert.cert_number,
        "drive_file_id": cert.drive_file_id,
        "drive_web_link": cert.drive_web_link,
        "attachment_pdf_url": cert.attachment_pdf_url,
    }


@router.patch("/certificates/{cert_id}/drive-link")
@router.post("/certificates/{cert_id}/drive-link")
async def api_attach_certificate_drive_link(
    request: Request,
    cert_id: str,
    payload: CapabilityCertificateDriveLinkUpdate,
) -> dict[str, Any]:
    """Gắn hoặc cập nhật liên kết Drive / PDF đính kèm cho chứng chỉ (PATCH & POST)."""
    principal = _require_principal(request)
    try:
        cert = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.attach_drive_link(principal, cert_id, payload),
        )
        return cert.model_dump()
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc


@router.get("/search")
async def api_search_capabilities(
    request: Request,
    q: str = Query(""),
    org_code: str = Query(""),
    group_code: str = Query(""),
    subtype_code: str = Query(""),
    product: str = Query(""),
    test_parameter: str = Query(""),
    standard_code: str = Query(""),
    iaf_code: str = Query(""),
    hs_code: str = Query(""),
    only_active: bool = Query(True),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict[str, Any]:
    """Tra cứu nhanh đa chiều (FTS5 + lọc tổ chức/nhóm/tiêu chuẩn/sản phẩm/chỉ tiêu/IAF/HS)."""
    principal = _require_principal(request)
    query_obj = CapabilitySearchQuery(
        query=q,
        org_code=org_code,
        group_code=group_code,
        subtype_code=subtype_code,
        product_or_domain=product,
        test_parameter=test_parameter,
        standard_code=standard_code,
        iaf_code=iaf_code,
        hs_code=hs_code,
        only_active=only_active,
        limit=limit,
        offset=offset,
    )
    try:
        result = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.search_capabilities(principal, query_obj),
        )
        return result.model_dump()
    except Exception as exc:
        raise _handle_exc(exc) from exc
