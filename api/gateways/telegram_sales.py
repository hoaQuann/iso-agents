"""Telegram Sales Interactive Commands, ĐKKD Media Intake & HMAC Callback Router (RBAC-enforced).

Commands:
- `/sales` (or `/tuvan`): Menu tư vấn & bán hàng ISO (Mobile HTML, max 2 nút/hàng).
- `/hs <mô tả sản phẩm>`: Quét mã HS FTS5 + VSIC + IAF EA + ISO 22003.
- `/quote <mô tả>`: Báo giá nhanh 2 Phương án + Thẻ so sánh PNG (hoặc HTML fallback) + tỷ giá VCB USD.
- `/crm`: Danh sách phiên CRM phân trang (Member chỉ thấy hồ sơ của mình; Admin thấy tất cả + nút duyệt chiết khấu).

Media Intake Hook (`handle_sales_media_intake`):
- Đọc ảnh/PDF ĐKKD (SK-21) với fallback an toàn, trả thẻ xác nhận Mobile HTML,
  nút chuyển đổi Quy mô kép (`Nhân sự` vs `Diện tích ha`), và banner cảnh báo `ISO/IEC 17025`
  cho Thực phẩm / Nông nghiệp.

HMAC callback `kind="q"` (`<= 6`-char actions, `<= 64 bytes`, max 2 buttons/row):
- Preserved: `menu`, `crm`, `det`, `hand`, `apv`, `rej`
- Extended: `p<N>`, `exp`, `cmp`, `agr`, `cat`, `ocr`, `cht`, `scemp`, `scha`
"""

from __future__ import annotations

from dataclasses import dataclass
import html as _html
import logging
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import quote

import api.gateways.telegram_ui as _tg_ui
from api.gateways.telegram_ui import _signed_btn, escape_tg_html, format_vn_datetime, frame_box
from src.core.user_auth import AuthPrincipal, assert_owner_access, assert_permission
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.persistent_store import get_web_memory_store
from src.sales.agents.intake_and_classifier import (
    analyze_business_license_document,
    is_food_chain_domain,
)
from src.sales.delivery_handoff import handoff_sales_session_to_delivery
from src.sales.exporters.methodology_charts import (
    build_all_methodology_charts_png,
    build_all_methodology_charts_svg,
)
from src.sales.llm_bridge import SalesLLMBridge
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.pricing_calculator import classify_company_scale, load_pricing_catalog
from src.sales.schemas import (
    AgreeVersionRequest,
    CustomerIntakeInput,
    DeploymentOption,
    FinalizeProposalRequest,
    OCRBusinessLicenseResult,
    SalesSessionResult,
    SessionPricingConfig,
)

logger = logging.getLogger("iso_agent.telegram_sales")

_KV_AWAIT_OCR_PREFIX = "tg_sales_await_ocr:"
_MAX_OCR_FILE_BYTES = 20 * 1024 * 1024
_MAX_DOC_TELEGRAM_BYTES = 48 * 1024 * 1024
_CRM_PAGE_SIZE = 5
_TG_HTML_TAGS = ("b", "i", "code", "pre", "u", "s", "a", "blockquote")
_SALES_ACTION_LOCK_GUARD = threading.Lock()
_SALES_ACTION_LOCKS: dict[str, threading.Lock] = {}
_EXPORT_CACHE_GUARD = threading.Lock()
_EXPORT_CACHE: dict[str, tuple[float, tuple[Any, ...], dict[str, Any]]] = {}
_EXPORT_CACHE_TTL_SEC = 30.0
_EXPORT_CACHE_MAX_ITEMS = 16
_EXPORT_CACHE_MAX_PAYLOAD_BYTES = 20 * 1024 * 1024


_SALES_ACTION_LOCK_MAX = 256


def _get_sales_action_lock(key: str) -> threading.Lock:
    with _SALES_ACTION_LOCK_GUARD:
        lock = _SALES_ACTION_LOCKS.get(key)
        if lock is None:
            if len(_SALES_ACTION_LOCKS) >= _SALES_ACTION_LOCK_MAX:
                for old_k in [k for k, lk in _SALES_ACTION_LOCKS.items() if not lk.locked()][:64]:
                    _SALES_ACTION_LOCKS.pop(old_k, None)
            lock = threading.Lock()
            _SALES_ACTION_LOCKS[key] = lock
        return lock


def _estimate_export_bytes(payload: dict[str, Any]) -> int:
    total = 0
    for item in payload.get("documents_to_send") or ():
        if isinstance(item, (tuple, list)) and len(item) >= 2 and isinstance(item[1], (bytes, bytearray)):
            total += len(item[1])
    for m_item in payload.get("media_group_to_send") or ():
        pb = getattr(m_item, "photo_bytes", None)
        if isinstance(pb, (bytes, bytearray)):
            total += len(pb)
    return total


def _get_cached_export(cache_key: str, signature: tuple[Any, ...]) -> dict[str, Any] | None:
    now = time.monotonic()
    with _EXPORT_CACHE_GUARD:
        entry = _EXPORT_CACHE.get(cache_key)
        if entry is None:
            return None
        ts, sig, payload = entry
        if sig != signature or (now - ts) > _EXPORT_CACHE_TTL_SEC:
            _EXPORT_CACHE.pop(cache_key, None)
            return None
        return {**payload, "deduplicated": True}


def _store_cached_export(cache_key: str, signature: tuple[Any, ...], payload: dict[str, Any]) -> None:
    if _estimate_export_bytes(payload) > _EXPORT_CACHE_MAX_PAYLOAD_BYTES:
        return
    now = time.monotonic()
    with _EXPORT_CACHE_GUARD:
        expired = [k for k, (ts, _, _) in _EXPORT_CACHE.items() if (now - ts) > _EXPORT_CACHE_TTL_SEC]
        for k in expired:
            _EXPORT_CACHE.pop(k, None)
        while len(_EXPORT_CACHE) >= _EXPORT_CACHE_MAX_ITEMS:
            oldest_key = min(_EXPORT_CACHE, key=lambda k: _EXPORT_CACHE[k][0])
            _EXPORT_CACHE.pop(oldest_key, None)
        cached_copy = {k: v for k, v in payload.items() if k != "buttons"}
        _EXPORT_CACHE[cache_key] = (now, signature, cached_copy)


def _check_sales_ocr_safety(ocr_res: OCRBusinessLicenseResult) -> tuple[bool, str]:
    from api.gateways.telegram_media import check_telegram_prompt_injection

    chunks = [
        ocr_res.company_name,
        ocr_res.tax_code,
        ocr_res.legal_entity_type,
        ocr_res.business_scope,
        ocr_res.headquarters_address,
        ocr_res.legal_representative,
        ocr_res.confidence_note,
    ]
    combined = "\n".join(str(c).strip() for c in chunks if str(c or "").strip())
    if not combined:
        return True, ""
    ok, _san, err = check_telegram_prompt_injection(combined, for_rag_import=False)
    return ok, err

# ---------------------------------------------------------------------------
# Guarded cross-module UI/Media imports (#84 Sections 1-3 contract)
# ---------------------------------------------------------------------------
try:
    from api.gateways.telegram_media import (
        MediaGroupItem,
        VisualCardResult,
        render_sales_quotation_comparison_card,
    )
