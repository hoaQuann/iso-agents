"""Sales Agents 1–3: Intake (OCR ĐKKD + Raw Text), Classifier (Scale/Industry), and Product Code Scanner (HS/VSIC/IAF)."""

from __future__ import annotations

import io
import json
import logging
import re
import unicodedata
from typing import Any

from pydantic import BaseModel, Field

from src.core.guardrails_pii import check_user_input_guardrails
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.hs_catalog_fts import search_hs_catalog
from src.sales.llm_bridge import SalesLLMBridge, get_sales_llm_bridge
from src.sales.pricing_calculator import (
    classify_company_scale,
    classify_industry_group,
)
from src.sales.prompts_loader import SalesKnowledgeCatalog, get_sales_knowledge_catalog
from src.sales.schemas import (
    AuditSiteRecord,
    CustomerIntakeInput,
    IndustryAnalysis,
    NormalizedCustomerProfile,
    OCRBusinessLicenseResult,
    ProductCodeItem,
    ProductCodeScanResult,
)

logger = logging.getLogger("iso_agent.sales_intake")

_SAME_MARKERS = {
    "trùng",
    "trung",
    "trùng trụ sở",
    "trùng địa chỉ trụ sở",
    "giống trụ sở",
    "như trên",
    "nt",
    "same",
}

