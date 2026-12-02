"""Bộ chuyển đổi tài liệu đa định dạng (DOCX, XLSX, PDF chữ & PDF scan ảnh, MD, TXT) sang Markdown có cấu trúc chuẩn TCVN 6909:2001."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.formatting.tcvn6909_validator import normalize_tcvn6909


@dataclass
class MarkdownConversionResult:
    markdown_body: str
    converter_engine: str
    page_or_section_count: int
    used_gemini_ocr: bool = False


def _escape_md_cell(text: str) -> str:
    cleaned = re.sub(r"\s+", " ", normalize_tcvn6909(text)).strip()
    return cleaned.replace("|", "\\|")


def _rows_to_markdown_table(rows: list[list[str]]) -> str:
    """Chuyển ma trận hàng/cột thành bảng GitHub-Flavored Markdown sạch."""
    non_empty = [r for r in rows if any(c.strip() for c in r)]
    if not non_empty:
        return ""
    col_count = max(len(r) for r in non_empty)
    padded = [r + [""] * (col_count - len(r)) for r in non_empty]
    header = [_escape_md_cell(c) or f"Cột {i + 1}" for i, c in enumerate(padded[0])]
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join(["---"] * col_count) + " |",
    ]
    for row in padded[1:]:
        lines.append("| " + " | ".join(_escape_md_cell(c) for c in row) + " |")
    return "\n".join(lines)


def _convert_docx_to_markdown(file_path: Path) -> MarkdownConversionResult:
    """Chuyển file Word (.docx) sang Markdown bảo toàn thứ tự đoạn văn, cấp tiêu đề và bảng biểu."""
    from docx import Document
    from docx.document import Document as DocxDocument
    from docx.oxml.table import CT_Tbl
    from docx.oxml.text.paragraph import CT_P
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    doc: DocxDocument = Document(str(file_path))
    blocks: list[str] = []
    block_count = 0

    for child in doc.element.body.iterchildren():
        if isinstance(child, CT_P):
            p = Paragraph(child, doc)
            text = normalize_tcvn6909(p.text).strip()
            if not text:
                continue
            block_count += 1
            style_name = (p.style.name if p.style else "").lower()
            if "heading 1" in style_name or "title" in style_name:
                blocks.append(f"# {text}")
            elif "heading 2" in style_name:
                blocks.append(f"## {text}")
            elif "heading 3" in style_name:
                blocks.append(f"### {text}")
            elif "heading 4" in style_name:
                blocks.append(f"#### {text}")
            elif "list" in style_name or text.startswith(("-", "•", "*")):
                cleaned_bullet = re.sub(r"^[•\-\*]\s*", "", text)
                blocks.append(f"- {cleaned_bullet}")
            else:
                blocks.append(_promote_iso_or_law_heading(text))
        elif isinstance(child, CT_Tbl):
            tbl = Table(child, doc)
            rows = [[cell.text for cell in row.cells] for row in tbl.rows]
            md_tbl = _rows_to_markdown_table(rows)
            if md_tbl:
                block_count += 1
                blocks.append(md_tbl)

    return MarkdownConversionResult(
        markdown_body="\n\n".join(blocks).strip(),
        converter_engine="python_docx_structured_md",
        page_or_section_count=max(1, block_count),
    )


def _convert_xlsx_to_markdown(file_path: Path) -> MarkdownConversionResult:
    """Chuyển từng Sheet Excel (.xlsx) thành tiêu đề ## Sheet + Markdown Table."""
    import openpyxl

    wb = openpyxl.load_workbook(str(file_path), data_only=True)
    sections: list[str] = []
    for sheet_name in wb.sheetnames:
        ws = wb[sheet_name]
        rows: list[list[str]] = []
        for raw_row in ws.iter_rows(values_only=True):
            str_row = [normalize_tcvn6909(str(v)).strip() if v is not None else "" for v in raw_row]
            if any(str_row):
                rows.append(str_row)
        if rows:
            sections.append(f"## Sheet: {normalize_tcvn6909(sheet_name)}\n\n{_rows_to_markdown_table(rows)}")

    return MarkdownConversionResult(
        markdown_body="\n\n".join(sections).strip(),
        converter_engine="openpyxl_structured_md",
        page_or_section_count=len(wb.sheetnames),
    )


def _promote_iso_or_law_heading(line: str) -> str:
    """Tự nhận diện tiêu đề tiêu chuẩn ISO (4.1, 7.5.1), đề mục A./I. hoặc Chương/Điều luật Việt Nam thành Markdown heading."""
    s = line.strip()
    if not s or s.startswith("#") or len(s) > 160:
        return s
    if re.match(r"^(CHƯƠNG\s+[IVXLCDM\d]+|PHẦN\s+[IVXLCDM\d]+|PHỤ\s+LỤC\b)", s, flags=re.IGNORECASE):
        return f"## {s}"
    if re.match(r"^(Điều\s+\d+\.?|[A-Z]\.\s+[A-ZÀ-Ỹ])", s):
        return f"### {s}"
    if re.match(r"^(\d+\.\d+(?:\.\d+)?\s+[A-ZÀ-Ỹa-zà-ỹ])", s) and not s.endswith("."):
        return f"### {s}"
    return s


