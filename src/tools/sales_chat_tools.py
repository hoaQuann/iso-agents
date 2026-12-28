"""5 Native Chat Tools for the ISO Sales Multi-Agent domain (SK-11 & MCP/A2A).

SECURITY INVARIANT:
- Tool parameter schemas exposed to the LLM NEVER include `owner_id`, `user_role`,
  `is_admin`, `owner_ids`, or `permissions`.
- Python executors inject `principal` / `db` strictly from server session state.
"""

from __future__ import annotations

import logging
import unicodedata
from typing import Any

from src.core.enterprise_rbac import can_access_capability_doc
from src.core.user_auth import ADMIN_PRINCIPAL, AuthPrincipal, normalize_permissions_for_role
from src.crm.capability_service import CapabilityRegistryService, CapabilitySearchQuery, ensure_registry_ready
from src.crm.pricing_service import (
    MultiOrgComparisonRequest,
    MultiOrgPricingService,
    PricingLookupFilter,
    VALID_DISPLAY_CURRENCIES,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.agents.intake_and_classifier import run_classifier_agent, run_intake_agent, run_product_code_agent
from src.sales.exchange_rate import format_vnd, get_vietcombank_usd_rate
from src.sales.hs_catalog_fts import search_hs_catalog
from src.sales.pricing_calculator import calculate_quotation
from src.sales.repository import SalesRepository
from src.sales.schemas import CustomerIntakeInput, SessionPricingConfig

logger = logging.getLogger("iso_agent.sales_chat_tools")

SALES_CHAT_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "scan_product_hs_and_industry_codes",
        "calculate_iso_quotation",
        "search_sales_hs_catalog",
        "get_vietcombank_usd_rate",
        "list_crm_companies",
    }
)

# `search_sales_hs_catalog` thuộc tầng Kiến thức Tổng quát (dùng chung cho Chuyên gia, Sales, Marketing).
SALES_ONLY_CHAT_TOOL_NAMES: frozenset[str] = SALES_CHAT_TOOL_NAMES - {"search_sales_hs_catalog"}

SALES_CHAT_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "scan_product_hs_and_industry_codes",
        "description": (
            "Quét mã HS Code (đối chiếu FTS5), mã ngành VSIC, IAF EA và nhóm ISO 22003 "
            "từ mô tả ngành nghề/sản phẩm của doanh nghiệp."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "business_description": {
                    "type": "string",
                    "description": "Mô tả ngành nghề, sản phẩm hoặc dịch vụ chính của khách hàng.",
                },
                "product_names_csv": {
                    "type": "string",
                    "description": "Danh sách tên sản phẩm bổ sung cách nhau bằng dấu phẩy (tùy chọn).",
                },
            },
            "required": ["business_description"],
        },
    },
    {
        "name": "calculate_iso_quotation",
        "description": (
            "Tính báo giá khung ISO/VietGAP/IMS theo bảng giá chính thức (`pricing_catalog.yaml`), "
            "hỗ trợ dual-scale (nhân sự hoặc diện tích Ha), đa địa điểm, dấu IAF, tư vấn Layout và trần chiết khấu RBAC."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "company_name": {"type": "string", "description": "Tên doanh nghiệp cần báo giá."},
                "business_description": {"type": "string", "description": "Phạm vi sản xuất/kinh doanh."},
                "employee_count": {"type": "integer", "description": "Số lượng nhân sự (mặc định 30)."},
                "department_count": {"type": "integer", "description": "Số phòng ban (mặc định 4)."},
                "farming_area_ha": {"type": "number", "description": "Diện tích vùng trồng (Ha) nếu là nông nghiệp."},
                "site_count": {"type": "integer", "description": "Số địa điểm đánh giá (mặc định 1)."},
                "standards_csv": {"type": "string", "description": "Danh sách tiêu chuẩn cách nhau bởi dấu phẩy (VD: 'ISO 9001:2015, ISO 14001:2015')."},
                "discount_pct": {"type": "number", "description": "Tỷ lệ chiết khấu đề xuất (%)."},
                "include_iaf": {"type": "boolean", "description": "Có kèm dấu công nhận IAF không."},
                "need_layout": {"type": "boolean", "description": "Có kèm tư vấn Layout xưởng/kho không."},
                "trainee_count": {"type": "integer", "description": "Số học viên cấp chứng chỉ nhận thức."},
            },
            "required": ["company_name"],
        },
    },
    {
        "name": "search_sales_hs_catalog",
        "description": "Tìm kiếm trực tiếp danh mục mã HS Code Việt Nam (`sales_hs_catalog_fts`, FTS5 Unicode).",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Từ khóa sản phẩm hoặc mã HS (VD: 'cà phê', '0902', 'nước yến')."},
                "top_k": {"type": "integer", "description": "Số kết quả tối đa (1..10, mặc định 5)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_vietcombank_usd_rate",
        "description": "Lấy tỷ giá bán USD/VND của Vietcombank (ưu tiên cache/tỷ giá an toàn offline) để quy đổi báo giá quốc tế.",
        "parameters": {
            "type": "object",
            "properties": {},
        },
    },
    {
        "name": "list_crm_companies",
        "description": "Liệt kê danh sách doanh nghiệp trong CRM Sales mà tài khoản hiện tại có quyền xem.",
        "parameters": {
            "type": "object",
            "properties": {
                "stage": {"type": "string", "description": "Lọc theo trạng thái (VD: 'DRAFT_DEMO', 'AGREED_FINAL', 'PROJECT_ACTIVE')."},
                "limit": {"type": "integer", "description": "Số lượng tối đa (mặc định 20)."},
            },
        },
    },
]


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


