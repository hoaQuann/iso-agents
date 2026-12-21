"""Định nghĩa toàn bộ Pydantic Schemas và Shared State cho Multi-Agent StateGraph."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator
from typing_extensions import TypedDict


# ==============================================================================
# 1. INPUT SCHEMAS (3 KHỐI NHẬP LIỆU CHUẨN HÓA)
# ==============================================================================


class DeliverableMode(str, Enum):
    CONSULTING_DOCS = "consulting_docs"   # Tư vấn, xây dựng & áp dụng bộ tài liệu
    TRAINING_AUDIT = "training_audit"     # Đào tạo nhận thức, đánh giá nội bộ & chuyên đề khác


class IntegrationPreference(str, Enum):
    AUTO_INTEGRATE = "auto_integrate"     # Tích hợp IMS gộp quy trình chung & lược bỏ trùng lặp
    SEPARATE = "separate"                 # Tách riêng từng hệ thống


class TemplateMode(str, Enum):
    HLS_SCRATCH = "hls_scratch"                   # Soạn mới từ khung HLS chuẩn hệ thống (7 tài liệu)
    DRIVE_TEMPLATE_CLONE = "drive_template_clone" # Clone nguyên file .docx mẫu trên Drive & sửa trực tiếp in-place


class ConformityType(str, Enum):
    HOP_CHUAN = "Hợp chuẩn (TCVN / TCCS)"
    HOP_QUY = "Hợp quy (QCVN)"


class ScopeInfo(BaseModel):
    """Phạm vi đánh giá - chứng nhận - áp dụng."""

    assessment_scope: str = Field(..., min_length=2, description="Phạm vi đánh giá / tư vấn / đào tạo")
    certification_scope: str = Field(default="", description="Phạm vi chứng nhận (mặc định đồng bộ với assessment_scope)")
    application_scope: str = Field(default="", description="Phạm vi áp dụng bộ tài liệu")

    @model_validator(mode="after")
    def sync_defaults(self) -> "ScopeInfo":
        if not self.certification_scope.strip():
            self.certification_scope = self.assessment_scope
        if not self.application_scope.strip():
            self.application_scope = self.assessment_scope
        return self


class ConformityStandardItem(BaseModel):
    """Một tiêu chuẩn Hợp chuẩn hoặc Quy chuẩn Hợp quy công ty áp dụng."""

    conformity_type: ConformityType = ConformityType.HOP_CHUAN
    standard_code: str = Field(..., description="VD: TCVN 7570:2006 hoặc QCVN 16:2023/BXD")
    standard_name: str = Field(default="", description="Tên đầy đủ của tiêu chuẩn/quy chuẩn")
    product_scope: str = Field(..., description="Sản phẩm / hàng hóa áp dụng")
    assessment_method: str = Field(default="Phương thức 5 (PT5)", description="PT1, PT5, PT7...")

    @field_validator("standard_code", "product_scope")
    @classmethod
    def validate_required_length(cls, value: str) -> str:
        """Kiểm tra độ dài tối thiểu bằng Python sau khi parse thay vì ép vào JSON Schema."""
        cleaned = value.strip()
        if len(cleaned) < 2:
            raise ValueError("Trường văn bản phải có ít nhất 2 ký tự.")
        return cleaned


class OrgNode(BaseModel):
    """Một nút trong biểu đồ cây cơ cấu tổ chức nhiều cấp."""

    id: str
    name: str
    level: int = Field(ge=0, description="0 = Ban Lãnh đạo, 1 = Phòng/Khối, 2+ = Tổ/Bộ phận/Phân xưởng")
    parent_id: str | None = None
    iso_role: str = Field(default="", description="VD: Đại diện lãnh đạo, Thư ký Ban ISO, Thành viên Ban ISO")
    headcount: int | None = None


class OrgTree(BaseModel):
    """Biểu đồ cây nhánh có cấp phòng ban (trích xuất từ PDF hoặc danh sách người dùng)."""

    root_title: str = Field(default="Ban Giám đốc")
    nodes: list[OrgNode] = Field(default_factory=list)
    source_file: str | None = None

    def department_names(self) -> list[str]:
        return [n.name for n in self.nodes if n.level >= 1]

    def to_ascii_tree(self) -> str:
        """Xuất sơ đồ cây dạng văn bản dễ kiểm tra."""
        if not self.nodes:
            return "(Chưa có dữ liệu phòng ban)"
        by_parent: dict[str | None, list[OrgNode]] = {}
        for node in self.nodes:
            by_parent.setdefault(node.parent_id, []).append(node)

        lines: list[str] = []

        def _walk(parent_id: str | None, prefix: str = "") -> None:
            children = by_parent.get(parent_id, [])
            for idx, child in enumerate(children):
                is_last = idx == len(children) - 1
                branch = "└── " if is_last else "├── "
                role_tag = f" [{child.iso_role}]" if child.iso_role else ""
                hc_tag = f" ({child.headcount} NS)" if child.headcount else ""
                lines.append(f"{prefix}{branch}{child.name}{role_tag}{hc_tag}")
                next_prefix = prefix + ("    " if is_last else "│   ")
                _walk(child.id, next_prefix)

        _walk(None)
        if not lines:
            for node in self.nodes:
                lines.append(f"{'  ' * node.level}- {node.name}")
        return "\n".join(lines)


class ProcessStep(BaseModel):
    """Một công đoạn trong lưu đồ sản xuất (trích xuất từ ảnh bằng Gemini Vision)."""

    step_no: int
    name: str
    responsible_department: str = ""
    inputs: list[str] = Field(default_factory=list)
    outputs: list[str] = Field(default_factory=list)
    control_points: list[str] = Field(default_factory=list, description="Điểm kiểm soát QC / CCP / Môi trường / ATVSLĐ")


class ProductionFlow(BaseModel):
    """Lưu đồ quy trình sản xuất trích xuất từ hình ảnh."""

    title: str = "Lưu đồ quy trình sản xuất"
    steps: list[ProcessStep] = Field(default_factory=list)
    source_image_path: str | None = None
    summary: str = ""


class TraineeItem(BaseModel):
    """Thông tin 1 học viên cho nhánh Đào tạo."""

    full_name: str
    position: str = ""
    department: str = ""
    note: str = ""


class CompanyProfile(BaseModel):
    """Hồ sơ yêu cầu khách hàng đầy đủ 3 khối (Master Input Schema)."""

    # Khối A: Thông tin định danh & Địa điểm
    company_full_name: str = Field(..., min_length=2)
    company_short_name: str = Field(default="")
    tax_code: str = Field(..., min_length=5)
    hq_address: str = Field(..., min_length=3)
    factory_addresses: list[str] = Field(default_factory=list)
    use_hq_as_execution: bool = Field(default=True, description="Tích chọn dùng địa chỉ trụ sở làm địa điểm thực hiện")
    use_factory_as_execution: bool = Field(default=False, description="Tích chọn dùng địa chỉ xưởng làm địa điểm thực hiện")
    custom_execution_addresses: list[str] = Field(default_factory=list, description="Địa chỉ đánh giá - đào tạo - tư vấn khác (nếu có)")
    execution_addresses: list[str] = Field(default_factory=list, description="Danh sách địa chỉ thực hiện chính đã tổng hợp")
    scopes: ScopeInfo

    # Khối B: Hệ thống quản lý, Công cụ NSCL & Đa Hợp chuẩn/Hợp quy
    management_systems: list[str] = Field(default_factory=list)
    productivity_tools: list[str] = Field(default_factory=list)
    conformity_standards: list[ConformityStandardItem] = Field(default_factory=list)
    integration_preference: IntegrationPreference = IntegrationPreference.AUTO_INTEGRATE
    template_mode: TemplateMode = TemplateMode.HLS_SCRATCH
    template_folder_override: str = Field(
        default="",
        description="Tùy chọn: tên thư mục con (VD: ISO_9001_2026) hoặc link/ID thư mục mẫu Google Drive khi dùng drive_template_clone",
    )

    # Khối C: Nhánh đầu ra (chọn 1 trong 2, hoặc cả hai)
    deliverable_modes: list[DeliverableMode] = Field(
        default_factory=lambda: [DeliverableMode.CONSULTING_DOCS]
    )

    # Nhánh 1: Tư vấn, xây dựng & áp dụng bộ tài liệu
    employee_count: int | None = Field(default=None, ge=1)
    department_count: int | None = Field(default=None, ge=1)
    departments_raw: list[str] = Field(default_factory=list)
    org_tree: OrgTree | None = None
    org_chart_pdf_path: str | None = None
    production_flowchart_image_path: str | None = None
    production_flow: ProductionFlow | None = None
    factory_area_m2: float | None = Field(default=None, ge=0)

    # Nhánh 2: Đào tạo nhận thức chung, đánh giá nội bộ & chuyên đề khác
    trainees: list[TraineeItem] = Field(default_factory=list)
    training_contents: list[str] = Field(default_factory=list)
    training_dates: str | None = Field(
        default=None,
        description="Ngày thực hiện đào tạo (có thể bỏ trống để hệ thống chèn placeholder bổ sung sau)",
    )

    @model_validator(mode="after")
    def build_derived_fields(self) -> "CompanyProfile":
        # 1. Tổng hợp execution_addresses từ checkbox Trụ sở / Xưởng / Khác
        resolved: list[str] = []
        if self.use_hq_as_execution and self.hq_address.strip():
            resolved.append(f"Trụ sở chính: {self.hq_address.strip()}")
        if self.use_factory_as_execution:
            for idx, addr in enumerate(self.factory_addresses, start=1):
                if addr.strip():
                    label = f"Nhà xưởng {idx}" if len(self.factory_addresses) > 1 else "Nhà xưởng"
                    resolved.append(f"{label}: {addr.strip()}")
        for addr in self.custom_execution_addresses:
            if addr.strip():
                resolved.append(addr.strip())
        if not self.execution_addresses:
            self.execution_addresses = resolved if resolved else [self.hq_address.strip()]

        # 2. Tự tạo tên viết tắt nếu chưa có
        if not self.company_short_name.strip():
            ignore = {"CÔNG", "TY", "TNHH", "CỔ", "PHẦN", "MTV", "THƯƠNG", "MẠI", "SẢN", "XUẤT", "VÀ", "DỊCH", "VỤ"}
            words = [w for w in self.company_full_name.upper().split() if w not in ignore]
            if words:
                self.company_short_name = "".join(w[0] for w in words[:4])
            else:
                self.company_short_name = "DN"

        # 3. Nếu có departments_raw mà chưa có org_tree -> dựng org_tree mặc định 2 cấp
        if self.org_tree is None and self.departments_raw:
            nodes = [OrgNode(id="root", name="Ban Giám đốc", level=0, parent_id=None, iso_role="Lãnh đạo cao nhất")]
            for i, dept in enumerate(self.departments_raw, start=1):
                if dept.strip():
                    nodes.append(OrgNode(id=f"dept_{i}", name=dept.strip(), level=1, parent_id="root"))
            self.org_tree = OrgTree(root_title="Ban Giám đốc", nodes=nodes)

        if self.department_count is None and self.org_tree is not None:
            dept_names = self.org_tree.department_names()
            if dept_names:
                self.department_count = len(dept_names)

        return self

    def formatted_training_date(self) -> str:
        if self.training_dates and self.training_dates.strip():
            return self.training_dates.strip()
        return "Ngày .... tháng .... năm 20...."


# ==============================================================================
# 2. PLANNING & DRIVE NAVIGATION SCHEMAS
# ==============================================================================


class DocumentPlanItem(BaseModel):
    """Một tài liệu nằm trong kế hoạch tổng thể do Boss Agent lập."""

    doc_code: str
    doc_title: str
    doc_type: str = Field(description="Khớp key trong configs/field_applicability.yaml")
    owner_specialist: Literal[
        "specialist_iso",
        "specialist_productivity",
        "specialist_conformity",
        "specialist_training",
    ]
    action: Literal["MERGE", "TAILOR", "CREATE", "CLONE_TEMPLATE"] = "TAILOR"
    standards_covered: list[str] = Field(default_factory=list)
    rag_buckets: list[str] = Field(default_factory=list)
    applicable_fields: list[str] = Field(default_factory=list)
    drive_folder_hint: str = ""
    output_subfolder: str = ""
    selected_template_id: str | None = None
    selected_template_path: str | None = None
    rationale: str = ""


class DeduplicatedItem(BaseModel):
    """Một tài liệu được đề xuất lược bỏ do trùng lặp khi tích hợp IMS."""

    removed_doc_title: str
    standard_source: str
    merged_into_doc_code: str
    reason: str


class SubTaskSpec(BaseModel):
    """Đặc tả 1 nhánh nghiên cứu động có ranh giới cho Bounded Dynamic Sub-Agent (tối đa 3 nhánh, Read-Only)."""

    sub_task_id: str = Field(default_factory=lambda: f"SUB-{uuid4().hex[:6].upper()}")
    topic: str
    query: str
    allowed_buckets: list[str] = Field(default_factory=list)
    max_iterations: int = Field(default=4, ge=1, le=4)


class SubAgentFinding(BaseModel):
    """Kết quả nén trả về từ 1 Sub-Agent cô lập ngữ cảnh cho nút ResearchAggregator."""

    sub_task_id: str
    topic: str
    key_facts: list[str] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    unresolved_gaps: list[str] = Field(default_factory=list)
    iterations_used: int = Field(default=1, ge=0, le=4)
    execution_mode: Literal["parallel_send", "sequential_bounded", "skipped_budget"] = "parallel_send"
    aborted_due_to_budget: bool = False


class MasterDocumentPlan(BaseModel):
    """Kế hoạch danh mục hồ sơ tổng thể trình duyệt tại HITL #1."""

    plan_id: str = Field(default_factory=lambda: f"PLAN-{uuid4().hex[:8].upper()}")
    is_integrated_ims: bool = False
    summary_vi: str = ""
    documents: list[DocumentPlanItem] = Field(default_factory=list)
    deduplicated_items: list[DeduplicatedItem] = Field(default_factory=list)


