"""Bộ chuẩn hóa & kiểm duyệt bộ mã ký tự tiếng Việt 16-bit theo TCVN 6909:2001 (ISO/IEC 10646-1:2000 / Unicode NFC)."""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

from src.core.state import DocumentAST


# Tập mã ký tự hợp lệ theo Bảng 9 - Bảng 14 của TCVN 6909:2001
_TCVN6909_LATIN1_VI = {
    0x00A0,  # NBSP
    0x00C0, 0x00C1, 0x00C2, 0x00C3,
    0x00C8, 0x00C9, 0x00CA,
    0x00CC, 0x00CD,
    0x00D2, 0x00D3, 0x00D4, 0x00D5,
    0x00D9, 0x00DA, 0x00DD,
    0x00E0, 0x00E1, 0x00E2, 0x00E3,
    0x00E8, 0x00E9, 0x00EA,
    0x00EC, 0x00ED,
    0x00F2, 0x00F3, 0x00F4, 0x00F5,
    0x00F9, 0x00FA, 0x00FD,
}

_TCVN6909_EXT_AB_VI = {
    0x0102, 0x0103,  # Ă, ă
    0x0110, 0x0111,  # Đ, đ
    0x0128, 0x0129,  # Ĩ, ĩ
    0x0168, 0x0169,  # Ũ, ũ
    0x01A0, 0x01A1,  # Ơ, ơ
    0x01AF, 0x01B0,  # Ư, ư
}

# Bảng 11: Dấu thanh & dấu nguyên âm tổ hợp (chỉ dùng trong NFD; NFC chuẩn phải dựng sẵn)
_COMBINING_VI_MARKS = {0x0300, 0x0301, 0x0302, 0x0303, 0x0306, 0x0309, 0x031B, 0x0323}

# Các ký hiệu kỹ thuật ISO / hành chính phổ biến được phép đi kèm văn bản TCVN 6909:2001
_ALLOWED_ISO_TECHNICAL_SYMBOLS = {
    0x00AB,  # « (ngoặc kép kiểu Pháp phổ biến trong biểu mẫu Word Việt Nam)
    0x00B0,  # ° (độ)
    0x00B1,  # ±
    0x00B2,  # ² (m²)
    0x00B3,  # ³ (m³)
    0x00BB,  # »
    0x00D7,  # ×
    0x00F7,  # ÷
    0x2013,  # – (en-dash)
    0x2014,  # — (em-dash)
    0x2018,  # ‘
    0x2019,  # ’
    0x201C,  # “ (Bảng 13 TCVN 6909:2001)
    0x201D,  # ” (Bảng 13 TCVN 6909:2001)
    0x2022,  # •
    0x2026,  # …
    0x2190, 0x2192, 0x2194,          # ← → ↔ (mũi tên lưu đồ)
    0x2248, 0x2260, 0x2264, 0x2265,  # ≈ ≠ ≤ ≥
    0x2500, 0x2502, 0x2514, 0x251C,  # Ký tự vẽ cây thư mục / sơ đồ cây văn bản
    0x25A0, 0x25A1, 0x25AA,          # ■ □ ▪ (ô vuông tích chọn trong biểu mẫu Word)
    0x25CB, 0x25CF,                  # ○ ● (dấu đầu dòng tròn)
    0x2610, 0x2611, 0x2612,          # ☐ ☑ ☒ (ô tích checkbox ISO)
    0x2713, 0x2714, 0x2717,          # ✓ ✔ ✗
}

# Dấu hiệu mã font cũ TCVN3 (ABC) còn sót từ file Word cũ
_LEGACY_TCVN3_SUSPECT_CHARS = set("µ¸¶·¹¨»¾¼½Æ©ÇÊÈÉË®ÌÐÎÏÑßáâãäåæçèéêëìíîïðñòóôõö÷øùúûüýþ")


@dataclass
class TCVN6909ValidationResult:
    valid: bool
    has_uncomposed_combining_marks: bool = False
    has_legacy_encoding_suspects: bool = False
    invalid_codepoints: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def is_allowed_tcvn6909_char(ch: str) -> bool:
    """Kiểm tra 1 ký tự có nằm trong bộ mã 16-bit TCVN 6909:2001 (NFC) & ký hiệu ISO cho phép không."""
    cp = ord(ch)
    if ch in ("\n", "\r", "\t"):
        return True
    if 0x0020 <= cp <= 0x007E:
        return True
    if cp in _TCVN6909_LATIN1_VI:
        return True
    if cp in _TCVN6909_EXT_AB_VI:
        return True
    if 0x1EA0 <= cp <= 0x1EF9:  # Bảng 12 TCVN 6909:2001 (120 nguyên âm mang dấu thanh)
        return True
    if cp in _ALLOWED_ISO_TECHNICAL_SYMBOLS:
        return True
    return False


