"""Lớp 5: MCP Server chuyên biệt kết nối repo ngoài `tesseract-ocr` (`clone/tesseract`) để quét PDF/ảnh scan đa trang.

Hỗ trợ song song:
1. Chuẩn MCP JSON-RPC 2.0 thuần Python qua `stdio` (`uv run python -m src.protocols.tesseract_ocr_mcp_server`)
   và qua HTTP (`POST /api/v1/ocr/mcp`) — chạy trực tiếp không phụ thuộc gói tùy chọn `mcp`.
2. Tự động gắn `FastMCP` nếu môi trường có cài gói `mcp-stdio`.
"""

from __future__ import annotations

import json
import sys
from typing import Any

from src.tools.tesseract_ocr_jobs import get_ocr_job_manager
from src.tools.tesseract_ocr_tools import (
    get_tesseract_health,
    ocr_and_ingest_to_rag,
    ocr_drive_file_to_markdown,
    ocr_file_to_markdown_tesseract,
)

MCP_SERVER_INFO: dict[str, str] = {
    "name": "tesseract-ocr-iso-mcp",
    "version": "1.0.0",
}

MCP_TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "tesseract_ocr_health",
        "description": (
            "Kiểm tra trạng thái kết nối repo ngoài `tesseract-ocr` (clone/tesseract), "
            "nhân thực thi tesseract, danh sách ngôn ngữ (`vie+eng`) và trình dựng trang PDF (`pypdfium2`)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "tesseract_ocr_local_file",
        "description": (
            "Quét OCR 100% số trang của tệp PDF scan/PDF lai hoặc tệp ảnh (.png, .jpg, .webp, .tif, .tiff) "
            "trên ổ đĩa sang Markdown chuẩn TCVN 6909:2001 (Unicode NFC)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Đường dẫn tuyệt đối tới tệp PDF hoặc ảnh scan."},
                "dpi": {"type": "integer", "default": 300, "description": "Độ phân giải dựng trang PDF (150-450 DPI)."},
                "lang": {"type": "string", "default": "vie", "description": "Mã ngôn ngữ Tesseract (VD: vie hoặc vie+eng)."},
                "force_ocr_all_pages": {
                    "type": "boolean",
                    "default": False,
                    "description": "Đặt true để ép OCR lại cả các trang PDF đã có lớp chữ số.",
                },
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "tesseract_ocr_drive_file",
        "description": (
            "Tải tài liệu từ Google Drive theo `drive_file_id` và quét OCR trọn bộ các trang "
            "bằng công cụ ngoài Tesseract sang Markdown chuẩn TCVN 6909:2001."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "drive_file_id": {"type": "string", "description": "Google Drive File ID hoặc đường dẫn local mirror."},
                "dpi": {"type": "integer", "default": 300},
                "lang": {"type": "string", "default": "vie"},
                "force_ocr_all_pages": {"type": "boolean", "default": False},
            },
            "required": ["drive_file_id"],
        },
    },
    {
        "name": "tesseract_ocr_ingest_to_rag",
        "description": (
            "Quét OCR đầy đủ tất cả trang tài liệu từ Google Drive (`source_type='drive'`) hoặc tệp cục bộ "
            "(`source_type='local'`) rồi cắt chunk và nạp thẳng vào Kho Tri Thức RAG đích."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_type": {"type": "string", "enum": ["drive", "local"]},
                "file_id_or_path": {"type": "string", "description": "Google Drive File ID hoặc đường dẫn tệp cục bộ."},
                "bucket_id": {
                    "type": "string",
                    "default": "",
                    "description": "Mã kho RAG đích (để trống để tự động phân loại khoa học vào 9 kho).",
                },
                "dpi": {"type": "integer", "default": 300},
                "lang": {"type": "string", "default": "vie"},
                "force_ocr_all_pages": {"type": "boolean", "default": False},
            },
            "required": ["source_type", "file_id_or_path"],
        },
    },
    {
        "name": "tesseract_ocr_start_job",
        "description": (
            "Khởi chạy tác vụ nền (background job) quét OCR đa luồng kèm checkpoint/resume theo lô "
            "cho PDF dài (500+ trang) từ Google Drive hoặc ổ đĩa cục bộ, trả về `job_id` ngay lập tức."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "source_type": {"type": "string", "enum": ["drive", "local"]},
                "file_id_or_path": {"type": "string", "description": "Google Drive File ID hoặc đường dẫn tệp cục bộ."},
                "bucket_id": {"type": "string", "default": ""},
                "dpi": {"type": "integer", "default": 300},
                "lang": {"type": "string", "default": "vie"},
                "force_ocr_all_pages": {"type": "boolean", "default": False},
                "ingest_to_rag": {"type": "boolean", "default": True},
                "max_workers": {"type": "integer", "default": 0, "description": "Số luồng OCR song song (1-8; 0 = dùng mặc định)."},
                "batch_pages": {"type": "integer", "default": 0, "description": "Số trang mỗi lô checkpoint (0 = dùng mặc định)."},
            },
            "required": ["source_type", "file_id_or_path"],
        },
    },
    {
        "name": "tesseract_ocr_job_status",
        "description": "Tra cứu tiến độ trực tiếp (số trang, %, ETA, trang khôi phục checkpoint, trạng thái hoàn tất) theo `job_id`.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string", "description": "Mã tác vụ OCR do `tesseract_ocr_start_job` trả về."},
            },
            "required": ["job_id"],
        },
    },
]

