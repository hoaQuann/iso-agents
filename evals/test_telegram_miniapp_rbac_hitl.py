"""Milestone 2 & 3 tests: Telegram Mini App `initData` HMAC, Granular RBAC, Immediate Revocation, HITL #2 (76 docs), HITL #3 (50 forms), Sales Slides, and Security/Middleware Invariants."""

from __future__ import annotations

from datetime import datetime
import hashlib
import hmac
import json
from pathlib import Path
import time
from typing import Any
from urllib.parse import urlencode

from docx import Document as DocxDocument
from fastapi.testclient import TestClient
import pytest

import api.auth_routes as auth_routes
import api.forms_bulk_routes as forms_bulk_routes
import api.main as api_main
import api.sales_routes as sales_routes
import api.telegram_webapp_routes as tg_webapp_routes
from src.agents.chat_memory_agent import _build_chat_tools
from src.agents.form_builder_agent import document_ast_sha256
from src.core.live_graph_bus import live_graph_bus
from src.core.settings import get_settings
from src.core.state import (
    BannerMetadata,
    CompanyProfile,
    DocumentAST,
    DocumentBlock,
    DocumentPlanItem,
    MasterDocumentPlan,
    OperationalFormDraft,
    OperationalFormField,
    QAReport,
    ScopeInfo,
)
from src.core.user_auth import (
    UserAuthStore,
    get_session_signing_secret,
    issue_session_token,
    reset_user_auth_store,
    verify_session_token,
    verify_telegram_webapp_init_data,
)
import src.core.user_auth as ua_mod
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import init_rag_schema
from src.knowledge.persistent_store import PersistentWebMemoryStore
import src.knowledge.persistent_store as ps_mod
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, clear_rag_vector_cache
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.pricing_calculator import clear_pricing_cache
from src.sales.prompts_loader import clear_sales_catalog_cache
from src.sales.schemas import CustomerIntakeInput
from src.tools.legal_chat_tools import LEGAL_CHAT_TOOL_DECLARATIONS
from src.tools.sales_chat_tools import SALES_CHAT_TOOL_DECLARATIONS

_BOT_TOKEN = "7777777777:AAFakeUnitTestBotToken1234567890"


def _build_signed_init_data(
    bot_token: str,
    user_obj: dict[str, Any],
    *,
    auth_date: int | None = None,
    include_signature: bool = True,
    extra_params: dict[str, str] | None = None,
) -> str:
    """Build an authentic Telegram WebApp `initData` query string signed with `WebAppData` HMAC-SHA256."""
    ts = int(auth_date if auth_date is not None else time.time())
    params: dict[str, str] = {
        "auth_date": str(ts),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(user_obj, separators=(",", ":"), ensure_ascii=False),
    }
    if include_signature:
        params["signature"] = "ed25519_mock_client_signature_payload_v2"
    if extra_params:
        params.update(extra_params)

    data_check_string = "\n".join(f"{k}={v}" for k, v in sorted(params.items(), key=lambda kv: kv[0]))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    ordered = list(params.items()) + [("hash", sig_hash)]
    return urlencode(ordered)


def _make_sample_docx(path: Path, title: str) -> Path:
    doc = DocxDocument()
    doc.add_heading(title, level=1)
    doc.add_paragraph("Nội dung mẫu kiểm thử HITL #2 chuẩn TCVN 6909:2001.")
    doc.save(str(path))
    return path


def _make_sample_ast(doc_code: str, doc_title: str, company_name: str = "Công ty TNHH Kiểm Thử ISO") -> DocumentAST:
    return DocumentAST(
        doc_code=doc_code,
        doc_title=doc_title,
        doc_type="iso_procedure",
        output_subfolder="02_Quy_trinh",
        banner=BannerMetadata(
            company_name=company_name,
            company_short_name="KTISO",
            document_title=doc_title,
            doc_code=doc_code,
        ),
        blocks=[
            DocumentBlock(block_type="heading", level=1, text="1. Mục đích & Phạm vi"),
            DocumentBlock(block_type="paragraph", text="Quy trình kiểm soát hồ sơ và biểu mẫu vận hành."),
        ],
    )


def _seed_hitl2_and_hitl3_task(
    store: PersistentWebMemoryStore,
    *,
    session_id: str,
    task_id: str,
    owner_id: str,
    tmp_path: Path,
    planned_count: int = 76,
    passed_count: int = 20,
    failed_count: int = 5,
    forms_count: int = 50,
    legacy_empty_workflow: bool = False,
) -> dict[str, Any]:
    store.create_session(session_id=session_id, title=f"Hồ sơ {task_id}", owner_id=owner_id)
    now_iso = datetime.now().isoformat(timespec="seconds")

    plan_docs: list[DocumentPlanItem] = []
    qa_reports: dict[str, QAReport] = {}
    drafted_asts: dict[str, DocumentAST] = {}

    for idx in range(1, planned_count + 1):
        code = f"DOC-{idx:03d}"
        title = f"Quy trình & Hướng dẫn ISO số {idx:03d}"
        plan_docs.append(
            DocumentPlanItem(
                doc_code=code,
                doc_title=title,
                doc_type="iso_procedure",
                owner_specialist="specialist_iso",
                action="TAILOR",
                output_subfolder="02_Quy_trinh",
            )
        )

    sample_docx = _make_sample_docx(tmp_path / f"{task_id}_sample.docx", f"Tài liệu mẫu {task_id}")
    if not legacy_empty_workflow:
        for idx in range(1, passed_count + failed_count + 1):
            code = f"DOC-{idx:03d}"
            title = f"Quy trình & Hướng dẫn ISO số {idx:03d}"
            is_passed = idx <= passed_count
            store.save_generated_docx(
                session_id=session_id,
                task_id=task_id,
                doc_code=code,
                file_path=sample_docx,
                subfolder="02_Quy_trinh",
                qa_passed=is_passed,
                owner_id=owner_id,
            )
            ast_obj = _make_sample_ast(code, title)
            drafted_asts[code] = ast_obj
            qa_reports[code] = QAReport(
                doc_code=code,
                docx_path=str(sample_docx),
                passed=is_passed,
                issues=[] if is_passed else [],
                gate_decision="pass" if is_passed else "retry_required",
                blocking_count=0 if is_passed else 1,
            )
            if not is_passed:
                from src.core.state import QAIssue

                qa_reports[code].issues = [
                    QAIssue(
                        layer="semantic_compliance",
                        severity="error",
                        doc_code=code,
                        message=f"Thiếu bảng phân công trách nhiệm ở {code}",
                    )
                ]

        profile = CompanyProfile(
            company_full_name="Công ty TNHH Kiểm Thử ISO Mini App",
            tax_code="0109998887",
            hq_address="123 Nguyễn Trãi, Thanh Xuân, Hà Nội",
            scopes=ScopeInfo(assessment_scope="Sản xuất và kinh doanh thiết bị công nghiệp"),
        )
        wf_state = {
            "task_id": task_id,
            "status": "hitl_2_paused",
            "company_profile": profile,
            "master_plan": MasterDocumentPlan(
                is_integrated_ims=True,
                summary_vi=f"Kế hoạch {planned_count} tài liệu ISO",
                documents=plan_docs,
            ),
            "drafted_asts": drafted_asts,
            "qa_reports": qa_reports,
        }
        store.save_workflow_state(session_id, wf_state)
        src_ast = drafted_asts["DOC-001"]
        src_sha = document_ast_sha256(src_ast)
    else:
        src_sha = "legacy-sha256-0001"

    created_forms: list[OperationalFormDraft] = []
    for f_idx in range(1, forms_count + 1):
        fid = f"{task_id}-FRM-{f_idx:03d}"
        fcode = f"BM-{f_idx:03d}"
        form = OperationalFormDraft(
            form_id=fid,
            task_id=task_id,
            session_id=session_id,
            form_code=fcode,
            form_title=f"Biểu mẫu vận hành số {f_idx:03d}",
            company_name="Công ty TNHH Kiểm Thử ISO Mini App",
            source_doc_code="DOC-001",
            source_doc_title="Quy trình & Hướng dẫn ISO số 001",
            source_doc_type="iso_procedure",
            source_ast_sha256=src_sha,
            source_section="5. Hồ sơ lưu",
            source_excerpt=f"Lưu hồ sơ {fcode} tối thiểu 3 năm.",
            responsible_department="Phòng QA/QC",
            retention_period="03 năm",
            fields=[
                OperationalFormField(
                    field_name="Ngày kiểm tra",
                    field_type="date",
                    required=True,
                    needs_confirmation=True,
                ),
                OperationalFormField(
                    field_name="Người thực hiện",
                    field_type="text",
                    required=True,
                    needs_confirmation=True,
                ),
            ],
            status="pending_review",
            created_at=now_iso,
            updated_at=now_iso,
        )
        created_forms.append(store.create_operational_form_draft(form, owner_id=owner_id))

    return {
        "session_id": session_id,
        "task_id": task_id,
        "form_ids": [f.form_id for f in created_forms],
    }


