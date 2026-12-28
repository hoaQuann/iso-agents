"""WAL-safe online backup & idempotent CLI backfill for CRM Khach hang 360 SSOT.

Usage:
    uv run python scripts/backfill_crm_ssot.py --db data/iso_agent.db --dry-run --json
    uv run python scripts/backfill_crm_ssot.py --db data/iso_agent.db --commit --backup --json
"""

from __future__ import annotations

import argparse
from datetime import datetime
import json
from pathlib import Path
import sqlite3
import sys
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.crm.unified_sync_service import run_full_ssot_backfill  # noqa: E402
from src.knowledge.db_adapter import DualDatabaseAdapter  # noqa: E402


def backup_sqlite_online(src_path: Path, dest_path: Path) -> Path:
    """Create a WAL-safe online backup using ``sqlite3.Connection.backup()`` and verify ``PRAGMA quick_check``."""
    src = Path(src_path).resolve()
    dest = Path(dest_path).resolve()
    if not src.is_file():
        raise FileNotFoundError(f"Source SQLite database not found: {src}")
    if src == dest:
        raise ValueError("Backup destination path must differ from source database path.")
    dest.parent.mkdir(parents=True, exist_ok=True)

    src_conn = sqlite3.connect(str(src), timeout=30.0)
    dst_conn = sqlite3.connect(str(dest), timeout=30.0)
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
        check_rows = dst_conn.execute("PRAGMA quick_check").fetchall()
        statuses = [str(row[0]).strip().lower() for row in check_rows if row]
        if statuses != ["ok"]:
            raise RuntimeError(f"PRAGMA quick_check failed on backup '{dest}': {check_rows!r}")
    finally:
        dst_conn.close()
        src_conn.close()
    return dest


def _resolve_db_path(raw_db: str) -> Path:
    candidate = Path(raw_db)
    if candidate.is_absolute():
        return candidate
    if raw_db == "data/iso_agent.db":
        return (PROJECT_ROOT / candidate).resolve()
    cwd_target = (Path.cwd() / candidate).resolve()
    if cwd_target.exists() or cwd_target.parent.exists():
        return cwd_target
    return (PROJECT_ROOT / candidate).resolve()


def _build_backup_path(db_path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    return db_path.parent / f"{db_path.name}.bak_pre_crm_ssot_{stamp}"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Idempotent CRM Khach hang 360 SSOT backfill with WAL-safe online backup.",
    )
    parser.add_argument("--db", default="data/iso_agent.db", help="Path to target SQLite database.")
    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument("--dry-run", action="store_true", help="Inspect counts and pricing plan without writing.")
    mode_group.add_argument("--commit", action="store_true", help="Execute live backfill into CRM SSOT tables.")
    parser.add_argument(
        "--backup",
        action="store_true",
        help="Create WAL-safe online backup (<db>.bak_pre_crm_ssot_<YYYYMMDD_HHMMSS>) before writing.",
    )
    parser.add_argument("--no-local-folders", action="store_true", help="Skip provisioning local workspace folders.")
    parser.add_argument("--no-pricing", action="store_true", help="Skip seeding ISOCERT pricing catalog from YAML.")
    parser.add_argument("--json", action="store_true", help="Print report as JSON.")
    return parser


def _execute_cli(args: argparse.Namespace) -> dict[str, Any]:
    db_path = _resolve_db_path(args.db)
    dry_run = not bool(args.commit)

    if dry_run and not db_path.is_file():
        return {
            "ok": False,
            "dry_run": True,
            "db_path": str(db_path),
            "backup_path": None,
            "error": f"Database file not found: {db_path}",
        }

    backup_path: str | None = None
    if args.backup:
        if not db_path.is_file():
            return {
                "ok": False,
                "dry_run": dry_run,
                "db_path": str(db_path),
                "backup_path": None,
                "error": f"Cannot backup missing database file: {db_path}",
            }
        created_backup = backup_sqlite_online(db_path, _build_backup_path(db_path))
        backup_path = str(created_backup)

    db = DualDatabaseAdapter(database_url="", sqlite_path=db_path)
    try:
        report = run_full_ssot_backfill(
            db,
            dry_run=dry_run,
            provision_local_folders=not bool(args.no_local_folders),
            seed_pricing=not bool(args.no_pricing),
        )
    except Exception as exc:
        report = {"ok": False, "dry_run": dry_run, "error": str(exc)}
    report["db_path"] = str(db_path)
    report["backup_path"] = backup_path
    return report


def _format_summary(report: dict[str, Any]) -> str:
    if not report.get("ok"):
        return f"[ERROR] CRM SSOT backfill failed: {report.get('error', 'unknown error')}"
    mode = "DRY-RUN" if report.get("dry_run") else "COMMIT"
    lines = [
        f"[OK] CRM SSOT backfill ({mode}) on {report.get('db_path')}",
        f"  backup_path={report.get('backup_path') or 'none'}",
    ]
    if report.get("dry_run"):
        lines.append(
            "  found: "
            f"sales_companies={report.get('sales_companies_found', 0)}, "
            f"sales_sessions={report.get('sales_sessions_found', 0)}, "
            f"delivery_projects={report.get('delivery_projects_found', 0)}, "
            f"memory={report.get('memory_records_found', 0)}, "
            f"pricing_planned={report.get('pricing_items_planned', 0)}"
        )
    else:
        lines.append(
            "  synced: "
            f"accounts={report.get('accounts_synced', 0)}, "
            f"engagements={report.get('engagements_synced', 0)}, "
            f"folders={report.get('folders_provisioned', 0)}, "
            f"files={report.get('files_linked', 0)}, "
            f"memory={report.get('memory_merged', 0)}, "
            f"pricing={report.get('pricing_items_seeded', 0)}, "
            f"views={report.get('views_created', 0)}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    try:
        report = _execute_cli(args)
    except Exception as exc:
        report = {
            "ok": False,
            "dry_run": not bool(args.commit),
            "db_path": str(_resolve_db_path(args.db)),
            "backup_path": None,
            "error": str(exc),
        }

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(_format_summary(report))
    return 0 if report.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
