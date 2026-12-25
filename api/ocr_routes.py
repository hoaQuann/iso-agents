"""HTTP & JSON-RPC 2.0 MCP Router cho công cụ ngoài `tesseract_ocr_mcp` (Admin-only theo RBAC Fail-Closed)."""

from __future__ import annotations

import asyncio
from pathlib import Path
import re
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from pydantic import BaseModel

from src.core.settings import get_settings
from src.protocols.mcp_client import TesseractMCPClient
from src.tools.tesseract_ocr_jobs import get_ocr_job_manager
from src.tools.tesseract_ocr_tools import OCR_SUPPORTED_EXTENSIONS, ocr_and_ingest_to_rag

ocr_router = APIRouter(prefix="/api/v1/ocr", tags=["tesseract-ocr-mcp"])

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9\u00C0-\u1EF9._\-]+")
_STREAM_CHUNK_BYTES = 1024 * 1024
_ALLOWED_OCR_EXTS = set(OCR_SUPPORTED_EXTENSIONS) | {".docx", ".doc", ".xlsx", ".xls", ".md", ".txt", ".html", ".htm"}


class DriveOcrIngestRequest(BaseModel):
    drive_file_id: str
    bucket_id: str = ""
    dpi: int = 300
    lang: str = "vie"
    force_ocr_all_pages: bool = False
    ingest_to_rag: bool = True
    max_workers: int = 0
    batch_pages: int = 0


def _sanitize_upload_target(filename: str | None) -> tuple[str, Path]:
    settings = get_settings()
    raw_name = Path(filename or f"scan_{uuid4().hex[:8]}.pdf").name
    safe_name = _SAFE_NAME_RE.sub("_", raw_name).strip("_") or f"scan_{uuid4().hex[:8]}.pdf"
    ext = Path(safe_name).suffix.lower()
    if ext not in _ALLOWED_OCR_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Định dạng '{ext}' không được hỗ trợ. Hỗ trợ: {', '.join(sorted(_ALLOWED_OCR_EXTS))}.",
        )
    upload_dir = settings.resolved_output_dir / "_ocr_uploads"
    return safe_name, upload_dir / f"{uuid4().hex[:8]}_{safe_name}"


async def _stream_upload_to_file(file: UploadFile, target: Path, max_mb: int) -> int:
    """Đọc/ghi tệp tải lên theo từng khối 1 MB để hỗ trợ PDF 250 MB không tràn RAM."""
    max_bytes = max(1, int(max_mb)) * 1024 * 1024
    await asyncio.to_thread(target.parent.mkdir, parents=True, exist_ok=True)
    written = 0

    def _write_chunk(fh: Any, data: bytes) -> None:
        fh.write(data)

    fh = await asyncio.to_thread(target.open, "wb")
    try:
        while True:
            chunk = await file.read(_STREAM_CHUNK_BYTES)
            if not chunk:
                break
            written += len(chunk)
            if written > max_bytes:
                raise HTTPException(
                    status_code=413,
                    detail=f"Tệp vượt quá giới hạn {max_mb} MB cho phép của máy chủ OCR.",
                )
            await asyncio.to_thread(_write_chunk, fh, chunk)
    except Exception:
        await asyncio.to_thread(fh.close)
        await asyncio.to_thread(target.unlink, True)
        raise
    else:
        await asyncio.to_thread(fh.close)
    return written


@ocr_router.get("/status")
async def get_tesseract_ocr_status() -> dict[str, Any]:
    """Trả về trạng thái kết nối repo ngoài `clone/tesseract`, ngôn ngữ `vie+eng` và `pypdfium2`."""
    return await asyncio.to_thread(TesseractMCPClient().health)


@ocr_router.post("/mcp")
async def handle_tesseract_mcp_http(payload: dict[str, Any]) -> dict[str, Any]:
    """Cổng JSON-RPC 2.0 chuẩn MCP qua HTTP cho `tesseract_ocr_mcp` (`tools/list`, `tools/call`, `resources/read`)."""
    resp = await asyncio.to_thread(TesseractMCPClient().handle_jsonrpc, payload)
    return resp or {"jsonrpc": "2.0", "result": "ok"}


