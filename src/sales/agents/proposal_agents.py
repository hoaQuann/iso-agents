"""Sales Agents 4–7: Roadmap, Quotation, Interactive 12-Slide Deck, and Copilot (mutations + memory)."""

from __future__ import annotations

from datetime import datetime
import json
import logging
import re
import unicodedata
from typing import Any

from pydantic import BaseModel, Field

from src.core.guardrails_pii import check_user_input_guardrails
from src.core.user_auth import AuthPrincipal
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.exchange_rate import ExchangeRateInfo, format_vnd
from src.sales.exporters.tcvn6909 import sanitize_client_facing_text
from src.sales.llm_bridge import SalesLLMBridge
from src.sales.pricing_calculator import calculate_quotation, evaluate_discount_policy
from src.sales.prompts_loader import SalesKnowledgeCatalog, get_sales_knowledge_catalog
from src.sales.repository import SalesRepository
from src.sales.schemas import (
    CopilotRefinementDecision,
    CustomMethodologySection,
    DeploymentOption,
    IndustryAnalysis,
    MethodologyRoadmap,
    MethodologyStage,
    NormalizedCustomerProfile,
    ProductCodeScanResult,
    QuotationProposal,
    SalesSessionResult,
    ScaleTier,
    SessionPricingConfig,
    SlideDeckProposal,
    SlideItem,
)

logger = logging.getLogger("iso_agent.sales_proposal")


def _nfc(text: Any) -> str:
    return unicodedata.normalize("NFC", str(text or "").strip())


# SK-20 SAFE: no min_length/max_length/min_items/max_items on list[...]
class LLMRoadmapCustomization(BaseModel):
    executive_summary: str = Field(description="Tóm tắt định hướng triển khai gắn với sản phẩm và quy mô khách hàng")
    tailored_objectives: list[str] = Field(default_factory=list, description="3-4 mục tiêu dự án cụ thể cho doanh nghiệp")
    methodology_highlights: list[str] = Field(default_factory=list, description="3-5 điểm nhấn triển khai phù hợp quy mô doanh nghiệp")
    expected_documents_list: list[str] = Field(default_factory=list, description="6-10 nhóm tài liệu/quy trình dự kiến cần xây dựng")


class LLMDeckEnrichment(BaseModel):
    executive_pitch_bullets: list[str] = Field(default_factory=list, description="3-4 ý chốt giá trị chiến lược cho Ban Lãnh đạo")
    industry_value_bullets: list[str] = Field(default_factory=list, description="3-4 ý đặc thù ngành & tuân thủ pháp lý")
    next_steps_callout: str = Field(default="", description="Thông điệp kêu gọi hành động chốt phương án")
    cover_speaker_note: str = Field(default="", description="Lời thoại mở đầu cho Sales trình bày trang bìa")


KNOWN_STANDARDS_MAP: dict[str, str] = {
    "9001": "ISO 9001:2015",
    "14001": "ISO 14001:2015",
    "45001": "ISO 45001:2018",
    "22000": "ISO 22000:2018",
    "fssc": "FSSC 22000 v6",
    "haccp": "HACCP (TCVN 5603:2023)",
    "gmp": "GMP (Thực hành sản xuất tốt)",
    "27001": "ISO/IEC 27001:2022",
    "27701": "ISO/IEC 27701:2019",
    "20000": "ISO/IEC 20000-1:2018",
    "42001": "ISO/IEC 42001:2023",
    "13485": "ISO 13485:2016",
    "14064": "ISO 14064-1:2018",
    "14067": "ISO 14067:2018",
    "50001": "ISO 50001:2018",
    "17025": "ISO/IEC 17025:2017",
    "16949": "IATF 16949:2016",
    "vietgap": "VietGAP (TCVN 11892-1:2026)",
    "globalgap": "GlobalG.A.P.",
    "11401": "Nông nghiệp Hữu cơ (TCVN 11401 / TCVN 11041)",
    "11041": "Nông nghiệp Hữu cơ (TCVN 11401 / TCVN 11041)",
    "hữu cơ": "Nông nghiệp Hữu cơ (TCVN 11401 / TCVN 11041)",
    "organic": "Nông nghiệp Hữu cơ (TCVN 11401 / TCVN 11041)",
    "ocop": "OCOP (1 – 5 sao)",
    "tccs": "TCCS — Xây dựng Tiêu chuẩn Cơ sở",
    "tiêu chuẩn cơ sở": "TCCS — Xây dựng Tiêu chuẩn Cơ sở",
    "qcvn 16": "Chứng nhận Hợp quy VLXD (QCVN 16:2023/BXD) / Hợp chuẩn (TCVN)",
    "hợp quy": "Chứng nhận & Công bố Hợp quy (CR / QCVN)",
    "hợp chuẩn": "Chứng nhận Hợp chuẩn (TCVN)",
}

SERVICE_KEY_ALIASES: dict[str, str] = {
    "quy trình": "process_building_training",
    "tài liệu": "process_building_training",
    "nhận thức": "awareness_training",
    "đánh giá nội bộ": "internal_audit_training",
    "tập huấn": "internal_audit_training",
    "áp dụng thực tế": "implementation_training",
    "đánh giá chứng nhận": "initial_certification_fee",
    "iaf": "iaf_mark",
    "giám sát": "annual_surveillance_fee",
}


def _default_documents_for_industry(group_key: str, standards: list[str]) -> list[str]:
    docs = [
        "Chính sách, Mục tiêu hệ thống quản lý và Bối cảnh tổ chức / Đánh giá rủi ro & cơ hội",
        "Quy trình Kiểm soát tài liệu, Kiểm soát hồ sơ và Kiểm soát sự không phù hợp – Hành động khắc phục (CAR)",
        "Quy trình Đánh giá nội bộ và Xem xét của Lãnh đạo",
        "Quy trình Quản lý nguồn lực, Tuyển dụng – Đào tạo nhân sự và Đánh giá năng lực",
        "Quy trình Mua hàng, Đánh giá nhà cung cấp và Kiểm soát đầu vào",
        "Quy trình Kinh doanh, Tiếp nhận đơn hàng và Đo lường sự hài lòng khách hàng",
    ]
    if group_key == "thuc_pham":
        docs.extend(
            [
                "Chương trình tiên quyết (PRP / GMP / SSOP): Vệ sinh nhà xưởng, kiểm soát côn trùng, vệ sinh cá nhân, kiểm soát nước sạch",
                "Kế hoạch HACCP / Phân tích mối nguy an toàn thực phẩm, xác định CCP/OPRP và Giám sát điểm kiểm soát tới hạn",
                "Quy trình Truy xuất nguồn gốc, Thu hồi sản phẩm không an toàn và Kế hoạch Kiểm nghiệm định kỳ sản phẩm",
                "Hướng dẫn vận hành sản xuất, chế biến, đóng gói và kiểm soát kho bảo quản thành phẩm",
            ]
        )
    elif group_key == "nong_nghiep":
        docs.extend(
            [
                "Hồ sơ đánh giá vùng trồng / vùng nuôi và Kế hoạch lấy mẫu kiểm nghiệm đất, nước tưới, sản phẩm",
                "Nhật ký đồng ruộng / Nhật ký sản xuất, kiểm soát giống, phân bón và thuốc bảo vệ thực vật (thời gian cách ly)",
                "Quy trình Thu hoạch, sơ chế, đóng gói, vệ sinh dụng cụ và Truy xuất nguồn gốc lô hàng",
            ]
        )
    elif group_key == "cntt":
        docs.extend(
            [
                "Tuyên bố áp dụng (SoA — Statement of Applicability) và Hồ sơ Đánh giá rủi ro An toàn thông tin",
                "Quy trình Kiểm soát truy cập, Phân quyền hệ thống, Mã hóa dữ liệu và Sao lưu – Khôi phục sau thảm họa (DRP/BCP)",
                "Quy trình Quản lý sự cố an toàn thông tin, Bảo mật vòng đời phát triển phần mềm (SDLC) và Quản trị dữ liệu",
            ]
        )
    elif group_key == "yte":
        docs.extend(
            [
                "Hồ sơ Kỹ thuật Thiết bị Y tế (MDF / DHF) và Quy trình Quản lý rủi ro theo ISO 14971",
                "Quy trình Kiểm soát phòng sạch, Kiểm soát nhiễm chéo, Truy xuất lô sản xuất và Cảnh báo sau bán hàng (Vigilance)",
            ]
        )
    else:
        docs.extend(
            [
                "Quy trình Kiểm soát quá trình sản xuất / cung cấp dịch vụ và Kiểm tra chất lượng (IQC / PQC / OQC)",
                "Quy trình Quản lý thiết bị, bảo trì phòng ngừa và Hiệu chuẩn phương tiện đo",
            ]
        )
    if any("14001" in s or "45001" in s for s in standards):
        docs.append("Hồ sơ Nhận diện Khía cạnh môi trường / Mối nguy an toàn lao động (HSE) và Ứng phó tình huống khẩn cấp")
    return docs


def _default_departments(tier: ScaleTier) -> list[str]:
    if tier == ScaleTier.SMALL:
        return [
            "Ban Giám đốc",
            "Ban ISO quy mô nhỏ (kiêm nhiệm)",
            "Khối Văn phòng / Kế toán – Kinh doanh",
            "Xưởng sản xuất / Đóng gói & Kho",
        ]
    if tier == ScaleTier.SMALL_TO_MEDIUM:
        return [
            "Ban Lãnh đạo & Ban ISO",
            "Phòng Nhân sự & Phòng Hành chính",
            "Khối Kinh doanh (Sales & CSKH) & Marketing",
            "Bộ phận Sản xuất, Kho vận & Kế toán",
        ]
    if tier == ScaleTier.MEDIUM_TO_LARGE:
        return [
            "Ban Lãnh đạo & Ban Chỉ đạo ISO",
            "Đội ngũ QA/QC & Giám sát chất lượng sản xuất",
            "Các Phân xưởng / Nhóm sản phẩm & Kho vận",
            "Phòng IT, Phòng Marketing, Bộ phận Pháp chế",
            "Phòng Kế toán – Kiểm toán & Phòng Nhân sự – Hành chính",
        ]
    return [
        "Hội đồng Quản trị Hệ thống cấp Tập đoàn & Ban Lãnh đạo chuyên biệt",
        "Các Công ty thành viên / Chi nhánh sản xuất – kinh doanh",
        "Khối Kiểm soát chất lượng (QA/QC) & Khối HSE trong sản xuất",
        "Khối Công nghệ Thông tin (IT / BigData / Data Warehouse / Phát triển phần mềm)",
        "Khối Kiểm toán nội bộ, Khối Pháp chế và Khối Tài chính – Nhân sự",
    ]


def _build_milestones(
    option: DeploymentOption,
    requires_testing: bool,
    *,
    include_layout: bool = False,
    has_tccs: bool = False,
    has_conformity: bool = False,
    has_ocop: bool = False,
    enabled_activities: list[str] | None = None,
    is_joint_venture: bool = False,
    primary_org_name: str = "",
    partner_org_name: str = "",
) -> list[dict[str, str]]:
    acts = set(str(a).upper() for a in (enabled_activities or ["TRAINING", "CONSULTING", "CERTIFICATION"]))
    has_cert = "CERTIFICATION" in acts
    has_tc = bool(acts & {"TRAINING", "CONSULTING"})
    p_tag = f" [{primary_org_name}]" if (is_joint_venture and primary_org_name) else ""
    j_tag = f" [{partner_org_name}]" if (is_joint_venture and partner_org_name) else ""
    if has_cert and not has_tc:
        cert_raw: list[tuple[str, str, str, str]] = [
            ("C1", f"Tiếp nhận đăng ký, rà soát phạm vi & lập kế hoạch đánh giá{j_tag}", "Giai đoạn I", "Tuần 1"),
            ("C2", f"Đánh giá Giai đoạn 1 (Xem xét tài liệu & mức độ sẵn sàng){j_tag}", "Giai đoạn I", "Tuần 2"),
            ("C3", f"Đánh giá Giai đoạn 2 (Đánh giá tại hiện trường & phỏng vấn){j_tag}", "Giai đoạn II", "Tuần 3–4"),
            ("C4", f"Khắc phục điểm không phù hợp (NC/CAR) & thẩm xét hồ sơ{j_tag}", "Giai đoạn II", "Tuần 4–5"),
            ("C5", f"Quyết định chứng nhận & cấp Giấy chứng nhận (hiệu lực 03 năm){j_tag}", "Giai đoạn III", "Tuần 6"),
            ("C6", f"Đánh giá Giám sát định kỳ Năm 2 & Năm 3 (<= 12 tháng/lần) & Tái chứng nhận{j_tag}", "Giai đoạn IV", "Tháng 12–36"),
        ]
        return [{"code": c, "title": _nfc(t), "label": _nfc(t), "phase": _nfc(ph), "due_week": _nfc(d), "status": "PENDING"} for c, t, ph, d in cert_raw]

    is_pa2 = option == DeploymentOption.OPTION_2_BASIC
    raw: list[tuple[str, str, str, str]] = [
        ("M1", f"Tiếp nhận & chốt phạm vi, khảo sát hiện trạng Gap Analysis{p_tag}", "Giai đoạn I", "Tuần 1–2"),
        (
            "M2",
            ("Thành lập Ban ISO quy mô nhỏ (2–3 nhân sự đầu mối)" if is_pa2 else "Ký hợp đồng, Kick-off & Thành lập Ban ISO chính thức") + p_tag,
            "Giai đoạn I",
            "Tuần 2–3",
        ),
    ]
    if include_layout:
        raw.append(
            (
                "M2B",
                "Khảo sát hiện trường & Thiết kế Sơ đồ mặt bằng Layout Xưởng/Kho đạt chuẩn phân luồng",
                "Giai đoạn I (Mặt bằng)",
                "Tuần 2–4",
            )
        )
    raw.extend(
        [
            ("M3", "Khảo sát chi tiết & Đào tạo nhận thức chung (PA1)", "Giai đoạn I", "Tuần 2–4"),
            ("M4", "Hoàn thiện & Ban hành Bộ tài liệu hệ thống ISO", "Giai đoạn I", "Tuần 3–6"),
        ]
    )
    if requires_testing:
        raw.append(
            (
                "M4B",
                "Doanh nghiệp gửi mẫu thử nghiệm độc lập bên thứ 3 (ISO/IEC 17025) — Bắt buộc Thực phẩm/Nông sản",
                "Giai đoạn II (Bên thứ 3)",
                "Tuần 6–9",
            )
        )
    addon_parts: list[str] = []
    if has_tccs:
        addon_parts.append("Hồ sơ Tiêu chuẩn Cơ sở (TCCS)")
    if has_conformity:
        addon_parts.append("Hồ sơ Chứng nhận & Công bố Hợp quy (QCVN/CR)")
    if has_ocop:
        addon_parts.append("Hồ sơ đánh giá sản phẩm OCOP")
    if addon_parts:
        raw.append(
            (
                "M4C",
                f"Xây dựng & hoàn thiện {', '.join(addon_parts)}",
                "Giai đoạn II (Hồ sơ SP)",
                "Tuần 5–8",
            )
        )
    raw.extend(
        [
            ("M5", "Triển khai áp dụng thực tế & Thu thập hồ sơ minh chứng", "Giai đoạn II", "Tuần 5–9"),
            (
                "M6",
                "Rà soát hồ sơ vận hành sẵn sàng đánh giá chứng nhận"
                if is_pa2
                else "Đào tạo Đánh giá viên nội bộ & Cấp chứng chỉ",
                "Giai đoạn II",
                "Tuần 7–10",
            ),
            ("M7", f"Đánh giá nội bộ, khắc phục NC & Xem xét của Lãnh đạo{p_tag}", "Giai đoạn II", "Tuần 8–10"),
        ]
    )
    if has_cert:
        raw.extend(
            [
                ("M8", f"Đánh giá Chứng nhận Giai đoạn 1 & Giai đoạn 2 (Độc lập){j_tag}", "Giai đoạn III", "Tuần 9–12"),
                ("M9", f"Thẩm xét hồ sơ, Duyệt Demo & Cấp Giấy chứng nhận (hiệu lực 03 năm){j_tag}", "Giai đoạn III", "Tuần 12"),
                ("M10", f"Đánh giá Giám sát định kỳ Năm 2 & Năm 3 (<= 12 tháng/lần) & Tái chứng nhận{j_tag}", "Giai đoạn IV", "Tháng 12–36"),
            ]
        )
    else:
        raw[-1] = ("M7", f"Đánh giá nội bộ, Nghiệm thu bàn giao hệ thống & Sẵn sàng đánh giá chứng nhận bên thứ 3{p_tag}", "Giai đoạn II (Kết thúc)", "Tuần 8–10")
    return [
        {
            "code": code,
            "title": _nfc(title),
            "label": _nfc(title),
            "phase": _nfc(phase),
            "due_week": _nfc(due),
            "status": "PENDING",
        }
        for code, title, phase, due in raw
    ]