@pytest.fixture()
def isolated_miniapp(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "miniapp_rbac_hitl.db"
    out_dir = tmp_path / "miniapp_out"

    monkeypatch.setenv("SQLITE_DB_PATH", str(db_path))
    monkeypatch.setenv("OUTPUT_DIR", str(out_dir))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("POSTGRES_URL", "")
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    monkeypatch.setenv("ACCESS_PASSWORD", "")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", _BOT_TOKEN)
    monkeypatch.setenv("GATEWAY_ALLOWED_USER_IDS", "88001,88002,88003,88009")
    monkeypatch.setenv("GATEWAY_ADMIN_USER_IDS", "88009")
    get_settings.cache_clear()
    reset_user_auth_store()
    clear_pricing_cache()
    clear_sales_catalog_cache()
    clear_rag_vector_cache()

    db = DualDatabaseAdapter(database_url="", sqlite_path=db_path)
    init_rag_schema(db)
    auth_store = UserAuthStore(adapter=db)
    mem_store = PersistentWebMemoryStore(adapter=db)
    sales_orch = SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=out_dir)

    monkeypatch.setattr(ua_mod, "_STORE_SINGLETON", auth_store)
    monkeypatch.setattr(ps_mod, "_DEFAULT_WEB_MEMORY", mem_store)
    monkeypatch.setattr(ps_mod, "get_web_memory_store", lambda: mem_store)
    monkeypatch.setattr(api_main, "get_user_auth_store", lambda: auth_store)
    monkeypatch.setattr(api_main, "get_web_memory_store", lambda: mem_store)
    monkeypatch.setattr(auth_routes, "get_user_auth_store", lambda: auth_store)
    monkeypatch.setattr(forms_bulk_routes, "get_web_memory_store", lambda: mem_store)
    monkeypatch.setattr(tg_webapp_routes, "get_user_auth_store", lambda: auth_store)
    monkeypatch.setattr(tg_webapp_routes, "get_web_memory_store", lambda: mem_store)
    monkeypatch.setattr(sales_routes, "_get_orchestrator", lambda: sales_orch)

    # DB users with distinct granular RBAC profiles
    u_delivery = auth_store.create_user(
        username="delivery_only",
        password="password123",
        display_name="Chuyên gia Delivery",
        role="member",
        telegram_user_id="70001",
        permissions={
            "can_use_chat": True,
            "can_use_delivery": True,
            "can_use_sales": False,
            "can_export_sales_files": False,
            "can_handoff_to_delivery": False,
        },
    )
    u_delivery_b = auth_store.create_user(
        username="delivery_other",
        password="password123",
        display_name="Chuyên gia B",
        role="member",
        telegram_user_id="70002",
        permissions={
            "can_use_chat": True,
            "can_use_delivery": True,
            "can_use_sales": False,
        },
    )
    u_sales = auth_store.create_user(
        username="sales_only",
        password="password123",
        display_name="Chuyên viên Sales",
        role="member",
        telegram_user_id="70003",
        permissions={
            "can_use_chat": True,
            "can_use_sales": True,
            "can_export_sales_files": True,
            "can_use_delivery": False,
            "max_discount_pct": 15.0,
        },
    )
    u_admin = auth_store.create_user(
        username="miniapp_admin",
        password="password123",
        display_name="Admin Hệ thống",
        role="admin",
        telegram_user_id="70009",
    )

    client = TestClient(api_main.app)
    yield {
        "client": client,
        "db": db,
        "auth_store": auth_store,
        "mem_store": mem_store,
        "sales_orch": sales_orch,
        "tmp_path": tmp_path,
        "u_delivery": u_delivery,
        "u_delivery_b": u_delivery_b,
        "u_sales": u_sales,
        "u_admin": u_admin,
    }

    get_settings.cache_clear()
    reset_user_auth_store()
    clear_pricing_cache()
    clear_sales_catalog_cache()
    clear_rag_vector_cache()


