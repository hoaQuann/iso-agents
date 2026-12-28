"""Offline black-box acceptance & regression tests for Milestone 1:
- Versioned Enterprise ISO CRM 4-Pillar Schema Migration (`003_enterprise_crm_4_pillars`)
- 42-Table Legacy DB Backward Compatibility & Clean Rollback (`downgrade_enterprise_schema`)
- SQLite FTS5 Trigger Sync & Accent-Insensitive / Special-Char Safe Search
- Granular Fail-Closed RBAC (`src/core/enterprise_rbac.py`)
- Offline Dry-Run / Mock Integration (`google_drive_iso`, `sales_iso_mcp`, VCB FX fallback)
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
from typing import Any

import httpx
import pytest

from scripts.seed_legal_matrix import seed_legal_matrix
from src.core.enterprise_rbac import (
    assert_can_manage_capability_doc,
    assert_can_manage_rbac_grant,
    assert_can_write_pricing_catalog,
    assert_crm_record_access,
    assert_quote_access,
    can_access_capability_doc,
    can_access_knowledge_doc,
    can_view_commercial_pricing,
    can_view_cost_price,
    filter_capability_docs_for_principal,
    filter_knowledge_docs_for_principal,
    get_effective_resource_grant,
    grant_resource_access,
    project_pricing_row_for_principal,
    project_quote_for_principal,
    resolve_business_persona,
    revoke_resource_access,
    validate_quote_discount_cap,
)
from src.core.housekeeping import _ensure_cron_checkpoint_table
from src.core.settings import PROJECT_ROOT, PlatformSettings
from src.core.user_auth import ADMIN_PRINCIPAL, AuthPrincipal, UserAuthStore, UserPermissions, normalize_permissions_for_role
from src.knowledge.autonomous_research_loop import ResearchQuestionQueueStore
from src.knowledge.db_adapter import DualDatabaseAdapter, reset_sqlite_wal_cache
from src.knowledge.ingestion import init_rag_schema
from src.knowledge.learning_store import LearningGovernanceStore
from src.knowledge.memory import ClientMemoryStore
from src.knowledge.persistent_store import PersistentWebMemoryStore
from src.knowledge.schema_migrations import (
    CAPABILITY_GROUPS,
    CAPABILITY_SUBTYPES,
    CRM_STANDARD_SUBFOLDERS,
    CURRENT_MIGRATION_VERSION,
    PRIORITY_PROVIDER_ORGANIZATIONS,
    downgrade_enterprise_schema,
    get_migration_status,
    search_capability_scopes_fts,
    search_knowledge_catalog_fts,
    upgrade_enterprise_schema,
)
from src.knowledge.staging_memory import KnowledgeStagingStore
from src.knowledge.web_staging_bridge import WebCrawlRegistryStore
from src.sales.exchange_rate import DEFAULT_FALLBACK_SELL, VietcombankRateService
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.protocols import SalesMCPServer
from src.sales.repository import SalesRepository
from src.tools.drive_tree_tools import GoogleDriveTreeService
from src.tools.python_tool_vault import PythonToolVault
from src.tools.sales_chat_tools import SALES_CHAT_TOOL_DECLARATIONS

EXPECTED_LEGACY_BASE_TABLES: frozenset[str] = frozenset(
    {
        "chat_artifacts",
        "client_long_term_memory",
        "client_projects",
        "code_improvement_proposals",
        "conversation_messages",
        "conversations",
        "cron_stage_checkpoints",
        "drive_sync_registry",
        "gateway_kv_state",
        "generated_documents",
        "industry_sectors",
        "knowledge_staging_buffer",
        "learning_audit_reports",
        "legal_document_relations",
        "legal_documents",
        "legal_obligations",
        "obligation_iso_clause_map",
        "operational_forms",
        "platform_users",
        "python_tool_vault",
        "python_tool_versions",
        "rag_chunks",
        "research_question_queue",
        "sales_agent_traces",
        "sales_companies",
        "sales_discount_approvals",
        "sales_hs_catalog",
        "sales_pricing_audit_log",
        "sales_rag_file_manifest",
        "sales_sessions",
        "sales_workflow_checkpoints",
        "sector_obligation_map",
        "session_summaries",
        "skill_failure_clusters",
        "skill_metrics_snapshots",
        "template_slot_maps",
        "tool_failure_events",
        "web_crawl_registry",
        "web_source_approval_queue",
    }
)

EXPECTED_LEGACY_FTS5_TABLES: frozenset[str] = frozenset(
    {
        "conversation_messages_fts",
        "rag_chunks_fts",
        "sales_hs_catalog_fts",
    }
)

NEW_ENTERPRISE_BASE_TABLES: frozenset[str] = frozenset(
    {
        "crm_customers",
        "crm_engagements",
        "crm_folder_nodes",
        "crm_folder_artifacts",
        "knowledge_document_catalog",
        "provider_organizations",
        "capability_groups",
        "capability_subtypes",
        "capability_certificates",
        "capability_certificate_legal_refs",
        "capability_scopes",
        "service_pricing_catalog",
        "multi_org_quotes",
        "multi_org_quote_items",
        "rbac_resource_grants",
    }
)

NEW_ENTERPRISE_FTS5_TABLES: frozenset[str] = frozenset(
    {
        "knowledge_document_catalog_fts",
        "capability_scopes_fts",
    }
)

NEW_ENTERPRISE_TRIGGERS: frozenset[str] = frozenset(
    {
        "trg_kdc_ai",
        "trg_kdc_ad",
        "trg_kdc_au",
        "trg_capability_scopes_ai",
        "trg_capability_scopes_ad",
        "trg_capability_scopes_au",
    }
)

LEGACY_SAMPLE_CHECK_SQL: dict[str, str] = {
    "rag_chunks": "SELECT chunk_id, bucket, source_file, content FROM rag_chunks WHERE chunk_id = 'CHUNK-LEGACY-1'",
    "sales_hs_catalog": "SELECT chunk_id, hs_code, title FROM sales_hs_catalog WHERE chunk_id = 'HS-LEGACY-1'",
    "legal_documents": "SELECT doc_code, official_number, validity_status FROM legal_documents WHERE doc_code = 'ND-15-2018-ND-CP'",
    "sales_sessions": "SELECT session_id, owner_id, company_name, total_vnd FROM sales_sessions WHERE session_id = 'SES-LEGACY-1'",
    "platform_users": "SELECT username, role, telegram_user_id FROM platform_users WHERE username = 'legacy_sales'",
    "conversations": "SELECT session_id, title, company_name FROM conversations WHERE session_id = 'CONV-LEGACY-1'",
    "client_projects": "SELECT task_id, company_name, owner_id FROM client_projects WHERE task_id = 'TASK-LEGACY-1'",
}


@pytest.fixture(autouse=True)
def _force_offline_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    reset_sqlite_wal_cache()


def _make_principal(
    *,
    user_id: str,
    username: str,
    role: str = "member",
    can_use_chat: bool = True,
    can_use_sales: bool = True,
    can_use_delivery: bool = True,
    can_view_pricing_catalog: bool = True,
    max_discount_pct: float = 10.0,
    tg_id: str = "",
) -> AuthPrincipal:
    canonical = "admin" if role == "admin" else f"usr:{username}"
    keys = {canonical, user_id}
    if tg_id:
        keys.update({f"tg:{tg_id}", f"TG-{tg_id}"})
    if role == "admin":
        keys.add("admin")
    perms = normalize_permissions_for_role(
        role,
        {
            "can_use_chat": can_use_chat,
            "can_use_sales": can_use_sales,
            "can_use_delivery": can_use_delivery,
            "can_view_pricing_catalog": can_view_pricing_catalog,
            "max_discount_pct": max_discount_pct,
        },
    )
    return AuthPrincipal(
        user_id=user_id,
        username=username,
        display_name=username,
        role="admin" if role == "admin" else "member",
        telegram_user_id=tg_id,
        owner_keys=frozenset(keys),
        primary_owner_id=canonical,
        permissions=perms,
    )


def _seed_42_legacy_db(tmp_path: Path, name: str = "legacy42.db") -> DualDatabaseAdapter:
    """Create an isolated temporary SQLite DB seeded with all 42 legacy logical tables & sample rows."""
    db_file = tmp_path / name
    db = DualDatabaseAdapter(database_url="", sqlite_path=db_file)

    auth_store = UserAuthStore(adapter=db)
    PersistentWebMemoryStore(adapter=db)
    ClientMemoryStore(db=db)
    init_rag_schema(db)
    KnowledgeStagingStore(adapter=db)
    ResearchQuestionQueueStore(adapter=db)
    WebCrawlRegistryStore(adapter=db)
    LearningGovernanceStore(adapter=db)
    PythonToolVault(adapter=db, seed_builtins=False)
    _ensure_cron_checkpoint_table(db)
    seed_legal_matrix(db)
    SalesRepository(adapter=db)

    now = "2026-12-28T05:00:00"
    auth_store.create_user(
        username="legacy_sales",
        password="password123",
        display_name="Legacy Sales",
        role="member",
        telegram_user_id="88001",
        permissions={"can_use_sales": True, "can_use_delivery": False, "max_discount_pct": 10.0},
    )
    with db.connect() as conn:
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO conversations (session_id, title, company_name, tax_code, active_task_id, status, workflow_state_json, created_at, updated_at, owner_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("CONV-LEGACY-1", "Hồ sơ ISO 9001", "Công ty Cổ phần Minh Tâm", "0101234567", "TASK-LEGACY-1", "active", "{}", now, now, "usr:legacy_sales"),
        )
        cur.execute(
            "INSERT INTO client_projects (task_id, company_name, tax_code, profile_json, status, output_dir, created_at, updated_at, owner_id) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("TASK-LEGACY-1", "Công ty Cổ phần Minh Tâm", "0101234567", "{}", "completed", "", now, now, "usr:legacy_sales"),
        )
        cur.execute(
            "INSERT INTO rag_chunks (chunk_id, bucket, source_file, chunk_index, content, metadata_json, embedding_json, embedding_model, embedding_dim) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("CHUNK-LEGACY-1", "kb_iso_standards", "ISO_9001_2015.md", 0, "Điều khoản 4.1 Bối cảnh tổ chức", "{}", "[0.1, 0.2]", "bge-m3", 2),
        )
        cur.execute(
            "INSERT INTO rag_chunks_fts (chunk_id, bucket, source_file, content) VALUES (?, ?, ?, ?)",
            ("CHUNK-LEGACY-1", "kb_iso_standards", "ISO_9001_2015.md", "Điều khoản 4.1 Bối cảnh tổ chức"),
        )
        cur.execute(
            "INSERT INTO sales_hs_catalog (chunk_id, hs_code, chapter, title, content, content_ascii, source_file, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("HS-LEGACY-1", "0901.21", "09", "Cà phê rang chưa khử cafein", "Cà phê rang xay đóng gói", "ca phe rang xay dong goi", "danh_muc_ma_hs_code.md", now),
        )
        cur.execute(
            "INSERT INTO sales_hs_catalog_fts (chunk_id, hs_code, title, content, content_ascii) VALUES (?, ?, ?, ?, ?)",
            ("HS-LEGACY-1", "0901.21", "Cà phê rang chưa khử cafein", "Cà phê rang xay đóng gói", "ca phe rang xay dong goi"),
        )
        cur.execute(
            "INSERT INTO sales_sessions (session_id, owner_id, company_key, company_name, lifecycle_status, discount_pct, total_vnd, linked_delivery_task_id, payload_json, milestones_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("SES-LEGACY-1", "usr:legacy_sales", "MST-0101234567", "Công ty Cổ phần Minh Tâm", "DRAFT_DEMO", 5.0, 25000000.0, "TASK-LEGACY-1", "{}", "{}", now, now),
        )
    return db


def _enable_fk_enforcement(monkeypatch: pytest.MonkeyPatch, db: DualDatabaseAdapter) -> None:
    """Wrap db.connect() so every SQLite connection runs with PRAGMA foreign_keys=ON verified."""
    orig_connect = db.connect

    @contextmanager
    def _fk_connect():
        with orig_connect() as conn:
            conn.execute("PRAGMA foreign_keys=ON")
            assert int(conn.execute("PRAGMA foreign_keys").fetchone()[0]) == 1
            yield conn

    monkeypatch.setattr(db, "connect", _fk_connect)


def _inspect_sqlite_objects(db: DualDatabaseAdapter) -> dict[str, Any]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT type, name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
    base_tables: set[str] = set()
    fts5_tables: set[str] = set()
    shadow_tables: set[str] = set()
    triggers: set[str] = set()
    indexes: set[str] = set()
    for obj_type, name, sql in rows:
        tname = str(name)
        if obj_type == "table":
            if tname == "sqlite_stat1":
                continue
            if any(tname.endswith(sfx) for sfx in ("_data", "_idx", "_docsize", "_config", "_content")):
                shadow_tables.add(tname)
            elif "VIRTUAL TABLE" in str(sql or "").upper():
                fts5_tables.add(tname)
            else:
                base_tables.add(tname)
        elif obj_type == "trigger":
            triggers.add(tname)
        elif obj_type == "index" and not tname.startswith("sqlite_autoindex_"):
            indexes.add(tname)
    return {
        "base_tables": base_tables,
        "fts5_tables": fts5_tables,
        "shadow_tables": shadow_tables,
        "triggers": triggers,
        "indexes": indexes,
    }


def _snapshot_legacy_samples(db: DualDatabaseAdapter) -> dict[str, list[tuple[Any, ...]]]:
    return {tbl: db.fetchall(sql) for tbl, sql in LEGACY_SAMPLE_CHECK_SQL.items()}


def _populate_enterprise_sample_rows(db: DualDatabaseAdapter) -> None:
    """Populate FK-linked sample records across all 15 new enterprise tables."""
    now = "2026-12-28T05:10:00"
    with db.connect() as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        cur = conn.cursor()
        cur.execute(
            "INSERT INTO crm_customers (customer_id, customer_code, short_name, company_name, tax_code, industry_sector_code, sales_company_key, owner_id, drive_root_folder_name, sync_status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("CUST-001", "DN001", "MINHTAM", "Công ty Cổ phần Minh Tâm", "0101234567", "FOOD_PACKAGED_BEVERAGE", "MST-0101234567", "usr:sales_a", "DN001_MINHTAM", "DRY_RUN", now, now),
        )
        cur.execute(
            "INSERT INTO crm_engagements (engagement_id, customer_id, engagement_code, service_type, activity_group, standards_json, sales_session_id, delivery_task_id, hitl_stage, lifecycle_status, owner_id, assigned_expert_id, folder_name, sync_status, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("ENG-001", "CUST-001", "NV2026_001", "ISO22000", "CERTIFICATION", '["ISO 22000:2018"]', "SES-LEGACY-1", "TASK-LEGACY-1", "HITL_2_DOCS", "IN_DELIVERY", "usr:sales_a", "usr:expert_a", "NV2026_001_ISO22000", "DRY_RUN", now, now),
        )
        cur.execute(
            "INSERT INTO crm_folder_nodes (node_id, customer_id, engagement_id, parent_node_id, tier_level, subfolder_role, folder_name, relative_path, drive_parent_root_label, sync_status, owner_id, created_at, updated_at) "
            "VALUES (?, ?, NULL, NULL, 1, 'CUSTOMER_ROOT', 'DN001_MINHTAM', 'DN001_MINHTAM', '99_DU_AN_KHACH_HANG_DAU_RA', 'DRY_RUN', 'usr:sales_a', ?, ?)",
            ("NODE-T1", "CUST-001", now, now),
        )
        cur.execute(
            "INSERT INTO crm_folder_nodes (node_id, customer_id, engagement_id, parent_node_id, tier_level, subfolder_role, folder_name, relative_path, drive_parent_root_label, sync_status, owner_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 2, 'ENGAGEMENT_ROOT', 'NV2026_001_ISO22000', 'DN001_MINHTAM/NV2026_001_ISO22000', '99_DU_AN_KHACH_HANG_DAU_RA', 'DRY_RUN', 'usr:sales_a', ?, ?)",
            ("NODE-T2", "CUST-001", "ENG-001", "NODE-T1", now, now),
        )
        for role, folder in CRM_STANDARD_SUBFOLDERS:
            cur.execute(
                "INSERT INTO crm_folder_nodes (node_id, customer_id, engagement_id, parent_node_id, tier_level, subfolder_role, folder_name, relative_path, drive_parent_root_label, sync_status, owner_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, 3, ?, ?, ?, '99_DU_AN_KHACH_HANG_DAU_RA', 'DRY_RUN', 'usr:sales_a', ?, ?)",
                (f"NODE-{role}", "CUST-001", "ENG-001", "NODE-T2", role, folder, f"DN001_MINHTAM/NV2026_001_ISO22000/{folder}", now, now),
            )
        cur.execute(
            "INSERT INTO crm_folder_artifacts (artifact_link_id, node_id, engagement_id, source_table, source_record_id, file_name, mime_type, sync_status, owner_id, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("ART-001", "NODE-DELIVERY_DRAFTS", "ENG-001", "generated_documents", "DOC-1", "SoTay_ChatLuong.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "DRY_RUN", "usr:sales_a", now, now),
        )
        cur.execute(
            "INSERT INTO knowledge_document_catalog (doc_id, doc_code, title, category, summary_vi, drive_file_id, drive_web_link, publish_status, visibility_scope, owner_id, search_text_ascii, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("KDC-001", "QCVN 01-1:2018", "Quy chuẩn kỹ thuật quốc gia về chất lượng nước sạch", "LEGAL", "Quy chuẩn kiểm nghiệm nước sạch sử dụng cho mục đích sinh hoạt", "drv-kdc-1", "https://drive.google.com/file/d/drv-kdc-1/view", "PUBLISHED", "GENERAL", "admin", "quy chuan nuoc sach qcvn 01 1 2018", now, now),
        )
        cur.execute(
            "INSERT INTO capability_certificates (cert_id, org_id, cert_number, doc_type, signed_date, is_perpetual, expiry_date, validity_status, publish_status, attachment_pdf_url, drive_file_id, drive_web_link, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("CERT-ISSQ-2944", "ORG-ISSQ", "2944/TB-SCT", "Thông báo", "2020-05-10", 1, "", "ACTIVE", "PUBLISHED", "https://example.local/2944.pdf", "drv-2944", "https://drive.google.com/file/d/drv-2944/view", now, now),
        )
        cur.execute(
            "INSERT INTO capability_certificate_legal_refs (ref_id, cert_id, legal_doc_number, legal_signed_date, legal_url, linked_legal_doc_code, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("REF-001", "CERT-ISSQ-2944", "107/2016/NĐ-CP", "2016-07-01", "https://thuvienphapluat.vn/107-2016", "ND-107-2016-ND-CP", now),
        )
        cur.execute(
            "INSERT INTO capability_scopes (scope_uid, org_id, cert_id, cert_number, group_code, subtype_code, capability_name_vi, test_method_vi, standard_code, standard_code_norm, search_text_ascii, is_active, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
            ("SCP-001", "ORG-ISSQ", "CERT-ISSQ-2944", "2944/TB-SCT", "CN", "CNSP", "Chứng nhận sản phẩm nước sạch sinh hoạt", "Thử nghiệm hóa lý và vi sinh", "QCVN 01-1:2018", "QCVN0112018", "chung nhan san pham nuoc sach sinh hoat qcvn 01 1 2018", now, now),
        )
        cur.execute(
            "INSERT INTO service_pricing_catalog (catalog_item_id, org_id, activity_group, service_code, service_name_vi, scale_tier, cost_price, sell_price, max_discount_pct, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("PRC-001", "ORG-ISOCERT", "CERTIFICATION", "ISO9001", "Chứng nhận ISO 9001:2015", "SMALL", 12000000.0, 22000000.0, 15.0, now, now),
        )
        cur.execute(
            "INSERT INTO multi_org_quotes (quote_id, quote_code, owner_id, customer_id, engagement_id, title_vi, display_currency, vcb_sell_rate, total_cost_vnd, total_sell_before_vat_vnd, total_sell_after_vat_vnd, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("QT-001", "BG-2026-001", "usr:sales_a", "CUST-001", "ENG-001", "Báo giá ISO 9001", "BOTH", 25940.0, 12000000.0, 22000000.0, 23100000.0, now, now),
        )
        cur.execute(
            "INSERT INTO multi_org_quote_items (quote_item_id, quote_id, org_id, catalog_item_id, activity_group, service_code, service_name_vi, quantity, unit_cost_vnd, unit_sell_vnd, discount_pct, max_discount_pct, line_cost_vnd, line_sell_vnd, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("QTI-001", "QT-001", "ORG-ISOCERT", "PRC-001", "CERTIFICATION", "ISO9001", "Chứng nhận ISO 9001:2015", 1.0, 12000000.0, 22000000.0, 5.0, 15.0, 12000000.0, 20900000.0, now, now),
        )
        cur.execute(
            "INSERT INTO rbac_resource_grants (grant_id, user_id, resource_type, resource_id, can_read, can_write, can_view_cost_price, granted_by, reason, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 1, 0, 0, 'admin', 'Sample grant for rollback test', ?, ?)",
            ("GRT-ROLLBACK-1", "usr:expert_a", "QUOTE", "QT-001", now, now),
        )


# =============================================================================
# 1. 42-Table Pre-Migration Compatibility, Upgrade, Idempotency & Checksum
# =============================================================================


def test_upgrade_on_42_table_legacy_db_preserves_all_legacy_data(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _seed_42_legacy_db(tmp_path, "upgrade42.db")
    _enable_fk_enforcement(monkeypatch, db)
    before = _inspect_sqlite_objects(db)
    assert before["base_tables"] == EXPECTED_LEGACY_BASE_TABLES
    assert before["fts5_tables"] == EXPECTED_LEGACY_FTS5_TABLES
    assert len(before["base_tables"]) + len(before["fts5_tables"]) == 42

    legacy_before = _snapshot_legacy_samples(db)

    # Verify PRAGMA foreign_keys=ON is enforced on every connection during upgrade
    res = upgrade_enterprise_schema(db)
    assert res["ok"] is True
    assert res["applied"] == [CURRENT_MIGRATION_VERSION]
    assert res["already_applied"] == []
    assert res["seed_summary"] == {
        "organizations_seeded": 4,
        "groups_seeded": 6,
        "subtypes_seeded": 11,
    }

    # Verify schema_migrations version & SHA-256 checksum
    up_sql_path = PROJECT_ROOT / "migrations" / "003_enterprise_crm_4_pillars_up.sql"
    expected_sha = hashlib.sha256(
        up_sql_path.read_text(encoding="utf-8").replace("\r\n", "\n").encode("utf-8")
    ).hexdigest()
    mig_row = db.fetchone(
        "SELECT version, checksum_sha256, status FROM schema_migrations WHERE version = ?",
        (CURRENT_MIGRATION_VERSION,),
    )
    assert mig_row is not None
    assert mig_row[0] == CURRENT_MIGRATION_VERSION
    assert mig_row[1] == expected_sha
    assert mig_row[2] == "applied"

    after = _inspect_sqlite_objects(db)
    assert EXPECTED_LEGACY_BASE_TABLES.issubset(after["base_tables"])
    assert EXPECTED_LEGACY_FTS5_TABLES.issubset(after["fts5_tables"])
    assert NEW_ENTERPRISE_BASE_TABLES.issubset(after["base_tables"])
    assert NEW_ENTERPRISE_FTS5_TABLES.issubset(after["fts5_tables"])
    assert "schema_migrations" in after["base_tables"]
    assert NEW_ENTERPRISE_TRIGGERS.issubset(after["triggers"])

    status = get_migration_status(db)
    assert status["has_migrations_table"] is True
    assert status["pending_versions"] == []
    assert status["table_breakdown"]["logical_total"] == 42 + 15 + 2 + 1  # 60 logical tables
    assert _snapshot_legacy_samples(db) == legacy_before


def test_upgrade_idempotency_and_checksum_drift_rejection(tmp_path: Path) -> None:
    db = _seed_42_legacy_db(tmp_path, "idempotent.db")
    first = upgrade_enterprise_schema(db)
    assert first["applied"] == [CURRENT_MIGRATION_VERSION]

    second = upgrade_enterprise_schema(db)
    assert second["ok"] is True
    assert second["applied"] == []
    assert second["already_applied"] == [CURRENT_MIGRATION_VERSION]
    assert second["seed_summary"] == {
        "organizations_seeded": 0,
        "groups_seeded": 0,
        "subtypes_seeded": 0,
    }

    # Tamper with checksum_sha256 -> re-upgrade must fail closed with ValueError
    db.execute(
        "UPDATE schema_migrations SET checksum_sha256 = ? WHERE version = ?",
        ("deadbeef" * 8, CURRENT_MIGRATION_VERSION),
    )
    with pytest.raises(ValueError, match="Checksum mismatch"):
        upgrade_enterprise_schema(db)

    with pytest.raises(ValueError, match="Unknown target migration version"):
        upgrade_enterprise_schema(db, target_version="999_invalid")


# =============================================================================
# 2. Clean Rollback (`downgrade_enterprise_schema`) & Round-Trip
# =============================================================================


def test_downgrade_unmigrated_is_noop_and_full_round_trip_preserves_42_tables(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = _seed_42_legacy_db(tmp_path, "rollback.db")
    _enable_fk_enforcement(monkeypatch, db)
    legacy_before = _snapshot_legacy_samples(db)
    before_objs = _inspect_sqlite_objects(db)

    # No-op on unmigrated DB
    noop = downgrade_enterprise_schema(db, target_version="000")
    assert noop["ok"] is True
    assert noop["already_clean"] is True
    assert noop["rolled_back"] == []
    assert noop["schema_table_dropped"] is False
    assert _inspect_sqlite_objects(db)["base_tables"] == EXPECTED_LEGACY_BASE_TABLES

    # Unknown downgrade target fails cleanly
    with pytest.raises(ValueError, match="Unknown downgrade target_version"):
        downgrade_enterprise_schema(db, target_version="999_unknown")

    # Upgrade + populate FK-linked enterprise records
    upgrade_enterprise_schema(db)
    _populate_enterprise_sample_rows(db)

    # Rollback with PRAGMA foreign_keys=ON enforced on every connection
    down_res = downgrade_enterprise_schema(db, target_version="000")
    assert down_res["ok"] is True
    assert down_res["already_clean"] is False
    assert down_res["rolled_back"] == [CURRENT_MIGRATION_VERSION]
    assert down_res["schema_table_dropped"] is True

    after_down = _inspect_sqlite_objects(db)
    assert after_down["base_tables"] == before_objs["base_tables"] == EXPECTED_LEGACY_BASE_TABLES
    assert after_down["fts5_tables"] == before_objs["fts5_tables"] == EXPECTED_LEGACY_FTS5_TABLES
    assert after_down["shadow_tables"] == before_objs["shadow_tables"]
    assert after_down["triggers"] == before_objs["triggers"]
    assert after_down["indexes"] == before_objs["indexes"]
    assert not (after_down["base_tables"] & NEW_ENTERPRISE_BASE_TABLES)
    assert not (after_down["fts5_tables"] & NEW_ENTERPRISE_FTS5_TABLES)
    assert not any(
        s.startswith(("capability_scopes_fts_", "knowledge_document_catalog_fts_"))
        for s in after_down["shadow_tables"]
    )
    assert "schema_migrations" not in after_down["base_tables"]
    assert _snapshot_legacy_samples(db) == legacy_before

    # Re-upgrade round-trip cleanly re-creates schema & re-seeds defaults
    re_up = upgrade_enterprise_schema(db)
    assert re_up["ok"] is True
    assert re_up["applied"] == [CURRENT_MIGRATION_VERSION]
    assert re_up["seed_summary"] == {
        "organizations_seeded": 4,
        "groups_seeded": 6,
        "subtypes_seeded": 11,
    }
    assert _snapshot_legacy_samples(db) == legacy_before


# =============================================================================
# 3. Domain Data, 2-Tier CRM Folders, 4 Priority Orgs & SQL CHECK Constraints
# =============================================================================


def test_domain_seeds_extensibility_crm_folders_and_check_constraints(tmp_path: Path) -> None:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "domain.db")
    upgrade_enterprise_schema(db)

    # 4 priority orgs + 6 capability groups + 11 subtypes seeded
    orgs = db.fetchall(
        "SELECT org_code, is_priority, priority_rank FROM provider_organizations ORDER BY priority_rank ASC"
    )
    assert orgs == [("ISOCERT", 1, 1), ("ISSQ", 1, 2), ("QUACERT", 1, 3), ("TQC", 1, 4)]
    assert len(PRIORITY_PROVIDER_ORGANIZATIONS) == 4
    assert db.fetchone("SELECT COUNT(*) FROM capability_groups")[0] == len(CAPABILITY_GROUPS) == 6
    assert db.fetchone("SELECT COUNT(*) FROM capability_subtypes")[0] == len(CAPABILITY_SUBTYPES) == 11

    # Extensible 5th partner testing lab
    now = "2026-12-28T05:12:00"
    db.execute(
        "INSERT INTO provider_organizations (org_id, org_code, org_name, org_type, is_priority, priority_rank, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, 0, 50, ?, ?)",
        ("ORG-QUATEST3", "QUATEST3", "Trung tâm Kỹ thuật Tiêu chuẩn Đo lường Chất lượng 3", "TESTING_LAB", now, now),
    )
    assert db.fetchone("SELECT org_type, is_priority FROM provider_organizations WHERE org_code = 'QUATEST3'") == ("TESTING_LAB", 0)

    # Populate CRM 2-tier folders, capability certs (perpetual + expiry), and quotes
    _populate_enterprise_sample_rows(db)

    # Capability cert perpetual vs expiry
    db.execute(
        "INSERT INTO capability_certificates (cert_id, org_id, cert_number, doc_type, signed_date, is_perpetual, expiry_date, validity_status, publish_status, attachment_pdf_url, drive_web_link, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        ("CERT-ISSQ-1026", "ORG-ISSQ", "1026/TĐC-HCHQ", "Giấy chứng nhận", "2024-04-25", 0, "2027-04-24", "ACTIVE", "PUBLISHED", "https://example.local/1026.pdf", "https://drive.google.com/file/d/1026/view", now, now),
    )
    perp = db.fetchone("SELECT is_perpetual, expiry_date, drive_web_link FROM capability_certificates WHERE cert_id = 'CERT-ISSQ-2944'")
    exp = db.fetchone("SELECT is_perpetual, expiry_date, attachment_pdf_url FROM capability_certificates WHERE cert_id = 'CERT-ISSQ-1026'")
    assert perp == (1, "", "https://drive.google.com/file/d/drv-2944/view")
    assert exp == (0, "2027-04-24", "https://example.local/1026.pdf")

    # 2-tier CRM folder structure + 4 canonical subfolders + Drive 99_DU_AN_KHACH_HANG_DAU_RA + Flow 2/6 links
    tier_rows = db.fetchall(
        "SELECT tier_level, subfolder_role, folder_name, relative_path, drive_parent_root_label "
        "FROM crm_folder_nodes ORDER BY tier_level ASC, folder_name ASC"
    )
    assert len(tier_rows) == 6
    assert tier_rows[0] == (1, "CUSTOMER_ROOT", "DN001_MINHTAM", "DN001_MINHTAM", "99_DU_AN_KHACH_HANG_DAU_RA")
    assert tier_rows[1] == (2, "ENGAGEMENT_ROOT", "NV2026_001_ISO22000", "DN001_MINHTAM/NV2026_001_ISO22000", "99_DU_AN_KHACH_HANG_DAU_RA")
    assert [(r[1], r[2]) for r in tier_rows[2:]] == list(CRM_STANDARD_SUBFOLDERS)
    eng = db.fetchone("SELECT sales_session_id, delivery_task_id, hitl_stage FROM crm_engagements WHERE engagement_id = 'ENG-001'")
    assert eng == ("SES-LEGACY-1", "TASK-LEGACY-1", "HITL_2_DOCS")

    # All 4 activity groups in service_pricing_catalog + multi_org_quote_items
    for idx, act_grp in enumerate(("TESTING", "CERTIFICATION", "TRAINING", "CONSULTING"), start=1):
        db.execute(
            "INSERT INTO service_pricing_catalog (catalog_item_id, org_id, activity_group, service_code, service_name_vi, scale_tier, cost_price, sell_price, max_discount_pct, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'ALL', ?, ?, ?, ?, ?)",
            (f"PRC-ACT-{idx}", "ORG-ISSQ", act_grp, f"SVC-{act_grp}", f"Dịch vụ {act_grp}", 5000000.0, 9000000.0, 12.0, now, now),
        )
    assert db.fetchone("SELECT COUNT(DISTINCT activity_group) FROM service_pricing_catalog")[0] == 4

    # SQL CHECK constraints reject negative prices, zero quantity, or out-of-range discounts
    with db.connect() as conn:
        conn.execute("PRAGMA foreign_keys=ON")
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO service_pricing_catalog (catalog_item_id, org_id, activity_group, service_code, service_name_vi, cost_price, sell_price, max_discount_pct, created_at, updated_at) "
                "VALUES ('PRC-BAD1', 'ORG-ISOCERT', 'TESTING', 'BAD1', 'Bad Cost', -1.0, 1000.0, 10.0, ?, ?)",
                (now, now),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO service_pricing_catalog (catalog_item_id, org_id, activity_group, service_code, service_name_vi, cost_price, sell_price, max_discount_pct, created_at, updated_at) "
                "VALUES ('PRC-BAD2', 'ORG-ISOCERT', 'TESTING', 'BAD2', 'Bad Disc', 100.0, 1000.0, 150.0, ?, ?)",
                (now, now),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO multi_org_quote_items (quote_item_id, quote_id, org_id, activity_group, service_code, service_name_vi, quantity, created_at, updated_at) "
                "VALUES ('QTI-BAD1', 'QT-001', 'ORG-ISOCERT', 'TESTING', 'BADQ', 'Zero Qty', 0.0, ?, ?)",
                (now, now),
            )
        with pytest.raises(sqlite3.IntegrityError):
            conn.execute(
                "INSERT INTO multi_org_quotes (quote_id, quote_code, requested_discount_pct, created_at, updated_at) "
                "VALUES ('QT-BAD', 'BG-BAD', -5.0, ?, ?)",
                (now, now),
            )


# =============================================================================
# 4. FTS5 Trigger Sync, Accent-Insensitive Vietnamese & Special-Char Safety
# =============================================================================


def test_fts5_trigger_sync_vietnamese_accent_insensitive_and_special_chars(tmp_path: Path) -> None:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "fts5.db")
    upgrade_enterprise_schema(db)
    now = "2026-12-28T05:15:00"

    # Insert certificates (one active, one expired) & scopes -> trigger AI
    db.execute(
        "INSERT INTO capability_certificates (cert_id, org_id, cert_number, validity_status, publish_status, created_at, updated_at) "
        "VALUES ('CERT-17025', 'ORG-ISOCERT', 'CNPH_45', 'ACTIVE', 'PUBLISHED', ?, ?)",
        (now, now),
    )
    db.execute(
        "INSERT INTO capability_certificates (cert_id, org_id, cert_number, validity_status, publish_status, created_at, updated_at) "
        "VALUES ('CERT-EXP', 'ORG-TQC', '2944/TB-SCT', 'EXPIRED', 'PUBLISHED', ?, ?)",
        (now, now),
    )
    db.execute(
        "INSERT INTO capability_scopes (scope_uid, org_id, cert_id, cert_number, group_code, subtype_code, capability_name_vi, test_method_vi, standard_code, standard_code_norm, search_text_ascii, is_active, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (
            "SCP-ACTIVE-1",
            "ORG-ISOCERT",
            "CERT-17025",
            "CNPH_45",
            "CN",
            "CNHT",
            "Chứng nhận hệ thống quản lý phòng thí nghiệm",
            "Đánh giá năng lực thử nghiệm",
            "ISO/IEC 17025:2017",
            "ISOIEC170252017",
            "chung nhan he thong quan ly phong thi nghiem",
            now,
            now,
        ),
    )
    db.execute(
        "INSERT INTO capability_scopes (scope_uid, org_id, cert_id, cert_number, group_code, subtype_code, capability_name_vi, test_method_vi, standard_code, standard_code_norm, search_text_ascii, is_active, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)",
        (
            "SCP-EXP-1",
            "ORG-TQC",
            "CERT-EXP",
            "2944/TB-SCT",
            "CN",
            "CNSP",
            "Chứng nhận hợp quy thực phẩm",
            "Kiểm nghiệm vi sinh",
            "QCVN 01-1:2018",
            "QCVN0112018",
            "chung nhan hop quy thuc pham",
            now,
            now,
        ),
    )
    db.execute(
        "INSERT INTO knowledge_document_catalog (doc_id, doc_code, title, category, summary_vi, tags_json, search_text_ascii, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "KDC-FTS-1",
            "QCVN 01-1:2018",
            "Quy chuẩn kỹ thuật nước sạch",
            "LEGAL",
            "Tài liệu hướng dẫn kiểm tra chất lượng nước ăn uống",
            '["QCVN", "nuoc sach"]',
            "quy chuan ky thuat nuoc sach",
            now,
            now,
        ),
    )

    sync_info = get_migration_status(db)["fts_sync"]
    assert sync_info["capability_scopes_fts"] == {"base_count": 2, "fts_count": 2, "in_sync": True}
    assert sync_info["knowledge_document_catalog_fts"] == {"base_count": 1, "fts_count": 1, "in_sync": True}

    # Accent-insensitive Vietnamese search
    acc_hits = search_capability_scopes_fts(db, "chung nhan he thong phong thi nghiem")
    assert [h["scope_uid"] for h in acc_hits] == ["SCP-ACTIVE-1"]

    kdc_hits = search_knowledge_catalog_fts(db, "huong dan kiem tra nuoc an uong")
    assert [h["doc_id"] for h in kdc_hits] == ["KDC-FTS-1"]

    # Special-character / punctuation queries never raise `fts5: syntax error`
    assert [h["scope_uid"] for h in search_capability_scopes_fts(db, "ISO/IEC 17025:2017")] == ["SCP-ACTIVE-1"]
    assert [h["scope_uid"] for h in search_capability_scopes_fts(db, "CNPH_45")] == ["SCP-ACTIVE-1"]
    assert search_capability_scopes_fts(db, "2944/TB-SCT", include_expired=False) == []
    assert [h["scope_uid"] for h in search_capability_scopes_fts(db, "2944/TB-SCT", include_expired=True)] == ["SCP-EXP-1"]
    assert [h["scope_uid"] for h in search_capability_scopes_fts(db, "QCVN 01-1:2018", include_expired=True)] == ["SCP-EXP-1"]
    assert [h["doc_id"] for h in search_knowledge_catalog_fts(db, "QCVN 01-1:2018")] == ["KDC-FTS-1"]

    for weird_query in ("///:::---", "", "   ", "***\"\"()[]", "---___///"):
        assert search_capability_scopes_fts(db, weird_query) == []
        assert search_knowledge_catalog_fts(db, weird_query) == []

    # Trigger AU (UPDATE)
    db.execute(
        "UPDATE capability_scopes SET capability_name_vi = ?, search_text_ascii = ? WHERE scope_uid = ?",
        (
            "Chứng nhận hiệu chuẩn thiết bị đo lường",
            "chung nhan hieu chuan thiet bi do luong",
            "SCP-ACTIVE-1",
        ),
    )
    db.execute(
        "UPDATE knowledge_document_catalog SET title = ?, search_text_ascii = ? WHERE doc_id = ?",
        ("Nghị định an toàn thực phẩm mới", "nghi dinh an toan thuc pham moi", "KDC-FTS-1"),
    )
    assert search_capability_scopes_fts(db, "phong thi nghiem") == []
    assert [h["scope_uid"] for h in search_capability_scopes_fts(db, "hieu chuan thiet bi")] == ["SCP-ACTIVE-1"]
    assert [h["doc_id"] for h in search_knowledge_catalog_fts(db, "an toan thuc pham")] == ["KDC-FTS-1"]
    assert [h["doc_id"] for h in search_knowledge_catalog_fts(db, "nghi dinh an toan thuc pham")] == ["KDC-FTS-1"]

    # Trigger AD (DELETE)
    db.execute("DELETE FROM capability_scopes WHERE scope_uid = 'SCP-ACTIVE-1'")
    db.execute("DELETE FROM knowledge_document_catalog WHERE doc_id = 'KDC-FTS-1'")
    assert search_capability_scopes_fts(db, "hieu chuan thiet bi") == []
    assert search_knowledge_catalog_fts(db, "an toan thuc pham") == []

    sync_after = get_migration_status(db)["fts_sync"]
    assert sync_after["capability_scopes_fts"] == {"base_count": 1, "fts_count": 1, "in_sync": True}
    assert sync_after["knowledge_document_catalog_fts"] == {"base_count": 0, "fts_count": 0, "in_sync": True}


# =============================================================================
# 5. Granular Fail-Closed RBAC (`src/core/enterprise_rbac.py`)
# =============================================================================


def test_rbac_fail_closed_personas_cost_redaction_and_grants(tmp_path: Path) -> None:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "rbac.db")
    upgrade_enterprise_schema(db)

    sales = _make_principal(
        user_id="USR-SALES-1",
        username="sales_a",
        can_use_sales=True,
        can_use_delivery=False,
        can_view_pricing_catalog=True,
        max_discount_pct=15.0,
    )
    sales_no_price = _make_principal(
        user_id="USR-SALES-NOPRICE",
        username="sales_restricted",
        can_use_sales=True,
        can_use_delivery=False,
        can_view_pricing_catalog=False,
        max_discount_pct=5.0,
    )
    expert = _make_principal(
        user_id="USR-EXPERT-1",
        username="expert_a",
        can_use_sales=False,
        can_use_delivery=True,
        can_view_pricing_catalog=False,
        max_discount_pct=0.0,
    )
    expert_other = _make_principal(
        user_id="USR-EXPERT-2",
        username="expert_b",
        can_use_sales=False,
        can_use_delivery=True,
    )
    hybrid = _make_principal(
        user_id="USR-HYBRID-1",
        username="hybrid_member",
        can_use_sales=True,
        can_use_delivery=True,
        can_view_pricing_catalog=True,
        max_discount_pct=10.0,
    )

    assert resolve_business_persona(None) == "restricted"
    assert resolve_business_persona(ADMIN_PRINCIPAL) == "admin"
    assert resolve_business_persona(sales) == "sales"
    assert resolve_business_persona(expert) == "expert"
    assert resolve_business_persona(hybrid) == "hybrid"

    pricing_row = {
        "catalog_item_id": "PRC-001",
        "service_code": "ISO9001",
        "cost_price": 12_000_000.0,
        "annual_surveillance_cost": 4_000_000.0,
        "sell_price": 22_000_000.0,
        "annual_surveillance_sell": 8_000_000.0,
        "max_discount_pct": 12.0,
    }
    quote_row = {
        "quote_id": "QT-001",
        "owner_id": "usr:sales_a",
        "total_cost_vnd": 12_000_000.0,
        "total_sell_before_vat_vnd": 22_000_000.0,
        "items": [
            {
                "quote_item_id": "QTI-001",
                "catalog_item_id": "PRC-001",
                "unit_cost_vnd": 12_000_000.0,
                "line_cost_vnd": 12_000_000.0,
                "unit_sell_vnd": 22_000_000.0,
                "line_sell_vnd": 22_000_000.0,
            }
        ],
    }

    # --- None / unauthenticated fails closed everywhere ---
    assert can_view_commercial_pricing(None, db) is False
    assert can_view_cost_price(None, db) is False
    for fn_call in (
        lambda: project_pricing_row_for_principal(pricing_row, None, db),
        lambda: project_quote_for_principal(quote_row, None, db),
        lambda: assert_can_write_pricing_catalog(None),
        lambda: assert_can_manage_capability_doc(None, db),
        lambda: assert_can_manage_rbac_grant(None),
        lambda: assert_crm_record_access(None, {"owner_id": "usr:sales_a"}, db),
        lambda: assert_quote_access(None, quote_row, db),
        lambda: validate_quote_discount_cap(None, 5.0, db=db),
    ):
        with pytest.raises(PermissionError):
            fn_call()

    # --- Admin: full cost + sell + write + grants ---
    admin_proj = project_pricing_row_for_principal(pricing_row, ADMIN_PRINCIPAL, db)
    assert admin_proj["cost_price"] == 12_000_000.0
    assert admin_proj["annual_surveillance_cost"] == 4_000_000.0
    assert admin_proj["sell_price"] == 22_000_000.0
    admin_q = project_quote_for_principal(quote_row, ADMIN_PRINCIPAL, db)
    assert admin_q["total_cost_vnd"] == 12_000_000.0
    assert admin_q["items"][0]["unit_cost_vnd"] == 12_000_000.0
    assert_can_write_pricing_catalog(ADMIN_PRINCIPAL)
    assert_can_manage_capability_doc(ADMIN_PRINCIPAL, db)
    assert_can_manage_rbac_grant(ADMIN_PRINCIPAL)
    assert validate_quote_discount_cap(ADMIN_PRINCIPAL, 80.0, item_max_discount_pct=12.0, db=db) == 100.0

    # --- Sales (with pricing catalog permission): sell visible, ALL *_cost* stripped, no catalog/cap write ---
    sales_proj = project_pricing_row_for_principal(pricing_row, sales, db)
    assert sales_proj["sell_price"] == 22_000_000.0
    assert sales_proj["max_discount_pct"] == 12.0
    assert not any("cost" in k.lower() for k in sales_proj)

    sales_q = project_quote_for_principal(quote_row, sales, db)
    assert sales_q["total_sell_before_vat_vnd"] == 22_000_000.0
    assert not any("cost" in k.lower() for k in sales_q)
    assert not any("cost" in k.lower() for k in sales_q["items"][0])

    with pytest.raises(PermissionError):
        assert_can_write_pricing_catalog(sales)
    with pytest.raises(PermissionError):
        assert_can_manage_capability_doc(sales, db)
    with pytest.raises(PermissionError):
        assert_can_manage_rbac_grant(sales)

    # --- Sales with can_view_pricing_catalog=False -> fail-closed on commercial pricing & discount ---
    assert can_view_commercial_pricing(sales_no_price, db) is False
    with pytest.raises(PermissionError):
        project_pricing_row_for_principal(pricing_row, sales_no_price, db)
    with pytest.raises(PermissionError):
        project_quote_for_principal({**quote_row, "owner_id": "usr:sales_restricted"}, sales_no_price, db)
    with pytest.raises(PermissionError):
        validate_quote_discount_cap(sales_no_price, 1.0, db=db)

    # --- Expert: denied pricing/quotes without grant, allowed capability doc management ---
    assert can_view_commercial_pricing(expert, db) is False
    with pytest.raises(PermissionError):
        project_pricing_row_for_principal(pricing_row, expert, db)
    with pytest.raises(PermissionError):
        project_quote_for_principal({**quote_row, "owner_id": "usr:expert_a"}, expert, db)
    assert_can_manage_capability_doc(expert, db)

    # --- Knowledge & Capability docs across Admin, Sales, Expert, Hybrid (no persona-collapse!) ---
    k_docs = [
        {"doc_id": "D-GEN", "publish_status": "PUBLISHED", "visibility_scope": "GENERAL"},
        {"doc_id": "D-SALES", "publish_status": "PUBLISHED", "visibility_scope": "SALES_ONLY"},
        {"doc_id": "D-EXPERT", "publish_status": "PUBLISHED", "visibility_scope": "EXPERT_ONLY"},
        {"doc_id": "D-ADMIN", "publish_status": "PUBLISHED", "visibility_scope": "ADMIN_ONLY"},
        {"doc_id": "D-RESTR", "publish_status": "PUBLISHED", "visibility_scope": "RESTRICTED"},
        {"doc_id": "D-DRAFT", "publish_status": "DRAFT", "visibility_scope": "GENERAL"},
    ]
    c_docs = [
        {"cert_id": "C-PUB", "publish_status": "PUBLISHED"},
        {"cert_id": "C-DRAFT", "publish_status": "DRAFT"},
        {"cert_id": "C-ARCH", "publish_status": "ARCHIVED"},
    ]
    assert filter_knowledge_docs_for_principal([], None, db) == []
    assert filter_capability_docs_for_principal(c_docs, None, db) == []
    assert {d["doc_id"] for d in filter_knowledge_docs_for_principal(k_docs, ADMIN_PRINCIPAL, db)} == {d["doc_id"] for d in k_docs}
    assert {d["doc_id"] for d in filter_knowledge_docs_for_principal(k_docs, sales, db)} == {"D-GEN", "D-SALES"}
    assert {d["doc_id"] for d in filter_knowledge_docs_for_principal(k_docs, expert, db)} == {"D-GEN", "D-EXPERT"}
    assert {d["doc_id"] for d in filter_knowledge_docs_for_principal(k_docs, hybrid, db)} == {"D-GEN", "D-SALES", "D-EXPERT"}

    assert {c["cert_id"] for c in filter_capability_docs_for_principal(c_docs, sales, db)} == {"C-PUB"}
    assert {c["cert_id"] for c in filter_capability_docs_for_principal(c_docs, expert, db)} == {"C-PUB", "C-DRAFT", "C-ARCH"}
    assert {c["cert_id"] for c in filter_capability_docs_for_principal(c_docs, hybrid, db)} == {"C-PUB", "C-DRAFT", "C-ARCH"}
    assert_can_manage_capability_doc(hybrid, db)

    # --- Explicit rbac_resource_grants: validation, active grant, expired grant, discount cap ---
    with pytest.raises(PermissionError):
        grant_resource_access(db, sales, user_id="usr:expert_a", resource_type="QUOTE", resource_id="QT-001", can_read=True)
    for bad_uid in ("", "   ", "*"):
        with pytest.raises(ValueError):
            grant_resource_access(db, ADMIN_PRINCIPAL, user_id=bad_uid, resource_type="QUOTE", resource_id="QT-001", can_read=True)

    # Grant Expert read access to QT-001 -> still stripped of *_cost* unless PRICING_COST grant exists
    grant_resource_access(
        db,
        ADMIN_PRINCIPAL,
        user_id="USR-EXPERT-1",
        resource_type="QUOTE",
        resource_id="QT-001",
        can_read=True,
        max_discount_pct_override=20.0,
        expires_at=(datetime.now() + timedelta(days=2)).isoformat(timespec="seconds"),
    )
    expert_q = project_quote_for_principal(quote_row, expert, db)
    assert expert_q["total_sell_before_vat_vnd"] == 22_000_000.0
    assert not any("cost" in k.lower() for k in expert_q)

    # Discount cap enforces min(item_max_discount_pct, effective_user_or_grant_cap)
    assert validate_quote_discount_cap(sales, 12.0, item_max_discount_pct=12.0, db=db) == 12.0
    with pytest.raises(PermissionError):
        validate_quote_discount_cap(sales, 12.5, item_max_discount_pct=12.0, db=db)
    assert validate_quote_discount_cap(expert, 12.0, item_max_discount_pct=12.0, db=db, resource_id="QT-001") == 12.0
    assert validate_quote_discount_cap(expert, 20.0, item_max_discount_pct=25.0, db=db, resource_id="QT-001") == 20.0
    with pytest.raises(PermissionError):
        validate_quote_discount_cap(expert, 20.1, item_max_discount_pct=25.0, db=db, resource_id="QT-001")
    with pytest.raises(ValueError):
        validate_quote_discount_cap(sales, -1.0, db=db)
    with pytest.raises(ValueError):
        validate_quote_discount_cap(sales, 101.0, db=db)

    # Grant PRICING_COST -> cost fields become visible; expired grant -> denied
    grant_resource_access(
        db,
        ADMIN_PRINCIPAL,
        user_id="USR-EXPERT-1",
        resource_type="PRICING_COST",
        resource_id="QT-001",
        can_read=True,
        can_view_cost_price=True,
    )
    expert_q_with_cost = project_quote_for_principal(quote_row, expert, db)
    assert expert_q_with_cost["total_cost_vnd"] == 12_000_000.0

    # Expired grant on RESTRICTED knowledge doc -> denied
    grant_resource_access(
        db,
        ADMIN_PRINCIPAL,
        user_id="USR-SALES-1",
        resource_type="KNOWLEDGE_DOC",
        resource_id="D-RESTR",
        can_read=True,
        expires_at="2020-01-01T00:00:00",
    )
    assert can_access_knowledge_doc(sales, {"doc_id": "D-RESTR", "publish_status": "PUBLISHED", "visibility_scope": "RESTRICTED"}, db) is False
    assert get_effective_resource_grant(db, sales, "KNOWLEDGE_DOC", "D-RESTR") is None

    # Revoke QUOTE grant -> denied again
    assert revoke_resource_access(db, ADMIN_PRINCIPAL, user_id="USR-EXPERT-1", resource_type="QUOTE", resource_id="QT-001") is True
    with pytest.raises(PermissionError):
        assert_quote_access(expert, quote_row, db)

    # --- Owner & assigned_expert_id isolation for CRM & quotes ---
    crm_eng = {
        "engagement_id": "ENG-001",
        "owner_id": "usr:sales_a",
        "assigned_expert_id": "USR-EXPERT-1",
    }
    assert_crm_record_access(sales, crm_eng, db)
    assert_crm_record_access(expert, crm_eng, db)
    with pytest.raises(PermissionError):
        assert_crm_record_access(expert_other, crm_eng, db)
    with pytest.raises(PermissionError):
        assert_crm_record_access(sales_no_price, crm_eng, db)
    with pytest.raises(PermissionError):
        assert_quote_access(sales_no_price, quote_row, db)


def test_rbac_expires_at_utc_nan_clamping_and_quote_item_mismatch(tmp_path: Path) -> None:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "rbac_edge.db")
    upgrade_enterprise_schema(db)

    sales = _make_principal(
        user_id="USR-EDGE-SALES",
        username="edge_sales",
        can_use_sales=True,
        can_use_delivery=False,
        can_view_pricing_catalog=True,
        max_discount_pct=15.0,
    )
    expert = _make_principal(
        user_id="USR-EDGE-EXP",
        username="edge_expert",
        can_use_sales=False,
        can_use_delivery=True,
        can_view_pricing_catalog=False,
        max_discount_pct=0.0,
    )

    # 1. expires_at UTC normalization (+07:00, Z, date-only, invalid-date fail-closed)
    g_plus7 = grant_resource_access(
        db,
        ADMIN_PRINCIPAL,
        user_id="USR-EDGE-EXP",
        resource_type="QUOTE",
        resource_id="QT-TZ-1",
        can_read=True,
        expires_at="2026-12-28T12:00:00+07:00",  # == 2026-12-28T05:00:00+00:00
    )
    assert g_plus7["expires_at"] == "2026-12-28T05:00:00+00:00"
    assert get_effective_resource_grant(db, expert, "QUOTE", "QT-TZ-1", now_iso="2026-12-28T04:30:00") is not None
    assert get_effective_resource_grant(db, expert, "QUOTE", "QT-TZ-1", now_iso="2026-12-28T06:00:00") is None

    grant_resource_access(
        db,
        ADMIN_PRINCIPAL,
        user_id="USR-EDGE-EXP",
        resource_type="KNOWLEDGE_DOC",
        resource_id="DOC-UTC-Z",
        can_read=True,
        expires_at="2026-12-28T08:00:00Z",
    )
    assert get_effective_resource_grant(db, expert, "KNOWLEDGE_DOC", "DOC-UTC-Z", now_iso="2026-12-28T07:30:00") is not None
    assert get_effective_resource_grant(db, expert, "KNOWLEDGE_DOC", "DOC-UTC-Z", now_iso="2026-12-28T10:00:00+07:00") is not None
    assert get_effective_resource_grant(db, expert, "KNOWLEDGE_DOC", "DOC-UTC-Z", now_iso="2026-12-28T08:00:01Z") is None

    g_date_only = grant_resource_access(
        db,
        ADMIN_PRINCIPAL,
        user_id="USR-EDGE-EXP",
        resource_type="CAPABILITY_DOC",
        resource_id="CERT-DAY",
        can_read=True,
        expires_at="2026-12-28",
    )
    assert g_date_only["expires_at"] == "2026-12-28T23:59:59+00:00"
    assert get_effective_resource_grant(db, expert, "CAPABILITY_DOC", "CERT-DAY", now_iso="2026-12-28T05:30:00") is not None
    assert get_effective_resource_grant(db, expert, "CAPABILITY_DOC", "CERT-DAY", now_iso="2026-12-29T00:00:00") is None

    with pytest.raises(ValueError):
        grant_resource_access(
            db,
            ADMIN_PRINCIPAL,
            user_id="USR-EDGE-EXP",
            resource_type="QUOTE",
            resource_id="QT-BAD-DATE",
            can_read=True,
            expires_at="invalid-date",
        )

    now = "2026-12-28T05:00:00+00:00"
    db.execute(
        "INSERT INTO rbac_resource_grants (grant_id, user_id, resource_type, resource_id, can_read, granted_by, expires_at, is_active, created_at, updated_at) "
        "VALUES ('GRT-MALFORMED', 'USR-EDGE-EXP', 'QUOTE', 'QT-MALFORMED', 1, 'admin', 'invalid-date', 1, ?, ?)",
        (now, now),
    )
    assert get_effective_resource_grant(db, expert, "QUOTE", "QT-MALFORMED", now_iso=now) is None

    # 2. NaN / inf fail-closed clamping on max_discount_pct & grant override
    for bad_pct in (float("nan"), float("inf"), float("-inf")):
        bad_sales = AuthPrincipal(
            user_id="USR-NAN-SALES",
            username="nan_sales",
            display_name="nan_sales",
            role="member",
            telegram_user_id="",
            owner_keys=frozenset({"usr:nan_sales", "USR-NAN-SALES"}),
            primary_owner_id="usr:nan_sales",
            permissions=UserPermissions(
                can_use_sales=True,
                can_use_delivery=False,
                can_view_pricing_catalog=True,
                max_discount_pct=bad_pct,
            ),
        )
        assert validate_quote_discount_cap(bad_sales, 0.0, item_max_discount_pct=20.0, db=db) == 0.0
        with pytest.raises(PermissionError):
            validate_quote_discount_cap(bad_sales, 1.0, item_max_discount_pct=20.0, db=db)
        assert validate_quote_discount_cap(sales, 0.0, item_max_discount_pct=bad_pct, db=db) == 0.0
        with pytest.raises(PermissionError):
            validate_quote_discount_cap(sales, 1.0, item_max_discount_pct=bad_pct, db=db)

    # Direct DB / non-finite override checks:
    # - grant_resource_access rejects NaN/inf with ValueError
    with pytest.raises(ValueError):
        grant_resource_access(
            db,
            ADMIN_PRINCIPAL,
            user_id="USR-EDGE-EXP",
            resource_type="QUOTE",
            resource_id="QT-NAN-API",
            can_read=True,
            max_discount_pct_override=float("nan"),
        )
    # - SQLite CHECK rejects non-numeric 'NaN' literal; SQLite stores float('nan') as NULL -> falls back to user cap (0.0)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO rbac_resource_grants (grant_id, user_id, resource_type, resource_id, can_read, max_discount_pct_override, granted_by, expires_at, is_active, created_at, updated_at) "
            "VALUES ('GRT-NAN-STR', 'USR-EDGE-EXP', 'QUOTE', 'QT-NAN-DB', 1, 'NaN', 'admin', '', 1, ?, ?)",
            (now, now),
        )
    db.execute(
        "INSERT INTO rbac_resource_grants (grant_id, user_id, resource_type, resource_id, can_read, max_discount_pct_override, granted_by, expires_at, is_active, created_at, updated_at) "
        "VALUES ('GRT-NAN-SQLITE', 'USR-EDGE-EXP', 'QUOTE', 'QT-NAN-SQLITE', 1, ?, 'admin', '', 1, ?, ?)",
        (float("nan"), now, now),
    )
    assert validate_quote_discount_cap(expert, 0.0, item_max_discount_pct=20.0, db=db, resource_id="QT-NAN-SQLITE") == 0.0
    with pytest.raises(PermissionError):
        validate_quote_discount_cap(expert, 1.0, item_max_discount_pct=20.0, db=db, resource_id="QT-NAN-SQLITE")

    # - Non-finite row returned from DB driver (e.g., PostgreSQL NaN/Inf) clamps fail-closed to 0.0 (never 100.0)
    class _NanGrantDB:
        def __init__(self, override_val: Any) -> None:
            self.override_val = override_val

        def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
            return [
                (
                    "GRT-NAN-PG",
                    "USR-EDGE-EXP",
                    "QUOTE",
                    "QT-NAN-PG",
                    1,
                    0,
                    0,
                    self.override_val,
                    "admin",
                    "pg nan edge",
                    "",
                    1,
                    now,
                    now,
                )
            ]

    for non_finite_row_val in (float("nan"), float("inf"), float("-inf"), "NaN"):
        fake_db: Any = _NanGrantDB(non_finite_row_val)
        eff_nan = get_effective_resource_grant(fake_db, expert, "QUOTE", "QT-NAN-PG", now_iso=now)
        assert eff_nan is not None
        assert eff_nan["max_discount_pct_override"] == 0.0
        assert validate_quote_discount_cap(expert, 0.0, item_max_discount_pct=20.0, db=fake_db, resource_id="QT-NAN-PG") == 0.0
        with pytest.raises(PermissionError):
            validate_quote_discount_cap(expert, 1.0, item_max_discount_pct=20.0, db=fake_db, resource_id="QT-NAN-PG")

    # 3. project_quote_for_principal rejects mismatched non-empty item["quote_id"]
    quote_obj = {
        "quote_id": "QT-EXPECTED",
        "owner_id": "usr:edge_sales",
        "total_cost_vnd": 10_000_000.0,
        "total_sell_before_vat_vnd": 15_000_000.0,
    }
    bad_items = [
        {"quote_item_id": "QTI-1", "quote_id": "QT-OTHER", "unit_sell_vnd": 15_000_000.0},
    ]
    with pytest.raises(ValueError, match="quote_id"):
        project_quote_for_principal(quote_obj, sales, db, items=bad_items)
    with pytest.raises(ValueError, match="quote_id"):
        project_quote_for_principal(quote_obj, ADMIN_PRINCIPAL, db, items=bad_items)


# =============================================================================
# 6. Offline Dry-Run Mock Checks (Drive, Sales MCP, VCB FX, LLM Schema Safety)
# =============================================================================


def test_offline_dry_run_mocks_zero_network_and_llm_schema_safety(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Block any real outbound HTTP via httpx.Client
    def _forbid_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("Real network HTTP call attempted during offline dry-run test!")

    monkeypatch.setattr(httpx.Client, "get", _forbid_network)
    monkeypatch.setattr(httpx.Client, "post", _forbid_network)

    # 1. VCB offline fallback without disk cache
    vcb = VietcombankRateService(cache_path=tmp_path / "missing_vcb_cache.json")
    fx = vcb.get_usd_rate(allow_network=False)
    assert fx.sell == DEFAULT_FALLBACK_SELL
    assert fx.source == "FALLBACK_OFFLINE"
    assert fx.is_live is False

    # 2. Local Google Drive mirror tree scan (`99_DU_AN_KHACH_HANG_DAU_RA`) with zero network
    local_drive = tmp_path / "local_drive"
    eng_dir = local_drive / "99_DU_AN_KHACH_HANG_DAU_RA" / "DN001_MINHTAM" / "NV2026_001_ISO9001"
    for _, sub_name in CRM_STANDARD_SUBFOLDERS:
        (eng_dir / sub_name).mkdir(parents=True, exist_ok=True)
    (eng_dir / "01_Ho_So_Sales" / "BaoGia_DN001.pdf").write_bytes(b"%PDF-1.4 mock")

    monkeypatch.setenv("GDRIVE_AUTH_MODE", "local")
    monkeypatch.setenv("GDRIVE_ROOT_FOLDER_ID", "")
    monkeypatch.setenv("GDRIVE_LOCAL_MIRROR_DIR", str(local_drive))
    offline_settings = PlatformSettings()
    drive_client = GoogleDriveTreeService()
    monkeypatch.setattr(drive_client, "settings", offline_settings)
    tree = drive_client.get_directory_tree()
    assert tree["mode"] == "local"
    assert any("DN001_MINHTAM" in n["path"] for n in tree["nodes"])
    assert any("BaoGia_DN001.pdf" in n["path"] for n in tree["nodes"])

    # 3. SalesMCPServer (`sales_iso_mcp`) offline call on temp DB + RBAC check
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "mcp_offline.db")
    orch = SalesAdvisorOrchestrator(db=db, router=None, allow_network_fx=False)
    mcp = SalesMCPServer(orch)
    sales = _make_principal(
        user_id="USR-MCP-SALES",
        username="mcp_sales",
        can_use_sales=True,
        can_use_delivery=False,
    )
    res = mcp.call_tool("get_vietcombank_usd_rate", {}, principal=sales)
    assert res["currency_code"] == "USD"
    assert float(res["sell"]) > 0
    assert "VND" in str(res["sell_formatted_vnd"])

    # Fail-closed when unauthenticated
    with pytest.raises(PermissionError):
        mcp.call_tool("get_vietcombank_usd_rate", {}, principal=None)  # type: ignore[arg-type]

    # 4. LLM tool schemas must NEVER expose RBAC fields
    forbidden_rbac_fields = {
        "owner_id",
        "user_role",
        "is_admin",
        "permissions",
        "can_view_cost_price",
        "max_discount_pct_override",
        "allowed_owner_ids",
    }
    all_tool_schemas = [
        *[t.get("parameters", {}) for t in SALES_CHAT_TOOL_DECLARATIONS],
        *[t.get("inputSchema", {}) for t in mcp.list_tools()],
    ]
    for schema in all_tool_schemas:
        props = set((schema.get("properties") or {}).keys())
        assert not (props & forbidden_rbac_fields), f"RBAC field leaked into LLM schema: {props & forbidden_rbac_fields}"
