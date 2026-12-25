"""External Tesseract OCR Engine kết nối repo `clone/tesseract` & nhân thực thi `tesseract` theo chuẩn MCP.

Hỗ trợ:
- Quét 100% trang PDF scan ảnh và PDF lai (chữ số + phụ lục scan dấu đỏ) không giới hạn số trang, 0 tốn quota API.
- Quét tệp ảnh đơn & đa trang (`.png`, `.jpg`, `.jpeg`, `.webp`, `.bmp`, `.tif`, `.tiff`).
- Tiền xử lý ảnh Pillow (nền trắng cho PNG trong suốt, phóng đại ảnh mờ, tăng tương phản, làm nét dấu tiếng Việt)
  + tự cứu trang xoay ngang 90°/270° và chuẩn hóa đầu ra sang Markdown chuẩn TCVN 6909:2001 (Unicode NFC).
"""

from __future__ import annotations

import logging
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any

from PIL import Image, ImageOps, ImageSequence, ImageStat

from src.core.settings import PROJECT_ROOT, get_settings
from src.formatting.tcvn6909_validator import normalize_tcvn6909

logger = logging.getLogger("iso_agent.tesseract_ocr")

IMAGE_OCR_EXTENSIONS: frozenset[str] = frozenset(
    {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"}
)
OCR_SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".pdf", *IMAGE_OCR_EXTENSIONS})

_ALNUM_RE = re.compile(r"[0-9A-Za-zÀ-ỹ]")
_TABLE_SPLIT_RE = re.compile(r"\t+|\s{3,}")


def _count_alnum(text: str) -> int:
    return len(_ALNUM_RE.findall(text or ""))


def _merge_page_ranges(ranges: list[tuple[int, int]]) -> list[str]:
    if not ranges:
        return []
    ordered = sorted((min(a, b), max(a, b)) for a, b in ranges)
    merged: list[list[int]] = [[ordered[0][0], ordered[0][1]]]
    for start, end in ordered[1:]:
        if start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return [f"{a}" if a == b else f"{a}-{b}" for a, b in merged]


def resolve_tesseract_repo_dir() -> Path | None:
    """Xác định thư mục repo `tesseract-ocr` đã clone bên ngoài dự án."""
    settings = get_settings()
    candidates: list[Path] = []
    if settings.tesseract_repo_dir.strip():
        candidates.append(Path(settings.tesseract_repo_dir.strip()))
    candidates.append(PROJECT_ROOT.parent / "clone" / "tesseract")
    for cand in candidates:
        if cand.exists() and cand.is_dir():
            return cand.resolve()
    return None


def resolve_tesseract_binary(repo_dir: Path | None = None) -> Path | None:
    """Tìm binary `tesseract` theo thứ tự: TESSERACT_CMD -> bản build trong clone repo -> PATH -> thư mục chuẩn."""
    settings = get_settings()
    candidates: list[Path] = []
    if settings.tesseract_cmd.strip():
        candidates.append(Path(settings.tesseract_cmd.strip()))
    repo = repo_dir if repo_dir is not None else resolve_tesseract_repo_dir()
    if repo is not None:
        for rel in (
            "build/bin/Release/tesseract.exe",
            "build/bin/tesseract.exe",
            "build/tesseract.exe",
            "build/tesseract",
            "tesseract.exe",
        ):
            candidates.append(repo / rel)
    which_bin = shutil.which("tesseract")
    if which_bin:
        candidates.append(Path(which_bin))
    for sys_path in (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        "/usr/bin/tesseract",
        "/usr/local/bin/tesseract",
    ):
        candidates.append(Path(sys_path))
    for cand in candidates:
        if cand.exists() and cand.is_file():
            return cand.resolve()
    return None


