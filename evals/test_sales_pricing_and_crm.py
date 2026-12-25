"""Ported M6 tests: 4x7 Pricing Matrix, PA1/PA2, IMS, IAF, OCOP, Layout, Multi-site, FX/VCB & Copilot/CRM Lifecycle."""

from __future__ import annotations

import copy
import shutil
from pathlib import Path

import pytest

from src.core.settings import PROJECT_ROOT, get_settings
from src.core.user_auth import ADMIN_PRINCIPAL, reset_user_auth_store
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import init_rag_schema
from src.sales.agents.intake_and_classifier import run_intake_agent
from src.sales.exchange_rate import (
    DEFAULT_FALLBACK_SELL,
    VCB_PAGE_URL,
    format_currency_amount,
    format_currency_display,
    format_usd,
    format_vi_mandays,
    format_vi_number,
    format_vnd,
    parse_vcb_json,
    parse_vcb_xml,
)
from src.sales.orchestrator import SalesAdvisorOrchestrator
from src.sales.pricing_calculator import (
    calculate_option_pricing,
    calculate_quotation,
    clear_pricing_cache,
    load_effective_pricing_catalog,
    load_pricing_catalog,
)
from src.sales.prompts_loader import clear_sales_catalog_cache
from src.sales.schemas import (
    AgreeVersionRequest,
    AuditSiteRecord,
    CreateContractRequest,
    CreateProjectRequest,
    CustomerIntakeInput,
    DeploymentOption,
    ScaleTier,
    SessionPricingConfig,
    UpdateMilestoneRequest,
)


@pytest.fixture(autouse=True)
def _isolated_pricing_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SQLITE_DB_PATH", str(tmp_path / "test_sales_pricing.db"))
    monkeypatch.setenv("OUTPUT_DIR", str(tmp_path / "out"))
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setenv("POSTGRES_URL", "")
    monkeypatch.setenv("ISO_AGENT_DRY_RUN", "true")
    monkeypatch.setenv("LANGFUSE_ENABLED", "false")
    get_settings.cache_clear()
    reset_user_auth_store()
    clear_pricing_cache()
    clear_sales_catalog_cache()
    yield
    get_settings.cache_clear()
    reset_user_auth_store()
    clear_pricing_cache()
    clear_sales_catalog_cache()


def _make_orch(tmp_path: Path) -> SalesAdvisorOrchestrator:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "test_sales_pricing.db")
    init_rag_schema(db)
    return SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "out")


