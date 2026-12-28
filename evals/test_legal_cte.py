"""Unit tests for the 6-table SQL Multi-CTE Legal Matrix, YAML seeding, and RBAC enforcement."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from scripts.seed_legal_matrix import seed_legal_matrix
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.legal_cte_engine import (
    async_audit_enterprise_legal_gap,
    async_query_legal_vertical_and_matrix,
    audit_enterprise_legal_gap,
    query_legal_matrix_4cte,
    query_legal_vertical_lineage,
)


def _setup_temp_legal_db(tmp_path: Path) -> DualDatabaseAdapter:
    db_file = tmp_path / "test_legal.db"
    adapter = DualDatabaseAdapter(database_url="", sqlite_path=db_file)
    seed_legal_matrix(adapter)
    with adapter.connect() as conn:
        conn.execute(
            "CREATE TABLE IF NOT EXISTS client_projects ("
            "task_id TEXT PRIMARY KEY, company_name TEXT, owner_id TEXT, status TEXT)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS generated_documents ("
            "artifact_id TEXT PRIMARY KEY, task_id TEXT, doc_code TEXT, file_name TEXT, qa_passed INTEGER)"
        )
        conn.execute(
            "CREATE TABLE IF NOT EXISTS operational_forms ("
            "form_id TEXT PRIMARY KEY, task_id TEXT, status TEXT, form_json TEXT)"
        )
        conn.execute(
            "INSERT INTO client_projects (task_id, company_name, owner_id, status) VALUES (?, ?, ?, ?)",
            ("ISO-ADMIN-1", "Công ty Minh Phát", "admin", "completed"),
        )
        conn.execute(
            "INSERT INTO client_projects (task_id, company_name, owner_id, status) VALUES (?, ?, ?, ?)",
            ("ISO-USER-1", "Thực phẩm Xanh Mekong", "tg:123456", "completed"),
        )
        conn.execute(
            "INSERT INTO generated_documents (artifact_id, task_id, doc_code, file_name, qa_passed) VALUES (?, ?, ?, ?, ?)",
            ("DOC-1", "ISO-USER-1", "QT-TXNG-01", "QT_Truy_Xuat_Nguon_Goc.docx", 1),
        )
        conn.execute(
            "INSERT INTO operational_forms (form_id, task_id, status, form_json) VALUES (?, ?, ?, ?)",
            ("FRM-1", "ISO-USER-1", "approved", json.dumps({"form_code": "HSCB-01", "title": "Bản tự công bố sản phẩm"}, ensure_ascii=False)),
        )
    return adapter


def test_seed_idempotency(tmp_path: Path) -> None:
    adapter = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "idem.db")
    r1 = seed_legal_matrix(adapter)
    r2 = seed_legal_matrix(adapter)
    assert r1["ok"] is True and r2["ok"] is True
    assert r1["counts_after"] == r2["counts_after"]
    assert r2["counts_after"]["legal_documents"] >= 10
    assert r2["counts_after"]["industry_sectors"] >= 4


def test_vertical_validity_excludes_nd38_and_shows_amendments(tmp_path: Path) -> None:
    db = _setup_temp_legal_db(tmp_path)
    mat = query_legal_matrix_4cte(db, sector_code="FOOD_PACKAGED_BEVERAGE")
    assert mat["ok"] is True and mat["sector_seeded"] is True
    obl_codes = {o["obligation_code"] for o in mat["obligations"]}
    doc_codes = {o["doc_code"] for o in mat["obligations"]}
    assert "OBL-FOOD-LEGACY-ND38" not in obl_codes
    assert "ND-38-2012-ND-CP" not in doc_codes

    lineage = query_legal_vertical_lineage(db, law_keyword="An toàn thực phẩm")
    sup_codes = {d["doc_code"]: d for d in lineage["superseded_or_expired_documents"]}
    assert "ND-38-2012-ND-CP" in sup_codes
    assert any(r["replaced_by_doc_code"] == "ND-15-2018-ND-CP" for r in sup_codes["ND-38-2012-ND-CP"]["replacements"])

    act_codes = {d["doc_code"]: d for d in lineage["active_documents"]}
    assert "ND-15-2018-ND-CP" in act_codes
    assert any(a["amending_doc_code"] == "ND-155-2018-ND-CP" for a in act_codes["ND-15-2018-ND-CP"]["partial_amendments"])


def test_three_level_sector_inheritance_and_iso_matrix(tmp_path: Path) -> None:
    db = _setup_temp_legal_db(tmp_path)
    mat = query_legal_matrix_4cte(
        db,
        sector_code="FOOD_PACKAGED_BEVERAGE",
        iso_standards=["ISO 22000:2018", "ISO 9001:2015"],
    )
    levels = [h["sector_code"] for h in mat["sector_hierarchy"]]
    assert levels == ["ALL_ENTERPRISES", "MANUFACTURING_GENERAL", "FOOD_PACKAGED_BEVERAGE"]

    full_mat = query_legal_matrix_4cte(db, sector_code="FOOD_PACKAGED_BEVERAGE")
    src_sectors = {o["source_sector_code"] for o in full_mat["obligations"]}
    assert {"ALL_ENTERPRISES", "MANUFACTURING_GENERAL", "FOOD_PACKAGED_BEVERAGE"}.issubset(src_sectors)
    assert any(
        any(m["iso_standard"] == "ISO 22000:2018" for m in o["iso_mappings"])
        for o in mat["obligations"]
    )
    assert any(
        any(m["iso_standard"] == "ISO 9001:2015" for m in o["iso_mappings"])
        for o in mat["obligations"]
    )


def test_rbac_isolation_and_gap_detection(tmp_path: Path) -> None:
    db = _setup_temp_legal_db(tmp_path)
    denied = audit_enterprise_legal_gap(
        db,
        task_id="ISO-ADMIN-1",
        sector_code="INDUSTRIAL_PRECISION_MFG",
        owner_scope={"tg:123456"},
    )
    assert denied["ok"] is False
    assert denied["error"] == "RBAC_ACCESS_DENIED"
    assert "company_name" not in denied

    owner_ok = audit_enterprise_legal_gap(
        db,
        task_id="ISO-USER-1",
        sector_code="FOOD_PACKAGED_BEVERAGE",
        owner_scope={"tg:123456"},
    )
    assert owner_ok["ok"] is True
    covered_codes = {x["obligation_code"] for x in owner_ok["covered_obligations"]}
    assert "OBL-FOOD-TRACE-RECALL" in covered_codes
    assert "OBL-FOOD-SELF-DECL" in covered_codes
    assert owner_ok["missing_count"] >= 1

    admin_ok = audit_enterprise_legal_gap(
        db,
        task_id="ISO-ADMIN-1",
        sector_code="INDUSTRIAL_PRECISION_MFG",
        owner_scope=None,
    )
    assert admin_ok["ok"] is True
    assert admin_ok["company_name"] == "Công ty Minh Phát"


def test_must_cross_check_rag_and_unseeded_sector_fallback(tmp_path: Path) -> None:
    db = _setup_temp_legal_db(tmp_path)
    mat = query_legal_matrix_4cte(db, sector_code="FOOD_PACKAGED_BEVERAGE")
    assert mat["must_cross_check_rag"] is True

    unseeded = query_legal_matrix_4cte(db, sector_code="CONSTRUCTION_CIVIL")
    assert unseeded["ok"] is True
    assert unseeded["sector_seeded"] is False
    assert unseeded["must_cross_check_rag"] is True
    assert "FOOD_PACKAGED_BEVERAGE" in unseeded["available_seeded_sectors"]


def test_async_wrappers(tmp_path: Path) -> None:
    db = _setup_temp_legal_db(tmp_path)
    res_mat = asyncio.run(
        async_query_legal_vertical_and_matrix(db, sector_code="FOOD_PACKAGED_BEVERAGE", law_keyword="tự công bố")
    )
    assert res_mat["ok"] is True and res_mat["obligations_count"] >= 1

    res_lin = asyncio.run(async_query_legal_vertical_and_matrix(db, law_keyword="An toàn thực phẩm"))
    assert res_lin["ok"] is True and res_lin["must_cross_check_rag"] is True

    res_gap = asyncio.run(
        async_audit_enterprise_legal_gap(db, task_id="ISO-USER-1", sector_code="FOOD_PACKAGED_BEVERAGE", owner_scope=None)
    )
    assert res_gap["ok"] is True and res_gap["coverage_pct"] > 0.0
