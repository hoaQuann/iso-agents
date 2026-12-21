"""Sales Agents 4–7: Roadmap, Quotation, Slide Deck (10 slides), and Copilot (with memory extraction)."""

from __future__ import annotations

import logging
import unicodedata
from typing import Any

from src.core.guardrails_pii import check_user_input_guardrails
from src.core.user_auth import AuthPrincipal
from src.sales.exchange_rate import ExchangeRateInfo
from src.sales.pricing_calculator import calculate_quotation
from src.sales.repository import SalesRepository
from src.sales.schemas import (
    IndustryAnalysis,
    MethodologyRoadmap,
    MethodologyStage,
    NormalizedCustomerProfile,
    QuotationProposal,
    SessionPricingConfig,
    SlideDeckProposal,
    SlideItem,
)

logger = logging.getLogger("iso_agent.sales_proposal")


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or "").strip())


def run_roadmap_agent(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
) -> MethodologyRoadmap:
    """Build a 5-stage PDCA methodology roadmap + milestones M1–M10."""
    tier = analysis.scale.scale_tier.value
    weeks_map = {"SMALL": 10, "SMALL_TO_MEDIUM": 12, "MEDIUM_TO_LARGE": 16, "LARGE": 20}
    total_w = weeks_map.get(tier, 12)
    stages = [
        MethodologyStage(stage_code="P1", title_vi="Khảo sát hiện trạng & Phân tích khoảng cách (Gap Analysis)", duration_weeks=2, deliverables=["Báo cáo khảo sát hiện trạng", "Kế hoạch dự án & Thành lập Ban ISO"]),
        MethodologyStage(stage_code="P2", title_vi="Đào tạo nhận thức & Xây dựng hệ thống tài liệu", duration_weeks=max(2, total_w // 4), deliverables=["Hồ sơ đào tạo nhận thức", "Sổ tay, Quy trình & Biểu mẫu vận hành"]),
        MethodologyStage(stage_code="D1", title_vi="Áp dụng thực tế & Thu thập hồ sơ minh chứng", duration_weeks=max(2, total_w // 3), deliverables=["Nhật ký vận hành thực tế", "Kết quả thử nghiệm ISO/IEC 17025 (nếu có)"]),
        MethodologyStage(stage_code="C1", title_vi="Đào tạo đánh giá nội bộ & Xem xét của lãnh đạo", duration_weeks=2, deliverables=["Báo cáo đánh giá nội bộ & NCR", "Biên bản xem xét lãnh đạo"]),
        MethodologyStage(stage_code="A1", title_vi="Khắc phục, Đánh giá chứng nhận & Cấp chứng chỉ", duration_weeks=2, deliverables=["Báo cáo đóng hành động khắc phục", "Giấy chứng nhận chính thức"]),
    ]
    milestones = [
        {"code": f"M{i}", "label": lbl, "status": "PENDING"}
        for i, lbl in enumerate(
            [
                "Tiếp nhận & chốt phạm vi",
                "Ký hợp đồng & Kick-off",
                "Khảo sát Gap Analysis",
                "Đào tạo nhận thức chung",
                "Hoàn thiện bộ tài liệu ISO",
                "Triển khai áp dụng thực tế",
                "Đào tạo đánh giá nội bộ",
                "Đánh giá nội bộ & xem xét LĐ",
                "Đánh giá chứng nhận Stage 1 & 2",
                "Cấp chứng chỉ & Bàn giao",
            ],
            start=1,
        )
    ]
    return MethodologyRoadmap(
        total_weeks=total_w,
        stages=stages,
        milestones=milestones,
        summary_vi=f"Lộ trình PDCA 5 giai đoạn ({total_w} tuần) cho {profile.company_name} ({analysis.scale.scale_label_vi}).",
    )


def run_quotation_agent(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    pricing_cfg: SessionPricingConfig,
    *,
    principal: AuthPrincipal,
    exchange_rate: ExchangeRateInfo,
) -> QuotationProposal:
    return calculate_quotation(
        profile,
        analysis,
        pricing_cfg,
        principal=principal,
        exchange_rate=exchange_rate,
    )


def run_deck_agent(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    roadmap: MethodologyRoadmap,
    quotation: QuotationProposal,
) -> SlideDeckProposal:
    """Build exactly 10 structured executive presentation slides (Unicode NFC)."""
    stds = ", ".join(analysis.recommended_standards)
    opt1_tot = f"{quotation.option_1_totals.grand_total_vnd:,}".replace(",", ".")
    opt2_tot = f"{quotation.option_2_totals.grand_total_vnd:,}".replace(",", ".")
    slides = [
        SlideItem(index=1, title=f"Đề Xuất Triển Khai {stds}", bullets=[f"Khách hàng: {profile.company_name}", f"Phân hạng: {analysis.scale.scale_label_vi} ({analysis.scale.scale_basis})", f"Chuyên viên phụ trách: {profile.sales_rep.full_name}"]),
        SlideItem(index=2, title="Tổng Quan Doanh Nghiệp & Phạm Vi", bullets=[f"MST: {profile.tax_code or 'Đang cập nhật'}", f"Lĩnh vực: {profile.business_scope[:140]}", f"Số địa điểm đánh giá: {profile.audit_sites_count}"]),
        SlideItem(index=3, title="Phân Nhóm Ngành & Nghĩa Vụ Đặc Thù", bullets=[f"Nhóm ngành: {analysis.primary_group_name_vi}", f"Thử nghiệm ISO/IEC 17025: {'Bắt buộc' if analysis.requires_product_testing else 'Theo yêu cầu sản phẩm'}", *(analysis.notes_vi[:2])]),
        SlideItem(index=4, title="Lợi Ích Chiến Lược Khi Áp Dụng", bullets=["Chuẩn hóa quy trình và kiểm soát rủi ro vận hành", "Đáp ứng điều kiện đấu thầu, xuất khẩu và chuỗi cung ứng", "Giảm chi phí lỗi hỏng và tăng độ tin cậy khách hàng"]),
        SlideItem(index=5, title="Kiến Trúc Hệ Thống Tiêu Chuẩn Đề Xuất", bullets=[f"Tiêu chuẩn: {stds}", f"Gói kết hợp: {analysis.combo_code}", "Tích hợp theo cấu trúc bậc cao HLS/Annex SL"]),
        SlideItem(index=6, title="Phương Pháp Luận PDCA 5 Giai Đoạn", bullets=[f"{s.stage_code}: {s.title_vi} ({s.duration_weeks} tuần)" for s in roadmap.stages]),
        SlideItem(index=7, title="Tiến Độ & Các Mốc Kiểm Soát M1–M10", bullets=[f"Tổng thời gian dự kiến: {roadmap.total_weeks} tuần", "Theo dõi 10 mốc kiểm soát minh bạch", "Báo cáo định kỳ theo từng tuần/giai đoạn"]),
        SlideItem(index=8, title="Dự Toán Chi Phí & So Sánh 2 Phương Án", bullets=[f"Phương án 1 (Chuyên sâu): {opt1_tot} VND (đã gồm VAT)", f"Phương án 2 (Tiêu chuẩn): {opt2_tot} VND (đã gồm VAT)", f"Tỷ giá tham chiếu: {quotation.exchange_rate_sell:,.0f} VND/USD"]),
        SlideItem(index=9, title="Chính Sách Chiết Khấu & Dấu IAF / Layout", bullets=[f"Dấu công nhận IAF: {'Có đăng ký' if profile.include_iaf_mark else 'Không đăng ký (0 VND)'}", f"Tư vấn Layout: {'Có (' + str(profile.layout_facility_count) + ' cơ sở)' if profile.include_layout_consulting else 'Chưa đăng ký'}", f"Chính sách chiết khấu: {'Cần Admin duyệt' if quotation.discount_policy.get('requires_admin_approval') else 'Trong hạn mức'}"]),
        SlideItem(index=10, title="Cam Kết ISOCERT & Bước Tiếp Theo", bullets=["Xác nhận phạm vi & điều khoản thương mại", "Chuyển giao nguyên tử sang quy trình sản xuất hồ sơ HITL #1", f"Liên hệ: {profile.sales_rep.phone} | {profile.sales_rep.email}"]),
    ]
    return SlideDeckProposal(deck_title=_nfc(f"Đề xuất {stds} — {profile.company_name}"), slides=slides)


def run_copilot_agent(
    repo: SalesRepository,
    principal: AuthPrincipal,
    session_data: dict[str, Any],
    user_message: str,
    *,
    router: Any = None,
) -> dict[str, Any]:
    """Handle Sales refinement chat with PII guardrails & memory extraction."""
    gr = check_user_input_guardrails(user_message)
    if not gr.allowed:
        return {"ok": False, "blocked": True, "reply": gr.blocked_reason, "memory_saved": False}

    clean = _nfc(gr.sanitized_text)
    ckey = str(session_data.get("company_key") or "MST-UNKNOWN")
    cname = str(session_data.get("company_name") or ckey)
    saved = False
    if len(clean) >= 20 and any(k in clean.lower() for k in ("ưu tiên", "yêu cầu", "ngân sách", "thời hạn", "gấp", "chiết khấu", "địa điểm")):
        saved = repo.save_sales_memory_fact(principal, client_key=ckey, company_name=cname, fact=clean[:280], source_stage="sales")

    reply = (
        f"Đã ghi nhận yêu cầu cho phiên **{session_data.get('session_id', '')}** ({cname}): {clean}. "
        "Bạn có thể cập nhật lại % chiết khấu, dấu IAF, gói Layout hoặc bấm chuyển giao sang sản xuất hồ sơ HITL #1."
    )
    if router is not None and not getattr(router, "is_dry_run", True):
        try:
            gen = router.generate_text(
                prompt=f"Khách hàng: {cname}\nYêu cầu tinh chỉnh Sales: {clean}\nHãy trả lời ngắn gọn 3 gạch đầu dòng chuẩn TCVN 6909:2001.",
                tier="sales_fast_extraction",
                temperature=0.2,
                max_tokens=400,
            )
            if gen and gen.strip():
                reply = _nfc(gen)
        except Exception as exc:
            logger.warning("Sales copilot LLM fallback deterministic: %s", exc)

    return {
        "ok": True,
        "blocked": False,
        "reply": reply,
        "warnings": gr.warnings,
        "pii_masked_count": gr.pii_masked_count,
        "memory_saved": saved,
    }
