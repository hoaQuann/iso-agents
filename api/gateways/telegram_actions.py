"""Interactive Callback Action Handlers cho Telegram Gateway (ISO Agent Platform)."""

from __future__ import annotations

from datetime import datetime
import hashlib
import inspect
import logging
from pathlib import Path
import re
import tempfile
import threading
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from api.gateways.base_gateway import (
    DEFAULT_NEW_SESSION_TITLE,
    _normalize_thread_id,
    active_session_kv_key,
    attach_source_session_notice_if_switched,
    principal_own_keys,
    rename_session_kv_key,
    resolve_active_session,
    resolve_pending_rename_kv_key,
    scope_key,
)
import api.gateways.telegram_ui as _tg_ui
from api.gateways.telegram_ui import (
    _STATUS_LABELS,
    _find_bundle,
    _signed_btn,
    build_chat_next_step_buttons,
    build_pagination_row,
    build_selected_task_context_prefix,
    escape_tg_html,
    format_vn_datetime,
    frame_box,
    get_last_topic,
    get_selected_task,
    make_webapp_button,
    markdown_to_telegram_html,
    pack_thumb_rows,
    render_bundle_detail,
    render_bundles_list,
    render_docs_page,
    render_form_detail,
    render_forms_page,
    render_home_menu,
    render_new_doc_guide,
    render_research_monitor,
    render_stats_view,
    set_selected_task,
)
from src.formatting.tcvn6909_validator import normalize_tcvn6909

try:
    from api.gateways.telegram_media import render_sk17_health_card
except ImportError:  # pragma: no cover - isolated pre-merge fallback
    render_sk17_health_card = None  # type: ignore[assignment]
from src.core.settings import get_settings
from src.core.state import (
    BannerMetadata,
    DocumentAST,
    OperationalFormField,
    QAReport,
)
from src.formatting.operational_form_renderer import (
    render_operational_form_docx,
    render_operational_form_xlsx,
)
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store

logger = logging.getLogger("iso_agent.telegram_actions")

_ZIP_TELEGRAM_LIMIT_BYTES = 48 * 1024 * 1024
_BULK_APPROVE_GUARD = threading.Lock()
_BULK_APPROVE_LOCKS: dict[str, threading.Lock] = {}
_BULK_APPROVE_LOCK_MAX = 256


def _get_bulk_approve_lock(task_id: str) -> threading.Lock:
    with _BULK_APPROVE_GUARD:
        lock = _BULK_APPROVE_LOCKS.get(task_id)
        if lock is None:
            if len(_BULK_APPROVE_LOCKS) >= _BULK_APPROVE_LOCK_MAX:
                for old_k in [k for k, lk in _BULK_APPROVE_LOCKS.items() if not lk.locked()][:64]:
                    _BULK_APPROVE_LOCKS.pop(old_k, None)
            lock = threading.Lock()
            _BULK_APPROVE_LOCKS[task_id] = lock
        return lock


