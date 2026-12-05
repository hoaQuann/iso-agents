"""MCP Client chuẩn hóa cho các Agent gọi Google Drive Tree-First (hỗ trợ cả in-process tốc độ cao và stdio MCP)."""

from __future__ import annotations

from typing import Any

from src.tools.drive_tree_tools import GoogleDriveTreeService


class DriveMCPClient:
    """Lớp trừu tượng gọi các tool MCP Google Drive (Tree-First)."""

    def __init__(self) -> None:
        self._service = GoogleDriveTreeService()

    def get_directory_tree(self, max_depth: int = 10, *, folder_id_override: str = "") -> dict[str, Any]:
        return self._service.get_directory_tree(max_depth=max_depth, folder_id_override=folder_id_override)

    def search_tree_nodes(
        self,
        nodes: list[dict[str, Any]],
        keywords: list[str],
        top_k: int = 5,
        *,
        role_filter: str | None = "template",
    ) -> list[dict[str, Any]]:
        return self._service.search_tree_nodes(nodes, keywords=keywords, top_k=top_k, role_filter=role_filter)

    def download_file_to_local(self, file_id: str) -> Any:
        return self._service.download_file_to_local(file_id)

    def fetch_and_inspect_template(self, file_id: str) -> dict[str, Any]:
        return self._service.fetch_and_inspect_template(file_id)

    def upload_deliverables(self, local_files: list[str], project_folder_name: str) -> list[str]:
        return self._service.upload_deliverables(local_files=local_files, project_folder_name=project_folder_name)
