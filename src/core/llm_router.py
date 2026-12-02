"""Lớp 3: Bộ định tuyến AI Model Router hỗ trợ cả Gemini API (Cloud) và Ollama Local LLM (RAM/GPU 0 đồng API)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import math
import re
from pathlib import Path
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel

from src.core.settings import get_settings, load_yaml_config

T = TypeVar("T", bound=BaseModel)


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
        self.total_tokens_used: int = 0
        self.max_budget_tokens: int = int(
            self.model_config.get("guardrails", {}).get("max_total_tokens_per_run", 400000)
        )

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

    def effective_num_ctx(self) -> int:
        """Lấy cửa sổ ngữ cảnh động tối ưu từ HardwareProfiler (tránh tràn VRAM 4-8 GB)."""
        from src.core.hardware_profiler import get_cached_hardware_profile

        prof = get_cached_hardware_profile(
            provider=self.provider,
            dry_run=self.is_dry_run,
            local_backend=self.settings.effective_local_backend,
            model_name=self.resolve_model_name("gemini_pro"),
            configured_num_ctx=int(self.settings.ollama_num_ctx),
            keep_alive=self.settings.effective_keep_alive,
        )
        return int(prof.effective_num_ctx)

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
        """Ánh xạ tier ('gemini_pro', 'gemini_flash', 'gemini_vision', 'gemini_embedding') sang tên model của provider hiện hành."""
        if self.is_ollama:
            if tier == "gemini_pro":
                return self.settings.ollama_model_pro
            if tier == "gemini_flash":
                return self.settings.ollama_model_flash
            if tier == "gemini_vision":
                return self.settings.ollama_model_vision.strip() or self.settings.ollama_model_pro
            if tier == "gemini_embedding":
                return self.settings.ollama_model_embedding
            return self.settings.ollama_model_flash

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
        self.total_tokens_used += int(usage.get("total_tokens", 0) or 0)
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
        if self.is_llama_cpp:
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

        self.total_tokens_used += int(data.get("prompt_eval_count", 0) or 0) + int(data.get("eval_count", 0) or 0)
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
            return self._ollama_chat(
                model_name=model_name,
                prompt=prompt,
                system_instruction=system_instruction,
                temperature=temp,
                max_tokens=resolved_max_tokens,
            )

        from google.genai import types  # type: ignore

        client = self._get_client()
        config = types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=temp,
            max_output_tokens=resolved_max_tokens,
        )
        response = client.models.generate_content(
            model=model_name,
            contents=prompt,
            config=config,
        )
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
            api_msgs: list[dict[str, str]] = []
            if system_instruction.strip():
                api_msgs.append({"role": "system", "content": system_instruction.strip()})
            api_msgs.extend(cleaned_turns)
            timeout = float(self.settings.ollama_timeout_seconds)

            if self.is_llama_cpp:
                base_url = self.settings.llama_cpp_base_url.rstrip("/")
                payload = {
                    "model": model_name,
                    "messages": api_msgs,
                    "temperature": temp,
                    "max_tokens": resolved_max_tokens,
                    "stream": False,
                }
                with httpx.Client(timeout=timeout) as client:
                    resp = client.post(f"{base_url}/v1/chat/completions", json=payload)
                    resp.raise_for_status()
                    data = resp.json()
                usage = data.get("usage") or {}
                self.total_tokens_used += int(usage.get("total_tokens", 0) or 0)
                choices = data.get("choices") or []
                return str(((choices[0].get("message") or {}).get("content", "")) if choices else "").strip()

            base_url = self.settings.ollama_base_url.rstrip("/")
            payload = {
                "model": model_name,
                "messages": api_msgs,
                "stream": False,
                "keep_alive": self.settings.effective_keep_alive,
                "options": {
                    "temperature": temp,
                    "num_ctx": self.effective_num_ctx(),
                    "num_predict": resolved_max_tokens,
                },
            }
            with httpx.Client(timeout=timeout) as client:
                resp = client.post(f"{base_url}/api/chat", json=payload)
                resp.raise_for_status()
                data = resp.json()
            self.total_tokens_used += int(data.get("prompt_eval_count", 0) or 0) + int(data.get("eval_count", 0) or 0)
            return str((data.get("message") or {}).get("content", "")).strip()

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
        client = self._get_client()
        config = types.GenerateContentConfig(
            system_instruction=system_instruction or None,
            temperature=temp,
            max_output_tokens=resolved_max_tokens,
        )
        response = client.models.generate_content(
            model=model_name,
            contents=contents,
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
        """Ép LLM trả về đúng cấu trúc Pydantic (Structured Output), hỗ trợ kèm ảnh/PDF."""
        self._check_budget()
        if self.is_dry_run:
            return None

        model_name = self.resolve_model_name(tier)
        tier_cfg = self.model_config.get("tiers", {}).get(tier, {})
        temp = float(tier_cfg.get("temperature", 0.1))
        max_tokens = int(tier_cfg.get("max_output_tokens", 4096))

        if self.is_ollama:
            images_b64: list[str] = []
            has_vision_model = bool(self.settings.ollama_model_vision.strip())
            for raw_bytes, mime_type in attachments or []:
                if mime_type.startswith("image/") and has_vision_model:
                    images_b64.append(base64.b64encode(raw_bytes).decode("ascii"))
            chosen_model = self.settings.ollama_model_vision.strip() if images_b64 else (
                self.settings.ollama_model_pro if tier == "gemini_vision" else model_name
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

        from google.genai import types  # type: ignore

        client = self._get_client()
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

    def ocr_pdf_to_markdown(
        self,
        pdf_path: str | Path,
        *,
        system_instruction: str = "",
        batch_pages: int = 8,
        max_batches: int = 20,
        max_pages_ollama: int = 12,
    ) -> tuple[str, str]:
        """OCR PDF scan ảnh/dấu đỏ sang Markdown sạch chuẩn TCVN 6909:2001.
        Tự động chia lô trang (mặc định 8 trang/lượt) cho PDF scan lớn (> 12 MB hoặc > 8 trang)
        để vượt giới hạn payload 20 MB và không bị cắt cụt đầu ra trên Gemini Native PDF OCR.
        Trả về (markdown_text, engine_name).
        """
        if self.is_dry_run:
            return "", ""

        path = Path(pdf_path)
        if not path.exists():
            return "", ""

        ocr_prompt = (
            "Hãy chuyển đổi toàn bộ nội dung các trang PDF này sang định dạng Markdown chuẩn tiếng Việt TCVN 6909:2001.\n"
            "Yêu cầu bắt buộc:\n"
            "- Giữ nguyên chính xác mọi Chương, Điều, Khoản, Điểm, mã tiêu chuẩn ISO/TCVN/QCVN và số hiệu văn bản.\n"
            "- Dùng tiêu đề Markdown (`##`, `###`) cho các Chương/Điều/Mục lớn.\n"
            "- Chuyển tất cả bảng biểu sang bảng Markdown (`| Cột | ... |`).\n"
            "- Không tóm tắt làm mất ý, không tự bịa nội dung. Nếu đoạn nào quá mờ không đọc được, ghi `[KHÔNG ĐỌC RÕ TRÊN BẢN SCAN]`."
        )

        if self.is_ollama:
            vision_model = self.settings.ollama_model_vision.strip()
            if not vision_model:
                return "", ""
            try:
                import pymupdf  # type: ignore

                page_mds: list[str] = []
                with pymupdf.open(str(path)) as pdf:
                    for page in list(pdf)[:max_pages_ollama]:
                        pix = page.get_pixmap(dpi=150)
                        img_b64 = base64.b64encode(pix.tobytes("png")).decode("ascii")
                        md = self._ollama_chat(
                            model_name=vision_model,
                            prompt=ocr_prompt,
                            system_instruction=system_instruction,
                            temperature=0.0,
                            max_tokens=4096,
                            images_b64=[img_b64],
                        )
                        if md:
                            page_mds.append(md)
                return "\n\n".join(page_mds).strip(), "ollama_vision_pdf_ocr_md"
            except Exception:
                return "", ""

        try:
            from google.genai import types  # type: ignore
            from pypdf import PdfReader, PdfWriter

            client = self._get_client()
            primary_model = self.resolve_model_name("gemini_vision")
            candidate_models = list(dict.fromkeys([primary_model, "gemini-2.5-flash"]))

            def _call_gemini_pdf_batch(pdf_bytes: bytes, page_label: str) -> str:
                batch_prompt = f"{ocr_prompt}\n\n(Phạm vi đang đọc: {page_label})"
                last_exc: Exception | None = None
                for model_name in candidate_models:
                    try:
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
                        self._record_usage(resp)
                        return (resp.text or "").strip()
                    except Exception as exc:
                        last_exc = exc
                        continue
                if last_exc is not None:
                    raise last_exc
                return ""

            reader = PdfReader(str(path))
            total_pages = len(reader.pages)
            file_size = path.stat().st_size

            # File nhỏ (<= batch_pages và <= 12 MB): gửi trọn vẹn trong 1 lượt
            if total_pages <= batch_pages and file_size <= 12 * 1024 * 1024:
                md = _call_gemini_pdf_batch(path.read_bytes(), f"Trang 1–{total_pages}")
                return md, "gemini_native_pdf_ocr_md"

            # File PDF scan dài / dung lượng lớn (> 12 MB hoặc > batch_pages): tự động cắt từng lô trang bằng pypdf.PdfWriter
            step = max(2, int(batch_pages))
            collected: list[str] = []
            batch_idx = 0
            for start in range(0, total_pages, step):
                if batch_idx >= max_batches:
                    break
                end = min(total_pages, start + step)
                writer = PdfWriter()
                for pg_i in range(start, end):
                    writer.add_page(reader.pages[pg_i])
                buf = io.BytesIO()
                writer.write(buf)
                batch_bytes = buf.getvalue()
                # Nếu cụm trang vẫn quá 15 MB (ảnh scan cực nặng), chia nhỏ hơn nữa từng 2 trang
                if len(batch_bytes) > 15 * 1024 * 1024 and (end - start) > 2:
                    for sub_s in range(start, end, 2):
                        sub_e = min(end, sub_s + 2)
                        sub_w = PdfWriter()
                        for pg_j in range(sub_s, sub_e):
                            sub_w.add_page(reader.pages[pg_j])
                        sub_buf = io.BytesIO()
                        sub_w.write(sub_buf)
                        sub_md = _call_gemini_pdf_batch(sub_buf.getvalue(), f"Trang {sub_s + 1}–{sub_e}/{total_pages}")
                        if sub_md:
                            collected.append(f"<!-- Trang {sub_s + 1}-{sub_e} -->\n{sub_md}")
                else:
                    batch_md = _call_gemini_pdf_batch(batch_bytes, f"Trang {start + 1}–{end}/{total_pages}")
                    if batch_md:
                        collected.append(f"<!-- Trang {start + 1}-{end} -->\n{batch_md}")
                batch_idx += 1

            return "\n\n".join(collected).strip(), "gemini_native_pdf_ocr_md"
        except Exception:
            return "", ""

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
            primary_model = gemini_router.resolve_model_name("gemini_flash")
            for model_name in list(dict.fromkeys([primary_model, "gemini-2.5-flash"])):
                try:
                    resp = client.models.generate_content(
                        model=model_name,
                        contents=[
                            "Hãy phiên âm chính xác nguyên văn đoạn ghi âm này sang tiếng Việt chuẩn TCVN 6909:2001. Chỉ trả về phần lời nói, không thêm bình luận.",
                            types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                        ],
                        config=types.GenerateContentConfig(temperature=0.0, max_output_tokens=1024),
                    )
                    gemini_router._record_usage(resp)
                    return (resp.text or "").strip()
                except Exception:
                    continue
        except Exception:
            pass
        return ""

    def embed_texts(self, texts: list[str], dimensions: int = 256) -> list[list[float]]:
        """Tạo vector embedding bằng Ollama Local (`bge-m3`), Gemini Embedding API, hoặc fallback hash tất định."""
        if not texts:
            return []

        if self.is_dry_run:
            return [self._deterministic_hash_embedding(t, dim=dimensions) for t in texts]

        if self.is_ollama:
            try:
                model_name = self.resolve_model_name("gemini_embedding")
                if self.is_llama_cpp:
                    base_url = self.settings.llama_cpp_base_url.rstrip("/")
                    with httpx.Client(timeout=120.0) as client:
                        resp = client.post(
                            f"{base_url}/v1/embeddings",
                            json={"model": model_name, "input": texts},
                        )
                        resp.raise_for_status()
                        rows = resp.json().get("data") or []
                        if len(rows) == len(texts):
                            return [[float(x) for x in r["embedding"]] for r in rows]
                else:
                    base_url = self.settings.ollama_base_url.rstrip("/")
                    with httpx.Client(timeout=120.0) as client:
                        resp = client.post(
                            f"{base_url}/api/embed",
                            json={
                                "model": model_name,
                                "input": texts,
                                "keep_alive": self.settings.effective_keep_alive,
                            },
                        )
                        resp.raise_for_status()
                        data = resp.json()
                        embeddings = data.get("embeddings")
                        if isinstance(embeddings, list) and len(embeddings) == len(texts):
                            return [[float(x) for x in vec] for vec in embeddings]
            except Exception:
                pass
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
    """Đặt lại singleton router & cache HardwareProfiler (hữu ích cho kiểm thử hoặc khi đổi provider runtime)."""
    global _DEFAULT_ROUTER, _CHAT_ROUTER
    _DEFAULT_ROUTER = None
    _CHAT_ROUTER = None
    get_settings.cache_clear()
    from src.core.hardware_profiler import get_cached_hardware_profile

    get_cached_hardware_profile.cache_clear()
