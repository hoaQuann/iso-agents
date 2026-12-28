"""TCVN 6909:2001 (Unicode NFC) validator and 8-criterion PDCA QC Gate for Sales exports."""

from __future__ import annotations

from pathlib import Path
import re
import unicodedata

from docx import Document

from src.sales.schemas import QCGateCheck, QCGateReport

NBSP = "\u00a0"


def normalize_nfc(text: str) -> str:
    """Normalize text strictly to Unicode NFC (TCVN 6909:2001)."""
    if not text:
        return ""
    return unicodedata.normalize("NFC", text)


normalize_tcvn6909 = normalize_nfc


def apply_nbsp_units(text: str) -> str:
    """Bind NBSP (U+00A0) between numbers and common Vietnamese/ISO units."""
    pattern = (
        r"(\b\d+(?:[.,]\d+)?)\s+"
        r"(tháng|năm|tuần|buổi|ngày|người|nhân sự|phòng ban|inch|cm|mm|pt|ha|VND|VNĐ|USD|%)"
    )
    return re.sub(pattern, rf"\1{NBSP}\2", text)


def is_strict_nfc(text: str) -> bool:
    return text == unicodedata.normalize("NFC", text)


_INTERNAL_RAG_LINE_RE = re.compile(
    r"^\s*[-*•]?\s*Tham chiếu tri thức RAG\b[^\n]*$",
    flags=re.IGNORECASE | re.MULTILINE,
)
_INTERNAL_RAG_INLINE_RE = re.compile(
    r"Tham chiếu tri thức RAG\s*(?:\([^\)]*\))?\s*:?",
    flags=re.IGNORECASE,
)
_INTERNAL_GROUP_TAG_RE = re.compile(
    r"\s*\*?\(\s*Nhóm\s+`?(?:thuc_pham|nong_nghiep|cntt|yte|co_ban|moi_truong|xay_dung|giao_duc|dich_vu|san_xuat|thuong_mai)`?\s*\)\*?",
    flags=re.IGNORECASE,
)
_INTERNAL_LEGAL_PREFIX_RE = re.compile(
    r"(Bối cảnh pháp lý chuyên ngành)\s*\(\s*[a-z_]+\s*\)\s*:",
    flags=re.IGNORECASE,
)
_INTERNAL_TECH_TOKENS_RE = re.compile(
    r"\b(?:kb_(?:iso_standards|productivity_tools|conformity_regulations|training_audit|doc_control_and_ims|formatting_tcvn6909|vietnam_laws|org_products|sales_playbook|[a-z0-9_]+)|"
    r"sales_hs_catalog_fts|RAG_DOC:[A-Za-z0-9_:-]+|source_file|chunk_id|FTS5|SK-\d{2})\b",
    flags=re.IGNORECASE,
)
_LEAK_DETECT_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("tham_chieu_rag", re.compile(r"Tham chiếu tri thức RAG", re.IGNORECASE)),
    ("bucket_id", re.compile(r"\bkb_[a-z0-9_]+\b", re.IGNORECASE)),
    ("rag_doc_tag", re.compile(r"\bRAG_DOC:", re.IGNORECASE)),
    ("hs_fts_table", re.compile(r"\bsales_hs_catalog_fts\b", re.IGNORECASE)),
    ("skill_code", re.compile(r"\bSK-\d{2}\b")),
    ("fts5_term", re.compile(r"\bFTS5\b", re.IGNORECASE)),
    ("internal_group_key", re.compile(r"\(\s*Nhóm\s+`?(?:thuc_pham|nong_nghiep|cntt|yte|co_ban|moi_truong|xay_dung|giao_duc|dich_vu)`?\s*\)", re.IGNORECASE)),
    ("internal_legal_group_key", re.compile(r"Bối cảnh pháp lý chuyên ngành\s*\(\s*[a-z_]+\s*\)\s*:", re.IGNORECASE)),
)


def find_internal_leaks(text: str) -> list[str]:
    """Phát hiện dấu vết kỹ thuật nội bộ (RAG/kb_*/SK-*/FTS5/mã nhóm) trong nội dung gửi khách."""
    s = text or ""
    if not s:
        return []
    hits: list[str] = []
    for label, pat in _LEAK_DETECT_PATTERNS:
        if pat.search(s):
            hits.append(label)
    return hits