def test_4x7_pricing_matrix_pa1_pa2_ims_iaf_tccs_qcvn_ocop_and_overrides() -> None:
    p_data = load_pricing_catalog()
    assert p_data.get("vat_rate_percent") == 5
    sched = p_data["base_training_schedule"]
    assert set(sched.keys()) == {"SMALL", "SMALL_TO_MEDIUM", "MEDIUM_TO_LARGE", "LARGE"}

    # Verify PA2 system_standardization_fee across all 4 tiers (6M/8M/10M/20M)
    assert sched["SMALL"]["system_standardization_fee"] == 6_000_000
    assert sched["SMALL_TO_MEDIUM"]["system_standardization_fee"] == 8_000_000
    assert sched["MEDIUM_TO_LARGE"]["system_standardization_fee"] == 10_000_000
    assert sched["LARGE"]["system_standardization_fee"] == 20_000_000

    iso9k = next(e for e in p_data["iso_pricing_matrix"] if "9001" in e["code"])
    tr_rate = int(iso9k.get("training_retail_rate") or sched["SMALL"]["training_retail_rate"])

    def _exp_md(sc: str) -> float:
        return round(sum(float(v) for v in sched[sc]["training_mandays_breakdown"].values()), 1)

    # 1. Default without IAF mark -> 0 VND & "Không chọn"
    items_no_iaf, s_pa1 = calculate_option_pricing(
        p_data, ScaleTier.SMALL, DeploymentOption.OPTION_1_INTENSIVE, ["ISO 9001:2015"]
    )
    _, s_pa2 = calculate_option_pricing(
        p_data, ScaleTier.SMALL, DeploymentOption.OPTION_2_BASIC, ["ISO 9001:2015"]
    )
    s_cell = iso9k["scales"]["SMALL"]
    assert s_pa1.total_mandays == _exp_md("SMALL") == 6.0
    assert s_pa1.subtotal_vnd == int(round(6.0 * tr_rate)) + s_cell["certification_fee"]
    assert s_pa1.surveillance_year2_vnd == s_cell["annual_surveillance_fee"]
    assert s_pa1.vat_amount_vnd == int(round(s_pa1.total_before_vat_vnd * 0.05))
    assert s_pa2.system_standardization_vnd == 6_000_000
    assert s_pa2.subtotal_vnd == 6_000_000 + s_cell["certification_fee"]
    assert any(
        it.service_key == "iaf_mark" and it.line_total == 0 and "không chọn" in it.amount_display.lower()
        for it in items_no_iaf
    )

    # 2. With IAF mark enabled -> +6,000,000 VND
    items_with_iaf, s_pa1_iaf = calculate_option_pricing(
        p_data,
        ScaleTier.SMALL,
        DeploymentOption.OPTION_1_INTENSIVE,
        ["ISO 9001:2015"],
        pricing_config=SessionPricingConfig(include_iaf_mark=True),
    )
    assert s_pa1_iaf.subtotal_vnd == s_pa1.subtotal_vnd + 6_000_000
    assert s_pa1_iaf.iaf_mark_vnd == 6_000_000
    assert any(it.service_key == "iaf_mark" and it.line_total == 6_000_000 for it in items_with_iaf)

    # 3. Multi-standard IAF deduplication + VietGAP outside IAF scope
    items_mixed_iaf, _ = calculate_option_pricing(
        p_data,
        ScaleTier.SMALL,
        DeploymentOption.OPTION_1_INTENSIVE,
        ["ISO 9001:2015", "VietGAP (TCVN 11892-1:2026)"],
        pricing_config=SessionPricingConfig(include_iaf_mark=True),
    )
    iaf_mixed = next(it for it in items_mixed_iaf if it.service_key == "iaf_mark")
    assert iaf_mixed.line_total == 6_000_000
    assert "VietGAP" in iaf_mixed.notes

    # 4. VietGAP-only with IAF requested -> 0 VND ("Ngoài phạm vi công nhận")
    items_vg_iaf, tot_vg_iaf = calculate_option_pricing(
        p_data,
        ScaleTier.SMALL,
        DeploymentOption.OPTION_1_INTENSIVE,
        ["VietGAP (TCVN 11892-1:2026)"],
        pricing_config=SessionPricingConfig(include_iaf_mark=True),
    )
    assert tot_vg_iaf.iaf_mark_vnd == 0
    assert any(
        it.service_key == "iaf_mark" and it.line_total == 0 and "không áp dụng" in it.amount_display.lower()
        for it in items_vg_iaf
    )

    # 5. IMS 80% certification + 60% training mandays factor for 2 standards
    _, tot_ims = calculate_option_pricing(
        p_data,
        ScaleTier.SMALL,
        DeploymentOption.OPTION_1_INTENSIVE,
        ["ISO 9001:2015", "ISO 14001:2015"],
    )
    assert tot_ims.total_mandays > s_pa1.total_mandays
    # Second standard certification is 80% of base cert fee
    iso14k = next(e for e in p_data["iso_pricing_matrix"] if "14001" in e["code"])
    c_9k = int(iso9k["scales"]["SMALL"]["certification_fee"])
    c_14k = int(iso14k["scales"]["SMALL"]["certification_fee"])
    high_c, low_c = max(c_9k, c_14k), min(c_9k, c_14k)
    expected_ims_cert = high_c + int(round((low_c * 0.80) / 100_000.0) * 100_000)
    assert tot_ims.certification_vnd == expected_ims_cert

    # 6. system_standardization_fee = None -> "Không áp dụng"
    p_none_std = copy.deepcopy(p_data)
    p_none_std["base_training_schedule"]["MEDIUM_TO_LARGE"]["system_standardization_fee"] = None
    items_ml_pa2, tot_ml_pa2 = calculate_option_pricing(
        p_none_std, ScaleTier.MEDIUM_TO_LARGE, DeploymentOption.OPTION_2_BASIC, ["ISO 9001:2015"]
    )
    assert tot_ml_pa2.system_standardization_vnd == 0
    assert any("không áp dụng" in it.amount_display.lower() for it in items_ml_pa2)

    # 7. All 4 scale tiers increase monotonically
    _, sm_pa1 = calculate_option_pricing(p_data, ScaleTier.SMALL_TO_MEDIUM, DeploymentOption.OPTION_1_INTENSIVE, ["ISO 9001:2015"])
    _, ml_pa1 = calculate_option_pricing(p_data, ScaleTier.MEDIUM_TO_LARGE, DeploymentOption.OPTION_1_INTENSIVE, ["ISO 9001:2015"])
    _, lg_pa1 = calculate_option_pricing(p_data, ScaleTier.LARGE, DeploymentOption.OPTION_1_INTENSIVE, ["ISO 9001:2015"])
    assert (_exp_md("SMALL"), _exp_md("SMALL_TO_MEDIUM"), _exp_md("MEDIUM_TO_LARGE"), _exp_md("LARGE")) == (6.0, 8.0, 12.0, 15.0)
    assert s_pa1.subtotal_vnd < sm_pa1.subtotal_vnd < ml_pa1.subtotal_vnd < lg_pa1.subtotal_vnd

    # 8. Standard complexity ordering
    _, tot_22k = calculate_option_pricing(p_data, ScaleTier.SMALL, DeploymentOption.OPTION_1_INTENSIVE, ["ISO 22000:2018"])
    _, tot_13485 = calculate_option_pricing(p_data, ScaleTier.SMALL, DeploymentOption.OPTION_1_INTENSIVE, ["ISO 13485:2016"])
    _, tot_27k = calculate_option_pricing(p_data, ScaleTier.SMALL, DeploymentOption.OPTION_1_INTENSIVE, ["ISO/IEC 27001:2022"])
    assert s_pa1.grand_total_vnd < tot_22k.grand_total_vnd < tot_13485.grand_total_vnd < tot_27k.grand_total_vnd

    # 9. TCCS (3 units -> 15M, no IAF, no surveillance)
    items_tccs, tot_tccs = calculate_option_pricing(
        p_data,
        ScaleTier.SMALL,
        DeploymentOption.OPTION_2_BASIC,
        ["TCCS — Xây dựng Tiêu chuẩn Cơ sở"],
        pricing_config=SessionPricingConfig(tccs_product_count=3),
    )
    assert tot_tccs.subtotal_vnd == 15_000_000
    assert tot_tccs.surveillance_year2_vnd == 0
    assert not any(it.service_key == "iaf_mark" for it in items_tccs)

    # 10. QCVN + TCCS + OCOP SPECIAL_PROGRAM + Combo + custom mandays/unit price overrides
    items_special, tot_special = calculate_option_pricing(
        p_data,
        ScaleTier.SMALL_TO_MEDIUM,
        DeploymentOption.OPTION_1_INTENSIVE,
        ["ISO 9001:2015", "Chứng nhận & Công bố Hợp quy (CR / QCVN)", "OCOP (1 – 5 sao)"],
        pricing_config=SessionPricingConfig(
            tccs_product_count=2,
            ocop_product_count=2,
            combo_code="COMBO_FULL_INTENSIVE",
            custom_mandays_overrides={"process_building_training": 5.5},
            custom_unit_price_overrides={"training_retail_rate": 7_000_000},
        ),
    )
    keys = [it.service_key for it in items_special]
    assert "product_conformity" in keys
    assert "technical_standard_tccs" in keys
    assert "special_program" in keys
    assert tot_special.ocop_total_vnd > 0
    assert tot_special.tccs_total_vnd == 10_000_000
    assert tot_special.unit_manday_price_vnd == 7_000_000
    assert tot_special.combo_discount_vnd > 0
    assert tot_special.combo_code == "COMBO_FULL_INTENSIVE"


