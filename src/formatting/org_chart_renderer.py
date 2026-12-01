"""Trình vẽ biểu đồ cây cơ cấu tổ chức (OrgTree JSON -> PNG sắc nét hỗ trợ Unicode tiếng Việt TCVN 6909:2001)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from src.core.state import OrgNode, OrgTree


def _load_vietnamese_font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    candidates = (
        [
            "C:/Windows/Fonts/timesbd.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
            "C:/Windows/Fonts/seguisb.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
        ]
        if bold
        else [
            "C:/Windows/Fonts/times.ttf",
            "C:/Windows/Fonts/arial.ttf",
            "C:/Windows/Fonts/segoeui.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf",
        ]
    )
    for path in candidates:
        if Path(path).exists():
            return ImageFont.truetype(path, size=size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _wrap_text(text: str, max_chars: int = 20) -> list[str]:
    words = text.split()
    lines: list[str] = []
    cur = ""
    for w in words:
        trial = f"{cur} {w}".strip()
        if len(trial) <= max_chars or not cur:
            cur = trial
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    return lines[:3]


def render_org_tree_png(org_tree: OrgTree, output_path: str | Path, title: str = "SƠ ĐỒ CƠ CẤU TỔ CHỨC") -> Path:
    """Vẽ biểu đồ cây phân cấp phòng ban nhiều tầng trực tiếp ra ảnh PNG."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    nodes_by_level: dict[int, list[OrgNode]] = {}
    for node in org_tree.nodes:
        nodes_by_level.setdefault(node.level, []).append(node)
    if not nodes_by_level:
        nodes_by_level[0] = [OrgNode(id="root", name=org_tree.root_title, level=0)]

    levels = sorted(nodes_by_level.keys())
    max_per_row = max(len(v) for v in nodes_by_level.values())

    box_w = 210
    box_h = 76
    h_gap = 28
    v_gap = 64
    margin_x = 50
    top_title_h = 72

    width = max(900, margin_x * 2 + max_per_row * box_w + max(0, max_per_row - 1) * h_gap)
    height = top_title_h + len(levels) * box_h + max(0, len(levels) - 1) * v_gap + 60

    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)

    title_font = _load_vietnamese_font(22, bold=True)
    node_font = _load_vietnamese_font(15, bold=True)
    sub_font = _load_vietnamese_font(12, bold=False)

    # Tiêu đề sơ đồ
    bbox = draw.textbbox((0, 0), title, font=title_font)
    tw = bbox[2] - bbox[0]
    draw.text(((width - tw) // 2, 18), title, fill=(31, 78, 121), font=title_font)

    # Tính tọa độ từng nút theo tầng
    positions: dict[str, tuple[int, int, int, int]] = {}
    for row_idx, lvl in enumerate(levels):
        lvl_nodes = nodes_by_level[lvl]
        row_total_w = len(lvl_nodes) * box_w + max(0, len(lvl_nodes) - 1) * h_gap
        start_x = (width - row_total_w) // 2
        y0 = top_title_h + row_idx * (box_h + v_gap)
        for col_idx, node in enumerate(lvl_nodes):
            x0 = start_x + col_idx * (box_w + h_gap)
            positions[node.id] = (x0, y0, x0 + box_w, y0 + box_h)

    # Vẽ đường nối cha -> con vuông góc chuẩn sơ đồ tổ chức
    line_color = (47, 85, 151)
    for node in org_tree.nodes:
        if node.parent_id and node.parent_id in positions and node.id in positions:
            px0, py0, px1, py1 = positions[node.parent_id]
            cx0, cy0, cx1, cy1 = positions[node.id]
            p_mid_x = (px0 + px1) // 2
            c_mid_x = (cx0 + cx1) // 2
            mid_y = (py1 + cy0) // 2
            draw.line([(p_mid_x, py1), (p_mid_x, mid_y)], fill=line_color, width=2)
            draw.line([(p_mid_x, mid_y), (c_mid_x, mid_y)], fill=line_color, width=2)
            draw.line([(c_mid_x, mid_y), (c_mid_x, cy0)], fill=line_color, width=2)

    # Vẽ hộp nút
    for node in org_tree.nodes:
        if node.id not in positions:
            continue
        x0, y0, x1, y1 = positions[node.id]
        if node.level == 0:
            fill_bg = (31, 78, 121)
            text_color = (255, 255, 255)
            sub_color = (225, 238, 250)
        elif node.level == 1:
            fill_bg = (234, 241, 248)
            text_color = (20, 45, 80)
            sub_color = (70, 95, 130)
        else:
            fill_bg = (248, 250, 252)
            text_color = (30, 41, 59)
            sub_color = (90, 105, 125)

        draw.rounded_rectangle([x0, y0, x1, y1], radius=8, fill=fill_bg, outline=line_color, width=2)
        lines = _wrap_text(node.name, max_chars=21)
        sub_label = node.iso_role or (f"{node.headcount} nhân sự" if node.headcount else "")

        total_lines = len(lines) + (1 if sub_label else 0)
        cur_y = y0 + max(8, (box_h - total_lines * 18) // 2)
        for line in lines:
            lb = draw.textbbox((0, 0), line, font=node_font)
            lw = lb[2] - lb[0]
            draw.text((x0 + (box_w - lw) // 2, cur_y), line, fill=text_color, font=node_font)
            cur_y += 18
        if sub_label:
            sb = draw.textbbox((0, 0), sub_label, font=sub_font)
            sw = sb[2] - sb[0]
            draw.text((x0 + (box_w - sw) // 2, cur_y + 2), sub_label, fill=sub_color, font=sub_font)

    img.save(str(out), format="PNG")
    return out