def test_init_data_hmac_verification_and_fail_closed(isolated_miniapp, monkeypatch: pytest.MonkeyPatch) -> None:
    ctx = isolated_miniapp
    client: TestClient = ctx["client"]

    # 1. Valid signed initData WITH `signature` param succeeds for DB user
    db_init = _build_signed_init_data(
        _BOT_TOKEN,
        {"id": 70001, "first_name": "Chuyên gia", "username": "delivery_tg"},
        include_signature=True,
        extra_params={"start_param": "hitl2"},
    )
    r_db = client.post("/api/v1/tg-webapp/auth", json={"init_data": db_init})
    assert r_db.status_code == 200
    body_db = r_db.json()
    assert body_db["ok"] is True
    assert body_db["token"].startswith("iso1.")
    assert body_db["user"]["canonical_owner_id"] == "usr:delivery_only"
    assert body_db["user"]["permissions"]["can_use_delivery"] is True
    assert body_db["user"]["permissions"]["can_use_sales"] is False

    # 2. Valid signed initData WITH `signature` param succeeds for env-allowlisted tg:<id> (member & admin)
    env_member_init = _build_signed_init_data(
        _BOT_TOKEN,
        {"id": 88001, "first_name": "EnvMember"},
        include_signature=True,
    )
    r_env_m = client.post("/api/v1/tg-webapp/auth", json={"init_data": env_member_init})
    assert r_env_m.status_code == 200
    assert r_env_m.json()["user"]["user_id"] == "tg:88001"
    assert r_env_m.json()["user"]["is_admin"] is False

    env_admin_init = _build_signed_init_data(
        _BOT_TOKEN,
        {"id": 88009, "first_name": "EnvAdmin"},
        include_signature=True,
    )
    r_env_a = client.post("/api/v1/tg-webapp/auth", json={"init_data": env_admin_init})
    assert r_env_a.status_code == 200
    assert r_env_a.json()["user"]["user_id"] == "tg:88009"
    assert r_env_a.json()["user"]["is_admin"] is True

    # 3. Fail-closed crypto & replay rejections
    # 3a. Forged hash
    forged = db_init.rsplit("hash=", 1)[0] + "hash=" + ("0" * 64)
    assert client.post("/api/v1/tg-webapp/auth", json={"init_data": forged}).status_code == 401

    # 3b. Tampered user JSON without re-signing
    tampered = db_init.replace("70001", "70009")
    assert client.post("/api/v1/tg-webapp/auth", json={"init_data": tampered}).status_code == 401

    # 3c. Missing hash
    no_hash = "&".join(part for part in db_init.split("&") if not part.startswith("hash="))
    assert client.post("/api/v1/tg-webapp/auth", json={"init_data": no_hash}).status_code == 401

    # 3d. Expired auth_date (> 3600s)
    expired_init = _build_signed_init_data(
        _BOT_TOKEN,
        {"id": 70001, "first_name": "Expired"},
        auth_date=int(time.time()) - 7200,
    )
    assert client.post("/api/v1/tg-webapp/auth", json={"init_data": expired_init}).status_code == 401

    # 3e. Future auth_date (> now + 60)
    future_init = _build_signed_init_data(
        _BOT_TOKEN,
        {"id": 70001, "first_name": "Future"},
        auth_date=int(time.time()) + 300,
    )
    assert client.post("/api/v1/tg-webapp/auth", json={"init_data": future_init}).status_code == 401

    # 3f. Unknown tg_user_id (valid signature, not in DB or env allowlist)
    unknown_init = _build_signed_init_data(
        _BOT_TOKEN,
        {"id": 999999, "first_name": "Stranger"},
    )
    assert client.post("/api/v1/tg-webapp/auth", json={"init_data": unknown_init}).status_code == 403

    # 3g. Unit-level check of verify_telegram_webapp_init_data missing bot_token & max_age_seconds
    with pytest.raises(ValueError, match="bot_token"):
        verify_telegram_webapp_init_data(db_init, "")
    with pytest.raises(ValueError, match="hết hạn"):
        verify_telegram_webapp_init_data(expired_init, _BOT_TOKEN, max_age_seconds=3600)

    # 3h. Endpoint missing TELEGRAM_BOT_TOKEN fails closed (503)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "")
    get_settings.cache_clear()
    r_notok = client.post("/api/v1/tg-webapp/auth", json={"init_data": db_init})
    assert r_notok.status_code in (401, 503)


