"""Sales document exporters: Methodology (MD/HTML/DOCX), Quotation (MD/HTML/DOCX), Interactive Deck (HTML/PPTX), 3 SVG+PNG charts, preview renderer, and PDCA QC 8/8."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
import html
import io
import logging
from pathlib import Path
import re
from typing import Any

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

from src.core.settings import get_settings
from src.sales.exchange_rate import format_currency_display, format_usd, format_vnd
from src.sales.exporters.methodology_charts import (
    build_all_methodology_charts_png,
    build_all_methodology_charts_svg,
    generate_methodology_chart_pngs,
    generate_methodology_charts,
)
from src.sales.exporters.tcvn6909 import normalize_nfc, run_pdca_qc_gate, sanitize_client_facing_text
from src.sales.pricing_calculator import load_pricing_catalog
from src.sales.schemas import (
    DeploymentOption,
    IndustryAnalysis,
    MethodologyRoadmap,
    NormalizedCustomerProfile,
    ProductCodeScanResult,
    QCGateReport,
    QuotationProposal,
    SlideDeckProposal,
    SlideItem,
)

logger = logging.getLogger("iso_agent.sales_exporters")

NAVY = RGBColor(0x0B, 0x3D, 0x91)
NAVY_DARK = RGBColor(0x07, 0x26, 0x5C)
TEAL = RGBColor(0x0F, 0x76, 0x6E)
AMBER = RGBColor(0xB4, 0x53, 0x09)
DARK = RGBColor(0x11, 0x11, 0x11)
SLATE = RGBColor(0x1E, 0x29, 0x3B)
MUTED = RGBColor(0x47, 0x55, 0x69)
ALERT_RED = RGBColor(0x99, 0x1B, 0x1B)


@dataclass(frozen=True)
class _OrgIdentity:
    org_name: str
    org_short_name: str
    org_slogan: str
    org_address: str
    org_hotline: str
    org_email: str
    org_website: str
    org_logo_path: str


def _pick_brand_field(
    brand: dict[str, Any],
    brand_key: str,
    cfg: Any,
    cfg_attr: str,
    default: str,
) -> str:
    val = brand.get(brand_key)
    if val:
        return normalize_nfc(str(val))
    cfg_val = getattr(cfg, cfg_attr, "")
    return normalize_nfc(str(cfg_val or default))


def _apply_jv_suffix(name: str, is_joint_venture: bool, partner_org_name: str) -> str:
    if is_joint_venture and partner_org_name:
        return f"{name} (LIÊN DANH {normalize_nfc(partner_org_name)})"
    return name


def _get_org_identity(
    settings: Any | None = None,
    *,
    org_code: str = "",
    org_name: str = "",
    partner_org_name: str = "",
    is_joint_venture: bool = False,
    branding: dict[str, Any] | None = None,
) -> _OrgIdentity:
    cfg = settings or get_settings()
    clean_code = normalize_nfc(org_code).upper()
    brand = branding if isinstance(branding, dict) else {}
    is_custom = bool(clean_code and clean_code != "ISOCERT")
    default_name = (
        normalize_nfc(org_name or clean_code)
        if is_custom
        else "CÔNG TY CỔ PHẦN CHỨNG NHẬN VÀ GIÁM ĐỊNH QUỐC TẾ ISOCERT — CHI NHÁNH HỒ CHÍ MINH"
    )
    disp_name = _apply_jv_suffix(
        _pick_brand_field(brand, "display_name", cfg, "" if is_custom else "org_name", default_name),
        is_joint_venture,
        partner_org_name,
    )
    default_short = clean_code if is_custom else "ISOCERT HCM"
    default_slogan = f"{default_name} — ĐỒNG HÀNH PHÁT TRIỂN BỀN VỮNG" if is_custom else "ISOCERT — HÀI HÒA CÙNG THỊNH VƯỢNG"
    return _OrgIdentity(
        org_name=disp_name,
        org_short_name=_pick_brand_field(brand, "short_name", cfg, "" if is_custom else "org_short_name", default_short),
        org_slogan=_pick_brand_field(brand, "slogan", cfg, "" if is_custom else "org_slogan", default_slogan),
        org_address=_pick_brand_field(brand, "address", cfg, "org_address", "" if is_custom else "16 Đường số 1, Khu Dân cư Cityland, Phường Gò Vấp, TP. HCM"),
        org_hotline=_pick_brand_field(brand, "hotline", cfg, "org_hotline", "" if is_custom else "0976 389 199"),
        org_email=_pick_brand_field(brand, "email", cfg, "org_email", "" if is_custom else "contacts@isocert.org.vn"),
        org_website=_pick_brand_field(brand, "website", cfg, "org_website", "" if is_custom else "isocert.org.vn"),
        org_logo_path=str(brand.get("logo_path") or ("" if is_custom else getattr(cfg, "org_logo_path", "")) or ""),
    )


def _safe_out_path(out_dir: Path, filename: str) -> Path:
    base = out_dir.resolve()
    safe_name = Path(filename).name
    target = (base / safe_name).resolve()
    if not target.is_relative_to(base):
        raise ValueError(f"Đường dẫn xuất tệp vượt khỏi thư mục đích: {target}")
    return target


def _fmt_duration_vi(val: Any) -> str:
    if isinstance(val, int):
        return f"{val} tuần"
    s = str(val or "").strip()
    return s or "8 – 12 tuần"


def _format_ban_iso(ban_iso: Any) -> str:
    if isinstance(ban_iso, dict):
        for k in ("summary", "recommendation", "description", "structure", "note"):
            if ban_iso.get(k):
                return normalize_nfc(str(ban_iso[k]))
        if ban_iso:
            return normalize_nfc("; ".join(f"{k}: {v}" for k, v in ban_iso.items()))
    elif isinstance(ban_iso, str) and ban_iso.strip():
        return normalize_nfc(ban_iso.strip())
    return "Thành lập Ban ISO gồm đại diện Ban Lãnh đạo, phụ trách chất lượng/kỹ thuật và đầu mối các phòng ban liên quan."


def _option_checkbox_line(selected: DeploymentOption) -> str:
    opt1 = "[x]" if selected in (DeploymentOption.OPTION_1_INTENSIVE, DeploymentOption.COMPARE_BOTH) else "[ ]"
    opt2 = "[x]" if selected in (DeploymentOption.OPTION_2_BASIC, DeploymentOption.COMPARE_BOTH) else "[ ]"
    return f"`{opt1}` Phương án 1: Triển khai Chuyên sâu | `{opt2}` Phương án 2: Triển khai Cơ bản"


def _resolve_roadmap_context(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    roadmap: MethodologyRoadmap,
) -> dict[str, Any]:
    standards = list(roadmap.selected_standards or analysis.recommended_standards or ["ISO 9001:2015"])
    standards_str = " / ".join(standards)
    project_code = roadmap.project_code or f"ISOCERT-PPL-{datetime.now().strftime('%Y%m%d')}"
    issue_date = roadmap.issue_date or datetime.now().strftime("%d/%m/%Y")
    exec_summary = roadmap.executive_summary or roadmap.summary_vi or (
        f"Lộ trình triển khai {standards_str} được thiết kế chuyên biệt cho {profile.company_name} "
        f"theo mô hình PDCA, bảo đảm tách bạch giữa Đào tạo hướng dẫn và Đánh giá chứng nhận."
    )
    objectives = roadmap.tailored_objectives or [
        f"Chuẩn hóa hệ thống quản lý chất lượng và quy trình vận hành theo {standards_str} phù hợp quy mô {analysis.scale.scale_label_vi}.",
        "Đào tạo đội ngũ nhân sự nắm vững yêu cầu tiêu chuẩn, chủ động vận hành và lưu giữ đầy đủ hồ sơ minh chứng.",
        "Hoàn tất đánh giá chứng nhận 02 giai đoạn, đạt Giấy chứng nhận hiệu lực 03 năm và duy trì giám sát thường niên.",
    ]
    depts = roadmap.participating_departments or analysis.participating_departments or [
        "Ban Giám đốc",
        "Hành chính - Nhân sự",
        "Kinh doanh",
        "Sản xuất / Kỹ thuật",
        "Kiểm soát chất lượng (QA/QC)",
    ]
    docs_list = roadmap.expected_documents_list or analysis.expected_documents or [
        f"Sổ tay Hệ thống quản lý theo {standards_str}",
        "Quy trình Kiểm soát thông tin dạng văn bản (Tài liệu & Hồ sơ)",
        "Quy trình Đánh giá nội bộ & Hành động khắc phục (NC/CAR)",
        "Quy trình Xem xét của Lãnh đạo & Quản lý rủi ro",
        "Bộ quy trình tác nghiệp và biểu mẫu ghi chép hiện trường theo phạm vi doanh nghiệp",
    ]
    highlights = roadmap.methodology_highlights or [
        f"Thiết kế phù hợp quy mô {analysis.scale.scale_label_vi} ({profile.total_employees} nhân sự, {profile.department_count} bộ phận).",
        "Áp dụng nguyên tắc độc lập 03 bên theo ISO/IEC 17021-1 / ISO/IEC 17065.",
        "Tích hợp song song 02 phương án PA1 (Chuyên sâu 08 bước) và PA2 (Cơ bản 05 bước) giúp Ban Lãnh đạo dễ lựa chọn.",
    ]
    return {
        "standards": standards,
        "standards_str": standards_str,
        "project_code": project_code,
        "issue_date": issue_date,
        "exec_summary": exec_summary,
        "objectives": objectives,
        "depts": depts,
        "docs_list": docs_list,
        "highlights": highlights,
    }


# ==============================================================================
# 1. MARKDOWN EXPORTERS (METHODOLOGY + QUOTATION)
# ==============================================================================
def render_methodology_markdown(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    codes: ProductCodeScanResult | None,
    roadmap: MethodologyRoadmap,
    *,
    settings: Any | None = None,
) -> str:
    """Render full TCVN 6909:2001 methodology proposal Markdown with Landscape Gantt markers."""
    org = _get_org_identity(
        settings,
        org_code=getattr(roadmap, "provider_org_code", ""),
        org_name=getattr(roadmap, "provider_org_name", ""),
        partner_org_name=getattr(roadmap, "partner_org_name", ""),
        is_joint_venture=bool(getattr(roadmap, "is_joint_venture", False)),
    )
    ctx = _resolve_roadmap_context(profile, analysis, roadmap)
    standards_str = ctx["standards_str"]
    scale_name = analysis.scale.scale_label_vi or analysis.scale.scale_tier.value
    dur_str = _fmt_duration_vi(analysis.scale.recommended_duration_weeks)
    ban_iso_txt = _format_ban_iso(analysis.scale.ban_iso_structure)

    hq_addr = profile.headquarters_address or "Đang cập nhật theo ĐKKD"
    fac_addr = profile.factory_address or hq_addr
    factory_line = f"`{fac_addr}` *(trùng địa chỉ trụ sở)*" if profile.factory_same_as_hq else f"`{fac_addr}`"
    factory_plain = f"{fac_addr} (trùng địa chỉ trụ sở)" if profile.factory_same_as_hq else fac_addr

    area_note_md = ""
    if profile.farming_area_ha is not None:
        ha_fmt = f"{profile.farming_area_ha:g}".replace(".", ",")
        area_note_md = f" | Diện tích vùng trồng/vùng nuôi: `{ha_fmt} ha`"
    scale_header_detail = (
        f"Vùng trồng/nuôi `{f'{profile.farming_area_ha:g}'.replace('.', ',')} ha` — Phân hạng theo diện tích nông nghiệp"
        if analysis.scale.scale_basis == "FARMING_AREA_HA" and profile.farming_area_ha is not None
        else f"`{profile.total_employees}` nhân sự | `{profile.department_count}` phòng ban/địa điểm"
    )

    audit_sites_md_lines = []
    for idx_site, site in enumerate(profile.audit_sites or [], start=1):
        proof_txt = (
            f"Có giấy tờ pháp lý ({site.legal_proof_note})"
            if site.has_legal_proof and site.legal_proof_note
            else ("Đã xác nhận có giấy tờ pháp lý thuộc DN" if site.has_legal_proof else "Cần bổ sung giấy tờ pháp lý chứng minh thuộc DN")
        )
        audit_sites_md_lines.append(
            f"     + Địa điểm {idx_site} ({site.name or site.site_type}): `{site.address or hq_addr}` *[{proof_txt}]*."
        )
    audit_sites_block = (
        f"   - Danh sách địa điểm đánh giá chứng nhận (`{profile.audit_sites_count:02d}` địa điểm):\n"
        + "\n".join(audit_sites_md_lines)
        if audit_sites_md_lines
        else (
            f"   - Địa điểm đánh giá chứng nhận (`{profile.audit_sites_count:02d}` địa điểm):\n"
            f"     + Địa điểm 1 (Trụ sở / Cơ sở chính): `{hq_addr}` *[Đã xác nhận phạm vi]*."
        )
    )

    codes_line = ""
    if codes and (codes.primary_hs_codes or codes.primary_vsic_codes or codes.primary_iaf_ea_codes):
        hs_s = ", ".join(codes.primary_hs_codes[:4]) or "Đang đối chiếu"
        vsic_s = ", ".join(codes.primary_vsic_codes[:3]) or "Đang đối chiếu"
        iaf_s = ", ".join(codes.primary_iaf_ea_codes[:3]) or "Đang đối chiếu"
        codes_line = f"   - Mã phân loại tham chiếu: HS Code `{hs_s}` | VSIC `{vsic_s}` | IAF/EA `{iaf_s}`.\n"

    testing_section = ""
    if analysis.requires_product_testing:
        testing_section = (
            "#### 3. Lưu ý bắt buộc về Giai đoạn Thử nghiệm Sản phẩm và Mẫu Môi trường\n\n"
            "> **LƯU Ý QUAN TRỌNG:**\n"
            "> Đối với phạm vi dự án có liên quan đến sản phẩm là **thực phẩm** và **hàng nông sản** "
            "*(bao gồm trồng trọt, chăn nuôi, thủy sản, sơ chế, chế biến thực phẩm, thức ăn chăn nuôi hoặc các đối tượng thuộc diện phải kiểm nghiệm chỉ tiêu an toàn/đất/nước theo tiêu chuẩn áp dụng và quy định pháp luật)*, "
            "doanh nghiệp **bắt buộc phải thực hiện thử nghiệm sản phẩm** (và mẫu môi trường liên quan nếu tiêu chuẩn yêu cầu) tại phòng thử nghiệm độc lập được công nhận (`ISO/IEC 17025`) hoặc được cơ quan nhà nước có thẩm quyền chỉ định.\n"
            ">\n"
            "> **Các hoạt động công việc và tiến độ trình bày trong Phương pháp luận này chưa bao gồm thời gian, chi phí và công việc của việc doanh nghiệp gửi mẫu đi thử nghiệm tại tổ chức độc lập thứ 3.** "
            "*(Doanh nghiệp cần chủ động gửi mẫu thử nghiệm sớm trong giai đoạn áp dụng thực tế hoặc phối hợp lịch lấy mẫu cùng đơn vị thử nghiệm để có Phiếu kết quả thử nghiệm đạt yêu cầu trước khi hoàn tất Đánh giá Giai đoạn 2 và Thẩm xét cấp Giấy chứng nhận).*\n"
        )
    else:
        extra_ind_note = f"- {analysis.testing_alert_vi}\n" if analysis.testing_alert_vi else ""
        testing_section = (
            "#### 3. Lưu ý về Kiểm tra, Hiệu chuẩn và Yêu cầu Chuyên ngành (Nếu phát sinh)\n\n"
            f"{extra_ind_note}"
            f"- Đối với lĩnh vực **{analysis.primary_group_name_vi}**, doanh nghiệp rà soát danh mục thiết bị đo lường cần hiệu chuẩn hoặc yêu cầu hợp chuẩn/hợp quy riêng (nếu có) trước khi bước vào Đánh giá Giai đoạn 2.\n"
            "- Các công việc thử nghiệm/hiệu chuẩn tại bên thứ 3 (nếu phát sinh theo quy định chuyên ngành) không nằm trong phạm vi thời gian và chi phí của Phương pháp luận này.\n"
        )

    iaf_disclosure = (
        "- **Đăng ký dấu Công nhận quốc tế IAF:** Khách hàng đã chọn đăng ký sử dụng dấu IAF (đối chiếu phạm vi được công nhận theo Quyết định công nhận chính thức)."
        if profile.include_iaf_mark
        else "- **Tùy chọn dấu Công nhận quốc tế IAF:** Khách hàng chưa đăng ký dấu IAF trong phương án này (Phí dấu IAF = `0 VND`; có thể bổ sung bất cứ lúc nào nếu đối tác/đấu thầu yêu cầu)."
    )

    has_layout = profile.include_layout_consulting or any("layout" in s.lower() for s in ctx["standards"])
    layout_section = ""
    if has_layout:
        std_low = standards_str.lower()
        layout_reqs: list[str] = []
        if any(k in std_low for k in ["22000", "haccp", "fssc", "gmp"]):
            layout_reqs.append(
                "Đảm bảo **nguyên tắc phân luồng 01 chiều (One-way Flow)** ngăn ngừa nhiễm chéo từ khu tiếp nhận nguyên liệu thô → sơ chế → chế biến → bao gói → kho thành phẩm; bố trí khu thay bảo hộ/rửa tay khử trùng, kho hóa chất vệ sinh tách biệt, hệ thống thoát nước và lưới chắn côn trùng."
            )
        if "13485" in std_low:
            layout_reqs.append(
                "Phân cấp khu vực kiểm soát môi trường / phòng sạch, chốt gió (Airlock), tách biệt luồng nhân sự – luồng vật tư và bố trí khu biệt trữ hàng chờ kiểm / hàng không phù hợp theo yêu cầu `ISO 13485:2016`."
            )
        if any(k in std_low for k in ["14001", "45001"]):
            layout_reqs.append(
                "Bố trí sơ đồ lối thoát hiểm, vị trí trang thiết bị PCCC, phân làn di chuyển xe nâng – người đi bộ và khu lưu giữ chất thải nguy hại có gờ chống tràn đổ đáp ứng `ISO 14001` / `ISO 45001`."
            )
        if any(k in std_low for k in ["vietgap", "globalg", "11401", "11041", "hữu cơ"]):
            layout_reqs.append(
                "Quy hoạch khu tập kết, sơ chế, đóng gói nông sản cách ly hoàn toàn với kho phân bón, thuốc bảo vệ thực vật, vật tư nông nghiệp và khu tập kết rác thải đồng ruộng."
            )
        if not layout_reqs:
            layout_reqs.append(
                "Quy hoạch mặt bằng theo nguyên tắc `5S` và phân luồng 01 chiều (One-way Flow) hợp lý: tách rõ khu tiếp nhận & kiểm tra đầu vào (IQC), khu sản xuất/lắp ráp (PQC), khu kiểm tra thành phẩm (OQC), kho nguyên liệu – kho thành phẩm và khu biệt trữ sản phẩm không phù hợp (NC)."
            )
        layout_reqs_md = "\n".join(f"   - {r}" for r in layout_reqs)
        fac_cnt = max(1, int(profile.layout_facility_count or 1))
        layout_section = (
            f"\n#### 4. Hạng mục Bán kèm: Tư vấn & Hướng dẫn Bố trí Layout Xưởng sản xuất / Kho bãi (`{fac_cnt:02d}` cơ sở)\n\n"
            f"Nhằm giúp `{profile.company_name}` hoàn thiện mặt bằng nhà xưởng và kho bãi đạt chuẩn phân luồng một chiều ngay từ đầu (tránh sửa chữa tốn kém khi Đoàn đánh giá vào hiện trường), dự án bổ sung gói **Tư vấn & Hướng dẫn bố trí Layout** bám sát yêu cầu đặc thù của `{standards_str}`:\n\n"
            "a. **Khảo sát & Rà soát hiện trạng mặt bằng:** Tiếp nhận bản vẽ hiện trạng (hoặc khảo sát thực tế/hình ảnh video tại cơ sở), đánh giá luồng di chuyển nhân sự, nguyên liệu, bán thành phẩm, thành phẩm và phế phẩm.\n"
            f"b. **Yêu cầu kỹ thuật trọng tâm cho Layout theo hệ thống `{standards_str}`:**\n"
            f"{layout_reqs_md}\n"
            "c. **Hướng dẫn chỉnh sửa & Ban hành Sơ đồ mặt bằng chuẩn:** Chuyên gia đánh dấu chi tiết các điểm cần điều chỉnh/bổ sung vách ngăn, biển báo, khu biệt trữ và đồng hành rà soát đến khi hoàn thiện **Bản vẽ Layout chuẩn** sẵn sàng đưa vào hồ sơ Đánh giá chứng nhận.\n"
        )

    custom_scope_md = ""
    custom_method_md = ""
    custom_appendix_md = ""
    for csec in (roadmap.custom_sections or []):
        blk = f"\n#### {sanitize_client_facing_text(csec.title)}\n\n{sanitize_client_facing_text(csec.content_md)}\n"
        if csec.placement == "scope":
            custom_scope_md += blk
        elif csec.placement == "appendix":
            custom_appendix_md += blk
        else:
            custom_method_md += blk

    objectives_md = "\n".join(f"{chr(ord('a') + idx)}. {sanitize_client_facing_text(obj)}" for idx, obj in enumerate(ctx["objectives"]))
    depts_md = ", ".join(ctx["depts"])
    docs_md = "\n".join(f"   - {sanitize_client_facing_text(doc)}" for doc in ctx["docs_list"])
    highlights_md = "\n".join(f"- {sanitize_client_facing_text(h)}" for h in ctx["highlights"])

    show_pa1 = roadmap.selected_option in (DeploymentOption.OPTION_1_INTENSIVE, DeploymentOption.COMPARE_BOTH)
    show_pa2 = roadmap.selected_option in (DeploymentOption.OPTION_2_BASIC, DeploymentOption.COMPARE_BOTH)

    testing_reminder_inline = (
        "\n     + *Lưu ý về thử nghiệm sản phẩm:* Đối với phạm vi liên quan đến **thực phẩm** và **hàng nông sản**, "
        "trong giai đoạn này Chuyên gia sẽ nhắc doanh nghiệp kế hoạch lấy mẫu và chủ động gửi mẫu đi thử nghiệm các chỉ tiêu an toàn/môi trường tại phòng thử nghiệm độc lập thứ 3 theo quy định."
        if analysis.requires_product_testing
        else ""
    )

    pa1_block = ""
    if show_pa1:
        pa1_block = f"""### I. Phương án 1: Phương án Triển khai Chuyên sâu (Trọn gói 08 Bước)