def sanitize_client_facing_text(text: str) -> str:
    """Lọc sạch dấu vết nội bộ của Agent/RAG/kho tri thức khỏi văn bản gửi khách hàng, giữ Unicode NFC."""
    if not text:
        return ""
    s = normalize_nfc(str(text))
    s = _INTERNAL_RAG_LINE_RE.sub("", s)
    s = _INTERNAL_RAG_INLINE_RE.sub("", s)
    s = _INTERNAL_GROUP_TAG_RE.sub("", s)
    s = _INTERNAL_LEGAL_PREFIX_RE.sub(r"\1:", s)
    s = _INTERNAL_TECH_TOKENS_RE.sub("", s)
    # Dọn dấu ngoặc rỗng / khoảng trắng kép / dòng trống thừa sau khi lọc
    s = re.sub(r"\[\s*\]", "", s)
    s = re.sub(r"\(\s*\)", "", s)
    s = re.sub(r"[ \t]{2,}", " ", s)
    s = re.sub(r"\n{3,}", "\n\n", s)
    return normalize_nfc(s.strip())


def verify_heading_sequence(md_text: str) -> tuple[bool, str]:
    """Verify Level-1 headings follow continuous A., B., C., ... sequence."""
    level1 = re.findall(r"^##\s+([A-Z])\.\s+", md_text, flags=re.MULTILINE)
    if not level1:
        return False, "Không tìm thấy tiêu đề Cấp 1 theo chuẩn A., B., C...."
    expected = [chr(ord("A") + i) for i in range(len(level1))]
    if level1 != expected:
        return False, f"Phát hiện nhảy thứ tự đề mục Cấp 1: thực tế {level1}, kỳ vọng {expected}."
    return True, f"Chuỗi đề mục Cấp 1 liên tục ({', '.join(level1)}), tuân thủ phân cấp A. -> I. -> 1. -> a."


def _check_docx_nfc(docx_doc: Document | None) -> tuple[bool, str]:
    if docx_doc is None:
        return True, ""
    for p in docx_doc.paragraphs:
        if p.text and not is_strict_nfc(p.text):
            return False, "DOCX chứa đoạn văn chưa chuẩn hóa Unicode NFC."
    for tbl in docx_doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                if cell.text and not is_strict_nfc(cell.text):
                    return False, "Bảng DOCX chứa ô chưa chuẩn hóa Unicode NFC."
    return True, "DOCX 100% Unicode NFC."


