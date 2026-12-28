"""Bộ chuyển đổi tài liệu đa định dạng (DOCX, DOC, XLSX, XLS, PDF chữ & PDF scan ảnh, MD, TXT) sang Markdown có cấu trúc chuẩn TCVN 6909:2001."""

from __future__ import annotations

import html as html_lib
import logging
import re
import shutil
import struct
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.formatting.tcvn6909_validator import normalize_tcvn6909

logger = logging.getLogger("iso_agent.markdown_converter")


@dataclass
class MarkdownConversionResult:
    markdown_body: str
    converter_engine: str
    page_or_section_count: int
    used_gemini_ocr: bool = False
    modality_tag: str = ""
    routed_llm_provider: str = ""
    auto_switched_provider: bool = False
    routing_reason: str = ""
    ocr_is_complete: bool = True
    ocr_missing_pages: list[str] = field(default_factory=list)
    ocr_report: dict[str, Any] = field(default_factory=dict)


def _escape_md_cell(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", normalize_tcvn6909(text)).strip()
    return cleaned.replace("|", "\\|")


def _rows_to_markdown_table(rows: list[list[str]]) -> str:
    """Chuyển ma trận hàng/cột thành bảng GitHub-Flavored Markdown sạch."""
    non_empty = [r for r in rows if any(c.strip() for c in r)]
    if not non_empty:
        return ""
    col_count = max(len(r) for r in non_empty)
    padded = [r + [""] * (col_count - len(r)) for r in non_empty]
    header = [_escape_md_cell(c) or f"Cột {i + 1}" for i, c in enumerate(padded[0])]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * col_count) + " |",
    ]
    for row in padded[1:]:
        lines.append("| " + " | ".join(_escape_md_cell(c) for c in row) + " |")
    return "\n".join(lines)


def _convert_docx_to_markdown(file_path: Path) -> MarkdownConversionResult:
    """Chuyển file Word (.docx) sang Markdown bảo toàn thứ tự đoạn văn, cấp tiêu đề và bảng biểu."""
    from docx import Document
    from docx.document import Document as DocxDocument
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc: DocxDocument = Document(str(file_path))
    blocks: list[str] = []
    block_count = 0

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            text = normalize_tcvn6909(p.text).strip()
            if not text:
                continue
            block_count += 1
            style_name = (p.style.name if p.style else "").lower()
            if "heading 1" in style_name or "title" in style_name:
                blocks.append(f"# {text}")
            elif "heading 2" in style_name:
                blocks.append(f"## {text}")
            elif "heading 3" in style_name:
                blocks.append(f"### {text}")
            elif "heading 4" in style_name:
                blocks.append(f"#### {text}")
            elif "list" in style_name or text.startswith(("-", "•", "*")):
                cleaned_bullet = re.sub(r"^[•\-\*]\s*", "", text)
                blocks.append(f"- {cleaned_bullet}")
            else:
                blocks.append(_promote_iso_or_law_heading(text))
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            rows = [[cell.text for cell in row.cells] for row in tbl.rows]
            md_tbl = _rows_to_markdown_table(rows)
            if md_tbl:
                block_count += 1
                blocks.append(md_tbl)

    return MarkdownConversionResult(
        markdown_body="\n\n".join(blocks).strip(),
        converter_engine="python_docx_structured_md",
        page_or_section_count=max(1, block_count),
    )


def _convert_xlsx_to_markdown(file_path: Path) -> MarkdownConversionResult:
    """Chuyển từng Sheet Excel (.xlsx) thành tiêu đề ## Sheet + Markdown Table."""
    import openpyxl

    wb = openpyxl.load_workbook(str(file_path), data_only=True)
    sections: list[str] = []
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        rows: list[list[str]] = []
        for raw_row in ws.iter_rows(values_only=True):
            str_row = [normalize_tcvn6909(str(v)).strip() if v is not None else "" for v in raw_row]
            if any(str_row):
                rows.append(str_row)
        if rows:
            sections.append(f"## Sheet: {normalize_tcvn6909(sheet_name)}\n\n{_rows_to_markdown_table(rows)}")

    return MarkdownConversionResult(
        markdown_body="\n\n".join(sections).strip(),
        converter_engine="openpyxl_structured_md",
        page_or_section_count=len(wb.sheetnames),
    )


