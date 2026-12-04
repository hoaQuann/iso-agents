"""Structured JSONL Telemetry siêu nhẹ (P2.2 — 0 dependency ngoài, sẵn sàng nâng cấp lên Langfuse).

Ghi 1 dòng JSON gọn vào `outputs/traces/YYYY-MM-DD.jsonl` cho mỗi lượt chat & sự kiện vận hành quan trọng:
độ trễ (`latency_ms`), `provider`/`model`, `routed_buckets`, điểm chunk RAG cao nhất, `tool_calls_used`,
cờ `fallback_triggered` và thông điệp lỗi (nếu có). KHÔNG lưu raw secrets hay nội dung riêng tư đầy đủ.
"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

from src.core.settings import get_settings


def _trace_dir() -> Path:
    d = get_settings().resolved_output_dir / "traces"
    d.mkdir(parents=True, exist_ok=True)
    return d


def record_trace_event(
    event_type: str,
    *,
    payload: dict[str, Any] | None = None,
    trace_dir: Path | None = None,
) -> Path | None:
    """Ghi bền 1 sự kiện JSONL vào `traces/YYYY-MM-DD.jsonl` (không bao giờ ném lỗi làm gián đoạn luồng chính)."""
    settings = get_settings()
    if not getattr(settings, "enable_trace_log", True):
        return None
    try:
        now = datetime.now()
        out_dir = trace_dir or _trace_dir()
        out_dir.mkdir(parents=True, exist_ok=True)
        fpath = out_dir / f"{now.strftime('%Y-%m-%d')}.jsonl"
        record: dict[str, Any] = {
            "ts": now.isoformat(timespec="milliseconds"),
            "event": str(event_type),
            **(payload or {}),
        }
        line = json.dumps(record, ensure_ascii=False, default=str)
        with fpath.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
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
