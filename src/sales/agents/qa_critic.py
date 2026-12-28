"""Sales Agent 8: QA Critic verifying 7 deterministic business invariants (<= 3 repair rounds) + trace logging."""

from __future__ import annotations

import logging
import time
import unicodedata
from typing import Any, Callable

from src.core.user_auth import AuthPrincipal
from src.sales.exchange_rate import convert_vnd_to_usd, format_currency_amount
from src.sales.exporters.tcvn6909 import find_internal_leaks, sanitize_client_facing_text
from src.sales.pricing_calculator import DEFAULT_LAYOUT_FEE_PER_SITE_VND
from src.sales.schemas import (
    IndustryAnalysis,
    MethodologyRoadmap,
    NormalizedCustomerProfile,
    ProductCodeScanResult,
    QACriticResult,
    QuotationLineItem,
    QuotationOptionTotals,
    QuotationProposal,
    SessionPricingConfig,
    SlideDeckProposal,
)

logger = logging.getLogger("iso_agent.sales_qa_critic")


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text or "")


def _is_nfc(text: str) -> bool:
    return text == unicodedata.normalize("NFC", text or "")


_NON_BILLABLE_CATEGORIES = frozenset({"DISCOUNT", "SUMMARY", "TAX", "TOTAL"})
_NON_BILLABLE_KEYS = frozenset({"discount", "subtotal_after_discount", "vat", "grand_total"})


def _is_billable_item(it: QuotationLineItem) -> bool:
    return (it.category or "").upper() not in _NON_BILLABLE_CATEGORIES and (it.service_key or "") not in _NON_BILLABLE_KEYS


def _round_100k(val: float) -> int:
    return int(round(val / 100000.0) * 100000)


def _normalize_vat_rate(vat_rate: float) -> float:
    raw = max(0.0, float(vat_rate or 0.0))
    return (raw / 100.0) if raw > 1.0 else raw


def _recompute_option_totals(
    items: list[QuotationLineItem],
    totals: QuotationOptionTotals,
    vat_rate: float,
    include_vat: bool,
    rate_sell: float,
    currency_mode: str = "VND",
) -> None:
    if not items:
        return
    disp_mode = currency_mode if currency_mode in ("VND", "USD", "BOTH") else "VND"
    subtotal = sum(int(it.line_total or 0) for it in items if _is_billable_item(it))
    combo_pct = max(0.0, float(totals.combo_discount_percent or 0.0))
    extra_pct = max(0.0, float(totals.discount_pct or 0.0))
    effective_pct = min(50.0, combo_pct + extra_pct)
    disc_amt = _round_100k(subtotal * (effective_pct / 100.0)) if effective_pct > 0 else 0
    combo_disc_amt = _round_100k(subtotal * (min(50.0, combo_pct) / 100.0)) if combo_pct > 0 else 0
    extra_disc_amt = max(0, disc_amt - combo_disc_amt)

    before_vat = max(0, subtotal - disc_amt)
    eff_vat = _normalize_vat_rate(vat_rate)
    vat_amt = int(round(before_vat * eff_vat)) if (include_vat and eff_vat > 0) else 0
    grand = before_vat + vat_amt

    totals.subtotal_vnd = subtotal
    totals.combo_discount_vnd = combo_disc_amt
    totals.extra_discount_vnd = extra_disc_amt
    totals.discount_amount_vnd = disc_amt
    totals.total_before_vat_vnd = before_vat
    totals.vat_amount_vnd = vat_amt
    totals.grand_total_vnd = grand
    totals.grand_total_usd = convert_vnd_to_usd(grand, rate_sell)
    totals.formatted_grand_total = format_currency_amount(grand, currency_mode=disp_mode, vnd_per_usd=rate_sell)  # type: ignore[arg-type]

    for it in items:
        if it.service_key == "discount":
            it.line_total = -disc_amt
            it.amount_display = f"-{format_currency_amount(disc_amt, currency_mode=disp_mode, vnd_per_usd=rate_sell)}"  # type: ignore[arg-type]
        elif it.service_key == "subtotal_after_discount":
            it.line_total = before_vat
            it.amount_display = format_currency_amount(before_vat, currency_mode=disp_mode, vnd_per_usd=rate_sell)  # type: ignore[arg-type]
        elif it.service_key == "vat":
            it.line_total = vat_amt
            it.amount_display = format_currency_amount(vat_amt, currency_mode=disp_mode, vnd_per_usd=rate_sell)  # type: ignore[arg-type]
        elif it.service_key == "grand_total":
            it.line_total = grand
            it.amount_display = format_currency_amount(grand, currency_mode=disp_mode, vnd_per_usd=rate_sell)  # type: ignore[arg-type]


