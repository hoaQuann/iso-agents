"""Công cụ đọc & phân tích file mẫu văn phòng (DOCX, XLSX, PDF, MD) và phát hiện tên doanh nghiệp mẫu cũ."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from src.formatting.tcvn6909_validator import normalize_tcvn6909, validate_tcvn6909


def inspect_template_file(file_path: str | Path) -> dict[str, Any]:
    """Đọc nội dung mẫu, phát hiện mã hóa cũ TCVN3/VNI, trích xuất placeholder và tên công ty mẫu cũ."""
    path = Path(file_path)
    if not path.exists() or path.name.startswith("~$") or path.suffix.lower() in (".tmp", ".bak", ".lock"):
        return {"exists": False, "path": str(path), "text": "", "legacy_company_names": [], "placeholders": []}

    raw_text = ""
    suffix = path.suffix.lower()
    try:
        if suffix in (".md", ".txt"):
            raw_text = path.read_text(encoding="utf-8", errors="ignore")
        elif suffix == ".docx":
            from docx import Document

            doc = Document(str(path))
            lines = [p.text for p in doc.paragraphs if p.text.strip()]
            for sec in doc.sections:
                for tbl in sec.header.tables:
                    for row in tbl.rows:
                        lines.append(" | ".join(c.text.strip() for c in row.cells))
            for tbl in doc.tables:
                for row in tbl.rows:
                    lines.append(" | ".join(c.text.strip() for c in row.cells))
            raw_text = "\n".join(lines)
        elif suffix == ".pdf":
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            raw_text = "\n".join(page.extract_text() or "" for page in reader.pages)
            if len(raw_text.strip()) < 80:
                from src.tools.markdown_converter import convert_file_to_structured_markdown

                raw_text = convert_file_to_structured_markdown(path).markdown_body
        elif suffix == ".xlsx":
            import openpyxl

            wb = openpyxl.load_workbook(str(path), data_only=True)
            lines = []
            for name in wb.sheetnames:
                ws = wb[name]
                for row in ws.iter_rows(values_only=True):
                    vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
                    if vals:
                        lines.append(" | ".join(vals))
            raw_text = "\n".join(lines)
        elif suffix in (".doc", ".xls", ".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff"):
            from src.tools.markdown_converter import convert_file_to_structured_markdown

            raw_text = convert_file_to_structured_markdown(path).markdown_body
    except Exception as exc:
        return {
            "exists": False,
            "path": str(path),
            "file_name": path.name,
            "error": str(exc)[:200],
            "text": "",
            "legacy_company_names": [],
            "placeholders": [],
            "text_preview": "",
        }

    val_res = validate_tcvn6909(raw_text)
    clean_text = normalize_tcvn6909(raw_text)

    # Tìm tên công ty mẫu cũ có thể xuất hiện trong file template (để QA kiểm tra chống template leakage)
    legacy_matches = re.findall(
        r"CÔNG TY\s+(?:TNHH|CỔ PHẦN|CP|MTV)[^\n,|.;]{2,60}",
        clean_text,
        flags=re.IGNORECASE,
    )
    legacy_unique = list(dict.fromkeys(m.strip() for m in legacy_matches))[:5]

    placeholders = list(
        dict.fromkeys(re.findall(r"\{\{[^}]+\}\}|\[[A-Z0-9_\sĐÀ-Ỹ]{3,40}\]", clean_text))
    )[:20]

    return {
        "exists": True,
        "path": str(path),
        "file_name": path.name,
        "char_count": len(clean_text),
        "tcvn6909_valid_before_norm": val_res.valid,
        "legacy_encoding_detected": val_res.has_legacy_encoding_suspects,
        "legacy_company_names": legacy_unique,
        "placeholders": placeholders,
        "text_preview": clean_text[:12000],
    }
