"""SQL Multi-CTE Legal Matrix Engine (Ngành dọc x Ngành ngang).

Runs ANSI SQL (WITH RECURSIVE + 4-CTE joins) through DualDatabaseAdapter so the exact
same engine works on both local SQLite WAL and PostgreSQL (Supabase / Neon).
Zero heavy deps, zero f-string SQL, strict RBAC owner_scope enforcement, Unicode NFC output.
"""

from __future__ import annotations

import asyncio
import json
import re
import unicodedata
from pathlib import Path
from typing import Any

from src.core.settings import PROJECT_ROOT
from src.knowledge.db_adapter import DualDatabaseAdapter

DEFAULT_MIGRATION_PATH = PROJECT_ROOT / "migrations" / "001_add_legal_cte_matrix.sql"

_ACTIVE_STATUSES: tuple[str, ...] = ("ACTIVE", "PARTIALLY_AMENDED")
_EXPIRED_STATUSES: tuple[str, ...] = ("SUPERSEDED", "EXPIRED", "REPEALED")

_SQL_LIST_SECTORS = """
SELECT sector_code, sector_name_vi, parent_sector_code, level_depth, vsic_prefix, description_vi
FROM industry_sectors
WHERE is_seeded = 1
ORDER BY level_depth ASC, sector_code ASC
"""

_SQL_ALL_DOCS = """
SELECT doc_code, official_number, title, doc_type, issuing_body,
       issue_date, effective_date, expiry_date, validity_status,
       parent_doc_code, rag_bucket, summary_vi
FROM legal_documents
ORDER BY doc_type ASC, effective_date DESC, doc_code ASC
"""

_SQL_ALL_RELATIONS = """
SELECT source_doc_code, target_doc_code, relation_type,
       effective_date, affected_clauses, notes_vi
FROM legal_document_relations
ORDER BY source_doc_code ASC, target_doc_code ASC
"""

_SQL_SECTOR_HIERARCHY = """
WITH RECURSIVE sector_lineage(sector_code, sector_name_vi, parent_sector_code, level_depth, chain_hop) AS (
    SELECT s.sector_code, s.sector_name_vi, s.parent_sector_code, s.level_depth, 0
    FROM industry_sectors s
    WHERE UPPER(s.sector_code) = ?
    UNION ALL
    SELECT p.sector_code, p.sector_name_vi, p.parent_sector_code, p.level_depth, sl.chain_hop + 1
    FROM industry_sectors p
    INNER JOIN sector_lineage sl ON p.sector_code = sl.parent_sector_code
    WHERE sl.chain_hop < 6
)
SELECT sector_code, sector_name_vi, parent_sector_code, level_depth, chain_hop
FROM sector_lineage
ORDER BY level_depth ASC, chain_hop DESC
"""

