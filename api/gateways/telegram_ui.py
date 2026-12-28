"""Interactive HTML Card UI & Callback Router cho Telegram Gateway (ISO Agent Platform)."""

from __future__ import annotations

from datetime import datetime
import hashlib
import html
import logging
import os
import re
from typing import Any
from urllib.parse import quote, urlparse

from api.gateways.base_gateway import sign_callback_payload
from src.core.live_graph_bus import live_graph_bus
from src.core.settings import get_settings
from src.core.state import OperationalFormDraft
from src.core.user_auth import UserPermissions
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store

logger = logging.getLogger("iso_agent.telegram_ui")

TG_MAX_TEXT_LEN = 4096
TG_MAX_CAPTION_LEN = 1024
TG_DOCX_OVERFLOW_THRESHOLD = 2500

_TG_HTML_TAGS = frozenset(
    {
        "b",
        "strong",
        "i",
        "em",
        "u",
        "ins",
        "s",
        "del",
        "code",
        "pre",
        "a",
        "blockquote",
        "tg-spoiler",
    }
)
_TAG_START_RE = re.compile(r"<(/?)([a-zA-Z][a-zA-Z0-9-]*)(\s[^>]*)?>", re.DOTALL)
_ENTITY_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);")
_A_HREF_ATTR_RE = re.compile(r'^\s+href\s*=\s*(?:"[^"]*"|\'[^\']*\'|[^\s>]+)\s*$', re.IGNORECASE | re.DOTALL)
_CODE_LANG_ATTR_RE = re.compile(r'^\s+class\s*=\s*(?:"language-[a-zA-Z0-9_+-]+"|\'language-[a-zA-Z0-9_+-]+\')\s*$', re.IGNORECASE)
_BLOCKQUOTE_ATTR_RE = re.compile(r"^\s+expandable\s*$", re.IGNORECASE)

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

_SALES_INTENT_KEYWORDS = (
    "báo giá",
    "bao gia",
    "quotation",
    "chiết khấu",
    "chiet khau",
    "mã hs",
    "ma hs",
    "crm",
    "sales",
    "tư vấn",
    "đkkd",
    "dkkd",
)


def escape_tg_html(text: Any) -> str:
    return html.escape(str(text or ""), quote=False)


def strip_tg_html_safe(text: Any) -> str:
    """Loại bỏ chỉ các thẻ HTML hợp lệ của Telegram và giải mã entity, bảo toàn biểu thức như `< 50 ms & >= 85`."""
    raw = str(text or "")
    if not raw:
        return ""
    tokens = _tokenize_tg_html(raw)
    plain = "".join(tok_raw for kind, tok_raw, _ in tokens if kind not in ("open_tag", "close_tag"))
    return html.unescape(plain)


def _esc_nfc(text: Any) -> str:
    return escape_tg_html(normalize_tcvn6909(str(text or "")))


def _tg_utf16_len(text: str) -> int:
    """Đếm độ dài theo UTF-16 code unit đúng chuẩn giới hạn 4096/1024 của Telegram Bot API."""
    if not text:
        return 0
    return len(text.encode("utf-16-le")) // 2


def _is_valid_tg_tag(is_close: bool, tag_name: str, attr_str: str) -> bool:
    if tag_name not in _TG_HTML_TAGS:
        return False
    if is_close:
        return not attr_str.strip()
    if not attr_str:
        return tag_name != "a"
    if tag_name == "a":
        return bool(_A_HREF_ATTR_RE.match(attr_str))
    if tag_name == "code":
        return bool(_CODE_LANG_ATTR_RE.match(attr_str))
    if tag_name == "blockquote":
        return bool(_BLOCKQUOTE_ATTR_RE.match(attr_str))
    return False


def _tokenize_tg_html(text: str) -> list[tuple[str, str, str]]:
    """Tách chuỗi HTML Telegram thành token nguyên tử `(kind, raw, tag_name)` để không cắt giữa thẻ/entity."""
    tokens: list[tuple[str, str, str]] = []
    n = len(text)
    pos = 0
    while pos < n:
        ch = text[pos]
        if ch == "<":
            tag_m = _TAG_START_RE.match(text, pos)
            if tag_m:
                is_close = bool(tag_m.group(1))
                tname = tag_m.group(2).lower()
                attr_str = tag_m.group(3) or ""
                if _is_valid_tg_tag(is_close, tname, attr_str):
                    kind = "close_tag" if is_close else "open_tag"
                    tokens.append((kind, tag_m.group(0), tname))
                    pos = tag_m.end()
                    continue
        elif ch == "&":
            ent_m = _ENTITY_RE.match(text, pos)
            if ent_m:
                tokens.append(("entity", ent_m.group(0), ""))
                pos = ent_m.end()
                continue
        tokens.append(("char", ch, ""))
        pos += 1
    return tokens


def _apply_tag_token(stack: list[tuple[str, str]], kind: str, raw: str, tag_name: str) -> str:
    """Cập nhật stack thẻ LIFO và trả về chuỗi HTML an toàn (tự chữa thẻ đóng lồng chéo/thừa)."""
    if kind == "open_tag":
        stack.append((tag_name, raw))
        return raw
    if kind == "close_tag":
        pos = next((i for i in range(len(stack) - 1, -1, -1) if stack[i][0] == tag_name), -1)
        if pos < 0:
            return ""
        if pos == len(stack) - 1:
            stack.pop()
            return raw
        intervening = stack[pos + 1 :]
        del stack[pos:]
        close_mid = "".join(f"</{t}>" for t, _ in reversed(intervening))
        reopen_mid = "".join(o for _, o in intervening)
        stack.extend(intervening)
        return f"{close_mid}</{tag_name}>{reopen_mid}"
    return raw


def _closing_suffix(stack: list[tuple[str, str]]) -> str:
    return "".join(f"</{tag_name}>" for tag_name, _ in reversed(stack))


def _reopen_prefix(stack: list[tuple[str, str]]) -> str:
    return "".join(full_open for _, full_open in stack)


def _find_preferred_cut(idx: int, last_safe: int, n_tok: int, best_para: int, best_line: int, best_space: int) -> int:
    if last_safe >= n_tok:
        return last_safe
    min_pref = idx + max(1, int((last_safe - idx) * 0.35))
    for cand in (best_para, best_line, best_space):
        if cand >= min_pref:
            return cand
    return last_safe


def _scan_chunk_window(
    tokens: list[tuple[str, str, str]],
    idx: int,
    stack: list[tuple[str, str]],
    budget: int,
    prefix_len: int,
) -> int:
    sim_stack = list(stack)
    consumed_len = 0
    best_para = best_line = best_space = -1
    last_safe = idx
    n_tok = len(tokens)
    j = idx
    while j < n_tok:
        kind, tok_raw, tname = tokens[j]
        cand_stack = list(sim_stack)
        emitted = _apply_tag_token(cand_stack, kind, tok_raw, tname)
        projected = prefix_len + consumed_len + _tg_utf16_len(emitted) + _tg_utf16_len(_closing_suffix(cand_stack))
        if projected > budget and j > idx:
            break
        sim_stack = cand_stack
        consumed_len += _tg_utf16_len(emitted)
        j += 1
        last_safe = j
        if kind == "char":
            if tok_raw == "\n":
                if j >= 2 and tokens[j - 2][1] == "\n":
                    best_para = j
                else:
                    best_line = j
            elif tok_raw in (" ", "\t"):
                best_space = j
    if last_safe <= idx:
        last_safe = idx + 1
    return _find_preferred_cut(idx, last_safe, n_tok, best_para, best_line, best_space)


