"""FastAPI router for Telegram Mini App (WebApp) Auth, Bootstrap, and HITL #2/#3 APIs.

Mounted via `app.include_router(tg_webapp_router)` in `api/main.py` so `api/main.py`
`@app.*` route decorator counts remain unchanged for `SK-20` `DOC_PARITY`.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import json
import logging
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, Field

from api.auth_routes import _principal_to_json
from api.gateways.base_gateway import parse_allowed_user_ids, resolve_admin_user_ids
from src.core.settings import get_settings
from src.core.llm_router import get_gemini_router
from src.core.user_auth import (
    ADMIN_PRINCIPAL,
    AuthPrincipal,
    assert_permission,
    get_session_signing_secret,
    get_user_auth_store,
    issue_session_token,
    verify_telegram_webapp_init_data,
)
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store
from src.sales.agents.proposal_agents import (
    run_deck_agent,
    run_quotation_agent,
    run_roadmap_agent,
)
from src.sales.exchange_rate import get_vietcombank_usd_rate
from src.sales.llm_bridge import SalesLLMBridge
from src.sales.prompts_loader import get_sales_knowledge_catalog
from src.sales.repository import SalesRepository
from src.sales.schemas import SalesSessionResult, SlideItem

logger = logging.getLogger("iso_agent.telegram_webapp_routes")
tg_webapp_router = APIRouter(prefix="/api/v1/tg-webapp", tags=["telegram-webapp"])

_SESSION_TTL_SECONDS = 7 * 86400


class TelegramWebAppAuthRequest(BaseModel):
    init_data: str = ""


class Hitl2ReviewRequest(BaseModel):
    decision: Literal["approved", "changes_requested", "pending", "approve", "reject"]
    note: str = Field(default="", max_length=1000)
    reviewer_note: str = Field(default="", max_length=1000)
    doc_code: str | None = Field(default=None, max_length=120)
    doc_reviews: dict[str, str] | None = None


def _req_principal(request: Request) -> AuthPrincipal:
    p = getattr(request.state, "principal", None)
    return p if isinstance(p, AuthPrincipal) else ADMIN_PRINCIPAL


def _require_perm(request: Request, perm_name: str) -> AuthPrincipal:
    principal = _req_principal(request)
    try:
        assert_permission(principal, perm_name)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    return principal


def _owner_ids_for_principal(principal: AuthPrincipal) -> set[str] | None:
    if principal.is_admin or principal.permissions.can_view_all_users_data:
        return None
    keys = set(principal.owner_keys)
    if principal.canonical_owner_id:
        keys.add(principal.canonical_owner_id)
    return keys


def _require_task_access_sync(
    task_id: str,
    principal: AuthPrincipal,
    store: PersistentWebMemoryStore,
) -> None:
    owner_ids = _owner_ids_for_principal(principal)
    if owner_ids is None:
        return
    if not store.can_access_task(task_id, owner_ids):
        raise HTTPException(
            status_code=403,
            detail="Bạn không có quyền truy cập hồ sơ của người dùng khác.",
        )


def _parse_hitl2_review_kv(raw_json: str, task_id: str) -> dict[str, Any]:
    if not raw_json or not raw_json.strip():
        return {
            "task_id": task_id,
            "decision": "pending",
            "note": "",
            "reviewer_note": "",
            "doc_reviews": {},
            "reviewer_id": "",
            "reviewer_name": "",
            "updated_at": "",
        }
    try:
        parsed = json.loads(raw_json)
        if isinstance(parsed, dict):
            doc_reviews = parsed.get("doc_reviews")
            return {
                "task_id": str(parsed.get("task_id") or task_id),
                "decision": str(parsed.get("decision") or "pending"),
                "note": str(parsed.get("note") or parsed.get("reviewer_note") or ""),
                "reviewer_note": str(parsed.get("reviewer_note") or parsed.get("note") or ""),
                "doc_reviews": dict(doc_reviews) if isinstance(doc_reviews, dict) else {},
                "reviewer_id": str(parsed.get("reviewer_id") or ""),
                "reviewer_name": str(parsed.get("reviewer_name") or ""),
                "updated_at": str(parsed.get("updated_at") or ""),
            }
    except Exception as exc:
        logger.warning("Không parse được hitl2_review:%s từ gateway_kv_state: %s", task_id, exc)
    return {
        "task_id": task_id,
        "decision": "pending",
        "note": "",
        "reviewer_note": "",
        "doc_reviews": {},
        "reviewer_id": "",
        "reviewer_name": "",
        "updated_at": "",
    }


def _extract_qa_issues(qa_rep: Any) -> list[str]:
    if qa_rep is None:
        return []
    raw_issues = getattr(qa_rep, "issues", None)
    if raw_issues is None and isinstance(qa_rep, dict):
        raw_issues = qa_rep.get("issues")
    if not isinstance(raw_issues, list):
        return []
    out: list[str] = []
    for item in raw_issues:
        if isinstance(item, str):
            txt = item.strip()
        elif isinstance(item, dict):
            txt = str(item.get("message") or item.get("detail") or item.get("issue") or json.dumps(item, ensure_ascii=False))
        else:
            txt = str(getattr(item, "message", None) or item)
        if txt:
            out.append(txt)
    return out


def _extract_plan_docs(wf_state: dict[str, Any]) -> list[dict[str, str]]:
    master_plan = wf_state.get("master_plan")
    if master_plan is None:
        return []
    raw_docs = getattr(master_plan, "documents", None)
    if raw_docs is None and isinstance(master_plan, dict):
        raw_docs = master_plan.get("documents")
    if not isinstance(raw_docs, list):
        return []
    items: list[dict[str, str]] = []
    for d in raw_docs:
        if isinstance(d, dict):
            code = str(d.get("doc_code") or "").strip()
            title = str(d.get("doc_title") or d.get("title") or code).strip()
            subfolder = str(d.get("output_subfolder") or d.get("subfolder") or "").strip()
            doc_type = str(d.get("doc_type") or d.get("standard") or d.get("action") or "").strip()
        else:
            code = str(getattr(d, "doc_code", "") or "").strip()
            title = str(getattr(d, "doc_title", "") or getattr(d, "title", "") or code).strip()
            subfolder = str(getattr(d, "output_subfolder", "") or getattr(d, "subfolder", "") or "").strip()
            doc_type = str(
                getattr(d, "doc_type", "") or getattr(d, "standard", "") or getattr(d, "action", "") or ""
            ).strip()
        if code:
            items.append(
                {
                    "doc_code": code,
                    "doc_title": title or code,
                    "subfolder": subfolder,
                    "doc_type": doc_type,
                }
            )
    return items


def _resolve_doc_review_status(raw_val: Any) -> str:
    if isinstance(raw_val, dict):
        return str(raw_val.get("status") or "pending").strip() or "pending"
    if isinstance(raw_val, str) and raw_val.strip():
        return raw_val.strip()
    return "pending"


def _normalize_hitl2_decision(decision: str) -> str:
    val = str(decision or "").strip().lower()
    if val in ("approve", "approved"):
        return "approved"
    if val in ("reject", "changes_requested"):
        return "changes_requested"
    return "pending"


@tg_webapp_router.post("/auth")
async def tg_webapp_auth(req: TelegramWebAppAuthRequest) -> dict[str, Any]:
    """Xác thực Telegram Mini App `initData` (HMAC-SHA256 + `auth_date` + RBAC fail-closed) và cấp token `iso1.*`."""
    settings = get_settings()
    bot_token = (settings.telegram_bot_token or "").strip()
    if not bot_token:
        raise HTTPException(
            status_code=503,
            detail="Chưa cấu hình TELEGRAM_BOT_TOKEN để xác thực Telegram Mini App.",
        )

    try:
        parsed = verify_telegram_webapp_init_data(req.init_data, bot_token)
    except ValueError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc

    allowed_ids = parse_allowed_user_ids(settings.gateway_allowed_user_ids) | parse_allowed_user_ids(
        settings.gateway_admin_user_ids
    )
    admin_ids = resolve_admin_user_ids(settings.gateway_admin_user_ids, allowed_ids)

    auth_store = get_user_auth_store()
    principal = await asyncio.to_thread(
        auth_store.resolve_telegram_principal,
        parsed["tg_user_id"],
        admin_ids=admin_ids,
        allowed_ids=allowed_ids,
    )
    if principal is None:
        raise HTTPException(
            status_code=403,
            detail="Tài khoản Telegram chưa được cấp quyền truy cập hoặc đã bị vô hiệu hóa.",
        )

    secret = await asyncio.to_thread(get_session_signing_secret, auth_store.db)
    token = issue_session_token(principal, secret=secret, ttl_seconds=_SESSION_TTL_SECONDS)
    return {
        "ok": True,
        "token": token,
        "user": _principal_to_json(principal),
        "expires_in": _SESSION_TTL_SECONDS,
        "start_param": parsed.get("start_param", ""),
    }


@tg_webapp_router.get("/bootstrap")
async def tg_webapp_bootstrap(request: Request) -> dict[str, Any]:
    """Trả thông tin người dùng, quyền RBAC khả dụng và bộ đếm dữ liệu cho Mini App."""
    principal = _req_principal(request)
    perms = principal.permissions
    can_hitl2 = bool(principal.is_admin or perms.can_use_delivery)
    can_hitl3 = bool(principal.is_admin or perms.can_use_delivery)
    can_sales = bool(principal.is_admin or perms.can_use_sales)
    can_admin = bool(principal.is_admin)

    def _load_counts() -> tuple[int, int]:
        store = get_web_memory_store()
        owner_ids = _owner_ids_for_principal(principal)
        b_cnt = len(store.list_document_bundles(limit=50, owner_ids=owner_ids)) if can_hitl2 else 0
        s_cnt = 0
        if can_sales:
            try:
                s_cnt = len(SalesRepository(adapter=store.db).list_sessions(principal, limit=50))
            except Exception as exc:
                logger.debug("Bỏ qua đếm phiên Sales trong bootstrap: %s", exc)
        return b_cnt, s_cnt

    bundles_count, sales_sessions_count = await asyncio.to_thread(_load_counts)
    return {
        "ok": True,
        "user": _principal_to_json(principal),
        "capabilities": {
            "hitl2": can_hitl2,
            "hitl3": can_hitl3,
            "sales_deck": can_sales,
            "admin_rbac": can_admin,
        },
        "bundles_count": bundles_count,
        "sales_sessions_count": sales_sessions_count,
    }


@tg_webapp_router.get("/hitl2/bundles")
async def tg_webapp_hitl2_bundles(request: Request) -> dict[str, Any]:
    """Danh sách bộ hồ sơ HITL #2 thuộc phạm vi sở hữu của người dùng hiện tại."""
    principal = _require_perm(request, "can_use_delivery")
    owner_ids = _owner_ids_for_principal(principal)

    def _fetch() -> list[dict[str, Any]]:
        return get_web_memory_store().list_document_bundles(limit=50, owner_ids=owner_ids)

    bundles = await asyncio.to_thread(_fetch)
    return {"ok": True, "bundles": bundles}


