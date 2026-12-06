"""Bộ nhớ Nóng có Trần Cứng (Bounded Hot Memory) & Nén Phả Hệ Hội Thoại (Session Lineage Compression — Blueprint v3.0 Hybrid)."""

from __future__ import annotations

import logging
import re
from typing import Any

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.persistent_store import PersistentWebMemoryStore

logger = logging.getLogger("iso_agent.session_compressor")

MAX_PROJECT_RULES_CHARS = 2000
MAX_USER_PREFERENCES_CHARS = 1200
CONSOLIDATE_TRIGGER_RATIO = 0.90


def _dedupe_clean_lines(items: list[str]) -> list[str]:
    seen: set[str] = set()
    cleaned: list[str] = []
    for raw in items:
        s = re.sub(r"\s+", " ", normalize_tcvn6909(str(raw))).strip()
        if not s:
            continue
        key = s.lower()
        if key not in seen:
            seen.add(key)
            cleaned.append(s)
    return cleaned


def consolidate_hot_memory(
    items: list[str],
    *,
    max_chars: int,
    block_label: str = "project_rules",
    router: GeminiRouter | None = None,
) -> tuple[str, bool]:
    """Đảm bảo khối bộ nhớ nóng tiêm vào System Prompt LUÔN nằm trong trần cứng `max_chars`.
    Khi vượt quá 90% trần -> tự động hợp nhất các mục trùng lặp và nén gọn (bằng LLM nếu online, hoặc bộ nén ưu tiên tất định).
    Trả về `(bounded_text, was_consolidated)`.
    """
    lines = _dedupe_clean_lines(items)
    if not lines:
        return "", False

    rendered = "\n".join(f"- {ln}" for ln in lines)
    threshold = int(max_chars * CONSOLIDATE_TRIGGER_RATIO)
    if len(rendered) <= threshold:
        return rendered, False

    # Vượt 90% trần -> kích hoạt hợp nhất
    llm = router or get_gemini_router()
    if not llm.is_dry_run:
        try:
            prompt = (
                f"Hãy hợp nhất và cô đọng danh sách `{block_label}` sau thành các gạch đầu dòng súc tích nhất "
                f"(tối đa {max_chars - 80} ký tự, chuẩn tiếng Việt TCVN 6909:2001). "
                "Loại bỏ ý trùng lặp/tạm thời, giữ lại 100% quy tắc cốt lõi, tên doanh nghiệp, mã số thuế, tiêu chuẩn ISO và ràng buộc cứng:\n\n"
                f"{rendered}"
            )
            compact = normalize_tcvn6909(llm.generate_text(prompt, tier="gemini_flash", temperature=0.1))
            if compact and len(compact) <= max_chars:
                return compact, True
            if compact:
                return compact[: max_chars - 3].rstrip() + "...", True
        except Exception as exc:
            logger.debug("Nén bộ nhớ nóng bằng LLM thất bại, rơi về cắt gọn tất định: %s", exc)

    # Fallback tất định: giữ các mục mới nhất & quan trọng nhất, nén sạch đúng trong trần cứng max_chars
    kept: list[str] = []
    total_len = 0
    for ln in reversed(lines):
        bullet = f"- {ln}"
        # Cắt riêng 1 mục nếu 1 dòng đơn đã quá dài
        if len(bullet) > max_chars // 2:
            bullet = bullet[: (max_chars // 2) - 3].rstrip() + "..."
        add_len = len(bullet) + (1 if kept else 0)
        if total_len + add_len <= max_chars:
            kept.append(bullet)
            total_len += add_len
        else:
            break
    kept.reverse()
    out = "\n".join(kept)
    if len(out) > max_chars:
        out = out[: max_chars - 3].rstrip() + "..."
    return out, True


def build_bounded_hot_memory(
    *,
    project_rules: list[str],
    user_preferences: list[str],
    router: GeminiRouter | None = None,
) -> dict[str, Any]:
    """Tạo 2 khối Bộ nhớ nóng chuẩn v3.0: `project_rules_block` (<= 2.000) và `user_preferences_block` (<= 1.200)."""
    proj_text, proj_compacted = consolidate_hot_memory(
        project_rules,
        max_chars=MAX_PROJECT_RULES_CHARS,
        block_label="project_rules_block",
        router=router,
    )
    pref_text, pref_compacted = consolidate_hot_memory(
        user_preferences,
        max_chars=MAX_USER_PREFERENCES_CHARS,
        block_label="user_preferences_block",
        router=router,
    )
    return {
        "project_rules_block": proj_text or "(Chưa có quy tắc dự án)",
        "user_preferences_block": pref_text or "(Chưa có ghi nhớ ưu tiên người dùng)",
        "project_rules_consolidated": proj_compacted,
        "user_preferences_consolidated": pref_compacted,
        "project_rules_chars": len(proj_text),
        "user_preferences_chars": len(pref_text),
    }


def maybe_compress_session_lineage(
    *,
    session_id: str,
    client_key: str,
    messages: list[dict[str, Any]],
    store: PersistentWebMemoryStore,
    router: GeminiRouter | None = None,
    max_history_chars: int = 4500,
    keep_recent_turns: int = 6,
) -> dict[str, Any]:
    """Nén lịch sử phiên theo phả hệ (`parent_summary_id`) khi độ dài tin nhắn vượt 70% ngân sách lịch sử.
    Luôn giữ nguyên `keep_recent_turns` (4–6) lượt gần nhất nguyên văn để không mất mạch trò chuyện.
    """
    existing_summaries = store.list_session_summaries(session_id)
    latest_sum = existing_summaries[-1] if existing_summaries else None
    covered_until = int(latest_sum["turn_end"]) if latest_sum else 0

    uncovered_msgs = messages[covered_until:]
    uncovered_chars = sum(len(str(m.get("content", ""))) for m in uncovered_msgs)
    trigger_chars = int(max_history_chars * 0.70)

    compressed_now = False
    if uncovered_chars > trigger_chars and len(uncovered_msgs) > keep_recent_turns + 1:
        cutoff = len(messages) - keep_recent_turns
        chunk_to_compress = messages[covered_until:cutoff]
        if chunk_to_compress:
            parent_id = str(latest_sum["summary_id"]) if latest_sum else ""
            parent_text = str(latest_sum["summary_text"]) if latest_sum else ""
            transcript = "\n".join(
                f"- [{m['role'].upper()}]: {str(m.get('content', ''))[:320]}"
                for m in chunk_to_compress
            )

            llm = router or get_gemini_router()
            summary_text = ""
            if not llm.is_dry_run:
                try:
                    prompt = (
                        "Hãy nén đoạn hội thoại sau thành bản tóm tắt phả hệ súc tích (<= 900 ký tự, chuẩn tiếng Việt TCVN 6909:2001), "
                        "giữ lại các quyết định, tên công ty, mã số thuế, tiêu chuẩn ISO/QCVN và yêu cầu chưa hoàn thành:\n"
                        + (f"\n[Tóm tắt cha trước đó ({parent_id})]:\n{parent_text}\n" if parent_text else "")
                        + f"\n[Các lượt mới cần nén (lượt {covered_until + 1}..{cutoff})]:\n{transcript}"
                    )
                    summary_text = normalize_tcvn6909(
                        llm.generate_text(prompt, tier="gemini_flash", temperature=0.1)
                    )[:1000]
                except Exception:
                    summary_text = ""

            if not summary_text:
                # Bộ nén tất định offline: giữ các câu chính của người dùng + mốc quyết định AI
                bullets = []
                if parent_text:
                    bullets.append(f"[Kế thừa {parent_id}] {parent_text[:300]}")
                for m in chunk_to_compress[-8:]:
                    snippet = re.sub(r"\s+", " ", str(m.get("content", ""))).strip()[:140]
                    bullets.append(f"- {m['role'].upper()}: {snippet}")
                summary_text = normalize_tcvn6909("\n".join(bullets))[:1000]

            latest_sum = store.save_session_summary(
                session_id=session_id,
                client_key=client_key,
                parent_summary_id=parent_id,
                turn_start=covered_until + 1,
                turn_end=cutoff,
                summary_text=summary_text,
                token_count=max(1, len(summary_text) // 4),
            )
            covered_until = cutoff
            compressed_now = True

    recent_messages = messages[max(covered_until, len(messages) - keep_recent_turns) :]
    summary_block = (
        f"[Tóm tắt phả hệ {latest_sum['summary_id']} (lượt 1–{latest_sum['turn_end']}, cha={latest_sum['parent_summary_id'] or 'ROOT'})]:\n"
        f"{latest_sum['summary_text']}"
        if latest_sum
        else ""
    )
    return {
        "summary_block": summary_block,
        "recent_messages": recent_messages,
        "compressed_now": compressed_now,
        "latest_summary_id": latest_sum["summary_id"] if latest_sum else "",
        "parent_summary_id": latest_sum["parent_summary_id"] if latest_sum else "",
    }
