"""Multi-Org Capability Registry & Fast FTS5 Subsystem (Contract Lock).

Built cleanly on top of Migration ``003`` (``src/knowledge/schema_migrations.py``).
Reuses the existing ``capability_scopes`` base table and ``capability_scopes_fts``
SQLite FTS5 virtual table + sync triggers without creating conflicting FTS5 tables.

Mapping note:
    ``capability_items_fts`` (conceptual/API name) -> ``capability_scopes_fts``
    (actual SQLite FTS5 virtual table managed by Migration 003).
"""

from __future__ import annotations

from datetime import date, datetime, timezone
import hashlib
import json
import logging
import re
import time
from typing import Any
import unicodedata
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator

from src.core.enterprise_rbac import (
    assert_can_manage_capability_doc,
    can_access_capability_doc,
)
from src.core.user_auth import AuthPrincipal
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.schema_migrations import upgrade_enterprise_schema

logger = logging.getLogger("iso_agent.crm_capability")

CAPABILITY_FTS_TABLE = "capability_scopes_fts"
CAPABILITY_ITEMS_FTS_ALIAS = "capability_items_fts"
CAPABILITY_FTS_TABLE_MAPPING: dict[str, str] = {
    "capability_items_fts": "capability_scopes_fts",
    "capability_items": "capability_scopes",
}

VALID_ORG_TYPES: frozenset[str] = frozenset(
    {
        "CERT_BODY",
        "CERT_ONLY",
        "TESTING_LAB",
        "INSPECTION_BODY",
        "CALIBRATION_BODY",
        "TRAINING_CONSULTING",
        "PARTNER",
    }
)
VALID_PUBLISH_STATUSES: frozenset[str] = frozenset({"DRAFT", "PUBLISHED", "ARCHIVED"})
VALID_VALIDITY_STATUSES: frozenset[str] = frozenset(
    {"ACTIVE", "EXPIRING_SOON", "EXPIRED", "SUSPENDED", "REVOKED"}
)
INACTIVE_VALIDITY_STATUSES: frozenset[str] = frozenset({"EXPIRED", "SUSPENDED", "REVOKED"})

DEFAULT_CAPABILITY_GROUPS: tuple[dict[str, Any], ...] = (
    {"group_code": "CN", "group_name_vi": "Chứng nhận phù hợp", "activity_group": "CERTIFICATION", "sort_order": 1},
    {"group_code": "GĐ", "group_name_vi": "Giám định", "activity_group": "TESTING", "sort_order": 2},
    {"group_code": "KĐ", "group_name_vi": "Kiểm định", "activity_group": "TESTING", "sort_order": 3},
    {"group_code": "TN", "group_name_vi": "Thử nghiệm", "activity_group": "TESTING", "sort_order": 4},
    {"group_code": "ĐT", "group_name_vi": "Tư vấn, đào tạo", "activity_group": "TRAINING", "sort_order": 5},
    {
        "group_code": "HG",
        "group_name_vi": "Tư vấn, hỗ trợ quản lý và xử lý hàng giả, hàng nhái",
        "activity_group": "CONSULTING",
        "sort_order": 6,
    },
    {"group_code": "CNPH", "group_name_vi": "Chứng nhận phù hợp (CNPH)", "activity_group": "CERTIFICATION", "sort_order": 7},
    {"group_code": "TV", "group_name_vi": "Tư vấn", "activity_group": "CONSULTING", "sort_order": 8},
)


# ---------------------------------------------------------------------------
# Exported normalization, validation & FTS5 helpers
# ---------------------------------------------------------------------------


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def normalize_nfc(raw: Any) -> str:
    """Normalize arbitrary input to stripped Unicode NFC text."""
    return unicodedata.normalize("NFC", str(raw if raw is not None else "").strip())


def ascii_fold(raw: Any) -> str:
    """Fold Vietnamese diacritics (including đ/Đ) into lowercase ASCII tokens."""
    text = normalize_nfc(raw).replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", text)
    plain = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", plain).strip().lower()


def normalize_standard_code(raw: str) -> str:
    """Normalize standard codes (TCVN, QCVN, ISO, IEC) to uppercase alphanumeric."""
    return re.sub(r"[^A-Z0-9]+", "", ascii_fold(raw).upper())


def parse_date_iso(raw: Any) -> str:
    """Parse common date inputs into ISO YYYY-MM-DD, or empty string if blank/unparseable."""
    if raw is None or raw == "":
        return ""
    if isinstance(raw, datetime):
        return raw.date().isoformat()
    if isinstance(raw, date):
        return raw.isoformat()
    txt = normalize_nfc(raw)
    if not txt:
        return ""
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%m/%d/%Y"):
        try:
            return datetime.strptime(txt, fmt).date().isoformat()
        except ValueError:
            continue
    if re.match(r"^\d{4}-\d{2}-\d{2}", txt):
        try:
            return date.fromisoformat(txt[:10]).isoformat()
        except ValueError:
            return ""
    return ""


def validate_safe_url(raw: str) -> str:
    """Allow empty string or http(s) URLs only; reject javascript:, data:, etc."""
    cleaned = normalize_nfc(raw)
    if not cleaned:
        return ""
    if any(ch in cleaned for ch in ("\r", "\n", "\x00")):
        raise ValueError("URL không hợp lệ: chứa ký tự điều khiển.")
    parsed = urlsplit(cleaned)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError(f"URL chỉ được phép dùng giao thức http:// hoặc https://: {cleaned!r}")
    return cleaned


def sanitize_fts5_query(raw: str) -> str:
    """Extract Unicode tokens and quote each token for syntax-safe FTS5 MATCH queries."""
    nfc = normalize_nfc(raw)
    if not nfc:
        return ""
    tokens = [tok for tok in re.findall(r"[^\W_]+", nfc, flags=re.UNICODE) if tok]
    if not tokens:
        return ""
    return " AND ".join(f'"{tok}"' for tok in tokens)


def compute_certificate_validity_status(
    expiry_date: Any,
    is_perpetual: bool = False,
    explicit_status: str = "",
    *,
    expiring_soon_days: int = 60,
    today: date | None = None,
) -> tuple[str, int | None]:
    """Compute certificate (validity_status, days_until_expiry) deterministically.

    Preserves explicit ``SUSPENDED`` / ``REVOKED`` status while still computing
    ``days_until_expiry`` when an expiry date is present.
    """
    explicit = normalize_nfc(explicit_status).upper()
    exp_iso = parse_date_iso(expiry_date)
    ref_day = today or datetime.now(timezone.utc).date()

    delta_days: int | None = None
    if not is_perpetual and exp_iso:
        try:
            delta_days = (date.fromisoformat(exp_iso[:10]) - ref_day).days
        except ValueError:
            delta_days = None

    if explicit in {"SUSPENDED", "REVOKED"}:
        return explicit, delta_days
    if is_perpetual or delta_days is None:
        return "ACTIVE", None
    if delta_days < 0:
        return "EXPIRED", delta_days
    if delta_days <= max(0, int(expiring_soon_days)):
        return "EXPIRING_SOON", delta_days
    return "ACTIVE", delta_days


# ---------------------------------------------------------------------------
# Schema & FTS5 lifecycle helpers
# ---------------------------------------------------------------------------


