"""Bộ nạp động các tệp Skills dạng Markdown (skills/*.md) cho từng AI Agent."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
import hashlib
from pathlib import Path
import re
from typing import Any

import yaml

from src.core.settings import PROJECT_ROOT
from src.formatting.tcvn6909_validator import normalize_tcvn6909


@dataclass(frozen=True)
class MarkdownSkill:
    """Biểu diễn một Skill đọc từ tệp skills/*.md."""

    skill_id: str
    name: str
    owner_agent: str
    model_tier: str
    allowed_tools: list[str] = field(default_factory=list)
    knowledge_buckets: list[str] = field(default_factory=list)
    handoff_targets: list[str] = field(default_factory=list)
    max_iterations: int = 5
    instructions_md: str = ""
    file_path: Path = Path()

    def build_system_prompt(self, extra_context: str = "") -> str:
        """Tạo System Prompt hoàn chỉnh gắn metadata công cụ + hướng dẫn luồng Markdown."""
        tools_str = ", ".join(self.allowed_tools) if self.allowed_tools else "(không có)"
        buckets_str = ", ".join(self.knowledge_buckets) if self.knowledge_buckets else "(không yêu cầu RAG)"
        targets_str = ", ".join(self.handoff_targets) if self.handoff_targets else "(kết thúc)"

        header = (
            f"[SKILL METADATA]\n"
            f"- Skill ID: {self.skill_id} ({self.name})\n"
            f"- Owner Agent: {self.owner_agent}\n"
            f"- Allowed Tools: {tools_str}\n"
            f"- Authorized Knowledge Buckets: {buckets_str}\n"
            f"- Handoff Targets: {targets_str}\n"
            f"- Max Iterations: {self.max_iterations}\n"
            f"---\n"
        )
        prompt = f"{header}{self.instructions_md.strip()}"
        if extra_context.strip():
            prompt = f"{prompt}\n\n[NGỮ CẢNH BỔ SUNG CHO PHIÊN LÀM VIỆC]\n{extra_context.strip()}"
        return prompt


def _extract_frontmatter_block(raw_text: str) -> tuple[str, str]:
    """Tách nguyên văn khối YAML Frontmatter (phần giữa `--- ... ---`) và phần thân Markdown."""
    text = raw_text.lstrip("\ufeff")
    if not text.startswith("---"):
        return "", text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return "", text
    return parts[1], parts[2].strip()


def _frontmatter_sha256(raw_text: str) -> str:
    """Tính mã băm SHA-256 khóa cứng khối YAML Frontmatter chống leo thang đặc quyền (No Privilege Escalation)."""
    fm_raw, _ = _extract_frontmatter_block(raw_text)
    return hashlib.sha256(fm_raw.strip().encode("utf-8")).hexdigest()


def _parse_frontmatter(raw_text: str) -> tuple[dict[str, Any], str]:
    fm_raw, body = _extract_frontmatter_block(raw_text)
    if not fm_raw:
        return {}, body
    meta = yaml.safe_load(fm_raw) or {}
    return meta, body


def validate_skill_file(file_path: Path) -> MarkdownSkill:
    """Kiểm định cú pháp YAML Frontmatter và nội dung tệp Skill Markdown sau khi cập nhật."""
    raw = file_path.read_text(encoding="utf-8")
    meta, body = _parse_frontmatter(raw)
    if not isinstance(meta, dict) or not meta.get("skill_id") or not meta.get("name") or not meta.get("owner_agent"):
        raise ValueError(f"Tệp Skill '{file_path.name}' thiếu trường bắt buộc (skill_id, name, owner_agent) trong YAML Frontmatter.")
    if not body.strip():
        raise ValueError(f"Tệp Skill '{file_path.name}' có phần hướng dẫn Markdown rỗng.")
    for list_key in ("allowed_tools", "knowledge_buckets", "handoff_targets"):
        val = meta.get(list_key)
        if val is not None and not isinstance(val, list):
            raise ValueError(f"Trường '{list_key}' trong '{file_path.name}' phải là danh sách YAML.")
    return MarkdownSkill(
        skill_id=str(meta["skill_id"]),
        name=str(meta["name"]),
        owner_agent=str(meta["owner_agent"]),
        model_tier=str(meta.get("model_tier", "gemini_flash")),
        allowed_tools=list(meta.get("allowed_tools", []) or []),
        knowledge_buckets=list(meta.get("knowledge_buckets", []) or []),
        handoff_targets=list(meta.get("handoff_targets", []) or []),
        max_iterations=int(meta.get("max_iterations", 5)),
        instructions_md=body,
        file_path=file_path,
    )


_FORBIDDEN_PATCH_PATTERNS = (
    re.compile(r"(?m)^\s*---\s*$"),
    re.compile(r"(?im)^\s*(allowed_tools|knowledge_buckets|handoff_targets|owner_agent|skill_id|model_tier|max_iterations)\s*:"),
)


def apply_skill_patch_safely(
    *,
    skill_id: str,
    proposed_section: str,
    markdown_addition: str,
    skills_dir: Path | None = None,
    candidate_id: str = "",
) -> dict[str, Any]:
    """Hợp nhất bản vá Skill có kiểm duyệt:
    1. Chặn đứng mọi nỗ lực sửa YAML Frontmatter (kiểm tra mẫu cấm + khóa băm SHA-256 trước/sau).
    2. Sao lưu tệp gốc sang `skills/_history/<file>_<timestamp>.md`.
    3. Chèn nội dung chuẩn TCVN 6909:2001 vào thân Markdown & chạy `validate_skill_file()` (lỗi -> rollback tức thì).
    """
    addition = normalize_tcvn6909((markdown_addition or "").strip())
    if not addition:
        raise ValueError("Nội dung bản vá Skill không được rỗng.")

    for pat in _FORBIDDEN_PATCH_PATTERNS:
        if pat.search(addition):
            raise ValueError(
                "Từ chối hợp nhất (No Privilege Escalation): Bản vá chứa từ khóa hoặc phân tách sửa đổi YAML Frontmatter (`allowed_tools`/`knowledge_buckets`)."
            )

    base_dir = skills_dir or (PROJECT_ROOT / "skills")
    registry = SkillRegistry(skills_dir=base_dir)
    skill = registry.get(skill_id)
    target_path = skill.file_path
    original_text = target_path.read_text(encoding="utf-8")
    before_fm_hash = _frontmatter_sha256(original_text)

    # 1. Sao lưu phiên bản gốc sang skills/_history/
    history_dir = base_dir / "_history"
    history_dir.mkdir(parents=True, exist_ok=True)
    ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = history_dir / f"{target_path.stem}_{ts_tag}.md"
    backup_path.write_text(original_text, encoding="utf-8")

    # 2. Chèn thêm bài học vào phần thân Markdown (tuyệt đối không chạm khối Frontmatter)
    section_title = proposed_section.strip() or "Negative Constraints"
    stamp = datetime.now().strftime("%Y-%m-%d")
    patch_block = (
        f"\n\n### [Skill Patch — {section_title} | {stamp}"
        + (f" | {candidate_id}" if candidate_id else "")
        + f"]\n{addition}\n"
    )
    patched_text = original_text.rstrip() + patch_block

    # 3. Kiểm tra khóa băm SHA-256 Frontmatter trước khi ghi
    after_fm_hash = _frontmatter_sha256(patched_text)
    if before_fm_hash != after_fm_hash:
        raise ValueError("Từ chối hợp nhất: Mã băm SHA-256 của YAML Frontmatter bị thay đổi trái phép.")

    try:
        target_path.write_text(patched_text, encoding="utf-8")
        validate_skill_file(target_path)
    except Exception:
        # Rollback nguyên trạng nếu lỗi cú pháp
        target_path.write_text(original_text, encoding="utf-8")
        raise

    # Nạp lại singleton nếu đang sửa thư mục skills mặc định của dự án
    if base_dir.resolve() == (PROJECT_ROOT / "skills").resolve():
        get_skill_registry.cache_clear()

    return {
        "skill_id": skill.skill_id,
        "skill_file": str(target_path),
        "backup_file": str(backup_path),
        "frontmatter_sha256": after_fm_hash,
        "proposed_section": section_title,
    }


class SkillRegistry:
    """Quản lý & tra cứu toàn bộ thư viện Markdown Skills trong thư mục skills/."""

    def __init__(self, skills_dir: Path | None = None) -> None:
        self.skills_dir = skills_dir or (PROJECT_ROOT / "skills")
        self._skills_by_id: dict[str, MarkdownSkill] = {}
        self._skills_by_name: dict[str, MarkdownSkill] = {}
        self._skills_by_agent: dict[str, list[MarkdownSkill]] = {}
        self.reload()

    def reload(self) -> None:
        self._skills_by_id.clear()
        self._skills_by_name.clear()
        self._skills_by_agent.clear()

        if not self.skills_dir.exists():
            return

        for md_file in sorted(self.skills_dir.glob("*.md")):
            raw = md_file.read_text(encoding="utf-8")
            meta, body = _parse_frontmatter(raw)
            skill_id = str(meta.get("skill_id", md_file.stem))
            name = str(meta.get("name", md_file.stem))
            owner = str(meta.get("owner_agent", "general"))
            skill = MarkdownSkill(
                skill_id=skill_id,
                name=name,
                owner_agent=owner,
                model_tier=str(meta.get("model_tier", "gemini_flash")),
                allowed_tools=list(meta.get("allowed_tools", []) or []),
                knowledge_buckets=list(meta.get("knowledge_buckets", []) or []),
                handoff_targets=list(meta.get("handoff_targets", []) or []),
                max_iterations=int(meta.get("max_iterations", 5)),
                instructions_md=body,
                file_path=md_file,
            )
            self._skills_by_id[skill.skill_id] = skill
            self._skills_by_name[skill.name] = skill
            self._skills_by_agent.setdefault(skill.owner_agent, []).append(skill)

    def get(self, skill_id_or_name: str) -> MarkdownSkill:
        if skill_id_or_name in self._skills_by_id:
            return self._skills_by_id[skill_id_or_name]
        if skill_id_or_name in self._skills_by_name:
            return self._skills_by_name[skill_id_or_name]
        raise KeyError(f"Không tìm thấy Skill '{skill_id_or_name}' trong {self.skills_dir}")

    def for_agent(self, agent_name: str) -> list[MarkdownSkill]:
        return list(self._skills_by_agent.get(agent_name, []))

    def list_all(self) -> list[MarkdownSkill]:
        return list(self._skills_by_id.values())


@lru_cache(maxsize=1)
def get_skill_registry() -> SkillRegistry:
    return SkillRegistry()
