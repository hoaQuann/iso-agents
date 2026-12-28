"""Multi-Organization Sales Pricing Catalog Profiles & Custom Package Naming Service.

Allows Admin to create/edit/clone full Sales pricing matrices (4x7 mandays, ISO matrix,
combos, discounts, product services) for ANY partner organization (ISOCERT, ISSQ, QUACERT,
TQC, testing labs, custom orgs) with organization-specific package labels, and syncs
entries cleanly into `service_pricing_catalog` for CRM comparison & Pricing Studio.
"""

from __future__ import annotations

import copy
from datetime import datetime, timezone
import json
import logging
from typing import Any
import unicodedata
from uuid import uuid4

from src.core.enterprise_rbac import assert_can_write_pricing_catalog
from src.core.user_auth import AuthPrincipal
from src.crm.capability_service import ensure_registry_ready, normalize_nfc
from src.crm.pricing_service import encode_item_meta
from src.knowledge.db_adapter import DualDatabaseAdapter

logger = logging.getLogger("iso_agent.org_pricing_profiles")

DEFAULT_PACKAGE_NAMING: dict[str, str] = {
    "option_1_label_vi": "Phương án 1: Đào tạo & Tư vấn trọn gói + Chứng nhận",
    "option_2_label_vi": "Phương án 2: Chuẩn hóa tinh gọn + Chứng nhận",
    "standardization_label_vi": "Chuẩn hóa hệ thống (PA2)",
    "training_package_label_vi": "Đào tạo & Chuyển giao hệ thống",
    "certification_package_label_vi": "Chứng nhận Hệ thống & Sản phẩm",
    "combo_section_label_vi": "Gói Combo tích hợp ưu đãi",
}

_VALID_ORG_TYPES: frozenset[str] = frozenset(
    {"CERT_BODY", "TESTING_LAB", "INSPECTION_BODY", "CALIBRATION_BODY", "TRAINING_CONSULTING", "PARTNER"}
)
_SCALE_KEYS: tuple[str, ...] = ("SMALL", "SMALL_TO_MEDIUM", "MEDIUM_TO_LARGE", "LARGE")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm_org_code(raw: Any) -> str:
    txt = unicodedata.normalize("NFC", str(raw or "")).strip().upper()
    cleaned = "".join(ch for ch in txt if ch.isalnum() or ch in ("_", "-"))
    return cleaned[:40]


def _normalize_package_naming(raw: dict[str, Any] | None) -> dict[str, str]:
    merged = dict(DEFAULT_PACKAGE_NAMING)
    if isinstance(raw, dict):
        for key, default_val in DEFAULT_PACKAGE_NAMING.items():
            val = normalize_nfc(raw.get(key, ""))
            merged[key] = val[:160] if val else default_val
    return merged


def _safe_float(raw: Any, default: float = 0.0) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    return val if val >= 0.0 else default


def _table_exists(db: DualDatabaseAdapter, table_name: str) -> bool:
    row = db.fetchone(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table_name,),
    )
    return row is not None


def ensure_org_pricing_profiles_table(db: DualDatabaseAdapter) -> None:
    """Idempotently ensure `provider_organizations`, `service_pricing_catalog` & profile table exist."""
    ensure_registry_ready(db)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS org_pricing_catalog_profiles (
            org_code TEXT PRIMARY KEY,
            org_name TEXT NOT NULL,
            org_type TEXT NOT NULL DEFAULT 'CERT_BODY',
            package_naming_json TEXT NOT NULL DEFAULT '{}',
            catalog_json TEXT NOT NULL DEFAULT '{}',
            updated_by TEXT NOT NULL DEFAULT 'admin',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )


