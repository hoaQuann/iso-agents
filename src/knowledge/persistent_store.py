"""Kho Trí Nhớ Bền Vững trên Web (Persistent Web Memory): Hội thoại, Trí nhớ Khách hàng dài hạn, Trạng thái HITL & File Word."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from src.core.state import (
    CompanyProfile,
    DocumentAST,
    HandoffMessage,
    MasterDocumentPlan,
    QAReport,
)
from src.knowledge.db_adapter import DualDatabaseAdapter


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

    # ==========================================================================
    # 1. QUẢN LÝ PHIÊN TRÒ CHUYỆN (CONVERSATION SESSIONS)
    # ==========================================================================

    def create_session(
        self,
        *,
        session_id: str | None = None,
        title: str = "Phiên tư vấn ISO mới",
        company_name: str = "",
        tax_code: str = "",
    ) -> dict[str, Any]:
        sid = session_id or f"SES-{uuid4().hex[:10].upper()}"
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            """
            INSERT INTO conversations
            (session_id, title, company_name, tax_code, active_task_id, status, workflow_state_json, created_at, updated_at)
            VALUES (?, ?, ?, ?, '', 'active', '{}', ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                title = excluded.title,
                company_name = CASE WHEN excluded.company_name <> '' THEN excluded.company_name ELSE conversations.company_name END,
                tax_code = CASE WHEN excluded.tax_code <> '' THEN excluded.tax_code ELSE conversations.tax_code END,
                updated_at = excluded.updated_at
            """,
            (sid, title, company_name, tax_code, now, now),
        )
        return self.get_session(sid) or {"session_id": sid, "title": title}

    def ensure_session(self, session_id: str, title: str = "Phiên tư vấn ISO") -> dict[str, Any]:
        existing = self.get_session(session_id)
        if existing is not None:
            return existing
        return self.create_session(session_id=session_id, title=title)

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT session_id, title, company_name, tax_code, active_task_id, status, workflow_state_json, created_at, updated_at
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
        }

    def list_sessions(self, limit: int = 30) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT session_id, title, company_name, tax_code, active_task_id, status, created_at, updated_at
            FROM conversations ORDER BY updated_at DESC LIMIT ?
            """,
            (limit,),
        )
        return [
            {
                "session_id": r[0],
                "title": r[1],
                "company_name": r[2],
                "tax_code": r[3],
                "active_task_id": r[4],
                "status": r[5],
                "created_at": r[6],
                "updated_at": r[7],
            }
            for r in rows
        ]

    def rename_session(self, session_id: str, new_title: str) -> None:
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            "UPDATE conversations SET title = ?, updated_at = ? WHERE session_id = ?",
            (new_title.strip() or "Phiên tư vấn ISO", now, session_id),
        )

    def delete_session(self, session_id: str) -> None:
        self.db.execute("DELETE FROM conversation_messages WHERE session_id = ?", (session_id,))
        self.db.execute("DELETE FROM generated_documents WHERE session_id = ?", (session_id,))
        self.db.execute("DELETE FROM conversations WHERE session_id = ?", (session_id,))

    # ==========================================================================
    # 2. TRÍ NHỚ HỘI THOẠI (PERSISTENT CHAT MESSAGES)
    # ==========================================================================

    def append_message(
        self,
        session_id: str,
        *,
        role: str,
        content: str,
        agent_name: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.ensure_session(session_id)
        mid = f"MSG-{uuid4().hex[:10]}"
        now = datetime.now().isoformat(timespec="microseconds")
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)
        self.db.execute(
            """
            INSERT INTO conversation_messages
            (message_id, session_id, role, agent_name, content, metadata_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (mid, session_id, role, agent_name, content, meta_json, now),
        )
        self.db.execute(
            "UPDATE conversations SET updated_at = ? WHERE session_id = ?",
            (datetime.now().isoformat(timespec="seconds"), session_id),
        )
        return {
            "message_id": mid,
            "session_id": session_id,
            "role": role,
            "agent_name": agent_name,
            "content": content,
            "metadata": metadata or {},
            "created_at": now,
        }

    def get_messages(self, session_id: str, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT message_id, session_id, role, agent_name, content, metadata_json, created_at
            FROM conversation_messages
            WHERE session_id = ?
            ORDER BY created_at ASC
            LIMIT ?
            """,
            (session_id, limit),
        )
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
            for f in new_facts:
                if f.strip() and f.strip() not in facts:
                    facts.append(f.strip())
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
                json.dumps(facts[-40:], ensure_ascii=False),
                now,
            ),
        )

    def get_client_memory(self, query_key: str = "", limit: int = 10) -> list[dict[str, Any]]:
        if query_key.strip():
            like_q = f"%{query_key.strip()}%"
            rows = self.db.fetchall(
                """
                SELECT memory_key, company_name, tax_code, profile_json, learned_facts_json, updated_at
                FROM client_long_term_memory
                WHERE company_name LIKE ? OR tax_code LIKE ?
                ORDER BY updated_at DESC LIMIT ?
                """,
                (like_q, like_q, limit),
            )
        else:
            rows = self.db.fetchall(
                """
                SELECT memory_key, company_name, tax_code, profile_json, learned_facts_json, updated_at
                FROM client_long_term_memory
                ORDER BY updated_at DESC LIMIT ?
                """,
                (limit,),
            )
        return [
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
    ) -> str:
        p = Path(file_path)
        raw_bytes = p.read_bytes()
        artifact_id = f"{task_id}__{doc_code}"
        now = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            """
            INSERT INTO generated_documents
            (artifact_id, session_id, task_id, doc_code, file_name, subfolder, qa_passed, docx_bytes, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(artifact_id) DO UPDATE SET
                file_name = excluded.file_name,
                subfolder = excluded.subfolder,
                qa_passed = excluded.qa_passed,
                docx_bytes = excluded.docx_bytes,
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


_DEFAULT_WEB_MEMORY: PersistentWebMemoryStore | None = None


def get_web_memory_store() -> PersistentWebMemoryStore:
    global _DEFAULT_WEB_MEMORY
    if _DEFAULT_WEB_MEMORY is None:
        _DEFAULT_WEB_MEMORY = PersistentWebMemoryStore()
    return _DEFAULT_WEB_MEMORY
