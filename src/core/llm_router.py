"""Lớp 3: Bộ định tuyến AI Model Router hỗ trợ cả Gemini API (Cloud) và Ollama Local LLM (RAM/GPU 0 đồng API)."""

from __future__ import annotations

import base64
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date
import hashlib
import io
import json
import logging
import math
import os
import re
import threading
import time
from pathlib import Path
from typing import Any, Iterator, TypeVar

import httpx
from pydantic import BaseModel

from src.core.settings import get_settings, load_yaml_config

logger = logging.getLogger("iso_agent.llm_router")
T = TypeVar("T", bound=BaseModel)


def normalize_gemini_model_id(name: str) -> str:
    """Chuẩn hóa ID model Gemini API: bỏ tiền tố `models/` và tự đổi alias `gemini-4.0-*` -> `gemini-4-*`."""
    cleaned = (name or "").strip()
    if cleaned.lower().startswith("models/"):
        cleaned = cleaned[len("models/") :].strip()
    # Google AI Studio dùng `gemini-4-hydrogen` / `gemini-4-neon` (KHÔNG có `.0`)
    cleaned = re.sub(r"^gemini-4\.0-([a-z0-9_-]+)$", r"gemini-4-\1", cleaned, flags=re.IGNORECASE)
    return cleaned


def _is_retryable_gemini_model_error(exc: Exception) -> bool:
    """Nhận diện lỗi tạm thời/model quota (`404/429/500/503`) để tự động chuyển sang model kế tiếp trong chuỗi fallback."""
    msg = str(exc or "").lower()
    if any(auth in msg for auth in ("401", "403", "api_key_invalid", "permission_denied", "invalid api key")):
        return False
    retry_signals = (
        "404", "not_found", "is not found",
        "429", "resource_exhausted", "quota", "rate limit",
        "503", "unavailable", "high demand", "overloaded",
        "500", "internal", "deadline_exceeded",
    )
    return any(sig in msg for sig in retry_signals)


_CIRCUIT_BREAKER_THRESHOLD = 2
_CIRCUIT_BREAKER_COOLDOWN_SECONDS = 180.0
_CIRCUIT_BREAKER_LOCK = threading.Lock()
_MODEL_FAILURE_STREAKS: dict[str, int] = {}
_MODEL_COOLDOWN_UNTIL: dict[str, float] = {}

_OLLAMA_PROBE_TTL_SECONDS = 30.0
_OLLAMA_PROBE_LOCK = threading.Lock()
_OLLAMA_PROBE_CACHE: dict[str, tuple[float, bool]] = {}

_AUTH_ERROR_SIGNALS: tuple[str, ...] = (
    "401", "403", "api_key_invalid", "permission_denied", "invalid api key",
)
_QUOTA_OVERLOAD_SIGNALS: tuple[str, ...] = (
    "resource_exhausted", "quota", "rate limit", "rate_limit",
    "too many requests", "unavailable", "high demand", "overloaded",
)
_MODEL_NOT_FOUND_SIGNALS: tuple[str, ...] = (
    "not_found", "model not found", "is not found",
)


def _is_quota_or_overload_error(exc: Exception) -> bool:
    """Nhận diện lỗi quota/quá tải tạm thời (`429`/`503`, loại trừ `401/403`)."""
    msg = str(exc or "").lower()
    if any(auth in msg for auth in _AUTH_ERROR_SIGNALS):
        return False
    return bool(re.search(r"(?<!\d)(?:429|503)(?!\d)", msg)) or any(sig in msg for sig in _QUOTA_OVERLOAD_SIGNALS)


def _is_model_not_found_error(exc: Exception) -> bool:
    """Nhận diện lỗi model không tồn tại (`404`/`not_found`, loại trừ `401/403`)."""
    msg = str(exc or "").lower()
    if any(auth in msg for auth in _AUTH_ERROR_SIGNALS):
        return False
    return bool(re.search(r"(?<!\d)404(?!\d)", msg)) or any(sig in msg for sig in _MODEL_NOT_FOUND_SIGNALS)


def _is_circuit_breaker_error(exc: Exception) -> bool:
    """Nhận diện lỗi quá tải/quota/model không tồn tại (`404`/`429`/`503`, loại trừ `401/403`) kích hoạt cooldown circuit breaker."""
    msg = str(exc or "").lower()
    if any(auth in msg for auth in _AUTH_ERROR_SIGNALS):
        return False
    return (
        bool(re.search(r"(?<!\d)(?:404|429|503)(?!\d)", msg))
        or any(sig in msg for sig in _QUOTA_OVERLOAD_SIGNALS)
        or any(sig in msg for sig in _MODEL_NOT_FOUND_SIGNALS)
    )


def _select_gemini_models_with_breaker(chain: list[str], *, now: float | None = None) -> list[str]:
    """Lọc bỏ model đang cooldown `429/503`; nếu TẤT CẢ đều đang cooldown, thử duy nhất 1 model hết hạn sớm nhất để tránh deadlock."""
    if not chain:
        return []
    cur = time.monotonic() if now is None else float(now)
    active: list[str] = []
    cooling: list[tuple[float, int, str]] = []
    with _CIRCUIT_BREAKER_LOCK:
        for idx, mname in enumerate(chain):
            until = _MODEL_COOLDOWN_UNTIL.get(mname, 0.0)
            if until > cur:
                cooling.append((until, idx, mname))
            else:
                if mname in _MODEL_COOLDOWN_UNTIL:
                    _MODEL_COOLDOWN_UNTIL.pop(mname, None)
                    _MODEL_FAILURE_STREAKS.pop(mname, None)
                active.append(mname)
    if active:
        return active
    cooling.sort(key=lambda item: (item[0], item[1]))
    return [cooling[0][2]]


def _record_gemini_model_success(model_name: str) -> None:
    if not model_name:
        return
    with _CIRCUIT_BREAKER_LOCK:
        _MODEL_FAILURE_STREAKS.pop(model_name, None)
        _MODEL_COOLDOWN_UNTIL.pop(model_name, None)


def _record_gemini_model_failure(
    model_name: str,
    exc: Exception,
    *,
    now: float | None = None,
    threshold: int = _CIRCUIT_BREAKER_THRESHOLD,
    cooldown_seconds: float = _CIRCUIT_BREAKER_COOLDOWN_SECONDS,
) -> bool:
    """Tăng chuỗi lỗi liên tiếp cho `429/503`; trả về True nếu vừa mở circuit breaker."""
    if not model_name or not _is_circuit_breaker_error(exc):
        return False
    cur = time.monotonic() if now is None else float(now)
    with _CIRCUIT_BREAKER_LOCK:
        streak = _MODEL_FAILURE_STREAKS.get(model_name, 0) + 1
        _MODEL_FAILURE_STREAKS[model_name] = streak
        if streak >= max(1, int(threshold)):
            _MODEL_COOLDOWN_UNTIL[model_name] = cur + max(1.0, float(cooldown_seconds))
            opened = True
        else:
            opened = False
    if opened:
        logger.warning(
            "Circuit breaker MỞ cho Gemini model '%s' (%d lỗi 429/503 liên tiếp) — tạm nghỉ %.0fs.",
            model_name,
            streak,
            cooldown_seconds,
        )
    return opened


def reset_model_circuit_breaker() -> None:
    """Xóa toàn bộ trạng thái cooldown/streak của Gemini Circuit Breaker."""
    with _CIRCUIT_BREAKER_LOCK:
        _MODEL_FAILURE_STREAKS.clear()
        _MODEL_COOLDOWN_UNTIL.clear()


def get_model_circuit_breaker_status(*, now: float | None = None) -> dict[str, dict[str, Any]]:
    """Trả về ảnh chụp trạng thái Circuit Breaker hiện hành của các model Gemini."""
    cur = time.monotonic() if now is None else float(now)
    snapshot: dict[str, dict[str, Any]] = {}
    with _CIRCUIT_BREAKER_LOCK:
        expired = [m for m, until in _MODEL_COOLDOWN_UNTIL.items() if until <= cur]
        for m in expired:
            _MODEL_COOLDOWN_UNTIL.pop(m, None)
            _MODEL_FAILURE_STREAKS.pop(m, None)
        keys = set(_MODEL_FAILURE_STREAKS.keys()) | set(_MODEL_COOLDOWN_UNTIL.keys())
        for m in sorted(keys):
            until = _MODEL_COOLDOWN_UNTIL.get(m, 0.0)
            rem = max(0.0, until - cur)
            snapshot[m] = {
                "consecutive_failures": int(_MODEL_FAILURE_STREAKS.get(m, 0)),
                "open": rem > 0.0,
                "cooldown_remaining_seconds": round(rem, 1),
            }
    return snapshot

# Ngân sách token cô lập theo từng phiên chạy workflow (per-run), không bị cộng dồn vĩnh viễn trên singleton!
_RUN_BUDGET_CTX: ContextVar[dict[str, int] | None] = ContextVar("iso_agent_run_budget", default=None)


@contextmanager
def token_budget_scope(max_tokens: int | None = None) -> Iterator[dict[str, int]]:
    """Tạo phạm vi ngân sách token riêng cho 1 lần chạy workflow/task (tự giải phóng khi kết thúc)."""
    limit = max(1, int(max_tokens)) if max_tokens is not None else 400_000
    state = {"used": 0, "max": limit}
    token = _RUN_BUDGET_CTX.set(state)
    try:
        yield state
    finally:
        _RUN_BUDGET_CTX.reset(token)


_SCHEMA_CONSTRAINT_KEYS: frozenset[str] = frozenset({"minLength", "maxLength", "minItems", "maxItems"})


def _strip_schema_constraints(schema_obj: Any) -> Any:
    """Đệ quy lược bỏ `minLength`/`maxLength`/`minItems`/`maxItems` khỏi JSON Schema để tránh lỗi state-explosion."""
    if isinstance(schema_obj, dict):
        return {
            k: _strip_schema_constraints(v)
            for k, v in schema_obj.items()
            if k not in _SCHEMA_CONSTRAINT_KEYS
        }
    if isinstance(schema_obj, list):
        return [_strip_schema_constraints(item) for item in schema_obj]
    return schema_obj


def _is_schema_state_explosion_error(exc: Exception) -> bool:
    """Nhận diện lỗi Gemini `400 INVALID_ARGUMENT` do `response_schema` quá nhiều ràng buộc trạng thái."""
    msg = str(exc or "").lower()
    if "too many states" in msg:
        return True
    return ("invalid_argument" in msg or "400" in msg) and "schema" in msg


