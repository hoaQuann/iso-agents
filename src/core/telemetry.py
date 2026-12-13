"""Structured JSONL Telemetry siêu nhẹ + tùy chọn HTTP Langfuse exporter (0 dependency ngoài).

- Ghi 1 dòng JSON gọn vào `outputs/traces/YYYY-MM-DD.jsonl` cho 20 loại sự kiện vận hành
  (`chat_turn`, `workflow_plan`, `workflow_execute`, `workflow_doc`, `qa_critic`,
  `pdf_ocr`, `python_tool_run`, `coherence_review`, `learning_governor`, `web_research`,
  `housekeeping`, `secretary_report`, `autonomous_research`, v.v.).
- Tự động xoay & xóa file JSONL quá `TRACE_RETENTION_DAYS` (mặc định 30 ngày), tối đa 1 lần/ngày/thư mục.
- Nếu đặt `LANGFUSE_ENABLED=true` kèm `LANGFUSE_PUBLIC_KEY` & `LANGFUSE_SECRET_KEY`, tự đẩy
  span OpenTelemetry **OTLP/HTTP JSON** bất đồng bộ (daemon thread, timeout 5s) tới
  `{LANGFUSE_BASE_URL|LANGFUSE_HOST}/api/public/otel/v1/traces` qua `httpx` thuần
  (tương thích Langfuse Cloud sau mốc đóng API v3 ngày 16/11/2026; không cài SDK nặng để giữ gói Vercel `< 120 MB`).
- KHÔNG lưu raw secrets hay toàn văn dữ liệu nhạy cảm của khách hàng.
"""

from __future__ import annotations

import base64
from datetime import date, datetime, timedelta
import json
import logging
from pathlib import Path
import re
import secrets
import threading
import time
from typing import Any

from src import __version__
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


def _otlp_any_value(val: Any) -> dict[str, Any]:
    """Chuyển đổi giá trị Python sang kiểu AnyValue chuẩn OTLP/HTTP JSON."""
    if isinstance(val, bool):
        return {"boolValue": val}
    if isinstance(val, int):
        return {"intValue": str(val)}
    if isinstance(val, float):
        return {"doubleValue": val}
    if isinstance(val, str):
        return {"stringValue": val[:500]}
    return {"stringValue": json.dumps(val, ensure_ascii=False, default=str)[:800]}


def _build_langfuse_otlp_payload(event_type: str, record: dict[str, Any]) -> dict[str, Any]:
    """Đóng gói 1 sự kiện telemetry sang OpenTelemetry OTLP/HTTP JSON (`POST /api/public/otel/v1/traces`)."""
    trace_id = secrets.token_hex(16)  # 128-bit W3C traceId (32 hex)
    span_id = secrets.token_hex(8)    # 64-bit spanId (16 hex)
    end_ns = time.time_ns()
    meta = {k: v for k, v in record.items() if k not in ("ts", "event")}
    lat_ms = meta.get("latency_ms")
    dur_ns = max(1_000_000, int(float(lat_ms) * 1_000_000)) if isinstance(lat_ms, (int, float)) and lat_ms > 0 else 1_000_000
    start_ns = max(0, end_ns - dur_ns)

    tags = ["iso-agent-platform", str(event_type)]
    for tag_key in ("channel", "provider"):
        tv = str(meta.get(tag_key) or "").strip()
        if tv and tv not in tags:
            tags.append(tv)

    attrs: list[dict[str, Any]] = [
        {"key": "langfuse.trace.name", "value": {"stringValue": str(event_type)}},
        {"key": "langfuse.observation.type", "value": {"stringValue": "span"}},
        {
            "key": "langfuse.trace.tags",
            "value": {"arrayValue": {"values": [{"stringValue": t} for t in tags]}},
        },
    ]
    session_id = str(meta.get("session_id") or meta.get("task_id") or "").strip()
    if session_id:
        attrs.append({"key": "langfuse.session.id", "value": {"stringValue": session_id}})
    model_name = str(meta.get("model") or "").strip()
    if model_name:
        attrs.append({"key": "gen_ai.request.model", "value": {"stringValue": model_name}})

    for src_key, otlp_key in (
        ("prompt_tokens", "gen_ai.usage.input_tokens"),
        ("completion_tokens", "gen_ai.usage.output_tokens"),
        ("total_tokens", "gen_ai.usage.total_tokens"),
    ):
        raw_tok = meta.get(src_key)
        if isinstance(raw_tok, (int, float)) and not isinstance(raw_tok, bool) and int(raw_tok) > 0:
            attrs.append({"key": otlp_key, "value": {"intValue": str(int(raw_tok))}})

    for mk, mv in meta.items():
        if mv is None:
            continue
        safe_key = re.sub(r"[^0-9A-Za-z_.-]+", "_", str(mk))
        attrs.append({"key": f"langfuse.trace.metadata.{safe_key}", "value": _otlp_any_value(mv)})

    # Tự gắn trạng thái lỗi (code=2) cho sự kiện thất bại/chưa trọn vẹn để nổi bật trên Langfuse UI
    is_err = (
        meta.get("ok") is False
        or meta.get("qa_passed_all") is False
        or meta.get("qa_passed") is False
        or meta.get("is_complete") is False
    )
    status_obj: dict[str, Any] = {"code": 2, "message": str(meta.get("error") or "incomplete_or_failed")[:200]} if is_err else {"code": 1}

    return {
        "resourceSpans": [
            {
                "resource": {
                    "attributes": [
                        {"key": "service.name", "value": {"stringValue": "iso-agent-platform"}},
                        {"key": "service.version", "value": {"stringValue": __version__}},
                    ]
                },
                "scopeSpans": [
                    {
                        "scope": {"name": "iso_agent.telemetry", "version": __version__},
                        "spans": [
                            {
                                "traceId": trace_id,
                                "spanId": span_id,
                                "name": str(event_type),
                                "kind": 1,
                                "startTimeUnixNano": str(start_ns),
                                "endTimeUnixNano": str(end_ns),
                                "attributes": attrs,
                                "status": status_obj,
                            }
                        ],
                    }
                ],
            }
        ]
    }


