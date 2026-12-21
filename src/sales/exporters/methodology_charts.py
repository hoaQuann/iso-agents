"""Generate 3 visual methodology charts (SVG for HTML/previews & 300-DPI PNG via lazy Pillow for DOCX/PPTX)."""

from __future__ import annotations

import html
import io
import logging
from pathlib import Path
from typing import Any

from src.sales.exporters.tcvn6909 import normalize_nfc
from src.sales.pricing_calculator import load_pricing_catalog
from src.sales.schemas import (
    DeploymentOption,
    IndustryAnalysis,
    MethodologyRoadmap,
    NormalizedCustomerProfile,
    QuotationProposal,
    ScaleClassification,
    ScaleTier,
)

logger = logging.getLogger("iso_agent.sales_charts")

# ISOCERT corporate palette
C_NAVY = "#0B3D91"
C_NAVY_BG = "#EFF6FF"
C_TEAL = "#0F766E"
C_TEAL_BG = "#F0FDFA"
C_AMBER = "#B45309"
C_AMBER_BG = "#FFFBEB"
C_GREEN = "#047857"
C_GREEN_BG = "#ECFDF5"
C_RED = "#B91C1C"
C_RED_BG = "#FEF2F2"
C_SLATE = "#1E293B"
C_MUTED = "#475569"
C_BORDER = "#CBD5E1"
C_LIGHT = "#F8FAFC"

_PIL_WARNED = False


def _get_pil() -> tuple[Any, Any, Any] | None:
    """Lazy-import Pillow so missing optional dependency degrades gracefully."""
    global _PIL_WARNED
    try:
        from PIL import Image, ImageDraw, ImageFont  # type: ignore[import-untyped]

        return Image, ImageDraw, ImageFont
    except ImportError:
        if not _PIL_WARNED:
            logger.warning("Chưa cài gói optional `pillow` — bỏ qua xuất biểu đồ PNG 300-DPI (vẫn xuất đủ SVG).")
            _PIL_WARNED = True
        return None