def ensure_registry_ready(db: DualDatabaseAdapter) -> None:
    """Run Migration 003 idempotently and ensure all 7+1 capability_groups exist."""
    upgrade_enterprise_schema(db, seed_defaults=True)
    with db.connect() as conn:
        cur = conn.cursor()
        for grp in DEFAULT_CAPABILITY_GROUPS:
            cur.execute(
                db._adapt_sql(
                    """
                    INSERT INTO capability_groups (group_code, group_name_vi, activity_group, sort_order)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(group_code) DO NOTHING
                    """
                ),
                (grp["group_code"], grp["group_name_vi"], grp["activity_group"], grp["sort_order"]),
            )


def sync_capability_fts(db: DualDatabaseAdapter) -> dict[str, int]:
    """Rebuild and verify ``capability_scopes_fts`` sync against ``capability_scopes``."""
    with db.connect() as conn:
        cur = conn.cursor()
        if not db.is_postgres:
            cur.execute("INSERT INTO capability_scopes_fts(capability_scopes_fts) VALUES('rebuild')")
        base_cnt = int((cur.execute("SELECT COUNT(*) FROM capability_scopes").fetchone() or (0,))[0] or 0)
        if db.is_postgres:
            return {"base_count": base_cnt, "fts_count": base_cnt, "in_sync": 1, "rebuilt": 0}
        fts_cnt = int((cur.execute("SELECT COUNT(*) FROM capability_scopes_fts").fetchone() or (0,))[0] or 0)
        return {
            "base_count": base_cnt,
            "fts_count": fts_cnt,
            "in_sync": 1 if base_cnt == fts_cnt else 0,
            "rebuilt": 1,
        }


# ---------------------------------------------------------------------------
# Pydantic v2 contract models (no min_length/max_length on list[...] fields)
# ---------------------------------------------------------------------------


class ProviderOrgCreate(BaseModel):
    org_code: str
    org_name: str
    org_type: str = "CERT_BODY"
    is_priority: bool = False
    priority_rank: int = 100
    tax_code: str = ""
    website_url: str = ""
    drive_folder_id: str = ""
    is_active: bool = True
    metadata_json: dict[str, Any] | str = Field(default_factory=dict)


class ProviderOrgUpdate(BaseModel):
    org_name: str | None = None
    org_type: str | None = None
    is_priority: bool | None = None
    priority_rank: int | None = None
    tax_code: str | None = None
    website_url: str | None = None
    drive_folder_id: str | None = None
    is_active: bool | None = None
    metadata_json: dict[str, Any] | str | None = None


class ProviderOrgRecord(BaseModel):
    org_id: str
    org_code: str
    org_name: str
    org_type: str = "CERT_BODY"
    is_priority: bool = False
    priority_rank: int = 100
    tax_code: str = ""
    website_url: str = ""
    drive_folder_id: str = ""
    is_active: bool = True
    metadata_json: str = "{}"
    created_at: str = ""
    updated_at: str = ""


class CapabilityGroupRecord(BaseModel):
    group_code: str
    group_name_vi: str
    activity_group: str
    sort_order: int = 0


class CapabilityLegalRefRecord(BaseModel):
    ref_id: str
    cert_id: str
    legal_doc_number: str
    legal_signed_date: str = ""
    legal_url: str = ""
    linked_legal_doc_code: str = ""
    created_at: str = ""


class CapabilityCertificateCreate(BaseModel):
    org_code: str = ""
    org_id: str = ""
    cert_number: str
    doc_type: str = "Giấy chứng nhận"
    registration_number: str = ""
    issuing_authority: str = ""
    signed_date: str = ""
    validity_years: float | None = None
    is_perpetual: bool = False
    expiry_date: str = ""
    validity_status: str = ""
    publish_status: str = "PUBLISHED"
    attachment_pdf_url: str = ""
    drive_file_id: str = ""
    drive_web_link: str = ""
    source_sheet_name: str = ""
    notes_vi: str = ""

    @model_validator(mode="after")
    def _require_org_identifier(self) -> CapabilityCertificateCreate:
        if not normalize_nfc(self.org_code) and not normalize_nfc(self.org_id):
            raise ValueError("Phải cung cấp org_code hoặc org_id.")
        return self


class CapabilityCertificateUpdate(BaseModel):
    cert_number: str | None = None
    doc_type: str | None = None
    registration_number: str | None = None
    issuing_authority: str | None = None
    signed_date: str | None = None
    validity_years: float | None = None
    is_perpetual: bool | None = None
    expiry_date: str | None = None
    validity_status: str | None = None
    publish_status: str | None = None
    attachment_pdf_url: str | None = None
    drive_file_id: str | None = None
    drive_web_link: str | None = None
    source_sheet_name: str | None = None
    notes_vi: str | None = None


class CapabilityCertificateDriveLinkUpdate(BaseModel):
    drive_file_id: str = ""
    drive_web_link: str = ""
    attachment_pdf_url: str = ""


class CapabilityCertificateRecord(BaseModel):
    cert_id: str
    org_id: str
    org_code: str = ""
    org_name: str = ""
    cert_number: str
    doc_type: str = "Giấy chứng nhận"
    registration_number: str = ""
    issuing_authority: str = ""
    signed_date: str = ""
    validity_years: float | None = None
    is_perpetual: bool = False
    expiry_date: str = ""
    validity_status: str = "ACTIVE"
    days_until_expiry: int | None = None
    publish_status: str = "PUBLISHED"
    attachment_pdf_url: str = ""
    drive_file_id: str = ""
    drive_web_link: str = ""
    source_sheet_name: str = ""
    notes_vi: str = ""
    legal_refs: list[CapabilityLegalRefRecord] = Field(default_factory=list)
    created_at: str = ""
    updated_at: str = ""


class CapabilityItemCreate(BaseModel):
    scope_uid: str = ""
    org_code: str = ""
    org_id: str = ""
    cert_id: str | None = None
    cert_number: str = ""
    group_code: str = ""
    subtype_code: str = ""
    capability_name_vi: str
    test_method_vi: str = ""
    standard_code: str = ""
    iaf_ea_code: str = ""
    hs_code_hint: str = ""
    source_sheet_name: str = ""
    source_row_num: int = 0
    is_active: bool = True

    @model_validator(mode="after")
    def _require_org_identifier(self) -> CapabilityItemCreate:
        if not normalize_nfc(self.org_code) and not normalize_nfc(self.org_id):
            raise ValueError("Phải cung cấp org_code hoặc org_id.")
        return self


class CapabilityItemRecord(BaseModel):
    id: int | None = None
    scope_uid: str
    org_id: str
    org_code: str = ""
    org_name: str = ""
    cert_id: str | None = None
    cert_number: str = ""
    group_code: str = ""
    subtype_code: str = ""
    capability_name_vi: str
    test_method_vi: str = ""
    standard_code: str = ""
    standard_code_norm: str = ""
    iaf_ea_code: str = ""
    hs_code_hint: str = ""
    search_text_ascii: str = ""
    source_sheet_name: str = ""
    source_row_num: int = 0
    is_active: bool = True
    created_at: str = ""
    updated_at: str = ""


class CapabilitySearchQuery(BaseModel):
    query: str = ""
    org_code: str = ""
    group_code: str = ""
    subtype_code: str = ""
    product_or_domain: str = ""
    test_parameter: str = ""
    standard_code: str = ""
    iaf_code: str = ""
    hs_code: str = ""
    only_active: bool = True
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0)


