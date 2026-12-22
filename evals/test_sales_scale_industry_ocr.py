"""Ported M6 tests: Sales Scale, 8 Industry Groups, Raw Message Parsing, Missing Checklist & Vision OCR Routing."""

from __future__ import annotations

import json
import sys
import types
from pathlib import Path
from typing import Any

import pytest

from src.core.llm_router import GeminiRouter
from src.core.settings import PROJECT_ROOT, PlatformSettings, get_settings
from src.core.user_auth import ADMIN_PRINCIPAL, reset_user_auth_store
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import init_rag_schema
from src.sales.agents.intake_and_classifier import (
    _run_optional_ocr,
    analyze_business_license_document,
)
from src.sales.llm_bridge import SalesLLMBridge
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.schemas import (
    CustomerIntakeInput,
    DeploymentOption,
    OCRBusinessLicenseResult,
    ScaleTier,
)


@pytest.fixture(autouse=True)
def _isolated_sales_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SQLITE_DB_PATH", str(tmp_path / "test_sales_scale.db"))
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("POSTGRES_URL", "")
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    get_settings.cache_clear()
    reset_user_auth_store()
    yield
    get_settings.cache_clear()
    reset_user_auth_store()


def _make_orch(tmp_path: Path) -> SalesAdvisorOrchestrator:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "test_sales_scale.db")
    init_rag_schema(db)
    return SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "out")


def test_small_tea_business_raw_message_and_food_testing_rule(tmp_path: Path) -> None:
    orch = _make_orch(tmp_path)
    raw = """Tên Công ty / Mã số thuế: HTX Chè Xanh Tân Cương - 4601589234
Địa chỉ trụ sở: Xã Tân Cương, TP. Thái Nguyên
Địa chỉ xưởng sản xuất: trùng
Lĩnh vực hoạt động: Kinh doanh, sản xuất và đóng gói Chè xanh, và chè sen
Số lượng nhân viên: 15 nhân sự chính thức và 10 nhân lực thuê
Số lượng phòng ban: 3 (văn phòng, kinh doanh, xưởng đóng gói)"""

    rec = orch.create_and_analyze_session(ADMIN_PRINCIPAL, CustomerIntakeInput(raw_sales_message=raw))
    assert rec.customer_profile.factory_same_as_hq is True
    assert rec.customer_profile.factory_address == rec.customer_profile.headquarters_address
    assert rec.customer_profile.total_employees == 25
    assert rec.customer_profile.department_count == 3
    assert rec.customer_profile.tax_code == "4601589234"
    assert rec.analysis.scale.scale_tier == ScaleTier.SMALL
    assert rec.analysis.scale.scale_basis == "EMPLOYEES_AND_DEPTS"
    assert rec.analysis.scale.recommended_option == DeploymentOption.OPTION_2_BASIC
    assert rec.analysis.requires_product_testing is True
    assert "ISO/IEC 17025" in rec.analysis.testing_alert_vi
    assert any("HACCP" in s or "22000" in s for s in rec.analysis.recommended_standards)

    # Also verify canonical sample file `examples/mau_tin_nhan_sales.txt` parses cleanly
    sample_file = PROJECT_ROOT / "examples" / "mau_tin_nhan_sales.txt"
    assert sample_file.is_file()
    raw_file = sample_file.read_text(encoding="utf-8")
    rec_file = orch.create_and_analyze_session(ADMIN_PRINCIPAL, CustomerIntakeInput(raw_sales_message=raw_file))
    assert rec_file.customer_profile.tax_code == "4601589234"
    assert rec_file.customer_profile.total_employees == 32
    assert rec_file.customer_profile.factory_same_as_hq is True
    assert rec_file.analysis.scale.scale_tier == ScaleTier.SMALL
    assert rec_file.analysis.requires_product_testing is True