HS_VSIC_IAF_CATALOG: list[dict[str, Any]] = [
    {
        "keywords": ["yến sào", "tổ yến", "yến tinh chế", "yến thô"],
        "product_name": "Tổ yến / Yến sào (thô & tinh chế)",
        "hs_code": "0410.00.10",
        "hs_chapter_note": "Chương 04 — Sản phẩm ăn được có nguồn gốc động vật (Tổ yến)",
        "vsic_code": "1079 — Sản xuất thực phẩm khác chưa được phân vào đâu (sơ chế, tinh chế tổ yến)",
        "iaf_ea_code": "IAF 03 — Thực phẩm, đồ uống và thuốc lá",
        "food_chain_category": "Category C1 / C4 — Chế biến sản phẩm động vật & sản phẩm ổn định nhiệt độ thường",
        "regulatory_note": "Cần TCCS riêng cho dòng Yến sào (tách biệt với Nước yến), kiểm nghiệm ATTP ISO/IEC 17025.",
    },
    {
        "keywords": ["yến nước", "nước yến", "yến chưng", "đồ uống", "nước giải khát", "nước ép", "trà đóng chai"],
        "product_name": "Nước yến chưng sẵn / Đồ uống đóng chai",
        "hs_code": "2202.99",
        "hs_chapter_note": "Chương 22 — Đồ uống không cồn khác (nước yến, đồ uống dinh dưỡng đóng chai/hũ)",
        "vsic_code": "1104 — Sản xuất đồ uống không cồn, nước khoáng",
        "iaf_ea_code": "IAF 03 — Thực phẩm, đồ uống và thuốc lá",
        "food_chain_category": "Category C4 — Sản phẩm ổn định ở nhiệt độ thường (đồ uống tiệt trùng)",
        "regulatory_note": "Tách riêng TCCS đối với dòng Nước yến / đồ uống; bắt buộc kiểm nghiệm chỉ tiêu vi sinh & kim loại nặng.",
    },
    {
        "keywords": ["chè", "trà xanh", "trà sen", "chè xanh", "chè sen", "trà ô long", "trà thảo mộc"],
        "product_name": "Chè / Trà khô chế biến & đóng gói",
        "hs_code": "0902.10 / 0902.20",
        "hs_chapter_note": "Chương 09 — Cà phê, chè, chè Paragoay và các loại gia vị (Chè xanh, chè ướp hương)",
        "vsic_code": "1079 — Sản xuất thực phẩm khác (chế biến và đóng gói chè)",
        "iaf_ea_code": "IAF 03 — Thực phẩm, đồ uống và thuốc lá",
        "food_chain_category": "Category C4 — Chế biến sản phẩm ổn định ở nhiệt độ thường",
        "regulatory_note": "Mỗi dòng sản phẩm riêng (VD: Chè xanh & Chè sen) lập TCCS riêng; bắt buộc thử nghiệm dư lượng BVTV & kim loại nặng.",
    },
    {
        "keywords": ["cà phê", "cafe", "coffee", "rang xay", "cà phê hòa tan"],
        "product_name": "Cà phê rang xay / Cà phê chế biến",
        "hs_code": "0901.21 / 2101.11",
        "hs_chapter_note": "Chương 09 (Cà phê rang) / Chương 21 (Cà phê hòa tan, chiết xuất cà phê)",
        "vsic_code": "1079 — Sản xuất thực phẩm khác (rang xay, chế biến cà phê)",
        "iaf_ea_code": "IAF 03 — Thực phẩm, đồ uống và thuốc lá",
        "food_chain_category": "Category C4 — Chế biến sản phẩm ổn định ở nhiệt độ thường",
        "regulatory_note": "Kiểm nghiệm Ochratoxin A, kim loại nặng, độ ẩm theo TCVN/QCVN thực phẩm.",
    },
    {
        "keywords": ["gạo", "lúa gạo", "ngũ cốc", "bột mì", "bún", "phở khô", "miến"],
        "product_name": "Gạo / Ngũ cốc & Sản phẩm chế biến từ ngũ cốc",
        "hs_code": "1006.30 / 1902.30",
        "hs_chapter_note": "Chương 10 (Ngũ cốc, gạo xát) / Chương 19 (Sản phẩm chế biến từ ngũ cốc)",
        "vsic_code": "1061 — Xay xát và sản xuất bột thô",
        "iaf_ea_code": "IAF 03 — Thực phẩm, đồ uống và thuốc lá",
        "food_chain_category": "Category C4 — Chế biến sản phẩm ổn định ở nhiệt độ thường",
        "regulatory_note": "Kiểm nghiệm tồn dư thuốc BVTV, độc tố vi nấm (Aflatoxin) & kim loại nặng.",
    },
    {
        "keywords": ["rau", "củ", "quả", "trái cây", "sầu riêng", "xoài", "thanh long", "bưởi", "vietgap", "hữu cơ", "11401", "11041", "globalgap", "vùng trồng", "trồng trọt"],
        "product_name": "Nông sản trồng trọt (Rau, củ, quả tươi — Vùng trồng)",
        "hs_code": "0709 / 0810",
        "hs_chapter_note": "Chương 07 (Rau củ tươi) / Chương 08 (Quả và quả hạch ăn được)",
        "vsic_code": "0118 / 0121 — Trồng rau, đậu các loại và trồng cây ăn quả",
        "iaf_ea_code": "IAF 01 — Nông nghiệp, lâm nghiệp và thủy sản",
        "food_chain_category": "Category A1 — Trồng trọt cây trồng (Farming of Plants)",
        "regulatory_note": "Phân hạng quy mô theo diện tích vùng trồng (Ha); bắt buộc thử nghiệm mẫu đất, nước tưới và dư lượng BVTV trên sản phẩm.",
    },
    {
        "keywords": ["tôm", "cá", "thủy sản", "hải sản", "mực", "ao nuôi", "nuôi trồng thủy sản", "nước mắm"],
        "product_name": "Thủy sản nuôi trồng / Chế biến thủy hải sản",
        "hs_code": "0303 / 0306 / 1604",
        "hs_chapter_note": "Chương 03 (Cá, giáp xác, động vật thân mềm) / Chương 16 (Chế phẩm từ thủy sản)",
        "vsic_code": "0321 / 1020 — Nuôi trồng thủy sản / Chế biến, bảo quản thủy sản",
        "iaf_ea_code": "IAF 01 (Nuôi trồng) / IAF 03 (Chế biến thực phẩm, thủy sản)",
        "food_chain_category": "Category A2 (Nuôi trồng thủy sản) / Category C1 (Chế biến sản phẩm động vật)",
        "regulatory_note": "Bắt buộc kiểm nghiệm kháng sinh cấm, kim loại nặng & vi sinh theo QCVN / tiêu chuẩn xuất khẩu EU-FDA.",
    },
    {
        "keywords": ["hạt điều", "tiêu", "gia vị", "mật ong", "bánh", "kẹo", "thực phẩm", "sữa", "thịt", "xúc xích"],
        "product_name": "Thực phẩm chế biến & Nông sản thực phẩm",
        "hs_code": "0801 / 0904 / 1905 / 2106",
        "hs_chapter_note": "Chương 08–21 — Nông sản chế biến, bánh kẹo, gia vị và chế phẩm thực phẩm",
        "vsic_code": "1071 / 1079 — Sản xuất các loại bánh & sản xuất thực phẩm khác",
        "iaf_ea_code": "IAF 03 — Thực phẩm, đồ uống và thuốc lá",
        "food_chain_category": "Category C3 / C4 — Chế biến sản phẩm hỗn hợp động-thực vật / ổn định nhiệt độ thường",
        "regulatory_note": "Bắt buộc thử nghiệm ATTP tại phòng lab ISO/IEC 17025; đối chiếu tự công bố / TCCS.",
    },
    {
        "keywords": ["xi măng", "gạch", "vật liệu xây dựng", "vlxd", "qcvn 16", "thép xây dựng", "kính xây dựng", "bê tông", "sơn tường"],
        "product_name": "Vật liệu xây dựng (Xi măng, Gạch ốp lát, Bê tông, Kính, Sơn — QCVN 16)",
        "hs_code": "2523 / 6907 / 6810 / 7214",
        "hs_chapter_note": "Chương 25 (Xi măng), 68 (Bê tông), 69 (Gạch gốm sứ), 72 (Sắt thép xây dựng)",
        "vsic_code": "2394 / 2395 — Sản xuất xi măng, vôi, thạch cao & bê tông, sản phẩm VLXD",
        "iaf_ea_code": "IAF 15 (Sản phẩm khoáng phi kim) / IAF 16 (Bê tông, xi măng, vôi) / IAF 17 (Kim loại)",
        "food_chain_category": "",
        "regulatory_note": "Sản phẩm nhóm 2 bắt buộc Chứng nhận Hợp quy QCVN 16:2023/BXD & thử nghiệm tại phòng LAS-XD chỉ định.",
    },
    {
        "keywords": ["xây dựng", "thi công", "cơ điện", "m&e", "xây lắp", "công trình", "hạ tầng"],
        "product_name": "Thi công Xây dựng dân dụng, Công nghiệp & Cơ điện (M&E)",
        "hs_code": "Không áp dụng (Dịch vụ thi công xây lắp)",
        "hs_chapter_note": "Dịch vụ xây dựng & lắp đặt công trình (không thuộc danh mục hàng hóa XNK)",
        "vsic_code": "4101 / 4102 / 4321 — Xây dựng nhà để ở, nhà không để ở & lắp đặt hệ thống điện",
        "iaf_ea_code": "IAF 28 — Xây dựng (Construction)",
        "food_chain_category": "",
        "regulatory_note": "Thường triển khai bộ 3 đấu thầu QHSE (ISO 9001 + ISO 14001 + ISO 45001).",
    },
    {
        "keywords": ["bao bì nhựa", "nhựa", "chai nhựa", "túi nilon", "polymer", "màng co"],
        "product_name": "Sản phẩm nhựa & Bao bì nhựa công nghiệp / thực phẩm",
        "hs_code": "3923.21 / 3923.30",
        "hs_chapter_note": "Chương 39 — Plastic và các sản phẩm bằng plastic (bao bì, túi, chai lọ)",
        "vsic_code": "2220 — Sản xuất sản phẩm từ plastic",
        "iaf_ea_code": "IAF 14 — Sản phẩm cao su và nhựa (Rubber and plastic products)",
        "food_chain_category": "Category I — Sản xuất bao bì & vật liệu tiếp xúc thực phẩm (nếu dùng cho thực phẩm)",
        "regulatory_note": "Nếu là bao bì tiếp xúc trực tiếp thực phẩm cần tuân thủ QCVN 12-1:2011/BYT.",
    },
    {
        "keywords": ["bao bì giấy", "thùng carton", "in ấn", "giấy"],
        "product_name": "Bao bì giấy, Thùng carton & Sản phẩm in ấn",
        "hs_code": "4819.10 / 4819.20",
        "hs_chapter_note": "Chương 48 — Giấy và bìa; các sản phẩm bằng bột giấy, giấy hoặc bìa",
        "vsic_code": "1702 — Sản xuất giấy nhăn, bìa nhăn, bao bì từ giấy và bìa",
        "iaf_ea_code": "IAF 07 (Bột giấy, giấy và sản phẩm giấy) / IAF 09 (In ấn)",
        "food_chain_category": "Category I — Bao bì tiếp xúc thực phẩm (nếu dùng đóng gói thực phẩm)",
        "regulatory_note": "Thường áp dụng ISO 9001, ISO 14001, FSC (nếu xuất khẩu).",
    },
    {
        "keywords": ["cơ khí", "gia công kim loại", "kết cấu thép", "khuôn mẫu", "ốc vít", "linh kiện kim loại"],
        "product_name": "Gia công cơ khí & Sản phẩm kim loại chế tạo",
        "hs_code": "7308 / 7326 / 8480",
        "hs_chapter_note": "Chương 73 (Sản phẩm bằng sắt/thép) / Chương 84 (Khuôn mẫu, chi tiết máy)",
        "vsic_code": "2592 / 2511 — Gia công cơ khí; xử lý và tráng phủ kim loại; sản xuất cấu kiện kim loại",
        "iaf_ea_code": "IAF 17 — Kim loại cơ bản và các sản phẩm từ kim loại (Basic metals and fabricated metal products)",
        "food_chain_category": "",
        "regulatory_note": "Cần lưu ý kiểm soát hiệu chuẩn thiết bị đo lường & đánh giá CBAM nếu xuất thép/nhôm sang EU.",
    },
    {
        "keywords": ["thiết bị y tế", "trang thiết bị y tế", "khẩu trang", "găng tay y tế", "vật tư y tế", "13485", "dược phẩm", "y tế"],
        "product_name": "Trang thiết bị y tế / Vật tư y tế & Dược phẩm",
        "hs_code": "9018 / 3004 / 6307.90",
        "hs_chapter_note": "Chương 90 (Dụng cụ, thiết bị y tế) / Chương 30 (Dược phẩm) / 6307 (Khẩu trang y tế)",
        "vsic_code": "3250 / 2100 — Sản xuất thiết bị, dụng cụ y tế, nha khoa / Sản xuất thuốc",
        "iaf_ea_code": "IAF 19 (Thiết bị điện & quang học) / IAF 12 (Hóa chất & Dược) / IAF 38 (Y tế)",
        "food_chain_category": "",
        "regulatory_note": "Bắt buộc ISO 13485:2016 để công bố đủ điều kiện sản xuất TTBYT theo Nghị định 98/2021/NĐ-CP.",
    },
    {
        "keywords": ["phần mềm", "cntt", "công nghệ thông tin", "saas", "ai", "dữ liệu", "data", "cloud", "27001", "lập trình"],
        "product_name": "Phát triển Phần mềm, Dịch vụ CNTT & Quản trị Dữ liệu",
        "hs_code": "Không áp dụng (Dịch vụ phần mềm & CNTT phi hàng hóa)",
        "hs_chapter_note": "Dịch vụ công nghệ thông tin / Phần mềm (không phân loại HS hàng hóa vật lý)",
        "vsic_code": "6201 / 6202 / 6311 — Lập trình máy vi tính, tư vấn CNTT & xử lý dữ liệu",
        "iaf_ea_code": "IAF 33 — Công nghệ thông tin (Information technology)",
        "food_chain_category": "",
        "regulatory_note": "Ưu tiên ISO/IEC 27001:2022, ISO/IEC 27701 & ISO/IEC 42001 (quản trị AI).",
    },
    {
        "keywords": ["điện tử", "linh kiện điện tử", "pin năng lượng", "solar", "tủ điện", "dây cáp điện", "đèn led"],
        "product_name": "Thiết bị điện, Linh kiện điện tử & Năng lượng mặt trời",
        "hs_code": "8504 / 8537 / 8541 / 8544",
        "hs_chapter_note": "Chương 85 — Máy điện, thiết bị điện tử, bảng tủ điện, tế bào quang điện, dây cáp điện",
        "vsic_code": "2610 / 2710 / 2732 — Sản xuất linh kiện điện tử, thiết bị phân phối điện & dây cáp",
        "iaf_ea_code": "IAF 19 — Thiết bị điện và quang học (Electrical and optical equipment)",
        "food_chain_category": "",
        "regulatory_note": "Kiểm tra QCVN 4 / QCVN 9 (tương thích điện từ EMC) & RoHS nếu xuất khẩu.",
    },
    {
        "keywords": ["dệt may", "may mặc", "quần áo", "vải", "giày dép", "da giày"],
        "product_name": "Dệt may, Quần áo & Da giày",
        "hs_code": "6109 / 6204 / 6403",
        "hs_chapter_note": "Chương 61–62 (Quần áo dệt kim/không dệt kim) / Chương 64 (Giày, dép)",
        "vsic_code": "1410 / 1520 — May trang phục / Sản xuất giày dép",
        "iaf_ea_code": "IAF 04 (Dệt và sản phẩm dệt) / IAF 05 (Da và sản phẩm da)",
        "food_chain_category": "",
        "regulatory_note": "Kiểm tra QCVN 01:2017/BCT về hàm lượng Formaldehyt & Amin thơm trong sản phẩm dệt may.",
    },
    {
        "keywords": ["gỗ", "nội thất", "đồ gỗ", "ván ép", "pallet"],
        "product_name": "Chế biến gỗ & Sản xuất đồ gỗ nội thất",
        "hs_code": "4407 / 4412 / 9403",
        "hs_chapter_note": "Chương 44 (Gỗ và sản phẩm bằng gỗ) / Chương 94 (Đồ nội thất)",
        "vsic_code": "1610 / 1621 / 3100 — Cưa, xẻ gỗ; sản xuất ván ép & giường, tủ, bàn, ghế",
        "iaf_ea_code": "IAF 06 — Gỗ và các sản phẩm từ gỗ (Wood and wood products)",
        "food_chain_category": "",
        "regulatory_note": "Xuất khẩu EU/Mỹ cần lưu ý nguồn gốc gỗ hợp pháp (FSC / EUDR).",
    },
    {
        "keywords": ["hóa chất", "mỹ phẩm", "chất tẩy rửa", "phân bón", "sơn công nghiệp"],
        "product_name": "Hóa chất, Mỹ phẩm & Chế phẩm công nghiệp",
        "hs_code": "3304 / 3402 / 3105 / 3808",
        "hs_chapter_note": "Chương 31 (Phân bón) / Chương 33 (Mỹ phẩm) / Chương 34 (Tẩy rửa) / Chương 38 (Hóa chất)",
        "vsic_code": "2023 / 2012 / 2029 — Sản xuất mỹ phẩm, xà phòng, phân bón & sản phẩm hóa chất khác",
        "iaf_ea_code": "IAF 12 — Hóa chất, sản phẩm hóa chất và sợi (Chemicals, chemical products and fibres)",
        "food_chain_category": "",
        "regulatory_note": "Mỹ phẩm cần CGMP-ASEAN / ISO 22716; phân bón cần Hợp quy theo QCVN 01-189:2019/BNNPTNT.",
    },
    {
        "keywords": ["logistics", "vận tải", "kho bãi", "giao nhận", "xuất nhập khẩu", "thương mại"],
        "product_name": "Dịch vụ Logistics, Kho bãi & Thương mại XNK",
        "hs_code": "Không áp dụng (Dịch vụ logistics / thương mại)",
        "hs_chapter_note": "Dịch vụ vận tải, lưu kho và phân phối thương mại",
        "vsic_code": "5210 / 5229 / 4690 — Kho bãi, lưu giữ hàng hóa, dịch vụ hỗ trợ vận tải & bán buôn tổng hợp",
        "iaf_ea_code": "IAF 31 (Vận tải, kho bãi & thông tin liên lạc) / IAF 29 (Bán buôn, bán lẻ)",
        "food_chain_category": "Category G — Cung cấp dịch vụ vận chuyển & bảo quản (nếu lưu kho thực phẩm)",
        "regulatory_note": "Nếu lưu kho/vận chuyển thực phẩm lạnh cần kiểm soát chuỗi lạnh theo ISO 22000 / HACCP.",
    },
]


