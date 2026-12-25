"""Unified LLM & Vision Bridge for the ISO Sales Multi-Agent domain.

Hỗ trợ chuỗi fallback tự động **ChatGPT (OpenAI REST qua `httpx`, 0 SDK nặng) → Gemini → Ollama**:
- `mock`: deterministic offline mode (`ISO_AGENT_DRY_RUN=true` hoặc `SALES_LLM_PROVIDER=mock`).
- `openai`: gọi trực tiếp OpenAI Chat Completions REST API qua `httpx` (`OPENAI_API_KEY`, `OPENAI_MODEL`);
  nếu lỗi 401/429/5xx/mạng/parse JSON -> tự động fallback sang Gemini -> Ollama.
- `gemini`: gọi qua platform `GeminiRouter` (`Circuit Breaker`, `token_budget_scope`, Vision via `attachments`);
  nếu lỗi -> tự động fallback sang OpenAI (nếu có key) hoặc Ollama.
- `ollama`: gọi qua platform `GeminiRouter` local Ollama / llama-server backend.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import unicodedata
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel

from src.core.llm_router import GeminiRouter, _extract_json_payload, get_gemini_router
from src.core.settings import PlatformSettings, get_settings, load_yaml_config

logger = logging.getLogger("iso_agent.sales_llm_bridge")
T = TypeVar("T", bound=BaseModel)

OPENAI_CHAT_COMPLETIONS_URL = "https://api.openai.com/v1/chat/completions"


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", (text or "").strip())


def _strip_json_fences(raw: str) -> str:
    txt = _nfc(raw)
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt, flags=re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return txt


class SalesLLMBridge:
    """Provider-agnostic LLM & Multimodal Vision bridge (`ChatGPT -> Gemini -> Ollama`) for Sales agents."""

    def __init__(
        self,
        router: Any = None,
        *,
        provider_override: str | None = None,
        settings: PlatformSettings | None = None,
    ) -> None:
        self._custom_settings = settings is not None
        self._settings = settings or get_settings()
        self._provider_override = provider_override.strip().lower() if provider_override else None
        self._injected_router = router
        self._gemini_router: GeminiRouter | None = router if isinstance(router, GeminiRouter) else None
        self._openai_http_ready: bool = False

        self.last_provider_used: str = ""
        self.last_model_used: str = ""
        self.last_model_fallback_used: bool = False

        self._provider = self._resolve_provider()
        if self._provider == "openai":
            self._init_openai_or_fallback()

    def _has_local_ollama(self) -> bool:
        base = (
            self._settings.llama_cpp_base_url
            if self._settings.effective_local_backend == "llama_cpp"
            else self._settings.ollama_base_url
        )
        return bool((base or "").strip())

    def _resolve_provider(self) -> str:
        # Custom non-GeminiRouter test stub injected explicitly
        if (
            self._injected_router is not None
            and not isinstance(self._injected_router, GeminiRouter)
            and self._provider_override is None
        ):
            return str(getattr(self._injected_router, "provider", "custom")).lower()

        if self._settings.dry_run:
            return "mock"

        raw = self._provider_override
        if raw:
            if raw in ("mock", "dry_run", "offline"):
                return "mock"
            if raw in ("openai", "gpt", "chatgpt", "openai_gemini"):
                if self._settings.has_valid_openai_api_key:
                    return "openai"
                if self._settings.has_valid_gemini_api_key:
                    return "gemini"
                return "ollama" if self._has_local_ollama() else "mock"
            if raw in ("gemini", "cloud", "google"):
                if self._settings.has_valid_gemini_api_key:
                    return "gemini"
                if self._settings.has_valid_openai_api_key:
                    return "openai"
                return "ollama" if self._has_local_ollama() else "mock"
            if raw in ("ollama", "local", "local_ollama", "llama_cpp", "llama-server"):
                return "ollama" if self._has_local_ollama() else "mock"
            if raw != "auto":
                return "mock"

        return self._settings.effective_sales_llm_provider

    def _init_openai_or_fallback(self) -> None:
        if not self._settings.has_valid_openai_api_key:
            logger.warning("OPENAI_API_KEY chưa hợp lệ — SalesLLMBridge chuyển fallback sang Gemini/Ollama.")
            self._provider = (
                "gemini"
                if self._settings.has_valid_gemini_api_key
                else ("ollama" if self._has_local_ollama() else "mock")
            )
            self._openai_http_ready = False
            return
        # Gọi trực tiếp OpenAI REST API qua `httpx` (không cần cài SDK `openai` nặng)
        self._openai_http_ready = True

    def _get_router(self, target_override: str | None = None) -> GeminiRouter:
        target = target_override or ("ollama" if self._provider == "ollama" else "gemini")
        if self._gemini_router is not None and self._gemini_router.provider == target:
            return self._gemini_router
        if self._provider_override is None and not self._custom_settings and target_override is None:
            default_r = get_gemini_router()
            if default_r.provider == target:
                self._gemini_router = default_r
                return default_r
        r = GeminiRouter(provider_override=target)
        if self._custom_settings:
            r.settings = self._settings
        if target_override is None:
            self._gemini_router = r
        return r

    @property
    def provider(self) -> str:
        return self._provider

    @property
    def is_dry_run(self) -> bool:
        if self._provider == "mock":
            return True
        if self._injected_router is not None and not isinstance(self._injected_router, GeminiRouter):
            return bool(getattr(self._injected_router, "is_dry_run", False))
        if self._provider == "openai":
            return not (self._openai_http_ready or self._settings.has_valid_gemini_api_key or self._has_local_ollama())
        if self._provider in ("gemini", "ollama"):
            return self._get_router().is_dry_run
        return True

    @property
    def is_live_llm(self) -> bool:
        return not self.is_dry_run

    def summary(self) -> dict[str, str]:
        if self._provider == "openai":
            return {
                "provider": "openai",
                "deep_reasoning": self._settings.openai_model or "gpt-4o-mini",
                "fast_extraction": self._settings.openai_model or "gpt-4o-mini",
                "multimodal_vision": self._settings.openai_vision_model or self._settings.openai_model or "gpt-4o-mini",
                "fallback_chain": "openai -> gemini -> ollama",
            }
        if self._provider == "mock":
            return {
                "provider": "mock",
                "deep_reasoning": "mock-deterministic",
                "fast_extraction": "mock-deterministic",
                "multimodal_vision": "mock-deterministic",
                "fallback_chain": "mock",
            }
        if self._provider == "ollama":
            r = self._get_router()
            return {
                "provider": "ollama",
                "deep_reasoning": r.resolve_model_name("gemini_pro"),
                "fast_extraction": r.resolve_model_name("gemini_flash"),
                "multimodal_vision": r.resolve_model_name("gemini_vision"),
                "fallback_chain": "ollama",
            }
        cfg = load_yaml_config("models.yaml")
        tiers = cfg.get("tiers") or {}
        return {
            "provider": self._provider,
            "deep_reasoning": str((tiers.get("sales_deep_reasoning") or {}).get("default_model", self._settings.gemini_model_pro)),
            "fast_extraction": str((tiers.get("sales_fast_extraction") or {}).get("default_model", self._settings.gemini_model_flash)),
            "multimodal_vision": str((tiers.get("sales_multimodal_vision") or {}).get("default_model", self._settings.gemini_model_flash)),
            "fallback_chain": "gemini -> openai -> ollama",
        }

    def _openai_chat_completions_call(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        temperature: float,
        max_tokens: int | None = None,
        json_mode: bool = False,
        timeout_s: float = 45.0,
    ) -> str:
        api_key = (self._settings.openai_api_key or "").strip()
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY trống.")
        payload: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": temperature,
        }
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        if json_mode:
            payload["response_format"] = {"type": "json_object"}
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=timeout_s) as client:
            resp = client.post(OPENAI_CHAT_COMPLETIONS_URL, headers=headers, json=payload)
        if resp.status_code >= 400:
            raise RuntimeError(f"OpenAI HTTP {resp.status_code}: {resp.text[:240]}")
        data = resp.json()
        choices = data.get("choices") or []
        if not choices:
            raise RuntimeError("OpenAI không trả về lựa chọn (choices rỗng).")
        msg = choices[0].get("message") or {}
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
        return _nfc(str(content))

    def _openai_generate_text(
        self,
        prompt: str,
        *,
        system_instruction: str,
        temperature: float | None,
        max_tokens: int | None,
    ) -> str:
        model = self._settings.openai_model or "gpt-4o-mini"
        temp = 0.2 if temperature is None else float(temperature)
        msgs: list[dict[str, Any]] = []
        if system_instruction.strip():
            msgs.append({"role": "system", "content": system_instruction})
        msgs.append({"role": "user", "content": prompt})
        txt = self._openai_chat_completions_call(
            model=model,
            messages=msgs,
            temperature=temp,
            max_tokens=max_tokens or 2048,
            json_mode=False,
        )
        self.last_provider_used = "openai"
        self.last_model_used = model
        self.last_model_fallback_used = False
        return txt

    def _openai_generate_structured(
        self,
        *,
        prompt: str,
        response_schema: type[T],
        system_instruction: str,
        tier: str,
        attachments: list[tuple[bytes, str]] | None,
    ) -> T:
        is_vision = bool(attachments) or ("vision" in (tier or "").lower())
        model = (self._settings.openai_vision_model or self._settings.openai_model) if is_vision else self._settings.openai_model
        model = model or "gpt-4o-mini"

        schema_json = json.dumps(response_schema.model_json_schema(), ensure_ascii=False)
        json_prompt = (
            f"{prompt}\n\n"
            f"Bắt buộc trả về DUY NHẤT JSON hợp lệ khớp đúng lược đồ JSON Schema sau "
            f"(không bọc giải thích ngoài JSON):\n{schema_json}"
        )
        sys_text = (system_instruction or "").strip()
        if sys_text:
            sys_text += "\nLuôn trả về một đối tượng JSON hợp lệ bằng tiếng Việt chuẩn Unicode NFC."
        else:
            sys_text = "Luôn trả về một đối tượng JSON hợp lệ bằng tiếng Việt chuẩn Unicode NFC."

        msgs: list[dict[str, Any]] = [{"role": "system", "content": sys_text}]
        if attachments:
            parts: list[dict[str, Any]] = [{"type": "text", "text": json_prompt}]
            has_usable_part = False
            for raw_bytes, mime_type in attachments:
                if mime_type.startswith("image/"):
                    b64 = base64.b64encode(raw_bytes).decode("ascii")
                    parts.append({"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}})
                    has_usable_part = True
            if not has_usable_part:
                raise RuntimeError("OpenAI REST chat/completions chỉ nhận ảnh image/* trực tiếp — chuyển Gemini xử lý PDF.")
            msgs.append({"role": "user", "content": parts})
        else:
            msgs.append({"role": "user", "content": json_prompt})

        raw_txt = self._openai_chat_completions_call(
            model=model,
            messages=msgs,
            temperature=0.0 if attachments else 0.1,
            max_tokens=3072,
            json_mode=True,
        )
        cleaned = _extract_json_payload(_strip_json_fences(raw_txt))
        self.last_provider_used = "openai"
        self.last_model_used = model
        self.last_model_fallback_used = False
        return response_schema.model_validate_json(cleaned)

    def _fallback_chain(self) -> list[str]:
        """Xác định thứ tự provider dự phòng khi provider chính lỗi."""
        chain: list[str] = []
        if self._provider == "openai":
            if self._settings.has_valid_gemini_api_key:
                chain.append("gemini")
            if self._has_local_ollama():
                chain.append("ollama")
        elif self._provider == "gemini":
            if self._settings.has_valid_openai_api_key:
                chain.append("openai")
            if self._has_local_ollama():
                chain.append("ollama")
        return chain

    def generate_text(
        self,
        prompt: str,
        *,
        system_instruction: str = "",
        tier: str = "sales_fast_extraction",
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> str:
        if self.is_dry_run:
            self.last_provider_used = "mock"
            self.last_model_used = "mock-deterministic"
            self.last_model_fallback_used = False
            return f"[DRY-RUN:{tier}] {prompt[:240]}"

        if self._injected_router is not None and not isinstance(self._injected_router, GeminiRouter):
            out = self._injected_router.generate_text(
                prompt,
                system_instruction=system_instruction,
                tier=tier,
                temperature=temperature,
                max_tokens=max_tokens,
            )
            self.last_provider_used = self._provider
            self.last_model_used = str(getattr(self._injected_router, "last_model_used", ""))
            return _nfc(str(out or ""))

        attempts = [self._provider, *self._fallback_chain()]
        last_exc: Exception | None = None
        for idx, prov in enumerate(attempts):
            try:
                if prov == "openai":
                    out = self._openai_generate_text(
                        prompt,
                        system_instruction=system_instruction,
                        temperature=temperature,
                        max_tokens=max_tokens,
                    )
                else:
                    router = self._get_router(target_override=prov if idx > 0 else None)
                    out = _nfc(
                        router.generate_text(
                            prompt,
                            system_instruction=system_instruction,
                            tier=tier,
                            temperature=temperature,
                            max_tokens=max_tokens,
                        )
                    )
                    self.last_provider_used = router.last_provider_used or prov
                    self.last_model_used = router.last_model_used
                self.last_model_fallback_used = idx > 0
                if idx > 0:
                    logger.info("SalesLLMBridge fallback thành công: %s -> %s (%s)", self._provider, self.last_provider_used, self.last_model_used)
                return out
            except Exception as exc:
                last_exc = exc
                logger.warning("SalesLLMBridge generate_text lỗi tại '%s': %s", prov, exc)
        if last_exc is not None:
            raise last_exc
        raise RuntimeError("Không có LLM provider khả dụng cho SalesLLMBridge.")

    def generate_structured(
        self,
        prompt: str,
        response_schema: type[T],
        *,
        system_instruction: str = "",
        tier: str = "sales_deep_reasoning",
        attachments: list[tuple[bytes, str]] | None = None,
    ) -> T | None:
        if self.is_dry_run:
            self.last_provider_used = "mock"
            self.last_model_used = "mock-deterministic"
            self.last_model_fallback_used = False
            return None

        if self._injected_router is not None and not isinstance(self._injected_router, GeminiRouter):
            res = self._injected_router.generate_structured(
                prompt,
                response_schema=response_schema,
                system_instruction=system_instruction,
                tier=tier,
                attachments=attachments,
            )
            self.last_provider_used = self._provider
            self.last_model_used = str(getattr(self._injected_router, "last_model_used", ""))
            return res

        attempts = [self._provider, *self._fallback_chain()]
        last_exc: Exception | None = None
        for idx, prov in enumerate(attempts):
            try:
                if prov == "openai":
                    res = self._openai_generate_structured(
                        prompt=prompt,
                        response_schema=response_schema,
                        system_instruction=system_instruction,
                        tier=tier,
                        attachments=attachments,
                    )
                else:
                    router = self._get_router(target_override=prov if idx > 0 else None)
                    res = router.generate_structured(
                        prompt,
                        response_schema=response_schema,
                        system_instruction=system_instruction,
                        tier=tier,
                        attachments=attachments,
                    )
                    if res is None:
                        raise RuntimeError(f"Provider '{prov}' trả về None cho structured output.")
                    self.last_provider_used = router.last_provider_used or prov
                    self.last_model_used = router.last_model_used
                self.last_model_fallback_used = idx > 0
                if idx > 0:
                    logger.info("SalesLLMBridge fallback structured thành công: %s -> %s (%s)", self._provider, self.last_provider_used, self.last_model_used)
                return res
            except Exception as exc:
                last_exc = exc
                logger.warning("SalesLLMBridge generate_structured lỗi tại '%s': %s", prov, exc)
        if last_exc is not None:
            raise last_exc
        return None

    def extract_from_document(
        self,
        file_bytes: bytes,
        mime_type: str,
        filename: str,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
    ) -> T | None:
        return self.generate_structured(
            prompt=f"Tệp đính kèm: {filename}\n\n{user_prompt}",
            response_schema=response_model,
            system_instruction=system_prompt,
            tier="sales_multimodal_vision",
            attachments=[(file_bytes, mime_type)],
        )


def get_sales_llm_bridge(
    *,
    router: Any = None,
    provider_override: str | None = None,
) -> SalesLLMBridge:
    if isinstance(router, SalesLLMBridge) and provider_override is None:
        return router
    return SalesLLMBridge(router=router, provider_override=provider_override)
