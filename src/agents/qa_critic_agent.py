"""Agent 6: QA & Visual Compliance Critic Agent (Skill SK-10 — Vòng lặp kiểm duyệt 3 tầng, tối đa 3 vòng)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.core.guardrails import check_template_leakage, extract_all_text_from_ast, verify_company_consistency
from src.core.llm_router import get_gemini_router
from src.core.settings import load_yaml_config
from src.core.skill_loader import get_skill_registry
from src.core.state import HandoffMessage, ISOAgentGraphState, QAIssue, QAReport
from src.formatting.tcvn6909_docx_engine import audit_docx_xml_compliance
from src.formatting.visual_preview import render_docx_preview_images


def run_qa_critic_agent(state: ISOAgentGraphState) -> dict[str, Any]:
    """Kiểm duyệt 3 tầng: (1) Nội dung & Template Leakage, (2) Mã hóa TCVN 6909:2001 & XML Word, (3) Visual Banner."""
    task_id = state["task_id"]
    profile = state["company_profile"]
    asts = state.get("drafted_asts", {})
    rendered_files = state.get("rendered_files", {})
    retry_count = int(state.get("retry_count", 0))
    max_retries = int(state.get("max_retries", 3))

    skill = get_skill_registry().get("SK-10")
    field_cfg = load_yaml_config("field_applicability.yaml").get("document_types", {})
    router = get_gemini_router()

    qa_reports: dict[str, QAReport] = {}
    all_passed = True
    all_error_messages: list[str] = []

    for doc_code, docx_path in rendered_files.items():
        ast = asts.get(doc_code)
        issues: list[QAIssue] = []

        # Tầng 1: Kiểm tra chống rò rỉ tên doanh nghiệp mẫu cũ & đối chiếu thông tin CompanyProfile
        if ast is not None:
            full_text = extract_all_text_from_ast(ast)
            issues.extend(
                check_template_leakage(
                    full_text,
                    doc_code=doc_code,
                    legacy_company_names=ast.legacy_names_to_check,
                )
            )
            req_fields = list(field_cfg.get(ast.doc_type, {}).get("required_fields", []))
            issues.extend(
                verify_company_consistency(
                    full_text,
                    profile,
                    doc_code=doc_code,
                    required_fields=req_fields,
                )
            )

        # Tầng 2: Kiểm định XML trực tiếp trên file .docx (A4, lề, gutter, Banner width/center, TCVN 6909:2001)
        xml_issues = audit_docx_xml_compliance(docx_path, doc_code=doc_code)
        issues.extend(xml_issues)

        # Tầng 3: Kiểm tra trực quan bằng Gemini Vision (khi có LibreOffice tạo ảnh PNG)
        preview_dir = Path(docx_path).parent / "_preview"
        previews = render_docx_preview_images(docx_path, preview_dir, max_pages=3)
        visual_checked = False
        if previews and not router.is_dry_run:
            visual_checked = True
            vis_reply = router.inspect_images(
                "Hãy kiểm tra Header Banner, Footer Banner và lề bảng trong các trang Word này: "
                "có bị cắt mất trang, tràn viền hoặc lỗi hiển thị tiếng Việt không? Nếu đạt, trả lời bắt đầu bằng 'OK'.",
                previews,
                system_instruction=skill.build_system_prompt(),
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

        hard_errors = [i for i in issues if i.severity == "error"]
        passed = len(hard_errors) == 0
        if not passed:
            all_passed = False
            all_error_messages.extend(f"[{doc_code}] {e.message}" for e in hard_errors)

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
        )

    next_retry = retry_count if all_passed else retry_count + 1
    will_retry = (not all_passed) and (next_retry < max_retries)
    target_agent = "specialist_agents" if will_retry else "human_hitl_gate_2"
    msg_status = "revision-requested" if will_retry else "completed"

    summary = (
        f"Kiểm duyệt 3 tầng ĐẠT 100% cho toàn bộ {len(qa_reports)} tài liệu (chuẩn TCVN 6909:2001, A4/Margins/Banner hợp lệ, không sót mẫu cũ)."
        if all_passed
        else f"Phát hiện {len(all_error_messages)} lỗi cần xử lý (vòng {next_retry}/{max_retries})."
    )

    return {
        "qa_reports": qa_reports,
        "qa_passed_all": all_passed,
        "retry_count": next_retry,
        "status": "working" if will_retry else "awaiting-hitl-2",
        "handoff_log": [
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
        ],
    }
