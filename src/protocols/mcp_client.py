"""MCP Client chuẩn hóa cho các Agent gọi Google Drive Tree-First và công cụ ngoài Tesseract OCR MCP."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from src.protocols.tesseract_ocr_mcp_server import (
    dispatch_tesseract_mcp_tool,
    handle_tesseract_mcp_jsonrpc,
)
from src.tools.drive_tree_tools import GoogleDriveTreeService
from src.tools.tesseract_ocr_tools import (
    is_tesseract_ocr_ready,
    ocr_image_to_markdown_tesseract,
    ocr_pdf_to_markdown_tesseract,
)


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


class TesseractMCPClient:
    """MCP Client gọi công cụ ngoài `tesseract_ocr_mcp` (repo `clone/tesseract` + binary Tesseract cục bộ)."""

    def is_ready(self) -> bool:
        return is_tesseract_ocr_ready()

    def health(self) -> dict[str, Any]:
        return dispatch_tesseract_mcp_tool("tesseract_ocr_health")

    def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return dispatch_tesseract_mcp_tool(tool_name, arguments)

    def handle_jsonrpc(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return handle_tesseract_mcp_jsonrpc(payload)

    def ocr_pdf_to_markdown(
        self,
        pdf_path: str | Path,
        *,
        dpi: int = 0,
        lang: str = "",
        min_digital_chars: int = 80,
        force_ocr_all_pages: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        return ocr_pdf_to_markdown_tesseract(
            pdf_path,
            dpi=dpi,
            lang=lang,
            min_digital_chars=min_digital_chars,
            force_ocr_all_pages=force_ocr_all_pages,
        )

    def ocr_image_to_markdown(
        self,
        image_path: str | Path,
        *,
        lang: str = "",
        psm: int = 6,
    ) -> tuple[str, dict[str, Any]]:
        return ocr_image_to_markdown_tesseract(image_path, lang=lang, psm=psm)