def test_granular_rbac_revocation_and_cross_tenant_isolation(isolated_miniapp) -> None:
    ctx = isolated_miniapp
    client: TestClient = ctx["client"]
    auth_store: UserAuthStore = ctx["auth_store"]
    mem_store: PersistentWebMemoryStore = ctx["mem_store"]
    sales_orch: SalesAdvisorOrchestrator = ctx["sales_orch"]
    tmp_path: Path = ctx["tmp_path"]

    # Seed tasks for Delivery A, Delivery B, and a Sales session for Sales C
    p_del_a = auth_store.to_principal(ctx["u_delivery"])
    p_del_b = auth_store.to_principal(ctx["u_delivery_b"])
    p_sales = auth_store.to_principal(ctx["u_sales"])

    task_a = _seed_hitl2_and_hitl3_task(
        mem_store,
        session_id="SES-DEL-A",
        task_id="ISO-MINI-A",
        owner_id=p_del_a.canonical_owner_id,
        tmp_path=tmp_path,
        planned_count=3,
        passed_count=2,
        failed_count=0,
        forms_count=2,
    )
    task_b = _seed_hitl2_and_hitl3_task(
        mem_store,
        session_id="SES-DEL-B",
        task_id="ISO-MINI-B",
        owner_id=p_del_b.canonical_owner_id,
        tmp_path=tmp_path,
        planned_count=2,
        passed_count=1,
        failed_count=0,
        forms_count=1,
    )
    sales_res = sales_orch.create_and_analyze_session(
        p_sales,
        CustomerIntakeInput(
            company_name="Công ty TNHH Trà Bảo Lộc",
            tax_code="0318889991",
            headquarters_address="TP. Bảo Lộc, Lâm Đồng",
            business_scope="Sản xuất và đóng gói trà xanh, trà ô long",
            estimated_total_employees=35,
            department_count=4,
            requested_standards=["ISO 22000:2018"],
        ),
    )
    sales_sid = sales_res.session_id

    # Authenticate via Telegram initData
    tok_del_a = client.post(
        "/api/v1/tg-webapp/auth",
        json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 70001})},
    ).json()["token"]
    tok_sales = client.post(
        "/api/v1/tg-webapp/auth",
        json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 70003})},
    ).json()["token"]
    tok_env_member = client.post(
        "/api/v1/tg-webapp/auth",
        json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 88002})},
    ).json()["token"]

    hdr_del_a = {"Authorization": f"Bearer {tok_del_a}"}
    hdr_sales = {"Authorization": f"Bearer {tok_sales}"}
    hdr_env_m = {"Authorization": f"Bearer {tok_env_member}"}

    # 1. Env-allowlisted tg:<id> token works on /bootstrap and allowed routes
    r_boot_env = client.get("/api/v1/tg-webapp/bootstrap", headers=hdr_env_m)
    assert r_boot_env.status_code == 200
    assert r_boot_env.json()["user"]["user_id"] == "tg:88002"
    assert client.get("/api/v1/tg-webapp/hitl2/bundles", headers=hdr_env_m).status_code == 200

    # 2. Delivery-only member: allowed HITL #2/#3, denied Sales & Admin
    r_boot_del = client.get("/api/v1/tg-webapp/bootstrap", headers=hdr_del_a)
    assert r_boot_del.status_code == 200
    assert r_boot_del.json()["capabilities"] == {
        "hitl2": True,
        "hitl3": True,
        "sales_deck": False,
        "admin_rbac": False,
    }
    assert client.get(f"/api/v1/tg-webapp/hitl2/{task_a['task_id']}/docs", headers=hdr_del_a).status_code == 200
    assert client.get(f"/api/v1/tg-webapp/hitl3/{task_a['task_id']}/forms", headers=hdr_del_a).status_code == 200
    assert client.get(f"/api/v1/tg-webapp/sales/{sales_sid}/slides", headers=hdr_del_a).status_code == 403
    assert client.get("/api/v1/sales/sessions", headers=hdr_del_a).status_code == 403
    assert client.get("/api/v1/admin/users", headers=hdr_del_a).status_code == 403
    assert client.post("/api/v1/admin/users", json={"username": "bad", "password": "password123"}, headers=hdr_del_a).status_code == 403

    # 3. Sales-only member: allowed /tg-webapp/sales/* (10+ slides), denied HITL #2/#3 & Admin
    r_boot_sales = client.get("/api/v1/tg-webapp/bootstrap", headers=hdr_sales)
    assert r_boot_sales.status_code == 200
    assert r_boot_sales.json()["capabilities"] == {
        "hitl2": False,
        "hitl3": False,
        "sales_deck": True,
        "admin_rbac": False,
    }
    r_slides = client.get(f"/api/v1/tg-webapp/sales/{sales_sid}/slides", headers=hdr_sales)
    assert r_slides.status_code == 200
    slides_body = r_slides.json()
    assert slides_body["ok"] is True
    assert slides_body["session_id"] == sales_sid
    assert slides_body["total_slides"] >= 10
    assert len(slides_body["slides"]) >= 10

    assert client.get("/api/v1/tg-webapp/hitl2/bundles", headers=hdr_sales).status_code == 403
    assert client.get(f"/api/v1/tg-webapp/hitl2/{task_a['task_id']}/docs", headers=hdr_sales).status_code == 403
    assert (
        client.post(
            f"/api/v1/tg-webapp/hitl2/{task_a['task_id']}/review",
            json={"decision": "approved"},
            headers=hdr_sales,
        ).status_code
        == 403
    )
    assert client.get(f"/api/v1/tg-webapp/hitl3/{task_a['task_id']}/forms", headers=hdr_sales).status_code == 403
    assert client.post(f"/api/v1/forms/{task_a['task_id']}/approve-all", json={}, headers=hdr_sales).status_code == 403
    assert client.get("/api/v1/admin/users", headers=hdr_sales).status_code == 403

    # 4. Cross-tenant isolation: Delivery A cannot read/review Delivery B's task
    assert client.get(f"/api/v1/tg-webapp/hitl2/{task_b['task_id']}/docs", headers=hdr_del_a).status_code == 403
    assert (
        client.post(
            f"/api/v1/tg-webapp/hitl2/{task_b['task_id']}/review",
            json={"decision": "approved"},
            headers=hdr_del_a,
        ).status_code
        == 403
    )
    assert client.get(f"/api/v1/tg-webapp/hitl3/{task_b['task_id']}/forms", headers=hdr_del_a).status_code == 403
    assert client.post(f"/api/v1/forms/{task_b['task_id']}/approve-all", json={}, headers=hdr_del_a).status_code == 403

    # 5. Immediate revocation (is_active=False) revokes BOTH existing iso1.* tokens and new initData auth
    # 5a. DB user
    auth_store.update_user(ctx["u_delivery"]["user_id"], is_active=False)
    assert client.get("/api/v1/tg-webapp/bootstrap", headers=hdr_del_a).status_code == 401
    assert client.get(f"/api/v1/tg-webapp/hitl2/{task_a['task_id']}/docs", headers=hdr_del_a).status_code == 401
    assert (
        client.post(
            "/api/v1/tg-webapp/auth",
            json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 70001})},
        ).status_code
        == 403
    )

    # 5b. Env-allowlisted tg:<id> user overridden by DB record with is_active=False
    auth_store.create_user(
        username="revoked_env_tg",
        password="password123",
        role="member",
        telegram_user_id="88002",
        is_active=False,
    )
    secret = get_session_signing_secret(auth_store.db)
    assert verify_session_token(tok_env_member, secret=secret, store=auth_store) is None
    assert client.get("/api/v1/tg-webapp/bootstrap", headers=hdr_env_m).status_code == 401
    assert (
        client.post(
            "/api/v1/tg-webapp/auth",
            json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 88002})},
        ).status_code
        == 403
    )