class CapabilitySearchHit(BaseModel):
    scope_uid: str
    org_id: str
    org_code: str
    org_name: str
    is_priority: bool = False
    priority_rank: int = 100
    cert_id: str = ""
    cert_number: str = ""
    group_code: str = ""
    subtype_code: str = ""
    capability_name_vi: str
    test_method_vi: str = ""
    standard_code: str = ""
    standard_code_norm: str = ""
    iaf_ea_code: str = ""
    hs_code_hint: str = ""
    validity_status: str = "ACTIVE"
    days_until_expiry: int | None = None
    expiry_date: str = ""
    is_perpetual: bool = False
    publish_status: str = "PUBLISHED"
    drive_file_id: str = ""
    drive_web_link: str = ""
    attachment_pdf_url: str = ""


class CapabilitySearchResponse(BaseModel):
    query: str = ""
    total: int = 0
    elapsed_ms: float = 0.0
    items: list[CapabilitySearchHit] = Field(default_factory=list)


class CapabilityImportIssue(BaseModel):
    severity: str = "WARNING"
    sheet_name: str = ""
    row_num: int = 0
    field_name: str = ""
    message: str
    raw_value: str = ""


class CapabilityImportReport(BaseModel):
    ok: bool = True
    dry_run: bool = False
    org_code: str = ""
    org_id: str = ""
    source_file: str = ""
    sheet_count: int = 0
    certificates_imported: int = 0
    legal_refs_imported: int = 0
    items_imported: int = 0
    catalog_docs_mirrored: int = 0
    elapsed_ms: float = 0.0
    issues: list[CapabilityImportIssue] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Internal helpers (kept modular for shallow nesting & low CC)
# ---------------------------------------------------------------------------


def _s(val: Any, default: str = "") -> str:
    return str(val) if val not in (None, "") else default


def _pick_nfc(val: str | None, existing: Any) -> str:
    return normalize_nfc(val) if val is not None else _s(existing)


def _pick_url(val: str | None, existing: Any) -> str:
    return validate_safe_url(val) if val is not None else _s(existing)


def _pick_bool_int(val: bool | None, existing: Any) -> int:
    chosen = val if val is not None else bool(existing)
    return 1 if chosen else 0


def _assert_admin(principal: AuthPrincipal | None) -> None:
    if principal is None or not principal.is_admin:
        raise PermissionError("Chỉ Admin mới có quyền quản trị danh mục tổ chức.")


def _serialize_metadata_json(raw: dict[str, Any] | str | None) -> str:
    if raw is None:
        return "{}"
    if isinstance(raw, str):
        cleaned = raw.strip()
        return cleaned if cleaned else "{}"
    return json.dumps(raw, ensure_ascii=False)


def _row_to_org_record(row: tuple[Any, ...]) -> ProviderOrgRecord:
    return ProviderOrgRecord(
        org_id=str(row[0]),
        org_code=str(row[1]),
        org_name=str(row[2]),
        org_type=_s(row[3], "CERT_BODY"),
        is_priority=bool(row[4]),
        priority_rank=int(row[5]) if row[5] is not None else 100,
        tax_code=_s(row[6]),
        website_url=_s(row[7]),
        drive_folder_id=_s(row[8]),
        is_active=bool(row[9]),
        metadata_json=_s(row[10], "{}"),
        created_at=_s(row[11]),
        updated_at=_s(row[12]),
    )


def _row_to_cert_record(
    row: tuple[Any, ...],
    legal_refs: list[CapabilityLegalRefRecord] | None = None,
    *,
    today: date | None = None,
) -> CapabilityCertificateRecord:
    is_perp = bool(row[8])
    exp_date = _s(row[9])
    stored_status = _s(row[10], "ACTIVE")
    dyn_status, days_until = compute_certificate_validity_status(
        exp_date, is_perp, stored_status, today=today
    )
    return CapabilityCertificateRecord(
        cert_id=str(row[0]),
        org_id=str(row[1]),
        cert_number=str(row[2]),
        doc_type=_s(row[3], "Giấy chứng nhận"),
        registration_number=_s(row[4]),
        issuing_authority=_s(row[5]),
        signed_date=_s(row[6]),
        validity_years=float(row[7]) if row[7] is not None else None,
        is_perpetual=is_perp,
        expiry_date=exp_date,
        validity_status=dyn_status,
        days_until_expiry=days_until,
        publish_status=_s(row[11], "PUBLISHED"),
        attachment_pdf_url=_s(row[12]),
        drive_file_id=_s(row[13]),
        drive_web_link=_s(row[14]),
        source_sheet_name=_s(row[15]),
        notes_vi=_s(row[16]),
        created_at=_s(row[17]),
        updated_at=_s(row[18]),
        org_code=_s(row[19]),
        org_name=_s(row[20]),
        legal_refs=list(legal_refs) if legal_refs else [],
    )


def _row_to_item_record(row: tuple[Any, ...]) -> CapabilityItemRecord:
    return CapabilityItemRecord(
        id=int(row[0]) if row[0] is not None else None,
        scope_uid=str(row[1]),
        org_id=str(row[2]),
        cert_id=str(row[3]) if row[3] else None,
        cert_number=_s(row[4]),
        group_code=_s(row[5]),
        subtype_code=_s(row[6]),
        capability_name_vi=_s(row[7]),
        test_method_vi=_s(row[8]),
        standard_code=_s(row[9]),
        standard_code_norm=_s(row[10]),
        iaf_ea_code=_s(row[11]),
        hs_code_hint=_s(row[12]),
        search_text_ascii=_s(row[13]),
        source_sheet_name=_s(row[14]),
        source_row_num=int(row[15]) if row[15] is not None else 0,
        is_active=bool(row[16]),
        created_at=_s(row[17]),
        updated_at=_s(row[18]),
        org_code=_s(row[19]),
        org_name=_s(row[20]),
    )


def _resolve_org_id(db: DualDatabaseAdapter, *, org_code: str = "", org_id: str = "") -> str:
    candidate = normalize_nfc(org_code or org_id).upper()
    if not candidate:
        raise ValueError("Phải cung cấp org_code hoặc org_id.")
    row = db.fetchone(
        "SELECT org_id FROM provider_organizations WHERE UPPER(org_code) = ? OR UPPER(org_id) = ? LIMIT 1",
        (candidate, candidate),
    )
    if row is None:
        raise ValueError(f"Không tìm thấy tổ chức '{org_code or org_id}' trong provider_organizations.")
    return str(row[0])


def _fetch_legal_refs_map(
    db: DualDatabaseAdapter,
    cert_ids: list[str],
) -> dict[str, list[CapabilityLegalRefRecord]]:
    if not cert_ids:
        return {}
    placeholders = ", ".join("?" for _ in cert_ids)
    rows = db.fetchall(
        f"""
        SELECT ref_id, cert_id, legal_doc_number, legal_signed_date,
               legal_url, linked_legal_doc_code, created_at
        FROM capability_certificate_legal_refs
        WHERE cert_id IN ({placeholders})
        ORDER BY created_at ASC, ref_id ASC
        """,
        tuple(cert_ids),
    )
    grouped: dict[str, list[CapabilityLegalRefRecord]] = {}
    for row in rows:
        cid = str(row[1])
        grouped.setdefault(cid, []).append(
            CapabilityLegalRefRecord(
                ref_id=str(row[0]),
                cert_id=cid,
                legal_doc_number=str(row[2]),
                legal_signed_date=str(row[3] or ""),
                legal_url=str(row[4] or ""),
                linked_legal_doc_code=str(row[5] or ""),
                created_at=str(row[6] or ""),
            )
        )
    return grouped


