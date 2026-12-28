"""Agent 7: Conversational Memory Agent (Skill SK-11) — Trợ lý trò chuyện Web/Telegram có trí nhớ dài hạn + 7 kho RAG + Native Tools."""

from __future__ import annotations

import json
import logging
import re
import shutil
import tempfile
import threading
import time
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

from src.core.guardrails import sanitize_prompt_input
from src.core.llm_router import GeminiRouter, get_chat_router, get_gemini_router
from src.core.settings import get_settings
from src.core.skill_loader import get_skill_registry
from src.core.telemetry import emit_agent_flow, record_trace_event
from src.core.state import (
    BannerMetadata,
    CompanyProfile,
    DocumentAST,
    DocumentBlock,
    DocumentPlanItem,
    DocumentTable,
    MasterDocumentPlan,
    ScopeInfo,
)
from src.formatting.tcvn6909_validator import normalize_tcvn6909, validate_tcvn6909
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, allowed_buckets_for_principal, get_rag_pipeline
from src.knowledge.session_compressor import build_bounded_hot_memory, maybe_compress_session_lineage
from src.knowledge.staging_memory import KnowledgeStagingStore, get_staging_store
from src.protocols.mcp_client import DriveMCPClient
from src.tools.legal_chat_tools import (
    LEGAL_CHAT_TOOL_DECLARATIONS,
    execute_audit_enterprise_legal_gap,
    execute_query_legal_vertical_and_matrix,
)
from src.tools.sales_chat_tools import (
    SALES_CHAT_TOOL_DECLARATIONS,
    SALES_ONLY_CHAT_TOOL_NAMES,
    execute_calculate_iso_quotation,
    execute_get_vietcombank_usd_rate,
    execute_list_crm_companies,
    execute_scan_product_hs_and_industry_codes,
    execute_search_sales_hs_catalog,
)

logger = logging.getLogger("iso_agent.chat_memory")

CHAT_DEPTH_PROFILES: dict[str, dict[str, int]] = {
    "fast": {
        "gemini_max_tokens": 1536,
        "ollama_max_tokens": 1024,
        "rag_top_k_per_bucket": 2,
        "rag_max_chunks": 4,
        "rag_chunk_chars": 700,
        "keep_recent_turns": 6,
        "msg_clip_chars": 800,
        "gemini_hist_chars": 5000,
        "ollama_hist_chars": 3200,
    },
    "standard": {
        "gemini_max_tokens": 3072,
        "ollama_max_tokens": 1536,
        "rag_top_k_per_bucket": 3,
        "rag_max_chunks": 6,
        "rag_chunk_chars": 1000,
        "keep_recent_turns": 8,
        "msg_clip_chars": 1100,
        "gemini_hist_chars": 8000,
        "ollama_hist_chars": 3800,
    },
    "deep": {
        "gemini_max_tokens": 6144,
        "ollama_max_tokens": 2048,
        "rag_top_k_per_bucket": 4,
        "rag_max_chunks": 10,
        "rag_chunk_chars": 1200,
        "keep_recent_turns": 10,
        "msg_clip_chars": 1600,
        "gemini_hist_chars": 12000,
        "ollama_hist_chars": 4500,
    },
}


def normalize_chat_depth(response_depth: str | None) -> str:
    val = str(response_depth or "standard").strip().lower()
    return val if val in CHAT_DEPTH_PROFILES else "standard"


TG_DOCX_OVERFLOW_THRESHOLD = 2500
TG_MOBILE_SUMMARY_MAX_CHARS = 1800
BANNED_ROBOTIC_OPENINGS_VI: tuple[str, ...] = (
    "Chào bạn, dựa trên dữ liệu",
    "Dưới đây là câu trả lời",
    "Theo thông tin được cung cấp",
    "Với tư cách là trợ lý AI",
)


def _sanitize_display_name(display_name: str | None) -> str:
    """Chuẩn hóa tên hiển thị người dùng để xưng hô thân thiện (chỉ gắn vào system_instruction, không chứa RBAC)."""
    raw = re.sub(r"[\r\n\t<>`*_]+", " ", normalize_tcvn6909(str(display_name or ""))).strip()
    raw = re.sub(r"\s+", " ", raw)
    if not raw or len(raw) < 2:
        return ""
    low = raw.lower()
    if low in {"admin", "member", "user", "_chat", "khách", "anonymous"} or low.startswith(("tg:", "usr:", "tg-")):
        return ""
    return raw[:48]


def build_telegram_persona_guidance(display_name: str = "") -> str:
    """Chỉ dẫn phong cách tiếng Việt tự nhiên & điều phối đa phương tiện riêng cho Telegram (chỉ gắn vào system_instruction)."""
    banned = ", ".join(f'"{p}..."' for p in BANNED_ROBOTIC_OPENINGS_VI)
    safe_name = _sanitize_display_name(display_name)
    addressing = (
        f"xưng **\"mình\"** hoặc **\"em\"** và gọi người dùng là **\"anh/chị\"** hoặc thân mật theo tên **`{safe_name}`** (tuyệt đối không nhắc vai trò hay RBAC)"
        if safe_name
        else "xưng **\"mình\"** hoặc **\"em\"** và gọi người dùng thân thiện là **\"anh/chị\"**"
    )
    return (
        "## Phong Cách Giao Tiếp & Đa Phương Tiện Trên Telegram (Mobile UX)\n"
        f"- **Giọng văn chuyên gia ISO Việt Nam gần gũi:** {addressing}; "
        "trả lời thẳng vào trọng tâm ngay trong **1–2 câu đầu tiên** (chuẩn TCVN 6909:2001 NFC). "
        f"**CẤM TUYỆT ĐỐI** các câu mở đầu máy móc: {banned}.\n"
        "- **Nhịp đọc trên màn hình điện thoại:** chia đoạn ngắn **2–3 dòng**, dùng gạch đầu dòng rõ ràng, **in đậm** các con số/điều khoản/kết luận then chốt, "
        "và tránh kẻ bảng Markdown quá rộng nhiều cột trên Telegram (ưu tiên danh sách gạch đầu dòng theo cặp khóa–giá trị).\n"
        "- **Khi câu hỏi còn mơ hồ hoặc thiếu dữ kiện:** trả lời rõ phần đã chắc chắn **trước**, sau đó chỉ hỏi lại **1–2 câu ngắn gọn, cụ thể** (không đoán mò và không liệt kê bảng hỏi dài).\n"
        "- **Chủ động vẽ biểu đồ (`render_chart_artifact`):** gợi ý và gọi `render_chart_artifact` khi so sánh >= 2 phương án / KPI / tiêu chuẩn, "
        "khi trình bày xu hướng, Pareto, phân bố rủi ro / lỗ hổng tuân thủ, hoặc khi trực quan hóa kết quả từ `python_tool_vault` (`run_saved_python_tool` / `run_python_analysis`). "
        "Luôn tính chính xác số liệu bằng Python Tool Vault trước khi vẽ.\n"
        f"- **Chống tràn màn hình bằng `.docx` (`export_chat_docx`):** khi phân tích chi tiết vượt `{TG_DOCX_OVERFLOW_THRESHOLD}` ký tự "
        "(quy trình đầy đủ, ma trận lỗ hổng pháp lý, checklist/báo cáo dài), chỉ gửi bản tóm tắt điều hành súc tích trên Telegram "
        f"(`<= {TG_MOBILE_SUMMARY_MAX_CHARS}` ký tự) và gọi `export_chat_docx` để xuất file `.docx` đầy đủ "
        "(truyền `embedded_chart_ids_json` nếu đã tạo biểu đồ PNG trong lượt)."
    )


def _parse_json_arg(raw: str, default: Any) -> Any:
    if raw is None:
        return default
    if not isinstance(raw, str):
        return raw
    txt = raw.strip()
    if not txt:
        return default
    try:
        return json.loads(txt)
    except Exception:
        return default


def _emit_chat_progress(progress_cb: Any, event_type: str, data: dict[str, Any]) -> None:
    if progress_cb is None:
        return
    try:
        progress_cb(event_type, data)
    except Exception as exc:
        logger.debug("Bỏ qua lỗi progress_cb(%s): %s", event_type, exc)


def _safe_chat_slug(raw: str, fallback: str = "TAI-LIEU") -> str:
    ascii_only = re.sub(r"[^A-Za-z0-9._-]+", "-", normalize_tcvn6909(raw or "").strip())
    cleaned = ascii_only.strip("-._")
    return (cleaned[:48] or fallback)


def _build_effective_company_profile(
    base_profile: CompanyProfile | None,
    *,
    company_name: str = "",
    tax_code: str = "",
    hq_address: str = "",
    scope: str = "",
    fallback_company_name: str = "Doanh nghiệp tư vấn ISO",
    fallback_tax_code: str = "0000000000",
) -> CompanyProfile:
    if base_profile is not None:
        eff_name = normalize_tcvn6909(company_name.strip()) or base_profile.company_full_name
        eff_tax = tax_code.strip() or base_profile.tax_code
        eff_addr = normalize_tcvn6909(hq_address.strip()) or base_profile.hq_address
        eff_scope = normalize_tcvn6909(scope.strip()) or base_profile.scopes.certification_scope
        return base_profile.model_copy(
            update={
                "company_full_name": eff_name if len(eff_name) >= 2 else base_profile.company_full_name,
                "tax_code": eff_tax if len(eff_tax) >= 5 else base_profile.tax_code,
                "hq_address": eff_addr if len(eff_addr) >= 3 else base_profile.hq_address,
                "scopes": ScopeInfo(assessment_scope=eff_scope if len(eff_scope) >= 2 else "Hệ thống quản lý ISO"),
            }
        )
    c_name = normalize_tcvn6909(company_name.strip()) or normalize_tcvn6909(fallback_company_name) or "Doanh nghiệp tư vấn ISO"
    if len(c_name) < 2:
        c_name = "Doanh nghiệp tư vấn ISO"
    c_tax = re.sub(r"\s+", "", tax_code.strip() or fallback_tax_code) or "0000000000"
    if len(c_tax) < 5:
        c_tax = c_tax.ljust(5, "0")
    c_addr = normalize_tcvn6909(hq_address.strip()) or "Việt Nam"
    if len(c_addr) < 3:
        c_addr = "Việt Nam"
    c_scope = normalize_tcvn6909(scope.strip()) or "Hệ thống quản lý theo tiêu chuẩn ISO"
    if len(c_scope) < 2:
        c_scope = "Hệ thống quản lý ISO"
    return CompanyProfile(
        company_full_name=c_name,
        tax_code=c_tax,
        hq_address=c_addr,
        execution_addresses=[c_addr],
        scopes=ScopeInfo(assessment_scope=c_scope),
        management_systems=["ISO 9001:2015"],
    )


def _ensure_chart_image_on_disk(mem: PersistentWebMemoryStore, artifact_id: str, art_dir: Path) -> tuple[Path | None, str]:
    rec = mem.get_chat_artifact(artifact_id)
    if rec is None or rec.get("kind") != "chart_png":
        return None, ""
    fp = Path(str(rec.get("file_path") or ""))
    if fp.is_file():
        return fp, str(rec.get("title") or "")
    raw_bytes = bytes(rec.get("artifact_bytes") or b"")
    if not raw_bytes:
        return None, ""
    art_dir.mkdir(parents=True, exist_ok=True)
    safe_name = f"{_safe_chat_slug(artifact_id, 'chart')}.png"
    target = art_dir / safe_name
    target.write_bytes(raw_bytes)
    return target, str(rec.get("title") or "")


def _build_blocks_for_chat_docx(
    *,
    sections: list[dict[str, Any]],
    custom_instructions: str,
    embedded_chart_ids: list[str],
    mem: PersistentWebMemoryStore,
    art_dir: Path,
) -> list[DocumentBlock]:
    blocks: list[DocumentBlock] = []
    used_chart_ids: set[str] = set()

    for sec in sections:
        if not isinstance(sec, dict):
            continue
        heading = normalize_tcvn6909(str(sec.get("heading") or sec.get("title") or "").strip())
        if heading:
            lvl_raw = sec.get("level", 1)
            try:
                lvl = max(1, min(4, int(lvl_raw)))
            except (TypeError, ValueError):
                lvl = 1
            blocks.append(DocumentBlock(block_type="heading", level=lvl, text=heading))

        for para in sec.get("paragraphs") or []:
            ptxt = normalize_tcvn6909(str(para or "").strip())
            if ptxt:
                blocks.append(DocumentBlock(block_type="paragraph", text=ptxt))

        bullets = [normalize_tcvn6909(str(b or "").strip()) for b in (sec.get("bullets") or []) if str(b or "").strip()]
        if bullets:
            blocks.append(DocumentBlock(block_type="bullet_list", items=bullets))

        tbl = sec.get("table")
        if isinstance(tbl, dict) and (tbl.get("headers") or tbl.get("rows")):
            headers = [normalize_tcvn6909(str(h or "").strip()) for h in (tbl.get("headers") or [])]
            rows = [[normalize_tcvn6909(str(c or "").strip()) for c in (r or [])] for r in (tbl.get("rows") or [])]
            if headers:
                blocks.append(
                    DocumentBlock(
                        block_type="table",
                        table=DocumentTable(
                            caption=normalize_tcvn6909(str(tbl.get("caption") or "").strip()),
                            headers=headers,
                            rows=rows,
                            prefer_landscape=bool(tbl.get("prefer_landscape", len(headers) >= 7)),
                        ),
                    )
                )

        sec_chart = str(sec.get("chart_artifact_id") or "").strip()
        if sec_chart:
            img_path, img_title = _ensure_chart_image_on_disk(mem, sec_chart, art_dir)
            if img_path is not None:
                used_chart_ids.add(sec_chart)
                blocks.append(
                    DocumentBlock(
                        block_type="image",
                        image_path=str(img_path),
                        image_caption=normalize_tcvn6909(str(sec.get("chart_caption") or img_title or "Biểu đồ minh họa")),
                    )
                )

    if not blocks and custom_instructions.strip():
        for para in re.split(r"\n{2,}", normalize_tcvn6909(custom_instructions.strip())):
            line = para.strip()
            if line:
                blocks.append(DocumentBlock(block_type="paragraph", text=line))

    for cid in embedded_chart_ids:
        clean_cid = str(cid or "").strip()
        if not clean_cid or clean_cid in used_chart_ids:
            continue
        img_path, img_title = _ensure_chart_image_on_disk(mem, clean_cid, art_dir)
        if img_path is not None:
            used_chart_ids.add(clean_cid)
            blocks.append(
                DocumentBlock(
                    block_type="image",
                    image_path=str(img_path),
                    image_caption=img_title or "Biểu đồ phân tích dữ liệu",
                )
            )

    if not blocks:
        blocks.append(DocumentBlock(block_type="paragraph", text="Tài liệu được khởi tạo từ Trợ lý ISO AI."))
    return blocks


def _parse_markdown_table_at(lines: list[str], start_idx: int) -> tuple[dict[str, Any] | None, int]:
    """Đọc bảng Markdown tại vị trí `start_idx`; trả về `(table_dict, next_index)`."""
    if start_idx + 1 >= len(lines):
        return None, start_idx
    header_line = lines[start_idx].strip()
    sep_line = lines[start_idx + 1].strip()
    if not (header_line.startswith("|") and re.match(r"^\|[\s:\-|]+\|$", sep_line)):
        return None, start_idx
    headers = [c.strip() for c in header_line.strip("|").split("|")]
    idx = start_idx + 2
    rows: list[list[str]] = []
    while idx < len(lines) and lines[idx].strip().startswith("|"):
        cells = [c.strip() for c in lines[idx].strip().strip("|").split("|")]
        rows.append((cells + [""] * len(headers))[: len(headers)])
        idx += 1
    return ({"headers": headers, "rows": rows} if headers else None), idx