except ImportError:

    @dataclass
    class MediaGroupItem:  # type: ignore[no-redef]
        filename: str
        photo_bytes: bytes
        caption: str = ""
        parse_mode: str = "HTML"

    @dataclass
    class VisualCardResult:  # type: ignore[no-redef]
        png_bytes: bytes | None
        filename: str
        caption_html: str
        fallback_html: str
        rendered_with_pillow: bool

    def render_sales_quotation_comparison_card(  # type: ignore[misc]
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
        stds = ", ".join(standards or []) or "ISO 9001:2015"
        caption = (
            f"<b>📊 SO SÁNH BÁO GIÁ • <code>{escape_tg_html(session_id)}</code></b>\n"
            f"🏢 {escape_tg_html(company_name)}\n"
            f"• PA1 Chuyên sâu: <b>{pa1_vnd:,.0f} VND</b> (~<b>${pa1_usd:,.2f}</b>)\n"
            f"• PA2 Cơ bản: <b>{pa2_vnd:,.0f} VND</b> (~<b>${pa2_usd:,.2f}</b>)"
        )
        fallback = (
            f"<b>📊 BÁO GIÁ 2 PHƯƠNG ÁN • <code>{escape_tg_html(session_id)}</code></b>\n"
            f"<i>{escape_tg_html(company_name)} • {escape_tg_html(scale_label or 'Doanh nghiệp')}</i>\n\n"
            f"🏷️ <b>Tiêu chuẩn:</b> {escape_tg_html(stds)}\n"
            f"💎 <b>PA1 Chuyên sâu (gồm VAT):</b> <b>{pa1_vnd:,.0f} VND</b> (~<b>${pa1_usd:,.2f}</b>)\n"
            f"⚡ <b>PA2 Cơ bản (gồm VAT):</b> <b>{pa2_vnd:,.0f} VND</b> (~<b>${pa2_usd:,.2f}</b>)\n"
            f"🎯 <b>Chiết khấu:</b> {discount_pct:.1f}% • <i>Trạng thái: {escape_tg_html(lifecycle_status or 'DRAFT_DEMO')}</i>"
        )
        return VisualCardResult(
            png_bytes=None,
            filename=f"quote_{session_id}.png",
            caption_html=caption,
            fallback_html=fallback,
            rendered_with_pillow=False,
        )


def _fallback_render_mobile_card(
    title: str,
    sections: list[str],
    *,
    subtitle: str = "",
    footer: str = "",
) -> str:
    parts = [f"<b>{escape_tg_html(title)}</b>"]
    if subtitle:
        parts.append(f"<i>{escape_tg_html(subtitle)}</i>")
    clean_sections = [s.strip() for s in sections if s and s.strip()]
    if clean_sections:
        parts.append("")
        parts.append("\n\n".join(clean_sections))
    if footer:
        parts.extend(["", f"<i>{escape_tg_html(footer)}</i>"])
    return "\n".join(parts)


def _fallback_pack_thumb_rows(
    buttons: list[dict[str, Any] | None],
    *,
    max_per_row: int = 2,
) -> list[list[dict[str, Any]]]:
    cap = max(1, min(2, int(max_per_row or 2)))
    valid = [
        b
        for b in buttons
        if isinstance(b, dict) and b.get("text") and (b.get("callback_data") or b.get("web_app") or b.get("url"))
    ]
    return [valid[i : i + cap] for i in range(0, len(valid), cap)]


def _fallback_truncate_tg_caption(text: str, max_len: int = 1024) -> str:
    src = str(text or "").strip()
    if len(src) <= max_len:
        return src
    budget = max(16, max_len - 32)
    cut = src[:budget]
    last_lt = cut.rfind("<")
    last_gt = cut.rfind(">")
    if last_lt > last_gt:
        cut = cut[:last_lt]
    last_amp = cut.rfind("&")
    last_semi = cut.rfind(";")
    if last_amp > last_semi and (len(cut) - last_amp) <= 10:
        cut = cut[:last_amp]
    stack: list[str] = []
    for m in re.finditer(r"<(/?)([a-zA-Z0-9]+)(?:\s[^>]*)?>", cut):
        is_close, tag = bool(m.group(1)), m.group(2).lower()
        if tag not in _TG_HTML_TAGS:
            continue
        if not is_close:
            stack.append(tag)
        elif tag in stack:
            while stack:
                top = stack.pop()
                if top == tag:
                    break
    closing = "".join(f"</{t}>" for t in reversed(stack))
    out = f"{cut.rstrip()}…{closing}"
    return out if len(out) <= max_len else _html.escape(re.sub(r"<[^>]+>", "", src)[: max_len - 1]) + "…"


def _render_mobile_card(title: str, sections: list[str], *, subtitle: str = "", footer: str = "") -> str:
    fn = getattr(_tg_ui, "render_mobile_card", None)
    if callable(fn):
        return str(fn(title, sections, subtitle=subtitle, footer=footer))
    return _fallback_render_mobile_card(title, sections, subtitle=subtitle, footer=footer)


def _pack_thumb_rows(buttons: list[dict[str, str] | None], *, max_per_row: int = 2) -> list[list[dict[str, str]]]:
    fn = getattr(_tg_ui, "pack_thumb_rows", None)
    if callable(fn):
        return fn(buttons, max_per_row=max_per_row)
    return _fallback_pack_thumb_rows(buttons, max_per_row=max_per_row)


def _truncate_tg_caption(text: str, max_len: int = 1024) -> str:
    fn = getattr(_tg_ui, "truncate_tg_caption", None)
    if callable(fn):
        return str(fn(text, max_len=max_len))
    return _fallback_truncate_tg_caption(text, max_len=max_len)


def _make_btn(text: str, kind: str, entity_id: str, action: str, *, secret: str) -> dict[str, str] | None:
    fn = getattr(_tg_ui, "make_signed_button", None) or _signed_btn
    try:
        return fn(text, kind, entity_id, action, secret=secret)
    except ValueError as exc:
        logger.debug("Bỏ qua nút vượt 64 byte (%s:%s:%s): %s", kind, entity_id, action, exc)
        return None


def _make_sales_webapp_btn(
    text: str = "🎯 Pitch Deck (Mini App)",
    session_id: str = "",
    *,
    chat_id: str | int | None = None,
) -> dict[str, Any] | None:
    fn = getattr(_tg_ui, "make_webapp_button", None)
    if not callable(fn):
        return None
    query = f"?view=sales&session_id={quote(str(session_id), safe='')}" if str(session_id or "").strip() else "?view=sales"
    return fn(text, query, chat_id=chat_id)


def _build_pagination_row(
    kind: str,
    entity_id: str,
    *,
    page: int,
    total_pages: int,
    secret: str,
    page_prefix: str = "p",
) -> list[dict[str, str]]:
    fn = getattr(_tg_ui, "build_pagination_row", None)
    if callable(fn):
        return list(fn(kind, entity_id, page=page, total_pages=total_pages, secret=secret, page_prefix=page_prefix))
    row: list[dict[str, str] | None] = []
    if page > 0:
        row.append(_make_btn("◀️ Trước", kind, entity_id, f"{page_prefix}{page - 1}", secret=secret))
    if page + 1 < total_pages:
        row.append(_make_btn("Sau ▶️", kind, entity_id, f"{page_prefix}{page + 1}", secret=secret))
    return [b for b in row if isinstance(b, dict)]


# ---------------------------------------------------------------------------
# Core helpers & RBAC guards
# ---------------------------------------------------------------------------
def _nfc(val: Any) -> str:
    return normalize_tcvn6909(str(val or "")).strip()


def _get_sales_orch(db: DualDatabaseAdapter | None = None) -> SalesAdvisorOrchestrator:
    from src.core.llm_router import get_gemini_router

    router = get_gemini_router()
    return SalesAdvisorOrchestrator(
        db=db or DualDatabaseAdapter(),
        router=router,
        llm_bridge=SalesLLMBridge(router=router),
        allow_network_fx=False,
    )


def _is_active_principal(principal: AuthPrincipal | None) -> bool:
    if principal is None:
        return False
    return bool(getattr(principal, "is_active", True))


def _has_sales_access(principal: AuthPrincipal | None) -> bool:
    if not _is_active_principal(principal):
        return False
    assert principal is not None
    return bool(principal.is_admin or principal.permissions.can_use_sales)


def _deny_sales(session_id: str, reason: str) -> dict[str, Any]:
    msg = frame_box("TỪ CHỐI TRUY CẬP SALES", [escape_tg_html(reason)])
    return {
        "allowed": True,
        "ok": False,
        "session_id": session_id,
        "reply": msg,
        "message": msg,
        "error": reason,
        "parse_mode": "HTML",
    }


def _tg_uid_from_context(principal: AuthPrincipal, session_id: str) -> str:
    tg_id = str(getattr(principal, "telegram_user_id", "") or "").strip()
    if tg_id:
        return tg_id
    sid = str(session_id or "").strip()
    if sid.startswith("TG-"):
        return sid[3:].strip()
    return ""


def _set_await_ocr_flag(principal: AuthPrincipal, session_id: str, active: bool) -> None:
    uid = _tg_uid_from_context(principal, session_id)
    if not uid:
        return
    try:
        get_web_memory_store().set_kv(f"{_KV_AWAIT_OCR_PREFIX}{uid}", "1" if active else "")
    except Exception as exc:
        logger.debug("Bỏ qua cập nhật KV %s%s: %s", _KV_AWAIT_OCR_PREFIX, uid, exc)


def _is_food_or_agri(analysis: Any, profile: Any) -> bool:
    if bool(getattr(analysis, "requires_product_testing", False)):
        return True
    if str(getattr(analysis, "primary_group_key", "") or "") in ("thuc_pham", "nong_nghiep"):
        return True
    stds = list(getattr(analysis, "recommended_standards", None) or []) + list(
        getattr(profile, "requested_standards", None) or []
    )
    scope = str(getattr(profile, "business_scope", "") or "")
    return is_food_chain_domain(scope, stds)


def _iso_17025_banner_html(analysis: Any, profile: Any) -> str:
    if not _is_food_or_agri(analysis, profile):
        return ""
    alert = _nfc(getattr(analysis, "testing_alert_vi", ""))
    detail = (
        escape_tg_html(alert)
        if alert
        else "Ngành Thực phẩm / Nông nghiệp bắt buộc gửi mẫu thử nghiệm độc lập tại phòng lab đạt chuẩn <b>ISO/IEC 17025</b> (tách riêng chi phí &amp; tiến độ)."
    )
    return f"⚠️ <b>CẢNH BÁO ISO/IEC 17025 (THỰC PHẨM / NÔNG SẢN):</b> {detail}"


def _format_vcb_fx_line(quotation: Any, orch: SalesAdvisorOrchestrator | None = None) -> str:
    rate = float(getattr(quotation, "exchange_rate_sell", 0.0) or 0.0)
    src = _nfc(getattr(quotation, "exchange_rate_source", ""))
    if rate <= 0 and orch is not None:
        try:
            fx = orch.get_fx_rate()
            rate = float(fx.sell or 0.0)
            src = _nfc(fx.note or fx.source or "VCB")
        except Exception as exc:
            logger.debug("Bỏ qua lấy tỷ giá VCB fallback: %s", exc)
            rate = 0.0
    if rate <= 0:
        return ""
    src_note = f" (<i>{escape_tg_html(src)}</i>)" if src else ""
    return f"💱 <b>Tỷ giá VCB USD:</b> <code>{rate:,.0f} VND/USD</code>{src_note}"


def _build_visual_quote_payload(
    orch: SalesAdvisorOrchestrator,
    result: SalesSessionResult,
) -> tuple[VisualCardResult, list[tuple[str, bytes, str]], str]:
    q = result.quotation
    t1 = q.option_1_totals if q else None
    t2 = q.option_2_totals if q else None
    pa1_vnd = float(t1.grand_total_vnd) if t1 else 0.0
    pa1_usd = float(t1.grand_total_usd) if t1 else 0.0
    pa2_vnd = float(t2.grand_total_vnd) if t2 else 0.0
    pa2_usd = float(t2.grand_total_usd) if t2 else 0.0
    disc_pct = float(t1.discount_pct if t1 else result.pricing_config.discount_pct or 0.0)
    stds = list(
        (result.roadmap.selected_standards if result.roadmap else None)
        or result.analysis.recommended_standards
        or ["ISO 9001:2015"]
    )
    card = render_sales_quotation_comparison_card(
        result.session_id,
        result.customer_profile.company_name,
        pa1_vnd=pa1_vnd,
        pa1_usd=pa1_usd,
        pa2_vnd=pa2_vnd,
        pa2_usd=pa2_usd,
        discount_pct=disc_pct,
        scale_label=result.analysis.scale.scale_label_vi,
        standards=stds,
        lifecycle_status=result.lifecycle_status,
    )
    fx_line = _format_vcb_fx_line(q, orch)
    photos_to_send: list[tuple[str, bytes, str]] = []
    if card.png_bytes:
        raw_cap = f"{card.caption_html}\n{fx_line}" if fx_line else card.caption_html
        photos_to_send.append((card.filename, card.png_bytes, _truncate_tg_caption(raw_cap, 1024)))
    else:
        enriched_fb = f"{card.fallback_html}\n{fx_line}" if fx_line else card.fallback_html
        card = VisualCardResult(
            png_bytes=None,
            filename=card.filename,
            caption_html=card.caption_html,
            fallback_html=enriched_fb,
            rendered_with_pillow=False,
        )
    return card, photos_to_send, fx_line


def _build_session_charts_media(
    result: SalesSessionResult,
) -> tuple[list[MediaGroupItem], list[tuple[str, bytes, str]], str]:
    """Build up to 3 Sales methodology charts via MediaGroupItem (PNG) or SVG document fallback."""
    if result.roadmap is None:
        return [], [], "Chưa có lộ trình để dựng biểu đồ."
    pricing_data = load_pricing_catalog()
    try:
        pngs = build_all_methodology_charts_png(
            result.customer_profile,
            result.analysis,
            result.roadmap,
            pricing_data=pricing_data,
        )
    except Exception as exc:
        logger.warning("Lỗi dựng biểu đồ PNG Sales (fallback sang SVG): %s", exc)
        pngs = {}

    if pngs:
        media_items: list[MediaGroupItem] = []
        for idx, (key, (raw_bytes, cap)) in enumerate(list(pngs.items())[:3]):
            if not raw_bytes:
                continue
            cap_html = _truncate_tg_caption(f"<b>{idx + 1}/3 • {escape_tg_html(cap)}</b>", 1024)
            media_items.append(
                MediaGroupItem(
                    filename=f"{result.session_id}_{key.lower()}.png",
                    photo_bytes=raw_bytes,
                    caption=cap_html,
                    parse_mode="HTML",
                )
            )
        if media_items:
            return media_items, [], f"Đã tạo <b>{len(media_items)}</b> biểu đồ lộ trình &amp; phân bổ Mandays (PNG 300-DPI)."

    # Safe SVG attachment fallback when Pillow is missing
    try:
        svgs = build_all_methodology_charts_svg(
            result.customer_profile,
            result.analysis,
            result.roadmap,
            pricing_data=pricing_data,
        )
    except Exception as exc:
        logger.warning("Lỗi dựng biểu đồ SVG Sales: %s", exc)
        return [], [], f"Không dựng được biểu đồ: {escape_tg_html(exc)}"

    docs: list[tuple[str, bytes, str]] = []
    for key, markup in list(svgs.items())[:3]:
        svg_bytes = str(markup or "").encode("utf-8")
        if svg_bytes:
            docs.append((f"{result.session_id}_{key.lower()}.svg", svg_bytes, f"Biểu đồ Sales {key} ({result.session_id})"))
    note = (
        f"Đã đính kèm <b>{len(docs)}</b> biểu đồ vector SVG (chế độ không có Pillow)."
        if docs
        else "Chưa có dữ liệu biểu đồ."
    )
    return [], docs, note


def _parse_quick_quote_args(arg_text: str) -> tuple[str, str, int, float, float | None]:
    raw = _nfc(arg_text)
    parts = [p.strip() for p in raw.split("|") if p.strip()]
    company = parts[0] if parts else raw[:80] or "Khách hàng Telegram"
    scope = parts[1] if len(parts) > 1 else raw
    emp = 30
    disc = 0.0
    m_emp = re.search(r"(\d{1,5})\s*(?:nv|nhân\s*sự|nhan\s*su|nguoi|người)", raw, flags=re.IGNORECASE)
    if m_emp:
        emp = max(1, int(m_emp.group(1)))
    m_disc = re.search(r"(\d{1,2}(?:[.,]\d+)?)\s*%", raw)
    if m_disc:
        disc = max(0.0, min(50.0, float(m_disc.group(1).replace(",", "."))))
    ha_match = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:ha|hecta|héc[- ]?ta)\b", raw, flags=re.IGNORECASE)
    farming_ha = float(ha_match.group(1).replace(",", ".")) if ha_match else None
    return company, scope, emp, disc, farming_ha


