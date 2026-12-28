"""Pillar 4: Multi-Organization Capability Importer (ISSQ 20-Sheet Excel) & Search."""

from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import logging
from pathlib import Path
import re
from typing import Any
import unicodedata
from uuid import uuid4

from openpyxl import load_workbook

from src.core.enterprise_rbac import (
    assert_can_manage_capability_doc,
    can_access_capability_doc,
)
from src.core.user_auth import AuthPrincipal
from src.enterprise.knowledge_hub_service import upsert_knowledge_doc
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.schema_migrations import search_capability_scopes_fts

logger = logging.getLogger("iso_agent.enterprise_capability_importer")

_PERPETUAL_MARKERS = ("vinh vien", "vĩnh viễn", "vo thoi han", "vô thời hạn")
_CERT_ALIAS_MAP = {
    "34/GCN-TCTS-KHCN&HTQT": "34/QĐ-TCTS-KHCN&HTQT",
    "34/QĐ-TCTS-KHCN&HTQT": "34/GCN-TCTS-KHCN&HTQT",
}
_SKIP_SCOPE_SHEETS = {"ma nhom nang luc", "ten nang luc", "vb di kem", "ds nhanh can tim nang luc", "trang tinh22", "trang tinh25"}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _nfc(raw: Any) -> str:
    return unicodedata.normalize("NFC", str(raw or "").strip())


def _ascii_fold(raw: Any) -> str:
    text = _nfc(raw).replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", text)
    plain = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", plain).strip().lower()


def _norm_standard_code(raw: str) -> str:
    return re.sub(r"[^A-Z0-9]+", "", _ascii_fold(raw).upper())


def _parse_date_iso(raw: Any) -> str:
    if raw is None or raw == "":
        return ""
    if isinstance(raw, datetime):
        return raw.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    txt = _nfc(raw)
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(txt, fmt).date().isoformat()
        except ValueError:
            continue
    return txt[:10] if re.match(r"^\d{4}-\d{2}-\d{2}", txt) else ""


def _compute_validity_status(expiry_iso: str, is_perpetual: bool, *, today: date | None = None) -> str:
    if is_perpetual or not expiry_iso:
        return "ACTIVE"
    ref_day = today or datetime.now(timezone.utc).date()
    try:
        exp_day = date.fromisoformat(expiry_iso[:10])
    except ValueError:
        return "ACTIVE"
    delta = (exp_day - ref_day).days
    if delta < 0:
        return "EXPIRED"
    if delta <= 90:
        return "EXPIRING_SOON"
    return "ACTIVE"


def _resolve_org_id(db: DualDatabaseAdapter, org_code: str) -> str:
    clean = _nfc(org_code).upper()
    row = db.fetchone("SELECT org_id FROM provider_organizations WHERE UPPER(org_code) = ? OR UPPER(org_id) = ? LIMIT 1", (clean, clean))
    if row is None:
        raise ValueError(f"Chưa có tổ chức '{org_code}' trong bảng provider_organizations.")
    return str(row[0])


def list_provider_organizations(db: DualDatabaseAdapter, *, active_only: bool = True) -> list[dict[str, Any]]:
    where = "WHERE is_active = 1" if active_only else ""
    rows = db.fetchall(
        f"""
        SELECT org_id, org_code, org_name, org_type, is_priority, priority_rank,
               tax_code, website_url, drive_folder_id, is_active
        FROM provider_organizations {where}
        ORDER BY is_priority DESC, priority_rank ASC, org_code ASC
        """
    )
    return [
        {
            "org_id": str(r[0]), "org_code": str(r[1]), "org_name": str(r[2]),
            "org_type": str(r[3]), "is_priority": bool(r[4]), "priority_rank": int(r[5] or 100),
            "tax_code": str(r[6] or ""), "website_url": str(r[7] or ""),
            "drive_folder_id": str(r[8] or ""), "is_active": bool(r[9]),
        }
        for r in rows
    ]