def _system_tessdata_candidates(binary_path: Path | None) -> list[Path]:
    out: list[Path] = []
    if binary_path is not None:
        out.append(binary_path.parent / "tessdata")
        out.append(binary_path.parent.parent / "share" / "tessdata")
    for p in (
        r"C:\Program Files\Tesseract-OCR\tessdata",
        r"C:\Program Files (x86)\Tesseract-OCR\tessdata",
        "/usr/share/tesseract-ocr/5/tessdata",
        "/usr/share/tesseract-ocr/4.00/tessdata",
        "/usr/share/tessdata",
    ):
        out.append(Path(p))
    return out


def _has_traineddata(folder: Path, lang_code: str = "eng") -> bool:
    return folder.exists() and folder.is_dir() and (folder / f"{lang_code}.traineddata").is_file()


def _auto_sync_repo_tessdata(repo_tessdata: Path, binary_path: Path | None) -> None:
    """Đồng bộ `vie.traineddata` / `eng.traineddata` từ hệ thống sang `clone/tesseract/tessdata` nếu thiếu."""
    if not repo_tessdata.exists() or not repo_tessdata.is_dir():
        return
    needed = [f for f in ("vie.traineddata", "eng.traineddata", "osd.traineddata") if not (repo_tessdata / f).is_file()]
    if not needed:
        return
    for sys_td in _system_tessdata_candidates(binary_path):
        if not sys_td.exists():
            continue
        for fname in list(needed):
            src = sys_td / fname
            dst = repo_tessdata / fname
            if src.is_file() and not dst.exists():
                try:
                    shutil.copy2(src, dst)
                    needed.remove(fname)
                except OSError as exc:
                    logger.debug("Không thể đồng bộ %s vào repo tessdata: %s", fname, exc)
        if not needed:
            break


def resolve_tessdata_dir(
    repo_dir: Path | None = None,
    binary_path: Path | None = None,
) -> Path | None:
    """Ưu tiên `tessdata` nằm trong repo `clone/tesseract` (chứa `vie.user-words` + `configs/iso_kb`)."""
    settings = get_settings()
    if settings.tesseract_tessdata_dir.strip():
        custom = Path(settings.tesseract_tessdata_dir.strip())
        if _has_traineddata(custom, "vie") or _has_traineddata(custom, "eng"):
            return custom.resolve()

    repo = repo_dir if repo_dir is not None else resolve_tesseract_repo_dir()
    bpath = binary_path if binary_path is not None else resolve_tesseract_binary(repo)
    if repo is not None:
        repo_td = repo / "tessdata"
        _auto_sync_repo_tessdata(repo_td, bpath)
        if _has_traineddata(repo_td, "vie") or _has_traineddata(repo_td, "eng"):
            return repo_td.resolve()

    for sys_td in _system_tessdata_candidates(bpath):
        if _has_traineddata(sys_td, "vie") or _has_traineddata(sys_td, "eng"):
            return sys_td.resolve()
    return None


def _detect_pdf_renderer() -> str:
    try:
        import pypdfium2  # noqa: F401

        return "pypdfium2"
    except Exception:
        return "pypdf_embedded_images"


