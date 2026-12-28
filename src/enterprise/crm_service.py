"""Pillar 1: Enterprise CRM Customers, Engagements & 2-Tier Folder Tree Service.

Tất cả truy vấn DB đi qua `DualDatabaseAdapter` với placeholder `?`.
Phân quyền fail-closed qua `src.core.enterprise_rbac`.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
from pathlib import Path
import re
from typing import Any, Callable
import unicodedata
from uuid import uuid4

from src.core.enterprise_rbac import assert_crm_record_access
from src.core.user_auth import AuthPrincipal
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.schema_migrations import CRM_STANDARD_SUBFOLDERS

logger = logging.getLogger("iso_agent.enterprise_crm")

_VALID_ACTIVITY_GROUPS: frozenset[str] = frozenset({"TESTING", "CERTIFICATION", "TRAINING", "CONSULTING"})
_VALID_HITL_STAGES: frozenset[str] = frozenset({"NONE", "HITL_1_PLAN", "HITL_2_DOCS", "HITL_3_FORMS", "HANDED_OVER"})
_VALID_LIFECYCLE: frozenset[str] = frozenset({"LEAD", "QUOTED", "CONTRACTED", "IN_DELIVERY", "COMPLETED", "ARCHIVED"})
_VALID_SUBFOLDER_ROLES: frozenset[str] = frozenset(r for r, _ in CRM_STANDARD_SUBFOLDERS)
_DRIVE_ROOT_LABEL = "99_DU_AN_KHACH_HANG_DAU_RA"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _nfc(raw: Any) -> str:
    return unicodedata.normalize("NFC", str(raw or "").strip())


def _safe_folder_segment(raw: Any, fallback: str = "ITEM") -> str:
    """Chuẩn hóa tên thư mục an toàn cho Windows/Linux/Google Drive (không '..' hoặc ký tự cấm)."""
    text = _nfc(raw).replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", ascii_only).strip("._-")
    cleaned = re.sub(r"\.{2,}", "_", cleaned)
    return cleaned[:60] or fallback


def _assert_crm_write_permission(principal: AuthPrincipal | None) -> None:
    if principal is None:
        raise PermissionError("Từ chối truy cập CRM: thiếu thông tin xác thực.")
    if principal.is_admin or principal.permissions.can_use_sales or principal.permissions.can_use_delivery:
        return
    raise PermissionError("Tài khoản không có quyền tạo hoặc chỉnh sửa hồ sơ CRM.")


def build_crm_folder_tree_plan(
    customer_code: str,
    short_name: str,
    engagement_code: str,
    service_type: str,
    *,
    local_root: Path | str | None = None,
    drive_root_label: str = _DRIVE_ROOT_LABEL,
) -> list[dict[str, Any]]:
    """Sinh kế hoạch cây thư mục 2 tầng + 4 thư mục con chuẩn cho mỗi Doanh nghiệp × Nghiệp vụ."""
    tier1_name = f"{_safe_folder_segment(customer_code, 'KH')}_{_safe_folder_segment(short_name, 'DN')}"
    tier2_name = f"{_safe_folder_segment(engagement_code, 'NV')}_{_safe_folder_segment(service_type, 'ISO')}"
    rel_t1 = tier1_name
    rel_t2 = f"{rel_t1}/{tier2_name}"
    base_local = Path(local_root).resolve() if local_root else None
    clean_drive_root = _safe_folder_segment(drive_root_label, _DRIVE_ROOT_LABEL)

    nodes: list[dict[str, Any]] = [
        {
            "tier_level": 1,
            "subfolder_role": "CUSTOMER_ROOT",
            "folder_name": tier1_name,
            "relative_path": rel_t1,
            "drive_parent_root_label": clean_drive_root,
            "local_path": str(base_local / rel_t1) if base_local else "",
        },
        {
            "tier_level": 2,
            "subfolder_role": "ENGAGEMENT_ROOT",
            "folder_name": tier2_name,
            "relative_path": rel_t2,
            "drive_parent_root_label": clean_drive_root,
            "local_path": str(base_local / tier1_name / tier2_name) if base_local else "",
        },
    ]
    for role, folder_name in CRM_STANDARD_SUBFOLDERS:
        rel_sub = f"{rel_t2}/{folder_name}"
        nodes.append(
            {
                "tier_level": 3,
                "subfolder_role": role,
                "folder_name": folder_name,
                "relative_path": rel_sub,
                "drive_parent_root_label": clean_drive_root,
                "local_path": str(base_local / tier1_name / tier2_name / folder_name) if base_local else "",
            }
        )
    return nodes


def _row_to_customer(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "customer_id": str(row[0]),
        "customer_code": str(row[1]),
        "short_name": str(row[2]),
        "company_name": str(row[3]),
        "tax_code": str(row[4] or ""),
        "industry_sector_code": str(row[5] or ""),
        "sales_company_key": str(row[6] or ""),
        "owner_id": str(row[7] or ""),
        "drive_root_folder_name": str(row[8] or ""),
        "drive_root_folder_id": str(row[9] or ""),
        "local_root_path": str(row[10] or ""),
        "sync_status": str(row[11] or "PENDING"),
        "last_synced_at": str(row[12] or ""),
        "metadata_json": str(row[13] or "{}"),
        "created_at": str(row[14] or ""),
        "updated_at": str(row[15] or ""),
    }


def _row_to_engagement(row: tuple[Any, ...]) -> dict[str, Any]:
    try:
        stds = json.loads(str(row[5] or "[]"))
    except ValueError:
        stds = []
    return {
        "engagement_id": str(row[0]),
        "customer_id": str(row[1]),
        "engagement_code": str(row[2]),
        "service_type": str(row[3]),
        "activity_group": str(row[4]),
        "standards": stds if isinstance(stds, list) else [],
        "sales_session_id": str(row[6] or ""),
        "delivery_task_id": str(row[7] or ""),
        "hitl_stage": str(row[8] or "NONE"),
        "lifecycle_status": str(row[9] or "LEAD"),
        "owner_id": str(row[10] or ""),
        "assigned_expert_id": str(row[11] or ""),
        "folder_name": str(row[12] or ""),
        "drive_folder_id": str(row[13] or ""),
        "local_folder_path": str(row[14] or ""),
        "sync_status": str(row[15] or "PENDING"),
        "last_synced_at": str(row[16] or ""),
        "created_at": str(row[17] or ""),
        "updated_at": str(row[18] or ""),
    }


def _row_to_folder_node(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "node_id": str(row[0]),
        "customer_id": str(row[1]),
        "engagement_id": str(row[2] or ""),
        "parent_node_id": str(row[3] or ""),
        "tier_level": int(row[4] or 1),
        "subfolder_role": str(row[5]),
        "folder_name": str(row[6]),
        "relative_path": str(row[7]),
        "drive_parent_root_label": str(row[8]),
        "drive_folder_id": str(row[9] or ""),
        "drive_web_link": str(row[10] or ""),
        "local_path": str(row[11] or ""),
        "sync_status": str(row[12] or "PENDING"),
        "sync_error": str(row[13] or ""),
        "last_synced_at": str(row[14] or ""),
        "owner_id": str(row[15] or ""),
    }


_CUSTOMER_SELECT = """
    SELECT customer_id, customer_code, short_name, company_name, tax_code,
           industry_sector_code, sales_company_key, owner_id, drive_root_folder_name,
           drive_root_folder_id, local_root_path, sync_status, last_synced_at,
           metadata_json, created_at, updated_at
    FROM crm_customers