def upsert_provider_organization(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    org_code: str,
    org_name: str,
    org_type: str = "PARTNER",
    is_priority: bool = False,
    priority_rank: int = 100,
    tax_code: str = "",
    website_url: str = "",
    drive_folder_id: str = "",
    is_active: bool = True,
) -> dict[str, Any]:
    if principal is None or not principal.is_admin:
        raise PermissionError("Chỉ Admin mới có quyền quản lý danh sách tổ chức đối tác.")
    code = _nfc(org_code).upper()
    name = _nfc(org_name)
    if not code or not name:
        raise ValueError("org_code và org_name không được để trống.")
    org_id = f"ORG-{re.sub(r'[^A-Z0-9]+', '_', code).strip('_')}"
    now = _now_iso()
    db.execute(
        """
        INSERT INTO provider_organizations (
            org_id, org_code, org_name, org_type, is_priority, priority_rank,
            tax_code, website_url, drive_folder_id, is_active, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(org_code) DO UPDATE SET
            org_name = excluded.org_name,
            org_type = excluded.org_type,
            is_priority = excluded.is_priority,
            priority_rank = excluded.priority_rank,
            tax_code = excluded.tax_code,
            website_url = excluded.website_url,
            drive_folder_id = excluded.drive_folder_id,
            is_active = excluded.is_active,
            updated_at = excluded.updated_at
        """,
        (
            org_id, code, name, _nfc(org_type).upper() or "PARTNER",
            1 if is_priority else 0, int(priority_rank), _nfc(tax_code),
            _nfc(website_url), _nfc(drive_folder_id), 1 if is_active else 0, now, now,
        ),
    )
    return {"org_id": org_id, "org_code": code, "org_name": name}


def _find_sheet(wb: Any, target_ascii: str) -> Any | None:
    for name in wb.sheetnames:
        if _ascii_fold(name) == target_ascii:
            return wb[name]
    return None


def _cell_hyperlink(cell: Any) -> str:
    hl = getattr(cell, "hyperlink", None)
    return str(getattr(hl, "target", "") or "").strip() if hl else ""


def _parse_validity_years_and_expiry(raw_years: str, raw_expiry: Any) -> tuple[bool, float | None, str]:
    is_perp = any(m in _ascii_fold(raw_years) for m in _PERPETUAL_MARKERS) or any(
        m in _ascii_fold(raw_expiry) for m in _PERPETUAL_MARKERS
    )
    if is_perp:
        return True, None, ""
    years_val: float | None = None
    if raw_years:
        try:
            years_val = float(raw_years.replace(",", "."))
        except ValueError:
            years_val = None
    return False, years_val, _parse_date_iso(raw_expiry)


def _merge_cert_entry(entry: dict[str, Any], *, pdf_link: str, exp_iso: str, is_perp: bool) -> None:
    if pdf_link and not entry["attachment_pdf_url"]:
        entry["attachment_pdf_url"] = pdf_link
    if exp_iso and not entry["expiry_date"]:
        entry["expiry_date"] = exp_iso
    if is_perp:
        entry["is_perpetual"] = True


def _parse_vb_di_kem_sheet(ws: Any) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    certs: dict[str, dict[str, Any]] = {}
    legal_refs: list[dict[str, Any]] = []
    current_cert = ""

    for row_idx in range(2, ws.max_row + 1):
        cells = [ws.cell(row=row_idx, column=c) for c in range(1, 9)]
        cert_raw = _nfc(cells[0].value) or current_cert
        if not cert_raw:
            continue
        current_cert = cert_raw
        is_perp, years_val, exp_iso = _parse_validity_years_and_expiry(_nfc(cells[3].value), cells[4].value)
        pdf_link = _cell_hyperlink(cells[0]) or _cell_hyperlink(cells[5])
        entry = certs.setdefault(
            cert_raw,
            {
                "cert_number": cert_raw,
                "doc_type": _nfc(cells[1].value) or "Giấy chứng nhận",
                "registration_number": _nfc(cells[5].value),
                "signed_date": _parse_date_iso(cells[2].value),
                "validity_years": years_val,
                "is_perpetual": is_perp,
                "expiry_date": exp_iso,
                "attachment_pdf_url": pdf_link,
                "source_sheet_name": ws.title,
            },
        )
        _merge_cert_entry(entry, pdf_link=pdf_link, exp_iso=exp_iso, is_perp=is_perp)

        legal_doc = _nfc(cells[6].value)
        if legal_doc:
            legal_refs.append(
                {
                    "cert_number": cert_raw,
                    "legal_doc_number": legal_doc,
                    "legal_signed_date": _parse_date_iso(cells[7].value),
                    "legal_url": _cell_hyperlink(cells[6]),
                }
            )
    return certs, legal_refs