def _markdown_to_docx_sections(markdown_text: str) -> tuple[str, list[dict[str, Any]]]:
    """Chuyển đổi câu trả lời Markdown dài sang danh sách sections chuẩn cho `_build_blocks_for_chat_docx`."""
    lines = normalize_tcvn6909(markdown_text or "").splitlines()
    title = ""
    sections: list[dict[str, Any]] = []
    cur: dict[str, Any] = {"heading": "Nội dung phân tích chi tiết", "level": 1, "paragraphs": [], "bullets": []}
    para_buf: list[str] = []

    def _flush_para() -> None:
        if para_buf:
            txt = " ".join(para_buf).strip()
            if txt:
                cur["paragraphs"].append(txt)
            para_buf.clear()

    def _push_cur() -> None:
        _flush_para()
        if cur["paragraphs"] or cur["bullets"] or cur.get("table") or (sections and cur["heading"]):
            sections.append(cur)

    i = 0
    while i < len(lines):
        stripped = lines[i].strip()
        if not stripped:
            _flush_para()
            i += 1
            continue

        h_match = re.match(r"^(#{1,4})\s+(.+)$", stripped)
        if h_match:
            _push_cur()
            lvl = len(h_match.group(1))
            h_txt = h_match.group(2).strip().strip("*")
            title = title or (h_txt if lvl == 1 else "")
            cur = {"heading": h_txt, "level": lvl, "paragraphs": [], "bullets": []}
            i += 1
            continue

        tbl, next_i = _parse_markdown_table_at(lines, i)
        if tbl is not None:
            _flush_para()
            cur["table"] = tbl
            _push_cur()
            cur = {"heading": "", "level": 2, "paragraphs": [], "bullets": []}
            i = next_i
            continue

        b_match = re.match(r"^(?:[-*•]|\d+[.)])\s+(.+)$", stripped)
        if b_match:
            _flush_para()
            cur["bullets"].append(b_match.group(1).strip())
            i += 1
            continue

        para_buf.append(stripped)
        i += 1

    _push_cur()
    if not title:
        title = next((str(s["heading"]) for s in sections if s.get("heading")), "")
    return (title or "Báo cáo phân tích chuyên môn ISO")[:120], sections


def _condense_telegram_mobile_summary(
    text: str,
    *,
    max_chars: int = TG_MOBILE_SUMMARY_MAX_CHARS,
    docx_meta: dict[str, Any] | None = None,
) -> str:
    """Rút gọn bản phân tích dài thành tóm tắt di động <= max_chars kèm ghi chú file .docx đính kèm."""
    clean = normalize_tcvn6909((text or "").strip())
    footer = ""
    if docx_meta:
        fname = str(docx_meta.get("filename") or "Bao-cao-ISO.docx")
        aid = str(docx_meta.get("artifact_id") or "")
        footer = f"\n\n📄 **Bản đầy đủ đính kèm:** `{fname}`" + (f" (`{aid}`)" if aid else "")

    if len(clean) + len(footer) <= max_chars:
        return f"{clean}{footer}".strip()

    budget = max(200, max_chars - len(footer) - 24)
    snippet = clean[:budget]
    cut = -1
    for sep in ("\n\n", "\n", ". ", " "):
        idx = snippet.rfind(sep)
        if idx >= int(budget * 0.55):
            cut = idx
            break
    if cut > 0:
        snippet = snippet[:cut]
    snippet = snippet.rstrip(" \t\r\n-*•")

    # Đóng khối code/in đậm nếu bị cắt ngang
    if snippet.count("```") % 2 == 1:
        snippet += "\n```"
    if snippet.count("**") % 2 == 1:
        snippet += "**"

    out = normalize_tcvn6909(f"{snippet}…{footer}")
    if len(out) > max_chars:
        trim_len = max(120, max_chars - len(footer) - 4)
        out = normalize_tcvn6909(f"{clean[:trim_len].rstrip()}…{footer}")[:max_chars]
    return out


def _export_chat_docx_core(
    *,
    mem: PersistentWebMemoryStore,
    session_id: str,
    client_key: str,
    mem_company_name: str,
    profile: CompanyProfile | None,
    rag_dicts_acc: list[dict[str, Any]],
    llm_router: GeminiRouter | None,
    long_term_facts: list[str] | None,
    artifacts_acc: list[dict[str, Any]] | None,
    progress_cb: Any = None,
    title: str,
    doc_code: str = "",
    sections_json: str = "[]",
    template_keyword_or_id: str = "",
    custom_instructions: str = "",
    company_name: str = "",
    tax_code: str = "",
    hq_address: str = "",
    scope: str = "",
    include_signature_block: bool = True,
    embedded_chart_ids_json: str = "[]",
    is_telegram: bool | None = None,
) -> dict[str, Any]:
    """Triển khai lõi xuất file Word (.docx) trong Chat (dùng chung cho tool `export_chat_docx` và auto-overflow Telegram)."""
    clean_title = normalize_tcvn6909(title.strip() or "Tài liệu tư vấn ISO")
    safe_code = _safe_chat_slug(doc_code.strip() or clean_title, "CHAT-DOC").upper()
    aid = f"ART-{uuid4().hex[:10].upper()}"
    fname = f"{_safe_chat_slug(safe_code, 'doc')}_{aid[-6:]}.docx"
    is_telegram_doc = bool(is_telegram) if is_telegram is not None else str(session_id or "").startswith("TG-")
    temp_dir = Path(tempfile.mkdtemp(prefix="chat_docx_"))
    if is_telegram_doc:
        out_path = temp_dir / fname
    else:
        persist_dir = get_settings().resolved_output_dir / "chat_artifacts"
        persist_dir.mkdir(parents=True, exist_ok=True)
        out_path = persist_dir / fname
    try:
        return _render_and_store_chat_docx(
            mem=mem,
            session_id=session_id,
            client_key=client_key,
            mem_company_name=mem_company_name,
            profile=profile,
            rag_dicts_acc=rag_dicts_acc,
            llm_router=llm_router,
            long_term_facts=long_term_facts,
            artifacts_acc=artifacts_acc,
            progress_cb=progress_cb,
            clean_title=clean_title,
            safe_code=safe_code,
            aid=aid,
            art_dir=temp_dir,
            fname=fname,
            out_path=out_path,
            persist_file_path=not is_telegram_doc,
            sections_json=sections_json,
            template_keyword_or_id=template_keyword_or_id,
            custom_instructions=custom_instructions,
            company_name=company_name,
            tax_code=tax_code,
            hq_address=hq_address,
            scope=scope,
            include_signature_block=include_signature_block,
            embedded_chart_ids_json=embedded_chart_ids_json,
        )
    finally:
        shutil.rmtree(temp_dir, ignore_errors=True)


def _render_and_store_chat_docx(
    *,
    mem: PersistentWebMemoryStore,
    session_id: str,
    client_key: str,
    mem_company_name: str,
    profile: CompanyProfile | None,
    rag_dicts_acc: list[dict[str, Any]],
    llm_router: GeminiRouter | None,
    long_term_facts: list[str] | None,
    artifacts_acc: list[dict[str, Any]] | None,
    progress_cb: Any = None,
    clean_title: str,
    safe_code: str,
    aid: str,
    art_dir: Path,
    fname: str,
    out_path: Path,
    persist_file_path: bool = False,
    sections_json: str = "[]",
    template_keyword_or_id: str = "",
    custom_instructions: str = "",
    company_name: str = "",
    tax_code: str = "",
    hq_address: str = "",
    scope: str = "",
    include_signature_block: bool = True,
    embedded_chart_ids_json: str = "[]",
) -> dict[str, Any]:
    from docx import Document
    from src.formatting.docx_template_tailor import (
        build_template_edit_plan,
        clone_and_apply_template_edits,
        detect_legacy_company_names,
        extract_full_text_from_docx,
    )
    from src.formatting.tcvn6909_docx_engine import TCVN6909DocxEngine, audit_docx_xml_compliance

    eff_profile = _build_effective_company_profile(
        profile,
        company_name=company_name,
        tax_code=tax_code,
        hq_address=hq_address,
        scope=scope,
        fallback_company_name=mem_company_name,
        fallback_tax_code=client_key or "0000000000",
    )
    tpl_query = (template_keyword_or_id or "").strip()
    mode_used = "tcvn6909_new"
    template_used_name = ""
    qa_warnings: list[str] = []
    qa_passed = True

    if tpl_query:
        try:
            d_client = DriveMCPClient()
            tree = d_client.get_directory_tree(max_depth=10)
            nodes = tree.get("nodes") or []
            matched_node: dict[str, Any] | None = None
            for n in nodes:
                if str(n.get("id") or "") == tpl_query and str(n.get("name") or "").lower().endswith(".docx"):
                    matched_node = n
                    break
            if matched_node is None:
                kws = [w for w in re.split(r"[\s_/.-]+", tpl_query) if w]
                cands = d_client.search_tree_nodes(nodes, keywords=kws or [tpl_query], top_k=5, role_filter="template")
                if not cands:
                    cands = d_client.search_tree_nodes(nodes, keywords=kws or [tpl_query], top_k=5, role_filter=None)
                for cand in cands:
                    if str(cand.get("name") or "").lower().endswith(".docx"):
                        matched_node = cand
                        break
            if matched_node is not None:
                local_tpl = d_client.download_file_to_local(str(matched_node["id"]))
                if local_tpl is not None and Path(local_tpl).is_file():
                    template_used_name = str(matched_node.get("name") or Path(local_tpl).name)
                    guidance_parts = [custom_instructions.strip()] if custom_instructions.strip() else []
                    if long_term_facts:
                        guidance_parts.append("Thông tin bổ sung của khách hàng:\n- " + "\n- ".join(long_term_facts[:8]))
                    doc_item = DocumentPlanItem(
                        doc_code=safe_code,
                        doc_title=clean_title,
                        doc_type="chat_template_fill",
                        owner_specialist="specialist_iso",
                        action="CLONE_TEMPLATE",
                        standards_covered=list(eff_profile.management_systems or ["ISO 9001:2015"]),
                        selected_template_id=str(matched_node.get("id") or ""),
                        selected_template_path=str(matched_node.get("path") or template_used_name),
                    )
                    edit_plan, _, legacy_names = build_template_edit_plan(
                        template_docx_path=Path(local_tpl),
                        profile=eff_profile,
                        doc_item=doc_item,
                        rag_hits=rag_dicts_acc[:4],
                        router=llm_router,
                        research_brief_vi="\n\n".join(guidance_parts),
                        tier="flash",
                    )
                    clone_and_apply_template_edits(
                        source_docx_path=Path(local_tpl),
                        output_docx_path=out_path,
                        edit_plan=edit_plan,
                        target_company_name=eff_profile.company_full_name,
                    )
                    full_txt = extract_full_text_from_docx(out_path)
                    leaked = detect_legacy_company_names(full_txt, eff_profile.company_full_name)
                    for lk in leaked:
                        if lk not in legacy_names:
                            qa_warnings.append(f"Nghi còn sót tên mẫu cũ: {lk}")
                            qa_passed = False
                    tcvn_chk = validate_tcvn6909(full_txt)
                    if not tcvn_chk.valid:
                        qa_warnings.extend(tcvn_chk.warnings[:3])
                    Document(str(out_path))
                    mode_used = "drive_template_clone"
                else:
                    qa_warnings.append(f"Không tải được file mẫu '{matched_node.get('name')}' về cục bộ; chuyển sang tạo mới chuẩn TCVN 6909.")
            else:
                qa_warnings.append(f"Không tìm thấy mẫu .docx khớp '{tpl_query}' trên Google Drive; chuyển sang tạo mới chuẩn TCVN 6909.")
        except Exception as exc:
            logger.warning("Clone mẫu Drive trong chat gặp lỗi (%s) — chuyển sang tạo mới chuẩn TCVN 6909.", exc)
            qa_warnings.append(f"Lỗi khi điền mẫu Drive ({exc}); đã tự tạo mới chuẩn TCVN 6909.")

    if mode_used != "drive_template_clone":
        sections_raw = _parse_json_arg(sections_json, [])
        if not isinstance(sections_raw, list):
            sections_raw = []
        chart_ids_raw = _parse_json_arg(embedded_chart_ids_json, [])
        if not isinstance(chart_ids_raw, list):
            chart_ids_raw = []
        blocks = _build_blocks_for_chat_docx(
            sections=sections_raw,
            custom_instructions=custom_instructions,
            embedded_chart_ids=[str(x) for x in chart_ids_raw],
            mem=mem,
            art_dir=art_dir,
        )
        if include_signature_block:
            blocks.append(DocumentBlock(block_type="signature_block"))

        ast = DocumentAST(
            doc_code=safe_code,
            doc_title=clean_title,
            doc_type="chat_report",
            banner=BannerMetadata(
                company_name=eff_profile.company_full_name,
                company_short_name=eff_profile.company_short_name,
                document_title=clean_title,
                doc_code=safe_code,
            ),
            blocks=blocks,
            rag_citations=[f"[{h['bucket']}] {h['source_file']}" for h in rag_dicts_acc[:4]],
            drafted_by="llm" if (llm_router and not llm_router.is_dry_run) else "dry_run",
        )
        TCVN6909DocxEngine().render(ast, out_path)
        xml_issues = audit_docx_xml_compliance(out_path, safe_code)
        err_issues = [iss.message for iss in xml_issues if iss.severity == "error"]
        warn_issues = [iss.message for iss in xml_issues if iss.severity == "warning"]
        if err_issues:
            qa_passed = False
            qa_warnings.extend(err_issues[:4])
        qa_warnings.extend(warn_issues[:3])
        mode_used = "tcvn6909_fallback" if tpl_query else "tcvn6909_new"

    docx_bytes = out_path.read_bytes()
    meta = mem.save_chat_artifact(
        session_id=session_id or "chat_session",
        client_key=client_key,
        kind="docx",
        title=clean_title,
        filename=fname,
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        artifact_bytes=docx_bytes,
        file_path=str(out_path) if persist_file_path else "",
        qa_passed=qa_passed,
        metadata={
            "doc_code": safe_code,
            "mode": mode_used,
            "template_used": template_used_name,
            "qa_warnings": qa_warnings,
        },
        artifact_id=aid,
    )
    if artifacts_acc is not None:
        artifacts_acc.append(meta)
    _emit_chat_progress(progress_cb, "artifact", meta)
    return {
        "ok": True,
        "artifact_id": meta["artifact_id"],
        "filename": fname,
        "download_path": meta["download_path"],
        "mode": mode_used,
        "template_used": template_used_name,
        "qa_passed": qa_passed,
        "qa_warnings": qa_warnings,
    }


