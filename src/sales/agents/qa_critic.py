"""Sales Agent 8: QA Critic verifying 7 business invariants (<= 3 repair rounds)."""

from __future__ import annotations

import unicodedata

from src.core.user_auth import AuthPrincipal
from src.sales.pricing_calculator import DEFAULT_LAYOUT_FEE_PER_SITE_VND
from src.sales.schemas import (
    IndustryAnalysis,
    NormalizedCustomerProfile,
    QACriticResult,
    QuotationProposal,
    SlideDeckProposal,
)


def _is_nfc(text: str) -> bool:
    return text == unicodedata.normalize("NFC", text or "")


def _repair_pricing_invariants(
    profile: NormalizedCustomerProfile,
    quotation: QuotationProposal,
    principal: AuthPrincipal,
    repairs: list[str],
) -> None:
    if not profile.include_iaf_mark:
        for item in quotation.option_1_items:
            if item.service_key == "iaf_mark" and item.line_total != 0:
                item.line_total = 0
                item.quantity = 0
                repairs.append("Đã đặt lại phí dấu IAF = 0 VND theo lựa chọn khách hàng.")
    if profile.include_layout_consulting:
        expected = max(1, profile.layout_facility_count) * DEFAULT_LAYOUT_FEE_PER_SITE_VND
        for item in quotation.option_1_items:
            if item.service_key == "layout_consulting" and item.line_total != expected:
                item.line_total = expected
                repairs.append(f"Đã hiệu chỉnh phí Layout = {expected:,} VND.")
    over_cap = (not principal.is_admin) and quotation.option_1_totals.discount_pct > principal.permissions.max_discount_pct + 1e-6
    if over_cap and not quotation.discount_policy.get("requires_admin_approval"):
        quotation.discount_policy["requires_admin_approval"] = True
        quotation.discount_policy["lifecycle_status"] = "PENDING_DISCOUNT_APPROVAL"
        repairs.append("Đã gắn cờ PENDING_DISCOUNT_APPROVAL do vượt trần chiết khấu RBAC.")


def _repair_deck_nfc(deck: SlideDeckProposal, repairs: list[str]) -> None:
    if not _is_nfc(deck.deck_title):
        deck.deck_title = unicodedata.normalize("NFC", deck.deck_title)
        repairs.append("Đã chuẩn hóa NFC cho tiêu đề bộ slide.")
    for sl in deck.slides:
        if not _is_nfc(sl.title):
            sl.title = unicodedata.normalize("NFC", sl.title)
            repairs.append(f"Đã chuẩn hóa NFC cho slide {sl.index}.")


def _check_once(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    quotation: QuotationProposal,
    deck: SlideDeckProposal,
    principal: AuthPrincipal,
) -> tuple[list[str], list[str]]:
    issues: list[str] = []
    repairs: list[str] = []
    if profile.farming_area_ha and profile.farming_area_ha > 0 and analysis.scale.scale_basis != "FARMING_AREA_HA":
        issues.append("INV-1: Hồ sơ có diện tích vùng trồng (Ha) nhưng phân hạng chưa dùng FARMING_AREA_HA.")
    if profile.audit_sites_count != max(1, len(profile.audit_sites)):
        profile.audit_sites_count = max(1, len(profile.audit_sites))
        repairs.append("Đã đồng bộ số lượng địa điểm đánh giá multi-site.")
    if analysis.primary_group_key in ("thuc_pham", "nong_nghiep") and not analysis.requires_product_testing:
        analysis.requires_product_testing = True
        repairs.append("Đã bật bắt buộc cảnh báo thử nghiệm ISO/IEC 17025 cho ngành Thực phẩm/Nông nghiệp.")
    _repair_pricing_invariants(profile, quotation, principal, repairs)
    _repair_deck_nfc(deck, repairs)
    return issues, repairs


def run_sales_qa_critic(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    quotation: QuotationProposal,
    deck: SlideDeckProposal,
    *,
    principal: AuthPrincipal,
    max_rounds: int = 3,
) -> QACriticResult:
    all_repairs: list[str] = []
    last_issues: list[str] = []
    attempts = 0
    for _ in range(max(1, max_rounds)):
        attempts += 1
        issues, repairs = _check_once(profile, analysis, quotation, deck, principal)
        all_repairs.extend(repairs)
        last_issues = issues
        if not issues and not repairs:
            break
    return QACriticResult(
        passed=len(last_issues) == 0,
        attempts=attempts,
        checked_invariants=7,
        issues=last_issues,
        repairs_applied=all_repairs,
    )
