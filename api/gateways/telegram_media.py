"""Async Telegram Media Transport, Live Progress & Pillow Visual Summary Cards."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import html
from io import BytesIO
import json
import logging
from pathlib import Path
import re
import time
from typing import Any, Callable, Literal

import httpx

from api.gateways.telegram_ui import (
    TG_MAX_CAPTION_LEN,
    TG_MAX_TEXT_LEN,
    escape_tg_html,
    render_mobile_card,
    split_telegram_html,
    truncate_tg_caption,
)
from src.formatting.tcvn6909_validator import normalize_tcvn6909

try:
    from PIL import Image, ImageDraw, ImageFont

    _HAS_PILLOW = True
except ImportError:  # pragma: no cover - Vercel core fallback without Pillow
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]
    _HAS_PILLOW = False

logger = logging.getLogger("iso_agent.telegram_media")

_TELEGRAM_TOKEN_RE = re.compile(r"bot\d+:[A-Za-z0-9_-]+", re.IGNORECASE)
_TG_MAX_DOCUMENT_BYTES = 48 * 1024 * 1024
_TG_MAX_MEDIA_GROUP_ITEMS = 5
_TG_MAX_RETRY_AFTER_SEC = 5.0
_DEFAULT_MIN_PROGRESS_INTERVAL = 1.2


def redact_telegram_token(text: Any) -> str:
    """Che mọi chuỗi `bot<id>:<token>` thành `bot[REDACTED]` để tránh lộ token trong log/error."""
    if text is None:
        return ""
    raw = str(text)
    if not raw:
        return ""
    return _TELEGRAM_TOKEN_RE.sub("bot[REDACTED]", raw)


@dataclass
class MediaSendResult:
    ok: bool
    message_id: int | None = None
    message_ids: tuple[int, ...] = ()
    status_code: int = 0
    error: str = ""


@dataclass
class MediaGroupItem:
    filename: str
    photo_bytes: bytes
    caption: str = ""
    parse_mode: str = "HTML"


@dataclass
class VisualCardResult:
    png_bytes: bytes | None
    filename: str
    caption_html: str
    fallback_html: str
    rendered_with_pillow: bool


def _strip_html(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", "", str(text or "")))


def _extract_json(resp: Any) -> dict[str, Any]:
    try:
        data = resp.json()
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _extract_message_id(data: dict[str, Any]) -> int | None:
    res = data.get("result")
    if isinstance(res, dict) and res.get("message_id") is not None:
        try:
            return int(res["message_id"])
        except (TypeError, ValueError):
            return None
    return None


def _extract_message_ids(data: dict[str, Any]) -> tuple[int, ...]:
    res = data.get("result")
    if isinstance(res, dict):
        mid = _extract_message_id(data)
        return (mid,) if mid is not None else ()
    if isinstance(res, list):
        ids: list[int] = []
        for item in res:
            if isinstance(item, dict) and item.get("message_id") is not None:
                try:
                    ids.append(int(item["message_id"]))
                except (TypeError, ValueError):
                    continue
        return tuple(ids)
    return ()


def _extract_retry_after(resp: Any) -> float | None:
    if getattr(resp, "status_code", 0) != 429:
        return None
    data = _extract_json(resp)
    params = data.get("parameters")
    raw_ra = params.get("retry_after") if isinstance(params, dict) else None
    try:
        val = float(raw_ra) if raw_ra is not None else 1.0
    except (TypeError, ValueError):
        val = 1.0
    return min(_TG_MAX_RETRY_AFTER_SEC, max(0.1, val))


def _guess_image_mime(filename: str) -> str:
    low = str(filename or "").lower()
    if low.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if low.endswith(".webp"):
        return "image/webp"
    return "image/png"


class TelegramMediaClient:
    """Client async `httpx` gửi tin nhắn, media, album & thao tác chỉnh sửa tin nhắn trực tiếp trên Telegram Bot API."""

    def __init__(
        self,
        bot_token: str,
        *,
        api_root: str = "https://api.telegram.org",
        timeout: float = 30.0,
        client_factory: Callable[[float], Any] | None = None,
    ) -> None:
        self.bot_token = str(bot_token or "").strip()
        self.api_root = str(api_root or "https://api.telegram.org").rstrip("/")
        self.timeout = float(timeout)
        self._client_factory = client_factory or (lambda t: httpx.AsyncClient(timeout=t))

    def _api_url(self, method: str) -> str:
        return f"{self.api_root}/bot{self.bot_token}/{method}"

    def _make_client(self, timeout: float | None = None) -> Any:
        return self._client_factory(self.timeout if timeout is None else float(timeout))

    async def _post_with_429_retry(
        self,
        client: Any,
        method: str,
        *,
        json_payload: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        files: dict[str, Any] | None = None,
    ) -> Any:
        url = self._api_url(method)
        kwargs: dict[str, Any] = {}
        if json_payload is not None:
            kwargs["json"] = json_payload
        if data is not None:
            kwargs["data"] = data
        if files is not None:
            kwargs["files"] = files
        resp = await client.post(url, **kwargs)
        retry_after = _extract_retry_after(resp)
        if retry_after is not None:
            await asyncio.sleep(retry_after)
            resp = await client.post(url, **kwargs)
        return resp

    async def send_chat_action(
        self,
        chat_id: str | int,
        action: Literal["typing", "upload_photo", "upload_document"] = "typing",
    ) -> bool:
        if not self.bot_token:
            return False
        try:
            async with self._make_client(min(self.timeout, 10.0)) as client:
                resp = await client.post(
                    self._api_url("sendChatAction"),
                    json={"chat_id": str(chat_id), "action": action},
                )
                return resp.status_code == 200
        except Exception as exc:
            logger.debug("sendChatAction(%s) lỗi: %s", action, redact_telegram_token(exc))
            return False

    async def send_message(
        self,
        chat_id: str | int,
        text: str,
        *,
        parse_mode: str | None = "HTML",
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> MediaSendResult:
        if not self.bot_token:
            return MediaSendResult(ok=False, error="Missing bot_token")
        parts = split_telegram_html(text or "", max_len=3900)
        if not parts:
            return MediaSendResult(ok=True, status_code=200)

        sent_ids: list[int] = []
        all_ok = True
        last_status = 200
        last_err = ""
        try:
            async with self._make_client() as client:
                for idx, part in enumerate(parts):
                    payload: dict[str, Any] = {"chat_id": str(chat_id), "text": part}
                    if parse_mode:
                        payload["parse_mode"] = parse_mode
                    if buttons and idx == len(parts) - 1:
                        payload["reply_markup"] = {"inline_keyboard": buttons}

                    resp = await self._post_with_429_retry(client, "sendMessage", json_payload=payload)
                    if resp.status_code == 400 and parse_mode:
                        plain_payload: dict[str, Any] = {
                            "chat_id": str(chat_id),
                            "text": _strip_html(part)[:TG_MAX_TEXT_LEN],
                        }
                        if "reply_markup" in payload:
                            plain_payload["reply_markup"] = payload["reply_markup"]
                        resp = await self._post_with_429_retry(client, "sendMessage", json_payload=plain_payload)

                    last_status = int(resp.status_code)
                    if resp.status_code == 200:
                        mid = _extract_message_id(_extract_json(resp))
                        if mid is not None:
                            sent_ids.append(mid)
                    else:
                        all_ok = False
                        last_err = redact_telegram_token(resp.text[:240])
                        logger.warning("Telegram sendMessage HTTP %s: %s", resp.status_code, last_err)
        except Exception as exc:
            safe_err = redact_telegram_token(exc)
            logger.warning("Telegram sendMessage failed: %s", safe_err)
            return MediaSendResult(
                ok=False,
                message_id=sent_ids[-1] if sent_ids else None,
                message_ids=tuple(sent_ids),
                status_code=last_status if last_status != 200 else 0,
                error=safe_err,
            )

        return MediaSendResult(
            ok=all_ok,
            message_id=sent_ids[-1] if sent_ids else None,
            message_ids=tuple(sent_ids),
            status_code=last_status,
            error=last_err,
        )

    async def edit_message_text(
        self,
        chat_id: str | int,
        message_id: int,
        text: str,
        *,
        parse_mode: str | None = "HTML",
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> MediaSendResult:
        if not self.bot_token:
            return MediaSendResult(ok=False, error="Missing bot_token")
        if not message_id or len(text or "") > TG_MAX_TEXT_LEN:
            return await self.send_message(chat_id, text, parse_mode=parse_mode, buttons=buttons)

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
            async with self._make_client() as client:
                resp = await self._post_with_429_retry(client, "editMessageText", json_payload=payload)
                if resp.status_code == 200:
                    mid = _extract_message_id(_extract_json(resp)) or int(message_id)
                    return MediaSendResult(ok=True, message_id=mid, message_ids=(mid,), status_code=200)
                if resp.status_code == 400 and "message is not modified" in resp.text.lower():
                    mid = int(message_id)
                    return MediaSendResult(ok=True, message_id=mid, message_ids=(mid,), status_code=400)
                if resp.status_code == 400 and parse_mode:
                    plain_payload: dict[str, Any] = {
                        "chat_id": str(chat_id),
                        "message_id": int(message_id),
                        "text": _strip_html(text),
                    }
                    if buttons:
                        plain_payload["reply_markup"] = {"inline_keyboard": buttons}
                    resp2 = await self._post_with_429_retry(client, "editMessageText", json_payload=plain_payload)
                    if resp2.status_code == 200:
                        mid = _extract_message_id(_extract_json(resp2)) or int(message_id)
                        return MediaSendResult(ok=True, message_id=mid, message_ids=(mid,), status_code=200)
                    if resp2.status_code == 400 and "message is not modified" in resp2.text.lower():
                        mid = int(message_id)
                        return MediaSendResult(ok=True, message_id=mid, message_ids=(mid,), status_code=400)
                    resp = resp2
                err = redact_telegram_token(resp.text[:240])
                logger.warning("Telegram editMessageText HTTP %s: %s", resp.status_code, err)
                return MediaSendResult(ok=False, status_code=int(resp.status_code), error=err)
        except Exception as exc:
            safe_err = redact_telegram_token(exc)
            logger.warning("Telegram editMessageText failed: %s", safe_err)
            return MediaSendResult(ok=False, error=safe_err)

    async def send_photo(
        self,
        chat_id: str | int,
        photo_bytes: bytes,
        *,
        filename: str = "card.png",
        caption: str = "",
        parse_mode: str | None = "HTML",
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> MediaSendResult:
        if not self.bot_token or not photo_bytes:
            return MediaSendResult(ok=False, error="Missing bot_token or photo_bytes")

        safe_caption = truncate_tg_caption(caption, TG_MAX_CAPTION_LEN) if caption else ""
        data: dict[str, str] = {"chat_id": str(chat_id)}
        if safe_caption:
            data["caption"] = safe_caption
            if parse_mode:
                data["parse_mode"] = parse_mode
        if buttons:
            data["reply_markup"] = json.dumps({"inline_keyboard": buttons}, ensure_ascii=False)

        mime = _guess_image_mime(filename)
        try:
            async with self._make_client() as client:
                resp = await self._post_with_429_retry(
                    client,
                    "sendPhoto",
                    data=data,
                    files={"photo": (filename, photo_bytes, mime)},
                )
                if resp.status_code == 400 and parse_mode and safe_caption:
                    plain_data = {k: v for k, v in data.items() if k != "parse_mode"}
                    plain_data["caption"] = truncate_tg_caption(_strip_html(caption), TG_MAX_CAPTION_LEN)
                    resp = await self._post_with_429_retry(
                        client,
                        "sendPhoto",
                        data=plain_data,
                        files={"photo": (filename, photo_bytes, mime)},
                    )
                if resp.status_code == 200:
                    mid = _extract_message_id(_extract_json(resp))
                    return MediaSendResult(
                        ok=True,
                        message_id=mid,
                        message_ids=(mid,) if mid is not None else (),
                        status_code=200,
                    )
                err = redact_telegram_token(resp.text[:240])
                logger.warning("Telegram sendPhoto HTTP %s: %s", resp.status_code, err)
                return MediaSendResult(ok=False, status_code=int(resp.status_code), error=err)
        except Exception as exc:
            safe_err = redact_telegram_token(exc)
            logger.warning("Telegram sendPhoto failed: %s", safe_err)
            return MediaSendResult(ok=False, error=safe_err)

    async def send_media_group(
        self,
        chat_id: str | int,
        items: list[MediaGroupItem],
        *,
        max_items: int = 5,
    ) -> MediaSendResult:
        if not self.bot_token:
            return MediaSendResult(ok=False, error="Missing bot_token")
        cap = max(1, min(int(max_items), _TG_MAX_MEDIA_GROUP_ITEMS))
        selected = [it for it in (items or []) if isinstance(it, MediaGroupItem) and it.photo_bytes][:cap]
        if not selected:
            return MediaSendResult(ok=False, error="No photo items to send")
        if len(selected) == 1:
            only = selected[0]
            return await self.send_photo(
                chat_id,
                only.photo_bytes,
                filename=only.filename or "card.png",
                caption=only.caption,
                parse_mode=only.parse_mode or None,
            )

        def _build_multipart(*, allow_parse_mode: bool) -> tuple[dict[str, Any], dict[str, tuple[str, bytes, str]]]:
            media_entries: list[dict[str, Any]] = []
            files_map: dict[str, tuple[str, bytes, str]] = {}
            for idx, item in enumerate(selected):
                key = f"photo_{idx}"
                fname = item.filename or f"photo_{idx}.png"
                entry: dict[str, Any] = {"type": "photo", "media": f"attach://{key}"}
                if item.caption:
                    if allow_parse_mode and item.parse_mode:
                        entry["caption"] = truncate_tg_caption(item.caption, TG_MAX_CAPTION_LEN)
                        entry["parse_mode"] = item.parse_mode
                    else:
                        entry["caption"] = truncate_tg_caption(_strip_html(item.caption), TG_MAX_CAPTION_LEN)
                media_entries.append(entry)
                files_map[key] = (fname, item.photo_bytes, _guess_image_mime(fname))
            return {"chat_id": str(chat_id), "media": json.dumps(media_entries, ensure_ascii=False)}, files_map

        try:
            async with self._make_client() as client:
                data, files = _build_multipart(allow_parse_mode=True)
                resp = await self._post_with_429_retry(client, "sendMediaGroup", data=data, files=files)
                if resp.status_code == 400 and any(it.caption and it.parse_mode for it in selected):
                    data2, files2 = _build_multipart(allow_parse_mode=False)
                    resp = await self._post_with_429_retry(client, "sendMediaGroup", data=data2, files=files2)
                if resp.status_code == 200:
                    mids = _extract_message_ids(_extract_json(resp))
                    return MediaSendResult(
                        ok=True,
                        message_id=mids[-1] if mids else None,
                        message_ids=mids,
                        status_code=200,
                    )
                err = redact_telegram_token(resp.text[:240])
                logger.warning("Telegram sendMediaGroup HTTP %s: %s", resp.status_code, err)
                return MediaSendResult(ok=False, status_code=int(resp.status_code), error=err)
        except Exception as exc:
            safe_err = redact_telegram_token(exc)
            logger.warning("Telegram sendMediaGroup failed: %s", safe_err)
            return MediaSendResult(ok=False, error=safe_err)

    async def send_document(
        self,
        chat_id: str | int,
        file_bytes: bytes,
        *,
        filename: str,
        caption: str = "",
        parse_mode: str | None = "HTML",
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> MediaSendResult:
        if not self.bot_token or not file_bytes:
            return MediaSendResult(ok=False, error="Missing bot_token or file_bytes")
        if len(file_bytes) > _TG_MAX_DOCUMENT_BYTES:
            return MediaSendResult(ok=False, error="Tệp vượt quá giới hạn 48 MiB của Telegram.")

        safe_caption = truncate_tg_caption(caption, TG_MAX_CAPTION_LEN) if caption else ""
        data: dict[str, str] = {"chat_id": str(chat_id)}
        if safe_caption:
            data["caption"] = safe_caption
            if parse_mode:
                data["parse_mode"] = parse_mode
        if buttons:
            data["reply_markup"] = json.dumps({"inline_keyboard": buttons}, ensure_ascii=False)

        try:
            async with self._make_client() as client:
                resp = await self._post_with_429_retry(
                    client,
                    "sendDocument",
                    data=data,
                    files={"document": (filename, file_bytes)},
                )
                if resp.status_code == 400 and parse_mode and safe_caption:
                    plain_data = {k: v for k, v in data.items() if k != "parse_mode"}
                    plain_data["caption"] = truncate_tg_caption(_strip_html(caption), TG_MAX_CAPTION_LEN)
                    resp = await self._post_with_429_retry(
                        client,
                        "sendDocument",
                        data=plain_data,
                        files={"document": (filename, file_bytes)},
                    )
                if resp.status_code == 200:
                    mid = _extract_message_id(_extract_json(resp))
                    return MediaSendResult(
                        ok=True,
                        message_id=mid,
                        message_ids=(mid,) if mid is not None else (),
                        status_code=200,
                    )
                err = redact_telegram_token(resp.text[:240])
                logger.warning("Telegram sendDocument HTTP %s: %s", resp.status_code, err)
                return MediaSendResult(ok=False, status_code=int(resp.status_code), error=err)
        except Exception as exc:
            safe_err = redact_telegram_token(exc)
            logger.warning("Telegram sendDocument failed: %s", safe_err)
            return MediaSendResult(ok=False, error=safe_err)


async def send_chat_action(
    bot_token: str,
    chat_id: str | int,
    action: Literal["typing", "upload_photo", "upload_document"] = "typing",
    *,
    api_root: str = "https://api.telegram.org",
    timeout: float = 10.0,
    client_factory: Callable[[float], Any] | None = None,
) -> bool:
    client = TelegramMediaClient(bot_token, api_root=api_root, timeout=timeout, client_factory=client_factory)
    return await client.send_chat_action(chat_id, action=action)


async def send_photo(
    bot_token: str,
    chat_id: str | int,
    photo_bytes: bytes,
    *,
    filename: str = "card.png",
    caption: str = "",
    parse_mode: str | None = "HTML",
    buttons: list[list[dict[str, str]]] | None = None,
    api_root: str = "https://api.telegram.org",
    timeout: float = 30.0,
    client_factory: Callable[[float], Any] | None = None,
) -> MediaSendResult:
    client = TelegramMediaClient(bot_token, api_root=api_root, timeout=timeout, client_factory=client_factory)
    return await client.send_photo(
        chat_id,
        photo_bytes,
        filename=filename,
        caption=caption,
        parse_mode=parse_mode,
        buttons=buttons,
    )


async def send_media_group(
    bot_token: str,
    chat_id: str | int,
    items: list[MediaGroupItem],
    *,
    max_items: int = 5,
    api_root: str = "https://api.telegram.org",
    timeout: float = 45.0,
    client_factory: Callable[[float], Any] | None = None,
) -> MediaSendResult:
    client = TelegramMediaClient(bot_token, api_root=api_root, timeout=timeout, client_factory=client_factory)
    return await client.send_media_group(chat_id, items, max_items=max_items)


async def send_document(
    bot_token: str,
    chat_id: str | int,
    file_bytes: bytes,
    *,
    filename: str,
    caption: str = "",
    parse_mode: str | None = "HTML",
    buttons: list[list[dict[str, str]]] | None = None,
    api_root: str = "https://api.telegram.org",
    timeout: float = 45.0,
    client_factory: Callable[[float], Any] | None = None,
) -> MediaSendResult:
    client = TelegramMediaClient(bot_token, api_root=api_root, timeout=timeout, client_factory=client_factory)
    return await client.send_document(
        chat_id,
        file_bytes,
        filename=filename,
        caption=caption,
        parse_mode=parse_mode,
        buttons=buttons,
    )


class LiveProgressMessage:
    """Thông điệp tiến độ cập nhật tại chỗ với dedupe và throttle >= 1.2s chống 429."""

    def __init__(
        self,
        media: TelegramMediaClient,
        chat_id: str | int,
        *,
        min_interval_sec: float = 1.2,
        parse_mode: str = "HTML",
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.media = media
        self.chat_id = chat_id
        self.min_interval_sec = max(_DEFAULT_MIN_PROGRESS_INTERVAL, float(min_interval_sec))
        self.parse_mode = parse_mode
        self._clock = clock or time.monotonic
        self._message_id: int | None = None
        self._last_text: str = ""
        self._last_edit_ts: float = 0.0
        self._finished: bool = False

    @property
    def message_id(self) -> int | None:
        return self._message_id

    async def start(
        self,
        initial_text: str,
        *,
        action: Literal["typing", "upload_photo", "upload_document"] = "typing",
    ) -> int | None:
        await self.media.send_chat_action(self.chat_id, action=action)
        res = await self.media.send_message(self.chat_id, initial_text, parse_mode=self.parse_mode)
        if res.ok and res.message_id is not None:
            self._message_id = res.message_id
            self._last_text = initial_text
            self._last_edit_ts = float(self._clock())
        return self._message_id

    async def update(self, text: str, *, force: bool = False) -> bool:
        if self._finished or not text or text == self._last_text:
            return False
        now = float(self._clock())
        if not force and self._last_edit_ts > 0.0 and (now - self._last_edit_ts) < self.min_interval_sec:
            return False
        if self._message_id is None:
            return (await self.start(text)) is not None
        res = await self.media.edit_message_text(
            self.chat_id,
            self._message_id,
            text,
            parse_mode=self.parse_mode,
        )
        if res.ok:
            self._last_text = text
            self._last_edit_ts = float(self._clock())
            return True
        return False

    async def finish(
        self,
        final_text: str,
        *,
        buttons: list[list[dict[str, str]]] | None = None,
    ) -> MediaSendResult:
        self._finished = True
        if self._message_id is not None and len(final_text or "") <= TG_MAX_TEXT_LEN:
            res = await self.media.edit_message_text(
                self.chat_id,
                self._message_id,
                final_text,
                parse_mode=self.parse_mode,
                buttons=buttons,
            )
            if res.ok:
                self._last_text = final_text
                self._last_edit_ts = float(self._clock())
                return res
        return await self.media.send_message(
            self.chat_id,
            final_text,
            parse_mode=self.parse_mode,
            buttons=buttons,
        )

    def make_sync_progress_cb(self, loop: asyncio.AbstractEventLoop) -> Callable[[str, dict[str, Any]], None]:
        """Tạo callback thread-safe cho hàm sync chạy trong `asyncio.to_thread`."""

        def _on_progress(stage: str, payload: dict[str, Any]) -> None:
            if self._finished or loop.is_closed():
                return
            info = payload if isinstance(payload, dict) else {}
            detail = str(info.get("message") or info.get("detail") or info.get("tool") or "").strip()
            clean_stage = normalize_tcvn6909(str(stage or "processing")).strip()
            clean_detail = normalize_tcvn6909(detail).strip()
            if self.parse_mode == "HTML":
                msg = f"⏳ <b>{escape_tg_html(clean_stage)}</b>"
                if clean_detail:
                    msg += f"\n<i>{escape_tg_html(clean_detail)}</i>"
            else:
                msg = f"⏳ {clean_stage}" + (f" — {clean_detail}" if clean_detail else "")
            force = bool(info.get("force", False))
            try:
                fut = asyncio.run_coroutine_threadsafe(self.update(msg, force=force), loop)
                fut.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)
            except Exception as exc:
                logger.debug("Bỏ qua callback tiến độ khi loop đóng: %s", redact_telegram_token(exc))

        return _on_progress


def _safe_slug(val: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "_", str(val or "").strip()).strip("_")
    return cleaned[:40] or "card"


def _fmt_vnd(val: float) -> str:
    return f"{int(round(float(val or 0.0))):,} đ".replace(",", ".")


def _fmt_usd(val: float) -> str:
    return f"${float(val or 0.0):,.0f}"


def _load_vietnamese_font(size: int = 16, bold: bool = False) -> Any:
    """Tìm font TrueType hỗ trợ tiếng Việt Unicode dựng sẵn trên Windows/Linux."""
    if not _HAS_PILLOW or ImageFont is None:
        return None
    candidates: list[str] = (
        [
            r"C:\Windows\Fonts\arialbd.ttf",
            r"C:\Windows\Fonts\segoeuib.ttf",
            r"C:\Windows\Fonts\timesbd.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf",
        ]
        if bold
        else [
            r"C:\Windows\Fonts\arial.ttf",
            r"C:\Windows\Fonts\segoeui.ttf",
            r"C:\Windows\Fonts\times.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        ]
    )
    for fp in candidates:
        p = Path(fp)
        if p.is_file():
            try:
                return ImageFont.truetype(str(p), size=size)
            except Exception as exc:
                logger.debug("Không nạp được font %s: %s", fp, exc)
    return ImageFont.load_default()


def _text_wh(draw: Any, text: str, font: Any) -> tuple[int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    return max(1, int(bbox[2] - bbox[0])), max(1, int(bbox[3] - bbox[1]))


def _draw_pill(
    draw: Any,
    box: tuple[int, int, int, int],
    text: str,
    *,
    fill: tuple[int, int, int],
    text_color: tuple[int, int, int],
    font: Any,
) -> None:
    draw.rounded_rectangle(box, radius=14, fill=fill)
    tw, th = _text_wh(draw, text, font)
    x0, y0, x1, y1 = box
    draw.text((x0 + max(8, (x1 - x0 - tw) // 2), y0 + max(4, (y1 - y0 - th) // 2) - 1), text, fill=text_color, font=font)


def _truncate_line(text: str, max_len: int = 44) -> str:
    s = normalize_tcvn6909(str(text or "")).strip()
    return s if len(s) <= max_len else f"{s[: max_len - 1]}…"


def render_hitl2_kpi_card(
    task_id: str,
    company_name: str,
    *,
    docs_passed: int,
    docs_total: int,
    forms_count: int = 0,
    qa_score_pct: float | None = None,
    systems: list[str] | None = None,
    duration_sec: float | None = None,
) -> VisualCardResult:
    """Tạo thẻ PNG tổng kết HITL #2 (hoặc fallback HTML khi thiếu Pillow)."""
    clean_tid = normalize_tcvn6909(str(task_id or "ISO-TASK")).strip()
    clean_co = normalize_tcvn6909(str(company_name or "Doanh nghiệp")).strip()
    passed = max(0, int(docs_passed))
    total = max(0, int(docs_total))
    pct = float(qa_score_pct) if qa_score_pct is not None else (round((passed / total) * 100.0, 1) if total > 0 else 100.0)
    sys_list = [normalize_tcvn6909(str(s)).strip() for s in (systems or []) if str(s or "").strip()]
    sys_text = ", ".join(sys_list) if sys_list else "ISO Management System"
    dur_text = f"{duration_sec:.1f}s" if duration_sec is not None else "—"

    sections = [
        f"🏢 <b>Công ty:</b> {escape_tg_html(clean_co)}\n🆔 <b>Mã đợt:</b> <code>{escape_tg_html(clean_tid)}</code>",
        f"✅ <b>QA đạt:</b> <b>{passed}/{total}</b> tài liệu ({pct:.1f}%)\n📋 <b>Biểu mẫu HITL #3:</b> <b>{int(forms_count)}</b>",
        f"🏷️ <b>Hệ thống:</b> {escape_tg_html(sys_text)}\n⏱️ <b>Thời gian chạy:</b> {escape_tg_html(dur_text)}",
    ]
    fallback_html = render_mobile_card(
        "HOÀN TẤT XUẤT HỒ SƠ HITL #2",
        sections,
        subtitle=f"KPI {passed}/{total} tài liệu đạt chuẩn TCVN 6909",
        footer="Chọn tải ZIP, từng file hoặc chuyển sang HITL #3 bên dưới",
    )
    caption_html = truncate_tg_caption(
        f"✅ <b>HITL #2 • {escape_tg_html(clean_tid)}</b>\n"
        f"🏢 {escape_tg_html(clean_co)}\n"
        f"📊 KPI: <b>{passed}/{total}</b> đạt QA ({pct:.1f}%) • 📋 {int(forms_count)} biểu mẫu • 🏷️ {escape_tg_html(sys_text)}",
        TG_MAX_CAPTION_LEN,
    )
    filename = f"hitl2_{_safe_slug(clean_tid)}.png"

    if not _HAS_PILLOW or Image is None or ImageDraw is None:
        return VisualCardResult(
            png_bytes=None,
            filename=filename,
            caption_html=caption_html,
            fallback_html=fallback_html,
            rendered_with_pillow=False,
        )

    w, h = 1080, 620
    img = Image.new("RGB", (w, h), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    f_title = _load_vietnamese_font(28, bold=True)
    f_sub = _load_vietnamese_font(18, bold=False)
    f_kpi = _load_vietnamese_font(54, bold=True)
    f_lbl = _load_vietnamese_font(18, bold=True)
    f_body = _load_vietnamese_font(17, bold=False)

    draw.rectangle([0, 0, w, 132], fill=(15, 23, 42))
    draw.text((40, 28), "TỔNG KẾT XUẤT HỒ SƠ HITL #2", fill=(255, 255, 255), font=f_title)
    draw.text((40, 74), _truncate_line(f"{clean_co}  •  {clean_tid}", 64), fill=(148, 163, 184), font=f_sub)

    badge_fill = (5, 150, 105) if total == 0 or passed == total else (217, 119, 6)
    _draw_pill(draw, (w - 250, 34, w - 40, 96), f"QA {pct:.0f}%", fill=badge_fill, text_color=(255, 255, 255), font=f_lbl)

    # KPI panel left
    draw.rounded_rectangle([40, 164, 420, 412], radius=18, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.text((68, 190), "TÀI LIỆU ĐẠT QA", fill=(100, 116, 139), font=f_lbl)
    draw.text((68, 238), f"{passed}/{total}", fill=(15, 23, 42), font=f_kpi)
    bar_x0, bar_y0, bar_x1, bar_y1 = 68, 336, 392, 356
    draw.rounded_rectangle([bar_x0, bar_y0, bar_x1, bar_y1], radius=10, fill=(226, 232, 240))
    fill_w = int((bar_x1 - bar_x0) * max(0.0, min(1.0, pct / 100.0)))
    if fill_w > 0:
        draw.rounded_rectangle([bar_x0, bar_y0, bar_x0 + fill_w, bar_y1], radius=10, fill=badge_fill)
    draw.text((68, 370), f"Tỷ lệ đạt chuẩn: {pct:.1f}%", fill=(51, 65, 85), font=f_body)

    # Right summary panel
    draw.rounded_rectangle([448, 164, w - 40, 412], radius=18, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.text((478, 190), "CHI TIẾT ĐỢT XÂY DỰNG", fill=(100, 116, 139), font=f_lbl)
    draw.text((478, 236), _truncate_line(f"Hệ thống: {sys_text}", 46), fill=(15, 23, 42), font=f_body)
    draw.text((478, 278), f"Biểu mẫu HITL #3 sẵn sàng: {int(forms_count)}", fill=(15, 23, 42), font=f_body)
    draw.text((478, 320), f"Thời gian xử lý: {dur_text}", fill=(15, 23, 42), font=f_body)
    draw.text((478, 362), f"Mã đợt: {_truncate_line(clean_tid, 32)}", fill=(29, 78, 216), font=f_lbl)

    # Bottom footer strip
    draw.rounded_rectangle([40, 444, w - 40, 564], radius=16, fill=(239, 246, 255), outline=(191, 219, 254), width=2)
    draw.text((68, 470), "Sẵn sàng bàn giao qua Telegram & Web SPA", fill=(30, 64, 175), font=f_lbl)
    draw.text((68, 506), "Hỗ trợ tải trọn bộ .zip, từng tệp .docx TCVN 6909 và phê duyệt nhanh HITL #3.", fill=(51, 65, 85), font=f_body)

    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return VisualCardResult(
        png_bytes=buf.getvalue(),
        filename=filename,
        caption_html=caption_html,
        fallback_html=fallback_html,
        rendered_with_pillow=True,
    )


def render_sales_quotation_comparison_card(
    session_id: str,
    company_name: str,
    *,
    pa1_vnd: float,
    pa1_usd: float,
    pa2_vnd: float,
    pa2_usd: float,
    discount_pct: float = 0.0,
    scale_label: str = "",
    standards: list[str] | None = None,
    lifecycle_status: str = "",
) -> VisualCardResult:
    """Tạo thẻ PNG so sánh 2 phương án báo giá PA1 vs PA2 (hoặc fallback HTML khi thiếu Pillow)."""
    clean_sid = normalize_tcvn6909(str(session_id or "SLS-SESSION")).strip()
    clean_co = normalize_tcvn6909(str(company_name or "Doanh nghiệp")).strip()
    std_list = [normalize_tcvn6909(str(s)).strip() for s in (standards or []) if str(s or "").strip()]
    std_text = ", ".join(std_list) if std_list else "ISO Standards"
    scale_txt = normalize_tcvn6909(scale_label).strip() or "Theo quy mô khảo sát"
    status_txt = normalize_tcvn6909(lifecycle_status).strip() or "DRAFT"
    delta_vnd = max(0.0, float(pa1_vnd) - float(pa2_vnd))

    sections = [
        f"🏢 <b>Khách hàng:</b> {escape_tg_html(clean_co)}\n🆔 <b>Phiên:</b> <code>{escape_tg_html(clean_sid)}</code> • <b>Trạng thái:</b> <code>{escape_tg_html(status_txt)}</code>",
        f"🅰️ <b>Phương án 1 (Chuẩn):</b> <b>{_fmt_vnd(pa1_vnd)}</b> ({_fmt_usd(pa1_usd)})\n🅱️ <b>Phương án 2 (Tối ưu):</b> <b>{_fmt_vnd(pa2_vnd)}</b> ({_fmt_usd(pa2_usd)})",
        f"🏷️ <b>Chiết khấu:</b> {float(discount_pct):.1f}% (Chênh lệch {_fmt_vnd(delta_vnd)})\n📏 <b>Quy mô:</b> {escape_tg_html(scale_txt)}\n📘 <b>Tiêu chuẩn:</b> {escape_tg_html(std_text)}",
    ]
    fallback_html = render_mobile_card(
        "SO SÁNH 2 PHƯƠNG ÁN BÁO GIÁ (PA1 vs PA2)",
        sections,
        subtitle=f"{clean_co} • {std_text}",
        footer="Chọn xuất bộ tài liệu Sales hoặc chốt phương án cuối",
    )
    caption_html = truncate_tg_caption(
        f"📊 <b>BÁO GIÁ PA1 vs PA2 • {escape_tg_html(clean_sid)}</b>\n"
        f"🏢 {escape_tg_html(clean_co)}\n"
        f"🅰️ PA1: <b>{_fmt_vnd(pa1_vnd)}</b> ({_fmt_usd(pa1_usd)})\n"
        f"🅱️ PA2: <b>{_fmt_vnd(pa2_vnd)}</b> ({_fmt_usd(pa2_usd)}) • CK {float(discount_pct):.1f}%",
        TG_MAX_CAPTION_LEN,
    )
    filename = f"sales_pa_{_safe_slug(clean_sid)}.png"

    if not _HAS_PILLOW or Image is None or ImageDraw is None:
        return VisualCardResult(
            png_bytes=None,
            filename=filename,
            caption_html=caption_html,
            fallback_html=fallback_html,
            rendered_with_pillow=False,
        )

    w, h = 1080, 640
    img = Image.new("RGB", (w, h), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    f_title = _load_vietnamese_font(26, bold=True)
    f_sub = _load_vietnamese_font(18, bold=False)
    f_price = _load_vietnamese_font(34, bold=True)
    f_lbl = _load_vietnamese_font(18, bold=True)
    f_body = _load_vietnamese_font(17, bold=False)

    draw.rectangle([0, 0, w, 128], fill=(15, 23, 42))
    draw.text((40, 26), "SO SÁNH 2 PHƯƠNG ÁN BÁO GIÁ ISO", fill=(255, 255, 255), font=f_title)
    draw.text((40, 72), _truncate_line(f"{clean_co}  •  {clean_sid}", 64), fill=(148, 163, 184), font=f_sub)
    _draw_pill(draw, (w - 250, 34, w - 40, 92), _truncate_line(status_txt, 14), fill=(29, 78, 216), text_color=(255, 255, 255), font=f_lbl)

    # PA1 card
    draw.rounded_rectangle([40, 160, 524, 430], radius=18, fill=(255, 255, 255), outline=(203, 213, 225), width=2)
    _draw_pill(draw, (64, 186, 280, 228), "PHƯƠNG ÁN 1", fill=(226, 232, 240), text_color=(30, 41, 59), font=f_lbl)
    draw.text((64, 254), _fmt_vnd(pa1_vnd), fill=(15, 23, 42), font=f_price)
    draw.text((64, 308), f"Quy đổi: {_fmt_usd(pa1_usd)}", fill=(71, 85, 105), font=f_sub)
    draw.text((64, 354), "Gói triển khai đầy đủ theo khung chuẩn", fill=(100, 116, 139), font=f_body)

    # PA2 card
    draw.rounded_rectangle([556, 160, w - 40, 430], radius=18, fill=(236, 253, 245), outline=(16, 185, 129), width=3)
    _draw_pill(draw, (580, 186, 860, 228), f"PHƯƠNG ÁN 2 (CK {float(discount_pct):.1f}%)", fill=(5, 150, 105), text_color=(255, 255, 255), font=f_lbl)
    draw.text((580, 254), _fmt_vnd(pa2_vnd), fill=(6, 78, 59), font=f_price)
    draw.text((580, 308), f"Quy đổi: {_fmt_usd(pa2_usd)}", fill=(4, 120, 87), font=f_sub)
    draw.text((580, 354), f"Tiết kiệm: {_fmt_vnd(delta_vnd)}", fill=(5, 150, 105), font=f_lbl)

    # Footer metadata
    draw.rounded_rectangle([40, 462, w - 40, 588], radius=16, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.text((68, 486), _truncate_line(f"Tiêu chuẩn: {std_text}", 72), fill=(15, 23, 42), font=f_lbl)
    draw.text((68, 526), _truncate_line(f"Quy mô áp dụng: {scale_txt}", 72), fill=(71, 85, 105), font=f_body)

    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return VisualCardResult(
        png_bytes=buf.getvalue(),
        filename=filename,
        caption_html=caption_html,
        fallback_html=fallback_html,
        rendered_with_pillow=True,
    )


def render_sk17_health_card(
    coherence_score: int,
    status: str,
    *,
    skills_score: int,
    vault_score: int,
    rag_score: int,
    telemetry_score: int,
    findings_count: int = 0,
    generated_at: str = "",
) -> VisualCardResult:
    """Tạo thẻ PNG sức khỏe hệ thống SK-17 (4 trụ cột /25) hoặc fallback HTML khi thiếu Pillow."""
    total = max(0, min(100, int(coherence_score)))
    clean_status = normalize_tcvn6909(str(status or "UNKNOWN")).strip().upper()
    clean_ts = normalize_tcvn6909(str(generated_at or "Mới nhất")).strip()
    pillars: tuple[tuple[str, int], ...] = (
        ("Skills Parity", max(0, min(25, int(skills_score)))),
        ("Python Vault", max(0, min(25, int(vault_score)))),
        ("RAG Health", max(0, min(25, int(rag_score)))),
        ("Telemetry Resilience", max(0, min(25, int(telemetry_score)))),
    )

    pillar_lines = "\n".join(f"• <b>{escape_tg_html(name)}:</b> {val}/25" for name, val in pillars)
    sections = [
        f"🩺 <b>Điểm tổng hợp SK-17:</b> <b>{total}/100</b> (<code>{escape_tg_html(clean_status)}</code>)",
        pillar_lines,
        f"🔎 <b>Phát hiện (Findings):</b> <b>{int(findings_count)}</b>\n🕒 <b>Thời điểm:</b> {escape_tg_html(clean_ts)}",
    ]
    fallback_html = render_mobile_card(
        "KIỂM TRA SỨC KHỎE HỆ THỐNG SK-17",
        sections,
        subtitle="4 trụ cột đánh giá đồng bộ nền tảng",
        footer="Dùng Giám sát Nghiên cứu để xử lý các khuyến nghị nếu có",
    )
    caption_html = truncate_tg_caption(
        f"🩺 <b>SK-17 SYSTEM HEALTH: {total}/100 ({escape_tg_html(clean_status)})</b>\n"
        f"Skills {pillars[0][1]}/25 • Vault {pillars[1][1]}/25 • RAG {pillars[2][1]}/25 • Telemetry {pillars[3][1]}/25\n"
        f"🔎 Findings: {int(findings_count)}",
        TG_MAX_CAPTION_LEN,
    )
    filename = "sk17_health_card.png"

    if not _HAS_PILLOW or Image is None or ImageDraw is None:
        return VisualCardResult(
            png_bytes=None,
            filename=filename,
            caption_html=caption_html,
            fallback_html=fallback_html,
            rendered_with_pillow=False,
        )

    w, h = 1080, 640
    img = Image.new("RGB", (w, h), color=(248, 250, 252))
    draw = ImageDraw.Draw(img)
    f_title = _load_vietnamese_font(26, bold=True)
    f_sub = _load_vietnamese_font(18, bold=False)
    f_score = _load_vietnamese_font(56, bold=True)
    f_lbl = _load_vietnamese_font(18, bold=True)
    f_body = _load_vietnamese_font(17, bold=False)

    draw.rectangle([0, 0, w, 128], fill=(15, 23, 42))
    draw.text((40, 26), "BÁO CÁO SỨC KHỎE HỆ THỐNG SK-17", fill=(255, 255, 255), font=f_title)
    draw.text((40, 72), _truncate_line(f"Cập nhật: {clean_ts}  •  Phát hiện: {int(findings_count)}", 64), fill=(148, 163, 184), font=f_sub)

    badge_rgb = (5, 150, 105) if total >= 80 else ((217, 119, 6) if total >= 60 else (220, 38, 38))
    _draw_pill(draw, (w - 250, 34, w - 40, 92), clean_status[:14], fill=badge_rgb, text_color=(255, 255, 255), font=f_lbl)

    # Left overall score card
    draw.rounded_rectangle([40, 160, 360, 580], radius=18, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.text((68, 194), "COHERENCE SCORE", fill=(100, 116, 139), font=f_lbl)
    draw.text((68, 252), f"{total}", fill=badge_rgb, font=f_score)
    draw.text((196, 282), "/ 100", fill=(100, 116, 139), font=f_title)
    draw.text((68, 368), f"Trạng thái: {clean_status}", fill=(15, 23, 42), font=f_lbl)
    draw.text((68, 412), f"Findings: {int(findings_count)}", fill=(71, 85, 105), font=f_body)
    draw.text((68, 456), "4 trụ cột × 25 điểm", fill=(100, 116, 139), font=f_body)

    # Right 4 pillars card
    draw.rounded_rectangle([388, 160, w - 40, 580], radius=18, fill=(255, 255, 255), outline=(226, 232, 240), width=2)
    draw.text((420, 190), "CHI TIẾT 4 TRỤ CỘT (/25)", fill=(100, 116, 139), font=f_lbl)

    y_cur = 242
    bar_x0, bar_x1 = 420, w - 150
    for name, val in pillars:
        draw.text((bar_x0, y_cur), name, fill=(15, 23, 42), font=f_lbl)
        draw.text((bar_x1 + 20, y_cur), f"{val}/25", fill=(30, 41, 59), font=f_lbl)
        by0, by1 = y_cur + 30, y_cur + 48
        draw.rounded_rectangle([bar_x0, by0, bar_x1, by1], radius=9, fill=(226, 232, 240))
        fw = int((bar_x1 - bar_x0) * (val / 25.0))
        bar_col = (5, 150, 105) if val >= 20 else ((217, 119, 6) if val >= 14 else (220, 38, 38))
        if fw > 0:
            draw.rounded_rectangle([bar_x0, by0, bar_x0 + fw, by1], radius=9, fill=bar_col)
        y_cur += 82

    buf = BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return VisualCardResult(
        png_bytes=buf.getvalue(),
        filename=filename,
        caption_html=caption_html,
        fallback_html=fallback_html,
        rendered_with_pillow=True,
    )


async def render_hitl2_kpi_card_async(
    task_id: str,
    company_name: str,
    *,
    docs_passed: int,
    docs_total: int,
    forms_count: int = 0,
    qa_score_pct: float | None = None,
    systems: list[str] | None = None,
    duration_sec: float | None = None,
) -> VisualCardResult:
    return await asyncio.to_thread(
        render_hitl2_kpi_card,
        task_id,
        company_name,
        docs_passed=docs_passed,
        docs_total=docs_total,
        forms_count=forms_count,
        qa_score_pct=qa_score_pct,
        systems=systems,
        duration_sec=duration_sec,
    )


async def render_sales_quotation_comparison_card_async(
    session_id: str,
    company_name: str,
    *,
    pa1_vnd: float,
    pa1_usd: float,
    pa2_vnd: float,
    pa2_usd: float,
    discount_pct: float = 0.0,
    scale_label: str = "",
    standards: list[str] | None = None,
    lifecycle_status: str = "",
) -> VisualCardResult:
    return await asyncio.to_thread(
        render_sales_quotation_comparison_card,
        session_id,
        company_name,
        pa1_vnd=pa1_vnd,
        pa1_usd=pa1_usd,
        pa2_vnd=pa2_vnd,
        pa2_usd=pa2_usd,
        discount_pct=discount_pct,
        scale_label=scale_label,
        standards=standards,
        lifecycle_status=lifecycle_status,
    )


async def render_sk17_health_card_async(
    coherence_score: int,
    status: str,
    *,
    skills_score: int,
    vault_score: int,
    rag_score: int,
    telemetry_score: int,
    findings_count: int = 0,
    generated_at: str = "",
) -> VisualCardResult:
    return await asyncio.to_thread(
        render_sk17_health_card,
        coherence_score,
        status,
        skills_score=skills_score,
        vault_score=vault_score,
        rag_score=rag_score,
        telemetry_score=telemetry_score,
        findings_count=findings_count,
        generated_at=generated_at,
    )
