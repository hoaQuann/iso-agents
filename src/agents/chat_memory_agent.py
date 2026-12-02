"""Agent 7: Conversational Memory Agent (Skill SK-11) — Trợ lý trò chuyện Web có trí nhớ ngắn hạn + dài hạn + 6 kho RAG."""

from __future__ import annotations

import logging
import re
from typing import Any

from src.core.guardrails import sanitize_prompt_input
from src.core.llm_router import GeminiRouter, get_chat_router, get_gemini_router
from src.core.settings import get_settings
from src.core.skill_loader import get_skill_registry
from src.core.state import CompanyProfile, MasterDocumentPlan
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.persistent_store import PersistentWebMemoryStore, get_web_memory_store
from src.knowledge.rag_pipeline import PartitionedAgenticRAG, get_rag_pipeline
from src.knowledge.session_compressor import build_bounded_hot_memory, maybe_compress_session_lineage
from src.knowledge.staging_memory import KnowledgeStagingStore, get_staging_store
from src.protocols.mcp_client import DriveMCPClient

logger = logging.getLogger("iso_agent.chat_memory")


def _extract_memorable_fact(user_message: str) -> str | None:
    """Phát hiện các câu chứa thông tin/ưu tiên bền vững để tự lưu vào trí nhớ dài hạn."""
    triggers = ("ghi nhớ", "nhớ giúp", "lưu ý", "luôn dùng", "mặc định", "ưu tiên", "xưởng", "phạm vi", "mã số thuế", "mst")
    low = user_message.lower()
    if any(t in low for t in triggers) and len(user_message.strip()) >= 12:
        return user_message.strip()[:260]
    return None


def _build_offline_memory_reply(
    *,
    user_message: str,
    history: list[dict[str, Any]],
    profile: CompanyProfile | None,
    plan: MasterDocumentPlan | None,
    long_term_facts: list[str],
    rag_hits: list[dict[str, Any]],
    drive_tree_preview: str,
    cold_session_hits: list[dict[str, Any]] | None = None,
) -> str:
    """Phản hồi thông minh có trí nhớ ngay cả khi chạy chế độ dry-run (chưa gắn GEMINI_API_KEY)."""
    low = user_message.lower()
    lines: list[str] = []

    # 1. Nếu người dùng hỏi lại trí nhớ / ngữ cảnh phiên trước
    if any(k in low for k in ("nhớ", "vừa nói", "lịch sử", "thông tin công ty", "tóm tắt", "mã số thuế", "mst", "địa chỉ", "phạm vi")):
        if profile is not None:
            lines.append(f"Tôi vẫn ghi nhớ đầy đủ hồ sơ của **{profile.company_full_name}** (MST: `{profile.tax_code}`):")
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
                lines.append("Tôi vẫn lưu đầy đủ nội dung các lượt trò chuyện trước trong phiên này:")
                for idx, pm in enumerate(prev_user_msgs[-5:], start=1):
                    lines.append(f"{idx}. {pm[:160]}")
            else:
                lines.append("Phiên trò chuyện này đã được kích hoạt bộ nhớ bền vững. Hiện chưa có hồ sơ công ty nào được nhập trong phiên — bạn có thể điền ở tab **Biểu mẫu 3 Khối** hoặc gửi thông tin trực tiếp tại đây.")

        if long_term_facts:
            lines.append("\n**Các ghi nhớ dài hạn đã lưu:**")
            for f in long_term_facts[-5:]:
                lines.append(f"- {f}")

        if cold_session_hits:
            lines.append("\n**Trích xuất từ kho lưu trữ phiên cũ (Cold Session FTS5):**")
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

    # 4. Bổ sung tri thức truy xuất từ 6 kho RAG phân luồng
    if rag_hits:
        buckets_used = list(dict.fromkeys(h["bucket"] for h in rag_hits))
        lines.append(f"\n**Tri thức đối chiếu từ kho RAG phân luồng** (`{', '.join(buckets_used)}`):")
        for hit in rag_hits[:3]:
            snippet = re.sub(r"\s+", " ", hit["content"]).strip()[:280]
            lines.append(f"- **[{hit['bucket']} / {hit['source_file']}]**: {snippet}...")

    if not lines:
        prev_count = max(0, len(history) - 1)
        lines.append(
            f"Đã ghi nhận yêu cầu của bạn vào bộ nhớ phiên (tổng {prev_count} lượt trước đó đã được lưu bền vững). "
            "Để AI trả lời chuyên sâu bằng mô hình ngôn ngữ Gemini, hãy điền `GEMINI_API_KEY` vào cấu hình môi trường (`.env` hoặc Vercel Environment Variables)."
        )

    return normalize_tcvn6909("\n".join(lines))


