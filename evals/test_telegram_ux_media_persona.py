"""Offline pytest suite for Telegram UX, Media, HMAC Callbacks, Granular RBAC & Photo Routing."""

from __future__ import annotations

import asyncio
import base64
import builtins
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
from types import SimpleNamespace
from typing import Any

import pytest

from api.gateways import base_gateway as bg_mod
from api.gateways import telegram_actions as ta_mod
from api.gateways import telegram_adapter as tg_mod
from api.gateways import telegram_media as tm_mod
from api.gateways import telegram_sales as ts_mod
from api.gateways import telegram_ui as ui_mod
from api.gateways import telegram_wizard as tw_mod
from api.gateways.base_gateway import (
    GatewayRuntimeConfig,
    sign_callback_payload,
    verify_callback_payload,
)
from api.gateways.telegram_adapter import TelegramGatewayAdapter, redact_telegram_token
from api.gateways.telegram_media import (
    LiveProgressMessage,
    MediaGroupItem,
    MediaSendResult,
    TelegramMediaClient,
    VisualCardResult,
    render_hitl2_kpi_card,
    render_hitl2_kpi_card_async,
    render_sales_quotation_comparison_card,
    render_sales_quotation_comparison_card_async,
    render_sk17_health_card,
    render_sk17_health_card_async,
    send_chat_action,
    send_document,
    send_media_group,
    send_photo,
)
from api.gateways.telegram_sales import (
    handle_hs_command,
    handle_quote_command,
    handle_sales_callback,
    handle_sales_media_intake,
    render_crm_view,
    render_sales_menu,
)
from api.gateways.telegram_ui import (
    TG_MAX_CAPTION_LEN,
    TG_MAX_TEXT_LEN,
    build_chat_next_step_buttons,
    build_pagination_row,
    escape_tg_html,
    frame_box,
    make_signed_button,
    pack_thumb_rows,
    render_forms_page,
    render_home_menu,
    render_mobile_card,
    set_selected_task,
    split_telegram_html,
    truncate_tg_caption,
)
from api.gateways.telegram_wizard import (
    clear_wizard_state,
    handle_wizard_callback,
    render_wizard_start,
    save_wizard_state,
)
from src.agents import chat_memory_agent as cma_mod
from src.agents.form_builder_agent import document_ast_sha256
from src.core import user_auth as ua_mod
from src.core.settings import get_settings
from src.core.state import (
    BannerMetadata,
    DocumentAST,
    OperationalFormDraft,
    OperationalFormField,
    QAReport,
)
from src.core.user_auth import UserAuthStore, UserPermissions, reset_user_auth_store
from src.knowledge import persistent_store as ps_mod
from src.knowledge import rag_pipeline as rp_mod
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import init_rag_schema
from src.knowledge.memory import ClientMemoryStore
from src.knowledge.persistent_store import PersistentWebMemoryStore
from src.knowledge.rag_pipeline import PartitionedAgenticRAG
from src.knowledge.staging_memory import KnowledgeStagingStore
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.schemas import CustomerIntakeInput, SessionPricingConfig
from src.tools.sales_chat_tools import SALES_ONLY_CHAT_TOOL_NAMES, execute_search_sales_hs_catalog

# Valid 1x1 transparent PNG for offline photo/media tests
_TINY_PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
_HMAC_SECRET = "tg-ux-media-hmac-secret-2026"