def _maybe_apply_telegram_docx_overflow(
    *,
    reply_text: str,
    is_telegram: bool,
    mem: PersistentWebMemoryStore,
    session_id: str,
    client_key: str,
    company_name: str,
    profile: CompanyProfile | None,
    rag_dicts_acc: list[dict[str, Any]],
    llm_router: GeminiRouter | None,
    long_term_facts: list[str] | None,
    artifacts_acc: list[dict[str, Any]],
    tool_trace: list[dict[str, Any]],
    progress_cb: Any = None,
) -> str:
    """Khi phản hồi Telegram vượt 2500 ký tự, tự động xuất .docx (nhúng chart nếu có) và rút gọn tin nhắn <= 1800 ký tự."""
    if not is_telegram or len(reply_text or "") <= TG_DOCX_OVERFLOW_THRESHOLD:
        return reply_text

    docx_meta = next((a for a in reversed(artifacts_acc) if a.get("kind") == "docx"), None)
    if docx_meta is None:
        try:
            doc_title, sections = _markdown_to_docx_sections(reply_text)
            chart_ids = [
                str(a["artifact_id"])
                for a in artifacts_acc
                if a.get("kind") == "chart_png" and a.get("artifact_id")
            ]
            _export_chat_docx_core(
                mem=mem,
                session_id=session_id,
                client_key=client_key,
                mem_company_name=company_name,
                profile=profile,
                rag_dicts_acc=rag_dicts_acc,
                llm_router=llm_router,
                long_term_facts=long_term_facts,
                artifacts_acc=artifacts_acc,
                progress_cb=progress_cb,
                title=doc_title,
                doc_code="TG-REPORT",
                sections_json=json.dumps(sections, ensure_ascii=False),
                custom_instructions=reply_text,
                include_signature_block=False,
                embedded_chart_ids_json=json.dumps(chart_ids, ensure_ascii=False),
                is_telegram=is_telegram,
            )
            docx_meta = next((a for a in reversed(artifacts_acc) if a.get("kind") == "docx"), None)
            if not any(t.get("tool") == "export_chat_docx" for t in tool_trace):
                tool_trace.append({"tool": "export_chat_docx", "ok": True, "auto_overflow": True})
        except Exception as exc:
            logger.warning("Không thể tự xuất .docx khi Telegram tràn ngưỡng %d ký tự: %s", TG_DOCX_OVERFLOW_THRESHOLD, exc)

    return _condense_telegram_mobile_summary(
        reply_text,
        max_chars=TG_MOBILE_SUMMARY_MAX_CHARS,
        docx_meta=docx_meta,
    )


class _ConsolidatedMemoryList(BaseModel):
    facts: list[str] = Field(default_factory=list, description="Danh sách ghi nhớ ngắn gọn đã gộp trùng & giải quyết mâu thuẫn (giữ thông tin mới nhất).")


def consolidate_client_memory_facts(facts: list[str], *, router: GeminiRouter | None = None) -> list[str]:
    """Hợp nhất trùng lặp và giải quyết mâu thuẫn trong danh sách trí nhớ dài hạn (ưu tiên dữ kiện mới nhất)."""
    cleaned: list[str] = []
    seen: set[str] = set()
    for f in facts:
        s = re.sub(r"\s+", " ", normalize_tcvn6909(str(f or ""))).strip()
        if s and s.lower() not in seen:
            cleaned.append(s)
            seen.add(s.lower())
    if len(cleaned) < 2:
        return cleaned
    if router is None or router.is_dry_run or router.is_ollama:
        return cleaned[-80:]
    try:
        numbered = "\n".join(f"{idx + 1}. {item}" for idx, item in enumerate(cleaned[-40:]))
        prompt = (
            "Dưới đây là danh sách các ghi nhớ dài hạn theo thứ tự TỪ CŨ ĐẾN MỚI (số lớn hơn là mới hơn).\n"
            "Hãy:\n"
            "1. Gộp các mục trùng ý thành 1 câu ngắn gọn, chuẩn tiếng Việt TCVN 6909:2001.\n"
            "2. Nếu 2 mục mâu thuẫn nhau (VD: số lượng nhân sự/địa chỉ/tiêu chuẩn thay đổi), CHỈ GIỮ thông tin MỚI HƠN.\n"
            "3. Không bịa thêm thông tin mới, giữ nguyên mã số/MST/tên riêng chính xác.\n\n"
            f"{numbered}"
        )
        res = router.generate_structured(prompt, _ConsolidatedMemoryList, tier="gemini_flash")
        if res is not None and res.facts:
            return [re.sub(r"\s+", " ", normalize_tcvn6909(x)).strip() for x in res.facts if str(x).strip()][:80]
    except Exception as exc:
        logger.warning("Hợp nhất trí nhớ dài hạn chạy nền gặp lỗi (giữ nguyên danh sách gốc): %s", exc)
    return cleaned[-80:]


def _maybe_consolidate_memory_async(
    *,
    mem: PersistentWebMemoryStore,
    memory_key: str,
    company_name: str,
    tax_code: str,
    facts: list[str],
    router: GeminiRouter,
) -> None:
    """Chạy nén & giải quyết mâu thuẫn trí nhớ ở daemon thread sau khi đã trả lời (0 ms độ trễ chat)."""
    if router.is_dry_run or router.is_ollama:
        return
    if len(facts) < 10 or (len(facts) % 5 != 0):
        return
    snapshot = list(facts)

    def _job() -> None:
        merged = consolidate_client_memory_facts(snapshot, router=router)
        if merged and merged != snapshot:
            mem.replace_client_memory_facts(memory_key, merged, company_name=company_name, tax_code=tax_code)

    threading.Thread(target=_job, daemon=True, name=f"ltm-consolidate-{memory_key[:16]}").start()


def _build_assigned_org_context_block(db: DualDatabaseAdapter, principal: Any | None) -> str:
    """Xây khối ngữ cảnh tổ chức đại diện khi Admin đã gán `organization_code` cho chuyên gia/Sales."""
    if principal is None:
        return ""
    org_code = str(getattr(principal, "organization_code", "") or "").strip().upper()
    if not org_code:
        return ""
    org_name = str(getattr(principal, "organization_name", "") or "").strip() or org_code
    lines = [
        f"## Tổ Chức Đại Diện Của Chuyên Gia / Tư Vấn Viên",
        f"- Tài khoản này đã được Admin xác định là nhân sự/chuyên gia trực thuộc **{org_name}** (`{org_code}`).",
        f"- Khi trò chuyện, tư vấn cho doanh nghiệp hoặc soạn thảo tài liệu/báo giá, hãy đứng trên vai trò chuyên gia của **{org_name}**, "
        "ưu tiên dẫn chiếu đúng phạm vi năng lực và tên gói dịch vụ của tổ chức này; "
        "không tự ý trộn tên tổ chức khác trừ khi người dùng chủ động yêu cầu so sánh đa tổ chức.",
    ]
    try:
        from src.crm.org_pricing_catalog_service import ACTIVITY_LABELS_VI, get_org_pricing_catalog

        prof = get_org_pricing_catalog(db, org_code)
        enabled_acts = list(prof.get("enabled_activities") or [])
        if enabled_acts:
            acts_vi = ", ".join(f"{ACTIVITY_LABELS_VI.get(a, a)} ({a})" for a in enabled_acts)
            lines.append(f"- Phạm vi dịch vụ tổ chức cung cấp: {acts_vi}.")
            if "CERTIFICATION" not in enabled_acts:
                lines.append(
                    f"- LƯU Ý BẮT BUỘC: {org_name} KHÔNG thực hiện đánh giá Chứng nhận / cấp Giấy chứng nhận / dấu IAF. "
                    "Khi tư vấn hoặc lập báo giá, không tự cộng phí chứng nhận; nếu khách cần chứng nhận hãy đề xuất phương án liên danh với tổ chức chứng nhận độc lập."
                )
            if "TRAINING" not in enabled_acts and "CONSULTING" not in enabled_acts:
                lines.append(
                    f"- LƯU Ý BẮT BUỘC: {org_name} chỉ thực hiện Đánh giá/Thử nghiệm độc lập — KHÔNG cung cấp Đào tạo/Tư vấn."
                )
        pkgs = [pk for pk in (prof.get("packages") or []) if pk.get("is_active", True)]
        if pkgs:
            pkg_str = " | ".join(f"{pk.get('package_code')}: {pk.get('label_vi')}" for pk in pkgs[:6])
            lines.append(f"- Các gói dịch vụ chuẩn của {org_code}: {pkg_str}.")
        elif prof.get("package_naming"):
            naming = prof["package_naming"]
            pa1 = str(naming.get("option_1_label_vi") or "").strip()
            pa2 = str(naming.get("option_2_label_vi") or "").strip()
            if pa1 or pa2:
                lines.append(f"- Tên gói chuẩn của {org_code}: PA1=`{pa1}` | PA2=`{pa2}`.")
    except Exception as exc:
        logger.debug("Bỏ qua đọc org profile cho %s: %s", org_code, exc)
    try:
        cnt_row = db.fetchone(
            """
            SELECT COUNT(*) FROM capability_certificates c
            JOIN provider_organizations o ON o.org_id = c.org_id
            WHERE UPPER(o.org_code) = ? AND c.validity_status IN ('ACTIVE', 'EXPIRING_SOON')
            """,
            (org_code,),
        )
        if cnt_row and int(cnt_row[0] or 0) > 0:
            lines.append(f"- Số văn bản năng lực còn hiệu lực của {org_code} trong hệ thống: {int(cnt_row[0])}.")
    except Exception as exc:
        logger.debug("Bỏ qua đếm văn bản năng lực cho %s: %s", org_code, exc)
    return "\n".join(lines)


def _augment_kb_results_with_enterprise_hub(
    db: Any,
    principal: Any | None,
    query: str,
) -> dict[str, list[dict[str, Any]]]:
    """Đính kèm tóm tắt + link Google Drive/PDF từ Enterprise Knowledge Hub & Năng lực (lọc cứng RBAC)."""
    if principal is None or not query:
        return {"knowledge_hub_docs": [], "capability_matches": []}
    docs_out: list[dict[str, Any]] = []
    caps_out: list[dict[str, Any]] = []
    try:
        from src.enterprise.knowledge_hub_service import search_knowledge_hub
        for d in search_knowledge_hub(db, principal, query, limit=3):
            docs_out.append(
                {
                    "doc_code": d.get("doc_code", ""),
                    "title": d.get("title", ""),
                    "summary_vi": d.get("summary_vi", ""),
                    "drive_web_link": d.get("drive_web_link", ""),
                    "validity_status": d.get("validity_status", ""),
                }
            )
    except Exception as exc:
        logger.debug("Enterprise knowledge_hub chưa sẵn sàng: %s", exc)
    try:
        from src.enterprise.capability_importer import search_capabilities_for_principal
        for c in search_capabilities_for_principal(db, principal, query, limit=3):
            caps_out.append(
                {
                    "org_code": c.get("org_code", ""),
                    "cert_number": c.get("cert_number", ""),
                    "capability_name_vi": c.get("capability_name_vi", ""),
                    "attachment_pdf_url": c.get("attachment_pdf_url", "") or c.get("drive_web_link", ""),
                    "expiry_date": c.get("expiry_date", ""),
                }
            )
    except Exception as exc:
        logger.debug("Enterprise capability_scopes chưa sẵn sàng: %s", exc)
    return {"knowledge_hub_docs": docs_out, "capability_matches": caps_out}