def _repair_pricing_invariants(
    profile: NormalizedCustomerProfile,
    quotation: QuotationProposal,
    principal: AuthPrincipal,
    pricing_cfg: SessionPricingConfig | None,
    repairs: list[str],
    issues: list[str],
) -> None:
    acts = set(str(a).upper() for a in (getattr(quotation, "enabled_activities", None) or ["TRAINING", "CONSULTING", "CERTIFICATION"]))
    has_cert = "CERTIFICATION" in acts
    has_training = "TRAINING" in acts
    iaf_on = (
        (
            pricing_cfg.include_iaf_mark
            if (pricing_cfg is not None and pricing_cfg.include_iaf_mark is not None)
            else profile.include_iaf_mark
        )
        if has_cert
        else False
    )
    layout_on = (
        pricing_cfg.include_layout_consulting
        if (pricing_cfg is not None and pricing_cfg.include_layout_consulting is not None)
        else profile.include_layout_consulting
    )
    layout_fac = max(
        1,
        int(
            (
                pricing_cfg.layout_facility_count
                if (pricing_cfg is not None and pricing_cfg.layout_facility_count is not None)
                else profile.layout_facility_count
            )
            or 1
        ),
    )
    vat_rate = _normalize_vat_rate(
        float(pricing_cfg.vat_rate if pricing_cfg is not None else (quotation.vat_rate_percent / 100.0))
    )
    include_vat = bool(pricing_cfg.include_vat) if pricing_cfg is not None else True
    rate_sell = float(quotation.exchange_rate_sell or 25940.0)
    disp_mode = str(quotation.currency_mode or "VND")

    # INV-3: IAF mark must be 0 VND when disabled
    for label, items, totals in (
        ("PA1", quotation.option_1_items, quotation.option_1_totals),
        ("PA2", quotation.option_2_items, quotation.option_2_totals),
    ):
        changed = False
        if not iaf_on:
            for item in items:
                if item.service_key in ("iaf_mark", "iaf_accreditation_fee") and item.line_total != 0:
                    item.line_total = 0
                    item.quantity = 0
                    item.amount_display = f"Không chọn ({format_currency_amount(0, currency_mode=disp_mode, vnd_per_usd=rate_sell)})"  # type: ignore[arg-type]
                    changed = True
                    repairs.append(f"Đã đặt lại phí dấu IAF ({label}) = 0 VND theo lựa chọn khách hàng.")
            if totals.iaf_mark_vnd != 0:
                totals.iaf_mark_vnd = 0
                changed = True

        # INV-4: Layout fee consistency (tôn trọng đơn giá ghi đè từ Copilot nếu có)
        if layout_on and items:
            layout_unit = int(
                (pricing_cfg.custom_unit_price_overrides.get("layout_consulting") if pricing_cfg is not None else None)
                if (pricing_cfg is not None and "layout_consulting" in pricing_cfg.custom_unit_price_overrides)
                else DEFAULT_LAYOUT_FEE_PER_SITE_VND
            )
            expected_layout = layout_fac * layout_unit
            layout_items = [it for it in items if it.service_key == "layout_consulting"]
            if not layout_items:
                issues.append(f"INV-4 ({label}): Đã bật Tư vấn Layout nhưng thiếu hạng mục `layout_consulting`.")
            else:
                for item in layout_items:
                    if item.line_total != expected_layout:
                        item.line_total = expected_layout
                        item.quantity = layout_fac
                        item.amount_display = format_currency_amount(expected_layout, currency_mode=disp_mode, vnd_per_usd=rate_sell)  # type: ignore[arg-type]
                        totals.layout_consulting_vnd = expected_layout
                        changed = True
                        repairs.append(f"Đã hiệu chỉnh phí Layout ({label}) = {expected_layout:,} VND.")
        if changed:
            _recompute_option_totals(items, totals, vat_rate, include_vat, rate_sell, currency_mode=disp_mode)

    # INV-5: Trainee certificate allowance & RBAC discount cap
    aw_cnt = int(
        (
            pricing_cfg.awareness_cert_trainees
            if (pricing_cfg is not None and pricing_cfg.awareness_cert_trainees is not None)
            else profile.awareness_cert_trainees
        )
        or 0
    )
    ia_cnt = int(
        (
            pricing_cfg.internal_audit_cert_trainees
            if (pricing_cfg is not None and pricing_cfg.internal_audit_cert_trainees is not None)
            else profile.internal_audit_cert_trainees
        )
        or 0
    )
    if has_training and aw_cnt <= 10 and quotation.option_1_totals.awareness_cert_trainee_fee_vnd > 0:
        issues.append("INV-5: Số học viên Nhận thức <= 10 (miễn phí định mức) nhưng phụ phí chứng chỉ > 0.")
    if has_training and ia_cnt <= 5 and quotation.option_1_totals.internal_audit_cert_trainee_fee_vnd > 0:
        issues.append("INV-5: Số học viên ĐGNB <= 5 (miễn phí định mức) nhưng phụ phí chứng chỉ > 0.")

    over_cap = (not principal.is_admin) and quotation.option_1_totals.discount_pct > principal.permissions.max_discount_pct + 1e-6
    if over_cap and not quotation.discount_policy.get("requires_admin_approval"):
        quotation.discount_policy["requires_admin_approval"] = True
        quotation.discount_policy["lifecycle_status"] = "PENDING_DISCOUNT_APPROVAL"
        repairs.append("Đã gắn cờ PENDING_DISCOUNT_APPROVAL do vượt trần chiết khấu RBAC.")

    # INV-6: Discount / VAT / Totals math integrity
    for label, items, tot in (
        ("PA1", quotation.option_1_items, quotation.option_1_totals),
        ("PA2", quotation.option_2_items, quotation.option_2_totals),
    ):
        billable_items = [it for it in items if _is_billable_item(it)]
        if not billable_items:
            continue
        items_sum = sum(int(it.line_total or 0) for it in billable_items)
        if abs(tot.subtotal_vnd - items_sum) > 1:
            issues.append(f"INV-6 ({label}): Tổng dòng hàng {items_sum} != subtotal_vnd {tot.subtotal_vnd}.")
        expected_before_vat = max(0, tot.subtotal_vnd - tot.discount_amount_vnd)
        if abs(tot.total_before_vat_vnd - expected_before_vat) > 1:
            issues.append(
                f"INV-6 ({label}): Sai lệch sau chiết khấu {tot.total_before_vat_vnd} != {expected_before_vat}."
            )
        expected_grand = tot.total_before_vat_vnd + tot.vat_amount_vnd
        if abs(tot.grand_total_vnd - expected_grand) > 1:
            issues.append(
                f"INV-6 ({label}): Sai lệch tổng cộng {tot.grand_total_vnd} != {expected_grand}."
            )