def _extract_standards_from_text(text: str) -> list[str]:
    low = _nfc(text).lower()
    mapping = [
        ("9001", "ISO 9001:2015"),
        ("14001", "ISO 14001:2015"),
        ("45001", "ISO 45001:2018"),
        ("22000", "ISO 22000:2018"),
        ("fssc", "FSSC 22000 v6"),
        ("haccp", "HACCP"),
        ("vietgap", "VietGAP"),
        ("globalgap", "GlobalG.A.P."),
        ("13485", "ISO 13485:2016"),
        ("27001", "ISO/IEC 27001:2022"),
        ("50001", "ISO 50001:2018"),
        ("14064", "ISO 14064-1:2018"),
        ("17025", "ISO/IEC 17025:2017"),
    ]
    found: list[str] = []
    for needle, code in mapping:
        if needle in low and code not in found:
            found.append(code)
    return found


def _render_intake_confirmation_card(
    orch: SalesAdvisorOrchestrator,
    result: SalesSessionResult,
    *,
    ocr_res: OCRBusinessLicenseResult | None = None,
    ocr_fallback_note: str = "",
    secret: str,
    edit_message: bool = False,
    title: str = "XÁC NHẬN HỒ SƠ ĐKKD & BÁO GIÁ SƠ BỘ",
) -> dict[str, Any]:
    prof = result.customer_profile
    scale = result.analysis.scale
    q = result.quotation
    t1 = q.option_1_totals if q else None
    t2 = q.option_2_totals if q else None
    is_ha_mode = scale.scale_basis == "FARMING_AREA_HA"
    scale_metric = (
        f"{prof.farming_area_ha:g} ha"
        if is_ha_mode and prof.farming_area_ha is not None
        else f"{prof.total_employees} nhân sự"
    )

    info_lines = [
        f"🆔 Phiên: <code>{escape_tg_html(result.session_id)}</code> • Trạng thái: <b>{escape_tg_html(result.lifecycle_status)}</b>",
        f"🏢 Doanh nghiệp: <b>{escape_tg_html(prof.company_name)}</b>",
        f"🧾 MST / ĐKKD: <code>{escape_tg_html(prof.tax_code or 'Chưa đọc được')}</code> • {escape_tg_html(prof.legal_entity_type)}",
    ]
    if prof.headquarters_address:
        info_lines.append(f"📍 Trụ sở: {escape_tg_html(prof.headquarters_address[:140])}")
    if prof.business_scope:
        info_lines.append(f"🏭 Ngành nghề: {escape_tg_html(prof.business_scope[:160])}")
    if ocr_res and ocr_res.legal_representative:
        info_lines.append(f"👤 Đại diện PL: {escape_tg_html(ocr_res.legal_representative)}")
    if ocr_res and ocr_res.confidence_note:
        info_lines.append(f"📝 <i>OCR: {escape_tg_html(ocr_res.confidence_note[:140])}</i>")
    if ocr_fallback_note:
        info_lines.append(f"ℹ️ <i>{escape_tg_html(ocr_fallback_note)}</i>")

    scale_lines = [
        f"⚖️ <b>Quy mô kép:</b> <b>{escape_tg_html(scale.scale_label_vi)}</b> ({escape_tg_html(scale_metric)})",
        f"🧭 Chế độ tính: <code>{'Diện tích (ha)' if is_ha_mode else 'Nhân sự & Phòng ban'}</code>",
        f"🏷️ Tiêu chuẩn: <b>{escape_tg_html(', '.join(result.analysis.recommended_standards) or 'ISO 9001:2015')}</b>",
        f"🔖 Mã HS: <code>{escape_tg_html(', '.join(result.product_codes.primary_hs_codes[:4]) or '—')}</code>",
    ]

    quote_lines: list[str] = []
    if t1 is not None:
        quote_lines.append(
            f"💎 PA1 Chuyên sâu: <b>{t1.grand_total_vnd:,.0f} VND</b> (~<b>${t1.grand_total_usd:,.2f}</b>)"
        )
    if t2 is not None:
        quote_lines.append(
            f"⚡ PA2 Cơ bản: <b>{t2.grand_total_vnd:,.0f} VND</b> (~<b>${t2.grand_total_usd:,.2f}</b>)"
        )
    fx_line = _format_vcb_fx_line(q, orch)
    if fx_line:
        quote_lines.append(fx_line)
    if result.lifecycle_status == "PENDING_DISCOUNT_APPROVAL":
        quote_lines.append("🔒 <b>PENDING_DISCOUNT_APPROVAL:</b> Chiết khấu vượt trần, đang khóa chờ Admin duyệt.")

    sections = ["\n".join(info_lines), "\n".join(scale_lines)]
    if quote_lines:
        sections.append("\n".join(quote_lines))
    banner_17025 = _iso_17025_banner_html(result.analysis, prof)
    if banner_17025:
        sections.append(banner_17025)

    msg = _render_mobile_card(
        title,
        sections,
        subtitle=f"Bấm chuyển đổi Nhân sự / Diện tích (ha) hoặc xem thẻ 2 PA",
        footer="Dữ liệu ĐKKD & quy mô có thể chỉnh tiếp bằng /quote hoặc chat",
    )

    emp_lbl = "✅ 👥 Nhân sự" if not is_ha_mode else "👥 Nhân sự"
    ha_lbl = "✅ 🌾 Diện tích (ha)" if is_ha_mode else "🌾 Diện tích (ha)"
    btns = _pack_thumb_rows(
        [
            _make_btn(emp_lbl, "q", result.session_id, "scemp", secret=secret),
            _make_btn(ha_lbl, "q", result.session_id, "scha", secret=secret),
            _make_btn("📊 Thẻ 2 Phương án", "q", result.session_id, "cmp", secret=secret),
            _make_btn("📈 3 Biểu đồ Sales", "q", result.session_id, "cht", secret=secret),
            _make_btn("🔎 Chi tiết phiên", "q", result.session_id, "det", secret=secret),
            _make_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret),
        ],
        max_per_row=2,
    )
    return {
        "allowed": True,
        "ok": True,
        "sales_session_id": result.session_id,
        "lifecycle_status": result.lifecycle_status,
        "scale_basis": scale.scale_basis,
        "requires_iso_17025": bool(banner_17025),
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": btns,
        "edit_message": edit_message,
    }


# ---------------------------------------------------------------------------
# Public Slash Commands & Media Intake Hook (#84 Section 5)
# ---------------------------------------------------------------------------
def _validate_sales_ocr_upload(
    session_id: str,
    file_bytes: bytes,
    filename: str,
    mime_type: str,
    caption: str,
) -> tuple[str, str, str, dict[str, Any] | None]:
    """Kiểm định tệp ĐKKD (rỗng, kích thước, magic bytes, bom ảnh/ZIP) & lọc SK-18 cho caption."""
    if not file_bytes:
        msg = frame_box("TỆP ĐKKD RỖNG", ["Không đọc được dữ liệu từ tệp gửi lên. Vui lòng gửi lại ảnh/PDF rõ nét."])
        return "", "", "", {"allowed": True, "ok": False, "session_id": session_id, "reply": msg, "message": msg, "error": "Tệp gửi lên bị rỗng.", "parse_mode": "HTML"}
    if len(file_bytes) > _MAX_OCR_FILE_BYTES:
        msg = frame_box("TỆP QUÁ GIỚI HẠN", ["Telegram Sales OCR hỗ trợ tối đa 20 MB."])
        return "", "", "", {"allowed": True, "ok": False, "session_id": session_id, "reply": msg, "message": msg, "error": "Tệp vượt quá 20 MB.", "parse_mode": "HTML"}

    safe_leaf = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", Path(filename or "dkkd.jpg").name).strip(". ") or "dkkd.jpg"
    ext = Path(safe_leaf).suffix.lower()
    eff_mime = (mime_type or "").strip().lower()
    if not eff_mime or eff_mime == "application/octet-stream":
        eff_mime = {".pdf": "application/pdf", ".png": "image/png", ".webp": "image/webp"}.get(ext, "image/jpeg")

    from api.gateways.telegram_media import check_telegram_prompt_injection, validate_media_upload

    val = validate_media_upload(file_bytes, filename=safe_leaf, mime_type=eff_mime, max_bytes=_MAX_OCR_FILE_BYTES)
    if not val.ok:
        msg = frame_box("TỆP ĐKKD KHÔNG HỢP LỆ", [escape_tg_html(val.error)])
        return "", "", "", {"allowed": True, "ok": False, "session_id": session_id, "reply": msg, "message": msg, "error": val.error, "parse_mode": "HTML"}
    eff_mime = val.mime_type or eff_mime

    cap_ok, cap_sanitized, cap_err = check_telegram_prompt_injection(caption, for_rag_import=False)
    if not cap_ok:
        msg = frame_box("CHẶN NỘI DUNG KHÔNG AN TOÀN (SK-18)", [escape_tg_html(cap_err)])
        return "", "", "", {"allowed": True, "ok": False, "session_id": session_id, "reply": msg, "message": msg, "error": cap_err, "parse_mode": "HTML"}
    return safe_leaf, eff_mime, cap_sanitized, None