def _build_chat_tools(
    *,
    rag_engine: PartitionedAgenticRAG,
    mem: PersistentWebMemoryStore,
    client_key: str,
    rag_dicts_acc: list[dict[str, Any]],
    routed_buckets_acc: list[str],
    session_id: str = "",
    company_name: str = "",
    hitl1_acc: dict[str, Any] | None = None,
    vault: Any | None = None,
    artifacts_acc: list[dict[str, Any]] | None = None,
    profile: CompanyProfile | None = None,
    llm_router: GeminiRouter | None = None,
    long_term_facts: list[str] | None = None,
    progress_cb: Any = None,
    user_role: str = "admin",
    owner_id: str = "",
    owner_ids: set[str] | None = None,
    can_use_sales: bool = True,
    principal: Any | None = None,
    is_telegram: bool | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Khai báo 22 công cụ tự chủ an toàn (RAG, SQL Multi-CTE Pháp lý, Sales Multi-Agent, Trí nhớ dài hạn, Drive Tree/Template, Sandbox & Python Tool Vault, HITL #1, SK-18, SK-19, Biểu đồ PNG & Xuất Word .docx) cho Gemini Native Function Calling."""
    valid_buckets = list(rag_engine.list_buckets().keys())
    eff_role = str(user_role or "admin").strip().lower()
    if principal is not None:
        allowed_rag_buckets = allowed_buckets_for_principal(principal, rag_engine.kb_cfg)
    elif eff_role == "admin":
        allowed_rag_buckets = list(valid_buckets)
    else:
        from src.core.user_auth import AuthPrincipal, normalize_permissions_for_role
        tmp_p = AuthPrincipal(
            user_id="_chat", username="_chat", display_name="_chat", role="member",
            telegram_user_id="", owner_keys=frozenset(), primary_owner_id="",
            permissions=normalize_permissions_for_role("member", {"can_use_sales": bool(can_use_sales)}),
        )
        allowed_rag_buckets = allowed_buckets_for_principal(tmp_p, rag_engine.kb_cfg)
    allowed_rag_set = set(allowed_rag_buckets)
    mem_company_name = company_name.strip() or f"Phiên {session_id or client_key}"

    def _get_vault():
        if vault is not None:
            return vault
        from src.tools.python_tool_vault import PythonToolVault

        return PythonToolVault(adapter=mem.db)

    declarations: list[dict[str, Any]] = [
        {
            "name": "search_knowledge_base",
            "description": (
                "Tra cứu 7 kho tri thức RAG nội bộ (ISO, NSCL 5S/Kaizen/KPI, TCVN/QCVN, Đào tạo/ISO 19011, "
                "Tích hợp IMS/HLS, TCVN 6909:2001, Luật/Nghị định/Thông tư VN). Gọi khi cần tìm điều khoản/số liệu chính xác."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Từ khóa hoặc câu hỏi chuyên môn cần tra cứu (VD: 'ISO 9001 điều khoản 7.5.3 kiểm soát hồ sơ')."},
                    "bucket": {
                        "type": "string",
                        "description": f"Tên 1 kho cụ thể (bỏ trống để tự định tuyến): {', '.join(valid_buckets)}",
                    },
                    "top_k": {"type": "integer", "description": "Số trích đoạn tối đa (1..5, mặc định 3)."},
                },
                "required": ["query"],
            },
        },
        {
            "name": "search_long_term_memory",
            "description": "Tìm kiếm lại lịch sử hội thoại cũ (FTS5) và liệt kê các ghi nhớ dài hạn (kèm chỉ số 1-based) của chính người dùng/khách hàng hiện tại.",
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Từ khóa cần nhớ lại từ các cuộc trò chuyện trước."},
                },
                "required": ["query"],
            },
        },
        {
            "name": "save_memory_fact",
            "description": "Chủ động lưu 1 thông tin, sở thích, bối cảnh doanh nghiệp hoặc quy tắc dài hạn quan trọng vào trí nhớ vĩnh viễn của người dùng (khử trùng tự động).",
            "parameters": {
                "type": "object",
                "properties": {
                    "fact": {"type": "string", "description": "Câu ghi nhớ ngắn gọn, rõ nghĩa, chuẩn tiếng Việt TCVN 6909:2001 (<= 300 ký tự)."},
                },
                "required": ["fact"],
            },
        },
        {
            "name": "forget_memory_fact",
            "description": "Xóa 1 mục trí nhớ dài hạn đã lỗi thời hoặc sai theo số thứ tự 1-based (gọi `search_long_term_memory` trước để biết đúng số thứ tự).",
            "parameters": {
                "type": "object",
                "properties": {
                    "index_1based": {"type": "integer", "description": "Số thứ tự mục trí nhớ cần xóa (bắt đầu từ 1)."},
                },
                "required": ["index_1based"],
            },
        },
        {
            "name": "inspect_google_drive_tree",
            "description": "Đọc sơ đồ cây thư mục kho mẫu & tài liệu trên Google Drive (Tree-First).",
            "parameters": {
                "type": "object",
                "properties": {
                    "folder_link_or_id": {"type": "string", "description": "Link hoặc Folder ID Google Drive (để trống = thư mục gốc trong .env)."},
                },
            },
        },
        {
            "name": "fetch_drive_template_preview",
            "description": "Tìm và xem trước cấu trúc/đầu mục của 1 file biểu mẫu (template) trên Google Drive theo file_id hoặc từ khóa tên mẫu.",
            "parameters": {
                "type": "object",
                "properties": {
                    "file_id_or_keyword": {"type": "string", "description": "ID tệp trên Drive hoặc từ khóa tên biểu mẫu (VD: 'so tay chat luong', 'kiem soat tai lieu')."},
                },
                "required": ["file_id_or_keyword"],
            },
        },
        {
            "name": "run_python_analysis",
            "description": (
                "Chạy đoạn mã Python dùng một lần trong Sandbox cô lập (SK-16, timeout 8s, hỗ trợ math/statistics/json/csv/datetime) "
                "để tính toán nhanh KPI, thống kê bảng số liệu thay vì tính nhẩm."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "code": {"type": "string", "description": "Mã Python thuần dùng print() in kết quả. Dữ liệu đầu vào có sẵn trong biến `INPUT_DATA`."},
                    "input_json": {"type": "string", "description": "Chuỗi JSON tùy chọn truyền vào biến `INPUT_DATA` (mặc định '{}')."},
                },
                "required": ["code"],
            },
        },
        {
            "name": "list_python_tools",
            "description": "Liệt kê các công cụ Python tái sử dụng đã kiểm định (`verified`) trong Python Tool Vault (VD: calc_defect_rate_ppm, calc_process_capability_cpk, calc_pareto_80_20, calc_5s_audit_score...). Hãy ưu tiên gọi tool có sẵn thay vì viết lại code.",
            "parameters": {
                "type": "object",
                "properties": {
                    "category": {"type": "string", "description": "Lọc theo nhóm (tùy chọn, VD: 'quality_spc', 'productivity_5s', 'general_math')."},
                },
            },
        },
        {
            "name": "run_saved_python_tool",
            "description": "Thực thi ngay 1 công cụ Python `verified` trong Python Tool Vault (hỗ trợ Python gọi Python qua `call_tool`).",
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string", "description": "Tên snake_case của tool trong kho (VD: 'calc_process_capability_cpk')."},
                    "input_json": {"type": "string", "description": "Chuỗi JSON đối số đầu vào truyền vào hàm `run(data)` (mặc định '{}')."},
                },
                "required": ["tool_name"],
            },
        },
        {
            "name": "register_python_tool",
            "description": (
                "Tự tạo & lưu 1 công cụ Python tái sử dụng mới vào Python Tool Vault. Bắt buộc khai báo `def run(data):` "
                "và kèm ít nhất 1 unit test trong `test_cases_json`. Chỉ tự kích hoạt `verified` nếu PASS 100% AST Whitelist + 100% unit tests trong Sandbox! "
                "Có thể gọi các tool đã verified khác bằng `call_tool('ten_tool', payload)`."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string", "description": "Tên tool dạng snake_case (3–49 ký tự, bắt đầu bằng chữ cái thường)."},
                    "description": {"type": "string", "description": "Mô tả ngắn gọn công dụng bằng tiếng Việt."},
                    "code": {"type": "string", "description": "Mã Python sạch chứa `def run(data):` trả về dict/list/số JSON-serializable."},
                    "test_cases_json": {
                        "type": "string",
                        "description": "Chuỗi JSON mảng test case, VD: '[{\"name\":\"c1\",\"input\":{\"x\":2},\"expected_contains\":{\"y\":4}}]'.",
                    },
                    "category": {"type": "string", "description": "Nhóm công cụ (mặc định 'general_math')."},
                    "input_schema_json": {"type": "string", "description": "Chuỗi JSON schema đầu vào tùy chọn (mặc định '{}')."},
                },
                "required": ["tool_name", "description", "code", "test_cases_json"],
            },
        },
        {
            "name": "propose_iso_plan_hitl1",
            "description": (
                "Lập kế hoạch nháp danh mục bộ hồ sơ ISO/IMS và dừng tại cổng phê duyệt HITL #1 (KHÔNG tự động xuất file Word khi người dùng chưa duyệt). "
                "Chỉ gọi khi người dùng cung cấp đủ tên công ty, MST, địa chỉ trụ sở, phạm vi và ít nhất 1 hệ thống quản lý (hoặc yêu cầu rõ lập kế hoạch)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "company_full_name": {"type": "string", "description": "Tên đầy đủ của doanh nghiệp."},
                    "tax_code": {"type": "string", "description": "Mã số thuế doanh nghiệp (>= 5 ký tự)."},
                    "hq_address": {"type": "string", "description": "Địa chỉ trụ sở chính."},
                    "certification_scope": {"type": "string", "description": "Phạm vi chứng nhận / tư vấn / sản xuất kinh doanh."},
                    "management_systems": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Danh sách tiêu chuẩn HTQL, VD: ['ISO 9001:2015', 'ISO 14001:2015'].",
                    },
                    "productivity_tools": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "Công cụ NSCL tùy chọn, VD: ['5S', 'Kaizen', 'KPI'].",
                    },
                },
                "required": ["company_full_name", "tax_code", "hq_address", "certification_scope", "management_systems"],
            },
        },
        {
            "name": "review_learning_governance",
            "description": (
                "Gọi Agent 13 (SK-18 Learning Governor) kiểm duyệt hàng chờ tự học (skill_patch, rag_fact), "
                "chặn Knowledge Poisoning/PII/secret/injection, kiểm định Python Tool Vault và nhận báo cáo gửi Agent Mẹ."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "auto_reject_blocked": {
                        "type": "boolean",
                        "description": "True để tự từ chối các ứng viên vi phạm rào chắn cứng (poisoning/PII/secret). Mặc định true.",
                    },
                    "run_vault_audit": {
                        "type": "boolean",
                        "description": "True để kiểm định hồi quy Python Tool Vault. Mặc định true.",
                    },
                },
            },
        },
        {
            "name": "optimize_or_repair_python_tool",
            "description": (
                "Gọi Agent 14 (SK-19 Python Optimizer & Auto-Repair) để xem lịch sử phiên bản/lỗi (`inspect`), "
                "chẩn đoán & đề xuất vá tool lỗi/quarantined (`repair`), so sánh Champion vs Challenger (`benchmark`), "
                "hoặc rollback 1 chạm (`rollback`). Mọi bản nâng cấp đều qua SK-18 & chờ duyệt tay (<= 2 lượt/ngày)."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "tool_name": {"type": "string", "description": "Tên snake_case của tool trong Python Tool Vault."},
                    "action": {
                        "type": "string",
                        "description": "Chế độ: 'inspect' (mặc định) | 'repair' | 'benchmark' | 'rollback'.",
                    },
                    "candidate_code": {
                        "type": "string",
                        "description": "Mã Python `def run(data):` ứng viên (tùy chọn với 'repair', bắt buộc với 'benchmark').",
                    },
                    "change_reason": {"type": "string", "description": "Lý do sửa/tối ưu hoặc rollback."},
                    "target_version": {"type": "integer", "description": "Số version mục tiêu khi action='rollback' (bỏ trống để về bản archived gần nhất)."},
                },
                "required": ["tool_name"],
            },
        },
        {
            "name": "render_chart_artifact",
            "description": (
                "Vẽ biểu đồ báo cáo NSCL/ISO (bar, horizontal_bar, line, pie, pareto, radar) thành ảnh PNG chất lượng cao, "
                "lưu DB để tải xuống/gửi Telegram và trả về `artifact_id` dùng để nhúng thẳng vào file Word qua `export_chat_docx`. "
                "Chủ động gọi khi so sánh >= 2 phương án/KPI/tiêu chuẩn, trình bày xu hướng/Pareto/phân bố rủi ro, hoặc trực quan hóa kết quả từ Python Vault. "
                "Luôn tính chính xác số liệu qua Python Vault trước khi vẽ."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "chart_type": {
                        "type": "string",
                        "description": "Loại biểu đồ: 'bar' | 'horizontal_bar' | 'line' | 'pie' | 'pareto' | 'radar'.",
                    },
                    "title": {"type": "string", "description": "Tiêu đề biểu đồ bằng tiếng Việt chuẩn TCVN 6909."},
                    "labels_json": {
                        "type": "string",
                        "description": "Chuỗi JSON mảng nhãn trục X/danh mục, VD: '[\"Tháng 1\",\"Tháng 2\",\"Tháng 3\"]'.",
                    },
                    "datasets_json": {
                        "type": "string",
                        "description": "Chuỗi JSON mảng dãy số liệu, VD: '[{\"label\":\"OEE (%)\",\"data\":[72.5,78.0,81.4]}]'.",
                    },
                    "unit": {"type": "string", "description": "Đơn vị đo tùy chọn (VD: '%', 'Lỗi/tháng', 'Điểm')."},
                },
                "required": ["chart_type", "title", "labels_json", "datasets_json"],
            },
        },
        {
            "name": "export_chat_docx",
            "description": (
                "Tạo và xuất trực tiếp 01 file Word (.docx) ngay trong khung Chat (hỗ trợ cả Web và Telegram). "
                "Hỗ trợ 2 chế độ: (A) Điền trực tiếp vào file mẫu `.docx` có sẵn trên Google Drive khi truyền `template_keyword_or_id`; "
                "(B) Tạo mới chuẩn A4 TCVN 6909:2001 từ `sections_json` và nhúng kèm ảnh biểu đồ qua `embedded_chart_ids_json`. "
                "Trên Telegram, khi phân tích dài vượt 2500 ký tự, hãy giữ tin nhắn tóm tắt <= 1800 ký tự và gọi `export_chat_docx` (kèm `embedded_chart_ids_json` nếu có biểu đồ). "
                "Nếu người dùng cần trọn bộ nhiều hồ sơ (10–30 file), tiếp tục dùng `propose_iso_plan_hitl1`."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "Tiêu đề chính của tài liệu Word."},
                    "doc_code": {"type": "string", "description": "Mã hiệu tài liệu ngắn (VD: 'BC-OEE-01', 'QT-01')."},
                    "sections_json": {
                        "type": "string",
                        "description": (
                            "Chuỗi JSON mảng các mục (dùng cho chế độ tạo mới hoặc fallback): "
                            "'[{\"heading\":\"Mục tiêu\",\"level\":1,\"paragraphs\":[\"...\"],\"bullets\":[\"...\"],"
                            "\"table\":{\"headers\":[\"Cột 1\"],\"rows\":[[\"Giá trị\"]]},\"chart_artifact_id\":\"ART-...\"}]'."
                        ),
                    },
                    "template_keyword_or_id": {
                        "type": "string",
                        "description": "File ID hoặc từ khóa tên file mẫu `.docx` trên Google Drive nếu muốn AI điền trực tiếp vào mẫu gốc.",
                    },
                    "custom_instructions": {
                        "type": "string",
                        "description": "Nội dung chi tiết hoặc hướng dẫn cụ thể cần điền vào mẫu Drive / đưa vào file Word.",
                    },
                    "company_name": {"type": "string", "description": "Tên doanh nghiệp (bỏ trống để tự lấy từ phiên/trí nhớ)."},
                    "tax_code": {"type": "string", "description": "Mã số thuế (bỏ trống để tự lấy từ phiên)."},
                    "hq_address": {"type": "string", "description": "Địa chỉ trụ sở (bỏ trống để tự lấy từ phiên)."},
                    "scope": {"type": "string", "description": "Phạm vi áp dụng (tùy chọn)."},
                    "include_signature_block": {"type": "boolean", "description": "Có thêm bảng ký duyệt 3 cột ở cuối file mới không (mặc định true)."},
                    "embedded_chart_ids_json": {
                        "type": "string",
                        "description": "Chuỗi JSON mảng `artifact_id` các biểu đồ PNG vừa tạo để nhúng vào cuối/mục báo cáo.",
                    },
                },
                "required": ["title"],
            },
        },
    ]

    def _tool_search_kb(query: str, bucket: str = "", top_k: int = 3) -> dict[str, Any]:
        k = max(1, min(5, int(top_k or 3)))
        req_b = bucket.strip() if bucket else ""
        if req_b and req_b in valid_buckets and req_b not in allowed_rag_set:
            return {"ok": False, "error": f"Tài khoản không có quyền truy cập kho tri thức nghiệp vụ `{req_b}`."}
        bkts = (
            [req_b]
            if (req_b and req_b in allowed_rag_set)
            else rag_engine.route_buckets_for_query(query, allowed_buckets=allowed_rag_set)
        )
        hits = rag_engine.multi_bucket_search(
            query, buckets=bkts, top_k_per_bucket=k, allowed_buckets=allowed_rag_set
        )[:k]
        seen_ids = {d.get("chunk_id") for d in rag_dicts_acc}
        for b in bkts:
            if b not in routed_buckets_acc:
                routed_buckets_acc.append(b)
        out_hits: list[dict[str, Any]] = []
        for h in hits:
            hd = h.to_dict()
            if hd["chunk_id"] not in seen_ids:
                rag_dicts_acc.append(hd)
                seen_ids.add(hd["chunk_id"])
            out_hits.append(
                {
                    "bucket": hd["bucket"],
                    "source_file": hd["source_file"],
                    "score": hd["score"],
                    "content": hd["content"][:700],
                }
            )
        eff_principal_for_hub = principal
        if eff_principal_for_hub is None and eff_role == "admin":
            from src.core.user_auth import ADMIN_PRINCIPAL
            eff_principal_for_hub = ADMIN_PRINCIPAL
        elif eff_principal_for_hub is None:
            from src.core.user_auth import AuthPrincipal, normalize_permissions_for_role
            eff_principal_for_hub = AuthPrincipal(
                user_id="_chat", username="_chat", display_name="_chat", role="member",
                telegram_user_id="", owner_keys=frozenset(), primary_owner_id="",
                permissions=normalize_permissions_for_role("member", {"can_use_sales": bool(can_use_sales)}),
            )
        hub_extra = _augment_kb_results_with_enterprise_hub(mem.db, eff_principal_for_hub, query)
        return {
            "ok": True,
            "buckets": bkts,
            "count": len(out_hits),
            "hits": out_hits,
            "knowledge_hub_docs": hub_extra["knowledge_hub_docs"],
            "capability_matches": hub_extra["capability_matches"],
        }

    def _tool_search_mem(query: str) -> dict[str, Any]:
        hits = mem.search_past_sessions(query, client_key=client_key, limit=4)
        lt = mem.get_client_memory(client_key, limit=3)
        all_facts = [f for r in lt for f in r.get("learned_facts", [])]
        numbered = [{"index_1based": idx, "fact": f} for idx, f in enumerate(all_facts, start=1)]
        return {
            "ok": True,
            "total_facts": len(all_facts),
            "learned_facts": all_facts[-15:],
            "numbered_facts": numbered[-20:],
            "past_messages": [{"session_id": h["session_id"], "role": h["role"], "content": h["content"][:280]} for h in hits],
        }

    def _tool_save_mem_fact(fact: str) -> dict[str, Any]:
        cleaned_fact = re.sub(r"\s+", " ", normalize_tcvn6909(str(fact or ""))).strip()[:320]
        if len(cleaned_fact) < 4:
            return {"ok": False, "error": "Nội dung ghi nhớ quá ngắn."}
        mem.upsert_client_memory(company_name=mem_company_name, tax_code=client_key, new_facts=[cleaned_fact])
        lt = mem.get_client_memory(client_key, limit=3)
        total = sum(len(r.get("learned_facts", [])) for r in lt)
        return {"ok": True, "saved_fact": cleaned_fact, "total_facts": total}

    def _tool_forget_mem_fact(index_1based: int) -> dict[str, Any]:
        ok, msg = mem.delete_client_memory_fact(client_key, index_1based=int(index_1based))
        return {"ok": ok, "message": msg}

    def _tool_drive_tree(folder_link_or_id: str = "") -> dict[str, Any]:
        tree = DriveMCPClient().get_directory_tree(max_depth=10, folder_id_override=folder_link_or_id or "")
        return {
            "ok": True,
            "mode": tree.get("mode"),
            "total_nodes": tree.get("total_nodes"),
            "ascii_tree": str(tree.get("ascii_tree") or "")[:2800],
        }

    def _tool_fetch_drive_template(file_id_or_keyword: str) -> dict[str, Any]:
        query_val = (file_id_or_keyword or "").strip()
        if not query_val:
            return {"ok": False, "error": "Cần truyền file_id hoặc từ khóa tên biểu mẫu."}
        client = DriveMCPClient()
        tree = client.get_directory_tree(max_depth=10)
        nodes = list(tree.get("nodes") or [])
        target_id = query_val
        matched_meta: dict[str, Any] | None = next((n for n in nodes if str(n.get("id") or "") == query_val), None)
        if matched_meta is None:
            kws = [w for w in re.split(r"[\s,;/]+", query_val) if len(w) >= 2]
            cands = client.search_tree_nodes(nodes, keywords=kws or [query_val], top_k=3, role_filter="template")
            if not cands:
                cands = client.search_tree_nodes(nodes, keywords=kws or [query_val], top_k=3, role_filter=None)
            if cands:
                matched_meta = cands[0]
                target_id = str(matched_meta.get("id") or target_id)
        try:
            insp = client.fetch_and_inspect_template(target_id)
        except Exception as exc:
            return {"ok": False, "error": f"Không thể đọc biểu mẫu '{query_val}': {str(exc)[:240]}"}
        preview_txt = json.dumps(insp, ensure_ascii=False)
        return {
            "ok": True,
            "matched_file": (matched_meta or {}).get("path") or (matched_meta or {}).get("name") or target_id,
            "file_id": target_id,
            "preview": insp if len(preview_txt) <= 2400 else {
                "file_name": insp.get("file_name") or (matched_meta or {}).get("name", ""),
                "headings": (insp.get("headings") or [])[:20],
                "tables_count": insp.get("tables_count"),
                "text_excerpt": str(insp.get("text_preview") or insp.get("content") or preview_txt)[:1800],
            },
        }

    def _tool_sandbox(code: str, input_json: str = "{}") -> dict[str, Any]:
        from src.tools.sandbox_executor import run_sandboxed_analysis

        parsed_in = _parse_json_arg(input_json, {"raw": input_json} if (input_json and input_json.strip()) else {})
        res = run_sandboxed_analysis(code, input_data=parsed_in, timeout_seconds=8.0)
        return {
            "ok": res.success,
            "mode": res.mode,
            "stdout": res.stdout[:3000],
            "stderr": res.stderr[:600],
            "blocked_reason": res.blocked_reason,
            "timed_out": res.timed_out,
        }

    def _tool_list_python_tools(category: str = "") -> dict[str, Any]:
        v = _get_vault()
        items = v.list_tools(status_filter="verified")
        cat = (category or "").strip().lower()
        if cat:
            items = [it for it in items if str(it.get("category", "")).lower() == cat]
        compact = [
            {
                "tool_name": it["tool_name"],
                "category": it["category"],
                "description": it["description"],
                "input_schema": it["input_schema"],
                "version": it["version"],
                "usage_count": it["usage_count"],
                "pass_rate": it["pass_rate"],
            }
            for it in items[:25]
        ]
        return {"ok": True, "count": len(compact), "tools": compact}

    def _tool_run_saved_python_tool(tool_name: str, input_json: str = "{}") -> dict[str, Any]:
        parsed_in = _parse_json_arg(input_json, None)
        if parsed_in is None or not isinstance(parsed_in, dict):
            return {"ok": False, "error": "`input_json` phải là chuỗi JSON object hợp lệ (VD: '{\"x\": 10}')."}
        return _get_vault().run_tool(tool_name, input_data=parsed_in, timeout_seconds=8.0)

    def _tool_register_python_tool(
        tool_name: str,
        description: str,
        code: str,
        test_cases_json: str,
        category: str = "general_math",
        input_schema_json: str = "{}",
    ) -> dict[str, Any]:
        parsed_tcs = _parse_json_arg(test_cases_json, None)
        if not isinstance(parsed_tcs, list) or not parsed_tcs:
            return {"ok": False, "error": "`test_cases_json` phải là mảng JSON chứa ít nhất 1 test case."}
        parsed_schema = _parse_json_arg(input_schema_json, {})
        if not isinstance(parsed_schema, dict):
            parsed_schema = {}
        return _get_vault().register_and_verify_tool(
            tool_name=tool_name,
            description=description,
            code=code,
            test_cases=parsed_tcs,
            input_schema=parsed_schema,
            category=category,
            created_by="chat_ai_agent",
            auto_activate=True,
        )

    def _tool_propose_iso_plan_hitl1(
        company_full_name: str,
        tax_code: str,
        hq_address: str,
        certification_scope: str,
        management_systems: list[str],
        productivity_tools: list[str] | None = None,
    ) -> dict[str, Any]:
        from src.graphs.main_workflow import ISOAgentOrchestrator

        systems = [normalize_tcvn6909(str(s)).strip() for s in (management_systems or []) if str(s).strip()]
        if not systems:
            return {"ok": False, "error": "Cần ít nhất 1 hệ thống quản lý (VD: 'ISO 9001:2015')."}
        tools_list = [normalize_tcvn6909(str(p)).strip() for p in (productivity_tools or []) if str(p).strip()]
        try:
            scope_clean = normalize_tcvn6909(certification_scope).strip()
            prof = CompanyProfile(
                company_full_name=normalize_tcvn6909(company_full_name).strip(),
                tax_code=str(tax_code).strip(),
                hq_address=normalize_tcvn6909(hq_address).strip(),
                scopes=ScopeInfo(assessment_scope=scope_clean, certification_scope=scope_clean),
                management_systems=systems,
                productivity_tools=tools_list,
            )
        except Exception as exc:
            return {"ok": False, "error": f"Hồ sơ doanh nghiệp chưa hợp lệ: {str(exc)[:240]}"}

        eff_owner = (owner_id or _infer_tg_owner_from_session_id(session_id) or "admin").strip()
        orch = ISOAgentOrchestrator(web_store=mem)
        res = orch.create_plan_hitl1(prof, session_id=session_id or client_key, owner_id=eff_owner)
        mp = res.get("master_plan")
        docs = mp.documents if mp is not None else []
        summary_vi = mp.summary_vi if mp is not None else ""
        task_id = str(res.get("task_id") or "")
        if hitl1_acc is not None and task_id:
            hitl1_acc.update(
                {
                    "task_id": task_id,
                    "doc_count": len(docs),
                    "summary_vi": summary_vi,
                    "company_full_name": prof.company_full_name,
                }
            )
        return {
            "ok": True,
            "hitl_1_pending": True,
            "task_id": task_id,
            "status": res.get("status", "awaiting-hitl-1"),
            "doc_count": len(docs),
            "summary_vi": summary_vi,
            "documents": [{"doc_code": d.doc_code, "doc_title": d.doc_title, "action": d.action} for d in docs[:15]],
            "note": "Đã dừng tại cổng HITL #1 chờ người dùng xác nhận phê duyệt trước khi tạo file Word.",
        }

    def _tool_review_learning_governance(
        auto_reject_blocked: bool = True,
        run_vault_audit: bool = True,
    ) -> dict[str, Any]:
        from src.agents.learning_governor_agent import run_learning_governor

        rep = run_learning_governor(
            trigger_source=f"chat:{client_key}",
            auto_reject_blocked=bool(auto_reject_blocked),
            allow_auto_apply_low_risk=False,  # Chat tool luôn giữ cổng duyệt tay cho skill_patch!
            run_vault_audit=bool(run_vault_audit),
            enable_llm_brief=False,
            save_report=True,
            emit_trace=True,
            db=mem.db,
        )
        return {
            "ok": True,
            "report_id": rep.report_id,
            "governance_score": rep.governance_score,
            "status": rep.status,
            "reviewed_count": rep.reviewed_count,
            "recommended_count": rep.recommended_count,
            "rejected_count": rep.rejected_count,
            "deferred_count": rep.deferred_count,
            "poisoning_blocked_count": rep.poisoning_blocked_count,
            "template_maps_count": rep.template_maps_count,
            "parent_brief_vi": rep.parent_brief_vi,
            "recommendations_vi": rep.recommendations_vi,
        }

    def _tool_optimize_or_repair_python_tool(
        tool_name: str,
        action: str = "inspect",
        candidate_code: str = "",
        change_reason: str = "",
        target_version: int | None = None,
    ) -> dict[str, Any]:
        from src.agents.python_tool_optimizer_agent import (
            MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY,
            evaluate_champion_vs_challenger,
            repair_tool_on_failure,
        )

        act = (action or "inspect").strip().lower()
        tname = (tool_name or "").strip().lower()
        py_vault = _get_vault()
        if act == "inspect":
            rec = py_vault.get_tool(tname)
            if rec is None:
                return {"ok": False, "error": f"Không tìm thấy tool '{tname}'."}
            return {
                "ok": True,
                "tool_name": rec["tool_name"],
                "active_version": rec["version"],
                "status": rec["status"],
                "failure_count": rec["failure_count"],
                "consecutive_failures": rec["consecutive_failures"],
                "last_error": rec["last_error"],
                "attempts_today": py_vault.count_daily_sk19_attempts(tname),
                "daily_limit": MAX_SK19_ATTEMPTS_PER_TOOL_PER_DAY,
                "versions": py_vault.list_tool_versions(tname, limit=10),
                "recent_failures": py_vault.list_failure_events(tname, limit=10),
            }
        if act == "rollback":
            return py_vault.rollback_tool_version(
                tname,
                target_version=target_version,
                reason=change_reason or f"chat_rollback:{client_key}",
                rolled_back_by=f"chat:{client_key}",
            )
        if act == "benchmark":
            if not (candidate_code or "").strip():
                return {"ok": False, "error": "Cần cung cấp `candidate_code` khi action='benchmark'."}
            rep = evaluate_champion_vs_challenger(
                tool_name=tname,
                candidate_code=candidate_code,
                change_reason=change_reason,
                stage_to_hitl=True,
                trigger_source=f"chat:{client_key}",
                vault=py_vault,
                db=py_vault.db,
            )
            return {"ok": rep.decision == "staged_for_approval", **rep.model_dump(mode="json")}
        if act == "repair":
            rep = repair_tool_on_failure(
                tool_name=tname,
                candidate_code=candidate_code,
                change_reason=change_reason,
                enable_llm=False,
                stage_to_hitl=True,
                vault=py_vault,
                db=py_vault.db,
            )
            return {"ok": rep.decision in ("staged_for_approval", "healthy_no_action"), **rep.model_dump(mode="json")}
        return {"ok": False, "error": f"action '{act}' không hợp lệ (chọn inspect | repair | benchmark | rollback)."}

    def _tool_render_chart_artifact(
        chart_type: str,
        title: str,
        labels_json: str,
        datasets_json: str,
        unit: str = "",
    ) -> dict[str, Any]:
        from src.formatting.chart_renderer import render_chart_png

        labels_raw = _parse_json_arg(labels_json, [])
        datasets_raw = _parse_json_arg(datasets_json, [])
        if not isinstance(labels_raw, list) or not labels_raw:
            return {"ok": False, "error": "Tham số `labels_json` phải là mảng JSON không rỗng."}
        if not isinstance(datasets_raw, list) or not datasets_raw:
            return {"ok": False, "error": "Tham số `datasets_json` phải là mảng JSON không rỗng."}

        clean_title = normalize_tcvn6909(title.strip() or "Biểu đồ phân tích")
        clean_unit = normalize_tcvn6909(unit.strip())
        aid = f"ART-{uuid4().hex[:10].upper()}"
        fname = f"{_safe_chat_slug(clean_title, 'bieu-do')}_{aid[-6:]}.png"

        try:
            png_bytes = render_chart_png(
                chart_type=chart_type,
                title=clean_title,
                labels=[str(x) for x in labels_raw],
                datasets=datasets_raw,
                unit=clean_unit,
                output_path=None,
            )
        except Exception as exc:
            return {"ok": False, "error": f"Không vẽ được biểu đồ: {exc}"}

        chart_spec = {
            "chart_type": (chart_type or "bar").strip().lower(),
            "title": clean_title,
            "unit": clean_unit,
            "labels": [normalize_tcvn6909(str(x)) for x in labels_raw],
            "datasets": datasets_raw,
        }
        meta = mem.save_chat_artifact(
            session_id=session_id or "chat_session",
            client_key=client_key,
            kind="chart_png",
            title=clean_title,
            filename=fname,
            mime_type="image/png",
            artifact_bytes=png_bytes,
            file_path="",
            qa_passed=True,
            metadata={"chart_spec": chart_spec},
            artifact_id=aid,
        )
        if artifacts_acc is not None:
            artifacts_acc.append(meta)
        _emit_chat_progress(progress_cb, "artifact", meta)
        return {
            "ok": True,
            "artifact_id": meta["artifact_id"],
            "filename": fname,
            "download_path": meta["download_path"],
            "chart_type": chart_spec["chart_type"],
            "title": clean_title,
            "note": "Có thể truyền artifact_id này vào `embedded_chart_ids_json` khi gọi `export_chat_docx` để nhúng thẳng biểu đồ vào file Word.",
        }

    def _tool_export_chat_docx(
        title: str,
        doc_code: str = "",
        sections_json: str = "[]",
        template_keyword_or_id: str = "",
        custom_instructions: str = "",
        company_name: str = "",
        tax_code: str = "",
        hq_address: str = "",
        scope: str = "",
        include_signature_block: bool = True,
        embedded_chart_ids_json: str = "[]",
    ) -> dict[str, Any]:
        return _export_chat_docx_core(
            mem=mem,
            session_id=session_id,
            client_key=client_key,
            mem_company_name=mem_company_name,
            profile=profile,
            rag_dicts_acc=rag_dicts_acc,
            llm_router=llm_router,
            long_term_facts=long_term_facts,
            artifacts_acc=artifacts_acc,
            progress_cb=progress_cb,
            title=title,
            doc_code=doc_code,
            sections_json=sections_json,
            template_keyword_or_id=template_keyword_or_id,
            custom_instructions=custom_instructions,
            company_name=company_name,
            tax_code=tax_code,
            hq_address=hq_address,
            scope=scope,
            include_signature_block=include_signature_block,
            embedded_chart_ids_json=embedded_chart_ids_json,
            is_telegram=is_telegram,
        )

    def _tool_query_legal_vertical_and_matrix(
        sector_code: str = "",
        law_keyword: str = "",
        iso_standards_csv: str = "",
    ) -> dict[str, Any]:
        return execute_query_legal_vertical_and_matrix(
            mem.db, sector_code=sector_code, law_keyword=law_keyword, iso_standards_csv=iso_standards_csv
        )

    def _tool_audit_enterprise_legal_gap(
        task_id: str = "",
        sector_code: str = "",
        iso_standards_csv: str = "",
    ) -> dict[str, Any]:
        scope = _resolve_chat_owner_scope(user_role, owner_id, session_id, owner_ids)
        return execute_audit_enterprise_legal_gap(
            mem.db, task_id=task_id, sector_code=sector_code, iso_standards_csv=iso_standards_csv, owner_scope=scope
        )

    def _tool_scan_product_hs_and_industry_codes(business_description: str, product_names_csv: str = "") -> dict[str, Any]:
        return execute_scan_product_hs_and_industry_codes(
            mem.db, business_description=business_description, product_names_csv=product_names_csv
        )

    def _tool_calculate_iso_quotation(
        company_name: str,
        business_description: str = "",
        employee_count: int = 30,
        department_count: int = 4,
        farming_area_ha: float = 0.0,
        site_count: int = 1,
        standards_csv: str = "ISO 9001:2015",
        discount_pct: float = 0.0,
        include_iaf: bool = True,
        need_layout: bool = False,
        trainee_count: int = 0,
    ) -> dict[str, Any]:
        return execute_calculate_iso_quotation(
            principal=principal,
            company_name=company_name,
            business_description=business_description,
            employee_count=employee_count,
            department_count=department_count,
            farming_area_ha=farming_area_ha,
            site_count=site_count,
            standards_csv=standards_csv,
            discount_pct=discount_pct,
            include_iaf=include_iaf,
            need_layout=need_layout,
            trainee_count=trainee_count,
            user_role=user_role,
            owner_id=owner_id,
            owner_ids=owner_ids,
        )

    def _tool_search_sales_hs_catalog(query: str, top_k: int = 5) -> dict[str, Any]:
        return execute_search_sales_hs_catalog(mem.db, query=query, top_k=top_k)

    def _tool_get_vietcombank_usd_rate() -> dict[str, Any]:
        return execute_get_vietcombank_usd_rate()

    def _tool_list_crm_companies(stage: str = "", limit: int = 20) -> dict[str, Any]:
        return execute_list_crm_companies(
            mem.db, principal=principal, stage=stage, limit=limit, user_role=user_role, owner_id=owner_id, owner_ids=owner_ids
        )

    declarations.extend(LEGAL_CHAT_TOOL_DECLARATIONS)
    declarations.extend(SALES_CHAT_TOOL_DECLARATIONS)
    handlers = {
        "search_knowledge_base": _tool_search_kb,
        "search_long_term_memory": _tool_search_mem,
        "save_memory_fact": _tool_save_mem_fact,
        "forget_memory_fact": _tool_forget_mem_fact,
        "inspect_google_drive_tree": _tool_drive_tree,
        "fetch_drive_template_preview": _tool_fetch_drive_template,
        "run_python_analysis": _tool_sandbox,
        "list_python_tools": _tool_list_python_tools,
        "run_saved_python_tool": _tool_run_saved_python_tool,
        "register_python_tool": _tool_register_python_tool,
        "propose_iso_plan_hitl1": _tool_propose_iso_plan_hitl1,
        "review_learning_governance": _tool_review_learning_governance,
        "optimize_or_repair_python_tool": _tool_optimize_or_repair_python_tool,
        "render_chart_artifact": _tool_render_chart_artifact,
        "export_chat_docx": _tool_export_chat_docx,
        "query_legal_vertical_and_matrix": _tool_query_legal_vertical_and_matrix,
        "audit_enterprise_legal_gap": _tool_audit_enterprise_legal_gap,
        "scan_product_hs_and_industry_codes": _tool_scan_product_hs_and_industry_codes,
        "calculate_iso_quotation": _tool_calculate_iso_quotation,
        "search_sales_hs_catalog": _tool_search_sales_hs_catalog,
        "get_vietcombank_usd_rate": _tool_get_vietcombank_usd_rate,
        "list_crm_companies": _tool_list_crm_companies,
    }
    if str(user_role or "admin").strip().lower() != "admin":
        blocked = {"review_learning_governance", "optimize_or_repair_python_tool", "register_python_tool"}
        if not can_use_sales:
            blocked |= SALES_ONLY_CHAT_TOOL_NAMES
        declarations = [d for d in declarations if d.get("name") not in blocked]
        handlers = {k: v for k, v in handlers.items() if k not in blocked}
    return declarations, handlers