def _probe_tesseract_cli_info(binary: Path, tessdata: Path | None) -> tuple[str, list[str]]:
    """Đọc dòng phiên bản và danh sách ngôn ngữ từ binary `tesseract`."""
    version_line = ""
    langs: list[str] = []
    try:
        ver_proc = subprocess.run(
            [str(binary), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
        )
        first_lines = [ln.strip() for ln in (ver_proc.stdout or ver_proc.stderr).splitlines() if ln.strip()]
        version_line = first_lines[0] if first_lines else ""
    except Exception as exc:
        logger.debug("Lỗi kiểm tra version Tesseract: %s", exc)

    lang_cmd = [str(binary), *(["--tessdata-dir", str(tessdata)] if tessdata else []), "--list-langs"]
    try:
        l_proc = subprocess.run(
            lang_cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=8,
            check=False,
        )
        langs = [
            ln.strip()
            for ln in (l_proc.stdout or "").splitlines()
            if ln.strip() and not ln.strip().lower().startswith("list of available languages")
        ]
    except Exception as exc:
        logger.debug("Lỗi liệt kê ngôn ngữ Tesseract: %s", exc)
    return version_line, langs


def get_tesseract_health() -> dict[str, Any]:
    """Kiểm tra trạng thái kết nối công cụ ngoài `tesseract_ocr_mcp` và repo `clone/tesseract`."""
    settings = get_settings()
    repo = resolve_tesseract_repo_dir()
    binary = resolve_tesseract_binary(repo)
    tessdata = resolve_tessdata_dir(repo, binary)
    version_line, langs = _probe_tesseract_cli_info(binary, tessdata) if binary else ("", [])
    user_words = (tessdata / "vie.user-words") if tessdata else None
    iso_cfg = (tessdata / "configs" / "iso_kb") if tessdata else None
    return {
        "server_name": "tesseract_ocr_mcp",
        "available": bool(binary and tessdata and langs),
        "prefer_tesseract": bool(settings.ocr_prefer_tesseract),
        "version": version_line,
        "binary_path": str(binary or ""),
        "repo_dir": str(repo) if repo else settings.tesseract_repo_dir,
        "repo_dir_exists": repo is not None,
        "tessdata_dir": str(tessdata or ""),
        "using_cloned_repo_tessdata": bool(repo and tessdata and tessdata.is_relative_to(repo)),
        "languages": sorted(langs),
        "supports_vietnamese": "vie" in langs,
        "supports_osd": "osd" in langs,
        "user_words_path": str(user_words) if (user_words and user_words.is_file()) else "",
        "iso_config_path": str(iso_cfg) if (iso_cfg and iso_cfg.is_file()) else "",
        "pdf_renderer": _detect_pdf_renderer(),
        "default_lang": settings.tesseract_lang,
        "default_dpi": int(settings.tesseract_dpi),
        "max_workers": max(1, min(8, int(settings.tesseract_max_workers or 3))),
        "checkpoint_batch_pages": max(1, min(200, int(settings.tesseract_checkpoint_batch_pages or 25))),
        "checkpoint_enabled": bool(settings.tesseract_enable_checkpoint),
        "max_ocr_upload_size_mb": max(1, int(settings.max_ocr_upload_size_mb or 250)),
        "supported_extensions": sorted(OCR_SUPPORTED_EXTENSIONS),
    }


def is_tesseract_ocr_ready() -> bool:
    """Kiểm tra nhanh (0 subprocess) xem binary Tesseract + `tessdata` đã sẵn sàng chưa."""
    repo = resolve_tesseract_repo_dir()
    binary = resolve_tesseract_binary(repo)
    if binary is None:
        return False
    tessdata = resolve_tessdata_dir(repo, binary)
    return tessdata is not None


def _composite_white_and_grayscale(img: Image.Image) -> Image.Image:
    """Trải nền trắng cho ảnh RGBA/LA/P trước khi chuyển sang thang xám để tránh chữ đen biến mất trên nền trong suốt."""
    fixed = ImageOps.exif_transpose(img)
    if fixed.mode in ("RGBA", "LA") or (fixed.mode == "P" and "transparency" in fixed.info):
        rgba = fixed.convert("RGBA")
        white_bg = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        white_bg.alpha_composite(rgba)
        return white_bg.convert("L")
    return fixed.convert("L")


def _estimate_ink_ratio(gray_img: Image.Image) -> float:
    """Đo tỷ lệ điểm ảnh tối (< 215) và độ lệch chuẩn để nhận biết trang giấy trắng tinh (0 mực)."""
    thumb = gray_img.resize((min(240, max(1, gray_img.width)), min(320, max(1, gray_img.height))))
    stat = ImageStat.Stat(thumb)
    stddev = float(stat.stddev[0]) if stat.stddev else 0.0
    if stddev < 2.0:
        return 0.0
    hist = thumb.histogram()
    total_px = max(1, sum(hist))
    dark_px = sum(hist[:215])
    return round(dark_px / total_px, 5)


def _preprocess_scan_image(img: Image.Image) -> tuple[Image.Image, float]:
    """Chuẩn hóa ảnh scan không làm vỡ nét dấu tiếng Việt (giữ nguyên dải xám tự nhiên cho Leptonica Otsu LSTM)."""
    gray = _composite_white_and_grayscale(img)
    ink_ratio = _estimate_ink_ratio(gray)
    if ink_ratio <= 0.0005:
        return gray, ink_ratio
    w, h = gray.size
    if 0 < w < 1450:
        scale = min(2.2, 1750.0 / max(1, w))
        gray = gray.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.BICUBIC)
    lo, hi = gray.getextrema()
    if (hi - lo) < 160 and hi > lo:
        gray = ImageOps.autocontrast(gray, cutoff=0)
    return gray, ink_ratio