def _resolve_principal(
    principal: AuthPrincipal | None,
    user_role: str = "admin",
    owner_id: str = "",
    owner_ids: set[str] | None = None,
) -> AuthPrincipal:
    if isinstance(principal, AuthPrincipal):
        return principal
    role = "admin" if str(user_role or "admin").strip().lower() == "admin" else "member"
    if role == "admin" and owner_ids is None:
        return ADMIN_PRINCIPAL
    keys = frozenset(owner_ids) if owner_ids is not None else frozenset({owner_id or "member"})
    prim = owner_id or (sorted(keys)[0] if keys else "member")
    return AuthPrincipal(
        user_id=prim,
        username=prim,
        display_name=prim,
        role=role,
        telegram_user_id="",
        owner_keys=keys,
        primary_owner_id=prim,
        permissions=normalize_permissions_for_role(role, None),
    )


def execute_scan_product_hs_and_industry_codes(
    db: DualDatabaseAdapter,
    *,
    business_description: str,
    product_names_csv: str = "",
) -> dict[str, Any]:
    parts = [_nfc(business_description)]
    if product_names_csv:
        parts.extend(_nfc(x) for x in product_names_csv.split(",") if _nfc(x))
    res = run_product_code_agent(db, " ".join(p for p in parts if p))
    return {"ok": True, **res.model_dump()}