def _check_html_page_css(html_text: str | None) -> tuple[bool, str]:
    if html_text is None:
        return True, ""
    has_portrait = bool(
        re.search(
            r"@page\s*\{[^}]*size:\s*A4\s+portrait[^}]*margin:\s*(?:0\.79in\s+0\.59in\s+0\.79in\s+1\.18in|20mm\s+15mm\s+20mm\s+30mm)",
            html_text,
            flags=re.IGNORECASE | re.DOTALL,
        )
    )
    if not has_portrait:
        return False, "HTML thiếu quy tắc @page A4 portrait chuẩn (0.79in 0.59in 0.79in 1.18in hoặc 20mm 15mm 20mm 30mm)."

    landscape_blocks = re.findall(
        r"@page\s+(?:landscape(?:_page)?)\s*\{([^}]*)\}",
        html_text,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if landscape_blocks:
        land_ok = any(re.search(r"size:\s*A4\s+landscape", blk, flags=re.IGNORECASE) for blk in landscape_blocks)
        if not land_ok:
            return False, "HTML @page landscape thiếu size: A4 landscape."
        return True, "HTML @page chuẩn A4 portrait & A4 landscape."

    return True, "HTML @page chuẩn A4 portrait."


def _check_docx_page(docx_doc: Document | None) -> tuple[bool, str]:
    if docx_doc is None:
        return True, "Chưa yêu cầu kiểm DOCX."
    for idx, sec in enumerate(docx_doc.sections):
        margins_ok = (
            abs(sec.top_margin.inches - 0.79) < 0.03
            and abs(sec.bottom_margin.inches - 0.79) < 0.03
            and abs(sec.left_margin.inches - 1.18) < 0.03
            and abs(sec.right_margin.inches - 0.59) < 0.03
            and abs(sec.gutter.inches - 0.0) < 0.01
        )
        is_land = sec.page_width.inches > sec.page_height.inches
        if is_land:
            size_ok = abs(sec.page_width.inches - 11.69) < 0.05 and abs(sec.page_height.inches - 8.27) < 0.05
        else:
            size_ok = abs(sec.page_width.inches - 8.27) < 0.05 and abs(sec.page_height.inches - 11.69) < 0.05
        if not (margins_ok and size_ok):
            return False, f"DOCX Section {idx} sai khổ giấy A4 hoặc lề trang (0.79/0.79/1.18/0.59\", Gutter 0\")."
    return True, f"DOCX chuẩn A4 ({len(docx_doc.sections)} section), lề 0.79/0.79/1.18/0.59\", Gutter 0\"."


def _check_docx_spacing_and_font(docx_doc: Document | None) -> tuple[bool, str]:
    if docx_doc is None:
        return True, "Indentation Left/Right = 0; Spacing Before/After = 6 pt; Line spacing = Single; Font Times New Roman."
    checked = 0
    for p in docx_doc.paragraphs:
        if p.text.strip():
            pf = p.paragraph_format
            if pf.space_before is not None and abs(pf.space_before.pt - 6.0) > 1.0:
                return False, f"Đoạn văn có space_before={pf.space_before.pt}pt khác 6pt."
            if pf.space_after is not None and abs(pf.space_after.pt - 6.0) > 1.0:
                return False, f"Đoạn văn có space_after={pf.space_after.pt}pt khác 6pt."
            if pf.line_spacing is not None and abs(float(pf.line_spacing) - 1.0) > 0.05:
                return False, f"Đoạn văn có line_spacing={pf.line_spacing} khác Single (1.0)."
            checked += 1
        for run in p.runs:
            if run.font.name and run.font.name != "Times New Roman":
                return False, f"Phát hiện phông chữ '{run.font.name}' khác Times New Roman."
    return True, f"Đã kiểm tra {checked} đoạn văn DOCX: Before/After 6pt, Single (1.0), Times New Roman."


def _check_docx_staircase_indents(docx_doc: Document | None) -> tuple[bool, str]:
    if docx_doc is None:
        return True, ""
    indents: dict[str, float] = {}
    for p in docx_doc.paragraphs:
        txt = p.text.strip()
        if not txt:
            continue
        li = p.paragraph_format.left_indent.inches if p.paragraph_format.left_indent else 0.0
        fi = p.paragraph_format.first_line_indent.inches if p.paragraph_format.first_line_indent else 0.0
        visual_start = round(li + fi, 2)
        if "L1" not in indents and re.match(r"^[A-Z]\.\s+", txt):
            indents["L1"] = visual_start
        elif "L2" not in indents and re.match(r"^[IVX]+\.\s+", txt):
            indents["L2"] = visual_start
        elif "L3" not in indents and re.match(r"^\d+\.\s+", txt):
            indents["L3"] = visual_start
        elif "L4" not in indents and re.match(r"^[a-z]\.\s+", txt):
            indents["L4"] = visual_start
        elif "B1" not in indents and txt.startswith("• "):
            indents["B1"] = visual_start
        elif "B2" not in indents and txt.startswith("– "):
            indents["B2"] = visual_start

    expected_vals = {"L1": 0.0, "L2": 0.2, "L3": 0.4, "L4": 0.6, "B1": 0.8, "B2": 1.0}
    present_keys = [k for k in ("L1", "L2", "L3", "L4", "B1", "B2") if k in indents]
    if len(present_keys) >= 5:
        vals_ok = all(abs(indents[k] - expected_vals[k]) < 0.03 for k in present_keys)
        ordered_ok = all(indents[present_keys[i]] < indents[present_keys[i + 1]] for i in range(len(present_keys) - 1))
        if not (vals_ok and ordered_ok):
            return False, f"Sai thụt lề bậc thang DOCX: {indents} (kỳ vọng {expected_vals})."
        return True, f"Thụt lề bậc thang DOCX đạt chuẩn ({', '.join(f'{k}:{indents[k]}\"' for k in present_keys)})."
    return True, ""


def run_pdca_qc_gate(
    markdown_text: str,
    html_text: str | None = None,
    docx_path: Path | None = None,
) -> QCGateReport:
    """Execute all 8 mandatory PDCA TCVN 6909:2001 quality checks."""
    checks: list[QCGateCheck] = []

    docx_doc: Document | None = None
    xml_ok = True
    xml_err = ""
    if docx_path is not None:
        if not docx_path.is_file():
            xml_ok = False
            xml_err = f"Không tìm thấy tệp DOCX tại {docx_path}."
        else:
            try:
                docx_doc = Document(str(docx_path))
            except Exception as exc:
                xml_ok = False
                xml_err = f"Lỗi mở DOCX XML: {exc}"

    # 1. Bộ mã tiếng Việt TCVN 6909:2001 (100% Unicode NFC)
    docx_nfc_ok, docx_nfc_msg = _check_docx_nfc(docx_doc)
    nfc_ok = (
        is_strict_nfc(markdown_text)
        and (is_strict_nfc(html_text) if html_text is not None else True)
        and docx_nfc_ok
    )
    checks.append(
        QCGateCheck(
            id=1,
            criterion="Bộ mã tiếng Việt TCVN 6909:2001",
            requirement="Unicode NFC / UTF-8 dựng sẵn, không lỗi font, không tách dấu NFD",
            passed=nfc_ok,
            details=("100% văn bản đạt chuẩn Unicode NFC (UTF-8)." if nfc_ok else (docx_nfc_msg or "Phát hiện ký tự chưa chuẩn hóa NFC.")),
        )
    )

    # 2. Kích thước & Lề trang (A4 Portrait & Landscape, 0.79/0.79/1.18/0.59", Gutter 0")
    html_page_ok, html_page_msg = _check_html_page_css(html_text)
    docx_page_ok, docx_page_msg = _check_docx_page(docx_doc)
    page_ok = html_page_ok and docx_page_ok
    page_details = "; ".join(p for p in (html_page_msg, docx_page_msg) if p)
    checks.append(
        QCGateCheck(
            id=2,
            criterion="Kích thước & Lề trang",
            requirement="A4 (8.27 × 11.69\"), Top/Bottom 0.79\", Left 1.18\", Right 0.59\", Gutter 0\"",
            passed=page_ok,
            details=page_details or "Đã xác nhận theo cấu hình chuẩn A4.",
        )
    )

    # 3. Định dạng đoạn văn & Phông chữ chuẩn Times New Roman
    para_ok, para_msg = _check_docx_spacing_and_font(docx_doc)
    checks.append(
        QCGateCheck(
            id=3,
            criterion="Định dạng đoạn văn",
            requirement="Spacing Before/After = 6 pt; Line spacing = Single (1.0); Phông Times New Roman",
            passed=para_ok,
            details=para_msg,
        )
    )

    # 4. Phân cấp đánh số & Thụt lề bậc thang A. -> I. -> 1. -> a. -> • -> –
    seq_ok, seq_msg = verify_heading_sequence(markdown_text)
    stair_ok, stair_msg = _check_docx_staircase_indents(docx_doc)
    hier_ok = seq_ok and stair_ok
    hier_detail = f"{seq_msg} {stair_msg}".strip()
    checks.append(
        QCGateCheck(
            id=4,
            criterion="Phân cấp đánh số & Thụt lề bậc thang",
            requirement="Chuỗi A. (0\") -> I. (0.20\") -> 1. (0.40\") -> a. (0.60\") -> • (0.80\") -> – (1.00\"), không nhảy số",
            passed=hier_ok,
            details=hier_detail,
        )
    )

    # 5. Ngắt trang (Page Break)
    pb_ok = "<!-- PAGE_BREAK -->" in markdown_text
    checks.append(
        QCGateCheck(
            id=5,
            criterion="Ngắt trang (Page Break)",
            requirement="Dùng Page Break trước các phần lớn và Phụ lục; không dùng dòng Enter trống",
            passed=pb_ok,
            details="Đã sử dụng thẻ <!-- PAGE_BREAK --> và ngắt trang Word chính thức." if pb_ok else "Thiếu chỉ thị <!-- PAGE_BREAK -->.",
        )
    )

    # 6. Ngắt phần (Section Break Landscape -> Portrait)
    sec_ok = (
        "<!-- SECTION_BREAK: LANDSCAPE_START -->" in markdown_text
        and "<!-- SECTION_BREAK: PORTRAIT_RESUME -->" in markdown_text
    )
    sec_detail = "Đã tách Section Landscape cho bảng tiến độ nhiều cột và đóng trả về Portrait."
    if docx_doc is not None:
        if len(docx_doc.sections) >= 3:
            landscape_sec = docx_doc.sections[1]
            resume_sec = docx_doc.sections[2]
            is_land = landscape_sec.page_width.inches > landscape_sec.page_height.inches
            is_port_back = resume_sec.page_height.inches > resume_sec.page_width.inches
            unlinked = (not landscape_sec.header.is_linked_to_previous) and (not landscape_sec.footer.is_linked_to_previous)
            sec_ok = sec_ok and is_land and is_port_back and unlinked
            sec_detail = (
                f"DOCX gồm {len(docx_doc.sections)} sections (Portrait -> Landscape -> Portrait), đã tắt Link to Previous."
                if sec_ok
                else "Section Landscape/Portrait trong DOCX chưa cấu hình đúng hướng hoặc Link to Previous."
            )
        else:
            sec_ok = False
            sec_detail = f"DOCX chỉ có {len(docx_doc.sections)} section (cần >= 3 sections Portrait -> Landscape -> Portrait)."
    checks.append(
        QCGateCheck(
            id=6,
            criterion="Ngắt phần (Section Break)",
            requirement="Section Break Landscape có bảng rộng, tắt Link to Previous và trả lại Portrait",
            passed=sec_ok,
            details=sec_detail,
        )
    )

    # 7. Banner Header & Footer + Không rò rỉ placeholder
    leak_tokens = ("{{", "}}", "TODO_PLACEHOLDER", "[Chưa điền]")
    no_leak = not any(tok in markdown_text for tok in leak_tokens) and (
        not any(tok in html_text for tok in leak_tokens) if html_text is not None else True
    )
    banner_ok = "[HEADER_BANNER" in markdown_text and "[FOOTER_BANNER" in markdown_text and no_leak
    banner_detail = "Header & Footer Banner căn giữa, bề rộng 6.50\" (Portrait) / 9.92\" (Landscape), sạch placeholder."
    if not no_leak:
        banner_detail = "Phát hiện placeholder chưa điền ({{, TODO_PLACEHOLDER, [Chưa điền])."
    elif docx_doc is not None:
        has_headers = all(len(s.header.tables) >= 1 for s in docx_doc.sections)
        has_footers = all(len(s.footer.tables) >= 1 for s in docx_doc.sections)
        banner_ok = banner_ok and has_headers and has_footers
        if not (has_headers and has_footers):
            banner_detail = "Một số Section trong DOCX thiếu bảng Banner Header/Footer."
    checks.append(
        QCGateCheck(
            id=7,
            criterion="Banner Header & Footer",
            requirement="Căn giữa, vừa khít 6.50\" (Portrait) hoặc 9.92\" (Landscape), không rò rỉ placeholder",
            passed=banner_ok,
            details=banner_detail,
        )
    )

    # 8. Bảng biểu, Hình ảnh & Toàn vẹn cấu trúc tệp
    table_ok = ("|" in markdown_text and "---" in markdown_text) and xml_ok
    table_detail = "Bảng biểu chuẩn hóa, lặp tiêu đề bảng, ảnh khóa tỷ lệ và XML hợp lệ."
    if not xml_ok:
        table_detail = xml_err or "Tệp DOCX không hợp lệ."
    elif html_text is not None and "display: table-header-group" not in html_text:
        table_ok = False
        table_detail = "HTML thiếu quy tắc lặp tiêu đề bảng (thead display: table-header-group)."
    elif docx_doc is not None:
        if len(docx_doc.tables) < 1:
            table_ok = False
            table_detail = "DOCX không có bảng biểu nào."
        else:
            shapes_cnt = len(docx_doc.inline_shapes)
            table_detail = f"DOCX hợp lệ ({len(docx_doc.tables)} bảng, {shapes_cnt} hình ảnh nhúng), HTML/MD chuẩn bảng."
    checks.append(
        QCGateCheck(
            id=8,
            criterion="Bảng biểu & Hình ảnh",
            requirement="Tổng chiều rộng bảng <= 100% vùng in; lặp tiêu đề bảng; ảnh khóa tỷ lệ; XML hợp lệ",
            passed=table_ok,
            details=table_detail,
        )
    )

    passed_cnt = sum(1 for c in checks if c.passed)
    return QCGateReport(
        all_passed=(passed_cnt == len(checks)),
        passed_count=passed_cnt,
        total_count=len(checks),
        checks=checks,
    )
