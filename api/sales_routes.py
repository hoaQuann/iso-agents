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
import re
import unicodedata
from typing import Any, Literal

from fastapi import APIRouter, Body, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from src.core.guardrails_pii import check_user_input_guardrails
from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.settings import get_settings
from src.core.user_auth import (
    ADMIN_PRINCIPAL,
    AuthPrincipal,
    assert_permission,
    normalize_permissions_for_role,
)
from src.crm.org_pricing_catalog_service import (
    create_pricing_org_profile,
    deactivate_pricing_org_profile,
    get_org_pricing_catalog,
    list_pricing_catalog_orgs,
    save_org_pricing_catalog,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, allowed_buckets_for_principal
from src.sales.agents.intake_and_classifier import analyze_business_license_document
from src.sales.delivery_handoff import handoff_sales_session_to_delivery
from src.sales.exchange_rate import format_vnd, get_vietcombank_usd_rate
from src.sales.golden_evals import run_sales_golden_eval_suite
from src.sales.hs_catalog_fts import search_hs_catalog
from src.sales.llm_bridge import SalesLLMBridge
from src.sales.orchestrator import SalesAdvisorOrchestrator, _sales_topo_channels, emit_sales_topology
from src.sales.pricing_calculator import clear_pricing_cache
from src.sales.prompts_loader import clear_sales_catalog_cache, get_sales_knowledge_catalog
from src.sales.protocols import SalesA2AServer, SalesMCPServer
from src.sales.rag_ingestor import scan_sales_rag_docs, upload_sales_rag_document
from src.sales.repository import SalesRepository
from src.sales.schemas import (
    AgreeVersionRequest,
    AuditSiteRecord,
    CreateContractRequest,
    CreateProjectRequest,
    CustomerIntakeInput,
    DeploymentOption,
    FinalizeProposalRequest,
    SessionPricingConfig,
    UpdateMilestoneRequest,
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
_OCR_ALLOWED_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".pdf"}
_SAFE_OCR_FILENAME_RE = re.compile(r"^[A-Za-z0-9\u00C0-\u1EF9._\- ]{1,160}$")


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


def _get_orchestrator() -> SalesAdvisorOrchestrator:
    router = get_gemini_router()
    return SalesAdvisorOrchestrator(
        db=DualDatabaseAdapter(),
        router=router,
        llm_bridge=SalesLLMBridge(router=router),
        allow_network_fx=False,
    )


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
    if val is None or val == "":
        return None
    s = str(val).strip()
    return int(s) if s else None


def _opt_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    s = str(val).strip()
    return float(s) if s else None


def _resolve_currency_mode(raw: Any) -> Literal["VND", "USD", "BOTH"]:
    mode = str(raw or "VND").upper()
    if mode == "USD":
        return "USD"
    if mode == "BOTH":
        return "BOTH"
    return "VND"


def _resolve_deployment_option(raw: Any) -> DeploymentOption:
    val = str(raw or "COMPARE_BOTH").strip().upper()
    if val in ("OPTION_1_INTENSIVE", "OPTION_2_BASIC", "COMPARE_BOTH"):
        return DeploymentOption(val)
    return DeploymentOption.COMPARE_BOTH


def _build_intake_and_pricing(data: dict[str, Any]) -> tuple[CustomerIntakeInput, SessionPricingConfig]:
    scope = data.get("business_scope") or data.get("business_description")
    emp = data.get("employee_count") if data.get("employee_count") is not None else data.get("estimated_total_employees")
    if emp is None and data.get("official_employees") is None and data.get("contract_employees") is None and not data.get("raw_sales_message"):
        emp = 15
    trainees = data.get("awareness_cert_trainees") or data.get("trainee_count") or 0
    stds = data.get("requested_standards") or data.get("selected_standards")
    curr_mode = _resolve_currency_mode(data.get("currency_mode") or data.get("display_currency"))
    include_iaf = _parse_bool(data.get("include_iaf_mark", data.get("include_iaf")), False)
    include_layout = _parse_bool(data.get("include_layout_consulting", data.get("need_layout")), False)
    layout_cnt = max(1, int(data.get("layout_facility_count") or 1))
    aw_trainees = max(0, int(trainees))
    ia_trainees = max(0, int(data.get("internal_audit_cert_trainees") or 0))
    tccs_cnt = max(0, int(data.get("tccs_product_count") or 0))
    conf_cnt = max(0, int(data.get("conformity_product_groups") or 0))
    ocop_cnt = max(0, int(data.get("ocop_product_count") or 0))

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
        estimated_total_employees=int(emp) if emp is not None else None,
        department_count=_opt_int(data.get("department_count")) or 3,
        department_details=_nfc(data.get("department_details")) or None,
        farming_area_ha=_opt_float(data.get("farming_area_ha")),
        awareness_cert_trainees=aw_trainees,
        internal_audit_cert_trainees=ia_trainees,
        requested_standards=_parse_list_field(stds),
        include_iaf_mark=include_iaf,
        include_layout_consulting=include_layout,
        layout_facility_count=layout_cnt,
        raw_sales_message=_nfc(data.get("raw_sales_message")) or None,
        selected_option=_resolve_deployment_option(data.get("selected_option")),
        display_currency=curr_mode,
        ocop_product_count=ocop_cnt,
        tccs_product_count=tccs_cnt,
        conformity_product_groups=conf_cnt,
        ocr_source_file=_nfc(data.get("ocr_source_file")),
        provider_org_code=_nfc(data.get("provider_org_code") or "ISOCERT").upper() or "ISOCERT",
        provider_org_name=_nfc(data.get("provider_org_name")),
        is_joint_venture=_parse_bool(data.get("is_joint_venture"), False),
        partner_org_code=_nfc(data.get("partner_org_code")).upper(),
        partner_org_name=_nfc(data.get("partner_org_name")),
        selected_package_codes=_parse_list_field(data.get("selected_package_codes")),
    )
    disc_raw = data.get("discount_pct") if data.get("discount_pct") is not None else data.get("extra_discount_percent")
    pricing_cfg = SessionPricingConfig(
        discount_pct=max(0.0, min(50.0, float(disc_raw or 0.0))),
        combo_code=_nfc(data.get("combo_code")) or "COMBO_NONE",
        currency_mode=curr_mode,
        include_vat=_parse_bool(data.get("include_vat"), True),
        custom_note=_nfc(data.get("custom_note") or data.get("pricing_notes")),
        include_iaf_mark=include_iaf,
        tccs_product_count=tccs_cnt,
        conformity_product_groups=conf_cnt,
        ocop_product_count=ocop_cnt,
        audit_sites_count_override=_opt_int(data.get("audit_sites_count_override")),
        awareness_cert_trainees=aw_trainees,
        internal_audit_cert_trainees=ia_trainees,
        include_layout_consulting=include_layout,
        layout_facility_count=layout_cnt,
        provider_org_code=_nfc(data.get("provider_org_code") or "ISOCERT").upper() or "ISOCERT",
        provider_org_name=_nfc(data.get("provider_org_name")),
        is_joint_venture=_parse_bool(data.get("is_joint_venture"), False),
        partner_org_code=_nfc(data.get("partner_org_code")).upper(),
        partner_org_name=_nfc(data.get("partner_org_name")),
        selected_package_codes=_parse_list_field(data.get("selected_package_codes")),
    )
    return intake, pricing_cfg


