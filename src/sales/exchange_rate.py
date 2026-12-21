"""Vietcombank live USD/VND exchange rate service with disk cache & offline fallback."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from typing import Any, Literal
import xml.etree.ElementTree as ET

import httpx
from pydantic import BaseModel

from src.core.settings import PROJECT_ROOT

logger = logging.getLogger("iso_agent.sales_fx")

VCB_PAGE_URL = "https://www.vietcombank.com.vn/vi-VN/KHCN/Cong-cu-Tien-ich/Ty-gia"
VCB_JSON_API_TEMPLATE = "https://www.vietcombank.com.vn/api/exchangerates?date={date_str}"
VCB_XML_API_URL = "https://portal.vietcombank.com.vn/UserControls/TVPortal.TyGia/pXML.aspx?b=10"

DEFAULT_FALLBACK_BUY = 25530.0
DEFAULT_FALLBACK_TRANSFER = 25560.0
DEFAULT_FALLBACK_SELL = 25940.0
DEFAULT_CACHE_PATH = PROJECT_ROOT / "data" / "vcb_rate_cache.json"


class ExchangeRateInfo(BaseModel):
    currency_code: str = "USD"
    buy_cash: float = DEFAULT_FALLBACK_BUY
    buy_transfer: float = DEFAULT_FALLBACK_TRANSFER
    sell: float = DEFAULT_FALLBACK_SELL
    vcb_updated_at: str = ""
    fetched_at: str = ""
    source: Literal["VIETCOMBANK_LIVE_JSON", "VIETCOMBANK_LIVE_XML", "DISK_CACHE", "FALLBACK_OFFLINE"] = "FALLBACK_OFFLINE"
    is_live: bool = False
    source_url: str = VCB_PAGE_URL
    note: str = ""


def _parse_float_any(raw: Any) -> float:
    if raw is None:
        return 0.0
    s = str(raw).strip().replace(" ", "")
    if not s or s == "-":
        return 0.0
    if "," in s and "." in s:
        s = s.replace(",", "") if s.rfind(".") > s.rfind(",") else s.replace(".", "").replace(",", ".")
    elif "," in s:
        parts = s.split(",")
        s = s.replace(",", "") if len(parts[-1]) == 3 else s.replace(",", ".")
    return float(s)


def format_vi_number(value: int | float, decimals: int = 0) -> str:
    neg = value < 0
    val = abs(float(value))
    if decimals <= 0:
        vi_str = f"{int(round(val)):,}".replace(",", ".")
    else:
        int_part, dec_part = f"{val:,.{decimals}f}".split(".")
        vi_str = f"{int_part.replace(',', '.')},{dec_part}"
    return f"-{vi_str}" if neg else vi_str


def format_vi_mandays(value: float) -> str:
    rounded = round(float(value), 2)
    if rounded.is_integer():
        return str(int(rounded))
    return f"{rounded:g}".replace(".", ",")


def format_us_number(value: int | float, decimals: int = 2) -> str:
    neg = value < 0
    val = abs(float(value))
    us_str = f"{int(round(val)):,}" if decimals <= 0 else f"{val:,.{decimals}f}"
    return f"-{us_str}" if neg else us_str


def format_vnd(amount: int | float | None, decimals: int = 0, include_unit: bool = True) -> str:
    if amount is None:
        return "Không áp dụng"
    num = format_vi_number(amount, decimals=decimals)
    return f"{num} VND" if include_unit else num


def format_usd(amount_usd: int | float | None, decimals: int = 2, include_unit: bool = True) -> str:
    if amount_usd is None:
        return "N/A"
    num = format_us_number(amount_usd, decimals=decimals)
    return f"{num} USD" if include_unit else num


def convert_vnd_to_usd(amount_vnd: int | float, vnd_per_usd: float) -> float:
    rate = float(vnd_per_usd or DEFAULT_FALLBACK_SELL)
    if rate <= 0:
        rate = DEFAULT_FALLBACK_SELL
    return round(float(amount_vnd) / rate, 2)


def format_currency_display(
    amount_vnd: int | float | None,
    currency_mode: Literal["VND", "USD", "BOTH"] = "VND",
    *,
    rate_sell: float = DEFAULT_FALLBACK_SELL,
) -> str:
    if amount_vnd is None:
        return "Không áp dụng"
    if currency_mode == "USD":
        return format_usd(convert_vnd_to_usd(amount_vnd, rate_sell))
    if currency_mode == "BOTH":
        return f"{format_vnd(amount_vnd)} (~{format_usd(convert_vnd_to_usd(amount_vnd, rate_sell))})"
    return format_vnd(amount_vnd)


def _load_cached_rate(cache_path: Path) -> ExchangeRateInfo | None:
    if not cache_path.is_file():
        return None
    try:
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        info = ExchangeRateInfo(**data)
        info.source = "DISK_CACHE"
        info.is_live = False
        return info
    except Exception as exc:
        logger.debug("Bỏ qua cache tỷ giá VCB lỗi: %s", exc)
        return None


def _save_cached_rate(cache_path: Path, info: ExchangeRateInfo) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(info.model_dump_json(indent=2), encoding="utf-8")
    except Exception as exc:
        logger.debug("Không lưu được cache tỷ giá VCB: %s", exc)


def _fetch_vcb_json(timeout_s: float) -> ExchangeRateInfo | None:
    date_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    url = VCB_JSON_API_TEMPLATE.format(date_str=date_str)
    resp = httpx.get(url, timeout=timeout_s)
    if resp.status_code != 200:
        return None
    rows = (resp.json() or {}).get("Data") or []
    for row in rows:
        if str(row.get("currencyCode") or "").upper() == "USD":
            return ExchangeRateInfo(
                buy_cash=_parse_float_any(row.get("cash")),
                buy_transfer=_parse_float_any(row.get("transfer")),
                sell=_parse_float_any(row.get("sell")),
                vcb_updated_at=str(row.get("date") or date_str),
                fetched_at=datetime.now().isoformat(timespec="seconds"),
                source="VIETCOMBANK_LIVE_JSON",
                is_live=True,
            )
    return None


def _fetch_vcb_xml(timeout_s: float) -> ExchangeRateInfo | None:
    resp = httpx.get(VCB_XML_API_URL, timeout=timeout_s)
    if resp.status_code != 200:
        return None
    root = ET.fromstring(resp.text)
    for ex in root.findall("Exrate"):
        if str(ex.attrib.get("CurrencyCode") or "").upper() == "USD":
            return ExchangeRateInfo(
                buy_cash=_parse_float_any(ex.attrib.get("Buy")),
                buy_transfer=_parse_float_any(ex.attrib.get("Transfer")),
                sell=_parse_float_any(ex.attrib.get("Sell")),
                vcb_updated_at=str(root.findtext("DateTime") or ""),
                fetched_at=datetime.now().isoformat(timespec="seconds"),
                source="VIETCOMBANK_LIVE_XML",
                is_live=True,
            )
    return None


def get_vietcombank_usd_rate(
    *,
    allow_network: bool = True,
    timeout_s: float = 4.0,
    cache_path: Path | None = None,
) -> ExchangeRateInfo:
    """Return USD/VND rate from Vietcombank live API, disk cache, or safe offline fallback."""
    c_path = cache_path or DEFAULT_CACHE_PATH
    if allow_network:
        for fetcher in (_fetch_vcb_json, _fetch_vcb_xml):
            try:
                info = fetcher(timeout_s)
                if info and info.sell > 15000:
                    _save_cached_rate(c_path, info)
                    return info
            except Exception as exc:
                logger.debug("VCB fetcher %s offline/error: %s", fetcher.__name__, exc)
    cached = _load_cached_rate(c_path)
    if cached and cached.sell > 15000:
        return cached
    return ExchangeRateInfo(
        fetched_at=datetime.now().isoformat(timespec="seconds"),
        source="FALLBACK_OFFLINE",
        is_live=False,
        note="Dùng tỷ giá dự phòng offline (25.940 VND/USD bán ra).",
    )


async def async_get_vietcombank_usd_rate(
    *,
    allow_network: bool = True,
    timeout_s: float = 4.0,
) -> ExchangeRateInfo:
    return await asyncio.to_thread(
        get_vietcombank_usd_rate, allow_network=allow_network, timeout_s=timeout_s
    )