def execute_calculate_iso_quotation(
    *,
    principal: AuthPrincipal | None,
    company_name: str,
    business_description: str = "",
    employee_count: int = 30,
    department_count: int = 4,
    farming_area_ha: float = 0.0,
    site_count: int = 1,
    standards_csv: str = "ISO 9001:2015",
    discount_pct: float = 0.0,
    include_iaf: bool = True,
    need_layout: bool = False,
    trainee_count: int = 0,
    user_role: str = "admin",
    owner_id: str = "",
    owner_ids: set[str] | None = None,
) -> dict[str, Any]:
    eff_p = _resolve_principal(principal, user_role=user_role, owner_id=owner_id, owner_ids=owner_ids)
    stds = [_nfc(x) for x in (standards_csv or "ISO 9001:2015").split(",") if _nfc(x)]
    extra_sites = max(0, int(site_count or 1) - 1)
    from src.sales.schemas import AuditSiteRecord

    extras = [AuditSiteRecord(name=f"Site phụ {i + 2}", address="Việt Nam") for i in range(extra_sites)]
    intake = CustomerIntakeInput(
        company_name=_nfc(company_name) or "Khách hàng doanh nghiệp",
        business_scope=_nfc(business_description) or "Sản xuất kinh doanh theo yêu cầu",
        estimated_total_employees=max(1, int(employee_count or 30)),
        department_count=max(1, int(department_count or 4)),
        farming_area_ha=(float(farming_area_ha) if float(farming_area_ha or 0.0) > 0 else None),
        additional_audit_sites=extras,
        requested_standards=stds,
        include_iaf_mark=bool(include_iaf),
        include_layout_consulting=bool(need_layout),
        awareness_cert_trainees=max(0, int(trainee_count or 0)),
    )
    profile = run_intake_agent(intake)
    analysis = run_classifier_agent(profile)
    fx = get_vietcombank_usd_rate(allow_network=True, timeout_s=3.5)
    pricing_cfg = SessionPricingConfig(
        discount_pct=max(0.0, min(50.0, float(discount_pct or 0.0))),
        currency_mode="BOTH",
        include_iaf_mark=bool(include_iaf),
        include_layout_consulting=bool(need_layout),
        awareness_cert_trainees=max(0, int(trainee_count or 0)),
    )
    quote = calculate_quotation(profile, analysis, pricing_cfg, principal=eff_p, exchange_rate=fx)
    return {
        "ok": True,
        "company_name": profile.company_name,
        "scale_tier": analysis.scale.scale_tier.value,
        "scale_label_vi": analysis.scale.scale_label_vi,
        "scale_basis": analysis.scale.scale_basis,
        "industry_group": analysis.primary_group_name_vi,
        "requires_product_testing": analysis.requires_product_testing,
        "option_1_totals": quote.option_1_totals.model_dump(),
        "option_2_totals": quote.option_2_totals.model_dump(),
        "formatted_option_1_total": quote.option_1_totals.formatted_grand_total,
        "formatted_option_2_total": quote.option_2_totals.formatted_grand_total,
        "surveillance_year2_display": quote.surveillance_year2_display,
        "discount_policy": quote.discount_policy,
        "exchange_rate_sell": fx.sell,
        "assumptions_vi": quote.assumptions_vi,
    }


def execute_search_sales_hs_catalog(
    db: DualDatabaseAdapter,
    *,
    query: str,
    top_k: int = 5,
) -> dict[str, Any]:
    hits = search_hs_catalog(db, _nfc(query), top_k=max(1, min(10, int(top_k or 5))))
    return {"ok": True, "count": len(hits), "matches": hits}


def execute_get_vietcombank_usd_rate() -> dict[str, Any]:
    fx = get_vietcombank_usd_rate(allow_network=True, timeout_s=3.5)
    if hasattr(fx, "model_dump"):
        return {"ok": True, **fx.model_dump(), "sell_formatted_vnd": format_vnd(fx.sell)}
    return {
        "ok": True,
        "currency": getattr(fx, "currency", "USD"),
        "buy": getattr(fx, "buy", 0.0),
        "transfer": getattr(fx, "transfer", 0.0),
        "sell": getattr(fx, "sell", 0.0),
        "source": getattr(fx, "source", "FALLBACK_OFFLINE"),
        "vcb_updated_at": getattr(fx, "vcb_updated_at", ""),
    }


def execute_list_crm_companies(
    db: DualDatabaseAdapter,
    *,
    principal: AuthPrincipal | None,
    stage: str = "",
    limit: int = 20,
    user_role: str = "admin",
    owner_id: str = "",
    owner_ids: set[str] | None = None,
) -> dict[str, Any]:
    eff_p = _resolve_principal(principal, user_role=user_role, owner_id=owner_id, owner_ids=owner_ids)
    repo = SalesRepository(adapter=db)
    rows = repo.list_companies(eff_p, limit=max(1, min(100, int(limit or 20))))
    if stage and stage.strip():
        want = stage.strip().upper()
        rows = [r for r in rows if str(r.get("latest_stage") or "").upper() == want]
    return {"ok": True, "count": len(rows), "companies": rows}


MULTI_ORG_PRICING_CAPABILITY_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "lookup_multi_org_pricing",
        "compare_multi_org_quotation",
        "search_org_capabilities",
    }
)

