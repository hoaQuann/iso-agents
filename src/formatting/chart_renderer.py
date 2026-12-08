"""Vẽ biểu đồ báo cáo NSCL/ISO sang ảnh PNG thuần Pillow (0 dependency nặng, tương thích Vercel < 120 MB)."""

from __future__ import annotations

import logging
import math
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from src.formatting.tcvn6909_validator import normalize_tcvn6909

logger = logging.getLogger("iso_agent.chart_renderer")

_PALETTE: tuple[tuple[int, int, int], ...] = (
    (29, 78, 216),   # Blue 700
    (5, 150, 105),   # Emerald 600
    (217, 119, 6),   # Amber 600
    (220, 38, 38),   # Red 600
    (124, 58, 237),  # Violet 600
    (8, 145, 178),   # Cyan 600
    (219, 39, 119),  # Pink 600
    (71, 85, 105),   # Slate 600
)

_SUPPORTED_CHART_TYPES = frozenset({"bar", "horizontal_bar", "line", "pie", "pareto", "radar"})


def _load_vietnamese_font(size: int = 16, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """Tìm font TrueType hỗ trợ tiếng Việt Unicode dựng sẵn trên Windows/Linux."""
    candidates: list[str] = (
        [
            r"C:\Windows\Fonts\arialbd.ttf",
            r"C:\Windows\Fonts\segoeuib.ttf",
            r"C:\Windows\Fonts\timesbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
        if bold
        else [
            r"C:\Windows\Fonts\arial.ttf",
            r"C:\Windows\Fonts\segoeui.ttf",
            r"C:\Windows\Fonts\times.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    )
    for fp in candidates:
        p = Path(fp)
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size=size)
            except Exception as exc:
                logger.debug("Không nạp được font %s: %s", fp, exc)
    return ImageFont.load_default()


def _parse_hex_color(hex_color: str, fallback: tuple[int, int, int]) -> tuple[int, int, int]:
    s = str(hex_color or "").strip().lstrip("#")
    if len(s) == 6:
        try:
            return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
        except ValueError:
            return fallback
    return fallback


def _fmt_num(val: float) -> str:
    if abs(val - round(val)) < 1e-6:
        return f"{int(round(val)):,}".replace(",", ".")
    return f"{val:.2f}".rstrip("0").rstrip(".")


def _truncate(text: str, max_len: int = 24) -> str:
    s = normalize_tcvn6909(str(text or "")).strip()
    return s if len(s) <= max_len else s[: max_len - 1] + "…"


def _text_wh(draw: ImageDraw.ImageDraw, text: str, font: Any) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return max(1, int(bbox[2] - bbox[0])), max(1, int(bbox[3] - bbox[1]))


def _draw_header_and_legend(
    draw: ImageDraw.ImageDraw,
    *,
    width: int,
    title: str,
    unit: str,
    datasets: list[dict[str, Any]],
    font_title: Any,
    font_small: Any,
) -> int:
    """Vẽ tiêu đề, đơn vị đo và chú giải; trả về tọa độ Y bắt đầu vùng vẽ chính."""
    clean_title = normalize_tcvn6909(title or "Biểu đồ phân tích dữ liệu").strip()
    tw, th = _text_wh(draw, clean_title, font_title)
    draw.text((max(24, (width - tw) // 2), 20), clean_title, fill=(15, 23, 42), font=font_title)
    y_cursor = 26 + th

    if unit.strip():
        unit_txt = f"Đơn vị: {normalize_tcvn6909(unit.strip())}"
        uw, uh = _text_wh(draw, unit_txt, font_small)
        draw.text((max(24, (width - uw) // 2), y_cursor), unit_txt, fill=(100, 116, 139), font=font_small)
        y_cursor += uh + 8

    if len(datasets) > 1 or (datasets and datasets[0].get("label")):
        x_cur = 60
        y_cur = y_cursor + 4
        for idx, ds in enumerate(datasets):
            lbl = _truncate(str(ds.get("label") or f"Dãy {idx + 1}"), 28)
            col = ds["rgb"]
            lw, lh = _text_wh(draw, lbl, font_small)
            if x_cur + 24 + lw > width - 40:
                x_cur = 60
                y_cur += lh + 8
            draw.rectangle([x_cur, y_cur + 2, x_cur + 14, y_cur + 14], fill=col)
            draw.text((x_cur + 20, y_cur), lbl, fill=(51, 65, 85), font=font_small)
            x_cur += 24 + lw + 20
        y_cursor = y_cur + 22
    else:
        y_cursor += 12

    return y_cursor


def _draw_bar_chart(
    draw: ImageDraw.ImageDraw,
    *,
    box: tuple[int, int, int, int],
    labels: list[str],
    datasets: list[dict[str, Any]],
    font_sm: Any,
) -> None:
    x0, y0, x1, y1 = box
    all_vals = [v for ds in datasets for v in ds["data"]]
    max_val = max(all_vals + [1.0])
    min_val = min(all_vals + [0.0])
    span = max(1e-6, max_val - min_val)
    zero_y = y1 - int((-min_val / span) * (y1 - y0)) if min_val < 0 else y1

    for step in range(5):
        frac = step / 4.0
        gy = int(y1 - frac * (y1 - y0))
        val = min_val + frac * span
        draw.line([(x0, gy), (x1, gy)], fill=(226, 232, 240), width=1)
        lbl = _fmt_num(val)
        lw, lh = _text_wh(draw, lbl, font_sm)
        draw.text((x0 - lw - 8, gy - lh // 2), lbl, fill=(100, 116, 139), font=font_sm)

    draw.line([(x0, y0), (x0, y1), (x1, y1)], fill=(100, 116, 139), width=2)
    n_cats = max(1, len(labels))
    n_ser = max(1, len(datasets))
    cat_w = (x1 - x0) / n_cats
    group_w = cat_w * 0.72
    bar_w = max(8, int(group_w / n_ser) - 2)

    for ci, cat in enumerate(labels):
        gx = x0 + ci * cat_w + (cat_w - group_w) / 2
        for si, ds in enumerate(datasets):
            val = ds["data"][ci] if ci < len(ds["data"]) else 0.0
            bx0 = int(gx + si * (bar_w + 3))
            bx1 = bx0 + bar_w
            vy = y1 - int(((val - min_val) / span) * (y1 - y0))
            top_y, bot_y = (vy, zero_y) if val >= 0 else (zero_y, vy)
            draw.rectangle([bx0, top_y, bx1, max(top_y + 2, bot_y)], fill=ds["rgb"])
            vtxt = _fmt_num(val)
            vw, vh = _text_wh(draw, vtxt, font_sm)
            draw.text((bx0 + max(0, (bar_w - vw) // 2), max(y0 - 16, top_y - vh - 3)), vtxt, fill=(30, 41, 59), font=font_sm)

        clbl = _truncate(cat, 16 if n_cats <= 8 else 11)
        cw, _ = _text_wh(draw, clbl, font_sm)
        draw.text((int(x0 + ci * cat_w + (cat_w - cw) / 2), y1 + 8), clbl, fill=(51, 65, 85), font=font_sm)


def _draw_horizontal_bar_chart(
    draw: ImageDraw.ImageDraw,
    *,
    box: tuple[int, int, int, int],
    labels: list[str],
    datasets: list[dict[str, Any]],
    font_sm: Any,
) -> None:
    x0, y0, x1, y1 = box
    x0_plot = x0 + 130
    all_vals = [max(0.0, v) for ds in datasets for v in ds["data"]]
    max_val = max(all_vals + [1.0])

    for step in range(5):
        frac = step / 4.0
        gx = int(x0_plot + frac * (x1 - x0_plot))
        draw.line([(gx, y0), (gx, y1)], fill=(226, 232, 240), width=1)
        lbl = _fmt_num(frac * max_val)
        lw, _ = _text_wh(draw, lbl, font_sm)
        draw.text((gx - lw // 2, y1 + 8), lbl, fill=(100, 116, 139), font=font_sm)

    draw.line([(x0_plot, y0), (x0_plot, y1), (x1, y1)], fill=(100, 116, 139), width=2)
    n_cats = max(1, len(labels))
    n_ser = max(1, len(datasets))
    cat_h = (y1 - y0) / n_cats
    bar_h = max(8, int((cat_h * 0.72) / n_ser) - 2)

    for ci, cat in enumerate(labels):
        gy = y0 + ci * cat_h + (cat_h * 0.14)
        clbl = _truncate(cat, 24)
        cw, ch = _text_wh(draw, clbl, font_sm)
        draw.text((max(16, x0_plot - cw - 10), int(y0 + ci * cat_h + (cat_h - ch) / 2)), clbl, fill=(51, 65, 85), font=font_sm)
        for si, ds in enumerate(datasets):
            val = max(0.0, ds["data"][ci] if ci < len(ds["data"]) else 0.0)
            by0 = int(gy + si * (bar_h + 2))
            by1 = by0 + bar_h
            bx1 = x0_plot + int((val / max_val) * (x1 - x0_plot))
            draw.rectangle([x0_plot, by0, max(x0_plot + 2, bx1), by1], fill=ds["rgb"])
            vtxt = _fmt_num(val)
            _, vh = _text_wh(draw, vtxt, font_sm)
            draw.text((bx1 + 6, by0 + max(0, (bar_h - vh) // 2)), vtxt, fill=(30, 41, 59), font=font_sm)


def _draw_line_chart(
    draw: ImageDraw.ImageDraw,
    *,
    box: tuple[int, int, int, int],
    labels: list[str],
    datasets: list[dict[str, Any]],
    font_sm: Any,
) -> None:
    x0, y0, x1, y1 = box
    all_vals = [v for ds in datasets for v in ds["data"]]
    max_val = max(all_vals + [1.0])
    min_val = min(all_vals + [0.0])
    span = max(1e-6, max_val - min_val)

    for step in range(5):
        frac = step / 4.0
        gy = int(y1 - frac * (y1 - y0))
        draw.line([(x0, gy), (x1, gy)], fill=(226, 232, 240), width=1)
        lbl = _fmt_num(min_val + frac * span)
        lw, lh = _text_wh(draw, lbl, font_sm)
        draw.text((x0 - lw - 8, gy - lh // 2), lbl, fill=(100, 116, 139), font=font_sm)

    draw.line([(x0, y0), (x0, y1), (x1, y1)], fill=(100, 116, 139), width=2)
    n_cats = len(labels)
    for ci, cat in enumerate(labels):
        px = x0 + int((ci / max(1, n_cats - 1)) * (x1 - x0)) if n_cats > 1 else (x0 + x1) // 2
        clbl = _truncate(cat, 14)
        cw, _ = _text_wh(draw, clbl, font_sm)
        draw.text((px - cw // 2, y1 + 8), clbl, fill=(51, 65, 85), font=font_sm)

    for ds in datasets:
        pts: list[tuple[int, int, float]] = []
        for ci in range(n_cats):
            val = ds["data"][ci] if ci < len(ds["data"]) else 0.0
            px = x0 + int((ci / max(1, n_cats - 1)) * (x1 - x0)) if n_cats > 1 else (x0 + x1) // 2
            py = y1 - int(((val - min_val) / span) * (y1 - y0))
            pts.append((px, py, val))
        if len(pts) >= 2:
            draw.line([(p[0], p[1]) for p in pts], fill=ds["rgb"], width=3)
        for px, py, val in pts:
            draw.ellipse([px - 5, py - 5, px + 5, py + 5], fill=ds["rgb"], outline=(255, 255, 255), width=1)
            vtxt = _fmt_num(val)
            vw, vh = _text_wh(draw, vtxt, font_sm)
            draw.text((px - vw // 2, max(y0 - 16, py - vh - 6)), vtxt, fill=ds["rgb"], font=font_sm)


def _draw_pareto_chart(
    draw: ImageDraw.ImageDraw,
    *,
    box: tuple[int, int, int, int],
    labels: list[str],
    datasets: list[dict[str, Any]],
    font_sm: Any,
) -> None:
    x0, y0, x1, y1 = box
    x1_plot = x1 - 45
    vals = [max(0.0, v) for v in (datasets[0]["data"] if datasets else [])]
    paired = sorted(zip(labels, vals), key=lambda x: x[1], reverse=True)
    s_labels = [p[0] for p in paired]
    s_vals = [p[1] for p in paired]
    total = max(1e-6, sum(s_vals))
    max_val = max(s_vals + [1.0])

    for step in range(5):
        frac = step / 4.0
        gy = int(y1 - frac * (y1 - y0))
        draw.line([(x0, gy), (x1_plot, gy)], fill=(226, 232, 240), width=1)
        l_txt = _fmt_num(frac * max_val)
        lw, lh = _text_wh(draw, l_txt, font_sm)
        draw.text((x0 - lw - 8, gy - lh // 2), l_txt, fill=(100, 116, 139), font=font_sm)
        r_txt = f"{int(round(frac * 100))}%"
        draw.text((x1_plot + 8, gy - lh // 2), r_txt, fill=(220, 38, 38), font=font_sm)

    # Đường tham chiếu 80%
    y80 = int(y1 - 0.80 * (y1 - y0))
    for dx in range(x0, x1_plot, 12):
        draw.line([(dx, y80), (min(x1_plot, dx + 6), y80)], fill=(248, 113, 113), width=2)

    draw.line([(x0, y0), (x0, y1), (x1_plot, y1), (x1_plot, y0)], fill=(100, 116, 139), width=2)
    n_cats = max(1, len(s_labels))
    cat_w = (x1_plot - x0) / n_cats
    bar_w = max(12, int(cat_w * 0.62))
    cum_pts: list[tuple[int, int, float]] = []
    running = 0.0

    for ci, (cat, val) in enumerate(zip(s_labels, s_vals)):
        bx0 = int(x0 + ci * cat_w + (cat_w - bar_w) / 2)
        bx1 = bx0 + bar_w
        vy = y1 - int((val / max_val) * (y1 - y0))
        draw.rectangle([bx0, vy, bx1, y1], fill=_PALETTE[0])
        vtxt = _fmt_num(val)
        vw, vh = _text_wh(draw, vtxt, font_sm)
        draw.text((bx0 + max(0, (bar_w - vw) // 2), max(y0, vy - vh - 3)), vtxt, fill=(30, 41, 59), font=font_sm)

        clbl = _truncate(cat, 15 if n_cats <= 8 else 10)
        cw, _ = _text_wh(draw, clbl, font_sm)
        draw.text((int(x0 + ci * cat_w + (cat_w - cw) / 2), y1 + 8), clbl, fill=(51, 65, 85), font=font_sm)

        running += val
        pct = min(100.0, (running / total) * 100.0)
        cx = int(x0 + (ci + 0.5) * cat_w)
        cy = y1 - int((pct / 100.0) * (y1 - y0))
        cum_pts.append((cx, cy, pct))

    if len(cum_pts) >= 2:
        draw.line([(p[0], p[1]) for p in cum_pts], fill=(220, 38, 38), width=3)
    for cx, cy, pct in cum_pts:
        draw.ellipse([cx - 5, cy - 5, cx + 5, cy + 5], fill=(220, 38, 38), outline=(255, 255, 255), width=1)
        ptxt = f"{pct:.0f}%"
        pw, ph = _text_wh(draw, ptxt, font_sm)
        draw.text((cx - pw // 2, max(y0 - 16, cy - ph - 6)), ptxt, fill=(185, 28, 28), font=font_sm)


def _draw_pie_chart(
    draw: ImageDraw.ImageDraw,
    *,
    box: tuple[int, int, int, int],
    labels: list[str],
    datasets: list[dict[str, Any]],
    font_sm: Any,
) -> None:
    x0, y0, x1, y1 = box
    vals = [max(0.0, v) for v in (datasets[0]["data"] if datasets else [])]
    total = sum(vals)
    if total <= 0:
        vals = [1.0 for _ in labels] or [1.0]
        total = float(len(vals))

    diam = min(int((x1 - x0) * 0.52), y1 - y0)
    cx = x0 + diam // 2 + 20
    cy = (y0 + y1) // 2
    r = max(40, diam // 2 - 10)
    pie_box = [cx - r, cy - r, cx + r, cy + r]

    angle = -90.0
    lx = cx + r + 48
    ly = y0 + 20
    for idx, (lbl, val) in enumerate(zip(labels, vals)):
        sweep = (val / total) * 360.0
        col = _PALETTE[idx % len(_PALETTE)]
        if sweep > 0:
            draw.pieslice(pie_box, start=angle, end=angle + sweep, fill=col, outline=(255, 255, 255), width=2)
        angle += sweep
        pct = (val / total) * 100.0
        txt = f"{_truncate(lbl, 26)}: {_fmt_num(val)} ({pct:.1f}%)"
        draw.rectangle([lx, ly + 2, lx + 14, ly + 14], fill=col)
        draw.text((lx + 22, ly), txt, fill=(30, 41, 59), font=font_sm)
        ly += 26


def _draw_radar_chart(
    draw: ImageDraw.ImageDraw,
    *,
    box: tuple[int, int, int, int],
    labels: list[str],
    datasets: list[dict[str, Any]],
    font_sm: Any,
) -> None:
    x0, y0, x1, y1 = box
    n = max(3, len(labels))
    cx = (x0 + x1) // 2
    cy = (y0 + y1) // 2
    radius = max(50, min(x1 - x0, y1 - y0) // 2 - 42)
    all_vals = [max(0.0, v) for ds in datasets for v in ds["data"]]
    max_val = max(all_vals + [5.0])

    for ring in range(1, 5):
        rr = int(radius * (ring / 4.0))
        ring_pts = []
        for idx in range(n):
            ang = -math.pi / 2 + (2 * math.pi * idx / n)
            ring_pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
        draw.polygon(ring_pts, outline=(203, 213, 225))
        draw.text((cx + 4, cy - rr), _fmt_num(max_val * ring / 4.0), fill=(100, 116, 139), font=font_sm)

    for idx, lbl in enumerate(labels):
        ang = -math.pi / 2 + (2 * math.pi * idx / n)
        ex = cx + radius * math.cos(ang)
        ey = cy + radius * math.sin(ang)
        draw.line([(cx, cy), (ex, ey)], fill=(203, 213, 225), width=1)
        tx = cx + (radius + 16) * math.cos(ang)
        ty = cy + (radius + 16) * math.sin(ang)
        t_clean = _truncate(lbl, 18)
        tw, th = _text_wh(draw, t_clean, font_sm)
        dx = -tw if math.cos(ang) < -0.2 else (-tw // 2 if abs(math.cos(ang)) <= 0.2 else 0)
        dy = -th // 2
        draw.text((tx + dx, ty + dy), t_clean, fill=(30, 41, 59), font=font_sm)

    for ds in datasets:
        pts: list[tuple[float, float]] = []
        for idx in range(len(labels)):
            val = max(0.0, ds["data"][idx] if idx < len(ds["data"]) else 0.0)
            ang = -math.pi / 2 + (2 * math.pi * idx / len(labels))
            rr = radius * min(1.0, val / max_val)
            pts.append((cx + rr * math.cos(ang), cy + rr * math.sin(ang)))
        if len(pts) >= 3:
            draw.polygon(pts, outline=ds["rgb"])
            for p_idx in range(len(pts)):
                p1 = pts[p_idx]
                p2 = pts[(p_idx + 1) % len(pts)]
                draw.line([p1, p2], fill=ds["rgb"], width=3)
            for px, py in pts:
                draw.ellipse([px - 4, py - 4, px + 4, py + 4], fill=ds["rgb"])


def render_chart_png(
    *,
    chart_type: str,
    title: str,
    labels: list[str],
    datasets: list[dict[str, Any]],
    unit: str = "",
    output_path: str | Path | None = None,
    width: int = 1200,
    height: int = 680,
) -> bytes:
    """Vẽ biểu đồ NSCL/ISO sang bytes PNG (hỗ trợ bar, horizontal_bar, line, pie, pareto, radar)."""
    ctype = (chart_type or "bar").strip().lower()
    if ctype == "doughnut":
        ctype = "pie"
    if ctype not in _SUPPORTED_CHART_TYPES:
        ctype = "bar"

    clean_labels = [normalize_tcvn6909(str(x or "")).strip() or f"Mục {i + 1}" for i, x in enumerate(labels or [])]
    if not clean_labels:
        raise ValueError("Biểu đồ cần ít nhất 1 nhãn dữ liệu (`labels`).")

    norm_datasets: list[dict[str, Any]] = []
    for idx, raw_ds in enumerate(datasets or []):
        if not isinstance(raw_ds, dict):
            continue
        raw_vals = raw_ds.get("data") or []
        parsed_vals: list[float] = []
        for v in raw_vals:
            try:
                parsed_vals.append(float(v))
            except (TypeError, ValueError):
                parsed_vals.append(0.0)
        while len(parsed_vals) < len(clean_labels):
            parsed_vals.append(0.0)
        norm_datasets.append(
            {
                "label": normalize_tcvn6909(str(raw_ds.get("label") or "")).strip(),
                "data": parsed_vals[: len(clean_labels)],
                "rgb": _parse_hex_color(str(raw_ds.get("color") or ""), _PALETTE[idx % len(_PALETTE)]),
            }
        )
    if not norm_datasets:
        raise ValueError("Biểu đồ cần ít nhất 1 dãy số liệu (`datasets`).")

    w = max(720, min(2000, int(width)))
    h = max(420, min(1400, int(height)))
    img = Image.new("RGB", (w, h), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)

    font_title = _load_vietnamese_font(size=22, bold=True)
    font_sm = _load_vietnamese_font(size=14, bold=False)

    top_y = _draw_header_and_legend(
        draw,
        width=w,
        title=title,
        unit=unit,
        datasets=norm_datasets,
        font_title=font_title,
        font_small=font_sm,
    )
    plot_box = (82, top_y + 18, w - 48, h - 54)

    if ctype == "horizontal_bar":
        _draw_horizontal_bar_chart(draw, box=plot_box, labels=clean_labels, datasets=norm_datasets, font_sm=font_sm)
    elif ctype == "line":
        _draw_line_chart(draw, box=plot_box, labels=clean_labels, datasets=norm_datasets, font_sm=font_sm)
    elif ctype == "pareto":
        _draw_pareto_chart(draw, box=plot_box, labels=clean_labels, datasets=norm_datasets, font_sm=font_sm)
    elif ctype == "pie":
        _draw_pie_chart(draw, box=plot_box, labels=clean_labels, datasets=norm_datasets, font_sm=font_sm)
    elif ctype == "radar":
        _draw_radar_chart(draw, box=plot_box, labels=clean_labels, datasets=norm_datasets, font_sm=font_sm)
    else:
        _draw_bar_chart(draw, box=plot_box, labels=clean_labels, datasets=norm_datasets, font_sm=font_sm)

    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    png_bytes = buf.getvalue()

    if output_path is not None:
        out_p = Path(output_path)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_bytes(png_bytes)

    return png_bytes
