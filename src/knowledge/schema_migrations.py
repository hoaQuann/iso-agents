"""Versioned Schema Migration Engine & FTS5 Search for Enterprise ISO CRM (4 Pillars).

Tất cả thao tác DB đi qua `DualDatabaseAdapter` với placeholder `?` (tương thích SQLite WAL & PostgreSQL).
Không dùng raw `sqlite3.connect()` và không nuốt exception im lặng.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import logging
from pathlib import Path
import re
import time
from typing import Any
import unicodedata

from src.core.settings import PROJECT_ROOT
from src.knowledge.db_adapter import DualDatabaseAdapter

logger = logging.getLogger("iso_agent.schema_migrations")

CURRENT_MIGRATION_VERSION = "003_enterprise_crm_4_pillars"

CRM_STANDARD_SUBFOLDERS: tuple[tuple[str, str], ...] = (
    ("SALES_DOCS", "01_Ho_So_Sales"),
    ("CUSTOMER_DOCS", "02_Tai_Lieu_Khach_Hang"),
    ("DELIVERY_DRAFTS", "03_Du_Thao_Delivery"),
    ("FINAL_HANDOVER", "04_Ban_Ban_Giao"),
)

PRIORITY_PROVIDER_ORGANIZATIONS: tuple[dict[str, Any], ...] = (
    {
        "org_id": "ORG-ISOCERT",
        "org_code": "ISOCERT",
        "org_name": "Công ty Cổ phần Chứng nhận và Giám định Quốc tế ISOCERT",
        "org_type": "CERT_BODY",
        "is_priority": 1,
        "priority_rank": 1,
    },
    {
        "org_id": "ORG-ISSQ",
        "org_code": "ISSQ",
        "org_name": "Viện Nghiên cứu Phát triển Tiêu chuẩn Chất lượng (Viện ISSQ)",
        "org_type": "CERT_BODY",
        "is_priority": 1,
        "priority_rank": 2,
    },
    {
        "org_id": "ORG-QUACERT",
        "org_code": "QUACERT",
        "org_name": "Trung tâm Chứng nhận Phù hợp QUACERT",
        "org_type": "CERT_BODY",
        "is_priority": 1,
        "priority_rank": 3,
    },
    {
        "org_id": "ORG-TQC",
        "org_code": "TQC",
        "org_name": "Trung tâm Kiểm nghiệm và Chứng nhận TQC CGLOBAL",
        "org_type": "CERT_BODY",
        "is_priority": 1,
        "priority_rank": 4,
    },
)

CAPABILITY_GROUPS: tuple[dict[str, Any], ...] = (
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
)

CAPABILITY_SUBTYPES: tuple[dict[str, str], ...] = (
    {"subtype_code": "CNHT", "group_code": "CN", "subtype_name_vi": "Chứng nhận hệ thống"},
    {"subtype_code": "CNSP", "group_code": "CN", "subtype_name_vi": "Chứng nhận sản phẩm"},
    {"subtype_code": "GĐHH", "group_code": "GĐ", "subtype_name_vi": "Giám định hàng hóa"},
    {"subtype_code": "GĐQT", "group_code": "GĐ", "subtype_name_vi": "Giám định quá trình sản xuất, quy trình"},
    {"subtype_code": "KĐKT", "group_code": "KĐ", "subtype_name_vi": "Kiểm định kỹ thuật máy móc"},
    {"subtype_code": "KĐMT", "group_code": "KĐ", "subtype_name_vi": "Kiểm định môi trường"},
    {"subtype_code": "TNTB", "group_code": "TN", "subtype_name_vi": "Thử nghiệm thiết bị"},
    {"subtype_code": "ĐTCG", "group_code": "ĐT", "subtype_name_vi": "Đào tạo chuyên gia"},
    {
        "subtype_code": "ĐTDN",
        "group_code": "ĐT",
        "subtype_name_vi": "Đào tạo, tư vấn tái cấu trúc và đào tạo nâng cao năng lực quản lý",
    },
    {"subtype_code": "HGTB", "group_code": "HG", "subtype_name_vi": "Dán tem chống hàng giả, hàng nhái"},
    {
        "subtype_code": "HGPL",
        "group_code": "HG",
        "subtype_name_vi": "Phối hợp doanh nghiệp cùng cơ quan chức năng xử lý vi phạm hàng giả",
    },
)

_SCHEMA_MIGRATIONS_DDL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version TEXT PRIMARY KEY,
    description TEXT NOT NULL DEFAULT '',
    checksum_sha256 TEXT NOT NULL DEFAULT '',
    applied_at TEXT NOT NULL,
    execution_ms REAL NOT NULL DEFAULT 0.0,
    status TEXT NOT NULL DEFAULT 'applied'
)
""".strip()