MULTI_ORG_PRICING_CAPABILITY_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "lookup_multi_org_pricing",
        "description": (
            "Tra cứu bảng giá dịch vụ đa tổ chức (4 nhóm hoạt động: TESTING, CERTIFICATION, "
            "TRAINING, CONSULTING) kèm tỷ giá Vietcombank và kiểm tra năng lực thử nghiệm."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "activity_type": {
                    "type": "string",
                    "enum": ["TESTING", "CERTIFICATION", "TRAINING", "CONSULTING"],
                    "description": "Nhóm hoạt động dịch vụ (tùy chọn).",
                },
                "org_codes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Danh sách mã tổ chức cần lọc (VD: ['ISOCERT', 'ISSQ']).",
                },
                "service_code": {
                    "type": "string",
                    "description": "Mã dịch vụ cụ thể cần tra cứu (tùy chọn).",
                },
                "scale_tier": {
                    "type": "string",
                    "description": "Hạng quy mô (VD: SMALL, SMALL_TO_MEDIUM, MEDIUM_TO_LARGE, LARGE, ALL).",
                },
                "query": {
                    "type": "string",
                    "description": "Từ khóa tìm kiếm tên dịch vụ, mã dịch vụ hoặc ghi chú.",
                },
                "test_parameter": {
                    "type": "string",
                    "description": "Chỉ tiêu thử nghiệm cần lọc (đối với hoạt động TESTING).",
                },
                "limit": {
                    "type": "integer",
                    "description": "Số kết quả tối đa (1..500, mặc định 30).",
                },
            },
        },
    },
    {
        "name": "compare_multi_org_quotation",
        "description": (
            "So sánh báo giá song song giữa 1..4 tổ chức cho nhiều hạng mục (TESTING, CERTIFICATION, "
            "TRAINING, CONSULTING), tự động đối chiếu năng lực thử nghiệm, quy đổi USD Vietcombank "
            "và khóa PENDING_DISCOUNT_APPROVAL nếu chiết khấu vượt trần RBAC."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "org_codes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Danh sách 1 đến 4 mã tổ chức cần so sánh (VD: ['ISOCERT', 'ISSQ']).",
                },
                "lines": {
                    "type": "array",
                    "description": "Danh sách hạng mục dịch vụ cần báo giá và so sánh.",
                    "items": {
                        "type": "object",
                        "properties": {
                            "activity_type": {
                                "type": "string",
                                "enum": ["TESTING", "CERTIFICATION", "TRAINING", "CONSULTING"],
                                "description": "Nhóm hoạt động của hạng mục.",
                            },
                            "service_code": {"type": "string", "description": "Mã dịch vụ (tùy chọn)."},
                            "test_parameter": {"type": "string", "description": "Chỉ tiêu thử nghiệm (TESTING)."},
                            "test_method": {"type": "string", "description": "Phương pháp thử (TESTING)."},
                            "sample_matrix": {"type": "string", "description": "Nền mẫu thử nghiệm (TESTING)."},
                            "standard_code": {"type": "string", "description": "Mã tiêu chuẩn/QCVN."},
                            "sample_count": {"type": "integer", "description": "Số lượng mẫu (mặc định 1)."},
                            "is_express": {"type": "boolean", "description": "Thử nghiệm nhanh (TESTING)."},
                            "scale_basis": {"type": "string", "description": "EMPLOYEES_AND_DEPTS hoặc FARMING_AREA_HA."},
                            "employee_count": {"type": "integer", "description": "Số nhân sự (mặc định 30)."},
                            "department_count": {"type": "integer", "description": "Số phòng ban (mặc định 4)."},
                            "farming_area_ha": {"type": "number", "description": "Diện tích vùng trồng (Ha)."},
                            "scale_tier": {"type": "string", "description": "Hạng quy mô chỉ định (tùy chọn)."},
                            "accreditation_mark": {"type": "string", "description": "Dấu công nhận: IAF, BOA, MINISTRY, NONE."},
                            "include_surveillance_2_years": {"type": "boolean", "description": "Gồm giám sát 2 năm."},
                            "include_recertification": {"type": "boolean", "description": "Gồm tái chứng nhận."},
                            "delivery_mode": {"type": "string", "description": "IN_HOUSE, PUBLIC hoặc ONLINE (TRAINING)."},
                            "billing_unit": {"type": "string", "description": "DAY hoặc TRAINEE (TRAINING)."},
                            "training_days": {"type": "integer", "description": "Số ngày đào tạo."},
                            "trainee_count": {"type": "integer", "description": "Số học viên."},
                            "consulting_package": {"type": "string", "description": "SINGLE_MS, IMS, PRODUCTIVITY, TCCS, LAB_17025."},
                            "discount_pct": {"type": "number", "description": "Chiết khấu riêng cho dòng này (%)."},
                        },
                        "required": ["activity_type"],
                    },
                },
                "display_currency": {
                    "type": "string",
                    "enum": ["VND", "USD", "BOTH"],
                    "description": "Tiền tệ hiển thị (VND, USD hoặc BOTH).",
                },
                "requested_discount_pct": {
                    "type": "number",
                    "description": "Tỷ lệ chiết khấu đề xuất chung (%).",
                },
                "persist_quote": {
                    "type": "boolean",
                    "description": "Có lưu bản ghi so sánh vào multi_org_quotes không (mặc định false).",
                },
                "title_vi": {
                    "type": "string",
                    "description": "Tiêu đề bảng so sánh báo giá (tùy chọn).",
                },
            },
            "required": ["org_codes", "lines"],
        },
    },
    {
        "name": "search_org_capabilities",
        "description": (
            "Tra cứu năng lực chứng nhận, thử nghiệm, giám định, kiểm định, đào tạo, tư vấn của các tổ chức "
            "(FTS5 + lọc đa chiều), trả về phạm vi năng lực, số quyết định/GCN, trạng thái hiệu lực và link PDF Google Drive."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Từ khóa năng lực, tên sản phẩm hoặc phép thử."},
                "org_code": {"type": "string", "description": "Mã tổ chức (VD: ISSQ, ISOCERT)."},
                "group_code": {"type": "string", "description": "Mã nhóm năng lực (CN, CNPH, TN, GĐ, KĐ, ĐT, TV, HG)."},
                "standard_code": {"type": "string", "description": "Mã tiêu chuẩn / quy chuẩn (TCVN, QCVN, ISO)."},
                "test_parameter": {"type": "string", "description": "Chỉ tiêu / phép thử cụ thể."},
                "iaf_code": {"type": "string", "description": "Mã IAF/EA Code."},
                "hs_code": {"type": "string", "description": "Mã HS Code gợi ý."},
                "only_active": {"type": "boolean", "description": "Chỉ lấy năng lực đang còn hiệu lực (mặc định true)."},
                "limit": {"type": "integer", "description": "Số kết quả tối đa (1..200, mặc định 30)."},
            },
        },
    },
]