class _TagBalanceParser(HTMLParser):
    """Lightweight HTML tag stack validator for Telegram supported tags."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.stack: list[str] = []
        self.errors: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.stack.append(tag.lower())

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if not self.stack:
            self.errors.append(f"unexpected closing </{t}>")
            return
        if self.stack[-1] != t:
            self.errors.append(f"mismatched </{t}> expected </{self.stack[-1]}>")
            return
        self.stack.pop()


def _assert_html_balanced(fragment: str) -> None:
    parser = _TagBalanceParser()
    parser.feed(fragment)
    parser.close()
    assert not parser.errors, f"Unbalanced HTML tags: {parser.errors} in {fragment!r}"
    assert not parser.stack, f"Unclosed HTML tags {parser.stack} in {fragment!r}"


def _assert_no_broken_tag_or_entity(chunk: str) -> None:
    # Ensure no dangling '<' without closing '>' or dangling '&entity' without ';'
    last_lt = chunk.rfind("<")
    last_gt = chunk.rfind(">")
    assert last_lt <= last_gt, f"Chunk cut inside HTML tag: {chunk[last_lt:]!r}"
    assert not re.search(r"&[a-zA-Z0-9#]+$", chunk), f"Chunk cut inside HTML entity: {chunk[-20:]!r}"


def _assert_valid_thumb_keyboard(
    buttons: list[list[dict[str, str]]] | None,
    *,
    secret: str = _HMAC_SECRET,
    require_non_empty: bool = True,
) -> list[dict[str, str]]:
    if require_non_empty:
        assert buttons and len(buttons) >= 1
    flat: list[dict[str, str]] = []
    for row in buttons or []:
        assert 1 <= len(row) <= 2, f"Row exceeds thumb-friendly max 2 buttons/row: {row}"
        for btn in row:
            cb = str(btn.get("callback_data") or "")
            assert cb, f"Missing callback_data on button {btn}"
            assert len(cb.encode("utf-8")) <= 64, f"Callback exceeds 64 bytes: {cb}"
            ok, _, err = verify_callback_payload(cb, secret=secret)
            assert ok, f"Invalid HMAC callback {cb!r}: {err}"
            flat.append(btn)
    return flat


class _FakeResponse:
    def __init__(self, status_code: int = 200, json_data: dict[str, Any] | None = None, text: str = "") -> None:
        self.status_code = status_code
        self._json_data = json_data if json_data is not None else {"ok": status_code == 200, "result": {"message_id": 700}}
        self.text = text or json.dumps(self._json_data)
        self.content = b""

    def json(self) -> dict[str, Any]:
        return self._json_data


class _FakeAsyncClient:
    """Offline mock for httpx.AsyncClient capturing all Bot API calls."""

    def __init__(self, calls: list[dict[str, Any]], *, responder: Any = None, **kwargs: Any) -> None:
        self.calls = calls
        self.responder = responder

    async def __aenter__(self) -> _FakeAsyncClient:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def post(
        self,
        url: str,
        json: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
    ) -> _FakeResponse:
        ep = url.rsplit("/", 1)[-1]
        rec = {"method": "POST", "endpoint": ep, "url": url, "json": json, "data": data, "files": files}
        self.calls.append(rec)
        if self.responder is not None:
            return self.responder(rec)
        msg_id = 700 + len(self.calls)
        return _FakeResponse(200, {"ok": True, "result": {"message_id": msg_id}})

    async def get(self, url: str, params: dict[str, Any] | None = None) -> _FakeResponse:
        ep = url.rsplit("/", 1)[-1]
        rec = {"method": "GET", "endpoint": ep, "url": url, "params": params}
        self.calls.append(rec)
        if self.responder is not None:
            return self.responder(rec)
        return _FakeResponse(200, {"ok": True, "result": []})


@pytest.fixture
def isolated_tg_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    db_path = tmp_path / "tg_ux_media.db"
    out_dir = tmp_path / "out"
    out_dir.mkdir(parents=True, exist_ok=True)

    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    monkeypatch.setenv("SQLITE_DB_PATH", str(db_path))
    monkeypatch.setenv("OUTPUT_DIR", str(out_dir))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("POSTGRES_URL", "")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    monkeypatch.setenv("GATEWAY_HMAC_SECRET", _HMAC_SECRET)
    monkeypatch.setenv("GATEWAY_ALLOWED_USER_IDS", "90001,90002,90003,90004,90005")
    monkeypatch.setenv("GATEWAY_ADMIN_USER_IDS", "90001")
    get_settings.cache_clear()
    reset_user_auth_store()

    db = DualDatabaseAdapter(database_url="", sqlite_path=db_path)
    init_rag_schema(db)
    db.execute(
        """
        INSERT OR IGNORE INTO rag_chunks
        (chunk_id, bucket, source_file, chunk_index, content, metadata_json, embedding_json, embedding_model, embedding_dim)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        ("seed-ux-1", "kb_iso_standards", "iso_9001.md", 0, "ISO 9001:2015 điều khoản 8.5.1 kiểm soát sản xuất.", "{}", "[]", "dry_run", 0),
    )
    rag_engine = PartitionedAgenticRAG(db=db)
    ClientMemoryStore(db=db)
    store = PersistentWebMemoryStore(adapter=db)
    staging = KnowledgeStagingStore(adapter=db)
    auth_store = UserAuthStore(adapter=db)

    monkeypatch.setattr(ua_mod, "_STORE_SINGLETON", auth_store)
    monkeypatch.setattr(ps_mod, "get_web_memory_store", lambda: store)
    monkeypatch.setattr(bg_mod, "get_web_memory_store", lambda: store)
    monkeypatch.setattr(ui_mod, "get_web_memory_store", lambda: store)
    monkeypatch.setattr(ta_mod, "get_web_memory_store", lambda: store)
    monkeypatch.setattr(tg_mod, "get_web_memory_store", lambda: store)
    monkeypatch.setattr(tw_mod, "get_web_memory_store", lambda: store)
    monkeypatch.setattr(ts_mod, "DualDatabaseAdapter", lambda *a, **kw: db)
    monkeypatch.setattr(rp_mod, "get_rag_pipeline", lambda: rag_engine)
    monkeypatch.setattr(cma_mod, "get_rag_pipeline", lambda: rag_engine)

    yield SimpleNamespace(
        tmp_path=tmp_path,
        db=db,
        rag_engine=rag_engine,
        store=store,
        staging=staging,
        auth_store=auth_store,
        secret=_HMAC_SECRET,
    )

    get_settings.cache_clear()
    reset_user_auth_store()


def _build_gateway(env: SimpleNamespace) -> TelegramGatewayAdapter:
    return TelegramGatewayAdapter(
        GatewayRuntimeConfig(
            enabled=True,
            bot_token="123456:MOCK_TELEGRAM_BOT_TOKEN_XYZ",
            allowed_user_ids={"90001", "90002", "90003", "90004", "90005"},
            admin_user_ids={"90001"},
            hmac_secret=env.secret,
        ),
        staging_store=env.staging,
    )


# ---------------------------------------------------------------------------
# 1. Media & Safe HTML Formatting
# ---------------------------------------------------------------------------


