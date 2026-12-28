"""Lớp trừu tượng cơ sở dữ liệu kép: Tự động dùng PostgreSQL (Neon/Supabase trên Vercel) hoặc SQLite cục bộ."""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from src.core.settings import get_settings

logger = logging.getLogger("iso_agent.db_adapter")
_WAL_INIT_LOCK = threading.Lock()
_WAL_INITIALIZED_PATHS: set[str] = set()
_SQLITE_WRITE_EPOCHS: dict[str, int] = {}


def get_sqlite_write_epoch(sqlite_path: Path | str) -> int:
    """Bộ đếm commit có thay đổi dữ liệu trong tiến trình cho 1 file SQLite (dùng cho fast-path RAM cache)."""
    raw = str(sqlite_path)
    if raw == ":memory:":
        return 0
    try:
        key = str(Path(sqlite_path).resolve())
    except OSError:
        key = raw
    with _WAL_INIT_LOCK:
        return int(_SQLITE_WRITE_EPOCHS.get(key, 0))


def reset_sqlite_wal_cache() -> None:
    """Xóa cache đường dẫn SQLite đã bật WAL (dùng trong test khi tạo/xóa file DB tại chỗ)."""
    with _WAL_INIT_LOCK:
        _WAL_INITIALIZED_PATHS.clear()
        _SQLITE_WRITE_EPOCHS.clear()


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
            conn = sqlite3.connect(str(self.sqlite_path), timeout=30.0)
            raw_path = str(self.sqlite_path)
            wal_key = raw_path
            try:
                conn.execute("PRAGMA busy_timeout=30000")
                if raw_path != ":memory:":
                    try:
                        wal_key = str(self.sqlite_path.resolve())
                    except OSError:
                        wal_key = raw_path
                    if wal_key not in _WAL_INITIALIZED_PATHS:
                        conn.execute("PRAGMA journal_mode=WAL")
                        with _WAL_INIT_LOCK:
                            _WAL_INITIALIZED_PATHS.add(wal_key)
                    # `synchronous=NORMAL` là thiết lập theo từng connection trong SQLite
                    conn.execute("PRAGMA synchronous=NORMAL")
            except sqlite3.OperationalError as exc:
                logger.debug("Không thể áp dụng PRAGMA SQLite cho '%s': %s", self.sqlite_path, exc)
            try:
                yield conn
                changes = conn.total_changes
                conn.commit()
                if changes > 0 and raw_path != ":memory:":
                    with _WAL_INIT_LOCK:
                        _SQLITE_WRITE_EPOCHS[wal_key] = _SQLITE_WRITE_EPOCHS.get(wal_key, 0) + 1
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> None:
        adapted = self._adapt_sql(sql)
        delays = (0.25, 0.5, 1.0)
        for attempt in range(len(delays) + 1):
            try:
                with self.connect() as conn:
                    cur = conn.cursor()
                    cur.execute(adapted, params)
                return
            except sqlite3.OperationalError as exc:
                msg = str(exc).lower()
                is_transient_lock = (not self.is_postgres) and ("locked" in msg or "busy" in msg)
                if is_transient_lock and attempt < len(delays):
                    logger.warning("SQLite tạm bận (%s), thử lại lần %d...", exc, attempt + 1)
                    time.sleep(delays[attempt])
                    continue
                raise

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
