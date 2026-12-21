"""Pydantic v2 schemas for the ISO Sales Multi-Agent domain.

SK-20 SAFE: ZERO min_length/max_length/min_items/max_items on nested list[...] fields.
"""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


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


class ScaleClassification(BaseModel):
    scale_tier: ScaleTier
    scale_label_vi: str
    scale_basis: Literal["EMPLOYEES_AND_DEPTS", "FARMING_AREA_HA"] = "EMPLOYEES_AND_DEPTS"
    rationale_vi: str = ""


class IndustryAnalysis(BaseModel):
    scale: ScaleClassification
    primary_group_key: str
    primary_group_name_vi: str
    requires_product_testing: bool = False
    testing_alert_vi: str = ""
    recommended_standards: list[str] = Field(default_factory=list)
    combo_code: str = "COMBO_NONE"
    notes_vi: list[str] = Field(default_factory=list)


class ProductCodeScanResult(BaseModel):
    business_scope: str
    primary_hs_codes: list[str] = Field(default_factory=list)
    primary_vsic_codes: list[str] = Field(default_factory=list)
    primary_iaf_ea_codes: list[str] = Field(default_factory=list)
    iso22003_categories: list[str] = Field(default_factory=list)
    hs_matches: list[dict[str, Any]] = Field(default_factory=list)
    confidence_note_vi: str = ""


class QuotationLineItem(BaseModel):
    service_key: str
    service_name: str
    category: str = "GENERAL"
    mandays: float = 0.0
    unit_price: int = 0
    quantity: float = 1.0
    line_total: int = 0
    notes: str = ""


class QuotationOptionTotals(BaseModel):
    option_name: str
    subtotal_vnd: int = 0
    discount_pct: float = 0.0
    discount_amount_vnd: int = 0
    total_before_vat_vnd: int = 0
    vat_amount_vnd: int = 0
    grand_total_vnd: int = 0
    annual_surveillance_vnd: int = 0
    grand_total_usd: float = 0.0


class SessionPricingConfig(BaseModel):
    discount_pct: float = 0.0
    combo_code: str = "COMBO_NONE"
    currency_mode: Literal["VND", "USD", "BOTH"] = "VND"
    include_vat: bool = True
    vat_rate: float = 0.08
    custom_note: str = ""


class QuotationProposal(BaseModel):
    currency_mode: Literal["VND", "USD", "BOTH"] = "VND"
    exchange_rate_sell: float = 25940.0
    exchange_rate_source: str = "FALLBACK_OFFLINE"
    option_1_items: list[QuotationLineItem] = Field(default_factory=list)
    option_2_items: list[QuotationLineItem] = Field(default_factory=list)
    option_1_totals: QuotationOptionTotals
    option_2_totals: QuotationOptionTotals
    discount_policy: dict[str, Any] = Field(default_factory=dict)
    assumptions_vi: list[str] = Field(default_factory=list)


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


class SlideItem(BaseModel):
    index: int
    title: str
    bullets: list[str] = Field(default_factory=list)
    speaker_notes: str = ""


class SlideDeckProposal(BaseModel):
    deck_title: str
    slides: list[SlideItem] = Field(default_factory=list)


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


class FinalizeProposalRequest(BaseModel):
    selected_option: DeploymentOption = DeploymentOption.COMPARE_BOTH
    export_formats: list[str] = Field(default_factory=lambda: ["md", "html", "docx", "pptx", "charts"])
    discount_pct: float | None = None
    currency_mode: Literal["VND", "USD", "BOTH"] = "VND"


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


class HandoffResult(BaseModel):
    ok: bool = True
    sales_session_id: str
    delivery_task_id: str
    owner_id: str
    lifecycle_status: str = "PROJECT_ACTIVE"
    memory_fact_saved: bool = False
    hitl1_status: str = "awaiting-hitl-1"
    message_vi: str = ""
