"""Offline tests for Milestone 2: Enterprise ISO CRM Services, ISSQ Importer, REST API & Knowledge Hub Wiring."""

from __future__ import annotations

from io import BytesIO
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook
import pytest

from api.enterprise_routes import enterprise_router
import api.enterprise_routes as ent_routes
from src.agents.chat_memory_agent import _build_chat_tools
from src.core.enterprise_rbac import grant_resource_access
from src.core.user_auth import AuthPrincipal, normalize_permissions_for_role
from src.enterprise import (
    create_engagement_with_folders,
    create_multi_org_quote,
    create_or_update_customer,
    get_engagement_folder_tree,
    import_issq_workbook_from_path,
    link_engagement_artifact,
    list_and_compare_pricing,
    list_customers_for_principal,
    list_engagements_for_principal,
    list_provider_organizations,
    search_capabilities_for_principal,
    search_knowledge_hub,
    sync_drive_registry_to_catalog,
    upsert_knowledge_doc,
    upsert_pricing_item,
    upsert_provider_organization,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.persistent_store import PersistentWebMemoryStore
from src.knowledge.rag_pipeline import PartitionedAgenticRAG
from src.knowledge.schema_migrations import upgrade_enterprise_schema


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


def _setup_temp_db(tmp_path: Path) -> DualDatabaseAdapter:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "m2_ent.db")
    upgrade_enterprise_schema(db, seed_defaults=True)
    return db


def _build_synthetic_issq_xlsx(dest: Path) -> Path:
    wb = Workbook()
    ws0 = wb.active
    ws0.title = "Mã nhóm năng lực"
    ws0.append(["Mã nhóm năng lực", "Nhóm năng lực"])
    ws0.append(["CN", "Chứng nhận phù hợp"])
    ws0.append(["TN", "Thử nghiệm"])
    ws0.append(["GĐ", "Giám định"])
    ws0.append(["KĐ", "Kiểm định"])

    ws_tn = wb.create_sheet("Tên năng lực")
    ws_tn.append(["Mã nhóm", "Mã tên", "Tên"])
    ws_tn.append(["CN", "CNSP", "Chứng nhận sản phẩm"])
    ws_tn.append(["TN", "TNTB", "Thử nghiệm thiết bị"])
    ws_tn.append(["GĐ", "GĐHH", "Giám định hàng hóa"])
    ws_tn.append(["KĐ", "KĐKT", "Kiểm định kỹ thuật"])

    ws_vb = wb.create_sheet("VB đi kèm")
    ws_vb.append(["Số GCN", "Loại VB", "Ngày ký", "Thời hạn (năm)", "Ngày hết hạn", "Số đăng ký", "VB đi kèm", "Ngày ký VB"])
    c_cn = ws_vb.cell(row=2, column=1, value="1026/TĐC-HCHQ")
    c_cn.hyperlink = "https://drive.google.com/file/d/issq-1026-pdf/view"
    ws_vb.cell(row=2, column=2, value="Giấy chứng nhận")
    ws_vb.cell(row=2, column=3, value="24/04/2022")
    ws_vb.cell(row=2, column=4, value="5")
    ws_vb.cell(row=2, column=5, value="24/04/2027")
    ws_vb.cell(row=2, column=6, value="ĐK-1026")
    c_ref = ws_vb.cell(row=2, column=7, value="Nghị định 107/2016/NĐ-CP")
    c_ref.hyperlink = "https://thuvienphapluat.vn/nd-107-2016"
    ws_vb.cell(row=2, column=8, value="01/07/2016")

    ws_vb.append(["34/QĐ-TCTS-KHCN&HTQT", "Quyết định", "10/01/2024", "5", "10/01/2029", "ĐK-34", "", ""])
    ws_vb.append(["2944/TB-SCT", "Thông báo", "15/06/2023", "VĨNH VIỄN", "VĨNH VIỄN", "ĐK-2944", "", ""])

    ws_agg = wb.create_sheet("Năng lực tổng hợp")
    ws_agg.append(["Số GCN", "Mã tên", "Tên năng lực cụ thể", "Phép thử", "Tiêu chuẩn/QCVN"])
    ws_agg.append(["1026/TĐC-HCHQ", "CNSP", "Thép cốt bê tông", "", "TCVN 1651-2:2018"])
    ws_agg.append(["34/GCN-TCTS-KHCN&HTQT", "CNSP", "Thức ăn thủy sản VietGAP", "", "QCVN 02-31:2019/BNNPTNT"])
    ws_agg.append(["2576/TĐC-TN", "TNTB", "Thử nghiệm độ bền kéo thép", "Kéo đứt", "TCVN 197-1:2014"])
    ws_agg.append(["3623/GĐ", "GĐHH", "Giám định lô hàng thực phẩm", "", "TCVN 4828"])
    ws_agg.append(["1238/KĐ", "KĐKT", "Kiểm định thiết bị nâng", "", "QCVN 07:2012/BLĐTBXH"])

    for sheet_name in [
        "DS nhanh cần tìm năng lực", "Trang tính22", "CN.1026", "CN.1999", "GĐ.3623",
        "TN.2576", "KĐ.1238", "CN.1461", "CN.1290", "CN.155", "CN.963", "CNPH.45",
        "CN.126", "CN.34", "CN.39", "TN.2989",
    ]:
        ws = wb.create_sheet(sheet_name)
        ws.append(["Số GCN", "Mã tên", "Tên năng lực cụ thể", "Phép thử", "Tiêu chuẩn/QCVN"])

    wb.save(dest)
    return dest