def _build_sales_ocr_intake(
    ocr_res: OCRBusinessLicenseResult,
    safe_leaf: str,
    caption: str,
    ocr_fallback_note: str,
) -> tuple[CustomerIntakeInput, float, str]:
    """Gộp kết quả OCR ĐKKD và caption thành `CustomerIntakeInput` cùng chiết khấu & ghi chú fallback."""
    clean_cap = _nfc(caption)
    stripped_cap = re.sub(r"^/(?:ocr|dkkd|sales|quote)\b", "", clean_cap, flags=re.IGNORECASE).strip()
    cap_company, cap_scope, cap_emp, cap_disc, cap_ha = (
        _parse_quick_quote_args(stripped_cap) if stripped_cap else ("", "", 30, 0.0, None)
    )
    ocr_company = _nfc(ocr_res.company_name)
    company_name = ocr_company or (cap_company if "|" in stripped_cap else "") or "Doanh nghiệp (từ ĐKKD)"
    business_scope = _nfc(ocr_res.business_scope) or cap_scope or "Tư vấn chứng nhận hệ thống quản lý ISO"
    req_stds = _extract_standards_from_text(f"{business_scope} {stripped_cap}")
    note = ocr_fallback_note
    if not ocr_company and not note:
        note = "Chưa nhận diện rõ tên DN trên ảnh/PDF — đang dùng khung mặc định, bạn có thể bổ sung bằng /quote."

    intake = CustomerIntakeInput(
        company_name=company_name,
        tax_code=_nfc(ocr_res.tax_code) or None,
        legal_entity_type=_nfc(ocr_res.legal_entity_type) or None,
        headquarters_address=_nfc(ocr_res.headquarters_address) or None,
        business_scope=business_scope,
        estimated_total_employees=cap_emp,
        department_count=max(2, min(12, cap_emp // 10 + 2)),
        farming_area_ha=cap_ha,
        requested_standards=req_stds,
        include_iaf_mark=True,
        ocr_source_file=safe_leaf,
    )
    return intake, cap_disc, note


def handle_sales_media_intake(
    principal: AuthPrincipal,
    session_id: str,
    file_bytes: bytes,
    filename: str,
    *,
    mime_type: str = "image/jpeg",
    caption: str = "",
    secret: str,
    db: DualDatabaseAdapter | None = None,
) -> dict[str, Any]:
    """Đọc ảnh/PDF ĐKKD (SK-21) qua Telegram -> thẻ xác nhận Mobile HTML + Dual-Scale toggle + cảnh báo ISO/IEC 17025."""
    if not _has_sales_access(principal):
        return _deny_sales(session_id, "Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Sales (OCR ĐKKD).")

    _set_await_ocr_flag(principal, session_id, False)

    safe_leaf, eff_mime, safe_caption, err_resp = _validate_sales_ocr_upload(
        session_id,
        file_bytes,
        filename,
        mime_type,
        caption,
    )
    if err_resp is not None:
        return err_resp

    orch = _get_sales_orch(db)
    ocr_res = OCRBusinessLicenseResult()
    ocr_fallback_note = ""
    try:
        ocr_res = analyze_business_license_document(
            file_bytes,
            mime_type=eff_mime,
            filename=safe_leaf,
            bridge=orch._effective_bridge(),
        )
    except Exception as exc:
        logger.warning("Sales ĐKKD OCR fallback cho %s: %s", safe_leaf, exc)
        ocr_fallback_note = f"OCR fallback ({type(exc).__name__}): dùng mô tả kèm theo."

    ocr_safe, ocr_err = _check_sales_ocr_safety(ocr_res)
    if not ocr_safe:
        msg = frame_box("CHẶN PROMPT INJECTION TRONG ẢNH ĐKKD (SK-18)", [escape_tg_html(ocr_err)])
        return {"allowed": True, "ok": False, "session_id": session_id, "reply": msg, "message": msg, "error": ocr_err, "parse_mode": "HTML"}

    intake, cap_disc, ocr_fallback_note = _build_sales_ocr_intake(ocr_res, safe_leaf, safe_caption, ocr_fallback_note)
    try:
        res = orch.create_and_analyze_session(
            principal,
            intake,
            pricing_cfg=SessionPricingConfig(
                discount_pct=cap_disc,
                currency_mode="BOTH",
                include_iaf_mark=True,
            ),
            auto_build_demo=True,
            dkkd_image_bytes=None,
            ocr_source_file=safe_leaf,
        )
    except (ValueError, PermissionError) as exc:
        return _deny_sales(session_id, str(exc))

    payload = _render_intake_confirmation_card(
        orch,
        res,
        ocr_res=ocr_res,
        ocr_fallback_note=ocr_fallback_note,
        secret=secret,
        edit_message=False,
    )
    payload["session_id"] = session_id
    payload["ocr_extracted"] = ocr_res.model_dump()
    return payload


def render_sales_menu(
    principal: AuthPrincipal,
    session_id: str,
    secret: str,
    *,
    edit_message: bool = False,
) -> dict[str, Any]:
    if not _has_sales_access(principal):
        return _deny_sales(session_id, "Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Sales.")

    role_line = (
        "• Vai trò: <b>Admin (Toàn quyền CRM &amp; duyệt chiết khấu)</b>"
        if principal.is_admin
        else f"• Trần chiết khấu của bạn: <b>{principal.permissions.max_discount_pct:.0f}%</b>"
    )
    sections = [
        role_line,
        "\n".join(
            [
                "• <code>/hs &lt;sản phẩm&gt;</code> — Quét mã HS / VSIC / IAF EA",
                "• <code>/quote &lt;Công ty | Mô tả | số NV | %CK&gt;</code> — Báo giá 2 PA",
                "• <code>/crm</code> — Quản lý hồ sơ Sales &amp; chốt HITL #1",
                "• Gửi ảnh/PDF ĐKKD kèm <code>/ocr</code> — Tự động trích xuất thông tin",
            ]
        ),
    ]
    msg = _render_mobile_card(
        "TƯ VẤN & BÁN HÀNG ISO (SALES)",
        sections,
        footer="Chọn thao tác nhanh bên dưới",
    )
    raw_btns: list[dict[str, str] | None] = [
        _make_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret),
        _make_btn("📸 Quét ĐKKD (OCR)", "q", "all", "ocr", secret=secret),
    ]
    if principal.is_admin or principal.permissions.can_view_pricing_catalog:
        raw_btns.append(_make_btn("💰 Bảng giá ISO", "q", "all", "cat", secret=secret))
    raw_btns.append(_make_btn("🏠 Menu chính", "m", "home", "go", secret=secret))
    return {
        "allowed": True,
        "ok": True,
        "session_id": session_id,
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": _pack_thumb_rows(raw_btns, max_per_row=2),
        "edit_message": edit_message,
    }


def handle_hs_command(
    principal: AuthPrincipal,
    session_id: str,
    arg_text: str,
    secret: str,
    *,
    db: DualDatabaseAdapter | None = None,
) -> dict[str, Any]:
    if not _has_sales_access(principal):
        return _deny_sales(session_id, "Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Sales.")
    query = _nfc(arg_text)
    if len(query) < 2:
        msg = frame_box("QUÉT MÃ HS / VSIC / IAF", ["Cú pháp: <code>/hs nước yến sào đóng lọ</code>"])
        return {"allowed": True, "ok": True, "session_id": session_id, "reply": msg, "message": msg, "parse_mode": "HTML"}
    from api.gateways.telegram_media import check_telegram_prompt_injection

    safe_ok, safe_query, block_err = check_telegram_prompt_injection(query, for_rag_import=False)
    if not safe_ok:
        msg = frame_box("CHẶN NỘI DUNG KHÔNG AN TOÀN (SK-18)", [escape_tg_html(block_err)])
        return {"allowed": True, "ok": False, "session_id": session_id, "reply": msg, "message": msg, "error": block_err, "parse_mode": "HTML"}
    query = safe_query
    orch = _get_sales_orch(db)
    scan = orch.analyze_product_codes(query)
    lines = [
        f"• Mô tả: <b>{escape_tg_html(query[:120])}</b>",
        f"• Mã HS gợi ý: <code>{escape_tg_html(', '.join(scan.primary_hs_codes) or '—')}</code>",
        f"• Mã ngành VSIC: <code>{escape_tg_html(', '.join(scan.primary_vsic_codes) or '—')}</code>",
        f"• Mã IAF EA: <code>{escape_tg_html(', '.join(scan.primary_iaf_ea_codes) or '—')}</code>",
    ]
    if scan.items:
        lines.append(f"• Nhóm SP/DV khớp: <b>{escape_tg_html(scan.items[0].product_or_service)}</b>")
    if scan.iso22003_categories:
        lines.append(f"• Nhóm ISO 22003: <code>{escape_tg_html(', '.join(scan.iso22003_categories))}</code>")
        lines.append("⚠️ <i>Ngành Thực phẩm/Nông sản: lưu ý thử nghiệm mẫu theo ISO/IEC 17025.</i>")
    lines.append(f"• <i>{escape_tg_html(scan.confidence_note_vi)}</i>")
    msg = frame_box("KẾT QUẢ QUÉT MÃ SẢN PHẨM & NGÀNH", lines)
    btns = _pack_thumb_rows(
        [
            _make_btn("📂 Mở CRM Sales", "q", "all", "crm", secret=secret),
            _make_btn("🏠 Menu", "m", "home", "go", secret=secret),
        ],
        max_per_row=2,
    )
    return {
        "allowed": True,
        "ok": True,
        "session_id": session_id,
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": btns,
    }


def _format_quick_quote_lines(
    orch: SalesAdvisorOrchestrator,
    res: Any,
    *,
    emp: int,
    farming_ha: float | None,
    principal: AuthPrincipal,
) -> list[str]:
    t1 = res.quotation.option_1_totals if res.quotation else None
    t2 = res.quotation.option_2_totals if res.quotation else None
    scale_metric = f"{farming_ha:g} ha" if farming_ha is not None else f"{emp} NV"
    lines = [
        f"• Phiên: <code>{escape_tg_html(res.session_id)}</code> ({escape_tg_html(res.lifecycle_status)})",
        f"• Doanh nghiệp: <b>{escape_tg_html(res.customer_profile.company_name)}</b>",
        f"• Hạng quy mô: <b>{escape_tg_html(res.analysis.scale.scale_label_vi)}</b> ({escape_tg_html(scale_metric)})",
    ]
    if t1 is not None:
        lines.append(f"• PA1 Chuyên sâu (gồm VAT): <b>{t1.grand_total_vnd:,.0f} VND</b> (~<b>${t1.grand_total_usd:,.2f}</b>)")
    if t2 is not None:
        lines.append(f"• PA2 Cơ bản (gồm VAT): <b>{t2.grand_total_vnd:,.0f} VND</b> (~<b>${t2.grand_total_usd:,.2f}</b>)")
    fx_line = _format_vcb_fx_line(res.quotation, orch)
    if fx_line:
        lines.append(f"• {fx_line}")
    if t1 is not None:
        lines.append(f"• Chiết khấu yêu cầu: <b>{t1.discount_pct:.1f}%</b>")
    if res.lifecycle_status == "PENDING_DISCOUNT_APPROVAL":
        lines.append(
            f"🔒 <b>KHÓA CHỜ DUYỆT (PENDING_DISCOUNT_APPROVAL):</b> Chiết khấu vượt trần "
            f"{principal.permissions.max_discount_pct:.0f}% — chờ Admin phê duyệt."
        )
    banner_17025 = _iso_17025_banner_html(res.analysis, res.customer_profile)
    if banner_17025:
        lines.append(banner_17025)
    return lines


def _build_quick_quote_buttons(
    res: Any,
    principal: AuthPrincipal,
    *,
    secret: str,
) -> list[list[dict[str, Any]]]:
    raw_btns: list[dict[str, Any] | None] = [
        _make_btn("🔎 Xem chi tiết", "q", res.session_id, "det", secret=secret),
        _make_btn("📊 Thẻ 2 Phương án", "q", res.session_id, "cmp", secret=secret),
        _make_btn("📈 3 Biểu đồ Sales", "q", res.session_id, "cht", secret=secret),
        _make_sales_webapp_btn("🎯 Pitch Deck (Mini App)", res.session_id),
        _make_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret),
    ]
    if res.lifecycle_status == "PENDING_DISCOUNT_APPROVAL" and principal.is_admin and res.discount_approval_id:
        raw_btns.extend(
            [
                _make_btn("✅ Duyệt CK", "q", res.discount_approval_id, "apv", secret=secret),
                _make_btn("❌ Từ chối CK", "q", res.discount_approval_id, "rej", secret=secret),
            ]
        )
    return _pack_thumb_rows(raw_btns, max_per_row=2)