*(Khuyến nghị cho doanh nghiệp {scale_name}, doanh nghiệp lần đầu áp dụng hoặc mong muốn đào tạo bài bản từ nhận thức đến tự chủ đánh giá nội bộ.)*

#### 1. Giai đoạn Chuẩn bị và Khảo sát Kiện toàn Hệ thống

a. **Bước a — Khảo sát hệ thống tài liệu của doanh nghiệp (Online hoặc Offline):**
   - **Mục tiêu:** Thực hiện bước *kiện toàn tài liệu hệ thống* nhằm xác minh mức độ đầy đủ hiện tại của {profile.company_name} so với chuẩn mực `{standards_str}`, nhận diện rõ tài liệu nào kế thừa được, tài liệu nào cần hiệu chỉnh và những tài liệu/hồ sơ còn thiếu cần xây dựng bổ sung.
   - **Nội dung thực hiện:**
     + Chuyên gia / Giảng viên thông báo lịch khảo sát và gửi danh mục thông tin cần tiếp cận trước tới đầu mối doanh nghiệp.
     + Tổ chức khảo sát trực tuyến (Online) hoặc khảo sát trực tiếp tại hiện trường ({factory_plain}), phỏng vấn nhanh các trưởng bộ phận.
     + Rà soát tổng thể văn bản pháp lý, sơ đồ tổ chức ({profile.department_count} phòng ban/địa điểm), quy trình hiện hành, hướng dẫn công việc và hồ sơ ghi chép.
   - **Sản phẩm đầu ra:** **Báo cáo hiện trạng khảo sát** kèm **Danh mục (List) chi tiết các tài liệu và hồ sơ cần xây dựng/bổ sung**.

#### 2. Giai đoạn Đào tạo Nhận thức và Xây dựng Hệ thống Tài liệu

b. **Bước b — Đào tạo Nhận thức chung (`01 – 02 buổi`) và Thành lập Ban ISO:**
   - **Mục tiêu:** Trang bị kiến thức nền tảng thống nhất cho Ban Lãnh đạo và nhân sự chủ chốt của {profile.company_name} hiểu đúng bản chất tiêu chuẩn `{standards_str}`.
   - **Nội dung thực hiện:**
     + Giảng viên tổ chức đào tạo trong thời lượng `01 – 02 buổi`: diễn giải chi tiết các điều khoản tiêu chuẩn, cấu trúc tài liệu/hồ sơ bắt buộc, bài kiểm tra cuối khóa và cấp Chứng chỉ Đào tạo Nhận thức chung.
     + Phối hợp Ban Lãnh đạo **thành lập Ban ISO**: {ban_iso_txt}
   - **Sản phẩm đầu ra:** Hồ sơ lớp học, **Chứng chỉ Đào tạo Nhận thức chung** và **Quyết định thành lập Ban ISO**.

c. **Bước c — Đào tạo xây dựng Quy trình hệ thống và Ban hành Tài liệu:**
   - **Mục tiêu:** Hướng dẫn Ban ISO thiết kế, biên soạn và hoàn thiện trọn bộ hệ thống tài liệu `{standards_str}` phù hợp thực tiễn vận hành.
   - **Nội dung thực hiện:**
     + Đề xuất cấu trúc và hướng dẫn xây dựng danh mục tài liệu cốt lõi dự kiến gồm:
{docs_md}
     + Tổ chức lấy ý kiến đóng góp từ các bộ phận liên quan ({depts_md}), hiệu chỉnh và trình Ban Lãnh đạo phê duyệt **ban hành chính thức**.
   - **Sản phẩm đầu ra:** **Quyết định ban hành tài liệu** và **Trọn bộ Hệ thống tài liệu quy trình, hướng dẫn, biểu mẫu `{standards_str}`**.

#### 3. Giai đoạn Áp dụng Thực tế và Tiền Đánh giá (Đánh giá Nội bộ)

d. **Bước d — Phối hợp doanh nghiệp áp dụng thực tế:**
   - **Mục tiêu:** Đưa toàn bộ tài liệu đã ban hành vào vận hành thực chất tại phạm vi `{profile.business_scope or standards_str}`, tạo lập đầy đủ hồ sơ minh chứng.
   - **Nội dung thực hiện:**
     + Cố vấn, đồng hành giải đáp vướng mắc trong quá trình ghi chép biểu mẫu, lưu trữ hồ sơ, kiểm soát vận hành hàng ngày và đo lường mục tiêu.
     + Điều chỉnh kịp thời các biểu mẫu chưa thuận tiện khi đưa vào thực tế.{testing_reminder_inline}
   - **Sản phẩm đầu ra:** **Hệ thống hồ sơ minh chứng áp dụng thực tế** tại các bộ phận thuộc phạm vi dự án.

e. **Bước e — Đào tạo Đánh giá nội bộ (hoặc Tập huấn đối với mảng Nông nghiệp):**
   - **Mục tiêu:** Xây dựng đội ngũ tự kiểm soát chất lượng bên trong doanh nghiệp, thực hiện **Tiền đánh giá chứng nhận** trước khi tổ chức thứ 3 vào đánh giá chính thức.
   - **Nội dung thực hiện:**
     + Tổ chức khóa **Đào tạo Chuyên gia Đánh giá nội bộ** *(hoặc Tập huấn kỹ thuật & kiểm tra nội bộ đối với mảng Nông nghiệp)* cho Ban ISO và nhân sự nòng cốt.
     + Thực hành đánh giá nội bộ toàn hệ thống, nhận diện điểm không phù hợp (NC), phân tích nguyên nhân gốc rễ, khắc phục và tổ chức Họp Xem xét của Lãnh đạo; làm chủ năng lực **duy trì tự đánh giá nội bộ định kỳ `06 tháng` hoặc `01 năm/lần`**.
   - **Sản phẩm đầu ra:** **Chứng chỉ Đánh giá viên nội bộ / Tập huấn**, **Hồ sơ Đánh giá nội bộ lần đầu**, **Báo cáo hành động khắc phục** và **Biên bản Xem xét của Lãnh đạo**.

#### 4. Giai đoạn Đăng ký, Đánh giá Chứng nhận và Duy trì Chu kỳ 03 Năm

f. **Bước f — Đăng ký Đánh giá Chứng nhận lần đầu và Chuẩn bị Đánh giá:**
   - Hướng dẫn hoàn thiện **Đơn Đăng ký chứng nhận** theo biểu mẫu chuẩn; Tổ chức chứng nhận xem xét hồ sơ, ký hợp đồng/tạm ứng đợt 1 và ban hành Kế hoạch đánh giá chính thức.
g. **Bước g — Tiến hành Đánh giá Chứng nhận (`02` Giai đoạn), Thẩm xét và Cấp Giấy chứng nhận:**
   - **Giai đoạn 1:** Đánh giá mức độ sẵn sàng của hệ thống tài liệu, hồ sơ và phạm vi sản phẩm/dịch vụ.
   - **Giai đoạn 2:** Đánh giá cấp chứng nhận trực tiếp tại hiện trường ({factory_plain}), kiểm tra bằng chứng vận hành, phỏng vấn nhân sự và xem xét Phiếu kết quả thử nghiệm sản phẩm (nếu thuộc diện bắt buộc).
   - **Thẩm xét hồ sơ độc lập & Cấp Giấy chứng nhận:** Duyệt Bản Demo GCN, hoàn tất thanh toán phần còn lại và nhận **Giấy chứng nhận `{standards_str}` bản gốc có hiệu lực `03 năm`**.
h. **Bước h — Đánh giá Giám sát định kỳ (`02 lần / 03 năm`) và Đánh giá Chứng nhận lại:**
   - Thực hiện `02` kỳ đánh giá giám sát thường niên (không quá `12 tháng/lần` vào Năm 2 và Năm 3) để duy trì hiệu lực chứng chỉ.
   - Tổ chức chứng nhận chủ động liên hệ trước `02 tháng` khi kết thúc chu kỳ `03 năm` để lập kế hoạch Đánh giá chứng nhận lại (Tái chứng nhận).
"""

    pa2_heading_num = "II" if show_pa1 else "I"
    pa2_block = ""
    if show_pa2:
        pa2_block = f"""### {pa2_heading_num}. Phương án 2: Phương án Triển khai Cơ bản (Tinh gọn cho Doanh nghiệp Quy mô Nhỏ)

*(Tối ưu ngân sách và rút ngắn thời gian đạt chứng nhận cho doanh nghiệp quy mô nhỏ / cơ cấu gọn nhẹ nhưng vẫn bảo đảm 100% giá trị pháp lý và hiệu lực Giấy chứng nhận `03 năm`.)*

#### 1. Điểm khác biệt cốt lõi so với Phương án Chuyên sâu

a. **Không bao gồm** `02` hạng mục đào tạo chuyên sâu tách rời: *Đào tạo Nhận thức chung (Bước b)* và *Đào tạo Đánh giá nội bộ (Bước e)*.
b. **Vẫn thực hiện thành lập Ban ISO** nhưng với quy mô gọn nhẹ (`02 – 03` thành viên chủ chốt kiêm nhiệm đại diện Ban Giám đốc và phụ trách kỹ thuật/sản xuất).
c. Kiến thức cốt lõi của tiêu chuẩn `{standards_str}` được Chuyên gia lồng ghép truyền đạt trực tiếp trong quá trình hướng dẫn xây dựng tài liệu và áp dụng thực tế.

#### 2. Trình tự 05 Bước Triển khai của Phương án Cơ bản

a. **Bước 1 — Khảo sát nhanh tài liệu và Thành lập Ban ISO quy mô nhỏ:** Khảo sát hiện trạng hồ sơ (ưu tiên Online hoặc `01` buổi Offline), chốt Danh mục tài liệu tinh gọn và thành lập Ban ISO quy mô nhỏ.
b. **Bước 2 — Đào tạo xây dựng Quy trình hệ thống và Ban hành tài liệu:** Chuyên gia hướng dẫn trực tiếp Ban ISO xây dựng bộ quy trình, hướng dẫn, biểu mẫu cốt lõi đáp ứng đầy đủ điều khoản bắt buộc của `{standards_str}` và trình Ban Lãnh đạo phê duyệt ban hành.
c. **Bước 3 — Hướng dẫn áp dụng thực tế và Hoàn thiện hồ sơ:** Cố vấn áp dụng thực tế tại phạm vi `{profile.business_scope or standards_str}`, lập đầy đủ hồ sơ vận hành và rà soát sự sẵn sàng trước khi đăng ký chứng nhận *(nhắc doanh nghiệp chủ động gửi mẫu thử nghiệm độc lập bên thứ 3 nếu thuộc nhóm thực phẩm / hàng nông sản)*.
d. **Bước 4 — Đăng ký và Tiến hành Đánh giá Chứng nhận lần đầu (`02` giai đoạn):** Nộp đăng ký -> Đánh giá Giai đoạn 1 -> Đánh giá Giai đoạn 2 tại hiện trường -> Khắc phục NC (nếu có) -> Thẩm xét hồ sơ -> Duyệt Demo & Cấp Giấy chứng nhận hiệu lực `03 năm`.
e. **Bước 5 — Đánh giá Giám sát định kỳ (`02 lần / 03 năm`) và Tái chứng nhận:** Giám sát định kỳ không quá `12 tháng/lần` (Năm 2 và Năm 3) và tái chứng nhận trước khi hết hạn `02 tháng`.
"""

    compare_heading_num = "3" if show_pa2 else "1"
    compare_section_title = (
        f"#### {compare_heading_num}. Bảng So sánh Nhanh giữa Phương án Chuyên sâu và Phương án Cơ bản"
        if show_pa2
        else "### II. Bảng So sánh Nhanh giữa Phương án Chuyên sâu và Phương án Cơ bản"
    )
    testing_table_note = (
        "\n> **Lưu ý chung cho cả 02 Phương án:** Đối với phạm vi có liên quan đến sản phẩm là **thực phẩm** và **hàng nông sản**, bắt buộc phải thực hiện thử nghiệm sản phẩm (và mẫu đất/nước theo yêu cầu tiêu chuẩn tương ứng). Các hoạt động công việc nêu trên **chưa bao gồm thời gian và công việc của việc doanh nghiệp gửi mẫu đi thử nghiệm tại tổ chức độc lập thứ 3**.\n"
        if analysis.requires_product_testing
        else ""
    )

    md = f"""---
title: "PHƯƠNG PHÁP LUẬN TRIỂN KHAI ĐÀO TẠO, XÂY DỰNG HỆ THỐNG VÀ ĐÁNH GIÁ CHỨNG NHẬN"
document_code: "{ctx['project_code']}"
version: "1.1"
encoding: "UTF-8 (Unicode NFC — Tuân thủ TCVN 6909:2001)"
paper_size: "A4 (8.27 x 11.69 inch)"
margins_inch:
  top: 0.79
  bottom: 0.79
  left: 1.18
  right: 0.59
  gutter: 0
paragraph_style:
  indent_left: 0
  indent_right: 0
  space_before_pt: 6
  space_after_pt: 6
  line_spacing: "Single (1.0)"
header_banner:
  alignment: "center"
  max_width_portrait_inch: 6.50
  max_width_landscape_inch: 9.92
  content: "[LOGO] | {org.org_name} | PHƯƠNG PHÁP LUẬN TRIỂN KHAI DỰ ÁN"
footer_banner:
  alignment: "center"
  max_width_portrait_inch: 6.50
  max_width_landscape_inch: 9.92
  content: "{org.org_slogan} — Địa chỉ: {org.org_address} | Hotline: {org.org_hotline} | Email: {org.org_email} | Website: {org.org_website} | Trang X / Y"
---

> **[HEADER_BANNER — Căn giữa, bề rộng tối đa 6.50 inch (Portrait) / 9.92 inch (Landscape)]**
> **[LOGO]** **TÊN TỔ CHỨC CHỨNG NHẬN & ĐÀO TẠO:** `{org.org_name}`
> **Mã hiệu tài liệu:** `{ctx['project_code']}` | **Phiên bản:** `01` | **Ngày ban hành:** `{ctx['issue_date']}`

---

# PHƯƠNG PHÁP LUẬN TRIỂN KHAI ĐÀO TẠO, XÂY DỰNG HỆ THỐNG VÀ ĐÁNH GIÁ CHỨNG NHẬN `{standards_str}`

**Đơn vị thụ hưởng / Khách hàng:** `{profile.company_name}`
**Đơn vị thực hiện:** `{org.org_name}`
**Phân hạng quy mô:** `{scale_name}` ({scale_header_detail})
**Tiêu chuẩn áp dụng:** `{standards_str}`
**Phương án lựa chọn:** {_option_checkbox_line(roadmap.selected_option)}

---

## A. THÔNG TIN CHUNG VỀ DỰ ÁN VÀ PHẠM VI THỰC HIỆN

### I. Thông tin Chung và Quy mô Dự án

#### 1. Thông tin định danh dự án

a. **Tên dự án / Chương trình:** Đào tạo phương pháp xây dựng, áp dụng hệ thống và Đánh giá chứng nhận `{standards_str}` tại `{profile.company_name}`.
b. **Đơn vị thụ hưởng:** `{profile.company_name}` *(Loại hình: {profile.legal_entity_type})*.
c. **Mã số doanh nghiệp / Số ĐKKD:** `{profile.tax_code or 'Đang cập nhật'}`.
d. **Địa điểm triển khai và đánh giá:**
   - Trụ sở chính: `{hq_addr}` *({'Là địa điểm đánh giá' if profile.hq_is_audit_site else 'Không đánh giá tại địa chỉ này'})*.
   - Nhà máy / Xưởng sản xuất / Vùng nuôi trồng: {factory_line} *({'Là địa điểm đánh giá' if profile.factory_is_audit_site else 'Không đánh giá tại địa chỉ này'})*.
{audit_sites_block}
{codes_line}e. **Quy mô áp dụng:** `{profile.total_employees}` nhân sự ({profile.employees_note or 'toàn thể nhân sự'}); `{profile.department_count}` phòng ban/địa điểm ({profile.department_details or 'các bộ phận chức năng'}){area_note_md} — Phân hạng: **{scale_name}**.
f. **Hình thức hợp đồng:** Trọn gói theo giai đoạn hoặc theo phương án triển khai được hai bên thống nhất.
g. **Tổng thời gian thực hiện chu kỳ chứng nhận:** `36 tháng` kể từ ngày ký kết hợp đồng / cấp Giấy chứng nhận (dự kiến giai đoạn thiết lập đến cấp GCN lần đầu: `{dur_str}`, kèm `02` kỳ đánh giá giám sát thường niên trong chu kỳ hiệu lực `03 năm`).

#### 2. Mục đích của dự án

{objectives_md}

### II. Phạm vi Công việc Tổng thể

#### 1. Phạm vi chứng nhận và áp dụng

