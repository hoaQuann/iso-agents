"""CLI importer for ISSQ / Partner multi-organization capability Excel workbooks."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile

import httpx

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.user_auth import ADMIN_PRINCIPAL  # noqa: E402
from src.enterprise.capability_importer import import_issq_workbook_from_path  # noqa: E402
from src.knowledge.db_adapter import DualDatabaseAdapter  # noqa: E402
from src.knowledge.schema_migrations import upgrade_enterprise_schema  # noqa: E402


def _download_sheet_xlsx(spreadsheet_id: str, dest_path: Path) -> None:
    url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/export?format=xlsx"
    with httpx.Client(timeout=60.0, follow_redirects=True) as client:
        resp = client.get(url)
        resp.raise_for_status()
        dest_path.write_bytes(resp.content)


def main() -> int:
    parser = argparse.ArgumentParser(description="Import bảng hồ sơ năng lực 20 sheet (ISSQ/đối tác) vào Enterprise ISO CRM.")
    src_group = parser.add_mutually_exclusive_group(required=True)
    src_group.add_argument("--xlsx", type=Path, help="Đường dẫn tệp .xlsx cục bộ.")
    src_group.add_argument("--spreadsheet-id", type=str, help="Google Spreadsheet ID (tải export XLSX read-only).")
    parser.add_argument("--org-code", default="ISSQ", help="Mã tổ chức cung cấp (mặc định: ISSQ).")
    parser.add_argument("--db", type=Path, default=None, help="Đường dẫn SQLite DB (bỏ trống dùng DB cấu hình).")
    parser.add_argument("--apply", action="store_true", help="Ghi thật vào DB (mặc định chỉ --dry-run).")
    args = parser.parse_args()

    db = DualDatabaseAdapter(sqlite_path=args.db) if args.db else DualDatabaseAdapter()
    dry_run = not args.apply
    if not dry_run:
        upgrade_enterprise_schema(db, seed_defaults=True)

    tmp_path: Path | None = None
    try:
        if args.spreadsheet_id:
            with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tf:
                tmp_path = Path(tf.name)
            _download_sheet_xlsx(args.spreadsheet_id.strip(), tmp_path)
            target = tmp_path
        else:
            target = args.xlsx
        result = import_issq_workbook_from_path(
            db, target, org_code=args.org_code, principal=ADMIN_PRINCIPAL, dry_run=dry_run
        )
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        if tmp_path is not None and tmp_path.exists():
            tmp_path.unlink(missing_ok=True)


if __name__ == "__main__":
    raise SystemExit(main())
