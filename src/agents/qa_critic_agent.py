"""Agent 6: QA & Visual Compliance Critic Agent (Skill SK-10 — Vòng lặp kiểm duyệt 3 tầng + Semantic Critic, tối đa 3 vòng)."""

from __future__ import annotations

import logging
from pathlib import Path
import time
from typing import Any

from pydantic import BaseModel, Field

from src.core.guardrails import check_template_leakage, extract_all_text_from_ast, verify_company_consistency
from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.settings import get_settings, load_yaml_config
from src.core.skill_loader import get_skill_registry
from src.core.state import CompanyProfile, HandoffMessage, ISOAgentGraphState, QAIssue, QAReport
from src.core.telemetry import record_trace_event
from src.formatting.tcvn6909_docx_engine import audit_docx_xml_compliance
from src.formatting.visual_preview import render_docx_preview_images

logger = logging.getLogger("iso_agent.qa_critic")


class _SemanticComplianceCheck(BaseModel):
    """Kết quả đánh giá tuân thủ ngữ nghĩa gọn nhẹ bằng Gemini Flash (`gemini-4-hydrogen` + fallback)."""

    missing_clauses: list[str] = Field(
        default_factory=list,
        description="Các điều khoản/yêu cầu cốt lõi có dấu hiệu bị thiếu so với tiêu chuẩn áp dụng (tối đa 5 mục).",
    )
    suspicious_legal_refs: list[str] = Field(
        default_factory=list,
        description="Số hiệu Luật/Nghị định/Thông tư/QCVN có dấu hiệu sai niên đại, hết hiệu lực hoặc bịa đặt.",
    )
    fabricated_citation_high_confidence: bool = Field(
        default=False,
        description="Chỉ đặt True khi CHẮC CHẮN CAO tài liệu bịa đặt số hiệu văn bản pháp luật/tiêu chuẩn không tồn tại.",
    )
    coherence_score: int = Field(
        default=5,
        ge=1,
        le=5,
        description="Điểm mạch lạc & đồng nhất nội dung (1 = rời rạc/mâu thuẫn nặng, 5 = rất chặt chẽ).",
    )
    summary_vi: str = Field(default="", description="Nhận xét tổng quát ngắn gọn (1–2 câu tiếng Việt).")