def _extract_json_payload(raw_text: str) -> str:
    """Bóc tách khối JSON sạch từ phản hồi của Local LLM (kể cả khi bọc trong ```json ... ```)."""
    text = (raw_text or "").strip()
    if not text:
        return "{}"
    fence = re.search(r"```(?:json)?\s*([\s\S]*?)```", text, flags=re.IGNORECASE)
    if fence:
        text = fence.group(1).strip()
    start_obj = text.find("{")
    start_arr = text.find("[")
    starts = [i for i in (start_obj, start_arr) if i >= 0]
    if not starts:
        return text
    first = min(starts)
    end_char = "}" if text[first] == "{" else "]"
    last = text.rfind(end_char)
    if last > first:
        return text[first : last + 1].strip()
    return text[first:].strip()


class GeminiRouter:
    """Bộ định tuyến LLM thống nhất hỗ trợ:
    - Cloud: Google Gemini API (`AIza...`) & Vertex AI Express (`AQ.`).
    - Local RAM/GPU: Ollama (`/api/chat` + native JSON Schema `format` + `/api/embed` + Vision).
    """

    def __init__(self, *, provider_override: str | None = None) -> None:
        self.settings = get_settings()
        self.model_config = load_yaml_config("models.yaml")
        self._provider_override = provider_override.strip().lower() if provider_override else None
        self._client: Any | None = None
        self._usage_lock = threading.RLock()
        self.prompt_tokens_used: int = 0
        self.completion_tokens_used: int = 0
        self.total_tokens_used: int = 0
        self._cum_prompt_tokens: int = 0
        self._cum_completion_tokens: int = 0
        self._cum_total_tokens: int = 0
        self.daily_tokens_used: int = 0
        self._budget_date: date = date.today()
        self.max_budget_tokens: int = int(
            self.model_config.get("guardrails", {}).get("max_total_tokens_per_run", 400000)
        )
        self.daily_budget_tokens: int = max(
            self.max_budget_tokens,
            int(getattr(self.settings, "daily_token_budget", 4_000_000) or 4_000_000),
        )
        self.last_embedding_model_used: str = ""
        self.last_provider_used: str = ""
        self.last_model_used: str = ""
        self.last_model_fallback_used: bool = False
        self.last_ocr_report: dict[str, Any] = {}

    @property
    def provider(self) -> str:
        if self._provider_override in ("ollama", "gemini"):
            return self._provider_override
        return self.settings.effective_llm_provider

    @property
    def is_ollama(self) -> bool:
        return self.provider == "ollama"

    @property
    def is_llama_cpp(self) -> bool:
        return self.is_ollama and self.settings.effective_local_backend == "llama_cpp"

    @property
    def is_dry_run(self) -> bool:
        if self.settings.dry_run:
            return True
        if self.is_ollama:
            base = self.settings.llama_cpp_base_url if self.is_llama_cpp else self.settings.ollama_base_url
            return not bool((base or "").strip())
        return not self.settings.has_valid_gemini_api_key

    @property
    def auth_mode(self) -> str:
        if self.is_dry_run:
            return "dry_run"
        if self.is_llama_cpp:
            return "llama_cpp_local"
        if self.is_ollama:
            return "ollama_local"
        if self.settings.gemini_api_key.strip().startswith("AQ."):
            return "vertex_express"
        return "ai_studio"

    @property
    def hardware_profile(self) -> Any:
        """Hồ sơ phần cứng RAM/VRAM động (TTL-cached) dùng cho guard chống swap VRAM & co giãn `num_ctx`."""
        from src.core.hardware_profiler import get_cached_hardware_profile, get_current_hardware_profile

        if self._provider_override is None:
            return get_current_hardware_profile()
        return get_cached_hardware_profile(
            provider=self.provider,
            dry_run=self.is_dry_run,
            local_backend=self.settings.effective_local_backend,
            model_name=self.resolve_model_name("gemini_pro"),
            configured_num_ctx=int(self.settings.ollama_num_ctx),
            keep_alive=self.settings.effective_keep_alive,
        )

    def effective_num_ctx(self) -> int:
        """Lấy cửa sổ ngữ cảnh động tối ưu từ HardwareProfiler (tránh tràn VRAM 4-8 GB)."""
        return int(self.hardware_profile.effective_num_ctx)

    def effective_embedding_provider(self) -> str:
        """Nhà cung cấp vector embedding ('ollama' | 'gemini'), ưu tiên `EMBEDDING_PROVIDER` nếu đặt rõ."""
        override = str(getattr(self.settings, "effective_embedding_provider", "auto") or "auto").strip().lower()
        if override in ("ollama", "gemini"):
            return override
        return self.provider

    def _resolve_local_model_name(self, tier: str) -> str:
        if tier == "gemini_pro":
            return self.settings.ollama_model_pro
        if tier == "gemini_flash":
            return self.settings.ollama_model_flash
        if tier == "gemini_vision":
            return self.settings.ollama_model_vision.strip() or self.settings.ollama_model_pro
        if tier == "gemini_embedding":
            return self.settings.ollama_model_embedding
        return self.settings.ollama_model_flash

    def _local_backend_is_llama_cpp(self) -> bool:
        return self.settings.effective_local_backend == "llama_cpp"

    def _is_local_ollama_reachable(self, *, timeout_seconds: float = 1.5, now: float | None = None) -> bool:
        """Kiểm tra nhanh (cache 30s) xem Ollama / llama-server cục bộ có đang sẵn sàng hay không."""
        is_lc = self._local_backend_is_llama_cpp()
        base = (self.settings.llama_cpp_base_url if is_lc else self.settings.ollama_base_url or "").strip().rstrip("/")
        if not base:
            return False
        probe_url = f"{base}/health" if is_lc else f"{base}/api/tags"
        cur = time.monotonic() if now is None else float(now)
        with _OLLAMA_PROBE_LOCK:
            cached = _OLLAMA_PROBE_CACHE.get(probe_url)
            if cached is not None and (cur - cached[0]) < _OLLAMA_PROBE_TTL_SECONDS:
                return cached[1]
        ok = False
        try:
            with httpx.Client(timeout=timeout_seconds) as client:
                resp = client.get(probe_url)
                ok = 200 <= resp.status_code < 300
        except Exception as exc:
            logger.debug("Probe local LLM '%s' chưa sẵn sàng: %s", probe_url, exc)
            ok = False
        with _OLLAMA_PROBE_LOCK:
            _OLLAMA_PROBE_CACHE[probe_url] = (cur, ok)
        return ok

    def _should_fallback_to_ollama_on_error(self, exc: Exception) -> bool:
        """Trả True khi được phép hạ cánh sang Ollama Local sau khi toàn bộ model Gemini Cloud lỗi `429/503`."""
        if self.is_ollama or self.is_dry_run:
            return False
        if not bool(getattr(self.settings, "enable_ollama_fallback_on_429", False)):
            return False
        if not _is_quota_or_overload_error(exc):
            return False
        return self._is_local_ollama_reachable()

    def _build_gemini_http_options(self) -> Any | None:
        """Tạo `types.HttpOptions` từ `guardrails.request_timeout_seconds` (clamp 30..180s, đổi sang ms) & giới hạn retry SDK."""
        guardrails = self.model_config.get("guardrails") if isinstance(self.model_config, dict) else None
        raw_timeout = guardrails.get("request_timeout_seconds", 90) if isinstance(guardrails, dict) else 90
        try:
            timeout_sec = int(float(raw_timeout))
        except (TypeError, ValueError):
            timeout_sec = 90
        timeout_sec = max(30, min(180, timeout_sec))
        timeout_ms = timeout_sec * 1000
        try:
            from google.genai import types  # type: ignore
        except ImportError:
            return None
        http_opts_cls = getattr(types, "HttpOptions", None)
        if http_opts_cls is None:
            return None
        retry_opts_cls = getattr(types, "HttpRetryOptions", None)
        kwargs: dict[str, Any] = {"timeout": timeout_ms}
        if retry_opts_cls is not None:
            try:
                kwargs["retry_options"] = retry_opts_cls(
                    attempts=2,
                    initial_delay=0.8,
                    max_delay=4.0,
                )
            except Exception as exc:
                logger.debug("Bỏ qua HttpRetryOptions khi khởi tạo Gemini HttpOptions: %s", exc)
        try:
            return http_opts_cls(**kwargs)
        except Exception as exc:
            logger.debug("Không thể tạo Gemini HttpOptions: %s", exc)
            return None

    def _get_client(self) -> Any:
        if self._client is None:
            from google import genai  # type: ignore

            key = self.settings.gemini_api_key.strip()
            http_options = self._build_gemini_http_options()
            kwargs: dict[str, Any] = {"api_key": key}
            # Tự động nhận diện khóa Vertex AI Express Mode (bắt đầu bằng "AQ.") so với AI Studio ("AIza...")
            if key.startswith("AQ."):
                kwargs["vertexai"] = True
            if http_options is not None:
                kwargs["http_options"] = http_options
            try:
                self._client = genai.Client(**kwargs)
            except TypeError:
                # Fallback an toàn nếu mock genai.Client trong test không nhận tham số http_options
                kwargs.pop("http_options", None)
                self._client = genai.Client(**kwargs)
        return self._client

    def resolve_model_name(self, tier: str) -> str:
        """Ánh xạ tier ('gemini_pro', 'gemini_flash', 'gemini_vision', 'gemini_embedding') sang tên model của provider hiện hành."""
        if tier == "gemini_embedding":
            if self.effective_embedding_provider() == "ollama":
                return self.settings.ollama_model_embedding
            return normalize_gemini_model_id(self.settings.gemini_model_embedding)
        if self.is_ollama:
            return self._resolve_local_model_name(tier)

        tier_cfg = self.model_config.get("tiers", {}).get(tier, {})
        env_key = tier_cfg.get("model_env", "")
        if env_key == "GEMINI_MODEL_PRO":
            return normalize_gemini_model_id(self.settings.gemini_model_pro)
        if env_key == "GEMINI_MODEL_FLASH":
            return normalize_gemini_model_id(self.settings.gemini_model_flash)
        return normalize_gemini_model_id(str(tier_cfg.get("default_model", self.settings.gemini_model_flash)))

    def gemini_fallback_models_for_tier(self, tier: str) -> list[str]:
        """Trả về chuỗi model Gemini có thứ tự ưu tiên (đã khử trùng & chuẩn hóa alias `4.0 -> 4`)."""
        primary = self.resolve_model_name(tier)
        if tier == "gemini_embedding":
            return [primary]
        env_raw = getattr(self.settings, "gemini_fallback_models", "gemini-4-hydrogen,gemini-2.5-flash") or ""
        env_fallbacks = [normalize_gemini_model_id(x) for x in env_raw.replace(";", ",").split(",") if x.strip()]
        yaml_fallbacks = [
            normalize_gemini_model_id(str(x))
            for x in (self.model_config.get("tiers", {}).get(tier, {}).get("fallback_models") or [])
            if str(x).strip()
        ]
        defaults = ["gemini-4-hydrogen", "gemini-2.5-flash"]
        chain: list[str] = []
        for cand in [primary, *env_fallbacks, *yaml_fallbacks, *defaults]:
            if cand and cand not in chain:
                chain.append(cand)
        return chain

    def _call_gemini_generate_content(
        self,
        *,
        tier: str,
        contents: Any,
        config: Any,
        reject_empty_text: bool = False,
    ) -> Any:
        """Gọi `client.models.generate_content` qua chuỗi fallback + circuit breaker `429/503`."""
        client = self._get_client()
        full_chain = self.gemini_fallback_models_for_tier(tier)
        primary = full_chain[0] if full_chain else ""
        chain = _select_gemini_models_with_breaker(full_chain)
        last_exc: Exception | None = None
        for idx, mname in enumerate(chain):
            try:
                resp = client.models.generate_content(model=mname, contents=contents, config=config)
                if reject_empty_text and idx + 1 < len(chain):
                    fn_calls = list(getattr(resp, "function_calls", None) or [])
                    resp_text = (getattr(resp, "text", None) or "").strip()
                    if not fn_calls and not resp_text:
                        self._record_usage(resp)
                        logger.warning(
                            "Gemini model '%s' trả về nội dung rỗng (không có function_calls) — tự động fallback sang '%s'.",
                            mname,
                            chain[idx + 1],
                        )
                        continue
                _record_gemini_model_success(mname)
                self.last_provider_used = "gemini"
                self.last_model_used = mname
                self.last_model_fallback_used = bool(primary and mname != primary)
                return resp
            except Exception as exc:
                last_exc = exc
                _record_gemini_model_failure(mname, exc)
                if idx + 1 < len(chain) and _is_retryable_gemini_model_error(exc):
                    logger.warning(
                        "Gemini model '%s' gặp lỗi tạm thời (%s) — tự động fallback sang '%s'.",
                        mname,
                        str(exc)[:120],
                        chain[idx + 1],
                    )
                    continue
                raise
        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"Không có model Gemini khả dụng cho tier '{tier}'.")

    def _maybe_roll_daily_budget(self, today: date | None = None) -> None:
        """Tự động reset bộ đếm token hàng ngày khi sang ngày mới (chống treo server chạy dài ngày)."""
        cur = today or date.today()
        with self._usage_lock:
            if cur != self._budget_date:
                self._budget_date = cur
                self.daily_tokens_used = 0
                self.prompt_tokens_used = 0
                self.completion_tokens_used = 0
                self.total_tokens_used = 0

    def reset_run_budget(self) -> None:
        """Đặt lại bộ đếm token của phiên chạy hiện tại."""
        with self._usage_lock:
            self.prompt_tokens_used = 0
            self.completion_tokens_used = 0
            self.total_tokens_used = 0
            scope = _RUN_BUDGET_CTX.get()
            if scope is not None:
                scope["used"] = 0

    def usage_snapshot(self) -> dict[str, int]:
        """Ảnh chụp bộ đếm token cộng dồn đơn điệu (không bị reset theo ngày/run) phục vụ Telemetry v2."""
        with self._usage_lock:
            return {
                "prompt_tokens": int(self._cum_prompt_tokens),
                "completion_tokens": int(self._cum_completion_tokens),
                "total_tokens": int(self._cum_total_tokens),
            }

    def usage_delta(self, before: dict[str, int] | None) -> dict[str, int]:
        """Tính chênh lệch token `(prompt_tokens, completion_tokens, total_tokens)` so với `usage_snapshot()`."""
        cur = self.usage_snapshot()
        ref = before or {}
        return {
            "prompt_tokens": max(0, cur["prompt_tokens"] - int(ref.get("prompt_tokens", 0) or 0)),
            "completion_tokens": max(0, cur["completion_tokens"] - int(ref.get("completion_tokens", 0) or 0)),
            "total_tokens": max(0, cur["total_tokens"] - int(ref.get("total_tokens", 0) or 0)),
        }

    def _add_token_usage(
        self,
        count: int,
        *,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
    ) -> None:
        p = max(0, int(prompt_tokens or 0))
        c = max(0, int(completion_tokens or 0))
        amount = max(0, int(count or 0))
        if amount == 0 and (p + c) > 0:
            amount = p + c
        if amount == 0 and p == 0 and c == 0:
            return
        with self._usage_lock:
            self._maybe_roll_daily_budget()
            self._cum_prompt_tokens += p
            self._cum_completion_tokens += c
            self._cum_total_tokens += amount
            self.daily_tokens_used += amount
            scope = _RUN_BUDGET_CTX.get()
            if scope is not None:
                scope["used"] += amount
                scope["prompt_tokens"] = int(scope.get("prompt_tokens", 0)) + p
                scope["completion_tokens"] = int(scope.get("completion_tokens", 0)) + c
            else:
                self.prompt_tokens_used += p
                self.completion_tokens_used += c
                self.total_tokens_used += amount

    def remaining_budget_ratio(self) -> float:
        """Tỷ lệ ngân sách token còn lại (0.0..1.0): ưu tiên `token_budget_scope` per-run nếu đang chạy trong workflow."""
        with self._usage_lock:
            self._maybe_roll_daily_budget()
            scope = _RUN_BUDGET_CTX.get()
            if scope is not None:
                max_b = max(1, int(scope["max"]))
                used = max(0, int(scope["used"]))
                return max(0.0, (max_b - used) / float(max_b))
            max_b = max(1, int(self.max_budget_tokens))
            used = max(0, int(self.total_tokens_used))
            return max(0.0, (max_b - used) / float(max_b))

    def _check_budget(self) -> None:
        with self._usage_lock:
            self._maybe_roll_daily_budget()
            scope = _RUN_BUDGET_CTX.get()
            if scope is not None and scope["used"] > scope["max"]:
                raise RuntimeError(
                    f"Đã vượt ngân sách token tối đa cho lượt workflow này ({scope['used']}/{scope['max']})."
                )
            if self.daily_tokens_used > self.daily_budget_tokens:
                raise RuntimeError(
                    f"Đã vượt ngân sách token tối đa trong ngày {self._budget_date.isoformat()} "
                    f"({self.daily_tokens_used}/{self.daily_budget_tokens})."
                )

    def _record_usage(self, response: Any) -> None:
        usage = getattr(response, "usage_metadata", None)
        if usage is not None:
            prompt_t = (
                getattr(usage, "prompt_token_count", None)
                or getattr(usage, "input_token_count", None)
                or 0
            )
            comp_t = (
                getattr(usage, "candidates_token_count", None)
                or getattr(usage, "output_token_count", None)
                or 0
            )
            total = getattr(usage, "total_token_count", None) or (int(prompt_t) + int(comp_t))
            self._add_token_usage(
                int(total),
                prompt_tokens=int(prompt_t),
                completion_tokens=int(comp_t),
            )

    def _llama_cpp_chat(
        self,
        *,
        model_name: str,
        prompt: str,
        system_instruction: str = "",
        temperature: float = 0.2,
        max_tokens: int = 4096,
        format_schema: dict[str, Any] | str | None = None,
        images_b64: list[str] | None = None,
    ) -> str:
        """Gọi trực tiếp llama-server (llama.cpp OpenAI-compatible API /v1/chat/completions)."""
        base_url = self.settings.llama_cpp_base_url.rstrip("/")
        messages: list[dict[str, Any]] = []
        if system_instruction.strip():
            messages.append({"role": "system", "content": system_instruction.strip()})
        if images_b64:
            content_parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            for img in images_b64:
                content_parts.append({"type": "image_url", "image_url": {"url": f"data:image/png;base64,{img}"}})
            messages.append({"role": "user", "content": content_parts})
        else:
            messages.append({"role": "user", "content": prompt})

        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "temperature": temperature,
            "max_tokens": int(max_tokens),
            "stream": False,
        }
        if isinstance(format_schema, dict):
            payload["response_format"] = {
                "type": "json_schema",
                "json_schema": {"name": "structured_output", "schema": format_schema},
            }

        timeout = float(self.settings.ollama_timeout_seconds)
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(f"{base_url}/v1/chat/completions", json=payload)
            resp.raise_for_status()
            data = resp.json()

        usage = data.get("usage") or {}
        p_tok = int(usage.get("prompt_tokens", 0) or 0)
        c_tok = int(usage.get("completion_tokens", 0) or 0)
        t_tok = int(usage.get("total_tokens", 0) or (p_tok + c_tok))
        self._add_token_usage(t_tok, prompt_tokens=p_tok, completion_tokens=c_tok)
        self.last_provider_used = "ollama"
        self.last_model_used = model_name
        choices = data.get("choices") or []
        if not choices:
            return ""
        return str((choices[0].get("message") or {}).get("content", "")).strip()

    def _ollama_chat(
        self,
        *,
        model_name: str,
        prompt: str,
        system_instruction: str = "",
        temperature: float = 0.2,
        max_tokens: int = 4096,
        format_schema: dict[str, Any] | str | None = None,
        images_b64: list[str] | None = None,
    ) -> str:
        """Gọi trực tiếp Ollama REST API (/api/chat) hoặc llama-server (/v1/chat/completions) với HardwareProfiler num_ctx động."""
        if self._local_backend_is_llama_cpp():
            return self._llama_cpp_chat(
                model_name=model_name,
                prompt=prompt,
                system_instruction=system_instruction,
                temperature=temperature,
                max_tokens=max_tokens,
                format_schema=format_schema,
                images_b64=images_b64,
            )

        base_url = self.settings.ollama_base_url.rstrip("/")
        messages: list[dict[str, Any]] = []
        if system_instruction.strip():
            messages.append({"role": "system", "content": system_instruction.strip()})
        user_msg: dict[str, Any] = {"role": "user", "content": prompt}
        if images_b64:
            user_msg["images"] = images_b64
        messages.append(user_msg)

        payload: dict[str, Any] = {
            "model": model_name,
            "messages": messages,
            "stream": False,
            "keep_alive": self.settings.effective_keep_alive,
            "options": {
                "temperature": temperature,
                "num_ctx": self.effective_num_ctx(),
                "num_predict": int(max_tokens),
            },
        }
        if format_schema is not None:
            payload["format"] = format_schema

        timeout = float(self.settings.ollama_timeout_seconds)
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(f"{base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()

        p_tok = int(data.get("prompt_eval_count", 0) or 0)
        c_tok = int(data.get("eval_count", 0) or 0)
        self._add_token_usage(p_tok + c_tok, prompt_tokens=p_tok, completion_tokens=c_tok)
        self.last_provider_used = "ollama"
        self.last_model_used = model_name
        return str((data.get("message") or {}).get("content", "")).strip()

    def _local_multi_turn_chat(
        self,
        *,
        model_name: str,
        cleaned_turns: list[dict[str, str]],
        system_instruction: str = "",
        temperature: float = 0.55,
        max_tokens: int = 2048,
    ) -> str:
        """Gọi hội thoại nhiều lượt trên Ollama (/api/chat) hoặc llama-server (/v1/chat/completions)."""
        api_msgs: list[dict[str, str]] = []
        if system_instruction.strip():
            api_msgs.append({"role": "system", "content": system_instruction.strip()})
        api_msgs.extend(cleaned_turns)
        timeout = float(self.settings.ollama_timeout_seconds)

        if self._local_backend_is_llama_cpp():
            base_url = self.settings.llama_cpp_base_url.rstrip("/")
            payload: dict[str, Any] = {
                "model": model_name,
                "messages": api_msgs,
                "temperature": temperature,
                "max_tokens": int(max_tokens),
                "stream": False,
            }
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(f"{base_url}/v1/chat/completions", json=payload)
                resp.raise_for_status()
                data = resp.json()
            usage = data.get("usage") or {}
            p_tok = int(usage.get("prompt_tokens", 0) or 0)
            c_tok = int(usage.get("completion_tokens", 0) or 0)
            t_tok = int(usage.get("total_tokens", 0) or (p_tok + c_tok))
            self._add_token_usage(t_tok, prompt_tokens=p_tok, completion_tokens=c_tok)
            self.last_provider_used = "ollama"
            self.last_model_used = model_name
            choices = data.get("choices") or []
            return str(((choices[0].get("message") or {}).get("content", "")) if choices else "").strip()

        base_url = self.settings.ollama_base_url.rstrip("/")
        payload = {
            "model": model_name,
            "messages": api_msgs,
            "stream": False,
            "keep_alive": self.settings.effective_keep_alive,
            "options": {
                "temperature": temperature,
                "num_ctx": self.effective_num_ctx(),
                "num_predict": int(max_tokens),
            },
        }
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(f"{base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
        p_tok = int(data.get("prompt_eval_count", 0) or 0)
        c_tok = int(data.get("eval_count", 0) or 0)
        self._add_token_usage(p_tok + c_tok, prompt_tokens=p_tok, completion_tokens=c_tok)
        self.last_provider_used = "ollama"
        self.last_model_used = model_name
        return str((data.get("message") or {}).get("content", "")).strip()

    def generate_text(
        self,
        prompt: str,
        *,
        system_instruction: str = "",
        tier: str = "gemini_flash",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """Sinh văn bản thuần qua Ollama Local hoặc Gemini Cloud."""
        self._check_budget()
        if self.is_dry_run:
            return f"[DRY-RUN:{tier}] {prompt[:240]}"

        model_name = self.resolve_model_name(tier)
        tier_cfg = self.model_config.get("tiers", {}).get(tier, {})
        temp = temperature if temperature is not None else float(tier_cfg.get("temperature", 0.2))
        resolved_max_tokens = int(max_tokens) if max_tokens is not None else int(tier_cfg.get("max_output_tokens", 4096))

        if self.is_ollama:
            self.last_model_fallback_used = False
            return self._ollama_chat(
                model_name=model_name,
                prompt=prompt,
                system_instruction=system_instruction,
                temperature=temp,
                max_tokens=resolved_max_tokens,
            )

        from google.genai import types  # type: ignore

        config = types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=temp,
            max_output_tokens=resolved_max_tokens,
        )
        try:
            response = self._call_gemini_generate_content(tier=tier, contents=prompt, config=config)
        except Exception as exc:
            if self._should_fallback_to_ollama_on_error(exc):
                local_model = self._resolve_local_model_name(tier)
                logger.warning(
                    "Toàn bộ Gemini Cloud lỗi 429/503 (%s) — failover `generate_text` sang Ollama local '%s'.",
                    str(exc)[:120],
                    local_model,
                )
                out_txt = self._ollama_chat(
                    model_name=local_model,
                    prompt=prompt,
                    system_instruction=system_instruction,
                    temperature=temp,
                    max_tokens=min(resolved_max_tokens, 2048),
                )
                self.last_model_fallback_used = True
                return out_txt
            raise
        self._record_usage(response)
        return (response.text or "").strip()

    def generate_chat(
        self,
        messages: list[dict[str, str]],
        *,
        system_instruction: str = "",
        tier: str = "gemini_flash",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        """Sinh hội thoại nhiều lượt tự nhiên (multi-turn messages chuẩn role user/assistant cho cả Gemini & Ollama)."""
        self._check_budget()
        cleaned_turns: list[dict[str, str]] = []
        for msg in messages:
            role_raw = str(msg.get("role") or "user").strip().lower()
            role = "assistant" if role_raw in ("assistant", "model") else "user"
            content = str(msg.get("content") or "").strip()
            if not content:
                continue
            # Gộp 2 lượt liên tiếp cùng vai để tuân thủ chặt chẽ chuẩn multi-turn của Gemini/OpenAI
            if cleaned_turns and cleaned_turns[-1]["role"] == role:
                cleaned_turns[-1]["content"] = f"{cleaned_turns[-1]['content']}\n\n{content}"
            else:
                cleaned_turns.append({"role": role, "content": content})

        if not cleaned_turns:
            return ""

        if self.is_dry_run:
            return f"[DRY-RUN:{tier}] {cleaned_turns[-1]['content'][:240]}"

        model_name = self.resolve_model_name(tier)
        tier_cfg = self.model_config.get("tiers", {}).get(tier, {})
        temp = temperature if temperature is not None else float(tier_cfg.get("temperature", 0.55))
        resolved_max_tokens = int(max_tokens) if max_tokens is not None else int(tier_cfg.get("max_output_tokens", 2048))

        if self.is_ollama:
            self.last_model_fallback_used = False
            return self._local_multi_turn_chat(
                model_name=model_name,
                cleaned_turns=cleaned_turns,
                system_instruction=system_instruction,
                temperature=temp,
                max_tokens=resolved_max_tokens,
            )

        from google.genai import types  # type: ignore

        # Đảm bảo lượt đầu gửi Gemini là 'user'
        while len(cleaned_turns) > 1 and cleaned_turns[0]["role"] != "user":
            cleaned_turns.pop(0)

        contents = [
            types.Content(
                role="model" if t["role"] == "assistant" else "user",
                parts=[types.Part.from_text(text=t["content"])],
            )
            for t in cleaned_turns
        ]
        config = types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=temp,
            max_output_tokens=resolved_max_tokens,
        )
        try:
            response = self._call_gemini_generate_content(
                tier=tier,
                contents=contents,
                config=config,
                reject_empty_text=True,
            )
        except Exception as exc:
            if self._should_fallback_to_ollama_on_error(exc):
                local_model = self._resolve_local_model_name(tier)
                logger.warning(
                    "Toàn bộ Gemini Cloud lỗi 429/503 (%s) — failover `generate_chat` sang Ollama local '%s'.",
                    str(exc)[:120],
                    local_model,
                )
                out_chat = self._local_multi_turn_chat(
                    model_name=local_model,
                    cleaned_turns=cleaned_turns,
                    system_instruction=system_instruction,
                    temperature=temp,
                    max_tokens=min(resolved_max_tokens, 1024),
                )
                self.last_model_fallback_used = True
                return out_chat
            raise
        self._record_usage(response)
        return (response.text or "").strip()

    def generate_chat_with_tools(
        self,
        messages: list[dict[str, str]],
        *,
        tool_declarations: list[dict[str, Any]],
        tool_handlers: dict[str, Any],
        system_instruction: str = "",
        tier: str = "gemini_flash",
        temperature: float | None = None,
        max_tokens: int | None = None,
        max_tool_rounds: int = 3,
        on_tool_event: Any = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """P1.2: Vòng lặp hội thoại có Native Function Calling (tối đa `max_tool_rounds` bước) cho Gemini Cloud.
        Khi chạy dry-run, Ollama Local hoặc không có tool -> tự chuyển thẳng sang `generate_chat()` nhanh."""
        if self.is_dry_run or self.is_ollama or not tool_declarations:
            return (
                self.generate_chat(
                    messages,
                    system_instruction=system_instruction,
                    tier=tier,
                    temperature=temperature,
                    max_tokens=max_tokens,
                ),
                [],
            )

        self._check_budget()
        cleaned_turns: list[dict[str, str]] = []
        for msg in messages:
            role_raw = str(msg.get("role") or "user").strip().lower()
            role = "assistant" if role_raw in ("assistant", "model") else "user"
            content = str(msg.get("content") or "").strip()
            if not content:
                continue
            if cleaned_turns and cleaned_turns[-1]["role"] == role:
                cleaned_turns[-1]["content"] = f"{cleaned_turns[-1]['content']}\n\n{content}"
            else:
                cleaned_turns.append({"role": role, "content": content})
        if not cleaned_turns:
            return "", []
        while len(cleaned_turns) > 1 and cleaned_turns[0]["role"] != "user":
            cleaned_turns.pop(0)

        from google.genai import types  # type: ignore

        model_name = self.resolve_model_name(tier)
        tier_cfg = self.model_config.get("tiers", {}).get(tier, {})
        temp = temperature if temperature is not None else float(tier_cfg.get("temperature", 0.45))
        resolved_max_tokens = int(max_tokens) if max_tokens is not None else int(tier_cfg.get("max_output_tokens", 2048))

        fn_decls = [
            types.FunctionDeclaration(
                name=str(td["name"]),
                description=str(td.get("description", "")),
                parameters_json_schema=dict(td.get("parameters") or {"type": "object", "properties": {}}),
            )
            for td in tool_declarations
        ]
        tool_obj = types.Tool(function_declarations=fn_decls)

        contents: list[Any] = [
            types.Content(
                role="model" if t["role"] == "assistant" else "user",
                parts=[types.Part.from_text(text=t["content"])],
            )
            for t in cleaned_turns
        ]
        client = self._get_client()
        tool_trace: list[dict[str, Any]] = []
        rounds_cap = max(1, min(5, int(max_tool_rounds)))

        for _ in range(rounds_cap + 1):
            self._check_budget()
            use_tools_this_round = len(tool_trace) < rounds_cap * 3
            cfg = types.GenerateContentConfig(
                system_instruction=system_instruction or None,
                temperature=temp,
                max_output_tokens=resolved_max_tokens,
                tools=[tool_obj] if use_tools_this_round else None,
            )
            try:
                response = self._call_gemini_generate_content(
                    tier=tier,
                    contents=contents,
                    config=cfg,
                    reject_empty_text=True,
                )
            except Exception as exc:
                if self._should_fallback_to_ollama_on_error(exc):
                    local_model = self._resolve_local_model_name(tier)
                    logger.warning(
                        "Toàn bộ Gemini Cloud lỗi 429/503 (%s) — failover `generate_chat_with_tools` sang Ollama local '%s'.",
                        str(exc)[:120],
                        local_model,
                    )
                    out_fb = self._local_multi_turn_chat(
                        model_name=local_model,
                        cleaned_turns=cleaned_turns,
                        system_instruction=system_instruction,
                        temperature=temp,
                        max_tokens=min(resolved_max_tokens, 1024),
                    )
                    self.last_model_fallback_used = True
                    return out_fb, tool_trace
                raise
            self._record_usage(response)

            fn_calls = list(getattr(response, "function_calls", None) or [])
            if not fn_calls:
                return (getattr(response, "text", None) or "").strip(), tool_trace

            # Gắn lượt phản hồi chứa function_call của model vào hội thoại
            cands = getattr(response, "candidates", None) or []
            if cands and getattr(cands[0], "content", None) is not None:
                contents.append(cands[0].content)
            else:
                contents.append(types.Content(role="model", parts=[types.Part.from_text(text="")]))

            resp_parts: list[Any] = []
            for fc in fn_calls[:4]:
                fname = str(getattr(fc, "name", "") or "").strip()
                fargs = dict(getattr(fc, "args", None) or {})
                if on_tool_event is not None:
                    try:
                        on_tool_event("tool_start", {"tool": fname, "args": fargs})
                    except Exception as cb_exc:
                        logger.debug("Bỏ qua lỗi callback on_tool_event(start): %s", cb_exc)
                handler = tool_handlers.get(fname)
                if handler is None:
                    out_payload: dict[str, Any] = {"ok": False, "error": f"Công cụ '{fname}' không được cấp phép."}
                else:
                    try:
                        raw_out = handler(**fargs)
                        out_payload = raw_out if isinstance(raw_out, dict) else {"ok": True, "result": raw_out}
                    except Exception as exc:
                        out_payload = {"ok": False, "error": str(exc)[:300]}
                tool_ok = bool(out_payload.get("ok", True))
                tool_trace.append({"tool": fname, "args": fargs, "ok": tool_ok})
                if on_tool_event is not None:
                    try:
                        on_tool_event("tool_done", {"tool": fname, "ok": tool_ok})
                    except Exception as cb_exc:
                        logger.debug("Bỏ qua lỗi callback on_tool_event(done): %s", cb_exc)
                resp_parts.append(types.Part.from_function_response(name=fname, response=out_payload))

            contents.append(types.Content(role="user", parts=resp_parts))

        # Chốt câu trả lời cuối cùng không kèm tool nếu đã chạm trần số vòng
        self._check_budget()
        try:
            final_resp = self._call_gemini_generate_content(
                tier=tier,
                contents=contents,
                config=types.GenerateContentConfig(
                    system_instruction=system_instruction or None,
                    temperature=temp,
                    max_output_tokens=resolved_max_tokens,
                ),
                reject_empty_text=True,
            )
        except Exception as exc:
            if self._should_fallback_to_ollama_on_error(exc):
                local_model = self._resolve_local_model_name(tier)
                logger.warning(
                    "Toàn bộ Gemini Cloud lỗi 429/503 ở vòng chốt (%s) — failover sang Ollama local '%s'.",
                    str(exc)[:120],
                    local_model,
                )
                out_fb = self._local_multi_turn_chat(
                    model_name=local_model,
                    cleaned_turns=cleaned_turns,
                    system_instruction=system_instruction,
                    temperature=temp,
                    max_tokens=min(resolved_max_tokens, 1024),
                )
                self.last_model_fallback_used = True
                return out_fb, tool_trace
            raise
        self._record_usage(final_resp)
        return (getattr(final_resp, "text", None) or "").strip(), tool_trace

    def generate_structured(
        self,
        prompt: str,
        response_schema: type[T],
        *,
        system_instruction: str = "",
        tier: str = "gemini_pro",
        attachments: list[tuple[bytes, str]] | None = None,
    ) -> T | None:
        """Ép LLM trả về đúng cấu trúc Pydantic (Structured Output), hỗ trợ kèm ảnh/PDF."""
        self._check_budget()
        if self.is_dry_run:
            return None

        model_name = self.resolve_model_name(tier)
        tier_cfg = self.model_config.get("tiers", {}).get(tier, {})
        temp = float(tier_cfg.get("temperature", 0.1))
        max_tokens = int(tier_cfg.get("max_output_tokens", 4096))

        def _run_local_structured(target_model: str) -> T:
            images_b64: list[str] = []
            has_vision_model = bool(self.settings.ollama_model_vision.strip())
            for raw_bytes, mime_type in attachments or []:
                if mime_type.startswith("image/") and has_vision_model:
                    images_b64.append(base64.b64encode(raw_bytes).decode("ascii"))
            chosen_model = self.settings.ollama_model_vision.strip() if images_b64 else (
                self.settings.ollama_model_pro if tier == "gemini_vision" else target_model
            )
            schema_dict = response_schema.model_json_schema()
            json_prompt = (
                f"{prompt}\n\n"
                "CHỈ TRẢ VỀ DUY NHẤT MỘT ĐỐI TƯỢNG JSON HỢP LỆ khớp đúng lược đồ (schema), "
                "không thêm lời giải thích ngoài JSON."
            )
            raw = self._ollama_chat(
                model_name=chosen_model,
                prompt=json_prompt,
                system_instruction=system_instruction,
                temperature=min(temp, 0.1),
                max_tokens=max_tokens,
                format_schema=schema_dict,
                images_b64=images_b64 or None,
            )
            cleaned = _extract_json_payload(raw)
            return response_schema.model_validate_json(cleaned)

        if self.is_ollama:
            self.last_model_fallback_used = False
            return _run_local_structured(model_name)

        from google.genai import types  # type: ignore

        contents: list[Any] = [prompt]
        for raw_bytes, mime_type in attachments or []:
            contents.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime_type))

        config = types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=temp,
            response_mime_type="application/json",
            response_schema=response_schema,
        )
        try:
            response = self._call_gemini_generate_content(tier=tier, contents=contents, config=config)
        except Exception as exc:
            if _is_schema_state_explosion_error(exc):
                logger.warning(
                    "Gemini `response_schema` bị từ chối do giới hạn trạng thái (%s) — tự thử lại 1 lần ở chế độ JSON thuần.",
                    str(exc)[:160],
                )
                relaxed_schema = _strip_schema_constraints(response_schema.model_json_schema())
                json_instruction = (
                    f"{prompt}\n\n"
                    "CHỈ TRẢ VỀ DUY NHẤT MỘT ĐỐI TƯỢNG JSON HỢP LỆ khớp đúng JSON Schema sau "
                    "(không thêm markdown hay lời giải thích):\n"
                    f"{json.dumps(relaxed_schema, ensure_ascii=False)}"
                )
                json_contents: list[Any] = [json_instruction]
                for raw_bytes, mime_type in attachments or []:
                    json_contents.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime_type))
                json_config = types.GenerateContentConfig(
                    system_instruction=system_instruction or None,
                    temperature=temp,
                    response_mime_type="application/json",
                )
                try:
                    fallback_resp = self._call_gemini_generate_content(
                        tier=tier,
                        contents=json_contents,
                        config=json_config,
                    )
                except Exception as retry_exc:
                    if self._should_fallback_to_ollama_on_error(retry_exc):
                        local_model = self._resolve_local_model_name(tier)
                        logger.warning(
                            "Toàn bộ Gemini Cloud lỗi 429/503 sau schema fallback (%s) — failover `generate_structured` sang Ollama local '%s'.",
                            str(retry_exc)[:120],
                            local_model,
                        )
                        parsed_local = _run_local_structured(local_model)
                        self.last_model_fallback_used = True
                        return parsed_local
                    raise
                self._record_usage(fallback_resp)
                cleaned_json = _extract_json_payload(getattr(fallback_resp, "text", None) or "")
                return response_schema.model_validate_json(cleaned_json)
            if self._should_fallback_to_ollama_on_error(exc):
                local_model = self._resolve_local_model_name(tier)
                logger.warning(
                    "Toàn bộ Gemini Cloud lỗi 429/503 (%s) — failover `generate_structured` sang Ollama local '%s'.",
                    str(exc)[:120],
                    local_model,
                )
                parsed_local = _run_local_structured(local_model)
                self.last_model_fallback_used = True
                return parsed_local
            raise
        self._record_usage(response)
        if getattr(response, "parsed", None) is not None:
            return response.parsed  # type: ignore[return-value]
        return response_schema.model_validate_json(response.text)

    def inspect_images(
        self,
        prompt: str,
        image_paths: list[str | Path],
        *,
        system_instruction: str = "",
    ) -> str:
        """Kiểm tra trực quan ảnh sơ đồ hoặc ảnh trang Word (Banner/Lề) bằng Gemini Vision hoặc Ollama Vision."""
        self._check_budget()
        if self.is_dry_run:
            return "[DRY-RUN:vision] Không phát hiện lỗi tràn lề hoặc cắt mất Banner trên ảnh xem trước."

        if self.is_ollama:
            vision_model = self.settings.ollama_model_vision.strip()
            if not vision_model:
                return (
                    "[OLLAMA-LOCAL] Chưa cấu hình OLLAMA_MODEL_VISION (VD: qwen2.5vl:3b); "
                    "bỏ qua soi ảnh trực quan và áp dụng kết quả kiểm định XML + TCVN 6909."
                )
            imgs: list[str] = []
            for img_path in image_paths:
                p = Path(img_path)
                if p.exists():
                    imgs.append(base64.b64encode(p.read_bytes()).decode("ascii"))
            if not imgs:
                return "[OLLAMA-LOCAL] Không tìm thấy tệp ảnh để kiểm định trực quan."
            return self._ollama_chat(
                model_name=vision_model,
                prompt=prompt,
                system_instruction=system_instruction,
                temperature=0.0,
                max_tokens=1024,
                images_b64=imgs,
            )

        from google.genai import types  # type: ignore

        contents: list[Any] = [prompt]
        for img_path in image_paths:
            p = Path(img_path)
            if p.exists():
                suffix = p.suffix.lower()
                mime = "image/png" if suffix == ".png" else "image/jpeg"
                contents.append(types.Part.from_bytes(data=p.read_bytes(), mime_type=mime))

        config = types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=0.0,
        )
        response = self._call_gemini_generate_content(
            tier="gemini_vision",
            contents=contents,
            config=config,
        )
        self._record_usage(response)
        return (response.text or "").strip()

    @staticmethod
    def _strip_outer_markdown_fence(text: str) -> str:
        """Gỡ cặp ```markdown ... ``` bọc ngoài mà Gemini đôi khi tự thêm khi OCR PDF."""
        cleaned = (text or "").strip()
        m = re.match(r"^```(?:markdown|md)?\s*\r?\n([\s\S]*?)\r?\n```\s*$", cleaned, flags=re.IGNORECASE)
        return m.group(1).strip() if m else cleaned

    @staticmethod
    def _merge_page_ranges(ranges: list[tuple[int, int]]) -> list[str]:
        """Gộp các dải trang 1-based liền kề/chồng lấn thành chuỗi ngắn gọn, VD: [(17,20),(21,24)] -> ['17-24']."""
        if not ranges:
            return []
        ordered = sorted((min(a, b), max(a, b)) for a, b in ranges)
        merged: list[list[int]] = [[ordered[0][0], ordered[0][1]]]
        for s, e in ordered[1:]:
            if s <= merged[-1][1] + 1:
                merged[-1][1] = max(merged[-1][1], e)
            else:
                merged.append([s, e])
        return [f"{a}" if a == b else f"{a}-{b}" for a, b in merged]

    def ocr_pdf_to_markdown(
        self,
        pdf_path: str | Path,
        *,
        system_instruction: str = "",
        batch_pages: int = 8,
        max_batches: int = 40,
        max_pages_ollama: int = 12,
        max_retries_per_batch: int = 2,
        retry_base_delay_seconds: float = 1.5,
        min_batch_pages: int = 1,
        inter_batch_delay_seconds: float = 0.0,
        fail_on_incomplete: bool = False,
        use_checkpoint: bool = True,
    ) -> tuple[str, str]:
        """OCR PDF scan ảnh/dấu đỏ sang Markdown sạch chuẩn TCVN 6909:2001 (chống rớt batch im lặng).

        Cơ chế bảo vệ:
        1. Dùng trọn chuỗi fallback `gemini_fallback_models_for_tier("gemini_vision")` + retry exponential backoff cho lỗi tạm thời (`429/500/503/timeout`), dừng ngay với `401/403`.
        2. Tự động chia đôi batch (`8 -> 4 -> 2 -> 1` trang) nếu payload > 15 MB, lỗi kích thước/timeout/400/parse, trả rỗng hoặc bị cắt cụt `MAX_TOKENS` — KHÔNG chia đôi khi gặp lỗi quota/quá tải (`429`/`503`) để tránh nhân áp lực quota.
        3. Cô lập lỗi theo từng batch (không vứt bỏ các batch đã OCR thành công) và ghi rõ `self.last_ocr_report` (`missing_page_ranges`, `coverage_ratio`, `is_complete`).
        Trả về `(markdown_text, engine_name)`.
        """
        self.last_ocr_report = {}
        if self.is_dry_run:
            return "", ""

        t_ocr_start = time.perf_counter()
        usage_before = self.usage_snapshot()
        path = Path(pdf_path)
        if not path.exists():
            return "", ""

        ocr_prompt = (
            "Hãy chuyển đổi toàn bộ nội dung các trang PDF này sang định dạng Markdown chuẩn tiếng Việt TCVN 6909:2001.\n"
            "Yêu cầu bắt buộc:\n"
            "- Giữ nguyên chính xác mọi Chương, Điều, Khoản, Điểm, mã tiêu chuẩn ISO/TCVN/QCVN và số hiệu văn bản.\n"
            "- Dùng tiêu đề Markdown (`##`, `###`) cho các Chương/Điều/Mục lớn.\n"
            "- Chuyển tất cả bảng biểu sang bảng Markdown (`| Cột | ... |`).\n"
            "- Trả trực tiếp nội dung Markdown (KHÔNG bọc trong khối ```markdown ... ```).\n"
            "- Không tóm tắt làm mất ý, không tự bịa nội dung. Nếu đoạn nào quá mờ không đọc được, ghi `[KHÔNG ĐỌC RÕ TRÊN BẢN SCAN]`."
        )

        if self.is_ollama:
            vision_model = self.settings.ollama_model_vision.strip()
            if not vision_model:
                return "", ""
            try:
                import pymupdf  # type: ignore

                page_mds: list[str] = []
                failed_ollama: list[tuple[int, int]] = []
                with pymupdf.open(str(path)) as pdf:
                    all_pages = list(pdf)
                    total_p = len(all_pages)
                    target_p = min(total_p, max_pages_ollama)
                    for idx, page in enumerate(all_pages[:target_p], start=1):
                        try:
                            pix = page.get_pixmap(dpi=150)
                            img_b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
                            md = self._strip_outer_markdown_fence(
                                self._ollama_chat(
                                    model_name=vision_model,
                                    prompt=ocr_prompt,
                                    system_instruction=system_instruction,
                                    temperature=0.0,
                                    max_tokens=4096,
                                    images_b64=[img_b64],
                                )
                            )
                            if md:
                                page_mds.append(f"<!-- Trang {idx}-{idx} -->\n{md}")
                            else:
                                failed_ollama.append((idx, idx))
                        except Exception as exc:
                            logger.warning("Ollama Vision OCR lỗi trang %d/%d (%s): %s", idx, total_p, path.name, exc)
                            failed_ollama.append((idx, idx))
                if target_p < total_p:
                    failed_ollama.append((target_p + 1, total_p))
                missing_strs = self._merge_page_ranges(failed_ollama)
                covered = target_p - sum(1 for a, b in failed_ollama if b <= target_p for _ in range(a, b + 1))
                self.last_ocr_report = {
                    "file_name": path.name,
                    "total_pages": total_p,
                    "target_pages": target_p,
                    "covered_pages": max(0, covered),
                    "missing_page_ranges": missing_strs,
                    "failed_batches": [{"range": r, "reason": "ollama_vision_failed_or_truncated"} for r in missing_strs],
                    "truncated_by_max_batches": target_p < total_p,
                    "is_complete": len(missing_strs) == 0,
                    "coverage_ratio": round(max(0, covered) / max(1, total_p), 4),
                    "subdivided_count": 0,
                    "models_used": [vision_model],
                }
                from src.core.telemetry import record_trace_event

                record_trace_event(
                    "pdf_ocr",
                    payload={
                        **self.last_ocr_report,
                        "provider": "ollama",
                        "model": vision_model,
                        "engine": "ollama_vision_pdf_ocr_md",
                        "latency_ms": round((time.perf_counter() - t_ocr_start) * 1000.0, 1),
                        **self.usage_delta(usage_before),
                    },
                )
                return "\n\n".join(page_mds).strip(), "ollama_vision_pdf_ocr_md"
            except Exception as exc:
                logger.warning("Ollama Vision OCR thất bại cho '%s': %s", path.name, exc)
                return "", ""

        try:
            from google.genai import types  # type: ignore
            from pypdf import PdfReader, PdfWriter
        except Exception as exc:
            logger.warning("Thiếu thư viện google-genai/pypdf cho OCR PDF '%s': %s", path.name, exc)
            return "", ""

        try:
            client = self._get_client()
            candidate_models = self.gemini_fallback_models_for_tier("gemini_vision")
            models_used: set[str] = set()
            retries = max(0, int(max_retries_per_batch))
            base_delay = max(0.0, float(retry_base_delay_seconds))
            min_span = max(1, int(min_batch_pages))
            reader = PdfReader(str(path))
            total_pages = len(reader.pages)
            if total_pages == 0:
                self.last_ocr_report = {
                    "file_name": path.name,
                    "total_pages": 0,
                    "target_pages": 0,
                    "covered_pages": 0,
                    "missing_page_ranges": [],
                    "failed_batches": [],
                    "truncated_by_max_batches": False,
                    "is_complete": True,
                    "coverage_ratio": 1.0,
                    "subdivided_count": 0,
                    "models_used": [],
                }
                return "", ""
        except Exception as exc:
            logger.warning("Không thể mở/khởi tạo OCR cho '%s': %s", path.name, exc)
            return "", ""

        def _slice_pdf_bytes(start_idx: int, end_idx: int) -> bytes:
            if start_idx == 0 and end_idx == total_pages and path.stat().st_size <= 12 * 1024 * 1024:
                return path.read_bytes()
            writer = PdfWriter()
            for pg_i in range(start_idx, end_idx):
                writer.add_page(reader.pages[pg_i])
            buf = io.BytesIO()
            writer.write(buf)
            return buf.getvalue()

        def _is_max_tokens_finish(resp: Any) -> bool:
            cands = getattr(resp, "candidates", None) or []
            if not cands:
                return False
            fr = str(getattr(cands[0], "finish_reason", "") or "").upper()
            return "MAX_TOKENS" in fr

        def _call_gemini_pdf_batch(pdf_bytes: bytes, page_label: str) -> tuple[str, bool, str, bool]:
            """Trả về `(markdown_text, was_truncated_max_tokens, error_message, is_quota_or_overload)`."""
            batch_prompt = f"{ocr_prompt}\n\n(Phạm vi đang đọc: {page_label})"
            last_err = ""
            quota_only_failure = False
            primary_model = candidate_models[0] if candidate_models else ""
            for attempt in range(retries + 1):
                saw_retryable = False
                saw_quota_or_overload = False
                saw_non_quota_batch_err = False
                active_models = _select_gemini_models_with_breaker(candidate_models)
                for model_name in active_models:
                    try:
                        self._check_budget()
                        resp = client.models.generate_content(
                            model=model_name,
                            contents=[
                                batch_prompt,
                                types.Part.from_bytes(data=pdf_bytes, mime_type="application/pdf"),
                            ],
                            config=types.GenerateContentConfig(
                                system_instruction=system_instruction or None,
                                temperature=0.0,
                                max_output_tokens=8192,
                            ),
                        )
                        _record_gemini_model_success(model_name)
                        self._record_usage(resp)
                        self.last_provider_used = "gemini"
                        self.last_model_used = model_name
                        self.last_model_fallback_used = bool(primary_model and model_name != primary_model)
                        models_used.add(model_name)
                        txt = self._strip_outer_markdown_fence(getattr(resp, "text", None) or "")
                        truncated = _is_max_tokens_finish(resp)
                        if txt:
                            return txt, truncated, "", False
                        last_err = f"model '{model_name}' trả kết quả OCR rỗng"
                        saw_retryable = True
                        saw_non_quota_batch_err = True
                    except Exception as exc:
                        last_err = f"{model_name}: {str(exc)[:160]}"
                        _record_gemini_model_failure(model_name, exc)
                        if _is_quota_or_overload_error(exc):
                            saw_quota_or_overload = True
                        elif not _is_model_not_found_error(exc):
                            saw_non_quota_batch_err = True
                        if not _is_retryable_gemini_model_error(exc):
                            # Lỗi xác thực 401/403, vượt ngân sách token hoặc 400 -> dừng retry lô hiện tại
                            return "", False, last_err, False
                        saw_retryable = True
                        logger.warning(
                            "OCR PDF '%s' (%s) lỗi tạm thời trên '%s' (lần %d/%d): %s",
                            path.name,
                            page_label,
                            model_name,
                            attempt + 1,
                            retries + 1,
                            str(exc)[:120],
                        )
                quota_only_failure = saw_quota_or_overload and not saw_non_quota_batch_err
                if saw_retryable and attempt < retries and base_delay > 0:
                    time.sleep(base_delay * (2**attempt))
                elif not saw_retryable:
                    break
            return "", False, last_err or "OCR trả về rỗng", quota_only_failure

        collected: list[str] = []
        covered_page_set: set[int] = set()
        failed_ranges: list[tuple[int, int]] = []
        failed_details: list[dict[str, str]] = []
        subdivided_count = 0
        checkpoint_hits = 0
        checkpoint_file: Path | None = None
        cached_batches: dict[str, str] = {}
        if use_checkpoint and not self.is_dry_run:
            try:
                pdf_sha = hashlib.sha256(path.read_bytes()).hexdigest()[:16]
                cp_dir = self.settings.resolved_output_dir / "_ocr_checkpoints"
                cp_dir.mkdir(parents=True, exist_ok=True)
                checkpoint_file = cp_dir / f"{pdf_sha}.json"
                if checkpoint_file.exists():
                    cp_obj = json.loads(checkpoint_file.read_text(encoding="utf-8"))
                    if (
                        isinstance(cp_obj, dict)
                        and int(cp_obj.get("total_pages", -1)) == total_pages
                        and int(cp_obj.get("batch_pages", -1)) == int(batch_pages)
                        and isinstance(cp_obj.get("batches"), dict)
                    ):
                        cached_batches = {
                            str(k): str(v)
                            for k, v in cp_obj["batches"].items()
                            if isinstance(k, str) and isinstance(v, str) and v.strip()
                        }
            except Exception as cp_exc:
                logger.debug("Bỏ qua đọc checkpoint OCR '%s': %s", path.name, cp_exc)
                checkpoint_file = None
                cached_batches = {}

        def _persist_ocr_checkpoint() -> None:
            if checkpoint_file is None:
                return
            try:
                payload_cp = {
                    "file_name": path.name,
                    "total_pages": total_pages,
                    "batch_pages": int(batch_pages),
                    "batches": cached_batches,
                }
                tmp_cp = checkpoint_file.with_suffix(".tmp")
                tmp_cp.write_text(json.dumps(payload_cp, ensure_ascii=False), encoding="utf-8")
                os.replace(tmp_cp, checkpoint_file)
            except Exception as cp_w_exc:
                logger.debug("Bỏ qua lưu checkpoint OCR '%s': %s", path.name, cp_w_exc)

        def _ocr_page_range(start_idx: int, end_idx: int) -> None:
            nonlocal subdivided_count, checkpoint_hits
            span = end_idx - start_idx
            if span <= 0:
                return
            p_start, p_end = start_idx + 1, end_idx
            range_key = f"{p_start}-{p_end}"
            if range_key in cached_batches:
                tag = f"<!-- Trang {p_start}-{p_end} -->"
                collected.append(f"{tag}\n{cached_batches[range_key]}")
                covered_page_set.update(range(p_start, p_end + 1))
                checkpoint_hits += 1
                return
            label = f"Trang {p_start}–{p_end}/{total_pages}"
            try:
                slice_bytes = _slice_pdf_bytes(start_idx, end_idx)
            except Exception as exc:
                if span > min_span:
                    mid = start_idx + (span // 2)
                    subdivided_count += 1
                    _ocr_page_range(start_idx, mid)
                    _ocr_page_range(mid, end_idx)
                    return
                reason = f"Lỗi cắt trang PDF: {str(exc)[:140]}"
                logger.warning("OCR PDF '%s' rớt %s — %s", path.name, label, reason)
                failed_ranges.append((p_start, p_end))
                failed_details.append({"range": f"{p_start}-{p_end}", "reason": reason})
                return

            # Nếu cụm trang nặng > 15 MB -> tự chia đôi trước khi gọi API (giới hạn inline payload 20 MB)
            if len(slice_bytes) > 15 * 1024 * 1024 and span > min_span:
                mid = start_idx + (span // 2)
                subdivided_count += 1
                logger.info("OCR PDF '%s' (%s) nặng %.1f MB -> tự chia đôi.", path.name, label, len(slice_bytes) / (1024 * 1024))
                _ocr_page_range(start_idx, mid)
                _ocr_page_range(mid, end_idx)
                return

            md, was_truncated, err, is_quota_or_overload = _call_gemini_pdf_batch(slice_bytes, label)
            if md and (not was_truncated or span <= min_span):
                tag = f"<!-- Trang {p_start}-{p_end} -->"
                collected.append(f"{tag}\n{md}")
                covered_page_set.update(range(p_start, p_end + 1))
                if use_checkpoint and not was_truncated:
                    cached_batches[range_key] = md
                    _persist_ocr_checkpoint()
                if was_truncated:
                    logger.warning("OCR PDF '%s' (%s) chạm giới hạn MAX_TOKENS ở mức nhỏ nhất (%d trang).", path.name, label, span)
                return

            # Chỉ chia đôi batch (8 -> 4 -> 2 -> 1) cho lỗi kích thước/timeout/400/parse/rỗng/MAX_TOKENS;
            # KHÔNG chia đôi khi gặp 401/403, vượt ngân sách token hoặc lỗi quota/quá tải tạm thời (429/503)!
            is_auth_or_budget = any(
                k in err.lower() for k in ("401", "403", "api_key_invalid", "permission_denied", "ngân sách token")
            )
            skip_subdivide_quota = (not was_truncated) and is_quota_or_overload
            if span > min_span and not is_auth_or_budget and not skip_subdivide_quota:
                mid = start_idx + (span // 2)
                subdivided_count += 1
                why = "chạm MAX_TOKENS" if was_truncated else (err or "rỗng")
                logger.warning("OCR PDF '%s' (%s) chưa trọn vẹn (%s) -> tự chia đôi %d-%d và %d-%d.", path.name, label, why[:90], p_start, mid, mid + 1, p_end)
                _ocr_page_range(start_idx, mid)
                _ocr_page_range(mid, end_idx)
                return
            if skip_subdivide_quota and span > min_span:
                logger.warning(
                    "OCR PDF '%s' (%s) gặp lỗi quota/quá tải (429/503) — không chia đôi lô %d trang để tránh nhân áp lực quota.",
                    path.name,
                    label,
                    span,
                )

            # Nếu chạm MAX_TOKENS ở leaf nhưng vẫn có text -> giữ text (đã xử lý trên); tới đây là thất bại thật
            reason = err or "OCR trả về rỗng sau khi thử lại"
            logger.warning("OCR PDF '%s' RỚT %s: %s", path.name, label, reason)
            failed_ranges.append((p_start, p_end))
            failed_details.append({"range": f"{p_start}-{p_end}", "reason": reason})

        step = max(1, int(batch_pages))
        max_target_pages = min(total_pages, step * max(1, int(max_batches)))
        truncated_by_max_batches = max_target_pages < total_pages

        for b_num, start in enumerate(range(0, max_target_pages, step)):
            end = min(max_target_pages, start + step)
            _ocr_page_range(start, end)
            if inter_batch_delay_seconds > 0 and end < max_target_pages:
                time.sleep(float(inter_batch_delay_seconds))
            _ = b_num

        if truncated_by_max_batches:
            failed_ranges.append((max_target_pages + 1, total_pages))
            failed_details.append(
                {
                    "range": f"{max_target_pages + 1}-{total_pages}",
                    "reason": f"Vượt quá giới hạn max_batches={max_batches} (tối đa {max_target_pages}/{total_pages} trang).",
                }
            )
            logger.warning(
                "OCR PDF '%s' dừng ở trang %d/%d do chạm max_batches=%d.",
                path.name,
                max_target_pages,
                total_pages,
                max_batches,
            )

        missing_merged = self._merge_page_ranges(failed_ranges)
        is_complete = len(missing_merged) == 0
        if is_complete and checkpoint_file is not None and checkpoint_file.exists():
            try:
                checkpoint_file.unlink()
            except Exception as rm_cp_exc:
                logger.debug("Bỏ qua xóa checkpoint OCR '%s': %s", path.name, rm_cp_exc)
        self.last_ocr_report = {
            "file_name": path.name,
            "total_pages": total_pages,
            "target_pages": max_target_pages,
            "covered_pages": len(covered_page_set),
            "missing_page_ranges": missing_merged,
            "failed_batches": failed_details,
            "truncated_by_max_batches": truncated_by_max_batches,
            "is_complete": is_complete,
            "coverage_ratio": round(len(covered_page_set) / max(1, total_pages), 4),
            "subdivided_count": subdivided_count,
            "checkpoint_hits": checkpoint_hits,
            "models_used": sorted(models_used),
        }
        from src.core.telemetry import record_trace_event

        sorted_models = sorted(models_used)
        record_trace_event(
            "pdf_ocr",
            payload={
                "file_name": path.name,
                "provider": "gemini",
                "model": sorted_models[0] if sorted_models else self.resolve_model_name("gemini_vision"),
                "engine": "gemini_native_pdf_ocr_md",
                "total_pages": total_pages,
                "covered_pages": len(covered_page_set),
                "missing_page_ranges": missing_merged,
                "is_complete": is_complete,
                "coverage_ratio": self.last_ocr_report["coverage_ratio"],
                "subdivided_count": subdivided_count,
                "checkpoint_hits": checkpoint_hits,
                "models_used": sorted_models,
                "latency_ms": round((time.perf_counter() - t_ocr_start) * 1000.0, 1),
                **self.usage_delta(usage_before),
            },
        )

        if fail_on_incomplete and not is_complete:
            raise RuntimeError(
                f"OCR PDF '{path.name}' chưa đầy đủ ({len(covered_page_set)}/{total_pages} trang; "
                f"thiếu: {', '.join(missing_merged)})."
            )

        final_md = "\n\n".join(collected).strip()
        return final_md, ("gemini_native_pdf_ocr_md" if final_md else "")

    def transcribe_audio_bytes(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/ogg",
    ) -> str:
        """Phiên âm ghi âm tiếng Việt (Voice-to-Action) bằng Gemini Audio (tự nâng cấp sang Gemini nếu đang dùng Ollama và có GEMINI_API_KEY)."""
        if not audio_bytes:
            return ""
        if self.settings.dry_run:
            return "[DRY-RUN:voice] Nội dung phiên âm thử nghiệm từ ghi âm giọng nói."

        # Tận dụng Gemini Audio (0 tốn dung lượng ổ đĩa cho Whisper local!)
        if not self.settings.has_valid_gemini_api_key:
            return ""
        try:
            from google.genai import types  # type: ignore

            gemini_router = self if not self.is_ollama else GeminiRouter(provider_override="gemini")
            client = gemini_router._get_client()
            for model_name in _select_gemini_models_with_breaker(gemini_router.gemini_fallback_models_for_tier("gemini_flash")):
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=[
                            "Hãy phiên âm chính xác nguyên văn đoạn ghi âm này sang tiếng Việt chuẩn TCVN 6909:2001. Chỉ trả về phần lời nói, không thêm bình luận.",
                            types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                        ],
                        config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=1024),
                    )
                    _record_gemini_model_success(model_name)
                    gemini_router._record_usage(resp)
                    return (resp.text or "").strip()
                except Exception as exc:
                    _record_gemini_model_failure(model_name, exc)
                    if not _is_retryable_gemini_model_error(exc):
                        logger.warning("Gemini Audio lỗi không thể fallback (%s): %s", model_name, exc)
                        break
                    logger.warning("Gemini Audio lỗi trên '%s', thử model kế tiếp: %s", model_name, str(exc)[:120])
                    continue
        except Exception as exc:
            logger.warning("Phiên âm Gemini Audio thất bại: %s", exc)
        return ""

    def _embed_local_batch_recursive(
        self,
        client: Any,
        endpoint: str,
        model_name: str,
        batch: list[str],
        *,
        is_llama_cpp: bool,
        keep_alive: str,
    ) -> list[list[float]]:
        """Gọi local embedding cho 1 sub-batch; nếu timeout/lỗi và `len(batch) > 1` tự chia đôi (`16->8->4->2->1`)."""
        payload: dict[str, Any] = {"model": model_name, "input": batch}
        if not is_llama_cpp:
            payload["keep_alive"] = keep_alive
        try:
            resp = client.post(endpoint, json=payload)
            resp.raise_for_status()
            data = resp.json()
            if is_llama_cpp:
                rows = data.get("data") or []
                if isinstance(rows, list) and len(rows) == len(batch):
                    return [[float(x) for x in r["embedding"]] for r in rows]
                raise ValueError(f"llama_cpp embed trả {len(rows)}/{len(batch)} vector")
            embeddings = data.get("embeddings")
            if isinstance(embeddings, list) and len(embeddings) == len(batch):
                return [[float(x) for x in vec] for vec in embeddings]
            raise ValueError(f"Ollama embed trả {len(embeddings or [])}/{len(batch)} vector")
        except Exception as exc:
            if len(batch) > 1:
                mid = max(1, len(batch) // 2)
                logger.warning(
                    "Local embedding sub-batch %d chunks lỗi (%s) — tự chia đôi (%d + %d).",
                    len(batch),
                    exc,
                    mid,
                    len(batch) - mid,
                )
                left = self._embed_local_batch_recursive(
                    client, endpoint, model_name, batch[:mid], is_llama_cpp=is_llama_cpp, keep_alive=keep_alive
                )
                right = self._embed_local_batch_recursive(
                    client, endpoint, model_name, batch[mid:], is_llama_cpp=is_llama_cpp, keep_alive=keep_alive
                )
                return left + right
            raise

    def _embed_texts_local(
        self,
        texts: list[str],
        *,
        batch_size: int | None = None,
    ) -> list[list[float]] | None:
        """Tạo vector embedding cục bộ qua Ollama (`bge-m3`, 1024d) hoặc llama.cpp; trả `None` nếu lỗi."""
        bsize = max(1, int(batch_size or 16))
        is_lc = self._local_backend_is_llama_cpp()
        model_name = self.settings.ollama_model_embedding
        try:
            if is_lc:
                endpoint = f"{self.settings.llama_cpp_base_url.rstrip('/')}/v1/embeddings"
                tag = f"llama_cpp:{model_name}"
            else:
                endpoint = f"{self.settings.ollama_base_url.rstrip('/')}/api/embed"
                tag = f"ollama:{model_name}"
            all_vecs: list[list[float]] = []
            with httpx.Client(timeout=120.0) as client:
                for start in range(0, len(texts), bsize):
                    sub = texts[start : start + bsize]
                    all_vecs.extend(
                        self._embed_local_batch_recursive(
                            client,
                            endpoint,
                            model_name,
                            sub,
                            is_llama_cpp=is_lc,
                            keep_alive=self.settings.effective_keep_alive,
                        )
                    )
            if len(all_vecs) == len(texts):
                self.last_embedding_model_used = tag
                return all_vecs
        except Exception as exc:
            logger.warning("Local embedding (%s) thất bại: %s", model_name, exc)
        return None

    def embed_texts(
        self,
        texts: list[str],
        dimensions: int = 256,
        *,
        batch_size: int | None = None,
    ) -> list[list[float]]:
        """Tạo vector embedding bằng Ollama Local (`bge-m3`), llama.cpp, Gemini Embedding API, hoặc fallback hash.

        Hỗ trợ tách riêng `EMBEDDING_PROVIDER=ollama|gemini|auto` để giữ đồng nhất chiều `1024d` `ollama:bge-m3`
        ngay cả khi `LLM_PROVIDER=gemini`. Tự động chia sub-batch (`16` local kèm tự chia đôi `16->8->4->2->1`;
        `64` Gemini Cloud) để tránh timeout trên tài liệu dài (`> 200` chunks).
        """
        if not texts:
            return []

        if self.is_dry_run:
            self.last_embedding_model_used = f"hash_fallback_{dimensions}"
            return [self._deterministic_hash_embedding(t, dim=dimensions) for t in texts]

        emb_provider = self.effective_embedding_provider()
        if emb_provider == "ollama":
            local_vecs = self._embed_texts_local(texts, batch_size=batch_size)
            if local_vecs is not None:
                return local_vecs
            logger.warning("Local embedding không khả dụng — dùng hash_fallback_%d.", dimensions)
            self.last_embedding_model_used = f"hash_fallback_{dimensions}"
            return [self._deterministic_hash_embedding(t, dim=dimensions) for t in texts]

        gbsize = max(1, min(100, int(batch_size or 64)))
        try:
            client = self._get_client()
            model_name = normalize_gemini_model_id(self.settings.gemini_model_embedding)
            all_vecs: list[list[float]] = []
            for start in range(0, len(texts), gbsize):
                sub = texts[start : start + gbsize]
                result = client.models.embed_content(model=model_name, contents=sub)
                embeddings = getattr(result, "embeddings", None)
                if not embeddings or len(embeddings) != len(sub):
                    raise ValueError(f"Gemini embed trả {len(embeddings or [])}/{len(sub)} vector")
                all_vecs.extend(list(e.values) for e in embeddings)
            if len(all_vecs) == len(texts):
                self.last_embedding_model_used = f"gemini:{model_name}"
                return all_vecs
        except Exception as exc:
            logger.warning("Gemini embedding thất bại (%s) — dùng hash_fallback_%d.", exc, dimensions)
        self.last_embedding_model_used = f"hash_fallback_{dimensions}"
        return [self._deterministic_hash_embedding(t, dim=dimensions) for t in texts]

    @staticmethod
    def _deterministic_hash_embedding(text: str, dim: int = 256) -> list[float]:
        """Vector ngữ nghĩa cơ sở dựa trên n-gram tiếng Việt (dùng cho local/offline fallback)."""
        vec = [0.0] * dim
        normalized = " ".join(text.lower().split())
        tokens = normalized.split(" ")
        grams = list(tokens) + [f"{tokens[i]}_{tokens[i+1]}" for i in range(len(tokens) - 1)]
        for token in grams:
            if not token:
                continue
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "little") % dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign
        norm = math.sqrt(sum(v * v for v in vec)) or 1.0
        return [v / norm for v in vec]


_DEFAULT_ROUTER: GeminiRouter | None = None
_CHAT_ROUTER: GeminiRouter | None = None


def get_gemini_router() -> GeminiRouter:
    global _DEFAULT_ROUTER
    if _DEFAULT_ROUTER is None:
        _DEFAULT_ROUTER = GeminiRouter()
    return _DEFAULT_ROUTER


def get_chat_router() -> GeminiRouter:
    """Router dành riêng cho hội thoại (Web Chat & Telegram).
    Hỗ trợ Phương án A (Hybrid): CHAT_LLM_PROVIDER=gemini dùng tri thức chung Gemini trong khi tác vụ nền vẫn giữ Ollama Local."""
    global _CHAT_ROUTER
    settings = get_settings()
    chat_provider = settings.effective_chat_llm_provider
    if chat_provider == settings.effective_llm_provider:
        return get_gemini_router()
    if _CHAT_ROUTER is None or _CHAT_ROUTER.provider != chat_provider:
        _CHAT_ROUTER = GeminiRouter(provider_override=chat_provider)
    return _CHAT_ROUTER


def reset_gemini_router() -> None:
    """Đặt lại singleton router, Circuit Breaker & cache HardwareProfiler (hữu ích cho kiểm thử hoặc khi đổi provider runtime)."""
    global _DEFAULT_ROUTER, _CHAT_ROUTER
    _DEFAULT_ROUTER = None
    _CHAT_ROUTER = None
    reset_model_circuit_breaker()
    with _OLLAMA_PROBE_LOCK:
        _OLLAMA_PROBE_CACHE.clear()
    get_settings.cache_clear()
    from src.core.hardware_profiler import get_cached_hardware_profile

    get_cached_hardware_profile.cache_clear()