def _upsert_provider_org(
    db: DualDatabaseAdapter,
    *,
    org_code: str,
    org_name: str,
    org_type: str = "CERT_BODY",
) -> str:
    clean_code = _norm_org_code(org_code)
    if not clean_code:
        raise ValueError("Mã tổ chức (`org_code`) không được để trống.")
    clean_name = normalize_nfc(org_name) or clean_code
    clean_type = str(org_type or "CERT_BODY").strip().upper()
    if clean_type not in _VALID_ORG_TYPES:
        clean_type = "PARTNER"
    existing = db.fetchone(
        "SELECT org_id FROM provider_organizations WHERE UPPER(org_code) = ? LIMIT 1",
        (clean_code,),
    )
    now = _now_iso()
    if existing is not None:
        org_id = str(existing[0])
        if org_name:
            db.execute(
                "UPDATE provider_organizations SET org_name = ?, org_type = ?, is_active = 1, updated_at = ? WHERE org_id = ?",
                (clean_name, clean_type, now, org_id),
            )
        return org_id

    org_id = f"ORG-{clean_code}"
    is_prio = 1 if clean_code in ("ISOCERT", "ISSQ", "QUACERT", "TQC") else 0
    rank = {"ISOCERT": 1, "ISSQ": 2, "QUACERT": 3, "TQC": 4}.get(clean_code, 50)
    db.execute(
        """
        INSERT INTO provider_organizations (
            org_id, org_code, org_name, org_type, is_priority, priority_rank,
            tax_code, website_url, drive_folder_id, is_active, metadata_json, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, '', '', '', 1, '{}', ?, ?)
        """,
        (org_id, clean_code, clean_name, clean_type, is_prio, rank, now, now),
    )
    return org_id


def _load_profile_row(db: DualDatabaseAdapter, org_code: str) -> dict[str, Any] | None:
    row = db.fetchone(
        """
        SELECT org_code, org_name, org_type, package_naming_json, catalog_json, updated_by, created_at, updated_at
        FROM org_pricing_catalog_profiles
        WHERE UPPER(org_code) = ? LIMIT 1
        """,
        (_norm_org_code(org_code),),
    )
    if row is None:
        return None
    try:
        naming = json.loads(str(row[3] or "{}"))
    except ValueError:
        naming = {}
    try:
        cat = json.loads(str(row[4] or "{}"))
    except ValueError:
        cat = {}
    return {
        "org_code": str(row[0]),
        "org_name": str(row[1]),
        "org_type": str(row[2] or "CERT_BODY"),
        "package_naming": _normalize_package_naming(naming),
        "catalog": cat if isinstance(cat, dict) else {},
        "updated_by": str(row[5] or "admin"),
        "created_at": str(row[6] or ""),
        "updated_at": str(row[7] or ""),
    }


def _merge_profile_into_orgs(merged: dict[str, dict[str, Any]], row: tuple[Any, ...]) -> None:
    code = _norm_org_code(row[0])
    if not code:
        return
    try:
        naming = json.loads(str(row[3] or "{}"))
    except ValueError:
        naming = {}
    entry = merged.get(code) or {
        "org_code": code,
        "org_name": str(row[1] or code),
        "org_type": str(row[2] or "CERT_BODY"),
        "is_priority": code == "ISOCERT",
        "priority_rank": 1 if code == "ISOCERT" else 80,
    }
    entry["has_custom_catalog"] = True
    entry["package_naming"] = _normalize_package_naming(naming)
    entry["updated_at"] = str(row[4] or entry.get("updated_at") or "")
    merged[code] = entry


def list_pricing_catalog_orgs(db: DualDatabaseAdapter) -> list[dict[str, Any]]:
    """List all organizations available for Sales pricing catalogs & user org assignment (ISOCERT first)."""
    ensure_org_pricing_profiles_table(db)
    merged: dict[str, dict[str, Any]] = {}
    org_rows = db.fetchall(
        """
        SELECT org_code, org_name, org_type, is_priority, priority_rank, updated_at
        FROM provider_organizations
        WHERE is_active = 1
        ORDER BY is_priority DESC, priority_rank ASC, org_code ASC
        """
    )
    for r in org_rows:
        code = _norm_org_code(r[0])
        if not code:
            continue
        merged[code] = {
            "org_code": code,
            "org_name": str(r[1] or code),
            "org_type": str(r[2] or "CERT_BODY"),
            "is_priority": bool(r[3]),
            "priority_rank": int(r[4] or 100),
            "has_custom_catalog": False,
            "package_naming": dict(DEFAULT_PACKAGE_NAMING),
            "updated_at": str(r[5] or ""),
        }
    prof_rows = db.fetchall(
        "SELECT org_code, org_name, org_type, package_naming_json, updated_at FROM org_pricing_catalog_profiles"
    )
    for r in prof_rows:
        _merge_profile_into_orgs(merged, r)
    if "ISOCERT" not in merged:
        merged["ISOCERT"] = {
            "org_code": "ISOCERT", "org_name": "ISOCERT", "org_type": "CERT_BODY",
            "is_priority": True, "priority_rank": 1, "has_custom_catalog": False,
            "package_naming": dict(DEFAULT_PACKAGE_NAMING), "updated_at": "",
        }
    items = list(merged.values())
    items.sort(key=lambda x: (0 if x["org_code"] == "ISOCERT" else 1, 0 if x["is_priority"] else 1, x["priority_rank"], x["org_code"]))
    return items


