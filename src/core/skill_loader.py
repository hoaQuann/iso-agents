"""Bộ nạp động các tệp Skills dạng Markdown (skills/*.md) cho từng AI Agent."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
import hashlib
import logging
from pathlib import Path
import re
import time
from typing import Any

import yaml

from src.core.settings import PROJECT_ROOT
from src.core.telemetry import record_trace_event
from src.formatting.tcvn6909_validator import normalize_tcvn6909

logger = logging.getLogger("iso_agent.skill_loader")

SKILL_COMPACTION_PATCH_THRESHOLD = 4
SKILL_COMPACTION_LINE_THRESHOLD = 150
_SKILL_PATCH_HEADING_RE = re.compile(r"(?m)^###\s+\[Skill Patch\b.*\]\s*$")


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
    version: str = "1.0.0"
    eval_suite_ref: str = ""
    instructions_md: str = ""
    file_path: Path = Path()

    def build_system_prompt(self, extra_context: str = "") -> str:
        """Tạo System Prompt hoàn chỉnh gắn metadata công cụ + hướng dẫn luồng Markdown."""
        tools_str = ", ".join(self.allowed_tools) if self.allowed_tools else "(không có)"
        buckets_str = ", ".join(self.knowledge_buckets) if self.knowledge_buckets else "(không yêu cầu RAG)"
        targets_str = ", ".join(self.handoff_targets) if self.handoff_targets else "(kết thúc)"

        header = (
            f"[SKILL METADATA]\n"
            f"- Skill ID: {self.skill_id} ({self.name}) [v{self.version}]\n"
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
        version=str(meta.get("version") or "1.0.0").strip(),
        eval_suite_ref=str(meta.get("eval_suite_ref") or "").strip(),
        instructions_md=body,
        file_path=file_path,
    )


_FORBIDDEN_PATCH_PATTERNS = (
    re.compile(r"(?m)^\s*---\s*$"),
    re.compile(
        r"(?im)^\s*(allowed_tools|knowledge_buckets|handoff_targets|owner_agent|skill_id|model_tier|max_iterations|version|eval_suite_ref)\s*:"
    ),
)


def _unique_backup_path(history_dir: Path, stem: str, suffix: str = "") -> Path:
    ts_tag = datetime.now().strftime("%Y%m%d_%H%M%S")
    tag = f"{ts_tag}_{suffix}" if suffix else ts_tag
    cand = history_dir / f"{stem}_{tag}.md"
    if not cand.exists():
        return cand
    for idx in range(1, 100):
        alt = history_dir / f"{stem}_{tag}_{idx:02d}.md"
        if not alt.exists():
            return alt
    return history_dir / f"{stem}_{tag}_{time.time_ns()}.md"


def inspect_skill_file_stats(
    skill_id: str,
    *,
    skills_dir: Path | None = None,
) -> dict[str, Any]:
    """Đọc nhanh thống kê dòng, token ước lượng, số khối `[Skill Patch]`, SHA-256 frontmatter & cờ `needs_compaction`."""
    base_dir = skills_dir or (PROJECT_ROOT / "skills")
    registry = SkillRegistry(skills_dir=base_dir)
    skill = registry.get(skill_id)
    raw = skill.file_path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    patch_cnt = len(_SKILL_PATCH_HEADING_RE.findall(raw))
    history_items = list_skill_history(skill.skill_id, skills_dir=base_dir, limit=100)
    return {
        "skill_id": skill.skill_id,
        "name": skill.name,
        "owner_agent": skill.owner_agent,
        "version": skill.version,
        "eval_suite_ref": skill.eval_suite_ref,
        "file_name": skill.file_path.name,
        "line_count": len(lines),
        "char_count": len(raw),
        "approx_tokens": max(1, len(raw) // 4),
        "patch_blocks_count": patch_cnt,
        "needs_compaction": (
            patch_cnt >= SKILL_COMPACTION_PATCH_THRESHOLD
            or len(lines) > SKILL_COMPACTION_LINE_THRESHOLD
        ),
        "frontmatter_sha256": _frontmatter_sha256(raw),
        "history_count": len(history_items),
    }


def list_skill_history(
    skill_id: str,
    *,
    skills_dir: Path | None = None,
    limit: int = 20,
) -> list[dict[str, Any]]:
    """Liệt kê các bản sao lưu trong `skills/_history/` cho 1 skill (mới nhất đứng trước)."""
    base_dir = skills_dir or (PROJECT_ROOT / "skills")
    registry = SkillRegistry(skills_dir=base_dir)
    skill = registry.get(skill_id)
    history_dir = base_dir / "_history"
    if not history_dir.exists():
        return []
    prefix = f"{skill.file_path.stem}_"
    files = sorted(
        (p for p in history_dir.glob(f"{prefix}*.md") if p.is_file()),
        key=lambda p: (p.stat().st_mtime_ns, p.name),
        reverse=True,
    )
    cap = max(1, min(100, int(limit or 20)))
    out: list[dict[str, Any]] = []
    for fp in files[:cap]:
        try:
            raw = fp.read_text(encoding="utf-8")
            st = fp.stat()
            out.append(
                {
                    "filename": fp.name,
                    "size_bytes": int(st.st_size),
                    "line_count": len(raw.splitlines()),
                    "patch_blocks_count": len(_SKILL_PATCH_HEADING_RE.findall(raw)),
                    "frontmatter_sha256": _frontmatter_sha256(raw),
                    "modified_at": datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                }
            )
        except Exception as exc:
            logger.debug("Bỏ qua file backup skill lỗi '%s': %s", fp.name, exc)
    return out


def apply_skill_body_replacement_safely(
    *,
    skill_id: str,
    new_body_md: str,
    skills_dir: Path | None = None,
    reason: str = "compaction",
    candidate_id: str = "",
) -> dict[str, Any]:
    """Thay thế sạch phần thân Markdown (dùng cho Skill Compaction đã được con người duyệt),
    giữ NGUYÊN VĂN 100% YAML Frontmatter (SHA-256 lock), tự backup `skills/_history/` & validate."""
    cleaned_body = normalize_tcvn6909((new_body_md or "").strip())
    if not cleaned_body:
        raise ValueError("Phần thân Markdown sau khi nén không được rỗng.")
    for pat in _FORBIDDEN_PATCH_PATTERNS:
        if pat.search(cleaned_body):
            raise ValueError(
                "Từ chối ghi đè (No Privilege Escalation): Nội dung nén chứa từ khóa hoặc dấu phân cách YAML Frontmatter."
            )

    base_dir = skills_dir or (PROJECT_ROOT / "skills")
    registry = SkillRegistry(skills_dir=base_dir)
    skill = registry.get(skill_id)
    target_path = skill.file_path
    original_text = target_path.read_text(encoding="utf-8")
    fm_raw, _ = _extract_frontmatter_block(original_text)
    if not fm_raw:
        raise ValueError(f"Tệp Skill '{target_path.name}' thiếu khối YAML Frontmatter hợp lệ.")
    before_fm_hash = _frontmatter_sha256(original_text)

    history_dir = base_dir / "_history"
    history_dir.mkdir(parents=True, exist_ok=True)
    backup_path = _unique_backup_path(history_dir, target_path.stem, suffix="pre_compact")
    backup_path.write_text(original_text, encoding="utf-8")

    rebuilt = f"---{fm_raw}---\n\n{cleaned_body}\n"
    after_fm_hash = _frontmatter_sha256(rebuilt)
    if before_fm_hash != after_fm_hash:
        raise ValueError("Từ chối nén Skill: Mã băm SHA-256 YAML Frontmatter bị thay đổi trái phép.")

    try:
        target_path.write_text(rebuilt, encoding="utf-8")
        validate_skill_file(target_path)
    except Exception:
        target_path.write_text(original_text, encoding="utf-8")
        raise

    if base_dir.resolve() == (PROJECT_ROOT / "skills").resolve():
        get_skill_registry.cache_clear()

    return {
        "skill_id": skill.skill_id,
        "skill_file": str(target_path),
        "backup_file": str(backup_path),
        "backup_filename": backup_path.name,
        "frontmatter_sha256": after_fm_hash,
        "before_lines": len(original_text.splitlines()),
        "after_lines": len(rebuilt.splitlines()),
        "before_patch_blocks": len(_SKILL_PATCH_HEADING_RE.findall(original_text)),
        "after_patch_blocks": len(_SKILL_PATCH_HEADING_RE.findall(rebuilt)),
        "reason": reason,
        "candidate_id": candidate_id,
    }


def rollback_skill_from_history(
    skill_id: str,
    *,
    backup_filename: str = "",
    skills_dir: Path | None = None,
    reason: str = "",
    rolled_back_by: str = "human_hitl",
    emit_trace: bool = True,
) -> dict[str, Any]:
    """Khôi phục 1 chạm tệp `skills/*.md` từ `skills/_history/*.md` (an toàn chống path traversal + `validate_skill_file`)."""
    t0 = time.perf_counter()
    base_dir = skills_dir or (PROJECT_ROOT / "skills")
    registry = SkillRegistry(skills_dir=base_dir)
    skill = registry.get(skill_id)
    target_path = skill.file_path
    history_dir = base_dir / "_history"
    if not history_dir.exists():
        raise FileNotFoundError(f"Chưa có thư mục lịch sử `skills/_history/` cho '{skill.skill_id}'.")

    prefix = f"{target_path.stem}_"
    current_text = target_path.read_text(encoding="utf-8")
    chosen: Path | None = None

    req_name = (backup_filename or "").strip()
    if req_name:
        if "/" in req_name or "\\" in req_name or ".." in req_name or not req_name.startswith(prefix) or not req_name.endswith(".md"):
            raise ValueError(f"Tên tệp backup '{req_name}' không hợp lệ cho skill '{skill.skill_id}'.")
        cand = (history_dir / req_name).resolve()
        if cand.parent != history_dir.resolve() or not cand.is_file():
            raise FileNotFoundError(f"Không tìm thấy tệp backup '{req_name}' trong `skills/_history/`.")
        chosen = cand
    else:
        candidates = sorted(
            (p for p in history_dir.glob(f"{prefix}*.md") if p.is_file()),
            key=lambda p: (p.stat().st_mtime_ns, p.name),
            reverse=True,
        )
        if not candidates:
            raise FileNotFoundError(f"Skill '{skill.skill_id}' chưa có bản sao lưu nào trong `skills/_history/`.")
        # Ưu tiên bản sao lưu gần nhất khác với nội dung hiện hành
        chosen = next((p for p in candidates if p.read_text(encoding="utf-8") != current_text), candidates[0])

    # Kiểm định bản backup trước khi khôi phục
    validated = validate_skill_file(chosen)
    if validated.skill_id != skill.skill_id:
        raise ValueError(
            f"Tệp backup '{chosen.name}' thuộc skill '{validated.skill_id}', không khớp '{skill.skill_id}'."
        )
    restored_text = chosen.read_text(encoding="utf-8")

    # Lưu snapshot hiện tại trước khi rollback để chính thao tác rollback cũng có thể đảo ngược!
    safety_backup = _unique_backup_path(history_dir, target_path.stem, suffix="pre_rollback")
    safety_backup.write_text(current_text, encoding="utf-8")

    try:
        target_path.write_text(restored_text, encoding="utf-8")
        validate_skill_file(target_path)
    except Exception:
        target_path.write_text(current_text, encoding="utf-8")
        raise

    if base_dir.resolve() == (PROJECT_ROOT / "skills").resolve():
        get_skill_registry.cache_clear()

    if emit_trace:
        record_trace_event(
            "skill_rollback",
            payload={
                "skill_id": skill.skill_id,
                "restored_from": chosen.name,
                "safety_backup": safety_backup.name,
                "rolled_back_by": rolled_back_by,
                "reason": (reason or "")[:180],
                "before_lines": len(current_text.splitlines()),
                "after_lines": len(restored_text.splitlines()),
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        )

    return {
        "ok": True,
        "skill_id": skill.skill_id,
        "skill_file": str(target_path),
        "restored_from": chosen.name,
        "safety_backup": safety_backup.name,
        "frontmatter_sha256": _frontmatter_sha256(restored_text),
        "before_lines": len(current_text.splitlines()),
        "after_lines": len(restored_text.splitlines()),
        "version": validated.version,
    }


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

    # 1. Sao lưu phiên bản gốc sang skills/_history/ (chống ghi đè trùng giây)
    history_dir = base_dir / "_history"
    history_dir.mkdir(parents=True, exist_ok=True)
    backup_path = _unique_backup_path(history_dir, target_path.stem)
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
                version=str(meta.get("version") or "1.0.0").strip(),
                eval_suite_ref=str(meta.get("eval_suite_ref") or "").strip(),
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
