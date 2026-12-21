"""FastAPI router for the integrated ISO Sales Multi-Agent domain (RBAC-enforced).

Mounted via `app.include_router(sales_router)` in `api/main.py` so `api/main.py`
stays thin and `SK-20` route counters remain clean.
"""

from __future__ import annotations

import asyncio
import hmac
import json
import logging
from pathlib import Path
import unicodedata
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
import yaml

from src.core.settings import PROJECT_ROOT, get_settings
from src.core.user_auth import (
    ADMIN_PRINCIPAL,
    AuthPrincipal,
    assert_permission,
    normalize_permissions_for_role,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.delivery_handoff import handoff_sales_session_to_delivery
from src.sales.golden_evals import run_sales_golden_eval_suite
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.pricing_calculator import SALES_KB_DIR, clear_pricing_cache, load_pricing_catalog
from src.sales.repository import SalesRepository
from src.sales.schemas import (
    AuditSiteRecord,
    CustomerIntakeInput,
    FinalizeProposalRequest,
    SessionPricingConfig,
)

logger = logging.getLogger("iso_agent.sales_routes")
sales_router = APIRouter(prefix="/api/v1", tags=["sales"])

_MEDIA_TYPES: dict[str, str] = {
    ".md": "text/markdown; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ".pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".json": "application/json; charset=utf-8",
    ".zip": "application/zip",
}

_MAX_DKKD_BYTES = 10 * 1024 * 1024


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


def _get_orchestrator() -> SalesAdvisorOrchestrator:
    return SalesAdvisorOrchestrator(db=DualDatabaseAdapter(), allow_network_fx=False)


def _get_principal(request: Request) -> AuthPrincipal:
    p = getattr(request.state, "principal", None)
    return p if isinstance(p, AuthPrincipal) else ADMIN_PRINCIPAL


def _require_sales_perm(request: Request, perm: str = "can_use_sales") -> AuthPrincipal:
    principal = _get_principal(request)
    try:
        assert_permission(principal, perm)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return principal


def _require_admin(request: Request) -> AuthPrincipal:
    principal = _get_principal(request)
    if not principal.is_admin:
        raise HTTPException(status_code=403, detail="Chỉ Quản trị viên (Admin) mới được phép truy cập chức năng này.")
    return principal


def _load_session_or_http(repo: SalesRepository, principal: AuthPrincipal, session_id: str) -> dict[str, Any]:
    try:
        sess = repo.get_session(principal, session_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if sess is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy phiên Sales '{session_id}'.")
    return sess


def _parse_bool(raw: Any, default: bool = False) -> bool:
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    return str(raw).strip().lower() in ("1", "true", "yes", "on", "co", "có")


def _parse_list_field(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [_nfc(x) for x in raw if _nfc(x)]
    txt = str(raw).strip()
    if not txt:
        return []
    if txt.startswith("["):
        try:
            loaded = json.loads(txt)
            if isinstance(loaded, list):
                return [_nfc(x) for x in loaded if _nfc(x)]
        except Exception as exc:
            logger.debug("Fallback CSV split for list field: %s", exc)
    return [_nfc(tok) for tok in txt.split(",") if _nfc(tok)]


def _parse_sites_field(raw: Any) -> list[AuditSiteRecord]:
    if not raw:
        return []
    items = raw
    if isinstance(raw, str):
        try:
            items = json.loads(raw)
        except Exception as exc:
            logger.debug("Bỏ qua additional_audit_sites không hợp lệ: %s", exc)
            return []
    if not isinstance(items, list):
        return []
    sites: list[AuditSiteRecord] = []
    for item in items:
        if isinstance(item, dict) and str(item.get("address") or "").strip():
            sites.append(AuditSiteRecord(**item))
    return sites


def _opt_int(val: Any) -> int | None:
    s = str(val or "").strip()
    return int(s) if s else None


def _opt_float(val: Any) -> float | None:
    s = str(val or "").strip()
    return float(s) if s else None


def _resolve_currency_mode(raw: Any) -> Literal["VND", "USD", "BOTH"]:
    mode = str(raw or "VND").upper()
    if mode == "USD":
        return "USD"
    if mode == "BOTH":
        return "BOTH"
    return "VND"


def _build_intake_and_pricing(data: dict[str, Any]) -> tuple[CustomerIntakeInput, SessionPricingConfig]:
    scope = data.get("business_scope") or data.get("business_description")
    emp = data.get("employee_count") or data.get("estimated_total_employees") or 15
    trainees = data.get("awareness_cert_trainees") or data.get("trainee_count") or 0
    stds = data.get("requested_standards") or data.get("selected_standards")
    intake = CustomerIntakeInput(
        company_name=_nfc(data.get("company_name")) or None,
        tax_code=_nfc(data.get("tax_code")) or None,
        legal_entity_type=_nfc(data.get("legal_entity_type")) or None,
        headquarters_address=_nfc(data.get("headquarters_address")) or None,
        hq_is_audit_site=_parse_bool(data.get("hq_is_audit_site"), True),
        factory_address=_nfc(data.get("factory_address")) or None,
        factory_is_audit_site=_parse_bool(data.get("factory_is_audit_site"), True),
        factory_has_legal_proof=_parse_bool(data.get("factory_has_legal_proof"), True),
        factory_legal_proof_note=_nfc(data.get("factory_legal_proof_note")),
        additional_audit_sites=_parse_sites_field(data.get("additional_audit_sites")),
        business_scope=_nfc(scope) or None,
        official_employees=_opt_int(data.get("official_employees")),
        contract_employees=_opt_int(data.get("contract_employees")),
        estimated_total_employees=int(emp),
        department_count=int(data.get("department_count") or 3),
        department_details=_nfc(data.get("department_details")) or None,
        farming_area_ha=_opt_float(data.get("farming_area_ha")),
        awareness_cert_trainees=int(trainees),
        internal_audit_cert_trainees=int(data.get("internal_audit_cert_trainees") or 0),
        requested_standards=_parse_list_field(stds),
        include_iaf_mark=_parse_bool(data.get("include_iaf_mark", data.get("include_iaf")), False),
        include_layout_consulting=_parse_bool(data.get("include_layout_consulting", data.get("need_layout")), False),
        layout_facility_count=max(1, int(data.get("layout_facility_count") or 1)),
        raw_sales_message=_nfc(data.get("raw_sales_message")) or None,
    )
    pricing_cfg = SessionPricingConfig(
        discount_pct=max(0.0, min(50.0, float(data.get("discount_pct") or 0.0))),
        currency_mode=_resolve_currency_mode(data.get("currency_mode")),
        include_vat=_parse_bool(data.get("include_vat"), True),
    )
    return intake, pricing_cfg


async def _parse_intake_request(request: Request) -> tuple[dict[str, Any], bytes | None]:
    ct = str(request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in ct:
        form = await request.form()
        payload = {k: v for k, v in form.items() if k != "dkkd_file"}
        upload = form.get("dkkd_file")
        img_bytes: bytes | None = None
        if upload is not None and hasattr(upload, "read"):
            raw = await upload.read(_MAX_DKKD_BYTES + 1)
            if len(raw) > _MAX_DKKD_BYTES:
                raise HTTPException(status_code=413, detail="Ảnh ĐKKD vượt quá giới hạn 10 MB.")
            img_bytes = raw if raw else None
        return payload, img_bytes
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"JSON đầu vào không hợp lệ: {exc}") from exc
    return (body if isinstance(body, dict) else {}), None


class ScanCodesRequest(BaseModel):
    business_description: str = Field(..., min_length=2, max_length=2000)
    product_names: list[str] = Field(default_factory=list)


class SalesChatStreamRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)


class DiscountReviewRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=1000)


class PricingCatalogUpdateRequest(BaseModel):
    catalog: dict[str, Any]
    reason: str = Field(default="Cập nhật bảng giá bởi Admin", max_length=500)


class LeadWebhookRequest(BaseModel):
    company_name: str = Field(..., min_length=2, max_length=240)
    tax_code: str = ""
    business_description: str = ""
    employee_count: int = 20
    department_count: int = 3
    requested_standards: list[str] = Field(default_factory=list)
    contact_note: str = ""


def _sse_event(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _effective_intake_principal(principal: AuthPrincipal, requested_owner_id: str) -> AuthPrincipal:
    """Only Admin may attribute a session to another owner; Members are ALWAYS pinned to self."""
    if not principal.is_admin or not requested_owner_id.strip():
        return principal
    target = requested_owner_id.strip()
    return AuthPrincipal(
        user_id=principal.user_id,
        username=principal.username,
        display_name=principal.display_name,
        role="admin",
        telegram_user_id=principal.telegram_user_id,
        owner_keys=principal.owner_keys | {target},
        primary_owner_id=target,
        permissions=principal.permissions,
    )


def _nfc_walk(obj: Any) -> Any:
    if isinstance(obj, str):
        return unicodedata.normalize("NFC", obj)
    if isinstance(obj, list):
        return [_nfc_walk(x) for x in obj]
    if isinstance(obj, dict):
        return {_nfc_walk(k): _nfc_walk(v) for k, v in obj.items()}
    return obj


@sales_router.post("/sales/intake")
async def sales_intake(request: Request) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    data, dkkd_bytes = await _parse_intake_request(request)
    try:
        intake, pricing_cfg = _build_intake_and_pricing(data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    eff_principal = _effective_intake_principal(principal, str(data.get("owner_id") or ""))
    orch = _get_orchestrator()
    try:
        res = await asyncio.to_thread(
            orch.create_and_analyze_session,
            eff_principal,
            intake,
            pricing_cfg=pricing_cfg,
            auto_build_demo=True,
            dkkd_image_bytes=dkkd_bytes,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "session": res.model_dump()}


@sales_router.post("/sales/scan-codes")
async def sales_scan_codes(req: ScanCodesRequest, request: Request) -> dict[str, Any]:
    _require_sales_perm(request, "can_use_sales")
    scope = _nfc(" ".join([req.business_description, *req.product_names]))
    orch = _get_orchestrator()
    result = await asyncio.to_thread(orch.analyze_product_codes, scope)
    return {"ok": True, "result": result.model_dump()}


@sales_router.get("/sales/sessions")
async def sales_list_sessions(
    request: Request,
    limit: int = 50,
    owner_id: str | None = None,
    stage: str | None = None,
) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    filter_owner = (owner_id or "").strip() if principal.is_admin else ""
    rows = await asyncio.to_thread(
        orch.repo.list_sessions,
        principal,
        limit=max(1, min(200, int(limit or 50))),
        filter_owner_id=filter_owner,
    )
    if stage and stage.strip():
        want = stage.strip().upper()
        rows = [r for r in rows if str(r.get("lifecycle_status") or "").upper() == want]
    return {"ok": True, "count": len(rows), "sessions": rows}


@sales_router.get("/sales/sessions/{session_id}")
async def sales_get_session(session_id: str, request: Request) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    sess = await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)
    approvals = await asyncio.to_thread(orch.repo.list_discount_approvals, principal, status="", limit=50)
    sess_approvals = [a for a in approvals if a["session_id"] == session_id]
    return {"ok": True, "session": sess, "discount_approvals": sess_approvals}


@sales_router.get("/sales/companies")
async def sales_list_companies(request: Request, limit: int = 100) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    rows = await asyncio.to_thread(orch.repo.list_companies, principal, limit=max(1, min(200, int(limit or 100))))
    return {"ok": True, "count": len(rows), "companies": rows}


@sales_router.post("/sales/sessions/{session_id}/chat/stream")
async def sales_chat_stream(session_id: str, req: SalesChatStreamRequest, request: Request) -> StreamingResponse:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)

    async def _gen():
        yield _sse_event("status", {"message": "Đang phân tích yêu cầu tinh chỉnh báo giá/lộ trình..."})
        try:
            reply = await asyncio.to_thread(orch.refine_session_chat, principal, session_id, req.message)
        except PermissionError as exc:
            yield _sse_event("error", {"detail": str(exc)})
            yield _sse_event("done", {"ok": False})
            return
        except Exception as exc:
            yield _sse_event("error", {"detail": str(exc)})
            yield _sse_event("done", {"ok": False})
            return
        yield _sse_event("result", reply if isinstance(reply, dict) else {"reply": str(reply)})
        yield _sse_event("done", {"ok": True})

    return StreamingResponse(
        _gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@sales_router.post("/sales/sessions/{session_id}/finalize")
async def sales_finalize_session(
    session_id: str,
    req: FinalizeProposalRequest,
    request: Request,
) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    _require_sales_perm(request, "can_export_sales_files")
    orch = _get_orchestrator()
    await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)
    try:
        res = await asyncio.to_thread(orch.finalize_session, principal, session_id, req)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "session": res.model_dump()}


