"""Telegram Enterprise ISO CRM slash commands (`/nangluc`, `/sosanhgia`, `/tailieu`, `/khachhang`).

Mọi lệnh tuân thủ Granular RBAC fail-closed (`src.core.enterprise_rbac`), lọc SK-18
và thoát ký tự HTML an toàn (`escape_tg_html`).
"""

from __future__ import annotations

import logging
from typing import Any

from api.gateways.telegram_media import check_telegram_prompt_injection
from api.gateways.telegram_ui import escape_tg_html, frame_box
from src.core.user_auth import AuthPrincipal
from src.enterprise import (
    list_and_compare_pricing,
    list_customers_for_principal,
    list_engagements_for_principal,
    search_capabilities_for_principal,
    search_knowledge_hub,
)
from src.knowledge.db_adapter import DualDatabaseAdapter

logger = logging.getLogger("iso_agent.telegram_enterprise")

ENTERPRISE_SLASH_COMMANDS: frozenset[str] = frozenset(
    {"/nangluc", "/cap", "/sosanhgia", "/gia", "/tailieu", "/hub", "/khachhang", "/crm_folder"}
)
_ACTIVITY_GROUPS: frozenset[str] = frozenset({"TESTING", "CERTIFICATION", "TRAINING", "CONSULTING"})


def _get_db(db: DualDatabaseAdapter | None) -> DualDatabaseAdapter:
    return db if db is not None else DualDatabaseAdapter()


def _safe_http_url(raw: Any) -> str:
    url = str(raw or "").strip()
    if url.startswith(("https://", "http://")) and '"' not in url and "<" not in url and ">" not in url:
        return url
    return ""


def _fmt_vnd(amount: Any) -> str:
    try:
        return f"{int(round(float(amount or 0))):,}".replace(",", ".") + " đ"
    except (TypeError, ValueError):
        return "0 đ"


def _handle_nangluc_cmd(
    principal: AuthPrincipal,
    session_id: str,
    arg_text: str,
    db: DualDatabaseAdapter,
) -> dict[str, Any]:
    if not arg_text:
        reply = frame_box(
            "TRA CỨU NĂNG LỰC ĐA TỔ CHỨC",
            [
                "Cú pháp: <code>/nangluc &lt;từ khóa / tiêu chuẩn / QCVN&gt;</code>",
                "Ví dụ: <code>/nangluc thép TCVN 1651</code> hoặc <code>/cap ISSQ</code>",
            ],
        )
        return {"allowed": True, "ok": True, "session_id": session_id, "reply": reply}

    hits = search_capabilities_for_principal(db, principal, arg_text, limit=8)
    if not hits:
        reply = frame_box(
            "KẾT QUẢ TRA CỨU NĂNG LỰC",
            [f"Chưa tìm thấy năng lực phù hợp với <code>{escape_tg_html(arg_text[:60])}</code>."],
        )
        return {"allowed": True, "ok": True, "session_id": session_id, "reply": reply, "items": []}

    lines: list[str] = []
    for idx, h in enumerate(hits, start=1):
        url = _safe_http_url(h.get("attachment_pdf_url") or h.get("drive_web_link"))
        link_html = f' · <a href="{escape_tg_html(url)}">Xem PDF/Drive</a>' if url else ""
        exp = escape_tg_html(h.get("expiry_date") or "Không rõ")
        lines.append(
            f"{idx}. <b>[{escape_tg_html(h.get('org_code'))}]</b> "
            f"{escape_tg_html(h.get('capability_name_vi')[:80])}\n"
            f"   GCN: <code>{escape_tg_html(h.get('cert_number'))}</code> · "
            f"TC: {escape_tg_html(h.get('standard_code') or '-')} · HSD: {exp}{link_html}"
        )
    reply = frame_box(f"NĂNG LỰC ĐA TỔ CHỨC ({len(hits)})", lines)
    return {"allowed": True, "ok": True, "session_id": session_id, "reply": reply, "items": hits}