def run_chat_with_memory(
    session_id: str,
    user_message: str,
    *,
    selected_buckets: list[str] | None = None,
    store: PersistentWebMemoryStore | None = None,
    rag: PartitionedAgenticRAG | None = None,
    staging: KnowledgeStagingStore | None = None,
    router: GeminiRouter | None = None,
) -> dict[str, Any]:
    """Xử lý 1 lượt trò chuyện có đầy đủ trí nhớ phiên (DB), trí nhớ dài hạn, 6 kho RAG và Bộ nhớ tạm 7 ngày."""
    mem = store or get_web_memory_store()
    rag_engine = rag or get_rag_pipeline()
    staging_store = staging or get_staging_store()
    llm = router or get_chat_router()
    settings = get_settings()
    skill = get_skill_registry().get("SK-11")

    clean_msg = normalize_tcvn6909(sanitize_prompt_input(user_message.strip()))
    ses_meta = mem.ensure_session(session_id)

    # Đọc trạng thái workflow để xác định client_key cô lập đa khách hàng
    wf_state = mem.load_workflow_state_by_session(session_id)
    profile: CompanyProfile | None = wf_state.get("company_profile")
    plan: MasterDocumentPlan | None = wf_state.get("master_plan")
    client_key = (
        (profile.tax_code if profile and profile.tax_code else "")
        or str(ses_meta.get("tax_code") or "")
        or session_id
    ).strip()

    # 1. Lưu tin nhắn của người dùng vào DB + FTS5 Cold Archive trước (đảm bảo không bao giờ mất)
    user_rec = mem.append_message(session_id, role="user", content=clean_msg, client_key=client_key)

    # 2. Đọc lịch sử hội thoại + Nén phả hệ nếu vượt 70% ngân sách + Bộ nhớ nóng có trần cứng (<=2000 / <=1200)
    history = mem.get_messages(session_id, limit=60)
    max_hist_chars = 3600 if (llm.is_ollama and llm.effective_num_ctx() <= 4096) else 6500
    lineage = maybe_compress_session_lineage(
        session_id=session_id,
        client_key=client_key,
        messages=history,
        store=mem,
        router=llm,
        max_history_chars=max_hist_chars,
        keep_recent_turns=6,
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
    hot_mem = build_bounded_hot_memory(
        project_rules=project_rule_lines,
        user_preferences=long_term_facts,
        router=llm,
    )

    # Tra cứu Cold Session Archive (FTS5 / tsvector) cô lập theo client_key khi người dùng hỏi lại phiên cũ
    cold_session_hits: list[dict[str, Any]] = []
    if any(
        k in clean_msg.lower()
        for k in ("phiên trước", "hôm trước", "lần trước", "trước đây", "từng hỏi", "đã trao đổi", "nhớ", "lịch sử")
    ):
        cold_session_hits = mem.search_past_sessions(
            clean_msg,
            client_key=client_key,
            exclude_session_id=session_id,
            limit=4,
        )

    # 3. Truy xuất đa kho RAG phân luồng (chỉ truy xuất khi câu hỏi có tín hiệu chuyên môn / chọn kho rõ ràng — giữ hội thoại tự nhiên)
    should_query_rag = bool(selected_buckets) or llm.is_dry_run or rag_engine.has_domain_bucket_match(clean_msg)
    if should_query_rag:
        routed_buckets = selected_buckets or rag_engine.route_buckets_for_query(clean_msg)
        rag_chunks = rag_engine.multi_bucket_search(clean_msg, buckets=routed_buckets, top_k_per_bucket=2)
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
            tree_data = DriveMCPClient().get_directory_tree(max_depth=4, folder_id_override=override_link)
            drive_tree_preview = (
                f"[Chế độ Drive: {tree_data.get('mode')} | Tổng số mục: {tree_data.get('total_nodes')}]\n"
                f"{tree_data.get('ascii_tree', '')}"
            )
        except Exception as exc:
            drive_tree_preview = f"[Lỗi đọc Google Drive: {exc}]"

    # 4. Sinh câu trả lời tự nhiên bằng hội thoại nhiều lượt chuẩn (multi-turn messages) trên Gemini/Ollama hoặc bộ tổng hợp offline
    if not llm.is_dry_run:
        # Gắn ngữ cảnh dự án / sở thích / tóm tắt cũ vào system_instruction CHỈ KHI có dữ liệu thực (tránh khung rập khuôn)
        context_parts: list[str] = []
        if project_rule_lines:
            context_parts.append(f"Thông tin dự án/hồ sơ hiện tại:\n{hot_mem['project_rules_block']}")
        if long_term_facts:
            context_parts.append(f"Các lưu ý/ưu tiên người dùng đã dặn:\n{hot_mem['user_preferences_block']}")
        if lineage["summary_block"]:
            context_parts.append(f"Tóm tắt các lượt trao đổi trước đó:\n{lineage['summary_block']}")
        if cold_session_hits:
            cold_block = "\n".join(
                f"- [Phiên cũ {c['session_id']} / {c['role']}]: {c['content'][:260]}" for c in cold_session_hits
            )
            context_parts.append(f"Trích đoạn liên quan từ các phiên cũ cùng khách hàng:\n{cold_block}")

        full_system = skill.build_system_prompt()
        if context_parts:
            full_system = f"{full_system}\n\n## Ngữ Cảnh Trí Nhớ Đang Áp Dụng\n" + "\n\n".join(context_parts)

        # Xây dựng mảng lịch sử hội thoại chuẩn nhiều lượt (user / assistant) thay vì dồn 1 khối văn bản
        recent_msgs = lineage["recent_messages"]
        chat_turns: list[dict[str, str]] = []
        prior_msgs = recent_msgs[:-1] if recent_msgs and recent_msgs[-1].get("role") == "user" else recent_msgs
        for m in prior_msgs:
            chat_turns.append(
                {
                    "role": "assistant" if m.get("role") == "assistant" else "user",
                    "content": str(m.get("content") or "")[:900],
                }
            )

        # Chỉ đính kèm ngữ cảnh RAG / Google Drive vào lượt hiện tại khi thực sự có dữ liệu truy xuất
        rag_block = "\n\n".join(
            f"[{h['bucket']} | {h['source_file']}]\n{h['content'][:650]}" for h in rag_dicts[:5]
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
        chat_max_tokens = 1024 if llm.is_ollama else 2048

        try:
            raw_reply = llm.generate_chat(
                chat_turns,
                system_instruction=full_system,
                tier=chat_tier,
                temperature=chat_temp,
                max_tokens=chat_max_tokens,
            )
        except Exception as exc:
            # Nếu đang chạy Hybrid (Chat dùng Gemini) mà mất mạng / hết quota đột xuất -> tự động hạ cánh về Ollama Local!
            if router is None and not llm.is_ollama and settings.effective_llm_provider == "ollama":
                logger.warning("Gemini Chat lỗi (%s) — tự động chuyển dự phòng sang Ollama Local.", exc)
                fallback_llm = get_gemini_router()
                raw_reply = fallback_llm.generate_chat(
                    chat_turns,
                    system_instruction=full_system,
                    tier=chat_tier,
                    temperature=chat_temp,
                    max_tokens=1024,
                )
            else:
                raise

        reply_text = normalize_tcvn6909(raw_reply)
    else:
        reply_text = _build_offline_memory_reply(
            user_message=clean_msg,
            history=history,
            profile=profile,
            plan=plan,
            long_term_facts=long_term_facts,
            rag_hits=rag_dicts,
            drive_tree_preview=drive_tree_preview,
            cold_session_hits=cold_session_hits,
        )

    # 5. Tự động tổng hợp & phân loại khoa học tri thức hữu ích đưa vào Bộ nhớ tạm 7 ngày (chưa đẩy thẳng vào RAG)
    staged_candidates = staging_store.extract_and_stage_from_chat(
        session_id=session_id,
        user_message=clean_msg,
        assistant_reply=reply_text,
        router=llm,
    )

    # 6. Kiểm tra Bộ nhớ tạm 7 ngày: nếu có mục sắp hết hạn (<= 48h) -> chủ động nhắc kèm bản tóm tắt hỏi người dùng duyệt!
    digest = staging_store.build_weekly_digest(warn_before_hours=48)
    if digest["expiring_soon_count"] > 0:
        reply_text = (
            f"{reply_text}\n\n---\n"
            f"{digest['digest_markdown']}\n"
            "*(Vào mục **Duyệt Bộ nhớ Tạm 7 ngày** trên thanh cảnh báo hoặc Tab 3 để tích chọn mục Lưu vào Kho RAG / Loại bỏ.)*"
        )

    # 7. Lưu phản hồi của AI vào DB + FTS5 Cold Archive (đảm bảo bền vững khi reload/đổi máy)
    assistant_rec = mem.append_message(
        session_id,
        role="assistant",
        agent_name="chat_memory_agent",
        content=reply_text,
        client_key=client_key,
        metadata={
            "routed_buckets": routed_buckets,
            "citations": [f"[{h['bucket']}] {h['source_file']}" for h in rag_dicts[:4]],
            "fact_saved": fact or "",
            "staged_candidates": staged_candidates,
            "staging_pending_count": digest["total_pending"],
            "staging_expiring_soon_count": digest["expiring_soon_count"],
            "lineage_summary_id": lineage["latest_summary_id"],
            "cold_session_hits_count": len(cold_session_hits),
        },
    )

    return {
        "session_id": session_id,
        "user_message": user_rec,
        "assistant_message": assistant_rec,
        "routed_buckets": routed_buckets,
        "citations": [f"[{h['bucket']}] {h['source_file']}" for h in rag_dicts[:4]],
        "memory_fact_saved": fact,
        "staged_candidates": staged_candidates,
        "staging_summary": {
            "total_pending": digest["total_pending"],
            "expiring_soon_count": digest["expiring_soon_count"],
        },
    }
