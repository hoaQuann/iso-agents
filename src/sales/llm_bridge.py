"""Unified LLM & Vision Bridge for the ISO Sales Multi-Agent domain.

Supports:
- `mock`: deterministic offline mode (`ISO_AGENT_DRY_RUN=true` or `SALES_LLM_PROVIDER=mock` or missing keys).
- `gemini`: delegates to platform `GeminiRouter` (`Circuit Breaker`, `token_budget_scope`, Vision via `attachments`).
- `ollama`: delegates to platform `GeminiRouter` local Ollama / llama-server backend.
- `openai`: optional lazy-imported `openai` SDK (`OPENAI_API_KEY`, Responses API structured output + Vision OCR).
"""

from __future__ import annotations

import base64
import json
import logging
import re
import unicodedata
from typing import Any, TypeVar

from pydantic import BaseModel

from src.core.llm_router import GeminiRouter, _extract_json_payload, get_gemini_router
from src.core.settings import PlatformSettings, get_settings, load_yaml_config

logger = logging.getLogger("iso_agent.sales_llm_bridge")
T = TypeVar("T", bound=BaseModel)


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", (text or "").strip())


def _strip_json_fences(raw: str) -> str:
    txt = _nfc(raw)
    m = re.search(r"```(?:json)?\s*([\s\S]*?)```", txt, flags=re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return txt


class SalesLLMBridge:
    """Provider-agnostic LLM & Multimodal Vision bridge for Sales agents."""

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
        self._openai_client: Any | None = None

        self.last_provider_used: str = ""
        self.last_model_used: str = ""
        self.last_model_fallback_used: bool = False

        self._provider = self._resolve_provider()
        if self._provider == "openai":
            self._init_openai_or_fallback()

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
            if raw in ("openai", "gpt"):
                return "openai" if self._settings.has_valid_openai_api_key else "mock"
            if raw in ("gemini", "cloud", "google"):
                return "gemini" if self._settings.has_valid_gemini_api_key else "mock"
            if raw in ("ollama", "local", "local_ollama", "llama_cpp", "llama-server"):
                base = (
                    self._settings.llama_cpp_base_url
                    if self._settings.effective_local_backend == "llama_cpp"
                    else self._settings.ollama_base_url
                )
                return "ollama" if bool((base or "").strip()) else "mock"
            return "mock"

        return self._settings.effective_sales_llm_provider

    def _init_openai_or_fallback(self) -> None:
        if not self._settings.has_valid_openai_api_key:
            logger.warning("OPENAI_API_KEY chưa hợp lệ — SalesLLMBridge hạ cánh về mock.")
            self._provider = "mock"
            return
        try:
            from openai import OpenAI  # type: ignore[import-not-found]
        except ImportError:
            logger.warning("Chưa cài optional package `openai` — SalesLLMBridge hạ cánh về mock.")
            self._provider = "mock"
            return
        try:
            self._openai_client = OpenAI(api_key=self._settings.openai_api_key.strip())
        except Exception as exc:
            logger.warning("Không khởi tạo được OpenAI client (%s) — SalesLLMBridge hạ cánh về mock.", exc)
            self._provider = "mock"
            self._openai_client = None

    def _get_router(self) -> GeminiRouter:
        target = "ollama" if self._provider == "ollama" else "gemini"
        if self._gemini_router is not None and self._gemini_router.provider == target:
            return self._gemini_router
        if self._provider_override is None and not self._custom_settings:
            default_r = get_gemini_router()
            if default_r.provider == target:
                self._gemini_router = default_r
                return default_r
        r = GeminiRouter(provider_override=target)
        if self._custom_settings:
            r.settings = self._settings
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
        if self._provider in ("gemini", "ollama"):
            return self._get_router().is_dry_run
        if self._provider == "openai":
            return self._openai_client is None
        return True

    @property
    def is_live_llm(self) -> bool:
        return not self.is_dry_run

    def summary(self) -> dict[str, str]:
        if self._provider == "openai":
            return {
                "provider": "openai",
                "deep_reasoning": self._settings.openai_model,
                "fast_extraction": self._settings.openai_model,
                "multimodal_vision": self._settings.openai_vision_model or self._settings.openai_model,
            }
        if self._provider == "mock":
            return {
                "provider": "mock",
                "deep_reasoning": "mock-deterministic",
                "fast_extraction": "mock-deterministic",
                "multimodal_vision": "mock-deterministic",
            }
        if self._provider == "ollama":
            r = self._get_router()
            return {
                "provider": "ollama",
                "deep_reasoning": r.resolve_model_name("gemini_pro"),
                "fast_extraction": r.resolve_model_name("gemini_flash"),
                "multimodal_vision": r.resolve_model_name("gemini_vision"),
            }
        cfg = load_yaml_config("models.yaml")
        tiers = cfg.get("tiers") or {}
        return {
            "provider": self._provider,
            "deep_reasoning": str((tiers.get("sales_deep_reasoning") or {}).get("default_model", self._settings.gemini_model_pro)),
            "fast_extraction": str((tiers.get("sales_fast_extraction") or {}).get("default_model", self._settings.gemini_model_flash)),
            "multimodal_vision": str((tiers.get("sales_multimodal_vision") or {}).get("default_model", self._settings.gemini_model_flash)),
        }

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

        if self._provider == "openai":
            assert self._openai_client is not None
            model = self._settings.openai_model or "gpt-4o-mini"
            temp = 0.2 if temperature is None else float(temperature)
            if hasattr(self._openai_client, "responses"):
                kwargs: dict[str, Any] = {
                    "model": model,
                    "input": prompt,
                    "temperature": temp,
                }
                if system_instruction.strip():
                    kwargs["instructions"] = system_instruction
                if max_tokens is not None:
                    kwargs["max_output_tokens"] = int(max_tokens)
                resp = self._openai_client.responses.create(**kwargs)
                txt = getattr(resp, "output_text", "") or ""
            else:
                msgs: list[dict[str, str]] = []
                if system_instruction.strip():
                    msgs.append({"role": "system", "content": system_instruction})
                msgs.append({"role": "user", "content": prompt})
                resp = self._openai_client.chat.completions.create(
                    model=model,
                    messages=msgs,
                    temperature=temp,
                    max_tokens=max_tokens or 2048,
                )
                txt = ((resp.choices[0].message.content) if resp.choices else "") or ""
            self.last_provider_used = "openai"
            self.last_model_used = model
            self.last_model_fallback_used = False
            return _nfc(txt)

        router = self._get_router()
        out = router.generate_text(
            prompt,
            system_instruction=system_instruction,
            tier=tier,
            temperature=temperature,
            max_tokens=max_tokens,
        )
        self.last_provider_used = router.last_provider_used or router.provider
        self.last_model_used = router.last_model_used
        self.last_model_fallback_used = router.last_model_fallback_used
        return _nfc(out)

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

        if self._provider == "openai":
            return self._openai_generate_structured(
                prompt=prompt,
                response_schema=response_schema,
                system_instruction=system_instruction,
                tier=tier,
                attachments=attachments,
            )

        router = self._get_router()
        res = router.generate_structured(
            prompt,
            response_schema=response_schema,
            system_instruction=system_instruction,
            tier=tier,
            attachments=attachments,
        )
        self.last_provider_used = router.last_provider_used or router.provider
        self.last_model_used = router.last_model_used
        self.last_model_fallback_used = router.last_model_fallback_used
        return res

    def _openai_generate_structured(
        self,
        *,
        prompt: str,
        response_schema: type[T],
        system_instruction: str,
        tier: str,
        attachments: list[tuple[bytes, str]] | None,
    ) -> T:
        assert self._openai_client is not None
        is_vision = bool(attachments) or ("vision" in (tier or "").lower())
        model = (self._settings.openai_vision_model or self._settings.openai_model) if is_vision else self._settings.openai_model
        model = model or "gpt-4o-mini"

        if not attachments and hasattr(self._openai_client, "responses") and hasattr(self._openai_client.responses, "parse"):
            try:
                parse_kwargs: dict[str, Any] = {
                    "model": model,
                    "input": prompt,
                    "text_format": response_schema,
                    "temperature": 0.1,
                }
                if system_instruction.strip():
                    parse_kwargs["instructions"] = system_instruction
                parsed_resp = self._openai_client.responses.parse(**parse_kwargs)
                if getattr(parsed_resp, "output_parsed", None) is not None:
                    self.last_provider_used = "openai"
                    self.last_model_used = model
                    self.last_model_fallback_used = False
                    return parsed_resp.output_parsed
            except Exception as exc:
                logger.debug("OpenAI responses.parse fallback to JSON prompt (%s): %s", model, exc)

        schema_json = json.dumps(response_schema.model_json_schema(), ensure_ascii=False)
        json_prompt = (
            f"{prompt}\n\n"
            f"Bắt buộc trả về DUY NHẤT JSON hợp lệ theo lược đồ sau (không bọc markdown):\n{schema_json}"
        )

        if attachments and hasattr(self._openai_client, "responses"):
            content_blocks: list[dict[str, Any]] = [{"type": "input_text", "text": json_prompt}]
            for idx, (raw_bytes, mime_type) in enumerate(attachments):
                b64 = base64.b64encode(raw_bytes).decode("ascii")
                data_url = f"data:{mime_type};base64,{b64}"
                if mime_type == "application/pdf":
                    content_blocks.append(
                        {
                            "type": "input_file",
                            "filename": f"attachment_{idx + 1}.pdf",
                            "file_data": data_url,
                        }
                    )
                else:
                    content_blocks.append({"type": "input_image", "image_url": data_url})
            create_kwargs: dict[str, Any] = {
                "model": model,
                "input": [{"role": "user", "content": content_blocks}],
                "temperature": 0.0,
            }
            if system_instruction.strip():
                create_kwargs["instructions"] = system_instruction
            resp = self._openai_client.responses.create(**create_kwargs)
            raw_txt = getattr(resp, "output_text", "") or "{}"
        elif hasattr(self._openai_client, "responses"):
            create_kwargs = {
                "model": model,
                "input": json_prompt,
                "temperature": 0.1,
            }
            if system_instruction.strip():
                create_kwargs["instructions"] = system_instruction
            resp = self._openai_client.responses.create(**create_kwargs)
            raw_txt = getattr(resp, "output_text", "") or "{}"
        else:
            msgs: list[dict[str, Any]] = []
            if system_instruction.strip():
                msgs.append({"role": "system", "content": system_instruction})
            if attachments:
                parts: list[dict[str, Any]] = [{"type": "text", "text": json_prompt}]
                for raw_bytes, mime_type in attachments:
                    if mime_type.startswith("image/"):
                        b64 = base64.b64encode(raw_bytes).decode("ascii")
                        parts.append({"type": "image_url", "image_url": {"url": f"data:{mime_type};base64,{b64}"}})
                msgs.append({"role": "user", "content": parts})
            else:
                msgs.append({"role": "user", "content": json_prompt})
            resp = self._openai_client.chat.completions.create(
                model=model,
                messages=msgs,
                temperature=0.0 if attachments else 0.1,
                response_format={"type": "json_object"},
            )
            raw_txt = ((resp.choices[0].message.content) if resp.choices else "") or "{}"

        cleaned = _extract_json_payload(_strip_json_fences(raw_txt))
        self.last_provider_used = "openai"
        self.last_model_used = model
        self.last_model_fallback_used = False
        return response_schema.model_validate_json(cleaned)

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
