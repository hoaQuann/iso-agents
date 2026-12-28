"""Multi-Organization Sales Pricing Catalog Profiles, Service Capabilities & Flexible Packages.

Single source of truth for what activities each partner organization offers
(`CONSULTING`, `TRAINING`, `CERTIFICATION`, `TESTING`), its 1-N customizable packages,
branding identity (used by Sales DOCX/HTML/PPTX exporters), and org-specific pricing
matrices synced cleanly into `service_pricing_catalog` without ever mutating
ISOCERT's baseline YAML (`configs/sales_kb/pricing_catalog.yaml`).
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

VALID_ACTIVITIES: tuple[str, ...] = ("CONSULTING", "TRAINING", "CERTIFICATION", "TESTING")
VALID_PRICING_MODES: frozenset[str] = frozenset(
    {"MANDAYS_TRAINING", "STANDARDIZATION_FLAT", "CERTIFICATION_ONLY", "TESTING_PER_SAMPLE", "CUSTOM_BUNDLE"}
)
_VALID_ORG_TYPES: frozenset[str] = frozenset(
    {
        "CERT_BODY",
        "CERT_ONLY",
        "TESTING_LAB",
        "INSPECTION_BODY",
        "CALIBRATION_BODY",
        "TRAINING_CONSULTING",
        "PARTNER",
    }
)
DEFAULT_ACTIVITIES_BY_ORG_TYPE: dict[str, list[str]] = {
    "TRAINING_CONSULTING": ["CONSULTING", "TRAINING"],
    "CERT_ONLY": ["CERTIFICATION"],
    "CERT_BODY": ["CERTIFICATION", "TRAINING", "CONSULTING"],
    "TESTING_LAB": ["TESTING"],
    "INSPECTION_BODY": ["TESTING", "CERTIFICATION"],
    "CALIBRATION_BODY": ["TESTING"],
    "PARTNER": ["CONSULTING", "TRAINING", "CERTIFICATION"],
}
ACTIVITY_LABELS_VI: dict[str, str] = {
    "CONSULTING": "Tư vấn",
    "TRAINING": "Đào tạo",
    "CERTIFICATION": "Chứng nhận",
    "TESTING": "Thử nghiệm",
}
DEFAULT_PACKAGE_NAMING: dict[str, str] = {
    "option_1_label_vi": "Phương án 1: Đào tạo & Tư vấn trọn gói + Chứng nhận",
    "option_2_label_vi": "Phương án 2: Chuẩn hóa tinh gọn + Chứng nhận",
    "standardization_label_vi": "Chuẩn hóa hệ thống (PA2)",
    "training_package_label_vi": "Đào tạo & Chuyển giao hệ thống",
    "certification_package_label_vi": "Chứng nhận Hệ thống & Sản phẩm",
    "combo_section_label_vi": "Gói Combo tích hợp ưu đãi",
}
_SCALE_KEYS: tuple[str, ...] = ("SMALL", "SMALL_TO_MEDIUM", "MEDIUM_TO_LARGE", "LARGE")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _norm_org_code(raw: Any) -> str:
    txt = unicodedata.normalize("NFC", str(raw or "")).strip().upper()
    cleaned = "".join(ch for ch in txt if ch.isalnum() or ch in ("_", "-"))
    return cleaned[:40]


def _norm_pkg_code(raw: Any, fallback: str = "PKG_1") -> str:
    txt = unicodedata.normalize("NFC", str(raw or "")).strip().upper()
    cleaned = "".join(ch for ch in txt if ch.isalnum() or ch in ("_", "-"))
    return (cleaned or fallback)[:40]


def _safe_float(raw: Any, default: float = 0.0) -> float:
    try:
        val = float(raw)
    except (TypeError, ValueError):
        return default
    return val if val >= 0.0 else default


def _safe_json_obj(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(str(raw or "{}"))
        return parsed if isinstance(parsed, dict) else {}
    except ValueError:
        return {}


def _safe_json_list(raw: Any) -> list[Any]:
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(str(raw or "[]"))
        return parsed if isinstance(parsed, list) else []
    except ValueError:
        return []


def _table_exists(db: DualDatabaseAdapter, table_name: str) -> bool:
    row = db.fetchone(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
        (table_name,),
    )
    return row is not None


def default_activities_for_org_type(org_type: str) -> list[str]:
    clean_type = str(org_type or "CERT_BODY").strip().upper()
    return list(DEFAULT_ACTIVITIES_BY_ORG_TYPE.get(clean_type, ["CONSULTING", "TRAINING", "CERTIFICATION"]))


def normalize_enabled_activities(raw: Any, org_type: str = "CERT_BODY") -> list[str]:
    """Return deduplicated, ordered list of valid activities (never empty)."""
    items: list[Any] = []
    if isinstance(raw, str):
        items = [s.strip() for s in raw.replace(";", ",").split(",") if s.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    seen: set[str] = set()
    for entry in items:
        code = str(entry or "").strip().upper()
        if code in VALID_ACTIVITIES:
            seen.add(code)
    if not seen:
        return default_activities_for_org_type(org_type)
    return [act for act in VALID_ACTIVITIES if act in seen]


def default_package_naming_for_activities(
    enabled_activities: list[str],
    org_name: str = "",
    org_code: str = "",
) -> dict[str, str]:
    """Generate sensible package naming without appending '+ Chứng nhận' when disabled."""
    acts = set(enabled_activities)
    has_cert = "CERTIFICATION" in acts
    has_tc = "TRAINING" in acts or "CONSULTING" in acts
    has_test = "TESTING" in acts
    suffix = f" ({org_name})" if org_name and org_code != "ISOCERT" else ""
    if has_cert and has_tc:
        return {
            "option_1_label_vi": "Phương án 1: Đào tạo & Tư vấn trọn gói + Chứng nhận",
            "option_2_label_vi": "Phương án 2: Chuẩn hóa tinh gọn + Chứng nhận",
            "standardization_label_vi": "Chuẩn hóa hệ thống (PA2)",
            "training_package_label_vi": "Đào tạo & Chuyển giao hệ thống",
            "certification_package_label_vi": f"Chứng nhận Hệ thống & Sản phẩm{suffix}",
            "combo_section_label_vi": "Gói Combo tích hợp ưu đãi",
        }
    if has_tc and not has_cert:
        return {
            "option_1_label_vi": "Gói 1: Tư vấn & Đào tạo Triển khai Toàn diện",
            "option_2_label_vi": "Gói 2: Chuẩn hóa Hồ sơ & Hệ thống Tinh gọn",
            "standardization_label_vi": "Chuẩn hóa hồ sơ & hệ thống tinh gọn",
            "training_package_label_vi": "Đào tạo & Đồng hành triển khai",
            "certification_package_label_vi": "",
            "combo_section_label_vi": "Ưu đãi gói dịch vụ Tư vấn – Đào tạo",
        }
    if has_cert and not has_tc:
        return {
            "option_1_label_vi": f"Gói Đánh giá Chứng nhận Độc lập{suffix}",
            "option_2_label_vi": "",
            "standardization_label_vi": "",
            "training_package_label_vi": "",
            "certification_package_label_vi": f"Đánh giá Chứng nhận Độc lập (GĐ1 + GĐ2){suffix}",
            "combo_section_label_vi": "Ưu đãi tích hợp nhiều tiêu chuẩn",
        }
    if has_test:
        return {
            "option_1_label_vi": f"Gói Thử nghiệm Chỉ tiêu Chuẩn{suffix}",
            "option_2_label_vi": "",
            "standardization_label_vi": "",
            "training_package_label_vi": "",
            "certification_package_label_vi": "",
            "combo_section_label_vi": "Ưu đãi combo nhiều chỉ tiêu thử nghiệm",
        }
    return dict(DEFAULT_PACKAGE_NAMING)


def _normalize_package_naming(
    raw: dict[str, Any] | None,
    enabled_activities: list[str] | None = None,
    org_name: str = "",
    org_code: str = "",
) -> dict[str, str]:
    base = (
        default_package_naming_for_activities(enabled_activities, org_name=org_name, org_code=org_code)
        if enabled_activities is not None
        else dict(DEFAULT_PACKAGE_NAMING)
    )
    has_cert = True if enabled_activities is None else ("CERTIFICATION" in enabled_activities)
    if isinstance(raw, dict):
        for key in DEFAULT_PACKAGE_NAMING:
            val = normalize_nfc(raw.get(key, ""))
            if not val:
                continue
            if not has_cert and key in ("option_1_label_vi", "option_2_label_vi"):
                val = val.replace(" + Chứng nhận", "").replace("+ Chứng nhận", "").strip()
            if not has_cert and key == "certification_package_label_vi":
                val = ""
            base[key] = val[:160]
    return base


def default_packages_for_activities(
    enabled_activities: list[str],
    org_name: str = "",
    package_naming: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Build clean default 1-N packages strictly matching the org's enabled activities."""
    acts = set(normalize_enabled_activities(enabled_activities))
    naming = package_naming or default_package_naming_for_activities(list(acts), org_name=org_name)
    has_cert = "CERTIFICATION" in acts
    has_train = "TRAINING" in acts
    has_cons = "CONSULTING" in acts
    has_test = "TESTING" in acts

    if has_cert and (has_train or has_cons):
        pa1_acts = [a for a in ("TRAINING", "CONSULTING", "CERTIFICATION") if a in acts]
        pa2_acts = [a for a in ("CONSULTING", "CERTIFICATION") if a in acts] or [a for a in ("TRAINING", "CERTIFICATION") if a in acts]
        return [
            {
                "package_code": "PA1_INTENSIVE",
                "label_vi": naming.get("option_1_label_vi") or "Phương án 1: Đào tạo & Tư vấn trọn gói + Chứng nhận",
                "description_vi": "Đào tạo nhận thức, xây dựng hệ thống, áp dụng thực tế, ĐGNB và đánh giá chứng nhận.",
                "included_activities": pa1_acts,
                "pricing_mode": "MANDAYS_TRAINING",
                "steps_count": 8,
                "is_default": True,
                "is_active": True,
            },
            {
                "package_code": "PA2_BASIC",
                "label_vi": naming.get("option_2_label_vi") or "Phương án 2: Chuẩn hóa tinh gọn + Chứng nhận",
                "description_vi": "Chuẩn hóa hồ sơ hệ thống tinh gọn kết hợp đánh giá chứng nhận.",
                "included_activities": pa2_acts,
                "pricing_mode": "STANDARDIZATION_FLAT",
                "steps_count": 5,
                "is_default": False,
                "is_active": True,
            },
        ]
    if (has_train or has_cons) and not has_cert:
        full_acts = [a for a in ("CONSULTING", "TRAINING") if a in acts]
        lean_acts = ["CONSULTING"] if has_cons else ["TRAINING"]
        return [
            {
                "package_code": "PKG_CONSULT_FULL",
                "label_vi": naming.get("option_1_label_vi") or "Gói 1: Tư vấn & Đào tạo Triển khai Toàn diện",
                "description_vi": "Khảo sát Gap, xây dựng hệ thống, đào tạo nhân sự và đồng hành vận hành (không bao gồm chứng nhận).",
                "included_activities": full_acts,
                "pricing_mode": "MANDAYS_TRAINING" if has_train else "STANDARDIZATION_FLAT",
                "steps_count": 7,
                "is_default": True,
                "is_active": True,
            },
            {
                "package_code": "PKG_CONSULT_LEAN",
                "label_vi": naming.get("option_2_label_vi") or "Gói 2: Chuẩn hóa Hồ sơ & Hệ thống Tinh gọn",
                "description_vi": "Xây dựng và chuẩn hóa bộ tài liệu/quy trình sẵn sàng cho đánh giá chứng nhận bên thứ 3.",
                "included_activities": lean_acts,
                "pricing_mode": "STANDARDIZATION_FLAT",
                "steps_count": 5,
                "is_default": False,
                "is_active": True,
            },
        ]
    if has_cert:
        return [
            {
                "package_code": "PKG_CERT_ONLY",
                "label_vi": naming.get("option_1_label_vi") or "Gói Đánh giá Chứng nhận Độc lập (GĐ1 + GĐ2)",
                "description_vi": "Đánh giá chứng nhận độc lập bên thứ 3, thẩm xét hồ sơ, cấp GCN 03 năm và giám sát định kỳ.",
                "included_activities": ["CERTIFICATION"],
                "pricing_mode": "CERTIFICATION_ONLY",
                "steps_count": 6,
                "is_default": True,
                "is_active": True,
            }
        ]
    return [
        {
            "package_code": "PKG_TEST_STD",
            "label_vi": naming.get("option_1_label_vi") or "Gói Thử nghiệm Chỉ tiêu Chuẩn",
            "description_vi": "Tiếp nhận mẫu, thử nghiệm chỉ tiêu tại phòng lab và trả phiếu kết quả thử nghiệm.",
            "included_activities": ["TESTING"] if has_test else list(acts),
            "pricing_mode": "TESTING_PER_SAMPLE",
            "steps_count": 3,
            "is_default": True,
            "is_active": True,
        }
    ]


