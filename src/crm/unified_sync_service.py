"""Unified SSOT Sync & Idempotent Backfill Engine for CRM Khach hang 360."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import time
from typing import Any, Mapping
from uuid import uuid4

import yaml

from src.core.settings import PROJECT_ROOT
from src.core.user_auth import AuthPrincipal, normalize_permissions_for_role
from src.crm.analytics_service import ensure_crm_analytics_views
from src.crm.capability_service import ensure_registry_ready, normalize_nfc
from src.crm.crm_service import (
    CrmAccountRecord,
    CrmService,
    _mirror_account_to_crm_customer,
    _row_to_account,
    assert_account_access,
    ensure_crm_360_schema,
    normalize_tax_code,
)
from src.crm.pricing_service import encode_item_meta
from src.crm.workspace_drive_service import WorkspaceDriveService
from src.knowledge.db_adapter import DualDatabaseAdapter

logger = logging.getLogger("iso_agent.crm_unified_sync")

_LOCAL_ONLY_NOOP_BACKEND: object = object()
_DELIVERY_LINKABLE_EXTS: frozenset[str] = frozenset({".docx", ".xlsx", ".zip"})

_SALES_TO_CRM_LIFECYCLE: dict[str, str] = {
    "LEAD": "LEAD",
    "DRAFT_DEMO": "QUOTED",
    "REFINING": "QUOTED",
    "QUOTED": "QUOTED",
    "PENDING_DISCOUNT_APPROVAL": "QUOTED",
    "AGREED_FINAL": "CONTRACTED",
    "CONTRACTED": "CONTRACTED",
    "PROJECT_ACTIVE": "IN_DELIVERY",
    "HANDED_OFF_TO_DELIVERY": "IN_DELIVERY",
    "COMPLETED": "COMPLETED",
    "ARCHIVED": "ARCHIVED",
}

_ACCOUNT_COLS_SQL = (
    "account_id, account_code, tax_code, short_name, company_name, industry_sector, "
    "address, website, owner_id, assigned_expert_ids_json, status, sales_company_key, "
    "drive_root_folder_id, drive_root_web_link, local_root_path, metadata_json, created_at, updated_at"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _first_str(*vals: Any) -> str:
    for val in vals:
        clean = normalize_nfc(val)
        if clean:
            return clean
    return ""


def _first_float(*vals: Any) -> float:
    for val in vals:
        if val not in (None, "", False):
            try:
                num = float(val)
                if num != 0.0:
                    return num
            except (TypeError, ValueError):
                continue
    return 0.0


def _parse_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(str(raw or "{}"))
        return dict(parsed) if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _parse_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        items = raw
    else:
        try:
            parsed = json.loads(str(raw or "[]"))
            items = parsed if isinstance(parsed, list) else []
        except (TypeError, ValueError):
            items = []
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        clean = normalize_nfc(item)
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean)
    return out


def _first_list(*vals: Any) -> list[str]:
    for val in vals:
        parsed = _parse_list(val)
        if parsed:
            return parsed
    return []


def _table_exists(db: DualDatabaseAdapter, table_name: str) -> bool:
    if db.is_postgres:
        return db.fetchone("SELECT 1 FROM information_schema.tables WHERE table_name = ? LIMIT 1", (table_name,)) is not None
    return db.fetchone("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1", (table_name,)) is not None


def _count_rows(db: DualDatabaseAdapter, table_name: str) -> int:
    if not _table_exists(db, table_name):
        return 0
    count_sql = f"SELECT COUNT(*) FROM {table_name}"
    return int((db.fetchone(count_sql) or (0,))[0] or 0)


def _resolve_preserved_owner(existing_owner: str, incoming_owner: str) -> str:
    ex = normalize_nfc(existing_owner)
    inc = normalize_nfc(incoming_owner)
    if ex and ex.lower() != "admin":
        return ex
    if inc and inc.lower() != "admin":
        return inc
    return ex or inc or "admin"


def _merge_non_destructive(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = dict(existing)
    for key, val in incoming.items():
        if val in (None, "", [], {}):
            continue
        cur = merged.get(key)
        if key == "learned_facts" and isinstance(val, list):
            merged[key] = _parse_list([*(cur if isinstance(cur, list) else []), *val])
        elif isinstance(cur, dict) and isinstance(val, dict):
            merged[key] = _merge_non_destructive(cur, val)
        elif cur in (None, "", [], {}):
            merged[key] = val
    return merged


def _make_local_ws(db: DualDatabaseAdapter, local_root: Path | None) -> WorkspaceDriveService:
    return WorkspaceDriveService(db, drive_client=_LOCAL_ONLY_NOOP_BACKEND, local_root=local_root)


def _make_internal_sync_principal(owner_id: str) -> AuthPrincipal:
    clean = normalize_nfc(owner_id) or "admin"
    return AuthPrincipal(
        user_id=clean, username=clean, display_name=clean, role="admin", telegram_user_id="",
        owner_keys=frozenset({clean, "admin"}), primary_owner_id=clean,
        permissions=normalize_permissions_for_role("admin", None),
    )


def _find_matching_account(
    db: DualDatabaseAdapter,
    *,
    tax_code: str,
    sales_company_key: str,
    company_name: str,
) -> CrmAccountRecord | None:
    norm_tax = normalize_tax_code(tax_code)
    if norm_tax:
        exact_sql = f"SELECT {_ACCOUNT_COLS_SQL} FROM crm_accounts WHERE tax_code = ? LIMIT 1"
        row = db.fetchone(exact_sql, (norm_tax,))
        if row is not None:
            return _row_to_account(row)
        scan_sql = f"SELECT {_ACCOUNT_COLS_SQL} FROM crm_accounts WHERE tax_code != ''"
        for cand in db.fetchall(scan_sql):
            acc = _row_to_account(cand)
            if normalize_tax_code(acc.tax_code) == norm_tax:
                return acc

    clean_key = normalize_nfc(sales_company_key)
    if clean_key:
        key_sql = f"SELECT {_ACCOUNT_COLS_SQL} FROM crm_accounts WHERE UPPER(sales_company_key) = UPPER(?) ORDER BY updated_at DESC LIMIT 1"
        row = db.fetchone(key_sql, (clean_key,))
        if row is not None:
            return _row_to_account(row)

    clean_name = normalize_nfc(company_name).lower()
    if clean_name:
        all_sql = f"SELECT {_ACCOUNT_COLS_SQL} FROM crm_accounts ORDER BY updated_at DESC"
        for cand in db.fetchall(all_sql):
            acc = _row_to_account(cand)
            if normalize_nfc(acc.company_name).lower() == clean_name:
                return acc
    return None


def _update_existing_account_ssot(
    db: DualDatabaseAdapter,
    existing: CrmAccountRecord,
    *,
    company_name: str,
    norm_tax: str,
    clean_key: str,
    industry_sector: str,
    address: str,
    owner_id: str,
    assigned_expert_id: str,
    metadata_patch: dict[str, Any] | None,
    overwrite_metadata_keys: dict[str, Any] | None,
) -> CrmAccountRecord:
    now = _now_iso()
    eff_owner = _resolve_preserved_owner(existing.owner_id, owner_id)
    experts = list(dict.fromkeys([x for x in [*existing.assigned_expert_ids, normalize_nfc(assigned_expert_id)] if x]))
    merged_meta = _merge_non_destructive(existing.metadata, metadata_patch or {})
    if overwrite_metadata_keys:
        merged_meta.update({k: v for k, v in overwrite_metadata_keys.items() if v is not None})
    db.execute(
        "UPDATE crm_accounts SET tax_code = ?, company_name = ?, industry_sector = ?, address = ?, "
        "owner_id = ?, assigned_expert_ids_json = ?, sales_company_key = ?, metadata_json = ?, updated_at = ? WHERE account_id = ?",
        (
            existing.tax_code or norm_tax,
            existing.company_name or company_name,
            normalize_nfc(industry_sector) or existing.industry_sector,
            normalize_nfc(address) or existing.address,
            eff_owner,
            json.dumps(experts, ensure_ascii=False),
            existing.sales_company_key or clean_key,
            json.dumps(merged_meta, ensure_ascii=False),
            now,
            existing.account_id,
        ),
    )
    select_sql = f"SELECT {_ACCOUNT_COLS_SQL} FROM crm_accounts WHERE account_id = ?"
    updated = _row_to_account(db.fetchone(select_sql, (existing.account_id,)))  # type: ignore[arg-type]
    _mirror_account_to_crm_customer(db, updated)
    return updated


def _upsert_crm_account_ssot(
    db: DualDatabaseAdapter,
    *,
    company_name: str,
    tax_code: str = "",
    sales_company_key: str = "",
    industry_sector: str = "",
    address: str = "",
    owner_id: str = "admin",
    assigned_expert_id: str = "",
    status: str = "ACTIVE",
    metadata_patch: dict[str, Any] | None = None,
    overwrite_metadata_keys: dict[str, Any] | None = None,
) -> tuple[CrmAccountRecord, bool]:
    norm_tax = normalize_tax_code(tax_code)
    clean_key = normalize_nfc(sales_company_key).upper()
    clean_name = _first_str(company_name, norm_tax, clean_key, "Doanh nghiệp ISO")
    existing = _find_matching_account(db, tax_code=norm_tax, sales_company_key=clean_key, company_name=clean_name)
    if existing is not None:
        return (
            _update_existing_account_ssot(
                db, existing, company_name=clean_name, norm_tax=norm_tax, clean_key=clean_key,
                industry_sector=industry_sector, address=address, owner_id=owner_id,
                assigned_expert_id=assigned_expert_id, metadata_patch=metadata_patch,
                overwrite_metadata_keys=overwrite_metadata_keys,
            ),
            False,
        )

    now = _now_iso()
    acc_id = f"CRM-ACC-{uuid4().hex[:8].upper()}"
    base_code = (norm_tax or clean_key or f"ACC-{uuid4().hex[:8].upper()}")[:40]
    acc_code = base_code if db.fetchone("SELECT 1 FROM crm_accounts WHERE account_code = ?", (base_code,)) is None else f"{base_code[:32]}_{uuid4().hex[:6].upper()}"
    meta = dict(metadata_patch or {})
    if overwrite_metadata_keys:
        meta.update({k: v for k, v in overwrite_metadata_keys.items() if v is not None})
    experts = [normalize_nfc(assigned_expert_id)] if normalize_nfc(assigned_expert_id) else []
    eff_status = status if status in {"LEAD", "ACTIVE", "INACTIVE", "ARCHIVED"} else "ACTIVE"
    db.execute(
        "INSERT INTO crm_accounts (account_id, account_code, tax_code, short_name, company_name, "
        "industry_sector, address, owner_id, assigned_expert_ids_json, status, sales_company_key, "
        "metadata_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            acc_id, acc_code, norm_tax, clean_name[:40], clean_name, normalize_nfc(industry_sector),
            normalize_nfc(address), _resolve_preserved_owner("", owner_id), json.dumps(experts, ensure_ascii=False),
            eff_status, clean_key, json.dumps(meta, ensure_ascii=False), now, now,
        ),
    )
    select_sql = f"SELECT {_ACCOUNT_COLS_SQL} FROM crm_accounts WHERE account_id = ?"
    created = _row_to_account(db.fetchone(select_sql, (acc_id,)))  # type: ignore[arg-type]
    _mirror_account_to_crm_customer(db, created)
    return created, True


def _map_sales_lifecycle(raw_status: str) -> str:
    return _SALES_TO_CRM_LIFECYCLE.get(normalize_nfc(raw_status).upper(), "QUOTED")


def _map_delivery_status(raw_status: str) -> tuple[str, str]:
    low = normalize_nfc(raw_status).lower()
    if low.startswith("completed") or low in {"handed_over", "done"}:
        return "HANDED_OVER", "COMPLETED"
    if "hitl_3" in low or "hitl-3" in low or "forms" in low:
        return "HITL_3_FORMS", "IN_DELIVERY"
    if "hitl_2" in low or "hitl-2" in low or low in {"working", "drafting", "docs_ready"}:
        return "HITL_2_DOCS", "IN_DELIVERY"
    return "HITL_1_PLAN", "IN_DELIVERY"


def _upsert_engagement_ssot(
    db: DualDatabaseAdapter,
    *,
    account: CrmAccountRecord,
    business_line: str = "CONSULTING",
    standards: list[str] | None = None,
    sales_session_id: str = "",
    delivery_task_id: str = "",
    hitl_stage: str = "NONE",
    lifecycle_status: str = "QUOTED",
    assigned_expert_id: str = "",
    local_folder_path: str = "",
    provider_org_code: str = "",
    partner_org_code: str = "",
    is_joint_venture: bool = False,
) -> str:
    db.ensure_column("crm_engagements", "provider_org_code", "TEXT NOT NULL DEFAULT ''")
    db.ensure_column("crm_engagements", "partner_org_code", "TEXT NOT NULL DEFAULT ''")
    db.ensure_column("crm_engagements", "is_joint_venture", "INTEGER NOT NULL DEFAULT 0")
    clean_sales, clean_deliv, clean_exp = normalize_nfc(sales_session_id), normalize_nfc(delivery_task_id), normalize_nfc(assigned_expert_id)
    clean_p_org = normalize_nfc(provider_org_code).upper()
    clean_j_org = normalize_nfc(partner_org_code).upper()
    jv_int = 1 if (is_joint_venture and clean_j_org) else 0
    cols_sql = "engagement_id, standards_json, sales_session_id, delivery_task_id, hitl_stage, lifecycle_status, assigned_expert_id, local_folder_path, COALESCE(provider_org_code, ''), COALESCE(partner_org_code, ''), COALESCE(is_joint_venture, 0)"
    existing = db.fetchone(f"SELECT {cols_sql} FROM crm_engagements WHERE delivery_task_id = ? LIMIT 1", (clean_deliv,)) if clean_deliv else None
    if existing is None and clean_sales:
        existing = db.fetchone(f"SELECT {cols_sql} FROM crm_engagements WHERE sales_session_id = ? LIMIT 1", (clean_sales,))

    now = _now_iso()
    clean_stds = _parse_list(standards or [])
    if existing is not None:
        eng_id = str(existing[0])
        merged_stds = _parse_list([*_parse_list(existing[1]), *clean_stds])
        db.execute(
            "UPDATE crm_engagements SET customer_id = ?, standards_json = ?, sales_session_id = ?, delivery_task_id = ?, "
            "hitl_stage = ?, lifecycle_status = ?, owner_id = ?, assigned_expert_id = ?, local_folder_path = ?, "
            "provider_org_code = ?, partner_org_code = ?, is_joint_venture = ?, updated_at = ? WHERE engagement_id = ?",
            (
                account.account_id, json.dumps(merged_stds, ensure_ascii=False),
                clean_sales or str(existing[2] or ""), clean_deliv or str(existing[3] or ""),
                hitl_stage if hitl_stage != "NONE" else str(existing[4] or "NONE"),
                lifecycle_status or str(existing[5] or "QUOTED"),
                account.owner_id, clean_exp or str(existing[6] or ""), local_folder_path or str(existing[7] or ""),
                clean_p_org or str(existing[8] or ""), clean_j_org or str(existing[9] or ""),
                jv_int if clean_j_org else int(existing[10] or 0), now, eng_id,
            ),
        )
        return eng_id

    eng_id = f"CRM-E-{uuid4().hex[:8].upper()}"
    eng_code = f"{account.account_code[:24]}_{business_line}_{uuid4().hex[:6].upper()}"
    db.execute(
        "INSERT INTO crm_engagements (engagement_id, customer_id, engagement_code, service_type, activity_group, "
        "standards_json, sales_session_id, delivery_task_id, hitl_stage, lifecycle_status, owner_id, assigned_expert_id, "
        "local_folder_path, provider_org_code, partner_org_code, is_joint_venture, sync_status, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)",
        (
            eng_id, account.account_id, eng_code, business_line, business_line,
            json.dumps(clean_stds, ensure_ascii=False), clean_sales, clean_deliv,
            hitl_stage, lifecycle_status, account.owner_id, clean_exp, local_folder_path,
            clean_p_org, clean_j_org, jv_int, now, now,
        ),
    )
    return eng_id


def _collect_existing_files_from_mapping(raw_files: Any) -> list[Path]:
    candidates = [str(v) for v in raw_files.values() if v] if isinstance(raw_files, dict) else (
        [str(v) for v in raw_files if v] if isinstance(raw_files, list) else []
    )
    seen: set[Path] = set()
    out: list[Path] = []
    for raw in candidates:
        p = Path(raw)
        if p.is_file():
            rp = p.resolve()
            if rp not in seen:
                seen.add(rp)
                out.append(rp)
    return out


def _collect_delivery_dir_files(output_dir: str) -> list[Path]:
    clean = normalize_nfc(output_dir)
    if not clean or not Path(clean).is_dir():
        return []
    return [
        p.resolve()
        for p in sorted(Path(clean).rglob("*"))
        if p.is_file() and not p.name.startswith("~$") and p.suffix.lower() in _DELIVERY_LINKABLE_EXTS
    ]


def _provision_and_link_local(
    db: DualDatabaseAdapter,
    account: CrmAccountRecord,
    *,
    engagement_id: str,
    local_root: Path | None,
    file_paths: list[Path],
    is_sales: bool,
    ref_id: str,
    hitl_stage: str = "HITL_2_DOCS",
    warnings: list[str] | None = None,
) -> tuple[int, int, str]:
    ws = _make_local_ws(db, local_root)
    sync_principal = _make_internal_sync_principal(account.owner_id)
    prov = ws.provision_account_workspace(sync_principal, account.account_id, engagement_id=engagement_id)
    linked = 0
    if file_paths:
        try:
            res = (
                ws.auto_link_sales_outputs(sync_principal, account.account_id, file_paths, sales_session_id=ref_id, engagement_id=engagement_id)
                if is_sales
                else ws.auto_link_delivery_outputs(sync_principal, account.account_id, file_paths, delivery_task_id=ref_id, hitl_stage=hitl_stage, engagement_id=engagement_id)
            )
            linked = len(res)
        except Exception as exc:
            if warnings is not None:
                warnings.append(f"Link files error ({ref_id}): {exc}")
    return len(prov.folders), linked, prov.local_root_path


def _extract_sales_fields(session_data: Mapping[str, Any]) -> dict[str, Any]:
    payload = _parse_dict(session_data.get("payload_json") or session_data.get("payload"))
    if not payload and (session_data.get("quotation") or session_data.get("pricing_config") or session_data.get("customer_profile")):
        payload = dict(session_data)
    profile = _parse_dict(payload.get("customer_profile") or payload.get("profile") or session_data.get("profile"))
    analysis = _parse_dict(payload.get("analysis"))
    quotation = _parse_dict(payload.get("quotation"))
    pricing_cfg = _parse_dict(payload.get("pricing_config"))
    scale_obj = _parse_dict(analysis.get("scale"))
    opt1, opt2 = _parse_dict(quotation.get("option_1_totals")), _parse_dict(quotation.get("option_2_totals"))

    session_id = _first_str(session_data.get("session_id"), session_data.get("sales_session_id"))
    company_key = _first_str(session_data.get("company_key"), session_data.get("sales_company_key"), payload.get("company_key")).upper()
    tax_code = normalize_tax_code(_first_str(session_data.get("tax_code"), profile.get("tax_code"), payload.get("tax_code")))
    company_name = _first_str(
        session_data.get("company_name"), profile.get("company_name"), profile.get("company_full_name"),
        payload.get("company_name"), company_key, session_id,
    )
    address = _first_str(session_data.get("address"), profile.get("headquarters_address"), profile.get("hq_address"), profile.get("address"))
    industry = _first_str(
        session_data.get("industry_sector"), session_data.get("primary_group_key"),
        analysis.get("primary_group_name_vi"), analysis.get("primary_group_key"),
        profile.get("business_scope"), profile.get("industry_sector"),
    )
    scale_tier = _first_str(session_data.get("scale_tier"), scale_obj.get("scale_tier"), scale_obj.get("scale_label_vi"))
    standards = _first_list(
        analysis.get("recommended_standards"), session_data.get("standards"),
        session_data.get("selected_standards"), payload.get("standards"), opt1.get("standards"),
    )
    raw_life = _first_str(session_data.get("lifecycle_status"), payload.get("lifecycle_status"), "QUOTED")
    return {
        "session_id": session_id, "company_key": company_key, "tax_code": tax_code, "company_name": company_name,
        "address": address, "industry": industry, "scale_tier": scale_tier, "standards": standards, "profile": profile,
        "total_vnd": _first_float(session_data.get("total_vnd"), opt1.get("total_after_vat_vnd"), opt2.get("total_after_vat_vnd")),
        "discount_pct": _first_float(session_data.get("discount_pct"), pricing_cfg.get("discount_pct"), opt1.get("discount_pct")),
        "raw_lifecycle": raw_life, "crm_lifecycle": _map_sales_lifecycle(raw_life),
        "linked_task": _first_str(session_data.get("linked_delivery_task_id"), payload.get("linked_delivery_task_id")),
        "owner_id": _first_str(session_data.get("owner_id"), payload.get("owner_id"), "admin"),
        "business_line": _first_str(session_data.get("business_line"), "CONSULTING").upper(),
        "exported_files": payload.get("exported_files") or session_data.get("exported_files"),
        "provider_org_code": _first_str(
            quotation.get("provider_org_code"), pricing_cfg.get("provider_org_code"),
            profile.get("provider_org_code"), session_data.get("provider_org_code"),
        ).upper(),
        "partner_org_code": _first_str(
            quotation.get("partner_org_code"), pricing_cfg.get("partner_org_code"),
            profile.get("partner_org_code"), session_data.get("partner_org_code"),
        ).upper(),
        "is_joint_venture": bool(
            quotation.get("is_joint_venture") or pricing_cfg.get("is_joint_venture") or profile.get("is_joint_venture")
        ),
    }


def sync_sales_session_to_crm(
    db: DualDatabaseAdapter,
    session_data: Mapping[str, Any],
    *,
    provision_local_folders: bool = True,
    local_root: Path | None = None,
) -> dict[str, Any]:
    """Idempotently write-through a Sales session dict/row into CRM 360 & local workspace."""
    ensure_crm_360_schema(db)
    f = _extract_sales_fields(session_data)
    meta_overwrite: dict[str, Any] = {
        "latest_total_vnd": round(f["total_vnd"], 2),
        "latest_discount_pct": round(f["discount_pct"], 2),
        "sales_lifecycle_status": f["raw_lifecycle"],
    }
    if f["scale_tier"]:
        meta_overwrite["scale_tier"] = f["scale_tier"]
    if f["session_id"]:
        meta_overwrite["latest_sales_session_id"] = f["session_id"]

    account, created = _upsert_crm_account_ssot(
        db, company_name=f["company_name"], tax_code=f["tax_code"], sales_company_key=f["company_key"],
        industry_sector=f["industry"], address=f["address"], owner_id=f["owner_id"], status="ACTIVE",
        metadata_patch={"sales_profile": f["profile"]} if f["profile"] else None,
        overwrite_metadata_keys=meta_overwrite,
    )
    eng_id = _upsert_engagement_ssot(
        db, account=account, business_line=f["business_line"], standards=f["standards"],
        sales_session_id=f["session_id"], delivery_task_id=f["linked_task"],
        hitl_stage="HITL_1_PLAN" if f["linked_task"] else "NONE", lifecycle_status=f["crm_lifecycle"],
        provider_org_code=f.get("provider_org_code", ""),
        partner_org_code=f.get("partner_org_code", ""),
        is_joint_venture=bool(f.get("is_joint_venture", False)),
    )

    warnings: list[str] = []
    folders_cnt, files_cnt, local_ws_root = 0, 0, ""
    if provision_local_folders:
        export_paths = _collect_existing_files_from_mapping(f["exported_files"])
        folders_cnt, files_cnt, local_ws_root = _provision_and_link_local(
            db, account, engagement_id=eng_id, local_root=local_root,
            file_paths=export_paths, is_sales=True, ref_id=f["session_id"], warnings=warnings,
        )
        if local_ws_root:
            db.execute(
                "UPDATE crm_engagements SET local_folder_path = ? WHERE engagement_id = ? AND local_folder_path = ''",
                (local_ws_root, eng_id),
            )
    return {
        "ok": True, "account_id": account.account_id, "engagement_id": eng_id, "sales_session_id": f["session_id"],
        "lifecycle_status": f["crm_lifecycle"], "total_vnd": round(f["total_vnd"], 2),
        "discount_pct": round(f["discount_pct"], 2), "account_created": created,
        "folders_provisioned": folders_cnt, "files_linked": files_cnt, "local_root_path": local_ws_root,
        "sync_status": "LOCAL_ONLY" if provision_local_folders else "PENDING", "warnings": warnings,
    }


def sync_delivery_project_to_crm(
    db: DualDatabaseAdapter,
    project_data: Mapping[str, Any],
    *,
    provision_local_folders: bool = True,
    local_root: Path | None = None,
) -> dict[str, Any]:
    """Idempotently write-through a Delivery ``client_projects`` record into CRM 360 & local workspace."""
    ensure_crm_360_schema(db)
    task_id = _first_str(project_data.get("task_id"), project_data.get("delivery_task_id"))
    profile = _parse_dict(project_data.get("profile_json") or project_data.get("profile"))
    tax_code = normalize_tax_code(_first_str(project_data.get("tax_code"), profile.get("tax_code")))
    company_name = _first_str(
        project_data.get("company_name"), profile.get("company_full_name"), profile.get("company_name"), tax_code, task_id,
    )
    address = _first_str(project_data.get("address"), profile.get("hq_address"), profile.get("headquarters_address"))
    standards = _first_list(profile.get("management_systems"), project_data.get("standards"))
    owner_id = _first_str(project_data.get("owner_id"), "admin")
    assigned_expert = _first_str(project_data.get("assigned_expert_id"))
    hitl_stage, lifecycle_status = _map_delivery_status(_first_str(project_data.get("status"), "hitl_1_pending"))
    output_dir = _first_str(project_data.get("output_dir"))

    meta_patch: dict[str, Any] = {}
    if profile:
        meta_patch["delivery_profile"] = profile
    if task_id:
        meta_patch["latest_delivery_task_id"] = task_id

    account, created = _upsert_crm_account_ssot(
        db, company_name=company_name, tax_code=tax_code,
        sales_company_key=_first_str(project_data.get("sales_company_key")),
        industry_sector=_first_str(project_data.get("industry_sector")),
        address=address, owner_id=owner_id, assigned_expert_id=assigned_expert,
        status="ACTIVE", metadata_patch=meta_patch,
    )
    eng_id = _upsert_engagement_ssot(
        db, account=account, business_line="CONSULTING", standards=standards,
        sales_session_id=_first_str(project_data.get("sales_session_id")),
        delivery_task_id=task_id, hitl_stage=hitl_stage, lifecycle_status=lifecycle_status,
        assigned_expert_id=assigned_expert, local_folder_path=output_dir,
        provider_org_code=_first_str(project_data.get("provider_org_code"), profile.get("provider_org_code"), "ISOCERT").upper(),
        partner_org_code=_first_str(project_data.get("partner_org_code"), profile.get("partner_org_code")).upper(),
        is_joint_venture=bool(project_data.get("is_joint_venture") or profile.get("is_joint_venture")),
    )

    warnings: list[str] = []
    folders_cnt, files_cnt, local_ws_root = 0, 0, ""
    if provision_local_folders:
        folders_cnt, files_cnt, local_ws_root = _provision_and_link_local(
            db, account, engagement_id=eng_id, local_root=local_root,
            file_paths=_collect_delivery_dir_files(output_dir), is_sales=False,
            ref_id=task_id, hitl_stage=hitl_stage, warnings=warnings,
        )
    return {
        "ok": True, "account_id": account.account_id, "engagement_id": eng_id, "delivery_task_id": task_id,
        "hitl_stage": hitl_stage, "lifecycle_status": lifecycle_status, "account_created": created,
        "folders_provisioned": folders_cnt, "files_linked": files_cnt, "local_root_path": local_ws_root,
        "sync_status": "LOCAL_ONLY" if provision_local_folders else "PENDING", "warnings": warnings,
    }


def sync_client_memory_to_crm(db: DualDatabaseAdapter, memory_data: Mapping[str, Any]) -> dict[str, Any]:
    """Merge ``client_long_term_memory`` profile/facts non-destructively into matching CRM account."""
    ensure_crm_360_schema(db)
    mem_key = _first_str(memory_data.get("memory_key"))
    tax_code = normalize_tax_code(_first_str(memory_data.get("tax_code")))
    company_name = _first_str(memory_data.get("company_name"), tax_code, mem_key)
    profile = _parse_dict(memory_data.get("profile_json") or memory_data.get("profile"))
    facts = _parse_list(memory_data.get("learned_facts_json") or memory_data.get("learned_facts"))
    owner_id = _first_str(memory_data.get("owner_id"), "admin")
    comp_key = mem_key if (mem_key and not normalize_tax_code(mem_key)) else ""

    existing = _find_matching_account(db, tax_code=tax_code, sales_company_key=comp_key, company_name=company_name)
    prev_facts = _parse_list(existing.metadata.get("learned_facts") if existing else [])
    prev_profile = _parse_dict(existing.metadata.get("client_profile") if existing else {})
    patch = {k: v for k, v in (("learned_facts", facts), ("client_profile", profile), ("memory_keys", [mem_key] if mem_key else [])) if v}

    account, created = _upsert_crm_account_ssot(
        db, company_name=company_name, tax_code=tax_code, sales_company_key=comp_key,
        industry_sector=_first_str(profile.get("industry_sector"), profile.get("business_scope")),
        address=_first_str(profile.get("hq_address"), profile.get("headquarters_address"), profile.get("address")),
        owner_id=owner_id, status="ACTIVE", metadata_patch=patch,
    )
    after_facts = _parse_list(account.metadata.get("learned_facts"))
    after_profile = _parse_dict(account.metadata.get("client_profile"))
    return {
        "ok": True, "account_id": account.account_id, "created": created,
        "facts_added": max(0, len(after_facts) - len(prev_facts)),
        "profile_fields_merged": max(0, len(after_profile) - len(prev_profile)),
    }


def _row_matches_account(row_key: str, row_name: str, row_tax: str, *, clean_key: str, norm_tax: str, clean_name: str) -> bool:
    return bool(
        (clean_key and row_key.upper() == clean_key)
        or (norm_tax and normalize_tax_code(row_tax) == norm_tax)
        or (clean_name and normalize_nfc(row_name).lower() == clean_name)
    )


def _update_sales_company_downstream(db: DualDatabaseAdapter, *, company_name: str, tax_code: str, industry_sector: str, address: str, sales_company_key: str) -> int:
    if not _table_exists(db, "sales_companies"):
        return 0
    rows = db.fetchall("SELECT company_key, company_name, tax_code, primary_group_key, profile_json FROM sales_companies")
    norm_tax, clean_name, clean_key = normalize_tax_code(tax_code), normalize_nfc(company_name).lower(), normalize_nfc(sales_company_key).upper()
    updated, now = 0, _now_iso()
    for ckey, r_name, r_tax, r_grp, r_prof in rows:
        if not _row_matches_account(str(ckey), str(r_name), str(r_tax), clean_key=clean_key, norm_tax=norm_tax, clean_name=clean_name):
            continue
        prof = _parse_dict(r_prof)
        for pkey, pval in (("company_name", company_name), ("tax_code", norm_tax), ("headquarters_address", address), ("industry_sector", industry_sector)):
            if pval:
                prof[pkey] = pval
        db.execute(
            "UPDATE sales_companies SET company_name = ?, tax_code = ?, primary_group_key = ?, profile_json = ?, updated_at = ? WHERE company_key = ?",
            (company_name or str(r_name), norm_tax or str(r_tax), str(r_grp or "") or industry_sector, json.dumps(prof, ensure_ascii=False), now, str(ckey)),
        )
        updated += 1
    return updated


def _update_memory_downstream(db: DualDatabaseAdapter, *, company_name: str, tax_code: str, industry_sector: str, address: str, sales_company_key: str) -> int:
    if not _table_exists(db, "client_long_term_memory"):
        return 0
    rows = db.fetchall("SELECT memory_key, company_name, tax_code, profile_json FROM client_long_term_memory")
    norm_tax, clean_name, clean_key = normalize_tax_code(tax_code), normalize_nfc(company_name).lower(), normalize_nfc(sales_company_key).upper()
    updated, now = 0, _now_iso()
    for mkey, r_name, r_tax, r_prof in rows:
        if not _row_matches_account(str(mkey), str(r_name), str(r_tax), clean_key=clean_key, norm_tax=norm_tax, clean_name=clean_name):
            continue
        prof = _parse_dict(r_prof)
        for pkey, pval in (("company_full_name", company_name), ("tax_code", norm_tax), ("hq_address", address), ("industry_sector", industry_sector)):
            if pval:
                prof[pkey] = pval
        db.execute(
            "UPDATE client_long_term_memory SET company_name = ?, tax_code = ?, profile_json = ?, updated_at = ? WHERE memory_key = ?",
            (company_name or str(r_name), norm_tax or str(r_tax), json.dumps(prof, ensure_ascii=False), now, str(mkey)),
        )
        updated += 1
    return updated


def sync_crm_account_to_downstream(db: DualDatabaseAdapter, account: Mapping[str, Any]) -> dict[str, Any]:
    """Propagate canonical CRM account edits back to ``sales_companies`` and ``client_long_term_memory``."""
    kw = {
        "company_name": normalize_nfc(account.get("company_name") or ""),
        "tax_code": normalize_tax_code(account.get("tax_code") or ""),
        "industry_sector": normalize_nfc(account.get("industry_sector") or ""),
        "address": normalize_nfc(account.get("address") or ""),
        "sales_company_key": normalize_nfc(account.get("sales_company_key") or ""),
    }
    return {
        "ok": True,
        "account_id": normalize_nfc(account.get("account_id") or ""),
        "sales_companies_updated": _update_sales_company_downstream(db, **kw),
        "memory_records_updated": _update_memory_downstream(db, **kw),
    }


def _fetch_account_sales_sessions(db: DualDatabaseAdapter, account: CrmAccountRecord, linked_session_ids: set[str]) -> list[dict[str, Any]]:
    if not _table_exists(db, "sales_sessions"):
        return []
    rows = db.fetchall(
        "SELECT session_id, owner_id, company_key, company_name, lifecycle_status, "
        "discount_pct, total_vnd, linked_delivery_task_id, payload_json, created_at, updated_at "
        "FROM sales_sessions ORDER BY updated_at DESC"
    )
    norm_tax, acc_name, acc_key = normalize_tax_code(account.tax_code), normalize_nfc(account.company_name).lower(), normalize_nfc(account.sales_company_key).upper()
    out: list[dict[str, Any]] = []
    for r in rows:
        sid = str(r[0])
        payload = _parse_dict(r[8])
        prof = _parse_dict(payload.get("customer_profile") or payload.get("profile"))
        p_tax = _first_str(prof.get("tax_code"), payload.get("tax_code"))
        if sid not in linked_session_ids and not _row_matches_account(str(r[2] or ""), str(r[3] or ""), p_tax, clean_key=acc_key, norm_tax=norm_tax, clean_name=acc_name):
            continue
        out.append({
            "session_id": sid, "owner_id": str(r[1] or ""), "company_key": str(r[2] or ""),
            "company_name": str(r[3] or ""), "lifecycle_status": str(r[4] or ""),
            "discount_pct": float(r[5] or 0.0), "total_vnd": float(r[6] or 0.0),
            "linked_delivery_task_id": str(r[7] or ""), "created_at": str(r[9] or ""), "updated_at": str(r[10] or ""),
        })
    return out


def _fetch_account_delivery_projects(db: DualDatabaseAdapter, account: CrmAccountRecord, linked_task_ids: set[str]) -> list[dict[str, Any]]:
    if not _table_exists(db, "client_projects"):
        return []
    rows = db.fetchall("SELECT task_id, company_name, tax_code, status, output_dir, owner_id, created_at, updated_at FROM client_projects ORDER BY updated_at DESC")
    norm_tax, acc_name = normalize_tax_code(account.tax_code), normalize_nfc(account.company_name).lower()
    out: list[dict[str, Any]] = []
    for r in rows:
        tid = str(r[0])
        if tid not in linked_task_ids and not _row_matches_account("", str(r[1] or ""), str(r[2] or ""), clean_key="", norm_tax=norm_tax, clean_name=acc_name):
            continue
        out.append({
            "task_id": tid, "company_name": str(r[1] or ""), "tax_code": str(r[2] or ""),
            "status": str(r[3] or ""), "output_dir": str(r[4] or ""), "owner_id": str(r[5] or "admin"),
            "created_at": str(r[6] or ""), "updated_at": str(r[7] or ""),
        })
    return out


def _fetch_account_memory_facts(db: DualDatabaseAdapter, account: CrmAccountRecord) -> list[str]:
    facts = _parse_list(account.metadata.get("learned_facts"))
    if not _table_exists(db, "client_long_term_memory"):
        return facts
    norm_tax, acc_name, acc_key = normalize_tax_code(account.tax_code), normalize_nfc(account.company_name).lower(), normalize_nfc(account.sales_company_key).upper()
    for mkey, cname, rtax, lfacts in db.fetchall("SELECT memory_key, company_name, tax_code, learned_facts_json FROM client_long_term_memory"):
        if _row_matches_account(str(mkey), str(cname), str(rtax), clean_key=acc_key, norm_tax=norm_tax, clean_name=acc_name):
            facts = _parse_list([*facts, *_parse_list(lfacts)])
    return facts


def get_unified_account_360(db: DualDatabaseAdapter, principal: AuthPrincipal | None, account_id: str) -> dict[str, Any]:
    """Return full RBAC-checked 360 customer view across CRM, Sales, Delivery, Memory & Workspace."""
    if principal is None:
        raise PermissionError("Tu choi truy cap Account 360: thieu thong tin xac thuc.")
    ensure_crm_360_schema(db)
    crm = CrmService(db)
    account = crm.get_account(principal, account_id)
    if account is None:
        raise ValueError(f"Khong tim thay khach hang CRM: {account_id!r}")
    assert_account_access(db, principal, account, require_write=False)

    eng_objs = crm.list_engagements(principal, account_id=account.account_id, limit=200)
    ws = _make_local_ws(db, None)
    return {
        "account": account.model_dump(),
        "contacts": [c.model_dump() for c in crm.list_contacts(principal, account.account_id)],
        "engagements": [e.model_dump() for e in eng_objs],
        "sales_sessions": _fetch_account_sales_sessions(db, account, {e.sales_session_id for e in eng_objs if e.sales_session_id}),
        "delivery_projects": _fetch_account_delivery_projects(db, account, {e.delivery_task_id for e in eng_objs if e.delivery_task_id}),
        "long_term_memory_facts": _fetch_account_memory_facts(db, account),
        "workspace_folders": [f.model_dump() for f in ws.list_account_folders(principal, account.account_id)],
        "workspace_files": [f.model_dump() for f in ws.list_workspace_files(principal, account.account_id)],
        "activity_logs": [l.model_dump() for l in crm.list_activity_logs(principal, account.account_id, limit=100)],
    }


def _collect_iso_matrix_items(data: dict[str, Any], vat: float) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for iso in data.get("iso_pricing_matrix") or []:
        if not isinstance(iso, dict) or not normalize_nfc(iso.get("code")):
            continue
        code = normalize_nfc(iso.get("code"))
        name = normalize_nfc(iso.get("name") or code)
        iaf_ok = bool(iso.get("iaf_eligible", False))
        for tier, tdata in (iso.get("scales") or {}).items():
            if isinstance(tdata, dict):
                items.append({
                    "activity_group": "CERTIFICATION", "service_code": code.upper(), "service_name_vi": name,
                    "scale_tier": normalize_nfc(tier).upper() or "ALL", "unit_label": "Gói",
                    "sell_price": float(tdata.get("certification_fee") or 0.0),
                    "annual_surveillance_sell": float(tdata.get("annual_surveillance_fee") or 0.0),
                    "iaf_fee_vnd": float(tdata.get("iaf_fee") or 0.0) if iaf_ok else 0.0,
                    "vat_rate_percent": vat, "notes_vi": encode_item_meta(iso.get("iaf_scope_note") or "", {"standard_code": code}),
                })
        train_rate = float(iso.get("training_retail_rate") or 0.0)
        if train_rate > 0:
            items.append({
                "activity_group": "TRAINING", "service_code": f"TRAIN_{code.upper()}",
                "service_name_vi": f"Đào tạo nhận thức & nội bộ {code}", "scale_tier": "ALL",
                "unit_label": "Manday", "sell_price": train_rate, "annual_surveillance_sell": 0.0,
                "iaf_fee_vnd": 0.0, "vat_rate_percent": vat,
                "notes_vi": encode_item_meta("", {"standard_code": code, "billing_unit": "DAY"}),
            })
    return items


def _collect_base_schedule_items(data: dict[str, Any], vat: float) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for tier, bdata in (data.get("base_training_schedule") or {}).items():
        if not isinstance(bdata, dict):
            continue
        t_upper = normalize_nfc(tier).upper() or "ALL"
        label = normalize_nfc(bdata.get("scale_label") or t_upper)
        items.append({
            "activity_group": "TRAINING", "service_code": "TRAINING_MANDAY_RETAIL",
            "service_name_vi": f"Đào tạo bán lẻ theo Manday ({label})", "scale_tier": t_upper, "unit_label": "Manday",
            "sell_price": float(bdata.get("training_retail_rate") or 0.0), "annual_surveillance_sell": 0.0,
            "iaf_fee_vnd": 0.0, "vat_rate_percent": vat,
            "notes_vi": encode_item_meta(label, {"billing_unit": "DAY", "delivery_mode": "IN_HOUSE"}),
        })
        items.append({
            "activity_group": "CONSULTING", "service_code": "CONSULTING_SYSTEM_STANDARDIZATION",
            "service_name_vi": f"Tư vấn chuẩn hóa hệ thống PA2 ({label})", "scale_tier": t_upper, "unit_label": "Gói",
            "sell_price": float(bdata.get("system_standardization_fee") or 0.0), "annual_surveillance_sell": 0.0,
            "iaf_fee_vnd": 0.0, "vat_rate_percent": vat,
            "notes_vi": encode_item_meta(label, {"consulting_package": "SINGLE_MS"}),
        })
    return items


def _collect_product_service_items(data: dict[str, Any], vat: float) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for prod in data.get("product_services") or []:
        if not isinstance(prod, dict) or not normalize_nfc(prod.get("code")):
            continue
        code = normalize_nfc(prod.get("code"))
        cat = normalize_nfc(prod.get("service_category") or "").upper()
        items.append({
            "activity_group": "CERTIFICATION" if cat == "PRODUCT_CONFORMITY" else "CONSULTING",
            "service_code": code.upper(), "service_name_vi": normalize_nfc(prod.get("name") or code),
            "scale_tier": "ALL", "unit_label": normalize_nfc(prod.get("unit_label") or "Gói"),
            "sell_price": float(prod.get("unit_price") or 0.0),
            "annual_surveillance_sell": float(prod.get("surveillance_fee_per_year") or 0.0),
            "iaf_fee_vnd": 0.0, "vat_rate_percent": vat,
            "notes_vi": encode_item_meta(prod.get("notes") or "", {"service_category": cat}),
        })
    return items


def _collect_isocert_pricing_items(yaml_path: Path) -> list[dict[str, Any]]:
    if not yaml_path.is_file():
        return []
    data = yaml.safe_load(yaml_path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, dict):
        return []
    vat = float(data.get("vat_rate_percent") or 5.0)
    return [
        *_collect_iso_matrix_items(data, vat),
        *_collect_base_schedule_items(data, vat),
        *_collect_product_service_items(data, vat),
    ]


def seed_isocert_pricing_from_yaml(
    db: DualDatabaseAdapter,
    *,
    yaml_path: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Read-only parse ``pricing_catalog.yaml`` and idempotently seed ISOCERT baseline pricing."""
    planned = _collect_isocert_pricing_items(yaml_path or (PROJECT_ROOT / "configs" / "sales_kb" / "pricing_catalog.yaml"))
    by_group: dict[str, int] = {}
    for item in planned:
        by_group[item["activity_group"]] = by_group.get(item["activity_group"], 0) + 1
    if dry_run:
        return {"ok": True, "dry_run": True, "org_code": "ISOCERT", "pricing_items_planned": len(planned), "pricing_items_seeded": 0, "by_activity_group": by_group}

    ensure_registry_ready(db)
    now = _now_iso()
    db.execute(
        "INSERT INTO provider_organizations (org_id, org_code, org_name, org_type, is_priority, priority_rank, "
        "is_active, metadata_json, created_at, updated_at) VALUES ('ORG-ISOCERT', 'ISOCERT', "
        "'Công ty Cổ phần Chứng nhận và Giám định Quốc tế ISOCERT', 'CERT_BODY', 1, 1, 1, '{}', ?, ?) "
        "ON CONFLICT(org_code) DO NOTHING",
        (now, now),
    )
    org_row = db.fetchone("SELECT org_id FROM provider_organizations WHERE UPPER(org_code) = 'ISOCERT' LIMIT 1")
    org_id = str(org_row[0]) if org_row is not None else "ORG-ISOCERT"

    for it in planned:
        existing = db.fetchone(
            "SELECT catalog_item_id FROM service_pricing_catalog WHERE org_id = ? AND activity_group = ? AND service_code = ? AND scale_tier = ? LIMIT 1",
            (org_id, it["activity_group"], it["service_code"], it["scale_tier"]),
        )
        cat_id = str(existing[0]) if existing is not None else f"PRC-{uuid4().hex[:10].upper()}"
        db.execute(
            "INSERT INTO service_pricing_catalog (catalog_item_id, org_id, activity_group, service_code, service_name_vi, "
            "scale_tier, unit_label, base_currency, cost_price, sell_price, annual_surveillance_cost, annual_surveillance_sell, "
            "iaf_fee_vnd, vat_rate_percent, max_discount_pct, lead_time_days, is_active, notes_vi, updated_by, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'VND', 0.0, ?, 0.0, ?, ?, ?, 10.0, 0, 1, ?, 'ssot_seeder', ?, ?) "
            "ON CONFLICT(org_id, activity_group, service_code, scale_tier) DO UPDATE SET "
            "service_name_vi = excluded.service_name_vi, unit_label = excluded.unit_label, sell_price = excluded.sell_price, "
            "annual_surveillance_sell = excluded.annual_surveillance_sell, iaf_fee_vnd = excluded.iaf_fee_vnd, "
            "vat_rate_percent = excluded.vat_rate_percent, notes_vi = excluded.notes_vi, updated_by = excluded.updated_by, updated_at = excluded.updated_at",
            (
                cat_id, org_id, it["activity_group"], it["service_code"], it["service_name_vi"], it["scale_tier"],
                it["unit_label"], it["sell_price"], it["annual_surveillance_sell"], it["iaf_fee_vnd"],
                it["vat_rate_percent"], it["notes_vi"], now, now,
            ),
        )
    return {"ok": True, "dry_run": False, "org_code": "ISOCERT", "pricing_items_planned": len(planned), "pricing_items_seeded": len(planned), "by_activity_group": by_group}


