"""Granular Fail-Closed RBAC Policy & Projection Layer for Enterprise ISO CRM.

Nguyên tắc thiết kế:
- Fail-closed tuyệt đối: `principal is None` bị từ chối mọi truy cập dữ liệu được bảo vệ.
- Không nén quyền thành 1 vai trò loại trừ lẫn nhau: đánh giá theo các vị từ năng lực trực giao
  (`can_use_sales`, `can_use_delivery`, `can_view_pricing_catalog`, `max_discount_pct`) kết hợp
  ngoại lệ `rbac_resource_grants`.
- Không bao giờ đưa trường RBAC (`owner_id`, `user_role`, `is_admin`, `permissions`, ...) vào JSON schema LLM.
- Toàn bộ truy vấn DB đi qua `DualDatabaseAdapter` với placeholder `?`.
"""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
import re
from typing import Any, Literal, Mapping, Sequence
from uuid import uuid4

from src.core.user_auth import AuthPrincipal
from src.knowledge.db_adapter import DualDatabaseAdapter

logger = logging.getLogger("iso_agent.enterprise_rbac")

BusinessPersona = Literal["admin", "hybrid", "sales", "expert", "restricted"]

VALID_RESOURCE_TYPES: frozenset[str] = frozenset(
    {
        "PRICING_COST",
        "PRICING_COMMERCIAL",
        "QUOTE",
        "KNOWLEDGE_DOC",
        "CAPABILITY_DOC",
        "CRM_ENGAGEMENT",
    }
)