def _format_xlrd_cell(val: Any, ctype: int, datemode: int) -> str:
    import xlrd

    if val is None or ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return ""
    if ctype == xlrd.XL_CELL_DATE:
        try:
            dt = xlrd.xldate_as_datetime(float(val), datemode)
            return dt.strftime("%Y-%m-%d %H:%M:%S") if (dt.hour or dt.minute or dt.second) else dt.strftime("%Y-%m-%d")
        except Exception:
            return str(val)
    if ctype == xlrd.XL_CELL_NUMBER:
        fval = float(val)
        return str(int(fval)) if fval.is_integer() else str(val)
    if ctype == xlrd.XL_CELL_BOOLEAN:
        return "TRUE" if val else "FALSE"
    return normalize_tcvn6909(str(val)).strip()


def _convert_xls_biff_with_xlrd(file_path: Path) -> MarkdownConversionResult:
    import xlrd

    book = xlrd.open_workbook(str(file_path), on_demand=True)
    sections: list[str] = []
    sheet_count = book.nsheets
    try:
        for idx in range(sheet_count):
            sh = book.sheet_by_index(idx)
            rows: list[list[str]] = []
            for r_idx in range(sh.nrows):
                str_row = [
                    _format_xlrd_cell(sh.cell_value(r_idx, c_idx), sh.cell_type(r_idx, c_idx), book.datemode)
                    for c_idx in range(sh.ncols)
                ]
                if any(str_row):
                    rows.append(str_row)
            if rows:
                sections.append(f"## Sheet: {normalize_tcvn6909(sh.name)}\n\n{_rows_to_markdown_table(rows)}")
    finally:
        book.release_resources()
    return MarkdownConversionResult(
        markdown_body="\n\n".join(sections).strip(),
        converter_engine="xlrd_structured_md",
        page_or_section_count=max(1, sheet_count),
    )


def _decode_bytes_best_effort(raw_bytes: bytes) -> str:
    for enc in ("utf-8-sig", "utf-16", "cp1258", "cp1252", "latin-1"):
        try:
            return raw_bytes.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw_bytes.decode("utf-8", errors="replace")


