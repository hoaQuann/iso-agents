"""Router & Service duyệt hàng loạt tất cả biểu mẫu HITL #3 (dùng chung cho Web SPA & Telegram)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import tempfile
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from src.agents.form_builder_agent import document_ast_sha256
from src.core.settings import get_settings
from src.core.telemetry import emit_agent_flow
from src.core.user_auth import ADMIN_PRINCIPAL, AuthPrincipal
from src.formatting.operational_form_renderer import (
    render_operational_form_docx,
    render_operational_form_xlsx,
)
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store
from src.core.state import OperationalFormDraft, OperationalFormField

forms_bulk_router = APIRouter(tags=["HITL #3 Bulk Review"])


class BulkFormOverrideItem(BaseModel):
    form_code: str | None = None
    form_title: str | None = None
    responsible_department: str | None = None
    retention_period: str | None = None
    fields: list[OperationalFormField] | None = None


class BulkApproveOperationalFormsRequest(BaseModel):
    reviewer_note: str = Field(default="Duyệt hàng loạt HITL #3", max_length=240)
    overrides: dict[str, BulkFormOverrideItem] = Field(default_factory=dict)


def _check_source_integrity(form: OperationalFormDraft, workflow_state: dict[str, Any] | None) -> str | None:
    if not workflow_state:
        return None
    qa_reports = workflow_state.get("qa_reports") or {}
    drafted_asts = workflow_state.get("drafted_asts") or {}
    if form.source_doc_code not in qa_reports and form.source_doc_code not in drafted_asts:
        return None
    source_qa = qa_reports.get(form.source_doc_code)
    source_ast = drafted_asts.get(form.source_doc_code)
    source_passed = source_qa.passed if hasattr(source_qa, "passed") else bool((source_qa or {}).get("passed", False))
    if not source_passed or source_ast is None:
        return "Tài liệu nguồn không còn QA đạt hoặc không khả dụng."
    if form.source_ast_sha256 and document_ast_sha256(source_ast) != form.source_ast_sha256:
        return "Tài liệu nguồn đã thay đổi sau khi tạo bản nháp."
    return None


def _build_approved_form(
    form: OperationalFormDraft,
    override: dict[str, Any] | None,
    *,
    reviewer_note: str,
    now_iso: str,
) -> tuple[OperationalFormDraft | None, str | None]:
    ov = override or {}
    raw_fields = ov.get("fields") if ov.get("fields") is not None else form.fields
    fields = [
        (f if isinstance(f, OperationalFormField) else OperationalFormField.model_validate(f)).model_copy(
            update={"needs_confirmation": False}
        )
        for f in (raw_fields or [])
    ]
    if not fields:
        return None, "Biểu mẫu chưa có trường dữ liệu nào."
    data = form.model_dump(mode="python")
    data.update(
        {
            "form_code": str(ov.get("form_code") if ov.get("form_code") is not None else form.form_code).strip() or form.form_code,
            "form_title": str(ov.get("form_title") if ov.get("form_title") is not None else form.form_title).strip() or form.form_title,
            "responsible_department": str(
                ov.get("responsible_department") if ov.get("responsible_department") is not None else form.responsible_department
            ).strip(),
            "retention_period": str(
                ov.get("retention_period") if ov.get("retention_period") is not None else form.retention_period
            ).strip(),
            "fields": fields,
            "status": "approved",
            "reviewer_note": reviewer_note.strip() or "Duyệt hàng loạt HITL #3",
            "updated_at": now_iso,
        }
    )
    return OperationalFormDraft.model_validate(data), None


def bulk_approve_pending_operational_forms(
    task_id: str,
    store: PersistentWebMemoryStore,
    *,
    reviewer_note: str = "Duyệt hàng loạt HITL #3",
    overrides: dict[str, dict[str, Any]] | None = None,
    workflow_state: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Duyệt hàng loạt toàn bộ biểu mẫu đang `pending_review` và xuất sẵn `.docx` + `.xlsx`."""
    all_forms = store.list_operational_forms(task_id)
    used_codes = {f.form_code.strip().casefold() for f in all_forms if f.status == "approved"}
    already_approved = len(used_codes)
    approved_forms: list[OperationalFormDraft] = []
    skipped: list[dict[str, str]] = []
    now_iso = datetime.now().isoformat(timespec="seconds")
    ov_map = overrides or {}
    output_root = get_settings().resolved_output_dir
    output_root.mkdir(parents=True, exist_ok=True)

    for form in all_forms:
        if form.status != "pending_review":
            continue
        integrity_err = _check_source_integrity(form, workflow_state)
        if integrity_err:
            skipped.append({"form_id": form.form_id, "form_code": form.form_code, "reason": integrity_err})
            continue
        candidate, err = _build_approved_form(form, ov_map.get(form.form_id), reviewer_note=reviewer_note, now_iso=now_iso)
        if candidate is None:
            skipped.append({"form_id": form.form_id, "form_code": form.form_code, "reason": err or "Dữ liệu không hợp lệ."})
            continue
        code_key = candidate.form_code.strip().casefold()
        if code_key in used_codes:
            skipped.append({"form_id": form.form_id, "form_code": candidate.form_code, "reason": f"Trùng mã '{candidate.form_code}'."})
            continue
        with tempfile.TemporaryDirectory(prefix="hitl3_bulk_", dir=output_root) as tmp_dir:
            docx_path = Path(tmp_dir) / "operational_form.docx"
            render_operational_form_docx(candidate, docx_path)
            docx_bytes = docx_path.read_bytes()
        xlsx_bytes = render_operational_form_xlsx(candidate)
        if not store.save_operational_form_review(candidate, docx_bytes=docx_bytes, xlsx_bytes=xlsx_bytes):
            skipped.append({"form_id": form.form_id, "form_code": candidate.form_code, "reason": "Biểu mẫu đã được xử lý trước đó."})
            continue
        used_codes.add(code_key)
        approved_forms.append(candidate)

    updated_forms = store.list_operational_forms(task_id)
    remaining_pending = sum(1 for f in updated_forms if f.status == "pending_review")
    emit_agent_flow(
        task_id,
        "hitl_3",
        "hitl_paused" if remaining_pending else "done",
        meta={"bulk_approved": len(approved_forms), "skipped": len(skipped)},
    )
    return {
        "task_id": task_id,
        "approved_count": len(approved_forms),
        "skipped_count": len(skipped),
        "already_approved_count": already_approved,
        "remaining_pending_count": remaining_pending,
        "skipped": skipped,
        "forms": updated_forms,
    }