def handle_quote_command(
    principal: AuthPrincipal,
    session_id: str,
    arg_text: str,
    secret: str,
    *,
    db: DualDatabaseAdapter | None = None,
) -> dict[str, Any]:
    if not _has_sales_access(principal):
        return _deny_sales(session_id, "Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Sales.")
    clean = _nfc(arg_text)
    if len(clean) < 3:
        msg = frame_box(
            "BÁO GIÁ NHANH ISO",
            ["Cú pháp: <code>/quote Công ty ABC | Gia công cơ khí | 45 NV | 5%</code>"],
        )
        return {"allowed": True, "ok": True, "session_id": session_id, "reply": msg, "message": msg, "parse_mode": "HTML"}

    from api.gateways.telegram_media import check_telegram_prompt_injection

    safe_ok, safe_clean, block_err = check_telegram_prompt_injection(clean, for_rag_import=False)
    if not safe_ok:
        msg = frame_box("CHẶN NỘI DUNG KHÔNG AN TOÀN (SK-18)", [escape_tg_html(block_err)])
        return {"allowed": True, "ok": False, "session_id": session_id, "reply": msg, "message": msg, "error": block_err, "parse_mode": "HTML"}
    clean = safe_clean

    company, scope, emp, disc, farming_ha = _parse_quick_quote_args(clean)
    req_stds = _extract_standards_from_text(clean)
    if not req_stds and farming_ha is None:
        req_stds = ["ISO 9001:2015"]
    intake = CustomerIntakeInput(
        company_name=company,
        business_scope=scope,
        estimated_total_employees=emp,
        department_count=max(2, min(12, emp // 10 + 2)),
        farming_area_ha=farming_ha,
        requested_standards=req_stds,
        include_iaf_mark=True,
    )
    orch = _get_sales_orch(db)
    res = orch.create_and_analyze_session(
        principal,
        intake,
        pricing_cfg=SessionPricingConfig(discount_pct=disc, currency_mode="BOTH", include_iaf_mark=True),
        auto_build_demo=True,
    )
    lines = _format_quick_quote_lines(orch, res, emp=emp, farming_ha=farming_ha, principal=principal)
    card, photos_to_send, _ = _build_visual_quote_payload(orch, res)
    msg = frame_box("BÁO GIÁ NHANH ĐÃ KHỞI TẠO", lines)
    if not card.png_bytes and card.fallback_html:
        msg = f"{msg}\n\n{card.fallback_html}"

    out: dict[str, Any] = {
        "allowed": True,
        "ok": True,
        "session_id": session_id,
        "sales_session_id": res.session_id,
        "lifecycle_status": res.lifecycle_status,
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": _build_quick_quote_buttons(res, principal, secret=secret),
    }
    if photos_to_send:
        out["photos_to_send"] = photos_to_send
    return out


def render_crm_view(
    principal: AuthPrincipal,
    session_id: str,
    secret: str,
    *,
    db: DualDatabaseAdapter | None = None,
    page: int = 0,
    edit_message: bool = False,
) -> dict[str, Any]:
    if not _has_sales_access(principal):
        return _deny_sales(session_id, "Tài khoản của bạn chưa được cấp quyền truy cập CRM Sales.")
    orch = _get_sales_orch(db)
    sessions = orch.repo.list_sessions(principal, limit=50)
    total_pages = max(1, (len(sessions) + _CRM_PAGE_SIZE - 1) // _CRM_PAGE_SIZE)
    cur_page = max(0, min(int(page), total_pages - 1))
    slice_items = sessions[cur_page * _CRM_PAGE_SIZE : (cur_page + 1) * _CRM_PAGE_SIZE]

    lines: list[str] = []
    sess_btns: list[dict[str, str] | None] = []
    if not sessions:
        lines.append("Chưa có phiên Sales nào thuộc quyền truy cập của bạn.")
    else:
        for s in slice_items:
            status_val = str(s.get("lifecycle_status") or "")
            lock_tag = " 🔒" if status_val == "PENDING_DISCOUNT_APPROVAL" else ""
            owner_tag = f" • owner: <code>{escape_tg_html(s['owner_id'])}</code>" if principal.is_admin else ""
            lines.append(
                f"• <code>{escape_tg_html(s['session_id'])}</code> — <b>{escape_tg_html(s['company_name'])}</b> "
                f"[{escape_tg_html(status_val)}{lock_tag}] • {float(s['total_vnd'] or 0):,.0f} VND{owner_tag}"
            )
            sess_btns.append(_make_btn(f"🔎 {s['session_id']}", "q", s["session_id"], "det", secret=secret))

    rows: list[list[dict[str, str]]] = _pack_thumb_rows(sess_btns, max_per_row=2)
    pg_row = _build_pagination_row("q", "all", page=cur_page, total_pages=total_pages, secret=secret, page_prefix="p")
    if pg_row:
        rows.append(pg_row)

    if principal.is_admin:
        pending = orch.repo.list_discount_approvals(principal, status="pending", limit=4)
        if pending:
            lines.append("")
            lines.append(f"<b>⏳ Yêu cầu duyệt chiết khấu ({len(pending)}):</b>")
            for a in pending:
                lines.append(
                    f"• <code>{escape_tg_html(a['approval_id'])}</code> ({escape_tg_html(a['session_id'])}) "
                    f"CK <b>{a['requested_discount_pct']:.1f}%</b> / trần {a['allowed_limit_pct']:.1f}%"
                )
                apv_row = _pack_thumb_rows(
                    [
                        _make_btn(f"✅ Duyệt {a['approval_id']}", "q", a["approval_id"], "apv", secret=secret),
                        _make_btn(f"❌ Từ chối {a['approval_id']}", "q", a["approval_id"], "rej", secret=secret),
                    ],
                    max_per_row=2,
                )
                rows.extend(apv_row)

    footer_btns: list[dict[str, Any] | None] = [_make_btn("📸 Quét ĐKKD (OCR)", "q", "all", "ocr", secret=secret)]
    if principal.is_admin or principal.permissions.can_view_pricing_catalog:
        footer_btns.append(_make_btn("💰 Bảng giá ISO", "q", "all", "cat", secret=secret))
    footer_btns.append(_make_sales_webapp_btn("🎯 Pitch Deck (Mini App)", ""))
    footer_btns.append(_make_btn("🏠 Menu chính", "m", "home", "go", secret=secret))
    rows.extend(_pack_thumb_rows(footer_btns, max_per_row=2))

    title = (
        f"CRM SALES (TẤT CẢ — ADMIN • {cur_page + 1}/{total_pages})"
        if principal.is_admin
        else f"CRM SALES (CỦA BẠN • {cur_page + 1}/{total_pages})"
    )
    msg = frame_box(title, lines)
    return {
        "allowed": True,
        "ok": True,
        "session_id": session_id,
        "sessions_count": len(sessions),
        "page": cur_page,
        "total_pages": total_pages,
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": rows,
        "edit_message": edit_message,
    }


# ---------------------------------------------------------------------------
# Callback Sub-handlers (`kind="q"`)
# ---------------------------------------------------------------------------
def _load_owned_session(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    entity_id: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    try:
        sess = orch.repo.get_session(principal, entity_id)
    except PermissionError:
        return None, {"ok": False, "error": "⛔ Bạn không có quyền xem phiên Sales của người dùng khác."}
    if sess is None:
        return None, {"ok": False, "error": f"Không tìm thấy phiên Sales `{entity_id}`."}
    try:
        assert_owner_access(principal, sess["owner_id"])
    except PermissionError:
        return None, {"ok": False, "error": "⛔ Bạn không có quyền xem phiên Sales của người dùng khác."}
    return sess, None


def _handle_detail_callback(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    entity_id: str,
    secret: str,
    *,
    edit_message: bool = True,
) -> dict[str, Any]:
    sess, err = _load_owned_session(orch, principal, entity_id)
    if err is not None or sess is None:
        return err or {"ok": False, "error": "Không tải được phiên Sales."}

    result = SalesSessionResult.model_validate(sess["payload"])
    q = result.quotation
    t1 = q.option_1_totals if q else None
    t2 = q.option_2_totals if q else None
    is_locked = sess["lifecycle_status"] == "PENDING_DISCOUNT_APPROVAL"
    is_ha_mode = result.analysis.scale.scale_basis == "FARMING_AREA_HA"

    lines = [
        f"• Phiên: <code>{escape_tg_html(sess['session_id'])}</code>",
        f"• Doanh nghiệp: <b>{escape_tg_html(sess['company_name'])}</b>",
        f"• Trạng thái: <b>{escape_tg_html(sess['lifecycle_status'])}</b>" + (" 🔒" if is_locked else ""),
        f"• Quy mô: <b>{escape_tg_html(result.analysis.scale.scale_label_vi)}</b> ({'Diện tích ha' if is_ha_mode else 'Nhân sự'})",
        f"• Tiêu chuẩn: <code>{escape_tg_html(', '.join(result.analysis.recommended_standards) or 'ISO 9001:2015')}</code>",
    ]
    if t1 is not None:
        lines.append(f"• PA1 Chuyên sâu: <b>{t1.grand_total_vnd:,.0f} VND</b> (~<b>${t1.grand_total_usd:,.2f}</b>) • CK {float(sess['discount_pct'] or 0):.1f}%")
    else:
        lines.append(f"• Tổng PA1: <b>{float(sess['total_vnd'] or 0):,.0f} VND</b> (CK {float(sess['discount_pct'] or 0):.1f}%)")
    if t2 is not None:
        lines.append(f"• PA2 Cơ bản: <b>{t2.grand_total_vnd:,.0f} VND</b> (~<b>${t2.grand_total_usd:,.2f}</b>)")
    fx_line = _format_vcb_fx_line(q, orch)
    if fx_line:
        lines.append(f"• {fx_line}")

    if is_locked:
        lines.append(
            "🔒 <b>Đang khóa chốt/xuất/bàn giao:</b> Chiết khấu vượt trần đang chờ Quản trị viên (Admin) phê duyệt."
        )
    banner_17025 = _iso_17025_banner_html(result.analysis, result.customer_profile)
    if banner_17025:
        lines.append(banner_17025)
    linked_tid = str(sess.get("linked_delivery_task_id") or "").strip()
    if linked_tid:
        lines.append(f"• Đã bàn giao HITL #1: <code>{escape_tg_html(linked_tid)}</code>")

    raw_btns: list[dict[str, Any] | None] = [
        _make_btn("📊 Thẻ 2 PA (PNG)", "q", entity_id, "cmp", secret=secret),
        _make_btn("📈 3 Biểu đồ Sales", "q", entity_id, "cht", secret=secret),
        _make_btn("✅ 👥 Theo NV" if not is_ha_mode else "👥 Theo NV", "q", entity_id, "scemp", secret=secret),
        _make_btn("✅ 🌾 Theo ha" if is_ha_mode else "🌾 Theo ha", "q", entity_id, "scha", secret=secret),
        _make_sales_webapp_btn("🎯 Pitch Deck (Mini App)", entity_id),
    ]
    if is_locked:
        if principal.is_admin and result.discount_approval_id:
            raw_btns.extend(
                [
                    _make_btn("✅ Duyệt CK", "q", result.discount_approval_id, "apv", secret=secret),
                    _make_btn("❌ Từ chối CK", "q", result.discount_approval_id, "rej", secret=secret),
                ]
            )
    else:
        if principal.is_admin or principal.permissions.can_export_sales_files:
            raw_btns.append(_make_btn("📥 Xuất bộ Sales", "q", entity_id, "exp", secret=secret))
        if sess["lifecycle_status"] in ("DRAFT_DEMO", "REFINING"):
            raw_btns.append(_make_btn("✅ Chốt bản Agreed", "q", entity_id, "agr", secret=secret))
        if (
            not linked_tid
            and sess["lifecycle_status"] in ("AGREED_FINAL", "CONTRACTED")
            and (principal.is_admin or principal.permissions.can_handoff_to_delivery)
        ):
            raw_btns.append(_make_btn("🚀 Chuyển giao HITL #1", "q", entity_id, "hand", secret=secret))

    if linked_tid and (principal.is_admin or principal.permissions.can_use_delivery):
        raw_btns.append(_make_btn(f"📂 Mở dự án {linked_tid}", "p", linked_tid, "sel", secret=secret))

    raw_btns.extend(
        [
            _make_btn("⬅️ Quay lại CRM", "q", "all", "crm", secret=secret),
            _make_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
        ]
    )
    msg = frame_box("CHI TIẾT PHIÊN SALES", lines)
    return {
        "ok": True,
        "kind": "sales",
        "entity_id": entity_id,
        "lifecycle_status": sess["lifecycle_status"],
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": _pack_thumb_rows(raw_btns, max_per_row=2),
        "edit_message": edit_message,
    }


def _handle_compare_card_callback(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    entity_id: str,
    secret: str,
) -> dict[str, Any]:
    sess, err = _load_owned_session(orch, principal, entity_id)
    if err is not None or sess is None:
        return err or {"ok": False, "error": "Không tải được phiên Sales."}

    result = SalesSessionResult.model_validate(sess["payload"])
    if result.quotation is None:
        from src.sales.agents.proposal_agents import run_quotation_agent

        fx = orch.get_fx_rate()
        result.quotation = run_quotation_agent(
            result.customer_profile,
            result.analysis,
            result.pricing_config,
            principal=principal,
            exchange_rate=fx,
            db=orch.db,
            session_id=entity_id,
        )

    card, photos_to_send, fx_line = _build_visual_quote_payload(orch, result)
    sections = [card.caption_html if card.png_bytes else card.fallback_html]
    if card.png_bytes and fx_line:
        sections.append(fx_line)
    if result.lifecycle_status == "PENDING_DISCOUNT_APPROVAL":
        sections.append("🔒 <b>PENDING_DISCOUNT_APPROVAL:</b> Đang chờ Admin duyệt chiết khấu vượt trần.")
    banner_17025 = _iso_17025_banner_html(result.analysis, result.customer_profile)
    if banner_17025:
        sections.append(banner_17025)

    msg = _render_mobile_card(
        f"SO SÁNH BÁO GIÁ 2 PHƯƠNG ÁN • {entity_id}",
        sections,
        footer="Đính kèm thẻ PNG trực quan" if card.png_bytes else "Chế độ HTML chuẩn (không dùng Pillow)",
    )
    raw_btns: list[dict[str, str] | None] = [
        _make_btn("📈 3 Biểu đồ Sales", "q", entity_id, "cht", secret=secret),
        _make_btn("🔎 Chi tiết phiên", "q", entity_id, "det", secret=secret),
    ]
    if result.lifecycle_status != "PENDING_DISCOUNT_APPROVAL":
        if result.lifecycle_status in ("DRAFT_DEMO", "REFINING"):
            raw_btns.append(_make_btn("✅ Chốt bản Agreed", "q", entity_id, "agr", secret=secret))
        if principal.is_admin or principal.permissions.can_export_sales_files:
            raw_btns.append(_make_btn("📥 Xuất bộ Sales", "q", entity_id, "exp", secret=secret))

    out: dict[str, Any] = {
        "ok": True,
        "kind": "sales_compare",
        "entity_id": entity_id,
        "rendered_with_pillow": card.rendered_with_pillow,
        "fallback_html": card.fallback_html,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": _pack_thumb_rows(raw_btns, max_per_row=2),
    }
    if photos_to_send:
        out["photos_to_send"] = photos_to_send
    return out


def _handle_charts_album_callback(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    entity_id: str,
    secret: str,
) -> dict[str, Any]:
    with _get_sales_action_lock(f"cht:{entity_id}"):
        sess, err = _load_owned_session(orch, principal, entity_id)
        if err is not None or sess is None:
            return err or {"ok": False, "error": "Không tải được phiên Sales."}

        sig = (
            entity_id,
            str(sess.get("lifecycle_status") or ""),
            float(sess.get("discount_pct") or 0.0),
            float(sess.get("total_vnd") or 0.0),
            str(sess.get("updated_at") or ""),
        )
        cached = _get_cached_export(f"cht:{entity_id}", sig)
        if cached is not None:
            return cached

        result = SalesSessionResult.model_validate(sess["payload"])
        if result.roadmap is None:
            from src.sales.agents.proposal_agents import run_roadmap_agent

            result.roadmap = run_roadmap_agent(
                result.customer_profile,
                result.analysis,
                selected_option=result.selected_option,
                selected_standards=result.analysis.recommended_standards,
                session_id=entity_id,
                pricing_cfg=result.pricing_config,
                catalog=orch.catalog,
            )

        media_items, fallback_docs, note_html = _build_session_charts_media(result)
        msg = _render_mobile_card(
            f"BỘ 3 BIỂU ĐỒ TƯ VẤN SALES • {entity_id}",
            [
                f"🏢 <b>{escape_tg_html(result.customer_profile.company_name)}</b>",
                note_html,
                "1️⃣ Lưu đồ 4 giai đoạn • 2️⃣ Phân bổ Mandays &amp; Độc lập 3 bên • 3️⃣ Gantt 36 tháng",
            ],
        )
        btns = _pack_thumb_rows(
            [
                _make_btn("📊 Thẻ 2 Phương án", "q", entity_id, "cmp", secret=secret),
                _make_btn("🔎 Chi tiết phiên", "q", entity_id, "det", secret=secret),
                _make_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret),
                _make_btn("🏠 Menu chính", "m", "home", "go", secret=secret),
            ],
            max_per_row=2,
        )
        out: dict[str, Any] = {
            "ok": True,
            "kind": "sales_charts",
            "entity_id": entity_id,
            "message": msg,
            "reply": msg,
            "parse_mode": "HTML",
            "buttons": btns,
            "deduplicated": False,
        }
        if media_items:
            out["media_group_to_send"] = media_items
        if fallback_docs:
            out["documents_to_send"] = fallback_docs
        _store_cached_export(f"cht:{entity_id}", sig, out)
        return out


def _handle_scale_toggle_callback(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    entity_id: str,
    action: str,
    secret: str,
) -> dict[str, Any]:
    sess, err = _load_owned_session(orch, principal, entity_id)
    if err is not None or sess is None:
        return err or {"ok": False, "error": "Không tải được phiên Sales."}

    result = SalesSessionResult.model_validate(sess["payload"])
    use_ha = action == "scha"
    note = ""
    if use_ha and (result.customer_profile.farming_area_ha is None or float(result.customer_profile.farming_area_ha) <= 0):
        result.customer_profile.farming_area_ha = 10.0
        note = "Đang tạm tính 10 ha — dùng /quote kèm số ha thực tế để cập nhật chính xác."

    new_scale = classify_company_scale(
        result.customer_profile,
        use_farming_area_rules=use_ha,
        catalog=orch.catalog,
    )
    result.analysis.scale = new_scale
    try:
        from src.sales.agents.proposal_agents import run_quotation_agent

        fx = orch.get_fx_rate()
        result.quotation = run_quotation_agent(
            result.customer_profile,
            result.analysis,
            result.pricing_config,
            principal=principal,
            exchange_rate=fx,
            db=orch.db,
            session_id=entity_id,
        )
    except Exception as exc:
        logger.warning("Không tính lại được báo giá khi đổi quy mô %s: %s", entity_id, exc)

    tot_vnd = float(
        (
            result.quotation.option_2_totals.grand_total_vnd
            if result.selected_option == DeploymentOption.OPTION_2_BASIC
            else result.quotation.option_1_totals.grand_total_vnd
        )
        if result.quotation
        else sess.get("total_vnd") or 0.0
    )
    orch.repo.upsert_session(
        principal,
        session_id=entity_id,
        company_key=result.company_key,
        company_name=result.customer_profile.company_name,
        lifecycle_status=result.lifecycle_status,
        discount_pct=result.pricing_config.discount_pct,
        total_vnd=tot_vnd,
        linked_delivery_task_id=result.linked_delivery_task_id,
        payload=result.model_dump(mode="json"),
        milestones=sess["milestones"],
    )
    return _render_intake_confirmation_card(
        orch,
        result,
        ocr_fallback_note=note,
        secret=secret,
        edit_message=True,
        title="ĐÃ CHUYỂN CHẾ ĐỘ QUY MÔ KÉP",
    )


def _handle_agree_callback(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    entity_id: str,
    secret: str,
) -> dict[str, Any]:
    sess, err = _load_owned_session(orch, principal, entity_id)
    if err is not None or sess is None:
        return err or {"ok": False, "error": "Không tải được phiên Sales."}
    if sess["lifecycle_status"] == "PENDING_DISCOUNT_APPROVAL":
        return {"ok": False, "error": "🔒 Phiên đang chờ Admin duyệt chiết khấu vượt trần — chưa thể chốt AGREED_FINAL."}
    try:
        res = orch.agree_session(
            principal,
            entity_id,
            AgreeVersionRequest(
                approved_by=principal.display_name or principal.username,
                notes="Chốt bản thống nhất qua Telegram",
            ),
        )
    except (PermissionError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}

    raw_btns: list[dict[str, str] | None] = []
    if principal.is_admin or principal.permissions.can_handoff_to_delivery:
        raw_btns.append(_make_btn("🚀 Chuyển giao HITL #1", "q", entity_id, "hand", secret=secret))
    if principal.is_admin or principal.permissions.can_export_sales_files:
        raw_btns.append(_make_btn("📥 Xuất bộ Sales", "q", entity_id, "exp", secret=secret))
    raw_btns.extend(
        [
            _make_btn("🔎 Chi tiết phiên", "q", entity_id, "det", secret=secret),
            _make_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret),
        ]
    )
    msg = _render_mobile_card(
        f"ĐÃ CHỐT BẢN THỐNG NHẤT • {entity_id}",
        [
            f"🏢 <b>{escape_tg_html(res.customer_profile.company_name)}</b>",
            f"✅ Trạng thái mới: <b>{escape_tg_html(res.lifecycle_status)}</b> (phiên bản v{res.agreed_revision or 1})",
            "Sẵn sàng xuất hồ sơ hoặc chuyển giao sang Delivery HITL #1.",
        ],
    )
    return {
        "ok": True,
        "kind": "sales_agree",
        "entity_id": entity_id,
        "lifecycle_status": res.lifecycle_status,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": _pack_thumb_rows(raw_btns, max_per_row=2),
    }


def _handle_export_callback(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    entity_id: str,
    secret: str,
) -> dict[str, Any]:
    try:
        assert_permission(principal, "can_export_sales_files")
    except PermissionError as exc:
        return {"ok": False, "error": f"⛔ {exc}"}

    with _get_sales_action_lock(f"exp:{entity_id}"):
        sess, err = _load_owned_session(orch, principal, entity_id)
        if err is not None or sess is None:
            return err or {"ok": False, "error": "Không tải được phiên Sales."}
        if sess["lifecycle_status"] == "PENDING_DISCOUNT_APPROVAL":
            return {"ok": False, "error": "🔒 Phiên đang chờ Admin duyệt chiết khấu vượt trần — chưa thể xuất hồ sơ Sales."}

        sig = (
            entity_id,
            str(sess.get("lifecycle_status") or ""),
            float(sess.get("discount_pct") or 0.0),
            float(sess.get("total_vnd") or 0.0),
            str(sess.get("linked_delivery_task_id") or ""),
            int(sess.get("agreed_revision") or 0),
        )
        cached = _get_cached_export(f"exp:{entity_id}", sig)
        if cached is not None:
            has_delivery = bool(str(sess.get("linked_delivery_task_id") or "").strip())
            cached["buttons"] = _build_export_buttons(has_delivery, entity_id, principal, secret=secret)
            return cached

        return _run_export_and_cache(orch, principal, entity_id, secret, sig)


def _collect_export_docs(
    exported_files: dict[str, Any],
    base_dir: Path,
    entity_id: str,
    keys: tuple[tuple[str, str], ...],
) -> list[tuple[str, bytes, str]]:
    docs: list[tuple[str, bytes, str]] = []
    for fkey, label in keys:
        raw_path = str(exported_files.get(fkey) or "").strip()
        if not raw_path:
            continue
        p = Path(raw_path).resolve()
        if not p.is_relative_to(base_dir) or not p.is_file():
            continue
        data = p.read_bytes()
        if 0 < len(data) <= _MAX_DOC_TELEGRAM_BYTES:
            docs.append((p.name, data, f"{entity_id} • {label}"))
    return docs


def _build_export_buttons(
    has_delivery_task: bool,
    entity_id: str,
    principal: AuthPrincipal,
    *,
    secret: str,
) -> list[list[dict[str, str]]]:
    raw_btns: list[dict[str, str] | None] = [_make_btn("🔎 Chi tiết phiên", "q", entity_id, "det", secret=secret)]
    if not has_delivery_task and (principal.is_admin or principal.permissions.can_handoff_to_delivery):
        raw_btns.append(_make_btn("🚀 Chuyển giao HITL #1", "q", entity_id, "hand", secret=secret))
    raw_btns.append(_make_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret))
    return _pack_thumb_rows(raw_btns, max_per_row=2)


def _run_export_and_cache(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    entity_id: str,
    secret: str,
    sig: tuple[Any, ...],
) -> dict[str, Any]:
    try:
        res = orch.finalize_session(
            principal,
            entity_id,
            FinalizeProposalRequest(export_formats=["md", "html", "docx", "pptx", "charts"]),
        )
    except (PermissionError, ValueError) as exc:
        return {"ok": False, "error": str(exc)}

    base_dir = (orch.output_root / entity_id).resolve()
    preferred_keys = (
        ("methodology_docx", "Phương pháp luận (.docx)"),
        ("quotation_docx", "Báo giá dịch vụ (.docx)"),
        ("presentation_pptx", "Slide thuyết trình (.pptx)"),
    )
    fallback_keys = (
        ("methodology_html", "Phương pháp luận (.html)"),
        ("quotation_html", "Báo giá (.html)"),
    )
    docs_to_send = _collect_export_docs(res.exported_files, base_dir, entity_id, preferred_keys)
    if not docs_to_send:
        docs_to_send = _collect_export_docs(res.exported_files, base_dir, entity_id, fallback_keys)

    media_items, fallback_svg_docs, _ = _build_session_charts_media(res)
    if not media_items and fallback_svg_docs:
        docs_to_send.extend(fallback_svg_docs[:3])

    qc = res.qc_report
    qc_txt = f"{qc.passed_count}/{qc.total_count} đạt" if qc else "Đã kiểm"
    msg = _render_mobile_card(
        f"XUẤT TRỌN BỘ HỒ SƠ SALES • {entity_id}",
        [
            f"🏢 <b>{escape_tg_html(res.customer_profile.company_name)}</b>",
            f"🛡️ PDCA QC Gate: <b>{escape_tg_html(qc_txt)}</b> • Trạng thái: <b>{escape_tg_html(res.lifecycle_status)}</b>",
            f"📎 Đính kèm: <b>{len(docs_to_send)}</b> tài liệu &amp; <b>{len(media_items)}</b> biểu đồ.",
        ],
    )
    out: dict[str, Any] = {
        "ok": True,
        "kind": "sales_export",
        "entity_id": entity_id,
        "lifecycle_status": res.lifecycle_status,
        "documents_to_send": docs_to_send,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": _build_export_buttons(bool(res.linked_delivery_task_id), entity_id, principal, secret=secret),
        "deduplicated": False,
    }
    if media_items:
        out["media_group_to_send"] = media_items
    _store_cached_export(f"exp:{entity_id}", sig, out)
    return out


def _handle_catalog_callback(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    session_id: str,
    secret: str,
    *,
    edit_message: bool = True,
) -> dict[str, Any]:
    try:
        cat_res = orch.get_pricing_catalog(principal)
    except PermissionError as exc:
        return {"ok": False, "error": f"⛔ {exc}"}

    catalog = cat_res.get("catalog") or {}
    vat_pct = int(catalog.get("vat_rate_percent") or 5)
    iaf_fee = int(((catalog.get("iaf_config") or {}).get("default_fee_per_mark")) or 6_000_000)

    sched = catalog.get("base_training_schedule") or {}
    scale_lines: list[str] = []
    for code in ("SMALL", "SMALL_TO_MEDIUM", "MEDIUM_TO_LARGE", "LARGE"):
        sc = sched.get(code)
        if not isinstance(sc, dict):
            continue
        bd = sc.get("training_mandays_breakdown") or {}
        tot_md = sum(float(v or 0.0) for v in bd.values())
        retail = int(sc.get("training_retail_rate") or 6_000_000)
        scale_lines.append(
            f"• <b>{escape_tg_html(sc.get('scale_label') or code)}</b>: {tot_md:g} MD ({retail:,.0f} đ/MD)"
        )

    matrix = catalog.get("iso_pricing_matrix") or []
    std_lines: list[str] = []
    for item in matrix[:6]:
        if not isinstance(item, dict):
            continue
        scales = item.get("scales") or {}
        s_fee = int(((scales.get("SMALL") or {}).get("certification_fee")) or 0)
        l_fee = int(((scales.get("LARGE") or {}).get("certification_fee")) or 0)
        std_lines.append(
            f"• <code>{escape_tg_html(item.get('code') or '')}</code>: {s_fee / 1e6:g}–{l_fee / 1e6:g} triệu VND"
        )

    fx_line = _format_vcb_fx_line(None, orch)
    meta_lines = [
        f"• VAT chuẩn: <b>{vat_pct}%</b> • Dấu IAF: <b>{iaf_fee:,.0f} VND/dấu</b>",
    ]
    if fx_line:
        meta_lines.append(f"• {fx_line}")

    sections = []
    if scale_lines:
        sections.append("<b>📐 Khung Mandays Đào tạo:</b>\n" + "\n".join(scale_lines))
    if std_lines:
        sections.append("<b>🏷️ Phí Chứng nhận tham chiếu (Nhỏ → Lớn):</b>\n" + "\n".join(std_lines))
    sections.append("\n".join(meta_lines))

    msg = _render_mobile_card(
        "BẢNG GIÁ KHUNG ISOCERT",
        sections,
        footer="Dùng /quote <Công ty | Ngành | số NV | %CK> để lập báo giá chi tiết",
    )
    btns = _pack_thumb_rows(
        [
            _make_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret),
            _make_btn("⬅️ Menu Sales", "q", "all", "menu", secret=secret),
        ],
        max_per_row=2,
    )
    return {
        "ok": True,
        "kind": "sales_catalog",
        "session_id": session_id,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": btns,
        "edit_message": edit_message,
    }