_SQL_MATRIX_4CTE = """
WITH RECURSIVE
sector_lineage(sector_code, sector_name_vi, parent_sector_code, level_depth, chain_hop) AS (
    SELECT s.sector_code, s.sector_name_vi, s.parent_sector_code, s.level_depth, 0
    FROM industry_sectors s
    WHERE UPPER(s.sector_code) = ?
    UNION ALL
    SELECT p.sector_code, p.sector_name_vi, p.parent_sector_code, p.level_depth, sl.chain_hop + 1
    FROM industry_sectors p
    INNER JOIN sector_lineage sl ON p.sector_code = sl.parent_sector_code
    WHERE sl.chain_hop < 6
),
active_legal_docs AS (
    SELECT doc_code, official_number, title, doc_type, validity_status,
           effective_date, expiry_date, rag_bucket, parent_doc_code
    FROM legal_documents
    WHERE validity_status IN ('ACTIVE', 'PARTIALLY_AMENDED')
),
inherited_obligations AS (
    SELECT sl.sector_code AS source_sector_code,
           sl.sector_name_vi AS source_sector_name_vi,
           sl.level_depth AS source_level_depth,
           som.applicability_scope,
           som.condition_note_vi,
           som.priority,
           lo.obligation_code,
           lo.clause_ref,
           lo.title_vi AS obligation_title_vi,
           lo.requirement_summary_vi,
           lo.frequency,
           lo.mandatory_level,
           lo.required_doc_prefix,
           lo.required_doc_keywords_json,
           ald.doc_code,
           ald.official_number,
           ald.title AS doc_title,
           ald.doc_type,
           ald.validity_status,
           ald.effective_date,
           ald.rag_bucket
    FROM sector_lineage sl
    INNER JOIN sector_obligation_map som ON som.sector_code = sl.sector_code
    INNER JOIN legal_obligations lo ON lo.obligation_code = som.obligation_code
    INNER JOIN active_legal_docs ald ON ald.doc_code = lo.doc_code
    WHERE lo.is_active = 1
),
obligation_iso_matrix AS (
    SELECT io.obligation_code,
           io.source_sector_code,
           io.source_sector_name_vi,
           io.source_level_depth,
           io.applicability_scope,
           io.condition_note_vi,
           io.priority,
           io.clause_ref,
           io.obligation_title_vi,
           io.requirement_summary_vi,
           io.frequency,
           io.mandatory_level,
           io.required_doc_prefix,
           io.required_doc_keywords_json,
           io.doc_code,
           io.official_number,
           io.doc_title,
           io.doc_type,
           io.validity_status,
           io.effective_date,
           io.rag_bucket,
           COALESCE(m.iso_standard, '') AS iso_standard,
           COALESCE(m.iso_clause, '') AS iso_clause,
           COALESCE(m.iso_clause_title_vi, '') AS iso_clause_title_vi,
           COALESCE(m.evidence_artifact_vi, '') AS evidence_artifact_vi
    FROM inherited_obligations io
    LEFT JOIN obligation_iso_clause_map m ON m.obligation_code = io.obligation_code
)
SELECT obligation_code, source_sector_code, source_sector_name_vi, source_level_depth,
       applicability_scope, condition_note_vi, priority, clause_ref,
       obligation_title_vi, requirement_summary_vi, frequency, mandatory_level,
       required_doc_prefix, required_doc_keywords_json, doc_code, official_number,
       doc_title, doc_type, validity_status, effective_date, rag_bucket,
       iso_standard, iso_clause, iso_clause_title_vi, evidence_artifact_vi
FROM obligation_iso_matrix
ORDER BY source_level_depth DESC, priority ASC, obligation_code ASC, iso_standard ASC, iso_clause ASC
"""

_SQL_PROJECT_OWNER = """
SELECT task_id, company_name, owner_id, status
FROM client_projects
WHERE task_id = ?
"""

_SQL_PROJECT_DOCS = """
SELECT doc_code, file_name, qa_passed
FROM generated_documents
WHERE task_id = ?
ORDER BY doc_code ASC
"""

_SQL_PROJECT_FORMS = """
SELECT form_id, status, form_json
FROM operational_forms
WHERE task_id = ?
ORDER BY form_id ASC
"""


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


def _strip_accents(text: str) -> str:
    s = unicodedata.normalize("NFD", str(text or "").lower())
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return s.replace("đ", "d").replace("Đ", "d")


def _safe_json_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [_nfc(x) for x in raw if _nfc(x)]
    try:
        parsed = json.loads(str(raw or "[]"))
        return [_nfc(x) for x in parsed if _nfc(x)] if isinstance(parsed, list) else []
    except Exception:
        return []


def _normalize_iso_filter(iso_standards: list[str] | None) -> list[str]:
    if not iso_standards:
        return []
    out: list[str] = []
    for raw in iso_standards:
        tok = _strip_accents(raw)
        tok = re.sub(r"\s+", " ", tok).strip()
        if tok and tok not in out:
            out.append(tok)
    return out


def _matches_iso_filter(std_name: str, normalized_filters: list[str]) -> bool:
    if not normalized_filters:
        return True
    s_norm = _strip_accents(std_name)
    for f_tok in normalized_filters:
        if f_tok in s_norm:
            return True
        base_num = re.sub(r":20\d{2}$", "", f_tok).strip()
        if base_num and base_num in s_norm:
            return True
    return False


def _tables_ready(db: DualDatabaseAdapter) -> bool:
    try:
        db.fetchone("SELECT COUNT(*) FROM industry_sectors")
        return True
    except Exception:
        return False


def ensure_legal_cte_schema(db: DualDatabaseAdapter, migration_path: Path | None = None) -> None:
    m_path = migration_path or DEFAULT_MIGRATION_PATH
    if not m_path.exists():
        return
    clean_lines = [ln for ln in m_path.read_text(encoding="utf-8").splitlines() if not ln.strip().startswith("--")]
    stmts = [s.strip() for s in "\n".join(clean_lines).split(";") if s.strip()]
    with db.connect() as conn:
        cur = conn.cursor()
        for stmt in stmts:
            cur.execute(db._adapt_sql(stmt))


