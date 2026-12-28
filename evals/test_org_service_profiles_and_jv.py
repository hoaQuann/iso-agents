"""Tests for Multi-Org Service Profiles, Flexible 1-N Packages, Optional Joint-Venture & BI."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

import api.main as api_main
import api.sales_routes as sales_routes
from src.agents.chat_memory_agent import _build_assigned_org_context_block, _build_chat_tools
from src.core.user_auth import (
    UserAuthStore,
    get_session_signing_secret,
    issue_session_token,
    reset_user_auth_store,
)
from src.crm.analytics_service import CrmAnalyticsService
from src.crm.org_pricing_catalog_service import (
    create_pricing_org_profile,
    save_org_pricing_catalog,
)
from src.crm.pricing_service import (
    MultiOrgCompareLineRequest,
    MultiOrgComparisonRequest,
    MultiOrgPricingService,
)
from src.crm.unified_sync_service import sync_sales_session_to_crm
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.persistent_store import PersistentWebMemoryStore
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, init_rag_schema
from src.sales.exporters.doc_exporters import export_sales_bundle, render_quotation_markdown
from src.sales.llm_bridge import SalesLLMBridge
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.schemas import CustomerIntakeInput


def _make_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "org_profiles.db")
    init_rag_schema(db)
    auth = UserAuthStore(adapter=db)
    adm_row = auth.create_user(username="adm_sp", password="password123", role="admin")
    sitas_row = auth.create_user(
        username="expert_sitas",
        password="password123",
        role="member",
        organization_code="SITAS",
        organization_name="Công ty Cổ phần Tập đoàn SITAS",
        permissions={"can_use_chat": True, "can_use_sales": True, "can_view_pricing_catalog": True, "can_export_sales_files": True},
    )
    adm_p = auth.to_principal(adm_row)
    sitas_p = auth.to_principal(sitas_row)
    secret = get_session_signing_secret(db)
    adm_tok = issue_session_token(adm_p, secret=secret)
    sitas_tok = issue_session_token(sitas_p, secret=secret)
    orch = SalesAdvisorOrchestrator(
        db=db,
        llm_bridge=SalesLLMBridge(provider_override="mock"),
        allow_network_fx=False,
        output_root=tmp_path / "exports",
    )

    monkeypatch.setattr(api_main, "get_user_auth_store", lambda: auth)
    monkeypatch.setattr(sales_routes, "_get_orchestrator", lambda: orch)
    monkeypatch.setattr(sales_routes, "DualDatabaseAdapter", lambda: db)
    return {
        "db": db,
        "auth": auth,
        "orch": orch,
        "adm_p": adm_p,
        "sitas_p": sitas_p,
        "adm_hdr": {"Authorization": f"Bearer {adm_tok}"},
        "sitas_hdr": {"Authorization": f"Bearer {sitas_tok}"},
        "client": TestClient(api_main.app),
    }


def test_sitas_training_consulting_only_has_zero_cert_rows_and_fees(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _make_env(tmp_path, monkeypatch)
    db, orch = env["db"], env["orch"]
    try:
        base_cat = orch.get_pricing_catalog(env["adm_p"])["catalog"]
        created = create_pricing_org_profile(
            db,
            env["adm_p"],
            org_code="SITAS",
            org_name="Công ty Cổ phần Tập đoàn SITAS",
            org_type="TRAINING_CONSULTING",
            base_catalog=base_cat,
        )
        assert created["enabled_activities"] == ["CONSULTING", "TRAINING"]
        cert_cnt = db.fetchone(
            """
            SELECT COUNT(*) FROM service_pricing_catalog spc
            JOIN provider_organizations po ON po.org_id = spc.org_id
            WHERE UPPER(po.org_code) = 'SITAS' AND spc.activity_group = 'CERTIFICATION'
            """
        )
        assert cert_cnt is not None and int(cert_cnt[0]) == 0

        # Create Sales session as SITAS expert (auto-defaults provider_org_code to SITAS)
        res = orch.create_and_analyze_session(
            env["sitas_p"],
            CustomerIntakeInput(
                company_name="Công ty TNHH Cơ khí Minh Tâm",
                tax_code="0109998887",
                business_scope="Gia công cơ khí chính xác",
                official_employees=25,
                department_count=4,
                requested_standards=["ISO 9001:2015"],
                include_iaf_mark=True,
                provider_org_code="SITAS",
            ),
            auto_build_demo=True,
        )
        q = res.quotation
        assert q is not None
        assert q.provider_org_code == "SITAS"
        assert "CERTIFICATION" not in q.enabled_activities
        assert q.option_1_totals.certification_vnd == 0
        assert q.option_1_totals.iaf_mark_vnd == 0
        assert q.option_1_totals.annual_surveillance_vnd == 0
        assert not any(it.service_key in ("initial_certification_fee", "iaf_mark") for it in q.option_1_items)
        assert not any(m["code"] in ("M8", "M9", "M10") for m in res.roadmap.milestones)

        q_md = render_quotation_markdown(res.customer_profile, res.analysis, res.product_codes, res.roadmap, q)
        assert "SITAS" in q_md
        assert "PHƯƠNG ÁN 1: TRIỂN KHAI CHUYÊN SÂU" not in q_md
        assert "không bao gồm lệ phí đánh giá chứng nhận" in q_md.lower()

        exported, _, qc = export_sales_bundle(
            tmp_path / "sitas_bundle",
            profile=res.customer_profile,
            analysis=res.analysis,
            codes=res.product_codes,
            roadmap=res.roadmap,
            quotation=q,
            deck=res.deck,
            formats=["quotation_md", "quotation_html", "methodology_html"],
        )
        assert "SITAS" in Path(exported["quotation_html"]).read_text(encoding="utf-8")
        assert qc.passed_count >= 1
    finally:
        reset_user_auth_store()


def test_cert_only_org_and_multi_org_compare_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _make_env(tmp_path, monkeypatch)
    db, orch = env["db"], env["orch"]
    try:
        base_cat = orch.get_pricing_catalog(env["adm_p"])["catalog"]
        create_pricing_org_profile(
            db, env["adm_p"], org_code="SITAS", org_name="SITAS Group",
            org_type="TRAINING_CONSULTING", base_catalog=base_cat,
        )
        cert_only = create_pricing_org_profile(
            db, env["adm_p"], org_code="PURECERT", org_name="Tổ chức Chứng nhận PureCert",
            org_type="CERT_ONLY", base_catalog=base_cat,
        )
        assert cert_only["enabled_activities"] == ["CERTIFICATION"]
        tc_cnt = db.fetchone(
            """
            SELECT COUNT(*) FROM service_pricing_catalog spc
            JOIN provider_organizations po ON po.org_id = spc.org_id
            WHERE UPPER(po.org_code) = 'PURECERT' AND spc.activity_group IN ('TRAINING', 'CONSULTING')
            """
        )
        assert tc_cnt is not None and int(tc_cnt[0]) == 0

        res = orch.create_and_analyze_session(
            env["adm_p"],
            CustomerIntakeInput(
                company_name="Công ty CP Thép Đại Việt",
                tax_code="0301234567",
                business_scope="Sản xuất thép xây dựng",
                official_employees=60,
                department_count=6,
                requested_standards=["ISO 9001:2015"],
                provider_org_code="PURECERT",
            ),
            auto_build_demo=True,
        )
        q = res.quotation
        assert q is not None
        assert q.enabled_activities == ["CERTIFICATION"]
        assert q.option_1_totals.total_mandays == 0.0
        assert q.option_1_totals.certification_vnd > 0
        assert len(q.option_2_items) == 0
        assert all(m["code"].startswith("C") for m in res.roadmap.milestones)

        # Multi-org comparison warns clearly when SITAS is queried for CERTIFICATION
        pr_svc = MultiOrgPricingService(db)
        cmp_res = pr_svc.compare_multi_org_quotes(
            env["adm_p"],
            MultiOrgComparisonRequest(
                org_codes=["SITAS", "PURECERT"],
                lines=[MultiOrgCompareLineRequest(activity_type="CERTIFICATION", service_code="ISO 9001:2015", employee_count=50)],
            ),
        )
        sitas_opt = next(o for o in cmp_res.options if o.org_code == "SITAS")
        assert sitas_opt.has_capability_gap is True
        assert any("CERTIFICATION" in m for m in sitas_opt.missing_services)
        assert any("không cung cấp dịch vụ" in w for w in sitas_opt.capability_warnings)
    finally:
        reset_user_auth_store()


def test_dynamic_3_packages_and_joint_venture_bi(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _make_env(tmp_path, monkeypatch)
    db, orch = env["db"], env["orch"]
    try:
        base_cat = orch.get_pricing_catalog(env["adm_p"])["catalog"]
        create_pricing_org_profile(
            db, env["adm_p"], org_code="SITAS", org_name="SITAS Group",
            org_type="TRAINING_CONSULTING", base_catalog=base_cat,
        )
        # Mixed org with 3 custom flexible packages
        save_org_pricing_catalog(
            db, env["adm_p"], org_code="TQC_MIX", org_name="TQC Mix",
            org_type="CERT_BODY", catalog=base_cat,
            enabled_activities=["CONSULTING", "TRAINING", "CERTIFICATION"],
            packages=[
                {"package_code": "TQC_FULL", "label_vi": "Gói TQC Toàn diện", "included_activities": ["CONSULTING", "TRAINING", "CERTIFICATION"], "pricing_mode": "MANDAYS_TRAINING", "steps_count": 8},
                {"package_code": "TQC_LEAN", "label_vi": "Gói TQC Tinh gọn", "included_activities": ["CONSULTING", "CERTIFICATION"], "pricing_mode": "STANDARDIZATION_FLAT", "steps_count": 5},
                {"package_code": "TQC_CERT", "label_vi": "Gói TQC Chỉ Chứng nhận", "included_activities": ["CERTIFICATION"], "pricing_mode": "CERTIFICATION_ONLY", "steps_count": 6},
            ],
        )
        res_mix = orch.create_and_analyze_session(
            env["adm_p"],
            CustomerIntakeInput(
                company_name="Công ty Nhựa Thành Đạt",
                tax_code="0305556667",
                business_scope="Sản xuất bao bì nhựa công nghiệp",
                official_employees=35,
                department_count=4,
                requested_standards=["ISO 9001:2015"],
                provider_org_code="TQC_MIX",
            ),
            auto_build_demo=True,
        )
        assert len(res_mix.quotation.dynamic_options) == 3
        assert res_mix.quotation.option_1_totals.option_name == "Gói TQC Toàn diện"
        assert res_mix.quotation.option_2_totals.option_name == "Gói TQC Tinh gọn"

        # Joint-Venture: SITAS (Consulting/Training) + PURECERT (Certification)
        create_pricing_org_profile(
            db, env["adm_p"], org_code="PURECERT", org_name="PureCert VN",
            org_type="CERT_ONLY", base_catalog=base_cat,
        )
        res_jv = orch.create_and_analyze_session(
            env["adm_p"],
            CustomerIntakeInput(
                company_name="Công ty Thực phẩm An Phú",
                tax_code="0308889991",
                business_scope="Chế biến gia vị và đồ hộp",
                official_employees=40,
                department_count=5,
                requested_standards=["ISO 9001:2015"],
                provider_org_code="SITAS",
                is_joint_venture=True,
                partner_org_code="PURECERT",
            ),
            auto_build_demo=True,
        )
        q_jv = res_jv.quotation
        assert q_jv.is_joint_venture is True
        assert q_jv.partner_org_code == "PURECERT"
        split = q_jv.joint_venture_split
        assert split["primary"]["org_code"] == "SITAS"
        assert split["partner"]["org_code"] == "PURECERT"
        assert split["primary"]["grand_total_vnd"] > 0
        assert split["partner"]["grand_total_vnd"] > 0
        assert res_jv.qa_critic is not None and res_jv.qa_critic.passed is True

        # Sync to CRM & verify BI analytics `by_organization` reflects both SITAS & PURECERT
        sync_sales_session_to_crm(db, res_jv.model_dump(), provision_local_folders=False)
        ov = CrmAnalyticsService(db).get_executive_overview(env["adm_p"])
        by_org = {r["org_code"]: r for r in ov["by_organization"]}
        assert "SITAS" in by_org and by_org["SITAS"]["joint_venture_count"] >= 1
        assert "PURECERT" in by_org and by_org["PURECERT"]["joint_venture_count"] >= 1
    finally:
        reset_user_auth_store()


def test_chat_org_context_states_no_cert_and_keeps_22_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env = _make_env(tmp_path, monkeypatch)
    db = env["db"]
    create_pricing_org_profile(
        db, env["adm_p"], org_code="SITAS", org_name="Công ty Cổ phần Tập đoàn SITAS",
        org_type="TRAINING_CONSULTING",
    )
    block = _build_assigned_org_context_block(db, env["sitas_p"])
    assert "SITAS" in block
    assert "KHÔNG thực hiện đánh giá Chứng nhận" in block

    mem = PersistentWebMemoryStore(adapter=db)
    from types import SimpleNamespace
    from src.core.settings import load_yaml_config
    kb_cfg = load_yaml_config("knowledge_buckets.yaml")
    rag = SimpleNamespace(db=db, kb_cfg=kb_cfg, list_buckets=lambda: kb_cfg.get("buckets", {}))
    decls, _ = _build_chat_tools(
        rag_engine=rag, mem=mem, client_key="test", rag_dicts_acc=[], routed_buckets_acc=[],
        user_role="admin", owner_id=env["adm_p"].canonical_owner_id, principal=env["adm_p"],
    )
    assert len(decls) == 22
    forbidden = {"owner_id", "user_role", "is_admin", "owner_ids", "permissions", "organization_code", "organization_name"}
    for d in decls:
        props = set(((d.get("parameters") or {}).get("properties") or {}).keys())
        assert not (props & forbidden)
