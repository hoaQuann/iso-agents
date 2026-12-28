"""Pillar 3: Multi-Organization Service Pricing Catalog & FX-Aware Quotes."""

from __future__ import annotations

from datetime import datetime, timezone
import logging
import math
from typing import Any, Sequence
import unicodedata
from uuid import uuid4

from src.core.enterprise_rbac import (
    assert_can_write_pricing_catalog,
    can_view_commercial_pricing,
    project_pricing_row_for_principal,
    project_quote_for_principal,
    validate_quote_discount_cap,
)
from src.core.user_auth import AuthPrincipal
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.exchange_rate import get_vietcombank_usd_rate

logger = logging.getLogger("iso_agent.enterprise_pricing")

VALID_ACTIVITY_GROUPS: frozenset[str] = frozenset({"TESTING", "CERTIFICATION", "TRAINING", "CONSULTING"})
_VALID_DISPLAY_CURRENCIES: frozenset[str] = frozenset({"VND", "USD", "BOTH"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _nfc(raw: Any) -> str:
    return unicodedata.normalize("NFC", str(raw or "").strip())


def _finite_non_neg(raw: Any, field_name: str) -> float:
    val = float(raw or 0.0)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"{field_name} phải là số hữu hạn >= 0.")
    return val


def _finite_pct(raw: Any, field_name: str) -> float:
    val = float(raw or 0.0)
    if not math.isfinite(val) or val < 0.0 or val > 100.0:
        raise ValueError(f"{field_name} phải nằm trong khoảng [0, 100].")
    return val


def _resolve_org_id(db: DualDatabaseAdapter, org_code_or_id: str) -> str:
    clean = _nfc(org_code_or_id).upper()
    row = db.fetchone(
        "SELECT org_id FROM provider_organizations WHERE UPPER(org_id) = ? OR UPPER(org_code) = ? LIMIT 1",
        (clean, clean),
    )
    if row is None:
        raise ValueError(f"Không tìm thấy tổ chức cung cấp dịch vụ: {org_code_or_id!r}")
    return str(row[0])


def upsert_pricing_item(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    org_code_or_id: str,
    activity_group: str,
    service_code: str,
    service_name_vi: str,
    scale_tier: str = "ALL",
    unit_label: str = "Gói",
    base_currency: str = "VND",
    cost_price: float = 0.0,
    sell_price: float = 0.0,
    annual_surveillance_cost: float = 0.0,
    annual_surveillance_sell: float = 0.0,
    iaf_fee_vnd: float = 0.0,
    vat_rate_percent: float = 5.0,
    max_discount_pct: float = 10.0,
    lead_time_days: int = 0,
    effective_from: str = "",
    effective_to: str = "",
    is_active: bool = True,
    notes_vi: str = "",
) -> dict[str, Any]:
    """Thêm/cập nhật bảng giá dịch vụ đa tổ chức (chỉ Admin)."""
    assert_can_write_pricing_catalog(principal)
    assert principal is not None

    org_id = _resolve_org_id(db, org_code_or_id)
    act = _nfc(activity_group).upper()
    if act not in VALID_ACTIVITY_GROUPS:
        raise ValueError(f"activity_group không hợp lệ: {activity_group!r}")
    svc_code = _nfc(service_code).upper()
    svc_name = _nfc(service_name_vi)
    tier = _nfc(scale_tier).upper() or "ALL"
    if not svc_code or not svc_name:
        raise ValueError("service_code và service_name_vi không được để trống.")

    c_price = _finite_non_neg(cost_price, "cost_price")
    s_price = _finite_non_neg(sell_price, "sell_price")
    surv_c = _finite_non_neg(annual_surveillance_cost, "annual_surveillance_cost")
    surv_s = _finite_non_neg(annual_surveillance_sell, "annual_surveillance_sell")
    iaf_fee = _finite_non_neg(iaf_fee_vnd, "iaf_fee_vnd")
    vat = _finite_pct(vat_rate_percent, "vat_rate_percent")
    max_disc = _finite_pct(max_discount_pct, "max_discount_pct")
    lt_days = max(0, int(lead_time_days or 0))
    now = _now_iso()

    existing = db.fetchone(
        """
        SELECT catalog_item_id FROM service_pricing_catalog
        WHERE org_id = ? AND activity_group = ? AND service_code = ? AND scale_tier = ?
        """,
        (org_id, act, svc_code, tier),
    )
    item_id = str(existing[0]) if existing is not None else f"PRC-{uuid4().hex[:10].upper()}"
    db.execute(
        """
        INSERT INTO service_pricing_catalog (
            catalog_item_id, org_id, activity_group, service_code, service_name_vi,
            scale_tier, unit_label, base_currency, cost_price, sell_price,
            annual_surveillance_cost, annual_surveillance_sell, iaf_fee_vnd,
            vat_rate_percent, max_discount_pct, lead_time_days, effective_from,
            effective_to, is_active, notes_vi, updated_by, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(org_id, activity_group, service_code, scale_tier) DO UPDATE SET
            service_name_vi = excluded.service_name_vi,
            unit_label = excluded.unit_label,
            base_currency = excluded.base_currency,
            cost_price = excluded.cost_price,
            sell_price = excluded.sell_price,
            annual_surveillance_cost = excluded.annual_surveillance_cost,
            annual_surveillance_sell = excluded.annual_surveillance_sell,
            iaf_fee_vnd = excluded.iaf_fee_vnd,
            vat_rate_percent = excluded.vat_rate_percent,
            max_discount_pct = excluded.max_discount_pct,
            lead_time_days = excluded.lead_time_days,
            effective_from = excluded.effective_from,
            effective_to = excluded.effective_to,
            is_active = excluded.is_active,
            notes_vi = excluded.notes_vi,
            updated_by = excluded.updated_by,
            updated_at = excluded.updated_at
        """,
        (
            item_id, org_id, act, svc_code, svc_name, tier, _nfc(unit_label) or "Gói",
            _nfc(base_currency).upper() or "VND", c_price, s_price, surv_c, surv_s, iaf_fee,
            vat, max_disc, lt_days, _nfc(effective_from), _nfc(effective_to),
            1 if is_active else 0, _nfc(notes_vi), principal.canonical_owner_id, now, now,
        ),
    )
    return {"catalog_item_id": item_id, "org_id": org_id, "activity_group": act, "service_code": svc_code, "scale_tier": tier}


def _row_to_pricing_dict(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "catalog_item_id": str(row[0]),
        "org_id": str(row[1]),
        "org_code": str(row[2]),
        "org_name": str(row[3]),
        "is_priority": bool(row[4]),
        "activity_group": str(row[5]),
        "service_code": str(row[6]),
        "service_name_vi": str(row[7]),
        "scale_tier": str(row[8]),
        "unit_label": str(row[9]),
        "base_currency": str(row[10]),
        "cost_price": float(row[11] or 0.0),
        "sell_price": float(row[12] or 0.0),
        "annual_surveillance_cost": float(row[13] or 0.0),
        "annual_surveillance_sell": float(row[14] or 0.0),
        "iaf_fee_vnd": float(row[15] or 0.0),
        "vat_rate_percent": float(row[16] or 0.0),
        "max_discount_pct": float(row[17] or 0.0),
        "lead_time_days": int(row[18] or 0),
        "effective_from": str(row[19] or ""),
        "effective_to": str(row[20] or ""),
        "notes_vi": str(row[21] or ""),
    }


def list_and_compare_pricing(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    activity_group: str = "",
    service_code: str = "",
    org_codes: Sequence[str] | None = None,
    scale_tier: str = "",
    query: str = "",
    limit: int = 100,
    allow_network_fx: bool = False,
) -> dict[str, Any]:
    """Tra cứu và so sánh giá đa tổ chức (ẩn tuyệt đối mọi trường `*_cost*` với non-Admin)."""
    if principal is None:
        raise PermissionError("Từ chối truy cập bảng giá: thiếu thông tin xác thực.")
    if not can_view_commercial_pricing(principal, db):
        raise PermissionError("Tài khoản không có quyền xem thông tin giá thương mại.")

    filters = ["spc.is_active = 1", "po.is_active = 1"]
    params: list[Any] = []
    if activity_group:
        act = _nfc(activity_group).upper()
        if act not in VALID_ACTIVITY_GROUPS:
            raise ValueError(f"activity_group không hợp lệ: {activity_group!r}")
        filters.append("spc.activity_group = ?")
        params.append(act)
    if service_code:
        filters.append("UPPER(spc.service_code) = ?")
        params.append(_nfc(service_code).upper())
    if scale_tier:
        filters.append("UPPER(spc.scale_tier) = ?")
        params.append(_nfc(scale_tier).upper())
    clean_orgs = [_nfc(o).upper() for o in (org_codes or []) if _nfc(o)]
    if clean_orgs:
        ph = ", ".join("?" for _ in clean_orgs)
        filters.append(f"UPPER(po.org_code) IN ({ph})")
        params.extend(clean_orgs)
    if query:
        pat = f"%{_nfc(query)}%"
        filters.append("(spc.service_code LIKE ? OR spc.service_name_vi LIKE ? OR po.org_name LIKE ?)")
        params.extend([pat, pat, pat])

    safe_limit = max(1, min(300, int(limit or 100)))
    sql = f"""
        SELECT spc.catalog_item_id, spc.org_id, po.org_code, po.org_name, po.is_priority,
               spc.activity_group, spc.service_code, spc.service_name_vi, spc.scale_tier,
               spc.unit_label, spc.base_currency, spc.cost_price, spc.sell_price,
               spc.annual_surveillance_cost, spc.annual_surveillance_sell, spc.iaf_fee_vnd,
               spc.vat_rate_percent, spc.max_discount_pct, spc.lead_time_days,
               spc.effective_from, spc.effective_to, spc.notes_vi
        FROM service_pricing_catalog spc
        JOIN provider_organizations po ON po.org_id = spc.org_id
        WHERE {' AND '.join(filters)}
        ORDER BY spc.activity_group ASC, spc.service_code ASC, po.is_priority DESC, po.priority_rank ASC, spc.sell_price ASC
        LIMIT ?
    """
    rows = db.fetchall(sql, tuple(params + [safe_limit]))
    fx = get_vietcombank_usd_rate(allow_network=allow_network_fx)
    projected: list[dict[str, Any]] = []
    comparisons: dict[str, list[dict[str, Any]]] = {}

    for row in rows:
        raw = _row_to_pricing_dict(row)
        raw["sell_price_usd"] = round(raw["sell_price"] / fx.sell, 2) if fx.sell > 0 else 0.0
        item = project_pricing_row_for_principal(raw, principal, db, resource_id=raw["catalog_item_id"])
        projected.append(item)
        key = f"{raw['activity_group']}:{raw['service_code']}:{raw['scale_tier']}"
        comparisons.setdefault(key, []).append(item)

    return {
        "fx_rate": {"currency_code": fx.currency_code, "sell": fx.sell, "source": fx.source, "updated_at": fx.vcb_updated_at},
        "count": len(projected),
        "items": projected,
        "comparisons": comparisons,
    }


def _resolve_quote_line_item(
    db: DualDatabaseAdapter,
    raw_item: dict[str, Any],
    fx_sell: float,
    requested_discount_pct: float,
) -> dict[str, Any]:
    cat_id = _nfc(raw_item.get("catalog_item_id"))
    qty = float(raw_item.get("quantity", 1.0) or 1.0)
    if not math.isfinite(qty) or qty <= 0.0:
        raise ValueError("quantity phải > 0.")

    if cat_id:
        cat_row = db.fetchone(
            """
            SELECT catalog_item_id, org_id, activity_group, service_code, service_name_vi,
                   unit_label, base_currency, cost_price, sell_price, max_discount_pct
            FROM service_pricing_catalog WHERE catalog_item_id = ? AND is_active = 1
            """,
            (cat_id,),
        )
        if cat_row is None:
            raise ValueError(f"Không tìm thấy catalog_item_id: {cat_id!r}")
        org_id, act, svc_code, svc_name = str(cat_row[1]), str(cat_row[2]), str(cat_row[3]), str(cat_row[4])
        unit_lbl, orig_curr = str(cat_row[5]), str(cat_row[6]).upper()
        unit_cost, unit_sell, item_max_disc = float(cat_row[7]), float(cat_row[8]), float(cat_row[9])
    else:
        org_id = _resolve_org_id(db, str(raw_item.get("org_code") or raw_item.get("org_id") or ""))
        act = _nfc(raw_item.get("activity_group")).upper()
        if act not in VALID_ACTIVITY_GROUPS:
            raise ValueError(f"activity_group không hợp lệ: {act!r}")
        svc_code = _nfc(raw_item.get("service_code")).upper() or "CUSTOM"
        svc_name = _nfc(raw_item.get("service_name_vi")) or svc_code
        unit_lbl = _nfc(raw_item.get("unit_label")) or "Gói"
        orig_curr = _nfc(raw_item.get("base_currency")).upper() or "VND"
        unit_cost = _finite_non_neg(raw_item.get("unit_cost_vnd"), "unit_cost_vnd")
        unit_sell = _finite_non_neg(raw_item.get("unit_sell_vnd"), "unit_sell_vnd")
        item_max_disc = _finite_pct(raw_item.get("max_discount_pct", 10.0), "max_discount_pct")

    if orig_curr == "USD":
        unit_cost *= fx_sell
        unit_sell *= fx_sell

    disc = _finite_pct(raw_item.get("discount_pct", requested_discount_pct), "discount_pct")
    line_cost = round(unit_cost * qty, 2)
    line_sell = round(unit_sell * qty * (1.0 - disc / 100.0), 2)
    return {
        "catalog_item_id": cat_id or None, "org_id": org_id, "activity_group": act,
        "service_code": svc_code, "service_name_vi": svc_name, "quantity": qty,
        "unit_label": unit_lbl, "original_currency": orig_curr, "vcb_sell_rate_applied": fx_sell,
        "unit_cost_vnd": round(unit_cost, 2), "unit_sell_vnd": round(unit_sell, 2),
        "discount_pct": disc, "max_discount_pct": item_max_disc,
        "line_cost_vnd": line_cost, "line_sell_vnd": line_sell,
        "line_sell_usd": round(line_sell / fx_sell, 2) if fx_sell > 0 else 0.0,
        "is_selected": 1 if raw_item.get("is_selected") else 0,
        "notes_vi": _nfc(raw_item.get("notes_vi")),
    }


def create_multi_org_quote(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    title_vi: str,
    items: Sequence[dict[str, Any]],
    customer_id: str = "",
    engagement_id: str = "",
    sales_session_id: str = "",
    display_currency: str = "VND",
    requested_discount_pct: float = 0.0,
    vat_rate_percent: float = 5.0,
    allow_network_fx: bool = False,
    allow_pending_approval: bool = False,
) -> dict[str, Any]:
    """Tạo báo giá so sánh đa tổ chức giữ nguyên tỷ giá VCB và khóa trần `max_discount_pct`."""
    if principal is None:
        raise PermissionError("Từ chối tạo báo giá: thiếu thông tin xác thực.")
    if not items:
        raise ValueError("Báo giá phải có ít nhất 1 hạng mục.")
    disp = _nfc(display_currency).upper() or "VND"
    if disp not in _VALID_DISPLAY_CURRENCIES:
        raise ValueError(f"display_currency không hợp lệ: {display_currency!r}")

    req_disc = _finite_pct(requested_discount_pct, "requested_discount_pct")
    vat = _finite_pct(vat_rate_percent, "vat_rate_percent")
    fx = get_vietcombank_usd_rate(allow_network=allow_network_fx)
    resolved_items = [_resolve_quote_line_item(db, it, fx.sell, req_disc) for it in items]

    min_item_cap = min(it["max_discount_pct"] for it in resolved_items)
    max_req_disc = max([req_disc, *(it["discount_pct"] for it in resolved_items)])
    status = "DRAFT"
    effective_cap = min_item_cap
    try:
        effective_cap = validate_quote_discount_cap(
            principal, max_req_disc, item_max_discount_pct=min_item_cap, db=db
        )
    except PermissionError:
        if allow_pending_approval and can_view_commercial_pricing(principal, db):
            status = "PENDING_DISCOUNT_APPROVAL"
            effective_cap = min(min_item_cap, float(principal.permissions.max_discount_pct))
        else:
            raise

    total_cost = round(sum(it["line_cost_vnd"] for it in resolved_items), 2)
    total_before_vat = round(sum(it["line_sell_vnd"] for it in resolved_items), 2)
    total_after_vat = round(total_before_vat * (1.0 + vat / 100.0), 2)
    total_usd = round(total_after_vat / fx.sell, 2) if fx.sell > 0 else 0.0
    now = _now_iso()
    quote_id = f"MQT-{uuid4().hex[:10].upper()}"
    quote_code = f"BG-{uuid4().hex[:6].upper()}"

    db.execute(
        """
        INSERT INTO multi_org_quotes (
            quote_id, quote_code, owner_id, customer_id, engagement_id, sales_session_id,
            title_vi, display_currency, vcb_currency_code, vcb_buy_cash, vcb_buy_transfer,
            vcb_sell_rate, vcb_rate_source, vcb_updated_at, requested_discount_pct,
            max_allowed_discount_pct, total_cost_vnd, total_sell_before_vat_vnd,
            total_sell_after_vat_vnd, total_sell_usd, status, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            quote_id, quote_code, principal.canonical_owner_id,
            _nfc(customer_id) or None, _nfc(engagement_id) or None, _nfc(sales_session_id),
            _nfc(title_vi) or quote_code, disp, fx.currency_code, fx.buy_cash, fx.buy_transfer,
            fx.sell, fx.source, fx.vcb_updated_at, max_req_disc, effective_cap,
            total_cost, total_before_vat, total_after_vat, total_usd, status, now, now,
        ),
    )
    saved_items: list[dict[str, Any]] = []
    for it in resolved_items:
        item_id = f"MQI-{uuid4().hex[:10].upper()}"
        db.execute(
            """
            INSERT INTO multi_org_quote_items (
                quote_item_id, quote_id, org_id, catalog_item_id, activity_group,
                service_code, service_name_vi, quantity, unit_label, original_currency,
                vcb_sell_rate_applied, unit_cost_vnd, unit_sell_vnd, discount_pct,
                max_discount_pct, line_cost_vnd, line_sell_vnd, line_sell_usd,
                is_selected, notes_vi, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id, quote_id, it["org_id"], it["catalog_item_id"], it["activity_group"],
                it["service_code"], it["service_name_vi"], it["quantity"], it["unit_label"],
                it["original_currency"], it["vcb_sell_rate_applied"], it["unit_cost_vnd"],
                it["unit_sell_vnd"], it["discount_pct"], it["max_discount_pct"],
                it["line_cost_vnd"], it["line_sell_vnd"], it["line_sell_usd"],
                it["is_selected"], it["notes_vi"], now, now,
            ),
        )
        saved_items.append({"quote_item_id": item_id, "quote_id": quote_id, **it})

    quote_row = {
        "quote_id": quote_id, "quote_code": quote_code, "owner_id": principal.canonical_owner_id,
        "customer_id": _nfc(customer_id), "engagement_id": _nfc(engagement_id),
        "sales_session_id": _nfc(sales_session_id), "title_vi": _nfc(title_vi) or quote_code,
        "display_currency": disp, "vcb_sell_rate": fx.sell, "vcb_rate_source": fx.source,
        "vcb_updated_at": fx.vcb_updated_at, "requested_discount_pct": max_req_disc,
        "max_allowed_discount_pct": effective_cap, "total_cost_vnd": total_cost,
        "total_sell_before_vat_vnd": total_before_vat, "total_sell_after_vat_vnd": total_after_vat,
        "total_sell_usd": total_usd, "status": status, "created_at": now, "updated_at": now,
    }
    return project_quote_for_principal(quote_row, principal, db, items=saved_items)


def _fetch_quote_dict(db: DualDatabaseAdapter, quote_id: str) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    qrow = db.fetchone(
        """
        SELECT quote_id, quote_code, owner_id, COALESCE(customer_id, ''), COALESCE(engagement_id, ''),
               sales_session_id, title_vi, display_currency, vcb_sell_rate, vcb_rate_source,
               vcb_updated_at, requested_discount_pct, max_allowed_discount_pct, discount_approved_by,
               total_cost_vnd, total_sell_before_vat_vnd, total_sell_after_vat_vnd,
               total_sell_usd, status, created_at, updated_at
        FROM multi_org_quotes WHERE quote_id = ?
        """,
        (_nfc(quote_id),),
    )
    if qrow is None:
        return None
    quote = {
        "quote_id": str(qrow[0]), "quote_code": str(qrow[1]), "owner_id": str(qrow[2]),
        "customer_id": str(qrow[3]), "engagement_id": str(qrow[4]), "sales_session_id": str(qrow[5]),
        "title_vi": str(qrow[6]), "display_currency": str(qrow[7]), "vcb_sell_rate": float(qrow[8]),
        "vcb_rate_source": str(qrow[9]), "vcb_updated_at": str(qrow[10]),
        "requested_discount_pct": float(qrow[11]), "max_allowed_discount_pct": float(qrow[12]),
        "discount_approved_by": str(qrow[13]), "total_cost_vnd": float(qrow[14]),
        "total_sell_before_vat_vnd": float(qrow[15]), "total_sell_after_vat_vnd": float(qrow[16]),
        "total_sell_usd": float(qrow[17]), "status": str(qrow[18]),
        "created_at": str(qrow[19]), "updated_at": str(qrow[20]),
    }
    irows = db.fetchall(
        """
        SELECT quote_item_id, quote_id, org_id, COALESCE(catalog_item_id, ''), activity_group,
               service_code, service_name_vi, quantity, unit_label, original_currency,
               vcb_sell_rate_applied, unit_cost_vnd, unit_sell_vnd, discount_pct,
               max_discount_pct, line_cost_vnd, line_sell_vnd, line_sell_usd, is_selected, notes_vi
        FROM multi_org_quote_items WHERE quote_id = ? ORDER BY created_at ASC
        """,
        (quote["quote_id"],),
    )
    items = [
        {
            "quote_item_id": str(r[0]), "quote_id": str(r[1]), "org_id": str(r[2]),
            "catalog_item_id": str(r[3]), "activity_group": str(r[4]), "service_code": str(r[5]),
            "service_name_vi": str(r[6]), "quantity": float(r[7]), "unit_label": str(r[8]),
            "original_currency": str(r[9]), "vcb_sell_rate_applied": float(r[10]),
            "unit_cost_vnd": float(r[11]), "unit_sell_vnd": float(r[12]), "discount_pct": float(r[13]),
            "max_discount_pct": float(r[14]), "line_cost_vnd": float(r[15]),
            "line_sell_vnd": float(r[16]), "line_sell_usd": float(r[17]),
            "is_selected": bool(r[18]), "notes_vi": str(r[19]),
        }
        for r in irows
    ]
    return quote, items


def get_quote_for_principal(db: DualDatabaseAdapter, principal: AuthPrincipal | None, quote_id: str) -> dict[str, Any] | None:
    fetched = _fetch_quote_dict(db, quote_id)
    if fetched is None:
        return None
    quote, items = fetched
    return project_quote_for_principal(quote, principal, db, items=items)


def list_quotes_for_principal(db: DualDatabaseAdapter, principal: AuthPrincipal | None, *, limit: int = 50) -> list[dict[str, Any]]:
    if principal is None:
        return []
    safe_limit = max(1, min(200, int(limit or 50)))
    rows = db.fetchall("SELECT quote_id FROM multi_org_quotes ORDER BY updated_at DESC LIMIT ?", (safe_limit,))
    out: list[dict[str, Any]] = []
    for (qid,) in rows:
        try:
            proj = get_quote_for_principal(db, principal, str(qid))
            if proj is not None:
                out.append(proj)
        except PermissionError:
            continue
    return out