def list_seeded_sectors(db: DualDatabaseAdapter) -> list[dict[str, Any]]:
    if not _tables_ready(db):
        return []
    rows = db.fetchall(_SQL_LIST_SECTORS)
    return [
        {
            "sector_code": str(r[0]),
            "sector_name_vi": _nfc(r[1]),
            "parent_sector_code": str(r[2]) if r[2] else None,
            "level_depth": int(r[3] or 1),
            "vsic_prefix": str(r[4] or ""),
            "description_vi": _nfc(r[5]),
        }
        for r in rows
    ]


def _doc_matches_keyword(doc: dict[str, Any], kw_norm: str) -> bool:
    if not kw_norm:
        return True
    hay = _strip_accents(
        f"{doc['doc_code']} {doc['official_number']} {doc['title']} {doc['summary_vi']}"
    )
    return kw_norm in hay


def _expand_related_doc_codes(
    seed_codes: set[str],
    relations: list[dict[str, Any]],
) -> set[str]:
    expanded = set(seed_codes)
    changed = True
    hops = 0
    while changed and hops < 4:
        changed = False
        hops += 1
        for rel in relations:
            src, tgt = rel["source_doc_code"], rel["target_doc_code"]
            if src in expanded and tgt not in expanded:
                expanded.add(tgt)
                changed = True
            elif tgt in expanded and src not in expanded:
                expanded.add(src)
                changed = True
    return expanded