def normalize_tcvn6909(text: str) -> str:
    """Chuẩn hóa chuỗi tiếng Việt về dạng Unicode NFC 16-bit chuẩn TCVN 6909:2001."""
    if not text:
        return ""
    # Loại bỏ ký tự điều khiển ẩn lỗi copy-paste (trừ \n, \r, \t)
    cleaned = "".join(
        ch for ch in text if ch in ("\n", "\r", "\t") or (ord(ch) >= 0x0020 and ord(ch) != 0xFEFF)
    )
    # Chuẩn hóa về NFC (dựng sẵn nguyên âm + dấu thanh theo Bảng 12 TCVN 6909:2001)
    normalized = unicodedata.normalize("NFC", cleaned)
    # Loại bỏ các dấu tổ hợp rời (nếu còn sót đứng độc lập sau khi normalize)
    normalized = "".join(ch for ch in normalized if ord(ch) not in _COMBINING_VI_MARKS)
    return normalized


def validate_tcvn6909(text: str) -> TCVN6909ValidationResult:
    """Kiểm duyệt chuỗi văn bản theo TCVN 6909:2001 (NFC dựng sẵn, không sót NFD/mã cũ)."""
    invalid_cps: list[str] = []
    warnings: list[str] = []
    has_combining = False
    has_legacy = False

    for ch in text:
        cp = ord(ch)
        if cp in _COMBINING_VI_MARKS:
            has_combining = True
            invalid_cps.append(f"U+{cp:04X} (dấu tổ hợp rời NFD)")
            continue
        if not is_allowed_tcvn6909_char(ch):
            if ch in _LEGACY_TCVN3_SUSPECT_CHARS:
                has_legacy = True
            invalid_cps.append(f"U+{cp:04X} ('{ch}')")

    if has_combining:
        warnings.append("Phát hiện dấu thanh/nguyên âm tổ hợp rời (NFD) chưa chuẩn hóa về NFC theo TCVN 6909:2001.")
    if has_legacy:
        warnings.append("Phát hiện ký tự nghi ngờ thuộc bảng mã cũ TCVN3/ABC cần chuyển đổi sang Unicode TCVN 6909:2001.")

    unique_invalid = list(dict.fromkeys(invalid_cps))[:20]
    return TCVN6909ValidationResult(
        valid=len(unique_invalid) == 0 and not has_combining,
        has_uncomposed_combining_marks=has_combining,
        has_legacy_encoding_suspects=has_legacy,
        invalid_codepoints=unique_invalid,
        warnings=warnings,
    )


def normalize_document_ast(ast: DocumentAST) -> DocumentAST:
    """Chuẩn hóa TCVN 6909:2001 (NFC) đệ quy cho toàn bộ DocumentAST trước khi dựng file Word."""
    ast_copy = ast.model_copy(deep=True)
    ast_copy.doc_code = normalize_tcvn6909(ast_copy.doc_code)
    ast_copy.doc_title = normalize_tcvn6909(ast_copy.doc_title)
    ast_copy.banner.company_name = normalize_tcvn6909(ast_copy.banner.company_name)
    ast_copy.banner.company_short_name = normalize_tcvn6909(ast_copy.banner.company_short_name)
    ast_copy.banner.document_title = normalize_tcvn6909(ast_copy.banner.document_title)
    ast_copy.banner.doc_code = normalize_tcvn6909(ast_copy.banner.doc_code)
    ast_copy.banner.revision = normalize_tcvn6909(ast_copy.banner.revision)
    ast_copy.banner.effective_date = normalize_tcvn6909(ast_copy.banner.effective_date)
    ast_copy.banner.control_notice = normalize_tcvn6909(ast_copy.banner.control_notice)
    ast_copy.banner.footer_right_text = normalize_tcvn6909(ast_copy.banner.footer_right_text)

    for block in ast_copy.blocks:
        block.text = normalize_tcvn6909(block.text)
        block.items = [normalize_tcvn6909(item) for item in block.items]
        block.image_caption = normalize_tcvn6909(block.image_caption)
        if block.table is not None:
            block.table.caption = normalize_tcvn6909(block.table.caption)
            block.table.headers = [normalize_tcvn6909(h) for h in block.table.headers]
            block.table.rows = [
                [normalize_tcvn6909(cell) for cell in row] for row in block.table.rows
            ]

    return ast_copy
