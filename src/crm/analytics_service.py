"""SQL/BI Analytics Views & Fail-Closed Executive Dashboard Engine for CRM SSOT."""

from __future__ import annotations

import csv
from datetime import datetime, timezone
import io
import json
import logging
from typing import Any

from src.core.enterprise_rbac import get_effective_resource_grant
from src.core.user_auth import AuthPrincipal
from src.crm.capability_service import normalize_nfc
from src.crm.crm_service import ensure_crm_360_schema
from src.knowledge.db_adapter import DualDatabaseAdapter

logger = logging.getLogger("iso_agent.crm_analytics")

ANALYTICS_VIEW_NAMES: tuple[str, ...] = (
    "v_crm_account_360_summary",
    "v_crm_sales_pipeline_fact",
    "v_crm_delivery_performance_fact",
    "v_crm_monthly_revenue_trend",
    "v_crm_standards_strength_fact",
)

VALID_EXPORT_DATASETS: frozenset[str] = frozenset(
    {"accounts_360", "sales_pipeline", "delivery_performance", "monthly_trend", "standards_strength"}
)

_CONTRACTED_SALES_STAGES: frozenset[str] = frozenset(
    {"AGREED_FINAL", "CONTRACTED", "PROJECT_ACTIVE", "HANDED_OFF_TO_DELIVERY", "COMPLETED"}
)
_CONTRACTED_CRM_STAGES: frozenset[str] = frozenset({"CONTRACTED", "IN_DELIVERY", "COMPLETED"})
_FUNNEL_STAGES: tuple[str, ...] = ("LEAD", "QUOTED", "CONTRACTED", "IN_DELIVERY", "COMPLETED", "ARCHIVED")


def _s(val: Any, default: str = "") -> str:
    return str(val) if val not in (None, "") else default


def _f(val: Any) -> float:
    return float(val) if val is not None else 0.0


def _i(val: Any) -> int:
    return int(val) if val is not None else 0


def _table_exists(db: DualDatabaseAdapter, table_name: str) -> bool:
    if db.is_postgres:
        row = db.fetchone("SELECT 1 FROM information_schema.tables WHERE table_name = ? LIMIT 1", (table_name,))
        return row is not None
    row = db.fetchone("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1", (table_name,))
    return row is not None


def _build_account_360_view_sql(has_sales: bool, has_delivery: bool) -> str:
    sales_match = (
        "s.session_id IN (SELECT e.sales_session_id FROM crm_engagements e "
        "WHERE e.customer_id = a.account_id AND e.sales_session_id != '') "
        "OR (a.sales_company_key != '' AND UPPER(s.company_key) = UPPER(a.sales_company_key))"
    )
    sales_cnt = f"COALESCE((SELECT COUNT(DISTINCT s.session_id) FROM sales_sessions s WHERE {sales_match}), 0)" if has_sales else "0"
    quoted_vnd = f"ROUND(COALESCE((SELECT SUM(COALESCE(s.total_vnd, 0.0)) FROM sales_sessions s WHERE {sales_match}), 0.0), 2)" if has_sales else "0.0"
    contracted_vnd = (
        "ROUND(COALESCE((SELECT SUM(CASE WHEN UPPER(s.lifecycle_status) IN "
        "('AGREED_FINAL','CONTRACTED','PROJECT_ACTIVE','HANDED_OFF_TO_DELIVERY','COMPLETED') "
        f"THEN COALESCE(s.total_vnd, 0.0) ELSE 0.0 END) FROM sales_sessions s WHERE {sales_match}), 0.0), 2)"
        if has_sales
        else "0.0"
    )
    deliv_match = (
        "p.task_id IN (SELECT e.delivery_task_id FROM crm_engagements e "
        "WHERE e.customer_id = a.account_id AND e.delivery_task_id != '') "
        "OR (a.tax_code != '' AND p.tax_code = a.tax_code)"
    )
    deliv_cnt = f"COALESCE((SELECT COUNT(DISTINCT p.task_id) FROM client_projects p WHERE {deliv_match}), 0)" if has_delivery else "0"
    return (
        "SELECT a.account_id, a.account_code, a.tax_code, a.short_name, a.company_name, "
        "a.industry_sector, a.address, a.owner_id, a.status, a.sales_company_key, "
        "a.local_root_path, a.drive_root_folder_id, a.created_at, a.updated_at, "
        "(SELECT COUNT(*) FROM crm_contacts c WHERE c.account_id = a.account_id) AS contacts_count, "
        "(SELECT COUNT(*) FROM crm_engagements e WHERE e.customer_id = a.account_id) AS engagements_count, "
        f"{sales_cnt} AS sales_sessions_count, {deliv_cnt} AS delivery_projects_count, "
        f"{quoted_vnd} AS total_quoted_vnd, {contracted_vnd} AS contracted_vnd, "
        "(SELECT COUNT(*) FROM crm_workspace_folders f WHERE f.account_id = a.account_id) AS workspace_folders_count, "
        "(SELECT COUNT(*) FROM crm_workspace_files wf WHERE wf.account_id = a.account_id AND wf.is_deleted = 0) AS workspace_files_count, "
        "(SELECT COUNT(*) FROM crm_activity_logs l WHERE l.account_id = a.account_id) AS activity_logs_count "
        "FROM crm_accounts a"
    )