def _handle_ocr_prompt_callback(
    principal: AuthPrincipal,
    session_id: str,
    secret: str,
    *,
    edit_message: bool = True,
) -> dict[str, Any]:
    _set_await_ocr_flag(principal, session_id, True)
    msg = _render_mobile_card(
        "QUÉT GIẤY ĐKKD (OCR TỰ ĐỘNG)",
        [
            "Hãy gửi <b>ảnh chụp (JPG/PNG/WEBP)</b> hoặc <b>tệp PDF</b> Giấy Đăng ký Kinh doanh ngay bây giờ.",
            "Có thể đính kèm chú thích (caption) bổ sung số nhân sự / diện tích / %CK, VD:\n<code>45 NV | 5%</code> hoặc <code>15 ha | VietGAP</code>",
        ],
        footer="Ảnh/PDF tiếp theo bạn gửi sẽ được tự động đưa vào SK-21 OCR ĐKKD",
    )
    btns = _pack_thumb_rows(
        [
            _make_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret),
            _make_btn("⬅️ Menu Sales", "q", "all", "menu", secret=secret),
        ],
        max_per_row=2,
    )
    return {
        "ok": True,
        "kind": "sales_ocr_prompt",
        "session_id": session_id,
        "awaiting_ocr": True,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": btns,
        "edit_message": edit_message,
    }