def _send_langfuse_otlp_sync(
    *,
    host: str,
    public_key: str,
    secret_key: str,
    otlp_payload: dict[str, Any],
    timeout_seconds: float = 5.0,
) -> bool:
    """Gửi 1 span OTLP/HTTP JSON tới Langfuse (`POST /api/public/otel/v1/traces`, không ném ngoại lệ)."""
    try:
        import httpx

        url = f"{host.rstrip('/')}/api/public/otel/v1/traces"
        token = base64.b64encode(f"{public_key}:{secret_key}".encode("utf-8")).decode("ascii")
        headers = {
            "Authorization": f"Basic {token}",
            "Content-Type": "application/json",
        }
        with httpx.Client(timeout=timeout_seconds) as client:
            resp = client.post(url, json=otlp_payload, headers=headers)
            if not (200 <= resp.status_code < 300):
                logger.debug("Langfuse OTLP export HTTP %s.", resp.status_code)
                return False
            return True
    except Exception as exc:
        logger.debug("Langfuse OTLP export bỏ qua (lỗi kết nối/timeout): %s", exc)
        return False


def _maybe_export_to_langfuse_async(event_type: str, record: dict[str, Any]) -> None:
    """Bật đẩy Langfuse OTLP/HTTP ở daemon thread CHỈ KHI `LANGFUSE_ENABLED=true` và đủ cặp khóa."""
    settings = get_settings()
    if not bool(getattr(settings, "langfuse_enabled", False)):
        return
    pk = str(getattr(settings, "langfuse_public_key", "") or "").strip()
    sk = str(getattr(settings, "langfuse_secret_key", "") or "").strip()
    host = str(getattr(settings, "effective_langfuse_host", "") or getattr(settings, "langfuse_host", "") or "").strip()
    if not (pk and sk and host):
        return
    otlp_payload = _build_langfuse_otlp_payload(event_type, record)
    threading.Thread(
        target=_send_langfuse_otlp_sync,
        kwargs={
            "host": host,
            "public_key": pk,
            "secret_key": sk,
            "otlp_payload": otlp_payload,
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

def emit_agent_flow(
    task_id: str,
    node_id: str,
    status: str,
    *,
    view: str = "iso_pipeline",
    edge_from: str | None = None,
    edge_to: str | None = None,
    meta: dict[str, Any] | None = None,
) -> None:
    """Cầu nối thread-safe từ Telemetry sang LiveGraphBus."""
    try:
        from src.core.live_graph_bus import live_graph_bus

        live_graph_bus.emit_sync(
            task_id=task_id,
            node_id=node_id,
            status=status,
            view=view,
            edge_from=edge_from,
            edge_to=edge_to,
            meta=meta,
        )
    except Exception as exc:
        logger.debug("Bỏ qua lỗi emit_agent_flow(%s/%s): %s", task_id, node_id, exc)
