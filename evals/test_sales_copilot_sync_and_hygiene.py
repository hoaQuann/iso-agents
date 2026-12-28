"""Kiểm thử Đợt 1: Cầu nối ChatGPT -> Gemini thuần httpx, Copilot đồng bộ Giá/PPL/Layout & Vệ sinh tài liệu gửi khách."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

from pydantic import BaseModel

from src.core.settings import PlatformSettings
from src.core.user_auth import AuthPrincipal, UserPermissions
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.agents.proposal_agents import (
    apply_copilot_decision,
    run_deck_agent,
    run_quotation_agent,
    run_roadmap_agent,
)
from src.sales.agents.qa_critic import run_sales_qa_critic
from src.sales.exchange_rate import ExchangeRateInfo
from src.sales.exporters.doc_exporters import render_document_html, render_methodology_markdown
from src.sales.exporters.tcvn6909 import (
    find_internal_leaks,
    run_pdca_qc_gate,
    sanitize_client_facing_text,
)
from src.sales.llm_bridge import SalesLLMBridge
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.schemas import (
    CopilotRefinementDecision,
    CustomMethodologySection,
    CustomerIntakeInput,
    DeploymentOption,
    UnitPriceOverrideEntry,
)


def _admin_principal() -> AuthPrincipal:
    return AuthPrincipal(
        user_id="usr:admin",
        username="admin",
        display_name="Admin",
        role="admin",
        telegram_user_id=None,
        owner_keys=frozenset({"usr:admin", "admin"}),
        primary_owner_id="usr:admin",
        permissions=UserPermissions(
            can_use_chat=True,
            can_use_delivery=True,
            can_use_sales=True,
            can_export_sales_files=True,
            can_handoff_to_delivery=True,
            can_view_pricing_catalog=True,
            max_discount_pct=50.0,
        ),
    )


def _member_principal(max_discount: float = 10.0) -> AuthPrincipal:
    return AuthPrincipal(
        user_id="usr:sales1",
        username="sales1",
        display_name="Sales 1",
        role="member",
        telegram_user_id=None,
        owner_keys=frozenset({"usr:sales1"}),
        primary_owner_id="usr:sales1",
        permissions=UserPermissions(
            can_use_chat=True,
            can_use_delivery=False,
            can_use_sales=True,
            can_export_sales_files=True,
            can_handoff_to_delivery=False,
            can_view_pricing_catalog=True,
            max_discount_pct=max_discount,
        ),
    )


def _make_fake_settings(*, openai_key: str = "sk-test-1234567890", gemini_key: str = "AIzaTestKey1234567890") -> PlatformSettings:
    return PlatformSettings(
        ISO_AGENT_DRY_RUN=False,
        SALES_LLM_PROVIDER="auto",
        OPENAI_API_KEY=openai_key,
        OPENAI_MODEL="gpt-4o-mini",
        GEMINI_API_KEY=gemini_key,
    )


def test_copilot_schema_has_no_open_dict_and_coerces_legacy() -> None:
    schema = CopilotRefinementDecision.model_json_schema()
    props = schema.get("properties") or {}
    for pname in ("manday_overrides", "unit_price_overrides"):
        assert props[pname]["type"] == "array", f"{pname} phải là list để tương thích Gemini/OpenAI"
    assert "custom_mandays_overrides" not in props

    legacy = CopilotRefinementDecision.model_validate(
        {
            "reply": "OK",
            "custom_mandays_overrides": {"awareness_training": 2.0},
            "custom_unit_price_overrides": {"layout_consulting": 3_500_000},
        }
    )
    assert len(legacy.manday_overrides) == 1 and legacy.manday_overrides[0].service_key == "awareness_training"
    assert len(legacy.unit_price_overrides) == 1 and legacy.unit_price_overrides[0].unit_price_vnd == 3_500_000


def test_sales_llm_bridge_openai_httpx_and_fallback_to_gemini() -> None:
    settings = _make_fake_settings()
    bridge = SalesLLMBridge(settings=settings)
    assert bridge.provider == "openai"
    assert bridge.is_live_llm is True
    assert bridge.summary()["fallback_chain"] == "openai -> gemini -> ollama"

    # 1. Thành công qua OpenAI REST (httpx, không cần gói `openai`)
    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.json.return_value = {
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {"reply": "Đã giảm phí Layout xuống 3,5 triệu", "unit_price_overrides": [{"service_key": "layout_consulting", "unit_price_vnd": 3500000}]},
                        ensure_ascii=False,
                    )
                }
            }
        ]
    }
    with patch("httpx.Client.post", return_value=fake_resp) as mock_post:
        dec = bridge.generate_structured("Giảm phí layout 3.5tr", CopilotRefinementDecision)
    assert mock_post.called
    assert dec is not None
    assert bridge.last_provider_used == "openai"
    assert bridge.last_model_fallback_used is False
    assert dec.unit_price_overrides[0].unit_price_vnd == 3_500_000

    # 2. OpenAI lỗi 429 -> tự fallback sang Gemini
    err_resp = MagicMock()
    err_resp.status_code = 429
    err_resp.text = "Rate limit exceeded"
    fake_gemini = MagicMock()
    fake_gemini.provider = "gemini"
    fake_gemini.last_provider_used = "gemini"
    fake_gemini.last_model_used = "gemini-2.5-flash"
    fake_gemini.generate_structured.return_value = CopilotRefinementDecision(reply="Gemini fallback OK")

    with patch("httpx.Client.post", return_value=err_resp), patch.object(
        bridge, "_get_router", return_value=fake_gemini
    ):
        dec_fb = bridge.generate_structured("Viết lại tóm tắt", CopilotRefinementDecision)
    assert dec_fb is not None and dec_fb.reply == "Gemini fallback OK"
    assert bridge.last_provider_used == "gemini"
    assert bridge.last_model_fallback_used is True


def test_copilot_unit_price_target_budget_layout_persistence_and_hygiene(tmp_path: Path) -> None:
    db = DualDatabaseAdapter(sqlite_path=tmp_path / "sales_test.db")
    orch = SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "out")
    admin = _admin_principal()
    member = _member_principal(max_discount=5.0)

    intake = CustomerIntakeInput(
        company_name="Công ty TNHH Thực phẩm Minh An",
        tax_code="0312345678",
        business_scope="Sản xuất và chế biến thực phẩm đóng gói",
        total_employees=18,
        department_count=4,
        requested_standards=["ISO 22000:2018"],
        include_layout_consulting=True,
        layout_facility_count=2,
        tccs_product_count=3,
        selected_option=DeploymentOption.COMPARE_BOTH,
    )
    sess = orch.create_and_analyze_session(admin, intake, auto_build_demo=True)
    sid = sess.session_id

    # Lộ trình tự động chèn M2B (Layout) & M4C (TCCS)
    codes = {m["code"] for m in sess.roadmap.milestones}
    assert "M2B" in codes, f"Thiếu mốc Layout M2B: {codes}"
    assert "M4C" in codes, f"Thiếu mốc TCCS M4C: {codes}"

    # Lượt 1: Chỉnh đơn giá Layout & viết lại tóm tắt + thêm mục chuyên sâu
    dec1 = CopilotRefinementDecision(
        reply="Đã cập nhật đơn giá Layout và bổ sung mục chuyên sâu.",
        unit_price_overrides=[UnitPriceOverrideEntry(service_key="layout_consulting", unit_price_vnd=3_500_000)],
        rewrite_executive_summary="Phương pháp luận thiết kế riêng giúp Minh An chuẩn hóa dây chuyền chế biến sạch và đạt ISO 22000:2018 đúng tiến độ.",
        upsert_methodology_sections=[
            CustomMethodologySection(
                section_id="layout_flow_minh_an",
                title="Nguyên tắc Phân luồng Một chiều Cho Xưởng Chế biến Minh An",
                content_md="Áp dụng tách biệt khu nguyên liệu tươi, khu sơ chế, khu gia nhiệt và kho thành phẩm lạnh nhằm triệt tiêu nhiễm chéo. Tham chiếu tri thức RAG (kb_productivity_tools) SK-04.",
                placement="methodology",
            )
        ],
    )
    with patch("src.sales.orchestrator.parse_copilot_decision", return_value=(dec1, "openai", "gpt-4o-mini", "")):
        r1 = orch.refine_session_chat(admin, sid, "Giảm phí layout 3.5 triệu và bổ sung nguyên tắc một chiều")
    assert r1["ok"] is True
    assert r1["llm_provider_used"] == "openai"
    layout_item = next(
        it for it in r1["session"]["quotation"]["option_1_items"] if it["service_key"] == "layout_consulting"
    )
    assert layout_item["line_total"] == 7_000_000  # 2 cơ sở × 3.5M

    # Lượt 2: Đổi tiền tệ BOTH -> tóm tắt & mục bổ sung từ Lượt 1 VẪN PHẢI ĐƯỢC GIỮ BỀN VỮNG & SẠCH DẤU VẾT
    dec2 = CopilotRefinementDecision(reply="Đã chuyển sang song ngữ VND + USD.", new_display_currency="BOTH")
    with patch("src.sales.orchestrator.parse_copilot_decision", return_value=(dec2, "openai", "gpt-4o-mini", "")):
        r2 = orch.refine_session_chat(admin, sid, "Đổi sang song ngữ VND và USD")

    s2 = orch.repo.get_session(admin, sid)
    from src.sales.schemas import SalesSessionResult

    res2 = SalesSessionResult.model_validate(s2["payload"])
    assert "Minh An chuẩn hóa dây chuyền chế biến sạch" in res2.roadmap.executive_summary
    assert any("Phân luồng Một chiều" in sec.title for sec in res2.roadmap.custom_sections)

    md = render_methodology_markdown(res2.customer_profile, res2.analysis, res2.product_codes, res2.roadmap)
    html = render_document_html(md, title="Phương pháp luận Minh An", doc_code="PPL-TEST")
    assert "Nguyên tắc Phân luồng Một chiều" in md
    assert "Nguyên tắc Phân luồng Một chiều" in html

    # Không rò rỉ bất kỳ dấu vết RAG/kb_/SK-/mã nhóm nội bộ nào ra tài liệu khách
    leaks = find_internal_leaks(md)
    assert leaks == [], f"Phát hiện rò rỉ nội bộ trong Markdown gửi khách: {leaks}"
    assert "thuc_pham" not in md
    assert find_internal_leaks(html) == []

    # PDCA QC vẫn đạt 8/8
    qc = run_pdca_qc_gate(md, html_text=html)
    assert qc.all_passed, f"QC không đạt 8/8: {[(c.id, c.criterion, c.passed, c.details) for c in qc.checks if not c.passed]}"

    # Test RBAC target_total_vnd cho member (trần 5% -> tự chuyển PENDING_DISCOUNT_APPROVAL)
    sess_m = orch.create_and_analyze_session(
        member,
        CustomerIntakeInput(
            company_name="Công ty TNHH Alpha",
            business_scope="Cơ khí chính xác",
            total_employees=15,
            department_count=3,
            requested_standards=["ISO 9001:2015"],
        ),
        auto_build_demo=True,
    )
    dec_tgt = CopilotRefinementDecision(reply="Đã tính lại mức giảm hướng tới tổng 35 triệu.", target_total_vnd=35_000_000)
    with patch("src.sales.orchestrator.parse_copilot_decision", return_value=(dec_tgt, "openai", "gpt-4o-mini", "")):
        rm = orch.refine_session_chat(member, sess_m.session_id, "Chốt tổng 35 triệu")
    assert rm["lifecycle_status"] == "PENDING_DISCOUNT_APPROVAL"


def test_sanitizer_strips_all_internal_markers() -> None:
    dirty = (
        "Bối cảnh pháp lý chuyên ngành (thuc_pham): Tuân thủ Luật ATTP.\n"
        "- Tham chiếu tri thức RAG ([02_TIEU_CHUAN/file.pdf]): nội dung nội bộ...\n"
        "Áp dụng quy chuẩn từ kb_iso_standards và sales_hs_catalog_fts theo SK-22 (FTS5) *(Nhóm `thuc_pham`)*."
    )
    clean = sanitize_client_facing_text(dirty)
    assert find_internal_leaks(clean) == []
    assert "Bối cảnh pháp lý chuyên ngành: Tuân thủ Luật ATTP." in clean
    assert "Tham chiếu tri thức RAG" not in clean
    assert "kb_iso_standards" not in clean
    assert "SK-22" not in clean