a. **Lĩnh vực / Phạm vi hoạt động:** `{profile.business_scope or standards_str}` *(Nhóm ngành: {analysis.primary_group_name_vi})*.
b. **Các bộ phận tham gia:** {depts_md}.
c. **Tóm tắt định hướng triển khai:** {ctx['exec_summary']}

#### 2. Khung các phương án công việc chính

Dự án được thiết kế linh hoạt theo `02` gói phương án để phù hợp với quy mô và mức độ sẵn sàng của doanh nghiệp:

- **Phương án 1 — Phương án Triển khai Chuyên sâu:** Bao gồm đầy đủ `08` bước liên hoàn từ Khảo sát kiện toàn tài liệu, Đào tạo Nhận thức chung, Đào tạo xây dựng Quy trình hệ thống, Phối hợp áp dụng thực tế, Đào tạo Đánh giá nội bộ (hoặc Tập huấn mảng Nông nghiệp), Đăng ký & Đánh giá chứng nhận `02` giai đoạn, đến Đánh giá giám sát định kỳ và Tái chứng nhận.
- **Phương án 2 — Phương án Triển khai Cơ bản:** Tập trung tinh gọn vào Khảo sát tài liệu, Thành lập Ban ISO quy mô nhỏ, Đào tạo xây dựng Quy trình hệ thống, Hướng dẫn áp dụng thực tế và Đánh giá chứng nhận + Giám sát định kỳ (không bao gồm gói Đào tạo Nhận thức chung và Đào tạo Đánh giá nội bộ chuyên sâu).
{iaf_disclosure}

{testing_section}{layout_section}{custom_scope_md}
---

<!-- PAGE_BREAK -->

## B. CÁCH TIẾP CẬN, PHÂN CÔNG THỰC HIỆN VÀ PHƯƠNG PHÁP LUẬN

### I. Cách Tiếp cận và Nguyên tắc Độc lập trong Thực hiện

#### 1. Nguyên tắc phối hợp tổng thể

Tổ chức thực hiện (`{org.org_name}`) cung cấp giải pháp đồng bộ trọn gói cả hoạt động **Đào tạo năng lực hệ thống** và **Đánh giá chứng nhận**, vận hành trên nguyên tắc tuân thủ chặt chẽ yêu cầu về **tính khách quan và độc lập** theo tiêu chuẩn `ISO/IEC 17021-1` (hoặc `ISO/IEC 17065`) và pháp luật về đánh giá sự phù hợp:

a. **Tách biệt rõ ràng về nhân sự và chức năng chuyên môn:** Đội ngũ **Giảng viên / Chuyên gia đào tạo** thực hiện khảo sát tài liệu, giảng dạy, hướng dẫn phương pháp xây dựng quy trình hoàn toàn độc lập với **Đoàn chuyên gia Đánh giá chứng nhận** và **Ban Thẩm xét cấp chứng nhận**.
b. **Lấy doanh nghiệp thụ hưởng làm trung tâm:** Toàn bộ quy trình, biểu mẫu được xây dựng dựa trên thực tế vận hành sẵn có của `{profile.company_name}`, tinh gọn, dễ áp dụng, không sao chép rập khuôn.
c. **Minh bạch bằng văn bản ở mọi mốc công việc:** Trước mỗi đợt làm việc, đơn vị thực hiện ban hành thông báo kế hoạch cụ thể gửi Ban Lãnh đạo và đầu mối doanh nghiệp.

#### 2. Bảng Phân công Trách nhiệm Thực hiện Dự án

| STT | Bộ phận / Đơn vị thực hiện | Phạm vi công việc phụ trách | Sản phẩm / Đầu ra kiểm soát |
| :---: | :--- | :--- | :--- |
| 1 | **Bộ phận Đào tạo & Hỗ trợ Kỹ thuật** *(Đội ngũ Giảng viên / Chuyên gia)* | - Khảo sát, rà soát kiện toàn hệ thống tài liệu & hồ sơ.<br>- Đào tạo Nhận thức chung *(Phương án Chuyên sâu)*.<br>- Đào tạo phương pháp xây dựng Quy trình hệ thống.<br>- Cố vấn, phối hợp doanh nghiệp áp dụng thực tế.<br>- Đào tạo Đánh giá nội bộ / Tập huấn Nông nghiệp *(Phương án Chuyên sâu)*.<br>- Hướng dẫn hoàn thiện hồ sơ đăng ký chứng nhận. | Báo cáo khảo sát, Danh mục tài liệu chuẩn, Chứng chỉ hoàn thành khóa đào tạo, Bộ tài liệu ban hành, Hồ sơ áp dụng và Hồ sơ đăng ký hoàn chỉnh. |
| 2 | **Đoàn Đánh giá & Ban Thẩm xét Chứng nhận** *(Độc lập của Tổ chức Chứng nhận)* | - Tiếp nhận, xem xét hồ sơ đăng ký & ký kết kế hoạch đánh giá.<br>- Đánh giá Giai đoạn 1 (Mức độ sẵn sàng).<br>- Đánh giá Giai đoạn 2 (Đánh giá cấp chứng nhận).<br>- Thẩm xét hồ sơ độc lập & Cấp Giấy chứng nhận hiệu lực `03 năm`.<br>- Đánh giá giám sát định kỳ (`02 lần / 03 năm`) và Đánh giá chứng nhận lại. | Báo cáo đánh giá Giai đoạn 1 & Giai đoạn 2, Bản Demo GCN, Giấy chứng nhận bản gốc có dấu công nhận và Thông báo duy trì hiệu lực hằng năm. |
| 3 | **Doanh nghiệp thụ hưởng** *({profile.company_name})* | - Thành lập Ban ISO / Ban triển khai và cử đầu mối phối hợp.<br>- Cung cấp tài liệu, hồ sơ hiện hành phục vụ khảo sát.<br>- Bố trí nhân sự tham gia đào tạo, soạn thảo và ban hành tài liệu.<br>- Vận hành thực tế, lưu giữ hồ sơ và khắc phục điểm không phù hợp (nếu có).<br>- **Chủ động gửi mẫu thử nghiệm tại tổ chức thử nghiệm độc lập thứ 3** *(bắt buộc đối với phạm vi thực phẩm, hàng nông sản hoặc sản phẩm có yêu cầu thử nghiệm)*. | Quyết định thành lập Ban ISO, Quyết định ban hành hệ thống tài liệu, Hồ sơ vận hành thực tế, **Phiếu kết quả thử nghiệm đạt chuẩn (nếu có)** và Bằng chứng khắc phục (CAR). |

<!-- CHART: MANDAYS_INDEPENDENCE -->

### II. Phương pháp luận Triển khai và Tiêu chuẩn Chuyên gia

#### 1. Các phương pháp nghiệp vụ áp dụng

a. **Phương pháp nghiên cứu, phân tích và đối chiếu (Gap Analysis):** Đối chiếu tài liệu hiện hành của `{profile.company_name}` với từng điều khoản của `{standards_str}` và văn bản pháp luật Việt Nam hiện hành.
b. **Phương pháp khảo sát thực địa (On-site / Online Assessment):** Quan sát trực tiếp mặt bằng sản xuất/kho bãi/vận hành kết hợp phỏng vấn nhân sự phụ trách công đoạn.
c. **Phương pháp đào tạo tương tác lấy học viên làm trung tâm:** Kết hợp lý thuyết tiêu chuẩn với bài tập tình huống ngay trên quy trình sản phẩm `{profile.business_scope or standards_str}`.
d. **Phương pháp quản trị theo chu trình PDCA (Plan – Do – Check – Act):** Đảm bảo duy trì tự đánh giá và cải tiến liên tục sau chứng nhận.

#### 2. Điểm nhấn Triển khai Cá nhân hóa theo Quy mô `{scale_name}`

{highlights_md}
{custom_method_md}
---

<!-- PAGE_BREAK -->

## C. PHƯƠNG ÁN TRIỂN KHAI CHI TIẾT

<!-- CHART: ROADMAP_FLOW -->

{pa1_block}
{pa2_block}
{compare_section_title}

| STT | Hạng mục công việc | Phương án 1: Chuyên sâu | Phương án 2: Cơ bản (DN nhỏ) |
| :---: | :--- | :---: | :---: |
| 1 | Khảo sát hiện trạng tài liệu (Online / Offline) & Lập danh mục tài liệu | Có (Chuyên sâu) | Có (Tinh gọn) |
| 2 | Đào tạo Nhận thức chung (`01 – 02 buổi`) & Cấp chứng chỉ | **Có** | Không bao gồm |
| 3 | Thành lập Ban ISO / Ban triển khai | Có (Đầy đủ các phòng ban) | Có (Quy mô nhỏ, kiêm nhiệm) |
| 4 | Đào tạo xây dựng Quy trình hệ thống & Ban hành tài liệu | **Có** | **Có** |
| 5 | Phối hợp cố vấn doanh nghiệp áp dụng thực tế | **Có** | **Có** |
| 6 | Đào tạo Đánh giá nội bộ / Tập huấn Nông nghiệp & Cấp chứng chỉ | **Có** | Không bao gồm |
| 7 | Đăng ký & Đánh giá chứng nhận lần đầu (`02 giai đoạn`) + Cấp GCN `03 năm` | **Có** | **Có** |
| 8 | Đánh giá giám sát định kỳ (`02 lần/03 năm`) & Tái chứng nhận | **Có** | **Có** |
{testing_table_note}
---

<!-- SECTION_BREAK: LANDSCAPE_START -->

> **[HEADER_BANNER — Trang Landscape: Tắt Link to Previous, bề rộng tối đa 9.92 inch]**
> **[LOGO]** `{org.org_name}` | **PHẦN D: TIẾN ĐỘ THỰC HIỆN CÔNG VIỆC DỰ KIẾN**

## D. TIẾN ĐỘ THỰC HIỆN CÔNG VIỆC DỰ KIẾN

<!-- CHART: GANTT_36M -->

*(Bảng tiến độ dưới đây thể hiện lộ trình chuẩn cho chu kỳ chứng nhận `36 tháng`, trong đó giai đoạn thiết lập đến cấp Giấy chứng nhận lần đầu dự kiến hoàn thành trong `{dur_str}`. Ký hiệu `[X]` biểu thị khoảng thời gian thực hiện; ký hiệu `[-]` biểu thị chỉ áp dụng riêng cho Phương án Chuyên sâu.)*

| STT | Giai đoạn / Nội dung công việc chi tiết | Áp dụng | Tuần 1–2 | Tuần 3–4 | Tuần 5–6 | Tuần 7–8 | Tuần 9–10 | Tuần 11–12 | Năm 2 (Tháng 12–14) | Năm 3 (Tháng 24–26) | Tháng 34–36 |
| :---: | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **I** | **GIAI ĐOẠN KHẢO SÁT, ĐÀO TẠO VÀ XÂY DỰNG HỆ THỐNG** | | | | | | | | | | |
| 1 | Khảo sát hệ thống tài liệu (Online / Offline) & Gửi List danh mục tài liệu | PA1 & PA2 | `[X]` | | | | | | | | |
| 2 | Đào tạo Nhận thức chung (`1–2 buổi`) & Thành lập Ban ISO *(PA2 chỉ thành lập Ban nhỏ)* | PA1 `[-]` | `[X]` | `[X]` | | | | | | | |
| 3 | Đào tạo xây dựng Quy trình hệ thống, thống nhất & Ban hành tài liệu | PA1 & PA2 | | `[X]` | `[X]` | | | | | | |
| **II** | **GIAI ĐOẠN ÁP DỤNG THỰC TẾ VÀ TIỀN ĐÁNH GIÁ** | | | | | | | | | | |
| 4 | Phối hợp cố vấn doanh nghiệp áp dụng, vận hành thực tế tại phạm vi đã chốt | PA1 & PA2 | | | `[X]` | `[X]` | `[X]` | | | | |
| 5 | Đào tạo Đánh giá nội bộ (Tập huấn Nông nghiệp) & Tự đánh giá nội bộ | PA1 `[-]` | | | | `[X]` | `[X]` | | | | |
| **III** | **GIAI ĐOẠN ĐÁNH GIÁ CHỨNG NHẬN LẦN ĐẦU (HIỆU LỰC 03 NĂM)** | | | | | | | | | | |
| 6 | Đăng ký đánh giá chứng nhận, xem xét hợp đồng & lập kế hoạch đánh giá | PA1 & PA2 | | | | | `[X]` | | | | |
| 7 | Đánh giá Giai đoạn 1 (Mức độ sẵn sàng) & Khắc phục (nếu có) | PA1 & PA2 | | | | | `[X]` | | | | |
| 8 | Đánh giá Giai đoạn 2 (Đánh giá cấp chứng nhận tại hiện trường) | PA1 & PA2 | | | | | | `[X]` | | | |
| 9 | Thẩm xét hồ sơ, duyệt Demo GCN, thanh toán phần còn lại & Trao GCN gốc | PA1 & PA2 | | | | | | `[X]` | | | |
| **IV** | **GIAI ĐOẠN GIÁM SÁT ĐỊNH KỲ VÀ TÁI CHỨNG NHẬN** | | | | | | | | | | |
| 10 | Đánh giá giám sát định kỳ Lần 1 (Không quá `12 tháng` từ ngày cấp GCN) | PA1 & PA2 | | | | | | | `[X]` | | |
| 11 | Đánh giá giám sát định kỳ Lần 2 (Không quá `12 tháng` từ kỳ giám sát 1) | PA1 & PA2 | | | | | | | | `[X]` | |
| 12 | Đánh giá chứng nhận lại (Liên hệ trước `02 tháng` khi GCN sắp hết hạn) | PA1 & PA2 | | | | | | | | | `[X]` |

**Ghi chú về tiến độ và thử nghiệm:**
- Đối với phạm vi có liên quan đến sản phẩm là **thực phẩm** và **hàng nông sản**, doanh nghiệp bắt buộc phải thực hiện thử nghiệm sản phẩm tại tổ chức thử nghiệm độc lập đủ năng lực (`ISO/IEC 17025` hoặc được chỉ định).
- **Các hoạt động công việc và mốc tiến độ nêu trên chưa bao gồm thời gian và công việc của việc doanh nghiệp gửi mẫu đi thử nghiệm tại tổ chức độc lập thứ 3** (cũng như thời gian khắc phục các điểm không phù hợp NC nếu phát sinh sau đánh giá).

> **[FOOTER_BANNER — Trang Landscape: Căn giữa, bề rộng tối đa 9.92 inch]**

<!-- SECTION_BREAK: PORTRAIT_RESUME -->

> **[HEADER_BANNER — Quay lại trang Portrait: Bề rộng tối đa 6.50 inch]**
> **[LOGO]** `{org.org_name}` | **PHẦN E: PHỤ LỤC QUY TRÌNH ĐÁNH GIÁ CHỨNG NHẬN**

## E. PHỤ LỤC: MA TRẬN QUY TRÌNH ĐÁNH GIÁ CHỨNG NHẬN, GIÁM SÁT VÀ TÁI CHỨNG NHẬN (08 BƯỚC CHUẨN)

*(Phụ lục này chi tiết hóa quy trình đánh giá chứng nhận áp dụng chung cho cả **Phương án Chuyên sâu** và **Phương án Cơ bản**, phân định rõ trách nhiệm phối hợp giữa Tổ chức Chứng nhận và Tổ chức Đăng ký Chứng nhận.)*

| Thứ tự | Nội dung thực hiện | Trách nhiệm của Các bên liên quan |
| :---: | :--- | :--- |
| **Bước 1** | **Đăng ký chứng nhận** | - **Tổ chức đăng ký chứng nhận:** Hoàn thiện và gửi hồ sơ đăng ký theo biểu mẫu *Đăng ký chứng nhận* chuẩn của Tổ chức chứng nhận. |
| **Bước 2** | **Xem xét hợp đồng, tạm ứng lần 1 và chuẩn bị đánh giá** | - **Tổ chức chứng nhận:** Căn cứ thông tin tại Bước 1 để xem xét năng lực, phạm vi, ký kết hợp đồng dịch vụ và lập kế hoạch triển khai dự án (sau khi nhận được tạm ứng).<br>- **Tổ chức đăng ký chứng nhận:** Thực hiện thanh toán phần tạm ứng lần 1 theo đúng điều khoản hợp đồng đã ký. |
| **Bước 3** | **Đánh giá Giai đoạn 1** *(Đánh giá mức độ sẵn sàng của hệ thống)* | - **Đoàn đánh giá của Tổ chức chứng nhận:** Tiến hành đánh giá sơ bộ Hệ thống tài liệu/Sản phẩm của Khách hàng.<br>- **Đại diện Khách hàng:** Ban Lãnh đạo và các trưởng bộ phận phối hợp trực tiếp với Đoàn đánh giá và khắc phục các điểm chưa phù hợp (nếu có). |
| **Bước 4** | **Đánh giá Giai đoạn 2** *(Đánh giá cấp chứng nhận tại hiện trường)* | - **Đoàn đánh giá của Tổ chức chứng nhận:** Tiến hành đánh giá chứng nhận trực tiếp tại hiện trường.<br>- **Khách hàng:** Phối hợp đánh giá, khắc phục triệt để các điểm không phù hợp (NC); cung cấp **Phiếu kết quả thử nghiệm sản phẩm đạt chuẩn từ tổ chức độc lập thứ 3** *(bắt buộc đối với phạm vi thực phẩm, hàng nông sản)*. |
| **Bước 5** | **Thẩm xét hồ sơ** | - **Bộ phận Kỹ thuật / Ban Thẩm xét của Tổ chức chứng nhận:** Tiến hành thẩm xét, kiểm tra độc lập toàn bộ Hồ sơ đánh giá và bằng chứng khắc phục. |
| **Bước 6** | **Cấp Giấy chứng nhận và Thanh toán giá trị còn lại** *(Hiệu lực `03 năm`)* | - **Tổ chức chứng nhận:** Gửi Bản mẫu (Demo) Giấy chứng nhận cho Khách hàng xác nhận và trình ký ban hành bản gốc.<br>- **Khách hàng:** Xác nhận bản Demo và hoàn thành thanh toán phần còn lại theo hợp đồng để nhận Giấy chứng nhận bản gốc. |
| **Bước 7** | **Đánh giá giám sát định kỳ** *(Không quá `12 tháng/01 lần`)* | - **Tổ chức chứng nhận & Khách hàng:** Trong chu kỳ `03 năm`, thực hiện đánh giá giám sát thường niên mỗi năm `01 lần` (tổng cộng `02 lần / 03 năm`) để duy trì hiệu lực chứng chỉ. |
| **Bước 8** | **Đánh giá chứng nhận lại** *(`02 tháng` trước khi hết hiệu lực)* | - **Tổ chức chứng nhận & Khách hàng:** Trước khi kết thúc chu kỳ `03 năm` tối thiểu `02 tháng`, Tổ chức chứng nhận chủ động liên hệ lập kế hoạch đánh giá tái chứng nhận để bảo đảm tính liên tục. |
{custom_appendix_md}
---