class _LLMClassificationRefinement(BaseModel):
    sales_advisory_notes: list[str] = Field(
        default_factory=list,
        description="3-5 điểm nhấn tư vấn chiến lược để Sales trao đổi và chốt phương án với khách hàng",
    )
    extra_rationale: str = Field(
        default="",
        description="Nhận xét bổ sung chuyên sâu về mức độ sẵn sàng của doanh nghiệp theo ngành nghề",
    )


class _LLMProductCodeOutput(BaseModel):
    items: list[ProductCodeItem] = Field(
        default_factory=list,
        description="Danh sách từng dòng sản phẩm/dịch vụ kèm HS Code, VSIC, IAF/EA Code và ISO 22003",
    )


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


def _extract_from_raw_sales_message(raw: str) -> dict[str, str | int | float | None]:
    """Bộ tách thông minh cho mẫu tin nhắn 6 câu hỏi chuẩn của Sales."""
    text = _nfc(raw)
    extracted: dict[str, str | int | float | None] = {}

    patterns = {
        "company_and_tax": r"(?:tên công ty(?:\s*/\s*mã số thuế)?|đơn vị)\s*:\s*(.+)",
        "tax_code": r"(?:mã số thuế|mst|số đkkd)\s*:\s*([0-9\-]+)",
        "headquarters_address": r"(?:địa chỉ trụ sở(?: chính)?)\s*:\s*(.+)",
        "factory_address": r"(?:địa chỉ xưởng(?: sản xuất)?|nhà máy|vùng trồng)\s*:\s*(.+)",
        "business_scope": r"(?:lĩnh vực hoạt động|ngành nghề|sản phẩm)\s*:\s*(.+)",
        "employees": r"(?:số lượng nhân viên|nhân sự)\s*:\s*(.+)",
        "departments": r"(?:số lượng phòng ban|phòng ban)\s*:\s*(.+)",
    }

    for key, pat in patterns.items():
        m = re.search(pat, text, flags=re.IGNORECASE)
        if m:
            extracted[key] = m.group(1).strip()

    if extracted.get("company_and_tax"):
        val = str(extracted["company_and_tax"])
        tax_m = re.search(r"\b(\d{10}(?:-\d{3})?)\b", val)
        if tax_m and not extracted.get("tax_code"):
            extracted["tax_code"] = tax_m.group(1)
            val = re.sub(r"[-–/|,\s]*\b" + re.escape(tax_m.group(1)) + r"\b", "", val).strip(" -–/|,")
        extracted["company_name"] = val

    if extracted.get("employees"):
        emp_str = str(extracted["employees"])
        nums = [int(n) for n in re.findall(r"\d+", emp_str)]
        if "chính thức" in emp_str.lower() and ("thuê" in emp_str.lower() or "thời vụ" in emp_str.lower()) and len(nums) >= 2:
            extracted["official_employees"] = nums[0]
            extracted["contract_employees"] = nums[1]
        elif nums:
            extracted["estimated_total_employees"] = sum(nums) if "+" in emp_str else nums[0]

    if extracted.get("departments"):
        dep_str = str(extracted["departments"])
        nums = [int(n) for n in re.findall(r"\d+", dep_str)]
        if nums:
            extracted["department_count"] = nums[0]
        extracted["department_details"] = dep_str

    ha_m = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:ha|hecta|héc[- ]?ta)\b", text, flags=re.IGNORECASE)
    if ha_m:
        try:
            extracted["farming_area_ha"] = float(ha_m.group(1).replace(",", "."))
        except ValueError as exc:
            logger.debug("Bỏ qua giá trị diện tích Ha không hợp lệ (%s): %s", ha_m.group(1), exc)

    return extracted


