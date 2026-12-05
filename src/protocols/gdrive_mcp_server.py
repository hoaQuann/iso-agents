"""Lớp 5: MCP Server chuyên biệt kết nối Google Drive theo cơ chế Tree-First (đọc sơ đồ cây trước -> lấy file sau)."""

from __future__ import annotations

import json
from typing import Any

from mcp.server.fastmcp import FastMCP

from src.tools.drive_tree_tools import GoogleDriveTreeService

mcp = FastMCP(
    name="google-drive-iso-mcp",
    instructions=(
        "MCP Server quản lý kho hồ sơ mẫu ISO trên Google Drive. "
        "Bắt buộc gọi drive_get_directory_tree trước khi tìm hoặc tải bất kỳ file mẫu nào."
    ),
)

_service = GoogleDriveTreeService()


@mcp.tool()
def drive_get_directory_tree(max_depth: int = 10) -> str:
    """Đọc toàn bộ sơ đồ cây thư mục Google Drive (bắt buộc gọi trước khi chọn mẫu)."""
    tree = _service.get_directory_tree(max_depth=max_depth)
    return json.dumps(tree, ensure_ascii=False, indent=2)


@mcp.tool()
def drive_search_tree_nodes(keywords: list[str], top_k: int = 5) -> str:
    """Tìm các file mẫu phù hợp nhất dựa trên sơ đồ cây thư mục đã quét."""
    tree = _service.get_directory_tree(max_depth=10)
    matches = _service.search_tree_nodes(tree["nodes"], keywords=keywords, top_k=top_k)
    return json.dumps(matches, ensure_ascii=False, indent=2)


@mcp.tool()
def drive_fetch_and_inspect_template(file_id: str) -> str:
    """Tải và phân tích cấu trúc file mẫu (nội dung, biến mẫu cũ cần thay, cảnh báo font cũ)."""
    info = _service.fetch_and_inspect_template(file_id)
    return json.dumps(info, ensure_ascii=False, indent=2)


@mcp.tool()
def drive_upload_deliverables(local_files: list[str], project_folder_name: str) -> str:
    """Đẩy bộ hồ sơ đầu ra đã duyệt lên thư mục dự án trên Google Drive."""
    links = _service.upload_deliverables(local_files=local_files, project_folder_name=project_folder_name)
    return json.dumps({"uploaded": links}, ensure_ascii=False, indent=2)


@mcp.resource("gdrive://tree/index")
def drive_tree_resource() -> str:
    """Resource trả về sơ đồ cây thư mục dạng ASCII chuẩn hóa."""
    tree = _service.get_directory_tree(max_depth=10)
    return str(tree["ascii_tree"])


if __name__ == "__main__":
    mcp.run(transport="stdio")