ALL_SALES_MCP_TOOL_NAMES: frozenset[str] = (
    SALES_CHAT_TOOL_NAMES | MULTI_ORG_PRICING_CAPABILITY_TOOL_NAMES
)

ALL_SALES_MCP_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    *SALES_CHAT_TOOL_DECLARATIONS,
    *MULTI_ORG_PRICING_CAPABILITY_TOOL_DECLARATIONS,
]

MULTI_ORG_MCP_RESOURCE_URIS: tuple[str, ...] = (
    "pricing://multi-org/catalog",
    "capabilities://multi-org/registry",
)


def _require_auth_principal(principal: AuthPrincipal | None, action_label: str) -> AuthPrincipal:
    """Enforce fail-closed authentication for multi-org pricing and capability tools."""
    if not isinstance(principal, AuthPrincipal):
        raise PermissionError(f"Từ chối {action_label}: thiếu thông tin xác thực.")
    return principal


def _normalize_org_code_list(raw: Any) -> list[str]:
    """Normalize an optional list or CSV string of organization codes."""
    if raw is None:
        return []
    if isinstance(raw, str):
        return [_nfc(x).upper() for x in raw.split(",") if _nfc(x)]
    return [_nfc(x).upper() for x in raw if _nfc(x)]


def _normalize_compare_lines(lines: Any) -> list[dict[str, Any]]:
    """Normalize comparison line dicts for MultiOrgComparisonRequest validation."""
    if not isinstance(lines, list):
        raise ValueError("lines phải là danh sách hạng mục dịch vụ.")
    normalized: list[dict[str, Any]] = []
    for raw_line in lines:
        if hasattr(raw_line, "model_dump"):
            item = dict(raw_line.model_dump())
        elif isinstance(raw_line, dict):
            item = dict(raw_line)
        else:
            raise ValueError("Mỗi phần tử trong lines phải là object hợp lệ.")
        if "activity_type" in item and item["activity_type"] is not None:
            item["activity_type"] = _nfc(item["activity_type"]).upper()
        normalized.append(item)
    return normalized


