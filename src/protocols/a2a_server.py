"""Lớp 5: Chuẩn A2A (Agent2Agent Protocol) — Công khai AgentCard tại /.well-known/agent.json và quản lý Task Lifecycle."""

from __future__ import annotations

from typing import Any

from src import __version__
from src.core.skill_loader import get_skill_registry


def build_agent_card(base_url: str = "http://127.0.0.1:8000") -> dict[str, Any]:
    """Sinh AgentCard chuẩn A2A khai báo tên, kỹ năng (nạp tự động từ skills/*.md) và endpoint."""
    registry = get_skill_registry()
    skills_list = [
        {
            "id": sk.skill_id,
            "name": sk.name,
            "owner_agent": sk.owner_agent,
            "model_tier": sk.model_tier,
            "knowledge_buckets": sk.knowledge_buckets,
            "allowed_tools": sk.allowed_tools,
        }
        for sk in registry.list_all()
    ]
    return {
        "name": "ISO Agent Platform",
        "description": (
            "Hệ thống Multi-Agent AI tư vấn, xây dựng bộ hồ sơ ISO / IMS, công cụ cải tiến NSCL, "
            "chứng nhận hợp chuẩn/hợp quy (TCVN/QCVN) và đào tạo – đánh giá nội bộ chuẩn TCVN 6909:2001."
        ),
        "url": base_url,
        "version": __version__,
        "protocol": "A2A-JSON-RPC-1.0",
        "capabilities": {
            "streaming": True,
            "human_in_the_loop": True,
            "multimodal_inputs": ["application/pdf", "image/png", "image/jpeg", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"],
            "outputs": ["application/vnd.openxmlformats-officedocument.wordprocessingml.document"],
        },
        "skills": skills_list,
    }
