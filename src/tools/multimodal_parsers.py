"""Công cụ Đa phương thức (Multimodal): Scan PDF sơ đồ cơ cấu tổ chức -> OrgTree JSON, Ảnh Lưu đồ SX -> ProcessFlow, Excel Học viên."""

from __future__ import annotations

import csv
import logging
import re
from pathlib import Path
from typing import Any

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.state import OrgNode, OrgTree, ProcessStep, ProductionFlow, TraineeItem
from src.formatting.tcvn6909_validator import normalize_tcvn6909

logger = logging.getLogger("iso_agent.multimodal_parsers")


def parse_org_chart_pdf(pdf_path: str | Path, router: GeminiRouter | None = None) -> OrgTree:
    """Scan file PDF danh sách phòng ban / sơ đồ tổ chức thành biểu đồ cây nhánh có cấp (OrgTree)."""
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"Không tìm thấy file PDF cơ cấu tổ chức: {path}")

    llm = router or get_gemini_router()

    from pypdf import PdfReader

    extracted_lines: list[str] = []
    try:
        reader = PdfReader(str(path))
        for page in reader.pages:
            txt = normalize_tcvn6909(page.extract_text() or "")
            if txt.strip():
                extracted_lines.extend(txt.splitlines())
    except Exception as exc:
        logger.debug("Không trích được text PDF cơ cấu tổ chức '%s' bằng pypdf: %s", path.name, exc)

    # Gemini hỗ trợ đọc trực tiếp file PDF gốc (application/pdf) không cần convert ảnh bằng PyMuPDF
    pdf_attachments: list[tuple[bytes, str]] = [(path.read_bytes(), "application/pdf")]

    # Agent 9 (SK-14): nếu PDF sơ đồ tổ chức là bản scan ảnh và có GEMINI_API_KEY -> tự chuyển nóng sang Gemini Vision!
    from src.agents.llm_modality_router_agent import detect_file_modality_and_route_llm, get_router_for_decision

    decision = detect_file_modality_and_route_llm(path, default_provider=llm.provider)
    active_llm = get_router_for_decision(decision, fallback_router=llm)

    # Ưu tiên gọi Vision/PDF Structured Output (tự fallback khi chạy offline/dry-run)
    if not active_llm.is_dry_run:
        prompt = (
            "Hãy đọc hình ảnh/PDF sơ đồ cơ cấu tổ chức hoặc danh sách phòng ban này và xây dựng "
            "biểu đồ cây phân cấp (OrgTree JSON) chính xác 100% tiếng Việt TCVN 6909:2001.\n"
            "Quy tắc cấp bậc:\n"
            "- level 0: Ban Giám đốc / Tổng Giám đốc / Lãnh đạo cao nhất (parent_id = null).\n"
            "- level 1: Các Phòng / Khối chức năng / Ban ISO / Nhà máy trực thuộc Ban Giám đốc.\n"
            "- level 2 trở lên: Các Tổ / Bộ phận / Phân xưởng trực thuộc từng Phòng/Khối.\n"
            f"Văn bản trích xuất sơ bộ từ PDF:\n{chr(10).join(extracted_lines[:120])}"
        )
        try:
            parsed = active_llm.generate_structured(
                prompt,
                OrgTree,
                tier="gemini_vision",
                attachments=pdf_attachments,
            )
            if parsed is not None and parsed.nodes:
                parsed.source_file = path.name
                return parsed
        except Exception as exc:
            logger.debug("Phân tích sơ đồ tổ chức '%s' bằng LLM lỗi, dùng parser heuristic: %s", path.name, exc)

    # Bộ phân tích cây tất định (Fallback khi chạy offline / PDF dạng văn bản phân cấp)
    return _parse_org_tree_from_text_lines(extracted_lines, source_file=path.name)