def _load_all_legal_docs_and_relations(
    db: DualDatabaseAdapter,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    all_docs: dict[str, dict[str, Any]] = {}
    for r in db.fetchall(_SQL_ALL_DOCS):
        code = str(r[0])
        all_docs[code] = {
            "doc_code": code,
            "official_number": _nfc(r[1]),
            "title": _nfc(r[2]),
            "doc_type": str(r[3]),
            "issuing_body": _nfc(r[4]),
            "issue_date": str(r[5] or ""),
            "effective_date": str(r[6] or ""),
            "expiry_date": str(r[7] or ""),
            "validity_status": str(r[8]),
            "parent_doc_code": str(r[9]) if r[9] else None,
            "rag_bucket": str(r[10] or "kb_vietnam_laws"),
            "summary_vi": _nfc(r[11]),
        }
    relations = [
        {
            "source_doc_code": str(r[0]),
            "target_doc_code": str(r[1]),
            "relation_type": str(r[2]),
            "effective_date": str(r[3] or ""),
            "affected_clauses": _nfc(r[4]),
            "notes_vi": _nfc(r[5]),
        }
        for r in db.fetchall(_SQL_ALL_RELATIONS)
    ]
    return all_docs, relations


def _select_seed_doc_codes(
    all_docs: dict[str, dict[str, Any]],
    law_keyword: str,
    doc_codes: set[str] | None,
) -> set[str]:
    kw_norm = _strip_accents(law_keyword)
    if not doc_codes and not kw_norm:
        return set(all_docs.keys())
    seed_codes = {c.upper() for c in (doc_codes or set()) if c}
    if kw_norm:
        seed_codes.update(code for code, d in all_docs.items() if _doc_matches_keyword(d, kw_norm))
    return seed_codes


def _index_doc_relations(
    all_docs: dict[str, dict[str, Any]],
    relations: list[dict[str, Any]],
) -> tuple[dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    amendments: dict[str, list[dict[str, Any]]] = {}
    replaced_by: dict[str, list[dict[str, Any]]] = {}
    for rel in relations:
        src_code = rel["source_doc_code"]
        src_doc = all_docs.get(src_code, {})
        official = src_doc.get("official_number", src_code)
        if rel["relation_type"] == "AMENDS_PARTIAL":
            amendments.setdefault(rel["target_doc_code"], []).append({
                "amending_doc_code": src_code,
                "amending_official_number": official,
                "effective_date": rel["effective_date"],
                "affected_clauses": rel["affected_clauses"],
                "notes_vi": rel["notes_vi"],
            })
        elif rel["relation_type"] in ("SUPERSEDES", "REPEALS"):
            replaced_by.setdefault(rel["target_doc_code"], []).append({
                "replaced_by_doc_code": src_code,
                "replaced_by_official_number": official,
                "effective_date": rel["effective_date"],
                "notes_vi": rel["notes_vi"],
            })
    return amendments, replaced_by


def _partition_lineage_docs(
    all_docs: dict[str, dict[str, Any]],
    selected_codes: set[str],
    amendments_by_target: dict[str, list[dict[str, Any]]],
    replaced_by: dict[str, list[dict[str, Any]]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    active_docs: list[dict[str, Any]] = []
    superseded_docs: list[dict[str, Any]] = []
    for code in sorted(selected_codes):
        doc = all_docs.get(code)
        if not doc:
            continue
        item = dict(doc)
        if doc["validity_status"] in _ACTIVE_STATUSES:
            item["partial_amendments"] = amendments_by_target.get(code, [])
            active_docs.append(item)
        elif doc["validity_status"] in _EXPIRED_STATUSES:
            item["replacements"] = replaced_by.get(code, [])
            superseded_docs.append(item)
    return active_docs, superseded_docs


def query_legal_vertical_lineage(
    db: DualDatabaseAdapter,
    *,
    law_keyword: str = "",
    doc_codes: set[str] | None = None,
) -> dict[str, Any]:
    """Trace vertical legal lineage: active docs, partial amendments, and superseded decrees."""
    if not _tables_ready(db):
        return {
            "ok": False,
            "error": "SCHEMA_NOT_INITIALIZED",
            "active_documents": [],
            "superseded_or_expired_documents": [],
            "must_cross_check_rag": True,
            "recommended_rag_buckets": ["kb_vietnam_laws", "kb_conformity_regulations"],
        }

    all_docs, relations = _load_all_legal_docs_and_relations(db)
    seed_codes = _select_seed_doc_codes(all_docs, law_keyword, doc_codes)
    selected_codes = _expand_related_doc_codes(seed_codes, relations)
    amendments_by_target, replaced_by = _index_doc_relations(all_docs, relations)
    active_docs, superseded_docs = _partition_lineage_docs(
        all_docs, selected_codes, amendments_by_target, replaced_by
    )

    return {
        "ok": True,
        "law_keyword": _nfc(law_keyword),
        "active_documents": active_docs,
        "superseded_or_expired_documents": superseded_docs,
        "must_cross_check_rag": True,
        "recommended_rag_buckets": ["kb_vietnam_laws", "kb_conformity_regulations"],
    }


def _group_matrix_rows(
    rows: list[Any],
    iso_filters: list[str],
    law_kw_norm: str,
) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = {}
    for r in rows:
        obl_code = str(r[0])
        if law_kw_norm:
            hay = _strip_accents(f"{r[8]} {r[9]} {r[14]} {r[15]} {r[16]}")
            if law_kw_norm not in hay:
                continue
        entry = grouped.get(obl_code)
        if entry is None:
            entry = {
                "obligation_code": obl_code,
                "source_sector_code": str(r[1]),
                "source_sector_name_vi": _nfc(r[2]),
                "source_level_depth": int(r[3] or 1),
                "applicability_scope": str(r[4]),
                "condition_note_vi": _nfc(r[5]),
                "priority": str(r[6]),
                "clause_ref": _nfc(r[7]),
                "obligation_title_vi": _nfc(r[8]),
                "requirement_summary_vi": _nfc(r[9]),
                "frequency": str(r[10]),
                "mandatory_level": str(r[11]),
                "required_doc_prefix": str(r[12] or ""),
                "required_doc_keywords": _safe_json_list(r[13]),
                "doc_code": str(r[14]),
                "official_number": _nfc(r[15]),
                "doc_title": _nfc(r[16]),
                "doc_type": str(r[17]),
                "validity_status": str(r[18]),
                "effective_date": str(r[19] or ""),
                "rag_bucket": str(r[20] or "kb_vietnam_laws"),
                "iso_mappings": [],
            }
            grouped[obl_code] = entry
        iso_std = _nfc(r[21])
        if iso_std and _matches_iso_filter(iso_std, iso_filters):
            mapping = {
                "iso_standard": iso_std,
                "iso_clause": str(r[22] or ""),
                "iso_clause_title_vi": _nfc(r[23]),
                "evidence_artifact_vi": _nfc(r[24]),
            }
            if mapping not in entry["iso_mappings"]:
                entry["iso_mappings"].append(mapping)

    if iso_filters:
        return [v for v in grouped.values() if v["iso_mappings"]]
    return list(grouped.values())


def query_legal_matrix_4cte(
    db: DualDatabaseAdapter,
    *,
    sector_code: str,
    iso_standards: list[str] | None = None,
    law_keyword: str = "",
) -> dict[str, Any]:
    """Run the 4-CTE ANSI SQL query: sector lineage x active docs x obligations x ISO clauses."""
    if not _tables_ready(db):
        return {
            "ok": False,
            "sector_seeded": False,
            "error": "SCHEMA_NOT_INITIALIZED",
            "obligations": [],
            "must_cross_check_rag": True,
            "recommended_rag_buckets": ["kb_vietnam_laws", "kb_iso_standards"],
        }

    norm_sector = _nfc(sector_code).upper()
    available = list_seeded_sectors(db)
    hier_rows = db.fetchall(_SQL_SECTOR_HIERARCHY, (norm_sector,)) if norm_sector else []
    if not hier_rows:
        return {
            "ok": True,
            "sector_code": norm_sector,
            "sector_seeded": False,
            "available_seeded_sectors": [s["sector_code"] for s in available],
            "obligations": [],
            "must_cross_check_rag": True,
            "recommended_rag_buckets": ["kb_vietnam_laws", "kb_iso_standards", "kb_conformity_regulations"],
            "fallback_instruction_vi": (
                f"Ngành '{norm_sector}' chưa được seed trong bảng SQL pháp lý. "
                "Hãy chuyển sang tra cứu RAG (`kb_vietnam_laws`, `kb_conformity_regulations`, `kb_iso_standards`) "
                "và ghi chú rõ đây là kết quả từ RAG thay vì ma trận SQL."
            ),
        }

    hierarchy = [
        {
            "sector_code": str(r[0]),
            "sector_name_vi": _nfc(r[1]),
            "parent_sector_code": str(r[2]) if r[2] else None,
            "level_depth": int(r[3] or 1),
        }
        for r in hier_rows
    ]
    raw_rows = db.fetchall(_SQL_MATRIX_4CTE, (norm_sector,))
    iso_filters = _normalize_iso_filter(iso_standards)
    law_kw_norm = _strip_accents(law_keyword)
    obligations = _group_matrix_rows(raw_rows, iso_filters, law_kw_norm)

    doc_codes = {o["doc_code"] for o in obligations}
    lineage = query_legal_vertical_lineage(db, law_keyword=law_keyword, doc_codes=doc_codes)
    buckets = sorted({o["rag_bucket"] for o in obligations} | {"kb_vietnam_laws", "kb_iso_standards"})

    return {
        "ok": True,
        "sector_code": norm_sector,
        "sector_seeded": True,
        "sector_hierarchy": hierarchy,
        "obligations_count": len(obligations),
        "obligations": obligations,
        "vertical_lineage": {
            "active_documents": lineage["active_documents"],
            "superseded_or_expired_documents": lineage["superseded_or_expired_documents"],
        },
        "must_cross_check_rag": True,
        "recommended_rag_buckets": buckets,
    }


def _collect_artifact_blobs(docs: list[Any], forms: list[Any]) -> list[dict[str, str]]:
    blobs: list[dict[str, str]] = []
    for r in docs:
        dcode = str(r[0] or "")
        fname = str(r[1] or "")
        blobs.append({
            "kind": "document",
            "ref": dcode or fname,
            "norm": _strip_accents(f"{dcode} {fname}"),
            "prefix_norm": _strip_accents(dcode),
        })
    for r in forms:
        fid = str(r[0] or "")
        fjson = str(r[2] or "")
        try:
            fobj = json.loads(fjson)
            title = str(fobj.get("title") or fobj.get("form_name") or "")
            fcode = str(fobj.get("form_code") or fobj.get("doc_code") or fid)
        except Exception:
            title, fcode = "", fid
        blobs.append({
            "kind": "form",
            "ref": fcode,
            "norm": _strip_accents(f"{fid} {fcode} {title}"),
            "prefix_norm": _strip_accents(fcode),
        })
    return blobs


def _match_obligation_evidence(obl: dict[str, Any], blobs: list[dict[str, str]]) -> list[str]:
    prefix = _strip_accents(obl.get("required_doc_prefix") or "")
    keywords = [_strip_accents(k) for k in (obl.get("required_doc_keywords") or []) if k]
    matched_refs: list[str] = []
    for b in blobs:
        hit = bool(prefix and prefix in b["prefix_norm"])
        if not hit and keywords:
            hit = any(kw in b["norm"] for kw in keywords)
        if hit and b["ref"] not in matched_refs:
            matched_refs.append(b["ref"])
    return matched_refs


def audit_enterprise_legal_gap(
    db: DualDatabaseAdapter,
    *,
    task_id: str,
    sector_code: str,
    owner_scope: set[str] | None,
    iso_standards: list[str] | None = None,
) -> dict[str, Any]:
    """Compare an enterprise's generated docs & HITL #3 forms against active 4-CTE obligations with RBAC."""
    tid = _nfc(task_id).upper()
    proj = db.fetchone(_SQL_PROJECT_OWNER, (tid,))
    if not proj:
        return {
            "ok": False,
            "error": "PROJECT_NOT_FOUND",
            "task_id": tid,
            "must_cross_check_rag": True,
        }

    proj_owner = str(proj[2] or "").strip()
    if owner_scope is not None and proj_owner not in owner_scope:
        return {
            "ok": False,
            "error": "RBAC_ACCESS_DENIED",
            "message_vi": "Bạn không có quyền truy cập hồ sơ của doanh nghiệp khác.",
            "must_cross_check_rag": False,
        }

    matrix = query_legal_matrix_4cte(db, sector_code=sector_code, iso_standards=iso_standards)
    if not matrix.get("ok") or not matrix.get("sector_seeded"):
        return {
            **matrix,
            "task_id": tid,
            "company_name": _nfc(proj[1]),
        }

    docs = db.fetchall(_SQL_PROJECT_DOCS, (tid,))
    forms = db.fetchall(_SQL_PROJECT_FORMS, (tid,))
    blobs = _collect_artifact_blobs(docs, forms)

    covered: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    for obl in matrix["obligations"]:
        refs = _match_obligation_evidence(obl, blobs)
        row_summary = {
            "obligation_code": obl["obligation_code"],
            "title_vi": obl["obligation_title_vi"],
            "official_number": obl["official_number"],
            "required_doc_prefix": obl["required_doc_prefix"],
            "priority": obl["priority"],
            "source_sector_code": obl["source_sector_code"],
            "iso_mappings": obl["iso_mappings"],
        }
        if refs:
            covered.append({**row_summary, "matched_artifacts": refs[:5]})
        else:
            missing.append(row_summary)

    total = len(matrix["obligations"])
    cov_pct = round((len(covered) / total) * 100.0, 2) if total > 0 else 0.0
    return {
        "ok": True,
        "task_id": tid,
        "company_name": _nfc(proj[1]),
        "sector_code": matrix["sector_code"],
        "sector_seeded": True,
        "existing_docs_count": len(docs),
        "existing_forms_count": len(forms),
        "total_obligations": total,
        "covered_count": len(covered),
        "missing_count": len(missing),
        "coverage_pct": cov_pct,
        "covered_obligations": covered,
        "missing_obligations": missing,
        "superseded_warnings": matrix["vertical_lineage"]["superseded_or_expired_documents"],
        "must_cross_check_rag": True,
        "recommended_rag_buckets": matrix["recommended_rag_buckets"],
    }


async def async_query_legal_vertical_and_matrix(
    db: DualDatabaseAdapter,
    *,
    sector_code: str = "",
    law_keyword: str = "",
    iso_standards: list[str] | None = None,
) -> dict[str, Any]:
    """Non-blocking async wrapper for FastAPI / async agents."""
    if sector_code.strip():
        return await asyncio.to_thread(
            query_legal_matrix_4cte,
            db,
            sector_code=sector_code,
            iso_standards=iso_standards,
            law_keyword=law_keyword,
        )
    return await asyncio.to_thread(
        query_legal_vertical_lineage,
        db,
        law_keyword=law_keyword,
    )


async def async_audit_enterprise_legal_gap(
    db: DualDatabaseAdapter,
    *,
    task_id: str,
    sector_code: str,
    owner_scope: set[str] | None,
    iso_standards: list[str] | None = None,
) -> dict[str, Any]:
    """Non-blocking async wrapper for enterprise legal gap audit with RBAC."""
    return await asyncio.to_thread(
        audit_enterprise_legal_gap,
        db,
        task_id=task_id,
        sector_code=sector_code,
        owner_scope=owner_scope,
        iso_standards=iso_standards,
    )
