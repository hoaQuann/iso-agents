"""Lớp trừu tượng cơ sở dữ liệu kép: Tự động dùng PostgreSQL (Neon/Supabase trên Vercel) hoặc SQLite cục bộ."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from src.core.settings import get_settings


class DualDatabaseAdapter:
    """Adapter thống nhất SQL giúp code chạy mượt cả trên SQLite (local) lẫn PostgreSQL (Vercel Cloud)."""

    def __init__(self, *, database_url: str | None = None, sqlite_path: Path | None = None) -> None:
        settings = get_settings()
        self.database_url = (database_url if database_url is not None else settings.effective_database_url).strip()
        self.is_postgres = self.database_url.startswith(("postgres://", "postgresql://"))
        if self.is_postgres and self.database_url.startswith("postgres://"):
            self.database_url = "postgresql://" + self.database_url[len("postgres://") :]
        if self.is_postgres:
            try:
                import psycopg  # type: ignore  # noqa: F401
            except ImportError:
                if not settings.is_vercel:
                    # Fallback an toàn về SQLite khi chạy cục bộ chưa cài extra psycopg
                    self.is_postgres = False
                else:
                    raise
        self.sqlite_path = sqlite_path or settings.resolved_sqlite_path
        if not self.is_postgres:
            self.sqlite_path.parent.mkdir(parents=True, exist_ok=True)

    def _adapt_sql(self, sql: str) -> str:
        """Chuyển đổi placeholder '?' sang '%s' khi chạy PostgreSQL."""
        if self.is_postgres:
            return sql.replace("?", "%s")
        return sql

    @contextmanager
    def connect(self) -> Iterator[Any]:
        if self.is_postgres:
            import psycopg  # type: ignore

            conn_url = self.database_url
            # Tự động bật sslmode=require cho Supabase / Neon nếu chuỗi URI chưa khai báo sslmode
            if (
                "sslmode=" not in conn_url.lower()
                and "localhost" not in conn_url.lower()
                and "127.0.0.1" not in conn_url.lower()
            ):
                sep = "&" if "?" in conn_url else "?"
                conn_url = f"{conn_url}{sep}sslmode=require"

            # prepare_threshold=None bắt buộc cho Supabase Transaction Pooler (PgBouncer cổng 6543)
            conn = psycopg.connect(conn_url, autocommit=False, prepare_threshold=None)
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()
        else:
            conn = sqlite3.connect(str(self.sqlite_path), timeout=15.0)
            try:
                conn.execute("PRAGMA busy_timeout=15000")
                if str(self.sqlite_path) != ":memory:":
                    conn.execute("PRAGMA journal_mode=WAL")
                    conn.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.OperationalError:
                pass
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        adapted = self._adapt_sql(sql)
        with self.connect() as conn:
            cur = conn.cursor()
            cur.execute(adapted, params)

    def fetchone(self, sql: str, params: tuple[Any, ...] = ()) -> tuple[Any, ...] | None:
        adapted = self._adapt_sql(sql)
        with self.connect() as conn:
            cur = conn.cursor()
            cur.execute(adapted, params)
            return cur.fetchone()

    def fetchall(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        adapted = self._adapt_sql(sql)
        with self.connect() as conn:
            cur = conn.cursor()
            cur.execute(adapted, params)
            return list(cur.fetchall())

    def blob_type(self) -> str:
        return "BYTEA" if self.is_postgres else "BLOB"

    def wrap_bytes(self, data: bytes) -> Any:
        return data

    def ensure_column(self, table: str, column: str, definition: str) -> bool:
        """Thêm cột mới an toàn (migration tương thích ngược) nếu bảng chưa có cột đó."""
        if self.is_postgres:
            row = self.fetchone(
                """
                SELECT 1 FROM information_schema.columns
                WHERE table_name = ? AND column_name = ?
                """,
                (table, column),
            )
            if row is not None:
                return False
            self.execute(f"ALTER TABLE {table} ADD COLUMN IF NOT EXISTS {column} {definition}")
            return True

        rows = self.fetchall(f"PRAGMA table_info({table})")
        existing_cols = {str(r[1]).lower() for r in rows}
        if column.lower() in existing_cols:
            return False
        self.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
        return True
