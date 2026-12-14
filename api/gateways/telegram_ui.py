"""Interactive HTML Card UI & Callback Router cho Telegram Gateway (ISO Agent Platform)."""

from __future__ import annotations

from datetime import datetime
import html
import logging
import re
from typing import Any

from api.gateways.base_gateway import sign_callback_payload
from src.core.live_graph_bus import live_graph_bus
from src.core.state import OperationalFormDraft
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store

logger = logging.getLogger("iso_agent.telegram_ui")

_KV_TASK_PREFIX = "tg_selected_task:"
_KV_TOPIC_PREFIX = "tg_last_topic:"
_STATUS_LABELS = {
    "approved": "✅ Đã duyệt",
    "rejected": "❌ Từ chối",
    "pending_review": "⏳ Chờ duyệt",
}
_STATUS_ICONS = {
    "approved": "✅",
    "rejected": "❌",
    "pending_review": "⏳",
}


def escape_tg_html(text: Any) -> str:
    return html.escape(str(text or ""), quote=False)


def markdown_to_telegram_html(text: str) -> str:
    """Chuyển Markdown LLM sang HTML Telegram an toàn, bảo toàn code block và thẻ đóng mở."""
    src = normalize_tcvn6909(str(text or "")).strip()
    if not src:
        return ""

    blocks: list[str] = []

    def _stash_block(match: re.Match[str]) -> str:
        blocks.append(f"<pre><code>{escape_tg_html(match.group(1).strip())}</code></pre>")
        return f"@@TGBLK{len(blocks) - 1}@@"

    src = re.sub(r"```[a-zA-Z0-9_-]*\r?\n([\s\S]*?)```", _stash_block, src)
    inlines: list[str] = []

    def _stash_inline(match: re.Match[str]) -> str:
        inlines.append(f"<code>{escape_tg_html(match.group(1))}</code>")
        return f"@@TGINL{len(inlines) - 1}@@"

    src = re.sub(r"`([^`\n]+)`", _stash_inline, src)
    escaped = escape_tg_html(src)
    escaped = re.sub(r"(?m)^#{1,4}\s+(.+)$", r"<b>▪ \1</b>", escaped)
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)
    escaped = re.sub(r"(?m)^\s*[-*]\s+", "• ", escaped)

    for idx, val in enumerate(inlines):
        escaped = escaped.replace(f"@@TGINL{idx}@@", val)
    for idx, val in enumerate(blocks):
        escaped = escaped.replace(f"@@TGBLK{idx}@@", val)
    return escaped


def frame_box(title: str, lines: list[str], *, footer: str = "") -> str:
    """Đóng khung nội dung trực quan dạng thẻ ASCII kết hợp HTML Telegram."""
    body = [f"┃ {line}" if line else "┃" for line in lines]
    out = [f"┏━━━ <b>{escape_tg_html(title)}</b>", *body]
    if footer:
        out.append(f"┣━━━ <i>{escape_tg_html(footer)}</i>")
    out.append("┗━━━━━━━━━━━━━━━━━━━━")
    return "\n".join(out)


def format_vn_datetime(iso_str: str) -> str:
    raw = str(iso_str or "").strip()
    if not raw:
        return "—"
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        return dt.strftime("%d/%m/%Y %H:%M")
    except ValueError:
        return raw[:16].replace("T", " ")


def _short_time(iso_str: str) -> str:
    raw = str(iso_str or "").strip()
    try:
        return datetime.fromisoformat(raw.replace("Z", "+00:00")).strftime("%d/%m %H:%M")
    except ValueError:
        return raw[:10]


def _signed_btn(text: str, kind: str, entity_id: str, action: str, *, secret: str) -> dict[str, str] | None:
    if not (secret or "").strip():
        return None
    tok = sign_callback_payload(kind, entity_id, action, secret=secret)
    return {"text": text, "callback_data": tok}


def _clean_rows(rows: list[list[dict[str, str] | None]]) -> list[list[dict[str, str]]]:
    out: list[list[dict[str, str]]] = []
    for row in rows:
        cleaned = [btn for btn in row if isinstance(btn, dict)]
        if cleaned:
            out.append(cleaned)
    return out


def get_selected_task(user_id: str | int, store: PersistentWebMemoryStore | None = None) -> str:
    st = store or get_web_memory_store()
    return str(st.get_kv(f"{_KV_TASK_PREFIX}{str(user_id).strip()}", "") or "").strip()


def set_selected_task(user_id: str | int, task_id: str, store: PersistentWebMemoryStore | None = None) -> None:
    st = store or get_web_memory_store()
    st.set_kv(f"{_KV_TASK_PREFIX}{str(user_id).strip()}", str(task_id or "").strip())