def _infer_ocr_mime(filename: str | None, content_type: str | None) -> str:
    ct = str(content_type or "").strip().lower()
    if ct and ct != "application/octet-stream":
        return ct
    ext = Path(str(filename or "")).suffix.lower()
    if ext == ".pdf":
        return "application/pdf"
    if ext == ".png":
        return "image/png"
    if ext == ".webp":
        return "image/webp"
    return "image/jpeg"


async def _parse_intake_request(request: Request) -> tuple[dict[str, Any], bytes | None, str, str]:
    ct = str(request.headers.get("content-type") or "").lower()
    if "multipart/form-data" in ct:
        form = await request.form()
        payload = {k: v for k, v in form.items() if k != "dkkd_file"}
        upload = form.get("dkkd_file")
        img_bytes: bytes | None = None
        dkkd_mime = "image/jpeg"
        ocr_filename = ""
        if upload is not None and hasattr(upload, "read"):
            raw = await upload.read(_MAX_DKKD_BYTES + 1)
            if len(raw) > _MAX_DKKD_BYTES:
                raise HTTPException(status_code=413, detail="Ảnh ĐKKD vượt quá giới hạn 10 MB.")
            if raw:
                img_bytes = raw
                raw_fname = str(getattr(upload, "filename", "") or "").strip()
                ocr_filename = _nfc(Path(raw_fname.replace("\\", "/")).name) if raw_fname else ""
                dkkd_mime = _infer_ocr_mime(ocr_filename, getattr(upload, "content_type", None))
        return payload, img_bytes, dkkd_mime, ocr_filename
    try:
        body = await request.json()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"JSON đầu vào không hợp lệ: {exc}") from exc
    return (body if isinstance(body, dict) else {}), None, "image/jpeg", ""


