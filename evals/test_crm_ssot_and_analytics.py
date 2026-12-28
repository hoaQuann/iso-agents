"""Comprehensive test suite for CRM SSOT Backfill, Write-Through Hooks, 5 SQL BI Views, Analytics & RBAC."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from typing import Any

import pytest

from src.core.user_auth import (
    AuthPrincipal,
    UserAuthStore,
    get_session_signing_secret,
    issue_session_token,
    normalize_permissions_for_role,
)
from src.crm import (
    ANALYTICS_VIEW_NAMES,
    VALID_EXPORT_DATASETS,
    CrmAnalyticsService,
    ensure_crm_360_schema,
    ensure_crm_analytics_views,
    get_unified_account_360,
    run_full_ssot_backfill,
    sync_crm_account_to_downstream,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.memory import ClientMemoryStore
from src.knowledge.persistent_store import PersistentWebMemoryStore
from src.sales.repository import apply_sales_migration

REPO_ROOT = Path(__file__).resolve().parents[1]
PUBLIC_DIR = REPO_ROOT / "public"

_VIEW_SELECT_SQL: dict[str, str] = {
    "v_crm_account_360_summary": "SELECT * FROM v_crm_account_360_summary",
    "v_crm_sales_pipeline_fact": "SELECT * FROM v_crm_sales_pipeline_fact",
    "v_crm_delivery_performance_fact": "SELECT * FROM v_crm_delivery_performance_fact",
    "v_crm_monthly_revenue_trend": "SELECT * FROM v_crm_monthly_revenue_trend",
    "v_crm_standards_strength_fact": "SELECT * FROM v_crm_standards_strength_fact",
}

_FORBIDDEN_JS_PATTERNS: tuple[tuple[str, str], ...] = (
    ("bare javascript: href", r"""href\s*=\s*["']\s*javascript:"""),
    ("eval() call", r"""\beval\s*\("""),
    ("new Function() call", r"""\bnew\s+Function\s*\("""),
    ("document.write() call", r"""\bdocument\.write\s*\("""),
)


def _mk_principal(
    user_id: str,
    username: str,
    role: str = "member",
    overrides: dict[str, Any] | None = None,
) -> AuthPrincipal:
    return AuthPrincipal(
        user_id=user_id,
        username=username,
        display_name=username,
        role="admin" if role == "admin" else "member",
        telegram_user_id="",
        owner_keys=frozenset({user_id, f"usr:{username}"}),
        primary_owner_id=f"usr:{username}",
        permissions=normalize_permissions_for_role(role, overrides),
    )


def _create_dummy_artifacts(tmp_path: Path) -> dict[str, Path]:
    sales_docx = tmp_path / "bao_gia_alpha.docx"
    sales_pdf = tmp_path / "bao_gia_alpha.pdf"
    sales_docx.write_bytes(b"PK-DOCX-SALES-ALPHA")
    sales_pdf.write_bytes(b"%PDF-1.4 SALES ALPHA")

    deliv_alpha_dir = tmp_path / "deliv_alpha"
    deliv_alpha_dir.mkdir(parents=True, exist_ok=True)
    (deliv_alpha_dir / "so_tay_chat_luong.docx").write_bytes(b"PK-DOCX-DELIV-ALPHA")
    (deliv_alpha_dir / "bieu_mau_iso.xlsx").write_bytes(b"PK-XLSX-DELIV-ALPHA")

    deliv_gamma_dir = tmp_path / "deliv_gamma"
    deliv_gamma_dir.mkdir(parents=True, exist_ok=True)
    (deliv_gamma_dir / "ho_so_gamma.docx").write_bytes(b"PK-DOCX-DELIV-GAMMA")

    return {
        "sales_docx": sales_docx,
        "sales_pdf": sales_pdf,
        "deliv_alpha_dir": deliv_alpha_dir,
        "deliv_gamma_dir": deliv_gamma_dir,
    }


def _seed_ssot_db(
    tmp_path: Path,
    *,
    db_name: str = "ssot_test.db",
    owner_a: str = "usr:sale_a",
    owner_b: str = "usr:sale_b",
    owner_e: str = "usr:expert_e",
) -> dict[str, Any]:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / db_name)
    apply_sales_migration(db)
    ClientMemoryStore(db=db)
    files = _create_dummy_artifacts(tmp_path)

    _insert_seed_companies(db, owner_a=owner_a, owner_b=owner_b)
    _insert_seed_sessions(db, files=files, owner_a=owner_a, owner_b=owner_b)
    _insert_seed_projects(db, files=files, owner_a=owner_a, owner_e=owner_e)
    _insert_seed_memory(db, owner_a=owner_a)
    return {"db": db, "files": files, "db_path": tmp_path / db_name}