def _build_sales_pipeline_view_sql(has_sales: bool, has_companies: bool) -> str:
    if not has_sales:
        return (
            "SELECT e.sales_session_id AS session_id, COALESCE(NULLIF(e.owner_id, ''), a.owner_id, 'admin') AS owner_id, "
            "COALESCE(a.sales_company_key, '') AS company_key, COALESCE(a.company_name, '') AS company_name, "
            "COALESCE(a.tax_code, '') AS tax_code, COALESCE(a.industry_sector, '') AS industry_key, '' AS scale_tier, "
            "e.lifecycle_status AS lifecycle_status, e.lifecycle_status AS crm_lifecycle_status, "
            "0.0 AS discount_pct, 0.0 AS total_vnd, COALESCE(e.delivery_task_id, '') AS linked_delivery_task_id, "
            "a.account_id, e.engagement_id, COALESCE(e.assigned_expert_id, '') AS assigned_expert_id, "
            "COALESCE(e.standards_json, '[]') AS standards_json, "
            "substr(COALESCE(NULLIF(e.created_at, ''), e.updated_at, ''), 1, 7) AS year_month, e.created_at, e.updated_at, "
            "COALESCE(NULLIF(e.provider_org_code, ''), 'ISOCERT') AS provider_org_code, "
            "COALESCE(e.partner_org_code, '') AS partner_org_code, COALESCE(e.is_joint_venture, 0) AS is_joint_venture "
            "FROM crm_engagements e JOIN crm_accounts a ON a.account_id = e.customer_id WHERE e.sales_session_id != ''"
        )
    company_join = "LEFT JOIN sales_companies sc ON UPPER(sc.company_key) = UPPER(s.company_key)" if has_companies else ""
    ind_expr = "COALESCE(NULLIF(a.industry_sector, ''), sc.primary_group_key, '')" if has_companies else "COALESCE(a.industry_sector, '')"
    scale_expr = "COALESCE(sc.scale_tier, '')" if has_companies else "''"
    return (
        f"SELECT s.session_id, s.owner_id, s.company_key, "
        "COALESCE(NULLIF(s.company_name, ''), a.company_name, '') AS company_name, "
        f"COALESCE(a.tax_code, '') AS tax_code, {ind_expr} AS industry_key, {scale_expr} AS scale_tier, "
        "s.lifecycle_status, COALESCE(e.lifecycle_status, 'QUOTED') AS crm_lifecycle_status, "
        "COALESCE(s.discount_pct, 0.0) AS discount_pct, COALESCE(s.total_vnd, 0.0) AS total_vnd, "
        "COALESCE(NULLIF(s.linked_delivery_task_id, ''), e.delivery_task_id, '') AS linked_delivery_task_id, "
        "COALESCE(a.account_id, '') AS account_id, COALESCE(e.engagement_id, '') AS engagement_id, "
        "COALESCE(e.assigned_expert_id, '') AS assigned_expert_id, COALESCE(e.standards_json, '[]') AS standards_json, "
        "substr(COALESCE(NULLIF(s.created_at, ''), s.updated_at, ''), 1, 7) AS year_month, s.created_at, s.updated_at, "
        "COALESCE(NULLIF(e.provider_org_code, ''), 'ISOCERT') AS provider_org_code, "
        "COALESCE(e.partner_org_code, '') AS partner_org_code, COALESCE(e.is_joint_venture, 0) AS is_joint_venture "
        "FROM sales_sessions s LEFT JOIN crm_engagements e ON e.sales_session_id = s.session_id "
        f"LEFT JOIN crm_accounts a ON a.account_id = e.customer_id {company_join}"
    )


def _build_delivery_view_sql(has_delivery: bool) -> str:
    if not has_delivery:
        return (
            "SELECT e.delivery_task_id AS task_id, COALESCE(a.company_name, '') AS company_name, "
            "COALESCE(a.tax_code, '') AS tax_code, COALESCE(NULLIF(e.owner_id, ''), a.owner_id, 'admin') AS owner_id, "
            "COALESCE(e.assigned_expert_id, '') AS assigned_expert_id, e.hitl_stage AS project_status, "
            "e.hitl_stage, e.lifecycle_status AS crm_lifecycle_status, a.account_id, e.engagement_id, "
            "COALESCE(e.standards_json, '[]') AS standards_json, COALESCE(e.local_folder_path, '') AS output_dir, "
            "CASE WHEN UPPER(e.lifecycle_status) = 'COMPLETED' THEN 1 ELSE 0 END AS is_completed, "
            "substr(COALESCE(NULLIF(e.created_at, ''), e.updated_at, ''), 1, 7) AS year_month, e.created_at, e.updated_at "
            "FROM crm_engagements e JOIN crm_accounts a ON a.account_id = e.customer_id WHERE e.delivery_task_id != ''"
        )
    return (
        "SELECT p.task_id, COALESCE(NULLIF(p.company_name, ''), a.company_name, '') AS company_name, "
        "COALESCE(NULLIF(p.tax_code, ''), a.tax_code, '') AS tax_code, "
        "COALESCE(NULLIF(p.owner_id, ''), a.owner_id, 'admin') AS owner_id, "
        "COALESCE(e.assigned_expert_id, '') AS assigned_expert_id, p.status AS project_status, "
        "COALESCE(e.hitl_stage, 'HITL_1_PLAN') AS hitl_stage, "
        "COALESCE(e.lifecycle_status, 'IN_DELIVERY') AS crm_lifecycle_status, "
        "COALESCE(a.account_id, '') AS account_id, COALESCE(e.engagement_id, '') AS engagement_id, "
        "COALESCE(e.standards_json, '[]') AS standards_json, COALESCE(p.output_dir, '') AS output_dir, "
        "CASE WHEN LOWER(COALESCE(p.status, '')) LIKE 'completed%' OR UPPER(COALESCE(e.lifecycle_status, '')) = 'COMPLETED' THEN 1 ELSE 0 END AS is_completed, "
        "substr(COALESCE(NULLIF(p.created_at, ''), p.updated_at, ''), 1, 7) AS year_month, p.created_at, p.updated_at "
        "FROM client_projects p LEFT JOIN crm_engagements e ON e.delivery_task_id = p.task_id "
        "LEFT JOIN crm_accounts a ON a.account_id = e.customer_id"
    )