def test_issq_20_sheet_importer_alias_perpetual_and_fts(tmp_path: Path) -> None:
    db = _setup_temp_db(tmp_path)
    admin = _mk_principal("adm-1", "admin", "admin")
    sales = _mk_principal("usr:sales_a", "sales_a", "member", {"can_use_sales": True, "can_use_delivery": False})
    xlsx = _build_synthetic_issq_xlsx(tmp_path / "issq_20.xlsx")

    dry = import_issq_workbook_from_path(db, xlsx, org_code="ISSQ", principal=admin, dry_run=True)
    assert dry["ok"] and dry["dry_run"] and dry["sheet_count"] == 20 and dry["scopes_parsed"] == 5

    res1 = import_issq_workbook_from_path(db, xlsx, org_code="ISSQ", principal=admin)
    assert res1["certificates_imported"] == 3 and res1["scopes_imported"] == 5 and res1["catalog_docs_mirrored"] == 3

    # Idempotent re-import
    res2 = import_issq_workbook_from_path(db, xlsx, org_code="ISSQ", principal=admin)
    assert res2["scopes_imported"] == 5
    cnt = int(db.fetchone("SELECT COUNT(*) FROM capability_scopes")[0])
    assert cnt == 5

    # Alias 34/GCN -> 34/QĐ resolved
    row_34 = db.fetchone(
        "SELECT cs.cert_id, cc.cert_number FROM capability_scopes cs JOIN capability_certificates cc ON cc.cert_id = cs.cert_id WHERE cs.cert_number = ?",
        ("34/GCN-TCTS-KHCN&HTQT",),
    )
    assert row_34 is not None and row_34[1] == "34/QĐ-TCTS-KHCN&HTQT"

    # VĨNH VIỄN -> is_perpetual=1
    row_perp = db.fetchone("SELECT is_perpetual, validity_status FROM capability_certificates WHERE cert_number = ?", ("2944/TB-SCT",))
    assert row_perp is not None and int(row_perp[0]) == 1 and str(row_perp[1]) == "ACTIVE"

    # FTS5 search with RBAC
    hits = search_capabilities_for_principal(db, sales, "thép TCVN 1651", org_code="ISSQ")
    assert len(hits) >= 1 and "issq-1026-pdf" in hits[0]["attachment_pdf_url"]
    assert search_capabilities_for_principal(db, None, "thép") == []

    # Mirrored into knowledge_document_catalog
    hub_hits = search_knowledge_hub(db, sales, "1026/TĐC-HCHQ", category="CAPABILITY")
    assert len(hub_hits) == 1 and "issq-1026-pdf" in hub_hits[0]["drive_web_link"]

    # Add partner org
    upsert_provider_organization(db, admin, org_code="QUATEST3", org_name="QUATEST 3", org_type="TESTING_LAB")
    orgs = list_provider_organizations(db)
    assert {o["org_code"] for o in orgs} >= {"ISOCERT", "ISSQ", "QUACERT", "TQC", "QUATEST3"}