def _parse_org_tree_from_text_lines(lines: list[str], source_file: str | None = None) -> OrgTree:
    """Dựng OrgTree nhiều cấp từ văn bản trích xuất của PDF (nhận diện thụt lề, ký hiệu 1./1.1, mũi tên hoặc gạch đầu dòng)."""
    nodes: list[OrgNode] = []
    root_id = "node_0"
    last_node_at_level: dict[int, str] = {}

    cleaned_lines = [normalize_tcvn6909(ln).rstrip() for ln in lines if ln.strip()]
    if not cleaned_lines:
        return OrgTree(
            root_title="Ban Giám đốc",
            nodes=[OrgNode(id=root_id, name="Ban Giám đốc", level=0, parent_id=None, iso_role="Lãnh đạo cao nhất")],
            source_file=source_file,
        )

    idx_counter = 0
    for raw_line in cleaned_lines:
        # Bỏ qua dòng tiêu đề chung kiểu "SƠ ĐỒ CƠ CẤU TỔ CHỨC"
        upper_strip = raw_line.strip().upper()
        if any(skip in upper_strip for skip in ("SƠ ĐỒ TỔ CHỨC", "SƠ ĐỒ CƠ CẤU", "DANH SÁCH PHÒNG BAN", "CƠ CẤU TỔ CHỨC")):
            continue

        # Xác định cấp bậc dựa theo ký hiệu số phân cấp hoặc khoảng trắng đầu dòng
        leading_spaces = len(raw_line) - len(raw_line.lstrip(" \t"))
        stripped = raw_line.strip()

        if re.match(r"^(BAN\s+GIÁM\s+ĐỐC|TỔNG\s+GIÁM\s+ĐỐC|GIÁM\s+ĐỐC|HỘI\s+ĐỒNG)", upper_strip):
            level = 0
        elif re.match(r"^\d+\.\d+\.\d+", stripped):
            level = 3
        elif re.match(r"^\d+\.\d+", stripped) or stripped.startswith(("-", "•", "└", "├", "—")) or leading_spaces >= 4:
            level = 2
        elif re.match(r"^(\d+\.|[IVX]+\.|[A-Z]\.)", stripped) or any(
            kw in upper_strip for kw in ("PHÒNG ", "KHỐI ", "BAN ", "XƯỞNG ", "PHÂN XƯỞNG ", "TRUNG TÂM ")
        ):
            level = 1 if leading_spaces < 4 else 2
        else:
            level = 1 if nodes else 0

        # Làm sạch tên nút & trích số nhân sự nếu có dạng "(12 người)" hoặc "(12 NS)"
        hc_match = re.search(r"\((\d+)\s*(?:người|ns|nhân sự)\)", stripped, flags=re.IGNORECASE)
        headcount = int(hc_match.group(1)) if hc_match else None
        name_clean = re.sub(r"\(\d+\s*(?:người|ns|nhân sự)\)", "", stripped, flags=re.IGNORECASE)
        name_clean = re.sub(r"^[│├└─\-\•\*\s]+", "", name_clean)
        name_clean = re.sub(r"^(?:\d+(?:\.\d+)*\.?|[IVX]+\.|[A-Z]\.)\s*", "", name_clean).strip()
        if len(name_clean) < 2:
            continue

        if level > 0 and 0 not in last_node_at_level:
            nodes.append(OrgNode(id="node_root", name="Ban Giám đốc", level=0, parent_id=None, iso_role="Lãnh đạo cao nhất"))
            last_node_at_level[0] = "node_root"

        idx_counter += 1
        node_id = f"node_{idx_counter}"
        parent_id: str | None = None
        if level > 0:
            for p_lvl in range(level - 1, -1, -1):
                if p_lvl in last_node_at_level:
                    parent_id = last_node_at_level[p_lvl]
                    break

        iso_role = ""
        if level == 0:
            iso_role = "Lãnh đạo cao nhất"
        elif "ISO" in name_clean.upper() or "CHẤT LƯỢNG" in name_clean.upper() or "QA" in name_clean.upper():
            iso_role = "Thường trực Ban ISO / Kiểm soát chất lượng"

        nodes.append(
            OrgNode(
                id=node_id,
                name=name_clean,
                level=level,
                parent_id=parent_id,
                iso_role=iso_role,
                headcount=headcount,
            )
        )
        last_node_at_level[level] = node_id

    if not nodes:
        nodes.append(OrgNode(id="node_root", name="Ban Giám đốc", level=0, parent_id=None, iso_role="Lãnh đạo cao nhất"))

    root_title = next((n.name for n in nodes if n.level == 0), "Ban Giám đốc")
    return OrgTree(root_title=root_title, nodes=nodes, source_file=source_file)