@pytest.mark.parametrize(
    ("official", "contract", "est", "depts", "details", "expected_tier", "expected_opt"),
    [
        (30, 20, None, 4, "Văn phòng, Kinh doanh, Sản xuất, Kho", ScaleTier.SMALL, DeploymentOption.OPTION_2_BASIC),
        (62, 18, None, 6, "Nhân sự riêng, hành chính riêng, tách sales và CSKH, marketing nhỏ, xưởng sản xuất", ScaleTier.SMALL_TO_MEDIUM, DeploymentOption.OPTION_1_INTENSIVE),
        (None, None, 100, 6, "Vận hành trung bình", ScaleTier.SMALL_TO_MEDIUM, DeploymentOption.OPTION_1_INTENSIVE),
        (None, None, 101, 8, "Có đội ngũ QA/QC, IT, Kế toán", ScaleTier.MEDIUM_TO_LARGE, DeploymentOption.OPTION_1_INTENSIVE),
        (None, None, 200, 10, "Nhiều phân xưởng", ScaleTier.MEDIUM_TO_LARGE, DeploymentOption.OPTION_1_INTENSIVE),
        (None, None, 201, 14, "Tập đoàn đa chi nhánh", ScaleTier.LARGE, DeploymentOption.OPTION_1_INTENSIVE),
    ],
)
def test_employees_and_depts_scale_thresholds(
    tmp_path: Path,
    official: int | None,
    contract: int | None,
    est: int | None,
    depts: int,
    details: str,
    expected_tier: ScaleTier,
    expected_opt: DeploymentOption,
) -> None:
    orch = _make_orch(tmp_path)
    rec = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name="Công ty TNHH Bao Bì Hưng Thịnh",
            tax_code="0311223344",
            headquarters_address="Bình Dương",
            factory_address="KCN VSIP 1, Bình Dương",
            business_scope="Sản xuất bao bì nhựa công nghiệp",
            official_employees=official,
            contract_employees=contract,
            estimated_total_employees=est,
            department_count=depts,
            department_details=details,
        ),
    )
    assert rec.analysis.scale.scale_basis == "EMPLOYEES_AND_DEPTS"
    assert rec.analysis.scale.scale_tier == expected_tier
    assert rec.analysis.scale.recommended_option == expected_opt
    assert rec.analysis.requires_product_testing is False


def test_medium_to_large_scale_with_qa_it_audit_and_large_enterprise_hse(tmp_path: Path) -> None:
    orch = _make_orch(tmp_path)
    rec_ml = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name="Công ty Cổ phần Cơ Khí Chính Xác Việt Nam",
            tax_code="0109988776",
            headquarters_address="Hà Nội",
            factory_address="KCN Bắc Thăng Long, Hà Nội",
            business_scope="Gia công cơ khí chính xác, linh kiện ô tô và thiết bị điện tử",
            estimated_total_employees=185,
            department_count=10,
            department_details="Có đội ngũ QA/QC giám sát chất lượng sản xuất, đội ngũ IT mạng nội bộ, Marketing, Pháp chế nhỏ, Kế toán nhiều mảng và Kiểm toán",
        ),
    )
    assert rec_ml.analysis.scale.scale_tier == ScaleTier.MEDIUM_TO_LARGE
    assert rec_ml.analysis.scale.recommended_option == DeploymentOption.OPTION_1_INTENSIVE
    univ_ml = {s.code: s.priority.value for s in rec_ml.analysis.universal_standards}
    assert univ_ml["ISO/IEC 27001:2022"] == "CORE"

    rec_lg = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name="Tập đoàn Thực Phẩm & Nông Sản Đại Dương",
            tax_code="0309998888",
            headquarters_address="Quận 1, TP. HCM",
            factory_address="04 Nhà máy tại Long An, Đồng Nai, Cần Thơ, Lâm Đồng",
            business_scope="Chế biến thực phẩm đóng gói, cà phê, trà và nông sản xuất khẩu",
            estimated_total_employees=650,
            department_count=18,
            department_details="Khối tập đoàn gồm nhiều chi nhánh, đội ngũ IT lớn vận hành BigData và Data Warehouse, phát triển phần mềm riêng, kiểm toán riêng, QC riêng, HSE trong sản xuất riêng, pháp chế riêng",
        ),
    )
    assert rec_lg.analysis.scale.scale_tier == ScaleTier.LARGE
    assert rec_lg.analysis.scale.recommended_option == DeploymentOption.OPTION_1_INTENSIVE
    assert rec_lg.analysis.requires_product_testing is True
    univ_lg = {s.code: s.priority.value for s in rec_lg.analysis.universal_standards}
    assert univ_lg["ISO 45001:2018"] == "CORE"
    assert univ_lg["ISO/IEC 27001:2022"] == "CORE"
    assert univ_lg["ISO 14064-1:2018"] == "CORE"