def _resolve_effective_lang(requested_lang: str, tessdata_dir: Path) -> str:
    parts = [p.strip() for p in (requested_lang or "vie").split("+") if p.strip()]
    valid = [p for p in parts if (tessdata_dir / f"{p}.traineddata").is_file()]
    if valid:
        return "+".join(valid)
    if (tessdata_dir / "vie.traineddata").is_file():
        return "vie"
    return "eng"


def _invoke_tesseract_on_pil(
    processed_img: Image.Image,
    *,
    binary_path: Path,
    tessdata_dir: Path,
    lang: str,
    psm: int = 6,
    timeout_seconds: int = 60,
) -> str:
    """Gọi tiến trình ngoài `tesseract.exe` với `--tessdata-dir` và từ điển ISO từ `clone/tesseract`."""
    eff_lang = _resolve_effective_lang(lang, tessdata_dir)
    with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        processed_img.save(str(tmp_path), format="PNG")
        cmd: list[str] = [
            str(binary_path),
            str(tmp_path),
            "stdout",
            "--tessdata-dir",
            str(tessdata_dir),
            "-l",
            eff_lang,
            "--oem",
            "1",
            "--psm",
            str(psm),
            "-c",
            "preserve_interword_spaces=1",
        ]
        user_words = tessdata_dir / "vie.user-words"
        if user_words.is_file():
            cmd.extend(["--user-words", str(user_words)])
        iso_cfg = tessdata_dir / "configs" / "iso_kb"
        if iso_cfg.is_file():
            cmd.append(str(iso_cfg))

        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_seconds,
            check=False,
        )
        if proc.returncode != 0 and not (proc.stdout or "").strip():
            logger.warning("Tesseract CLI trả mã %s: %s", proc.returncode, (proc.stderr or "").strip()[:240])
        return (proc.stdout or "").strip()
    finally:
        tmp_path.unlink(missing_ok=True)


def _ocr_pil_with_orientation_rescue(
    raw_img: Image.Image,
    *,
    binary_path: Path,
    tessdata_dir: Path,
    lang: str,
    psm: int = 6,
) -> tuple[str, float]:
    """Chạy OCR trang ảnh kèm cơ chế tự thử `--psm 3` và xoay 90°/270° khi trang biểu mẫu nằm ngang."""
    pre_img, ink_ratio = _preprocess_scan_image(raw_img)
    if ink_ratio <= 0.0005:
        return "", ink_ratio

    text = _invoke_tesseract_on_pil(
        pre_img,
        binary_path=binary_path,
        tessdata_dir=tessdata_dir,
        lang=lang,
        psm=psm,
    )
    if _count_alnum(text) >= 24:
        return text, ink_ratio

    alt_text = _invoke_tesseract_on_pil(
        pre_img,
        binary_path=binary_path,
        tessdata_dir=tessdata_dir,
        lang=lang,
        psm=3,
    )
    best = alt_text if _count_alnum(alt_text) > _count_alnum(text) else text
    if _count_alnum(best) >= 24 or ink_ratio < 0.004:
        return best, ink_ratio

    for angle in (90, 270):
        rot_img = pre_img.rotate(angle, expand=True)
        rot_text = _invoke_tesseract_on_pil(
            rot_img,
            binary_path=binary_path,
            tessdata_dir=tessdata_dir,
            lang=lang,
            psm=6,
        )
        if _count_alnum(rot_text) > _count_alnum(best) + 12:
            best = rot_text
    return best, ink_ratio


