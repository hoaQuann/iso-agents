"""Tests for Multi-Org Sales Pricing Catalogs (custom package naming) & User Organization Assignment."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

import api.auth_routes as auth_routes
import api.main as api_main
import api.sales_routes as sales_routes
from src.agents.chat_memory_agent import _build_assigned_org_context_block, _build_chat_tools
from src.core.user_auth import (
    UserAuthStore,
    get_session_signing_secret,
    issue_session_token,
    reset_user_auth_store,
)
from src.crm.org_pricing_catalog_service import (
    DEFAULT_PACKAGE_NAMING,
    create_pricing_org_profile,
    get_org_pricing_catalog,
    list_pricing_catalog_orgs,
    save_org_pricing_catalog,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.persistent_store import PersistentWebMemoryStore
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, init_rag_schema
from src.sales.orchestrator import SalesAdvisorOrchestrator


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "org_prc.db")
    init_rag_schema(db)
    auth = UserAuthStore(adapter=db)
    adm_row = auth.create_user(username="adm_org", password="password123", role="admin")
    sales_row = auth.create_user(
        username="sales_issq",
        password="password123",
        role="member",
        organization_code="ISSQ",
        organization_name="Viện ISSQ",
        permissions={"can_use_sales": True, "can_view_pricing_catalog": True},
    )
    adm_p = auth.to_principal(adm_row)
    sales_p = auth.to_principal(sales_row)
    secret = get_session_signing_secret(db)
    adm_tok = issue_session_token(adm_p, secret=secret)
    sales_tok = issue_session_token(sales_p, secret=secret)

    orch = SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "exports")
    monkeypatch.setattr(api_main, "get_user_auth_store", lambda: auth)
    monkeypatch.setattr(auth_routes, "get_user_auth_store", lambda: auth)
    monkeypatch.setattr(sales_routes, "_get_orchestrator", lambda: orch)
    monkeypatch.setattr(sales_routes, "DualDatabaseAdapter", lambda: db)
    return {
        "db": db,
        "auth": auth,
        "orch": orch,
        "adm_p": adm_p,
        "sales_p": sales_p,
        "adm_hdr": {"Authorization": f"Bearer {adm_tok}"},
        "sales_hdr": {"Authorization": f"Bearer {sales_tok}"},
        "client": TestClient(api_main.app),
    }


def test_create_and_edit_non_isocert_pricing_org_preserves_isocert_yaml(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    yaml_path = Path("configs/sales_kb/pricing_catalog.yaml")
    yaml_before = yaml_path.read_text(encoding="utf-8")
    env = _setup_env(tmp_path, monkeypatch)
    client = env["client"]
    db = env["db"]

    try:
        # 1. Non-admin cannot create a new pricing org
        r_forbid = client.post(
            "/api/v1/sales/pricing-catalog/orgs",
            json={"org_code": "LAB_ALPHA", "org_name": "Trung tâm LAB Alpha"},
            headers=env["sales_hdr"],
        )
        assert r_forbid.status_code == 403

        # 2. Admin creates LAB_ALPHA cloned from ISOCERT
        r_create = client.post(
            "/api/v1/sales/pricing-catalog/orgs",
            json={
                "org_code": "LAB_ALPHA",
                "org_name": "Trung tâm Kiểm nghiệm LAB Alpha",
                "org_type": "TESTING_LAB",
                "clone_from_org": "ISOCERT",
            },
            headers=env["adm_hdr"],
        )
        assert r_create.status_code == 200
        created = r_create.json()
        assert created["org_code"] == "LAB_ALPHA"
        assert created["synced_items"] > 0

        # 3. Admin updates ISSQ catalog & custom package names without modifying ISOCERT YAML
        base_cat = env["orch"].get_pricing_catalog(env["adm_p"])["catalog"]
        issq_naming = {
            **DEFAULT_PACKAGE_NAMING,
            "option_1_label_vi": "Gói ISSQ Toàn diện (Đào tạo + Đánh giá)",
            "option_2_label_vi": "Gói ISSQ Tiêu chuẩn (Chứng nhận nhanh)",
            "certification_package_label_vi": "Đánh giá Chứng nhận Viện ISSQ",
        }
        r_put = client.put(
            "/api/v1/sales/pricing-catalog",
            json={
                "org_code": "ISSQ",
                "org_name": "Viện Nghiên cứu ISSQ",
                "org_type": "CERT_BODY",
                "package_naming": issq_naming,
                "catalog": base_cat,
                "reason": "Điều chỉnh tên gói riêng cho ISSQ",
            },
            headers=env["adm_hdr"],
        )
        assert r_put.status_code == 200
        assert r_put.json()["org_code"] == "ISSQ"
        assert r_put.json()["synced_items"] > 0

        # 4. Member reads ISSQ & org list -> receives custom package naming
        r_orgs = client.get("/api/v1/sales/pricing-catalog/orgs", headers=env["sales_hdr"])
        assert r_orgs.status_code == 200
        org_codes = [o["org_code"] for o in r_orgs.json()["organizations"]]
        assert "ISOCERT" in org_codes and "ISSQ" in org_codes and "LAB_ALPHA" in org_codes

        r_issq = client.get("/api/v1/sales/pricing-catalog?org_code=ISSQ", headers=env["sales_hdr"])
        assert r_issq.status_code == 200
        assert r_issq.json()["package_naming"]["option_1_label_vi"] == issq_naming["option_1_label_vi"]
        assert r_issq.json()["catalog"]["package_naming"]["option_2_label_vi"] == issq_naming["option_2_label_vi"]

        # 5. CRM service_pricing_catalog received synced ISSQ & LAB_ALPHA items
        cnt_issq = db.fetchone(
            """
            SELECT COUNT(*) FROM service_pricing_catalog spc
            JOIN provider_organizations po ON po.org_id = spc.org_id
            WHERE UPPER(po.org_code) = 'ISSQ'
            """
        )
        assert cnt_issq is not None and int(cnt_issq[0]) > 0

        # 6. ISOCERT YAML stays 100% untouched
        assert yaml_path.read_text(encoding="utf-8") == yaml_before
    finally:
        reset_user_auth_store()


def test_admin_assigns_user_organization_and_updates_principal_and_me(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    client = env["client"]
    db = env["db"]

    try:
        # Seed TQC org so auto-fill organization_name resolves cleanly
        create_pricing_org_profile(
            db, env["adm_p"], org_code="TQC", org_name="Trung tâm Kiểm nghiệm TQC", org_type="CERT_BODY"
        )

        # Admin creates expert assigned to TQC
        r_new = client.post(
            "/api/v1/admin/users",
            json={
                "username": "expert_tqc",
                "password": "password123",
                "display_name": "Chuyên gia TQC",
                "role": "member",
                "organization_code": "tqc",
                "permissions": {"can_use_chat": True, "can_use_delivery": True, "can_use_sales": False},
            },
            headers=env["adm_hdr"],
        )
        assert r_new.status_code == 200
        u = r_new.json()["user"]
        assert u["organization_code"] == "TQC"
        assert u["organization_name"] == "Trung tâm Kiểm nghiệm TQC"

        # GET /admin/users includes available_organizations
        r_list = client.get("/api/v1/admin/users", headers=env["adm_hdr"])
        assert r_list.status_code == 200
        assert any(o["org_code"] == "TQC" for o in r_list.json()["available_organizations"])

        # Login & /auth/me carry organization_code and organization_name
        r_login = client.post("/api/v1/auth/login", json={"username": "expert_tqc", "password": "password123"})
        assert r_login.status_code == 200
        tok_exp = r_login.json()["token"]
        assert r_login.json()["user"]["organization_code"] == "TQC"
        r_me = client.get("/api/v1/auth/me", headers={"Authorization": f"Bearer {tok_exp}"})
        assert r_me.status_code == 200
        assert r_me.json()["user"]["organization_name"] == "Trung tâm Kiểm nghiệm TQC"

        # Reassign to ISSQ then clear org
        r_patch = client.patch(
            f"/api/v1/admin/users/{u['user_id']}",
            json={"organization_code": "ISSQ", "organization_name": "Viện ISSQ"},
            headers=env["adm_hdr"],
        )
        assert r_patch.status_code == 200
        assert r_patch.json()["user"]["organization_code"] == "ISSQ"
        assert r_patch.json()["user"]["organization_name"] == "Viện ISSQ"

        r_clear = client.patch(
            f"/api/v1/admin/users/{u['user_id']}",
            json={"organization_code": ""},
            headers=env["adm_hdr"],
        )
        assert r_clear.status_code == 200
        assert r_clear.json()["user"]["organization_code"] == ""
        assert r_clear.json()["user"]["organization_name"] == ""
    finally:
        reset_user_auth_store()


def test_chat_assigned_org_context_and_zero_rbac_tool_schema_leak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _setup_env(tmp_path, monkeypatch)
    db = env["db"]

    save_org_pricing_catalog(
        db,
        env["adm_p"],
        org_code="ISSQ",
        org_name="Viện ISSQ",
        catalog={"vat_rate_percent": 5, "base_training_schedule": {}},
        package_naming={
            **DEFAULT_PACKAGE_NAMING,
            "option_1_label_vi": "Gói ISSQ Trọn gói",
            "option_2_label_vi": "Gói ISSQ Tinh gọn",
        },
        reason="Test package naming",
    )

    # Assigned expert gets org context block including custom package labels
    block = _build_assigned_org_context_block(db, env["sales_p"])
    assert "Viện ISSQ" in block
    assert "ISSQ" in block
    assert "Gói ISSQ Trọn gói" in block

    # Unassigned admin gets empty block (no forced org bias)
    assert _build_assigned_org_context_block(db, env["adm_p"]) == ""
    assert _build_assigned_org_context_block(db, None) == ""

    # Chat tool schemas keep 22 tools & zero org/RBAC fields
    mem = PersistentWebMemoryStore(adapter=db)
    from types import SimpleNamespace
    from src.core.settings import load_yaml_config
    kb_cfg = load_yaml_config("knowledge_buckets.yaml")
    rag = SimpleNamespace(db=db, kb_cfg=kb_cfg, list_buckets=lambda: kb_cfg.get("buckets", {}))
    decls, _ = _build_chat_tools(
        rag_engine=rag,
        mem=mem,
        client_key="test",
        rag_dicts_acc=[],
        routed_buckets_acc=[],
        user_role="admin",
        owner_id=env["adm_p"].canonical_owner_id,
        principal=env["adm_p"],
    )
    assert len(decls) == 22
    forbidden = {"owner_id", "user_role", "is_admin", "owner_ids", "permissions", "organization_code", "organization_name"}
    for d in decls:
        props = set(((d.get("parameters") or {}).get("properties") or {}).keys())
        assert not (props & forbidden)
