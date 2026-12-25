"""Kiểm thử Đợt 2: Skill SK-25 (Intent Dispatcher & 3-Zone Task Router), tích hợp Sales/Chat, RBAC & SK-17/SK-20 parity."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from src.agents.code_advisor_agent import check_config_doc_parity
from src.agents.coherence_reviewer_agent import run_system_coherence_review
from src.agents.intent_dispatcher_agent import (
    build_dispatch_guidance_block,
    run_intent_dispatcher,
)
from src.core.settings import PROJECT_ROOT
from src.core.skill_loader import SkillRegistry
from src.core.user_auth import AuthPrincipal, UserPermissions
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.schemas import CopilotRefinementDecision, CustomerIntakeInput


def _make_principal(
    *,
    username: str = "admin",
    role: str = "admin",
    can_sales: bool = True,
    can_delivery: bool = True,
    max_discount: float = 50.0,
) -> AuthPrincipal:
    return AuthPrincipal(
        user_id=f"usr:{username}",
        username=username,
        display_name=username.title(),
        role=role,
        telegram_user_id=None,
        owner_keys=frozenset({f"usr:{username}"}),
        primary_owner_id=f"usr:{username}",
        permissions=UserPermissions(
            can_use_chat=True,
            can_use_delivery=can_delivery,
            can_use_sales=can_sales,
            can_export_sales_files=can_sales,
            can_handoff_to_delivery=can_delivery,
            can_view_pricing_catalog=can_sales,
            max_discount_pct=max_discount,
        ),
    )


def test_sk25_skill_registry_loads_25_skills() -> None:
    reg = SkillRegistry()
    all_skills = reg.list_all()
    assert len(all_skills) == 25
    sk25 = reg.get("SK-25")
    assert sk25 is not None
    assert sk25.version == "1.0.0"
    assert sk25.owner_agent == "intent_dispatcher_agent"
    assert "enforce_client_facing_hygiene" in sk25.allowed_tools


def test_sk25_sales_compound_dispatch_three_zones() -> None:
    admin = _make_principal()
    plan = run_intent_dispatcher(
        "Chỉnh phí Layout xuống 3.5 triệu, bổ sung nguyên tắc phân luồng một chiều vào Phương pháp luận và viết lại cho khách đọc",
        channel="sales",
        principal=admin,
        session_context={"include_layout": True},
    )
    assert plan.primary_intent == "sales_compound_pricing_and_methodology"
    zones = {st.zone for st in plan.subtasks}
    assert zones == {"fixed_deterministic", "ai_expert_synthesis", "client_hygiene_qa"}
    assert "kb_productivity_tools" in plan.requires_rag_buckets
    assert plan.requires_client_sanitizer is True
    targets = [st.target_agent for st in plan.subtasks]
    assert "sales_pricing_agent" in targets
    assert "sales_methodology_rag_agent" in targets
    assert targets[-1] == "sales_qa_critic_agent"


def test_sk25_chat_compound_and_guidance_block() -> None:
    admin = _make_principal()
    plan = run_intent_dispatcher(
        "Tra cứu hiệu lực luật bảo vệ môi trường, tính OEE và vẽ biểu đồ rồi xuất file Word gửi khách",
        channel="chat",
        principal=admin,
    )
    assert "query_legal_vertical_and_matrix" in plan.recommended_tools
    assert "run_python_analysis" in plan.recommended_tools
    assert "render_chart_artifact" in plan.recommended_tools
    assert "export_chat_docx" in plan.recommended_tools
    assert plan.requires_client_sanitizer is True
    blk = build_dispatch_guidance_block(plan)
    assert "Vùng cố định" in blk
    assert "KHÔNG in lại cho người dùng" in blk


def test_sk25_rbac_filters_admin_and_sales_tools_for_member() -> None:
    member = _make_principal(username="mem1", role="member", can_sales=False, can_delivery=False, max_discount=0.0)
    plan = run_intent_dispatcher(
        "Chạy kiểm duyệt SK-18, tính báo giá ISO và sửa tool Python Vault",
        channel="chat",
        principal=member,
    )
    assert "review_learning_governance" not in plan.recommended_tools
    assert "calculate_iso_quotation" not in plan.recommended_tools
    assert "kb_sales_playbook" not in plan.requires_rag_buckets
    assert "review_learning_governance" in plan.rbac_filtered_out
    assert "calculate_iso_quotation" in plan.rbac_filtered_out


def test_sk25_integrated_into_sales_refine_session_chat(tmp_path: Path) -> None:
    db = DualDatabaseAdapter(sqlite_path=tmp_path / "sk25_sales.db")
    orch = SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "out")
    admin = _make_principal()
    sess = orch.create_and_analyze_session(
        admin,
        CustomerIntakeInput(
            company_name="Công ty TNHH Sao Việt",
            business_scope="Sản xuất bao bì thực phẩm",
            total_employees=22,
            department_count=4,
            include_layout_consulting=True,
            layout_facility_count=1,
            requested_standards=["ISO 22000:2018"],
        ),
        auto_build_demo=True,
    )
    dec = CopilotRefinementDecision(reply="Đã cập nhật.")
    with patch("src.sales.orchestrator.parse_copilot_decision", return_value=(dec, "openai", "gpt-4o-mini", "")):
        r = orch.refine_session_chat(
            admin,
            sess.session_id,
            "Giảm chiết khấu 5% và bổ sung chi tiết Layout kho bao bì vào phương pháp luận",
        )
    assert r["ok"] is True
    dp = r.get("dispatch_plan")
    assert isinstance(dp, dict)
    assert dp["primary_intent"] == "sales_compound_pricing_and_methodology"
    assert len(dp["subtasks"]) >= 3


def test_sk17_and_sk20_parity_with_sk25(tmp_path: Path) -> None:
    db = DualDatabaseAdapter(sqlite_path=tmp_path / "sk25_coh.db")
    coh = run_system_coherence_review(db=db, run_rag_eval=False, record_trace=False)
    assert coh.skills_summary["total_skills"] == 25
    assert coh.skills_summary["ghost_tools"] == []
    assert coh.sub_scores["skills_parity"] == 25

    findings, metrics = check_config_doc_parity(PROJECT_ROOT, db=db)
    assert metrics["skills_count"] == 25
    assert metrics["agent_modules_count"] == 19
    doc_drifts = [
        f.title for f in findings
        if f.file_path in ("README.md", "AGENTS.md", "docs/AGENT_TOOLS_AND_OPERATIONS_GUIDE.md")
    ]
    assert doc_drifts == [], f"Phát hiện lỗi parity tài liệu: {doc_drifts}"