def test_hitl2_76_docs_and_hitl3_50_forms_workflows(isolated_miniapp) -> None:
    ctx = isolated_miniapp
    client: TestClient = ctx["client"]
    auth_store: UserAuthStore = ctx["auth_store"]
    mem_store: PersistentWebMemoryStore = ctx["mem_store"]
    tmp_path: Path = ctx["tmp_path"]

    p_del = auth_store.to_principal(ctx["u_delivery"])
    main_seed = _seed_hitl2_and_hitl3_task(
        mem_store,
        session_id="SES-76-50",
        task_id="ISO-76-50",
        owner_id=p_del.canonical_owner_id,
        tmp_path=tmp_path,
        planned_count=76,
        passed_count=20,
        failed_count=5,
        forms_count=50,
        legacy_empty_workflow=False,
    )
    legacy_seed = _seed_hitl2_and_hitl3_task(
        mem_store,
        session_id="SES-LEGACY-50",
        task_id="ISO-LEGACY-50",
        owner_id=p_del.canonical_owner_id,
        tmp_path=tmp_path,
        planned_count=0,
        passed_count=0,
        failed_count=0,
        forms_count=50,
        legacy_empty_workflow=True,
    )

    tok_del = client.post(
        "/api/v1/tg-webapp/auth",
        json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 70001})},
    ).json()["token"]
    hdr_del = {"Authorization": f"Bearer {tok_del}"}

    # 1. HITL #2: 76 planned docs merged with partial generated_documents & qa_reports + pagination + search
    r_p1 = client.get(
        f"/api/v1/tg-webapp/hitl2/{main_seed['task_id']}/docs?limit=20&offset=0",
        headers=hdr_del,
    )
    assert r_p1.status_code == 200
    d1 = r_p1.json()
    assert d1["total_all"] == 76
    assert d1["total"] == 76
    assert d1["passed_count"] == 20
    assert d1["failed_count"] == 5
    assert d1["pending_count"] == 51
    assert len(d1["docs"]) == 20
    assert d1["docs"][0]["doc_code"] == "DOC-001"
    assert d1["docs"][0]["status"] == "passed"

    r_p_failed = client.get(
        f"/api/v1/tg-webapp/hitl2/{main_seed['task_id']}/docs?status=failed&limit=20&offset=0",
        headers=hdr_del,
    )
    assert r_p_failed.status_code == 200
    assert r_p_failed.json()["total"] == 5
    assert all(x["status"] == "failed" and len(x["qa_issues"]) >= 1 for x in r_p_failed.json()["docs"])

    r_p_search = client.get(
        f"/api/v1/tg-webapp/hitl2/{main_seed['task_id']}/docs?q=DOC-042",
        headers=hdr_del,
    )
    assert r_p_search.status_code == 200
    assert r_p_search.json()["total"] == 1
    assert r_p_search.json()["docs"][0]["doc_code"] == "DOC-042"
    assert r_p_search.json()["docs"][0]["status"] == "pending_execution"

    # Collect all 76 across paginated pages
    collected_codes: list[str] = []
    for offset in (0, 20, 40, 60):
        rp = client.get(
            f"/api/v1/tg-webapp/hitl2/{main_seed['task_id']}/docs?limit=20&offset={offset}",
            headers=hdr_del,
        )
        assert rp.status_code == 200
        collected_codes.extend(item["doc_code"] for item in rp.json()["docs"])
    assert len(collected_codes) == 76
    assert len(set(collected_codes)) == 76

    # 2. HITL #2 review: single-doc review preserves bundle decision, then bundle-level review persists idempotently
    r_doc_rev = client.post(
        f"/api/v1/tg-webapp/hitl2/{main_seed['task_id']}/review",
        json={
            "decision": "approved",
            "doc_code": "DOC-001",
            "reviewer_note": "Tài liệu DOC-001 đạt yêu cầu.",
        },
        headers=hdr_del,
    )
    assert r_doc_rev.status_code == 200
    assert r_doc_rev.json()["review"]["doc_reviews"]["DOC-001"] == "approved"
    assert r_doc_rev.json()["review"]["decision"] == "pending"

    bundle_review_payload = {
        "decision": "approved",
        "reviewer_note": "Đã rà soát đầy đủ hồ sơ.",
    }
    r_rev1 = client.post(
        f"/api/v1/tg-webapp/hitl2/{main_seed['task_id']}/review",
        json=bundle_review_payload,
        headers=hdr_del,
    )
    r_rev2 = client.post(
        f"/api/v1/tg-webapp/hitl2/{main_seed['task_id']}/review",
        json=bundle_review_payload,
        headers=hdr_del,
    )
    assert r_rev1.status_code == 200 and r_rev2.status_code == 200
    assert r_rev2.json()["review"]["decision"] == "approved"
    assert r_rev2.json()["review"]["doc_reviews"]["DOC-001"] == "approved"

    r_after = client.get(
        f"/api/v1/tg-webapp/hitl2/{main_seed['task_id']}/docs?q=DOC-001",
        headers=hdr_del,
    )
    assert r_after.status_code == 200
    assert r_after.json()["review"]["decision"] == "approved"
    assert r_after.json()["docs"][0]["review_status"] == "approved"

    # 3. HITL #3: 50 operational forms (normal task + legacy task without workflow_state_json)
    r_f50 = client.get(f"/api/v1/tg-webapp/hitl3/{main_seed['task_id']}/forms", headers=hdr_del)
    assert r_f50.status_code == 200
    assert r_f50.json()["total"] == 50
    assert len(r_f50.json()["forms"]) == 50

    r_leg = client.get(f"/api/v1/tg-webapp/hitl3/{legacy_seed['task_id']}/forms", headers=hdr_del)
    assert r_leg.status_code == 200
    assert r_leg.json()["total"] == 50
    assert len(r_leg.json()["forms"]) == 50

    # Single form review with `fields`
    first_form = r_f50.json()["forms"][0]
    r_single = client.patch(
        f"/api/v1/forms/{main_seed['task_id']}/{first_form['form_id']}/review",
        json={
            "decision": "approve",
            "form_code": first_form["form_code"],
            "form_title": first_form["form_title"],
            "responsible_department": "Phòng QA/QC",
            "retention_period": "05 năm",
            "fields": first_form["fields"],
            "reviewer_note": "Duyệt mẫu đầu tiên trên Mini App",
        },
        headers=hdr_del,
    )
    assert r_single.status_code == 200
    assert r_single.json()["form"]["status"] == "approved"

    # Bulk approve remaining 49 pending forms
    r_bulk = client.post(
        f"/api/v1/forms/{main_seed['task_id']}/approve-all",
        json={"reviewer_note": "Duyệt hàng loạt 49 biểu mẫu còn lại"},
        headers=hdr_del,
    )
    assert r_bulk.status_code == 200
    bulk_body = r_bulk.json()
    assert bulk_body["approved_count"] == 49
    assert bulk_body["already_approved_count"] == 1
    assert bulk_body["remaining_pending_count"] == 0
    assert len(bulk_body["forms"]) == 50
    assert all(f["status"] == "approved" for f in bulk_body["forms"])


