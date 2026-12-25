"""Wave 1 evaluation suite for Sales Domain schema, RBAC DB isolation, and Dual-Track HS FTS5."""

from __future__ import annotations

from pathlib import Path
import time

import pytest

from src.core.user_auth import ADMIN_PRINCIPAL, UserAuthStore
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import init_rag_schema
from src.sales.hs_catalog_fts import ingest_hs_catalog_file, search_hs_catalog
from src.sales.repository import SalesRepository, apply_sales_migration


def _make_sales_principals(db: DualDatabaseAdapter):
    auth = UserAuthStore(adapter=db)
    ua = auth.create_user(username="sale_alpha", password="password123", role="member", telegram_user_id="20001")
    ub = auth.create_user(username="sale_beta", password="password123", role="member", telegram_user_id="20002")
    return auth.to_principal(ua), auth.to_principal(ub), ADMIN_PRINCIPAL


def test_sales_migration_idempotent_and_rbac_isolation(tmp_path: Path) -> None:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "sales_w1.db")
    init_rag_schema(db)
    apply_sales_migration(db)
    apply_sales_migration(db)

    repo = SalesRepository(adapter=db)
    pa, pb, adm = _make_sales_principals(db)

    repo.upsert_company(pa, company_key="MST-0101", company_name="Công ty Thực phẩm A", tax_code="0101", scale_tier="SMALL")
    repo.upsert_session(pa, session_id="S-A-1", company_key="MST-0101", company_name="Công ty Thực phẩm A", discount_pct=15.0)
    da = repo.create_discount_approval(pa, session_id="S-A-1", requested_discount_pct=15.0, allowed_limit_pct=10.0, reason="KH lớn")

    repo.upsert_company(pb, company_key="MST-0202", company_name="Công ty Cơ khí B", tax_code="0202", scale_tier="MEDIUM")
    repo.upsert_session(pb, session_id="S-B-1", company_key="MST-0202", company_name="Công ty Cơ khí B", discount_pct=5.0)

    # Member A sees only A; Member B sees only B; Admin sees both
    assert [c["company_key"] for c in repo.list_companies(pa)] == ["MST-0101"]
    assert [c["company_key"] for c in repo.list_companies(pb)] == ["MST-0202"]
    assert len(repo.list_companies(adm)) == 2
    assert [s["session_id"] for s in repo.list_sessions(pa)] == ["S-A-1"]
    assert len(repo.list_sessions(adm)) == 2

    with pytest.raises(PermissionError):
        repo.get_session(pa, "S-B-1")
    with pytest.raises(PermissionError):
        repo.review_discount_approval(pa, da["approval_id"], decision="approved")

    rev = repo.review_discount_approval(adm, da["approval_id"], decision="approved", review_note="Đồng ý")
    assert rev is not None and rev["status"] == "approved"

    repo.record_trace(pa, session_id="S-A-1", workflow_name="sales_demo", node_name="intake", status="ok", latency_ms=12.5)
    assert len(repo.list_traces(pa)) == 1
    assert len(repo.list_traces(pb)) == 0
    assert len(repo.list_traces(adm)) == 1


def test_hs_catalog_fts_isolated_from_rag_chunks(tmp_path: Path) -> None:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "hs_iso.db")
    init_rag_schema(db)
    rag_before = int(db.fetchone("SELECT COUNT(*) FROM rag_chunks")[0])

    sample_hs = tmp_path / "danh_muc_ma_hs_code.md"
    sample_hs.write_text(
        """---
doc_id: danh_muc_ma_hs_code
---
# danh muc ma HS code
## CHUNK: Phụ lục I (Phần 1)
Chương 1 - Động vật sống
| 0101.21.00 | Ngựa thuần chủng để nhân giống | kg/con |
| 0102.29.11 | Bò thiến (SEN) | kg/con |
## CHUNK: Phụ lục I (Phần 2)
Chương 8 - Quả ăn được
| 0804.50.20 | Xoài tươi | kg |
| 0810.60.00 | Sầu riêng tươi | kg |
""",
        encoding="utf-8",
    )

    r1 = ingest_hs_catalog_file(db, sample_hs)
    r2 = ingest_hs_catalog_file(db, sample_hs)
    assert r1["ok"] is True and r1["skipped"] is False and r1["chunks_count"] == 2
    assert r2["ok"] is True and r2["skipped"] is True

    rag_after = int(db.fetchone("SELECT COUNT(*) FROM rag_chunks")[0])
    assert rag_after == rag_before

    t0 = time.perf_counter()
    hits = search_hs_catalog(db, "sau rieng tuoi", top_k=3)
    ms = (time.perf_counter() - t0) * 1000.0
    assert hits and "0810.60.00" in hits[0]["hs_code"]
    assert ms < 50.0