def _text_lines_to_structured_markdown(raw_text: str) -> str:
    """Biến văn bản phẳng (trích từ PDF/TXT) thành Markdown gọn gàng có đề mục Chương/Điều/Khoản rõ ràng."""
    cleaned = normalize_tcvn6909(raw_text)
    paragraphs = [p.strip() for p in re.split(r"\n{2,}", cleaned) if p.strip()]
    out_blocks: list[str] = []
    for para in paragraphs:
        lines = [ln.strip() for ln in para.splitlines() if ln.strip()]
        if len(lines) == 1:
            out_blocks.append(_promote_iso_or_law_heading(lines[0]))
        else:
            promoted_lines = [_promote_iso_or_law_heading(ln) for ln in lines]
            out_blocks.append("\n".join(promoted_lines))
    return "\n\n".join(out_blocks).strip()


def _convert_pdf_to_markdown(
    file_path: Path,
    *,
    router: GeminiRouter | None = None,
    system_instruction: str = "",
) -> MarkdownConversionResult:
    """Chuyển PDF sang Markdown theo thứ tự ưu tiên: Docling -> PyMuPDF/pypdf -> Gemini Native PDF OCR (khi là PDF scan ảnh)."""
    # 1. Nếu Docker bật Docling (bản nặng) -> xuất thẳng Markdown giữ nguyên bảng biểu phức tạp
    try:
        from docling.document_converter import DocumentConverter  # type: ignore

        conv = DocumentConverter().convert(str(file_path))
        md_text = normalize_tcvn6909(conv.document.export_to_markdown() or "")
        if len(md_text.strip()) >= 80:
            return MarkdownConversionResult(
                markdown_body=md_text.strip(),
                converter_engine="docling_markdown",
                page_or_section_count=1,
            )
    except Exception:
        pass

    # 2. Trích text bằng PyMuPDF hoặc pypdf
    page_texts: list[str] = []
    engine_used = "pypdf_structured_md"
    try:
        import pymupdf  # type: ignore

        with pymupdf.open(str(file_path)) as pdf:
            page_texts = [page.get_text("text") or "" for page in pdf]
        engine_used = "pymupdf_structured_md"
    except Exception:
        from pypdf import PdfReader

        reader = PdfReader(str(file_path))
        page_texts = [page.extract_text() or "" for page in reader.pages]

    page_count = max(1, len(page_texts))
    joined_text = "\n\n".join(t.strip() for t in page_texts if t.strip())
    avg_chars_per_page = len(joined_text) / page_count

    # 3. Nếu là PDF scan ảnh dấu đỏ (mật độ chữ < 120 ký tự/trang) -> dùng Gemini Native PDF chuyển sang Markdown!
    llm = router or get_gemini_router()
    if avg_chars_per_page < 120 and not llm.is_dry_run and file_path.stat().st_size <= 15 * 1024 * 1024:
        try:
            from google.genai import types  # type: ignore

            client = llm._get_client()
            model_name = llm.resolve_model_name("gemini_vision")
            prompt = (
                "Hãy chuyển đổi toàn bộ nội dung tài liệu PDF này sang định dạng Markdown chuẩn tiếng Việt TCVN 6909:2001.\n"
                "Yêu cầu bắt buộc:\n"
                "- Giữ nguyên chính xác mọi Chương, Điều, Khoản, Điểm, mã tiêu chuẩn ISO/TCVN/QCVN và số hiệu văn bản.\n"
                "- Chuyển tất cả bảng biểu sang bảng Markdown (`| Cột | ... |`).\n"
                "- Không tóm tắt làm mất ý, không tự bịa nội dung. Nếu đoạn nào quá mờ không đọc được, ghi `[KHÔNG ĐỌC RÕ TRÊN BẢN SCAN]`."
            )
            resp = client.models.generate_content(
                model=model_name,
                contents=[
                    prompt,
                    types.Part.from_bytes(data=file_path.read_bytes(), mime_type="application/pdf"),
                ],
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction or None,
                    temperature=0.0,
                    max_output_tokens=8192,
                ),
            )
            ocr_md = normalize_tcvn6909((resp.text or "").strip())
            if len(ocr_md) > len(joined_text):
                return MarkdownConversionResult(
                    markdown_body=ocr_md,
                    converter_engine="gemini_native_pdf_ocr_md",
                    page_or_section_count=page_count,
                    used_gemini_ocr=True,
                )
        except Exception:
            pass

    return MarkdownConversionResult(
        markdown_body=_text_lines_to_structured_markdown(joined_text),
        converter_engine=engine_used,
        page_or_section_count=page_count,
    )