def _build_monthly_trend_view_sql() -> str:
    return (
        "SELECT year_month, COUNT(*) AS sessions_count, "
        "SUM(CASE WHEN UPPER(lifecycle_status) IN ('AGREED_FINAL','CONTRACTED','PROJECT_ACTIVE','HANDED_OFF_TO_DELIVERY','COMPLETED') THEN 1 ELSE 0 END) AS contracted_count, "
        "ROUND(COALESCE(SUM(total_vnd), 0.0), 2) AS quoted_vnd, "
        "ROUND(COALESCE(SUM(CASE WHEN UPPER(lifecycle_status) IN ('AGREED_FINAL','CONTRACTED','PROJECT_ACTIVE','HANDED_OFF_TO_DELIVERY','COMPLETED') THEN total_vnd ELSE 0.0 END), 0.0), 2) AS contracted_vnd, "
        "ROUND(COALESCE(AVG(discount_pct), 0.0), 2) AS avg_discount_pct "
        "FROM v_crm_sales_pipeline_fact WHERE year_month != '' GROUP BY year_month ORDER BY year_month ASC"
    )


def _build_standards_view_sql(is_postgres: bool) -> str:
    cond = (
        "UPPER(e.lifecycle_status) IN ('CONTRACTED','IN_DELIVERY','COMPLETED') "
        "OR UPPER(COALESCE(s.lifecycle_status, '')) IN ('AGREED_FINAL','CONTRACTED','PROJECT_ACTIVE','HANDED_OFF_TO_DELIVERY','COMPLETED')"
    )
    if is_postgres:
        return (
            f"SELECT TRIM(std_val) AS standard_name, COUNT(*) AS total_deals, "
            f"SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) AS contracted_deals, "
            "ROUND(COALESCE(SUM(COALESCE(s.total_vnd, 0.0)), 0.0)::numeric, 2) AS total_vnd, "
            f"ROUND(CASE WHEN COUNT(*) > 0 THEN (100.0 * SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) / COUNT(*)) ELSE 0.0 END::numeric, 2) AS win_rate_pct "
            "FROM crm_engagements e CROSS JOIN LATERAL jsonb_array_elements_text("
            "CASE WHEN e.standards_json ~ '^\\s*\\[' THEN e.standards_json::jsonb ELSE '[]'::jsonb END) AS std_val "
            "LEFT JOIN v_crm_sales_pipeline_fact s ON s.engagement_id = e.engagement_id "
            "WHERE TRIM(std_val) != '' GROUP BY TRIM(std_val) ORDER BY total_deals DESC, total_vnd DESC"
        )
    return (
        f"SELECT TRIM(CAST(je.value AS TEXT)) AS standard_name, COUNT(*) AS total_deals, "
        f"SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) AS contracted_deals, "
        "ROUND(COALESCE(SUM(COALESCE(s.total_vnd, 0.0)), 0.0), 2) AS total_vnd, "
        f"ROUND(CASE WHEN COUNT(*) > 0 THEN (100.0 * SUM(CASE WHEN {cond} THEN 1 ELSE 0 END) / COUNT(*)) ELSE 0.0 END, 2) AS win_rate_pct "
        "FROM crm_engagements e JOIN json_each(CASE WHEN json_valid(e.standards_json) THEN e.standards_json ELSE '[]' END) AS je "
        "LEFT JOIN v_crm_sales_pipeline_fact s ON s.engagement_id = e.engagement_id "
        "WHERE TRIM(CAST(je.value AS TEXT)) != '' GROUP BY TRIM(CAST(je.value AS TEXT)) ORDER BY total_deals DESC, total_vnd DESC"
    )


def ensure_crm_analytics_views(db: DualDatabaseAdapter) -> list[str]:
    """Create or refresh the 5 CRM SSOT BI views safely across SQLite and PostgreSQL."""
    ensure_crm_360_schema(db)
    db.ensure_column("crm_engagements", "provider_org_code", "TEXT NOT NULL DEFAULT ''")
    db.ensure_column("crm_engagements", "partner_org_code", "TEXT NOT NULL DEFAULT ''")
    db.ensure_column("crm_engagements", "is_joint_venture", "INTEGER NOT NULL DEFAULT 0")
    has_sales = _table_exists(db, "sales_sessions")
    has_delivery = _table_exists(db, "client_projects")
    has_companies = _table_exists(db, "sales_companies")
    view_defs: tuple[tuple[str, str], ...] = (
        ("v_crm_account_360_summary", _build_account_360_view_sql(has_sales, has_delivery)),
        ("v_crm_sales_pipeline_fact", _build_sales_pipeline_view_sql(has_sales, has_companies)),
        ("v_crm_delivery_performance_fact", _build_delivery_view_sql(has_delivery)),
        ("v_crm_monthly_revenue_trend", _build_monthly_trend_view_sql()),
        ("v_crm_standards_strength_fact", _build_standards_view_sql(db.is_postgres)),
    )
    with db.connect() as conn:
        cur = conn.cursor()
        for view_name, select_sql in view_defs:
            if db.is_postgres:
                stmt_sql = f"CREATE OR REPLACE VIEW {view_name} AS {select_sql}"
                cur.execute(stmt_sql)
            else:
                drop_sql = f"DROP VIEW IF EXISTS {view_name}"
                create_sql = f"CREATE VIEW {view_name} AS {select_sql}"
                cur.execute(drop_sql)
                cur.execute(create_sql)
    return list(ANALYTICS_VIEW_NAMES)