> **[FOOTER_BANNER — Căn giữa, bề rộng tối đa 6.50 inch (Portrait)]**
> **`{org.org_slogan}`**
> Địa chỉ: `{org.org_address}` | Hotline: `{org.org_hotline}` | Email: `{org.org_email}` | Website: `{org.org_website}` | **Trang X / Y**
"""
    return normalize_nfc(md)


def render_quotation_markdown(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    codes: ProductCodeScanResult | None,
    roadmap: MethodologyRoadmap,
    quotation: QuotationProposal,
    *,
    settings: Any | None = None,
) -> str:
    """Render TCVN 6909:2001 Quotation Markdown with PA1 vs PA2, dual-currency FX, and legal/IAF notes."""
    org = _get_org_identity(
        settings,
        org_code=getattr(quotation, "provider_org_code", "") or getattr(roadmap, "provider_org_code", ""),
        org_name=getattr(quotation, "provider_org_name", "") or getattr(roadmap, "provider_org_name", ""),
        partner_org_name=getattr(quotation, "partner_org_name", "") or getattr(roadmap, "partner_org_name", ""),
        is_joint_venture=bool(getattr(quotation, "is_joint_venture", False) or getattr(roadmap, "is_joint_venture", False)),
    )
    q_acts = set(str(a).upper() for a in (getattr(quotation, "enabled_activities", None) or ["TRAINING", "CONSULTING", "CERTIFICATION"]))
    has_cert_q = "CERTIFICATION" in q_acts
    ctx = _resolve_roadmap_context(profile, analysis, roadmap)
    standards_str = ctx["standards_str"]
    currency = quotation.currency_mode
    rate_sell = float(quotation.exchange_rate_sell or 25940.0)
    q_code = quotation.quotation_code or f"BG-{datetime.now().strftime('%Y%m%d')}"
    issue_date = quotation.issue_date or ctx["issue_date"]
    scale_name = analysis.scale.scale_label_vi or analysis.scale.scale_tier.value

    hq_addr = profile.headquarters_address or "Đang cập nhật theo ĐKKD"
    fac_addr = profile.factory_address or hq_addr
    factory_line = f"{fac_addr} (trùng trụ sở)" if profile.factory_same_as_hq else fac_addr

    if profile.audit_sites:
        audit_sites_summary = "; ".join(
            f"{idx}. {s.name or s.site_type}: {s.address or hq_addr} ({'Có pháp lý' if s.has_legal_proof else 'Cần bổ sung pháp lý'})"
            for idx, s in enumerate(profile.audit_sites, start=1)
        )
    else:
        audit_sites_summary = f"{profile.audit_sites_count:02d} địa điểm đánh giá"

    def _fmt_amt(vnd_val: int) -> str:
        return format_currency_display(vnd_val, currency, rate_sell=rate_sell)

    def _rows(items: list[Any], totals: Any) -> str:
        out_rows: list[str] = []
        has_process_building = any("xây dựng quy trình" in str(getattr(it, "service_name", "")).lower() for it in items)
        for idx, it in enumerate(items, start=1):
            stt = it.stt or idx
            unit = it.unit or (f"{it.mandays:g} manday" if it.mandays else f"{it.quantity:g} gói")
            amt = it.amount_display or _fmt_amt(it.line_total)
            notes = it.notes or ("Bao gồm chi phí chuẩn hóa tài liệu" if it.service_key == "system_standardization" else "")
            out_rows.append(f"| {stt} | {it.service_name} | {unit} | {amt} | {notes} |")
        if not has_process_building and items:
            out_rows.append(
                "| - | Đào tạo xây dựng quy trình hệ thống & hướng dẫn biểu mẫu (tích hợp trong gói đào tạo) | Theo quy mô | Đã bao gồm | Bám sát thực tế vận hành |"
            )
        if has_cert_q and not any("iaf" in str(getattr(it, "service_name", "")).lower() for it in items):
            iaf_disp = _fmt_amt(totals.iaf_mark_vnd)
            out_rows.append(
                f"| - | Phí sử dụng dấu Công nhận quốc tế (IAF) | Tùy chọn | {iaf_disp} | {'Đăng ký theo nhu cầu' if profile.include_iaf_mark else 'Không đăng ký (0 VND)'} |"
            )
        has_summary_rows = any(str(getattr(it, "category", "")).upper() in ("SUMMARY", "TOTAL") for it in items)
        if not has_summary_rows:
            out_rows.append(f"| | **Tạm tính trước chiết khấu** | | **{_fmt_amt(totals.subtotal_vnd)}** | |")
            if totals.discount_amount_vnd > 0:
                out_rows.append(
                    f"| | **Ưu đãi / Chiết khấu ({totals.discount_pct:g}%)** | | **-{_fmt_amt(totals.discount_amount_vnd)}** | |"
                )
            out_rows.append(
                f"| | **Thuế GTGT (VAT {quotation.vat_rate_percent}%)** | | **{_fmt_amt(totals.vat_amount_vnd)}** | |"
            )
            out_rows.append(
                f"| | **TỔNG CỘNG THANH TOÁN NĂM THỨ NHẤT** | | **{_fmt_amt(totals.grand_total_vnd)}** | Đã bao gồm VAT |"
            )
        return "\n".join(out_rows)

    dyn_opts = list(getattr(quotation, "dynamic_options", None) or [])
    opt1_label = quotation.option_1_totals.option_name or "Phương án 1: Triển khai Chuyên sâu"
    opt2_label = quotation.option_2_totals.option_name or "Phương án 2: Triển khai Cơ bản"
    opt1_md = ""
    if quotation.option_1_items:
        opt1_md = f"""### I. {opt1_label.upper()}

| STT | Hạng mục công việc | Đơn vị tính | Thành tiền ({currency}) | Ghi chú |
| :---: | :--- | :---: | :---: | :--- |
{_rows(quotation.option_1_items, quotation.option_1_totals)}
"""

    opt2_heading = "II" if quotation.option_1_items else "I"
    opt2_md = ""
    if quotation.option_2_items:
        opt2_md = f"""### {opt2_heading}. {opt2_label.upper()}

| STT | Hạng mục công việc | Đơn vị tính | Thành tiền ({currency}) | Ghi chú |
| :---: | :--- | :---: | :---: | :--- |
{_rows(quotation.option_2_items, quotation.option_2_totals)}
"""

    compare_heading = "III" if (quotation.option_1_items and quotation.option_2_items) else "II"
    compare_table = ""
    if len(dyn_opts) > 2:
        hdrs = " | ".join(str(o.get("label_vi") or o.get("package_code")) for o in dyn_opts)
        sep = " | ".join("---:" for _ in dyn_opts)
        sub_row = " | ".join(_fmt_amt(int((o.get("totals") or {}).get("subtotal_vnd", 0))) for o in dyn_opts)
        vat_row = " | ".join(_fmt_amt(int((o.get("totals") or {}).get("vat_amount_vnd", 0))) for o in dyn_opts)
        tot_row = " | ".join(f"**{_fmt_amt(int((o.get('totals') or {}).get('grand_total_vnd', 0)))}**" for o in dyn_opts)
        compare_table = (
            f"### {compare_heading}. SO SÁNH TỔNG HỢP {len(dyn_opts)} GÓI DỊCH VỤ\n\n"
            f"| Chỉ tiêu tài chính | {hdrs} |\n| :--- | {sep} |\n"
            f"| **Tạm tính trước chiết khấu** | {sub_row} |\n"
            f"| **Thuế GTGT (VAT {quotation.vat_rate_percent}%)** | {vat_row} |\n"
            f"| **Tổng cộng Năm 1** | {tot_row} |\n"
        )
    elif quotation.option_1_items and quotation.option_2_items:
        compare_table = f"""### {compare_heading}. SO SÁNH TỔNG HỢP {opt1_label.upper()} VS {opt2_label.upper()}

| Chỉ tiêu tài chính | {opt1_label} | {opt2_label} |
| :--- | ---: | ---: |
| **Tạm tính trước chiết khấu** | {_fmt_amt(quotation.option_1_totals.subtotal_vnd)} | {_fmt_amt(quotation.option_2_totals.subtotal_vnd)} |
| **Chiết khấu áp dụng** | {_fmt_amt(quotation.option_1_totals.discount_amount_vnd)} ({quotation.option_1_totals.discount_pct:g}%) | {_fmt_amt(quotation.option_2_totals.discount_amount_vnd)} ({quotation.option_2_totals.discount_pct:g}%) |
| **Thuế GTGT (VAT {quotation.vat_rate_percent}%)** | {_fmt_amt(quotation.option_1_totals.vat_amount_vnd)} | {_fmt_amt(quotation.option_2_totals.vat_amount_vnd)} |
| **Tổng cộng thanh toán Năm thứ nhất** | **{_fmt_amt(quotation.option_1_totals.grand_total_vnd)}** | **{_fmt_amt(quotation.option_2_totals.grand_total_vnd)}** |
| **Quy đổi USD tham chiếu** | {format_usd(quotation.option_1_totals.grand_total_usd)} | {format_usd(quotation.option_2_totals.grand_total_usd)} |
"""

    jv_split = getattr(quotation, "joint_venture_split", None) or {}
    if jv_split.get("primary") and jv_split.get("partner"):
        pr = jv_split["primary"]
        pt = jv_split["partner"]
        compare_table += (
            "\n### TÁCH BẠCH CHI PHÍ BÁO GIÁ LIÊN DANH (ISO/IEC 17021-1)\n\n"
            "| Đơn vị thực hiện | Tạm tính (VND) | Chiết khấu (VND) | VAT (VND) | Tổng thanh toán (VND) |\n"
            "| :--- | ---: | ---: | ---: | ---: |\n"
            f"| **{pr['org_name']}** (`{pr['org_code']}`) | {format_vnd(pr['subtotal_vnd'])} | {format_vnd(pr['discount_vnd'])} | {format_vnd(pr['vat_vnd'])} | **{format_vnd(pr['grand_total_vnd'])}** |\n"
            f"| **{pt['org_name']}** (`{pt['org_code']}`) | {format_vnd(pt['subtotal_vnd'])} | {format_vnd(pt['discount_vnd'])} | {format_vnd(pt['vat_vnd'])} | **{format_vnd(pt['grand_total_vnd'])}** |\n\n"
            f"> *{jv_split.get('independence_note', '')}*\n"
        )

    y2_vnd = quotation.option_1_totals.surveillance_year2_vnd or quotation.option_1_totals.annual_surveillance_vnd
    y3_vnd = quotation.option_1_totals.surveillance_year3_vnd or quotation.option_1_totals.annual_surveillance_vnd
    surv_y2_disp = quotation.surveillance_year2_display or _fmt_amt(y2_vnd)
    surv_y3_disp = quotation.surveillance_year3_display or _fmt_amt(y3_vnd)

    fx_block = (
        f"\n> **Thông tin tỷ giá quy đổi ({currency}):** 1 USD = {format_vnd(rate_sell, include_unit=True)} "
        f"(Nguồn: `{quotation.exchange_rate_source}`).\n"
    )
    if currency in ("USD", "BOTH"):
        fx_block += (
            "\n| Hạng mục quy đổi | Giá trị VND | Giá trị USD (tham chiếu) |\n"
            "| :--- | ---: | ---: |\n"
            f"| Phương án 1 (đã gồm VAT) | {format_vnd(quotation.option_1_totals.grand_total_vnd)} | {format_usd(quotation.option_1_totals.grand_total_usd)} |\n"
            f"| Phương án 2 (đã gồm VAT) | {format_vnd(quotation.option_2_totals.grand_total_vnd)} | {format_usd(quotation.option_2_totals.grand_total_usd)} |\n"
        )

    payment_terms = quotation.payment_terms or [
        "Đợt 1 (50% giá trị hợp đồng): Thanh toán ngay sau khi hai bên ký kết hợp đồng và trước khi tiến hành Khảo sát / Đánh giá Giai đoạn 1.",
        "Đợt 2 (50% giá trị còn lại): Thanh toán sau khi hoàn tất thẩm xét hồ sơ, duyệt Bản Demo Giấy chứng nhận và trước khi bàn giao Giấy chứng nhận bản gốc.",
    ]
    payment_md = "\n".join(f"{chr(ord('a') + idx)}. {term}" for idx, term in enumerate(payment_terms))

    special_notes = list(quotation.special_notes or quotation.assumptions_vi or [])
    if analysis.requires_product_testing and not any("chưa bao gồm chi phí, thời gian" in n.lower() for n in special_notes):
        special_notes.append(
            "Lưu ý Thực phẩm / Nông sản: Báo giá trên chưa bao gồm chi phí, thời gian và công việc gửi mẫu thử nghiệm chỉ tiêu an toàn/đất/nước tại phòng thử nghiệm độc lập đạt chuẩn ISO/IEC 17025."
        )
    if has_cert_q and not any("iaf" in n.lower() for n in special_notes):
        special_notes.append(
            "Phí sử dụng dấu Công nhận quốc tế (IAF) là tùy chọn theo nhu cầu khách hàng (hiện đang tính = "
            + ("đã bao gồm trong bảng giá" if profile.include_iaf_mark else "0 VND / không đăng ký")
            + ")."
        )
    notes_md = "\n".join(f"- {n}" for n in special_notes)

    docs_table = "\n".join(
        f"| {idx + 1} | {doc} | Theo chuẩn {standards_str} |"
        for idx, doc in enumerate(ctx["docs_list"])
    )
    codes_row = ""
    if codes and (codes.primary_hs_codes or codes.primary_iaf_ea_codes or codes.primary_vsic_codes):
        codes_row = (
            f"| **Phân loại HS Code & Mã ngành** | HS: `{', '.join(codes.primary_hs_codes[:3]) or 'N/A'}` "
            f"| IAF/EA: `{', '.join(codes.primary_iaf_ea_codes[:2]) or 'N/A'}` "
            f"| VSIC: `{', '.join(codes.primary_vsic_codes[:2]) or 'N/A'}` |\n"
        )

    mandays_note = quotation.estimated_mandays_note or (
        f"Tổng định mức đào tạo PA1: {quotation.option_1_totals.total_mandays or 6:g} mandays"
    )

    md = f"""---
title: "BÁO GIÁ DỊCH VỤ ĐÀO TẠO VÀ ĐÁNH GIÁ CHỨNG NHẬN"
document_code: "{q_code}"
version: "1.0"
encoding: "UTF-8 (Unicode NFC — Tuân thủ TCVN 6909:2001)"
paper_size: "A4 (8.27 x 11.69 inch)"
margins_inch:
  top: 0.79
  bottom: 0.79
  left: 1.18
  right: 0.59
  gutter: 0
paragraph_style:
  indent_left: 0
  indent_right: 0
  space_before_pt: 6
  space_after_pt: 6
  line_spacing: "Single (1.0)"
---

> **[HEADER_BANNER — Căn giữa, bề rộng tối đa 6.50 inch (Portrait)]**
> **[LOGO]** `{org.org_name}` | **SỐ BÁO GIÁ:** `{q_code}` | **Ngày:** `{issue_date}`

---

# {"BÁO GIÁ DỊCH VỤ ĐÀO TẠO XÂY DỰNG HỆ THỐNG VÀ ĐÁNH GIÁ CHỨNG NHẬN" if has_cert_q else "BÁO GIÁ DỊCH VỤ TƯ VẤN & ĐÀO TẠO HỆ THỐNG"} `{standards_str}`

## A. THÔNG TIN ĐĂNG KÝ {"CHỨNG NHẬN" if has_cert_q else "DỊCH VỤ"}

| Hạng mục | Thông tin Khách hàng |
| :--- | :--- |
| **Tên đơn vị / Khách hàng** | **{profile.company_name}** |
| **Mã số thuế / Số ĐKKD** | `{profile.tax_code or 'Đang cập nhật'}` |
| **Địa chỉ trụ sở** | {hq_addr} *({'Có đánh giá' if profile.hq_is_audit_site else 'Không đánh giá'})* |
| **Địa chỉ xưởng sản xuất** | {factory_line} *({'Có đánh giá' if profile.factory_is_audit_site else 'Không đánh giá'})* |
| **Địa điểm đánh giá chứng nhận ({profile.audit_sites_count:02d} địa điểm)** | {audit_sites_summary} |
| **Lĩnh vực / Phạm vi sản phẩm** | {profile.business_scope or standards_str} |
{codes_row}| **Quy mô phân hạng** | **{scale_name}** ({f"Vùng trồng/nuôi `{f'{profile.farming_area_ha:g}'.replace('.', ',')} ha` — " if profile.farming_area_ha is not None else ""}`{profile.total_employees}` nhân sự, `{profile.department_count}` phòng ban/địa điểm) |
| **Tiêu chuẩn đề xuất** | `{standards_str}` |

## B. THÔNG TIN CHUYÊN VIÊN PHỤ TRÁCH

| Hạng mục | Thông tin Đơn vị Tư vấn / Chứng nhận |
| :--- | :--- |
| **Đơn vị thực hiện** | **{org.org_name}** |
| **Chuyên viên phụ trách** | {profile.sales_rep.full_name} — {profile.sales_rep.department} |
| **Điện thoại / Hotline** | {profile.sales_rep.phone} / Hotline: {org.org_hotline} |
| **Email / Website** | {profile.sales_rep.email} | {org.org_website} |

## C. PHƯƠNG ÁN BÁO GIÁ

*(Đơn vị tiền tệ: `{currency}` | Định mức thời lượng tham khảo: {mandays_note} | Thuế GTGT (VAT): `{quotation.vat_rate_percent}%`.)*
{fx_block}

{opt1_md}
{opt2_md}
{compare_table}

{f"""**Chi phí duy trì hiệu lực chứng nhận (Chu kỳ 03 năm):**
- **Đánh giá giám sát định kỳ Năm thứ 2:** `{surv_y2_disp}`
- **Đánh giá giám sát định kỳ Năm thứ 3:** `{surv_y3_disp}`""" if has_cert_q else "**Phạm vi dịch vụ:** *Báo giá không bao gồm lệ phí đánh giá chứng nhận & giám sát thường niên bên thứ 3.*"}

## D. ĐIỀU KIỆN THANH TOÁN VÀ GHI CHÚ

### I. Tiến độ Thanh toán và Hiệu lực Báo giá

#### 1. Tiến độ thanh toán

{payment_md}

#### 2. Ghi chú và hiệu lực báo giá

- Báo giá có hiệu lực trong vòng `{quotation.validity_days}` ngày kể từ ngày `{issue_date}`.
{notes_md}

---

<!-- PAGE_BREAK -->

## E. PHỤ LỤC 1A: DANH MỤC TÀI LIỆU HỆ THỐNG DỰ KIẾN

| STT | Nhóm tài liệu / Hồ sơ dự kiến xây dựng | Ghi chú áp dụng |
| :---: | :--- | :--- |
{docs_table}

---