def test_missing_fields_checklist_for_sales(tmp_path: Path) -> None:
    orch = _make_orch(tmp_path)
    rec = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(company_name="Công ty TNHH Chưa Đủ Thông Tin"),
    )
    assert "tax_code" in rec.customer_profile.missing_fields
    assert "employees" in rec.customer_profile.missing_fields
    assert "headquarters_address" in rec.customer_profile.missing_fields
    assert "business_scope" in rec.customer_profile.missing_fields
    assert len(rec.customer_profile.follow_up_questions_for_sales) >= 4

    # VietGAP without farming_area_ha must ask for Ha
    rec_vg = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name="HTX Nông sản Thiếu Diện Tích",
            tax_code="0312223334",
            headquarters_address="Lâm Đồng",
            business_scope="Trồng rau sạch VietGAP",
            official_employees=10,
            department_count=2,
            requested_standards=["VietGAP"],
        ),
    )
    assert "farming_area_ha" in rec_vg.customer_profile.missing_fields
    assert any("ha" in q.lower() for q in rec_vg.customer_profile.follow_up_questions_for_sales)


@pytest.mark.parametrize(
    ("expected_group", "scope", "expected_std_substr", "expected_testing"),
    [
        ("thuc_pham", "Sản xuất và đóng gói cà phê rang xay, bánh kẹo", "ISO 22000:2018", True),
        ("nong_nghiep", "Hợp tác xã trồng trọt sầu riêng và đăng ký OCOP", "VietGAP", True),
        ("cntt", "Phát triển phần mềm SaaS, thương mại điện tử và nền tảng số", "ISO/IEC 27001:2022", False),
        ("xnk", "Nhập khẩu và phân phối thiết bị điện gia dụng nhóm 2 cần hợp quy QCVN", "Hợp quy", False),
        ("yte", "Sản xuất và phân phối trang thiết bị y tế, vật tư y tế", "ISO 13485:2016", False),
        ("xd", "Thi công xây dựng dân dụng, cơ điện M&E và sản xuất vật liệu xây dựng QCVN 16", "ISO 45001:2018", False),
        ("hiep_hoi", "Hiệp hội Doanh nghiệp và Hội ngành hàng tìm chương trình hợp tác MOU hội viên", "MOU", False),
        ("co_ban", "Gia công cơ khí và sản xuất bao bì nhựa công nghiệp", "ISO 9001:2015", False),
    ],
)
def test_all_8_sales_industry_groups_routing(
    tmp_path: Path,
    expected_group: str,
    scope: str,
    expected_std_substr: str,
    expected_testing: bool,
) -> None:
    orch = _make_orch(tmp_path)
    rec = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name=f"Đơn vị thử nghiệm {expected_group}",
            tax_code="0310000001",
            headquarters_address="TP. HCM",
            factory_address="trùng",
            business_scope=scope,
            estimated_total_employees=75,
            department_count=6,
        ),
    )
    assert rec.analysis.primary_group_key == expected_group
    assert rec.analysis.requires_product_testing is expected_testing
    assert any(expected_std_substr in s for s in rec.analysis.recommended_standards)
    assert rec.analysis.legal_context != ""