def test_llm_tool_schemas_zero_rbac_and_selective_gzip_sse(isolated_miniapp) -> None:
    ctx = isolated_miniapp
    client: TestClient = ctx["client"]
    mem_store: PersistentWebMemoryStore = ctx["mem_store"]
    auth_store: UserAuthStore = ctx["auth_store"]
    tmp_path: Path = ctx["tmp_path"]

    # 1. Zero RBAC keys in LLM tool JSON schemas
    forbidden_keys = {"owner_id", "owner_ids", "user_role", "is_admin", "permissions", "principal"}
    rag_engine = PartitionedAgenticRAG(db=mem_store.db)
    admin_decls, _ = _build_chat_tools(
        rag_engine=rag_engine,
        mem=mem_store,
        client_key="test_cli",
        rag_dicts_acc=[],
        routed_buckets_acc=[],
        user_role="admin",
        can_use_sales=True,
    )
    member_decls, _ = _build_chat_tools(
        rag_engine=rag_engine,
        mem=mem_store,
        client_key="test_cli",
        rag_dicts_acc=[],
        routed_buckets_acc=[],
        user_role="member",
        can_use_sales=True,
    )

    def _collect_schema_keys(obj: Any) -> set[str]:
        found: set[str] = set()
        if isinstance(obj, dict):
            for k, v in obj.items():
                found.add(str(k))
                found |= _collect_schema_keys(v)
        elif isinstance(obj, list):
            for item in obj:
                found |= _collect_schema_keys(item)
        return found

    for decl_list in (admin_decls, member_decls, SALES_CHAT_TOOL_DECLARATIONS, LEGAL_CHAT_TOOL_DECLARATIONS):
        for decl in decl_list:
            params = decl.get("parameters") or {}
            keys_in_schema = _collect_schema_keys(params)
            overlap = keys_in_schema & forbidden_keys
            assert not overlap, f"Tool '{decl.get('name')}' exposes RBAC keys in schema: {overlap}"

    # 2. SSE /api/v1/stream/{task_id}/topology bypasses GZip, while JSON/JS routes use _SelectiveGZipMiddleware
    p_del = auth_store.to_principal(ctx["u_delivery"])
    _seed_hitl2_and_hitl3_task(
        mem_store,
        session_id="SES-SSE",
        task_id="ISO-SSE-1",
        owner_id=p_del.canonical_owner_id,
        tmp_path=tmp_path,
        planned_count=20,
        passed_count=10,
        failed_count=0,
        forms_count=1,
    )
    live_graph_bus.emit_sync("ISO-SSE-1", "intake", "done", meta={"test": True})

    tok_admin = issue_session_token(auth_store.to_principal(ctx["u_admin"]), secret=get_session_signing_secret(auth_store.db))
    gzip_hdr = {"Authorization": f"Bearer {tok_admin}", "Accept-Encoding": "gzip"}

    r_sse = client.get("/api/v1/stream/ISO-SSE-1/topology?once=true", headers=gzip_hdr)
    assert r_sse.status_code == 200
    assert (r_sse.headers.get("content-type") or "").startswith("text/event-stream")
    assert "gzip" not in (r_sse.headers.get("content-encoding") or "").lower()

    r_json = client.get("/api/v1/tg-webapp/hitl2/ISO-SSE-1/docs?limit=20", headers=gzip_hdr)
    assert r_json.status_code == 200
    assert r_json.headers.get("content-encoding") == "gzip"

    r_js = client.get("/app.js", headers={"Accept-Encoding": "gzip"})
    assert r_js.status_code == 200
    assert r_js.headers.get("content-encoding") == "gzip"


def test_m4_pitch_deck_10_plus_slides_and_export_gating(isolated_miniapp) -> None:
    """Sales Pitch Deck returns >=10 slides (stored & fallback when deck is None) and gates exports by can_export_sales_files."""
    ctx = isolated_miniapp
    client: TestClient = ctx["client"]
    auth_store: UserAuthStore = ctx["auth_store"]
    sales_orch: SalesAdvisorOrchestrator = ctx["sales_orch"]

    # Create a sales member WITHOUT export permission
    u_sales_noexp = auth_store.create_user(
        username="sales_no_export",
        password="password123",
        display_name="Sales No Export",
        role="member",
        telegram_user_id="70004",
        permissions={
            "can_use_chat": True,
            "can_use_sales": True,
            "can_export_sales_files": False,
            "can_use_delivery": False,
        },
    )
    p_noexp = auth_store.to_principal(u_sales_noexp)
    p_exp = auth_store.to_principal(ctx["u_sales"])

    sess_noexp = sales_orch.create_and_analyze_session(
        p_noexp,
        CustomerIntakeInput(
            company_name="Công ty TNHH Nông Sản Đà Lạt",
            tax_code="0317776661",
            headquarters_address="Đà Lạt, Lâm Đồng",
            business_scope="Sản xuất và đóng gói rau củ sấy",
            estimated_total_employees=45,
            department_count=5,
            requested_standards=["ISO 22000:2018"],
        ),
    )
    sess_exp = sales_orch.create_and_analyze_session(
        p_exp,
        CustomerIntakeInput(
            company_name="Công ty TNHH Cơ Khí Bình Dương",
            tax_code="0317776662",
            headquarters_address="Thuận An, Bình Dương",
            business_scope="Gia công cơ khí chính xác",
            estimated_total_employees=50,
            department_count=5,
            requested_standards=["ISO 9001:2015"],
        ),
    )

    tok_noexp = client.post(
        "/api/v1/tg-webapp/auth",
        json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 70004})},
    ).json()["token"]
    tok_exp = client.post(
        "/api/v1/tg-webapp/auth",
        json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 70003})},
    ).json()["token"]
    hdr_noexp = {"Authorization": f"Bearer {tok_noexp}"}
    hdr_exp = {"Authorization": f"Bearer {tok_exp}"}

    # 1) Stored deck >= 10 slides + can_export_sales_files=False hides available_files & blocks /finalize + /files/*
    r_noexp_slides = client.get(f"/api/v1/tg-webapp/sales/{sess_noexp.session_id}/slides", headers=hdr_noexp)
    assert r_noexp_slides.status_code == 200
    b_noexp = r_noexp_slides.json()
    assert b_noexp["total_slides"] >= 10 and len(b_noexp["slides"]) >= 10
    assert b_noexp["can_export_sales_files"] is False
    assert b_noexp["available_files"] == []

    assert client.post(f"/api/v1/sales/sessions/{sess_noexp.session_id}/agree", json={}, headers=hdr_noexp).status_code == 200
    assert client.post(f"/api/v1/sales/sessions/{sess_noexp.session_id}/finalize", json={}, headers=hdr_noexp).status_code == 403
    assert client.get(f"/api/v1/sales/sessions/{sess_noexp.session_id}/files/slides_pptx", headers=hdr_noexp).status_code == 403

    # 2) Fallback on-demand run_deck_agent when result.deck is None in DB payload
    stored_row = sales_orch.repo.get_session(p_exp, sess_exp.session_id)
    assert stored_row is not None
    raw_payload = dict(stored_row["payload"])
    raw_payload["deck"] = None
    sales_orch.repo.db.execute(
        "UPDATE sales_sessions SET payload_json = ? WHERE session_id = ?",
        (json.dumps(raw_payload, ensure_ascii=False), sess_exp.session_id),
    )

    r_exp_fallback = client.get(f"/api/v1/tg-webapp/sales/{sess_exp.session_id}/slides", headers=hdr_exp)
    assert r_exp_fallback.status_code == 200
    b_exp = r_exp_fallback.json()
    assert b_exp["total_slides"] >= 10 and len(b_exp["slides"]) >= 10
    assert b_exp["can_export_sales_files"] is True

    # 3) can_export_sales_files=True succeeds on agree -> finalize -> /slides available_files -> /files/*
    assert client.post(f"/api/v1/sales/sessions/{sess_exp.session_id}/agree", json={}, headers=hdr_exp).status_code == 200
    r_fin = client.post(f"/api/v1/sales/sessions/{sess_exp.session_id}/finalize", json={}, headers=hdr_exp)
    assert r_fin.status_code == 200

    r_after = client.get(f"/api/v1/tg-webapp/sales/{sess_exp.session_id}/slides", headers=hdr_exp)
    assert r_after.status_code == 200
    avail = r_after.json()["available_files"]
    assert len(avail) >= 1
    r_dl = client.get(f"/api/v1/sales/sessions/{sess_exp.session_id}/files/{avail[0]}", headers=hdr_exp)
    assert r_dl.status_code == 200 and len(r_dl.content) > 100