> **[FOOTER_BANNER — Căn giữa, bề rộng tối đa 6.50 inch (Portrait)]**
> **`{org.org_slogan}`**
> Địa chỉ: `{org.org_address}` | Hotline: `{org.org_hotline}` | Email: `{org.org_email}` | Website: `{org.org_website}` | **Trang X / Y**
"""
    return normalize_nfc(md)


def build_proposal_markdown(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    codes: ProductCodeScanResult,
    roadmap: MethodologyRoadmap,
    quotation: QuotationProposal,
) -> str:
    """Backward-compatible wrapper returning TCVN 6909:2001 methodology Markdown."""
    _ = quotation
    return render_methodology_markdown(profile, analysis, codes, roadmap)


# ==============================================================================
# 2. HTML EXPORTERS (PRINTABLE A4 DOCUMENT + 12-SLIDE INTERACTIVE DECK)
# ==============================================================================
def _inline_md_to_html(text: str) -> str:
    escaped = html.escape(text)
    escaped = escaped.replace("&lt;br&gt;", "<br>")
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", escaped)
    escaped = re.sub(r"\*(.+?)\*", r"<em>\1</em>", escaped)
    escaped = re.sub(r"`(.+?)`", r"<code>\1</code>", escaped)
    return escaped


def _markdown_block_to_html(md_block: str, chart_svgs: dict[str, str] | None = None) -> str:
    lines = md_block.splitlines()
    out: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if not line or line == "---":
            i += 1
            continue
        chart_m = re.match(r"^<!--\s*CHART:\s*([A-Z0-9_]+)\s*-->$", line)
        if chart_m:
            ckey = chart_m.group(1)
            if chart_svgs and ckey in chart_svgs:
                out.append(chart_svgs[ckey])
            i += 1
            continue
        if line.startswith("> **[HEADER_BANNER") or line.startswith("> **[FOOTER_BANNER"):
            while i < len(lines) and lines[i].strip().startswith(">"):
                i += 1
            continue
        if line.startswith("# "):
            out.append(f"<h1 class='doc-title'>{_inline_md_to_html(line[2:].strip())}</h1>")
            i += 1
            continue
        if line.startswith("## "):
            out.append(f"<h2 class='h-level-1'>{_inline_md_to_html(line[3:].strip())}</h2>")
            i += 1
            continue
        if line.startswith("### "):
            out.append(f"<h3 class='h-level-2'>{_inline_md_to_html(line[4:].strip())}</h3>")
            i += 1
            continue
        if line.startswith("#### "):
            out.append(f"<h4 class='h-level-3'>{_inline_md_to_html(line[5:].strip())}</h4>")
            i += 1
            continue
        if line.startswith(">"):
            quote_lines = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                q = lines[i].strip().lstrip(">").strip()
                if q:
                    quote_lines.append(_inline_md_to_html(q))
                i += 1
            out.append(f"<div class='callout-box'>{'<br>'.join(quote_lines)}</div>")
            continue
        if line.startswith("|") and i + 1 < len(lines) and lines[i + 1].strip().startswith("|"):
            headers = [c.strip() for c in line.strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                cells = [c.strip() for c in lines[i].strip("|").split("|")]
                rows.append(cells)
                i += 1
            thead = "<thead><tr>" + "".join(f"<th>{_inline_md_to_html(h)}</th>" for h in headers) + "</tr></thead>"
            tbody_rows = ["<tr>" + "".join(f"<td>{_inline_md_to_html(c)}</td>" for c in r) + "</tr>" for r in rows]
            tbody = "<tbody>" + "".join(tbody_rows) + "</tbody>"
            out.append(f"<table>{thead}{tbody}</table>")
            continue
        if line.startswith(("- ", "+ ", "• ")):
            raw_line = lines[i]
            lead = len(raw_line) - len(raw_line.lstrip(" "))
            is_sub = line.startswith("+ ") or lead >= 5
            ul_cls = "bullet-l2" if is_sub else "bullet-l1"
            items = []
            while i < len(lines) and lines[i].strip().startswith(("- ", "+ ", "• ")):
                cur_raw = lines[i]
                cur_strip = cur_raw.strip()
                cur_lead = len(cur_raw) - len(cur_raw.lstrip(" "))
                cur_is_sub = cur_strip.startswith("+ ") or cur_lead >= 5
                if cur_is_sub != is_sub:
                    break
                items.append(f"<li>{_inline_md_to_html(cur_strip[2:].strip())}</li>")
                i += 1
            out.append(f"<ul class='{ul_cls}'>" + "".join(items) + "</ul>")
            continue
        if re.match(r"^[a-z]\.\s+", line):
            out.append(f"<p class='h-level-4'>{_inline_md_to_html(line)}</p>")
            i += 1
            continue
        out.append(f"<p>{_inline_md_to_html(line)}</p>")
        i += 1
    return "\n".join(out)


def _strip_yaml_frontmatter(md_text: str) -> str:
    if md_text.startswith("---"):
        parts = md_text.split("---", 2)
        if len(parts) == 3:
            return parts[2].strip()
    return md_text


def render_document_html(
    md_text: str,
    title: str,
    doc_code: str,
    *,
    settings: Any | None = None,
    chart_svgs: dict[str, str] | None = None,
    org_identity: _OrgIdentity | None = None,
) -> str:
    """Convert TCVN 6909:2001 Markdown to printable A4 HTML (Portrait + Landscape + inline SVGs)."""
    org = org_identity or _get_org_identity(settings)
    body_md = _strip_yaml_frontmatter(normalize_nfc(md_text))
    tokens = re.split(
        r"(<!--\s*SECTION_BREAK:\s*LANDSCAPE_START\s*-->|<!--\s*SECTION_BREAK:\s*PORTRAIT_RESUME\s*-->|<!--\s*PAGE_BREAK\s*-->)",
        body_md,
    )

    header_html = (
        "<div class='doc-header-banner'>"
        f"<div class='banner-org'>{html.escape(org.org_name)}</div>"
        f"<div class='banner-meta'>Mã hiệu: {html.escape(doc_code)} &nbsp;|&nbsp; {html.escape(title)}</div>"
        "</div>"
    )
    footer_html = (
        "<div class='doc-footer-banner'>"
        f"<div class='footer-slogan'>{html.escape(org.org_slogan)}</div>"
        f"<div class='footer-contact'>Địa chỉ: {html.escape(org.org_address)} &nbsp;|&nbsp; "
        f"Hotline: {html.escape(org.org_hotline)} &nbsp;|&nbsp; Email: {html.escape(org.org_email)} &nbsp;|&nbsp; "
        f"Website: {html.escape(org.org_website)}</div>"
        "</div>"
    )

    pages_html: list[str] = []
    mode = "portrait"
    for tok in tokens:
        t = tok.strip()
        if not t:
            continue
        if "LANDSCAPE_START" in t:
            mode = "landscape"
            continue
        if "PORTRAIT_RESUME" in t:
            mode = "portrait"
            continue
        if "PAGE_BREAK" in t:
            continue
        block_html = _markdown_block_to_html(t, chart_svgs=chart_svgs)
        if not block_html.strip():
            continue
        css_cls = "page-landscape" if mode == "landscape" else "page-portrait"
        pages_html.append(
            f"<section class='{css_cls}'>"
            f"{header_html}"
            f"<main class='page-content'>{block_html}</main>"
            f"{footer_html}"
            "</section>"
        )

    full_html = f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html.escape(title)} — {html.escape(doc_code)}</title>
<style>
@charset "UTF-8";

@page {{
    size: A4 portrait;
    margin: 0.79in 0.59in 0.79in 1.18in;
}}

@page landscape {{
    size: A4 landscape;
    margin: 0.79in 0.59in 0.79in 1.18in;
}}

body {{
    font-family: "Times New Roman", "Liberation Serif", serif;
    font-size: 12pt;
    color: #111111;
    background: #E9EDF2;
    margin: 0;
    padding: 0;
}}

p, li {{
    margin-left: 0;
    margin-right: 0;
    text-indent: 0;
    margin-top: 6pt;
    margin-bottom: 6pt;
    line-height: 1.15;
    text-align: justify;
}}

ul {{
    padding-left: 18pt;
    margin-top: 4pt;
    margin-bottom: 6pt;
}}

.page-portrait {{
    width: 8.27in;
    min-height: 11.69in;
    padding: 0.79in 0.59in 0.79in 1.18in;
    box-sizing: border-box;
    margin: 14px auto;
    background: #FFFFFF;
    box-shadow: 0 2px 12px rgba(0, 0, 0, 0.12);
    page-break-after: always;
    break-after: page;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
}}

.page-landscape {{
    page: landscape;
    width: 11.69in;
    min-height: 8.27in;
    padding: 0.79in 0.59in 0.79in 1.18in;
    box-sizing: border-box;
    margin: 14px auto;
    background: #FFFFFF;
    box-shadow: 0 2px 12px rgba(0, 0, 0, 0.12);
    page-break-before: always;
    break-before: page;
    page-break-after: always;
    break-after: page;
    display: flex;
    flex-direction: column;
    justify-content: space-between;
}}

.doc-header-banner {{
    width: 100%;
    max-width: 100%;
    margin: 0 auto 10pt auto;
    text-align: center;
    border-bottom: 1.5pt solid #0B3D91;
    padding-bottom: 5pt;
    box-sizing: border-box;
    overflow: hidden;
}}

.chart-figure {{
    margin: 10pt 0 12pt 0;
    padding: 0;
    text-align: center;
    page-break-inside: avoid;
    break-inside: avoid;
}}

.chart-figure svg {{
    display: block;
    margin: 0 auto;
    max-width: 100%;
    height: auto;
}}

.chart-figure figcaption {{
    margin-top: 5pt;
    font-size: 10.5pt;
    font-style: italic;
    color: #475569;
    text-align: center;
}}

.banner-org {{
    font-weight: bold;
    font-size: 10.5pt;
    color: #0B3D91;
    letter-spacing: 0.2pt;
}}

.banner-meta {{
    font-size: 9.5pt;
    color: #333333;
    margin-top: 2pt;
}}

.doc-footer-banner {{
    width: 100%;
    max-width: 100%;
    margin: 12pt auto 0 auto;
    text-align: center;
    border-top: 1pt solid #0B3D91;
    padding-top: 5pt;
    box-sizing: border-box;
    overflow: hidden;
}}

.footer-slogan {{
    font-weight: bold;
    font-size: 9.5pt;
    color: #0B3D91;
}}

.footer-contact {{
    font-size: 8.5pt;
    color: #444444;
    margin-top: 2pt;
}}

.page-content {{
    flex: 1 0 auto;
}}

h1.doc-title {{
    font-size: 15pt;
    text-align: center;
    color: #0B3D91;
    margin-top: 6pt;
    margin-bottom: 10pt;
    text-transform: uppercase;
}}

h2.h-level-1 {{
    font-size: 13pt;
    color: #0B3D91;
    border-bottom: 0.75pt solid #D0D7E2;
    padding-bottom: 3pt;
    margin-left: 0;
    margin-top: 10pt;
    margin-bottom: 6pt;
}}

h3.h-level-2 {{
    font-size: 12pt;
    color: #1B365D;
    margin-left: 0.20in;
    margin-top: 8pt;
    margin-bottom: 6pt;
}}

h4.h-level-3 {{
    font-size: 12pt;
    color: #111111;
    margin-left: 0.40in;
    margin-top: 6pt;
    margin-bottom: 6pt;
}}

p.h-level-4 {{
    margin-left: 0.60in;
    padding-left: 0.20in;
    text-indent: -0.20in;
    margin-top: 6pt;
    margin-bottom: 6pt;
}}

ul.bullet-l1 {{
    margin-left: 0.80in;
    padding-left: 0.18in;
    margin-top: 4pt;
    margin-bottom: 6pt;
    list-style-type: disc;
}}

ul.bullet-l2 {{
    margin-left: 1.00in;
    padding-left: 0.18in;
    margin-top: 2pt;
    margin-bottom: 6pt;
    list-style-type: circle;
}}

.callout-box {{
    border-left: 3pt solid #B91C1C;
    background: #FEF2F2;
    padding: 8pt 10pt;
    margin-top: 6pt;
    margin-bottom: 6pt;
    font-size: 11pt;
    line-height: 1.15;
}}

code {{
    font-family: "Times New Roman", serif;
    font-weight: bold;
    color: #0B3D91;
}}

table {{
    width: 100%;
    border-collapse: collapse;
    table-layout: auto;
    margin-top: 6pt;
    margin-bottom: 6pt;
    font-size: 10.5pt;
}}

thead {{
    display: table-header-group;
}}

tr {{
    page-break-inside: avoid;
    break-inside: avoid;
}}

th, td {{
    border: 0.75pt solid #8896A6;
    padding: 4pt 5pt;
    vertical-align: top;
    line-height: 1.15;
}}

th {{
    background: #0B3D91;
    color: #FFFFFF;
    text-align: center;
    font-weight: bold;
}}

.page-landscape table {{
    font-size: 9pt;
}}

@media print {{
    body {{
        background: #FFFFFF;
    }}
    .page-portrait, .page-landscape {{
        margin: 0;
        padding: 0;
        width: 100%;
        min-height: auto;
        box-shadow: none;
    }}
}}
</style>
</head>
<body>
{''.join(pages_html)}
</body>
</html>
"""
    return normalize_nfc(full_html)


def build_proposal_html(title: str, md_text: str, svgs: dict[str, str]) -> str:
    """Backward-compatible wrapper calling render_document_html."""
    return render_document_html(md_text, title=title, doc_code="ISOCERT-PPL", chart_svgs=svgs)