def _sanitize_guardrail_text(val: str | None) -> str:
    """Validate & redact PII (CCCD/API keys) while preserving MST; raise ValueError on blocked input."""
    raw = (val or "").strip()
    if not raw:
        return ""
    gr = check_user_input_guardrails(raw)
    if not gr.allowed:
        raise ValueError(gr.blocked_reason)
    return gr.sanitized_text


def _infer_legal_entity(company_name: str, explicit_type: str | None) -> str:
    if explicit_type and _nfc(explicit_type):
        return _nfc(explicit_type)
    low = (company_name or "").lower()
    if "tập đoàn" in low or "group" in low or "tổng công ty" in low:
        return "Tập đoàn / Tổng công ty"
    if "hợp tác xã" in low or "htx" in low:
        return "Hợp tác xã (HTX)"
    if "nông hộ" in low or "hộ kinh doanh" in low:
        return "Hộ kinh doanh / Nông hộ"
    if "cổ phần" in low or "ctcp" in low:
        return "Công ty Cổ phần"
    if "tnhh" in low or "trách nhiệm hữu hạn" in low:
        return "Công ty TNHH"
    return "Doanh nghiệp / Tổ chức"


def _resolve_bridge(router: Any = None, bridge: SalesLLMBridge | None = None) -> SalesLLMBridge:
    if bridge is not None:
        return bridge
    if isinstance(router, SalesLLMBridge):
        return router
    return get_sales_llm_bridge(router=router)


def _run_optional_ocr(
    router: Any,
    dkkd_image_bytes: bytes | None,
    dkkd_mime: str = "image/jpeg",
    *,
    filename: str = "dkkd.jpg",
    bridge: SalesLLMBridge | None = None,
) -> OCRBusinessLicenseResult:
    """Run multimodal Vision OCR via `SalesLLMBridge` / `GeminiRouter` (`response_schema`, `attachments`)."""
    if not dkkd_image_bytes:
        return OCRBusinessLicenseResult()

    eff_bridge = _resolve_bridge(router=router, bridge=bridge)
    if eff_bridge.is_dry_run:
        return OCRBusinessLicenseResult()

    kb = get_sales_knowledge_catalog()
    sys_prompt = kb.get_prompt("agent_01_intake_ocr") or (
        "Bạn là chuyên viên OCR trích xuất thông tin Giấy Đăng ký Kinh doanh (GPKD) chuẩn Unicode NFC."
    )
    user_prompt = (
        f"Hãy đọc bản scan ĐKKD / GCN HTX / Nông hộ ({filename}) đính kèm và trích xuất chính xác: "
        "Tên đơn vị (`company_name`), Mã số thuế (`tax_code`), Loại hình (`legal_entity_type`), "
        "Địa chỉ trụ sở (`headquarters_address`), Ngành nghề kinh doanh chính (`business_scope`), "
        "và Người đại diện pháp luật (`legal_representative`)."
    )

    try:
        res = eff_bridge.generate_structured(
            user_prompt,
            response_schema=OCRBusinessLicenseResult,
            system_instruction=sys_prompt,
            tier="sales_multimodal_vision",
            attachments=[(dkkd_image_bytes, dkkd_mime or "image/jpeg")],
        )
        if isinstance(res, OCRBusinessLicenseResult):
            return res
        if isinstance(res, dict):
            return OCRBusinessLicenseResult(**res)
    except Exception as exc:
        logger.warning("OCR ĐKKD Vision fallback (%s): %s", dkkd_mime, exc)

    # PDF text extraction fallback when multimodal PDF fails on a text-only backend
    if (dkkd_mime or "").lower() == "application/pdf":
        try:
            from pypdf import PdfReader  # type: ignore[import-untyped]

            reader = PdfReader(io.BytesIO(dkkd_image_bytes))
            extracted_txt = "\n".join(page.extract_text() or "" for page in reader.pages[:4]).strip()
            if extracted_txt:
                res_txt = eff_bridge.generate_structured(
                    f"{user_prompt}\n\nNội dung text trích xuất từ PDF:\n{extracted_txt[:6000]}",
                    response_schema=OCRBusinessLicenseResult,
                    system_instruction=sys_prompt,
                    tier="sales_fast_extraction",
                )
                if isinstance(res_txt, OCRBusinessLicenseResult):
                    return res_txt
        except Exception as pdf_exc:
            logger.debug("PDF OCR text fallback skipped: %s", pdf_exc)

    return OCRBusinessLicenseResult()