class ScanCodesRequest(BaseModel):
    business_description: str = Field(..., min_length=2, max_length=2000)
    product_names: list[str] = Field(default_factory=list)


class SalesChatStreamRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)
    sales_user: str | None = None
    llm_provider_override: Literal["gemini", "openai", "ollama", "mock"] | None = None


class DiscountReviewRequest(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str = Field(default="", max_length=1000)


class PricingCatalogUpdateRequest(BaseModel):
    catalog: dict[str, Any]
    reason: str = Field(default="Cập nhật bảng giá bởi Admin", max_length=500)
    org_code: str = Field(default="ISOCERT", max_length=40)
    org_name: str = Field(default="", max_length=120)
    org_type: str = Field(default="CERT_BODY", max_length=40)
    package_naming: dict[str, str] | None = None
    enabled_activities: list[str] | None = None
    packages: list[dict[str, Any]] | None = None
    branding: dict[str, Any] | None = None


class CreatePricingOrgRequest(BaseModel):
    org_code: str = Field(..., min_length=2, max_length=40)
    org_name: str = Field(..., min_length=2, max_length=160)
    org_type: str = Field(default="CERT_BODY", max_length=40)
    clone_from_org: str = Field(default="ISOCERT", max_length=40)
    enabled_activities: list[str] | None = None
    packages: list[dict[str, Any]] | None = None
    branding: dict[str, Any] | None = None
    package_naming: dict[str, str] | None = None
    package_naming: dict[str, str] | None = None


class SalesMemoryFactRequest(BaseModel):
    company_key: str = Field(..., min_length=1, max_length=120)
    company_name: str = Field(default="", max_length=240)
    fact: str = Field(..., min_length=2, max_length=1000)
    category: Literal["PREFERENCE", "REQUIREMENT", "PRICING", "CONTRACT", "PROJECT", "GENERAL"] = "PREFERENCE"
    session_id: str | None = None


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


def _validate_ocr_filename(raw_name: str | None) -> str:
    raw = str(raw_name or "dkkd.jpg").strip()
    if "\x00" in raw or "/" in raw or "\\" in raw or ".." in raw:
        raise HTTPException(status_code=400, detail="Tên tệp OCR không hợp lệ.")
    leaf = _nfc(Path(raw).name.strip()) or "dkkd.jpg"
    if not _SAFE_OCR_FILENAME_RE.fullmatch(leaf):
        raise HTTPException(status_code=400, detail="Tên tệp OCR chứa ký tự không hợp lệ.")
    ext = Path(leaf).suffix.lower()
    if ext not in _OCR_ALLOWED_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Định dạng OCR '{ext}' không được hỗ trợ. Chỉ nhận JPG, PNG, WEBP hoặc PDF.",
        )
    return leaf


@sales_router.get("/sales/knowledge/summary")
async def sales_knowledge_summary(request: Request) -> dict[str, Any]:
    _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    summary = orch.catalog.summary()
    hs_cnt = 0
    rag_cnt = 0
    try:
        r_hs = await asyncio.to_thread(orch.db.fetchone, "SELECT COUNT(*) FROM sales_hs_catalog")
        hs_cnt = int(r_hs[0] or 0) if r_hs else 0
    except Exception as exc:
        logger.debug("Sales knowledge summary HS count skipped: %s", exc)
        hs_cnt = 0
    try:
        r_rag = await asyncio.to_thread(orch.db.fetchone, "SELECT COUNT(*) FROM rag_chunks")
        rag_cnt = int(r_rag[0] or 0) if r_rag else 0
    except Exception as exc:
        logger.debug("Sales knowledge summary RAG count skipped: %s", exc)
        rag_cnt = 0
    return {
        "ok": True,
        **summary,
        "sales_hs_catalog_count": hs_cnt,
        "rag_chunks_count": rag_cnt,
        "router_summary": orch.router_summary(),
    }


