"""CRM Khach hang 360 Service & Fail-Closed Sales/Delivery Collaboration Layer.

Built on Migration 003 (``crm_customers``, ``crm_engagements``) plus CRM 360
tables (``crm_accounts``, ``crm_contacts``, ``crm_activity_logs``,
``crm_workspace_folders``, ``crm_workspace_files``) via ``DualDatabaseAdapter``.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
from typing import Any, Mapping
from uuid import uuid4

from pydantic import BaseModel, Field

from src.core.enterprise_rbac import get_effective_resource_grant
from src.core.user_auth import AuthPrincipal
from src.crm.capability_service import ensure_registry_ready, normalize_nfc, validate_safe_url
from src.knowledge.db_adapter import DualDatabaseAdapter

logger = logging.getLogger("iso_agent.crm_360")

VALID_BUSINESS_LINES: frozenset[str] = frozenset(
    {"CONSULTING", "CERTIFICATION", "TESTING", "TRAINING", "INSPECTION"}
)
VALID_ACCOUNT_STATUSES: frozenset[str] = frozenset({"LEAD", "ACTIVE", "INACTIVE", "ARCHIVED"})
VALID_HITL_STAGES: frozenset[str] = frozenset(
    {"NONE", "HITL_1_PLAN", "HITL_2_DOCS", "HITL_3_FORMS", "HANDED_OVER"}
)
VALID_LIFECYCLE_STATUSES: frozenset[str] = frozenset(
    {"LEAD", "QUOTED", "CONTRACTED", "IN_DELIVERY", "COMPLETED", "ARCHIVED"}
)

_DDL_STATEMENTS: tuple[str, ...] = (
    """CREATE TABLE IF NOT EXISTS crm_accounts (
        account_id TEXT PRIMARY KEY,
        account_code TEXT NOT NULL UNIQUE,
        tax_code TEXT NOT NULL DEFAULT '',
        short_name TEXT NOT NULL DEFAULT '',
        company_name TEXT NOT NULL,
        industry_sector TEXT NOT NULL DEFAULT '',
        address TEXT NOT NULL DEFAULT '',
        website TEXT NOT NULL DEFAULT '',
        owner_id TEXT NOT NULL DEFAULT 'admin',
        assigned_expert_ids_json TEXT NOT NULL DEFAULT '[]',
        status TEXT NOT NULL DEFAULT 'ACTIVE',
        sales_company_key TEXT NOT NULL DEFAULT '',
        drive_root_folder_id TEXT NOT NULL DEFAULT '',
        drive_root_web_link TEXT NOT NULL DEFAULT '',
        local_root_path TEXT NOT NULL DEFAULT '',
        metadata_json TEXT NOT NULL DEFAULT '{}',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS crm_contacts (
        contact_id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES crm_accounts(account_id) ON DELETE CASCADE,
        full_name TEXT NOT NULL,
        role_title TEXT NOT NULL DEFAULT '',
        email TEXT NOT NULL DEFAULT '',
        phone TEXT NOT NULL DEFAULT '',
        zalo_or_telegram TEXT NOT NULL DEFAULT '',
        is_primary INTEGER NOT NULL DEFAULT 0,
        notes_vi TEXT NOT NULL DEFAULT '',
        owner_id TEXT NOT NULL DEFAULT 'admin',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS crm_activity_logs (
        log_id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES crm_accounts(account_id) ON DELETE CASCADE,
        engagement_id TEXT NOT NULL DEFAULT '',
        activity_type TEXT NOT NULL DEFAULT 'NOTE',
        channel TEXT NOT NULL DEFAULT 'WEB',
        summary_vi TEXT NOT NULL DEFAULT '',
        details_json TEXT NOT NULL DEFAULT '{}',
        actor_id TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS crm_workspace_folders (
        folder_id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES crm_accounts(account_id) ON DELETE CASCADE,
        engagement_id TEXT NOT NULL DEFAULT '',
        parent_folder_id TEXT NOT NULL DEFAULT '',
        folder_key TEXT NOT NULL DEFAULT '',
        folder_name TEXT NOT NULL,
        relative_path TEXT NOT NULL UNIQUE,
        drive_parent_root_label TEXT NOT NULL DEFAULT '99_DU_AN_KHACH_HANG_DAU_RA',
        drive_folder_id TEXT NOT NULL DEFAULT '',
        drive_web_link TEXT NOT NULL DEFAULT '',
        local_path TEXT NOT NULL DEFAULT '',
        sync_status TEXT NOT NULL DEFAULT 'LOCAL_ONLY',
        owner_id TEXT NOT NULL DEFAULT 'admin',
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    """CREATE TABLE IF NOT EXISTS crm_workspace_files (
        file_id TEXT PRIMARY KEY,
        account_id TEXT NOT NULL REFERENCES crm_accounts(account_id) ON DELETE CASCADE,
        folder_id TEXT NOT NULL REFERENCES crm_workspace_folders(folder_id) ON DELETE CASCADE,
        engagement_id TEXT NOT NULL DEFAULT '',
        file_name TEXT NOT NULL,
        stored_rel_path TEXT NOT NULL DEFAULT '',
        mime_type TEXT NOT NULL DEFAULT 'application/octet-stream',
        size_bytes INTEGER NOT NULL DEFAULT 0,
        sha256 TEXT NOT NULL DEFAULT '',
        source_origin TEXT NOT NULL DEFAULT 'MANUAL_UPLOAD',
        source_ref_id TEXT NOT NULL DEFAULT '',
        drive_file_id TEXT NOT NULL DEFAULT '',
        drive_web_link TEXT NOT NULL DEFAULT '',
        local_file_path TEXT NOT NULL DEFAULT '',
        sync_status TEXT NOT NULL DEFAULT 'LOCAL_ONLY',
        owner_id TEXT NOT NULL DEFAULT 'admin',
        uploaded_by TEXT NOT NULL DEFAULT '',
        is_deleted INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )""",
    "CREATE INDEX IF NOT EXISTS idx_crm_accounts_owner ON crm_accounts(owner_id)",
    "CREATE INDEX IF NOT EXISTS idx_crm_accounts_tax_code ON crm_accounts(tax_code)",
    "CREATE INDEX IF NOT EXISTS idx_crm_accounts_status ON crm_accounts(status)",
    "CREATE INDEX IF NOT EXISTS idx_crm_contacts_account ON crm_contacts(account_id)",
    "CREATE INDEX IF NOT EXISTS idx_crm_activity_account ON crm_activity_logs(account_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_crm_activity_engagement ON crm_activity_logs(engagement_id)",
    "CREATE INDEX IF NOT EXISTS idx_crm_ws_folders_account ON crm_workspace_folders(account_id, folder_key)",
    "CREATE INDEX IF NOT EXISTS idx_crm_ws_files_account ON crm_workspace_files(account_id, is_deleted)",
    "CREATE INDEX IF NOT EXISTS idx_crm_ws_files_folder ON crm_workspace_files(folder_id, is_deleted)",
)

_ACCOUNT_SELECT = (
    "SELECT account_id, account_code, tax_code, short_name, company_name, industry_sector, "
    "address, website, owner_id, assigned_expert_ids_json, status, sales_company_key, "
    "drive_root_folder_id, drive_root_web_link, local_root_path, metadata_json, "
    "created_at, updated_at FROM crm_accounts"
)
_CONTACT_SELECT = (
    "SELECT contact_id, account_id, full_name, role_title, email, phone, "
    "zalo_or_telegram, is_primary, notes_vi, owner_id, created_at, updated_at FROM crm_contacts"
)
_ENGAGEMENT_SELECT = (
    "SELECT engagement_id, customer_id, engagement_code, service_type, activity_group, "
    "standards_json, sales_session_id, delivery_task_id, hitl_stage, lifecycle_status, "
    "owner_id, assigned_expert_id, folder_name, drive_folder_id, local_folder_path, "
    "sync_status, last_synced_at, created_at, updated_at FROM crm_engagements"
)


class CrmAccountCreate(BaseModel):
    account_code: str = ""
    tax_code: str = ""
    short_name: str = ""
    company_name: str
    industry_sector: str = ""
    address: str = ""
    website: str = ""
    assigned_expert_ids: list[str] = Field(default_factory=list)
    status: str = "ACTIVE"
    sales_company_key: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)


class CrmAccountUpdate(BaseModel):
    tax_code: str | None = None
    short_name: str | None = None
    company_name: str | None = None
    industry_sector: str | None = None
    address: str | None = None
    website: str | None = None
    assigned_expert_ids: list[str] | None = None
    status: str | None = None
    sales_company_key: str | None = None
    drive_root_folder_id: str | None = None
    drive_root_web_link: str | None = None
    local_root_path: str | None = None
    metadata: dict[str, Any] | None = None


class CrmAccountRecord(BaseModel):
    account_id: str
    account_code: str
    tax_code: str = ""
    short_name: str = ""
    company_name: str
    industry_sector: str = ""
    address: str = ""
    website: str = ""
    owner_id: str
    assigned_expert_ids: list[str] = Field(default_factory=list)
    status: str = "ACTIVE"
    sales_company_key: str = ""
    drive_root_folder_id: str = ""
    drive_root_web_link: str = ""
    local_root_path: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""


class CrmContactCreate(BaseModel):
    account_id: str
    full_name: str
    role_title: str = ""
    email: str = ""
    phone: str = ""
    zalo_or_telegram: str = ""
    is_primary: bool = False
    notes_vi: str = ""


class CrmContactUpdate(BaseModel):
    full_name: str | None = None
    role_title: str | None = None
    email: str | None = None
    phone: str | None = None
    zalo_or_telegram: str | None = None
    is_primary: bool | None = None
    notes_vi: str | None = None


class CrmContactRecord(BaseModel):
    contact_id: str
    account_id: str
    full_name: str
    role_title: str = ""
    email: str = ""
    phone: str = ""
    zalo_or_telegram: str = ""
    is_primary: bool = False
    notes_vi: str = ""
    owner_id: str = ""
    created_at: str = ""
    updated_at: str = ""


class CrmEngagementCreate(BaseModel):
    account_id: str
    engagement_code: str = ""
    business_line: str = "CONSULTING"
    service_type: str = ""
    standards: list[str] = Field(default_factory=list)
    sales_session_id: str = ""
    delivery_task_id: str = ""
    hitl_stage: str = "NONE"
    lifecycle_status: str = "LEAD"
    assigned_expert_id: str = ""


class CrmEngagementUpdate(BaseModel):
    business_line: str | None = None
    service_type: str | None = None
    standards: list[str] | None = None
    sales_session_id: str | None = None
    delivery_task_id: str | None = None
    hitl_stage: str | None = None
    lifecycle_status: str | None = None
    assigned_expert_id: str | None = None
    folder_name: str | None = None
    drive_folder_id: str | None = None
    local_folder_path: str | None = None
    sync_status: str | None = None


class CrmEngagementRecord(BaseModel):
    engagement_id: str
    account_id: str
    customer_id: str
    engagement_code: str
    business_line: str
    activity_group: str
    service_type: str
    standards: list[str] = Field(default_factory=list)
    sales_session_id: str = ""
    delivery_task_id: str = ""
    hitl_stage: str = "NONE"
    lifecycle_status: str = "LEAD"
    owner_id: str = ""
    assigned_expert_id: str = ""
    folder_name: str = ""
    drive_folder_id: str = ""
    local_folder_path: str = ""
    sync_status: str = "PENDING"
    last_synced_at: str = ""
    created_at: str = ""
    updated_at: str = ""


class CrmActivityLogCreate(BaseModel):
    account_id: str
    engagement_id: str = ""
    activity_type: str = "NOTE"
    channel: str = "WEB"
    summary_vi: str
    details: dict[str, Any] = Field(default_factory=dict)


class CrmActivityLogRecord(BaseModel):
    log_id: str
    account_id: str
    engagement_id: str = ""
    activity_type: str = "NOTE"
    channel: str = "WEB"
    summary_vi: str
    details: dict[str, Any] = Field(default_factory=dict)
    actor_id: str = ""
    created_at: str = ""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _pick_nfc(val: str | None, existing: str) -> str:
    return normalize_nfc(val) if val is not None else existing


def normalize_tax_code(raw: Any) -> str:
    """Normalize Vietnamese enterprise tax code (MST) for deterministic deduplication."""
    return re.sub(r"[^A-Za-z0-9-]+", "", normalize_nfc(raw).upper()).strip("-")


def _clean_code(raw: Any, prefix: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "_", normalize_nfc(raw).upper()).strip("_-")
    return cleaned[:48] if cleaned else f"{prefix}-{uuid4().hex[:8].upper()}"


def _parse_json_list(raw: Any) -> list[str]:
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


def _parse_json_dict(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    try:
        parsed = json.loads(str(raw or "{}"))
        return dict(parsed) if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}


def _resolve_business_line_mapping(business_line: str, service_type: str = "") -> tuple[str, str, str]:
    """Return ``(business_line, sql_activity_group, sql_service_type)``."""
    bl_raw = normalize_nfc(business_line).upper() or "CONSULTING"
    svc_raw = normalize_nfc(service_type)
    if svc_raw.upper() == "INSPECTION":
        bl_raw = "INSPECTION"
    if bl_raw not in VALID_BUSINESS_LINES:
        raise ValueError(f"business_line khong hop le: {business_line!r}")
    if bl_raw == "INSPECTION":
        return "INSPECTION", "TESTING", "INSPECTION"
    return bl_raw, bl_raw, (svc_raw or bl_raw)


def _validate_enum(val: str, valid: frozenset[str], field_name: str) -> str:
    clean = normalize_nfc(val).upper()
    if clean not in valid:
        raise ValueError(f"{field_name} khong hop le: {val!r}")
    return clean


def _row_to_account(row: tuple[Any, ...]) -> CrmAccountRecord:
    return CrmAccountRecord(
        account_id=str(row[0]), account_code=str(row[1]), tax_code=str(row[2] or ""),
        short_name=str(row[3] or ""), company_name=str(row[4]), industry_sector=str(row[5] or ""),
        address=str(row[6] or ""), website=str(row[7] or ""), owner_id=str(row[8] or ""),
        assigned_expert_ids=_parse_json_list(row[9]), status=str(row[10] or "ACTIVE"),
        sales_company_key=str(row[11] or ""), drive_root_folder_id=str(row[12] or ""),
        drive_root_web_link=str(row[13] or ""), local_root_path=str(row[14] or ""),
        metadata=_parse_json_dict(row[15]), created_at=str(row[16] or ""), updated_at=str(row[17] or ""),
    )


def _row_to_contact(row: tuple[Any, ...]) -> CrmContactRecord:
    return CrmContactRecord(
        contact_id=str(row[0]), account_id=str(row[1]), full_name=str(row[2]),
        role_title=str(row[3] or ""), email=str(row[4] or ""), phone=str(row[5] or ""),
        zalo_or_telegram=str(row[6] or ""), is_primary=bool(row[7]), notes_vi=str(row[8] or ""),
        owner_id=str(row[9] or ""), created_at=str(row[10] or ""), updated_at=str(row[11] or ""),
    )


def _row_to_engagement(row: tuple[Any, ...]) -> CrmEngagementRecord:
    svc_type = str(row[3] or "")
    act_group = str(row[4] or "CONSULTING").upper()
    b_line = "INSPECTION" if svc_type.upper() == "INSPECTION" else act_group
    return CrmEngagementRecord(
        engagement_id=str(row[0]), account_id=str(row[1]), customer_id=str(row[1]),
        engagement_code=str(row[2]), business_line=b_line, activity_group=act_group,
        service_type=svc_type, standards=_parse_json_list(row[5]),
        sales_session_id=str(row[6] or ""), delivery_task_id=str(row[7] or ""),
        hitl_stage=str(row[8] or "NONE"), lifecycle_status=str(row[9] or "LEAD"),
        owner_id=str(row[10] or ""), assigned_expert_id=str(row[11] or ""),
        folder_name=str(row[12] or ""), drive_folder_id=str(row[13] or ""),
        local_folder_path=str(row[14] or ""), sync_status=str(row[15] or "PENDING"),
        last_synced_at=str(row[16] or ""), created_at=str(row[17] or ""), updated_at=str(row[18] or ""),
    )


def _row_to_activity_log(row: tuple[Any, ...]) -> CrmActivityLogRecord:
    return CrmActivityLogRecord(
        log_id=str(row[0]), account_id=str(row[1]), engagement_id=str(row[2] or ""),
        activity_type=str(row[3] or "NOTE"), channel=str(row[4] or "WEB"),
        summary_vi=str(row[5] or ""), details=_parse_json_dict(row[6]),
        actor_id=str(row[7] or ""), created_at=str(row[8] or ""),
    )


def ensure_crm_360_schema(db: DualDatabaseAdapter) -> None:
    """Run Migration 003 idempotently and create CRM 360 & Workspace tables."""
    ensure_registry_ready(db)
    with db.connect() as conn:
        cur = conn.cursor()
        for ddl in _DDL_STATEMENTS:
            cur.execute(db._adapt_sql(ddl))


def _assert_crm_capability(principal: AuthPrincipal | None) -> AuthPrincipal:
    if principal is None:
        raise PermissionError("Tu choi truy cap CRM: thieu thong tin xac thuc.")
    perms = principal.permissions
    if principal.is_admin or perms.can_use_sales or perms.can_use_delivery:
        return principal
    raise PermissionError("Tai khoan khong co quyen Sales hoac Delivery de truy cap CRM.")


def _principal_identity_keys(principal: AuthPrincipal) -> set[str]:
    keys = {str(principal.user_id or "").strip()}
    for item in principal.allowed_owner_ids:
        clean = str(item or "").strip()
        if clean and clean != "*":
            keys.add(clean)
    return {k for k in keys if k}


def _extract_account_fields(account: Mapping[str, Any] | CrmAccountRecord) -> tuple[str, str, list[str]]:
    if isinstance(account, CrmAccountRecord):
        return account.account_id, account.owner_id, list(account.assigned_expert_ids)
    acc_id = str(account.get("account_id") or account.get("customer_id") or "").strip()
    owner_id = str(account.get("owner_id") or "").strip()
    raw_exp = account.get("assigned_expert_ids") if "assigned_expert_ids" in account else account.get("assigned_expert_ids_json")
    return acc_id, owner_id, _parse_json_list(raw_exp)


def _is_expert_assigned_to_account(
    db: DualDatabaseAdapter | None, account_id: str, expert_ids: list[str], principal_keys: set[str]
) -> bool:
    if any(eid in principal_keys for eid in expert_ids):
        return True
    if db is None or not account_id:
        return False
    rows = db.fetchall(
        "SELECT assigned_expert_id FROM crm_engagements WHERE customer_id = ? AND assigned_expert_id != ''",
        (account_id,),
    )
    return any(str(r[0] or "").strip() in principal_keys for r in rows)


def assert_account_access(
    db: DualDatabaseAdapter | None,
    principal: AuthPrincipal | None,
    account: Mapping[str, Any] | CrmAccountRecord,
    *,
    require_write: bool = False,
) -> None:
    """Enforce fail-closed RBAC on a CRM account for Sales owner & assigned Delivery expert."""
    auth = _assert_crm_capability(principal)
    if auth.is_admin:
        return
    acc_id, owner_id, experts = _extract_account_fields(account)
    if owner_id and owner_id in auth.allowed_owner_ids:
        return
    if _is_expert_assigned_to_account(db, acc_id, experts, _principal_identity_keys(auth)):
        return
    grant = get_effective_resource_grant(db, auth, "CRM_ENGAGEMENT", acc_id or "*")
    if grant is not None and ((require_write and grant["can_write"]) or ((not require_write) and (grant["can_read"] or grant["can_write"]))):
        return
    raise PermissionError("Ban khong co quyen truy cap ho so khach hang CRM cua nguoi dung khac.")


def _assert_account_owner_or_admin(principal: AuthPrincipal | None, account: CrmAccountRecord) -> None:
    auth = _assert_crm_capability(principal)
    if auth.is_admin or (account.owner_id and account.owner_id in auth.allowed_owner_ids):
        return
    raise PermissionError("Chi Admin hoac chu so huu tai khoan CRM moi duoc thuc hien thao tac nay.")


def _mirror_account_to_crm_customer(db: DualDatabaseAdapter, account: CrmAccountRecord) -> None:
    """Idempotently mirror ``crm_accounts`` into Migration 003 ``crm_customers``."""
    sync_status = "SYNCED" if account.drive_root_folder_id else ("DRY_RUN" if account.local_root_path else "PENDING")
    short_val = account.short_name or account.company_name[:40]
    root_name = f"{account.tax_code or account.account_code}_{short_val}"[:80]
    meta_str = json.dumps(account.metadata, ensure_ascii=False)
    existing = db.fetchone("SELECT customer_id FROM crm_customers WHERE customer_id = ?", (account.account_id,))
    if existing is not None:
        db.execute(
            """UPDATE crm_customers SET customer_code = ?, short_name = ?, company_name = ?, tax_code = ?,
               industry_sector_code = ?, sales_company_key = ?, owner_id = ?, drive_root_folder_name = ?,
               drive_root_folder_id = ?, local_root_path = ?, sync_status = ?, metadata_json = ?, updated_at = ?
               WHERE customer_id = ?""",
            (account.account_code, short_val, account.company_name, account.tax_code, account.industry_sector,
             account.sales_company_key, account.owner_id, root_name, account.drive_root_folder_id,
             account.local_root_path, sync_status, meta_str, account.updated_at, account.account_id),
        )
        return
    db.execute(
        """INSERT INTO crm_customers (customer_id, customer_code, short_name, company_name, tax_code,
           industry_sector_code, sales_company_key, owner_id, drive_root_folder_name, drive_root_folder_id,
           local_root_path, sync_status, metadata_json, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (account.account_id, account.account_code, short_val, account.company_name, account.tax_code,
         account.industry_sector, account.sales_company_key, account.owner_id, root_name,
         account.drive_root_folder_id, account.local_root_path, sync_status, meta_str,
         account.created_at, account.updated_at),
    )


class CrmService:
    """CRM Khach hang 360 service (Accounts, Contacts, Engagements, Activity Logs)."""

    def __init__(self, db: DualDatabaseAdapter | None = None) -> None:
        self.db = db or DualDatabaseAdapter()
        ensure_crm_360_schema(self.db)

    def _fetch_account_raw(self, account_id: str) -> CrmAccountRecord | None:
        clean_id = normalize_nfc(account_id)
        if not clean_id:
            return None
        row = self.db.fetchone(f"{_ACCOUNT_SELECT} WHERE account_id = ?", (clean_id,))
        return _row_to_account(row) if row is not None else None

    def _require_account(self, principal: AuthPrincipal | None, account_id: str, *, require_write: bool) -> tuple[AuthPrincipal, CrmAccountRecord]:
        auth = _assert_crm_capability(principal)
        account = self._fetch_account_raw(account_id)
        if account is None:
            raise ValueError(f"Khong tim thay khach hang CRM: {account_id!r}")
        assert_account_access(self.db, auth, account, require_write=require_write)
        return auth, account

    def _find_account_raw_by_tax_code(self, norm_tax: str) -> CrmAccountRecord | None:
        if not norm_tax:
            return None
        row = self.db.fetchone(f"{_ACCOUNT_SELECT} WHERE tax_code = ? LIMIT 1", (norm_tax,))
        if row is not None:
            return _row_to_account(row)
        for cand in self.db.fetchall(f"{_ACCOUNT_SELECT} WHERE tax_code != ''"):
            acc = _row_to_account(cand)
            if normalize_tax_code(acc.tax_code) == norm_tax:
                return acc
        return None

    def _upsert_existing_by_tax_code(
        self, auth: AuthPrincipal, existing: CrmAccountRecord, data: CrmAccountCreate, status: str, website: str
    ) -> CrmAccountRecord:
        assert_account_access(self.db, auth, existing, require_write=True)
        merged_experts = list(dict.fromkeys([*existing.assigned_expert_ids, *_parse_json_list(data.assigned_expert_ids)]))
        merged_meta = {**existing.metadata, **data.metadata} if data.metadata else None
        return self.update_account(
            auth,
            existing.account_id,
            CrmAccountUpdate(
                short_name=data.short_name or None,
                company_name=normalize_nfc(data.company_name),
                industry_sector=data.industry_sector or None,
                address=data.address or None,
                website=website or None,
                assigned_expert_ids=merged_experts,
                status=status,
                sales_company_key=data.sales_company_key or None,
                metadata=merged_meta,
            ),
        )

    def create_account(
        self, principal: AuthPrincipal | None, payload: CrmAccountCreate | Mapping[str, Any], *, upsert_by_tax_code: bool = False
    ) -> CrmAccountRecord:
        auth = _assert_crm_capability(principal)
        data = payload if isinstance(payload, CrmAccountCreate) else CrmAccountCreate(**dict(payload))
        company_name = normalize_nfc(data.company_name)
        if not company_name:
            raise ValueError("company_name khong duoc de trong.")
        norm_tax = normalize_tax_code(data.tax_code)
        status = _validate_enum(data.status or "ACTIVE", VALID_ACCOUNT_STATUSES, "status")
        website = validate_safe_url(data.website)
        if norm_tax:
            existing = self._find_account_raw_by_tax_code(norm_tax)
            if existing is not None:
                if not upsert_by_tax_code:
                    raise ValueError(f"Ma so thue (tax_code) '{norm_tax}' da ton tai trong CRM.")
                return self._upsert_existing_by_tax_code(auth, existing, data, status, website)

        now = _now_iso()
        acc_id = f"CRM-ACC-{uuid4().hex[:8].upper()}"
        acc_code = _clean_code(data.account_code or norm_tax or data.short_name or company_name, "ACC")
        if self.db.fetchone("SELECT 1 FROM crm_accounts WHERE account_code = ?", (acc_code,)) is not None:
            acc_code = f"{acc_code[:38]}_{uuid4().hex[:6].upper()}"
        short_name = normalize_nfc(data.short_name) or company_name[:40]
        experts = _parse_json_list(data.assigned_expert_ids)
        self.db.execute(
            """INSERT INTO crm_accounts (account_id, account_code, tax_code, short_name, company_name,
               industry_sector, address, website, owner_id, assigned_expert_ids_json, status,
               sales_company_key, metadata_json, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (acc_id, acc_code, norm_tax, short_name, company_name, normalize_nfc(data.industry_sector),
             normalize_nfc(data.address), website, auth.canonical_owner_id,
             json.dumps(experts, ensure_ascii=False), status, normalize_nfc(data.sales_company_key),
             json.dumps(data.metadata or {}, ensure_ascii=False), now, now),
        )
        created = self._fetch_account_raw(acc_id)
        if created is None:
            raise RuntimeError("Khong the doc lai ban ghi crm_accounts vua tao.")
        _mirror_account_to_crm_customer(self.db, created)
        self._sync_account_downstream_safe(created)
        return created

    def get_account(self, principal: AuthPrincipal | None, account_id: str) -> CrmAccountRecord | None:
        auth = _assert_crm_capability(principal)
        acc = self._fetch_account_raw(account_id)
        if acc is None:
            return None
        assert_account_access(self.db, auth, acc, require_write=False)
        return acc

    def get_account_by_tax_code(self, principal: AuthPrincipal | None, tax_code: str) -> CrmAccountRecord | None:
        auth = _assert_crm_capability(principal)
        norm_tax = normalize_tax_code(tax_code)
        acc = self._find_account_raw_by_tax_code(norm_tax) if norm_tax else None
        if acc is None:
            return None
        assert_account_access(self.db, auth, acc, require_write=False)
        return acc

    def list_accounts(
        self, principal: AuthPrincipal | None, *, search: str = "", status: str = "", limit: int = 100, offset: int = 0
    ) -> list[CrmAccountRecord]:
        auth = _assert_crm_capability(principal)
        clean_status = normalize_nfc(status).upper()
        clean_search = normalize_nfc(search).lower()
        safe_limit = max(1, min(500, int(limit or 100)))
        safe_offset = max(0, int(offset or 0))
        rows = (
            self.db.fetchall(f"{_ACCOUNT_SELECT} WHERE status = ? ORDER BY updated_at DESC", (clean_status,))
            if clean_status
            else self.db.fetchall(f"{_ACCOUNT_SELECT} ORDER BY updated_at DESC")
        )
        visible: list[CrmAccountRecord] = []
        for row in rows:
            acc = _row_to_account(row)
            try:
                assert_account_access(self.db, auth, acc, require_write=False)
            except PermissionError:
                continue
            if clean_search and clean_search not in " ".join([acc.company_name, acc.short_name, acc.tax_code, acc.account_code]).lower():
                continue
            visible.append(acc)
        return visible[safe_offset : safe_offset + safe_limit]

    def update_account(
        self, principal: AuthPrincipal | None, account_id: str, payload: CrmAccountUpdate | Mapping[str, Any]
    ) -> CrmAccountRecord:
        _, existing = self._require_account(principal, account_id, require_write=True)
        data = payload if isinstance(payload, CrmAccountUpdate) else CrmAccountUpdate(**dict(payload))
        new_tax = normalize_tax_code(data.tax_code) if data.tax_code is not None else existing.tax_code
        if new_tax and new_tax != existing.tax_code:
            other = self._find_account_raw_by_tax_code(new_tax)
            if other is not None and other.account_id != existing.account_id:
                raise ValueError(f"Ma so thue (tax_code) '{new_tax}' da thuoc ve tai khoan khac.")
        new_status = _validate_enum(data.status if data.status is not None else existing.status, VALID_ACCOUNT_STATUSES, "status")
        new_company = _pick_nfc(data.company_name, existing.company_name)
        if not new_company:
            raise ValueError("company_name khong duoc de trong.")
        new_web = validate_safe_url(data.website) if data.website is not None else existing.website
        experts = _parse_json_list(data.assigned_expert_ids) if data.assigned_expert_ids is not None else existing.assigned_expert_ids
        meta = dict(data.metadata) if data.metadata is not None else existing.metadata
        now = _now_iso()
        self.db.execute(
            """UPDATE crm_accounts SET tax_code = ?, short_name = ?, company_name = ?, industry_sector = ?,
               address = ?, website = ?, assigned_expert_ids_json = ?, status = ?, sales_company_key = ?,
               drive_root_folder_id = ?, drive_root_web_link = ?, local_root_path = ?, metadata_json = ?,
               updated_at = ? WHERE account_id = ?""",
            (new_tax, _pick_nfc(data.short_name, existing.short_name), new_company,
             _pick_nfc(data.industry_sector, existing.industry_sector), _pick_nfc(data.address, existing.address),
             new_web, json.dumps(experts, ensure_ascii=False), new_status,
             _pick_nfc(data.sales_company_key, existing.sales_company_key),
             _pick_nfc(data.drive_root_folder_id, existing.drive_root_folder_id),
             _pick_nfc(data.drive_root_web_link, existing.drive_root_web_link),
             _pick_nfc(data.local_root_path, existing.local_root_path),
             json.dumps(meta, ensure_ascii=False), now, existing.account_id),
        )
        updated = self._fetch_account_raw(existing.account_id)
        assert updated is not None
        _mirror_account_to_crm_customer(self.db, updated)
        self._sync_account_downstream_safe(updated)
        return updated

    def _sync_account_downstream_safe(self, record: CrmAccountRecord) -> None:
        try:
            from src.crm.unified_sync_service import sync_crm_account_to_downstream

            sync_crm_account_to_downstream(self.db, record.model_dump())
        except Exception as exc:
            logger.debug("Skip CRM downstream sync (%s): %s", record.account_id, exc)

    def delete_account(self, principal: AuthPrincipal | None, account_id: str) -> bool:
        auth = _assert_crm_capability(principal)
        existing = self._fetch_account_raw(account_id)
        if existing is None:
            return False
        _assert_account_owner_or_admin(auth, existing)
        aid = existing.account_id
        for stmt in (
            "DELETE FROM crm_workspace_files WHERE account_id = ?",
            "DELETE FROM crm_workspace_folders WHERE account_id = ?",
            "DELETE FROM crm_activity_logs WHERE account_id = ?",
            "DELETE FROM crm_contacts WHERE account_id = ?",
            "DELETE FROM crm_engagements WHERE customer_id = ?",
            "DELETE FROM crm_customers WHERE customer_id = ?",
            "DELETE FROM crm_accounts WHERE account_id = ?",
        ):
            self.db.execute(stmt, (aid,))
        return True

    def assign_expert(self, principal: AuthPrincipal | None, account_id: str, expert_user_id: str) -> CrmAccountRecord:
        auth = _assert_crm_capability(principal)
        existing = self._fetch_account_raw(account_id)
        if existing is None:
            raise ValueError(f"Khong tim thay khach hang CRM: {account_id!r}")
        _assert_account_owner_or_admin(auth, existing)
        clean_expert = normalize_nfc(expert_user_id)
        if not clean_expert:
            raise ValueError("expert_user_id khong duoc de trong.")
        experts = list(dict.fromkeys([*existing.assigned_expert_ids, clean_expert]))
        updated = self.update_account(auth, existing.account_id, CrmAccountUpdate(assigned_expert_ids=experts))
        self.add_activity_log(
            auth,
            CrmActivityLogCreate(
                account_id=existing.account_id, activity_type="ASSIGN_EXPERT", channel="CRM",
                summary_vi=f"Phan cong chuyen gia '{clean_expert}' phu trach khach hang.",
                details={"expert_user_id": clean_expert},
            ),
        )
        return updated

    def create_contact(self, principal: AuthPrincipal | None, payload: CrmContactCreate | Mapping[str, Any]) -> CrmContactRecord:
        data = payload if isinstance(payload, CrmContactCreate) else CrmContactCreate(**dict(payload))
        _, account = self._require_account(principal, data.account_id, require_write=True)
        full_name = normalize_nfc(data.full_name)
        if not full_name:
            raise ValueError("full_name khong duoc de trong.")
        now = _now_iso()
        cid = f"CRM-CT-{uuid4().hex[:8].upper()}"
        if data.is_primary:
            self.db.execute("UPDATE crm_contacts SET is_primary = 0 WHERE account_id = ?", (account.account_id,))
        self.db.execute(
            """INSERT INTO crm_contacts (contact_id, account_id, full_name, role_title, email, phone,
               zalo_or_telegram, is_primary, notes_vi, owner_id, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (cid, account.account_id, full_name, normalize_nfc(data.role_title), normalize_nfc(data.email),
             normalize_nfc(data.phone), normalize_nfc(data.zalo_or_telegram), 1 if data.is_primary else 0,
             normalize_nfc(data.notes_vi), account.owner_id, now, now),
        )
        return _row_to_contact(self.db.fetchone(f"{_CONTACT_SELECT} WHERE contact_id = ?", (cid,)))  # type: ignore[arg-type]

    def list_contacts(self, principal: AuthPrincipal | None, account_id: str) -> list[CrmContactRecord]:
        _, account = self._require_account(principal, account_id, require_write=False)
        rows = self.db.fetchall(
            f"{_CONTACT_SELECT} WHERE account_id = ? ORDER BY is_primary DESC, created_at ASC", (account.account_id,)
        )
        return [_row_to_contact(r) for r in rows]

    def update_contact(
        self, principal: AuthPrincipal | None, contact_id: str, payload: CrmContactUpdate | Mapping[str, Any]
    ) -> CrmContactRecord:
        auth = _assert_crm_capability(principal)
        row = self.db.fetchone(f"{_CONTACT_SELECT} WHERE contact_id = ?", (normalize_nfc(contact_id),))
        if row is None:
            raise ValueError(f"Khong tim thay lien he CRM: {contact_id!r}")
        existing = _row_to_contact(row)
        _, account = self._require_account(auth, existing.account_id, require_write=True)
        data = payload if isinstance(payload, CrmContactUpdate) else CrmContactUpdate(**dict(payload))
        is_primary = bool(data.is_primary) if data.is_primary is not None else existing.is_primary
        if data.is_primary is True:
            self.db.execute("UPDATE crm_contacts SET is_primary = 0 WHERE account_id = ?", (account.account_id,))
        new_name = _pick_nfc(data.full_name, existing.full_name)
        if not new_name:
            raise ValueError("full_name khong duoc de trong.")
        now = _now_iso()
        self.db.execute(
            """UPDATE crm_contacts SET full_name = ?, role_title = ?, email = ?, phone = ?,
               zalo_or_telegram = ?, is_primary = ?, notes_vi = ?, updated_at = ? WHERE contact_id = ?""",
            (new_name, _pick_nfc(data.role_title, existing.role_title), _pick_nfc(data.email, existing.email),
             _pick_nfc(data.phone, existing.phone), _pick_nfc(data.zalo_or_telegram, existing.zalo_or_telegram),
             1 if is_primary else 0, _pick_nfc(data.notes_vi, existing.notes_vi), now, existing.contact_id),
        )
        return _row_to_contact(self.db.fetchone(f"{_CONTACT_SELECT} WHERE contact_id = ?", (existing.contact_id,)))  # type: ignore[arg-type]

    def delete_contact(self, principal: AuthPrincipal | None, contact_id: str) -> bool:
        auth = _assert_crm_capability(principal)
        row = self.db.fetchone(f"{_CONTACT_SELECT} WHERE contact_id = ?", (normalize_nfc(contact_id),))
        if row is None:
            return False
        existing = _row_to_contact(row)
        account = self._fetch_account_raw(existing.account_id)
        if account is not None:
            assert_account_access(self.db, auth, account, require_write=True)
        self.db.execute("DELETE FROM crm_contacts WHERE contact_id = ?", (existing.contact_id,))
        return True

    def _fetch_engagement_raw(self, engagement_id: str) -> CrmEngagementRecord | None:
        clean_id = normalize_nfc(engagement_id)
        if not clean_id:
            return None
        row = self.db.fetchone(f"{_ENGAGEMENT_SELECT} WHERE engagement_id = ?", (clean_id,))
        return _row_to_engagement(row) if row is not None else None

    def create_engagement(self, principal: AuthPrincipal | None, payload: CrmEngagementCreate | Mapping[str, Any]) -> CrmEngagementRecord:
        data = payload if isinstance(payload, CrmEngagementCreate) else CrmEngagementCreate(**dict(payload))
        _, account = self._require_account(principal, data.account_id, require_write=True)
        _mirror_account_to_crm_customer(self.db, account)
        b_line, act_group, svc_type = _resolve_business_line_mapping(data.business_line, data.service_type)
        stage = _validate_enum(data.hitl_stage or "NONE", VALID_HITL_STAGES, "hitl_stage")
        life = _validate_enum(data.lifecycle_status or "LEAD", VALID_LIFECYCLE_STATUSES, "lifecycle_status")

        eng_id = f"CRM-E-{uuid4().hex[:8].upper()}"
        eng_code = _clean_code(data.engagement_code or f"{account.account_code}_{b_line}", "ENG")
        if self.db.fetchone("SELECT 1 FROM crm_engagements WHERE engagement_code = ?", (eng_code,)) is not None:
            eng_code = f"{eng_code[:38]}_{uuid4().hex[:6].upper()}"
        now = _now_iso()
        stds = _parse_json_list(data.standards)
        expert_id = normalize_nfc(data.assigned_expert_id)
        self.db.execute(
            """INSERT INTO crm_engagements (engagement_id, customer_id, engagement_code, service_type,
               activity_group, standards_json, sales_session_id, delivery_task_id, hitl_stage,
               lifecycle_status, owner_id, assigned_expert_id, sync_status, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)""",
            (eng_id, account.account_id, eng_code, svc_type, act_group, json.dumps(stds, ensure_ascii=False),
             normalize_nfc(data.sales_session_id), normalize_nfc(data.delivery_task_id),
             stage, life, account.owner_id, expert_id, now, now),
        )
        if expert_id and expert_id not in account.assigned_expert_ids:
            self.db.execute(
                "UPDATE crm_accounts SET assigned_expert_ids_json = ?, updated_at = ? WHERE account_id = ?",
                (json.dumps([*account.assigned_expert_ids, expert_id], ensure_ascii=False), now, account.account_id),
            )
        rec = self._fetch_engagement_raw(eng_id)
        assert rec is not None
        return rec

    def get_engagement(self, principal: AuthPrincipal | None, engagement_id: str) -> CrmEngagementRecord | None:
        auth = _assert_crm_capability(principal)
        eng = self._fetch_engagement_raw(engagement_id)
        if eng is None:
            return None
        self._require_account(auth, eng.account_id, require_write=False)
        return eng

    def list_engagements(
        self, principal: AuthPrincipal | None, *, account_id: str = "", business_line: str = "", limit: int = 100
    ) -> list[CrmEngagementRecord]:
        auth = _assert_crm_capability(principal)
        clean_aid = normalize_nfc(account_id)
        clean_bl = _validate_enum(business_line, VALID_BUSINESS_LINES, "business_line") if normalize_nfc(business_line) else ""
        if clean_aid:
            account = self._fetch_account_raw(clean_aid)
            if account is None:
                return []
            assert_account_access(self.db, auth, account, require_write=False)
            rows = self.db.fetchall(f"{_ENGAGEMENT_SELECT} WHERE customer_id = ? ORDER BY updated_at DESC", (account.account_id,))
        else:
            rows = self.db.fetchall(f"{_ENGAGEMENT_SELECT} ORDER BY updated_at DESC")

        safe_limit = max(1, min(500, int(limit or 100)))
        out: list[CrmEngagementRecord] = []
        cache: dict[str, CrmAccountRecord | None] = {}
        for row in rows:
            eng = _row_to_engagement(row)
            if clean_bl and eng.business_line != clean_bl:
                continue
            acc = cache.setdefault(eng.account_id, self._fetch_account_raw(eng.account_id))
            if acc is None:
                continue
            try:
                assert_account_access(self.db, auth, acc, require_write=False)
                out.append(eng)
            except PermissionError:
                continue
            if len(out) >= safe_limit:
                break
        return out

    def update_engagement(
        self, principal: AuthPrincipal | None, engagement_id: str, payload: CrmEngagementUpdate | Mapping[str, Any]
    ) -> CrmEngagementRecord:
        auth = _assert_crm_capability(principal)
        existing = self._fetch_engagement_raw(engagement_id)
        if existing is None:
            raise ValueError(f"Khong tim thay nghiep vu CRM: {engagement_id!r}")
        _, account = self._require_account(auth, existing.account_id, require_write=True)
        data = payload if isinstance(payload, CrmEngagementUpdate) else CrmEngagementUpdate(**dict(payload))
        bl_in = data.business_line if data.business_line is not None else existing.business_line
        svc_in = data.service_type if data.service_type is not None else existing.service_type
        _, act_group, svc_type = _resolve_business_line_mapping(bl_in, svc_in)
        stage = _validate_enum(data.hitl_stage if data.hitl_stage is not None else existing.hitl_stage, VALID_HITL_STAGES, "hitl_stage")
        life = _validate_enum(data.lifecycle_status if data.lifecycle_status is not None else existing.lifecycle_status, VALID_LIFECYCLE_STATUSES, "lifecycle_status")
        stds = _parse_json_list(data.standards) if data.standards is not None else existing.standards
        now = _now_iso()
        self.db.execute(
            """UPDATE crm_engagements SET service_type = ?, activity_group = ?, standards_json = ?,
               sales_session_id = ?, delivery_task_id = ?, hitl_stage = ?, lifecycle_status = ?,
               assigned_expert_id = ?, folder_name = ?, drive_folder_id = ?, local_folder_path = ?,
               sync_status = ?, updated_at = ? WHERE engagement_id = ?""",
            (svc_type, act_group, json.dumps(stds, ensure_ascii=False),
             _pick_nfc(data.sales_session_id, existing.sales_session_id),
             _pick_nfc(data.delivery_task_id, existing.delivery_task_id),
             stage, life, _pick_nfc(data.assigned_expert_id, existing.assigned_expert_id),
             _pick_nfc(data.folder_name, existing.folder_name), _pick_nfc(data.drive_folder_id, existing.drive_folder_id),
             _pick_nfc(data.local_folder_path, existing.local_folder_path),
             _pick_nfc(data.sync_status, existing.sync_status).upper(), now, existing.engagement_id),
        )
        updated = self._fetch_engagement_raw(existing.engagement_id)
        assert updated is not None
        return updated

    def assign_expert_to_engagement(
        self, principal: AuthPrincipal | None, engagement_id: str, expert_user_id: str
    ) -> CrmEngagementRecord:
        auth = _assert_crm_capability(principal)
        existing = self._fetch_engagement_raw(engagement_id)
        if existing is None:
            raise ValueError(f"Khong tim thay nghiep vu CRM: {engagement_id!r}")
        account = self._fetch_account_raw(existing.account_id)
        if account is None:
            raise ValueError(f"Khong tim thay khach hang CRM: {existing.account_id!r}")
        _assert_account_owner_or_admin(auth, account)
        clean_expert = normalize_nfc(expert_user_id)
        if not clean_expert:
            raise ValueError("expert_user_id khong duoc de trong.")
        experts = list(dict.fromkeys([*account.assigned_expert_ids, clean_expert]))
        self.update_account(auth, account.account_id, CrmAccountUpdate(assigned_expert_ids=experts))
        updated = self.update_engagement(auth, existing.engagement_id, CrmEngagementUpdate(assigned_expert_id=clean_expert))
        self.add_activity_log(
            auth,
            CrmActivityLogCreate(
                account_id=account.account_id, engagement_id=existing.engagement_id,
                activity_type="ASSIGN_EXPERT", channel="CRM",
                summary_vi=f"Phan cong chuyen gia '{clean_expert}' cho nghiep vu {existing.engagement_code}.",
                details={"expert_user_id": clean_expert, "engagement_id": existing.engagement_id},
            ),
        )
        return updated

    def add_activity_log(
        self, principal: AuthPrincipal | None, payload: CrmActivityLogCreate | Mapping[str, Any]
    ) -> CrmActivityLogRecord:
        data = payload if isinstance(payload, CrmActivityLogCreate) else CrmActivityLogCreate(**dict(payload))
        auth, account = self._require_account(principal, data.account_id, require_write=True)
        summary = normalize_nfc(data.summary_vi)
        if not summary:
            raise ValueError("summary_vi khong duoc de trong.")
        log_id = f"CRM-LOG-{uuid4().hex[:10].upper()}"
        now = _now_iso()
        act_type = normalize_nfc(data.activity_type).upper() or "NOTE"
        channel = normalize_nfc(data.channel).upper() or "WEB"
        eng_id = normalize_nfc(data.engagement_id)
        self.db.execute(
            """INSERT INTO crm_activity_logs (log_id, account_id, engagement_id, activity_type,
               channel, summary_vi, details_json, actor_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (log_id, account.account_id, eng_id, act_type, channel, summary,
             json.dumps(data.details or {}, ensure_ascii=False), auth.user_id, now),
        )
        return CrmActivityLogRecord(
            log_id=log_id, account_id=account.account_id, engagement_id=eng_id, activity_type=act_type,
            channel=channel, summary_vi=summary, details=dict(data.details or {}), actor_id=auth.user_id, created_at=now,
        )

    def list_activity_logs(
        self, principal: AuthPrincipal | None, account_id: str, *, engagement_id: str = "", limit: int = 100
    ) -> list[CrmActivityLogRecord]:
        _, account = self._require_account(principal, account_id, require_write=False)
        safe_limit = max(1, min(500, int(limit or 100)))
        clean_eid = normalize_nfc(engagement_id)
        base_cols = "SELECT log_id, account_id, engagement_id, activity_type, channel, summary_vi, details_json, actor_id, created_at FROM crm_activity_logs"
        if clean_eid:
            rows = self.db.fetchall(
                f"{base_cols} WHERE account_id = ? AND engagement_id = ? ORDER BY created_at DESC LIMIT ?",
                (account.account_id, clean_eid, safe_limit),
            )
        else:
            rows = self.db.fetchall(
                f"{base_cols} WHERE account_id = ? ORDER BY created_at DESC LIMIT ?",
                (account.account_id, safe_limit),
            )
        return [_row_to_activity_log(r) for r in rows]

    def _resolve_handoff_account(
        self, auth: AuthPrincipal, *, company_name: str, tax_code: str, sales_company_key: str, assigned_expert_id: str
    ) -> CrmAccountRecord:
        norm_tax = normalize_tax_code(tax_code)
        experts = [normalize_nfc(assigned_expert_id)] if normalize_nfc(assigned_expert_id) else []
        if norm_tax:
            return self.create_account(
                auth,
                CrmAccountCreate(
                    tax_code=norm_tax, company_name=company_name,
                    sales_company_key=sales_company_key, assigned_expert_ids=experts, status="ACTIVE",
                ),
                upsert_by_tax_code=True,
            )
        clean_key = normalize_nfc(sales_company_key)
        if clean_key:
            for row in self.db.fetchall(f"{_ACCOUNT_SELECT} WHERE sales_company_key = ? ORDER BY updated_at DESC", (clean_key,)):
                cand = _row_to_account(row)
                try:
                    assert_account_access(self.db, auth, cand, require_write=True)
                    merged = list(dict.fromkeys([*cand.assigned_expert_ids, *experts]))
                    return self.update_account(auth, cand.account_id, CrmAccountUpdate(company_name=company_name, assigned_expert_ids=merged))
                except PermissionError:
                    continue
        return self.create_account(auth, CrmAccountCreate(company_name=company_name, sales_company_key=clean_key, assigned_expert_ids=experts, status="ACTIVE"))

    def _upsert_handoff_engagement(
        self, auth: AuthPrincipal, account_id: str, *, business_line: str, standards: list[str],
        sales_session_id: str, delivery_task_id: str, assigned_expert_id: str
    ) -> CrmEngagementRecord:
        existing_eng: CrmEngagementRecord | None = None
        for cand in self.list_engagements(auth, account_id=account_id, limit=200):
            if (delivery_task_id and cand.delivery_task_id == delivery_task_id) or (sales_session_id and cand.sales_session_id == sales_session_id):
                existing_eng = cand
                break
        lifecycle = "IN_DELIVERY" if delivery_task_id else "CONTRACTED"
        if existing_eng is not None:
            return self.update_engagement(
                auth, existing_eng.engagement_id,
                CrmEngagementUpdate(
                    business_line=business_line,
                    standards=standards or existing_eng.standards,
                    sales_session_id=sales_session_id or existing_eng.sales_session_id,
                    delivery_task_id=delivery_task_id or existing_eng.delivery_task_id,
                    hitl_stage="HITL_1_PLAN",
                    lifecycle_status=lifecycle,
                    assigned_expert_id=assigned_expert_id or existing_eng.assigned_expert_id,
                ),
            )
        return self.create_engagement(
            auth,
            CrmEngagementCreate(
                account_id=account_id, business_line=business_line, standards=standards,
                sales_session_id=sales_session_id, delivery_task_id=delivery_task_id,
                hitl_stage="HITL_1_PLAN", lifecycle_status=lifecycle, assigned_expert_id=assigned_expert_id,
            ),
        )

    def link_sales_and_delivery_handoff(
        self,
        principal: AuthPrincipal | None,
        *,
        company_name: str,
        tax_code: str = "",
        sales_session_id: str = "",
        delivery_task_id: str = "",
        standards: list[str] | None = None,
        sales_company_key: str = "",
        assigned_expert_id: str = "",
        workspace_service: Any = None,
        sales_export_files: list[str | Path] | None = None,
        business_line: str = "CONSULTING",
    ) -> dict[str, Any]:
        """Atomic helper for Sales -> Delivery HITL #1 handoff."""
        auth = _assert_crm_capability(principal)
        clean_company = normalize_nfc(company_name)
        if not clean_company:
            raise ValueError("company_name khong duoc de trong.")
        clean_sales = normalize_nfc(sales_session_id)
        clean_deliv = normalize_nfc(delivery_task_id)
        clean_expert = normalize_nfc(assigned_expert_id)

        account = self._resolve_handoff_account(
            auth, company_name=clean_company, tax_code=tax_code,
            sales_company_key=sales_company_key, assigned_expert_id=clean_expert,
        )
        eng = self._upsert_handoff_engagement(
            auth, account.account_id, business_line=business_line, standards=list(standards or []),
            sales_session_id=clean_sales, delivery_task_id=clean_deliv, assigned_expert_id=clean_expert,
        )

        ws = workspace_service
        if ws is None:
            from src.crm.workspace_drive_service import WorkspaceDriveService

            ws = WorkspaceDriveService(self.db)

        provision_res = ws.provision_account_workspace(auth, account.account_id, engagement_id=eng.engagement_id)
        linked_files = (
            ws.auto_link_sales_outputs(
                auth, account.account_id, list(sales_export_files),
                sales_session_id=clean_sales, engagement_id=eng.engagement_id,
            )
            if sales_export_files
            else []
        )
        target_folder = next((f for f in provision_res.folders if f.folder_key == "01_CONSULTING"), None)
        ws_folder_id = provision_res.drive_root_folder_id or (target_folder.folder_id if target_folder else "")
        ws_folder_link = (
            provision_res.drive_root_web_link
            or (target_folder.drive_web_link if target_folder else "")
            or provision_res.local_root_path
        )
        self.add_activity_log(
            auth,
            CrmActivityLogCreate(
                account_id=account.account_id, engagement_id=eng.engagement_id,
                activity_type="SALES_TO_DELIVERY_HANDOFF", channel="CRM",
                summary_vi=f"Chuyen giao ho so Sales -> Delivery HITL #1 ({eng.engagement_code}).",
                details={"sales_session_id": clean_sales, "delivery_task_id": clean_deliv, "linked_sales_files": len(linked_files)},
            ),
        )
        return {
            "account_id": account.account_id,
            "engagement_id": eng.engagement_id,
            "workspace_folder_id": ws_folder_id,
            "workspace_folder_link": ws_folder_link,
            "linked_sales_files": [f.model_dump() for f in linked_files],
        }