def extract_production_flowchart(image_path: str | Path, router: GeminiRouter | None = None) -> ProductionFlow:
    """Scan hình ảnh Lưu đồ sản xuất bằng Gemini Vision thành chuỗi công đoạn + điểm kiểm soát."""
    path = Path(image_path)
    if not path.exists():
        raise FileNotFoundError(f"Không tìm thấy hình ảnh lưu đồ sản xuất: {path}")

    llm = router or get_gemini_router()
    suffix = path.suffix.lower()
    mime = "image/png" if suffix == ".png" else ("application/pdf" if suffix == ".pdf" else "image/jpeg")

    from src.agents.llm_modality_router_agent import detect_file_modality_and_route_llm, get_router_for_decision

    decision = detect_file_modality_and_route_llm(path, default_provider=llm.provider)
    active_llm = get_router_for_decision(decision, fallback_router=llm)

    if not active_llm.is_dry_run:
        prompt = (
            "Hãy đọc hình ảnh Lưu đồ sản xuất này và trích xuất toàn bộ các công đoạn theo đúng thứ tự "
            "thành đối tượng JSON ProductionFlow chuẩn tiếng Việt TCVN 6909:2001.\n"
            "Với mỗi công đoạn, nêu rõ: step_no, name, responsible_department (nếu có), inputs, outputs, "
            "và các điểm kiểm soát chất lượng / an toàn / môi trường (control_points)."
        )
        try:
            parsed = active_llm.generate_structured(
                prompt,
                ProductionFlow,
                tier="gemini_vision",
                attachments=[(path.read_bytes(), mime)],
            )
            if parsed is not None and parsed.steps:
                parsed.source_image_path = str(path)
                return parsed
        except Exception as exc:
            logger.debug("Phân tích ảnh lưu đồ '%s' bằng LLM Vision lỗi, dùng fallback mặc định: %s", path.name, exc)

    # Fallback khi chạy offline (giữ tham chiếu ảnh gốc để chèn vào Sổ tay/Quy trình)
    return ProductionFlow(
        title="Lưu đồ quy trình sản xuất (đã tiếp nhận ảnh gốc)",
        source_image_path=str(path),
        summary=f"Đã tiếp nhận tệp hình ảnh lưu đồ sản xuất '{path.name}'. Khi cấu hình GEMINI_API_KEY, Gemini Vision sẽ tự động bóc tách chi tiết từng công đoạn và điểm kiểm soát.",
        steps=[
            ProcessStep(
                step_no=1,
                name="Tiếp nhận & Kiểm tra nguyên vật liệu đầu vào (IQC)",
                responsible_department="Kho / QC",
                inputs=["Nguyên vật liệu, chứng từ COA/CQ"],
                outputs=["Nguyên vật liệu đạt yêu cầu nhập kho"],
                control_points=["Kiểm tra ngoại quan, quy cách, hồ sơ nhà cung cấp"],
            ),
            ProcessStep(
                step_no=2,
                name="Sản xuất / Gia công chính theo lưu đồ công nghệ",
                responsible_department="Phân xưởng Sản xuất",
                inputs=["Nguyên vật liệu đạt chuẩn, Lệnh sản xuất"],
                outputs=["Bán thành phẩm"],
                control_points=["Kiểm tra trong quá trình (IPQC), thông số thiết bị"],
            ),
            ProcessStep(
                step_no=3,
                name="Kiểm tra thành phẩm (FQC), Đóng gói & Nhập kho",
                responsible_department="QC / Kho thành phẩm",
                inputs=["Bán thành phẩm hoàn thiện"],
                outputs=["Thành phẩm đạt chuẩn, Phiếu kiểm tra xuất xưởng"],
                control_points=["Kiểm tra chỉ tiêu kỹ thuật, tem nhãn, truy xuất lô"],
            ),
        ],
    )


def parse_trainees_file(file_path: str | Path) -> list[TraineeItem]:
    """Đọc danh sách học viên từ Excel (.xlsx) hoặc CSV (.csv) thành danh sách TraineeItem."""
    path = Path(file_path)
    if not path.exists():
        return []

    rows_data: list[list[str]] = []
    if path.suffix.lower() == ".csv":
        with path.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.reader(fh)
            for row in reader:
                rows_data.append([normalize_tcvn6909(str(c).strip()) for c in row])
    elif path.suffix.lower() == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(str(path), data_only=True)
        ws = wb.active
        for row in ws.iter_rows(values_only=True):
            rows_data.append([normalize_tcvn6909(str(c).strip()) if c is not None else "" for c in row])

    trainees: list[TraineeItem] = []
    for idx, cols in enumerate(rows_data):
        if not any(cols):
            continue
        first_joined = " ".join(cols).lower()
        if idx == 0 and any(h in first_joined for h in ("họ tên", "họ và tên", "full_name", "chức vụ")):
            continue
        # Hỗ trợ định dạng [STT, Họ tên, Chức vụ, Phòng ban, Ghi chú] hoặc [Họ tên, Chức vụ, Phòng ban]
        if cols[0].isdigit() and len(cols) >= 2:
            full_name = cols[1]
            position = cols[2] if len(cols) > 2 else ""
            department = cols[3] if len(cols) > 3 else ""
            note = cols[4] if len(cols) > 4 else ""
        else:
            full_name = cols[0]
            position = cols[1] if len(cols) > 1 else ""
            department = cols[2] if len(cols) > 2 else ""
            note = cols[3] if len(cols) > 3 else ""
        if full_name:
            trainees.append(TraineeItem(full_name=full_name, position=position, department=department, note=note))
    return trainees