def _assert_capability_read_access(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal,
    registry: CapabilityRegistryService,
) -> None:
    """Ensure principal has sales/delivery capability access or an explicit CAPABILITY_DOC grant."""
    if principal.is_admin:
        return
    if principal.permissions.can_use_sales or principal.permissions.can_use_delivery:
        return
    if can_access_capability_doc(principal, {"cert_id": "*", "publish_status": "PUBLISHED"}, db):
        return
    if registry.list_certificates(principal, only_active=False):
        return
    raise PermissionError("Tài khoản không có quyền tra cứu năng lực tổ chức.")


def execute_lookup_multi_org_pricing(
    db: DualDatabaseAdapter,
    *,
    principal: AuthPrincipal | None,
    activity_type: str = "",
    org_codes: list[str] | None = None,
    service_code: str = "",
    scale_tier: str = "",
    query: str = "",
    test_parameter: str = "",
    limit: int = 30,
) -> dict[str, Any]:
    """Lookup multi-org service pricing catalog with fail-closed RBAC and FX conversion."""
    eff_p = _require_auth_principal(principal, "truy cập bảng giá đa tổ chức")
    filt = PricingLookupFilter(
        activity_type=_nfc(activity_type).upper(),
        org_codes=_normalize_org_code_list(org_codes),
        service_code=_nfc(service_code).upper(),
        scale_tier=_nfc(scale_tier).upper(),
        query=_nfc(query),
        test_parameter=_nfc(test_parameter),
        limit=max(1, min(500, int(limit or 30))),
    )
    res = MultiOrgPricingService(db).list_pricing_catalog(eff_p, filt, allow_network_fx=False)
    return {"ok": True, **res}


def execute_compare_multi_org_quotation(
    db: DualDatabaseAdapter,
    *,
    principal: AuthPrincipal | None,
    org_codes: list[str],
    lines: list[dict[str, Any]],
    display_currency: str = "BOTH",
    requested_discount_pct: float = 0.0,
    persist_quote: bool = False,
    title_vi: str = "",
) -> dict[str, Any]:
    """Compare multi-org quotations across 1..4 organizations with RBAC and cap locking."""
    eff_p = _require_auth_principal(principal, "so sánh báo giá đa tổ chức")
    curr = _nfc(display_currency or "BOTH").upper() or "BOTH"
    if curr not in VALID_DISPLAY_CURRENCIES:
        raise ValueError(f"display_currency không hợp lệ: {display_currency!r}")
    req = MultiOrgComparisonRequest.model_validate(
        {
            "title_vi": _nfc(title_vi),
            "org_codes": _normalize_org_code_list(org_codes),
            "lines": _normalize_compare_lines(lines),
            "display_currency": curr,
            "requested_discount_pct": float(0.0 if requested_discount_pct is None else requested_discount_pct),
            "persist_quote": bool(persist_quote),
            "allow_network_fx": False,
        }
    )
    res = MultiOrgPricingService(db).compare_multi_org_quotes(eff_p, req)
    return {
        "ok": True,
        **res.model_dump(),
        "comparison_markdown": MultiOrgPricingService.export_comparison_markdown(res),
    }


def execute_search_org_capabilities(
    db: DualDatabaseAdapter,
    *,
    principal: AuthPrincipal | None,
    query: str = "",
    org_code: str = "",
    group_code: str = "",
    standard_code: str = "",
    test_parameter: str = "",
    iaf_code: str = "",
    hs_code: str = "",
    only_active: bool = True,
    limit: int = 30,
) -> dict[str, Any]:
    """Search multi-org accredited capabilities, cert numbers, validity, and Drive PDF links."""
    eff_p = _require_auth_principal(principal, "tra cứu năng lực tổ chức")
    ensure_registry_ready(db)
    registry = CapabilityRegistryService(db)
    _assert_capability_read_access(db, eff_p, registry)
    q_obj = CapabilitySearchQuery(
        query=_nfc(query),
        org_code=_nfc(org_code).upper(),
        group_code=_nfc(group_code).upper(),
        standard_code=_nfc(standard_code),
        test_parameter=_nfc(test_parameter),
        iaf_code=_nfc(iaf_code),
        hs_code=_nfc(hs_code),
        only_active=bool(only_active),
        limit=max(1, min(200, int(limit or 30))),
    )
    res = registry.search_capabilities(eff_p, q_obj)
    return {"ok": True, "count": len(res.items), **res.model_dump()}


