"""Comprehensive tests for Multi-Org 4-Activity Pricing, Comparison, RBAC, Importer & MCP."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from openpyxl import Workbook
from pydantic import ValidationError
import pytest
import yaml

from src.core.user_auth import (
    AuthPrincipal,
    UserAuthStore,
    get_session_signing_secret,
    issue_session_token,
    normalize_permissions_for_role,
)
from src.crm.capability_service import (
    CapabilityCertificateCreate,
    CapabilityItemCreate,
    CapabilityRegistryService,
    ProviderOrgCreate,
    ensure_registry_ready,
    sync_capability_fts,
)
from src.crm.pricing_service import (
    CertificationPriceRequest,
    ConsultingPriceRequest,
    MultiOrgCompareLineRequest,
    MultiOrgComparisonRequest,
    MultiOrgPricingService,
    PricingCatalogItemCreate,
    PricingLookupFilter,
    TestingPriceRequest,
    TrainingPriceRequest,
    resolve_scale_tier,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.persistent_store import PersistentWebMemoryStore

REPO_ROOT = Path(__file__).resolve().parents[1]
ISSQ_DRIVE_PDF_URL = "https://drive.google.com/file/d/issq-vilas-pb-82/view"
RBAC_FORBIDDEN_SCHEMA_KEYS = frozenset(
    {"owner_id", "user_role", "is_admin", "owner_ids", "permissions", "principal"}
)


# ---------------------------------------------------------------------------
# Helpers & Shared 3-Org Fixture
# ---------------------------------------------------------------------------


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


def _is_cost_field_name(key: str) -> bool:
    low = str(key or "").strip().lower()
    return (
        low == "cost_breakdown"
        or "cost_price" in low
        or low.endswith("_cost")
        or "_cost_" in low
    )


def _assert_no_cost_exposure(payload: Any, *, path: str = "root") -> None:
    """Assert no non-None cost fields leak anywhere in a non-Admin payload."""
    if isinstance(payload, dict):
        for k, v in payload.items():
            if _is_cost_field_name(str(k)):
                assert v is None, f"Cost field leaked at {path}.{k}: {v!r}"
            else:
                _assert_no_cost_exposure(v, path=f"{path}.{k}")
    elif isinstance(payload, list):
        for idx, item in enumerate(payload):
            _assert_no_cost_exposure(item, path=f"{path}[{idx}]")


def _seed_orgs_and_capabilities(
    db: DualDatabaseAdapter,
    cap_svc: CapabilityRegistryService,
    admin: AuthPrincipal,
) -> dict[str, str]:
    """Seed ISOCERT, ISSQ (active VILAS Drive PDF) and LAB_C (expired cert)."""
    for code, name, otype, prio, rank in (
        ("ISOCERT", "Công ty Chứng nhận ISOCERT", "CERT_BODY", True, 1),
        ("ISSQ", "Viện ISSQ", "TESTING_LAB", False, 10),
        ("LAB_C", "Trung tâm Thử nghiệm LAB_C", "TESTING_LAB", False, 20),
    ):
        cap_svc.create_or_update_organization(
            admin,
            ProviderOrgCreate(
                org_code=code,
                org_name=name,
                org_type=otype,
                is_priority=prio,
                priority_rank=rank,
            ),
        )

    today = date.today()
    issq_cert = cap_svc.upsert_certificate(
        admin,
        CapabilityCertificateCreate(
            org_code="ISSQ",
            cert_number="VILAS-999/ISSQ",
            doc_type="Quyết định công nhận",
            expiry_date=(today + timedelta(days=365)).isoformat(),
            drive_file_id="drv-issq-pb-82",
            drive_web_link=ISSQ_DRIVE_PDF_URL,
            attachment_pdf_url=ISSQ_DRIVE_PDF_URL,
        ),
    )
    lab_c_cert = cap_svc.upsert_certificate(
        admin,
        CapabilityCertificateCreate(
            org_code="LAB_C",
            cert_number="VILAS-404/EXPIRED",
            doc_type="Quyết định công nhận",
            expiry_date=(today - timedelta(days=15)).isoformat(),
        ),
    )
    cap_svc.upsert_capability_item(
        admin,
        CapabilityItemCreate(
            org_code="ISSQ",
            cert_id=issq_cert.cert_id,
            group_code="TN",
            subtype_code="TNTB",
            capability_name_vi="Thử nghiệm kim loại nặng trong thủy sản",
            test_method_vi="Xác định hàm lượng Chì (Pb) bằng ICP-MS",
            standard_code="QCVN 8-2:2011/BYT",
            iaf_ea_code="IAF 03",
            hs_code_hint="HS 0306",
        ),
    )
    cap_svc.upsert_capability_item(
        admin,
        CapabilityItemCreate(
            org_code="LAB_C",
            cert_id=lab_c_cert.cert_id,
            group_code="TN",
            subtype_code="TNTB",
            capability_name_vi="Thử nghiệm Chì (Pb) thủy sản (hết hạn)",
            test_method_vi="Xác định Chì (Pb) bằng AAS",
            standard_code="QCVN 8-2:2011/BYT",
            iaf_ea_code="IAF 03",
            hs_code_hint="HS 0306",
        ),
    )
    sync_capability_fts(db)
    return {"issq_cert_id": issq_cert.cert_id, "lab_c_cert_id": lab_c_cert.cert_id}


def _seed_testing_and_cert_catalog(
    pricing_svc: MultiOrgPricingService,
    admin: AuthPrincipal,
) -> None:
    """Seed TESTING and CERTIFICATION pricing rows for ISOCERT, ISSQ, LAB_C."""
    org_mult = {"ISOCERT": 1.1, "ISSQ": 1.0, "LAB_C": 0.9}
    for org, m in org_mult.items():
        pricing_svc.upsert_catalog_item(
            admin,
            PricingCatalogItemCreate(
                org_code=org,
                activity_type="TESTING",
                service_code="PB-QCVN82",
                service_name_vi="Thử nghiệm Chì (Pb) theo QCVN 8-2:2011/BYT",
                scale_tier="ALL",
                unit_label="Mẫu",
                cost_price=round(600_000 * m),
                sell_price=round(1_000_000 * m),
                vat_rate_percent=5.0,
                max_discount_pct=10.0,
                lead_time_days=7,
                notes_vi="Phân tích kim loại nặng thủy sản",
                metadata={
                    "test_parameter": "Chì (Pb)",
                    "test_method": "ICP-MS",
                    "sample_matrix": "Thủy sản",
                    "standard_code": "QCVN 8-2:2011/BYT",
                    "express_surcharge_pct": 50.0,
                    "express_lead_time_days": 3,
                },
            ),
        )
        for tier, base_sell, base_cost, surv_sell, surv_cost in (
            ("SMALL", 18_000_000, 10_000_000, 9_000_000, 5_000_000),
            ("MEDIUM_TO_LARGE", 30_000_000, 17_000_000, 15_000_000, 8_000_000),
        ):
            pricing_svc.upsert_catalog_item(
                admin,
                PricingCatalogItemCreate(
                    org_code=org,
                    activity_type="CERTIFICATION",
                    service_code="ISO-9001",
                    service_name_vi="Chứng nhận ISO 9001:2015",
                    scale_tier=tier,
                    unit_label="Gói",
                    cost_price=round(base_cost * m),
                    sell_price=round(base_sell * m),
                    annual_surveillance_cost=round(surv_cost * m),
                    annual_surveillance_sell=round(surv_sell * m),
                    iaf_fee_vnd=3_000_000,
                    vat_rate_percent=5.0,
                    max_discount_pct=10.0,
                    lead_time_days=20,
                    metadata={
                        "scale_basis": "EMPLOYEES_AND_DEPTS",
                        "accreditation_marks": ["IAF", "BOA", "MINISTRY"],
                        "recertification_sell": round(base_sell * 0.8 * m),
                        "recertification_cost": round(base_cost * 0.8 * m),
                        "boa_fee_vnd": 2_000_000,
                        "ministry_fee_vnd": 1_500_000,
                    },
                ),
            )
        pricing_svc.upsert_catalog_item(
            admin,
            PricingCatalogItemCreate(
                org_code=org,
                activity_type="CERTIFICATION",
                service_code="VIETGAP",
                service_name_vi="Chứng nhận VietGAP trồng trọt",
                scale_tier="MEDIUM_TO_LARGE",
                unit_label="Gói",
                cost_price=round(14_000_000 * m),
                sell_price=round(24_000_000 * m),
                annual_surveillance_cost=round(7_000_000 * m),
                annual_surveillance_sell=round(12_000_000 * m),
                iaf_fee_vnd=0.0,
                vat_rate_percent=5.0,
                max_discount_pct=10.0,
                metadata={
                    "scale_basis": "FARMING_AREA_HA",
                    "accreditation_marks": ["MINISTRY"],
                    "ministry_fee_vnd": 1_500_000,
                    "recertification_sell": round(19_000_000 * m),
                    "recertification_cost": round(11_000_000 * m),
                },
            ),
        )


def _seed_training_and_consulting_catalog(
    pricing_svc: MultiOrgPricingService,
    admin: AuthPrincipal,
) -> None:
    """Seed TRAINING and CONSULTING pricing rows for ISOCERT, ISSQ, LAB_C."""
    org_mult = {"ISOCERT": 1.1, "ISSQ": 1.0, "LAB_C": 0.9}
    for org, m in org_mult.items():
        for scode, mode, unit, sell, cost, min_t in (
            ("TRN-IH-DAY", "IN_HOUSE", "DAY", 6_000_000, 3_500_000, 0),
            ("TRN-PUB-TRN", "PUBLIC", "TRAINEE", 1_500_000, 800_000, 5),
            ("TRN-ONL-TRN", "ONLINE", "TRAINEE", 900_000, 450_000, 1),
        ):
            pricing_svc.upsert_catalog_item(
                admin,
                PricingCatalogItemCreate(
                    org_code=org,
                    activity_type="TRAINING",
                    service_code=scode,
                    service_name_vi=f"Đào tạo ISO ({mode})",
                    scale_tier="ALL",
                    unit_label="Ngày" if unit == "DAY" else "Học viên",
                    cost_price=round(cost * m),
                    sell_price=round(sell * m),
                    vat_rate_percent=5.0,
                    max_discount_pct=10.0,
                    metadata={"delivery_mode": mode, "billing_unit": unit, "min_trainees": min_t},
                ),
            )
        for pkg, tier, sell, cost in (
            ("SINGLE_MS", "SMALL", 25_000_000, 14_000_000),
            ("IMS", "MEDIUM_TO_LARGE", 45_000_000, 26_000_000),
            ("LAB_17025", "LARGE", 65_000_000, 38_000_000),
        ):
            pricing_svc.upsert_catalog_item(
                admin,
                PricingCatalogItemCreate(
                    org_code=org,
                    activity_type="CONSULTING",
                    service_code=f"CONS-{pkg}",
                    service_name_vi=f"Tư vấn gói {pkg}",
                    scale_tier=tier,
                    unit_label="Gói",
                    cost_price=round(cost * m),
                    sell_price=round(sell * m),
                    vat_rate_percent=5.0,
                    max_discount_pct=10.0,
                    metadata={"consulting_package": pkg, "included_standards_count": 2 if pkg == "IMS" else 1},
                ),
            )


def _setup_3org_env(tmp_path: Path, name: str = "pricing_3org.db") -> dict[str, Any]:
    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / name)
    ensure_registry_ready(db)
    cap_svc = CapabilityRegistryService(db)
    pricing_svc = MultiOrgPricingService(db)
    admin = _mk_principal("adm-1", "admin_p", "admin")
    sales = _mk_principal(
        "usr:sales_1",
        "sales_1",
        "member",
        {
            "can_use_sales": True,
            "can_view_pricing_catalog": True,
            "can_use_delivery": False,
            "max_discount_pct": 5.0,
        },
    )
    sales_no_catalog = _mk_principal(
        "usr:sales_nocat",
        "sales_nocat",
        "member",
        {
            "can_use_sales": True,
            "can_view_pricing_catalog": False,
            "can_use_delivery": False,
            "max_discount_pct": 5.0,
        },
    )
    no_sales = _mk_principal(
        "usr:expert_only",
        "expert_only",
        "member",
        {"can_use_sales": False, "can_view_pricing_catalog": True, "can_use_delivery": True},
    )
    cert_ids = _seed_orgs_and_capabilities(db, cap_svc, admin)
    _seed_testing_and_cert_catalog(pricing_svc, admin)
    _seed_training_and_consulting_catalog(pricing_svc, admin)
    return {
        "db": db,
        "cap_svc": cap_svc,
        "svc": pricing_svc,
        "admin": admin,
        "sales": sales,
        "sales_no_catalog": sales_no_catalog,
        "no_sales": no_sales,
        "cert_ids": cert_ids,
    }


# ---------------------------------------------------------------------------
# 1. Service Calculation Tests Across All 4 Activities
# ---------------------------------------------------------------------------


def test_service_testing_calculation_and_capability_cross_check(tmp_path: Path) -> None:
    env = _setup_3org_env(tmp_path)
    svc: MultiOrgPricingService = env["svc"]
    sales: AuthPrincipal = env["sales"]
    admin: AuthPrincipal = env["admin"]

    # ISSQ: regular vs express + multi-sample + VERIFIED_ACTIVE with Drive link
    reg = svc.calculate_testing_price(
        sales,
        TestingPriceRequest(org_code="ISSQ", test_parameter="Chì (Pb)", sample_count=3, is_express=False),
    )
    assert reg.base_sell_vnd == 3_000_000.0
    assert reg.surcharges_vnd == 0.0
    assert reg.total_after_vat_vnd == 3_150_000.0
    assert reg.lead_time_days == 7
    assert reg.capability_check.capability_status == "VERIFIED_ACTIVE"
    assert reg.capability_check.has_valid_capability is True
    assert "VILAS-999/ISSQ" in reg.capability_check.matched_cert_numbers
    assert ISSQ_DRIVE_PDF_URL in reg.capability_check.matched_drive_links
    assert reg.cost_breakdown is None

    exp = svc.calculate_testing_price(
        admin,
        TestingPriceRequest(
            org_code="ISSQ",
            test_parameter="Chì (Pb)",
            sample_count=3,
            is_express=True,
            express_surcharge_pct=50.0,
        ),
    )
    assert exp.surcharges_vnd == 1_500_000.0
    assert exp.subtotal_before_discount_vnd == 4_500_000.0
    assert exp.total_after_vat_vnd == 4_725_000.0
    assert exp.lead_time_days == 3
    assert exp.cost_breakdown is not None
    assert exp.cost_breakdown["total_cost_vnd"] == 2_700_000.0

    # LAB_C: EXPIRED cert triggers MISSING_OR_EXPIRED warning
    lab_c = svc.calculate_testing_price(
        sales,
        TestingPriceRequest(org_code="LAB_C", test_parameter="Chì (Pb)", sample_count=2),
    )
    assert lab_c.capability_check.capability_status == "MISSING_OR_EXPIRED"
    assert lab_c.capability_check.has_valid_capability is False
    assert lab_c.capability_check.warning_vi
    assert any("LAB_C" in w for w in lab_c.warnings_vi)


def test_service_certification_dual_scale_marks_and_cycle(tmp_path: Path) -> None:
    env = _setup_3org_env(tmp_path)
    svc: MultiOrgPricingService = env["svc"]
    sales: AuthPrincipal = env["sales"]

    assert resolve_scale_tier("EMPLOYEES_AND_DEPTS", employee_count=30, department_count=4) == "SMALL"
    assert resolve_scale_tier("EMPLOYEES_AND_DEPTS", employee_count=120, department_count=9) == "MEDIUM_TO_LARGE"
    assert resolve_scale_tier("FARMING_AREA_HA", farming_area_ha=35.0) == "MEDIUM_TO_LARGE"

    # EMPLOYEES_AND_DEPTS + IAF + initial + 2x surveillance + recertification
    iaf_bd = svc.calculate_certification_price(
        sales,
        CertificationPriceRequest(
            org_code="ISSQ",
            service_code="ISO-9001",
            scale_basis="EMPLOYEES_AND_DEPTS",
            employee_count=120,
            department_count=9,
            accreditation_mark="IAF",
            include_surveillance_2_years=True,
            include_recertification=True,
        ),
    )
    assert iaf_bd.scale_tier == "MEDIUM_TO_LARGE"
    assert iaf_bd.initial_audit_vnd == 30_000_000.0
    assert iaf_bd.surveillance_year1_vnd == 15_000_000.0
    assert iaf_bd.surveillance_year2_vnd == 15_000_000.0
    assert iaf_bd.recertification_vnd == 24_000_000.0
    assert iaf_bd.accreditation_fee_vnd == 3_000_000.0
    assert iaf_bd.subtotal_before_discount_vnd == 87_000_000.0
    assert iaf_bd.cost_breakdown is None

    # BOA & MINISTRY marks + FARMING_AREA_HA dual-scale
    boa_bd = svc.calculate_certification_price(
        sales,
        CertificationPriceRequest(
            org_code="ISSQ",
            service_code="ISO-9001",
            employee_count=25,
            department_count=3,
            accreditation_mark="BOA",
            include_surveillance_2_years=False,
            include_recertification=False,
        ),
    )
    assert boa_bd.scale_tier == "SMALL"
    assert boa_bd.surveillance_year1_vnd == 0.0
    assert boa_bd.accreditation_fee_vnd == 2_000_000.0
    assert boa_bd.subtotal_before_discount_vnd == 20_000_000.0

    ha_bd = svc.calculate_certification_price(
        sales,
        CertificationPriceRequest(
            org_code="ISSQ",
            service_code="VIETGAP",
            scale_basis="FARMING_AREA_HA",
            farming_area_ha=35.0,
            accreditation_mark="MINISTRY",
            include_surveillance_2_years=True,
        ),
    )
    assert ha_bd.scale_tier == "MEDIUM_TO_LARGE"
    assert ha_bd.accreditation_fee_vnd == 1_500_000.0
    assert ha_bd.subtotal_before_discount_vnd == 49_500_000.0


def test_service_training_and_consulting_calculations(tmp_path: Path) -> None:
    env = _setup_3org_env(tmp_path)
    svc: MultiOrgPricingService = env["svc"]
    sales: AuthPrincipal = env["sales"]

    ih = svc.calculate_training_price(
        sales,
        TrainingPriceRequest(org_code="ISSQ", delivery_mode="IN_HOUSE", billing_unit="DAY", training_days=3),
    )
    assert ih.service_code == "TRN-IH-DAY"
    assert ih.quantity == 3.0
    assert ih.base_sell_vnd == 18_000_000.0

    pub_min = svc.calculate_training_price(
        sales,
        TrainingPriceRequest(org_code="ISSQ", delivery_mode="PUBLIC", billing_unit="TRAINEE", trainee_count=2),
    )
    assert pub_min.service_code == "TRN-PUB-TRN"
    assert pub_min.quantity == 5.0
    assert pub_min.base_sell_vnd == 7_500_000.0
    assert pub_min.warnings_vi

    onl = svc.calculate_training_price(
        sales,
        TrainingPriceRequest(org_code="ISSQ", delivery_mode="ONLINE", billing_unit="TRAINEE", trainee_count=10),
    )
    assert onl.service_code == "TRN-ONL-TRN"
    assert onl.base_sell_vnd == 9_000_000.0

    for pkg, tier, expected_sell in (
        ("SINGLE_MS", "SMALL", 25_000_000.0),
        ("IMS", "MEDIUM_TO_LARGE", 45_000_000.0),
        ("LAB_17025", "LARGE", 65_000_000.0),
    ):
        bd = svc.calculate_consulting_price(
            sales,
            ConsultingPriceRequest(org_code="ISSQ", consulting_package=pkg, scale_tier=tier),
        )
        assert bd.service_code == f"CONS-{pkg}"
        assert bd.scale_tier == tier
        assert bd.base_sell_vnd == expected_sell
        assert bd.cost_breakdown is None


# ---------------------------------------------------------------------------
# 2. 3-Org Side-by-Side Comparison, FX, Persistence & >4 Org Validation
# ---------------------------------------------------------------------------


def _combo_lines() -> list[MultiOrgCompareLineRequest]:
    return [
        MultiOrgCompareLineRequest(activity_type="TESTING", test_parameter="Chì (Pb)", sample_count=2),
        MultiOrgCompareLineRequest(
            activity_type="CERTIFICATION",
            service_code="ISO-9001",
            employee_count=30,
            department_count=4,
            accreditation_mark="IAF",
            include_surveillance_2_years=True,
        ),
        MultiOrgCompareLineRequest(
            activity_type="TRAINING",
            delivery_mode="IN_HOUSE",
            billing_unit="DAY",
            training_days=2,
        ),
        MultiOrgCompareLineRequest(
            activity_type="CONSULTING",
            consulting_package="SINGLE_MS",
            scale_tier="SMALL",
        ),
    ]


def test_compare_3_orgs_combo_fx_persistence_and_max_4_orgs(tmp_path: Path) -> None:
    env = _setup_3org_env(tmp_path)
    svc: MultiOrgPricingService = env["svc"]
    db: DualDatabaseAdapter = env["db"]
    sales: AuthPrincipal = env["sales"]

    req = MultiOrgComparisonRequest(
        title_vi="Báo giá combo 4 hoạt động thủy sản",
        org_codes=["ISOCERT", "ISSQ", "LAB_C"],
        lines=_combo_lines(),
        display_currency="BOTH",
        requested_discount_pct=5.0,
        persist_quote=True,
        allow_network_fx=False,
    )
    resp = svc.compare_multi_org_quotes(sales, req)
    assert resp.status == "DRAFT"
    assert resp.requires_discount_approval is False
    assert resp.quote_id.startswith("MQT-")
    assert resp.quote_code.startswith("BG-")
    assert len(resp.options) == 3
    assert [o.rank_by_price for o in resp.options] == [1, 2, 3]
    assert float(resp.fx_rate["sell"]) > 0.0
    _assert_no_cost_exposure(resp.model_dump())

    by_org = {o.org_code: o for o in resp.options}
    assert by_org["LAB_C"].has_capability_gap is True
    assert by_org["ISSQ"].has_capability_gap is False
    assert resp.recommended_org_code == "ISSQ"
    assert by_org["LAB_C"].total_after_vat_vnd < by_org["ISSQ"].total_after_vat_vnd < by_org["ISOCERT"].total_after_vat_vnd
    assert by_org["ISSQ"].total_usd > 0.0

    q_count = int(db.fetchone("SELECT COUNT(*) FROM multi_org_quotes WHERE quote_id = ?", (resp.quote_id,))[0])
    qi_count = int(db.fetchone("SELECT COUNT(*) FROM multi_org_quote_items WHERE quote_id = ?", (resp.quote_id,))[0])
    assert q_count == 1
    assert qi_count == 12

    fetched = svc.get_quote(sales, resp.quote_id)
    assert fetched is not None and fetched["quote_id"] == resp.quote_id
    _assert_no_cost_exposure(fetched)

    md = svc.export_comparison_markdown(resp)
    assert resp.quote_code in md
    assert "ISSQ" in md and "ISOCERT" in md and "LAB_C" in md
    assert "cost" not in md.lower()

    with pytest.raises((ValidationError, ValueError)):
        MultiOrgComparisonRequest(
            org_codes=["ISOCERT", "ISSQ", "LAB_C", "ORG_4", "ORG_5"],
            lines=_combo_lines(),
        )


# ---------------------------------------------------------------------------
# 3. Discount Cap Lock (PENDING_DISCOUNT_APPROVAL) & Cost-Field Hiding
# ---------------------------------------------------------------------------


def test_discount_cap_lock_and_cost_hiding_service(tmp_path: Path) -> None:
    env = _setup_3org_env(tmp_path)
    svc: MultiOrgPricingService = env["svc"]
    db: DualDatabaseAdapter = env["db"]
    sales: AuthPrincipal = env["sales"]
    admin: AuthPrincipal = env["admin"]

    # Sales (cap 5%) requesting 12% -> PENDING_DISCOUNT_APPROVAL & clamped effective 5%
    bd = svc.calculate_testing_price(
        sales,
        TestingPriceRequest(org_code="ISSQ", test_parameter="Chì (Pb)", sample_count=1, discount_pct=12.0),
    )
    assert bd.status == "PENDING_DISCOUNT_APPROVAL"
    assert bd.requires_discount_approval is True
    assert bd.requested_discount_pct == 12.0
    assert bd.max_allowed_discount_pct == 5.0
    assert bd.effective_discount_pct == 5.0
    assert bd.cost_breakdown is None

    # Persisted comparison locks status = PENDING_DISCOUNT_APPROVAL
    comp_sales = svc.compare_multi_org_quotes(
        sales,
        MultiOrgComparisonRequest(
            title_vi="Báo giá vượt trần CK",
            org_codes=["ISSQ", "ISOCERT"],
            lines=_combo_lines()[:2],
            requested_discount_pct=12.0,
            persist_quote=True,
            allow_network_fx=False,
        ),
    )
    assert comp_sales.status == "PENDING_DISCOUNT_APPROVAL"
    assert comp_sales.requires_discount_approval is True
    row = db.fetchone("SELECT status FROM multi_org_quotes WHERE quote_id = ?", (comp_sales.quote_id,))
    assert row is not None and str(row[0]) == "PENDING_DISCOUNT_APPROVAL"
    _assert_no_cost_exposure(comp_sales.model_dump())

    # Catalog listing hides all cost fields for Sales, exposes them for Admin
    sales_cat = svc.list_pricing_catalog(sales, PricingLookupFilter(activity_type="CERTIFICATION"))
    _assert_no_cost_exposure(sales_cat)
    admin_cat = svc.list_pricing_catalog(admin, PricingLookupFilter(activity_type="CERTIFICATION"))
    assert any(it.get("cost_price", 0) > 0 for it in admin_cat["items"])

    comp_admin = svc.compare_multi_org_quotes(
        admin,
        MultiOrgComparisonRequest(
            org_codes=["ISSQ"],
            lines=_combo_lines()[:2],
            requested_discount_pct=12.0,
            persist_quote=False,
            allow_network_fx=False,
        ),
    )
    assert comp_admin.status == "DRAFT"
    assert comp_admin.options[0].total_cost_vnd is not None
    assert comp_admin.options[0].total_cost_vnd > 0.0

    # Strict service RBAC blocks
    with pytest.raises(PermissionError):
        svc.list_pricing_catalog(None)
    with pytest.raises(PermissionError):
        svc.list_pricing_catalog(env["sales_no_catalog"])
    with pytest.raises(PermissionError):
        svc.calculate_testing_price(env["sales_no_catalog"], TestingPriceRequest(org_code="ISSQ", test_parameter="Chì (Pb)"))
    with pytest.raises(PermissionError):
        svc.calculate_testing_price(env["no_sales"], TestingPriceRequest(org_code="ISSQ", test_parameter="Chì (Pb)"))


# ---------------------------------------------------------------------------
# 4. FastAPI `/api/v1/pricing/*` RBAC & Functional Tests
# ---------------------------------------------------------------------------


@pytest.fixture
def pricing_api_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    import api.main as api_main
    import api.pricing_routes as pricing_routes
    import src.core.user_auth as ua_mod
    import src.knowledge.persistent_store as ps_mod

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "pricing_api.db")
    ensure_registry_ready(db)
    auth_store = UserAuthStore(adapter=db)
    mem_store = PersistentWebMemoryStore(adapter=db)

    monkeypatch.setattr(ua_mod, "_STORE_SINGLETON", auth_store)
    monkeypatch.setattr(api_main, "get_user_auth_store", lambda: auth_store)
    monkeypatch.setattr(api_main, "get_web_memory_store", lambda: mem_store)
    monkeypatch.setattr(ps_mod, "get_web_memory_store", lambda: mem_store)
    if hasattr(pricing_routes, "get_pricing_db"):
        monkeypatch.setattr(pricing_routes, "get_pricing_db", lambda: db)
        api_main.app.dependency_overrides[pricing_routes.get_pricing_db] = lambda: db

    auth_store.create_user(username="adm_prc", password="pw-adm-12345", role="admin")
    auth_store.create_user(
        username="sales_prc",
        password="pw-sales-12345",
        role="member",
        permissions={
            "can_use_chat": True,
            "can_use_sales": True,
            "can_view_pricing_catalog": True,
            "can_use_delivery": False,
            "max_discount_pct": 5.0,
        },
    )
    auth_store.create_user(
        username="sales_nocat",
        password="pw-nocat-12345",
        role="member",
        permissions={
            "can_use_chat": True,
            "can_use_sales": True,
            "can_view_pricing_catalog": False,
            "can_use_delivery": False,
        },
    )
    auth_store.create_user(
        username="nosales_prc",
        password="pw-nosales-12345",
        role="member",
        permissions={
            "can_use_chat": True,
            "can_use_sales": False,
            "can_view_pricing_catalog": True,
            "can_use_delivery": True,
        },
    )

    secret = get_session_signing_secret(auth_store.db)
    principals = {
        "admin": auth_store.authenticate("adm_prc", "pw-adm-12345"),
        "sales": auth_store.authenticate("sales_prc", "pw-sales-12345"),
        "sales_nocat": auth_store.authenticate("sales_nocat", "pw-nocat-12345"),
        "nosales": auth_store.authenticate("nosales_prc", "pw-nosales-12345"),
    }
    headers = {
        k: {"Authorization": f"Bearer {issue_session_token(p, secret=secret)}"}
        for k, p in principals.items()
        if p is not None
    }
    cap_svc = CapabilityRegistryService(db)
    svc = MultiOrgPricingService(db)
    _seed_orgs_and_capabilities(db, cap_svc, principals["admin"])
    _seed_testing_and_cert_catalog(svc, principals["admin"])
    _seed_training_and_consulting_catalog(svc, principals["admin"])

    try:
        yield {"client": TestClient(api_main.app), "db": db, "svc": svc, "headers": headers}
    finally:
        api_main.app.dependency_overrides.clear()


def test_api_pricing_rbac_401_and_403_guards(pricing_api_env: dict[str, Any]) -> None:
    client: TestClient = pricing_api_env["client"]
    h = pricing_api_env["headers"]
    test_payload = {"org_code": "ISSQ", "test_parameter": "Chì (Pb)", "sample_count": 1}
    compare_payload = {
        "org_codes": ["ISSQ", "ISOCERT"],
        "lines": [{"activity_type": "TESTING", "test_parameter": "Chì (Pb)"}],
    }

    endpoints = [
        ("GET", "/api/v1/pricing/catalog", None),
        ("POST", "/api/v1/pricing/catalog", {"org_code": "ISSQ", "activity_type": "TESTING", "service_code": "X", "service_name_vi": "X"}),
        ("DELETE", "/api/v1/pricing/catalog/PRC-NONE", None),
        ("POST", "/api/v1/pricing/calculate/testing", test_payload),
        ("POST", "/api/v1/pricing/calculate/certification", {"org_code": "ISSQ", "service_code": "ISO-9001"}),
        ("POST", "/api/v1/pricing/calculate/training", {"org_code": "ISSQ"}),
        ("POST", "/api/v1/pricing/calculate/consulting", {"org_code": "ISSQ"}),
        ("POST", "/api/v1/pricing/compare", compare_payload),
        ("GET", "/api/v1/pricing/quotes", None),
        ("POST", "/api/v1/pricing/export", compare_payload),
    ]
    for method, path, body in endpoints:
        r_unauth = client.request(method, path, json=body) if body is not None else client.request(method, path)
        assert r_unauth.status_code == 401, f"{method} {path} returned {r_unauth.status_code}"

    for role_key in ("sales_nocat", "nosales"):
        for method, path, body in endpoints:
            r_deny = (
                client.request(method, path, json=body, headers=h[role_key])
                if body is not None
                else client.request(method, path, headers=h[role_key])
            )
            assert r_deny.status_code == 403, f"{role_key} {method} {path} returned {r_deny.status_code}"


def test_api_pricing_sales_vs_admin_rbac_and_export(pricing_api_env: dict[str, Any]) -> None:
    client: TestClient = pricing_api_env["client"]
    h = pricing_api_env["headers"]

    # Sales can read/calc/compare/export with ZERO cost fields, blocked on POST/DELETE catalog
    assert client.get("/api/v1/pricing/catalog?activity_type=TESTING", headers=h["sales"]).status_code == 200
    _assert_no_cost_exposure(client.get("/api/v1/pricing/catalog", headers=h["sales"]).json())

    for path, body in (
        ("/api/v1/pricing/calculate/testing", {"org_code": "ISSQ", "test_parameter": "Chì (Pb)", "sample_count": 2}),
        ("/api/v1/pricing/calculate/certification", {"org_code": "ISSQ", "service_code": "ISO-9001", "employee_count": 30}),
        ("/api/v1/pricing/calculate/training", {"org_code": "ISSQ", "delivery_mode": "IN_HOUSE", "billing_unit": "DAY"}),
        ("/api/v1/pricing/calculate/consulting", {"org_code": "ISSQ", "consulting_package": "SINGLE_MS"}),
    ):
        resp = client.post(path, json=body, headers=h["sales"])
        assert resp.status_code == 200, f"{path}: {resp.text}"
        _assert_no_cost_exposure(resp.json())

    comp_resp = client.post(
        "/api/v1/pricing/compare",
        json={
            "title_vi": "API Compare 3 Orgs",
            "org_codes": ["ISOCERT", "ISSQ", "LAB_C"],
            "lines": [{"activity_type": "TESTING", "test_parameter": "Chì (Pb)", "sample_count": 2}],
            "requested_discount_pct": 12.0,
            "persist_quote": True,
            "allow_network_fx": False,
        },
        headers=h["sales"],
    )
    assert comp_resp.status_code == 200
    comp_data = comp_resp.json()
    assert comp_data["status"] == "PENDING_DISCOUNT_APPROVAL"
    _assert_no_cost_exposure(comp_data)
    qid = comp_data["quote_id"]

    assert client.get("/api/v1/pricing/quotes", headers=h["sales"]).status_code == 200
    q_detail = client.get(f"/api/v1/pricing/quotes/{qid}", headers=h["sales"])
    assert q_detail.status_code == 200
    _assert_no_cost_exposure(q_detail.json())

    exp_resp = client.post(
        "/api/v1/pricing/export",
        json={
            "org_codes": ["ISSQ", "ISOCERT"],
            "lines": [{"activity_type": "TESTING", "test_parameter": "Chì (Pb)"}],
            "format": "markdown",
        },
        headers=h["sales"],
    )
    assert exp_resp.status_code == 200
    if "json" in exp_resp.headers.get("content-type", ""):
        _assert_no_cost_exposure(exp_resp.json())
    else:
        assert "ISSQ" in exp_resp.text and "cost" not in exp_resp.text.lower()

    assert client.post(
        "/api/v1/pricing/catalog",
        json={"org_code": "ISSQ", "activity_type": "TESTING", "service_code": "BLK", "service_name_vi": "Blocked", "sell_price": 1000},
        headers=h["sales"],
    ).status_code == 403
    assert client.delete("/api/v1/pricing/catalog/PRC-ANY", headers=h["sales"]).status_code == 403

    # Admin full CRUD 200 + cost fields visible
    adm_post = client.post(
        "/api/v1/pricing/catalog",
        json={
            "org_code": "ISSQ",
            "activity_type": "TESTING",
            "service_code": "AS-QCVN82",
            "service_name_vi": "Thử nghiệm Asen (As)",
            "cost_price": 500_000,
            "sell_price": 900_000,
        },
        headers=h["admin"],
    )
    assert adm_post.status_code in (200, 201)
    cid = adm_post.json()["catalog_item_id"]
    adm_cat = client.get("/api/v1/pricing/catalog?service_code=AS-QCVN82", headers=h["admin"])
    assert adm_cat.status_code == 200 and adm_cat.json()["items"][0]["cost_price"] == 500_000.0
    assert client.delete(f"/api/v1/pricing/catalog/{cid}", headers=h["admin"]).status_code == 200


# ---------------------------------------------------------------------------
# 5. Excel & YAML Importer Tests (dry-run, malformed, idempotent commit)
# ---------------------------------------------------------------------------


def _build_valid_pricing_xlsx(dest: Path) -> Path:
    wb = Workbook()
    ws_org = wb.active
    ws_org.title = "organizations"
    ws_org.append(["org_code", "org_name", "org_type", "is_priority", "priority_rank"])
    ws_org.append(["LAB_IMP_X", "Tổ chức Nhập Excel", "TESTING_LAB", False, 30])

    ws_prc = wb.create_sheet("pricing_catalog")
    ws_prc.append([
        "org_code", "activity_group", "service_code", "service_name_vi", "scale_tier",
        "unit_label", "base_currency", "cost_price", "sell_price", "vat_rate_percent", "max_discount_pct",
    ])
    for act, scode, sname, tier, unit, cost, sell in (
        ("TESTING", "IMP-TN-01", "Thử nghiệm Kim loại", "ALL", "Mẫu", 400_000, 800_000),
        ("CERTIFICATION", "IMP-CN-01", "Chứng nhận ISO 9001", "SMALL", "Gói", 9_000_000, 16_000_000),
        ("TRAINING", "IMP-DT-01", "Đào tạo Nhận thức", "ALL", "Ngày", 3_000_000, 5_500_000),
        ("CONSULTING", "IMP-TV-01", "Tư vấn ISO 9001", "SMALL", "Gói", 12_000_000, 22_000_000),
    ):
        ws_prc.append(["LAB_IMP_X", act, scode, sname, tier, unit, "VND", cost, sell, 5.0, 10.0])
    wb.save(dest)
    return dest


def _build_valid_pricing_yaml(dest: Path) -> Path:
    payload = {
        "organizations": [
            {"org_code": "LAB_IMP_Y", "org_name": "Tổ chức Nhập YAML", "org_type": "CERT_BODY", "is_priority": False, "priority_rank": 35}
        ],
        "items": [
            {"org_code": "LAB_IMP_Y", "activity_type": "TESTING", "service_code": "YML-TN-01", "service_name_vi": "Thử nghiệm Vi sinh", "scale_tier": "ALL", "cost_price": 300_000, "sell_price": 650_000},
            {"org_code": "LAB_IMP_Y", "activity_type": "CERTIFICATION", "service_code": "YML-CN-01", "service_name_vi": "Chứng nhận ISO 22000", "scale_tier": "SMALL", "cost_price": 10_000_000, "sell_price": 19_000_000},
            {"org_code": "LAB_IMP_Y", "activity_type": "TRAINING", "service_code": "YML-DT-01", "service_name_vi": "Đào tạo HACCP", "scale_tier": "ALL", "cost_price": 2_500_000, "sell_price": 5_000_000},
            {"org_code": "LAB_IMP_Y", "activity_type": "CONSULTING", "service_code": "YML-TV-01", "service_name_vi": "Tư vấn ISO 22000", "scale_tier": "SMALL", "cost_price": 13_000_000, "sell_price": 24_000_000},
        ],
    }
    dest.write_text(yaml.safe_dump(payload, allow_unicode=True, sort_keys=False), encoding="utf-8")
    return dest


def _build_malformed_pricing_xlsx(dest: Path) -> Path:
    wb = Workbook()
    ws = wb.active
    ws.title = "pricing_catalog"
    ws.append(["org_code", "activity_group", "service_code", "service_name_vi", "scale_tier", "sell_price"])
    ws.append(["ISSQ", "TESTING", "DUP-01", "Phép thử trùng 1", "ALL", 1_000_000])
    ws.append(["ISSQ", "TESTING", "DUP-01", "Phép thử trùng 2", "ALL", 1_200_000])
    ws.append(["ISSQ", "INVALID_ACT", "BAD-01", "Hoạt động sai", "ALL", -500])
    wb.save(dest)
    return dest


def test_importer_xlsx_yaml_dry_run_and_idempotent_commit(tmp_path: Path) -> None:
    from scripts.import_pricing_excel import import_pricing_file

    xlsx_ok = _build_valid_pricing_xlsx(tmp_path / "valid_pricing.xlsx")
    yaml_ok = _build_valid_pricing_yaml(tmp_path / "valid_pricing.yaml")
    xlsx_bad = _build_malformed_pricing_xlsx(tmp_path / "bad_pricing.xlsx")

    db = DualDatabaseAdapter(database_url="", sqlite_path=tmp_path / "importer_pricing.db")
    ensure_registry_ready(db)

    # Malformed / duplicate dry-run -> ok=False & ZERO writes
    bad_res = import_pricing_file(xlsx_bad, db=db, dry_run=True)
    assert bad_res["ok"] is False
    assert bad_res["dry_run"] is True
    assert len(bad_res["issues"]) >= 1
    assert int(db.fetchone("SELECT COUNT(*) FROM service_pricing_catalog")[0]) == 0

    # Valid xlsx & yaml dry-run -> ok=True & ZERO writes
    assert import_pricing_file(xlsx_ok, db=db, dry_run=True)["ok"] is True
    assert import_pricing_file(yaml_ok, db=db, dry_run=True)["ok"] is True
    assert int(db.fetchone("SELECT COUNT(*) FROM service_pricing_catalog")[0]) == 0

    # Valid commit xlsx + yaml, then re-run -> strictly idempotent (0 duplicates)
    res_x1 = import_pricing_file(xlsx_ok, db=db, dry_run=False)
    res_y1 = import_pricing_file(yaml_ok, db=db, dry_run=False)
    assert res_x1["ok"] is True and res_x1["items_imported"] == 4
    assert res_y1["ok"] is True and res_y1["items_imported"] == 4
    cnt_after_first = int(db.fetchone("SELECT COUNT(*) FROM service_pricing_catalog")[0])
    assert cnt_after_first == 8

    res_x2 = import_pricing_file(xlsx_ok, db=db, dry_run=False)
    res_y2 = import_pricing_file(yaml_ok, db=db, dry_run=False)
    assert res_x2["ok"] is True and res_y2["ok"] is True
    cnt_after_second = int(db.fetchone("SELECT COUNT(*) FROM service_pricing_catalog")[0])
    assert cnt_after_second == cnt_after_first


# ---------------------------------------------------------------------------
# 6. sales_iso_mcp Tools, Protocols, Schemas & YAML Parity Tests
# ---------------------------------------------------------------------------


def _assert_zero_rbac_schema_keys(tool_decls: list[dict[str, Any]]) -> None:
    for decl in tool_decls:
        schema = decl.get("inputSchema") or decl.get("parameters") or {}
        props = set((schema.get("properties") or {}).keys())
        leaked = props & RBAC_FORBIDDEN_SCHEMA_KEYS
        assert not leaked, f"Tool {decl.get('name')} leaked RBAC keys: {leaked}"


def test_sales_mcp_tools_schemas_executors_and_server_rbac(tmp_path: Path) -> None:
    from src.knowledge.rag_pipeline import init_rag_schema
    from src.sales.orchestrator import SalesAdvisorOrchestrator
    from src.sales.protocols import SalesMCPServer
    from src.tools.sales_chat_tools import (
        ALL_SALES_MCP_TOOL_DECLARATIONS,
        ALL_SALES_MCP_TOOL_NAMES,
        MULTI_ORG_PRICING_CAPABILITY_TOOL_NAMES,
        SALES_CHAT_TOOL_NAMES,
        execute_compare_multi_org_quotation,
        execute_lookup_multi_org_pricing,
        execute_search_org_capabilities,
    )

    env = _setup_3org_env(tmp_path, name="mcp_pricing.db")
    db: DualDatabaseAdapter = env["db"]
    init_rag_schema(db)
    sales: AuthPrincipal = env["sales"]
    sales_nocat: AuthPrincipal = env["sales_no_catalog"]

    # 1. Backward compatibility & zero RBAC schema leakage
    assert len(SALES_CHAT_TOOL_NAMES) == 5
    assert MULTI_ORG_PRICING_CAPABILITY_TOOL_NAMES == frozenset(
        {"lookup_multi_org_pricing", "compare_multi_org_quotation", "search_org_capabilities"}
    )
    assert ALL_SALES_MCP_TOOL_NAMES == SALES_CHAT_TOOL_NAMES | MULTI_ORG_PRICING_CAPABILITY_TOOL_NAMES
    _assert_zero_rbac_schema_keys(ALL_SALES_MCP_TOOL_DECLARATIONS)

    orch = SalesAdvisorOrchestrator(db=db, allow_network_fx=False, output_root=tmp_path / "mcp_out")
    server = SalesMCPServer(orch)
    server_tools = server.list_tools()
    _assert_zero_rbac_schema_keys(server_tools)
    assert MULTI_ORG_PRICING_CAPABILITY_TOOL_NAMES.issubset({t["name"] for t in server_tools})

    # 2. Direct executors & SalesMCPServer.call_tool(..., principal=...)
    lk = execute_lookup_multi_org_pricing(db, principal=sales, activity_type="TESTING", org_codes=["ISSQ"])
    assert lk["count"] >= 1
    _assert_no_cost_exposure(lk)

    cmp_exec = execute_compare_multi_org_quotation(
        db,
        principal=sales,
        org_codes=["ISOCERT", "ISSQ", "LAB_C"],
        lines=[{"activity_type": "TESTING", "test_parameter": "Chì (Pb)", "sample_count": 2}],
        requested_discount_pct=12.0,
    )
    assert cmp_exec["status"] == "PENDING_DISCOUNT_APPROVAL"
    _assert_no_cost_exposure(cmp_exec)

    cap_exec = execute_search_org_capabilities(db, principal=sales, org_code="ISSQ", test_parameter="Chì")
    assert cap_exec["total"] >= 1
    assert any(
        ISSQ_DRIVE_PDF_URL in (it.get("drive_web_link") or it.get("attachment_pdf_url") or "")
        for it in cap_exec["items"]
    )

    srv_lk = server.call_tool(
        "lookup_multi_org_pricing",
        {"activity_type": "TESTING", "org_codes": ["ISSQ"]},
        principal=sales,
    )
    assert srv_lk["count"] >= 1
    _assert_no_cost_exposure(srv_lk)

    srv_cmp = server.call_tool(
        "compare_multi_org_quotation",
        {
            "org_codes": ["ISSQ", "LAB_C"],
            "lines": [{"activity_type": "TESTING", "test_parameter": "Chì (Pb)", "sample_count": 1}],
        },
        principal=sales,
    )
    assert srv_cmp["recommended_org_code"] == "ISSQ"
    _assert_no_cost_exposure(srv_cmp)

    srv_cap = server.call_tool("search_org_capabilities", {"org_code": "ISSQ", "test_parameter": "Chì"}, principal=sales)
    assert srv_cap["total"] >= 1

    # 3. RBAC block when can_view_pricing_catalog=False
    with pytest.raises(PermissionError):
        execute_lookup_multi_org_pricing(db, principal=sales_nocat, activity_type="TESTING")
    with pytest.raises(PermissionError):
        server.call_tool("lookup_multi_org_pricing", {"activity_type": "TESTING"}, principal=sales_nocat)

    # 4. Legacy + new MCP resources & configs/mcp_servers.yaml parity
    res_uris = {r["uri"] for r in server.list_resources()}
    assert {"isocert://pricing/catalog", "pricing://multi-org/catalog", "capabilities://multi-org/registry"}.issubset(res_uris)
    legacy_cat = server.read_resource("isocert://pricing/catalog", principal=sales)
    assert legacy_cat["contents"][0]["uri"] == "isocert://pricing/catalog"
    new_cat = server.read_resource("pricing://multi-org/catalog", principal=sales)
    assert new_cat["contents"][0]["uri"] == "pricing://multi-org/catalog"
    new_cap = server.read_resource("capabilities://multi-org/registry", principal=sales)
    assert new_cap["contents"][0]["uri"] == "capabilities://multi-org/registry"

    mcp_cfg = yaml.safe_load((REPO_ROOT / "configs" / "mcp_servers.yaml").read_text(encoding="utf-8"))
    sales_mcp = mcp_cfg["servers"]["sales_iso_mcp"]["capabilities"]
    assert set(SALES_CHAT_TOOL_NAMES).issubset(set(sales_mcp["tools"]))
    assert MULTI_ORG_PRICING_CAPABILITY_TOOL_NAMES.issubset(set(sales_mcp["tools"]))
    assert "isocert://pricing/catalog" in sales_mcp["resources"]
    assert "pricing://multi-org/catalog" in sales_mcp["resources"]
    assert "capabilities://multi-org/registry" in sales_mcp["resources"]
