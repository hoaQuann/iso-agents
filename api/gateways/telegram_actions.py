"""Interactive Callback Action Handlers cho Telegram Gateway (ISO Agent Platform)."""

from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
import re
import tempfile
from typing import Any

from api.gateways.telegram_ui import (
    _STATUS_LABELS,
    _find_bundle,
    _signed_btn,
    build_chat_next_step_buttons,
    build_selected_task_context_prefix,
    escape_tg_html,
    frame_box,
    get_last_topic,
    get_selected_task,
    markdown_to_telegram_html,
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
        return render_stats_view(store, secret, edit_message=True)
    if entity_id == "dgst":
        digest = gateway._get_staging().build_weekly_digest(warn_before_hours=48)
        if not (digest.get("items") or []):
            msg = frame_box("HÀNG CHỜ TỰ HỌC (STAGING)", ["Hiện không có mục nào chờ duyệt trong Staging 7 ngày."])
            return {
                "ok": True,
                "message": msg,
                "parse_mode": "HTML",
                "buttons": [[_signed_btn("🔬 Giám sát Nghiên cứu", "m", "rsrc", "go", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]],
                "edit_message": True,
            }
        return {"ok": True, "digest": digest, "message": digest["digest_markdown"]}
    if action == "frm":
        tid = entity_id if entity_id != "none" else get_selected_task(user_id, store)
        if tid and not store.can_access_task(tid, owner_ids):
            tid = ""
        if not tid:
            bundles = store.list_document_bundles(limit=1, owner_ids=owner_ids)
            tid = bundles[0]["task_id"] if bundles else ""
        if tid:
            set_selected_task(user_id, tid, store)
            return render_forms_page(tid, store, secret, page=0, edit_message=True)
        return render_bundles_list(user_id, store, secret, page=0, edit_message=True, is_admin=is_admin, owner_ids=owner_ids)
    return render_home_menu(user_id, store, secret, edit_message=True, is_admin=is_admin, owner_ids=owner_ids)


def _generate_forms_for_task(task_id: str, store: PersistentWebMemoryStore, secret: str) -> dict[str, Any]:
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
    page_res = render_forms_page(task_id, store, secret, page=0, edit_message=False)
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
        return {
            "ok": True,
            "message": msg,
            "parse_mode": "HTML",
            "buttons": [[_signed_btn("📄 Chọn tải từng file", "p", task_id, "d0", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]],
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


def _approve_all_forms_for_task(task_id: str, store: PersistentWebMemoryStore, secret: str) -> dict[str, Any]:
    from api.forms_bulk_routes import bulk_approve_pending_operational_forms

    loaded = store.load_workflow_state_by_task(task_id)
    res = bulk_approve_pending_operational_forms(
        task_id,
        store,
        reviewer_note="Duyệt hàng loạt từ Telegram",
        workflow_state=loaded[1] if loaded else None,
    )
    page_res = render_forms_page(task_id, store, secret, page=0, edit_message=False)
    skip_txt = f" (bỏ qua {res['skipped_count']})" if res["skipped_count"] else ""
    page_res["message"] = (
        f"✅ Đã duyệt hàng loạt <b>{res['approved_count']}</b> biểu mẫu HITL #3{skip_txt} "
        f"&amp; tạo sẵn tệp Word (.docx) + Excel (.xlsx)! Bấm <b>📦 Tải .zip</b> bên dưới để tải toàn bộ.\n\n{page_res['message']}"
    )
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
) -> dict[str, Any]:
    if not store.can_access_task(task_id, owner_ids):
        return {"ok": False, "error": "⛔ Bạn không có quyền truy cập hồ sơ của người dùng khác."}
    set_selected_task(user_id, task_id, store)
    if action == "sel":
        return render_bundle_detail(user_id, task_id, store, secret, edit_message=True, is_admin=is_admin, owner_ids=owner_ids)
    if action.startswith("d") and action[1:].isdigit():
        return render_docs_page(task_id, store, secret, page=int(action[1:]), edit_message=True)
    if action.startswith("f") and action[1:].isdigit():
        return render_forms_page(task_id, store, secret, page=int(action[1:]), edit_message=True)
    if action == "fgen":
        return _generate_forms_for_task(task_id, store, secret)
    if action == "fall":
        return _approve_all_forms_for_task(task_id, store, secret)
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
        return _apply_form_review(form, action, store, secret)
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


def _handle_research_cb(
    user_id: str | int,
    entity_id: str,
    store: PersistentWebMemoryStore,
    secret: str,
) -> dict[str, Any]:
    tid = get_selected_task(user_id, store)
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
) -> dict[str, Any]:
    from src.agents.chat_memory_agent import run_chat_with_memory

    session_id = f"TG-{str(user_id).strip()}"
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
        return render_home_menu(user_id, store, secret, edit_message=False, is_admin=is_admin, owner_ids=owner_ids)

    full_prompt = prompt if entity_id == "deep" else (f"{ctx_prefix}\n\n{prompt}" if ctx_prefix else prompt)
    res = run_chat_with_memory(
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
    )
    html_reply = markdown_to_telegram_html(res["assistant_message"]["content"])
    artifacts = res.get("artifacts", [])
    return {
        "ok": True,
        "message": html_reply,
        "parse_mode": "HTML",
        "artifacts": artifacts,
        "buttons": build_chat_next_step_buttons(
            user_id,
            artifacts=artifacts,
            store=store,
            secret=secret,
            is_admin=is_admin,
            owner_ids=owner_ids,
        ),
    }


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
) -> dict[str, Any]:
    """Điều phối mọi nút bấm tương tác Telegram (`m`, `p`, `d`, `f`, `r`, `n`)."""
    st = store or get_web_memory_store()
    secret = gateway.config.hmac_secret
    if kind == "m":
        return _handle_menu_cb(gateway, user_id, entity_id, action, st, secret, is_admin=is_admin, owner_ids=owner_ids)
    if kind == "p":
        return _handle_project_cb(user_id, entity_id, action, st, secret, is_admin=is_admin, owner_ids=owner_ids)
    if kind == "d":
        return _handle_doc_dl_cb(entity_id, st, secret, owner_ids=owner_ids)
    if kind == "f":
        return _handle_form_cb(entity_id, action, st, secret, owner_ids=owner_ids)
    if kind == "r":
        if not is_admin:
            return {"ok": False, "error": "⛔ Chỉ Quản trị viên mới được giám sát và kích hoạt Nghiên cứu sâu / SK-18."}
        return _handle_research_cb(user_id, entity_id, st, secret)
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
            gateway, user_id, entity_id, st, secret, is_admin=is_admin, owner_ids=owner_ids, owner_id=owner_id
        )
    return {"ok": False, "error": f"Loại thao tác '{kind}' không được hỗ trợ."}
