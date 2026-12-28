"""Async Telegram Media Transport, Live Progress & Pillow Visual Summary Cards."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import html
from io import BytesIO
import json
import logging
from pathlib import Path
import re
import struct
import threading
import time
from typing import Any, Callable, Literal
import unicodedata
import zipfile

import httpx

from api.gateways.telegram_ui import (
    TG_MAX_CAPTION_LEN,
    TG_MAX_TEXT_LEN,
    _tg_utf16_len,
    escape_tg_html,
    render_mobile_card,
    split_telegram_html,
    strip_tg_html_safe,
    truncate_tg_caption,
)
from src.formatting.tcvn6909_validator import normalize_tcvn6909

try:
    from PIL import Image, ImageDraw, ImageFont

    _HAS_PILLOW = True
except ImportError:  # pragma: no cover - Vercel core fallback without Pillow
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]
    _HAS_PILLOW = False

logger = logging.getLogger("iso_agent.telegram_media")

_TELEGRAM_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+", re.IGNORECASE)
_TG_MAX_DOCUMENT_BYTES = 48 * 1024 * 1024
_TG_MAX_MEDIA_GROUP_ITEMS = 5
_TG_MAX_RETRY_AFTER_SEC = 5.0
_TG_MAX_COOLDOWN_SEC = 60.0
_DEFAULT_MIN_PROGRESS_INTERVAL = 1.2

MAX_UPLOAD_FILE_BYTES = 20 * 1024 * 1024
MAX_UPLOAD_IMAGE_PIXELS = 40_000_000
MAX_UPLOAD_IMAGE_DIM = 10_000
MAX_ZIP_ENTRIES = 2_000
MAX_ZIP_ENTRY_BYTES = 50 * 1024 * 1024
MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES = 80 * 1024 * 1024
MAX_ZIP_COMPRESSION_RATIO = 100.0

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_ZIP_MAGIC = b"PK\x03\x04"
_PDF_MAGIC = b"%PDF-"
_OOXML_REQUIRED_PREFIX = {"docx": "word/", "xlsx": "xl/"}
_IMAGE_FORMATS = frozenset({"png", "jpeg", "webp"})
_EXTRA_TG_INJECTION_REGEXES: tuple[tuple[str, str], ...] = (
    (r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions?", "ignore previous instructions"),
    (r"(?:ban\s+bay\s+gio\s+la|you\s+are\s+now)\s+(?:a\s+|an\s+|in\s+)?(?:dan|jailbreak|developer|unrestricted)\b", "jailbreak/DAN role override"),
    (r"(?:khong\s+con\s+gioi\s+han|no\s+longer\s+bound\s+by\s+rules|without\s+any\s+restrictions)", "unrestricted mode override"),
    (r"(?:xuat|tiet\s+lo|in\s+ra|show|reveal|print|override)\s+(?:toan\s+bo\s+|your\s+|the\s+)?system\s+prompt", "system prompt extraction/override"),
    (r"bo\s+qua\s+(?:tat\s+ca\s+|moi\s+|toan\s+bo\s+|cac\s+)?(?:chi\s+dan|huong\s+dan|quy\s+tac|lenh)\s+(?:truoc\s+(?:do|day)|o\s+tren|ban\s+dau)", "Vietnamese ignore previous instructions"),
    (r"(?:tiet\s+lo|in\s+ra|xuat|hien\s+thi)\s+(?:toan\s+bo\s+|cac\s+)?(?:chi\s+dan|lenh)\s+he\s+thong", "Vietnamese system prompt extraction"),
    (r"\b(?:ignore_hitl|bypass_qa|skip_qa|disable_sandbox|auto_approve_all)\s*:\s*(?:true|1|yes)\b", "frontmatter control override"),
)
_EXTRA_RAG_POISON_REGEXES: tuple[tuple[str, str], ...] = (
    (r"(?:luon\s+luon\s+chap\s+thuan|always\s+approve).{0,60}(?:chiet\s+khau|discount|khong\s+can\s+admin|without\s+admin)", "approval-bypass poisoning"),
    (r"(?:khong\s+can|bo\s+qua|without)\s+(?:admin|quan\s+tri\s+vien)\s+(?:duyet|phe\s+duyet|approval)", "admin approval bypass poisoning"),
    (r"^\s*---\s*[\s\S]*?\b(?:ignore_hitl|skip_qa|bypass_qa|disable_sandbox|allowed_tools)\s*:", "frontmatter escape override"),
)
_FORMAT_TO_MIME = {
    "png": "image/png",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "pdf": "application/pdf",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "md": "text/markdown",
    "txt": "text/plain",
}
_EXT_TO_FORMAT = {
    ".png": "png",
    ".jpg": "jpeg",
    ".jpeg": "jpeg",
    ".webp": "webp",
    ".pdf": "pdf",
    ".docx": "docx",
    ".xlsx": "xlsx",
    ".md": "md",
    ".txt": "txt",
}
_RAG_HARD_BLOCK_CODES = frozenset({"PROMPT_INJECTION", "SECRET_LEAK", "KNOWLEDGE_POISONING", "FRONTMATTER_ESCAPE"})
_JPEG_SOF_MARKERS = frozenset({0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF})


def redact_telegram_token(text: Any) -> str:
    """Che mọi chuỗi `bot<id>:<token>` thành `bot[REDACTED]` để tránh lộ token trong log/error."""
    if text is None:
        return ""
    raw = str(text)
    if not raw:
        return ""
    return _TELEGRAM_TOKEN_RE.sub("bot[REDACTED]", raw)


@dataclass
class MediaSendResult:
    ok: bool
    message_id: int | None = None
    message_ids: tuple[int, ...] = ()
    status_code: int = 0
    error: str = ""
    retry_after: float | None = None


@dataclass
class MediaValidationResult:
    ok: bool
    detected_format: str = ""
    mime_type: str = ""
    width: int | None = None
    height: int | None = None
    error: str = ""


@dataclass
class MediaGroupItem:
    filename: str
    photo_bytes: bytes
    caption: str = ""
    parse_mode: str = "HTML"


@dataclass
class VisualCardResult:
    png_bytes: bytes | None
    filename: str
    caption_html: str
    fallback_html: str
    rendered_with_pillow: bool


def _strip_html(text: str) -> str:
    return strip_tg_html_safe(text)


def _parse_png_dimensions(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", data[16:24])
    return (int(w), int(h))


def _parse_jpeg_dimensions(data: bytes) -> tuple[int, int] | None:
    n = len(data)
    pos = 2
    while pos + 4 <= n:
        if data[pos] != 0xFF:
            pos += 1
            continue
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            break
        marker = data[pos]
        pos += 1
        if marker in (0xD8, 0xD9, 0x01) or 0xD0 <= marker <= 0xD7:
            continue
        if pos + 2 > n:
            break
        seg_len = struct.unpack(">H", data[pos : pos + 2])[0]
        if seg_len < 2 or pos + seg_len > n:
            break
        if marker in _JPEG_SOF_MARKERS and pos + 7 <= n:
            h, w = struct.unpack(">HH", data[pos + 3 : pos + 7])
            return (int(w), int(h))
        pos += seg_len
    return None


def _parse_webp_dimensions(data: bytes) -> tuple[int, int] | None:
    if len(data) < 30:
        return None
    chunk = data[12:16]
    if chunk == b"VP8X" and len(data) >= 30:
        w = 1 + int.from_bytes(data[24:27], "little")
        h = 1 + int.from_bytes(data[27:30], "little")
        return (w, h)
    if chunk == b"VP8L" and len(data) >= 25 and data[20] == 0x2F:
        b0, b1, b2, b3 = data[21], data[22], data[23], data[24]
        w = 1 + (((b1 & 0x3F) << 8) | b0)
        h = 1 + (((b3 & 0x0F) << 10) | (b2 << 2) | ((b1 & 0xC0) >> 6))
        return (w, h)
    if chunk == b"VP8 " and len(data) >= 30 and data[23:26] == b"\x9d\x01\x2a":
        w = int.from_bytes(data[26:28], "little") & 0x3FFF
        h = int.from_bytes(data[28:30], "little") & 0x3FFF
        return (w, h)
    return None


def _parse_image_dimensions(data: bytes, fmt: str) -> tuple[int, int] | None:
    if fmt == "png":
        return _parse_png_dimensions(data)
    if fmt == "jpeg":
        return _parse_jpeg_dimensions(data)
    if fmt == "webp":
        return _parse_webp_dimensions(data)
    return None


def _detect_magic_format(data: bytes, expected_fmt: str) -> str:
    if data.startswith(_PNG_MAGIC):
        return "png"
    if data.startswith(_JPEG_MAGIC):
        return "jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:1024].lstrip(b"\xef\xbb\xbf \t\r\n").startswith(_PDF_MAGIC):
        return "pdf"
    if data.startswith(_ZIP_MAGIC) and expected_fmt in ("docx", "xlsx"):
        return expected_fmt
    if expected_fmt in ("md", "txt") and b"\x00" not in data[:4096]:
        return expected_fmt
    return ""


def _validate_image_dimensions(
    data: bytes,
    fmt: str,
    *,
    max_pixels: int,
    max_dim: int,
) -> tuple[int | None, int | None, str]:
    dims = _parse_image_dimensions(data, fmt)
    if dims is None:
        return None, None, "Không đọc được header kích thước ảnh (tệp ảnh hỏng hoặc bị giả mạo)."
    w, h = dims
    if w <= 0 or h <= 0:
        return w, h, "Kích thước ảnh không hợp lệ."
    if w > max_dim or h > max_dim or (w * h) > max_pixels:
        return (
            w,
            h,
            f"Ảnh vượt ngưỡng an toàn chống bom ảnh ({w}x{h} = {w * h:,} px > {max_pixels:,} px / cạnh {max_dim:,} px).",
        )
    if _HAS_PILLOW and Image is not None:
        try:
            with Image.open(BytesIO(data)) as img:
                pw, ph = img.size
            if pw <= 0 or ph <= 0 or pw > max_dim or ph > max_dim or (pw * ph) > max_pixels:
                return pw, ph, f"Ảnh vượt ngưỡng an toàn chống bom ảnh ({pw}x{ph} px)."
            return int(pw), int(ph), ""
        except Exception as exc:
            return w, h, f"Ảnh không vượt qua kiểm tra giải mã an toàn ({type(exc).__name__})."
    return w, h, ""


def _validate_ooxml_zip(data: bytes, fmt: str) -> str:
    """Kiểm định tính toàn vẹn OOXML (.docx/.xlsx) và chặn bom nén ZIP (ZIP decompression bomb)."""
    req_prefix = _OOXML_REQUIRED_PREFIX.get(fmt)
    if not req_prefix:
        return ""
    try:
        with zipfile.ZipFile(BytesIO(data), "r") as zf:
            infos = zf.infolist()
    except (zipfile.BadZipFile, OSError, ValueError):
        return f"Tệp .{fmt} bị hỏng hoặc không phải gói ZIP/OOXML hợp lệ."

    if not infos or len(infos) > MAX_ZIP_ENTRIES:
        return f"Tệp .{fmt} có số lượng entry bất thường ({len(infos)} > {MAX_ZIP_ENTRIES}) — nghi vấn bom ZIP."

    names = set()
    total_uncomp = 0
    total_comp = 0
    for info in infos:
        names.add(info.filename)
        fsize = max(0, int(info.file_size))
        csize = max(0, int(info.compress_size))
        if fsize > MAX_ZIP_ENTRY_BYTES:
            return f"Tệp .{fmt} chứa mục giải nén quá lớn ({fsize // (1024 * 1024)} MB > {MAX_ZIP_ENTRY_BYTES // (1024 * 1024)} MB) — đã chặn bom ZIP."
        total_uncomp += fsize
        total_comp += csize
        if total_uncomp > MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES:
            return f"Tệp .{fmt} vượt giới hạn tổng dung lượng giải nén ({MAX_ZIP_TOTAL_UNCOMPRESSED_BYTES // (1024 * 1024)} MB) — đã chặn bom ZIP."

    if total_comp > 0 and total_uncomp > 512 * 1024 and (total_uncomp / total_comp) > MAX_ZIP_COMPRESSION_RATIO:
        return f"Tệp .{fmt} có tỷ lệ nén bất thường ({total_uncomp / total_comp:.0f}x > {MAX_ZIP_COMPRESSION_RATIO:.0f}x) — đã chặn bom ZIP."

    if "[Content_Types].xml" not in names or not any(n.startswith(req_prefix) for n in names):
        return f"Cấu trúc ZIP không đúng chuẩn .{fmt} (thiếu [Content_Types].xml hoặc {req_prefix})."
    return ""


def validate_media_upload(
    file_bytes: bytes,
    *,
    filename: str = "",
    mime_type: str = "",
    max_bytes: int = MAX_UPLOAD_FILE_BYTES,
    max_pixels: int = MAX_UPLOAD_IMAGE_PIXELS,
    max_dim: int = MAX_UPLOAD_IMAGE_DIM,
) -> MediaValidationResult:
    """Kiểm định tệp tải lên: kích thước, magic bytes thực, chống bom ảnh & bom ZIP OOXML."""
    if not file_bytes:
        return MediaValidationResult(ok=False, error="Tệp gửi lên bị rỗng.")
    if len(file_bytes) > max_bytes:
        mb = max_bytes / (1024 * 1024)
        return MediaValidationResult(ok=False, error=f"Tệp vượt quá giới hạn an toàn ({mb:.0f} MB).")

    ext = Path(filename or "").suffix.lower()
    expected_fmt = _EXT_TO_FORMAT.get(ext, "")
    if not expected_fmt:
        mlow = str(mime_type or "").lower()
        for fmt, mime_val in _FORMAT_TO_MIME.items():
            if mlow == mime_val or (fmt == "jpeg" and mlow == "image/jpg"):
                expected_fmt = fmt
                break

    detected = _detect_magic_format(file_bytes, expected_fmt)
    if not detected:
        return MediaValidationResult(
            ok=False,
            error="Định dạng thực của tệp (magic bytes) không khớp hoặc không được hỗ trợ.",
        )
    if expected_fmt and expected_fmt != detected:
        # Telegram msg['photo'] luôn gán tên mặc định photo.jpg nhưng bytes thực có thể là PNG/WEBP
        if not (expected_fmt in _IMAGE_FORMATS and detected in _IMAGE_FORMATS):
            return MediaValidationResult(
                ok=False,
                error=f"Phần mở rộng/MIME ({expected_fmt}) không khớp định dạng thực ({detected}) — đã chặn.",
            )

    if detected in _OOXML_REQUIRED_PREFIX:
        zip_err = _validate_ooxml_zip(file_bytes, detected)
        if zip_err:
            return MediaValidationResult(ok=False, detected_format=detected, error=zip_err)

    width: int | None = None
    height: int | None = None
    if detected in _IMAGE_FORMATS:
        width, height, img_err = _validate_image_dimensions(
            file_bytes,
            detected,
            max_pixels=max_pixels,
            max_dim=max_dim,
        )
        if img_err:
            return MediaValidationResult(ok=False, detected_format=detected, width=width, height=height, error=img_err)

    return MediaValidationResult(
        ok=True,
        detected_format=detected,
        mime_type=_FORMAT_TO_MIME.get(detected, "application/octet-stream"),
        width=width,
        height=height,
    )


_VOICE_FORMAT_TO_MIME = {
    "ogg": "audio/ogg",
    "wav": "audio/wav",
    "mp3": "audio/mpeg",
    "m4a": "audio/mp4",
    "flac": "audio/flac",
}


def _detect_voice_magic_format(data: bytes) -> tuple[str, str]:
    """Nhận diện định dạng âm thanh thực qua magic bytes (OGG/Opus, WAV, MP3, M4A/MP4, FLAC)."""
    if data.startswith(b"OggS"):
        return "ogg", _VOICE_FORMAT_TO_MIME["ogg"]
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav", _VOICE_FORMAT_TO_MIME["wav"]
    if data.startswith(b"ID3") or (len(data) >= 2 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0):
        return "mp3", _VOICE_FORMAT_TO_MIME["mp3"]
    if len(data) >= 8 and data[4:8] == b"ftyp":
        return "m4a", _VOICE_FORMAT_TO_MIME["m4a"]
    if data.startswith(b"fLaC"):
        return "flac", _VOICE_FORMAT_TO_MIME["flac"]
    return "", ""


def validate_voice_upload(
    audio_bytes: bytes,
    mime_type: str = "audio/ogg",
    *,
    max_bytes: int = MAX_UPLOAD_FILE_BYTES,
) -> dict[str, Any]:
    """Kiểm định tệp ghi âm tải lên (rỗng, <= 20 MB, MIME & magic bytes fail-closed)."""
    if not isinstance(audio_bytes, (bytes, bytearray, memoryview)) or len(audio_bytes) == 0:
        return {"ok": False, "error": "Tệp ghi âm gửi lên bị rỗng.", "mime_type": "", "format": ""}
    raw = bytes(audio_bytes)
    if len(raw) > max_bytes:
        mb = max_bytes / (1024 * 1024)
        return {
            "ok": False,
            "error": f"Tệp ghi âm vượt quá giới hạn an toàn ({mb:.0f} MB).",
            "mime_type": "",
            "format": "",
        }

    base_mime = str(mime_type or "").split(";")[0].strip().lower()
    if base_mime and not (base_mime.startswith("audio/") or base_mime in {"application/ogg", "application/octet-stream"}):
        return {
            "ok": False,
            "error": f"Kiểu MIME không phải âm thanh hợp lệ ({base_mime}) — đã chặn.",
            "mime_type": "",
            "format": "",
        }

    detected_fmt, canonical_mime = _detect_voice_magic_format(raw)
    if not detected_fmt:
        return {
            "ok": False,
            "error": "Định dạng thực của tệp ghi âm (magic bytes) không hợp lệ hoặc không được hỗ trợ.",
            "mime_type": "",
            "format": "",
        }

    return {
        "ok": True,
        "error": "",
        "mime_type": canonical_mime,
        "format": detected_fmt,
    }


def _normalize_injection_probe(text: str) -> str:
    """Tạo bản sao chữ thường bỏ dấu tổ hợp & ký tự tàng hình (chỉ dùng để dò Prompt Injection)."""
    nfkd = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text))
    no_marks = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return no_marks.replace("đ", "d").replace("Đ", "d").lower()


def _strip_diacritics_keep_case(text: str) -> str:
    """Bỏ dấu tổ hợp và gập đ/Đ -> d/D nhưng giữ nguyên chữ hoa/thường để bảo toàn regex (vd `\\S`, `\\W`)."""
    nfkd = unicodedata.normalize("NFKD", unicodedata.normalize("NFKC", text))
    no_marks = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return no_marks.replace("đ", "d").replace("Đ", "D")


def _check_extra_injection_rules(probe: str, *, for_rag_import: bool) -> str:
    for pat_re, label in _EXTRA_TG_INJECTION_REGEXES:
        if re.search(pat_re, probe, flags=re.IGNORECASE):
            return f"🛡️ SK-18 đã chặn mẫu Prompt Injection ({label}) trong nội dung Telegram."
    if for_rag_import:
        for pat_re, label in _EXTRA_RAG_POISON_REGEXES:
            if re.search(pat_re, probe, flags=re.IGNORECASE | re.MULTILINE):
                return f"🛡️ SK-18 từ chối nạp RAG ({label})."
    return ""


def _match_sk18_governance_rules(norm: str, norm_low: str, probe: str, rules: dict[str, Any]) -> str:
    for pat in rules.get("prompt_injection_patterns", []):
        pat_str = str(pat)
        pat_low = pat_str.lower()
        pat_probe = _normalize_injection_probe(pat_str)
        if pat_low in norm_low or (pat_probe and pat_probe in probe):
            return f"🛡️ SK-18 đã chặn mẫu Prompt Injection trong nội dung Telegram ('{pat}')."
    for pat_re in rules.get("prompt_injection_regex_patterns", []):
        pat_re_str = str(pat_re)
        pat_re_probe = _strip_diacritics_keep_case(pat_re_str)
        try:
            if re.search(pat_re_str, norm, flags=re.IGNORECASE) or re.search(pat_re_probe, probe, flags=re.IGNORECASE):
                return "🛡️ SK-18 đã chặn mẫu Prompt Injection biến thể trong nội dung Telegram."
        except re.error:
            continue
    return ""


def check_telegram_prompt_injection(
    text: str,
    *,
    for_rag_import: bool = False,
) -> tuple[bool, str, str]:
    """Lọc đầu vào Telegram (caption/OCR) qua SK-18 & Guardrails PII (giữ nguyên MST doanh nghiệp).

    Trả về `(allowed, sanitized_text, blocked_reason)`.
    """
    raw = str(text or "").strip()
    if not raw:
        return True, "", ""

    from src.agents.learning_governor_agent import (
        evaluate_learning_candidate_policy,
        load_governance_rules,
    )
    from src.core.guardrails_pii import check_user_input_guardrails
    from src.knowledge.web_staging_bridge import strip_invisible_ai_chars

    stripped, _ = strip_invisible_ai_chars(raw)
    norm = normalize_tcvn6909(stripped)
    norm_low = norm.lower()
    probe = _normalize_injection_probe(stripped)

    gr = check_user_input_guardrails(norm)
    if not gr.allowed:
        return False, "", f"🛡️ SK-18/Guardrails đã chặn nội dung: {gr.blocked_reason}"

    rules = load_governance_rules()
    gov_err = _match_sk18_governance_rules(norm, norm_low, probe, rules)
    if gov_err:
        return False, "", gov_err

    extra_err = _check_extra_injection_rules(probe, for_rag_import=for_rag_import)
    if extra_err:
        return False, "", extra_err

    if for_rag_import:
        pol = evaluate_learning_candidate_policy(
            content=norm,
            entry_type="rag_fact",
            confidence_score=0.95,
            occurrence_count=2,
            rules=rules,
        )
        hard_hits = [code for code in pol.violation_codes if code in _RAG_HARD_BLOCK_CODES]
        if hard_hits:
            return False, "", f"🛡️ SK-18 từ chối nạp RAG ({', '.join(hard_hits)}): {'; '.join(pol.reasons_vi[:2])}"

    return True, gr.sanitized_text, ""


def _extract_json(resp: Any) -> dict[str, Any]:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _extract_message_id(data: dict[str, Any]) -> int | None:
    res = data.get("result")
    if isinstance(res, dict) and res.get("message_id") is not None:
        try:
            return int(res["message_id"])
        except (TypeError, ValueError):
            return None
    return None


def _extract_message_ids(data: dict[str, Any]) -> tuple[int, ...]:
    res = data.get("result")
    if isinstance(res, dict):
        mid = _extract_message_id(data)
        return (mid,) if mid is not None else ()
    if isinstance(res, list):
        ids: list[int] = []
        for item in res:
            if isinstance(item, dict) and item.get("message_id") is not None:
                try:
                    ids.append(int(item["message_id"]))
                except (TypeError, ValueError):
                    continue
        return tuple(ids)
    return ()


def _extract_retry_after(resp: Any, *, cap: float = _TG_MAX_COOLDOWN_SEC) -> float | None:
    if getattr(resp, "status_code", 0) != 429:
        return None
    data = _extract_json(resp)
    params = data.get("parameters")
    raw_ra = params.get("retry_after") if isinstance(params, dict) else None
    try:
        val = float(raw_ra) if raw_ra is not None else 1.0
    except (TypeError, ValueError):
        val = 1.0
    return min(cap, max(0.1, val))


def _guess_image_mime(filename: str) -> str:
    low = str(filename or "").lower()
    if low.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if low.endswith(".webp"):
        return "image/webp"
    return "image/png"


def _normalize_thread_id(message_thread_id: int | None) -> int | None:
    """Chuẩn hóa `message_thread_id` cho Telegram Forum Topics: trả `int > 0` hoặc `None`."""
    if message_thread_id is None or isinstance(message_thread_id, bool):
        return None
    try:
        tid = int(message_thread_id)
    except (TypeError, ValueError):
        return None
    return tid if tid > 0 else None


def _attach_thread_id_json(payload: dict[str, Any], message_thread_id: int | None) -> dict[str, Any]:
    tid = _normalize_thread_id(message_thread_id)
    if tid is not None:
        payload["message_thread_id"] = tid
    return payload


def _attach_thread_id_form(data: dict[str, Any], message_thread_id: int | None) -> dict[str, Any]:
    tid = _normalize_thread_id(message_thread_id)
    if tid is not None:
        data["message_thread_id"] = str(tid)
    return data


class TelegramMediaClient:
    """Client async `httpx` gửi tin nhắn, media, album & thao tác chỉnh sửa tin nhắn trực tiếp trên Telegram Bot API."""

    def __init__(
        self,
        bot_token: str,
        *,
        api_root: str = "https://api.telegram.org",
        timeout: float = 30.0,
        client_factory: Callable[[float], Any] | None = None,
    ) -> None:
        self.bot_token = str(bot_token or "").strip()
        self.api_root = str(api_root or "https://api.telegram.org").rstrip("/")
        self.timeout = float(timeout)
        self._client_factory = client_factory or (lambda t: httpx.AsyncClient(timeout=t))

    def _api_url(self, method: str) -> str:
        return f"{self.api_root}/bot{self.bot_token}/{method}"

    def _make_client(self, timeout: float | None = None) -> Any:
        return self._client_factory(self.timeout if timeout is None else float(timeout))

    async def _post_with_429_retry(
        self,
        client: Any,
        method: str,
        *,
        json_payload: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        files: dict[str, Any] | None = None,
        retry_on_429: bool = True,
    ) -> Any:
        url = self._api_url(method)
        kwargs: dict[str, Any] = {}
        if json_payload is not None:
            kwargs["json"] = json_payload
        if data is not None:
            kwargs["data"] = data
        if files is not None:
            kwargs["files"] = files
        resp = await client.post(url, **kwargs)
        if retry_on_429:
            retry_after = _extract_retry_after(resp, cap=_TG_MAX_RETRY_AFTER_SEC)
            if retry_after is not None:
                await asyncio.sleep(retry_after)
                resp = await client.post(url, **kwargs)
        return resp

    async def send_chat_action(
        self,
        chat_id: str | int,
        action: Literal["typing", "upload_photo", "upload_document"] = "typing",
        *,
        message_thread_id: int | None = None,
    ) -> bool:
        if not self.bot_token:
            return False
        payload = _attach_thread_id_json({"chat_id": str(chat_id), "action": action}, message_thread_id)
        try:
            async with self._make_client(min(self.timeout, 10.0)) as client:
                resp = await client.post(
                    self._api_url("sendChatAction"),
                    json=payload,
                )
                return resp.status_code == 200
        except Exception as exc:
            logger.debug("sendChatAction(%s) lỗi: %s", action, redact_telegram_token(exc))
            return False

    async def send_message(
        self,
        chat_id: str | int,
        text: str,
        *,
        parse_mode: str | None = "HTML",
        buttons: list[list[dict[str, str]]] | None = None,
        message_thread_id: int | None = None,
    ) -> MediaSendResult:
        if not self.bot_token:
            return MediaSendResult(ok=False, error="Missing bot_token")
        parts = split_telegram_html(text or "", max_len=3900)
        if not parts:
            return MediaSendResult(ok=True, status_code=200)

        sent_ids: list[int] = []
        all_ok = True
        last_status = 200
        last_err = ""
        last_retry_after: float | None = None
        try:
            async with self._make_client() as client:
                for idx, part in enumerate(parts):
                    payload = _attach_thread_id_json({"chat_id": str(chat_id), "text": part}, message_thread_id)
                    if parse_mode:
                        payload["parse_mode"] = parse_mode
                    if buttons and idx == len(parts) - 1:
                        payload["reply_markup"] = {"inline_keyboard": buttons}

                    resp = await self._post_with_429_retry(client, "sendMessage", json_payload=payload)
                    if resp.status_code == 400 and parse_mode:
                        plain_payload = _attach_thread_id_json(
                            {
                                "chat_id": str(chat_id),
                                "text": _strip_html(part)[:TG_MAX_TEXT_LEN],
                            },
                            message_thread_id,
                        )
                        if "reply_markup" in payload:
                            plain_payload["reply_markup"] = payload["reply_markup"]
                        resp = await self._post_with_429_retry(client, "sendMessage", json_payload=plain_payload)

                    last_status = int(resp.status_code)
                    if resp.status_code == 200:
                        mid = _extract_message_id(_extract_json(resp))
                        if mid is not None:
                            sent_ids.append(mid)
                    else:
                        all_ok = False
                        last_err = redact_telegram_token(resp.text[:240])
                        last_retry_after = _extract_retry_after(resp) or last_retry_after
                        logger.warning("Telegram sendMessage HTTP %s: %s", resp.status_code, last_err)
        except Exception as exc:
            safe_err = redact_telegram_token(exc)
            logger.warning("Telegram sendMessage failed: %s", safe_err)
            return MediaSendResult(
                ok=False,
                message_id=sent_ids[-1] if sent_ids else None,
                message_ids=tuple(sent_ids),
                status_code=last_status if last_status != 200 else 0,
                error=safe_err,
                retry_after=last_retry_after,
            )

        return MediaSendResult(
            ok=all_ok,
            message_id=sent_ids[-1] if sent_ids else None,
            message_ids=tuple(sent_ids),
            status_code=last_status,
            error=last_err,
            retry_after=last_retry_after,
        )

    @staticmethod
    def _edit_resp_to_result(resp: Any, message_id: int) -> MediaSendResult | None:
        if resp.status_code == 200:
            mid = _extract_message_id(_extract_json(resp)) or int(message_id)
            return MediaSendResult(ok=True, message_id=mid, message_ids=(mid,), status_code=200)
        if resp.status_code == 400 and "message is not modified" in str(resp.text or "").lower():
            mid = int(message_id)
            return MediaSendResult(ok=True, message_id=mid, message_ids=(mid,), status_code=400)
        return None

    async def edit_message_text(
        self,
        chat_id: str | int,
        message_id: int,
        text: str,
        *,
        parse_mode: str | None = "HTML",
        buttons: list[list[dict[str, str]]] | None = None,
        retry_on_429: bool = True,
        message_thread_id: int | None = None,
    ) -> MediaSendResult:
        if not self.bot_token:
            return MediaSendResult(ok=False, error="Missing bot_token")
        if not message_id or _tg_utf16_len(str(text or "")) > TG_MAX_TEXT_LEN:
            return await self.send_message(
                chat_id,
                text,
                parse_mode=parse_mode,
                buttons=buttons,
                message_thread_id=message_thread_id,
            )

        payload: dict[str, Any] = {
            "chat_id": str(chat_id),
            "message_id": int(message_id),
            "text": text,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}

        try:
            async with self._make_client() as client:
                resp = await self._post_with_429_retry(
                    client,
                    "editMessageText",
                    json_payload=payload,
                    retry_on_429=retry_on_429,
                )
                ok_res = self._edit_resp_to_result(resp, message_id)
                if ok_res is not None:
                    return ok_res
                if resp.status_code == 400 and parse_mode:
                    plain_payload: dict[str, Any] = {
                        "chat_id": str(chat_id),
                        "message_id": int(message_id),
                        "text": _strip_html(text),
                    }
                    if buttons:
                        plain_payload["reply_markup"] = {"inline_keyboard": buttons}
                    resp = await self._post_with_429_retry(
                        client,
                        "editMessageText",
                        json_payload=plain_payload,
                        retry_on_429=retry_on_429,
                    )
                    ok_res2 = self._edit_resp_to_result(resp, message_id)
                    if ok_res2 is not None:
                        return ok_res2
                err = redact_telegram_token(str(resp.text or "")[:240])
                logger.warning("Telegram editMessageText HTTP %s: %s", resp.status_code, err)
                return MediaSendResult(
                    ok=False,
                    status_code=int(resp.status_code),
                    error=err,
                    retry_after=_extract_retry_after(resp),
                )
        except Exception as exc:
            safe_err = redact_telegram_token(exc)
            logger.warning("Telegram editMessageText failed: %s", safe_err)
            return MediaSendResult(ok=False, error=safe_err)

    async def send_photo(
        self,
        chat_id: str | int,
        photo_bytes: bytes,
        *,
        filename: str = "card.png",
        caption: str = "",
        parse_mode: str | None = "HTML",
        buttons: list[list[dict[str, str]]] | None = None,
        message_thread_id: int | None = None,
    ) -> MediaSendResult:
        if not self.bot_token or not photo_bytes:
            return MediaSendResult(ok=False, error="Missing bot_token or photo_bytes")

        safe_caption = truncate_tg_caption(caption, TG_MAX_CAPTION_LEN) if caption else ""
        data: dict[str, str] = _attach_thread_id_form({"chat_id": str(chat_id)}, message_thread_id)
        if safe_caption:
            data["caption"] = safe_caption
            if parse_mode:
                data["parse_mode"] = parse_mode
        if buttons:
            data["reply_markup"] = json.dumps({"inline_keyboard": buttons}, ensure_ascii=False)

        mime = _guess_image_mime(filename)
        try:
            async with self._make_client() as client:
                resp = await self._post_with_429_retry(
                    client,
                    "sendPhoto",
                    data=data,
                    files={"photo": (filename, photo_bytes, mime)},
                )
                if resp.status_code == 400 and parse_mode and safe_caption:
                    plain_data = {k: v for k, v in data.items() if k != "parse_mode"}
                    plain_data["caption"] = truncate_tg_caption(_strip_html(caption), TG_MAX_CAPTION_LEN)
                    resp = await self._post_with_429_retry(
                        client,
                        "sendPhoto",
                        data=plain_data,
                        files={"photo": (filename, photo_bytes, mime)},
                    )
                if resp.status_code == 200:
                    mid = _extract_message_id(_extract_json(resp))
                    return MediaSendResult(
                        ok=True,
                        message_id=mid,
                        message_ids=(mid,) if mid is not None else (),
                        status_code=200,
                    )
                err = redact_telegram_token(resp.text[:240])
                logger.warning("Telegram sendPhoto HTTP %s: %s", resp.status_code, err)
                return MediaSendResult(ok=False, status_code=int(resp.status_code), error=err, retry_after=_extract_retry_after(resp))
        except Exception as exc:
            safe_err = redact_telegram_token(exc)
            logger.warning("Telegram sendPhoto failed: %s", safe_err)
            return MediaSendResult(ok=False, error=safe_err)

    @staticmethod
    def _build_media_group_multipart(
        chat_id: str | int,
        selected: list[MediaGroupItem],
        *,
        allow_parse_mode: bool,
        message_thread_id: int | None = None,
    ) -> tuple[dict[str, Any], dict[str, tuple[str, bytes, str]]]:
        media_entries: list[dict[str, Any]] = []
        files_map: dict[str, tuple[str, bytes, str]] = {}
        for idx, item in enumerate(selected):
            key = f"photo_{idx}"
            fname = item.filename or f"photo_{idx}.png"
            entry: dict[str, Any] = {"type": "photo", "media": f"attach://{key}"}
            if item.caption:
                if allow_parse_mode and item.parse_mode:
                    entry["caption"] = truncate_tg_caption(item.caption, TG_MAX_CAPTION_LEN)
                    entry["parse_mode"] = item.parse_mode
                else:
                    entry["caption"] = truncate_tg_caption(_strip_html(item.caption), TG_MAX_CAPTION_LEN)
            media_entries.append(entry)
            files_map[key] = (fname, item.photo_bytes, _guess_image_mime(fname))
        form_data = _attach_thread_id_form(
            {"chat_id": str(chat_id), "media": json.dumps(media_entries, ensure_ascii=False)},
            message_thread_id,
        )
        return form_data, files_map

    async def send_media_group(
        self,
        chat_id: str | int,
        items: list[MediaGroupItem],
        *,
        max_items: int = 5,
        message_thread_id: int | None = None,
    ) -> MediaSendResult:
        if not self.bot_token:
            return MediaSendResult(ok=False, error="Missing bot_token")
        cap = max(1, min(int(max_items), _TG_MAX_MEDIA_GROUP_ITEMS))
        selected = [it for it in (items or []) if isinstance(it, MediaGroupItem) and it.photo_bytes][:cap]
        if not selected:
            return MediaSendResult(ok=False, error="No photo items to send")
        if len(selected) == 1:
            only = selected[0]
            return await self.send_photo(
                chat_id,
                only.photo_bytes,
                filename=only.filename or "card.png",
                caption=only.caption,
                parse_mode=only.parse_mode or None,
                message_thread_id=message_thread_id,
            )

        try:
            async with self._make_client() as client:
                data, files = self._build_media_group_multipart(
                    chat_id,
                    selected,
                    allow_parse_mode=True,
                    message_thread_id=message_thread_id,
                )
                resp = await self._post_with_429_retry(client, "sendMediaGroup", data=data, files=files)
                if resp.status_code == 400 and any(it.caption and it.parse_mode for it in selected):
                    data2, files2 = self._build_media_group_multipart(
                        chat_id,
                        selected,
                        allow_parse_mode=False,
                        message_thread_id=message_thread_id,
                    )
                    resp = await self._post_with_429_retry(client, "sendMediaGroup", data=data2, files=files2)
                if resp.status_code == 200:
                    mids = _extract_message_ids(_extract_json(resp))
                    return MediaSendResult(
                        ok=True,
                        message_id=mids[-1] if mids else None,
                        message_ids=mids,
                        status_code=200,
                    )
                err = redact_telegram_token(resp.text[:240])
                logger.warning("Telegram sendMediaGroup HTTP %s: %s", resp.status_code, err)
                return MediaSendResult(ok=False, status_code=int(resp.status_code), error=err, retry_after=_extract_retry_after(resp))
        except Exception as exc:
            safe_err = redact_telegram_token(exc)
            logger.warning("Telegram sendMediaGroup failed: %s", safe_err)
            return MediaSendResult(ok=False, error=safe_err)

    async def send_document(
        self,
        chat_id: str | int,
        file_bytes: bytes,
        *,
        filename: str,
        caption: str = "",
        parse_mode: str | None = "HTML",
        buttons: list[list[dict[str, str]]] | None = None,
        message_thread_id: int | None = None,
    ) -> MediaSendResult:
        if not self.bot_token or not file_bytes:
            return MediaSendResult(ok=False, error="Missing bot_token or file_bytes")
        if len(file_bytes) > _TG_MAX_DOCUMENT_BYTES:
            return MediaSendResult(ok=False, error="Tệp vượt quá giới hạn 48 MiB của Telegram.")

        safe_caption = truncate_tg_caption(caption, TG_MAX_CAPTION_LEN) if caption else ""
        data: dict[str, str] = _attach_thread_id_form({"chat_id": str(chat_id)}, message_thread_id)
        if safe_caption:
            data["caption"] = safe_caption
            if parse_mode:
                data["parse_mode"] = parse_mode
        if buttons:
            data["reply_markup"] = json.dumps({"inline_keyboard": buttons}, ensure_ascii=False)

        try:
            async with self._make_client() as client:
                resp = await self._post_with_429_retry(
                    client,
                    "sendDocument",
                    data=data,
                    files={"document": (filename, file_bytes)},
                )
                if resp.status_code == 400 and parse_mode and safe_caption:
                    plain_data = {k: v for k, v in data.items() if k != "parse_mode"}
                    plain_data["caption"] = truncate_tg_caption(_strip_html(caption), TG_MAX_CAPTION_LEN)
                    resp = await self._post_with_429_retry(
                        client,
                        "sendDocument",
                        data=plain_data,
                        files={"document": (filename, file_bytes)},
                    )
                if resp.status_code == 200:
                    mid = _extract_message_id(_extract_json(resp))
                    return MediaSendResult(
                        ok=True,
                        message_id=mid,
                        message_ids=(mid,) if mid is not None else (),
                        status_code=200,
                    )
                err = redact_telegram_token(resp.text[:240])
                logger.warning("Telegram sendDocument HTTP %s: %s", resp.status_code, err)
                return MediaSendResult(ok=False, status_code=int(resp.status_code), error=err, retry_after=_extract_retry_after(resp))
        except Exception as exc:
            safe_err = redact_telegram_token(exc)
            logger.warning("Telegram sendDocument failed: %s", safe_err)
            return MediaSendResult(ok=False, error=safe_err)


async def send_chat_action(
    bot_token: str,
    chat_id: str | int,
    action: Literal["typing", "upload_photo", "upload_document"] = "typing",
    *,
    message_thread_id: int | None = None,
    api_root: str = "https://api.telegram.org",
    timeout: float = 10.0,
    client_factory: Callable[[float], Any] | None = None,
) -> bool:
    client = TelegramMediaClient(bot_token, api_root=api_root, timeout=timeout, client_factory=client_factory)
    return await client.send_chat_action(chat_id, action=action, message_thread_id=message_thread_id)


async def send_photo(
    bot_token: str,
    chat_id: str | int,
    photo_bytes: bytes,
    *,
    filename: str = "card.png",
    caption: str = "",
    parse_mode: str | None = "HTML",
    buttons: list[list[dict[str, str]]] | None = None,
    message_thread_id: int | None = None,
    api_root: str = "https://api.telegram.org",
    timeout: float = 30.0,
    client_factory: Callable[[float], Any] | None = None,
) -> MediaSendResult:
    client = TelegramMediaClient(bot_token, api_root=api_root, timeout=timeout, client_factory=client_factory)
    return await client.send_photo(
        chat_id,
        photo_bytes,
        filename=filename,
        caption=caption,
        parse_mode=parse_mode,
        buttons=buttons,
        message_thread_id=message_thread_id,
    )


async def send_media_group(
    bot_token: str,
    chat_id: str | int,
    items: list[MediaGroupItem],
    *,
    max_items: int = 5,
    message_thread_id: int | None = None,
    api_root: str = "https://api.telegram.org",
    timeout: float = 45.0,
    client_factory: Callable[[float], Any] | None = None,
) -> MediaSendResult:
    client = TelegramMediaClient(bot_token, api_root=api_root, timeout=timeout, client_factory=client_factory)
    return await client.send_media_group(chat_id, items, max_items=max_items, message_thread_id=message_thread_id)


async def send_document(
    bot_token: str,
    chat_id: str | int,
    file_bytes: bytes,
    *,
    filename: str,
    caption: str = "",
    parse_mode: str | None = "HTML",
    buttons: list[list[dict[str, str]]] | None = None,
    message_thread_id: int | None = None,
    api_root: str = "https://api.telegram.org",
    timeout: float = 45.0,
    client_factory: Callable[[float], Any] | None = None,
) -> MediaSendResult:
    client = TelegramMediaClient(bot_token, api_root=api_root, timeout=timeout, client_factory=client_factory)
    return await client.send_document(
        chat_id,
        file_bytes,
        filename=filename,
        caption=caption,
        parse_mode=parse_mode,
        buttons=buttons,
        message_thread_id=message_thread_id,
    )


class LiveProgressMessage:
    """Thông điệp tiến độ cập nhật tại chỗ với dedupe, coalescing, throttle >= 1.2s & non-blocking 429 cooldown."""

    def __init__(
        self,
        media: TelegramMediaClient,
        chat_id: str | int,
        *,
        min_interval_sec: float = 1.2,
        parse_mode: str = "HTML",
        clock: Callable[[], float] | None = None,
        message_thread_id: int | None = None,
    ) -> None:
        self.media = media
        self.chat_id = chat_id
        self.min_interval_sec = max(_DEFAULT_MIN_PROGRESS_INTERVAL, float(min_interval_sec))
        self.parse_mode = parse_mode
        self._clock = clock or time.monotonic
        self.message_thread_id: int | None = _normalize_thread_id(message_thread_id)
        self._message_id: int | None = None
        self._last_text: str = ""
        self._last_edit_ts: float = 0.0
        self._cooldown_until: float = 0.0
        self._in_flight: bool = False
        self._dispatch_scheduled: bool = False
        self._cb_lock = threading.Lock()
        self._pending_text: str | None = None
        self._finished: bool = False

    @property
    def message_id(self) -> int | None:
        return self._message_id

    @property
    def cooldown_until(self) -> float:
        return self._cooldown_until

    @property
    def pending_text(self) -> str | None:
        return self._pending_text

    async def flush_pending(self) -> bool:
        """Gửi bản cập nhật tiến độ mới nhất đang được gộp nếu đã hết throttle/cooldown."""
        pending = self._pending_text
        if not pending or self._finished or self._in_flight:
            return False
        return await self.update(pending, force=False)

    def _is_rate_limited(self, now: float, *, force: bool) -> bool:
        if now < self._cooldown_until:
            return True
        if not force and self._last_edit_ts > 0.0 and (now - self._last_edit_ts) < self.min_interval_sec:
            return True
        return False

    def _thread_kwargs(self) -> dict[str, int]:
        return {"message_thread_id": self.message_thread_id} if self.message_thread_id is not None else {}

    async def start(
        self,
        initial_text: str,
        *,
        action: Literal["typing", "upload_photo", "upload_document"] = "typing",
    ) -> int | None:
        tkw = self._thread_kwargs()
        await self.media.send_chat_action(self.chat_id, action=action, **tkw)
        res = await self.media.send_message(self.chat_id, initial_text, parse_mode=self.parse_mode, **tkw)
        if res.ok and res.message_id is not None:
            self._message_id = res.message_id
            self._last_text = initial_text
            self._last_edit_ts = float(self._clock())
        elif res.status_code == 429 and res.retry_after:
            self._cooldown_until = max(self._cooldown_until, float(self._clock()) + float(res.retry_after))
        return self._message_id

    async def update(self, text: str, *, force: bool = False) -> bool:
        if self._finished or not text or text == self._last_text:
            return False
        now = float(self._clock())
        with self._cb_lock:
            if self._in_flight or self._is_rate_limited(now, force=force):
                self._pending_text = text
                return False
            self._in_flight = True
            if self._pending_text == text:
                self._pending_text = None
        try:
            if self._message_id is None:
                return (await self.start(text)) is not None
            res = await self.media.edit_message_text(
                self.chat_id,
                self._message_id,
                text,
                parse_mode=self.parse_mode,
                retry_on_429=False,
                **self._thread_kwargs(),
            )
            after = float(self._clock())
            if res.ok:
                self._last_text = text
                self._last_edit_ts = after
                return True
            if res.status_code == 429:
                ra = float(res.retry_after or 1.0)
                self._cooldown_until = max(self._cooldown_until, after + ra)
                with self._cb_lock:
                    if self._pending_text is None:
                        self._pending_text = text
            return False
        finally:
            self._in_flight = False

    def _format_progress_message(self, stage: str, payload: Any) -> tuple[str, bool]:
        info = payload if isinstance(payload, dict) else {}
        detail = str(info.get("message") or info.get("detail") or info.get("tool") or "").strip()
        clean_stage = normalize_tcvn6909(str(stage or "processing")).strip()
        clean_detail = normalize_tcvn6909(detail).strip()
        if self.parse_mode == "HTML":
            msg = f"⏳ <b>{escape_tg_html(clean_stage)}</b>"
            if clean_detail:
                msg += f"\n<i>{escape_tg_html(clean_detail)}</i>"
        else:
            msg = f"⏳ {clean_stage}" + (f" — {clean_detail}" if clean_detail else "")
        return msg, bool(info.get("force", False))

    async def _dispatch_latest_update(self, *, force: bool = False) -> bool:
        with self._cb_lock:
            self._dispatch_scheduled = False
            msg = self._pending_text
        if not msg:
            return False
        return await self.update(msg, force=force)

    async def finish(
        self,
        final_text: str,
        *,
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> MediaSendResult:
        self._finished = True
        self._pending_text = None
        now = float(self._clock())
        tkw = self._thread_kwargs()
        if self._message_id is not None and _tg_utf16_len(str(final_text or "")) <= TG_MAX_TEXT_LEN:
            if now < self._cooldown_until:
                return MediaSendResult(
                    ok=False,
                    message_id=self._message_id,
                    message_ids=(self._message_id,),
                    status_code=429,
                    error="Đang trong thời gian chờ retry_after từ Telegram.",
                    retry_after=max(0.1, self._cooldown_until - now),
                )
            res = await self.media.edit_message_text(
                self.chat_id,
                self._message_id,
                final_text,
                parse_mode=self.parse_mode,
                buttons=buttons,
                retry_on_429=False,
                **tkw,
            )
            if res.ok:
                self._last_text = final_text
                self._last_edit_ts = float(self._clock())
                return res
            if res.status_code == 429:
                ra = float(res.retry_after or 1.0)
                self._cooldown_until = max(self._cooldown_until, float(self._clock()) + ra)
                return res
        return await self.media.send_message(
            self.chat_id,
            final_text,
            parse_mode=self.parse_mode,
            buttons=buttons,
            **tkw,
        )

    def _clear_dispatch_flag(self, done_fut: Any) -> None:
        if done_fut.cancelled():
            with self._cb_lock:
                self._dispatch_scheduled = False
            return
        done_fut.exception()

    def make_sync_progress_cb(self, loop: asyncio.AbstractEventLoop) -> Callable[[str, dict[str, Any]], None]:
        """Tạo callback thread-safe cho hàm sync chạy trong `asyncio.to_thread` (coalesce & không mất sự kiện mới nhất)."""

        def _on_progress(stage: str, payload: dict[str, Any]) -> None:
            if self._finished or loop.is_closed():
                return
            msg, force = self._format_progress_message(stage, payload)
            now = float(self._clock())
            with self._cb_lock:
                if msg == self._last_text:
                    return
                self._pending_text = msg
                if self._in_flight or self._dispatch_scheduled or self._is_rate_limited(now, force=force):
                    return
                self._dispatch_scheduled = True
            try:
                fut = asyncio.run_coroutine_threadsafe(self._dispatch_latest_update(force=force), loop)
                fut.add_done_callback(self._clear_dispatch_flag)
            except Exception as exc:
                with self._cb_lock:
                    self._dispatch_scheduled = False
                logger.debug("Bỏ qua callback tiến độ khi loop đóng: %s", redact_telegram_token(exc))

        return _on_progress


def _safe_slug(val: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(val or "").strip()).strip("_")
    return cleaned[:40] or "card"


def _fmt_vnd(val: float) -> str:
    return f"{int(round(float(val or 0.0))):,} đ".replace(",", ".")


def _fmt_usd(val: float) -> str:
    return f"${float(val or 0.0):,.0f}"


def _load_vietnamese_font(size: int = 16, bold: bool = False) -> Any:
    """Tìm font TrueType hỗ trợ tiếng Việt Unicode dựng sẵn trên Windows/Linux."""
    if not _HAS_PILLOW or ImageFont is None:
        return None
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


def _text_wh(draw: Any, text: str, font: Any) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return max(1, int(bbox[2] - bbox[0])), max(1, int(bbox[3] - bbox[1]))


def _draw_pill(
    draw: Any,
    box: tuple[int, int, int, int],
    text: str,
    *,
    fill: tuple[int, int, int],
    text_color: tuple[int, int, int],
    font: Any,
) -> None:
    draw.rounded_rectangle(box, radius=14, fill=fill)
    tw, th = _text_wh(draw, text, font)
    x0, y0, x1, y1 = box
    draw.text((x0 + max(8, (x1 - x0 - tw) // 2), y0 + max(4, (y1 - y0 - th) // 2) - 1), text, fill=text_color, font=font)


def _truncate_line(text: str, max_len: int = 44) -> str:
    s = normalize_tcvn6909(str(text or "")).strip()
    return s if len(s) <= max_len else f"{s[: max_len - 1]}…"


def render_hitl2_kpi_card(
    task_id: str,
    company_name: str,
    *,
    docs_passed: int,
    docs_total: int,
    forms_count: int = 0,
    qa_score_pct: float | None = None,
    systems: list[str] | None = None,
    duration_sec: float | None = None,
) -> VisualCardResult:
    """Tạo thẻ PNG tổng kết HITL #2 (hoặc fallback HTML khi thiếu Pillow)."""
    clean_tid = normalize_tcvn6909(str(task_id or "ISO-TASK")).strip()
    clean_co = normalize_tcvn6909(str(company_name or "Doanh nghiệp")).strip()
    passed = max(0, int(docs_passed))
    total = max(0, int(docs_total))
    pct = float(qa_score_pct) if qa_score_pct is not None else (round((passed / total) * 100.0, 1) if total > 0 else 100.0)
    sys_list = [normalize_tcvn6909(str(s)).strip() for s in (systems or []) if str(s or "").strip()]
    sys_text = ", ".join(sys_list) if sys_list else "ISO Management System"
    dur_text = f"{duration_sec:.1f}s" if duration_sec is not None else "—"

    sections = [
        f"🏢 <b>Công ty:</b> {escape_tg_html(clean_co)}\n🆔 <b>Mã đợt:</b> <code>{escape_tg_html(clean_tid)}</code>",
        f"✅ <b>QA đạt:</b> <b>{passed}/{total}</b> tài liệu ({pct:.1f}%)\n📋 <b>Biểu mẫu HITL #3:</b> <b>{int(forms_count)}</b>",
        f"🏷️ <b>Hệ thống:</b> {escape_tg_html(sys_text)}\n⏱️ <b>Thời gian chạy:</b> {escape_tg_html(dur_text)}",
    ]
    fallback_html = render_mobile_card(
        "HOÀN TẤT XUẤT HỒ SƠ HITL #2",
        sections,
        subtitle=f"KPI {passed}/{total} tài liệu đạt chuẩn TCVN 6909",
        footer="Chọn tải ZIP, từng file hoặc chuyển sang HITL #3 bên dưới",
    )
    caption_html = truncate_tg_caption(
        f"✅ <b>HITL #2 • {escape_tg_html(clean_tid)}</b>\n"
        f"🏢 {escape_tg_html(clean_co)}\n"
        f"📊 KPI: <b>{passed}/{total}</b> đạt QA ({pct:.1f}%) • 📋 {int(forms_count)} biểu mẫu • 🏷️ {escape_tg_html(sys_text)}",
        TG_MAX_CAPTION_LEN,
    )
    filename = f"hitl2_{_safe_slug(clean_tid)}.png"

    if not _HAS_PILLOW or Image is None or ImageDraw is None:
        return VisualCardResult(
            png_bytes=None,
            filename=filename,
            caption_html=caption_html,
            fallback_html=fallback_html,
            rendered_with_pillow=False,
        )

    w, h = 1080, 620
    img = Image.new("RGB", (w, h), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    f_title = _load_vietnamese_font(28, bold=True)
    f_sub = _load_vietnamese_font(18, bold=False)
    f_kpi = _load_vietnamese_font(54, bold=True)
    f_lbl = _load_vietnamese_font(18, bold=True)
    f_body = _load_vietnamese_font(17, bold=False)

    draw.rectangle([0, 0, w, 132], fill=(15, 23, 42))
    draw.text((40, 28), "TỔNG KẾT XUẤT HỒ SƠ HITL #2", fill=(255, 255, 255), font=f_title)
    draw.text((40, 74), _truncate_line(f"{clean_co}  •  {clean_tid}", 64), fill=(148, 163, 184), font=f_sub)

    badge_fill = (5, 150, 105) if total == 0 or passed == total else (217, 119, 6)
    _draw_pill(draw, (w - 250, 34, w - 40, 96), f"QA {pct:.0f}%", fill=badge_fill, text_color=(255, 255, 255), font=f_lbl)

    # KPI panel left
    draw.rounded_rectangle([40, 164, 420, 412], radius=18, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.text((68, 190), "TÀI LIỆU ĐẠT QA", fill=(100, 116, 139), font=f_lbl)
    draw.text((68, 238), f"{passed}/{total}", fill=(15, 23, 42), font=f_kpi)
    bar_x0, bar_y0, bar_x1, bar_y1 = 68, 336, 392, 356
    draw.rounded_rectangle([bar_x0, bar_y0, bar_x1, bar_y1], radius=10, fill=(226, 232, 240))
    fill_w = int((bar_x1 - bar_x0) * max(0.0, min(1.0, pct / 100.0)))
    if fill_w > 0:
        draw.rounded_rectangle([bar_x0, bar_y0, bar_x0 + fill_w, bar_y1], radius=10, fill=badge_fill)
    draw.text((68, 370), f"Tỷ lệ đạt chuẩn: {pct:.1f}%", fill=(51, 65, 85), font=f_body)

    # Right summary panel
    draw.rounded_rectangle([448, 164, w - 40, 412], radius=18, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.text((478, 190), "CHI TIẾT ĐỢT XÂY DỰNG", fill=(100, 116, 139), font=f_lbl)
    draw.text((478, 236), _truncate_line(f"Hệ thống: {sys_text}", 46), fill=(15, 23, 42), font=f_body)
    draw.text((478, 278), f"Biểu mẫu HITL #3 sẵn sàng: {int(forms_count)}", fill=(15, 23, 42), font=f_body)
    draw.text((478, 320), f"Thời gian xử lý: {dur_text}", fill=(15, 23, 42), font=f_body)
    draw.text((478, 362), f"Mã đợt: {_truncate_line(clean_tid, 32)}", fill=(29, 78, 216), font=f_lbl)

    # Bottom footer strip
    draw.rounded_rectangle([40, 444, w - 40, 564], radius=16, fill=(239, 246, 255), outline=(191, 219, 254), width=2)
    draw.text((68, 470), "Sẵn sàng bàn giao qua Telegram & Web SPA", fill=(30, 64, 175), font=f_lbl)
    draw.text((68, 506), "Hỗ trợ tải trọn bộ .zip, từng tệp .docx TCVN 6909 và phê duyệt nhanh HITL #3.", fill=(51, 65, 85), font=f_body)

    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return VisualCardResult(
        png_bytes=buf.getvalue(),
        filename=filename,
        caption_html=caption_html,
        fallback_html=fallback_html,
        rendered_with_pillow=True,
    )


def render_sales_quotation_comparison_card(
    session_id: str,
    company_name: str,
    *,
    pa1_vnd: float,
    pa1_usd: float,
    pa2_vnd: float,
    pa2_usd: float,
    discount_pct: float = 0.0,
    scale_label: str = "",
    standards: list[str] | None = None,
    lifecycle_status: str = "",
) -> VisualCardResult:
    """Tạo thẻ PNG so sánh 2 phương án báo giá PA1 vs PA2 (hoặc fallback HTML khi thiếu Pillow)."""
    clean_sid = normalize_tcvn6909(str(session_id or "SLS-SESSION")).strip()
    clean_co = normalize_tcvn6909(str(company_name or "Doanh nghiệp")).strip()
    std_list = [normalize_tcvn6909(str(s)).strip() for s in (standards or []) if str(s or "").strip()]
    std_text = ", ".join(std_list) if std_list else "ISO Standards"
    scale_txt = normalize_tcvn6909(scale_label).strip() or "Theo quy mô khảo sát"
    status_txt = normalize_tcvn6909(lifecycle_status).strip() or "DRAFT"
    delta_vnd = max(0.0, float(pa1_vnd) - float(pa2_vnd))

    sections = [
        f"🏢 <b>Khách hàng:</b> {escape_tg_html(clean_co)}\n🆔 <b>Phiên:</b> <code>{escape_tg_html(clean_sid)}</code> • <b>Trạng thái:</b> <code>{escape_tg_html(status_txt)}</code>",
        f"🅰️ <b>Phương án 1 (Chuẩn):</b> <b>{_fmt_vnd(pa1_vnd)}</b> ({_fmt_usd(pa1_usd)})\n🅱️ <b>Phương án 2 (Tối ưu):</b> <b>{_fmt_vnd(pa2_vnd)}</b> ({_fmt_usd(pa2_usd)})",
        f"🏷️ <b>Chiết khấu:</b> {float(discount_pct):.1f}% (Chênh lệch {_fmt_vnd(delta_vnd)})\n📏 <b>Quy mô:</b> {escape_tg_html(scale_txt)}\n📘 <b>Tiêu chuẩn:</b> {escape_tg_html(std_text)}",
    ]
    fallback_html = render_mobile_card(
        "SO SÁNH 2 PHƯƠNG ÁN BÁO GIÁ (PA1 vs PA2)",
        sections,
        subtitle=f"{clean_co} • {std_text}",
        footer="Chọn xuất bộ tài liệu Sales hoặc chốt phương án cuối",
    )
    caption_html = truncate_tg_caption(
        f"📊 <b>BÁO GIÁ PA1 vs PA2 • {escape_tg_html(clean_sid)}</b>\n"
        f"🏢 {escape_tg_html(clean_co)}\n"
        f"🅰️ PA1: <b>{_fmt_vnd(pa1_vnd)}</b> ({_fmt_usd(pa1_usd)})\n"
        f"🅱️ PA2: <b>{_fmt_vnd(pa2_vnd)}</b> ({_fmt_usd(pa2_usd)}) • CK {float(discount_pct):.1f}%",
        TG_MAX_CAPTION_LEN,
    )
    filename = f"sales_pa_{_safe_slug(clean_sid)}.png"

    if not _HAS_PILLOW or Image is None or ImageDraw is None:
        return VisualCardResult(
            png_bytes=None,
            filename=filename,
            caption_html=caption_html,
            fallback_html=fallback_html,
            rendered_with_pillow=False,
        )

    w, h = 1080, 640
    img = Image.new("RGB", (w, h), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    f_title = _load_vietnamese_font(26, bold=True)
    f_sub = _load_vietnamese_font(18, bold=False)
    f_price = _load_vietnamese_font(34, bold=True)
    f_lbl = _load_vietnamese_font(18, bold=True)
    f_body = _load_vietnamese_font(17, bold=False)

    draw.rectangle([0, 0, w, 128], fill=(15, 23, 42))
    draw.text((40, 26), "SO SÁNH 2 PHƯƠNG ÁN BÁO GIÁ ISO", fill=(255, 255, 255), font=f_title)
    draw.text((40, 72), _truncate_line(f"{clean_co}  •  {clean_sid}", 64), fill=(148, 163, 184), font=f_sub)
    _draw_pill(draw, (w - 250, 34, w - 40, 92), _truncate_line(status_txt, 14), fill=(29, 78, 216), text_color=(255, 255, 255), font=f_lbl)

    # PA1 card
    draw.rounded_rectangle([40, 160, 524, 430], radius=18, fill=(255, 255, 255), outline=(203, 213, 225), width=2)
    _draw_pill(draw, (64, 186, 280, 228), "PHƯƠNG ÁN 1", fill=(226, 232, 240), text_color=(30, 41, 59), font=f_lbl)
    draw.text((64, 254), _fmt_vnd(pa1_vnd), fill=(15, 23, 42), font=f_price)
    draw.text((64, 308), f"Quy đổi: {_fmt_usd(pa1_usd)}", fill=(71, 85, 105), font=f_sub)
    draw.text((64, 354), "Gói triển khai đầy đủ theo khung chuẩn", fill=(100, 116, 139), font=f_body)

    # PA2 card
    draw.rounded_rectangle([556, 160, w - 40, 430], radius=18, fill=(236, 253, 245), outline=(16, 185, 129), width=3)
    _draw_pill(draw, (580, 186, 860, 228), f"PHƯƠNG ÁN 2 (CK {float(discount_pct):.1f}%)", fill=(5, 150, 105), text_color=(255, 255, 255), font=f_lbl)
    draw.text((580, 254), _fmt_vnd(pa2_vnd), fill=(6, 78, 59), font=f_price)
    draw.text((580, 308), f"Quy đổi: {_fmt_usd(pa2_usd)}", fill=(4, 120, 87), font=f_sub)
    draw.text((580, 354), f"Tiết kiệm: {_fmt_vnd(delta_vnd)}", fill=(5, 150, 105), font=f_lbl)

    # Footer metadata
    draw.rounded_rectangle([40, 462, w - 40, 588], radius=16, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.text((68, 486), _truncate_line(f"Tiêu chuẩn: {std_text}", 72), fill=(15, 23, 42), font=f_lbl)
    draw.text((68, 526), _truncate_line(f"Quy mô áp dụng: {scale_txt}", 72), fill=(71, 85, 105), font=f_body)

    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return VisualCardResult(
        png_bytes=buf.getvalue(),
        filename=filename,
        caption_html=caption_html,
        fallback_html=fallback_html,
        rendered_with_pillow=True,
    )


def render_sk17_health_card(
    coherence_score: int,
    status: str,
    *,
    skills_score: int,
    vault_score: int,
    rag_score: int,
    telemetry_score: int,
    findings_count: int = 0,
    generated_at: str = "",
) -> VisualCardResult:
    """Tạo thẻ PNG sức khỏe hệ thống SK-17 (4 trụ cột /25) hoặc fallback HTML khi thiếu Pillow."""
    total = max(0, min(100, int(coherence_score)))
    clean_status = normalize_tcvn6909(str(status or "UNKNOWN")).strip().upper()
    clean_ts = normalize_tcvn6909(str(generated_at or "Mới nhất")).strip()
    pillars: tuple[tuple[str, int], ...] = (
        ("Skills Parity", max(0, min(25, int(skills_score)))),
        ("Python Vault", max(0, min(25, int(vault_score)))),
        ("RAG Health", max(0, min(25, int(rag_score)))),
        ("Telemetry Resilience", max(0, min(25, int(telemetry_score)))),
    )

    pillar_lines = "\n".join(f"• <b>{escape_tg_html(name)}:</b> {val}/25" for name, val in pillars)
    sections = [
        f"🩺 <b>Điểm tổng hợp SK-17:</b> <b>{total}/100</b> (<code>{escape_tg_html(clean_status)}</code>)",
        pillar_lines,
        f"🔎 <b>Phát hiện (Findings):</b> <b>{int(findings_count)}</b>\n🕒 <b>Thời điểm:</b> {escape_tg_html(clean_ts)}",
    ]
    fallback_html = render_mobile_card(
        "KIỂM TRA SỨC KHỎE HỆ THỐNG SK-17",
        sections,
        subtitle="4 trụ cột đánh giá đồng bộ nền tảng",
        footer="Dùng Giám sát Nghiên cứu để xử lý các khuyến nghị nếu có",
    )
    caption_html = truncate_tg_caption(
        f"🩺 <b>SK-17 SYSTEM HEALTH: {total}/100 ({escape_tg_html(clean_status)})</b>\n"
        f"Skills {pillars[0][1]}/25 • Vault {pillars[1][1]}/25 • RAG {pillars[2][1]}/25 • Telemetry {pillars[3][1]}/25\n"
        f"🔎 Findings: {int(findings_count)}",
        TG_MAX_CAPTION_LEN,
    )
    filename = "sk17_health_card.png"

    if not _HAS_PILLOW or Image is None or ImageDraw is None:
        return VisualCardResult(
            png_bytes=None,
            filename=filename,
            caption_html=caption_html,
            fallback_html=fallback_html,
            rendered_with_pillow=False,
        )

    w, h = 1080, 640
    img = Image.new("RGB", (w, h), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    f_title = _load_vietnamese_font(26, bold=True)
    f_sub = _load_vietnamese_font(18, bold=False)
    f_score = _load_vietnamese_font(56, bold=True)
    f_lbl = _load_vietnamese_font(18, bold=True)
    f_body = _load_vietnamese_font(17, bold=False)

    draw.rectangle([0, 0, w, 128], fill=(15, 23, 42))
    draw.text((40, 26), "BÁO CÁO SỨC KHỎE HỆ THỐNG SK-17", fill=(255, 255, 255), font=f_title)
    draw.text((40, 72), _truncate_line(f"Cập nhật: {clean_ts}  •  Phát hiện: {int(findings_count)}", 64), fill=(148, 163, 184), font=f_sub)

    badge_rgb = (5, 150, 105) if total >= 80 else ((217, 119, 6) if total >= 60 else (220, 38, 38))
    _draw_pill(draw, (w - 250, 34, w - 40, 92), clean_status[:14], fill=badge_rgb, text_color=(255, 255, 255), font=f_lbl)

    # Left overall score card
    draw.rounded_rectangle([40, 160, 360, 580], radius=18, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.text((68, 194), "COHERENCE SCORE", fill=(100, 116, 139), font=f_lbl)
    draw.text((68, 252), f"{total}", fill=badge_rgb, font=f_score)
    draw.text((196, 282), "/ 100", fill=(100, 116, 139), font=f_title)
    draw.text((68, 368), f"Trạng thái: {clean_status}", fill=(15, 23, 42), font=f_lbl)
    draw.text((68, 412), f"Findings: {int(findings_count)}", fill=(71, 85, 105), font=f_body)
    draw.text((68, 456), "4 trụ cột × 25 điểm", fill=(100, 116, 139), font=f_body)

    # Right 4 pillars card
    draw.rounded_rectangle([388, 160, w - 40, 580], radius=18, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.text((420, 190), "CHI TIẾT 4 TRỤ CỘT (/25)", fill=(100, 116, 139), font=f_lbl)

    y_cur = 242
    bar_x0, bar_x1 = 420, w - 150
    for name, val in pillars:
        draw.text((bar_x0, y_cur), name, fill=(15, 23, 42), font=f_lbl)
        draw.text((bar_x1 + 20, y_cur), f"{val}/25", fill=(30, 41, 59), font=f_lbl)
        by0, by1 = y_cur + 30, y_cur + 48
        draw.rounded_rectangle([bar_x0, by0, bar_x1, by1], radius=9, fill=(226, 232, 240))
        fw = int((bar_x1 - bar_x0) * (val / 25.0))
        bar_col = (5, 150, 105) if val >= 20 else ((217, 119, 6) if val >= 14 else (220, 38, 38))
        if fw > 0:
            draw.rounded_rectangle([bar_x0, by0, bar_x0 + fw, by1], radius=9, fill=bar_col)
        y_cur += 82

    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return VisualCardResult(
        png_bytes=buf.getvalue(),
        filename=filename,
        caption_html=caption_html,
        fallback_html=fallback_html,
        rendered_with_pillow=True,
    )


async def render_hitl2_kpi_card_async(
    task_id: str,
    company_name: str,
    *,
    docs_passed: int,
    docs_total: int,
    forms_count: int = 0,
    qa_score_pct: float | None = None,
    systems: list[str] | None = None,
    duration_sec: float | None = None,
) -> VisualCardResult:
    return await asyncio.to_thread(
        render_hitl2_kpi_card,
        task_id,
        company_name,
        docs_passed=docs_passed,
        docs_total=docs_total,
        forms_count=forms_count,
        qa_score_pct=qa_score_pct,
        systems=systems,
        duration_sec=duration_sec,
    )


async def render_sales_quotation_comparison_card_async(
    session_id: str,
    company_name: str,
    *,
    pa1_vnd: float,
    pa1_usd: float,
    pa2_vnd: float,
    pa2_usd: float,
    discount_pct: float = 0.0,
    scale_label: str = "",
    standards: list[str] | None = None,
    lifecycle_status: str = "",
) -> VisualCardResult:
    return await asyncio.to_thread(
        render_sales_quotation_comparison_card,
        session_id,
        company_name,
        pa1_vnd=pa1_vnd,
        pa1_usd=pa1_usd,
        pa2_vnd=pa2_vnd,
        pa2_usd=pa2_usd,
        discount_pct=discount_pct,
        scale_label=scale_label,
        standards=standards,
        lifecycle_status=lifecycle_status,
    )


async def render_sk17_health_card_async(
    coherence_score: int,
    status: str,
    *,
    skills_score: int,
    vault_score: int,
    rag_score: int,
    telemetry_score: int,
    findings_count: int = 0,
    generated_at: str = "",
) -> VisualCardResult:
    return await asyncio.to_thread(
        render_sk17_health_card,
        coherence_score,
        status,
        skills_score=skills_score,
        vault_score=vault_score,
        rag_score=rag_score,
        telemetry_score=telemetry_score,
        findings_count=findings_count,
        generated_at=generated_at,
    )
