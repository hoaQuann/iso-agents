"""Sales Agents 1–3: Intake (OCR ĐKKD), Classifier (Scale/Industry), and Product Code Scanner (HS/VSIC/IAF)."""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any

from pydantic import BaseModel

from src.core.guardrails_pii import check_user_input_guardrails
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.hs_catalog_fts import search_hs_catalog
from src.sales.pricing_calculator import classify_industry_group
from src.sales.schemas import (
    AuditSiteRecord,
    CustomerIntakeInput,
    IndustryAnalysis,
    NormalizedCustomerProfile,
    ProductCodeScanResult,
)

logger = logging.getLogger("iso_agent.sales_intake")

_VSIC_IAF_MAP: tuple[tuple[tuple[str, ...], str, str, str, str], ...] = (
    (("chè", "che xanh", "trà", "cà phê", "ca phe", "nước yến", "thực phẩm", "đồ uống", "bánh", "sữa"), "10 / 11", "IAF 03", "CII / CIV", "0902.10, 2101.11, 2202.99"),
    (("trồng trọt", "rau", "quả", "nông sản", "vietgap", "hữu cơ", "sầu riêng", "xoài"), "01", "IAF 01", "AI", "0804.50, 0810.60, 0709.99"),
    (("cơ khí", "gia công", "kim loại", "máy móc", "khuôn", "linh kiện"), "25 / 28", "IAF 17 / 18", "", "7326.90, 8481.80"),
    (("phần mềm", "cntt", "saas", "it", "dữ liệu", "an toàn thông tin"), "62 / 63", "IAF 33", "", "N/A (Dịch vụ)"),
    (("y tế", "thiết bị y tế", "khẩu trang", "dược"), "32 / 21", "IAF 19 / 13", "", "9018.90, 6307.90"),
    (("xây dựng", "bê tông", "xi măng", "gạch", "công trình"), "41 / 42 / 23", "IAF 28 / 16", "", "2523.29, 6810.19"),
    (("logistics", "kho vận", "vận tải", "xuất nhập khẩu"), "49 / 52", "IAF 31", "", "N/A (Dịch vụ)"),
)


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


class _OCRIntakeHint(BaseModel):
    company_name: str = ""
    tax_code: str = ""
    headquarters_address: str = ""
    business_scope: str = ""


def _build_audit_sites(intake: CustomerIntakeInput) -> tuple[list[AuditSiteRecord], bool]:
    hq = _nfc(intake.headquarters_address)
    fac = _nfc(intake.factory_address)
    fac_same = (not fac) or fac.lower() in ("trùng", "trung", "same") or (hq and fac.lower() == hq.lower())
    if fac_same:
        fac = hq
    sites: list[AuditSiteRecord] = []
    if intake.hq_is_audit_site and hq:
        sites.append(AuditSiteRecord(name="Trụ sở chính", address=hq, site_type="HQ", has_legal_proof=True))
    if intake.factory_is_audit_site and fac and not (fac_same and intake.hq_is_audit_site):
        sites.append(
            AuditSiteRecord(
                name="Xưởng / Cơ sở sản xuất",
                address=fac,
                site_type="FACTORY",
                has_legal_proof=intake.factory_has_legal_proof,
                legal_proof_note=_nfc(intake.factory_legal_proof_note),
            )
        )
    sites.extend(intake.additional_audit_sites)
    if not sites:
        sites.append(AuditSiteRecord(name="Địa điểm chính", address=hq or fac or "Việt Nam", site_type="HQ"))
    return sites, fac_same


def _run_optional_ocr(router: Any, dkkd_image_bytes: bytes | None, dkkd_mime: str) -> _OCRIntakeHint:
    if not (dkkd_image_bytes and router is not None and not getattr(router, "is_dry_run", True)):
        return _OCRIntakeHint()
    try:
        return router.generate_structured(
            prompt="Trích xuất tên công ty, mã số thuế, địa chỉ trụ sở và ngành nghề kinh doanh từ ảnh ĐKKD.",
            schema=_OCRIntakeHint,
            tier="sales_multimodal_vision",
            image_bytes=dkkd_image_bytes,
            image_mime=dkkd_mime,
        )
    except Exception as exc:
        logger.warning("OCR ĐKKD fallback deterministic: %s", exc)
        return _OCRIntakeHint()


def _resolve_headcount(intake: CustomerIntakeInput) -> tuple[int, str]:
    off, con = intake.official_employees, intake.contract_employees
    if off is not None or con is not None:
        return max(1, int(off or 0) + int(con or 0)), f"{int(off or 0)} chính thức + {int(con or 0)} thuê/thời vụ."
    total = int(intake.estimated_total_employees or 15)
    return max(1, total), f"Ước lượng tổng {total} nhân sự."


