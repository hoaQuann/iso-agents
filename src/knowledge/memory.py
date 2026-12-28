"""Lớp 4: Lưu trữ lịch sử dự án tư vấn qua `DualDatabaseAdapter` (chạy đồng nhất cả SQLite WAL lẫn PostgreSQL Cloud)."""

from __future__ import annotations

from datetime import datetime
import logging
from pathlib import Path
from typing import Any

from src.core.state import CompanyProfile
from src.knowledge.db_adapter import DualDatabaseAdapter

logger = logging.getLogger("iso_agent.memory")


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
        self.db.ensure_column("client_projects", "owner_id", "TEXT NOT NULL DEFAULT 'admin'")

    def save_project(
        self,
        task_id: str,
        profile: CompanyProfile,
        *,
        status: str,
        output_dir: str = "",
        owner_id: str = "admin",
    ) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        clean_owner = (owner_id or "admin").strip() or "admin"
        self.db.execute(
            """
            INSERT INTO client_projects
            (task_id, company_name, tax_code, profile_json, status, output_dir, owner_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                profile_json = excluded.profile_json,
                status = excluded.status,
                output_dir = excluded.output_dir,
                owner_id = CASE
                    WHEN excluded.owner_id != '' AND excluded.owner_id != 'admin' THEN excluded.owner_id
                    WHEN client_projects.owner_id = '' THEN 'admin'
                    ELSE client_projects.owner_id
                END,
                updated_at = excluded.updated_at
            """,
            (
                task_id,
                profile.company_full_name,
                profile.tax_code,
                profile.model_dump_json(),
                status,
                output_dir,
                clean_owner,
                now,
                now,
            ),
        )
        self._sync_project_to_crm_safe(
            task_id=task_id,
            profile=profile,
            status=status,
            output_dir=output_dir,
            fallback_owner=clean_owner,
        )

    def _sync_project_to_crm_safe(
        self,
        *,
        task_id: str,
        profile: CompanyProfile,
        status: str,
        output_dir: str,
        fallback_owner: str,
    ) -> None:
        """Non-fatal local-first write-through sync into CRM SSOT."""
        try:
            from src.crm.unified_sync_service import sync_delivery_project_to_crm

            row = self.db.fetchone("SELECT owner_id FROM client_projects WHERE task_id = ?", (task_id,))
            persisted_owner = str(row[0] or fallback_owner) if row is not None else fallback_owner
            sync_delivery_project_to_crm(
                self.db,
                {
                    "task_id": task_id,
                    "company_name": profile.company_full_name,
                    "tax_code": profile.tax_code,
                    "profile": profile.model_dump(),
                    "status": status,
                    "output_dir": output_dir,
                    "owner_id": persisted_owner,
                },
                provision_local_folders=True,
            )
        except Exception as exc:
            logger.debug("Skip CRM SSOT sync on save_project (%s): %s", task_id, exc)

    def list_recent_projects(
        self,
        limit: int = 20,
        *,
        owner_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        if owner_ids is not None:
            clean_ids = sorted({str(x).strip() for x in owner_ids if str(x).strip()})
            if not clean_ids:
                return []
            placeholders = ", ".join(["?"] * len(clean_ids))
            rows = self.db.fetchall(
                f"""
                SELECT task_id, company_name, tax_code, status, output_dir, created_at, updated_at, owner_id
                FROM client_projects
                WHERE owner_id IN ({placeholders})
                ORDER BY updated_at DESC LIMIT ?
                """,
                (*clean_ids, limit),
            )
        else:
            rows = self.db.fetchall(
                """
                SELECT task_id, company_name, tax_code, status, output_dir, created_at, updated_at, owner_id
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
                "owner_id": r[7] or "admin",
            }
            for r in rows
        ]