def test_training_certificate_trainee_fees_vs_pure_mandays() -> None:
    p_data = load_pricing_catalog()
    tc = p_data.get("training_certificate_config") or {}
    aw_incl = int(tc.get("awareness_included_trainees", 10))
    aw_fee = int(tc.get("awareness_fee_per_certificate", 300_000))
    ia_incl = int(tc.get("internal_audit_included_trainees", 5))
    ia_fee = int(tc.get("internal_audit_fee_per_certificate", 500_000))

    items_base, tot_base = calculate_option_pricing(
        p_data, ScaleTier.SMALL, DeploymentOption.OPTION_1_INTENSIVE, ["ISO 9001:2015"]
    )
    base_map = {it.service_key: it for it in items_base}

    # Within free allowance (10 awareness, 5 internal audit) -> 0 extra fee
    _, tot_free = calculate_option_pricing(
        p_data,
        ScaleTier.SMALL,
        DeploymentOption.OPTION_1_INTENSIVE,
        ["ISO 9001:2015"],
        pricing_config=SessionPricingConfig(awareness_cert_trainees=10, internal_audit_cert_trainees=5),
    )
    assert tot_free.awareness_cert_trainee_fee_vnd == 0
    assert tot_free.internal_audit_cert_trainee_fee_vnd == 0
    assert tot_free.subtotal_vnd == tot_base.subtotal_vnd

    # Exceeding free allowance (25 awareness, 12 internal audit)
    items_cert, tot_cert = calculate_option_pricing(
        p_data,
        ScaleTier.SMALL,
        DeploymentOption.OPTION_1_INTENSIVE,
        ["ISO 9001:2015"],
        pricing_config=SessionPricingConfig(awareness_cert_trainees=25, internal_audit_cert_trainees=12),
    )
    cert_map = {it.service_key: it for it in items_cert}

    assert cert_map["process_building_training"].line_total == base_map["process_building_training"].line_total
    assert cert_map["implementation_training"].line_total == base_map["implementation_training"].line_total

    exp_aw_extra = max(0, 25 - aw_incl) * aw_fee
    exp_ia_extra = max(0, 12 - ia_incl) * ia_fee
    assert tot_cert.awareness_cert_trainee_fee_vnd == exp_aw_extra
    assert tot_cert.internal_audit_cert_trainee_fee_vnd == exp_ia_extra
    assert cert_map["awareness_training"].line_total == base_map["awareness_training"].line_total + exp_aw_extra
    assert cert_map["internal_audit_training"].line_total == base_map["internal_audit_training"].line_total + exp_ia_extra
    assert tot_cert.subtotal_vnd == tot_base.subtotal_vnd + exp_aw_extra + exp_ia_extra