def _parse_pricing_args(arg_text: str) -> tuple[str, str]:
    tokens = [t.strip() for t in arg_text.split() if t.strip()]
    if tokens and tokens[0].upper() in _ACTIVITY_GROUPS:
        return tokens[0].upper(), " ".join(tokens[1:])
    return "", arg_text


def _handle_sosanhgia_cmd(
    principal: AuthPrincipal,
    session_id: str,
    arg_text: str,
    db: DualDatabaseAdapter,
) -> dict[str, Any]:
    act_group, query = _parse_pricing_args(arg_text)
    try:
        res = list_and_compare_pricing(
            db, principal, activity_group=act_group, query=query, limit=12, allow_network_fx=False
        )
    except PermissionError as exc:
        return {"allowed": True, "ok": False, "session_id": session_id, "reply": f"⛔ {escape_tg_html(exc)}"}

    fx = res["fx_rate"]
    items = res["items"]
    if not items:
        reply = frame_box(
            "SO SÁNH GIÁ ĐA TỔ CHỨC",
            [
                f"Chưa có dữ liệu giá phù hợp (tỷ giá VCB: <b>{_fmt_vnd(fx['sell'])}/USD</b>).",
                "Gợi ý: <code>/sosanhgia CERTIFICATION ISO9001</code>",
            ],
        )
        return {"allowed": True, "ok": True, "session_id": session_id, "reply": reply, "items": []}

    lines = [f"💱 Tỷ giá VCB: <b>{_fmt_vnd(fx['sell'])}/USD</b> ({escape_tg_html(fx['source'])})"]
    for idx, it in enumerate(items[:10], start=1):
        cost_part = f" · Giá vốn: {_fmt_vnd(it['cost_price'])}" if "cost_price" in it else ""
        lines.append(
            f"{idx}. <b>[{escape_tg_html(it['org_code'])}]</b> {escape_tg_html(it['service_name_vi'][:65])}\n"
            f"   Giá bán: <b>{_fmt_vnd(it['sell_price'])}</b>{cost_part} · "
            f"CK tối đa: {it['max_discount_pct']:.1f}%"
        )
    reply = frame_box(f"SO SÁNH GIÁ ĐA TỔ CHỨC ({len(items)})", lines)
    return {"allowed": True, "ok": True, "session_id": session_id, "reply": reply, "items": items}


def _handle_tailieu_cmd(
    principal: AuthPrincipal,
    session_id: str,
    arg_text: str,
    db: DualDatabaseAdapter,
) -> dict[str, Any]:
    if not arg_text:
        reply = frame_box(
            "AI KNOWLEDGE HUB",
            [
                "Cú pháp: <code>/tailieu &lt;từ khóa tiêu chuẩn / pháp lý / năng lực&gt;</code>",
                "Ví dụ: <code>/tailieu ISO 9001</code> hoặc <code>/hub Nghị định 08</code>",
            ],
        )
        return {"allowed": True, "ok": True, "session_id": session_id, "reply": reply}

    hits = search_knowledge_hub(db, principal, arg_text, limit=8)
    if not hits:
        reply = frame_box(
            "AI KNOWLEDGE HUB",
            [f"Không tìm thấy tài liệu phù hợp với <code>{escape_tg_html(arg_text[:60])}</code>."],
        )
        return {"allowed": True, "ok": True, "session_id": session_id, "reply": reply, "items": []}

    lines: list[str] = []
    for idx, h in enumerate(hits, start=1):
        url = _safe_http_url(h.get("drive_web_link"))
        link_html = f' · <a href="{escape_tg_html(url)}">Mở Drive</a>' if url else ""
        summary = escape_tg_html(str(h.get("summary_vi") or "")[:140])
        lines.append(
            f"{idx}. <b>{escape_tg_html(h.get('title')[:75])}</b> "
            f"<code>{escape_tg_html(h.get('validity_status'))}</code>\n"
            f"   {summary}{link_html}"
        )
    reply = frame_box(f"AI KNOWLEDGE HUB ({len(hits)})", lines)
    return {"allowed": True, "ok": True, "session_id": session_id, "reply": reply, "items": hits}