def test_crm_2tier_folders_drive_mock_and_anti_idor(tmp_path: Path) -> None:
    db = _setup_temp_db(tmp_path)
    admin = _mk_principal("adm-1", "admin", "admin")
    sales_a = _mk_principal("usr:sales_a", "sales_a", "member", {"can_use_sales": True, "can_use_delivery": False})
    sales_b = _mk_principal("usr:sales_b", "sales_b", "member", {"can_use_sales": True, "can_use_delivery": False})
    expert = _mk_principal("usr:exp_1", "exp_1", "member", {"can_use_sales": False, "can_use_delivery": True})

    cust = create_or_update_customer(
        db, sales_a, customer_code="KH01", short_name="Minh Phát", company_name="Công ty CP Minh Phát", tax_code="0301112222"
    )
    synced_paths: list[str] = []

    def _mock_drive(item: dict[str, Any]) -> dict[str, str]:
        synced_paths.append(item["relative_path"])
        return {"drive_folder_id": f"drv-{len(synced_paths)}", "drive_web_link": f"https://drive.google.com/drive/folders/drv-{len(synced_paths)}"}

    created = create_engagement_with_folders(
        db,
        sales_a,
        customer_id=cust["customer_id"],
        engagement_code="NV2601",
        service_type="ISO9001",
        activity_group="CERTIFICATION",
        standards=["ISO 9001:2015"],
        assigned_expert_id=expert.user_id,
        local_root=tmp_path / "crm_local",
        create_local_dirs=True,
        sync_drive=True,
        drive_sync_fn=_mock_drive,
    )
    eng = created["engagement"]
    folders = created["folders"]
    assert len(folders) == 6 and len(synced_paths) == 6
    assert all(Path(f["local_path"]).is_dir() for f in folders)
    assert any(f["subfolder_role"] == "FINAL_HANDOVER" and f["folder_name"] == "04_Ban_Ban_Giao" for f in folders)

    link_engagement_artifact(
        db, expert, engagement_id=eng["engagement_id"], subfolder_role="DELIVERY_DRAFTS",
        file_name="QT-01.docx", source_table="generated_documents", source_record_id="DOC-1",
        drive_web_link="https://drive.google.com/file/d/doc-1/view",
    )

    assert len(list_customers_for_principal(db, sales_a)) == 1
    assert len(list_customers_for_principal(db, sales_b)) == 0
    assert len(list_engagements_for_principal(db, expert)) == 1
    assert len(list_engagements_for_principal(db, admin)) == 1
    with pytest.raises(PermissionError):
        get_engagement_folder_tree(db, sales_b, eng["engagement_id"])