def _assert_analytics_access(principal: AuthPrincipal | None) -> AuthPrincipal:
    if principal is None:
        raise PermissionError("Tu choi truy cap Analytics: thieu thong tin xac thuc.")
    perms = principal.permissions
    if principal.is_admin or perms.can_use_sales or perms.can_use_delivery:
        return principal
    raise PermissionError("Tai khoan khong co quyen Sales hoac Delivery de xem Analytics.")


def _principal_scope_keys(principal: AuthPrincipal) -> set[str]:
    keys = {str(principal.user_id or "").strip()}
    for item in principal.allowed_owner_ids:
        clean = str(item or "").strip()
        if clean and clean != "*":
            keys.add(clean)
    return {k for k in keys if k}


def _parse_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        items = raw
    else:
        try:
            parsed = json.loads(str(raw or "[]"))
            items = parsed if isinstance(parsed, list) else []
        except (TypeError, ValueError):
            items = []
    return [normalize_nfc(x) for x in items if normalize_nfc(x)]


def _is_contracted_sales(lifecycle_status: str, crm_lifecycle_status: str = "") -> bool:
    return (
        normalize_nfc(lifecycle_status).upper() in _CONTRACTED_SALES_STAGES
        or normalize_nfc(crm_lifecycle_status).upper() in _CONTRACTED_CRM_STAGES
    )


def _matches_filters(year_month: str, created_at: str, owner_id: str, expert_id: str, year: str, owner_filter: str) -> bool:
    clean_y = normalize_nfc(year)
    if clean_y and not (str(year_month or "").startswith(clean_y) or str(created_at or "").startswith(clean_y)):
        return False
    clean_o = normalize_nfc(owner_filter)
    if clean_o and owner_id != clean_o and expert_id != clean_o:
        return False
    return True


def _authorized_account_ids(db: DualDatabaseAdapter, principal: AuthPrincipal, scope_keys: set[str]) -> set[str]:
    if principal.is_admin:
        return {str(r[0]) for r in db.fetchall("SELECT account_id FROM crm_accounts")}
    allowed: set[str] = set()
    rows = db.fetchall("SELECT account_id, owner_id, assigned_expert_ids_json FROM crm_accounts")
    eng_expert_accounts: set[str] = set()
    if scope_keys:
        sorted_keys = sorted(scope_keys)
        placeholders = ", ".join("?" for _ in sorted_keys)
        sql_stmt = f"SELECT DISTINCT customer_id FROM crm_engagements WHERE assigned_expert_id != '' AND assigned_expert_id IN ({placeholders})"
        eng_expert_accounts = {str(r[0]) for r in db.fetchall(sql_stmt, tuple(sorted_keys))}
    for acc_id, owner_id, exp_json in rows:
        aid = str(acc_id)
        if str(owner_id or "").strip() in principal.allowed_owner_ids:
            allowed.add(aid)
        elif aid in eng_expert_accounts or any(e in scope_keys for e in _parse_json_list(exp_json)):
            allowed.add(aid)
        else:
            grant = get_effective_resource_grant(db, principal, "CRM_ENGAGEMENT", aid)
            if grant is not None and (grant["can_read"] or grant["can_write"]):
                allowed.add(aid)
    return allowed


def _is_record_authorized(
    principal: AuthPrincipal,
    scope_keys: set[str],
    authorized_accounts: set[str],
    *,
    owner_id: str = "",
    assigned_expert_id: str = "",
    account_id: str = "",
) -> bool:
    if principal.is_admin:
        return True
    if owner_id and owner_id in principal.allowed_owner_ids:
        return True
    if assigned_expert_id and assigned_expert_id in scope_keys:
        return True
    return bool(account_id and account_id in authorized_accounts)


def _row_to_account_dict(r: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "account_id": _s(r[0]), "account_code": _s(r[1]), "tax_code": _s(r[2]), "short_name": _s(r[3]),
        "company_name": _s(r[4]), "industry_sector": _s(r[5]), "address": _s(r[6]), "owner_id": _s(r[7]),
        "status": _s(r[8], "ACTIVE"), "sales_company_key": _s(r[9]), "local_root_path": _s(r[10]),
        "drive_root_folder_id": _s(r[11]), "created_at": _s(r[12]), "updated_at": _s(r[13]),
        "contacts_count": _i(r[14]), "engagements_count": _i(r[15]), "sales_sessions_count": _i(r[16]),
        "delivery_projects_count": _i(r[17]), "total_quoted_vnd": _f(r[18]), "contracted_vnd": _f(r[19]),
        "workspace_folders_count": _i(r[20]), "workspace_files_count": _i(r[21]), "activity_logs_count": _i(r[22]),
    }


