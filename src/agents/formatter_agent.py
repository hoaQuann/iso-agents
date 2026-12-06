"""Agent 5: TCVN 6909:2001 Document Formatter & Renderer Agent (Skill SK-09)."""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from src.core.settings import get_settings
from src.core.skill_loader import get_skill_registry
from src.core.state import DocumentBlock, HandoffMessage, ISOAgentGraphState
from src.formatting.org_chart_renderer import render_org_tree_png
from src.formatting.tcvn6909_docx_engine import TCVN6909DocxEngine

logger = logging.getLogger("iso_agent.formatter")


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/:*?"<>|]+', "_", name).strip(" ._")
    return cleaned[:90] or "Tai_Lieu_ISO"


def run_formatter_agent(state: ISOAgentGraphState) -> dict[str, Any]:
    """Chuẩn hóa TCVN 6909:2001, vẽ sơ đồ cây tổ chức (nếu có) và dựng toàn bộ file .docx chuẩn ISO."""
    task_id = state["task_id"]
    profile = state["company_profile"]
    asts = state.get("drafted_asts", {})
    retry_count = int(state.get("retry_count", 0))
    skill = get_skill_registry().get("SK-09")

    settings = get_settings()
    project_folder = f"{task_id}_{_safe_filename(profile.company_short_name)}"
    out_root = settings.resolved_output_dir / project_folder
    out_root.mkdir(parents=True, exist_ok=True)

    # Nếu có OrgTree -> vẽ sơ đồ cây cơ cấu tổ chức PNG để nhúng tự động vào Sổ tay hệ thống
    org_png_path: Path | None = None
    if profile.org_tree and profile.org_tree.nodes:
        org_png_path = render_org_tree_png(
            profile.org_tree,
            out_root / "_assets" / "so_do_co_cau_to_chuc.png",
            title=f"SƠ ĐỒ CƠ CẤU TỔ CHỨC - {profile.company_short_name.upper()}",
        )

    engine = TCVN6909DocxEngine()
    rendered_files: dict[str, str] = dict(state.get("rendered_files", {}))

    for doc_code, ast in asts.items():
        ast_to_render = ast.model_copy(deep=True)
        target_dir = out_root / (ast_to_render.output_subfolder or "00_Chung")
        target_dir.mkdir(parents=True, exist_ok=True)

        # Phương án A: Clone nguyên file .docx mẫu gốc & áp dụng TemplateEditPlan in-place (giữ nguyên layout XML!)
        if ast_to_render.template_mode_in_place and ast_to_render.source_template_local_path:
            src_tpl = Path(ast_to_render.source_template_local_path)
            if src_tpl.is_file():
                from src.formatting.docx_template_tailor import (
                    TemplateEditPlan,
                    clone_and_apply_template_edits,
                )
                from src.formatting.tcvn6909_validator import normalize_tcvn6909

                plan_obj = (
                    TemplateEditPlan.model_validate_json(ast_to_render.template_edit_plan_json)
                    if ast_to_render.template_edit_plan_json
                    else TemplateEditPlan()
                )
                orig_stem = Path(ast_to_render.source_template_filename or src_tpl.name).stem
                clean_stem = _safe_filename(normalize_tcvn6909(orig_stem))
                out_path = target_dir / f"{clean_stem}.docx"
                clone_and_apply_template_edits(
                    src_tpl,
                    out_path,
                    plan_obj,
                    target_company_name=profile.company_full_name,
                )
                # Tự học bản đồ slot theo SHA-256 khi file được LLM may đo thành công (Tầng 2 Tự Học)
                if ast_to_render.drafted_by == "template_clone_llm":
                    try:
                        from src.formatting.docx_edit_delta import (
                            compute_file_sha256,
                            infer_slot_map_from_tailored_docx,
                        )
                        from src.knowledge.learning_store import get_learning_store

                        learned_map, total_slots = infer_slot_map_from_tailored_docx(src_tpl, out_path, profile)
                        if learned_map:
                            get_learning_store().upsert_template_slot_map(
                                template_sha256=compute_file_sha256(src_tpl),
                                template_name=ast_to_render.source_template_filename or src_tpl.name,
                                slot_map=learned_map,
                                total_slots=total_slots,
                                verified_by="auto_llm",
                            )
                    except Exception as exc:
                        logger.debug("Bỏ qua lưu template_slot_map cho '%s': %s", doc_code, exc)
                rendered_files[doc_code] = str(out_path)
                continue

        # Tự động nhúng hình ảnh sơ đồ cây tổ chức & lưu đồ sản xuất vào Sổ tay (ims_manual)
        if ast_to_render.doc_type == "ims_manual":
            if org_png_path and org_png_path.exists():
                already_has_org = any(b.image_path == str(org_png_path) for b in ast_to_render.blocks)
                if not already_has_org:
                    # Chèn ngay sau mục Sơ đồ cơ cấu tổ chức
                    insert_idx = len(ast_to_render.blocks)
                    for i, blk in enumerate(ast_to_render.blocks):
                        if "cơ cấu tổ chức" in blk.text.lower():
                            insert_idx = min(len(ast_to_render.blocks), i + 3)
                            break
                    ast_to_render.blocks.insert(
                        insert_idx,
                        DocumentBlock(
                            block_type="image",
                            image_path=str(org_png_path),
                            image_caption=f"Hình 1: Biểu đồ cây cơ cấu tổ chức của {profile.company_full_name}",
                        ),
                    )
            if profile.production_flowchart_image_path and Path(profile.production_flowchart_image_path).exists():
                p_img = str(profile.production_flowchart_image_path)
                if not any(b.image_path == p_img for b in ast_to_render.blocks):
                    ast_to_render.blocks.insert(
                        max(0, len(ast_to_render.blocks) - 2),
                        DocumentBlock(
                            block_type="image",
                            image_path=p_img,
                            image_caption=f"Hình 2: Lưu đồ sản xuất của {profile.company_full_name}",
                        ),
                    )

        fname = f"{_safe_filename(doc_code)}_{_safe_filename(ast_to_render.doc_title)}.docx"
        rendered_path = engine.render(ast_to_render, target_dir / fname)
        rendered_files[doc_code] = str(rendered_path)

    return {
        "rendered_files": rendered_files,
        "output_directory": str(out_root),
        "status": "working",
        "handoff_log": [
            HandoffMessage(
                task_id=task_id,
                from_agent="formatter_agent",
                to_agent="qa_critic_agent",
                skill_used=skill.skill_id,
                status="completed",
                retry_count=retry_count,
                summary_vi=f"Đã kết xuất {len(rendered_files)} file Word (.docx) chuẩn TCVN 6909:2001 vào {out_root.name}.",
                artifacts=list(rendered_files.values()),
            )
        ],
    }