def _arg_str(args: dict[str, Any], key: str, default: str = "") -> str:
    val = args.get(key)
    return str(val) if val is not None else default


def _arg_int(args: dict[str, Any], key: str, default: int) -> int:
    val = args.get(key)
    return int(val) if val is not None else default


def _arg_float(args: dict[str, Any], key: str, default: float) -> float:
    val = args.get(key)
    return float(val) if val is not None else default


def _arg_bool(args: dict[str, Any], key: str, default: bool) -> bool:
    val = args.get(key)
    return bool(val) if val is not None else default


def dispatch_sales_mcp_tool(
    db: DualDatabaseAdapter,
    name: str,
    arguments: dict[str, Any],
    *,
    principal: AuthPrincipal,
) -> dict[str, Any]:
    """Dispatch multi-org pricing and capability MCP tool calls with fail-closed RBAC."""
    eff_p = _require_auth_principal(principal, f"thực thi MCP tool {name}")
    args = dict(arguments or {})
    if name == "lookup_multi_org_pricing":
        return execute_lookup_multi_org_pricing(
            db,
            principal=eff_p,
            activity_type=_arg_str(args, "activity_type"),
            org_codes=args.get("org_codes"),
            service_code=_arg_str(args, "service_code"),
            scale_tier=_arg_str(args, "scale_tier"),
            query=_arg_str(args, "query"),
            test_parameter=_arg_str(args, "test_parameter"),
            limit=_arg_int(args, "limit", 30),
        )
    if name == "compare_multi_org_quotation":
        return execute_compare_multi_org_quotation(
            db,
            principal=eff_p,
            org_codes=args.get("org_codes") or [],
            lines=args.get("lines") or [],
            display_currency=_arg_str(args, "display_currency", "BOTH"),
            requested_discount_pct=_arg_float(args, "requested_discount_pct", 0.0),
            persist_quote=_arg_bool(args, "persist_quote", False),
            title_vi=_arg_str(args, "title_vi"),
        )
    if name == "search_org_capabilities":
        return execute_search_org_capabilities(
            db,
            principal=eff_p,
            query=_arg_str(args, "query"),
            org_code=_arg_str(args, "org_code"),
            group_code=_arg_str(args, "group_code"),
            standard_code=_arg_str(args, "standard_code"),
            test_parameter=_arg_str(args, "test_parameter"),
            iaf_code=_arg_str(args, "iaf_code"),
            hs_code=_arg_str(args, "hs_code"),
            only_active=_arg_bool(args, "only_active", True),
            limit=_arg_int(args, "limit", 30),
        )
    raise KeyError(f"Không tìm thấy multi-org MCP tool: {name}")


def read_sales_mcp_resource(
    db: DualDatabaseAdapter,
    uri: str,
    *,
    principal: AuthPrincipal,
) -> dict[str, Any]:
    """Read multi-org pricing or capability registry MCP resource with fail-closed RBAC."""
    eff_p = _require_auth_principal(principal, f"đọc MCP resource {uri}")
    if uri == "pricing://multi-org/catalog":
        svc = MultiOrgPricingService(db)
        catalog = svc.list_pricing_catalog(eff_p, PricingLookupFilter(limit=200), allow_network_fx=False)
        orgs = [o.model_dump() for o in svc.capability_registry.list_organizations(active_only=True)]
        return {"uri": uri, "organizations": orgs, **catalog}
    if uri == "capabilities://multi-org/registry":
        ensure_registry_ready(db)
        registry = CapabilityRegistryService(db)
        _assert_capability_read_access(db, eff_p, registry)
        orgs = [o.model_dump() for o in registry.list_organizations(active_only=True)]
        groups = [g.model_dump() for g in registry.list_capability_groups()]
        certs = [c.model_dump() for c in registry.list_certificates(eff_p, only_active=False)]
        caps = registry.search_capabilities(eff_p, CapabilitySearchQuery(only_active=False, limit=200)).model_dump()
        return {"uri": uri, "organizations": orgs, "groups": groups, "certificates": certs, "capabilities": caps}
    raise KeyError(f"Không tìm thấy multi-org MCP resource: {uri}")
