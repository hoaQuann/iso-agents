"""ISOCERT Sales Pricing Calculator (reads configs/sales_kb/*.yaml + RBAC discount cap)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
import unicodedata
from typing import Any

import yaml

from src.core.settings import PROJECT_ROOT
from src.core.user_auth import AuthPrincipal
from src.sales.exchange_rate import ExchangeRateInfo, convert_vnd_to_usd
from src.sales.schemas import (
    IndustryAnalysis,
    NormalizedCustomerProfile,
    QuotationLineItem,
    QuotationOptionTotals,
    QuotationProposal,
    ScaleClassification,
    ScaleTier,
    SessionPricingConfig,
)

SALES_KB_DIR = PROJECT_ROOT / "configs" / "sales_kb"
DEFAULT_IAF_MARK_VND = 6_000_000
DEFAULT_LAYOUT_FEE_PER_SITE_VND = 5_000_000
DEFAULT_AWARENESS_CERT_FEE_VND = 300_000
DEFAULT_INTERNAL_AUDIT_CERT_FEE_VND = 500_000
DEFAULT_EXTRA_SITE_SURCHARGE_VND = 4_000_000

_INDUSTRY_RULES: tuple[tuple[str, str, tuple[str, ...], bool], ...] = (
    ("nong_nghiep", "Nông nghiệp & Vùng trồng", ("vietgap", "globalgap", "hữu cơ", "huu co", "trồng trọt", "trong trot", "vùng trồng", "11401", "11041", "chăn nuôi"), True),
    ("thuc_pham", "Thực phẩm & Đồ uống", ("thực phẩm", "thuc pham", "nước yến", "nuoc yen", "chè ", "che xanh", "cà phê", "ca phe", "haccp", "22000", "fssc", "bánh", "sữa", "đồ uống"), True),
    ("yte", "Y tế & Trang thiết bị y tế", ("y tế", "13485", "thiết bị y tế", "dược", "bệnh viện", "phòng khám"), False),
    ("cntt", "Công nghệ thông tin & An toàn thông tin", ("cntt", "phần mềm", "software", "27001", "an toàn thông tin", "data center", "saas"), False),
    ("xnk", "Xuất nhập khẩu & Logistics", ("xuất nhập khẩu", "logistics", "vận tải", "kho vận", "hải quan", "supply chain"), False),
    ("xd", "Xây dựng & Vật liệu xây dựng", ("xây dựng", "xi măng", "thép", "gạch", "qcvn 16", "kết cấu", "công trình"), False),
    ("hiep_hoi", "Hiệp hội, Viện & Tổ chức công", ("hiệp hội", "viện ", "trường ", "tổ chức công", "phi lợi nhuận"), False),
    ("co_ban", "Sản xuất, Cơ khí & Dịch vụ cơ bản", (), False),
)

_SCALE_LABELS_VI: dict[ScaleTier, str] = {
    ScaleTier.SMALL: "Quy mô Nhỏ",
    ScaleTier.SMALL_TO_MEDIUM: "Quy mô Nhỏ đến Vừa",
    ScaleTier.MEDIUM_TO_LARGE: "Quy mô Vừa đến Lớn",
    ScaleTier.LARGE: "Quy mô Lớn",
}


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


def _load_yaml(name: str, kb_dir: Path | None = None) -> dict[str, Any]:
    path = (kb_dir or SALES_KB_DIR) / name
    if not path.is_file():
        return {}
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


@lru_cache(maxsize=4)
def load_pricing_catalog(kb_dir_str: str = "") -> dict[str, Any]:
    base = Path(kb_dir_str) if kb_dir_str else SALES_KB_DIR
    return _load_yaml("pricing_catalog.yaml", base)


def clear_pricing_cache() -> None:
    load_pricing_catalog.cache_clear()


def _is_farming_scope(profile: NormalizedCustomerProfile) -> bool:
    if profile.farming_area_ha is not None and profile.farming_area_ha > 0:
        return True
    joined = _nfc(" ".join([profile.business_scope, *profile.requested_standards])).lower()
    return any(tok in joined for tok in ("vietgap", "globalg", "11401", "11041", "hữu cơ", "vùng trồng"))


def classify_company_scale(profile: NormalizedCustomerProfile) -> ScaleClassification:
    """Dual scale classification: FARMING_AREA_HA vs EMPLOYEES_AND_DEPTS."""
    if _is_farming_scope(profile) and (profile.farming_area_ha or 0.0) > 0:
        ha = float(profile.farming_area_ha or 0.0)
        if ha <= 5.0:
            tier = ScaleTier.SMALL
        elif ha <= 20.0:
            tier = ScaleTier.SMALL_TO_MEDIUM
        elif ha <= 50.0:
            tier = ScaleTier.MEDIUM_TO_LARGE
        else:
            tier = ScaleTier.LARGE
        return ScaleClassification(
            scale_tier=tier,
            scale_label_vi=_SCALE_LABELS_VI[tier],
            scale_basis="FARMING_AREA_HA",
            rationale_vi=f"Phân hạng theo diện tích vùng trồng {ha:g} Ha -> {_SCALE_LABELS_VI[tier]}.",
        )

    emp = int(profile.total_employees or 15)
    depts = int(profile.department_count or 3)
    if emp <= 25 and depts <= 4:
        tier = ScaleTier.SMALL
    elif emp <= 60 and depts <= 6:
        tier = ScaleTier.SMALL_TO_MEDIUM
    elif emp <= 150 and depts <= 10:
        tier = ScaleTier.MEDIUM_TO_LARGE
    else:
        tier = ScaleTier.LARGE
    return ScaleClassification(
        scale_tier=tier,
        scale_label_vi=_SCALE_LABELS_VI[tier],
        scale_basis="EMPLOYEES_AND_DEPTS",
        rationale_vi=f"Phân hạng theo {emp} nhân sự / {depts} phòng ban -> {_SCALE_LABELS_VI[tier]}.",
    )


def classify_industry_group(profile: NormalizedCustomerProfile) -> IndustryAnalysis:
    scale = classify_company_scale(profile)
    blob = _nfc(" ".join([profile.company_name, profile.business_scope, *profile.requested_standards])).lower()
    grp_key, grp_name, req_test = "co_ban", "Sản xuất, Cơ khí & Dịch vụ cơ bản", False
    for key, name_vi, kws, needs_test in _INDUSTRY_RULES:
        if kws and any(kw in blob for kw in kws):
            grp_key, grp_name, req_test = key, name_vi, needs_test
            break

    default_stds = {
        "nong_nghiep": ["VietGAP", "Nông nghiệp Hữu cơ (TCVN 11041 / TCVN 11401)"],
        "thuc_pham": ["ISO 22000:2018", "ISO 9001:2015"],
        "yte": ["ISO 13485:2016", "ISO 9001:2015"],
        "cntt": ["ISO/IEC 27001:2022", "ISO 9001:2015"],
        "xd": ["ISO 9001:2015", "ISO 45001:2018"],
    }.get(grp_key, ["ISO 9001:2015"])

    selected = list(dict.fromkeys([_nfc(s) for s in profile.requested_standards if _nfc(s)])) or default_stds
    testing_alert = (
        "Cảnh báo: Ngành Thực phẩm / Nông nghiệp BẮT BUỘC thử nghiệm mẫu sản phẩm tại phòng lab đạt chuẩn ISO/IEC 17025 (tính riêng theo chỉ tiêu)."
        if req_test
        else ""
    )
    notes: list[str] = []
    if profile.audit_sites_count > 1:
        notes.append(f"Đa địa điểm ({profile.audit_sites_count} sites): áp dụng phụ phí đánh giá hiện trường bổ sung.")
    if profile.include_layout_consulting:
        notes.append(f"Đã kèm gói Tư vấn Layout xưởng/kho ({profile.layout_facility_count} cơ sở).")
    return IndustryAnalysis(
        scale=scale,
        primary_group_key=grp_key,
        primary_group_name_vi=grp_name,
        requires_product_testing=req_test,
        testing_alert_vi=testing_alert,
        recommended_standards=selected,
        combo_code="COMBO_IMS" if len(selected) >= 2 else "COMBO_NONE",
        notes_vi=notes,
    )


def evaluate_discount_policy(principal: AuthPrincipal, discount_pct: float) -> dict[str, Any]:
    """Check requested discount_pct against principal.permissions.max_discount_pct."""
    req_d = max(0.0, float(discount_pct or 0.0))
    limit = 100.0 if principal.is_admin else float(principal.permissions.max_discount_pct)
    exceeds = (not principal.is_admin) and (req_d > limit + 1e-6)
    return {
        "requested_discount_pct": round(req_d, 2),
        "max_discount_pct": round(limit, 2),
        "allowed_directly": not exceeds,
        "requires_admin_approval": exceeds,
        "lifecycle_status": "PENDING_DISCOUNT_APPROVAL" if exceeds else "DRAFT_DEMO",
    }


def _lookup_iso_fee(pricing_data: dict[str, Any], std_name: str, tier: ScaleTier) -> tuple[int, int, int]:
    low = _nfc(std_name).lower()
    for entry in pricing_data.get("iso_pricing_matrix") or []:
        code = _nfc(entry.get("code")).lower()
        short = _nfc(entry.get("short_label")).lower()
        if code and (code in low or low in code or (short and short in low)):
            cell = (entry.get("scales") or {}).get(tier.value) or {}
            return (
                int(cell.get("certification_fee", 15_000_000)),
                int(cell.get("iaf_fee", DEFAULT_IAF_MARK_VND)),
                int(cell.get("annual_surveillance_fee", 7_000_000)),
            )
    base_map = {
        ScaleTier.SMALL: (12_000_000, DEFAULT_IAF_MARK_VND, 6_000_000),
        ScaleTier.SMALL_TO_MEDIUM: (18_000_000, DEFAULT_IAF_MARK_VND, 7_000_000),
        ScaleTier.MEDIUM_TO_LARGE: (24_000_000, DEFAULT_IAF_MARK_VND, 10_000_000),
        ScaleTier.LARGE: (30_000_000, DEFAULT_IAF_MARK_VND, 12_000_000),
    }
    return base_map[tier]


def _build_totals(
    name: str,
    items: list[QuotationLineItem],
    discount_pct: float,
    vat_rate: float,
    include_vat: bool,
    surveillance_vnd: int,
    rate_sell: float,
) -> QuotationOptionTotals:
    subtotal = sum(it.line_total for it in items)
    disc_amt = int(round(subtotal * max(0.0, discount_pct) / 100.0))
    before_vat = max(0, subtotal - disc_amt)
    vat_amt = int(round(before_vat * vat_rate)) if include_vat else 0
    grand = before_vat + vat_amt
    return QuotationOptionTotals(
        option_name=name,
        subtotal_vnd=subtotal,
        discount_pct=round(discount_pct, 2),
        discount_amount_vnd=disc_amt,
        total_before_vat_vnd=before_vat,
        vat_amount_vnd=vat_amt,
        grand_total_vnd=grand,
        annual_surveillance_vnd=surveillance_vnd,
        grand_total_usd=convert_vnd_to_usd(grand, rate_sell),
    )


def calculate_quotation(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    pricing_cfg: SessionPricingConfig,
    *,
    principal: AuthPrincipal,
    exchange_rate: ExchangeRateInfo | None = None,
    pricing_data: dict[str, Any] | None = None,
) -> QuotationProposal:
    """Calculate Option 1 (Intensive) & Option 2 (Basic) quotation with RBAC discount policy."""
    catalog = pricing_data if pricing_data is not None else load_pricing_catalog()
    fx = exchange_rate or ExchangeRateInfo()
    tier = analysis.scale.scale_tier
    mandays_map = {
        ScaleTier.SMALL: 6.0,
        ScaleTier.SMALL_TO_MEDIUM: 8.0,
        ScaleTier.MEDIUM_TO_LARGE: 12.0,
        ScaleTier.LARGE: 15.0,
    }
    base_md = mandays_map[tier]
    train_unit = 5_000_000

    opt1: list[QuotationLineItem] = []
    opt2: list[QuotationLineItem] = []
    surv_total = 0

    for std in analysis.recommended_standards:
        cert_fee, iaf_fee, surv_fee = _lookup_iso_fee(catalog, std, tier)
        surv_total += surv_fee
        opt1.append(QuotationLineItem(service_key="certification", service_name=f"Đánh giá & cấp chứng nhận {std}", category="CERTIFICATION", quantity=1, unit_price=cert_fee, line_total=cert_fee))
        opt2.append(QuotationLineItem(service_key="certification", service_name=f"Đánh giá & cấp chứng nhận {std}", category="CERTIFICATION", quantity=1, unit_price=cert_fee, line_total=cert_fee))
        iaf_amt = iaf_fee if profile.include_iaf_mark else 0
        iaf_note = "Đăng ký dấu công nhận IAF." if profile.include_iaf_mark else "Không đăng ký dấu IAF (0 VND)."
        opt1.append(QuotationLineItem(service_key="iaf_mark", service_name=f"Phí dấu công nhận IAF ({std})", category="IAF", quantity=1 if profile.include_iaf_mark else 0, unit_price=iaf_fee, line_total=iaf_amt, notes=iaf_note))
        opt2.append(QuotationLineItem(service_key="iaf_mark", service_name=f"Phí dấu công nhận IAF ({std})", category="IAF", quantity=1 if profile.include_iaf_mark else 0, unit_price=iaf_fee, line_total=iaf_amt, notes=iaf_note))

    aw_extra = max(0, int(profile.awareness_cert_trainees or 0)) * DEFAULT_AWARENESS_CERT_FEE_VND
    ia_extra = max(0, int(profile.internal_audit_cert_trainees or 0)) * DEFAULT_INTERNAL_AUDIT_CERT_FEE_VND
    aw_md = round(base_md * 0.4, 1)
    ia_md = round(base_md * 0.6, 1)
    opt1.append(QuotationLineItem(service_key="awareness_training", service_name="Đào tạo nhận thức chung & Ban ISO", category="TRAINING", mandays=aw_md, unit_price=train_unit, quantity=aw_md, line_total=int(round(aw_md * train_unit)) + aw_extra))
    opt1.append(QuotationLineItem(service_key="internal_audit_training", service_name="Đào tạo đánh giá nội bộ & áp dụng thực tế", category="TRAINING", mandays=ia_md, unit_price=train_unit, quantity=ia_md, line_total=int(round(ia_md * train_unit)) + ia_extra))
    opt2.append(QuotationLineItem(service_key="awareness_training", service_name="Hướng dẫn cơ bản & tài liệu mẫu", category="TRAINING", mandays=round(base_md * 0.5, 1), unit_price=train_unit, quantity=round(base_md * 0.5, 1), line_total=int(round(base_md * 0.5 * train_unit)) + aw_extra))

    extra_sites = max(0, int(profile.audit_sites_count or 1) - 1)
    if extra_sites > 0:
        site_fee = extra_sites * DEFAULT_EXTRA_SITE_SURCHARGE_VND
        opt1.append(QuotationLineItem(service_key="multisite_surcharge", service_name=f"Phụ phí đánh giá đa địa điểm (+{extra_sites} site)", category="MULTISITE", quantity=extra_sites, unit_price=DEFAULT_EXTRA_SITE_SURCHARGE_VND, line_total=site_fee))
        opt2.append(QuotationLineItem(service_key="multisite_surcharge", service_name=f"Phụ phí đánh giá đa địa điểm (+{extra_sites} site)", category="MULTISITE", quantity=extra_sites, unit_price=DEFAULT_EXTRA_SITE_SURCHARGE_VND, line_total=site_fee))

    if profile.include_layout_consulting:
        fac_cnt = max(1, int(profile.layout_facility_count or 1))
        layout_total = fac_cnt * DEFAULT_LAYOUT_FEE_PER_SITE_VND
        opt1.append(QuotationLineItem(service_key="layout_consulting", service_name=f"Tư vấn bố trí Layout xưởng/kho ({fac_cnt} cơ sở)", category="LAYOUT", quantity=fac_cnt, unit_price=DEFAULT_LAYOUT_FEE_PER_SITE_VND, line_total=layout_total))
        opt2.append(QuotationLineItem(service_key="layout_consulting", service_name=f"Tư vấn bố trí Layout xưởng/kho ({fac_cnt} cơ sở)", category="LAYOUT", quantity=fac_cnt, unit_price=DEFAULT_LAYOUT_FEE_PER_SITE_VND, line_total=layout_total))

    policy = evaluate_discount_policy(principal, pricing_cfg.discount_pct)
    t1 = _build_totals("Phương án 1 — Chuyên sâu (Trọn gói)", opt1, pricing_cfg.discount_pct, pricing_cfg.vat_rate, pricing_cfg.include_vat, surv_total, fx.sell)
    t2 = _build_totals("Phương án 2 — Tiêu chuẩn (Tự vận hành)", opt2, pricing_cfg.discount_pct, pricing_cfg.vat_rate, pricing_cfg.include_vat, surv_total, fx.sell)
    assumptions = [
        f"Phân hạng áp dụng: {analysis.scale.scale_label_vi} ({analysis.scale.scale_basis}).",
        f"Tỷ giá quy đổi: {fx.sell:,.0f} VND/USD ({fx.source}).",
    ]
    if analysis.requires_product_testing:
        assumptions.append(analysis.testing_alert_vi)
    return QuotationProposal(
        currency_mode=pricing_cfg.currency_mode,
        exchange_rate_sell=fx.sell,
        exchange_rate_source=fx.source,
        option_1_items=opt1,
        option_2_items=opt2,
        option_1_totals=t1,
        option_2_totals=t2,
        discount_policy=policy,
        assumptions_vi=assumptions,
    )