def _promote_heading_line(line: str) -> str:
    s = line.strip()
    if not s or s.startswith("#") or len(s) > 160:
        return s
    if re.match(r"^(CHƯƠNG\s+[IVXLCDM\d]+|PHẦN\s+[IVXLCDM\d]+|PHỤ\s+LỤC\b)", s, flags=re.IGNORECASE):
        return f"### {s}"
    if re.match(r"^(Điều\s+\d+\.?|[A-Z]\.\s+[A-ZÀ-Ỹ])", s):
        return f"#### {s}"
    if re.match(r"^(\d+\.\d+(?:\.\d+)?\s+[A-ZÀ-Ỹa-zà-ỹ])", s) and not s.endswith("."):
        return f"#### {s}"
    return s


def _flush_table_buffer(buf: list[list[str]], out_blocks: list[str]) -> None:
    if len(buf) < 2:
        for row in buf:
            out_blocks.append(" ".join(row))
        buf.clear()
        return
    col_cnt = max(len(r) for r in buf)
    padded = [r + [""] * (col_cnt - len(r)) for r in buf]
    hdr = [c.replace("|", "\\|").strip() or f"Cột {i + 1}" for i, c in enumerate(padded[0])]
    lines = [
        "| " + " | ".join(hdr) + " |",
        "| " + " | ".join(["---"] * col_cnt) + " |",
    ]
    for row in padded[1:]:
        lines.append("| " + " | ".join(c.replace("|", "\\|").strip() for c in row) + " |")
    out_blocks.append("\n".join(lines))
    buf.clear()


def _format_ocr_text_to_markdown(raw_text: str) -> str:
    """Chuẩn hóa kết quả OCR sang Markdown sạch chuẩn TCVN 6909:2001 (khôi phục bảng nhiều cột & đề mục)."""
    cleaned = normalize_tcvn6909(raw_text or "")
    if not cleaned.strip():
        return ""
    out_blocks: list[str] = []
    table_buf: list[list[str]] = []
    for raw_ln in cleaned.splitlines():
        stripped = raw_ln.strip()
        if not stripped:
            _flush_table_buffer(table_buf, out_blocks)
            continue
        if "|" in stripped and stripped.count("|") >= 2:
            cells = [c.strip() for c in stripped.strip("|").split("|")]
            if any(cells):
                table_buf.append(cells)
                continue
        cols = [c.strip() for c in _TABLE_SPLIT_RE.split(stripped) if c.strip()]
        if 2 <= len(cols) <= 8 and sum(len(c) for c in cols) <= 180:
            table_buf.append(cols)
            continue
        _flush_table_buffer(table_buf, out_blocks)
        out_blocks.append(_promote_heading_line(stripped))
    _flush_table_buffer(table_buf, out_blocks)
    return "\n\n".join(b for b in out_blocks if b.strip()).strip()