def test_multi_site_audit_addresses_legal_proof_and_pricing() -> None:
    p_data = load_pricing_catalog()

    # 1. Single-site "trùng" collapsing
    p_single = run_intake_agent(
        CustomerIntakeInput(
            company_name="Công ty TNHH Một Địa Điểm",
            tax_code="0301112223",
            headquarters_address="Quận 7, TP. HCM",
            hq_is_audit_site=True,
            factory_address="trùng",
            factory_is_audit_site=True,
            business_scope="Sản xuất bao bì giấy",
            official_employees=30,
            department_count=3,
        )
    )
    assert p_single.audit_sites_count == 1
    assert len(p_single.audit_sites) == 1
    assert p_single.factory_same_as_hq is True

    # 2. HQ unchecked + factory checked + 2 additional sites (1 missing legal proof) -> 3 sites
    p_multi = run_intake_agent(
        CustomerIntakeInput(
            company_name="Công ty CP Đa Địa Điểm",
            tax_code="0304445556",
            headquarters_address="Quận 1, TP. HCM",
            hq_is_audit_site=False,
            factory_address="KCN VSIP 1, Bình Dương",
            factory_is_audit_site=True,
            factory_has_legal_proof=True,
            factory_legal_proof_note="GCN ĐKĐĐKD Bình Dương",
            additional_audit_sites=[
                AuditSiteRecord(
                    name="Nhà máy Long An",
                    address="KCN Đức Hòa, Long An",
                    has_legal_proof=True,
                    legal_proof_note="HĐ thuê xưởng 05/2025",
                ),
                AuditSiteRecord(
                    name="Kho trung chuyển Đồng Nai",
                    address="KCN Amata, Đồng Nai",
                    has_legal_proof=False,
                    legal_proof_note="",
                ),
            ],
            business_scope="Sản xuất cơ khí chính xác",
            official_employees=45,
            department_count=4,
        )
    )
    assert p_multi.audit_sites_count == 3
    assert len(p_multi.audit_sites) == 3
    assert "Đồng Nai" in p_multi.factory_legal_proof_warning
    assert any("pháp lý" in q.lower() and "Đồng Nai" in q for q in p_multi.follow_up_questions_for_sales)

    # 3. Multi-site cert & surveillance surcharges
    _, tot_1 = calculate_option_pricing(
        p_data, ScaleTier.SMALL, DeploymentOption.OPTION_1_INTENSIVE, ["ISO 9001:2015"], audit_sites_count=1
    )
    items_3, tot_3 = calculate_option_pricing(
        p_data, ScaleTier.SMALL, DeploymentOption.OPTION_1_INTENSIVE, ["ISO 9001:2015"], audit_sites_count=3
    )
    ms_items = [it for it in items_3 if it.service_key == "additional_audit_sites_cert_fee"]
    assert len(ms_items) == 1
    assert ms_items[0].line_total > 0
    assert tot_3.multi_site_cert_surcharge_vnd == ms_items[0].line_total
    assert tot_3.multi_site_surv_surcharge_vnd > 0
    assert tot_3.subtotal_vnd == tot_1.subtotal_vnd + ms_items[0].line_total
    assert tot_3.surveillance_year2_vnd > tot_1.surveillance_year2_vnd


