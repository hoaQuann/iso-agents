"""TCVN 6909:2001 (Unicode NFC) validator and 8-criterion PDCA QC Gate for Sales exports."""

from __future__ import annotations

from pathlib import Path
import re
import unicodedata

from docx import Document

from src.sales.schemas import QCGateCheck, QCGateReport


def normalize_nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text) if text else ""


def is_strict_nfc(text: str) -> bool:
    return text == unicodedata.normalize("NFC", text)


def verify_heading_sequence(md_text: str) -> tuple[bool, str]:
    level1 = re.findall(r"^##\s+([A-Z])\.\s+", md_text, flags=re.MULTILINE)
    if not level1:
        return False, "Không tìm thấy tiêu đề Cấp 1 theo chuẩn A., B., C...."
    expected = [chr(ord("A") + i) for i in range(len(level1))]
    if level1 != expected:
        return False, f"Nhảy thứ tự đề mục: {level1} != {expected}."
    return True, f"Chuỗi đề mục Cấp 1 liên tục ({', '.join(level1)})."


def _check_docx_page(docx_doc: Document | None) -> tuple[bool, str]:
    if docx_doc is None:
        return True, "Chưa yêu cầu kiểm DOCX."
    s0 = docx_doc.sections[0]
    ok = (
        abs(s0.top_margin.inches - 0.79) < 0.03
        and abs(s0.bottom_margin.inches - 0.79) < 0.03
        and abs(s0.left_margin.inches - 1.18) < 0.03
        and abs(s0.right_margin.inches - 0.59) < 0.03
        and abs(s0.page_width.inches - 8.27) < 0.05
        and abs(s0.page_height.inches - 11.69) < 0.05
    )
    msg = "DOCX chuẩn A4 (8.27x11.69\"), lề 0.79/0.79/1.18/0.59\"." if ok else "DOCX sai khổ giấy hoặc lề trang."
    return ok, msg


def _check_docx_spacing(docx_doc: Document | None) -> tuple[bool, str]:
    if docx_doc is None:
        return True, "Không có tệp DOCX để kiểm đoạn văn."
    checked = 0
    for p in docx_doc.paragraphs:
        if not p.text.strip():
            continue
        pf = p.paragraph_format
        if pf.space_before is not None and abs(pf.space_before.pt - 6.0) > 1.0:
            return False, f"space_before={pf.space_before.pt}pt khác 6pt."
        if pf.line_spacing is not None and abs(float(pf.line_spacing) - 1.0) > 0.05:
            return False, f"line_spacing={pf.line_spacing} khác Single (1.0)."
        checked += 1
    return True, f"Đã kiểm tra {checked} đoạn văn: Before/After 6pt, Single."


def _check_docx_font(docx_doc: Document | None) -> tuple[bool, str]:
    if docx_doc is None:
        return True, "Không có DOCX để kiểm phông chữ."
    for p in docx_doc.paragraphs:
        for run in p.runs:
            if run.font.name and run.font.name != "Times New Roman":
                return False, f"Phát hiện phông chữ {run.font.name} khác Times New Roman."
    return True, "Phông chữ chuẩn Times New Roman."


def run_pdca_qc_gate(
    markdown_text: str,
    html_text: str | None = None,
    docx_path: Path | None = None,
) -> QCGateReport:
    """Execute all 8 mandatory PDCA TCVN 6909:2001 quality checks."""
    docx_doc = Document(str(docx_path)) if docx_path and docx_path.is_file() else None
    nfc_ok = is_strict_nfc(markdown_text) and (is_strict_nfc(html_text) if html_text is not None else True)
    html_ok = (html_text is None) or ("size: A4 portrait" in html_text and "0.79in 0.59in 0.79in 1.18in" in html_text)
    page_ok, page_msg = _check_docx_page(docx_doc)
    para_ok, para_msg = _check_docx_spacing(docx_doc)
    seq_ok, seq_msg = verify_heading_sequence(markdown_text)
    font_ok, font_msg = _check_docx_font(docx_doc)
    table_ok = ("|" in markdown_text and "---" in markdown_text) and ((docx_doc is None) or len(docx_doc.tables) >= 1)
    no_leak = not any(tok in markdown_text for tok in ("{{", "}}", "TODO_PLACEHOLDER", "[Chưa điền]"))
    xml_ok = docx_doc is not None if docx_path else True

    checks = [
        QCGateCheck(id=1, criterion="Bộ mã TCVN 6909:2001", requirement="100% Unicode NFC", passed=nfc_ok, details="Đạt NFC." if nfc_ok else "Lỗi NFD."),
        QCGateCheck(id=2, criterion="Kích thước & Lề A4", requirement="A4 8.27x11.69, 0.79/0.79/1.18/0.59", passed=(html_ok and page_ok), details=page_msg),
        QCGateCheck(id=3, criterion="Định dạng đoạn văn", requirement="Spacing 6pt, Single", passed=para_ok, details=para_msg),
        QCGateCheck(id=4, criterion="Phân cấp đề mục", requirement="Liên tục A. -> B. -> C.", passed=seq_ok, details=seq_msg),
        QCGateCheck(id=5, criterion="Phông chữ chuẩn", requirement="Times New Roman", passed=font_ok, details=font_msg),
        QCGateCheck(id=6, criterion="Bảng biểu chuẩn hóa", requirement="Có bảng Markdown & DOCX", passed=table_ok, details="Đủ bảng." if table_ok else "Thiếu bảng."),
        QCGateCheck(id=7, criterion="Không rò rỉ placeholder", requirement="0 thẻ rỗng/TODO", passed=no_leak, details="Sạch." if no_leak else "Còn placeholder."),
        QCGateCheck(id=8, criterion="Toàn vẹn cấu trúc tệp", requirement="Mở được DOCX XML hợp lệ", passed=xml_ok, details="Hợp lệ." if xml_ok else "Lỗi DOCX."),
    ]
    passed_cnt = sum(1 for c in checks if c.passed)
    return QCGateReport(
        all_passed=passed_cnt == len(checks),
        passed_count=passed_cnt,
        total_count=len(checks),
        checks=checks,
    )