def ocr_image_to_markdown_tesseract(
    image_path: str | Path,
    *,
    lang: str = "",
    psm: int = 6,
) -> tuple[str, dict[str, Any]]:
    """Quét OCR 1 tệp ảnh đơn hoặc TIFF nhiều khung (`.png`, `.jpg`, `.webp`, `.tif`, `.tiff`) sang Markdown."""
    t0 = time.perf_counter()
    settings = get_settings()
    path = Path(image_path)
    if not path.exists():
        return "", {"file_name": path.name, "is_complete": False, "error": "file_not_found"}

    repo = resolve_tesseract_repo_dir()
    binary = resolve_tesseract_binary(repo)
    tessdata = resolve_tessdata_dir(repo, binary)
    if binary is None or tessdata is None:
        return "", {"file_name": path.name, "is_complete": False, "error": "tesseract_unavailable"}

    eff_lang = lang.strip() or settings.tesseract_lang
    frame_mds: list[str] = []
    missing_frames: list[tuple[int, int]] = []
    blank_frames = 0

    with Image.open(str(path)) as img:
        frames = [frame.copy() for frame in ImageSequence.Iterator(img)]

    total_frames = max(1, len(frames))
    for idx, frame in enumerate(frames, start=1):
        raw_txt, ink = _ocr_pil_with_orientation_rescue(
            frame,
            binary_path=binary,
            tessdata_dir=tessdata,
            lang=eff_lang,
            psm=psm,
        )
        md = _format_ocr_text_to_markdown(raw_txt)
        if md:
            prefix = f"## Trang {idx}/{total_frames}\n\n" if total_frames > 1 else ""
            frame_mds.append(f"{prefix}{md}")
        elif ink <= 0.0015:
            blank_frames += 1
        else:
            missing_frames.append((idx, idx))

    missing_strs = _merge_page_ranges(missing_frames)
    covered = len(frame_mds) + blank_frames
    report: dict[str, Any] = {
        "file_name": path.name,
        "engine": "tesseract_mcp_ocr",
        "repo_dir": str(repo) if repo else "",
        "tessdata_dir": str(tessdata),
        "binary_path": str(binary),
        "lang": eff_lang,
        "total_pages": total_frames,
        "target_pages": total_frames,
        "covered_pages": covered,
        "digital_pages": 0,
        "ocr_pages": len(frame_mds),
        "blank_pages": blank_frames,
        "missing_page_ranges": missing_strs,
        "is_complete": len(missing_strs) == 0 and len(frame_mds) > 0,
        "coverage_ratio": round(covered / max(1, total_frames), 4),
        "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
    }
    return "\n\n".join(frame_mds).strip(), report


def _extract_pypdf_page_texts(pdf_path: Path) -> list[str]:
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(pdf_path))
        if reader.is_encrypted:
            return []
        return [(page.extract_text() or "").strip() for page in reader.pages]
    except Exception as exc:
        logger.debug("pypdf không đọc được lớp chữ '%s': %s", pdf_path.name, exc)
        return []


def _render_pdf_page_pil(
    pdf_doc: Any | None,
    pypdf_reader: Any | None,
    page_index0: int,
    dpi: int,
) -> Image.Image | None:
    """Dựng 1 trang PDF sang ảnh PIL ở độ phân giải `dpi` bằng `pypdfium2` (fallback sang ảnh nhúng `pypdf`)."""
    if pdf_doc is not None:
        page = pdf_doc[page_index0]
        bitmap = page.render(scale=max(1.5, float(dpi) / 72.0))
        return bitmap.to_pil()
    if pypdf_reader is not None and page_index0 < len(pypdf_reader.pages):
        p_obj = pypdf_reader.pages[page_index0]
        imgs = list(getattr(p_obj, "images", []) or [])
        if imgs and getattr(imgs[0], "image", None) is not None:
            return imgs[0].image.copy()
    return None


def _open_pdf_document(path: Path) -> tuple[Any | None, Any | None, int]:
    try:
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(str(path))
        return doc, None, len(doc)
    except Exception as exc:
        logger.warning("pypdfium2 không mở được '%s', chuyển sang pypdf fallback: %s", path.name, exc)
        from pypdf import PdfReader

        reader = PdfReader(str(path))
        return None, reader, len(reader.pages)


