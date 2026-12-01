"""Engine kết xuất văn bản Word (.docx) tất định tuân thủ tuyệt đối TCVN 6909:2001 & quy chuẩn trình bày ISO."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from docx import Document
from docx.enum.section import WD_ORIENT, WD_SECTION
from docx.enum.table import WD_ALIGN_VERTICAL, WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH, WD_LINE_SPACING
from docx.oxml import OxmlElement, parse_xml
from docx.oxml.ns import nsdecls, qn
from docx.shared import Inches, Pt, RGBColor

from src.core.settings import load_yaml_config
from src.core.state import BannerMetadata, DocumentAST, DocumentBlock, DocumentTable, QAIssue
from src.formatting.tcvn6909_validator import normalize_document_ast, validate_tcvn6909


TWIPS_PER_INCH = 1440


def _to_roman(num: int) -> str:
    pairs = [
        (1000, "M"), (900, "CM"), (500, "D"), (400, "CD"),
        (100, "C"), (90, "XC"), (50, "L"), (40, "XL"),
        (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I"),
    ]
    out = []
    rem = max(1, num)
    for value, symbol in pairs:
        while rem >= value:
            out.append(symbol)
            rem -= value
    return "".join(out)


def _to_alpha(num: int, uppercase: bool = True) -> str:
    """1 -> A, 26 -> Z, 27 -> AA."""
    chars: list[str] = []
    n = max(1, num)
    while n > 0:
        n, r = divmod(n - 1, 26)
        chars.append(chr((65 if uppercase else 97) + r))
    return "".join(reversed(chars))


def _strip_existing_heading_prefix(text: str) -> str:
    """Loại bỏ tiền tố đánh số cũ (nếu LLM lỡ sinh sẵn) để Engine đánh số đồng nhất A. -> I. -> 1. -> a."""
    cleaned = text.strip()
    patterns = [
        r"^[A-Z]\.\s+",
        r"^[IVXLCDM]+\.\s+",
        r"^\d+(?:\.\d+)*\.?\s+",
        r"^[a-z]\.\s+",
    ]
    for pat in patterns:
        cleaned = re.sub(pat, "", cleaned, count=1)
    return cleaned.strip()


def _set_run_font(
    run: Any,
    *,
    font_name: str,
    size_pt: float,
    bold: bool = False,
    italic: bool = False,
    color_rgb: tuple[int, int, int] | None = None,
) -> None:
    run.font.name = font_name
    run.font.size = Pt(size_pt)
    run.bold = bold
    run.italic = italic
    if color_rgb is not None:
        run.font.color.rgb = RGBColor(*color_rgb)
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = OxmlElement("w:rFonts")
        rpr.insert(0, rfonts)
    rfonts.set(qn("w:ascii"), font_name)
    rfonts.set(qn("w:hAnsi"), font_name)
    rfonts.set(qn("w:cs"), font_name)
    rfonts.set(qn("w:eastAsia"), font_name)


def _add_word_field(paragraph: Any, field_name: str, *, font_name: str, size_pt: float) -> None:
    """Chèn trường tự động của Word (PAGE, NUMPAGES) vào Banner Header/Footer."""
    run_begin = paragraph.add_run()
    _set_run_font(run_begin, font_name=font_name, size_pt=size_pt)
    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")
    run_begin._r.append(fld_begin)

    run_instr = paragraph.add_run()
    _set_run_font(run_instr, font_name=font_name, size_pt=size_pt)
    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = f" {field_name} "
    run_instr._r.append(instr)

    run_sep = paragraph.add_run()
    _set_run_font(run_sep, font_name=font_name, size_pt=size_pt)
    fld_sep = OxmlElement("w:fldChar")
    fld_sep.set(qn("w:fldCharType"), "separate")
    run_sep._r.append(fld_sep)

    run_end = paragraph.add_run()
    _set_run_font(run_end, font_name=font_name, size_pt=size_pt)
    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")
    run_end._r.append(fld_end)


def _set_table_fixed_width(table: Any, total_width_in: float, col_widths_in: list[float]) -> None:
    """Khóa cứng chiều rộng bảng & từng cột theo đơn vị twips (dxa) và căn giữa tuyệt đối."""
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    table.autofit = False

    tbl_pr = table._tbl.tblPr
    # Xóa tblW / tblLayout cũ nếu có
    for tag in ("w:tblW", "w:tblLayout"):
        existing = tbl_pr.find(qn(tag))
        if existing is not None:
            tbl_pr.remove(existing)

    tbl_w = OxmlElement("w:tblW")
    tbl_w.set(qn("w:w"), str(int(round(total_width_in * TWIPS_PER_INCH))))
    tbl_w.set(qn("w:type"), "dxa")
    tbl_pr.append(tbl_w)

    tbl_layout = OxmlElement("w:tblLayout")
    tbl_layout.set(qn("w:type"), "fixed")
    tbl_pr.append(tbl_layout)

    # Cập nhật tblGrid chính xác
    tbl_grid = table._tbl.tblGrid
    if tbl_grid is not None:
        for child in list(tbl_grid):
            tbl_grid.remove(child)
        for w_in in col_widths_in:
            grid_col = OxmlElement("w:gridCol")
            grid_col.set(qn("w:w"), str(int(round(w_in * TWIPS_PER_INCH))))
            tbl_grid.append(grid_col)

    # Gán chiều rộng từng cell
    for row in table.rows:
        for idx, cell in enumerate(row.cells):
            if idx < len(col_widths_in):
                w_dxa = int(round(col_widths_in[idx] * TWIPS_PER_INCH))
                cell.width = Inches(col_widths_in[idx])
                tc_pr = cell._tc.get_or_add_tcPr()
                tc_w = tc_pr.find(qn("w:tcW"))
                if tc_w is None:
                    tc_w = OxmlElement("w:tcW")
                    tc_pr.append(tc_w)
                tc_w.set(qn("w:w"), str(w_dxa))
                tc_w.set(qn("w:type"), "dxa")


def _set_table_borders(table: Any, color_hex: str = "1F4E79", sz: str = "6") -> None:
    tbl_pr = table._tbl.tblPr
    existing = tbl_pr.find(qn("w:tblBorders"))
    if existing is not None:
        tbl_pr.remove(existing)
    borders_xml = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'  <w:top w:val="single" w:sz="{sz}" w:space="0" w:color="{color_hex}"/>'
        f'  <w:left w:val="single" w:sz="{sz}" w:space="0" w:color="{color_hex}"/>'
        f'  <w:bottom w:val="single" w:sz="{sz}" w:space="0" w:color="{color_hex}"/>'
        f'  <w:right w:val="single" w:sz="{sz}" w:space="0" w:color="{color_hex}"/>'
        f'  <w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f'  <w:insideV w:val="single" w:sz="4" w:space="0" w:color="{color_hex}"/>'
        f"</w:tblBorders>"
    )
    tbl_pr.append(borders_xml)


def _set_cell_shading(cell: Any, fill_hex: str) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:shd"))
    if existing is not None:
        tc_pr.remove(existing)
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tc_pr.append(shd)


def _set_cell_margins(cell: Any, top: int = 60, bottom: int = 60, left: int = 100, right: int = 100) -> None:
    tc_pr = cell._tc.get_or_add_tcPr()
    existing = tc_pr.find(qn("w:tcMar"))
    if existing is not None:
        tc_pr.remove(existing)
    mar = parse_xml(
        f'<w:tcMar {nsdecls("w")}>'
        f'  <w:top w:w="{top}" w:type="dxa"/>'
        f'  <w:left w:w="{left}" w:type="dxa"/>'
        f'  <w:bottom w:w="{bottom}" w:type="dxa"/>'
        f'  <w:right w:w="{right}" w:type="dxa"/>'
        f"</w:tcMar>"
    )
    tc_pr.append(mar)


def _set_row_cant_split(row: Any) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:cantSplit"))


def _set_row_header(row: Any) -> None:
    tr_pr = row._tr.get_or_add_trPr()
    tr_pr.append(OxmlElement("w:tblHeader"))


class TCVN6909DocxEngine:
    """Trình kết xuất tệp Word (.docx) chuẩn TCVN 6909:2001 khóa cứng mọi thông số trang, lề, đề mục và banner."""

    def __init__(self, config: dict[str, Any] | None = None) -> None:
        self.cfg = config or load_yaml_config("formatting_tcvn6909.yaml")
        self.typo = self.cfg["typography"]
        self.page = self.cfg["page_setup"]
        self.para_cfg = self.cfg["paragraph"]
        self.breaks_cfg = self.cfg["breaks"]
        self.num_cfg = self.cfg["numbering_hierarchy"]
        self.banner_cfg = self.cfg["banner"]

        self.font_name: str = self.typo["font_name"]
        self.body_size: float = float(self.typo["body_size_pt"])
        self.space_before_pt: float = float(self.para_cfg["space_before_pt"])
        self.space_after_pt: float = float(self.para_cfg["space_after_pt"])

    def _printable_width_in(self, landscape: bool) -> float:
        page_w = float(self.page["height_in"]) if landscape else float(self.page["width_in"])
        return round(page_w - float(self.page["margin_left_in"]) - float(self.page["margin_right_in"]), 2)

    def _configure_section(self, section: Any, banner: BannerMetadata, *, landscape: bool = False) -> None:
        if landscape:
            section.orientation = WD_ORIENT.LANDSCAPE
            section.page_width = Inches(float(self.page["height_in"]))
            section.page_height = Inches(float(self.page["width_in"]))
        else:
            section.orientation = WD_ORIENT.PORTRAIT
            section.page_width = Inches(float(self.page["width_in"]))
            section.page_height = Inches(float(self.page["height_in"]))

        section.top_margin = Inches(float(self.page["margin_top_in"]))
        section.bottom_margin = Inches(float(self.page["margin_bottom_in"]))
        section.left_margin = Inches(float(self.page["margin_left_in"]))
        section.right_margin = Inches(float(self.page["margin_right_in"]))
        section.gutter = Inches(float(self.page["gutter_in"]))
        section.header_distance = Inches(float(self.banner_cfg["header_distance_in"]))
        section.footer_distance = Inches(float(self.banner_cfg["footer_distance_in"]))

        self._build_header_banner(section, banner, landscape=landscape)
        self._build_footer_banner(section, banner, landscape=landscape)

    def _build_header_banner(self, section: Any, banner: BannerMetadata, *, landscape: bool) -> None:
        header = section.header
        header.is_linked_to_previous = False
        # Xóa đoạn trống thừa mặc định trong header trước khi chèn bảng Banner
        for p in list(header.paragraphs):
            p.text = ""
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)

        printable_w = self._printable_width_in(landscape)
        ratios = list(self.banner_cfg["header_column_ratios"])
        col_widths = [round(printable_w * r, 3) for r in ratios]
        # Khớp tổng chính xác tới 0.001 inch để không bao giờ tràn lề
        col_widths[-1] = round(printable_w - sum(col_widths[:-1]), 3)

        table = header.add_table(rows=1, cols=3, width=Inches(printable_w))
        _set_table_fixed_width(table, printable_w, col_widths)
        _set_table_borders(table, color_hex=self.banner_cfg["border_color_hex"], sz="6")

        border_rgb = (31, 78, 121)
        accent_fill = self.banner_cfg["accent_fill_hex"]
        row = table.rows[0]
        _set_row_cant_split(row)

        # Cột 1: Biểu tượng / Tên viết tắt công ty
        c0 = row.cells[0]
        c0.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_shading(c0, accent_fill)
        _set_cell_margins(c0, top=40, bottom=40, left=60, right=60)
        p0 = c0.paragraphs[0]
        p0.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p0.paragraph_format.space_before = Pt(2)
        p0.paragraph_format.space_after = Pt(2)
        p0.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        short_label = banner.company_short_name or "ISO"
        r0 = p0.add_run(short_label.upper())
        _set_run_font(r0, font_name=self.font_name, size_pt=13, bold=True, color_rgb=border_rgb)
        p0b = c0.add_paragraph()
        p0b.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p0b.paragraph_format.space_before = Pt(0)
        p0b.paragraph_format.space_after = Pt(2)
        p0b.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        r0b = p0b.add_run("HỆ THỐNG QUẢN LÝ")
        _set_run_font(r0b, font_name=self.font_name, size_pt=7.5, bold=True, color_rgb=border_rgb)

        # Cột 2: Tên công ty + Tên tài liệu
        c1 = row.cells[1]
        c1.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_margins(c1, top=40, bottom=40, left=80, right=80)
        p1 = c1.paragraphs[0]
        p1.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p1.paragraph_format.space_before = Pt(2)
        p1.paragraph_format.space_after = Pt(2)
        p1.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        r1 = p1.add_run(banner.company_name.upper())
        _set_run_font(r1, font_name=self.font_name, size_pt=float(self.typo["banner_meta_size_pt"]), bold=True)

        p1b = c1.add_paragraph()
        p1b.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p1b.paragraph_format.space_before = Pt(2)
        p1b.paragraph_format.space_after = Pt(2)
        p1b.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        r1b = p1b.add_run(banner.document_title.upper())
        _set_run_font(
            r1b,
            font_name=self.font_name,
            size_pt=float(self.typo["banner_title_size_pt"]),
            bold=True,
            color_rgb=border_rgb,
        )

        # Cột 3: Khối thông tin kiểm soát (Mã hiệu, Lần BH, Ngày HL, Trang X/Y)
        c2 = row.cells[2]
        c2.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_margins(c2, top=40, bottom=40, left=70, right=60)
        meta_size = float(self.typo["banner_meta_size_pt"])
        meta_lines = [
            f"Mã số: {banner.doc_code}",
            f"Lần BH/SĐ: {banner.revision}",
            f"Ngày HL: {banner.effective_date}",
        ]
        for idx, line in enumerate(meta_lines):
            pm = c2.paragraphs[0] if idx == 0 else c2.add_paragraph()
            pm.alignment = WD_ALIGN_PARAGRAPH.LEFT
            pm.paragraph_format.space_before = Pt(1)
            pm.paragraph_format.space_after = Pt(1)
            pm.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
            rm = pm.add_run(line)
            _set_run_font(rm, font_name=self.font_name, size_pt=meta_size)

        p_page = c2.add_paragraph()
        p_page.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p_page.paragraph_format.space_before = Pt(1)
        p_page.paragraph_format.space_after = Pt(1)
        p_page.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        r_pre = p_page.add_run("Trang: ")
        _set_run_font(r_pre, font_name=self.font_name, size_pt=meta_size)
        _add_word_field(p_page, "PAGE", font_name=self.font_name, size_pt=meta_size)
        r_mid = p_page.add_run(" / ")
        _set_run_font(r_mid, font_name=self.font_name, size_pt=meta_size)
        _add_word_field(p_page, "NUMPAGES", font_name=self.font_name, size_pt=meta_size)

        # Loại bỏ đoạn thừa đầu tiên của header nếu nằm trên bảng gây thừa khoảng trắng
        if len(header.paragraphs) > 0 and header.paragraphs[0].text == "":
            p_elem = header.paragraphs[0]._element
            p_elem.getparent().remove(p_elem)

    def _build_footer_banner(self, section: Any, banner: BannerMetadata, *, landscape: bool) -> None:
        footer = section.footer
        footer.is_linked_to_previous = False
        for p in list(footer.paragraphs):
            p.text = ""
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)

        printable_w = self._printable_width_in(landscape)
        ratios = list(self.banner_cfg["footer_column_ratios"])
        col_widths = [round(printable_w * r, 3) for r in ratios]
        col_widths[-1] = round(printable_w - sum(col_widths[:-1]), 3)

        table = footer.add_table(rows=1, cols=2, width=Inches(printable_w))
        _set_table_fixed_width(table, printable_w, col_widths)
        _set_table_borders(table, color_hex=self.banner_cfg["border_color_hex"], sz="4")

        footer_size = float(self.typo["footer_size_pt"])
        row = table.rows[0]
        _set_row_cant_split(row)

        c0 = row.cells[0]
        c0.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_shading(c0, self.banner_cfg["accent_fill_hex"])
        _set_cell_margins(c0, top=35, bottom=35, left=70, right=70)
        p0 = c0.paragraphs[0]
        p0.alignment = WD_ALIGN_PARAGRAPH.LEFT
        p0.paragraph_format.space_before = Pt(1)
        p0.paragraph_format.space_after = Pt(1)
        p0.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        r0 = p0.add_run(banner.control_notice or self.banner_cfg["default_control_notice"])
        _set_run_font(r0, font_name=self.font_name, size_pt=footer_size, italic=True)

        c1 = row.cells[1]
        c1.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
        _set_cell_shading(c1, self.banner_cfg["accent_fill_hex"])
        _set_cell_margins(c1, top=35, bottom=35, left=70, right=70)
        p1 = c1.paragraphs[0]
        p1.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        p1.paragraph_format.space_before = Pt(1)
        p1.paragraph_format.space_after = Pt(1)
        p1.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
        right_text = banner.footer_right_text or f"{banner.doc_code} — Chuẩn TCVN 6909:2001"
        r1 = p1.add_run(right_text)
        _set_run_font(r1, font_name=self.font_name, size_pt=footer_size, bold=True)

        if len(footer.paragraphs) > 0 and footer.paragraphs[0].text == "":
            p_elem = footer.paragraphs[0]._element
            p_elem.getparent().remove(p_elem)

    def _apply_body_paragraph_format(self, p: Any, *, align: WD_ALIGN_PARAGRAPH = WD_ALIGN_PARAGRAPH.JUSTIFY) -> None:
        pf = p.paragraph_format
        pf.left_indent = Inches(float(self.para_cfg["body_left_indent_in"]))
        pf.right_indent = Inches(float(self.para_cfg["body_right_indent_in"]))
        pf.first_line_indent = Inches(float(self.para_cfg["body_first_line_indent_in"]))
        pf.space_before = Pt(self.space_before_pt)
        pf.space_after = Pt(self.space_after_pt)
        pf.line_spacing_rule = WD_LINE_SPACING.SINGLE
        p.alignment = align

    def _needs_landscape(self, table_spec: DocumentTable) -> bool:
        min_cols = int(self.page["landscape_trigger"]["min_columns_for_landscape"])
        return bool(table_spec.prefer_landscape or len(table_spec.headers) >= min_cols)

    def _should_auto_page_break(self, block: DocumentBlock, block_index: int) -> bool:
        if block_index == 0:
            return False
        if block.page_break_before:
            return True
        if block.block_type == "heading" and block.level == 1:
            upper_t = block.text.upper()
            for kw in self.breaks_cfg.get("page_break_keywords", []):
                if kw.upper() in upper_t:
                    return True
        return False

    def _render_table(self, doc: Document, table_spec: DocumentTable, *, landscape: bool) -> None:
        if table_spec.caption:
            p_cap = doc.add_paragraph()
            self._apply_body_paragraph_format(p_cap, align=WD_ALIGN_PARAGRAPH.LEFT)
            p_cap.paragraph_format.keep_with_next = True
            r_cap = p_cap.add_run(table_spec.caption)
            _set_run_font(r_cap, font_name=self.font_name, size_pt=self.body_size, bold=True, italic=True)

        num_cols = max(1, len(table_spec.headers))
        printable_w = self._printable_width_in(landscape)
        if table_spec.col_widths_ratio and len(table_spec.col_widths_ratio) == num_cols:
            total_ratio = sum(table_spec.col_widths_ratio) or 1.0
            col_widths = [round(printable_w * (r / total_ratio), 3) for r in table_spec.col_widths_ratio]
        else:
            # Cột STT gọn hơn nếu cột đầu tên "STT"
            if table_spec.headers and table_spec.headers[0].strip().upper() == "STT" and num_cols > 1:
                stt_w = 0.45
                rem_w = (printable_w - stt_w) / (num_cols - 1)
                col_widths = [stt_w] + [round(rem_w, 3) for _ in range(num_cols - 1)]
            else:
                col_widths = [round(printable_w / num_cols, 3) for _ in range(num_cols)]
        col_widths[-1] = round(printable_w - sum(col_widths[:-1]), 3)

        table = doc.add_table(rows=1 + len(table_spec.rows), cols=num_cols)
        _set_table_fixed_width(table, printable_w, col_widths)
        _set_table_borders(table, color_hex=self.banner_cfg["border_color_hex"], sz="4")

        table_font_pt = float(self.typo["table_size_pt"])
        # Header row
        hdr_row = table.rows[0]
        _set_row_header(hdr_row)
        _set_row_cant_split(hdr_row)
        for col_idx, text in enumerate(table_spec.headers):
            cell = hdr_row.cells[col_idx]
            cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
            _set_cell_shading(cell, self.banner_cfg["accent_fill_hex"])
            _set_cell_margins(cell, top=55, bottom=55, left=75, right=75)
            p = cell.paragraphs[0]
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.left_indent = Inches(0)
            p.paragraph_format.right_indent = Inches(0)
            p.paragraph_format.space_before = Pt(3)
            p.paragraph_format.space_after = Pt(3)
            p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
            r = p.add_run(text)
            _set_run_font(r, font_name=self.font_name, size_pt=table_font_pt, bold=True)

        # Data rows
        for row_idx, row_values in enumerate(table_spec.rows, start=1):
            row = table.rows[row_idx]
            _set_row_cant_split(row)
            for col_idx in range(num_cols):
                val = row_values[col_idx] if col_idx < len(row_values) else ""
                cell = row.cells[col_idx]
                cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
                _set_cell_margins(cell, top=45, bottom=45, left=75, right=75)
                p = cell.paragraphs[0]
                is_stt = col_idx == 0 and table_spec.headers[0].strip().upper() == "STT"
                p.alignment = WD_ALIGN_PARAGRAPH.CENTER if is_stt else WD_ALIGN_PARAGRAPH.LEFT
                p.paragraph_format.left_indent = Inches(0)
                p.paragraph_format.right_indent = Inches(0)
                p.paragraph_format.space_before = Pt(3)
                p.paragraph_format.space_after = Pt(3)
                p.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
                r = p.add_run(str(val))
                _set_run_font(r, font_name=self.font_name, size_pt=table_font_pt)

    def render(self, ast: DocumentAST, output_path: str | Path) -> Path:
        """Kết xuất DocumentAST thành file Word (.docx) tuân thủ 100% TCVN 6909:2001."""
        clean_ast = normalize_document_ast(ast)
        out_path = Path(output_path)
        out_path.parent.mkdir(parents=True, exist_ok=True)

        doc = Document()

        # Thiết lập Style Normal chuẩn TCVN 6909:2001
        normal_style = doc.styles["Normal"]
        normal_style.font.name = self.font_name
        normal_style.font.size = Pt(self.body_size)
        normal_pf = normal_style.paragraph_format
        normal_pf.left_indent = Inches(0)
        normal_pf.right_indent = Inches(0)
        normal_pf.space_before = Pt(self.space_before_pt)
        normal_pf.space_after = Pt(self.space_after_pt)
        normal_pf.line_spacing_rule = WD_LINE_SPACING.SINGLE

        # Thiết lập Section 1 mặc định Portrait
        self._configure_section(doc.sections[0], clean_ast.banner, landscape=False)
        current_landscape = False

        # Bộ đếm đề mục 4 cấp chuẩn: A. -> I. -> 1. -> a.
        counters = {1: 0, 2: 0, 3: 0, 4: 0}

        blocks = clean_ast.blocks
        for idx, block in enumerate(blocks):
            if block.block_type == "page_break":
                doc.add_page_break()
                continue

            # Nếu bảng cần Landscape -> dùng Section Break (Next Page) CHỈ cho bảng đó
            if block.block_type == "table" and block.table is not None:
                need_land = self._needs_landscape(block.table)
                if need_land and not current_landscape:
                    sec = doc.add_section(WD_SECTION.NEW_PAGE)
                    self._configure_section(sec, clean_ast.banner, landscape=True)
                    current_landscape = True
                elif not need_land and current_landscape:
                    sec = doc.add_section(WD_SECTION.NEW_PAGE)
                    self._configure_section(sec, clean_ast.banner, landscape=False)
                    current_landscape = False
                elif self._should_auto_page_break(block, idx):
                    doc.add_page_break()

                self._render_table(doc, block.table, landscape=current_landscape)

                # Trả về Portrait ngay sau bảng Landscape nếu phía sau còn nội dung không phải bảng ngang
                if current_landscape and self.page["landscape_trigger"].get("always_return_to_portrait_after_table", True):
                    next_is_landscape_table = (
                        idx + 1 < len(blocks)
                        and blocks[idx + 1].block_type == "table"
                        and blocks[idx + 1].table is not None
                        and self._needs_landscape(blocks[idx + 1].table)
                    )
                    if idx + 1 < len(blocks) and not next_is_landscape_table:
                        sec_back = doc.add_section(WD_SECTION.NEW_PAGE)
                        self._configure_section(sec_back, clean_ast.banner, landscape=False)
                        current_landscape = False
                continue

            # Nếu đang ở trang Landscape mà gặp block thường -> quay về Portrait
            if current_landscape:
                sec_back = doc.add_section(WD_SECTION.NEW_PAGE)
                self._configure_section(sec_back, clean_ast.banner, landscape=False)
                current_landscape = False

            if self._should_auto_page_break(block, idx):
                doc.add_page_break()

            if block.block_type == "heading":
                level = block.level or 1
                counters[level] += 1
                for lower in range(level + 1, 5):
                    counters[lower] = 0

                body_text = _strip_existing_heading_prefix(block.text)
                if level == 1:
                    prefix = f"{_to_alpha(counters[1], uppercase=True)}."
                    lvl_cfg = self.num_cfg["level_1"]
                    size_pt = float(self.typo["heading_1_size_pt"])
                    display_text = body_text.upper() if lvl_cfg.get("uppercase_text", True) else body_text
                elif level == 2:
                    prefix = f"{_to_roman(counters[2])}."
                    lvl_cfg = self.num_cfg["level_2"]
                    size_pt = float(self.typo["heading_2_size_pt"])
                    display_text = body_text
                elif level == 3:
                    prefix = f"{counters[3]}."
                    lvl_cfg = self.num_cfg["level_3"]
                    size_pt = float(self.typo["heading_3_size_pt"])
                    display_text = body_text
                else:
                    prefix = f"{_to_alpha(counters[4], uppercase=False)}."
                    lvl_cfg = self.num_cfg["level_4"]
                    size_pt = float(self.typo["heading_4_size_pt"])
                    display_text = body_text

                p = doc.add_paragraph()
                base_indent = float(lvl_cfg["left_indent_in"])
                hanging = float(lvl_cfg["hanging_indent_in"])
                pf = p.paragraph_format
                pf.left_indent = Inches(base_indent + hanging)
                pf.first_line_indent = Inches(-hanging)
                pf.right_indent = Inches(0)
                pf.space_before = Pt(self.space_before_pt)
                pf.space_after = Pt(self.space_after_pt)
                pf.line_spacing_rule = WD_LINE_SPACING.SINGLE
                pf.keep_with_next = True
                p.alignment = WD_ALIGN_PARAGRAPH.LEFT

                r = p.add_run(f"{prefix} {display_text}")
                _set_run_font(
                    r,
                    font_name=self.font_name,
                    size_pt=size_pt,
                    bold=bool(lvl_cfg.get("bold", False)),
                    italic=bool(lvl_cfg.get("italic", False)),
                )

            elif block.block_type == "paragraph":
                p = doc.add_paragraph()
                self._apply_body_paragraph_format(p, align=WD_ALIGN_PARAGRAPH.JUSTIFY)
                r = p.add_run(block.text)
                _set_run_font(
                    r,
                    font_name=self.font_name,
                    size_pt=self.body_size,
                    bold=block.bold,
                    italic=block.italic,
                )

            elif block.block_type == "bullet_list":
                b_cfg = self.num_cfg["bullet_level_5"]
                sym = str(b_cfg.get("symbol", "-"))
                base_indent = float(b_cfg["left_indent_in"])
                hanging = float(b_cfg["hanging_indent_in"])
                for item in block.items:
                    p = doc.add_paragraph()
                    pf = p.paragraph_format
                    pf.left_indent = Inches(base_indent + hanging)
                    pf.first_line_indent = Inches(-hanging)
                    pf.right_indent = Inches(0)
                    pf.space_before = Pt(self.space_before_pt)
                    pf.space_after = Pt(self.space_after_pt)
                    pf.line_spacing_rule = WD_LINE_SPACING.SINGLE
                    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                    r = p.add_run(f"{sym} {item}")
                    _set_run_font(r, font_name=self.font_name, size_pt=self.body_size)

            elif block.block_type == "image" and block.image_path:
                img_file = Path(block.image_path)
                if img_file.exists():
                    p_img = doc.add_paragraph()
                    self._apply_body_paragraph_format(p_img, align=WD_ALIGN_PARAGRAPH.CENTER)
                    printable_w = self._printable_width_in(current_landscape)
                    p_img.add_run().add_picture(str(img_file), width=Inches(min(6.2, printable_w - 0.1)))
                    if block.image_caption:
                        p_cap = doc.add_paragraph()
                        self._apply_body_paragraph_format(p_cap, align=WD_ALIGN_PARAGRAPH.CENTER)
                        rc = p_cap.add_run(block.image_caption)
                        _set_run_font(rc, font_name=self.font_name, size_pt=11, italic=True)

            elif block.block_type == "signature_block":
                printable_w = self._printable_width_in(current_landscape)
                sig_cols = [round(printable_w / 3, 3)] * 3
                sig_cols[-1] = round(printable_w - sum(sig_cols[:-1]), 3)
                sig_tbl = doc.add_table(rows=2, cols=3)
                _set_table_fixed_width(sig_tbl, printable_w, sig_cols)
                _set_table_borders(sig_tbl, color_hex=self.banner_cfg["border_color_hex"], sz="4")
                titles = ["NGƯỜI SOẠN THẢO", "NGƯỜI XEM XÉT", "NGƯỜI PHÊ DUYỆT"]
                for idx_c, title in enumerate(titles):
                    c_top = sig_tbl.rows[0].cells[idx_c]
                    _set_cell_shading(c_top, self.banner_cfg["accent_fill_hex"])
                    p_t = c_top.paragraphs[0]
                    p_t.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    p_t.paragraph_format.space_before = Pt(3)
                    p_t.paragraph_format.space_after = Pt(3)
                    p_t.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
                    rt = p_t.add_run(title)
                    _set_run_font(rt, font_name=self.font_name, size_pt=10.5, bold=True)

                    c_bot = sig_tbl.rows[1].cells[idx_c]
                    p_b = c_bot.paragraphs[0]
                    p_b.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    p_b.paragraph_format.space_before = Pt(24)
                    p_b.paragraph_format.space_after = Pt(6)
                    p_b.paragraph_format.line_spacing_rule = WD_LINE_SPACING.SINGLE
                    rb = p_b.add_run("(Ký và ghi rõ họ tên)")
                    _set_run_font(rb, font_name=self.font_name, size_pt=9.5, italic=True)

        doc.save(str(out_path))
        return out_path


def audit_docx_xml_compliance(docx_path: str | Path, doc_code: str) -> list[QAIssue]:
    """Kiểm định ngược file .docx đã sinh ở mức XML: A4, lề, gutter, spacing, TCVN 6909:2001 và Banner."""
    cfg = load_yaml_config("formatting_tcvn6909.yaml")
    page_cfg = cfg["page_setup"]
    issues: list[QAIssue] = []
    doc = Document(str(docx_path))

    def _near(actual_emu: int | None, expected_in: float, tol: float = 0.03) -> bool:
        if actual_emu is None:
            return False
        actual_in = actual_emu / 914400.0
        return abs(actual_in - expected_in) <= tol

    # 1. Kiểm tra Page Setup & Banner Width của mọi Section
    for s_idx, sec in enumerate(doc.sections, start=1):
        is_land = sec.orientation == WD_ORIENT.LANDSCAPE
        exp_w = float(page_cfg["height_in"]) if is_land else float(page_cfg["width_in"])
        exp_h = float(page_cfg["width_in"]) if is_land else float(page_cfg["height_in"])

        if not (_near(sec.page_width, exp_w) and _near(sec.page_height, exp_h)):
            issues.append(
                QAIssue(
                    layer="docx_layout_xml",
                    severity="error",
                    doc_code=doc_code,
                    message=f"Section {s_idx} không đúng khổ giấy A4 ({exp_w} x {exp_h} in).",
                )
            )
        if not (
            _near(sec.top_margin, float(page_cfg["margin_top_in"]))
            and _near(sec.bottom_margin, float(page_cfg["margin_bottom_in"]))
            and _near(sec.left_margin, float(page_cfg["margin_left_in"]))
            and _near(sec.right_margin, float(page_cfg["margin_right_in"]))
            and _near(sec.gutter, 0.0, tol=0.01)
        ):
            issues.append(
                QAIssue(
                    layer="docx_layout_xml",
                    severity="error",
                    doc_code=doc_code,
                    message=f"Section {s_idx} sai thông số Margin/Gutter chuẩn (0.79/0.79/1.18/0.59, Gutter=0).",
                )
            )

        printable_in = exp_w - float(page_cfg["margin_left_in"]) - float(page_cfg["margin_right_in"])
        for area_name, container in (("Header", sec.header), ("Footer", sec.footer)):
            if not container.tables:
                issues.append(
                    QAIssue(
                        layer="docx_layout_xml",
                        severity="error",
                        doc_code=doc_code,
                        message=f"Section {s_idx} thiếu Banner bảng trong {area_name}.",
                    )
                )
            for tbl in container.tables:
                if tbl.alignment != WD_TABLE_ALIGNMENT.CENTER:
                    issues.append(
                        QAIssue(
                            layer="docx_layout_xml",
                            severity="error",
                            doc_code=doc_code,
                            message=f"Banner {area_name} ở Section {s_idx} chưa căn giữa.",
                        )
                    )
                tbl_w_el = tbl._tbl.tblPr.find(qn("w:tblW"))
                if tbl_w_el is not None:
                    w_in = int(tbl_w_el.get(qn("w:w"), "0")) / TWIPS_PER_INCH
                    if w_in > printable_in + 0.03:
                        issues.append(
                            QAIssue(
                                layer="docx_layout_xml",
                                severity="error",
                                doc_code=doc_code,
                                message=f"Banner {area_name} Section {s_idx} rộng {w_in:.2f} in vượt vùng in {printable_in:.2f} in (nguy cơ bị cắt trang).",
                            )
                        )

    # 2. Kiểm tra mã hóa TCVN 6909:2001 trên toàn bộ văn bản (Body + Table + Header + Footer)
    all_texts: list[str] = [p.text for p in doc.paragraphs if p.text]
    for tbl in doc.tables:
        for row in tbl.rows:
            for cell in row.cells:
                all_texts.append(cell.text)
    for sec in doc.sections:
        for container in (sec.header, sec.footer):
            for tbl in container.tables:
                for row in tbl.rows:
                    for cell in row.cells:
                        all_texts.append(cell.text)

    combined = "\n".join(all_texts)
    tcvn_res = validate_tcvn6909(combined)
    if not tcvn_res.valid:
        issues.append(
            QAIssue(
                layer="tcvn6909_charset",
                severity="error",
                doc_code=doc_code,
                message=f"Phát hiện ký tự ngoài chuẩn TCVN 6909:2001 (NFC): {tcvn_res.invalid_codepoints[:5]}",
                suggestion="Chạy lại normalize_tcvn6909() trước khi kết xuất.",
            )
        )

    return issues
