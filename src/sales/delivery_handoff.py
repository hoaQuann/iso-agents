"""Atomic RBAC-enforced handoff bridge: Sales CONTRACTED/AGREED_FINAL -> Delivery HITL #1 (SK-01)."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

from src.core.state import CompanyProfile, DeliverableMode, IntegrationPreference, ScopeInfo
from src.core.user_auth import AuthPrincipal, assert_owner_access, assert_permission
from src.crm.crm_service import CrmService, ensure_crm_360_schema
from src.crm.workspace_drive_service import WorkspaceDriveService
from src.sales.repository import SalesRepository
from src.sales.schemas import HandoffResult, SalesSessionResult


def _collect_existing_export_paths(exported_files: dict[str, str] | None) -> list[Path]:
    seen: set[Path] = set()
    paths: list[Path] = []
    for raw in (exported_files or {}).values():
        if not raw:
            continue
        cand = Path(str(raw))
        if cand.is_file():
            resolved = cand.resolve()
            if resolved not in seen:
                seen.add(resolved)
                paths.append(resolved)
    return paths


def _link_crm_on_handoff(
    principal: AuthPrincipal,
    *,
    sales_repo: SalesRepository,
    session_id: str,
    task_id: str,
    sess: dict[str, Any],
    sales_res: SalesSessionResult,
    profile: CompanyProfile,
) -> dict[str, str]:
    sales_db = getattr(sales_repo, "db", None)
    if sales_db is None:
        return {"account_id": "", "engagement_id": "", "workspace_folder_id": "", "workspace_folder_link": ""}
    ensure_crm_360_schema(sales_db)
    ws = WorkspaceDriveService(sales_db)
    linked = CrmService(sales_db).link_sales_and_delivery_handoff(
        principal,
        company_name=profile.company_full_name,
        tax_code=sales_res.customer_profile.tax_code or "",
        sales_session_id=session_id,
        delivery_task_id=task_id,
        standards=list(profile.management_systems),
        sales_company_key=str(sess.get("company_key") or ""),
        workspace_service=ws,
        sales_export_files=_collect_existing_export_paths(sales_res.exported_files),
        business_line="CONSULTING",
    )
    return {
        "account_id": str(linked.get("account_id") or ""),
        "engagement_id": str(linked.get("engagement_id") or ""),
        "workspace_folder_id": str(linked.get("workspace_folder_id") or ""),
        "workspace_folder_link": str(linked.get("workspace_folder_link") or ""),
    }


def _build_company_profile_from_sales(sales_res: SalesSessionResult) -> CompanyProfile:
    p = sales_res.customer_profile
    a = sales_res.analysis
    c = sales_res.product_codes
    scope_text = p.business_scope or f"Hoạt động sản xuất/dịch vụ của {p.company_name}"
    if c.primary_hs_codes:
        scope_text = f"{scope_text} (HS: {', '.join(c.primary_hs_codes[:4])})"
    hq = p.headquarters_address or "Việt Nam"
    facs = [p.factory_address] if (p.factory_address and not p.factory_same_as_hq) else []
    exec_addrs = [s.address for s in p.audit_sites if s.address] or [hq]
    return CompanyProfile(
        company_full_name=p.company_name if len(p.company_name) >= 2 else "Doanh nghiệp ISO",
        tax_code=p.tax_code if len(p.tax_code) >= 5 else "0000000000",
        hq_address=hq if len(hq) >= 3 else "Việt Nam",
        factory_addresses=facs,
        use_hq_as_execution=bool(p.hq_is_audit_site),
        use_factory_as_execution=bool(p.factory_is_audit_site and facs),
        execution_addresses=exec_addrs,
        scopes=ScopeInfo(assessment_scope=scope_text),
        management_systems=list(a.recommended_standards),
        integration_preference=(
            IntegrationPreference.AUTO_INTEGRATE if len(a.recommended_standards) >= 2 else IntegrationPreference.SEPARATE
        ),
        deliverable_modes=[DeliverableMode.CONSULTING_DOCS],
        employee_count=max(1, int(p.total_employees or 15)),
    )


def handoff_sales_session_to_delivery(
    principal: AuthPrincipal,
    session_id: str,
    *,
    sales_repo: SalesRepository,
    delivery_orchestrator: Any | None = None,
) -> HandoffResult:
    """Bridge an approved Sales session into a new Delivery HITL #1 task preserving owner_id."""
    assert_permission(principal, "can_handoff_to_delivery")
    sess = sales_repo.get_session(principal, session_id)
    if sess is None:
        raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
    assert_owner_access(principal, sess["owner_id"])

    has_pending = (
        sales_repo.has_pending_discount_approval(principal, session_id)
        if hasattr(sales_repo, "has_pending_discount_approval")
        else any(
            a["session_id"] == session_id
            for a in sales_repo.list_discount_approvals(principal, status="pending", limit=200)
        )
    )
    if has_pending:
        raise PermissionError("Còn yêu cầu duyệt chiết khấu đang pending — chưa thể bàn giao sang HITL #1.")

    sales_res = SalesSessionResult(**sess["payload"])
    if not principal.is_admin:
        disc_pct = max(
            float(sess.get("discount_pct") or 0.0),
            float(sales_res.pricing_config.discount_pct or 0.0),
            float(sales_res.quotation.option_1_totals.discount_pct if sales_res.quotation else 0.0),
        )
        approved = sales_repo.list_discount_approvals(principal, status="approved", limit=200)
        approved_max = max(
            (float(a["requested_discount_pct"]) for a in approved if a["session_id"] == session_id),
            default=0.0,
        )
        eff_cap = max(float(principal.permissions.max_discount_pct), approved_max)
        if disc_pct > eff_cap + 1e-6:
            raise PermissionError(
                f"Chiết khấu {disc_pct}% vượt trần {principal.permissions.max_discount_pct}% chưa được Admin duyệt — chưa thể bàn giao sang HITL #1."
            )

    if sess["lifecycle_status"] not in ("AGREED_FINAL", "CONTRACTED"):
        raise ValueError(
            f"Chỉ có thể bàn giao khi phiên ở trạng thái AGREED_FINAL hoặc CONTRACTED (hiện tại: {sess['lifecycle_status']})."
        )
    profile = _build_company_profile_from_sales(sales_res)

    if delivery_orchestrator is None:
        from src.graphs.main_workflow import get_orchestrator

        delivery_orchestrator = get_orchestrator()

    plan_res = delivery_orchestrator.create_plan_hitl1(profile, owner_id=sess["owner_id"])
    task_id = str(plan_res.get("task_id") or "")
    hitl1_status = str(plan_res.get("status") or "awaiting-hitl-1")

    sales_res.lifecycle_status = "PROJECT_ACTIVE"
    sales_res.linked_delivery_task_id = task_id
    sales_repo.upsert_session(
        principal,
        session_id=session_id,
        company_key=sess["company_key"],
        company_name=sess["company_name"],
        lifecycle_status="PROJECT_ACTIVE",
        discount_pct=sess["discount_pct"],
        total_vnd=sess["total_vnd"],
        linked_delivery_task_id=task_id,
        payload=sales_res.model_dump(),
        milestones=sess["milestones"],
    )

    summary_fact = (
        f"[Sales Handoff -> {task_id}] {profile.company_full_name} (MST {profile.tax_code}), "
        f"tiêu chuẩn: {', '.join(profile.management_systems)}, "
        f"ngành: {sales_res.analysis.primary_group_name_vi}, quy mô: {sales_res.analysis.scale.scale_label_vi}."
    )
    mem_saved = sales_repo.save_sales_memory_fact(
        principal,
        client_key=sess["company_key"],
        company_name=profile.company_full_name,
        fact=summary_fact,
        source_stage="sales_handoff",
    )
    crm_links = _link_crm_on_handoff(
        principal,
        sales_repo=sales_repo,
        session_id=session_id,
        task_id=task_id,
        sess=sess,
        sales_res=sales_res,
        profile=profile,
    )
    return HandoffResult(
        ok=True,
        sales_session_id=session_id,
        delivery_task_id=task_id,
        owner_id=sess["owner_id"],
        lifecycle_status="PROJECT_ACTIVE",
        memory_fact_saved=mem_saved,
        hitl1_status=hitl1_status,
        message_vi=f"Đã chuyển giao phiên Sales {session_id} sang dự án HITL #1 ({task_id}) thành công.",
        crm_account_id=crm_links["account_id"],
        crm_engagement_id=crm_links["engagement_id"],
        workspace_folder_id=crm_links["workspace_folder_id"],
        workspace_folder_link=crm_links["workspace_folder_link"],
    )


async def async_handoff_sales_session_to_delivery(
    principal: AuthPrincipal,
    session_id: str,
    *,
    sales_repo: SalesRepository,
    delivery_orchestrator: Any | None = None,
) -> HandoffResult:
    return await asyncio.to_thread(
        handoff_sales_session_to_delivery,
        principal,
        session_id,
        sales_repo=sales_repo,
        delivery_orchestrator=delivery_orchestrator,
    )
