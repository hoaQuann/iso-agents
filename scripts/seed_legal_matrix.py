"""Idempotent CLI seeder for the 6-table SQL Multi-CTE Legal Matrix.

Compatible with DualDatabaseAdapter (SQLite WAL and PostgreSQL) with zero extra deps.
Usage:
    uv run python scripts/seed_legal_matrix.py --db data/iso_agent.db --seeds data/legal_seeds --dry-run
    uv run python scripts/seed_legal_matrix.py --db data/iso_agent.db --seeds data/legal_seeds
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sys
import unicodedata
from typing import Any

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.knowledge.db_adapter import DualDatabaseAdapter  # noqa: E402

LEGAL_TABLES: tuple[str, ...] = (
    "legal_documents",
    "legal_document_relations",
    "industry_sectors",
    "legal_obligations",
    "sector_obligation_map",
    "obligation_iso_clause_map",
)

_COUNT_SQL: dict[str, str] = {
    "legal_documents": "SELECT COUNT(*) FROM legal_documents",
    "legal_document_relations": "SELECT COUNT(*) FROM legal_document_relations",
    "industry_sectors": "SELECT COUNT(*) FROM industry_sectors",
    "legal_obligations": "SELECT COUNT(*) FROM legal_obligations",
    "sector_obligation_map": "SELECT COUNT(*) FROM sector_obligation_map",
    "obligation_iso_clause_map": "SELECT COUNT(*) FROM obligation_iso_clause_map",
}

_UPSERT_LEGAL_DOC = """
INSERT INTO legal_documents (
    doc_code, official_number, title, doc_type, issuing_body,
    issue_date, effective_date, expiry_date, validity_status,
    parent_doc_code, rag_bucket, summary_vi, updated_at
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(doc_code) DO UPDATE SET
    official_number = excluded.official_number,
    title = excluded.title,
    doc_type = excluded.doc_type,
    issuing_body = excluded.issuing_body,
    issue_date = excluded.issue_date,
    effective_date = excluded.effective_date,
    expiry_date = excluded.expiry_date,
    validity_status = excluded.validity_status,
    parent_doc_code = excluded.parent_doc_code,
    rag_bucket = excluded.rag_bucket,
    summary_vi = excluded.summary_vi,
    updated_at = excluded.updated_at
"""

_UPSERT_DOC_REL = """
INSERT INTO legal_document_relations (
    source_doc_code, target_doc_code, relation_type,
    effective_date, affected_clauses, notes_vi
) VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT(source_doc_code, target_doc_code, relation_type) DO UPDATE SET
    effective_date = excluded.effective_date,
    affected_clauses = excluded.affected_clauses,
    notes_vi = excluded.notes_vi
"""

_UPSERT_SECTOR = """
INSERT INTO industry_sectors (
    sector_code, sector_name_vi, parent_sector_code,
    level_depth, vsic_prefix, description_vi, is_seeded
) VALUES (?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(sector_code) DO UPDATE SET
    sector_name_vi = excluded.sector_name_vi,
    parent_sector_code = excluded.parent_sector_code,
    level_depth = excluded.level_depth,
    vsic_prefix = excluded.vsic_prefix,
    description_vi = excluded.description_vi,
    is_seeded = excluded.is_seeded
"""

_UPSERT_OBLIGATION = """
INSERT INTO legal_obligations (
    obligation_code, doc_code, clause_ref, title_vi,
    requirement_summary_vi, frequency, mandatory_level,
    required_doc_prefix, required_doc_keywords_json, is_active
) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(obligation_code) DO UPDATE SET
    doc_code = excluded.doc_code,
    clause_ref = excluded.clause_ref,
    title_vi = excluded.title_vi,
    requirement_summary_vi = excluded.requirement_summary_vi,
    frequency = excluded.frequency,
    mandatory_level = excluded.mandatory_level,
    required_doc_prefix = excluded.required_doc_prefix,
    required_doc_keywords_json = excluded.required_doc_keywords_json,
    is_active = excluded.is_active
"""

_UPSERT_SECTOR_OBL = """
INSERT INTO sector_obligation_map (
    sector_code, obligation_code, applicability_scope, condition_note_vi, priority
) VALUES (?, ?, ?, ?, ?)
ON CONFLICT(sector_code, obligation_code) DO UPDATE SET
    applicability_scope = excluded.applicability_scope,
    condition_note_vi = excluded.condition_note_vi,
    priority = excluded.priority
"""

_UPSERT_OBL_ISO = """
INSERT INTO obligation_iso_clause_map (
    obligation_code, iso_standard, iso_clause, iso_clause_title_vi, evidence_artifact_vi
) VALUES (?, ?, ?, ?, ?)
ON CONFLICT(obligation_code, iso_standard, iso_clause) DO UPDATE SET
    iso_clause_title_vi = excluded.iso_clause_title_vi,
    evidence_artifact_vi = excluded.evidence_artifact_vi
"""


def _nfc(val: Any) -> str:
    if val is None:
        return ""
    return unicodedata.normalize("NFC", str(val).strip())


def _split_sql_statements(sql_text: str) -> list[str]:
    clean_lines = [ln for ln in sql_text.splitlines() if not ln.strip().startswith("--")]
    joined = "\n".join(clean_lines)
    return [stmt.strip() for stmt in joined.split(";") if stmt.strip()]


def apply_migration(db: DualDatabaseAdapter, migration_path: Path) -> None:
    sql_text = migration_path.read_text(encoding="utf-8")
    stmts = _split_sql_statements(sql_text)
    with db.connect() as conn:
        cur = conn.cursor()
        for stmt in stmts:
            cur.execute(db._adapt_sql(stmt))


def load_seed_bundle(seeds_dir: Path) -> tuple[list[str], dict[str, list[dict[str, Any]]]]:
    bundle: dict[str, list[dict[str, Any]]] = {t: [] for t in LEGAL_TABLES}
    files = sorted(
        p for p in seeds_dir.glob("*.yaml") if p.is_file() and not p.name.startswith("_")
    )
    loaded_names: list[str] = []
    for fp in files:
        data = yaml.safe_load(fp.read_text(encoding="utf-8")) or {}
        if not isinstance(data, dict):
            continue
        loaded_names.append(fp.name)
        for tbl in LEGAL_TABLES:
            rows = data.get(tbl) or []
            if isinstance(rows, list):
                bundle[tbl].extend(r for r in rows if isinstance(r, dict))
    return loaded_names, bundle


def fetch_table_counts(db: DualDatabaseAdapter) -> dict[str, int]:
    counts: dict[str, int] = {}
    with db.connect() as conn:
        cur = conn.cursor()
        for tbl in LEGAL_TABLES:
            try:
                cur.execute(_COUNT_SQL[tbl])
                row = cur.fetchone()
                counts[tbl] = int(row[0]) if row else 0
            except Exception:
                counts[tbl] = 0
    return counts


def _upsert_bundle(cur: Any, db: DualDatabaseAdapter, bundle: dict[str, list[dict[str, Any]]], ts: str) -> None:
    for r in bundle["legal_documents"]:
        parent = _nfc(r.get("parent_doc_code")) or None
        cur.execute(
            db._adapt_sql(_UPSERT_LEGAL_DOC),
            (
                _nfc(r["doc_code"]).upper(),
                _nfc(r["official_number"]),
                _nfc(r["title"]),
                _nfc(r.get("doc_type") or "DECREE").upper(),
                _nfc(r.get("issuing_body")),
                _nfc(r.get("issue_date")),
                _nfc(r.get("effective_date")),
                _nfc(r.get("expiry_date")),
                _nfc(r.get("validity_status") or "ACTIVE").upper(),
                parent.upper() if parent else None,
                _nfc(r.get("rag_bucket") or "kb_vietnam_laws"),
                _nfc(r.get("summary_vi")),
                ts,
            ),
        )
    for r in bundle["legal_document_relations"]:
        cur.execute(
            db._adapt_sql(_UPSERT_DOC_REL),
            (
                _nfc(r["source_doc_code"]).upper(),
                _nfc(r["target_doc_code"]).upper(),
                _nfc(r["relation_type"]).upper(),
                _nfc(r.get("effective_date")),
                _nfc(r.get("affected_clauses")),
                _nfc(r.get("notes_vi")),
            ),
        )
    for r in bundle["industry_sectors"]:
        parent_s = _nfc(r.get("parent_sector_code")) or None
        cur.execute(
            db._adapt_sql(_UPSERT_SECTOR),
            (
                _nfc(r["sector_code"]).upper(),
                _nfc(r["sector_name_vi"]),
                parent_s.upper() if parent_s else None,
                int(r.get("level_depth") or 1),
                _nfc(r.get("vsic_prefix")),
                _nfc(r.get("description_vi")),
                int(r.get("is_seeded", 1)),
            ),
        )
    for r in bundle["legal_obligations"]:
        kws = r.get("required_doc_keywords") or []
        kws_norm = [_nfc(x).lower() for x in kws if _nfc(x)]
        cur.execute(
            db._adapt_sql(_UPSERT_OBLIGATION),
            (
                _nfc(r["obligation_code"]).upper(),
                _nfc(r["doc_code"]).upper(),
                _nfc(r.get("clause_ref")),
                _nfc(r["title_vi"]),
                _nfc(r["requirement_summary_vi"]),
                _nfc(r.get("frequency") or "CONTINUOUS").upper(),
                _nfc(r.get("mandatory_level") or "MANDATORY").upper(),
                _nfc(r.get("required_doc_prefix")).upper(),
                json.dumps(kws_norm, ensure_ascii=False),
                int(r.get("is_active", 1)),
            ),
        )
    for r in bundle["sector_obligation_map"]:
        cur.execute(
            db._adapt_sql(_UPSERT_SECTOR_OBL),
            (
                _nfc(r["sector_code"]).upper(),
                _nfc(r["obligation_code"]).upper(),
                _nfc(r.get("applicability_scope") or "ALL").upper(),
                _nfc(r.get("condition_note_vi")),
                _nfc(r.get("priority") or "HIGH").upper(),
            ),
        )
    for r in bundle["obligation_iso_clause_map"]:
        cur.execute(
            db._adapt_sql(_UPSERT_OBL_ISO),
            (
                _nfc(r["obligation_code"]).upper(),
                _nfc(r["iso_standard"]),
                _nfc(r["iso_clause"]),
                _nfc(r.get("iso_clause_title_vi")),
                _nfc(r.get("evidence_artifact_vi")),
            ),
        )


def seed_legal_matrix(
    db: DualDatabaseAdapter,
    *,
    seeds_dir: Path | None = None,
    migration_path: Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    s_dir = seeds_dir or (PROJECT_ROOT / "data" / "legal_seeds")
    m_path = migration_path or (PROJECT_ROOT / "migrations" / "001_add_legal_cte_matrix.sql")
    loaded_files, bundle = load_seed_bundle(s_dir)
    planned = {t: len(bundle[t]) for t in LEGAL_TABLES}
    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "seed_files": loaded_files,
            "planned_upserts": planned,
            "counts_after": fetch_table_counts(db),
        }

    apply_migration(db, m_path)
    counts_before = fetch_table_counts(db)
    ts = datetime.now().isoformat(timespec="seconds")
    with db.connect() as conn:
        cur = conn.cursor()
        _upsert_bundle(cur, db, bundle, ts)
    counts_after = fetch_table_counts(db)
    return {
        "ok": True,
        "dry_run": False,
        "seed_files": loaded_files,
        "planned_upserts": planned,
        "counts_before": counts_before,
        "counts_after": counts_after,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Seed 6-table SQL Multi-CTE Legal Matrix idempotently.")
    parser.add_argument("--db", default="data/iso_agent.db", help="Path to SQLite DB (ignored if POSTGRES active without --db).")
    parser.add_argument("--seeds", default="data/legal_seeds", help="Directory containing *.yaml seed files.")
    parser.add_argument("--migration", default="migrations/001_add_legal_cte_matrix.sql", help="SQL migration path.")
    parser.add_argument("--dry-run", action="store_true", help="Validate YAML seeds without modifying DB.")
    args = parser.parse_args(argv)

    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path
    seeds_dir = Path(args.seeds)
    if not seeds_dir.is_absolute():
        seeds_dir = PROJECT_ROOT / seeds_dir
    mig_path = Path(args.migration)
    if not mig_path.is_absolute():
        mig_path = PROJECT_ROOT / mig_path

    adapter = DualDatabaseAdapter(database_url="", sqlite_path=db_path)
    result = seed_legal_matrix(adapter, seeds_dir=seeds_dir, migration_path=mig_path, dry_run=args.dry_run)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