def render_presentation_html(
    deck: SlideDeckProposal,
    *,
    settings: Any | None = None,
    chart_svgs: dict[str, str] | None = None,
) -> str:
    """Export interactive 16:9 HTML Pitch Deck with PA1 <-> PA2 navigation, KPI cards, tables & inline SVGs."""
    org = _get_org_identity(settings)
    slides_html: list[str] = []
    slide_options_html: list[str] = []
    total = len(deck.slides)

    for idx, sl in enumerate(deck.slides):
        sid = sl.slide_id or f"slide_{sl.index}"
        opt_cls = f"opt-{(sl.option_tag or 'default').lower()}"
        is_cover = idx == 0 or sl.layout_kind == "cover"
        slide_options_html.append(
            f"<option value='{html.escape(sid)}'>Trang {sl.index}: {html.escape(sl.title[:56])}</option>"
        )

        nav_html = ""
        if sl.nav_buttons:
            btns = []
            for btn in sl.nav_buttons:
                tid = html.escape(btn.get("target_slide_id", ""))
                lbl = html.escape(btn.get("label", ""))
                active_cls = "nav-pill active" if btn.get("style") == "active" else "nav-pill"
                btns.append(
                    f"<button type='button' class='{active_cls}' onclick=\"goToSlideId('{tid}')\">{lbl}</button>"
                )
            nav_html = f"<div class='nav-tabs-bar'>{''.join(btns)}</div>"

        kpi_html = ""
        if sl.kpi_cards:
            cards = []
            for ci, c in enumerate(sl.kpi_cards[:4]):
                cards.append(
                    f"<div class='kpi-card kpi-idx-{ci}'>"
                    f"<div class='kpi-lbl'>{html.escape(c.get('label', ''))}</div>"
                    f"<div class='kpi-val'>{html.escape(c.get('value', ''))}</div>"
                    f"<div class='kpi-note'>{html.escape(c.get('note', ''))}</div>"
                    "</div>"
                )
            kpi_html = f"<div class='kpi-grid cols-{min(len(sl.kpi_cards), 4)}'>{''.join(cards)}</div>"

        bullets_html = (
            "<ul class='slide-bullets'>" + "".join(f"<li>{html.escape(b)}</li>" for b in sl.bullets) + "</ul>"
            if sl.bullets
            else ""
        )

        table_html = ""
        if sl.table_headers:
            th = "".join(f"<th>{html.escape(h)}</th>" for h in sl.table_headers)
            trs = "".join(
                "<tr>" + "".join(f"<td>{html.escape(c)}</td>" for c in row) + "</tr>"
                for row in sl.table_rows
            )
            table_html = f"<div class='table-wrap'><table><thead><tr>{th}</tr></thead><tbody>{trs}</tbody></table></div>"

        chart_html = ""
        if sl.chart_key and chart_svgs and sl.chart_key in chart_svgs:
            chart_html = f"<div class='slide-chart'>{chart_svgs[sl.chart_key]}</div>"

        callout_cls = "slide-callout legal-alert" if sl.slide_id == "legal" else "slide-callout"
        callout_html = f"<div class='{callout_cls}'>{html.escape(sl.callout)}</div>" if sl.callout else ""

        notes_html = (
            f"<div class='speaker-notes'><strong>Gợi ý lời thoại Sales:</strong> {html.escape(sl.speaker_notes)}</div>"
            if sl.speaker_notes
            else ""
        )

        body_order = (
            f"{nav_html}{kpi_html}{table_html}{bullets_html}{chart_html}{callout_html}"
            if sl.layout_kind == "quotation_compare"
            else f"{nav_html}{kpi_html}{bullets_html}{table_html}{chart_html}{callout_html}"
        )

        cover_cls = " cover-slide" if is_cover else ""
        active_slide_cls = " is-active" if idx == 0 else ""

        slides_html.append(
            f"<section class='slide {opt_cls}{cover_cls}{active_slide_cls}' data-slide-id='{html.escape(sid)}' data-slide-index='{idx}'>"
            f"<div class='slide-header'>"
            f"  <div class='slide-title-wrap'>"
            f"    <div class='slide-kicker'>{html.escape(org.org_short_name)}</div>"
            f"    <h2>{html.escape(sl.title)}</h2>"
            f"    {f'<p class=\"subtitle\">{html.escape(sl.subtitle)}</p>' if sl.subtitle else ''}"
            f"  </div>"
            f"  <div class='slide-badge'>Trang {sl.index} / {total}</div>"
            f"</div>"
            f"<div class='slide-body'>{body_order}</div>"
            f"{notes_html}"
            f"<div class='slide-foot'>{html.escape(org.org_slogan)}  |  Hotline: {html.escape(org.org_hotline)}  |  {html.escape(org.org_website)}</div>"
            "</section>"
        )

    doc = f"""<!DOCTYPE html>
<html lang="vi">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html.escape(deck.deck_title)}</title>
<style>
* {{ box-sizing: border-box; }}
body {{
  font-family: "Segoe UI", system-ui, -apple-system, sans-serif;
  background: #0F172A;
  margin: 0;
  padding: 68px 18px 28px 18px;
  color: #1E293B;
}}
.deck-toolbar {{
  position: fixed;
  top: 0; left: 0; right: 0;
  height: 54px;
  background: #0B1930;
  border-bottom: 1px solid #1E3A5F;
  display: flex;
  align-items: center;
  justify-content: space-between;
  padding: 0 18px;
  z-index: 1000;
  gap: 10px;
  color: #E2E8F0;
}}
.tb-group {{ display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }}
.tb-btn {{
  background: #1E293B;
  color: #F8FAFC;
  border: 1px solid #334155;
  border-radius: 6px;
  padding: 6px 11px;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.15s ease;
}}
.tb-btn:hover {{ background: #2563EB; border-color: #3B82F6; }}
.tb-btn.accent-pa1 {{ background: #0B3D91; border-color: #3B82F6; }}
.tb-btn.accent-pa2 {{ background: #0F766E; border-color: #14B8A6; }}
.tb-btn.accent-cmp {{ background: #B45309; border-color: #F59E0B; }}
.tb-select {{
  background: #1E293B;
  color: #F8FAFC;
  border: 1px solid #334155;
  border-radius: 6px;
  padding: 5px 8px;
  font-size: 12.5px;
  max-width: 280px;
}}
.deck-stage {{ max-width: 1120px; margin: 0 auto; }}
.slide {{
  display: none;
  width: 100%;
  min-height: 620px;
  background: #FFFFFF;
  border-radius: 12px;
  overflow: hidden;
  box-shadow: 0 16px 40px rgba(0, 0, 0, 0.42);
  flex-direction: column;
  justify-content: space-between;
  margin-bottom: 24px;
  page-break-after: always;
}}
.slide.is-active {{ display: flex; }}
body.overview-mode .slide {{ display: flex; }}
.slide-header {{
  background: #0B3D91;
  color: #FFFFFF;
  padding: 16px 28px 14px 28px;
  display: flex;
  justify-content: space-between;
  align-items: flex-start;
  gap: 16px;
}}
.slide.opt-pa2 .slide-header {{ background: #0F766E; }}
.slide.opt-timeline .slide-header {{ background: #B45309; }}
.slide.cover-slide {{ background: linear-gradient(145deg, #07265C 0%, #0B3D91 70%, #0F766E 100%); color: #FFFFFF; }}
.slide.cover-slide .slide-header {{ background: transparent; padding-top: 28px; }}
.slide.cover-slide .slide-kicker {{ color: #93C5FD; }}
.slide.cover-slide h2 {{ font-size: 28px; color: #FFFFFF; }}
.slide.cover-slide .subtitle {{ color: #E2E8F0; font-size: 17px; }}
.slide.cover-slide .slide-bullets li {{ color: #F1F5F9; }}
.slide.cover-slide .kpi-card {{ background: rgba(7, 38, 92, 0.72); border-color: rgba(147, 197, 253, 0.4); }}
.slide.cover-slide .kpi-lbl {{ color: #CBD5E1; }}
.slide.cover-slide .kpi-val {{ color: #FFFFFF; }}
.slide.cover-slide .kpi-note {{ color: #E2E8F0; }}
.slide.cover-slide .slide-foot {{ background: rgba(15, 118, 110, 0.9); color: #FFFFFF; border-top: none; }}
.slide-kicker {{ font-size: 11px; font-weight: 700; letter-spacing: 0.06em; opacity: 0.85; text-transform: uppercase; }}
.slide-header h2 {{ margin: 3px 0 3px 0; font-size: 21px; line-height: 1.25; }}
.subtitle {{ margin: 0; font-size: 13px; color: #E2E8F0; }}
.slide-badge {{
  background: rgba(255,255,255,0.16);
  padding: 5px 11px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 700;
  white-space: nowrap;
}}
.slide-body {{ padding: 16px 28px 12px 28px; flex: 1; display: flex; flex-direction: column; gap: 12px; }}
.nav-tabs-bar {{ display: flex; flex-wrap: wrap; gap: 8px; padding-bottom: 4px; }}
.nav-pill {{
  background: #F1F5F9;
  color: #1E293B;
  border: 1px solid #CBD5E1;
  border-radius: 999px;
  padding: 7px 14px;
  font-size: 12.5px;
  font-weight: 600;
  cursor: pointer;
  transition: all 0.16s ease;
}}
.nav-pill:hover {{ background: #DBEAFE; border-color: #2563EB; color: #0B3D91; transform: translateY(-1px); }}
.nav-pill.active {{ background: #0B3D91; color: #FFFFFF; border-color: #0B3D91; box-shadow: 0 3px 10px rgba(11, 61, 145, 0.25); }}
.slide.opt-pa2 .nav-pill.active {{ background: #0F766E; border-color: #0F766E; }}
.slide.opt-timeline .nav-pill.active {{ background: #B45309; border-color: #B45309; }}
.kpi-grid {{ display: grid; gap: 12px; }}
.kpi-grid.cols-3 {{ grid-template-columns: repeat(3, 1fr); }}
.kpi-grid.cols-4 {{ grid-template-columns: repeat(4, 1fr); }}
.kpi-card {{
  background: #F8FAFC;
  border: 1px solid #CBD5E1;
  border-top: 4px solid #0B3D91;
  border-radius: 8px;
  padding: 10px 13px;
}}
.kpi-card.kpi-idx-1 {{ border-top-color: #0F766E; }}
.kpi-card.kpi-idx-2 {{ border-top-color: #B45309; }}
.kpi-lbl {{ font-size: 10.5px; font-weight: 700; color: #475569; text-transform: uppercase; letter-spacing: 0.03em; }}
.kpi-val {{ font-size: 17px; font-weight: 800; color: #0B3D91; margin: 3px 0; }}
.kpi-card.kpi-idx-1 .kpi-val {{ color: #0F766E; }}
.kpi-note {{ font-size: 11.5px; color: #334155; }}
.slide-bullets {{ margin: 0; padding-left: 0; list-style: none; }}
.slide-bullets li {{
  position: relative;
  padding-left: 18px;
  margin: 6px 0;
  font-size: 14px;
  line-height: 1.48;
}}
.slide-bullets li::before {{ content: "▪"; position: absolute; left: 0; color: #0B3D91; font-weight: 700; }}
.slide.cover-slide .slide-bullets li::before {{ color: #5EEAD4; }}
.table-wrap {{ overflow-x: auto; }}
table {{ width: 100%; border-collapse: collapse; font-size: 12.8px; }}
th, td {{ border: 1px solid #CBD5E1; padding: 7px 9px; text-align: left; vertical-align: middle; line-height: 1.35; }}
th {{ background: #0B3D91; color: #FFFFFF; font-weight: 700; }}
.slide.opt-pa2 th {{ background: #0F766E; }}
.slide.opt-timeline th {{ background: #B45309; }}
tbody tr:nth-child(even) td {{ background: #F0F6FF; }}
.slide.opt-pa2 tbody tr:nth-child(even) td {{ background: #F0FDFA; }}
td:first-child {{ font-weight: 700; color: #0F172A; }}
.slide-chart {{ text-align: center; margin-top: 4px; }}
.slide-chart svg {{ max-width: 100%; height: auto; max-height: 290px; }}
.slide-chart figcaption {{ font-size: 11px; color: #475569; font-style: italic; margin-top: 4px; }}
.slide-callout {{
  padding: 10px 14px;
  background: #FFFBEB;
  border-left: 4px solid #B45309;
  border-radius: 6px;
  color: #78350F;
  font-size: 13px;
  font-weight: 600;
}}
.slide.opt-pa2 .slide-callout {{ background: #F0FDFA; border-left-color: #0F766E; color: #115E59; }}
.slide-callout.legal-alert {{ background: #FEF2F2; border-left-color: #DC2626; color: #7F1D1D; }}
.speaker-notes {{
  margin: 0 28px 10px 28px;
  padding: 9px 13px;
  background: #F1F5F9;
  border-left: 3px solid #64748B;
  border-radius: 6px;
  font-size: 12px;
  color: #334155;
}}
body.hide-notes .speaker-notes {{ display: none; }}
.slide-foot {{
  padding: 8px 24px;
  border-top: 1px solid #E2E8F0;
  font-size: 11px;
  color: #64748B;
  text-align: center;
  background: #F8FAFC;
}}
@media print {{
  body {{ background: #FFFFFF; padding: 0; }}
  .deck-toolbar, .speaker-notes {{ display: none !important; }}
  .slide {{ display: flex !important; box-shadow: none; margin: 0 0 12px 0; border-radius: 0; min-height: auto; }}
}}
</style>
</head>
<body>
<header class="deck-toolbar">
  <div class="tb-group">
    <button type="button" class="tb-btn" onclick="stepSlide(-1)">◀ Trước</button>
    <select id="slideSelector" class="tb-select" onchange="goToSlideId(this.value)">
      {''.join(slide_options_html)}
    </select>
    <button type="button" class="tb-btn" onclick="stepSlide(1)">Tiếp ▶</button>
  </div>
  <div class="tb-group">
    <button type="button" class="tb-btn accent-cmp" onclick="goToSlideId('compare_hub')" title="Phím tắt C">So sánh PA1/PA2</button>
    <button type="button" class="tb-btn accent-pa1" onclick="goToSlideId('method_pa1')" title="Phím tắt 1">PA1 (08 bước)</button>
    <button type="button" class="tb-btn accent-pa2" onclick="goToSlideId('method_pa2')" title="Phím tắt 2">PA2 (05 bước)</button>
    <button type="button" class="tb-btn" onclick="goToSlideId('timeline')" title="Phím tắt T">Tiến độ</button>
    <button type="button" class="tb-btn" onclick="toggleOverview()" id="btnOverview">Xem toàn bộ</button>
    <button type="button" class="tb-btn" onclick="toggleNotes()" id="btnNotes">Ẩn lời thoại</button>
  </div>
</header>
<main class="deck-stage">
{''.join(slides_html)}
</main>
<script>
const slides = Array.from(document.querySelectorAll('.slide'));
let currentIdx = 0;
function showSlide(idx) {{
  if (!slides.length) return;
  currentIdx = Math.max(0, Math.min(slides.length - 1, idx));
  slides.forEach((el, i) => el.classList.toggle('is-active', i === currentIdx));
  const sel = document.getElementById('slideSelector');
  if (sel) sel.selectedIndex = currentIdx;
  if (document.body.classList.contains('overview-mode')) {{
    slides[currentIdx].scrollIntoView({{ behavior: 'smooth', block: 'start' }});
  }} else {{
    window.scrollTo({{ top: 0, behavior: 'smooth' }});
  }}
}}
function stepSlide(delta) {{ showSlide(currentIdx + delta); }}
function goToSlideId(slideId) {{
  const targetIdx = slides.findIndex(el => el.dataset.slideId === slideId);
  if (targetIdx >= 0) showSlide(targetIdx);
}}
function toggleOverview() {{
  document.body.classList.toggle('overview-mode');
  const btn = document.getElementById('btnOverview');
  if (btn) btn.textContent = document.body.classList.contains('overview-mode') ? 'Chế độ trình chiếu' : 'Xem toàn bộ';
}}
function toggleNotes() {{
  document.body.classList.toggle('hide-notes');
  const btn = document.getElementById('btnNotes');
  if (btn) btn.textContent = document.body.classList.contains('hide-notes') ? 'Hiện lời thoại' : 'Ẩn lời thoại';
}}
document.addEventListener('keydown', (e) => {{
  if (e.target && ['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
  if (e.key === 'ArrowRight' || e.key === ' ') {{ e.preventDefault(); stepSlide(1); }}
  else if (e.key === 'ArrowLeft') {{ e.preventDefault(); stepSlide(-1); }}
  else if (e.key === '1') {{ goToSlideId('method_pa1'); }}
  else if (e.key === '2') {{ goToSlideId('method_pa2'); }}
  else if (e.key.toLowerCase() === 'c') {{ goToSlideId('compare_hub'); }}
  else if (e.key.toLowerCase() === 't') {{ goToSlideId('timeline'); }}
}});
</script>
</body>
</html>
"""
    return normalize_nfc(doc)


def render_preview_html(
    doc_type: str,
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    codes: ProductCodeScanResult | None,
    roadmap: MethodologyRoadmap,
    quotation: QuotationProposal,
    deck: SlideDeckProposal,
    *,
    settings: Any | None = None,
) -> str:
    """Render in-memory HTML preview for 'methodology' | 'quotation' | 'slides'."""
    dtype = (doc_type or "").strip().lower()
    pricing_data = load_pricing_catalog()
    chart_svgs = build_all_methodology_charts_svg(profile, analysis, roadmap, pricing_data=pricing_data)
    if dtype == "methodology":
        md = render_methodology_markdown(profile, analysis, codes, roadmap, settings=settings)
        code = roadmap.project_code or "ISOCERT-PPL"
        return render_document_html(
            md,
            f"PHƯƠNG PHÁP LUẬN — {profile.company_name}",
            code,
            settings=settings,
            chart_svgs=chart_svgs,
        )
    if dtype == "quotation":
        md = render_quotation_markdown(profile, analysis, codes, roadmap, quotation, settings=settings)
        qcode = quotation.quotation_code or "ISOCERT-BG"
        return render_document_html(
            md,
            f"BÁO GIÁ — {profile.company_name}",
            qcode,
            settings=settings,
        )
    if dtype == "slides":
        return render_presentation_html(deck, settings=settings, chart_svgs=chart_svgs)
    raise ValueError(f"doc_type không hợp lệ: '{doc_type}' (chỉ hỗ trợ methodology | quotation | slides).")


# ==============================================================================
# 3. DOCX EXPORTER (TCVN 6909:2001 — PORTRAIT -> LANDSCAPE -> PORTRAIT + PNGs)
# ==============================================================================
def apply_standard_page_setup(section: Any, landscape: bool = False) -> None:
    """Apply A4 dimensions, margins 0.79/0.79/1.18/0.59 inch, and gutter 0.0."""
    if landscape:
        section.orientation = WD_ORIENT.LANDSCAPE
        section.page_width = Inches(11.69)
        section.page_height = Inches(8.27)
    else:
        section.orientation = WD_ORIENT.PORTRAIT
        section.page_width = Inches(8.27)
        section.page_height = Inches(11.69)

    section.top_margin = Inches(0.79)
    section.bottom_margin = Inches(0.79)
    section.left_margin = Inches(1.18)
    section.right_margin = Inches(0.59)
    section.gutter = Inches(0.0)
    section.header_distance = Inches(0.30)
    section.footer_distance = Inches(0.30)


def apply_standard_paragraph_style(paragraph: Any) -> None:
    pf = paragraph.paragraph_format
    pf.left_indent = Inches(0.0)
    pf.right_indent = Inches(0.0)
    pf.first_line_indent = Inches(0.0)
    pf.space_before = Pt(6)
    pf.space_after = Pt(6)
    pf.line_spacing = 1.0


def apply_hierarchy_indent(paragraph: Any, level: str) -> None:
    """Apply 6-level stepped indentation (L1=0.0, L2=0.2, L3=0.4, L4=0.6, B1=0.8, B2=1.0)."""
    apply_standard_paragraph_style(paragraph)
    pf = paragraph.paragraph_format
    if level == "L1":
        pf.left_indent = Inches(0.00)
        pf.first_line_indent = Inches(0.00)
    elif level == "L2":
        pf.left_indent = Inches(0.20)
        pf.first_line_indent = Inches(0.00)
    elif level == "L3":
        pf.left_indent = Inches(0.40)
        pf.first_line_indent = Inches(0.00)
    elif level == "L4":
        pf.left_indent = Inches(0.80)
        pf.first_line_indent = Inches(-0.20)
    elif level == "B1":
        pf.left_indent = Inches(0.98)
        pf.first_line_indent = Inches(-0.18)
    elif level == "B2":
        pf.left_indent = Inches(1.18)
        pf.first_line_indent = Inches(-0.18)


def _set_cell_shading(cell: Any, fill_hex: str) -> None:
    shading = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    cell._tc.get_or_add_tcPr().append(shading)


def _set_table_borders(table: Any, color: str = "8896A6", sz: str = "4") -> None:
    tbl_pr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:left w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:bottom w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:right w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:insideH w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:insideV w:val="single" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        "</w:tblBorders>"
    )
    tbl_pr.append(borders)


def _set_banner_border(cell: Any, edge: str = "bottom", color: str = "0B3D91", sz: str = "8") -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    borders = parse_xml(
        f'<w:tcBorders {nsdecls("w")}>'
        f'<w:top w:val="{"single" if edge == "top" else "none"}" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        f'<w:bottom w:val="{"single" if edge == "bottom" else "none"}" w:sz="{sz}" w:space="0" w:color="{color}"/>'
        '<w:left w:val="none"/><w:right w:val="none"/>'
        "</w:tcBorders>"
    )
    tc_pr.append(borders)


def _add_page_number_fields(paragraph: Any) -> None:
    r1 = paragraph.add_run(" | Trang ")
    r1.font.name = "Times New Roman"
    r1.font.size = Pt(8.5)
    r1.font.color.rgb = MUTED

    for field_name, suffix in [("PAGE", " / "), ("NUMPAGES", "")]:
        fld_begin = OxmlElement("w:fldChar")
        fld_begin.set(qn("w:fldCharType"), "begin")
        instr = OxmlElement("w:instrText")
        instr.set(qn("xml:space"), "preserve")
        instr.text = f" {field_name} "
        fld_sep = OxmlElement("w:fldChar")
        fld_sep.set(qn("w:fldCharType"), "separate")
        fld_end = OxmlElement("w:fldChar")
        fld_end.set(qn("w:fldCharType"), "end")

        r = paragraph.add_run()
        r.font.name = "Times New Roman"
        r.font.size = Pt(8.5)
        r.font.color.rgb = MUTED
        r._r.append(fld_begin)
        r._r.append(instr)
        r._r.append(fld_sep)
        r._r.append(fld_end)

        if suffix:
            rs = paragraph.add_run(suffix)
            rs.font.name = "Times New Roman"
            rs.font.size = Pt(8.5)
            rs.font.color.rgb = MUTED


def _apply_header_footer_banners(
    section: Any,
    org: _OrgIdentity,
    doc_code: str,
    header_subtitle: str,
    landscape: bool = False,
) -> None:
    width_in = Inches(9.92 if landscape else 6.50)

    header = section.header
    header.is_linked_to_previous = False
    for p in list(header.paragraphs):
        p.text = ""
    htbl = header.add_table(rows=1, cols=1, width=width_in)
    htbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    htbl.autofit = False
    cell = htbl.cell(0, 0)
    cell.width = width_in
    _set_banner_border(cell, edge="bottom")

    p1 = cell.paragraphs[0]
    p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p1.paragraph_format.space_before = Pt(0)
    p1.paragraph_format.space_after = Pt(2)
    p1.paragraph_format.line_spacing = 1.0

    logo_path = Path(org.org_logo_path) if org.org_logo_path else None
    if logo_path and logo_path.is_file():
        p1.add_run().add_picture(str(logo_path), height=Inches(0.28))
        p1.add_run("  ")

    r_org = p1.add_run(normalize_nfc(org.org_name))
    r_org.bold = True
    r_org.font.name = "Times New Roman"
    r_org.font.size = Pt(9.5)
    r_org.font.color.rgb = NAVY

    p2 = cell.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p2.paragraph_format.space_before = Pt(0)
    p2.paragraph_format.space_after = Pt(2)
    p2.paragraph_format.line_spacing = 1.0
    r_sub = p2.add_run(normalize_nfc(f"Mã hiệu: {doc_code} | {header_subtitle}"))
    r_sub.font.name = "Times New Roman"
    r_sub.font.size = Pt(8.5)
    r_sub.font.color.rgb = MUTED

    footer = section.footer
    footer.is_linked_to_previous = False
    for p in list(footer.paragraphs):
        p.text = ""
    ftbl = footer.add_table(rows=1, cols=1, width=width_in)
    ftbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    ftbl.autofit = False
    fcell = ftbl.cell(0, 0)
    fcell.width = width_in
    _set_banner_border(fcell, edge="top")

    fp1 = fcell.paragraphs[0]
    fp1.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fp1.paragraph_format.space_before = Pt(2)
    fp1.paragraph_format.space_after = Pt(1)
    fp1.paragraph_format.line_spacing = 1.0
    rf1 = fp1.add_run(normalize_nfc(org.org_slogan))
    rf1.bold = True
    rf1.font.name = "Times New Roman"
    rf1.font.size = Pt(8.5)
    rf1.font.color.rgb = NAVY
    _add_page_number_fields(fp1)

    fp2 = fcell.add_paragraph()
    fp2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    fp2.paragraph_format.space_before = Pt(0)
    fp2.paragraph_format.space_after = Pt(0)
    fp2.paragraph_format.line_spacing = 1.0
    rf2 = fp2.add_run(
        normalize_nfc(
            f"Địa chỉ: {org.org_address} | Hotline: {org.org_hotline} | "
            f"Email: {org.org_email} | Website: {org.org_website}"
        )
    )
    rf2.font.name = "Times New Roman"
    rf2.font.size = Pt(8.0)
    rf2.font.color.rgb = MUTED


def _add_formatted_runs(
    paragraph: Any,
    text: str,
    font_size_pt: float = 11.5,
    default_color: RGBColor = DARK,
) -> None:
    clean_text = normalize_nfc(text.replace("<br>", "\n"))
    tokens = re.split(r"(\*\*.*?\*\*|\*[^*]+\*|`[^`]+`)", clean_text)
    for tok in tokens:
        if not tok:
            continue
        bold = False
        italic = False
        color = default_color
        val = tok
        if tok.startswith("**") and tok.endswith("**"):
            bold = True
            val = tok[2:-2]
        elif tok.startswith("*") and tok.endswith("*"):
            italic = True
            val = tok[1:-1]
        elif tok.startswith("`") and tok.endswith("`"):
            bold = True
            color = NAVY
            val = tok[1:-1]
        run = paragraph.add_run(val)
        run.bold = bold
        run.italic = italic
        run.font.name = "Times New Roman"
        run.font.size = Pt(font_size_pt)
        run.font.color.rgb = color


def _set_row_cant_split(row: Any) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:cantSplit"))


def _set_row_repeat_header(row: Any) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:tblHeader"))


