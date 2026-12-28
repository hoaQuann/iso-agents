"""Pydantic v2 schemas for the ISO Sales Multi-Agent domain.

SK-20 SAFE: ZERO min_length/max_length/min_items/max_items on nested list[...] fields.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
import re
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator


class ScaleTier(str, Enum):
    SMALL = "SMALL"
    SMALL_TO_MEDIUM = "SMALL_TO_MEDIUM"
    MEDIUM_TO_LARGE = "MEDIUM_TO_LARGE"
    LARGE = "LARGE"


class DeploymentOption(str, Enum):
    OPTION_1_INTENSIVE = "OPTION_1_INTENSIVE"
    OPTION_2_BASIC = "OPTION_2_BASIC"
    COMPARE_BOTH = "COMPARE_BOTH"


class StandardPriority(str, Enum):
    CORE = "CORE"
    RECOMMENDED = "RECOMMENDED"
    ADVANCED = "ADVANCED"
    OPTIONAL = "OPTIONAL"


class DealLifecycleStage(str, Enum):
    DRAFT_DEMO = "DRAFT_DEMO"
    REFINING = "REFINING"
    PENDING_DISCOUNT_APPROVAL = "PENDING_DISCOUNT_APPROVAL"
    AGREED_FINAL = "AGREED_FINAL"
    CONTRACTED = "CONTRACTED"
    PROJECT_ACTIVE = "PROJECT_ACTIVE"
    HANDED_OFF_TO_DELIVERY = "HANDED_OFF_TO_DELIVERY"
    COMPLETED = "COMPLETED"


class SalesRepresentative(BaseModel):
    full_name: str = Field(default="Hoàng Phương Quân")
    phone: str = Field(default="(+84)39 550 2249")
    email: str = Field(default="quanhp@isocert.org.vn")
    department: str = Field(default="Chuyên viên Phát triển Đối tác và Kinh doanh")


class AuditSiteRecord(BaseModel):
    name: str = ""
    address: str = ""
    site_type: Literal["HQ", "FACTORY", "ADDITIONAL"] = "ADDITIONAL"
    has_legal_proof: bool = True
    legal_proof_note: str = ""
    is_audit_site: bool = True
    same_as_hq: bool = False


class CustomerIntakeInput(BaseModel):
    company_name: str | None = None
    tax_code: str | None = None
    legal_entity_type: str | None = None
    headquarters_address: str | None = None
    hq_is_audit_site: bool = True
    factory_address: str | None = None
    factory_is_audit_site: bool = True
    factory_has_legal_proof: bool = True
    factory_legal_proof_note: str = ""
    additional_audit_sites: list[AuditSiteRecord] = Field(default_factory=list)
    business_scope: str | None = None
    official_employees: int | None = None
    contract_employees: int | None = None
    estimated_total_employees: int | None = None
    department_count: int | None = None
    department_details: str | None = None
    farming_area_ha: float | None = None
    awareness_cert_trainees: int = 0
    internal_audit_cert_trainees: int = 0
    requested_standards: list[str] = Field(default_factory=list)
    include_iaf_mark: bool = False
    include_layout_consulting: bool = False
    layout_facility_count: int = 1
    raw_sales_message: str | None = None
    sales_rep: SalesRepresentative = Field(default_factory=SalesRepresentative)
    selected_option: DeploymentOption = DeploymentOption.COMPARE_BOTH
    display_currency: Literal["VND", "USD", "BOTH"] = "VND"
    ocop_product_count: int = 0
    tccs_product_count: int = 0
    conformity_product_groups: int = 0
    ocr_source_file: str = ""
    provider_org_code: str = "ISOCERT"
    provider_org_name: str = ""
    is_joint_venture: bool = False
    partner_org_code: str = ""
    partner_org_name: str = ""
    selected_package_codes: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce_legacy_intake_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if out.get("official_employees") is None and out.get("employee_official") is not None:
            out["official_employees"] = out["employee_official"]
        if out.get("contract_employees") is None and out.get("employee_contract") is not None:
            out["contract_employees"] = out["employee_contract"]
        if out.get("estimated_total_employees") is None and out.get("employee_count") is not None:
            out["estimated_total_employees"] = out["employee_count"]
        if out.get("business_scope") is None and out.get("business_description") is not None:
            out["business_scope"] = out["business_description"]
        return out


class OCRBusinessLicenseResult(BaseModel):
    company_name: str | None = Field(default=None, description="Tên đầy đủ Doanh nghiệp / HTX / Nông hộ")
    tax_code: str | None = Field(default=None, description="Mã số thuế / Mã số doanh nghiệp / Số GCN")
    legal_entity_type: str | None = Field(default=None, description="Loại hình tổ chức")
    headquarters_address: str | None = Field(default=None, description="Địa chỉ trụ sở chính trên GPKD")
    business_scope: str | None = Field(default=None, description="Ngành nghề kinh doanh chính trên GPKD")
    legal_representative: str | None = Field(default=None, description="Người đại diện theo pháp luật (nếu có)")
    confidence_note: str = Field(default="", description="Ghi chú chất lượng ảnh scan hoặc mục cần xác nhận lại")


class NormalizedCustomerProfile(BaseModel):
    company_name: str
    tax_code: str = ""
    legal_entity_type: str = "Doanh nghiệp"
    headquarters_address: str = ""
    hq_is_audit_site: bool = True
    factory_address: str = ""
    factory_same_as_hq: bool = False
    factory_is_audit_site: bool = True
    factory_has_legal_proof: bool = True
    factory_legal_proof_note: str = ""
    audit_sites: list[AuditSiteRecord] = Field(default_factory=list)
    audit_sites_count: int = 1
    business_scope: str = ""
    official_employees: int | None = None
    contract_employees: int | None = None
    total_employees: int = 15
    employees_note: str = ""
    department_count: int = 3
    department_details: str = ""
    farming_area_ha: float | None = None
    awareness_cert_trainees: int = 0
    internal_audit_cert_trainees: int = 0
    requested_standards: list[str] = Field(default_factory=list)
    include_iaf_mark: bool = False
    include_layout_consulting: bool = False
    layout_facility_count: int = 1
    sales_rep: SalesRepresentative = Field(default_factory=SalesRepresentative)
    missing_fields: list[str] = Field(default_factory=list)
    follow_up_questions_for_sales: list[str] = Field(default_factory=list)
    audit_sites_summary: list[str] = Field(default_factory=list)
    factory_legal_proof_warning: str = ""
    ocr_source_file: str = ""
    ocop_product_count: int = 0
    tccs_product_count: int = 0
    conformity_product_groups: int = 0
    provider_org_code: str = "ISOCERT"
    provider_org_name: str = ""
    is_joint_venture: bool = False
    partner_org_code: str = ""
    partner_org_name: str = ""
    selected_package_codes: list[str] = Field(default_factory=list)


class RecommendedStandard(BaseModel):
    code: str
    name: str
    origin: Literal["UNIVERSAL", "INDUSTRY_SPECIFIC"] = "INDUSTRY_SPECIFIC"
    priority: StandardPriority = StandardPriority.CORE
    rationale: str = ""
    requires_product_testing: bool = False


class ScaleClassification(BaseModel):
    scale_tier: ScaleTier
    scale_label_vi: str = ""
    scale_basis: Literal["EMPLOYEES_AND_DEPTS", "FARMING_AREA_HA"] = "EMPLOYEES_AND_DEPTS"
    rationale_vi: str = ""
    detected_org_signals: list[str] = Field(default_factory=list)
    recommended_option: DeploymentOption = DeploymentOption.COMPARE_BOTH
    alternative_option: DeploymentOption | None = None
    recommended_duration_weeks: int = 16
    ban_iso_structure: dict[str, Any] = Field(default_factory=dict)
    farming_area_ha: float | None = None
    confidence: float = 0.9

    @model_validator(mode="before")
    @classmethod
    def _coerce_legacy_scale_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if out.get("scale_basis") == "EMPLOYEES_AND_ORG":
            out["scale_basis"] = "EMPLOYEES_AND_DEPTS"
        if not out.get("scale_label_vi") and out.get("scale_name"):
            out["scale_label_vi"] = str(out["scale_name"])
        if not out.get("rationale_vi") and out.get("rationale") is not None:
            rat = out["rationale"]
            out["rationale_vi"] = "; ".join(str(x) for x in rat) if isinstance(rat, list) else str(rat)
        dur = out.get("recommended_duration_weeks")
        if isinstance(dur, str):
            nums = [int(n) for n in re.findall(r"\d+", dur)]
            out["recommended_duration_weeks"] = nums[-1] if nums else 16
        ban = out.get("ban_iso_structure")
        if isinstance(ban, str):
            out["ban_iso_structure"] = {"summary": ban}
        return out

    @property
    def rationale(self) -> str:
        return self.rationale_vi

    @property
    def scale_name(self) -> str:
        return self.scale_label_vi


class IndustryAnalysis(BaseModel):
    scale: ScaleClassification
    primary_group_key: str
    primary_group_name_vi: str
    requires_product_testing: bool = False
    testing_alert_vi: str = ""
    recommended_standards: list[str] = Field(default_factory=list)
    combo_code: str = "COMBO_NONE"
    notes_vi: list[str] = Field(default_factory=list)
    recommended_standard_details: list[RecommendedStandard] = Field(default_factory=list)
    legal_context: str = ""
    expected_documents: list[str] = Field(default_factory=list)
    participating_departments: list[str] = Field(default_factory=list)
    matched_industries: list[str] = Field(default_factory=list)
    primary_industry_id: str = ""
    universal_standards: list[RecommendedStandard] = Field(default_factory=list)
    industry_specific_standards: list[RecommendedStandard] = Field(default_factory=list)

    @property
    def primary_industry_name(self) -> str:
        return self.primary_group_name_vi

    @property
    def product_testing_warning(self) -> str:
        return self.testing_alert_vi

    @property
    def recommended_bundle(self) -> list[str]:
        return self.recommended_standards

    @property
    def sales_advisory_notes(self) -> list[str]:
        return self.notes_vi


ClassificationAndRecommendation = IndustryAnalysis


class ProductCodeItem(BaseModel):
    product_or_service: str = ""
    product_name: str = ""
    hs_code: str = ""
    hs_chapter_note: str = ""
    vsic_code: str = ""
    iaf_ea_code: str = ""
    food_chain_category: str = ""
    iso_applicability: str = ""
    testing_or_conformity_note: str = ""
    regulatory_note: str = ""
    source: str = "catalog"

    @model_validator(mode="before")
    @classmethod
    def _sync_product_item_fields(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if not out.get("product_or_service") and out.get("product_name"):
            out["product_or_service"] = out["product_name"]
        elif not out.get("product_name") and out.get("product_or_service"):
            out["product_name"] = out["product_or_service"]
        if not out.get("testing_or_conformity_note") and out.get("regulatory_note"):
            out["testing_or_conformity_note"] = out["regulatory_note"]
        elif not out.get("regulatory_note") and out.get("testing_or_conformity_note"):
            out["regulatory_note"] = out["testing_or_conformity_note"]
        return out


class ProductCodeScanResult(BaseModel):
    business_scope: str = ""
    primary_hs_codes: list[str] = Field(default_factory=list)
    primary_vsic_codes: list[str] = Field(default_factory=list)
    primary_iaf_ea_codes: list[str] = Field(default_factory=list)
    iso22003_categories: list[str] = Field(default_factory=list)
    hs_matches: list[dict[str, Any]] = Field(default_factory=list)
    confidence_note_vi: str = ""
    items: list[ProductCodeItem] = Field(default_factory=list)
    rag_references: list[str] = Field(default_factory=list)
    notes: str = ""
    source: str = "RULE_BASED_CATALOG"
    model_used: str = ""
    disclaimer: str = (
        "Mã HS Code, Mã ngành VSIC và Mã IAF/EA được AI tự động phân tích để tham khảo tư vấn, "
        "đối chiếu phạm vi chứng nhận/công nhận IAF; cần kiểm tra lại theo Biểu thuế XNK & Giấy ĐKKD khi lập hồ sơ chính thức."
    )

    @model_validator(mode="before")
    @classmethod
    def _coerce_scope_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("business_scope") and data.get("input_scope"):
            out = dict(data)
            out["business_scope"] = out["input_scope"]
            return out
        return data

    @property
    def detected_hs_codes(self) -> list[str]:
        return self.primary_hs_codes

    @property
    def detected_vsic_codes(self) -> list[str]:
        return self.primary_vsic_codes

    @property
    def iaf_ea_codes(self) -> list[str]:
        return self.primary_iaf_ea_codes

    @property
    def input_scope(self) -> str:
        return self.business_scope

    @property
    def primary_food_chain_categories(self) -> list[str]:
        return self.iso22003_categories


ProductCodeAnalysis = ProductCodeScanResult


class ProductCodeLookupRequest(BaseModel):
    business_scope: str
    standards: list[str] = Field(default_factory=list)
    llm_provider_override: Literal["gemini", "openai", "ollama", "mock"] | None = None


class QuotationLineItem(BaseModel):
    service_key: str = ""
    service_name: str = ""
    category: str = "GENERAL"
    mandays: float = 0.0
    unit_price: int = 0
    quantity: float = 1.0
    line_total: int = 0
    notes: str = ""
    stt: int = 0
    unit: str = ""
    amount_display: str = ""

    @model_validator(mode="before")
    @classmethod
    def _coerce_description_alias(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("service_name") and data.get("description"):
            out = dict(data)
            out["service_name"] = out["description"]
            return out
        return data

    @property
    def description(self) -> str:
        return self.service_name


class QuotationOptionTotals(BaseModel):
    option_name: str = ""
    subtotal_vnd: int = 0
    discount_pct: float = 0.0
    discount_amount_vnd: int = 0
    total_before_vat_vnd: int = 0
    vat_amount_vnd: int = 0
    grand_total_vnd: int = 0
    annual_surveillance_vnd: int = 0
    grand_total_usd: float = 0.0
    implementation_subtotal_vnd: int = 0
    system_standardization_vnd: int = 0
    certification_vnd: int = 0
    iaf_mark_vnd: int = 0
    surveillance_year2_vnd: int = 0
    surveillance_year3_vnd: int = 0
    total_mandays: float = 0.0
    unit_manday_price_vnd: int = 6_000_000
    tccs_total_vnd: int = 0
    conformity_total_vnd: int = 0
    ocop_total_vnd: int = 0
    layout_consulting_vnd: int = 0
    multi_site_cert_surcharge_vnd: int = 0
    multi_site_surv_surcharge_vnd: int = 0
    awareness_cert_trainee_fee_vnd: int = 0
    internal_audit_cert_trainee_fee_vnd: int = 0
    combo_discount_vnd: int = 0
    extra_discount_vnd: int = 0
    combo_code: str = "COMBO_NONE"
    combo_name: str = ""
    combo_discount_percent: float = 0.0
    iaf_mark_eligible: bool = True
    iaf_mark_note: str = ""
    formatted_grand_total: str = ""

    @property
    def discount_vnd(self) -> int:
        return self.discount_amount_vnd

    @property
    def vat_vnd(self) -> int:
        return self.vat_amount_vnd

    @property
    def subtotal_year1(self) -> int:
        return self.subtotal_vnd

    @property
    def extra_discount_percent(self) -> float:
        return self.discount_pct

    @property
    def total_discount_amount(self) -> int:
        return self.discount_amount_vnd

    @property
    def after_discount_year1(self) -> int:
        return self.total_before_vat_vnd

    @property
    def vat_amount(self) -> int:
        return self.vat_amount_vnd

    @property
    def grand_total_year1(self) -> int:
        return self.grand_total_vnd

    @property
    def surveillance_year2_amount(self) -> int:
        return self.surveillance_year2_vnd

    @property
    def surveillance_year3_amount(self) -> int:
        return self.surveillance_year3_vnd


class MandayOverrideEntry(BaseModel):
    service_key: str = Field(description="Mã hạng mục dịch vụ, VD: process_building_training, awareness_training, internal_audit_training, implementation_training")
    mandays: float = Field(description="Số ngày công mandays mới (> 0)")


class UnitPriceOverrideEntry(BaseModel):
    service_key: str = Field(
        description=(
            "Mã đơn giá chuẩn: training_retail_rate | system_standardization_fee | "
            "initial_certification_fee | iaf_mark | layout_consulting | "
            "technical_standard_tccs | product_conformity | special_program | annual_surveillance_fee"
        )
    )
    unit_price_vnd: int = Field(description="Đơn giá mới bằng VND (>= 0)")


class CustomMethodologySection(BaseModel):
    section_id: str = Field(default="", description="Mã ngắn định danh mục (VD: layout_detail, tccs_flow)")
    title: str = Field(description="Tiêu đề mục bổ sung cho Phương pháp luận gửi khách hàng")
    content_md: str = Field(description="Nội dung chuyên môn đầy đủ bằng Markdown sạch gửi khách (KHÔNG nhắc RAG/Agent/kb_)")
    placement: Literal["scope", "methodology", "appendix"] = Field(
        default="methodology",
        description="Vị trí chèn trong Phương pháp luận: scope | methodology | appendix",
    )


class SessionPricingConfig(BaseModel):
    discount_pct: float = 0.0
    combo_code: str = "COMBO_NONE"
    currency_mode: Literal["VND", "USD", "BOTH"] = "VND"
    include_vat: bool = True
    vat_rate: float = 0.05
    custom_note: str = ""
    include_iaf_mark: bool | None = None
    tccs_product_count: int = 0
    conformity_product_groups: int = 0
    ocop_product_count: int = 0
    audit_sites_count_override: int | None = None
    awareness_cert_trainees: int | None = None
    internal_audit_cert_trainees: int | None = None
    include_layout_consulting: bool | None = None
    layout_facility_count: int | None = None
    custom_mandays_overrides: dict[str, float] = Field(default_factory=dict)
    custom_unit_price_overrides: dict[str, int] = Field(default_factory=dict)
    custom_objective_note: str = ""
    exchange_rate_vnd_per_usd: float | None = None
    # Các trường tùy biến Phương pháp luận / Điều khoản thanh toán được giữ bền vững qua mọi lượt chat
    custom_executive_summary: str = ""
    custom_objectives_additions: list[str] = Field(default_factory=list)
    custom_documents_additions: list[str] = Field(default_factory=list)
    custom_highlights_additions: list[str] = Field(default_factory=list)
    custom_methodology_sections: list[CustomMethodologySection] = Field(default_factory=list)
    custom_payment_terms: list[str] = Field(default_factory=list)
    custom_user_instructions: list[str] = Field(default_factory=list)
    provider_org_code: str = "ISOCERT"
    provider_org_name: str = ""
    is_joint_venture: bool = False
    partner_org_code: str = ""
    partner_org_name: str = ""
    selected_package_codes: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce_legacy_pricing_aliases(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        if "discount_pct" not in out and out.get("extra_discount_percent") is not None:
            out["discount_pct"] = out["extra_discount_percent"]
        if "currency_mode" not in out and out.get("display_currency") is not None:
            out["currency_mode"] = out["display_currency"]
        if "custom_note" not in out and out.get("pricing_notes") is not None:
            out["custom_note"] = out["pricing_notes"]
        return out

    @property
    def extra_discount_percent(self) -> float:
        return self.discount_pct

    @extra_discount_percent.setter
    def extra_discount_percent(self, val: float) -> None:
        self.discount_pct = float(val or 0.0)

    @property
    def display_currency(self) -> Literal["VND", "USD", "BOTH"]:
        return self.currency_mode

    @display_currency.setter
    def display_currency(self, val: Literal["VND", "USD", "BOTH"]) -> None:
        self.currency_mode = val

    @property
    def pricing_notes(self) -> str:
        return self.custom_note

    @pricing_notes.setter
    def pricing_notes(self, val: str) -> None:
        self.custom_note = str(val or "")


class QuotationProposal(BaseModel):
    currency_mode: Literal["VND", "USD", "BOTH"] = "VND"
    exchange_rate_sell: float = 25940.0
    exchange_rate_source: str = "FALLBACK_OFFLINE"
    option_1_items: list[QuotationLineItem] = Field(default_factory=list)
    option_2_items: list[QuotationLineItem] = Field(default_factory=list)
    option_1_totals: QuotationOptionTotals = Field(default_factory=QuotationOptionTotals)
    option_2_totals: QuotationOptionTotals = Field(default_factory=QuotationOptionTotals)
    discount_policy: dict[str, Any] = Field(default_factory=dict)
    assumptions_vi: list[str] = Field(default_factory=list)
    quotation_code: str = ""
    issue_date: str = ""
    validity_days: int = 30
    vat_rate_percent: int = 5
    surveillance_year2_display: str = ""
    surveillance_year3_display: str = ""
    estimated_mandays_note: str = ""
    payment_terms: list[str] = Field(default_factory=list)
    special_notes: list[str] = Field(default_factory=list)
    uses_placeholder_pricing: bool = False
    provider_org_code: str = "ISOCERT"
    provider_org_name: str = ""
    enabled_activities: list[str] = Field(default_factory=lambda: ["TRAINING", "CONSULTING", "CERTIFICATION"])
    is_joint_venture: bool = False
    partner_org_code: str = ""
    partner_org_name: str = ""
    dynamic_options: list[dict[str, Any]] = Field(default_factory=list)
    joint_venture_split: dict[str, Any] = Field(default_factory=dict)

    @property
    def display_currency(self) -> Literal["VND", "USD", "BOTH"]:
        return self.currency_mode

    @property
    def exchange_rate_vnd_per_usd(self) -> float:
        return self.exchange_rate_sell

    @property
    def exchange_rate_source_note(self) -> str:
        return self.exchange_rate_source


QuotationPlan = QuotationProposal


class MethodologyStage(BaseModel):
    stage_code: str
    title_vi: str
    duration_weeks: int = 2
    deliverables: list[str] = Field(default_factory=list)


class MethodologyRoadmap(BaseModel):
    total_weeks: int = 12
    stages: list[MethodologyStage] = Field(default_factory=list)
    milestones: list[dict[str, str]] = Field(default_factory=list)
    summary_vi: str = ""
    project_code: str = ""
    issue_date: str = ""
    selected_option: DeploymentOption = DeploymentOption.COMPARE_BOTH
    selected_standards: list[str] = Field(default_factory=list)
    executive_summary: str = ""
    tailored_objectives: list[str] = Field(default_factory=list)
    participating_departments: list[str] = Field(default_factory=list)
    methodology_highlights: list[str] = Field(default_factory=list)
    expected_documents_list: list[str] = Field(default_factory=list)
    legal_and_testing_notes: list[str] = Field(default_factory=list)
    custom_sections: list[CustomMethodologySection] = Field(default_factory=list)
    addon_modules_applied: list[str] = Field(default_factory=list)
    provider_org_code: str = "ISOCERT"
    provider_org_name: str = ""
    enabled_activities: list[str] = Field(default_factory=lambda: ["TRAINING", "CONSULTING", "CERTIFICATION"])
    is_joint_venture: bool = False
    partner_org_code: str = ""
    partner_org_name: str = ""


RoadmapNarrative = MethodologyRoadmap


class SlideItem(BaseModel):
    index: int = 1
    title: str
    bullets: list[str] = Field(default_factory=list)
    speaker_notes: str = ""
    slide_id: str = ""
    layout_kind: str = "content"
    option_tag: str = "ALL"
    subtitle: str = ""
    kpi_cards: list[dict[str, str]] = Field(default_factory=list)
    nav_buttons: list[dict[str, str]] = Field(default_factory=list)
    table_headers: list[str] = Field(default_factory=list)
    table_rows: list[list[str]] = Field(default_factory=list)
    chart_key: str = ""
    callout: str = ""

    @model_validator(mode="before")
    @classmethod
    def _coerce_slide_number(cls, data: Any) -> Any:
        if isinstance(data, dict) and "index" not in data and data.get("slide_number") is not None:
            out = dict(data)
            out["index"] = out["slide_number"]
            return out
        return data

    @property
    def slide_number(self) -> int:
        return self.index


SlideContent = SlideItem


class SlideDeckProposal(BaseModel):
    deck_title: str
    deck_subtitle: str = ""
    slides: list[SlideItem] = Field(default_factory=list)


PresentationDeckPlan = SlideDeckProposal


class CopilotRefinementDecision(BaseModel):
    reply: str = Field(description="Câu trả lời tự nhiên, súc tích, chuyên nghiệp cho Sales bằng tiếng Việt; nếu Sales yêu cầu viết lại/xem trước nội dung thì trình bày luôn bản viết lại ở đây")
    new_selected_option: str | None = None
    add_standards: list[str] = Field(default_factory=list)
    remove_standards: list[str] = Field(default_factory=list)
    new_combo_code: str | None = None
    new_extra_discount_percent: float | None = None
    target_total_vnd: int | None = Field(default=None, description="Tổng ngân sách mục tiêu sau thuế/phí nếu Sales yêu cầu chốt tổng (VND)")
    manday_overrides: list[MandayOverrideEntry] = Field(default_factory=list)
    unit_price_overrides: list[UnitPriceOverrideEntry] = Field(default_factory=list)
    tccs_product_count: int | None = None
    conformity_product_groups: int | None = None
    ocop_product_count: int | None = None
    new_display_currency: str | None = None
    include_iaf_mark: bool | None = None
    audit_sites_count: int | None = None
    farming_area_ha: float | None = None
    awareness_cert_trainees: int | None = None
    internal_audit_cert_trainees: int | None = None
    include_layout_consulting: bool | None = None
    layout_facility_count: int | None = None
    pricing_note: str | None = None
    custom_objective_note: str | None = None
    rewrite_executive_summary: str | None = Field(default=None, description="Đoạn tóm tắt điều hành viết lại hoàn chỉnh cho Phương pháp luận (nếu Sales yêu cầu)")
    add_objectives: list[str] = Field(default_factory=list)
    add_documents: list[str] = Field(default_factory=list)
    add_highlights: list[str] = Field(default_factory=list)
    upsert_methodology_sections: list[CustomMethodologySection] = Field(default_factory=list)
    remove_methodology_section_titles: list[str] = Field(default_factory=list)
    custom_payment_terms: list[str] = Field(default_factory=list)
    methodology_instruction: str | None = Field(default=None, description="Chỉ dẫn biên soạn Phương pháp luận giữ xuyên suốt cho các lượt tạo lại")
    extracted_memory_facts: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _coerce_legacy_manday_dict(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        legacy_md = out.pop("custom_mandays_overrides", None)
        if isinstance(legacy_md, dict) and not out.get("manday_overrides"):
            out["manday_overrides"] = [
                {"service_key": str(k), "mandays": float(v)} for k, v in legacy_md.items()
            ]
        legacy_up = out.pop("custom_unit_price_overrides", None)
        if isinstance(legacy_up, dict) and not out.get("unit_price_overrides"):
            out["unit_price_overrides"] = [
                {"service_key": str(k), "unit_price_vnd": int(v)} for k, v in legacy_up.items()
            ]
        return out


class QACriticResult(BaseModel):
    passed: bool = True
    attempts: int = 1
    checked_invariants: int = 7
    issues: list[str] = Field(default_factory=list)
    repairs_applied: list[str] = Field(default_factory=list)


class QCGateCheck(BaseModel):
    id: int
    criterion: str
    requirement: str
    passed: bool
    details: str = ""


class QCGateReport(BaseModel):
    all_passed: bool = False
    passed_count: int = 0
    total_count: int = 8
    checks: list[QCGateCheck] = Field(default_factory=list)


class ChatMessage(BaseModel):
    id: str
    role: Literal["sales", "assistant", "system"]
    content: str
    created_at: datetime = Field(default_factory=datetime.now)
    applied_changes: list[str] = Field(default_factory=list)
    extracted_memories: list[str] = Field(default_factory=list)


class MemoryFact(BaseModel):
    id: str
    company_key: str
    company_name: str
    session_id: str | None = None
    category: Literal["PREFERENCE", "REQUIREMENT", "PRICING", "CONTRACT", "PROJECT", "GENERAL"] = "GENERAL"
    fact: str
    source: str = "sales_chat"
    created_at: datetime = Field(default_factory=datetime.now)


class SessionRevision(BaseModel):
    version_no: int
    created_at: datetime = Field(default_factory=datetime.now)
    changed_by: str
    change_summary: str
    selected_option: DeploymentOption = DeploymentOption.COMPARE_BOTH
    selected_standards: list[str] = Field(default_factory=list)
    pricing_config: SessionPricingConfig = Field(default_factory=SessionPricingConfig)
    is_agreed_final: bool = False
    notes: str = ""


class ContractRecord(BaseModel):
    contract_number: str
    signed_date: str
    agreed_version_no: int = 1
    agreed_option: DeploymentOption = DeploymentOption.COMPARE_BOTH
    agreed_standards: list[str] = Field(default_factory=list)
    contract_value_year1: int = 0
    surveillance_annual_value: int = 0
    payment_1_paid: bool = False
    payment_2_paid: bool = False
    notes: str = ""
    created_at: datetime = Field(default_factory=datetime.now)


class ProjectMilestone(BaseModel):
    code: str
    title: str
    phase: str = ""
    status: Literal["NOT_STARTED", "IN_PROGRESS", "BLOCKED", "DONE"] = "NOT_STARTED"
    progress_percent: int = 0
    due_week: str = ""
    actual_date: str = ""
    owner: str = ""
    notes: str = ""


class ProjectRecord(BaseModel):
    project_code: str
    started_date: str
    overall_progress_percent: int = 0
    status: Literal["PLANNING", "ACTIVE", "AUDIT_STAGE_1", "AUDIT_STAGE_2", "CERTIFIED", "SURVEILLANCE"] = "ACTIVE"
    project_manager: str = ""
    certificate_number: str = ""
    certificate_issue_date: str = ""
    milestones: list[ProjectMilestone] = Field(default_factory=list)
    updated_at: datetime = Field(default_factory=datetime.now)


class ChatRefineRequest(BaseModel):
    message: str
    sales_user: str = Field(default="Sales")
    llm_provider_override: Literal["gemini", "openai", "ollama", "mock"] | None = None


class ChatRefineResponse(BaseModel):
    session_id: str
    reply: str
    applied_changes: list[str] = Field(default_factory=list)
    extracted_memories: list[str] = Field(default_factory=list)
    rag_hits_used: list[dict[str, Any]] = Field(default_factory=list)
    new_version_no: int = 1
    llm_provider_used: str = ""
    llm_model_used: str = ""
    llm_fallback_warning: str = ""
    session: "SalesSessionResult"


class AgreeVersionRequest(BaseModel):
    version_no: int | None = None
    approved_by: str = Field(default="Sales")
    notes: str = ""


class CreateContractRequest(BaseModel):
    contract_number: str
    signed_date: str
    contract_value_year1: int | None = None
    surveillance_annual_value: int | None = None
    payment_1_paid: bool = False
    payment_2_paid: bool = False
    notes: str = ""


class CreateProjectRequest(BaseModel):
    started_date: str
    project_manager: str = Field(default="Chuyên gia Phụ trách Dự án")


class UpdateMilestoneRequest(BaseModel):
    code: str
    status: Literal["NOT_STARTED", "IN_PROGRESS", "BLOCKED", "DONE"]
    progress_percent: int = 0
    actual_date: str = ""
    owner: str = ""
    notes: str = ""


class PricingUpdateRequest(BaseModel):
    updated_by: str = Field(default="Sales")
    reason: str = Field(default="Điều chỉnh ma trận giá từng ISO / mandays đào tạo / dấu IAF / TCCS / combo từ giao diện Sales")
    vat_rate_percent: int | None = None
    ims_additional_standard_factor: float | None = None
    iaf_config: dict[str, Any] | None = None
    multi_site_config: dict[str, Any] | None = None
    training_certificate_config: dict[str, Any] | None = None
    base_training_schedule: dict[str, Any] | None = None
    iso_pricing_matrix: list[dict[str, Any]] | None = None
    product_services: list[dict[str, Any]] | None = None
    combos: list[dict[str, Any]] | None = None
    discounts: list[dict[str, Any]] | None = None


class FinalizeProposalRequest(BaseModel):
    selected_option: DeploymentOption = DeploymentOption.COMPARE_BOTH
    selected_standards: list[str] | None = None
    pricing_config: SessionPricingConfig | None = None
    export_formats: list[str] = Field(default_factory=lambda: ["md", "html", "docx", "pptx", "charts"])
    discount_pct: float | None = None
    currency_mode: Literal["VND", "USD", "BOTH"] = "VND"
    llm_provider_override: Literal["gemini", "openai", "ollama", "mock"] | None = None


class SalesSessionResult(BaseModel):
    session_id: str
    company_key: str
    owner_id: str
    lifecycle_status: str = "DRAFT_DEMO"
    customer_profile: NormalizedCustomerProfile
    analysis: IndustryAnalysis
    product_codes: ProductCodeScanResult
    roadmap: MethodologyRoadmap | None = None
    quotation: QuotationProposal | None = None
    deck: SlideDeckProposal | None = None
    qa_critic: QACriticResult | None = None
    qc_report: QCGateReport | None = None
    exported_files: dict[str, str] = Field(default_factory=dict)
    export_warnings: list[str] = Field(default_factory=list)
    discount_approval_id: str = ""
    linked_delivery_task_id: str = ""
    updated_at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))
    selected_option: DeploymentOption = DeploymentOption.COMPARE_BOTH
    pricing_config: SessionPricingConfig = Field(default_factory=SessionPricingConfig)
    chat_history: list[ChatMessage] = Field(default_factory=list)
    revisions: list[SessionRevision] = Field(default_factory=list)
    agreed_revision: int | None = None
    contract: ContractRecord | None = None
    project: ProjectRecord | None = None
    llm_provider_used: str = "mock"


SalesSessionRecord = SalesSessionResult
ChatRefineResponse.model_rebuild()


class HandoffResult(BaseModel):
    ok: bool = True
    sales_session_id: str
    delivery_task_id: str
    owner_id: str
    lifecycle_status: str = "PROJECT_ACTIVE"
    memory_fact_saved: bool = False
    hitl1_status: str = "awaiting-hitl-1"
    message_vi: str = ""
    crm_account_id: str = ""
    crm_engagement_id: str = ""
    workspace_folder_id: str = ""
    workspace_folder_link: str = ""