# ==============================================================================
# 3. STRUCTURED DOCUMENT AST (CHUẨN HÓA ĐẦU RA CHO TCVN 6909:2001 DOCX ENGINE)
# ==============================================================================


class DocumentTable(BaseModel):
    """Định nghĩa một bảng dữ liệu trong tài liệu."""

    caption: str = ""
    headers: list[str]
    rows: list[list[str]]
    prefer_landscape: bool = Field(
        default=False,
        description="Nếu true hoặc số cột >= 7, Engine sẽ tự tạo Section Break ngang riêng cho bảng này",
    )
    col_widths_ratio: list[float] | None = None


class DocumentBlock(BaseModel):
    """Một khối nội dung nguyên tử trong DocumentAST."""

    block_type: Literal[
        "heading",
        "paragraph",
        "bullet_list",
        "table",
        "page_break",
        "image",
        "signature_block",
    ]
    level: int | None = Field(default=None, ge=1, le=4, description="Cấp đề mục 1..4: A. -> I. -> 1. -> a.")
    text: str = ""
    items: list[str] = Field(default_factory=list, description="Danh sách gạch đầu dòng cho bullet_list")
    table: DocumentTable | None = None
    image_path: str | None = None
    image_caption: str = ""
    page_break_before: bool = Field(
        default=False,
        description="Bật Page Break trước khối này (điển hình: Phụ lục)",
    )
    bold: bool = False
    italic: bool = False


