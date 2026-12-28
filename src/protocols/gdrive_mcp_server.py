"""Lớp 5: MCP Server chuyên biệt kết nối Google Drive theo cơ chế Tree-First (đọc sơ đồ cây trước -> lấy file sau)."""

from __future__ import annotations

import asyncio
import base64
import json
from typing import Any, Callable, TypeVar

_F = TypeVar("_F", bound=Callable[..., Any])


class _FallbackFastMCP:
    """Stub tối thiểu khi môi trường không cài optional extra `mcp-stdio`."""

    def __init__(self, name: str = "", instructions: str = "", **_: Any) -> None:
        self.name = name
        self.instructions = instructions

    def tool(self, *_: Any, **__: Any) -> Callable[[_F], _F]:
        return lambda fn: fn

    def resource(self, *_: Any, **__: Any) -> Callable[[_F], _F]:
        return lambda fn: fn

    def run(self, *_: Any, **__: Any) -> None:
        raise ImportError("Thiếu gói 'mcp' — cài bằng: uv sync --extra mcp-stdio")


try:
    from mcp.server.fastmcp import FastMCP  # type: ignore[no-redef]
except ImportError:  # mcp >= 2.0 renamed FastMCP -> MCPServer, or `mcp` extra absent
    try:
        from mcp.server.mcpserver import MCPServer as FastMCP  # type: ignore[no-redef]
    except ImportError:
        FastMCP = _FallbackFastMCP  # type: ignore[misc,assignment]

from src.protocols.mcp_client import DriveMCPClient, WORKSPACE_DRIVE_ROOT_LABEL

mcp = FastMCP(
    name="google-drive-iso-mcp",
    instructions=(
        "MCP Server quản lý kho hồ sơ mẫu ISO trên Google Drive. "
        "Bắt buộc gọi drive_get_directory_tree trước khi tìm hoặc tải bất kỳ file mẫu nào."
    ),
)

_client = DriveMCPClient()
_service = _client._service


def _decode_upload_payload(*, content_base64: str = "", content_text: str = "") -> bytes:
    b64 = (content_base64 or "").strip()
    if b64:
        return base64.b64decode(b64, validate=True)
    if content_text:
        return content_text.encode("utf-8")
    return b""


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


@mcp.tool()
async def drive_ensure_folder_path(
    path_segments: list[str],
    parent_label: str = WORKSPACE_DRIVE_ROOT_LABEL,
) -> str:
    """Tạo hoặc lấy lại đường dẫn thư mục workspace khách hàng (idempotent, cô lập tuyệt đối khỏi Trụ cột 01)."""
    _client._service = _service
    result = await asyncio.to_thread(
        _client.ensure_folder_path,
        path_segments,
        parent_label=parent_label,
    )
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
async def drive_list_folder_files(folder_id: str) -> str:
    """Liệt kê các tệp trong thư mục workspace khách hàng theo folder_id."""
    _client._service = _service
    files = await asyncio.to_thread(_client.list_folder_files, folder_id)
    return json.dumps({"folder_id": folder_id, "files": files}, ensure_ascii=False, indent=2)


@mcp.tool()
async def drive_upload_file_to_folder(
    folder_id: str,
    file_name: str,
    content_base64: str = "",
    mime_type: str = "application/octet-stream",
    content_text: str = "",
) -> str:
    """Tải lên hoặc cập nhật idempotent một tệp vào thư mục workspace khách hàng."""
    _client._service = _service
    raw_bytes = _decode_upload_payload(content_base64=content_base64, content_text=content_text)
    result = await asyncio.to_thread(
        _client.upload_file_to_folder,
        folder_id,
        file_name,
        raw_bytes,
        mime_type,
    )
    return json.dumps(result, ensure_ascii=False, indent=2)


@mcp.tool()
async def drive_get_file_web_link(file_id: str) -> str:
    """Lấy liên kết web (webViewLink hoặc file:// URI cục bộ) của một tệp trong workspace."""
    _client._service = _service
    web_link = await asyncio.to_thread(_client.get_file_web_link, file_id)
    return json.dumps({"file_id": file_id, "web_link": web_link}, ensure_ascii=False, indent=2)


@mcp.resource("gdrive://tree/index")
def drive_tree_resource() -> str:
    """Resource trả về sơ đồ cây thư mục dạng ASCII chuẩn hóa."""
    tree = _service.get_directory_tree(max_depth=10)
    return str(tree["ascii_tree"])


if __name__ == "__main__":
    mcp.run(transport="stdio")
