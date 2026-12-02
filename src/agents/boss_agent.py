"""Agent 2: Boss / IMS Integration Planner Agent (Skill SK-03)."""

from __future__ import annotations

import re
from typing import Any

from src.agents.sub_agent_runner import plan_bounded_subtasks
from src.core.llm_router import get_gemini_router
from src.core.settings import load_yaml_config
from src.core.skill_loader import get_skill_registry
from src.core.state import (
    CompanyProfile,
    DeduplicatedItem,
    DeliverableMode,
    DocumentPlanItem,
    HandoffMessage,
    IntegrationPreference,
    ISOAgentGraphState,
    MasterDocumentPlan,
)
from src.knowledge.rag_pipeline import get_rag_pipeline
from src.protocols.mcp_client import DriveMCPClient


def _slug_code(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]+", "-", raw.upper()).strip("-")
    return cleaned[:16] or "STD"


def _applicable_fields_for(doc_type: str) -> list[str]:
    cfg = load_yaml_config("field_applicability.yaml")
    entry = cfg.get("document_types", {}).get(doc_type, {})
    return list(entry.get("required_fields", [])) + list(entry.get("optional_fields", []))


def build_deterministic_master_plan(profile: CompanyProfile) -> MasterDocumentPlan:
    """Xây dựng Ma trận kế hoạch hồ sơ IMS chuẩn mực (Gộp quy trình chung HLS, lược bỏ trùng lặp, giữ riêng đặc thù)."""
    modes = set(profile.deliverable_modes)
    systems = list(profile.management_systems)
    tools = list(profile.productivity_tools)
    conformities = list(profile.conformity_standards)

    is_ims = len(systems) >= 2 and profile.integration_preference == IntegrationPreference.AUTO_INTEGRATE
    docs: list[DocumentPlanItem] = []
    dedups: list[DeduplicatedItem] = []

    # --------------------------------------------------------------------------
    # NHÁNH 1: TƯ VẤN, XÂY DỰNG VÀ ÁP DỤNG BỘ TÀI LIỆU
    # --------------------------------------------------------------------------
    if DeliverableMode.CONSULTING_DOCS in modes:
        if systems:
            sys_tag = "IMS" if is_ims else _slug_code(systems[0])
            sys_label = " + ".join(systems)

            # 1. Quyết định ban hành & Thành lập Ban ISO
            docs.append(
                DocumentPlanItem(
                    doc_code=f"QD-{sys_tag}-01",
                    doc_title=f"Quyết định thành lập Ban ISO và ban hành hệ thống quản lý ({sys_label})",
                    doc_type="decision",
                    owner_specialist="specialist_iso",
                    action="MERGE" if is_ims else "TAILOR",
                    standards_covered=systems,
                    rag_buckets=["kb_iso_standards", "kb_doc_control_and_ims"],
                    applicable_fields=_applicable_fields_for("decision"),
                    drive_folder_hint="01_He_Thong_IMS",
                    rationale="Quyết định pháp lý nội bộ xác lập phạm vi, Ban ISO và hiệu lực áp dụng.",
                )
            )

            # 2. Sổ tay Hệ thống (Gộp 1 Sổ tay IMS nếu >= 2 chuẩn)
            docs.append(
                DocumentPlanItem(
                    doc_code=f"ST-{sys_tag}-01",
                    doc_title=(
                        f"Sổ tay Hệ thống Quản lý Tích hợp ({sys_label})"
                        if is_ims
                        else f"Sổ tay Hệ thống Quản lý {systems[0]}"
                    ),
                    doc_type="ims_manual",
                    owner_specialist="specialist_iso",
                    action="MERGE" if is_ims else "TAILOR",
                    standards_covered=systems,
                    rag_buckets=["kb_iso_standards", "kb_doc_control_and_ims", "kb_vietnam_laws"],
                    applicable_fields=_applicable_fields_for("ims_manual"),
                    drive_folder_hint="01_He_Thong_IMS",
                    rationale="Tài liệu cấp 1 tích hợp chính sách, cơ cấu tổ chức, phạm vi, lưu đồ sản xuất và tương tác quá trình.",
                )
            )

            # 3. Quy trình kiểm soát dùng chung theo HLS (Gộp thành 1 nếu is_ims, lược bỏ trùng lặp)
            common_procs = [
                ("QT-IMS-01" if is_ims else f"QT-{sys_tag}-01", "Quy trình Kiểm soát Thông tin dạng văn bản (Tài liệu & Hồ sơ)", "Điều khoản 7.5"),
                ("QT-IMS-02" if is_ims else f"QT-{sys_tag}-02", "Quy trình Đánh giá Nội bộ, Xem xét Lãnh đạo & Hành động Khắc phục", "Điều khoản 9.2, 9.3 & 10.2"),
            ]
            for code, title, clause_note in common_procs:
                docs.append(
                    DocumentPlanItem(
                        doc_code=code,
                        doc_title=f"{title} ({sys_label})" if is_ims else title,
                        doc_type="procedure_common",
                        owner_specialist="specialist_iso",
                        action="MERGE" if is_ims else "TAILOR",
                        standards_covered=systems,
                        rag_buckets=["kb_iso_standards", "kb_doc_control_and_ims"],
                        applicable_fields=_applicable_fields_for("procedure_common"),
                        drive_folder_hint="01_He_Thong_IMS",
                        rationale=f"Gộp quy trình kiểm soát chung theo Cấu trúc bậc cao HLS ({clause_note}).",
                    )
                )

            if is_ims:
                for extra_std in systems[1:]:
                    dedups.append(
                        DeduplicatedItem(
                            removed_doc_title=f"Quy trình Kiểm soát Tài liệu & Hồ sơ riêng ({extra_std})",
                            standard_source=extra_std,
                            merged_into_doc_code="QT-IMS-01",
                            reason="Trùng lặp về kiểm soát thông tin dạng văn bản (HLS Điều 7.5) — đã tích hợp vào QT-IMS-01.",
                        )
                    )
                    dedups.append(
                        DeduplicatedItem(
                            removed_doc_title=f"Quy trình Đánh giá nội bộ & Xem xét lãnh đạo riêng ({extra_std})",
                            standard_source=extra_std,
                            merged_into_doc_code="QT-IMS-02",
                            reason="Trùng lặp về đánh giá nội bộ & xem xét lãnh đạo (HLS Điều 9.2/9.3/10.2) — đã tích hợp vào QT-IMS-02.",
                        )
                    )

            # 4. Quy trình Sản xuất / Quá trình cốt lõi (gắn Lưu đồ sản xuất & diện tích xưởng)
            docs.append(
                DocumentPlanItem(
                    doc_code=f"QT-SX-01",
                    doc_title="Quy trình Sản xuất, Kiểm soát Quá trình và Ma trận Rủi ro / Kiểm soát",
                    doc_type="procedure_production",
                    owner_specialist="specialist_iso",
                    action="TAILOR",
                    standards_covered=systems,
                    rag_buckets=["kb_iso_standards", "kb_doc_control_and_ims"],
                    applicable_fields=_applicable_fields_for("procedure_production"),
                    drive_folder_hint="02_ISO_9001",
                    rationale="Bám sát Lưu đồ sản xuất, diện tích nhà xưởng và yêu cầu đặc thù của từng tiêu chuẩn áp dụng.",
                )
            )

        # 5. Công cụ cải tiến Năng suất Chất lượng (NSCL)
        if tools:
            tools_label = ", ".join(tools)
            docs.append(
                DocumentPlanItem(
                    doc_code="QT-NSCL-01",
                    doc_title=f"Quy chế và Kế hoạch triển khai Công cụ Cải tiến NSCL ({tools_label})",
                    doc_type="productivity_tool",
                    owner_specialist="specialist_productivity",
                    action="TAILOR",
                    standards_covered=tools,
                    rag_buckets=["kb_productivity_tools", "kb_doc_control_and_ims"],
                    applicable_fields=_applicable_fields_for("productivity_tool"),
                    drive_folder_hint="04_Cong_Cu_NSCL",
                    rationale="Triển khai đồng bộ các công cụ cải tiến NSCL theo từng phòng ban & phân xưởng.",
                )
            )
            if systems:
                dedups.append(
                    DeduplicatedItem(
                        removed_doc_title="Quy trình Kiểm soát tài liệu riêng cho nhóm 5S/Kaizen/KPI",
                        standard_source=tools_label,
                        merged_into_doc_code=f"QT-{'IMS' if is_ims else _slug_code(systems[0])}-01",
                        reason="Sử dụng chung hệ thống kiểm soát tài liệu của bộ ISO để tránh cồng kềnh.",
                    )
                )

        # 6. Hợp chuẩn (TCVN) / Hợp quy (QCVN) — TÁCH RIÊNG TỪNG MÃ TIÊU CHUẨN/QUY CHUẨN
        for idx, item in enumerate(conformities, start=1):
            prefix = "HQ" if "QCVN" in item.standard_code.upper() or "Hợp quy" in item.conformity_type.value else "HC"
            code = f"{prefix}-{_slug_code(item.standard_code)}-{idx:02d}"
            rag_list = ["kb_conformity_regulations", "kb_vietnam_laws"]
            if "PT5" in item.assessment_method.upper() or "5" in item.assessment_method:
                rag_list.append("kb_iso_standards")
            docs.append(
                DocumentPlanItem(
                    doc_code=code,
                    doc_title=f"Hồ sơ {item.conformity_type.value} theo {item.standard_code} — {item.product_scope}",
                    doc_type="conformity_dossier",
                    owner_specialist="specialist_conformity",
                    action="CREATE",
                    standards_covered=[item.standard_code],
                    rag_buckets=rag_list,
                    applicable_fields=_applicable_fields_for("conformity_dossier"),
                    drive_folder_hint="05_Hop_Chuan_Hop_Quy",
                    rationale=f"Tách riêng hồ sơ công bố/chứng nhận cho {item.standard_code} ({item.assessment_method}).",
                )
            )

    # --------------------------------------------------------------------------
    # NHÁNH 2: ĐÀO TẠO NHẬN THỨC CHUNG, ĐÁNH GIÁ NỘI BỘ & CHUYÊN ĐỀ KHÁC
    # --------------------------------------------------------------------------
    if DeliverableMode.TRAINING_AUDIT in modes:
        topics = ", ".join(profile.training_contents) if profile.training_contents else "Nhận thức chung & Đánh giá nội bộ"
        rag_tr = ["kb_training_audit"]
        if systems:
            rag_tr.append("kb_iso_standards")
        if tools:
            rag_tr.append("kb_productivity_tools")

        docs.append(
            DocumentPlanItem(
                doc_code="DT-ISO-01",
                doc_title=f"Chương trình và Tài liệu Đào tạo ({topics})",
                doc_type="training_material",
                owner_specialist="specialist_training",
                action="TAILOR",
                standards_covered=systems + tools,
                rag_buckets=rag_tr,
                applicable_fields=_applicable_fields_for("training_material"),
                drive_folder_hint="06_Dao_Tao_Danh_Gia",
                rationale="Giáo trình đào tạo bám sát phạm vi hoạt động và địa điểm đào tạo thực tế.",
            )
        )
        docs.append(
            DocumentPlanItem(
                doc_code="DT-ISO-02",
                doc_title="Hồ sơ Điểm danh Học viên, Đề kiểm tra và Biên bản Hoàn thành Đào tạo",
                doc_type="training_attendance_and_record",
                owner_specialist="specialist_training",
                action="TAILOR",
                standards_covered=systems + tools,
                rag_buckets=["kb_training_audit"],
                applicable_fields=_applicable_fields_for("training_attendance_and_record"),
                drive_folder_hint="06_Dao_Tao_Danh_Gia",
                rationale="Bao gồm danh sách học viên đầy đủ; hỗ trợ giữ chỗ trống ngày đào tạo nếu chưa chốt lịch.",
            )
        )

    summary_parts = [
        f"Kế hoạch cho {profile.company_full_name}: tổng cộng {len(docs)} bộ tài liệu đầu ra.",
    ]
    if is_ims:
        summary_parts.append(
            f"Đã áp dụng chế độ Tích hợp IMS ({' + '.join(systems)}), gộp nhóm quy trình HLS và lược bỏ {len(dedups)} tài liệu trùng lặp."
        )
    if conformities:
        summary_parts.append(f"Tách riêng {len(conformities)} hồ sơ Hợp chuẩn / Hợp quy theo từng mã TCVN/QCVN.")
    if DeliverableMode.TRAINING_AUDIT in modes:
        date_note = profile.training_dates if profile.training_dates else "để trống bổ sung sau"
        summary_parts.append(f"Bao gồm bộ hồ sơ Đào tạo ({len(profile.trainees)} học viên; ngày đào tạo: {date_note}).")

    return MasterDocumentPlan(
        is_integrated_ims=is_ims,
        summary_vi=" ".join(summary_parts),
        documents=docs,
        deduplicated_items=dedups,
    )