class BannerMetadata(BaseModel):
    """Thông tin hiển thị trên Header & Footer Banner của tài liệu Word."""

    company_name: str
    company_short_name: str = ""
    document_title: str
    doc_code: str
    revision: str = "01/00"
    effective_date: str = Field(default_factory=lambda: datetime.now().strftime("%d/%m/%Y"))
    control_notice: str = "Tài liệu kiểm soát nội bộ — Không sao chép khi chưa được phê duyệt"
    footer_right_text: str = ""


class DocumentAST(BaseModel):
    """Cây cấu trúc văn bản chuẩn hóa truyền từ Specialist Agent sang Formatter Engine."""

    doc_code: str
    doc_title: str
    doc_type: str
    output_subfolder: str = ""
    banner: BannerMetadata
    blocks: list[DocumentBlock] = Field(default_factory=list)
    rag_citations: list[str] = Field(default_factory=list)
    legacy_names_to_check: list[str] = Field(default_factory=list)
    drafted_by: str = Field(
        default="deterministic_fallback",
        description="Nguồn sinh nội dung thực tế: 'llm' | 'deterministic_fallback' | 'dry_run' | 'template_clone_llm' | 'template_clone_deterministic'",
    )
    template_mode_in_place: bool = Field(
        default=False,
        description="True nếu tài liệu được clone trực tiếp từ file .docx mẫu gốc trên Drive và giữ nguyên layout XML.",
    )
    source_template_local_path: str = Field(default="", description="Đường dẫn cục bộ tới file .docx mẫu gốc để clone.")
    source_template_filename: str = Field(default="", description="Tên file gốc trên Google Drive.")
    template_edit_plan_json: str = Field(default="", description="Bản kế hoạch thay thế/căn chỉnh JSON (TemplateEditPlan) áp lên file .docx mẫu.")
    template_tailored_summary: str = Field(default="", description="Tóm tắt ngắn gọn số vị trí đã thay thế & điều chỉnh.")