def test_media_client_photo_group_document_and_helpers(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def _responder(rec: dict[str, Any]) -> _FakeResponse:
        ep = rec["endpoint"]
        if ep == "sendPhoto" and rec["data"] and rec["data"].get("parse_mode") == "HTML" and "<bad_tag>" in rec["data"].get("caption", ""):
            return _FakeResponse(400, {"ok": False, "description": "Bad Request: can't parse entities"})
        if ep == "sendMediaGroup":
            return _FakeResponse(200, {"ok": True, "result": [{"message_id": 801}, {"message_id": 802}]})
        return _FakeResponse(200, {"ok": True, "result": {"message_id": 777}})

    client = TelegramMediaClient(
        "123456:SECRET_TOKEN_ABC",
        client_factory=lambda timeout: _FakeAsyncClient(calls, responder=_responder),
    )

    async def _run_client() -> None:
        assert await client.send_chat_action("90001", "upload_photo") is True
        assert calls[-1]["endpoint"] == "sendChatAction"
        assert calls[-1]["json"]["action"] == "upload_photo"

        long_caption = "<b>Báo cáo</b> " + ("nội dung kiểm tra " * 120)
        res_photo = await client.send_photo(
            "90001",
            _TINY_PNG_BYTES,
            filename="kpi.png",
            caption=long_caption,
            buttons=[[{"text": "OK", "callback_data": "m:home:go"}]],
        )
        assert isinstance(res_photo, MediaSendResult)
        assert res_photo.ok is True and res_photo.message_id == 777
        photo_call = calls[-1]
        assert photo_call["endpoint"] == "sendPhoto"
        assert len(photo_call["data"]["caption"]) <= TG_MAX_CAPTION_LEN
        _assert_html_balanced(photo_call["data"]["caption"])
        assert "photo" in photo_call["files"]

        # HTTP 400 parse error retries without parse_mode
        res_fb = await client.send_photo("90001", _TINY_PNG_BYTES, caption="Text <bad_tag> broken")
        assert res_fb.ok is True
        assert calls[-2]["data"].get("parse_mode") == "HTML"
        assert "parse_mode" not in calls[-1]["data"]

        # send_media_group caps at <= 5 items
        seven_items = [
            MediaGroupItem(filename=f"img_{i}.png", photo_bytes=_TINY_PNG_BYTES, caption=f"Ảnh {i}")
            for i in range(7)
        ]
        res_grp = await client.send_media_group("90001", seven_items)
        assert res_grp.ok is True
        assert res_grp.message_ids == (801, 802)
        grp_call = calls[-1]
        assert grp_call["endpoint"] == "sendMediaGroup"
        media_meta = json.loads(grp_call["data"]["media"])
        assert len(media_meta) == 5
        assert len(grp_call["files"]) == 5
        assert media_meta[0]["media"] == "attach://photo_0"

        # Single-item send_media_group delegates to send_photo
        calls_before_single = len(calls)
        res_single = await client.send_media_group(
            "90001",
            [MediaGroupItem(filename="only.png", photo_bytes=_TINY_PNG_BYTES, caption="<b>Một ảnh</b>")],
        )
        assert res_single.ok is True
        assert calls[calls_before_single]["endpoint"] == "sendPhoto"

        # send_document succeeds & enforces <= 48 MiB guard
        res_doc = await client.send_document("90001", b"PK\x03\x04dummy-docx", filename="QT-01.docx", caption="<b>File Word</b>")
        assert res_doc.ok is True
        assert calls[-1]["endpoint"] == "sendDocument"

        oversize = b"0" * (49 * 1024 * 1024)
        calls_before_big = len(calls)
        res_big = await client.send_document("90001", oversize, filename="too_big.zip")
        assert res_big.ok is False
        assert len(calls) == calls_before_big  # No network call attempted

    asyncio.run(_run_client())

    # Module-level helpers also work & redact bot tokens on error
    helper_calls: list[dict[str, Any]] = []

    def _err_responder(rec: dict[str, Any]) -> _FakeResponse:
        if rec["endpoint"] == "sendDocument":
            return _FakeResponse(500, {"ok": False}, text="https://api.telegram.org/bot123456:SECRET_TOKEN_XYZ/sendDocument failed")
        return _FakeResponse(200, {"ok": True, "result": {"message_id": 901}})

    monkeypatch.setattr(
        tm_mod.httpx,
        "AsyncClient",
        lambda *a, **kw: _FakeAsyncClient(helper_calls, responder=_err_responder),
    )

    async def _run_helpers() -> None:
        assert await send_chat_action("123456:SECRET_TOKEN_XYZ", "90001", "upload_document") is True
        r1 = await send_photo("123456:SECRET_TOKEN_XYZ", "90001", _TINY_PNG_BYTES, caption="Hi")
        assert r1.ok is True
        r2 = await send_media_group(
            "123456:SECRET_TOKEN_XYZ",
            "90001",
            [MediaGroupItem(filename="a.png", photo_bytes=_TINY_PNG_BYTES)],
        )
        assert r2.ok is True and helper_calls[-1]["endpoint"] == "sendPhoto"
        r3 = await send_document("123456:SECRET_TOKEN_XYZ", "90001", b"abc", filename="a.txt")
        assert r3.ok is False
        assert "SECRET_TOKEN_XYZ" not in r3.error
        assert "bot[REDACTED]" in r3.error

    asyncio.run(_run_helpers())


def test_truncate_caption_split_html_frame_box_and_mobile_card() -> None:
    # truncate_tg_caption <= 1024 and closes nested open tags
    raw_cap = (
        "<b>Tiêu đề dài</b>\n<i>Phụ đề "
        + ("&amp; dữ liệu kiểm soát chất lượng ISO 9001 " * 45)
        + "<code>BM-01</code></i>"
    )
    trunc = truncate_tg_caption(raw_cap, max_len=TG_MAX_CAPTION_LEN)
    assert len(trunc) <= 1024
    assert trunc.endswith("…") or "…" in trunc
    _assert_no_broken_tag_or_entity(trunc)
    _assert_html_balanced(trunc)

    # split_telegram_html <= 4096, balanced tags across chunks, never splits <...> or &...;
    long_html = (
        "<b>BÁO CÁO PHÂN TÍCH ISO 9001:2026</b>\n\n"
        "<i>Phần mở đầu &amp; phạm vi áp dụng chuẩn TCVN 6909:2001.</i>\n\n"
        "<pre><code>"
        + "\n".join(f"Dòng {i:03d}: Kiểm tra điều khoản 8.5.1 &amp; hồ sơ QA/QC đạt chuẩn." for i in range(160))
        + "</code></pre>\n\n"
        "<b>Kết luận:</b> Đạt yêu cầu."
    )
    chunks = split_telegram_html(long_html)
    assert len(chunks) >= 2
    for chunk in chunks:
        assert len(chunk) <= TG_MAX_TEXT_LEN == 4096
        _assert_no_broken_tag_or_entity(chunk)
        _assert_html_balanced(chunk)

    # frame_box retains ┏━━━ header and escapes dynamic HTML
    boxed = frame_box("Tiêu đề <script>", ["Dòng 1"], footer="Chân trang & <bad>")
    assert "┏━━━" in boxed
    assert "<script>" not in boxed and "&lt;script&gt;" in boxed
    assert "&lt;bad&gt;" in boxed

    # render_mobile_card auto-escapes dynamic title/subtitle/footer & callers escape dynamic section fragments via escape_tg_html
    card = render_mobile_card(
        "Thẻ di động <img src=x onerror=alert(1)>",
        [f"• Mục A &amp; {escape_tg_html('<unsafe>')}", "• Mã: <code>ISO-01</code>"],
        subtitle="Công ty A & B <test>",
        footer="Footer <script>",
    )
    assert "<img" not in card and "<script>" not in card and "<unsafe>" not in card
    assert "&lt;img" in card and "&lt;unsafe&gt;" in card and "&lt;script&gt;" in card
    assert "&lt;test&gt;" in card
    assert "<b>Thẻ di động" in card and "<i>Footer" in card


# ---------------------------------------------------------------------------
# 2. LiveProgressMessage Throttle & Pillow-Missing Fallback
# ---------------------------------------------------------------------------


def test_live_progress_message_dedupe_throttle_force_and_finish() -> None:
    calls: list[dict[str, Any]] = []
    now = [100.0]

    def _responder(rec: dict[str, Any]) -> _FakeResponse:
        return _FakeResponse(200, {"ok": True, "result": {"message_id": 555}})

    client = TelegramMediaClient(
        "123456:TOKEN",
        client_factory=lambda timeout: _FakeAsyncClient(calls, responder=_responder),
    )
    progress = LiveProgressMessage(client, "90001", min_interval_sec=1.2, clock=lambda: now[0])

    async def _drive() -> None:
        mid = await progress.start("⏳ Đang khởi tạo...", action="typing")
        assert mid == 555
        assert [c["endpoint"] for c in calls] == ["sendChatAction", "sendMessage"]

        # Dedupe identical text
        assert await progress.update("⏳ Đang khởi tạo...") is False
        assert len(calls) == 2

        # Throttled when elapsed < 1.2s
        now[0] = 100.6
        assert await progress.update("🔍 Đang tra cứu RAG...") is False
        assert len(calls) == 2

        # force=True bypasses throttle
        assert await progress.update("🔍 Đang tra cứu RAG (ưu tiên)...", force=True) is True
        assert calls[-1]["endpoint"] == "editMessageText"
        assert len(calls) == 3

        # Advance >= 1.2s -> edit succeeds
        now[0] = 102.0
        assert await progress.update("⚙️ Đang tổng hợp báo cáo...") is True
        assert calls[-1]["endpoint"] == "editMessageText"
        assert len(calls) == 4

        # finish() bypasses throttle even at +0.1s and attaches buttons
        now[0] = 102.1
        fin = await progress.finish(
            "✅ Hoàn tất!",
            buttons=[[{"text": "🏠 Menu", "callback_data": "m:home:go"}]],
        )
        assert fin.ok is True
        assert calls[-1]["endpoint"] == "editMessageText"
        assert "reply_markup" in calls[-1]["json"]

    asyncio.run(_drive())


def test_visual_cards_pillow_missing_fallback_and_pillow_async(monkeypatch: pytest.MonkeyPatch) -> None:
    # A) Pillow-available path + *_async wrappers (before blocking PIL)
    PIL = pytest.importorskip("PIL")
    assert PIL is not None

    c1 = render_hitl2_kpi_card(
        "ISO-KPI-01",
        "Công ty Cổ phần Minh Phát",
        docs_passed=76,
        docs_total=76,
        forms_count=14,
        qa_score_pct=100.0,
        systems=["ISO 9001:2026", "ISO 14001:2015"],
        duration_sec=42.5,
    )
    c2 = render_sales_quotation_comparison_card(
        "SAL-CMP-01",
        "Công ty TNHH Cơ khí An Bình",
        pa1_vnd=145_000_000,
        pa1_usd=5800.0,
        pa2_vnd=92_000_000,
        pa2_usd=3680.0,
        discount_pct=8.0,
        scale_label="Nhóm B (51-100 NV)",
        standards=["ISO 9001:2015"],
        lifecycle_status="DRAFT_DEMO",
    )
    c3 = render_sk17_health_card(
        94,
        "HEALTHY",
        skills_score=24,
        vault_score=23,
        rag_score=24,
        telemetry_score=23,
        findings_count=1,
        generated_at="2026-12-25T10:00:00",
    )
    for card in (c1, c2, c3):
        assert isinstance(card, VisualCardResult)
        assert card.rendered_with_pillow is True
        assert card.png_bytes is not None and card.png_bytes.startswith(b"\x89PNG")
        assert card.fallback_html.strip()
        assert card.caption_html.strip()

    async def _run_async_cards() -> tuple[VisualCardResult, VisualCardResult, VisualCardResult]:
        return (
            await render_hitl2_kpi_card_async("ISO-KPI-01", "Minh Phát", docs_passed=10, docs_total=10),
            await render_sales_quotation_comparison_card_async(
                "SAL-CMP-01", "An Bình", pa1_vnd=100_000_000, pa1_usd=4000.0, pa2_vnd=70_000_000, pa2_usd=2800.0
            ),
            await render_sk17_health_card_async(88, "HEALTHY", skills_score=22, vault_score=22, rag_score=22, telemetry_score=22),
        )

    ac1, ac2, ac3 = asyncio.run(_run_async_cards())
    assert all(c.rendered_with_pillow and c.png_bytes and c.png_bytes.startswith(b"\x89PNG") for c in (ac1, ac2, ac3))

    # B) Vercel Core Simulation: block PIL import cleanly -> graceful fallback_html without raising
    real_import = builtins.__import__

    def _no_pil_import(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:
        if name == "PIL" or name.startswith("PIL."):
            raise ImportError("Simulated missing Pillow on Vercel Core")
        return real_import(name, globals, locals, fromlist, level)

    for mod_name in list(sys.modules):
        if mod_name == "PIL" or mod_name.startswith("PIL."):
            monkeypatch.setitem(sys.modules, mod_name, None)
    monkeypatch.setattr(builtins, "__import__", _no_pil_import)
    for attr_name, val in (
        ("Image", None),
        ("ImageDraw", None),
        ("ImageFont", None),
        ("_HAS_PIL", False),
        ("HAS_PIL", False),
        ("_HAS_PILLOW", False),
    ):
        if hasattr(tm_mod, attr_name):
            monkeypatch.setattr(tm_mod, attr_name, val)

    fb1 = render_hitl2_kpi_card("ISO-KPI-01", "Minh Phát", docs_passed=76, docs_total=76)
    fb2 = render_sales_quotation_comparison_card(
        "SAL-CMP-01", "An Bình", pa1_vnd=145_000_000, pa1_usd=5800.0, pa2_vnd=92_000_000, pa2_usd=3680.0
    )
    fb3 = render_sk17_health_card(90, "HEALTHY", skills_score=23, vault_score=22, rag_score=23, telemetry_score=22)
    for fb in (fb1, fb2, fb3):
        assert fb.png_bytes is None
        assert fb.rendered_with_pillow is False
        assert isinstance(fb.fallback_html, str) and len(fb.fallback_html.strip()) > 20


# ---------------------------------------------------------------------------
# 3. HMAC-SHA256 Callbacks <= 64 bytes & Thumb-Friendly Layout (max 2/row)
# ---------------------------------------------------------------------------


def test_hmac_callbacks_64_bytes_and_thumb_friendly_keyboards(isolated_tg_env: SimpleNamespace) -> None:
    env = isolated_tg_env
    gw = _build_gateway(env)

    # Create admin + member users
    env.auth_store.create_user(
        username="admin_ux",
        password="AdminPass!123",
        display_name="Admin UX",
        role="admin",
        telegram_user_id="90001",
    )
    env.auth_store.create_user(
        username="member_ux",
        password="MemberPass!123",
        display_name="Member UX",
        role="member",
        telegram_user_id="90002",
        permissions={
            "can_use_chat": True,
            "can_use_sales": True,
            "can_export_sales_files": True,
            "can_handoff_to_delivery": True,
            "can_use_delivery": True,
            "can_view_pricing_catalog": True,
            "max_discount_pct": 10.0,
        },
    )
    admin_p = env.auth_store.resolve_telegram_principal("90001", admin_ids={"90001"}, allowed_ids={"90001", "90002"})
    member_p = env.auth_store.resolve_telegram_principal("90002", admin_ids={"90001"}, allowed_ids={"90001", "90002"})
    assert admin_p is not None and member_p is not None

    # Seed HITL #3 form + bundle for pagination & p:<tid>:fall
    tid = "ISO-UX-01"
    qt01_ast = DocumentAST(
        doc_code="QT-01",
        doc_title="Quy trình UX",
        doc_type="procedure_common",
        banner=BannerMetadata(company_name="Công ty UX", document_title="Quy trình UX", doc_code="QT-01"),
        blocks=[],
    )
    env.store.create_session(session_id="TG-90002", title="Công ty UX", owner_id="usr:member_ux")
    env.store.save_workflow_state(
        "TG-90002",
        {
            "task_id": tid,
            "session_id": "TG-90002",
            "status": "completed",
            "owner_id": "usr:member_ux",
            "drafted_asts": {"QT-01": qt01_ast},
            "qa_reports": {"QT-01": QAReport(doc_code="QT-01", docx_path="", passed=True)},
        },
    )
    env.store.create_operational_form_draft(
        OperationalFormDraft(
            form_id="FM-UX-01",
            task_id=tid,
            session_id="TG-90002",
            source_doc_code="QT-01",
            source_doc_title="Quy trình UX",
            source_doc_type="procedure_common",
            source_ast_sha256=document_ast_sha256(qt01_ast),
            source_excerpt="BM.01",
            form_code="BM.01",
            form_title="Phiếu kiểm tra UX",
            company_name="Công ty UX",
            responsible_department="QA",
            retention_period="03 năm",
            fields=[OperationalFormField(field_name="Ngày", field_type="date", required=True)],
            created_at="2026-12-25T09:00:00",
            updated_at="2026-12-25T09:00:00",
        )
    )
    set_selected_task("90002", tid, env.store)

    # 1) render_home_menu (admin & member)
    home_adm = render_home_menu("90001", env.store, env.secret, is_admin=True, owner_ids=None, permissions=admin_p.permissions)
    home_mem = render_home_menu("90002", env.store, env.secret, is_admin=False, owner_ids=set(member_p.owner_keys), permissions=member_p.permissions)
    _assert_valid_thumb_keyboard(home_adm["buttons"])
    _assert_valid_thumb_keyboard(home_mem["buttons"])

    # 2) build_chat_next_step_buttons & pack_thumb_rows & make_signed_button
    next_btns = build_chat_next_step_buttons(
        "90002",
        artifacts=[],
        store=env.store,
        secret=env.secret,
        is_admin=False,
        owner_ids=set(member_p.owner_keys),
        permissions=member_p.permissions,
    )
    _assert_valid_thumb_keyboard(next_btns)
    packed = pack_thumb_rows(
        [
            make_signed_button("1", "m", "home", "go", secret=env.secret),
            make_signed_button("2", "m", "blds", "p0", secret=env.secret),
            make_signed_button("3", "m", "newd", "go", secret=env.secret),
        ]
    )
    _assert_valid_thumb_keyboard(packed)

    # 3) build_pagination_row (middle page emits max 2 buttons)
    pag_mid = build_pagination_row("s", "lst", page=1, total_pages=3, secret=env.secret)
    assert len(pag_mid) == 2
    _assert_valid_thumb_keyboard([pag_mid])

    # 4) SK-18 staging callbacks: s:<cid>:ok, s:<cid>:no, s:lst:p0, s:<cid>:vw
    st1 = env.staging.stage_web_candidate(
        session_id="RES-01",
        title="Nghị định kiểm định chất lượng 2026",
        synthesized_content="Nội dung tổng hợp quy định kiểm định chất lượng sản phẩm hàng hóa nhóm 2 theo thông tư mới nhất.",
        knowledge_category="legal_compliance",
        suggested_bucket="kb_vietnam_laws",
    )
    st2 = env.staging.stage_web_candidate(
        session_id="RES-01",
        title="Hướng dẫn ISO 9001:2026 điều khoản 6.1",
        synthesized_content="Phân tích rủi ro và cơ hội theo bản dự thảo ISO 9001:2026 dành cho doanh nghiệp sản xuất vừa và nhỏ.",
        knowledge_category="standard_clause",
        suggested_bucket="kb_iso_standards",
    )
    assert st1 and st2
    cid1, cid2 = st1["candidate_id"], st2["candidate_id"]
    for tok in (
        sign_callback_payload("s", cid1, "ok", secret=env.secret),
        sign_callback_payload("s", cid2, "no", secret=env.secret),
        sign_callback_payload("s", "lst", "p0", secret=env.secret),
        sign_callback_payload("s", cid1, "vw", secret=env.secret),
    ):
        assert len(tok.encode("utf-8")) <= 64
        ok, _, _ = verify_callback_payload(tok, secret=env.secret)
        assert ok is True

    lst_res = gw.handle_signed_callback("90001", sign_callback_payload("s", "lst", "p0", secret=env.secret))
    assert lst_res["ok"] is True
    _assert_valid_thumb_keyboard(lst_res.get("buttons"), require_non_empty=True)
    vw_res = gw.handle_signed_callback("90001", sign_callback_payload("s", cid1, "vw", secret=env.secret))
    assert vw_res["ok"] is True
    _assert_valid_thumb_keyboard(vw_res.get("buttons"), require_non_empty=True)

    # 5) HITL #3 bulk approve: p:<task_id>:fall
    forms_pg = render_forms_page(tid, env.store, env.secret, page=0, edit_message=False)
    form_btns = _assert_valid_thumb_keyboard(forms_pg["buttons"])
    fall_btn = next(b for b in form_btns if "Duyệt tất cả" in b["text"])
    ok_fall, parsed_fall, _ = verify_callback_payload(fall_btn["callback_data"], secret=env.secret)
    assert ok_fall and parsed_fall["kind"] == "p" and parsed_fall["entity_id"] == tid and parsed_fall["action"] == "fall"
    fall_res = gw.handle_signed_callback("90002", fall_btn["callback_data"])
    assert fall_res["ok"] is True and fall_res["bulk_result"]["approved_count"] == 1

    # 6) Wizard step-back: w:step:back
    wiz_start = render_wizard_start("90002", env.store, env.secret)
    _assert_valid_thumb_keyboard(wiz_start["buttons"])
    save_wizard_state("90002", {"active": True, "step": "a_tax", "company_full_name": "Công ty UX"}, env.store)
    step_back_tok = sign_callback_payload("w", "step", "back", secret=env.secret)
    assert len(step_back_tok.encode("utf-8")) <= 64
    back_res = handle_wizard_callback(
        gw,
        "90002",
        "step",
        "back",
        env.store,
        env.secret,
        is_admin=False,
        owner_ids=set(member_p.owner_keys),
    )
    assert back_res["ok"] is True and back_res.get("edit_message") is True
    _assert_valid_thumb_keyboard(back_res["buttons"])
    clear_wizard_state("90002", env.store)

    # 7) Sales kind="q" callbacks & thumb-friendly layout
    orch = SalesAdvisorOrchestrator(db=env.db, allow_network_fx=False, output_root=env.tmp_path / "sales_out")
    sales_rec = orch.create_and_analyze_session(
        member_p,
        CustomerIntakeInput(
            company_name="Công ty Cơ khí UX",
            business_scope="Gia công cơ khí chính xác",
            estimated_total_employees=40,
            department_count=4,
            requested_standards=["ISO 9001:2015"],
        ),
        pricing_cfg=SessionPricingConfig(discount_pct=15.0, currency_mode="BOTH"),
        auto_build_demo=True,
    )
    sid = sales_rec.session_id
    pending_apv = orch.repo.list_discount_approvals(admin_p, status="pending", limit=5)
    aid = pending_apv[0]["approval_id"] if pending_apv else "APR-UX01"

    for eid, act in (
        ("all", "menu"),
        ("all", "crm"),
        (sid, "det"),
        (sid, "hand"),
        (sid, "exp"),
        (sid, "cmp"),
        (sid, "agr"),
        (aid, "apv"),
        (aid, "rej"),
    ):
        tok = sign_callback_payload("q", eid, act, secret=env.secret)
        assert len(tok.encode("utf-8")) <= 64
        ok_q, parsed_q, _ = verify_callback_payload(tok, secret=env.secret)
        assert ok_q and parsed_q["kind"] == "q" and parsed_q["entity_id"] == eid and parsed_q["action"] == act

    s_menu = render_sales_menu(member_p, "TG-90002", env.secret)
    _assert_valid_thumb_keyboard(s_menu["buttons"])
    s_crm = render_crm_view(admin_p, "TG-90001", env.secret, db=env.db)
    _assert_valid_thumb_keyboard(s_crm["buttons"])
    s_det = handle_sales_callback(member_p, "TG-90002", sid, "det", env.secret, db=env.db)
    assert s_det["ok"] is True
    _assert_valid_thumb_keyboard(s_det.get("buttons"))

    # Tampered & expired tokens are rejected
    good_tok = sign_callback_payload("q", sid, "det", secret=env.secret, ttl_seconds=60, now_ts=1000)
    tampered = good_tok[:-1] + ("0" if good_tok[-1] != "0" else "1")
    assert verify_callback_payload(tampered, secret=env.secret, now_ts=1010)[0] is False
    assert verify_callback_payload(good_tok, secret=env.secret, now_ts=2000)[0] is False


# ---------------------------------------------------------------------------
# 4. Granular RBAC on Telegram
# ---------------------------------------------------------------------------


def test_granular_rbac_member_sales_handoff_export_and_revocation(isolated_tg_env: SimpleNamespace) -> None:
    env = isolated_tg_env
    gw = _build_gateway(env)

    env.auth_store.create_user(
        username="admin_r",
        password="AdminPass!123",
        role="admin",
        telegram_user_id="90001",
    )
    env.auth_store.create_user(
        username="member_r",
        password="MemberPass!123",
        role="member",
        telegram_user_id="90002",
        permissions=UserPermissions(
            can_use_chat=True,
            can_use_sales=True,
            can_export_sales_files=True,
            can_handoff_to_delivery=True,
            can_use_delivery=True,
            can_view_pricing_catalog=True,
            max_discount_pct=10.0,
        ).model_dump(),
    )
    env.auth_store.create_user(
        username="no_sales_r",
        password="MemberPass!123",
        role="member",
        telegram_user_id="90003",
        permissions=UserPermissions(
            can_use_chat=True,
            can_use_sales=False,
            can_export_sales_files=False,
            can_handoff_to_delivery=False,
            can_use_delivery=True,
            can_view_pricing_catalog=False,
        ).model_dump(),
    )
    env.auth_store.create_user(
        username="lim_sales_r",
        password="MemberPass!123",
        role="member",
        telegram_user_id="90004",
        permissions=UserPermissions(
            can_use_chat=True,
            can_use_sales=True,
            can_export_sales_files=False,
            can_handoff_to_delivery=False,
            can_use_delivery=True,
            can_view_pricing_catalog=False,
            max_discount_pct=10.0,
        ).model_dump(),
    )
    revoked_rec = env.auth_store.create_user(
        username="revoked_r",
        password="MemberPass!123",
        role="member",
        telegram_user_id="90005",
    )

    p_mem = env.auth_store.resolve_telegram_principal("90002", admin_ids={"90001"}, allowed_ids={"90001", "90002"})
    p_no_sales = env.auth_store.resolve_telegram_principal("90003", admin_ids={"90001"}, allowed_ids={"90003"})
    p_lim = env.auth_store.resolve_telegram_principal("90004", admin_ids={"90001"}, allowed_ids={"90004"})
    assert p_mem is not None and p_no_sales is not None and p_lim is not None

    # A) Member sees NO Admin/Staging/Research/SK-17 buttons & hard-blocked on s:* and r:*
    menu_mem = render_home_menu("90002", env.store, env.secret, is_admin=False, owner_ids=set(p_mem.owner_keys), permissions=p_mem.permissions)
    mem_btn_texts = [b["text"] for row in menu_mem["buttons"] for b in row]
    assert not any(kw in t for t in mem_btn_texts for kw in ("Nghiên cứu", "Staging", "7 Kho", "SK-17"))

    st_item = env.staging.stage_web_candidate(
        session_id="RES-RBAC",
        title="Tri thức thử nghiệm RBAC",
        synthesized_content="Nội dung tri thức tạm thời kiểm thử quyền thành viên trên Telegram gateway.",
        knowledge_category="domain_best_practice",
        suggested_bucket="kb_iso_standards",
    )
    assert st_item is not None
    cid = st_item["candidate_id"]
    for kind, eid, act in (
        ("s", cid, "ok"),
        ("s", cid, "no"),
        ("s", "lst", "p0"),
        ("s", cid, "vw"),
        ("r", "run", "go"),
        ("r", "gov", "go"),
        ("r", "mon", "go"),
        ("r", "sk17", "go"),
    ):
        cb_res = gw.handle_signed_callback("90002", sign_callback_payload(kind, eid, act, secret=env.secret))
        assert cb_res["ok"] is False, f"Member should be blocked on {kind}:{eid}:{act}"

    # B) can_use_sales=False blocked from /sales, /hs, /quote, /crm, q:* deal actions & Sales OCR intake;
    #    general Tier-1 HS lookup via chat tool (search_sales_hs_catalog / execute_search_sales_hs_catalog) remains allowed
    assert gw.handle_incoming_text("90003", "/sales")["ok"] is False
    assert gw.handle_incoming_text("90003", "/crm")["ok"] is False
    assert gw.handle_incoming_text("90003", "/quote Công ty X | Cơ khí | 20 NV")["ok"] is False
    assert gw.handle_incoming_text("90003", "/hs nước yến sào đóng lọ")["ok"] is False
    assert handle_hs_command(p_no_sales, "TG-90003", "nước yến sào đóng lọ", env.secret, db=env.db)["ok"] is False
    assert gw.handle_signed_callback("90003", sign_callback_payload("q", "all", "menu", secret=env.secret))["ok"] is False
    assert gw.handle_signed_callback("90003", sign_callback_payload("q", "all", "crm", secret=env.secret))["ok"] is False
    ocr_denied = handle_sales_media_intake(
        p_no_sales,
        "TG-90003",
        _TINY_PNG_BYTES,
        "dkkd.jpg",
        caption="/dkkd",
        secret=env.secret,
        db=env.db,
    )
    assert ocr_denied["ok"] is False

    orch = SalesAdvisorOrchestrator(db=env.db, allow_network_fx=False, output_root=env.tmp_path / "lim_out")
    decls_no_sales, handlers_no_sales = cma_mod._build_chat_tools(
        rag_engine=env.rag_engine,
        mem=env.store,
        client_key="TG-90003",
        rag_dicts_acc=[],
        routed_buckets_acc=[],
        session_id="TG-90003",
        user_role=p_no_sales.role,
        owner_id=p_no_sales.primary_owner_id,
        owner_ids=set(p_no_sales.owner_keys),
        can_use_sales=False,
        principal=p_no_sales,
    )
    decl_names = {d["name"] for d in decls_no_sales}
    assert "search_sales_hs_catalog" in decl_names
    assert "search_sales_hs_catalog" in handlers_no_sales
    assert not (SALES_ONLY_CHAT_TOOL_NAMES & decl_names)
    hs_tier1 = execute_search_sales_hs_catalog(env.db, query="cà phê", top_k=5)
    assert hs_tier1["ok"] is True

    # C) can_handoff_to_delivery=False blocked on q:<sid>:hand; can_export_sales_files=False blocked on q:<sid>:exp
    lim_sess = orch.create_and_analyze_session(
        p_lim,
        CustomerIntakeInput(
            company_name="Công ty Giới Hạn",
            business_scope="Sản xuất thực phẩm đóng hộp",
            estimated_total_employees=35,
            department_count=4,
            requested_standards=["ISO 22000:2018"],
        ),
        pricing_cfg=SessionPricingConfig(discount_pct=5.0, currency_mode="BOTH"),
        auto_build_demo=True,
    )
    lim_sid = lim_sess.session_id
    agr_res = gw.handle_signed_callback("90004", sign_callback_payload("q", lim_sid, "agr", secret=env.secret))
    assert agr_res["ok"] is True
    assert gw.handle_signed_callback("90004", sign_callback_payload("q", lim_sid, "hand", secret=env.secret))["ok"] is False
    assert gw.handle_signed_callback("90004", sign_callback_payload("q", lim_sid, "exp", secret=env.secret))["ok"] is False

    # D) is_active=False immediately denied (resolve_telegram_principal -> None)
    assert env.auth_store.resolve_telegram_principal("90005", admin_ids={"90001"}, allowed_ids={"90005"}) is not None
    env.auth_store.update_user(revoked_rec["user_id"], is_active=False)
    assert env.auth_store.resolve_telegram_principal("90005", admin_ids={"90001"}, allowed_ids={"90005"}) is None
    assert gw.handle_incoming_text("90005", "/menu")["allowed"] is False
    assert gw.handle_signed_callback("90005", sign_callback_payload("m", "home", "go", secret=env.secret))["ok"] is False


# ---------------------------------------------------------------------------
# 5. Incoming Photo Routing & Clean Unprefixed user_message
# ---------------------------------------------------------------------------


def test_incoming_photo_routing_and_clean_unprefixed_user_message(
    isolated_tg_env: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    env = isolated_tg_env
    gw = _build_gateway(env)

    env.auth_store.create_user(
        username="admin_p",
        password="AdminPass!123",
        role="admin",
        telegram_user_id="90001",
    )
    env.auth_store.create_user(
        username="member_p",
        password="MemberPass!123",
        role="member",
        telegram_user_id="90002",
        permissions=UserPermissions(can_use_chat=True, can_use_sales=True, can_use_delivery=True).model_dump(),
    )

    api_calls: list[dict[str, Any]] = []
    downloaded_file_ids: list[str] = []
    sales_ocr_calls: list[dict[str, Any]] = []

    monkeypatch.setattr(
        tg_mod.httpx,
        "AsyncClient",
        lambda *a, **kw: _FakeAsyncClient(api_calls),
    )

    async def _fake_download(file_id: str) -> bytes:
        downloaded_file_ids.append(file_id)
        return _TINY_PNG_BYTES

    monkeypatch.setattr(gw, "_download_telegram_file", _fake_download)

    def _spy_sales_media_intake(
        principal: Any,
        session_id: str,
        file_bytes: bytes,
        filename: str,
        *,
        mime_type: str = "image/jpeg",
        caption: str = "",
        secret: str,
        db: Any = None,
    ) -> dict[str, Any]:
        sales_ocr_calls.append(
            {
                "username": principal.username,
                "session_id": session_id,
                "size": len(file_bytes),
                "filename": filename,
                "mime_type": mime_type,
                "caption": caption,
            }
        )
        return {
            "allowed": True,
            "ok": True,
            "session_id": session_id,
            "reply": "<b>Đã đọc ĐKKD qua Sales OCR</b>",
            "parse_mode": "HTML",
            "buttons": [],
        }

    monkeypatch.setattr(ts_mod, "handle_sales_media_intake", _spy_sales_media_intake)

    def _photo_update(uid: int, *, caption: str = "", tag: str = "1") -> dict[str, Any]:
        return {
            "update_id": int(tag) + 100,
            "message": {
                "message_id": int(tag) + 500,
                "from": {"id": uid},
                "chat": {"id": uid},
                "photo": [
                    {"file_id": f"small_{tag}", "width": 90, "height": 90},
                    {"file_id": f"medium_{tag}", "width": 320, "height": 320},
                    {"file_id": f"largest_{tag}", "width": 1280, "height": 960},
                ],
                "caption": caption,
            },
        }

    # 1) Caption has /dkkd -> largest photo downloaded & routed to Sales OCR
    res_dkkd = asyncio.run(gw.process_update(_photo_update(90002, caption="/dkkd Công ty Minh Phát", tag="1")))
    assert downloaded_file_ids[-1] == "largest_1"
    assert len(sales_ocr_calls) == 1
    assert sales_ocr_calls[-1]["caption"] == "/dkkd Công ty Minh Phát"
    assert res_dkkd.get("ok") is True

    # 2) KV tg_sales_await_ocr:<uid> set -> empty caption also routes to Sales OCR
    env.store.set_kv("tg_sales_await_ocr:90002", "1")
    res_kv_ocr = asyncio.run(gw.process_update(_photo_update(90002, caption="", tag="2")))
    assert downloaded_file_ids[-1] == "largest_2"
    assert len(sales_ocr_calls) == 2
    assert res_kv_ocr.get("ok") is True
    env.store.set_kv("tg_sales_await_ocr:90002", "")

    # 3) Active Delivery wizard -> routes to Delivery wizard (NOT Sales OCR, NOT general chat)
    save_wizard_state("90002", {"active": True, "step": "a_name"}, env.store)
    chat_spy_calls: list[str] = []
    orig_run_chat = bg_mod.run_chat_with_memory

    def _spy_chat(*args: Any, **kwargs: Any) -> dict[str, Any]:
        chat_spy_calls.append(str(kwargs.get("user_message") or ""))
        return orig_run_chat(*args, **kwargs)

    monkeypatch.setattr(bg_mod, "run_chat_with_memory", _spy_chat)

    res_wiz = asyncio.run(gw.process_update(_photo_update(90002, caption="Sơ đồ tổ chức", tag="3")))
    assert downloaded_file_ids[-1] == "largest_3"
    assert len(sales_ocr_calls) == 2
    assert len(chat_spy_calls) == 0
    assert res_wiz.get("ok") is True
    clear_wizard_state("90002", env.store)

    # 4) Otherwise -> routes to chat analysis (HTML + next-step buttons), and /import is Admin-only
    res_admin_chat = asyncio.run(gw.process_update(_photo_update(90001, caption="Phân tích ảnh quy trình này", tag="4")))
    assert downloaded_file_ids[-1] == "largest_4"
    assert len(chat_spy_calls) == 1
    admin_reply_text = str(res_admin_chat.get("reply") or res_admin_chat.get("message") or "")
    assert res_admin_chat.get("allowed") is True and res_admin_chat.get("parse_mode") == "HTML"
    assert len(admin_reply_text.strip()) > 10
    _assert_valid_thumb_keyboard(res_admin_chat.get("buttons"))

    # /import caption on photo is blocked for member & allowed for Admin
    res_mem_imp = asyncio.run(gw.process_update(_photo_update(90002, caption="/import kb_iso_standards", tag="5")))
    assert res_mem_imp.get("imported") is False
    orig_ingest = bg_mod.ingest_text_to_bucket
    monkeypatch.setattr(
        bg_mod,
        "ingest_text_to_bucket",
        lambda **kw: orig_ingest(**{**kw, "db": env.db}),
    )
    imp_res = gw.handle_incoming_photo(90001, _TINY_PNG_BYTES, filename="sop.png", mime_type="image/png", caption="/import kb_iso_standards")
    assert imp_res.get("allowed") is True and imp_res.get("imported") is True and imp_res.get("bucket") == "kb_iso_standards"

    # 5) Clean unprefixed user_message in Telegram chat (even when a task is selected)
    tid = "ISO-CLEAN-01"
    env.store.create_session(session_id="TG-90002", title="Công ty Sạch", owner_id="usr:member_p")
    env.store.save_workflow_state(
        "TG-90002",
        {
            "task_id": tid,
            "session_id": "TG-90002",
            "status": "completed",
            "owner_id": "usr:member_p",
            "drafted_asts": {},
            "qa_reports": {},
        },
    )
    set_selected_task("90002", tid, env.store)

    raw_q = "Giải thích ngắn gọn điều khoản 8.5.1 ISO 9001:2015 cho xưởng cơ khí"
    chat_res = gw.handle_incoming_text("90002", raw_q)
    assert chat_res["allowed"] is True
    assert chat_spy_calls[-1] == raw_q
    user_msgs = [m for m in env.store.get_messages("TG-90002", limit=10) if m["role"] == "user"]
    assert user_msgs[-1]["content"] == raw_q
    assert "[Ngữ cảnh bộ hồ sơ" not in user_msgs[-1]["content"]