def run_boss_agent(state: ISOAgentGraphState) -> dict[str, Any]:
    """Bước 1: Đọc cây Google Drive trước -> Tra cứu quy tắc IMS -> Lập MasterDocumentPlan chờ HITL #1."""
    task_id = state["task_id"]
    profile = state["company_profile"]
    skill = get_skill_registry().get("SK-03")
    drive = DriveMCPClient()
    rag = get_rag_pipeline()
    router = get_gemini_router()

    # 1. BẮT BUỘC đọc sơ đồ cây thư mục Google Drive trước (Tree-First)
    tree_info = drive.get_directory_tree(max_depth=5)
    ascii_tree = tree_info["ascii_tree"]
    tree_nodes = tree_info["nodes"]

    # 2. Tra cứu quy tắc tích hợp IMS trong kho kb_doc_control_and_ims
    ims_rules = rag.search_bucket(
        "kb_doc_control_and_ims",
        f"tích hợp IMS lược bỏ trùng lặp {' '.join(profile.management_systems)}",
        top_k=3,
    )

    # 3. Dựng kế hoạch cơ sở chuẩn xác theo quy tắc HLS & Field Applicability
    plan = build_deterministic_master_plan(profile)

    # 4. Nếu có Gemini API thật và có phản hồi điều chỉnh HITL #1 -> tinh chỉnh tóm tắt/kế hoạch bằng Gemini Pro
    feedback = state.get("hitl_1_feedback", "").strip()
    if not router.is_dry_run and feedback:
        rules_text = "\n".join(c.content[:400] for c in ims_rules)
        prompt = (
            f"Cập nhật kế hoạch hồ sơ sau dựa trên góp ý của người dùng: '{feedback}'.\n"
            f"Sơ đồ cây Drive hiện có:\n{ascii_tree}\n\n"
            f"Quy tắc tích hợp IMS từ RAG:\n{rules_text}\n\n"
            f"Kế hoạch hiện tại (JSON):\n{plan.model_dump_json(indent=2)}"
        )
        refined = router.generate_structured(
            prompt,
            MasterDocumentPlan,
            system_instruction=skill.build_system_prompt(),
            tier=skill.model_tier,
        )
        if refined is not None and refined.documents:
            plan = refined

    return {
        "drive_tree_text": ascii_tree,
        "drive_tree_nodes": tree_nodes,
        "master_plan": plan,
        "sub_tasks": plan_bounded_subtasks(profile, plan),
        "status": "awaiting-hitl-1",
        "handoff_log": [
            HandoffMessage(
                task_id=task_id,
                from_agent="boss_agent",
                to_agent="human_hitl_gate_1",
                skill_used=skill.skill_id,
                status="input-required",
                summary_vi=f"Đã đọc sơ đồ cây Google Drive ({tree_info['total_nodes']} mục) và lập kế hoạch {len(plan.documents)} tài liệu (lược bỏ {len(plan.deduplicated_items)} mục trùng). Chờ duyệt HITL #1.",
            )
        ],
    }
