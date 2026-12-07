"""Agent 4: Nhóm 4 Specialist Drafting Agents chạy song song (Skills SK-05, SK-06, SK-07, SK-08)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import contextvars
from datetime import datetime
import logging
from typing import Any

from src.agents.sub_agent_runner import should_run_sequential_for_hardware
from src.core.llm_router import GeminiRouter, get_gemini_router

logger = logging.getLogger("iso_agent.specialist_agents")
from src.core.skill_loader import get_skill_registry
from src.core.state import (
    BannerMetadata,
    CompanyProfile,
    DocumentAST,
    DocumentBlock,
    DocumentPlanItem,
    DocumentTable,
    HandoffMessage,
    ISOAgentGraphState,
    QAReport,
)


SPECIALIST_SKILL_MAP = {
    "specialist_iso": "SK-05",
    "specialist_productivity": "SK-06",
    "specialist_conformity": "SK-07",
    "specialist_training": "SK-08",
}


def _make_banner(profile: CompanyProfile, doc_item: DocumentPlanItem) -> BannerMetadata:
    standards_tag = " | ".join(doc_item.standards_covered[:3]) if doc_item.standards_covered else "ISO"
    return BannerMetadata(
        company_name=profile.company_full_name,
        company_short_name=profile.company_short_name,
        document_title=doc_item.doc_title,
        doc_code=doc_item.doc_code,
        revision="01/00",
        effective_date=datetime.now().strftime("%d/%m/%Y"),
        footer_right_text=f"{doc_item.doc_code} • {standards_tag}",
    )


def _dept_list_from_profile(profile: CompanyProfile) -> list[str]:
    if profile.org_tree and profile.org_tree.department_names():
        return profile.org_tree.department_names()
    if profile.departments_raw:
        return profile.departments_raw
    return ["Phòng Hành chính - Nhân sự", "Phòng Kế hoạch - Kinh doanh", "Phòng Kỹ thuật - Sản xuất", "Phòng Quản lý Chất lượng (QA/QC)"]


def _build_deterministic_ast(
    profile: CompanyProfile,
    doc_item: DocumentPlanItem,
    tpl_ctx: dict[str, Any],
    rag_hits: list[dict[str, Any]],
) -> DocumentAST:
    """Dựng DocumentAST chuyên sâu, chuẩn 4 cấp đề mục A.->I.->1.->a., Page Break Phụ lục và bảng Landscape khi >= 7 cột."""
    banner = _make_banner(profile, doc_item)
    depts = _dept_list_from_profile(profile)
    exec_addr_str = "; ".join(profile.execution_addresses)
    citations = [f"[{h['bucket']}] {h['source_file']}" for h in rag_hits[:4]]
    legacy_names = list(tpl_ctx.get("legacy_company_names", []))
    blocks: list[DocumentBlock] = []

    if doc_item.doc_type == "decision":
        subfolder = "01_Quyet_Dinh_Va_So_Tay"
        blocks = [
            DocumentBlock(block_type="heading", level=1, text="Căn cứ ban hành và mục tiêu áp dụng"),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"Căn cứ chức năng, nhiệm vụ và định hướng phát triển của {profile.company_full_name} "
                    f"(Mã số thuế: {profile.tax_code}; Trụ sở chính: {profile.hq_address})."
                ),
            ),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"Căn cứ yêu cầu của các tiêu chuẩn áp dụng: {', '.join(doc_item.standards_covered)} "
                    f"trong phạm vi chứng nhận/áp dụng: {profile.scopes.certification_scope}."
                ),
            ),
            DocumentBlock(block_type="heading", level=1, text="Nội dung quyết định"),
            DocumentBlock(block_type="heading", level=2, text="Thành lập Ban Chỉ đạo và Nhóm công tác ISO"),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"Thành lập Ban ISO trực thuộc Ban Giám đốc tại địa điểm thực hiện chính: {exec_addr_str}, "
                    f"chịu trách nhiệm tổ chức xây dựng, áp dụng và duy trì hiệu lực hệ thống quản lý."
                ),
            ),
            DocumentBlock(block_type="heading", level=3, text="Phân công trách nhiệm các phòng ban tham gia"),
            DocumentBlock(block_type="bullet_list", items=[f"{d}: Triển khai áp dụng quy trình, kiểm soát hồ sơ và tham gia đánh giá nội bộ." for d in depts]),
            DocumentBlock(block_type="heading", level=2, text="Hiệu lực thi hành"),
            DocumentBlock(block_type="heading", level=3, text="Phạm vi áp dụng bắt buộc"),
            DocumentBlock(block_type="heading", level=4, text="Đối tượng thực hiện"),
            DocumentBlock(
                block_type="paragraph",
                text=f"Toàn thể cán bộ công nhân viên thuộc các phòng ban của {profile.company_full_name} chịu trách nhiệm thi hành Quyết định này kể từ ngày ký.",
            ),
            DocumentBlock(block_type="signature_block"),
        ]

    elif doc_item.doc_type == "ims_manual":
        subfolder = "01_Quyet_Dinh_Va_So_Tay"
        emp_str = f"{profile.employee_count} nhân sự" if profile.employee_count else "Theo cơ cấu thực tế"
        area_str = f"{profile.factory_area_m2:,.0f} m²" if profile.factory_area_m2 else "Theo hồ sơ mặt bằng"
        blocks = [
            DocumentBlock(block_type="heading", level=1, text="Giới thiệu chung về doanh nghiệp và phạm vi hệ thống"),
            DocumentBlock(block_type="heading", level=2, text="Thông tin định danh pháp nhân"),
            DocumentBlock(
                block_type="table",
                table=DocumentTable(
                    caption="Bảng 1: Thông tin tổng quan tổ chức",
                    headers=["Hạng mục thông tin", "Nội dung chi tiết"],
                    rows=[
                        ["Tên đầy đủ công ty", profile.company_full_name],
                        ["Mã số thuế", profile.tax_code],
                        ["Địa chỉ trụ sở chính", profile.hq_address],
                        ["Địa chỉ đánh giá - tư vấn - áp dụng", exec_addr_str],
                        ["Phạm vi chứng nhận / áp dụng", profile.scopes.certification_scope],
                        ["Hệ thống quản lý triển khai", ", ".join(doc_item.standards_covered)],
                        ["Quy mô nhân sự & phòng ban", f"{emp_str} / {len(depts)} phòng ban"],
                        ["Diện tích nhà xưởng", area_str],
                    ],
                    col_widths_ratio=[0.35, 0.65],
                ),
            ),
            DocumentBlock(block_type="heading", level=2, text="Sơ đồ cơ cấu tổ chức và phân cấp quản lý"),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"Cơ cấu tổ chức của {profile.company_full_name} được thiết lập rõ ràng trách nhiệm và quyền hạn "
                    f"theo đúng cây phân cấp phòng ban gồm {len(depts)} đơn vị chức năng."
                ),
            ),
            DocumentBlock(
                block_type="paragraph",
                text=profile.org_tree.to_ascii_tree() if profile.org_tree else "\n".join(f"- {d}" for d in depts),
            ),
            DocumentBlock(block_type="heading", level=1, text="Bối cảnh tổ chức, chính sách và kiểm soát quá trình"),
            DocumentBlock(block_type="heading", level=2, text="Bối cảnh và các bên quan tâm"),
            DocumentBlock(block_type="heading", level=3, text="Phân tích yếu tố nội bộ và bên ngoài"),
            DocumentBlock(block_type="heading", level=4, text="Yêu cầu tuân thủ và cải tiến liên tục"),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"Lãnh đạo cao nhất cam kết cung cấp đầy đủ nguồn lực vận hành hệ thống {', '.join(doc_item.standards_covered)} "
                    f"tại {exec_addr_str}, đảm bảo tuân thủ pháp luật và nâng cao sự thỏa mãn của khách hàng."
                ),
            ),
        ]
        if profile.production_flow and profile.production_flow.steps:
            blocks.append(DocumentBlock(block_type="heading", level=2, text="Lưu đồ quá trình sản xuất và điểm kiểm soát"))
            blocks.append(
                DocumentBlock(
                    block_type="table",
                    table=DocumentTable(
                        caption="Bảng 2: Tóm tắt các công đoạn theo Lưu đồ sản xuất",
                        headers=["STT", "Tên công đoạn", "Bộ phận phụ trách", "Đầu vào", "Đầu ra", "Điểm kiểm soát"],
                        rows=[
                            [
                                str(st.step_no),
                                st.name,
                                st.responsible_department or depts[0],
                                ", ".join(st.inputs),
                                ", ".join(st.outputs),
                                ", ".join(st.control_points),
                            ]
                            for st in profile.production_flow.steps
                        ],
                    ),
                )
            )
        # Phụ lục ngắt trang Page Break + Bảng ma trận tích hợp 7 cột tự định hình Landscape bằng Section Break
        blocks.extend(
            [
                DocumentBlock(
                    block_type="heading",
                    level=1,
                    text="Phụ lục: Ma trận ánh xạ điều khoản tích hợp và phân công phòng ban",
                    page_break_before=True,
                ),
                DocumentBlock(
                    block_type="table",
                    table=DocumentTable(
                        caption="Bảng Phụ lục 1: Ma trận kiểm soát điều khoản HLS theo phòng ban (Tự động định hình Landscape)",
                        headers=[
                            "STT",
                            "Điều khoản HLS",
                            "Yêu cầu tiêu chuẩn áp dụng",
                            "Mã tài liệu kiểm soát",
                            "Phòng ban chủ trì",
                            "Phòng ban phối hợp",
                            "Hồ sơ bằng chứng lưu trữ",
                            "Tần suất rà soát",
                        ],
                        rows=[
                            ["1", "Điều 4.1 - 4.4", "Bối cảnh, bên quan tâm, phạm vi", doc_item.doc_code, "Ban Giám đốc", depts[0], "Bảng phân tích SWOT / Bối cảnh", "Hàng năm"],
                            ["2", "Điều 6.1 - 6.2", "Rủi ro, cơ hội & Mục tiêu", "QT-IMS-02", "Ban ISO", ", ".join(depts[:2]), "Sổ đăng ký rủi ro & Bảng mục tiêu", "6 tháng/lần"],
                            ["3", "Điều 7.5", "Thông tin dạng văn bản", "QT-IMS-01", "Thư ký ISO", "Tất cả phòng ban", "Danh mục tài liệu & Hồ sơ kiểm soát", "Khi thay đổi"],
                            ["4", "Điều 8.1 - 8.5", "Kiểm soát sản xuất & dịch vụ", "QT-SX-01", depts[-1], depts[0], "Nhật ký SX, phiếu QC/KCS", "Hàng ngày"],
                            ["5", "Điều 9.2 - 9.3", "Đánh giá nội bộ & Xem xét LĐ", "QT-IMS-02", "Ban ISO", "Tất cả phòng ban", "Báo cáo ĐGNB & Biên bản XXLĐ", "1 lần/năm"],
                        ],
                        prefer_landscape=True,
                    ),
                ),
                DocumentBlock(block_type="signature_block"),
            ]
        )

    elif doc_item.doc_type == "procedure_common":
        subfolder = "02_Quy_Trinh_Tich_Hop"
        blocks = [
            DocumentBlock(block_type="heading", level=1, text="Mục đích và phạm vi áp dụng"),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"Quy trình này quy định thống nhất phương pháp thực hiện đối với {profile.company_full_name} "
                    f"nhằm đáp ứng đồng thời các yêu cầu của {', '.join(doc_item.standards_covered)} "
                    f"tại địa điểm thực hiện: {exec_addr_str}."
                ),
            ),
            DocumentBlock(block_type="heading", level=1, text="Nội dung và trình tự thực hiện"),
            DocumentBlock(block_type="heading", level=2, text="Trách nhiệm các phòng ban"),
            DocumentBlock(block_type="bullet_list", items=[f"{d}: Tuân thủ đầy đủ quy định kiểm soát và lưu trữ hồ sơ thuộc phạm vi phụ trách." for d in depts]),
            DocumentBlock(block_type="heading", level=2, text="Các bước triển khai chi tiết"),
            DocumentBlock(block_type="heading", level=3, text="Lập, xem xét, phê duyệt và ban hành"),
            DocumentBlock(block_type="heading", level=4, text="Quy tắc nhận diện và kiểm soát phiên bản"),
            DocumentBlock(
                block_type="paragraph",
                text="Mọi tài liệu ban hành đều có mã hiệu duy nhất, số lần ban hành/sửa đổi, ngày hiệu lực trên Header Banner và tuân thủ định dạng TCVN 6909:2001.",
            ),
            DocumentBlock(block_type="heading", level=3, text="Phân phối, thu hồi và lưu trữ hồ sơ"),
            DocumentBlock(
                block_type="paragraph",
                text="Tài liệu lỗi thời phải được thu hồi kịp thời và đóng dấu nhận diện nếu lưu giữ làm tư liệu tham khảo.",
            ),
            DocumentBlock(block_type="heading", level=1, text="Phụ lục: Danh mục biểu mẫu và thời gian lưu trữ", page_break_before=True),
            DocumentBlock(
                block_type="table",
                table=DocumentTable(
                    caption="Bảng Phụ lục: Danh mục hồ sơ lưu trữ bắt buộc",
                    headers=["STT", "Mã biểu mẫu", "Tên hồ sơ / biểu mẫu", "Bộ phận lưu", "Thời gian lưu"],
                    rows=[
                        ["1", f"BM-{doc_item.doc_code}-01", "Danh mục tài liệu nội bộ & bên ngoài hiện hành", "Thư ký ISO", "Cập nhật liên tục"],
                        ["2", f"BM-{doc_item.doc_code}-02", "Phiếu yêu cầu soạn thảo / sửa đổi tài liệu", "Ban ISO", "03 năm"],
                        ["3", f"BM-{doc_item.doc_code}-03", "Sổ theo dõi phân phối và thu hồi tài liệu", depts[0], "03 năm"],
                    ],
                ),
            ),
            DocumentBlock(block_type="signature_block"),
        ]

    elif doc_item.doc_type == "procedure_production":
        subfolder = "02_Quy_Trinh_Tich_Hop"
        steps = (
            profile.production_flow.steps
            if profile.production_flow and profile.production_flow.steps
            else []
        )
        area_note = f" với diện tích nhà xưởng {profile.factory_area_m2:,.0f} m²" if profile.factory_area_m2 else ""
        blocks = [
            DocumentBlock(block_type="heading", level=1, text="Phạm vi kiểm soát sản xuất và dịch vụ"),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"Quy trình áp dụng cho toàn bộ hoạt động sản xuất/cung cấp dịch vụ thuộc phạm vi "
                    f"'{profile.scopes.application_scope}' của {profile.company_full_name} tại {exec_addr_str}{area_note}."
                ),
            ),
            DocumentBlock(block_type="heading", level=1, text="Trình tự kiểm soát theo các công đoạn"),
            DocumentBlock(block_type="heading", level=2, text="Kiểm soát đầu vào, trong quá trình và đầu ra"),
            DocumentBlock(block_type="heading", level=3, text="Trách nhiệm kiểm tra chất lượng và an toàn"),
            DocumentBlock(block_type="heading", level=4, text="Xử lý sự không phù hợp phát sinh tại xưởng"),
            DocumentBlock(
                block_type="paragraph",
                text="Mọi bán thành phẩm/thành phẩm không đạt chỉ tiêu phải được cô lập tại khu vực riêng, dán nhãn nhận diện và lập Phiếu sự không phù hợp.",
            ),
            DocumentBlock(
                block_type="heading",
                level=1,
                text="Phụ lục: Bảng kiểm soát công đoạn sản xuất và đánh giá rủi ro",
                page_break_before=True,
            ),
            DocumentBlock(
                block_type="table",
                table=DocumentTable(
                    caption="Bảng Phụ lục: Ma trận kiểm soát công đoạn - thông số - rủi ro (Landscape)",
                    headers=[
                        "STT",
                        "Công đoạn sản xuất",
                        "Bộ phận thực hiện",
                        "Đầu vào chính",
                        "Tiêu chí / Điểm kiểm soát",
                        "Rủi ro / Mối nguy tiềm ẩn",
                        "Biện pháp phòng ngừa",
                        "Biểu mẫu ghi chép",
                    ],
                    rows=(
                        [
                            [
                                str(st.step_no),
                                st.name,
                                st.responsible_department or depts[-1],
                                ", ".join(st.inputs) or "NVL / Lệnh SX",
                                ", ".join(st.control_points) or "Kiểm tra QC",
                                "Sai lệch thông số / lỗi ngoại quan",
                                "Hiệu chuẩn thiết bị, kiểm tra theo tần suất",
                                f"BM-SX-{st.step_no:02d}",
                            ]
                            for st in steps
                        ]
                        if steps
                        else [
                            ["1", "Nhập kho & Kiểm tra đầu vào (IQC)", depts[0], "Nguyên vật liệu, COA", "Quy cách, ngoại quan", "NVL không đạt chuẩn", "Đánh giá NCC, lấy mẫu IQC", "BM-SX-01"],
                            ["2", "Sản xuất / Gia công chính (IPQC)", depts[-1], "Lệnh sản xuất, NVL đạt", "Thông số vận hành, tỷ lệ lỗi", "Sai hỏng máy, thao tác sai", "Bảo trì định kỳ, hướng dẫn công việc", "BM-SX-02"],
                            ["3", "Kiểm tra thành phẩm & Xuất kho (FQC)", depts[-1], "Thành phẩm hoàn thiện", "Chỉ tiêu kỹ thuật, tem nhãn", "Giao nhầm lô, thiếu nhãn", "Kiểm tra 100% lô trước xuất", "BM-SX-03"],
                        ]
                    ),
                    prefer_landscape=True,
                ),
            ),
            DocumentBlock(block_type="signature_block"),
        ]

    elif doc_item.doc_type == "productivity_tool":
        subfolder = "03_Cong_Cu_Cai_Tien_NSCL"
        tools_str = ", ".join(profile.productivity_tools)
        blocks = [
            DocumentBlock(block_type="heading", level=1, text="Mục tiêu triển khai công cụ cải tiến năng suất chất lượng"),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"{profile.company_full_name} triển khai đồng bộ các công cụ cải tiến: {tools_str} "
                    f"tại {exec_addr_str} nhằm loại bỏ lãng phí, chuẩn hóa môi trường làm việc và nâng cao hiệu suất vận hành."
                ),
            ),
            DocumentBlock(block_type="heading", level=1, text="Phân công khu vực và nguyên tắc thực hiện"),
            DocumentBlock(block_type="heading", level=2, text="Phân công trách nhiệm theo phòng ban"),
            DocumentBlock(block_type="bullet_list", items=[f"Khu vực {d}: Duy trì thực hành tiêu chuẩn, thực hiện tự đánh giá định kỳ hàng tuần/tháng." for d in depts]),
            DocumentBlock(block_type="heading", level=2, text="Cơ chế đánh giá, cải tiến và khen thưởng"),
            DocumentBlock(block_type="heading", level=3, text="Chu kỳ đánh giá và báo cáo kết quả"),
            DocumentBlock(block_type="heading", level=4, text="Xử lý điểm tồn đọng sau đánh giá"),
            DocumentBlock(
                block_type="paragraph",
                text="Các khu vực có điểm đánh giá dưới ngưỡng mục tiêu phải lập kế hoạch khắc phục trong vòng 07 ngày làm việc.",
            ),
            DocumentBlock(block_type="heading", level=1, text="Phụ lục: Bảng chấm điểm & Theo dõi chỉ số cải tiến NSCL", page_break_before=True),
            DocumentBlock(
                block_type="table",
                table=DocumentTable(
                    caption="Bảng Phụ lục: Phiếu chấm điểm đánh giá đa tiêu chí 5S / Kaizen / KPI (Landscape)",
                    headers=[
                        "STT",
                        "Phòng ban / Khu vực",
                        "Tiêu chí S1 - Sàng lọc",
                        "Tiêu chí S2 - Sắp xếp",
                        "Tiêu chí S3 - Sạch sẽ",
                        "Tiêu chí S4-S5 / Duy trì",
                        "Số sáng kiến Kaizen",
                        "Tổng điểm / Xếp loại",
                    ],
                    rows=[
                        [str(i), d, ".../20", ".../20", ".../20", ".../40", "...", ".../100"]
                        for i, d in enumerate(depts, start=1)
                    ],
                    prefer_landscape=True,
                ),
            ),
            DocumentBlock(block_type="signature_block"),
        ]

    elif doc_item.doc_type == "conformity_dossier":
        subfolder = "04_Hop_Chuan_Hop_Quy"
        std_code = doc_item.standards_covered[0] if doc_item.standards_covered else "TCVN/QCVN"
        matched_item = next(
            (c for c in profile.conformity_standards if c.standard_code == std_code),
            profile.conformity_standards[0] if profile.conformity_standards else None,
        )
        conf_type = matched_item.conformity_type.value if matched_item else "Hợp chuẩn / Hợp quy"
        prod_scope = matched_item.product_scope if matched_item else profile.scopes.certification_scope
        method = matched_item.assessment_method if matched_item else "Phương thức 5 (PT5)"
        blocks = [
            DocumentBlock(block_type="heading", level=1, text=f"Thông tin pháp nhân và đối tượng {conf_type}"),
            DocumentBlock(
                block_type="table",
                table=DocumentTable(
                    caption=f"Bảng 1: Hồ sơ định danh đăng ký {conf_type} theo {std_code}",
                    headers=["Nội dung", "Thông tin kê khai"],
                    rows=[
                        ["Tên tổ chức/doanh nghiệp", profile.company_full_name],
                        ["Mã số thuế", profile.tax_code],
                        ["Địa chỉ trụ sở chính", profile.hq_address],
                        ["Địa điểm sản xuất / đánh giá", exec_addr_str],
                        ["Loại hình đánh giá", conf_type],
                        ["Tiêu chuẩn / Quy chuẩn áp dụng", std_code],
                        ["Sản phẩm / Hàng hóa áp dụng", prod_scope],
                        ["Phương thức đánh giá sự phù hợp", method],
                    ],
                    col_widths_ratio=[0.36, 0.64],
                ),
            ),
            DocumentBlock(block_type="heading", level=1, text="Mô tả sản phẩm và kế hoạch kiểm soát chất lượng"),
            DocumentBlock(block_type="heading", level=2, text="Yêu cầu kỹ thuật và kiểm soát quá trình sản xuất"),
            DocumentBlock(block_type="heading", level=3, text="Kiểm soát nguyên liệu đầu vào và thử nghiệm định kỳ"),
            DocumentBlock(block_type="heading", level=4, text="Quy định ghi nhãn và gắn dấu hợp chuẩn / hợp quy"),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"Sản phẩm '{prod_scope}' chỉ được lưu thông sau khi đạt đầy đủ chỉ tiêu thử nghiệm theo {std_code}, "
                    f"thực hiện đầy đủ thủ tục theo Thông tư 28/2012/TT-BKHCN và Thông tư 02/2017/TT-BKHCN."
                ),
            ),
            DocumentBlock(
                block_type="heading",
                level=1,
                text=f"Phụ lục: Dự thảo Bản công bố {conf_type} ({std_code})",
                page_break_before=True,
            ),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"CÔNG BỐ: {profile.company_full_name} (MST: {profile.tax_code}, địa chỉ trụ sở: {profile.hq_address}) "
                    f"công bố sản phẩm '{prod_scope}' sản xuất tại {exec_addr_str} phù hợp với {std_code} theo {method}."
                ),
                bold=True,
            ),
            DocumentBlock(block_type="signature_block"),
        ]

    elif doc_item.doc_type == "training_material":
        subfolder = "05_Dao_Tao_Danh_Gia_Noi_Bo"
        train_date = profile.formatted_training_date()
        topics = profile.training_contents or ["Đào tạo nhận thức chung", "Đào tạo Đánh giá viên nội bộ"]
        blocks = [
            DocumentBlock(block_type="heading", level=1, text="Kế hoạch tổ chức khóa đào tạo"),
            DocumentBlock(
                block_type="table",
                table=DocumentTable(
                    caption="Bảng 1: Thông tin tổng quan khóa đào tạo",
                    headers=["Hạng mục", "Nội dung chi tiết"],
                    rows=[
                        ["Đơn vị tổ chức / tiếp nhận", profile.company_full_name],
                        ["Địa điểm thực hiện đào tạo", exec_addr_str],
                        ["Ngày thực hiện đào tạo", train_date],
                        ["Nội dung đào tạo", "; ".join(topics)],
                        ["Số lượng học viên dự kiến", f"{len(profile.trainees)} học viên" if profile.trainees else "Theo danh sách phòng ban"],
                    ],
                    col_widths_ratio=[0.35, 0.65],
                ),
            ),
            DocumentBlock(block_type="heading", level=1, text="Chương trình và nội dung giảng dạy chi tiết"),
            DocumentBlock(block_type="heading", level=2, text="Nội dung các học phần đào tạo"),
            DocumentBlock(block_type="heading", level=3, text="Lý thuyết nền tảng và yêu cầu tiêu chuẩn"),
            DocumentBlock(block_type="heading", level=4, text="Thực hành tình huống gắn phạm vi doanh nghiệp"),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"Chương trình đào tạo tập trung vào phạm vi hoạt động thực tế của {profile.company_full_name}: "
                    f"{profile.scopes.assessment_scope}, giúp học viên nắm vững nguyên tắc áp dụng và kỹ năng đánh giá nội bộ theo ISO 19011:2018."
                ),
            ),
            DocumentBlock(block_type="bullet_list", items=[f"Học phần {i}: {t} — Lý thuyết cốt lõi và bài tập thực hành tại hiện trường." for i, t in enumerate(topics, start=1)]),
            DocumentBlock(block_type="heading", level=1, text="Phụ lục: Đề kiểm tra đánh giá nhận thức cuối khóa", page_break_before=True),
            DocumentBlock(
                block_type="bullet_list",
                items=[
                    "Câu 1: Trình bày mục tiêu, lợi ích và chu trình PDCA của hệ thống quản lý đang áp dụng tại công ty.",
                    "Câu 2: Nêu 07 nguyên tắc đánh giá nội bộ theo ISO 19011:2018 và cách phân biệt Điểm không phù hợp (NC) với Điểm lưu ý (OBS).",
                    "Câu 3: Nêu ít nhất 02 rủi ro hoặc điểm kiểm soát quan trọng tại chính phòng ban của Anh/Chị và biện pháp phòng ngừa.",
                ],
            ),
            DocumentBlock(block_type="signature_block"),
        ]

    else:  # training_attendance_and_record
        subfolder = "05_Dao_Tao_Danh_Gia_Noi_Bo"
        train_date = profile.formatted_training_date()
        topics = "; ".join(profile.training_contents) if profile.training_contents else "Nhận thức chung & Đánh giá nội bộ"
        trainee_rows = (
            [
                [str(i), t.full_name, t.position or "-", t.department or "-", "", "", "Đạt / Chưa đạt", t.note]
                for i, t in enumerate(profile.trainees, start=1)
            ]
            if profile.trainees
            else [
                ["1", "............................................", "..................", "..................", "", "", "", ""],
                ["2", "............................................", "..................", "..................", "", "", "", ""],
            ]
        )
        blocks = [
            DocumentBlock(block_type="heading", level=1, text="Biên bản tổng kết khóa đào tạo"),
            DocumentBlock(
                block_type="paragraph",
                text=(
                    f"Hôm nay, {train_date}, tại {exec_addr_str}, {profile.company_full_name} tổ chức khóa đào tạo "
                    f"với nội dung: {topics}."
                ),
            ),
            DocumentBlock(block_type="heading", level=2, text="Đánh giá kết quả thực hiện"),
            DocumentBlock(block_type="heading", level=3, text="Mức độ tham gia và tiếp thu của học viên"),
            DocumentBlock(block_type="heading", level=4, text="Kết luận và đề xuất áp dụng sau đào tạo"),
            DocumentBlock(
                block_type="paragraph",
                text="Học viên hoàn thành bài kiểm tra cuối khóa đạt yêu cầu sẽ được ghi nhận vào hồ sơ năng lực và cấp chứng nhận đào tạo nội bộ.",
            ),
            DocumentBlock(
                block_type="heading",
                level=1,
                text="Phụ lục: Danh sách học viên, bảng điểm danh và kết quả kiểm tra",
                page_break_before=True,
            ),
            DocumentBlock(
                block_type="table",
                table=DocumentTable(
                    caption=f"Bảng Phụ lục: Danh sách điểm danh khóa đào tạo ({train_date}) — Định hình Landscape",
                    headers=[
                        "STT",
                        "Họ và tên học viên",
                        "Chức vụ",
                        "Phòng ban",
                        "Ký nhận Sáng",
                        "Ký nhận Chiều",
                        "Kết quả kiểm tra",
                        "Ghi chú",
                    ],
                    rows=trainee_rows,
                    prefer_landscape=True,
                ),
            ),
            DocumentBlock(block_type="signature_block"),
        ]

    return DocumentAST(
        doc_code=doc_item.doc_code,
        doc_title=doc_item.doc_title,
        doc_type=doc_item.doc_type,
        output_subfolder=subfolder,
        banner=banner,
        blocks=blocks,
        rag_citations=citations,
        legacy_names_to_check=legacy_names,
    )


def _draft_single_document(
    profile: CompanyProfile,
    doc_item: DocumentPlanItem,
    tpl_ctx: dict[str, Any],
    rag_hits: list[dict[str, Any]],
    prior_qa: QAReport | None,
    router: GeminiRouter,
    research_brief_vi: str = "",
) -> DocumentAST:
    """Soạn thảo 1 tài liệu bằng Gemini/Ollama Structured Output (có fallback tất định siêu sạch + ghi nhận rõ nguồn `drafted_by`)."""
    skill_id = SPECIALIST_SKILL_MAP.get(doc_item.owner_specialist, "SK-05")
    skill = get_skill_registry().get(skill_id)

    # Phương án A (CLONE_TEMPLATE): đọc trọn file .docx gốc -> lập TemplateEditPlan sửa trực tiếp giữ nguyên layout!
    if doc_item.action == "CLONE_TEMPLATE" and tpl_ctx.get("exists"):
        from pathlib import Path as _Path

        local_tpl = _Path(str(tpl_ctx.get("path", "")))
        if local_tpl.is_file() and local_tpl.suffix.lower() == ".docx":
            from src.core.llm_router import get_chat_router
            from src.formatting.docx_template_tailor import build_template_edit_plan

            # Ở chế độ Hybrid (LLM_PROVIDER=ollama, CHAT_LLM_PROVIDER=gemini), ưu tiên dùng
            # router Gemini Cloud (`gemini_flash`) cho TemplateEditPlan (cần ngữ cảnh tới 22.000 ký tự).
            tpl_router = router
            tpl_tier = skill.model_tier
            if getattr(router, "is_ollama", False):
                try:
                    chat_r = get_chat_router()
                    if (not chat_r.is_dry_run) and (not chat_r.is_ollama):
                        tpl_router = chat_r
                        tpl_tier = "gemini_flash"
                except Exception as exc:
                    logger.debug("Không khởi tạo được chat_router ưu tiên cho clone template (giữ router mặc định): %s", exc)

            edit_plan, drafted_by, detected_legacy = build_template_edit_plan(
                template_docx_path=local_tpl,
                profile=profile,
                doc_item=doc_item,
                rag_hits=rag_hits,
                router=tpl_router,
                prior_qa=prior_qa,
                research_brief_vi=research_brief_vi,
                system_instruction=skill.build_system_prompt(),
                tier=tpl_tier,
                extra_legacy_names=list(tpl_ctx.get("legacy_company_names", []) or []),
            )
            return DocumentAST(
                doc_code=doc_item.doc_code,
                doc_title=doc_item.doc_title,
                doc_type=doc_item.doc_type,
                output_subfolder=doc_item.output_subfolder or doc_item.drive_folder_hint or "01_Tai_Lieu_Mau",
                banner=_make_banner(profile, doc_item),
                blocks=[],
                rag_citations=[f"[{h['bucket']}] {h['source_file']}" for h in rag_hits[:4]],
                legacy_names_to_check=detected_legacy,
                drafted_by=drafted_by,
                template_mode_in_place=True,
                source_template_local_path=str(local_tpl),
                source_template_filename=str(tpl_ctx.get("file_name") or local_tpl.name),
                template_edit_plan_json=edit_plan.model_dump_json(),
                template_tailored_summary=edit_plan.summary_vi,
            )

    base_ast = _build_deterministic_ast(profile, doc_item, tpl_ctx, rag_hits)

    if router.is_dry_run:
        base_ast.drafted_by = "dry_run"
        return base_ast

    rag_snippet = "\n\n".join(
        f"[{h['bucket']} | {h['source_file']}]\n{h['content'][:700]}" for h in rag_hits[:5]
    )
    brief_section = (
        f"- Tóm tắt đối chiếu đa miền từ Bounded Sub-Agents (ưu tiên tích hợp đủ nghĩa vụ ISO/Pháp lý/NSCL):\n"
        f"{research_brief_vi.strip()[:2000]}\n\n"
        if research_brief_vi and research_brief_vi.strip()
        else ""
    )
    qa_feedback = ""
    if prior_qa and not prior_qa.passed:
        qa_feedback = "\n[LỖI QA CẦN KHẮC PHỤC NGAY]\n" + "\n".join(
            f"- ({iss.layer}) {iss.message} -> {iss.suggestion}" for iss in prior_qa.issues
        )

    prompt = (
        f"Hãy biên soạn hoàn chỉnh đối tượng JSON DocumentAST tiếng Việt chuẩn TCVN 6909:2001 cho tài liệu:\n"
        f"- Mã tài liệu: {doc_item.doc_code}\n"
        f"- Tên tài liệu: {doc_item.doc_title}\n"
        f"- Loại tài liệu: {doc_item.doc_type} (Hành động: {doc_item.action})\n"
        f"- Tiêu chuẩn bao phủ: {doc_item.standards_covered}\n"
        f"- Trường dữ liệu áp dụng: {doc_item.applicable_fields}\n"
        f"- Thông tin doanh nghiệp:\n{profile.model_dump_json(indent=2)}\n\n"
        f"- Nội dung file mẫu tham khảo từ Google Drive (TUYỆT ĐỐI XÓA SẠCH tên công ty mẫu cũ {tpl_ctx.get('legacy_company_names', [])}):\n"
        f"{str(tpl_ctx.get('text_preview', ''))[:4000]}\n\n"
        f"{brief_section}"
        f"- Tri thức truy xuất từ kho RAG phân luồng:\n{rag_snippet}\n"
        f"{qa_feedback}\n\n"
        f"Lưu ý: Bắt buộc tuân thủ cấu trúc 4 cấp đề mục (level 1..4), đặt page_break_before=true trước Phụ lục, "
        f"và đặt prefer_landscape=true cho mọi bảng từ 7 cột trở lên. Giữ nguyên doc_code='{doc_item.doc_code}'."
    )
    try:
        generated = router.generate_structured(
            prompt,
            DocumentAST,
            system_instruction=skill.build_system_prompt(),
            tier=skill.model_tier,
        )
        if generated is not None and generated.blocks:
            generated.doc_code = doc_item.doc_code
            generated.doc_type = doc_item.doc_type
            generated.output_subfolder = base_ast.output_subfolder
            generated.banner = base_ast.banner
            generated.rag_citations = base_ast.rag_citations
            generated.legacy_names_to_check = base_ast.legacy_names_to_check
            generated.drafted_by = "llm"
            return generated
        logger.warning(
            "Specialist %s trả về DocumentAST rỗng cho '%s' — dùng mẫu tất định dự phòng.",
            doc_item.owner_specialist,
            doc_item.doc_code,
        )
    except Exception as exc:
        logger.warning(
            "Specialist %s lỗi gọi LLM cho '%s' (%s) — tự hạ cánh về mẫu tất định dự phòng.",
            doc_item.owner_specialist,
            doc_item.doc_code,
            exc,
        )
    base_ast.drafted_by = "deterministic_fallback"
    return base_ast


def run_specialist_agents(state: ISOAgentGraphState) -> dict[str, Any]:
    """Chạy 4 nhóm Specialist Agents (tự động chuyển sang tuần tự `max_workers=1` trên GPU Local VRAM nhỏ để chống timeout Ollama)."""
    task_id = state["task_id"]
    profile = state["company_profile"]
    plan = state["master_plan"]
    tpl_contexts = state.get("template_contexts", {})
    rag_contexts = state.get("rag_contexts", {})
    research_brief_vi = str(state.get("research_brief_vi") or "").strip()
    existing_asts = dict(state.get("drafted_asts", {}))
    qa_reports = state.get("qa_reports", {})
    retry_count = int(state.get("retry_count", 0))
    router = get_gemini_router()

    # Nếu đang ở vòng sửa lỗi QA -> chỉ soạn lại những tài liệu chưa đạt QA
    docs_to_process = [
        d for d in plan.documents
        if d.doc_code not in qa_reports or not qa_reports[d.doc_code].passed
    ]
    if not docs_to_process:
        docs_to_process = list(plan.documents)

    def _worker(doc_item: DocumentPlanItem) -> tuple[str, DocumentAST]:
        ast = _draft_single_document(
            profile=profile,
            doc_item=doc_item,
            tpl_ctx=tpl_contexts.get(doc_item.doc_code, {}),
            rag_hits=rag_contexts.get(doc_item.doc_code, []),
            prior_qa=qa_reports.get(doc_item.doc_code),
            router=router,
            research_brief_vi=research_brief_vi,
        )
        return doc_item.doc_code, ast

    run_seq = router.is_ollama and should_run_sequential_for_hardware()
    max_workers = 1 if run_seq else min(4, max(1, len(docs_to_process)))
    if max_workers == 1:
        for doc_item in docs_to_process:
            code, ast = _worker(doc_item)
            existing_asts[code] = ast
    else:
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = [
                pool.submit(contextvars.copy_context().run, _worker, doc_item)
                for doc_item in docs_to_process
            ]
            for fut in futures:
                code, ast = fut.result()
                existing_asts[code] = ast

    llm_count = sum(1 for d in docs_to_process if existing_asts[d.doc_code].drafted_by == "llm")
    fb_count = sum(1 for d in docs_to_process if existing_asts[d.doc_code].drafted_by == "deterministic_fallback")
    mode_label = "tuần tự (bảo vệ VRAM Local)" if max_workers == 1 else f"song song ({max_workers} luồng)"
    brief_note = " • có tích hợp tóm tắt Sub-Agents" if research_brief_vi else ""
    fallback_note = f" (LLM: {llm_count}, mẫu dự phòng: {fb_count})" if not router.is_dry_run else " (chế độ dry-run)"

    return {
        "drafted_asts": existing_asts,
        "status": "working",
        "handoff_log": [
            HandoffMessage(
                task_id=task_id,
                from_agent="specialist_agents",
                to_agent="formatter_agent",
                skill_used="SK-05/06/07/08",
                status="completed",
                retry_count=retry_count,
                summary_vi=(
                    f"Nhóm Specialist Agents đã soạn {mode_label} xong {len(docs_to_process)} DocumentAST "
                    f"(vòng {retry_count + 1}){fallback_note}{brief_note}."
                ),
            )
        ],
    }
