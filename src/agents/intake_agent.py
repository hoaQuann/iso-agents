"""Agent 1: Intake & Multimodal Parser Agent (Skill SK-01)."""

from __future__ import annotations

import logging
from typing import Any

from src.core.guardrails import sanitize_prompt_input
from src.core.llm_router import get_gemini_router
from src.core.skill_loader import get_skill_registry
from src.core.state import (
    CompanyProfile,
    DeliverableMode,
    HandoffMessage,
    ISOAgentGraphState,
)
from src.tools.multimodal_parsers import extract_production_flowchart, parse_org_chart_pdf

logger = logging.getLogger("iso_agent.intake_agent")


def run_intake_agent(state: ISOAgentGraphState) -> dict[str, Any]:
    """Tiếp nhận CompanyProfile hoặc văn bản tự do, scan PDF cây tổ chức & ảnh lưu đồ SX, kiểm tra tính hợp lệ."""
    task_id = state["task_id"]
    skill = get_skill_registry().get("SK-01")
    router = get_gemini_router()

    profile = state.get("company_profile")
    raw_text = state.get("raw_input_text")

    # Nếu chỉ có danh sách văn bản tự do -> dùng Gemini Structured Output bóc tách vào CompanyProfile
    parse_error_note = ""
    if profile is None and raw_text:
        clean_raw = sanitize_prompt_input(raw_text)
        try:
            parsed = router.generate_structured(
                f"Hãy bóc tách danh sách thông tin sau thành cấu trúc CompanyProfile chính xác:\n{clean_raw}",
                CompanyProfile,
                system_instruction=skill.build_system_prompt(),
                tier=skill.model_tier,
            )
            if parsed is not None:
                profile = parsed
        except Exception as exc:
            logger.warning(
                "Intake Agent lỗi bóc tách CompanyProfile từ văn bản tự do (task=%s): %s",
                task_id,
                exc,
            )
            parse_error_note = (
                "Không thể bóc tách tự động văn bản đầu vào do LLM tạm gián đoạn; "
                "vui lòng gửi lại hoặc điền trực tiếp biểu mẫu CompanyProfile."
            )

    if profile is None:
        val_errors = [parse_error_note] if parse_error_note else ["Thiếu thông tin đầu vào CompanyProfile."]
        return {
            "validation_errors": val_errors,
            "status": "input-required",
            "handoff_log": [
                HandoffMessage(
                    task_id=task_id,
                    from_agent="intake_agent",
                    to_agent="user",
                    skill_used=skill.skill_id,
                    status="input-required",
                    summary_vi=parse_error_note or "Chưa nhận được thông tin doanh nghiệp hợp lệ để khởi tạo hồ sơ.",
                )
            ],
        }

    profile_copy = profile.model_copy(deep=True)
    notes: list[str] = []
    errors: list[str] = []

    # 1. Scan PDF sơ đồ cơ cấu tổ chức -> OrgTree nhiều cấp nếu người dùng đã tải file PDF
    if profile_copy.org_chart_pdf_path and profile_copy.org_tree is None:
        try:
            org_tree = parse_org_chart_pdf(profile_copy.org_chart_pdf_path, router=router)
            profile_copy.org_tree = org_tree
            if profile_copy.department_count is None:
                profile_copy.department_count = max(1, len(org_tree.department_names()))
            notes.append(f"Đã scan PDF cơ cấu tổ chức thành công ({len(org_tree.nodes)} nút phân cấp).")
        except Exception as exc:
            errors.append(f"Lỗi đọc PDF cơ cấu tổ chức: {exc}")

    # 2. Scan hình ảnh Lưu đồ sản xuất -> ProductionFlow JSON nếu có ảnh
    if profile_copy.production_flowchart_image_path and profile_copy.production_flow is None:
        try:
            pflow = extract_production_flowchart(profile_copy.production_flowchart_image_path, router=router)
            profile_copy.production_flow = pflow
            notes.append(f"Đã scan ảnh Lưu đồ sản xuất ({len(pflow.steps)} công đoạn).")
        except Exception as exc:
            errors.append(f"Lỗi đọc ảnh Lưu đồ sản xuất: {exc}")

    # 3. Kiểm tra điều kiện theo nhánh đầu ra đã chọn (không bắt lỗi trường không áp dụng & cho phép trống ngày đào tạo)
    modes = set(profile_copy.deliverable_modes)
    if not modes:
        errors.append("Cần chọn ít nhất 1 nhánh đầu ra (Tư vấn bộ tài liệu và/hoặc Đào tạo).")

    if DeliverableMode.CONSULTING_DOCS in modes:
        if not (
            profile_copy.management_systems
            or profile_copy.productivity_tools
            or profile_copy.conformity_standards
        ):
            errors.append(
                "Nhánh Tư vấn xây dựng tài liệu cần chọn ít nhất 1 Hệ thống quản lý ISO, Công cụ cải tiến NSCL hoặc Hợp chuẩn/Hợp quy."
            )

    if DeliverableMode.TRAINING_AUDIT in modes:
        if not profile_copy.training_contents:
            profile_copy.training_contents = ["Đào tạo nhận thức chung tiêu chuẩn", "Đào tạo Đánh giá viên nội bộ"]
            notes.append("Tự động bổ sung nội dung đào tạo mặc định (Nhận thức chung & Đánh giá nội bộ).")
        if not profile_copy.training_dates:
            notes.append("Trường Ngày thực hiện đào tạo để trống theo yêu cầu — sẽ chèn placeholder chuẩn để bổ sung sau.")

    status = "input-required" if errors else "completed"
    summary = (
        f"Đã chuẩn hóa hồ sơ '{profile_copy.company_full_name}' (MST: {profile_copy.tax_code}). "
        + (" ".join(notes) if notes else "Đủ điều kiện chuyển sang Boss Agent lập kế hoạch tích hợp.")
    )

    return {
        "company_profile": profile_copy,
        "validation_errors": errors,
        "status": status,
        "handoff_log": [
            HandoffMessage(
                task_id=task_id,
                from_agent="intake_agent",
                to_agent="boss_agent" if not errors else "user",
                skill_used=skill.skill_id,
                status=status,
                summary_vi=summary,
                issues=errors,
            )
        ],
    }