def _parse_scope_rows(ws: Any, subtype_to_group: dict[str, str], pdf_map: dict[str, str]) -> list[dict[str, Any]]:
    rows_out: list[dict[str, Any]] = []
    last_cert = ""
    for row_idx in range(2, ws.max_row + 1):
        cells = [ws.cell(row=row_idx, column=c) for c in range(1, 6)]
        cert_num = _nfc(cells[0].value) or last_cert
        subtype = _nfc(cells[1].value).upper()
        cap_name = _nfc(cells[2].value)
        test_method = _nfc(cells[3].value)
        std_code = _nfc(cells[4].value)
        if not cap_name and not std_code:
            continue
        last_cert = cert_num
        hl = _cell_hyperlink(cells[0]) or _cell_hyperlink(cells[4])
        if hl and cert_num and cert_num not in pdf_map:
            pdf_map[cert_num] = hl
        rows_out.append(
            {
                "cert_number": cert_num, "group_code": subtype_to_group.get(subtype, subtype[:2]),
                "subtype_code": subtype, "capability_name_vi": cap_name or std_code,
                "test_method_vi": test_method, "standard_code": std_code,
                "standard_code_norm": _norm_standard_code(std_code),
                "source_sheet_name": ws.title, "source_row_num": row_idx,
            }
        )
    return rows_out


def _collect_workbook_data(wb: Any) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, str]]:
    subtype_to_group: dict[str, str] = {}
    tn_ws = _find_sheet(wb, "ten nang luc")
    if tn_ws is not None:
        for row in tn_ws.iter_rows(min_row=2, values_only=True):
            for idx in range(0, len(row) - 1):
                code = _nfc(row[idx]).upper()
                if re.fullmatch(r"[A-ZĐ]{4}", code):
                    subtype_to_group[code] = code[:2]

    pdf_map: dict[str, str] = {}
    vb_ws = _find_sheet(wb, "vb di kem")
    certs, legal_refs = _parse_vb_di_kem_sheet(vb_ws) if vb_ws is not None else ({}, [])

    scopes: list[dict[str, Any]] = []
    agg_ws = _find_sheet(wb, "nang luc tong hop")
    if agg_ws is not None:
        scopes = _parse_scope_rows(agg_ws, subtype_to_group, pdf_map)

    for sname in wb.sheetnames:
        low = _ascii_fold(sname)
        if low in _SKIP_SCOPE_SHEETS or low == "nang luc tong hop":
            continue
        ws = wb[sname]
        sheet_scopes = _parse_scope_rows(ws, subtype_to_group, pdf_map)
        if not scopes:
            scopes.extend(sheet_scopes)
    return certs, legal_refs, scopes, pdf_map


