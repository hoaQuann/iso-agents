"""Telegram Messaging Gateway Adapter (thuần `httpx` — 0 dependency nặng, chạy mượt Long Polling ngay trên máy Local)."""

from __future__ import annotations

import asyncio
from datetime import datetime
import logging
import re
import traceback
from typing import Any

import httpx

from api.gateways.base_gateway import (
    BaseMessagingGateway,
    GatewayRuntimeConfig,
    _call_with_supported_kwargs,
    _normalize_thread_id,
    ensure_gateway_allowed_users,
    parse_allowed_user_ids,
    resolve_admin_user_ids,
    scope_key,
    sign_callback_payload,
    verify_callback_payload,
)
from src.core.settings import get_settings
from src.knowledge.persistent_store import get_web_memory_store

try:
    from api.gateways.telegram_media import (
        LiveProgressMessage,
        MediaGroupItem,
        TelegramMediaClient,
    )
except ImportError:  # pragma: no cover - isolated pre-merge fallback
    LiveProgressMessage = None  # type: ignore[assignment,misc]
    MediaGroupItem = None  # type: ignore[assignment,misc]
    TelegramMediaClient = None  # type: ignore[assignment,misc]

try:
    from api.gateways.telegram_ui import (
        _tg_utf16_len,
        resolve_telegram_webapp_url,
        split_telegram_html,
        strip_tg_html_safe,
    )
except ImportError:  # pragma: no cover - isolated pre-merge fallback
    _tg_utf16_len = None  # type: ignore[assignment]
    resolve_telegram_webapp_url = None  # type: ignore[assignment]
    split_telegram_html = None  # type: ignore[assignment]
    strip_tg_html_safe = None  # type: ignore[assignment]

logger = logging.getLogger("iso_agent.telegram_gateway")

TELEGRAM_API_ROOT = "https://api.telegram.org"
_OFFSET_KV_KEY = "telegram_polling_offset"
_TELEGRAM_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+", re.IGNORECASE)
_MAX_CONCURRENT_UPDATES = 4
_MAX_DOWNLOAD_FILE_BYTES = 20 * 1024 * 1024
_ANSWER_CB_TIMEOUT_SEC = 2.0
_MAX_INLINE_429_SLEEP_SEC = 5.0
_MAX_DEFERRED_429_SEC = 60.0


def _extract_adapter_retry_after(resp: Any, *, cap: float = _MAX_INLINE_429_SLEEP_SEC) -> float | None:
    if getattr(resp, "status_code", 0) != 429:
        return None
    try:
        params = (resp.json() or {}).get("parameters") or {}
        val = float(params.get("retry_after") or 1.0)
    except Exception:
        val = 1.0
    return min(cap, max(0.1, val))


async def _post_json_with_429_retry(client: Any, url: str, payload: dict[str, Any]) -> Any:
    resp = await client.post(url, json=payload)
    ra = _extract_adapter_retry_after(resp, cap=_MAX_INLINE_429_SLEEP_SEC)
    if ra is not None:
        await asyncio.sleep(ra)
        resp = await client.post(url, json=payload)
    return resp


def _plain_fallback_text(text: str) -> str:
    if strip_tg_html_safe is not None:
        return strip_tg_html_safe(text)
    return re.sub(r"<[^>]+>", "", str(text or ""))


def redact_telegram_token(text: Any) -> str:
    """Che mọi chuỗi `bot<id>:<token>` thành `bot[REDACTED]` để tránh lộ token trong log/tin nhắn."""
    if text is None:
        return ""
    raw = str(text)
    if not raw:
        return ""
    return _TELEGRAM_TOKEN_RE.sub("bot[REDACTED]", raw)


def _split_telegram_text(text: str, max_len: int = 3850) -> list[str]:
    """Tách văn bản dài thành nhiều phần <= `max_len` ký tự theo ranh giới đoạn/dòng sạch."""
    raw = (text or "").strip()
    if not raw:
        return []
    if len(raw) <= max_len:
        return [raw]
    chunks: list[str] = []
    remaining = raw
    while remaining:
        if len(remaining) <= max_len:
            chunks.append(remaining)
            break
        slice_part = remaining[:max_len]
        cut = slice_part.rfind("\n\n")
        if cut < int(max_len * 0.4):
            cut = slice_part.rfind("\n")
        if cut < int(max_len * 0.4):
            cut = slice_part.rfind(" ")
        if cut < 1:
            cut = max_len
        chunks.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
    return [c for c in chunks if c]


def _format_polling_error(exc: BaseException, *, now: datetime | None = None) -> str:
    """Định dạng lỗi Telegram Long Polling kèm timestamp, bóc sâu `__cause__` và che token `bot[REDACTED]`."""
    ts = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    etype = type(exc).__name__
    detail = redact_telegram_token(str(exc).strip())
    if not detail:
        seen: set[int] = {id(exc)}
        cur: BaseException | None = exc.__cause__ or exc.__context__
        deepest_distinct = ""
        for _ in range(8):
            if cur is None or id(cur) in seen:
                break
            seen.add(id(cur))
            ctype = type(cur).__name__
            c_detail = redact_telegram_token(str(cur).strip())
            if c_detail:
                detail = f"{ctype}: {c_detail}" if ctype != etype else c_detail
                break
            if ctype != etype:
                deepest_distinct = ctype
            cur = cur.__cause__ or cur.__context__
        if not detail and deepest_distinct:
            detail = deepest_distinct
    body = f"{etype}: {detail}" if detail else etype
    return f"[{ts}] {body}"


def _polling_backoff_seconds(consecutive_errors: int, *, base: float = 3.0, cap: float = 60.0) -> float:
    """Backoff lũy thừa có trần (3s -> 6s -> 12s -> 24s -> 48s -> 60s) để không spam log khi máy Sleep/mất mạng."""
    n = max(1, int(consecutive_errors))
    return float(min(cap, base * (2 ** min(n - 1, 5))))