def run_roadmap_agent(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    *,
    selected_option: DeploymentOption = DeploymentOption.COMPARE_BOTH,
    selected_standards: list[str] | None = None,
    session_id: str = "",
    rag_hits: list[dict[str, Any]] | None = None,
    pricing_cfg: SessionPricingConfig | None = None,
    llm_bridge: SalesLLMBridge | None = None,
    router: Any = None,
    catalog: SalesKnowledgeCatalog | None = None,
    db: DualDatabaseAdapter | None = None,
) -> MethodologyRoadmap:
    """Build a personalized 5-stage PDCA methodology roadmap + dynamic milestones (Layout/TCCS/QCVN/OCOP) & Copilot overrides."""
    kb = catalog or get_sales_knowledge_catalog()
    today = datetime.now().strftime("%d/%m/%Y")
    year = datetime.now().strftime("%Y")
    sid_slug = re.sub(r"[^A-Z0-9]", "", (session_id or profile.tax_code or "DEMO").upper())[:6] or "DEMO"
    project_code = f"PPL-{year}-{sid_slug}"

    stds = [_nfc(s) for s in (selected_standards or analysis.recommended_standards or ["ISO 9001:2015"]) if _nfc(s)]
    stds_str = " / ".join(stds)

    has_layout = bool(
        (pricing_cfg.include_layout_consulting if (pricing_cfg is not None and pricing_cfg.include_layout_consulting is not None) else profile.include_layout_consulting)
        or any("layout" in s.lower() for s in stds)
    )
    layout_fac = max(
        1,
        int(
            (pricing_cfg.layout_facility_count if (pricing_cfg is not None and pricing_cfg.layout_facility_count is not None) else profile.layout_facility_count)
            or 1
        ),
    )
    tccs_n = max(0, int((pricing_cfg.tccs_product_count if pricing_cfg is not None else profile.tccs_product_count) or 0))
    conf_n = max(0, int((pricing_cfg.conformity_product_groups if pricing_cfg is not None else profile.conformity_product_groups) or 0))
    ocop_n = max(0, int((pricing_cfg.ocop_product_count if pricing_cfg is not None else profile.ocop_product_count) or 0))

    addon_modules_applied: list[str] = []
    if has_layout:
        addon_modules_applied.append(f"LAYOUT_CONSULTING ({layout_fac} cơ sở)")
    if tccs_n > 0:
        addon_modules_applied.append(f"TCCS ({tccs_n} bộ)")
    if conf_n > 0:
        addon_modules_applied.append(f"CONFORMITY_QCVN ({conf_n} nhóm SP)")
    if ocop_n > 0:
        addon_modules_applied.append(f"OCOP ({ocop_n} hồ sơ)")

    tier = analysis.scale.scale_tier
    weeks_map = {"SMALL": 10, "SMALL_TO_MEDIUM": 12, "MEDIUM_TO_LARGE": 16, "LARGE": 20}
    total_w = int(analysis.scale.recommended_duration_weeks or weeks_map.get(tier.value, 12))
    if total_w <= 0:
        total_w = weeks_map.get(tier.value, 12)

    scale_spec = kb.get_scale_spec(tier)
    duration_label = _nfc(scale_spec.get("recommended_duration_weeks") or f"{total_w} tuần")
    ban_iso_desc = _nfc(
        scale_spec.get("ban_iso_recommendation")
        or (analysis.scale.ban_iso_structure.get("summary") if isinstance(analysis.scale.ban_iso_structure, dict) else "")
        or "Ban ISO tinh gọn đại diện các bộ phận chủ chốt"
    )

    p1_deliverables = ["Báo cáo khảo sát hiện trạng", "Kế hoạch dự án & Thành lập Ban ISO"]
    if has_layout:
        p1_deliverables.append(f"Sơ đồ mặt bằng Layout đề xuất ({layout_fac:02d} cơ sở)")
    p2_deliverables = ["Hồ sơ đào tạo nhận thức", "Sổ tay, Quy trình & Biểu mẫu vận hành"]
    if tccs_n > 0:
        p2_deliverables.append(f"Bộ hồ sơ Tiêu chuẩn Cơ sở (TCCS — {tccs_n} sản phẩm)")
    if conf_n > 0:
        p2_deliverables.append(f"Hồ sơ đăng ký & công bố Hợp quy/Hợp chuẩn ({conf_n} nhóm SP)")
    if ocop_n > 0:
        p2_deliverables.append(f"Hồ sơ sản phẩm OCOP ({ocop_n} bộ)")

    stages = [
        MethodologyStage(
            stage_code="P1",
            title_vi="Khảo sát hiện trạng & Phân tích khoảng cách (Gap Analysis)" + (" + Mặt bằng Layout" if has_layout else ""),
            duration_weeks=2,
            deliverables=p1_deliverables,
        ),
        MethodologyStage(
            stage_code="P2",
            title_vi="Đào tạo nhận thức & Xây dựng hệ thống tài liệu",
            duration_weeks=max(2, total_w // 4),
            deliverables=p2_deliverables,
        ),
        MethodologyStage(
            stage_code="D1",
            title_vi="Áp dụng thực tế & Thu thập hồ sơ minh chứng",
            duration_weeks=max(2, total_w // 3),
            deliverables=[
                "Nhật ký vận hành thực tế",
                "Kết quả thử nghiệm ISO/IEC 17025 (nếu thuộc diện bắt buộc)"
                if analysis.requires_product_testing
                else "Hồ sơ kiểm soát quá trình & minh chứng tuân thủ",
            ],
        ),
        MethodologyStage(
            stage_code="C1",
            title_vi="Đào tạo đánh giá nội bộ & Xem xét của lãnh đạo",
            duration_weeks=2,
            deliverables=["Báo cáo đánh giá nội bộ & NCR", "Biên bản xem xét lãnh đạo"],
        ),
        MethodologyStage(
            stage_code="A1",
            title_vi="Khắc phục, Đánh giá chứng nhận & Cấp chứng chỉ",
            duration_weeks=2,
            deliverables=["Báo cáo đóng hành động khắc phục (CAR)", "Giấy chứng nhận chính thức (hiệu lực 03 năm)"],
        ),
    ]
    p_code = _nfc((pricing_cfg.provider_org_code if pricing_cfg is not None else "") or getattr(profile, "provider_org_code", "ISOCERT")).upper() or "ISOCERT"
    p_name = _nfc((pricing_cfg.provider_org_name if pricing_cfg is not None else "") or getattr(profile, "provider_org_name", "") or p_code)
    is_jv = bool((pricing_cfg.is_joint_venture if pricing_cfg is not None else False) or getattr(profile, "is_joint_venture", False))
    j_code = _nfc((pricing_cfg.partner_org_code if pricing_cfg is not None else "") or getattr(profile, "partner_org_code", "")).upper() if is_jv else ""
    j_name = _nfc((pricing_cfg.partner_org_name if pricing_cfg is not None else "") or getattr(profile, "partner_org_name", "") or j_code) if is_jv else ""
    enabled_acts = ["TRAINING", "CONSULTING", "CERTIFICATION"]
    if db is not None:
        from src.crm.org_pricing_catalog_service import get_org_pricing_catalog
        prim_prof = get_org_pricing_catalog(db, p_code)
        p_name = _nfc(prim_prof.get("org_name") or p_name)
        acts_set = set(prim_prof.get("enabled_activities") or enabled_acts)
        if is_jv and j_code and j_code != p_code:
            part_prof = get_org_pricing_catalog(db, j_code)
            j_name = _nfc(part_prof.get("org_name") or j_name)
            acts_set |= set(part_prof.get("enabled_activities") or [])
        else:
            is_jv = False
            j_code = ""
            j_name = ""
        enabled_acts = [a for a in ("CONSULTING", "TRAINING", "CERTIFICATION", "TESTING") if a in acts_set] or enabled_acts

    milestones = _build_milestones(
        selected_option,
        analysis.requires_product_testing,
        include_layout=has_layout,
        has_tccs=(tccs_n > 0),
        has_conformity=(conf_n > 0),
        has_ocop=(ocop_n > 0),
        enabled_activities=enabled_acts,
        is_joint_venture=is_jv,
        primary_org_name=p_name,
        partner_org_name=j_name,
    )

    exec_summary = (
        f"Dự án được thiết kế chuyên biệt cho {profile.company_name} ({analysis.scale.scale_label_vi}, "
        f"{profile.total_employees} nhân sự, {profile.department_count} phòng ban, {profile.audit_sites_count} địa điểm) "
        f"trong lĩnh vực “{profile.business_scope or 'Sản xuất & Dịch vụ'}”. "
        f"Lộ trình áp dụng chuẩn {stds_str} bảo đảm tinh gọn, sát thực tế sản xuất – kinh doanh, "
        "tách biệt hoàn toàn tính khách quan giữa bộ phận Đào tạo và Đoàn Đánh giá chứng nhận."
    )
    objectives = [
        f"Thiết lập, chuẩn hóa và vận hành hiệu quả hệ thống quản lý theo tiêu chuẩn {stds_str} gắn chặt với thực tiễn sản xuất, kinh doanh tại {profile.company_name}.",
        "Đáp ứng đầy đủ yêu cầu pháp lý hiện hành của Việt Nam (Luật Chất lượng sản phẩm, hàng hóa sửa đổi số 78/2025/QH15, Nghị định 37/2026/NĐ-CP, Thông tư 14/2026/TT-BKHCN) cũng như tiêu chí đối tác, siêu thị, đấu thầu và xuất khẩu.",
        f"Hoàn thành đánh giá độc lập 02 giai đoạn và đạt Giấy chứng nhận {stds_str} có hiệu lực 03 năm, đồng thời duy trì năng lực cải tiến liên tục theo chu trình PDCA.",
    ]
    highlights = [
        f"Cấu trúc Ban ISO phù hợp quy mô {analysis.scale.scale_label_vi}: {ban_iso_desc}",
        f"Tiến độ thiết lập dự kiến đạt chứng nhận lần đầu trong {duration_label}, tối ưu thời gian tác nghiệp của nhân sự xưởng và văn phòng.",
        "Tài liệu hóa dựa trên quy trình hiện hữu của doanh nghiệp — không sao chép rập khuôn gây cồng kềnh giấy tờ.",
        "Chu kỳ duy trì 36 tháng trọn gói rõ ràng gồm 02 lần đánh giá giám sát định kỳ (không quá 12 tháng/lần) và nhắc tái chứng nhận trước 02 tháng.",
    ]
    if tier in (ScaleTier.MEDIUM_TO_LARGE, ScaleTier.LARGE):
        highlights.append(
            "Tận dụng cấu trúc bậc cao (HLS / Annex SL) để tích hợp đồng bộ nhiều tiêu chuẩn (IMS), giảm trùng lặp hồ sơ giữa các phòng QA/QC, IT, HSE, Pháp chế và các chi nhánh."
        )

    ind_spec = (
        kb.get_industry_by_id(analysis.primary_industry_id)
        if analysis.primary_industry_id
        else None
    ) or kb.get_industry_by_group_key(analysis.primary_group_key)
    if ind_spec and ind_spec.get("expected_documents"):
        expected_docs = [_nfc(d) for d in ind_spec["expected_documents"]]
    elif analysis.expected_documents:
        expected_docs = [_nfc(d) for d in analysis.expected_documents]
    else:
        expected_docs = _default_documents_for_industry(analysis.primary_group_key, stds)

    if has_layout:
        layout_doc = (
            "Bản vẽ Sơ đồ mặt bằng tổng thể (Layout) Xưởng sản xuất & Kho bãi: phân luồng 01 chiều, tách khu sạch/bẩn, "
            "kho nguyên liệu – thành phẩm – khu biệt trữ – khu hóa chất/rác thải & điểm kiểm soát chuẩn đánh giá"
        )
        if layout_doc not in expected_docs:
            expected_docs.insert(0, layout_doc)
        highlights.append(
            f"Hạng mục bán kèm Tư vấn & Hướng dẫn bố trí Layout Xưởng/Kho ({layout_fac:02d} cơ sở): "
            f"rà soát mặt bằng thực tế, hướng dẫn thiết kế/điều chỉnh sơ đồ mặt bằng xưởng và kho đáp ứng đúng yêu cầu đặc thù của {stds_str} trước khi đánh giá chứng nhận."
        )
    if tccs_n > 0:
        tccs_doc = f"Bộ hồ sơ xây dựng & công bố Tiêu chuẩn Cơ sở (TCCS) cho {tccs_n:02d} sản phẩm/nhóm sản phẩm"
        if tccs_doc not in expected_docs:
            expected_docs.append(tccs_doc)
        highlights.append(f"Xây dựng trọn gói {tccs_n:02d} bộ Tiêu chuẩn Cơ sở (TCCS) đồng bộ với hệ thống kiểm soát chất lượng và nhãn hàng hóa.")
    if conf_n > 0:
        conf_doc = f"Hồ sơ đăng ký Chứng nhận & Công bố Hợp quy/Hợp chuẩn (CR/CS) cho {conf_n:02d} nhóm sản phẩm"
        if conf_doc not in expected_docs:
            expected_docs.append(conf_doc)
        highlights.append(f"Tích hợp lộ trình đánh giá chứng nhận & công bố Hợp quy/Hợp chuẩn cho {conf_n:02d} nhóm sản phẩm theo đúng phương thức quy định.")
    if ocop_n > 0:
        ocop_doc = f"Bộ hồ sơ tham gia đánh giá, phân hạng sản phẩm OCOP ({ocop_n:02d} bộ sản phẩm)"
        if ocop_doc not in expected_docs:
            expected_docs.append(ocop_doc)
        highlights.append(f"Hoàn thiện bộ hồ sơ sản phẩm OCOP ({ocop_n:02d} bộ) gắn liền với minh chứng quản lý chất lượng và nguồn gốc.")

    participating = list(analysis.participating_departments) or _default_departments(tier)

    legal_notes = [
        "Tuân thủ nguyên tắc độc lập và khách quan theo ISO/IEC 17021-1 / ISO/IEC 17065 giữa đội ngũ Giảng viên đào tạo và Đoàn Đánh giá chứng nhận."
    ]
    legal_ctx = analysis.legal_context or (str(ind_spec.get("legal_context") or "") if ind_spec else "")
    if legal_ctx:
        legal_notes.insert(0, f"Bối cảnh pháp lý chuyên ngành: {sanitize_client_facing_text(str(legal_ctx))}")
    if analysis.requires_product_testing:
        alert = _nfc(
            analysis.testing_alert_vi
            or (str(ind_spec.get("testing_note") or "") if ind_spec else "")
            or "BẮT BUỘC: Doanh nghiệp Thực phẩm/Nông sản phải thực hiện thử nghiệm mẫu tại phòng thí nghiệm độc lập đạt ISO/IEC 17025 (bên thứ 3); chi phí và tiến độ chưa bao gồm thời gian gửi mẫu."
        )
        legal_notes.append(alert)

    # TUYỆT ĐỐI KHÔNG bơm nguyên chuỗi "Tham chiếu tri thức RAG ([tên file])..." vào văn bản gửi khách.
    # Tri thức nền chỉ dùng làm ngữ cảnh chuyên môn nội bộ cho LLM biên soạn lại bằng văn phong tư vấn tự nhiên.
    rag_list = list(rag_hits or [])
    bridge = llm_bridge or (SalesLLMBridge(router=router) if router is not None else None)
    if bridge is not None and bridge.is_live_llm:
        try:
            ref_ctx = ""
            if rag_list:
                ref_ctx = (
                    "\n\n<domain_expertise_reference>\n"
                    + "\n".join(
                        f"- {sanitize_client_facing_text(str(h.get('content', '')))[:550]}"
                        for h in rag_list[:6]
                        if str(h.get("content", "")).strip()
                    )
                    + "\n</domain_expertise_reference>"
                )
            user_inst_block = ""
            if pricing_cfg is not None and pricing_cfg.custom_user_instructions:
                user_inst_block = (
                    "\n\n<sales_instructions_to_honor>\n"
                    + "\n".join(f"- {_nfc(x)}" for x in pricing_cfg.custom_user_instructions[-6:])
                    + "\n</sales_instructions_to_honor>"
                )
            hygiene_rule = (
                "\n\nQUY TẮC BẮT BUỘC VĂN BẢN GỬI KHÁCH HÀNG:\n"
                "- Đóng vai Chuyên gia tư vấn ISO giàu kinh nghiệm viết trực tiếp cho Ban Lãnh đạo doanh nghiệp đọc.\n"
                "- TUYỆT ĐỐI KHÔNG nhắc tới từ 'RAG', 'kho tri thức', 'kb_', 'Agent', 'SK-', 'FTS5', tên file (.pdf/.md/.docx) hoặc mã nhóm kỹ thuật nội bộ.\n"
                "- Nếu có hạng mục bán kèm (Layout xưởng/kho, TCCS, Hợp quy QCVN, OCOP), PHẢI lồng ghép tự nhiên giải pháp kỹ thuật thực tế vào mục tiêu, điểm nhấn và danh mục tài liệu.\n"
            )
            sys_prompt = (kb.get_prompt("master_doc_standard") + "\n\n" + kb.get_prompt("agent_03_roadmap") + hygiene_rule + ref_ctx + user_inst_block).strip()
            usr_prompt = (
                f"Hãy biên soạn cá nhân hóa nội dung Phương pháp luận triển khai cho khách hàng đọc:\n"
                f"- Khách hàng: {profile.company_name} ({profile.legal_entity_type})\n"
                f"- Lĩnh vực & sản phẩm: {profile.business_scope}\n"
                f"- Quy mô: {analysis.scale.scale_label_vi} ({profile.total_employees} nhân sự, {profile.department_count} phòng ban)\n"
                f"- Phương án lựa chọn: {selected_option.value}\n"
                f"- Tiêu chuẩn áp dụng: {stds_str}\n"
                f"- Hạng mục bán kèm: Layout={has_layout} ({layout_fac} cơ sở), TCCS={tccs_n}, Hợp quy/Hợp chuẩn={conf_n}, OCOP={ocop_n}\n"
                f"- Yêu cầu thử nghiệm thực phẩm/nông sản: {analysis.requires_product_testing}\n"
            )
            custom = bridge.generate_structured(
                prompt=usr_prompt,
                response_schema=LLMRoadmapCustomization,
                system_instruction=sys_prompt,
                tier="sales_deep_reasoning",
            )
            if custom is not None:
                if custom.executive_summary:
                    exec_summary = sanitize_client_facing_text(custom.executive_summary)
                if custom.tailored_objectives:
                    objectives = [sanitize_client_facing_text(o) for o in custom.tailored_objectives if sanitize_client_facing_text(o)]
                if custom.methodology_highlights:
                    highlights = [sanitize_client_facing_text(h) for h in custom.methodology_highlights if sanitize_client_facing_text(h)]
                if custom.expected_documents_list:
                    expected_docs = [sanitize_client_facing_text(d) for d in custom.expected_documents_list if sanitize_client_facing_text(d)]
        except Exception as exc:
            logger.warning("Roadmap LLM enrichment fallback deterministic: %s", exc)

    # Giữ bền vững mọi chỉnh sửa/bổ sung trực tiếp từ Sales qua Copilot
    custom_sections: list[CustomMethodologySection] = []
    if pricing_cfg is not None:
        if pricing_cfg.custom_executive_summary.strip():
            exec_summary = sanitize_client_facing_text(pricing_cfg.custom_executive_summary)
        for obj_add in pricing_cfg.custom_objectives_additions:
            co = sanitize_client_facing_text(obj_add)
            if co and co not in objectives:
                objectives.append(co)
        for doc_add in pricing_cfg.custom_documents_additions:
            cd = sanitize_client_facing_text(doc_add)
            if cd and cd not in expected_docs:
                expected_docs.append(cd)
        for hi_add in pricing_cfg.custom_highlights_additions:
            ch = sanitize_client_facing_text(hi_add)
            if ch and ch not in highlights:
                highlights.append(ch)
        for sec in pricing_cfg.custom_methodology_sections:
            ct = sanitize_client_facing_text(sec.title)
            cc = sanitize_client_facing_text(sec.content_md)
            if ct and cc:
                custom_sections.append(
                    CustomMethodologySection(
                        section_id=sec.section_id or re.sub(r"[^a-z0-9]+", "_", ct.lower()).strip("_")[:32],
                        title=ct,
                        content_md=cc,
                        placement=sec.placement,
                    )
                )

    return MethodologyRoadmap(
        total_weeks=total_w,
        stages=stages,
        milestones=milestones,
        summary_vi=sanitize_client_facing_text(f"Lộ trình PDCA 5 giai đoạn ({total_w} tuần) cho {profile.company_name} ({analysis.scale.scale_label_vi})."),
        project_code=project_code,
        issue_date=today,
        selected_option=selected_option,
        selected_standards=stds,
        executive_summary=sanitize_client_facing_text(exec_summary),
        tailored_objectives=[sanitize_client_facing_text(o) for o in objectives if sanitize_client_facing_text(o)],
        participating_departments=[_nfc(d) for d in participating],
        methodology_highlights=[sanitize_client_facing_text(h) for h in highlights if sanitize_client_facing_text(h)],
        expected_documents_list=[sanitize_client_facing_text(d) for d in expected_docs if sanitize_client_facing_text(d)],
        legal_and_testing_notes=[sanitize_client_facing_text(n) for n in legal_notes if sanitize_client_facing_text(n)],
        custom_sections=custom_sections,
        addon_modules_applied=addon_modules_applied,
        provider_org_code=p_code,
        provider_org_name=p_name,
        enabled_activities=enabled_acts,
        is_joint_venture=is_jv,
        partner_org_code=j_code,
        partner_org_name=j_name,
    )


def _resolve_db_pricing_overlay(db: DualDatabaseAdapter | None) -> dict[str, Any] | None:
    if db is None:
        return None
    try:
        import src.sales.pricing_calculator as pc_mod

        fn = getattr(pc_mod, "load_effective_pricing_catalog", None)
        if callable(fn):
            res = fn(db=db)
            if isinstance(res, dict) and res:
                return res
    except Exception as exc:
        logger.debug("Fallback to direct pricing snapshot lookup: %s", exc)
    try:
        row = db.fetchone(
            "SELECT snapshot_json FROM sales_pricing_audit_log ORDER BY created_at DESC LIMIT 1"
        )
        if row and row[0]:
            loaded = json.loads(str(row[0]))
            if isinstance(loaded, dict) and loaded:
                return loaded
    except Exception as exc:
        logger.debug("Skip DB pricing overlay: %s", exc)
    return None


def run_quotation_agent(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    pricing_cfg: SessionPricingConfig,
    *,
    principal: AuthPrincipal,
    exchange_rate: ExchangeRateInfo,
    db: DualDatabaseAdapter | None = None,
    pricing_data: dict[str, Any] | None = None,
    session_id: str = "",
) -> QuotationProposal:
    """Delegate quotation calculation to `calculate_quotation(...)` with optional DB catalog overlay."""
    eff_pricing = pricing_data if pricing_data is not None else _resolve_db_pricing_overlay(db)
    quote = calculate_quotation(
        profile,
        analysis,
        pricing_cfg,
        principal=principal,
        exchange_rate=exchange_rate,
        pricing_data=eff_pricing,
        db=db,
        session_id=session_id,
    )
    today = datetime.now().strftime("%d/%m/%Y")
    year = datetime.now().strftime("%Y")
    sid_slug = re.sub(r"[^A-Z0-9]", "", (session_id or profile.tax_code or "DEMO").upper())[:6] or "DEMO"
    if not quote.quotation_code:
        quote.quotation_code = f"BG-{year}-{sid_slug}"
    if not quote.issue_date:
        quote.issue_date = today
    if pricing_cfg.custom_payment_terms:
        quote.payment_terms = [sanitize_client_facing_text(t) for t in pricing_cfg.custom_payment_terms if sanitize_client_facing_text(t)]
    elif not quote.payment_terms:
        quote.payment_terms = [
            "Đợt 1 (50% giá trị hợp đồng): Tạm ứng ngay sau khi hai bên ký kết Hợp đồng dịch vụ.",
            "Đợt 2 (50% giá trị hợp đồng còn lại): Thanh toán trước khi nhận Giấy chứng nhận bản gốc.",
        ]
    if not quote.surveillance_year2_display:
        surv = quote.option_1_totals.annual_surveillance_vnd or quote.option_2_totals.annual_surveillance_vnd
        quote.surveillance_year2_display = format_vnd(surv) if surv > 0 else "Không áp dụng (0 VND)"
    if not quote.surveillance_year3_display:
        quote.surveillance_year3_display = quote.surveillance_year2_display
    if not quote.special_notes:
        quote.special_notes = list(quote.assumptions_vi)
    return quote


def _format_option_cost_short(quotation: QuotationProposal, option_no: int) -> tuple[str, str]:
    totals = quotation.option_1_totals if option_no == 1 else quotation.option_2_totals
    if totals is None or quotation.uses_placeholder_pricing:
        return "Theo báo giá chi tiết", "Theo quy mô DN"
    cost_str = format_vnd(totals.grand_total_vnd) if totals.grand_total_vnd > 0 else "Theo báo giá chi tiết"
    md_str = f"{totals.total_mandays:g} mandays" if totals.total_mandays > 0 else "Theo quy mô DN"
    return cost_str, md_str


def _duration_pair(weeks: int) -> tuple[str, str]:
    if weeks <= 10:
        return "8 – 10 tuần", "6 – 8 tuần"
    if weeks <= 12:
        return "10 – 12 tuần", "6 – 9 tuần"
    if weeks <= 16:
        return "12 – 16 tuần", "8 – 12 tuần"
    return f"{weeks} tuần", "10 – 14 tuần (tinh gọn)"


def run_deck_agent(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    roadmap: MethodologyRoadmap,
    quotation: QuotationProposal,
    *,
    codes: ProductCodeScanResult | None = None,
    llm_bridge: SalesLLMBridge | None = None,
    router: Any = None,
    catalog: SalesKnowledgeCatalog | None = None,
) -> SlideDeckProposal:
    """Build the full 12-slide interactive executive `SlideDeckProposal` (Unicode NFC)."""
    kb = catalog or get_sales_knowledge_catalog()
    stds = roadmap.selected_standards or analysis.recommended_standards or ["ISO 9001:2015"]
    stds_str = " / ".join(stds)
    opt_label = {
        DeploymentOption.OPTION_1_INTENSIVE: "Phương án 1: Triển khai Chuyên sâu (08 bước)",
        DeploymentOption.OPTION_2_BASIC: "Phương án 2: Triển khai Cơ bản (05 bước tinh gọn)",
        DeploymentOption.COMPARE_BOTH: "So sánh Phương án 1 (Chuyên sâu) & Phương án 2 (Cơ bản)",
    }[roadmap.selected_option]
    ai_rec_label = (
        "Phương án 2 (Cơ bản — 05 bước)"
        if analysis.scale.recommended_option == DeploymentOption.OPTION_2_BASIC
        else "Phương án 1 (Chuyên sâu — 08 bước)"
    )
    pa1_cost, pa1_md = _format_option_cost_short(quotation, 1)
    pa2_cost, pa2_md = _format_option_cost_short(quotation, 2)
    pa1_dur, pa2_dur = _duration_pair(roadmap.total_weeks)

    def _compare_nav(active_id: str) -> list[dict[str, str]]:
        items = [
            ("Bảng So sánh PA1 vs PA2", "compare_hub"),
            ("Phương pháp luận PA1 (08 bước)", "method_pa1"),
            ("Phương pháp luận PA2 (05 bước)", "method_pa2"),
            ("Thời gian & Tiến độ 36 tháng", "timeline"),
            ("Báo giá & Chốt", "pricing_summary"),
        ]
        return [
            {"label": lbl, "target_slide_id": tid, "style": "active" if tid == active_id else "tab"}
            for lbl, tid in items
        ]

    std_rows: list[list[str]] = []
    if analysis.recommended_standard_details:
        for s in analysis.recommended_standard_details[:6]:
            origin_lbl = "Hệ thống chung" if s.origin == "UNIVERSAL" else "Đặc thù ngành"
            std_rows.append([s.code, origin_lbl, s.priority.value, (s.rationale or "Đáp ứng chuẩn quốc tế & pháp lý")[:115]])
    else:
        for s in stds[:6]:
            std_rows.append([s, "Đề xuất trọng tâm", "CORE", f"Phù hợp ngành {analysis.primary_group_name_vi}"])

    code_bullet = ""
    if codes is not None and (codes.primary_hs_codes or codes.primary_iaf_ea_codes):
        hs_l = ", ".join(codes.primary_hs_codes[:3]) or "N/A"
        iaf_l = ", ".join(codes.primary_iaf_ea_codes[:2]) or "N/A"
        vsic_l = ", ".join(codes.primary_vsic_codes[:2]) or "N/A"
        code_bullet = f"Mã tham chiếu: HS [{hs_l}] | VSIC [{vsic_l}] | IAF/EA [{iaf_l}]"

    testing_step_note = (
        "Gửi mẫu thử nghiệm độc lập ISO/IEC 17025 (song song tuần 6–9)"
        if analysis.requires_product_testing
        else "Kiểm tra tuân thủ điều kiện pháp lý & quy trình hiện trường"
    )
    pa1_method_rows = [
        ["B1", "GĐ I · Khảo sát hiện trạng tài liệu & quy trình", "Tuần 1 – 2", "Giảng viên + DN", "Báo cáo khảo sát & Danh mục tài liệu"],
        ["B2", "GĐ I · Đào tạo Nhận thức chung (1–2 buổi) + Cấp chứng chỉ", "Tuần 2 – 3", "Bộ phận Đào tạo", "Chứng chỉ Nhận thức chung"],
        ["B3", "GĐ I · Thành lập Ban ISO chính thức (đầy đủ phòng ban)", "Tuần 2 – 3", "Ban Lãnh đạo DN", "QĐ thành lập Ban ISO"],
        ["B4", "GĐ I · Đào tạo xây dựng Bộ Quy trình, HD, Biểu mẫu", "Tuần 3 – 6", "Giảng viên + Ban ISO", "Bộ tài liệu hoàn chỉnh & QĐ Ban hành"],
        ["B5", "GĐ II · Đồng hành cố vấn áp dụng thực tế tại hiện trường", "Tuần 5 – 9", "Cố vấn + Phòng ban", f"Hồ sơ vận hành; {testing_step_note}"],
        ["B6", "GĐ II · Đào tạo Đánh giá nội bộ + Chứng chỉ & Tự đánh giá", "Tuần 7 – 10", "Bộ phận Đào tạo", "Chứng chỉ ĐGNB, Báo cáo ĐGNB & Xem xét LĐ"],
        ["B7", "GĐ III · Đánh giá Chứng nhận GĐ 1 & GĐ 2 (Độc lập)", "Tuần 9 – 11", "Đoàn Đánh giá", "Báo cáo GĐ1–GĐ2 & Hồ sơ CAR"],
        ["B8", "GĐ III · Thẩm xét hồ sơ, Duyệt Demo & Cấp GCN 03 năm", "Tuần 11 – 12", "Ban Thẩm xét", "Giấy chứng nhận bản gốc 03 năm"],
    ]
    pa2_method_rows = [
        ["B1", "GĐ I · Khảo sát tinh gọn & Thành lập Ban ISO nhỏ (2–3 người)", "Tuần 1 – 2", "Giảng viên + DN", "List tài liệu tinh gọn & QĐ Ban ISO"],
        ["B2", "GĐ I · Đào tạo xây dựng Bộ Quy trình cốt lõi & Biểu mẫu thiết yếu", "Tuần 2 – 4", "Giảng viên + Ban ISO", "Bộ Quy trình – Biểu mẫu tinh gọn"],
        ["B3", "GĐ II · Cố vấn áp dụng thực tế & Kiểm tra hồ sơ sẵn sàng", "Tuần 4 – 6", "Cố vấn + DN", f"Hồ sơ vận hành; {testing_step_note}"],
        ["B4", "GĐ III · Đánh giá Chứng nhận GĐ 1 & GĐ 2 (Độc lập)", "Tuần 6 – 8", "Đoàn Đánh giá", "Báo cáo GĐ1–GĐ2 & Khắc phục CAR"],
        ["B5", "GĐ III · Thẩm xét hồ sơ, Duyệt Demo & Cấp GCN 03 năm", "Tuần 8 – 9", "Ban Thẩm xét", "GCN bản gốc 03 năm (giá trị tương đương PA1)"],
    ]

    exec_pitch_bullets = [
        sanitize_client_facing_text(roadmap.executive_summary or f"Lộ trình triển khai {stds_str} thiết kế riêng cho {profile.company_name}."),
        *[sanitize_client_facing_text(o) for o in roadmap.tailored_objectives[:2]],
        "Cam kết tách bạch 100% giữa Bộ phận Đào tạo và Đoàn Đánh giá / Ban Thẩm xét theo ISO/IEC 17021-1.",
    ]
    if roadmap.addon_modules_applied:
        exec_pitch_bullets.append(
            sanitize_client_facing_text(f"Hạng mục tích hợp đồng bộ: {', '.join(roadmap.addon_modules_applied)}.")
        )
    if roadmap.custom_sections:
        exec_pitch_bullets.append(
            sanitize_client_facing_text(f"Nội dung bổ sung theo yêu cầu: {roadmap.custom_sections[0].title}.")
        )
    industry_bullets = [
        f"Nhóm ngành: {analysis.primary_group_name_vi}",
        f"Thử nghiệm sản phẩm ISO/IEC 17025: {'Bắt buộc theo ngành Thực phẩm/Nông sản' if analysis.requires_product_testing else 'Theo yêu cầu QCVN/TCVN chuyên ngành (nếu có)'}",
        *[sanitize_client_facing_text(n) for n in roadmap.legal_and_testing_notes[:2]],
    ]
    cover_note = (
        f"Mở đầu chào Ban Lãnh đạo {profile.company_name}. Bài trình bày hỗ trợ chuyển nhanh giữa Phương án 1 (Chuyên sâu) và Phương án 2 (Cơ bản)."
    )
    next_callout = "Bước tiếp theo: Chốt Phương án (PA1/PA2) -> Khóa bản Agreed Final -> Ký Hợp đồng -> Kích hoạt Dự án M1–M10 / HITL #1."

    bridge = llm_bridge or (SalesLLMBridge(router=router) if router is not None else None)
    if bridge is not None and bridge.is_live_llm:
        try:
            sys_p = kb.get_prompt("agent_04_presentation")
            usr_p = (
                f"Khách hàng: {profile.company_name} | Ngành: {analysis.primary_group_name_vi} | "
                f"Quy mô: {analysis.scale.scale_label_vi} | Tiêu chuẩn: {stds_str} | "
                f"PA1: {pa1_cost} | PA2: {pa2_cost}."
            )
            enr = bridge.generate_structured(
                prompt=usr_p,
                response_schema=LLMDeckEnrichment,
                system_instruction=sys_p,
                tier="sales_fast_extraction",
            )
            if enr is not None:
                if enr.executive_pitch_bullets:
                    exec_pitch_bullets = [_nfc(x) for x in enr.executive_pitch_bullets[:4] if _nfc(x)]
                if enr.industry_value_bullets:
                    industry_bullets = [_nfc(x) for x in enr.industry_value_bullets[:4] if _nfc(x)]
                if enr.next_steps_callout:
                    next_callout = _nfc(enr.next_steps_callout)
                if enr.cover_speaker_note:
                    cover_note = _nfc(enr.cover_speaker_note)
        except Exception as exc:
            logger.warning("Deck LLM enrichment fallback deterministic: %s", exc)

    ban_iso_txt = (
        analysis.scale.ban_iso_structure.get("summary")
        if isinstance(analysis.scale.ban_iso_structure, dict) and analysis.scale.ban_iso_structure.get("summary")
        else ", ".join(roadmap.participating_departments[:3])
    )
    pay_terms = quotation.payment_terms or [
        "Đợt 1 (50%): Tạm ứng khi ký hợp đồng",
        "Đợt 2 (50%): Trước khi bàn giao Giấy chứng nhận bản gốc",
    ]
    surv_y2 = quotation.surveillance_year2_display or format_vnd(quotation.option_1_totals.annual_surveillance_vnd)
    surv_y3 = quotation.surveillance_year3_display or surv_y2
    q_code = quotation.quotation_code or f"BG-{datetime.now().strftime('%Y')}-DEMO"

    slides = [
        SlideItem(
            index=1,
            slide_id="cover",
            layout_kind="cover",
            option_tag="ALL",
            title=f"ĐỀ XUẤT PHƯƠNG ÁN & PHƯƠNG PHÁP LUẬN TRIỂN KHAI {stds_str}",
            subtitle=f"Thiết kế chuyên biệt dành cho: {profile.company_name}",
            kpi_cards=[
                {"label": "Quy mô doanh nghiệp", "value": analysis.scale.scale_label_vi, "note": f"{profile.total_employees} nhân sự · {profile.department_count} phòng ban"},
                {"label": "Khuyến nghị AI", "value": "PA2 (05 bước)" if analysis.scale.recommended_option == DeploymentOption.OPTION_2_BASIC else "PA1 (08 bước)", "note": f"Dự kiến: {roadmap.total_weeks} tuần"},
                {"label": "Hiệu lực chứng nhận", "value": "03 năm (36 tháng)", "note": "Kèm 02 kỳ giám sát định kỳ"},
            ],
            nav_buttons=[
                {"label": "Mở Bảng So sánh 02 Phương án →", "target_slide_id": "compare_hub", "style": "active"},
                {"label": "Xem Phương pháp luận PA1", "target_slide_id": "method_pa1", "style": "tab"},
                {"label": "Xem Phương pháp luận PA2", "target_slide_id": "method_pa2", "style": "tab"},
            ],
            bullets=[
                f"Phạm vi áp dụng: {profile.business_scope[:140]}",
                f"Định hướng trình bày: {opt_label}",
                f"Ngày đề xuất: {roadmap.issue_date} | Mã dự án: {roadmap.project_code}",
            ],
            speaker_notes=cover_note,
        ),
        SlideItem(
            index=2,
            slide_id="exec_summary",
            layout_kind="standard",
            option_tag="ALL",
            title="TÓM TẮT ĐIỀU HÀNH & NGUYÊN TẮC ĐỘC LẬP 03 BÊN",
            subtitle=f"Mục tiêu dự án & Cam kết khách quan ISO/IEC 17021-1 cho {profile.company_name}",
            bullets=exec_pitch_bullets,
            table_headers=["Đơn vị thực hiện", "Nhiệm vụ trọng tâm", "Đầu ra kiểm soát"],
            table_rows=[
                ["Bộ phận Đào tạo & Kỹ thuật", "Khảo sát, Đào tạo Nhận thức, Xây dựng Quy trình, Cố vấn & ĐGNB", "Báo cáo khảo sát, Chứng chỉ đào tạo, Bộ tài liệu"],
                ["Đoàn Đánh giá & Ban Thẩm xét", "Đánh giá GĐ 1 & GĐ 2 độc lập, Thẩm xét & Cấp GCN 03 năm", "Báo cáo đánh giá, Demo GCN, GCN bản gốc"],
                [f"Doanh nghiệp ({profile.company_name})", "Thành lập Ban ISO, vận hành lưu hồ sơ, khắc phục CAR", "QĐ Ban ISO, Hồ sơ vận hành, CAR"],
            ],
            callout="Tách biệt tuyệt đối 100% giữa Bộ phận Đào tạo và Đoàn Đánh giá / Ban Thẩm xét.",
            speaker_notes="Nhấn mạnh giá trị chiến lược và cam kết minh bạch độc lập ba bên trước khi vào chi tiết hồ sơ.",
        ),
        SlideItem(
            index=3,
            slide_id="company_profile",
            layout_kind="standard",
            option_tag="ALL",
            title="CHÂN DUNG DOANH NGHIỆP & PHÂN HẠNG QUY MÔ",
            subtitle=f"Phân hạng: {analysis.scale.scale_label_vi} ({analysis.scale.scale_basis})",
            kpi_cards=[
                {"label": "Tổng nhân sự", "value": f"{profile.total_employees} người", "note": (profile.employees_note or "")[:38]},
                {"label": "Cơ cấu phòng ban", "value": f"{profile.department_count} bộ phận", "note": (profile.department_details or "Đa bộ phận")[:38]},
                {"label": "Địa điểm đánh giá", "value": f"{profile.audit_sites_count} địa điểm", "note": "Trụ sở & Xưởng/Cơ sở"},
                {"label": "Thời gian dự kiến", "value": f"{roadmap.total_weeks} tuần", "note": "Đạt GCN lần đầu"},
            ],
            bullets=[
                f"Đơn vị: {profile.company_name} — MST/ĐKKD: {profile.tax_code or 'Đang cập nhật'} ({profile.legal_entity_type})",
                f"Địa điểm: Trụ sở {profile.headquarters_address or 'Việt Nam'} | Xưởng: {'Trùng trụ sở' if profile.factory_same_as_hq else (profile.factory_address or 'Đang cập nhật')}",
                f"Ban ISO & Phòng ban tham gia: {ban_iso_txt}",
                *([code_bullet] if code_bullet else []),
            ],
            speaker_notes="Xác nhận lại thông tin nhân sự, phòng ban, địa chỉ đánh giá và mã ngành HS/VSIC/IAF với khách hàng.",
        ),
        SlideItem(
            index=4,
            slide_id="industry_analysis",
            layout_kind="standard",
            option_tag="ALL",
            title="PHÂN TÍCH NGÀNH NGHỀ, PHÁP LÝ & THỬ NGHIỆM SẢN PHẨM",
            subtitle=f"Nhóm ngành: {analysis.primary_group_name_vi}",
            bullets=industry_bullets,
            callout=(
                "LƯU Ý BẮT BUỘC (THỰC PHẨM / NÔNG SẢN): Tiến độ và báo giá CHƯA BAO GỒM chi phí, thời gian gửi mẫu thử nghiệm độc lập ISO/IEC 17025 tại bên thứ 3."
                if analysis.requires_product_testing
                else "Mọi hoạt động đánh giá, tuân thủ pháp lý và thẩm xét hồ sơ được thông báo minh bạch bằng văn bản."
            ),
            speaker_notes="Làm rõ các quy định pháp lý Việt Nam (Luật 78/2025/QH15, NĐ 37/2026) và yêu cầu thử nghiệm mẫu (nếu có).",
        ),
        SlideItem(
            index=5,
            slide_id="standards_arch",
            layout_kind="standard",
            option_tag="ALL",
            title="KIẾN TRÚC HỆ THỐNG TIÊU CHUẨN ĐỀ XUẤT",
            subtitle=f"Gói tiêu chuẩn: {stds_str} | Combo: {analysis.combo_code}",
            bullets=[
                f"Tiêu chuẩn trọng tâm: {stds_str}",
                "Áp dụng cấu trúc bậc cao (HLS / Annex SL) giúp tích hợp đa hệ thống tinh gọn, tránh trùng lặp tài liệu.",
            ],
            table_headers=["Tiêu chuẩn", "Phân nhóm", "Mức ưu tiên", "Giá trị cốt lõi cho doanh nghiệp"],
            table_rows=std_rows,
            speaker_notes="Giải thích sự phối hợp giữa Hệ thống chung và Đặc thù ngành để Ban Lãnh đạo thấy rõ lợi ích dài hạn.",
        ),
        SlideItem(
            index=6,
            slide_id="method_pa1",
            layout_kind="methodology_option",
            option_tag="PA1",
            title="PHƯƠNG PHÁP LUẬN TÓM TẮT — PHƯƠNG ÁN 1: CHUYÊN SÂU (08 BƯỚC)",
            subtitle="Phù hợp doanh nghiệp muốn đào tạo bài bản đội ngũ nội bộ tự vận hành & đánh giá lâu dài",
            nav_buttons=_compare_nav("method_pa1"),
            kpi_cards=[
                {"label": "Cấu trúc triển khai", "value": "08 bước chuẩn", "note": "Đủ Nhận thức + Đánh giá nội bộ"},
                {"label": "Thời gian đạt GCN", "value": pa1_dur, "note": "03 Giai đoạn trước chứng nhận"},
                {"label": "Định mức & Chi phí Năm 1", "value": pa1_cost, "note": f"Tổng khối lượng: {pa1_md}"},
            ],
            table_headers=["Bước", "Giai đoạn & Nội dung triển khai (PA1)", "Thời gian", "Chủ trì", "Đầu ra bàn giao"],
            table_rows=pa1_method_rows,
            callout="Điểm mạnh PA1: Đội ngũ được cấp đủ 02 loại Chứng chỉ (Nhận thức chung + Đánh giá nội bộ), tự chủ duy trì bền vững.",
            speaker_notes="Trình bày bảng tóm tắt 08 bước PA1, sau đó chuyển sang tab PA2 để khách hàng đối chiếu.",
        ),
        SlideItem(
            index=7,
            slide_id="method_pa2",
            layout_kind="methodology_option",
            option_tag="PA2",
            title="PHƯƠNG PHÁP LUẬN TÓM TẮT — PHƯƠNG ÁN 2: CƠ BẢN TINH GỌN (05 BƯỚC)",
            subtitle="Phù hợp doanh nghiệp quy mô gọn muốn tối ưu ngân sách & rút ngắn thời gian đạt Giấy chứng nhận",
            nav_buttons=_compare_nav("method_pa2"),
            kpi_cards=[
                {"label": "Cấu trúc triển khai", "value": "05 bước tinh gọn", "note": "Tập trung Quy trình & Chứng nhận"},
                {"label": "Thời gian đạt GCN", "value": pa2_dur, "note": "Rút ngắn 2–3 tuần so với PA1"},
                {"label": "Định mức & Chi phí Năm 1", "value": pa2_cost, "note": f"Tổng khối lượng: {pa2_md}"},
            ],
            table_headers=["Bước", "Giai đoạn & Nội dung triển khai (PA2)", "Thời gian", "Chủ trì", "Đầu ra bàn giao"],
            table_rows=pa2_method_rows,
            callout="Điểm mạnh PA2: Tinh gọn 02 học phần đào tạo mở rộng, đạt chứng nhận nhanh với giá trị pháp lý 03 năm tương đương PA1.",
            speaker_notes="Nhấn mạnh giá trị pháp lý của Giấy chứng nhận PA2 tương đương 100% PA1 với chi phí tối ưu.",
        ),
        SlideItem(
            index=8,
            slide_id="compare_hub",
            layout_kind="comparison_hub",
            option_tag="COMPARE",
            title="SO SÁNH TRỰC QUAN 02 PHƯƠNG ÁN TRIỂN KHAI (PA1 vs PA2)",
            subtitle=f"Khuyến nghị AI cho {analysis.scale.scale_label_vi}: {ai_rec_label}",
            nav_buttons=_compare_nav("compare_hub"),
            kpi_cards=[
                {"label": "PA1 · Chuyên sâu (08 bước)", "value": pa1_dur, "note": f"{pa1_md} · {pa1_cost}"},
                {"label": "PA2 · Cơ bản (05 bước)", "value": pa2_dur, "note": f"{pa2_md} · {pa2_cost}"},
                {"label": "Khuyến nghị phù hợp nhất", "value": "PA2 · Cơ bản" if analysis.scale.recommended_option == DeploymentOption.OPTION_2_BASIC else "PA1 · Chuyên sâu", "note": f"Theo {analysis.scale.scale_label_vi}"},
                {"label": "Giá trị Giấy chứng nhận", "value": "Tương đương 100%", "note": "Hiệu lực 03 năm + 02 kỳ giám sát"},
            ],
            table_headers=["Tiêu chí so sánh", "Phương án 1: Chuyên sâu (08 bước)", "Phương án 2: Cơ bản tinh gọn (05 bước)"],
            table_rows=[
                ["Khảo sát & Chốt List tài liệu", "Chuyên sâu toàn diện các phòng ban", "Tinh gọn tập trung quy trình cốt lõi"],
                ["Đào tạo Nhận thức chung + Chứng chỉ", "CÓ (Cấp chứng chỉ nhận thức)", "Không bao gồm (tối ưu thời gian)"],
                ["Thành lập Ban ISO", "Đầy đủ đại diện các phòng ban", "Quy mô gọn (2–3 nhân sự đầu mối)"],
                ["Đào tạo Quy trình & Cố vấn áp dụng", "CÓ (Cầm tay chỉ việc chuyên sâu)", "CÓ (Tinh gọn, trọng tâm dễ vận hành)"],
                ["Đào tạo Đánh giá nội bộ + Chứng chỉ", "CÓ (Cấp chứng chỉ ĐGNB)", "Không bao gồm (Rà soát hồ sơ sẵn sàng)"],
                ["Thời gian đạt GCN dự kiến", pa1_dur, pa2_dur],
                ["Khối lượng & Ngân sách Năm 1", f"{pa1_md} | {pa1_cost}", f"{pa2_md} | {pa2_cost}"],
                ["Đánh giá 02 giai đoạn & Cấp GCN 03 năm", "CÓ (Hiệu lực 03 năm)", "CÓ (Hiệu lực & pháp lý tương đương)"],
            ],
            chart_key="MANDAYS_INDEPENDENCE",
            callout="TƯƠNG TÁC: Chuyển nhanh giữa Bảng So sánh, Phương pháp luận PA1, Phương pháp luận PA2 và Tiến độ 36 tháng.",
            speaker_notes="Dùng trung tâm so sánh giúp Ban Lãnh đạo đối chiếu trực diện phạm vi, thời gian và chi phí PA1 vs PA2.",
        ),
        SlideItem(
            index=9,
            slide_id="timeline",
            layout_kind="timeline_visual",
            option_tag="TIMELINE",
            title="THỜI GIAN TRIỂN KHAI & TIẾN ĐỘ CHU KỲ CHỨNG NHẬN 36 THÁNG",
            subtitle=f"So sánh tiến độ PA1 ({pa1_dur}) vs PA2 ({pa2_dur}) & Biểu đồ Gantt 36 tháng",
            nav_buttons=_compare_nav("timeline"),
            table_headers=["Giai đoạn", "Tiến độ PA1 (Chuyên sâu)", "Tiến độ PA2 (Cơ bản)", "Mốc bàn giao cốt lõi"],
            table_rows=[
                ["I. Khảo sát & Xây dựng tài liệu", "Tuần 1 – Tuần 6", "Tuần 1 – Tuần 4", "Báo cáo khảo sát, QĐ Ban ISO, Bộ tài liệu ban hành"],
                ["II. Áp dụng thực tế & Tiền đánh giá", "Tuần 5 – Tuần 10", "Tuần 4 – Tuần 6", "Hồ sơ vận hành thực tế, ĐGNB (PA1) / Rà soát (PA2)"],
                ["III. Đánh giá Chứng nhận 02 GĐ & Cấp GCN", "Tuần 9 – Tuần 12", "Tuần 6 – Tuần 9", "Báo cáo GĐ1–GĐ2, Duyệt Demo & Trao GCN bản gốc"],
                ["IV. Giám sát Năm 2 & Năm 3", "Tháng 12–14 & 24–26", "Tháng 12–14 & 24–26", "02 kỳ đánh giá giám sát (<= 12 tháng/lần)"],
                ["V. Tái chứng nhận chu kỳ mới", "Tháng 34 – Tháng 36", "Tháng 34 – Tháng 36", "Nhắc lịch trước 02 tháng khi GCN sắp hết hạn"],
            ],
            chart_key="GANTT_36M",
            speaker_notes="Thống nhất lộ trình triển khai 5 giai đoạn và ngày khởi động M1.",
        ),
        SlideItem(
            index=10,
            slide_id="pricing_summary",
            layout_kind="quotation_compare",
            option_tag="ALL",
            title="TÓM TẮT NGÂN SÁCH 02 PHƯƠNG ÁN & ĐIỀU KIỆN THANH TOÁN",
            subtitle=f"Mã báo giá: {q_code} | Hiệu lực: {quotation.validity_days} ngày | VAT: {quotation.vat_rate_percent}%",
            nav_buttons=_compare_nav("pricing_summary"),
            kpi_cards=[
                {"label": "Tổng PA1 (gồm VAT)", "value": pa1_cost, "note": pa1_md},
                {"label": "Tổng PA2 (gồm VAT)", "value": pa2_cost, "note": pa2_md},
                {"label": "Giám sát Năm 2 & 3", "value": surv_y2, "note": "Mỗi năm 01 kỳ giám sát"},
                {"label": "Tỷ giá tham chiếu", "value": f"{quotation.exchange_rate_sell:,.0f} VND/USD", "note": quotation.exchange_rate_source},
            ],
            table_headers=["Hạng mục tài chính", "Phương án 1 (Chuyên sâu — 08 bước)", "Phương án 2 (Cơ bản — 05 bước)"],
            table_rows=[
                ["Tổng thời lượng đào tạo / chuẩn hóa", pa1_md, pa2_md],
                ["Tổng chi phí Năm 1 (đã gồm VAT)", pa1_cost, pa2_cost],
                ["Phí Giám sát định kỳ Năm 2", surv_y2, surv_y2],
                ["Phí Giám sát định kỳ Năm 3", surv_y3, surv_y3],
                ["Thời gian đạt GCN dự kiến", pa1_dur, pa2_dur],
            ],
            bullets=[
                f"Thanh toán Đợt 1: {pay_terms[0]}",
                f"Thanh toán Đợt 2: {pay_terms[1] if len(pay_terms) > 1 else pay_terms[0]}",
            ],
            speaker_notes="Tóm tắt rõ ngân sách Năm 1, chi phí duy trì Năm 2/Năm 3 và tiến độ thanh toán 2 đợt.",
        ),
        SlideItem(
            index=11,
            slide_id="iaf_layout_terms",
            layout_kind="standard",
            option_tag="ALL",
            title="CHÍNH SÁCH CHIẾT KHẤU, DẤU IAF, LAYOUT & TÀI LIỆU BÀN GIAO",
            subtitle=f"Danh mục tài liệu dự kiến & Tùy chọn mở rộng cho {profile.company_name}",
            bullets=[
                f"Dấu công nhận quốc tế IAF: {'Đã đăng ký' if profile.include_iaf_mark else 'Chưa đăng ký (0 VND — tùy chọn)'}",
                f"Tư vấn bố trí Layout xưởng/kho: {'Có (' + str(profile.layout_facility_count) + ' cơ sở)' if profile.include_layout_consulting else 'Chưa đăng ký'}",
                f"Chính sách chiết khấu: {'Đang chờ Admin phê duyệt vượt trần' if quotation.discount_policy.get('requires_admin_approval') else 'Trong hạn mức cho phép'} ({quotation.option_1_totals.discount_pct:g}%)",
                *[f"Hồ sơ bàn giao: {d}" for d in roadmap.expected_documents_list[:4]],
            ],
            callout="Mọi tài liệu bàn giao đều tuân thủ chuẩn hóa Unicode NFC (TCVN 6909:2001) và cấu trúc quy trình thực tế tại xưởng.",
            speaker_notes="Giải thích rõ tùy chọn dấu IAF, gói Layout xưởng/kho (nếu có) và bộ hồ sơ khách hàng sẽ sở hữu.",
        ),
        SlideItem(
            index=12,
            slide_id="next_steps",
            layout_kind="standard",
            option_tag="ALL",
            title="CAM KẾT ISOCERT, LƯU ĐỒ TRIỂN KHAI & BƯỚC TIẾP THEO",
            subtitle="Chốt phương án → Ký hợp đồng → Khởi động dự án M1–M10 / HITL #1",
            bullets=[
                "1. Xác nhận phạm vi, tiêu chuẩn & lựa chọn Phương án 1 hoặc Phương án 2 (Agree Final).",
                "2. Ký kết Hợp đồng tư vấn – chứng nhận & Tạm ứng Đợt 1 (50%).",
                "3. Kích hoạt Dự án M1–M10 và chuyển giao sang quy trình sản xuất bộ tài liệu HITL #1.",
                f"Đầu mối phụ trách: {profile.sales_rep.full_name} | SĐT: {profile.sales_rep.phone} | Email: {profile.sales_rep.email}",
            ],
            chart_key="ROADMAP_FLOW",
            callout=next_callout,
            speaker_notes="Đề nghị Ban Lãnh đạo chốt phương án để khởi động khảo sát ngay trong tuần đầu tiên.",
        ),
    ]

    return SlideDeckProposal(
        deck_title=_nfc(f"Đề xuất Phương án & Phương pháp luận {stds_str} — {profile.company_name}"),
        deck_subtitle=_nfc(f"Phân hạng: {analysis.scale.scale_label_vi} | {opt_label}"),
        slides=slides,
    )


def _offline_parse_copilot(
    session_res: SalesSessionResult,
    msg: str,
    rag_hits: list[dict[str, Any]],
    kb: SalesKnowledgeCatalog,
) -> CopilotRefinementDecision:
    low = msg.lower()
    decision = CopilotRefinementDecision(reply="")
    actions: list[str] = []

    # 1. Option switch
    if any(k in low for k in ["so sánh", "cả 2", "cả hai", "compare_both"]):
        decision.new_selected_option = DeploymentOption.COMPARE_BOTH.value
        actions.append("chuyển sang chế độ So sánh cả 2 Phương án (PA1 & PA2)")
    elif any(k in low for k in ["phương án 1", "pa1", "chuyên sâu", "8 bước"]):
        decision.new_selected_option = DeploymentOption.OPTION_1_INTENSIVE.value
        actions.append("chuyển sang Phương án 1 (Triển khai Chuyên sâu 08 bước)")
    elif any(k in low for k in ["phương án 2", "pa2", "cơ bản", "tinh gọn", "5 bước"]):
        decision.new_selected_option = DeploymentOption.OPTION_2_BASIC.value
        actions.append("chuyển sang Phương án 2 (Triển khai Cơ bản 05 bước)")

    # 2. Add / remove standards
    is_remove_intent = any(k in low for k in ["bỏ ", "xóa ", "gỡ ", "không làm "])
    for kw, full_std in KNOWN_STANDARDS_MAP.items():
        if kw in low:
            if is_remove_intent and any(f"{verb}{kw}" in low or f"{verb}iso {kw}" in low for verb in ["bỏ ", "xóa ", "gỡ "]):
                if full_std not in decision.remove_standards:
                    decision.remove_standards.append(full_std)
                    actions.append(f"gỡ bỏ tiêu chuẩn {full_std}")
            elif any(k in low for k in ["thêm", "bổ sung", "tích hợp", "kèm", "áp dụng", "chọn"]):
                if full_std not in decision.add_standards:
                    decision.add_standards.append(full_std)
                    actions.append(f"bổ sung tiêu chuẩn {full_std}")

    # 3. Combo
    for combo in kb.pricing_data.get("combos", []):
        c_code = str(combo.get("code", "")).lower()
        if c_code and (
            c_code in low
            or (
                "combo" in low
                and (
                    ("qhse" in low and "qhse" in c_code)
                    or (("2 hệ thống" in low or "ims" in low or "tích hợp" in low) and "dual" in c_code)
                    or (("chuyên sâu" in low or "iaf" in low) and "intensive" in c_code)
                    or (("nhỏ" in low or "cơ bản" in low) and "starter" in c_code)
                )
            )
        ):
            decision.new_combo_code = str(combo["code"])
            actions.append(f"áp dụng gói {combo.get('name', combo['code'])}")
            break

    # 4. Discount %
    disc_m = re.search(r"(?:chiết khấu|giảm giá|giảm thêm|ưu đãi|discount)\s*(?:thêm\s*)?(\d+(?:[.,]\d+)?)\s*%", low)
    if disc_m:
        pct = float(disc_m.group(1).replace(",", "."))
        decision.new_extra_discount_percent = min(50.0, max(0.0, pct))
        actions.append(f"áp dụng chiết khấu {decision.new_extra_discount_percent:g}%")

    # 5. Custom mandays
    md_m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:mandays?|ngày công|ngày làm việc)", low)
    if md_m:
        val_md = float(md_m.group(1).replace(",", "."))
        for alias, svc_key in SERVICE_KEY_ALIASES.items():
            if alias in low:
                from src.sales.schemas import MandayOverrideEntry
                decision.manday_overrides.append(MandayOverrideEntry(service_key=svc_key, mandays=val_md))
                actions.append(f"điều chỉnh hạng mục '{alias}' thành {val_md:g} mandays")
                break

    # 5a. Chỉnh đơn giá từng hạng mục & tổng ngân sách mục tiêu (offline rule helper)
    from src.sales.schemas import UnitPriceOverrideEntry

    def _parse_vnd_amount(num_str: str, unit_str: str) -> int:
        val = float(num_str.replace(".", "").replace(",", ".")) if ("," in num_str and "." in num_str) else float(num_str.replace(",", "."))
        u = (unit_str or "").lower()
        if u in ("tr", "triệu", "m"):
            return int(round(val * 1_000_000))
        if u in ("k", "nghìn", "ngàn"):
            return int(round(val * 1_000))
        return int(round(val))

    unit_price_patterns: tuple[tuple[str, str, str], ...] = (
        ("initial_certification_fee", r"(?:phí|giá|đơn giá)\s*(?:đánh giá\s*)?chứng nhận[^\d]{0,18}(\d+(?:[.,]\d+)?)\s*(triệu|tr|k|nghìn|ngàn|vnd|đ)?", "chứng nhận lần đầu"),
        ("system_standardization_fee", r"(?:phí|giá|đơn giá)\s*(?:chuẩn hóa|pa2)[^\d]{0,18}(\d+(?:[.,]\d+)?)\s*(triệu|tr|k|nghìn|ngàn|vnd|đ)?", "chuẩn hóa hệ thống PA2"),
        ("training_retail_rate", r"(?:đơn giá|giá)\s*(?:đào tạo|manday)[^\d]{0,18}(\d+(?:[.,]\d+)?)\s*(triệu|tr|k|nghìn|ngàn|vnd|đ)?", "đơn giá đào tạo/manday"),
        ("layout_consulting", r"(?:phí|giá|đơn giá)\s*layout[^\d]{0,18}(\d+(?:[.,]\d+)?)\s*(triệu|tr|k|nghìn|ngàn|vnd|đ)?", "tư vấn Layout"),
        ("technical_standard_tccs", r"(?:phí|giá|đơn giá)\s*tccs[^\d]{0,18}(\d+(?:[.,]\d+)?)\s*(triệu|tr|k|nghìn|ngàn|vnd|đ)?", "xây dựng TCCS"),
        ("iaf_mark", r"(?:phí|giá|đơn giá)\s*(?:dấu\s*)?iaf[^\d]{0,18}(\d+(?:[.,]\d+)?)\s*(triệu|tr|k|nghìn|ngàn|vnd|đ)?", "dấu IAF"),
    )
    for svc_key, pat, lbl in unit_price_patterns:
        um = re.search(pat, low)
        if um:
            amt = _parse_vnd_amount(um.group(1), um.group(2) or "triệu" if float(um.group(1).replace(",", ".")) < 500 else "")
            if amt >= 0:
                decision.unit_price_overrides.append(UnitPriceOverrideEntry(service_key=svc_key, unit_price_vnd=amt))
                actions.append(f"cập nhật đơn giá {lbl} -> {format_vnd(amt)}")

    tot_m = re.search(r"(?:tổng(?:\s+giá|\s+báo giá|\s+tiền|\s+ngân sách)?|chốt\s+giá|về\s+mức)\s*(?:xuống|còn|là|=|:)?\s*(\d+(?:[.,]\d+)?)\s*(triệu|tr|k|vnd|đ)", low)
    if tot_m and not decision.unit_price_overrides:
        tgt = _parse_vnd_amount(tot_m.group(1), tot_m.group(2))
        if tgt > 0:
            decision.target_total_vnd = tgt
            actions.append(f"đặt mục tiêu tổng ngân sách -> {format_vnd(tgt)}")

    # 5b. TCCS / Conformity / OCOP
    tccs_m = re.search(r"(\d+)\s*(?:bộ|sản phẩm)?\s*(?:tccs|tiêu chuẩn cơ sở)", low)
    if tccs_m:
        decision.tccs_product_count = int(tccs_m.group(1))
        actions.append(f"cập nhật xây dựng {decision.tccs_product_count} bộ Tiêu chuẩn Cơ sở (TCCS)")
    elif ("tccs" in low or "tiêu chuẩn cơ sở" in low) and not is_remove_intent:
        decision.tccs_product_count = 1
        actions.append("thêm dịch vụ Xây dựng Tiêu chuẩn Cơ sở (1 bộ TCCS)")

    conf_m = re.search(r"(\d+)\s*(?:nhóm|sản phẩm|lô)?\s*(?:hợp quy|qcvn|hợp chuẩn)", low)
    if conf_m:
        decision.conformity_product_groups = int(conf_m.group(1))
        actions.append(f"cập nhật Chứng nhận Hợp quy/Hợp chuẩn cho {decision.conformity_product_groups} nhóm sản phẩm")

    ocop_m = re.search(r"(\d+)\s*(?:sản phẩm|sp|hồ sơ)?\s*ocop", low)
    if ocop_m:
        decision.ocop_product_count = int(ocop_m.group(1))
        actions.append(f"cập nhật {decision.ocop_product_count} sản phẩm OCOP")

    # 5c. Currency
    if ("song ngữ" in low or ("vnd" in low and "usd" in low)) and any(k in low for k in ["usd", "đô", "tiền tệ", "quy đổi"]):
        decision.new_display_currency = "BOTH"
        actions.append("chuyển Báo giá sang song ngữ VND + USD (tỷ giá Vietcombank)")
    elif any(k in low for k in ["sang usd", "bằng usd", "đổi usd", "quy đổi usd", "tiền đô"]):
        decision.new_display_currency = "USD"
        actions.append("quy đổi Báo giá sang USD theo tỷ giá Vietcombank")
    elif any(k in low for k in ["sang vnd", "về vnd", "bằng vnd", "tiền việt"]):
        decision.new_display_currency = "VND"
        actions.append("chuyển Báo giá về VND")

    # 5d. IAF mark
    if "iaf" in low and "combo" not in low:
        if any(k in low for k in ["không lấy", "bỏ dấu", "bỏ iaf", "không cần", "không dùng", "tắt iaf", "hủy iaf", "khong lay", "bo iaf"]):
            decision.include_iaf_mark = False
            actions.append("bỏ tùy chọn dấu Công nhận quốc tế IAF (0 VND)")
        elif any(k in low for k in ["có lấy", "lấy dấu", "thêm dấu", "thêm iaf", "đăng ký iaf", "chọn dấu", "chọn iaf", "dùng dấu", "bổ sung iaf", "có iaf", "bật iaf"]):
            decision.include_iaf_mark = True
            actions.append("bật tùy chọn đăng ký dấu Công nhận quốc tế IAF")

    # 5e. Multi-site audit sites count
    site_set_m = re.search(r"(?:thành|có|tổng|là)\s*(\d+)\s*(?:địa điểm|cơ sở|chi nhánh|nhà máy|xưởng)\s*(?:đánh giá)?", low)
    site_add_m = re.search(r"(?:thêm|bổ sung)\s*(\d+)\s*(?:địa điểm|cơ sở|chi nhánh|nhà máy|xưởng)\s*(?:đánh giá)?", low)
    if site_add_m and "địa điểm" in low:
        add_n = int(site_add_m.group(1))
        cur_n = int(session_res.pricing_config.audit_sites_count_override or session_res.customer_profile.audit_sites_count or 1)
        decision.audit_sites_count = cur_n + add_n
        actions.append(f"bổ sung thêm {add_n} địa điểm đánh giá (tổng {decision.audit_sites_count} địa điểm)")
    elif site_set_m and "địa điểm" in low:
        decision.audit_sites_count = max(1, int(site_set_m.group(1)))
        actions.append(f"cập nhật tổng số địa điểm đánh giá thành {decision.audit_sites_count} địa điểm")

    # 5f. Farming area Ha
    ha_m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:ha|hecta|héc[- ]?ta)\b", low)
    if ha_m:
        ha_val = float(ha_m.group(1).replace(",", "."))
        decision.farming_area_ha = ha_val
        ha_txt = f"{ha_val:g}".replace(".", ",")
        actions.append(f"cập nhật diện tích vùng trồng/nuôi thành {ha_txt} ha và phân hạng lại quy mô")

    # 5g. Trainee cert counts
    aw_m = re.search(
        r"(?:nhận thức(?:\s*chung)?[^\d]{0,25}(\d+)\s*(?:người|hv|học viên|nhân sự|chứng chỉ|cc)?)|(?:(\d+)\s*(?:người|hv|học viên|nhân sự|chứng chỉ|cc)\s*(?:đào tạo\s*)?nhận thức)",
        low,
    )
    if aw_m:
        aw_n = int(aw_m.group(1) or aw_m.group(2))
        decision.awareness_cert_trainees = max(0, aw_n)
        actions.append(f"cập nhật {aw_n} học viên cấp Chứng chỉ Đào tạo Nhận thức chung")

    ia_m = re.search(
        r"(?:(?:đánh giá nội bộ|đgnb)[^\d]{0,25}(\d+)\s*(?:người|hv|học viên|nhân sự|chứng chỉ|cc)?)|(?:(\d+)\s*(?:người|hv|học viên|nhân sự|chứng chỉ|cc)\s*(?:đào tạo\s*)?(?:đánh giá nội bộ|đgnb))",
        low,
    )
    if ia_m:
        ia_n = int(ia_m.group(1) or ia_m.group(2))
        decision.internal_audit_cert_trainees = max(0, ia_n)
        actions.append(f"cập nhật {ia_n} học viên cấp Chứng chỉ Đánh giá nội bộ")

    # 5h. Layout consulting
    if any(k in low for k in ["layout", "bố trí xưởng", "bố trí kho", "mặt bằng xưởng", "mặt bằng kho"]):
        if any(k in low for k in ["bỏ ", "gỡ ", "xóa ", "không cần", "không lấy", "tắt ", "hủy "]):
            decision.include_layout_consulting = False
            actions.append("gỡ bỏ gói Tư vấn bố trí Layout xưởng/kho")
        else:
            decision.include_layout_consulting = True
            lay_m = re.search(r"(\d+)\s*(?:xưởng|kho|cơ sở|nhà máy|layout)", low)
            if lay_m:
                decision.layout_facility_count = max(1, int(lay_m.group(1)))
                actions.append(f"bổ sung gói Tư vấn bố trí Layout cho {decision.layout_facility_count} xưởng/kho")
            else:
                actions.append("bổ sung gói Tư vấn bố trí Layout xưởng/kho (5.000.000 VND/cơ sở)")

    # 5i. Pricing note
    note_m = re.search(r"(?:ghi chú(?: báo giá| ưu đãi)?)\s*[:\-]\s*(.+)", msg, flags=re.IGNORECASE)
    if note_m:
        decision.pricing_note = _nfc(note_m.group(1))
        actions.append("cập nhật ghi chú báo giá")

    # 6. Memory facts extraction
    memory_triggers = [
        "ghi nhớ", "nhớ giúp", "lưu ý", "khách yêu cầu", "khách cần", "khách muốn",
        "hạn chót", "deadline", "ngân sách", "xuất khẩu", "siêu thị", "đấu thầu", "ưu tiên",
    ]
    if any(t in low for t in memory_triggers):
        decision.extracted_memory_facts.append(msg)
        decision.custom_objective_note = msg
        actions.append("lưu chi tiết này vào Bộ nhớ dài hạn của khách hàng")

    # 7. Reply generation
    if not actions:
        mem_hits = [
            h
            for h in rag_hits
            if str(h.get("source_type", "")).startswith(("MEMORY_FACT", "CRM_SESSION", "PRICING_KB", "RAG_DOC:"))
        ]
        if mem_hits:
            snippets = "\n".join(f"• [{_nfc(h.get('title') or 'RAG')}]: {_nfc(h.get('content', ''))[:200]}" for h in mem_hits[:4])
            decision.reply = _nfc(
                f"Đã tra cứu Bộ nhớ & Tri thức cho **{session_res.customer_profile.company_name}**:\n{snippets}\n\n"
                "Bạn có thể nhắn lệnh điều chỉnh trực tiếp (ví dụ: *“Đổi sang PA1”*, *“Thêm ISO 14001”*, *“Chiết khấu 5%”*, hoặc *“Bật dấu IAF”*)."
            )
        else:
            if len(msg) >= 15:
                decision.extracted_memory_facts.append(msg)
            decision.reply = _nfc(
                f"Đã ghi nhận trao đổi cho phiên **{session_res.session_id}** ({session_res.customer_profile.company_name}): {msg}. "
                "Bạn có thể yêu cầu đổi phương án PA1/PA2, thêm/bớt tiêu chuẩn, chỉnh chiết khấu %, bật/tắt dấu IAF hoặc tư vấn Layout."
            )
    else:
        decision.reply = _nfc(
            f"Đã cập nhật bản Demo cho **{session_res.customer_profile.company_name}**: "
            + "; ".join(actions)
            + ". Hệ thống đã tự động tính lại Báo giá, cập nhật Phương pháp luận & Slide, và lưu phiên bản chỉnh sửa mới."
        )
    return decision