def _call_with_supported_kwargs(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Truyền an toàn các tham số mới (permissions, tool_calls_used, reply_text) tương thích cả trước & sau merge."""
    try:
        sig = inspect.signature(fn)
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        filtered = kwargs if has_varkw else {k: v for k, v in kwargs.items() if k in sig.parameters}
    except (TypeError, ValueError):
        filtered = kwargs
    return fn(*args, **filtered)


def attach_sk17_health_card_to_stats(
    res: dict[str, Any],
    store: PersistentWebMemoryStore,
    secret: str,
) -> dict[str, Any]:
    """Chạy SK-17 (read-only nhanh) và đính kèm Visual Health Card 4 trụ cột vào `/stats`."""
    try:
        from src.agents.coherence_reviewer_agent import run_system_coherence_review

        rep = run_system_coherence_review(
            db=store.db,
            run_rag_eval=False,
            llm_synthesis=False,
            propose_skill_patches=False,
            record_trace=False,
        )
        if render_sk17_health_card is not None:
            sub = rep.sub_scores or {}
            card = render_sk17_health_card(
                rep.coherence_score,
                rep.status,
                skills_score=int(sub.get("skills_parity", 0)),
                vault_score=int(sub.get("python_vault", 0)),
                rag_score=int(sub.get("rag_health", 0)),
                telemetry_score=int(sub.get("telemetry_resilience", 0)),
                findings_count=len(rep.findings),
                generated_at=rep.generated_at,
            )
            res["photos_to_send"] = [card]
    except Exception as exc:
        logger.debug("Bỏ qua đính kèm SK-17 card trên /stats: %s", exc)
    sk17_btn = _signed_btn("🩺 Sức khỏe SK-17", "r", "sk17", "go", secret=secret)
    if sk17_btn is not None:
        btns = list(res.get("buttons") or [])
        already = any(b.get("callback_data", "").startswith("r:sk17:") for r in btns for b in r if isinstance(b, dict))
        if not already:
            btns.append([sk17_btn])
            res["buttons"] = btns
    return res


def _load_or_build_workflow_state(task_id: str, store: PersistentWebMemoryStore) -> tuple[str, dict[str, Any] | None]:
    """Tải workflow state đã lưu hoặc dựng state tối thiểu từ generated_documents cho các đợt cũ."""
    loaded = store.load_workflow_state_by_task(task_id)
    if loaded is not None:
        return loaded[0], loaded[1]

    docs = store.list_generated_docs(task_id)
    if not docs:
        return "", None
    bundle = _find_bundle(task_id, store) or {}
    session_id = str(bundle.get("session_id") or f"TG-{task_id}")
    cname = str(bundle.get("company_name") or "Doanh nghiệp")
    asts: dict[str, Any] = {}
    qa_reports: dict[str, Any] = {}
    for d in docs:
        dc = str(d["doc_code"])
        title = str(d.get("file_name") or dc).replace(".docx", "")
        asts[dc] = DocumentAST(
            doc_code=dc,
            doc_title=title,
            doc_type="procedure_common",
            banner=BannerMetadata(company_name=cname, document_title=title, doc_code=dc),
            blocks=[],
        )
        qa_reports[dc] = QAReport(doc_code=dc, docx_path="", passed=bool(d.get("qa_passed")))
    return session_id, {
        "task_id": task_id,
        "session_id": session_id,
        "status": "completed",
        "drafted_asts": asts,
        "qa_reports": qa_reports,
    }


def _handle_menu_cb(
    gateway: Any,
    user_id: str | int,
    entity_id: str,
    action: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
    permissions: Any = None,
    principal: Any = None,
    owner_id: str = "",
    chat_id: str | int | None = None,
    message_thread_id: int | None = None,
) -> dict[str, Any]:
    if entity_id in {"rsrc", "stat", "dgst"} and not is_admin:
        return {"ok": False, "error": "⛔ Chức năng Tab 3 (Nghiên cứu, 7 Kho RAG & Staging) chỉ dành cho Quản trị viên."}
    if entity_id == "blds" and action.startswith("p"):
        page = int(action[1:]) if action[1:].isdigit() else 0
        return render_bundles_list(user_id, store, secret, page=page, edit_message=True, is_admin=is_admin, owner_ids=owner_ids)
    if entity_id == "newd":
        return render_new_doc_guide(user_id, store, secret, edit_message=True, owner_ids=owner_ids)
    if entity_id == "rsrc":
        return render_research_monitor(store, secret, selected_task_id=get_selected_task(user_id, store), edit_message=True)
    if entity_id == "stat":
        res_stat = render_stats_view(store, secret, edit_message=True)
        return attach_sk17_health_card_to_stats(res_stat, store, secret)
    if entity_id == "dgst":
        return render_staging_list(gateway._get_staging(), secret, page=0, edit_message=True)
    if action == "frm":
        tid = entity_id if entity_id != "none" else get_selected_task(user_id, store)
        if tid and not store.can_access_task(tid, owner_ids):
            tid = ""
        if not tid:
            bundles = store.list_document_bundles(limit=1, owner_ids=owner_ids)
            tid = bundles[0]["task_id"] if bundles else ""
        if tid:
            set_selected_task(user_id, tid, store)
            return render_forms_page(tid, store, secret, page=0, edit_message=True, chat_id=chat_id)
        return render_bundles_list(user_id, store, secret, page=0, edit_message=True, is_admin=is_admin, owner_ids=owner_ids)
    active_sid, active_ses = resolve_active_session(
        user_id,
        store,
        principal=principal,
        chat_id=chat_id,
        message_thread_id=message_thread_id,
        is_admin=is_admin,
        owner_ids=owner_ids,
        owner_id=owner_id,
    )
    menu_res = _call_with_supported_kwargs(
        render_home_menu,
        user_id,
        store,
        secret,
        edit_message=True,
        is_admin=is_admin,
        owner_ids=owner_ids,
        permissions=permissions,
        active_session_id=active_sid,
        active_session_title=str((active_ses or {}).get("title") or ""),
        chat_id=chat_id,
    )
    if isinstance(menu_res, dict):
        menu_res["session_id"] = active_sid
    return menu_res


def _generate_forms_for_task(
    task_id: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    chat_id: str | int | None = None,
) -> dict[str, Any]:
    from src.agents.form_builder_agent import extract_operational_form_drafts

    sid, ws = _load_or_build_workflow_state(task_id, store)
    if ws is None:
        return {"ok": False, "error": f"Không tìm thấy dữ liệu quy trình cho đợt `{task_id}`."}
    drafts = extract_operational_form_drafts(task_id, sid, ws, store=store)
    if not drafts:
        msg = frame_box(
            f"ĐỀ XUẤT BIỂU MẪU HITL #3 • {task_id}",
            ["Không tìm thấy danh mục biểu mẫu rõ ràng (BM/FM/PL) trong các tài liệu QA đạt."],
        )
        return {
            "ok": True,
            "message": msg,
            "parse_mode": "HTML",
            "buttons": [[_signed_btn("◀️ Chi tiết đợt", "p", task_id, "sel", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]],
        }
    saved = [store.create_operational_form_draft(form) for form in drafts]
    page_res = render_forms_page(task_id, store, secret, page=0, edit_message=False, chat_id=chat_id)
    page_res["message"] = f"✨ Đã trích xuất/nạp <b>{len(saved)}</b> biểu mẫu HITL #3 cho <code>{escape_tg_html(task_id)}</code>!\n\n{page_res['message']}"
    return page_res


def _export_task_zip(task_id: str, store: PersistentWebMemoryStore, secret: str) -> dict[str, Any]:
    zip_name, zip_bytes, counts = store.build_task_bundle_zip_bytes(task_id, include_approved_forms=True)
    if not counts["docs"] and not counts["form_files"]:
        return {"ok": False, "error": f"Đợt `{task_id}` chưa có tệp nào để nén ZIP."}
    if len(zip_bytes) > _ZIP_TELEGRAM_LIMIT_BYTES:
        msg = frame_box(
            f"GÓI ZIP QUÁ GIỚI HẠN TELEGRAM ({round(len(zip_bytes) / 1048576, 1)} MB)",
            ["Telegram Bot giới hạn gửi file ≤ 50 MB.", "Bạn hãy chọn tải từng tài liệu .docx hoặc tải .zip trên giao diện Web."],
        )
        zip_btns: list[list[dict[str, Any]]] = [
            [b for b in [_signed_btn("📄 Chọn tải từng file", "p", task_id, "d0", secret=secret), make_webapp_button("📄 Duyệt 76 TL (Mini App)", f"?view=hitl2&task_id={quote(str(task_id), safe='')}")] if isinstance(b, dict)],
            [b for b in [_signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)] if isinstance(b, dict)],
        ]
        return {
            "ok": True,
            "message": msg,
            "parse_mode": "HTML",
            "buttons": [r for r in zip_btns if r],
        }
    msg = frame_box(
        f"ĐÃ ĐÓNG GÓI TRỌN BỘ • {task_id}",
        [
            f"📦 Tệp: <code>{escape_tg_html(zip_name)}</code> ({round(len(zip_bytes) / 1024):,} KB)",
            f"📄 Tài liệu Word: <b>{counts['docs']}</b> file",
            f"📋 Biểu mẫu HITL #3 đã duyệt kèm theo: <b>{counts['form_files']}</b> file",
        ],
    )
    return {
        "ok": True,
        "message": msg,
        "parse_mode": "HTML",
        "documents_to_send": [(zip_name, zip_bytes, f"Trọn bộ hồ sơ {task_id} ({counts['docs']} tài liệu + {counts['form_files']} file biểu mẫu)")],
        "buttons": [
            [_signed_btn("📋 Xem Biểu mẫu HITL #3", "p", task_id, "f0", secret=secret), _signed_btn("📄 Xem từng file", "p", task_id, "d0", secret=secret)],
            [_signed_btn("📚 Đổi bộ hồ sơ", "m", "blds", "p0", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
        ],
    }


def _approve_all_forms_for_task(
    task_id: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    chat_id: str | int | None = None,
) -> dict[str, Any]:
    from api.forms_bulk_routes import bulk_approve_pending_operational_forms

    with _get_bulk_approve_lock(task_id):
        existing = store.list_operational_forms(task_id)
        pending_n = sum(1 for f in existing if f.status == "pending_review")
        approved_n = sum(1 for f in existing if f.status == "approved")
        if pending_n == 0:
            page_res = render_forms_page(task_id, store, secret, page=0, edit_message=True, chat_id=chat_id)
            page_res["message"] = (
                f"ℹ️ Toàn bộ biểu mẫu HITL #3 của đợt <code>{escape_tg_html(task_id)}</code> "
                f"đã được xử lý trước đó ({approved_n} đã duyệt). Không cần bấm lại.\n\n{page_res['message']}"
            )
            page_res["reply"] = page_res["message"]
            page_res["bulk_result"] = {
                "task_id": task_id,
                "approved_count": 0,
                "already_approved_count": approved_n,
                "skipped_count": 0,
                "remaining_pending_count": 0,
            }
            return page_res

        loaded = store.load_workflow_state_by_task(task_id)
        res = bulk_approve_pending_operational_forms(
            task_id,
            store,
            reviewer_note="Duyệt hàng loạt từ Telegram",
            workflow_state=loaded[1] if loaded else None,
        )
        page_res = render_forms_page(task_id, store, secret, page=0, edit_message=False, chat_id=chat_id)
        skip_txt = f" (bỏ qua {res['skipped_count']})" if res["skipped_count"] else ""
        page_res["message"] = (
            f"✅ Đã duyệt hàng loạt <b>{res['approved_count']}</b> biểu mẫu HITL #3{skip_txt} "
            f"&amp; tạo sẵn tệp Word (.docx) + Excel (.xlsx)! Bấm <b>📦 Tải .zip</b> bên dưới để tải toàn bộ.\n\n{page_res['message']}"
        )
        page_res["reply"] = page_res["message"]
        page_res["bulk_result"] = {k: v for k, v in res.items() if k != "forms"}
        return page_res


def _handle_project_cb(
    user_id: str | int,
    task_id: str,
    action: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
    chat_id: str | int | None = None,
) -> dict[str, Any]:
    if not store.can_access_task(task_id, owner_ids):
        return {"ok": False, "error": "⛔ Bạn không có quyền truy cập hồ sơ của người dùng khác."}
    set_selected_task(user_id, task_id, store)
    if action == "sel":
        return render_bundle_detail(user_id, task_id, store, secret, edit_message=True, is_admin=is_admin, owner_ids=owner_ids, chat_id=chat_id)
    if action.startswith("d") and action[1:].isdigit():
        return render_docs_page(task_id, store, secret, page=int(action[1:]), edit_message=True, chat_id=chat_id)
    if action.startswith("f") and action[1:].isdigit():
        return render_forms_page(task_id, store, secret, page=int(action[1:]), edit_message=True, chat_id=chat_id)
    if action == "fgen":
        return _generate_forms_for_task(task_id, store, secret, chat_id=chat_id)
    if action == "fall":
        return _approve_all_forms_for_task(task_id, store, secret, chat_id=chat_id)
    if action == "zip":
        return _export_task_zip(task_id, store, secret)
    if action == "ask":
        bundle = _find_bundle(task_id, store, owner_ids=owner_ids) or {}
        cname = bundle.get("company_name") or task_id
        msg = frame_box(
            f"CHẾ ĐỘ HỎI ĐÁP THEO BỘ HỒ SƠ • {task_id}",
            [
                f"Đã ghim bộ hồ sơ của <b>{escape_tg_html(cname)}</b>.",
                "Hãy gõ câu hỏi (VD: <i>\"Tóm tắt các quy trình chính trong bộ này\"</i> hoặc <i>\"Còn thiếu biểu mẫu nào?\"</i>).",
            ],
        )
        return {
            "ok": True,
            "message": msg,
            "parse_mode": "HTML",
            "buttons": [[_signed_btn("◀️ Chi tiết đợt", "p", task_id, "sel", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]],
        }
    return render_bundle_detail(user_id, task_id, store, secret, edit_message=True, is_admin=is_admin, owner_ids=owner_ids)


def _handle_doc_dl_cb(
    task_and_idx: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    owner_ids: set[str] | None = None,
) -> dict[str, Any]:
    parts = task_and_idx.split("|", 1)
    if len(parts) != 2 or not parts[1].isdigit():
        return {"ok": False, "error": "Tham chiếu tài liệu không hợp lệ."}
    tid, idx = parts[0], int(parts[1])
    if not store.can_access_task(tid, owner_ids):
        return {"ok": False, "error": "⛔ Bạn không có quyền tải tài liệu từ hồ sơ của người dùng khác."}
    docs = store.list_generated_docs(tid)
    if idx < 0 or idx >= len(docs):
        return {"ok": False, "error": "Không tìm thấy tài liệu ở vị trí đã chọn."}
    doc_code = str(docs[idx]["doc_code"])
    fetched = store.get_generated_docx_bytes(tid, doc_code)
    if fetched is None:
        return {"ok": False, "error": f"Không đọc được bytes của tài liệu `{doc_code}`."}
    fname, sub, raw = fetched
    msg = frame_box(
        f"XUẤT TÀI LIỆU WORD • {doc_code}",
        [
            f"📄 Tệp: <code>{escape_tg_html(fname)}</code>",
            f"📁 Thư mục: <code>{escape_tg_html(sub or 'Gốc')}</code>",
            f"💾 Dung lượng: {round(len(raw) / 1024, 1)} KB",
        ],
    )
    return {
        "ok": True,
        "message": msg,
        "parse_mode": "HTML",
        "documents_to_send": [(fname, raw, f"{tid} • {fname}")],
        "buttons": [
            [_signed_btn("📄 Chọn tài liệu khác", "p", tid, f"d{idx // 6}", secret=secret), _signed_btn("📦 Xuất trọn bộ .zip", "p", tid, "zip", secret=secret)],
            [_signed_btn("📋 Biểu mẫu HITL #3", "p", tid, "f0", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
        ],
    }


def _apply_form_review(form: Any, action: str, store: PersistentWebMemoryStore, secret: str) -> dict[str, Any]:
    if form.status != "pending_review":
        res = render_form_detail(form, secret, edit_message=True)
        res["message"] = f"ℹ️ Biểu mẫu này đang ở trạng thái <b>{_STATUS_LABELS.get(form.status, form.status)}</b>.\n\n{res['message']}"
        return res
    now_iso = datetime.now().isoformat(timespec="seconds")
    updated_fields = [
        OperationalFormField(
            field_name=f.field_name,
            field_type=f.field_type,
            required=f.required,
            source_excerpt=f.source_excerpt,
            needs_confirmation=False,
        )
        for f in form.fields
    ]
    if action == "no":
        rejected_form = form.model_copy(
            update={"status": "rejected", "reviewer_note": "Từ chối từ Telegram", "fields": updated_fields, "updated_at": now_iso}
        )
        store.save_operational_form_review(rejected_form)
        return render_form_detail(rejected_form, secret, edit_message=True)

    approved_form = form.model_copy(
        update={"status": "approved", "reviewer_note": "Duyệt từ Telegram", "fields": updated_fields, "updated_at": now_iso}
    )
    safe_code = re.sub(r"[^0-9A-Za-z._-]+", "_", approved_form.form_code).strip("_") or approved_form.form_id
    with tempfile.TemporaryDirectory(prefix="tg_form_") as td:
        docx_path = Path(td) / f"{safe_code}.docx"
        render_operational_form_docx(approved_form, docx_path)
        docx_bytes = docx_path.read_bytes()
    xlsx_bytes = render_operational_form_xlsx(approved_form)
    if not store.save_operational_form_review(approved_form, docx_bytes=docx_bytes, xlsx_bytes=xlsx_bytes):
        return {"ok": False, "error": "Không lưu được trạng thái duyệt biểu mẫu (có thể đã được duyệt trước đó)."}
    res = render_form_detail(approved_form, secret, edit_message=False)
    res["documents_to_send"] = [
        (f"{safe_code}.docx", docx_bytes, f"Biểu mẫu Word đã duyệt: {approved_form.form_code}"),
        (f"{safe_code}.xlsx", xlsx_bytes, f"Biểu mẫu Excel đã duyệt: {approved_form.form_code}"),
    ]
    res["message"] = f"✅ Đã duyệt & xuất DOCX/XLSX cho <b>{escape_tg_html(approved_form.form_code)}</b>!\n\n{res['message']}"
    return res


def _handle_form_cb(
    form_id: str,
    action: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    owner_ids: set[str] | None = None,
) -> dict[str, Any]:
    form = store.get_operational_form_by_id(form_id)
    if form is None:
        return {"ok": False, "error": f"Không tìm thấy biểu mẫu `{form_id}`."}
    if not store.can_access_task(form.task_id, owner_ids):
        return {"ok": False, "error": "⛔ Bạn không có quyền truy cập biểu mẫu của người dùng khác."}
    if action == "vw":
        return render_form_detail(form, secret, edit_message=True)
    if action in ("ok", "no"):
        with _get_bulk_approve_lock(f"frm:{form.form_id}"):
            fresh = store.get_operational_form_by_id(form_id) or form
            return _apply_form_review(fresh, action, store, secret)
    if action in ("dx", "xl"):
        fmt = "docx" if action == "dx" else "xlsx"
        fetched = store.get_approved_operational_form_file(form.task_id, form.form_id, fmt)
        if fetched is None:
            return {"ok": False, "error": "Biểu mẫu chưa được duyệt hoặc thiếu file đã xuất."}
        safe_code = re.sub(r"[^0-9A-Za-z._-]+", "_", form.form_code).strip("_") or form.form_id
        res = render_form_detail(form, secret, edit_message=False)
        res["documents_to_send"] = [(f"{safe_code}.{fmt}", fetched[1], f"{form.form_code} — {form.form_title}")]
        return res
    return render_form_detail(form, secret, edit_message=True)


def _render_sk17_report_view(
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    edit_message: bool = True,
) -> dict[str, Any]:
    from src.agents.coherence_reviewer_agent import run_system_coherence_review

    rep = run_system_coherence_review(
        db=store.db,
        run_rag_eval=False,
        llm_synthesis=False,
        propose_skill_patches=False,
        record_trace=False,
    )
    sub = rep.sub_scores or {}
    s_sk = int(sub.get("skills_parity", 0))
    s_pv = int(sub.get("python_vault", 0))
    s_rg = int(sub.get("rag_health", 0))
    s_tl = int(sub.get("telemetry_resilience", 0))
    status_badge = {"healthy": "✅ HEALTHY", "needs_attention": "⚠️ NEEDS ATTENTION", "degraded": "🔴 DEGRADED"}.get(
        rep.status, rep.status.upper()
    )
    lines = [
        f"🩺 <b>Tổng điểm SK-17:</b> <b>{rep.coherence_score}/100</b> ({escape_tg_html(status_badge)})",
        f"• <b>Skills Parity:</b> {s_sk}/25  •  <b>Python Vault:</b> {s_pv}/25",
        f"• <b>RAG &amp; FTS5:</b> {s_rg}/25  •  <b>Telemetry:</b> {s_tl}/25",
        f"• <b>Phát hiện cần lưu ý:</b> {len(rep.findings)} mục",
    ]
    for f in rep.findings[:3]:
        lines.append(f"  - <code>{escape_tg_html(f.code)}</code>: {escape_tg_html(f.message_vi[:120])}")

    msg = frame_box(
        f"KIỂM ĐỊNH ĐỒNG NHẤT HỆ THỐNG SK-17 • {rep.coherence_score}/100",
        lines,
        footer=f"Cập nhật lúc {rep.generated_at}",
    )
    buttons = [
        [
            _signed_btn("🔄 Quét lại SK-17", "r", "sk17", "go", secret=secret),
            _signed_btn("🛡️ Kiểm duyệt SK-18", "r", "gov", "go", secret=secret),
        ],
        [
            _signed_btn("🔬 Giám sát Nghiên cứu", "m", "rsrc", "go", secret=secret),
            _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
        ],
    ]
    out: dict[str, Any] = {
        "ok": True,
        "allowed": True,
        "coherence_score": rep.coherence_score,
        "status": rep.status,
        "sub_scores": dict(sub),
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": [[b for b in r if isinstance(b, dict)] for r in buttons],
        "edit_message": edit_message,
    }
    if render_sk17_health_card is not None:
        try:
            card = render_sk17_health_card(
                rep.coherence_score,
                rep.status,
                skills_score=s_sk,
                vault_score=s_pv,
                rag_score=s_rg,
                telemetry_score=s_tl,
                findings_count=len(rep.findings),
                generated_at=rep.generated_at,
            )
            out["photos_to_send"] = [card]
        except Exception as exc:
            logger.debug("Bỏ qua render_sk17_health_card: %s", exc)
    return out


def render_staging_list(
    staging_store: Any,
    secret: str,
    *,
    page: int = 0,
    edit_message: bool = True,
    status_banner: str = "",
) -> dict[str, Any]:
    """Hiển thị danh sách hàng chờ Staging 7 ngày phân trang (SK-18, tối đa 2 nút/hàng)."""
    items = staging_store.list_items(status="pending", warn_before_hours=48, limit=60)
    if not items:
        lines = []
        if status_banner:
            lines.extend([f"🔔 <b>{escape_tg_html(status_banner)}</b>", ""])
        lines.append("Hiện không có mục nào chờ duyệt trong Staging 7 ngày.")
        msg = frame_box("HÀNG CHỜ TỰ HỌC (STAGING 7 NGÀY)", lines)
        btns = [
            [
                _signed_btn("🔬 Giám sát Nghiên cứu", "m", "rsrc", "go", secret=secret),
                _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
            ]
        ]
        return {
            "ok": True,
            "allowed": True,
            "total_pending": 0,
            "message": msg,
            "reply": msg,
            "parse_mode": "HTML",
            "buttons": [[b for b in r if isinstance(b, dict)] for r in btns],
            "edit_message": edit_message,
        }

    per_page = 5
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    cur_page = max(0, min(int(page), total_pages - 1))
    start = cur_page * per_page
    slice_items = items[start : start + per_page]

    lines = []
    if status_banner:
        lines.extend([f"🔔 <b>{escape_tg_html(status_banner)}</b>", ""])
    buttons: list[list[dict[str, str] | None]] = []
    cur_row: list[dict[str, str] | None] = []
    for idx, it in enumerate(slice_items, start=start + 1):
        cid = str(it["candidate_id"])
        is_skill = it.get("entry_type") == "skill_patch"
        tag = "🛠️ SKILL" if is_skill else f"📚 {it.get('suggested_bucket', 'rag')}"
        urg = " ⚠️" if it.get("expiring_soon") else ""
        conf_pct = int(float(it.get("confidence_score") or 0.0) * 100)
        lines.append(
            f"{idx}. <code>{escape_tg_html(cid)}</code> [{escape_tg_html(tag)}]{urg} — "
            f"<b>{escape_tg_html(str(it.get('title') or '')[:64])}</b> "
            f"<i>({conf_pct}% • còn {it.get('hours_remaining', 0)}h)</i>"
        )
        cur_row.append(_signed_btn(f"🔎 {idx}. {cid[:12]}", "s", cid, "vw", secret=secret))
        if len(cur_row) == 2:
            buttons.append(cur_row)
            cur_row = []
    if cur_row:
        buttons.append(cur_row)

    nav_row: list[dict[str, str] | None] = []
    if cur_page > 0:
        nav_row.append(_signed_btn("◀️ Trước", "s", "lst", f"p{cur_page - 1}", secret=secret))
    if cur_page + 1 < total_pages:
        nav_row.append(_signed_btn("Sau ▶️", "s", "lst", f"p{cur_page + 1}", secret=secret))
    if nav_row:
        buttons.append(nav_row)

    buttons.append(
        [
            _signed_btn("🛡️ Kiểm duyệt SK-18", "r", "gov", "go", secret=secret),
            _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
        ]
    )
    msg = frame_box(
        f"HÀNG CHỜ TỰ HỌC STAGING ({cur_page + 1}/{total_pages})",
        lines,
        footer=f"Tổng {len(items)} mục chờ Admin duyệt • Chọn mục để xem chi tiết",
    )
    return {
        "ok": True,
        "allowed": True,
        "total_pending": len(items),
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": [[b for b in r if isinstance(b, dict)] for r in buttons if any(r)],
        "edit_message": edit_message,
    }


def render_staging_detail(
    candidate_id: str,
    staging_store: Any,
    secret: str,
    *,
    edit_message: bool = True,
) -> dict[str, Any]:
    """Hiển thị chi tiết 1 ứng viên Staging 7 ngày kèm nút Duyệt / Loại bỏ (Admin-only)."""
    all_items = staging_store.list_items(status="all", limit=200)
    item = next((it for it in all_items if str(it.get("candidate_id")) == candidate_id), None)
    if item is None:
        return {"ok": False, "error": f"Không tìm thấy mục Staging `{candidate_id}`."}

    is_skill = item.get("entry_type") == "skill_patch"
    conf_pct = int(float(item.get("confidence_score") or 0.0) * 100)
    preview = str(item.get("synthesized_content") or "")[:650]
    lines = [
        f"🆔 <b>Mã ứng viên:</b> <code>{escape_tg_html(candidate_id)}</code>",
        f"🏷️ <b>Loại:</b> {'Bản vá Skill' if is_skill else 'Tri thức RAG'} • <b>Kho:</b> <code>{escape_tg_html(item.get('suggested_bucket') or '')}</code>",
        f"📌 <b>Tiêu đề:</b> {escape_tg_html(item.get('title') or '')}",
        f"📊 <b>Độ tin cậy:</b> {conf_pct}% • ⏳ Còn {item.get('hours_remaining', 0)} giờ • Trạng thái: <b>{escape_tg_html(item.get('status') or '')}</b>",
        "",
        escape_tg_html(preview),
    ]
    buttons: list[list[dict[str, str] | None]] = []
    if item.get("status") == "pending":
        ok_lbl = "✅ Duyệt vá Skill" if is_skill else "✅ Lưu vào Kho RAG"
        buttons.append(
            [
                _signed_btn(ok_lbl, "s", candidate_id, "ok", secret=secret),
                _signed_btn("❌ Loại bỏ", "s", candidate_id, "no", secret=secret),
            ]
        )
    buttons.append(
        [
            _signed_btn("◀️ Danh sách Staging", "s", "lst", "p0", secret=secret),
            _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
        ]
    )
    msg = frame_box(f"CHI TIẾT STAGING • {candidate_id}", lines, footer="Chỉ Quản trị viên được phép duyệt hoặc loại bỏ")
    return {
        "ok": True,
        "allowed": True,
        "kind": "staging_detail",
        "entity_id": candidate_id,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": [[b for b in r if isinstance(b, dict)] for r in buttons if any(r)],
        "edit_message": edit_message,
    }


def _handle_staging_cb(
    gateway: Any,
    entity_id: str,
    action: str,
    secret: str,
) -> dict[str, Any]:
    st_store = gateway._get_staging()
    if entity_id == "lst" and action.startswith("p"):
        page = int(action[1:]) if action[1:].isdigit() else 0
        return render_staging_list(st_store, secret, page=page, edit_message=True)
    if action == "vw":
        return render_staging_detail(entity_id, st_store, secret, edit_message=True)
    if action in ("ok", "no"):
        decision = "approve" if action == "ok" else "reject"
        with _get_bulk_approve_lock(f"stg:{entity_id}"):
            all_items = st_store.list_items(status="all", limit=200)
            cur_item = next((it for it in all_items if str(it.get("candidate_id")) == entity_id), None)
            if cur_item is not None and str(cur_item.get("status") or "").lower() != "pending":
                cur_status = str(cur_item.get("status") or "")
                msg_dup = frame_box(
                    f"ĐÃ XỬ LÝ TRƯỚC ĐÓ • {entity_id}",
                    [
                        f"🆔 <b>Mã mục:</b> <code>{escape_tg_html(entity_id)}</code>",
                        f"• Mục Staging này đã ở trạng thái <b>{escape_tg_html(cur_status)}</b>. Bỏ qua thao tác bấm trùng.",
                    ],
                )
                btns_dup = [
                    [
                        _signed_btn("📥 Danh sách Staging", "s", "lst", "p0", secret=secret),
                        _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
                    ]
                ]
                return {
                    "ok": True,
                    "kind": "staging",
                    "entity_id": entity_id,
                    "decision": cur_status,
                    "already_reviewed": True,
                    "message": msg_dup,
                    "reply": msg_dup,
                    "parse_mode": "HTML",
                    "buttons": [[b for b in r if isinstance(b, dict)] for r in btns_dup],
                    "edit_message": True,
                }
            rev = st_store.review_candidates(
                [{"candidate_id": entity_id, "decision": decision}],
                router=gateway._get_router(),
            )
        verb = "ĐÃ DUYỆT LƯU" if decision == "approve" else "ĐÃ LOẠI BỎ"
        msg = frame_box(
            f"{verb} • {entity_id}",
            [
                f"🆔 <b>Mã mục:</b> <code>{escape_tg_html(entity_id)}</code>",
                f"📚 <b>Chunks nạp RAG:</b> +{rev['total_chunks_added']}",
                f"🛠️ <b>Bản vá Skill áp dụng:</b> +{rev['skill_patches_applied']}",
            ],
        )
        buttons = [
            [
                _signed_btn("📥 Danh sách Staging", "s", "lst", "p0", secret=secret),
                _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
            ]
        ]
        return {
            "ok": True,
            "kind": "staging",
            "entity_id": entity_id,
            "decision": decision,
            "already_reviewed": False,
            "result": rev,
            "message": msg,
            "reply": msg,
            "parse_mode": "HTML",
            "buttons": [[b for b in r if isinstance(b, dict)] for r in buttons],
            "edit_message": True,
        }
    return {"ok": False, "error": f"Thao tác Staging không hợp lệ: {entity_id}:{action}"}


def _handle_research_cb(
    user_id: str | int,
    entity_id: str,
    store: PersistentWebMemoryStore,
    secret: str,
) -> dict[str, Any]:
    tid = get_selected_task(user_id, store)
    if entity_id == "sk17":
        return _render_sk17_report_view(store, secret, edit_message=True)
    if entity_id == "run":
        from src.knowledge.autonomous_research_loop import run_autonomous_research_cycle

        try:
            rep = run_autonomous_research_cycle(
                max_questions=1,
                db=store.db,
                dry_run=bool(get_settings().dry_run),
            )
            banner = (
                f"Đã chạy 1 lượt Nghiên cứu: xử lý {rep.get('processed_count', 0)} câu, "
                f"đẩy {rep.get('staged_count', 0)} tri thức vào Staging."
            )
        except Exception as exc:
            logger.warning("Lỗi chạy nghiên cứu từ Telegram: %s", exc)
            banner = f"Không chạy được lượt nghiên cứu: {type(exc).__name__}"
        return render_research_monitor(store, secret, selected_task_id=tid, status_banner=banner, edit_message=True)
    if entity_id == "gov":
        from src.agents.learning_governor_agent import run_learning_governor

        try:
            rep = run_learning_governor(
                trigger_source="telegram_manual",
                auto_reject_blocked=True,
                allow_auto_apply_low_risk=False,
                run_vault_audit=False,
                db=store.db,
            )
            banner = f"SK-18 đạt {rep.governance_score}/100 • tự chặn {rep.rejected_count} • khuyến nghị duyệt {rep.recommended_count}."
        except Exception as exc:
            logger.warning("Lỗi chạy SK-18 từ Telegram: %s", exc)
            banner = f"Lỗi chạy SK-18: {type(exc).__name__}"
        return render_research_monitor(store, secret, selected_task_id=tid, status_banner=banner, edit_message=True)
    return render_research_monitor(store, secret, selected_task_id=tid, edit_message=True)


def _encode_session_cb_ref(session_id: str) -> str:
    fn = getattr(_tg_ui, "encode_session_cb_ref", None)
    if callable(fn):
        return str(fn(session_id))
    sid = str(session_id or "").strip()
    if len(sid.encode("utf-8")) <= 28 and ":" not in sid:
        return sid
    return f"~{hashlib.sha256(sid.encode('utf-8')).hexdigest()[:12]}"


def _resolve_session_cb_ref(
    ref: str,
    store: PersistentWebMemoryStore,
    *,
    owner_ids: set[str],
) -> str:
    fn = getattr(_tg_ui, "resolve_session_cb_ref", None)
    if callable(fn):
        return str(fn(ref, store, owner_ids=owner_ids) or "")
    clean_ref = str(ref or "").strip()
    if not clean_ref:
        return ""
    if clean_ref.startswith("~"):
        for ses in store.list_sessions(limit=200, owner_ids=owner_ids, include_archived=True):
            sid = str(ses.get("session_id") or "")
            if _encode_session_cb_ref(sid) == clean_ref:
                return sid
        return ""
    return clean_ref


def _sanitize_session_title(raw_title: str) -> tuple[bool, str, str]:
    raw = str(raw_title or "").strip()
    if not raw:
        return True, "", ""
    from api.gateways.telegram_media import check_telegram_prompt_injection

    safe_ok, safe_clean, block_reason = check_telegram_prompt_injection(raw, for_rag_import=False)
    if not safe_ok:
        return False, "", block_reason
    cleaned = re.sub(r"[\r\n]+", " ", normalize_tcvn6909(safe_clean)).strip()
    cleaned = re.sub(r"\s+", " ", cleaned).strip()[:60]
    return True, cleaned, ""


def render_sessions_list_view(
    user_id: str | int,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    page: int = 0,
    edit_message: bool = False,
    owner_ids: set[str] | None = None,
    active_session_id: str = "",
    chat_id: str | int | None = None,
    message_thread_id: int | None = None,
    status_banner: str = "",
) -> dict[str, Any]:
    own_keys = set(owner_ids) if owner_ids is not None else {f"tg:{str(user_id).strip()}", f"TG-{str(user_id).strip()}"}
    fn = getattr(_tg_ui, "render_sessions_list", None)
    if callable(fn):
        res = _call_with_supported_kwargs(
            fn,
            user_id,
            store,
            secret,
            page=page,
            edit_message=edit_message,
            owner_ids=own_keys,
            active_session_id=active_session_id,
            chat_id=chat_id,
            message_thread_id=message_thread_id,
            status_banner=status_banner,
        )
        if isinstance(res, dict):
            if status_banner and status_banner not in str(res.get("message") or ""):
                res["message"] = f"{escape_tg_html(status_banner)}\n\n{res.get('message') or ''}"
                res["reply"] = res["message"]
            res.setdefault("session_id", active_session_id)
            return res

    sessions = store.list_sessions(limit=50, owner_ids=own_keys, include_archived=False)
    counts = store.count_session_messages([str(s["session_id"]) for s in sessions])
    per_page = 5
    total_pages = max(1, (len(sessions) + per_page - 1) // per_page)
    cur_page = max(0, min(int(page), total_pages - 1))
    start = cur_page * per_page
    slice_items = sessions[start : start + per_page]

    lines: list[str] = []
    if status_banner:
        lines.extend([f"🔔 <b>{escape_tg_html(status_banner)}</b>", ""])
    buttons: list[list[dict[str, Any]]] = []
    if not slice_items:
        lines.append("Bạn chưa có phiên trò chuyện nào. Bấm <b>➕ Phiên mới</b> để bắt đầu.")
    for idx, ses in enumerate(slice_items, start=start + 1):
        sid = str(ses["session_id"])
        is_act = sid == active_session_id
        badge = "🟢" if is_act else "💬"
        origin = "🌐 Web" if sid.startswith("SES-") else "📱 TG"
        title = str(ses.get("title") or sid)
        msg_n = counts.get(sid, 0)
        ts = format_vn_datetime(str(ses.get("updated_at") or ""))
        lines.append(
            f"{badge} <b>#{idx}. {escape_tg_html(title[:48])}</b> [{origin}]\n"
            f"   <code>{escape_tg_html(sid)}</code> • {msg_n} tin • {escape_tg_html(ts)}"
        )
        ref = _encode_session_cb_ref(sid)
        short_lbl = title[:16] + ("…" if len(title) > 16 else "")
        row = [
            b
            for b in (
                _signed_btn(f"{badge} #{idx} {short_lbl}", "c", ref, "sw", secret=secret),
                _signed_btn("⚙️", "c", ref, "vw", secret=secret),
            )
            if isinstance(b, dict)
        ]
        if row:
            buttons.append(row)

    nav_row = build_pagination_row("c", "lst", page=cur_page, total_pages=total_pages, secret=secret, page_prefix="p")
    if nav_row:
        buttons.append(nav_row)
    buttons.extend(
        pack_thumb_rows(
            [
                _signed_btn("➕ Phiên mới", "c", "new", "go", secret=secret),
                _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
            ],
            max_per_row=2,
        )
    )
    msg = frame_box(
        f"DANH SÁCH PHIÊN CHAT ({cur_page + 1}/{total_pages})",
        lines,
        footer="Đồng bộ 2 chiều Web Tab 1 ↔ Telegram • Chọn phiên để chuyển ngữ cảnh",
    )
    return {
        "ok": True,
        "allowed": True,
        "session_id": active_session_id,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": [r for r in buttons if r],
        "edit_message": edit_message,
    }


def render_session_detail_view(
    user_id: str | int,
    target_sid: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    edit_message: bool = True,
    owner_ids: set[str] | None = None,
    active_session_id: str = "",
    chat_id: str | int | None = None,
) -> dict[str, Any]:
    ses = store.get_session(target_sid)
    if ses is None:
        return {"ok": False, "error": f"Không tìm thấy phiên `{target_sid}`."}
    msg_n = store.count_session_messages([target_sid]).get(target_sid, 0)
    fn = getattr(_tg_ui, "render_session_detail", None)
    if callable(fn):
        res = _call_with_supported_kwargs(
            fn,
            ses,
            secret,
            active_session_id=active_session_id,
            message_count=msg_n,
            edit_message=edit_message,
            chat_id=chat_id,
        )
        if isinstance(res, dict):
            res.setdefault("session_id", active_session_id or target_sid)
            return res

    origin = "🌐 Web" if target_sid.startswith("SES-") else "📱 TG"
    is_act = target_sid == active_session_id
    lines = [
        f"💬 <b>Tên phiên:</b> {escape_tg_html(ses.get('title') or target_sid)}",
        f"🆔 <b>Mã phiên:</b> <code>{escape_tg_html(target_sid)}</code> ({origin})",
        f"📌 <b>Trạng thái:</b> {'🟢 Đang hoạt động' if is_act else escape_tg_html(str(ses.get('status') or 'active'))}",
        f"✉️ <b>Số tin nhắn:</b> {msg_n}  •  🕒 {escape_tg_html(format_vn_datetime(str(ses.get('updated_at') or '')))}",
    ]
    if ses.get("company_name"):
        lines.append(f"🏢 <b>Công ty:</b> {escape_tg_html(str(ses['company_name']))}")
    ref = _encode_session_cb_ref(target_sid)
    btns: list[dict[str, Any] | None] = []
    if not is_act and ses.get("status") != "archived":
        btns.append(_signed_btn("✅ Chọn phiên này", "c", ref, "sw", secret=secret))
    btns.extend(
        [
            _signed_btn("✏️ Đổi tên", "c", ref, "rn", secret=secret),
            _signed_btn("🗄️ Lưu trữ", "c", ref, "ar", secret=secret),
            _signed_btn("◀️ Danh sách phiên", "c", "lst", "p0", secret=secret),
            _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
        ]
    )
    msg = frame_box(f"CHI TIẾT PHIÊN • {target_sid}", lines)
    return {
        "ok": True,
        "allowed": True,
        "session_id": active_session_id or target_sid,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": pack_thumb_rows(btns, max_per_row=2),
        "edit_message": edit_message,
    }


def create_new_chat_session(
    user_id: str | int,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    title: str = "",
    principal: Any = None,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
    owner_id: str = "",
    chat_id: str | int | None = None,
    message_thread_id: int | None = None,
    edit_message: bool = False,
) -> dict[str, Any]:
    from api.gateways.telegram_wizard import clear_wizard_state

    uid = str(user_id).strip()
    tid = _normalize_thread_id(message_thread_id)
    sk = scope_key(chat_id if chat_id is not None else uid, tid, user_id=uid)

    ok_t, clean_title, err_t = _sanitize_session_title(title)
    if not ok_t:
        return {
            "allowed": True,
            "ok": False,
            "reply": err_t,
            "message": err_t,
            "error": err_t,
        }
    init_title = clean_title or DEFAULT_NEW_SESSION_TITLE
    new_sid = f"TG-{uid}-{uuid4().hex[:6].upper()}"
    eff_owner = (
        principal.canonical_owner_id
        if principal is not None and getattr(principal, "canonical_owner_id", None)
        else (owner_id or f"tg:{uid}")
    )
    store.create_session(
        session_id=new_sid,
        title=init_title,
        company_name="",
        tax_code="",
        owner_id=eff_owner,
    )
    own_keys = principal_own_keys(
        principal,
        uid,
        is_admin=is_admin,
        owner_ids=owner_ids,
        owner_id=owner_id,
    )
    active_kv_key = active_session_kv_key(store, sk, uid, own_keys, tid)
    store.set_kv(active_kv_key, new_sid)
    store.set_kv(rename_session_kv_key(sk, uid, tid), "")
    if tid is None:
        clear_wizard_state(user_id, store)
        set_selected_task(user_id, "", store)

    ref = _encode_session_cb_ref(new_sid)
    msg = frame_box(
        "PHIÊN TRÒ CHUYỆN MỚI",
        [
            f"💬 <b>Tên phiên:</b> {escape_tg_html(init_title)}",
            f"🆔 <b>Mã phiên:</b> <code>{escape_tg_html(new_sid)}</code>",
            "✨ Đã tách sạch ngữ cảnh khỏi phiên cũ (không kế thừa lịch sử hoặc hồ sơ công ty trước đó).",
            "",
            "Hãy gõ câu hỏi hoặc gửi tài liệu để bắt đầu trao đổi!",
        ],
    )
    buttons = pack_thumb_rows(
        [
            _signed_btn("✏️ Đổi tên", "c", ref, "rn", secret=secret),
            _signed_btn("🗂 Danh sách phiên", "c", "lst", "p0", secret=secret),
            _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
        ],
        max_per_row=2,
    )
    return {
        "allowed": True,
        "ok": True,
        "session_id": new_sid,
        "new_session_id": new_sid,
        "title": init_title,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": buttons,
        "edit_message": edit_message,
    }


def arm_session_rename(
    user_id: str | int,
    target_sid: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    scope_k: str,
    own_keys: set[str],
    owner_id: str = "",
    active_session_id: str = "",
    edit_message: bool = True,
    rename_kv_key: str = "",
) -> dict[str, Any]:
    if not store.can_access_session(target_sid, own_keys):
        return {"ok": False, "allowed": True, "error": "⛔ Bạn không có quyền truy cập phiên trò chuyện của người dùng khác."}
    ses = store.get_session(target_sid)
    if ses is None:
        if target_sid not in own_keys:
            return {"ok": False, "allowed": True, "error": f"Không tìm thấy phiên `{target_sid}`."}
        ses = store.ensure_session(target_sid, owner_id=owner_id or f"tg:{str(user_id).strip()}")

    rk = rename_kv_key or rename_session_kv_key(scope_k, user_id, None)
    store.set_kv(rk, target_sid)
    ref = _encode_session_cb_ref(target_sid)
    msg = frame_box(
        "ĐỔI TÊN PHIÊN CHAT",
        [
            f"💬 <b>Phiên hiện tại:</b> {escape_tg_html(str(ses.get('title') or target_sid))}",
            f"🆔 <b>Mã phiên:</b> <code>{escape_tg_html(target_sid)}</code>",
            "",
            "Hãy gửi <b>tên mới</b> cho phiên này (tối đa 60 ký tự), hoặc gõ <code>/cancel</code> để hủy.",
        ],
    )
    return {
        "allowed": True,
        "ok": True,
        "session_id": active_session_id or target_sid,
        "pending_rename_session_id": target_sid,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": pack_thumb_rows(
            [
                _signed_btn("◀️ Chi tiết phiên", "c", ref, "vw", secret=secret),
                _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
            ],
            max_per_row=2,
        ),
        "edit_message": edit_message,
    }


def complete_session_rename(
    user_id: str | int,
    target_sid: str,
    raw_new_title: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    scope_k: str,
    own_keys: set[str],
    owner_id: str = "",
    active_session_id: str = "",
    chat_id: str | int | None = None,
    edit_message: bool = False,
    rename_kv_key: str = "",
) -> dict[str, Any]:
    rk = rename_kv_key or rename_session_kv_key(scope_k, user_id, None)
    if not store.can_access_session(target_sid, own_keys):
        store.set_kv(rk, "")
        err = "⛔ Bạn không có quyền truy cập phiên trò chuyện của người dùng khác."
        return {"allowed": True, "ok": False, "session_id": active_session_id, "error": err, "reply": err}

    ok_t, clean_title, err_t = _sanitize_session_title(raw_new_title)
    if not ok_t:
        return {"allowed": True, "ok": False, "session_id": active_session_id, "reply": err_t, "message": err_t, "error": err_t}
    if not clean_title:
        err_empty = "Tên phiên không được để trống. Hãy nhập tên mới hoặc gõ `/cancel` để hủy."
        return {"allowed": True, "ok": False, "session_id": active_session_id, "reply": err_empty, "message": err_empty, "error": err_empty}

    if store.get_session(target_sid) is None:
        store.ensure_session(target_sid, owner_id=owner_id or f"tg:{str(user_id).strip()}")
    store.rename_session(target_sid, clean_title)
    store.set_kv(rk, "")

    ref = _encode_session_cb_ref(target_sid)
    msg = frame_box(
        "ĐÃ ĐỔI TÊN PHIÊN CHAT",
        [
            f"✏️ <b>Tên mới:</b> {escape_tg_html(clean_title)}",
            f"🆔 <b>Mã phiên:</b> <code>{escape_tg_html(target_sid)}</code>",
        ],
    )
    return {
        "allowed": True,
        "ok": True,
        "session_id": active_session_id or target_sid,
        "renamed_session_id": target_sid,
        "title": clean_title,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": pack_thumb_rows(
            [
                _signed_btn("⚙️ Chi tiết phiên", "c", ref, "vw", secret=secret),
                _signed_btn("🗂 Danh sách phiên", "c", "lst", "p0", secret=secret),
                _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
            ],
            max_per_row=2,
        ),
        "edit_message": edit_message,
    }


def _handle_chat_session_cb(
    user_id: str | int,
    entity_id: str,
    action: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
    owner_id: str = "",
    permissions: Any = None,
    principal: Any = None,
    chat_id: str | int | None = None,
    message_thread_id: int | None = None,
) -> dict[str, Any]:
    if not is_admin and permissions is not None and not getattr(permissions, "can_use_chat", True):
        return {"ok": False, "error": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng Chat AI."}

    own_keys = principal_own_keys(
        principal,
        user_id,
        is_admin=is_admin,
        owner_ids=owner_ids,
        owner_id=owner_id,
    )
    uid = str(user_id).strip()
    tid = _normalize_thread_id(message_thread_id)
    sk = scope_key(chat_id if chat_id is not None else uid, tid, user_id=uid)
    active_sid, _ = resolve_active_session(
        user_id,
        store,
        principal=principal,
        chat_id=chat_id,
        message_thread_id=tid,
        is_admin=is_admin,
        owner_ids=owner_ids,
        owner_id=owner_id,
    )
    eff_owner = (
        principal.canonical_owner_id
        if principal is not None and getattr(principal, "canonical_owner_id", None)
        else (owner_id or f"tg:{uid}")
    )

    if entity_id == "lst" and action.startswith("p"):
        page = int(action[1:]) if action[1:].isdigit() else 0
        return render_sessions_list_view(
            user_id,
            store,
            secret,
            page=page,
            edit_message=True,
            owner_ids=own_keys,
            active_session_id=active_sid,
            chat_id=chat_id,
            message_thread_id=tid,
        )
    if entity_id == "new" and action == "go":
        return create_new_chat_session(
            user_id,
            store,
            secret,
            title="",
            principal=principal,
            is_admin=is_admin,
            owner_ids=owner_ids,
            owner_id=eff_owner,
            chat_id=chat_id,
            message_thread_id=tid,
            edit_message=True,
        )

    target_sid = _resolve_session_cb_ref(entity_id, store, owner_ids=own_keys)
    if not target_sid or not store.can_access_session(target_sid, own_keys):
        return {"ok": False, "error": "⛔ Bạn không có quyền truy cập phiên trò chuyện của người dùng khác."}

    target_ses = store.get_session(target_sid)
    if action == "sw":
        if target_ses is not None and target_ses.get("status") == "archived":
            return {"ok": False, "error": "⛔ Phiên trò chuyện này đã được lưu trữ (archived), không thể chuyển vào."}
        if target_ses is None:
            target_ses = store.ensure_session(target_sid, owner_id=eff_owner)
        active_kv_key = active_session_kv_key(store, sk, uid, own_keys, tid)
        store.set_kv(active_kv_key, target_sid)
        store.set_kv(rename_session_kv_key(sk, uid, tid), "")
        if tid is None:
            next_tid = str(target_ses.get("active_task_id") or "").strip()
            if next_tid and not store.can_access_task(next_tid, owner_ids):
                next_tid = ""
            set_selected_task(user_id, next_tid, store)

        origin = "🌐 Web" if target_sid.startswith("SES-") else "📱 TG"
        msg = frame_box(
            "ĐÃ CHUYỂN PHIÊN TRÒ CHUYỆN",
            [
                f"🟢 <b>Phiên đang dùng:</b> {escape_tg_html(str(target_ses.get('title') or target_sid))} [{origin}]",
                f"🆔 <b>Mã phiên:</b> <code>{escape_tg_html(target_sid)}</code>",
                "Bạn có thể gõ câu hỏi để tiếp tục ngay trong ngữ cảnh của phiên này.",
            ],
        )
        ref = _encode_session_cb_ref(target_sid)
        return {
            "ok": True,
            "allowed": True,
            "session_id": target_sid,
            "switched_to": target_sid,
            "message": msg,
            "reply": msg,
            "parse_mode": "HTML",
            "buttons": pack_thumb_rows(
                [
                    _signed_btn("⚙️ Chi tiết phiên", "c", ref, "vw", secret=secret),
                    _signed_btn("🗂 Danh sách phiên", "c", "lst", "p0", secret=secret),
                    _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
                ],
                max_per_row=2,
            ),
            "edit_message": True,
        }

    if action == "vw":
        return render_session_detail_view(
            user_id,
            target_sid,
            store,
            secret,
            edit_message=True,
            owner_ids=own_keys,
            active_session_id=active_sid,
            chat_id=chat_id,
        )

    if action == "rn":
        return arm_session_rename(
            user_id,
            target_sid,
            store,
            secret,
            scope_k=sk,
            own_keys=own_keys,
            owner_id=eff_owner,
            active_session_id=active_sid,
            edit_message=True,
            rename_kv_key=rename_session_kv_key(sk, uid, tid),
        )

    if action == "ar":
        if target_ses is None:
            return {"ok": False, "error": f"Không tìm thấy phiên `{target_sid}`."}
        store.archive_session(target_sid)
        rk, pending_rn = resolve_pending_rename_kv_key(store, sk, uid, own_keys, tid)
        if pending_rn == target_sid:
            store.set_kv(rk, "")

        new_active_sid = active_sid
        if target_sid == active_sid:
            active_kv_key = active_session_kv_key(store, sk, uid, own_keys, tid)
            remaining = store.list_sessions(limit=10, owner_ids=own_keys, include_archived=False)
            next_ses = next((s for s in remaining if str(s.get("session_id") or "") != target_sid), None)
            if next_ses is not None:
                new_active_sid = str(next_ses["session_id"])
                store.set_kv(active_kv_key, new_active_sid)
                if tid is None:
                    next_tid = str(next_ses.get("active_task_id") or "").strip()
                    if next_tid and not store.can_access_task(next_tid, owner_ids):
                        next_tid = ""
                    set_selected_task(user_id, next_tid, store)
            else:
                store.set_kv(active_kv_key, "")
                if tid is None:
                    set_selected_task(user_id, "", store)
                new_active_sid, _ = resolve_active_session(
                    user_id,
                    store,
                    principal=principal,
                    chat_id=chat_id,
                    message_thread_id=tid,
                    is_admin=is_admin,
                    owner_ids=owner_ids,
                    owner_id=owner_id,
                )

        lst_res = render_sessions_list_view(
            user_id,
            store,
            secret,
            page=0,
            edit_message=True,
            owner_ids=own_keys,
            active_session_id=new_active_sid,
            chat_id=chat_id,
            message_thread_id=tid,
            status_banner=f"Đã lưu trữ phiên {target_sid}.",
        )
        lst_res["archived_session_id"] = target_sid
        lst_res["session_id"] = new_active_sid
        return lst_res

    return {"ok": False, "error": f"Thao tác phiên chat không hợp lệ: {entity_id}:{action}"}


def _handle_next_cb(
    gateway: Any,
    user_id: str | int,
    entity_id: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
    owner_id: str = "",
    permissions: Any = None,
    principal: Any = None,
    chat_id: str | int | None = None,
    message_thread_id: int | None = None,
) -> dict[str, Any]:
    from src.agents.chat_memory_agent import run_chat_with_memory

    if (
        entity_id in {"docx", "chart", "deep", "tpl"}
        and not is_admin
        and permissions is not None
        and not getattr(permissions, "can_use_chat", True)
    ):
        return {"ok": False, "error": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng Chat AI."}

    session_id, active_ses = resolve_active_session(
        user_id,
        store,
        principal=principal,
        chat_id=chat_id,
        message_thread_id=message_thread_id,
        is_admin=is_admin,
        owner_ids=owner_ids,
        owner_id=owner_id,
    )
    topic = get_last_topic(user_id, store) or "Quản lý chất lượng theo tiêu chuẩn ISO 9001:2026"
    ctx_prefix = build_selected_task_context_prefix(user_id, store, owner_ids=owner_ids)
    depth = "standard"

    if entity_id == "docx":
        prompt = f"Hãy biên soạn chi tiết nội dung về chủ đề sau và gọi tool `export_chat_docx` xuất thành file Word (.docx) hoàn chỉnh: {topic}"
    elif entity_id == "chart":
        prompt = f"Hãy thiết kế số liệu minh họa hợp lý và gọi tool `render_chart_artifact` vẽ biểu đồ PNG trực quan phục vụ chủ đề: {topic}"
    elif entity_id == "deep":
        depth = "deep"
        prompt = f"Hãy phân tích chuyên sâu kết hợp chuẩn ISO, quy định pháp luật VN liên quan và cách vận dụng tài liệu/biểu mẫu thực tế cho: {topic}"
    elif entity_id == "tpl":
        prompt = "Hãy gọi tool kiểm tra cây thư mục Google Drive hiện có và liệt kê ngắn gọn các file mẫu chính sẵn sàng điền."
    else:
        menu_res = _call_with_supported_kwargs(
            render_home_menu,
            user_id,
            store,
            secret,
            edit_message=False,
            is_admin=is_admin,
            owner_ids=owner_ids,
            permissions=permissions,
            active_session_id=session_id,
            active_session_title=str((active_ses or {}).get("title") or ""),
            chat_id=chat_id,
        )
        if isinstance(menu_res, dict):
            menu_res["session_id"] = session_id
        return menu_res

    full_prompt = prompt if entity_id == "deep" else (f"{ctx_prefix}\n\n{prompt}" if ctx_prefix else prompt)
    can_sales = bool(is_admin or (True if permissions is None else getattr(permissions, "can_use_sales", True)))
    res = _call_with_supported_kwargs(
        run_chat_with_memory,
        session_id=session_id,
        user_message=full_prompt,
        response_depth=depth,
        store=store,
        staging=gateway._get_staging(),
        router=gateway._router,
        user_role="admin" if is_admin else "member",
        owner_id=owner_id or f"tg:{str(user_id).strip()}",
        owner_ids=owner_ids,
        selected_task_id=get_selected_task(user_id, store),
        can_use_sales=can_sales,
        principal=principal,
        channel="telegram",
    )
    html_reply = markdown_to_telegram_html(res["assistant_message"]["content"])
    artifacts = res.get("artifacts", [])
    out_next: dict[str, Any] = {
        "ok": True,
        "session_id": session_id,
        "message": html_reply,
        "parse_mode": "HTML",
        "artifacts": artifacts,
        "buttons": _call_with_supported_kwargs(
            build_chat_next_step_buttons,
            user_id,
            artifacts=artifacts,
            tool_calls_used=res.get("tool_calls_used", []),
            reply_text=res["assistant_message"]["content"],
            store=store,
            secret=secret,
            is_admin=is_admin,
            owner_ids=owner_ids,
            permissions=permissions,
        ),
    }
    return attach_source_session_notice_if_switched(
        out_next,
        source_session_id=session_id,
        user_id=user_id,
        store=store,
        principal=principal,
        chat_id=chat_id,
        message_thread_id=message_thread_id,
        is_admin=is_admin,
        owner_ids=owner_ids,
        owner_id=owner_id,
    )


def handle_interactive_callback(
    gateway: Any,
    user_id: str | int,
    kind: str,
    entity_id: str,
    action: str,
    *,
    store: PersistentWebMemoryStore | None = None,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
    owner_id: str = "",
    permissions: Any = None,
    principal: Any = None,
    chat_id: str | int | None = None,
    message_thread_id: int | None = None,
) -> dict[str, Any]:
    """Điều phối mọi nút bấm tương tác Telegram (`m`, `p`, `d`, `f`, `r`, `s`, `w`, `n`, `c`)."""
    st = store or get_web_memory_store()
    secret = gateway.config.hmac_secret
    if kind == "m":
        return _handle_menu_cb(
            gateway,
            user_id,
            entity_id,
            action,
            st,
            secret,
            is_admin=is_admin,
            owner_ids=owner_ids,
            permissions=permissions,
            principal=principal,
            owner_id=owner_id,
            chat_id=chat_id,
            message_thread_id=message_thread_id,
        )
    if kind == "c":
        return _handle_chat_session_cb(
            user_id,
            entity_id,
            action,
            st,
            secret,
            is_admin=is_admin,
            owner_ids=owner_ids,
            owner_id=owner_id,
            permissions=permissions,
            principal=principal,
            chat_id=chat_id,
            message_thread_id=message_thread_id,
        )
    if kind == "p":
        return _handle_project_cb(user_id, entity_id, action, st, secret, is_admin=is_admin, owner_ids=owner_ids, chat_id=chat_id)
    if kind == "d":
        return _handle_doc_dl_cb(entity_id, st, secret, owner_ids=owner_ids)
    if kind == "f":
        return _handle_form_cb(entity_id, action, st, secret, owner_ids=owner_ids)
    if kind == "r":
        if not is_admin:
            return {"ok": False, "error": "⛔ Chỉ Quản trị viên mới được giám sát và kích hoạt Nghiên cứu sâu / SK-18."}
        return _handle_research_cb(user_id, entity_id, st, secret)
    if kind == "s":
        if not is_admin:
            return {"ok": False, "error": "⛔ Chỉ Quản trị viên mới được duyệt Hàng chờ Tự học (Staging / Tab 3)."}
        return _handle_staging_cb(gateway, entity_id, action, secret)
    if kind == "w":
        from api.gateways.telegram_wizard import handle_wizard_callback

        return handle_wizard_callback(
            gateway,
            user_id,
            entity_id,
            action,
            st,
            secret,
            is_admin=is_admin,
            owner_ids=owner_ids,
            owner_id=owner_id,
        )
    if kind == "n":
        return _handle_next_cb(
            gateway,
            user_id,
            entity_id,
            st,
            secret,
            is_admin=is_admin,
            owner_ids=owner_ids,
            owner_id=owner_id,
            permissions=permissions,
            principal=principal,
            chat_id=chat_id,
            message_thread_id=message_thread_id,
        )
    return {"ok": False, "error": f"Loại thao tác '{kind}' không được hỗ trợ."}


def handle_delivery_media_intake(
    gateway: Any,
    user_id: str | int,
    file_bytes: bytes,
    filename: str,
    *,
    mime_type: str = "",
    caption: str = "",
    store: PersistentWebMemoryStore | None = None,
    owner_ids: set[str] | None = None,
) -> dict[str, Any]:
    """Ủy quyền xử lý PDF sơ đồ tổ chức / ảnh lưu đồ sản xuất về Delivery Wizard."""
    from api.gateways.telegram_wizard import handle_delivery_media_intake as _wiz_media_intake

    return _wiz_media_intake(
        gateway,
        user_id,
        file_bytes,
        filename,
        mime_type=mime_type,
        caption=caption,
        store=store,
        owner_ids=owner_ids,
    )
