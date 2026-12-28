"""Base Messaging Gateway (Đề xuất 4 — Blueprint v3.0 Hybrid).

Cung cấp lớp bảo mật Zero-Trust dùng chung cho mọi Adapter di động (Telegram / Zalo / Slack):
1. Fail-Closed Allowlist: Từ chối khởi động Gateway nếu `GATEWAY_ALLOWED_USER_IDS` trống.
2. Ký số HMAC-SHA256 kèm hạn dùng cho mọi Callback Button (`<= 64 bytes` chuẩn Telegram) chống giả mạo & replay attack.
3. Định tuyến mỏng về đúng lõi hệ thống: `main_workflow.py` (HITL #1), `staging_memory.py` (Staging 7 ngày), `chat_memory_agent.py` (Chat + Voice).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
import hashlib
import hmac
import inspect
import logging
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any

from src.agents.chat_memory_agent import run_chat_with_memory
from src.core.llm_router import GeminiRouter, get_chat_router, get_gemini_router
from src.core.settings import PROJECT_ROOT, load_yaml_config
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.graphs.main_workflow import ISOAgentOrchestrator, get_orchestrator

logger = logging.getLogger("iso_agent.base_gateway")
from src.knowledge.ingestion import classify_document_to_bucket, ingest_text_to_bucket
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store
from src.knowledge.rag_pipeline import get_rag_pipeline
from src.knowledge.staging_memory import KnowledgeStagingStore, get_staging_store
from src.tools.markdown_converter import build_frontmatter_markdown, convert_file_to_structured_markdown


_HITL1_LOCK_GUARD = threading.Lock()
_HITL1_LOCKS: dict[str, threading.Lock] = {}
_HITL1_LOCK_MAX = 256
_HITL1_EXECUTED_MAX = 1024

_KV_ACTIVE_SESSION_PREFIX = "tg_active_session:"
_KV_SESSION_RENAME_PREFIX = "tg_session_rename:"
DEFAULT_NEW_SESSION_TITLE = "Phiên mới"
_DEFAULT_UNTITLED_SESSION_TITLES = frozenset(
    {
        "",
        "Phiên mới",
        "Phiên tư vấn ISO",
        "Phiên tư vấn ISO mới",
    }
)


def _normalize_thread_id(raw: Any) -> int | None:
    """Chuẩn hóa `message_thread_id` Telegram: chỉ nhận số nguyên > 0 (loại bool và <= 0)."""
    if raw is None or isinstance(raw, bool):
        return None
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return None
    return val if val > 0 else None


def scope_key(
    chat_id: str | int | None,
    thread_id: Any = None,
    *,
    user_id: str | int | None = None,
) -> str:
    """Tạo khóa phạm vi KV cho DM, Group hoặc từng Telegram Forum Topic."""
    cid = str(chat_id if chat_id is not None else (user_id if user_id is not None else "")).strip()
    tid = _normalize_thread_id(thread_id)
    return f"{cid}:th:{tid}" if tid is not None else cid


def principal_own_keys(
    principal: Any,
    user_id: str | int,
    *,
    is_admin: bool = False,
    owner_ids: set[str] | None = None,
    owner_id: str = "",
) -> set[str]:
    """Trả về tập `owner_keys` luôn không rỗng (NEVER None) để cô lập sở hữu phiên chat."""
    if principal is not None and getattr(principal, "owner_keys", None) is not None:
        keys = {str(x).strip() for x in principal.owner_keys if str(x).strip()}
        if keys:
            return keys
    uid = str(user_id).strip()
    keys = {f"tg:{uid}", f"TG-{uid}"}
    if owner_ids is not None:
        keys.update(str(x).strip() for x in owner_ids if str(x).strip())
    if owner_id:
        keys.add(str(owner_id).strip())
    if is_admin:
        keys.add("admin")
    return keys


def active_session_kv_key(
    store: PersistentWebMemoryStore,
    sk: str,
    uid: str | int,
    own_keys: set[str],
    thread_id: int | None,
) -> str:
    """Chọn khóa KV phiên hoạt động: cô lập theo người dùng trong Topic chung nếu khóa chung thuộc người khác."""
    base_key = f"{_KV_ACTIVE_SESSION_PREFIX}{sk}"
    if thread_id is None:
        return base_key
    existing_sid = str(store.get_kv(base_key, "") or "").strip()
    if existing_sid and not store.can_access_session(existing_sid, own_keys):
        return f"{base_key}:u:{str(uid).strip()}"
    return base_key


def rename_session_kv_key(
    sk: str,
    uid: str | int,
    thread_id: int | None,
) -> str:
    """Chọn khóa KV chờ đổi tên phiên: cô lập theo user_id trong Topic chung để tránh xung đột/xóa nhầm."""
    base_key = f"{_KV_SESSION_RENAME_PREFIX}{sk}"
    if thread_id is None:
        return base_key
    return f"{base_key}:u:{str(uid).strip()}"


def resolve_pending_rename_kv_key(
    store: PersistentWebMemoryStore,
    sk: str,
    uid: str | int,
    own_keys: set[str],
    thread_id: int | None,
) -> tuple[str, str]:
    """Trả về `(kv_key, target_session_id)` chờ đổi tên thuộc quyền sở hữu của user hiện tại."""
    user_key = rename_session_kv_key(sk, uid, thread_id)
    user_sid = str(store.get_kv(user_key, "") or "").strip()
    if user_sid:
        return user_key, user_sid
    if thread_id is not None:
        legacy_key = f"{_KV_SESSION_RENAME_PREFIX}{sk}"
        legacy_sid = str(store.get_kv(legacy_key, "") or "").strip()
        if legacy_sid and store.can_access_session(legacy_sid, own_keys):
            return legacy_key, legacy_sid
    return user_key, ""


def resolve_active_session(
    user_id: str | int,
    store: PersistentWebMemoryStore,
    *,
    principal: Any = None,
    chat_id: str | int | None = None,
    message_thread_id: int | None = None,
    is_admin: bool = False,
    owner_ids: set[str] | None = None,
    owner_id: str = "",
) -> tuple[str, dict[str, Any] | None]:
    """Phân giải phiên chat đang hoạt động theo `(chat_id, message_thread_id)` kèm chống IDOR trong topic chung."""
    uid = str(user_id).strip()
    tid = _normalize_thread_id(message_thread_id)
    cid = str(chat_id if chat_id is not None else uid).strip() or uid
    sk = scope_key(cid, tid, user_id=uid)
    own_keys = principal_own_keys(
        principal,
        uid,
        is_admin=is_admin,
        owner_ids=owner_ids,
        owner_id=owner_id,
    )

    candidate_keys = (
        (f"{_KV_ACTIVE_SESSION_PREFIX}{sk}:u:{uid}", f"{_KV_ACTIVE_SESSION_PREFIX}{sk}")
        if tid is not None
        else (f"{_KV_ACTIVE_SESSION_PREFIX}{sk}",)
    )
    for k in candidate_keys:
        kv_sid = str(store.get_kv(k, "") or "").strip()
        if kv_sid:
            ses = store.get_session(kv_sid)
            if ses is not None and ses.get("status") != "archived" and store.can_access_session(kv_sid, own_keys):
                return kv_sid, ses

    if tid is not None:
        chat_tail = re.sub(r"[^0-9]", "", cid)[-8:] or "0"
        topic_sid = f"TG-TH-{chat_tail}-{tid}"
        topic_ses = store.get_session(topic_sid)
        if topic_ses is None:
            return topic_sid, None
        if topic_ses.get("status") != "archived" and store.can_access_session(topic_sid, own_keys):
            return topic_sid, topic_ses
        user_topic_sid = f"TG-{uid}-T{tid}"
        return user_topic_sid, store.get_session(user_topic_sid)

    default_sid = f"TG-{uid}"
    return default_sid, store.get_session(default_sid)


def attach_source_session_notice_if_switched(
    out: dict[str, Any],
    *,
    source_session_id: str,
    user_id: str | int,
    store: PersistentWebMemoryStore,
    principal: Any = None,
    chat_id: str | int | None = None,
    message_thread_id: int | None = None,
    is_admin: bool = False,
    owner_ids: set[str] | None = None,
    owner_id: str = "",
) -> dict[str, Any]:
    """Nếu người dùng đã đổi sang phiên khác/bấm /new lúc LLM đang chạy, gắn rõ tên phiên nguồn vào phản hồi."""
    cur_sid, _ = resolve_active_session(
        user_id,
        store,
        principal=principal,
        chat_id=chat_id,
        message_thread_id=message_thread_id,
        is_admin=is_admin,
        owner_ids=owner_ids,
        owner_id=owner_id,
    )
    if not cur_sid or cur_sid == source_session_id:
        return out
    from api.gateways.telegram_ui import escape_tg_html

    src_ses = store.get_session(source_session_id) or {}
    src_title = normalize_tcvn6909(str(src_ses.get("title") or source_session_id)).strip() or source_session_id
    notice_html = (
        f"↩️ <i>Phản hồi thuộc phiên:</i> <b>{escape_tg_html(src_title)}</b> "
        f"(<code>{escape_tg_html(source_session_id)}</code>)\n\n"
    )
    if out.get("reply"):
        out["reply"] = f"{notice_html}{out['reply']}"
    if out.get("message"):
        out["message"] = f"{notice_html}{out['message']}"
    out["source_session_id"] = source_session_id
    out["source_session_title"] = src_title
    out["active_session_changed"] = True
    out["active_session_id"] = cur_sid
    return out


def _build_auto_session_title(raw_text: str, *, max_len: int = 48) -> str:
    """Rút gọn tin nhắn đầu tiên thành tiêu đề phiên sạch NFC (1 dòng, bỏ `#*>-`, <= 48 ký tự)."""
    single = re.sub(r"[\r\n\t]+", " ", normalize_tcvn6909(str(raw_text or ""))).strip()
    single = re.sub(r"^[#*>\-\s]+", "", single).strip()
    single = re.sub(r"\s+", " ", single).strip()
    if not single:
        return ""
    if len(single) <= max_len:
        return single
    clipped = single[: max_len - 1].rstrip()
    if " " in clipped:
        word_cut = clipped.rsplit(" ", 1)[0].strip()
        if len(word_cut) >= max(8, max_len // 3):
            clipped = word_cut
    return f"{clipped}…"


def _maybe_auto_title_session(store: PersistentWebMemoryStore, session_id: str, user_text: str) -> None:
    ses = store.get_session(session_id)
    if ses is None:
        return
    cur_title = normalize_tcvn6909(str(ses.get("title") or "")).strip()
    if cur_title not in _DEFAULT_UNTITLED_SESSION_TITLES:
        return
    if store.count_session_messages([session_id]).get(session_id, 0) != 0:
        return
    new_title = _build_auto_session_title(user_text, max_len=48)
    if new_title:
        store.rename_session(session_id, new_title)


def _get_hitl1_lock(task_id: str) -> threading.Lock:
    with _HITL1_LOCK_GUARD:
        lock = _HITL1_LOCKS.get(task_id)
        if lock is None:
            if len(_HITL1_LOCKS) >= _HITL1_LOCK_MAX:
                for old_k in [k for k, lk in _HITL1_LOCKS.items() if not lk.locked()][:64]:
                    _HITL1_LOCKS.pop(old_k, None)
            lock = threading.Lock()
            _HITL1_LOCKS[task_id] = lock
        return lock


def _call_with_supported_kwargs(fn: Any, *args: Any, **kwargs: Any) -> Any:
    """Truyền an toàn các tham số mở rộng (như `permissions`, `tool_calls_used`) tương thích trước & sau merge."""
    try:
        sig = inspect.signature(fn)
        has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        filtered = kwargs if has_varkw else {k: v for k, v in kwargs.items() if k in sig.parameters}
    except (TypeError, ValueError):
        filtered = kwargs
    return fn(*args, **filtered)


def parse_allowed_user_ids(raw: str) -> set[str]:
    """Tách danh sách ID người dùng được phép truy cập từ chuỗi cấu hình (phân tách bằng `,` hoặc `;`)."""
    items = [p.strip() for p in (raw or "").replace(";", ",").split(",") if p.strip()]
    return set(items)


def resolve_admin_user_ids(raw_admin_ids: str, allowed_ids: set[str]) -> set[str]:
    """Xác định danh sách Telegram Admin ID; nếu bỏ trống `GATEWAY_ADMIN_USER_IDS`, tương thích ngược coi allowlist là admin."""
    explicit = parse_allowed_user_ids(raw_admin_ids)
    return explicit if explicit else set(allowed_ids)


def ensure_gateway_allowed_users(raw_allowed_ids: str, raw_admin_ids: str = "") -> set[str]:
    """Rào chắn Fail-Closed bắt buộc: Từ chối khởi động Gateway nếu cả `GATEWAY_ALLOWED_USER_IDS` và `GATEWAY_ADMIN_USER_IDS` đều rỗng!"""
    allowed = parse_allowed_user_ids(raw_allowed_ids) | parse_allowed_user_ids(raw_admin_ids)
    if not allowed:
        raise RuntimeError(
            "FAIL-CLOSED SECURITY: Không thể bật Messaging Gateway khi cả `GATEWAY_ALLOWED_USER_IDS` và `GATEWAY_ADMIN_USER_IDS` đều rỗng. "
            "Hãy điền ít nhất 1 Telegram User ID hợp lệ vào `.env` để chống lộ bot công khai."
        )
    return allowed


def sign_callback_payload(
    kind: str,
    entity_id: str,
    action: str,
    *,
    secret: str,
    ttl_seconds: int = 172800,
    now_ts: int | None = None,
) -> str:
    """Ký số HMAC-SHA256 gọn nhẹ (`<= 64 bytes` tương thích Telegram inline button).
    - `kind`: `'h'` (HITL #1) hoặc `'s'` (Staging 7 ngày)
    - `action`: `'ok'` (duyệt) hoặc `'no'` (hủy / loại bỏ)
    """
    if not secret.strip():
        raise ValueError("Thiếu khóa bí mật HMAC (`GATEWAY_HMAC_SECRET`) để ký nút Callback.")
    k = kind.strip().lower()[:2]
    eid = entity_id.strip()
    act = action.strip().lower()[:6]
    exp_ts = int((now_ts if now_ts is not None else time.time()) + max(60, ttl_seconds))
    exp_hex = f"{exp_ts:x}"
    body = f"{k}:{eid}:{act}:{exp_hex}"
    sig = hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    token = f"{body}:{sig}"
    if len(token.encode("utf-8")) > 64:
        raise ValueError(f"Callback payload vượt giới hạn 64 byte của Telegram ({len(token)} bytes).")
    return token


def verify_callback_payload(
    token: str,
    *,
    secret: str,
    now_ts: int | None = None,
) -> tuple[bool, dict[str, Any], str]:
    """Xác thực chữ ký HMAC-SHA256 & thời hạn của Callback Button. Trả về `(ok, parsed_dict, error_reason)`."""
    if not secret.strip():
        return False, {}, "Thiếu khóa bí mật HMAC."
    parts = (token or "").strip().split(":")
    if len(parts) != 5:
        return False, {}, "Định dạng callback không hợp lệ."

    kind, entity_id, action, exp_hex, supplied_sig = parts
    body = f"{kind}:{entity_id}:{action}:{exp_hex}"
    expected_sig = hmac.new(secret.encode("utf-8"), body.encode("utf-8"), hashlib.sha256).hexdigest()[:16]
    if not hmac.compare_digest(supplied_sig, expected_sig):
        return False, {}, "Chữ ký HMAC callback không khớp (từ chối truy cập)."

    try:
        exp_ts = int(exp_hex, 16)
    except ValueError:
        return False, {}, "Dấu thời gian callback không hợp lệ."

    current = int(now_ts if now_ts is not None else time.time())
    if current > exp_ts:
        return False, {}, "Nút duyệt này đã hết hạn hiệu lực."

    return True, {"kind": kind, "entity_id": entity_id, "action": action, "expires_at": exp_ts}, ""


@dataclass
class GatewayRuntimeConfig:
    enabled: bool = False
    bot_token: str = ""
    allowed_user_ids: set[str] = field(default_factory=set)
    hmac_secret: str = ""
    admin_user_ids: set[str] = field(default_factory=set)

    def effective_admin_ids(self) -> set[str]:
        return set(self.admin_user_ids) if self.admin_user_ids else set(self.allowed_user_ids)


class BaseMessagingGateway(ABC):
    """Lớp nền mỏng điều phối tin nhắn/nút bấm/giọng nói về lõi ISO Agent Platform."""

    def __init__(
        self,
        config: GatewayRuntimeConfig,
        *,
        orchestrator: ISOAgentOrchestrator | None = None,
        staging_store: KnowledgeStagingStore | None = None,
        router: GeminiRouter | None = None,
    ) -> None:
        merged_allowed = set(config.allowed_user_ids) | set(config.admin_user_ids)
        if config.enabled and not merged_allowed:
            raise RuntimeError("FAIL-CLOSED: `allowed_user_ids` và `admin_user_ids` không được cùng rỗng khi bật Gateway.")
        config.allowed_user_ids = merged_allowed
        self.config = config
        self._orchestrator = orchestrator
        self._staging = staging_store
        self._router = router
        self._executed_hitl1_tasks: set[str] = set()

    def get_user_principal(self, user_id: str | int):
        from src.core.user_auth import get_user_auth_store

        return get_user_auth_store().resolve_telegram_principal(
            user_id,
            admin_ids=self.config.effective_admin_ids(),
            allowed_ids=self.config.allowed_user_ids,
        )

    def is_user_allowed(self, user_id: str | int) -> bool:
        return self.get_user_principal(user_id) is not None

    def is_user_admin(self, user_id: str | int) -> bool:
        principal = self.get_user_principal(user_id)
        return bool(principal is not None and principal.is_admin)

    def owner_filter_for(self, user_id: str | int) -> set[str] | None:
        principal = self.get_user_principal(user_id)
        if principal is None:
            return set()
        return None if principal.is_admin else set(principal.owner_keys)

    def _admin_recipients(self) -> list[str]:
        admin_ids = set(self.config.effective_admin_ids())
        return sorted(uid for uid in self.config.allowed_user_ids if uid in admin_ids) or sorted(admin_ids)

    def _get_orchestrator(self) -> ISOAgentOrchestrator:
        return self._orchestrator or get_orchestrator()

    def _get_staging(self) -> KnowledgeStagingStore:
        return self._staging or get_staging_store()

    def _get_router(self) -> GeminiRouter:
        return self._router or get_gemini_router()

    def _get_chat_router(self) -> GeminiRouter:
        return self._router or get_chat_router()

    def _handle_memory_command(self, session_id: str, clean: str) -> dict[str, Any]:
        mem = get_web_memory_store()
        low_arg = clean[len("/memory") :].strip().lower()
        if low_arg in ("clear", "reset", "xoa het", "xóa hết"):
            _, msg_vi = mem.delete_client_memory_fact(session_id, clear_all=True)
            return {"allowed": True, "session_id": session_id, "reply": msg_vi}
        m_del = re.match(r"^(?:del|delete|rm|xoa|xóa)\s+(\d+)$", low_arg)
        if m_del:
            _, msg_vi = mem.delete_client_memory_fact(session_id, index_1based=int(m_del.group(1)))
            return {"allowed": True, "session_id": session_id, "reply": msg_vi}
        facts = [f for r in mem.get_client_memory(session_id, limit=3) for f in r.get("learned_facts", [])]
        if not facts:
            return {
                "allowed": True,
                "session_id": session_id,
                "reply": "Hiện chưa có mục trí nhớ dài hạn nào được lưu riêng cho bạn. Cứ trò chuyện tự nhiên — bot sẽ tự nhớ các thông tin/ưu tiên quan trọng!",
            }
        lines = [f"Trí nhớ dài hạn đã lưu ({len(facts)} mục):", *[f"{i}. {it[:180]}" for i, it in enumerate(facts, start=1)], "\nĐể xóa 1 mục: `/memory del <số>` • Xóa tất cả: `/memory clear`"]
        return {"allowed": True, "session_id": session_id, "reply": "\n".join(lines)}

    def _dispatch_slash_command(
        self,
        user_id: str | int,
        session_id: str,
        clean: str,
        *,
        is_admin: bool = True,
        owner_ids: set[str] | None = None,
        permissions: Any = None,
        principal: Any = None,
        chat_id: str | int | None = None,
        message_thread_id: int | None = None,
        active_session_title: str = "",
    ) -> dict[str, Any] | None:
        raw_cmd_tok = clean.split()[0] if clean else ""
        cmd = raw_cmd_tok.lower().split("@", 1)[0] if raw_cmd_tok else ""
        arg_text = clean[len(raw_cmd_tok) :].strip()
        can_chat = is_admin or (True if permissions is None else bool(getattr(permissions, "can_use_chat", True)))
        can_delivery = is_admin or (True if permissions is None else bool(getattr(permissions, "can_use_delivery", True)))
        can_sales = is_admin or (True if permissions is None else bool(getattr(permissions, "can_use_sales", True)))
        if cmd in ("/new", "/moi"):
            if not can_chat:
                return {
                    "allowed": True,
                    "ok": False,
                    "session_id": session_id,
                    "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng Chat AI.",
                }
            from api.gateways.telegram_actions import create_new_chat_session

            return create_new_chat_session(
                user_id,
                get_web_memory_store(),
                self.config.hmac_secret,
                title=arg_text,
                principal=principal,
                is_admin=is_admin,
                owner_ids=owner_ids,
                owner_id=(principal.canonical_owner_id if principal is not None else f"tg:{str(user_id).strip()}"),
                chat_id=chat_id,
                message_thread_id=message_thread_id,
                edit_message=False,
            )
        if cmd in ("/sessions", "/phien"):
            if not can_chat:
                return {
                    "allowed": True,
                    "ok": False,
                    "session_id": session_id,
                    "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng Chat AI.",
                }
            from api.gateways.telegram_actions import render_sessions_list_view

            own_keys = principal_own_keys(principal, user_id, is_admin=is_admin, owner_ids=owner_ids)
            return render_sessions_list_view(
                user_id,
                get_web_memory_store(),
                self.config.hmac_secret,
                page=0,
                edit_message=False,
                owner_ids=own_keys,
                active_session_id=session_id,
                chat_id=chat_id,
                message_thread_id=message_thread_id,
            )
        if cmd == "/rename":
            if not can_chat:
                return {
                    "allowed": True,
                    "ok": False,
                    "session_id": session_id,
                    "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng Chat AI.",
                }
            from api.gateways.telegram_actions import arm_session_rename, complete_session_rename

            st = get_web_memory_store()
            own_keys = principal_own_keys(principal, user_id, is_admin=is_admin, owner_ids=owner_ids)
            eff_owner = principal.canonical_owner_id if principal is not None else f"tg:{str(user_id).strip()}"
            sk = scope_key(chat_id if chat_id is not None else user_id, message_thread_id, user_id=user_id)
            rk = rename_session_kv_key(sk, user_id, _normalize_thread_id(message_thread_id))
            if not arg_text:
                return arm_session_rename(
                    user_id,
                    session_id,
                    st,
                    self.config.hmac_secret,
                    scope_k=sk,
                    own_keys=own_keys,
                    owner_id=eff_owner,
                    active_session_id=session_id,
                    edit_message=False,
                    rename_kv_key=rk,
                )
            return complete_session_rename(
                user_id,
                session_id,
                arg_text,
                st,
                self.config.hmac_secret,
                scope_k=sk,
                own_keys=own_keys,
                owner_id=eff_owner,
                active_session_id=session_id,
                chat_id=chat_id,
                edit_message=False,
                rename_kv_key=rk,
            )
        if cmd in ("/sales", "/tuvan", "/quote", "/baogia", "/hs", "/crm"):
            if not can_sales:
                return {
                    "allowed": True,
                    "ok": False,
                    "session_id": session_id,
                    "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Tư vấn & Bán hàng (Sales).",
                }
            if principal is None:
                principal = self.get_user_principal(user_id)
            if principal is None:
                return {"allowed": False, "ok": False, "session_id": session_id, "reply": ""}
            from api.gateways.telegram_sales import (
                handle_hs_command,
                handle_quote_command,
                render_crm_view,
                render_sales_menu,
            )

            if cmd in ("/sales", "/tuvan"):
                return render_sales_menu(principal, session_id, self.config.hmac_secret)
            if cmd == "/hs":
                return handle_hs_command(principal, session_id, arg_text, self.config.hmac_secret)
            if cmd in ("/quote", "/baogia"):
                return handle_quote_command(principal, session_id, arg_text, self.config.hmac_secret)
            return render_crm_view(principal, session_id, self.config.hmac_secret)
        if cmd in ("/start", "/help", "/menu"):
            from api.gateways.telegram_ui import render_home_menu

            menu_res = _call_with_supported_kwargs(
                render_home_menu,
                user_id,
                get_web_memory_store(),
                self.config.hmac_secret,
                is_admin=is_admin,
                owner_ids=owner_ids,
                permissions=permissions,
                active_session_id=session_id,
                active_session_title=active_session_title,
                chat_id=chat_id,
            )
            if isinstance(menu_res, dict):
                menu_res["session_id"] = session_id
            return menu_res
        if cmd in ("/build", "/taohoso", "/xaydung", "/projects", "/hoso", "/duan", "/forms", "/bieumau") and not can_delivery:
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng chức năng Sản xuất hồ sơ ISO (Delivery / Tab 2).",
            }
        if cmd in ("/build", "/taohoso", "/xaydung"):
            from api.gateways.telegram_wizard import render_wizard_start

            return render_wizard_start(user_id, get_web_memory_store(), self.config.hmac_secret, edit_message=False)
        if cmd in ("/cancel", "/huy"):
            from api.gateways.telegram_ui import _signed_btn, frame_box, pack_thumb_rows
            from api.gateways.telegram_wizard import clear_wizard_state

            st = get_web_memory_store()
            clear_wizard_state(user_id, st)
            tid_c = _normalize_thread_id(message_thread_id)
            sk = scope_key(chat_id if chat_id is not None else user_id, tid_c, user_id=user_id)
            st.set_kv(rename_session_kv_key(sk, user_id, tid_c), "")
            msg = frame_box("ĐÃ HỦY QUY TRÌNH NHẬP HỒ SƠ", ["Đã thoát trình hướng dẫn nhập liệu. Bạn có thể hỏi đáp hoặc bắt đầu lại bất cứ lúc nào."])
            return {
                "allowed": True,
                "ok": True,
                "session_id": session_id,
                "reply": msg,
                "message": msg,
                "parse_mode": "HTML",
                "buttons": pack_thumb_rows([_signed_btn("📝 Bắt đầu Wizard", "w", "start", "go", secret=self.config.hmac_secret), _signed_btn("🏠 Menu chính", "m", "home", "go", secret=self.config.hmac_secret)]),
            }
        if cmd in ("/projects", "/hoso", "/duan"):
            from api.gateways.telegram_ui import render_bundles_list

            return render_bundles_list(user_id, get_web_memory_store(), self.config.hmac_secret, page=0, is_admin=is_admin, owner_ids=owner_ids)
        if cmd in ("/forms", "/bieumau"):
            from api.gateways.telegram_ui import get_selected_task, render_bundles_list, render_forms_page

            st = get_web_memory_store()
            tid = get_selected_task(user_id, st)
            if tid and not st.can_access_task(tid, owner_ids):
                tid = ""
            if not tid:
                tid = (st.list_document_bundles(limit=1, owner_ids=owner_ids) or [{}])[0].get("task_id", "")
            return (
                render_forms_page(tid, st, self.config.hmac_secret, page=0, edit_message=False)
                if tid
                else render_bundles_list(user_id, st, self.config.hmac_secret, page=0, is_admin=is_admin, owner_ids=owner_ids)
            )
        if cmd in ("/research", "/nghiencuu", "/stats", "/import", "/digest") and not is_admin:
            from api.gateways.telegram_ui import _signed_btn, frame_box, pack_thumb_rows

            msg = frame_box(
                "CHỨC NĂNG DÀNH RIÊNG CHO QUẢN TRỊ VIÊN",
                [
                    "Lệnh <code>" + cmd + "</code> thuộc khu vực quản trị (Tab 3: Nạp RAG, Nghiên cứu sâu, Kiểm tra mã & Staging).",
                    "Tài khoản của bạn được phép hỏi đáp kiến thức ISO, xây dựng bộ tài liệu doanh nghiệp riêng và duyệt biểu mẫu HITL #3 của mình.",
                ],
            )
            return {
                "allowed": True,
                "ok": True,
                "session_id": session_id,
                "reply": msg,
                "message": msg,
                "parse_mode": "HTML",
                "buttons": pack_thumb_rows([_signed_btn("🏠 Menu chính", "m", "home", "go", secret=self.config.hmac_secret)]),
            }
        if cmd in ("/research", "/nghiencuu"):
            from api.gateways.telegram_ui import get_selected_task, render_research_monitor

            st = get_web_memory_store()
            return render_research_monitor(st, self.config.hmac_secret, selected_task_id=get_selected_task(user_id, st))
        if cmd == "/stats":
            from api.gateways.telegram_actions import attach_sk17_health_card_to_stats
            from api.gateways.telegram_ui import render_stats_view

            st = get_web_memory_store()
            res_stats = render_stats_view(st, self.config.hmac_secret)
            attach_sk17_health_card_to_stats(res_stats, st, self.config.hmac_secret)
            res_stats["session_id"] = session_id
            return res_stats
        if cmd == "/memory":
            return self._handle_memory_command(session_id, clean)
        if cmd == "/import":
            buckets_str = ", ".join(load_yaml_config("knowledge_buckets.yaml").get("buckets", {}).keys())
            return {
                "allowed": True,
                "session_id": session_id,
                "reply": (
                    "Để nạp tài liệu thẳng vào Kho RAG từ Telegram:\n"
                    "Gửi đính kèm tệp `.md`, `.docx`, `.txt`, `.xlsx` hoặc `.pdf` kèm chú thích (caption):\n"
                    "- `/import` (tự đọc `target_bucket` trong YAML Frontmatter hoặc tự phân loại)\n"
                    "- `/import kb_vietnam_laws` (chỉ định đích danh kho)\n"
                    f"7 kho hợp lệ: {buckets_str}"
                ),
            }
        if cmd == "/digest":
            digest = self._get_staging().build_weekly_digest(warn_before_hours=48)
            return {"allowed": True, "session_id": session_id, "digest": digest, "reply": digest["digest_markdown"]}
        return None

    def handle_incoming_text(
        self,
        user_id: str | int,
        text: str,
        *,
        chat_id: str | int | None = None,
        message_thread_id: int | None = None,
    ) -> dict[str, Any]:
        """Xử lý tin nhắn văn bản từ người dùng trong danh sách trắng, đồng bộ chung DB phiên với Web SPA."""
        principal = self.get_user_principal(user_id)
        if principal is None:
            return {"allowed": False, "reply": ""}
        owner_ids = None if principal.is_admin else set(principal.owner_keys)
        own_keys = set(principal.owner_keys)

        st = get_web_memory_store()
        tid = _normalize_thread_id(message_thread_id)
        sk = scope_key(chat_id if chat_id is not None else user_id, tid, user_id=user_id)
        session_id, active_ses = resolve_active_session(
            user_id,
            st,
            principal=principal,
            chat_id=chat_id,
            message_thread_id=tid,
        )
        clean = (text or "").strip()
        cmd_tok = clean.lower().split()[0] if clean.startswith("/") else ""
        if cmd_tok in ("/nangluc", "/cap", "/sosanhgia", "/gia", "/tailieu", "/hub", "/khachhang", "/crm_folder"):
            from api.gateways.telegram_enterprise import handle_enterprise_slash_command

            return handle_enterprise_slash_command(
                principal, session_id, cmd_tok, clean[len(cmd_tok) :].strip(), secret=self.config.hmac_secret
            )
        cmd_res = self._dispatch_slash_command(
            user_id,
            session_id,
            clean,
            is_admin=principal.is_admin,
            owner_ids=owner_ids,
            permissions=principal.permissions,
            principal=principal,
            chat_id=chat_id,
            message_thread_id=tid,
            active_session_title=str((active_ses or {}).get("title") or ""),
        )
        if cmd_res is not None:
            return cmd_res

        rename_kv_key, pending_rename_sid = resolve_pending_rename_kv_key(st, sk, user_id, own_keys, tid)
        if pending_rename_sid and clean and not clean.startswith("/"):
            if not principal.is_admin and not principal.permissions.can_use_chat:
                st.set_kv(rename_kv_key, "")
                return {
                    "allowed": True,
                    "ok": False,
                    "session_id": session_id,
                    "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng Chat AI.",
                }
            from api.gateways.telegram_actions import complete_session_rename

            return complete_session_rename(
                user_id,
                pending_rename_sid,
                clean,
                st,
                self.config.hmac_secret,
                scope_k=sk,
                own_keys=own_keys,
                owner_id=principal.canonical_owner_id,
                active_session_id=session_id,
                chat_id=chat_id,
                edit_message=False,
                rename_kv_key=rename_kv_key,
            )

        if not principal.is_admin and not principal.permissions.can_use_chat:
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng Chat AI.",
            }

        from api.gateways.telegram_media import check_telegram_prompt_injection

        safe_ok, safe_clean, block_reason = check_telegram_prompt_injection(clean, for_rag_import=False)
        if not safe_ok:
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "reply": block_reason,
                "message": block_reason,
                "error": block_reason,
            }
        clean = safe_clean

        from api.gateways.telegram_ui import (
            build_chat_next_step_buttons,
            get_selected_task,
            markdown_to_telegram_html,
            set_last_topic,
        )
        from api.gateways.telegram_wizard import handle_wizard_text, has_active_wizard

        st.ensure_session(session_id, owner_id=principal.canonical_owner_id)
        if has_active_wizard(user_id, st):
            wiz_res = handle_wizard_text(user_id, clean, st, self.config.hmac_secret, owner_ids=owner_ids)
            wiz_res.setdefault("session_id", session_id)
            return wiz_res

        _maybe_auto_title_session(st, session_id, clean)
        set_last_topic(user_id, clean, st)
        res = _call_with_supported_kwargs(
            run_chat_with_memory,
            session_id=session_id,
            user_message=clean,
            store=st,
            staging=self._get_staging(),
            router=self._router,
            user_role=principal.role,
            owner_id=principal.primary_owner_id,
            owner_ids=owner_ids,
            selected_task_id=get_selected_task(user_id, st),
            can_use_sales=bool(principal.is_admin or principal.permissions.can_use_sales),
            principal=principal,
            channel="telegram",
        )
        artifacts = res.get("artifacts", [])
        out: dict[str, Any] = {
            "allowed": True,
            "session_id": session_id,
            "reply": markdown_to_telegram_html(res["assistant_message"]["content"]),
            "parse_mode": "HTML",
            "tool_calls_used": res.get("tool_calls_used", []),
            "artifacts": artifacts,
            "buttons": _call_with_supported_kwargs(
                build_chat_next_step_buttons,
                user_id,
                artifacts=artifacts,
                tool_calls_used=res.get("tool_calls_used", []),
                reply_text=res["assistant_message"]["content"],
                store=st,
                secret=self.config.hmac_secret,
                is_admin=principal.is_admin,
                owner_ids=owner_ids,
                permissions=principal.permissions,
            ),
        }
        if res.get("hitl_1_proposal"):
            out["hitl_1_proposal"] = res["hitl_1_proposal"]
        return attach_source_session_notice_if_switched(
            out,
            source_session_id=session_id,
            user_id=user_id,
            store=st,
            principal=principal,
            chat_id=chat_id,
            message_thread_id=tid,
            is_admin=principal.is_admin,
            owner_ids=owner_ids,
            owner_id=principal.canonical_owner_id,
        )

    @staticmethod
    def _format_voice_response(
        res: dict[str, Any],
        *,
        transcript: str,
        voice_route: str,
    ) -> dict[str, Any]:
        out = dict(res)
        if out.get("edit_message"):
            out["edit_message"] = False
        is_html = out.get("parse_mode") == "HTML"
        if is_html:
            from api.gateways.telegram_ui import escape_tg_html

            prefix = f"<b>Nội dung ghi âm</b>\n🎙️ <i>Nghe được:</i> {escape_tg_html(transcript)}\n\n"
        else:
            prefix = f"[Nội dung ghi âm]: {transcript}\n\n"

        raw_reply = str(out.get("reply") or "")
        raw_msg = str(out.get("message") or "")
        base = raw_reply or raw_msg
        out["reply"] = f"{prefix}{raw_reply}" if raw_reply else prefix.rstrip()
        out["message"] = f"{prefix}{raw_msg}" if raw_msg else (f"{prefix}{base}" if base else prefix.rstrip())
        out["transcript"] = transcript
        out["voice_route"] = voice_route
        return out

    def _route_voice_transcript(
        self,
        principal: Any,
        user_id: str | int,
        safe_transcript: str,
        *,
        owner_ids: set[str] | None,
        chat_id: str | int | None = None,
        message_thread_id: int | None = None,
    ) -> tuple[dict[str, Any], str]:
        from api.gateways.telegram_wizard import handle_wizard_voice_command, has_active_wizard

        st = get_web_memory_store()
        can_delivery = bool(principal.is_admin or principal.permissions.can_use_delivery)
        if can_delivery and has_active_wizard(user_id, st):
            wiz_cmd_res = handle_wizard_voice_command(
                self,
                user_id,
                safe_transcript,
                st,
                self.config.hmac_secret,
                is_admin=principal.is_admin,
                owner_ids=owner_ids,
                owner_id=principal.primary_owner_id,
            )
            if wiz_cmd_res is not None:
                return wiz_cmd_res, "wizard"
            return self.handle_incoming_text(
                user_id, safe_transcript, chat_id=chat_id, message_thread_id=message_thread_id
            ), "wizard"

        first_tok = safe_transcript.split()[0].lower() if safe_transcript.split() else ""
        can_sales = bool(principal.is_admin or principal.permissions.can_use_sales)
        if first_tok in ("/sales", "/tuvan", "/quote", "/baogia", "/hs", "/crm"):
            route = "sales_hs" if first_tok == "/hs" else "sales"
            return self.handle_incoming_text(
                user_id, safe_transcript, chat_id=chat_id, message_thread_id=message_thread_id
            ), route

        m_hs = re.match(
            r"^(?:tra(?:\s+cứu)?|quét|tìm)\s+mã\s+hs\b[:\s-]*(.+)$",
            safe_transcript,
            flags=re.IGNORECASE,
        )
        if m_hs and can_sales and m_hs.group(1).strip():
            return self.handle_incoming_text(
                user_id, f"/hs {m_hs.group(1).strip()}", chat_id=chat_id, message_thread_id=message_thread_id
            ), "sales_hs"

        m_quote = re.match(
            r"^(?:báo\s+giá|tạo\s+báo\s+giá|lập\s+báo\s+giá|quote)\s+(.+\|.+)$",
            safe_transcript,
            flags=re.IGNORECASE,
        )
        if m_quote:
            return self.handle_incoming_text(
                user_id, f"/quote {m_quote.group(1).strip()}", chat_id=chat_id, message_thread_id=message_thread_id
            ), "sales"

        return self.handle_incoming_text(
            user_id, safe_transcript, chat_id=chat_id, message_thread_id=message_thread_id
        ), "chat"

    def handle_incoming_voice(
        self,
        user_id: str | int,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/ogg",
        chat_id: str | int | None = None,
        message_thread_id: int | None = None,
    ) -> dict[str, Any]:
        """Voice-to-Action: Kiểm tra RBAC, kiểm định magic bytes ghi âm, phiên âm Gemini Audio, lọc SK-18 và định tuyến Chat/Wizard/Sales."""
        principal = self.get_user_principal(user_id)
        if principal is None:
            return {"allowed": False, "reply": "", "message": ""}

        tid = _normalize_thread_id(message_thread_id)
        session_id, _ = resolve_active_session(
            user_id,
            get_web_memory_store(),
            principal=principal,
            chat_id=chat_id,
            message_thread_id=tid,
        )
        owner_ids = None if principal.is_admin else set(principal.owner_keys)

        from api.gateways.telegram_media import check_telegram_prompt_injection, validate_voice_upload
        from api.gateways.telegram_ui import escape_tg_html

        val = validate_voice_upload(audio_bytes, mime_type=mime_type)
        if not val.get("ok"):
            err_txt = str(val.get("error") or "Tệp ghi âm không hợp lệ.")
            err_html = f"⛔ {escape_tg_html(err_txt)}"
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "transcript": "",
                "voice_route": "invalid",
                "reply": err_html,
                "message": err_html,
                "error": err_txt,
                "parse_mode": "HTML",
            }

        eff_mime = str(val.get("mime_type") or mime_type or "audio/ogg")
        transcript_raw = self._get_router().transcribe_audio_bytes(audio_bytes, mime_type=eff_mime)
        transcript = normalize_tcvn6909(str(transcript_raw or "")).strip()
        if not transcript:
            err_msg = "Không thể phiên âm đoạn ghi âm (hãy đảm bảo đã cấu hình GEMINI_API_KEY để dùng Gemini Audio)."
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "transcript": "",
                "voice_route": "empty",
                "reply": err_msg,
                "message": err_msg,
                "parse_mode": "HTML",
            }

        safe_ok, safe_transcript, block_reason = check_telegram_prompt_injection(transcript, for_rag_import=False)
        if not safe_ok:
            safe_block = escape_tg_html(block_reason)
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "transcript": transcript,
                "voice_route": "blocked",
                "reply": safe_block,
                "message": safe_block,
                "error": block_reason,
                "parse_mode": "HTML",
            }

        routed_res, voice_route = self._route_voice_transcript(
            principal,
            user_id,
            safe_transcript,
            owner_ids=owner_ids,
            chat_id=chat_id,
            message_thread_id=tid,
        )
        routed_res.setdefault("session_id", session_id)
        return self._format_voice_response(routed_res, transcript=transcript, voice_route=voice_route)

    def _extract_attachment_text(self, file_bytes: bytes, safe_leaf: str, suffix: str) -> tuple[str, str]:
        with tempfile.TemporaryDirectory(prefix="tg_doc_") as td:
            tmp_path = Path(td) / safe_leaf
            tmp_path.write_bytes(file_bytes)
            if suffix in (".md", ".txt"):
                return tmp_path.read_text(encoding="utf-8", errors="replace"), "telegram_markdown_direct"
            conv = convert_file_to_structured_markdown(tmp_path, router=self._get_router())
            return conv.markdown_body, conv.converter_engine

    def _import_attachment_to_rag(
        self,
        raw_text: str,
        safe_leaf: str,
        cap: str,
        engine: str,
        save_copy: bool,
    ) -> dict[str, Any]:
        import yaml

        kb_cfg = load_yaml_config("knowledge_buckets.yaml")
        valid_buckets = set(kb_cfg.get("buckets", {}).keys())
        norm = normalize_tcvn6909(raw_text).lstrip("\ufeff").strip()
        fm_meta: dict[str, Any] = {}
        body = norm
        m_fm = re.match(r"^(?:---+|—\s*-*)\s*\r?\n([\s\S]*?)\r?\n(?:---+|—\s*-*)\s*(?:\r?\n|$)([\s\S]*)$", norm)
        if m_fm:
            raw_y = m_fm.group(1).replace("\u201c", '"').replace("\u201d", '"').replace("\u2018", "'").replace("\u2019", "'")
            try:
                parsed = yaml.safe_load(raw_y)
                if isinstance(parsed, dict):
                    fm_meta = parsed
                    body = m_fm.group(2).strip()
            except Exception as exc:
                logger.debug("Bỏ qua YAML frontmatter không hợp lệ khi nạp file đính kèm gateway: %s", exc)

        parts = cap.split()
        toks = parts[1:] if cap.lower().startswith("/import") else parts
        explicit_bkt = next((t.strip() for t in toks if t.strip() in valid_buckets), "")
        fm_bkt = str(fm_meta.get("target_bucket") or fm_meta.get("bucket") or "").strip()
        bucket_id = explicit_bkt or (fm_bkt if fm_bkt in valid_buckets else classify_document_to_bucket(file_name=safe_leaf, text_preview=body[:2500]))

        doc_code = str(fm_meta.get("doc_code") or "").strip()
        source_name = f"{re.sub(r'[^0-9A-Za-zÀ-ỹ._-]+', '_', doc_code).strip('_')}.md" if doc_code else f"{Path(safe_leaf).stem}.md"
        meta = {**{k: v for k, v in fm_meta.items() if k not in ("bucket", "source_file")}, "converter_engine": engine, "ingested_via": "telegram_import"}

        if save_copy:
            bdir = PROJECT_ROOT / kb_cfg["buckets"][bucket_id]["source_dir"]
            bdir.mkdir(parents=True, exist_ok=True)
            (bdir / source_name).write_text(build_frontmatter_markdown(markdown_body=body, metadata=meta), encoding="utf-8")

        added = ingest_text_to_bucket(
            raw_text=body,
            source_name=source_name,
            bucket_id=bucket_id,
            extra_metadata=meta,
            router=self._get_router(),
        )
        return {
            "allowed": True,
            "imported": True,
            "bucket": bucket_id,
            "source_name": source_name,
            "chunks_added": added,
            "reply": f"Đã nạp thành công `{source_name}` vào kho `{bucket_id}` (+{added} chunks, đồng bộ FTS5 sẵn sàng tra cứu ngay!).",
        }

    _SUPPORTED_MEDIA_SUFFIXES = frozenset(
        {".md", ".docx", ".txt", ".xlsx", ".pdf", ".jpg", ".jpeg", ".png", ".webp"}
    )
    _IMAGE_SUFFIXES = frozenset({".jpg", ".jpeg", ".png", ".webp"})
    _MIME_TO_SUFFIX = {
        "image/jpeg": ".jpg",
        "image/jpg": ".jpg",
        "image/png": ".png",
        "image/webp": ".webp",
        "application/pdf": ".pdf",
        "text/markdown": ".md",
        "text/plain": ".txt",
    }
    _SUFFIX_TO_MIME = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".pdf": "application/pdf",
        ".md": "text/markdown",
        ".txt": "text/plain",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    }

    def _extract_image_text_with_vision(self, file_bytes: bytes, safe_leaf: str, *, caption: str = "") -> str:
        """Fallback trích xuất nội dung từ ảnh bằng `inspect_images` khi Tesseract MCP không khả dụng."""
        try:
            router = self._get_router()
            prompt = (
                "Hãy đọc toàn bộ chữ, bảng biểu, sơ đồ hoặc thông tin doanh nghiệp trong hình ảnh này "
                "bằng tiếng Việt chuẩn TCVN 6909:2001."
            )
            if caption:
                prompt = f"{prompt}\nYêu cầu của người dùng: {caption}"
            with tempfile.TemporaryDirectory(prefix="tg_img_vis_") as td:
                img_path = Path(td) / safe_leaf
                img_path.write_bytes(file_bytes)
                return str(router.inspect_images(prompt, [img_path]) or "").strip()
        except Exception as exc:
            logger.debug("Bỏ qua inspect_images fallback cho %s: %s", safe_leaf, exc)
            return ""

    @staticmethod
    def _is_sales_ocr_intent(caption: str, store: PersistentWebMemoryStore, user_id: str | int) -> bool:
        cap_low = normalize_tcvn6909(caption or "").strip().lower()
        if any(tok in cap_low for tok in ("/ocr", "/dkkd", "/sales", "/quote", "đkkd", "dkkd")):
            return True
        kv_flag = str(store.get_kv(f"tg_sales_await_ocr:{str(user_id).strip()}", "") or "").strip().lower()
        return kv_flag not in ("", "0", "false", "no")

    @classmethod
    def _resolve_media_leaf_and_mime(cls, file_name: str, mime_type: str) -> tuple[str, str, str]:
        safe_leaf = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", Path(file_name or "document.md").name).strip(". ") or "document.md"
        suffix = Path(safe_leaf).suffix.lower()
        eff_mime = (mime_type or "").strip().lower()
        if not suffix and eff_mime in cls._MIME_TO_SUFFIX:
            suffix = cls._MIME_TO_SUFFIX[eff_mime]
            safe_leaf = f"{safe_leaf}{suffix}"
        if not eff_mime:
            eff_mime = cls._SUFFIX_TO_MIME.get(suffix, "application/octet-stream")
        return safe_leaf, suffix, eff_mime

    def _handle_media_import(
        self,
        principal: Any,
        file_bytes: bytes,
        safe_leaf: str,
        suffix: str,
        cap: str,
        save_copy: bool,
    ) -> dict[str, Any]:
        if not principal.is_admin:
            return {
                "allowed": True,
                "imported": False,
                "reply": "⛔ Chức năng nạp tài liệu vào 7 Kho RAG (`/import` / Tab 3) chỉ dành cho Quản trị viên.",
            }
        try:
            raw_text, engine = self._extract_attachment_text(file_bytes, safe_leaf, suffix)
        except Exception as exc:
            logger.debug("Trích xuất tệp %s qua converter lỗi (%s), thử fallback:", safe_leaf, exc)
            raw_text, engine = "", "fallback"
        if not raw_text.strip() and suffix in self._IMAGE_SUFFIXES:
            raw_text = self._extract_image_text_with_vision(file_bytes, safe_leaf, caption=cap)
            engine = "vision_ocr"
        if not raw_text.strip():
            return {"allowed": True, "reply": f"Không trích xuất được nội dung chữ từ `{safe_leaf}`."}
        from api.gateways.telegram_media import check_telegram_prompt_injection

        safe_ok, safe_text, block_reason = check_telegram_prompt_injection(raw_text, for_rag_import=True)
        if not safe_ok:
            return {"allowed": True, "ok": False, "imported": False, "reply": block_reason, "error": block_reason}
        return self._import_attachment_to_rag(safe_text, safe_leaf, cap, engine, save_copy)

    def _handle_media_sales_ocr(
        self,
        principal: Any,
        user_id: str | int,
        session_id: str,
        file_bytes: bytes,
        safe_leaf: str,
        eff_mime: str,
        cap: str,
        st: PersistentWebMemoryStore,
    ) -> dict[str, Any]:
        if not principal.is_admin and not principal.permissions.can_use_sales:
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Tư vấn & Bán hàng (Sales).",
            }
        st.set_kv(f"tg_sales_await_ocr:{str(user_id).strip()}", "")
        try:
            from api.gateways.telegram_sales import handle_sales_media_intake

            return handle_sales_media_intake(
                principal,
                session_id,
                file_bytes,
                safe_leaf,
                mime_type=eff_mime,
                caption=cap,
                secret=self.config.hmac_secret,
                db=getattr(st, "db", None),
            )
        except ImportError:
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "reply": "⚠️ Module OCR Sales (`handle_sales_media_intake`) chưa sẵn sàng trong nhánh hiện tại.",
            }

    def _handle_media_chat_analysis(
        self,
        principal: Any,
        user_id: str | int,
        session_id: str,
        file_bytes: bytes,
        safe_leaf: str,
        suffix: str,
        cap: str,
        st: PersistentWebMemoryStore,
        owner_ids: set[str] | None,
        *,
        chat_id: str | int | None = None,
        message_thread_id: int | None = None,
    ) -> dict[str, Any]:
        tid = _normalize_thread_id(message_thread_id)
        if not principal.is_admin and not principal.permissions.can_use_chat:
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng Chat AI.",
            }
        try:
            raw_text, _ = self._extract_attachment_text(file_bytes, safe_leaf, suffix)
        except Exception as exc:
            logger.debug("Trích xuất tệp %s qua converter lỗi (%s), thử fallback:", safe_leaf, exc)
            raw_text = ""
        if not raw_text.strip() and suffix in self._IMAGE_SUFFIXES:
            raw_text = self._extract_image_text_with_vision(file_bytes, safe_leaf, caption=cap)
        if not raw_text.strip():
            return {"allowed": True, "reply": f"Không trích xuất được nội dung chữ từ `{safe_leaf}`."}
        from api.gateways.telegram_media import check_telegram_prompt_injection

        safe_ok, safe_raw, block_reason = check_telegram_prompt_injection(raw_text, for_rag_import=False)
        if not safe_ok:
            return {
                "allowed": True,
                "ok": False,
                "imported": False,
                "session_id": session_id,
                "reply": block_reason,
                "error": block_reason,
            }

        from api.gateways.telegram_ui import build_chat_next_step_buttons, get_selected_task, markdown_to_telegram_html

        st.ensure_session(session_id, owner_id=principal.canonical_owner_id)
        question = cap or f"Hãy tóm tắt ngắn gọn các ý chính trong tệp `{safe_leaf}` giúp tôi."
        combined_msg = f"{question}\n\n[Nội dung tệp đính kèm `{safe_leaf}`]:\n{normalize_tcvn6909(safe_raw)[:6000]}"
        res = _call_with_supported_kwargs(
            run_chat_with_memory,
            session_id=session_id,
            user_message=combined_msg,
            store=st,
            staging=self._get_staging(),
            router=self._router,
            user_role=principal.role,
            owner_id=principal.primary_owner_id,
            owner_ids=owner_ids,
            selected_task_id=get_selected_task(user_id, st),
            can_use_sales=bool(principal.is_admin or principal.permissions.can_use_sales),
            principal=principal,
            channel="telegram",
        )
        artifacts = res.get("artifacts", [])
        out_media: dict[str, Any] = {
            "allowed": True,
            "imported": False,
            "session_id": session_id,
            "reply": markdown_to_telegram_html(res["assistant_message"]["content"]),
            "parse_mode": "HTML",
            "tool_calls_used": res.get("tool_calls_used", []),
            "artifacts": artifacts,
            "buttons": _call_with_supported_kwargs(
                build_chat_next_step_buttons,
                user_id,
                artifacts=artifacts,
                tool_calls_used=res.get("tool_calls_used", []),
                reply_text=res["assistant_message"]["content"],
                store=st,
                secret=self.config.hmac_secret,
                is_admin=principal.is_admin,
                owner_ids=owner_ids,
                permissions=principal.permissions,
            ),
        }
        return attach_source_session_notice_if_switched(
            out_media,
            source_session_id=session_id,
            user_id=user_id,
            store=st,
            principal=principal,
            chat_id=chat_id,
            message_thread_id=tid,
            is_admin=principal.is_admin,
            owner_ids=owner_ids,
            owner_id=principal.canonical_owner_id,
        )

    def _validate_incoming_media_and_caption(
        self,
        user_id: str | int,
        file_bytes: bytes,
        file_name: str,
        mime_type: str,
        caption: str,
    ) -> tuple[bool, str, str, str, str, bool, dict[str, Any] | None]:
        if not file_bytes:
            return False, "", "", "", "", False, {"allowed": True, "reply": "Tệp gửi lên bị rỗng."}
        if len(file_bytes) > 20 * 1024 * 1024:
            return False, "", "", "", "", False, {"allowed": True, "reply": "Tệp vượt quá giới hạn 20 MB của Telegram Gateway."}
        safe_leaf, suffix, eff_mime = self._resolve_media_leaf_and_mime(file_name, mime_type)
        if suffix not in self._SUPPORTED_MEDIA_SUFFIXES:
            return (
                False,
                "",
                "",
                "",
                "",
                False,
                {
                    "allowed": True,
                    "reply": (
                        f"Chưa hỗ trợ định dạng `{suffix or 'unknown'}`. "
                        "Hãy gửi `.md`, `.docx`, `.txt`, `.xlsx`, `.pdf`, `.jpg`, `.jpeg`, `.png` hoặc `.webp`."
                    ),
                },
            )
        from api.gateways.telegram_media import check_telegram_prompt_injection, validate_media_upload

        val = validate_media_upload(file_bytes, filename=safe_leaf, mime_type=eff_mime)
        if not val.ok:
            return False, "", "", "", "", False, {"allowed": True, "ok": False, "imported": False, "reply": f"⛔ {val.error}", "error": val.error}
        cap = (caption or "").strip()
        cap_low = cap.lower()
        is_import = cap_low.startswith("/import") or ("nạp kho" in cap_low) or ("nap kho" in cap_low)
        if cap:
            cap_ok, cap_san, cap_err = check_telegram_prompt_injection(cap, for_rag_import=is_import)
            if not cap_ok:
                return False, "", "", "", "", False, {
                    "allowed": True,
                    "ok": False,
                    "imported": False,
                    "session_id": f"TG-{str(user_id).strip()}",
                    "reply": cap_err,
                    "error": cap_err,
                }
            cap = cap_san
        return True, safe_leaf, suffix, val.mime_type or eff_mime, cap, is_import, None

    def _handle_media_intake(
        self,
        user_id: str | int,
        file_bytes: bytes,
        file_name: str,
        *,
        caption: str = "",
        mime_type: str = "",
        save_copy: bool = True,
        store: PersistentWebMemoryStore | None = None,
        chat_id: str | int | None = None,
        message_thread_id: int | None = None,
    ) -> dict[str, Any]:
        principal = self.get_user_principal(user_id)
        if principal is None:
            return {"allowed": False, "reply": ""}
        ok_m, safe_leaf, suffix, eff_mime, cap, is_import, err_res = self._validate_incoming_media_and_caption(
            user_id, file_bytes, file_name, mime_type, caption
        )
        if not ok_m and err_res is not None:
            return err_res

        owner_ids = None if principal.is_admin else set(principal.owner_keys)
        st = store or get_web_memory_store()
        tid = _normalize_thread_id(message_thread_id)
        session_id, _ = resolve_active_session(
            user_id,
            st,
            principal=principal,
            chat_id=chat_id,
            message_thread_id=tid,
        )

        if is_import:
            return self._handle_media_import(principal, file_bytes, safe_leaf, suffix, cap, save_copy)
        if self._is_sales_ocr_intent(cap, st, user_id):
            return self._handle_media_sales_ocr(principal, user_id, session_id, file_bytes, safe_leaf, eff_mime, cap, st)

        from api.gateways.telegram_wizard import has_active_wizard

        if has_active_wizard(user_id, st):
            if not principal.is_admin and not principal.permissions.can_use_delivery:
                return {
                    "allowed": True,
                    "ok": False,
                    "session_id": session_id,
                    "reply": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng chức năng Sản xuất hồ sơ ISO (Delivery / Tab 2).",
                }
            from api.gateways.telegram_actions import handle_delivery_media_intake

            return handle_delivery_media_intake(
                self, user_id, file_bytes, safe_leaf, mime_type=eff_mime, caption=cap, store=st, owner_ids=owner_ids
            )

        return self._handle_media_chat_analysis(
            principal,
            user_id,
            session_id,
            file_bytes,
            safe_leaf,
            suffix,
            cap,
            st,
            owner_ids,
            chat_id=chat_id,
            message_thread_id=tid,
        )

    def handle_incoming_photo(
        self,
        user_id: str | int,
        photo_bytes: bytes,
        *,
        filename: str = "photo.jpg",
        mime_type: str = "image/jpeg",
        caption: str = "",
        store: PersistentWebMemoryStore | None = None,
        chat_id: str | int | None = None,
        message_thread_id: int | None = None,
    ) -> dict[str, Any]:
        """Xử lý ảnh gửi qua Telegram (`msg['photo']`), định tuyến Sales OCR / Delivery Wizard / Chat Vision."""
        return self._handle_media_intake(
            user_id,
            photo_bytes,
            filename,
            caption=caption,
            mime_type=mime_type,
            save_copy=False,
            store=store,
            chat_id=chat_id,
            message_thread_id=message_thread_id,
        )

    def handle_incoming_document(
        self,
        user_id: str | int,
        file_bytes: bytes,
        file_name: str,
        *,
        caption: str = "",
        mime_type: str = "",
        save_copy: bool = True,
        store: PersistentWebMemoryStore | None = None,
        chat_id: str | int | None = None,
        message_thread_id: int | None = None,
    ) -> dict[str, Any]:
        """Xử lý tệp đính kèm (.md/.docx/.txt/.xlsx/.pdf/.jpg/.jpeg/.png/.webp) gửi qua Telegram."""
        return self._handle_media_intake(
            user_id,
            file_bytes,
            file_name,
            caption=caption,
            mime_type=mime_type,
            save_copy=save_copy,
            store=store,
            chat_id=chat_id,
            message_thread_id=message_thread_id,
        )

    def _handle_hitl1_callback(
        self,
        principal: Any,
        user_id: str | int,
        entity_id: str,
        action: str,
        owner_ids: set[str] | None,
    ) -> dict[str, Any]:
        if not principal.is_admin and not principal.permissions.can_use_delivery:
            return {"ok": False, "error": "⛔ Tài khoản của bạn không có quyền thực thi kế hoạch HITL #1."}
        st_h = get_web_memory_store()
        if not st_h.can_access_task(entity_id, owner_ids):
            return {"ok": False, "error": "⛔ Bạn không có quyền thực thi kế hoạch HITL #1 của người dùng khác."}
        if action != "ok":
            return {
                "ok": True,
                "kind": "hitl_1",
                "entity_id": entity_id,
                "decision": "cancel",
                "message": f"Đã hủy thực thi kế hoạch HITL #1 `{entity_id}` theo yêu cầu của bạn.",
            }
        from api.gateways.telegram_ui import escape_tg_html, frame_box, set_selected_task
        from api.gateways.telegram_wizard import render_hitl2_result_card

        with _get_hitl1_lock(entity_id):
            loaded_ws = st_h.load_workflow_state_by_task(entity_id)
            ws_status = str((loaded_ws[1] or {}).get("status") or "").lower() if loaded_ws else ""
            if entity_id in self._executed_hitl1_tasks or ws_status == "completed":
                msg_dup = frame_box(
                    f"ĐÃ THỰC THI HITL #1 • {entity_id}",
                    [
                        f"Kế hoạch <code>{escape_tg_html(entity_id)}</code> đã được duyệt &amp; thực thi trước đó.",
                        "Hệ thống bỏ qua thao tác bấm trùng để tránh chạy lặp pipeline.",
                    ],
                )
                return {
                    "ok": True,
                    "kind": "hitl_1",
                    "entity_id": entity_id,
                    "decision": "approve",
                    "already_executed": True,
                    "message": msg_dup,
                    "reply": msg_dup,
                    "parse_mode": "HTML",
                }
            res = self._get_orchestrator().approve_and_execute(entity_id)
            if len(self._executed_hitl1_tasks) >= _HITL1_EXECUTED_MAX:
                self._executed_hitl1_tasks.clear()
            self._executed_hitl1_tasks.add(entity_id)
        set_selected_task(user_id, entity_id, st_h)
        card = render_hitl2_result_card(entity_id, res, self.config.hmac_secret, store=st_h)
        card["kind"] = "hitl_1"
        card["entity_id"] = entity_id
        card["decision"] = "approve"
        card["already_executed"] = False
        return card

    def handle_signed_callback(
        self,
        user_id: str | int,
        callback_data: str,
        *,
        now_ts: int | None = None,
        chat_id: str | int | None = None,
        message_thread_id: int | None = None,
    ) -> dict[str, Any]:
        """Xác thực Allowlist + chữ ký HMAC-SHA256 rồi thực thi lệnh duyệt HITL #1 hoặc Staging 7 ngày."""
        principal = self.get_user_principal(user_id)
        if principal is None:
            return {"ok": False, "error": "Người dùng không thuộc danh sách trắng (GATEWAY_ALLOWED_USER_IDS)."}
        owner_ids = None if principal.is_admin else set(principal.owner_keys)

        valid, payload, err = verify_callback_payload(
            callback_data,
            secret=self.config.hmac_secret,
            now_ts=now_ts,
        )
        if not valid:
            return {"ok": False, "error": err}

        kind = payload["kind"]
        entity_id = payload["entity_id"]
        action = payload["action"]
        tid = _normalize_thread_id(message_thread_id)

        if kind in {"m", "p", "d", "f", "r", "n", "w", "s", "c"}:
            if kind in {"p", "d", "f", "w"} and not principal.is_admin and not principal.permissions.can_use_delivery:
                return {"ok": False, "error": "⛔ Tài khoản của bạn không có quyền truy cập chức năng Sản xuất hồ sơ ISO (Delivery)."}
            if kind == "c" and not principal.is_admin and not principal.permissions.can_use_chat:
                return {"ok": False, "error": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng Chat AI."}
            if kind in {"s", "r"} and not principal.is_admin:
                return {"ok": False, "error": "⛔ Chỉ Quản trị viên mới được truy cập chức năng Nghiên cứu / SK-18 / Staging (Tab 3)."}
            from api.gateways.telegram_actions import handle_interactive_callback

            return handle_interactive_callback(
                self,
                user_id,
                kind,
                entity_id,
                action,
                is_admin=principal.is_admin,
                owner_ids=owner_ids,
                owner_id=principal.primary_owner_id,
                permissions=principal.permissions,
                principal=principal,
                chat_id=chat_id,
                message_thread_id=tid,
            )

        if kind == "q":
            if not principal.is_admin and not principal.permissions.can_use_sales:
                return {"ok": False, "error": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Tư vấn & Bán hàng (Sales)."}
            from api.gateways.telegram_sales import handle_sales_callback

            active_session_id, _ = resolve_active_session(
                user_id,
                get_web_memory_store(),
                principal=principal,
                chat_id=chat_id,
                message_thread_id=tid,
            )
            return handle_sales_callback(
                principal,
                active_session_id,
                entity_id,
                action,
                self.config.hmac_secret,
            )

        if kind == "h":
            return self._handle_hitl1_callback(principal, user_id, entity_id, action, owner_ids)

        return {"ok": False, "error": f"Loại callback '{kind}' không được hỗ trợ."}

    @abstractmethod
    async def send_text(
        self,
        chat_id: str,
        text: str,
        *,
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> bool:
        """Gửi tin nhắn kèm nút inline (nếu có) tới người dùng."""

    async def notify_staging_digest(self, digest: dict[str, Any]) -> int:
        """Đẩy bản tóm tắt các mục Staging sắp hết hạn <= 48h kèm nút duyệt HMAC tới toàn bộ user trong allowlist."""
        urgent = digest.get("expiring_soon_items") or []
        if not urgent:
            return 0

        sent_count = 0
        gov = digest.get("governor_summary") if isinstance(digest.get("governor_summary"), dict) else None
        gov_line = ""
        if gov and "governance_score" in gov:
            gov_line = (
                f"\n[SK-18: {gov.get('governance_score')}/100 • tự chặn {gov.get('rejected_count', 0)} "
                f"(poisoning: {gov.get('poisoning_blocked_count', 0)}) • khuyến nghị duyệt {gov.get('recommended_count', 0)}]"
            )
        for uid in self._admin_recipients():
            header = (
                f"[NHẮC DUYỆT STAGING 48H] Có {len(urgent)}/{digest.get('total_pending', len(urgent))} mục "
                f"trong Bộ nhớ tạm 7 ngày sắp hết hạn:{gov_line}"
            )
            await self.send_text(uid, header)
            for item in urgent[:8]:
                cid = str(item["candidate_id"])
                is_skill = item.get("entry_type") == "skill_patch"
                tag = "[SKILL PATCH]" if is_skill else f"[RAG: {item.get('suggested_bucket', '')}]"
                body = (
                    f"{tag} `{cid}` — {item['title']}\n"
                    f"Còn {item['hours_remaining']} giờ • Tin cậy {int(float(item['confidence_score']) * 100)}%\n"
                    f"{str(item.get('synthesized_content', ''))[:420]}"
                )
                ok_tok = sign_callback_payload("s", cid, "ok", secret=self.config.hmac_secret)
                no_tok = sign_callback_payload("s", cid, "no", secret=self.config.hmac_secret)
                buttons = [
                    [
                        {"text": "Duyệt vá Skill" if is_skill else "Lưu vào Kho RAG", "callback_data": ok_tok},
                        {"text": "Loại bỏ", "callback_data": no_tok},
                    ]
                ]
                if await self.send_text(uid, body, buttons=buttons):
                    sent_count += 1
        return sent_count

    async def notify_hitl1_plan(
        self,
        task_id: str,
        summary_vi: str,
        doc_count: int,
        *,
        target_user_id: str | None = None,
    ) -> int:
        """Gửi thông báo kế hoạch HITL #1 kèm nút [Duyệt chạy] / [Hủy] ký HMAC về điện thoại."""
        ok_tok = sign_callback_payload("h", task_id, "ok", secret=self.config.hmac_secret)
        no_tok = sign_callback_payload("h", task_id, "no", secret=self.config.hmac_secret)
        buttons = [
            [
                {"text": "Duyệt chạy xuất hồ sơ", "callback_data": ok_tok},
                {"text": "Hủy kế hoạch", "callback_data": no_tok},
            ]
        ]
        msg = f"[HITL #1 — `{task_id}`]\nSố tài liệu dự kiến: {doc_count}\n{summary_vi[:700]}"
        recipients = [str(target_user_id).strip()] if target_user_id else self._admin_recipients()
        sent = 0
        for uid in recipients:
            if await self.send_text(uid, msg, buttons=buttons):
                sent += 1
        return sent
