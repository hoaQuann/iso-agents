"""Lớp 4: Lưu trữ lịch sử dự án tư vấn qua `DualDatabaseAdapter` (chạy đồng nhất cả SQLite WAL lẫn PostgreSQL Cloud)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

from src.core.state import CompanyProfile
from src.knowledge.db_adapter import DualDatabaseAdapter


class ClientMemoryStore:
    """Lưu lịch sử dự án tư vấn & hồ sơ khách hàng dài hạn trên `DualDatabaseAdapter` (tương thích ngược `db_path`)."""

    def __init__(
        self,
        db_path: Path | None = None,
        *,
        db: DualDatabaseAdapter | None = None,
    ) -> None:
        self.db = db or (
            DualDatabaseAdapter(database_url="", sqlite_path=db_path)
            if db_path is not None
            else DualDatabaseAdapter()
        )
        self.db_path = self.db.sqlite_path
        self._init_db()

    def _init_db(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS client_projects (
                task_id TEXT PRIMARY KEY,
                company_name TEXT NOT NULL,
                tax_code TEXT NOT NULL,
                profile_json TEXT NOT NULL,
                status TEXT NOT NULL,
                output_dir TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )

    def save_project(
        self,
        task_id: str,
        profile: CompanyProfile,
        *,
        status: str,
        output_dir: str = "",
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            """
            INSERT INTO client_projects
            (task_id, company_name, tax_code, profile_json, status, output_dir, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                profile_json = excluded.profile_json,
                status = excluded.status,
                output_dir = excluded.output_dir,
                updated_at = excluded.updated_at
            """,
            (
                task_id,
                profile.company_full_name,
                profile.tax_code,
                profile.model_dump_json(),
                status,
                output_dir,
                now,
                now,
            ),
        )

    def list_recent_projects(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT task_id, company_name, tax_code, status, output_dir, created_at, updated_at
            FROM client_projects ORDER BY updated_at DESC LIMIT ?
            """,
            (limit,),
        )
        return [
            {
                "task_id": r[0],
                "company_name": r[1],
                "tax_code": r[2],
                "status": r[3],
                "output_dir": r[4],
                "created_at": r[5],
                "updated_at": r[6],
            }
            for r in rows
        ]
