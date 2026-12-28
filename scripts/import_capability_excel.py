"""ISSQ-Standard 20-Sheet Capability Excel ETL Importer.

Supports dry-run structural validation and idempotent commit import into the
Enterprise ISO CRM Capability Registry (``src.crm.capability_service``) with
Unicode NFC (TCVN 6909:2001) normalization and SQLite FTS5 synchronization.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import sys
import time
from typing import Any

from openpyxl import load_workbook

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.user_auth import ADMIN_PRINCIPAL, AuthPrincipal  # noqa: E402
from src.crm.capability_service import (  # noqa: E402
    CapabilityCertificateCreate,
    CapabilityImportIssue,
    CapabilityImportReport,
    CapabilityItemCreate,
    CapabilityRegistryService,
    ProviderOrgCreate,
    ascii_fold,
    compute_certificate_validity_status,
    ensure_registry_ready,
    normalize_nfc,
    parse_date_iso,
    sync_capability_fts,
    validate_safe_url,
)
from src.knowledge.db_adapter import DualDatabaseAdapter  # noqa: E402

DEFAULT_ORG_CODE = "ISSQ"
DEFAULT_ORG_NAME = "Viện Nghiên cứu Phát triển Tiêu chuẩn Chất lượng (ISSQ)"
DEFAULT_ORG_TYPE = "CERT_BODY"

_PERPETUAL_MARKERS = ("vinh vien", "vo thoi han")
_TRUTHY_MARKERS = {"1", "true", "yes", "co", "x", "vinh vien", "vo thoi han"}
_FALSY_MARKERS = {"0", "false", "no", "khong", "inactive", "het hieu luc"}

_GROUP_ASCII_CANON: dict[str, str] = {
    "GD": "GĐ",
    "KD": "KĐ",
    "DT": "ĐT",
}
_GROUP_ACTIVITY_MAP: dict[str, str] = {
    "CN": "CERTIFICATION",
    "CNPH": "CERTIFICATION",
    "TN": "TESTING",
    "GĐ": "TESTING",
    "KĐ": "TESTING",
    "ĐT": "TRAINING",
    "TV": "CONSULTING",
    "HG": "CONSULTING",
}
_VALID_ACTIVITY_GROUPS = frozenset({"TESTING", "CERTIFICATION", "TRAINING", "CONSULTING"})

_CERT_ALIAS_MAP: dict[str, str] = {
    "34/GCN-TCTS-KHCN&HTQT": "34/QĐ-TCTS-KHCN&HTQT",
    "34/QĐ-TCTS-KHCN&HTQT": "34/GCN-TCTS-KHCN&HTQT",
}

_DETAIL_SHEET_RE = re.compile(r"^(CNPH|CN|TN|GĐ|GD|KĐ|KD|ĐT|DT|TV|HG)(?:[._\-\s]|$)")
_DRIVE_FILE_ID_RE = re.compile(r"drive\.google\.com/(?:file/d/|open\?[^#]*\bid=)([A-Za-z0-9_-]{6,})")

# Header alias tuples ordered by specificity to avoid ambiguous substring matches.
_CERT_HEADER_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("legal_signed_date", ("ngay ky vb", "ngay vb di kem", "ngay ky van ban", "legal_signed_date")),
    ("legal_url", ("link vb", "url vb", "legal_url", "duong dan vb")),
    ("legal_doc_number", ("vb di kem", "van ban di kem", "can cu phap ly", "legal_doc_number")),
    ("linked_legal_doc_code", ("linked_legal_doc_code", "ma vb phap ly")),
    ("registration_number", ("so dang ky", "so dk", "registration_number", "ma dang ky")),
    (
        "cert_number",
        (
            "so qd/gcn",
            "so qd gcn",
            "so gcn",
            "so qd",
            "so chung nhan",
            "so quyet dinh",
            "cert_number",
            "certificate_number",
            "so van ban",
            "so hieu",
        ),
    ),
    ("doc_type", ("loai vb", "loai van ban", "doc_type", "loai giay")),
    ("issuing_authority", ("co quan ban hanh", "co quan cap", "noi cap", "don vi cap", "issuing_authority")),
    ("signed_date", ("ngay ky", "ngay ban hanh", "ngay cap", "signed_date")),
    ("validity_years", ("thoi han", "so nam", "validity_years")),
    ("is_perpetual", ("vinh vien", "vo thoi han", "is_perpetual")),
    ("expiry_date", ("ngay het han", "het han", "hieu luc den", "expiry_date")),
    ("validity_status", ("trang thai hieu luc", "tinh trang", "validity_status")),
    ("publish_status", ("publish_status", "trang thai cong bo")),
    ("drive_file_id", ("drive_file_id", "drive id", "file id")),
    ("drive_web_link", ("drive_web_link", "link drive", "drive link", "google drive")),
    ("attachment_pdf_url", ("attachment_pdf_url", "link pdf", "pdf url", "tep dinh kem", "duong dan pdf")),
    ("notes_vi", ("ghi chu", "notes_vi", "notes")),
)

_SCOPE_HEADER_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("cert_number", ("so qd/gcn", "so qd gcn", "so gcn", "so qd", "so chung nhan", "so quyet dinh", "cert_number")),
    ("group_code", ("ma nhom", "group_code")),
    ("subtype_code", ("ma ten", "ma phan nhom", "subtype_code", "phan nhom")),
    (
        "capability_name_vi",
        (
            "ten nang luc cu the",
            "ten nang luc",
            "nang luc cu the",
            "nang luc",
            "capability_name_vi",
            "capability_name",
            "san pham",
            "hang muc",
            "doi tuong",
        ),
    ),
    ("test_method_vi", ("phep thu", "phuong phap thu", "phuong phap", "chi tieu thu", "test_method_vi", "test_method")),
    ("standard_code", ("tieu chuan/qcvn", "tieu chuan", "qcvn", "tcvn", "quy chuan", "standard_code", "standard")),
    ("iaf_ea_code", ("ma iaf/ea", "ma iaf", "iaf/ea", "iaf_ea_code", "iaf_code", "iaf", "ea code")),
    ("hs_code_hint", ("ma hs", "hs_code_hint", "hs_code", "hs code")),
    ("drive_web_link", ("drive_web_link", "link drive", "drive link")),
    ("attachment_pdf_url", ("attachment_pdf_url", "link pdf", "pdf url")),
    ("is_active", ("is_active", "kich hoat", "trang thai")),
)

_GROUP_HEADER_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("group_code", ("ma nhom nang luc", "ma nhom", "group_code")),
    ("group_name_vi", ("nhom nang luc", "ten nhom nang luc", "ten nhom", "group_name_vi")),
    ("activity_group", ("activity_group", "nhom hoat dong", "linh vuc")),
    ("sort_order", ("sort_order", "thu tu")),
)

_SUBTYPE_HEADER_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("group_code", ("ma nhom", "ma nhom nang luc", "group_code")),
    ("subtype_code", ("ma ten", "ma phan nhom", "subtype_code")),
    ("subtype_name_vi", ("ten phan nhom", "ten nang luc", "subtype_name_vi", "ten")),
)


@dataclass
class _ParsedWorkbook:
    sheet_count: int = 0
    groups: list[dict[str, Any]] = field(default_factory=list)
    subtypes: list[dict[str, str]] = field(default_factory=list)
    subtype_to_group: dict[str, str] = field(default_factory=dict)
    certs: dict[str, dict[str, Any]] = field(default_factory=dict)
    legal_refs: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    items: dict[str, dict[str, Any]] = field(default_factory=dict)
    issues: list[CapabilityImportIssue] = field(default_factory=list)


def _cell_text(raw: Any) -> str:
    if raw is None:
        return ""
    if isinstance(raw, bool):
        return normalize_nfc(raw)
    if isinstance(raw, float) and raw.is_integer():
        return normalize_nfc(int(raw))
    return normalize_nfc(raw)


def _cell_hyperlink(cell: Any) -> str:
    hl = getattr(cell, "hyperlink", None)
    if hl is None:
        return ""
    return normalize_nfc(getattr(hl, "target", "") or "")


def _canonical_group_code(raw: str) -> str:
    clean = normalize_nfc(raw).upper()
    return _GROUP_ASCII_CANON.get(clean, clean)


def _extract_drive_file_id(url: str) -> str:
    match = _DRIVE_FILE_ID_RE.search(url or "")
    return match.group(1) if match else ""


def _safe_url_or_issue(
    raw_url: str,
    issues: list[CapabilityImportIssue],
    *,
    sheet_name: str,
    row_num: int,
    field_name: str,
) -> str:
    cleaned = normalize_nfc(raw_url)
    if not cleaned:
        return ""
    try:
        return validate_safe_url(cleaned)
    except ValueError as exc:
        issues.append(
            CapabilityImportIssue(
                severity="ERROR",
                sheet_name=normalize_nfc(sheet_name),
                row_num=row_num,
                field_name=field_name,
                message=str(exc),
                raw_value=cleaned,
            )
        )
        return ""


def _classify_sheet(title: str) -> tuple[str, str]:
    clean_title = normalize_nfc(title)
    folded = ascii_fold(clean_title)
    if folded == "ma nhom nang luc":
        return "groups", ""
    if folded == "ten nang luc":
        return "subtypes", ""
    if folded == "vb di kem":
        return "certs", ""
    if folded == "nang luc tong hop":
        return "summary_scopes", ""
    if folded == "ds nhanh can tim nang luc" or folded.startswith("trang tinh"):
        return "skip", ""
    match = _DETAIL_SHEET_RE.match(clean_title.upper())
    if match:
        return "detail_scopes", _canonical_group_code(match.group(1))
    return "skip", ""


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


def _detect_header_map(
    ws: Any,
    aliases: tuple[tuple[str, tuple[str, ...]], ...],
) -> tuple[int, dict[str, int]]:
    max_scan = min(5, int(ws.max_row or 0))
    best_row = 0
    best_map: dict[str, int] = {}
    first_non_empty_row = 0
    for row_idx in range(1, max_scan + 1):
        row_cells = [ws.cell(row=row_idx, column=c) for c in range(1, int(ws.max_column or 0) + 1)]
        if any(_cell_text(c.value) for c in row_cells) and first_non_empty_row == 0:
            first_non_empty_row = row_idx
        col_map: dict[str, int] = {}
        for col_idx, cell in enumerate(row_cells, start=1):
            matched = _match_header_field(_cell_text(cell.value), aliases)
            if matched and matched not in col_map:
                col_map[matched] = col_idx
        if len(col_map) > len(best_map):
            best_map = col_map
            best_row = row_idx
        if len(col_map) >= 2:
            break
    if best_row == 0:
        best_row = first_non_empty_row
    return best_row, best_map


def _parse_validity_fields(raw_years: str, raw_expiry: Any, raw_perpetual: str) -> tuple[bool, float | None, str]:
    perpetual_hit = (
        ascii_fold(raw_perpetual) in _TRUTHY_MARKERS
        or any(m in ascii_fold(raw_years) for m in _PERPETUAL_MARKERS)
        or any(m in ascii_fold(raw_expiry) for m in _PERPETUAL_MARKERS)
    )
    if perpetual_hit:
        return True, None, ""
    years_val: float | None = None
    if raw_years:
        num_match = re.search(r"\d+(?:[.,]\d+)?", raw_years)
        if num_match:
            try:
                years_val = float(num_match.group(0).replace(",", "."))
            except ValueError:
                years_val = None
    return False, years_val, parse_date_iso(raw_expiry)


def _parse_groups_sheet(ws: Any, parsed: _ParsedWorkbook) -> None:
    hdr_row, col_map = _detect_header_map(ws, _GROUP_HEADER_ALIASES)
    if hdr_row == 0:
        return
    if "group_code" not in col_map or "group_name_vi" not in col_map:
        parsed.issues.append(
            CapabilityImportIssue(
                severity="WARNING",
                sheet_name=normalize_nfc(ws.title),
                row_num=hdr_row,
                field_name="group_code",
                message="Sheet 'Mã nhóm năng lực' thiếu cột mã nhóm hoặc tên nhóm.",
            )
        )
        return
    for r_idx in range(hdr_row + 1, int(ws.max_row or 0) + 1):
        code = _canonical_group_code(_cell_text(ws.cell(row=r_idx, column=col_map["group_code"]).value))
        name = _cell_text(ws.cell(row=r_idx, column=col_map["group_name_vi"]).value)
        if not code or not name:
            continue
        raw_act = (
            _cell_text(ws.cell(row=r_idx, column=col_map["activity_group"]).value).upper()
            if "activity_group" in col_map
            else ""
        )
        act_group = raw_act if raw_act in _VALID_ACTIVITY_GROUPS else _GROUP_ACTIVITY_MAP.get(code, "CERTIFICATION")
        raw_sort = _cell_text(ws.cell(row=r_idx, column=col_map["sort_order"]).value) if "sort_order" in col_map else ""
        sort_order = int(raw_sort) if raw_sort.isdigit() else len(parsed.groups) + 1
        parsed.groups.append(
            {
                "group_code": code,
                "group_name_vi": name,
                "activity_group": act_group,
                "sort_order": sort_order,
            }
        )


def _parse_subtypes_sheet(ws: Any, parsed: _ParsedWorkbook) -> None:
    hdr_row, col_map = _detect_header_map(ws, _SUBTYPE_HEADER_ALIASES)
    if hdr_row == 0:
        return
    for r_idx in range(hdr_row + 1, int(ws.max_row or 0) + 1):
        if "subtype_code" in col_map:
            sub = _cell_text(ws.cell(row=r_idx, column=col_map["subtype_code"]).value).upper()
            grp = (
                _canonical_group_code(_cell_text(ws.cell(row=r_idx, column=col_map["group_code"]).value))
                if "group_code" in col_map
                else ""
            )
            name = (
                _cell_text(ws.cell(row=r_idx, column=col_map["subtype_name_vi"]).value)
                if "subtype_name_vi" in col_map
                else ""
            )
            if sub:
                canon_grp = grp or _canonical_group_code(sub[:4] if sub.startswith("CNPH") else sub[:2])
                parsed.subtype_to_group[sub] = canon_grp
                if name:
                    parsed.subtypes.append({"subtype_code": sub, "group_code": canon_grp, "subtype_name_vi": name})


def _row_val(ws: Any, row_idx: int, col_map: dict[str, int], key: str) -> str:
    col = col_map.get(key)
    return _cell_text(ws.cell(row=row_idx, column=col).value) if col else ""


def _row_cell(ws: Any, row_idx: int, col_map: dict[str, int], key: str) -> Any | None:
    col = col_map.get(key)
    return ws.cell(row=row_idx, column=col) if col else None


def _parse_vb_di_kem_sheet(ws: Any, parsed: _ParsedWorkbook) -> None:
    sheet_title = normalize_nfc(ws.title)
    hdr_row, col_map = _detect_header_map(ws, _CERT_HEADER_ALIASES)
    if hdr_row == 0:
        return
    if "cert_number" not in col_map:
        parsed.issues.append(
            CapabilityImportIssue(
                severity="ERROR",
                sheet_name=sheet_title,
                row_num=hdr_row,
                field_name="cert_number",
                message="Thiếu cột bắt buộc 'Số QĐ/GCN' (hoặc 'Số GCN') trong sheet 'VB đi kèm'.",
            )
        )
        return

    seen_cert_rows: dict[str, int] = {}
    current_cert = ""
    for r_idx in range(hdr_row + 1, int(ws.max_row or 0) + 1):
        cert_cell = _row_cell(ws, r_idx, col_map, "cert_number")
        explicit_cert = _cell_text(cert_cell.value) if cert_cell else ""
        legal_doc = _row_val(ws, r_idx, col_map, "legal_doc_number")
        if not explicit_cert and not legal_doc:
            continue
        if explicit_cert:
            if explicit_cert in seen_cert_rows:
                parsed.issues.append(
                    CapabilityImportIssue(
                        severity="ERROR",
                        sheet_name=sheet_title,
                        row_num=r_idx,
                        field_name="cert_number",
                        message=f"Trùng lặp Số QĐ/GCN '{explicit_cert}' (đã xuất hiện ở dòng {seen_cert_rows[explicit_cert]}).",
                        raw_value=explicit_cert,
                    )
                )
                continue
            seen_cert_rows[explicit_cert] = r_idx
            current_cert = explicit_cert
        cert_num = explicit_cert or current_cert
        if not cert_num:
            continue

        if explicit_cert:
            _collect_cert_record(ws, r_idx, col_map, cert_num, sheet_title, parsed)
        if legal_doc:
            _collect_legal_ref_record(ws, r_idx, col_map, cert_num, legal_doc, sheet_title, parsed)


def _collect_cert_record(
    ws: Any,
    r_idx: int,
    col_map: dict[str, int],
    cert_num: str,
    sheet_title: str,
    parsed: _ParsedWorkbook,
) -> None:
    exp_cell = _row_cell(ws, r_idx, col_map, "expiry_date")
    is_perp, years_val, exp_iso = _parse_validity_fields(
        _row_val(ws, r_idx, col_map, "validity_years"),
        exp_cell.value if exp_cell else None,
        _row_val(ws, r_idx, col_map, "is_perpetual"),
    )
    signed_cell = _row_cell(ws, r_idx, col_map, "signed_date")
    signed_iso = parse_date_iso(signed_cell.value if signed_cell else None)

    cert_cell = _row_cell(ws, r_idx, col_map, "cert_number")
    reg_cell = _row_cell(ws, r_idx, col_map, "registration_number")
    hl_url = _cell_hyperlink(cert_cell) or _cell_hyperlink(reg_cell)

    raw_pdf = _row_val(ws, r_idx, col_map, "attachment_pdf_url") or hl_url
    pdf_url = _safe_url_or_issue(
        raw_pdf, parsed.issues, sheet_name=sheet_title, row_num=r_idx, field_name="attachment_pdf_url"
    )
    raw_drive = _row_val(ws, r_idx, col_map, "drive_web_link")
    if not raw_drive and "drive.google.com" in pdf_url:
        raw_drive = pdf_url
    drive_link = _safe_url_or_issue(
        raw_drive, parsed.issues, sheet_name=sheet_title, row_num=r_idx, field_name="drive_web_link"
    )
    drive_file_id = _row_val(ws, r_idx, col_map, "drive_file_id") or _extract_drive_file_id(drive_link or pdf_url)
    explicit_status = _row_val(ws, r_idx, col_map, "validity_status").upper()
    val_status, _ = compute_certificate_validity_status(exp_iso, is_perp, explicit_status)

    parsed.certs[cert_num] = {
        "cert_number": cert_num,
        "doc_type": _row_val(ws, r_idx, col_map, "doc_type") or "Giấy chứng nhận",
        "registration_number": _row_val(ws, r_idx, col_map, "registration_number"),
        "issuing_authority": _row_val(ws, r_idx, col_map, "issuing_authority"),
        "signed_date": signed_iso,
        "validity_years": years_val,
        "is_perpetual": is_perp,
        "expiry_date": exp_iso,
        "validity_status": val_status,
        "publish_status": _row_val(ws, r_idx, col_map, "publish_status").upper() or "PUBLISHED",
        "attachment_pdf_url": pdf_url,
        "drive_file_id": drive_file_id,
        "drive_web_link": drive_link,
        "source_sheet_name": sheet_title,
        "notes_vi": _row_val(ws, r_idx, col_map, "notes_vi"),
    }


def _collect_legal_ref_record(
    ws: Any,
    r_idx: int,
    col_map: dict[str, int],
    cert_num: str,
    legal_doc: str,
    sheet_title: str,
    parsed: _ParsedWorkbook,
) -> None:
    legal_cell = _row_cell(ws, r_idx, col_map, "legal_doc_number")
    date_cell = _row_cell(ws, r_idx, col_map, "legal_signed_date")
    raw_url = _row_val(ws, r_idx, col_map, "legal_url") or _cell_hyperlink(legal_cell)
    safe_url = _safe_url_or_issue(
        raw_url, parsed.issues, sheet_name=sheet_title, row_num=r_idx, field_name="legal_url"
    )
    key = (cert_num, legal_doc)
    parsed.legal_refs[key] = {
        "cert_number": cert_num,
        "legal_doc_number": legal_doc,
        "legal_signed_date": parse_date_iso(date_cell.value if date_cell else None),
        "legal_url": safe_url,
        "linked_legal_doc_code": _row_val(ws, r_idx, col_map, "linked_legal_doc_code"),
    }


def _infer_cert_for_sheet(sheet_title: str, certs: dict[str, dict[str, Any]]) -> str:
    if sheet_title in certs:
        return sheet_title
    parts = re.split(r"[._\-\s]+", sheet_title.strip(), maxsplit=1)
    suffix = parts[1].strip() if len(parts) == 2 else ""
    if suffix:
        suffix_fold = ascii_fold(suffix)
        for cnum in certs:
            if cnum == suffix or cnum.startswith(f"{suffix}/") or f"/{suffix}" in cnum:
                return cnum
            tokens = re.findall(r"[a-z0-9]+", ascii_fold(cnum))
            if suffix_fold and suffix_fold in tokens:
                return cnum
    return ""


def _resolve_scope_group(
    explicit_group: str,
    subtype: str,
    sheet_group: str,
    subtype_to_group: dict[str, str],
) -> str:
    if explicit_group:
        return _canonical_group_code(explicit_group)
    if subtype:
        if subtype in subtype_to_group:
            return subtype_to_group[subtype]
        prefix = "CNPH" if subtype.startswith("CNPH") else subtype[:2]
        return _canonical_group_code(prefix)
    return sheet_group


def _compute_scope_uid(org_id: str, cert_num: str, subtype: str, cap_name: str, std_code: str) -> str:
    uid_src = f"{org_id}:{cert_num}:{subtype}:{cap_name}:{std_code}"
    return f"SCP-{hashlib.sha256(uid_src.encode('utf-8')).hexdigest()[:14].upper()}"


def _merge_scope_item(existing: dict[str, Any] | None, incoming: dict[str, Any]) -> dict[str, Any]:
    if existing is None:
        return incoming
    for key in ("group_code", "subtype_code", "test_method_vi", "iaf_ea_code", "hs_code_hint"):
        if not existing.get(key) and incoming.get(key):
            existing[key] = incoming[key]
    return existing


def _store_scope_item(parsed: _ParsedWorkbook, incoming: dict[str, Any]) -> None:
    uid = incoming["scope_uid"]
    if uid in parsed.items:
        parsed.items[uid] = _merge_scope_item(parsed.items[uid], incoming)
        return
    base_key = (incoming["cert_number"], incoming["capability_name_vi"], incoming["standard_code"])
    for existing_uid, existing in list(parsed.items.items()):
        if (existing["cert_number"], existing["capability_name_vi"], existing["standard_code"]) != base_key:
            continue
        if not incoming["subtype_code"]:
            parsed.items[existing_uid] = _merge_scope_item(existing, incoming)
            return
        if not existing["subtype_code"]:
            parsed.items.pop(existing_uid)
            parsed.items[uid] = _merge_scope_item(incoming, existing)
            return
    parsed.items[uid] = incoming


def _parse_scope_sheet(
    ws: Any,
    sheet_group: str,
    org_id: str,
    parsed: _ParsedWorkbook,
) -> None:
    sheet_title = normalize_nfc(ws.title)
    hdr_row, col_map = _detect_header_map(ws, _SCOPE_HEADER_ALIASES)
    if hdr_row == 0:
        return
    if "capability_name_vi" not in col_map:
        parsed.issues.append(
            CapabilityImportIssue(
                severity="ERROR",
                sheet_name=sheet_title,
                row_num=hdr_row,
                field_name="capability_name_vi",
                message=f"Thiếu cột bắt buộc 'Tên năng lực' trong sheet '{sheet_title}'.",
            )
        )
        return

    default_cert = _infer_cert_for_sheet(sheet_title, parsed.certs)
    last_cert = default_cert
    for r_idx in range(hdr_row + 1, int(ws.max_row or 0) + 1):
        cap_name = _row_val(ws, r_idx, col_map, "capability_name_vi")
        std_code = _row_val(ws, r_idx, col_map, "standard_code")
        if not cap_name and not std_code:
            continue
        if not cap_name and std_code:
            parsed.issues.append(
                CapabilityImportIssue(
                    severity="WARNING",
                    sheet_name=sheet_title,
                    row_num=r_idx,
                    field_name="capability_name_vi",
                    message="Thiếu tên năng lực, dùng tạm mã tiêu chuẩn làm tên hạng mục.",
                    raw_value=std_code,
                )
            )
            cap_name = std_code

        explicit_cert = _row_val(ws, r_idx, col_map, "cert_number")
        cert_num = explicit_cert or last_cert or default_cert
        if explicit_cert:
            last_cert = explicit_cert

        subtype = _row_val(ws, r_idx, col_map, "subtype_code").upper()
        group_code = _resolve_scope_group(
            _row_val(ws, r_idx, col_map, "group_code"),
            subtype,
            sheet_group,
            parsed.subtype_to_group,
        )
        raw_active = ascii_fold(_row_val(ws, r_idx, col_map, "is_active"))
        is_active = False if raw_active in _FALSY_MARKERS else True
        scope_uid = _compute_scope_uid(org_id, cert_num, subtype, cap_name, std_code)
        item = {
            "scope_uid": scope_uid,
            "cert_number": cert_num,
            "group_code": group_code,
            "subtype_code": subtype,
            "capability_name_vi": cap_name,
            "test_method_vi": _row_val(ws, r_idx, col_map, "test_method_vi"),
            "standard_code": std_code,
            "iaf_ea_code": _row_val(ws, r_idx, col_map, "iaf_ea_code"),
            "hs_code_hint": _row_val(ws, r_idx, col_map, "hs_code_hint"),
            "source_sheet_name": sheet_title,
            "source_row_num": r_idx,
            "is_active": is_active,
        }
        _store_scope_item(parsed, item)


def _parse_workbook(excel_path: Path, org_id: str) -> _ParsedWorkbook:
    parsed = _ParsedWorkbook()
    wb = load_workbook(str(excel_path), data_only=True)
    try:
        parsed.sheet_count = len(wb.sheetnames)
        classified: list[tuple[str, str, str]] = []
        for sname in wb.sheetnames:
            kind, grp = _classify_sheet(sname)
            classified.append((sname, kind, grp))

        for sname, kind, _ in classified:
            if kind == "groups":
                _parse_groups_sheet(wb[sname], parsed)
            elif kind == "subtypes":
                _parse_subtypes_sheet(wb[sname], parsed)
        for sname, kind, _ in classified:
            if kind == "certs":
                _parse_vb_di_kem_sheet(wb[sname], parsed)
        for sname, kind, grp in classified:
            if kind == "detail_scopes":
                _parse_scope_sheet(wb[sname], grp, org_id, parsed)
        for sname, kind, grp in classified:
            if kind == "summary_scopes":
                _parse_scope_sheet(wb[sname], grp, org_id, parsed)
    finally:
        wb.close()

    if not any(k in {"certs", "detail_scopes", "summary_scopes"} for _, k, _ in classified):
        parsed.issues.append(
            CapabilityImportIssue(
                severity="ERROR",
                sheet_name="",
                row_num=0,
                field_name="workbook",
                message="Workbook không chứa sheet 'VB đi kèm', 'Năng lực tổng hợp', hoặc sheet chi tiết hợp lệ.",
            )
        )
    if parsed.certs:
        for item in parsed.items.values():
            cnum = item["cert_number"]
            alias = _CERT_ALIAS_MAP.get(cnum, "")
            if cnum and cnum not in parsed.certs and alias not in parsed.certs:
                parsed.issues.append(
                    CapabilityImportIssue(
                        severity="WARNING",
                        sheet_name=item["source_sheet_name"],
                        row_num=item["source_row_num"],
                        field_name="cert_number",
                        message=f"Số QĐ/GCN '{cnum}' chưa có trong sheet 'VB đi kèm'.",
                        raw_value=cnum,
                    )
                )
    return parsed


def _upsert_parsed_groups_and_subtypes(db: DualDatabaseAdapter, parsed: _ParsedWorkbook) -> None:
    if not parsed.groups and not parsed.subtypes:
        return
    with db.connect() as conn:
        cur = conn.cursor()
        for grp in parsed.groups:
            cur.execute(
                db._adapt_sql(
                    """
                    INSERT INTO capability_groups (group_code, group_name_vi, activity_group, sort_order)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(group_code) DO UPDATE SET
                        group_name_vi = excluded.group_name_vi
                    """
                ),
                (grp["group_code"], grp["group_name_vi"], grp["activity_group"], grp["sort_order"]),
            )
        for sub in parsed.subtypes:
            cur.execute(
                db._adapt_sql("SELECT 1 FROM capability_groups WHERE group_code = ? LIMIT 1"),
                (sub["group_code"],),
            )
            if cur.fetchone() is None:
                continue
            cur.execute(
                db._adapt_sql(
                    """
                    INSERT INTO capability_subtypes (subtype_code, group_code, subtype_name_vi)
                    VALUES (?, ?, ?)
                    ON CONFLICT(subtype_code) DO UPDATE SET
                        subtype_name_vi = excluded.subtype_name_vi
                    """
                ),
                (sub["subtype_code"], sub["group_code"], sub["subtype_name_vi"]),
            )


def _commit_parsed_workbook(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal,
    org_code: str,
    org_name: str,
    org_type: str,
    is_priority: bool,
    priority_rank: int,
    parsed: _ParsedWorkbook,
) -> tuple[str, int, int, int]:
    ensure_registry_ready(db)
    svc = CapabilityRegistryService(db)
    org_rec = svc.create_or_update_organization(
        principal,
        ProviderOrgCreate(
            org_code=org_code,
            org_name=org_name,
            org_type=org_type,
            is_priority=is_priority,
            priority_rank=priority_rank,
        ),
    )
    _upsert_parsed_groups_and_subtypes(db, parsed)

    cert_id_by_num: dict[str, str] = {}
    for cert_num, meta in parsed.certs.items():
        cert_rec = svc.upsert_certificate(
            principal,
            CapabilityCertificateCreate(
                org_id=org_rec.org_id,
                org_code=org_rec.org_code,
                cert_number=cert_num,
                doc_type=meta["doc_type"],
                registration_number=meta["registration_number"],
                issuing_authority=meta["issuing_authority"],
                signed_date=meta["signed_date"],
                validity_years=meta["validity_years"],
                is_perpetual=meta["is_perpetual"],
                expiry_date=meta["expiry_date"],
                validity_status=meta["validity_status"],
                publish_status=meta["publish_status"],
                attachment_pdf_url=meta["attachment_pdf_url"],
                drive_file_id=meta["drive_file_id"],
                drive_web_link=meta["drive_web_link"],
                source_sheet_name=meta["source_sheet_name"],
                notes_vi=meta["notes_vi"],
            ),
        )
        cert_id_by_num[cert_num] = cert_rec.cert_id

    legal_refs_count = 0
    for ref in parsed.legal_refs.values():
        cid = cert_id_by_num.get(ref["cert_number"])
        if not cid:
            continue
        svc.upsert_certificate_legal_ref(
            principal,
            cid,
            ref["legal_doc_number"],
            legal_signed_date=ref["legal_signed_date"],
            legal_url=ref["legal_url"],
            linked_legal_doc_code=ref["linked_legal_doc_code"],
        )
        legal_refs_count += 1

    items_count = 0
    for item in parsed.items.values():
        cnum = item["cert_number"]
        cid = cert_id_by_num.get(cnum) or cert_id_by_num.get(_CERT_ALIAS_MAP.get(cnum, ""))
        svc.upsert_capability_item(
            principal,
            CapabilityItemCreate(
                scope_uid=item["scope_uid"],
                org_id=org_rec.org_id,
                org_code=org_rec.org_code,
                cert_id=cid,
                cert_number=cnum,
                group_code=item["group_code"],
                subtype_code=item["subtype_code"],
                capability_name_vi=item["capability_name_vi"],
                test_method_vi=item["test_method_vi"],
                standard_code=item["standard_code"],
                iaf_ea_code=item["iaf_ea_code"],
                hs_code_hint=item["hs_code_hint"],
                source_sheet_name=item["source_sheet_name"],
                source_row_num=item["source_row_num"],
                is_active=item["is_active"],
            ),
        )
        items_count += 1

    sync_capability_fts(db)
    return org_rec.org_id, len(cert_id_by_num), legal_refs_count, items_count


def import_capability_excel(
    excel_path: str | Path,
    db: DualDatabaseAdapter | None = None,
    *,
    db_path: str | Path | None = None,
    org_code: str = DEFAULT_ORG_CODE,
    org_name: str = DEFAULT_ORG_NAME,
    org_type: str = DEFAULT_ORG_TYPE,
    is_priority: bool = True,
    priority_rank: int = 1,
    dry_run: bool = False,
    principal: AuthPrincipal | None = None,
) -> CapabilityImportReport:
    """Validate and optionally commit an ISSQ-standard 20-sheet capability Excel workbook."""
    t0 = time.perf_counter()
    clean_code = normalize_nfc(org_code).upper() or DEFAULT_ORG_CODE
    clean_name = normalize_nfc(org_name) or DEFAULT_ORG_NAME
    clean_type = normalize_nfc(org_type).upper() or DEFAULT_ORG_TYPE
    expected_org_id = f"ORG-{re.sub(r'[^A-Z0-9]+', '_', clean_code).strip('_') or 'CUSTOM'}"
    src_path = Path(excel_path)
    if not src_path.is_file():
        raise FileNotFoundError(f"Không tìm thấy tệp Excel: {src_path}")

    parsed = _parse_workbook(src_path, expected_org_id)
    has_errors = any(issue.severity == "ERROR" for issue in parsed.issues)

    if dry_run or has_errors:
        elapsed = round((time.perf_counter() - t0) * 1000.0, 3)
        return CapabilityImportReport(
            ok=not has_errors,
            dry_run=bool(dry_run),
            org_code=clean_code,
            org_id=expected_org_id,
            source_file=str(src_path),
            sheet_count=parsed.sheet_count,
            certificates_imported=len(parsed.certs),
            legal_refs_imported=len(parsed.legal_refs),
            items_imported=len(parsed.items),
            catalog_docs_mirrored=0,
            elapsed_ms=elapsed,
            issues=parsed.issues,
        )

    target_db = db
    if target_db is None:
        target_db = (
            DualDatabaseAdapter(database_url="", sqlite_path=Path(db_path))
            if db_path is not None
            else DualDatabaseAdapter()
        )
    effective_principal = principal or ADMIN_PRINCIPAL
    org_id, cert_cnt, ref_cnt, item_cnt = _commit_parsed_workbook(
        target_db,
        effective_principal,
        clean_code,
        clean_name,
        clean_type,
        is_priority,
        priority_rank,
        parsed,
    )
    elapsed = round((time.perf_counter() - t0) * 1000.0, 3)
    return CapabilityImportReport(
        ok=True,
        dry_run=False,
        org_code=clean_code,
        org_id=org_id,
        source_file=str(src_path),
        sheet_count=parsed.sheet_count,
        certificates_imported=cert_cnt,
        legal_refs_imported=ref_cnt,
        items_imported=item_cnt,
        catalog_docs_mirrored=0,
        elapsed_ms=elapsed,
        issues=parsed.issues,
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Import ISSQ-standard 20-sheet capability Excel workbook into Capability Registry."
    )
    parser.add_argument("--excel", required=True, type=Path, help="Đường dẫn tệp Excel (.xlsx) cần import.")
    parser.add_argument("--db", type=Path, default=None, help="Đường dẫn SQLite DB (mặc định dùng DB cấu hình).")
    parser.add_argument("--org-code", default=DEFAULT_ORG_CODE, help="Mã tổ chức (mặc định: ISSQ).")
    parser.add_argument("--org-name", default=DEFAULT_ORG_NAME, help="Tên tổ chức.")
    parser.add_argument("--org-type", default=DEFAULT_ORG_TYPE, help="Loại tổ chức (mặc định: CERT_BODY).")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", help="Chỉ kiểm tra cấu trúc, không ghi vào DB.")
    mode_group.add_argument("--commit", action="store_true", help="Ghi vào DB và đồng bộ FTS5 (mặc định).")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Xuất kết quả dạng JSON.")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)
    dry_run = bool(args.dry_run)
    try:
        report = import_capability_excel(
            args.excel,
            db_path=args.db,
            org_code=args.org_code,
            org_name=args.org_name,
            org_type=args.org_type,
            dry_run=dry_run,
        )
    except Exception as exc:
        report = CapabilityImportReport(
            ok=False,
            dry_run=dry_run,
            org_code=normalize_nfc(args.org_code).upper(),
            source_file=str(args.excel),
            issues=[CapabilityImportIssue(severity="ERROR", message=str(exc))],
        )

    if args.as_json:
        print(json.dumps(report.model_dump(), ensure_ascii=False, indent=2))
    else:
        status_label = "OK" if report.ok else "FAILED"
        mode_label = "DRY-RUN" if report.dry_run else "COMMIT"
        print(
            f"[{status_label}] ({mode_label}) org={report.org_code} sheets={report.sheet_count} "
            f"certs={report.certificates_imported} legal_refs={report.legal_refs_imported} "
            f"items={report.items_imported} elapsed_ms={report.elapsed_ms}"
        )
        for issue in report.issues:
            print(f"  - [{issue.severity}] {issue.sheet_name}#{issue.row_num} ({issue.field_name}): {issue.message}")
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