def _upsert_certificates_and_refs(
    db: DualDatabaseAdapter,
    org_id: str,
    certs: dict[str, dict[str, Any]],
    legal_refs: list[dict[str, Any]],
    pdf_map: dict[str, str],
) -> dict[str, str]:
    now = _now_iso()
    cert_id_by_num: dict[str, str] = {}
    for cert_num, meta in certs.items():
        pdf_url = meta.get("attachment_pdf_url") or pdf_map.get(cert_num, "")
        val_status = _compute_validity_status(meta["expiry_date"], meta["is_perpetual"])
        cert_id = f"CRT-{hashlib.sha256(f'{org_id}:{cert_num}'.encode('utf-8')).hexdigest()[:10].upper()}"
        db.execute(
            """
            INSERT INTO capability_certificates (
                cert_id, org_id, cert_number, doc_type, registration_number,
                signed_date, validity_years, is_perpetual, expiry_date, validity_status,
                publish_status, attachment_pdf_url, drive_web_link, source_sheet_name,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PUBLISHED', ?, ?, ?, ?, ?)
            ON CONFLICT(org_id, cert_number) DO UPDATE SET
                doc_type = excluded.doc_type,
                registration_number = excluded.registration_number,
                signed_date = excluded.signed_date,
                validity_years = excluded.validity_years,
                is_perpetual = excluded.is_perpetual,
                expiry_date = excluded.expiry_date,
                validity_status = excluded.validity_status,
                attachment_pdf_url = CASE WHEN excluded.attachment_pdf_url != '' THEN excluded.attachment_pdf_url ELSE capability_certificates.attachment_pdf_url END,
                updated_at = excluded.updated_at
            """,
            (
                cert_id, org_id, cert_num, meta["doc_type"], meta["registration_number"],
                meta["signed_date"], meta["validity_years"], 1 if meta["is_perpetual"] else 0,
                meta["expiry_date"], val_status, pdf_url, pdf_url if "drive.google.com" in pdf_url else "",
                meta["source_sheet_name"], now, now,
            ),
        )
        row = db.fetchone("SELECT cert_id FROM capability_certificates WHERE org_id = ? AND cert_number = ?", (org_id, cert_num))
        if row is not None:
            cert_id_by_num[cert_num] = str(row[0])

    for ref in legal_refs:
        cid = cert_id_by_num.get(ref["cert_number"])
        if not cid:
            continue
        doc_no = ref["legal_doc_number"]
        ref_id = f"CLR-{hashlib.sha256(f'{cid}:{doc_no}'.encode('utf-8')).hexdigest()[:10].upper()}"
        db.execute(
            """
            INSERT INTO capability_certificate_legal_refs (
                ref_id, cert_id, legal_doc_number, legal_signed_date, legal_url, created_at
            ) VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(ref_id) DO UPDATE SET legal_url = excluded.legal_url
            """,
            (ref_id, cid, doc_no, ref["legal_signed_date"], ref["legal_url"], now),
        )
    return cert_id_by_num


def _resolve_cert_id(cert_id_by_num: dict[str, str], cert_number: str) -> str | None:
    if cert_number in cert_id_by_num:
        return cert_id_by_num[cert_number]
    alias = _CERT_ALIAS_MAP.get(cert_number)
    if alias and alias in cert_id_by_num:
        return cert_id_by_num[alias]
    return None