@sales_router.post("/sales/knowledge/reload")
async def sales_knowledge_reload(request: Request) -> dict[str, Any]:
    _require_admin(request)
    clear_pricing_cache()
    clear_sales_catalog_cache()
    orch = _get_orchestrator()
    orch.catalog.reload()
    return {"ok": True, "status": "reloaded", "summary": orch.catalog.summary()}


@sales_router.post("/sales/intake/ocr")
async def sales_intake_ocr(
    request: Request,
    file: UploadFile = File(..., description="Ảnh ĐKKD (JPG/PNG/WEBP) hoặc PDF Giấy ĐKKD / HTX / Nông hộ"),
    llm_provider: Literal["gemini", "openai", "ollama", "mock"] | None = Query(default=None),
) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    safe_name = _validate_ocr_filename(file.filename)
    content = await file.read(_MAX_DKKD_BYTES + 1)
    if len(content) > _MAX_DKKD_BYTES:
        raise HTTPException(status_code=413, detail="Tệp ĐKKD vượt quá giới hạn 10 MB.")
    if not content:
        raise HTTPException(status_code=400, detail="Tệp tải lên bị rỗng.")

    ext = Path(safe_name).suffix.lower()
    mime_type = file.content_type or (
        "application/pdf" if ext == ".pdf" else ("image/png" if ext == ".png" else ("image/webp" if ext == ".webp" else "image/jpeg"))
    )
    orch = _get_orchestrator()
    bridge = orch._effective_bridge(llm_provider)
    chs = _sales_topo_channels(principal)
    emit_sales_topology(chs, "sales_intake_ocr", "running", meta={"filename": safe_name, "bytes": len(content), "provider": bridge.provider})
    emit_sales_topology(chs, "sales_llm_bridge", "waiting_tool", edge_from="sales_intake_ocr", meta={"task": "vision_ocr_dkkd", "provider": bridge.provider})
    extracted = await asyncio.to_thread(
        analyze_business_license_document,
        content,
        mime_type,
        safe_name,
        bridge=bridge,
    )
    emit_sales_topology(chs, "sales_llm_bridge", "done", meta={"provider": bridge.provider})
    emit_sales_topology(
        chs,
        "sales_intake_ocr",
        "done",
        meta={"company_name": _nfc(extracted.company_name), "tax_code": _nfc(extracted.tax_code)},
    )
    await asyncio.to_thread(
        orch.repo.record_trace,
        principal,
        session_id="OCR",
        workflow_name="sales_intake_ocr",
        node_name="analyze_business_license_document",
        status="ok",
        provider=bridge.provider,
        model=bridge.summary().get("multimodal_vision", ""),
        input_summary=f"{safe_name} ({len(content)} bytes)",
        output_summary=_nfc(extracted.company_name or "dry_run_or_empty"),
    )
    return {
        "ok": True,
        "filename": safe_name,
        "mime_type": mime_type,
        "provider": bridge.provider,
        "extracted": extracted.model_dump(),
    }


@sales_router.post("/sales/intake")
async def sales_intake(request: Request) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    data, dkkd_bytes, dkkd_mime, ocr_filename = await _parse_intake_request(request)
    try:
        intake, pricing_cfg = _build_intake_and_pricing(data)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    explicit_org = str(data.get("provider_org_code") or "").strip().upper()
    if not explicit_org and getattr(principal, "organization_code", ""):
        u_org = str(principal.organization_code).strip().upper()
        u_name = _nfc(getattr(principal, "organization_name", "") or u_org)
        intake = intake.model_copy(update={"provider_org_code": u_org, "provider_org_name": u_name})
        pricing_cfg = pricing_cfg.model_copy(update={"provider_org_code": u_org, "provider_org_name": u_name})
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
            dkkd_mime=dkkd_mime,
            ocr_source_file=ocr_filename or _nfc(data.get("ocr_source_file")),
            provider_override=data.get("llm_provider_override"),
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "session": res.model_dump()}