COST_PRICE_FIELDS: frozenset[str] = frozenset(
    {
        "cost_price",
        "annual_surveillance_cost",
        "unit_cost_vnd",
        "line_cost_vnd",
        "total_cost_vnd",
    }
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _is_cost_field(field_name: str) -> bool:
    low = str(field_name or "").strip().lower()
    return low in COST_PRICE_FIELDS or "cost_price" in low or low.endswith("_cost") or "_cost_" in low


def _clamp_pct_fail_closed(raw: Any, *, default: float = 0.0) -> float:
    if raw is None or isinstance(raw, bool):
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(val):
        return default
    return max(0.0, min(100.0, val))


def _parse_utc_datetime(raw: str, *, date_only_end_of_day: bool = False) -> datetime:
    clean = str(raw or "").strip()
    if not clean:
        raise ValueError("Empty datetime string.")
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", clean):
        suffix = "T23:59:59+00:00" if date_only_end_of_day else "T00:00:00+00:00"
        return datetime.fromisoformat(f"{clean}{suffix}")
    iso_norm = f"{clean[:-1]}+00:00" if clean.endswith(("Z", "z")) else clean
    dt = datetime.fromisoformat(iso_norm)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _is_grant_unexpired(expires_at: str, now_iso: str) -> bool:
    clean_exp = str(expires_at or "").strip()
    if not clean_exp:
        return True
    try:
        exp_dt = _parse_utc_datetime(clean_exp, date_only_end_of_day=True)
        now_dt = _parse_utc_datetime(now_iso, date_only_end_of_day=False)
        return exp_dt >= now_dt
    except (ValueError, TypeError) as exc:
        logger.warning("Giá trị expires_at/now_iso không hợp lệ (%r / %r), fail-closed: %s", clean_exp, now_iso, exc)
        return False


def resolve_business_persona(principal: AuthPrincipal | None) -> BusinessPersona:
    """Trả về nhãn hiển thị nghiệp vụ (CHỈ dùng hiển thị UI/audit, không thay thế phân quyền trực giao)."""
    if principal is None:
        return "restricted"
    if principal.is_admin:
        return "admin"
    perms = principal.permissions
    if perms.can_use_sales and perms.can_use_delivery:
        return "hybrid"
    if perms.can_use_sales:
        return "sales"
    if perms.can_use_delivery:
        return "expert"
    return "restricted"


def _candidate_grant_user_ids(principal: AuthPrincipal) -> list[str]:
    candidates: list[str] = []
    seen: set[str] = set()
    for raw in [principal.user_id, *sorted(principal.allowed_owner_ids)]:
        clean = str(raw or "").strip()
        if not clean or clean == "*" or clean in seen:
            continue
        seen.add(clean)
        candidates.append(clean)
    return candidates


def get_effective_resource_grant(
    db: DualDatabaseAdapter | None,
    principal: AuthPrincipal | None,
    resource_type: str,
    resource_id: str = "*",
    *,
    now_iso: str | None = None,
) -> dict[str, Any] | None:
    """Tra cứu grant còn hiệu lực trong `rbac_resource_grants` (ưu tiên `resource_id` cụ thể hơn `*`)."""
    if db is None or principal is None:
        return None
    clean_type = str(resource_type or "").strip().upper()
    if clean_type not in VALID_RESOURCE_TYPES:
        return None
    user_ids = _candidate_grant_user_ids(principal)
    if not user_ids:
        return None

    clean_res_id = str(resource_id or "*").strip() or "*"
    now_str = now_iso or _now_iso()

    uid_placeholders = ", ".join("?" for _ in user_ids)
    res_candidates = [clean_res_id] if clean_res_id == "*" else [clean_res_id, "*"]
    res_placeholders = ", ".join("?" for _ in res_candidates)

    sql = f"""
        SELECT grant_id, user_id, resource_type, resource_id, can_read, can_write,
               can_view_cost_price, max_discount_pct_override, granted_by, reason,
               expires_at, is_active, created_at, updated_at
        FROM rbac_resource_grants
        WHERE user_id IN ({uid_placeholders})
          AND resource_type = ?
          AND resource_id IN ({res_placeholders})
          AND is_active = 1
        ORDER BY CASE WHEN resource_id = '*' THEN 1 ELSE 0 END ASC, updated_at DESC
    """
    params: list[Any] = [*user_ids, clean_type, *res_candidates]

    try:
        rows = db.fetchall(sql, tuple(params))
    except Exception as exc:
        logger.warning("Không thể đọc rbac_resource_grants (%s/%s), fail-closed: %s", clean_type, clean_res_id, exc)
        return None

    for row in rows:
        exp_val = str(row[10] or "")
        if not _is_grant_unexpired(exp_val, now_str):
            continue
        raw_override = row[7]
        bounded_override: float | None = None
        if raw_override is not None:
            bounded_override = _clamp_pct_fail_closed(raw_override, default=0.0)
        return {
            "grant_id": str(row[0]),
            "user_id": str(row[1]),
            "resource_type": str(row[2]),
            "resource_id": str(row[3]),
            "can_read": bool(row[4]),
            "can_write": bool(row[5]),
            "can_view_cost_price": bool(row[6]),
            "max_discount_pct_override": bounded_override,
            "granted_by": str(row[8] or ""),
            "reason": str(row[9] or ""),
            "expires_at": exp_val,
            "is_active": bool(row[11]),
            "created_at": str(row[12] or ""),
            "updated_at": str(row[13] or ""),
        }
    return None


def assert_can_manage_rbac_grant(principal: AuthPrincipal | None) -> None:
    """Chỉ Admin mới được cấp/thu hồi `rbac_resource_grants`."""
    if principal is None or not principal.is_admin:
        raise PermissionError("Chỉ Admin mới có quyền quản lý ngoại lệ phân quyền RBAC.")


def grant_resource_access(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    user_id: str,
    resource_type: str,
    resource_id: str = "*",
    can_read: bool = False,
    can_write: bool = False,
    can_view_cost_price: bool = False,
    max_discount_pct_override: float | None = None,
    reason: str = "",
    expires_at: str = "",
    is_active: bool = True,
) -> dict[str, Any]:
    """Cấp hoặc cập nhật ngoại lệ quyền theo tài nguyên (chỉ Admin)."""
    assert_can_manage_rbac_grant(principal)
    assert principal is not None

    clean_uid = str(user_id or "").strip()
    if not clean_uid or clean_uid == "*":
        raise ValueError("user_id cấp quyền không được rỗng hoặc là wildcard '*'.")

    clean_type = str(resource_type or "").strip().upper()
    if clean_type not in VALID_RESOURCE_TYPES:
        raise ValueError(f"resource_type không hợp lệ: {resource_type!r}")

    clean_res_id = str(resource_id or "*").strip() or "*"

    bounded_override: float | None = None
    if max_discount_pct_override is not None:
        val = float(max_discount_pct_override)
        if not math.isfinite(val) or val < 0.0 or val > 100.0:
            raise ValueError("max_discount_pct_override phải nằm trong khoảng [0, 100].")
        bounded_override = val

    clean_expires = str(expires_at or "").strip()
    if clean_expires:
        clean_expires = _parse_utc_datetime(clean_expires, date_only_end_of_day=True).isoformat()

    now = _now_iso()
    grant_id = f"GRT-{uuid4().hex[:12].upper()}"
    db.execute(
        """
        INSERT INTO rbac_resource_grants (
            grant_id, user_id, resource_type, resource_id, can_read, can_write,
            can_view_cost_price, max_discount_pct_override, granted_by, reason,
            expires_at, is_active, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(user_id, resource_type, resource_id) DO UPDATE SET
            can_read = excluded.can_read,
            can_write = excluded.can_write,
            can_view_cost_price = excluded.can_view_cost_price,
            max_discount_pct_override = excluded.max_discount_pct_override,
            granted_by = excluded.granted_by,
            reason = excluded.reason,
            expires_at = excluded.expires_at,
            is_active = excluded.is_active,
            updated_at = excluded.updated_at
        """,
        (
            grant_id,
            clean_uid,
            clean_type,
            clean_res_id,
            1 if can_read else 0,
            1 if can_write else 0,
            1 if can_view_cost_price else 0,
            bounded_override,
            principal.canonical_owner_id,
            str(reason or "").strip(),
            clean_expires,
            1 if is_active else 0,
            now,
            now,
        ),
    )
    row = db.fetchone(
        """
        SELECT grant_id, user_id, resource_type, resource_id, can_read, can_write,
               can_view_cost_price, max_discount_pct_override, granted_by, reason,
               expires_at, is_active, created_at, updated_at
        FROM rbac_resource_grants
        WHERE user_id = ? AND resource_type = ? AND resource_id = ?
        """,
        (clean_uid, clean_type, clean_res_id),
    )
    if row is None:
        raise RuntimeError("Không thể đọc lại bản ghi rbac_resource_grants vừa lưu.")
    return {
        "grant_id": str(row[0]),
        "user_id": str(row[1]),
        "resource_type": str(row[2]),
        "resource_id": str(row[3]),
        "can_read": bool(row[4]),
        "can_write": bool(row[5]),
        "can_view_cost_price": bool(row[6]),
        "max_discount_pct_override": float(row[7]) if row[7] is not None else None,
        "granted_by": str(row[8] or ""),
        "reason": str(row[9] or ""),
        "expires_at": str(row[10] or ""),
        "is_active": bool(row[11]),
        "created_at": str(row[12] or ""),
        "updated_at": str(row[13] or ""),
    }


def revoke_resource_access(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    user_id: str,
    resource_type: str,
    resource_id: str = "*",
) -> bool:
    """Thu hồi ngoại lệ quyền (giữ vết audit bằng is_active=0, chỉ Admin)."""
    assert_can_manage_rbac_grant(principal)
    clean_uid = str(user_id or "").strip()
    if not clean_uid or clean_uid == "*":
        raise ValueError("user_id thu hồi quyền không được rỗng hoặc là wildcard '*'.")
    clean_type = str(resource_type or "").strip().upper()
    clean_res_id = str(resource_id or "*").strip() or "*"
    existing = db.fetchone(
        "SELECT grant_id FROM rbac_resource_grants WHERE user_id = ? AND resource_type = ? AND resource_id = ?",
        (clean_uid, clean_type, clean_res_id),
    )
    if existing is None:
        return False
    db.execute(
        "UPDATE rbac_resource_grants SET is_active = 0, updated_at = ? WHERE grant_id = ?",
        (_now_iso(), str(existing[0])),
    )
    return True


def can_view_commercial_pricing(
    principal: AuthPrincipal | None,
    db: DualDatabaseAdapter | None = None,
    *,
    resource_id: str = "*",
    resource_type: str = "PRICING_COMMERCIAL",
) -> bool:
    """Kiểm tra quyền xem giá bán thương mại (`sell_price`, `multi_org_quotes`)."""
    if principal is None:
        return False
    if principal.is_admin:
        return True
    perms = principal.permissions
    if perms.can_use_sales and perms.can_view_pricing_catalog:
        return True

    check_types = (
        ("QUOTE", "PRICING_COMMERCIAL")
        if str(resource_type).upper() == "QUOTE"
        else ("PRICING_COMMERCIAL", "QUOTE")
    )
    for rtype in check_types:
        grant = get_effective_resource_grant(db, principal, rtype, resource_id)
        if grant is not None and grant["can_read"]:
            return True
    return False


def can_view_cost_price(
    principal: AuthPrincipal | None,
    db: DualDatabaseAdapter | None = None,
    *,
    resource_id: str = "*",
) -> bool:
    """Chỉ Admin hoặc user có grant `PRICING_COST` (`can_view_cost_price=1`) mới xem được giá vốn."""
    if principal is None:
        return False
    if principal.is_admin:
        return True
    grant = get_effective_resource_grant(db, principal, "PRICING_COST", resource_id)
    return bool(grant is not None and grant["can_view_cost_price"])


def _strip_cost_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if not _is_cost_field(k)}