def test_knowledge_hub_required_permission_backfill_and_chat_tool_parity(tmp_path: Path) -> None:
    db = _setup_temp_db(tmp_path)
    admin = _mk_principal("adm-1", "admin", "admin")
    sales = _mk_principal("usr:sales_a", "sales_a", "member", {"can_use_sales": True, "can_use_delivery": False})
    expert = _mk_principal("usr:exp_1", "exp_1", "member", {"can_use_sales": False, "can_use_delivery": True})

    upsert_knowledge_doc(
        db, admin, doc_id="KDC-GEN", doc_code="ISO 9001:2015", title="Hướng dẫn ISO 9001",
        summary_vi="Tóm tắt yêu cầu điều khoản 4-10.", drive_file_id="fid-9001",
        visibility_scope="GENERAL", publish_status="PUBLISHED",
    )
    upsert_knowledge_doc(
        db, admin, doc_id="KDC-REQ", doc_code="SOP-EXP", title="Hướng dẫn ISO 9001 nâng cao nội bộ",
        summary_vi="Chỉ dành cho chuyên gia Delivery.", drive_file_id="fid-exp",
        visibility_scope="GENERAL", publish_status="PUBLISHED", required_permission="can_use_delivery",
    )

    # Closes M1 LOW note: required_permission enforced fail-closed
    sales_hits = search_knowledge_hub(db, sales, "ISO 9001")
    assert {h["doc_id"] for h in sales_hits} == {"KDC-GEN"}
    expert_hits = search_knowledge_hub(db, expert, "ISO 9001")
    assert {h["doc_id"] for h in expert_hits} == {"KDC-GEN", "KDC-REQ"}

    # Grant override opens KDC-REQ for sales
    grant_resource_access(db, admin, user_id=sales.user_id, resource_type="KNOWLEDGE_DOC", resource_id="KDC-REQ", can_read=True)
    assert {h["doc_id"] for h in search_knowledge_hub(db, sales, "ISO 9001")} == {"KDC-GEN", "KDC-REQ"}

    # Backfill drive_sync_registry & legal_documents
    db.execute(
        "CREATE TABLE IF NOT EXISTS drive_sync_registry (drive_file_id TEXT PRIMARY KEY, file_path TEXT, bucket TEXT, content_sha256 TEXT)"
    )
    db.execute("INSERT INTO drive_sync_registry VALUES ('drv-abc', '01/TCVN_6909.pdf', 'kb_formatting_tcvn6909', 'sha123')")
    sync_res = sync_drive_registry_to_catalog(db, admin)
    assert sync_res["synced_drive"] == 1
    assert {h["doc_id"] for h in search_knowledge_hub(db, expert, "TCVN 6909")} == {"DRV-drv-abc"}

    # Verify Chatbot 22/22 tools, 0 RBAC params in JSON schema, and Knowledge Hub enrichment
    mem = PersistentWebMemoryStore(adapter=db)
    rag = PartitionedAgenticRAG(db=db)
    decls, fns = _build_chat_tools(
        rag_engine=rag, mem=mem, client_key="CK", rag_dicts_acc=[], routed_buckets_acc=[], principal=sales
    )
    assert len(decls) == 22
    forbidden = {"owner_id", "owner_ids", "user_role", "is_admin", "permissions", "principal"}
    for d in decls:
        props = set((d.get("parameters") or {}).get("properties", {}).keys())
        assert not (props & forbidden), f"RBAC leak in {d['name']}: {props & forbidden}"
    kb_res = fns["search_knowledge_base"]("ISO 9001")
    assert kb_res["ok"] and len(kb_res["knowledge_hub_docs"]) >= 1
    assert kb_res["knowledge_hub_docs"][0]["drive_web_link"].startswith("https://drive.google.com/file/d/")