@tg_webapp_router.get("/hitl2/{task_id}/docs")
async def tg_webapp_hitl2_docs(
    task_id: str,
    request: Request,
    status: str = Query(default="all"),
    q: str = Query(default=""),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
) -> dict[str, Any]:
    """Hợp nhất kế hoạch HITL #1, tài liệu đã sinh, báo cáo QA và trạng thái duyệt HITL #2."""
    principal = _require_perm(request, "can_use_delivery")

    def _load_merged() -> dict[str, Any]:
        store = get_web_memory_store()
        _require_task_access_sync(task_id, principal, store)
        loaded = store.load_workflow_state_by_task(task_id)
        gen_docs = store.list_generated_docs(task_id)
        if loaded is None and not gen_docs:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy task_id='{task_id}'.")

        wf_state = loaded[1] if loaded else {}
        review_raw = store.get_kv(f"hitl2_review:{task_id}", "")
        review_obj = _parse_hitl2_review_kv(review_raw, task_id)
        doc_reviews_map = review_obj.get("doc_reviews") or {}

        plan_docs = _extract_plan_docs(wf_state)
        qa_reports = wf_state.get("qa_reports") or {}
        gen_by_code = {
            str(d.get("doc_code") or "").strip(): d
            for d in gen_docs
            if str(d.get("doc_code") or "").strip()
        }

        merged: list[dict[str, Any]] = []
        seen_codes: set[str] = set()

        for pd in plan_docs:
            code = pd["doc_code"]
            seen_codes.add(code)
            gd = gen_by_code.get(code)
            qa_rep = qa_reports.get(code)
            if gd is None:
                doc_status = "pending_execution"
                qa_passed: bool | None = None
            else:
                qa_passed = bool(gd.get("qa_passed", True))
                doc_status = "passed" if qa_passed else "failed"
            merged.append(
                {
                    "doc_code": code,
                    "doc_title": pd["doc_title"],
                    "subfolder": (gd.get("subfolder") if gd else "") or pd["subfolder"],
                    "doc_type": pd["doc_type"],
                    "file_name": gd.get("file_name", "") if gd else "",
                    "status": doc_status,
                    "qa_passed": qa_passed,
                    "qa_issues": _extract_qa_issues(qa_rep),
                    "review_status": _resolve_doc_review_status(doc_reviews_map.get(code)),
                }
            )

        for gd in gen_docs:
            code = str(gd.get("doc_code") or "").strip()
            if not code or code in seen_codes:
                continue
            seen_codes.add(code)
            qa_rep = qa_reports.get(code)
            qa_passed = bool(gd.get("qa_passed", True))
            merged.append(
                {
                    "doc_code": code,
                    "doc_title": str(gd.get("file_name") or code),
                    "subfolder": str(gd.get("subfolder") or ""),
                    "doc_type": "",
                    "file_name": str(gd.get("file_name") or ""),
                    "status": "passed" if qa_passed else "failed",
                    "qa_passed": qa_passed,
                    "qa_issues": _extract_qa_issues(qa_rep),
                    "review_status": _resolve_doc_review_status(doc_reviews_map.get(code)),
                }
            )

        passed_count = sum(1 for item in merged if item["status"] == "passed")
        failed_count = sum(1 for item in merged if item["status"] == "failed")
        pending_count = sum(1 for item in merged if item["status"] == "pending_execution")

        status_filter = str(status or "all").strip().lower()
        q_filter = str(q or "").strip().lower()
        filtered = merged
        if status_filter and status_filter != "all":
            filtered = [item for item in filtered if item["status"] == status_filter]
        if q_filter:
            filtered = [
                item
                for item in filtered
                if q_filter in item["doc_code"].lower() or q_filter in item["doc_title"].lower()
            ]

        page = filtered[offset : offset + limit]
        return {
            "ok": True,
            "task_id": task_id,
            "total": len(filtered),
            "total_all": len(merged),
            "passed_count": passed_count,
            "failed_count": failed_count,
            "pending_count": pending_count,
            "offset": offset,
            "limit": limit,
            "docs": page,
            "review": review_obj,
        }

    return await asyncio.to_thread(_load_merged)