def _add_markdown_table(doc: Document, headers: list[str], rows: list[list[str]], landscape: bool) -> None:
    ncols = len(headers)
    if ncols == 0:
        return
    total_width_in = 9.92 if landscape else 6.50
    tbl = doc.add_table(rows=1 + len(rows), cols=ncols)
    tbl.alignment = WD_TABLE_ALIGNMENT.CENTER
    tbl.autofit = False
    _set_table_borders(tbl)

    if ncols >= 10:
        widths = [0.42, 2.75, 0.75] + [(total_width_in - 3.92) / (ncols - 3)] * (ncols - 3)
    elif ncols == 4:
        widths = [0.45, 2.55, 1.75, 1.75] if not landscape else [0.55, 3.6, 2.9, 2.87]
    elif ncols == 3:
        widths = [0.95, 2.05, 3.50]
    elif ncols == 2:
        widths = [2.10, 4.40]
    elif ncols == 5:
        widths = [0.45, 2.55, 0.85, 1.35, 1.30]
    else:
        widths = [total_width_in / ncols] * ncols

    font_sz = 8.5 if ncols >= 10 else 10.0

    hdr_row = tbl.rows[0]
    _set_row_repeat_header(hdr_row)
    _set_row_cant_split(hdr_row)
    for j, h_text in enumerate(headers):
        cell = hdr_row.cells[j]
        cell.width = Inches(widths[j])
        _set_cell_shading(cell, "0B3D91")
        p = cell.paragraphs[0]
        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p.paragraph_format.space_before = Pt(3)
        p.paragraph_format.space_after = Pt(3)
        p.paragraph_format.line_spacing = 1.0
        r = p.add_run(normalize_nfc(h_text.replace("**", "")))
        r.bold = True
        r.font.name = "Times New Roman"
        r.font.size = Pt(font_sz)
        r.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)

    for i, r_data in enumerate(rows):
        row = tbl.rows[i + 1]
        _set_row_cant_split(row)
        is_alt = i % 2 == 1
        for j in range(ncols):
            val = r_data[j] if j < len(r_data) else ""
            cell = row.cells[j]
            cell.width = Inches(widths[j])
            if is_alt:
                _set_cell_shading(cell, "F5F7FA")
            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(3)
            p.paragraph_format.space_after = Pt(3)
            p.paragraph_format.line_spacing = 1.0
            if j == 0 or (ncols >= 10 and j >= 2):
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _add_formatted_runs(p, val, font_size_pt=font_sz)


def export_markdown_to_docx(
    md_text: str,
    output_path: Path,
    doc_code: str,
    header_subtitle: str,
    *,
    settings: Any | None = None,
    chart_pngs: dict[str, tuple[bytes, str]] | None = None,
    org_identity: _OrgIdentity | None = None,
) -> Path:
    """Compile TCVN 6909:2001 Markdown into a formatted A4 Word (.docx) document."""
    org = org_identity or _get_org_identity(settings)
    doc = Document()

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Times New Roman"
    normal_style.font.size = Pt(12)
    normal_style.font.color.rgb = DARK

    sec0 = doc.sections[0]
    apply_standard_page_setup(sec0, landscape=False)
    _apply_header_footer_banners(sec0, org, doc_code, header_subtitle, landscape=False)

    content = _strip_yaml_frontmatter(normalize_nfc(md_text))
    lines = content.splitlines()
    i = 0
    landscape = False

    while i < len(lines):
        raw = lines[i]
        line = raw.strip()
        if not line or line == "---":
            i += 1
            continue

        if "<!-- PAGE_BREAK -->" in line:
            doc.add_page_break()
            i += 1
            continue

        chart_m = re.match(r"^<!--\s*CHART:\s*([A-Z0-9_]+)\s*-->$", line)
        if chart_m:
            ckey = chart_m.group(1)
            if chart_pngs and ckey in chart_pngs:
                png_bytes, caption_txt = chart_pngs[ckey]
                p_img = doc.add_paragraph()
                apply_standard_paragraph_style(p_img)
                p_img.alignment = WD_ALIGN_PARAGRAPH.CENTER
                img_w = Inches(9.50 if landscape else 6.35)
                p_img.add_run().add_picture(io.BytesIO(png_bytes), width=img_w)

                p_cap = doc.add_paragraph()
                apply_standard_paragraph_style(p_cap)
                p_cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
                rc = p_cap.add_run(normalize_nfc(caption_txt))
                rc.italic = True
                rc.font.name = "Times New Roman"
                rc.font.size = Pt(10.5)
                rc.font.color.rgb = MUTED
            i += 1
            continue

        if "<!-- SECTION_BREAK: LANDSCAPE_START -->" in line:
            sec = doc.add_section(WD_SECTION.NEW_PAGE)
            apply_standard_page_setup(sec, landscape=True)
            _apply_header_footer_banners(sec, org, doc_code, "TIẾN ĐỘ THỰC HIỆN CÔNG VIỆC DỰ KIẾN", landscape=True)
            landscape = True
            i += 1
            continue

        if "<!-- SECTION_BREAK: PORTRAIT_RESUME -->" in line:
            sec = doc.add_section(WD_SECTION.NEW_PAGE)
            apply_standard_page_setup(sec, landscape=False)
            _apply_header_footer_banners(sec, org, doc_code, header_subtitle, landscape=False)
            landscape = False
            i += 1
            continue

        if line.startswith("> **[HEADER_BANNER") or line.startswith("> **[FOOTER_BANNER"):
            while i < len(lines) and lines[i].strip().startswith(">"):
                i += 1
            continue

        if line.startswith("# "):
            p = doc.add_paragraph()
            apply_standard_paragraph_style(p)
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            r = p.add_run(normalize_nfc(line[2:].replace("`", "").strip()))
            r.bold = True
            r.font.name = "Times New Roman"
            r.font.size = Pt(14)
            r.font.color.rgb = NAVY
            i += 1
            continue

        if line.startswith("## "):
            p = doc.add_paragraph()
            apply_hierarchy_indent(p, "L1")
            r = p.add_run(normalize_nfc(line[3:].replace("`", "").strip()))
            r.bold = True
            r.font.name = "Times New Roman"
            r.font.size = Pt(13)
            r.font.color.rgb = NAVY
            i += 1
            continue

        if line.startswith("### "):
            p = doc.add_paragraph()
            apply_hierarchy_indent(p, "L2")
            r = p.add_run(normalize_nfc(line[4:].replace("`", "").strip()))
            r.bold = True
            r.font.name = "Times New Roman"
            r.font.size = Pt(12)
            r.font.color.rgb = NAVY
            i += 1
            continue

        if line.startswith("#### "):
            p = doc.add_paragraph()
            apply_hierarchy_indent(p, "L3")
            r = p.add_run(normalize_nfc(line[5:].replace("`", "").strip()))
            r.bold = True
            r.font.name = "Times New Roman"
            r.font.size = Pt(12)
            r.font.color.rgb = DARK
            i += 1
            continue

        if line.startswith(">"):
            quote_lines = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                q = lines[i].strip().lstrip(">").strip()
                if q:
                    quote_lines.append(q)
                i += 1
            box = doc.add_table(rows=1, cols=1)
            box.alignment = WD_TABLE_ALIGNMENT.CENTER
            box.autofit = False
            w_in = Inches(9.92 if landscape else 6.50)
            c = box.cell(0, 0)
            c.width = w_in
            _set_cell_shading(c, "FEF2F2")
            _set_table_borders(box, color="DC2626", sz="6")
            bp = c.paragraphs[0]
            apply_standard_paragraph_style(bp)
            _add_formatted_runs(bp, "\n".join(quote_lines), font_size_pt=11.0, default_color=ALERT_RED)
            continue

        if line.startswith("|") and i + 1 < len(lines) and lines[i + 1].strip().startswith("|"):
            headers = [c.strip() for c in line.strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].strip().startswith("|"):
                rows.append([c.strip() for c in lines[i].strip("|").split("|")])
                i += 1
            _add_markdown_table(doc, headers, rows, landscape=landscape)
            continue

        p = doc.add_paragraph()
        leading_spaces = len(raw) - len(raw.lstrip(" "))
        display_line = line
        if re.match(r"^[a-z]\.\s+", line):
            apply_hierarchy_indent(p, "L4")
        elif line.startswith("+ ") or (line.startswith(("- ", "• ")) and leading_spaces >= 5):
            apply_hierarchy_indent(p, "B2")
            display_line = "– " + line[2:].strip()
        elif line.startswith(("- ", "• ")):
            apply_hierarchy_indent(p, "B1")
            display_line = "• " + line[2:].strip()
        else:
            apply_standard_paragraph_style(p)
        _add_formatted_runs(p, display_line, font_size_pt=11.5)
        i += 1

    output_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output_path))
    return output_path


def write_proposal_docx(
    out_path: Path,
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    roadmap: MethodologyRoadmap,
    quotation: QuotationProposal,
    *,
    codes: ProductCodeScanResult | None = None,
    chart_pngs: dict[str, tuple[bytes, str]] | None = None,
) -> Path:
    """Backward-compatible wrapper producing TCVN 6909:2001 methodology DOCX."""
    _ = quotation
    md_text = render_methodology_markdown(profile, analysis, codes, roadmap)
    pngs = chart_pngs if chart_pngs is not None else build_all_methodology_charts_png(
        profile, analysis, roadmap, pricing_data=load_pricing_catalog()
    )
    return export_markdown_to_docx(
        md_text,
        out_path,
        doc_code=roadmap.project_code or "ISOCERT-PPL",
        header_subtitle=f"PHƯƠNG PHÁP LUẬN — {profile.company_name}",
        chart_pngs=pngs,
    )