def run_intake_agent(
    intake: CustomerIntakeInput,
    *,
    router: Any = None,
    dkkd_image_bytes: bytes | None = None,
    dkkd_mime: str = "image/jpeg",
) -> NormalizedCustomerProfile:
    """Normalize 6-group Sales intake (with optional multimodal ĐKKD OCR inside try/except)."""
    if intake.raw_sales_message:
        gr = check_user_input_guardrails(intake.raw_sales_message)
        if not gr.allowed:
            raise ValueError(gr.blocked_reason)

    ocr_hint = _run_optional_ocr(router, dkkd_image_bytes, dkkd_mime)
    company_name = _nfc(intake.company_name or ocr_hint.company_name) or "Khách hàng Doanh nghiệp"
    tax_code = re.sub(r"[^0-9\-]", "", _nfc(intake.tax_code or ocr_hint.tax_code))
    hq_addr = _nfc(intake.headquarters_address or ocr_hint.headquarters_address)
    scope = _nfc(intake.business_scope or ocr_hint.business_scope or intake.raw_sales_message)
    sites, fac_same = _build_audit_sites(intake)
    total_emp, emp_note = _resolve_headcount(intake)
    entity_type = _nfc(intake.legal_entity_type) or ("Hợp tác xã" if "htx" in company_name.lower() else "Doanh nghiệp")

    return NormalizedCustomerProfile(
        company_name=company_name,
        tax_code=tax_code,
        legal_entity_type=entity_type,
        headquarters_address=hq_addr,
        hq_is_audit_site=intake.hq_is_audit_site,
        factory_address=hq_addr if fac_same else _nfc(intake.factory_address),
        factory_same_as_hq=fac_same,
        factory_is_audit_site=intake.factory_is_audit_site,
        factory_has_legal_proof=intake.factory_has_legal_proof,
        factory_legal_proof_note=_nfc(intake.factory_legal_proof_note),
        audit_sites=sites,
        audit_sites_count=max(1, len(sites)),
        business_scope=scope,
        official_employees=intake.official_employees,
        contract_employees=intake.contract_employees,
        total_employees=total_emp,
        employees_note=emp_note,
        department_count=max(1, int(intake.department_count or 3)),
        department_details=_nfc(intake.department_details),
        farming_area_ha=intake.farming_area_ha,
        awareness_cert_trainees=max(0, int(intake.awareness_cert_trainees or 0)),
        internal_audit_cert_trainees=max(0, int(intake.internal_audit_cert_trainees or 0)),
        requested_standards=[_nfc(s) for s in intake.requested_standards if _nfc(s)],
        include_iaf_mark=bool(intake.include_iaf_mark),
        include_layout_consulting=bool(intake.include_layout_consulting),
        layout_facility_count=max(1, int(intake.layout_facility_count or 1)),
        sales_rep=intake.sales_rep,
    )


def run_classifier_agent(profile: NormalizedCustomerProfile) -> IndustryAnalysis:
    return classify_industry_group(profile)


def _extract_hs_codes_from_hits(hs_matches: list[dict[str, Any]], max_codes: int = 6) -> list[str]:
    out: list[str] = []
    for hit in hs_matches:
        for tok in str(hit.get("hs_code") or "").split(","):
            code = tok.strip()
            if code and code not in out:
                out.append(code)
            if len(out) >= max_codes:
                return out
    return out


def _match_vsic_iaf(low_scope: str, primary_hs: list[str]) -> tuple[list[str], list[str], list[str], list[str]]:
    vsic: list[str] = []
    iaf_ea: list[str] = []
    iso22003: list[str] = []
    hs_list = list(primary_hs)
    for kws, v_code, ea_code, f_cat, fallback_hs in _VSIC_IAF_MAP:
        if any(kw in low_scope for kw in kws):
            if v_code not in vsic:
                vsic.append(v_code)
            if ea_code not in iaf_ea:
                iaf_ea.append(ea_code)
            if f_cat and f_cat not in iso22003:
                iso22003.append(f_cat)
            if not hs_list:
                hs_list.extend(x.strip() for x in fallback_hs.split(",") if x.strip())
    return vsic or ["25 / 46"], iaf_ea or ["IAF 17 / 29"], iso22003, hs_list or ["Theo mô tả thực tế"]


def run_product_code_agent(
    db: DualDatabaseAdapter,
    business_scope: str,
    *,
    router: Any = None,
) -> ProductCodeScanResult:
    """Scan HS codes via sales_hs_catalog_fts + map VSIC/IAF EA/ISO 22003 deterministically."""
    clean_scope = _nfc(business_scope)
    hs_matches: list[dict[str, Any]] = []
    try:
        hs_matches = search_hs_catalog(db, clean_scope, top_k=5)
    except Exception as exc:
        logger.debug("HS FTS5 lookup skipped: %s", exc)

    primary_hs = _extract_hs_codes_from_hits(hs_matches, max_codes=6)
    vsic, iaf_ea, iso22003, final_hs = _match_vsic_iaf(clean_scope.lower(), primary_hs)
    note = (
        f"Đã đối chiếu {len(hs_matches)} trích đoạn từ danh mục HS FTS5 cục bộ."
        if hs_matches
        else "Chưa có dữ liệu HS FTS5 khớp trực tiếp; dùng ánh xạ dự phòng VSIC/IAF."
    )
    return ProductCodeScanResult(
        business_scope=clean_scope,
        primary_hs_codes=final_hs[:6],
        primary_vsic_codes=vsic,
        primary_iaf_ea_codes=iaf_ea,
        iso22003_categories=iso22003,
        hs_matches=hs_matches[:5],
        confidence_note_vi=note,
    )