class _TelegramTokenRedactingFilter(logging.Filter):
    """Che mọi `bot<id>:<token>` trong log mức thấp của thư viện `httpx`/`httpcore` (kể cả DEBUG)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            rendered = record.getMessage()
            redacted = redact_telegram_token(rendered)
            if redacted != rendered:
                record.msg = redacted
                record.args = ()
        except Exception:
            return True
        return True


def _ensure_http_client_log_redaction() -> None:
    for lname in ("httpx", "httpcore"):
        lg = logging.getLogger(lname)
        if not any(isinstance(flt, _TelegramTokenRedactingFilter) for flt in lg.filters):
            lg.addFilter(_TelegramTokenRedactingFilter())


class TelegramGatewayAdapter(BaseMessagingGateway):
    """Adapter Telegram gọi trực tiếp Bot API bằng `httpx.AsyncClient` hỗ trợ Text, Voice, Document (/import) & Inline HMAC Buttons."""

    def __init__(self, config: GatewayRuntimeConfig, **kwargs: Any) -> None:
        super().__init__(config, **kwargs)
        _ensure_http_client_log_redaction()
        self._poll_task: asyncio.Task[Any] | None = None
        self._stop_event = asyncio.Event()
        self._chat_locks: dict[str, asyncio.Lock] = {}
        self._update_semaphore: asyncio.Semaphore | None = None
        self._in_flight_tasks: set[asyncio.Task[Any]] = set()
        self._offset: int = self._load_persisted_offset()

    @staticmethod
    def _load_persisted_offset() -> int:
        try:
            raw = get_web_memory_store().get_kv(_OFFSET_KV_KEY, "0")
            return max(0, int(raw or "0"))
        except Exception:
            return 0

    @staticmethod
    def _save_persisted_offset(offset: int) -> None:
        try:
            get_web_memory_store().set_kv(_OFFSET_KV_KEY, str(max(0, int(offset))))
        except Exception as exc:
            logger.debug("Không lưu được Telegram offset=%s vào KV store: %s", offset, exc)

    def _get_chat_lock(self, chat_id: str, message_thread_id: int | None = None) -> asyncio.Lock:
        lock_key = scope_key(chat_id, message_thread_id)
        lock = self._chat_locks.get(lock_key)
        if lock is None:
            lock = asyncio.Lock()
            self._chat_locks[lock_key] = lock
        return lock

    @property
    def _api_base(self) -> str:
        return f"{TELEGRAM_API_ROOT}/bot{self.config.bot_token}"

    def _make_media_client(self) -> Any:
        if TelegramMediaClient is None:
            return None
        return TelegramMediaClient(
            self.config.bot_token,
            api_root=TELEGRAM_API_ROOT,
            timeout=30.0,
            client_factory=lambda t: httpx.AsyncClient(timeout=t),
        )

    @classmethod
    def from_settings(cls, **kwargs: Any) -> TelegramGatewayAdapter:
        """Khởi tạo từ `.env` với kiểm định Fail-Closed bắt buộc trên `GATEWAY_ALLOWED_USER_IDS` / `GATEWAY_ADMIN_USER_IDS`."""
        s = get_settings()
        allowed = ensure_gateway_allowed_users(s.gateway_allowed_user_ids, s.gateway_admin_user_ids)
        admins = resolve_admin_user_ids(s.gateway_admin_user_ids, allowed)
        allowed = allowed | admins
        token = (s.telegram_bot_token or "").strip()
        if not token:
            raise RuntimeError("Thiếu `TELEGRAM_BOT_TOKEN` trong `.env` khi bật `ENABLE_GATEWAY=true`.")
        secret = (s.gateway_hmac_secret or "").strip() or token[-24:]
        cfg = GatewayRuntimeConfig(
            enabled=True,
            bot_token=token,
            allowed_user_ids=allowed,
            admin_user_ids=admins,
            hmac_secret=secret,
        )
        return cls(cfg, **kwargs)

    @staticmethod
    def _is_group_chat_id(chat_id: str | int | None) -> bool:
        return str(chat_id or "").strip().startswith("-")

    @classmethod
    def _sanitize_inline_keyboard_for_chat(
        cls,
        chat_id: str | int | None,
        buttons: list[list[dict[str, Any]]] | None,
    ) -> list[list[dict[str, Any]]] | None:
        """Lọc bỏ nút `web_app` khi gửi tới group/supergroup (`chat_id < 0`) để tránh Telegram `400 BUTTON_TYPE_INVALID`."""
        if not buttons:
            return None
        is_group = cls._is_group_chat_id(chat_id)
        cleaned_rows: list[list[dict[str, Any]]] = []
        for row in buttons:
            if not isinstance(row, list):
                continue
            cleaned_row = [
                btn
                for btn in row
                if isinstance(btn, dict) and not (is_group and "web_app" in btn)
            ]
            if cleaned_row:
                cleaned_rows.append(cleaned_row)
        return cleaned_rows or None

    @classmethod
    def _build_reply_markup(
        cls,
        chat_id: str | int | None,
        buttons: list[list[dict[str, Any]]] | None,
    ) -> dict[str, Any] | None:
        sanitized = cls._sanitize_inline_keyboard_for_chat(chat_id, buttons)
        return {"inline_keyboard": sanitized} if sanitized else None

    async def send_text(
        self,
        chat_id: str,
        text: str,
        *,
        buttons: list[list[dict[str, Any]]] | None = None,
        parse_mode: str | None = None,
        message_thread_id: int | None = None,
    ) -> bool:
        if not self.config.bot_token:
            return False
        if parse_mode == "HTML" and split_telegram_html is not None:
            parts = split_telegram_html(text or "", max_len=3900)
        else:
            parts = _split_telegram_text(text or "", max_len=3850)
        if not parts:
            return True
        tid = _normalize_thread_id(message_thread_id)
        markup = self._build_reply_markup(chat_id, buttons)
        all_ok = True
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                for idx, part in enumerate(parts):
                    payload: dict[str, Any] = {
                        "chat_id": str(chat_id),
                        "text": part,
                    }
                    if tid is not None:
                        payload["message_thread_id"] = tid
                    if parse_mode:
                        payload["parse_mode"] = parse_mode
                    if markup and idx == len(parts) - 1:
                        payload["reply_markup"] = markup
                    resp = await _post_json_with_429_retry(client, f"{self._api_base}/sendMessage", payload)
                    if resp.status_code == 400 and parse_mode:
                        plain_payload: dict[str, Any] = {
                            "chat_id": str(chat_id),
                            "text": _plain_fallback_text(part)[:4096],
                        }
                        if tid is not None:
                            plain_payload["message_thread_id"] = tid
                        if "reply_markup" in payload:
                            plain_payload["reply_markup"] = payload["reply_markup"]
                        resp = await _post_json_with_429_retry(client, f"{self._api_base}/sendMessage", plain_payload)
                    if resp.status_code != 200:
                        all_ok = False
                        logger.warning(
                            "Telegram sendMessage HTTP %s: %s",
                            resp.status_code,
                            redact_telegram_token(resp.text[:240]),
                        )
            return all_ok
        except Exception as exc:
            logger.warning("Telegram sendMessage failed: %s", redact_telegram_token(exc))
            return False

    async def _call_send_text(
        self,
        chat_id: str,
        text: str,
        *,
        buttons: list[list[dict[str, Any]]] | None = None,
        parse_mode: str | None = None,
        message_thread_id: int | None = None,
    ) -> bool:
        tid = _normalize_thread_id(message_thread_id)
        kwargs: dict[str, Any] = {}
        if buttons is not None:
            kwargs["buttons"] = buttons
        if parse_mode is not None:
            kwargs["parse_mode"] = parse_mode
        if tid is not None:
            kwargs["message_thread_id"] = tid
        return await _call_with_supported_kwargs(self.send_text, chat_id, text, **kwargs)

    async def _call_send_photo(
        self,
        chat_id: str,
        fname: str,
        raw_bytes: bytes,
        caption: str = "",
        *,
        message_thread_id: int | None = None,
    ) -> bool:
        tid = _normalize_thread_id(message_thread_id)
        kwargs: dict[str, Any] = {"caption": caption}
        if tid is not None:
            kwargs["message_thread_id"] = tid
        return await _call_with_supported_kwargs(self.send_photo, chat_id, fname, raw_bytes, **kwargs)

    async def _call_send_document(
        self,
        chat_id: str,
        fname: str,
        raw_bytes: bytes,
        caption: str = "",
        *,
        message_thread_id: int | None = None,
    ) -> bool:
        tid = _normalize_thread_id(message_thread_id)
        kwargs: dict[str, Any] = {"caption": caption}
        if tid is not None:
            kwargs["message_thread_id"] = tid
        return await _call_with_supported_kwargs(self.send_document, chat_id, fname, raw_bytes, **kwargs)

    @staticmethod
    async def _call_media(fn: Any, *args: Any, message_thread_id: int | None = None, **kwargs: Any) -> Any:
        tid = _normalize_thread_id(message_thread_id)
        if tid is not None:
            return await _call_with_supported_kwargs(fn, *args, **kwargs, message_thread_id=tid)
        return await fn(*args, **kwargs)

    async def edit_message_text(
        self,
        chat_id: str,
        message_id: int,
        text: str,
        *,
        buttons: list[list[dict[str, Any]]] | None = None,
        parse_mode: str | None = None,
        message_thread_id: int | None = None,
    ) -> bool:
        raw_text = text or ""
        too_long = (_tg_utf16_len(raw_text) > 4096) if _tg_utf16_len is not None else (len(raw_text) > 3850)
        if not self.config.bot_token or not message_id or too_long:
            return await self._call_send_text(
                chat_id, text, buttons=buttons, parse_mode=parse_mode, message_thread_id=message_thread_id
            )
        markup = self._build_reply_markup(chat_id, buttons)
        payload: dict[str, Any] = {
            "chat_id": str(chat_id),
            "message_id": int(message_id),
            "text": text,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if markup:
            payload["reply_markup"] = markup
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await _post_json_with_429_retry(client, f"{self._api_base}/editMessageText", payload)
                if resp.status_code == 200:
                    return True
                if resp.status_code == 400 and "message is not modified" in resp.text.lower():
                    return True
                if resp.status_code == 400 and parse_mode:
                    fallback = {
                        "chat_id": str(chat_id),
                        "message_id": int(message_id),
                        "text": _plain_fallback_text(text)[:4096],
                    }
                    if markup:
                        fallback["reply_markup"] = markup
                    resp2 = await _post_json_with_429_retry(client, f"{self._api_base}/editMessageText", fallback)
                    if resp2.status_code == 200 or (resp2.status_code == 400 and "message is not modified" in resp2.text.lower()):
                        return True
        except Exception as exc:
            logger.debug("Telegram editMessageText fallback sang send_text: %s", redact_telegram_token(exc))
        return await self._call_send_text(
            chat_id, text, buttons=buttons, parse_mode=parse_mode, message_thread_id=message_thread_id
        )

    async def _register_bot_commands(self) -> None:
        if not self.config.bot_token:
            return
        commands = [
            {"command": "menu", "description": "Bảng điều khiển tương tác & Kho hồ sơ"},
            {"command": "new", "description": "Tạo phiên trò chuyện mới sạch ngữ cảnh"},
            {"command": "sessions", "description": "Quản lý & chuyển đổi phiên chat (Web ↔ Telegram)"},
            {"command": "build", "description": "Xây dựng bộ hồ sơ ISO & Biểu mẫu (HITL #1→#3)"},
            {"command": "projects", "description": "Chọn bộ hồ sơ (Công ty · Thời gian · Hệ thống)"},
            {"command": "forms", "description": "Duyệt & xuất biểu mẫu vận hành HITL #3"},
            {"command": "sales", "description": "Tư vấn & Bán hàng ISO (Sales Multi-Agent)"},
            {"command": "quote", "description": "Báo giá nhanh 2 phương án ISO/VietGAP"},
            {"command": "hs", "description": "Tra cứu mã HS / VSIC / IAF EA"},
            {"command": "crm", "description": "Danh sách phiên Sales & duyệt chiết khấu"},
            {"command": "nangluc", "description": "Tra cứu năng lực đa tổ chức (ISSQ/Đối tác)"},
            {"command": "sosanhgia", "description": "So sánh giá 4 nhóm dịch vụ đa tổ chức"},
            {"command": "tailieu", "description": "AI Knowledge Hub kèm tóm tắt & link Drive"},
            {"command": "khachhang", "description": "CRM khách hàng & thư mục 2 tầng"},
            {"command": "research", "description": "Giám sát & chạy Nghiên cứu tự học"},
            {"command": "stats", "description": "Thống kê 7 Kho Tri Thức RAG & SK-17"},
            {"command": "digest", "description": "Duyệt hàng chờ tự học (Staging 7 ngày)"},
            {"command": "memory", "description": "Xem hoặc xóa trí nhớ dài hạn"},
            {"command": "cancel", "description": "Hủy quy trình nhập liệu đang dở"},
            {"command": "help", "description": "Hướng dẫn sử dụng bot"},
        ]
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(f"{self._api_base}/setMyCommands", json={"commands": commands})
                webapp_url = resolve_telegram_webapp_url() if resolve_telegram_webapp_url is not None else ""
                if webapp_url:
                    try:
                        await client.post(
                            f"{self._api_base}/setChatMenuButton",
                            json={
                                "menu_button": {
                                    "type": "web_app",
                                    "text": "Mini App",
                                    "web_app": {"url": webapp_url},
                                }
                            },
                        )
                    except Exception as menu_exc:
                        logger.debug("Bỏ qua đăng ký Telegram setChatMenuButton: %s", redact_telegram_token(menu_exc))
        except Exception as exc:
            logger.debug("Bỏ qua đăng ký Telegram setMyCommands: %s", redact_telegram_token(exc))

    async def send_document(
        self,
        chat_id: str,
        filename: str,
        file_bytes: bytes,
        caption: str = "",
        *,
        message_thread_id: int | None = None,
    ) -> bool:
        """Gửi tệp .docx hoặc tài liệu đính kèm qua Telegram Bot API `/sendDocument`."""
        if not self.config.bot_token or not file_bytes:
            return False
        tid = _normalize_thread_id(message_thread_id)
        try:
            async with httpx.AsyncClient(timeout=35.0) as client:
                data: dict[str, str] = {"chat_id": str(chat_id)}
                if tid is not None:
                    data["message_thread_id"] = str(tid)
                if caption:
                    data["caption"] = caption[:950]
                resp = await client.post(
                    f"{self._api_base}/sendDocument",
                    data=data,
                    files={"document": (filename, file_bytes)},
                )
                if resp.status_code != 200:
                    logger.warning(
                        "Telegram sendDocument HTTP %s: %s",
                        resp.status_code,
                        redact_telegram_token(resp.text[:240]),
                    )
                return resp.status_code == 200
        except Exception as exc:
            logger.warning("Telegram sendDocument failed: %s", redact_telegram_token(exc))
            return False

    async def send_photo(
        self,
        chat_id: str,
        filename: str,
        photo_bytes: bytes,
        caption: str = "",
        *,
        message_thread_id: int | None = None,
    ) -> bool:
        """Gửi ảnh biểu đồ PNG qua Telegram Bot API `/sendPhoto`."""
        if not self.config.bot_token or not photo_bytes:
            return False
        tid = _normalize_thread_id(message_thread_id)
        low_name = str(filename or "").lower()
        img_mime = "image/jpeg" if low_name.endswith((".jpg", ".jpeg")) else ("image/webp" if low_name.endswith(".webp") else "image/png")
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                data: dict[str, str] = {"chat_id": str(chat_id)}
                if tid is not None:
                    data["message_thread_id"] = str(tid)
                if caption:
                    data["caption"] = caption[:950]
                resp = await client.post(
                    f"{self._api_base}/sendPhoto",
                    data=data,
                    files={"photo": (filename, photo_bytes, img_mime)},
                )
                if resp.status_code != 200:
                    logger.warning(
                        "Telegram sendPhoto HTTP %s: %s",
                        resp.status_code,
                        redact_telegram_token(resp.text[:240]),
                    )
                return resp.status_code == 200
        except Exception as exc:
            logger.warning("Telegram sendPhoto failed: %s", redact_telegram_token(exc))
            return False

    async def _dispatch_chat_artifacts(
        self,
        chat_id: str,
        artifacts: list[dict[str, Any]] | None,
        *,
        message_thread_id: int | None = None,
    ) -> None:
        if not artifacts:
            return
        store = get_web_memory_store()
        media = self._make_media_client()
        for art in artifacts[:4]:
            aid = str(art.get("artifact_id") or "").strip()
            if not aid:
                continue
            rec = await asyncio.to_thread(store.get_chat_artifact, aid)
            if not rec:
                continue
            raw = bytes(rec.get("artifact_bytes") or b"")
            if not raw:
                continue
            fname = str(rec.get("filename") or f"{aid}.bin")
            title = redact_telegram_token(str(rec.get("title") or fname))
            is_photo = rec.get("kind") == "chart_png"
            action = "upload_photo" if is_photo else "upload_document"
            if media is not None:
                await self._call_media(media.send_chat_action, chat_id, action, message_thread_id=message_thread_id)
                if is_photo:
                    await self._call_media(
                        media.send_photo,
                        chat_id,
                        raw,
                        filename=fname,
                        caption=f"Biểu đồ: {title}",
                        parse_mode="HTML",
                        message_thread_id=message_thread_id,
                    )
                else:
                    await self._call_media(
                        media.send_document,
                        chat_id,
                        raw,
                        filename=fname,
                        caption=f"Tài liệu Word: {title}",
                        parse_mode=None,
                        message_thread_id=message_thread_id,
                    )
            else:
                await self._send_chat_action(chat_id, action, message_thread_id=message_thread_id)
                if is_photo:
                    await self._call_send_photo(
                        chat_id, fname, raw, caption=f"Biểu đồ: {title}", message_thread_id=message_thread_id
                    )
                else:
                    await self._call_send_document(
                        chat_id, fname, raw, caption=f"Tài liệu Word: {title}", message_thread_id=message_thread_id
                    )

    async def _send_chat_action(
        self,
        chat_id: str,
        action: str = "typing",
        *,
        message_thread_id: int | None = None,
    ) -> None:
        """Gửi trạng thái 'typing...' tức thì để người dùng biết bot đã nhận tin và đang suy luận."""
        if not self.config.bot_token:
            return
        tid = _normalize_thread_id(message_thread_id)
        payload: dict[str, Any] = {"chat_id": str(chat_id), "action": action}
        if tid is not None:
            payload["message_thread_id"] = tid
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                await client.post(
                    f"{self._api_base}/sendChatAction",
                    json=payload,
                )
        except Exception as exc:
            logger.debug("Bỏ qua lỗi gửi Telegram sendChatAction(%s): %s", action, redact_telegram_token(exc))

    async def _typing_keepalive(
        self,
        chat_id: str,
        stop_event: asyncio.Event,
        action: str = "typing",
        *,
        message_thread_id: int | None = None,
    ) -> None:
        """Duy trì trạng thái 'typing...' mỗi 4.5 giây trong suốt thời gian LLM đang xử lý."""
        while not stop_event.is_set():
            await self._send_chat_action(chat_id, action=action, message_thread_id=message_thread_id)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=4.5)
            except asyncio.TimeoutError:
                continue

    async def _answer_callback_query(self, callback_query_id: str, text: str) -> None:
        if not self.config.bot_token or not callback_query_id:
            return
        try:
            async with httpx.AsyncClient(timeout=_ANSWER_CB_TIMEOUT_SEC) as client:
                await client.post(
                    f"{self._api_base}/answerCallbackQuery",
                    json={"callback_query_id": callback_query_id, "text": text[:190]},
                )
        except Exception as exc:
            logger.debug("Bỏ qua lỗi Telegram answerCallbackQuery: %s", redact_telegram_token(exc))

    async def _download_telegram_file(self, file_id: str) -> bytes:
        async with httpx.AsyncClient(timeout=30.0) as client:
            info_resp = await client.get(f"{self._api_base}/getFile", params={"file_id": file_id})
            info_resp.raise_for_status()
            file_info = info_resp.json().get("result") or {}
            info_size = int(file_info.get("file_size") or 0)
            if info_size > _MAX_DOWNLOAD_FILE_BYTES:
                raise ValueError("Tệp vượt quá giới hạn an toàn 20 MB của Telegram Gateway (đã từ chối trước khi tải).")
            file_path = str(file_info.get("file_path") or "")
            if not file_path:
                return b""
            url = f"{TELEGRAM_API_ROOT}/file/bot{self.config.bot_token}/{file_path}"
            buf = bytearray()
            async with client.stream("GET", url) as dl_resp:
                dl_resp.raise_for_status()
                async for chunk in dl_resp.aiter_bytes(65536):
                    buf.extend(chunk)
                    if len(buf) > _MAX_DOWNLOAD_FILE_BYTES:
                        raise ValueError("Tệp vượt quá giới hạn an toàn 20 MB trong lúc tải (đã ngắt stream).")
            return bytes(buf)

    def _safe_signed_btn(self, text: str, kind: str, entity_id: str, action: str) -> dict[str, str] | None:
        if not (self.config.hmac_secret or "").strip():
            return None
        try:
            tok = sign_callback_payload(kind, entity_id, action, secret=self.config.hmac_secret)
        except ValueError as exc:
            logger.debug("Bỏ qua nút callback vượt 64 bytes (%s:%s:%s): %s", kind, entity_id, action, exc)
            return None
        return {"text": text, "callback_data": tok}

    def _combine_reply_buttons(self, res: dict[str, Any]) -> list[list[dict[str, str]]] | None:
        rows: list[list[dict[str, str]]] = []
        h1 = res.get("hitl_1_proposal")
        if isinstance(h1, dict) and h1.get("task_id"):
            tid = str(h1["task_id"])
            h_row = [
                btn
                for btn in (
                    self._safe_signed_btn("✅ Duyệt chạy xuất hồ sơ", "h", tid, "ok"),
                    self._safe_signed_btn("❌ Hủy kế hoạch", "h", tid, "no"),
                )
                if isinstance(btn, dict)
            ]
            if h_row:
                rows.append(h_row)
        extra = res.get("buttons")
        if isinstance(extra, list):
            for r in extra:
                if isinstance(r, list):
                    cleaned = [b for b in r if isinstance(b, dict)]
                    if cleaned:
                        rows.append(cleaned)
        return rows or None

    async def _send_digest_cards(
        self,
        chat_id: str,
        digest: dict[str, Any],
        summary_text: str,
        *,
        message_thread_id: int | None = None,
    ) -> None:
        await self._call_send_text(chat_id, summary_text, message_thread_id=message_thread_id)
        for it in (digest.get("items") or [])[:6]:
            cid = str(it["candidate_id"])
            is_skill = it.get("entry_type") == "skill_patch"
            row = [
                btn
                for btn in (
                    self._safe_signed_btn("Duyệt vá Skill" if is_skill else "Lưu vào Kho RAG", "s", cid, "ok"),
                    self._safe_signed_btn("Loại bỏ", "s", cid, "no"),
                )
                if isinstance(btn, dict)
            ]
            await self._call_send_text(
                chat_id,
                f"`{cid}` — {it['title']}\n{str(it.get('synthesized_content', ''))[:350]}",
                buttons=[row] if row else None,
                message_thread_id=message_thread_id,
            )

    async def _send_html_safe(
        self,
        chat_id: str,
        text: str,
        *,
        buttons: list[list[dict[str, Any]]] | None = None,
        parse_mode: str | None = "HTML",
        media: Any = None,
        message_thread_id: int | None = None,
    ) -> None:
        safe_buttons = self._sanitize_inline_keyboard_for_chat(chat_id, buttons)
        if media is not None:
            await self._call_media(
                media.send_message,
                chat_id,
                text,
                parse_mode=parse_mode,
                buttons=safe_buttons,
                message_thread_id=message_thread_id,
            )
            return
        if parse_mode:
            try:
                await self._call_send_text(
                    chat_id,
                    text,
                    buttons=safe_buttons,
                    parse_mode=parse_mode,
                    message_thread_id=message_thread_id,
                )
                return
            except TypeError as exc:
                logger.debug("send_text fallback without parse_mode: %s", exc)
        await self._call_send_text(chat_id, text, buttons=safe_buttons, message_thread_id=message_thread_id)

    async def _send_photo_bytes(
        self,
        chat_id: str,
        fname: str,
        raw_bytes: bytes,
        caption: str,
        *,
        media: Any = None,
        message_thread_id: int | None = None,
    ) -> None:
        if not raw_bytes:
            return
        if media is not None:
            await self._call_media(
                media.send_photo,
                chat_id,
                raw_bytes,
                filename=fname,
                caption=caption,
                parse_mode="HTML",
                message_thread_id=message_thread_id,
            )
        else:
            await self._call_send_photo(
                chat_id,
                fname,
                raw_bytes,
                caption=_plain_fallback_text(caption)[:950],
                message_thread_id=message_thread_id,
            )

    async def _deliver_single_photo_item(
        self,
        chat_id: str,
        p_item: Any,
        *,
        body: str,
        media: Any,
        message_thread_id: int | None = None,
    ) -> None:
        if hasattr(p_item, "png_bytes") and hasattr(p_item, "fallback_html"):
            raw_bytes = bytes(getattr(p_item, "png_bytes", None) or b"")
            fname = str(getattr(p_item, "filename", "") or "card.png")
            cap = redact_telegram_token(str(getattr(p_item, "caption_html", "") or ""))
            fb = redact_telegram_token(str(getattr(p_item, "fallback_html", "") or ""))
        elif isinstance(p_item, (tuple, list)) and len(p_item) >= 2:
            raw_bytes = bytes(p_item[1] or b"")
            fname = str(p_item[0] or "photo.png")
            cap = redact_telegram_token(str(p_item[2] if len(p_item) > 2 and p_item[2] is not None else ""))
            fb = ""
        elif isinstance(p_item, dict):
            raw_bytes = bytes(p_item.get("png_bytes") or p_item.get("photo_bytes") or b"")
            fname = str(p_item.get("filename") or "photo.png")
            cap = redact_telegram_token(str(p_item.get("caption_html") or p_item.get("caption") or ""))
            fb = redact_telegram_token(str(p_item.get("fallback_html") or ""))
        else:
            return

        if raw_bytes:
            await self._send_photo_bytes(
                chat_id, fname, raw_bytes, cap, media=media, message_thread_id=message_thread_id
            )
        elif fb and fb.strip() != body.strip():
            await self._send_html_safe(
                chat_id, fb, parse_mode="HTML", media=media, message_thread_id=message_thread_id
            )

    def _schedule_deferred_send(
        self,
        chat_id: str,
        text: str,
        *,
        delay_sec: float,
        buttons: list[list[dict[str, str]]] | None = None,
        parse_mode: str | None = None,
        message_thread_id: int | None = None,
    ) -> None:
        wait_s = min(_MAX_DEFERRED_429_SEC, max(0.5, float(delay_sec)))

        async def _deferred() -> None:
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_s)
                return
            except asyncio.TimeoutError:
                logger.debug("Hết thời gian chờ retry_after (%.2fs) cho chat %s — gửi deferred 429.", wait_s, chat_id)
            try:
                await self._call_send_text(
                    chat_id,
                    text,
                    buttons=buttons,
                    parse_mode=parse_mode,
                    message_thread_id=message_thread_id,
                )
            except Exception as exc:
                logger.warning("Deferred 429 delivery lỗi cho chat %s: %s", chat_id, redact_telegram_token(exc))

        task = asyncio.create_task(_deferred())
        self._in_flight_tasks.add(task)
        task.add_done_callback(self._in_flight_tasks.discard)

    async def _finish_progress_or_deliver(
        self,
        chat_id: str,
        progress_msg: Any,
        text: str,
        *,
        buttons: list[list[dict[str, str]]] | None = None,
        parse_mode: str | None = None,
        message_thread_id: int | None = None,
    ) -> None:
        fin_res = await progress_msg.finish(text, buttons=buttons)
        if getattr(fin_res, "ok", True):
            return
        if int(getattr(fin_res, "status_code", 0) or 0) == 429:
            ra = float(getattr(fin_res, "retry_after", None) or 1.0)
            self._schedule_deferred_send(
                chat_id,
                text,
                delay_sec=ra,
                buttons=buttons,
                parse_mode=parse_mode,
                message_thread_id=message_thread_id,
            )
            return
        await self._call_send_text(
            chat_id, text, buttons=buttons, parse_mode=parse_mode, message_thread_id=message_thread_id
        )

    async def _deliver_text_body(
        self,
        chat_id: str,
        res: dict[str, Any],
        *,
        edit_message_id: int | None,
        progress_msg: Any,
        message_thread_id: int | None = None,
    ) -> str:
        body = redact_telegram_token(str(res.get("message") or res.get("reply") or ""))
        buttons = self._sanitize_inline_keyboard_for_chat(chat_id, self._combine_reply_buttons(res))
        parse_mode = res.get("parse_mode")
        has_prog = progress_msg is not None and getattr(progress_msg, "message_id", None) is not None
        if not body:
            if has_prog:
                await self._finish_progress_or_deliver(
                    chat_id,
                    progress_msg,
                    "✅ Hoàn tất! Đang gửi nội dung bên dưới:",
                    parse_mode="HTML",
                    message_thread_id=message_thread_id,
                )
            return ""
        body_u16 = _tg_utf16_len(body) if _tg_utf16_len is not None else len(body)
        if has_prog and body_u16 <= 4096 and parse_mode in (None, "HTML"):
            await self._finish_progress_or_deliver(
                chat_id,
                progress_msg,
                body,
                buttons=buttons,
                parse_mode=parse_mode,
                message_thread_id=message_thread_id,
            )
            return body
        if has_prog:
            await self._finish_progress_or_deliver(
                chat_id,
                progress_msg,
                "✅ Hoàn tất! Đang gửi kết quả chi tiết bên dưới:",
                parse_mode="HTML",
                message_thread_id=message_thread_id,
            )
        if res.get("edit_message") and edit_message_id:
            tid = _normalize_thread_id(message_thread_id)
            edit_kw: dict[str, Any] = {"buttons": buttons, "parse_mode": parse_mode}
            if tid is not None:
                edit_kw["message_thread_id"] = tid
            await _call_with_supported_kwargs(self.edit_message_text, chat_id, edit_message_id, body, **edit_kw)
            return body
        await self._send_html_safe(
            chat_id, body, buttons=buttons, parse_mode=parse_mode, message_thread_id=message_thread_id
        )
        return body

    async def _deliver_photos(
        self,
        chat_id: str,
        photos: list[Any],
        *,
        body: str,
        media: Any,
        message_thread_id: int | None = None,
    ) -> None:
        if not photos:
            return
        if media is not None:
            await self._call_media(media.send_chat_action, chat_id, "upload_photo", message_thread_id=message_thread_id)
        else:
            await self._send_chat_action(chat_id, "upload_photo", message_thread_id=message_thread_id)
        for p_item in photos:
            await self._deliver_single_photo_item(
                chat_id, p_item, body=body, media=media, message_thread_id=message_thread_id
            )

    async def _deliver_media_group(
        self,
        chat_id: str,
        items: list[Any],
        *,
        media: Any,
        message_thread_id: int | None = None,
    ) -> None:
        capped = list(items)[:5]
        if not capped:
            return
        if media is not None:
            await self._call_media(media.send_chat_action, chat_id, "upload_photo", message_thread_id=message_thread_id)
        else:
            await self._send_chat_action(chat_id, "upload_photo", message_thread_id=message_thread_id)
        if media is not None and MediaGroupItem is not None:
            norm: list[Any] = []
            for mg in capped:
                if isinstance(mg, MediaGroupItem) or (hasattr(mg, "photo_bytes") and hasattr(mg, "filename")):
                    norm.append(mg)
                elif isinstance(mg, (tuple, list)) and len(mg) >= 2:
                    cap = redact_telegram_token(str(mg[2] if len(mg) > 2 and mg[2] is not None else ""))
                    norm.append(MediaGroupItem(filename=str(mg[0] or "photo.png"), photo_bytes=bytes(mg[1] or b""), caption=cap))
                elif isinstance(mg, dict) and mg.get("photo_bytes"):
                    norm.append(MediaGroupItem(filename=str(mg.get("filename") or "photo.png"), photo_bytes=bytes(mg["photo_bytes"]), caption=redact_telegram_token(str(mg.get("caption") or ""))))
            if norm:
                await self._call_media(
                    media.send_media_group, chat_id, norm[:5], max_items=5, message_thread_id=message_thread_id
                )
            return
        for mg in capped:
            raw = bytes(getattr(mg, "photo_bytes", b"") or (mg[1] if isinstance(mg, (tuple, list)) and len(mg) >= 2 else b""))
            fname = str(getattr(mg, "filename", "") or (mg[0] if isinstance(mg, (tuple, list)) and mg else "photo.png"))
            cap = redact_telegram_token(str(getattr(mg, "caption", "") or (mg[2] if isinstance(mg, (tuple, list)) and len(mg) > 2 else "")))
            await self._send_photo_bytes(chat_id, fname, raw, cap, media=None, message_thread_id=message_thread_id)

    async def _deliver_documents(
        self,
        chat_id: str,
        docs: list[Any],
        *,
        media: Any,
        message_thread_id: int | None = None,
    ) -> None:
        if not docs:
            return
        if media is not None:
            await self._call_media(media.send_chat_action, chat_id, "upload_document", message_thread_id=message_thread_id)
        else:
            await self._send_chat_action(chat_id, "upload_document", message_thread_id=message_thread_id)
        for fname, raw_bytes, cap in docs:
            safe_cap = redact_telegram_token(str(cap or ""))
            if media is not None:
                await self._call_media(
                    media.send_document,
                    chat_id,
                    bytes(raw_bytes),
                    filename=str(fname),
                    caption=safe_cap,
                    parse_mode=None,
                    message_thread_id=message_thread_id,
                )
            else:
                await self._call_send_document(
                    chat_id, str(fname), bytes(raw_bytes), caption=safe_cap, message_thread_id=message_thread_id
                )

    async def _deliver_follow_ups(
        self,
        chat_id: str,
        follow_ups: list[Any],
        *,
        media: Any,
        message_thread_id: int | None = None,
    ) -> None:
        for fu in follow_ups:
            if not isinstance(fu, dict):
                continue
            fu_text = redact_telegram_token(str(fu.get("message") or fu.get("text") or fu.get("reply") or ""))
            if fu_text:
                await self._send_html_safe(
                    chat_id,
                    fu_text,
                    buttons=fu.get("buttons"),
                    parse_mode=fu.get("parse_mode", "HTML"),
                    media=media,
                    message_thread_id=message_thread_id,
                )

    async def _deliver_response_payload(
        self,
        chat_id: str,
        res: dict[str, Any],
        *,
        edit_message_id: int | None = None,
        progress_msg: Any = None,
        message_thread_id: int | None = None,
    ) -> None:
        if res.get("digest") and (res["digest"].get("items") or []):
            await self._send_digest_cards(
                chat_id,
                res["digest"],
                str(res.get("reply") or res.get("message") or ""),
                message_thread_id=message_thread_id,
            )
            return
        media = self._make_media_client()
        body = await self._deliver_text_body(
            chat_id,
            res,
            edit_message_id=edit_message_id,
            progress_msg=progress_msg,
            message_thread_id=message_thread_id,
        )
        await self._deliver_photos(
            chat_id, list(res.get("photos_to_send") or []), body=body, media=media, message_thread_id=message_thread_id
        )
        await self._deliver_media_group(
            chat_id, list(res.get("media_group_to_send") or []), media=media, message_thread_id=message_thread_id
        )
        await self._deliver_documents(
            chat_id, list(res.get("documents_to_send") or []), media=media, message_thread_id=message_thread_id
        )
        await self._dispatch_chat_artifacts(chat_id, res.get("artifacts"), message_thread_id=message_thread_id)
        await self._deliver_follow_ups(
            chat_id, list(res.get("follow_up_messages") or []), media=media, message_thread_id=message_thread_id
        )

    async def _run_with_typing(
        self,
        chat_id: str,
        uid: str,
        label: str,
        err_reply: str,
        async_fn: Any,
        *,
        message_thread_id: int | None = None,
    ) -> tuple[dict[str, Any] | None, str]:
        stop_typing = asyncio.Event()
        typing_task = asyncio.create_task(
            self._typing_keepalive(chat_id, stop_typing, message_thread_id=message_thread_id)
        )
        try:
            res = await async_fn()
            return res, ""
        except Exception as exc:
            safe_err = redact_telegram_token(f"{type(exc).__name__}: {exc}")
            logger.error("Telegram %s failed for user %s:\n%s", label, uid, redact_telegram_token(traceback.format_exc()))
            return {"allowed": True, "ok": False, "error": safe_err, "reply": err_reply}, safe_err
        finally:
            stop_typing.set()
            typing_task.cancel()
            try:
                await typing_task
            except asyncio.CancelledError:
                logger.debug("Typing keepalive stopped for %s chat %s.", label, chat_id)

    async def _maybe_start_callback_progress(
        self,
        chat_id: str,
        data: str,
        *,
        message_thread_id: int | None = None,
    ) -> Any:
        if LiveProgressMessage is None or not self.config.bot_token:
            return None
        ok_p, payload_p, _ = verify_callback_payload(data, secret=self.config.hmac_secret)
        if not ok_p:
            return None
        k_p, e_p, a_p = payload_p.get("kind"), payload_p.get("entity_id"), payload_p.get("action")
        if k_p == "h" and a_p == "ok" and e_p in self._executed_hitl1_tasks:
            return None
        is_long = (k_p == "h" and a_p == "ok") or (k_p == "r" and e_p in {"sk17", "run"} and a_p == "go") or (k_p == "q" and a_p == "exp")
        media_cli = self._make_media_client() if is_long else None
        if media_cli is None:
            return None
        tid = _normalize_thread_id(message_thread_id)
        if tid is not None:
            prog = _call_with_supported_kwargs(LiveProgressMessage, media_cli, chat_id, message_thread_id=tid)
        else:
            prog = LiveProgressMessage(media_cli, chat_id)
        await prog.start("⏳ <i>Đang xử lý tác vụ, vui lòng chờ trong giây lát...</i>", action="typing")
        return prog

    async def _deliver_callback_failure(
        self,
        chat_id: str,
        text: str,
        progress_msg: Any,
        *,
        message_thread_id: int | None = None,
    ) -> None:
        if progress_msg is not None and getattr(progress_msg, "message_id", None) is not None:
            await self._finish_progress_or_deliver(
                chat_id, progress_msg, text, parse_mode=None, message_thread_id=message_thread_id
            )
        else:
            await self._call_send_text(chat_id, text, message_thread_id=message_thread_id)

    def _is_instant_session_switch_cb(self, data: str) -> bool:
        """Kiểm tra callback đổi/tạo/xem danh sách phiên có thể chạy ngay không phải chờ LLM lock."""
        ok_p, payload_p, _ = verify_callback_payload(data, secret=self.config.hmac_secret)
        if not ok_p or payload_p.get("kind") != "c":
            return False
        ent = str(payload_p.get("entity_id") or "")
        act = str(payload_p.get("action") or "")
        return (ent == "new" and act == "go") or (ent == "lst" and act.startswith("p")) or act in ("sw", "vw")

    @staticmethod
    def _is_instant_session_cmd(msg: dict[str, Any]) -> bool:
        if any(msg.get(k) for k in ("photo", "document", "voice", "audio")):
            return False
        raw = str(msg.get("text") or "").strip()
        if not raw.startswith("/"):
            return False
        cmd = raw.split()[0].lower().split("@", 1)[0]
        return cmd in ("/new", "/moi", "/sessions", "/phien")

    async def _execute_callback_body(
        self,
        uid: str,
        chat_id: str,
        msg_id: Any,
        data: str,
        thread_id: int | None,
    ) -> dict[str, Any]:
        progress_msg = await self._maybe_start_callback_progress(
            chat_id, data, message_thread_id=thread_id
        )
        res, err = await self._run_with_typing(
            chat_id,
            uid,
            "callback handling",
            "Xin lỗi, bot gặp lỗi khi xử lý thao tác duyệt. Vui lòng thử lại sau.",
            lambda: asyncio.to_thread(
                _call_with_supported_kwargs,
                self.handle_signed_callback,
                uid,
                data,
                chat_id=chat_id,
                message_thread_id=thread_id,
            ),
            message_thread_id=thread_id,
        )
        if err:
            await self._deliver_callback_failure(
                chat_id, str(res["reply"]), progress_msg, message_thread_id=thread_id
            )
            return {"ok": False, "error": err}
        assert res is not None
        if not res.get("ok"):
            err_msg = redact_telegram_token(str(res.get("error", "Từ chối.")))
            await self._deliver_callback_failure(
                chat_id, f"Không thể thực hiện: {err_msg}", progress_msg, message_thread_id=thread_id
            )
            return res
        await self._deliver_response_payload(
            chat_id,
            res,
            edit_message_id=int(msg_id) if isinstance(msg_id, int) else None,
            progress_msg=progress_msg,
            message_thread_id=thread_id,
        )
        return res

    async def _handle_callback_update(self, cb: dict[str, Any]) -> dict[str, Any]:
        uid = str((cb.get("from") or {}).get("id", ""))
        cb_msg = cb.get("message") or {}
        chat_id = str((cb_msg.get("chat") or {}).get("id", uid))
        thread_id = _normalize_thread_id(cb_msg.get("message_thread_id"))
        msg_id = cb_msg.get("message_id")
        cb_id = str(cb.get("id", ""))
        data = str(cb.get("data", ""))

        if not self.is_user_allowed(uid):
            if not cb.get("_already_answered"):
                await self._answer_callback_query(cb_id, "Từ chối truy cập.")
            return {"ok": False, "error": "Người dùng không thuộc danh sách trắng (GATEWAY_ALLOWED_USER_IDS)."}

        if not cb.get("_already_answered"):
            await self._answer_callback_query(cb_id, "Đang xử lý yêu cầu...")
        if self._is_instant_session_switch_cb(data):
            return await self._execute_callback_body(uid, chat_id, msg_id, data, thread_id)
        async with self._get_chat_lock(chat_id, message_thread_id=thread_id):
            return await self._execute_callback_body(uid, chat_id, msg_id, data, thread_id)

    async def _handle_document_update(
        self,
        uid: str,
        chat_id: str,
        msg: dict[str, Any],
        doc: dict[str, Any],
        *,
        message_thread_id: int | None = None,
    ) -> dict[str, Any]:
        declared_size = int(doc.get("file_size") or 0)
        if declared_size > _MAX_DOWNLOAD_FILE_BYTES:
            res_big = {
                "allowed": True,
                "ok": False,
                "reply": "⛔ Tệp vượt quá giới hạn an toàn 20 MB của Telegram Gateway (đã từ chối trước khi tải).",
            }
            await self._deliver_response_payload(chat_id, res_big, message_thread_id=message_thread_id)
            return res_big

        async def _exec() -> dict[str, Any]:
            try:
                file_bytes = await self._download_telegram_file(str(doc["file_id"]))
            except ValueError as exc:
                return {"allowed": True, "ok": False, "reply": f"⛔ {exc}"}
            fname = str(doc.get("file_name") or "document.md")
            caption = str(msg.get("caption") or "").strip()
            mime_type = str(doc.get("mime_type") or "").strip()
            return await asyncio.to_thread(
                _call_with_supported_kwargs,
                self.handle_incoming_document,
                uid,
                file_bytes,
                fname,
                caption=caption,
                mime_type=mime_type,
                chat_id=chat_id,
                message_thread_id=message_thread_id,
            )

        res, _ = await self._run_with_typing(
            chat_id,
            uid,
            "document handling",
            "Xin lỗi, bot gặp lỗi khi xử lý tệp đính kèm. Vui lòng thử lại hoặc kiểm tra log hệ thống.",
            _exec,
            message_thread_id=message_thread_id,
        )
        assert res is not None
        await self._deliver_response_payload(chat_id, res, message_thread_id=message_thread_id)
        return res

    async def _handle_photo_update(
        self,
        uid: str,
        chat_id: str,
        msg: dict[str, Any],
        photos: list[Any],
        *,
        message_thread_id: int | None = None,
    ) -> dict[str, Any]:
        valid_photos = [p for p in photos if isinstance(p, dict) and p.get("file_id")]
        if not valid_photos:
            return {"ignored": True}
        largest = valid_photos[-1]
        declared_size = int(largest.get("file_size") or 0)
        if declared_size > _MAX_DOWNLOAD_FILE_BYTES:
            res_big = {
                "allowed": True,
                "ok": False,
                "reply": "⛔ Ảnh vượt quá giới hạn an toàn 20 MB của Telegram Gateway (đã từ chối trước khi tải).",
            }
            await self._deliver_response_payload(chat_id, res_big, message_thread_id=message_thread_id)
            return res_big

        async def _exec() -> dict[str, Any]:
            try:
                photo_bytes = await self._download_telegram_file(str(largest["file_id"]))
            except ValueError as exc:
                return {"allowed": True, "ok": False, "reply": f"⛔ {exc}"}
            caption = str(msg.get("caption") or "").strip()
            return await asyncio.to_thread(
                _call_with_supported_kwargs,
                self.handle_incoming_photo,
                uid,
                photo_bytes,
                filename="photo.jpg",
                mime_type="image/jpeg",
                caption=caption,
                chat_id=chat_id,
                message_thread_id=message_thread_id,
            )

        res, _ = await self._run_with_typing(
            chat_id,
            uid,
            "photo handling",
            "Xin lỗi, bot gặp lỗi khi xử lý hình ảnh. Vui lòng thử lại hoặc kiểm tra log hệ thống.",
            _exec,
            message_thread_id=message_thread_id,
        )
        assert res is not None
        await self._deliver_response_payload(chat_id, res, message_thread_id=message_thread_id)
        return res

    async def _handle_voice_update(
        self,
        uid: str,
        chat_id: str,
        voice: dict[str, Any],
        *,
        message_thread_id: int | None = None,
    ) -> dict[str, Any]:
        v_obj = (
            voice.get("voice")
            if isinstance(voice.get("voice"), dict)
            else (voice.get("audio") if isinstance(voice.get("audio"), dict) else voice)
        )
        try:
            declared_size = int(v_obj.get("file_size") or 0)
        except (TypeError, ValueError):
            declared_size = 0
        if declared_size > _MAX_DOWNLOAD_FILE_BYTES:
            big_msg = "⛔ Tệp ghi âm vượt quá giới hạn an toàn 20 MB của Telegram Gateway (đã từ chối trước khi tải)."
            res_big = {
                "allowed": True,
                "ok": False,
                "reply": big_msg,
                "message": big_msg,
            }
            await self._deliver_response_payload(chat_id, res_big, message_thread_id=message_thread_id)
            return res_big

        file_id = str(v_obj.get("file_id") or "").strip()
        if not file_id:
            bad_msg = "⛔ Không tìm thấy mã tệp ghi âm hợp lệ."
            res_bad = {"allowed": True, "ok": False, "reply": bad_msg, "message": bad_msg}
            await self._deliver_response_payload(chat_id, res_bad, message_thread_id=message_thread_id)
            return res_bad

        mime = str(v_obj.get("mime_type") or voice.get("mime_type") or "audio/ogg").strip() or "audio/ogg"

        async def _exec() -> dict[str, Any]:
            try:
                audio_bytes = await self._download_telegram_file(file_id)
            except ValueError as exc:
                err_txt = f"⛔ {exc}"
                return {"allowed": True, "ok": False, "reply": err_txt, "message": err_txt}
            return await asyncio.to_thread(
                _call_with_supported_kwargs,
                self.handle_incoming_voice,
                uid,
                audio_bytes,
                mime_type=mime,
                chat_id=chat_id,
                message_thread_id=message_thread_id,
            )

        res, _ = await self._run_with_typing(
            chat_id,
            uid,
            "voice handling",
            "Xin lỗi, bot gặp lỗi khi xử lý tin nhắn thoại. Vui lòng thử lại hoặc kiểm tra log hệ thống.",
            _exec,
            message_thread_id=message_thread_id,
        )
        assert res is not None
        await self._deliver_response_payload(chat_id, res, message_thread_id=message_thread_id)
        return res

    async def process_update(self, update: dict[str, Any]) -> dict[str, Any]:
        """Xử lý 1 bản tin Telegram Update (callback_query, text message, document hoặc voice note)."""
        cb = update.get("callback_query")
        if isinstance(cb, dict):
            return await self._handle_callback_update(cb)

        msg = update.get("message")
        if not isinstance(msg, dict):
            return {"ignored": True}

        uid = str((msg.get("from") or {}).get("id", ""))
        chat_id = str((msg.get("chat") or {}).get("id", uid))
        thread_id = _normalize_thread_id(msg.get("message_thread_id"))
        if not self.is_user_allowed(uid):
            return {"allowed": False, "user_id": uid}

        if self._is_instant_session_cmd(msg):
            text = str(msg.get("text") or "").strip()
            try:
                res = await asyncio.to_thread(
                    _call_with_supported_kwargs,
                    self.handle_incoming_text,
                    uid,
                    text,
                    chat_id=chat_id,
                    message_thread_id=thread_id,
                )
            except Exception as exc:
                safe_err = redact_telegram_token(f"{type(exc).__name__}: {exc}")
                logger.error("Telegram instant command failed for user %s: %s", uid, safe_err)
                res = {
                    "allowed": True,
                    "ok": False,
                    "error": safe_err,
                    "reply": "Xin lỗi, bot gặp lỗi khi thao tác phiên chat. Vui lòng thử lại sau.",
                }
            await self._deliver_response_payload(chat_id, res, message_thread_id=thread_id)
            return res

        async with self._get_chat_lock(chat_id, message_thread_id=thread_id):
            photos = msg.get("photo")
            if isinstance(photos, list) and photos:
                return await self._handle_photo_update(uid, chat_id, msg, photos, message_thread_id=thread_id)

            doc = msg.get("document")
            if isinstance(doc, dict) and doc.get("file_id"):
                return await self._handle_document_update(uid, chat_id, msg, doc, message_thread_id=thread_id)

            voice = msg.get("voice") or msg.get("audio")
            if isinstance(voice, dict) and voice.get("file_id"):
                return await self._handle_voice_update(uid, chat_id, voice, message_thread_id=thread_id)

            text = str(msg.get("text") or "").strip()
            if not text:
                return {"ignored": True}

            res, _ = await self._run_with_typing(
                chat_id,
                uid,
                "text handling",
                "Xin lỗi, bot gặp lỗi khi xử lý yêu cầu. Vui lòng thử lại hoặc kiểm tra log hệ thống.",
                lambda: asyncio.to_thread(
                    _call_with_supported_kwargs,
                    self.handle_incoming_text,
                    uid,
                    text,
                    chat_id=chat_id,
                    message_thread_id=thread_id,
                ),
                message_thread_id=thread_id,
            )
            assert res is not None
            await self._deliver_response_payload(chat_id, res, message_thread_id=thread_id)
            return res

    async def _sleep_or_stop(self, seconds: float) -> None:
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=max(0.1, float(seconds)))
        except asyncio.TimeoutError:
            logger.debug("Telegram polling backoff %.1fs elapsed, retrying getUpdates.", seconds)

    def _dispatch_update(self, upd: dict[str, Any], upd_id: int) -> asyncio.Task[Any]:
        """Điều phối `process_update` bất đồng bộ có giới hạn (`Semaphore(4)`) để 1 chat nặng không chặn chat khác."""
        if self._update_semaphore is None:
            self._update_semaphore = asyncio.Semaphore(_MAX_CONCURRENT_UPDATES)
        sem = self._update_semaphore

        async def _runner() -> None:
            cb_raw = upd.get("callback_query")
            eff_upd = upd
            if isinstance(cb_raw, dict) and cb_raw.get("id"):
                cb_uid = str((cb_raw.get("from") or {}).get("id", ""))
                cb_id = str(cb_raw.get("id") or "")
                ans_txt = "Đang xử lý yêu cầu..." if self.is_user_allowed(cb_uid) else "Từ chối truy cập."
                await self._answer_callback_query(cb_id, ans_txt)
                eff_upd = {**upd, "callback_query": {**cb_raw, "_already_answered": True}}
            async with sem:
                try:
                    await self.process_update(eff_upd)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.error(
                        "Telegram update #%s unhandled error: %s",
                        upd_id,
                        redact_telegram_token(f"{type(exc).__name__}: {exc}"),
                    )

        task = asyncio.create_task(_runner())
        self._in_flight_tasks.add(task)
        task.add_done_callback(self._in_flight_tasks.discard)
        return task

    async def _polling_loop(self) -> None:
        logger.info("Telegram Gateway polling started (allowed users: %d)", len(self.config.allowed_user_ids))
        consecutive_errors = 0
        while not self._stop_event.is_set():
            try:
                async with httpx.AsyncClient(timeout=35.0) as client:
                    resp = await client.get(
                        f"{self._api_base}/getUpdates",
                        params={"offset": self._offset, "timeout": 25},
                    )
                    if resp.status_code == 200:
                        if consecutive_errors >= 3:
                            ts_ok = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                            logger.info(
                                "[%s] Telegram polling recovered after %d consecutive error(s).",
                                ts_ok,
                                consecutive_errors,
                            )
                        consecutive_errors = 0
                        for upd in resp.json().get("result") or []:
                            upd_id = int(upd.get("update_id", 0))
                            new_off = max(self._offset, upd_id + 1)
                            if new_off != self._offset:
                                self._offset = new_off
                                await asyncio.to_thread(self._save_persisted_offset, new_off)
                            logger.info("Telegram update #%s received — dispatching async...", upd_id)
                            self._dispatch_update(upd, upd_id)
                    else:
                        consecutive_errors += 1
                        delay = _polling_backoff_seconds(consecutive_errors)
                        ts_err = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                        logger.warning(
                            "[%s] Telegram getUpdates HTTP %s (retry #%d in %.0fs): %s",
                            ts_err,
                            resp.status_code,
                            consecutive_errors,
                            delay,
                            redact_telegram_token(resp.text[:200]),
                        )
                        await self._sleep_or_stop(delay)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                consecutive_errors += 1
                delay = _polling_backoff_seconds(consecutive_errors)
                logger.warning(
                    "Telegram polling retry #%d in %.0fs after error: %s",
                    consecutive_errors,
                    delay,
                    _format_polling_error(exc),
                )
                await self._sleep_or_stop(delay)

    def start_background_polling(self) -> None:
        if self._poll_task is None or self._poll_task.done():
            self._stop_event.clear()
            asyncio.create_task(self._register_bot_commands())
            self._poll_task = asyncio.create_task(self._polling_loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._poll_task is not None and not self._poll_task.done():
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                logger.debug("Telegram polling loop cancelled on shutdown.")
        pending = [t for t in list(self._in_flight_tasks) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._in_flight_tasks.clear()