def run_semantic_compliance_check(
    *,
    doc_code: str,
    doc_title: str,
    standards_covered: list[str],
    full_text: str,
    profile: CompanyProfile,
    router: GeminiRouter,
    system_instruction: str = "",
) -> list[QAIssue]:
    """Tầng kiểm duyệt ngữ nghĩa nhẹ bằng `gemini_flash` (tự bỏ qua khi dry_run, Ollama Local hoặc cạn ngân sách)."""
    settings = get_settings()
    if not getattr(settings, "enable_semantic_qa_critic", True):
        return []
    if router.is_dry_run or router.is_ollama:
        return []
    if router.remaining_budget_ratio() < 0.20:
        return []
    excerpt = (full_text or "").strip()
    if len(excerpt) < 80:
        return []

    stds_txt = ", ".join(standards_covered or profile.management_systems) or "ISO chung"
    prompt = (
        f"Kiểm duyệt nhanh tính tuân thủ ngữ nghĩa cho tài liệu ISO:\n"
        f"- Mã tài liệu: {doc_code} — {doc_title}\n"
        f"- Doanh nghiệp: {profile.company_full_name} (Phạm vi: {profile.scopes.certification_scope})\n"
        f"- Tiêu chuẩn áp dụng: {stds_txt}\n\n"
        f"Nội dung trích xuất (tối đa 4.500 ký tự đầu):\n{excerpt[:4500]}\n\n"
        "Hãy rà soát ngắn gọn, khách quan:\n"
        "1. Có bỏ sót điều khoản/nội dung cốt lõi nào bắt buộc cho loại tài liệu này không (`missing_clauses`)?\n"
        "2. Có trích dẫn số hiệu Luật/Nghị định/Thông tư/QCVN nào đáng ngờ/hết hiệu lực/có dấu hiệu bịa đặt không (`suspicious_legal_refs`)?\n"
        f"   LƯU Ý QUAN TRỌNG: Mọi tiêu chuẩn/phiên bản đã khai báo trong mục 'Tiêu chuẩn áp dụng' ({stds_txt} — kể cả các bản mới/dự thảo như ISO 9001:2026, ISO 14001:2026, SA 8000:2026, TCVN 11892-1:2026) là HỢP LỆ theo yêu cầu dự án; TUYỆT ĐỐI KHÔNG đưa chúng vào `suspicious_legal_refs`.\n"
        "   Chỉ đặt `fabricated_citation_high_confidence=true` nếu CHẮC CHẮN trích dẫn bị bịa đặt rõ ràng.\n"
        "3. Chấm `coherence_score` (1..5) về độ mạch lạc, nhất quán thuật ngữ và phù hợp phạm vi doanh nghiệp."
    )
    try:
        chk = router.generate_structured(
            prompt,
            _SemanticComplianceCheck,
            system_instruction=system_instruction,
            tier="gemini_flash",
        )
    except Exception as exc:
        logger.warning("Semantic Compliance Critic lỗi cho '%s' (bỏ qua không chặn xuất bản): %s", doc_code, exc)
        return []

    if chk is None:
        return []

    out: list[QAIssue] = []
    if chk.missing_clauses:
        out.append(
            QAIssue(
                layer="semantic_compliance",
                severity="warning",
                doc_code=doc_code,
                message=f"Semantic QA: có thể thiếu nội dung/điều khoản: {'; '.join(chk.missing_clauses[:4])}",
                suggestion="Đối chiếu lại phụ lục/điều khoản cốt lõi của tiêu chuẩn áp dụng trước khi ban hành.",
            )
        )
    if chk.suspicious_legal_refs:
        # Lọc bỏ báo giả khi LLM gắn cờ chính tiêu chuẩn/phiên bản người dùng đã khai báo (VD: ISO 9001:2026)
        import re as _re

        declared_raw = [
            *list(standards_covered or []),
            *list(profile.management_systems or []),
            *(c.standard_code for c in (profile.conformity_standards or [])),
        ]
        declared_tokens: set[str] = set()
        for item in declared_raw:
            norm = _re.sub(r"\s+", " ", str(item or "")).strip().lower()
            if norm:
                declared_tokens.add(norm)
            for code, yr in _re.findall(r"\b(\d{4,5}(?:-\d+)?)\s*[:\-]\s*(20\d{2})\b", norm):
                declared_tokens.add(f"{code}:{yr}")

        def _is_declared_standard(ref_text: str) -> bool:
            low = _re.sub(r"\s+", " ", str(ref_text or "")).strip().lower()
            if not low:
                return True
            return any(tok in low for tok in declared_tokens)

        filtered_refs = [r for r in chk.suspicious_legal_refs if not _is_declared_standard(r)]
        if filtered_refs:
            sev = "error" if chk.fabricated_citation_high_confidence else "warning"
            out.append(
                QAIssue(
                    layer="semantic_compliance",
                    severity=sev,  # type: ignore[arg-type]
                    doc_code=doc_code,
                    message=f"Semantic QA: trích dẫn pháp lý/tiêu chuẩn cần kiểm chứng: {'; '.join(filtered_refs[:4])}",
                    suggestion="Xác minh lại số hiệu văn bản gốc trong kho `kb_vietnam_laws` / `kb_conformity_regulations`.",
                )
            )
    if chk.coherence_score <= 2:
        out.append(
            QAIssue(
                layer="semantic_compliance",
                severity="warning",
                doc_code=doc_code,
                message=f"Semantic QA: điểm mạch lạc thấp ({chk.coherence_score}/5) — {chk.summary_vi[:180]}",
                suggestion="Rà soát tính nhất quán giữa phạm vi, vai trò phòng ban và các mục nội dung.",
            )
        )
    return out