def _discount_already_reviewed_response(
    approval_id: str,
    existing_sid: str,
    existing_status: str,
    secret: str,
) -> dict[str, Any]:
    msg_dup = frame_box(
        f"ĐÃ XỬ LÝ TRƯỚC ĐÓ • {approval_id}",
        [
            f"• Yêu cầu <code>{escape_tg_html(approval_id)}</code> đã ở trạng thái <b>{escape_tg_html(existing_status)}</b>.",
            "Hệ thống bỏ qua thao tác bấm trùng để bảo vệ nhật ký phê duyệt.",
        ],
    )
    btns_dup = _pack_thumb_rows(
        [
            _make_btn(f"🔎 Mở phiên {existing_sid}", "q", existing_sid, "det", secret=secret),
            _make_btn("📂 Mở lại CRM", "q", "all", "crm", secret=secret),
        ],
        max_per_row=2,
    )
    return {
        "ok": True,
        "kind": "sales_discount",
        "entity_id": approval_id,
        "decision": existing_status,
        "already_reviewed": True,
        "message": msg_dup,
        "reply": msg_dup,
        "parse_mode": "HTML",
        "buttons": btns_dup,
    }


def _handle_discount_callback(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    approval_id: str,
    decision: str,
    secret: str,
) -> dict[str, Any]:
    if not principal.is_admin:
        return {"ok": False, "error": "⛔ Chỉ Quản trị viên (Admin) mới được duyệt chiết khấu vượt trần."}
    with _get_sales_action_lock(f"disc:{approval_id}"):
        existing_row = orch.db.fetchone(
            "SELECT session_id, status FROM sales_discount_approvals WHERE approval_id = ?",
            (approval_id,),
        )
        if existing_row is None:
            return {"ok": False, "error": f"Không tìm thấy yêu cầu `{approval_id}`."}
        existing_sid, existing_status = str(existing_row[0]), str(existing_row[1] or "").lower()
        if existing_status != "pending":
            return _discount_already_reviewed_response(approval_id, existing_sid, existing_status, secret)
        res = orch.repo.review_discount_approval(principal, approval_id, decision=decision, review_note="Duyệt qua Telegram")
        if res is None:
            return {"ok": False, "error": f"Không tìm thấy yêu cầu `{approval_id}`."}
        actual_status = str(res.get("status") or "").lower()
        if actual_status != decision:
            return _discount_already_reviewed_response(approval_id, str(res["session_id"]), actual_status, secret)
        if decision == "approved" and actual_status == "approved":
            sess = orch.repo.get_session(principal, res["session_id"])
            if sess is not None and sess.get("lifecycle_status") == "PENDING_DISCOUNT_APPROVAL":
                payload = dict(sess.get("payload") or {})
                payload["lifecycle_status"] = "DRAFT_DEMO"
                orch.repo.upsert_session(
                    principal,
                    session_id=sess["session_id"],
                    company_key=sess["company_key"],
                    company_name=sess["company_name"],
                    lifecycle_status="DRAFT_DEMO",
                    discount_pct=sess["discount_pct"],
                    total_vnd=sess["total_vnd"],
                    linked_delivery_task_id=sess["linked_delivery_task_id"],
                    payload=payload,
                    milestones=sess["milestones"],
                )
    verb = "ĐÃ DUYỆT" if decision == "approved" else "ĐÃ TỪ CHỐI"
    msg = frame_box(
        f"{verb} CHIẾT KHẤU",
        [
            f"• Mã yêu cầu: <code>{escape_tg_html(approval_id)}</code>",
            f"• Phiên Sales: <code>{escape_tg_html(res['session_id'])}</code>",
        ],
    )
    btns = _pack_thumb_rows(
        [
            _make_btn(f"🔎 Mở phiên {res['session_id']}", "q", res["session_id"], "det", secret=secret),
            _make_btn("📂 Mở lại CRM", "q", "all", "crm", secret=secret),
        ],
        max_per_row=2,
    )
    return {
        "ok": True,
        "kind": "sales_discount",
        "entity_id": approval_id,
        "decision": decision,
        "already_reviewed": False,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": btns,
    }