@pytest.mark.parametrize(
    ("ha", "expected_tier", "std_name"),
    [
        (8.0, ScaleTier.SMALL, "VietGAP (TCVN 11892-1:2026)"),
        (10.0, ScaleTier.SMALL, "VietGAP (TCVN 11892-1:2026)"),
        (10.5, ScaleTier.SMALL_TO_MEDIUM, "Nông nghiệp Hữu cơ (TCVN 11401 / TCVN 11041)"),
        (20.0, ScaleTier.SMALL_TO_MEDIUM, "Nông nghiệp Hữu cơ (TCVN 11401 / TCVN 11041)"),
        (25.0, ScaleTier.MEDIUM_TO_LARGE, "GlobalG.A.P."),
        (50.0, ScaleTier.MEDIUM_TO_LARGE, "GlobalG.A.P."),
        (65.0, ScaleTier.LARGE, "VietGAP (TCVN 11892-1:2026)"),
    ],
)
def test_agriculture_farming_area_ha_scale_rules(
    tmp_path: Path,
    ha: float,
    expected_tier: ScaleTier,
    std_name: str,
) -> None:
    orch = _make_orch(tmp_path)
    rec = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name=f"Trang trại Nông sản {ha:g} Ha",
            tax_code="5809991112",
            headquarters_address="Lâm Đồng",
            factory_address="trùng",
            business_scope=f"Trồng trọt nông sản sạch {std_name}",
            official_employees=12,
            department_count=2,
            farming_area_ha=ha,
            requested_standards=[std_name],
        ),
    )
    assert rec.analysis.scale.scale_basis == "FARMING_AREA_HA"
    assert rec.analysis.scale.farming_area_ha == ha
    assert rec.analysis.scale.scale_tier == expected_tier
    assert rec.analysis.requires_product_testing is True


