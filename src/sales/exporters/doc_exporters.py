"""Non-blocking Sales exporters (MD, HTML, DOCX, optional lazy PPTX, 3 SVG charts & PDCA QC 8/8)."""

from __future__ import annotations

import asyncio
import html
import logging
from pathlib import Path
from typing import Any

from docx import Document
from docx.shared import Inches, Pt

from src.sales.exporters.methodology_charts import generate_methodology_charts
from src.sales.exporters.tcvn6909 import normalize_nfc, run_pdca_qc_gate
from src.sales.schemas import (
    IndustryAnalysis,
    MethodologyRoadmap,
    NormalizedCustomerProfile,
    ProductCodeScanResult,
    QCGateReport,
    QuotationProposal,
    SlideDeckProposal,
)

logger = logging.getLogger("iso_agent.sales_exporters")


def _fmt_money(v: int) -> str:
    return f"{int(v):,}".replace(",", ".") + " VND"


def build_proposal_markdown(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    codes: ProductCodeScanResult,
    roadmap: MethodologyRoadmap,
    quotation: QuotationProposal,
) -> str:
    stds = ", ".join(analysis.recommended_standards)
    lines = [
        f"# Đề Xuất Tư Vấn & Báo Giá {stds} — {profile.company_name}",
        "",
        "## A. Thông Tin Khách Hàng & Phạm Vi",
        f"- **Tên đơn vị:** {profile.company_name}",
        f"- **Mã số thuế:** {profile.tax_code or 'Đang cập nhật'}",
        f"- **Phân hạng:** {analysis.scale.scale_label_vi} ({analysis.scale.scale_basis})",
        f"- **Nhóm ngành:** {analysis.primary_group_name_vi}",
        f"- **Mã HS / VSIC / IAF EA:** {', '.join(codes.primary_hs_codes)} | VSIC: {', '.join(codes.primary_vsic_codes)} | IAF: {', '.join(codes.primary_iaf_ea_codes)}",
        "",
        "## B. Lộ Trình Phương Pháp Luận PDCA",
        f"{roadmap.summary_vi}",
        "",
        "| Giai đoạn | Nội dung triển khai | Thời lượng |",
        "| :--- | :--- | :---: |",
    ]
    for st in roadmap.stages:
        lines.append(f"| {st.stage_code} | {st.title_vi} | {st.duration_weeks} tuần |")
    lines.extend([
        "",
        "## C. Dự Toán Báo Giá (Phương Án 1 — Chuyên Sâu)",
        "",
        "| Hạng mục dịch vụ | Số lượng / Manday | Thành tiền (VND) |",
        "| :--- | :---: | ---: |",
    ])
    for it in quotation.option_1_items:
        lines.append(f"| {it.service_name} | {it.quantity:g} | {_fmt_money(it.line_total)} |")
    lines.extend([
        "",
        f"- **Tổng cộng Phương án 1 (đã gồm VAT):** {_fmt_money(quotation.option_1_totals.grand_total_vnd)}",
        f"- **Tổng cộng Phương án 2 (đã gồm VAT):** {_fmt_money(quotation.option_2_totals.grand_total_vnd)}",
        "",
        "## D. Lưu Ý Pháp Lý & Giả Định",
        *[f"- {a}" for a in quotation.assumptions_vi],
        "",
        "## E. Thông Tin Liên Hệ",
        f"- **Phụ trách:** {profile.sales_rep.full_name} — {profile.sales_rep.phone} — {profile.sales_rep.email}",
    ])
    return normalize_nfc("\n".join(lines)) + "\n"


def build_proposal_html(title: str, md_text: str, svgs: dict[str, str]) -> str:
    body_html = html.escape(md_text).replace("\n", "<br/>\n")
    charts_html = "\n".join(f'<div class="chart">{svg}</div>' for svg in svgs.values())
    doc = (
        "<!doctype html><html lang='vi'><head><meta charset='utf-8'/>"
        f"<title>{html.escape(title)}</title>"
        "<style>"
        "@page { size: A4 portrait; margin: 0.79in 0.59in 0.79in 1.18in; }"
        "body { font-family: 'Times New Roman', serif; font-size: 13pt; line-height: 1.25; color: #0f172a; }"
        ".chart { margin: 12px 0; text-align: center; }"
        "</style></head><body>"
        f"<div>{body_html}</div>{charts_html}</body></html>"
    )
    return normalize_nfc(doc)


