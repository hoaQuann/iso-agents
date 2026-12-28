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
    base = (base_url or "http://127.0.0.1:8000").rstrip("/")
    return {
        "name": "ISO Agent Platform",
        "description": (
            "Hệ thống Multi-Agent AI tư vấn, xây dựng bộ hồ sơ ISO / IMS, công cụ cải tiến NSCL, "
            "chứng nhận hợp chuẩn/hợp quy (TCVN/QCVN) và đào tạo – đánh giá nội bộ chuẩn TCVN 6909:2001."
        ),
        "url": base_url,
        "version": __version__,
        "protocol": "A2A-JSON-RPC-1.0",
        "endpoints": {
            "agent_card": "/.well-known/agent.json",
            "sales_mcp": "/api/v1/sales/mcp",
            "sales_a2a": "/api/v1/sales/a2a",
            "sales_mcp_url": f"{base}/api/v1/sales/mcp",
            "sales_a2a_url": f"{base}/api/v1/sales/a2a",
        },
        "capabilities": {
            "streaming": True,
            "human_in_the_loop": True,
            "multimodal_inputs": ["application/pdf", "image/png", "image/jpeg", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"],
            "outputs": [
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                "application/vnd.openxmlformats-officedocument.presentationml.presentation",
                "text/html",
            ],
        },
        "sales_tools": [
            "scan_product_hs_and_industry_codes",
            "calculate_iso_quotation",
            "search_sales_hs_catalog",
            "get_vietcombank_usd_rate",
            "list_crm_companies",
        ],
        "resources": [
            "gdrive://tree/index",
            "isocert://pricing/catalog",
            "isocert://scales/rules",
            "isocert://exchange-rate/vcb-usd",
        ],
        "skills": skills_list,
    }