def test_m4_admin_rbac_crud_and_immediate_revocation(isolated_miniapp) -> None:
    """Admin CRUD via /api/v1/admin/users updates granular permissions and immediately revokes Mini App access when is_active=False."""
    ctx = isolated_miniapp
    client: TestClient = ctx["client"]
    mem_store: PersistentWebMemoryStore = ctx["mem_store"]
    tmp_path: Path = ctx["tmp_path"]

    tok_admin = client.post(
        "/api/v1/tg-webapp/auth",
        json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 70009})},
    ).json()["token"]
    hdr_admin = {"Authorization": f"Bearer {tok_admin}"}

    # Non-admin member denied on all /api/v1/admin/users endpoints
    tok_sales = client.post(
        "/api/v1/tg-webapp/auth",
        json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 70003})},
    ).json()["token"]
    hdr_sales = {"Authorization": f"Bearer {tok_sales}"}
    assert client.get("/api/v1/admin/users", headers=hdr_sales).status_code == 403

    # Admin creates new user with delivery-only permissions
    r_create = client.post(
        "/api/v1/admin/users",
        json={
            "username": "crud_mini_user",
            "password": "Password123!",
            "display_name": "CRUD Mini User",
            "role": "member",
            "telegram_user_id": "77701",
            "permissions": {
                "can_use_chat": True,
                "can_use_delivery": True,
                "can_use_sales": False,
                "max_discount_pct": 5.0,
            },
        },
        headers=hdr_admin,
    )
    assert r_create.status_code == 200
    created_uid = r_create.json()["user"]["user_id"]

    # Seed a task for this user
    _seed_hitl2_and_hitl3_task(
        mem_store,
        session_id="SES-CRUD-1",
        task_id="ISO-CRUD-1",
        owner_id="usr:crud_mini_user",
        tmp_path=tmp_path,
        planned_count=2,
        passed_count=1,
        failed_count=0,
        forms_count=1,
    )

    # New user logs into Mini App
    tok_u = client.post(
        "/api/v1/tg-webapp/auth",
        json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 77701})},
    ).json()["token"]
    hdr_u = {"Authorization": f"Bearer {tok_u}"}

    assert client.get("/api/v1/tg-webapp/bootstrap", headers=hdr_u).json()["capabilities"]["sales_deck"] is False
    assert client.get("/api/v1/tg-webapp/hitl2/ISO-CRUD-1/docs", headers=hdr_u).status_code == 200

    # Admin updates permissions (grants sales, raises discount cap, changes telegram_user_id)
    r_patch = client.patch(
        f"/api/v1/admin/users/{created_uid}",
        json={
            "telegram_user_id": "77702",
            "permissions": {
                "can_use_chat": True,
                "can_use_delivery": True,
                "can_use_sales": True,
                "max_discount_pct": 20.0,
            },
        },
        headers=hdr_admin,
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["user"]["permissions"]["can_use_sales"] is True
    assert r_patch.json()["user"]["permissions"]["max_discount_pct"] == 20.0
    assert client.get("/api/v1/tg-webapp/bootstrap", headers=hdr_u).json()["capabilities"]["sales_deck"] is True

    # Admin locks user (is_active=False) -> immediate 401/403 across Mini App endpoints
    r_lock = client.patch(
        f"/api/v1/admin/users/{created_uid}",
        json={"is_active": False},
        headers=hdr_admin,
    )
    assert r_lock.status_code == 200 and r_lock.json()["user"]["is_active"] is False

    assert client.get("/api/v1/tg-webapp/bootstrap", headers=hdr_u).status_code == 401
    assert client.get("/api/v1/tg-webapp/hitl2/ISO-CRUD-1/docs", headers=hdr_u).status_code == 401
    assert client.get("/api/v1/tg-webapp/hitl3/ISO-CRUD-1/forms", headers=hdr_u).status_code == 401
    assert client.get("/api/v1/tg-webapp/sales/SAL-ANY/slides", headers=hdr_u).status_code == 401
    assert (
        client.post(
            "/api/v1/tg-webapp/auth",
            json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 77702})},
        ).status_code
        == 403
    )

    # Admin deletes user cleanly
    assert client.delete(f"/api/v1/admin/users/{created_uid}", headers=hdr_admin).status_code == 200


