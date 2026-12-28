"""FastAPI router for Multi-Org Pricing, Comparison & Quote Export (`/api/v1/pricing/*`).

Tất cả lời gọi DB/service chạy qua `asyncio.to_thread(...)` (`0 async_blocking_io`).
Phân quyền Granular RBAC fail-closed tại cả middleware lẫn service/route layer.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from typing import Any, Callable, Literal, TypeVar
from weakref import WeakSet

from fastapi import APIRouter, HTTPException, Query, Request

from src.core.enterprise_rbac import can_view_commercial_pricing
from src.core.user_auth import AuthPrincipal
from src.crm.capability_service import ensure_registry_ready
from src.crm.pricing_service import (
    CertificationPriceRequest,
    ConsultingPriceRequest,
    MultiOrgComparisonRequest,
    MultiOrgPricingService,
    PricingCatalogItemCreate,
    PricingLookupFilter,
    TestingPriceRequest,
    TrainingPriceRequest,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.persistent_store import get_web_memory_store

logger = logging.getLogger("iso_agent.pricing_routes")
router = APIRouter(prefix="/api/v1/pricing", tags=["Multi-Org Pricing"])

_T = TypeVar("_T")
_INIT_LOCK = threading.Lock()
_INITIALIZED_DBS: WeakSet[DualDatabaseAdapter] = WeakSet()
_NOT_FOUND_MARKERS: tuple[str, ...] = (
    "không tìm thấy",
    "not found",
    "chưa có báo giá",
    "chưa có hạng mục",
)


class PricingExportRequest(MultiOrgComparisonRequest):
    """Request payload for `/api/v1/pricing/export` with optional format override."""

    format: Literal["markdown", "json"] | None = None


def get_pricing_db() -> DualDatabaseAdapter:
    """Trả về adapter CSDL dùng chung (hỗ trợ monkeypatch và dependency_overrides)."""
    return get_web_memory_store().db


def _ensure_registry_once(db: DualDatabaseAdapter) -> None:
    if type(db) is not DualDatabaseAdapter:
        return
    with _INIT_LOCK:
        if db in _INITIALIZED_DBS:
            return
        ensure_registry_ready(db)
        _INITIALIZED_DBS.add(db)


def get_pricing_service(db: DualDatabaseAdapter | None = None) -> MultiOrgPricingService:
    """Khởi tạo MultiOrgPricingService gắn với DualDatabaseAdapter."""
    resolved_db = db if db is not None else get_pricing_db()
    _ensure_registry_once(resolved_db)
    return MultiOrgPricingService(resolved_db)


def _resolve_service(request: Request) -> MultiOrgPricingService:
    app_obj = getattr(request, "app", None)
    overrides = getattr(app_obj, "dependency_overrides", None) or {}
    svc_override = overrides.get(get_pricing_service)
    if svc_override is not None:
        return svc_override()
    db_override = overrides.get(get_pricing_db)
    if db_override is not None:
        return get_pricing_service(db_override())
    return get_pricing_service()


def _run_service(request: Request, fn: Callable[[MultiOrgPricingService], _T]) -> _T:
    svc = _resolve_service(request)
    return fn(svc)


def _require_principal(request: Request) -> AuthPrincipal:
    principal = getattr(request.state, "principal", None)
    if not isinstance(principal, AuthPrincipal):
        raise HTTPException(status_code=401, detail="Cần đăng nhập để truy cập hệ thống báo giá.")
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
    logger.exception("Lỗi Multi-Org Pricing API: %s", exc)
    return HTTPException(status_code=500, detail="Lỗi nội bộ khi xử lý yêu cầu báo giá đa tổ chức.")


def _list_quotes_checked(svc: MultiOrgPricingService, principal: AuthPrincipal, limit: int) -> list[dict[str, Any]]:
    if not can_view_commercial_pricing(principal, svc.db, resource_type="QUOTE"):
        raise PermissionError("Tài khoản không có quyền xem danh sách báo giá thương mại.")
    return svc.list_quotes(principal, limit=limit)


def _get_quote_checked(svc: MultiOrgPricingService, principal: AuthPrincipal, quote_id: str) -> dict[str, Any] | None:
    if not can_view_commercial_pricing(principal, svc.db, resource_id=quote_id, resource_type="QUOTE"):
        raise PermissionError("Tài khoản không có quyền xem thông tin báo giá thương mại.")
    return svc.get_quote(principal, quote_id)


@router.get("/catalog")
async def api_list_pricing_catalog(
    request: Request,
    activity_type: str = Query(""),
    org_codes: str = Query(""),
    service_code: str = Query(""),
    scale_tier: str = Query(""),
    q: str = Query(""),
    test_parameter: str = Query(""),
    test_method: str = Query(""),
    sample_matrix: str = Query(""),
    delivery_mode: str = Query(""),
    consulting_package: str = Query(""),
    limit: int = Query(100, ge=1, le=500),
    allow_network_fx: bool = Query(False),
) -> dict[str, Any]:
    """Tra cứu bảng giá dịch vụ đa tổ chức (ẩn giá vốn với non-Admin)."""
    principal = _require_principal(request)
    parsed_orgs = [code.strip() for code in org_codes.split(",") if code.strip()]
    filt = PricingLookupFilter(
        activity_type=activity_type,
        org_codes=parsed_orgs,
        service_code=service_code,
        scale_tier=scale_tier,
        query=q,
        test_parameter=test_parameter,
        test_method=test_method,
        sample_matrix=sample_matrix,
        delivery_mode=delivery_mode,
        consulting_package=consulting_package,
        limit=limit,
    )
    try:
        return await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.list_pricing_catalog(principal, filt, allow_network_fx=allow_network_fx),
        )
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.post("/catalog")
async def api_upsert_pricing_catalog_item(
    request: Request,
    payload: PricingCatalogItemCreate,
) -> dict[str, Any]:
    """Thêm mới hoặc cập nhật hạng mục bảng giá đa tổ chức (chỉ Admin)."""
    principal = _require_principal(request)
    try:
        record = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.upsert_catalog_item(principal, payload),
        )
        return record.model_dump()
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.delete("/catalog/{catalog_item_id}")
async def api_delete_pricing_catalog_item(request: Request, catalog_item_id: str) -> dict[str, Any]:
    """Xóa hạng mục bảng giá theo `catalog_item_id` (chỉ Admin)."""
    principal = _require_principal(request)
    try:
        deleted = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.delete_catalog_item(principal, catalog_item_id),
        )
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy hạng mục bảng giá '{catalog_item_id}'.")
    return {"ok": True, "deleted": True, "catalog_item_id": catalog_item_id}


@router.post("/calculate/testing")
async def api_calculate_testing_price(
    request: Request,
    payload: TestingPriceRequest,
    allow_network_fx: bool = Query(False),
) -> dict[str, Any]:
    """Tính giá hoạt động Thử nghiệm kèm kiểm tra chéo năng lực VILAS/Bộ ngành."""
    principal = _require_principal(request)
    try:
        res = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.calculate_testing_price(principal, payload, allow_network_fx=allow_network_fx),
        )
        return res.model_dump()
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.post("/calculate/certification")
async def api_calculate_certification_price(
    request: Request,
    payload: CertificationPriceRequest,
    allow_network_fx: bool = Query(False),
) -> dict[str, Any]:
    """Tính giá hoạt động Chứng nhận theo quy mô, dấu công nhận và giám sát 2 năm."""
    principal = _require_principal(request)
    try:
        res = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.calculate_certification_price(principal, payload, allow_network_fx=allow_network_fx),
        )
        return res.model_dump()
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.post("/calculate/training")
async def api_calculate_training_price(
    request: Request,
    payload: TrainingPriceRequest,
    allow_network_fx: bool = Query(False),
) -> dict[str, Any]:
    """Tính giá hoạt động Đào tạo (In-house / Public / Online, theo Ngày hoặc Học viên)."""
    principal = _require_principal(request)
    try:
        res = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.calculate_training_price(principal, payload, allow_network_fx=allow_network_fx),
        )
        return res.model_dump()
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.post("/calculate/consulting")
async def api_calculate_consulting_price(
    request: Request,
    payload: ConsultingPriceRequest,
    allow_network_fx: bool = Query(False),
) -> dict[str, Any]:
    """Tính giá hoạt động Tư vấn theo gói và quy mô doanh nghiệp/trang trại."""
    principal = _require_principal(request)
    try:
        res = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.calculate_consulting_price(principal, payload, allow_network_fx=allow_network_fx),
        )
        return res.model_dump()
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.post("/compare")
async def api_compare_multi_org_pricing(
    request: Request,
    payload: MultiOrgComparisonRequest,
) -> dict[str, Any]:
    """So sánh báo giá đa tổ chức (1-4 đơn vị) và tùy chọn lưu vào `multi_org_quotes`."""
    principal = _require_principal(request)
    try:
        res = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.compare_multi_org_quotes(principal, payload),
        )
        return res.model_dump()
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.get("/quotes")
async def api_list_pricing_quotes(
    request: Request,
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, Any]:
    """Liệt kê báo giá đa tổ chức theo quyền sở hữu & RBAC thương mại."""
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: _list_quotes_checked(svc, principal, limit),
        )
        return {"items": items, "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@router.get("/quotes/{quote_id}")
async def api_get_pricing_quote(request: Request, quote_id: str) -> dict[str, Any]:
    """Xem chi tiết một báo giá đa tổ chức theo `quote_id`."""
    principal = _require_principal(request)
    try:
        item = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: _get_quote_checked(svc, principal, quote_id),
        )
    except Exception as exc:
        raise _handle_exc(exc, single_resource=True) from exc
    if item is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy báo giá '{quote_id}'.")
    return item


@router.post("/export")
async def api_export_pricing_comparison(
    request: Request,
    payload: PricingExportRequest,
    output_format: Literal["markdown", "json"] = Query("markdown", alias="format"),
) -> dict[str, Any]:
    """Xuất bảng so sánh báo giá đa tổ chức dạng Markdown và/hoặc JSON (fail-closed RBAC)."""
    principal = _require_principal(request)
    effective_format: Literal["markdown", "json"] = payload.format or output_format
    compare_req = MultiOrgComparisonRequest.model_validate(payload.model_dump(exclude={"format"}))
    try:
        comparison = await asyncio.to_thread(
            _run_service,
            request,
            lambda svc: svc.compare_multi_org_quotes(principal, compare_req),
        )
    except Exception as exc:
        raise _handle_exc(exc) from exc

    response_payload: dict[str, Any] = {
        "format": effective_format,
        "comparison": comparison.model_dump(),
    }
    if effective_format == "markdown":
        response_payload["markdown"] = MultiOrgPricingService.export_comparison_markdown(comparison)
    return response_payload