def _extract_html_tables_or_text(raw_html: str) -> str:
    cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.IGNORECASE | re.DOTALL)
    tables_md: list[str] = []
    for tbl_html in re.findall(r"<table[^>]*>(.*?)</table>", cleaned, flags=re.IGNORECASE | re.DOTALL):
        rows: list[list[str]] = []
        for tr_html in re.findall(r"<tr[^>]*>(.*?)</tr>", tbl_html, flags=re.IGNORECASE | re.DOTALL):
            cells = [
                normalize_tcvn6909(html_lib.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
                for c in re.findall(r"<t[hd][^>]*>(.*?)</t[hd]>", tr_html, flags=re.IGNORECASE | re.DOTALL)
            ]
            if any(cells):
                rows.append(cells)
        if rows:
            tables_md.append(_rows_to_markdown_table(rows))
    if tables_md:
        return "\n\n".join(tables_md)
    plain = html_lib.unescape(re.sub(r"<[^>]+>", "\n", cleaned))
    return _text_lines_to_structured_markdown(plain)


def _convert_xls_to_markdown(file_path: Path) -> MarkdownConversionResult:
    """Chuyển Excel cũ (.xls: BIFF8, SpreadsheetML/HTML hoặc OOXML đổi đuôi) thành Markdown Table."""
    if zipfile.is_zipfile(file_path):
        return _convert_xlsx_to_markdown(file_path)
    try:
        return _convert_xls_biff_with_xlrd(file_path)
    except Exception as exc:
        logger.debug("xlrd không đọc trực tiếp được '%s', thử HTML/TSV fallback: %s", file_path.name, exc)

    raw_text = _decode_bytes_best_effort(file_path.read_bytes())
    low_head = raw_text.lstrip()[:200].lower()
    if "<table" in low_head or "<html" in low_head or "<?xml" in low_head or "<workbook" in low_head:
        if "<row" in raw_text.lower() and "<data" in raw_text.lower():
            rows: list[list[str]] = []
            for r_xml in re.findall(r"<Row[^>]*>(.*?)</Row>", raw_text, flags=re.IGNORECASE | re.DOTALL):
                cells = [
                    normalize_tcvn6909(html_lib.unescape(re.sub(r"<[^>]+>", "", d))).strip()
                    for d in re.findall(r"<Data[^>]*>(.*?)</Data>", r_xml, flags=re.IGNORECASE | re.DOTALL)
                ]
                if any(cells):
                    rows.append(cells)
            if rows:
                return MarkdownConversionResult(
                    markdown_body=f"## Sheet: Sheet1\n\n{_rows_to_markdown_table(rows)}",
                    converter_engine="xls_xml_structured_md",
                    page_or_section_count=1,
                )
        return MarkdownConversionResult(
            markdown_body=_extract_html_tables_or_text(raw_text),
            converter_engine="xls_html_structured_md",
            page_or_section_count=1,
        )

    tsv_rows = [
        [normalize_tcvn6909(c).strip() for c in ln.split("\t")]
        for ln in raw_text.splitlines()
        if ln.strip()
    ]
    md_body = _rows_to_markdown_table(tsv_rows) if (tsv_rows and any(len(r) > 1 for r in tsv_rows)) else _text_lines_to_structured_markdown(raw_text)
    return MarkdownConversionResult(
        markdown_body=md_body,
        converter_engine="xls_tsv_structured_md",
        page_or_section_count=1,
    )


def _strip_rtf_to_text(raw_bytes: bytes) -> str:
    txt = raw_bytes.decode("latin-1", errors="ignore")
    txt = re.sub(r"\\\{\\\*\\[a-z]+[^}]*\}", " ", txt)
    txt = re.sub(r"\\u(-?\d+)\??", lambda m: chr(int(m.group(1)) & 0xFFFF), txt)
    txt = re.sub(r"\\'([0-9a-fA-F]{2})", lambda m: bytes.fromhex(m.group(1)).decode("cp1258", errors="ignore"), txt)
    txt = re.sub(r"\\(?:par|pard|line|row)\b\s*", "\n", txt)
    txt = re.sub(r"\\(?:tab|cell)\b\s*", "\t", txt)
    txt = re.sub(r"\\[a-zA-Z]+-?\d*\s?", "", txt)
    txt = txt.replace("{", "").replace("}", "")
    return normalize_tcvn6909(txt)


def _clean_msdoc_raw_text(raw: str) -> str:
    """Làm sạch mã điều khiển trường Word (\x13..\x14..\x15) và dựng đoạn văn + bảng (\x07) sang Markdown."""
    # Giữ giá trị hiển thị của field Word (\x14...\x15), bỏ câu lệnh ẩn (\x13...\x14)
    s = re.sub(r"\x13[^\x14\x15]*\x14", "", raw)
    s = re.sub(r"\x13[^\x15]*\x15", "", s)
    s = s.replace("\x15", "").replace("\x0b", "\n").replace("\x0c", "\n\n")
    s = re.sub(r"[\x00-\x06\x08\x0e-\x1f]", "", s)

    blocks: list[str] = []
    table_rows: list[list[str]] = []
    cur_cells: list[str] = []

    def _flush_table() -> None:
        nonlocal table_rows
        if table_rows:
            md_tbl = _rows_to_markdown_table(table_rows)
            if md_tbl:
                blocks.append(md_tbl)
            table_rows = []

    for seg in s.split("\r"):
        if "\x07" in seg:
            parts = seg.split("\x07")
            # Dòng kết thúc hàng bảng trong MS-DOC thường là "" + "\x07" (hoặc kết thúc bằng \x07\x07)
            if seg == "\x07" or (len(parts) == 2 and not parts[0].strip() and not parts[1].strip()):
                if cur_cells:
                    table_rows.append(cur_cells)
                    cur_cells = []
                continue
            for cell_txt in parts[:-1]:
                cur_cells.append(normalize_tcvn6909(cell_txt).strip())
            if seg.endswith("\x07\x07") and cur_cells:
                table_rows.append(cur_cells)
                cur_cells = []
        else:
            if cur_cells:
                table_rows.append(cur_cells)
                cur_cells = []
            _flush_table()
            for ln in seg.splitlines():
                clean_ln = normalize_tcvn6909(ln).strip()
                if clean_ln:
                    blocks.append(_promote_iso_or_law_heading(clean_ln))

    if cur_cells:
        table_rows.append(cur_cells)
    _flush_table()
    return "\n\n".join(blocks).strip()


def _decode_clx_piece_buffer(wdoc: bytes, clx: bytes) -> str:
    pos = 0
    while pos < len(clx) and clx[pos] == 0x01:
        if pos + 3 > len(clx):
            return ""
        cb_grpprl = struct.unpack_from("<H", clx, pos + 1)[0]
        pos += 3 + cb_grpprl
    if pos + 5 > len(clx) or clx[pos] != 0x02:
        return ""
    pcdt_len = struct.unpack_from("<I", clx, pos + 1)[0]
    plc = clx[pos + 5 : pos + 5 + pcdt_len]
    if len(plc) < 16 or (len(plc) - 4) % 12 != 0:
        return ""

    n_pieces = (len(plc) - 4) // 12
    cps = struct.unpack_from(f"<{n_pieces + 1}I", plc, 0)
    pcd_offset = (n_pieces + 1) * 4
    chunks: list[str] = []
    for i in range(n_pieces):
        char_cnt = cps[i + 1] - cps[i]
        if char_cnt <= 0:
            continue
        fc_raw = struct.unpack_from("<I", plc, pcd_offset + i * 8 + 2)[0]
        fc = fc_raw & 0x3FFFFFFF
        if fc_raw & 0x40000000:
            byte_off = fc // 2
            chunks.append(wdoc[byte_off : byte_off + char_cnt].decode("cp1258", errors="replace"))
        else:
            chunks.append(wdoc[fc : fc + char_cnt * 2].decode("utf-16-le", errors="replace"))
    return _clean_msdoc_raw_text("".join(chunks))


def _extract_ole_doc_piece_table(file_path: Path) -> str:
    """Giải mã chuẩn MS-DOC FIB + Clx Piece Table (PlcPcd) trích xuất UTF-16LE tiếng Việt & bảng biểu."""
    import olefile

    if not olefile.isOleFile(str(file_path)):
        return ""
    with olefile.OleFileIO(str(file_path)) as ole:
        if not ole.exists("WordDocument"):
            return ""
        wdoc = ole.openstream("WordDocument").read()
        if len(wdoc) < 0x01AA:
            return ""
        flags = struct.unpack_from("<H", wdoc, 0x000A)[0]
        tbl_name = "1Table" if (flags & 0x0200) else "0Table"
        if not ole.exists(tbl_name):
            tbl_name = "0Table" if tbl_name == "1Table" else "1Table"
        if not ole.exists(tbl_name):
            return ""
        fc_clx, lcb_clx = struct.unpack_from("<II", wdoc, 0x01A2)
        tbl_data = ole.openstream(tbl_name).read()
        if lcb_clx == 0 or fc_clx + lcb_clx > len(tbl_data):
            return ""
        clx = tbl_data[fc_clx : fc_clx + lcb_clx]

    return _decode_clx_piece_buffer(wdoc, clx)


def _try_soffice_doc_to_docx_markdown(file_path: Path) -> MarkdownConversionResult | None:
    soffice_bin = shutil.which("soffice") or shutil.which("libreoffice")
    if not soffice_bin:
        return None
    try:
        with tempfile.TemporaryDirectory(prefix="iso_doc2docx_") as td:
            subprocess.run(
                [soffice_bin, "--headless", "--convert-to", "docx", "--outdir", td, str(file_path)],
                check=True,
                capture_output=True,
                timeout=25,
            )
            converted = Path(td) / f"{file_path.stem}.docx"
            if converted.is_file():
                res = _convert_docx_to_markdown(converted)
                res.converter_engine = "soffice_doc_to_docx_md"
                return res
    except Exception as exc:
        logger.debug("LibreOffice chuyển .doc -> .docx bỏ qua: %s", exc)
    return None


def _convert_doc_to_markdown(file_path: Path) -> MarkdownConversionResult:
    """Chuyển Word cũ (.doc: OLE2 Word 97–2003, RTF, HTML/WordML hoặc DOCX đổi đuôi) sang Markdown."""
    if zipfile.is_zipfile(file_path):
        res = _convert_docx_to_markdown(file_path)
        res.converter_engine = "docx_in_doc_structured_md"
        return res

    raw_bytes = file_path.read_bytes()
    head = raw_bytes.lstrip()[:160].lower()
    if head.startswith(b"{\\rtf"):
        md_rtf = _text_lines_to_structured_markdown(_strip_rtf_to_text(raw_bytes))
        return MarkdownConversionResult(
            markdown_body=md_rtf,
            converter_engine="rtf_doc_structured_md",
            page_or_section_count=max(1, md_rtf.count("\n\n") + 1) if md_rtf else 0,
        )
    if any(head.startswith(sig) for sig in (b"<html", b"<!doctype", b"<?xml", b"<w:worddocument", b"mime-version:")):
        md_html = _extract_html_tables_or_text(_decode_bytes_best_effort(raw_bytes))
        return MarkdownConversionResult(
            markdown_body=md_html,
            converter_engine="html_doc_structured_md",
            page_or_section_count=max(1, md_html.count("\n\n") + 1) if md_html else 0,
        )

    soffice_res = _try_soffice_doc_to_docx_markdown(file_path)
    if soffice_res is not None and soffice_res.markdown_body.strip():
        return soffice_res

    try:
        piece_md = _extract_ole_doc_piece_table(file_path)
        if piece_md:
            return MarkdownConversionResult(
                markdown_body=piece_md,
                converter_engine="olefile_msdoc_structured_md",
                page_or_section_count=max(1, piece_md.count("\n\n") + 1),
            )
    except Exception as exc:
        logger.debug("Giải mã Piece Table .doc lỗi, thử quét luồng chữ dự phòng: %s", exc)

    # Dự phòng cuối cho định dạng Word 6.0 / luồng văn bản nhúng không chuẩn
    utf16_runs = [m.decode("utf-16-le", errors="ignore") for m in re.findall(rb"(?:[\x20-\x7e\r\n\t]\x00|[\xc0-\xff][\x00-\x1f]){12,}", raw_bytes)]
    fallback_txt = "\n\n".join(utf16_runs) if utf16_runs else _decode_bytes_best_effort(raw_bytes)
    fallback_md = _clean_msdoc_raw_text(fallback_txt)
    return MarkdownConversionResult(
        markdown_body=fallback_md,
        converter_engine="olefile_stream_fallback_md",
        page_or_section_count=max(1, fallback_md.count("\n\n") + 1) if fallback_md else 0,
    )


def _promote_iso_or_law_heading(line: str) -> str:
    """Tự nhận diện tiêu đề tiêu chuẩn ISO (4.1, 7.5.1), đề mục A./I. hoặc Chương/Điều luật Việt Nam thành Markdown heading."""
    s = line.strip()
    if not s or s.startswith("#") or len(s) > 160:
        return s
    if re.match(r"^(CHƯƠNG\s+[IVXLCDM\d]+|PHẦN\s+[IVXLCDM\d]+|PHỤ\s+LỤC\b)", s, flags=re.IGNORECASE):
        return f"## {s}"
    if re.match(r"^(Điều\s+\d+\.?|[A-Z]\.\s+[A-ZÀ-Ỹ])", s):
        return f"### {s}"
    if re.match(r"^(\d+\.\d+(?:\.\d+)?\s+[A-ZÀ-Ỹa-zà-ỹ])", s) and not s.endswith("."):
        return f"### {s}"
    return s


def _text_lines_to_structured_markdown(raw_text: str) -> str:
    """Biến văn bản phẳng (trích từ PDF/TXT) thành Markdown gọn gàng có đề mục Chương/Điều/Khoản rõ ràng."""
    cleaned = normalize_tcvn6909(raw_text)
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    out_blocks: list[str] = []
    for para in paragraphs:
        lines = [ln.strip() for ln in para.splitlines() if ln.strip()]
        if len(lines) == 1:
            out_blocks.append(_promote_iso_or_law_heading(lines[0]))
        else:
            promoted_lines = [_promote_iso_or_law_heading(ln) for ln in lines]
            out_blocks.append("\n".join(promoted_lines))
    return "\n\n".join(out_blocks).strip()


def _try_tesseract_pdf_conversion(
    file_path: Path,
    *,
    page_count: int,
    joined_text_len: int,
) -> MarkdownConversionResult | None:
    """Chạy công cụ ngoài `tesseract_ocr_mcp` cho PDF scan hoặc PDF lai có trang phụ lục ảnh."""
    from src.core.settings import get_settings
    from src.protocols.mcp_client import TesseractMCPClient

    tess_client = TesseractMCPClient()
    if not (get_settings().ocr_prefer_tesseract and tess_client.is_ready()):
        return None
    try:
        tess_md, tess_rep = tess_client.ocr_pdf_to_markdown(file_path)
        tess_clean = normalize_tcvn6909(tess_md.strip())
        if tess_clean and (int(tess_rep.get("ocr_pages") or 0) > 0 or len(tess_clean) > joined_text_len):
            tess_missing = list(tess_rep.get("missing_page_ranges") or [])
            tess_complete = bool(tess_rep.get("is_complete", len(tess_missing) == 0))
            return MarkdownConversionResult(
                markdown_body=tess_clean,
                converter_engine="tesseract_mcp_ocr",
                page_or_section_count=page_count,
                used_gemini_ocr=False,
                ocr_is_complete=tess_complete,
                ocr_missing_pages=tess_missing,
                ocr_report=tess_rep,
            )
    except Exception as exc:
        logger.warning("Tesseract OCR MCP lỗi trên '%s', hạ cánh sang LLM Vision OCR: %s", file_path.name, exc)
    return None


def _try_llm_vision_pdf_conversion(
    file_path: Path,
    *,
    page_count: int,
    joined_text_len: int,
    router: GeminiRouter | None,
    system_instruction: str,
    routing_decision: Any | None,
) -> MarkdownConversionResult | None:
    from src.agents.llm_modality_router_agent import (
        detect_file_modality_and_route_llm,
        get_router_for_decision,
    )

    decision = routing_decision or detect_file_modality_and_route_llm(file_path)
    ocr_router = get_router_for_decision(decision, fallback_router=router)
    if ocr_router.is_dry_run:
        return None
    ocr_text, ocr_engine = ocr_router.ocr_pdf_to_markdown(
        file_path,
        system_instruction=system_instruction,
        batch_pages=int(getattr(decision, "recommended_batch_pages", 8) or 8),
    )
    ocr_rep = dict(getattr(ocr_router, "last_ocr_report", None) or {})
    ocr_missing = list(ocr_rep.get("missing_page_ranges") or [])
    ocr_complete = bool(ocr_rep.get("is_complete", len(ocr_missing) == 0))
    if ocr_rep and not ocr_complete:
        logger.warning(
            "CẢNH BÁO OCR PDF '%s' chưa đầy đủ (%s/%s trang; thiếu: %s).",
            file_path.name,
            ocr_rep.get("covered_pages", "?"),
            ocr_rep.get("total_pages", page_count),
            ", ".join(ocr_missing),
        )
    ocr_md = normalize_tcvn6909(ocr_text.strip())
    if ocr_md and len(ocr_md) > joined_text_len:
        return MarkdownConversionResult(
            markdown_body=ocr_md,
            converter_engine=ocr_engine or "gemini_native_pdf_ocr_md",
            page_or_section_count=page_count,
            used_gemini_ocr=True,
            ocr_is_complete=ocr_complete,
            ocr_missing_pages=ocr_missing,
            ocr_report=ocr_rep,
        )
    return None


def _convert_pdf_to_markdown(
    file_path: Path,
    *,
    router: GeminiRouter | None = None,
    system_instruction: str = "",
    routing_decision: Any | None = None,
) -> MarkdownConversionResult:
    """Chuyển PDF sang Markdown: ưu tiên `tesseract_ocr_mcp` cho trang scan ảnh/PDF lai, dự phòng Gemini Native PDF OCR."""
    try:
        from docling.document_converter import DocumentConverter  # type: ignore

        conv = DocumentConverter().convert(str(file_path))
        md_text = normalize_tcvn6909(conv.document.export_to_markdown() or "")
        if len(md_text.strip()) >= 80:
            return MarkdownConversionResult(markdown_body=md_text.strip(), converter_engine="docling_markdown", page_or_section_count=1)
    except Exception as exc:
        logger.debug("Docling chuyển đổi không khả dụng/lỗi, fallback parser nhẹ hơn: %s", exc)

    page_texts: list[str] = []
    engine_used = "pypdf_structured_md"
    try:
        import pymupdf  # type: ignore

        with pymupdf.open(str(file_path)) as pdf:
            page_texts = [page.get_text("text") or "" for page in pdf]
        engine_used = "pymupdf_structured_md"
    except Exception:
        from pypdf import PdfReader

        reader = PdfReader(str(file_path))
        page_texts = [page.extract_text() or "" for page in reader.pages]

    page_count = max(1, len(page_texts))
    joined_text = "\n\n".join(t.strip() for t in page_texts if t.strip())
    avg_chars_per_page = len(joined_text) / page_count
    sparse_pages = sum(1 for t in page_texts if len(re.findall(r"[0-9A-Za-zÀ-ỹ]", t)) < 80)

    if avg_chars_per_page < 120 or sparse_pages > 0:
        tess_res = _try_tesseract_pdf_conversion(file_path, page_count=page_count, joined_text_len=len(joined_text))
        if tess_res is not None:
            return tess_res

    if avg_chars_per_page < 120:
        llm_res = _try_llm_vision_pdf_conversion(
            file_path,
            page_count=page_count,
            joined_text_len=len(joined_text),
            router=router,
            system_instruction=system_instruction,
            routing_decision=routing_decision,
        )
        if llm_res is not None:
            return llm_res

    return MarkdownConversionResult(
        markdown_body=_text_lines_to_structured_markdown(joined_text),
        converter_engine=engine_used,
        page_or_section_count=page_count,
    )


def _convert_image_to_markdown(file_path: Path) -> MarkdownConversionResult:
    """Chuyển tệp ảnh scan (.png, .jpg, .jpeg, .webp, .bmp, .tif, .tiff) sang Markdown qua `tesseract_ocr_mcp`."""
    from src.protocols.mcp_client import TesseractMCPClient

    tess_client = TesseractMCPClient()
    if tess_client.is_ready():
        md_text, rep = tess_client.ocr_image_to_markdown(file_path)
        clean_md = normalize_tcvn6909(md_text.strip())
        missing = list(rep.get("missing_page_ranges") or [])
        return MarkdownConversionResult(
            markdown_body=clean_md,
            converter_engine="tesseract_mcp_ocr",
            page_or_section_count=max(1, int(rep.get("total_pages") or 1)),
            used_gemini_ocr=False,
            ocr_is_complete=bool(rep.get("is_complete", len(missing) == 0 and bool(clean_md))),
            ocr_missing_pages=missing,
            ocr_report=rep,
        )
    return MarkdownConversionResult(markdown_body="", converter_engine="ocr_unavailable", page_or_section_count=0)


def convert_file_to_structured_markdown(
    file_path: str | Path,
    *,
    router: GeminiRouter | None = None,
    system_instruction: str = "",
    routing_decision: Any | None = None,
) -> MarkdownConversionResult:
    """Chạy Agent 9 (SK-14) nhận diện tag định dạng & chọn LLM tối ưu, sau đó chuyển tệp (.docx, .xlsx, .pdf, .md, .txt) sang Markdown chuẩn TCVN 6909:2001."""
    from src.agents.llm_modality_router_agent import detect_file_modality_and_route_llm

    path = Path(file_path)
    decision = routing_decision or detect_file_modality_and_route_llm(path)
    suffix = path.suffix.lower()

    if suffix == ".md":
        res = MarkdownConversionResult(
            markdown_body=normalize_tcvn6909(path.read_text(encoding="utf-8", errors="ignore")).strip(),
            converter_engine="native_markdown",
            page_or_section_count=1,
        )
    elif suffix in (".txt", ".yaml", ".yml", ".json"):
        raw = path.read_text(encoding="utf-8", errors="ignore")
        res = MarkdownConversionResult(
            markdown_body=_text_lines_to_structured_markdown(raw),
            converter_engine="text_to_structured_md",
            page_or_section_count=1,
        )
    elif suffix in (".html", ".htm"):
        raw_html = _decode_bytes_best_effort(path.read_bytes())
        res = MarkdownConversionResult(
            markdown_body=_extract_html_tables_or_text(raw_html),
            converter_engine="html_structured_md",
            page_or_section_count=1,
        )
    elif suffix == ".docx":
        res = _convert_docx_to_markdown(path)
    elif suffix == ".doc":
        res = _convert_doc_to_markdown(path)
    elif suffix == ".xlsx":
        res = _convert_xlsx_to_markdown(path)
    elif suffix == ".xls":
        res = _convert_xls_to_markdown(path)
    elif suffix == ".pdf":
        res = _convert_pdf_to_markdown(
            path,
            router=router,
            system_instruction=system_instruction,
            routing_decision=decision,
        )
    elif suffix in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
        res = _convert_image_to_markdown(path)
    else:
        res = MarkdownConversionResult(markdown_body="", converter_engine="unsupported", page_or_section_count=0)

    res.modality_tag = decision.modality_tag
    res.routed_llm_provider = decision.selected_llm_provider
    res.auto_switched_provider = decision.auto_switched_provider
    res.routing_reason = decision.reason_vi
    return res


def build_frontmatter_markdown(
    *,
    markdown_body: str,
    metadata: dict[str, Any],
) -> str:
    """Gắn YAML Frontmatter chuẩn hóa lên đầu file Markdown để cả con người và RAG đều đọc được metadata."""
    clean_meta = {
        **metadata,
        "converted_at": metadata.get("converted_at") or datetime.now().isoformat(timespec="seconds"),
        "charset_standard": "TCVN 6909:2001 (Unicode NFC)",
    }
    fm = yaml.safe_dump(clean_meta, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{fm}\n---\n\n{markdown_body.strip()}\n"


def chunk_markdown_by_headings(
    markdown_text: str,
    *,
    chunk_size: int = 1400,
    overlap: int = 200,
) -> list[str]:
    """Cắt chunk thông minh theo ranh giới tiêu đề Markdown (#, ##, ###) để không cắt đứt giữa bảng biểu hoặc giữa Điều luật."""
    text = markdown_text.strip()
    if not text:
        return []

    # Bỏ khối YAML frontmatter khi băm chunk (metadata đã lưu riêng trong metadata_json)
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            text = parts[2].strip()

    # Tách theo các dòng bắt đầu bằng #, ##, ###
    sections = re.split(r"(?m)(?=^#{1,3}\s+)", text)
    sections = [s.strip() for s in sections if s.strip()]
    if not sections:
        sections = [text]

    chunks: list[str] = []
    cur = ""
    for sec in sections:
        if len(cur) + len(sec) + 2 <= chunk_size:
            cur = f"{cur}\n\n{sec}".strip()
        else:
            if cur:
                chunks.append(cur)
            if len(sec) <= chunk_size:
                cur = sec
            else:
                # Nếu 1 mục quá dài -> tách tiếp theo đoạn văn, giữ nguyên tiêu đề mục ở đầu mỗi mảnh
                sec_lines = sec.splitlines()
                sec_heading = sec_lines[0] if sec_lines and sec_lines[0].startswith("#") else ""
                sub_paras = [p.strip() for p in sec.split("\n\n") if p.strip()]
                sub_cur = ""
                for sp in sub_paras:
                    if len(sub_cur) + len(sp) + 2 <= chunk_size:
                        sub_cur = f"{sub_cur}\n\n{sp}".strip()
                    else:
                        if sub_cur:
                            chunks.append(sub_cur)
                        if len(sp) <= chunk_size:
                            sub_cur = f"{sec_heading}\n\n{sp}".strip() if (sec_heading and not sp.startswith("#")) else sp
                        else:
                            start = 0
                            while start < len(sp):
                                end = min(len(sp), start + chunk_size)
                                piece = sp[start:end].strip()
                                if sec_heading and start > 0:
                                    piece = f"{sec_heading}\n\n{piece}"
                                chunks.append(piece)
                                if end >= len(sp):
                                    break
                                start = max(0, end - overlap)
                            sub_cur = ""
                cur = sub_cur
    if cur:
        chunks.append(cur)
    return chunks