def _append_token_like_filters(
    where: list[str],
    params: list[Any],
    raw_text: str,
    columns: tuple[str, ...],
) -> None:
    folded = ascii_fold(raw_text)
    if not folded:
        return
    for tok in folded.split():
        pat = f"%{tok}%"
        or_expr = " OR ".join(f"LOWER({col}) LIKE ?" for col in columns)
        where.append(f"({or_expr})")
        params.extend([pat] * len(columns))


def _build_search_filters(
    query: CapabilitySearchQuery,
    *,
    is_postgres: bool,
) -> tuple[list[str], list[Any], bool]:
    """Build SQL WHERE clauses and params for multi-dimensional capability search."""
    where: list[str] = []
    params: list[Any] = []
    use_fts_join = False

    raw_q = normalize_nfc(query.query)
    if raw_q:
        if is_postgres:
            _append_token_like_filters(
                where,
                params,
                raw_q,
                ("cs.capability_name_vi", "cs.test_method_vi", "cs.standard_code", "cs.search_text_ascii"),
            )
        else:
            match_expr = sanitize_fts5_query(raw_q)
            if not match_expr:
                return ["1 = 0"], [], False
            use_fts_join = True
            where.append(f"{CAPABILITY_FTS_TABLE} MATCH ?")
            params.append(match_expr)

    if query.only_active:
        where.extend(
            [
                "cs.is_active = 1",
                "po.is_active = 1",
                "(cc.validity_status IS NULL OR cc.validity_status NOT IN ('EXPIRED', 'SUSPENDED', 'REVOKED'))",
            ]
        )

    exact_upper_filters = (
        (query.org_code, "(UPPER(po.org_code) = ? OR UPPER(po.org_id) = ?)", 2),
        (query.group_code, "UPPER(cs.group_code) = ?", 1),
        (query.subtype_code, "UPPER(cs.subtype_code) = ?", 1),
    )
    for raw_val, clause, repeat in exact_upper_filters:
        clean = normalize_nfc(raw_val).upper()
        if clean:
            where.append(clause)
            params.extend([clean] * repeat)

    if normalize_nfc(query.standard_code):
        std_norm = normalize_standard_code(query.standard_code)
        if std_norm:
            where.append("cs.standard_code_norm LIKE ?")
            params.append(f"%{std_norm}%")
        else:
            where.append("LOWER(cs.standard_code) LIKE ?")
            params.append(f"%{normalize_nfc(query.standard_code).lower()}%")

    for raw_code, col in ((query.iaf_code, "cs.iaf_ea_code"), (query.hs_code, "cs.hs_code_hint")):
        clean_code = normalize_nfc(raw_code).upper()
        if clean_code:
            where.append(f"(UPPER({col}) = ? OR UPPER({col}) LIKE ?)")
            params.extend([clean_code, f"%{clean_code}%"])

    _append_token_like_filters(where, params, query.product_or_domain, ("cs.search_text_ascii",))
    _append_token_like_filters(where, params, query.test_parameter, ("cs.test_method_vi", "cs.search_text_ascii"))
    return where, params, use_fts_join


def _row_to_search_hit(row: tuple[Any, ...], dyn_status: str, days_until: int | None) -> CapabilitySearchHit:
    return CapabilitySearchHit(
        scope_uid=str(row[0]),
        org_id=str(row[1]),
        org_code=_s(row[2]),
        org_name=_s(row[3]),
        is_priority=bool(row[4]),
        priority_rank=int(row[5]) if row[5] is not None else 100,
        cert_id=_s(row[6]),
        cert_number=_s(row[7]),
        group_code=_s(row[8]),
        subtype_code=_s(row[9]),
        capability_name_vi=_s(row[10]),
        test_method_vi=_s(row[11]),
        standard_code=_s(row[12]),
        standard_code_norm=_s(row[13]),
        iaf_ea_code=_s(row[14]),
        hs_code_hint=_s(row[15]),
        validity_status=dyn_status,
        days_until_expiry=days_until,
        expiry_date=_s(row[17]),
        is_perpetual=bool(row[18]),
        publish_status=_s(row[19], "PUBLISHED"),
        drive_file_id=_s(row[20]),
        drive_web_link=_s(row[21]),
        attachment_pdf_url=_s(row[22]),
    )


# ---------------------------------------------------------------------------
# Service Class
# ---------------------------------------------------------------------------


_CERT_SELECT_SQL = """
SELECT cc.cert_id, cc.org_id, cc.cert_number, cc.doc_type, cc.registration_number,
       cc.issuing_authority, cc.signed_date, cc.validity_years, cc.is_perpetual,
       cc.expiry_date, cc.validity_status, cc.publish_status, cc.attachment_pdf_url,
       cc.drive_file_id, cc.drive_web_link, cc.source_sheet_name, cc.notes_vi,
       cc.created_at, cc.updated_at, po.org_code, po.org_name
FROM capability_certificates cc
JOIN provider_organizations po ON po.org_id = cc.org_id
""".strip()

_ORG_SELECT_SQL = """
SELECT org_id, org_code, org_name, org_type, is_priority, priority_rank,
       tax_code, website_url, drive_folder_id, is_active, metadata_json,
       created_at, updated_at
FROM provider_organizations
""".strip()

_ITEM_SELECT_SQL = """
SELECT cs.id, cs.scope_uid, cs.org_id, cs.cert_id, cs.cert_number,
       cs.group_code, cs.subtype_code, cs.capability_name_vi, cs.test_method_vi,
       cs.standard_code, cs.standard_code_norm, cs.iaf_ea_code, cs.hs_code_hint,
       cs.search_text_ascii, cs.source_sheet_name, cs.source_row_num, cs.is_active,
       cs.created_at, cs.updated_at, po.org_code, po.org_name
FROM capability_scopes cs
JOIN provider_organizations po ON po.org_id = cs.org_id
""".strip()


