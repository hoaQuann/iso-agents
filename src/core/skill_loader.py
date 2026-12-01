"""Bộ nạp động các tệp Skills dạng Markdown (skills/*.md) cho từng AI Agent."""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from src.core.settings import PROJECT_ROOT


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


def _parse_frontmatter(raw_text: str) -> tuple[dict[str, Any], str]:
    text = raw_text.lstrip("\ufeff")
    if not text.startswith("---"):
        return {}, text
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}, text
    meta = yaml.safe_load(parts[1]) or {}
    body = parts[2].strip()
    return meta, body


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