def import_issq_workbook_from_path(
    db: DualDatabaseAdapter,
    xlsx_path: Path | str,
    *,
    org_code: str = "ISSQ",
    principal: AuthPrincipal | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Import idempotent workbook năng lực 20 sheet (ISSQ/đối tác) vào DB + FTS5 + Knowledge Hub."""
    if principal is not None:
        assert_can_manage_capability_doc(principal, db)
    path = Path(xlsx_path)
    if not path.is_file():
        raise ValueError(f"Không tìm thấy tệp Excel: {path}")

    try:
        org_id = _resolve_org_id(db, org_code)
    except Exception:
        if not dry_run:
            raise
        org_id = f"ORG-{_nfc(org_code).upper()}"
    wb = load_workbook(str(path), data_only=True)
    try:
        certs, legal_refs, scopes, pdf_map = _collect_workbook_data(wb)
        sheet_count = len(wb.sheetnames)
    finally:
        wb.close()

    if dry_run:
        return {
            "ok": True, "dry_run": True, "org_id": org_id, "sheet_count": sheet_count,
            "certificates_parsed": len(certs), "legal_refs_parsed": len(legal_refs), "scopes_parsed": len(scopes),
        }

    cert_id_by_num = _upsert_certificates_and_refs(db, org_id, certs, legal_refs, pdf_map)
    now = _now_iso()
    for sc in scopes:
        cert_id = _resolve_cert_id(cert_id_by_num, sc["cert_number"])
        uid_src = f"{org_id}:{sc['cert_number']}:{sc['subtype_code']}:{sc['capability_name_vi']}:{sc['standard_code']}"
        scope_uid = f"SCP-{hashlib.sha256(uid_src.encode('utf-8')).hexdigest()[:14].upper()}"
        search_ascii = _ascii_fold(
            " ".join([sc["cert_number"], sc["subtype_code"], sc["capability_name_vi"], sc["test_method_vi"], sc["standard_code"]])
        )
        db.execute(
            """
            INSERT INTO capability_scopes (
                scope_uid, org_id, cert_id, cert_number, group_code, subtype_code,
                capability_name_vi, test_method_vi, standard_code, standard_code_norm,
                search_text_ascii, source_sheet_name, source_row_num, is_active, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            ON CONFLICT(scope_uid) DO UPDATE SET
                cert_id = excluded.cert_id,
                test_method_vi = excluded.test_method_vi,
                search_text_ascii = excluded.search_text_ascii,
                updated_at = excluded.updated_at
            """,
            (
                scope_uid, org_id, cert_id, sc["cert_number"], sc["group_code"], sc["subtype_code"],
                sc["capability_name_vi"], sc["test_method_vi"], sc["standard_code"], sc["standard_code_norm"],
                search_ascii, sc["source_sheet_name"], sc["source_row_num"], now, now,
            ),
        )

    cataloged = 0
    if principal is not None:
        for cert_num, meta in certs.items():
            pdf_url = meta.get("attachment_pdf_url") or pdf_map.get(cert_num, "")
            val_st = _compute_validity_status(meta["expiry_date"], meta["is_perpetual"])
            doc_id = f"CAP-{hashlib.sha256(f'{org_id}:{cert_num}'.encode('utf-8')).hexdigest()[:12].upper()}"
            upsert_knowledge_doc(
                db, principal, doc_id=doc_id, doc_code=cert_num,
                title=f"Văn bản năng lực {org_code.upper()} — {cert_num}",
                category="CAPABILITY", rag_bucket="kb_conformity_regulations",
                summary_vi=f"{meta['doc_type']} số {cert_num} của {org_code.upper()} (hiệu lực đến: {'Vĩnh viễn' if meta['is_perpetual'] else (meta['expiry_date'] or 'chưa rõ')}).",
                drive_web_link=pdf_url if pdf_url.startswith("http") else "",
                issuer_org=org_code.upper(), effective_date=meta["signed_date"],
                expiry_date=meta["expiry_date"], validity_status=val_st,
                publish_status="PUBLISHED", visibility_scope="GENERAL",
            )
            cataloged += 1

    return {
        "ok": True, "dry_run": False, "org_id": org_id, "sheet_count": sheet_count,
        "certificates_imported": len(cert_id_by_num), "legal_refs_imported": len(legal_refs),
        "scopes_imported": len(scopes), "catalog_docs_mirrored": cataloged,
    }


def search_capabilities_for_principal(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    query: str,
    *,
    org_code: str = "",
    subtype_code: str = "",
    include_expired: bool = False,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Tra cứu năng lực đa tổ chức qua FTS5 và lọc cứng bằng `can_access_capability_doc`."""
    if principal is None:
        return []
    safe_limit = max(1, min(100, int(limit or 20)))
    raw = search_capability_scopes_fts(
        db, query, org_code=org_code, subtype_code=subtype_code,
        include_expired=include_expired, limit=safe_limit * 2,
    )
    cert_cache: dict[str, dict[str, Any]] = {}
    allowed: list[dict[str, Any]] = []
    for item in raw:
        cid = item.get("cert_id") or ""
        if cid:
            if cid not in cert_cache:
                crow = db.fetchone("SELECT cert_id, publish_status FROM capability_certificates WHERE cert_id = ?", (cid,))
                cert_cache[cid] = {"cert_id": cid, "publish_status": str(crow[1]) if crow else "PUBLISHED"}
            cert_meta = cert_cache[cid]
        else:
            cert_meta = {"cert_id": "*", "publish_status": "PUBLISHED"}
        if can_access_capability_doc(principal, cert_meta, db):
            allowed.append(item)
            if len(allowed) >= safe_limit:
                break
    return allowed