def project_pricing_row_for_principal(
    row: Mapping[str, Any],
    principal: AuthPrincipal | None,
    db: DualDatabaseAdapter | None = None,
    *,
    resource_id: str = "",
) -> dict[str, Any]:
    """Lọc/ẩn giá vốn theo RBAC fail-closed trên từng dòng bảng giá dịch vụ."""
    if principal is None:
        raise PermissionError("Từ chối truy cập bảng giá: thiếu thông tin xác thực.")
    rid = str(resource_id or row.get("catalog_item_id") or row.get("service_code") or "*").strip() or "*"
    if not can_view_commercial_pricing(principal, db, resource_id=rid, resource_type="PRICING_COMMERCIAL"):
        raise PermissionError("Tài khoản không có quyền xem thông tin giá thương mại.")
    if can_view_cost_price(principal, db, resource_id=rid):
        return dict(row)
    return _strip_cost_fields(row)


def assert_quote_access(
    principal: AuthPrincipal | None,
    quote: Mapping[str, Any],
    db: DualDatabaseAdapter | None = None,
    *,
    require_write: bool = False,
) -> None:
    """Cô lập quyền sở hữu báo giá (`multi_org_quotes`) + ngoại lệ `QUOTE` grant."""
    if principal is None:
        raise PermissionError("Từ chối truy cập báo giá: thiếu thông tin xác thực.")
    if principal.is_admin:
        return
    owner_id = str(quote.get("owner_id") or "").strip()
    if owner_id and owner_id in principal.allowed_owner_ids:
        return
    qid = str(quote.get("quote_id") or "*").strip() or "*"
    grant = get_effective_resource_grant(db, principal, "QUOTE", qid)
    if grant is not None:
        if require_write and grant["can_write"]:
            return
        if (not require_write) and (grant["can_read"] or grant["can_write"]):
            return
    raise PermissionError("Bạn không có quyền truy cập báo giá của người dùng khác.")


