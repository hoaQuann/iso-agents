"""Structured JSONL Telemetry siêu nhẹ + tùy chọn HTTP Langfuse exporter (0 dependency ngoài).

- Ghi 1 dòng JSON gọn vào `outputs/traces/YYYY-MM-DD.jsonl` cho các sự kiện vận hành:
  `chat_turn`, `workflow_plan`, `workflow_execute`, `workflow_doc`, `qa_critic`,
  `pdf_ocr`, `python_tool_run`, `coherence_review`.
- Tự động xoay & xóa file JSONL quá `TRACE_RETENTION_DAYS` (mặc định 30 ngày), tối đa 1 lần/ngày/thư mục.
- Nếu đặt `LANGFUSE_ENABLED=true` kèm `LANGFUSE_PUBLIC_KEY` & `LANGFUSE_SECRET_KEY`, tự đẩy
  `trace-create` bất đồng bộ (daemon thread, timeout 5s) tới `{LANGFUSE_HOST}/api/public/ingestion`
  qua `httpx` thuần (không cài SDK nặng để giữ gói Vercel `< 120 MB`).
- KHÔNG lưu raw secrets hay toàn văn dữ liệu nhạy cảm của khách hàng.
"""

from __future__ import annotations

import base64
from datetime import date, datetime, timedelta, timezone
import json
import logging
from pathlib import Path
import re
import threading
from typing import Any
from uuid import uuid4

from src.core.settings import get_settings

logger = logging.getLogger("iso_agent.telemetry")

_TRACE_FILENAME_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.jsonl$")
_LAST_PRUNE_DATE: dict[str, date] = {}


def _trace_dir() -> Path:
    d = get_settings().resolved_output_dir / "traces"
    d.mkdir(parents=True, exist_ok=True)
    return d


def prune_old_traces(
    *,
    retention_days: int | None = None,
    trace_dir: Path | None = None,
    today: date | None = None,
) -> int:
    """Xóa các tệp trace `YYYY-MM-DD.jsonl` cũ hơn `retention_days` (mặc định 30 ngày). Trả về số tệp đã xóa."""
    settings = get_settings()
    days = int(
        retention_days
        if retention_days is not None
        else getattr(settings, "trace_retention_days", 30)
    )
    if days <= 0:
        return 0
    out_dir = trace_dir or (settings.resolved_output_dir / "traces")
    if not out_dir.exists():
        return 0

    ref_day = today or date.today()
    cutoff = ref_day - timedelta(days=days)
    removed = 0
    for fp in out_dir.glob("*.jsonl"):
        m = _TRACE_FILENAME_RE.match(fp.name)
        if not m:
            continue
        try:
            fdate = date.fromisoformat(m.group(1))
        except ValueError:
            continue
        if fdate < cutoff:
            try:
                fp.unlink(missing_ok=True)
                removed += 1
            except Exception as exc:
                logger.debug("Không xóa được trace cũ '%s': %s", fp.name, exc)
    return removed


def _maybe_prune_once_per_day(out_dir: Path, today: date) -> None:
    key = str(out_dir.resolve())
    if _LAST_PRUNE_DATE.get(key) == today:
        return
    _LAST_PRUNE_DATE[key] = today
    removed = prune_old_traces(trace_dir=out_dir, today=today)
    if removed > 0:
        logger.info("Đã tự dọn %d tệp JSONL trace quá hạn tại '%s'.", removed, out_dir)


def _build_langfuse_ingestion_batch(event_type: str, record: dict[str, Any]) -> dict[str, Any]:
    """Đóng gói chuẩn Langfuse Public Ingestion API (`POST /api/public/ingestion`, `trace-create`)."""
    now_utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    trace_id = uuid4().hex
    meta = {k: v for k, v in record.items() if k not in ("ts", "event")}
    session_id = str(meta.get("session_id") or meta.get("task_id") or "") or None
    body: dict[str, Any] = {
        "id": trace_id,
        "timestamp": now_utc,
        "name": str(event_type),
        "metadata": meta,
        "tags": ["iso-agent-platform", str(event_type)],
    }
    if session_id:
        body["sessionId"] = session_id
    return {
        "batch": [
            {
                "id": uuid4().hex,
                "timestamp": now_utc,
                "type": "trace-create",
                "body": body,
            }
        ]
    }


