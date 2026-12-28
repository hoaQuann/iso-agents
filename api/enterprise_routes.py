"""FastAPI router for Enterprise ISO CRM 4-Pillar APIs (`/api/v1/enterprise/*`).

Tất cả lời gọi DB/Excel/service chạy qua `asyncio.to_thread(...)` (`0 async_blocking_io`).
Phân quyền Granular RBAC fail-closed tại cả middleware lẫn service layer.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
import tempfile
from typing import Any

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field

from src.core.enterprise_rbac import grant_resource_access, revoke_resource_access
from src.core.user_auth import AuthPrincipal
from src.enterprise import (
    create_engagement_with_folders,
    create_multi_org_quote,
    create_or_update_customer,
    get_engagement_folder_tree,
    get_quote_for_principal,
    import_issq_workbook_from_path,
    link_engagement_artifact,
    list_and_compare_pricing,
    list_customers_for_principal,
    list_engagements_for_principal,
    list_provider_organizations,
    list_quotes_for_principal,
    search_capabilities_for_principal,
    search_knowledge_hub,
    sync_drive_registry_to_catalog,
    upsert_knowledge_doc,
    upsert_pricing_item,
    upsert_provider_organization,
)
from src.knowledge.db_adapter import DualDatabaseAdapter

logger = logging.getLogger("iso_agent.enterprise_routes")
enterprise_router = APIRouter(prefix="/api/v1/enterprise", tags=["enterprise-crm"])

_MAX_XLSX_UPLOAD_BYTES = 25 * 1024 * 1024


def _get_db() -> DualDatabaseAdapter:
    return DualDatabaseAdapter()


def _require_principal(request: Request) -> AuthPrincipal:
    p = getattr(request.state, "principal", None)
    if not isinstance(p, AuthPrincipal):
        raise HTTPException(status_code=401, detail="Cần đăng nhập để sử dụng Enterprise ISO CRM.")
    return p


def _handle_exc(exc: Exception) -> HTTPException:
    if isinstance(exc, PermissionError):
        return HTTPException(status_code=403, detail=str(exc))
    if isinstance(exc, ValueError):
        return HTTPException(status_code=400, detail=str(exc))
    logger.exception("Lỗi Enterprise API: %s", exc)
    return HTTPException(status_code=500, detail="Lỗi nội bộ khi xử lý yêu cầu Enterprise CRM.")


class CustomerPayload(BaseModel):
    customer_code: str
    short_name: str
    company_name: str
    tax_code: str = ""
    industry_sector_code: str = ""
    sales_company_key: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class EngagementPayload(BaseModel):
    customer_id: str
    engagement_code: str
    service_type: str
    activity_group: str = "CONSULTING"
    standards: list[str] = Field(default_factory=list)
    sales_session_id: str = ""
    delivery_task_id: str = ""
    hitl_stage: str = "NONE"
    lifecycle_status: str = "LEAD"
    assigned_expert_id: str = ""
    create_local_dirs: bool = False
    sync_drive: bool = False


class ArtifactLinkPayload(BaseModel):
    subfolder_role: str
    file_name: str
    source_table: str = ""
    source_record_id: str = ""
    mime_type: str = ""
    drive_file_id: str = ""
    drive_web_link: str = ""
    local_file_path: str = ""
    content_sha256: str = ""
    sync_status: str = "PENDING"


class KnowledgeDocPayload(BaseModel):
    doc_id: str = ""
    doc_code: str = ""
    title: str
    category: str = "STANDARD"
    rag_bucket: str = ""
    tags: list[str] = Field(default_factory=list)
    summary_vi: str = ""
    drive_file_id: str = ""
    drive_web_link: str = ""
    source_file_path: str = ""
    issuer_org: str = ""
    effective_date: str = ""
    expiry_date: str = ""
    validity_status: str = "ACTIVE"
    publish_status: str = "PUBLISHED"
    visibility_scope: str = "GENERAL"
    required_permission: str = ""


class ProviderOrgPayload(BaseModel):
    org_code: str
    org_name: str
    org_type: str = "PARTNER"
    is_priority: bool = False
    priority_rank: int = 100
    tax_code: str = ""
    website_url: str = ""
    drive_folder_id: str = ""
    is_active: bool = True


class PricingItemPayload(BaseModel):
    org_code_or_id: str
    activity_group: str
    service_code: str
    service_name_vi: str
    scale_tier: str = "ALL"
    unit_label: str = "Gói"
    base_currency: str = "VND"
    cost_price: float = 0.0
    sell_price: float = 0.0
    annual_surveillance_cost: float = 0.0
    annual_surveillance_sell: float = 0.0
    iaf_fee_vnd: float = 0.0
    vat_rate_percent: float = 5.0
    max_discount_pct: float = 10.0
    lead_time_days: int = 0
    effective_from: str = ""
    effective_to: str = ""
    is_active: bool = True
    notes_vi: str = ""


class MultiOrgQuotePayload(BaseModel):
    title_vi: str
    items: list[dict[str, Any]]
    customer_id: str = ""
    engagement_id: str = ""
    sales_session_id: str = ""
    display_currency: str = "VND"
    requested_discount_pct: float = 0.0
    vat_rate_percent: float = 5.0
    allow_pending_approval: bool = False


class RbacGrantPayload(BaseModel):
    user_id: str
    resource_type: str
    resource_id: str = "*"
    can_read: bool = False
    can_write: bool = False
    can_view_cost_price: bool = False
    max_discount_pct_override: float | None = None
    reason: str = ""
    expires_at: str = ""
    is_active: bool = True


@enterprise_router.get("/crm/customers")
async def api_list_customers(request: Request, limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(list_customers_for_principal, _get_db(), principal, limit=limit)
        return {"items": items, "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.post("/crm/customers")
async def api_upsert_customer(request: Request, payload: CustomerPayload) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(create_or_update_customer, _get_db(), principal, **payload.model_dump())
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.get("/crm/engagements")
async def api_list_engagements(
    request: Request,
    customer_id: str = Query(""),
    limit: int = Query(100, ge=1, le=500),
) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(
            list_engagements_for_principal, _get_db(), principal, customer_id=customer_id, limit=limit
        )
        return {"items": items, "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.post("/crm/engagements")
async def api_create_engagement(request: Request, payload: EngagementPayload) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(create_engagement_with_folders, _get_db(), principal, **payload.model_dump())
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.get("/crm/engagements/{engagement_id}/folders")
async def api_get_engagement_folders(request: Request, engagement_id: str) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(get_engagement_folder_tree, _get_db(), principal, engagement_id)
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.post("/crm/engagements/{engagement_id}/artifacts")
async def api_link_engagement_artifact(
    request: Request, engagement_id: str, payload: ArtifactLinkPayload
) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(
            link_engagement_artifact, _get_db(), principal, engagement_id=engagement_id, **payload.model_dump()
        )
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.get("/knowledge/search")
async def api_search_knowledge_hub(
    request: Request,
    q: str = Query("", min_length=0),
    category: str = Query(""),
    limit: int = Query(10, ge=1, le=50),
) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(search_knowledge_hub, _get_db(), principal, q, category=category, limit=limit)
        return {"items": items, "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.post("/knowledge/documents")
async def api_upsert_knowledge_doc(request: Request, payload: KnowledgeDocPayload) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(upsert_knowledge_doc, _get_db(), principal, **payload.model_dump())
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.post("/knowledge/sync-drive-catalog")
async def api_sync_drive_catalog(request: Request) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(sync_drive_registry_to_catalog, _get_db(), principal)
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.get("/capabilities/organizations")
async def api_list_provider_orgs(request: Request, active_only: bool = Query(True)) -> dict[str, Any]:
    _require_principal(request)
    try:
        items = await asyncio.to_thread(list_provider_organizations, _get_db(), active_only=active_only)
        return {"items": items, "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.post("/capabilities/organizations")
async def api_upsert_provider_org(request: Request, payload: ProviderOrgPayload) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(upsert_provider_organization, _get_db(), principal, **payload.model_dump())
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.get("/capabilities/search")
async def api_search_capabilities(
    request: Request,
    q: str = Query(""),
    org_code: str = Query(""),
    subtype_code: str = Query(""),
    include_expired: bool = Query(False),
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(
            search_capabilities_for_principal,
            _get_db(),
            principal,
            q,
            org_code=org_code,
            subtype_code=subtype_code,
            include_expired=include_expired,
            limit=limit,
        )
        return {"items": items, "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


def _import_xlsx_bytes_with_cleanup(
    data: bytes,
    *,
    org_code: str,
    principal: AuthPrincipal,
    dry_run: bool,
) -> dict[str, Any]:
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tf:
            tf.write(data)
            tmp_path = Path(tf.name)
        return import_issq_workbook_from_path(_get_db(), tmp_path, org_code=org_code, principal=principal, dry_run=dry_run)
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


@enterprise_router.post("/capabilities/import-issq")
async def api_import_issq_xlsx(
    request: Request,
    file: UploadFile = File(...),
    org_code: str = Form("ISSQ"),
    dry_run: bool = Form(False),
) -> dict[str, Any]:
    principal = _require_principal(request)
    fname = str(file.filename or "").lower()
    if not fname.endswith(".xlsx"):
        raise HTTPException(status_code=400, detail="Chỉ hỗ trợ tệp bảng tính định dạng .xlsx.")
    data = await file.read()
    if len(data) > _MAX_XLSX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="Tệp Excel vượt giới hạn 25 MB.")
    try:
        return await asyncio.to_thread(
            _import_xlsx_bytes_with_cleanup, data, org_code=org_code, principal=principal, dry_run=dry_run
        )
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.get("/pricing/compare")
async def api_compare_pricing(
    request: Request,
    activity_group: str = Query(""),
    service_code: str = Query(""),
    org_codes: str = Query(""),
    scale_tier: str = Query(""),
    q: str = Query(""),
    limit: int = Query(100, ge=1, le=300),
) -> dict[str, Any]:
    principal = _require_principal(request)
    orgs = [o.strip() for o in org_codes.split(",") if o.strip()] if org_codes else None
    try:
        return await asyncio.to_thread(
            list_and_compare_pricing,
            _get_db(),
            principal,
            activity_group=activity_group,
            service_code=service_code,
            org_codes=orgs,
            scale_tier=scale_tier,
            query=q,
            limit=limit,
            allow_network_fx=False,
        )
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.post("/pricing/items")
async def api_upsert_pricing_item(request: Request, payload: PricingItemPayload) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(upsert_pricing_item, _get_db(), principal, **payload.model_dump())
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.get("/quotes")
async def api_list_quotes(request: Request, limit: int = Query(50, ge=1, le=200)) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(list_quotes_for_principal, _get_db(), principal, limit=limit)
        return {"items": items, "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.post("/quotes")
async def api_create_quote(request: Request, payload: MultiOrgQuotePayload) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(
            create_multi_org_quote, _get_db(), principal, allow_network_fx=False, **payload.model_dump()
        )
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.get("/quotes/{quote_id}")
async def api_get_quote(request: Request, quote_id: str) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        item = await asyncio.to_thread(get_quote_for_principal, _get_db(), principal, quote_id)
    except Exception as exc:
        raise _handle_exc(exc) from exc
    if item is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy báo giá '{quote_id}'.")
    return item


def _list_all_grants_admin(db: DualDatabaseAdapter, principal: AuthPrincipal) -> list[dict[str, Any]]:
    if not principal.is_admin:
        raise PermissionError("Chỉ Admin mới có quyền xem danh sách rbac_resource_grants.")
    rows = db.fetchall(
        """
        SELECT grant_id, user_id, resource_type, resource_id, can_read, can_write,
               can_view_cost_price, max_discount_pct_override, granted_by, reason,
               expires_at, is_active, created_at, updated_at
        FROM rbac_resource_grants ORDER BY updated_at DESC LIMIT 200
        """
    )
    return [
        {
            "grant_id": str(r[0]), "user_id": str(r[1]), "resource_type": str(r[2]),
            "resource_id": str(r[3]), "can_read": bool(r[4]), "can_write": bool(r[5]),
            "can_view_cost_price": bool(r[6]),
            "max_discount_pct_override": float(r[7]) if r[7] is not None else None,
            "granted_by": str(r[8]), "reason": str(r[9]), "expires_at": str(r[10]),
            "is_active": bool(r[11]), "created_at": str(r[12]), "updated_at": str(r[13]),
        }
        for r in rows
    ]


@enterprise_router.get("/rbac/grants")
async def api_list_rbac_grants(request: Request) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        items = await asyncio.to_thread(_list_all_grants_admin, _get_db(), principal)
        return {"items": items, "count": len(items)}
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.post("/rbac/grants")
async def api_upsert_rbac_grant(request: Request, payload: RbacGrantPayload) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        return await asyncio.to_thread(grant_resource_access, _get_db(), principal, **payload.model_dump())
    except Exception as exc:
        raise _handle_exc(exc) from exc


@enterprise_router.delete("/rbac/grants")
async def api_revoke_rbac_grant(
    request: Request,
    user_id: str = Query(...),
    resource_type: str = Query(...),
    resource_id: str = Query("*"),
) -> dict[str, Any]:
    principal = _require_principal(request)
    try:
        revoked = await asyncio.to_thread(
            revoke_resource_access,
            _get_db(),
            principal,
            user_id=user_id,
            resource_type=resource_type,
            resource_id=resource_id,
        )
        return {"ok": True, "revoked": revoked}
    except Exception as exc:
        raise _handle_exc(exc) from exc