def analyze_business_license_document(
    file_bytes: bytes,
    mime_type: str = "image/jpeg",
    filename: str = "dkkd.jpg",
    *,
    router: Any = None,
    bridge: SalesLLMBridge | None = None,
) -> OCRBusinessLicenseResult:
    """Public wrapper for `/api/v1/sales/intake/ocr` to extract structured fields from ĐKKD image/PDF."""
    return _run_optional_ocr(
        router,
        file_bytes,
        mime_type,
        filename=filename,
        bridge=bridge,
    )


def _resolve_headcount(
    intake: CustomerIntakeInput,
    raw_parsed: dict[str, Any],
) -> tuple[int, str, bool]:
    off = intake.official_employees if intake.official_employees is not None else raw_parsed.get("official_employees")
    con = intake.contract_employees if intake.contract_employees is not None else raw_parsed.get("contract_employees")
    est = (
        intake.estimated_total_employees
        if intake.estimated_total_employees is not None
        else raw_parsed.get("estimated_total_employees")
    )
    if off is not None or con is not None:
        o_val = int(off or 0)
        c_val = int(con or 0)
        return max(1, o_val + c_val), f"{o_val} chính thức + {c_val} thuê/thời vụ.", False
    if est is not None:
        total = max(1, int(est))
        return total, f"Ước lượng tổng {total} nhân sự.", False
    return 15, "Chưa cung cấp chính xác (tạm ước lượng quy mô nhỏ 15 nhân sự, cần Sales xác nhận lại).", True


def _build_audit_sites(
    intake: CustomerIntakeInput,
    hq_addr: str,
    raw_factory: str,
) -> tuple[list[AuditSiteRecord], str, bool]:
    clean_hq = _nfc(hq_addr)
    clean_fac = _nfc(raw_factory)
    fac_same = (
        (not clean_fac)
        or clean_fac.lower().strip(" .") in _SAME_MARKERS
        or (bool(clean_hq) and clean_fac.lower() == clean_hq.lower())
    )
    effective_fac = clean_hq if fac_same else clean_fac

    sites: list[AuditSiteRecord] = []
    seen_addrs: set[str] = set()

    def _add_site(
        name: str,
        addr: str,
        site_type: str,
        has_proof: bool,
        proof_note: str,
        *,
        same_as_hq: bool = False,
    ) -> None:
        clean_a = _nfc(addr)
        if not clean_a or clean_a.startswith("[Chưa"):
            return
        key = clean_a.lower()
        if key in seen_addrs:
            return
        seen_addrs.add(key)
        sites.append(
            AuditSiteRecord(
                name=_nfc(name),
                address=clean_a,
                site_type=site_type,  # type: ignore[arg-type]
                has_legal_proof=bool(has_proof),
                legal_proof_note=_nfc(proof_note),
                is_audit_site=True,
                same_as_hq=same_as_hq,
            )
        )

    if intake.hq_is_audit_site and clean_hq:
        _add_site(
            name="Trụ sở chính" + (" (kiêm Xưởng SX)" if fac_same and intake.factory_is_audit_site else ""),
            addr=clean_hq,
            site_type="HQ",
            has_proof=True,
            proof_note="Theo Giấy chứng nhận ĐKKD trụ sở chính",
            same_as_hq=False,
        )

    if intake.factory_is_audit_site and effective_fac and (not fac_same or not intake.hq_is_audit_site):
        fac_proof_note = _sanitize_guardrail_text(intake.factory_legal_proof_note)
        _add_site(
            name="Xưởng / Cơ sở sản xuất",
            addr=effective_fac,
            site_type="FACTORY",
            has_proof=intake.factory_has_legal_proof,
            proof_note=fac_proof_note
            or (
                "Đã xác nhận có giấy tờ pháp lý thuộc DN"
                if intake.factory_has_legal_proof
                else "Chưa bổ sung giấy tờ pháp lý chứng minh thuộc DN"
            ),
            same_as_hq=fac_same,
        )

    for idx_s, extra in enumerate(intake.additional_audit_sites, start=1):
        if not extra.address or not extra.address.strip() or not extra.is_audit_site:
            continue
        extra_name = _sanitize_guardrail_text(extra.name) or f"Địa điểm đánh giá bổ sung #{idx_s}"
        extra_addr = _sanitize_guardrail_text(extra.address)
        extra_note = _sanitize_guardrail_text(extra.legal_proof_note)
        _add_site(
            name=extra_name,
            addr=extra_addr,
            site_type="ADDITIONAL",
            has_proof=extra.has_legal_proof,
            proof_note=extra_note
            or (
                "Đã xác nhận có giấy tờ pháp lý thuộc DN"
                if extra.has_legal_proof
                else "Chưa bổ sung giấy tờ pháp lý chứng minh thuộc DN"
            ),
            same_as_hq=extra.same_as_hq,
        )

    if not sites:
        sites.append(
            AuditSiteRecord(
                name="Địa điểm chính",
                address=clean_hq or effective_fac or "Việt Nam",
                site_type="HQ",
                has_legal_proof=True,
            )
        )

    return sites, effective_fac, fac_same