def test_sales_12_golden_evals_discount_and_handoff(tmp_path: Path) -> None:
    from src.sales.delivery_handoff import handoff_sales_session_to_delivery
    from src.sales.golden_evals import run_sales_golden_eval_suite
    from src.sales.orchestrator import SalesAdvisorOrchestrator
    from src.sales.schemas import CustomerIntakeInput, DeploymentOption, FinalizeProposalRequest, SessionPricingConfig

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "sales_w2.db")
    init_rag_schema(db)
    auth = UserAuthStore(adapter=db)
    ua = auth.create_user(
        username="sale_w2_a",
        password="password123",
        role="member",
        telegram_user_id="30001",
        permissions={"can_use_sales": True, "can_handoff_to_delivery": True, "max_discount_pct": 10.0},
    )
    ub = auth.create_user(
        username="sale_w2_b",
        password="password123",
        role="member",
        telegram_user_id="30002",
        permissions={"can_use_sales": True, "can_handoff_to_delivery": False, "max_discount_pct": 10.0},
    )
    pa, pb, adm = auth.to_principal(ua), auth.to_principal(ub), ADMIN_PRINCIPAL
    orch = SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "sales_out")

    # 1. 12/12 Golden Evals PASS
    eval_rep = run_sales_golden_eval_suite(orch, adm, member_principal=pa)
    failed = [(c.case_id, c.details) for c in eval_rep.results if not c.passed]
    assert eval_rep.passed_cases == 12, f"Golden evals failed: {failed}"

    # 2. Discount cap lock -> blocks finalize & handoff -> Admin approves -> unlocks!
    sess_res = orch.create_and_analyze_session(
        pa,
        CustomerIntakeInput(
            company_name="Công ty Thực phẩm Mekong Test",
            tax_code="0312345678",
            headquarters_address="Cần Thơ",
            business_scope="Sản xuất nước giải khát đóng chai",
            estimated_total_employees=35,
            department_count=4,
            requested_standards=["ISO 22000:2018", "ISO 9001:2015"],
        ),
        pricing_cfg=SessionPricingConfig(discount_pct=18.0),
    )
    assert sess_res.lifecycle_status == "PENDING_DISCOUNT_APPROVAL"
    assert sess_res.discount_approval_id.startswith("DA-")

    with pytest.raises(PermissionError):
        orch.finalize_session(pa, sess_res.session_id, FinalizeProposalRequest(export_formats=["md", "html", "docx", "charts"]))

    orch.repo.review_discount_approval(adm, sess_res.discount_approval_id, decision="approved", review_note="OK")
    fin = orch.finalize_session(
        pa,
        sess_res.session_id,
        FinalizeProposalRequest(selected_option=DeploymentOption.COMPARE_BOTH, export_formats=["md", "html", "docx", "pptx", "charts"]),
    )
    assert fin.lifecycle_status == "AGREED_FINAL"
    assert fin.qc_report is not None and fin.qc_report.all_passed
    assert "md" in fin.exported_files and "html" in fin.exported_files and "docx" in fin.exported_files

    # 3. Handoff RBAC & mock delivery orchestrator
    class _FakeDelivery:
        def create_plan_hitl1(self, profile, *, owner_id="admin"):
            return {"task_id": "ISO-TEST-H1", "status": "awaiting-hitl-1", "owner_id": owner_id}

    with pytest.raises(PermissionError):
        handoff_sales_session_to_delivery(pb, sess_res.session_id, sales_repo=orch.repo, delivery_orchestrator=_FakeDelivery())

    ho = handoff_sales_session_to_delivery(pa, sess_res.session_id, sales_repo=orch.repo, delivery_orchestrator=_FakeDelivery())
    assert ho.ok is True and ho.delivery_task_id == "ISO-TEST-H1"
    assert ho.owner_id == pa.canonical_owner_id
    assert ho.lifecycle_status == "PROJECT_ACTIVE"