def test_vision_ocr_provider_routing_mock_gemini_and_openai(monkeypatch: pytest.MonkeyPatch) -> None:
    fake_img = b"\xff\xd8\xff\xe0\x00\x10JFIF"

    # 1. Mock/dry-run mode -> deterministic empty OCR without network calls
    mock_bridge = SalesLLMBridge(provider_override="mock")
    assert mock_bridge.provider == "mock"
    assert mock_bridge.is_dry_run is True
    res_mock = _run_optional_ocr(None, fake_img, "image/jpeg", bridge=mock_bridge)
    assert res_mock.company_name is None

    # 2. Gemini mode -> verifies GeminiRouter.generate_structured receives response_schema & attachments
    captured_gemini: list[dict[str, Any]] = []
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "false")
    monkeypatch.setenv("LLM_PROVIDER", "gemini")
    monkeypatch.setenv("SALES_LLM_PROVIDER", "gemini")
    monkeypatch.setenv("GEMINI_API_KEY", "AIzaFakeTestKeyForMocking1234567890")
    get_settings.cache_clear()
    live_gemini_settings = PlatformSettings()
    monkeypatch.setattr("src.core.llm_router.get_settings", lambda: live_gemini_settings)
    gemini_router = GeminiRouter(provider_override="gemini")
    gemini_router.settings = live_gemini_settings

    def _fake_gemini_generate_structured(
        prompt: str,
        response_schema: type[OCRBusinessLicenseResult],
        *,
        system_instruction: str = "",
        tier: str = "gemini_flash",
        attachments: list[tuple[bytes, str]] | None = None,
    ) -> OCRBusinessLicenseResult:
        captured_gemini.append(
            {
                "prompt": prompt,
                "response_schema": response_schema,
                "system_instruction": system_instruction,
                "tier": tier,
                "attachments": attachments,
            }
        )
        gemini_router.last_provider_used = "gemini"
        gemini_router.last_model_used = "gemini-2.5-flash"
        return OCRBusinessLicenseResult(
            company_name="Công ty TNHH Trà Sen Gemini",
            tax_code="0318887776",
            legal_entity_type="Công ty TNHH",
            headquarters_address="TP. Thủ Đức, TP. HCM",
            business_scope="Sản xuất và đóng gói trà sen",
            legal_representative="Nguyễn Văn A",
        )

    monkeypatch.setattr(gemini_router, "generate_structured", _fake_gemini_generate_structured)
    g_bridge = SalesLLMBridge(router=gemini_router, provider_override="gemini", settings=live_gemini_settings)
    assert g_bridge.provider == "gemini"
    assert g_bridge.is_dry_run is False

    res_gem = analyze_business_license_document(
        fake_img,
        "image/png",
        "dkkd_tra_sen.png",
        bridge=g_bridge,
    )
    assert len(captured_gemini) == 1
    assert captured_gemini[0]["response_schema"] is OCRBusinessLicenseResult
    assert captured_gemini[0]["attachments"] == [(fake_img, "image/png")]
    assert captured_gemini[0]["tier"] == "sales_multimodal_vision"
    assert res_gem.company_name == "Công ty TNHH Trà Sen Gemini"
    assert res_gem.tax_code == "0318887776"

    # 3. OpenAI mode -> mocks `openai.OpenAI` client & asserts multimodal Vision OCR payload + JSON parse
    openai_calls: list[dict[str, Any]] = []

    class _FakeResponses:
        def create(self, **kwargs: Any) -> Any:
            openai_calls.append(kwargs)
            payload = {
                "company_name": "HTX Nông Sản OpenAI Vision",
                "tax_code": "4609988771",
                "legal_entity_type": "Hợp tác xã (HTX)",
                "headquarters_address": "TP. Thái Nguyên",
                "business_scope": "Chế biến chè xanh đặc sản",
                "legal_representative": "Trần Thị B",
                "confidence_note": "OCR rõ nét",
            }
            return types.SimpleNamespace(output_text=json.dumps(payload, ensure_ascii=False))

    class _FakeOpenAI:
        def __init__(self, api_key: str) -> None:
            self.api_key = api_key
            self.responses = _FakeResponses()

    fake_openai_mod = types.ModuleType("openai")
    fake_openai_mod.OpenAI = _FakeOpenAI  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "openai", fake_openai_mod)

    monkeypatch.setenv("SALES_LLM_PROVIDER", "openai")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-openai-vision-mock-12345")
    monkeypatch.setenv("OPENAI_MODEL", "gpt-4o-mini")
    monkeypatch.setenv("OPENAI_VISION_MODEL", "gpt-4o-mini")
    get_settings.cache_clear()
    live_openai_settings = PlatformSettings()
    oai_bridge = SalesLLMBridge(provider_override="openai", settings=live_openai_settings)
    assert oai_bridge.provider == "openai"
    assert oai_bridge.is_dry_run is False

    res_oai = analyze_business_license_document(
        fake_img,
        "image/jpeg",
        "dkkd_htx.jpg",
        bridge=oai_bridge,
    )
    assert len(openai_calls) == 1
    sent_input = openai_calls[0]["input"]
    assert isinstance(sent_input, list) and sent_input[0]["role"] == "user"
    blocks = sent_input[0]["content"]
    assert any(b.get("type") == "input_image" and "data:image/jpeg;base64," in b.get("image_url", "") for b in blocks)
    assert res_oai.company_name == "HTX Nông Sản OpenAI Vision"
    assert res_oai.tax_code == "4609988771"
    assert oai_bridge.last_provider_used == "openai"