def _row_to_sale_dict(r: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "session_id": _s(r[0]), "owner_id": _s(r[1]), "company_key": _s(r[2]), "company_name": _s(r[3]),
        "tax_code": _s(r[4]), "industry_key": _s(r[5]), "scale_tier": _s(r[6]), "lifecycle_status": _s(r[7]),
        "crm_lifecycle_status": _s(r[8]), "discount_pct": _f(r[9]), "total_vnd": _f(r[10]),
        "linked_delivery_task_id": _s(r[11]), "account_id": _s(r[12]), "engagement_id": _s(r[13]),
        "assigned_expert_id": _s(r[14]), "standards": _parse_json_list(r[15]), "year_month": _s(r[16]),
        "created_at": _s(r[17]), "updated_at": _s(r[18]),
        "provider_org_code": _s(r[19] if len(r) > 19 else "", "ISOCERT").upper() or "ISOCERT",
        "partner_org_code": _s(r[20] if len(r) > 20 else "").upper(),
        "is_joint_venture": bool(_i(r[21] if len(r) > 21 else 0)),
    }


def _row_to_delivery_dict(r: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "task_id": _s(r[0]), "company_name": _s(r[1]), "tax_code": _s(r[2]), "owner_id": _s(r[3]),
        "assigned_expert_id": _s(r[4]), "project_status": _s(r[5]), "hitl_stage": _s(r[6], "NONE"),
        "crm_lifecycle_status": _s(r[7], "IN_DELIVERY"), "account_id": _s(r[8]), "engagement_id": _s(r[9]),
        "standards": _parse_json_list(r[10]), "output_dir": _s(r[11]), "is_completed": _i(r[12]),
        "year_month": _s(r[13]), "created_at": _s(r[14]), "updated_at": _s(r[15]),
    }