class OperationalFormField(BaseModel):
    """Một trường nhập liệu trong biểu mẫu vận hành."""

    field_name: str = Field(..., min_length=1, max_length=160)
    field_type: Literal["text", "date", "number", "checkbox", "paragraph"] = "text"
    required: bool = False
    source_excerpt: str = ""
    needs_confirmation: bool = True


class OperationalFormDraft(BaseModel):
    """Bản nháp biểu mẫu tạo từ danh mục hồ sơ trong tài liệu đã QA đạt."""

    form_id: str
    task_id: str
    session_id: str
    form_code: str = Field(..., min_length=1, max_length=80)
    form_title: str = Field(..., min_length=1, max_length=240)
    company_name: str = ""
    source_doc_code: str
    source_doc_title: str
    source_doc_type: str
    source_ast_sha256: str
    source_section: str = ""
    source_excerpt: str
    responsible_department: str = ""
    retention_period: str = ""
    fields: list[OperationalFormField] = Field(default_factory=list)
    status: Literal["pending_review", "approved", "rejected"] = "pending_review"
    reviewer_note: str = ""
    created_at: str
    updated_at: str


# ==============================================================================
# 4. QA, HANDOFF & LANGGRAPH SHARED STATE
# ==============================================================================


class QAIssue(BaseModel):
    """Một lỗi phát hiện bởi QA Critic Agent."""

    layer: Literal["content_leakage", "tcvn6909_charset", "docx_layout_xml", "visual_banner", "semantic_compliance"]
    severity: Literal["error", "warning"] = "error"
    doc_code: str
    message: str
    suggestion: str = ""