def parse_copilot_decision(
    session_res: SalesSessionResult,
    user_message: str,
    *,
    rag_hits: list[dict[str, Any]] | None = None,
    llm_bridge: SalesLLMBridge | None = None,
    router: Any = None,
    catalog: SalesKnowledgeCatalog | None = None,
) -> tuple[CopilotRefinementDecision, str, str, str]:
    """Parse Sales refinement message into `CopilotRefinementDecision` (live LLM or offline fallback)."""
    kb = catalog or get_sales_knowledge_catalog()
    hits = list(rag_hits or [])
    msg_nfc = _nfc(user_message)
    bridge = llm_bridge or (SalesLLMBridge(router=router) if router is not None else None)

    if bridge is not None and bridge.is_live_llm:
        try:
            rag_block = "\n".join(
                f"- {sanitize_client_facing_text(str(h.get('content') or ''))[:380]}"
                for h in hits[:6]
                if str(h.get("content") or "").strip()
            )
            history_block = "\n".join(
                f"{m.role.upper()}: {m.content}" for m in session_res.chat_history[-12:]
            )
            combos_json = json.dumps(kb.pricing_data.get("combos", []), ensure_ascii=False)
            kb_context = kb.build_llm_knowledge_context()
            quot_summary = session_res.quotation.model_dump_json(ensure_ascii=False) if session_res.quotation else "Chưa có báo giá"
            stds_cur = session_res.roadmap.selected_standards if session_res.roadmap else session_res.analysis.recommended_standards
            sys_prompt = (
                "Bạn là Chuyên gia Tư vấn & Sales Copilot cấp cao về hệ thống ISO, NSCL, Hợp chuẩn/Hợp quy QCVN, TCCS, VietGAP/Hữu cơ/OCOP và bố trí mặt bằng Layout.\n"
                "Hãy đọc kỹ tin nhắn Sales và trả về JSON có cấu trúc `CopilotRefinementDecision` để cập nhật ĐỒNG BỘ cả Báo giá, Phương pháp luận, Lộ trình và Slide Deck.\n\n"
                "NGUYÊN TẮC CỐT LÕI:\n"
                "1. CHỈNH GIÁ: Nếu Sales yêu cầu chỉnh đơn giá từng hạng mục (VD: phí chứng nhận, đơn giá đào tạo/manday, phí Layout, TCCS, dấu IAF, phí chuẩn hóa PA2, phí giám sát) -> điền `unit_price_overrides` với đúng `service_key`. "
                "Nếu Sales yêu cầu chốt tổng ngân sách mục tiêu (VD: 'giảm tổng xuống 45 triệu') -> điền `target_total_vnd`. "
                "Nếu Sales yêu cầu % giảm giá -> điền `new_extra_discount_percent`.\n"
                "2. VIẾT LẠI / BỔ SUNG PHƯƠNG PHÁP LUẬN: Nếu Sales yêu cầu viết lại tóm tắt -> điền `rewrite_executive_summary`. "
                "Nếu yêu cầu bổ sung mục mới (VD: chi tiết bố trí Layout, kế hoạch TCCS/QCVN, cam kết tiến độ, phạm vi loại trừ) -> điền `upsert_methodology_sections`. "
                "Nếu yêu cầu thêm mục tiêu/tài liệu/điểm nhấn/điều khoản thanh toán -> điền `add_objectives`, `add_documents`, `add_highlights`, `custom_payment_terms`. "
                "Nếu yêu cầu viết lại để Sales xem trước -> trình bày rõ ràng bản viết lại ngay trong `reply`!\n"
                "3. GIỮ SẠCH TÀI LIỆU KHÁCH HÀNG: TUYỆT ĐỐI KHÔNG nhắc tới từ 'RAG', 'kho tri thức', 'kb_', 'Agent', 'SK-', 'FTS5', tên file (.pdf/.md) hoặc mã nhóm kỹ thuật nội bộ trong mọi nội dung gửi khách.\n"
                "4. GHI NHỚ: Nếu Sales chia sẻ thông tin quan trọng về khách hàng (ngân sách, hạn chót, xuất khẩu, ưu tiên), trích xuất vào `extracted_memory_facts`.\n"
                f"Danh mục Combo: {combos_json}\n{kb_context}\n<domain_expertise_context>\n{rag_block}\n</domain_expertise_context>"
            )
            usr_prompt = (
                f"Khách hàng: {session_res.customer_profile.company_name} (MST: {session_res.customer_profile.tax_code})\n"
                f"Phạm vi: {session_res.customer_profile.business_scope}\n"
                f"Phương án hiện tại: {session_res.selected_option.value}\n"
                f"Tiêu chuẩn hiện tại: {stds_cur}\n"
                f"Cấu hình giá: {session_res.pricing_config.model_dump_json(ensure_ascii=False)}\n"
                f"Báo giá hiện tại: {quot_summary[:1800]}\n"
                f"Lịch sử gần đây:\n{history_block}\n\n"
                f"Tin nhắn mới của Sales: {msg_nfc}"
            )
            dec = bridge.generate_structured(
                prompt=usr_prompt,
                response_schema=CopilotRefinementDecision,
                system_instruction=sys_prompt,
                tier="sales_deep_reasoning",
            )
            if dec is not None:
                dec.reply = _nfc(dec.reply)
                return (
                    dec,
                    bridge.last_provider_used or bridge.provider,
                    bridge.last_model_used or bridge.summary().get("deep_reasoning", ""),
                    "",
                )
        except Exception as exc:
            logger.warning("Sales copilot LLM fallback deterministic: %s", exc)
            dec = _offline_parse_copilot(session_res, msg_nfc, hits, kb)
            return dec, "offline_fallback", "offline-rule-engine", str(exc)

    dec = _offline_parse_copilot(session_res, msg_nfc, hits, kb)
    return dec, "mock", "offline-rule-engine", ""