@sales_router.post("/sales/scan-codes")
async def sales_scan_codes(req: ScanCodesRequest, request: Request) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    sanitized_parts: list[str] = []
    for raw_part in [req.business_description, *req.product_names]:
        clean_part = _nfc(raw_part)
        if not clean_part:
            continue
        gr_part = check_user_input_guardrails(clean_part)
        if not gr_part.allowed:
            raise HTTPException(status_code=400, detail=gr_part.blocked_reason)
        sanitized_parts.append(gr_part.sanitized_text)
    scope = _nfc(" ".join(sanitized_parts))
    gr = check_user_input_guardrails(scope)
    if not gr.allowed:
        raise HTTPException(status_code=400, detail=gr.blocked_reason)
    orch = _get_orchestrator()
    result = await asyncio.to_thread(orch.analyze_product_codes, gr.sanitized_text, principal=principal)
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


@sales_router.get("/sales/crm/companies")
async def sales_list_crm_companies_alias(request: Request, limit: int = 100) -> dict[str, Any]:
    return await sales_list_companies(request=request, limit=limit)


@sales_router.post("/sales/sessions/{session_id}/chat/stream")
async def sales_chat_stream(session_id: str, req: SalesChatStreamRequest, request: Request) -> StreamingResponse:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)

    async def _gen():
        yield _sse_event("status", {"message": "Đang phân tích yêu cầu tinh chỉnh báo giá/lộ trình..."})
        try:
            reply = await asyncio.to_thread(
                orch.refine_session_chat,
                principal,
                session_id,
                req.message,
                sales_user=req.sales_user,
                llm_provider_override=req.llm_provider_override,
            )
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


@sales_router.get("/sales/sessions/{session_id}/preview/{doc_type}", response_class=HTMLResponse)
async def sales_preview_document(
    session_id: str,
    doc_type: Literal["methodology", "quotation", "slides"],
    request: Request,
) -> HTMLResponse:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)
    try:
        html_out = await asyncio.to_thread(orch.get_preview_html, principal, session_id, doc_type)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return HTMLResponse(content=html_out)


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
    await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)
    try:
        target = await asyncio.to_thread(orch.resolve_session_file, principal, session_id, file_key)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (FileNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    base_dir = orch.output_root.resolve()
    if not target.resolve().is_relative_to(base_dir):
        raise HTTPException(status_code=403, detail="Đường dẫn tệp xuất vượt ngoài thư mục cho phép.")
    media = _MEDIA_TYPES.get(target.suffix.lower(), "application/octet-stream")
    return FileResponse(path=str(target), filename=target.name, media_type=media)


@sales_router.post("/sales/sessions/{session_id}/agree")
async def sales_agree_session(
    session_id: str,
    request: Request,
    req: AgreeVersionRequest | None = Body(default=None),
) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)
    try:
        res = await asyncio.to_thread(orch.agree_session, principal, session_id, req or AgreeVersionRequest())
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "session": res.model_dump()}


@sales_router.post("/sales/sessions/{session_id}/contract")
async def sales_create_contract(
    session_id: str,
    req: CreateContractRequest,
    request: Request,
) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)
    try:
        res = await asyncio.to_thread(orch.create_contract, principal, session_id, req)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "session": res.model_dump()}


@sales_router.post("/sales/sessions/{session_id}/project")
async def sales_create_project(
    session_id: str,
    req: CreateProjectRequest,
    request: Request,
) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)
    try:
        res = await asyncio.to_thread(orch.create_project, principal, session_id, req)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "session": res.model_dump()}


@sales_router.patch("/sales/sessions/{session_id}/project/milestones")
async def sales_update_project_milestone(
    session_id: str,
    req: UpdateMilestoneRequest,
    request: Request,
) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)
    try:
        res = await asyncio.to_thread(orch.update_project_milestone, principal, session_id, req)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"ok": True, "session": res.model_dump()}