def _upsert_catalog_sync_row(
    db: DualDatabaseAdapter,
    *,
    org_id: str,
    activity_group: str,
    service_code: str,
    service_name_vi: str,
    scale_tier: str,
    unit_label: str,
    sell_price: float,
    annual_surveillance_sell: float = 0.0,
    iaf_fee_vnd: float = 0.0,
    vat_rate_percent: float = 5.0,
    max_discount_pct: float = 10.0,
    notes_vi: str = "",
    meta: dict[str, Any] | None = None,
    updated_by: str = "admin",
) -> None:
    now = _now_iso()
    existing = db.fetchone(
        """
        SELECT catalog_item_id FROM service_pricing_catalog
        WHERE org_id = ? AND activity_group = ? AND service_code = ? AND scale_tier = ?
        """,
        (org_id, activity_group, service_code, scale_tier),
    )
    item_id = str(existing[0]) if existing is not None else f"PRC-{uuid4().hex[:10].upper()}"
    encoded_notes = encode_item_meta(notes_vi, meta or {})
    db.execute(
        """
        INSERT INTO service_pricing_catalog (
            catalog_item_id, org_id, activity_group, service_code, service_name_vi,
            scale_tier, unit_label, base_currency, cost_price, sell_price,
            annual_surveillance_cost, annual_surveillance_sell, iaf_fee_vnd,
            vat_rate_percent, max_discount_pct, lead_time_days, effective_from,
            effective_to, is_active, notes_vi, updated_by, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'VND', 0.0, ?, 0.0, ?, ?, ?, ?, 0, '', '', 1, ?, ?, ?, ?)
        ON CONFLICT(org_id, activity_group, service_code, scale_tier) DO UPDATE SET
            service_name_vi = excluded.service_name_vi,
            unit_label = excluded.unit_label,
            sell_price = excluded.sell_price,
            annual_surveillance_sell = excluded.annual_surveillance_sell,
            iaf_fee_vnd = excluded.iaf_fee_vnd,
            vat_rate_percent = excluded.vat_rate_percent,
            max_discount_pct = excluded.max_discount_pct,
            is_active = 1,
            notes_vi = excluded.notes_vi,
            updated_by = excluded.updated_by,
            updated_at = excluded.updated_at
        """,
        (
            item_id, org_id, activity_group, service_code, normalize_nfc(service_name_vi),
            scale_tier, normalize_nfc(unit_label) or "Gói", sell_price, annual_surveillance_sell,
            iaf_fee_vnd, vat_rate_percent, max_discount_pct, encoded_notes, updated_by, now, now,
        ),
    )