def _send_langfuse_batch_sync(
    *,
    host: str,
    public_key: str,
    secret_key: str,
    batch_payload: dict[str, Any],
    timeout_seconds: float = 5.0,
) -> bool:
    """Gửi 1 batch sự kiện tới Langfuse HTTP API bằng `httpx` (không ném ngoại lệ ra luồng chính)."""
    try:
        import httpx

        url = f"{host.rstrip('/')}/api/public/ingestion"
        token = base64.b64encode(f"{public_key}:{secret_key}".encode("utf-8")).decode("ascii")
        headers = {
            "Authorization": f"Basic {token}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=timeout_seconds) as client:
            resp = client.post(url, json=batch_payload, headers=headers)
            return 200 <= resp.status_code < 300
    except Exception as exc:
        logger.debug("Langfuse HTTP export bỏ qua (lỗi kết nối/timeout): %s", exc)
        return False


def _maybe_export_to_langfuse_async(event_type: str, record: dict[str, Any]) -> None:
    """Bật đẩy Langfuse ở daemon thread CHỈ KHI `LANGFUSE_ENABLED=true` và đủ cặp khóa."""
    settings = get_settings()
    if not bool(getattr(settings, "langfuse_enabled", False)):
        return
    pk = str(getattr(settings, "langfuse_public_key", "") or "").strip()
    sk = str(getattr(settings, "langfuse_secret_key", "") or "").strip()
    host = str(getattr(settings, "langfuse_host", "") or "").strip()
    if not (pk and sk and host):
        return
    batch_payload = _build_langfuse_ingestion_batch(event_type, record)
    threading.Thread(
        target=_send_langfuse_batch_sync,
        kwargs={
            "host": host,
            "public_key": pk,
            "secret_key": sk,
            "batch_payload": batch_payload,
        },
        daemon=True,
        name=f"langfuse-tx-{event_type[:14]}",
    ).start()


def record_trace_event(
    event_type: str,
    *,
    payload: dict[str, Any] | None = None,
    trace_dir: Path | None = None,
) -> Path | None:
    """Ghi bền 1 sự kiện JSONL vào `traces/YYYY-MM-DD.jsonl` (+ tùy chọn đẩy Langfuse nền; không bao giờ crash luồng chính)."""
    settings = get_settings()
    if not getattr(settings, "enable_trace_log", True):
        return None
    try:
        now = datetime.now()
        out_dir = trace_dir or _trace_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        _maybe_prune_once_per_day(out_dir, now.date())

        fpath = out_dir / f"{now.strftime('%Y-%m-%d')}.jsonl"
        record: dict[str, Any] = {
            "ts": now.isoformat(timespec="milliseconds"),
            "event": str(event_type),
            **(payload or {}),
        }
        line = json.dumps(record, ensure_ascii=False, default=str)
        with fpath.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")

        _maybe_export_to_langfuse_async(event_type, record)
        return fpath
    except Exception:
        return None


def read_recent_traces(
    *,
    limit: int = 30,
    event_type: str = "",
    trace_dir: Path | None = None,
) -> list[dict[str, Any]]:
    """Đọc các dòng trace JSONL mới nhất (giới hạn `limit` bản ghi, mới nhất đứng trước)."""
    cap = max(1, min(200, int(limit or 30)))
    try:
        out_dir = trace_dir or (get_settings().resolved_output_dir / "traces")
        if not out_dir.exists():
            return []
        files = sorted(out_dir.glob("*.jsonl"), reverse=True)
        collected: list[dict[str, Any]] = []
        for fpath in files:
            lines = fpath.read_text(encoding="utf-8", errors="replace").splitlines()
            for raw in reversed(lines):
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except Exception:
                    continue
                if event_type and str(obj.get("event", "")) != event_type:
                    continue
                collected.append(obj)
                if len(collected) >= cap:
                    return collected
        return collected
    except Exception:
        return []