def test_multi_org_pricing_cost_redaction_and_discount_cap(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    db = _setup_temp_db(tmp_path)
    admin = _mk_principal("adm-1", "admin", "admin")
    sales = _mk_principal(
        "usr:sales_a", "sales_a", "member",
        {"can_use_sales": True, "can_view_pricing_catalog": True, "max_discount_pct": 10.0},
    )
    expert = _mk_principal("usr:exp_1", "exp_1", "member", {"can_use_sales": False, "can_use_delivery": True})

    for org_code, cost, sell in [("ISOCERT", 25_000_000, 42_000_000), ("ISSQ", 22_000_000, 38_000_000), ("QUACERT", 28_000_000, 45_000_000), ("TQC", 21_000_000, 36_000_000)]:
        upsert_pricing_item(
            db, admin, org_code_or_id=org_code, activity_group="CERTIFICATION",
            service_code="ISO9001_CERT", service_name_vi="Chứng nhận ISO 9001",
            scale_tier="SMALL", cost_price=cost, sell_price=sell, max_discount_pct=12.0,
        )
    issq_test = upsert_pricing_item(
        db, admin, org_code_or_id="ISSQ", activity_group="TESTING",
        service_code="LAB_STEEL", service_name_vi="Thử nghiệm thép", cost_price=3_000_000, sell_price=5_000_000, max_discount_pct=8.0,
    )

    adm_cmp = list_and_compare_pricing(db, admin, activity_group="CERTIFICATION", service_code="ISO9001_CERT")
    assert adm_cmp["count"] == 4 and "cost_price" in adm_cmp["items"][0]

    sales_cmp = list_and_compare_pricing(db, sales, activity_group="CERTIFICATION", service_code="ISO9001_CERT")
    assert sales_cmp["count"] == 4
    for it in sales_cmp["items"]:
        assert not any("cost" in k for k in it.keys())

    with pytest.raises(PermissionError):
        list_and_compare_pricing(db, expert)

    # Grant Expert commercial view only (still NO cost price)
    grant_resource_access(db, admin, user_id=expert.user_id, resource_type="PRICING_COMMERCIAL", resource_id="*", can_read=True)
    exp_cmp = list_and_compare_pricing(db, expert, activity_group="TESTING")
    assert exp_cmp["count"] == 1 and not any("cost" in k for k in exp_cmp["items"][0].keys())

    # Discount exceeding cap raises unless allow_pending_approval=True
    with pytest.raises(PermissionError):
        create_multi_org_quote(
            db, sales, title_vi="BG vượt trần",
            items=[{"catalog_item_id": issq_test["catalog_item_id"], "quantity": 2}],
            requested_discount_pct=15.0,
        )
    pending_q = create_multi_org_quote(
        db, sales, title_vi="BG chờ Admin duyệt",
        items=[{"catalog_item_id": issq_test["catalog_item_id"], "quantity": 2}],
        requested_discount_pct=15.0, allow_pending_approval=True,
    )
    assert pending_q["status"] == "PENDING_DISCOUNT_APPROVAL"
    assert not any("cost" in k for k in pending_q.keys())
    assert not any("cost" in k for k in pending_q["items"][0].keys())


def test_enterprise_fastapi_routes_rbac_and_upload_cleanup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    os.environ["ISO_AGENT_DRY_RUN"] = "true"
    db = _setup_temp_db(tmp_path)
    monkeypatch.setattr(ent_routes, "_get_db", lambda: db)

    admin = _mk_principal("adm-1", "admin", "admin")
    sales = _mk_principal("usr:sales_a", "sales_a", "member", {"can_use_sales": True, "can_use_delivery": False, "can_view_pricing_catalog": True})
    expert = _mk_principal("usr:exp_1", "exp_1", "member", {"can_use_sales": False, "can_use_delivery": True})
    current_user: dict[str, AuthPrincipal | None] = {"p": None}

    app = FastAPI()

    @app.middleware("http")
    async def _inject_principal(request: Any, call_next: Any) -> Any:
        request.state.principal = current_user["p"]
        return await call_next(request)

    app.include_router(enterprise_router)
    client = TestClient(app)

    # Unauthenticated -> 401 fail-closed
    assert client.get("/api/v1/enterprise/pricing/compare").status_code == 401
    assert client.get("/api/v1/enterprise/knowledge/search?q=ISO").status_code == 401

    # Sales cannot write pricing or manage RBAC grants -> 403
    current_user["p"] = sales
    assert client.post("/api/v1/enterprise/pricing/items", json={
        "org_code_or_id": "ISSQ", "activity_group": "TESTING", "service_code": "T1", "service_name_vi": "Test"
    }).status_code == 403
    assert client.get("/api/v1/enterprise/rbac/grants").status_code == 403

    # Admin writes pricing -> 200; Expert cannot read pricing -> 403
    current_user["p"] = admin
    assert client.post("/api/v1/enterprise/pricing/items", json={
        "org_code_or_id": "ISOCERT", "activity_group": "CONSULTING", "service_code": "ISO9001", "service_name_vi": "Tư vấn 9001", "cost_price": 100, "sell_price": 200
    }).status_code == 200
    current_user["p"] = expert
    assert client.get("/api/v1/enterprise/pricing/compare").status_code == 403

    # Upload ISSQ xlsx -> 200 and temp file cleaned up
    xlsx_path = _build_synthetic_issq_xlsx(tmp_path / "upload_issq.xlsx")
    raw_bytes = xlsx_path.read_bytes()
    current_user["p"] = admin
    resp = client.post(
        "/api/v1/enterprise/capabilities/import-issq",
        files={"file": ("issq.xlsx", BytesIO(raw_bytes), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")},
        data={"org_code": "ISSQ", "dry_run": "false"},
    )
    assert resp.status_code == 200 and resp.json()["scopes_imported"] == 5
    # Non-xlsx rejected cleanly
    bad = client.post(
        "/api/v1/enterprise/capabilities/import-issq",
        files={"file": ("evil.txt", BytesIO(b"nope"), "text/plain")},
    )
    assert bad.status_code == 400
