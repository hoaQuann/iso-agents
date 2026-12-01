"""Lớp 3: Bộ định tuyến Gemini API (Model Router) hỗ trợ Text, Structured Output, Vision/PDF & Embedding."""

from __future__ import annotations

import hashlib
import math
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from src.core.settings import get_settings, load_yaml_config

T = TypeVar("T", bound=BaseModel)


class GeminiRouter:
    """Wrapper chuẩn hóa gọi Gemini API (google-genai) với phân tầng Pro / Flash / Vision / Embedding."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self.model_config = load_yaml_config("models.yaml")
        self._client: Any | None = None
        self.total_tokens_used: int = 0
        self.max_budget_tokens: int = int(
            self.model_config.get("guardrails", {}).get("max_total_tokens_per_run", 400000)
        )

    @property
    def is_dry_run(self) -> bool:
        return self.settings.effective_dry_run

    @property
    def auth_mode(self) -> str:
        if self.is_dry_run:
            return "dry_run"
        if self.settings.gemini_api_key.strip().startswith("AQ."):
            return "vertex_express"
        return "ai_studio"

    def _get_client(self) -> Any:
        if self._client is None:
            from google import genai  # type: ignore

            key = self.settings.gemini_api_key.strip()
            # Tự động nhận diện khóa Vertex AI Express Mode (bắt đầu bằng "AQ.") so với AI Studio ("AIza...")
            if key.startswith("AQ."):
                self._client = genai.Client(vertexai=True, api_key=key)
            else:
                self._client = genai.Client(api_key=key)
        return self._client

    def resolve_model_name(self, tier: str) -> str:
        """Ánh xạ tier ('gemini_pro', 'gemini_flash', 'gemini_vision', 'gemini_embedding') sang tên model."""
        tier_cfg = self.model_config.get("tiers", {}).get(tier, {})
        env_key = tier_cfg.get("model_env", "")
        if env_key == "GEMINI_MODEL_PRO":
            return self.settings.gemini_model_pro
        if env_key == "GEMINI_MODEL_FLASH":
            return self.settings.gemini_model_flash
        if env_key == "GEMINI_MODEL_EMBEDDING":
            return self.settings.gemini_model_embedding
        return str(tier_cfg.get("default_model", self.settings.gemini_model_flash))

    def _check_budget(self) -> None:
        if self.total_tokens_used > self.max_budget_tokens:
            raise RuntimeError(
                f"Đã vượt ngân sách token tối đa cho phiên chạy ({self.total_tokens_used}/{self.max_budget_tokens})."
            )

    def _record_usage(self, response: Any) -> None:
        usage = getattr(response, "usage_metadata", None)
        if usage is not None:
            total = getattr(usage, "total_token_count", 0) or 0
            self.total_tokens_used += int(total)

    def generate_text(
        self,
        prompt: str,
        *,
        system_instruction: str = "",
        tier: str = "gemini_flash",
        temperature: float | None = None,
    ) -> str:
        """Gọi Gemini sinh văn bản thuần."""
        self._check_budget()
        if self.is_dry_run:
            return f"[DRY-RUN:{tier}] {prompt[:240]}"

        from google.genai import types  # type: ignore

        client = self._get_client()
        model_name = self.resolve_model_name(tier)
        tier_cfg = self.model_config.get("tiers", {}).get(tier, {})
        temp = temperature if temperature is not None else float(tier_cfg.get("temperature", 0.2))
        max_tokens = int(tier_cfg.get("max_output_tokens", 4096))

        config = types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=temp,
            max_output_tokens=max_tokens,
        )
        response = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=config,
        )
        self._record_usage(response)
        return (response.text or "").strip()

    def generate_structured(
        self,
        prompt: str,
        response_schema: type[T],
        *,
        system_instruction: str = "",
        tier: str = "gemini_pro",
        attachments: list[tuple[bytes, str]] | None = None,
    ) -> T | None:
        """Ép Gemini trả về đúng cấu trúc Pydantic (Structured Output), hỗ trợ kèm ảnh/PDF."""
        self._check_budget()
        if self.is_dry_run:
            return None

        from google.genai import types  # type: ignore

        client = self._get_client()
        model_name = self.resolve_model_name(tier)
        tier_cfg = self.model_config.get("tiers", {}).get(tier, {})
        temp = float(tier_cfg.get("temperature", 0.1))

        contents: list[Any] = [prompt]
        for raw_bytes, mime_type in attachments or []:
            contents.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime_type))

        config = types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=temp,
            response_mime_type="application/json",
            response_schema=response_schema,
        )
        response = client.models.generate_content(
            model=model_name,
            contents=contents,
            config=config,
        )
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
        """Dùng Gemini Vision kiểm tra trực quan ảnh sơ đồ hoặc ảnh trang Word (Banner/Lề)."""
        self._check_budget()
        if self.is_dry_run:
            return "[DRY-RUN:vision] Không phát hiện lỗi tràn lề hoặc cắt mất Banner trên ảnh xem trước."

        from google.genai import types  # type: ignore

        client = self._get_client()
        model_name = self.resolve_model_name("gemini_vision")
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
        response = client.models.generate_content(
            model=model_name,
            contents=contents,
            config=config,
        )
        self._record_usage(response)
        return (response.text or "").strip()

    def embed_texts(self, texts: list[str], dimensions: int = 256) -> list[list[float]]:
        """Tạo vector embedding bằng Gemini Embedding API (hoặc vector hash tất định khi dry-run)."""
        if not texts:
            return []

        if self.is_dry_run:
            return [self._deterministic_hash_embedding(t, dim=dimensions) for t in texts]

        try:
            client = self._get_client()
            model_name = self.resolve_model_name("gemini_embedding")
            result = client.models.embed_content(model=model_name, contents=texts)
            embeddings = getattr(result, "embeddings", None)
            if embeddings:
                return [list(e.values) for e in embeddings]
        except Exception:
            pass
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


def get_gemini_router() -> GeminiRouter:
    global _DEFAULT_ROUTER
    if _DEFAULT_ROUTER is None:
        _DEFAULT_ROUTER = GeminiRouter()
    return _DEFAULT_ROUTER