def _extract_memorable_fact(user_message: str) -> str | None:
    """Tự động phát hiện thông tin, sở thích, bối cảnh công việc & quy tắc bền vững để lưu thẳng vào Trí nhớ Dài hạn (không cần hỏi duyệt)."""
    cleaned = re.sub(r"\s+", " ", (user_message or "")).strip()
    if len(cleaned) < 12:
        return None
    low = cleaned.lower()

    # Bỏ qua câu chào hỏi / xác nhận xã giao ngắn
    trivial_prefixes = ("xin chào", "chào bạn", "chào ", "hello", "hi ", "hey", "ok", "cảm ơn", "thanks", "được rồi", "ừ", "vâng")
    if any(low == t.strip() or (low.startswith(t) and len(cleaned) < 35) for t in trivial_prefixes):
        return None

    # 1. Chỉ thị ghi nhớ / ưu tiên rõ ràng (lưu kể cả khi kết thúc bằng dấu ?)
    explicit_triggers = (
        "ghi nhớ", "nhớ giúp", "lưu ý", "luôn dùng", "mặc định", "ưu tiên",
        "hãy luôn", "đừng dùng", "không dùng", "từ nay", "sau này", "chốt ", "quy ước",
    )
    if any(t in low for t in explicit_triggers):
        return cleaned[:320]

    # Bỏ qua câu hỏi thuần túy (hỏi định nghĩa, hỏi nhắc lại lịch sử, yêu cầu giải thích)
    is_question = cleaned.endswith("?") or any(
        low.startswith(q)
        for q in (
            "nhắc lại", "bạn có thể", "có thể ", "là gì", "thế nào", "tại sao", "vì sao",
            "làm sao", "ở đâu", "bao nhiêu", "khi nào", "hãy giải thích", "giải thích", "cho tôi hỏi",
        )
    )
    if is_question:
        return None

    # 2. Thông tin cá nhân, doanh nghiệp, sở thích phong cách, quyết định thực tế
    context_triggers = (
        "tôi tên", "gọi tôi là", "mình tên", "mình là", "tôi là ", "tôi làm", "phụ trách",
        "công ty tôi", "doanh nghiệp tôi", "bên tôi", "bên mình", "chúng tôi",
        "nhà máy", "xưởng", "phạm vi", "mã số thuế", "mst", "địa chỉ", "nhân sự", "quy mô",
        "sản xuất", "kinh doanh", "lĩnh vực", "áp dụng iso", "chứng nhận",
        "trả lời ngắn", "trả lời chi tiết", "phong cách", "giọng điệu", "tôi thích", "tôi không thích",
        "quy định nội bộ", "nguyên tắc", "quyết định", "kinh nghiệm",
    )
    if any(t in low for t in context_triggers):
        return cleaned[:320]

    # 3. Nhận định / quy tắc nghiệp vụ ISO-NSCL-Pháp luật người dùng tự chia sẻ (không phải câu hỏi)
    domain_signals = (
        "iso", "tcvn", "qcvn", "hợp chuẩn", "hợp quy", "5s", "kaizen", "lean", "kpi",
        "mfca", "haccp", "luật", "nghị định", "thông tư", "điều khoản", "quy trình", "biểu mẫu", "hồ sơ",
    )
    if len(cleaned) >= 28 and any(sig in low for sig in domain_signals):
        return cleaned[:320]

    return None


