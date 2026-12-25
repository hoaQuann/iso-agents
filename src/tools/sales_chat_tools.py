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

from src.core.user_auth import ADMIN_PRINCIPAL, AuthPrincipal, normalize_permissions_for_role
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
