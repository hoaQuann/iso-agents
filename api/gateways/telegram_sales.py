"""Telegram Sales Interactive Commands & HMAC Callback Router (RBAC-enforced).

Commands:
- `/sales` (or `/tuvan`): Menu tư vấn & bán hàng ISO.
- `/hs <mô tả sản phẩm>`: Quét mã HS FTS5 + VSIC + IAF EA + ISO 22003.
- `/quote <mô tả>`: Báo giá nhanh khung ISO/VietGAP/IMS (tuân thủ trần chiết khấu RBAC).
- `/crm`: Danh sách phiên CRM (Member chỉ thấy hồ sơ của mình; Admin thấy tất cả + nút duyệt chiết khấu).

HMAC callback `kind="q"` with compact actions (`<= 6` chars): `menu`, `crm`, `det`, `hand`, `apv`, `rej`.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any

from api.gateways.telegram_ui import _clean_rows, _signed_btn, escape_tg_html, frame_box
from src.core.llm_router import get_gemini_router
from src.core.user_auth import AuthPrincipal, assert_owner_access, assert_permission
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.delivery_handoff import handoff_sales_session_to_delivery
from src.sales.llm_bridge import SalesLLMBridge
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.schemas import CustomerIntakeInput, SessionPricingConfig

logger = logging.getLogger("iso_agent.telegram_sales")


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


def _get_sales_orch(db: DualDatabaseAdapter | None = None) -> SalesAdvisorOrchestrator:
    router = get_gemini_router()
    return SalesAdvisorOrchestrator(
        db=db or DualDatabaseAdapter(),
        router=router,
        llm_bridge=SalesLLMBridge(router=router),
        allow_network_fx=False,
    )


def _deny_sales(session_id: str, reason: str) -> dict[str, Any]:
    msg = frame_box("TỪ CHỐI TRUY CẬP SALES", [escape_tg_html(reason)])
    return {
        "allowed": True,
        "ok": False,
        "session_id": session_id,
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
    }


def render_sales_menu(
    principal: AuthPrincipal,
    session_id: str,
    secret: str,
) -> dict[str, Any]:
    if not principal.is_admin and not principal.permissions.can_use_sales:
        return _deny_sales(session_id, "Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Sales.")
    lines = [
        f"• Quyền chiết khấu tối đa: <b>{principal.permissions.max_discount_pct:.0f}%</b>"
        if not principal.is_admin
        else "• Vai trò: <b>Admin (Toàn quyền CRM &amp; duyệt chiết khấu)</b>",
        "• <code>/hs &lt;mô tả sản phẩm&gt;</code> — Quét mã HS / VSIC / IAF EA",
        "• <code>/quote &lt;tên công ty | mô tả | số NV | %CK&gt;</code> — Tạo báo giá nhanh",
        "• <code>/crm</code> — Xem danh sách hồ sơ Sales &amp; trạng thái M1–M10",
    ]
    msg = frame_box("TƯ VẤN & BÁN HÀNG ISO (SALES MULTI-AGENT)", lines)
    btns = _clean_rows(
        [
            [_signed_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret)],
            [_signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)],
        ]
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


def handle_hs_command(
    principal: AuthPrincipal,
    session_id: str,
    arg_text: str,
    secret: str,
    *,
    db: DualDatabaseAdapter | None = None,
) -> dict[str, Any]:
    if not principal.is_admin and not principal.permissions.can_use_sales:
        return _deny_sales(session_id, "Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Sales.")
    query = _nfc(arg_text)
    if len(query) < 2:
        msg = frame_box("QUÉT MÃ HS / VSIC / IAF", ["Cú pháp: <code>/hs nước yến sào đóng lọ</code>"])
        return {"allowed": True, "ok": True, "session_id": session_id, "reply": msg, "message": msg, "parse_mode": "HTML"}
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
    lines.append(f"• <i>{escape_tg_html(scan.confidence_note_vi)}</i>")
    msg = frame_box("KẾT QUẢ QUÉT MÃ SẢN PHẨM & NGÀNH", lines)
    btns = _clean_rows(
        [[_signed_btn("📂 Mở CRM Sales", "q", "all", "crm", secret=secret), _signed_btn("🏠 Menu", "m", "home", "go", secret=secret)]]
    )
    return {"allowed": True, "ok": True, "session_id": session_id, "reply": msg, "message": msg, "parse_mode": "HTML", "buttons": btns}


def _parse_quick_quote_args(arg_text: str) -> tuple[str, str, int, float]:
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
    return company, scope, emp, disc


def handle_quote_command(
    principal: AuthPrincipal,
    session_id: str,
    arg_text: str,
    secret: str,
    *,
    db: DualDatabaseAdapter | None = None,
) -> dict[str, Any]:
    if not principal.is_admin and not principal.permissions.can_use_sales:
        return _deny_sales(session_id, "Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Sales.")
    clean = _nfc(arg_text)
    if len(clean) < 3:
        msg = frame_box(
            "BÁO GIÁ NHANH ISO",
            ["Cú pháp: <code>/quote Công ty ABC | Gia công cơ khí | 45 NV | 5%</code>"],
        )
        return {"allowed": True, "ok": True, "session_id": session_id, "reply": msg, "message": msg, "parse_mode": "HTML"}
    company, scope, emp, disc = _parse_quick_quote_args(clean)
    ha_match = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:ha|hecta|héc[- ]?ta)\b", clean, flags=re.IGNORECASE)
    farming_ha = float(ha_match.group(1).replace(",", ".")) if ha_match else None
    intake = CustomerIntakeInput(
        company_name=company,
        business_scope=scope,
        estimated_total_employees=emp,
        department_count=max(2, min(12, emp // 10 + 2)),
        farming_area_ha=farming_ha,
        requested_standards=["ISO 9001:2015"] if farming_ha is None else [],
        include_iaf_mark=True,
    )
    orch = _get_sales_orch(db)
    res = orch.create_and_analyze_session(
        principal,
        intake,
        pricing_cfg=SessionPricingConfig(discount_pct=disc, currency_mode="BOTH", include_iaf_mark=True),
        auto_build_demo=True,
    )
    t1 = res.quotation.option_1_totals if res.quotation else None
    t2 = res.quotation.option_2_totals if res.quotation else None
    scale_metric = f"{farming_ha:g} ha" if farming_ha is not None else f"{emp} NV"
    lines = [
        f"• Phiên: <code>{escape_tg_html(res.session_id)}</code> ({escape_tg_html(res.lifecycle_status)})",
        f"• Doanh nghiệp: <b>{escape_tg_html(res.customer_profile.company_name)}</b>",
        f"• Hạng quy mô: <b>{escape_tg_html(res.analysis.scale.scale_label_vi)}</b> ({scale_metric})",
    ]
    if t1 is not None:
        lines.append(f"• PA1 Chuyên sâu (gồm VAT): <b>{t1.grand_total_vnd:,.0f} VND</b> (~<b>${t1.grand_total_usd:,.2f}</b>)")
    if t2 is not None:
        lines.append(f"• PA2 Cơ bản (gồm VAT): <b>{t2.grand_total_vnd:,.0f} VND</b> (~<b>${t2.grand_total_usd:,.2f}</b>)")
    if t1 is not None:
        lines.append(f"• Chiết khấu yêu cầu: <b>{t1.discount_pct:.1f}%</b>")
    if res.lifecycle_status == "PENDING_DISCOUNT_APPROVAL":
        lines.append("⚠️ <b>Vượt trần chiết khấu:</b> Đã gửi hàng chờ Admin phê duyệt.")
    msg = frame_box("BÁO GIÁ NHANH ĐÃ KHỞI TẠO", lines)
    btns = _clean_rows(
        [
            [_signed_btn("🔎 Xem chi tiết", "q", res.session_id, "det", secret=secret)],
            [_signed_btn("📂 Danh sách CRM", "q", "all", "crm", secret=secret)],
        ]
    )
    return {
        "allowed": True,
        "ok": True,
        "session_id": session_id,
        "sales_session_id": res.session_id,
        "lifecycle_status": res.lifecycle_status,
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": btns,
    }


def render_crm_view(
    principal: AuthPrincipal,
    session_id: str,
    secret: str,
    *,
    db: DualDatabaseAdapter | None = None,
) -> dict[str, Any]:
    if not principal.is_admin and not principal.permissions.can_use_sales:
        return _deny_sales(session_id, "Tài khoản của bạn chưa được cấp quyền truy cập CRM Sales.")
    orch = _get_sales_orch(db)
    sessions = orch.repo.list_sessions(principal, limit=8)
    lines: list[str] = []
    btn_rows: list[list[dict[str, str] | None]] = []
    if not sessions:
        lines.append("Chưa có phiên Sales nào thuộc quyền truy cập của bạn.")
    else:
        for s in sessions[:6]:
            owner_tag = f" • owner: <code>{escape_tg_html(s['owner_id'])}</code>" if principal.is_admin else ""
            lines.append(
                f"• <code>{escape_tg_html(s['session_id'])}</code> — <b>{escape_tg_html(s['company_name'])}</b> "
                f"[{escape_tg_html(s['lifecycle_status'])}] • {float(s['total_vnd'] or 0):,.0f} VND{owner_tag}"
            )
            btn_rows.append([_signed_btn(f"🔎 {s['session_id']}", "q", s["session_id"], "det", secret=secret)])

    if principal.is_admin:
        pending = orch.repo.list_discount_approvals(principal, status="pending", limit=3)
        if pending:
            lines.append("")
            lines.append(f"<b>⏳ Yêu cầu duyệt chiết khấu ({len(pending)}):</b>")
            for a in pending:
                lines.append(
                    f"• <code>{escape_tg_html(a['approval_id'])}</code> ({escape_tg_html(a['session_id'])}) "
                    f"CK <b>{a['requested_discount_pct']:.1f}%</b> / trần {a['allowed_limit_pct']:.1f}%"
                )
                btn_rows.append(
                    [
                        _signed_btn(f"✅ Duyệt {a['approval_id']}", "q", a["approval_id"], "apv", secret=secret),
                        _signed_btn(f"❌ Từ chối {a['approval_id']}", "q", a["approval_id"], "rej", secret=secret),
                    ]
                )
    btn_rows.append([_signed_btn("🏠 Menu chính", "m", "home", "go", secret=secret)])
    title = "CRM SALES (TẤT CẢ — ADMIN)" if principal.is_admin else "CRM SALES (CỦA BẠN)"
    msg = frame_box(title, lines)
    return {
        "allowed": True,
        "ok": True,
        "session_id": session_id,
        "sessions_count": len(sessions),
        "reply": msg,
        "message": msg,
        "parse_mode": "HTML",
        "buttons": _clean_rows(btn_rows),
    }


def _handle_detail_callback(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    entity_id: str,
    secret: str,
) -> dict[str, Any]:
    try:
        sess = orch.repo.get_session(principal, entity_id)
    except PermissionError:
        return {"ok": False, "error": "⛔ Bạn không có quyền xem phiên Sales của người dùng khác."}
    if sess is None:
        return {"ok": False, "error": f"Không tìm thấy phiên Sales `{entity_id}`."}
    assert_owner_access(principal, sess["owner_id"])
    lines = [
        f"• Phiên: <code>{escape_tg_html(sess['session_id'])}</code>",
        f"• Doanh nghiệp: <b>{escape_tg_html(sess['company_name'])}</b>",
        f"• Trạng thái: <b>{escape_tg_html(sess['lifecycle_status'])}</b>",
        f"• Tổng PA1: <b>{float(sess['total_vnd'] or 0):,.0f} VND</b> (CK {float(sess['discount_pct'] or 0):.1f}%)",
    ]
    if sess.get("linked_delivery_task_id"):
        lines.append(f"• Đã bàn giao HITL #1: <code>{escape_tg_html(sess['linked_delivery_task_id'])}</code>")
    row_btns: list[list[dict[str, str] | None]] = []
    if sess["lifecycle_status"] in ("AGREED_FINAL", "CONTRACTED") and (
        principal.is_admin or principal.permissions.can_handoff_to_delivery
    ):
        row_btns.append([_signed_btn("🚀 Chuyển giao HITL #1", "q", entity_id, "hand", secret=secret)])
    row_btns.append([_signed_btn("⬅️ Quay lại CRM", "q", "all", "crm", secret=secret)])
    msg = frame_box("CHI TIẾT PHIÊN SALES", lines)
    return {"ok": True, "kind": "sales", "entity_id": entity_id, "message": msg, "reply": msg, "parse_mode": "HTML", "buttons": _clean_rows(row_btns)}


def _handle_discount_callback(
    orch: SalesAdvisorOrchestrator,
    principal: AuthPrincipal,
    approval_id: str,
    decision: str,
    secret: str,
) -> dict[str, Any]:
    if not principal.is_admin:
        return {"ok": False, "error": "⛔ Chỉ Quản trị viên (Admin) mới được duyệt chiết khấu vượt trần."}
    res = orch.repo.review_discount_approval(principal, approval_id, decision=decision, review_note="Duyệt qua Telegram")
    if res is None:
        return {"ok": False, "error": f"Không tìm thấy yêu cầu `{approval_id}`."}
    if decision == "approved":
        sess = orch.repo.get_session(principal, res["session_id"])
        if sess is not None:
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
    msg = frame_box(f"{verb} CHIẾT KHẤU", [f"• Mã yêu cầu: <code>{escape_tg_html(approval_id)}</code>", f"• Phiên Sales: <code>{escape_tg_html(res['session_id'])}</code>"])
    return {
        "ok": True,
        "kind": "sales_discount",
        "entity_id": approval_id,
        "decision": decision,
        "message": msg,
        "reply": msg,
        "parse_mode": "HTML",
        "buttons": _clean_rows([[_signed_btn("📂 Mở lại CRM", "q", "all", "crm", secret=secret)]]),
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
    if not principal.is_admin and not principal.permissions.can_use_sales:
        return {"ok": False, "error": "⛔ Tài khoản của bạn chưa được cấp quyền sử dụng phân hệ Sales."}
    orch = _get_sales_orch(db)
    if action == "menu":
        return render_sales_menu(principal, session_id, secret)
    if action == "crm":
        return render_crm_view(principal, session_id, secret, db=orch.db)
    if action == "det":
        return _handle_detail_callback(orch, principal, entity_id, secret)
    if action == "apv":
        return _handle_discount_callback(orch, principal, entity_id, "approved", secret)
    if action == "rej":
        return _handle_discount_callback(orch, principal, entity_id, "rejected", secret)
    if action == "hand":
        try:
            assert_permission(principal, "can_handoff_to_delivery")
            res = handoff_sales_session_to_delivery(principal, entity_id, sales_repo=orch.repo)
        except PermissionError as exc:
            return {"ok": False, "error": str(exc)}
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        msg = frame_box("ĐÃ CHUYỂN GIAO SANG HITL #1", [escape_tg_html(res.message_vi), f"• Mã dự án Delivery: <code>{escape_tg_html(res.delivery_task_id)}</code>"])
        return {"ok": True, "kind": "sales_handoff", "entity_id": entity_id, "delivery_task_id": res.delivery_task_id, "message": msg, "reply": msg, "parse_mode": "HTML"}
    return {"ok": False, "error": f"Hành động Sales callback không hợp lệ: {action}"}
