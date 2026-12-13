"""Deterministic DOCX and XLSX renderers for reviewed operational forms."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from src.core.state import (
    BannerMetadata,
    DocumentAST,
    DocumentBlock,
    DocumentTable,
    OperationalFormDraft,
)
from src.formatting.tcvn6909_docx_engine import TCVN6909DocxEngine
from src.formatting.tcvn6909_validator import normalize_tcvn6909


def _build_ast(form: OperationalFormDraft) -> DocumentAST:
    field_names = [field.field_name for field in form.fields]
    empty_row_cells = ["☐" if field.field_type == "checkbox" else "" for field in form.fields]
    notes = [
        "Các trường trong biểu mẫu được đề xuất tự động và cần người dùng xác nhận tại HITL #3."
        if any(field.needs_confirmation for field in form.fields)
        else "Biểu mẫu đã được người dùng xác nhận tại HITL #3."
    ]
    blocks = [
        DocumentBlock(block_type="heading", level=1, text=form.form_title),
        DocumentBlock(block_type="paragraph", text=f"Mã biểu mẫu: {form.form_code}"),
        DocumentBlock(block_type="paragraph", text=f"Tài liệu quy trình nguồn: {form.source_doc_code} — {form.source_doc_title}"),
        DocumentBlock(
            block_type="paragraph",
            text=f"Bộ phận lưu: {form.responsible_department or 'Cần xác nhận'}    Thời hạn lưu: {form.retention_period or 'Cần xác nhận'}",
        ),
        DocumentBlock(block_type="paragraph", text=notes[0]),
        DocumentBlock(
            block_type="table",
            table=DocumentTable(
                caption="Thông tin ghi nhận",
                headers=["STT", *field_names],
                rows=[[str(row_no), *empty_row_cells] for row_no in range(1, 13)],
                prefer_landscape=len(field_names) >= 6,
            ),
        ),
        DocumentBlock(block_type="paragraph", text=f"Nguồn trích: {form.source_section or form.source_doc_title} — {form.source_excerpt}"),
        DocumentBlock(block_type="signature_block"),
    ]
    return DocumentAST(
        doc_code=form.form_code,
        doc_title=form.form_title,
        doc_type="operational_form",
        banner=BannerMetadata(
            company_name=form.company_name,
            document_title=form.form_title,
            doc_code=form.form_code,
            control_notice="Bản biểu mẫu vận hành — kiểm soát theo tài liệu nguồn",
        ),
        blocks=blocks,
        rag_citations=[form.source_doc_code],
        drafted_by="deterministic_fallback",
    )


def render_operational_form_docx(form: OperationalFormDraft, output_path: str | Path) -> Path:
    clean_form = form.model_copy(deep=True)
    clean_form.form_title = normalize_tcvn6909(clean_form.form_title)
    clean_form.form_code = normalize_tcvn6909(clean_form.form_code)
    clean_form.company_name = normalize_tcvn6909(clean_form.company_name)
    clean_form.responsible_department = normalize_tcvn6909(clean_form.responsible_department)
    clean_form.retention_period = normalize_tcvn6909(clean_form.retention_period)
    clean_form.source_excerpt = normalize_tcvn6909(clean_form.source_excerpt)
    clean_form.source_section = normalize_tcvn6909(clean_form.source_section)
    clean_form.fields = [
        field.model_copy(update={"field_name": normalize_tcvn6909(field.field_name)})
        for field in clean_form.fields
    ]
    return TCVN6909DocxEngine().render(_build_ast(clean_form), output_path)


def render_operational_form_xlsx(form: OperationalFormDraft) -> bytes:
    workbook = Workbook()
    metadata = workbook.active
    metadata.title = "Thông tin biểu mẫu"
    metadata_rows = [
        ("Mã biểu mẫu", form.form_code),
        ("Tên biểu mẫu", form.form_title),
        ("Quy trình nguồn", f"{form.source_doc_code} — {form.source_doc_title}"),
        ("Bộ phận lưu", form.responsible_department or "Cần xác nhận"),
        ("Thời hạn lưu", form.retention_period or "Cần xác nhận"),
        ("Trích dẫn nguồn", f"{form.source_section}: {form.source_excerpt}".strip(": ")),
        ("Trạng thái", "Đã duyệt HITL #3" if form.status == "approved" else "Bản xem trước"),
    ]
    for row in metadata_rows:
        metadata.append([normalize_tcvn6909(str(cell)) for cell in row])
    metadata.column_dimensions["A"].width = 24
    metadata.column_dimensions["B"].width = 90
    for cell in metadata["A"]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
    for row in metadata.iter_rows():
        for cell in row:
            cell.data_type = "s"
            cell.alignment = Alignment(vertical="top", wrap_text=True)
    metadata.insert_rows(1)
    metadata["A1"] = "Đơn vị"
    metadata["B1"] = normalize_tcvn6909(form.company_name)
    metadata["A1"].font = Font(bold=True, color="FFFFFF")
    metadata["A1"].fill = PatternFill("solid", fgColor="1F4E78")
    metadata["B1"].data_type = "s"

    records = workbook.create_sheet("Biểu mẫu")
    headers = ["STT", *[normalize_tcvn6909(field.field_name) for field in form.fields]]
    records.append(headers)
    for cell in records[1]:
        cell.data_type = "s"
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1F4E78")
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    for row_no in range(1, 21):
        records.append([row_no, *("" for _ in form.fields)])
    records.freeze_panes = "A2"
    records.auto_filter.ref = records.dimensions
    records.row_dimensions[1].height = 32
    for col_no, title in enumerate(headers, start=1):
        records.column_dimensions[get_column_letter(col_no)].width = min(max(len(title) + 4, 14), 36)
    for row in records.iter_rows(min_row=2):
        for cell in row:
            if cell.value is not None:
                cell.data_type = "s" if isinstance(cell.value, str) else cell.data_type
            cell.alignment = Alignment(vertical="top", wrap_text=True)

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