def run_intake_agent(
    intake: CustomerIntakeInput,
    *,
    router: Any = None,
    bridge: SalesLLMBridge | None = None,
    dkkd_image_bytes: bytes | None = None,
    dkkd_mime: str = "image/jpeg",
    ocr_source_file: str = "",
    ocr_result: OCRBusinessLicenseResult | None = None,
) -> NormalizedCustomerProfile:
    """Normalize 6-group Sales intake with raw-text extraction, Vision OCR, missing-field checklist, and multi-site rules."""
    san_raw_msg = _sanitize_guardrail_text(intake.raw_sales_message)
    san_company_name = _sanitize_guardrail_text(intake.company_name)
    san_hq_addr = _sanitize_guardrail_text(intake.headquarters_address)
    san_factory_addr = _sanitize_guardrail_text(intake.factory_address)
    san_business_scope = _sanitize_guardrail_text(intake.business_scope)
    san_dept_details = _sanitize_guardrail_text(intake.department_details)
    san_factory_proof_note = _sanitize_guardrail_text(intake.factory_legal_proof_note)

    eff_bridge = _resolve_bridge(router=router, bridge=bridge)

    raw_parsed: dict[str, Any] = {}
    if san_raw_msg:
        raw_parsed = _extract_from_raw_sales_message(san_raw_msg)
        if eff_bridge.is_live_llm and not (raw_parsed.get("company_name") and raw_parsed.get("business_scope")):
            try:
                kb = get_sales_knowledge_catalog()
                llm_parsed = eff_bridge.generate_structured(
                    f"Trích xuất thông tin khách hàng từ tin nhắn Sales sau:\n\n{san_raw_msg}",
                    response_schema=CustomerIntakeInput,
                    system_instruction=kb.get_prompt("agent_01_intake_ocr"),
                    tier="sales_fast_extraction",
                )
                if llm_parsed is not None:
                    for field in (
                        "company_name",
                        "tax_code",
                        "legal_entity_type",
                        "headquarters_address",
                        "factory_address",
                        "business_scope",
                        "official_employees",
                        "contract_employees",
                        "estimated_total_employees",
                        "department_count",
                        "department_details",
                        "farming_area_ha",
                    ):
                        val = getattr(llm_parsed, field, None)
                        if val is not None and not raw_parsed.get(field):
                            raw_parsed[field] = val
            except Exception as exc:
                logger.debug("Live LLM raw intake fallback deterministic: %s", exc)

    ocr_hint = ocr_result or _run_optional_ocr(
        router,
        dkkd_image_bytes,
        dkkd_mime,
        filename=ocr_source_file or intake.ocr_source_file or "dkkd.jpg",
        bridge=eff_bridge,
    )

    raw_company = _nfc(
        san_company_name
        or ocr_hint.company_name
        or raw_parsed.get("company_name")
        or ""
    )
    missing_fields: list[str] = []
    follow_ups: list[str] = []

    if not raw_company:
        missing_fields.append("company_name")
        follow_ups.append(
            "Anh/chị gửi giúp em Tên đầy đủ Công ty / Hợp tác xã và bản scan Giấy Đăng ký Kinh doanh nhé."
        )
    company_name = raw_company or "Khách hàng Doanh nghiệp"

    raw_tax = _nfc(intake.tax_code or ocr_hint.tax_code or raw_parsed.get("tax_code") or "")
    tax_code = re.sub(r"[^0-9\-]", "", raw_tax)
    if not tax_code:
        missing_fields.append("tax_code")
        follow_ups.append(
            "Anh/chị bổ sung giúp em Mã số thuế hoặc bản chụp Giấy ĐKKD/GCN HTX để đưa vào hồ sơ báo giá."
        )

    hq_addr = _nfc(
        san_hq_addr
        or ocr_hint.headquarters_address
        or raw_parsed.get("headquarters_address")
        or ""
    )
    if not hq_addr:
        missing_fields.append("headquarters_address")
        follow_ups.append(
            "Anh/chị cho em xin Địa chỉ trụ sở chính và Địa chỉ xưởng sản xuất (nếu giống nhau ghi 'trùng')."
        )

    raw_factory = _nfc(san_factory_addr or raw_parsed.get("factory_address") or "")
    scope = _nfc(
        san_business_scope
        or ocr_hint.business_scope
        or raw_parsed.get("business_scope")
        or san_raw_msg
        or ""
    )
    if not scope:
        missing_fields.append("business_scope")
        follow_ups.append(
            "Anh/chị mô tả cụ thể giúp em lĩnh vực sản xuất/kinh doanh và các chủng loại sản phẩm chính."
        )

    sites, factory_address, fac_same = _build_audit_sites(intake, hq_addr, raw_factory)
    total_emp, emp_note, missing_emp = _resolve_headcount(intake, raw_parsed)
    if missing_emp:
        missing_fields.append("employees")
        follow_ups.append(
            "Nhà mình ước lượng giúp em tổng số nhân sự chính thức và nhân lực thuê ngoài/thời vụ hiện tại."
        )

    dept_raw = intake.department_count if intake.department_count is not None else raw_parsed.get("department_count")
    if dept_raw is None:
        missing_fields.append("department_count")
        follow_ups.append(
            "Nhà mình cho em biết số lượng phòng ban/địa điểm hiện có (ví dụ 2–3 phòng hay 5–7 phòng, có QA/QC/IT/HSE chưa)."
        )
    department_count = max(1, int(dept_raw or 3))
    department_details = _nfc(
        san_dept_details
        or raw_parsed.get("department_details")
        or f"Cơ cấu gồm {department_count} phòng ban / địa điểm vận hành"
    )

    farming_area_ha = (
        float(intake.farming_area_ha)
        if intake.farming_area_ha is not None
        else (float(raw_parsed["farming_area_ha"]) if raw_parsed.get("farming_area_ha") is not None else None)
    )
    agri_check_text = f"{scope} {' '.join(intake.requested_standards)}".lower()
    if farming_area_ha is None and any(
        k in agri_check_text
        for k in (
            "vietgap",
            "globalgap",
            "globalg.a.p",
            "11401",
            "11041",
            "hữu cơ",
            "organic",
            "vùng trồng",
            "vùng nuôi",
            "trồng trọt",
            "trang trại",
            "ao nuôi",
        )
    ):
        missing_fields.append("farming_area_ha")
        follow_ups.append(
            "Đối với VietGAP, Nông nghiệp Hữu cơ (TCVN 11401/11041) và GlobalG.A.P., anh/chị cho em xin tổng diện tích vùng trồng / vùng nuôi (tính theo Ha) để phân hạng quy mô chính xác (<= 10 ha, > 10–20 ha, > 20–50 ha, > 50 ha)."
        )

    entity_type = _infer_legal_entity(
        company_name,
        intake.legal_entity_type or ocr_hint.legal_entity_type,
    )

    audit_sites_summary = [
        _nfc(
            f"{idx}. {s.name or s.site_type}: {s.address} "
            f"({'Có giấy tờ pháp lý' if s.has_legal_proof else 'Cần bổ sung giấy tờ pháp lý'})"
        )
        for idx, s in enumerate(sites, start=1)
    ]

    unverified_sites = [s for s in sites if not s.has_legal_proof]
    factory_legal_proof_warning = ""
    if unverified_sites:
        names_unv = ", ".join(f"{s.name} ({s.address})" for s in unverified_sites)
        factory_legal_proof_warning = _nfc(
            f"Lưu ý hồ sơ pháp lý địa điểm đánh giá: Các địa điểm [{names_unv}] cần bổ sung giấy tờ pháp lý "
            "chứng minh thuộc doanh nghiệp (ĐKKD địa điểm/chi nhánh, Hợp đồng thuê xưởng hoặc GCN QSDĐ) trước khi ghi lên Giấy chứng nhận."
        )
        follow_ups.append(factory_legal_proof_warning)

    off_val = intake.official_employees if intake.official_employees is not None else raw_parsed.get("official_employees")
    con_val = intake.contract_employees if intake.contract_employees is not None else raw_parsed.get("contract_employees")

    return NormalizedCustomerProfile(
        company_name=company_name,
        tax_code=tax_code,
        legal_entity_type=entity_type,
        headquarters_address=hq_addr,
        hq_is_audit_site=intake.hq_is_audit_site,
        factory_address=factory_address,
        factory_same_as_hq=fac_same,
        factory_is_audit_site=intake.factory_is_audit_site,
        factory_has_legal_proof=intake.factory_has_legal_proof,
        factory_legal_proof_note=_nfc(san_factory_proof_note),
        audit_sites=sites,
        audit_sites_count=max(1, len(sites)),
        business_scope=scope,
        official_employees=int(off_val) if off_val is not None else None,
        contract_employees=int(con_val) if con_val is not None else None,
        total_employees=total_emp,
        employees_note=emp_note,
        department_count=department_count,
        department_details=department_details,
        farming_area_ha=farming_area_ha,
        awareness_cert_trainees=max(0, int(intake.awareness_cert_trainees or 0)),
        internal_audit_cert_trainees=max(0, int(intake.internal_audit_cert_trainees or 0)),
        requested_standards=[_nfc(s) for s in intake.requested_standards if _nfc(s)],
        include_iaf_mark=bool(intake.include_iaf_mark),
        include_layout_consulting=bool(intake.include_layout_consulting),
        layout_facility_count=max(1, int(intake.layout_facility_count or 1)),
        sales_rep=intake.sales_rep,
        missing_fields=missing_fields,
        follow_up_questions_for_sales=follow_ups,
        audit_sites_summary=audit_sites_summary,
        factory_legal_proof_warning=factory_legal_proof_warning,
        ocr_source_file=_nfc(ocr_source_file or intake.ocr_source_file or ""),
        ocop_product_count=max(0, int(intake.ocop_product_count or 0)),
        tccs_product_count=max(0, int(intake.tccs_product_count or 0)),
        conformity_product_groups=max(0, int(intake.conformity_product_groups or 0)),
    )


