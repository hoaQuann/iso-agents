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
    ensure_gateway_allowed_users,
    parse_allowed_user_ids,
    resolve_admin_user_ids,
    sign_callback_payload,
)
from src.core.settings import get_settings
from src.knowledge.persistent_store import get_web_memory_store

logger = logging.getLogger("iso_agent.telegram_gateway")

TELEGRAM_API_ROOT = "https://api.telegram.org"
_OFFSET_KV_KEY = "telegram_polling_offset"
_TELEGRAM_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+", re.IGNORECASE)
_MAX_CONCURRENT_UPDATES = 4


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

    def _get_chat_lock(self, chat_id: str) -> asyncio.Lock:
        lock = self._chat_locks.get(chat_id)
        if lock is None:
            lock = asyncio.Lock()
            self._chat_locks[chat_id] = lock
        return lock

    @property
    def _api_base(self) -> str:
        return f"{TELEGRAM_API_ROOT}/bot{self.config.bot_token}"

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

    async def send_text(
        self,
        chat_id: str,
        text: str,
        *,
        buttons: list[list[dict[str, str]]] | None = None,
        parse_mode: str | None = None,
    ) -> bool:
        if not self.config.bot_token:
            return False
        parts = _split_telegram_text(text or "", max_len=3850)
        if not parts:
            return True
        all_ok = True
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                for idx, part in enumerate(parts):
                    payload: dict[str, Any] = {
                        "chat_id": str(chat_id),
                        "text": part,
                    }
                    if parse_mode:
                        payload["parse_mode"] = parse_mode
                    if buttons and idx == len(parts) - 1:
                        payload["reply_markup"] = {"inline_keyboard": buttons}
                    resp = await client.post(f"{self._api_base}/sendMessage", json=payload)
                    if resp.status_code == 400 and parse_mode:
                        plain_payload = {
                            "chat_id": str(chat_id),
                            "text": re.sub(r"<[^>]+>", "", part),
                        }
                        if "reply_markup" in payload:
                            plain_payload["reply_markup"] = payload["reply_markup"]
                        resp = await client.post(f"{self._api_base}/sendMessage", json=plain_payload)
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

    async def edit_message_text(
        self,
        chat_id: str,
        message_id: int,
        text: str,
        *,
        buttons: list[list[dict[str, str]]] | None = None,
        parse_mode: str | None = None,
    ) -> bool:
        if not self.config.bot_token or not message_id or len(text or "") > 3850:
            return await self.send_text(chat_id, text, buttons=buttons, parse_mode=parse_mode)
        payload: dict[str, Any] = {
            "chat_id": str(chat_id),
            "message_id": int(message_id),
            "text": text,
        }
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if buttons:
            payload["reply_markup"] = {"inline_keyboard": buttons}
        try:
            async with httpx.AsyncClient(timeout=20.0) as client:
                resp = await client.post(f"{self._api_base}/editMessageText", json=payload)
                if resp.status_code == 200:
                    return True
                if resp.status_code == 400 and "message is not modified" in resp.text.lower():
                    return True
                if resp.status_code == 400 and parse_mode:
                    fallback = {
                        "chat_id": str(chat_id),
                        "message_id": int(message_id),
                        "text": re.sub(r"<[^>]+>", "", text),
                    }
                    if buttons:
                        fallback["reply_markup"] = {"inline_keyboard": buttons}
                    resp2 = await client.post(f"{self._api_base}/editMessageText", json=fallback)
                    if resp2.status_code == 200:
                        return True
        except Exception as exc:
            logger.debug("Telegram editMessageText fallback sang send_text: %s", redact_telegram_token(exc))
        return await self.send_text(chat_id, text, buttons=buttons, parse_mode=parse_mode)

    async def _register_bot_commands(self) -> None:
        if not self.config.bot_token:
            return
        commands = [
            {"command": "menu", "description": "Bảng điều khiển tương tác & Kho hồ sơ"},
            {"command": "build", "description": "Xây dựng bộ hồ sơ ISO & Biểu mẫu (HITL #1→#3)"},
            {"command": "projects", "description": "Chọn bộ hồ sơ (Công ty · Thời gian · Hệ thống)"},
            {"command": "forms", "description": "Duyệt & xuất biểu mẫu vận hành HITL #3"},
            {"command": "research", "description": "Giám sát & chạy Nghiên cứu tự học"},
            {"command": "stats", "description": "Thống kê 7 Kho Tri Thức RAG"},
            {"command": "digest", "description": "Duyệt hàng chờ tự học (Staging 7 ngày)"},
            {"command": "memory", "description": "Xem hoặc xóa trí nhớ dài hạn"},
            {"command": "cancel", "description": "Hủy quy trình nhập liệu đang dở"},
            {"command": "help", "description": "Hướng dẫn sử dụng bot"},
        ]
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(f"{self._api_base}/setMyCommands", json={"commands": commands})
        except Exception as exc:
            logger.debug("Bỏ qua đăng ký Telegram setMyCommands: %s", redact_telegram_token(exc))

    async def send_document(
        self,
        chat_id: str,
        filename: str,
        file_bytes: bytes,
        caption: str = "",
    ) -> bool:
        """Gửi tệp .docx hoặc tài liệu đính kèm qua Telegram Bot API `/sendDocument`."""
        if not self.config.bot_token or not file_bytes:
            return False
        try:
            async with httpx.AsyncClient(timeout=35.0) as client:
                data: dict[str, str] = {"chat_id": str(chat_id)}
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
    ) -> bool:
        """Gửi ảnh biểu đồ PNG qua Telegram Bot API `/sendPhoto`."""
        if not self.config.bot_token or not photo_bytes:
            return False
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                data: dict[str, str] = {"chat_id": str(chat_id)}
                if caption:
                    data["caption"] = caption[:950]
                resp = await client.post(
                    f"{self._api_base}/sendPhoto",
                    data=data,
                    files={"photo": (filename, photo_bytes, "image/png")},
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

    async def _dispatch_chat_artifacts(self, chat_id: str, artifacts: list[dict[str, Any]] | None) -> None:
        if not artifacts:
            return
        store = get_web_memory_store()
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
            title = str(rec.get("title") or fname)
            if rec.get("kind") == "chart_png":
                await self.send_photo(chat_id, fname, raw, caption=f"Biểu đồ: {title}")
            else:
                await self.send_document(chat_id, fname, raw, caption=f"Tài liệu Word: {title}")

    async def _send_chat_action(self, chat_id: str, action: str = "typing") -> None:
        """Gửi trạng thái 'typing...' tức thì để người dùng biết bot đã nhận tin và đang suy luận."""
        if not self.config.bot_token:
            return
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                await client.post(
                    f"{self._api_base}/sendChatAction",
                    json={"chat_id": str(chat_id), "action": action},
                )
        except Exception as exc:
            logger.debug("Bỏ qua lỗi gửi Telegram sendChatAction(%s): %s", action, redact_telegram_token(exc))

    async def _typing_keepalive(
        self,
        chat_id: str,
        stop_event: asyncio.Event,
        action: str = "typing",
    ) -> None:
        """Duy trì trạng thái 'typing...' mỗi 4.5 giây trong suốt thời gian LLM đang xử lý."""
        while not stop_event.is_set():
            await self._send_chat_action(chat_id, action=action)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=4.5)
            except asyncio.TimeoutError:
                continue

    async def _answer_callback_query(self, callback_query_id: str, text: str) -> None:
        if not self.config.bot_token or not callback_query_id:
            return
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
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
            file_path = (info_resp.json().get("result") or {}).get("file_path", "")
            if not file_path:
                return b""
            dl_resp = await client.get(f"{TELEGRAM_API_ROOT}/file/bot{self.config.bot_token}/{file_path}")
            dl_resp.raise_for_status()
            return dl_resp.content

    def _combine_reply_buttons(self, res: dict[str, Any]) -> list[list[dict[str, str]]] | None:
        rows: list[list[dict[str, str]]] = []
        h1 = res.get("hitl_1_proposal")
        if isinstance(h1, dict) and h1.get("task_id"):
            tid = str(h1["task_id"])
            rows.append(
                [
                    {"text": "✅ Duyệt chạy xuất hồ sơ", "callback_data": sign_callback_payload("h", tid, "ok", secret=self.config.hmac_secret)},
                    {"text": "❌ Hủy kế hoạch", "callback_data": sign_callback_payload("h", tid, "no", secret=self.config.hmac_secret)},
                ]
            )
        extra = res.get("buttons")
        if isinstance(extra, list):
            for r in extra:
                if isinstance(r, list) and r:
                    rows.append(r)
        return rows or None

    async def _send_digest_cards(self, chat_id: str, digest: dict[str, Any], summary_text: str) -> None:
        await self.send_text(chat_id, summary_text)
        for it in (digest.get("items") or [])[:6]:
            cid = str(it["candidate_id"])
            is_skill = it.get("entry_type") == "skill_patch"
            ok_tok = sign_callback_payload("s", cid, "ok", secret=self.config.hmac_secret)
            no_tok = sign_callback_payload("s", cid, "no", secret=self.config.hmac_secret)
            await self.send_text(
                chat_id,
                f"`{cid}` — {it['title']}\n{str(it.get('synthesized_content', ''))[:350]}",
                buttons=[
                    [
                        {"text": "Duyệt vá Skill" if is_skill else "Lưu vào Kho RAG", "callback_data": ok_tok},
                        {"text": "Loại bỏ", "callback_data": no_tok},
                    ]
                ],
            )

    async def _deliver_response_payload(
        self,
        chat_id: str,
        res: dict[str, Any],
        *,
        edit_message_id: int | None = None,
    ) -> None:
        if res.get("digest") and (res["digest"].get("items") or []):
            await self._send_digest_cards(chat_id, res["digest"], str(res.get("reply") or res.get("message") or ""))
            return
        body = redact_telegram_token(str(res.get("message") or res.get("reply") or ""))
        buttons = self._combine_reply_buttons(res)
        parse_mode = res.get("parse_mode")
        if body:
            if res.get("edit_message") and edit_message_id:
                await self.edit_message_text(chat_id, edit_message_id, body, buttons=buttons, parse_mode=parse_mode)
            elif parse_mode:
                try:
                    await self.send_text(chat_id, body, buttons=buttons, parse_mode=parse_mode)
                except TypeError:
                    await self.send_text(chat_id, body, buttons=buttons)
            else:
                await self.send_text(chat_id, body, buttons=buttons)
        for doc_item in res.get("documents_to_send") or []:
            fname, raw_bytes, cap = doc_item
            await self.send_document(chat_id, str(fname), bytes(raw_bytes), caption=str(cap or ""))
        await self._dispatch_chat_artifacts(chat_id, res.get("artifacts"))

    async def _run_with_typing(
        self,
        chat_id: str,
        uid: str,
        label: str,
        err_reply: str,
        async_fn: Any,
    ) -> tuple[dict[str, Any] | None, str]:
        stop_typing = asyncio.Event()
        typing_task = asyncio.create_task(self._typing_keepalive(chat_id, stop_typing))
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

    async def _handle_callback_update(self, cb: dict[str, Any]) -> dict[str, Any]:
        uid = str((cb.get("from") or {}).get("id", ""))
        cb_msg = cb.get("message") or {}
        chat_id = str((cb_msg.get("chat") or {}).get("id", uid))
        msg_id = cb_msg.get("message_id")
        cb_id = str(cb.get("id", ""))
        data = str(cb.get("data", ""))

        if not self.is_user_allowed(uid):
            await self._answer_callback_query(cb_id, "Từ chối truy cập.")
            return {"ok": False, "error": "Người dùng không thuộc danh sách trắng (GATEWAY_ALLOWED_USER_IDS)."}

        await self._answer_callback_query(cb_id, "Đang xử lý yêu cầu...")
        async with self._get_chat_lock(chat_id):
            res, err = await self._run_with_typing(
                chat_id,
                uid,
                "callback handling",
                "Xin lỗi, bot gặp lỗi khi xử lý thao tác duyệt. Vui lòng thử lại sau.",
                lambda: asyncio.to_thread(self.handle_signed_callback, uid, data),
            )
            if err:
                await self.send_text(chat_id, str(res["reply"]))
                return {"ok": False, "error": err}
            assert res is not None
            if not res.get("ok"):
                err_msg = redact_telegram_token(str(res.get("error", "Từ chối.")))
                await self.send_text(chat_id, f"Không thể thực hiện: {err_msg}")
                return res
            await self._deliver_response_payload(
                chat_id,
                res,
                edit_message_id=int(msg_id) if isinstance(msg_id, int) else None,
            )
            return res

    async def _handle_document_update(self, uid: str, chat_id: str, msg: dict[str, Any], doc: dict[str, Any]) -> dict[str, Any]:
        async def _exec() -> dict[str, Any]:
            file_bytes = await self._download_telegram_file(str(doc["file_id"]))
            fname = str(doc.get("file_name") or "document.md")
            caption = str(msg.get("caption") or "").strip()
            return await asyncio.to_thread(self.handle_incoming_document, uid, file_bytes, fname, caption=caption)

        res, _ = await self._run_with_typing(
            chat_id,
            uid,
            "document handling",
            "Xin lỗi, bot gặp lỗi khi xử lý tệp đính kèm. Vui lòng thử lại hoặc kiểm tra log hệ thống.",
            _exec,
        )
        assert res is not None
        await self._deliver_response_payload(chat_id, res)
        return res

    async def _handle_voice_update(self, uid: str, chat_id: str, voice: dict[str, Any]) -> dict[str, Any]:
        async def _exec() -> dict[str, Any]:
            audio_bytes = await self._download_telegram_file(str(voice["file_id"]))
            mime = str(voice.get("mime_type") or "audio/ogg")
            return await asyncio.to_thread(self.handle_incoming_voice, uid, audio_bytes, mime_type=mime)

        res, _ = await self._run_with_typing(
            chat_id,
            uid,
            "voice handling",
            "Xin lỗi, bot gặp lỗi khi xử lý tin nhắn thoại. Vui lòng thử lại hoặc kiểm tra log hệ thống.",
            _exec,
        )
        assert res is not None
        await self._deliver_response_payload(chat_id, res)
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
        if not self.is_user_allowed(uid):
            return {"allowed": False, "user_id": uid}

        async with self._get_chat_lock(chat_id):
            doc = msg.get("document")
            if isinstance(doc, dict) and doc.get("file_id"):
                return await self._handle_document_update(uid, chat_id, msg, doc)

            voice = msg.get("voice") or msg.get("audio")
            if isinstance(voice, dict) and voice.get("file_id"):
                return await self._handle_voice_update(uid, chat_id, voice)

            text = str(msg.get("text") or "").strip()
            if not text:
                return {"ignored": True}

            res, _ = await self._run_with_typing(
                chat_id,
                uid,
                "text handling",
                "Xin lỗi, bot gặp lỗi khi xử lý yêu cầu. Vui lòng thử lại hoặc kiểm tra log hệ thống.",
                lambda: asyncio.to_thread(self.handle_incoming_text, uid, text),
            )
            assert res is not None
            await self._deliver_response_payload(chat_id, res)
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
            async with sem:
                try:
                    await self.process_update(upd)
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