def _backfill_sales_companies(
    db: DualDatabaseAdapter, *, provision_local_folders: bool, local_root: Path | None,
    accounts_seen: set[str], folders_by_acc: dict[str, int], warnings: list[str],
) -> None:
    if not _table_exists(db, "sales_companies"):
        return
    for r in db.fetchall("SELECT company_key, owner_id, company_name, tax_code, primary_group_key, scale_tier, profile_json FROM sales_companies"):
        prof = _parse_dict(r[6])
        account, _ = _upsert_crm_account_ssot(
            db, company_name=str(r[2] or r[0]), tax_code=str(r[3] or prof.get("tax_code") or ""),
            sales_company_key=str(r[0] or ""), industry_sector=str(r[4] or prof.get("industry_sector") or ""),
            address=str(prof.get("headquarters_address") or prof.get("address") or ""),
            owner_id=str(r[1] or "admin"), status="ACTIVE", metadata_patch={"scale_tier": str(r[5] or ""), "sales_profile": prof},
        )
        accounts_seen.add(account.account_id)
        if provision_local_folders:
            cnt, _, _ = _provision_and_link_local(
                db, account, engagement_id="", local_root=local_root, file_paths=[], is_sales=True, ref_id=str(r[0] or ""), warnings=warnings,
            )
            folders_by_acc[account.account_id] = max(folders_by_acc.get(account.account_id, 0), cnt)