def test_auto_product_hs_code_vsic_and_iaf_ea_20_entry_catalog_scan(tmp_path: Path) -> None:
    orch = _make_orch(tmp_path)
    pc = orch.analyze_product_codes("Sản xuất và đóng gói Yến sào, Yến nước chưng sẵn và Chè xanh")
    hs_joined = " ".join(pc.primary_hs_codes)
    assert "0410.00.10" in hs_joined
    assert "2202.99" in hs_joined
    assert "0902" in hs_joined
    assert any("IAF 03" in c for c in pc.primary_iaf_ea_codes)
    assert len(pc.items) >= 3

    sess = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name="Công ty TNHH Yến Sào Khánh Hòa Mẫu",
            tax_code="4201122334",
            headquarters_address="TP. Nha Trang, Khánh Hòa",
            factory_address="trùng",
            business_scope="Chế biến Yến sào tinh chế và Nước yến đóng hũ",
            official_employees=35,
            department_count=3,
        ),
    )
    pca = sess.product_codes
    assert len(pca.items) >= 2
    assert any("0410" in c for c in pca.primary_hs_codes)
    assert any("2202" in c for c in pca.primary_hs_codes)


def test_country_number_formatting_vcb_parsers_and_currency_modes() -> None:
    # VN formatting (dots for thousands, comma for decimals)
    assert format_vnd(12_000_000) == "12.000.000 VND"
    assert format_vnd(54_000_000) == "54.000.000 VND"
    assert format_vi_number(12_500_000.5, decimals=2) == "12.500.000,50"
    assert format_vi_mandays(6.5) == "6,5"
    assert format_vi_mandays(6.0) == "6"

    # US formatting (commas for thousands, dot for decimals)
    assert format_usd(2081.73) == "2,081.73 USD"
    assert format_usd(1_000_000.5) == "1,000,000.50 USD"

    # Currency display modes
    assert format_currency_display(12_000_000, "VND", vnd_per_usd=25940.0) == "12.000.000 VND"
    assert format_currency_display(12_000_000, "USD", vnd_per_usd=25940.0) == "462.61 USD"
    assert format_currency_display(12_000_000, "BOTH", vnd_per_usd=25940.0) == "12.000.000 VND (≈ 462.61 USD)"
    assert format_currency_amount(12_000_000, "USD", vnd_per_usd=25940.0) == "$462.61 USD"
    assert format_currency_amount(12_000_000, "BOTH", vnd_per_usd=25940.0) == "12.000.000 VND (≈ $462.61 USD)"

    # VCB XML & JSON parsers
    sample_xml = b"""<?xml version="1.0" encoding="utf-8"?>
    <ExrateList>
      <DateTime>11/21/2026 9:15:00 AM</DateTime>
      <Exrate CurrencyCode="USD" CurrencyName="US DOLLAR " Buy="25,530.00" Transfer="25,560.00" Sell="25,940.00" />
    </ExrateList>"""
    info_xml = parse_vcb_xml(sample_xml)
    assert info_xml is not None
    assert info_xml.sell == 25940.0
    assert info_xml.buy_transfer == 25560.0
    assert info_xml.is_live is True
    assert info_xml.source == "VIETCOMBANK_LIVE_XML"
    assert info_xml.source_url == VCB_PAGE_URL

    sample_json = {
        "UpdatedDate": "2026-11-21T09:15:00",
        "Data": [
            {"currencyCode": "USD", "cash": "25,530.00", "transfer": "25,560.00", "sell": "25,940.00"}
        ],
    }
    info_json = parse_vcb_json(sample_json)
    assert info_json is not None
    assert info_json.sell == 25940.0
    assert info_json.source == "VIETCOMBANK_LIVE_JSON"

    # USD & BOTH quotation calculation
    p_data = load_pricing_catalog()
    items_usd, tot_usd = calculate_option_pricing(
        p_data,
        ScaleTier.SMALL,
        DeploymentOption.OPTION_1_INTENSIVE,
        ["ISO 9001:2015"],
        pricing_config=SessionPricingConfig(display_currency="USD", exchange_rate_vnd_per_usd=DEFAULT_FALLBACK_SELL),
    )
    grand_usd = next(i for i in items_usd if i.service_key == "grand_total")
    assert grand_usd.amount_display.endswith(" USD")
    assert "," in grand_usd.amount_display and "." in grand_usd.amount_display
    assert tot_usd.grand_total_usd > 0