class CapabilityRegistryService:
    """Service layer for multi-org capability registry, certificates, and fast FTS5 search."""

    def __init__(self, db: DualDatabaseAdapter) -> None:
        self.db = db

    # ---- Organizations ----------------------------------------------------

    def list_organizations(self, active_only: bool = True) -> list[ProviderOrgRecord]:
        where = "WHERE is_active = 1" if active_only else ""
        rows = self.db.fetchall(
            f"{_ORG_SELECT_SQL} {where} ORDER BY is_priority DESC, priority_rank ASC, org_code ASC"
        )
        return [_row_to_org_record(r) for r in rows]

    def get_organization(self, org_code: str) -> ProviderOrgRecord | None:
        clean = normalize_nfc(org_code).upper()
        if not clean:
            return None
        row = self.db.fetchone(
            f"{_ORG_SELECT_SQL} WHERE UPPER(org_code) = ? OR UPPER(org_id) = ? LIMIT 1",
            (clean, clean),
        )
        return _row_to_org_record(row) if row is not None else None

    def create_or_update_organization(
        self,
        principal: AuthPrincipal | None,
        payload: ProviderOrgCreate,
    ) -> ProviderOrgRecord:
        _assert_admin(principal)
        code = normalize_nfc(payload.org_code).upper()
        name = normalize_nfc(payload.org_name)
        if not code or not name:
            raise ValueError("org_code và org_name không được để trống.")
        org_type = normalize_nfc(payload.org_type).upper() or "CERT_BODY"
        if org_type not in VALID_ORG_TYPES:
            raise ValueError(f"org_type không hợp lệ: {payload.org_type!r}")
        website = validate_safe_url(payload.website_url)
        org_id = f"ORG-{re.sub(r'[^A-Z0-9]+', '_', code).strip('_') or 'CUSTOM'}"
        now = _now_iso()
        meta_str = _serialize_metadata_json(payload.metadata_json)

        self.db.execute(
            """
            INSERT INTO provider_organizations (
                org_id, org_code, org_name, org_type, is_priority, priority_rank,
                tax_code, website_url, drive_folder_id, is_active, metadata_json,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(org_code) DO UPDATE SET
                org_name = excluded.org_name,
                org_type = excluded.org_type,
                is_priority = excluded.is_priority,
                priority_rank = excluded.priority_rank,
                tax_code = excluded.tax_code,
                website_url = excluded.website_url,
                drive_folder_id = excluded.drive_folder_id,
                is_active = excluded.is_active,
                metadata_json = excluded.metadata_json,
                updated_at = excluded.updated_at
            """,
            (
                org_id,
                code,
                name,
                org_type,
                1 if payload.is_priority else 0,
                int(payload.priority_rank),
                normalize_nfc(payload.tax_code),
                website,
                normalize_nfc(payload.drive_folder_id),
                1 if payload.is_active else 0,
                meta_str,
                now,
                now,
            ),
        )
        record = self.get_organization(code)
        if record is None:
            raise RuntimeError("Không thể đọc lại tổ chức vừa lưu.")
        return record

    def update_organization(
        self,
        principal: AuthPrincipal | None,
        org_code: str,
        payload: ProviderOrgUpdate,
    ) -> ProviderOrgRecord:
        _assert_admin(principal)
        existing = self.get_organization(org_code)
        if existing is None:
            raise ValueError(f"Không tìm thấy tổ chức: {org_code!r}")

        new_name = _pick_nfc(payload.org_name, existing.org_name)
        if not new_name:
            raise ValueError("org_name không được để trống.")
        new_type = _pick_nfc(payload.org_type, existing.org_type).upper()
        if new_type not in VALID_ORG_TYPES:
            raise ValueError(f"org_type không hợp lệ: {payload.org_type!r}")
        new_website = _pick_url(payload.website_url, existing.website_url)
        new_meta = (
            _serialize_metadata_json(payload.metadata_json)
            if payload.metadata_json is not None
            else existing.metadata_json
        )
        new_rank = int(payload.priority_rank) if payload.priority_rank is not None else existing.priority_rank
        self.db.execute(
            """
            UPDATE provider_organizations SET
                org_name = ?,
                org_type = ?,
                is_priority = ?,
                priority_rank = ?,
                tax_code = ?,
                website_url = ?,
                drive_folder_id = ?,
                is_active = ?,
                metadata_json = ?,
                updated_at = ?
            WHERE org_id = ?
            """,
            (
                new_name,
                new_type,
                _pick_bool_int(payload.is_priority, existing.is_priority),
                new_rank,
                _pick_nfc(payload.tax_code, existing.tax_code),
                new_website,
                _pick_nfc(payload.drive_folder_id, existing.drive_folder_id),
                _pick_bool_int(payload.is_active, existing.is_active),
                new_meta,
                _now_iso(),
                existing.org_id,
            ),
        )
        updated = self.get_organization(existing.org_id)
        if updated is None:
            raise RuntimeError("Không thể đọc lại tổ chức vừa cập nhật.")
        return updated

    def delete_organization(
        self,
        principal: AuthPrincipal | None,
        org_code: str,
        *,
        hard_delete: bool = False,
    ) -> bool:
        _assert_admin(principal)
        existing = self.get_organization(org_code)
        if existing is None:
            return False
        if not hard_delete:
            self.db.execute(
                "UPDATE provider_organizations SET is_active = 0, updated_at = ? WHERE org_id = ?",
                (_now_iso(), existing.org_id),
            )
            return True
        with self.db.connect() as conn:
            cur = conn.cursor()
            cur.execute(self.db._adapt_sql("DELETE FROM capability_scopes WHERE org_id = ?"), (existing.org_id,))
            cur.execute(
                self.db._adapt_sql(
                    "DELETE FROM capability_certificate_legal_refs "
                    "WHERE cert_id IN (SELECT cert_id FROM capability_certificates WHERE org_id = ?)"
                ),
                (existing.org_id,),
            )
            cur.execute(self.db._adapt_sql("DELETE FROM capability_certificates WHERE org_id = ?"), (existing.org_id,))
            cur.execute(self.db._adapt_sql("DELETE FROM provider_organizations WHERE org_id = ?"), (existing.org_id,))
        return True

    # ---- Groups -----------------------------------------------------------

    def list_capability_groups(self) -> list[CapabilityGroupRecord]:
        rows = self.db.fetchall(
            """
            SELECT group_code, group_name_vi, activity_group, sort_order
            FROM capability_groups
            ORDER BY sort_order ASC, group_code ASC
            """
        )
        return [
            CapabilityGroupRecord(
                group_code=str(r[0]),
                group_name_vi=str(r[1]),
                activity_group=str(r[2]),
                sort_order=int(r[3] or 0),
            )
            for r in rows
        ]

    # ---- Certificates -----------------------------------------------------

    def list_certificates(
        self,
        principal: AuthPrincipal | None,
        org_code: str = "",
        validity_status: str = "",
        only_active: bool = False,
    ) -> list[CapabilityCertificateRecord]:
        if principal is None:
            raise PermissionError("Từ chối truy cập danh sách văn bản năng lực: thiếu thông tin xác thực.")
        where: list[str] = []
        params: list[Any] = []
        clean_org = normalize_nfc(org_code).upper()
        if clean_org:
            where.append("(UPPER(po.org_code) = ? OR UPPER(po.org_id) = ?)")
            params.extend([clean_org, clean_org])
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""
        rows = self.db.fetchall(
            f"{_CERT_SELECT_SQL} {where_sql} ORDER BY po.is_priority DESC, po.priority_rank ASC, cc.cert_number ASC",
            tuple(params),
        )
        refs_map = _fetch_legal_refs_map(self.db, [str(r[0]) for r in rows])
        target_status = normalize_nfc(validity_status).upper()
        out: list[CapabilityCertificateRecord] = []
        for row in rows:
            cert_meta = {"cert_id": str(row[0]), "publish_status": str(row[11] or "PUBLISHED")}
            if not can_access_capability_doc(principal, cert_meta, self.db):
                continue
            rec = _row_to_cert_record(row, refs_map.get(str(row[0]), []))
            if only_active and rec.validity_status in INACTIVE_VALIDITY_STATUSES:
                continue
            if target_status and rec.validity_status != target_status:
                continue
            out.append(rec)
        return out

    def list_expiring_certificates(
        self,
        principal: AuthPrincipal | None,
        within_days: int = 60,
        org_code: str = "",
    ) -> list[CapabilityCertificateRecord]:
        if principal is None:
            raise PermissionError("Từ chối truy cập danh sách văn bản sắp hết hạn: thiếu thông tin xác thực.")
        window_days = max(0, int(within_days))
        certs = self.list_certificates(principal, org_code=org_code, only_active=False)
        expiring: list[CapabilityCertificateRecord] = []
        for cert in certs:
            dyn_status, days_until = compute_certificate_validity_status(
                cert.expiry_date,
                cert.is_perpetual,
                cert.validity_status,
                expiring_soon_days=window_days,
            )
            if dyn_status == "EXPIRING_SOON" and days_until is not None:
                expiring.append(cert.model_copy(update={"validity_status": dyn_status, "days_until_expiry": days_until}))
        expiring.sort(key=lambda c: (c.days_until_expiry if c.days_until_expiry is not None else 999999, c.cert_number))
        return expiring

    def get_certificate(
        self,
        principal: AuthPrincipal | None,
        cert_id: str,
    ) -> CapabilityCertificateRecord | None:
        if principal is None:
            raise PermissionError("Từ chối truy cập văn bản năng lực: thiếu thông tin xác thực.")
        clean_id = normalize_nfc(cert_id)
        if not clean_id:
            return None
        row = self.db.fetchone(f"{_CERT_SELECT_SQL} WHERE cc.cert_id = ? LIMIT 1", (clean_id,))
        if row is None:
            return None
        cert_meta = {"cert_id": str(row[0]), "publish_status": str(row[11] or "PUBLISHED")}
        if not can_access_capability_doc(principal, cert_meta, self.db):
            raise PermissionError("Bạn không có quyền truy cập văn bản năng lực này.")
        refs_map = _fetch_legal_refs_map(self.db, [str(row[0])])
        return _row_to_cert_record(row, refs_map.get(str(row[0]), []))

    def upsert_certificate(
        self,
        principal: AuthPrincipal | None,
        payload: CapabilityCertificateCreate,
    ) -> CapabilityCertificateRecord:
        assert_can_manage_capability_doc(principal, self.db)
        org_id = _resolve_org_id(self.db, org_code=payload.org_code, org_id=payload.org_id)
        cert_number = normalize_nfc(payload.cert_number)
        if not cert_number:
            raise ValueError("cert_number không được để trống.")
        pub_status = normalize_nfc(payload.publish_status).upper() or "PUBLISHED"
        if pub_status not in VALID_PUBLISH_STATUSES:
            raise ValueError(f"publish_status không hợp lệ: {payload.publish_status!r}")

        pdf_url = validate_safe_url(payload.attachment_pdf_url)
        drive_link = validate_safe_url(payload.drive_web_link)
        signed_iso = parse_date_iso(payload.signed_date)
        expiry_iso = "" if payload.is_perpetual else parse_date_iso(payload.expiry_date)
        val_status, _ = compute_certificate_validity_status(
            expiry_iso, payload.is_perpetual, payload.validity_status
        )
        cert_id = f"CRT-{hashlib.sha256(f'{org_id}:{cert_number}'.encode('utf-8')).hexdigest()[:10].upper()}"
        now = _now_iso()

        self.db.execute(
            """
            INSERT INTO capability_certificates (
                cert_id, org_id, cert_number, doc_type, registration_number,
                issuing_authority, signed_date, validity_years, is_perpetual,
                expiry_date, validity_status, publish_status, attachment_pdf_url,
                drive_file_id, drive_web_link, source_sheet_name, notes_vi,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(org_id, cert_number) DO UPDATE SET
                doc_type = excluded.doc_type,
                registration_number = excluded.registration_number,
                issuing_authority = excluded.issuing_authority,
                signed_date = excluded.signed_date,
                validity_years = excluded.validity_years,
                is_perpetual = excluded.is_perpetual,
                expiry_date = excluded.expiry_date,
                validity_status = excluded.validity_status,
                publish_status = excluded.publish_status,
                attachment_pdf_url = CASE WHEN excluded.attachment_pdf_url != '' THEN excluded.attachment_pdf_url ELSE capability_certificates.attachment_pdf_url END,
                drive_file_id = CASE WHEN excluded.drive_file_id != '' THEN excluded.drive_file_id ELSE capability_certificates.drive_file_id END,
                drive_web_link = CASE WHEN excluded.drive_web_link != '' THEN excluded.drive_web_link ELSE capability_certificates.drive_web_link END,
                source_sheet_name = CASE WHEN excluded.source_sheet_name != '' THEN excluded.source_sheet_name ELSE capability_certificates.source_sheet_name END,
                notes_vi = excluded.notes_vi,
                updated_at = excluded.updated_at
            """,
            (
                cert_id,
                org_id,
                cert_number,
                normalize_nfc(payload.doc_type) or "Giấy chứng nhận",
                normalize_nfc(payload.registration_number),
                normalize_nfc(payload.issuing_authority),
                signed_iso,
                payload.validity_years,
                1 if payload.is_perpetual else 0,
                expiry_iso,
                val_status,
                pub_status,
                pdf_url,
                normalize_nfc(payload.drive_file_id),
                drive_link,
                normalize_nfc(payload.source_sheet_name),
                normalize_nfc(payload.notes_vi),
                now,
                now,
            ),
        )
        row = self.db.fetchone(
            f"{_CERT_SELECT_SQL} WHERE cc.org_id = ? AND cc.cert_number = ? LIMIT 1",
            (org_id, cert_number),
        )
        if row is None:
            raise RuntimeError("Không thể đọc lại văn bản năng lực vừa lưu.")
        refs_map = _fetch_legal_refs_map(self.db, [str(row[0])])
        return _row_to_cert_record(row, refs_map.get(str(row[0]), []))

    def update_certificate(
        self,
        principal: AuthPrincipal | None,
        cert_id: str,
        payload: CapabilityCertificateUpdate,
    ) -> CapabilityCertificateRecord:
        clean_id = normalize_nfc(cert_id)
        assert_can_manage_capability_doc(principal, self.db, cert_id=clean_id)
        row = self.db.fetchone(f"{_CERT_SELECT_SQL} WHERE cc.cert_id = ? LIMIT 1", (clean_id,))
        if row is None:
            raise ValueError(f"Không tìm thấy văn bản năng lực: {cert_id!r}")

        new_cert_num = _pick_nfc(payload.cert_number, row[2])
        if not new_cert_num:
            raise ValueError("cert_number không được để trống.")
        new_pub = _pick_nfc(payload.publish_status, _s(row[11], "PUBLISHED")).upper()
        if new_pub not in VALID_PUBLISH_STATUSES:
            raise ValueError(f"publish_status không hợp lệ: {payload.publish_status!r}")

        new_perp = payload.is_perpetual if payload.is_perpetual is not None else bool(row[8])
        raw_exp = parse_date_iso(payload.expiry_date) if payload.expiry_date is not None else _s(row[9])
        new_exp = "" if new_perp else raw_exp
        explicit_status = _pick_nfc(payload.validity_status, row[10]).upper()
        if explicit_status and explicit_status not in VALID_VALIDITY_STATUSES:
            raise ValueError(f"validity_status không hợp lệ: {payload.validity_status!r}")
        new_val_status, _ = compute_certificate_validity_status(new_exp, new_perp, explicit_status)

        new_signed = parse_date_iso(payload.signed_date) if payload.signed_date is not None else _s(row[6])
        new_years = payload.validity_years if payload.validity_years is not None else row[7]
        self.db.execute(
            """
            UPDATE capability_certificates SET
                cert_number = ?,
                doc_type = ?,
                registration_number = ?,
                issuing_authority = ?,
                signed_date = ?,
                validity_years = ?,
                is_perpetual = ?,
                expiry_date = ?,
                validity_status = ?,
                publish_status = ?,
                attachment_pdf_url = ?,
                drive_file_id = ?,
                drive_web_link = ?,
                source_sheet_name = ?,
                notes_vi = ?,
                updated_at = ?
            WHERE cert_id = ?
            """,
            (
                new_cert_num,
                _pick_nfc(payload.doc_type, row[3]),
                _pick_nfc(payload.registration_number, row[4]),
                _pick_nfc(payload.issuing_authority, row[5]),
                new_signed,
                new_years,
                1 if new_perp else 0,
                new_exp,
                new_val_status,
                new_pub,
                _pick_url(payload.attachment_pdf_url, row[12]),
                _pick_nfc(payload.drive_file_id, row[13]),
                _pick_url(payload.drive_web_link, row[14]),
                _pick_nfc(payload.source_sheet_name, row[15]),
                _pick_nfc(payload.notes_vi, row[16]),
                _now_iso(),
                clean_id,
            ),
        )
        updated = self.get_certificate(principal, clean_id)
        if updated is None:
            raise RuntimeError("Không thể đọc lại văn bản năng lực vừa cập nhật.")
        return updated

    def delete_certificate(self, principal: AuthPrincipal | None, cert_id: str) -> bool:
        clean_id = normalize_nfc(cert_id)
        assert_can_manage_capability_doc(principal, self.db, cert_id=clean_id)
        row = self.db.fetchone("SELECT cert_id FROM capability_certificates WHERE cert_id = ? LIMIT 1", (clean_id,))
        if row is None:
            return False
        now = _now_iso()
        with self.db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                self.db._adapt_sql("UPDATE capability_scopes SET cert_id = NULL, updated_at = ? WHERE cert_id = ?"),
                (now, clean_id),
            )
            cur.execute(
                self.db._adapt_sql("DELETE FROM capability_certificate_legal_refs WHERE cert_id = ?"),
                (clean_id,),
            )
            cur.execute(
                self.db._adapt_sql("DELETE FROM capability_certificates WHERE cert_id = ?"),
                (clean_id,),
            )
        return True

    def attach_drive_link(
        self,
        principal: AuthPrincipal | None,
        cert_id: str,
        payload: CapabilityCertificateDriveLinkUpdate,
    ) -> CapabilityCertificateRecord:
        clean_id = normalize_nfc(cert_id)
        assert_can_manage_capability_doc(principal, self.db, cert_id=clean_id)
        row = self.db.fetchone("SELECT cert_id FROM capability_certificates WHERE cert_id = ? LIMIT 1", (clean_id,))
        if row is None:
            raise ValueError(f"Không tìm thấy văn bản năng lực: {cert_id!r}")
        drive_link = validate_safe_url(payload.drive_web_link)
        pdf_url = validate_safe_url(payload.attachment_pdf_url)
        self.db.execute(
            """
            UPDATE capability_certificates
            SET drive_file_id = ?, drive_web_link = ?, attachment_pdf_url = ?, updated_at = ?
            WHERE cert_id = ?
            """,
            (normalize_nfc(payload.drive_file_id), drive_link, pdf_url, _now_iso(), clean_id),
        )
        updated = self.get_certificate(principal, clean_id)
        if updated is None:
            raise RuntimeError("Không thể đọc lại văn bản năng lực sau khi gắn liên kết Drive.")
        return updated

    # ---- Legal refs -------------------------------------------------------

    def upsert_certificate_legal_ref(
        self,
        principal: AuthPrincipal | None,
        cert_id: str,
        legal_doc_number: str,
        legal_signed_date: str = "",
        legal_url: str = "",
        linked_legal_doc_code: str = "",
    ) -> CapabilityLegalRefRecord:
        clean_cid = normalize_nfc(cert_id)
        assert_can_manage_capability_doc(principal, self.db, cert_id=clean_cid)
        cert_row = self.db.fetchone("SELECT cert_id FROM capability_certificates WHERE cert_id = ? LIMIT 1", (clean_cid,))
        if cert_row is None:
            raise ValueError(f"Không tìm thấy văn bản năng lực: {cert_id!r}")
        clean_doc = normalize_nfc(legal_doc_number)
        if not clean_doc:
            raise ValueError("legal_doc_number không được để trống.")
        safe_url = validate_safe_url(legal_url)
        signed_iso = parse_date_iso(legal_signed_date)
        clean_linked = normalize_nfc(linked_legal_doc_code)

        existing = self.db.fetchone(
            "SELECT ref_id FROM capability_certificate_legal_refs WHERE cert_id = ? AND legal_doc_number = ? LIMIT 1",
            (clean_cid, clean_doc),
        )
        ref_id = (
            str(existing[0])
            if existing is not None
            else f"CLR-{hashlib.sha256(f'{clean_cid}:{clean_doc}'.encode('utf-8')).hexdigest()[:10].upper()}"
        )
        now = _now_iso()
        self.db.execute(
            """
            INSERT INTO capability_certificate_legal_refs (
                ref_id, cert_id, legal_doc_number, legal_signed_date,
                legal_url, linked_legal_doc_code, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(ref_id) DO UPDATE SET
                legal_signed_date = excluded.legal_signed_date,
                legal_url = excluded.legal_url,
                linked_legal_doc_code = excluded.linked_legal_doc_code
            """,
            (ref_id, clean_cid, clean_doc, signed_iso, safe_url, clean_linked, now),
        )
        row = self.db.fetchone(
            """
            SELECT ref_id, cert_id, legal_doc_number, legal_signed_date,
                   legal_url, linked_legal_doc_code, created_at
            FROM capability_certificate_legal_refs WHERE ref_id = ? LIMIT 1
            """,
            (ref_id,),
        )
        if row is None:
            raise RuntimeError("Không thể đọc lại căn cứ pháp lý vừa lưu.")
        return CapabilityLegalRefRecord(
            ref_id=str(row[0]),
            cert_id=str(row[1]),
            legal_doc_number=str(row[2]),
            legal_signed_date=str(row[3] or ""),
            legal_url=str(row[4] or ""),
            linked_legal_doc_code=str(row[5] or ""),
            created_at=str(row[6] or ""),
        )

    # ---- Items / Scopes ---------------------------------------------------

    def upsert_capability_item(
        self,
        principal: AuthPrincipal | None,
        payload: CapabilityItemCreate,
    ) -> CapabilityItemRecord:
        clean_cert_id = normalize_nfc(payload.cert_id) if payload.cert_id else ""
        assert_can_manage_capability_doc(principal, self.db, cert_id=clean_cert_id)

        org_id = _resolve_org_id(self.db, org_code=payload.org_code, org_id=payload.org_id)
        cert_num = normalize_nfc(payload.cert_number)
        if clean_cert_id and not cert_num:
            crow = self.db.fetchone(
                "SELECT cert_number FROM capability_certificates WHERE cert_id = ? LIMIT 1",
                (clean_cert_id,),
            )
            if crow is not None:
                cert_num = str(crow[0] or "")
        elif cert_num and not clean_cert_id:
            crow = self.db.fetchone(
                "SELECT cert_id FROM capability_certificates WHERE org_id = ? AND cert_number = ? LIMIT 1",
                (org_id, cert_num),
            )
            if crow is not None:
                clean_cert_id = str(crow[0])

        cap_name = normalize_nfc(payload.capability_name_vi)
        if not cap_name:
            raise ValueError("capability_name_vi không được để trống.")
        test_method = normalize_nfc(payload.test_method_vi)
        std_code = normalize_nfc(payload.standard_code)
        std_norm = normalize_standard_code(std_code)
        subtype = normalize_nfc(payload.subtype_code).upper()
        group_code = normalize_nfc(payload.group_code).upper()
        if not group_code and subtype:
            srow = self.db.fetchone("SELECT group_code FROM capability_subtypes WHERE subtype_code = ? LIMIT 1", (subtype,))
            group_code = str(srow[0]) if srow is not None else subtype[:2]
        iaf_code = normalize_nfc(payload.iaf_ea_code)
        hs_code = normalize_nfc(payload.hs_code_hint)

        scope_uid = normalize_nfc(payload.scope_uid)
        if not scope_uid:
            uid_src = f"{org_id}:{cert_num}:{subtype}:{cap_name}:{std_code}"
            scope_uid = f"SCP-{hashlib.sha256(uid_src.encode('utf-8')).hexdigest()[:14].upper()}"

        search_ascii = ascii_fold(
            " ".join([cert_num, group_code, subtype, cap_name, test_method, std_code, std_norm, iaf_code, hs_code])
        )
        now = _now_iso()
        self.db.execute(
            """
            INSERT INTO capability_scopes (
                scope_uid, org_id, cert_id, cert_number, group_code, subtype_code,
                capability_name_vi, test_method_vi, standard_code, standard_code_norm,
                iaf_ea_code, hs_code_hint, search_text_ascii, source_sheet_name,
                source_row_num, is_active, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(scope_uid) DO UPDATE SET
                cert_id = excluded.cert_id,
                cert_number = excluded.cert_number,
                group_code = excluded.group_code,
                subtype_code = excluded.subtype_code,
                capability_name_vi = excluded.capability_name_vi,
                test_method_vi = excluded.test_method_vi,
                standard_code = excluded.standard_code,
                standard_code_norm = excluded.standard_code_norm,
                iaf_ea_code = excluded.iaf_ea_code,
                hs_code_hint = excluded.hs_code_hint,
                search_text_ascii = excluded.search_text_ascii,
                source_sheet_name = excluded.source_sheet_name,
                source_row_num = excluded.source_row_num,
                is_active = excluded.is_active,
                updated_at = excluded.updated_at
            """,
            (
                scope_uid,
                org_id,
                clean_cert_id or None,
                cert_num,
                group_code,
                subtype,
                cap_name,
                test_method,
                std_code,
                std_norm,
                iaf_code,
                hs_code,
                search_ascii,
                normalize_nfc(payload.source_sheet_name),
                int(payload.source_row_num or 0),
                1 if payload.is_active else 0,
                now,
                now,
            ),
        )
        row = self.db.fetchone(f"{_ITEM_SELECT_SQL} WHERE cs.scope_uid = ? LIMIT 1", (scope_uid,))
        if row is None:
            raise RuntimeError("Không thể đọc lại hạng mục năng lực vừa lưu.")
        return _row_to_item_record(row)

    # ---- Fast Multi-Dimensional FTS5 Search -------------------------------

    def search_capabilities(
        self,
        principal: AuthPrincipal | None,
        query: CapabilitySearchQuery,
    ) -> CapabilitySearchResponse:
        if principal is None:
            raise PermissionError("Từ chối tra cứu năng lực: thiếu thông tin xác thực.")

        t0 = time.perf_counter()
        where, params, use_fts_join = _build_search_filters(query, is_postgres=self.db.is_postgres)
        if where == ["1 = 0"]:
            return CapabilitySearchResponse(query=query.query, total=0, elapsed_ms=0.0, items=[])

        from_clause = (
            f"FROM {CAPABILITY_FTS_TABLE} "
            f"JOIN capability_scopes cs ON cs.id = {CAPABILITY_FTS_TABLE}.rowid"
            if use_fts_join
            else "FROM capability_scopes cs"
        )
        order_clause = (
            f"ORDER BY po.is_priority DESC, po.priority_rank ASC, bm25({CAPABILITY_FTS_TABLE}) ASC, cs.scope_uid ASC"
            if use_fts_join
            else "ORDER BY po.is_priority DESC, po.priority_rank ASC, cs.scope_uid ASC"
        )
        where_sql = f"WHERE {' AND '.join(where)}" if where else ""
        sql = f"""
            SELECT cs.scope_uid, cs.org_id, po.org_code, po.org_name, po.is_priority, po.priority_rank,
                   COALESCE(cs.cert_id, ''), cs.cert_number, cs.group_code, cs.subtype_code,
                   cs.capability_name_vi, cs.test_method_vi, cs.standard_code, cs.standard_code_norm,
                   cs.iaf_ea_code, cs.hs_code_hint,
                   COALESCE(cc.validity_status, ''), COALESCE(cc.expiry_date, ''),
                   COALESCE(cc.is_perpetual, 0), COALESCE(cc.publish_status, 'PUBLISHED'),
                   COALESCE(cc.drive_file_id, ''), COALESCE(cc.drive_web_link, ''),
                   COALESCE(cc.attachment_pdf_url, '')
            {from_clause}
            JOIN provider_organizations po ON po.org_id = cs.org_id
            LEFT JOIN capability_certificates cc ON cc.cert_id = cs.cert_id
            {where_sql}
            {order_clause}
        """
        rows = self.db.fetchall(sql, tuple(params))

        access_cache: dict[tuple[str, str], bool] = {}
        filtered: list[CapabilitySearchHit] = []
        today = datetime.now(timezone.utc).date()

        for row in rows:
            cid = str(row[6] or "")
            pub_status = str(row[19] or "PUBLISHED")
            cache_key = (cid or "*", pub_status)
            allowed = access_cache.get(cache_key)
            if allowed is None:
                allowed = can_access_capability_doc(
                    principal,
                    {"cert_id": cid or "*", "publish_status": pub_status},
                    self.db,
                )
                access_cache[cache_key] = allowed
            if not allowed:
                continue

            if cid:
                dyn_status, days_until = compute_certificate_validity_status(
                    str(row[17] or ""), bool(row[18]), str(row[16] or ""), today=today
                )
            else:
                dyn_status, days_until = "ACTIVE", None

            if query.only_active and dyn_status in INACTIVE_VALIDITY_STATUSES:
                continue
            filtered.append(_row_to_search_hit(row, dyn_status, days_until))

        total = len(filtered)
        page = filtered[query.offset : query.offset + query.limit]
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
        return CapabilitySearchResponse(query=query.query, total=total, elapsed_ms=elapsed_ms, items=page)