def _repair_nfc_and_completeness(
    profile: NormalizedCustomerProfile,
    deck: SlideDeckProposal,
    roadmap: MethodologyRoadmap | None,
    repairs: list[str],
    issues: list[str],
) -> None:
    if not _is_nfc(profile.company_name):
        profile.company_name = _nfc(profile.company_name)
        repairs.append("Đã chuẩn hóa NFC cho tên doanh nghiệp.")
    if not _is_nfc(profile.business_scope):
        profile.business_scope = _nfc(profile.business_scope)
        repairs.append("Đã chuẩn hóa NFC cho phạm vi kinh doanh.")

    if not _is_nfc(deck.deck_title):
        deck.deck_title = _nfc(deck.deck_title)
        repairs.append("Đã chuẩn hóa NFC cho tiêu đề bộ slide.")
    if not _is_nfc(deck.deck_subtitle):
        deck.deck_subtitle = _nfc(deck.deck_subtitle)
    for sl in deck.slides:
        if not _is_nfc(sl.title):
            sl.title = _nfc(sl.title)
            repairs.append(f"Đã chuẩn hóa NFC cho slide {sl.index}.")
        if not _is_nfc(sl.subtitle):
            sl.subtitle = _nfc(sl.subtitle)
        if not _is_nfc(sl.callout):
            sl.callout = _nfc(sl.callout)
        if not _is_nfc(sl.speaker_notes):
            sl.speaker_notes = _nfc(sl.speaker_notes)
        sl.bullets = [_nfc(b) for b in sl.bullets]

    if len(deck.slides) < 10:
        issues.append(f"INV-7: Bộ slide chỉ có {len(deck.slides)} trang (tối thiểu 10–12 trang).")
    elif len(deck.slides) == 12:
        slide_ids = [s.slide_id for s in deck.slides if s.slide_id]
        if len(slide_ids) == 12 and len(set(slide_ids)) != 12:
            issues.append("INV-7: Phát hiện `slide_id` trùng lặp trong bộ 12 slides.")

    if roadmap is not None:
        if not _is_nfc(roadmap.executive_summary):
            roadmap.executive_summary = _nfc(roadmap.executive_summary)
            repairs.append("Đã chuẩn hóa NFC cho tóm tắt điều hành lộ trình.")
        if not _is_nfc(roadmap.summary_vi):
            roadmap.summary_vi = _nfc(roadmap.summary_vi)
        roadmap.tailored_objectives = [_nfc(o) for o in roadmap.tailored_objectives]
        roadmap.expected_documents_list = [_nfc(d) for d in roadmap.expected_documents_list]
        roadmap.legal_and_testing_notes = [_nfc(n) for n in roadmap.legal_and_testing_notes]

        # Cổng vệ sinh tài liệu gửi khách hàng: gỡ toàn bộ dấu vết RAG / kb_* / SK-* / mã nhóm nội bộ
        leaks_found = 0
        def _clean_field(val: str) -> str:
            nonlocal leaks_found
            if find_internal_leaks(val):
                leaks_found += 1
                return sanitize_client_facing_text(val)
            return val

        roadmap.executive_summary = _clean_field(roadmap.executive_summary)
        roadmap.tailored_objectives = [x for x in (_clean_field(o) for o in roadmap.tailored_objectives) if x]
        roadmap.methodology_highlights = [x for x in (_clean_field(h) for h in roadmap.methodology_highlights) if x]
        roadmap.expected_documents_list = [x for x in (_clean_field(d) for d in roadmap.expected_documents_list) if x]
        roadmap.legal_and_testing_notes = [x for x in (_clean_field(n) for n in roadmap.legal_and_testing_notes) if x]
        for sec in roadmap.custom_sections:
            sec.title = _clean_field(sec.title)
            sec.content_md = _clean_field(sec.content_md)
        if leaks_found > 0:
            repairs.append(f"Đã lọc sạch {leaks_found} cụm dấu vết nội bộ khỏi Phương pháp luận gửi khách.")

        if len(roadmap.stages) < 5:
            issues.append(f"INV-7: Lộ trình PDCA thiếu giai đoạn ({len(roadmap.stages)} < 5).")
        rm_acts = set(str(a).upper() for a in (getattr(roadmap, "enabled_activities", None) or ["TRAINING", "CONSULTING", "CERTIFICATION"]))
        min_ms = 6 if ("CERTIFICATION" not in rm_acts or not (rm_acts & {"TRAINING", "CONSULTING"})) else 10
        if len(roadmap.milestones) < min_ms:
            issues.append(f"INV-7: Lộ trình thiếu mốc kiểm soát ({len(roadmap.milestones)} < {min_ms}).")

    # Lọc sạch slide deck gửi khách hàng
    deck_leaks = 0
    for sl in deck.slides:
        if find_internal_leaks(sl.callout):
            sl.callout = sanitize_client_facing_text(sl.callout)
            deck_leaks += 1
        new_bullets = []
        for b in sl.bullets:
            if find_internal_leaks(b):
                deck_leaks += 1
                cb = sanitize_client_facing_text(b)
                if cb:
                    new_bullets.append(cb)
            else:
                new_bullets.append(b)
        sl.bullets = new_bullets
    if deck_leaks > 0:
        repairs.append(f"Đã lọc sạch {deck_leaks} cụm dấu vết nội bộ khỏi bộ Slide gửi khách.")