def _emit_chunk_from_tokens(
    tokens: list[tuple[str, str, str]],
    idx: int,
    cut: int,
    stack: list[tuple[str, str]],
    limit: int,
) -> tuple[str, list[tuple[str, str]], int]:
    """Dựng 1 chunk HTML cân bằng tuyệt đối theo ranh giới token (không bao giờ cắt giữa thẻ/entity)."""
    prefix = _reopen_prefix(stack)
    emitted_tokens: list[tuple[str, str, list[tuple[str, str]], int]] = []
    cur_stack = list(stack)
    for k in range(idx, cut):
        kind, tok_raw, tname = tokens[k]
        emitted = _apply_tag_token(cur_stack, kind, tok_raw, tname)
        if emitted:
            emitted_tokens.append((kind, emitted, list(cur_stack), k + 1))

    # Tránh phát thẻ mở rỗng cuối chunk (VD: `<a href="..."></a>` hoặc `<b></b>`)
    while emitted_tokens and emitted_tokens[-1][0] == "open_tag":
        emitted_tokens.pop()

    while emitted_tokens:
        body = "".join(e for _, e, _, _ in emitted_tokens).rstrip()
        end_stack = emitted_tokens[-1][2]
        next_idx = emitted_tokens[-1][3]
        closing = _closing_suffix(end_stack)
        chunk = f"{prefix}{body}{closing}".strip()
        if _tg_utf16_len(chunk) <= limit:
            return chunk, end_stack, next_idx
        emitted_tokens.pop()
        while emitted_tokens and emitted_tokens[-1][0] == "open_tag":
            emitted_tokens.pop()

    return "", list(stack), idx


def _advance_after_cut(tokens: list[tuple[str, str, str]], cut: int, stack: list[tuple[str, str]]) -> int:
    inside_pre = any(t == "pre" for t, _ in stack)
    idx = cut
    n_tok = len(tokens)
    while idx < n_tok and tokens[idx][0] == "char":
        ch = tokens[idx][1]
        if ch in ("\r", "\n") or (not inside_pre and ch in (" ", "\t")):
            idx += 1
        else:
            break
    return idx


def _normalize_unclosed_html(tokens: list[tuple[str, str, str]]) -> str:
    stack: list[tuple[str, str]] = []
    parts: list[str] = []
    for kind, tok_raw, tname in tokens:
        emitted = _apply_tag_token(stack, kind, tok_raw, tname)
        if emitted:
            parts.append(emitted)
    return "".join(parts) + _closing_suffix(stack)


def split_telegram_html(text: str, max_len: int = 3900) -> list[str]:
    """Tách HTML Telegram dài theo ranh giới sạch, đóng thẻ LIFO cuối đoạn và mở lại FIFO đầu đoạn sau."""
    raw = str(text or "").strip()
    if not raw:
        return []
    budget = min(max(32, int(max_len)), TG_MAX_TEXT_LEN)
    tokens = _tokenize_tg_html(raw)
    if _tg_utf16_len(raw) <= budget:
        balanced = _normalize_unclosed_html(tokens)
        if _tg_utf16_len(balanced) <= budget:
            return [balanced]

    chunks: list[str] = []
    stack: list[tuple[str, str]] = []
    idx = 0
    n_tok = len(tokens)
    while idx < n_tok:
        prefix = _reopen_prefix(stack)
        if _tg_utf16_len(prefix) + _tg_utf16_len(_closing_suffix(stack)) + 16 >= budget:
            stack = []
            prefix = ""
        cut = _scan_chunk_window(tokens, idx, stack, budget, _tg_utf16_len(prefix))
        chunk, next_stack, next_idx = _emit_chunk_from_tokens(tokens, idx, cut, stack, budget)
        if not chunk:
            # Token đơn lẻ quá dài (VD <a href="..."> > budget) hoặc thẻ đóng mồ côi: bỏ qua an toàn, giữ stack ngoài
            kind, tok_raw, _ = tokens[idx]
            if kind in ("open_tag", "close_tag"):
                idx += 1
                continue
            avail = max(1, budget - _tg_utf16_len(prefix) - _tg_utf16_len(_closing_suffix(stack)))
            plain_part = tok_raw[:avail]
            chunk = f"{prefix}{plain_part}{_closing_suffix(stack)}".strip()
            next_stack = list(stack)
            next_idx = idx + 1
        stack = next_stack
        if chunk:
            chunks.append(chunk)
        idx = _advance_after_cut(tokens, max(next_idx, idx + 1), stack)
    return [c for c in chunks if c]


def truncate_tg_caption(text: str, max_len: int = TG_MAX_CAPTION_LEN) -> str:
    """Cắt ngắn caption HTML an toàn (<= max_len UTF-16 units), đóng đủ thẻ mở và thêm hậu tố `…`."""
    raw = str(text or "").strip()
    limit = max(1, int(max_len))
    if not raw:
        return ""
    if limit == 1:
        return "…"

    tokens = _tokenize_tg_html(raw)
    if _tg_utf16_len(raw) <= limit:
        balanced = _normalize_unclosed_html(tokens)
        if _tg_utf16_len(balanced) <= limit:
            return balanced

    stack: list[tuple[str, str]] = []
    emitted_steps: list[tuple[str, str, list[tuple[str, str]]]] = []
    consumed_len = 0
    last_space_idx = -1

    for kind, tok_raw, tname in tokens:
        cand_stack = list(stack)
        emitted = _apply_tag_token(cand_stack, kind, tok_raw, tname)
        close_len = _tg_utf16_len(_closing_suffix(cand_stack))
        emitted_len = _tg_utf16_len(emitted)
        if consumed_len + emitted_len + 1 + close_len > limit:
            break
        stack = cand_stack
        consumed_len += emitted_len
        emitted_steps.append((kind, emitted, list(stack)))
        if kind == "char" and tok_raw in (" ", "\n", "\t"):
            last_space_idx = len(emitted_steps)

    cut = last_space_idx if last_space_idx >= max(1, int(len(emitted_steps) * 0.5)) else len(emitted_steps)
    kept_steps = emitted_steps[:cut]
    while kept_steps:
        kept = "".join(em for _, em, _ in kept_steps).rstrip()
        closing = _closing_suffix(kept_steps[-1][2])
        out = f"{kept}…{closing}"
        if _tg_utf16_len(out) <= limit:
            return out
        kept_steps.pop()
    return "…"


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
    escaped = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", escaped)

    def _wrap_heading(match: re.Match[str]) -> str:
        inner = re.sub(r"</?b>", "", match.group(1))
        return f"<b>▪ {inner}</b>"

    escaped = re.sub(r"(?m)^#{1,4}\s+(.+)$", _wrap_heading, escaped)
    escaped = re.sub(r"(?m)^\s*[-*]\s+", "• ", escaped)

    for idx, val in enumerate(inlines):
        escaped = escaped.replace(f"@@TGINL{idx}@@", val)
    for idx, val in enumerate(blocks):
        escaped = escaped.replace(f"@@TGBLK{idx}@@", val)
    return escaped