def convert_file_to_structured_markdown(
    file_path: str | Path,
    *,
    router: GeminiRouter | None = None,
    system_instruction: str = "",
) -> MarkdownConversionResult:
    """Chuyển bất kỳ tệp được hỗ trợ (.docx, .xlsx, .pdf, .md, .txt) sang Markdown sạch chuẩn TCVN 6909:2001."""
    path = Path(file_path)
    suffix = path.suffix.lower()

    if suffix == ".md":
        return MarkdownConversionResult(
            markdown_body=normalize_tcvn6909(path.read_text(encoding="utf-8", errors="ignore")).strip(),
            converter_engine="native_markdown",
            page_or_section_count=1,
        )
    if suffix in (".txt", ".yaml", ".yml", ".json"):
        raw = path.read_text(encoding="utf-8", errors="ignore")
        return MarkdownConversionResult(
            markdown_body=_text_lines_to_structured_markdown(raw),
            converter_engine="text_to_structured_md",
            page_or_section_count=1,
        )
    if suffix == ".docx":
        return _convert_docx_to_markdown(path)
    if suffix == ".xlsx":
        return _convert_xlsx_to_markdown(path)
    if suffix == ".pdf":
        return _convert_pdf_to_markdown(path, router=router, system_instruction=system_instruction)

    return MarkdownConversionResult(markdown_body="", converter_engine="unsupported", page_or_section_count=0)


def build_frontmatter_markdown(
    *,
    markdown_body: str,
    metadata: dict[str, Any],
) -> str:
    """Gắn YAML Frontmatter chuẩn hóa lên đầu file Markdown để cả con người và RAG đều đọc được metadata."""
    clean_meta = {
        **metadata,
        "converted_at": metadata.get("converted_at") or datetime.now().isoformat(timespec="seconds"),
        "charset_standard": "TCVN 6909:2001 (Unicode NFC)",
    }
    fm = yaml.safe_dump(clean_meta, allow_unicode=True, sort_keys=False).strip()
    return f"---\n{fm}\n---\n\n{markdown_body.strip()}\n"


def chunk_markdown_by_headings(
    markdown_text: str,
    *,
    chunk_size: int = 1400,
    overlap: int = 200,
) -> list[str]:
    """Cắt chunk thông minh theo ranh giới tiêu đề Markdown (#, ##, ###) để không cắt đứt giữa bảng biểu hoặc giữa Điều luật."""
    text = markdown_text.strip()
    if not text:
        return []

    # Bỏ khối YAML frontmatter khi băm chunk (metadata đã lưu riêng trong metadata_json)
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            text = parts[2].strip()

    # Tách theo các dòng bắt đầu bằng #, ##, ###
    sections = re.split(r"(?m)(?=^#{1,3}\s+)", text)
    sections = [s.strip() for s in sections if s.strip()]
    if not sections:
        sections = [text]

    chunks: list[str] = []
    cur = ""
    for sec in sections:
        if len(cur) + len(sec) + 2 <= chunk_size:
            cur = f"{cur}\n\n{sec}".strip()
        else:
            if cur:
                chunks.append(cur)
            if len(sec) <= chunk_size:
                cur = sec
            else:
                # Nếu 1 mục quá dài -> tách tiếp theo đoạn văn, giữ nguyên tiêu đề mục ở đầu mỗi mảnh
                sec_lines = sec.splitlines()
                sec_heading = sec_lines[0] if sec_lines and sec_lines[0].startswith("#") else ""
                sub_paras = [p.strip() for p in sec.split("\n\n") if p.strip()]
                sub_cur = ""
                for sp in sub_paras:
                    if len(sub_cur) + len(sp) + 2 <= chunk_size:
                        sub_cur = f"{sub_cur}\n\n{sp}".strip()
                    else:
                        if sub_cur:
                            chunks.append(sub_cur)
                        if len(sp) <= chunk_size:
                            sub_cur = f"{sec_heading}\n\n{sp}".strip() if (sec_heading and not sp.startswith("#")) else sp
                        else:
                            start = 0
                            while start < len(sp):
                                end = min(len(sp), start + chunk_size)
                                piece = sp[start:end].strip()
                                if sec_heading and start > 0:
                                    piece = f"{sec_heading}\n\n{piece}"
                                chunks.append(piece)
                                if end >= len(sp):
                                    break
                                start = max(0, end - overlap)
                            sub_cur = ""
                cur = sub_cur
    if cur:
        chunks.append(cur)
    return chunks