"""

_ENGAGEMENT_SELECT = """
    SELECT engagement_id, customer_id, engagement_code, service_type, activity_group,
           standards_json, sales_session_id, delivery_task_id, hitl_stage,
           lifecycle_status, owner_id, assigned_expert_id, folder_name,
           drive_folder_id, local_folder_path, sync_status, last_synced_at,
           created_at, updated_at
    FROM crm_engagements
"""


def create_or_update_customer(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    customer_code: str,
    short_name: str,
    company_name: str,
    tax_code: str = "",
    industry_sector_code: str = "",
    sales_company_key: str = "",
    metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Tạo hoặc cập nhật khách hàng CRM (kiểm tra quyền sở hữu khi cập nhật)."""
    _assert_crm_write_permission(principal)
    assert principal is not None
    code = _safe_folder_segment(customer_code, "").upper()
    s_name = _nfc(short_name)
    c_name = _nfc(company_name)
    if not code or not s_name or not c_name:
        raise ValueError("customer_code, short_name và company_name không được để trống.")

    existing = db.fetchone(f"{_CUSTOMER_SELECT} WHERE customer_code = ?", (code,))
    now = _now_iso()
    root_folder_name = f"{code}_{_safe_folder_segment(s_name, 'DN')}"
    meta_json = json.dumps(metadata or {}, ensure_ascii=False)

    if existing is not None:
        cust = _row_to_customer(existing)
        assert_crm_record_access(principal, cust, db, require_write=True)
        db.execute(
            """
            UPDATE crm_customers
            SET short_name = ?, company_name = ?, tax_code = ?, industry_sector_code = ?,
                sales_company_key = ?, drive_root_folder_name = ?, metadata_json = ?, updated_at = ?
            WHERE customer_id = ?
            """,
            (
                s_name, c_name, _nfc(tax_code), _nfc(industry_sector_code),
                _nfc(sales_company_key), root_folder_name, meta_json, now, cust["customer_id"],
            ),
        )
        updated = db.fetchone(f"{_CUSTOMER_SELECT} WHERE customer_id = ?", (cust["customer_id"],))
        return _row_to_customer(updated)  # type: ignore[arg-type]

    cust_id = f"CRM-C-{uuid4().hex[:8].upper()}"
    db.execute(
        """
        INSERT INTO crm_customers (
            customer_id, customer_code, short_name, company_name, tax_code,
            industry_sector_code, sales_company_key, owner_id, drive_root_folder_name,
            sync_status, metadata_json, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?, ?)
        """,
        (
            cust_id, code, s_name, c_name, _nfc(tax_code),
            _nfc(industry_sector_code), _nfc(sales_company_key),
            principal.canonical_owner_id, root_folder_name, meta_json, now, now,
        ),
    )
    created = db.fetchone(f"{_CUSTOMER_SELECT} WHERE customer_id = ?", (cust_id,))
    return _row_to_customer(created)  # type: ignore[arg-type]