def _sync_training_and_std_rows(
    db: DualDatabaseAdapter,
    *,
    org_id: str,
    org_code: str,
    sched: dict[str, Any],
    vat: float,
    train_pkg_label: str,
    std_pkg_label: str,
    updated_by: str,
) -> int:
    count = 0
    for sc in _SCALE_KEYS:
        row = sched.get(sc) or {}
        if not isinstance(row, dict):
            continue
        bd = row.get("training_mandays_breakdown") or {}
        total_md = sum(_safe_float(bd.get(k), 0.0) for k in bd)
        retail = _safe_float(row.get("training_retail_rate"), 6_000_000.0)
        if retail > 0:
            _upsert_catalog_sync_row(
                db, org_id=org_id, activity_group="TRAINING", service_code="PA1_TRAINING",
                service_name_vi=f"{train_pkg_label} ({sc})", scale_tier=sc, unit_label="Gói",
                sell_price=round(total_md * retail, 0), vat_rate_percent=vat,
                notes_vi=f"Đơn giá {int(retail):,} đ/manday x {total_md:g} MD ({org_code})",
                meta={"delivery_mode": "IN_HOUSE", "billing_unit": "DAY", "package_label": train_pkg_label},
                updated_by=updated_by,
            )
            count += 1
        std_fee = row.get("system_standardization_fee")
        if std_fee is not None and _safe_float(std_fee, 0.0) > 0:
            _upsert_catalog_sync_row(
                db, org_id=org_id, activity_group="CONSULTING", service_code="PA2_STANDARDIZATION",
                service_name_vi=f"{std_pkg_label} ({sc})", scale_tier=sc, unit_label="Gói",
                sell_price=_safe_float(std_fee, 0.0), vat_rate_percent=vat,
                notes_vi=f"{std_pkg_label} ({org_code})",
                meta={"consulting_package": "SINGLE_MS", "package_label": std_pkg_label},
                updated_by=updated_by,
            )
            count += 1
    return count


def _sync_iso_matrix_rows(
    db: DualDatabaseAdapter,
    *,
    org_id: str,
    org_code: str,
    iso_matrix: list[Any],
    vat: float,
    iaf_default: float,
    cert_pkg_label: str,
    updated_by: str,
) -> int:
    count = 0
    for iso in iso_matrix:
        if not isinstance(iso, dict):
            continue
        code = _norm_org_code(iso.get("code") or iso.get("short_label"))
        if not code:
            continue
        short_label = normalize_nfc(iso.get("short_label") or code)
        iaf_fee = _safe_float(iso.get("iaf_fee_per_mark"), iaf_default) if iso.get("iaf_eligible", True) else 0.0
        for sc in _SCALE_KEYS:
            cell = (iso.get("scales") or {}).get(sc) or {}
            if not isinstance(cell, dict):
                continue
            cn_fee = _safe_float(cell.get("certification_fee"), 0.0)
            gs_fee = _safe_float(cell.get("annual_surveillance_fee"), 0.0)
            if cn_fee <= 0 and gs_fee <= 0:
                continue
            _upsert_catalog_sync_row(
                db, org_id=org_id, activity_group="CERTIFICATION", service_code=code,
                service_name_vi=f"{cert_pkg_label} — {short_label}", scale_tier=sc, unit_label="Gói",
                sell_price=cn_fee, annual_surveillance_sell=gs_fee, iaf_fee_vnd=iaf_fee,
                vat_rate_percent=vat, notes_vi=f"{short_label} ({org_code})",
                meta={"package_label": cert_pkg_label, "accreditation_marks": ["IAF"] if iaf_fee > 0 else []},
                updated_by=updated_by,
            )
            count += 1
    return count


def _sync_product_service_rows(
    db: DualDatabaseAdapter,
    *,
    org_id: str,
    org_code: str,
    product_services: list[Any],
    vat: float,
    updated_by: str,
) -> int:
    count = 0
    for ps in product_services:
        if not isinstance(ps, dict):
            continue
        pcode = _norm_org_code(ps.get("code"))
        if not pcode:
            continue
        pname = normalize_nfc(ps.get("name") or pcode)
        grp_raw = str(ps.get("category") or "CONSULTING").upper()
        act_grp = grp_raw if grp_raw in ("TESTING", "CERTIFICATION", "TRAINING", "CONSULTING") else "CONSULTING"
        _upsert_catalog_sync_row(
            db, org_id=org_id, activity_group=act_grp, service_code=pcode,
            service_name_vi=pname, scale_tier="ALL", unit_label=normalize_nfc(ps.get("unit_label") or "Gói"),
            sell_price=_safe_float(ps.get("unit_price"), 0.0), vat_rate_percent=vat,
            notes_vi=f"{pname} ({org_code})", meta={"package_label": pname}, updated_by=updated_by,
        )
        count += 1
    return count