def write_proposal_docx(
    out_path: Path,
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    roadmap: MethodologyRoadmap,
    quotation: QuotationProposal,
) -> Path:
    doc = Document()
    sec = doc.sections[0]
    sec.page_width = Inches(8.27)
    sec.page_height = Inches(11.69)
    sec.top_margin = Inches(0.79)
    sec.bottom_margin = Inches(0.79)
    sec.left_margin = Inches(1.18)
    sec.right_margin = Inches(0.59)
    sec.gutter = Inches(0.0)

    def _add_p(text: str, bold: bool = False, size_pt: int = 13) -> None:
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(6)
        p.paragraph_format.space_after = Pt(6)
        p.paragraph_format.line_spacing = 1.0
        p.paragraph_format.left_indent = Inches(0)
        p.paragraph_format.right_indent = Inches(0)
        run = p.add_run(normalize_nfc(text))
        run.bold = bold
        run.font.name = "Times New Roman"
        run.font.size = Pt(size_pt)

    _add_p(f"ĐỀ XUẤT TƯ VẤN & BÁO GIÁ — {profile.company_name}", bold=True, size_pt=14)
    _add_p("A. Thông tin khách hàng & phạm vi", bold=True)
    _add_p(f"Khách hàng: {profile.company_name} | MST: {profile.tax_code or 'Đang cập nhật'}")
    _add_p(f"Phân hạng: {analysis.scale.scale_label_vi} ({analysis.scale.scale_basis})")
    _add_p("B. Lộ trình phương pháp luận PDCA", bold=True)
    _add_p(roadmap.summary_vi)
    _add_p("C. Dự toán chi phí Phương án 1", bold=True)

    tbl = doc.add_table(rows=1, cols=3)
    hdr = tbl.rows[0].cells
    hdr[0].text, hdr[1].text, hdr[2].text = "Hạng mục dịch vụ", "SL / MD", "Thành tiền"
    for it in quotation.option_1_items:
        row = tbl.add_row().cells
        row[0].text = normalize_nfc(it.service_name)
        row[1].text = f"{it.quantity:g}"
        row[2].text = _fmt_money(it.line_total)

    _add_p(f"Tổng cộng Phương án 1 (gồm VAT): {_fmt_money(quotation.option_1_totals.grand_total_vnd)}", bold=True)
    _add_p(f"Tổng cộng Phương án 2 (gồm VAT): {_fmt_money(quotation.option_2_totals.grand_total_vnd)}", bold=True)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(out_path))
    return out_path


def write_proposal_pptx_lazy(out_path: Path, deck: SlideDeckProposal) -> tuple[bool, str]:
    """Lazy-import python-pptx so Vercel core bundle stays < 120 MB."""
    try:
        from pptx import Presentation  # type: ignore[import-untyped]
    except ImportError:
        return False, "Chưa cài gói optional `[sales]` (`python-pptx`) — đã bỏ qua tệp PPTX và giữ đủ MD/HTML/DOCX/SVG."

    prs = Presentation()
    layout = prs.slide_layouts[1]
    for sl in deck.slides:
        slide = prs.slides.add_slide(layout)
        slide.shapes.title.text = normalize_nfc(sl.title)
        tf = slide.placeholders[1].text_frame
        tf.clear()
        for idx, bullet in enumerate(sl.bullets):
            p = tf.paragraphs[0] if idx == 0 else tf.add_paragraph()
            p.text = normalize_nfc(bullet)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    prs.save(str(out_path))
    return True, ""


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
    """Export requested Sales artifacts (up to 8 files) + run 8-criterion PDCA QC Gate."""
    wanted = {f.lower().strip() for f in (formats or ["md", "html", "docx", "pptx", "charts"])}
    out_dir.mkdir(parents=True, exist_ok=True)
    exported: dict[str, str] = {}
    warnings: list[str] = []

    chart_paths, svgs = ({}, {})
    if "charts" in wanted or "html" in wanted:
        chart_paths, svgs = generate_methodology_charts(
            out_dir, company_name=profile.company_name, roadmap=roadmap, quotation=quotation
        )
        if "charts" in wanted:
            exported.update(chart_paths)

    md_text = build_proposal_markdown(profile, analysis, codes, roadmap, quotation)
    if "md" in wanted:
        md_path = out_dir / "proposal.md"
        md_path.write_text(md_text, encoding="utf-8")
        exported["md"] = str(md_path)

    html_text: str | None = None
    if "html" in wanted:
        html_text = build_proposal_html(deck.deck_title, md_text, svgs)
        html_path = out_dir / "proposal.html"
        html_path.write_text(html_text, encoding="utf-8")
        exported["html"] = str(html_path)

    docx_path: Path | None = None
    if "docx" in wanted:
        docx_path = write_proposal_docx(out_dir / "proposal.docx", profile, analysis, roadmap, quotation)
        exported["docx"] = str(docx_path)

    if "pptx" in wanted:
        pptx_path = out_dir / "proposal_deck.pptx"
        ok_pptx, warn_pptx = write_proposal_pptx_lazy(pptx_path, deck)
        if ok_pptx:
            exported["pptx"] = str(pptx_path)
        elif warn_pptx:
            warnings.append(warn_pptx)

    qc_report = run_pdca_qc_gate(md_text, html_text=html_text, docx_path=docx_path)
    qc_path = out_dir / "qc_report.json"
    qc_path.write_text(qc_report.model_dump_json(indent=2), encoding="utf-8")
    exported["qc_report"] = str(qc_path)
    return exported, warnings, qc_report


async def async_export_sales_bundle(
    out_dir: Path,
    **kwargs: Any,
) -> tuple[dict[str, str], list[str], QCGateReport]:
    return await asyncio.to_thread(export_sales_bundle, out_dir, **kwargs)
