"""Skill Reflector Agent v2 (Skill SK-15 — Pha 3: Failure Clustering `>= 2` + Shadow A/B Replay Eval)."""

from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.skill_loader import SkillRegistry, get_skill_registry
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.learning_store import LearningGovernanceStore
from src.knowledge.staging_memory import KnowledgeStagingStore, get_staging_store

logger = logging.getLogger("iso_agent.skill_reflector")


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
    origin: str = "qa_reflector",
    doc_codes: list[str] | None = None,
    min_cluster_occurrences: int = 2,
    min_distinct_sources: int = 2,
    run_shadow_eval: bool = True,
    skills_dir: Path | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Hook SK-15 v2 (Eval-Gated):
    1. CHỈ chạy khi `retry_count >= 1` VÀ `qa_passed_all == True` VÀ có lỗi ở vòng trước.
    2. **Failure Clustering:** KHÔNG tạo `skill_patch` cho 1 lỗi đơn lẻ! Gom cụm theo Jaccard bigram (`>= 0.55`);
       chỉ sinh patch khi lặp `>= 2` lần trên `>= 2` tài liệu/task khác nhau (hoặc `origin == 'user_edit_delta'`).
    3. **Shadow A/B Replay:** chấm điểm `(before -> after)` trên RAM trước khi trình duyệt;
       chặn bản vá gây mâu thuẫn cực tính, tụt điểm golden case hoặc trùng lặp gần như hoàn toàn.
    4. TUYỆT ĐỐI KHÔNG tự sửa `skills/*.md` — luôn dừng ở `knowledge_staging_buffer` chờ duyệt tay.
    """
    if retry_count < 1 or not qa_passed_all or not prior_error_messages:
        return None

    from src.agents.skill_evolution_engine import (
        record_qa_failure_observation,
        run_shadow_ab_eval,
    )

    registry = SkillRegistry(skills_dir=skills_dir) if skills_dir is not None else get_skill_registry()
    skill = get_skill_registry().get("SK-15")
    llm = router or get_gemini_router()
    store = staging_store or get_staging_store()

    error_summary = normalize_tcvn6909(" ; ".join(prior_error_messages[:4]))[:390]
    inferred_skill, inferred_cat, inferred_sec = _infer_root_cause_and_target(
        prior_error_messages, default_target_skill_id
    )

    # Cổng gom cụm lỗi (chống spam 0 patch rác từ lỗi đơn lẻ — miễn trừ cho `user_edit_delta` từ người dùng!)
    is_human_delta = (origin or "").strip().lower() == "user_edit_delta"
    cluster_dec = None
    if not is_human_delta and int(min_cluster_occurrences) >= 2:
        cluster_dec = record_qa_failure_observation(
            target_skill_id=inferred_skill,
            root_cause_category=inferred_cat,
            proposed_section=inferred_sec,
            error_summary=error_summary,
            task_id=task_id,
            doc_codes=doc_codes,
            min_occurrences=max(2, int(min_cluster_occurrences)),
            min_distinct_sources=max(1, int(min_distinct_sources)),
            db=store.db,
            now=now,
        )
        if not cluster_dec.ready_to_stage:
            logger.info("SK-15 v2: %s", cluster_dec.reason_vi)
            return None

    proposal: SkillPatchProposal | None = None
    if not llm.is_dry_run:
        cluster_hint = (
            f" (cụm lỗi `{cluster_dec.cluster_id}` lặp ×{cluster_dec.occurrence_count} trên {cluster_dec.distinct_sources_count} task/tài liệu)"
            if cluster_dec is not None
            else ""
        )
        prompt = (
            f"Tác vụ `{task_id}` vừa vượt qua QA Critic sau {retry_count} vòng tự sửa{cluster_hint}.\n"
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
        except Exception as exc:
            logger.debug("SK-15 LLM proposal fallback sang bản tất định: %s", exc)
            proposal = None

    if proposal is None:
        occ_tag = f"×{cluster_dec.occurrence_count} cụm `{cluster_dec.cluster_id}`" if cluster_dec is not None else f"nguồn `{origin}`"
        addition = normalize_tcvn6909(
            f"- **Bài học từ QA Critic ({occ_tag}, sửa đạt sau {retry_count} vòng):** "
            f"Kiểm tra bắt buộc trước khi bàn giao để ngăn lặp lại lỗi: *{error_summary}*."
        )[:1150]
        proposal = SkillPatchProposal(
            target_skill_id=inferred_skill,
            trigger_error_summary=error_summary,
            root_cause_category=inferred_cat,  # type: ignore[arg-type]
            proposed_section=inferred_sec,  # type: ignore[arg-type]
            markdown_addition=addition,
            confidence_score=0.86 if (cluster_dec is not None and cluster_dec.occurrence_count >= 2) else 0.84,
        )

    if proposal.confidence_score < 0.75:
        return None

    # Kiểm tra target_skill_id hợp lệ trong registry; nếu AI sinh mã lạ thì quy về inferred_skill
    try:
        registry.get(proposal.target_skill_id)
    except KeyError:
        proposal.target_skill_id = inferred_skill

    payload_dict = proposal.model_dump(mode="json")
    payload_dict["origin"] = origin
    if cluster_dec is not None:
        payload_dict["cluster_id"] = cluster_dec.cluster_id
        payload_dict["cluster_similarity"] = cluster_dec.similarity_score
        payload_dict["occurrence_count"] = max(1, int(cluster_dec.occurrence_count))
        payload_dict["source_tasks"] = list(cluster_dec.distinct_tasks)
        payload_dict["source_docs"] = list(cluster_dec.distinct_docs)

    if run_shadow_eval:
        shadow = run_shadow_ab_eval(
            skill_id=proposal.target_skill_id,
            markdown_addition=proposal.markdown_addition,
            proposed_section=proposal.proposed_section,
            trigger_error_summary=proposal.trigger_error_summary,
            skills_dir=skills_dir,
            emit_trace=True,
        )
        payload_dict["shadow_eval"] = shadow.model_dump(mode="json")
        if shadow.golden_regressions > 0 or shadow.contradictions or shadow.is_near_duplicate:
            logger.info(
                "SK-15 v2 Shadow A/B chặn bản vá '%s' (reg=%d, contra=%d, dup=%s).",
                proposal.target_skill_id,
                shadow.golden_regressions,
                len(shadow.contradictions),
                shadow.is_near_duplicate,
            )
            return None

    staged = store.stage_skill_patch(
        session_id=session_id or task_id,
        proposal=payload_dict,
        task_id=task_id,
        now=now,
    )
    if staged and cluster_dec is not None:
        LearningGovernanceStore(adapter=store.db).mark_cluster_staged(
            cluster_dec.cluster_id,
            str(staged["candidate_id"]),
        )
    return staged
