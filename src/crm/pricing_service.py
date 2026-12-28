"""Multi-Org Pricing & Comparison Engine (4 Activities + Capability Cross-Check).

Built directly on Migration 003 (``service_pricing_catalog``, ``multi_org_quotes``,
``multi_org_quote_items``, ``provider_organizations``, ``capability_scopes``).
Enforces fail-closed RBAC, Vietcombank FX conversion, discount approval locking,
and automatic VILAS/Ministry capability verification for ``TESTING`` services.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import math
import re
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator

from src.core.enterprise_rbac import (
    assert_can_write_pricing_catalog, can_view_commercial_pricing,
    can_view_cost_price, get_effective_resource_grant, project_pricing_row_for_principal,
)
from src.core.user_auth import AuthPrincipal
from src.crm.capability_service import (
    INACTIVE_VALIDITY_STATUSES, CapabilityRegistryService, CapabilitySearchHit,
    CapabilitySearchQuery, ascii_fold, ensure_registry_ready, normalize_nfc, normalize_standard_code,
)
from src.enterprise.pricing_service import (
    get_quote_for_principal as _ent_get_quote,
    list_quotes_for_principal as _ent_list_quotes,
    upsert_pricing_item as _ent_upsert_pricing_item,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.exchange_rate import (
    ExchangeRateInfo, convert_vnd_to_usd, format_usd, format_vnd, get_vietcombank_usd_rate,
)

logger = logging.getLogger("iso_agent.crm_pricing")

ActivityType = Literal["TESTING", "CERTIFICATION", "TRAINING", "CONSULTING"]

VALID_ACTIVITY_TYPES: frozenset[str] = frozenset({"TESTING", "CERTIFICATION", "TRAINING", "CONSULTING"})
VALID_DELIVERY_MODES: frozenset[str] = frozenset({"IN_HOUSE", "PUBLIC", "ONLINE"})
VALID_BILLING_UNITS: frozenset[str] = frozenset({"DAY", "TRAINEE"})
VALID_CONSULTING_PACKAGES: frozenset[str] = frozenset({"SINGLE_MS", "IMS", "PRODUCTIVITY", "TCCS", "LAB_17025"})
VALID_ACCREDITATION_MARKS: frozenset[str] = frozenset({"IAF", "BOA", "MINISTRY", "NONE", ""})
VALID_DISPLAY_CURRENCIES: frozenset[str] = frozenset({"VND", "USD", "BOTH"})

_META_MARKER_RE = re.compile(r"\s*<!--META:(.*?)-->\s*", re.DOTALL)
_META_TOP_LEVEL_KEYS: tuple[str, ...] = (
    "test_parameter", "test_method", "sample_matrix", "standard_code",
    "express_surcharge_pct", "express_lead_time_days", "scale_basis",
    "accreditation_marks", "recertification_sell", "recertification_cost",
    "boa_fee_vnd", "ministry_fee_vnd", "delivery_mode", "billing_unit",
    "min_trainees", "consulting_package", "included_standards_count",
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _finite_non_neg(raw: Any, field_name: str) -> float:
    val = float(0.0 if raw is None else raw)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"{field_name} phải là số hữu hạn >= 0.")
    return val


def _finite_pct(raw: Any, field_name: str) -> float:
    val = float(0.0 if raw is None else raw)
    if not math.isfinite(val) or val < 0.0 or val > 100.0:
        raise ValueError(f"{field_name} phải nằm trong khoảng [0, 100].")
    return val


def _is_cost_key(key: str) -> bool:
    low = str(key or "").strip().lower()
    return "cost_price" in low or low.endswith("_cost") or "_cost_" in low


def _strip_cost_meta(meta: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in meta.items() if not _is_cost_key(k)}


def parse_item_meta(notes_vi: Any) -> tuple[str, dict[str, Any]]:
    """Extract plain Vietnamese notes and optional JSON metadata marker from ``notes_vi``."""
    raw = normalize_nfc(notes_vi)
    if not raw:
        return "", {}
    match = _META_MARKER_RE.search(raw)
    if match is None:
        return raw, {}
    meta: dict[str, Any] = {}
    try:
        parsed = json.loads(match.group(1).strip())
        if isinstance(parsed, dict):
            meta = parsed
    except (ValueError, TypeError) as exc:
        logger.debug("Bỏ qua metadata JSON không hợp lệ trong notes_vi: %s", exc)
    return normalize_nfc(_META_MARKER_RE.sub(" ", raw)), meta


def encode_item_meta(notes_vi: Any, metadata: dict[str, Any] | None) -> str:
    """Encode plain notes and structured metadata cleanly into ``notes_vi``."""
    plain, existing = parse_item_meta(notes_vi)
    merged = {**existing, **(metadata or {})}
    clean_meta = {k: v for k, v in merged.items() if v is not None and v != ""}
    if not clean_meta:
        return plain
    marker = f"<!--META:{json.dumps(clean_meta, ensure_ascii=False, separators=(',', ':'))}-->"
    return f"{plain}\n{marker}".strip() if plain else marker


_parse_item_meta = parse_item_meta
_encode_item_meta = encode_item_meta


def _tier_from_area(area: float) -> str:
    for limit, tier in ((10.0, "SMALL"), (20.0, "SMALL_TO_MEDIUM"), (50.0, "MEDIUM_TO_LARGE")):
        if area <= limit:
            return tier
    return "LARGE"


def _tier_from_emp(emp: int, depts: int) -> str:
    if emp > 200 or (depts > 15 and emp >= 150):
        return "LARGE"
    if emp >= 101 or (depts >= 8 and emp >= 80):
        return "MEDIUM_TO_LARGE"
    if emp >= 51 or (depts >= 5 and emp >= 40):
        return "SMALL_TO_MEDIUM"
    return "SMALL"


def resolve_scale_tier(
    scale_basis: str = "EMPLOYEES_AND_DEPTS",
    employee_count: int = 30,
    department_count: int = 4,
    farming_area_ha: float | None = None,
) -> str:
    """Resolve organization scale tier using employee/department or farming-area rules."""
    basis = normalize_nfc(scale_basis).upper() or "EMPLOYEES_AND_DEPTS"
    if basis == "FARMING_AREA_HA" or (farming_area_ha is not None and basis in {"HA", "AREA"}):
        return _tier_from_area(max(0.0, float(farming_area_ha or 0.0)))
    return _tier_from_emp(max(0, int(employee_count or 0)), max(0, int(department_count or 0)))


def _scale_tier_candidates(tier: str) -> list[str]:
    clean = normalize_nfc(tier).upper() or "SMALL"
    mapping: dict[str, list[str]] = {
        "MICRO": ["MICRO", "SMALL", "TIER_1", "ALL"],
        "SMALL": ["SMALL", "MICRO", "TIER_1", "ALL"],
        "SMALL_TO_MEDIUM": ["SMALL_TO_MEDIUM", "MEDIUM", "TIER_2", "ALL"],
        "MEDIUM": ["MEDIUM", "SMALL_TO_MEDIUM", "MEDIUM_TO_LARGE", "TIER_2", "TIER_3", "ALL"],
        "MEDIUM_TO_LARGE": ["MEDIUM_TO_LARGE", "MEDIUM", "TIER_3", "ALL"],
        "LARGE": ["LARGE", "TIER_4", "ALL"],
        "TIER_1": ["TIER_1", "MICRO", "SMALL", "ALL"],
        "TIER_2": ["TIER_2", "SMALL_TO_MEDIUM", "MEDIUM", "ALL"],
        "TIER_3": ["TIER_3", "MEDIUM_TO_LARGE", "MEDIUM", "ALL"],
        "TIER_4": ["TIER_4", "LARGE", "ALL"],
        "ALL": ["ALL"],
    }
    return mapping.get(clean, [clean, "ALL"])


class PricingCatalogItemCreate(BaseModel):
    org_code: str = ""
    org_id: str = ""
    activity_type: ActivityType
    service_code: str
    service_name_vi: str
    scale_tier: str = "ALL"
    unit_label: str = "Gói"
    base_currency: str = "VND"
    cost_price: float = 0.0
    sell_price: float = 0.0
    annual_surveillance_cost: float = 0.0
    annual_surveillance_sell: float = 0.0
    iaf_fee_vnd: float = 0.0
    vat_rate_percent: float = 5.0
    max_discount_pct: float = 10.0
    lead_time_days: int = 0
    effective_from: str = ""
    effective_to: str = ""
    is_active: bool = True
    notes_vi: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        copied = dict(data)
        if "activity_type" not in copied and "activity_group" in copied:
            copied["activity_type"] = copied["activity_group"]
        meta = dict(copied.get("metadata") or {})
        for key in _META_TOP_LEVEL_KEYS:
            if key in copied and copied[key] is not None:
                meta[key] = copied.pop(key)
        copied["metadata"] = meta
        return copied

    @model_validator(mode="after")
    def _validate_org_and_meta(self) -> PricingCatalogItemCreate:
        if not normalize_nfc(self.org_code) and not normalize_nfc(self.org_id):
            raise ValueError("Phải cung cấp org_code hoặc org_id.")
        if not normalize_nfc(self.service_code) or not normalize_nfc(self.service_name_vi):
            raise ValueError("service_code và service_name_vi không được để trống.")
        return self


class PricingCatalogItemRecord(BaseModel):
    catalog_item_id: str
    org_id: str
    org_code: str = ""
    org_name: str = ""
    is_priority: bool = False
    activity_type: ActivityType
    service_code: str
    service_name_vi: str
    scale_tier: str = "ALL"
    unit_label: str = "Gói"
    base_currency: str = "VND"
    cost_price: float | None = None
    sell_price: float = 0.0
    sell_price_vnd: float = 0.0
    sell_price_usd: float = 0.0
    annual_surveillance_cost: float | None = None
    annual_surveillance_sell: float = 0.0
    iaf_fee_vnd: float = 0.0
    vat_rate_percent: float = 5.0
    max_discount_pct: float = 10.0
    lead_time_days: int = 0
    effective_from: str = ""
    effective_to: str = ""
    is_active: bool = True
    notes_vi: str = ""
    metadata: dict[str, Any] = Field(default_factory=dict)
    updated_by: str = ""
    created_at: str = ""
    updated_at: str = ""


class PricingLookupFilter(BaseModel):
    activity_type: str = ""
    org_codes: list[str] = Field(default_factory=list)
    service_code: str = ""
    scale_tier: str = ""
    query: str = ""
    test_parameter: str = ""
    test_method: str = ""
    sample_matrix: str = ""
    delivery_mode: str = ""
    consulting_package: str = ""
    limit: int = Field(default=100, ge=1, le=500)


class CapabilityVerificationBadge(BaseModel):
    has_valid_capability: bool = False
    capability_status: Literal["VERIFIED_ACTIVE", "EXPIRING_SOON", "MISSING_OR_EXPIRED", "NOT_APPLICABLE"] = "NOT_APPLICABLE"
    matched_cert_numbers: list[str] = Field(default_factory=list)
    matched_drive_links: list[str] = Field(default_factory=list)
    warning_vi: str = ""


class TestingPriceRequest(BaseModel):
    org_code: str
    service_code: str = ""
    test_parameter: str = ""
    test_method: str = ""
    sample_matrix: str = ""
    standard_code: str = ""
    sample_count: int = Field(default=1, ge=1)
    is_express: bool = False
    express_surcharge_pct: float | None = None
    discount_pct: float = Field(default=0.0, ge=0.0, le=100.0)


class CertificationPriceRequest(BaseModel):
    org_code: str
    service_code: str = ""
    scale_basis: str = "EMPLOYEES_AND_DEPTS"
    employee_count: int = Field(default=30, ge=0)
    department_count: int = Field(default=4, ge=0)
    farming_area_ha: float | None = None
    scale_tier: str = ""
    accreditation_mark: str = "IAF"
    include_surveillance_2_years: bool = True
    include_recertification: bool = False
    discount_pct: float = Field(default=0.0, ge=0.0, le=100.0)


class TrainingPriceRequest(BaseModel):
    org_code: str
    service_code: str = ""
    delivery_mode: str = "IN_HOUSE"
    billing_unit: str = "DAY"
    training_days: int = Field(default=2, ge=1)
    trainee_count: int = Field(default=20, ge=1)
    discount_pct: float = Field(default=0.0, ge=0.0, le=100.0)


class ConsultingPriceRequest(BaseModel):
    org_code: str
    service_code: str = ""
    consulting_package: str = "SINGLE_MS"
    scale_basis: str = "EMPLOYEES_AND_DEPTS"
    employee_count: int = Field(default=30, ge=0)
    department_count: int = Field(default=4, ge=0)
    farming_area_ha: float | None = None
    scale_tier: str = ""
    discount_pct: float = Field(default=0.0, ge=0.0, le=100.0)


class ActivityPriceBreakdown(BaseModel):
    catalog_item_id: str = ""
    org_code: str
    org_name: str = ""
    activity_type: ActivityType
    service_code: str
    service_name_vi: str
    scale_tier: str = "ALL"
    quantity: float = 1.0
    unit_label: str = "Gói"
    base_sell_vnd: float = 0.0
    surcharges_vnd: float = 0.0
    initial_audit_vnd: float = 0.0
    surveillance_year1_vnd: float = 0.0
    surveillance_year2_vnd: float = 0.0
    recertification_vnd: float = 0.0
    accreditation_fee_vnd: float = 0.0
    subtotal_before_discount_vnd: float = 0.0
    requested_discount_pct: float = 0.0
    max_allowed_discount_pct: float = 0.0
    effective_discount_pct: float = 0.0
    discount_amount_vnd: float = 0.0
    subtotal_before_vat_vnd: float = 0.0
    vat_rate_percent: float = 5.0
    vat_amount_vnd: float = 0.0
    total_after_vat_vnd: float = 0.0
    total_usd: float = 0.0
    lead_time_days: int = 0
    status: Literal["OK", "PENDING_DISCOUNT_APPROVAL"] = "OK"
    requires_discount_approval: bool = False
    capability_check: CapabilityVerificationBadge = Field(default_factory=CapabilityVerificationBadge)
    cost_breakdown: dict[str, float] | None = None
    notes_vi: str = ""
    warnings_vi: list[str] = Field(default_factory=list)


class MultiOrgCompareLineRequest(BaseModel):
    activity_type: ActivityType
    service_code: str = ""
    test_parameter: str = ""
    test_method: str = ""
    sample_matrix: str = ""
    standard_code: str = ""
    sample_count: int = Field(default=1, ge=1)
    is_express: bool = False
    express_surcharge_pct: float | None = None
    scale_basis: str = "EMPLOYEES_AND_DEPTS"
    employee_count: int = Field(default=30, ge=0)
    department_count: int = Field(default=4, ge=0)
    farming_area_ha: float | None = None
    scale_tier: str = ""
    accreditation_mark: str = "IAF"
    include_surveillance_2_years: bool = True
    include_recertification: bool = False
    delivery_mode: str = "IN_HOUSE"
    billing_unit: str = "DAY"
    training_days: int = Field(default=2, ge=1)
    trainee_count: int = Field(default=20, ge=1)
    consulting_package: str = "SINGLE_MS"
    discount_pct: float | None = None


class MultiOrgComparisonRequest(BaseModel):
    title_vi: str = ""
    org_codes: list[str] = Field(default_factory=list)
    lines: list[MultiOrgCompareLineRequest] = Field(default_factory=list)
    display_currency: Literal["VND", "USD", "BOTH"] = "BOTH"
    requested_discount_pct: float = Field(default=0.0, ge=0.0, le=100.0)
    persist_quote: bool = False
    customer_id: str | None = None
    engagement_id: str | None = None
    sales_session_id: str = ""
    allow_network_fx: bool = False

    @model_validator(mode="after")
    def _validate_bounds(self) -> MultiOrgComparisonRequest:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in self.org_codes:
            code = normalize_nfc(raw).upper()
            if code and code not in seen:
                seen.add(code)
                cleaned.append(code)
        if not (1 <= len(cleaned) <= 4):
            raise ValueError("org_codes phải chứa từ 1 đến 4 mã tổ chức hợp lệ.")
        if not self.lines:
            raise ValueError("lines phải chứa ít nhất 1 hạng mục dịch vụ để so sánh.")
        self.org_codes = cleaned
        return self


class OrgComparisonOption(BaseModel):
    org_code: str
    org_name: str = ""
    is_priority: bool = False
    items: list[ActivityPriceBreakdown] = Field(default_factory=list)
    total_before_vat_vnd: float = 0.0
    total_after_vat_vnd: float = 0.0
    total_usd: float = 0.0
    total_cost_vnd: float | None = None
    capability_warnings: list[str] = Field(default_factory=list)
    has_capability_gap: bool = False
    missing_services: list[str] = Field(default_factory=list)
    rank_by_price: int = 1


class MultiOrgComparisonResponse(BaseModel):
    quote_id: str = ""
    quote_code: str = ""
    title_vi: str = ""
    display_currency: Literal["VND", "USD", "BOTH"] = "BOTH"
    status: Literal["DRAFT", "PENDING_DISCOUNT_APPROVAL"] = "DRAFT"
    requires_discount_approval: bool = False
    requested_discount_pct: float = 0.0
    max_allowed_discount_pct: float = 0.0
    fx_rate: dict[str, Any] = Field(default_factory=dict)
    options: list[OrgComparisonOption] = Field(default_factory=list)
    recommended_org_code: str = ""
    warnings_vi: list[str] = Field(default_factory=list)


_CATALOG_SELECT_SQL = (
    "SELECT spc.catalog_item_id, spc.org_id, po.org_code, po.org_name, po.is_priority, "
    "spc.activity_group, spc.service_code, spc.service_name_vi, spc.scale_tier, "
    "spc.unit_label, spc.base_currency, spc.cost_price, spc.sell_price, "
    "spc.annual_surveillance_cost, spc.annual_surveillance_sell, spc.iaf_fee_vnd, "
    "spc.vat_rate_percent, spc.max_discount_pct, spc.lead_time_days, spc.effective_from, "
    "spc.effective_to, spc.is_active, spc.notes_vi, spc.updated_by, spc.created_at, spc.updated_at "
    "FROM service_pricing_catalog spc JOIN provider_organizations po ON po.org_id = spc.org_id"
)


def _assert_commercial_access(db: DualDatabaseAdapter, principal: AuthPrincipal | None) -> None:
    if principal is None:
        raise PermissionError("Từ chối truy cập bảng giá: thiếu thông tin xác thực.")
    if not can_view_commercial_pricing(principal, db):
        raise PermissionError("Tài khoản không có quyền xem thông tin giá thương mại.")


def _resolve_org_row(db: DualDatabaseAdapter, org_code_or_id: str) -> tuple[str, str, str, bool] | None:
    clean = normalize_nfc(org_code_or_id).upper()
    if not clean:
        return None
    row = db.fetchone(
        "SELECT org_id, org_code, org_name, is_priority FROM provider_organizations "
        "WHERE UPPER(org_code) = ? OR UPPER(org_id) = ? LIMIT 1",
        (clean, clean),
    )
    return (str(row[0]), str(row[1]), str(row[2]), bool(row[3])) if row is not None else None


def _merge_payload_metadata(payload: PricingCatalogItemCreate) -> tuple[str, dict[str, Any]]:
    plain_notes, embedded = parse_item_meta(payload.notes_vi)
    return plain_notes, {**embedded, **payload.metadata}


def _raw_row_to_catalog_dict(row: tuple[Any, ...], fx_sell: float) -> dict[str, Any]:
    plain_notes, meta = parse_item_meta(row[22])
    base_curr = str(row[10] or "VND").upper()
    sell_raw = float(row[12] or 0.0)
    sell_vnd = round(sell_raw * (fx_sell if base_curr == "USD" else 1.0), 2)
    return {
        "catalog_item_id": str(row[0]), "org_id": str(row[1]), "org_code": str(row[2]),
        "org_name": str(row[3]), "is_priority": bool(row[4]), "activity_type": str(row[5]),
        "service_code": str(row[6]), "service_name_vi": str(row[7]), "scale_tier": str(row[8] or "ALL"),
        "unit_label": str(row[9] or "Gói"), "base_currency": base_curr,
        "cost_price": float(row[11] or 0.0), "sell_price": sell_raw, "sell_price_vnd": sell_vnd,
        "sell_price_usd": convert_vnd_to_usd(sell_vnd, fx_sell),
        "annual_surveillance_cost": float(row[13] or 0.0), "annual_surveillance_sell": float(row[14] or 0.0),
        "iaf_fee_vnd": float(row[15] or 0.0), "vat_rate_percent": float(row[16] if row[16] is not None else 5.0),
        "max_discount_pct": float(row[17] if row[17] is not None else 10.0), "lead_time_days": int(row[18] or 0),
        "effective_from": str(row[19] or ""), "effective_to": str(row[20] or ""), "is_active": bool(row[21]),
        "notes_vi": plain_notes, "metadata": meta, "updated_by": str(row[23] or ""),
        "created_at": str(row[24] or ""), "updated_at": str(row[25] or ""),
    }


def _project_catalog_dict(raw: dict[str, Any], principal: AuthPrincipal, db: DualDatabaseAdapter) -> dict[str, Any]:
    projected = project_pricing_row_for_principal(raw, principal, db, resource_id=raw["catalog_item_id"])
    meta = dict(projected.get("metadata") or {})
    projected["metadata"] = meta if can_view_cost_price(principal, db, resource_id=raw["catalog_item_id"]) else _strip_cost_meta(meta)
    return projected


def _user_discount_cap(db: DualDatabaseAdapter, principal: AuthPrincipal, item_max_discount_pct: float, resource_id: str) -> float:
    if principal.is_admin:
        return 100.0
    q_grant = get_effective_resource_grant(db, principal, "QUOTE", resource_id)
    c_grant = get_effective_resource_grant(db, principal, "PRICING_COMMERCIAL", resource_id)
    grant = q_grant if (q_grant and q_grant.get("max_discount_pct_override") is not None) else c_grant
    raw_cap = grant["max_discount_pct_override"] if (grant and grant.get("max_discount_pct_override") is not None) else principal.permissions.max_discount_pct
    return round(min(_finite_pct(raw_cap, "user_cap"), _finite_pct(item_max_discount_pct, "max_discount_pct")), 4)


def _compute_discount_and_vat(
    *, subtotal_before_discount_vnd: float, requested_discount_pct: float,
    max_allowed_discount_pct: float, vat_rate_percent: float, fx_sell: float,
) -> dict[str, Any]:
    req_d = _finite_pct(requested_discount_pct, "discount_pct")
    requires_approval = req_d > max_allowed_discount_pct + 1e-6
    eff_d = max_allowed_discount_pct if requires_approval else req_d
    disc_amt = round(subtotal_before_discount_vnd * eff_d / 100.0, 2)
    before_vat = round(max(0.0, subtotal_before_discount_vnd - disc_amt), 2)
    vat_amt = round(before_vat * vat_rate_percent / 100.0, 2)
    after_vat = round(before_vat + vat_amt, 2)
    return {
        "requested_discount_pct": round(req_d, 2), "max_allowed_discount_pct": round(max_allowed_discount_pct, 2),
        "effective_discount_pct": round(eff_d, 2), "discount_amount_vnd": disc_amt,
        "subtotal_before_vat_vnd": before_vat, "vat_amount_vnd": vat_amt,
        "total_after_vat_vnd": after_vat, "total_usd": convert_vnd_to_usd(after_vat, fx_sell),
        "status": "PENDING_DISCOUNT_APPROVAL" if requires_approval else "OK", "requires_discount_approval": requires_approval,
    }


def _norm_code(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", ascii_fold(raw).upper())


def _matches_filter_text(needle: str, *haystacks: Any) -> bool:
    clean = ascii_fold(needle)
    if not clean:
        return True
    combined = " ".join(ascii_fold(h) for h in haystacks if h)
    return all(tok in combined for tok in clean.split())


def _filter_catalog_item_meta(item: dict[str, Any], filt: PricingLookupFilter) -> bool:
    meta = item.get("metadata") or {}
    for needle, mval in ((filt.test_parameter, meta.get("test_parameter")), (filt.test_method, meta.get("test_method")), (filt.sample_matrix, meta.get("sample_matrix"))):
        if needle and not _matches_filter_text(needle, mval, item["service_name_vi"], item["notes_vi"]):
            return False
    if filt.delivery_mode and normalize_nfc(meta.get("delivery_mode")).upper() not in ("", normalize_nfc(filt.delivery_mode).upper()):
        return False
    if filt.consulting_package:
        target_cp = normalize_nfc(filt.consulting_package).upper()
        if normalize_nfc(meta.get("consulting_package")).upper() != target_cp and target_cp not in normalize_nfc(item["service_code"]).upper():
            return False
    return True


def _fx_dict(fx: ExchangeRateInfo) -> dict[str, Any]:
    return {"currency_code": fx.currency_code, "buy_cash": fx.buy_cash, "buy_transfer": fx.buy_transfer, "sell": fx.sell, "source": fx.source, "updated_at": fx.vcb_updated_at}


def _collect_capability_hits(
    registry: CapabilityRegistryService, principal: AuthPrincipal, *,
    org_code: str, test_parameter: str, test_method: str, standard_code: str, service_name_vi: str,
) -> list[CapabilitySearchHit]:
    hits = list(registry.search_capabilities(principal, CapabilitySearchQuery(
        org_code=org_code, test_parameter=test_parameter, standard_code=standard_code,
        query=test_method if not (test_parameter or standard_code) else "", only_active=False, limit=50,
    )).items)
    if not hits and (test_parameter or test_method or standard_code or service_name_vi):
        fq = " ".join(p for p in (test_parameter, test_method, standard_code) if p).strip() or service_name_vi
        hits = list(registry.search_capabilities(principal, CapabilitySearchQuery(org_code=org_code, query=fq, only_active=False, limit=50)).items)
    if hits and test_method:
        tm_hits = [h for h in hits if _matches_filter_text(test_method, h.test_method_vi, h.capability_name_vi, h.standard_code)]
        if tm_hits:
            return tm_hits
    return hits


def _build_testing_badge(org_code: str, hits: list[CapabilitySearchHit]) -> CapabilityVerificationBadge:
    active, expiring = [h for h in hits if h.validity_status == "ACTIVE"], [h for h in hits if h.validity_status == "EXPIRING_SOON"]
    chosen = active or expiring
    if chosen:
        certs = list(dict.fromkeys(h.cert_number for h in chosen if h.cert_number))
        links = list(dict.fromkeys((h.drive_web_link or h.attachment_pdf_url) for h in chosen if (h.drive_web_link or h.attachment_pdf_url)))
        status: Literal["VERIFIED_ACTIVE", "EXPIRING_SOON"] = "VERIFIED_ACTIVE" if active else "EXPIRING_SOON"
        warn = f"Cảnh báo: Hồ sơ năng lực thử nghiệm của {org_code} sắp hết hạn ({', '.join(certs) or 'chưa rõ số GCN'})." if not active else ""
        return CapabilityVerificationBadge(has_valid_capability=True, capability_status=status, matched_cert_numbers=certs, matched_drive_links=links, warning_vi=warn)
    expired = list(dict.fromkeys(h.cert_number for h in hits if h.validity_status in INACTIVE_VALIDITY_STATUSES and h.cert_number))
    reason = f"chứng chỉ năng lực đã hết hạn/đình chỉ ({', '.join(expired)})" if expired else "chưa có dữ liệu công nhận VILAS hoặc chỉ định Bộ ngành còn hiệu lực cho phép thử/tiêu chuẩn này"
    return CapabilityVerificationBadge(
        has_valid_capability=False, capability_status="MISSING_OR_EXPIRED",
        matched_cert_numbers=expired, matched_drive_links=[], warning_vi=f"Cảnh báo năng lực: Tổ chức {org_code} {reason}.",
    )


_INSERT_QUOTE_SQL = (
    "INSERT INTO multi_org_quotes (quote_id, quote_code, owner_id, customer_id, engagement_id, sales_session_id, "
    "title_vi, display_currency, vcb_currency_code, vcb_buy_cash, vcb_buy_transfer, vcb_sell_rate, vcb_rate_source, "
    "vcb_updated_at, requested_discount_pct, max_allowed_discount_pct, total_cost_vnd, total_sell_before_vat_vnd, "
    "total_sell_after_vat_vnd, total_sell_usd, status, created_at, updated_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_INSERT_QUOTE_ITEM_SQL = (
    "INSERT INTO multi_org_quote_items (quote_item_id, quote_id, org_id, catalog_item_id, activity_group, "
    "service_code, service_name_vi, quantity, unit_label, original_currency, vcb_sell_rate_applied, unit_cost_vnd, "
    "unit_sell_vnd, discount_pct, max_discount_pct, line_cost_vnd, line_sell_vnd, line_sell_usd, is_selected, "
    "notes_vi, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)


class MultiOrgPricingService:
    """Multi-organization service pricing engine across 4 ISO activities + FX & RBAC."""

    def __init__(self, db: DualDatabaseAdapter) -> None:
        self.db = db
        ensure_registry_ready(db)
        self.capability_registry = CapabilityRegistryService(db)

    def upsert_catalog_item(
        self, principal: AuthPrincipal | None, payload: PricingCatalogItemCreate | dict[str, Any]
    ) -> PricingCatalogItemRecord:
        item = payload if isinstance(payload, PricingCatalogItemCreate) else PricingCatalogItemCreate.model_validate(payload)
        plain_notes, meta = _merge_payload_metadata(item)
        saved = _ent_upsert_pricing_item(
            self.db, principal,
            org_code_or_id=item.org_code or item.org_id, activity_group=item.activity_type,
            service_code=item.service_code, service_name_vi=item.service_name_vi,
            scale_tier=item.scale_tier, unit_label=item.unit_label, base_currency=item.base_currency,
            cost_price=item.cost_price, sell_price=item.sell_price,
            annual_surveillance_cost=item.annual_surveillance_cost,
            annual_surveillance_sell=item.annual_surveillance_sell, iaf_fee_vnd=item.iaf_fee_vnd,
            vat_rate_percent=item.vat_rate_percent, max_discount_pct=item.max_discount_pct,
            lead_time_days=item.lead_time_days, effective_from=item.effective_from,
            effective_to=item.effective_to, is_active=item.is_active,
            notes_vi=encode_item_meta(plain_notes, meta),
        )
        row = self.db.fetchone(f"{_CATALOG_SELECT_SQL} WHERE spc.catalog_item_id = ? LIMIT 1", (saved["catalog_item_id"],))
        if row is None:
            raise RuntimeError("Không thể đọc lại hạng mục bảng giá vừa lưu.")
        return PricingCatalogItemRecord.model_validate(_raw_row_to_catalog_dict(row, get_vietcombank_usd_rate(allow_network=False).sell))

    def delete_catalog_item(self, principal: AuthPrincipal | None, catalog_item_id: str) -> bool:
        assert_can_write_pricing_catalog(principal)
        clean_id = normalize_nfc(catalog_item_id)
        if not clean_id:
            return False
        existing = self.db.fetchone("SELECT catalog_item_id FROM service_pricing_catalog WHERE catalog_item_id = ? LIMIT 1", (clean_id,))
        if existing is None:
            return False
        self.db.execute("DELETE FROM service_pricing_catalog WHERE catalog_item_id = ?", (clean_id,))
        return True

    def _fetch_active_catalog_rows(
        self, *, activity_type: str = "", org_codes: list[str] | None = None,
        service_code: str = "", scale_tier: str = "", query: str = "", limit: int = 200,
    ) -> list[tuple[Any, ...]]:
        filters = ["spc.is_active = 1", "po.is_active = 1"]
        params: list[Any] = []
        if activity_type:
            act = normalize_nfc(activity_type).upper()
            if act not in VALID_ACTIVITY_TYPES:
                raise ValueError(f"activity_type không hợp lệ: {activity_type!r}")
            filters.append("spc.activity_group = ?")
            params.append(act)
        if service_code:
            filters.append("UPPER(spc.service_code) = ?")
            params.append(normalize_nfc(service_code).upper())
        if scale_tier:
            filters.append("UPPER(spc.scale_tier) = ?")
            params.append(normalize_nfc(scale_tier).upper())
        clean_orgs = [normalize_nfc(o).upper() for o in (org_codes or []) if normalize_nfc(o)]
        if clean_orgs:
            org_ph = ", ".join("?" for _ in clean_orgs)
            filters.append(f"UPPER(po.org_code) IN ({org_ph})")
            params.extend(clean_orgs)
        if query:
            pat = f"%{normalize_nfc(query)}%"
            filters.append("(spc.service_code LIKE ? OR spc.service_name_vi LIKE ? OR po.org_name LIKE ? OR spc.notes_vi LIKE ?)")
            params.extend([pat, pat, pat, pat])
        where_sql = " AND ".join(filters)
        sql_stmt = f"{_CATALOG_SELECT_SQL} WHERE {where_sql} ORDER BY spc.activity_group ASC, spc.service_code ASC, po.is_priority DESC, po.priority_rank ASC, spc.sell_price ASC LIMIT ?"
        return self.db.fetchall(sql_stmt, tuple(params + [max(1, min(500, int(limit or 100)))]))

    def _verify_testing_capability(
        self, principal: AuthPrincipal, *, org_code: str, test_parameter: str = "",
        test_method: str = "", standard_code: str = "", service_name_vi: str = "",
    ) -> CapabilityVerificationBadge:
        hits = _collect_capability_hits(
            self.capability_registry, principal, org_code=org_code,
            test_parameter=test_parameter, test_method=test_method,
            standard_code=standard_code, service_name_vi=service_name_vi,
        )
        return _build_testing_badge(org_code, hits)

    def list_pricing_catalog(
        self, principal: AuthPrincipal | None, filt: PricingLookupFilter | None = None, *, allow_network_fx: bool = False,
    ) -> dict[str, Any]:
        _assert_commercial_access(self.db, principal)
        assert principal is not None
        f = filt or PricingLookupFilter()
        has_meta_filter = any((f.test_parameter, f.test_method, f.sample_matrix, f.delivery_mode, f.consulting_package))
        rows = self._fetch_active_catalog_rows(
            activity_type=f.activity_type, org_codes=f.org_codes, service_code=f.service_code,
            scale_tier=f.scale_tier, query=f.query, limit=500 if has_meta_filter else f.limit,
        )
        fx = get_vietcombank_usd_rate(allow_network=allow_network_fx)
        items: list[dict[str, Any]] = []
        comparisons: dict[str, list[dict[str, Any]]] = {}
        for row in rows:
            raw = _raw_row_to_catalog_dict(row, fx.sell)
            if not _filter_catalog_item_meta(raw, f):
                continue
            projected = _project_catalog_dict(raw, principal, self.db)
            if raw["activity_type"] == "TESTING":
                meta = raw.get("metadata") or {}
                badge = self._verify_testing_capability(
                    principal, org_code=raw["org_code"],
                    test_parameter=f.test_parameter or str(meta.get("test_parameter") or ""),
                    test_method=f.test_method or str(meta.get("test_method") or ""),
                    standard_code=str(meta.get("standard_code") or ""), service_name_vi=raw["service_name_vi"],
                )
                projected["capability_check"] = badge.model_dump()
                projected["has_valid_capability"] = badge.has_valid_capability
                projected["capability_status"] = badge.capability_status
            items.append(projected)
            comparisons.setdefault(f"{raw['activity_type']}:{raw['service_code']}:{raw['scale_tier']}", []).append(projected)
            if len(items) >= f.limit:
                break
        return {"fx_rate": _fx_dict(fx), "count": len(items), "items": items, "comparisons": comparisons}

    def _load_org_activity_items(self, org_code: str, activity_type: ActivityType, fx_sell: float) -> list[dict[str, Any]]:
        return [_raw_row_to_catalog_dict(r, fx_sell) for r in self._fetch_active_catalog_rows(activity_type=activity_type, org_codes=[org_code], limit=300)]

    def _filter_by_service_code(self, items: list[dict[str, Any]], service_code: str, org_code: str, activity_type: str) -> list[dict[str, Any]]:
        clean = normalize_nfc(service_code).upper()
        if not clean:
            return items
        exact = [it for it in items if it["service_code"].upper() == clean]
        if exact:
            return exact
        target_norm = _norm_code(clean)
        fuzzy = [it for it in items if _norm_code(it["service_code"]) == target_norm]
        if not fuzzy:
            raise ValueError(f"Không tìm thấy dịch vụ {activity_type} mã '{service_code}' cho tổ chức {org_code}.")
        return fuzzy

    def _pick_scale_matched_item(self, items: list[dict[str, Any]], tier: str, org_code: str, activity_type: str) -> dict[str, Any]:
        for cand in _scale_tier_candidates(tier):
            matched = [it for it in items if it["scale_tier"].upper() == cand]
            if matched:
                return matched[0]
        if items:
            return items[0]
        raise ValueError(f"Không tìm thấy biểu giá {activity_type} phù hợp cho tổ chức {org_code}.")

    def _pick_testing_item(self, items: list[dict[str, Any]], req: TestingPriceRequest) -> dict[str, Any]:
        if not items:
            raise ValueError(f"Tổ chức {req.org_code} chưa có biểu giá TESTING đang hiệu lực.")
        filtered = self._filter_by_service_code(items, req.service_code, req.org_code, "TESTING")
        if req.service_code or not any((req.test_parameter, req.test_method, req.sample_matrix, req.standard_code)):
            return filtered[0]
        scored: list[tuple[int, float, dict[str, Any]]] = []
        req_std_norm = normalize_standard_code(req.standard_code)
        for it in filtered:
            meta = it.get("metadata") or {}
            score = sum(
                w for val, mkey, w in (
                    (req.test_parameter, "test_parameter", 4),
                    (req.test_method, "test_method", 3),
                    (req.sample_matrix, "sample_matrix", 2),
                )
                if val and _matches_filter_text(val, meta.get(mkey), it["service_name_vi"], it["notes_vi"])
            )
            if req_std_norm and req_std_norm in normalize_standard_code(str(meta.get("standard_code") or it["service_name_vi"])):
                score += 3
            if score > 0:
                scored.append((score, -it["sell_price_vnd"], it))
        if not scored:
            raise ValueError(f"Không tìm thấy phép thử phù hợp tại {req.org_code} cho chỉ tiêu '{req.test_parameter or req.standard_code}'.")
        scored.sort(key=lambda tup: (-tup[0], -tup[1]))
        return scored[0][2]

    def _prepare_activity_items(
        self, principal: AuthPrincipal | None, org_code: str, activity_type: ActivityType, service_code: str, allow_network_fx: bool
    ) -> tuple[AuthPrincipal, ExchangeRateInfo, list[dict[str, Any]]]:
        _assert_commercial_access(self.db, principal)
        assert principal is not None
        from src.crm.org_pricing_catalog_service import ACTIVITY_LABELS_VI, org_supports_activity

        fx = get_vietcombank_usd_rate(allow_network=allow_network_fx)
        items = self._load_org_activity_items(org_code, activity_type, fx.sell)
        supported, enabled_acts = org_supports_activity(self.db, org_code, activity_type)
        has_explicit_profile = self.db.fetchone(
            "SELECT 1 FROM org_pricing_catalog_profiles WHERE UPPER(org_code) = ? LIMIT 1",
            (normalize_nfc(org_code).upper(),),
        ) is not None
        if not supported and enabled_acts and (has_explicit_profile or not items):
            act_vi = ACTIVITY_LABELS_VI.get(activity_type, activity_type)
            sup_vi = ", ".join(ACTIVITY_LABELS_VI.get(a, a) for a in enabled_acts)
            raise ValueError(
                f"Tổ chức {org_code} không cung cấp dịch vụ {act_vi} ({activity_type}). "
                f"Hoạt động hỗ trợ: {sup_vi}."
            )
        if not items:
            raise ValueError(f"Tổ chức {org_code} chưa có biểu giá {activity_type} đang hiệu lực.")
        return principal, fx, self._filter_by_service_code(items, service_code, org_code, activity_type)

    def calculate_testing_price(
        self, principal: AuthPrincipal | None, req: TestingPriceRequest, *, allow_network_fx: bool = False
    ) -> ActivityPriceBreakdown:
        auth_p, fx, filtered = self._prepare_activity_items(principal, req.org_code, "TESTING", req.service_code, allow_network_fx)
        chosen = self._pick_testing_item(filtered, req)
        meta, qty = chosen.get("metadata") or {}, float(req.sample_count)
        base_sell = round(chosen["sell_price_vnd"] * qty, 2)
        surcharge_pct = _finite_pct(req.express_surcharge_pct if req.express_surcharge_pct is not None else meta.get("express_surcharge_pct", 50.0), "express_surcharge_pct")
        surcharges = round(base_sell * surcharge_pct / 100.0, 2) if req.is_express else 0.0
        badge = self._verify_testing_capability(
            auth_p, org_code=chosen["org_code"],
            test_parameter=req.test_parameter or str(meta.get("test_parameter") or ""),
            test_method=req.test_method or str(meta.get("test_method") or ""),
            standard_code=req.standard_code or str(meta.get("standard_code") or ""), service_name_vi=chosen["service_name_vi"],
        )
        lead_days = max(1, int(meta["express_lead_time_days"])) if (req.is_express and meta.get("express_lead_time_days") is not None) else int(chosen["lead_time_days"] or 0)
        cost_map: dict[str, float] | None = None
        if can_view_cost_price(auth_p, self.db, resource_id=chosen["catalog_item_id"]):
            base_c = round(chosen["cost_price"] * (fx.sell if chosen["base_currency"] == "USD" else 1.0) * qty, 2)
            exp_c = round(base_c * surcharge_pct / 100.0, 2) if req.is_express else 0.0
            cost_map = {"base_cost_vnd": base_c, "express_surcharge_cost_vnd": exp_c, "total_cost_vnd": round(base_c + exp_c, 2)}
        return self._finalize_breakdown(
            principal=auth_p, chosen=chosen, activity_type="TESTING", scale_tier=chosen["scale_tier"],
            quantity=qty, base_sell_vnd=base_sell, surcharges_vnd=surcharges, subtotal_before_discount_vnd=round(base_sell + surcharges, 2),
            requested_discount_pct=req.discount_pct, fx_sell=fx.sell, lead_time_days=lead_days,
            capability_check=badge, cost_breakdown=cost_map, warnings_vi=[badge.warning_vi] if badge.warning_vi else [],
        )

    def calculate_certification_price(
        self, principal: AuthPrincipal | None, req: CertificationPriceRequest, *, allow_network_fx: bool = False
    ) -> ActivityPriceBreakdown:
        auth_p, fx, filtered = self._prepare_activity_items(principal, req.org_code, "CERTIFICATION", req.service_code, allow_network_fx)
        tier = normalize_nfc(req.scale_tier).upper() or resolve_scale_tier(req.scale_basis, req.employee_count, req.department_count, req.farming_area_ha)
        chosen = self._pick_scale_matched_item(filtered, tier, req.org_code, "CERTIFICATION")
        meta, mult = chosen.get("metadata") or {}, (fx.sell if chosen["base_currency"] == "USD" else 1.0)
        initial_audit = chosen["sell_price_vnd"]
        surv_unit = round(chosen["annual_surveillance_sell"] * mult, 2)
        surv_y1 = surv_unit if req.include_surveillance_2_years else 0.0
        surv_y2 = surv_unit if req.include_surveillance_2_years else 0.0
        recert_sell = round(_finite_non_neg(meta.get("recertification_sell"), "recertification_sell") * mult, 2) if req.include_recertification else 0.0
        mark = normalize_nfc(req.accreditation_mark).upper()
        if mark not in VALID_ACCREDITATION_MARKS:
            raise ValueError(f"accreditation_mark không hợp lệ: {req.accreditation_mark!r}")
        accred_fee, warnings = self._resolve_accreditation_fee(chosen, meta, mark)
        cost_map: dict[str, float] | None = None
        if can_view_cost_price(auth_p, self.db, resource_id=chosen["catalog_item_id"]):
            init_c = round(chosen["cost_price"] * mult, 2)
            surv_c = round(chosen["annual_surveillance_cost"] * mult, 2) if req.include_surveillance_2_years else 0.0
            rec_c = round(_finite_non_neg(meta.get("recertification_cost"), "recertification_cost") * mult, 2) if req.include_recertification else 0.0
            cost_map = {"initial_audit_cost_vnd": init_c, "surveillance_year1_cost_vnd": surv_c, "surveillance_year2_cost_vnd": surv_c, "recertification_cost_vnd": rec_c, "total_cost_vnd": round(init_c + surv_c * 2 + rec_c, 2)}
        return self._finalize_breakdown(
            principal=auth_p, chosen=chosen, activity_type="CERTIFICATION", scale_tier=tier, quantity=1.0,
            base_sell_vnd=initial_audit, initial_audit_vnd=initial_audit, surveillance_year1_vnd=surv_y1,
            surveillance_year2_vnd=surv_y2, recertification_vnd=recert_sell, accreditation_fee_vnd=accred_fee,
            subtotal_before_discount_vnd=round(initial_audit + surv_y1 + surv_y2 + recert_sell + accred_fee, 2),
            requested_discount_pct=req.discount_pct, fx_sell=fx.sell, lead_time_days=int(chosen["lead_time_days"] or 0),
            capability_check=CapabilityVerificationBadge(has_valid_capability=False, capability_status="NOT_APPLICABLE"),
            cost_breakdown=cost_map, warnings_vi=warnings,
        )

    def _resolve_accreditation_fee(self, chosen: dict[str, Any], meta: dict[str, Any], mark: str) -> tuple[float, list[str]]:
        warnings: list[str] = []
        allowed_marks = [normalize_nfc(m).upper() for m in (meta.get("accreditation_marks") or []) if m]
        if mark and mark != "NONE" and allowed_marks and mark not in allowed_marks:
            warnings.append(f"Lưu ý dấu công nhận: {chosen['org_code']} cấu hình hỗ trợ {', '.join(allowed_marks)}, không có {mark}.")
        fee_map = {"IAF": float(chosen["iaf_fee_vnd"] or 0.0), "BOA": _finite_non_neg(meta.get("boa_fee_vnd"), "boa_fee_vnd"), "MINISTRY": _finite_non_neg(meta.get("ministry_fee_vnd"), "ministry_fee_vnd")}
        return round(fee_map.get(mark, 0.0), 2), warnings

    def calculate_training_price(
        self, principal: AuthPrincipal | None, req: TrainingPriceRequest, *, allow_network_fx: bool = False
    ) -> ActivityPriceBreakdown:
        mode, unit = normalize_nfc(req.delivery_mode).upper() or "IN_HOUSE", normalize_nfc(req.billing_unit).upper() or "DAY"
        if mode not in VALID_DELIVERY_MODES:
            raise ValueError(f"delivery_mode không hợp lệ: {req.delivery_mode!r}")
        if unit not in VALID_BILLING_UNITS:
            raise ValueError(f"billing_unit không hợp lệ: {req.billing_unit!r}")
        auth_p, fx, filtered = self._prepare_activity_items(principal, req.org_code, "TRAINING", req.service_code, allow_network_fx)
        chosen = self._pick_training_item(filtered, mode, unit)
        meta, warnings = chosen.get("metadata") or {}, []
        if unit == "TRAINEE":
            min_t = max(0, int(meta.get("min_trainees") or 0))
            eff_t = max(req.trainee_count, min_t) if min_t > 0 else req.trainee_count
            if min_t > 0 and req.trainee_count < min_t:
                warnings.append(f"Áp dụng tối thiểu {min_t} học viên theo quy định gói đào tạo (yêu cầu: {req.trainee_count}).")
            qty, unit_lbl = float(eff_t), chosen["unit_label"] or "Học viên"
        else:
            qty, unit_lbl = float(req.training_days), chosen["unit_label"] or "Ngày"
        base_sell = round(chosen["sell_price_vnd"] * qty, 2)
        cost_map = None
        if can_view_cost_price(auth_p, self.db, resource_id=chosen["catalog_item_id"]):
            u_cost = round(chosen["cost_price"] * (fx.sell if chosen["base_currency"] == "USD" else 1.0), 2)
            cost_map = {"unit_cost_vnd": u_cost, "total_cost_vnd": round(u_cost * qty, 2)}
        return self._finalize_breakdown(
            principal=auth_p, chosen=chosen, activity_type="TRAINING", scale_tier=chosen["scale_tier"],
            quantity=qty, unit_label=unit_lbl, base_sell_vnd=base_sell, subtotal_before_discount_vnd=base_sell,
            requested_discount_pct=req.discount_pct, fx_sell=fx.sell, lead_time_days=int(chosen["lead_time_days"] or 0),
            capability_check=CapabilityVerificationBadge(has_valid_capability=False, capability_status="NOT_APPLICABLE"),
            cost_breakdown=cost_map, warnings_vi=warnings,
        )

    def _pick_training_item(self, items: list[dict[str, Any]], mode: str, unit: str) -> dict[str, Any]:
        scored = [
            ((2 if normalize_nfc((it.get("metadata") or {}).get("delivery_mode")).upper() == mode else (1 if not (it.get("metadata") or {}).get("delivery_mode") else 0))
             + (2 if normalize_nfc((it.get("metadata") or {}).get("billing_unit")).upper() == unit else (1 if not (it.get("metadata") or {}).get("billing_unit") else 0)),
             -it["sell_price_vnd"], it)
            for it in items
        ]
        scored.sort(key=lambda tup: (-tup[0], -tup[1]))
        return scored[0][2]

    def calculate_consulting_price(
        self, principal: AuthPrincipal | None, req: ConsultingPriceRequest, *, allow_network_fx: bool = False
    ) -> ActivityPriceBreakdown:
        pkg = normalize_nfc(req.consulting_package).upper() or "SINGLE_MS"
        if pkg not in VALID_CONSULTING_PACKAGES:
            raise ValueError(f"consulting_package không hợp lệ: {req.consulting_package!r}")
        auth_p, fx, filtered = self._prepare_activity_items(principal, req.org_code, "CONSULTING", req.service_code, allow_network_fx)
        pkg_items = [it for it in filtered if normalize_nfc((it.get("metadata") or {}).get("consulting_package")).upper() == pkg or pkg in it["service_code"].upper()]
        tier = normalize_nfc(req.scale_tier).upper() or resolve_scale_tier(req.scale_basis, req.employee_count, req.department_count, req.farming_area_ha)
        chosen = self._pick_scale_matched_item(pkg_items or filtered, tier, req.org_code, "CONSULTING")
        cost_map = None
        if can_view_cost_price(auth_p, self.db, resource_id=chosen["catalog_item_id"]):
            u_cost = round(chosen["cost_price"] * (fx.sell if chosen["base_currency"] == "USD" else 1.0), 2)
            cost_map = {"unit_cost_vnd": u_cost, "total_cost_vnd": u_cost}
        return self._finalize_breakdown(
            principal=auth_p, chosen=chosen, activity_type="CONSULTING", scale_tier=tier, quantity=1.0,
            base_sell_vnd=chosen["sell_price_vnd"], subtotal_before_discount_vnd=chosen["sell_price_vnd"],
            requested_discount_pct=req.discount_pct, fx_sell=fx.sell, lead_time_days=int(chosen["lead_time_days"] or 0),
            capability_check=CapabilityVerificationBadge(has_valid_capability=False, capability_status="NOT_APPLICABLE"),
            cost_breakdown=cost_map, warnings_vi=[],
        )

    def _finalize_breakdown(
        self, *, principal: AuthPrincipal, chosen: dict[str, Any], activity_type: ActivityType,
        scale_tier: str, quantity: float, base_sell_vnd: float, subtotal_before_discount_vnd: float,
        requested_discount_pct: float, fx_sell: float, lead_time_days: int,
        capability_check: CapabilityVerificationBadge, cost_breakdown: dict[str, float] | None,
        warnings_vi: list[str], **extra: Any,
    ) -> ActivityPriceBreakdown:
        max_disc = _user_discount_cap(self.db, principal, chosen["max_discount_pct"], chosen["catalog_item_id"])
        vat_rate = float(chosen["vat_rate_percent"])
        calc = _compute_discount_and_vat(
            subtotal_before_discount_vnd=subtotal_before_discount_vnd, requested_discount_pct=requested_discount_pct,
            max_allowed_discount_pct=max_disc, vat_rate_percent=vat_rate, fx_sell=fx_sell,
        )
        all_warnings = list(warnings_vi)
        if calc["requires_discount_approval"]:
            all_warnings.append(
                f"Chiết khấu đề xuất ({calc['requested_discount_pct']:.1f}%) vượt trần cho phép "
                f"({calc['max_allowed_discount_pct']:.1f}%) — khóa trạng thái PENDING_DISCOUNT_APPROVAL."
            )
        return ActivityPriceBreakdown(
            catalog_item_id=chosen["catalog_item_id"], org_code=chosen["org_code"], org_name=chosen["org_name"],
            activity_type=activity_type, service_code=chosen["service_code"], service_name_vi=chosen["service_name_vi"],
            scale_tier=scale_tier, quantity=quantity, unit_label=extra.pop("unit_label", "") or chosen["unit_label"],
            base_sell_vnd=base_sell_vnd, subtotal_before_discount_vnd=subtotal_before_discount_vnd,
            vat_rate_percent=vat_rate, lead_time_days=lead_time_days, capability_check=capability_check,
            cost_breakdown=cost_breakdown, notes_vi=chosen["notes_vi"], warnings_vi=all_warnings, **extra, **calc,
        )

    def _calculate_line_for_org(
        self, principal: AuthPrincipal, org_code: str, line: MultiOrgCompareLineRequest,
        discount_pct: float, allow_network_fx: bool,
    ) -> ActivityPriceBreakdown:
        dispatch: dict[str, tuple[type[BaseModel], Any]] = {
            "TESTING": (TestingPriceRequest, self.calculate_testing_price),
            "CERTIFICATION": (CertificationPriceRequest, self.calculate_certification_price),
            "TRAINING": (TrainingPriceRequest, self.calculate_training_price),
            "CONSULTING": (ConsultingPriceRequest, self.calculate_consulting_price),
        }
        req_cls, fn = dispatch[line.activity_type]
        payload = line.model_dump(exclude={"activity_type", "discount_pct"})
        req_obj = req_cls(org_code=org_code, discount_pct=discount_pct, **{k: payload[k] for k in req_cls.model_fields if k in payload})
        return fn(principal, req_obj, allow_network_fx=allow_network_fx)

    def _build_org_option(
        self, principal: AuthPrincipal, org_code: str, req: MultiOrgComparisonRequest, fx: ExchangeRateInfo
    ) -> tuple[OrgComparisonOption, str]:
        org_row = _resolve_org_row(self.db, org_code)
        if org_row is None:
            missing = [f"{ln.activity_type}:{ln.service_code or ln.consulting_package or 'DEFAULT'}" for ln in req.lines]
            return OrgComparisonOption(org_code=org_code, org_name=org_code, has_capability_gap=True, missing_services=missing, capability_warnings=[f"Không tìm thấy tổ chức {org_code} trong danh mục."]), ""
        org_id, canonical_code, org_name, is_priority = org_row
        items, missing_services, cap_warnings, has_gap = [], [], [], False
        for ln in req.lines:
            eff_disc = ln.discount_pct if ln.discount_pct is not None else req.requested_discount_pct
            try:
                bd = self._calculate_line_for_org(principal, canonical_code, ln, eff_disc, req.allow_network_fx)
            except ValueError as exc:
                missing_services.append(f"{ln.activity_type}:{ln.service_code or ln.test_parameter or ln.consulting_package or 'DEFAULT'}")
                cap_warnings.append(str(exc))
                has_gap = True
                continue
            items.append(bd)
            has_gap = has_gap or (bd.capability_check.capability_status == "MISSING_OR_EXPIRED")
            if bd.capability_check.warning_vi:
                cap_warnings.append(bd.capability_check.warning_vi)
        before_vat = round(sum(it.subtotal_before_vat_vnd for it in items), 2)
        after_vat = round(sum(it.total_after_vat_vnd for it in items), 2)
        costs = [float(it.cost_breakdown["total_cost_vnd"]) for it in items if it.cost_breakdown is not None]
        total_cost = round(sum(costs), 2) if (items and len(costs) == len(items)) else None
        return OrgComparisonOption(
            org_code=canonical_code, org_name=org_name, is_priority=is_priority, items=items,
            total_before_vat_vnd=before_vat, total_after_vat_vnd=after_vat,
            total_usd=convert_vnd_to_usd(after_vat, fx.sell), total_cost_vnd=total_cost,
            capability_warnings=list(dict.fromkeys(cap_warnings)), has_capability_gap=has_gap, missing_services=missing_services,
        ), org_id

    def _lookup_internal_line_cost(self, item: ActivityPriceBreakdown, fx_sell: float) -> float:
        if item.cost_breakdown is not None:
            return round(float(item.cost_breakdown.get("total_cost_vnd", 0.0)), 2)
        if not item.catalog_item_id:
            return 0.0
        row = self.db.fetchone("SELECT base_currency, cost_price, annual_surveillance_cost FROM service_pricing_catalog WHERE catalog_item_id = ? LIMIT 1", (item.catalog_item_id,))
        if row is None:
            return 0.0
        mult = fx_sell if str(row[0] or "VND").upper() == "USD" else 1.0
        base_c = float(row[1] or 0.0) * mult
        if item.activity_type in {"TESTING", "TRAINING"}:
            return round(base_c * item.quantity, 2)
        return round(base_c + float(row[2] or 0.0) * mult * (2 if item.surveillance_year1_vnd > 0 else 0), 2)

    def _persist_comparison_quote(
        self, *, principal: AuthPrincipal, req: MultiOrgComparisonRequest, fx: ExchangeRateInfo,
        options: list[OrgComparisonOption], org_id_map: dict[str, str], recommended_code: str,
        status: Literal["DRAFT", "PENDING_DISCOUNT_APPROVAL"], max_req_disc: float, max_allowed_disc: float,
    ) -> tuple[str, str]:
        quote_id, quote_code, now = f"MQT-{uuid4().hex[:10].upper()}", f"BG-{uuid4().hex[:6].upper()}", _now_iso()
        rec_opt = next((o for o in options if o.org_code == recommended_code), options[0])
        summary_cost = round(sum(self._lookup_internal_line_cost(it, fx.sell) for it in rec_opt.items), 2)
        self.db.execute(
            _INSERT_QUOTE_SQL,
            (quote_id, quote_code, principal.canonical_owner_id, normalize_nfc(req.customer_id) or None, normalize_nfc(req.engagement_id) or None,
             normalize_nfc(req.sales_session_id), normalize_nfc(req.title_vi) or quote_code, req.display_currency, fx.currency_code,
             fx.buy_cash, fx.buy_transfer, fx.sell, fx.source, fx.vcb_updated_at, max_req_disc, max_allowed_disc, summary_cost,
             rec_opt.total_before_vat_vnd, rec_opt.total_after_vat_vnd, rec_opt.total_usd, status, now, now),
        )
        for opt in options:
            oid = org_id_map.get(opt.org_code, "")
            if not oid:
                continue
            is_sel = 1 if opt.org_code == recommended_code else 0
            for it in opt.items:
                line_cost = self._lookup_internal_line_cost(it, fx.sell)
                self.db.execute(
                    _INSERT_QUOTE_ITEM_SQL,
                    (f"MQI-{uuid4().hex[:10].upper()}", quote_id, oid, it.catalog_item_id or None, it.activity_type, it.service_code,
                     it.service_name_vi, it.quantity, it.unit_label, "VND", fx.sell, round(line_cost / max(1.0, it.quantity), 2),
                     round(it.subtotal_before_discount_vnd / max(1.0, it.quantity), 2), it.effective_discount_pct,
                     it.max_allowed_discount_pct, line_cost, it.subtotal_before_vat_vnd, it.total_usd, is_sel, it.notes_vi, now, now),
                )
        return quote_id, quote_code

    def _rank_and_recommend_options(self, options: list[OrgComparisonOption]) -> tuple[list[OrgComparisonOption], str]:
        ranked = sorted(options, key=lambda o: (1 if o.missing_services or not o.items else 0, o.total_after_vat_vnd, 0 if o.is_priority else 1, o.org_code))
        for idx, opt in enumerate(ranked, start=1):
            opt.rank_by_price = idx
        viable = [o for o in ranked if o.items and not o.missing_services and not o.has_capability_gap]
        complete = [o for o in ranked if o.items and not o.missing_services]
        return ranked, (viable or complete or ranked)[0].org_code if ranked else ""

    def _summarize_discount_status(
        self, principal: AuthPrincipal, req: MultiOrgComparisonRequest, options: list[OrgComparisonOption]
    ) -> tuple[float, float, bool, Literal["DRAFT", "PENDING_DISCOUNT_APPROVAL"], list[str]]:
        all_items = [it for o in options for it in o.items]
        max_req = max([req.requested_discount_pct, *(it.requested_discount_pct for it in all_items)])
        max_allowed = min(it.max_allowed_discount_pct for it in all_items) if all_items else _user_discount_cap(self.db, principal, 100.0, "*")
        req_approval = any(it.requires_discount_approval for it in all_items) if all_items else (max_req > max_allowed + 1e-6)
        status: Literal["DRAFT", "PENDING_DISCOUNT_APPROVAL"] = "PENDING_DISCOUNT_APPROVAL" if req_approval else "DRAFT"
        warnings = [f"Chiết khấu đề xuất ({max_req:.1f}%) vượt trần ({max_allowed:.1f}%) — báo giá bị khóa ở trạng thái PENDING_DISCOUNT_APPROVAL chờ Admin phê duyệt."] if req_approval else []
        for opt in options:
            warnings.extend(opt.capability_warnings)
        return max_req, max_allowed, req_approval, status, list(dict.fromkeys(warnings))

    def compare_multi_org_quotes(self, principal: AuthPrincipal | None, req: MultiOrgComparisonRequest) -> MultiOrgComparisonResponse:
        _assert_commercial_access(self.db, principal)
        assert principal is not None
        fx = get_vietcombank_usd_rate(allow_network=req.allow_network_fx)
        options, org_id_map = [], {}
        for code in req.org_codes:
            opt, oid = self._build_org_option(principal, code, req, fx)
            options.append(opt)
            if oid:
                org_id_map[opt.org_code] = oid
        ranked, recommended_code = self._rank_and_recommend_options(options)
        max_req, max_allowed, req_approval, status, warnings = self._summarize_discount_status(principal, req, ranked)
        quote_id, quote_code = self._persist_comparison_quote(
            principal=principal, req=req, fx=fx, options=ranked, org_id_map=org_id_map,
            recommended_code=recommended_code, status=status, max_req_disc=max_req, max_allowed_disc=max_allowed,
        ) if req.persist_quote else ("", "")
        return MultiOrgComparisonResponse(
            quote_id=quote_id, quote_code=quote_code, title_vi=normalize_nfc(req.title_vi) or quote_code,
            display_currency=req.display_currency, status=status, requires_discount_approval=req_approval,
            requested_discount_pct=round(max_req, 2), max_allowed_discount_pct=round(max_allowed, 2),
            fx_rate=_fx_dict(fx), options=ranked, recommended_org_code=recommended_code, warnings_vi=warnings,
        )

    @staticmethod
    def _clean_quote_item_notes(quote: dict[str, Any]) -> dict[str, Any]:
        for item in quote.get("items") or []:
            if isinstance(item, dict) and "notes_vi" in item:
                item["notes_vi"] = parse_item_meta(item["notes_vi"])[0]
        return quote

    def get_quote(self, principal: AuthPrincipal | None, quote_id: str) -> dict[str, Any] | None:
        if principal is None:
            raise PermissionError("Từ chối truy cập báo giá: thiếu thông tin xác thực.")
        quote = _ent_get_quote(self.db, principal, quote_id)
        return self._clean_quote_item_notes(quote) if quote is not None else None

    def list_quotes(self, principal: AuthPrincipal | None, *, limit: int = 50) -> list[dict[str, Any]]:
        if principal is None:
            raise PermissionError("Từ chối truy cập danh sách báo giá: thiếu thông tin xác thực.")
        return [self._clean_quote_item_notes(q) for q in _ent_list_quotes(self.db, principal, limit=limit)]

    @staticmethod
    def export_comparison_markdown(comparison: MultiOrgComparisonResponse) -> str:
        """Render side-by-side comparison table in NFC Vietnamese Markdown (zero cost leakage)."""
        fx_sell = float((comparison.fx_rate or {}).get("sell") or 0.0)
        lines = [
            f"## Bảng so sánh báo giá đa tổ chức{f' ({comparison.quote_code})' if comparison.quote_code else ''}",
            f"- Trạng thái: **{comparison.status}** | Đề xuất ưu tiên: **{comparison.recommended_org_code or 'Chưa xác định'}**",
            f"- Tỷ giá tham chiếu Vietcombank: **1 USD = {format_vnd(fx_sell)}** ({(comparison.fx_rate or {}).get('source', '')})",
            "", "| Hạng | Tổ chức | Số hạng mục | Trước VAT (VND) | Sau VAT (VND) | Quy đổi USD | Trạng thái năng lực |", "|---:|---|---:|---:|---:|---:|---|",
        ]
        for opt in comparison.options:
            cap_txt = "Thiếu/Hết hạn" if opt.has_capability_gap else "Đạt"
            prio = " (Ưu tiên)" if opt.is_priority else ""
            lines.append(
                f"| #{opt.rank_by_price} | {opt.org_code} — {opt.org_name}{prio} | {len(opt.items)} "
                f"| {format_vnd(opt.total_before_vat_vnd)} | {format_vnd(opt.total_after_vat_vnd)} | {format_usd(opt.total_usd)} | {cap_txt} |"
            )
        if comparison.warnings_vi:
            lines.extend(["", "### Lưu ý & Cảnh báo", *[f"- {w}" for w in comparison.warnings_vi]])
        return normalize_nfc("\n".join(lines))


__all__ = [
    "ActivityPriceBreakdown", "ActivityType", "CapabilityVerificationBadge",
    "CertificationPriceRequest", "ConsultingPriceRequest", "MultiOrgCompareLineRequest",
    "MultiOrgComparisonRequest", "MultiOrgComparisonResponse", "MultiOrgPricingService",
    "OrgComparisonOption", "PricingCatalogItemCreate", "PricingCatalogItemRecord",
    "PricingLookupFilter", "TestingPriceRequest", "TrainingPriceRequest",
    "VALID_ACCREDITATION_MARKS", "VALID_ACTIVITY_TYPES", "VALID_BILLING_UNITS",
    "VALID_CONSULTING_PACKAGES", "VALID_DELIVERY_MODES", "VALID_DISPLAY_CURRENCIES",
    "encode_item_meta", "parse_item_meta", "resolve_scale_tier",
]
