"""Kho Trí Nhớ Bền Vững trên Web (Persistent Web Memory): Hội thoại, Trí nhớ Khách hàng dài hạn, Trạng thái HITL & File Word."""

from __future__ import annotations

import json
import logging
import re
import zipfile
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any
from uuid import uuid4

from src.core.state import (
    CompanyProfile,
    DocumentAST,
    HandoffMessage,
    MasterDocumentPlan,
    OperationalFormDraft,
    QAReport,
    SubAgentFinding,
    SubTaskSpec,
)
from src.knowledge.db_adapter import DualDatabaseAdapter

logger = logging.getLogger("iso_agent.persistent_store")


class PersistentWebMemoryStore:
    """Lưu bền vững toàn bộ phiên trò chuyện, lịch sử chat, trạng thái HITL & tệp DOCX đã sinh (Postgres trên Vercel / SQLite local)."""

    def __init__(self, adapter: DualDatabaseAdapter | None = None) -> None:
        self.db = adapter or DualDatabaseAdapter()
        self._init_schema()

    def _init_schema(self) -> None:
        blob_col = self.db.blob_type()
        with self.db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    session_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    company_name TEXT NOT NULL DEFAULT '',
                    tax_code TEXT NOT NULL DEFAULT '',
                    active_task_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'active',
                    workflow_state_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_conversations_task
                ON conversations(active_task_id, updated_at DESC)
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS conversation_messages (
                    message_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    agent_name TEXT NOT NULL DEFAULT '',
                    content TEXT NOT NULL,
                    metadata_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_conv_messages_session
                ON conversation_messages(session_id, created_at)
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS client_long_term_memory (
                    memory_key TEXT PRIMARY KEY,
                    company_name TEXT NOT NULL,
                    tax_code TEXT NOT NULL DEFAULT '',
                    profile_json TEXT NOT NULL DEFAULT '{}',
                    learned_facts_json TEXT NOT NULL DEFAULT '[]',
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS generated_documents (
                    artifact_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    doc_code TEXT NOT NULL,
                    file_name TEXT NOT NULL,
                    subfolder TEXT NOT NULL DEFAULT '',
                    qa_passed INTEGER NOT NULL DEFAULT 1,
                    docx_bytes {blob_col} NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_gen_docs_task
                ON generated_documents(task_id, doc_code)
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS operational_forms (
                    form_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    task_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    form_json TEXT NOT NULL,
                    docx_bytes {blob_col},
                    xlsx_bytes {blob_col},
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    reviewed_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_operational_forms_task
                ON operational_forms(task_id, created_at)
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS session_summaries (
                    summary_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    client_key TEXT NOT NULL DEFAULT '',
                    parent_summary_id TEXT NOT NULL DEFAULT '',
                    turn_start INTEGER NOT NULL,
                    turn_end INTEGER NOT NULL,
                    summary_text TEXT NOT NULL,
                    token_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_session_summaries_ses
                ON session_summaries(session_id, created_at)
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS chat_artifacts (
                    artifact_id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    message_id TEXT NOT NULL DEFAULT '',
                    client_key TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL,
                    title TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    file_path TEXT NOT NULL DEFAULT '',
                    artifact_bytes {blob_col},
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    qa_passed INTEGER NOT NULL DEFAULT 1,
                    metadata_json TEXT NOT NULL DEFAULT '{{}}',
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_chat_artifacts_session
                ON chat_artifacts(session_id, created_at DESC)
                """
            )

        # Migration tương thích ngược (giữ nguyên toàn bộ dữ liệu cũ trong data/iso_agent.db / Supabase)
        self.db.ensure_column("conversation_messages", "client_key", "TEXT NOT NULL DEFAULT ''")
        self.db.ensure_column("conversations", "owner_id", "TEXT NOT NULL DEFAULT 'admin'")
        self.db.ensure_column("generated_documents", "owner_id", "TEXT NOT NULL DEFAULT 'admin'")
        self.db.ensure_column("operational_forms", "owner_id", "TEXT NOT NULL DEFAULT 'admin'")
        self._init_cold_fts_index()

    def _init_cold_fts_index(self) -> None:
        """Khởi tạo chỉ mục Cold Session Archive (SQLite FTS5 có hỗ trợ dấu tiếng Việt / PostgreSQL tsvector GIN)."""
        if self.db.is_postgres:
            try:
                with self.db.connect() as conn:
                    cur = conn.cursor()
                    cur.execute(
                        """
                        ALTER TABLE conversation_messages
                        ADD COLUMN IF NOT EXISTS content_tsv tsvector
                        GENERATED ALWAYS AS (to_tsvector('simple', coalesce(content, ''))) STORED
                        """
                    )
                    cur.execute(
                        "CREATE INDEX IF NOT EXISTS idx_conv_msg_tsv ON conversation_messages USING GIN (content_tsv)"
                    )
            except Exception as exc:
                logger.debug("Bỏ qua tạo GIN index PostgreSQL content_tsv: %s", exc)
            return

        # Local SQLite: FTS5 Virtual Table + backfill tin nhắn cũ chưa có trong chỉ mục
        try:
            with self.db.connect() as conn:
                cur = conn.cursor()
                cur.execute(
                    """
                    CREATE VIRTUAL TABLE IF NOT EXISTS conversation_messages_fts USING fts5(
                        message_id UNINDEXED,
                        session_id UNINDEXED,
                        client_key UNINDEXED,
                        role UNINDEXED,
                        content,
                        tokenize = 'unicode61 remove_diacritics 2'
                    )
                    """
                )
                # Chỉ chạy UPDATE khi thực sự còn tin nhắn chưa có client_key (tránh giữ khóa ghi DB)
                has_empty = cur.execute(
                    "SELECT 1 FROM conversation_messages WHERE client_key = '' LIMIT 1"
                ).fetchone()
                if has_empty is not None:
                    cur.execute(
                        """
                        UPDATE conversation_messages
                        SET client_key = COALESCE(
                            NULLIF((SELECT c.tax_code FROM conversations c WHERE c.session_id = conversation_messages.session_id), ''),
                            session_id
                        )
                        WHERE client_key = ''
                        """
                    )
                # Backfill tuyến tính O(N) thay vì WHERE NOT EXISTS bậc hai O(N^2) trên cột UNINDEXED
                msg_cnt = int((cur.execute("SELECT COUNT(*) FROM conversation_messages").fetchone() or (0,))[0] or 0)
                fts_cnt = int((cur.execute("SELECT COUNT(*) FROM conversation_messages_fts").fetchone() or (0,))[0] or 0)
                if msg_cnt != fts_cnt:
                    if fts_cnt == 0 and msg_cnt > 0:
                        cur.execute(
                            """
                            INSERT INTO conversation_messages_fts (message_id, session_id, client_key, role, content)
                            SELECT message_id, session_id, client_key, role, content FROM conversation_messages
                            """
                        )
                    else:
                        existing_ids = {
                            str(r[0]) for r in cur.execute("SELECT message_id FROM conversation_messages_fts").fetchall()
                        }
                        missing_rows = [
                            row
                            for row in cur.execute(
                                "SELECT message_id, session_id, client_key, role, content FROM conversation_messages"
                            ).fetchall()
                            if str(row[0]) not in existing_ids
                        ]
                        if missing_rows:
                            cur.executemany(
                                "INSERT INTO conversation_messages_fts (message_id, session_id, client_key, role, content) VALUES (?, ?, ?, ?, ?)",
                                missing_rows,
                            )
        except Exception as exc:
            logger.debug("Bỏ qua khởi tạo bảng ảo conversation_messages_fts: %s", exc)

    # ==========================================================================
    # 1. QUẢN LÝ PHIÊN TRÒ CHUYỆN (CONVERSATION SESSIONS)
    # ==========================================================================

    @staticmethod
    def _infer_owner_id(session_id: str, owner_id: str | None = None) -> str:
        clean = (owner_id or "").strip()
        if clean:
            return clean
        sid = str(session_id or "").strip()
        m = re.match(r"^TG-(\d+)(?:-|$)", sid)
        if m:
            return f"tg:{m.group(1)}"
        if sid.startswith("TG-") and sid[3:].strip():
            return f"tg:{sid[3:].strip()}"
        return "admin"

    @classmethod
    def _effective_owner_id(cls, raw_owner: Any, session_id: str) -> str:
        val = str(raw_owner or "").strip()
        if val and val != "admin":
            return val
        inferred = cls._infer_owner_id(session_id, None)
        return inferred if inferred != "admin" else (val or "admin")

    def create_session(
        self,
        *,
        session_id: str | None = None,
        title: str = "Phiên tư vấn ISO mới",
        company_name: str = "",
        tax_code: str = "",
        owner_id: str | None = None,
    ) -> dict[str, Any]:
        sid = session_id or f"SES-{uuid4().hex[:10].upper()}"
        eff_owner = self._infer_owner_id(sid, owner_id)
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            """
            INSERT INTO conversations
            (session_id, title, company_name, tax_code, active_task_id, status, workflow_state_json, owner_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, '', 'active', '{}', ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                title = excluded.title,
                company_name = CASE WHEN excluded.company_name <> '' THEN excluded.company_name ELSE conversations.company_name END,
                tax_code = CASE WHEN excluded.tax_code <> '' THEN excluded.tax_code ELSE conversations.tax_code END,
                owner_id = CASE WHEN conversations.owner_id IN ('', 'admin') AND excluded.owner_id != 'admin' THEN excluded.owner_id ELSE conversations.owner_id END,
                updated_at = excluded.updated_at
            """,
            (sid, title, company_name, tax_code, eff_owner, now, now),
        )
        return self.get_session(sid) or {"session_id": sid, "title": title, "owner_id": eff_owner}

    def ensure_session(
        self,
        session_id: str,
        title: str = "Phiên tư vấn ISO",
        *,
        owner_id: str | None = None,
    ) -> dict[str, Any]:
        existing = self.get_session(session_id)
        if existing is not None:
            return existing
        return self.create_session(session_id=session_id, title=title, owner_id=owner_id)

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT session_id, title, company_name, tax_code, active_task_id, status, workflow_state_json, created_at, updated_at, owner_id
            FROM conversations WHERE session_id = ?
            """,
            (session_id,),
        )
        if row is None:
            return None
        return {
            "session_id": row[0],
            "title": row[1],
            "company_name": row[2],
            "tax_code": row[3],
            "active_task_id": row[4],
            "status": row[5],
            "workflow_state": json.loads(row[6] or "{}"),
            "created_at": row[7],
            "updated_at": row[8],
            "owner_id": self._effective_owner_id(row[9], str(row[0])),
        }

    def list_sessions(
        self,
        limit: int = 30,
        *,
        owner_ids: set[str] | None = None,
        include_archived: bool = False,
    ) -> list[dict[str, Any]]:
        where_clause = "" if include_archived else "WHERE COALESCE(status, 'active') <> 'archived' "
        rows = self.db.fetchall(
            f"""
            SELECT session_id, title, company_name, tax_code, active_task_id, status, created_at, updated_at, owner_id
            FROM conversations {where_clause}ORDER BY updated_at DESC LIMIT ?
            """,
            (limit if owner_ids is None else max(limit * 4, 200),),
        )
        items = [
            {
                "session_id": r[0],
                "title": r[1],
                "company_name": r[2],
                "tax_code": r[3],
                "active_task_id": r[4],
                "status": r[5],
                "created_at": r[6],
                "updated_at": r[7],
                "owner_id": self._effective_owner_id(r[8], str(r[0])),
            }
            for r in rows
        ]
        if owner_ids is not None:
            allowed = {str(x).strip() for x in owner_ids if str(x).strip()}
            items = [it for it in items if it["owner_id"] in allowed or it["session_id"] in allowed]
        return items[:limit]

    def rename_session(self, session_id: str, new_title: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            "UPDATE conversations SET title = ?, updated_at = ? WHERE session_id = ?",
            (new_title.strip() or "Phiên tư vấn ISO", now, session_id),
        )

    def archive_session(self, session_id: str) -> bool:
        """Lưu trữ mềm phiên trò chuyện (`status = 'archived'`), giữ nguyên dữ liệu lịch sử."""
        sid = str(session_id or "").strip()
        if not sid:
            return False
        now = datetime.now().isoformat(timespec="seconds")
        with self.db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                self.db._adapt_sql(
                    "UPDATE conversations SET status = 'archived', updated_at = ? WHERE session_id = ?"
                ),
                (now, sid),
            )
            return bool(cur.rowcount and cur.rowcount > 0)

    def count_session_messages(self, session_ids: list[str]) -> dict[str, int]:
        """Đếm nhanh số tin nhắn theo từng `session_id` bằng `GROUP BY` (phục vụ thẻ `/sessions`)."""
        clean_ids = [str(s).strip() for s in (session_ids or []) if str(s).strip()]
        if not clean_ids:
            return {}
        unique_ids = list(dict.fromkeys(clean_ids))
        counts: dict[str, int] = {sid: 0 for sid in unique_ids}
        for idx in range(0, len(unique_ids), 200):
            batch = unique_ids[idx : idx + 200]
            placeholders = ", ".join("?" for _ in batch)
            rows = self.db.fetchall(
                f"""
                SELECT session_id, COUNT(*)
                FROM conversation_messages
                WHERE session_id IN ({placeholders})
                GROUP BY session_id
                """,
                tuple(batch),
            )
            for sid, cnt in rows:
                counts[str(sid)] = int(cnt or 0)
        return counts

    def delete_session(self, session_id: str) -> None:
        if not self.db.is_postgres:
            try:
                self.db.execute("DELETE FROM conversation_messages_fts WHERE session_id = ?", (session_id,))
            except Exception as exc:
                logger.debug("Bỏ qua xóa FTS5 hội thoại phiên '%s': %s", session_id, exc)
        self.db.execute("DELETE FROM session_summaries WHERE session_id = ?", (session_id,))
        self.db.execute("DELETE FROM conversation_messages WHERE session_id = ?", (session_id,))
        self.db.execute("DELETE FROM generated_documents WHERE session_id = ?", (session_id,))
        self.db.execute("DELETE FROM chat_artifacts WHERE session_id = ?", (session_id,))
        self.db.execute("DELETE FROM client_long_term_memory WHERE tax_code = ?", (session_id,))
        self.db.execute("DELETE FROM conversations WHERE session_id = ?", (session_id,))

    # ==========================================================================
    # 2. TRÍ NHỚ HỘI THOẠI (PERSISTENT CHAT MESSAGES & COLD FTS5 ARCHIVE)
    # ==========================================================================

    def append_message(
        self,
        session_id: str,
        *,
        role: str,
        content: str,
        agent_name: str = "",
        metadata: dict[str, Any] | None = None,
        client_key: str = "",
    ) -> dict[str, Any]:
        ses = self.ensure_session(session_id)
        eff_client_key = (client_key or str(ses.get("tax_code") or "") or session_id).strip()
        mid = f"MSG-{uuid4().hex[:10]}"
        now = datetime.now().isoformat(timespec="microseconds")
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        with self.db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                self.db._adapt_sql(
                    """
                    INSERT INTO conversation_messages
                    (message_id, session_id, client_key, role, agent_name, content, metadata_json, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """
                ),
                (mid, session_id, eff_client_key, role, agent_name, content, meta_json, now),
            )
            if not self.db.is_postgres:
                try:
                    cur.execute(
                        """
                        INSERT INTO conversation_messages_fts (message_id, session_id, client_key, role, content)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (mid, session_id, eff_client_key, role, content),
                    )
                except Exception as exc:
                    logger.debug("Bỏ qua đồng bộ FTS5 cho tin nhắn '%s': %s", mid, exc)
            cur.execute(
                self.db._adapt_sql("UPDATE conversations SET updated_at = ? WHERE session_id = ?"),
                (datetime.now().isoformat(timespec="seconds"), session_id),
            )
            conn.commit()
        return {
            "message_id": mid,
            "session_id": session_id,
            "client_key": eff_client_key,
            "role": role,
            "agent_name": agent_name,
            "content": content,
            "metadata": metadata or {},
            "created_at": now,
        }

    def search_past_sessions(
        self,
        query: str,
        *,
        client_key: str,
        exclude_session_id: str = "",
        exclude_message_ids: set[str] | None = None,
        limit: int = 5,
    ) -> list[dict[str, Any]]:
        """Truy vấn Cold Session Archive (FTS5 / PostgreSQL tsvector) — BẮT BUỘC cô lập tuyệt đối theo `client_key`."""
        clean_client = (client_key or "").strip()
        clean_query = (query or "").strip()
        if not clean_client or not clean_query:
            return []
        excluded_ids = exclude_message_ids or set()
        fetch_limit = limit + len(excluded_ids) + 4 if excluded_ids else limit

        _vi_stopwords = {
            "can", "cần", "cho", "cua", "của", "tai", "tại", "cac", "các", "theo",
            "voi", "với", "trong", "duoc", "được", "mot", "một", "nay", "này", "khi",
            "nhu", "như", "cung", "cũng", "khong", "không", "de", "để", "va", "và",
            "la", "là", "co", "có", "ve", "về", "tu", "từ", "den", "đến", "hay",
        }
        raw_tokens = [t for t in re.findall(r"[0-9A-Za-zÀ-ỹ_]{2,}", clean_query) if len(t) >= 2]
        tokens = [t for t in raw_tokens if t.lower() not in _vi_stopwords] or raw_tokens
        if not tokens:
            return []

        if self.db.is_postgres:
            try:
                sql = """
                    SELECT m.message_id, m.session_id, m.role, m.content, m.created_at,
                           COALESCE(c.title, '')
                    FROM conversation_messages m
                    LEFT JOIN conversations c ON c.session_id = m.session_id
                    WHERE m.client_key = ?
                      AND m.content_tsv @@ plainto_tsquery('simple', ?)
                """
                params: list[Any] = [clean_client, " ".join(tokens[:8])]
                if exclude_session_id:
                    sql += " AND m.session_id <> ?"
                    params.append(exclude_session_id)
                sql += " ORDER BY m.created_at DESC LIMIT ?"
                params.append(fetch_limit)
                rows = self.db.fetchall(sql, tuple(params))
                return [
                    {
                        "message_id": r[0],
                        "session_id": r[1],
                        "role": r[2],
                        "content": r[3],
                        "created_at": r[4],
                        "session_title": r[5],
                    }
                    for r in rows
                    if str(r[0]) not in excluded_ids
                ][:limit]
            except Exception:
                return []

        # Local SQLite FTS5 (ưu tiên khớp AND, nếu rỗng nới sang OR giữa các từ khóa dài)
        rows: list[tuple[Any, ...]] = []
        for joiner in (" AND ", " OR "):
            fts_expr = joiner.join(f'"{t}"' for t in tokens[:8])
            sql = """
                SELECT f.message_id, f.session_id, f.role, f.content,
                       COALESCE(m.created_at, ''), COALESCE(c.title, '')
                FROM conversation_messages_fts f
                LEFT JOIN conversation_messages m ON m.message_id = f.message_id
                LEFT JOIN conversations c ON c.session_id = f.session_id
                WHERE f.client_key = ? AND conversation_messages_fts MATCH ?
            """
            params = [clean_client, fts_expr]
            if exclude_session_id:
                sql += " AND f.session_id <> ?"
                params.append(exclude_session_id)
            sql += " ORDER BY bm25(conversation_messages_fts) ASC LIMIT ?"
            params.append(fetch_limit)
            try:
                rows = self.db.fetchall(sql, tuple(params))
                filtered_rows = [r for r in rows if str(r[0]) not in excluded_ids]
                if filtered_rows:
                    rows = filtered_rows[:limit]
                    break
                rows = []
            except Exception:
                continue

        return [
            {
                "message_id": r[0],
                "session_id": r[1],
                "role": r[2],
                "content": r[3],
                "created_at": r[4],
                "session_title": r[5],
            }
            for r in rows[:limit]
        ]

    def save_session_summary(
        self,
        *,
        session_id: str,
        client_key: str,
        parent_summary_id: str,
        turn_start: int,
        turn_end: int,
        summary_text: str,
        token_count: int = 0,
    ) -> dict[str, Any]:
        sid_sum = f"SUM-{uuid4().hex[:10].upper()}"
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            """
            INSERT INTO session_summaries
            (summary_id, session_id, client_key, parent_summary_id, turn_start, turn_end, summary_text, token_count, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (sid_sum, session_id, client_key, parent_summary_id, turn_start, turn_end, summary_text, token_count, now),
        )
        return {
            "summary_id": sid_sum,
            "session_id": session_id,
            "client_key": client_key,
            "parent_summary_id": parent_summary_id,
            "turn_start": turn_start,
            "turn_end": turn_end,
            "summary_text": summary_text,
            "token_count": token_count,
            "created_at": now,
        }

    def list_session_summaries(self, session_id: str) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT summary_id, session_id, client_key, parent_summary_id, turn_start, turn_end, summary_text, token_count, created_at
            FROM session_summaries
            WHERE session_id = ?
            ORDER BY turn_end ASC, created_at ASC
            """,
            (session_id,),
        )
        return [
            {
                "summary_id": r[0],
                "session_id": r[1],
                "client_key": r[2],
                "parent_summary_id": r[3],
                "turn_start": int(r[4]),
                "turn_end": int(r[5]),
                "summary_text": r[6],
                "token_count": int(r[7]),
                "created_at": r[8],
            }
            for r in rows
        ]

    def get_messages(self, session_id: str, limit: int = 100) -> list[dict[str, Any]]:
        order_tiebreak = "message_id DESC" if self.db.is_postgres else "rowid DESC"
        rows = self.db.fetchall(
            f"""
            SELECT message_id, session_id, role, agent_name, content, metadata_json, created_at
            FROM conversation_messages
            WHERE session_id = ?
            ORDER BY created_at DESC, {order_tiebreak}
            LIMIT ?
            """,
            (session_id, limit),
        )
        rows = list(reversed(rows))
        return [
            {
                "message_id": r[0],
                "session_id": r[1],
                "role": r[2],
                "agent_name": r[3],
                "content": r[4],
                "metadata": json.loads(r[5] or "{}"),
                "created_at": r[6],
            }
            for r in rows
        ]

    # ==========================================================================
    # 3. LƯU & KHÔI PHỤC TRẠNG THÁI LANGGRAPH / HITL GIỮA CÁC SERVERLESS CALLS
    # ==========================================================================

    @staticmethod
    def serialize_workflow_state(state: dict[str, Any]) -> dict[str, Any]:
        """Tuần tự hóa sạch state (gồm Pydantic models) thành JSON chuẩn để lưu Postgres/SQLite."""
        serialized: dict[str, Any] = {}
        for k, v in state.items():
            if isinstance(v, (CompanyProfile, MasterDocumentPlan)):
                serialized[k] = v.model_dump(mode="json")
            elif k == "drafted_asts" and isinstance(v, dict):
                serialized[k] = {
                    dk: (dv.model_dump(mode="json") if isinstance(dv, DocumentAST) else dv)
                    for dk, dv in v.items()
                }
            elif k == "qa_reports" and isinstance(v, dict):
                serialized[k] = {
                    dk: (dv.model_dump(mode="json") if isinstance(dv, QAReport) else dv)
                    for dk, dv in v.items()
                }
            elif k == "handoff_log" and isinstance(v, list):
                serialized[k] = [
                    (m.model_dump(mode="json") if isinstance(m, HandoffMessage) else m) for m in v
                ]
            elif k == "sub_tasks" and isinstance(v, list):
                serialized[k] = [
                    (t.model_dump(mode="json") if isinstance(t, SubTaskSpec) else t) for t in v
                ]
            elif k == "sub_agent_findings" and isinstance(v, list):
                serialized[k] = [
                    (f.model_dump(mode="json") if isinstance(f, SubAgentFinding) else f) for f in v
                ]
            else:
                serialized[k] = v
        return serialized

    @staticmethod
    def deserialize_workflow_state(raw: dict[str, Any]) -> dict[str, Any]:
        """Khôi phục đầy đủ Pydantic objects từ JSON lưu trong DB."""
        if not raw:
            return {}
        restored = dict(raw)
        if isinstance(restored.get("company_profile"), dict):
            restored["company_profile"] = CompanyProfile.model_validate(restored["company_profile"])
        if isinstance(restored.get("master_plan"), dict):
            restored["master_plan"] = MasterDocumentPlan.model_validate(restored["master_plan"])
        if isinstance(restored.get("drafted_asts"), dict):
            restored["drafted_asts"] = {
                dk: (DocumentAST.model_validate(dv) if isinstance(dv, dict) else dv)
                for dk, dv in restored["drafted_asts"].items()
            }
        if isinstance(restored.get("qa_reports"), dict):
            restored["qa_reports"] = {
                dk: (QAReport.model_validate(dv) if isinstance(dv, dict) else dv)
                for dk, dv in restored["qa_reports"].items()
            }
        if isinstance(restored.get("handoff_log"), list):
            restored["handoff_log"] = [
                (HandoffMessage.model_validate(m) if isinstance(m, dict) else m)
                for m in restored["handoff_log"]
            ]
        if isinstance(restored.get("sub_tasks"), list):
            restored["sub_tasks"] = [
                (SubTaskSpec.model_validate(t) if isinstance(t, dict) else t)
                for t in restored["sub_tasks"]
            ]
        if isinstance(restored.get("sub_agent_findings"), list):
            restored["sub_agent_findings"] = [
                (SubAgentFinding.model_validate(f) if isinstance(f, dict) else f)
                for f in restored["sub_agent_findings"]
            ]
        return restored

    def save_workflow_state(self, session_id: str, state: dict[str, Any]) -> None:
        self.ensure_session(session_id)
        serialized = self.serialize_workflow_state(state)
        profile = state.get("company_profile")
        company_name = ""
        tax_code = ""
        if isinstance(profile, CompanyProfile):
            company_name = profile.company_full_name
            tax_code = profile.tax_code
        elif isinstance(profile, dict):
            company_name = str(profile.get("company_full_name", ""))
            tax_code = str(profile.get("tax_code", ""))

        task_id = str(state.get("task_id", ""))
        status = str(state.get("status", "active"))
        now = datetime.now().isoformat(timespec="seconds")

        # Tự đặt tiêu đề phiên dễ nhớ theo tên công ty nếu vẫn đang để tiêu đề mặc định
        cur_ses = self.get_session(session_id)
        title = cur_ses["title"] if cur_ses else "Phiên tư vấn ISO"
        if company_name and title.startswith("Phiên tư vấn ISO"):
            title = f"{company_name[:55]}"

        self.db.execute(
            """
            UPDATE conversations
            SET title = ?, company_name = ?, tax_code = ?, active_task_id = ?,
                status = ?, workflow_state_json = ?, updated_at = ?
            WHERE session_id = ?
            """,
            (
                title,
                company_name,
                tax_code,
                task_id,
                status,
                json.dumps(serialized, ensure_ascii=False),
                now,
                session_id,
            ),
        )

        # Đồng bộ luôn vào Trí nhớ khách hàng dài hạn (Long-term Memory)
        if company_name:
            self.upsert_client_memory(
                company_name=company_name,
                tax_code=tax_code,
                profile_dict=serialized.get("company_profile") if isinstance(serialized.get("company_profile"), dict) else {},
            )

    def load_workflow_state_by_task(self, task_id: str) -> tuple[str, dict[str, Any]] | None:
        row = self.db.fetchone(
            "SELECT session_id, workflow_state_json FROM conversations WHERE active_task_id = ? ORDER BY updated_at DESC LIMIT 1",
            (task_id,),
        )
        if row is None:
            return None
        return row[0], self.deserialize_workflow_state(json.loads(row[1] or "{}"))

    def load_workflow_state_by_session(self, session_id: str) -> dict[str, Any]:
        ses = self.get_session(session_id)
        if not ses:
            return {}
        return self.deserialize_workflow_state(ses.get("workflow_state", {}))

    def load_chat_workflow_context(self, session_id: str) -> dict[str, Any]:
        """Đọc nhẹ ngữ cảnh chat (`company_profile` dict + tóm tắt `master_plan`) mà không validate hàng chục `DocumentAST`."""
        row = self.db.fetchone(
            """
            SELECT company_name, tax_code, active_task_id, status, workflow_state_json
            FROM conversations WHERE session_id = ?
            """,
            (session_id,),
        )
        if row is None:
            return {}
        raw_json = str(row[4] or "").strip()
        raw_state: dict[str, Any] = {}
        if raw_json and raw_json != "{}":
            try:
                parsed = json.loads(raw_json)
                if isinstance(parsed, dict):
                    raw_state = parsed
            except json.JSONDecodeError as exc:
                logger.warning("Bỏ qua workflow_state_json lỗi cú pháp ở phiên '%s': %s", session_id, exc)

        raw_profile = raw_state.get("company_profile")
        profile_dict = raw_profile if isinstance(raw_profile, dict) else None

        raw_plan = raw_state.get("master_plan")
        plan_summary: dict[str, Any] | None = None
        if isinstance(raw_plan, dict):
            raw_docs = raw_plan.get("documents") if isinstance(raw_plan.get("documents"), list) else []
            plan_summary = {
                "summary_vi": str(raw_plan.get("summary_vi") or ""),
                "doc_count": len(raw_docs),
                "documents": [
                    {
                        "doc_code": str(d.get("doc_code") or ""),
                        "doc_title": str(d.get("doc_title") or ""),
                        "action": str(d.get("action") or ""),
                        "standard": str(d.get("standard") or ""),
                    }
                    for d in raw_docs
                    if isinstance(d, dict)
                ],
            }

        return {
            "session_id": session_id,
            "company_name": str(row[0] or ""),
            "tax_code": str(row[1] or ""),
            "active_task_id": str(row[2] or ""),
            "status": str(row[3] or "active"),
            "company_profile": profile_dict,
            "master_plan": plan_summary,
        }

    # ==========================================================================
    # 4. TRÍ NHỚ DÀI HẠN VỀ DOANH NGHIỆP & SỞ THÍCH NGƯỜI DÙNG
    # ==========================================================================

    def upsert_client_memory(
        self,
        *,
        company_name: str,
        tax_code: str = "",
        profile_dict: dict[str, Any] | None = None,
        new_facts: list[str] | None = None,
    ) -> None:
        key = tax_code.strip() or company_name.strip().upper()
        if not key:
            return
        existing = self.db.fetchone(
            "SELECT learned_facts_json, profile_json FROM client_long_term_memory WHERE memory_key = ?",
            (key,),
        )
        facts: list[str] = json.loads(existing[0]) if existing else []
        prev_profile: dict[str, Any] = json.loads(existing[1]) if existing else {}
        if new_facts:
            seen_norm = {re.sub(r"\s+", " ", item).strip().lower() for item in facts if item.strip()}
            for f in new_facts:
                cleaned = re.sub(r"\s+", " ", str(f or "")).strip()
                norm_key = cleaned.lower()
                if cleaned and norm_key not in seen_norm:
                    facts.append(cleaned)
                    seen_norm.add(norm_key)
        merged_profile = profile_dict if profile_dict else prev_profile
        now = datetime.now().isoformat(timespec="seconds")

        self.db.execute(
            """
            INSERT INTO client_long_term_memory
            (memory_key, company_name, tax_code, profile_json, learned_facts_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(memory_key) DO UPDATE SET
                company_name = excluded.company_name,
                tax_code = excluded.tax_code,
                profile_json = excluded.profile_json,
                learned_facts_json = excluded.learned_facts_json,
                updated_at = excluded.updated_at
            """,
            (
                key,
                company_name,
                tax_code,
                json.dumps(merged_profile, ensure_ascii=False),
                json.dumps(facts[-80:], ensure_ascii=False),
                now,
            ),
        )

    def get_client_memory(
        self,
        query_key: str = "",
        limit: int = 10,
        *,
        owner_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        fetch_lim = limit if owner_ids is None else max(limit * 4, 100)
        if query_key.strip():
            like_q = f"%{query_key.strip()}%"
            rows = self.db.fetchall(
                """
                SELECT memory_key, company_name, tax_code, profile_json, learned_facts_json, updated_at
                FROM client_long_term_memory
                WHERE company_name LIKE ? OR tax_code LIKE ?
                ORDER BY updated_at DESC LIMIT ?
                """,
                (like_q, like_q, fetch_lim),
            )
        else:
            rows = self.db.fetchall(
                """
                SELECT memory_key, company_name, tax_code, profile_json, learned_facts_json, updated_at
                FROM client_long_term_memory
                ORDER BY updated_at DESC LIMIT ?
                """,
                (fetch_lim,),
            )
        items = [
            {
                "memory_key": r[0],
                "company_name": r[1],
                "tax_code": r[2],
                "profile": json.loads(r[3] or "{}"),
                "learned_facts": json.loads(r[4] or "[]"),
                "updated_at": r[5],
            }
            for r in rows
        ]
        if owner_ids is None:
            return items[:limit]
        allowed = {str(x).strip() for x in owner_ids if str(x).strip()}
        if not allowed:
            return []
        owned_sessions = self.list_sessions(limit=200, owner_ids=allowed)
        owned_keys = set(allowed)
        for s in owned_sessions:
            owned_keys.add(str(s.get("session_id") or ""))
            if str(s.get("tax_code") or "").strip():
                owned_keys.add(str(s["tax_code"]).strip())
        for b in self.list_document_bundles(limit=200, owner_ids=allowed):
            if str(b.get("tax_code") or "").strip():
                owned_keys.add(str(b["tax_code"]).strip())
        return [it for it in items if it["memory_key"] in owned_keys or it["tax_code"] in owned_keys][:limit]

    def replace_client_memory_facts(
        self,
        memory_key: str,
        new_facts: list[str],
        *,
        company_name: str = "",
        tax_code: str = "",
    ) -> None:
        """Ghi đè danh sách `learned_facts` đã được hợp nhất/khử mâu thuẫn cho đúng 1 `memory_key`."""
        key = (memory_key or "").strip()
        if not key:
            return
        deduped: list[str] = []
        seen: set[str] = set()
        for raw in new_facts:
            cleaned = re.sub(r"\s+", " ", str(raw or "")).strip()
            nk = cleaned.lower()
            if cleaned and nk not in seen:
                deduped.append(cleaned)
                seen.add(nk)
        existing = self.db.fetchone(
            "SELECT company_name, tax_code, profile_json FROM client_long_term_memory WHERE memory_key = ?",
            (key,),
        )
        now = datetime.now().isoformat(timespec="seconds")
        c_name = company_name or (str(existing[0]) if existing else f"Phiên {key}")
        c_tax = tax_code or (str(existing[1]) if existing else key)
        prof_j = str(existing[2]) if existing else "{}"
        self.db.execute(
            """
            INSERT INTO client_long_term_memory
            (memory_key, company_name, tax_code, profile_json, learned_facts_json, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(memory_key) DO UPDATE SET
                learned_facts_json = excluded.learned_facts_json,
                updated_at = excluded.updated_at
            """,
            (key, c_name, c_tax, prof_j, json.dumps(deduped[-80:], ensure_ascii=False), now),
        )

    def delete_client_memory_fact(
        self,
        memory_key: str,
        *,
        index_1based: int | None = None,
        clear_all: bool = False,
    ) -> tuple[bool, str]:
        """Xóa 1 mục ghi nhớ theo số thứ tự (1-based) hoặc xóa sạch toàn bộ ghi nhớ của 1 phiên/khách hàng."""
        key = (memory_key or "").strip()
        row = self.db.fetchone(
            "SELECT learned_facts_json FROM client_long_term_memory WHERE memory_key = ?",
            (key,),
        )
        if row is None:
            return False, "Chưa có mục trí nhớ dài hạn nào được lưu cho phiên này."
        facts: list[str] = json.loads(row[0] or "[]")
        if clear_all:
            self.replace_client_memory_facts(key, [])
            return True, f"Đã xóa toàn bộ {len(facts)} mục trí nhớ dài hạn của bạn."
        if index_1based is None or index_1based < 1 or index_1based > len(facts):
            return False, f"Số thứ tự không hợp lệ (hiện có {len(facts)} mục, chọn từ 1 đến {len(facts)})."
        removed = facts.pop(index_1based - 1)
        self.replace_client_memory_facts(key, facts)
        return True, f"Đã xóa mục #{index_1based}: \"{removed[:140]}\""

    # ==========================================================================
    # 4B. BẢNG KV BỀN VỮNG CHO GATEWAY (LƯU TELEGRAM POLLING OFFSET QUA RESTART)
    # ==========================================================================

    def _ensure_kv_table(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS gateway_kv_state (
                kv_key TEXT PRIMARY KEY,
                kv_value TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )

    def get_kv(self, key: str, default: str = "") -> str:
        self._ensure_kv_table()
        row = self.db.fetchone("SELECT kv_value FROM gateway_kv_state WHERE kv_key = ?", (key,))
        return str(row[0]) if row is not None else default

    def set_kv(self, key: str, value: str) -> None:
        self._ensure_kv_table()
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            """
            INSERT INTO gateway_kv_state (kv_key, kv_value, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(kv_key) DO UPDATE SET
                kv_value = excluded.kv_value,
                updated_at = excluded.updated_at
            """,
            (key, str(value), now),
        )

    # ==========================================================================
    # 5. LƯU BỀN VỮNG FILE WORD (.DOCX) TRONG DB (KHÔNG MẤT KHI VERCEL /TMP XÓA)
    # ==========================================================================

    def save_generated_docx(
        self,
        *,
        session_id: str,
        task_id: str,
        doc_code: str,
        file_path: str | Path,
        subfolder: str = "",
        qa_passed: bool = True,
        owner_id: str | None = None,
    ) -> str:
        p = Path(file_path)
        raw_bytes = p.read_bytes()
        artifact_id = f"{task_id}__{doc_code}"
        now = datetime.now().isoformat(timespec="seconds")
        eff_owner = self._infer_owner_id(session_id, owner_id)
        self.db.execute(
            """
            INSERT INTO generated_documents
            (artifact_id, session_id, task_id, doc_code, file_name, subfolder, qa_passed, docx_bytes, owner_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(artifact_id) DO UPDATE SET
                file_name = excluded.file_name,
                subfolder = excluded.subfolder,
                qa_passed = excluded.qa_passed,
                docx_bytes = excluded.docx_bytes,
                owner_id = CASE WHEN excluded.owner_id != 'admin' THEN excluded.owner_id ELSE generated_documents.owner_id END,
                created_at = excluded.created_at
            """,
            (
                artifact_id,
                session_id,
                task_id,
                doc_code,
                p.name,
                subfolder,
                1 if qa_passed else 0,
                self.db.wrap_bytes(raw_bytes),
                eff_owner,
                now,
            ),
        )
        return artifact_id

    def list_generated_docs(self, task_id: str) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT artifact_id, doc_code, file_name, subfolder, qa_passed, created_at
            FROM generated_documents
            WHERE task_id = ?
            ORDER BY subfolder ASC, doc_code ASC
            """,
            (task_id,),
        )
        return [
            {
                "artifact_id": r[0],
                "doc_code": r[1],
                "file_name": r[2],
                "subfolder": r[3],
                "qa_passed": bool(r[4]),
                "created_at": r[5],
            }
            for r in rows
        ]

    def get_generated_docx_bytes(self, task_id: str, doc_code: str) -> tuple[str, str, bytes] | None:
        row = self.db.fetchone(
            """
            SELECT file_name, subfolder, docx_bytes
            FROM generated_documents
            WHERE task_id = ? AND doc_code = ?
            """,
            (task_id, doc_code),
        )
        if row is None:
            return None
        return str(row[0]), str(row[1]), bytes(row[2])

    def get_all_generated_docx_for_task(self, task_id: str) -> list[tuple[str, str, bytes]]:
        rows = self.db.fetchall(
            """
            SELECT file_name, subfolder, docx_bytes
            FROM generated_documents
            WHERE task_id = ?
            ORDER BY subfolder ASC, doc_code ASC
            """,
            (task_id,),
        )
        return [(str(r[0]), str(r[1]), bytes(r[2])) for r in rows]

    def create_operational_form_draft(
        self,
        form: OperationalFormDraft,
        *,
        owner_id: str | None = None,
    ) -> OperationalFormDraft:
        payload = json.dumps(form.model_dump(mode="json"), ensure_ascii=False)
        eff_owner = self._infer_owner_id(form.session_id, owner_id)
        if eff_owner == "admin" and not (owner_id or "").strip():
            ses = self.get_session(form.session_id)
            if ses and str(ses.get("owner_id") or "").strip():
                eff_owner = str(ses["owner_id"]).strip()
        self.db.execute(
            """
            INSERT INTO operational_forms
            (form_id, session_id, task_id, status, form_json, owner_id, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(form_id) DO NOTHING
            """,
            (
                form.form_id,
                form.session_id,
                form.task_id,
                form.status,
                payload,
                eff_owner,
                form.created_at,
                form.updated_at,
            ),
        )
        stored = self.get_operational_form(form.task_id, form.form_id)
        if stored is None:
            raise RuntimeError(f"Không thể lưu bản nháp biểu mẫu '{form.form_id}'.")
        return stored

    def list_operational_forms(self, task_id: str) -> list[OperationalFormDraft]:
        rows = self.db.fetchall(
            """
            SELECT form_json FROM operational_forms
            WHERE task_id = ?
            ORDER BY created_at ASC, form_id ASC
            """,
            (task_id,),
        )
        return [OperationalFormDraft.model_validate(json.loads(row[0])) for row in rows]

    def get_operational_form(self, task_id: str, form_id: str) -> OperationalFormDraft | None:
        row = self.db.fetchone(
            """
            SELECT form_json FROM operational_forms
            WHERE task_id = ? AND form_id = ?
            """,
            (task_id, form_id),
        )
        return OperationalFormDraft.model_validate(json.loads(row[0])) if row else None

    def save_operational_form_review(
        self,
        form: OperationalFormDraft,
        *,
        docx_bytes: bytes | None = None,
        xlsx_bytes: bytes | None = None,
    ) -> bool:
        now = form.updated_at
        reviewed_at = now if form.status in {"approved", "rejected"} else ""
        self.db.execute(
            """
            UPDATE operational_forms
            SET status = ?, form_json = ?, docx_bytes = ?, xlsx_bytes = ?,
                updated_at = ?, reviewed_at = ?
            WHERE task_id = ? AND form_id = ? AND status = 'pending_review'
            """,
            (
                form.status,
                json.dumps(form.model_dump(mode="json"), ensure_ascii=False),
                self.db.wrap_bytes(docx_bytes) if docx_bytes is not None else None,
                self.db.wrap_bytes(xlsx_bytes) if xlsx_bytes is not None else None,
                now,
                reviewed_at,
                form.task_id,
                form.form_id,
            ),
        )
        stored = self.get_operational_form(form.task_id, form.form_id)
        return (
            stored is not None
            and stored.model_dump(mode="json") == form.model_dump(mode="json")
        )

    def get_approved_operational_form_file(
        self,
        task_id: str,
        form_id: str,
        file_format: str,
    ) -> tuple[OperationalFormDraft, bytes] | None:
        if file_format not in {"docx", "xlsx"}:
            raise ValueError(f"Định dạng biểu mẫu không được hỗ trợ: {file_format}")
        column = "docx_bytes" if file_format == "docx" else "xlsx_bytes"
        row = self.db.fetchone(
            f"""
            SELECT form_json, {column} FROM operational_forms
            WHERE task_id = ? AND form_id = ? AND status = 'approved'
            """,
            (task_id, form_id),
        )
        if row is None or row[1] is None:
            return None
        return OperationalFormDraft.model_validate(json.loads(row[0])), bytes(row[1])

    def get_operational_form_by_id(self, form_id: str) -> OperationalFormDraft | None:
        row = self.db.fetchone(
            """
            SELECT form_json FROM operational_forms
            WHERE form_id = ?
            LIMIT 1
            """,
            (form_id,),
        )
        return OperationalFormDraft.model_validate(json.loads(row[0])) if row else None

    @staticmethod
    def _extract_systems_from_profile(profile_raw: Any) -> list[str]:
        if not isinstance(profile_raw, dict):
            return []
        scopes = profile_raw.get("scopes") if isinstance(profile_raw.get("scopes"), dict) else {}
        found: list[str] = []
        for container in (profile_raw, scopes):
            for key in ("management_systems", "productivity_tools"):
                for item in container.get(key) or []:
                    val = str(item or "").strip()
                    if val and val not in found:
                        found.append(val)
            for c_item in container.get("conformity_standards") or []:
                if isinstance(c_item, dict):
                    code = str(c_item.get("standard_code") or "").strip()
                    if code and code not in found:
                        found.append(code)
        return found

    @staticmethod
    def _infer_system_from_subfolder(subfolder: str) -> str:
        root = str(subfolder or "").split("/", 1)[0].strip()
        m = re.match(r"^(ISO|TCVN|QCVN|HACCP|SA)_?(\d+)(?:_(\d{4}))?$", root, re.IGNORECASE)
        if m:
            prefix = m.group(1).upper()
            num = m.group(2)
            yr = m.group(3)
            return f"{prefix} {num}:{yr}" if yr else f"{prefix} {num}"
        return root

    def _bundle_entry(self, bundles: dict[str, dict[str, Any]], tid: str) -> dict[str, Any]:
        if tid not in bundles:
            bundles[tid] = {
                "task_id": tid,
                "session_id": "",
                "owner_id": "admin",
                "company_name": "",
                "tax_code": "",
                "systems": [],
                "built_at": "",
                "doc_count": 0,
                "qa_passed_count": 0,
                "form_count": 0,
                "form_approved_count": 0,
                "form_pending_count": 0,
                "status": "unknown",
            }
        return bundles[tid]

    def _merge_bundle_owner(self, entry: dict[str, Any], raw_owner: Any, sid: str = "") -> None:
        cand = self._effective_owner_id(raw_owner, sid or str(entry.get("session_id") or ""))
        if cand != "admin" or not entry.get("owner_id"):
            entry["owner_id"] = cand

    def _collect_bundle_docs(self, bundles: dict[str, dict[str, Any]], scan_lim: int) -> None:
        doc_rows = self.db.fetchall(
            """
            SELECT task_id, MAX(session_id), COUNT(*), COALESCE(SUM(qa_passed), 0), MAX(created_at), MAX(owner_id)
            FROM generated_documents
            GROUP BY task_id
            ORDER BY MAX(created_at) DESC
            LIMIT ?
            """,
            (scan_lim,),
        )
        for tid, sid, cnt, qa_cnt, max_ts, row_owner in doc_rows:
            entry = self._bundle_entry(bundles, str(tid))
            entry["session_id"] = str(sid or entry["session_id"])
            self._merge_bundle_owner(entry, row_owner, entry["session_id"])
            entry["doc_count"] = int(cnt or 0)
            entry["qa_passed_count"] = int(qa_cnt or 0)
            entry["built_at"] = max(entry["built_at"], str(max_ts or ""))
            entry["status"] = "completed"
            for (sf,) in self.db.fetchall("SELECT DISTINCT subfolder FROM generated_documents WHERE task_id = ?", (str(tid),)):
                inferred = self._infer_system_from_subfolder(str(sf or ""))
                if inferred and inferred not in entry["systems"]:
                    entry["systems"].append(inferred)

    def _collect_bundle_projects(self, bundles: dict[str, dict[str, Any]], scan_lim: int) -> None:
        try:
            proj_rows = self.db.fetchall(
                """
                SELECT task_id, company_name, tax_code, profile_json, status, created_at, updated_at, owner_id
                FROM client_projects
                ORDER BY updated_at DESC
                LIMIT ?
                """,
                (scan_lim,),
            )
        except Exception as exc:
            logger.debug("Bỏ qua client_projects khi gom danh mục đợt hồ sơ: %s", exc)
            return
        for tid, cname, tax, pjson, st, cts, uts, p_owner in proj_rows:
            entry = self._bundle_entry(bundles, str(tid))
            self._merge_bundle_owner(entry, p_owner, entry["session_id"])
            entry["company_name"] = str(cname or entry["company_name"])
            entry["tax_code"] = str(tax or entry["tax_code"])
            entry["status"] = str(st or entry["status"])
            entry["built_at"] = max(entry["built_at"], str(uts or cts or ""))
            try:
                prof = json.loads(pjson or "{}")
            except Exception as exc:
                logger.debug("Bỏ qua profile_json lỗi của project '%s': %s", tid, exc)
                prof = {}
            parsed_sys = self._extract_systems_from_profile(prof)
            if parsed_sys:
                entry["systems"] = parsed_sys

    def _collect_bundle_forms_and_convs(self, bundles: dict[str, dict[str, Any]]) -> None:
        form_rows = self.db.fetchall(
            """
            SELECT task_id, MAX(session_id), COUNT(*),
                   SUM(CASE WHEN status = 'approved' THEN 1 ELSE 0 END),
                   SUM(CASE WHEN status = 'pending_review' THEN 1 ELSE 0 END),
                   MAX(updated_at), MAX(owner_id)
            FROM operational_forms
            GROUP BY task_id
            """
        )
        for tid, sid, fcnt, fapp, fpend, fts, f_owner in form_rows:
            entry = self._bundle_entry(bundles, str(tid))
            entry["session_id"] = entry["session_id"] or str(sid or "")
            self._merge_bundle_owner(entry, f_owner, entry["session_id"])
            entry["form_count"] = int(fcnt or 0)
            entry["form_approved_count"] = int(fapp or 0)
            entry["form_pending_count"] = int(fpend or 0)
            entry["built_at"] = entry["built_at"] or str(fts or "")

        conv_rows = self.db.fetchall(
            """
            SELECT active_task_id, session_id, company_name, tax_code, title, updated_at, workflow_state_json, owner_id
            FROM conversations WHERE COALESCE(active_task_id, '') != ''
            """
        )
        for tid, sid, cname, tax, title, uts, ws_raw, c_owner in conv_rows:
            entry = self._bundle_entry(bundles, str(tid))
            entry["session_id"] = entry["session_id"] or str(sid or "")
            self._merge_bundle_owner(entry, c_owner, str(sid or entry["session_id"]))
            entry["company_name"] = entry["company_name"] or str(cname or title or "")
            entry["tax_code"] = entry["tax_code"] or str(tax or "")
            entry["built_at"] = entry["built_at"] or str(uts or "")
            if not entry["systems"] and ws_raw:
                try:
                    ws_obj = json.loads(ws_raw)
                    parsed_sys = self._extract_systems_from_profile(ws_obj.get("company_profile") if isinstance(ws_obj, dict) else {})
                    if parsed_sys:
                        entry["systems"] = parsed_sys
                except Exception as exc:
                    logger.debug("Bỏ qua workflow_state_json lỗi cho task '%s': %s", tid, exc)

        for entry in bundles.values():
            if not entry["company_name"] and entry["session_id"]:
                row = self.db.fetchone(
                    "SELECT company_name, tax_code, title FROM conversations WHERE session_id = ?",
                    (entry["session_id"],),
                )
                if row:
                    entry["company_name"] = str(row[0] or row[2] or "")
                    entry["tax_code"] = entry["tax_code"] or str(row[1] or "")

    def list_document_bundles(
        self,
        *,
        limit: int = 30,
        owner_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        """Liệt kê riêng từng đợt xây dựng hồ sơ (Công ty + Thời điểm + Hệ thống tiêu chuẩn + Số tài liệu/biểu mẫu)."""
        bundles: dict[str, dict[str, Any]] = {}
        scan_lim = max(1, int(limit) * (6 if owner_ids is not None else 2))
        self._collect_bundle_docs(bundles, scan_lim)
        self._collect_bundle_projects(bundles, scan_lim)
        self._collect_bundle_forms_and_convs(bundles)

        items = list(bundles.values())
        if owner_ids is not None:
            allowed = {str(x).strip() for x in owner_ids if str(x).strip()}
            items = [it for it in items if it.get("owner_id") in allowed or it.get("session_id") in allowed]

        ordered = sorted(
            items,
            key=lambda x: (x.get("built_at") or "", x.get("task_id") or ""),
            reverse=True,
        )
        return ordered[: max(1, int(limit))]

    def can_access_session(self, session_id: str, owner_ids: set[str] | None) -> bool:
        if owner_ids is None:
            return True
        allowed = {str(x).strip() for x in owner_ids if str(x).strip()}
        if not allowed:
            return False
        if session_id in allowed:
            return True
        ses = self.get_session(session_id)
        if ses is None:
            return False
        return ses.get("owner_id") in allowed or ses.get("session_id") in allowed

    def can_access_task(self, task_id: str, owner_ids: set[str] | None) -> bool:
        if owner_ids is None:
            return True
        allowed = {str(x).strip() for x in owner_ids if str(x).strip()}
        if not allowed:
            return False
        tid = str(task_id or "").strip()
        if not tid:
            return False
        for b in self.list_document_bundles(limit=200):
            if b["task_id"] == tid:
                return b.get("owner_id") in allowed or b.get("session_id") in allowed
        return False

    def can_access_artifact(self, artifact_id: str, owner_ids: set[str] | None) -> bool:
        if owner_ids is None:
            return True
        art = self.get_chat_artifact(artifact_id)
        if art is None:
            return False
        return self.can_access_session(art["session_id"], owner_ids)

    def build_task_bundle_zip_bytes(
        self,
        task_id: str,
        *,
        include_approved_forms: bool = True,
    ) -> tuple[str, bytes, dict[str, int]]:
        """Đóng gói trọn bộ .docx và biểu mẫu HITL #3 đã duyệt thành 1 tệp ZIP duy nhất."""
        docs = self.get_all_generated_docx_for_task(task_id)
        form_rows: list[tuple[str, Any, Any]] = []
        if include_approved_forms:
            form_rows = self.db.fetchall(
                """
                SELECT form_json, docx_bytes, xlsx_bytes
                FROM operational_forms
                WHERE task_id = ? AND status = 'approved'
                ORDER BY created_at ASC, form_id ASC
                """,
                (task_id,),
            )

        buf = BytesIO()
        used_names: set[str] = set()
        form_files_count = 0

        def _unique_arc(raw_path: str) -> str:
            cand = raw_path.replace("\\", "/").lstrip("/") or "document.docx"
            if cand not in used_names:
                used_names.add(cand)
                return cand
            stem = Path(cand).stem
            ext = Path(cand).suffix
            parent = str(Path(cand).parent).replace("\\", "/")
            idx = 2
            while True:
                alt = f"{stem}_{idx}{ext}"
                full = alt if parent in ("", ".") else f"{parent}/{alt}"
                if full not in used_names:
                    used_names.add(full)
                    return full
                idx += 1

        with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            for fname, sub, raw in docs:
                arc = f"{sub.strip('/')}/{fname}" if sub and sub.strip("/") else fname
                zf.writestr(_unique_arc(arc), raw)
            for fjson, dbytes, xbytes in form_rows:
                try:
                    meta = json.loads(fjson or "{}")
                except Exception as exc:
                    logger.debug("Bỏ qua form_json lỗi khi đóng gói ZIP: %s", exc)
                    meta = {}
                safe_code = re.sub(r"[^0-9A-Za-z._-]+", "_", str(meta.get("form_code") or "FORM")).strip("_") or "FORM"
                if dbytes:
                    zf.writestr(_unique_arc(f"Bieu_Mau_HITL3/{safe_code}.docx"), bytes(dbytes))
                    form_files_count += 1
                if xbytes:
                    zf.writestr(_unique_arc(f"Bieu_Mau_HITL3/{safe_code}.xlsx"), bytes(xbytes))
                    form_files_count += 1

        return f"{task_id}_Bo_Ho_So_ISO.zip", buf.getvalue(), {"docs": len(docs), "form_files": form_files_count}

    # ==========================================================================
    # 7. CHAT ARTIFACTS (BIỂU ĐỒ PNG & FILE WORD .DOCX TẠO TRỰC TIẾP TRONG CHAT)
    # ==========================================================================

    def save_chat_artifact(
        self,
        *,
        session_id: str,
        kind: str,
        title: str,
        filename: str,
        mime_type: str,
        artifact_bytes: bytes,
        client_key: str = "",
        message_id: str = "",
        file_path: str = "",
        qa_passed: bool = True,
        metadata: dict[str, Any] | None = None,
        artifact_id: str = "",
    ) -> dict[str, Any]:
        """Lưu bền vững artifact sinh từ Chat (file Word .docx hoặc biểu đồ PNG) kèm metadata."""
        self.ensure_session(session_id)
        aid = (artifact_id or f"ART-{uuid4().hex[:10].upper()}").strip()
        now = datetime.now().isoformat(timespec="seconds")
        raw = bytes(artifact_bytes or b"")
        meta_dict = dict(metadata or {})
        meta_json = json.dumps(meta_dict, ensure_ascii=False)
        self.db.execute(
            """
            INSERT INTO chat_artifacts
            (artifact_id, session_id, message_id, client_key, kind, title, filename,
             mime_type, file_path, artifact_bytes, size_bytes, qa_passed, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                aid,
                session_id,
                message_id,
                client_key or session_id,
                kind,
                title,
                filename,
                mime_type,
                file_path,
                raw,
                len(raw),
                1 if qa_passed else 0,
                meta_json,
                now,
            ),
        )
        return {
            "artifact_id": aid,
            "session_id": session_id,
            "message_id": message_id,
            "kind": kind,
            "title": title,
            "filename": filename,
            "mime_type": mime_type,
            "size_bytes": len(raw),
            "qa_passed": bool(qa_passed),
            "download_path": f"/api/v1/chat-artifacts/{aid}/download",
            "metadata": meta_dict,
            "created_at": now,
        }

    def get_chat_artifact(self, artifact_id: str) -> dict[str, Any] | None:
        """Lấy đầy đủ thông tin + bytes của một Chat Artifact theo `artifact_id`."""
        row = self.db.fetchone(
            """
            SELECT artifact_id, session_id, message_id, client_key, kind, title, filename,
                   mime_type, file_path, artifact_bytes, size_bytes, qa_passed, metadata_json, created_at
            FROM chat_artifacts
            WHERE artifact_id = ?
            """,
            (artifact_id,),
        )
        if row is None:
            return None
        try:
            meta = json.loads(row[12]) if row[12] else {}
        except json.JSONDecodeError:
            meta = {}
        return {
            "artifact_id": str(row[0]),
            "session_id": str(row[1]),
            "message_id": str(row[2] or ""),
            "client_key": str(row[3] or ""),
            "kind": str(row[4]),
            "title": str(row[5]),
            "filename": str(row[6]),
            "mime_type": str(row[7]),
            "file_path": str(row[8] or ""),
            "artifact_bytes": bytes(row[9] or b""),
            "size_bytes": int(row[10] or 0),
            "qa_passed": bool(row[11]),
            "download_path": f"/api/v1/chat-artifacts/{row[0]}/download",
            "metadata": meta,
            "created_at": str(row[13]),
        }

    def list_chat_artifacts(self, session_id: str, *, limit: int = 30) -> list[dict[str, Any]]:
        """Liệt kê danh sách artifact của phiên (không nạp BLOB bytes để tối ưu RAM)."""
        rows = self.db.fetchall(
            """
            SELECT artifact_id, session_id, message_id, kind, title, filename,
                   mime_type, size_bytes, qa_passed, metadata_json, created_at
            FROM chat_artifacts
            WHERE session_id = ?
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (session_id, max(1, min(100, int(limit)))),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                meta = json.loads(r[9]) if r[9] else {}
            except json.JSONDecodeError:
                meta = {}
            out.append(
                {
                    "artifact_id": str(r[0]),
                    "session_id": str(r[1]),
                    "message_id": str(r[2] or ""),
                    "kind": str(r[3]),
                    "title": str(r[4]),
                    "filename": str(r[5]),
                    "mime_type": str(r[6]),
                    "size_bytes": int(r[7] or 0),
                    "qa_passed": bool(r[8]),
                    "download_path": f"/api/v1/chat-artifacts/{r[0]}/download",
                    "metadata": meta,
                    "created_at": str(r[10]),
                }
            )
        return out

    def link_chat_artifacts_to_message(self, artifact_ids: list[str], message_id: str) -> int:
        """Gắn `message_id` cho các artifact vừa sinh trong một lượt trả lời."""
        clean_ids = [str(aid).strip() for aid in artifact_ids if str(aid).strip()]
        if not clean_ids or not message_id:
            return 0
        updated = 0
        for aid in clean_ids:
            self.db.execute(
                "UPDATE chat_artifacts SET message_id = ? WHERE artifact_id = ?",
                (message_id, aid),
            )
            updated += 1
        return updated


_DEFAULT_WEB_MEMORY: PersistentWebMemoryStore | None = None


def get_web_memory_store() -> PersistentWebMemoryStore:
    global _DEFAULT_WEB_MEMORY
    if _DEFAULT_WEB_MEMORY is None:
        _DEFAULT_WEB_MEMORY = PersistentWebMemoryStore()
    return _DEFAULT_WEB_MEMORY