def apply_copilot_decision(
    session_res: SalesSessionResult,
    decision: CopilotRefinementDecision,
    principal: AuthPrincipal,
) -> tuple[list[str], dict[str, Any]]:
    """Apply `CopilotRefinementDecision` mutations onto `SalesSessionResult` and evaluate RBAC discount cap."""
    applied_changes: list[str] = []
    p_cfg = session_res.pricing_config
    prof = session_res.customer_profile

    if decision.new_selected_option:
        try:
            new_opt = DeploymentOption(decision.new_selected_option)
            if new_opt != session_res.selected_option:
                session_res.selected_option = new_opt
                applied_changes.append(f"Đổi phương án -> {new_opt.value}")
        except ValueError as exc:
            logger.debug("Bỏ qua giá trị new_selected_option không hợp lệ (%s): %s", decision.new_selected_option, exc)

    cur_stds = list(
        (session_res.roadmap.selected_standards if session_res.roadmap and session_res.roadmap.selected_standards else None)
        or session_res.analysis.recommended_standards
    )
    for s in decision.add_standards:
        clean_s = _nfc(s)
        if clean_s and clean_s not in cur_stds:
            cur_stds.append(clean_s)
            applied_changes.append(f"Thêm tiêu chuẩn {clean_s}")
    for s in decision.remove_standards:
        clean_s = _nfc(s)
        if clean_s in cur_stds and len(cur_stds) > 1:
            cur_stds.remove(clean_s)
            applied_changes.append(f"Gỡ tiêu chuẩn {clean_s}")
    session_res.analysis.recommended_standards = cur_stds
    if session_res.roadmap is not None:
        session_res.roadmap.selected_standards = list(cur_stds)

    if decision.new_combo_code:
        p_cfg.combo_code = _nfc(decision.new_combo_code)
        session_res.analysis.combo_code = p_cfg.combo_code
        applied_changes.append(f"Áp dụng Combo {p_cfg.combo_code}")

    if decision.new_extra_discount_percent is not None:
        p_cfg.discount_pct = min(50.0, max(0.0, float(decision.new_extra_discount_percent)))
        applied_changes.append(f"Chiết khấu bổ sung {p_cfg.discount_pct:g}%")

    if decision.manday_overrides:
        for entry in decision.manday_overrides:
            if entry.service_key and entry.mandays > 0:
                p_cfg.custom_mandays_overrides[str(entry.service_key)] = float(entry.mandays)
        applied_changes.append(
            f"Cập nhật mandays: { {e.service_key: e.mandays for e in decision.manday_overrides} }"
        )

    if decision.unit_price_overrides:
        for entry in decision.unit_price_overrides:
            if entry.service_key and entry.unit_price_vnd >= 0:
                p_cfg.custom_unit_price_overrides[str(entry.service_key)] = int(entry.unit_price_vnd)
                applied_changes.append(f"Cập nhật đơn giá {entry.service_key} -> {format_vnd(entry.unit_price_vnd)}")

    if decision.target_total_vnd is not None and decision.target_total_vnd > 0 and session_res.quotation is not None:
        base_totals = (
            session_res.quotation.option_2_totals
            if session_res.selected_option == DeploymentOption.OPTION_2_BASIC
            else session_res.quotation.option_1_totals
        )
        if base_totals and base_totals.subtotal_vnd > 0:
            vat_mult = (1.0 + float(p_cfg.vat_rate or 0.05)) if p_cfg.include_vat else 1.0
            target_before_vat = float(decision.target_total_vnd) / max(1.0, vat_mult)
            combo_pct = float(base_totals.combo_discount_percent or 0.0)
            needed_total_pct = max(0.0, (1.0 - (target_before_vat / float(base_totals.subtotal_vnd))) * 100.0)
            needed_extra_pct = round(min(50.0, max(0.0, needed_total_pct - combo_pct)), 2)
            p_cfg.discount_pct = needed_extra_pct
            applied_changes.append(
                f"Điều chỉnh chiết khấu mục tiêu {needed_extra_pct:g}% để hướng tới tổng {format_vnd(decision.target_total_vnd)}"
            )

    if decision.tccs_product_count is not None:
        p_cfg.tccs_product_count = max(0, int(decision.tccs_product_count))
        prof.tccs_product_count = p_cfg.tccs_product_count
        applied_changes.append(f"Xây dựng {p_cfg.tccs_product_count} bộ Tiêu chuẩn Cơ sở (TCCS)")

    if decision.conformity_product_groups is not None:
        p_cfg.conformity_product_groups = max(0, int(decision.conformity_product_groups))
        prof.conformity_product_groups = p_cfg.conformity_product_groups
        applied_changes.append(f"Chứng nhận Hợp quy/Hợp chuẩn ({p_cfg.conformity_product_groups} nhóm SP)")

    if decision.ocop_product_count is not None:
        p_cfg.ocop_product_count = max(0, int(decision.ocop_product_count))
        prof.ocop_product_count = p_cfg.ocop_product_count
        applied_changes.append(f"Cập nhật {p_cfg.ocop_product_count} sản phẩm OCOP")

    if decision.new_display_currency in ("VND", "USD", "BOTH"):
        p_cfg.currency_mode = decision.new_display_currency  # type: ignore[assignment]
        applied_changes.append(f"Đổi tiền tệ Báo giá -> {decision.new_display_currency}")

    if decision.include_iaf_mark is not None:
        p_cfg.include_iaf_mark = bool(decision.include_iaf_mark)
        prof.include_iaf_mark = bool(decision.include_iaf_mark)
        applied_changes.append(
            "Bật dấu Công nhận quốc tế IAF" if decision.include_iaf_mark else "Tắt dấu Công nhận quốc tế IAF (0 VND)"
        )

    if decision.audit_sites_count is not None:
        sites_n = max(1, int(decision.audit_sites_count))
        p_cfg.audit_sites_count_override = sites_n
        prof.audit_sites_count = sites_n
        applied_changes.append(f"Cập nhật số địa điểm đánh giá -> {sites_n} địa điểm")

    if decision.farming_area_ha is not None:
        prof.farming_area_ha = float(decision.farming_area_ha)
        from src.sales.agents.intake_and_classifier import run_classifier_agent

        reclassified = run_classifier_agent(prof)
        reclassified.recommended_standards = list(cur_stds)
        reclassified.combo_code = p_cfg.combo_code
        session_res.analysis = reclassified
        ha_txt = f"{decision.farming_area_ha:g}".replace(".", ",")
        applied_changes.append(f"Cập nhật diện tích vùng trồng/nuôi -> {ha_txt} ha ({reclassified.scale.scale_label_vi})")

    if decision.awareness_cert_trainees is not None:
        aw_n = max(0, int(decision.awareness_cert_trainees))
        p_cfg.awareness_cert_trainees = aw_n
        prof.awareness_cert_trainees = aw_n
        applied_changes.append(f"Cấp CC Đào tạo Nhận thức chung -> {aw_n} học viên")

    if decision.internal_audit_cert_trainees is not None:
        ia_n = max(0, int(decision.internal_audit_cert_trainees))
        p_cfg.internal_audit_cert_trainees = ia_n
        prof.internal_audit_cert_trainees = ia_n
        applied_changes.append(f"Cấp CC Đánh giá nội bộ -> {ia_n} học viên")

    if decision.include_layout_consulting is not None:
        p_cfg.include_layout_consulting = bool(decision.include_layout_consulting)
        prof.include_layout_consulting = bool(decision.include_layout_consulting)
        if decision.layout_facility_count is not None:
            fac_n = max(1, int(decision.layout_facility_count))
            p_cfg.layout_facility_count = fac_n
            prof.layout_facility_count = fac_n
        applied_changes.append(
            f"Bật gói Tư vấn bố trí Layout ({prof.layout_facility_count} cơ sở)"
            if decision.include_layout_consulting
            else "Gỡ gói Tư vấn bố trí Layout"
        )
    elif decision.layout_facility_count is not None:
        fac_n = max(1, int(decision.layout_facility_count))
        p_cfg.include_layout_consulting = True
        prof.include_layout_consulting = True
        p_cfg.layout_facility_count = fac_n
        prof.layout_facility_count = fac_n
        applied_changes.append(f"Cập nhật Tư vấn bố trí Layout -> {fac_n} cơ sở")

    if decision.pricing_note:
        p_cfg.custom_note = _nfc(decision.pricing_note)
        applied_changes.append("Cập nhật ghi chú báo giá")

    if decision.custom_objective_note:
        p_cfg.custom_objective_note = sanitize_client_facing_text(decision.custom_objective_note)

    if decision.rewrite_executive_summary:
        p_cfg.custom_executive_summary = sanitize_client_facing_text(decision.rewrite_executive_summary)
        applied_changes.append("Viết lại Tóm tắt điều hành Phương pháp luận")

    for obj_s in decision.add_objectives:
        co = sanitize_client_facing_text(obj_s)
        if co and co not in p_cfg.custom_objectives_additions:
            p_cfg.custom_objectives_additions.append(co)
            applied_changes.append(f"Bổ sung mục tiêu dự án: {co[:60]}")

    for doc_s in decision.add_documents:
        cd = sanitize_client_facing_text(doc_s)
        if cd and cd not in p_cfg.custom_documents_additions:
            p_cfg.custom_documents_additions.append(cd)
            applied_changes.append(f"Bổ sung tài liệu dự kiến: {cd[:60]}")

    for hi_s in decision.add_highlights:
        ch = sanitize_client_facing_text(hi_s)
        if ch and ch not in p_cfg.custom_highlights_additions:
            p_cfg.custom_highlights_additions.append(ch)
            applied_changes.append(f"Bổ sung điểm nhấn Phương pháp luận: {ch[:60]}")

    if decision.remove_methodology_section_titles:
        rm_low = {t.strip().lower() for t in decision.remove_methodology_section_titles if t.strip()}
        before_n = len(p_cfg.custom_methodology_sections)
        p_cfg.custom_methodology_sections = [
            sec for sec in p_cfg.custom_methodology_sections if sec.title.strip().lower() not in rm_low
        ]
        if len(p_cfg.custom_methodology_sections) < before_n:
            applied_changes.append(f"Gỡ {before_n - len(p_cfg.custom_methodology_sections)} mục Phương pháp luận tùy chỉnh")

    for sec in decision.upsert_methodology_sections:
        ct = sanitize_client_facing_text(sec.title)
        cc = sanitize_client_facing_text(sec.content_md)
        if not ct or not cc:
            continue
        sid = sec.section_id or re.sub(r"[^a-z0-9]+", "_", ct.lower()).strip("_")[:32]
        clean_sec = CustomMethodologySection(section_id=sid, title=ct, content_md=cc, placement=sec.placement)
        replaced = False
        for i_s, existing_s in enumerate(p_cfg.custom_methodology_sections):
            if existing_s.section_id == sid or existing_s.title.strip().lower() == ct.lower():
                p_cfg.custom_methodology_sections[i_s] = clean_sec
                replaced = True
                break
        if not replaced:
            p_cfg.custom_methodology_sections.append(clean_sec)
        applied_changes.append(f"{'Cập nhật' if replaced else 'Bổ sung'} mục Phương pháp luận: {ct}")

    if decision.custom_payment_terms:
        clean_terms = [sanitize_client_facing_text(t) for t in decision.custom_payment_terms if sanitize_client_facing_text(t)]
        if clean_terms:
            p_cfg.custom_payment_terms = clean_terms
            applied_changes.append("Cập nhật điều khoản thanh toán trên Báo giá")

    if decision.methodology_instruction:
        inst_c = _nfc(decision.methodology_instruction)
        if inst_c and inst_c not in p_cfg.custom_user_instructions:
            p_cfg.custom_user_instructions.append(inst_c)
            applied_changes.append("Lưu chỉ dẫn biên soạn Phương pháp luận xuyên suốt")

    policy = evaluate_discount_policy(principal, p_cfg.discount_pct)
    return applied_changes, policy