def _build_offline_memory_reply(
    *,
    user_message: str,
    history: list[dict[str, Any]],
    profile: CompanyProfile | None,
    plan: MasterDocumentPlan | None,
    plan_summary: dict[str, Any] | None = None,
    long_term_facts: list[str],
    rag_hits: list[dict[str, Any]],
    drive_tree_preview: str,
    cold_session_hits: list[dict[str, Any]] | None = None,
    display_name: str = "",
) -> str:
    """Phản hồi tư vấn ISO thân thiện, có trí nhớ khi chạy chế độ dry-run (chưa gắn GEMINI_API_KEY)."""
    low = user_message.lower()
    lines: list[str] = []
    safe_name = _sanitize_display_name(display_name)
    caller_label = f"anh/chị {safe_name}" if safe_name else "anh/chị"

    # 1. Nếu người dùng hỏi lại trí nhớ / ngữ cảnh phiên trước
    if any(k in low for k in ("nhớ", "vừa nói", "lịch sử", "thông tin công ty", "tóm tắt", "mã số thuế", "mst", "địa chỉ", "phạm vi")):
        if profile is not None:
            lines.append(f"Mình vẫn ghi nhớ đầy đủ hồ sơ của **{profile.company_full_name}** (MST: `{profile.tax_code}`) để hỗ trợ {caller_label}:")
            lines.append(f"- **Trụ sở chính:** {profile.hq_address}")
            lines.append(f"- **Địa chỉ thực hiện (ĐG/ĐT/TV):** {'; '.join(profile.execution_addresses)}")
            lines.append(f"- **Phạm vi:** {profile.scopes.certification_scope}")
            if profile.management_systems:
                lines.append(f"- **Hệ thống quản lý:** {', '.join(profile.management_systems)}")
            if profile.productivity_tools:
                lines.append(f"- **Công cụ NSCL:** {', '.join(profile.productivity_tools)}")
            if profile.conformity_standards:
                conf_str = ", ".join(f"{c.standard_code} ({c.conformity_type.value})" for c in profile.conformity_standards)
                lines.append(f"- **Hợp chuẩn / Hợp quy:** {conf_str}")
        else:
            prev_user_msgs = [m["content"] for m in history if m["role"] == "user"][:-1]
            if prev_user_msgs:
                lines.append(f"Mình vẫn lưu đầy đủ nội dung {len(prev_user_msgs)} lượt trao đổi trước của {caller_label} trong phiên này:")
                for idx, pm in enumerate(prev_user_msgs[-5:], start=1):
                    lines.append(f"{idx}. {pm[:160]}")
            else:
                lines.append(
                    f"Mình đã bật trí nhớ phiên bền vững cho {caller_label}, hiện chưa có hồ sơ công ty nào được nhập. "
                    "Anh/chị có thể gửi thông tin doanh nghiệp trực tiếp tại đây hoặc điền nhanh ở biểu mẫu để mình hỗ trợ ngay nhé."
                )

        if long_term_facts:
            lines.append("\n**Các ghi nhớ dài hạn mình đã lưu:**")
            for f in long_term_facts[-5:]:
                lines.append(f"- {f}")

        if cold_session_hits:
            lines.append("\n**Trích xuất từ các phiên trước (FTS5):**")
            for h in cold_session_hits[:3]:
                lines.append(f"- `[Phiên {h['session_id']}]` {h['content'][:180]}")

    # 2. Nếu hỏi về cây Google Drive
    if any(k in low for k in ("drive", "cây thư mục", "mẫu nào", "file mẫu")) and drive_tree_preview:
        lines.append("\n**Sơ đồ cây kho mẫu Google Drive hiện có:**")
        lines.append(f"```text\n{drive_tree_preview[:1000]}\n```")

    # 3. Nếu hỏi về kế hoạch tài liệu hiện tại
    if plan is not None and any(k in low for k in ("kế hoạch", "danh mục", "tài liệu", "tích hợp", "lược bỏ", "ims")):
        lines.append(f"\n**Kế hoạch hồ sơ hiện tại ({len(plan.documents)} tài liệu):** {plan.summary_vi}")
        for d in plan.documents[:8]:
            lines.append(f"- `{d.doc_code}` — {d.doc_title} (`{d.action}`)")
    elif plan_summary is not None and any(k in low for k in ("kế hoạch", "danh mục", "tài liệu", "tích hợp", "lược bỏ", "ims")):
        p_docs = plan_summary.get("documents") or []
        p_count = int(plan_summary.get("doc_count", len(p_docs)))
        lines.append(f"\n**Kế hoạch hồ sơ hiện tại ({p_count} tài liệu):** {plan_summary.get('summary_vi', '')}")
        for d in p_docs[:8]:
            if isinstance(d, dict):
                lines.append(f"- `{d.get('doc_code', '')}` — {d.get('doc_title', '')} (`{d.get('action', '')}`)")

    # 4. Bổ sung tri thức truy xuất từ các kho RAG phân luồng
    if rag_hits:
        buckets_used = list(dict.fromkeys(h["bucket"] for h in rag_hits))
        lines.append(f"\n**Thông tin đối chiếu từ kho tri thức nội bộ** (`{', '.join(buckets_used)}`):")
        for hit in rag_hits[:3]:
            snippet = re.sub(r"\s+", " ", hit["content"]).strip()[:280]
            lines.append(f"- **[{hit['bucket']} / {hit['source_file']}]**: {snippet}...")

    if not lines:
        prev_count = max(0, len(history) - 1)
        lines.append(
            f"Mình đã ghi nhận trao đổi của {caller_label} vào bộ nhớ phiên (đã lưu bền vững {prev_count} lượt trước đó). "
            "Để mình tư vấn chuyên sâu tự nhiên bằng Gemini, anh/chị cấu hình thêm `GEMINI_API_KEY` trong `.env` hoặc Environment Variables nhé."
        )

    return normalize_tcvn6909("\n".join(lines))


def _infer_tg_owner_from_session_id(session_id: str) -> str:
    """Suy ra owner_id Telegram chuẩn `tg:<uid>` từ `TG-<uid>` hoặc `TG-<uid>-<suffix>` (giữ tương thích ID cũ như `TG-USER-1`)."""
    sid = str(session_id or "").strip()
    if not sid.startswith("TG-"):
        return ""
    match = re.match(r"^TG-(\d+)(?:-|$)", sid)
    if match:
        return f"tg:{match.group(1)}"
    return f"tg:{sid[3:].strip()}"


def _resolve_chat_owner_scope(
    user_role: str,
    owner_id: str,
    session_id: str,
    owner_ids: set[str] | None = None,
) -> set[str] | None:
    """Xác định phạm vi doanh nghiệp được phép lấy làm ví dụ (Admin=None thấy hết; Member bị khóa cứng theo owner)."""
    if str(user_role or "").strip().lower() == "admin" and owner_ids is None:
        return None
    if owner_ids is not None:
        return {str(x).strip() for x in owner_ids if str(x).strip()}
    keys: set[str] = {str(x).strip() for x in (owner_id, session_id) if str(x or "").strip()}
    if owner_id.startswith("tg:"):
        keys.add(f"TG-{owner_id[3:]}")
    elif session_id.startswith("TG-"):
        inferred_tg = _infer_tg_owner_from_session_id(session_id)
        if inferred_tg:
            keys.add(inferred_tg)
    return keys or {"__anonymous__"}


def _format_bundle_example_line(
    mem: PersistentWebMemoryStore,
    bundle: dict[str, Any],
    *,
    selected_task_id: str,
) -> str:
    tid = str(bundle.get("task_id") or "")
    cname = str(bundle.get("company_name") or tid)
    sys_txt = ", ".join(bundle.get("systems") or ["ISO"])
    tag = " (đang chọn)" if tid == selected_task_id else ""
    docs = mem.list_generated_docs(tid) if hasattr(mem, "list_generated_docs") else []
    forms = mem.list_operational_forms(tid) if hasattr(mem, "list_operational_forms") else []
    doc_codes = [str(d["doc_code"]) for d in docs[:5] if d.get("doc_code")]
    form_items = [f"{f.form_code}: {f.form_title}" for f in forms[:4] if getattr(f, "form_code", "")]
    row = f"- **{cname}** (`{tid}`{tag} · {sys_txt}): {len(docs)} tài liệu Word"
    if doc_codes:
        row += f" [mẫu: {', '.join(doc_codes)}]"
    if form_items:
        row += f"; {len(forms)} biểu mẫu HITL #3 [tiêu biểu: {'; '.join(form_items)}]"
    return row