def _check_once(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    quotation: QuotationProposal,
    deck: SlideDeckProposal,
    principal: AuthPrincipal,
    *,
    roadmap: MethodologyRoadmap | None = None,
    pricing_cfg: SessionPricingConfig | None = None,
    product_codes: ProductCodeScanResult | None = None,
    rebuild_callback: Callable[[], None] | None = None,
) -> tuple[list[str], list[str]]:
    issues: list[str] = []
    repairs: list[str] = []

    # INV-1: Food/Agri testing & farming area scale consistency
    if analysis.primary_group_key in ("thuc_pham", "nong_nghiep"):
        if not analysis.requires_product_testing:
            analysis.requires_product_testing = True
            if not analysis.testing_alert_vi:
                analysis.testing_alert_vi = (
                    "BẮT BUỘC: Ngành Thực phẩm / Nông nghiệp phải thử nghiệm mẫu tại phòng lab đạt chuẩn ISO/IEC 17025 (bên thứ 3)."
                )
            repairs.append("Đã bật bắt buộc cảnh báo thử nghiệm ISO/IEC 17025 cho ngành Thực phẩm/Nông nghiệp.")
        if roadmap is not None:
            notes_joined = " ".join(roadmap.legal_and_testing_notes).lower()
            if "17025" not in notes_joined and "thử nghiệm" not in notes_joined:
                roadmap.legal_and_testing_notes.append(
                    _nfc(
                        "BẮT BUỘC: Doanh nghiệp Thực phẩm/Nông sản cần gửi mẫu thử nghiệm độc lập tại phòng thí nghiệm đạt ISO/IEC 17025 (bên thứ 3)."
                    )
                )
                repairs.append("Đã bổ sung cảnh báo thử nghiệm ISO/IEC 17025 vào lộ trình.")
    elif product_codes is not None and product_codes.iso22003_categories:
        # Non-food primary group must never leak spurious ISO 22003 categories unless an explicit food standard was selected
        from src.sales.agents.intake_and_classifier import is_food_chain_domain

        all_stds = (roadmap.selected_standards if roadmap is not None else []) + analysis.recommended_standards
        if not is_food_chain_domain(profile.business_scope, all_stds):
            product_codes.iso22003_categories = []
            for item in product_codes.items:
                item.food_chain_category = ""
            repairs.append("INV-1: Đã gỡ phân nhóm chuỗi thực phẩm ISO 22003 khỏi phạm vi phi thực phẩm.")

    stds_text = " ".join(
        (roadmap.selected_standards if roadmap is not None else []) + analysis.recommended_standards
    ).lower()
    is_area_std = any(k in stds_text for k in ("vietgap", "11401", "11041", "globalg.a.p", "globalgap", "hữu cơ"))
    if (profile.farming_area_ha and profile.farming_area_ha > 0) and is_area_std and analysis.scale.scale_basis != "FARMING_AREA_HA":
        issues.append("INV-1: Hồ sơ có diện tích vùng trồng (Ha) nhưng phân hạng chưa dùng FARMING_AREA_HA.")

    # INV-2: Site count consistency >= 1
    expected_sites = (
        max(1, int(pricing_cfg.audit_sites_count_override))
        if (pricing_cfg is not None and pricing_cfg.audit_sites_count_override is not None)
        else max(1, len(profile.audit_sites) or 1)
    )
    if profile.audit_sites_count < 1 or (
        pricing_cfg is None and profile.audit_sites and profile.audit_sites_count != len(profile.audit_sites)
    ):
        profile.audit_sites_count = expected_sites
        repairs.append("Đã đồng bộ số lượng địa điểm đánh giá multi-site.")
        if rebuild_callback is not None:
            rebuild_callback()

    # INV-4 (roadmap doc check)
    layout_on = (
        pricing_cfg.include_layout_consulting
        if (pricing_cfg is not None and pricing_cfg.include_layout_consulting is not None)
        else profile.include_layout_consulting
    )
    if layout_on and roadmap is not None:
        docs_joined = " ".join(roadmap.expected_documents_list).lower()
        if "layout" not in docs_joined and "mặt bằng" not in docs_joined:
            roadmap.expected_documents_list.insert(
                0,
                _nfc(
                    "Bản vẽ Sơ đồ mặt bằng tổng thể (Layout) Xưởng sản xuất & Kho bãi theo nguyên tắc một chiều (5.000.000 VND/cơ sở)."
                ),
            )
            repairs.append("Đã bổ sung Hồ sơ Tư vấn bố trí Layout vào danh mục tài liệu dự kiến.")

    # INV-3, INV-4 (pricing), INV-5, INV-6
    _repair_pricing_invariants(profile, quotation, principal, pricing_cfg, repairs, issues)

    # INV-7: NFC & 12-slide/roadmap completeness
    _repair_nfc_and_completeness(profile, deck, roadmap, repairs, issues)

    return issues, repairs