def _build_minimal_session_for_copilot(session_data: dict[str, Any]) -> SalesSessionResult:
    """Construct a valid `SalesSessionResult` when legacy callers pass minimal session dicts."""
    payload = session_data.get("payload")
    if isinstance(payload, dict) and payload.get("customer_profile") and payload.get("analysis"):
        return SalesSessionResult.model_validate(payload)

    from src.sales.schemas import ScaleClassification

    cname = _nfc(session_data.get("company_name") or session_data.get("company_key") or "Khách hàng")
    prof = NormalizedCustomerProfile(company_name=cname)
    scale = ScaleClassification(scale_tier=ScaleTier.SMALL, scale_label_vi="Quy mô Nhỏ")
    analysis = IndustryAnalysis(
        scale=scale,
        primary_group_key="co_ban",
        primary_group_name_vi="Sản xuất, Cơ khí & Dịch vụ cơ bản",
        recommended_standards=["ISO 9001:2015"],
    )
    return SalesSessionResult(
        session_id=str(session_data.get("session_id") or "SAL-COPILOT"),
        company_key=str(session_data.get("company_key") or "MST-UNKNOWN"),
        owner_id=str(session_data.get("owner_id") or "admin"),
        customer_profile=prof,
        analysis=analysis,
        product_codes=ProductCodeScanResult(),
    )