def _build_authorized_enterprise_examples_block(
    mem: PersistentWebMemoryStore,
    *,
    user_role: str,
    owner_id: str,
    session_id: str,
    owner_ids: set[str] | None = None,
    selected_task_id: str = "",
) -> str:
    """Tổng hợp ví dụ minh họa từ hồ sơ & biểu mẫu thuộc quyền truy cập (cô lập bảo mật theo từng user/admin)."""
    if not hasattr(mem, "list_document_bundles"):
        return ""
    scope = _resolve_chat_owner_scope(user_role, owner_id, session_id, owner_ids)
    try:
        bundles = mem.list_document_bundles(limit=6, owner_ids=scope)
    except Exception as exc:
        logger.debug("Bỏ qua nạp ví dụ doanh nghiệp cho chat: %s", exc)
        return ""
    if not bundles:
        return ""

    sel_tid = str(selected_task_id or "").strip()
    ordered = [b for b in bundles if b.get("task_id") == sel_tid]
    ordered.extend(b for b in bundles if b.get("task_id") != sel_tid)
    lines = [_format_bundle_example_line(mem, b, selected_task_id=sel_tid) for b in ordered[:3]]

    try:
        slot_row = mem.db.fetchone("SELECT COUNT(*) FROM template_slot_maps")
        slot_n = int(slot_row[0]) if slot_row else 0
        if slot_n > 0:
            lines.append(f"- *Kinh nghiệm cấu trúc mẫu đã tích lũy:* {slot_n} bản đồ biểu mẫu/slot từ các lần dựng & chỉnh sửa trước.")
    except Exception as exc:
        logger.debug("Bỏ qua đọc đếm template_slot_maps: %s", exc)

    scope_desc = "toàn hệ thống (Admin)" if scope is None else "riêng tài khoản hiện tại"
    return (
        f"Ví dụ thực tế được phép tham khảo ({scope_desc}):\n"
        + "\n".join(lines)[:1500]
        + "\nQuy tắc vận dụng: Trả lời chuẩn xác theo tiêu chuẩn ISO và pháp luật Việt Nam TRƯỚC; "
        "KHÔNG tự ý bó hẹp câu hỏi kiến thức chung vào riêng 1 doanh nghiệp. Chỉ trích dẫn các tài liệu/biểu mẫu bên trên "
        "làm ví dụ minh họa thực tế giúp người dùng hiểu cách áp dụng và triển khai hiệu quả."
    )


def _expand_combined_legal_buckets(clean_msg: str, routed_buckets: list[str]) -> list[str]:
    """Tự động mở rộng kho Pháp luật VN / Hợp chuẩn-Hợp quy / Kiểm soát tài liệu khi câu hỏi cần tư duy kết hợp."""
    low = normalize_tcvn6909(clean_msg or "").lower()
    expanded = list(routed_buckets)
    if any(k in low for k in ("luật", "nghị định", "thông tư", "pháp luật", "pháp lý", "quy định", "xử phạt", "bắt buộc", "hợp quy", "qcvn", "tcvn", "tccs")):
        if "kb_vietnam_laws" not in expanded:
            expanded.append("kb_vietnam_laws")
        if any(k in low for k in ("tcvn", "qcvn", "tccs", "hợp chuẩn", "hợp quy")) and "kb_conformity_regulations" not in expanded:
            expanded.append("kb_conformity_regulations")
    if any(k in low for k in ("biểu mẫu", "quy trình", "tài liệu", "vận dụng", "triển khai", "hệ thống")) and "kb_doc_control_and_ims" not in expanded:
        expanded.append("kb_doc_control_and_ims")
    return expanded[:4]