def run_sales_qa_critic(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    quotation: QuotationProposal,
    deck: SlideDeckProposal,
    *,
    principal: AuthPrincipal,
    max_rounds: int = 3,
    max_critic_retries: int | None = None,
    roadmap: MethodologyRoadmap | None = None,
    pricing_cfg: SessionPricingConfig | None = None,
    product_codes: ProductCodeScanResult | None = None,
    rebuild_callback: Callable[[], None] | None = None,
    repo: Any = None,
    session_id: str = "",
) -> QACriticResult:
    """Run 7-invariant deterministic QA Critic with bounded repair/retry loop (max 3 rounds) & optional trace logging."""
    t0 = time.perf_counter()
    rounds_limit = max(1, int(max_critic_retries if max_critic_retries is not None else max_rounds))
    all_repairs: list[str] = []
    last_issues: list[str] = []
    attempts = 0

    for attempt in range(1, rounds_limit + 1):
        attempts = attempt
        issues, repairs = _check_once(
            profile,
            analysis,
            quotation,
            deck,
            principal,
            roadmap=roadmap,
            pricing_cfg=pricing_cfg,
            product_codes=product_codes,
            rebuild_callback=rebuild_callback,
        )
        all_repairs.extend(repairs)
        last_issues = issues
        if not issues and not repairs:
            break
        if not repairs and issues:
            break

    result = QACriticResult(
        passed=len(last_issues) == 0,
        attempts=attempts,
        checked_invariants=7,
        issues=last_issues,
        repairs_applied=all_repairs,
    )

    if repo is not None and session_id:
        try:
            elapsed = round((time.perf_counter() - t0) * 1000.0, 2)
            repo.record_trace(
                principal,
                session_id=session_id,
                workflow_name="qa_critic_loop",
                node_name="run_sales_qa_critic",
                status="ok" if result.passed else "warning",
                provider="deterministic_critic",
                model="isocert-qa-critic-v1",
                latency_ms=elapsed,
                input_summary=f"session={session_id} | company={profile.company_name}",
                output_summary=(
                    f"passed={result.passed} | attempts={result.attempts}/{rounds_limit} | "
                    f"issues={len(result.issues)} | repairs={len(result.repairs_applied)}"
                ),
                metadata=result.model_dump(),
            )
        except Exception as exc:
            logger.debug("Skip QA critic trace persistence: %s", exc)

    return result