class QAReport(BaseModel):
    """Báo cáo kiểm duyệt 3 tầng cho 1 tài liệu hoặc toàn bộ hồ sơ."""

    doc_code: str
    docx_path: str
    passed: bool
    tcvn6909_valid: bool = True
    xml_layout_valid: bool = True
    leakage_free: bool = True
    visual_checked: bool = False
    preview_images: list[str] = Field(default_factory=list)
    issues: list[QAIssue] = Field(default_factory=list)
    gate_decision: Literal["pass", "retry_required", "escalate_hitl"] = "pass"
    blocking_count: int = 0
    non_blocking_count: int = 0


class HandoffMessage(BaseModel):
    """Gói tin chuẩn hóa tương tác giữa các Agent (theo SK-10 & A2A)."""

    message_id: str = Field(default_factory=lambda: f"MSG-{uuid4().hex[:8]}")
    task_id: str
    from_agent: str
    to_agent: str
    skill_used: str
    status: Literal[
        "submitted",
        "working",
        "input-required",
        "revision-requested",
        "completed",
        "failed",
    ] = "completed"
    retry_count: int = 0
    summary_vi: str
    issues: list[str] = Field(default_factory=list)
    artifacts: list[str] = Field(default_factory=list)
    timestamp: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


def _append_list(left: list[Any], right: list[Any]) -> list[Any]:
    return left + right


class ISOAgentGraphState(TypedDict, total=False):
    """Shared State xuyên suốt toàn bộ LangGraph StateGraph."""

    task_id: str
    session_id: str
    raw_input_text: str | None
    company_profile: CompanyProfile
    validation_errors: list[str]

    # Drive tree & Master Plan
    drive_tree_text: str
    drive_tree_nodes: list[dict[str, Any]]
    master_plan: MasterDocumentPlan
    hitl_1_approved: bool
    hitl_1_feedback: str

    # Bounded Dynamic Sub-Agents (Đề xuất 6 — tối đa 3 nhánh Read-Only)
    sub_tasks: list[SubTaskSpec]
    sub_agent_findings: Annotated[list[SubAgentFinding], _append_list]
    research_brief_vi: str

    # Template selections & RAG context
    template_contexts: dict[str, dict[str, Any]]
    rag_contexts: dict[str, list[dict[str, Any]]]

    # Drafted ASTs, Rendered DOCX & QA reports
    drafted_asts: dict[str, DocumentAST]
    rendered_files: dict[str, str]
    qa_reports: dict[str, QAReport]
    qa_passed_all: bool
    retry_count: int
    max_retries: int
    prior_qa_errors: list[str]
    staged_skill_patch_id: str

    # HITL #2 & Output
    hitl_2_approved: bool
    output_directory: str
    uploaded_drive_links: list[str]

    # Audit trail / Inter-agent messages
    handoff_log: Annotated[list[HandoffMessage], _append_list]
    status: str