def _load_pil_font(image_font_cls: Any, size: int, bold: bool = False) -> Any:
    candidates = (
        [
            r"C:\Windows\Fonts\segoeuib.ttf",
            r"C:\Windows\Fonts\arialbd.ttf",
            r"C:\Windows\Fonts\tahomabd.ttf",
            r"C:\Windows\Fonts\timesbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
        if bold
        else [
            r"C:\Windows\Fonts\segoeui.ttf",
            r"C:\Windows\Fonts\arial.ttf",
            r"C:\Windows\Fonts\tahoma.ttf",
            r"C:\Windows\Fonts\times.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    )
    for path in candidates:
        if Path(path).exists():
            try:
                return image_font_cls.truetype(path, size=size)
            except Exception:
                continue
    return image_font_cls.load_default()


def _fmt_md_vi(v: float) -> str:
    return f"{v:g}".replace(".", ",")


def _fmt_duration_str(val: Any) -> str:
    if isinstance(val, int):
        return f"{val} tuần"
    txt = str(val or "").strip()
    return txt or "8 – 12 tuần"


def _scale_display_name(analysis: IndustryAnalysis) -> str:
    return analysis.scale.scale_label_vi or analysis.scale.scale_tier.value


def _selected_standards(analysis: IndustryAnalysis, roadmap: MethodologyRoadmap) -> list[str]:
    stds = roadmap.selected_standards or analysis.recommended_standards
    return list(stds) if stds else ["ISO 9001:2015"]


def _extract_mandays_breakdown(
    analysis: IndustryAnalysis,
    pricing_data: dict[str, Any] | None = None,
) -> list[tuple[str, float, str]]:
    """Read mandays allocation for customer's scale tier from pricing_catalog.yaml."""
    defaults = {
        "SMALL": (2.0, 1.0, 2.0, 1.0),
        "SMALL_TO_MEDIUM": (3.0, 1.5, 2.0, 1.5),
        "MEDIUM_TO_LARGE": (4.0, 2.0, 4.0, 2.0),
        "LARGE": (5.0, 3.0, 4.0, 3.0),
    }
    tier_code = analysis.scale.scale_tier.value
    d1, d2, d3, d4 = defaults.get(tier_code, (2.0, 1.0, 2.0, 1.0))

    pdata = pricing_data if pricing_data is not None else load_pricing_catalog()
    sched = (pdata or {}).get("base_training_schedule", {}).get(tier_code, {})
    bd = sched.get("training_mandays_breakdown", {})
    m1 = float(bd.get("process_building_training", d1))
    m2 = float(bd.get("awareness_training", d2))
    m3 = float(bd.get("implementation_training", d3))
    m4 = float(bd.get("internal_audit_training", d4))

    is_agri = analysis.primary_group_key == "nong_nghiep"
    lbl4 = "Tập huấn Nông nghiệp / ĐGNB" if is_agri else "Đào tạo Đánh giá nội bộ (ĐGNB)"
    return [
        ("Xây dựng quy trình & Tài liệu", m1, C_NAVY),
        ("Đào tạo Nhận thức chung (CC)", m2, "#2563EB"),
        ("Cố vấn Áp dụng thực tế", m3, C_TEAL),
        (lbl4, m4, C_AMBER),
    ]


# ==============================================================================
# 1. SVG CHARTS (WEB PREVIEW & PRINTABLE A4 HTML)
# ==============================================================================
def build_roadmap_flow_svg(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    roadmap: MethodologyRoadmap,
) -> str:
    """Hình 1: Lưu đồ Lộ trình Triển khai 04 Giai đoạn (PA1 / PA2 / So sánh & cảnh báo thử nghiệm)."""
    opt = roadmap.selected_option
    opt_tag = {
        DeploymentOption.OPTION_1_INTENSIVE: "Phương án 1 — Chuyên sâu (08 bước)",
        DeploymentOption.OPTION_2_BASIC: "Phương án 2 — Cơ bản (05 bước tinh gọn)",
        DeploymentOption.COMPARE_BOTH: "So sánh PA1 (08 bước) & PA2 (05 bước)",
    }.get(opt, "So sánh PA1 (08 bước) & PA2 (05 bước)")
    stds_short = " / ".join(_selected_standards(analysis, roadmap)[:3])
    if len(stds_short) > 62:
        stds_short = stds_short[:59] + "..."

    pa1_steps = [
        "a. Khảo sát & Kiện toàn tài liệu",
        "b. Đào tạo Nhận thức & Ban ISO",
        "c. Xây dựng & Ban hành quy trình",
        "d. Cố vấn áp dụng thực tế",
        "e. Đào tạo ĐGNB & Tiền đánh giá",
    ]
    pa2_steps = [
        "1. Khảo sát & Kiện toàn tài liệu",
        "2. Lập Ban ISO quy mô nhỏ",
        "3. Xây dựng & Ban hành quy trình",
        "4. Hướng dẫn áp dụng thực tế",
        "• Không gồm Nhận thức & ĐGNB riêng",
    ]

    phases = [
        (
            "GIAI ĐOẠN I",
            "Khảo sát & Chuẩn bị",
            "Tuần 1 – 2",
            C_NAVY,
            C_NAVY_BG,
            [
                "• Tiếp nhận hồ sơ & phạm vi",
                "• Khảo sát Online / Hiện trường",
                "• Báo cáo hiện trạng tài liệu",
                "• Thành lập Ban ISO triển khai",
            ],
        ),
        (
            "GIAI ĐOẠN II",
            "Đào tạo & Áp dụng thực tế",
            "Tuần 3 – 9",
            C_TEAL,
            C_TEAL_BG,
            pa2_steps if opt == DeploymentOption.OPTION_2_BASIC else pa1_steps,
        ),
        (
            "GIAI ĐOẠN III",
            "Đánh giá & Cấp GCN (3 năm)",
            "Tuần 10 – 12",
            C_AMBER,
            C_AMBER_BG,
            [
                "• Đăng ký & Đánh giá GĐ 1",
                "• Đánh giá hiện trường GĐ 2",
                "• Khắc phục NC & Thẩm xét",
                "• Duyệt Demo & Trao GCN 03 năm",
            ],
        ),
        (
            "GIAI ĐOẠN IV",
            "Giám sát & Tái chứng nhận",
            "Tháng 12 – 36",
            C_GREEN,
            C_GREEN_BG,
            [
                "• Giám sát định kỳ Năm 2 (≤12T)",
                "• Giám sát định kỳ Năm 3 (≤24T)",
                "• Cải tiến liên tục PDCA",
                "• Nhắc Tái chứng nhận (trước 2T)",
            ],
        ),
    ]

    card_w = 212
    gap = 26
    start_x = 18
    top_y = 66
    card_h = 195

    cards_svg: list[str] = []
    for idx, (tag, title, dur, col, bg, bullets) in enumerate(phases):
        x = start_x + idx * (card_w + gap)
        if idx > 0:
            ax1 = x - gap + 3
            ax2 = x - 5
            ay = top_y + card_h // 2
            cards_svg.append(
                f'<line x1="{ax1}" y1="{ay}" x2="{ax2}" y2="{ay}" stroke="{C_NAVY}" stroke-width="2.5"/>'
                f'<polygon points="{ax2},{ay-6} {ax2+8},{ay} {ax2},{ay+6}" fill="{C_NAVY}"/>'
            )

        b_svg = []
        for b_idx, btxt in enumerate(bullets):
            by = top_y + 78 + b_idx * 22
            b_svg.append(
                f'<text x="{x + 12}" y="{by}" font-size="11.5" fill="{C_SLATE}">{html.escape(btxt)}</text>'
            )

        cards_svg.append(
            f'<rect x="{x}" y="{top_y}" width="{card_w}" height="{card_h}" rx="10" fill="{bg}" stroke="{col}" stroke-width="1.8"/>'
            f'<rect x="{x}" y="{top_y}" width="{card_w}" height="52" rx="10" fill="{col}"/>'
            f'<rect x="{x}" y="{top_y + 40}" width="{card_w}" height="12" fill="{col}"/>'
            f'<text x="{x + 12}" y="{top_y + 20}" font-size="10.5" font-weight="700" fill="#E2E8F0">{html.escape(tag)}  •  {html.escape(dur)}</text>'
            f'<text x="{x + 12}" y="{top_y + 40}" font-size="13" font-weight="700" fill="#FFFFFF">{html.escape(title)}</text>'
            + "".join(b_svg)
        )

    banner_y = top_y + card_h + 16
    extra_banners = ""
    if opt == DeploymentOption.COMPARE_BOTH:
        extra_banners += (
            f'<rect x="18" y="{banner_y}" width="924" height="32" rx="6" fill="#EFF6FF" stroke="#93C5FD" stroke-width="1"/>'
            f'<text x="30" y="{banner_y + 20}" font-size="11.5" font-weight="600" fill="{C_NAVY}">'
            'So sánh nhanh: PA1 Chuyên sâu (08 bước) bao gồm thêm Đào tạo Nhận thức chung (cấp CC) &amp; Đánh giá nội bộ (cấp CC); PA2 Cơ bản (05 bước) tinh gọn cho DN nhỏ.'
            '</text>'
        )
        banner_y += 38

    if analysis.requires_product_testing:
        extra_banners += (
            f'<rect x="18" y="{banner_y}" width="924" height="32" rx="6" fill="{C_RED_BG}" stroke="#FCA5A5" stroke-width="1.2"/>'
            f'<text x="30" y="{banner_y + 20}" font-size="11.5" font-weight="700" fill="{C_RED}">'
            'LƯU Ý THỰC PHẨM / NÔNG SẢN: Bắt buộc gửi mẫu thử nghiệm độc lập (ISO/IEC 17025) tại Giai đoạn II — tách biệt với tiến độ &amp; chi phí tư vấn/chứng nhận.'
            '</text>'
        )
        banner_y += 38

    h_total = max(290, banner_y + 12)
    scale_name = _scale_display_name(analysis)
    svg = f"""<figure class="chart-figure">
<svg viewBox="0 0 960 {h_total}" xmlns="http://www.w3.org/2000/svg" style="width:100%;height:auto;font-family:'Segoe UI',Arial,sans-serif;background:#FFFFFF;border:1px solid #CBD5E1;border-radius:10px;">
  <rect x="0" y="0" width="960" height="50" rx="10" fill="#F8FAFC"/>
  <line x1="0" y1="50" x2="960" y2="50" stroke="#E2E8F0" stroke-width="1.2"/>
  <text x="20" y="24" font-size="14.5" font-weight="700" fill="{C_NAVY}">LƯU ĐỒ LỘ TRÌNH TRIỂN KHAI TỔNG THỂ — {html.escape(stds_short)}</text>
  <text x="20" y="42" font-size="11.5" fill="{C_MUTED}">Khách hàng: {html.escape(profile.company_name[:55])}  |  Quy mô: {html.escape(scale_name)}  |  {html.escape(opt_tag)}</text>
  {''.join(cards_svg)}
  {extra_banners}
</svg>
<figcaption>Hình 1. Lưu đồ trực quan 04 Giai đoạn triển khai đào tạo, xây dựng hệ thống và chứng nhận (Chu kỳ 03 năm).</figcaption>
</figure>"""
    return normalize_nfc(svg)


def build_mandays_and_independence_svg(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    pricing_data: dict[str, Any] | None = None,
) -> str:
    """Hình 2: Cơ cấu phân bổ Mandays Đào tạo theo quy mô & Sơ đồ Độc lập 03 Bên (ISO/IEC 17021-1)."""
    bars = _extract_mandays_breakdown(analysis, pricing_data)
    total_md = sum(m for _, m, _ in bars) or 1.0
    max_md = max(m for _, m, _ in bars) or 1.0
    scale_name = _scale_display_name(analysis)

    bars_svg: list[str] = [
        f'<rect x="18" y="64" width="462" height="232" rx="10" fill="#F8FAFC" stroke="{C_BORDER}" stroke-width="1.2"/>'
        f'<text x="34" y="88" font-size="13" font-weight="700" fill="{C_NAVY}">Phân bổ Thời lượng Đào tạo PA1 (Tổng {_fmt_md_vi(total_md)} mandays)</text>'
        f'<text x="34" y="106" font-size="11" fill="{C_MUTED}">Quy mô áp dụng: {html.escape(scale_name)}</text>'
    ]
    bar_max_w = 240
    for idx, (lbl, val, col) in enumerate(bars):
        y = 128 + idx * 38
        pct = int(round((val / total_md) * 100))
        bw = max(16, int(round((val / max_md) * bar_max_w)))
        bars_svg.append(
            f'<text x="34" y="{y + 13}" font-size="11.5" font-weight="600" fill="{C_SLATE}">{html.escape(lbl)}</text>'
            f'<rect x="34" y="{y + 19}" width="{bar_max_w}" height="12" rx="6" fill="#E2E8F0"/>'
            f'<rect x="34" y="{y + 19}" width="{bw}" height="12" rx="6" fill="{col}"/>'
            f'<text x="{34 + bar_max_w + 12}" y="{y + 29}" font-size="11.5" font-weight="700" fill="{col}">{_fmt_md_vi(val)} manday ({pct}%)</text>'
        )

    ind_svg = (
        f'<rect x="500" y="64" width="442" height="232" rx="10" fill="#FFFFFF" stroke="{C_BORDER}" stroke-width="1.2"/>'
        f'<text x="516" y="88" font-size="13" font-weight="700" fill="{C_NAVY}">Mô hình Phân tách Độc lập 03 Bên (ISO/IEC 17021-1)</text>'
        f'<text x="516" y="106" font-size="11" fill="{C_MUTED}">Bảo đảm khách quan tuyệt đối giữa Đào tạo và Đánh giá Chứng nhận</text>'
        f'<rect x="516" y="120" width="184" height="74" rx="8" fill="{C_TEAL_BG}" stroke="{C_TEAL}" stroke-width="1.6"/>'
        f'<text x="526" y="139" font-size="11.5" font-weight="700" fill="{C_TEAL}">1. BỘ PHẬN ĐÀO TẠO</text>'
        f'<text x="526" y="156" font-size="10.5" fill="{C_SLATE}">• Khảo sát &amp; Nhận thức chung</text>'
        f'<text x="526" y="171" font-size="10.5" fill="{C_SLATE}">• Hướng dẫn xây dựng quy trình</text>'
        f'<text x="526" y="186" font-size="10.5" fill="{C_SLATE}">• Cố vấn áp dụng &amp; ĐGNB</text>'
        f'<line x1="721" y1="118" x2="721" y2="196" stroke="{C_RED}" stroke-width="2" stroke-dasharray="5,4"/>'
        f'<rect x="699" y="147" width="44" height="18" rx="4" fill="{C_RED}"/>'
        f'<text x="721" y="159" text-anchor="middle" font-size="9.5" font-weight="700" fill="#FFFFFF">ĐỘC LẬP</text>'
        f'<rect x="744" y="120" width="184" height="74" rx="8" fill="{C_AMBER_BG}" stroke="{C_AMBER}" stroke-width="1.6"/>'
        f'<text x="754" y="139" font-size="11.5" font-weight="700" fill="{C_AMBER}">3. ĐOÀN ĐÁNH GIÁ</text>'
        f'<text x="754" y="156" font-size="10.5" fill="{C_SLATE}">• Đánh giá GĐ 1 &amp; GĐ 2</text>'
        f'<text x="754" y="171" font-size="10.5" fill="{C_SLATE}">• Thẩm xét độc lập &amp; Cấp GCN</text>'
        f'<text x="754" y="186" font-size="10.5" fill="{C_SLATE}">• Giám sát định kỳ 03 năm</text>'
        f'<rect x="546" y="214" width="350" height="68" rx="8" fill="{C_NAVY_BG}" stroke="{C_NAVY}" stroke-width="1.8"/>'
        f'<text x="721" y="234" text-anchor="middle" font-size="12" font-weight="700" fill="{C_NAVY}">2. DOANH NGHIỆP &amp; BAN ISO KHÁCH HÀNG</text>'
        f'<text x="721" y="252" text-anchor="middle" font-size="10.8" fill="{C_SLATE}">Phê duyệt ban hành tài liệu • Vận hành thực tế tại hiện trường</text>'
        f'<text x="721" y="268" text-anchor="middle" font-size="10.8" fill="{C_SLATE}">Chủ trì khắc phục NC • Gửi mẫu thử nghiệm bên thứ 3 (nếu có)</text>'
        f'<line x1="608" y1="194" x2="608" y2="212" stroke="{C_TEAL}" stroke-width="2"/>'
        f'<polygon points="603,207 608,214 613,207" fill="{C_TEAL}"/>'
        f'<line x1="836" y1="194" x2="836" y2="212" stroke="{C_AMBER}" stroke-width="2"/>'
        f'<polygon points="831,207 836,214 841,207" fill="{C_AMBER}"/>'
    )

    svg = f"""<figure class="chart-figure">
<svg viewBox="0 0 960 314" xmlns="http://www.w3.org/2000/svg" style="width:100%;height:auto;font-family:'Segoe UI',Arial,sans-serif;background:#FFFFFF;border:1px solid #CBD5E1;border-radius:10px;">
  <rect x="0" y="0" width="960" height="50" rx="10" fill="#F8FAFC"/>
  <line x1="0" y1="50" x2="960" y2="50" stroke="#E2E8F0" stroke-width="1.2"/>
  <text x="20" y="24" font-size="14.5" font-weight="700" fill="{C_NAVY}">CƠ CẤU MANDAYS ĐÀO TẠO &amp; KIẾN TRÚC PHÂN TÁCH ĐỘC LẬP 03 BÊN</text>
  <text x="20" y="42" font-size="11.5" fill="{C_MUTED}">Cơ sở nguồn lực đào tạo theo quy mô ({html.escape(scale_name)}) &amp; cam kết tính khách quan chứng nhận</text>
  {''.join(bars_svg)}
  {ind_svg}
</svg>
<figcaption>Hình 2. Phân bổ thời lượng đào tạo theo quy mô và mô hình đảm bảo tính độc lập khách quan theo ISO/IEC 17021-1 / ISO/IEC 17065.</figcaption>
</figure>"""
    return normalize_nfc(svg)


def build_gantt_36m_svg(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    roadmap: MethodologyRoadmap,
) -> str:
    """Hình 3: Biểu đồ Gantt Tiến độ Trực quan Chu kỳ 36 Tháng (tối ưu cho trang Landscape D)."""
    is_pa2_only = roadmap.selected_option == DeploymentOption.OPTION_2_BASIC
    rows: list[tuple[str, int, int, str, str]] = [
        ("1. Khảo sát & Kiện toàn hệ thống tài liệu", 0, 2, C_NAVY, "Tuần 1–2"),
    ]
    if not is_pa2_only:
        rows.append(("2. Đào tạo Nhận thức chung & Lập Ban ISO", 1, 2, "#2563EB", "Tuần 2–3"))
    else:
        rows.append(("2. Thành lập Ban ISO quy mô nhỏ (PA2)", 1, 1, "#2563EB", "Tuần 2"))
    rows.extend(
        [
            ("3. Đào tạo xây dựng & Ban hành bộ tài liệu", 2, 3, C_TEAL, "Tuần 3–5"),
            ("4. Phối hợp áp dụng thực tế tại hiện trường", 4, 4, "#0D9488", "Tuần 5–8"),
        ]
    )
    if analysis.requires_product_testing:
        rows.append(("4B. Gửi mẫu thử nghiệm ISO/IEC 17025 (Bên thứ 3*)", 5, 3, C_RED, "Song song T6–8"))
    if not is_pa2_only:
        rows.append(("5. Đào tạo ĐGNB / Tập huấn & Tiền đánh giá", 7, 2, "#0284C7", "Tuần 8–9"))
    rows.extend(
        [
            ("6. Đăng ký & Đánh giá Chứng nhận Giai đoạn 1", 8, 2, C_AMBER, "Tuần 9–10"),
            ("7. Đánh giá Giai đoạn 2, Khắc phục NC & Cấp GCN", 9, 3, "#EA580C", "Tuần 10–12"),
            ("8. Giám sát định kỳ Năm thứ 2 (≤ 12 tháng)", 12, 1, C_GREEN, "Tháng 12"),
            ("9. Giám sát định kỳ Năm thứ 3 (≤ 24 tháng)", 13, 1, C_GREEN, "Tháng 24"),
            ("10. Đánh giá Tái chứng nhận (trước 02 tháng)", 14, 1, "#065F46", "Tháng 34–36"),
        ]
    )

    cols = [f"T{i}" for i in range(1, 13)] + ["Năm 2", "Năm 3", "Tái CN"]
    label_w = 340
    grid_x = label_w + 14
    col_w = 40
    total_w = grid_x + len(cols) * col_w + 20
    row_h = 29
    top_y = 84
    h_total = top_y + len(rows) * row_h + 46

    grid_svg: list[str] = []
    for ci, clbl in enumerate(cols):
        cx = grid_x + ci * col_w
        fill_hdr = "#E0F2FE" if ci < 12 else "#DCFCE7"
        col_txt = C_NAVY if ci < 12 else C_GREEN
        grid_svg.append(
            f'<rect x="{cx}" y="58" width="{col_w}" height="24" fill="{fill_hdr}" stroke="#CBD5E1" stroke-width="0.8"/>'
            f'<text x="{cx + col_w / 2}" y="74" text-anchor="middle" font-size="10.5" font-weight="700" fill="{col_txt}">{clbl}</text>'
            f'<line x1="{cx}" y1="82" x2="{cx}" y2="{top_y + len(rows) * row_h}" stroke="#E2E8F0" stroke-width="0.8"/>'
        )
    sep_x = grid_x + 12 * col_w
    grid_svg.append(
        f'<line x1="{sep_x}" y1="58" x2="{sep_x}" y2="{top_y + len(rows) * row_h}" stroke="{C_NAVY}" stroke-width="1.8" stroke-dasharray="4,3"/>'
    )

    for ri, (name, start_c, span_c, color, badge) in enumerate(rows):
        ry = top_y + ri * row_h
        bg = "#FFFFFF" if ri % 2 == 0 else "#F8FAFC"
        grid_svg.append(
            f'<rect x="14" y="{ry}" width="{total_w - 28}" height="{row_h}" fill="{bg}" stroke="#E2E8F0" stroke-width="0.6"/>'
            f'<text x="22" y="{ry + 19}" font-size="11.5" font-weight="{"700" if color == C_RED else "500"}" fill="{C_RED if color == C_RED else C_SLATE}">{html.escape(name)}</text>'
        )
        bx = grid_x + start_c * col_w + 3
        bw = max(col_w - 6, span_c * col_w - 6)
        grid_svg.append(
            f'<rect x="{bx}" y="{ry + 5}" width="{bw}" height="{row_h - 10}" rx="5" fill="{color}"/>'
            f'<text x="{bx + bw / 2}" y="{ry + 18}" text-anchor="middle" font-size="9.5" font-weight="700" fill="#FFFFFF">{html.escape(badge)}</text>'
        )

    leg_y = top_y + len(rows) * row_h + 18
    legend_svg = (
        f'<rect x="20" y="{leg_y - 9}" width="12" height="12" rx="3" fill="{C_NAVY}"/>'
        f'<text x="37" y="{leg_y + 1}" font-size="10.5" fill="{C_SLATE}">Khảo sát / Chuẩn bị</text>'
        f'<rect x="155" y="{leg_y - 9}" width="12" height="12" rx="3" fill="{C_TEAL}"/>'
        f'<text x="172" y="{leg_y + 1}" font-size="10.5" fill="{C_SLATE}">Đào tạo &amp; Áp dụng thực tế</text>'
        f'<rect x="330" y="{leg_y - 9}" width="12" height="12" rx="3" fill="{C_AMBER}"/>'
        f'<text x="347" y="{leg_y + 1}" font-size="10.5" fill="{C_SLATE}">Đánh giá &amp; Cấp GCN 03 năm</text>'
        f'<rect x="515" y="{leg_y - 9}" width="12" height="12" rx="3" fill="{C_GREEN}"/>'
        f'<text x="532" y="{leg_y + 1}" font-size="10.5" fill="{C_SLATE}">Giám sát Năm 2–3 &amp; Tái CN</text>'
        + (
            f'<rect x="695" y="{leg_y - 9}" width="12" height="12" rx="3" fill="{C_RED}"/>'
            f'<text x="712" y="{leg_y + 1}" font-size="10.5" font-weight="700" fill="{C_RED}">*Thử nghiệm độc lập thứ 3 (tách tiến độ)</text>'
            if analysis.requires_product_testing
            else ""
        )
    )

    dur_str = _fmt_duration_str(analysis.scale.recommended_duration_weeks)
    svg = f"""<figure class="chart-figure">
<svg viewBox="0 0 {total_w} {h_total}" xmlns="http://www.w3.org/2000/svg" style="width:100%;height:auto;font-family:'Segoe UI',Arial,sans-serif;background:#FFFFFF;border:1px solid #CBD5E1;border-radius:10px;">
  <rect x="0" y="0" width="{total_w}" height="48" rx="10" fill="#F8FAFC"/>
  <line x1="0" y1="48" x2="{total_w}" y2="48" stroke="#E2E8F0" stroke-width="1.2"/>
  <text x="18" y="23" font-size="14.5" font-weight="700" fill="{C_NAVY}">BIỂU ĐỒ TIẾN ĐỘ GANTT TRỰC QUAN — CHU KỲ CHỨNG NHẬN 36 THÁNG</text>
  <text x="18" y="40" font-size="11.5" fill="{C_MUTED}">Dự kiến thiết lập &amp; cấp GCN lần đầu: {html.escape(dur_str)}  |  Duy trì giám sát định kỳ Năm 2 &amp; Năm 3</text>
  {''.join(grid_svg)}
  {legend_svg}
</svg>
<figcaption>Hình 3. Biểu đồ tiến độ Gantt trực quan toàn bộ chu kỳ 36 tháng (từ Khảo sát, Đào tạo, Chứng nhận đến Giám sát &amp; Tái chứng nhận).</figcaption>
</figure>"""
    return normalize_nfc(svg)


def build_all_methodology_charts_svg(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    roadmap: MethodologyRoadmap,
    pricing_data: dict[str, Any] | None = None,
) -> dict[str, str]:
    """Return dict of the 3 inline SVG charts matching <!-- CHART: KEY --> markers."""
    return {
        "ROADMAP_FLOW": build_roadmap_flow_svg(profile, analysis, roadmap),
        "MANDAYS_INDEPENDENCE": build_mandays_and_independence_svg(profile, analysis, pricing_data),
        "GANTT_36M": build_gantt_36m_svg(profile, analysis, roadmap),
    }


# ==============================================================================
# 2. HIGH-RES 300-DPI PNG CHARTS (FOR DOCX & PPTX VIA LAZY PILLOW)
# ==============================================================================
def _render_roadmap_flow_png(
    pil_mods: tuple[Any, Any, Any],
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    roadmap: MethodologyRoadmap,
) -> bytes:
    Image, ImageDraw, ImageFont = pil_mods
    W = 1920
    opt = roadmap.selected_option
    extra_rows = (1 if opt == DeploymentOption.COMPARE_BOTH else 0) + (1 if analysis.requires_product_testing else 0)
    H = 620 + extra_rows * 74
    img = Image.new("RGB", (W, H), "#FFFFFF")
    d = ImageDraw.Draw(img)

    f_title = _load_pil_font(ImageFont, 28, bold=True)
    f_sub = _load_pil_font(ImageFont, 21, bold=False)
    f_tag = _load_pil_font(ImageFont, 19, bold=True)
    f_h = _load_pil_font(ImageFont, 24, bold=True)
    f_body = _load_pil_font(ImageFont, 20, bold=False)
    f_bold = _load_pil_font(ImageFont, 20, bold=True)

    d.rounded_rectangle([4, 4, W - 5, H - 5], radius=16, fill="#FFFFFF", outline=C_BORDER, width=3)
    d.rectangle([6, 6, W - 7, 100], fill="#F8FAFC")
    d.line([6, 100, W - 7, 100], fill="#E2E8F0", width=2)

    stds_short = " / ".join(_selected_standards(analysis, roadmap)[:3])
    if len(stds_short) > 65:
        stds_short = stds_short[:62] + "..."
    scale_name = _scale_display_name(analysis)
    d.text((34, 18), f"LƯU ĐỒ LỘ TRÌNH TRIỂN KHAI TỔNG THỂ — {stds_short}", font=f_title, fill=C_NAVY)
    d.text((34, 58), f"Khách hàng: {profile.company_name[:60]}  |  Quy mô: {scale_name}", font=f_sub, fill=C_MUTED)

    pa1_steps = [
        "a. Khảo sát & Kiện toàn tài liệu",
        "b. Đào tạo Nhận thức & Ban ISO",
        "c. Xây dựng & Ban hành quy trình",
        "d. Cố vấn áp dụng thực tế",
        "e. Đào tạo ĐGNB & Tiền đánh giá",
    ]
    pa2_steps = [
        "1. Khảo sát & Kiện toàn tài liệu",
        "2. Lập Ban ISO quy mô nhỏ",
        "3. Xây dựng & Ban hành quy trình",
        "4. Hướng dẫn áp dụng thực tế",
        "• Không gồm Nhận thức & ĐGNB riêng",
    ]
    phases = [
        (
            "GIAI ĐOẠN I • Tuần 1–2",
            "Khảo sát & Chuẩn bị",
            C_NAVY,
            C_NAVY_BG,
            [
                "• Tiếp nhận hồ sơ & phạm vi",
                "• Khảo sát Online / Hiện trường",
                "• Báo cáo hiện trạng tài liệu",
                "• Thành lập Ban ISO triển khai",
            ],
        ),
        (
            "GIAI ĐOẠN II • Tuần 3–9",
            "Đào tạo & Áp dụng",
            C_TEAL,
            C_TEAL_BG,
            pa2_steps if opt == DeploymentOption.OPTION_2_BASIC else pa1_steps,
        ),
        (
            "GIAI ĐOẠN III • Tuần 10–12",
            "Đánh giá & Cấp GCN",
            C_AMBER,
            C_AMBER_BG,
            [
                "• Đăng ký & Đánh giá GĐ 1",
                "• Đánh giá hiện trường GĐ 2",
                "• Khắc phục NC & Thẩm xét",
                "• Duyệt Demo & Trao GCN 03 năm",
            ],
        ),
        (
            "GIAI ĐOẠN IV • Tháng 12–36",
            "Giám sát & Tái CN",
            C_GREEN,
            C_GREEN_BG,
            [
                "• Giám sát Năm 2 (≤ 12 tháng)",
                "• Giám sát Năm 3 (≤ 24 tháng)",
                "• Cải tiến liên tục PDCA",
                "• Nhắc Tái CN (trước 02 tháng)",
            ],
        ),
    ]

    card_w = 426
    gap = 48
    sx = 36
    ty = 132
    ch = 415
    for idx, (tag, title, col, bg, bullets) in enumerate(phases):
        x = sx + idx * (card_w + gap)
        if idx > 0:
            ax1 = x - gap + 6
            ax2 = x - 14
            ay = ty + ch // 2
            d.line([ax1, ay, ax2, ay], fill=C_NAVY, width=5)
            d.polygon([(ax2, ay - 12), (ax2 + 14, ay), (ax2, ay + 12)], fill=C_NAVY)

        d.rounded_rectangle([x, ty, x + card_w, ty + ch], radius=16, fill=bg, outline=col, width=3)
        d.rounded_rectangle([x, ty, x + card_w, ty + 104], radius=16, fill=col)
        d.rectangle([x, ty + 84, x + card_w, ty + 104], fill=col)
        d.text((x + 20, ty + 16), tag, font=f_tag, fill="#E2E8F0")
        d.text((x + 20, ty + 52), title, font=f_h, fill="#FFFFFF")

        for bi, btxt in enumerate(bullets):
            d.text((x + 20, ty + 126 + bi * 52), btxt, font=f_body, fill=C_SLATE)

    by = ty + ch + 28
    if opt == DeploymentOption.COMPARE_BOTH:
        d.rounded_rectangle([36, by, W - 36, by + 56], radius=10, fill=C_NAVY_BG, outline="#93C5FD", width=2)
        d.text(
            (56, by + 15),
            "So sánh nhanh: PA1 Chuyên sâu (08 bước) bao gồm thêm Đào tạo Nhận thức & ĐGNB (cấp CC); PA2 Cơ bản (05 bước) tinh gọn cho DN nhỏ.",
            font=f_bold,
            fill=C_NAVY,
        )
        by += 70

    if analysis.requires_product_testing:
        d.rounded_rectangle([36, by, W - 36, by + 56], radius=10, fill=C_RED_BG, outline="#FCA5A5", width=2)
        d.text(
            (56, by + 15),
            "LƯU Ý THỰC PHẨM / NÔNG SẢN: Bắt buộc gửi mẫu thử nghiệm độc lập (ISO/IEC 17025) tại GĐ II — tách biệt tiến độ & chi phí tư vấn.",
            font=f_bold,
            fill=C_RED,
        )

    buf = io.BytesIO()
    img.save(buf, format="PNG", dpi=(300, 300), optimize=True)
    return buf.getvalue()


def _render_mandays_and_independence_png(
    pil_mods: tuple[Any, Any, Any],
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    pricing_data: dict[str, Any] | None = None,
) -> bytes:
    Image, ImageDraw, ImageFont = pil_mods
    W, H = 1920, 640
    img = Image.new("RGB", (W, H), "#FFFFFF")
    d = ImageDraw.Draw(img)

    f_title = _load_pil_font(ImageFont, 28, bold=True)
    f_sub = _load_pil_font(ImageFont, 21, bold=False)
    f_h = _load_pil_font(ImageFont, 24, bold=True)
    f_bold = _load_pil_font(ImageFont, 20, bold=True)
    f_sm = _load_pil_font(ImageFont, 18, bold=False)
    scale_name = _scale_display_name(analysis)

    d.rounded_rectangle([4, 4, W - 5, H - 5], radius=16, fill="#FFFFFF", outline=C_BORDER, width=3)
    d.rectangle([6, 6, W - 7, 100], fill="#F8FAFC")
    d.line([6, 100, W - 7, 100], fill="#E2E8F0", width=2)
    d.text((34, 18), "CƠ CẤU MANDAYS ĐÀO TẠO & KIẾN TRÚC PHÂN TÁCH ĐỘC LẬP 03 BÊN", font=f_title, fill=C_NAVY)
    d.text(
        (34, 58),
        f"Quy mô: {scale_name}  |  Tuân thủ nguyên tắc khách quan ISO/IEC 17021-1 / ISO/IEC 17065",
        font=f_sub,
        fill=C_MUTED,
    )

    bars = _extract_mandays_breakdown(analysis, pricing_data)
    total_md = sum(m for _, m, _ in bars) or 1.0
    max_md = max(m for _, m, _ in bars) or 1.0

    d.rounded_rectangle([34, 124, 956, 600], radius=16, fill="#F8FAFC", outline=C_BORDER, width=2)
    d.text((60, 146), f"Phân bổ Thời lượng Đào tạo PA1 (Tổng {_fmt_md_vi(total_md)} mandays)", font=f_h, fill=C_NAVY)
    d.text((60, 182), f"Theo khung quy mô {scale_name}", font=f_sm, fill=C_MUTED)

    bar_max_w = 500
    for idx, (lbl, val, col) in enumerate(bars):
        y = 228 + idx * 88
        pct = int(round((val / total_md) * 100))
        bw = max(28, int(round((val / max_md) * bar_max_w)))
        d.text((60, y), lbl, font=f_bold, fill=C_SLATE)
        d.rounded_rectangle([60, y + 34, 60 + bar_max_w, y + 60], radius=10, fill="#E2E8F0")
        d.rounded_rectangle([60, y + 34, 60 + bw, y + 60], radius=10, fill=col)
        d.text((60 + bar_max_w + 22, y + 34), f"{_fmt_md_vi(val)} manday ({pct}%)", font=f_bold, fill=col)

    d.rounded_rectangle([986, 124, 1886, 600], radius=16, fill="#FFFFFF", outline=C_BORDER, width=2)
    d.text((1014, 146), "Mô hình Phân tách Độc lập 03 Bên (ISO/IEC 17021-1)", font=f_h, fill=C_NAVY)
    d.text((1014, 182), "Đội ngũ Giảng viên đào tạo tách biệt hoàn toàn Đoàn Đánh giá chứng nhận", font=f_sm, fill=C_MUTED)

    d.rounded_rectangle([1014, 224, 1396, 396], radius=14, fill=C_TEAL_BG, outline=C_TEAL, width=3)
    d.text((1034, 240), "1. BỘ PHẬN ĐÀO TẠO", font=f_bold, fill=C_TEAL)
    d.text((1034, 276), "• Khảo sát & Nhận thức chung", font=f_sm, fill=C_SLATE)
    d.text((1034, 308), "• Hướng dẫn xây dựng quy trình", font=f_sm, fill=C_SLATE)
    d.text((1034, 340), "• Cố vấn áp dụng & ĐGNB", font=f_sm, fill=C_SLATE)

    mid_x = 1436
    for yy in range(224, 396, 18):
        d.line([mid_x, yy, mid_x, min(396, yy + 10)], fill=C_RED, width=4)
    d.rounded_rectangle([mid_x - 42, 290, mid_x + 42, 326], radius=8, fill=C_RED)
    d.text((mid_x - 36, 298), "ĐỘC LẬP", font=_load_pil_font(ImageFont, 17, bold=True), fill="#FFFFFF")

    d.rounded_rectangle([1476, 224, 1858, 396], radius=14, fill=C_AMBER_BG, outline=C_AMBER, width=3)
    d.text((1496, 240), "3. ĐOÀN ĐÁNH GIÁ", font=f_bold, fill=C_AMBER)
    d.text((1496, 276), "• Đánh giá Giai đoạn 1 & 2", font=f_sm, fill=C_SLATE)
    d.text((1496, 308), "• Thẩm xét độc lập & Cấp GCN", font=f_sm, fill=C_SLATE)
    d.text((1496, 340), "• Giám sát định kỳ 03 năm", font=f_sm, fill=C_SLATE)

    for ax, acol in [(1205, C_TEAL), (1667, C_AMBER)]:
        d.line([ax, 396, ax, 434], fill=acol, width=4)
        d.polygon([(ax - 10, 424), (ax + 10, 424), (ax, 438)], fill=acol)

    d.rounded_rectangle([1070, 438, 1802, 576], radius=14, fill=C_NAVY_BG, outline=C_NAVY, width=3)
    d.text((1205, 456), "2. DOANH NGHIỆP & BAN ISO KHÁCH HÀNG", font=f_h, fill=C_NAVY)
    d.text((1130, 496), "Phê duyệt ban hành tài liệu  •  Vận hành thực tế tại hiện trường", font=f_sm, fill=C_SLATE)
    d.text((1118, 528), "Chủ trì khắc phục NC  •  Gửi mẫu thử nghiệm bên thứ 3 (nếu có)", font=f_sm, fill=C_SLATE)

    buf = io.BytesIO()
    img.save(buf, format="PNG", dpi=(300, 300), optimize=True)
    return buf.getvalue()


def _render_gantt_36m_png(
    pil_mods: tuple[Any, Any, Any],
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    roadmap: MethodologyRoadmap,
) -> bytes:
    Image, ImageDraw, ImageFont = pil_mods
    is_pa2_only = roadmap.selected_option == DeploymentOption.OPTION_2_BASIC
    rows: list[tuple[str, int, int, str, str]] = [
        ("1. Khảo sát & Kiện toàn hệ thống tài liệu", 0, 2, C_NAVY, "T1–2"),
    ]
    if not is_pa2_only:
        rows.append(("2. Đào tạo Nhận thức chung & Lập Ban ISO", 1, 2, "#2563EB", "T2–3"))
    else:
        rows.append(("2. Thành lập Ban ISO quy mô nhỏ (PA2)", 1, 1, "#2563EB", "T2"))
    rows.extend(
        [
            ("3. Đào tạo xây dựng & Ban hành bộ tài liệu", 2, 3, C_TEAL, "T3–5"),
            ("4. Phối hợp áp dụng thực tế tại hiện trường", 4, 4, "#0D9488", "T5–8"),
        ]
    )
    if analysis.requires_product_testing:
        rows.append(("4B. Gửi mẫu thử nghiệm ISO/IEC 17025 (Bên thứ 3*)", 5, 3, C_RED, "Song song"))
    if not is_pa2_only:
        rows.append(("5. Đào tạo ĐGNB / Tập huấn & Tiền đánh giá", 7, 2, "#0284C7", "T8–9"))
    rows.extend(
        [
            ("6. Đăng ký & Đánh giá Chứng nhận Giai đoạn 1", 8, 2, C_AMBER, "T9–10"),
            ("7. Đánh giá Giai đoạn 2, Khắc phục NC & Cấp GCN", 9, 3, "#EA580C", "T10–12"),
            ("8. Giám sát định kỳ Năm thứ 2 (≤ 12 tháng)", 12, 1, C_GREEN, "T12"),
            ("9. Giám sát định kỳ Năm thứ 3 (≤ 24 tháng)", 13, 1, C_GREEN, "T24"),
            ("10. Đánh giá Tái chứng nhận (trước 02 tháng)", 14, 1, "#065F46", "T36"),
        ]
    )

    cols = [f"T{i}" for i in range(1, 13)] + ["Năm 2", "Năm 3", "Tái CN"]
    label_w = 660
    col_w = 82
    grid_x = label_w + 30
    W = grid_x + len(cols) * col_w + 36
    row_h = 56
    top_y = 166
    H = top_y + len(rows) * row_h + 90

    img = Image.new("RGB", (W, H), "#FFFFFF")
    d = ImageDraw.Draw(img)

    f_title = _load_pil_font(ImageFont, 28, bold=True)
    f_sub = _load_pil_font(ImageFont, 21, bold=False)
    f_hdr = _load_pil_font(ImageFont, 19, bold=True)
    f_lbl = _load_pil_font(ImageFont, 21, bold=False)
    f_lbl_b = _load_pil_font(ImageFont, 21, bold=True)
    f_bar = _load_pil_font(ImageFont, 17, bold=True)
    dur_str = _fmt_duration_str(analysis.scale.recommended_duration_weeks)

    d.rounded_rectangle([4, 4, W - 5, H - 5], radius=16, fill="#FFFFFF", outline=C_BORDER, width=3)
    d.rectangle([6, 6, W - 7, 98], fill="#F8FAFC")
    d.line([6, 98, W - 7, 98], fill="#E2E8F0", width=2)
    d.text((30, 16), "BIỂU ĐỒ TIẾN ĐỘ GANTT TRỰC QUAN — CHU KỲ CHỨNG NHẬN 36 THÁNG", font=f_title, fill=C_NAVY)
    d.text(
        (30, 56),
        f"Dự kiến thiết lập & cấp GCN lần đầu: {dur_str}  |  Giám sát định kỳ Năm 2 & Năm 3",
        font=f_sub,
        fill=C_MUTED,
    )

    for ci, clbl in enumerate(cols):
        cx = grid_x + ci * col_w
        fill_hdr = "#E0F2FE" if ci < 12 else "#DCFCE7"
        col_txt = C_NAVY if ci < 12 else C_GREEN
        d.rectangle([cx, 114, cx + col_w, top_y], fill=fill_hdr, outline=C_BORDER, width=1)
        d.text((cx + 12, 128), clbl, font=f_hdr, fill=col_txt)
        d.line([cx, top_y, cx, top_y + len(rows) * row_h], fill="#E2E8F0", width=1)

    for ri, (name, start_c, span_c, color, badge) in enumerate(rows):
        ry = top_y + ri * row_h
        bg = "#FFFFFF" if ri % 2 == 0 else "#F8FAFC"
        d.rectangle([28, ry, W - 36, ry + row_h], fill=bg, outline="#E2E8F0", width=1)
        d.text((42, ry + 14), name, font=f_lbl_b if color == C_RED else f_lbl, fill=C_RED if color == C_RED else C_SLATE)
        bx = grid_x + start_c * col_w + 5
        bw = max(col_w - 10, span_c * col_w - 10)
        d.rounded_rectangle([bx, ry + 10, bx + bw, ry + row_h - 10], radius=9, fill=color)
        d.text((bx + 10, ry + 17), badge, font=f_bar, fill="#FFFFFF")

    sep_x = grid_x + 12 * col_w
    for yy in range(114, top_y + len(rows) * row_h, 16):
        d.line([sep_x, yy, sep_x, min(top_y + len(rows) * row_h, yy + 9)], fill=C_NAVY, width=3)

    ly = top_y + len(rows) * row_h + 28
    legends = [
        (C_NAVY, "Khảo sát / Chuẩn bị"),
        (C_TEAL, "Đào tạo & Áp dụng"),
        (C_AMBER, "Đánh giá & Cấp GCN"),
        (C_GREEN, "Giám sát & Tái CN"),
    ]
    if analysis.requires_product_testing:
        legends.append((C_RED, "*Thử nghiệm độc lập thứ 3 (tách tiến độ)"))
    lx = 34
    for col, txt in legends:
        d.rounded_rectangle([lx, ly, lx + 24, ly + 24], radius=5, fill=col)
        d.text((lx + 34, ly + 1), txt, font=f_lbl_b if col == C_RED else f_lbl, fill=C_RED if col == C_RED else C_SLATE)
        lx += 34 + len(txt) * 11 + 44

    buf = io.BytesIO()
    img.save(buf, format="PNG", dpi=(300, 300), optimize=True)
    return buf.getvalue()


def build_all_methodology_charts_png(
    profile: NormalizedCustomerProfile,
    analysis: IndustryAnalysis,
    roadmap: MethodologyRoadmap,
    pricing_data: dict[str, Any] | None = None,
) -> dict[str, tuple[bytes, str]]:
    """Return {chart_key: (png_bytes, caption)} at 300 DPI (or {} if Pillow is unavailable)."""
    pil_mods = _get_pil()
    if pil_mods is None:
        return {}
    return {
        "ROADMAP_FLOW": (
            _render_roadmap_flow_png(pil_mods, profile, analysis, roadmap),
            "Hình 1. Lưu đồ trực quan 04 Giai đoạn triển khai đào tạo, xây dựng hệ thống và chứng nhận (Chu kỳ 03 năm).",
        ),
        "MANDAYS_INDEPENDENCE": (
            _render_mandays_and_independence_png(pil_mods, profile, analysis, pricing_data),
            "Hình 2. Phân bổ thời lượng đào tạo theo quy mô và mô hình đảm bảo tính độc lập khách quan theo ISO/IEC 17021-1 / ISO/IEC 17065.",
        ),
        "GANTT_36M": (
            _render_gantt_36m_png(pil_mods, profile, analysis, roadmap),
            "Hình 3. Biểu đồ tiến độ Gantt trực quan toàn bộ chu kỳ 36 tháng (Khảo sát → Đào tạo → Chứng nhận → Giám sát & Tái CN).",
        ),
    }


def _fallback_profile_and_analysis(
    company_name: str,
    roadmap: MethodologyRoadmap,
    profile: NormalizedCustomerProfile | None,
    analysis: IndustryAnalysis | None,
) -> tuple[NormalizedCustomerProfile, IndustryAnalysis]:
    eff_profile = profile or NormalizedCustomerProfile(company_name=company_name or "Doanh nghiệp")
    eff_analysis = analysis or IndustryAnalysis(
        scale=ScaleClassification(scale_tier=ScaleTier.SMALL, scale_label_vi="Quy mô nhỏ"),
        primary_group_key="co_ban",
        primary_group_name_vi="Sản xuất, Cơ khí & Dịch vụ cơ bản",
        recommended_standards=roadmap.selected_standards or ["ISO 9001:2015"],
    )
    return eff_profile, eff_analysis


def generate_methodology_chart_pngs(
    out_dir: Path,
    *,
    company_name: str = "",
    roadmap: MethodologyRoadmap,
    profile: NormalizedCustomerProfile | None = None,
    analysis: IndustryAnalysis | None = None,
    pricing_data: dict[str, Any] | None = None,
) -> tuple[dict[str, str], dict[str, tuple[bytes, str]]]:
    """Write 300-DPI PNG charts to out_dir and return (png_paths_map, png_bytes_map)."""
    eff_profile, eff_analysis = _fallback_profile_and_analysis(company_name, roadmap, profile, analysis)
    pngs = build_all_methodology_charts_png(eff_profile, eff_analysis, roadmap, pricing_data=pricing_data)
    if not pngs:
        return {}, {}
    out_dir.mkdir(parents=True, exist_ok=True)
    resolved_dir = out_dir.resolve()
    paths: dict[str, str] = {}
    for key, (raw_bytes, _cap) in pngs.items():
        fp = (out_dir / f"{key}.png").resolve()
        if not fp.is_relative_to(resolved_dir):
            raise ValueError(f"Đường dẫn biểu đồ không hợp lệ: {fp}")
        fp.write_bytes(raw_bytes)
        paths[f"{key}_PNG"] = str(fp)
    return paths, pngs


def generate_methodology_charts(
    out_dir: Path,
    *,
    company_name: str = "",
    roadmap: MethodologyRoadmap,
    quotation: QuotationProposal | None = None,
    profile: NormalizedCustomerProfile | None = None,
    analysis: IndustryAnalysis | None = None,
    pricing_data: dict[str, Any] | None = None,
) -> tuple[dict[str, str], dict[str, str]]:
    """Write 3 SVG chart files (ROADMAP_FLOW, MANDAYS_INDEPENDENCE, GANTT_36M) and return (file_paths_map, svg_markup_map)."""
    _ = quotation  # kept for backward-compatible signature
    out_dir.mkdir(parents=True, exist_ok=True)
    resolved_dir = out_dir.resolve()
    eff_profile, eff_analysis = _fallback_profile_and_analysis(company_name, roadmap, profile, analysis)
    svgs = build_all_methodology_charts_svg(eff_profile, eff_analysis, roadmap, pricing_data=pricing_data)
    paths: dict[str, str] = {}
    for key, markup in svgs.items():
        fp = (out_dir / f"{key}.svg").resolve()
        if not fp.is_relative_to(resolved_dir):
            raise ValueError(f"Đường dẫn biểu đồ không hợp lệ: {fp}")
        fp.write_text(markup, encoding="utf-8")
        paths[key] = str(fp)
    return paths, svgs