__all__ = [
    "CAPABILITY_FTS_TABLE",
    "CAPABILITY_FTS_TABLE_MAPPING",
    "CAPABILITY_ITEMS_FTS_ALIAS",
    "CapabilityCertificateCreate",
    "CapabilityCertificateDriveLinkUpdate",
    "CapabilityCertificateRecord",
    "CapabilityCertificateUpdate",
    "CapabilityGroupRecord",
    "CapabilityImportIssue",
    "CapabilityImportReport",
    "CapabilityItemCreate",
    "CapabilityItemRecord",
    "CapabilityLegalRefRecord",
    "CapabilityRegistryService",
    "CapabilitySearchHit",
    "CapabilitySearchQuery",
    "CapabilitySearchResponse",
    "DEFAULT_CAPABILITY_GROUPS",
    "INACTIVE_VALIDITY_STATUSES",
    "ProviderOrgCreate",
    "ProviderOrgRecord",
    "ProviderOrgUpdate",
    "VALID_ORG_TYPES",
    "VALID_PUBLISH_STATUSES",
    "VALID_VALIDITY_STATUSES",
    "ascii_fold",
    "compute_certificate_validity_status",
    "ensure_registry_ready",
    "normalize_nfc",
    "normalize_standard_code",
    "parse_date_iso",
    "sanitize_fts5_query",
    "sync_capability_fts",
    "validate_safe_url",
]