def get_last_topic(user_id: str | int, store: PersistentWebMemoryStore | None = None) -> str:
    st = store or get_web_memory_store()
    return str(st.get_kv(f"{_KV_TOPIC_PREFIX}{str(user_id).strip()}", "") or "").strip()


def set_last_topic(user_id: str | int, topic: str, store: PersistentWebMemoryStore | None = None) -> None:
    clean = re.sub(r"\s+", " ", str(topic or "").strip())
    if not clean or clean.startswith("/"):
        return
    st = store or get_web_memory_store()
    st.set_kv(f"{_KV_TOPIC_PREFIX}{str(user_id).strip()}", clean[:300])


def _find_bundle(
    task_id: str,
    store: PersistentWebMemoryStore,
    *,
    owner_ids: set[str] | None = None,
) -> dict[str, Any] | None:
    if not task_id:
        return None
    for item in store.list_document_bundles(limit=200, owner_ids=owner_ids):
        if item["task_id"] == task_id:
            return item
    return None


def _short_company(name: str, max_len: int = 22) -> str:
    clean = re.sub(r"^(Công ty\s+(?:Cổ phần|TNHH|CP)\s*)", "", str(name or "").strip(), flags=re.IGNORECASE)
    clean = clean or str(name or "Doanh nghiệp").strip()
    return clean if len(clean) <= max_len else f"{clean[: max_len - 1]}…"


def build_selected_task_context_prefix(
    user_id: str | int,
    store: PersistentWebMemoryStore | None = None,
    *,
    owner_ids: set[str] | None = None,
) -> str:
    st = store or get_web_memory_store()
    tid = get_selected_task(user_id, st)
    if not tid:
        return ""
    bundle = _find_bundle(tid, st, owner_ids=owner_ids)
    if bundle is None:
        return ""
    sys_txt = ", ".join(bundle.get("systems") or ["ISO"])
    ts_txt = format_vn_datetime(bundle.get("built_at", ""))
    return (
        f"[Ngữ cảnh bộ hồ sơ đang chọn trên Telegram: `{tid}` | Công ty: {bundle.get('company_name') or 'N/A'} | "
        f"Hệ thống: {sys_txt} | Thời gian: {ts_txt} | {bundle.get('doc_count', 0)} tài liệu Word, {bundle.get('form_count', 0)} biểu mẫu HITL #3]"
    )


def render_home_menu(
    user_id: str | int,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    edit_message: bool = False,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
) -> dict[str, Any]:
    bundles = store.list_document_bundles(limit=20, owner_ids=owner_ids)
    selected_tid = get_selected_task(user_id, store)
    selected = _find_bundle(selected_tid, store, owner_ids=owner_ids) or (bundles[0] if bundles else None)
    if selected and selected["task_id"] != selected_tid:
        selected_tid = selected["task_id"]
        set_selected_task(user_id, selected_tid, store)
    elif not selected:
        selected_tid = ""

    scope_label = "Toàn hệ thống (Admin)" if is_admin else "Hồ sơ doanh nghiệp của bạn"
    lines = [
        "Chào bạn! ISO Agent Platform (v3.0 Hybrid) đã kết nối trực tiếp với máy của bạn.",
        f"Phạm vi ({scope_label}): <b>{len(bundles)} đợt hồ sơ</b>",
    ]
    if selected:
        sys_txt = ", ".join(selected.get("systems") or ["Chưa rõ chuẩn"])
        lines.extend([
            "",
            f"📌 <b>Đang chọn:</b> <code>{escape_tg_html(selected['task_id'])}</code>",
            f"🏢 <b>Công ty:</b> {escape_tg_html(selected.get('company_name') or 'Chưa đặt tên')}",
            f"📅 <b>Thời gian:</b> {escape_tg_html(format_vn_datetime(selected.get('built_at', '')))}",
            f"🏷️ <b>Hệ thống:</b> {escape_tg_html(sys_txt)}",
            f"📄 <b>Tài liệu:</b> {selected.get('doc_count', 0)} file (QA đạt {selected.get('qa_passed_count', 0)})  •  📋 <b>Biểu mẫu:</b> {selected.get('form_count', 0)}",
        ])
    else:
        lines.append("Chưa có bộ hồ sơ ISO nào thuộc tài khoản của bạn. Hãy hỏi đáp hoặc lập kế hoạch mới!")

    hint = "• Gõ câu hỏi bất kỳ hoặc gửi Voice/tệp <code>/import</code>." if is_admin else "• Gõ câu hỏi kiến thức ISO hoặc mô tả doanh nghiệp để lập hồ sơ & xuất Word."
    lines.extend(["", hint, "• Bấm các ô bên dưới để duyệt hồ sơ, xuất Word/ZIP hoặc biểu mẫu HITL #3."])

    msg = frame_box("ISO AGENT PLATFORM — TRẠM ĐIỀU HÀNH TELEGRAM", lines, footer="Chọn chức năng bên dưới")
    form_target = selected_tid if selected_tid else "none"
    rows: list[list[dict[str, str] | None]] = [
        [_signed_btn(f"📚 Kho Hồ sơ ({len(bundles)})", "m", "blds", "p0", secret=secret), _signed_btn("📋 Biểu mẫu HITL #3", "m", form_target, "frm", secret=secret)],
        [_signed_btn("📝 Xây dựng Hồ sơ", "m", "newd", "go", secret=secret)],
    ]
    if is_admin:
        rows[1].append(_signed_btn("🔬 Giám sát Nghiên cứu", "m", "rsrc", "go", secret=secret))
        rows.append([_signed_btn("📥 Duyệt Tự học (Staging)", "m", "dgst", "go", secret=secret), _signed_btn("📊 7 Kho Tri thức RAG", "m", "stat", "go", secret=secret)])
    return {
        "ok": True,
        "allowed": True,
        "session_id": f"TG-{str(user_id).strip()}",
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": _clean_rows(rows),
        "edit_message": edit_message,
    }