def run_classifier_agent(
    profile: NormalizedCustomerProfile,
    *,
    router: Any = None,
    bridge: SalesLLMBridge | None = None,
    external_rag_hits: list[dict[str, Any]] | None = None,
    catalog: SalesKnowledgeCatalog | None = None,
) -> IndustryAnalysis:
    """Classify Scale (`company_scales.yaml`) + 8 Industries (`industry_systems.yaml`) + Universal IT/HSE boosts + optional LLM refinement."""
    kb = catalog or get_sales_knowledge_catalog()
    analysis = classify_industry_group(
        profile,
        catalog=kb,
        external_rag_hits=external_rag_hits,
    )

    eff_bridge = _resolve_bridge(router=router, bridge=bridge)
    if eff_bridge.is_live_llm:
        try:
            rag_list = external_rag_hits or []
            rag_block = ""
            if rag_list:
                rag_block = (
                    "\n\n<external_rag_knowledge>\n"
                    + "\n".join(
                        f"- [{h.get('title', 'Tài liệu RAG')}]: {str(h.get('content', ''))[:600]}"
                        for h in rag_list[:5]
                    )
                    + "\n</external_rag_knowledge>"
                )
            sys_prompt = (
                kb.get_prompt("agent_02_classifier")
                + "\n\n"
                + kb.build_llm_knowledge_context()
                + rag_block
            )
            user_prompt = (
                "Hãy xem xét hồ sơ khách hàng và kết quả phân loại nền tảng từ Kho Tri Thức sau đây, "
                "bổ sung các nhận định tư vấn sắc bén và cá nhân hóa cao cho Sales:\n\n"
                f"Hồ sơ khách hàng: {profile.model_dump_json()}\n"
                f"Phân hạng nền tảng: {analysis.scale.model_dump_json()}\n"
                f"Ngành nghề khớp: {analysis.matched_industries}\n"
                f"Gói tiêu chuẩn gợi ý: {json.dumps(analysis.recommended_standards, ensure_ascii=False)}"
            )
            refinement = eff_bridge.generate_structured(
                user_prompt,
                response_schema=_LLMClassificationRefinement,
                system_instruction=sys_prompt,
                tier="sales_deep_reasoning",
            )
            if isinstance(refinement, _LLMClassificationRefinement):
                if refinement.extra_rationale:
                    analysis.scale.rationale_vi = _nfc(
                        f"{analysis.scale.rationale_vi} {refinement.extra_rationale}"
                    )
                if refinement.sales_advisory_notes:
                    refined_notes = [_nfc(n) for n in refinement.sales_advisory_notes if _nfc(n)]
                    if analysis.requires_product_testing and not any(
                        "thử nghiệm" in n.lower() for n in refined_notes
                    ):
                        refined_notes.append(
                            "CẢNH BÁO BẮT BUỘC: Ngành Thực phẩm/Nông sản bắt buộc thử nghiệm mẫu tại đơn vị độc lập thứ 3 (chưa gồm trong tiến độ & chi phí Phương pháp luận)."
                        )
                    analysis.notes_vi = refined_notes
        except Exception as exc:
            logger.debug("Live LLM classifier refinement fallback deterministic: %s", exc)

    return analysis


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


def _catalog_lookup(scope: str) -> list[ProductCodeItem]:
    low = scope.lower()
    matched: list[ProductCodeItem] = []
    seen_names: set[str] = set()

    for entry in HS_VSIC_IAF_CATALOG:
        if any(kw in low for kw in entry["keywords"]):
            pname = entry["product_name"]
            if pname in seen_names:
                continue
            seen_names.add(pname)
            matched.append(
                ProductCodeItem(
                    product_or_service=_nfc(pname),
                    product_name=_nfc(pname),
                    hs_code=_nfc(entry["hs_code"]),
                    hs_chapter_note=_nfc(entry["hs_chapter_note"]),
                    vsic_code=_nfc(entry["vsic_code"]),
                    iaf_ea_code=_nfc(entry["iaf_ea_code"]),
                    food_chain_category=_nfc(entry.get("food_chain_category", "")),
                    iso_applicability=_nfc(entry.get("iaf_ea_code", "")),
                    testing_or_conformity_note=_nfc(entry.get("regulatory_note", "")),
                    regulatory_note=_nfc(entry.get("regulatory_note", "")),
                    source="catalog",
                )
            )

    if not matched:
        matched.append(
            ProductCodeItem(
                product_or_service=_nfc(scope[:110]),
                product_name=_nfc(scope[:110]),
                hs_code="Cần đối chiếu chi tiết theo Biểu thuế XNK",
                hs_chapter_note="Phạm vi sản xuất / kinh doanh tổng hợp",
                vsic_code="4690 / 3290 — Thương mại tổng hợp / Sản xuất chế biến khác",
                iaf_ea_code="IAF 29 (Thương mại) / IAF 23 (Sản xuất khác)",
                food_chain_category="",
                iso_applicability="IAF 29 / 23",
                testing_or_conformity_note="Đối chiếu mã ngành trên Giấy ĐKKD và danh mục phạm vi công nhận IAF.",
                regulatory_note="Đối chiếu mã ngành trên Giấy ĐKKD và danh mục phạm vi công nhận IAF.",
                source="catalog",
            )
        )
    return matched[:6]


