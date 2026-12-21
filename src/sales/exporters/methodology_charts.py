"""Generate 3 methodology SVG charts (+ optional PNG via lazy Pillow import)."""

from __future__ import annotations

import html
import logging
from pathlib import Path

from src.sales.schemas import MethodologyRoadmap, QuotationProposal

logger = logging.getLogger("iso_agent.sales_charts")


def _pdca_svg(company_name: str) -> str:
    cname = html.escape(company_name[:42])
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 280" width="640" height="280">'
        '<rect width="640" height="280" fill="#f8fafc" rx="12"/>'
        f'<text x="320" y="34" text-anchor="middle" font-family="Arial" font-size="16" font-weight="bold" fill="#0f172a">Chu trình PDCA — {cname}</text>'
        '<rect x="60" y="70" width="230" height="72" rx="10" fill="#1d4ed8"/>'
        '<text x="175" y="102" text-anchor="middle" font-family="Arial" font-size="14" font-weight="bold" fill="#fff">PLAN (P1–P2)</text>'
        '<text x="175" y="124" text-anchor="middle" font-family="Arial" font-size="11" fill="#dbeafe">Khảo sát &amp; Xây dựng tài liệu</text>'
        '<rect x="350" y="70" width="230" height="72" rx="10" fill="#0f766e"/>'
        '<text x="465" y="102" text-anchor="middle" font-family="Arial" font-size="14" font-weight="bold" fill="#fff">DO (D1)</text>'
        '<text x="465" y="124" text-anchor="middle" font-family="Arial" font-size="11" fill="#ccfbf1">Áp dụng &amp; Lưu hồ sơ</text>'
        '<rect x="350" y="172" width="230" height="72" rx="10" fill="#b45309"/>'
        '<text x="465" y="204" text-anchor="middle" font-family="Arial" font-size="14" font-weight="bold" fill="#fff">CHECK (C1)</text>'
        '<text x="465" y="226" text-anchor="middle" font-family="Arial" font-size="11" fill="#fef3c7">Đánh giá nội bộ &amp; Xem xét LĐ</text>'
        '<rect x="60" y="172" width="230" height="72" rx="10" fill="#7c3aed"/>'
        '<text x="175" y="204" text-anchor="middle" font-family="Arial" font-size="14" font-weight="bold" fill="#fff">ACT (A1)</text>'
        '<text x="175" y="226" text-anchor="middle" font-family="Arial" font-size="11" fill="#ede9fe">Khắc phục &amp; Chứng nhận</text>'
        '</svg>'
    )


def _gantt_svg(roadmap: MethodologyRoadmap) -> str:
    total = max(1, roadmap.total_weeks)
    bars: list[str] = []
    cur_x = 180.0
    scale = 410.0 / float(total)
    colors = ["#1d4ed8", "#2563eb", "#0f766e", "#d97706", "#7c3aed"]
    for i, st in enumerate(roadmap.stages):
        y = 70 + i * 38
        w = max(28.0, st.duration_weeks * scale)
        col = colors[i % len(colors)]
        lbl = html.escape(f"{st.stage_code}: {st.duration_weeks} tuần")
        bars.append(f'<text x="24" y="{y + 18}" font-family="Arial" font-size="11" fill="#1e293b">{lbl}</text>')
        bars.append(f'<rect x="{cur_x:.1f}" y="{y}" width="{w:.1f}" height="24" rx="6" fill="{col}"/>')
        cur_x += w * 0.8
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 280" width="640" height="280">'
        '<rect width="640" height="280" fill="#f8fafc" rx="12"/>'
        f'<text x="320" y="34" text-anchor="middle" font-family="Arial" font-size="16" font-weight="bold" fill="#0f172a">Lộ trình Gantt ({roadmap.total_weeks} tuần)</text>'
        + "".join(bars)
        + "</svg>"
    )


def _cost_svg(quotation: QuotationProposal) -> str:
    v1 = max(1, quotation.option_1_totals.grand_total_vnd)
    v2 = max(1, quotation.option_2_totals.grand_total_vnd)
    vmax = float(max(v1, v2))
    h1 = int(140 * (v1 / vmax))
    h2 = int(140 * (v2 / vmax))
    l1 = f"{v1:,.0f}".replace(",", ".") + " VND"
    l2 = f"{v2:,.0f}".replace(",", ".") + " VND"
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 640 280" width="640" height="280">'
        '<rect width="640" height="280" fill="#f8fafc" rx="12"/>'
        '<text x="320" y="34" text-anchor="middle" font-family="Arial" font-size="16" font-weight="bold" fill="#0f172a">So sánh Tổng Chi Phí (đã gồm VAT)</text>'
        f'<rect x="160" y="{210 - h1}" width="110" height="{h1}" rx="6" fill="#1d4ed8"/>'
        f'<text x="215" y="{202 - h1}" text-anchor="middle" font-family="Arial" font-size="11" fill="#0f172a">{l1}</text>'
        '<text x="215" y="232" text-anchor="middle" font-family="Arial" font-size="12" font-weight="bold" fill="#1e293b">Phương án 1</text>'
        f'<rect x="370" y="{210 - h2}" width="110" height="{h2}" rx="6" fill="#0f766e"/>'
        f'<text x="425" y="{202 - h2}" text-anchor="middle" font-family="Arial" font-size="11" fill="#0f172a">{l2}</text>'
        '<text x="425" y="232" text-anchor="middle" font-family="Arial" font-size="12" font-weight="bold" fill="#1e293b">Phương án 2</text>'
        '</svg>'
    )


def generate_methodology_charts(
    out_dir: Path,
    *,
    company_name: str,
    roadmap: MethodologyRoadmap,
    quotation: QuotationProposal,
) -> tuple[dict[str, str], dict[str, str]]:
    """Write 3 SVG chart files and return (file_paths_map, svg_markup_map)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    svgs = {
        "chart_pdca": _pdca_svg(company_name),
        "chart_gantt": _gantt_svg(roadmap),
        "chart_cost": _cost_svg(quotation),
    }
    paths: dict[str, str] = {}
    for key, markup in svgs.items():
        fp = out_dir / f"{key}.svg"
        fp.write_text(markup, encoding="utf-8")
        paths[key] = str(fp)
    return paths, svgs