def test_wave3_sales_api_rbac_webhook_sse_and_tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi.testclient import TestClient

    import api.main as api_main
    import api.sales_routes as sales_routes
    from src.agents.chat_memory_agent import _build_chat_tools
    from src.core.settings import get_settings
    from src.core.user_auth import get_session_signing_secret, issue_session_token, reset_user_auth_store
    from src.knowledge.persistent_store import PersistentWebMemoryStore
    from src.knowledge.rag_pipeline import PartitionedAgenticRAG
    from src.protocols.a2a_server import build_agent_card
    from src.sales.orchestrator import SalesAdvisorOrchestrator
    from src.tools.sales_chat_tools import SALES_CHAT_TOOL_NAMES, SALES_ONLY_CHAT_TOOL_NAMES

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "sales_w3.db")
    init_rag_schema(db)
    auth = UserAuthStore(adapter=db)
    ua = auth.create_user(
        username="w3_member_a",
        password="password123",
        role="member",
        telegram_user_id="40001",
        permissions={
            "can_use_sales": True,
            "can_export_sales_files": False,
            "can_handoff_to_delivery": False,
            "can_view_pricing_catalog": True,
            "max_discount_pct": 5.0,
        },
    )
    ub = auth.create_user(
        username="w3_member_b",
        password="password123",
        role="member",
        telegram_user_id="40002",
        permissions={"can_use_sales": False},
    )
    adm = auth.create_user(username="w3_admin", password="password123", role="admin", telegram_user_id="40009")

    pa, pb, p_adm = auth.to_principal(ua), auth.to_principal(ub), auth.to_principal(adm)
    secret = get_session_signing_secret(db)
    tok_a = issue_session_token(pa, secret=secret)
    tok_b = issue_session_token(pb, secret=secret)
    tok_adm = issue_session_token(p_adm, secret=secret)

    orch = SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "w3_exports")
    monkeypatch.setattr(api_main, "get_user_auth_store", lambda: auth)
    monkeypatch.setattr(sales_routes, "_get_orchestrator", lambda: orch)

    settings = get_settings()
    old_token = settings.sales_webhook_token
    monkeypatch.setattr(settings, "sales_webhook_token", "super-secret-wh-tok")

    try:
        client = TestClient(api_main.app)

        # 1. Member B (can_use_sales=False) blocked from API & Sales chat tools
        r_b = client.post("/api/v1/sales/scan-codes", json={"business_description": "nước yến"}, headers={"Authorization": f"Bearer {tok_b}"})
        assert r_b.status_code == 403

        mem_store = PersistentWebMemoryStore(adapter=db)
        rag_eng = PartitionedAgenticRAG(db=db)
        decls_b, _ = _build_chat_tools(
            rag_engine=rag_eng,
            mem=mem_store,
            client_key="b",
            rag_dicts_acc=[],
            routed_buckets_acc=[],
            user_role="member",
            owner_id=pb.canonical_owner_id,
            can_use_sales=False,
            principal=pb,
        )
        decls_b_names = {d["name"] for d in decls_b}
        assert not (decls_b_names & SALES_ONLY_CHAT_TOOL_NAMES)
        assert "search_sales_hs_catalog" in decls_b_names

        decls_a, _ = _build_chat_tools(
            rag_engine=rag_eng,
            mem=mem_store,
            client_key="a",
            rag_dicts_acc=[],
            routed_buckets_acc=[],
            user_role="member",
            owner_id=pa.canonical_owner_id,
            can_use_sales=True,
            principal=pa,
        )
        assert SALES_CHAT_TOOL_NAMES.issubset({d["name"] for d in decls_a})
        for d in decls_a:
            props = set(((d.get("parameters") or {}).get("properties") or {}).keys())
            assert not (props & {"owner_id", "user_role", "is_admin", "owner_ids", "permissions"})

        # 2. Member A spoofed owner_id is ignored -> pinned to usr:w3_member_a
        r_in = client.post(
            "/api/v1/sales/intake",
            json={
                "company_name": "Công ty Yến A",
                "tax_code": "0301112223",
                "business_scope": "Sản xuất nước yến sào",
                "employee_count": 25,
                "discount_pct": 12.0,
                "owner_id": "usr:w3_admin",
            },
            headers={"Authorization": f"Bearer {tok_a}"},
        )
        assert r_in.status_code == 200
        sess_a = r_in.json()["session"]
        assert sess_a["owner_id"] == pa.canonical_owner_id
        assert sess_a["lifecycle_status"] == "PENDING_DISCOUNT_APPROVAL"
        sid_a = sess_a["session_id"]

        # 3. Member A blocked from export/handoff/admin routes
        assert client.post(f"/api/v1/sales/sessions/{sid_a}/finalize", json={}, headers={"Authorization": f"Bearer {tok_a}"}).status_code == 403
        assert client.post(f"/api/v1/sales/sessions/{sid_a}/handoff", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 403
        assert client.get("/api/v1/sales/discount-approvals", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 403
        assert client.get("/api/v1/sales/traces", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 403
        assert client.post("/api/v1/sales/evals/run", headers={"Authorization": f"Bearer {tok_a}"}).status_code == 403
        assert client.put("/api/v1/sales/pricing-catalog", json={"catalog": {"x": 1}}, headers={"Authorization": f"Bearer {tok_a}"}).status_code == 403

        # 4. SSE chat stream returns text/event-stream without gzip encoding
        r_sse = client.post(
            f"/api/v1/sales/sessions/{sid_a}/chat/stream",
            json={"message": "Tóm tắt báo giá hiện tại giúp tôi"},
            headers={"Authorization": f"Bearer {tok_a}", "Accept-Encoding": "gzip"},
        )
        assert r_sse.status_code == 200
        assert "text/event-stream" in r_sse.headers.get("content-type", "")
        assert "gzip" not in (r_sse.headers.get("content-encoding") or "").lower()

        # 5. Admin sees all sessions, reviews discount approval, runs 12 Golden Evals
        r_adm_da = client.get("/api/v1/sales/discount-approvals", headers={"Authorization": f"Bearer {tok_adm}"})
        assert r_adm_da.status_code == 200 and r_adm_da.json()["count"] >= 1
        aid = r_adm_da.json()["approvals"][0]["approval_id"]
        assert client.post(
            f"/api/v1/sales/discount-approvals/{aid}/review",
            json={"decision": "approved", "note": "OK"},
            headers={"Authorization": f"Bearer {tok_adm}"},
        ).status_code == 200
        r_ev = client.post("/api/v1/sales/evals/run", headers={"Authorization": f"Bearer {tok_adm}"})
        assert r_ev.status_code == 200 and r_ev.json()["report"]["passed_cases"] == 12

        # 6. Webhook fail-closed
        assert client.post("/api/v1/webhooks/lead", json={"company_name": "KH Webhook"}).status_code == 401
        r_wh = client.post(
            "/api/v1/webhooks/lead",
            json={"company_name": "KH Webhook", "business_description": "Gia công cơ khí"},
            headers={"X-Sales-Webhook-Token": "super-secret-wh-tok"},
        )
        assert r_wh.status_code == 200 and r_wh.json()["ok"] is True

        # 7. A2A card parity
        card = build_agent_card()
        assert len(card["skills"]) == 24
        assert set(card["sales_tools"]) == SALES_CHAT_TOOL_NAMES
        assert "isocert://pricing/catalog" in card["resources"]
    finally:
        monkeypatch.setattr(settings, "sales_webhook_token", old_token)
        reset_user_auth_store()


def test_wave3_telegram_sales_rbac(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import api.gateways.telegram_sales as tg_sales
    from api.gateways.base_gateway import sign_callback_payload
    from src.sales.orchestrator import SalesAdvisorOrchestrator

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "sales_tg.db")
    init_rag_schema(db)
    auth = UserAuthStore(adapter=db)
    ua = auth.create_user(username="tg_a", password="password123", role="member", telegram_user_id="50001", permissions={"can_use_sales": True, "max_discount_pct": 5.0})
    ub = auth.create_user(username="tg_b", password="password123", role="member", telegram_user_id="50002", permissions={"can_use_sales": False})
    adm = auth.create_user(username="tg_adm", password="password123", role="admin", telegram_user_id="50009")
    pa, pb, p_adm = auth.to_principal(ua), auth.to_principal(ub), auth.to_principal(adm)
    orch = SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "tg_exports")
    monkeypatch.setattr(tg_sales, "_get_sales_orch", lambda _db=None: orch)
    secret = "tg-hmac-test-secret"

    # Member B denied /sales & /hs & /crm
    assert tg_sales.render_sales_menu(pb, "TG-50002", secret)["ok"] is False
    assert tg_sales.handle_hs_command(pb, "TG-50002", "cà phê", secret, db=db)["ok"] is False

    # Member A runs /hs and /quote (exceeding 5% -> pending approval)
    assert tg_sales.handle_hs_command(pa, "TG-50001", "nước yến sào", secret, db=db)["ok"] is True
    q_res = tg_sales.handle_quote_command(pa, "TG-50001", "Công ty TG A | Chế biến trà | 25 NV | 12%", secret, db=db)
    assert q_res["ok"] is True and q_res["lifecycle_status"] == "PENDING_DISCOUNT_APPROVAL"

    # Member A tries Admin discount approval callback -> denied!
    pending = orch.repo.list_discount_approvals(p_adm, status="pending")
    assert pending
    aid = pending[0]["approval_id"]
    assert tg_sales.handle_sales_callback(pa, "TG-50001", aid, "apv", secret, db=db)["ok"] is False

    # Admin approves via callback -> succeeds!
    _ = sign_callback_payload("q", aid, "apv", secret=secret)
    assert tg_sales.handle_sales_callback(p_adm, "TG-50009", aid, "apv", secret, db=db)["ok"] is True
    crm_adm = tg_sales.render_crm_view(p_adm, "TG-50009", secret, db=db)
    assert crm_adm["ok"] is True and crm_adm["sessions_count"] == 1