@ocr_router.post("/scan-drive")
async def scan_drive_file_via_tesseract_mcp(req: DriveOcrIngestRequest) -> dict[str, Any]:
    """Tải 1 tệp từ Google Drive và quét OCR trọn bộ các trang qua `tesseract_ocr_mcp` (kèm tùy chọn nạp thẳng vào RAG)."""
    try:
        if req.ingest_to_rag:
            return await asyncio.to_thread(
                ocr_and_ingest_to_rag,
                source_type="drive",
                file_id_or_path=req.drive_file_id,
                bucket_id=req.bucket_id,
                dpi=req.dpi,
                lang=req.lang,
                force_ocr_all_pages=req.force_ocr_all_pages,
            )
        return await asyncio.to_thread(
            TesseractMCPClient().call_tool,
            "tesseract_ocr_drive_file",
            {
                "drive_file_id": req.drive_file_id,
                "dpi": req.dpi,
                "lang": req.lang,
                "force_ocr_all_pages": req.force_ocr_all_pages,
            },
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Lỗi Tesseract MCP quét file Google Drive: {exc}") from exc


@ocr_router.post("/scan-upload")
async def scan_uploaded_file_via_tesseract_mcp(
    file: UploadFile = File(...),
    bucket_id: str = Form(""),
    dpi: int = Form(300),
    lang: str = Form("vie"),
    force_ocr_all_pages: bool = Form(True),
    ingest_to_rag: bool = Form(True),
) -> dict[str, Any]:
    """Tải trực tiếp PDF scan / ảnh nhiều trang lên máy chủ MCP Tesseract để quét đủ 100% trang và nạp vào kho tri thức."""
    settings = get_settings()
    max_bytes = max(1, int(settings.max_upload_size_mb)) * 1024 * 1024
    raw = await file.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise HTTPException(status_code=413, detail=f"Tệp vượt quá giới hạn {settings.max_upload_size_mb} MB.")

    raw_name = Path(file.filename or f"scan_{uuid4().hex[:8]}.pdf").name
    safe_name = _SAFE_NAME_RE.sub("_", raw_name).strip("_") or f"scan_{uuid4().hex[:8]}.pdf"
    ext = Path(safe_name).suffix.lower()
    allowed_exts = set(OCR_SUPPORTED_EXTENSIONS) | {".docx", ".doc", ".xlsx", ".xls", ".md", ".txt", ".html", ".htm"}
    if ext not in allowed_exts:
        raise HTTPException(
            status_code=400,
            detail=f"Định dạng '{ext}' không được hỗ trợ. Hỗ trợ: {', '.join(sorted(allowed_exts))}.",
        )

    upload_dir = settings.resolved_output_dir / "_ocr_uploads"
    target = upload_dir / f"{uuid4().hex[:8]}_{safe_name}"

    def _run_ocr_pipeline() -> dict[str, Any]:
        upload_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        if ingest_to_rag:
            return ocr_and_ingest_to_rag(
                source_type="local",
                file_id_or_path=str(target),
                bucket_id=bucket_id,
                dpi=dpi,
                lang=lang,
                force_ocr_all_pages=force_ocr_all_pages,
            )
        return TesseractMCPClient().call_tool(
            "tesseract_ocr_local_file",
            {
                "file_path": str(target),
                "dpi": dpi,
                "lang": lang,
                "force_ocr_all_pages": force_ocr_all_pages,
            },
        )

    try:
        return await asyncio.to_thread(_run_ocr_pipeline)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@ocr_router.post("/jobs/upload")
async def start_ocr_job_from_upload(
    file: UploadFile = File(...),
    bucket_id: str = Form(""),
    dpi: int = Form(300),
    lang: str = Form("vie"),
    force_ocr_all_pages: bool = Form(True),
    ingest_to_rag: bool = Form(True),
    max_workers: int = Form(0),
    batch_pages: int = Form(0),
) -> dict[str, Any]:
    """Tải streaming tệp lớn (tối đa `MAX_OCR_UPLOAD_SIZE_MB=250 MB`) và chạy OCR nền kèm checkpoint/resume."""
    settings = get_settings()
    safe_name, target = _sanitize_upload_target(file.filename)
    size_bytes = await _stream_upload_to_file(file, target, settings.max_ocr_upload_size_mb)
    try:
        return await asyncio.to_thread(
            get_ocr_job_manager().start_job,
            source_type="local",
            file_id_or_path=str(target),
            bucket_id=bucket_id,
            dpi=dpi,
            lang=lang,
            force_ocr_all_pages=force_ocr_all_pages,
            ingest_to_rag=ingest_to_rag,
            max_workers=max_workers,
            batch_pages=batch_pages,
            file_name=safe_name,
            total_size_bytes=size_bytes,
        )
    except ValueError as exc:
        await asyncio.to_thread(target.unlink, True)
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@ocr_router.post("/jobs/drive")
async def start_ocr_job_from_drive(req: DriveOcrIngestRequest) -> dict[str, Any]:
    """Khởi tạo tác vụ nền quét OCR đa luồng tài liệu dài từ Google Drive (không vướng timeout Tunnel 100s)."""
    clean_id = (req.drive_file_id or "").strip()
    if not clean_id:
        raise HTTPException(status_code=400, detail="`drive_file_id` không được để trống.")
    return await asyncio.to_thread(
        get_ocr_job_manager().start_job,
        source_type="drive",
        file_id_or_path=clean_id,
        bucket_id=req.bucket_id,
        dpi=req.dpi,
        lang=req.lang,
        force_ocr_all_pages=req.force_ocr_all_pages,
        ingest_to_rag=req.ingest_to_rag,
        max_workers=req.max_workers,
        batch_pages=req.batch_pages,
    )


@ocr_router.get("/jobs")
async def list_ocr_jobs(limit: int = 20) -> dict[str, Any]:
    """Liệt kê các tác vụ OCR nền gần nhất kèm tiến độ và trạng thái checkpoint."""
    items = await asyncio.to_thread(get_ocr_job_manager().list_jobs, limit)
    return {"jobs": items, "count": len(items)}


@ocr_router.get("/jobs/{job_id}")
async def get_ocr_job_status(job_id: str) -> dict[str, Any]:
    """Trả về ảnh chụp trạng thái trực tiếp của 1 tác vụ OCR nền."""
    snap = await asyncio.to_thread(get_ocr_job_manager().get_job, job_id)
    if snap is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tác vụ OCR '{job_id}'.")
    return snap


@ocr_router.post("/jobs/{job_id}/cancel")
async def cancel_ocr_job(job_id: str) -> dict[str, Any]:
    """Gửi tín hiệu hủy hợp tác (cooperative cancel); giữ nguyên checkpoint để chạy tiếp lần sau."""
    snap = await asyncio.to_thread(get_ocr_job_manager().cancel_job, job_id)
    if snap is None:
        raise HTTPException(status_code=404, detail=f"Không tìm thấy tác vụ OCR '{job_id}'.")
    return snap