def _default_pricing_mode_for_activities(included: list[str], idx: int) -> str:
    inc = set(included)
    if inc == {"CERTIFICATION"}:
        return "CERTIFICATION_ONLY"
    if inc == {"TESTING"}:
        return "TESTING_PER_SAMPLE"
    if idx == 1 and "CONSULTING" in inc and "TRAINING" not in inc:
        return "STANDARDIZATION_FLAT"
    if "TRAINING" in inc:
        return "MANDAYS_TRAINING"
    if "CONSULTING" in inc:
        return "STANDARDIZATION_FLAT"
    return "CUSTOM_BUNDLE"


def _normalize_single_package(raw: Any, idx: int, allowed: set[str]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    label = normalize_nfc(raw.get("label_vi") or raw.get("name") or "")[:160]
    if not label:
        return None
    raw_inc = raw.get("included_activities")
    inc_list = [str(a).strip().upper() for a in (raw_inc or []) if str(a).strip().upper() in allowed]
    if not inc_list:
        return None
    ordered_inc = [a for a in VALID_ACTIVITIES if a in set(inc_list)]
    mode = str(raw.get("pricing_mode") or "").strip().upper()
    if mode not in VALID_PRICING_MODES:
        mode = _default_pricing_mode_for_activities(ordered_inc, idx)
    try:
        steps = max(1, min(20, int(raw.get("steps_count") or 6)))
    except (TypeError, ValueError):
        steps = 6
    return {
        "package_code": _norm_pkg_code(raw.get("package_code"), f"PKG_{idx + 1}"),
        "label_vi": label,
        "description_vi": normalize_nfc(raw.get("description_vi") or "")[:320],
        "included_activities": ordered_inc,
        "pricing_mode": mode,
        "steps_count": steps,
        "is_default": bool(raw.get("is_default", idx == 0)),
        "is_active": bool(raw.get("is_active", True)),
    }


def normalize_packages(
    raw_packages: Any,
    enabled_activities: list[str],
    org_name: str = "",
    package_naming: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Normalize 1-N flexible packages, intersecting activities with `enabled_activities`."""
    allowed = set(normalize_enabled_activities(enabled_activities))
    normalized: list[dict[str, Any]] = []
    seen_codes: set[str] = set()
    if isinstance(raw_packages, list):
        for idx, entry in enumerate(raw_packages):
            item = _normalize_single_package(entry, idx, allowed)
            if item is None:
                continue
            code = item["package_code"]
            if code in seen_codes:
                code = f"{code}_{idx + 1}"[:40]
                item["package_code"] = code
            seen_codes.add(code)
            normalized.append(item)
    if not normalized:
        return default_packages_for_activities(list(allowed), org_name=org_name, package_naming=package_naming)
    if not any(p["is_default"] for p in normalized):
        normalized[0]["is_default"] = True
    return normalized


def normalize_branding(raw_branding: Any, org_code: str, org_name: str) -> dict[str, str]:
    """Normalize organization branding metadata used by DOCX/HTML/PPTX exporters."""
    src = _safe_json_obj(raw_branding)
    clean_code = _norm_org_code(org_code) or "ISOCERT"
    clean_name = normalize_nfc(org_name) or clean_code
    return {
        "display_name": normalize_nfc(src.get("display_name") or clean_name)[:200],
        "short_name": normalize_nfc(src.get("short_name") or clean_code)[:60],
        "slogan": normalize_nfc(src.get("slogan") or "")[:160],
        "address": normalize_nfc(src.get("address") or "")[:240],
        "hotline": normalize_nfc(src.get("hotline") or "")[:60],
        "email": normalize_nfc(src.get("email") or "")[:120],
        "website": normalize_nfc(src.get("website") or "")[:120],
        "logo_path": normalize_nfc(src.get("logo_path") or "")[:240],
    }


def ensure_org_pricing_profiles_table(db: DualDatabaseAdapter) -> None:
    """Idempotently ensure tables & flexible service-profile columns exist."""
    ensure_registry_ready(db)
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS org_pricing_catalog_profiles (
            org_code TEXT PRIMARY KEY,
            org_name TEXT NOT NULL,
            org_type TEXT NOT NULL DEFAULT 'CERT_BODY',
            package_naming_json TEXT NOT NULL DEFAULT '{}',
            catalog_json TEXT NOT NULL DEFAULT '{}',
            enabled_activities_json TEXT NOT NULL DEFAULT '["CONSULTING","TRAINING","CERTIFICATION"]',
            packages_json TEXT NOT NULL DEFAULT '[]',
            branding_json TEXT NOT NULL DEFAULT '{}',
            updated_by TEXT NOT NULL DEFAULT 'admin',
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
        """
    )
    db.ensure_column(
        "org_pricing_catalog_profiles",
        "enabled_activities_json",
        "TEXT NOT NULL DEFAULT '[\"CONSULTING\",\"TRAINING\",\"CERTIFICATION\"]'",
    )
    db.ensure_column("org_pricing_catalog_profiles", "packages_json", "TEXT NOT NULL DEFAULT '[]'")
    db.ensure_column("org_pricing_catalog_profiles", "branding_json", "TEXT NOT NULL DEFAULT '{}'")


def _mirror_metadata_to_provider_org(
    db: DualDatabaseAdapter,
    *,
    org_id: str,
    enabled_activities: list[str],
    packages: list[dict[str, Any]],
    branding: dict[str, str],
) -> None:
    row = db.fetchone("SELECT metadata_json FROM provider_organizations WHERE org_id = ? LIMIT 1", (org_id,))
    meta = _safe_json_obj(row[0]) if row else {}
    meta["enabled_activities"] = enabled_activities
    meta["packages"] = packages
    meta["branding"] = branding
    db.execute(
        "UPDATE provider_organizations SET metadata_json = ?, updated_at = ? WHERE org_id = ?",
        (json.dumps(meta, ensure_ascii=False), _now_iso(), org_id),
    )


_DB_ORG_TYPE_MAP: dict[str, str] = {"CERT_ONLY": "CERT_BODY"}


def _db_safe_org_type(org_type: str) -> str:
    clean = str(org_type or "CERT_BODY").strip().upper()
    mapped = _DB_ORG_TYPE_MAP.get(clean, clean)
    allowed = {"CERT_BODY", "TESTING_LAB", "INSPECTION_BODY", "CALIBRATION_BODY", "TRAINING_CONSULTING", "PARTNER"}
    return mapped if mapped in allowed else "PARTNER"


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
    clean_type = _db_safe_org_type(org_type)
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
        SELECT org_code, org_name, org_type, package_naming_json, catalog_json,
               COALESCE(enabled_activities_json, ''), COALESCE(packages_json, '[]'),
               COALESCE(branding_json, '{}'), updated_by, created_at, updated_at
        FROM org_pricing_catalog_profiles
        WHERE UPPER(org_code) = ? LIMIT 1
        """,
        (_norm_org_code(org_code),),
    )
    if row is None:
        return None
    code, name, otype = str(row[0]), str(row[1]), str(row[2] or "CERT_BODY")
    raw_acts = _safe_json_list(row[5]) if str(row[5] or "").strip() else []
    enabled_acts = normalize_enabled_activities(raw_acts, otype)
    naming = _normalize_package_naming(_safe_json_obj(row[3]), enabled_acts, org_name=name, org_code=code)
    packages = normalize_packages(_safe_json_list(row[6]), enabled_acts, org_name=name, package_naming=naming)
    branding = normalize_branding(_safe_json_obj(row[7]), code, name)
    return {
        "org_code": code,
        "org_name": name,
        "org_type": otype,
        "enabled_activities": enabled_acts,
        "packages": packages,
        "branding": branding,
        "package_naming": naming,
        "catalog": _safe_json_obj(row[4]),
        "updated_by": str(row[8] or "admin"),
        "created_at": str(row[9] or ""),
        "updated_at": str(row[10] or ""),
    }


def _merge_profile_into_orgs(merged: dict[str, dict[str, Any]], row: tuple[Any, ...]) -> None:
    code = _norm_org_code(row[0])
    if not code:
        return
    name = str(row[1] or code)
    otype = str(row[2] or "CERT_BODY")
    raw_acts = _safe_json_list(row[4]) if len(row) > 4 and str(row[4] or "").strip() else []
    enabled_acts = normalize_enabled_activities(raw_acts, otype)
    naming = _normalize_package_naming(_safe_json_obj(row[3]), enabled_acts, org_name=name, org_code=code)
    packages = normalize_packages(_safe_json_list(row[5]) if len(row) > 5 else [], enabled_acts, org_name=name, package_naming=naming)
    branding = normalize_branding(_safe_json_obj(row[6]) if len(row) > 6 else {}, code, name)
    entry = merged.get(code) or {
        "org_code": code,
        "org_name": name,
        "org_type": otype,
        "is_priority": code == "ISOCERT",
        "priority_rank": 1 if code == "ISOCERT" else 80,
    }
    entry["org_name"] = name
    entry["org_type"] = otype
    entry["has_custom_catalog"] = True
    entry["enabled_activities"] = enabled_acts
    entry["packages"] = packages
    entry["branding"] = branding
    entry["package_naming"] = naming
    entry["updated_at"] = str((row[7] if len(row) > 7 else "") or entry.get("updated_at") or "")
    merged[code] = entry


def list_pricing_catalog_orgs(db: DualDatabaseAdapter) -> list[dict[str, Any]]:
    """List all active organizations available for Sales pricing, JV & user org assignment."""
    ensure_org_pricing_profiles_table(db)
    merged: dict[str, dict[str, Any]] = {}
    org_rows = db.fetchall(
        """
        SELECT org_code, org_name, org_type, is_priority, priority_rank,
               COALESCE(metadata_json, '{}'), updated_at
        FROM provider_organizations
        WHERE is_active = 1
        ORDER BY is_priority DESC, priority_rank ASC, org_code ASC
        """
    )
    for r in org_rows:
        code = _norm_org_code(r[0])
        if not code:
            continue
        name, otype = str(r[1] or code), str(r[2] or "CERT_BODY")
        meta = _safe_json_obj(r[5])
        acts = normalize_enabled_activities(meta.get("enabled_activities"), otype)
        naming = default_package_naming_for_activities(acts, org_name=name, org_code=code)
        pkgs = normalize_packages(meta.get("packages"), acts, org_name=name, package_naming=naming)
        merged[code] = {
            "org_code": code,
            "org_name": name,
            "org_type": otype,
            "is_priority": bool(r[3]),
            "priority_rank": int(r[4] or 100),
            "has_custom_catalog": False,
            "enabled_activities": acts,
            "packages": pkgs,
            "branding": normalize_branding(meta.get("branding"), code, name),
            "package_naming": naming,
            "updated_at": str(r[6] or ""),
        }
    prof_rows = db.fetchall(
        """
        SELECT org_code, org_name, org_type, package_naming_json,
               COALESCE(enabled_activities_json, ''), COALESCE(packages_json, '[]'),
               COALESCE(branding_json, '{}'), updated_at
        FROM org_pricing_catalog_profiles
        """
    )
    for r in prof_rows:
        _merge_profile_into_orgs(merged, r)
    if "ISOCERT" not in merged:
        iso_acts = default_activities_for_org_type("CERT_BODY")
        iso_naming = default_package_naming_for_activities(iso_acts, org_name="ISOCERT", org_code="ISOCERT")
        merged["ISOCERT"] = {
            "org_code": "ISOCERT",
            "org_name": "ISOCERT",
            "org_type": "CERT_BODY",
            "is_priority": True,
            "priority_rank": 1,
            "has_custom_catalog": False,
            "enabled_activities": iso_acts,
            "packages": default_packages_for_activities(iso_acts, org_name="ISOCERT", package_naming=iso_naming),
            "branding": normalize_branding({}, "ISOCERT", "ISOCERT"),
            "package_naming": iso_naming,
            "updated_at": "",
        }
    items = list(merged.values())
    items.sort(key=lambda x: (0 if x["org_code"] == "ISOCERT" else 1, 0 if x["is_priority"] else 1, x["priority_rank"], x["org_code"]))
    return items


def org_supports_activity(
    db: DualDatabaseAdapter,
    org_code: str,
    activity_type: str,
) -> tuple[bool, list[str]]:
    """Check whether `org_code` is configured to offer `activity_type`."""
    ensure_org_pricing_profiles_table(db)
    clean_code = _norm_org_code(org_code)
    clean_act = str(activity_type or "").strip().upper()
    if not clean_code or not clean_act:
        return True, list(VALID_ACTIVITIES)
    prof = _load_profile_row(db, clean_code)
    if prof is not None:
        acts = prof["enabled_activities"]
        return (clean_act in acts), acts
    row = db.fetchone(
        "SELECT org_type, COALESCE(metadata_json, '{}') FROM provider_organizations WHERE UPPER(org_code) = ? LIMIT 1",
        (clean_code,),
    )
    if row is None:
        return False, []
    meta = _safe_json_obj(row[1])
    acts = normalize_enabled_activities(meta.get("enabled_activities"), str(row[0] or "CERT_BODY"))
    return (clean_act in acts), acts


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
    allow_training: bool,
    allow_consulting: bool,
    updated_by: str,
) -> int:
    count = 0
    for sc in _SCALE_KEYS:
        row = sched.get(sc) or {}
        if not isinstance(row, dict):
            continue
        if allow_training:
            bd = row.get("training_mandays_breakdown") or {}
            total_md = sum(_safe_float(bd.get(k), 0.0) for k in bd)
            retail = _safe_float(row.get("training_retail_rate"), 6_000_000.0)
            if retail > 0 and total_md > 0:
                _upsert_catalog_sync_row(
                    db, org_id=org_id, activity_group="TRAINING", service_code="PA1_TRAINING",
                    service_name_vi=f"{train_pkg_label} ({sc})", scale_tier=sc, unit_label="Gói",
                    sell_price=round(total_md * retail, 0), vat_rate_percent=vat,
                    notes_vi=f"Đơn giá {int(retail):,} đ/manday x {total_md:g} MD ({org_code})",
                    meta={"delivery_mode": "IN_HOUSE", "billing_unit": "DAY", "package_label": train_pkg_label},
                    updated_by=updated_by,
                )
                count += 1
        if allow_consulting:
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
    enabled_set: set[str],
    vat: float,
    updated_by: str,
) -> tuple[int, int]:
    count = 0
    testing_count = 0
    for ps in product_services:
        if not isinstance(ps, dict):
            continue
        pcode = _norm_org_code(ps.get("code"))
        if not pcode:
            continue
        grp_raw = str(ps.get("category") or "CONSULTING").upper()
        act_grp = grp_raw if grp_raw in VALID_ACTIVITIES else "CONSULTING"
        if act_grp not in enabled_set:
            continue
        pname = normalize_nfc(ps.get("name") or pcode)
        _upsert_catalog_sync_row(
            db, org_id=org_id, activity_group=act_grp, service_code=pcode,
            service_name_vi=pname, scale_tier="ALL", unit_label=normalize_nfc(ps.get("unit_label") or "Gói"),
            sell_price=_safe_float(ps.get("unit_price"), 0.0), vat_rate_percent=vat,
            notes_vi=f"{pname} ({org_code})", meta={"package_label": pname}, updated_by=updated_by,
        )
        count += 1
        if act_grp == "TESTING":
            testing_count += 1
    return count, testing_count


def _purge_disabled_activity_rows(db: DualDatabaseAdapter, org_id: str, enabled_activities: list[str]) -> int:
    """Remove stale `service_pricing_catalog` entries for activities disabled on this org."""
    placeholders = ",".join("?" for _ in enabled_activities)
    row = db.fetchone(
        f"SELECT COUNT(*) FROM service_pricing_catalog WHERE org_id = ? AND activity_group NOT IN ({placeholders})",
        (org_id, *enabled_activities),
    )
    removed = int(row[0] or 0) if row else 0
    if removed > 0:
        db.execute(
            f"DELETE FROM service_pricing_catalog WHERE org_id = ? AND activity_group NOT IN ({placeholders})",
            (org_id, *enabled_activities),
        )
    return removed


def _sync_catalog_dict_to_service_pricing(
    db: DualDatabaseAdapter,
    *,
    org_id: str,
    org_code: str,
    catalog: dict[str, Any],
    package_naming: dict[str, str],
    enabled_activities: list[str],
    updated_by: str,
) -> tuple[int, int]:
    enabled_set = set(enabled_activities)
    removed = _purge_disabled_activity_rows(db, org_id, enabled_activities)
    vat = min(100.0, _safe_float(catalog.get("vat_rate_percent"), 5.0))
    iaf_default = _safe_float((catalog.get("iaf_config") or {}).get("default_fee_per_mark"), 6_000_000.0)
    train_pkg_label = package_naming.get("training_package_label_vi") or "Đào tạo & Chuyển giao hệ thống"
    std_pkg_label = package_naming.get("standardization_label_vi") or "Chuẩn hóa hệ thống (PA2)"
    cert_pkg_label = package_naming.get("certification_package_label_vi") or "Chứng nhận Hệ thống"

    c1 = 0
    if "TRAINING" in enabled_set or "CONSULTING" in enabled_set:
        c1 = _sync_training_and_std_rows(
            db, org_id=org_id, org_code=org_code, sched=catalog.get("base_training_schedule") or {},
            vat=vat, train_pkg_label=train_pkg_label, std_pkg_label=std_pkg_label,
            allow_training=("TRAINING" in enabled_set), allow_consulting=("CONSULTING" in enabled_set),
            updated_by=updated_by,
        )
    c2 = 0
    if "CERTIFICATION" in enabled_set:
        c2 = _sync_iso_matrix_rows(
            db, org_id=org_id, org_code=org_code, iso_matrix=list(catalog.get("iso_pricing_matrix") or []),
            vat=vat, iaf_default=iaf_default, cert_pkg_label=cert_pkg_label, updated_by=updated_by,
        )
    c3, testing_cnt = _sync_product_service_rows(
        db, org_id=org_id, org_code=org_code, product_services=list(catalog.get("product_services") or []),
        enabled_set=enabled_set, vat=vat, updated_by=updated_by,
    )
    if "TESTING" in enabled_set and testing_cnt == 0:
        _upsert_catalog_sync_row(
            db, org_id=org_id, activity_group="TESTING", service_code="TEST_BASELINE",
            service_name_vi="Thử nghiệm chỉ tiêu mẫu chuẩn", scale_tier="ALL", unit_label="Mẫu",
            sell_price=1_500_000.0, vat_rate_percent=vat,
            notes_vi=f"Hạng mục thử nghiệm nền khởi tạo tự động ({org_code})",
            meta={"test_parameter": "Chỉ tiêu chuẩn", "express_surcharge_pct": 50},
            updated_by=updated_by,
        )
        c3 += 1
    return (c1 + c2 + c3), removed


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
    """Return full Sales pricing catalog, enabled activities, 1-N packages & branding."""
    ensure_org_pricing_profiles_table(db)
    clean_code = _norm_org_code(org_code) or "ISOCERT"
    prof = _load_profile_row(db, clean_code)
    if prof is not None and prof["catalog"]:
        cat = copy.deepcopy(prof["catalog"])
        cat["package_naming"] = prof["package_naming"]
        cat["enabled_activities"] = prof["enabled_activities"]
        cat["packages"] = prof["packages"]
        cat["branding"] = prof["branding"]
        return {
            "org_code": prof["org_code"],
            "org_name": prof["org_name"],
            "org_type": prof["org_type"],
            "has_custom_catalog": True,
            "enabled_activities": prof["enabled_activities"],
            "packages": prof["packages"],
            "branding": prof["branding"],
            "package_naming": prof["package_naming"],
            "catalog": cat,
        }

    org_row = db.fetchone(
        "SELECT org_name, org_type, COALESCE(metadata_json, '{}') FROM provider_organizations WHERE UPPER(org_code) = ? LIMIT 1",
        (clean_code,),
    )
    org_name = str(org_row[0]) if org_row else clean_code
    org_type = str(org_row[1]) if org_row else "CERT_BODY"
    meta = _safe_json_obj(org_row[2]) if org_row else {}
    enabled_acts = normalize_enabled_activities(meta.get("enabled_activities"), org_type)
    naming = default_package_naming_for_activities(enabled_acts, org_name=org_name, org_code=clean_code)
    packages = normalize_packages(meta.get("packages"), enabled_acts, org_name=org_name, package_naming=naming)
    branding = normalize_branding(meta.get("branding"), clean_code, org_name)
    cat = copy.deepcopy(fallback_isocert_catalog) if isinstance(fallback_isocert_catalog, dict) else {}
    cat["package_naming"] = naming
    cat["enabled_activities"] = enabled_acts
    cat["packages"] = packages
    cat["branding"] = branding
    return {
        "org_code": clean_code,
        "org_name": org_name,
        "org_type": org_type,
        "has_custom_catalog": False,
        "enabled_activities": enabled_acts,
        "packages": packages,
        "branding": branding,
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
    enabled_activities: list[str] | None = None,
    packages: list[dict[str, Any]] | None = None,
    branding: dict[str, Any] | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Admin-only save of an org's service profile, 1-N packages, branding & CRM pricing sync."""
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
    if eff_type not in _VALID_ORG_TYPES:
        eff_type = "PARTNER"
    org_id = _upsert_provider_org(db, org_code=clean_code, org_name=eff_name, org_type=eff_type)

    raw_acts = enabled_activities if enabled_activities is not None else catalog.get("enabled_activities")
    eff_acts = normalize_enabled_activities(raw_acts, eff_type)
    naming_src = package_naming if package_naming is not None else catalog.get("package_naming")
    eff_naming = _normalize_package_naming(
        naming_src if isinstance(naming_src, dict) else None, eff_acts, org_name=eff_name, org_code=clean_code
    )
    raw_pkgs = packages if packages is not None else catalog.get("packages")
    eff_pkgs = normalize_packages(raw_pkgs, eff_acts, org_name=eff_name, package_naming=eff_naming)
    raw_brand = branding if branding is not None else catalog.get("branding")
    eff_brand = normalize_branding(raw_brand, clean_code, eff_name)

    clean_cat = copy.deepcopy(catalog)
    clean_cat["package_naming"] = eff_naming
    clean_cat["enabled_activities"] = eff_acts
    clean_cat["packages"] = eff_pkgs
    clean_cat["branding"] = eff_brand

    now = _now_iso()
    db.execute(
        """
        INSERT INTO org_pricing_catalog_profiles (
            org_code, org_name, org_type, package_naming_json, catalog_json,
            enabled_activities_json, packages_json, branding_json,
            updated_by, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(org_code) DO UPDATE SET
            org_name = excluded.org_name,
            org_type = excluded.org_type,
            package_naming_json = excluded.package_naming_json,
            catalog_json = excluded.catalog_json,
            enabled_activities_json = excluded.enabled_activities_json,
            packages_json = excluded.packages_json,
            branding_json = excluded.branding_json,
            updated_by = excluded.updated_by,
            updated_at = excluded.updated_at
        """,
        (
            clean_code, eff_name, eff_type,
            json.dumps(eff_naming, ensure_ascii=False),
            json.dumps(clean_cat, ensure_ascii=False),
            json.dumps(eff_acts, ensure_ascii=False),
            json.dumps(eff_pkgs, ensure_ascii=False),
            json.dumps(eff_brand, ensure_ascii=False),
            principal.canonical_owner_id, now, now,
        ),
    )
    _mirror_metadata_to_provider_org(
        db, org_id=org_id, enabled_activities=eff_acts, packages=eff_pkgs, branding=eff_brand
    )
    synced_count, removed_count = _sync_catalog_dict_to_service_pricing(
        db, org_id=org_id, org_code=clean_code, catalog=clean_cat,
        package_naming=eff_naming, enabled_activities=eff_acts,
        updated_by=principal.canonical_owner_id,
    )
    audit_id = _record_org_pricing_audit(
        db, org_code=clean_code, actor=principal.canonical_owner_id, reason=reason,
        snapshot={
            "org_code": clean_code,
            "enabled_activities": eff_acts,
            "packages_count": len(eff_pkgs),
            "synced_items": synced_count,
            "removed_stale_items": removed_count,
        },
    )
    return {
        "ok": True,
        "audit_id": audit_id,
        "org_code": clean_code,
        "org_name": eff_name,
        "org_type": eff_type,
        "enabled_activities": eff_acts,
        "packages": eff_pkgs,
        "branding": eff_brand,
        "synced_items": synced_count,
        "removed_stale_items": removed_count,
        "package_naming": eff_naming,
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
    enabled_activities: list[str] | None = None,
    packages: list[dict[str, Any]] | None = None,
    branding: dict[str, Any] | None = None,
    package_naming: dict[str, Any] | None = None,
    base_catalog: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Admin-only creation of a new partner org pricing profile tailored to its activities."""
    assert_can_write_pricing_catalog(principal)
    assert principal is not None
    ensure_org_pricing_profiles_table(db)

    clean_code = _norm_org_code(org_code)
    if not clean_code:
        raise ValueError("Mã tổ chức (`org_code`) không hợp lệ.")
    clean_name = normalize_nfc(org_name) or clean_code
    clean_type = str(org_type or "CERT_BODY").strip().upper()
    if clean_type not in _VALID_ORG_TYPES:
        clean_type = "PARTNER"
    eff_acts = normalize_enabled_activities(enabled_activities, clean_type)

    src_data = get_org_pricing_catalog(db, clone_from_org or "ISOCERT", fallback_isocert_catalog=base_catalog)
    cloned_cat = copy.deepcopy(src_data.get("catalog") or {})
    if not cloned_cat and isinstance(base_catalog, dict):
        cloned_cat = copy.deepcopy(base_catalog)
    if "CERTIFICATION" not in eff_acts:
        cloned_cat["iso_pricing_matrix"] = []

    eff_naming = _normalize_package_naming(package_naming, eff_acts, org_name=clean_name, org_code=clean_code)
    eff_pkgs = normalize_packages(packages, eff_acts, org_name=clean_name, package_naming=eff_naming)
    eff_brand = normalize_branding(branding, clean_code, clean_name)

    return save_org_pricing_catalog(
        db, principal, org_code=clean_code, org_name=clean_name, org_type=clean_type,
        catalog=cloned_cat, package_naming=eff_naming,
        enabled_activities=eff_acts, packages=eff_pkgs, branding=eff_brand,
        reason=f"Khởi tạo bảng giá tổ chức {clean_code} ({','.join(eff_acts)})",
    )


def deactivate_pricing_org_profile(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    org_code: str,
) -> dict[str, Any]:
    """Admin-only soft deactivation of a non-ISOCERT partner org profile."""
    assert_can_write_pricing_catalog(principal)
    assert principal is not None
    ensure_org_pricing_profiles_table(db)
    clean_code = _norm_org_code(org_code)
    if not clean_code or clean_code == "ISOCERT":
        raise ValueError("Không thể vô hiệu hóa tổ chức gốc ISOCERT.")
    row = db.fetchone(
        "SELECT org_id FROM provider_organizations WHERE UPPER(org_code) = ? LIMIT 1",
        (clean_code,),
    )
    if row is None:
        raise ValueError(f"Không tìm thấy tổ chức {clean_code}.")
    org_id = str(row[0])
    now = _now_iso()
    db.execute("UPDATE provider_organizations SET is_active = 0, updated_at = ? WHERE org_id = ?", (now, org_id))
    db.execute("UPDATE service_pricing_catalog SET is_active = 0, updated_at = ? WHERE org_id = ?", (now, org_id))
    _record_org_pricing_audit(
        db, org_code=clean_code, actor=principal.canonical_owner_id,
        reason=f"Vô hiệu hóa tổ chức {clean_code}", snapshot={"org_code": clean_code, "is_active": False},
    )
    return {"ok": True, "org_code": clean_code, "is_active": False}