def run_copilot_agent(
    repo: SalesRepository,
    principal: AuthPrincipal,
    session_data: dict[str, Any],
    user_message: str,
    *,
    router: Any = None,
    llm_bridge: SalesLLMBridge | None = None,
    rag_hits: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Handle Sales refinement chat with PII guardrails, structured Copilot mutations & memory persistence."""
    gr = check_user_input_guardrails(user_message)
    if not gr.allowed:
        return {
            "ok": False,
            "blocked": True,
            "reply": gr.blocked_reason,
            "memory_saved": False,
            "applied_changes": [],
            "extracted_memories": [],
        }

    clean = _nfc(gr.sanitized_text)
    session_res = _build_minimal_session_for_copilot(session_data)
    ckey = str(session_res.company_key or session_data.get("company_key") or "MST-UNKNOWN")
    cname = str(session_res.customer_profile.company_name or session_data.get("company_name") or ckey)

    decision, prov_used, model_used, fallback_warn = parse_copilot_decision(
        session_res,
        clean,
        rag_hits=rag_hits,
        llm_bridge=llm_bridge,
        router=router,
    )
    applied_changes, policy = apply_copilot_decision(session_res, decision, principal)

    saved = False
    saved_memories: list[str] = []
    for fact in decision.extracted_memory_facts:
        clean_f = _nfc(fact)
        if clean_f and repo.save_sales_memory_fact(
            principal,
            client_key=ckey,
            company_name=cname,
            fact=clean_f[:320],
            source_stage="sales",
            category="PREFERENCE",
            session_id=session_res.session_id,
            source="sales_chat",
        ):
            saved = True
            saved_memories.append(clean_f[:320])

    if not saved and len(clean) >= 20 and any(
        k in clean.lower() for k in ("ưu tiên", "yêu cầu", "ngân sách", "thời hạn", "gấp", "chiết khấu", "địa điểm")
    ):
        if repo.save_sales_memory_fact(
            principal,
            client_key=ckey,
            company_name=cname,
            fact=clean[:280],
            source_stage="sales",
            category="PREFERENCE",
            session_id=session_res.session_id,
            source="sales_chat",
        ):
            saved = True
            saved_memories.append(clean[:280])

    return {
        "ok": True,
        "blocked": False,
        "reply": decision.reply,
        "warnings": gr.warnings,
        "pii_masked_count": gr.pii_masked_count,
        "memory_saved": saved,
        "extracted_memories": saved_memories,
        "applied_changes": applied_changes,
        "discount_policy": policy,
        "decision": decision.model_dump(),
        "mutated_session": session_res.model_dump(),
        "llm_provider_used": prov_used,
        "llm_model_used": model_used,
        "llm_fallback_warning": fallback_warn,
    }