def _upsert_folder_node(
    db: DualDatabaseAdapter,
    *,
    customer_id: str,
    engagement_id: str | None,
    parent_node_id: str | None,
    plan_item: dict[str, Any],
    owner_id: str,
    sync_status: str,
    drive_folder_id: str = "",
    drive_web_link: str = "",
    sync_error: str = "",
) -> dict[str, Any]:
    now = _now_iso()
    existing = db.fetchone("SELECT node_id FROM crm_folder_nodes WHERE relative_path = ?", (plan_item["relative_path"],))
    if existing is not None:
        node_id = str(existing[0])
        db.execute(
            """
            UPDATE crm_folder_nodes
            SET local_path = ?, drive_folder_id = CASE WHEN ? != '' THEN ? ELSE drive_folder_id END,
                drive_web_link = CASE WHEN ? != '' THEN ? ELSE drive_web_link END,
                sync_status = ?, sync_error = ?, last_synced_at = ?, updated_at = ?
            WHERE node_id = ?
            """,
            (
                plan_item["local_path"], drive_folder_id, drive_folder_id,
                drive_web_link, drive_web_link, sync_status, sync_error, now, now, node_id,
            ),
        )
    else:
        node_id = f"CRM-F-{uuid4().hex[:10].upper()}"
        db.execute(
            """
            INSERT INTO crm_folder_nodes (
                node_id, customer_id, engagement_id, parent_node_id, tier_level,
                subfolder_role, folder_name, relative_path, drive_parent_root_label,
                drive_folder_id, drive_web_link, local_path, sync_status, sync_error,
                last_synced_at, owner_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                node_id, customer_id, engagement_id, parent_node_id, plan_item["tier_level"],
                plan_item["subfolder_role"], plan_item["folder_name"], plan_item["relative_path"],
                plan_item["drive_parent_root_label"], drive_folder_id, drive_web_link,
                plan_item["local_path"], sync_status, sync_error, now, owner_id, now, now,
            ),
        )
    row = db.fetchone(
        """
        SELECT node_id, customer_id, engagement_id, parent_node_id, tier_level,
               subfolder_role, folder_name, relative_path, drive_parent_root_label,
               drive_folder_id, drive_web_link, local_path, sync_status, sync_error,
               last_synced_at, owner_id
        FROM crm_folder_nodes WHERE node_id = ?
        """,
        (node_id,),
    )
    return _row_to_folder_node(row)  # type: ignore[arg-type]


def _sync_single_folder_node(
    plan_item: dict[str, Any],
    *,
    create_local_dirs: bool,
    sync_drive: bool,
    drive_sync_fn: Callable[[dict[str, Any]], dict[str, str]] | None,
) -> tuple[str, str, str, str]:
    if create_local_dirs and plan_item["local_path"]:
        Path(plan_item["local_path"]).mkdir(parents=True, exist_ok=True)
    if not sync_drive:
        return ("DRY_RUN" if create_local_dirs else "PENDING", "", "", "")
    if drive_sync_fn is None:
        return ("DRY_RUN", "", "", "")
    try:
        res = drive_sync_fn(plan_item) or {}
        return ("SYNCED", str(res.get("drive_folder_id") or ""), str(res.get("drive_web_link") or ""), "")
    except Exception as exc:
        logger.warning("Đồng bộ Google Drive thất bại cho %s: %s", plan_item["relative_path"], exc)
        return ("ERROR", "", "", str(exc)[:240])


def create_engagement_with_folders(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    customer_id: str,
    engagement_code: str,
    service_type: str,
    activity_group: str = "CONSULTING",
    standards: list[str] | None = None,
    sales_session_id: str = "",
    delivery_task_id: str = "",
    hitl_stage: str = "NONE",
    lifecycle_status: str = "LEAD",
    assigned_expert_id: str = "",
    local_root: Path | str | None = None,
    create_local_dirs: bool = False,
    sync_drive: bool = False,
    drive_sync_fn: Callable[[dict[str, Any]], dict[str, str]] | None = None,
) -> dict[str, Any]:
    """Tạo nghiệp vụ CRM kèm đầy đủ cây 6 node thư mục (Tầng 1 -> Tầng 2 -> 4 thư mục con chuẩn)."""
    _assert_crm_write_permission(principal)
    assert principal is not None
    cust_row = db.fetchone(f"{_CUSTOMER_SELECT} WHERE customer_id = ?", (_nfc(customer_id),))
    if cust_row is None:
        raise ValueError(f"Không tìm thấy khách hàng CRM: {customer_id!r}")
    customer = _row_to_customer(cust_row)
    assert_crm_record_access(principal, customer, db, require_write=True)

    eng_code = _safe_folder_segment(engagement_code, "").upper()
    svc_type = _nfc(service_type)
    act_group = _nfc(activity_group).upper() or "CONSULTING"
    stage = _nfc(hitl_stage).upper() or "NONE"
    life = _nfc(lifecycle_status).upper() or "LEAD"
    if not eng_code or not svc_type:
        raise ValueError("engagement_code và service_type không được để trống.")
    if act_group not in _VALID_ACTIVITY_GROUPS:
        raise ValueError(f"activity_group không hợp lệ: {activity_group!r}")
    if stage not in _VALID_HITL_STAGES:
        raise ValueError(f"hitl_stage không hợp lệ: {hitl_stage!r}")
    if life not in _VALID_LIFECYCLE:
        raise ValueError(f"lifecycle_status không hợp lệ: {lifecycle_status!r}")

    plan = build_crm_folder_tree_plan(
        customer["customer_code"], customer["short_name"], eng_code, svc_type, local_root=local_root
    )
    now = _now_iso()
    eng_id = f"CRM-E-{uuid4().hex[:8].upper()}"
    db.execute(
        """
        INSERT INTO crm_engagements (
            engagement_id, customer_id, engagement_code, service_type, activity_group,
            standards_json, sales_session_id, delivery_task_id, hitl_stage, lifecycle_status,
            owner_id, assigned_expert_id, folder_name, local_folder_path, sync_status,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
        """,
        (
            eng_id, customer["customer_id"], eng_code, svc_type, act_group,
            json.dumps(list(standards or []), ensure_ascii=False), _nfc(sales_session_id),
            _nfc(delivery_task_id), stage, life, customer["owner_id"], _nfc(assigned_expert_id),
            plan[1]["folder_name"], plan[1]["local_path"], now, now,
        ),
    )

    nodes: list[dict[str, Any]] = []
    t1_id: str | None = None
    t2_id: str | None = None
    for item in plan:
        status, drive_id, drive_link, err = _sync_single_folder_node(
            item, create_local_dirs=create_local_dirs, sync_drive=sync_drive, drive_sync_fn=drive_sync_fn
        )
        parent = None if item["tier_level"] == 1 else (t1_id if item["tier_level"] == 2 else t2_id)
        eng_ref = None if item["tier_level"] == 1 else eng_id
        node = _upsert_folder_node(
            db, customer_id=customer["customer_id"], engagement_id=eng_ref, parent_node_id=parent,
            plan_item=item, owner_id=customer["owner_id"], sync_status=status,
            drive_folder_id=drive_id, drive_web_link=drive_link, sync_error=err,
        )
        if item["tier_level"] == 1:
            t1_id = node["node_id"]
        elif item["tier_level"] == 2:
            t2_id = node["node_id"]
        nodes.append(node)

    eng_status = nodes[1]["sync_status"]
    db.execute(
        "UPDATE crm_engagements SET drive_folder_id = ?, sync_status = ?, last_synced_at = ?, updated_at = ? WHERE engagement_id = ?",
        (nodes[1]["drive_folder_id"], eng_status, now, now, eng_id),
    )
    eng_row = db.fetchone(f"{_ENGAGEMENT_SELECT} WHERE engagement_id = ?", (eng_id,))
    return {"engagement": _row_to_engagement(eng_row), "folders": nodes}  # type: ignore[arg-type]


def list_customers_for_principal(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    limit: int = 100,
) -> list[dict[str, Any]]:
    if principal is None:
        return []
    safe_limit = max(1, min(500, int(limit or 100)))
    rows = db.fetchall(f"{_CUSTOMER_SELECT} ORDER BY updated_at DESC LIMIT ?", (safe_limit,))
    out: list[dict[str, Any]] = []
    for row in rows:
        item = _row_to_customer(row)
        try:
            assert_crm_record_access(principal, item, db, require_write=False)
            out.append(item)
        except PermissionError:
            continue
    return out


def list_engagements_for_principal(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    customer_id: str = "",
    limit: int = 100,
) -> list[dict[str, Any]]:
    if principal is None:
        return []
    safe_limit = max(1, min(500, int(limit or 100)))
    clean_cid = _nfc(customer_id)
    if clean_cid:
        rows = db.fetchall(f"{_ENGAGEMENT_SELECT} WHERE customer_id = ? ORDER BY updated_at DESC LIMIT ?", (clean_cid, safe_limit))
    else:
        rows = db.fetchall(f"{_ENGAGEMENT_SELECT} ORDER BY updated_at DESC LIMIT ?", (safe_limit,))
    out: list[dict[str, Any]] = []
    for row in rows:
        item = _row_to_engagement(row)
        try:
            assert_crm_record_access(principal, item, db, require_write=False)
            out.append(item)
        except PermissionError:
            continue
    return out


def get_engagement_folder_tree(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    engagement_id: str,
) -> dict[str, Any]:
    if principal is None:
        raise PermissionError("Từ chối truy cập cây thư mục CRM: thiếu thông tin xác thực.")
    eng_row = db.fetchone(f"{_ENGAGEMENT_SELECT} WHERE engagement_id = ?", (_nfc(engagement_id),))
    if eng_row is None:
        raise ValueError(f"Không tìm thấy nghiệp vụ CRM: {engagement_id!r}")
    eng = _row_to_engagement(eng_row)
    assert_crm_record_access(principal, eng, db, require_write=False)
    node_rows = db.fetchall(
        """
        SELECT node_id, customer_id, engagement_id, parent_node_id, tier_level,
               subfolder_role, folder_name, relative_path, drive_parent_root_label,
               drive_folder_id, drive_web_link, local_path, sync_status, sync_error,
               last_synced_at, owner_id
        FROM crm_folder_nodes
        WHERE engagement_id = ? OR (customer_id = ? AND tier_level = 1)
        ORDER BY tier_level ASC, subfolder_role ASC
        """,
        (eng["engagement_id"], eng["customer_id"]),
    )
    art_rows = db.fetchall(
        """
        SELECT artifact_link_id, node_id, engagement_id, source_table, source_record_id,
               file_name, mime_type, drive_file_id, drive_web_link, local_file_path,
               content_sha256, sync_status, owner_id, created_at, updated_at
        FROM crm_folder_artifacts WHERE engagement_id = ? ORDER BY created_at DESC
        """,
        (eng["engagement_id"],),
    )
    artifacts = [
        {
            "artifact_link_id": str(r[0]), "node_id": str(r[1]), "engagement_id": str(r[2]),
            "source_table": str(r[3] or ""), "source_record_id": str(r[4] or ""),
            "file_name": str(r[5]), "mime_type": str(r[6] or ""),
            "drive_file_id": str(r[7] or ""), "drive_web_link": str(r[8] or ""),
            "local_file_path": str(r[9] or ""), "content_sha256": str(r[10] or ""),
            "sync_status": str(r[11] or "PENDING"), "owner_id": str(r[12] or ""),
            "created_at": str(r[13] or ""), "updated_at": str(r[14] or ""),
        }
        for r in art_rows
    ]
    return {"engagement": eng, "folders": [_row_to_folder_node(r) for r in node_rows], "artifacts": artifacts}


def link_engagement_artifact(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    engagement_id: str,
    subfolder_role: str,
    file_name: str,
    source_table: str = "",
    source_record_id: str = "",
    mime_type: str = "",
    drive_file_id: str = "",
    drive_web_link: str = "",
    local_file_path: str = "",
    content_sha256: str = "",
    sync_status: str = "PENDING",
) -> dict[str, Any]:
    """Liên kết tệp Sales hoặc tài liệu/biểu mẫu Delivery vào đúng thư mục con chuẩn của CRM."""
    role = _nfc(subfolder_role).upper()
    if role not in _VALID_SUBFOLDER_ROLES:
        raise ValueError(f"subfolder_role không hợp lệ: {subfolder_role!r}")
    clean_file = _nfc(file_name)
    if not clean_file:
        raise ValueError("file_name không được để trống.")
    eng_row = db.fetchone(f"{_ENGAGEMENT_SELECT} WHERE engagement_id = ?", (_nfc(engagement_id),))
    if eng_row is None:
        raise ValueError(f"Không tìm thấy nghiệp vụ CRM: {engagement_id!r}")
    eng = _row_to_engagement(eng_row)
    assert_crm_record_access(principal, eng, db, require_write=True)
    node_row = db.fetchone(
        "SELECT node_id FROM crm_folder_nodes WHERE engagement_id = ? AND subfolder_role = ?",
        (eng["engagement_id"], role),
    )
    if node_row is None:
        raise ValueError(f"Không tìm thấy thư mục con '{role}' của nghiệp vụ '{eng['engagement_id']}'.")
    node_id = str(node_row[0])
    art_id = f"CRM-A-{uuid4().hex[:10].upper()}"
    now = _now_iso()
    db.execute(
        """
        INSERT INTO crm_folder_artifacts (
            artifact_link_id, node_id, engagement_id, source_table, source_record_id,
            file_name, mime_type, drive_file_id, drive_web_link, local_file_path,
            content_sha256, sync_status, owner_id, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            art_id, node_id, eng["engagement_id"], _nfc(source_table), _nfc(source_record_id),
            clean_file, _nfc(mime_type), _nfc(drive_file_id), _nfc(drive_web_link),
            _nfc(local_file_path), _nfc(content_sha256), _nfc(sync_status).upper() or "PENDING",
            eng["owner_id"], now, now,
        ),
    )
    return {
        "artifact_link_id": art_id, "node_id": node_id, "engagement_id": eng["engagement_id"],
        "subfolder_role": role, "file_name": clean_file, "drive_web_link": _nfc(drive_web_link),
        "local_file_path": _nfc(local_file_path), "sync_status": _nfc(sync_status).upper() or "PENDING",
    }