def _handle_khachhang_cmd(
    principal: AuthPrincipal,
    session_id: str,
    db: DualDatabaseAdapter,
) -> dict[str, Any]:
    customers = list_customers_for_principal(db, principal, limit=50)
    engs = list_engagements_for_principal(db, principal, limit=10)
    if not engs and not customers:
        reply = frame_box("HỒ SƠ CRM", ["Chưa có khách hàng hoặc nghiệp vụ CRM nào trong phạm vi quyền của bạn."])
        return {"allowed": True, "ok": True, "session_id": session_id, "reply": reply, "items": []}

    lines = [f"Tổng quan: <b>{len(customers)}</b> khách hàng · <b>{len(engs)}</b> nghiệp vụ gần nhất"]
    for idx, e in enumerate(engs, start=1):
        lines.append(
            f"{idx}. <b>{escape_tg_html(e['engagement_code'])}</b> — "
            f"{escape_tg_html(e['service_type'])} ({escape_tg_html(e['activity_group'])})\n"
            f"   Thư mục: <code>{escape_tg_html(e['folder_name'])}</code> · "
            f"{escape_tg_html(e['hitl_stage'])} · {escape_tg_html(e['sync_status'])}"
        )
    reply = frame_box("CRM KHÁCH HÀNG & THƯ MỤC", lines)
    return {"allowed": True, "ok": True, "session_id": session_id, "reply": reply, "items": engs}


def handle_enterprise_slash_command(
    principal: AuthPrincipal | None,
    session_id: str,
    cmd: str,
    arg_text: str,
    *,
    secret: str = "",
    db: DualDatabaseAdapter | None = None,
) -> dict[str, Any]:
    """Định tuyến các lệnh slash Enterprise ISO CRM trên Telegram (fail-closed + SK-18)."""
    del secret  # reserved for future signed deep-link buttons
    if principal is None:
        return {"allowed": False, "ok": False, "session_id": session_id, "reply": ""}

    clean_cmd = str(cmd or "").strip().lower()
    clean_arg = str(arg_text or "").strip()
    if clean_arg:
        safe_ok, safe_arg, reason = check_telegram_prompt_injection(clean_arg, for_rag_import=False)
        if not safe_ok:
            return {
                "allowed": True,
                "ok": False,
                "session_id": session_id,
                "reply": f"⛔ Từ chối truy vấn không an toàn (SK-18): {escape_tg_html(reason)}",
            }
        clean_arg = safe_arg

    eff_db = _get_db(db)
    try:
        if clean_cmd in ("/nangluc", "/cap"):
            return _handle_nangluc_cmd(principal, session_id, clean_arg, eff_db)
        if clean_cmd in ("/sosanhgia", "/gia"):
            return _handle_sosanhgia_cmd(principal, session_id, clean_arg, eff_db)
        if clean_cmd in ("/tailieu", "/hub"):
            return _handle_tailieu_cmd(principal, session_id, clean_arg, eff_db)
        if clean_cmd in ("/khachhang", "/crm_folder"):
            return _handle_khachhang_cmd(principal, session_id, eff_db)
    except Exception as exc:
        logger.warning("Lỗi lệnh Enterprise %s: %s", clean_cmd, exc)
        return {
            "allowed": True,
            "ok": False,
            "session_id": session_id,
            "reply": "⚠️ Không thể truy vấn dữ liệu Enterprise CRM lúc này (hãy kiểm tra migration 003).",
        }
    return {"allowed": True, "ok": False, "session_id": session_id, "reply": "Lệnh Enterprise không hợp lệ."}