def _backfill_sales_sessions(
    db: DualDatabaseAdapter, *, provision_local_folders: bool, local_root: Path | None,
    accounts_seen: set[str], engagements_seen: set[str], folders_by_acc: dict[str, int], warnings: list[str],
) -> int:
    if not _table_exists(db, "sales_sessions"):
        return 0
    files_linked = 0
    for r in db.fetchall("SELECT session_id, owner_id, company_key, company_name, lifecycle_status, discount_pct, total_vnd, linked_delivery_task_id, payload_json FROM sales_sessions"):
        res = sync_sales_session_to_crm(
            db,
            {"session_id": r[0], "owner_id": r[1], "company_key": r[2], "company_name": r[3], "lifecycle_status": r[4],
             "discount_pct": r[5], "total_vnd": r[6], "linked_delivery_task_id": r[7], "payload_json": r[8]},
            provision_local_folders=provision_local_folders, local_root=local_root,
        )
        accounts_seen.add(res["account_id"])
        engagements_seen.add(res["engagement_id"])
        files_linked += int(res["files_linked"])
        if res["folders_provisioned"]:
            folders_by_acc[res["account_id"]] = max(folders_by_acc.get(res["account_id"], 0), int(res["folders_provisioned"]))
        warnings.extend(res["warnings"])
    return files_linked