def run_chat_with_memory(
    session_id: str,
    user_message: str,
    *,
    selected_buckets: list[str] | None = None,
    response_depth: str = "standard",
    progress_cb: Any = None,
    store: PersistentWebMemoryStore | None = None,
    rag: PartitionedAgenticRAG | None = None,
    staging: KnowledgeStagingStore | None = None,
    router: GeminiRouter | None = None,
    user_role: str = "admin",
    owner_id: str = "",
    owner_ids: set[str] | None = None,
    selected_task_id: str = "",
    can_use_sales: bool = True,
    principal: Any | None = None,
    channel: str | None = None,
) -> dict[str, Any]:
    """Xử lý 1 lượt trò chuyện có đầy đủ trí nhớ phiên (DB), trí nhớ dài hạn, 7 kho RAG, biểu đồ, xuất Word và Native Tool-Calling."""
    t_start = time.perf_counter()
    depth_key = normalize_chat_depth(response_depth)
    depth_cfg = CHAT_DEPTH_PROFILES[depth_key]
    mem = store or get_web_memory_store()
    rag_engine = rag or get_rag_pipeline()
    staging_store = staging or get_staging_store()
    llm = router or get_chat_router()
    usage_before = llm.usage_snapshot()
    fallback_usage_delta: dict[str, int] = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    settings = get_settings()
    skill = get_skill_registry().get("SK-11")
    eff_channel = str(channel or "").strip().lower()
    is_telegram = (eff_channel == "telegram") if eff_channel else str(session_id or "").startswith("TG-")

    _emit_chat_progress(progress_cb, "status", {"stage": "memory", "text": "Đang nạp trí nhớ dài hạn & ngữ cảnh phiên..."})
    emit_agent_flow(session_id, "gateway", "done", view="chat_research", meta={"channel": "telegram" if is_telegram else "web"})
    emit_agent_flow(session_id, "chat_memory", "running", view="chat_research", edge_from="gateway", edge_to="chat_memory", meta={"depth": depth_key})
    clean_msg = normalize_tcvn6909(sanitize_prompt_input(user_message.strip()))
    ses_meta = mem.ensure_session(session_id, owner_id=(owner_id or None))

    # Đọc trạng thái workflow nhẹ (tránh giải mã/validate hàng chục DocumentAST ở mỗi lượt chat)
    ctx_loader = getattr(mem, "load_chat_workflow_context", None)
    profile: CompanyProfile | None = None
    plan: MasterDocumentPlan | None = None
    plan_summary: dict[str, Any] | None = None
    if callable(ctx_loader):
        wf_ctx = ctx_loader(session_id) or {}
        raw_prof = wf_ctx.get("company_profile")
        if isinstance(raw_prof, CompanyProfile):
            profile = raw_prof
        elif isinstance(raw_prof, dict) and raw_prof:
            try:
                profile = CompanyProfile.model_validate(raw_prof)
            except Exception as exc:
                logger.debug("Bỏ qua company_profile không hợp lệ trong chat context: %s", exc)
        raw_plan = wf_ctx.get("master_plan")
        if isinstance(raw_plan, MasterDocumentPlan):
            plan = raw_plan
        elif isinstance(raw_plan, dict):
            plan_summary = raw_plan
    else:
        wf_state = mem.load_workflow_state_by_session(session_id)
        profile = wf_state.get("company_profile")
        plan = wf_state.get("master_plan")
    client_key = (
        (profile.tax_code if profile and profile.tax_code else "")
        or str(ses_meta.get("tax_code") or "")
        or session_id
    ).strip()

    # 1. Lưu tin nhắn của người dùng vào DB + FTS5 Cold Archive trước (đảm bảo không bao giờ mất)
    user_rec = mem.append_message(session_id, role="user", content=clean_msg, client_key=client_key)

    # 2. Đọc lịch sử hội thoại + Nén phả hệ nếu vượt 70% ngân sách + Bộ nhớ nóng có trần cứng (<=2000 / <=1200)
    history = mem.get_messages(session_id, limit=60)
    if llm.is_ollama and llm.effective_num_ctx() <= 4096:
        max_hist_chars = min(depth_cfg["ollama_hist_chars"], 3600)
    elif llm.is_ollama:
        max_hist_chars = depth_cfg["ollama_hist_chars"]
    else:
        max_hist_chars = depth_cfg["gemini_hist_chars"]
    lineage = maybe_compress_session_lineage(
        session_id=session_id,
        client_key=client_key,
        messages=history,
        store=mem,
        router=llm,
        max_history_chars=max_hist_chars,
        keep_recent_turns=depth_cfg["keep_recent_turns"],
    )

    # Cập nhật ghi nhớ dài hạn nếu người dùng đưa ra quy tắc/thông tin cần nhớ
    fact = _extract_memorable_fact(clean_msg)
    company_key_name = profile.company_full_name if profile else f"Phiên {session_id}"
    company_tax = profile.tax_code if profile else session_id
    if fact:
        mem.upsert_client_memory(company_name=company_key_name, tax_code=company_tax, new_facts=[fact])

    lt_records = mem.get_client_memory(company_tax, limit=5)
    long_term_facts: list[str] = []
    for rec in lt_records:
        for f in rec.get("learned_facts", []):
            if f not in long_term_facts:
                long_term_facts.append(f)

    # Tách Project Rules (<= 2.000 ký tự) & User Preferences (<= 1.200 ký tự) chống trượt Prompt Cache
    project_rule_lines: list[str] = []
    if profile is not None:
        project_rule_lines.extend(
            [
                f"Doanh nghiệp: {profile.company_full_name} (MST: {profile.tax_code})",
                f"Trụ sở: {profile.hq_address}",
                f"Địa điểm thực hiện: {'; '.join(profile.execution_addresses)}",
                f"Phạm vi: {profile.scopes.certification_scope}",
                f"Hệ thống quản lý: {', '.join(profile.management_systems) or 'Chưa chọn'}",
                f"Công cụ NSCL: {', '.join(profile.productivity_tools) or 'Không'}",
            ]
        )
    if plan is not None:
        project_rule_lines.append(f"Kế hoạch IMS ({len(plan.documents)} TL): {plan.summary_vi}")
    elif plan_summary is not None:
        p_docs = plan_summary.get("documents") or []
        p_count = int(plan_summary.get("doc_count", len(p_docs)))
        project_rule_lines.append(f"Kế hoạch IMS ({p_count} TL): {plan_summary.get('summary_vi', '')}")
    hot_mem = build_bounded_hot_memory(
        project_rules=project_rule_lines,
        user_preferences=long_term_facts,
        router=llm,
    )

    # Tự động tra cứu Trí nhớ Dài hạn FTS5 (cô lập tuyệt đối theo client_key, <2ms trên SQLite):
    # Nhớ cả các lượt cũ đã bị nén trong cùng phiên dài (như Telegram) LẪN các phiên trước của cùng khách hàng!
    cold_session_hits: list[dict[str, Any]] = []
    if len(clean_msg) >= 12:
        recent_ids = {str(m.get("message_id") or "") for m in lineage["recent_messages"] if m.get("message_id")}
        recent_ids.add(str(user_rec.get("message_id") or ""))
        cold_session_hits = mem.search_past_sessions(
            clean_msg,
            client_key=client_key,
            exclude_message_ids=recent_ids,
            limit=4,
        )

    # 3. Truy xuất đa kho RAG phân luồng (chỉ truy xuất khi câu hỏi có tín hiệu chuyên môn / chọn kho rõ ràng — giữ hội thoại tự nhiên)
    from src.agents.intent_dispatcher_agent import (
        build_dispatch_guidance_block,
        run_intent_dispatcher,
    )

    dispatch_plan = run_intent_dispatcher(
        clean_msg,
        channel="chat",
        principal=principal,
        user_role=user_role,
    )
    should_query_rag = bool(selected_buckets) or llm.is_dry_run or rag_engine.has_domain_bucket_match(clean_msg)
    if should_query_rag:
        _emit_chat_progress(progress_cb, "status", {"stage": "rag", "text": "Đang tra cứu các kho tri thức RAG..."})
        allowed_rag_set = set(allowed_buckets_for_principal(principal, rag_engine.kb_cfg)) if principal is not None else None
        if allowed_rag_set is None and str(user_role or "admin").strip().lower() != "admin":
            from src.core.user_auth import AuthPrincipal, normalize_permissions_for_role
            tmp_p = AuthPrincipal(
                user_id="_chat", username="_chat", display_name="_chat", role="member",
                telegram_user_id="", owner_keys=frozenset(), primary_owner_id="",
                permissions=normalize_permissions_for_role("member", {"can_use_sales": bool(can_use_sales)}),
            )
            allowed_rag_set = set(allowed_buckets_for_principal(tmp_p, rag_engine.kb_cfg))
        raw_routed = list(
            selected_buckets
            or _expand_combined_legal_buckets(
                clean_msg,
                rag_engine.route_buckets_for_query(clean_msg, allowed_buckets=allowed_rag_set),
            )
        )
        if not selected_buckets:
            for dbk in dispatch_plan.requires_rag_buckets:
                if (allowed_rag_set is None or dbk in allowed_rag_set) and dbk not in raw_routed:
                    raw_routed.append(dbk)
        routed_buckets = [b for b in raw_routed if allowed_rag_set is None or b in allowed_rag_set]
        emit_agent_flow(session_id, "tool_dispatcher", "waiting_tool", view="chat_research", edge_from="chat_memory", edge_to="rag_7_buckets", meta={"buckets": routed_buckets})
        rag_chunks = rag_engine.multi_bucket_search(
            clean_msg,
            buckets=routed_buckets,
            top_k_per_bucket=depth_cfg["rag_top_k_per_bucket"],
            allowed_buckets=allowed_rag_set,
        )
        rag_dicts = [c.to_dict() for c in rag_chunks]
    else:
        routed_buckets = []
        rag_dicts = []

    # Đọc sơ đồ cây Drive nếu người dùng hỏi về file mẫu HOẶC dán trực tiếp link thư mục Google Drive trong khung chat
    drive_tree_preview = ""
    drive_url_match = re.search(r"https?://drive\.google\.com/[^\s<>\"']+", clean_msg, flags=re.IGNORECASE)
    if drive_url_match or any(
        k in clean_msg.lower() for k in ("drive", "ggdrive", "cây thư mục", "file mẫu", "mẫu nào", "template", "thư mục gốc")
    ):
        override_link = drive_url_match.group(0).rstrip(".,);") if drive_url_match else ""
        try:
            tree_data = DriveMCPClient().get_directory_tree(max_depth=10, folder_id_override=override_link)
            drive_tree_preview = (
                f"[Chế độ Drive: {tree_data.get('mode')} | Tổng số mục: {tree_data.get('total_nodes')}]\n"
                f"{tree_data.get('ascii_tree', '')}"
            )
        except Exception as exc:
            drive_tree_preview = f"[Lỗi đọc Google Drive: {exc}]"

    enterprise_examples_block = _build_authorized_enterprise_examples_block(
        mem,
        user_role=user_role,
        owner_id=owner_id,
        session_id=session_id,
        owner_ids=owner_ids,
        selected_task_id=selected_task_id,
    )

    safe_display_name = _sanitize_display_name(
        getattr(principal, "display_name", "") if principal is not None else ""
    )

    # 4. Sinh câu trả lời tự nhiên bằng hội thoại nhiều lượt chuẩn (multi-turn messages) trên Gemini/Ollama hoặc bộ tổng hợp offline
    if not llm.is_dry_run:
        # Gắn ngữ cảnh dự án / sở thích / tóm tắt cũ / ví dụ doanh nghiệp được cấp quyền vào system_instruction CHỈ KHI có dữ liệu thực
        context_parts: list[str] = []
        if safe_display_name and not is_telegram:
            context_parts.append(
                f"Tên hiển thị của người dùng trong phiên này: {safe_display_name} "
                "(gọi anh/chị hoặc theo tên một cách tự nhiên, không nhắc thông tin phân quyền)."
            )
        if project_rule_lines:
            context_parts.append(f"Thông tin dự án/hồ sơ hiện tại:\n{hot_mem['project_rules_block']}")
        if long_term_facts:
            context_parts.append(f"Các lưu ý/ưu tiên người dùng đã dặn:\n{hot_mem['user_preferences_block']}")
        if enterprise_examples_block:
            context_parts.append(enterprise_examples_block)
        assigned_org_block = _build_assigned_org_context_block(mem.db, principal)
        if assigned_org_block:
            context_parts.append(assigned_org_block)
        if lineage["summary_block"]:
            context_parts.append(f"Tóm tắt các lượt trao đổi trước đó:\n{lineage['summary_block']}")
        if cold_session_hits:
            cold_block = "\n".join(
                f"- [Phiên cũ {c['session_id']} / {c['role']}]: {c['content'][:260]}" for c in cold_session_hits
            )
            context_parts.append(f"Trích đoạn liên quan từ các phiên cũ cùng khách hàng:\n{cold_block}")

        full_system = skill.build_system_prompt()
        full_system += "\n\n" + build_dispatch_guidance_block(dispatch_plan)
        if is_telegram:
            full_system += "\n\n" + build_telegram_persona_guidance(display_name=safe_display_name)
        if depth_key == "deep":
            full_system += (
                "\n\n## Chế Độ Trả Lời Chuyên Sâu (`deep`)\n"
                "- Trình bày đầy đủ, có chiều sâu (các điều khoản liên quan, bảng so sánh, ngoại lệ, ví dụ thực tế và các bước triển khai cụ thể), "
                "không tự ý cắt ngắn làm mất ý quan trọng."
            )
        elif depth_key == "fast":
            full_system += (
                "\n\n## Chế Độ Trả Lời Nhanh (`fast`)\n"
                "- Đi thẳng vào trọng tâm, súc tích, rõ ràng theo gạch đầu dòng ngắn."
            )
        if context_parts:
            full_system = f"{full_system}\n\n## Ngữ Cảnh Trí Nhớ Đang Áp Dụng\n" + "\n\n".join(context_parts)
        full_system += (
            "\n\n## Trích Dẫn Knowledge Hub & Năng Lực\n"
            "- Khi `search_knowledge_base` trả về `knowledge_hub_docs` hoặc `capability_matches`, "
            "hãy kèm tóm tắt tiếng Việt ngắn gọn và đường dẫn Google Drive / PDF hợp lệ (không bịa link)."
        )

        # Xây dựng mảng lịch sử hội thoại chuẩn nhiều lượt (user / assistant) thay vì dồn 1 khối văn bản
        recent_msgs = lineage["recent_messages"]
        chat_turns: list[dict[str, str]] = []
        prior_msgs = recent_msgs[:-1] if recent_msgs and recent_msgs[-1].get("role") == "user" else recent_msgs
        msg_clip = depth_cfg["msg_clip_chars"]
        for m in prior_msgs:
            chat_turns.append(
                {
                    "role": "assistant" if m.get("role") == "assistant" else "user",
                    "content": str(m.get("content") or "")[:msg_clip],
                }
            )

        # Chỉ đính kèm ngữ cảnh RAG / Google Drive vào lượt hiện tại khi thực sự có dữ liệu truy xuất
        rag_max_chunks = depth_cfg["rag_max_chunks"]
        rag_chunk_chars = depth_cfg["rag_chunk_chars"]
        rag_block = "\n\n".join(
            f"[{h['bucket']} | {h['source_file']}]\n{h['content'][:rag_chunk_chars]}" for h in rag_dicts[:rag_max_chunks]
        )
        turn_addons: list[str] = []
        if rag_block:
            turn_addons.append(
                f"[Tài liệu tham chiếu từ Kho Tri Thức nội bộ ({', '.join(routed_buckets)}) — ưu tiên bám sát & trích nguồn nếu liên quan]:\n{rag_block}"
            )
        if drive_tree_preview:
            turn_addons.append(f"[Sơ đồ cây Google Drive hiện có]:\n{drive_tree_preview[:3000]}")

        final_user_content = (
            f"{clean_msg}\n\n---\n" + "\n\n".join(turn_addons)
            if turn_addons
            else clean_msg
        )
        chat_turns.append({"role": "user", "content": final_user_content})

        chat_tier = (settings.chat_model_tier or skill.model_tier or "gemini_flash").strip()
        chat_temp = 0.35 if rag_block else 0.6
        chat_max_tokens = depth_cfg["ollama_max_tokens"] if llm.is_ollama else depth_cfg["gemini_max_tokens"]
        tool_trace: list[dict[str, Any]] = []
        hitl1_acc: dict[str, Any] = {}
        artifacts_acc: list[dict[str, Any]] = []
        fallback_triggered = False
        active_provider = llm.provider
        active_model = llm.resolve_model_name(chat_tier)
        use_native_tools = (not llm.is_ollama) and bool(getattr(settings, "enable_chat_tool_calling", True))

        _emit_chat_progress(
            progress_cb,
            "status",
            {"stage": "llm", "text": f"Đang tổng hợp câu trả lời ({depth_key}) với {active_model}..."},
        )
        emit_agent_flow(session_id, "gemini_router", "running", view="chat_research", edge_from="chat_memory", edge_to="gemini_router", meta={"model": active_model, "depth": depth_key})

        def _on_tool_evt(evt_kind: str, payload: dict[str, Any]) -> None:
            tname = str(payload.get("tool") or "")
            label_map = {
                "search_knowledge_base": "Đang tra cứu 7 kho tri thức RAG...",
                "inspect_google_drive_tree": "Đang quét cây thư mục Google Drive...",
                "fetch_drive_template_preview": "Đang đọc cấu trúc file mẫu Drive...",
                "run_python_analysis": "Đang chạy tính toán Python Sandbox...",
                "run_saved_python_tool": "Đang chạy công cụ Python Vault...",
                "render_chart_artifact": "Đang vẽ biểu đồ báo cáo PNG...",
                "export_chat_docx": "Đang xuất file Word (.docx)...",
                "propose_iso_plan_hitl1": "Đang lập danh mục hồ sơ HITL #1...",
            }
            target_edge = (
                "rag_7_buckets"
                if tname == "search_knowledge_base"
                else (
                    "python_sandbox"
                    if tname in ("run_python_analysis", "run_saved_python_tool", "render_chart_artifact", "export_chat_docx")
                    else "tool_dispatcher"
                )
            )
            if evt_kind == "tool_start":
                emit_agent_flow(
                    session_id,
                    "tool_dispatcher",
                    "waiting_tool",
                    view="chat_research",
                    edge_from="chat_memory" if target_edge == "tool_dispatcher" else "tool_dispatcher",
                    edge_to=target_edge,
                    meta={"tool": tname},
                )
                _emit_chat_progress(
                    progress_cb,
                    "status",
                    {"stage": "tool", "tool": tname, "text": label_map.get(tname, f"Đang gọi công cụ `{tname}`...")},
                )
            elif evt_kind == "tool_done":
                emit_agent_flow(session_id, "tool_dispatcher", "done", view="chat_research", meta={"tool": tname, "ok": bool(payload.get("ok", True))})

        try:
            if use_native_tools:
                t_decls, t_handlers = _build_chat_tools(
                    rag_engine=rag_engine,
                    mem=mem,
                    client_key=client_key,
                    rag_dicts_acc=rag_dicts,
                    routed_buckets_acc=routed_buckets,
                    session_id=session_id,
                    company_name=company_key_name,
                    hitl1_acc=hitl1_acc,
                    artifacts_acc=artifacts_acc,
                    profile=profile,
                    llm_router=llm,
                    long_term_facts=long_term_facts,
                    progress_cb=progress_cb,
                    user_role=user_role,
                    owner_id=owner_id,
                    owner_ids=owner_ids,
                    can_use_sales=can_use_sales,
                    principal=principal,
                    is_telegram=is_telegram,
                )
                raw_reply, tool_trace = llm.generate_chat_with_tools(
                    chat_turns,
                    tool_declarations=t_decls,
                    tool_handlers=t_handlers,
                    system_instruction=full_system,
                    tier=chat_tier,
                    temperature=chat_temp,
                    max_tokens=chat_max_tokens,
                    max_tool_rounds=4,
                    on_tool_event=_on_tool_evt,
                )
            else:
                raw_reply = llm.generate_chat(
                    chat_turns,
                    system_instruction=full_system,
                    tier=chat_tier,
                    temperature=chat_temp,
                    max_tokens=chat_max_tokens,
                )
            active_model = getattr(llm, "last_model_used", "") or active_model
            fallback_triggered = fallback_triggered or bool(getattr(llm, "last_model_fallback_used", False))
        except Exception as exc:
            # Nếu đang chạy Hybrid (Chat dùng Gemini) mà mất mạng / hết quota đột xuất -> tự động hạ cánh về Ollama Local!
            if router is None and not llm.is_ollama and settings.effective_llm_provider == "ollama":
                logger.warning("Gemini Chat lỗi (%s) — tự động chuyển dự phòng sang Ollama Local.", exc)
                fallback_triggered = True
                fallback_llm = get_gemini_router()
                fb_usage_before = fallback_llm.usage_snapshot()
                active_provider = fallback_llm.provider
                active_model = fallback_llm.resolve_model_name(chat_tier)
                raw_reply = fallback_llm.generate_chat(
                    chat_turns,
                    system_instruction=full_system,
                    tier=chat_tier,
                    temperature=chat_temp,
                    max_tokens=1024,
                )
                if fallback_llm is not llm:
                    fallback_usage_delta = fallback_llm.usage_delta(fb_usage_before)
            else:
                raise

        reply_text = normalize_tcvn6909(raw_reply)
    else:
        tool_trace = []
        hitl1_acc = {}
        artifacts_acc = []
        fallback_triggered = False
        active_provider = "dry_run"
        active_model = "offline"
        reply_text = _build_offline_memory_reply(
            user_message=clean_msg,
            history=history,
            profile=profile,
            plan=plan,
            plan_summary=plan_summary,
            long_term_facts=long_term_facts,
            rag_hits=rag_dicts,
            drive_tree_preview=drive_tree_preview,
            cold_session_hits=cold_session_hits,
            display_name=safe_display_name,
        )

    reply_text = _maybe_apply_telegram_docx_overflow(
        reply_text=reply_text,
        is_telegram=is_telegram,
        mem=mem,
        session_id=session_id,
        client_key=client_key,
        company_name=company_key_name,
        profile=profile,
        rag_dicts_acc=rag_dicts,
        llm_router=llm,
        long_term_facts=long_term_facts,
        artifacts_acc=artifacts_acc,
        tool_trace=tool_trace,
        progress_cb=progress_cb,
    )

    # 5. Chế độ ghi nhớ hội thoại:
    # - Mặc định `direct_long_term`: KHÔNG lưu tạm 7 ngày, KHÔNG hỏi duyệt, giữ 7 kho RAG sạch chỉ chứa tài liệu/luật gốc!
    #   (Thông tin/quy tắc/sở thích đã được tự động lưu vĩnh viễn vào `client_long_term_memory` + toàn bộ hội thoại vào FTS5.)
    # - Tùy chọn `staging_7d`: chỉ bật lại nếu người dùng chủ động đặt CHAT_MEMORY_MODE=staging_7d trong .env.
    memory_mode = settings.effective_chat_memory_mode
    staged_candidates: list[dict[str, Any]] = []
    pending_count = 0
    expiring_soon_count = 0

    if memory_mode == "staging_7d":
        staged_candidates = staging_store.extract_and_stage_from_chat(
            session_id=session_id,
            user_message=clean_msg,
            assistant_reply=reply_text,
            router=llm,
        )
        digest = staging_store.build_weekly_digest(warn_before_hours=48)
        pending_count = int(digest["total_pending"])
        expiring_soon_count = int(digest["expiring_soon_count"])
        if settings.enable_proactive_staging_reminders and expiring_soon_count > 0:
            reply_text = (
                f"{reply_text}\n\n---\n"
                f"{digest['digest_markdown']}\n"
                "*(Vào mục **Duyệt Bộ nhớ Tạm / Vá Skill** ở Tab 3 để phê duyệt.)*"
            )

    # 7. Lưu phản hồi của AI vào DB + FTS5 Cold Archive vĩnh viễn (không hết hạn)
    emit_agent_flow(
        session_id,
        "chat_memory",
        "done",
        view="chat_research",
        edge_from="chat_memory",
        edge_to="gemini_router",
        meta={"model": active_model, "depth": depth_key, "tools_count": len(tool_trace), "artifacts_count": len(artifacts_acc)},
    )
    assistant_rec = mem.append_message(
        session_id,
        role="assistant",
        agent_name="chat_memory_agent",
        content=reply_text,
        client_key=client_key,
        metadata={
            "memory_mode": memory_mode,
            "response_depth": depth_key,
            "routed_buckets": routed_buckets,
            "citations": [f"[{h['bucket']}] {h['source_file']}" for h in rag_dicts[:4]],
            "fact_saved": fact or "",
            "staged_candidates": staged_candidates,
            "staging_pending_count": pending_count,
            "staging_expiring_soon_count": expiring_soon_count,
            "lineage_summary_id": lineage["latest_summary_id"],
            "cold_session_hits_count": len(cold_session_hits),
            "tool_calls_used": [t["tool"] for t in tool_trace],
            "hitl_1_task_id": str(hitl1_acc.get("task_id") or ""),
            "artifacts": artifacts_acc,
        },
    )
    if artifacts_acc:
        mem.link_chat_artifacts_to_message(
            [str(a.get("artifact_id") or "") for a in artifacts_acc],
            str(assistant_rec.get("message_id") or ""),
        )

    # Hợp nhất & giải quyết mâu thuẫn trí nhớ dài hạn ở nền (0 ms độ trễ cho người dùng)
    if fact:
        _maybe_consolidate_memory_async(
            mem=mem,
            memory_key=company_tax,
            company_name=company_key_name,
            tax_code=company_tax,
            facts=long_term_facts,
            router=llm,
        )

    primary_usage_delta = llm.usage_delta(usage_before)
    total_usage_delta = {
        "prompt_tokens": primary_usage_delta["prompt_tokens"] + fallback_usage_delta["prompt_tokens"],
        "completion_tokens": primary_usage_delta["completion_tokens"] + fallback_usage_delta["completion_tokens"],
        "total_tokens": primary_usage_delta["total_tokens"] + fallback_usage_delta["total_tokens"],
    }
    # Tự bắt khoảng trống tri thức RAG từ câu hỏi chuyên môn trong Chat (ẩn PII, chỉ xếp vào hàng đợi — không crawl ngay)
    try:
        from src.core.settings import get_settings as _get_dr_cfg

        _dr_cfg = _get_dr_cfg()
        if _dr_cfg.enable_auto_deep_research:
            from src.knowledge.autonomous_research_loop import record_chat_rag_gap_if_needed

            record_chat_rag_gap_if_needed(
                user_message=clean_msg,
                rag_hits=rag_dicts,
                routed_buckets=routed_buckets,
                min_score_threshold=float(_dr_cfg.deep_research_chat_gap_score),
                db=mem.db,
            )
    except Exception as exc:
        logger.debug("Bỏ qua ghi nhận chat_rag_gap: %s", exc)

    # Ghi Structured JSONL Telemetry siêu nhẹ (outputs/traces/YYYY-MM-DD.jsonl — không ghi raw secrets/tin nhắn đầy đủ)
    record_trace_event(
        "chat_turn",
        payload={
            "channel": "telegram" if is_telegram else "web",
            "session_id": session_id,
            "provider": active_provider,
            "model": active_model,
            "memory_mode": memory_mode,
            "latency_ms": round((time.perf_counter() - t_start) * 1000.0, 1),
            **total_usage_delta,
            "query_len": len(clean_msg),
            "reply_len": len(reply_text),
            "routed_buckets": routed_buckets,
            "rag_hits_count": len(rag_dicts),
            "top_rag_score": round(float(rag_dicts[0]["score"]), 4) if rag_dicts else 0.0,
            "cold_hits_count": len(cold_session_hits),
            "tool_calls_used": [t["tool"] for t in tool_trace],
            "memory_fact_saved": bool(fact),
            "fallback_triggered": fallback_triggered,
        },
    )

    return {
        "session_id": session_id,
        "memory_mode": memory_mode,
        "response_depth": depth_key,
        "user_message": user_rec,
        "assistant_message": assistant_rec,
        "routed_buckets": routed_buckets,
        "citations": [f"[{h['bucket']}] {h['source_file']}" for h in rag_dicts[:4]],
        "tool_calls_used": [t["tool"] for t in tool_trace],
        "artifacts": artifacts_acc,
        "hitl_1_proposal": hitl1_acc or None,
        "memory_fact_saved": fact,
        "staged_candidates": staged_candidates,
        "staging_summary": {
            "total_pending": pending_count,
            "expiring_soon_count": expiring_soon_count,
        },
        "dispatch_plan": dispatch_plan.model_dump(),
    }