MCP_RESOURCES: list[dict[str, str]] = [
    {
        "uri": "tesseract://status/health",
        "name": "Tesseract OCR MCP Health & Cloned Repo Status",
        "mimeType": "application/json",
    },
]


def _tool_health(_args: dict[str, Any]) -> dict[str, Any]:
    return get_tesseract_health()


def _tool_local_file(args: dict[str, Any]) -> dict[str, Any]:
    return ocr_file_to_markdown_tesseract(
        args["file_path"],
        dpi=int(args.get("dpi") or 0),
        lang=str(args.get("lang") or ""),
        force_ocr_all_pages=bool(args.get("force_ocr_all_pages", False)),
    )


def _tool_drive_file(args: dict[str, Any]) -> dict[str, Any]:
    return ocr_drive_file_to_markdown(
        str(args["drive_file_id"]),
        dpi=int(args.get("dpi") or 0),
        lang=str(args.get("lang") or ""),
        force_ocr_all_pages=bool(args.get("force_ocr_all_pages", False)),
    )


def _tool_ingest_to_rag(args: dict[str, Any]) -> dict[str, Any]:
    return ocr_and_ingest_to_rag(
        source_type=str(args["source_type"]),
        file_id_or_path=str(args["file_id_or_path"]),
        bucket_id=str(args.get("bucket_id") or ""),
        dpi=int(args.get("dpi") or 0),
        lang=str(args.get("lang") or ""),
        force_ocr_all_pages=bool(args.get("force_ocr_all_pages", False)),
    )


def _tool_start_job(args: dict[str, Any]) -> dict[str, Any]:
    return get_ocr_job_manager().start_job(
        source_type=str(args["source_type"]),
        file_id_or_path=str(args["file_id_or_path"]),
        bucket_id=str(args.get("bucket_id") or ""),
        dpi=int(args.get("dpi") or 0),
        lang=str(args.get("lang") or ""),
        force_ocr_all_pages=bool(args.get("force_ocr_all_pages", False)),
        ingest_to_rag=bool(args.get("ingest_to_rag", True)),
        max_workers=int(args.get("max_workers") or 0),
        batch_pages=int(args.get("batch_pages") or 0),
    )


def _tool_job_status(args: dict[str, Any]) -> dict[str, Any]:
    job_id = str(args["job_id"])
    snap = get_ocr_job_manager().get_job(job_id)
    if snap is None:
        raise KeyError(f"Không tìm thấy tác vụ OCR: '{job_id}'.")
    return snap


_MCP_TOOL_HANDLERS = {
    "tesseract_ocr_health": _tool_health,
    "tesseract_ocr_local_file": _tool_local_file,
    "tesseract_ocr_drive_file": _tool_drive_file,
    "tesseract_ocr_ingest_to_rag": _tool_ingest_to_rag,
    "tesseract_ocr_start_job": _tool_start_job,
    "tesseract_ocr_job_status": _tool_job_status,
}


def dispatch_tesseract_mcp_tool(tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Thực thi trực tiếp 1 tool của `tesseract_ocr_mcp` và trả về dict kết quả chuẩn."""
    handler = _MCP_TOOL_HANDLERS.get(tool_name)
    if handler is None:
        raise KeyError(f"Tool MCP không tồn tại: '{tool_name}'.")
    return handler(dict(arguments or {}))


def handle_tesseract_mcp_jsonrpc(payload: dict[str, Any]) -> dict[str, Any] | None:
    """Xử lý thông điệp JSON-RPC 2.0 chuẩn Model Context Protocol (MCP) cho cả stdio và HTTP."""
    method = str(payload.get("method") or "")
    req_id = payload.get("id")
    params = payload.get("params") or {}

    if method.startswith("notifications/"):
        return None

    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": str(params.get("protocolVersion") or "2024-11-05"),
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": MCP_SERVER_INFO,
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": MCP_TOOL_DEFINITIONS}}
    if method == "resources/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"resources": MCP_RESOURCES}}
    if method == "resources/read":
        uri = str(params.get("uri") or "")
        if uri == "tesseract://status/health":
            text = json.dumps(get_tesseract_health(), ensure_ascii=False, indent=2)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"contents": [{"uri": uri, "mimeType": "application/json", "text": text}]},
            }
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32602, "message": f"Resource URI không hợp lệ: '{uri}'."},
        }
    if method == "tools/call":
        tname = str(params.get("name") or "")
        targs = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
        try:
            result_obj = dispatch_tesseract_mcp_tool(tname, targs)
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": json.dumps(result_obj, ensure_ascii=False, indent=2)}],
                    "structuredContent": result_obj,
                    "isError": False,
                },
            }
        except KeyError as exc:
            return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": str(exc)}}
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": f"Lỗi thực thi {tname}: {exc}"}],
                    "isError": True,
                },
            }
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": -32601, "message": f"Method không hỗ trợ: '{method}'."}}


def run_stdio_mcp_loop() -> None:
    """Chạy MCP Server qua luồng chuẩn `stdin`/`stdout` (1 dòng JSON-RPC mỗi thông điệp)."""
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except json.JSONDecodeError as exc:
            err_resp = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": f"Parse error: {exc}"}}
            sys.stdout.write(json.dumps(err_resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        resp = handle_tesseract_mcp_jsonrpc(req)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    run_stdio_mcp_loop()
