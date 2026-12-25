"""Điều phối xử lý song song đa luồng, checkpoint/resume theo lô và hàng đợi tác vụ nền cho Tesseract OCR 500+ trang.

Bất biến an toàn luồng:
- `pypdfium2.PdfDocument` KHÔNG thread-safe: chỉ dựng ảnh PIL tuần tự trên luồng lô chính.
- Chỉ đẩy lệnh gọi subprocess `tesseract.exe` (CPU-bound ngoài tiến trình Python) vào `ThreadPoolExecutor`.
- Ghi checkpoint nguyên tử (`.tmp` -> `os.replace`) sau mỗi lô trang và tự xóa khi `is_complete == True`.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Callable
from uuid import uuid4

from src.core.settings import get_settings
from src.core.telemetry import record_trace_event

logger = logging.getLogger("iso_agent.tesseract_ocr_jobs")

_READ_CHUNK_BYTES = 1024 * 1024
_ACTIVE_JOB_STATUSES = frozenset({"queued", "downloading", "running", "ingesting", "cancelling"})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def compute_file_sha256(path: Path) -> str:
    """Tính mã băm SHA-256 dạng streaming 1 MB/khối (an toàn cho PDF 200+ MB)."""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(_READ_CHUNK_BYTES)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def get_ocr_checkpoint_path(
    file_sha256: str,
    *,
    dpi: int,
    lang: str,
    force_ocr_all_pages: bool,
    checkpoint_dir: Path | None = None,
) -> Path:
    """Tạo đường dẫn checkpoint duy nhất theo `(sha256, dpi, lang, force_ocr_all_pages)`."""
    base_dir = checkpoint_dir or (get_settings().resolved_output_dir / "_ocr_checkpoints")
    key_raw = f"{file_sha256}|{int(dpi)}|{lang.strip()}|{int(bool(force_ocr_all_pages))}"
    key_hash = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:16]
    return base_dir / f"ocr_{file_sha256[:12]}_{key_hash}.json"


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.with_suffix(path.suffix + f".{uuid4().hex[:6]}.tmp")
    try:
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, path)
    finally:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


def load_ocr_checkpoint(cp_path: Path) -> dict[int, dict[str, str]]:
    """Đọc trạng thái các trang đã hoàn tất từ tệp checkpoint JSON (bỏ qua an toàn nếu tệp hỏng)."""
    if not cp_path.is_file():
        return {}
    try:
        raw = json.loads(cp_path.read_text(encoding="utf-8"))
        pages_raw = raw.get("pages") if isinstance(raw, dict) else {}
        if not isinstance(pages_raw, dict):
            return {}
        loaded: dict[int, dict[str, str]] = {}
        for k, v in pages_raw.items():
            if not isinstance(v, dict):
                continue
            page_no = int(k)
            kind = str(v.get("kind") or "missing")
            if kind in ("digital", "ocr", "blank"):
                loaded[page_no] = {"kind": kind, "md": str(v.get("md") or "")}
        return loaded
    except Exception as exc:
        logger.warning("Không đọc được checkpoint OCR '%s', sẽ chạy lại từ đầu: %s", cp_path.name, exc)
        return {}


def save_ocr_checkpoint(cp_path: Path, pages_map: dict[int, dict[str, str]], meta: dict[str, Any]) -> None:
    """Lưu nguyên tử toàn bộ các trang đã xử lý xong sau mỗi lô."""
    payload: dict[str, Any] = {
        "updated_at": _utc_now_iso(),
        "meta": meta,
        "pages": {str(k): v for k, v in sorted(pages_map.items())},
    }
    _atomic_write_json(cp_path, payload)


def delete_ocr_checkpoint(cp_path: Path) -> bool:
    """Xóa tệp checkpoint khi toàn bộ tài liệu đã OCR hoàn tất 100%."""
    try:
        if cp_path.exists():
            cp_path.unlink()
            return True
    except OSError as exc:
        logger.warning("Không thể xóa checkpoint OCR '%s': %s", cp_path.name, exc)
    return False


def _ocr_page_worker(
    task: tuple[int, str, Any],
    *,
    binary: Path,
    tessdata: Path,
    lang: str,
    ocr_pil_fn: Callable[..., tuple[str, float]],
    format_md_fn: Callable[[str], str],
    total_pages: int,
) -> tuple[int, str, str]:
    page_no, native_txt, pil_img = task
    raw_ocr, ink_ratio = ocr_pil_fn(
        pil_img,
        binary_path=binary,
        tessdata_dir=tessdata,
        lang=lang,
        psm=6,
    )
    md_ocr = format_md_fn(raw_ocr)
    if md_ocr:
        return page_no, "ocr", f"## Trang {page_no}/{total_pages}\n\n{md_ocr}"
    if native_txt.strip():
        return page_no, "digital", f"## Trang {page_no}/{total_pages}\n\n{format_md_fn(native_txt)}"
    kind = "blank" if ink_ratio <= 0.0015 else "missing"
    return page_no, kind, ""


def _prepare_batch_tasks(
    batch_indices: list[int],
    *,
    total_pages: int,
    digital_texts: list[str],
    pages_map: dict[int, dict[str, str]],
    pdf_doc: Any | None,
    pypdf_reader: Any | None,
    eff_dpi: int,
    min_digital_chars: int,
    force_ocr_all_pages: bool,
    render_page_fn: Callable[..., Any],
    format_md_fn: Callable[[str], str],
    count_alnum_fn: Callable[[str], int],
) -> tuple[list[tuple[int, str, Any]], dict[int, dict[str, str]]]:
    """Chạy trên luồng chính: phân loại trang chữ số và dựng ảnh PIL cho trang scan của lô hiện tại."""
    ocr_tasks: list[tuple[int, str, Any]] = []
    batch_results: dict[int, dict[str, str]] = {}
    for idx0 in batch_indices:
        page_no = idx0 + 1
        if page_no in pages_map:
            continue
        native_txt = digital_texts[idx0] if idx0 < len(digital_texts) else ""
        if (not force_ocr_all_pages) and count_alnum_fn(native_txt) >= min_digital_chars:
            md_page = format_md_fn(native_txt)
            if md_page:
                batch_results[page_no] = {"kind": "digital", "md": f"## Trang {page_no}/{total_pages}\n\n{md_page}"}
                continue
        pil_img = render_page_fn(pdf_doc, pypdf_reader, idx0, eff_dpi)
        if pil_img is None:
            batch_results[page_no] = {"kind": "missing", "md": ""}
            continue
        ocr_tasks.append((page_no, native_txt, pil_img))
    return ocr_tasks, batch_results


def _execute_ocr_tasks(
    ocr_tasks: list[tuple[int, str, Any]],
    *,
    eff_workers: int,
    binary: Path,
    tessdata: Path,
    eff_lang: str,
    total_pages: int,
    ocr_pil_fn: Callable[..., tuple[str, float]],
    format_md_fn: Callable[[str], str],
) -> dict[int, dict[str, str]]:
    if not ocr_tasks:
        return {}
    results: dict[int, dict[str, str]] = {}
    kwargs = {
        "binary": binary,
        "tessdata": tessdata,
        "lang": eff_lang,
        "ocr_pil_fn": ocr_pil_fn,
        "format_md_fn": format_md_fn,
        "total_pages": total_pages,
    }
    if eff_workers > 1 and len(ocr_tasks) > 1:
        with ThreadPoolExecutor(max_workers=eff_workers) as executor:
            futures = [executor.submit(_ocr_page_worker, task, **kwargs) for task in ocr_tasks]
            for fut in futures:
                page_no, kind, md = fut.result()
                results[page_no] = {"kind": kind, "md": md}
    else:
        for task in ocr_tasks:
            page_no, kind, md = _ocr_page_worker(task, **kwargs)
            results[page_no] = {"kind": kind, "md": md}
    return results


def _assemble_pdf_result(
    *,
    total_pages: int,
    pages_map: dict[int, dict[str, str]],
    merge_ranges_fn: Callable[[list[tuple[int, int]]], list[str]],
    cancelled: bool,
) -> tuple[str, dict[str, int], list[str]]:
    sections: list[str] = []
    missing_pages: list[tuple[int, int]] = []
    counts = {"digital": 0, "ocr": 0, "blank": 0}
    for page_no in range(1, total_pages + 1):
        entry = pages_map.get(page_no)
        kind = entry.get("kind", "missing") if entry else "missing"
        if kind in counts:
            counts[kind] += 1
            md = entry.get("md", "") if entry else ""
            if md:
                sections.append(md)
        elif not cancelled:
            missing_pages.append((page_no, page_no))
    return "\n\n".join(sections).strip(), counts, merge_ranges_fn(missing_pages)


def _invoke_progress(
    callback: Callable[[int, int, int, int], None] | None,
    done_pages: int,
    total_pages: int,
    resumed_pages: int,
    batch_idx: int,
) -> None:
    if callback is None:
        return
    try:
        callback(done_pages, total_pages, resumed_pages, batch_idx)
    except Exception as exc:
        logger.warning("Lỗi gọi progress_callback OCR tại lô %d: %s", batch_idx, exc)


def _init_ocr_checkpoint(
    pdf_path: Path,
    *,
    eff_dpi: int,
    eff_lang: str,
    force_ocr_all_pages: bool,
    eff_use_cp: bool,
    checkpoint_dir: Path | None,
    total_pages: int,
) -> tuple[Path | None, dict[int, dict[str, str]], int]:
    if not eff_use_cp:
        return None, {}, 0
    file_sha = compute_file_sha256(pdf_path)
    cp_path = get_ocr_checkpoint_path(
        file_sha,
        dpi=eff_dpi,
        lang=eff_lang,
        force_ocr_all_pages=force_ocr_all_pages,
        checkpoint_dir=checkpoint_dir,
    )
    pages_map = load_ocr_checkpoint(cp_path)
    resumed_pages = sum(1 for pno in pages_map if 1 <= pno <= total_pages)
    return cp_path, pages_map, resumed_pages


def _finalize_pdf_ocr_report(
    *,
    pdf_path: Path,
    repo: Path | None,
    tessdata: Path,
    binary: Path,
    eff_dpi: int,
    eff_lang: str,
    total_pages: int,
    counts: dict[str, int],
    missing_strs: list[str],
    eff_workers: int,
    eff_batch: int,
    eff_use_cp: bool,
    cp_path: Path | None,
    resumed_pages: int,
    cancelled: bool,
    started_at: float,
) -> dict[str, Any]:
    content_pages = counts["digital"] + counts["ocr"]
    covered_pages = (content_pages + counts["blank"]) if content_pages > 0 else 0
    is_complete = (not cancelled) and len(missing_strs) == 0 and content_pages > 0
    cp_deleted = delete_ocr_checkpoint(cp_path) if (is_complete and eff_use_cp and cp_path is not None) else False
    report: dict[str, Any] = {
        "file_name": pdf_path.name,
        "engine": "tesseract_mcp_ocr",
        "repo_dir": str(repo or ""),
        "tessdata_dir": str(tessdata),
        "binary_path": str(binary),
        "dpi": eff_dpi,
        "lang": eff_lang,
        "total_pages": total_pages,
        "target_pages": total_pages,
        "covered_pages": covered_pages,
        "digital_pages": counts["digital"],
        "ocr_pages": counts["ocr"],
        "blank_pages": counts["blank"],
        "missing_page_ranges": missing_strs,
        "failed_batches": [{"range": r, "reason": "unreadable_scan_page"} for r in missing_strs],
        "truncated_by_max_batches": False,
        "is_complete": is_complete,
        "coverage_ratio": round(covered_pages / max(1, total_pages), 4),
        "workers_used": eff_workers,
        "checkpoint_batch_pages": eff_batch,
        "checkpoint_enabled": eff_use_cp,
        "checkpoint_path": str(cp_path) if (cp_path is not None and cp_path.exists()) else "",
        "checkpoint_deleted": cp_deleted,
        "resumed_pages": resumed_pages,
        "cancelled": cancelled,
        "latency_ms": round((time.perf_counter() - started_at) * 1000.0, 1),
    }
    if content_pages > 0 and not cancelled:
        record_trace_event(
            "pdf_ocr",
            payload={**report, "provider": "tesseract_mcp", "model": f"tesseract:{eff_lang}@{eff_dpi}dpi", "prompt_tokens": 0, "output_tokens": 0, "total_tokens": 0},
        )
    return report


def run_parallel_checkpointed_pdf_ocr(
    *,
    pdf_path: Path,
    dpi: int,
    lang: str,
    binary: Path,
    tessdata: Path,
    repo: Path | None,
    min_digital_chars: int = 80,
    force_ocr_all_pages: bool = False,
    max_workers: int = 0,
    batch_pages: int = 0,
    use_checkpoint: bool | None = None,
    checkpoint_dir: Path | None = None,
    progress_callback: Callable[[int, int, int, int], None] | None = None,
    cancel_event: threading.Event | None = None,
    extract_digital_texts_fn: Callable[[Path], list[str]],
    open_pdf_fn: Callable[[Path], tuple[Any | None, Any | None, int]],
    render_page_fn: Callable[..., Any],
    ocr_pil_fn: Callable[..., tuple[str, float]],
    format_md_fn: Callable[[str], str],
    count_alnum_fn: Callable[[str], int],
    merge_ranges_fn: Callable[[list[tuple[int, int]]], list[str]],
) -> tuple[str, dict[str, Any]]:
    """Thực thi OCR PDF đa luồng theo từng lô kèm checkpoint/resume nguyên tử."""
    t0 = time.perf_counter()
    settings = get_settings()
    eff_dpi = max(150, min(450, int(dpi or settings.tesseract_dpi or 300)))
    eff_lang = lang.strip() or settings.tesseract_lang
    eff_workers = max(1, min(8, int(max_workers or settings.tesseract_max_workers or 3)))
    eff_batch = max(1, min(200, int(batch_pages or settings.tesseract_checkpoint_batch_pages or 25)))
    eff_use_cp = settings.tesseract_enable_checkpoint if use_checkpoint is None else bool(use_checkpoint)

    digital_texts = extract_digital_texts_fn(pdf_path)
    pdf_doc, pypdf_reader, total_pages = open_pdf_fn(pdf_path)
    if total_pages <= 0:
        return "", {
            "file_name": pdf_path.name,
            "engine": "tesseract_mcp_ocr",
            "total_pages": 0,
            "is_complete": True,
            "coverage_ratio": 1.0,
            "workers_used": eff_workers,
            "checkpoint_batch_pages": eff_batch,
            "resumed_pages": 0,
            "cancelled": False,
        }

    cp_path, pages_map, resumed_pages = _init_ocr_checkpoint(
        pdf_path,
        eff_dpi=eff_dpi,
        eff_lang=eff_lang,
        force_ocr_all_pages=force_ocr_all_pages,
        eff_use_cp=eff_use_cp,
        checkpoint_dir=checkpoint_dir,
        total_pages=total_pages,
    )
    cp_meta = {"file_name": pdf_path.name, "total_pages": total_pages, "dpi": eff_dpi, "lang": eff_lang}
    cancelled = False
    batch_idx = 0

    try:
        for start0 in range(0, total_pages, eff_batch):
            if cancel_event is not None and cancel_event.is_set():
                cancelled = True
                break
            batch_idx += 1
            batch_indices = list(range(start0, min(total_pages, start0 + eff_batch)))
            ocr_tasks, batch_res = _prepare_batch_tasks(
                batch_indices,
                total_pages=total_pages,
                digital_texts=digital_texts,
                pages_map=pages_map,
                pdf_doc=pdf_doc,
                pypdf_reader=pypdf_reader,
                eff_dpi=eff_dpi,
                min_digital_chars=min_digital_chars,
                force_ocr_all_pages=force_ocr_all_pages,
                render_page_fn=render_page_fn,
                format_md_fn=format_md_fn,
                count_alnum_fn=count_alnum_fn,
            )
            ocr_res = _execute_ocr_tasks(
                ocr_tasks,
                eff_workers=eff_workers,
                binary=binary,
                tessdata=tessdata,
                eff_lang=eff_lang,
                total_pages=total_pages,
                ocr_pil_fn=ocr_pil_fn,
                format_md_fn=format_md_fn,
            )
            ocr_tasks.clear()
            pages_map.update(batch_res)
            pages_map.update(ocr_res)

            if cp_path is not None:
                save_ocr_checkpoint(cp_path, pages_map, cp_meta)
            done_now = sum(1 for pno in range(1, total_pages + 1) if pno in pages_map)
            _invoke_progress(progress_callback, done_now, total_pages, resumed_pages, batch_idx)
    finally:
        if pdf_doc is not None and hasattr(pdf_doc, "close"):
            pdf_doc.close()

    md_text, counts, missing_strs = _assemble_pdf_result(
        total_pages=total_pages,
        pages_map=pages_map,
        merge_ranges_fn=merge_ranges_fn,
        cancelled=cancelled,
    )
    report = _finalize_pdf_ocr_report(
        pdf_path=pdf_path,
        repo=repo,
        tessdata=tessdata,
        binary=binary,
        eff_dpi=eff_dpi,
        eff_lang=eff_lang,
        total_pages=total_pages,
        counts=counts,
        missing_strs=missing_strs,
        eff_workers=eff_workers,
        eff_batch=eff_batch,
        eff_use_cp=eff_use_cp,
        cp_path=cp_path,
        resumed_pages=resumed_pages,
        cancelled=cancelled,
        started_at=t0,
    )
    return md_text, report


class OcrJobManager:
    """Quản lý tác vụ OCR nền (thread-safe, lưu trạng thái JSON dưới `outputs/_ocr_jobs/`)."""

    def __init__(self, jobs_dir: Path | None = None) -> None:
        self._lock = threading.RLock()
        self._jobs_dir_override = jobs_dir
        self._jobs: dict[str, dict[str, Any]] = {}
        self._cancel_events: dict[str, threading.Event] = {}

    @property
    def jobs_dir(self) -> Path:
        return self._jobs_dir_override or (get_settings().resolved_output_dir / "_ocr_jobs")

    def _job_path(self, job_id: str) -> Path:
        safe_id = "".join(ch for ch in str(job_id) if ch.isalnum() or ch in ("_", "-"))
        return self.jobs_dir / f"{safe_id}.json"

    def _persist(self, job: dict[str, Any]) -> None:
        job["updated_at"] = _utc_now_iso()
        try:
            _atomic_write_json(self._job_path(job["job_id"]), job)
        except Exception as exc:
            logger.warning("Không lưu được trạng thái OCR job '%s': %s", job.get("job_id"), exc)

    def _update(self, job_id: str, **fields: Any) -> dict[str, Any]:
        with self._lock:
            job = self._jobs[job_id]
            job.update(fields)
            self._persist(job)
            return dict(job)

    def start_job(
        self,
        *,
        source_type: str,
        file_id_or_path: str,
        bucket_id: str = "",
        dpi: int = 0,
        lang: str = "",
        force_ocr_all_pages: bool = False,
        ingest_to_rag: bool = True,
        max_workers: int = 0,
        batch_pages: int = 0,
        file_name: str = "",
        total_size_bytes: int = 0,
    ) -> dict[str, Any]:
        settings = get_settings()
        stype = (source_type or "local").strip().lower()
        if stype not in ("local", "drive"):
            raise ValueError("`source_type` chỉ nhận 'drive' hoặc 'local'.")
        job_id = f"ocr_{uuid4().hex[:12]}"
        eff_workers = max(1, min(8, int(max_workers or settings.tesseract_max_workers or 3)))
        eff_batch = max(1, min(200, int(batch_pages or settings.tesseract_checkpoint_batch_pages or 25)))
        eff_dpi = max(150, min(450, int(dpi or settings.tesseract_dpi or 300)))
        eff_lang = (lang or "").strip() or settings.tesseract_lang
        resolved_name = file_name.strip() or (
            Path(file_id_or_path).name if stype == "local" else str(file_id_or_path).strip()
        )
        now = _utc_now_iso()
        job: dict[str, Any] = {
            "job_id": job_id,
            "source_type": stype,
            "file_name": resolved_name,
            "file_id_or_path": str(file_id_or_path).strip(),
            "bucket_id": bucket_id.strip(),
            "dpi": eff_dpi,
            "lang": eff_lang,
            "force_ocr_all_pages": bool(force_ocr_all_pages),
            "ingest_to_rag": bool(ingest_to_rag),
            "status": "queued",
            "current_page": 0,
            "total_pages": 0,
            "percent": 0.0,
            "resumed_pages": 0,
            "workers_used": eff_workers,
            "batch_pages": eff_batch,
            "batch_idx": 0,
            "elapsed_seconds": 0.0,
            "eta_seconds": None,
            "chunks_added": 0,
            "char_count": 0,
            "ocr_report": {},
            "markdown_preview": "",
            "error": "",
            "total_size_bytes": int(total_size_bytes),
            "created_at": now,
            "updated_at": now,
            "finished_at": "",
        }
        cancel_ev = threading.Event()
        with self._lock:
            self._jobs[job_id] = job
            self._cancel_events[job_id] = cancel_ev
            self._persist(job)
            snapshot = dict(job)

        worker = threading.Thread(
            target=self._run_job_thread,
            args=(job_id, cancel_ev),
            name=f"tesseract-ocr-{job_id}",
            daemon=True,
        )
        worker.start()
        return snapshot

    def _run_job_thread(self, job_id: str, cancel_ev: threading.Event) -> None:
        t0 = time.perf_counter()
        job = self.get_job(job_id) or {}
        try:
            local_path = self._resolve_source_path(job_id, job)
            if cancel_ev.is_set():
                self._mark_cancelled(job_id, t0, {})
                return

            self._update(job_id, status="running", file_name=local_path.name)
            md_text, rep = self._execute_conversion(job_id, local_path, job, t0, cancel_ev)

            if cancel_ev.is_set() or bool(rep.get("cancelled")):
                self._mark_cancelled(job_id, t0, rep)
                return
            if not md_text.strip():
                self._update(
                    job_id,
                    status="failed",
                    error="Không trích xuất được nội dung văn bản từ tài liệu.",
                    ocr_report=rep,
                    elapsed_seconds=round(time.perf_counter() - t0, 2),
                    finished_at=_utc_now_iso(),
                )
                return

            chunks_added = 0
            resolved_bucket = str(job.get("bucket_id") or "")
            if bool(job.get("ingest_to_rag", True)):
                self._update(job_id, status="ingesting", char_count=len(md_text), ocr_report=rep)
                resolved_bucket, chunks_added = self._ingest_result(
                    job=job,
                    file_name=local_path.name,
                    md_text=md_text,
                    report=rep,
                )

            self._update(
                job_id,
                status="completed",
                percent=100.0,
                current_page=int(rep.get("total_pages") or 1),
                total_pages=int(rep.get("total_pages") or 1),
                resumed_pages=int(rep.get("resumed_pages") or 0),
                chunks_added=chunks_added,
                bucket_id=resolved_bucket,
                char_count=len(md_text),
                ocr_report=rep,
                markdown_preview=md_text[:1200],
                elapsed_seconds=round(time.perf_counter() - t0, 2),
                eta_seconds=0.0,
                finished_at=_utc_now_iso(),
            )
        except Exception as exc:
            logger.exception("Tác vụ OCR nền '%s' thất bại: %s", job_id, exc)
            self._update(
                job_id,
                status="failed",
                error=str(exc),
                elapsed_seconds=round(time.perf_counter() - t0, 2),
                finished_at=_utc_now_iso(),
            )
        finally:
            with self._lock:
                self._cancel_events.pop(job_id, None)

    def _resolve_source_path(self, job_id: str, job: dict[str, Any]) -> Path:
        stype = str(job.get("source_type") or "local")
        target = str(job.get("file_id_or_path") or "")
        if stype == "drive":
            self._update(job_id, status="downloading")
            from src.tools.drive_tree_tools import GoogleDriveTreeService

            downloaded = GoogleDriveTreeService().download_file_to_local(target)
            return Path(downloaded)
        path = Path(target)
        if not path.exists():
            raise FileNotFoundError(f"Không tìm thấy tệp cần OCR: '{path}'.")
        return path

    def _execute_conversion(
        self,
        job_id: str,
        local_path: Path,
        job: dict[str, Any],
        t0: float,
        cancel_ev: threading.Event,
    ) -> tuple[str, dict[str, Any]]:
        from src.tools.tesseract_ocr_tools import (
            IMAGE_OCR_EXTENSIONS,
            ocr_image_to_markdown_tesseract,
            ocr_pdf_to_markdown_tesseract,
        )

        suffix = local_path.suffix.lower()

        def _on_progress(done_pages: int, total_pages: int, resumed: int, batch_idx: int) -> None:
            elapsed = max(0.01, time.perf_counter() - t0)
            fresh_done = max(0, done_pages - resumed)
            remaining = max(0, total_pages - done_pages)
            eta = round((elapsed / fresh_done) * remaining, 1) if fresh_done > 0 else None
            pct = round((done_pages / max(1, total_pages)) * 95.0, 1)
            self._update(
                job_id,
                current_page=done_pages,
                total_pages=total_pages,
                resumed_pages=resumed,
                batch_idx=batch_idx,
                percent=pct,
                elapsed_seconds=round(elapsed, 2),
                eta_seconds=eta,
            )

        if suffix == ".pdf":
            return ocr_pdf_to_markdown_tesseract(
                local_path,
                dpi=int(job.get("dpi") or 0),
                lang=str(job.get("lang") or ""),
                force_ocr_all_pages=bool(job.get("force_ocr_all_pages", False)),
                max_workers=int(job.get("workers_used") or 0),
                batch_pages=int(job.get("batch_pages") or 0),
                progress_callback=_on_progress,
                cancel_event=cancel_ev,
            )
        if suffix in IMAGE_OCR_EXTENSIONS:
            return ocr_image_to_markdown_tesseract(local_path, lang=str(job.get("lang") or ""))

        from src.tools.markdown_converter import convert_file_to_structured_markdown

        conv = convert_file_to_structured_markdown(local_path)
        rep = conv.ocr_report or {"engine": conv.converter_engine, "is_complete": conv.ocr_is_complete, "total_pages": 1, "covered_pages": 1}
        return conv.markdown_body, rep

    def _ingest_result(
        self,
        *,
        job: dict[str, Any],
        file_name: str,
        md_text: str,
        report: dict[str, Any],
    ) -> tuple[str, int]:
        from src.knowledge.ingestion import classify_document_to_bucket, ingest_text_to_bucket
        from src.knowledge.rag_pipeline import clear_rag_vector_cache

        stype = str(job.get("source_type") or "local")
        raw_bucket = str(job.get("bucket_id") or "").strip()
        resolved_bucket = raw_bucket or classify_document_to_bucket(
            path_hint=str(job.get("file_id_or_path") or ""),
            file_name=file_name,
            text_preview=md_text[:2500],
        )
        extra_meta: dict[str, Any] = {
            "converter_engine": str(report.get("engine") or "tesseract_mcp_ocr"),
            "ocr_source_type": stype,
            "ocr_total_pages": int(report.get("total_pages") or 1),
            "ocr_covered_pages": int(report.get("covered_pages") or 1),
            "ocr_is_complete": bool(report.get("is_complete", True)),
            "ocr_missing_pages": list(report.get("missing_page_ranges") or []),
            "ocr_job_id": str(job.get("job_id") or ""),
        }
        if stype == "drive":
            extra_meta["drive_file_id"] = str(job.get("file_id_or_path") or "").strip()

        chunks_added = ingest_text_to_bucket(
            raw_text=md_text,
            source_name=file_name,
            bucket_id=resolved_bucket,
            extra_metadata=extra_meta,
            caller_agent="librarian",
        )
        clear_rag_vector_cache()
        return resolved_bucket, chunks_added

    def _mark_cancelled(self, job_id: str, t0: float, report: dict[str, Any]) -> None:
        self._update(
            job_id,
            status="cancelled",
            ocr_report=report,
            elapsed_seconds=round(time.perf_counter() - t0, 2),
            eta_seconds=None,
            finished_at=_utc_now_iso(),
        )

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            if job_id in self._jobs:
                return dict(self._jobs[job_id])
        jpath = self._job_path(job_id)
        if not jpath.is_file():
            return None
        try:
            data = json.loads(jpath.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else None
        except Exception as exc:
            logger.warning("Không đọc được file trạng thái OCR job '%s': %s", jpath.name, exc)
            return None

    def list_jobs(self, limit: int = 20) -> list[dict[str, Any]]:
        safe_limit = max(1, min(100, int(limit or 20)))
        items_by_id: dict[str, dict[str, Any]] = {}
        jdir = self.jobs_dir
        if jdir.is_dir():
            for fp in jdir.glob("*.json"):
                try:
                    data = json.loads(fp.read_text(encoding="utf-8"))
                    if isinstance(data, dict) and data.get("job_id"):
                        items_by_id[str(data["job_id"])] = data
                except Exception as exc:
                    logger.debug("Bỏ qua file OCR job hỏng '%s': %s", fp.name, exc)
        with self._lock:
            for jid, jdata in self._jobs.items():
                items_by_id[jid] = dict(jdata)
        ordered = sorted(items_by_id.values(), key=lambda x: str(x.get("created_at") or ""), reverse=True)
        return ordered[:safe_limit]

    def cancel_job(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            ev = self._cancel_events.get(job_id)
            if job is None:
                return self.get_job(job_id)
            if ev is not None:
                ev.set()
            if str(job.get("status")) in _ACTIVE_JOB_STATUSES:
                job["status"] = "cancelling"
                self._persist(job)
            return dict(job)


_GLOBAL_JOB_MANAGER: OcrJobManager | None = None
_GLOBAL_JOB_LOCK = threading.Lock()


def get_ocr_job_manager() -> OcrJobManager:
    global _GLOBAL_JOB_MANAGER
    with _GLOBAL_JOB_LOCK:
        if _GLOBAL_JOB_MANAGER is None:
            _GLOBAL_JOB_MANAGER = OcrJobManager()
        return _GLOBAL_JOB_MANAGER