def _handle_handoff_callback(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    entity_id: str,
    secret: str,
) -> dict[str, Any]:
    try:
        assert_permission(principal, "can_handoff_to_delivery")
    except PermissionError as exc:
        return {"ok": False, "error": str(exc)}

    with _get_sales_action_lock(f"hand:{entity_id}"):
        sess, err = _load_owned_session(orch, principal, entity_id)
        if err is not None or sess is None:
            return err or {"ok": False, "error": "Không tải được phiên Sales."}

        # Double-click protection: if already handed off, do NOT re-create Delivery task
        existing_tid = str(sess.get("linked_delivery_task_id") or "").strip()
        if existing_tid or sess["lifecycle_status"] in ("PROJECT_ACTIVE", "HANDED_OFF_TO_DELIVERY", "COMPLETED"):
            raw_btns: list[dict[str, str] | None] = []
            if existing_tid and (principal.is_admin or principal.permissions.can_use_delivery):
                raw_btns.append(_make_btn(f"📂 Mở dự án {existing_tid}", "p", existing_tid, "sel", secret=secret))
            raw_btns.extend(
                [
                    _make_btn("🔎 Chi tiết Sales", "q", entity_id, "det", secret=secret),
                    _make_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret),
                ]
            )
            msg = _render_mobile_card(
                f"ĐÃ BÀN GIAO TRƯỚC ĐÓ • {entity_id}",
                [
                    f"Phiên Sales <code>{escape_tg_html(entity_id)}</code> đã được chuyển giao sang Delivery trước đó.",
                    f"🆔 Mã dự án Delivery: <code>{escape_tg_html(existing_tid or '—')}</code>",
                ],
            )
            return {
                "ok": True,
                "kind": "sales_handoff",
                "already_handed_off": True,
                "entity_id": entity_id,
                "delivery_task_id": existing_tid,
                "message": msg,
                "reply": msg,
                "parse_mode": "HTML",
                "buttons": _pack_thumb_rows(raw_btns, max_per_row=2),
            }

        try:
            res = handoff_sales_session_to_delivery(principal, entity_id, sales_repo=orch.repo)
        except (PermissionError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}

    raw_btns = []
    if res.delivery_task_id and (principal.is_admin or principal.permissions.can_use_delivery):
        raw_btns.append(_make_btn(f"📂 Mở dự án {res.delivery_task_id}", "p", res.delivery_task_id, "sel", secret=secret))
    raw_btns.extend(
        [
            _make_btn("🔎 Chi tiết Sales", "q", entity_id, "det", secret=secret),
            _make_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret),
        ]
    )
    msg = frame_box(
        "ĐÃ CHUYỂN GIAO SANG HITL #1",
        [
            escape_tg_html(res.message_vi),
            f"• Mã dự án Delivery: <code>{escape_tg_html(res.delivery_task_id)}</code>",
            "Bấm nút bên dưới để mở thẳng dự án Delivery HITL #1.",
        ],
    )
    return {
        "ok": True,
        "kind": "sales_handoff",
        "already_handed_off": False,
        "entity_id": entity_id,
        "delivery_task_id": res.delivery_task_id,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": _pack_thumb_rows(raw_btns, max_per_row=2),
    }


def handle_sales_callback(
    principal: AuthPrincipal,
    session_id: str,
    entity_id: str,
    action: str,
    secret: str,
    *,
    db: DualDatabaseAdapter | None = None,
) -> dict[str, Any]:
    """Re-verify principal permissions & ownership on every signed Sales callback click."""
    if not _has_sales_access(principal):
        return {"ok": False, "error": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Sales."}
    act = str(action or "").strip().lower()
    orch = _get_sales_orch(db)
    if act == "menu":
        return render_sales_menu(principal, session_id, secret, edit_message=True)
    if act == "crm":
        return render_crm_view(principal, session_id, secret, db=orch.db, page=0, edit_message=True)
    if act.startswith("p") and act[1:].isdigit():
        return render_crm_view(principal, session_id, secret, db=orch.db, page=int(act[1:]), edit_message=True)
    if act == "cat":
        return _handle_catalog_callback(orch, principal, session_id, secret, edit_message=True)
    if act == "ocr":
        return _handle_ocr_prompt_callback(principal, session_id, secret, edit_message=True)
    if act == "det":
        return _handle_detail_callback(orch, principal, entity_id, secret, edit_message=True)
    if act == "cmp":
        return _handle_compare_card_callback(orch, principal, entity_id, secret)
    if act == "cht":
        return _handle_charts_album_callback(orch, principal, entity_id, secret)
    if act == "exp":
        return _handle_export_callback(orch, principal, entity_id, secret)
    if act == "agr":
        return _handle_agree_callback(orch, principal, entity_id, secret)
    if act in ("scemp", "scha"):
        return _handle_scale_toggle_callback(orch, principal, entity_id, act, secret)
    if act == "apv":
        return _handle_discount_callback(orch, principal, entity_id, "approved", secret)
    if act == "rej":
        return _handle_discount_callback(orch, principal, entity_id, "rejected", secret)
    if act == "hand":
        return _handle_handoff_callback(orch, principal, entity_id, secret)
    return {"ok": False, "error": f"Hành động Sales callback không hợp lệ: {action}"}