@sales_router.get("/sales/sessions/{session_id}/files/{file_key}")
async def sales_download_file(session_id: str, file_key: str, request: Request) -> FileResponse:
    principal = _require_sales_perm(request, "can_use_sales")
    _require_sales_perm(request, "can_export_sales_files")
    orch = _get_orchestrator()
    sess = await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)
    exported = (sess.get("payload") or {}).get("exported_files") or {}
    raw_path = str(exported.get(file_key) or "").strip()
    if not raw_path:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tệp '{file_key}' trong phiên '{session_id}'.")
    base_dir = (orch.output_root / session_id).resolve()
    target = Path(raw_path).resolve()
    if not target.is_relative_to(base_dir) or not target.is_file():
        raise HTTPException(status_code=403, detail="Đường dẫn tệp xuất không hợp lệ hoặc đã bị xóa.")
    media = _MEDIA_TYPES.get(target.suffix.lower(), "application/octet-stream")
    return FileResponse(path=str(target), filename=target.name, media_type=media)


@sales_router.post("/sales/sessions/{session_id}/handoff")
async def sales_handoff(session_id: str, request: Request) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    _require_sales_perm(request, "can_handoff_to_delivery")
    orch = _get_orchestrator()
    await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)
    try:
        res = await asyncio.to_thread(
            handoff_sales_session_to_delivery,
            principal,
            session_id,
            sales_repo=orch.repo,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return res.model_dump()


@sales_router.get("/sales/discount-approvals")
async def sales_list_discount_approvals(request: Request, status: str = "") -> dict[str, Any]:
    principal = _require_admin(request)
    orch = _get_orchestrator()
    rows = await asyncio.to_thread(orch.repo.list_discount_approvals, principal, status=status, limit=100)
    return {"ok": True, "count": len(rows), "approvals": rows}


@sales_router.post("/sales/discount-approvals/{approval_id}/review")
async def sales_review_discount_approval(
    approval_id: str,
    req: DiscountReviewRequest,
    request: Request,
) -> dict[str, Any]:
    principal = _require_admin(request)
    orch = _get_orchestrator()
    reviewed = await asyncio.to_thread(
        orch.repo.review_discount_approval,
        principal,
        approval_id,
        decision=req.decision,
        review_note=req.note,
    )
    if reviewed is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy yêu cầu duyệt chiết khấu '{approval_id}'.")
    if req.decision == "approved":
        sess = await asyncio.to_thread(orch.repo.get_session, principal, reviewed["session_id"])
        if sess is not None:
            payload = dict(sess.get("payload") or {})
            payload["lifecycle_status"] = "DRAFT_DEMO"
            await asyncio.to_thread(
                orch.repo.upsert_session,
                principal,
                session_id=sess["session_id"],
                company_key=sess["company_key"],
                company_name=sess["company_name"],
                lifecycle_status="DRAFT_DEMO",
                discount_pct=sess["discount_pct"],
                total_vnd=sess["total_vnd"],
                linked_delivery_task_id=sess["linked_delivery_task_id"],
                payload=payload,
                milestones=sess["milestones"],
            )
    return {"ok": True, "approval": reviewed}


@sales_router.get("/sales/pricing-catalog")
async def sales_get_pricing_catalog(request: Request) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_view_pricing_catalog")
    catalog = await asyncio.to_thread(load_pricing_catalog)
    audit_rows: list[dict[str, Any]] = []
    if principal.is_admin:
        orch = _get_orchestrator()
        rows = await asyncio.to_thread(
            orch.repo.db.fetchall,
            "SELECT audit_id, updated_by, reason, created_at FROM sales_pricing_audit_log ORDER BY created_at DESC LIMIT 20",
        )
        audit_rows = [
            {"audit_id": str(r[0]), "updated_by": str(r[1]), "reason": _nfc(r[2]), "created_at": str(r[3])}
            for r in rows
        ]
    return {"ok": True, "catalog": catalog, "audit_log": audit_rows}


@sales_router.put("/sales/pricing-catalog")
async def sales_update_pricing_catalog(req: PricingCatalogUpdateRequest, request: Request) -> dict[str, Any]:
    principal = _require_admin(request)
    if not isinstance(req.catalog, dict) or not req.catalog:
        raise HTTPException(status_code=400, detail="Nội dung bảng giá phải là object YAML/JSON khác rỗng.")
    clean_catalog = _nfc_walk(req.catalog)
    target = SALES_KB_DIR / "pricing_catalog.yaml"
    yaml_text = yaml.safe_dump(clean_catalog, allow_unicode=True, sort_keys=False)
    await asyncio.to_thread(target.write_text, yaml_text, "utf-8")
    clear_pricing_cache()
    orch = _get_orchestrator()
    audit_id = await asyncio.to_thread(orch.repo.record_pricing_audit, principal, reason=req.reason, snapshot=clean_catalog)
    return {"ok": True, "audit_id": audit_id, "catalog": clean_catalog}


@sales_router.get("/sales/traces")
async def sales_list_traces(request: Request, limit: int = 100) -> dict[str, Any]:
    principal = _require_admin(request)
    orch = _get_orchestrator()
    rows = await asyncio.to_thread(orch.repo.list_traces, principal, limit=max(1, min(300, int(limit or 100))))
    return {"ok": True, "count": len(rows), "traces": rows}


@sales_router.post("/sales/evals/run")
async def sales_run_evals(request: Request) -> dict[str, Any]:
    principal = _require_admin(request)
    orch = _get_orchestrator()
    member_p = AuthPrincipal(
        user_id="eval_member",
        username="eval_member",
        display_name="Eval Member",
        role="member",
        telegram_user_id="",
        owner_keys=frozenset({"usr:eval_member"}),
        primary_owner_id="usr:eval_member",
        permissions=normalize_permissions_for_role("member", {"max_discount_pct": 5}),
    )
    report = await asyncio.to_thread(
        run_sales_golden_eval_suite,
        orch,
        principal,
        member_principal=member_p,
    )
    return {"ok": True, "report": report.model_dump()}


@sales_router.post("/webhooks/lead")
async def sales_lead_webhook(req: LeadWebhookRequest, request: Request) -> dict[str, Any]:
    settings = get_settings()
    expected = (settings.sales_webhook_token or "").strip()
    supplied = str(request.headers.get("X-Sales-Webhook-Token") or "").strip()
    if not expected:
        raise HTTPException(status_code=403, detail="Webhook Lead chưa được cấu hình (SALES_WEBHOOK_TOKEN trống).")
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="X-Sales-Webhook-Token không hợp lệ.")
    owner_id = (settings.sales_default_owner_id or "admin").strip() or "admin"
    webhook_principal = AuthPrincipal(
        user_id="webhook",
        username="webhook",
        display_name="Lead Webhook",
        role="admin",
        telegram_user_id="",
        owner_keys=frozenset({owner_id}),
        primary_owner_id=owner_id,
        permissions=normalize_permissions_for_role("admin", None),
    )
    intake = CustomerIntakeInput(
        company_name=_nfc(req.company_name),
        tax_code=_nfc(req.tax_code),
        business_scope=_nfc(req.business_description or req.contact_note),
        estimated_total_employees=max(1, int(req.employee_count or 20)),
        department_count=max(1, int(req.department_count or 3)),
        requested_standards=[_nfc(s) for s in req.requested_standards if _nfc(s)],
        raw_sales_message=_nfc(req.contact_note) or None,
    )
    orch = _get_orchestrator()
    res = await asyncio.to_thread(orch.create_and_analyze_session, webhook_principal, intake, auto_build_demo=True)
    return {"ok": True, "session_id": res.session_id, "owner_id": res.owner_id, "lifecycle_status": res.lifecycle_status}