# ==============================================================================
# 4. PPTX EXPORTER (16:9 INTERACTIVE DECK VIA LAZY PYTHON-PPTX)
# ==============================================================================
def write_presentation_pptx_lazy(
    out_path: Path,
    deck: SlideDeckProposal,
    *,
    settings: Any | None = None,
    chart_pngs: dict[str, tuple[bytes, str]] | None = None,
) -> tuple[bool, str]:
    """Lazy-import python-pptx to build 16:9 interactive presentation (.pptx) with click hyperlinks & PNG charts."""
    try:
        from pptx import Presentation  # type: ignore[import-untyped]
        from pptx.dml.color import RGBColor as PptxRGB  # type: ignore[import-untyped]
        from pptx.enum.shapes import MSO_SHAPE  # type: ignore[import-untyped]
        from pptx.enum.text import MSO_ANCHOR, PP_ALIGN  # type: ignore[import-untyped]
        from pptx.util import Inches as PInches, Pt as PPt  # type: ignore[import-untyped]
    except ImportError:
        return (
            False,
            "Chưa cài gói optional `[sales]` (`python-pptx`) — đã bỏ qua tệp PPTX và giữ đủ MD/HTML/DOCX/SVG.",
        )

    pil_image_cls = None
    try:
        from PIL import Image as PILImage  # type: ignore[import-untyped]

        pil_image_cls = PILImage
    except ImportError:
        pil_image_cls = None

    org = _get_org_identity(settings)
    c_navy = PptxRGB(0x0B, 0x3D, 0x91)
    c_navy_dark = PptxRGB(0x07, 0x26, 0x5C)
    c_teal = PptxRGB(0x0F, 0x76, 0x6E)
    c_teal_light = PptxRGB(0xF0, 0xFD, 0xFA)
    c_amber = PptxRGB(0xB4, 0x53, 0x09)
    c_amber_bg = PptxRGB(0xFF, 0xFB, 0xEB)
    c_slate = PptxRGB(0x1E, 0x29, 0x3B)
    c_muted = PptxRGB(0x47, 0x55, 0x69)
    c_border = PptxRGB(0xCB, 0xD5, 0xE1)
    c_light_bg = PptxRGB(0xF8, 0xFA, 0xFC)
    c_soft_blue = PptxRGB(0xEF, 0xF6, 0xFF)
    c_white = PptxRGB(0xFF, 0xFF, 0xFF)
    c_alert_bg = PptxRGB(0xFE, 0xF2, 0xF2)
    c_alert_txt = PptxRGB(0x99, 0x1B, 0x1B)
    font_family = "Segoe UI"

    def _theme_accent(option_tag: str) -> Any:
        tag = (option_tag or "").upper()
        if tag == "PA2":
            return c_teal
        if tag == "TIMELINE":
            return c_amber
        return c_navy

    def _set_cell_margins(cell: Any, lr: float = 0.08, tb: float = 0.04) -> None:
        cell.margin_left = PInches(lr)
        cell.margin_right = PInches(lr)
        cell.margin_top = PInches(tb)
        cell.margin_bottom = PInches(tb)
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE

    def _compute_col_widths(headers: list[str], total_width_in: float) -> list[float]:
        ncols = len(headers)
        if ncols == 5 and headers[0].strip().lower() in ("bước", "stt"):
            ratios = [0.06, 0.34, 0.13, 0.17, 0.30]
        elif ncols == 4:
            ratios = [0.22, 0.18, 0.18, 0.42] if "tiến độ" in " ".join(h.lower() for h in headers) else [0.16, 0.16, 0.14, 0.54]
        elif ncols == 3:
            ratios = [0.34, 0.33, 0.33]
        else:
            ratios = [1.0 / max(ncols, 1)] * ncols
        return [total_width_in * r for r in ratios]

    def _add_kpi_cards(
        slide: Any,
        cards: list[dict[str, str]],
        top_in: float,
        accent: Any,
        height_in: float = 0.92,
        dark_mode: bool = False,
    ) -> float:
        if not cards:
            return top_in
        n = min(len(cards), 4)
        left_margin = 0.6
        total_w = 12.13
        gap = 0.18
        card_w = (total_w - gap * (n - 1)) / n

        for i, card in enumerate(cards[:n]):
            cx = left_margin + i * (card_w + gap)
            box = slide.shapes.add_shape(
                MSO_SHAPE.ROUNDED_RECTANGLE,
                PInches(cx),
                PInches(top_in),
                PInches(card_w),
                PInches(height_in),
            )
            box.adjustments[0] = 0.08
            box.fill.solid()
            box.fill.fore_color.rgb = c_navy_dark if dark_mode else c_light_bg
            box.line.color.rgb = c_teal if (dark_mode and i == 1) else (c_border if not dark_mode else PptxRGB(0x3B, 0x82, 0xF6))
            box.line.width = PPt(1.0)

            bar = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE, PInches(cx), PInches(top_in), PInches(card_w), PInches(0.07)
            )
            bar.fill.solid()
            bar.fill.fore_color.rgb = c_teal if i == 1 else (c_amber if i == 2 else accent)
            bar.line.fill.background()

            tf = box.text_frame
            tf.word_wrap = True
            tf.margin_left = PInches(0.12)
            tf.margin_right = PInches(0.10)
            tf.margin_top = PInches(0.11)
            tf.margin_bottom = PInches(0.06)

            p1 = tf.paragraphs[0]
            p1.text = normalize_nfc(card.get("label", "").upper())
            p1.font.name = font_family
            p1.font.size = PPt(8.5)
            p1.font.bold = True
            p1.font.color.rgb = PptxRGB(0xCB, 0xD5, 0xE1) if dark_mode else c_muted

            p2 = tf.add_paragraph()
            p2.text = normalize_nfc(card.get("value", ""))
            p2.space_before = PPt(2)
            p2.font.name = font_family
            p2.font.size = PPt(14 if n <= 3 else 12.5)
            p2.font.bold = True
            p2.font.color.rgb = c_white if dark_mode else (c_teal if i == 1 else accent)

            note = card.get("note", "").strip()
            if note:
                p3 = tf.add_paragraph()
                p3.text = normalize_nfc(note)
                p3.space_before = PPt(1)
                p3.font.name = font_family
                p3.font.size = PPt(8.5)
                p3.font.color.rgb = PptxRGB(0xE2, 0xE8, 0xF0) if dark_mode else c_slate

        return top_in + height_in + 0.12

    def _add_nav_buttons(
        slide: Any,
        buttons: list[dict[str, str]],
        top_in: float,
        accent: Any,
        pending_links: list[tuple[Any, str]],
        dark_mode: bool = False,
    ) -> float:
        if not buttons:
            return top_in
        n = len(buttons)
        left_margin = 0.6
        total_w = 12.13
        gap = 0.12
        btn_h = 0.42
        btn_w = min(3.8, (total_w - gap * (n - 1)) / max(n, 1))

        for i, btn in enumerate(buttons):
            bx = left_margin + i * (btn_w + gap)
            is_active = btn.get("style") == "active"
            target_id = btn.get("target_slide_id", "")
            label = btn.get("label", "")

            shape = slide.shapes.add_shape(
                MSO_SHAPE.ROUNDED_RECTANGLE,
                PInches(bx),
                PInches(top_in),
                PInches(btn_w),
                PInches(btn_h),
            )
            shape.adjustments[0] = 0.25
            shape.fill.solid()

            if is_active:
                shape.fill.fore_color.rgb = c_teal if dark_mode else accent
                shape.line.color.rgb = c_white if dark_mode else accent
                txt_color = c_white
                prefix = "● " if not dark_mode else ""
            else:
                shape.fill.fore_color.rgb = c_navy_dark if dark_mode else c_white
                shape.line.color.rgb = PptxRGB(0x93, 0xC5, 0xFD) if dark_mode else c_border
                txt_color = c_white if dark_mode else c_slate
                prefix = "▸ "

            shape.line.width = PPt(1.25 if is_active else 0.9)
            tf = shape.text_frame
            tf.word_wrap = True
            tf.vertical_anchor = MSO_ANCHOR.MIDDLE
            tf.margin_left = PInches(0.08)
            tf.margin_right = PInches(0.08)
            tf.margin_top = PInches(0.02)
            tf.margin_bottom = PInches(0.02)
            p = tf.paragraphs[0]
            p.alignment = PP_ALIGN.CENTER
            p.text = normalize_nfc(f"{prefix}{label}")
            p.font.name = font_family
            p.font.size = PPt(9.5 if n >= 5 else 10.5)
            p.font.bold = bool(is_active)
            p.font.color.rgb = txt_color

            if target_id:
                pending_links.append((shape, target_id))

        return top_in + btn_h + 0.12

    def _add_picture_fitted(
        slide: Any, png_bytes: bytes, left_in: float, top_in: float, max_w_in: float, max_h_in: float
    ) -> float:
        iw, ih = 1920, 640
        if pil_image_cls is not None:
            with pil_image_cls.open(io.BytesIO(png_bytes)) as im:
                iw, ih = im.size
        if iw <= 0 or ih <= 0:
            return top_in
        ratio = min(max_w_in / iw, max_h_in / ih)
        final_w = iw * ratio
        final_h = ih * ratio
        centered_left = left_in + (max_w_in - final_w) / 2.0
        slide.shapes.add_picture(
            io.BytesIO(png_bytes),
            PInches(centered_left),
            PInches(top_in),
            width=PInches(final_w),
            height=PInches(final_h),
        )
        return top_in + final_h + 0.1

    prs = Presentation()
    prs.slide_width = PInches(13.333)
    prs.slide_height = PInches(7.5)
    blank_layout = prs.slide_layouts[6]
    total = len(deck.slides)

    slide_map: dict[str, Any] = {}
    pending_links: list[tuple[Any, str]] = []

    for idx, sl in enumerate(deck.slides):
        slide = prs.slides.add_slide(blank_layout)
        sid = sl.slide_id or f"slide_{sl.index}"
        slide_map[sid] = slide

        if idx == 0 or sl.layout_kind == "cover":
            bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, PInches(0), PInches(0), PInches(13.333), PInches(7.5))
            bg.fill.solid()
            bg.fill.fore_color.rgb = c_navy
            bg.line.fill.background()

            accent_strip = slide.shapes.add_shape(
                MSO_SHAPE.RECTANGLE, PInches(0), PInches(6.72), PInches(13.333), PInches(0.78)
            )
            accent_strip.fill.solid()
            accent_strip.fill.fore_color.rgb = c_teal
            accent_strip.line.fill.background()

            org_box = slide.shapes.add_textbox(PInches(0.6), PInches(0.45), PInches(12.1), PInches(0.45))
            p_org = org_box.text_frame.paragraphs[0]
            p_org.text = normalize_nfc(org.org_name.upper())
            p_org.font.name = font_family
            p_org.font.size = PPt(12)
            p_org.font.bold = True
            p_org.font.color.rgb = PptxRGB(0x93, 0xC5, 0xFD)

            title_box = slide.shapes.add_textbox(PInches(0.6), PInches(1.05), PInches(12.1), PInches(1.55))
            tf = title_box.text_frame
            tf.word_wrap = True
            p = tf.paragraphs[0]
            p.text = normalize_nfc(sl.title)
            p.font.name = font_family
            p.font.size = PPt(28)
            p.font.bold = True
            p.font.color.rgb = c_white

            if sl.subtitle:
                sub_box = slide.shapes.add_textbox(PInches(0.6), PInches(2.65), PInches(12.1), PInches(0.55))
                stf = sub_box.text_frame
                stf.word_wrap = True
                sp = stf.paragraphs[0]
                sp.text = normalize_nfc(sl.subtitle)
                sp.font.name = font_family
                sp.font.size = PPt(17)
                sp.font.color.rgb = PptxRGB(0xE2, 0xE8, 0xF0)

            cur_y = 3.35
            if sl.kpi_cards:
                cur_y = _add_kpi_cards(slide, sl.kpi_cards, top_in=cur_y, accent=c_teal, height_in=0.95, dark_mode=True)

            if sl.bullets:
                meta_box = slide.shapes.add_textbox(PInches(0.6), PInches(cur_y + 0.05), PInches(12.1), PInches(1.1))
                mtf = meta_box.text_frame
                mtf.word_wrap = True
                for b_idx, b in enumerate(sl.bullets):
                    mp = mtf.paragraphs[0] if b_idx == 0 else mtf.add_paragraph()
                    mp.text = normalize_nfc(f"▪  {b}")
                    mp.space_after = PPt(4)
                    mp.font.name = font_family
                    mp.font.size = PPt(12.5)
                    mp.font.color.rgb = PptxRGB(0xE2, 0xE8, 0xF0)
                cur_y += 1.25

            if sl.nav_buttons:
                _add_nav_buttons(
                    slide, sl.nav_buttons, top_in=min(cur_y + 0.05, 6.02), accent=c_teal, pending_links=pending_links, dark_mode=True
                )

            foot_box = slide.shapes.add_textbox(PInches(0.6), PInches(6.92), PInches(12.1), PInches(0.4))
            fp = foot_box.text_frame.paragraphs[0]
            fp.text = normalize_nfc(f"{org.org_slogan}   |   Hotline: {org.org_hotline}   |   {org.org_website}")
            fp.font.name = font_family
            fp.font.size = PPt(11.5)
            fp.font.bold = True
            fp.font.color.rgb = c_white
        else:
            accent = _theme_accent(sl.option_tag)

            page_bg = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, PInches(0), PInches(0), PInches(13.333), PInches(7.5))
            page_bg.fill.solid()
            page_bg.fill.fore_color.rgb = c_white
            page_bg.line.fill.background()

            hdr = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, PInches(0), PInches(0), PInches(13.333), PInches(0.95))
            hdr.fill.solid()
            hdr.fill.fore_color.rgb = accent
            hdr.line.fill.background()

            tbox = slide.shapes.add_textbox(PInches(0.6), PInches(0.12), PInches(11.0), PInches(0.48))
            tp = tbox.text_frame.paragraphs[0]
            tp.text = normalize_nfc(sl.title)
            tp.font.name = font_family
            tp.font.size = PPt(19.5)
            tp.font.bold = True
            tp.font.color.rgb = c_white

            if sl.subtitle:
                sbox = slide.shapes.add_textbox(PInches(0.6), PInches(0.58), PInches(11.0), PInches(0.32))
                sp = sbox.text_frame.paragraphs[0]
                sp.text = normalize_nfc(sl.subtitle)
                sp.font.name = font_family
                sp.font.size = PPt(10.5)
                sp.font.color.rgb = PptxRGB(0xE2, 0xE8, 0xF0)

            num_box = slide.shapes.add_textbox(PInches(11.7), PInches(0.24), PInches(1.05), PInches(0.4))
            np_p = num_box.text_frame.paragraphs[0]
            np_p.alignment = PP_ALIGN.RIGHT
            np_p.text = f"{sl.index} / {total}"
            np_p.font.name = font_family
            np_p.font.size = PPt(12)
            np_p.font.bold = True
            np_p.font.color.rgb = c_white

            current_top = 1.06

            if sl.nav_buttons:
                current_top = _add_nav_buttons(
                    slide, sl.nav_buttons, top_in=current_top, accent=accent, pending_links=pending_links
                )

            if sl.kpi_cards:
                card_h = 0.82 if sl.table_headers else 0.96
                current_top = _add_kpi_cards(slide, sl.kpi_cards, top_in=current_top, accent=accent, height_in=card_h)

            has_chart = bool(sl.chart_key and chart_pngs and sl.chart_key in chart_pngs)
            bottom_limit = 6.18 if sl.callout else 6.88

            if sl.bullets and sl.layout_kind != "quotation_compare":
                if has_chart:
                    bullet_h = min(1.05, 0.34 * len(sl.bullets) + 0.1)
                elif sl.table_headers:
                    bullet_h = min(1.35, 0.34 * len(sl.bullets) + 0.15)
                else:
                    bullet_h = max(2.2, bottom_limit - current_top - 0.1)
                bbox = slide.shapes.add_textbox(PInches(0.6), PInches(current_top), PInches(12.13), PInches(bullet_h))
                btf = bbox.text_frame
                btf.word_wrap = True
                for b_idx, b in enumerate(sl.bullets):
                    bp = btf.paragraphs[0] if b_idx == 0 else btf.add_paragraph()
                    bp.text = normalize_nfc(f"▪  {b}")
                    bp.space_after = PPt(5 if (sl.table_headers or has_chart) else 9)
                    bp.font.name = font_family
                    bp.font.size = PPt(11.5 if (sl.table_headers or has_chart) else 14.5)
                    bp.font.color.rgb = c_slate
                current_top += bullet_h + 0.08

            if sl.table_headers:
                nrows = 1 + len(sl.table_rows)
                ncols = len(sl.table_headers)
                avail_h = max(
                    1.8,
                    bottom_limit
                    - current_top
                    - (2.45 if has_chart else (1.5 if sl.layout_kind == "quotation_compare" else 0.08)),
                )
                row_h_est = 0.36 if nrows >= 8 else (0.42 if nrows >= 6 else 0.48)
                tbl_height = min(avail_h, row_h_est * nrows)

                table_shape = slide.shapes.add_table(
                    nrows, ncols, PInches(0.6), PInches(current_top), PInches(12.13), PInches(tbl_height)
                )
                tbl = table_shape.table
                col_widths = _compute_col_widths(sl.table_headers, 12.13)
                for j, w_in in enumerate(col_widths):
                    tbl.columns[j].width = PInches(w_in)

                body_font_pt = 9.5 if nrows >= 9 else (10.2 if nrows >= 7 else 11.0)
                hdr_font_pt = 10.5 if nrows >= 8 else 11.5

                for j, h in enumerate(sl.table_headers):
                    cell = tbl.cell(0, j)
                    _set_cell_margins(cell, lr=0.07, tb=0.04)
                    cell.fill.solid()
                    cell.fill.fore_color.rgb = accent
                    p = cell.text_frame.paragraphs[0]
                    p.text = normalize_nfc(h)
                    p.font.name = font_family
                    p.font.size = PPt(hdr_font_pt)
                    p.font.bold = True
                    p.font.color.rgb = c_white

                for r_idx, row_vals in enumerate(sl.table_rows):
                    for j in range(ncols):
                        cell = tbl.cell(r_idx + 1, j)
                        _set_cell_margins(cell, lr=0.07, tb=0.03)
                        cell.fill.solid()
                        if r_idx % 2 == 1:
                            cell.fill.fore_color.rgb = c_teal_light if sl.option_tag == "PA2" else c_soft_blue
                        else:
                            cell.fill.fore_color.rgb = c_white
                        p = cell.text_frame.paragraphs[0]
                        val_txt = row_vals[j] if j < len(row_vals) else ""
                        p.text = normalize_nfc(val_txt)
                        p.font.name = font_family
                        p.font.size = PPt(body_font_pt)
                        p.font.bold = j == 0
                        p.font.color.rgb = accent if (j == 0 and sl.option_tag in ("PA1", "PA2")) else c_slate

                current_top += tbl_height + 0.12

            if sl.bullets and sl.layout_kind == "quotation_compare":
                rem_h = max(1.1, bottom_limit - current_top)
                bbox = slide.shapes.add_textbox(PInches(0.6), PInches(current_top), PInches(12.13), PInches(rem_h))
                btf = bbox.text_frame
                btf.word_wrap = True
                for b_idx, b in enumerate(sl.bullets):
                    bp = btf.paragraphs[0] if b_idx == 0 else btf.add_paragraph()
                    bp.text = normalize_nfc(f"▪  {b}")
                    bp.space_after = PPt(5)
                    bp.font.name = font_family
                    bp.font.size = PPt(11.5)
                    bp.font.color.rgb = c_slate
                current_top += rem_h

            if has_chart and chart_pngs is not None:
                png_bytes, _caption = chart_pngs[sl.chart_key]
                max_chart_h = max(1.8, bottom_limit - current_top - 0.05)
                current_top = _add_picture_fitted(
                    slide,
                    png_bytes=png_bytes,
                    left_in=0.6,
                    top_in=current_top,
                    max_w_in=12.13,
                    max_h_in=max_chart_h,
                )

            if sl.callout:
                c_top = max(current_top, 6.24)
                c_h = min(0.64, 6.94 - c_top)
                if c_h >= 0.4:
                    is_legal_alert = sl.slide_id == "legal"
                    cshape = slide.shapes.add_shape(
                        MSO_SHAPE.ROUNDED_RECTANGLE, PInches(0.6), PInches(c_top), PInches(12.13), PInches(c_h)
                    )
                    cshape.adjustments[0] = 0.15
                    cshape.fill.solid()
                    cshape.fill.fore_color.rgb = c_alert_bg if is_legal_alert else (c_teal_light if sl.option_tag == "PA2" else c_amber_bg)
                    cshape.line.color.rgb = c_alert_txt if is_legal_alert else (c_teal if sl.option_tag == "PA2" else c_amber)
                    cshape.line.width = PPt(1.0)
                    ctf = cshape.text_frame
                    ctf.word_wrap = True
                    ctf.vertical_anchor = MSO_ANCHOR.MIDDLE
                    ctf.margin_left = PInches(0.14)
                    ctf.margin_right = PInches(0.14)
                    cp = ctf.paragraphs[0]
                    cp.text = normalize_nfc(sl.callout)
                    cp.font.name = font_family
                    cp.font.size = PPt(10.5)
                    cp.font.bold = True
                    cp.font.color.rgb = c_alert_txt if is_legal_alert else (c_teal if sl.option_tag == "PA2" else c_amber)

            fbox = slide.shapes.add_textbox(PInches(0.6), PInches(7.05), PInches(12.13), PInches(0.32))
            fp = fbox.text_frame.paragraphs[0]
            fp.alignment = PP_ALIGN.CENTER
            fp.text = normalize_nfc(
                f"{org.org_short_name}   |   {org.org_slogan}   |   {org.org_website}   (Nhấn F5 để dùng nút tương tác chuyển PA1 ↔ PA2)"
            )
            fp.font.name = font_family
            fp.font.size = PPt(9.0)
            fp.font.color.rgb = c_muted

        if sl.speaker_notes:
            notes_slide = slide.notes_slide
            notes_slide.notes_text_frame.text = normalize_nfc(sl.speaker_notes)

    for shape, target_id in pending_links:
        target_slide = slide_map.get(target_id)
        if target_slide is not None:
            shape.click_action.target_slide = target_slide

    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))
    return True, ""


def write_proposal_pptx_lazy(
    out_path: Path,
    deck: SlideDeckProposal,
    *,
    chart_pngs: dict[str, tuple[bytes, str]] | None = None,
) -> tuple[bool, str]:
    """Backward-compatible alias for write_presentation_pptx_lazy."""
    return write_presentation_pptx_lazy(out_path, deck, chart_pngs=chart_pngs)


# ==============================================================================
# 5. BUNDLE ORCHESTRATION (7+ ARTIFACTS + LEGACY ALIASES + PDCA QC 8/8)
# ==============================================================================
def export_sales_bundle(
    out_dir: Path,
    *,
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    codes: ProductCodeScanResult,
    roadmap: MethodologyRoadmap,
    quotation: QuotationProposal,
    deck: SlideDeckProposal,
    formats: list[str] | None = None,
) -> tuple[dict[str, str], list[str], QCGateReport]:
    """Export requested Sales artifacts (up to 9 detailed keys + legacy aliases) + run 8-criterion PDCA QC Gate."""
    wanted = {
        f.lower().strip()
        for f in (
            formats
            or [
                "methodology_md",
                "methodology_html",
                "methodology_docx",
                "quotation_md",
                "quotation_html",
                "quotation_docx",
                "presentation_html",
                "presentation_pptx",
                "charts",
            ]
        )
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    exported: dict[str, str] = {}
    warnings: list[str] = []
    pricing_data = load_pricing_catalog()

    want_m_md = "md" in wanted or "methodology_md" in wanted
    want_q_md = "md" in wanted or "quotation_md" in wanted
    want_m_html = "html" in wanted or "methodology_html" in wanted
    want_q_html = "html" in wanted or "quotation_html" in wanted
    want_p_html = "html" in wanted or "presentation_html" in wanted
    want_m_docx = "docx" in wanted or "methodology_docx" in wanted
    want_q_docx = "docx" in wanted or "quotation_docx" in wanted
    want_p_pptx = "pptx" in wanted or "presentation_pptx" in wanted
    want_charts = "charts" in wanted

    need_svgs = want_charts or want_m_html or want_p_html
    need_pngs = want_charts or want_m_docx or want_p_pptx

    svgs: dict[str, str] = {}
    if need_svgs:
        chart_paths, svgs = generate_methodology_charts(
            out_dir,
            company_name=profile.company_name,
            roadmap=roadmap,
            quotation=quotation,
            profile=profile,
            analysis=analysis,
            pricing_data=pricing_data,
        )
        if want_charts:
            exported.update(chart_paths)

    png_bytes_map: dict[str, tuple[bytes, str]] = {}
    if need_pngs:
        png_paths, png_bytes_map = generate_methodology_chart_pngs(
            out_dir,
            company_name=profile.company_name,
            roadmap=roadmap,
            profile=profile,
            analysis=analysis,
            pricing_data=pricing_data,
        )
        if want_charts:
            exported.update(png_paths)
        if not png_bytes_map:
            warnings.append("Không tạo được ảnh PNG 300-DPI (thiếu Pillow) — vẫn giữ đủ biểu đồ SVG.")

    # Always build methodology_md so PDCA QC Gate has a full baseline document
    eff_org = _get_org_identity(
        org_code=getattr(quotation, "provider_org_code", "") or getattr(roadmap, "provider_org_code", ""),
        org_name=getattr(quotation, "provider_org_name", "") or getattr(roadmap, "provider_org_name", ""),
        partner_org_name=getattr(quotation, "partner_org_name", "") or getattr(roadmap, "partner_org_name", ""),
        is_joint_venture=bool(getattr(quotation, "is_joint_venture", False) or getattr(roadmap, "is_joint_venture", False)),
    )
    m_md_text = render_methodology_markdown(profile, analysis, codes, roadmap)
    q_md_text = render_quotation_markdown(profile, analysis, codes, roadmap, quotation)

    if want_m_md:
        m_md_path = _safe_out_path(out_dir, "phuong_phap_luan.md")
        m_md_path.write_text(m_md_text, encoding="utf-8")
        exported["methodology_md"] = str(m_md_path)
        exported["md"] = str(m_md_path)

    if want_q_md:
        q_md_path = _safe_out_path(out_dir, "bao_gia.md")
        q_md_path.write_text(q_md_text, encoding="utf-8")
        exported["quotation_md"] = str(q_md_path)

    m_html_text: str | None = None
    if want_m_html:
        m_html_text = render_document_html(
            m_md_text,
            f"PHƯƠNG PHÁP LUẬN — {profile.company_name}",
            roadmap.project_code or f"{(getattr(roadmap, 'provider_org_code', '') or 'ISOCERT')}-PPL",
            chart_svgs=svgs,
            org_identity=eff_org,
        )
        m_html_path = _safe_out_path(out_dir, "phuong_phap_luan.html")
        m_html_path.write_text(m_html_text, encoding="utf-8")
        exported["methodology_html"] = str(m_html_path)
        exported["html"] = str(m_html_path)

    if want_q_html:
        q_html_text = render_document_html(
            q_md_text,
            f"BÁO GIÁ — {profile.company_name}",
            quotation.quotation_code or f"{(getattr(quotation, 'provider_org_code', '') or 'ISOCERT')}-BG",
            org_identity=eff_org,
        )
        q_html_path = _safe_out_path(out_dir, "bao_gia.html")
        q_html_path.write_text(q_html_text, encoding="utf-8")
        exported["quotation_html"] = str(q_html_path)

    if want_p_html:
        p_html_text = render_presentation_html(deck, chart_svgs=svgs)
        p_html_path = _safe_out_path(out_dir, "slide_thuyet_trinh.html")
        p_html_path.write_text(p_html_text, encoding="utf-8")
        exported["presentation_html"] = str(p_html_path)

    m_docx_path: Path | None = None
    if want_m_docx:
        m_docx_path = _safe_out_path(out_dir, "phuong_phap_luan.docx")
        export_markdown_to_docx(
            m_md_text,
            m_docx_path,
            doc_code=roadmap.project_code or f"{(getattr(roadmap, 'provider_org_code', '') or 'ISOCERT')}-PPL",
            header_subtitle=f"PHƯƠNG PHÁP LUẬN — {profile.company_name}",
            chart_pngs=png_bytes_map,
            org_identity=eff_org,
        )
        exported["methodology_docx"] = str(m_docx_path)
        exported["docx"] = str(m_docx_path)

    if want_q_docx:
        q_docx_path = _safe_out_path(out_dir, "bao_gia.docx")
        export_markdown_to_docx(
            q_md_text,
            q_docx_path,
            doc_code=quotation.quotation_code or f"{(getattr(quotation, 'provider_org_code', '') or 'ISOCERT')}-BG",
            header_subtitle=f"BÁO GIÁ DỊCH VỤ — {profile.company_name}",
            org_identity=eff_org,
        )
        exported["quotation_docx"] = str(q_docx_path)

    if want_p_pptx:
        p_pptx_path = _safe_out_path(out_dir, "slide_thuyet_trinh.pptx")
        ok_pptx, warn_pptx = write_presentation_pptx_lazy(p_pptx_path, deck, chart_pngs=png_bytes_map)
        if ok_pptx:
            exported["presentation_pptx"] = str(p_pptx_path)
            exported["pptx"] = str(p_pptx_path)
        elif warn_pptx:
            warnings.append(warn_pptx)

    qc_report = run_pdca_qc_gate(m_md_text, html_text=m_html_text, docx_path=m_docx_path)
    qc_path = _safe_out_path(out_dir, "qc_report.json")
    qc_path.write_text(qc_report.model_dump_json(indent=2), encoding="utf-8")
    exported["qc_report"] = str(qc_path)
    return exported, warnings, qc_report


async def async_export_sales_bundle(
    out_dir: Path,
    **kwargs: Any,
) -> tuple[dict[str, str], list[str], QCGateReport]:
    return await asyncio.to_thread(export_sales_bundle, out_dir, **kwargs)