def test_init_data_rejects_duplicate_keys_and_invalid_user_ids() -> None:
    """Gate 2 regression: reject duplicate query parameter keys and bool/0/negative/float/non-numeric user.id."""
    now_ts = int(time.time())
    valid_qs = _build_signed_init_data(_BOT_TOKEN, {"id": 88001, "first_name": "Valid"}, auth_date=now_ts)

    # 1. Duplicate `hash` parameter (fake first or fake last)
    with pytest.raises(ValueError, match="trùng lặp"):
        verify_telegram_webapp_init_data(f"hash={'0' * 64}&{valid_qs}", _BOT_TOKEN, now_ts=now_ts)
    with pytest.raises(ValueError, match="trùng lặp"):
        verify_telegram_webapp_init_data(f"{valid_qs}&hash={'0' * 64}", _BOT_TOKEN, now_ts=now_ts)

    # 2. Duplicate `user` or `auth_date` even if all pairs are validly signed
    secret_key = hmac.new(b"WebAppData", _BOT_TOKEN.encode("utf-8"), hashlib.sha256).digest()
    for dup_pairs in (
        [("auth_date", str(now_ts)), ("user", json.dumps({"id": 88001})), ("user", json.dumps({"id": 88009}))],
        [("auth_date", str(now_ts)), ("auth_date", str(now_ts - 10)), ("user", json.dumps({"id": 88001}))],
    ):
        dcs = "\n".join(f"{k}={v}" for k, v in sorted(dup_pairs, key=lambda kv: kv[0]))
        sig = hmac.new(secret_key, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
        qs = urlencode(dup_pairs + [("hash", sig)])
        with pytest.raises(ValueError, match="trùng lặp"):
            verify_telegram_webapp_init_data(qs, _BOT_TOKEN, now_ts=now_ts)

    # 3. Invalid user.id types/values (bool, 0, negative, float, non-numeric)
    for bad_id in (True, False, 0, -100, 123.45, "abc", "123abc", "-100", "0"):
        qs_bad = _build_signed_init_data(_BOT_TOKEN, {"id": bad_id}, auth_date=now_ts)
        with pytest.raises(ValueError):
            verify_telegram_webapp_init_data(qs_bad, _BOT_TOKEN, now_ts=now_ts)


def test_hitl2_review_rejects_approving_zero_executed_docs_with_409(isolated_miniapp) -> None:
    """Gate 2 regression: approving a planned bundle with 0 executed docs must return 409 Conflict."""
    ctx = isolated_miniapp
    client: TestClient = ctx["client"]
    mem_store: PersistentWebMemoryStore = ctx["mem_store"]
    auth_store: UserAuthStore = ctx["auth_store"]
    tmp_path: Path = ctx["tmp_path"]

    p_del = auth_store.to_principal(ctx["u_delivery"])
    task_id = "ISO-HITL2-ZERO-DOCS"
    session_id = "SES-HITL2-ZERO"
    mem_store.create_session(session_id=session_id, title="Zero Docs", owner_id=p_del.canonical_owner_id)
    profile = CompanyProfile(
        company_full_name="Công ty Chưa Sinh Tài Liệu",
        tax_code="0101112223",
        hq_address="Hà Nội",
        scopes=ScopeInfo(assessment_scope="Sản xuất"),
    )
    plan = MasterDocumentPlan(
        is_integrated_ims=False,
        summary_vi="Kế hoạch 2 tài liệu chưa chạy pha 2",
        documents=[
            DocumentPlanItem(
                doc_code="DOC-001",
                doc_title="Tài liệu 01",
                doc_type="iso_procedure",
                owner_specialist="specialist_iso",
                output_subfolder="01_QT",
            ),
            DocumentPlanItem(
                doc_code="DOC-002",
                doc_title="Tài liệu 02",
                doc_type="iso_procedure",
                owner_specialist="specialist_iso",
                output_subfolder="01_QT",
            ),
        ],
    )
    mem_store.save_workflow_state(
        session_id,
        {
            "task_id": task_id,
            "status": "awaiting-hitl-1",
            "company_profile": profile,
            "master_plan": plan,
            "drafted_asts": {},
            "qa_reports": {},
        },
    )

    tok_del = client.post(
        "/api/v1/tg-webapp/auth",
        json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 70001})},
    ).json()["token"]
    hdr_del = {"Authorization": f"Bearer {tok_del}"}

    r_app = client.post(
        f"/api/v1/tg-webapp/hitl2/{task_id}/review",
        json={"decision": "approve", "reviewer_note": "Cố tình duyệt khi chưa sinh file"},
        headers=hdr_del,
    )
    assert r_app.status_code == 409

    # Requesting changes on an unexecuted plan remains allowed
    r_rej = client.post(
        f"/api/v1/tg-webapp/hitl2/{task_id}/review",
        json={"decision": "reject", "reviewer_note": "Cần bổ sung trước khi sinh"},
        headers=hdr_del,
    )
    assert r_rej.status_code == 200
    assert r_rej.json()["review"]["decision"] == "changes_requested"
    _ = tmp_path


def test_hitl2_single_doc_review_preserves_bundle_decision_and_note(isolated_miniapp) -> None:
    """Gate 2 regression: reviewing a single doc updates doc_reviews[doc_code] without clobbering bundle decision or note."""
    ctx = isolated_miniapp
    client: TestClient = ctx["client"]
    mem_store: PersistentWebMemoryStore = ctx["mem_store"]
    auth_store: UserAuthStore = ctx["auth_store"]
    tmp_path: Path = ctx["tmp_path"]

    p_del = auth_store.to_principal(ctx["u_delivery"])
    seeded = _seed_hitl2_and_hitl3_task(
        mem_store,
        session_id="SES-SINGLE-DOC-REV",
        task_id="ISO-SINGLE-DOC-REV",
        owner_id=p_del.canonical_owner_id,
        tmp_path=tmp_path,
        planned_count=4,
        passed_count=4,
        failed_count=0,
        forms_count=1,
    )
    task_id = seeded["task_id"]

    tok_del = client.post(
        "/api/v1/tg-webapp/auth",
        json={"init_data": _build_signed_init_data(_BOT_TOKEN, {"id": 70001})},
    ).json()["token"]
    hdr_del = {"Authorization": f"Bearer {tok_del}"}

    # 1. Bundle-level reject with note
    r_bundle_rej = client.post(
        f"/api/v1/tg-webapp/hitl2/{task_id}/review",
        json={"decision": "reject", "reviewer_note": "Cần rà soát lại biểu mẫu đính kèm"},
        headers=hdr_del,
    )
    assert r_bundle_rej.status_code == 200
    assert r_bundle_rej.json()["review"]["decision"] == "changes_requested"
    assert r_bundle_rej.json()["review"]["note"] == "Cần rà soát lại biểu mẫu đính kèm"

    # 2. Single-doc approve with empty note preserves bundle-level decision & existing note
    r_doc1 = client.post(
        f"/api/v1/tg-webapp/hitl2/{task_id}/review",
        json={"decision": "approve", "doc_code": "DOC-001", "reviewer_note": ""},
        headers=hdr_del,
    )
    assert r_doc1.status_code == 200
    rev1 = r_doc1.json()["review"]
    assert rev1["doc_reviews"]["DOC-001"] == "approved"
    assert rev1["decision"] == "changes_requested"
    assert rev1["note"] == "Cần rà soát lại biểu mẫu đính kèm"

    # 3. Bundle-level approve, followed by single-doc reject on DOC-002 -> bundle decision stays "approved"
    r_bundle_app = client.post(
        f"/api/v1/tg-webapp/hitl2/{task_id}/review",
        json={"decision": "approve", "reviewer_note": "Đã duyệt tổng thể"},
        headers=hdr_del,
    )
    assert r_bundle_app.status_code == 200
    assert r_bundle_app.json()["review"]["decision"] == "approved"

    r_doc2 = client.post(
        f"/api/v1/tg-webapp/hitl2/{task_id}/review",
        json={"decision": "reject", "doc_code": "DOC-002"},
        headers=hdr_del,
    )
    assert r_doc2.status_code == 200
    rev2 = r_doc2.json()["review"]
    assert rev2["doc_reviews"]["DOC-001"] == "approved"
    assert rev2["doc_reviews"]["DOC-002"] == "changes_requested"
    assert rev2["decision"] == "approved"
    assert rev2["note"] == "Đã duyệt tổng thể"

    r_docs = client.get(f"/api/v1/tg-webapp/hitl2/{task_id}/docs", headers=hdr_del)
    assert r_docs.status_code == 200
    by_code = {d["doc_code"]: d for d in r_docs.json()["docs"]}
    assert by_code["DOC-001"]["review_status"] == "approved"
    assert by_code["DOC-002"]["review_status"] == "changes_requested"
    assert r_docs.json()["review"]["decision"] == "approved"