def _uniq(vals: list[str]) -> list[str]:
    out: list[str] = []
    for v in vals:
        clean = _nfc(v)
        if clean and clean not in out:
            out.append(clean)
    return out


def run_product_code_agent(
    db: DualDatabaseAdapter,
    business_scope: str,
    *,
    standards: list[str] | None = None,
    router: Any = None,
    bridge: SalesLLMBridge | None = None,
    rag_hits: list[dict[str, Any]] | None = None,
) -> ProductCodeScanResult:
    """Scan HS codes via 20-entry `HS_VSIC_IAF_CATALOG` + `sales_hs_catalog_fts` + RAG + optional live LLM."""
    clean_scope = _nfc(_sanitize_guardrail_text(business_scope))
    rag_list = rag_hits or []
    rag_refs = [str(h.get("title", "")) for h in rag_list[:4] if h.get("title")]

    if not clean_scope or clean_scope.startswith("[Chưa"):
        return ProductCodeScanResult(
            business_scope=clean_scope,
            items=[],
            rag_references=rag_refs,
            source="RULE_BASED_CATALOG",
            model_used="catalog-offline",
        )

    hs_matches: list[dict[str, Any]] = []
    try:
        hs_matches = search_hs_catalog(db, clean_scope, top_k=5)
    except Exception as exc:
        logger.debug("HS FTS5 lookup skipped: %s", exc)

    fts_hs_codes = _extract_hs_codes_from_hits(hs_matches, max_codes=6)

    eff_bridge = _resolve_bridge(router=router, bridge=bridge)
    if eff_bridge.is_live_llm:
        try:
            rag_block = ""
            if rag_list or hs_matches:
                snippets = [
                    f"- [{h.get('title', 'HS FTS5')}]: {str(h.get('content', ''))[:400]}"
                    for h in [*hs_matches[:3], *rag_list[:3]]
                ]
                rag_block = "\n<rag_documents_reference>\n" + "\n".join(snippets) + "\n</rag_documents_reference>"
            sys_prompt = (
                "Bạn là Chuyên gia phân loại mã HS Code (Hải quan Việt Nam / Biểu thuế XNK), "
                "Hệ thống ngành kinh tế Việt Nam VSIC (Quyết định 27/2018/QĐ-TTg), "
                "39 Mã lĩnh vực công nhận quốc tế IAF/EA Code (IAF ID 1), và phân nhóm chuỗi thực phẩm ISO 22003-1.\n"
                "Nhiệm vụ: tách chính xác từng dòng sản phẩm/dịch vụ, xác định `hs_code`, `hs_chapter_note`, `vsic_code`, "
                "`iaf_ea_code`, `food_chain_category`, `regulatory_note` bằng tiếng Việt chuẩn Unicode NFC."
                + rag_block
            )
            user_prompt = (
                f"Phạm vi chứng nhận / Sản phẩm khách hàng: {clean_scope}\n"
                f"Tiêu chuẩn dự kiến áp dụng: {', '.join(standards or []) or 'Chưa chỉ định'}"
            )
            llm_out = eff_bridge.generate_structured(
                user_prompt,
                response_schema=_LLMProductCodeOutput,
                system_instruction=sys_prompt,
                tier="sales_fast_extraction",
            )
            if isinstance(llm_out, _LLMProductCodeOutput) and llm_out.items:
                clean_items = [
                    ProductCodeItem(
                        product_or_service=_nfc(it.product_or_service or it.product_name),
                        product_name=_nfc(it.product_name or it.product_or_service),
                        hs_code=_nfc(it.hs_code),
                        hs_chapter_note=_nfc(it.hs_chapter_note),
                        vsic_code=_nfc(it.vsic_code),
                        iaf_ea_code=_nfc(it.iaf_ea_code),
                        food_chain_category=_nfc(it.food_chain_category),
                        iso_applicability=_nfc(it.iso_applicability or it.iaf_ea_code),
                        testing_or_conformity_note=_nfc(it.testing_or_conformity_note or it.regulatory_note),
                        regulatory_note=_nfc(it.regulatory_note or it.testing_or_conformity_note),
                        source=eff_bridge.provider,
                    )
                    for it in llm_out.items
                ]
                primary_hs = _uniq([*fts_hs_codes, *(it.hs_code for it in clean_items)])
                return ProductCodeScanResult(
                    business_scope=clean_scope,
                    items=clean_items,
                    primary_hs_codes=primary_hs[:6],
                    primary_vsic_codes=_uniq([it.vsic_code for it in clean_items]),
                    primary_iaf_ea_codes=_uniq([it.iaf_ea_code for it in clean_items]),
                    iso22003_categories=_uniq([it.food_chain_category for it in clean_items if it.food_chain_category]),
                    hs_matches=hs_matches[:5],
                    rag_references=rag_refs,
                    confidence_note_vi=f"Phân tích AI ({eff_bridge.provider}) kết hợp {len(hs_matches)} kết quả FTS5 HS Code.",
                    source=f"{eff_bridge.provider.upper()}_AI",
                    model_used=eff_bridge.last_model_used or eff_bridge.summary().get("fast_extraction", ""),
                )
        except Exception as exc:
            logger.debug("Live LLM product code scan fallback to catalog: %s", exc)

    items = _catalog_lookup(clean_scope)
    if fts_hs_codes:
        items[0].source = "fts5+catalog"
    primary_hs = _uniq([*fts_hs_codes, *(it.hs_code for it in items)])
    note = (
        f"Đã đối chiếu {len(hs_matches)} trích đoạn từ danh mục HS FTS5 cục bộ và từ điển 20 nhóm ngành VSIC/IAF."
        if hs_matches
        else "Chưa có dữ liệu HS FTS5 khớp trực tiếp; dùng từ điển 20 nhóm ngành HS/VSIC/IAF chuẩn."
    )
    return ProductCodeScanResult(
        business_scope=clean_scope,
        items=items,
        primary_hs_codes=primary_hs[:6],
        primary_vsic_codes=_uniq([it.vsic_code for it in items]),
        primary_iaf_ea_codes=_uniq([it.iaf_ea_code for it in items]),
        iso22003_categories=_uniq([it.food_chain_category for it in items if it.food_chain_category]),
        hs_matches=hs_matches[:5],
        rag_references=rag_refs,
        confidence_note_vi=note,
        notes=note,
        source="RULE_BASED_CATALOG",
        model_used="catalog-offline",
    )
