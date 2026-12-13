"""Chuyển đổi DOCX -> PDF -> PNG (tùy chọn khi có LibreOffice) để Gemini Vision kiểm tra trực quan Banner & Lề."""

from __future__ import annotations

import shutil
import subprocess
import threading
import time
from pathlib import Path


_LIBREOFFICE_CACHE_LOCK = threading.Lock()
_LIBREOFFICE_TTL_SECONDS = 60.0
_LIBREOFFICE_CACHE: tuple[float, str | None] | None = None


def find_libreoffice() -> str | None:
    """Tìm đường dẫn soffice (LibreOffice) trên Windows/Linux/macOS (cache TTL 60s)."""
    global _LIBREOFFICE_CACHE
    now = time.monotonic()
    with _LIBREOFFICE_CACHE_LOCK:
        if _LIBREOFFICE_CACHE is not None and (now - _LIBREOFFICE_CACHE[0]) < _LIBREOFFICE_TTL_SECONDS:
            return _LIBREOFFICE_CACHE[1]

    found_path: str | None = None
    for name in ("soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            found_path = found
            break
    if found_path is None:
        win_candidates = [
            Path("C:/Program Files/LibreOffice/program/soffice.exe"),
            Path("C:/Program Files (x86)/LibreOffice/program/soffice.exe"),
        ]
        for path in win_candidates:
            if path.exists():
                found_path = str(path)
                break

    with _LIBREOFFICE_CACHE_LOCK:
        _LIBREOFFICE_CACHE = (time.monotonic(), found_path)
    return found_path


def _clear_libreoffice_cache() -> None:
    """Xóa cache đường dẫn LibreOffice (phục vụ kiểm thử)."""
    global _LIBREOFFICE_CACHE
    with _LIBREOFFICE_CACHE_LOCK:
        _LIBREOFFICE_CACHE = None


find_libreoffice.cache_clear = _clear_libreoffice_cache  # type: ignore[attr-defined]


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