def test_copilot_mutations_revisions_crm_contract_milestones_and_rofs_pricing_sync(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import src.sales.orchestrator as orch_mod
    import src.sales.pricing_calculator as pc_mod

    kb_copy = tmp_path / "sales_kb"
    shutil.copytree(PROJECT_ROOT / "configs" / "sales_kb", kb_copy)
    monkeypatch.setattr(pc_mod, "SALES_KB_DIR", kb_copy)
    monkeypatch.setattr(orch_mod, "SALES_KB_DIR", kb_copy)
    clear_pricing_cache()

    orch = _make_orch(tmp_path)

    # 1. Create session (Draft Demo v1)
    s1 = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name="HTX Chè Sen Đặc Sản Thái Nguyên",
            tax_code="4609998881",
            headquarters_address="Xã Tân Cương, Thái Nguyên",
            factory_address="trùng",
            business_scope="Kinh doanh, sản xuất và đóng gói Chè xanh, và chè sen",
            official_employees=20,
            contract_employees=12,
            department_count=3,
            department_details="Văn phòng, Kinh doanh, Xưởng đóng gói",
        ),
    )
    assert s1.lifecycle_status == "DRAFT_DEMO"
    assert len(s1.revisions) == 1
    assert s1.quotation is not None
    assert s1.quotation.option_2_totals.grand_total_vnd < s1.quotation.option_1_totals.grand_total_vnd

    # 2. Copilot refinement 1: PA1 + COMBO_FULL_INTENSIVE + 5% discount + memory extraction
    chat1 = orch.refine_session_chat(
        ADMIN_PRINCIPAL,
        s1.session_id,
        "Đổi sang Phương án 1 Chuyên sâu, áp dụng Combo Chuyên sâu, chiết khấu thêm 5% và ghi nhớ khách cần gấp xuất khẩu EU trước tháng 6",
        sales_user="Hoàng Phương Quân",
    )
    assert chat1["ok"] is True
    assert chat1["new_version_no"] == 2
    assert len(chat1["extracted_memories"]) >= 1
    s2 = chat1["session"]
    assert s2["selected_option"] == "OPTION_1_INTENSIVE"
    assert s2["pricing_config"]["combo_code"] == "COMBO_FULL_INTENSIVE"
    assert s2["pricing_config"]["discount_pct"] == 5.0
    assert s2["qa_critic"]["passed"] is True

    # 3. Copilot refinement 2: Layout 2 facilities + BOTH currency
    chat2 = orch.refine_session_chat(
        ADMIN_PRINCIPAL,
        s1.session_id,
        "Bán kèm tư vấn bố trí layout cho 2 xưởng sản xuất và chuyển báo giá sang song ngữ VND và USD",
        sales_user="Hoàng Phương Quân",
    )
    assert chat2["new_version_no"] == 3
    s3 = chat2["session"]
    assert s3["pricing_config"]["include_layout_consulting"] is True
    assert s3["pricing_config"]["layout_facility_count"] == 2
    assert s3["pricing_config"]["currency_mode"] == "BOTH"
    assert s3["quotation"]["option_1_totals"]["layout_consulting_vnd"] == 10_000_000
    assert "VND" in s3["quotation"]["option_1_items"][-1]["amount_display"]
    assert "USD" in s3["quotation"]["option_1_items"][-1]["amount_display"]
    assert s3["qa_critic"]["passed"] is True

    # Preview methodology automatically includes 1-way Layout consulting section
    prev_m = orch.get_preview_html(ADMIN_PRINCIPAL, s1.session_id, "methodology")
    assert "Bố trí Layout Xưởng sản xuất / Kho bãi" in prev_m
    assert "01 chiều" in prev_m

    # 4. Agree -> Contract -> Project (M1-M10 + M4B) -> Milestone M1 DONE
    agreed = orch.agree_session(
        ADMIN_PRINCIPAL, s1.session_id, AgreeVersionRequest(approved_by="Hoàng Phương Quân")
    )
    assert agreed.lifecycle_status == "AGREED_FINAL"
    assert agreed.agreed_revision == 3

    contracted = orch.create_contract(
        ADMIN_PRINCIPAL,
        s1.session_id,
        CreateContractRequest(
            contract_number="2026/HĐTV-ISOCERT-99",
            signed_date="2026-11-21",
            payment_1_paid=True,
        ),
    )
    assert contracted.lifecycle_status == "CONTRACTED"
    assert contracted.contract is not None and contracted.contract.contract_value_year1 > 0

    proj_res = orch.create_project(
        ADMIN_PRINCIPAL,
        s1.session_id,
        CreateProjectRequest(started_date="2026-11-22", project_manager="Hoàng Phương Quân"),
    )
    assert proj_res.lifecycle_status == "PROJECT_ACTIVE"
    assert proj_res.project is not None
    assert any(m.code == "M4B" for m in proj_res.project.milestones)

    ms_res = orch.update_project_milestone(
        ADMIN_PRINCIPAL,
        s1.session_id,
        UpdateMilestoneRequest(code="M1", status="DONE", progress_percent=100, notes="Đã khảo sát tại Tân Cương"),
    )
    assert ms_res.project is not None and ms_res.project.overall_progress_percent > 0

    # 5. Update pricing catalog (including Vercel read-only FS DB overlay fallback)
    cat = copy.deepcopy(orch.get_pricing_catalog(ADMIN_PRINCIPAL)["catalog"])
    cat["iso_pricing_matrix"][0]["scales"]["SMALL"]["certification_fee"] = 13_500_000
    monkeypatch.setattr(Path, "write_text", lambda *_a, **_kw: (_ for _ in ()).throw(OSError("Read-only FS")))
    upd = orch.update_pricing_catalog(ADMIN_PRINCIPAL, cat, reason="RO-FS DB overlay test")
    assert upd["ok"] is True
    assert upd["fs_written"] is False
    monkeypatch.undo()
    eff_cat = load_effective_pricing_catalog(db=orch.db, kb_dir_str=str(kb_copy))
    assert eff_cat["iso_pricing_matrix"][0]["scales"]["SMALL"]["certification_fee"] == 13_500_000

    # 6. New session for SAME MST recalls prior CRM/RAG memory facts
    s_new = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name="HTX Chè Sen Đặc Sản Thái Nguyên",
            tax_code="4609998881",
            headquarters_address="Xã Tân Cương, Thái Nguyên",
            factory_address="trùng",
            business_scope="Sản xuất và đóng gói chè sen hữu cơ xuất khẩu",
            estimated_total_employees=35,
            department_count=3,
        ),
    )
    assert "KÝ ỨC CRM/RAG" in " ".join(s_new.analysis.notes_vi)


