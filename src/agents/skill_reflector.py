"""Skill Reflector Agent (Skill SK-15 — Vòng lặp tự tiến hóa Kỹ năng có kiểm duyệt qua TTL Staging Buffer 7 ngày)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.skill_loader import get_skill_registry
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.staging_memory import KnowledgeStagingStore, get_staging_store


class SkillPatchProposal(BaseModel):
    """Đề xuất bản vá cho tệp `skills/*.md` sinh ra sau khi QA Critic bắt lỗi và hệ thống tự sửa thành công."""

    target_skill_id: str = Field(..., description="Ví dụ: SK-05, SK-09")
    trigger_error_summary: str = Field(..., max_length=400)
    root_cause_category: Literal[
        "negative_constraint_missing",
        "edge_case_sop",
        "formatting_rule",
        "rag_routing_hint",
    ]
    proposed_section: Literal["SOP", "Negative Constraints", "Examples"]
    markdown_addition: str = Field(..., max_length=1200)
    confidence_score: float = Field(..., ge=0.0, le=1.0)


def _infer_root_cause_and_target(errors: list[str], default_skill_id: str) -> tuple[str, str, str]:
    joined = " ".join(errors).lower()
    if any(k in joined for k in ("mẫu cũ", "leakage", "rò rỉ", "mẫu abc")):
        return default_skill_id, "negative_constraint_missing", "Negative Constraints"
    if any(k in joined for k in ("6909", "lề", "margin", "banner", "landscape", "xml", "font")):
        return "SK-09", "formatting_rule", "Negative Constraints"
    if any(k in joined for k in ("rag", "điều khoản", "luật", "qcvn", "tcvn")):
        return "SK-04", "rag_routing_hint", "SOP"
    return default_skill_id, "edge_case_sop", "SOP"


def reflect_on_qa_recovery(
    *,
    session_id: str,
    task_id: str,
    retry_count: int,
    qa_passed_all: bool,
    prior_error_messages: list[str],
    default_target_skill_id: str = "SK-05",
    staging_store: KnowledgeStagingStore | None = None,
    router: GeminiRouter | None = None,
) -> dict[str, Any] | None:
    """Hook kích hoạt ở cuối QA Critic:
    CHỈ chạy khi `retry_count >= 1` VÀ `qa_passed_all == True` VÀ có lỗi ở vòng trước để rút bài học.
    Đề xuất luôn đi vào `knowledge_staging_buffer` (`entry_type='skill_patch'`), TUYỆT ĐỐI KHÔNG tự sửa `skills/*.md`.
    """
    if retry_count < 1 or not qa_passed_all or not prior_error_messages:
        return None

    skill = get_skill_registry().get("SK-15")
    llm = router or get_gemini_router()
    store = staging_store or get_staging_store()

    error_summary = normalize_tcvn6909(" ; ".join(prior_error_messages[:4]))[:390]
    inferred_skill, inferred_cat, inferred_sec = _infer_root_cause_and_target(
        prior_error_messages, default_target_skill_id
    )

    proposal: SkillPatchProposal | None = None
    if not llm.is_dry_run:
        prompt = (
            f"Tác vụ `{task_id}` vừa vượt qua QA Critic sau {retry_count} vòng tự sửa.\n"
            f"Các lỗi QA đã từng gặp ở vòng trước:\n- " + "\n- ".join(prior_error_messages[:6]) + "\n\n"
            f"Skill đích gợi ý: `{inferred_skill}`.\n"
            "Hãy tạo 1 đối tượng JSON `SkillPatchProposal` súc tích chuẩn tiếng Việt TCVN 6909:2001 "
            "để bổ sung vào thân Markdown (KHÔNG sửa YAML Frontmatter, KHÔNG đưa tên riêng khách hàng)."
        )
        try:
            proposal = llm.generate_structured(
                prompt,
                SkillPatchProposal,
                system_instruction=skill.build_system_prompt(),
                tier="gemini_flash",
            )
        except Exception:
            proposal = None

    if proposal is None:
        addition = normalize_tcvn6909(
            f"- **Bài học từ QA Critic (Task `{task_id}`, sửa đạt sau {retry_count} vòng):** "
            f"Kiểm tra bắt buộc trước khi bàn giao để ngăn lặp lại lỗi: *{error_summary}*."
        )[:1150]
        proposal = SkillPatchProposal(
            target_skill_id=inferred_skill,
            trigger_error_summary=error_summary,
            root_cause_category=inferred_cat,  # type: ignore[arg-type]
            proposed_section=inferred_sec,  # type: ignore[arg-type]
            markdown_addition=addition,
            confidence_score=0.84,
        )

    if proposal.confidence_score < 0.75:
        return None

    # Kiểm tra target_skill_id hợp lệ trong registry; nếu AI sinh mã lạ thì quy về inferred_skill
    registry = get_skill_registry()
    try:
        registry.get(proposal.target_skill_id)
    except KeyError:
        proposal.target_skill_id = inferred_skill

    return store.stage_skill_patch(session_id=session_id or task_id, proposal=proposal, task_id=task_id)