def test_golf_hs_vsic_iaf_verification_no_substring_collision_and_live_topology(tmp_path: Path) -> None:
    """Regression: Golf scopes must never leak Ch.70 glass (7002.32) or Aquaculture ('cá' in 'các' -> VSIC 0321 / ISO 22003), and must emit sales_pipeline topology events."""
    from src.core.live_graph_bus import live_graph_bus
    from src.sales.agents.intake_and_classifier import (
        run_product_code_agent,
        verify_and_reconcile_product_codes,
    )
    from src.sales.schemas import ProductCodeItem

    orch = _make_orch(tmp_path)
    mock_bridge = SalesLLMBridge(provider_override="mock")

    # 1. Golf equipment manufacturing/trading -> Chapter 95 (9506.31/32/39), VSIC 3230, IAF 23/29, 0 ISO 22003
    golf_goods = run_product_code_agent(
        orch.db,
        "Sản xuất, kinh doanh các dụng cụ và thiết bị chơi golf theo tiêu chuẩn quốc tế",
        bridge=mock_bridge,
    )
    assert any("9506.31" in c for c in golf_goods.primary_hs_codes)
    assert not any(c.startswith("7002") for c in golf_goods.primary_hs_codes)
    assert any("3230" in v for v in golf_goods.primary_vsic_codes)
    assert not any("0321" in v or "1020" in v for v in golf_goods.primary_vsic_codes)
    assert golf_goods.iso22003_categories == []

    # 2. Pure golf course / club service -> No physical HS code, VSIC 9311, IAF 39, 0 ISO 22003
    golf_service = run_product_code_agent(
        orch.db,
        "Kinh doanh dịch vụ vận hành sân golf và các câu lạc bộ thể thao",
        bridge=mock_bridge,
    )
    assert all("không áp dụng" in c.lower() for c in golf_service.primary_hs_codes)
    assert any("9311" in v for v in golf_service.primary_vsic_codes)
    assert any("IAF 39" in i for i in golf_service.primary_iaf_ea_codes)
    assert golf_service.iso22003_categories == []

    # 3. 4D Verifier auto-corrects hallucinated 7B LLM aquaculture/glass output on non-food golf scope
    hallucinated_items = [
        ProductCodeItem(
            product_or_service="Thủy sản nuôi trồng",
            product_name="Thủy sản nuôi trồng",
            hs_code="7002.32.10",
            vsic_code="0321 / 1020 — Nuôi trồng thủy sản",
            iaf_ea_code="IAF 01 / IAF 03",
            food_chain_category="Category A2 / Category C1",
            source="ollama",
        )
    ]
    fixed_items, fixed_hs, _, note = verify_and_reconcile_product_codes(
        "Sản xuất các gậy golf và bóng golf",
        hallucinated_items,
        [],
    )
    assert any("9506.31" in c for c in fixed_hs)
    assert all(it.food_chain_category == "" for it in fixed_items)
    assert "[ĐÃ XÁC MINH HS/VSIC/IAF]" in note

    # 4. Full Sales session emits real-time sales_pipeline Live Topology events
    rec = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name="Công ty Cổ phần Golf & Thể thao Long Thành Demo",
            tax_code="3609123456",
            headquarters_address="Đồng Nai",
            factory_address="trùng",
            business_scope="Vận hành sân golf và kinh doanh các dụng cụ gậy golf, bóng golf",
            official_employees=85,
            department_count=6,
        ),
    )
    assert rec.analysis.requires_product_testing is False
    assert rec.product_codes.iso22003_categories == []
    snap = live_graph_bus.get_snapshot(rec.session_id)
    emitted_nodes = {ev["node_id"] for ev in snap if ev.get("view") == "sales_pipeline"}
    for expected_node in (
        "sales_guardrails",
        "sales_intake_ocr",
        "sales_classifier",
        "sales_hs_scanner",
        "sales_code_verifier",
        "sales_roadmap",
        "sales_pricing_fx",
        "sales_deck",
        "sales_qa_critic",
        "sales_hitl_crm",
    ):
        assert expected_node in emitted_nodes