def _sync_catalog_dict_to_service_pricing(
    db: DualDatabaseAdapter,
    *,
    org_id: str,
    org_code: str,
    catalog: dict[str, Any],
    package_naming: dict[str, str],
    updated_by: str,
) -> int:
    vat = min(100.0, _safe_float(catalog.get("vat_rate_percent"), 5.0))
    iaf_default = _safe_float((catalog.get("iaf_config") or {}).get("default_fee_per_mark"), 6_000_000.0)
    train_pkg_label = package_naming.get("training_package_label_vi") or "Đào tạo & Chuyển giao hệ thống"
    std_pkg_label = package_naming.get("standardization_label_vi") or "Chuẩn hóa hệ thống (PA2)"
    cert_pkg_label = package_naming.get("certification_package_label_vi") or "Chứng nhận Hệ thống"
    c1 = _sync_training_and_std_rows(
        db, org_id=org_id, org_code=org_code, sched=catalog.get("base_training_schedule") or {},
        vat=vat, train_pkg_label=train_pkg_label, std_pkg_label=std_pkg_label, updated_by=updated_by,
    )
    c2 = _sync_iso_matrix_rows(
        db, org_id=org_id, org_code=org_code, iso_matrix=list(catalog.get("iso_pricing_matrix") or []),
        vat=vat, iaf_default=iaf_default, cert_pkg_label=cert_pkg_label, updated_by=updated_by,
    )
    c3 = _sync_product_service_rows(
        db, org_id=org_id, org_code=org_code, product_services=list(catalog.get("product_services") or []),
        vat=vat, updated_by=updated_by,
    )
    return c1 + c2 + c3