def project_quote_for_principal(
    quote: Mapping[str, Any],
    principal: AuthPrincipal | None,
    db: DualDatabaseAdapter | None = None,
    *,
    items: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Chiếu dữ liệu báo giá đa tổ chức + các dòng item theo RBAC fail-closed (ẩn giá vốn nếu không có quyền)."""
    if principal is None:
        raise PermissionError("Từ chối truy cập báo giá: thiếu thông tin xác thực.")
    assert_quote_access(principal, quote, db, require_write=False)

    raw_quote_id = str(quote.get("quote_id") or "").strip()
    qid = raw_quote_id or "*"
    if not can_view_commercial_pricing(principal, db, resource_id=qid, resource_type="QUOTE"):
        raise PermissionError("Tài khoản không có quyền xem thông tin giá thương mại trên báo giá.")

    allow_cost = can_view_cost_price(principal, db, resource_id=qid)
    projected = dict(quote) if allow_cost else _strip_cost_fields(quote)

    raw_items = items if items is not None else quote.get("items")
    if isinstance(raw_items, Sequence) and not isinstance(raw_items, (str, bytes)):
        projected_items: list[dict[str, Any]] = []
        for item in raw_items:
            if not isinstance(item, Mapping):
                continue
            item_quote_id = str(item.get("quote_id") or "").strip()
            if raw_quote_id and item_quote_id and item_quote_id != raw_quote_id:
                raise ValueError(
                    f"Item quote_id ({item_quote_id!r}) không khớp với quote_id ({raw_quote_id!r})."
                )
            item_rid = str(item.get("catalog_item_id") or qid).strip() or "*"
            item_allow_cost = allow_cost or can_view_cost_price(principal, db, resource_id=item_rid)
            projected_items.append(dict(item) if item_allow_cost else _strip_cost_fields(item))
        projected["items"] = projected_items

    return projected


def validate_quote_discount_cap(
    principal: AuthPrincipal | None,
    requested_discount_pct: float,
    *,
    item_max_discount_pct: float = 100.0,
    db: DualDatabaseAdapter | None = None,
    resource_id: str = "*",
) -> float:
    """Kiểm tra trần chiết khấu theo `max_discount_pct` của dịch vụ và giới hạn user/grant."""
    if principal is None:
        raise PermissionError("Từ chối áp dụng chiết khấu: thiếu thông tin xác thực.")

    req = float(requested_discount_pct)
    if not math.isfinite(req) or req < 0.0 or req > 100.0:
        raise ValueError("requested_discount_pct phải nằm trong khoảng [0, 100].")

    bounded_item_cap = _clamp_pct_fail_closed(item_max_discount_pct, default=0.0)

    if principal.is_admin:
        return 100.0

    quote_grant = get_effective_resource_grant(db, principal, "QUOTE", resource_id)
    comm_grant = get_effective_resource_grant(db, principal, "PRICING_COMMERCIAL", resource_id)
    active_grant = quote_grant if (quote_grant and quote_grant.get("max_discount_pct_override") is not None) else comm_grant

    has_sales_right = principal.permissions.can_use_sales and principal.permissions.can_view_pricing_catalog
    has_grant_right = bool(
        (quote_grant and (quote_grant["can_read"] or quote_grant["can_write"]))
        or (comm_grant and (comm_grant["can_read"] or comm_grant["can_write"]))
    )
    if not (has_sales_right or has_grant_right):
        raise PermissionError("Tài khoản không có quyền thương mại để đề xuất chiết khấu.")

    if active_grant is not None and active_grant.get("max_discount_pct_override") is not None:
        user_cap = _clamp_pct_fail_closed(active_grant.get("max_discount_pct_override"), default=0.0)
    else:
        user_cap = _clamp_pct_fail_closed(principal.permissions.max_discount_pct, default=0.0)

    effective_max = min(bounded_item_cap, user_cap)
    if req > effective_max + 1e-6:
        raise PermissionError(
            f"Chiết khấu yêu cầu ({req:.2f}%) vượt trần cho phép ({effective_max:.2f}%)."
        )
    return effective_max


def assert_can_write_pricing_catalog(principal: AuthPrincipal | None) -> None:
    """Chỉ Admin mới được thêm/sửa giá vốn, giá bán và trần `max_discount_pct` trong catalog."""
    if principal is None or not principal.is_admin:
        raise PermissionError("Chỉ Admin mới có quyền chỉnh sửa bảng giá và trần chiết khấu.")


def assert_can_manage_capability_doc(
    principal: AuthPrincipal | None,
    db: DualDatabaseAdapter | None = None,
    *,
    cert_id: str = "",
) -> None:
    """Chuyên gia (`can_use_delivery`) hoặc Admin (hoặc user có grant `CAPABILITY_DOC` write) được quản lý văn bản năng lực."""
    if principal is None:
        raise PermissionError("Từ chối quản lý văn bản năng lực: thiếu thông tin xác thực.")
    if principal.is_admin or principal.permissions.can_use_delivery:
        return
    rid = str(cert_id or "*").strip() or "*"
    grant = get_effective_resource_grant(db, principal, "CAPABILITY_DOC", rid)
    if grant is not None and grant["can_write"]:
        return
    raise PermissionError("Tài khoản không có quyền tạo/sửa văn bản năng lực kỹ thuật.")


def assert_crm_record_access(
    principal: AuthPrincipal | None,
    record: Mapping[str, Any],
    db: DualDatabaseAdapter | None = None,
    *,
    require_write: bool = False,
) -> None:
    """Kiểm tra cô lập theo `owner_id`, `assigned_expert_id` hoặc grant `CRM_ENGAGEMENT`."""
    if principal is None:
        raise PermissionError("Từ chối truy cập hồ sơ CRM: thiếu thông tin xác thực.")
    if principal.is_admin:
        return

    owner_id = str(record.get("owner_id") or "").strip()
    if owner_id and owner_id in principal.allowed_owner_ids:
        return

    assigned_expert = str(record.get("assigned_expert_id") or "").strip()
    if assigned_expert and (
        assigned_expert == principal.user_id or assigned_expert in principal.allowed_owner_ids
    ):
        return

    rid = (
        str(
            record.get("engagement_id")
            or record.get("customer_id")
            or record.get("node_id")
            or record.get("artifact_link_id")
            or "*"
        ).strip()
        or "*"
    )
    grant = get_effective_resource_grant(db, principal, "CRM_ENGAGEMENT", rid)
    if grant is not None:
        if require_write and grant["can_write"]:
            return
        if (not require_write) and (grant["can_read"] or grant["can_write"]):
            return

    raise PermissionError("Bạn không có quyền truy cập hồ sơ CRM của người dùng khác.")


def can_access_knowledge_doc(
    principal: AuthPrincipal | None,
    doc: Mapping[str, Any],
    db: DualDatabaseAdapter | None = None,
) -> bool:
    """Lọc tài liệu trong `knowledge_document_catalog` theo `publish_status`, `visibility_scope` và RBAC grant."""
    if principal is None:
        return False
    if principal.is_admin:
        return True

    doc_id = str(doc.get("doc_id") or "*").strip() or "*"
    grant = get_effective_resource_grant(db, principal, "KNOWLEDGE_DOC", doc_id)
    has_grant = bool(grant is not None and grant["can_read"])

    pub_status = str(doc.get("publish_status") or "PUBLISHED").strip().upper()
    if pub_status in {"DRAFT", "ARCHIVED"}:
        return has_grant
    if pub_status not in {"PUBLISHED", "INTERNAL_ONLY"}:
        return False

    req_perm = str(doc.get("required_permission") or "").strip()
    if req_perm and not has_grant:
        if req_perm.lower() == "admin":
            return False
        if not bool(getattr(principal.permissions, req_perm, False)):
            return False

    scope = str(doc.get("visibility_scope") or "GENERAL").strip().upper()
    perms = principal.permissions
    if scope == "GENERAL":
        return bool(perms.can_use_sales or perms.can_use_delivery or perms.can_use_chat or has_grant)
    if scope == "SALES_ONLY":
        return bool(perms.can_use_sales or has_grant)
    if scope == "EXPERT_ONLY":
        return bool(perms.can_use_delivery or has_grant)
    if scope == "ADMIN_ONLY":
        return False
    if scope == "RESTRICTED":
        return has_grant
    return False


def filter_knowledge_docs_for_principal(
    docs: Sequence[Mapping[str, Any]],
    principal: AuthPrincipal | None,
    db: DualDatabaseAdapter | None = None,
) -> list[dict[str, Any]]:
    """Trả về danh sách tài liệu Knowledge Hub mà `principal` được phép xem (fail-closed)."""
    if principal is None:
        return []
    return [dict(d) for d in docs if can_access_knowledge_doc(principal, d, db)]


def can_access_capability_doc(
    principal: AuthPrincipal | None,
    cert: Mapping[str, Any],
    db: DualDatabaseAdapter | None = None,
) -> bool:
    """Lọc chứng chỉ / văn bản năng lực (`capability_certificates`) theo `publish_status` và quyền."""
    if principal is None:
        return False
    if principal.is_admin:
        return True

    cert_id = str(cert.get("cert_id") or "*").strip() or "*"
    grant = get_effective_resource_grant(db, principal, "CAPABILITY_DOC", cert_id)
    has_grant = bool(grant is not None and grant["can_read"])

    pub_status = str(cert.get("publish_status") or "PUBLISHED").strip().upper()
    perms = principal.permissions
    if pub_status == "PUBLISHED":
        return bool(perms.can_use_sales or perms.can_use_delivery or has_grant)
    if pub_status in {"DRAFT", "ARCHIVED"}:
        return bool(perms.can_use_delivery or has_grant)
    return False


def filter_capability_docs_for_principal(
    certs: Sequence[Mapping[str, Any]],
    principal: AuthPrincipal | None,
    db: DualDatabaseAdapter | None = None,
) -> list[dict[str, Any]]:
    """Trả về danh sách chứng chỉ/văn bản năng lực được phép xem (fail-closed)."""
    if principal is None:
        return []
    return [dict(c) for c in certs if can_access_capability_doc(principal, c, db)]
