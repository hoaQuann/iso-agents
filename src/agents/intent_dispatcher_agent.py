"""Agent 19: Intent Dispatcher & 3-Zone Task Router (Skill SK-25).

Đọc hiểu đầu vào trên cả 3 kênh (`chat`, `sales`, `delivery`), khoanh vùng rành mạch:
1. `fixed_deterministic`: số học giá, chiết khấu RBAC, tỷ giá, mã HS/VSIC/IAF, SQL pháp lý, Python Sandbox.
2. `ai_expert_synthesis`: vận dụng tri thức nền tổng hợp Phương pháp luận, Layout, TCCS, QCVN, OCOP, Slide Deck.
3. `client_hygiene_qa`: kiểm định & lọc sạch dấu vết nội bộ trước khi xuất văn bản cho khách đọc.

Chạy hoàn toàn tất định (0ms LLM latency, 100% ổn định offline/online) và tôn trọng RBAC động.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.core.user_auth import AuthPrincipal

logger = logging.getLogger("iso_agent.intent_dispatcher")

DispatchZone = Literal["fixed_deterministic", "ai_expert_synthesis", "client_hygiene_qa"]
DispatchChannel = Literal["chat", "sales", "delivery"]


class DispatchedSubTask(BaseModel):
    task_id: str = Field(description="Mã task ngắn (VD: T1_PRICING)")
    target_agent: str = Field(description="Tên Agent đích phụ trách xử lý task")
    zone: DispatchZone = Field(description="Vùng thực thi: fixed_deterministic | ai_expert_synthesis | client_hygiene_qa")
    action: str = Field(description="Mô tả hành động ngắn gọn cho Agent đích")
    rationale_internal: str = Field(default="", description="Lý do điều phối nội bộ (KHÔNG xuất cho khách)")
    priority: int = Field(default=1, description="Thứ tự ưu tiên (1 = cao nhất)")


class IntentDispatchPlan(BaseModel):
    channel: DispatchChannel = "chat"
    domain: str = "general_iso"
    primary_intent: str = "general_qa"
    fixed_zone_actions: list[str] = Field(default_factory=list)
    expert_zone_actions: list[str] = Field(default_factory=list)
    requires_client_sanitizer: bool = False
    requires_rag_buckets: list[str] = Field(default_factory=list)
    recommended_tools: list[str] = Field(default_factory=list)
    subtasks: list[DispatchedSubTask] = Field(default_factory=list)
    confidence: float = 0.85
    rbac_filtered_out: list[str] = Field(default_factory=list)


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", (text or "").strip())


def _has_any(low: str, keywords: tuple[str, ...]) -> bool:
    return any(k in low for k in keywords)


def _filter_buckets_by_access(
    buckets: list[str],
    *,
    principal: AuthPrincipal | None,
    user_role: str,
) -> tuple[list[str], list[str]]:
    """Lọc danh sách kho RAG theo quyền RBAC thực tế; trả về `(allowed, filtered_out)`."""
    dedup: list[str] = []
    for b in buckets:
        if b and b not in dedup:
            dedup.append(b)
    if principal is None:
        if (user_role or "admin").lower() == "admin":
            return dedup, []
        blocked_for_member = {"kb_sales_playbook"}
        allowed = [b for b in dedup if b not in blocked_for_member]
        dropped = [b for b in dedup if b in blocked_for_member]
        return allowed, dropped

    try:
        from src.knowledge.rag_pipeline import allowed_buckets_for_principal

        allowed_set = allowed_buckets_for_principal(principal)
        if allowed_set is None:
            return dedup, []
        allowed = [b for b in dedup if b in allowed_set]
        dropped = [b for b in dedup if b not in allowed_set]
        return allowed, dropped
    except Exception as exc:
        logger.debug("Fallback RBAC bucket filter in SK-25: %s", exc)
        return dedup, []


def _dispatch_sales(
    low: str,
    *,
    session_context: dict[str, Any],
) -> tuple[str, str, list[str], list[str], list[str], list[str], list[DispatchedSubTask], bool]:
    fixed_actions: list[str] = []
    expert_actions: list[str] = []
    buckets: list[str] = ["kb_sales_playbook", "kb_org_products"]
    tools: list[str] = []
    subtasks: list[DispatchedSubTask] = []

    wants_pricing = _has_any(
        low,
        (
            "giá", "báo giá", "chiết khấu", "giảm", "ưu đãi", "tổng", "chốt", "triệu", "manday", "ngày công",
            "vnd", "usd", "tỷ giá", "vcb", "song ngữ", "iaf", "pa1", "pa2", "phương án 1", "phương án 2",
            "combo", "địa điểm", "học viên", "chứng chỉ", "thanh toán", "tạm ứng", "vat", "ha", "hecta",
        ),
    )
    wants_codes = _has_any(low, ("mã hs", "hs code", "hs-code", "vsic", "iaf", "ea", "22003", "mã ngành", "phân loại"))
    wants_layout = bool(session_context.get("include_layout")) or _has_any(
        low, ("layout", "mặt bằng", "bố trí xưởng", "bố trí kho", "phân luồng", "một chiều", "khu sạch")
    )
    wants_conformity = _has_any(
        low, ("tccs", "tiêu chuẩn cơ sở", "hợp quy", "hợp chuẩn", "qcvn", "ocop", "dấu cr", "pt5", "pt7")
    )
    wants_methodology = _has_any(
        low,
        (
            "phương pháp luận", "ppl", "viết lại", "bổ sung", "thêm mục", "chi tiết", "giải thích",
            "mục tiêu", "lộ trình", "tài liệu dự kiến", "khách đọc", "diễn đạt", "tóm tắt", "chỉnh nội dung",
            "sửa nội dung", "nội dung", "quy trình",
        ),
    )
    wants_deck = _has_any(low, ("slide", "deck", "pitch", "thuyết trình", "pptx"))

    if wants_pricing:
        fixed_actions.append("Tính toán lại đơn giá, chiết khấu RBAC, tỷ giá VCB và tổng báo giá bằng Python tất định")
        tools.extend(["calculate_iso_quotation", "get_vietcombank_usd_rate"])
        subtasks.append(
            DispatchedSubTask(
                task_id="T1_SALES_PRICING",
                target_agent="sales_pricing_agent",
                zone="fixed_deterministic",
                action="Áp dụng chỉnh đơn giá/chiết khấu/tổng mục tiêu/phương án và kiểm tra trần RBAC",
                rationale_internal="Đảm bảo 100% chính xác số học & chính sách chiết khấu",
                priority=1,
            )
        )
    if wants_codes:
        fixed_actions.append("Đối chiếu mã HS, VSIC, IAF/EA và phân nhóm ISO 22003")
        tools.extend(["scan_product_hs_and_industry_codes", "search_sales_hs_catalog"])
        subtasks.append(
            DispatchedSubTask(
                task_id="T2_SALES_CODES",
                target_agent="sales_product_code_agent",
                zone="fixed_deterministic",
                action="Quét & xác minh mã phân loại ngành/sản phẩm phù hợp phạm vi",
                rationale_internal="Không để LLM tự bịa mã HS/VSIC/IAF",
                priority=1,
            )
        )

    if wants_layout:
        buckets.extend(["kb_productivity_tools", "kb_iso_standards"])
        expert_actions.append("Tổng hợp hướng dẫn bố trí Layout nhà xưởng/kho phân luồng một chiều & chèn mốc M2B")
    if wants_conformity:
        buckets.append("kb_conformity_regulations")
        expert_actions.append("Tích hợp lộ trình & hồ sơ TCCS/Hợp quy QCVN/OCOP & chèn mốc M4C")
    if wants_methodology or wants_layout or wants_conformity:
        if "kb_iso_standards" not in buckets:
            buckets.append("kb_iso_standards")
        if "kb_vietnam_laws" not in buckets and _has_any(low, ("luật", "nghị định", "thông tư", "pháp lý")):
            buckets.append("kb_vietnam_laws")
        if not expert_actions:
            expert_actions.append("Viết lại/bổ sung nội dung Phương pháp luận linh hoạt theo đúng ngữ cảnh khách hàng")
        subtasks.append(
            DispatchedSubTask(
                task_id="T3_SALES_METHODOLOGY",
                target_agent="sales_methodology_rag_agent",
                zone="ai_expert_synthesis",
                action="Biên soạn lại/bổ sung Phương pháp luận, mục tiêu, tài liệu & mốc triển khai (giữ bền vững qua các lượt)",
                rationale_internal="Vận dụng tri thức nền nhưng diễn đạt tự nhiên như chuyên gia tư vấn ISO",
                priority=2,
            )
        )

    if wants_deck or wants_pricing or wants_methodology or wants_layout or wants_conformity:
        expert_actions.append("Đồng bộ bộ Slide Deck thuyết trình theo Báo giá & Phương pháp luận mới nhất")
        subtasks.append(
            DispatchedSubTask(
                task_id="T4_SALES_DECK",
                target_agent="sales_deck_agent",
                zone="ai_expert_synthesis",
                action="Cập nhật đồng bộ 12 slide thuyết trình theo các thay đổi vừa thực hiện",
                rationale_internal="Tránh lệch nội dung giữa Báo giá, Phương pháp luận và Slide",
                priority=3,
            )
        )

    # Luôn khóa vệ sinh tài liệu khách hàng ở bước cuối kênh Sales
    subtasks.append(
        DispatchedSubTask(
            task_id="T5_SALES_QA_HYGIENE",
            target_agent="sales_qa_critic_agent",
            zone="client_hygiene_qa",
            action="Kiểm định 7 bất biến nghiệp vụ và lọc sạch mọi dấu vết nội bộ khỏi tài liệu gửi khách",
            rationale_internal="Cấm rò rỉ RAG/kb_*/SK-*/FTS5/mã nhóm nội bộ sang văn bản khách đọc",
            priority=4,
        )
    )

    if wants_pricing and (wants_methodology or wants_layout or wants_conformity):
        primary_intent = "sales_compound_pricing_and_methodology"
    elif wants_pricing:
        primary_intent = "sales_pricing_refinement"
    elif wants_layout or wants_conformity or wants_methodology:
        primary_intent = "sales_methodology_refinement"
    elif wants_codes:
        primary_intent = "sales_code_classification"
    else:
        primary_intent = "sales_general_copilot"

    return "sales_advisory", primary_intent, fixed_actions, expert_actions, buckets, tools, subtasks, True


def _dispatch_chat_or_delivery(
    low: str,
    *,
    channel: DispatchChannel,
    principal: AuthPrincipal | None,
    user_role: str,
) -> tuple[str, str, list[str], list[str], list[str], list[str], list[DispatchedSubTask], bool, list[str]]:
    fixed_actions: list[str] = []
    expert_actions: list[str] = []
    buckets: list[str] = []
    tools: list[str] = []
    subtasks: list[DispatchedSubTask] = []
    filtered_out: list[str] = []
    requires_sanitizer = channel == "delivery"

    is_admin = (principal.is_admin if principal is not None else ((user_role or "admin").lower() == "admin"))
    can_sales = (principal.permissions.can_use_sales if principal is not None else is_admin)

    wants_law = _has_any(low, ("luật", "nghị định", "thông tư", "nđ-cp", "qh14", "qh15", "hiệu lực", "tuân thủ", "phạt", "pháp lý"))
    wants_iso = _has_any(low, ("iso", "9001", "14001", "45001", "22000", "13485", "27001", "17025", "haccp", "vietgap", "sa 8000", "điều khoản"))
    wants_calc_chart = _has_any(low, ("oee", "5s", "cpk", "pareto", "fmea", "dpmo", "aql", "sigma", "tính ", "biểu đồ", "vẽ biểu đồ", "chart", "lean", "kaizen", "layout", "mặt bằng"))
    wants_conformity = _has_any(low, ("tcvn", "qcvn", "tccs", "hợp chuẩn", "hợp quy", "pt5", "pt7", "dấu cr", "ocop"))
    wants_training = _has_any(low, ("19011", "đánh giá nội bộ", "đào tạo", "giáo án", "kiểm tra", "ncr", "nguyên nhân gốc"))
    wants_delivery_plan = channel == "delivery" or _has_any(low, ("lập kế hoạch", "xây bộ tài liệu", "bộ hồ sơ", "hitl", "quy trình tích hợp", "ims", "biểu mẫu"))
    wants_export_doc = _has_any(low, ("xuất word", "file word", "docx", "soạn quy trình", "viết báo cáo", "gửi khách", "cho khách đọc"))
    wants_sales_quote = _has_any(low, ("báo giá", "chiết khấu", "tỷ giá", "vcb", "mã hs", "hs code", "vsic", "iaf", "crm"))
    wants_admin_gov = _has_any(low, ("sk-18", "staging", "duyệt patch", "quản trị học", "sửa tool", "python vault", "code advisor", "sk-20"))

    if wants_law:
        buckets.append("kb_vietnam_laws")
        tools.append("query_legal_vertical_and_matrix")
        fixed_actions.append("Truy vấn ma trận hiệu lực văn bản pháp luật Việt Nam (SQL Multi-CTE)")
        subtasks.append(
            DispatchedSubTask(
                task_id="T_LEGAL_MATRIX",
                target_agent="chat_memory_agent",
                zone="fixed_deterministic",
                action="Đối chiếu hiệu lực luật hiện hành và nghĩa vụ tuân thủ theo tiêu chuẩn ISO",
                rationale_internal="Kiểm chứng văn bản còn hiệu lực/bị thay thế trước khi tư vấn",
                priority=1,
            )
        )
    if wants_iso:
        buckets.append("kb_iso_standards")
    if wants_conformity:
        buckets.append("kb_conformity_regulations")
    if wants_training:
        buckets.append("kb_training_audit")
    if wants_calc_chart:
        buckets.append("kb_productivity_tools")
        tools.extend(["run_python_analysis", "render_chart_artifact"])
        fixed_actions.append("Thực hiện tính toán định lượng chính xác bằng Python Sandbox/Tool Vault & vẽ biểu đồ nếu cần")
        subtasks.append(
            DispatchedSubTask(
                task_id="T_QUANT_ANALYSIS",
                target_agent="specialist_productivity",
                zone="fixed_deterministic",
                action="Chạy công thức định lượng / xuất biểu đồ PNG chính xác bằng Python",
                rationale_internal="Tránh LLM tính nhẩm sai số liệu OEE/Cpk/5S/FMEA",
                priority=1,
            )
        )
    if wants_sales_quote:
        if _has_any(low, ("mã hs", "hs code", "hs-code")):
            tools.append("search_sales_hs_catalog")
        if can_sales:
            buckets.append("kb_sales_playbook")
            tools.extend(["scan_product_hs_and_industry_codes", "calculate_iso_quotation", "get_vietcombank_usd_rate"])
            fixed_actions.append("Tính báo giá/tỷ giá VCB hoặc quét mã HS/VSIC/IAF qua công cụ Sales tất định")
            subtasks.append(
                DispatchedSubTask(
                    task_id="T_SALES_TOOLS",
                    target_agent="sales_quotation_agent",
                    zone="fixed_deterministic",
                    action="Tra mã HS/báo giá/tỷ giá VCB chuẩn hóa và kiểm tra trần chiết khấu RBAC",
                    rationale_internal="Tách bạch phần số học khỏi phần diễn giải tư vấn",
                    priority=1,
                )
            )
        else:
            filtered_out.extend(["calculate_iso_quotation", "scan_product_hs_and_industry_codes", "list_crm_companies"])

    if wants_delivery_plan:
        buckets.extend(["kb_doc_control_and_ims", "kb_formatting_tcvn6909"])
        tools.append("propose_iso_plan_hitl1")
        expert_actions.append("Thiết kế cấu trúc tài liệu/kế hoạch hồ sơ ISO và dừng duyệt tại HITL #1")
        subtasks.append(
            DispatchedSubTask(
                task_id="T_DELIVERY_PLAN",
                target_agent="boss_agent",
                zone="ai_expert_synthesis",
                action="Phân rã danh mục tài liệu IMS/ISO phù hợp quy mô & trình duyệt HITL #1",
                rationale_internal="Tuân thủ cổng phê duyệt con người trước khi xuất hàng loạt",
                priority=2,
            )
        )

    if wants_export_doc:
        tools.append("export_chat_docx")
        requires_sanitizer = True
        expert_actions.append("Biên soạn văn bản Word `.docx` chuẩn TCVN 6909 sạch dấu vết nội bộ")
        subtasks.append(
            DispatchedSubTask(
                task_id="T_EXPORT_DOCX_QA",
                target_agent="qa_critic_agent",
                zone="client_hygiene_qa",
                action="Xuất `.docx` chuẩn TCVN 6909 và lọc sạch thông tin nội bộ của Agent/RAG",
                rationale_internal="Văn bản gửi khách không được lộ thuật ngữ kỹ thuật hệ thống",
                priority=3,
            )
        )

    if wants_admin_gov:
        if is_admin:
            tools.extend(["review_learning_governance", "optimize_or_repair_python_tool"])
            fixed_actions.append("Thực hiện kiểm duyệt quản trị tự học SK-18 / tối ưu công cụ SK-19 (chỉ Admin)")
            subtasks.append(
                DispatchedSubTask(
                    task_id="T_ADMIN_GOV",
                    target_agent="learning_governor_agent",
                    zone="fixed_deterministic",
                    action="Quét/báo cáo quản trị an toàn tự học & kho công cụ Python",
                    rationale_internal="Chỉ dành cho tài khoản Admin",
                    priority=2,
                )
            )
        else:
            filtered_out.extend(["review_learning_governance", "optimize_or_repair_python_tool"])

    if not subtasks:
        expert_actions.append("Trả lời tư vấn chuẩn chuyên gia dựa trên tri thức nền phù hợp quyền người dùng")
        subtasks.append(
            DispatchedSubTask(
                task_id="T_EXPERT_QA",
                target_agent="chat_memory_agent",
                zone="ai_expert_synthesis",
                action="Tổng hợp câu trả lời súc tích, chính xác, gắn ngữ cảnh thực tiễn doanh nghiệp",
                rationale_internal="Đường xử lý tư vấn mặc định",
                priority=2,
            )
        )

    if wants_law and wants_calc_chart:
        primary_intent = "compound_legal_and_quantitative"
    elif wants_law:
        primary_intent = "legal_compliance_qa"
    elif wants_calc_chart:
        primary_intent = "quantitative_or_chart"
    elif wants_sales_quote and can_sales:
        primary_intent = "sales_pricing_or_codes"
    elif wants_delivery_plan:
        primary_intent = "delivery_planning_hitl1"
    elif wants_export_doc:
        primary_intent = "export_client_docx"
    elif wants_admin_gov and is_admin:
        primary_intent = "admin_governance"
    else:
        primary_intent = "iso_expert_qa"

    domain = (
        "legal_compliance" if wants_law
        else ("delivery_pipeline" if channel == "delivery" or wants_delivery_plan
              else ("productivity_nscl" if wants_calc_chart
                    else ("sales_advisory" if wants_sales_quote and can_sales else "general_iso")))
    )
    return domain, primary_intent, fixed_actions, expert_actions, buckets, tools, subtasks, requires_sanitizer, filtered_out


def run_intent_dispatcher(
    user_message: str,
    *,
    channel: DispatchChannel = "chat",
    principal: AuthPrincipal | None = None,
    user_role: str = "admin",
    session_context: dict[str, Any] | None = None,
) -> IntentDispatchPlan:
    """Phân tích đầu vào, khoanh vùng 3 lớp và phân rã task cho đúng Agent chuyên biệt (`SK-25`)."""
    clean = _nfc(user_message)
    low = re.sub(r"\s+", " ", clean.lower())
    ctx = dict(session_context or {})

    if channel == "sales":
        domain, intent, fixed_a, expert_a, raw_buckets, tools, subtasks, req_san = _dispatch_sales(
            low, session_context=ctx
        )
        raw_filtered: list[str] = []
    else:
        domain, intent, fixed_a, expert_a, raw_buckets, tools, subtasks, req_san, raw_filtered = _dispatch_chat_or_delivery(
            low, channel=channel, principal=principal, user_role=user_role
        )

    allowed_buckets, dropped_buckets = _filter_buckets_by_access(
        raw_buckets, principal=principal, user_role=user_role
    )
    dedup_tools: list[str] = []
    for t in tools:
        if t and t not in dedup_tools:
            dedup_tools.append(t)

    filtered_out = sorted(set(raw_filtered + dropped_buckets))
    conf = 0.92 if (fixed_a or len(subtasks) >= 2) else 0.78

    return IntentDispatchPlan(
        channel=channel,
        domain=domain,
        primary_intent=intent,
        fixed_zone_actions=fixed_a,
        expert_zone_actions=expert_a,
        requires_client_sanitizer=req_san,
        requires_rag_buckets=allowed_buckets,
        recommended_tools=dedup_tools,
        subtasks=sorted(subtasks, key=lambda s: s.priority),
        confidence=conf,
        rbac_filtered_out=filtered_out,
    )


def build_dispatch_guidance_block(plan: IntentDispatchPlan) -> str:
    """Sinh khối chỉ dẫn nội bộ ngắn cho LLM (`SK-11`) tách bạch vùng cố định vs vùng chuyên gia."""
    lines = ["## Định Hướng Điều Phối Nội Bộ (KHÔNG in lại cho người dùng)"]
    lines.append(f"- Mục tiêu chính: `{plan.primary_intent}` (kênh `{plan.channel}`).")
    if plan.fixed_zone_actions:
        lines.append("- **Vùng cố định (bắt buộc ưu tiên gọi tool/số liệu Python, không tự ước lượng):** " + "; ".join(plan.fixed_zone_actions))
    if plan.expert_zone_actions:
        lines.append("- **Vùng chuyên gia AI (vận dụng linh hoạt tri thức nền phù hợp ngữ cảnh DN):** " + "; ".join(plan.expert_zone_actions))
    if plan.recommended_tools:
        lines.append("- Công cụ ưu tiên: " + ", ".join(plan.recommended_tools[:6]))
    if plan.requires_client_sanitizer:
        lines.append("- **Bắt buộc giữ sạch đầu ra gửi khách:** tuyệt đối không nhắc tên kho tri thức nội bộ, mã kỹ năng hay nhật ký suy luận hệ thống.")
    return "\n".join(lines)