def render_stats_view(
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    edit_message: bool = False,
) -> dict[str, Any]:
    from src.knowledge.rag_pipeline import get_rag_pipeline

    rag = get_rag_pipeline()
    rows = rag.db.fetchall("SELECT bucket, COUNT(*), COUNT(DISTINCT source_file) FROM rag_chunks GROUP BY bucket")
    by_b = {str(r[0]): (int(r[1]), int(r[2])) for r in rows}
    total_c = sum(v[0] for v in by_b.values())
    total_f = sum(v[1] for v in by_b.values())
    lines = [f"Thống kê 7 Kho Tri Thức RAG (<b>{total_c}</b> chunks | <b>{total_f}</b> tài liệu):"]
    for bid in rag.list_buckets():
        ch, fi = by_b.get(bid, (0, 0))
        tag = " <i>[mỏng]</i>" if ch < 10 else ""
        lines.append(f"• <code>{escape_tg_html(bid)}</code>: <b>{ch}</b> chunks ({fi} file){tag}")

    msg = frame_box("7 KHO TRI THỨC RAG (FTS5 + VECTOR)", lines, footer="Có thể gửi file kèm /import <bucket_id> để nạp")
    buttons = _clean_rows(
        [
            [
                _signed_btn("📚 Kho Hồ sơ & Dự án", "m", "blds", "p0", secret=secret),
                _signed_btn("🔬 Giám sát Nghiên cứu", "m", "rsrc", "go", secret=secret),
            ],
            [
                _signed_btn("📝 Tạo tài liệu từ RAG", "m", "newd", "go", secret=secret),
                _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
            ],
        ]
    )
    return {
        "ok": True,
        "allowed": True,
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": buttons,
        "edit_message": edit_message,
    }


