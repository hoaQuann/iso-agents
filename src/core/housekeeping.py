"""Automatic Long-Term Housekeeping Engine (0 thư viện ngoài, hỗ trợ `dry_run`).

Bảo vệ hệ thống vận hành bền bỉ 6–24+ tháng mà không phình ổ đĩa hay bảng DB:
1. `outputs/_template_cache/`: dọn file quá `template_cache_days` (mặc định 30 ngày)
   và giữ tổng dung lượng <= `template_cache_max_mb` (mặc định 150 MB, xóa cũ nhất trước).
2. `outputs/ISO-*_*`: dọn thư mục xuất tạm quá `output_dir_days` (mặc định 30 ngày;
   bản `.docx` chính thức đã lưu bền trong bảng `generated_documents`).
3. `data/<db>.bak_<timestamp>*`: nhóm mỗi bộ backup (kèm `-wal`/`-shm` đi kèm),
   luôn giữ ít nhất `keep_db_backups` (mặc định 2, tối thiểu 1) bộ gần nhất.
4. `outputs/logs/`: dọn `*.log` cũ hơn `log_retention_days` (mặc định 14 ngày) kể cả
   khi server chạy dài ngày không reboot; cắt gọn `autostart.log` nếu vượt 2 MB.
5. `skills/_history/`: giữ tối đa `keep_skill_backups` (mặc định 15, tối thiểu 3) bản/skill.
6. `outputs/traces/*.jsonl` + DB retention: gọi `prune_old_traces`, tỉa `skill_metrics_snapshots`
   (`> 90` ngày, luôn giữ bản mới nhất/skill), `learning_audit_reports` (`> 180` ngày,
   luôn giữ 10 bản mới nhất), `knowledge_staging_buffer` (`expired`/`rejected` > `60` ngày).
7. SQLite `PRAGMA wal_checkpoint(PASSIVE)` + `PRAGMA optimize` (không chặn reader/writer).

BẤT BIẾN AN TOÀN:
- KHÔNG BAO GIỜ chạm `data/iso_agent.db` (và `-wal`/`-shm` đang chạy), `knowledge_base/`,
  `skills/*.md`, `src/`, `api/`, `.env`, `secrets/`, mục staging `pending`/`approved`,
  hay `code_improvement_proposals` (`dismissed` được giữ để `SK-20` tôn trọng quyết định).
"""

from __future__ import annotations

from datetime import datetime, timedelta
import logging
import os
from pathlib import Path
import re
import shutil
import time
from typing import Any
from uuid import uuid4

from src.core.settings import PROJECT_ROOT, get_settings
from src.core.telemetry import prune_old_traces, record_trace_event
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.learning_store import LearningGovernanceStore

logger = logging.getLogger("iso_agent.housekeeping")

_ISO_OUT_DIR_RE = re.compile(r"^ISO-[A-Za-z0-9]{6,18}_")
_BAK_GROUP_RE = re.compile(r"^(.+\.bak_\d{8}_\d{6})(?:-(?:wal|shm))?$", re.IGNORECASE)
_SKILL_HIST_PREFIX_RE = re.compile(r"^(\d{2}-[a-z0-9-]+|SK-\d{2})", re.IGNORECASE)
_AUTOSTART_TAIL_BYTES = 256 * 1024


def _is_within(child: Path, parent: Path) -> bool:
    try:
        return child.resolve().is_relative_to(parent.resolve())
    except OSError:
        return False


def _safe_stat_size_mtime(path: Path) -> tuple[int, float]:
    try:
        st = path.stat()
        return int(st.st_size), float(st.st_mtime)
    except OSError:
        return 0, 0.0


def _remove_file(path: Path, root: Path, *, dry_run: bool) -> int:
    if not _is_within(path, root) or not path.is_file():
        return 0
    size, _ = _safe_stat_size_mtime(path)
    if dry_run:
        return size
    try:
        path.unlink()
        return size
    except OSError as exc:
        logger.debug("Housekeeping bỏ qua file đang bận '%s': %s", path.name, exc)
        return 0