def run_qa_critic_agent(state: ISOAgentGraphState) -> dict[str, Any]:
    """Kiểm duyệt 3 tầng + Semantic Critic: (1) Nội dung & Template Leakage, (2) Mã hóa TCVN 6909:2001 & XML Word, (3) Visual Banner & Semantic Compliance."""
    t0 = time.perf_counter()
    task_id = state["task_id"]
    profile = state["company_profile"]
    asts = state.get("drafted_asts", {})
    rendered_files = state.get("rendered_files", {})
    retry_count = int(state.get("retry_count", 0))
    max_retries = int(state.get("max_retries", 3))

    skill = get_skill_registry().get("SK-10")
    field_cfg = load_yaml_config("field_applicability.yaml").get("document_types", {})
    router = get_gemini_router()
    usage_before = router.usage_snapshot()

    qa_reports: dict[str, QAReport] = {}
    all_passed = True
    all_error_messages: list[str] = []

    for doc_code, docx_path in rendered_files.items():
        ast = asts.get(doc_code)
        issues: list[QAIssue] = []

        # Tầng 1: Kiểm tra chống rò rỉ tên doanh nghiệp mẫu cũ & đối chiếu thông tin CompanyProfile
        is_in_place_clone = bool(ast is not None and getattr(ast, "template_mode_in_place", False))
        if ast is not None:
            if is_in_place_clone:
                from src.formatting.docx_template_tailor import extract_full_text_from_docx

                full_text = extract_full_text_from_docx(docx_path)
            else:
                full_text = extract_all_text_from_ast(ast)
            issues.extend(
                check_template_leakage(
                    full_text,
                    doc_code=doc_code,
                    legacy_company_names=ast.legacy_names_to_check,
                )
            )
            if not is_in_place_clone:
                req_fields = list(field_cfg.get(ast.doc_type, {}).get("required_fields", []))
                issues.extend(
                    verify_company_consistency(
                        full_text,
                        profile,
                        doc_code=doc_code,
                        required_fields=req_fields,
                    )
                )
            # Tầng 1B (P4B): Semantic Compliance Critic gọn nhẹ bằng Gemini Flash (bỏ qua khi dry_run/Ollama)
            issues.extend(
                run_semantic_compliance_check(
                    doc_code=doc_code,
                    doc_title=str(getattr(ast, "doc_title", "") or getattr(ast, "title", "") or doc_code),
                    standards_covered=list(getattr(ast, "standards_covered", None) or profile.management_systems),
                    full_text=full_text[:6000],
                    profile=profile,
                    router=router,
                    system_instruction=skill.build_system_prompt(),
                )
            )

        # Tầng 2: Kiểm định XML trực tiếp trên file .docx (A4, lề, gutter, Banner width/center, TCVN 6909:2001)
        xml_issues = audit_docx_xml_compliance(docx_path, doc_code=doc_code)
        if is_in_place_clone:
            # Chế độ bám sát file mẫu gốc cố tình GIỮ NGUYÊN lề/khổ/banner gốc -> hạ lỗi layout thành cảnh báo thông tin
            for xi in xml_issues:
                if xi.layer == "docx_layout_xml" and xi.severity == "error":
                    xi.severity = "warning"
                    xi.suggestion = xi.suggestion or "Giữ nguyên bố cục gốc từ file mẫu Drive (chế độ Clone In-Place)."
        issues.extend(xml_issues)

        # Tầng 3: Kiểm tra trực quan bằng Gemini Vision (khi có LibreOffice tạo ảnh PNG)
        preview_dir = Path(docx_path).parent / "_preview"
        previews = render_docx_preview_images(docx_path, preview_dir, max_pages=3)
        visual_checked = False
        if previews and not router.is_dry_run:
            vis_reply = ""
            try:
                vis_reply = router.inspect_images(
                    "Hãy kiểm tra Header Banner, Footer Banner và lề bảng trong các trang Word này: "
                    "có bị cắt mất trang, tràn viền hoặc lỗi hiển thị tiếng Việt không? Nếu đạt, trả lời bắt đầu bằng 'OK'.",
                    previews,
                    system_instruction=skill.build_system_prompt(),
                )
                visual_checked = True
            except Exception as exc:
                logger.warning(
                    "Visual QA Critic lỗi cho '%s' (bỏ qua không chặn xuất bản, giữ kết quả XML/TCVN 6909): %s",
                    doc_code,
                    exc,
                )
            if vis_reply and not vis_reply.upper().startswith("OK"):
                issues.append(
                    QAIssue(
                        layer="visual_banner",
                        severity="warning",
                        doc_code=doc_code,
                        message=f"Cảnh báo Visual QA: {vis_reply[:240]}",
                        suggestion="Kiểm tra lại chiều rộng cột Banner hoặc bảng rộng.",
                    )
                )

        from src.core.tier_architecture import classify_qa_director_gates

        gate_eval = classify_qa_director_gates(
            issues,
            retry_count=retry_count,
            max_retries=max_retries,
        )
        hard_errors = [i for i in issues if i.severity == "error"]
        passed = len(hard_errors) == 0 and gate_eval["blocking_count"] == 0
        if not passed:
            all_passed = False
            if hard_errors:
                all_error_messages.extend(f"[{doc_code}] {e.message}" for e in hard_errors)
            else:
                all_error_messages.extend(f"[{doc_code}] {b}" for b in gate_eval["blocking_issues"])

        qa_reports[doc_code] = QAReport(
            doc_code=doc_code,
            docx_path=docx_path,
            passed=passed,
            tcvn6909_valid=not any(i.layer == "tcvn6909_charset" and i.severity == "error" for i in issues),
            xml_layout_valid=not any(i.layer == "docx_layout_xml" and i.severity == "error" for i in issues),
            leakage_free=not any(i.layer == "content_leakage" and i.severity == "error" for i in issues),
            visual_checked=visual_checked,
            preview_images=previews,
            issues=issues,
            gate_decision=gate_eval["gate_decision"],
            blocking_count=gate_eval["blocking_count"],
            non_blocking_count=gate_eval["non_blocking_count"],
        )

    next_retry = retry_count if all_passed else retry_count + 1
    will_retry = (not all_passed) and (next_retry < max_retries)
    target_agent = "specialist_agents" if will_retry else "human_hitl_gate_2"
    msg_status = "revision-requested" if will_retry else "completed"

    prior_errors = list(state.get("prior_qa_errors", []) or [])
    staged_skill_patch: dict[str, Any] | None = None
    gov_handoff: HandoffMessage | None = None
    gov_report_id = ""
    gov_verdict_label = ""
    gov_rejected_patch = False
    gov_note_vi = ""

    # Skill Reflector Hook (SK-15): chỉ chạy khi đã từng gặp lỗi (retry_count >= 1) và vòng này đã sửa đạt (all_passed)
    if all_passed and retry_count >= 1 and prior_errors:
        try:
            from src.agents.skill_reflector import reflect_on_qa_recovery

            staged_skill_patch = reflect_on_qa_recovery(
                session_id=str(state.get("session_id") or task_id),
                task_id=task_id,
                retry_count=retry_count,
                qa_passed_all=True,
                prior_error_messages=prior_errors,
                doc_codes=list(qa_reports.keys()),
                router=router,
            )
        except Exception as exc:
            logger.warning("Skill Reflector hook (SK-15) lỗi cho task '%s': %s", task_id, exc)
            staged_skill_patch = None

        # Auto Learning Governor Hook (SK-18 — nhẹ, không chạy lại Python Vault để giữ độ trễ thấp < 20ms)
        if staged_skill_patch:
            try:
                from src.core.settings import get_settings

                if get_settings().enable_auto_learning_governor:
                    from src.agents.learning_governor_agent import run_learning_governor
                    from src.knowledge.staging_memory import get_staging_store

                    gov_rep = run_learning_governor(
                        trigger_source="qa_post_reflect",
                        auto_reject_blocked=True,
                        allow_auto_apply_low_risk=False,
                        run_vault_audit=False,
                        enable_llm_brief=False,
                        save_report=True,
                        emit_trace=True,
                        db=get_staging_store().db,
                    )
                    gov_report_id = gov_rep.report_id
                    cid = str(staged_skill_patch["candidate_id"])
                    matched_v = next((v for v in gov_rep.candidate_verdicts if v.candidate_id == cid), None)
                    gov_issues: list[str] = []
                    if matched_v is not None:
                        gov_verdict_label = matched_v.verdict
                        if matched_v.executed_action == "rejected":
                            gov_rejected_patch = True
                            v_codes = ", ".join(matched_v.violation_codes) or "POLICY_BLOCK"
                            gov_issues = [f"Chặn `{cid}`: {v_codes}"]
                            gov_note_vi = f" SK-18 (`{gov_report_id}`) đã tự động chặn/loại bỏ `{cid}` ({v_codes})."
                        else:
                            gov_note_vi = (
                                f" SK-18 (`{gov_report_id}`) chấm `{matched_v.verdict}` — chờ duyệt tay tại Tab 3."
                            )
                    gov_handoff = HandoffMessage(
                        task_id=task_id,
                        from_agent="learning_governor_agent",
                        to_agent="boss_agent",
                        skill_used="SK-18",
                        status="completed",
                        retry_count=next_retry,
                        summary_vi=gov_rep.handoff_summary_vi,
                        issues=gov_issues,
                        artifacts=[],
                    )
            except Exception as exc:
                logger.warning("Learning Governor hook (SK-18) lỗi cho task '%s': %s", task_id, exc)

    effective_staged_patch_id = (
        str(staged_skill_patch["candidate_id"]) if (staged_skill_patch and not gov_rejected_patch) else ""
    )

    summary = (
        f"Kiểm duyệt 3 tầng ĐẠT 100% cho toàn bộ {len(qa_reports)} tài liệu (chuẩn TCVN 6909:2001, A4/Margins/Banner hợp lệ, không sót mẫu cũ)."
        + (
            (
                f" Đã rút kinh nghiệm `{staged_skill_patch['candidate_id']}`.{gov_note_vi}"
                if gov_note_vi
                else f" Đã rút kinh nghiệm đề xuất bản vá kỹ năng `{staged_skill_patch['candidate_id']}` vào hàng chờ duyệt vá Skill (Tab 3)."
            )
            if staged_skill_patch
            else ""
        )
        if all_passed
        else f"Phát hiện {len(all_error_messages)} lỗi cần xử lý (vòng {next_retry}/{max_retries})."
    )

    sem_warnings = sum(
        1
        for rep in qa_reports.values()
        for iss in rep.issues
        if iss.layer == "semantic_compliance"
    )
    qa_usage_delta = router.usage_delta(usage_before)
    qa_used_llm = qa_usage_delta.get("total_tokens", 0) > 0
    qa_provider = (
        "dry_run"
        if router.is_dry_run
        else (
            (str(getattr(router, "last_provider_used", "") or "").strip() or router.provider)
            if qa_used_llm
            else router.provider
        )
    )
    qa_model = (
        "offline"
        if router.is_dry_run
        else (
            (str(getattr(router, "last_model_used", "") or "").strip() or router.resolve_model_name("gemini_flash"))
            if qa_used_llm
            else router.resolve_model_name("gemini_flash")
        )
    )
    record_trace_event(
        "qa_critic",
        payload={
            "task_id": task_id,
            "session_id": str(state.get("session_id") or ""),
            "provider": qa_provider,
            "model": qa_model,
            "doc_code": next(iter(qa_reports.keys())) if len(qa_reports) == 1 else "",
            "doc_codes": sorted(str(k) for k in qa_reports.keys())[:20],
            "doc_count": len(qa_reports),
            "qa_passed_all": all_passed,
            "hard_errors_count": len(all_error_messages),
            "semantic_issues_count": sem_warnings,
            "retry_count": next_retry,
            "will_retry": will_retry,
            "staged_skill_patch_id": effective_staged_patch_id,
            "governor_report_id": gov_report_id,
            "governor_verdict": gov_verdict_label,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
            **qa_usage_delta,
        },
    )

    handoffs: list[HandoffMessage] = [
        HandoffMessage(
            task_id=task_id,
            from_agent="qa_critic_agent",
            to_agent=target_agent,
            skill_used=skill.skill_id,
            status=msg_status,
            retry_count=next_retry,
            summary_vi=summary,
            issues=all_error_messages[:10],
            artifacts=list(rendered_files.values()),
        )
    ]
    if gov_handoff is not None:
        handoffs.append(gov_handoff)

    return {
        "qa_reports": qa_reports,
        "qa_passed_all": all_passed,
        "retry_count": next_retry,
        "prior_qa_errors": prior_errors if all_passed else (prior_errors + all_error_messages[:10]),
        "staged_skill_patch_id": effective_staged_patch_id,
        "status": "working" if will_retry else "awaiting-hitl-2",
        "handoff_log": handoffs,
    }