def ocr_pdf_to_markdown_tesseract(
    pdf_path: str | Path,
    *,
    dpi: int = 0,
    lang: str = "",
    min_digital_chars: int = 80,
    force_ocr_all_pages: bool = False,
    max_workers: int = 0,
    batch_pages: int = 0,
    use_checkpoint: bool | None = None,
    checkpoint_dir: Path | None = None,
    progress_callback: Any | None = None,
    cancel_event: Any | None = None,
) -> tuple[str, dict[str, Any]]:
    """Quét 100% số trang PDF (`1..N`) đa luồng kèm checkpoint/resume theo từng lô trang."""
    path = Path(pdf_path)
    repo = resolve_tesseract_repo_dir()
    binary = resolve_tesseract_binary(repo) if path.exists() else None
    tessdata = resolve_tessdata_dir(repo, binary) if binary else None
    if not path.exists() or binary is None or tessdata is None:
        err = "file_not_found" if not path.exists() else "tesseract_unavailable"
        return "", {"file_name": path.name, "is_complete": False, "error": err}

    from src.tools.tesseract_ocr_jobs import run_parallel_checkpointed_pdf_ocr

    return run_parallel_checkpointed_pdf_ocr(
        pdf_path=path,
        dpi=dpi,
        lang=lang,
        binary=binary,
        tessdata=tessdata,
        repo=repo,
        min_digital_chars=min_digital_chars,
        force_ocr_all_pages=force_ocr_all_pages,
        max_workers=max_workers,
        batch_pages=batch_pages,
        use_checkpoint=use_checkpoint,
        checkpoint_dir=checkpoint_dir,
        progress_callback=progress_callback,
        cancel_event=cancel_event,
        extract_digital_texts_fn=_extract_pypdf_page_texts,
        open_pdf_fn=_open_pdf_document,
        render_page_fn=_render_pdf_page_pil,
        ocr_pil_fn=_ocr_pil_with_orientation_rescue,
        format_md_fn=_format_ocr_text_to_markdown,
        count_alnum_fn=_count_alnum,
        merge_ranges_fn=_merge_page_ranges,
    )


def ocr_file_to_markdown_tesseract(
    file_path: str | Path,
    *,
    dpi: int = 0,
    lang: str = "",
    force_ocr_all_pages: bool = False,
    max_workers: int = 0,
    batch_pages: int = 0,
) -> dict[str, Any]:
    """Điểm vào thống nhất của MCP cho mọi tệp `.pdf` hoặc tệp ảnh scan cục bộ."""
    path = Path(file_path)
    suffix = path.suffix.lower()
    if not path.exists():
        raise FileNotFoundError(f"Không tìm thấy tệp cần OCR: '{path}'.")
    if suffix == ".pdf":
        md, rep = ocr_pdf_to_markdown_tesseract(
            path,
            dpi=dpi,
            lang=lang,
            force_ocr_all_pages=force_ocr_all_pages,
            max_workers=max_workers,
            batch_pages=batch_pages,
        )
    elif suffix in IMAGE_OCR_EXTENSIONS:
        md, rep = ocr_image_to_markdown_tesseract(path, lang=lang)
    else:
        raise ValueError(
            f"Định dạng '{suffix}' không phải PDF/ảnh scan. Hỗ trợ OCR: {', '.join(sorted(OCR_SUPPORTED_EXTENSIONS))}."
        )
    return {
        "ok": bool(md.strip()),
        "file_name": path.name,
        "file_path": str(path),
        "char_count": len(md),
        "markdown": md,
        "ocr_report": rep,
    }


def ocr_drive_file_to_markdown(
    drive_file_id: str,
    *,
    dpi: int = 0,
    lang: str = "",
    force_ocr_all_pages: bool = False,
) -> dict[str, Any]:
    """Tải trực tiếp tệp từ Google Drive theo `drive_file_id` và quét 100% số trang bằng `tesseract_ocr_mcp`."""
    clean_id = (drive_file_id or "").strip()
    if not clean_id:
        raise ValueError("`drive_file_id` không được để trống.")
    from src.tools.drive_tree_tools import GoogleDriveTreeService

    local_path = GoogleDriveTreeService().download_file_to_local(clean_id)
    if Path(local_path).suffix.lower() in OCR_SUPPORTED_EXTENSIONS:
        res = ocr_file_to_markdown_tesseract(
            local_path,
            dpi=dpi,
            lang=lang,
            force_ocr_all_pages=force_ocr_all_pages,
        )
        return {**res, "drive_file_id": clean_id}

    from src.tools.markdown_converter import convert_file_to_structured_markdown

    conv = convert_file_to_structured_markdown(local_path)
    return {
        "ok": bool(conv.markdown_body.strip()),
        "drive_file_id": clean_id,
        "file_name": Path(local_path).name,
        "file_path": str(local_path),
        "char_count": len(conv.markdown_body),
        "markdown": conv.markdown_body,
        "ocr_report": conv.ocr_report or {"engine": conv.converter_engine, "is_complete": conv.ocr_is_complete},
    }


