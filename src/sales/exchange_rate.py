"""Vietcombank live USD/VND exchange rate service with disk cache & offline fallback.

Supports VCB JSON API, VCB XML API, 15-minute memory cache, disk cache (`data/vcb_rate_cache.json`),
VN/US country-specific number formatting, and `VND` / `USD` / `BOTH` display modes.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import time
from typing import Any, Literal
import xml.etree.ElementTree as ET

import httpx
from pydantic import BaseModel

from src.core.settings import PROJECT_ROOT

logger = logging.getLogger("iso_agent.sales_fx")

VCB_PAGE_URL = "https://www.vietcombank.com.vn/vi-VN/KHCN/Cong-cu-Tien-ich/Ty-gia"
VCB_JSON_API_TEMPLATE = "https://www.vietcombank.com.vn/api/exchangerates?date={date_str}"
VCB_XML_API_URL = "https://portal.vietcombank.com.vn/UserControls/TVPortal.TyGia/pXML.aspx?b=10"
VN_TZ = timezone(timedelta(hours=7))


def _format_vn_datetime(raw: str) -> str:
    """Chuẩn hóa thời điểm cập nhật VCB (XML hoặc ISO-8601) sang `DD/MM/YYYY HH:MM:SS (UTC+7)`."""
    s = (raw or "").strip()
    if not s:
        return ""
    try:
        iso_cand = s[:-1] + "+00:00" if s.endswith("Z") else s
        dt = datetime.fromisoformat(iso_cand)
        dt_vn = dt.replace(tzinfo=VN_TZ) if dt.tzinfo is None else dt.astimezone(VN_TZ)
        return dt_vn.strftime("%d/%m/%Y %H:%M:%S (UTC+7)")
    except ValueError:
        pass
    for fmt in ("%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %H:%M:%S", "%d/%m/%Y %H:%M:%S"):
        try:
            dt_vn = datetime.strptime(s, fmt).replace(tzinfo=VN_TZ)
            return dt_vn.strftime("%d/%m/%Y %H:%M:%S (UTC+7)")
        except ValueError:
            continue
    return s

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
        if s.rfind(".") > s.rfind(","):
            s = s.replace(",", "")
        else:
            s = s.replace(".", "").replace(",", ".")
    elif "," in s:
        parts = s.split(",")
        if len(parts[-1]) == 3:
            s = s.replace(",", "")
        else:
            s = s.replace(",", ".")
    return float(s)


def format_vi_number(value: int | float, decimals: int = 0) -> str:
    """Định dạng số theo chuẩn Việt Nam: 12.000.000 hoặc 12.500.000,50 (dấu chấm nghìn, dấu phẩy thập phân)."""
    neg = value < 0
    val = abs(float(value))
    if decimals <= 0:
        vi_str = f"{int(round(val)):,}".replace(",", ".")
    else:
        int_part, dec_part = f"{val:,.{decimals}f}".split(".")
        vi_str = f"{int_part.replace(',', '.')},{dec_part}"
    return f"-{vi_str}" if neg else vi_str


def format_vi_mandays(value: float) -> str:
    """Định dạng số mandays chuẩn Việt Nam (6 hoặc 6,5)."""
    rounded = round(float(value), 2)
    if rounded.is_integer():
        return str(int(rounded))
    return f"{rounded:g}".replace(".", ",")


def format_us_number(value: int | float, decimals: int = 2) -> str:
    """Định dạng số theo chuẩn Mỹ: 1,250.50 hoặc 25,940.00 (dấu phẩy nghìn, dấu chấm thập phân)."""
    neg = value < 0
    val = abs(float(value))
    us_str = f"{int(round(val)):,}" if decimals <= 0 else f"{val:,.{decimals}f}"
    return f"-{us_str}" if neg else us_str


def format_vnd(amount: int | float | None, decimals: int = 0, include_unit: bool = True) -> str:
    if amount is None:
        return "Không áp dụng"
    num = format_vi_number(amount, decimals=decimals)
    return f"{num} VND" if include_unit else num


def format_usd(
    amount_usd: int | float | None,
    decimals: int = 2,
    include_unit: bool = True,
    include_symbol: bool = False,
) -> str:
    if amount_usd is None:
        return "N/A"
    num = format_us_number(amount_usd, decimals=decimals)
    prefix = "$" if include_symbol else ""
    return f"{prefix}{num} USD" if include_unit else f"{prefix}{num}"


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
    vnd_per_usd: float | None = None,
) -> str:
    """Xuất chuỗi tiền tệ theo chuẩn VN/US (`12.000.000 VND`, `462.61 USD`, `12.000.000 VND (≈ 462.61 USD)`)."""
    if amount_vnd is None:
        return "Không áp dụng"
    eff_rate = float(vnd_per_usd if vnd_per_usd is not None else rate_sell or DEFAULT_FALLBACK_SELL)
    if currency_mode == "USD":
        return format_usd(convert_vnd_to_usd(amount_vnd, eff_rate))
    if currency_mode == "BOTH":
        return f"{format_vnd(amount_vnd)} (≈ {format_usd(convert_vnd_to_usd(amount_vnd, eff_rate))})"
    return format_vnd(amount_vnd)


def format_currency_amount(
    amount_vnd: int | float | None,
    currency_mode: Literal["VND", "USD", "BOTH"] = "VND",
    *,
    vnd_per_usd: float = DEFAULT_FALLBACK_SELL,
    usd_symbol: bool = True,
) -> str:
    """Định dạng số tiền hoàn chỉnh với ký hiệu `$` cho USD và `.`/`,` cho VND."""
    if amount_vnd is None:
        return "Không áp dụng"
    eff_rate = float(vnd_per_usd or DEFAULT_FALLBACK_SELL)
    if currency_mode == "USD":
        return format_usd(convert_vnd_to_usd(amount_vnd, eff_rate), include_symbol=usd_symbol)
    if currency_mode == "BOTH":
        usd_txt = format_usd(convert_vnd_to_usd(amount_vnd, eff_rate), include_symbol=usd_symbol)
        return f"{format_vnd(amount_vnd)} (≈ {usd_txt})"
    return format_vnd(amount_vnd)


def parse_vcb_xml(xml_bytes: bytes | str) -> ExchangeRateInfo | None:
    root = ET.fromstring(xml_bytes)
    dt_node = root.find("DateTime")
    dt_str = (dt_node.text or "").strip() if dt_node is not None else ""
    for ex in root.findall("Exrate"):
        code = (ex.get("CurrencyCode") or "").strip().upper()
        if code == "USD":
            sell = _parse_float_any(ex.get("Sell"))
            if sell <= 0:
                continue
            return ExchangeRateInfo(
                currency_code="USD",
                buy_cash=_parse_float_any(ex.get("Buy")),
                buy_transfer=_parse_float_any(ex.get("Transfer")),
                sell=sell,
                vcb_updated_at=_format_vn_datetime(dt_str),
                fetched_at=datetime.now(VN_TZ).isoformat(timespec="seconds"),
                source="VIETCOMBANK_LIVE_XML",
                is_live=True,
                source_url=VCB_PAGE_URL,
                note="Tỷ giá USD trực tiếp từ Vietcombank (XML chính thức).",
            )
    return None


def parse_vcb_json(payload: dict[str, Any]) -> ExchangeRateInfo | None:
    dt_str = str(payload.get("UpdatedDate") or payload.get("Date") or "").strip()
    items = payload.get("Data") or []
    for item in items:
        code = str(item.get("currencyCode") or item.get("CurrencyCode") or "").strip().upper()
        if code == "USD":
            sell = _parse_float_any(item.get("sell") or item.get("Sell"))
            if sell <= 0:
                continue
            return ExchangeRateInfo(
                currency_code="USD",
                buy_cash=_parse_float_any(item.get("cash") or item.get("Buy")),
                buy_transfer=_parse_float_any(item.get("transfer") or item.get("Transfer")),
                sell=sell,
                vcb_updated_at=_format_vn_datetime(str(item.get("date") or dt_str)),
                fetched_at=datetime.now(VN_TZ).isoformat(timespec="seconds"),
                source="VIETCOMBANK_LIVE_JSON",
                is_live=True,
                source_url=VCB_PAGE_URL,
                note="Tỷ giá USD trực tiếp từ Vietcombank (Web API chính thức).",
            )
    return None


class VietcombankRateService:
    """Lấy & lưu đệm tỷ giá USD/VND thời gian thực từ Vietcombank (15 phút TTL + disk fallback)."""

    def __init__(self, cache_path: Path | None = None, cache_ttl_seconds: int = 900) -> None:
        self.cache_path = cache_path or DEFAULT_CACHE_PATH
        self.cache_ttl_seconds = cache_ttl_seconds
        self._mem_cache: ExchangeRateInfo | None = None
        self._mem_ts: float = 0.0

    def _load_disk_cache(self) -> ExchangeRateInfo | None:
        if not self.cache_path.is_file():
            return None
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            info = ExchangeRateInfo(**data)
            if info.sell <= 15000:
                return None
            return info
        except Exception as exc:
            logger.debug("Bỏ qua cache tỷ giá VCB lỗi: %s", exc)
            return None

    def _save_disk_cache(self, info: ExchangeRateInfo) -> None:
        try:
            self.cache_path.parent.mkdir(parents=True, exist_ok=True)
            self.cache_path.write_text(
                json.dumps(info.model_dump(mode="json"), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.debug("Không lưu được cache tỷ giá VCB: %s", exc)

    def _fetch_live(self, timeout_s: float = 6.0) -> ExchangeRateInfo | None:
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, application/xml, text/xml, */*",
            "Referer": VCB_PAGE_URL,
        }
        today_str = datetime.now(VN_TZ).strftime("%Y-%m-%d")
        with httpx.Client(timeout=timeout_s, follow_redirects=True, headers=headers) as client:
            # Ưu tiên VCB XML Portal trước vì DateTime phản ánh mốc đồng bộ mới nhất trên trang web VCB
            try:
                resp_xml = client.get(VCB_XML_API_URL)
                if resp_xml.status_code == 200 and b"Exrate" in resp_xml.content:
                    parsed = parse_vcb_xml(resp_xml.content)
                    if parsed and parsed.sell > 15000:
                        return parsed
            except Exception as exc:
                logger.debug("VCB XML API offline/error: %s", exc)

            try:
                resp = client.get(VCB_JSON_API_TEMPLATE.format(date_str=today_str))
                if resp.status_code == 200:
                    parsed = parse_vcb_json(resp.json())
                    if parsed and parsed.sell > 15000:
                        return parsed
            except Exception as exc:
                logger.debug("VCB JSON API offline/error: %s", exc)
        return None

    def get_usd_rate(
        self,
        *,
        force_refresh: bool = False,
        allow_network: bool = True,
        timeout_s: float = 4.0,
    ) -> ExchangeRateInfo:
        now = time.time()
        if not force_refresh and self._mem_cache is not None and (now - self._mem_ts) < self.cache_ttl_seconds:
            if (not allow_network) or self._mem_cache.is_live:
                return self._mem_cache

        if allow_network:
            live = self._fetch_live(timeout_s=timeout_s)
            if live is not None:
                self._mem_cache = live
                self._mem_ts = now
                self._save_disk_cache(live)
                return live

        disk = self._load_disk_cache()
        if disk is not None:
            cached = disk.model_copy(
                update={
                    "source": "DISK_CACHE",
                    "is_live": False,
                    "note": "Đang dùng tỷ giá Vietcombank lưu gần nhất (data/vcb_rate_cache.json).",
                }
            )
            self._mem_cache = cached
            self._mem_ts = now
            return cached

        fallback = ExchangeRateInfo(
            buy_cash=DEFAULT_FALLBACK_BUY,
            buy_transfer=DEFAULT_FALLBACK_TRANSFER,
            sell=DEFAULT_FALLBACK_SELL,
            vcb_updated_at="Tham chiếu ngoại tuyến",
            fetched_at=datetime.now(VN_TZ).isoformat(timespec="seconds"),
            source="FALLBACK_OFFLINE",
            is_live=False,
            source_url=VCB_PAGE_URL,
            note="Dùng tỷ giá dự phòng offline (25.940 VND/USD bán ra).",
        )
        self._mem_cache = fallback
        self._mem_ts = now
        return fallback


_DEFAULT_RATE_SERVICE = VietcombankRateService(cache_path=DEFAULT_CACHE_PATH)


def get_vietcombank_usd_rate(
    *,
    allow_network: bool = True,
    timeout_s: float = 4.0,
    cache_path: Path | None = None,
    force_refresh: bool = False,
) -> ExchangeRateInfo:
    """Return USD/VND rate from Vietcombank live API, disk cache (`data/vcb_rate_cache.json`), or offline fallback."""
    if cache_path is not None and cache_path != DEFAULT_CACHE_PATH:
        svc = VietcombankRateService(cache_path=cache_path)
        return svc.get_usd_rate(force_refresh=force_refresh, allow_network=allow_network, timeout_s=timeout_s)
    return _DEFAULT_RATE_SERVICE.get_usd_rate(
        force_refresh=force_refresh,
        allow_network=allow_network,
        timeout_s=timeout_s,
    )


def get_usd_vnd_rate(
    *,
    allow_network: bool = True,
    timeout_s: float = 4.0,
    cache_path: Path | None = None,
    force_refresh: bool = False,
) -> ExchangeRateInfo:
    """Alias for `get_vietcombank_usd_rate`."""
    return get_vietcombank_usd_rate(
        allow_network=allow_network,
        timeout_s=timeout_s,
        cache_path=cache_path,
        force_refresh=force_refresh,
    )


def resolve_quotation_fx(
    pricing_cfg: Any = None,
    exchange_rate: ExchangeRateInfo | None = None,
    *,
    allow_network: bool = False,
) -> ExchangeRateInfo:
    """Resolve effective FX rate honoring explicit `pricing_cfg.exchange_rate_vnd_per_usd` override."""
    override_rate = float(getattr(pricing_cfg, "exchange_rate_vnd_per_usd", 0.0) or 0.0)
    if override_rate > 0:
        base = exchange_rate or get_vietcombank_usd_rate(allow_network=False)
        return base.model_copy(
            update={
                "sell": override_rate,
                "is_live": False,
                "note": f"Quy đổi USD theo tỷ giá Sales áp dụng: 1 USD = {format_vnd(override_rate)} (tham chiếu Vietcombank).",
            }
        )
    if exchange_rate is not None:
        return exchange_rate
    return get_vietcombank_usd_rate(allow_network=allow_network)


async def async_get_vietcombank_usd_rate(
    *,
    allow_network: bool = True,
    timeout_s: float = 4.0,
    cache_path: Path | None = None,
    force_refresh: bool = False,
) -> ExchangeRateInfo:
    return await asyncio.to_thread(
        get_vietcombank_usd_rate,
        allow_network=allow_network,
        timeout_s=timeout_s,
        cache_path=cache_path,
        force_refresh=force_refresh,
    )