def _remove_empty_dirs(base_dir: Path, *, dry_run: bool) -> int:
    if dry_run or not base_dir.is_dir():
        return 0
    removed = 0
    for d in sorted(base_dir.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if d.is_dir() and _is_within(d, base_dir):
            try:
                if not any(d.iterdir()):
                    d.rmdir()
                    removed += 1
            except OSError as exc:
                logger.debug("Không thể xóa thư mục rỗng '%s': %s", d, exc)
    return removed


def prune_template_cache(
    output_dir: Path,
    *,
    max_age_days: int = 30,
    max_total_mb: int = 150,
    dry_run: bool = False,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Dọn `outputs/_template_cache/` theo tuổi tối đa và trần dung lượng MB (giữ file mới nhất)."""
    cache_dir = output_dir / "_template_cache"
    if not cache_dir.is_dir():
        return {"files_removed": 0, "bytes_freed": 0, "remaining_bytes": 0, "samples": []}

    ref_ts = now_ts if now_ts is not None else time.time()
    cutoff_ts = ref_ts - max(1, int(max_age_days)) * 86400.0
    max_bytes = max(10, int(max_total_mb)) * 1024 * 1024

    entries: list[tuple[Path, int, float]] = []
    for p in cache_dir.rglob("*"):
        if p.is_file() and _is_within(p, cache_dir):
            sz, mt = _safe_stat_size_mtime(p)
            entries.append((p, sz, mt))

    removed_cnt = 0
    freed = 0
    samples: list[str] = []
    survivors: list[tuple[Path, int, float]] = []

    for p, sz, mt in entries:
        if mt > 0 and mt < cutoff_ts:
            got = _remove_file(p, cache_dir, dry_run=dry_run)
            if got > 0 or dry_run:
                removed_cnt += 1
                freed += got if not dry_run else sz
                if len(samples) < 10:
                    samples.append(p.name)
        else:
            survivors.append((p, sz, mt))

    # Ép trần dung lượng (xóa file cũ nhất trước nếu vượt `max_bytes`)
    rem_bytes = sum(sz for _, sz, _ in survivors)
    if rem_bytes > max_bytes:
        survivors.sort(key=lambda item: item[2])
        kept: list[tuple[Path, int, float]] = []
        for p, sz, mt in survivors:
            if rem_bytes > max_bytes:
                got = _remove_file(p, cache_dir, dry_run=dry_run)
                if got > 0 or dry_run:
                    removed_cnt += 1
                    freed += got if not dry_run else sz
                    rem_bytes -= sz
                    if len(samples) < 10:
                        samples.append(p.name)
                    continue
            kept.append((p, sz, mt))
        survivors = kept

    _remove_empty_dirs(cache_dir, dry_run=dry_run)
    return {
        "files_removed": removed_cnt,
        "bytes_freed": freed,
        "remaining_bytes": max(0, sum(sz for _, sz, _ in survivors)),
        "samples": samples,
    }


def prune_old_workflow_output_dirs(
    output_dir: Path,
    *,
    max_age_days: int = 30,
    dry_run: bool = False,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Dọn thư mục xuất tạm `outputs/ISO-*_*` quá hạn (file `.docx` đã lưu trong `generated_documents`)."""
    if not output_dir.is_dir():
        return {"dirs_removed": 0, "files_removed": 0, "bytes_freed": 0, "samples": []}

    ref_ts = now_ts if now_ts is not None else time.time()
    cutoff_ts = ref_ts - max(1, int(max_age_days)) * 86400.0
    dirs_removed = 0
    files_removed = 0
    freed = 0
    samples: list[str] = []

    for child in sorted(output_dir.iterdir()):
        if not child.is_dir() or not _ISO_OUT_DIR_RE.match(child.name):
            continue
        if not _is_within(child, output_dir):
            continue
        dir_files = [f for f in child.rglob("*") if f.is_file()]
        if dir_files:
            newest_mt = max(_safe_stat_size_mtime(f)[1] for f in dir_files)
            dir_bytes = sum(_safe_stat_size_mtime(f)[0] for f in dir_files)
        else:
            newest_mt = _safe_stat_size_mtime(child)[1]
            dir_bytes = 0
        if newest_mt > 0 and newest_mt < cutoff_ts:
            if not dry_run:
                try:
                    shutil.rmtree(child)
                except OSError as exc:
                    logger.debug("Không thể xóa thư mục output cũ '%s': %s", child.name, exc)
                    continue
            dirs_removed += 1
            files_removed += len(dir_files)
            freed += dir_bytes
            if len(samples) < 10:
                samples.append(child.name)

    return {
        "dirs_removed": dirs_removed,
        "files_removed": files_removed,
        "bytes_freed": freed,
        "samples": samples,
    }


def prune_db_backups(
    sqlite_path: Path,
    *,
    keep_latest: int = 2,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Giữ tối đa `keep_latest` (>= 1) bộ backup `<db>.bak_YYYYMMDD_HHMMSS` (gồm cả `-wal`/`-shm`)."""
    data_dir = sqlite_path.parent
    if not data_dir.is_dir():
        return {"sets_kept": 0, "sets_removed": 0, "files_removed": 0, "bytes_freed": 0, "samples": []}

    db_name = sqlite_path.name
    protected = {db_name.lower(), f"{db_name}-wal".lower(), f"{db_name}-shm".lower()}
    keep_n = max(1, int(keep_latest))

    groups: dict[str, list[Path]] = {}
    for p in sorted(data_dir.iterdir()):
        if not p.is_file() or p.name.lower() in protected:
            continue
        if not p.name.startswith(f"{db_name}.bak_"):
            continue
        m = _BAK_GROUP_RE.match(p.name)
        gkey = m.group(1) if m else p.name
        groups.setdefault(gkey, []).append(p)

    # Sắp xếp mới nhất trước theo (mtime lớn nhất của bộ, tên timestamp)
    ordered = sorted(
        groups.items(),
        key=lambda kv: (max(_safe_stat_size_mtime(f)[1] for f in kv[1]), kv[0]),
        reverse=True,
    )
    to_keep = ordered[:keep_n]
    to_drop = ordered[keep_n:]

    files_removed = 0
    freed = 0
    samples: list[str] = []
    for gkey, files in to_drop:
        samples.append(gkey)
        for f in files:
            sz, _ = _safe_stat_size_mtime(f)
            got = _remove_file(f, data_dir, dry_run=dry_run)
            if got > 0 or dry_run:
                files_removed += 1
                freed += got if not dry_run else sz

    return {
        "sets_kept": len(to_keep),
        "sets_removed": len(to_drop),
        "files_removed": files_removed,
        "bytes_freed": freed,
        "samples": samples[:10],
    }


def prune_runtime_logs(
    output_dir: Path,
    *,
    log_retention_days: int = 14,
    max_autostart_log_mb: float = 2.0,
    dry_run: bool = False,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Dọn `outputs/logs/*.log` cũ hơn `log_retention_days` và cắt gọn `autostart.log` quá lớn."""
    log_dir = output_dir / "logs"
    if not log_dir.is_dir():
        return {"files_removed": 0, "autostart_truncated": False, "bytes_freed": 0, "samples": []}

    ref_ts = now_ts if now_ts is not None else time.time()
    cutoff_ts = ref_ts - max(1, int(log_retention_days)) * 86400.0
    max_auto_bytes = max(256 * 1024, int(float(max_autostart_log_mb) * 1024 * 1024))

    files_removed = 0
    freed = 0
    truncated = False
    samples: list[str] = []

    for p in sorted(log_dir.glob("*.log")):
        if not p.is_file() or not _is_within(p, log_dir):
            continue
        sz, mt = _safe_stat_size_mtime(p)
        if p.name.lower() == "autostart.log":
            if sz > max_auto_bytes:
                delta = max(0, sz - _AUTOSTART_TAIL_BYTES)
                if dry_run:
                    truncated = True
                    freed += delta
                    samples.append("autostart.log(truncated)")
                else:
                    tmp_auto = p.with_name(f"{p.name}.{os.getpid()}.{uuid4().hex[:8]}.tmp")
                    try:
                        raw = p.read_bytes()
                        tail = raw[-_AUTOSTART_TAIL_BYTES:]
                        nl = tail.find(b"\n")
                        if nl != -1 and nl + 1 < len(tail):
                            tail = tail[nl + 1 :]
                        tmp_auto.write_bytes(tail)
                        os.replace(tmp_auto, p)
                        truncated = True
                        freed += max(0, sz - len(tail))
                        samples.append("autostart.log(truncated)")
                    except OSError as exc:
                        logger.debug("Không thể cắt gọn autostart.log: %s", exc)
                        try:
                            tmp_auto.unlink(missing_ok=True)
                        except OSError as clean_exc:
                            logger.debug("Không thể dọn tệp tạm autostart.log: %s", clean_exc)
            continue
        if mt > 0 and mt < cutoff_ts:
            got = _remove_file(p, log_dir, dry_run=dry_run)
            if got > 0 or dry_run:
                files_removed += 1
                freed += got if not dry_run else sz
                if len(samples) < 10:
                    samples.append(p.name)

    return {
        "files_removed": files_removed,
        "autostart_truncated": truncated,
        "bytes_freed": freed,
        "samples": samples,
    }


def prune_skill_history_backups(
    skills_dir: Path,
    *,
    keep_per_skill: int = 15,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Giữ tối đa `keep_per_skill` (>= 3) bản sao lưu gần nhất cho mỗi Skill trong `skills/_history/`."""
    hist_dir = skills_dir / "_history"
    if not hist_dir.is_dir():
        return {"files_removed": 0, "bytes_freed": 0, "skills_trimmed": 0}

    keep_n = max(3, int(keep_per_skill))
    grouped: dict[str, list[Path]] = {}
    for p in sorted(hist_dir.glob("*.md")):
        if not p.is_file() or not _is_within(p, hist_dir):
            continue
        m = _SKILL_HIST_PREFIX_RE.match(p.stem)
        key = m.group(1).lower() if m else p.stem[:16].lower()
        grouped.setdefault(key, []).append(p)

    removed = 0
    freed = 0
    trimmed = 0
    for _key, files in grouped.items():
        if len(files) <= keep_n:
            continue
        ordered = sorted(files, key=lambda f: (_safe_stat_size_mtime(f)[1], f.name), reverse=True)
        trimmed += 1
        for old_f in ordered[keep_n:]:
            sz, _ = _safe_stat_size_mtime(old_f)
            got = _remove_file(old_f, hist_dir, dry_run=dry_run)
            if got > 0 or dry_run:
                removed += 1
                freed += got if not dry_run else sz

    return {"files_removed": removed, "bytes_freed": freed, "skills_trimmed": trimmed}


def checkpoint_sqlite_wal(db: DualDatabaseAdapter, *, dry_run: bool = False) -> dict[str, Any]:
    """Chạy `PRAGMA wal_checkpoint(PASSIVE)` + `PRAGMA optimize` nhẹ cho SQLite (không chặn truy vấn)."""
    if getattr(db, "is_postgres", False) or str(db.sqlite_path) == ":memory:":
        return {"executed": False, "reason": "non_file_sqlite"}
    if dry_run:
        return {"executed": False, "reason": "dry_run"}
    try:
        with db.connect() as conn:
            row = conn.execute("PRAGMA wal_checkpoint(PASSIVE)").fetchone()
            conn.execute("PRAGMA optimize")
        return {
            "executed": True,
            "busy": int(row[0]) if row else 0,
            "log_pages": int(row[1]) if row else 0,
            "checkpointed_pages": int(row[2]) if row else 0,
        }
    except Exception as exc:
        logger.debug("SQLite WAL checkpoint bỏ qua: %s", exc)
        return {"executed": False, "error": str(exc)[:180]}


CRON_DAILY_STAGES: tuple[str, ...] = ("deep_research", "sk18", "secretary", "housekeeping")
_CRON_STAGE_DONE_STATUSES = frozenset({"completed", "skipped"})


def _ensure_cron_checkpoint_table(db: DualDatabaseAdapter) -> None:
    db.execute(
        """
        CREATE TABLE IF NOT EXISTS cron_stage_checkpoints (
            slot_date TEXT NOT NULL,
            stage TEXT NOT NULL,
            status TEXT NOT NULL,
            trigger_source TEXT NOT NULL DEFAULT '',
            updated_at TEXT NOT NULL,
            detail TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (slot_date, stage)
        )
        """
    )


def mark_cron_stage_checkpoint(
    db: DualDatabaseAdapter,
    *,
    slot_date: str,
    stage: str,
    status: str = "completed",
    trigger_source: str = "",
    detail: str = "",
    now: datetime | None = None,
) -> None:
    """Lưu checkpoint nguyên tử cho từng `(slot_date, stage)` của chu kỳ cron hằng ngày."""
    _ensure_cron_checkpoint_table(db)
    ts = (now or datetime.now()).isoformat(timespec="seconds")
    db.execute(
        """
        INSERT INTO cron_stage_checkpoints (slot_date, stage, status, trigger_source, updated_at, detail)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(slot_date, stage) DO UPDATE SET
            status = excluded.status,
            trigger_source = excluded.trigger_source,
            updated_at = excluded.updated_at,
            detail = excluded.detail
        """,
        (str(slot_date), str(stage), str(status), str(trigger_source), ts, str(detail)[:240]),
    )


def get_cron_slot_checkpoints(
    db: DualDatabaseAdapter,
    slot_date: str,
) -> dict[str, dict[str, str]]:
    """Đọc map `stage -> {status, trigger_source, updated_at, detail}` (an toàn trên DB chỉ-đọc/chưa có bảng)."""
    try:
        rows = db.fetchall(
            """
            SELECT stage, status, trigger_source, updated_at, detail
            FROM cron_stage_checkpoints
            WHERE slot_date = ?
            """,
            (str(slot_date),),
        )
    except Exception as exc:
        logger.debug("Chưa đọc được cron_stage_checkpoints cho %s: %s", slot_date, exc)
        return {}
    return {
        str(r[0]): {
            "status": str(r[1] or ""),
            "trigger_source": str(r[2] or ""),
            "updated_at": str(r[3] or ""),
            "detail": str(r[4] or ""),
        }
        for r in rows
    }


def compute_cron_expected_slot(
    *,
    digest_hour: int = 8,
    digest_minute: int = 30,
    now: datetime | None = None,
) -> tuple[datetime, datetime, str]:
    """Trả về `(today_slot, expected_slot, slot_date_iso)` cho mốc cron hằng ngày."""
    cur = now or datetime.now()
    today_slot = cur.replace(hour=int(digest_hour), minute=int(digest_minute), second=0, microsecond=0)
    expected_slot = today_slot if cur >= today_slot else (today_slot - timedelta(days=1))
    return today_slot, expected_slot, expected_slot.date().isoformat()


def should_run_startup_catchup(
    db: DualDatabaseAdapter,
    *,
    digest_hour: int = 8,
    digest_minute: int = 30,
    required_stages: tuple[str, ...] | list[str] | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Xác định có cần chạy bù cron theo `(slot_date, stage)` khi khởi động laptop (chống chạy lặp & khôi phục dở dang)."""
    cur = now or datetime.now()
    today_slot, expected_slot, slot_date = compute_cron_expected_slot(
        digest_hour=digest_hour,
        digest_minute=digest_minute,
        now=cur,
    )
    expected_iso = expected_slot.isoformat(timespec="seconds")

    checkpoints = get_cron_slot_checkpoints(db, slot_date)
    completed_stages = sorted(
        st for st, info in checkpoints.items() if info.get("status") in _CRON_STAGE_DONE_STATUSES
    )
    incomplete_recorded = sorted(
        st for st, info in checkpoints.items() if info.get("status") not in _CRON_STAGE_DONE_STATUSES
    )
    latest_cp_at = max((info.get("updated_at", "") for info in checkpoints.values()), default="")

    if checkpoints:
        if required_stages is not None:
            req_list = [str(s) for s in required_stages]
            pending = [s for s in req_list if s not in completed_stages]
        else:
            pending = incomplete_recorded
        due = bool(pending)
        return {
            "due": due,
            "reason": "incomplete_cron_stages" if due else "already_ran_for_slot",
            "slot_date": slot_date,
            "expected_slot": expected_iso,
            "last_cron_run_at": latest_cp_at,
            "completed_stages": completed_stages,
            "pending_stages": pending,
        }

    # Tương thích ngược với DB cũ chưa ghi `cron_stage_checkpoints` (chỉ có `learning_audit_reports`)
    lstore = LearningGovernanceStore(adapter=db)
    last_iso = lstore.get_last_cron_run_at()
    req_pending = [str(s) for s in required_stages] if required_stages is not None else list(CRON_DAILY_STAGES)
    if not last_iso:
        due = cur >= today_slot
        return {
            "due": due,
            "reason": "no_prior_cron_record_past_slot" if due else "before_first_daily_slot",
            "slot_date": slot_date,
            "expected_slot": expected_iso,
            "last_cron_run_at": "",
            "completed_stages": [],
            "pending_stages": req_pending if due else [],
        }
    try:
        last_dt = datetime.fromisoformat(last_iso[:19])
    except ValueError:
        return {
            "due": True,
            "reason": "unparseable_last_cron_timestamp",
            "slot_date": slot_date,
            "expected_slot": expected_iso,
            "last_cron_run_at": last_iso,
            "completed_stages": [],
            "pending_stages": req_pending,
        }
    due = last_dt < expected_slot
    return {
        "due": due,
        "reason": "missed_scheduled_slot" if due else "already_ran_for_slot",
        "slot_date": slot_date,
        "expected_slot": expected_iso,
        "last_cron_run_at": last_iso,
        "completed_stages": [] if due else ["sk18"],
        "pending_stages": req_pending if due else [],
    }


def has_daily_slot_run_today(
    db: DualDatabaseAdapter,
    *,
    digest_hour: int = 8,
    digest_minute: int = 30,
    required_stages: tuple[str, ...] | list[str] | None = None,
    now: datetime | None = None,
) -> bool:
    """Helper tương thích gọn: trả `True` nếu slot cron gần nhất đã hoàn tất (không cần catch-up)."""
    return not bool(
        should_run_startup_catchup(
            db,
            digest_hour=digest_hour,
            digest_minute=digest_minute,
            required_stages=required_stages,
            now=now,
        ).get("due")
    )


_OPS_REPORT_FILE_RE = None


def prune_old_reports(
    output_dir: Path,
    *,
    report_retention_days: int = 90,
    csv_window_days: int = 365,
    dry_run: bool = False,
    today: datetime | None = None,
) -> dict[str, Any]:
    """Tác vụ Housekeeping #8: xoay vòng `outputs/reports/ops_report_YYYY-MM-DD.{md,json}` & cắt cuộn CSV KPI.

    - Luôn giữ tối thiểu **1 bộ báo cáo mới nhất** ngay cả khi toàn bộ đã quá `report_retention_days` (mặc định 90 ngày).
    - Cắt cuộn `ops_kpis_timeseries.csv` theo cửa sổ `csv_window_days` (mặc định 365 ngày); các dòng cũ hơn
      được tách lưu sang `outputs/reports/archive/ops_kpis_<YYYY>.csv` thay vì xóa mất.
    """
    import csv
    import os
    import re

    reports_dir = output_dir / "reports"
    if not reports_dir.is_dir():
        return {
            "files_removed": 0,
            "files_kept": 0,
            "bytes_freed": 0,
            "csv_rows_archived": 0,
            "csv_rows_kept": 0,
            "samples": [],
        }

    ref_date = (today or datetime.now()).date()
    cutoff_rep = ref_date - timedelta(days=max(1, int(report_retention_days)))
    cutoff_csv = ref_date - timedelta(days=max(7, int(csv_window_days)))
    pat = re.compile(r"^ops_report_(\d{4}-\d{2}-\d{2})\.(md|json)$")

    dated_files: list[tuple[Any, Path]] = []
    for fp in sorted(reports_dir.iterdir()):
        if not fp.is_file():
            continue
        m = pat.match(fp.name)
        if not m:
            continue
        try:
            fdate = datetime.strptime(m.group(1), "%Y-%m-%d").date()
        except ValueError:
            continue
        dated_files.append((fdate, fp))

    latest_date = max((d for d, _ in dated_files), default=None)
    files_removed = 0
    files_kept = 0
    bytes_freed = 0
    samples: list[str] = []

    for fdate, fp in dated_files:
        if fdate < cutoff_rep and fdate != latest_date:
            try:
                sz = fp.stat().st_size
                if not dry_run:
                    fp.unlink(missing_ok=True)
                files_removed += 1
                bytes_freed += sz
                if len(samples) < 10:
                    samples.append(fp.name)
            except OSError as exc:
                logger.debug("Không xóa được báo cáo cũ '%s': %s", fp.name, exc)
        else:
            files_kept += 1

    csv_path = reports_dir / "ops_kpis_timeseries.csv"
    csv_archived = 0
    csv_kept = 0
    if csv_path.is_file():
        try:
            with csv_path.open("r", encoding="utf-8", newline="") as fh:
                reader = csv.DictReader(fh)
                fieldnames = list(reader.fieldnames or [])
                all_rows = list(reader)
            keep_rows: list[dict[str, Any]] = []
            archive_by_year: dict[str, list[dict[str, Any]]] = {}
            for r in all_rows:
                rd_str = str(r.get("report_date") or "").strip()
                try:
                    rd = datetime.strptime(rd_str, "%Y-%m-%d").date()
                except ValueError:
                    keep_rows.append(r)
                    continue
                if rd < cutoff_csv:
                    archive_by_year.setdefault(str(rd.year), []).append(r)
                    csv_archived += 1
                else:
                    keep_rows.append(r)
            csv_kept = len(keep_rows)
            if csv_archived > 0 and not dry_run and fieldnames:
                arch_dir = reports_dir / "archive"
                arch_dir.mkdir(parents=True, exist_ok=True)
                for yr, yr_rows in archive_by_year.items():
                    arch_fp = arch_dir / f"ops_kpis_{yr}.csv"
                    existing_map: dict[str, dict[str, Any]] = {}
                    if arch_fp.is_file():
                        with arch_fp.open("r", encoding="utf-8", newline="") as af:
                            for er in csv.DictReader(af):
                                existing_map[str(er.get("report_date") or "")] = er
                    for nr in yr_rows:
                        existing_map[str(nr.get("report_date") or "")] = nr
                    tmp_a = arch_fp.with_suffix(f".csv.{os.getpid()}.tmp")
                    with tmp_a.open("w", encoding="utf-8", newline="") as af:
                        w = csv.DictWriter(af, fieldnames=fieldnames)
                        w.writeheader()
                        for dk in sorted(existing_map.keys()):
                            w.writerow({k: existing_map[dk].get(k, "") for k in fieldnames})
                    os.replace(tmp_a, arch_fp)
                tmp_c = csv_path.with_suffix(f".csv.{os.getpid()}.tmp")
                with tmp_c.open("w", encoding="utf-8", newline="") as cf:
                    w = csv.DictWriter(cf, fieldnames=fieldnames)
                    w.writeheader()
                    for kr in keep_rows:
                        w.writerow({k: kr.get(k, "") for k in fieldnames})
                os.replace(tmp_c, csv_path)
        except OSError as exc:
            logger.debug("Không xoay vòng được ops_kpis_timeseries.csv: %s", exc)

    return {
        "files_removed": files_removed,
        "files_kept": files_kept,
        "bytes_freed": bytes_freed,
        "csv_rows_archived": csv_archived,
        "csv_rows_kept": csv_kept,
        "samples": samples,
    }


def prune_old_chat_artifacts(
    output_dir: Path,
    *,
    max_age_days: int = 30,
    dry_run: bool = True,
    now_ts: float | None = None,
) -> dict[str, Any]:
    """Dọn tệp ảnh biểu đồ / `.docx` tạm trong `outputs/chat_artifacts/` quá `max_age_days` ngày."""
    art_dir = (output_dir / "chat_artifacts").resolve()
    if not art_dir.is_dir():
        return {"files_removed": 0, "bytes_freed": 0, "samples": []}

    ref = now_ts if now_ts is not None else time.time()
    cutoff = ref - max(1, int(max_age_days)) * 86400
    removed = 0
    bytes_freed = 0
    samples: list[str] = []

    for f in sorted(art_dir.rglob("*")):
        if not f.is_file() or not _is_within(f, art_dir):
            continue
        size, mtime = _safe_stat_size_mtime(f)
        if mtime <= 0 or mtime >= cutoff:
            continue
        freed = _remove_file(f, art_dir, dry_run=dry_run)
        removed += 1
        bytes_freed += freed or size
        if len(samples) < 10:
            samples.append(f.name)

    _remove_empty_dirs(art_dir, dry_run=dry_run)
    return {"files_removed": removed, "bytes_freed": bytes_freed, "samples": samples}


def run_housekeeping(
    *,
    db: DualDatabaseAdapter | None = None,
    output_dir: Path | None = None,
    skills_dir: Path | None = None,
    dry_run: bool = False,
    template_cache_days: int | None = None,
    template_cache_max_mb: int | None = None,
    output_dir_days: int | None = None,
    keep_db_backups: int | None = None,
    log_retention_days: int | None = None,
    snapshot_retention_days: int | None = None,
    audit_retention_days: int | None = None,
    staging_archive_days: int | None = None,
    keep_skill_backups: int | None = None,
    trace_retention_days: int | None = None,
    report_retention_days: int | None = None,
    report_csv_window_days: int | None = None,
    run_wal_checkpoint: bool = True,
    emit_trace: bool = True,
    trigger_source: str = "manual",
    now: datetime | None = None,
) -> dict[str, Any]:
    """Chạy trọn gói Housekeeping định kỳ (an toàn, idempotent, hỗ trợ `dry_run=True`)."""
    t0 = time.perf_counter()
    settings = get_settings()
    adapter = db or DualDatabaseAdapter()
    out_dir = (output_dir or settings.resolved_output_dir).resolve()
    sk_dir = (skills_dir or (PROJECT_ROOT / "skills")).resolve()
    ref_dt = now or datetime.now()
    ref_ts = ref_dt.timestamp()

    tpl_res = prune_template_cache(
        out_dir,
        max_age_days=settings.housekeeping_template_cache_days if template_cache_days is None else template_cache_days,
        max_total_mb=settings.housekeeping_template_cache_max_mb if template_cache_max_mb is None else template_cache_max_mb,
        dry_run=dry_run,
        now_ts=ref_ts,
    )
    iso_dirs_res = prune_old_workflow_output_dirs(
        out_dir,
        max_age_days=settings.housekeeping_output_dir_days if output_dir_days is None else output_dir_days,
        dry_run=dry_run,
        now_ts=ref_ts,
    )
    bak_res = (
        {"sets_kept": 0, "sets_removed": 0, "files_removed": 0, "bytes_freed": 0, "samples": []}
        if getattr(adapter, "is_postgres", False) or str(adapter.sqlite_path) == ":memory:"
        else prune_db_backups(
            Path(adapter.sqlite_path),
            keep_latest=settings.housekeeping_keep_db_backups if keep_db_backups is None else keep_db_backups,
            dry_run=dry_run,
        )
    )
    log_res = prune_runtime_logs(
        out_dir,
        log_retention_days=settings.housekeeping_log_retention_days if log_retention_days is None else log_retention_days,
        dry_run=dry_run,
        now_ts=ref_ts,
    )
    sk_hist_res = prune_skill_history_backups(
        sk_dir,
        keep_per_skill=settings.housekeeping_keep_skill_backups if keep_skill_backups is None else keep_skill_backups,
        dry_run=dry_run,
    )
    rep_res = prune_old_reports(
        out_dir,
        report_retention_days=(
            settings.housekeeping_report_retention_days if report_retention_days is None else report_retention_days
        ),
        csv_window_days=(
            settings.housekeeping_report_csv_window_days if report_csv_window_days is None else report_csv_window_days
        ),
        dry_run=dry_run,
        today=ref_dt,
    )
    chat_art_res = prune_old_chat_artifacts(
        out_dir,
        max_age_days=settings.housekeeping_output_dir_days if output_dir_days is None else output_dir_days,
        dry_run=dry_run,
        now_ts=ref_ts,
    )

    tr_days = settings.trace_retention_days if trace_retention_days is None else int(trace_retention_days)
    trace_dir = out_dir / "traces"
    traces_removed = 0
    if trace_dir.is_dir():
        if dry_run:
            cutoff_date = ref_dt.date() - timedelta(days=max(1, tr_days))
            for tf in trace_dir.glob("*.jsonl"):
                try:
                    if datetime.strptime(tf.stem, "%Y-%m-%d").date() < cutoff_date:
                        traces_removed += 1
                except ValueError:
                    continue
        else:
            traces_removed = prune_old_traces(trace_dir=trace_dir, retention_days=max(1, tr_days), today=ref_dt.date())

    lstore = LearningGovernanceStore(adapter=adapter)
    db_res = lstore.prune_old_records(
        snapshot_retention_days=settings.housekeeping_snapshot_retention_days if snapshot_retention_days is None else snapshot_retention_days,
        audit_retention_days=settings.housekeeping_audit_retention_days if audit_retention_days is None else audit_retention_days,
        staging_archive_days=settings.housekeeping_staging_archive_days if staging_archive_days is None else staging_archive_days,
        dry_run=dry_run,
        now=ref_dt,
    )
    wal_res = checkpoint_sqlite_wal(adapter, dry_run=dry_run) if run_wal_checkpoint else {"executed": False, "reason": "skipped"}

    total_files = (
        tpl_res["files_removed"]
        + iso_dirs_res["files_removed"]
        + bak_res["files_removed"]
        + log_res["files_removed"]
        + sk_hist_res["files_removed"]
        + rep_res["files_removed"]
        + chat_art_res["files_removed"]
        + traces_removed
    )
    total_bytes = (
        tpl_res["bytes_freed"]
        + iso_dirs_res["bytes_freed"]
        + bak_res["bytes_freed"]
        + log_res["bytes_freed"]
        + sk_hist_res["bytes_freed"]
        + rep_res["bytes_freed"]
        + chat_art_res["bytes_freed"]
    )
    total_db_rows = int(db_res.get("total_rows_pruned", 0))
    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)

    report: dict[str, Any] = {
        "ok": True,
        "dry_run": bool(dry_run),
        "trigger_source": trigger_source,
        "ran_at": ref_dt.isoformat(timespec="seconds"),
        "latency_ms": latency_ms,
        "total_files_removed": total_files,
        "total_dirs_removed": iso_dirs_res["dirs_removed"],
        "total_bytes_freed": total_bytes,
        "total_mb_freed": round(total_bytes / (1024.0 * 1024.0), 2),
        "total_db_rows_pruned": total_db_rows,
        "template_cache": tpl_res,
        "workflow_output_dirs": iso_dirs_res,
        "db_backups": bak_res,
        "runtime_logs": log_res,
        "skill_history": sk_hist_res,
        "reports_retention": rep_res,
        "chat_artifacts": chat_art_res,
        "traces_removed": traces_removed,
        "db_retention": db_res,
        "wal_checkpoint": wal_res,
    }
    if emit_trace:
        record_trace_event(
            "housekeeping",
            payload={
                "trigger_source": trigger_source,
                "dry_run": bool(dry_run),
                "files_removed": total_files,
                "dirs_removed": iso_dirs_res["dirs_removed"],
                "mb_freed": report["total_mb_freed"],
                "db_rows_pruned": total_db_rows,
                "wal_checkpointed": bool(wal_res.get("executed")),
                "ok": True,
                "latency_ms": latency_ms,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
            trace_dir=trace_dir,
        )
    return report