def _backfill_delivery_projects(
    db: DualDatabaseAdapter, *, provision_local_folders: bool, local_root: Path | None,
    accounts_seen: set[str], engagements_seen: set[str], folders_by_acc: dict[str, int], warnings: list[str],
) -> int:
    if not _table_exists(db, "client_projects"):
        return 0
    files_linked = 0
    for r in db.fetchall("SELECT task_id, company_name, tax_code, profile_json, status, output_dir, owner_id FROM client_projects"):
        res = sync_delivery_project_to_crm(
            db,
            {"task_id": r[0], "company_name": r[1], "tax_code": r[2], "profile_json": r[3], "status": r[4], "output_dir": r[5], "owner_id": r[6]},
            provision_local_folders=provision_local_folders, local_root=local_root,
        )
        accounts_seen.add(res["account_id"])
        engagements_seen.add(res["engagement_id"])
        files_linked += int(res["files_linked"])
        if res["folders_provisioned"]:
            folders_by_acc[res["account_id"]] = max(folders_by_acc.get(res["account_id"], 0), int(res["folders_provisioned"]))
        warnings.extend(res["warnings"])
    return files_linked


def _backfill_client_memories(db: DualDatabaseAdapter, *, accounts_seen: set[str]) -> int:
    if not _table_exists(db, "client_long_term_memory"):
        return 0
    cols = {str(r[1]).lower() for r in db.fetchall("PRAGMA table_info(client_long_term_memory)")} if not db.is_postgres else set()
    sql_stmt = (
        "SELECT memory_key, company_name, tax_code, profile_json, learned_facts_json, owner_id FROM client_long_term_memory"
        if (db.is_postgres or "owner_id" in cols)
        else "SELECT memory_key, company_name, tax_code, profile_json, learned_facts_json, 'admin' FROM client_long_term_memory"
    )
    rows = db.fetchall(sql_stmt)
    for r in rows:
        res = sync_client_memory_to_crm(db, {"memory_key": r[0], "company_name": r[1], "tax_code": r[2], "profile_json": r[3], "learned_facts_json": r[4], "owner_id": r[5]})
        accounts_seen.add(res["account_id"])
    return len(rows)