def _aggregate_monthly_trend(sales_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    for row in sales_rows:
        ym = _s(row.get("year_month"), "UNKNOWN")
        b = buckets.setdefault(ym, {"year_month": ym, "sessions_count": 0, "contracted_count": 0, "quoted_vnd": 0.0, "contracted_vnd": 0.0, "_disc": 0.0})
        b["sessions_count"] += 1
        vnd = float(row.get("total_vnd") or 0.0)
        b["quoted_vnd"] += vnd
        b["_disc"] += float(row.get("discount_pct") or 0.0)
        if _is_contracted_sales(str(row.get("lifecycle_status") or ""), str(row.get("crm_lifecycle_status") or "")):
            b["contracted_count"] += 1
            b["contracted_vnd"] += vnd
    return [
        {
            "year_month": ym,
            "sessions_count": buckets[ym]["sessions_count"],
            "contracted_count": buckets[ym]["contracted_count"],
            "quoted_vnd": round(buckets[ym]["quoted_vnd"], 2),
            "contracted_vnd": round(buckets[ym]["contracted_vnd"], 2),
            "avg_discount_pct": round(buckets[ym]["_disc"] / buckets[ym]["sessions_count"], 2) if buckets[ym]["sessions_count"] else 0.0,
        }
        for ym in sorted(buckets)
    ]


def _aggregate_standards_strength(engagements: list[dict[str, Any]], sales_by_eng: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    for eng in engagements:
        sale = sales_by_eng.get(eng["engagement_id"]) or {}
        is_contracted = eng["lifecycle_status"] in _CONTRACTED_CRM_STAGES or str(sale.get("lifecycle_status") or "").upper() in _CONTRACTED_SALES_STAGES
        deal_vnd = float(sale.get("total_vnd") or 0.0)
        for std in eng["standards"]:
            b = buckets.setdefault(std, {"standard_name": std, "total_deals": 0, "contracted_deals": 0, "total_vnd": 0.0})
            b["total_deals"] += 1
            b["contracted_deals"] += 1 if is_contracted else 0
            b["total_vnd"] += deal_vnd
    out = [
        {
            **b,
            "total_vnd": round(b["total_vnd"], 2),
            "win_rate_pct": round(100.0 * b["contracted_deals"] / b["total_deals"], 2) if b["total_deals"] > 0 else 0.0,
        }
        for b in buckets.values()
    ]
    out.sort(key=lambda r: (-r["total_deals"], -r["contracted_deals"], -r["total_vnd"], r["standard_name"]))
    return out


def _aggregate_industry_strength(accounts: list[dict[str, Any]], sales_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    acc_ind = {a["account_id"]: (a["industry_sector"] or "Chưa phân loại") for a in accounts}
    for acc in accounts:
        ind = acc["industry_sector"] or "Chưa phân loại"
        b = buckets.setdefault(ind, {"industry_key": ind, "accounts_count": 0, "sessions_count": 0, "total_vnd": 0.0})
        b["accounts_count"] += 1
    for s in sales_rows:
        ind = str(s.get("industry_key") or "").strip() or acc_ind.get(str(s.get("account_id") or ""), "Chưa phân loại")
        b = buckets.setdefault(ind, {"industry_key": ind, "accounts_count": 0, "sessions_count": 0, "total_vnd": 0.0})
        b["sessions_count"] += 1
        b["total_vnd"] += float(s.get("total_vnd") or 0.0)
    out = [{**b, "total_vnd": round(b["total_vnd"], 2)} for b in buckets.values()]
    out.sort(key=lambda r: (-r["total_vnd"], -r["sessions_count"], -r["accounts_count"], r["industry_key"]))
    return out


def _aggregate_expert_performance(engagements: list[dict[str, Any]], delivery_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}

    def _slot(actor: str) -> dict[str, Any]:
        key = actor or "unassigned"
        return buckets.setdefault(key, {
            "expert_or_owner_id": key, "projects_total": 0, "projects_completed": 0,
            "hitl1_count": 0, "hitl2_count": 0, "hitl3_count": 0, "engagements_total": 0,
        })

    for eng in engagements:
        slot = _slot(eng["assigned_expert_id"] or eng["owner_id"])
        slot["engagements_total"] += 1
        if eng["hitl_stage"] == "HITL_1_PLAN":
            slot["hitl1_count"] += 1
        elif eng["hitl_stage"] == "HITL_2_DOCS":
            slot["hitl2_count"] += 1
        elif eng["hitl_stage"] == "HITL_3_FORMS":
            slot["hitl3_count"] += 1
    for proj in delivery_rows:
        slot = _slot(str(proj.get("assigned_expert_id") or proj.get("owner_id") or ""))
        slot["projects_total"] += 1
        slot["projects_completed"] += 1 if int(proj.get("is_completed") or 0) == 1 else 0
    out = [
        {**b, "completion_rate_pct": round(100.0 * b["projects_completed"] / b["projects_total"], 2) if b["projects_total"] > 0 else 0.0}
        for b in buckets.values()
    ]
    out.sort(key=lambda r: (-r["projects_total"], -r["engagements_total"], r["expert_or_owner_id"]))
    return out


def _aggregate_by_organization(engagements: list[dict[str, Any]], sales_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}

    def _slot(org_code: str) -> dict[str, Any]:
        code = _s(org_code, "ISOCERT").upper() or "ISOCERT"
        return buckets.setdefault(code, {
            "org_code": code, "engagements_count": 0, "sessions_count": 0,
            "contracted_count": 0, "joint_venture_count": 0, "quoted_vnd": 0.0, "contracted_vnd": 0.0,
        })

    for eng in engagements:
        slot = _slot(str(eng.get("provider_org_code") or "ISOCERT"))
        slot["engagements_count"] += 1
        if eng.get("is_joint_venture"):
            slot["joint_venture_count"] += 1
            if eng.get("partner_org_code"):
                p_slot = _slot(str(eng["partner_org_code"]))
                p_slot["engagements_count"] += 1
                p_slot["joint_venture_count"] += 1
    for s in sales_rows:
        slot = _slot(str(s.get("provider_org_code") or "ISOCERT"))
        slot["sessions_count"] += 1
        vnd = float(s.get("total_vnd") or 0.0)
        slot["quoted_vnd"] += vnd
        if _is_contracted_sales(str(s.get("lifecycle_status") or ""), str(s.get("crm_lifecycle_status") or "")):
            slot["contracted_count"] += 1
            slot["contracted_vnd"] += vnd
    out = [
        {**b, "quoted_vnd": round(b["quoted_vnd"], 2), "contracted_vnd": round(b["contracted_vnd"], 2)}
        for b in buckets.values()
    ]
    out.sort(key=lambda r: (-r["contracted_vnd"], -r["quoted_vnd"], -r["engagements_count"], r["org_code"]))
    return out


def _aggregate_lifecycle_funnel(engagements: list[dict[str, Any]], sales_by_eng: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    counts = {stage: 0 for stage in _FUNNEL_STAGES}
    totals = {stage: 0.0 for stage in _FUNNEL_STAGES}
    for eng in engagements:
        stage = eng["lifecycle_status"] if eng["lifecycle_status"] in counts else "LEAD"
        counts[stage] += 1
        totals[stage] += float((sales_by_eng.get(eng["engagement_id"]) or {}).get("total_vnd") or 0.0)
    return [{"stage": st, "count": counts[st], "total_vnd": round(totals[st], 2)} for st in _FUNNEL_STAGES]


class CrmAnalyticsService:
    """RBAC-enforced SQL/BI analytics and export service for CRM SSOT."""

    def __init__(self, db: DualDatabaseAdapter | None = None) -> None:
        self.db = db or DualDatabaseAdapter()
        ensure_crm_analytics_views(self.db)

    def _load_scoped_accounts(self, principal: AuthPrincipal, authorized_ids: set[str], *, year: str = "", owner_filter: str = "") -> list[dict[str, Any]]:
        rows = self.db.fetchall("SELECT * FROM v_crm_account_360_summary ORDER BY updated_at DESC")
        out: list[dict[str, Any]] = []
        for r in rows:
            item = _row_to_account_dict(r)
            if not principal.is_admin and item["account_id"] not in authorized_ids:
                continue
            if _matches_filters("", item["created_at"], item["owner_id"], "", year, owner_filter):
                out.append(item)
        return out

    def _load_scoped_sales(self, principal: AuthPrincipal, scope_keys: set[str], authorized_ids: set[str], *, year: str = "", owner_filter: str = "") -> list[dict[str, Any]]:
        rows = self.db.fetchall("SELECT * FROM v_crm_sales_pipeline_fact ORDER BY updated_at DESC")
        out: list[dict[str, Any]] = []
        for r in rows:
            item = _row_to_sale_dict(r)
            if not _is_record_authorized(principal, scope_keys, authorized_ids, owner_id=item["owner_id"], assigned_expert_id=item["assigned_expert_id"], account_id=item["account_id"]):
                continue
            if _matches_filters(item["year_month"], item["created_at"], item["owner_id"], item["assigned_expert_id"], year, owner_filter):
                out.append(item)
        return out

    def _load_scoped_delivery(self, principal: AuthPrincipal, scope_keys: set[str], authorized_ids: set[str], *, year: str = "", owner_filter: str = "") -> list[dict[str, Any]]:
        rows = self.db.fetchall("SELECT * FROM v_crm_delivery_performance_fact ORDER BY updated_at DESC")
        out: list[dict[str, Any]] = []
        for r in rows:
            item = _row_to_delivery_dict(r)
            if not _is_record_authorized(principal, scope_keys, authorized_ids, owner_id=item["owner_id"], assigned_expert_id=item["assigned_expert_id"], account_id=item["account_id"]):
                continue
            if _matches_filters(item["year_month"], item["created_at"], item["owner_id"], item["assigned_expert_id"], year, owner_filter):
                out.append(item)
        return out

    def _load_scoped_engagements(self, principal: AuthPrincipal, scope_keys: set[str], authorized_ids: set[str], *, year: str = "", owner_filter: str = "") -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            "SELECT engagement_id, customer_id, standards_json, sales_session_id, delivery_task_id, "
            "hitl_stage, lifecycle_status, owner_id, assigned_expert_id, created_at, "
            "COALESCE(provider_org_code, 'ISOCERT'), COALESCE(partner_org_code, ''), COALESCE(is_joint_venture, 0) "
            "FROM crm_engagements ORDER BY updated_at DESC"
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            aid, oid, exp, cat = _s(r[1]), _s(r[7]), _s(r[8]), _s(r[9])
            if not _is_record_authorized(principal, scope_keys, authorized_ids, owner_id=oid, assigned_expert_id=exp, account_id=aid):
                continue
            if _matches_filters("", cat, oid, exp, year, owner_filter):
                out.append({
                    "engagement_id": _s(r[0]), "account_id": aid, "standards": _parse_json_list(r[2]),
                    "sales_session_id": _s(r[3]), "delivery_task_id": _s(r[4]),
                    "hitl_stage": _s(r[5], "NONE").upper(), "lifecycle_status": _s(r[6], "LEAD").upper(),
                    "owner_id": oid, "assigned_expert_id": exp,
                    "provider_org_code": _s(r[10], "ISOCERT").upper() or "ISOCERT",
                    "partner_org_code": _s(r[11]).upper(),
                    "is_joint_venture": bool(_i(r[12])),
                })
        return out

    def _count_scoped_files(self, principal: AuthPrincipal, authorized_ids: set[str]) -> int:
        if principal.is_admin:
            return _i((self.db.fetchone("SELECT COUNT(*) FROM crm_workspace_files WHERE is_deleted = 0") or (0,))[0])
        if not authorized_ids:
            return 0
        placeholders = ", ".join("?" for _ in sorted(authorized_ids))
        sql_stmt = f"SELECT COUNT(*) FROM crm_workspace_files WHERE is_deleted = 0 AND account_id IN ({placeholders})"
        return _i((self.db.fetchone(sql_stmt, tuple(sorted(authorized_ids))) or (0,))[0])

    def get_executive_overview(self, principal: AuthPrincipal | None, *, year: str = "", owner_filter: str = "") -> dict[str, Any]:
        """Return RBAC-scoped executive KPIs, monthly trend, standards, industries, experts, and funnel."""
        auth = _assert_analytics_access(principal)
        ensure_crm_analytics_views(self.db)
        scope_keys = _principal_scope_keys(auth)
        authorized_ids = _authorized_account_ids(self.db, auth, scope_keys)
        accounts = self._load_scoped_accounts(auth, authorized_ids, year=year, owner_filter=owner_filter)
        sales_rows = self._load_scoped_sales(auth, scope_keys, authorized_ids, year=year, owner_filter=owner_filter)
        delivery_rows = self._load_scoped_delivery(auth, scope_keys, authorized_ids, year=year, owner_filter=owner_filter)
        engagements = self._load_scoped_engagements(auth, scope_keys, authorized_ids, year=year, owner_filter=owner_filter)

        sales_by_eng = {str(s["engagement_id"]): s for s in sales_rows if s.get("engagement_id")}
        monthly_trend = _aggregate_monthly_trend(sales_rows)
        standards_strength = _aggregate_standards_strength(engagements, sales_by_eng)
        total_sessions = len(sales_rows)
        contracted_rows = [s for s in sales_rows if _is_contracted_sales(str(s["lifecycle_status"]), str(s["crm_lifecycle_status"]))]
        peak_month = max(monthly_trend, key=lambda m: (m["contracted_vnd"], m["quoted_vnd"], m["sessions_count"]))["year_month"] if monthly_trend else ""
        return {
            "kpis": {
                "total_accounts": len(accounts),
                "total_engagements": len(engagements),
                "total_sales_sessions": total_sessions,
                "total_quoted_vnd": round(sum(float(s["total_vnd"]) for s in sales_rows), 2),
                "contracted_vnd": round(sum(float(s["total_vnd"]) for s in contracted_rows), 2),
                "win_rate_pct": round(100.0 * len(contracted_rows) / total_sessions, 2) if total_sessions else 0.0,
                "avg_discount_pct": round(sum(float(s["discount_pct"]) for s in sales_rows) / total_sessions, 2) if total_sessions else 0.0,
                "delivery_total": len(delivery_rows),
                "delivery_completed": sum(1 for d in delivery_rows if int(d.get("is_completed") or 0) == 1),
                "workspace_files_count": self._count_scoped_files(auth, authorized_ids),
                "peak_month": str(peak_month),
                "top_standard": str(standards_strength[0]["standard_name"]) if standards_strength else "",
            },
            "monthly_trend": monthly_trend,
            "standards_strength": standards_strength,
            "industry_strength": _aggregate_industry_strength(accounts, sales_rows),
            "expert_performance": _aggregate_expert_performance(engagements, delivery_rows),
            "by_organization": _aggregate_by_organization(engagements, sales_rows),
            "lifecycle_funnel": _aggregate_lifecycle_funnel(engagements, sales_by_eng),
        }

    def export_analytics_dataset(self, principal: AuthPrincipal | None, *, dataset: str, fmt: str = "csv") -> tuple[bytes, str, str]:
        """Export an RBAC-scoped analytics dataset as UTF-8-BOM CSV (Excel-safe) or JSON."""
        auth = _assert_analytics_access(principal)
        clean_dataset = normalize_nfc(dataset).lower()
        clean_fmt = normalize_nfc(fmt).lower() or "csv"
        if clean_dataset not in VALID_EXPORT_DATASETS:
            raise ValueError(f"Dataset khong hop le: {dataset!r}")
        if clean_fmt not in {"csv", "json"}:
            raise ValueError(f"Dinh dang export khong hop le: {fmt!r}")
        ensure_crm_analytics_views(self.db)
        scope_keys = _principal_scope_keys(auth)
        authorized_ids = _authorized_account_ids(self.db, auth, scope_keys)

        rows: list[dict[str, Any]]
        if clean_dataset == "accounts_360":
            rows = self._load_scoped_accounts(auth, authorized_ids)
        elif clean_dataset == "sales_pipeline":
            rows = self._load_scoped_sales(auth, scope_keys, authorized_ids)
            for row in rows:
                row["standards"] = ", ".join(row.get("standards") or [])
        elif clean_dataset == "delivery_performance":
            rows = self._load_scoped_delivery(auth, scope_keys, authorized_ids)
            for row in rows:
                row["standards"] = ", ".join(row.get("standards") or [])
        elif clean_dataset == "monthly_trend":
            rows = _aggregate_monthly_trend(self._load_scoped_sales(auth, scope_keys, authorized_ids))
        else:
            rows = list(self.get_executive_overview(auth)["standards_strength"])

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
        if clean_fmt == "json":
            return json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8"), "application/json; charset=utf-8", f"crm_{clean_dataset}_{stamp}.json"
        buf = io.StringIO()
        if rows:
            writer = csv.DictWriter(buf, fieldnames=list(rows[0].keys()))
            writer.writeheader()
            writer.writerows(rows)
        return buf.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8", f"crm_{clean_dataset}_{stamp}.csv"

    def list_sql_views_catalog(self, principal: AuthPrincipal | None) -> list[dict[str, Any]]:
        """Return metadata and ready-to-run SQL queries for all 5 BI views."""
        _assert_analytics_access(principal)
        ensure_crm_analytics_views(self.db)
        return [
            {
                "view_name": "v_crm_account_360_summary",
                "description_vi": "Tổng hợp Khách hàng 360: MST, Sales sessions, Delivery projects, doanh thu và hồ sơ Workspace.",
                "columns": ["account_id", "account_code", "tax_code", "short_name", "company_name", "industry_sector", "owner_id", "status", "contacts_count", "engagements_count", "sales_sessions_count", "delivery_projects_count", "total_quoted_vnd", "contracted_vnd", "workspace_folders_count", "workspace_files_count", "activity_logs_count"],
                "sample_sql": "SELECT account_code, company_name, tax_code, sales_sessions_count, delivery_projects_count, contracted_vnd FROM v_crm_account_360_summary ORDER BY contracted_vnd DESC LIMIT 50;",
            },
            {
                "view_name": "v_crm_sales_pipeline_fact",
                "description_vi": "Fact table Phễu Sales: trạng thái báo giá/hợp đồng, chiết khấu, doanh thu VND và liên kết Delivery.",
                "columns": ["session_id", "owner_id", "company_key", "company_name", "tax_code", "industry_key", "scale_tier", "lifecycle_status", "crm_lifecycle_status", "discount_pct", "total_vnd", "linked_delivery_task_id", "account_id", "engagement_id", "assigned_expert_id", "standards_json", "year_month"],
                "sample_sql": "SELECT session_id, company_name, lifecycle_status, total_vnd, discount_pct, year_month FROM v_crm_sales_pipeline_fact ORDER BY updated_at DESC LIMIT 50;",
            },
            {
                "view_name": "v_crm_delivery_performance_fact",
                "description_vi": "Fact table Triển khai Delivery: tiến độ HITL #1-#3, chuyên gia phụ trách và tỷ lệ hoàn thành.",
                "columns": ["task_id", "company_name", "tax_code", "owner_id", "assigned_expert_id", "project_status", "hitl_stage", "crm_lifecycle_status", "account_id", "engagement_id", "standards_json", "output_dir", "is_completed", "year_month"],
                "sample_sql": "SELECT task_id, company_name, assigned_expert_id, hitl_stage, is_completed FROM v_crm_delivery_performance_fact ORDER BY updated_at DESC LIMIT 50;",
            },
            {
                "view_name": "v_crm_monthly_revenue_trend",
                "description_vi": "Xu hướng doanh thu & tỷ lệ chốt theo tháng (YYYY-MM) cho biểu đồ BI.",
                "columns": ["year_month", "sessions_count", "contracted_count", "quoted_vnd", "contracted_vnd", "avg_discount_pct"],
                "sample_sql": "SELECT * FROM v_crm_monthly_revenue_trend ORDER BY year_month ASC;",
            },
            {
                "view_name": "v_crm_standards_strength_fact",
                "description_vi": "Thế mạnh tiêu chuẩn ISO: số lượng deal, số deal đã ký hợp đồng, tổng doanh thu VND và win rate.",
                "columns": ["standard_name", "total_deals", "contracted_deals", "total_vnd", "win_rate_pct"],
                "sample_sql": "SELECT * FROM v_crm_standards_strength_fact ORDER BY total_deals DESC, total_vnd DESC;",
            },
        ]