_SQLITE_FTS5_SETUP_STATEMENTS: tuple[str, ...] = (
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_document_catalog_fts USING fts5(
        doc_id UNINDEXED,
        category UNINDEXED,
        doc_code,
        title,
        summary_vi,
        tags_json,
        search_text_ascii,
        content='knowledge_document_catalog',
        content_rowid='id',
        tokenize='unicode61 remove_diacritics 2'
    )
    """.strip(),
    """
    CREATE TRIGGER IF NOT EXISTS trg_kdc_ai AFTER INSERT ON knowledge_document_catalog BEGIN
        INSERT INTO knowledge_document_catalog_fts(
            rowid, doc_id, category, doc_code, title, summary_vi, tags_json, search_text_ascii
        ) VALUES (
            new.id, new.doc_id, new.category, new.doc_code, new.title, new.summary_vi, new.tags_json, new.search_text_ascii
        );
    END
    """.strip(),
    """
    CREATE TRIGGER IF NOT EXISTS trg_kdc_ad AFTER DELETE ON knowledge_document_catalog BEGIN
        INSERT INTO knowledge_document_catalog_fts(
            knowledge_document_catalog_fts, rowid, doc_id, category, doc_code, title, summary_vi, tags_json, search_text_ascii
        ) VALUES (
            'delete', old.id, old.doc_id, old.category, old.doc_code, old.title, old.summary_vi, old.tags_json, old.search_text_ascii
        );
    END
    """.strip(),
    """
    CREATE TRIGGER IF NOT EXISTS trg_kdc_au AFTER UPDATE ON knowledge_document_catalog BEGIN
        INSERT INTO knowledge_document_catalog_fts(
            knowledge_document_catalog_fts, rowid, doc_id, category, doc_code, title, summary_vi, tags_json, search_text_ascii
        ) VALUES (
            'delete', old.id, old.doc_id, old.category, old.doc_code, old.title, old.summary_vi, old.tags_json, old.search_text_ascii
        );
        INSERT INTO knowledge_document_catalog_fts(
            rowid, doc_id, category, doc_code, title, summary_vi, tags_json, search_text_ascii
        ) VALUES (
            new.id, new.doc_id, new.category, new.doc_code, new.title, new.summary_vi, new.tags_json, new.search_text_ascii
        );
    END
    """.strip(),
    """
    CREATE VIRTUAL TABLE IF NOT EXISTS capability_scopes_fts USING fts5(
        scope_uid UNINDEXED,
        org_id UNINDEXED,
        cert_number,
        subtype_code,
        capability_name_vi,
        test_method_vi,
        standard_code,
        standard_code_norm,
        search_text_ascii,
        content='capability_scopes',
        content_rowid='id',
        tokenize='unicode61 remove_diacritics 2'
    )
    """.strip(),
    """
    CREATE TRIGGER IF NOT EXISTS trg_capability_scopes_ai AFTER INSERT ON capability_scopes BEGIN
        INSERT INTO capability_scopes_fts(
            rowid, scope_uid, org_id, cert_number, subtype_code, capability_name_vi,
            test_method_vi, standard_code, standard_code_norm, search_text_ascii
        ) VALUES (
            new.id, new.scope_uid, new.org_id, new.cert_number, new.subtype_code, new.capability_name_vi,
            new.test_method_vi, new.standard_code, new.standard_code_norm, new.search_text_ascii
        );
    END
    """.strip(),
    """
    CREATE TRIGGER IF NOT EXISTS trg_capability_scopes_ad AFTER DELETE ON capability_scopes BEGIN
        INSERT INTO capability_scopes_fts(
            capability_scopes_fts, rowid, scope_uid, org_id, cert_number, subtype_code, capability_name_vi,
            test_method_vi, standard_code, standard_code_norm, search_text_ascii
        ) VALUES (
            'delete', old.id, old.scope_uid, old.org_id, old.cert_number, old.subtype_code, old.capability_name_vi,
            old.test_method_vi, old.standard_code, old.standard_code_norm, old.search_text_ascii
        );
    END
    """.strip(),
    """
    CREATE TRIGGER IF NOT EXISTS trg_capability_scopes_au AFTER UPDATE ON capability_scopes BEGIN
        INSERT INTO capability_scopes_fts(
            capability_scopes_fts, rowid, scope_uid, org_id, cert_number, subtype_code, capability_name_vi,
            test_method_vi, standard_code, standard_code_norm, search_text_ascii
        ) VALUES (
            'delete', old.id, old.scope_uid, old.org_id, old.cert_number, old.subtype_code, old.capability_name_vi,
            old.test_method_vi, old.standard_code, old.standard_code_norm, old.search_text_ascii
        );
        INSERT INTO capability_scopes_fts(
            rowid, scope_uid, org_id, cert_number, subtype_code, capability_name_vi,
            test_method_vi, standard_code, standard_code_norm, search_text_ascii
        ) VALUES (
            new.id, new.scope_uid, new.org_id, new.cert_number, new.subtype_code, new.capability_name_vi,
            new.test_method_vi, new.standard_code, new.standard_code_norm, new.search_text_ascii
        );
    END
    """.strip(),
)

_SQLITE_FTS5_TEARDOWN_STATEMENTS: tuple[str, ...] = (
    "DROP TRIGGER IF EXISTS trg_capability_scopes_au",
    "DROP TRIGGER IF EXISTS trg_capability_scopes_ad",
    "DROP TRIGGER IF EXISTS trg_capability_scopes_ai",
    "DROP TRIGGER IF EXISTS trg_kdc_au",
    "DROP TRIGGER IF EXISTS trg_kdc_ad",
    "DROP TRIGGER IF EXISTS trg_kdc_ai",
    "DROP TABLE IF EXISTS capability_scopes_fts",
    "DROP TABLE IF EXISTS knowledge_document_catalog_fts",
)

MIGRATION_REGISTRY: tuple[dict[str, Any], ...] = (
    {
        "version": CURRENT_MIGRATION_VERSION,
        "description": "Enterprise ISO CRM 4 Pillars (crm_*, knowledge_document_catalog, provider_organizations/capability_* + FTS5, service_pricing_catalog/multi_org_quotes*, rbac_resource_grants)",
        "up_sql_path": PROJECT_ROOT / "migrations" / "003_enterprise_crm_4_pillars_up.sql",
        "down_sql_path": PROJECT_ROOT / "migrations" / "003_enterprise_crm_4_pillars_down.sql",
    },
)


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _compute_sql_checksum(sql_path: Path) -> str:
    normalized = sql_path.read_text(encoding="utf-8").replace("\r\n", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def _split_sql_statements(raw_sql: str, *, is_postgres: bool) -> list[str]:
    clean_lines = [ln for ln in raw_sql.splitlines() if not ln.strip().startswith("--")]
    joined = "\n".join(clean_lines)
    if is_postgres:
        joined = joined.replace(
            "id INTEGER PRIMARY KEY",
            "id BIGINT GENERATED BY DEFAULT AS IDENTITY PRIMARY KEY",
        )
    return [stmt.strip() for stmt in joined.split(";") if stmt.strip()]


def _table_exists(db: DualDatabaseAdapter, conn: Any, table_name: str) -> bool:
    cur = conn.cursor()
    if db.is_postgres:
        cur.execute(
            db._adapt_sql(
                "SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = ? LIMIT 1"
            ),
            (table_name,),
        )
    else:
        cur.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ? LIMIT 1",
            (table_name,),
        )
    return cur.fetchone() is not None


def _seed_enterprise_reference_data_conn(db: DualDatabaseAdapter, conn: Any) -> dict[str, int]:
    cur = conn.cursor()
    now = _now_iso()
    orgs_inserted = 0
    groups_inserted = 0
    subtypes_inserted = 0

    for org in PRIORITY_PROVIDER_ORGANIZATIONS:
        cur.execute(
            db._adapt_sql(
                """
                INSERT INTO provider_organizations (
                    org_id, org_code, org_name, org_type, is_priority, priority_rank,
                    is_active, metadata_json, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 1, '{}', ?, ?)
                ON CONFLICT(org_code) DO NOTHING
                """
            ),
            (
                org["org_id"],
                org["org_code"],
                org["org_name"],
                org["org_type"],
                org["is_priority"],
                org["priority_rank"],
                now,
                now,
            ),
        )
        orgs_inserted += max(0, int(cur.rowcount or 0))

    for grp in CAPABILITY_GROUPS:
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
        groups_inserted += max(0, int(cur.rowcount or 0))

    for sub in CAPABILITY_SUBTYPES:
        cur.execute(
            db._adapt_sql(
                """
                INSERT INTO capability_subtypes (subtype_code, group_code, subtype_name_vi)
                VALUES (?, ?, ?)
                ON CONFLICT(subtype_code) DO NOTHING
                """
            ),
            (sub["subtype_code"], sub["group_code"], sub["subtype_name_vi"]),
        )
        subtypes_inserted += max(0, int(cur.rowcount or 0))

    return {
        "organizations_seeded": orgs_inserted,
        "groups_seeded": groups_inserted,
        "subtypes_seeded": subtypes_inserted,
    }


def seed_enterprise_reference_data(db: DualDatabaseAdapter) -> dict[str, int]:
    """Nạp dữ liệu danh mục nền mặc định (4 tổ chức ưu tiên + 6 nhóm + 11 phân nhóm năng lực) một cách idempotent."""
    with db.connect() as conn:
        return _seed_enterprise_reference_data_conn(db, conn)


def upgrade_enterprise_schema(
    db: DualDatabaseAdapter,
    *,
    target_version: str = CURRENT_MIGRATION_VERSION,
    seed_defaults: bool = True,
) -> dict[str, Any]:
    """Nâng cấp schema có phiên bản & kiểm tra checksum (atomic transaction)."""
    known_versions = [m["version"] for m in MIGRATION_REGISTRY]
    if target_version not in known_versions:
        raise ValueError(f"Unknown target migration version: {target_version!r}")

    applied: list[str] = []
    already_applied: list[str] = []
    seed_summary: dict[str, int] = {"organizations_seeded": 0, "groups_seeded": 0, "subtypes_seeded": 0}

    with db.connect() as conn:
        cur = conn.cursor()
        cur.execute(_SCHEMA_MIGRATIONS_DDL)

        cur.execute("SELECT version, checksum_sha256, status FROM schema_migrations")
        existing_rows = {str(r[0]): (str(r[1] or ""), str(r[2] or "")) for r in cur.fetchall()}

        for spec in MIGRATION_REGISTRY:
            version = str(spec["version"])
            up_path = Path(spec["up_sql_path"])
            checksum = _compute_sql_checksum(up_path)

            if version in existing_rows:
                recorded_checksum, recorded_status = existing_rows[version]
                if recorded_checksum != checksum:
                    raise ValueError(
                        f"Checksum mismatch for applied migration '{version}': "
                        f"recorded={recorded_checksum[:12]}... current={checksum[:12]}..."
                    )
                if recorded_status == "applied":
                    already_applied.append(version)
                    if version == target_version:
                        break
                    continue

            t0 = time.perf_counter()
            raw_sql = up_path.read_text(encoding="utf-8")
            for stmt in _split_sql_statements(raw_sql, is_postgres=db.is_postgres):
                cur.execute(db._adapt_sql(stmt))

            if not db.is_postgres:
                for fts_stmt in _SQLITE_FTS5_SETUP_STATEMENTS:
                    cur.execute(fts_stmt)

            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 3)
            cur.execute(
                db._adapt_sql(
                    """
                    INSERT INTO schema_migrations (version, description, checksum_sha256, applied_at, execution_ms, status)
                    VALUES (?, ?, ?, ?, ?, 'applied')
                    ON CONFLICT(version) DO UPDATE SET
                        description = excluded.description,
                        checksum_sha256 = excluded.checksum_sha256,
                        applied_at = excluded.applied_at,
                        execution_ms = excluded.execution_ms,
                        status = excluded.status
                    """
                ),
                (version, spec["description"], checksum, _now_iso(), elapsed_ms),
            )
            applied.append(version)
            if version == target_version:
                break

        if seed_defaults:
            seed_summary = _seed_enterprise_reference_data_conn(db, conn)

    logger.info(
        "Enterprise schema upgrade complete: applied=%s already_applied=%s seed=%s",
        applied,
        already_applied,
        seed_summary,
    )
    return {
        "ok": True,
        "target_version": target_version,
        "applied": applied,
        "already_applied": already_applied,
        "seed_summary": seed_summary,
    }


def downgrade_enterprise_schema(
    db: DualDatabaseAdapter,
    *,
    target_version: str = "000",
) -> dict[str, Any]:
    """Rollback sạch các migration Enterprise CRM theo thứ tự ngược trong 1 transaction nguyên tử."""
    clean_target = str(target_version or "000").strip()
    known_versions = [m["version"] for m in MIGRATION_REGISTRY]
    full_reset = clean_target in {"000", "base", ""}
    if not full_reset and clean_target not in known_versions:
        raise ValueError(f"Unknown downgrade target_version: {target_version!r}")

    rolled_back: list[str] = []
    schema_table_dropped = False

    with db.connect() as conn:
        if not _table_exists(db, conn, "schema_migrations"):
            return {
                "ok": True,
                "target_version": clean_target,
                "rolled_back": [],
                "already_clean": True,
                "schema_table_dropped": False,
            }

        cur = conn.cursor()
        cur.execute("SELECT version FROM schema_migrations")
        applied_set = {str(r[0]) for r in cur.fetchall()}

        target_idx = -1 if full_reset else known_versions.index(clean_target)
        for idx in range(len(MIGRATION_REGISTRY) - 1, target_idx, -1):
            spec = MIGRATION_REGISTRY[idx]
            version = str(spec["version"])
            if version not in applied_set:
                continue

            if not db.is_postgres:
                for drop_fts in _SQLITE_FTS5_TEARDOWN_STATEMENTS:
                    cur.execute(drop_fts)

            down_path = Path(spec["down_sql_path"])
            raw_down_sql = down_path.read_text(encoding="utf-8")
            for stmt in _split_sql_statements(raw_down_sql, is_postgres=db.is_postgres):
                cur.execute(db._adapt_sql(stmt))

            cur.execute(db._adapt_sql("DELETE FROM schema_migrations WHERE version = ?"), (version,))
            rolled_back.append(version)

        if full_reset:
            cur.execute("SELECT COUNT(*) FROM schema_migrations")
            remaining = int((cur.fetchone() or (0,))[0] or 0)
            if remaining == 0:
                cur.execute("DROP TABLE IF EXISTS schema_migrations")
                schema_table_dropped = True

    logger.info(
        "Enterprise schema downgrade complete: target=%s rolled_back=%s schema_table_dropped=%s",
        clean_target,
        rolled_back,
        schema_table_dropped,
    )
    return {
        "ok": True,
        "target_version": clean_target,
        "rolled_back": rolled_back,
        "already_clean": len(rolled_back) == 0,
        "schema_table_dropped": schema_table_dropped,
    }


def _collect_sqlite_table_breakdown(conn: Any) -> dict[str, Any]:
    cur = conn.cursor()
    rows = cur.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'table' ORDER BY name"
    ).fetchall()
    base_tables: list[str] = []
    fts5_tables: list[str] = []
    shadow_tables: list[str] = []
    for name, sql in rows:
        tname = str(name)
        if tname == "sqlite_stat1":
            continue
        if any(tname.endswith(sfx) for sfx in ("_data", "_idx", "_docsize", "_config", "_content")):
            shadow_tables.append(tname)
            continue
        if "VIRTUAL TABLE" in str(sql or "").upper():
            fts5_tables.append(tname)
        else:
            base_tables.append(tname)
    return {
        "logical_total": len(base_tables) + len(fts5_tables),
        "base_count": len(base_tables),
        "fts5_count": len(fts5_tables),
        "shadow_count": len(shadow_tables),
        "base_tables": base_tables,
        "fts5_tables": fts5_tables,
    }


def get_migration_status(db: DualDatabaseAdapter) -> dict[str, Any]:
    """Kiểm tra trạng thái migration, số bảng và đồng bộ FTS5 mà không ghi/sửa DB."""
    applied_versions: list[dict[str, Any]] = []
    fts_sync: dict[str, dict[str, Any]] = {}
    table_breakdown: dict[str, Any] = {}

    with db.connect() as conn:
        cur = conn.cursor()
        has_migrations_table = _table_exists(db, conn, "schema_migrations")
        if has_migrations_table:
            cur.execute(
                "SELECT version, description, checksum_sha256, applied_at, execution_ms, status "
                "FROM schema_migrations ORDER BY applied_at ASC, version ASC"
            )
            for row in cur.fetchall():
                applied_versions.append(
                    {
                        "version": str(row[0]),
                        "description": str(row[1] or ""),
                        "checksum_sha256": str(row[2] or ""),
                        "applied_at": str(row[3] or ""),
                        "execution_ms": float(row[4] or 0.0),
                        "status": str(row[5] or ""),
                    }
                )

        if not db.is_postgres:
            table_breakdown = _collect_sqlite_table_breakdown(conn)
            for base_tbl, fts_tbl in (
                ("capability_scopes", "capability_scopes_fts"),
                ("knowledge_document_catalog", "knowledge_document_catalog_fts"),
            ):
                if _table_exists(db, conn, base_tbl) and _table_exists(db, conn, fts_tbl):
                    base_cnt = int((cur.execute(f'SELECT COUNT(*) FROM "{base_tbl}"').fetchone() or (0,))[0] or 0)
                    fts_cnt = int((cur.execute(f'SELECT COUNT(*) FROM "{fts_tbl}"').fetchone() or (0,))[0] or 0)
                    fts_sync[fts_tbl] = {
                        "base_count": base_cnt,
                        "fts_count": fts_cnt,
                        "in_sync": base_cnt == fts_cnt,
                    }

    applied_set = {item["version"] for item in applied_versions if item["status"] == "applied"}
    pending_versions = [m["version"] for m in MIGRATION_REGISTRY if m["version"] not in applied_set]

    return {
        "backend": "postgres" if db.is_postgres else "sqlite",
        "has_migrations_table": has_migrations_table,
        "current_target_version": CURRENT_MIGRATION_VERSION,
        "applied_versions": applied_versions,
        "pending_versions": pending_versions,
        "table_breakdown": table_breakdown,
        "fts_sync": fts_sync,
    }


def _sanitize_fts5_tokens(query: str) -> list[str]:
    """Chuẩn hóa NFC và trích xuất token chữ/số an toàn để không bao giờ gây lỗi cú pháp FTS5."""
    nfc = unicodedata.normalize("NFC", str(query or "").strip())
    if not nfc:
        return []
    return [tok for tok in re.findall(r"[^\W_]+", nfc, flags=re.UNICODE) if tok]


def _build_fts5_match_expr(tokens: list[str]) -> str:
    return " AND ".join(f'"{tok}"' for tok in tokens)


def search_capability_scopes_fts(
    db: DualDatabaseAdapter,
    query: str,
    *,
    org_code: str = "",
    subtype_code: str = "",
    include_expired: bool = False,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Tra cứu năng lực đa tổ chức qua FTS5 (SQLite) hoặc ILIKE (PostgreSQL), không bao giờ lỗi cú pháp."""
    tokens = _sanitize_fts5_tokens(query)
    if not tokens:
        return []

    safe_limit = max(1, min(200, int(limit or 20)))
    clean_org = unicodedata.normalize("NFC", str(org_code or "").strip()).upper()
    clean_sub = unicodedata.normalize("NFC", str(subtype_code or "").strip()).upper()

    extra_filters: list[str] = ["cs.is_active = 1", "po.is_active = 1"]
    extra_params: list[Any] = []
    if not include_expired:
        extra_filters.append("(cc.validity_status IS NULL OR cc.validity_status != 'EXPIRED')")
    if clean_org:
        extra_filters.append("UPPER(po.org_code) = ?")
        extra_params.append(clean_org)
    if clean_sub:
        extra_filters.append("UPPER(cs.subtype_code) = ?")
        extra_params.append(clean_sub)

    if db.is_postgres:
        like_clauses: list[str] = []
        like_params: list[Any] = []
        for tok in tokens:
            pat = f"%{tok}%"
            like_clauses.append(
                "(cs.capability_name_vi ILIKE ? OR cs.test_method_vi ILIKE ? "
                "OR cs.standard_code ILIKE ? OR cs.standard_code_norm ILIKE ? OR cs.search_text_ascii ILIKE ?)"
            )
            like_params.extend([pat, pat, pat, pat, pat])
        where_sql = " AND ".join(like_clauses + extra_filters)
        sql = f"""
            SELECT cs.scope_uid, cs.org_id, po.org_code, po.org_name, po.is_priority, po.priority_rank,
                   COALESCE(cs.cert_id, ''), cs.cert_number, cs.group_code, cs.subtype_code,
                   cs.capability_name_vi, cs.test_method_vi, cs.standard_code, cs.standard_code_norm,
                   cs.iaf_ea_code, cs.hs_code_hint,
                   COALESCE(cc.validity_status, ''), COALESCE(cc.expiry_date, ''),
                   COALESCE(cc.attachment_pdf_url, ''), COALESCE(cc.drive_web_link, '')
            FROM capability_scopes cs
            JOIN provider_organizations po ON po.org_id = cs.org_id
            LEFT JOIN capability_certificates cc ON cc.cert_id = cs.cert_id
            WHERE {where_sql}
            ORDER BY po.is_priority DESC, po.priority_rank ASC, cs.scope_uid ASC
            LIMIT ?
        """
        rows = db.fetchall(sql, tuple(like_params + extra_params + [safe_limit]))
    else:
        match_expr = _build_fts5_match_expr(tokens)
        where_sql = " AND ".join(["capability_scopes_fts MATCH ?"] + extra_filters)
        sql = f"""
            SELECT cs.scope_uid, cs.org_id, po.org_code, po.org_name, po.is_priority, po.priority_rank,
                   COALESCE(cs.cert_id, ''), cs.cert_number, cs.group_code, cs.subtype_code,
                   cs.capability_name_vi, cs.test_method_vi, cs.standard_code, cs.standard_code_norm,
                   cs.iaf_ea_code, cs.hs_code_hint,
                   COALESCE(cc.validity_status, ''), COALESCE(cc.expiry_date, ''),
                   COALESCE(cc.attachment_pdf_url, ''), COALESCE(cc.drive_web_link, '')
            FROM capability_scopes_fts
            JOIN capability_scopes cs ON cs.id = capability_scopes_fts.rowid
            JOIN provider_organizations po ON po.org_id = cs.org_id
            LEFT JOIN capability_certificates cc ON cc.cert_id = cs.cert_id
            WHERE {where_sql}
            ORDER BY po.is_priority DESC, po.priority_rank ASC, bm25(capability_scopes_fts) ASC
            LIMIT ?
        """
        rows = db.fetchall(sql, tuple([match_expr] + extra_params + [safe_limit]))

    return [
        {
            "scope_uid": str(r[0]),
            "org_id": str(r[1]),
            "org_code": str(r[2]),
            "org_name": str(r[3]),
            "is_priority": bool(r[4]),
            "priority_rank": int(r[5] or 100),
            "cert_id": str(r[6] or ""),
            "cert_number": str(r[7] or ""),
            "group_code": str(r[8] or ""),
            "subtype_code": str(r[9] or ""),
            "capability_name_vi": str(r[10] or ""),
            "test_method_vi": str(r[11] or ""),
            "standard_code": str(r[12] or ""),
            "standard_code_norm": str(r[13] or ""),
            "iaf_ea_code": str(r[14] or ""),
            "hs_code_hint": str(r[15] or ""),
            "validity_status": str(r[16] or ""),
            "expiry_date": str(r[17] or ""),
            "attachment_pdf_url": str(r[18] or ""),
            "drive_web_link": str(r[19] or ""),
        }
        for r in rows
    ]


def search_knowledge_catalog_fts(
    db: DualDatabaseAdapter,
    query: str,
    *,
    category: str = "",
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Tra cứu danh mục tài liệu Knowledge Hub qua FTS5 (SQLite) hoặc ILIKE (PostgreSQL)."""
    tokens = _sanitize_fts5_tokens(query)
    if not tokens:
        return []

    safe_limit = max(1, min(200, int(limit or 20)))
    clean_cat = unicodedata.normalize("NFC", str(category or "").strip()).upper()
    extra_filters: list[str] = []
    extra_params: list[Any] = []
    if clean_cat:
        extra_filters.append("UPPER(kdc.category) = ?")
        extra_params.append(clean_cat)

    if db.is_postgres:
        like_clauses: list[str] = []
        like_params: list[Any] = []
        for tok in tokens:
            pat = f"%{tok}%"
            like_clauses.append(
                "(kdc.doc_code ILIKE ? OR kdc.title ILIKE ? OR kdc.summary_vi ILIKE ? OR kdc.tags_json ILIKE ? OR kdc.search_text_ascii ILIKE ?)"
            )
            like_params.extend([pat, pat, pat, pat, pat])
        where_sql = " AND ".join(like_clauses + extra_filters)
        sql = f"""
            SELECT kdc.doc_id, kdc.doc_code, kdc.title, kdc.category, kdc.rag_bucket,
                   kdc.tags_json, kdc.summary_vi, kdc.drive_file_id, kdc.drive_web_link,
                   kdc.issuer_org, kdc.effective_date, kdc.expiry_date, kdc.validity_status,
                   kdc.publish_status, kdc.visibility_scope, kdc.required_permission, kdc.owner_id
            FROM knowledge_document_catalog kdc
            WHERE {where_sql}
            ORDER BY kdc.updated_at DESC
            LIMIT ?
        """
        rows = db.fetchall(sql, tuple(like_params + extra_params + [safe_limit]))
    else:
        match_expr = _build_fts5_match_expr(tokens)
        where_sql = " AND ".join(["knowledge_document_catalog_fts MATCH ?"] + extra_filters)
        sql = f"""
            SELECT kdc.doc_id, kdc.doc_code, kdc.title, kdc.category, kdc.rag_bucket,
                   kdc.tags_json, kdc.summary_vi, kdc.drive_file_id, kdc.drive_web_link,
                   kdc.issuer_org, kdc.effective_date, kdc.expiry_date, kdc.validity_status,
                   kdc.publish_status, kdc.visibility_scope, kdc.required_permission, kdc.owner_id
            FROM knowledge_document_catalog_fts
            JOIN knowledge_document_catalog kdc ON kdc.id = knowledge_document_catalog_fts.rowid
            WHERE {where_sql}
            ORDER BY bm25(knowledge_document_catalog_fts) ASC
            LIMIT ?
        """
        rows = db.fetchall(sql, tuple([match_expr] + extra_params + [safe_limit]))

    return [
        {
            "doc_id": str(r[0]),
            "doc_code": str(r[1] or ""),
            "title": str(r[2] or ""),
            "category": str(r[3] or ""),
            "rag_bucket": str(r[4] or ""),
            "tags_json": str(r[5] or "[]"),
            "summary_vi": str(r[6] or ""),
            "drive_file_id": str(r[7] or ""),
            "drive_web_link": str(r[8] or ""),
            "issuer_org": str(r[9] or ""),
            "effective_date": str(r[10] or ""),
            "expiry_date": str(r[11] or ""),
            "validity_status": str(r[12] or ""),
            "publish_status": str(r[13] or ""),
            "visibility_scope": str(r[14] or ""),
            "required_permission": str(r[15] or ""),
            "owner_id": str(r[16] or ""),
        }
        for r in rows
    ]
