"""Tầng 3 — Thư ký Vận hành & Báo cáo KPI (`Secretary / Operations Reporter`).

Quyền hạn nghiêm ngặt (Read-Only trên traces/DB/eval, CHỈ ghi vào `outputs/reports/`):
- Thu thập số liệu từ JSONL traces (`outputs/traces/YYYY-MM-DD.jsonl`), SQLite/PostgreSQL
  (`rag_chunks`, `web_crawl_registry`, `web_source_approval_queue`, `knowledge_staging_buffer`,
  `python_tool_versions`, `tool_failure_events`, `skill_metrics_snapshots`,
  `skill_failure_clusters`, `learning_audit_reports`, `code_improvement_proposals`,
  `generated_documents`), và `HardwareProfiler`.
- Tính đầy đủ 6 nhóm KPI chuẩn kèm phân loại 4 nhãn `token_status`
  (`measured` | `local_ollama_unmetered` | `non_llm_event` | `legacy_missing`) —
  TUYỆT ĐỐI KHÔNG đưa bản ghi `0`/thiếu vào mẫu số tính `avg_total_tokens` Cloud LLM.
- Xuất 3 tệp nhẹ (0 `matplotlib`/`plotly` — bảo vệ trần `< 120 MB` Vercel):
  1. `outputs/reports/ops_report_YYYY-MM-DD.md` (Unicode NFC + Mermaid `pie` & `xychart-beta`, 0 thẻ HTML)
  2. `outputs/reports/ops_report_YYYY-MM-DD.json` (payload chuẩn cho Web SPA SVG/Canvas)
  3. `outputs/reports/ops_kpis_timeseries.csv` (chuỗi thời gian cuộn idempotent theo ngày)
- Cung cấp hàm phân loại & gom nhóm tồn đọng `code_improvement_proposals` theo `P0/P1/P2` (`dry_run=True` mặc định).
"""

from __future__ import annotations

import csv
from datetime import date, datetime, timedelta
import json
import logging
import math
import os
from pathlib import Path
from typing import Any

from src.agents.skill_evolution_engine import summarize_qa_critic_events
from src.core.hardware_profiler import get_current_hardware_profile
from src.core.settings import get_settings
from src.core.telemetry import record_trace_event
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.web_staging_bridge import VALID_RAG_BUCKETS

logger = logging.getLogger("iso_agent.secretary_reporter")

# Định giá tham khảo Cloud Gemini Flash (USD / 1M tokens) để ước tính chi phí tương đối
DEFAULT_INPUT_USD_PER_1M = 0.15
DEFAULT_OUTPUT_USD_PER_1M = 0.60
THIN_BUCKET_THRESHOLD = 50
FIRST_PASS_QA_TARGET_PCT = 85.0

NON_LLM_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "housekeeping",
        "python_tool_run",
        "web_research",
        "skill_scorecard",
        "skill_shadow_eval",
        "secretary_report",
        "autonomous_research",
        "deep_research_discovery",
        "deep_research_refresh",
        "resource_mutex",
    }
)
LOCAL_PROVIDERS: frozenset[str] = frozenset({"ollama", "llama_cpp", "llama-server", "local", "local_ollama"})

CSV_FIELDNAMES: tuple[str, ...] = (
    "report_date",
    "window_days",
    "traces_total",
    "qa_docs_checked",
    "first_pass_qa_rate_pct",
    "final_pass_qa_rate_pct",
    "avg_retry_count",
    "latency_p50_ms",
    "latency_p95_ms",
    "measured_cloud_events",
    "legacy_missing_events",
    "local_ollama_events",
    "non_llm_events",
    "token_telemetry_coverage_pct",
    "cloud_total_tokens",
    "avg_cloud_tokens_per_event",
    "estimated_cloud_cost_usd",
    "circuit_breaker_hits",
    "rag_total_chunks",
    "rag_bge_m3_pct",
    "rag_hash_fallback_count",
    "rag_thin_buckets_count",
    "web_registry_total",
    "web_restricted_stopped",
    "source_queue_pending",
    "staging_pending",
    "python_tools_champion",
    "python_tools_quarantined",
    "tool_failures_total",
    "proposals_open_total",
    "proposals_open_p0",
    "proposals_open_p1",
    "proposals_open_p2",
    "hardware_tier",
    "ram_available_mb",
)