@forms_bulk_router.post("/api/v1/forms/{task_id}/approve-all")
def bulk_approve_operational_forms_endpoint(
    task_id: str,
    req: BulkApproveOperationalFormsRequest,
    request: Request,
) -> dict[str, Any]:
    """Duyệt hàng loạt mọi biểu mẫu HITL #3 đang chờ duyệt của một đợt hồ sơ."""
    store = get_web_memory_store()
    principal = getattr(request.state, "principal", None)
    p = principal if isinstance(principal, AuthPrincipal) else ADMIN_PRINCIPAL
    owner_ids = None if p.is_admin else set(p.owner_keys)
    if owner_ids is not None and not store.can_access_task(task_id, owner_ids):
        raise HTTPException(status_code=403, detail="Bạn không có quyền truy cập hồ sơ của người dùng khác.")

    loaded = store.load_workflow_state_by_task(task_id)
    forms_existing = store.list_operational_forms(task_id)
    if loaded is None and not forms_existing:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy task_id='{task_id}'.")

    ov_dicts = {fid: item.model_dump(mode="python") for fid, item in (req.overrides or {}).items()}
    res = bulk_approve_pending_operational_forms(
        task_id,
        store,
        reviewer_note=req.reviewer_note,
        overrides=ov_dicts,
        workflow_state=loaded[1] if loaded else None,
    )
    return {**res, "forms": [f.model_dump(mode="json") for f in res["forms"]]}