def _insert_seed_companies(db: DualDatabaseAdapter, *, owner_a: str, owner_b: str) -> None:
    companies = [
        (
            "COMP_ALPHA",
            owner_a,
            "Công ty TNHH Alpha Tech",
            "0311112222",
            "MANUFACTURING",
            "SMALL",
            1,
            json.dumps({"tax_code": "0311112222", "headquarters_address": "123 Lê Lợi, Q1"}),
            "SAL-A1",
            "AGREED_FINAL",
            "2026-01-10T08:00:00",
            "2026-03-10T09:00:00",
        ),
        (
            "COMP_BETA",
            owner_b,
            "Công ty Cổ phần Beta Foods",
            "0399998888",
            "FOOD",
            "SMALL_TO_MEDIUM",
            1,
            json.dumps({"tax_code": "0399998888", "headquarters_address": "88 Võ Văn Tần, Q3"}),
            "SAL-B1",
            "CONTRACTED",
            "2026-03-01T08:00:00",
            "2026-03-20T14:00:00",
        ),
    ]
    for row in companies:
        db.execute(
            "INSERT INTO sales_companies (company_key, owner_id, company_name, tax_code, primary_group_key, "
            "scale_tier, site_count, profile_json, latest_session_id, latest_stage, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )


def _insert_seed_sessions(
    db: DualDatabaseAdapter,
    *,
    files: dict[str, Path],
    owner_a: str,
    owner_b: str,
) -> None:
    payload_a1 = {
        "customer_profile": {"tax_code": "0311112222", "company_name": "Công ty TNHH Alpha Tech"},
        "analysis": {"recommended_standards": ["ISO 9001:2015", "ISO 14001:2015"]},
        "exported_files": {"docx": str(files["sales_docx"]), "pdf": str(files["sales_pdf"])},
    }
    payload_a2 = {
        "customer_profile": {"tax_code": "0311112222", "company_name": "Công ty TNHH Alpha Tech"},
        "analysis": {"recommended_standards": ["ISO 9001:2015"]},
    }
    payload_b1 = {
        "customer_profile": {"tax_code": "0399998888", "company_name": "Công ty Cổ phần Beta Foods"},
        "analysis": {"recommended_standards": ["ISO 22000:2018"]},
    }
    sessions = [
        (
            "SAL-A1", owner_a, "COMP_ALPHA", "Công ty TNHH Alpha Tech", "AGREED_FINAL", 5.0,
            45_000_000.0, "ISO-ALPHA1", json.dumps(payload_a1, ensure_ascii=False), "{}",
            "2026-03-10T09:00:00", "2026-03-10T09:30:00",
        ),
        (
            "SAL-A2", owner_a, "COMP_ALPHA", "Công ty TNHH Alpha Tech", "QUOTED", 0.0,
            18_000_000.0, "", json.dumps(payload_a2, ensure_ascii=False), "{}",
            "2026-01-15T10:00:00", "2026-01-15T10:30:00",
        ),
        (
            "SAL-B1", owner_b, "COMP_BETA", "Công ty Cổ phần Beta Foods", "CONTRACTED", 8.0,
            30_000_000.0, "", json.dumps(payload_b1, ensure_ascii=False), "{}",
            "2026-03-20T14:00:00", "2026-03-20T14:30:00",
        ),
    ]
    for row in sessions:
        db.execute(
            "INSERT INTO sales_sessions (session_id, owner_id, company_key, company_name, lifecycle_status, "
            "discount_pct, total_vnd, linked_delivery_task_id, payload_json, milestones_json, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )


def _insert_seed_projects(
    db: DualDatabaseAdapter,
    *,
    files: dict[str, Path],
    owner_a: str,
    owner_e: str,
) -> None:
    prof_alpha = {
        "company_full_name": "Công ty TNHH Alpha Tech",
        "tax_code": "0311112222",
        "hq_address": "123 Lê Lợi, Q1",
        "management_systems": ["ISO 9001:2015", "ISO 14001:2015"],
        "scopes": {"assessment_scope": "Sản xuất linh kiện"},
    }
    prof_gamma = {
        "company_full_name": "Công ty Standalone Gamma",
        "tax_code": "0355556666",
        "hq_address": "45 Nguyễn Huệ, Q1",
        "management_systems": ["ISO 45001:2018"],
        "scopes": {"assessment_scope": "Xây dựng dân dụng"},
    }
    projects = [
        (
            "ISO-ALPHA1", "Công ty TNHH Alpha Tech", "0311112222",
            json.dumps(prof_alpha, ensure_ascii=False), "completed", str(files["deliv_alpha_dir"]),
            owner_a, "2026-03-15T08:00:00", "2026-03-18T17:00:00",
        ),
        (
            "ISO-GAMMA1", "Công ty Standalone Gamma", "0355556666",
            json.dumps(prof_gamma, ensure_ascii=False), "hitl_2_docs", str(files["deliv_gamma_dir"]),
            owner_e, "2026-02-10T08:00:00", "2026-02-12T11:00:00",
        ),
    ]
    for row in projects:
        db.execute(
            "INSERT INTO client_projects (task_id, company_name, tax_code, profile_json, status, "
            "output_dir, owner_id, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            row,
        )


def _insert_seed_memory(db: DualDatabaseAdapter, *, owner_a: str) -> None:
    db.execute(
        "INSERT INTO client_long_term_memory (memory_key, company_name, tax_code, profile_json, "
        "learned_facts_json, source_stage, owner_id, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            "0311112222",
            "Công ty TNHH Alpha Tech",
            "0311112222",
            json.dumps({"hq_address": "123 Lê Lợi, Q1", "industry_sector": "MANUFACTURING"}),
            json.dumps(["Nhà máy vận hành 2 ca", "Ưu tiên tài liệu song ngữ"], ensure_ascii=False),
            "delivery",
            owner_a,
            "2026-03-19T10:00:00",
        ),
    )


def _count_table(db: DualDatabaseAdapter, table: str) -> int:
    queries = {
        "crm_accounts": "SELECT COUNT(*) FROM crm_accounts",
        "crm_engagements": "SELECT COUNT(*) FROM crm_engagements",
        "service_pricing_catalog": "SELECT COUNT(*) FROM service_pricing_catalog",
        "crm_workspace_folders": "SELECT COUNT(*) FROM crm_workspace_folders",
        "crm_workspace_files": "SELECT COUNT(*) FROM crm_workspace_files",
    }
    return int((db.fetchone(queries[table]) or (0,))[0] or 0)


def _extract_list_payload(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return [dict(x) for x in payload]
    if isinstance(payload, dict):
        for key in ("items", "views", "results", "data"):
            val = payload.get(key)
            if isinstance(val, list):
                return [dict(x) for x in val]
    raise AssertionError(f"Unexpected list response payload: {payload!r}")


# ---------------------------------------------------------------------------
# 1. Backfill Dry-Run, Idempotent Commit (Local-First) & Unified 360 Service
# ---------------------------------------------------------------------------


def test_ssot_backfill_dry_run_and_idempotent_commit_local_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify dry-run writes 0 rows, 2x commit is idempotent, merges MST, preserves owners, and stays LOCAL_ONLY."""
    import src.crm.workspace_drive_service as ws_mod

    def _forbid_drive(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("DriveMCPClient must NEVER be invoked during local-first SSOT backfill!")

    monkeypatch.setattr(ws_mod, "DriveMCPClient", _forbid_drive)

    seeded = _seed_ssot_db(tmp_path)
    db: DualDatabaseAdapter = seeded["db"]
    ensure_crm_360_schema(db)
    ws_root = tmp_path / "ws_local"

    dry = run_full_ssot_backfill(db, dry_run=True, local_root=ws_root)
    assert dry["ok"] is True
    assert dry["dry_run"] is True
    assert dry["sales_companies_found"] == 2
    assert dry["sales_sessions_found"] == 3
    assert dry["delivery_projects_found"] == 2
    assert dry["memory_records_found"] == 1
    assert dry["pricing_items_planned"] > 0
    for tbl in ("crm_accounts", "crm_engagements", "service_pricing_catalog", "crm_workspace_folders"):
        assert _count_table(db, tbl) == 0, f"dry_run must write 0 rows into {tbl}"

    run1 = run_full_ssot_backfill(db, dry_run=False, local_root=ws_root)
    assert run1["ok"] is True
    assert run1["dry_run"] is False
    assert run1["views_created"] == 5
    assert run1["pricing_items_seeded"] == dry["pricing_items_planned"]

    snap1 = {
        tbl: _count_table(db, tbl)
        for tbl in ("crm_accounts", "crm_engagements", "service_pricing_catalog", "crm_workspace_folders", "crm_workspace_files")
    }
    assert snap1["crm_accounts"] == 3
    assert snap1["crm_engagements"] == 4
    assert snap1["service_pricing_catalog"] > 0
    assert snap1["crm_workspace_folders"] == 21
    assert snap1["crm_workspace_files"] >= 4

    run2 = run_full_ssot_backfill(db, dry_run=False, local_root=ws_root)
    assert run2["ok"] is True
    for tbl, expected in snap1.items():
        assert _count_table(db, tbl) == expected, f"2nd backfill created duplicates in {tbl}"

    acc_rows = db.fetchall("SELECT account_id, tax_code, owner_id FROM crm_accounts")
    by_tax = {str(r[1]): (str(r[0]), str(r[2])) for r in acc_rows}
    assert by_tax["0311112222"][1] == "usr:sale_a"
    assert by_tax["0399998888"][1] == "usr:sale_b"
    assert by_tax["0355556666"][1] == "usr:expert_e"

    alpha_id = by_tax["0311112222"][0]
    merged_eng = db.fetchone(
        "SELECT sales_session_id, delivery_task_id, lifecycle_status FROM crm_engagements WHERE customer_id = ? AND sales_session_id = 'SAL-A1'",
        (alpha_id,),
    )
    assert merged_eng is not None
    assert str(merged_eng[1]) == "ISO-ALPHA1"
    assert str(merged_eng[2]) == "COMPLETED"

    folder_statuses = db.fetchall("SELECT sync_status, drive_folder_id FROM crm_workspace_folders")
    assert all(str(r[0]) == "LOCAL_ONLY" and str(r[1]) == "" for r in folder_statuses)

    cat_groups = {
        str(r[0])
        for r in db.fetchall("SELECT DISTINCT activity_group FROM service_pricing_catalog")
    }
    assert {"CERTIFICATION", "TRAINING", "CONSULTING"}.issubset(cat_groups)


def test_ssot_backfill_unified_360_and_downstream_sync(tmp_path: Path) -> None:
    """Verify get_unified_account_360 cross-links Sales/Delivery/Memory with RBAC & downstream propagation."""
    seeded = _seed_ssot_db(tmp_path)
    db: DualDatabaseAdapter = seeded["db"]
    run_full_ssot_backfill(db, dry_run=False, seed_pricing=False, local_root=tmp_path / "ws_360")

    admin = _mk_principal("adm", "adm", "admin")
    member_a = _mk_principal("usr:sale_a", "sale_a", "member", {"can_use_sales": True})
    member_b = _mk_principal("usr:sale_b", "sale_b", "member", {"can_use_sales": True})

    alpha_id = str(db.fetchone("SELECT account_id FROM crm_accounts WHERE tax_code = '0311112222'")[0])
    u360 = get_unified_account_360(db, member_a, alpha_id)
    assert u360["account"]["owner_id"] == "usr:sale_a"
    assert {s["session_id"] for s in u360["sales_sessions"]} == {"SAL-A1", "SAL-A2"}
    assert [p["task_id"] for p in u360["delivery_projects"]] == ["ISO-ALPHA1"]
    assert "Nhà máy vận hành 2 ca" in u360["long_term_memory_facts"]
    assert len(u360["workspace_folders"]) == 7

    with pytest.raises(PermissionError):
        get_unified_account_360(db, member_b, alpha_id)
    with pytest.raises(PermissionError):
        get_unified_account_360(db, None, alpha_id)

    prop = sync_crm_account_to_downstream(
        db,
        {
            "account_id": alpha_id,
            "company_name": "Công ty TNHH Alpha Tech VN",
            "tax_code": "0311112222",
            "industry_sector": "MANUFACTURING",
            "address": "200 Điện Biên Phủ, Q3",
            "sales_company_key": "COMP_ALPHA",
        },
    )
    assert prop["ok"] is True
    assert prop["sales_companies_updated"] == 1
    assert prop["memory_records_updated"] == 1
    sc_name = str(db.fetchone("SELECT company_name FROM sales_companies WHERE company_key = 'COMP_ALPHA'")[0])
    mem_name = str(db.fetchone("SELECT company_name FROM client_long_term_memory WHERE memory_key = '0311112222'")[0])
    assert sc_name == "Công ty TNHH Alpha Tech VN"
    assert mem_name == "Công ty TNHH Alpha Tech VN"
    assert get_unified_account_360(db, admin, alpha_id)["account"]["account_id"] == alpha_id


# ---------------------------------------------------------------------------
# 2. Online WAL-Safe Backup Helper & Backfill CLI (`scripts/backfill_crm_ssot.py`)
# ---------------------------------------------------------------------------


def test_cli_wal_online_backup_and_runner(tmp_path: Path) -> None:
    """Verify backup_sqlite_online (WAL-safe + quick_check) and CLI --dry-run / --backup --commit."""
    from scripts.backfill_crm_ssot import backup_sqlite_online

    seeded = _seed_ssot_db(tmp_path, db_name="wal_source.db")
    src_path: Path = seeded["db_path"]
    dest_path = tmp_path / "backups" / "wal_copy.db"

    # Hold an active WAL connection with uncommitted-to-main-file WAL frames
    wal_conn = sqlite3.connect(src_path)
    try:
        wal_conn.execute("PRAGMA journal_mode=WAL")
        wal_conn.execute(
            "INSERT INTO sales_companies (company_key, owner_id, company_name, tax_code, created_at, updated_at) "
            "VALUES ('COMP_WAL', 'usr:sale_a', 'Công ty WAL Live', '0377771111', '2026-03-21T00:00:00', '2026-03-21T00:00:00')"
        )
        wal_conn.commit()
        out_path = backup_sqlite_online(src_path, dest_path)
    finally:
        wal_conn.close()

    assert out_path == dest_path
    assert dest_path.is_file()
    bak_conn = sqlite3.connect(dest_path)
    try:
        assert bak_conn.execute("PRAGMA quick_check").fetchall() == [("ok",)]
        src_cnt = sqlite3.connect(src_path).execute("SELECT COUNT(*) FROM sales_companies").fetchone()[0]
        bak_cnt = bak_conn.execute("SELECT COUNT(*) FROM sales_companies").fetchone()[0]
        assert bak_cnt == src_cnt == 3
    finally:
        bak_conn.close()

    script_path = REPO_ROOT / "scripts" / "backfill_crm_ssot.py"
    dry_proc = subprocess.run(
        [sys.executable, str(script_path), "--db", str(src_path), "--dry-run", "--no-pricing", "--json"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert dry_proc.returncode == 0, dry_proc.stderr
    dry_json = json.loads(dry_proc.stdout)
    assert dry_json["dry_run"] is True

    commit_proc = subprocess.run(
        [sys.executable, str(script_path), "--db", str(src_path), "--commit", "--backup", "--no-local-folders", "--no-pricing", "--json"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        check=False,
    )
    assert commit_proc.returncode == 0, commit_proc.stderr
    commit_json = json.loads(commit_proc.stdout)
    assert commit_json["ok"] is True
    assert commit_json["dry_run"] is False
    bak_files = list(src_path.parent.glob("wal_source.db.bak_pre_crm_ssot_*"))
    assert len(bak_files) >= 1


# ---------------------------------------------------------------------------
# 3. Live Write-Through Hooks (SalesRepository, ClientMemoryStore, CrmService)
# ---------------------------------------------------------------------------


def test_live_hook_sales_upsert_session_syncs_crm(tmp_path: Path) -> None:
    """Verify SalesRepository.upsert_session auto-syncs CRM account and engagement without overwriting owner."""
    from src.sales.repository import SalesRepository

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "hook_sales.db")
    repo = SalesRepository(db)
    member_a = _mk_principal("usr:sale_a", "sale_a", "member", {"can_use_sales": True})

    repo.upsert_company(
        member_a,
        company_key="HOOK_SALES",
        company_name="Công ty Hook Sales",
        tax_code="0316661111",
    )
    repo.upsert_session(
        member_a,
        session_id="SAL-LIVE-1",
        company_key="HOOK_SALES",
        company_name="Công ty Hook Sales",
        lifecycle_status="QUOTED",
        discount_pct=5.0,
        total_vnd=24_000_000.0,
        payload={
            "customer_profile": {"tax_code": "0316661111", "company_name": "Công ty Hook Sales"},
            "analysis": {"recommended_standards": ["ISO 9001:2015"]},
        },
    )

    acc = db.fetchone("SELECT account_id, owner_id FROM crm_accounts WHERE tax_code = '0316661111'")
    assert acc is not None
    assert str(acc[1]) == member_a.canonical_owner_id
    eng = db.fetchone(
        "SELECT customer_id, lifecycle_status FROM crm_engagements WHERE sales_session_id = 'SAL-LIVE-1'"
    )
    assert eng is not None
    assert str(eng[0]) == str(acc[0])
    assert str(eng[1]) == "QUOTED"


def test_live_hook_memory_save_project_merges_by_mst(tmp_path: Path) -> None:
    """Verify ClientMemoryStore.save_project merges into the SAME CRM account matched by MST."""
    from src.core.state import CompanyProfile, ScopeInfo
    from src.knowledge.memory import ClientMemoryStore as LiveMemoryStore
    from src.sales.repository import SalesRepository

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "hook_merge.db")
    repo = SalesRepository(db)
    mem = LiveMemoryStore(db=db)
    member_a = _mk_principal("usr:sale_a", "sale_a", "member", {"can_use_sales": True})

    repo.upsert_session(
        member_a,
        session_id="SAL-MERGE-1",
        company_key="MERGE_CO",
        company_name="Công ty Hook Merge",
        lifecycle_status="CONTRACTED",
        total_vnd=36_000_000.0,
        payload={"customer_profile": {"tax_code": "0316662222", "company_name": "Công ty Hook Merge"}},
    )
    out_dir = tmp_path / "hook_deliv_out"
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manual.docx").write_bytes(b"PK-HOOK-DOCX")

    mem.save_project(
        "ISO-MERGE-1",
        CompanyProfile(
            company_full_name="Công ty Hook Merge",
            tax_code="0316662222",
            hq_address="12 Pasteur, Q1",
            scopes=ScopeInfo(assessment_scope="Sản xuất thiết bị"),
            management_systems=["ISO 9001:2015"],
        ),
        status="hitl_2_docs",
        output_dir=str(out_dir),
        owner_id=member_a.canonical_owner_id,
    )

    acc_rows = db.fetchall("SELECT account_id, owner_id FROM crm_accounts WHERE tax_code = '0316662222'")
    assert len(acc_rows) == 1
    assert str(acc_rows[0][1]) == member_a.canonical_owner_id
    eng = db.fetchone(
        "SELECT customer_id, hitl_stage FROM crm_engagements WHERE delivery_task_id = 'ISO-MERGE-1'"
    )
    assert eng is not None
    assert str(eng[0]) == str(acc_rows[0][0])


def test_live_hook_crm_update_account_propagates_downstream(tmp_path: Path) -> None:
    """Verify CrmService.update_account propagates canonical edits back to sales_companies & client_long_term_memory."""
    from src.crm.crm_service import CrmAccountUpdate, CrmService
    from src.sales.repository import SalesRepository

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "hook_downstream.db")
    repo = SalesRepository(db)
    member_a = _mk_principal("usr:sale_a", "sale_a", "member", {"can_use_sales": True})

    repo.upsert_company(
        member_a,
        company_key="DOWN_CO",
        company_name="Công ty Trước Sửa",
        tax_code="0316663333",
    )
    repo.upsert_session(
        member_a,
        session_id="SAL-DOWN-1",
        company_key="DOWN_CO",
        company_name="Công ty Trước Sửa",
        payload={"customer_profile": {"tax_code": "0316663333", "company_name": "Công ty Trước Sửa"}},
    )
    db.execute(
        "INSERT INTO client_long_term_memory (memory_key, company_name, tax_code, profile_json, "
        "learned_facts_json, source_stage, owner_id, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        ("0316663333", "Công ty Trước Sửa", "0316663333", "{}", "[]", "delivery", member_a.canonical_owner_id, "2026-03-20T00:00:00"),
    )

    acc_id = str(db.fetchone("SELECT account_id FROM crm_accounts WHERE tax_code = '0316663333'")[0])
    CrmService(db).update_account(
        member_a,
        acc_id,
        CrmAccountUpdate(company_name="Công ty Sau Chuẩn Hóa", address="77 Trần Hưng Đạo, Q1", industry_sector="LOGISTICS"),
    )

    sc_name = str(db.fetchone("SELECT company_name FROM sales_companies WHERE company_key = 'DOWN_CO'")[0])
    mem_row = db.fetchone("SELECT company_name, profile_json FROM client_long_term_memory WHERE memory_key = '0316663333'")
    assert sc_name == "Công ty Sau Chuẩn Hóa"
    assert mem_row is not None
    assert str(mem_row[0]) == "Công ty Sau Chuẩn Hóa"
    assert "77 Trần Hưng Đạo" in str(mem_row[1])


# ---------------------------------------------------------------------------
# 4. 5 SQL BI Views & CrmAnalyticsService (Seasonality, RBAC, Exports)
# ---------------------------------------------------------------------------


def test_sql_bi_views_select_star_and_minimal_db(tmp_path: Path) -> None:
    """Execute plain SELECT * FROM <view> across all 5 BI views on both minimal and backfilled DBs."""
    minimal_db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "minimal_views.db")
    created_min = ensure_crm_analytics_views(minimal_db)
    assert tuple(created_min) == ANALYTICS_VIEW_NAMES
    for view_name in ANALYTICS_VIEW_NAMES:
        rows = minimal_db.fetchall(_VIEW_SELECT_SQL[view_name])
        assert isinstance(rows, list)

    seeded = _seed_ssot_db(tmp_path, db_name="full_views.db")
    full_db: DualDatabaseAdapter = seeded["db"]
    run_full_ssot_backfill(full_db, dry_run=False, seed_pricing=False, local_root=tmp_path / "ws_views")

    acc_rows = full_db.fetchall(_VIEW_SELECT_SQL["v_crm_account_360_summary"])
    sales_rows = full_db.fetchall(_VIEW_SELECT_SQL["v_crm_sales_pipeline_fact"])
    deliv_rows = full_db.fetchall(_VIEW_SELECT_SQL["v_crm_delivery_performance_fact"])
    trend_rows = full_db.fetchall(_VIEW_SELECT_SQL["v_crm_monthly_revenue_trend"])
    std_rows = full_db.fetchall(_VIEW_SELECT_SQL["v_crm_standards_strength_fact"])

    assert len(acc_rows) == 3
    assert len(sales_rows) == 3
    assert len(deliv_rows) == 2
    assert [str(r[0]) for r in trend_rows] == ["2026-01", "2026-03"]
    assert str(std_rows[0][0]) == "ISO 9001:2015"


def test_crm_analytics_executive_overview_and_rbac(tmp_path: Path) -> None:
    """Verify executive KPIs (peak_month, top_standard, win_rate_pct), funnel, experts & strict RBAC."""
    seeded = _seed_ssot_db(tmp_path, db_name="analytics_rbac.db")
    db: DualDatabaseAdapter = seeded["db"]
    run_full_ssot_backfill(db, dry_run=False, seed_pricing=False, local_root=tmp_path / "ws_analytics")

    svc = CrmAnalyticsService(db)
    admin = _mk_principal("adm", "adm", "admin")
    member_a = _mk_principal("usr:sale_a", "sale_a", "member", {"can_use_sales": True})
    member_b = _mk_principal("usr:sale_b", "sale_b", "member", {"can_use_sales": True})
    chat_only = _mk_principal(
        "usr:chat",
        "chat",
        "member",
        {"can_use_chat": True, "can_use_sales": False, "can_use_delivery": False},
    )

    with pytest.raises(PermissionError):
        svc.get_executive_overview(None)
    with pytest.raises(PermissionError):
        svc.get_executive_overview(chat_only)
    with pytest.raises(PermissionError):
        svc.list_sql_views_catalog(chat_only)

    ov_admin = svc.get_executive_overview(admin)
    kpis = ov_admin["kpis"]
    assert kpis["total_accounts"] == 3
    assert kpis["total_sales_sessions"] == 3
    assert kpis["total_quoted_vnd"] == 93_000_000.0
    assert kpis["contracted_vnd"] == 75_000_000.0
    assert kpis["win_rate_pct"] == pytest.approx(66.67, abs=0.05)
    assert kpis["peak_month"] == "2026-03"
    assert kpis["top_standard"] == "ISO 9001:2015"
    assert kpis["delivery_total"] == 2
    assert kpis["delivery_completed"] == 1
    assert len(ov_admin["expert_performance"]) >= 2
    assert sum(stage["count"] for stage in ov_admin["lifecycle_funnel"]) == kpis["total_engagements"]

    ov_2025 = svc.get_executive_overview(admin, year="2025")
    assert ov_2025["kpis"]["total_sales_sessions"] == 0

    ov_a = svc.get_executive_overview(member_a)
    assert ov_a["kpis"]["total_accounts"] == 1
    assert ov_a["kpis"]["total_sales_sessions"] == 2
    assert ov_a["kpis"]["total_quoted_vnd"] == 63_000_000.0
    assert ov_a["kpis"]["contracted_vnd"] == 45_000_000.0
    assert ov_a["kpis"]["win_rate_pct"] == 50.0
    assert ov_a["kpis"]["peak_month"] == "2026-03"

    ov_b = svc.get_executive_overview(member_b)
    assert ov_b["kpis"]["total_accounts"] == 1
    assert ov_b["kpis"]["total_sales_sessions"] == 1
    assert ov_b["kpis"]["total_quoted_vnd"] == 30_000_000.0
    assert ov_b["kpis"]["win_rate_pct"] == 100.0


def test_crm_analytics_exports_and_sql_catalog(tmp_path: Path) -> None:
    """Verify UTF-8-BOM CSV and JSON exports across all 5 datasets + RBAC scoping + SQL views catalog."""
    seeded = _seed_ssot_db(tmp_path, db_name="analytics_export.db")
    db: DualDatabaseAdapter = seeded["db"]
    run_full_ssot_backfill(db, dry_run=False, seed_pricing=False, local_root=tmp_path / "ws_export")

    svc = CrmAnalyticsService(db)
    admin = _mk_principal("adm", "adm", "admin")
    member_a = _mk_principal("usr:sale_a", "sale_a", "member", {"can_use_sales": True})

    with pytest.raises(PermissionError):
        svc.export_analytics_dataset(None, dataset="accounts_360")
    with pytest.raises(ValueError):
        svc.export_analytics_dataset(admin, dataset="invalid_ds")
    with pytest.raises(ValueError):
        svc.export_analytics_dataset(admin, dataset="accounts_360", fmt="xlsx")

    for ds in sorted(VALID_EXPORT_DATASETS):
        csv_bytes, csv_ct, csv_name = svc.export_analytics_dataset(admin, dataset=ds, fmt="csv")
        assert csv_bytes.startswith(b"\xef\xbb\xbf"), f"Missing UTF-8-BOM for dataset={ds}"
        assert "text/csv" in csv_ct
        assert csv_name.endswith(".csv")

        json_bytes, json_ct, json_name = svc.export_analytics_dataset(admin, dataset=ds, fmt="json")
        parsed = json.loads(json_bytes.decode("utf-8"))
        assert isinstance(parsed, list)
        assert "application/json" in json_ct
        assert json_name.endswith(".json")

    csv_a, _, _ = svc.export_analytics_dataset(member_a, dataset="accounts_360", fmt="csv")
    csv_a_text = csv_a.decode("utf-8-sig")
    assert "Alpha Tech" in csv_a_text
    assert "Beta Foods" not in csv_a_text

    catalog = svc.list_sql_views_catalog(admin)
    assert [item["view_name"] for item in catalog] == list(ANALYTICS_VIEW_NAMES)
    assert all(item["columns"] and "SELECT " in item["sample_sql"] for item in catalog)


# ---------------------------------------------------------------------------
# 5. REST API `/api/v1/crm/*` via FastAPI TestClient
# ---------------------------------------------------------------------------


@pytest.fixture
def ssot_api_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    from fastapi.testclient import TestClient

    import api.crm_routes as crm_routes
    import api.main as api_main
    import src.core.user_auth as ua_mod
    import src.knowledge.persistent_store as ps_mod
    from src.crm.crm_service import CrmService
    from src.crm.workspace_drive_service import WorkspaceDriveService

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "ssot_api.db")
    auth_store = UserAuthStore(adapter=db)
    mem_store = PersistentWebMemoryStore(adapter=db)

    users = {
        "admin": ("adm_ssot_api", "admin", {}),
        "member_a": ("mem_a_ssot", "member", {"can_use_sales": True, "can_use_delivery": False}),
        "member_b": ("mem_b_ssot", "member", {"can_use_sales": True, "can_use_delivery": False}),
        "chat_only": ("chat_ssot", "member", {"can_use_chat": True, "can_use_sales": False, "can_use_delivery": False}),
    }
    secret = get_session_signing_secret(auth_store.db)
    principals: dict[str, AuthPrincipal] = {}
    headers: dict[str, dict[str, str]] = {}
    for key, (uname, role, perms) in users.items():
        auth_store.create_user(username=uname, password="pw-ssot-api-123", role=role, permissions=perms)
        p = auth_store.authenticate(uname, "pw-ssot-api-123")
        assert p is not None
        principals[key] = p
        headers[key] = {"Authorization": f"Bearer {issue_session_token(p, secret=secret)}"}

    apply_sales_migration(db)
    ClientMemoryStore(db=db)
    files = _create_dummy_artifacts(tmp_path)
    owner_a = principals["member_a"].canonical_owner_id
    owner_b = principals["member_b"].canonical_owner_id
    _insert_seed_companies(db, owner_a=owner_a, owner_b=owner_b)
    _insert_seed_sessions(db, files=files, owner_a=owner_a, owner_b=owner_b)
    _insert_seed_projects(db, files=files, owner_a=owner_a, owner_e="usr:ssot_exp_e")
    _insert_seed_memory(db, owner_a=owner_a)
    run_full_ssot_backfill(db, dry_run=False, seed_pricing=False, local_root=tmp_path / "api_ws")

    crm_svc = CrmService(db)
    ws_svc = WorkspaceDriveService(db, drive_client=object(), local_root=tmp_path / "api_ws")
    monkeypatch.setattr(ua_mod, "_STORE_SINGLETON", auth_store)
    monkeypatch.setattr(api_main, "get_user_auth_store", lambda: auth_store)
    monkeypatch.setattr(api_main, "get_web_memory_store", lambda: mem_store)
    monkeypatch.setattr(ps_mod, "get_web_memory_store", lambda: mem_store)
    if hasattr(crm_routes, "get_crm_db"):
        monkeypatch.setattr(crm_routes, "get_crm_db", lambda: db)
        api_main.app.dependency_overrides[crm_routes.get_crm_db] = lambda: db
    if hasattr(crm_routes, "get_crm_service"):
        monkeypatch.setattr(crm_routes, "get_crm_service", lambda _db=None: crm_svc)
        api_main.app.dependency_overrides[crm_routes.get_crm_service] = lambda: crm_svc
    if hasattr(crm_routes, "get_workspace_service"):
        monkeypatch.setattr(crm_routes, "get_workspace_service", lambda _db=None: ws_svc)
        api_main.app.dependency_overrides[crm_routes.get_workspace_service] = lambda: ws_svc

    alpha_id = str(db.fetchone("SELECT account_id FROM crm_accounts WHERE tax_code = '0311112222'")[0])
    try:
        yield {
            "client": TestClient(api_main.app),
            "headers": headers,
            "alpha_id": alpha_id,
        }
    finally:
        api_main.app.dependency_overrides.clear()


def test_api_crm_unified_360_and_sync_endpoints(ssot_api_env: dict[str, Any]) -> None:
    """Verify GET /accounts/{id}/unified-360 and POST /sync/backfill RBAC & payloads."""
    from fastapi.testclient import TestClient

    client: TestClient = ssot_api_env["client"]
    h = ssot_api_env["headers"]
    alpha_id: str = ssot_api_env["alpha_id"]

    assert client.get(f"/api/v1/crm/accounts/{alpha_id}/unified-360").status_code == 401
    assert client.get(f"/api/v1/crm/accounts/{alpha_id}/unified-360", headers=h["member_b"]).status_code == 403

    r_360 = client.get(f"/api/v1/crm/accounts/{alpha_id}/unified-360", headers=h["member_a"])
    assert r_360.status_code == 200, r_360.text
    body = r_360.json()
    assert len(body["sales_sessions"]) == 2
    assert len(body["delivery_projects"]) == 1
    assert "Nhà máy vận hành 2 ca" in body["long_term_memory_facts"]

    assert client.post("/api/v1/crm/sync/backfill", json={"dry_run": True}).status_code == 401
    assert client.post(
        "/api/v1/crm/sync/backfill",
        json={"dry_run": True},
        headers=h["member_a"],
    ).status_code == 403
    r_sync = client.post(
        "/api/v1/crm/sync/backfill",
        json={"dry_run": True, "provision_local_folders": False, "seed_pricing": False},
        headers=h["admin"],
    )
    assert r_sync.status_code == 200, r_sync.text
    assert r_sync.json()["ok"] is True
    assert r_sync.json()["dry_run"] is True


def test_api_crm_bi_overview_export_and_sql_rbac(ssot_api_env: dict[str, Any]) -> None:
    """Verify GET /analytics/overview, /export (UTF-8-BOM CSV), and /sql-views RBAC (401/403/200)."""
    from fastapi.testclient import TestClient

    client: TestClient = ssot_api_env["client"]
    h = ssot_api_env["headers"]

    for path in (
        "/api/v1/crm/analytics/overview",
        "/api/v1/crm/analytics/export?dataset=accounts_360&fmt=csv",
        "/api/v1/crm/analytics/sql-views",
    ):
        assert client.get(path).status_code == 401
        assert client.get(path, headers=h["chat_only"]).status_code == 403

    ov_member = client.get("/api/v1/crm/analytics/overview", headers=h["member_a"])
    assert ov_member.status_code == 200, ov_member.text
    assert ov_member.json()["kpis"]["total_accounts"] == 1

    ov_admin = client.get("/api/v1/crm/analytics/overview", headers=h["admin"])
    assert ov_admin.status_code == 200, ov_admin.text
    assert ov_admin.json()["kpis"]["total_accounts"] == 3

    exp_resp = client.get("/api/v1/crm/analytics/export?dataset=accounts_360&fmt=csv", headers=h["member_a"])
    assert exp_resp.status_code == 200, exp_resp.text
    assert exp_resp.content.startswith(b"\xef\xbb\xbf")
    csv_txt = exp_resp.content.decode("utf-8-sig")
    assert "Alpha Tech" in csv_txt
    assert "Beta Foods" not in csv_txt

    views_resp = client.get("/api/v1/crm/analytics/sql-views", headers=h["admin"])
    assert views_resp.status_code == 200, views_resp.text
    view_items = _extract_list_payload(views_resp.json())
    assert [v["view_name"] for v in view_items] == list(ANALYTICS_VIEW_NAMES)


# ---------------------------------------------------------------------------
# 6. Frontend Wiring Check (`public/crm_analytics_dashboard.js` & `index.html`)
# ---------------------------------------------------------------------------


def test_frontend_bi_dashboard_wiring_and_syntax() -> None:
    """Verify node --check on BI dashboard JS, index.html mount, unified-360 badge & zero unsafe sinks."""
    node_bin = shutil.which("node")
    assert node_bin, "Node.js binary (`node`) is required to run `node --check`."

    dash_js = PUBLIC_DIR / "crm_analytics_dashboard.js"
    ws_js = PUBLIC_DIR / "crm_accounts_workspace.js"
    app_js = PUBLIC_DIR / "app.js"
    assert dash_js.is_file(), "Missing public/crm_analytics_dashboard.js"

    for js_path in (dash_js, ws_js, app_js):
        proc = subprocess.run([node_bin, "--check", str(js_path)], capture_output=True, text=True, check=False)
        assert proc.returncode == 0, f"node --check failed for {js_path.name}: {proc.stderr or proc.stdout}"

    assert "crmViewAnalytics" in app_js.read_text(encoding="utf-8"), "public/app.js missing crmViewAnalytics mapping"

    html = (PUBLIC_DIR / "index.html").read_text(encoding="utf-8")
    for marker in (
        'id="crmViewAnalytics"',
        'data-crm-view="analytics"',
        'data-crm-nav="analytics"',
        "crm_analytics_dashboard.js",
    ):
        assert marker in html, f"public/index.html missing {marker}"

    all_ids = re.findall(r'\bid=["\']([^"\']+)["\']', html)
    duplicates = sorted(el_id for el_id, count in Counter(all_ids).items() if count > 1)
    assert not duplicates, f"Duplicate HTML IDs in public/index.html: {duplicates}"

    dash_src = dash_js.read_text(encoding="utf-8")
    for marker in (
        'registerView("analytics"',
        "/api/v1/crm/analytics/overview",
        "/api/v1/crm/analytics/export",
        "/api/v1/crm/analytics/sql-views",
        "/api/v1/crm/sync/backfill",
        "esc(",
        "safeUrl(",
    ):
        assert marker in dash_src, f"crm_analytics_dashboard.js missing {marker}"
    for label, pattern in _FORBIDDEN_JS_PATTERNS:
        assert re.search(pattern, dash_src, re.IGNORECASE) is None, f"crm_analytics_dashboard.js has {label}"

    ws_src = ws_js.read_text(encoding="utf-8")
    assert "/unified-360" in ws_src
    assert "Lưu cục bộ" in ws_src or "LOCAL_ONLY" in ws_src