def _record_org_pricing_audit(
    db: DualDatabaseAdapter,
    *,
    org_code: str,
    actor: str,
    reason: str,
    snapshot: dict[str, Any],
) -> str:
    audit_id = f"AUD-ORG-{uuid4().hex[:8].upper()}"
    if not _table_exists(db, "sales_pricing_audit_log"):
        return audit_id
    try:
        db.execute(
            """
            INSERT INTO sales_pricing_audit_log (audit_id, updated_by, reason, snapshot_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                audit_id, actor, f"[ORG:{org_code}] {normalize_nfc(reason or 'Cập nhật bảng giá tổ chức')}",
                json.dumps(snapshot, ensure_ascii=False), _now_iso(),
            ),
        )
    except Exception as exc:
        logger.debug("Bỏ qua ghi sales_pricing_audit_log cho %s: %s", org_code, exc)
    return audit_id


def get_org_pricing_catalog(
    db: DualDatabaseAdapter,
    org_code: str = "ISOCERT",
    *,
    fallback_isocert_catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return full Sales pricing catalog & custom package naming for a given org."""
    ensure_org_pricing_profiles_table(db)
    clean_code = _norm_org_code(org_code) or "ISOCERT"
    prof = _load_profile_row(db, clean_code)
    if prof is not None and prof["catalog"]:
        cat = copy.deepcopy(prof["catalog"])
        cat["package_naming"] = prof["package_naming"]
        return {
            "org_code": prof["org_code"],
            "org_name": prof["org_name"],
            "org_type": prof["org_type"],
            "has_custom_catalog": True,
            "package_naming": prof["package_naming"],
            "catalog": cat,
        }

    org_row = db.fetchone(
        "SELECT org_name, org_type FROM provider_organizations WHERE UPPER(org_code) = ? LIMIT 1",
        (clean_code,),
    )
    org_name = str(org_row[0]) if org_row else clean_code
    org_type = str(org_row[1]) if org_row else "CERT_BODY"
    cat = copy.deepcopy(fallback_isocert_catalog) if isinstance(fallback_isocert_catalog, dict) else {}
    naming = dict(DEFAULT_PACKAGE_NAMING)
    if clean_code != "ISOCERT":
        naming["certification_package_label_vi"] = f"Chứng nhận Hệ thống & Sản phẩm ({org_name})"
    cat["package_naming"] = naming
    return {
        "org_code": clean_code,
        "org_name": org_name,
        "org_type": org_type,
        "has_custom_catalog": False,
        "package_naming": naming,
        "catalog": cat,
    }


def save_org_pricing_catalog(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    org_code: str,
    catalog: dict[str, Any],
    org_name: str = "",
    org_type: str = "CERT_BODY",
    package_naming: dict[str, Any] | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Admin-only save of an org's pricing catalog + package naming + CRM pricing sync."""
    assert_can_write_pricing_catalog(principal)
    assert principal is not None
    ensure_org_pricing_profiles_table(db)

    clean_code = _norm_org_code(org_code)
    if not clean_code:
        raise ValueError("Mã tổ chức (`org_code`) không được để trống.")
    if not isinstance(catalog, dict) or not catalog:
        raise ValueError("Nội dung bảng giá phải là object khác rỗng.")

    existing_org = db.fetchone(
        "SELECT org_name, org_type FROM provider_organizations WHERE UPPER(org_code) = ? LIMIT 1",
        (clean_code,),
    )
    eff_name = normalize_nfc(org_name) or (str(existing_org[0]) if existing_org else clean_code)
    eff_type = str(org_type or (str(existing_org[1]) if existing_org else "CERT_BODY")).strip().upper()
    org_id = _upsert_provider_org(db, org_code=clean_code, org_name=eff_name, org_type=eff_type)

    naming_src = package_naming if package_naming is not None else catalog.get("package_naming")
    naming = _normalize_package_naming(naming_src if isinstance(naming_src, dict) else None)
    clean_cat = copy.deepcopy(catalog)
    clean_cat["package_naming"] = naming

    now = _now_iso()
    db.execute(
        """
        INSERT INTO org_pricing_catalog_profiles (
            org_code, org_name, org_type, package_naming_json, catalog_json,
            updated_by, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(org_code) DO UPDATE SET
            org_name = excluded.org_name,
            org_type = excluded.org_type,
            package_naming_json = excluded.package_naming_json,
            catalog_json = excluded.catalog_json,
            updated_by = excluded.updated_by,
            updated_at = excluded.updated_at
        """,
        (
            clean_code, eff_name, eff_type,
            json.dumps(naming, ensure_ascii=False),
            json.dumps(clean_cat, ensure_ascii=False),
            principal.canonical_owner_id, now, now,
        ),
    )
    synced_count = _sync_catalog_dict_to_service_pricing(
        db, org_id=org_id, org_code=clean_code, catalog=clean_cat,
        package_naming=naming, updated_by=principal.canonical_owner_id,
    )
    audit_id = _record_org_pricing_audit(
        db, org_code=clean_code, actor=principal.canonical_owner_id,
        reason=reason, snapshot={"org_code": clean_code, "synced_items": synced_count, "package_naming": naming},
    )
    return {
        "ok": True,
        "audit_id": audit_id,
        "org_code": clean_code,
        "org_name": eff_name,
        "org_type": eff_type,
        "synced_items": synced_count,
        "package_naming": naming,
        "catalog": clean_cat,
    }


def create_pricing_org_profile(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    org_code: str,
    org_name: str,
    org_type: str = "CERT_BODY",
    clone_from_org: str = "ISOCERT",
    package_naming: dict[str, Any] | None = None,
    base_catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Admin-only creation of a new partner org pricing catalog (cloning a baseline catalog)."""
    assert_can_write_pricing_catalog(principal)
    assert principal is not None
    ensure_org_pricing_profiles_table(db)

    clean_code = _norm_org_code(org_code)
    if not clean_code:
        raise ValueError("Mã tổ chức (`org_code`) không hợp lệ.")
    clean_name = normalize_nfc(org_name) or clean_code
    src_data = get_org_pricing_catalog(db, clone_from_org or "ISOCERT", fallback_isocert_catalog=base_catalog)
    cloned_cat = copy.deepcopy(src_data.get("catalog") or {})
    if not cloned_cat and isinstance(base_catalog, dict):
        cloned_cat = copy.deepcopy(base_catalog)
    naming = _normalize_package_naming(package_naming) if package_naming else dict(src_data.get("package_naming") or DEFAULT_PACKAGE_NAMING)
    if package_naming is None and clean_code != "ISOCERT":
        naming["certification_package_label_vi"] = f"Chứng nhận Hệ thống & Sản phẩm ({clean_name})"
    return save_org_pricing_catalog(
        db, principal, org_code=clean_code, org_name=clean_name, org_type=org_type,
        catalog=cloned_cat, package_naming=naming,
        reason=f"Khởi tạo bảng giá tổ chức {clean_code} (nhân bản từ {src_data['org_code']})",
    )