def _atomic_write_text(path: Path, text: str) -> None:
    """Ghi tệp UTF-8 (không BOM, NFC) nguyên tử bằng tmp + os.replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".{os.getpid()}.tmp")
    tmp.write_text(normalize_tcvn6909(text), encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _percentile(values: list[float], pct: float) -> float:
    """Tính phân vị thuần Python (0 numpy)."""
    if not values:
        return 0.0
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(float(ordered[0]), 1)
    rank = (max(0.0, min(100.0, pct)) / 100.0) * (len(ordered) - 1)
    lo = int(math.floor(rank))
    hi = int(math.ceil(rank))
    if lo == hi:
        return round(float(ordered[lo]), 1)
    frac = rank - lo
    return round(float(ordered[lo] * (1.0 - frac) + ordered[hi] * frac), 1)


def _safe_int(val: Any, default: int = 0) -> int:
    try:
        if val is None or isinstance(val, bool):
            return default
        return int(float(val))
    except (TypeError, ValueError):
        return default


def _safe_float(val: Any, default: float = 0.0) -> float:
    try:
        if val is None or isinstance(val, bool):
            return default
        return float(val)
    except (TypeError, ValueError):
        return default


def classify_trace_token_status(record: dict[str, Any]) -> str:
    """Phân loại 1 bản ghi trace vào đúng 1 trong 4 nhãn `token_status`.

    - `non_llm_event`: sự kiện thuần hệ thống / Python / crawl / housekeeping.
    - `local_ollama_unmetered`: chạy Ollama / llama.cpp cục bộ (0 USD cloud).
    - `measured`: gọi Cloud LLM có `total_tokens > 0`.
    - `legacy_missing`: sự kiện có thể gọi LLM nhưng thiếu `total_tokens` hoặc bằng `0`.
    """
    ev = str(record.get("event") or "").strip().lower()
    provider = str(record.get("provider") or "").strip().lower()
    model = str(record.get("model") or "").strip().lower()
    engine = str(record.get("engine") or "").strip().lower()
    models_used_raw = record.get("models_used")
    models_used = (
        [str(m or "").strip().lower() for m in models_used_raw if str(m or "").strip()]
        if isinstance(models_used_raw, list)
        else []
    )
    local_model_prefixes = ("ollama:", "llama_cpp:", "qwen", "llama", "bge-m3")
    is_local_model = model.startswith(local_model_prefixes) or (
        bool(models_used) and all(m.startswith(local_model_prefixes) for m in models_used)
    )
    raw_tot = record.get("total_tokens")
    tot = _safe_int(raw_tot, default=-1)

    if provider in LOCAL_PROVIDERS or engine.startswith(("ollama", "llama_cpp")) or is_local_model:
        # Luôn tách riêng Ollama/llama.cpp cục bộ (0 USD cloud), kể cả khi `eval_count`/`total_tokens` > 0!
        return "local_ollama_unmetered"
    if provider == "dry_run" and tot <= 0:
        return "non_llm_event"
    if ev in NON_LLM_EVENT_TYPES and tot <= 0:
        return "non_llm_event"
    if raw_tot is not None and tot > 0:
        return "measured"
    if ev == "learning_governor" and not record.get("llm_brief_used"):
        return "non_llm_event"
    if ev == "coherence_review" and not record.get("llm_synthesis"):
        return "non_llm_event"
    if ev == "code_advisor" and not record.get("llm_synthesis"):
        return "non_llm_event"
    if ev == "tool_evolution" and not _safe_int(record.get("llm_rounds_used"), 0):
        return "non_llm_event"
    return "legacy_missing"


def load_trace_records(trace_dir: Path, *, days: int = 30, ref_date: date | None = None) -> list[dict[str, Any]]:
    """Đọc các dòng JSONL hợp lệ trong cửa sổ `days` ngày gần nhất (không đọc file ngoài thư mục)."""
    if not trace_dir.is_dir():
        return []
    today = ref_date or date.today()
    cutoff = today - timedelta(days=max(1, int(days)) - 1)
    records: list[dict[str, Any]] = []
    for fp in sorted(trace_dir.glob("*.jsonl")):
        try:
            fdate = date.fromisoformat(fp.stem)
        except ValueError:
            continue
        if fdate < cutoff or fdate > today:
            continue
        try:
            for line in fp.read_text(encoding="utf-8", errors="replace").splitlines():
                ln = line.strip()
                if not ln:
                    continue
                try:
                    obj = json.loads(ln)
                    if isinstance(obj, dict):
                        obj.setdefault("_trace_date", fp.stem)
                        records.append(obj)
                except json.JSONDecodeError as exc:
                    logger.debug("Bỏ qua dòng trace hỏng tại %s: %s", fp.name, exc)
        except OSError as exc:
            logger.warning("Không đọc được tệp trace %s: %s", fp.name, exc)
    return records


def _table_exists(db: DualDatabaseAdapter, table_name: str) -> bool:
    if getattr(db, "is_postgres", False):
        row = db.fetchone(
            "SELECT 1 FROM information_schema.tables WHERE table_schema='public' AND table_name = ?",
            (table_name,),
        )
        return row is not None
    row = db.fetchone("SELECT 1 FROM sqlite_master WHERE type='table' AND name = ?", (table_name,))
    return row is not None


def _compute_llm_and_latency_kpis(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Nhóm KPI 3: Hiệu năng độ trễ, Circuit Breaker & Chi phí Cloud LLM theo 4 nhãn `token_status`."""
    status_counts = {
        "measured": 0,
        "local_ollama_unmetered": 0,
        "non_llm_event": 0,
        "legacy_missing": 0,
    }
    lat_all: list[float] = []
    lat_by_event: dict[str, list[float]] = {}
    event_counts: dict[str, int] = {}
    cloud_prompt = 0
    cloud_completion = 0
    cloud_total = 0
    measured_leaf_n = 0
    cb_hits = 0
    last_hk: dict[str, Any] | None = None

    for rec in records:
        ev = str(rec.get("event") or "unknown").strip()
        event_counts[ev] = event_counts.get(ev, 0) + 1
        t_status = classify_trace_token_status(rec)
        status_counts[t_status] += 1

        lat = _safe_float(rec.get("latency_ms"), default=-1.0)
        if lat >= 0:
            lat_all.append(lat)
            lat_by_event.setdefault(ev, []).append(lat)

        if t_status == "measured" and not bool(rec.get("is_rollup_span")):
            pt = max(0, _safe_int(rec.get("prompt_tokens"), 0))
            ct = max(0, _safe_int(rec.get("completion_tokens"), 0))
            tt = max(pt + ct, _safe_int(rec.get("total_tokens"), 0))
            cloud_prompt += pt
            cloud_completion += ct
            cloud_total += tt
            measured_leaf_n += 1

        err_txt = f"{rec.get('error', '')} {rec.get('note', '')} {rec.get('reason', '')}".lower()
        if rec.get("circuit_breaker_tripped") or "circuit" in err_txt or "429" in err_txt or "503" in err_txt:
            if ev != "housekeeping":
                cb_hits += 1

        if ev == "housekeeping":
            last_hk = {
                "ran_at": str(rec.get("ts") or ""),
                "dry_run": bool(rec.get("dry_run")),
                "files_removed": _safe_int(rec.get("files_removed"), 0),
                "mb_freed": _safe_float(rec.get("mb_freed"), 0.0),
                "db_rows_pruned": _safe_int(rec.get("db_rows_pruned"), 0),
            }

    measured_n = status_counts["measured"]
    cloud_denom = measured_n + status_counts["legacy_missing"]
    coverage_pct = round((measured_n / cloud_denom) * 100.0, 2) if cloud_denom > 0 else 100.0
    raw_pos_pct = round((measured_n / len(records)) * 100.0, 2) if records else 0.0
    avg_cloud_tokens = round(cloud_total / measured_leaf_n, 1) if measured_leaf_n > 0 else 0.0
    est_cost_usd = round(
        (cloud_prompt / 1_000_000.0) * DEFAULT_INPUT_USD_PER_1M
        + (cloud_completion / 1_000_000.0) * DEFAULT_OUTPUT_USD_PER_1M
        + (
            max(0, cloud_total - cloud_prompt - cloud_completion)
            / 1_000_000.0
            * ((DEFAULT_INPUT_USD_PER_1M + DEFAULT_OUTPUT_USD_PER_1M) / 2.0)
        ),
        6,
    )

    per_event_latency = {
        ev: {
            "count": len(vals),
            "p50_ms": _percentile(vals, 50),
            "p95_ms": _percentile(vals, 95),
        }
        for ev, vals in sorted(lat_by_event.items())
    }
    return {
        "traces_total": len(records),
        "event_counts": dict(sorted(event_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        "token_status_counts": status_counts,
        "token_telemetry_coverage_pct": coverage_pct,
        "all_events_positive_token_pct": raw_pos_pct,
        "cloud_prompt_tokens": cloud_prompt,
        "cloud_completion_tokens": cloud_completion,
        "cloud_total_tokens": cloud_total,
        "avg_cloud_tokens_per_measured_event": avg_cloud_tokens,
        "estimated_cloud_cost_usd": est_cost_usd,
        "latency_p50_ms": _percentile(lat_all, 50),
        "latency_p95_ms": _percentile(lat_all, 95),
        "per_event_latency": per_event_latency,
        "circuit_breaker_hits": cb_hits,
        "last_housekeeping": last_hk,
    }


def _compute_rag_and_web_kpis(db: DualDatabaseAdapter, records: list[dict[str, Any]]) -> dict[str, Any]:
    """Nhóm KPI 4: Cân bằng 7 kho RAG, tỷ lệ `ollama:bge-m3`, `rag_eval` & trạng thái `web_crawl_registry`."""
    bucket_counts: dict[str, int] = {b: 0 for b in VALID_RAG_BUCKETS}
    total_chunks = 0
    bge_count = 0
    hash_fallback_count = 0
    if _table_exists(db, "rag_chunks"):
        for row in db.fetchall("SELECT bucket, COUNT(*) FROM rag_chunks GROUP BY bucket"):
            bid = str(row[0] or "")
            cnt = int(row[1] or 0)
            bucket_counts[bid] = cnt
            total_chunks += cnt
        for row in db.fetchall("SELECT embedding_model, COUNT(*) FROM rag_chunks GROUP BY embedding_model"):
            em = str(row[0] or "").lower()
            cnt = int(row[1] or 0)
            if "hash" in em or "fallback" in em or not em:
                hash_fallback_count += cnt
            elif "bge-m3" in em:
                bge_count += cnt

    bucket_breakdown = []
    thin_buckets = []
    for bid in VALID_RAG_BUCKETS:
        cnt = int(bucket_counts.get(bid, 0))
        pct = round((cnt / total_chunks) * 100.0, 2) if total_chunks > 0 else 0.0
        is_thin = cnt < THIN_BUCKET_THRESHOLD
        if is_thin:
            thin_buckets.append(bid)
        bucket_breakdown.append({"bucket_id": bid, "chunks": cnt, "share_pct": pct, "is_thin": is_thin})

    web_status_counts: dict[str, int] = {}
    web_total = 0
    if _table_exists(db, "web_crawl_registry"):
        for row in db.fetchall("SELECT status, COUNT(*) FROM web_crawl_registry GROUP BY status"):
            st = str(row[0] or "unknown")
            cnt = int(row[1] or 0)
            web_status_counts[st] = cnt
            web_total += cnt

    queue_counts: dict[str, int] = {}
    if _table_exists(db, "web_source_approval_queue"):
        for row in db.fetchall("SELECT status, COUNT(*) FROM web_source_approval_queue GROUP BY status"):
            queue_counts[str(row[0] or "unknown")] = int(row[1] or 0)

    latest_rag_eval: dict[str, Any] | None = None
    for rec in reversed(records):
        if rec.get("hit_at_3") is not None or rec.get("mrr_at_5") is not None:
            latest_rag_eval = {
                "ts": str(rec.get("ts") or ""),
                "hit_at_3": _safe_float(rec.get("hit_at_3"), 0.0),
                "mrr_at_5": _safe_float(rec.get("mrr_at_5"), 0.0),
            }
            break

    return {
        "total_chunks": total_chunks,
        "bge_m3_count": bge_count,
        "bge_m3_pct": round((bge_count / total_chunks) * 100.0, 2) if total_chunks > 0 else 0.0,
        "hash_fallback_count": hash_fallback_count,
        "hash_fallback_pct": round((hash_fallback_count / total_chunks) * 100.0, 2) if total_chunks > 0 else 0.0,
        "thin_bucket_threshold": THIN_BUCKET_THRESHOLD,
        "thin_buckets": thin_buckets,
        "thin_buckets_count": len(thin_buckets),
        "buckets": bucket_breakdown,
        "latest_rag_eval": latest_rag_eval,
        "web_crawl_registry_total": web_total,
        "web_crawl_status_counts": web_status_counts,
        "web_restricted_stopped": int(web_status_counts.get("restricted_stopped", 0)),
        "source_approval_queue_counts": queue_counts,
        "source_approval_queue_pending": int(queue_counts.get("pending_approval", 0)),
    }


def _compute_evolution_and_backlog_kpis(db: DualDatabaseAdapter) -> dict[str, Any]:
    """Nhóm KPI 5: Công cụ Python, `skill_patch`, staging buffer & phân loại `code_improvement_proposals`."""
    tool_roles: dict[str, int] = {}
    if _table_exists(db, "python_tool_versions"):
        for row in db.fetchall("SELECT role, COUNT(*) FROM python_tool_versions GROUP BY role"):
            tool_roles[str(row[0] or "unknown")] = int(row[1] or 0)

    tool_failures = 0
    if _table_exists(db, "tool_failure_events"):
        r = db.fetchone("SELECT COUNT(*) FROM tool_failure_events")
        tool_failures = int(r[0] or 0) if r else 0

    staging_pending = 0
    skill_patch_counts: dict[str, int] = {}
    if _table_exists(db, "knowledge_staging_buffer"):
        r = db.fetchone("SELECT COUNT(*) FROM knowledge_staging_buffer WHERE status = 'pending'")
        staging_pending = int(r[0] or 0) if r else 0
        for row in db.fetchall(
            "SELECT status, COUNT(*) FROM knowledge_staging_buffer WHERE entry_type = 'skill_patch' GROUP BY status"
        ):
            skill_patch_counts[str(row[0] or "unknown")] = int(row[1] or 0)

    open_sev = {"P0": 0, "P1": 0, "P2": 0, "other": 0}
    open_by_category: dict[str, int] = {}
    open_by_file: dict[str, int] = {}
    total_open = 0
    if _table_exists(db, "code_improvement_proposals"):
        for row in db.fetchall(
            "SELECT severity, category, file_path FROM code_improvement_proposals WHERE status = 'open'"
        ):
            sev = str(row[0] or "").upper()
            cat = str(row[1] or "other")
            fp = str(row[2] or "unknown")
            total_open += 1
            if sev in ("P0", "P1", "P2"):
                open_sev[sev] += 1
            else:
                open_sev["other"] += 1
            open_by_category[cat] = open_by_category.get(cat, 0) + 1
            open_by_file[fp] = open_by_file.get(fp, 0) + 1

    top_hot_files = [
        {"file_path": fp, "open_count": cnt}
        for fp, cnt in sorted(open_by_file.items(), key=lambda kv: (-kv[1], kv[0]))[:10]
    ]
    return {
        "python_tool_roles": tool_roles,
        "python_tools_champion": int(tool_roles.get("champion", 0)),
        "python_tools_challenger": int(tool_roles.get("challenger", 0)),
        "python_tools_quarantined": int(tool_roles.get("quarantined", 0)),
        "tool_failures_total": tool_failures,
        "staging_pending": staging_pending,
        "skill_patch_counts": skill_patch_counts,
        "proposals_open_total": total_open,
        "proposals_open_by_severity": open_sev,
        "proposals_open_by_category": dict(sorted(open_by_category.items(), key=lambda kv: (-kv[1], kv[0]))),
        "proposals_top_hot_files": top_hot_files,
    }


def _compute_qa_and_edit_delta_kpis(records: list[dict[str, Any]]) -> dict[str, Any]:
    """Nhóm KPI 1 & 2: Chất lượng tạo hồ sơ QA & Edit-Delta sau bàn giao."""
    qa_events = [r for r in records if str(r.get("event") or "") == "qa_critic"]
    qa_sum = summarize_qa_critic_events(qa_events)
    docs_checked = int(qa_sum.get("qa_docs_count", 0))
    fp_rate_pct = round(float(qa_sum.get("first_pass_rate_per_doc", 1.0)) * 100.0, 2) if docs_checked > 0 else 0.0
    final_rate_pct = round(float(qa_sum.get("final_pass_rate_per_doc", 1.0)) * 100.0, 2) if docs_checked > 0 else 0.0

    # Chuỗi tỷ lệ đạt QA theo ngày để vẽ biểu đồ xychart-beta
    by_day: dict[str, list[dict[str, Any]]] = {}
    for ev in qa_events:
        d = str(ev.get("_trace_date") or str(ev.get("ts") or "")[:10] or "unknown")
        by_day.setdefault(d, []).append(ev)
    daily_qa_trend = []
    for d in sorted(by_day.keys())[-10:]:
        ds = summarize_qa_critic_events(by_day[d])
        daily_qa_trend.append(
            {
                "date": d,
                "docs_checked": int(ds.get("qa_docs_count", 0)),
                "first_pass_rate_pct": round(float(ds.get("first_pass_rate_per_doc", 0.0)) * 100.0, 1),
            }
        )

    edit_ratios: list[float] = []
    for r in records:
        if str(r.get("event") or "") in ("docx_edit_delta", "edit_delta") or r.get("edit_delta_ratio") is not None:
            ratio = _safe_float(r.get("edit_delta_ratio"), default=-1.0)
            if ratio >= 0:
                edit_ratios.append(ratio)
    avg_delta = round(sum(edit_ratios) / len(edit_ratios), 4) if edit_ratios else 0.0
    if not edit_ratios:
        severity = "no_data"
    elif avg_delta < 0.10:
        severity = "low"
    elif avg_delta < 0.30:
        severity = "medium"
    else:
        severity = "high"

    return {
        "qa_events_total": len(qa_events),
        "qa_docs_checked": docs_checked,
        "first_pass_qa_rate_pct": fp_rate_pct,
        "first_pass_qa_target_pct": FIRST_PASS_QA_TARGET_PCT,
        "meets_qa_target": docs_checked > 0 and fp_rate_pct >= FIRST_PASS_QA_TARGET_PCT,
        "final_pass_qa_rate_pct": final_rate_pct,
        "avg_retry_count": round(float(qa_sum.get("avg_retry_count", 0.0)), 2),
        "daily_qa_trend": daily_qa_trend,
        "edit_delta_events": len(edit_ratios),
        "avg_edit_delta_ratio": avg_delta,
        "edit_delta_severity": severity,
    }


def _read_mutex_status_safe() -> dict[str, Any]:
    """Đọc trạng thái khóa loại trừ `Playwright` vs `Ollama` mà không gây vòng lặp import."""
    try:
        from src.core.tier_architecture import get_resource_mutex_status

        return get_resource_mutex_status()
    except Exception as exc:
        logger.debug("Chưa đọc được trạng thái resource mutex: %s", exc)
        return {"locked": False, "holder": "idle", "note": "mutex_unavailable"}


def triage_code_improvement_proposals(
    *,
    db: DualDatabaseAdapter | None = None,
    dry_run: bool = True,
    defer_p2_code_quality: bool = False,
) -> dict[str, Any]:
    """Gom nhóm & phân mức ưu tiên backlog `code_improvement_proposals` (`open`).

    Mặc định `dry_run=True` (chỉ đọc, không cập nhật DB).
    Khi `dry_run=False`:
    - Tự động đánh dấu `superseded` nếu có đề xuất trùng `(title, file_path)` (giữ bản mới nhất).
    - Nếu `defer_p2_code_quality=True`: chuyển nhóm `P2` + `code_quality` (cảnh báo hàm/file dài không cấp bách)
      sang `deferred` để làm sạch hàng chờ hành động ưu tiên `P0`/`P1`/`trace_hotspot`.
    """
    adapter = db or DualDatabaseAdapter()
    if not _table_exists(adapter, "code_improvement_proposals"):
        return {
            "ok": True,
            "dry_run": bool(dry_run),
            "open_total": 0,
            "unique_open": 0,
            "duplicate_candidates": 0,
            "defer_p2_candidates": 0,
            "updated_rows": 0,
            "counts": {"P0_critical": 0, "P1_hotspot": 0, "P1_refactor": 0, "P2_backlog": 0},
            "top_actionable": [],
        }

    rows = adapter.fetchall(
        """
        SELECT proposal_id, severity, category, file_path, title, last_seen_at
        FROM code_improvement_proposals
        WHERE status = 'open'
        ORDER BY last_seen_at DESC, proposal_id DESC
        """
    )
    by_priority: dict[str, list[dict[str, Any]]] = {"P0_critical": [], "P1_hotspot": [], "P1_refactor": [], "P2_backlog": []}
    seen_keys: set[tuple[str, str]] = set()
    dup_ids: list[str] = []
    defer_ids: list[str] = []

    for pid, sev, cat, fp, title, created_at in rows:
        sev_u = str(sev or "P2").upper()
        cat_l = str(cat or "code_quality").lower()
        key = (str(title or "").strip(), str(fp or "").strip())
        if key in seen_keys:
            dup_ids.append(str(pid))
            continue
        seen_keys.add(key)

        item = {
            "proposal_id": str(pid),
            "severity": sev_u,
            "category": cat_l,
            "file_path": str(fp or ""),
            "title": str(title or ""),
            "created_at": str(created_at or ""),
        }
        if sev_u == "P0":
            by_priority["P0_critical"].append(item)
        elif cat_l == "trace_hotspot":
            by_priority["P1_hotspot"].append(item)
        elif sev_u == "P1":
            by_priority["P1_refactor"].append(item)
        else:
            by_priority["P2_backlog"].append(item)
            if defer_p2_code_quality and cat_l == "code_quality":
                defer_ids.append(str(pid))

    updated = 0
    if not dry_run:
        now_iso = datetime.now().isoformat(timespec="seconds")
        for pid in dup_ids:
            adapter.execute(
                "UPDATE code_improvement_proposals SET status = 'dismissed', updated_at = ? WHERE proposal_id = ?",
                (now_iso, pid),
            )
            updated += 1
        for pid in defer_ids:
            adapter.execute(
                "UPDATE code_improvement_proposals SET status = 'deferred', updated_at = ? WHERE proposal_id = ?",
                (now_iso, pid),
            )
            updated += 1

    return {
        "ok": True,
        "dry_run": bool(dry_run),
        "open_total": len(rows),
        "unique_open": len(seen_keys),
        "duplicate_candidates": len(dup_ids),
        "defer_p2_candidates": len(defer_ids),
        "updated_rows": updated,
        "counts": {k: len(v) for k, v in by_priority.items()},
        "top_actionable": (by_priority["P0_critical"] + by_priority["P1_hotspot"] + by_priority["P1_refactor"])[:15],
    }


def _render_secretary_markdown(payload: dict[str, Any]) -> str:
    """Biên soạn báo cáo Markdown tiếng Việt NFC + biểu đồ Mermaid thuần (0 thẻ HTML)."""
    rd = payload["report_date"]
    win = payload["window_days"]
    qa = payload["kpi_1_2_quality"]
    llm = payload["kpi_3_llm_performance"]
    rag = payload["kpi_4_rag_health"]
    evo = payload["kpi_5_evolution_tools"]
    infra = payload["kpi_6_infrastructure"]
    ts_counts = llm["token_status_counts"]

    # Mermaid pie: phân bố 7 kho RAG (không chứa thẻ HTML)
    pie_lines = [f'pie title "Phan bo {rag["total_chunks"]} Chunks RAG ({rd})"']
    if rag["total_chunks"] > 0:
        for b in rag["buckets"]:
            if b["chunks"] > 0:
                pie_lines.append(f'    "{b["bucket_id"]} ({b["chunks"]})" : {b["chunks"]}')
    else:
        pie_lines.append('    "Chua co du lieu (0)" : 1')

    # Mermaid xychart-beta: tỷ lệ QA vòng 1 theo ngày
    trend = qa.get("daily_qa_trend") or []
    if trend:
        labels = ", ".join(f'"{pt["date"][5:]}"' for pt in trend)
        vals = ", ".join(str(pt["first_pass_rate_pct"]) for pt in trend)
        target_line = ", ".join(str(FIRST_PASS_QA_TARGET_PCT) for _ in trend)
    else:
        labels = f'"{rd[5:]}"'
        vals = "0"
        target_line = str(FIRST_PASS_QA_TARGET_PCT)

    thin_str = ", ".join(f"`{b}`" for b in rag["thin_buckets"]) or "Không có"
    sev = evo["proposals_open_by_severity"]
    lines = [
        f"# Báo cáo Vận hành Tầng 3 — Thư ký (`{rd}`)",
        "",
        f"- **Cửa sổ quan sát:** `{win}` ngày gần nhất · **Thời điểm tạo:** `{payload['generated_at']}`",
        f"- **Ngưỡng RAM/Phần cứng:** `{infra['hardware_tier']}` (`{infra['ram_available_mb']} MB` khả dụng / `{infra['ram_total_mb']} MB` tổng) · **Resource Mutex:** `{infra['resource_mutex'].get('holder', 'idle')}`",
        "",
        "## 1. Bảng Tóm tắt 6 Nhóm KPI",
        "",
        "| Nhóm KPI | Chỉ số chính | Giá trị | Mục tiêu / Ghi chú |",
        "| :--- | :--- | :---: | :--- |",
        f"| **1. Chất lượng hồ sơ** | Tỷ lệ đạt QA vòng 1 (`per-doc`) | `{qa['first_pass_qa_rate_pct']}%` (`{qa['qa_docs_checked']}` docs) | Mục tiêu `>= {FIRST_PASS_QA_TARGET_PCT}%` · Final pass `{qa['final_pass_qa_rate_pct']}%` · Avg retry `{qa['avg_retry_count']}` |",
        f"| **2. Edit-Delta sau bàn giao** | Mức độ chỉnh sửa `.docx` | `{qa['edit_delta_severity']}` (`{qa['edit_delta_events']}` mẫu) | Tỷ lệ thay đổi TB `{qa['avg_edit_delta_ratio']}` |",
        f"| **3. Hiệu năng & Chi phí LLM** | `p50` / `p95` độ trễ | `{llm['latency_p50_ms']} ms` / `{llm['latency_p95_ms']} ms` | `{llm['traces_total']}` traces · Circuit breaker `429/503`: `{llm['circuit_breaker_hits']}` |",
        f"| **3b. Độ phủ Token Cloud** | `token_telemetry_coverage` | `{llm['token_telemetry_coverage_pct']}%` | Measured `{ts_counts['measured']}` · Legacy missing `{ts_counts['legacy_missing']}` · Ollama `{ts_counts['local_ollama_unmetered']}` · Non-LLM `{ts_counts['non_llm_event']}` |",
        f"| **3c. Token Cloud TB** | `avg_cloud_tokens` (chỉ `measured`) | `{llm['avg_cloud_tokens_per_measured_event']}` | Tổng `{llm['cloud_total_tokens']}` tokens · Ước tính `{llm['estimated_cloud_cost_usd']} USD` |",
        f"| **4. Sức khỏe Kho RAG** | Tổng chunks / `ollama:bge-m3` | `{rag['total_chunks']}` / `{rag['bge_m3_pct']}%` | `hash_fallback`: `{rag['hash_fallback_count']}` · Kho mỏng (`< {THIN_BUCKET_THRESHOLD}`): `{rag['thin_buckets_count']}/7` |",
        f"| **4b. Thu thập Web R2** | `web_crawl_registry` / Hàng chờ nguồn | `{rag['web_crawl_registry_total']}` / `{rag['source_approval_queue_pending']}` pending | Dừng tuân thủ `401/403/407/451`: `{rag['web_restricted_stopped']}` |",
        f"| **5. Tiến hóa & Công cụ** | Python tools / `proposals` mở | `{evo['python_tools_champion']}` champion / `{evo['proposals_open_total']}` open | `P0={sev['P0']}`, `P1={sev['P1']}`, `P2={sev['P2']}` · Staging pending: `{evo['staging_pending']}` |",
        f"| **6. Hạ tầng** | Trạng thái phần cứng | `{infra['hardware_tier']}` | Housekeeping gần nhất: `{(infra.get('last_housekeeping') or {}).get('ran_at') or 'chưa có'}` |",
        "",
        "## 2. Biểu đồ Phân bố 7 Kho RAG",
        "",
        "```mermaid",
        *pie_lines,
        "```",
        "",
        f"**Kho mỏng cần ưu tiên Deep Research (`< {THIN_BUCKET_THRESHOLD}` chunks):** {thin_str}",
        "",
        "## 3. Biểu đồ Tỷ lệ Đạt QA Vòng 1 (%)",
        "",
        "```mermaid",
        "xychart-beta",
        '    title "Ty le dat QA vong 1 theo ngay (%)"',
        f"    x-axis [{labels}]",
        '    y-axis "Ty le (%)" 0 --> 100',
        f"    bar [{vals}]",
        f"    line [{target_line}]",
        "```",
        "",
        "## 4. Top Tệp Tồn đọng Đề xuất `SK-20` (`open`)",
        "",
        "| Tệp mã nguồn | Số đề xuất `open` |",
        "| :--- | :---: |",
    ]
    hot_files = evo.get("proposals_top_hot_files") or []
    if hot_files:
        for hf in hot_files[:8]:
            lines.append(f"| `{hf['file_path']}` | `{hf['open_count']}` |")
    else:
        lines.append("| *(Không có đề xuất tồn đọng)* | `0` |")

    lines.extend(
        [
            "",
            "## 5. Khuyến nghị Hành động Tự động",
            "",
        ]
    )
    for rec_item in payload.get("recommendations_vi") or []:
        lines.append(f"- {rec_item}")
    lines.append("")
    return "\n".join(lines)


def _upsert_timeseries_csv(csv_path: Path, row: dict[str, Any]) -> int:
    """Cập nhật idempotent 1 dòng theo `report_date` vào `ops_kpis_timeseries.csv`."""
    rows_by_date: dict[str, dict[str, Any]] = {}
    if csv_path.is_file():
        try:
            with csv_path.open("r", encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                for r in reader:
                    rd = str(r.get("report_date") or "").strip()
                    if rd:
                        rows_by_date[rd] = {k: r.get(k, "") for k in CSV_FIELDNAMES}
        except OSError as exc:
            logger.warning("Không đọc được CSV chuỗi thời gian %s: %s", csv_path.name, exc)

    rows_by_date[str(row["report_date"])] = {k: row.get(k, "") for k in CSV_FIELDNAMES}
    ordered_dates = sorted(rows_by_date.keys())
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = csv_path.with_suffix(csv_path.suffix + f".{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(CSV_FIELDNAMES))
        writer.writeheader()
        for rd in ordered_dates:
            writer.writerow(rows_by_date[rd])
    os.replace(tmp, csv_path)
    return len(ordered_dates)


def generate_secretary_operations_report(
    *,
    db: DualDatabaseAdapter | None = None,
    output_dir: Path | None = None,
    window_days: int = 30,
    write_files: bool = True,
    emit_trace: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Tạo báo cáo vận hành Tầng 3 (Thư ký) với 6 nhóm KPI và tùy chọn xuất `.md`/`.json`/`.csv`."""
    settings = get_settings()
    adapter = db or DualDatabaseAdapter()
    out_dir = (output_dir or settings.resolved_output_dir).resolve()
    trace_dir = out_dir / "traces"
    reports_dir = out_dir / "reports"
    ref_dt = now or datetime.now()
    report_date = ref_dt.date().isoformat()
    win = max(1, min(365, int(window_days)))

    records = load_trace_records(trace_dir, days=win, ref_date=ref_dt.date())
    qa_kpi = _compute_qa_and_edit_delta_kpis(records)
    llm_kpi = _compute_llm_and_latency_kpis(records)
    rag_kpi = _compute_rag_and_web_kpis(adapter, records)
    evo_kpi = _compute_evolution_and_backlog_kpis(adapter)
    triage_preview = triage_code_improvement_proposals(db=adapter, dry_run=True)

    hw = get_current_hardware_profile()
    ram_total_mb = int(getattr(hw, "ram_total_mb", 0) or 0)
    ram_avail_mb = int(getattr(hw, "ram_free_mb", 0) or 0)
    vram_total_mb = int(getattr(hw, "vram_total_mb", 0) or 0)
    infra_kpi = {
        "hardware_tier": str(getattr(hw, "hardware_fit", "unknown")),
        "ram_total_mb": ram_total_mb,
        "ram_available_mb": ram_avail_mb,
        "gpu_vram_gb": round(vram_total_mb / 1024.0, 2),
        "last_housekeeping": llm_kpi.pop("last_housekeeping", None),
        "resource_mutex": _read_mutex_status_safe(),
    }

    recs: list[str] = []
    if rag_kpi["thin_buckets_count"] > 0:
        recs.append(
            f"Có {rag_kpi['thin_buckets_count']}/7 kho RAG dưới {THIN_BUCKET_THRESHOLD} chunks — đề xuất chạy Deep Research R2 (duyệt nguồn tay) để bù đắp."
        )
    if rag_kpi["hash_fallback_count"] > 0:
        recs.append(f"Phát hiện {rag_kpi['hash_fallback_count']} chunks `hash_fallback` — cần re-index bằng `ollama:bge-m3`.")
    if qa_kpi["qa_docs_checked"] > 0 and qa_kpi["first_pass_qa_rate_pct"] < FIRST_PASS_QA_TARGET_PCT:
        recs.append(
            f"Tỷ lệ QA đạt vòng 1 ({qa_kpi['first_pass_qa_rate_pct']}%) dưới mục tiêu {FIRST_PASS_QA_TARGET_PCT}% — rà soát cụm lỗi `SK-15`."
        )
    if llm_kpi["token_status_counts"]["legacy_missing"] > 0:
        recs.append(
            f"{llm_kpi['token_status_counts']['legacy_missing']} trace cũ thiếu `total_tokens` (đã tách khỏi mẫu số Cloud LLM để không méo chi phí)."
        )
    if evo_kpi["proposals_open_total"] >= 20:
        recs.append(
            f"Còn {evo_kpi['proposals_open_total']} đề xuất `SK-20` đang mở (`P1_hotspot={triage_preview['counts'].get('P1_hotspot', 0)}`, `P2_backlog={triage_preview['counts'].get('P2_backlog', 0)}`) — dùng triage để ưu tiên xử lý."
        )
    if rag_kpi["web_restricted_stopped"] > 0:
        recs.append(
            f"Có {rag_kpi['web_restricted_stopped']} URL dừng fail-closed (`401/403/407/451`) — giữ nguyên trạng thái từ chối, không retry né chặn."
        )
    if not recs:
        recs.append("Hệ thống vận hành ổn định trong ngưỡng KPI mục tiêu.")

    payload: dict[str, Any] = {
        "ok": True,
        "agent": "secretary_reporter_agent",
        "tier": "tier_3_secretary",
        "report_date": report_date,
        "generated_at": ref_dt.isoformat(timespec="seconds"),
        "window_days": win,
        "kpi_1_2_quality": qa_kpi,
        "kpi_3_llm_performance": llm_kpi,
        "kpi_4_rag_health": rag_kpi,
        "kpi_5_evolution_tools": evo_kpi,
        "kpi_6_infrastructure": infra_kpi,
        "proposal_triage_summary": triage_preview["counts"],
        "recommendations_vi": recs,
        "exported_files": {},
    }

    md_text = _render_secretary_markdown(payload)
    payload["markdown_preview"] = md_text

    if write_files:
        md_path = reports_dir / f"ops_report_{report_date}.md"
        json_path = reports_dir / f"ops_report_{report_date}.json"
        csv_path = reports_dir / "ops_kpis_timeseries.csv"
        _atomic_write_text(md_path, md_text)
        export_json = {k: v for k, v in payload.items() if k != "markdown_preview"}
        export_json["exported_files"] = {
            "markdown": str(md_path),
            "json": str(json_path),
            "csv": str(csv_path),
        }
        _atomic_write_text(json_path, json.dumps(export_json, ensure_ascii=False, indent=2))
        sev = evo_kpi["proposals_open_by_severity"]
        ts_c = llm_kpi["token_status_counts"]
        csv_rows_count = _upsert_timeseries_csv(
            csv_path,
            {
                "report_date": report_date,
                "window_days": win,
                "traces_total": llm_kpi["traces_total"],
                "qa_docs_checked": qa_kpi["qa_docs_checked"],
                "first_pass_qa_rate_pct": qa_kpi["first_pass_qa_rate_pct"],
                "final_pass_qa_rate_pct": qa_kpi["final_pass_qa_rate_pct"],
                "avg_retry_count": qa_kpi["avg_retry_count"],
                "latency_p50_ms": llm_kpi["latency_p50_ms"],
                "latency_p95_ms": llm_kpi["latency_p95_ms"],
                "measured_cloud_events": ts_c["measured"],
                "legacy_missing_events": ts_c["legacy_missing"],
                "local_ollama_events": ts_c["local_ollama_unmetered"],
                "non_llm_events": ts_c["non_llm_event"],
                "token_telemetry_coverage_pct": llm_kpi["token_telemetry_coverage_pct"],
                "cloud_total_tokens": llm_kpi["cloud_total_tokens"],
                "avg_cloud_tokens_per_event": llm_kpi["avg_cloud_tokens_per_measured_event"],
                "estimated_cloud_cost_usd": llm_kpi["estimated_cloud_cost_usd"],
                "circuit_breaker_hits": llm_kpi["circuit_breaker_hits"],
                "rag_total_chunks": rag_kpi["total_chunks"],
                "rag_bge_m3_pct": rag_kpi["bge_m3_pct"],
                "rag_hash_fallback_count": rag_kpi["hash_fallback_count"],
                "rag_thin_buckets_count": rag_kpi["thin_buckets_count"],
                "web_registry_total": rag_kpi["web_crawl_registry_total"],
                "web_restricted_stopped": rag_kpi["web_restricted_stopped"],
                "source_queue_pending": rag_kpi["source_approval_queue_pending"],
                "staging_pending": evo_kpi["staging_pending"],
                "python_tools_champion": evo_kpi["python_tools_champion"],
                "python_tools_quarantined": evo_kpi["python_tools_quarantined"],
                "tool_failures_total": evo_kpi["tool_failures_total"],
                "proposals_open_total": evo_kpi["proposals_open_total"],
                "proposals_open_p0": sev["P0"],
                "proposals_open_p1": sev["P1"],
                "proposals_open_p2": sev["P2"],
                "hardware_tier": infra_kpi["hardware_tier"],
                "ram_available_mb": infra_kpi["ram_available_mb"],
            },
        )
        payload["exported_files"] = {
            "markdown": str(md_path),
            "json": str(json_path),
            "csv": str(csv_path),
            "csv_rows": csv_rows_count,
        }

    if emit_trace:
        record_trace_event(
            "secretary_report",
            payload={
                "report_date": report_date,
                "window_days": win,
                "write_files": bool(write_files),
                "rag_total_chunks": rag_kpi["total_chunks"],
                "thin_buckets_count": rag_kpi["thin_buckets_count"],
                "proposals_open_total": evo_kpi["proposals_open_total"],
                "first_pass_qa_rate_pct": qa_kpi["first_pass_qa_rate_pct"],
                "total_tokens": 0,
            },
            trace_dir=trace_dir,
        )
    return payload


def format_secretary_telegram_brief(payload: dict[str, Any]) -> str:
    """Tóm tắt gọn gửi Telegram (UTF-8 NFC, <= 1,200 ký tự)."""
    qa = payload["kpi_1_2_quality"]
    rag = payload["kpi_4_rag_health"]
    evo = payload["kpi_5_evolution_tools"]
    llm = payload["kpi_3_llm_performance"]
    infra = payload["kpi_6_infrastructure"]
    sev = evo["proposals_open_by_severity"]
    text = (
        f"📊 BÁO CÁO THƯ KÝ ({payload['report_date']} | {payload['window_days']}d)\n"
        f"• QA vòng 1: {qa['first_pass_qa_rate_pct']}% ({qa['qa_docs_checked']} docs, final {qa['final_pass_qa_rate_pct']}%)\n"
        f"• Độ trễ: p50={llm['latency_p50_ms']}ms | p95={llm['latency_p95_ms']}ms | CB 429/503={llm['circuit_breaker_hits']}\n"
        f"• Token Cloud coverage: {llm['token_telemetry_coverage_pct']}% (measured={llm['token_status_counts']['measured']})\n"
        f"• RAG: {rag['total_chunks']} chunks (bge-m3 {rag['bge_m3_pct']}%, {rag['thin_buckets_count']}/7 kho mỏng)\n"
        f"• Web queue pending: {rag['source_approval_queue_pending']} | Staging: {evo['staging_pending']}\n"
        f"• Backlog SK-20 open: {evo['proposals_open_total']} (P0={sev['P0']}, P1={sev['P1']}, P2={sev['P2']})\n"
        f"• Hạ tầng: {infra['hardware_tier']} ({infra['ram_available_mb']} MB trống)"
    )
    return normalize_tcvn6909(text)[:1200]