@sales_router.post("/sales/sessions/{session_id}/handoff")
async def sales_handoff(session_id: str, request: Request) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    _require_sales_perm(request, "can_handoff_to_delivery")
    orch = _get_orchestrator()
    await asyncio.to_thread(_load_session_or_http, orch.repo, principal, session_id)
    try:
        chs = _sales_topo_channels(principal, session_id)
        emit_sales_topology(chs, "sales_handoff", "running", edge_from="sales_hitl_crm", meta={"session_id": session_id})
        res = await asyncio.to_thread(
            handoff_sales_session_to_delivery,
            principal,
            session_id,
            sales_repo=orch.repo,
        )
        emit_sales_topology(
            chs,
            "sales_handoff",
            "done",
            meta={"delivery_task_id": res.delivery_task_id, "session_id": session_id},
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


@sales_router.get("/sales/pricing-catalog/orgs")
async def sales_list_pricing_orgs(request: Request) -> dict[str, Any]:
    _require_sales_perm(request, "can_view_pricing_catalog")
    db = DualDatabaseAdapter()
    orgs = await asyncio.to_thread(list_pricing_catalog_orgs, db)
    return {"ok": True, "organizations": orgs}


@sales_router.post("/sales/pricing-catalog/orgs")
async def sales_create_pricing_org(req: CreatePricingOrgRequest, request: Request) -> dict[str, Any]:
    principal = _require_admin(request)
    orch = _get_orchestrator()
    try:
        base_res = await asyncio.to_thread(orch.get_pricing_catalog, principal)
        created = await asyncio.to_thread(
            create_pricing_org_profile,
            orch.db,
            principal,
            org_code=req.org_code,
            org_name=req.org_name,
            org_type=req.org_type,
            clone_from_org=req.clone_from_org,
            enabled_activities=req.enabled_activities,
            packages=req.packages,
            branding=req.branding,
            package_naming=req.package_naming,
            base_catalog=base_res["catalog"],
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return created


@sales_router.delete("/sales/pricing-catalog/orgs/{org_code}")
async def sales_delete_pricing_org(org_code: str, request: Request) -> dict[str, Any]:
    principal = _require_admin(request)
    orch = _get_orchestrator()
    try:
        return await asyncio.to_thread(deactivate_pricing_org_profile, orch.db, principal, org_code)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@sales_router.get("/sales/pricing-catalog")
async def sales_get_pricing_catalog(
    request: Request,
    org_code: str = Query(default="ISOCERT", max_length=40),
) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_view_pricing_catalog")
    orch = _get_orchestrator()
    try:
        res = await asyncio.to_thread(orch.get_pricing_catalog, principal)
        orgs = await asyncio.to_thread(list_pricing_catalog_orgs, orch.db)
        clean_org = str(org_code or "ISOCERT").strip().upper() or "ISOCERT"
        prof = await asyncio.to_thread(
            get_org_pricing_catalog,
            orch.db,
            clean_org,
            fallback_isocert_catalog=res["catalog"],
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if clean_org == "ISOCERT" and not prof["has_custom_catalog"]:
        base_cat = dict(res["catalog"])
        base_cat["package_naming"] = prof["package_naming"]
        base_cat["enabled_activities"] = prof["enabled_activities"]
        base_cat["packages"] = prof["packages"]
        base_cat["branding"] = prof["branding"]
        return {
            "ok": True,
            "org_code": "ISOCERT",
            "org_name": prof["org_name"],
            "org_type": prof["org_type"],
            "enabled_activities": prof["enabled_activities"],
            "packages": prof["packages"],
            "branding": prof["branding"],
            "package_naming": prof["package_naming"],
            "organizations": orgs,
            "catalog": base_cat,
            "audit_log": res["audit_logs"],
        }
    return {
        "ok": True,
        "org_code": prof["org_code"],
        "org_name": prof["org_name"],
        "org_type": prof["org_type"],
        "enabled_activities": prof["enabled_activities"],
        "packages": prof["packages"],
        "branding": prof["branding"],
        "package_naming": prof["package_naming"],
        "organizations": orgs,
        "catalog": prof["catalog"],
        "audit_log": res["audit_logs"],
    }


@sales_router.put("/sales/pricing-catalog")
async def sales_update_pricing_catalog(req: PricingCatalogUpdateRequest, request: Request) -> dict[str, Any]:
    principal = _require_admin(request)
    if not isinstance(req.catalog, dict) or not req.catalog:
        raise HTTPException(status_code=400, detail="Nội dung bảng giá phải là object YAML/JSON khác rỗng.")
    orch = _get_orchestrator()
    clean_org = str(req.org_code or "ISOCERT").strip().upper() or "ISOCERT"
    try:
        if clean_org == "ISOCERT":
            base_saved = await asyncio.to_thread(orch.update_pricing_catalog, principal, req.catalog, reason=req.reason)
            mirror = await asyncio.to_thread(
                save_org_pricing_catalog,
                orch.db,
                principal,
                org_code="ISOCERT",
                org_name=req.org_name or "ISOCERT",
                org_type=req.org_type or "CERT_BODY",
                catalog=base_saved.get("catalog") or req.catalog,
                package_naming=req.package_naming,
                enabled_activities=req.enabled_activities,
                packages=req.packages,
                branding=req.branding,
                reason=req.reason,
            )
            return {
                **base_saved,
                "org_code": "ISOCERT",
                "enabled_activities": mirror["enabled_activities"],
                "packages": mirror["packages"],
                "branding": mirror["branding"],
                "synced_items": mirror["synced_items"],
                "removed_stale_items": mirror.get("removed_stale_items", 0),
                "package_naming": mirror["package_naming"],
                "catalog": mirror["catalog"],
            }
        return await asyncio.to_thread(
            save_org_pricing_catalog,
            orch.db,
            principal,
            org_code=clean_org,
            org_name=req.org_name,
            org_type=req.org_type,
            catalog=req.catalog,
            package_naming=req.package_naming,
            enabled_activities=req.enabled_activities,
            packages=req.packages,
            branding=req.branding,
            reason=req.reason,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@sales_router.get("/sales/exchange-rate/usd")
async def sales_get_usd_rate(request: Request, force_refresh: bool = Query(default=False)) -> dict[str, Any]:
    _require_sales_perm(request, "can_use_sales")
    info = await asyncio.to_thread(
        get_vietcombank_usd_rate,
        force_refresh=force_refresh,
        allow_network=True,
        timeout_s=4.0,
    )
    return {
        "ok": True,
        **info.model_dump(mode="json"),
        "sell_formatted_vnd": format_vnd(info.sell),
        "transfer_formatted_vnd": format_vnd(info.buy_transfer),
        "buy_formatted_vnd": format_vnd(info.buy_cash),
    }


@sales_router.get("/sales/fx-rate")
async def sales_get_fx_rate_alias(request: Request, force_refresh: bool = Query(default=False)) -> dict[str, Any]:
    return await sales_get_usd_rate(request=request, force_refresh=force_refresh)


@sales_router.get("/sales/memory/facts")
async def sales_list_memory_facts(
    request: Request,
    company_key: str | None = Query(default=None),
    limit: int = Query(default=60, ge=1, le=200),
) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    items = await asyncio.to_thread(
        orch.repo.list_sales_memory_facts,
        principal,
        company_key=company_key or "",
        limit=limit,
    )
    return {"ok": True, "count": len(items), "facts": items}


@sales_router.post("/sales/memory/facts")
async def sales_add_memory_fact(req: SalesMemoryFactRequest, request: Request) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    try:
        saved = await asyncio.to_thread(
            orch.repo.save_sales_memory_fact,
            principal,
            company_key=_nfc(req.company_key),
            company_name=_nfc(req.company_name or req.company_key),
            fact=_nfc(req.fact),
            source_stage="sales",
            category=req.category,
            session_id=req.session_id,
            source="manual_sales_note",
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not saved:
        raise HTTPException(status_code=400, detail="Không thể lưu ghi nhớ CRM (kiểm tra company_key và nội dung fact).")
    return {
        "ok": True,
        "saved": True,
        "company_key": _nfc(req.company_key).upper(),
        "fact": _nfc(req.fact),
        "category": req.category,
    }


@sales_router.get("/sales/rag/search")
async def sales_rag_search(
    request: Request,
    q: str = Query(default=""),
    company_key: str | None = Query(default=None),
    top_k: int = Query(default=8, ge=1, le=20),
) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    clean_q = _nfc(q)
    allowed = allowed_buckets_for_principal(principal)
    hs_hits: list[dict[str, Any]] = []
    rag_hits: list[dict[str, Any]] = []
    if clean_q:
        try:
            hs_hits = await asyncio.to_thread(search_hs_catalog, orch.db, clean_q, top_k=min(top_k, 8))
        except Exception as exc:
            logger.debug("Sales RAG search HS FTS5 skipped: %s", exc)
        try:
            row = await asyncio.to_thread(orch.db.fetchone, "SELECT COUNT(*) FROM rag_chunks")
            if row and int(row[0] or 0) > 0:
                rag = PartitionedAgenticRAG(
                    db=orch.db,
                    router=orch.router if isinstance(orch.router, GeminiRouter) else None,
                )
                chunks = await asyncio.to_thread(
                    rag.multi_bucket_search,
                    clean_q,
                    top_k_per_bucket=2,
                    allowed_buckets=allowed,
                )
                rag_hits = [c.to_dict() for c in chunks[:top_k]]
        except Exception as exc:
            logger.debug("Sales RAG search multi_bucket_search skipped: %s", exc)

    memory_facts = await asyncio.to_thread(
        orch.repo.list_sales_memory_facts,
        principal,
        company_key=company_key or "",
        limit=top_k,
    )
    return {
        "ok": True,
        "query": clean_q,
        "company_key": company_key,
        "allowed_buckets": allowed,
        "hs_hits": hs_hits,
        "rag_hits": rag_hits,
        "hits": rag_hits,
        "memory_facts": memory_facts,
    }


@sales_router.get("/sales/rag/docs/scan")
async def sales_rag_scan_docs(
    request: Request,
    check_nfc: bool = Query(default=True),
) -> dict[str, Any]:
    _require_admin(request)
    orch = _get_orchestrator()
    return await asyncio.to_thread(scan_sales_rag_docs, db=orch.db, check_nfc=check_nfc)


@sales_router.post("/sales/rag/docs/upload")
async def sales_rag_upload_doc(
    request: Request,
    file: UploadFile = File(..., description="Tệp .docx/.pdf/.xlsx/.txt/.md/.html nạp vào kho Sales KB"),
    bucket_id: str = Form(default="kb_sales_playbook"),
    title: str = Form(default=""),
    doc_type: str = Form(default=""),
    group_keys: str = Form(default=""),
) -> dict[str, Any]:
    principal = _require_admin(request)
    settings = get_settings()
    max_mb = max(1, int(settings.max_upload_size_mb))
    limit_bytes = max_mb * 1024 * 1024
    content = await file.read(limit_bytes + 1)
    if len(content) > limit_bytes:
        raise HTTPException(status_code=413, detail=f"Tệp tải lên vượt quá giới hạn cho phép ({max_mb} MB).")
    if not content:
        raise HTTPException(status_code=400, detail="Tệp tải lên bị rỗng.")

    extra_metadata: dict[str, Any] = {}
    if _nfc(title):
        extra_metadata["title"] = _nfc(title)
    if _nfc(doc_type):
        extra_metadata["doc_type"] = _nfc(doc_type)
    parsed_gks = [_nfc(g) for g in str(group_keys or "").split(",") if _nfc(g)]
    if parsed_gks:
        extra_metadata["group_keys"] = parsed_gks

    orch = _get_orchestrator()
    try:
        return await asyncio.to_thread(
            upload_sales_rag_document,
            filename=file.filename or "",
            content_bytes=content,
            bucket_id=bucket_id,
            principal=principal,
            db=orch.db,
            router=orch.router if isinstance(orch.router, GeminiRouter) else None,
            extra_metadata=extra_metadata or None,
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@sales_router.post("/sales/mcp")
async def sales_mcp_endpoint(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    srv = SalesMCPServer(orch)
    return await asyncio.to_thread(srv.handle_jsonrpc, payload, principal=principal)


@sales_router.post("/sales/a2a")
async def sales_a2a_endpoint(request: Request, payload: dict[str, Any] = Body(...)) -> dict[str, Any]:
    principal = _require_sales_perm(request, "can_use_sales")
    orch = _get_orchestrator()
    srv = SalesA2AServer(orch)
    return await asyncio.to_thread(srv.handle_jsonrpc, payload, principal=principal)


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