def render_mobile_card(
    title: str,
    sections: list[str],
    *,
    subtitle: str = "",
    footer: str = "",
) -> str:
    """Dựng thẻ HTML gọn nhẹ cho màn hình di động (không tường ASCII, ngắt đoạn thoáng)."""
    parts = [f"<b>{_esc_nfc(title)}</b>"]
    if str(subtitle or "").strip():
        parts[0] = f"{parts[0]}\n<i>{_esc_nfc(subtitle)}</i>"
    clean_sections = [normalize_tcvn6909(str(sec)).strip() for sec in (sections or []) if str(sec or "").strip()]
    if clean_sections:
        parts.extend(clean_sections)
    if str(footer or "").strip():
        parts.append(f"<i>{_esc_nfc(footer)}</i>")
    return "\n\n".join(parts)


def frame_box(title: str, lines: list[str], *, footer: str = "") -> str:
    """Đóng khung thẻ mobile: giữ header `┏━━━` (back-compat) và bỏ viền `┃ ` để chữ dài tự ngắt dòng."""
    clean_title = _esc_nfc(title)
    body = [normalize_tcvn6909(str(line)) if str(line or "").strip() else "" for line in (lines or [])]
    out = [f"┏━━━ <b>{clean_title}</b>", "", *body]
    if str(footer or "").strip():
        out.extend(["", f"<i>{_esc_nfc(footer)}</i>"])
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


_WEBAPP_URL_ENV_KEYS = (
    "CLOUDFLARE_PUBLIC_URL",
    "PUBLIC_URL",
    "FIXED_PUBLIC_URL",
    "WEBAPP_BASE_URL",
)


def resolve_telegram_webapp_url(query_or_path: str = "") -> str:
    """Trả về URL HTTPS chuẩn `/tg-app/` cho Telegram Mini App (rỗng nếu chưa cấu hình HTTPS)."""
    raw_base = ""
    for key in _WEBAPP_URL_ENV_KEYS:
        val = str(os.environ.get(key, "") or "").strip()
        if val:
            raw_base = val
            break
    if not raw_base:
        try:
            settings = get_settings()
            for key in _WEBAPP_URL_ENV_KEYS:
                val = str(getattr(settings, key.lower(), "") or "").strip()
                if val:
                    raw_base = val
                    break
        except Exception as exc:
            logger.debug("Bỏ qua đọc settings cho WebApp URL: %s", exc)
    if not raw_base:
        return ""

    parsed = urlparse(raw_base)
    if parsed.scheme.lower() != "https" or not parsed.netloc:
        return ""

    clean_path = (parsed.path or "").rstrip("/")
    if clean_path.endswith("/tg-app"):
        app_path = f"{clean_path}/"
    else:
        app_path = f"{clean_path}/tg-app/"
    base_app_url = f"https://{parsed.netloc}{app_path}"

    suffix = str(query_or_path or "").strip()
    if not suffix:
        return base_app_url
    if suffix.startswith("?"):
        return f"{base_app_url}{suffix}"
    if "=" in suffix and not suffix.startswith("/"):
        return f"{base_app_url}?{suffix}"
    return f"{base_app_url}{suffix.lstrip('/')}"


def make_webapp_button(
    text: str,
    query_or_path: str = "",
    *,
    chat_id: str | int | None = None,
) -> dict[str, Any] | None:
    """Tạo nút inline `web_app` (chỉ khi có URL HTTPS hợp lệ và không phải group/supergroup `chat_id < 0`)."""
    if chat_id is not None and str(chat_id).strip().startswith("-"):
        return None
    url = resolve_telegram_webapp_url(query_or_path)
    if not url:
        return None
    return {"text": normalize_tcvn6909(str(text)), "web_app": {"url": url}}


def make_signed_button(
    text: str,
    kind: str,
    entity_id: str,
    action: str,
    *,
    secret: str,
) -> dict[str, str] | None:
    if not (secret or "").strip():
        return None
    try:
        tok = sign_callback_payload(kind, entity_id, action, secret=secret)
    except ValueError as exc:
        logger.debug("Bỏ qua nút callback vượt 64 bytes/không hợp lệ (%s:%s:%s): %s", kind, entity_id, action, exc)
        return None
    return {"text": normalize_tcvn6909(str(text)), "callback_data": tok}


def _signed_btn(text: str, kind: str, entity_id: str, action: str, *, secret: str) -> dict[str, str] | None:
    return make_signed_button(text, kind, entity_id, action, secret=secret)


def pack_thumb_rows(
    buttons: list[dict[str, Any] | None],
    *,
    max_per_row: int = 2,
) -> list[list[dict[str, Any]]]:
    """Xếp nút bấm thân thiện ngón tay cái (tối đa 2 nút mỗi hàng)."""
    cap = max(1, min(2, int(max_per_row)))
    cleaned = [btn for btn in (buttons or []) if isinstance(btn, dict)]
    return [cleaned[i : i + cap] for i in range(0, len(cleaned), cap)]


def build_pagination_row(
    kind: str,
    entity_id: str,
    *,
    page: int,
    total_pages: int,
    secret: str,
    page_prefix: str = "p",
) -> list[dict[str, str]]:
    """Tạo hàng điều hướng `[◀️ Trước, Sau ▶️]` tối đa 2 nút."""
    row: list[dict[str, str]] = []
    if page > 0:
        btn_prev = make_signed_button("◀️ Trước", kind, entity_id, f"{page_prefix}{page - 1}", secret=secret)
        if btn_prev:
            row.append(btn_prev)
    if page + 1 < total_pages:
        btn_next = make_signed_button("Sau ▶️", kind, entity_id, f"{page_prefix}{page + 1}", secret=secret)
        if btn_next:
            row.append(btn_next)
    return row


def _clean_rows(rows: list[list[dict[str, Any] | None]]) -> list[list[dict[str, Any]]]:
    out: list[list[dict[str, Any]]] = []
    for row in rows:
        cleaned = [btn for btn in row if isinstance(btn, dict)]
        if cleaned:
            for chunk in pack_thumb_rows(cleaned, max_per_row=2):
                out.append(chunk)
    return out


def _effective_permissions(is_admin: bool, permissions: UserPermissions | None) -> UserPermissions:
    if is_admin:
        return UserPermissions(
            can_use_chat=True,
            can_use_sales=True,
            can_export_sales_files=True,
            can_handoff_to_delivery=True,
            can_use_delivery=True,
            max_discount_pct=100.0,
            can_view_pricing_catalog=True,
            can_edit_pricing_catalog=True,
            can_view_all_users_data=True,
            can_manage_kb_and_users=True,
        )
    return permissions if isinstance(permissions, UserPermissions) else UserPermissions()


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