def run_full_ssot_backfill(
    db: DualDatabaseAdapter,
    *,
    dry_run: bool = False,
    provision_local_folders: bool = True,
    seed_pricing: bool = True,
    local_root: Path | None = None,
    yaml_path: Path | None = None,
) -> dict[str, Any]:
    """Run idempotent full backfill into CRM SSOT (0 SQLite writes when ``dry_run=True``)."""
    t0 = time.perf_counter()
    warnings: list[str] = []
    if dry_run:
        plan = seed_isocert_pricing_from_yaml(db, yaml_path=yaml_path, dry_run=True) if seed_pricing else {"pricing_items_planned": 0}
        return {
            "ok": True, "dry_run": True,
            "sales_companies_found": _count_rows(db, "sales_companies"),
            "sales_sessions_found": _count_rows(db, "sales_sessions"),
            "delivery_projects_found": _count_rows(db, "client_projects"),
            "memory_records_found": _count_rows(db, "client_long_term_memory"),
            "pricing_items_planned": int(plan.get("pricing_items_planned") or 0),
            "warnings": warnings, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        }

    ensure_crm_360_schema(db)
    views = ensure_crm_analytics_views(db)
    accounts_seen, engagements_seen, folders_by_acc = set(), set(), {}
    _backfill_sales_companies(db, provision_local_folders=provision_local_folders, local_root=local_root, accounts_seen=accounts_seen, folders_by_acc=folders_by_acc, warnings=warnings)
    sales_files = _backfill_sales_sessions(db, provision_local_folders=provision_local_folders, local_root=local_root, accounts_seen=accounts_seen, engagements_seen=engagements_seen, folders_by_acc=folders_by_acc, warnings=warnings)
    deliv_files = _backfill_delivery_projects(db, provision_local_folders=provision_local_folders, local_root=local_root, accounts_seen=accounts_seen, engagements_seen=engagements_seen, folders_by_acc=folders_by_acc, warnings=warnings)
    memory_merged = _backfill_client_memories(db, accounts_seen=accounts_seen)
    pricing_seeded = int(seed_isocert_pricing_from_yaml(db, yaml_path=yaml_path, dry_run=False).get("pricing_items_seeded") or 0) if seed_pricing else 0

    return {
        "ok": True, "dry_run": False, "accounts_synced": len(accounts_seen), "engagements_synced": len(engagements_seen),
        "folders_provisioned": sum(folders_by_acc.values()), "files_linked": sales_files + deliv_files,
        "memory_merged": memory_merged, "pricing_items_seeded": pricing_seeded, "views_created": len(views),
        "warnings": warnings, "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
