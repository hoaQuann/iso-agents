"""Agent 8: Drive-to-Markdown Knowledge Conversion Agent (Tổ hợp SK-02 + SK-13 + SK-04)."""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from src.agents.llm_modality_router_agent import detect_file_modality_and_route_llm
from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.settings import PROJECT_ROOT, get_settings
from src.core.skill_loader import get_skill_registry
from src.tools.markdown_converter import (
    build_frontmatter_markdown,
    convert_file_to_structured_markdown,
)


def _safe_md_filename(rel_path: str) -> str:
    stem = Path(rel_path).with_suffix("").as_posix().replace("/", "__")
    cleaned = re.sub(r"[^0-9A-Za-zÀ-ỹ_\-]+", "_", stem).strip("_")
    return f"{cleaned[:100] or 'doc'}.md"


def run_drive_file_to_markdown_agent(
    local_file: Path,
    *,
    drive_file_id: str,
    rel_path: str,
    asset_role: str,
    target_bucket: str = "",
    legal_domain: str = "",
    bucket_classifier: Callable[[str], str] | None = None,
    legal_domain_classifier: Callable[[str], str] | None = None,
    save_markdown_copy: bool = True,
    router: GeminiRouter | None = None,
) -> dict[str, Any]:
    """Chạy dây chuyền Agent 9 (SK-14 nhận diện tag & định tuyến LLM) -> Agent 8 (SK-13 chuyển đổi sang Markdown chuẩn TCVN 6909:2001 kèm YAML Frontmatter)."""
    skill = get_skill_registry().get("SK-13")
    llm = router or get_gemini_router()

    # Bước 1: Agent 9 (SK-14) nhận diện tag định dạng & quyết định giữ Ollama Local hay tự chuyển sang Gemini Native PDF OCR
    routing_decision = detect_file_modality_and_route_llm(local_file, default_provider=llm.provider)

    # Bước 2: Agent 8 (SK-13) thực thi chuyển đổi theo quyết định của Agent 9
    conv = convert_file_to_structured_markdown(
        local_file,
        router=llm,
        system_instruction=skill.build_system_prompt(),
        routing_decision=routing_decision,
    )
    if not conv.markdown_body.strip():
        return {
            "success": False,
            "markdown_document": "",
            "markdown_body": "",
            "target_bucket": target_bucket,
            "legal_domain": legal_domain,
            "converter_engine": conv.converter_engine,
            "used_gemini_ocr": conv.used_gemini_ocr,
            "ocr_is_complete": conv.ocr_is_complete,
            "ocr_missing_pages": list(conv.ocr_missing_pages),
            "ocr_report": dict(conv.ocr_report),
            "modality_tag": routing_decision.modality_tag,
            "routed_llm_provider": routing_decision.selected_llm_provider,
            "auto_switched_provider": routing_decision.auto_switched_provider,
            "routing_reason": routing_decision.reason_vi,
            "detected_references": [],
            "content_sha256": "",
            "saved_markdown_path": "",
        }

    content_sha256 = hashlib.sha256(conv.markdown_body.encode("utf-8")).hexdigest()
    resolved_bucket = target_bucket or (
        bucket_classifier(conv.markdown_body) if bucket_classifier else "kb_iso_standards"
    )
    resolved_legal_domain = legal_domain
    if asset_role == "vietnam_law" and not resolved_legal_domain:
        resolved_legal_domain = (
            legal_domain_classifier(conv.markdown_body) if legal_domain_classifier else "general"
        )

    # Nhận diện mã tiêu chuẩn / văn bản luật có trong nội dung để gắn metadata frontmatter
    detected_refs = list(
        dict.fromkeys(
            re.findall(
                r"(?:ISO(?:/IEC)?\s*\d+(?::\d{4})?|TCVN\s*\d+(?::\d{4})?|QCVN\s*[\d\-]+(?::\d{4})?(?:/[A-Z]+)?|\d+/\d{4}/(?:QH\d+|NĐ-CP|TT-[A-Z]+))",
                conv.markdown_body[:4000],
                flags=re.IGNORECASE,
            )
        )
    )[:12]

    meta: dict[str, Any] = {
        "drive_file_id": drive_file_id,
        "drive_path": rel_path,
        "asset_role": asset_role,
        "target_bucket": resolved_bucket,
        "modality_tag": routing_decision.modality_tag,
        "routed_llm_provider": routing_decision.selected_llm_provider,
        "auto_switched_provider": routing_decision.auto_switched_provider,
        "converter_engine": conv.converter_engine,
        "used_gemini_ocr": conv.used_gemini_ocr,
        "ocr_is_complete": conv.ocr_is_complete,
        "ocr_missing_pages": list(conv.ocr_missing_pages),
        "detected_references": detected_refs,
        "content_sha256": content_sha256,
    }
    if asset_role == "vietnam_law":
        meta["legal_domain"] = resolved_legal_domain or "general"
        meta["effective_status"] = "in_force"

    full_markdown = build_frontmatter_markdown(markdown_body=conv.markdown_body, metadata=meta)

    saved_path_str = ""
    if save_markdown_copy:
        settings = get_settings()
        base_dir = (
            settings.resolved_output_dir / "_converted_markdown"
            if settings.is_vercel
            else PROJECT_ROOT / "knowledge_base" / "_converted_markdown"
        )
        out_dir = base_dir / resolved_bucket
        out_dir.mkdir(parents=True, exist_ok=True)
        out_file = out_dir / _safe_md_filename(rel_path)
        out_file.write_text(full_markdown, encoding="utf-8")
        saved_path_str = str(out_file)

    return {
        "success": True,
        "markdown_document": full_markdown,
        "markdown_body": conv.markdown_body,
        "target_bucket": resolved_bucket,
        "legal_domain": resolved_legal_domain,
        "modality_tag": routing_decision.modality_tag,
        "routed_llm_provider": routing_decision.selected_llm_provider,
        "auto_switched_provider": routing_decision.auto_switched_provider,
        "routing_reason": routing_decision.reason_vi,
        "converter_engine": conv.converter_engine,
        "used_gemini_ocr": conv.used_gemini_ocr,
        "ocr_is_complete": conv.ocr_is_complete,
        "ocr_missing_pages": list(conv.ocr_missing_pages),
        "ocr_report": dict(conv.ocr_report),
        "detected_references": detected_refs,
        "content_sha256": content_sha256,
        "saved_markdown_path": saved_path_str,
    }