def _build_home_action_buttons(
    *,
    secret: str,
    is_admin: bool,
    perms: UserPermissions,
    bundles_count: int,
    form_target: str,
    eff_chat: str | int,
) -> list[list[dict[str, Any]]]:
    can_chat = is_admin or bool(perms.can_use_chat)
    can_delivery = is_admin or bool(perms.can_use_delivery)
    can_sales = is_admin or bool(perms.can_use_sales)
    can_pricing = is_admin or bool(perms.can_view_pricing_catalog)

    action_btns: list[dict[str, Any] | None] = []
    if can_chat:
        action_btns.extend(
            [
                make_signed_button("➕ Phiên mới", "c", "new", "go", secret=secret),
                make_signed_button("🗂 Đổi phiên", "c", "lst", "p0", secret=secret),
            ]
        )
    if can_delivery:
        action_btns.extend(
            [
                make_signed_button(f"📚 Kho Hồ sơ ({bundles_count})", "m", "blds", "p0", secret=secret),
                make_signed_button("📋 Biểu mẫu HITL #3", "m", form_target, "frm", secret=secret),
                make_signed_button("📝 Xây dựng Hồ sơ", "m", "newd", "go", secret=secret),
            ]
        )
    if can_sales:
        action_btns.extend(
            [
                make_signed_button("💼 Tư vấn & Sales", "q", "all", "menu", secret=secret),
                make_signed_button("📂 CRM Sales", "q", "all", "crm", secret=secret),
            ]
        )
        if can_pricing:
            action_btns.append(make_signed_button("💰 Bảng giá ISO", "q", "all", "cat", secret=secret))
    if is_admin:
        action_btns.extend(
            [
                make_signed_button("🔬 Giám sát Nghiên cứu", "m", "rsrc", "go", secret=secret),
                make_signed_button("📥 Duyệt Tự học (Staging)", "m", "dgst", "go", secret=secret),
                make_signed_button("📊 7 Kho Tri thức RAG", "m", "stat", "go", secret=secret),
                make_signed_button("🩺 Sức khỏe SK-17", "r", "sk17", "go", secret=secret),
            ]
        )
    action_btns.append(make_webapp_button("📱 Mở Mini App", "", chat_id=eff_chat))
    if is_admin:
        action_btns.append(make_webapp_button("🔐 Quản trị RBAC", "?view=admin", chat_id=eff_chat))
    return pack_thumb_rows(action_btns, max_per_row=2)


def _build_home_bundle_section(
    user_id: str | int,
    store: PersistentWebMemoryStore,
    *,
    is_admin: bool,
    can_delivery: bool,
    owner_ids: set[str] | None,
) -> tuple[list[str], int, str]:
    scope_label = "Toàn hệ thống (Admin)" if is_admin else "Hồ sơ doanh nghiệp của bạn"
    if not can_delivery:
        return [f"Phạm vi ({scope_label}): <b>Tư vấn Sales &amp; Hỏi đáp ISO</b>"], 0, "none"

    bundles = store.list_document_bundles(limit=20, owner_ids=owner_ids)
    selected_tid = get_selected_task(user_id, store)
    selected = _find_bundle(selected_tid, store, owner_ids=owner_ids) or (bundles[0] if bundles else None)
    if selected and selected["task_id"] != selected_tid:
        selected_tid = selected["task_id"]
        set_selected_task(user_id, selected_tid, store)
    elif not selected:
        selected_tid = ""

    lines = [f"Phạm vi ({scope_label}): <b>{len(bundles)} đợt hồ sơ</b>"]
    if selected:
        sys_txt = ", ".join(selected.get("systems") or ["Chưa rõ chuẩn"])
        lines.extend(
            [
                "",
                f"📌 <b>Đang chọn:</b> <code>{_esc_nfc(selected['task_id'])}</code>",
                f"🏢 <b>Công ty:</b> {_esc_nfc(selected.get('company_name') or 'Chưa đặt tên')}",
                f"📅 <b>Thời gian:</b> {_esc_nfc(format_vn_datetime(selected.get('built_at', '')))}",
                f"🏷️ <b>Hệ thống:</b> {_esc_nfc(sys_txt)}",
                f"📄 <b>Tài liệu:</b> {selected.get('doc_count', 0)} file (QA đạt {selected.get('qa_passed_count', 0)})  •  📋 <b>Biểu mẫu:</b> {selected.get('form_count', 0)}",
            ]
        )
    else:
        lines.append("Chưa có bộ hồ sơ ISO nào thuộc tài khoản của bạn. Hãy hỏi đáp hoặc lập kế hoạch mới!")
    return lines, len(bundles), (selected_tid or "none")


