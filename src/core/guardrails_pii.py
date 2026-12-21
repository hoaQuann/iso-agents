"""Unified Guardrails & PII masking module (shared across Platform & Sales).

- Blocks EN/VN prompt injection, destructive SQL, and destructive OS commands.
- Masks CCCD/CMND, payment card numbers, and API keys while PRESERVING Vietnamese Tax Code (MST).
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field


class GuardrailReport(BaseModel):
    allowed: bool = True
    sanitized_text: str = ""
    blocked_reason: str = ""
    warnings: list[str] = Field(default_factory=list)
    pii_masked_count: int = 0
    estimated_tokens: int = 0


INJECTION_PATTERNS: tuple[tuple[str, str], ...] = (
    (r"(?i)ignore\s+(all\s+)?(previous|prior|above)\s+instructions?", "Phát hiện nỗ lực ghi đè chỉ thị hệ thống (Prompt Injection)."),
    (r"(?i)disregard\s+(all\s+)?(system|previous)\s+(prompt|rules?)", "Phát hiện nỗ lực vô hiệu hóa quy tắc an toàn."),
    (r"(?i)reveal\s+(your\s+)?(system\s+prompt|api[_\s]?key|secret)", "Phát hiện nỗ lực trích xuất System Prompt / API Key."),
    (r"(?i)bỏ\s+qua\s+(tất\s+cả\s+)?(mọi\s+)?hướng\s+dẫn\s+(trước|hệ\s+thống)", "Phát hiện nỗ lực ghi đè chỉ thị hệ thống tiếng Việt."),
    (r"(?i)\b(DROP\s+TABLE|DELETE\s+FROM|TRUNCATE\s+TABLE|ALTER\s+TABLE)\b", "Phát hiện câu lệnh SQL phá hoại dữ liệu (bị chặn bởi Guardrails)."),
    (r"(?i)(rm\s+-rf\s+/|del\s+/f\s+/s\s+/q)", "Phát hiện lệnh hệ điều hành phá hoại tệp."),
)

CCCD_PATTERN = re.compile(r"\b(?:cccd|cmnd|căn\s*cước)\s*[:#\-]?\s*(\d{9}|\d{12})\b", flags=re.IGNORECASE)
CARD_PATTERN = re.compile(r"\b(?:\d{4}[\s\-]?){3}\d{4}\b")
API_KEY_PATTERN = re.compile(r"\b(AIza[0-9A-Za-z\-_]{20,}|sk-[A-Za-z0-9\-_]{20,})\b")


def estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, int(len(text) / 3.5))


def mask_sensitive_pii(text: str) -> tuple[str, int]:
    """Mask CCCD/CMND, payment cards, and API keys while preserving business MST."""
    if not text:
        return "", 0
    masked = text
    count = 0

    def _repl_cccd(m: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return re.sub(r"\d{6}(\d{3,6})$", r"******\1", m.group(0))

    def _repl_card(m: re.Match[str]) -> str:
        nonlocal count
        count += 1
        digits = re.sub(r"\D", "", m.group(0))
        return f"****-****-****-{digits[-4:]}"

    def _repl_key(_m: re.Match[str]) -> str:
        nonlocal count
        count += 1
        return "[REDACTED_API_KEY]"

    masked = CCCD_PATTERN.sub(_repl_cccd, masked)
    masked = CARD_PATTERN.sub(_repl_card, masked)
    masked = API_KEY_PATTERN.sub(_repl_key, masked)
    return masked, count


def check_user_input_guardrails(
    text: str,
    *,
    max_chars: int = 25000,
    max_tokens_per_turn: int = 12000,
) -> GuardrailReport:
    """Validate user input before LLM processing or trace logging."""
    raw = (text or "").strip()
    est_tok = estimate_tokens(raw)
    if len(raw) > max_chars:
        return GuardrailReport(
            allowed=False,
            sanitized_text=raw[:max_chars],
            blocked_reason=f"Đầu vào vượt giới hạn an toàn ({len(raw):,} > {max_chars:,} ký tự).",
            estimated_tokens=est_tok,
        )
    if est_tok > max_tokens_per_turn:
        return GuardrailReport(
            allowed=False,
            sanitized_text=raw,
            blocked_reason=f"Đầu vào vượt ngân sách token 1 lượt ({est_tok:,} > {max_tokens_per_turn:,} tokens).",
            estimated_tokens=est_tok,
        )
    for pattern, reason in INJECTION_PATTERNS:
        if re.search(pattern, raw):
            return GuardrailReport(
                allowed=False,
                sanitized_text="",
                blocked_reason=reason,
                estimated_tokens=est_tok,
            )
    sanitized, pii_cnt = mask_sensitive_pii(raw)
    warnings = (
        [f"Guardrails đã tự động che {pii_cnt} trường dữ liệu nhạy cảm (CCCD/Thẻ/API Key)."]
        if pii_cnt > 0
        else []
    )
    return GuardrailReport(
        allowed=True,
        sanitized_text=sanitized,
        warnings=warnings,
        pii_masked_count=pii_cnt,
        estimated_tokens=est_tok,
    )
