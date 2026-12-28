"""Multi-Org Pricing Excel (`.xlsx`) & YAML (`.yaml`/`.yml`) Importer.

Supports dry-run structural/business validation (zero SQLite writes) and
idempotent commit import across all 4 activities (`TESTING`, `CERTIFICATION`,
`TRAINING`, `CONSULTING`) with Unicode NFC normalization.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import logging
import math
from pathlib import Path
import sqlite3
import sys
import time
from typing import Any

from openpyxl import load_workbook
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.user_auth import ADMIN_PRINCIPAL, AuthPrincipal  # noqa: E402
from src.crm.capability_service import (  # noqa: E402
    VALID_ORG_TYPES,
    CapabilityRegistryService,
    ProviderOrgCreate,
    ascii_fold,
    ensure_registry_ready,
    normalize_nfc,
    parse_date_iso,
)
from src.crm.pricing_service import (  # noqa: E402
    VALID_ACTIVITY_TYPES,
    VALID_BILLING_UNITS,
    VALID_CONSULTING_PACKAGES,
    VALID_DELIVERY_MODES,
    MultiOrgPricingService,
    PricingCatalogItemCreate,
)
from src.knowledge.db_adapter import DualDatabaseAdapter  # noqa: E402
from src.knowledge.schema_migrations import PRIORITY_PROVIDER_ORGANIZATIONS  # noqa: E402

logger = logging.getLogger("iso_agent.import_pricing")

_TRUTHY = {"1", "true", "yes", "co", "x"}
_FALSY = {"0", "false", "no", "khong", "inactive"}
_VALID_CURRENCIES = frozenset({"VND", "USD"})

_ORG_SHEET_NAMES = frozenset({"organizations", "provider_organizations", "to chuc", "don vi", "orgs"})
_SKIP_SHEET_PREFIXES = ("readme", "huong dan", "notes", "trang tinh")
_SHEET_ACTIVITY_MAP: dict[str, str] = {
    "testing": "TESTING",
    "thu nghiem": "TESTING",
    "giam dinh": "TESTING",
    "kiem dinh": "TESTING",
    "certification": "CERTIFICATION",
    "chung nhan": "CERTIFICATION",
    "training": "TRAINING",
    "dao tao": "TRAINING",
    "consulting": "CONSULTING",
    "tu van": "CONSULTING",
}

_ORG_HEADER_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("org_code", ("org_code", "ma to chuc", "ma don vi")),
    ("org_name", ("org_name", "ten to chuc", "ten don vi")),
    ("org_type", ("org_type", "loai to chuc")),
    ("is_priority", ("is_priority", "uu tien")),
    ("priority_rank", ("priority_rank", "thu hang uu tien", "thu tu uu tien")),
    ("tax_code", ("tax_code", "ma so thue", "mst")),
    ("website_url", ("website_url", "website")),
    ("drive_folder_id", ("drive_folder_id", "drive folder")),
    ("is_active", ("is_active", "kich hoat")),
)

_ITEM_HEADER_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("annual_surveillance_cost", ("annual_surveillance_cost", "gia von giam sat", "von giam sat")),
    ("annual_surveillance_sell", ("annual_surveillance_sell", "gia ban giam sat", "phi giam sat")),
    ("express_surcharge_pct", ("express_surcharge_pct", "phu phi nhanh", "phi khan")),
    ("express_lead_time_days", ("express_lead_time_days", "so ngay nhanh", "lead_time_nhanh")),
    ("recertification_sell", ("recertification_sell", "gia tai danh gia", "tai danh gia")),
    ("recertification_cost", ("recertification_cost", "von tai danh gia")),
    ("included_standards_count", ("included_standards_count", "so tieu chuan")),
    ("vat_rate_percent", ("vat_rate_percent", "vat_rate", "thue vat", "vat", "thue suat")),
    ("max_discount_pct", ("max_discount_pct", "chiet khau toi da", "ck toi da", "max_discount")),
    ("lead_time_days", ("lead_time_days", "thoi gian thuc hien", "so ngay", "lead_time")),
    ("org_code", ("org_code", "ma to chuc", "ma don vi", "to chuc")),
    ("org_id", ("org_id",)),
    ("activity_type", ("activity_type", "activity_group", "nhom hoat dong", "hoat dong", "linh vuc")),
    ("service_code", ("service_code", "ma dich vu", "ma dv", "ma goi")),
    ("service_name_vi", ("service_name_vi", "service_name", "ten dich vu", "ten goi", "hang muc")),
    ("scale_tier", ("scale_tier", "quy mo", "bac quy mo", "tier")),
    ("unit_label", ("unit_label", "don vi tinh", "dvt", "unit")),
    ("base_currency", ("base_currency", "tien te", "loai tien", "currency")),
    ("cost_price", ("cost_price", "gia von", "don gia von")),
    ("sell_price", ("sell_price", "gia ban", "don gia ban", "gia niem yet")),
    ("iaf_fee_vnd", ("iaf_fee_vnd", "phi iaf", "iaf_fee")),
    ("boa_fee_vnd", ("boa_fee_vnd", "phi boa")),
    ("ministry_fee_vnd", ("ministry_fee_vnd", "phi bo nganh")),
    ("effective_from", ("effective_from", "hieu luc tu", "tu ngay")),
    ("effective_to", ("effective_to", "hieu luc den", "den ngay")),
    ("is_active", ("is_active", "kich hoat", "trang thai")),
    ("notes_vi", ("notes_vi", "ghi chu", "notes")),
    ("test_parameter", ("test_parameter", "chi tieu thu", "chi tieu")),
    ("test_method", ("test_method", "phuong phap thu", "phep thu")),
    ("sample_matrix", ("sample_matrix", "nen mau", "doi tuong mau")),
    ("standard_code", ("standard_code", "tieu chuan", "qcvn", "tcvn")),
    ("scale_basis", ("scale_basis", "co so quy mo")),
    ("accreditation_marks", ("accreditation_marks", "dau cong nhan")),
    ("delivery_mode", ("delivery_mode", "hinh thuc dao tao")),
    ("billing_unit", ("billing_unit", "cach tinh phi", "don vi tinh phi")),
    ("min_trainees", ("min_trainees", "hoc vien toi thieu", "so hv toi thieu")),
    ("consulting_package", ("consulting_package", "goi tu van")),
    ("metadata", ("metadata_json", "metadata")),
)

_NON_NEG_META_FIELDS = ("recertification_sell", "recertification_cost", "boa_fee_vnd", "ministry_fee_vnd")
_NON_NEG_INT_META_FIELDS = ("express_lead_time_days", "min_trainees", "included_standards_count")


@dataclass
class _ParsedPricing:
    organizations: list[dict[str, Any]] = field(default_factory=list)
    org_codes_in_file: set[str] = field(default_factory=set)
    items: list[dict[str, Any]] = field(default_factory=list)
    seen_item_keys: dict[tuple[str, str, str, str], str] = field(default_factory=dict)
    issues: list[dict[str, Any]] = field(default_factory=list)


def _issue(severity: str, sheet_or_section: str, row_num: int, field_name: str, message: str) -> dict[str, Any]:
    return {
        "severity": severity,
        "sheet_or_section": normalize_nfc(sheet_or_section),
        "row_num": int(row_num),
        "field_name": normalize_nfc(field_name),
        "message": normalize_nfc(message),
    }


def _cell_str(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bool):
        return normalize_nfc(raw)
    if isinstance(raw, float) and raw.is_integer():
        return normalize_nfc(int(raw))
    return normalize_nfc(raw)


def _parse_bool(raw: Any, default: bool, issues: list[dict[str, Any]], section: str, row_num: int, field_name: str) -> bool:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        return raw
    folded = ascii_fold(raw)
    if folded in _TRUTHY:
        return True
    if folded in _FALSY:
        return False
    issues.append(_issue("ERROR", section, row_num, field_name, f"Giá trị boolean không hợp lệ cho '{field_name}': {raw!r}"))
    return default


def _parse_float(
    raw: Any,
    default: float,
    issues: list[dict[str, Any]],
    section: str,
    row_num: int,
    field_name: str,
    *,
    max_val: float | None = None,
) -> float:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        issues.append(_issue("ERROR", section, row_num, field_name, f"Giá trị số không hợp lệ cho '{field_name}': {raw!r}"))
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        issues.append(_issue("ERROR", section, row_num, field_name, f"Không thể phân tích số cho '{field_name}': {raw!r}"))
        return default
    if not math.isfinite(val) or val < 0.0 or (max_val is not None and val > max_val):
        bound = f"[0, {max_val:g}]" if max_val is not None else ">= 0"
        issues.append(_issue("ERROR", section, row_num, field_name, f"'{field_name}' phải là số hữu hạn trong khoảng {bound} (nhận {val})."))
        return default
    return val


def _parse_int(raw: Any, default: int, issues: list[dict[str, Any]], section: str, row_num: int, field_name: str) -> int:
    if raw is None or raw == "":
        return default
    if isinstance(raw, bool):
        issues.append(_issue("ERROR", section, row_num, field_name, f"Giá trị số nguyên không hợp lệ cho '{field_name}': {raw!r}"))
        return default
    try:
        val = float(raw)
    except (TypeError, ValueError):
        issues.append(_issue("ERROR", section, row_num, field_name, f"Không thể phân tích số nguyên cho '{field_name}': {raw!r}"))
        return default
    if not math.isfinite(val) or val < 0.0 or not val.is_integer():
        issues.append(_issue("ERROR", section, row_num, field_name, f"'{field_name}' phải là số nguyên >= 0 (nhận {raw!r})."))
        return default
    return int(val)


def _normalize_org_entry(raw: dict[str, Any], parsed: _ParsedPricing, section: str, row_num: int) -> None:
    code = normalize_nfc(raw.get("org_code")).upper()
    name = normalize_nfc(raw.get("org_name"))
    if not code and not name:
        return
    if not code:
        parsed.issues.append(_issue("ERROR", section, row_num, "org_code", "Thiếu mã tổ chức 'org_code'."))
        return
    if not name:
        parsed.issues.append(_issue("ERROR", section, row_num, "org_name", f"Thiếu tên tổ chức 'org_name' cho '{code}'."))
        return
    org_type = normalize_nfc(raw.get("org_type") or "CERT_BODY").upper()
    if org_type not in VALID_ORG_TYPES:
        parsed.issues.append(_issue("ERROR", section, row_num, "org_type", f"org_type không hợp lệ: {org_type!r}"))
        return
    if code in parsed.org_codes_in_file:
        parsed.issues.append(_issue("ERROR", section, row_num, "org_code", f"Trùng lặp org_code '{code}' trong mục organizations."))
        return
    parsed.org_codes_in_file.add(code)
    parsed.organizations.append(
        {
            "org_code": code,
            "org_name": name,
            "org_type": org_type,
            "is_priority": _parse_bool(raw.get("is_priority"), False, parsed.issues, section, row_num, "is_priority"),
            "priority_rank": _parse_int(raw.get("priority_rank"), 100, parsed.issues, section, row_num, "priority_rank"),
            "tax_code": normalize_nfc(raw.get("tax_code")),
            "website_url": normalize_nfc(raw.get("website_url")),
            "drive_folder_id": normalize_nfc(raw.get("drive_folder_id")),
            "is_active": _parse_bool(raw.get("is_active"), True, parsed.issues, section, row_num, "is_active"),
        }
    )


def _extract_item_metadata(raw: dict[str, Any], parsed: _ParsedPricing, section: str, row_num: int) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    raw_meta = raw.get("metadata")
    if isinstance(raw_meta, dict):
        meta.update(raw_meta)
    elif isinstance(raw_meta, str) and raw_meta.strip():
        try:
            loaded = json.loads(raw_meta)
            if isinstance(loaded, dict):
                meta.update(loaded)
        except ValueError as exc:
            parsed.issues.append(_issue("ERROR", section, row_num, "metadata", f"JSON metadata không hợp lệ: {exc}"))

    for key in ("test_parameter", "test_method", "sample_matrix", "standard_code", "scale_basis"):
        val = normalize_nfc(raw.get(key) if raw.get(key) is not None else meta.get(key))
        if val:
            meta[key] = val

    marks_raw = raw.get("accreditation_marks") if raw.get("accreditation_marks") is not None else meta.get("accreditation_marks")
    if isinstance(marks_raw, str) and marks_raw.strip():
        meta["accreditation_marks"] = [normalize_nfc(m).upper() for m in marks_raw.replace(";", ",").split(",") if normalize_nfc(m)]
    elif isinstance(marks_raw, list):
        meta["accreditation_marks"] = [normalize_nfc(m).upper() for m in marks_raw if normalize_nfc(m)]

    _validate_enum_and_numeric_meta(raw, meta, parsed, section, row_num)
    return meta


def _validate_enum_and_numeric_meta(
    raw: dict[str, Any],
    meta: dict[str, Any],
    parsed: _ParsedPricing,
    section: str,
    row_num: int,
) -> None:
    for key, valid_set in (("delivery_mode", VALID_DELIVERY_MODES), ("billing_unit", VALID_BILLING_UNITS), ("consulting_package", VALID_CONSULTING_PACKAGES)):
        val = normalize_nfc(raw.get(key) if raw.get(key) is not None else meta.get(key)).upper()
        if val:
            if val not in valid_set:
                parsed.issues.append(_issue("ERROR", section, row_num, key, f"{key} không hợp lệ: {val!r}"))
            else:
                meta[key] = val

    exp_pct = raw.get("express_surcharge_pct") if raw.get("express_surcharge_pct") is not None else meta.get("express_surcharge_pct")
    if exp_pct not in (None, ""):
        meta["express_surcharge_pct"] = _parse_float(exp_pct, 0.0, parsed.issues, section, row_num, "express_surcharge_pct", max_val=100.0)
    for key in _NON_NEG_META_FIELDS:
        val = raw.get(key) if raw.get(key) is not None else meta.get(key)
        if val not in (None, ""):
            meta[key] = _parse_float(val, 0.0, parsed.issues, section, row_num, key)
    for key in _NON_NEG_INT_META_FIELDS:
        val = raw.get(key) if raw.get(key) is not None else meta.get(key)
        if val not in (None, ""):
            meta[key] = _parse_int(val, 0, parsed.issues, section, row_num, key)


def _validate_item_keys(
    raw: dict[str, Any],
    parsed: _ParsedPricing,
    section: str,
    row_num: int,
    default_activity: str,
) -> tuple[str, str, str, str, str, str, str]:
    org_code = normalize_nfc(raw.get("org_code")).upper()
    org_id = normalize_nfc(raw.get("org_id")).upper()
    act_raw = raw.get("activity_type")
    if act_raw in (None, ""):
        act_raw = raw.get("activity_group")
    activity_type = normalize_nfc(act_raw or default_activity).upper()
    service_code = normalize_nfc(raw.get("service_code")).upper()
    name_raw = raw.get("service_name_vi")
    if name_raw in (None, ""):
        name_raw = raw.get("service_name")
    service_name = normalize_nfc(name_raw)
    scale_tier = normalize_nfc(raw.get("scale_tier") or "ALL").upper()
    curr = normalize_nfc(raw.get("base_currency") or "VND").upper()

    for cond, fld, msg in (
        (not org_code and not org_id, "org_code", "Thiếu mã tổ chức bắt buộc 'org_code'."),
        (activity_type not in VALID_ACTIVITY_TYPES, "activity_type", f"activity_type/activity_group không hợp lệ: {activity_type!r}"),
        (not service_code, "service_code", "Thiếu mã dịch vụ bắt buộc 'service_code'."),
        (not service_name, "service_name_vi", "Thiếu tên dịch vụ bắt buộc 'service_name_vi'."),
        (curr not in _VALID_CURRENCIES, "base_currency", f"base_currency không hợp lệ: {curr!r}"),
    ):
        if cond:
            parsed.issues.append(_issue("ERROR", section, row_num, fld, msg))

    dup_key = (org_code or org_id, activity_type, service_code, scale_tier)
    if all(dup_key[:3]):
        if dup_key in parsed.seen_item_keys:
            parsed.issues.append(
                _issue("ERROR", section, row_num, "service_code", f"Trùng lặp khóa bảng giá {dup_key} (đã xuất hiện ở {parsed.seen_item_keys[dup_key]}).")
            )
        else:
            parsed.seen_item_keys[dup_key] = f"{section}#{row_num}"
    return org_code, org_id, activity_type, service_code, service_name, scale_tier, curr


def _normalize_item_entry(
    raw: dict[str, Any],
    parsed: _ParsedPricing,
    section: str,
    row_num: int,
    *,
    default_activity: str = "",
) -> None:
    org_code, org_id, activity_type, service_code, service_name, scale_tier, curr = _validate_item_keys(
        raw, parsed, section, row_num, default_activity
    )
    meta = _extract_item_metadata(raw, parsed, section, row_num)
    item = {
        "org_code": org_code,
        "org_id": org_id,
        "activity_type": activity_type if activity_type in VALID_ACTIVITY_TYPES else "TESTING",
        "service_code": service_code or "INVALID",
        "service_name_vi": service_name or "INVALID",
        "scale_tier": scale_tier,
        "unit_label": normalize_nfc(raw.get("unit_label") or "Gói"),
        "base_currency": curr if curr in _VALID_CURRENCIES else "VND",
        "cost_price": _parse_float(raw.get("cost_price"), 0.0, parsed.issues, section, row_num, "cost_price"),
        "sell_price": _parse_float(raw.get("sell_price"), 0.0, parsed.issues, section, row_num, "sell_price"),
        "annual_surveillance_cost": _parse_float(raw.get("annual_surveillance_cost"), 0.0, parsed.issues, section, row_num, "annual_surveillance_cost"),
        "annual_surveillance_sell": _parse_float(raw.get("annual_surveillance_sell"), 0.0, parsed.issues, section, row_num, "annual_surveillance_sell"),
        "iaf_fee_vnd": _parse_float(raw.get("iaf_fee_vnd"), 0.0, parsed.issues, section, row_num, "iaf_fee_vnd"),
        "vat_rate_percent": _parse_float(raw.get("vat_rate_percent"), 5.0, parsed.issues, section, row_num, "vat_rate_percent", max_val=100.0),
        "max_discount_pct": _parse_float(raw.get("max_discount_pct"), 10.0, parsed.issues, section, row_num, "max_discount_pct", max_val=100.0),
        "lead_time_days": _parse_int(raw.get("lead_time_days"), 0, parsed.issues, section, row_num, "lead_time_days"),
        "effective_from": parse_date_iso(raw.get("effective_from")),
        "effective_to": parse_date_iso(raw.get("effective_to")),
        "is_active": _parse_bool(raw.get("is_active"), True, parsed.issues, section, row_num, "is_active"),
        "notes_vi": normalize_nfc(raw.get("notes_vi")),
        "metadata": meta,
    }
    parsed.items.append(item)


def _match_header_field(header_text: str, aliases: tuple[tuple[str, tuple[str, ...]], ...]) -> str:
    folded = ascii_fold(header_text)
    if not folded:
        return ""
    for field_name, patterns in aliases:
        if any(folded == pat for pat in patterns):
            return field_name
    for field_name, patterns in aliases:
        if any(pat in folded for pat in patterns):
            return field_name
    return ""


def _detect_header_map(ws: Any, aliases: tuple[tuple[str, tuple[str, ...]], ...]) -> tuple[int, dict[str, int]]:
    max_scan = min(5, int(ws.max_row or 0))
    best_row, best_map, first_non_empty = 0, {}, 0
    for r_idx in range(1, max_scan + 1):
        cells = [ws.cell(row=r_idx, column=c) for c in range(1, int(ws.max_column or 0) + 1)]
        if any(_cell_str(c.value) for c in cells) and first_non_empty == 0:
            first_non_empty = r_idx
        col_map: dict[str, int] = {}
        for c_idx, cell in enumerate(cells, start=1):
            matched = _match_header_field(_cell_str(cell.value), aliases)
            if matched and matched not in col_map:
                col_map[matched] = c_idx
        if len(col_map) > len(best_map):
            best_row, best_map = r_idx, col_map
        if len(col_map) >= 3:
            break
    return (best_row or first_non_empty), best_map


def _row_dict(ws: Any, r_idx: int, col_map: dict[str, int]) -> dict[str, Any]:
    return {field_name: ws.cell(row=r_idx, column=col_idx).value for field_name, col_idx in col_map.items()}


def _is_row_blank(raw: dict[str, Any]) -> bool:
    return not any(_cell_str(v) for v in raw.values())


def _parse_excel_org_sheet(ws: Any, parsed: _ParsedPricing) -> None:
    title = normalize_nfc(ws.title)
    hdr_row, col_map = _detect_header_map(ws, _ORG_HEADER_ALIASES)
    if hdr_row == 0:
        return
    if "org_code" not in col_map or "org_name" not in col_map:
        parsed.issues.append(_issue("ERROR", title, hdr_row, "org_code", "Sheet organizations thiếu cột 'org_code' hoặc 'org_name'."))
        return
    for r_idx in range(hdr_row + 1, int(ws.max_row or 0) + 1):
        row_data = _row_dict(ws, r_idx, col_map)
        if _is_row_blank(row_data):
            continue
        _normalize_org_entry(row_data, parsed, title, r_idx)


def _infer_sheet_activity(title: str) -> str:
    folded = ascii_fold(title)
    for key, act in _SHEET_ACTIVITY_MAP.items():
        if folded == key or folded.startswith(f"{key}_") or folded.startswith(f"{key} "):
            return act
    return ""


def _parse_excel_pricing_sheet(ws: Any, parsed: _ParsedPricing, *, default_activity: str) -> None:
    title = normalize_nfc(ws.title)
    hdr_row, col_map = _detect_header_map(ws, _ITEM_HEADER_ALIASES)
    if hdr_row == 0:
        return
    required = ["org_code", "service_code", "service_name_vi"]
    if not default_activity:
        required.append("activity_type")
    missing = [req for req in required if req not in col_map and not (req == "org_code" and "org_id" in col_map)]
    if missing:
        for req in missing:
            parsed.issues.append(_issue("ERROR", title, hdr_row, req, f"Thiếu cột bắt buộc '{req}' trong sheet '{title}'."))
        return
    for r_idx in range(hdr_row + 1, int(ws.max_row or 0) + 1):
        row_data = _row_dict(ws, r_idx, col_map)
        if _is_row_blank(row_data):
            continue
        _normalize_item_entry(row_data, parsed, title, r_idx, default_activity=default_activity)


def _parse_xlsx_file(src_path: Path) -> _ParsedPricing:
    wb = load_workbook(filename=src_path, data_only=True)
    parsed = _ParsedPricing()
    for ws in wb.worksheets:
        folded = ascii_fold(ws.title)
        if folded in _ORG_SHEET_NAMES:
            _parse_excel_org_sheet(ws, parsed)
        elif any(folded.startswith(pref) for pref in _SKIP_SHEET_PREFIXES):
            continue
        else:
            _parse_excel_pricing_sheet(ws, parsed, default_activity=_infer_sheet_activity(ws.title))
    return parsed


def _collect_yaml_section_items(
    raw_list: Any,
    parsed: _ParsedPricing,
    section: str,
    *,
    default_activity: str = "",
) -> None:
    if raw_list is None:
        return
    if not isinstance(raw_list, list):
        parsed.issues.append(_issue("ERROR", section, 1, section, f"Mục '{section}' phải là danh sách (list)."))
        return
    for idx, entry in enumerate(raw_list, start=1):
        if not isinstance(entry, dict):
            parsed.issues.append(_issue("ERROR", section, idx, section, "Mỗi phần tử bảng giá phải là object/dict."))
            continue
        _normalize_item_entry(entry, parsed, section, idx, default_activity=default_activity)


def _parse_yaml_file(src_path: Path) -> _ParsedPricing:
    parsed = _ParsedPricing()
    try:
        loaded = yaml.safe_load(src_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        parsed.issues.append(_issue("ERROR", "yaml", 1, "file", f"Lỗi cú pháp YAML: {exc}"))
        return parsed

    if isinstance(loaded, list):
        _collect_yaml_section_items(loaded, parsed, "items")
        return parsed
    if not isinstance(loaded, dict):
        parsed.issues.append(_issue("ERROR", "yaml", 1, "file", "Tệp YAML phải có cấu trúc object hoặc list."))
        return parsed

    orgs_raw = loaded.get("organizations")
    if isinstance(orgs_raw, list):
        for idx, org in enumerate(orgs_raw, start=1):
            if not isinstance(org, dict):
                parsed.issues.append(_issue("ERROR", "organizations", idx, "organizations", "Mỗi tổ chức phải là object/dict."))
                continue
            _normalize_org_entry(org, parsed, "organizations", idx)
    elif orgs_raw is not None:
        parsed.issues.append(_issue("ERROR", "organizations", 1, "organizations", "Mục 'organizations' phải là list."))

    for list_key in ("items", "catalog", "pricing", "services"):
        if list_key in loaded:
            _collect_yaml_section_items(loaded.get(list_key), parsed, list_key)
    for act in sorted(VALID_ACTIVITY_TYPES):
        if act in loaded:
            _collect_yaml_section_items(loaded.get(act), parsed, act, default_activity=act)
    if isinstance(loaded.get("activities"), dict):
        for act_key, act_items in loaded["activities"].items():
            clean_act = normalize_nfc(act_key).upper()
            _collect_yaml_section_items(act_items, parsed, f"activities.{act_key}", default_activity=clean_act)
    return parsed


def _load_known_org_keys(db: DualDatabaseAdapter | None, db_path: str | Path | None) -> set[str]:
    known: set[str] = {str(o["org_code"]).upper() for o in PRIORITY_PROVIDER_ORGANIZATIONS}
    known.update(str(o["org_id"]).upper() for o in PRIORITY_PROVIDER_ORGANIZATIONS)
    if db is not None:
        try:
            rows = db.fetchall("SELECT UPPER(org_code), UPPER(org_id) FROM provider_organizations")
            return {str(val) for row in rows for val in row if val}
        except Exception as exc:
            logger.debug("provider_organizations chưa sẵn sàng (%s); dùng danh sách mặc định.", exc)
            return known
    if db_path is not None and Path(db_path).is_file():
        ro_uri = f"file:{Path(db_path).resolve()}?mode=ro"
        try:
            with sqlite3.connect(ro_uri, uri=True) as conn:
                rows = conn.execute("SELECT UPPER(org_code), UPPER(org_id) FROM provider_organizations").fetchall()
                return {str(val) for row in rows for val in row if val}
        except sqlite3.Error:
            return known
    return known


def _validate_org_references(
    parsed: _ParsedPricing,
    db: DualDatabaseAdapter | None,
    db_path: str | Path | None,
) -> None:
    known = _load_known_org_keys(db, db_path) | parsed.org_codes_in_file
    for idx, item in enumerate(parsed.items, start=1):
        ref = item["org_code"] or item["org_id"]
        if ref and ref not in known:
            parsed.issues.append(
                _issue(
                    "ERROR",
                    "references",
                    idx,
                    "org_code",
                    f"Tổ chức '{ref}' chưa tồn tại trong provider_organizations và không có trong mục 'organizations'.",
                )
            )


def _commit_parsed_pricing(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal,
    parsed: _ParsedPricing,
) -> tuple[int, int]:
    ensure_registry_ready(db)
    cap_svc = CapabilityRegistryService(db)
    pricing_svc = MultiOrgPricingService(db)

    org_cnt = 0
    for org_data in parsed.organizations:
        cap_svc.create_or_update_organization(principal, ProviderOrgCreate.model_validate(org_data))
        org_cnt += 1

    item_cnt = 0
    for item_data in parsed.items:
        pricing_svc.upsert_catalog_item(principal, PricingCatalogItemCreate.model_validate(item_data))
        item_cnt += 1
    return org_cnt, item_cnt


def import_pricing_file(
    file_path: str | Path,
    db: DualDatabaseAdapter | None = None,
    *,
    db_path: str | Path | None = None,
    dry_run: bool = False,
    principal: AuthPrincipal | None = None,
) -> dict[str, Any]:
    """Validate and optionally commit a multi-org `.xlsx` or `.yaml` pricing file."""
    t0 = time.perf_counter()
    src_path = Path(file_path)
    if not src_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy tệp bảng giá: {src_path}")

    suffix = src_path.suffix.lower()
    if suffix == ".xlsx":
        parsed = _parse_xlsx_file(src_path)
    elif suffix in {".yaml", ".yml"}:
        parsed = _parse_yaml_file(src_path)
    else:
        raise ValueError(f"Định dạng tệp không được hỗ trợ (chỉ hỗ trợ .xlsx, .yaml, .yml): {src_path.name}")

    if not parsed.items and not parsed.organizations and not any(i["severity"] == "ERROR" for i in parsed.issues):
        parsed.issues.append(_issue("ERROR", "file", 1, "file", "Không tìm thấy dữ liệu bảng giá hợp lệ trong tệp."))

    _validate_org_references(parsed, db, db_path)
    has_errors = any(i["severity"] == "ERROR" for i in parsed.issues)

    if dry_run or has_errors:
        return {
            "ok": not has_errors,
            "dry_run": bool(dry_run),
            "source_file": str(src_path),
            "organizations_imported": len(parsed.organizations),
            "items_imported": len(parsed.items),
            "issues": parsed.issues,
            "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
        }

    target_db = db
    if target_db is None:
        target_db = (
            DualDatabaseAdapter(database_url="", sqlite_path=Path(db_path))
            if db_path is not None
            else DualDatabaseAdapter()
        )
    effective_principal = principal or ADMIN_PRINCIPAL
    org_cnt, item_cnt = _commit_parsed_pricing(target_db, effective_principal, parsed)
    return {
        "ok": True,
        "dry_run": False,
        "source_file": str(src_path),
        "organizations_imported": org_cnt,
        "items_imported": item_cnt,
        "issues": parsed.issues,
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 3),
    }


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Import multi-org pricing Excel (.xlsx) or YAML (.yaml/.yml) into catalog.")
    parser.add_argument("--file", "--input", dest="file_path", required=True, type=Path, help="Đường dẫn tệp .xlsx hoặc .yaml/.yml.")
    parser.add_argument("--db", type=Path, default=None, help="Đường dẫn SQLite DB (mặc định dùng DB cấu hình).")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", help="Chỉ kiểm tra dữ liệu, không ghi vào SQLite.")
    mode_group.add_argument("--commit", action="store_true", help="Ghi vào DB theo chế độ idempotent (mặc định).")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Xuất kết quả dạng JSON.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    dry_run = bool(args.dry_run)
    try:
        report = import_pricing_file(args.file_path, db_path=args.db, dry_run=dry_run)
    except Exception as exc:
        report = {
            "ok": False,
            "dry_run": dry_run,
            "source_file": str(args.file_path),
            "organizations_imported": 0,
            "items_imported": 0,
            "issues": [_issue("ERROR", "cli", 1, "file", str(exc))],
            "elapsed_ms": 0.0,
        }

    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status_lbl = "OK" if report["ok"] else "FAILED"
        mode_lbl = "DRY-RUN" if report["dry_run"] else "COMMIT"
        print(
            f"[{status_lbl}] ({mode_lbl}) orgs={report['organizations_imported']} "
            f"items={report['items_imported']} elapsed_ms={report['elapsed_ms']}"
        )
        for iss in report["issues"]:
            print(f"  - [{iss['severity']}] {iss['sheet_or_section']}#{iss['row_num']} ({iss['field_name']}): {iss['message']}")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