def render_bundles_list(
    user_id: str | int,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    page: int = 0,
    edit_message: bool = False,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
) -> dict[str, Any]:
    bundles = store.list_document_bundles(limit=30, owner_ids=owner_ids)
    per_page = 5
    total_pages = max(1, (len(bundles) + per_page - 1) // per_page)
    cur_page = max(0, min(int(page), total_pages - 1))
    selected_tid = get_selected_task(user_id, store)

    if not bundles:
        msg = frame_box(
            "KHO HỒ SƠ & DỰ ÁN",
            ["Chưa có bộ hồ sơ nào được xây dựng.", "Bạn có thể tạo mới bằng nút bên dưới hoặc trên Web Tab 2."],
        )
        return {
            "ok": True,
            "allowed": True,
            "reply": msg,
            "message": msg,
            "parse_mode": "HTML",
            "buttons": [[_signed_btn("📝 Tạo tài liệu mới", "m", "newd", "go", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]],
            "edit_message": edit_message,
        }

    start = cur_page * per_page
    slice_items = bundles[start : start + per_page]
    lines: list[str] = []
    buttons: list[list[dict[str, str]]] = []
    for idx, item in enumerate(slice_items, start=start + 1):
        tid = item["task_id"]
        cname = item.get("company_name") or "Doanh nghiệp chưa đặt tên"
        ts = format_vn_datetime(item.get("built_at", ""))
        sys_txt = ", ".join(item.get("systems") or ["ISO"])
        mark = " ✅ <i>(đang chọn)</i>" if tid == selected_tid else ""
        lines.extend(
            [
                f"<b>{idx}. {escape_tg_html(cname)}</b>{mark}",
                f"   🆔 <code>{escape_tg_html(tid)}</code> • 📅 {escape_tg_html(ts)}",
                f"   🏷️ {escape_tg_html(sys_txt)} • 📄 {item.get('doc_count', 0)} file • 📋 {item.get('form_count', 0)} form",
            ]
        )
        btn_label = f"🏢 #{idx} {_short_company(cname, 18)} · {_short_time(item.get('built_at', ''))} ({item.get('doc_count', 0)}📄)"
        buttons.append([_signed_btn(btn_label, "p", tid, "sel", secret=secret)])

    nav_row: list[dict[str, str]] = []
    if cur_page > 0:
        nav_row.append(_signed_btn("◀️ Trước", "m", "blds", f"p{cur_page - 1}", secret=secret))
    if cur_page + 1 < total_pages:
        nav_row.append(_signed_btn("Sau ▶️", "m", "blds", f"p{cur_page + 1}", secret=secret))
    nav_row.append(_signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret))
    buttons.append(nav_row)

    msg = frame_box(
        f"KHO HỒ SƠ & ĐỢT XÂY DỰNG (Trang {cur_page + 1}/{total_pages})",
        lines,
        footer="Mỗi đợt xây dựng tách riêng theo Công ty · Thời gian · Hệ thống",
    )
    return {
        "ok": True,
        "allowed": True,
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": buttons,
        "edit_message": edit_message,
    }


def render_bundle_detail(
    user_id: str | int,
    task_id: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    edit_message: bool = True,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
) -> dict[str, Any]:
    bundle = _find_bundle(task_id, store, owner_ids=owner_ids)
    if bundle is None:
        return render_bundles_list(user_id, store, secret, edit_message=edit_message, is_admin=is_admin, owner_ids=owner_ids)

    set_selected_task(user_id, task_id, store)
    sys_txt = ", ".join(bundle.get("systems") or ["ISO"])
    lines = [
        f"🏢 <b>Công ty:</b> {escape_tg_html(bundle.get('company_name') or 'N/A')}",
        f"🧾 <b>Mã số thuế:</b> <code>{escape_tg_html(bundle.get('tax_code') or '—')}</code>",
        f"🆔 <b>Mã đợt:</b> <code>{escape_tg_html(task_id)}</code>",
        f"📅 <b>Thời gian xây:</b> {escape_tg_html(format_vn_datetime(bundle.get('built_at', '')))}",
        f"🏷️ <b>Hệ thống:</b> {escape_tg_html(sys_txt)}",
        f"📄 <b>Tài liệu Word:</b> <b>{bundle.get('doc_count', 0)}</b> file (QA đạt: {bundle.get('qa_passed_count', 0)})",
        (
            f"📋 <b>Biểu mẫu HITL #3:</b> <b>{bundle.get('form_count', 0)}</b> "
            f"(✅ Đã duyệt: {bundle.get('form_approved_count', 0)} | ⏳ Chờ duyệt: {bundle.get('form_pending_count', 0)})"
        ),
    ]
    msg = frame_box(f"CHI TIẾT BỘ HỒ SƠ • {task_id}", lines, footer="Đã chọn bộ này làm ngữ cảnh cho chat & xuất file")
    buttons = [
        [
            _signed_btn(f"📄 Tải từng file ({bundle.get('doc_count', 0)})", "p", task_id, "d0", secret=secret),
            _signed_btn("📦 Xuất trọn bộ (.zip)", "p", task_id, "zip", secret=secret),
        ],
        [
            _signed_btn(f"📋 Biểu mẫu HITL #3 ({bundle.get('form_count', 0)})", "p", task_id, "f0", secret=secret),
            _signed_btn("✨ Đề xuất biểu mẫu mới", "p", task_id, "fgen", secret=secret),
        ],
        [
            _signed_btn("💬 Hỏi AI về bộ này", "p", task_id, "ask", secret=secret),
            _signed_btn("📚 Đổi đợt khác", "m", "blds", "p0", secret=secret),
        ],
        [_signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
    ]
    return {
        "ok": True,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": buttons,
        "edit_message": edit_message,
    }


def render_docs_page(
    task_id: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    page: int = 0,
    edit_message: bool = True,
) -> dict[str, Any]:
    docs = store.list_generated_docs(task_id)
    if not docs:
        msg = frame_box(f"TÀI LIỆU WORD • {task_id}", ["Chưa có tệp .docx nào được lưu trong đợt này."])
        return {
            "ok": True,
            "message": msg,
            "parse_mode": "HTML",
            "buttons": [[_signed_btn("◀️ Chi tiết đợt", "p", task_id, "sel", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]],
            "edit_message": edit_message,
        }

    per_page = 6
    total_pages = max(1, (len(docs) + per_page - 1) // per_page)
    cur_page = max(0, min(int(page), total_pages - 1))
    start = cur_page * per_page
    slice_docs = docs[start : start + per_page]

    lines: list[str] = []
    buttons: list[list[dict[str, str]]] = []
    cur_row: list[dict[str, str]] = []
    for offset, doc in enumerate(slice_docs):
        g_idx = start + offset
        icon = "✅" if doc.get("qa_passed") else "⚠️"
        fname = str(doc.get("file_name") or f"{doc.get('doc_code')}.docx")
        sub = str(doc.get("subfolder") or "").strip()
        sub_tag = f" <i>[{escape_tg_html(sub.split('/')[-1])}]</i>" if sub else ""
        lines.append(f"{g_idx + 1}. {icon} <b>{escape_tg_html(fname)}</b>{sub_tag}")
        short_lbl = f"📄 {g_idx + 1}. {str(doc.get('doc_code') or fname)[:14]}"
        cur_row.append(_signed_btn(short_lbl, "d", f"{task_id}|{g_idx}", "dl", secret=secret))
        if len(cur_row) == 2:
            buttons.append(cur_row)
            cur_row = []
    if cur_row:
        buttons.append(cur_row)

    nav: list[dict[str, str]] = []
    if cur_page > 0:
        nav.append(_signed_btn("◀️ Trước", "p", task_id, f"d{cur_page - 1}", secret=secret))
    if cur_page + 1 < total_pages:
        nav.append(_signed_btn("Sau ▶️", "p", task_id, f"d{cur_page + 1}", secret=secret))
    nav.append(_signed_btn("📦 Xuất cả .zip", "p", task_id, "zip", secret=secret))
    buttons.append(nav)
    buttons.append([_signed_btn("◀️ Chi tiết đợt", "p", task_id, "sel", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)])

    msg = frame_box(
        f"DANH SÁCH TÀI LIỆU WORD ({task_id} • {cur_page + 1}/{total_pages})",
        lines,
        footer="Bấm nút số tương ứng để nhận ngay file .docx",
    )
    return {
        "ok": True,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": buttons,
        "edit_message": edit_message,
    }


def render_forms_page(
    task_id: str,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    page: int = 0,
    edit_message: bool = True,
) -> dict[str, Any]:
    forms = store.list_operational_forms(task_id)
    if not forms:
        msg = frame_box(
            f"BIỂU MẪU HITL #3 • {task_id}",
            [
                "Đợt hồ sơ này chưa trích xuất danh mục biểu mẫu vận hành.",
                "Bấm <b>✨ Đề xuất biểu mẫu mới</b> để AI quét các tài liệu QA đạt và lập khung biểu mẫu.",
            ],
        )
        return {
            "ok": True,
            "allowed": True,
            "reply": msg,
            "message": msg,
            "parse_mode": "HTML",
            "buttons": [
                [_signed_btn("✨ Đề xuất biểu mẫu mới", "p", task_id, "fgen", secret=secret)],
                [_signed_btn("◀️ Chi tiết đợt", "p", task_id, "sel", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
            ],
            "edit_message": edit_message,
        }

    per_page = 6
    total_pages = max(1, (len(forms) + per_page - 1) // per_page)
    cur_page = max(0, min(int(page), total_pages - 1))
    start = cur_page * per_page
    slice_forms = forms[start : start + per_page]

    lines: list[str] = []
    buttons: list[list[dict[str, str]]] = []
    cur_row: list[dict[str, str]] = []
    for offset, form in enumerate(slice_forms, start=start + 1):
        ic = _STATUS_ICONS.get(form.status, "⏳")
        lines.append(
            f"{offset}. {ic} <b>{escape_tg_html(form.form_code)}</b> — {escape_tg_html(form.form_title[:48])} "
            f"<i>({len(form.fields)} trường)</i>"
        )
        cur_row.append(_signed_btn(f"📋 {offset}. {form.form_code[:12]} {ic}", "f", form.form_id, "vw", secret=secret))
        if len(cur_row) == 2:
            buttons.append(cur_row)
            cur_row = []
    if cur_row:
        buttons.append(cur_row)

    nav: list[dict[str, str]] = []
    if cur_page > 0:
        nav.append(_signed_btn("◀️ Trước", "p", task_id, f"f{cur_page - 1}", secret=secret))
    if cur_page + 1 < total_pages:
        nav.append(_signed_btn("Sau ▶️", "p", task_id, f"f{cur_page + 1}", secret=secret))
    nav.append(_signed_btn("✨ Làm mới HITL #3", "p", task_id, "fgen", secret=secret))
    buttons.append(nav)
    pending_n = sum(1 for f in forms if f.status == "pending_review")
    if pending_n > 0:
        buttons.append([_signed_btn(f"✅ Duyệt tất cả ({pending_n} biểu mẫu)", "p", task_id, "fall", secret=secret)])
    buttons.append([_signed_btn("📦 Tải .zip (gồm BM duyệt)", "p", task_id, "zip", secret=secret), _signed_btn("◀️ Chi tiết đợt", "p", task_id, "sel", secret=secret)])

    approved_n = sum(1 for f in forms if f.status == "approved")
    msg = frame_box(
        f"BIỂU MẪU VẬN HÀNH HITL #3 ({task_id} • {cur_page + 1}/{total_pages})",
        lines,
        footer=f"Tổng {len(forms)} biểu mẫu • Đã duyệt: {approved_n} (sẵn sàng tải DOCX/XLSX)",
    )
    return {
        "ok": True,
        "allowed": True,
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": buttons,
        "edit_message": edit_message,
    }


def render_form_detail(
    form: OperationalFormDraft,
    secret: str,
    *,
    edit_message: bool = True,
) -> dict[str, Any]:
    lines = [
        f"🏷️ <b>Mã biểu mẫu:</b> <code>{escape_tg_html(form.form_code)}</code>",
        f"📝 <b>Tên:</b> {escape_tg_html(form.form_title)}",
        f"🏢 <b>Công ty:</b> {escape_tg_html(form.company_name or 'N/A')}",
        f"📎 <b>Tài liệu nguồn:</b> <code>{escape_tg_html(form.source_doc_code)}</code>",
        f"🏛️ <b>Bộ phận lưu:</b> {escape_tg_html(form.responsible_department or 'Chưa ghi rõ')}",
        f"⏳ <b>Thời hạn lưu:</b> {escape_tg_html(form.retention_period or 'Chưa ghi rõ')}",
        f"🚦 <b>Trạng thái:</b> {_STATUS_LABELS.get(form.status, form.status)}",
        "",
        f"<b>Các trường dữ liệu ({len(form.fields)}):</b>",
    ]
    for idx, fld in enumerate(form.fields[:12], start=1):
        req = " *" if fld.required else ""
        lines.append(f"  {idx}. {escape_tg_html(fld.field_name)} <i>[{escape_tg_html(fld.field_type)}{req}]</i>")
    if len(form.fields) > 12:
        lines.append(f"  <i>... và {len(form.fields) - 12} trường nữa</i>")

    buttons: list[list[dict[str, str]]] = []
    if form.status == "pending_review":
        buttons.append(
            [
                _signed_btn("✅ Duyệt & Xuất DOCX/XLSX", "f", form.form_id, "ok", secret=secret),
                _signed_btn("❌ Từ chối", "f", form.form_id, "no", secret=secret),
            ]
        )
    elif form.status == "approved":
        buttons.append(
            [
                _signed_btn("📄 Tải Word (.docx)", "f", form.form_id, "dx", secret=secret),
                _signed_btn("📊 Tải Excel (.xlsx)", "f", form.form_id, "xl", secret=secret),
            ]
        )
    buttons.append(
        [
            _signed_btn("◀️ Danh sách biểu mẫu", "p", form.task_id, "f0", secret=secret),
            _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
        ]
    )

    msg = frame_box(f"KHUNG BIỂU MẪU HITL #3 • {form.form_code}", lines, footer=f"ID: {form.form_id}")
    return {
        "ok": True,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": buttons,
        "edit_message": edit_message,
    }


def _query_monitor_metrics(store: PersistentWebMemoryStore) -> dict[str, Any]:
    metrics: dict[str, Any] = {
        "q_pending": 0,
        "q_done": 0,
        "q_failed": 0,
        "web_pending": 0,
        "web_approved": 0,
        "staging_pending": 0,
        "rag_chunks": 0,
        "rag_model": "N/A",
        "gov_score": "—",
        "gov_status": "Chưa chạy",
        "gov_time": "—",
    }
    try:
        for st_val, cnt in store.db.fetchall("SELECT status, COUNT(*) FROM research_question_queue GROUP BY status"):
            key = str(st_val or "").lower()
            if key in ("pending", "queued", "retry"):
                metrics["q_pending"] += int(cnt)
            elif key in ("completed", "done", "answered"):
                metrics["q_done"] += int(cnt)
            else:
                metrics["q_failed"] += int(cnt)
    except Exception as exc:
        logger.debug("Bỏ qua thống kê research_question_queue: %s", exc)
    try:
        for st_val, cnt in store.db.fetchall("SELECT status, COUNT(*) FROM web_source_approval_queue GROUP BY status"):
            key = str(st_val or "").lower()
            if key == "pending":
                metrics["web_pending"] += int(cnt)
            elif key == "approved":
                metrics["web_approved"] += int(cnt)
    except Exception as exc:
        logger.debug("Bỏ qua thống kê web_source_approval_queue: %s", exc)
    try:
        row_st = store.db.fetchone("SELECT COUNT(*) FROM knowledge_staging_buffer WHERE status = 'pending'")
        metrics["staging_pending"] = int(row_st[0]) if row_st else 0
    except Exception as exc:
        logger.debug("Bỏ qua thống kê staging: %s", exc)
    try:
        rag_rows = store.db.fetchall("SELECT embedding_model, COUNT(*) FROM rag_chunks GROUP BY embedding_model")
        metrics["rag_chunks"] = sum(int(r[1]) for r in rag_rows)
        metrics["rag_model"] = ", ".join(f"{r[0]} ({r[1]})" for r in rag_rows) or "0 chunks"
    except Exception as exc:
        logger.debug("Bỏ qua thống kê rag_chunks: %s", exc)
    try:
        gov_row = store.db.fetchone(
            "SELECT governance_score, status, created_at FROM learning_audit_reports ORDER BY created_at DESC LIMIT 1"
        )
        if gov_row:
            metrics["gov_score"] = f"{gov_row[0]}/100"
            metrics["gov_status"] = str(gov_row[1])
            metrics["gov_time"] = format_vn_datetime(str(gov_row[2]))
    except Exception as exc:
        logger.debug("Bỏ qua thống kê learning_audit_reports: %s", exc)
    return metrics


def render_research_monitor(
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    selected_task_id: str = "",
    status_banner: str = "",
    edit_message: bool = False,
) -> dict[str, Any]:
    m = _query_monitor_metrics(store)
    lines = []
    if status_banner:
        lines.extend([f"🔔 <b>{escape_tg_html(status_banner)}</b>", ""])
    lines.extend(
        [
            f"🧠 <b>Kho RAG:</b> <b>{m['rag_chunks']}</b> chunks <i>({escape_tg_html(m['rag_model'])})</i>",
            f"❓ <b>Câu hỏi Nghiên cứu:</b> ⏳ Chờ: {m['q_pending']} • ✅ Xong: {m['q_done']} • ⚠️ Khác: {m['q_failed']}",
            f"🌐 <b>Nguồn Web (Allowlist):</b> ✅ Đã duyệt: {m['web_approved']} • ⏳ Chờ: {m['web_pending']}",
            f"📥 <b>Hàng chờ Tự học (Staging):</b> <b>{m['staging_pending']}</b> mục chờ duyệt",
            f"🛡️ <b>Kiểm duyệt SK-18 gần nhất:</b> <b>{escape_tg_html(str(m['gov_score']))}</b> ({escape_tg_html(m['gov_status'])}) • {escape_tg_html(m['gov_time'])}",
        ]
    )
    if selected_task_id:
        snap = live_graph_bus.get_snapshot(selected_task_id)
        if snap:
            last_ev = snap[-1]
            lines.append(
                f"📡 <b>Live Topology ({escape_tg_html(selected_task_id)}):</b> "
                f"<code>{escape_tg_html(last_ev.get('node_id'))}</code> → <b>{escape_tg_html(last_ev.get('status'))}</b>"
            )

    msg = frame_box(
        "GIÁM SÁT NGHIÊN CỨU & TỰ HỌC LIÊN TỤC",
        lines,
        footer="Có thể kích hoạt 1 lượt nghiên cứu hoặc quét SK-18 ngay tại đây",
    )
    buttons = [
        [
            _signed_btn("🚀 Chạy 1 lượt Nghiên cứu", "r", "run", "go", secret=secret),
            _signed_btn("🛡️ Kiểm duyệt SK-18", "r", "gov", "go", secret=secret),
        ],
        [
            _signed_btn("📥 Duyệt Hàng chờ", "m", "dgst", "go", secret=secret),
            _signed_btn("🔄 Làm mới số liệu", "r", "mon", "go", secret=secret),
        ],
        [
            _signed_btn("📊 7 Kho RAG", "m", "stat", "go", secret=secret),
            _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
        ],
    ]
    return {
        "ok": True,
        "allowed": True,
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": buttons,
        "edit_message": edit_message,
    }


def render_new_doc_guide(
    user_id: str | int,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    edit_message: bool = True,
    owner_ids: set[str] | None = None,
) -> dict[str, Any]:
    tid = get_selected_task(user_id, store)
    if tid and _find_bundle(tid, store, owner_ids=owner_ids) is None:
        tid = ""
    lines = [
        "Bạn có <b>3 cách</b> tạo tài liệu & biểu mẫu trực tiếp ngay trên Telegram:",
        "",
        "1️⃣ <b>Tạo nhanh 1 file Word / Biểu đồ:</b> Nhắn trực tiếp yêu cầu, VD: <i>\"Soạn quy trình kiểm soát chất lượng ISO 9001:2026 và xuất file Word\"</i> hoặc <i>\"Điền mẫu Biên bản họp cho Công ty X\"</i>.",
        "2️⃣ <b>Lập kế hoạch trọn bộ hồ sơ (HITL #1):</b> Nhắn <i>\"Lập kế hoạch bộ hồ sơ ISO 9001 cho Công ty [Tên], MST [Mã], ngành [Lĩnh vực]\"</i> → bot trả nút <b>Duyệt chạy</b>.",
        "3️⃣ <b>Tạo Biểu mẫu vận hành (HITL #3):</b> Rút tự động từ các tài liệu QA đạt của đợt hồ sơ đang chọn.",
    ]
    row0 = [_signed_btn("🏢 Công ty mới (Wizard)", "w", "new", "go", secret=secret), _signed_btn("🔄 Công ty cũ (Xây thêm)", "w", "old", "p0", secret=secret)]
    row1 = [_signed_btn("📄 Xuất 1 Word nhanh", "n", "docx", "go", secret=secret), _signed_btn("🗂️ Xem mẫu Drive", "n", "tpl", "go", secret=secret)]
    rows = [row0, row1]
    if tid:
        rows.append([_signed_btn(f"✨ Tạo biểu mẫu ({tid})", "p", tid, "fgen", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)])
    else:
        rows.append([_signed_btn("📚 Chọn đợt hồ sơ", "m", "blds", "p0", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)])

    msg = frame_box("TRỢ LÝ TẠO TÀI LIỆU & BIỂU MẪU", lines, footer="Hoặc nhập tin nhắn mô tả yêu cầu của bạn ngay")
    return {"ok": True, "message": msg, "parse_mode": "HTML", "buttons": rows, "edit_message": edit_message}


def build_chat_next_step_buttons(
    user_id: str | int,
    *,
    artifacts: list[dict[str, Any]] | None = None,
    store: PersistentWebMemoryStore | None = None,
    secret: str,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
) -> list[list[dict[str, str]]]:
    """Đề xuất nút Next-Step ngữ cảnh ngay dưới câu trả lời chat."""
    st = store or get_web_memory_store()
    kinds = {str(a.get("kind") or "") for a in (artifacts or []) if isinstance(a, dict)}
    row1: list[dict[str, str]] = []
    if "docx" not in kinds and "chat_docx" not in kinds:
        row1.append(_signed_btn("📄 Xuất file Word (.docx)", "n", "docx", "go", secret=secret))
    if "chart_png" not in kinds:
        row1.append(_signed_btn("📊 Vẽ biểu đồ minh họa", "n", "chart", "go", secret=secret))
    if len(row1) < 2:
        row1.append(_signed_btn("🔍 Phân tích chuyên sâu", "n", "deep", "go", secret=secret))

    tid = get_selected_task(user_id, st)
    if tid and _find_bundle(tid, st, owner_ids=owner_ids) is None:
        tid = ""
    row2: list[dict[str, str]] = []
    if len(row1) >= 2 and all(b["text"] != "🔍 Phân tích chuyên sâu" for b in row1):
        row2.append(_signed_btn("🔍 Phân tích sâu", "n", "deep", "go", secret=secret))
    if tid:
        row2.append(_signed_btn(f"📋 Biểu mẫu ({tid})", "p", tid, "f0", secret=secret))
    else:
        row2.append(_signed_btn("📚 Chọn bộ hồ sơ", "m", "blds", "p0", secret=secret))
    home_lbl = "🔬 Nghiên cứu & Menu" if is_admin else "🏠 Menu chính"
    row2.append(_signed_btn(home_lbl, "m", "home", "go", secret=secret))
    return [r for r in _clean_rows([row1, row2[:3]])]
