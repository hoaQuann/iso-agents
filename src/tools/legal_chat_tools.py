"""Native Gemini Function-Calling adapter for the SQL Multi-CTE Legal Matrix.

SECURITY INVARIANT:
- Tool declarations NEVER expose `owner_id`, `owner_ids`, `user_role`, or `is_admin`.
- Callers (`chat_memory_agent._build_chat_tools`) inject `owner_scope` strictly from
  authenticated Python session state via `_resolve_chat_owner_scope(...)`.
"""

from __future__ import annotations

from typing import Any

from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.legal_cte_engine import (
    audit_enterprise_legal_gap,
    query_legal_matrix_4cte,
    query_legal_vertical_lineage,
)

LEGAL_CHAT_TOOL_DECLARATIONS: list[dict[str, Any]] = [
    {
        "name": "query_legal_vertical_and_matrix",
        "description": (
            "SQL-First cho pháp lý Việt Nam (Ngành dọc x Ngành ngang): "
            "kiểm tra văn bản còn/hết hiệu lực, sửa đổi một phần (VD: NĐ 38/2012 hết hiệu lực, "
            "NĐ 15/2018 sửa đổi bởi NĐ 155/2018), kế thừa nghĩa vụ 3 bậc theo ngành và đối chiếu "
            "điều khoản ISO tương ứng. Luôn kiểm tra cờ `must_cross_check_rag=True` để đối chiếu RAG sau đó."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "sector_code": {
                    "type": "string",
                    "description": (
                        "Mã ngành SQL (bỏ trống nếu chỉ tra cứu hiệu lực văn bản ngành dọc). "
                        "Ví dụ: 'FOOD_PACKAGED_BEVERAGE', 'INDUSTRIAL_PRECISION_MFG', 'MANUFACTURING_GENERAL'."
                    ),
                },
                "law_keyword": {
                    "type": "string",
                    "description": "Từ khóa luật/nghị định/nghĩa vụ (VD: 'An toàn thực phẩm', 'nhãn hàng hóa', 'BVMT').",
                },
                "iso_standards_csv": {
                    "type": "string",
                    "description": "Danh sách chuẩn ISO lọc ma trận, phân cách dấu phẩy (VD: 'ISO 22000:2018,ISO 9001:2015').",
                },
            },
        },
    },
    {
        "name": "audit_enterprise_legal_gap",
        "description": (
            "Rà soát lỗ hổng tuân thủ pháp lý cho một dự án doanh nghiệp (`task_id`) đã xây dựng "
            "trong hệ thống theo ngành SQL (tự động thực thi RBAC theo phiên đăng nhập, LLM không cần "
            "và không được truyền quyền/ID người dùng). Trả về nghĩa vụ đã đáp ứng, còn thiếu và tỷ lệ phủ."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {
                    "type": "string",
                    "description": "Mã dự án/hồ sơ ISO (VD: 'ISO-16B35B35', 'ISO-92A121AE').",
                },
                "sector_code": {
                    "type": "string",
                    "description": "Mã ngành SQL áp dụng cho doanh nghiệp (VD: 'FOOD_PACKAGED_BEVERAGE', 'INDUSTRIAL_PRECISION_MFG').",
                },
                "iso_standards_csv": {
                    "type": "string",
                    "description": "Danh sách chuẩn ISO lọc thêm (tùy chọn, phân cách dấu phẩy).",
                },
            },
            "required": ["task_id", "sector_code"],
        },
    },
]


def _parse_iso_csv(iso_standards_csv: str) -> list[str] | None:
    items = [tok.strip() for tok in str(iso_standards_csv or "").split(",") if tok.strip()]
    return items or None


def execute_query_legal_vertical_and_matrix(
    db: DualDatabaseAdapter,
    *,
    sector_code: str = "",
    law_keyword: str = "",
    iso_standards_csv: str = "",
) -> dict[str, Any]:
    """Execute vertical legal lineage query and/or 4-CTE sector-ISO matrix query."""
    iso_list = _parse_iso_csv(iso_standards_csv)
    if sector_code and sector_code.strip():
        return query_legal_matrix_4cte(
            db,
            sector_code=sector_code.strip(),
            iso_standards=iso_list,
            law_keyword=law_keyword.strip(),
        )
    return query_legal_vertical_lineage(db, law_keyword=law_keyword.strip())


def execute_audit_enterprise_legal_gap(
    db: DualDatabaseAdapter,
    *,
    task_id: str,
    sector_code: str,
    iso_standards_csv: str = "",
    owner_scope: set[str] | None = None,
) -> dict[str, Any]:
    """Execute RBAC-isolated enterprise legal gap audit against active 4-CTE obligations."""
    return audit_enterprise_legal_gap(
        db,
        task_id=str(task_id or "").strip(),
        sector_code=str(sector_code or "").strip(),
        owner_scope=owner_scope,
        iso_standards=_parse_iso_csv(iso_standards_csv),
    )