@tg_webapp_router.post("/hitl2/{task_id}/review")
async def tg_webapp_hitl2_review(
    task_id: str,
    req: Hitl2ReviewRequest,
    request: Request,
) -> dict[str, Any]:
    """Lưu quyết định duyệt/ghi chú HITL #2 bền vững vào `gateway_kv_state`."""
    principal = _require_perm(request, "can_use_delivery")

    def _persist_review() -> dict[str, Any]:
        store = get_web_memory_store()
        _require_task_access_sync(task_id, principal, store)
        loaded = store.load_workflow_state_by_task(task_id)
        gen_docs = store.list_generated_docs(task_id)
        if loaded is None and not gen_docs:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy task_id='{task_id}'.")

        norm_decision = _normalize_hitl2_decision(req.decision)
        if norm_decision == "approved" and not gen_docs:
            raise HTTPException(
                status_code=409,
                detail="Chưa có tài liệu nào được sinh để duyệt HITL #2.",
            )

        kv_key = f"hitl2_review:{task_id}"
        existing = _parse_hitl2_review_kv(store.get_kv(kv_key, ""), task_id)
        doc_reviews = dict(existing.get("doc_reviews") or {})

        clean_doc_code = str(req.doc_code or "").strip()
        eff_note = (req.note or req.reviewer_note or "").strip()
        if clean_doc_code:
            doc_reviews[clean_doc_code] = norm_decision
            bundle_decision = str(existing.get("decision") or "pending")
            bundle_note = eff_note if eff_note else str(existing.get("note") or "")
        else:
            bundle_decision = norm_decision
            bundle_note = eff_note

        if req.doc_reviews:
            for k, v in req.doc_reviews.items():
                ck = str(k or "").strip()
                if ck:
                    doc_reviews[ck] = str(v or "pending").strip() or "pending"

        persisted = {
            "task_id": task_id,
            "decision": bundle_decision,
            "note": bundle_note,
            "reviewer_note": bundle_note,
            "doc_reviews": doc_reviews,
            "reviewer_id": principal.user_id,
            "reviewer_name": principal.display_name or principal.username,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        store.set_kv(kv_key, json.dumps(persisted, ensure_ascii=False))
        return {"ok": True, "task_id": task_id, "review": persisted}

    return await asyncio.to_thread(_persist_review)


@tg_webapp_router.get("/hitl3/{task_id}/forms")
async def tg_webapp_hitl3_forms(task_id: str, request: Request) -> dict[str, Any]:
    """Lấy danh sách biểu mẫu vận hành HITL #3 (hỗ trợ cả task cũ chỉ có bảng `operational_forms`)."""
    principal = _require_perm(request, "can_use_delivery")

    def _fetch_forms() -> dict[str, Any]:
        store = get_web_memory_store()
        _require_task_access_sync(task_id, principal, store)
        loaded = store.load_workflow_state_by_task(task_id)
        forms = store.list_operational_forms(task_id)
        if loaded is None and not forms:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy task_id='{task_id}'.")
        return {
            "ok": True,
            "task_id": task_id,
            "total": len(forms),
            "forms": [f.model_dump(mode="json") for f in forms],
        }

    return await asyncio.to_thread(_fetch_forms)


def _serialize_deck_slide(slide: SlideItem) -> dict[str, Any]:
    raw = slide.model_dump(mode="json")
    bullets = list(raw.get("bullets") or [])
    table_rows = list(raw.get("table_rows") or [])
    callout = str(raw.get("callout") or "")
    chart_key = str(raw.get("chart_key") or "")
    return {
        **raw,
        "slide_number": int(raw.get("index") or 1),
        "slide_type": str(raw.get("layout_kind") or "content"),
        "bullet_points": bullets,
        "comparison_rows": table_rows,
        "visual_hint": callout or chart_key,
    }


@tg_webapp_router.get("/sales/{session_id}/slides")
async def tg_webapp_sales_slides(session_id: str, request: Request) -> dict[str, Any]:
    """Trả dữ liệu Pitch Deck (10–12 slides) có cấu trúc cho Telegram Mini App (RBAC-enforced)."""
    principal = _require_perm(request, "can_use_sales")

    def _load_slides() -> dict[str, Any]:
        store = get_web_memory_store()
        repo = SalesRepository(adapter=store.db)
        try:
            sess = repo.get_session(principal, session_id)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if sess is None:
            raise HTTPException(status_code=404, detail=f"Không tìm thấy phiên Sales '{session_id}'.")

        result = SalesSessionResult.model_validate(sess.get("payload") or {})
        deck = result.deck
        if deck is None:
            router = get_gemini_router()
            bridge = SalesLLMBridge(router=router)
            catalog = get_sales_knowledge_catalog()
            roadmap = result.roadmap
            if roadmap is None:
                roadmap = run_roadmap_agent(
                    result.customer_profile,
                    result.analysis,
                    selected_option=result.selected_option,
                    selected_standards=result.analysis.recommended_standards,
                    session_id=session_id,
                    pricing_cfg=result.pricing_config,
                    llm_bridge=bridge,
                    catalog=catalog,
                )
            quotation = result.quotation
            if quotation is None:
                fx = get_vietcombank_usd_rate(allow_network=False)
                quotation = run_quotation_agent(
                    result.customer_profile,
                    result.analysis,
                    result.pricing_config,
                    principal=principal,
                    exchange_rate=fx,
                    db=store.db,
                    session_id=session_id,
                )
            deck = run_deck_agent(
                result.customer_profile,
                result.analysis,
                roadmap,
                quotation,
                codes=result.product_codes,
                llm_bridge=bridge,
                catalog=catalog,
            )

        slides_payload = [_serialize_deck_slide(s) for s in (deck.slides or [])]
        can_export = bool(principal.is_admin or principal.permissions.can_export_sales_files)
        exported_map = result.exported_files or {}
        selected_opt = (
            result.selected_option.value
            if hasattr(result.selected_option, "value")
            else str(result.selected_option)
        )
        return {
            "ok": True,
            "session_id": session_id,
            "company_name": str(sess.get("company_name") or result.customer_profile.company_name or ""),
            "lifecycle_status": str(sess.get("lifecycle_status") or result.lifecycle_status or ""),
            "selected_option": selected_opt,
            "agreed_revision": result.agreed_revision,
            "total_slides": len(slides_payload),
            "deck_title": str(deck.deck_title or ""),
            "deck_subtitle": str(deck.deck_subtitle or ""),
            "slides": slides_payload,
            "can_export_sales_files": can_export,
            "finalized": bool(exported_map),
            "available_files": sorted(exported_map.keys()) if can_export else [],
        }

    return await asyncio.to_thread(_load_slides)
