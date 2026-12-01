"""Chuyển đổi DOCX -> PDF -> PNG (tùy chọn khi có LibreOffice) để Gemini Vision kiểm tra trực quan Banner & Lề."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path


def find_libreoffice() -> str | None:
    """Tìm đường dẫn soffice (LibreOffice) trên Windows/Linux/macOS."""
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            return found
    win_candidates = [
        Path("C:/Program Files/LibreOffice/program/soffice.exe"),
        Path("C:/Program Files (x86)/LibreOffice/program/soffice.exe"),
    ]
    for path in win_candidates:
        if path.exists():
            return str(path)
    return None


def render_docx_preview_images(docx_path: str | Path, output_dir: str | Path, max_pages: int = 5) -> list[str]:
    """Chuyển file Word sang ảnh PNG từng trang nếu có LibreOffice; trả danh sách rỗng nếu không cài."""
    soffice = find_libreoffice()
    if not soffice:
        return []

    src = Path(docx_path)
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        subprocess.run(
            [soffice, "--headless", "--convert-to", "pdf", "--outdir", str(out_dir), str(src)],
            check=True,
            capture_output=True,
            timeout=60,
        )
    except Exception:
        return []

    pdf_path = out_dir / f"{src.stem}.pdf"
    if not pdf_path.exists():
        return []

    try:
        import pymupdf  # type: ignore
    except ImportError:
        return []

    images: list[str] = []
    with pymupdf.open(str(pdf_path)) as pdf:
        for idx, page in enumerate(pdf):
            if idx >= max_pages:
                break
            pix = page.get_pixmap(dpi=150)
            img_path = out_dir / f"{src.stem}_page_{idx + 1}.png"
            pix.save(str(img_path))
            images.append(str(img_path))
    return images