def ocr_and_ingest_to_rag(
    *,
    source_type: str,
    file_id_or_path: str,
    bucket_id: str = "",
    dpi: int = 0,
    lang: str = "",
    force_ocr_all_pages: bool = False,
    db: Any | None = None,
    router: Any | None = None,
) -> dict[str, Any]:
    """Tool MCP trọn gói: lấy tài liệu từ Google Drive hoặc tệp cục bộ -> Tesseract OCR 100% trang -> nạp thẳng vào Kho Tri Thức RAG."""
    stype = (source_type or "local").strip().lower()
    if stype == "drive":
        ocr_res = ocr_drive_file_to_markdown(
            file_id_or_path,
            dpi=dpi,
            lang=lang,
            force_ocr_all_pages=force_ocr_all_pages,
        )
    elif stype == "local":
        local_p = Path(file_id_or_path)
        if local_p.suffix.lower() in OCR_SUPPORTED_EXTENSIONS:
            ocr_res = ocr_file_to_markdown_tesseract(
                local_p,
                dpi=dpi,
                lang=lang,
                force_ocr_all_pages=force_ocr_all_pages,
            )
        else:
            from src.tools.markdown_converter import convert_file_to_structured_markdown

            conv = convert_file_to_structured_markdown(local_p, router=router)
            ocr_res = {
                "ok": bool(conv.markdown_body.strip()),
                "file_name": local_p.name,
                "file_path": str(local_p),
                "char_count": len(conv.markdown_body),
                "markdown": conv.markdown_body,
                "ocr_report": conv.ocr_report or {"engine": conv.converter_engine, "is_complete": True},
            }
    else:
        raise ValueError("`source_type` chỉ nhận 'drive' hoặc 'local'.")

    md_text = str(ocr_res.get("markdown") or "").strip()
    if not md_text:
        return {**ocr_res, "ingested": False, "chunks_added": 0, "bucket_id": bucket_id}

    from src.knowledge.ingestion import classify_document_to_bucket, ingest_text_to_bucket
    from src.knowledge.rag_pipeline import clear_rag_vector_cache

    fname = str(ocr_res.get("file_name") or Path(file_id_or_path).name)
    resolved_bucket = bucket_id.strip() or classify_document_to_bucket(
        path_hint=str(file_id_or_path),
        file_name=fname,
        text_preview=md_text[:2500],
    )
    rep = dict(ocr_res.get("ocr_report") or {})
    extra_meta: dict[str, Any] = {
        "converter_engine": str(rep.get("engine") or "tesseract_mcp_ocr"),
        "ocr_source_type": stype,
        "ocr_total_pages": int(rep.get("total_pages") or 1),
        "ocr_covered_pages": int(rep.get("covered_pages") or 1),
        "ocr_is_complete": bool(rep.get("is_complete", True)),
        "ocr_missing_pages": list(rep.get("missing_page_ranges") or []),
    }
    if stype == "drive":
        extra_meta["drive_file_id"] = str(file_id_or_path).strip()

    chunks_added = ingest_text_to_bucket(
        raw_text=md_text,
        source_name=fname,
        bucket_id=resolved_bucket,
        extra_metadata=extra_meta,
        db=db,
        router=router,
        caller_agent="librarian",
    )
    clear_rag_vector_cache()
    return {
        "ok": True,
        "ingested": chunks_added > 0,
        "source_type": stype,
        "file_name": fname,
        "bucket_id": resolved_bucket,
        "chunks_added": chunks_added,
        "char_count": len(md_text),
        "ocr_report": rep,
        "markdown_preview": md_text[:1200],
    }