def render_home_menu(
    user_id: str | int,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    edit_message: bool = False,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
    permissions: UserPermissions | None = None,
    chat_id: str | int | None = None,
    active_session_id: str = "",
    active_session_title: str = "",
) -> dict[str, Any]:
    perms = _effective_permissions(is_admin, permissions)
    can_delivery = is_admin or bool(perms.can_use_delivery)
    eff_chat = chat_id if chat_id is not None else user_id

    clean_sid = str(active_session_id or "").strip()
    clean_stitle = str(active_session_title or "").strip()
    lines = ["ISO Agent Platform (v3.0 Hybrid) đã sẵn sàng trên Telegram."]
    if clean_sid or clean_stitle:
        title_disp = _esc_nfc(clean_stitle or "Phiên tư vấn ISO")
        sid_disp = f" (<code>{_esc_nfc(clean_sid)}</code>)" if clean_sid else ""
        lines.append(f"💬 <b>Phiên chat:</b> {title_disp}{sid_disp}")

    scope_lines, bundles_count, form_target = _build_home_bundle_section(
        user_id,
        store,
        is_admin=is_admin,
        can_delivery=can_delivery,
        owner_ids=owner_ids,
    )
    lines.extend(scope_lines)

    hint = (
        "• Gõ câu hỏi bất kỳ, gửi ảnh ĐKKD/tệp hoặc dùng <code>/import</code>."
        if is_admin
        else "• Gõ câu hỏi ISO hoặc dùng các nút chức năng bên dưới."
    )
    lines.extend(["", hint])

    msg = frame_box("ISO AGENT PLATFORM — TRẠM ĐIỀU HÀNH TELEGRAM", lines, footer="Chọn chức năng bên dưới")
    buttons = _build_home_action_buttons(
        secret=secret,
        is_admin=is_admin,
        perms=perms,
        bundles_count=bundles_count,
        form_target=form_target,
        eff_chat=eff_chat,
    )

    return {
        "ok": True,
        "allowed": True,
        "session_id": clean_sid or f"TG-{str(user_id).strip()}",
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": buttons,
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
        lines.append(f"• <code>{_esc_nfc(bid)}</code>: <b>{ch}</b> chunks ({fi} file){tag}")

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
            "buttons": _clean_rows([[_signed_btn("📝 Tạo tài liệu mới", "m", "newd", "go", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]]),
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
                f"<b>{idx}. {_esc_nfc(cname)}</b>{mark}",
                f"🆔 <code>{_esc_nfc(tid)}</code> • 📅 {_esc_nfc(ts)}",
                f"🏷️ {_esc_nfc(sys_txt)} • 📄 {item.get('doc_count', 0)} file • 📋 {item.get('form_count', 0)} form",
            ]
        )
        btn_label = f"🏢 #{idx} {_short_company(cname, 18)} · {_short_time(item.get('built_at', ''))} ({item.get('doc_count', 0)}📄)"
        btn = make_signed_button(btn_label, "p", tid, "sel", secret=secret)
        if btn:
            buttons.append([btn])

    nav_row = build_pagination_row("m", "blds", page=cur_page, total_pages=total_pages, secret=secret, page_prefix="p")
    if nav_row:
        buttons.append(nav_row)
    footer_row = _clean_rows([[_signed_btn("📝 Tạo tài liệu mới", "m", "newd", "go", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]])
    buttons.extend(footer_row)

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
    chat_id: str | int | None = None,
) -> dict[str, Any]:
    bundle = _find_bundle(task_id, store, owner_ids=owner_ids)
    if bundle is None:
        return render_bundles_list(user_id, store, secret, edit_message=edit_message, is_admin=is_admin, owner_ids=owner_ids)

    set_selected_task(user_id, task_id, store)
    eff_chat = chat_id if chat_id is not None else user_id
    sys_txt = ", ".join(bundle.get("systems") or ["ISO"])
    lines = [
        f"🏢 <b>Công ty:</b> {_esc_nfc(bundle.get('company_name') or 'N/A')}",
        f"🧾 <b>Mã số thuế:</b> <code>{_esc_nfc(bundle.get('tax_code') or '—')}</code>",
        f"🆔 <b>Mã đợt:</b> <code>{_esc_nfc(task_id)}</code>",
        f"📅 <b>Thời gian xây:</b> {_esc_nfc(format_vn_datetime(bundle.get('built_at', '')))}",
        f"🏷️ <b>Hệ thống:</b> {_esc_nfc(sys_txt)}",
        f"📄 <b>Tài liệu Word:</b> <b>{bundle.get('doc_count', 0)}</b> file (QA đạt: {bundle.get('qa_passed_count', 0)})",
        (
            f"📋 <b>Biểu mẫu HITL #3:</b> <b>{bundle.get('form_count', 0)}</b> "
            f"(✅ Đã duyệt: {bundle.get('form_approved_count', 0)} | ⏳ Chờ duyệt: {bundle.get('form_pending_count', 0)})"
        ),
    ]
    msg = frame_box(f"CHI TIẾT BỘ HỒ SƠ • {task_id}", lines, footer="Đã chọn bộ này làm ngữ cảnh cho chat & xuất file")
    q_tid = quote(str(task_id), safe="")
    buttons = _clean_rows(
        [
            [
                _signed_btn(f"📄 Tải từng file ({bundle.get('doc_count', 0)})", "p", task_id, "d0", secret=secret),
                _signed_btn("📦 Xuất trọn bộ (.zip)", "p", task_id, "zip", secret=secret),
            ],
            [
                _signed_btn(f"📋 Biểu mẫu HITL #3 ({bundle.get('form_count', 0)})", "p", task_id, "f0", secret=secret),
                _signed_btn("✨ Đề xuất biểu mẫu mới", "p", task_id, "fgen", secret=secret),
            ],
            [
                make_webapp_button("📄 Duyệt 76 TL (Mini App)", f"?view=hitl2&task_id={q_tid}", chat_id=eff_chat),
                make_webapp_button("📋 Duyệt 50 BM (Mini App)", f"?view=hitl3&task_id={q_tid}", chat_id=eff_chat),
            ],
            [
                _signed_btn("💬 Hỏi AI về bộ này", "p", task_id, "ask", secret=secret),
                _signed_btn("📚 Đổi đợt khác", "m", "blds", "p0", secret=secret),
            ],
            [_signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
        ]
    )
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
    chat_id: str | int | None = None,
) -> dict[str, Any]:
    docs = store.list_generated_docs(task_id)
    q_tid = quote(str(task_id), safe="")
    if not docs:
        msg = frame_box(f"TÀI LIỆU WORD • {task_id}", ["Chưa có tệp .docx nào được lưu trong đợt này."])
        return {
            "ok": True,
            "message": msg,
            "parse_mode": "HTML",
            "buttons": _clean_rows(
                [
                    [make_webapp_button("📄 Duyệt 76 TL (Mini App)", f"?view=hitl2&task_id={q_tid}", chat_id=chat_id)],
                    [_signed_btn("◀️ Chi tiết đợt", "p", task_id, "sel", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
                ]
            ),
            "edit_message": edit_message,
        }

    per_page = 6
    total_pages = max(1, (len(docs) + per_page - 1) // per_page)
    cur_page = max(0, min(int(page), total_pages - 1))
    start = cur_page * per_page
    slice_docs = docs[start : start + per_page]

    lines: list[str] = []
    doc_btns: list[dict[str, Any] | None] = []
    for offset, doc in enumerate(slice_docs):
        g_idx = start + offset
        icon = "✅" if doc.get("qa_passed") else "⚠️"
        fname = str(doc.get("file_name") or f"{doc.get('doc_code')}.docx")
        sub = str(doc.get("subfolder") or "").strip()
        sub_tag = f" <i>[{_esc_nfc(sub.split('/')[-1])}]</i>" if sub else ""
        lines.append(f"{g_idx + 1}. {icon} <b>{_esc_nfc(fname)}</b>{sub_tag}")
        short_lbl = f"📄 {g_idx + 1}. {str(doc.get('doc_code') or fname)[:14]}"
        doc_btns.append(make_signed_button(short_lbl, "d", f"{task_id}|{g_idx}", "dl", secret=secret))

    buttons: list[list[dict[str, Any]]] = pack_thumb_rows(doc_btns, max_per_row=2)
    nav_row = build_pagination_row("p", task_id, page=cur_page, total_pages=total_pages, secret=secret, page_prefix="d")
    if nav_row:
        buttons.append(nav_row)
    buttons.extend(
        _clean_rows(
            [
                [_signed_btn("📦 Xuất cả .zip", "p", task_id, "zip", secret=secret), make_webapp_button("📄 Duyệt 76 TL (Mini App)", f"?view=hitl2&task_id={q_tid}", chat_id=chat_id)],
                [_signed_btn("◀️ Chi tiết đợt", "p", task_id, "sel", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
            ]
        )
    )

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
    chat_id: str | int | None = None,
) -> dict[str, Any]:
    forms = store.list_operational_forms(task_id)
    q_tid = quote(str(task_id), safe="")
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
            "buttons": _clean_rows(
                [
                    [_signed_btn("✨ Đề xuất biểu mẫu mới", "p", task_id, "fgen", secret=secret), make_webapp_button("📋 Duyệt 50 BM (Mini App)", f"?view=hitl3&task_id={q_tid}", chat_id=chat_id)],
                    [_signed_btn("◀️ Chi tiết đợt", "p", task_id, "sel", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
                ]
            ),
            "edit_message": edit_message,
        }

    per_page = 6
    total_pages = max(1, (len(forms) + per_page - 1) // per_page)
    cur_page = max(0, min(int(page), total_pages - 1))
    start = cur_page * per_page
    slice_forms = forms[start : start + per_page]

    lines: list[str] = []
    form_btns: list[dict[str, Any] | None] = []
    for offset, form in enumerate(slice_forms, start=start + 1):
        ic = _STATUS_ICONS.get(form.status, "⏳")
        lines.append(
            f"{offset}. {ic} <b>{_esc_nfc(form.form_code)}</b> — {_esc_nfc(form.form_title[:48])} "
            f"<i>({len(form.fields)} trường)</i>"
        )
        form_btns.append(make_signed_button(f"📋 {offset}. {form.form_code[:12]} {ic}", "f", form.form_id, "vw", secret=secret))

    buttons: list[list[dict[str, Any]]] = pack_thumb_rows(form_btns, max_per_row=2)
    nav_row = build_pagination_row("p", task_id, page=cur_page, total_pages=total_pages, secret=secret, page_prefix="f")
    if nav_row:
        buttons.append(nav_row)

    pending_n = sum(1 for f in forms if f.status == "pending_review")
    extra_rows: list[list[dict[str, Any] | None]] = [
        [_signed_btn("✨ Làm mới HITL #3", "p", task_id, "fgen", secret=secret), _signed_btn("📦 Tải trọn bộ .zip (gồm BM)", "p", task_id, "zip", secret=secret)],
    ]
    if pending_n > 0:
        extra_rows.append(
            [
                _signed_btn(f"✅ Duyệt tất cả ({pending_n} biểu mẫu)", "p", task_id, "fall", secret=secret),
                make_webapp_button("📋 Duyệt 50 BM (Mini App)", f"?view=hitl3&task_id={q_tid}", chat_id=chat_id),
            ]
        )
    else:
        extra_rows.append([make_webapp_button("📋 Duyệt 50 BM (Mini App)", f"?view=hitl3&task_id={q_tid}", chat_id=chat_id)])
    extra_rows.append([_signed_btn("◀️ Chi tiết đợt", "p", task_id, "sel", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)])
    buttons.extend(_clean_rows(extra_rows))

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
        f"🏷️ <b>Mã biểu mẫu:</b> <code>{_esc_nfc(form.form_code)}</code>",
        f"📝 <b>Tên:</b> {_esc_nfc(form.form_title)}",
        f"🏢 <b>Công ty:</b> {_esc_nfc(form.company_name or 'N/A')}",
        f"📎 <b>Tài liệu nguồn:</b> <code>{_esc_nfc(form.source_doc_code)}</code>",
        f"🏛️ <b>Bộ phận lưu:</b> {_esc_nfc(form.responsible_department or 'Chưa ghi rõ')}",
        f"⏳ <b>Thời hạn lưu:</b> {_esc_nfc(form.retention_period or 'Chưa ghi rõ')}",
        f"🚦 <b>Trạng thái:</b> {_STATUS_LABELS.get(form.status, _esc_nfc(form.status))}",
        "",
        f"<b>Các trường dữ liệu ({len(form.fields)}):</b>",
    ]
    for idx, fld in enumerate(form.fields[:12], start=1):
        req = " *" if fld.required else ""
        lines.append(f"{idx}. {_esc_nfc(fld.field_name)} <i>[{_esc_nfc(fld.field_type)}{req}]</i>")
    if len(form.fields) > 12:
        lines.append(f"<i>... và {len(form.fields) - 12} trường nữa</i>")

    rows: list[list[dict[str, str] | None]] = []
    if form.status == "pending_review":
        rows.append(
            [
                _signed_btn("✅ Duyệt & Xuất DOCX/XLSX", "f", form.form_id, "ok", secret=secret),
                _signed_btn("❌ Từ chối", "f", form.form_id, "no", secret=secret),
            ]
        )
    elif form.status == "approved":
        rows.append(
            [
                _signed_btn("📄 Tải Word (.docx)", "f", form.form_id, "dx", secret=secret),
                _signed_btn("📊 Tải Excel (.xlsx)", "f", form.form_id, "xl", secret=secret),
            ]
        )
    rows.append(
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
        "buttons": _clean_rows(rows),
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
        lines.extend([f"🔔 <b>{_esc_nfc(status_banner)}</b>", ""])
    lines.extend(
        [
            f"🧠 <b>Kho RAG:</b> <b>{m['rag_chunks']}</b> chunks <i>({_esc_nfc(m['rag_model'])})</i>",
            f"❓ <b>Câu hỏi Nghiên cứu:</b> ⏳ Chờ: {m['q_pending']} • ✅ Xong: {m['q_done']} • ⚠️ Khác: {m['q_failed']}",
            f"🌐 <b>Nguồn Web (Allowlist):</b> ✅ Đã duyệt: {m['web_approved']} • ⏳ Chờ: {m['web_pending']}",
            f"📥 <b>Hàng chờ Tự học (Staging):</b> <b>{m['staging_pending']}</b> mục chờ duyệt",
            f"🛡️ <b>Kiểm duyệt SK-18 gần nhất:</b> <b>{_esc_nfc(m['gov_score'])}</b> ({_esc_nfc(m['gov_status'])}) • {_esc_nfc(m['gov_time'])}",
        ]
    )
    if selected_task_id:
        snap = live_graph_bus.get_snapshot(selected_task_id)
        if snap:
            last_ev = snap[-1]
            lines.append(
                f"📡 <b>Live Topology ({_esc_nfc(selected_task_id)}):</b> "
                f"<code>{_esc_nfc(last_ev.get('node_id'))}</code> → <b>{_esc_nfc(last_ev.get('status'))}</b>"
            )

    msg = frame_box(
        "GIÁM SÁT NGHIÊN CỨU & TỰ HỌC LIÊN TỤC",
        lines,
        footer="Có thể kích hoạt 1 lượt nghiên cứu hoặc quét SK-18/SK-17 ngay tại đây",
    )
    buttons = _clean_rows(
        [
            [
                _signed_btn("🚀 Chạy 1 lượt Nghiên cứu", "r", "run", "go", secret=secret),
                _signed_btn("🛡️ Kiểm duyệt SK-18", "r", "gov", "go", secret=secret),
            ],
            [
                _signed_btn("🩺 Sức khỏe SK-17", "r", "sk17", "go", secret=secret),
                _signed_btn("📥 Duyệt Hàng chờ", "m", "dgst", "go", secret=secret),
            ],
            [
                _signed_btn("🔄 Làm mới số liệu", "r", "mon", "go", secret=secret),
                _signed_btn("📊 7 Kho RAG", "m", "stat", "go", secret=secret),
            ],
            [_signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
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
        "Bạn có <b>3 cách</b> tạo tài liệu &amp; biểu mẫu trực tiếp ngay trên Telegram:",
        "",
        "1️⃣ <b>Tạo nhanh 1 file Word / Biểu đồ:</b> Nhắn trực tiếp yêu cầu, VD: <i>\"Soạn quy trình kiểm soát chất lượng ISO 9001:2026 và xuất file Word\"</i> hoặc <i>\"Điền mẫu Biên bản họp cho Công ty X\"</i>.",
        "2️⃣ <b>Lập kế hoạch trọn bộ hồ sơ (HITL #1):</b> Nhắn <i>\"Lập kế hoạch bộ hồ sơ ISO 9001 cho Công ty [Tên], MST [Mã], ngành [Lĩnh vực]\"</i> → bot trả nút <b>Duyệt chạy</b>.",
        "3️⃣ <b>Tạo Biểu mẫu vận hành (HITL #3):</b> Rút tự động từ các tài liệu QA đạt của đợt hồ sơ đang chọn.",
    ]
    rows: list[list[dict[str, str] | None]] = [
        [_signed_btn("🏢 Công ty mới (Wizard)", "w", "new", "go", secret=secret), _signed_btn("🔄 Công ty cũ (Xây thêm)", "w", "old", "p0", secret=secret)],
        [_signed_btn("📄 Xuất 1 Word nhanh", "n", "docx", "go", secret=secret), _signed_btn("🗂️ Xem mẫu Drive", "n", "tpl", "go", secret=secret)],
    ]
    if tid:
        rows.append([_signed_btn(f"✨ Tạo biểu mẫu ({tid})", "p", tid, "fgen", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)])
    else:
        rows.append([_signed_btn("📚 Chọn đợt hồ sơ", "m", "blds", "p0", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)])

    msg = frame_box("TRỢ LÝ TẠO TÀI LIỆU & BIỂU MẪU", lines, footer="Hoặc nhập tin nhắn mô tả yêu cầu của bạn ngay")
    return {"ok": True, "message": msg, "parse_mode": "HTML", "buttons": _clean_rows(rows), "edit_message": edit_message}


def _has_sales_context(tool_calls_used: list[str] | None, reply_text: str) -> bool:
    for tc in tool_calls_used or []:
        low = str(tc or "").lower()
        if any(k in low for k in ("sales", "quote", "quotation", "hs_code", "crm", "pricing")):
            return True
    low_reply = normalize_tcvn6909(str(reply_text or "")).lower()
    return any(kw in low_reply for kw in _SALES_INTENT_KEYWORDS)


def build_chat_next_step_buttons(
    user_id: str | int,
    *,
    artifacts: list[dict[str, Any]] | None = None,
    tool_calls_used: list[str] | None = None,
    reply_text: str = "",
    store: PersistentWebMemoryStore | None = None,
    secret: str,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
    permissions: UserPermissions | None = None,
) -> list[list[dict[str, str]]]:
    """Đề xuất 2–4 nút Next-Step ngữ cảnh theo RBAC (tối đa 2 nút/hàng) dưới câu trả lời chat."""
    perms = _effective_permissions(is_admin, permissions)
    can_chat = is_admin or bool(perms.can_use_chat)
    can_sales = is_admin or bool(perms.can_use_sales)
    can_delivery = is_admin or bool(perms.can_use_delivery)

    st = store or get_web_memory_store()
    kinds = {str(a.get("kind") or "") for a in (artifacts or []) if isinstance(a, dict)}
    candidates: list[dict[str, str] | None] = []

    if can_chat:
        if "docx" not in kinds and "chat_docx" not in kinds:
            candidates.append(make_signed_button("📄 Xuất file Word (.docx)", "n", "docx", "go", secret=secret))
        if "chart_png" not in kinds:
            candidates.append(make_signed_button("📊 Vẽ biểu đồ minh họa", "n", "chart", "go", secret=secret))

    if can_sales and _has_sales_context(tool_calls_used, reply_text):
        candidates.append(make_signed_button("💼 Tư vấn & Báo giá Sales", "q", "all", "menu", secret=secret))
        candidates.append(make_signed_button("📂 CRM Sales", "q", "all", "crm", secret=secret))

    if can_chat:
        candidates.append(make_signed_button("🔍 Phân tích chuyên sâu", "n", "deep", "go", secret=secret))

    if can_delivery:
        tid = get_selected_task(user_id, st)
        if tid and _find_bundle(tid, st, owner_ids=owner_ids) is None:
            tid = ""
        if tid:
            candidates.append(make_signed_button(f"📋 Biểu mẫu ({tid})", "p", tid, "f0", secret=secret))
        else:
            candidates.append(make_signed_button("📚 Chọn bộ hồ sơ", "m", "blds", "p0", secret=secret))

    home_btn = make_signed_button("🏠 Menu chính", "m", "home", "go", secret=secret)
    filtered = [b for b in candidates if isinstance(b, dict)]
    selected: list[dict[str, str]] = []
    seen_cb: set[str] = set()
    for btn in filtered:
        cb = btn["callback_data"]
        if cb in seen_cb:
            continue
        seen_cb.add(cb)
        selected.append(btn)
        if len(selected) >= 3:
            break

    if home_btn and home_btn["callback_data"] not in seen_cb:
        selected.append(home_btn)

    return pack_thumb_rows(selected[:4], max_per_row=2)


def encode_session_cb_ref(session_id: str) -> str:
    """Mã hóa `session_id` thành tham chiếu ngắn (<= 28B) để token HMAC-SHA256 luôn <= 64B."""
    sid = str(session_id or "").strip()
    if len(sid.encode("utf-8")) <= 28 and ":" not in sid:
        return sid
    return f"~{hashlib.sha256(sid.encode('utf-8')).hexdigest()[:12]}"


def resolve_session_cb_ref(
    ref: str,
    store: Any,
    *,
    owner_ids: set[str],
) -> str | None:
    """Giải mã ref từ callback `c:<ref>:<act>`; với ref băm `~...` chỉ tra trong phiên thuộc `owner_ids`."""
    clean = str(ref or "").strip()
    if not clean:
        return None
    if not clean.startswith("~"):
        return clean
    allowed = {str(x).strip() for x in (owner_ids or set()) if str(x).strip()}
    if not allowed or store is None:
        return None
    try:
        sessions = store.list_sessions(limit=200, owner_ids=allowed, include_archived=True)
    except TypeError:
        sessions = store.list_sessions(limit=200, owner_ids=allowed)
    for ses in sessions or []:
        sid = str((ses or {}).get("session_id") or "").strip()
        if sid and encode_session_cb_ref(sid) == clean:
            return sid
    return None


def _truncate_session_title(title: str, max_len: int = 36) -> str:
    clean = re.sub(r"\s+", " ", normalize_tcvn6909(str(title or ""))).strip()
    if not clean:
        return "Phiên tư vấn ISO"
    return clean if len(clean) <= max_len else f"{clean[: max_len - 1]}…"


def _session_origin_badge(session_id: str) -> str:
    sid = str(session_id or "").strip()
    if sid.startswith("SES-"):
        return "🌐 Web"
    if sid.startswith("TG-"):
        return "📱 TG"
    return "💬 Chat"


def _get_session_msg_counts(store: Any, session_ids: list[str]) -> dict[str, int]:
    if not session_ids or store is None or not hasattr(store, "count_session_messages"):
        return {}
    try:
        res = store.count_session_messages(session_ids)
        return dict(res) if isinstance(res, dict) else {}
    except Exception as exc:
        logger.debug("Bỏ qua count_session_messages: %s", exc)
        return {}


def _list_active_owned_sessions(
    user_id: str | int,
    store: Any,
    *,
    is_admin: bool,
    owner_ids: set[str] | None,
) -> list[dict[str, Any]]:
    eff_owners = (
        {str(x).strip() for x in owner_ids if str(x).strip()}
        if owner_ids is not None
        else (None if is_admin else {f"tg:{str(user_id).strip()}", f"TG-{str(user_id).strip()}"})
    )
    try:
        raw = store.list_sessions(limit=50, owner_ids=eff_owners, include_archived=False)
    except TypeError:
        raw = store.list_sessions(limit=50, owner_ids=eff_owners)
    return [s for s in (raw or []) if str((s or {}).get("status") or "active").strip().lower() != "archived"]


def render_sessions_list(
    user_id: str | int,
    store: PersistentWebMemoryStore,
    secret: str,
    *,
    active_session_id: str = "",
    page: int = 0,
    edit_message: bool = False,
    is_admin: bool = True,
    owner_ids: set[str] | None = None,
    chat_id: str | int | None = None,
) -> dict[str, Any]:
    """Dựng thẻ HTML `/sessions` phân trang (5 phiên/trang, Web ↔ Telegram, tối đa 2 nút/hàng)."""
    _ = chat_id  # giữ tham số thống nhất cho caller Group/Topics
    sessions = _list_active_owned_sessions(user_id, store, is_admin=is_admin, owner_ids=owner_ids)
    if not sessions:
        msg = frame_box(
            "QUẢN LÝ PHIÊN CHAT (WEB ↔ TELEGRAM)",
            [
                "Chưa có phiên trò chuyện nào thuộc tài khoản của bạn.",
                "Bấm <b>➕ Phiên mới</b> hoặc dùng <code>/new</code> để tạo phiên sạch ngữ cảnh.",
            ],
        )
        return {
            "ok": True,
            "allowed": True,
            "reply": msg,
            "message": msg,
            "parse_mode": "HTML",
            "buttons": _clean_rows(
                [[_signed_btn("➕ Phiên mới", "c", "new", "go", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]]
            ),
            "edit_message": edit_message,
        }

    per_page = 5
    total_pages = max(1, (len(sessions) + per_page - 1) // per_page)
    cur_page = max(0, min(int(page), total_pages - 1))
    start = cur_page * per_page
    slice_items = sessions[start : start + per_page]
    counts = _get_session_msg_counts(store, [str(s.get("session_id") or "") for s in slice_items])

    lines: list[str] = []
    buttons: list[list[dict[str, Any]]] = []
    for idx, ses in enumerate(slice_items, start=start + 1):
        sid = str(ses.get("session_id") or "").strip()
        title = str(ses.get("title") or "").strip() or "Phiên tư vấn ISO"
        is_active = bool(active_session_id and sid == active_session_id)
        badge = "🟢" if is_active else "💬"
        active_tag = " <i>(đang dùng)</i>" if is_active else ""
        origin = _session_origin_badge(sid)
        msg_n = int(counts.get(sid, 0))
        updated = format_vn_datetime(str(ses.get("updated_at") or ses.get("created_at") or ""))
        lines.extend(
            [
                f"{badge} <b>{idx}. {_esc_nfc(_truncate_session_title(title, 42))}</b>{active_tag}",
                f"{origin} • <code>{_esc_nfc(sid)}</code> • 💬 {msg_n} tin • 🕒 {_esc_nfc(updated)}",
            ]
        )
        cb_ref = encode_session_cb_ref(sid)
        sw_btn = make_signed_button(f"{badge} #{idx} {_truncate_session_title(title, 18)}", "c", cb_ref, "sw", secret=secret)
        vw_btn = make_signed_button("⚙️", "c", cb_ref, "vw", secret=secret)
        row = [b for b in (sw_btn, vw_btn) if isinstance(b, dict)]
        if row:
            buttons.append(row)

    nav_row = build_pagination_row("c", "lst", page=cur_page, total_pages=total_pages, secret=secret, page_prefix="p")
    if nav_row:
        buttons.append(nav_row)
    buttons.extend(
        _clean_rows(
            [[_signed_btn("➕ Phiên mới", "c", "new", "go", secret=secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)]]
        )
    )

    msg = frame_box(
        f"QUẢN LÝ PHIÊN CHAT (Trang {cur_page + 1}/{total_pages})",
        lines,
        footer="Bấm tên phiên để chuyển nhanh · ⚙️ để đổi tên/lưu trữ",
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


def _build_session_detail_rows(
    cb_ref: str,
    *,
    is_active: bool,
    is_archived: bool,
    secret: str,
) -> list[list[dict[str, Any]]]:
    sw_btn = _signed_btn("✅ Chọn phiên này", "c", cb_ref, "sw", secret=secret) if (not is_active and not is_archived) else None
    rn_btn = _signed_btn("✏️ Đổi tên", "c", cb_ref, "rn", secret=secret)
    ar_btn = _signed_btn("🗄️ Lưu trữ", "c", cb_ref, "ar", secret=secret) if not is_archived else None
    lst_btn = _signed_btn("◀️ Danh sách phiên", "c", "lst", "p0", secret=secret)
    home_btn = _signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)
    return _clean_rows([[sw_btn, rn_btn], [ar_btn, lst_btn], [home_btn]])


def render_session_detail(
    session: dict[str, Any],
    secret: str,
    *,
    active_session_id: str = "",
    message_count: int = 0,
    edit_message: bool = True,
    chat_id: str | int | None = None,
) -> dict[str, Any]:
    """Dựng thẻ HTML chi tiết 1 phiên chat kèm các nút hành động HMAC (<= 2 nút/hàng)."""
    _ = chat_id
    sid = str(session.get("session_id") or "").strip()
    title = str(session.get("title") or "").strip() or "Phiên tư vấn ISO"
    company = str(session.get("company_name") or "").strip() or "Chưa gắn công ty"
    tax_code = str(session.get("tax_code") or "").strip() or "—"
    active_task = str(session.get("active_task_id") or "").strip() or "—"
    status = str(session.get("status") or "active").strip().lower()
    updated = format_vn_datetime(str(session.get("updated_at") or session.get("created_at") or ""))
    created = format_vn_datetime(str(session.get("created_at") or ""))
    is_active = bool(active_session_id and sid == active_session_id)
    is_archived = status == "archived"
    badge = "🟢 Đang hoạt động" if is_active else ("🗄️ Đã lưu trữ" if is_archived else "💬 Sẵn sàng")
    origin = _session_origin_badge(sid)

    lines = [
        f"📌 <b>Trạng thái:</b> {badge}  •  <b>Nguồn:</b> {origin}",
        f"🏷️ <b>Tên phiên:</b> {_esc_nfc(title)}",
        f"🆔 <b>Mã phiên:</b> <code>{_esc_nfc(sid)}</code>",
        f"🏢 <b>Công ty:</b> {_esc_nfc(company)}  •  <b>MST:</b> <code>{_esc_nfc(tax_code)}</code>",
        f"📁 <b>Đợt hồ sơ:</b> <code>{_esc_nfc(active_task)}</code>  •  💬 <b>Tin nhắn:</b> <b>{max(0, int(message_count))}</b>",
        f"🕒 <b>Cập nhật:</b> {_esc_nfc(updated)}  •  <b>Tạo lúc:</b> {_esc_nfc(created)}",
    ]

    msg = frame_box(
        f"CHI TIẾT PHIÊN CHAT • {_truncate_session_title(title, 28)}",
        lines,
        footer="Phiên đồng bộ 2 chiều giữa Web Tab 1 và Telegram",
    )
    return {
        "ok": True,
        "allowed": True,
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": _build_session_detail_rows(
            encode_session_cb_ref(sid),
            is_active=is_active,
            is_archived=is_archived,
            secret=secret,
        ),
        "edit_message": edit_message,
    }