def test_qa_critic_inv3_inv4_repair_preserves_combo_round_100k_and_display(tmp_path: Path) -> None:
    from src.sales.agents.qa_critic import run_sales_qa_critic

    orch = _make_orch(tmp_path)
    sess = orch.create_and_analyze_session(
        ADMIN_PRINCIPAL,
        CustomerIntakeInput(
            company_name="Công ty Cơ khí Tích hợp Combo",
            tax_code="0316667778",
            headquarters_address="Bình Dương",
            factory_address="trùng",
            business_scope="Gia công cơ khí chính xác",
            official_employees=30,
            department_count=4,
            requested_standards=["ISO 9001:2015", "ISO 14001:2015"],
            include_iaf_mark=False,
            include_layout_consulting=True,
            layout_facility_count=2,
        ),
        pricing_cfg=SessionPricingConfig(
            combo_code="COMBO_IMS_DUAL",
            discount_pct=3.0,
            currency_mode="BOTH",
            include_iaf_mark=False,
            include_layout_consulting=True,
            layout_facility_count=2,
        ),
    )
    assert sess.quotation is not None and sess.deck is not None and sess.roadmap is not None
    q = sess.quotation
    assert q.option_1_totals.combo_discount_percent == 12.0

    # Corrupt INV-3 (IAF fee non-zero when include_iaf_mark=False) & INV-4 (wrong layout fee)
    for it in q.option_1_items:
        if it.service_key == "iaf_mark":
            it.line_total = 6_000_000
            it.quantity = 1
        elif it.service_key == "layout_consulting":
            it.line_total = 5_000_000
            it.quantity = 1
    q.option_1_totals.iaf_mark_vnd = 6_000_000

    res = run_sales_qa_critic(
        sess.customer_profile,
        sess.analysis,
        q,
        sess.deck,
        principal=ADMIN_PRINCIPAL,
        roadmap=sess.roadmap,
        pricing_cfg=sess.pricing_config,
        repo=orch.repo,
        session_id=sess.session_id,
    )
    assert res.passed is True
    assert len(res.repairs_applied) >= 2

    t1 = q.option_1_totals
    assert t1.combo_discount_percent == 12.0
    assert t1.discount_pct == 3.0
    assert t1.iaf_mark_vnd == 0
    assert t1.layout_consulting_vnd == 10_000_000

    expected_disc = int(round((t1.subtotal_vnd * 0.15) / 100_000.0) * 100_000)
    expected_combo_disc = int(round((t1.subtotal_vnd * 0.12) / 100_000.0) * 100_000)
    assert t1.discount_amount_vnd == expected_disc
    assert t1.combo_discount_vnd == expected_combo_disc
    assert t1.extra_discount_vnd == max(0, expected_disc - expected_combo_disc)
    assert t1.total_before_vat_vnd == t1.subtotal_vnd - expected_disc
    assert t1.vat_amount_vnd == int(round(t1.total_before_vat_vnd * 0.05))
    assert t1.grand_total_vnd == t1.total_before_vat_vnd + t1.vat_amount_vnd

    expected_fmt = format_currency_amount(t1.grand_total_vnd, "BOTH", vnd_per_usd=q.exchange_rate_sell)
    assert t1.formatted_grand_total == expected_fmt
    grand_item = next(it for it in q.option_1_items if it.service_key == "grand_total")
    assert grand_item.line_total == t1.grand_total_vnd
    assert grand_item.amount_display == expected_fmt
    iaf_item = next(it for it in q.option_1_items if it.service_key == "iaf_mark")
    assert "0 VND" in iaf_item.amount_display
    layout_item = next(it for it in q.option_1_items if it.service_key == "layout_consulting")
    assert format_vnd(10_000_000) in layout_item.amount_display
