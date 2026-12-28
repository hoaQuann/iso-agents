"""RBAC-enforced repository for all sales_* tables (DualDatabaseAdapter compatible).

SECURITY INVARIANT:
- Every read/write method accepts `principal: AuthPrincipal`.
- Non-admin queries ALWAYS enforce `owner_id IN (...)` from `principal.allowed_owner_ids`.
- Writes always attribute `owner_id` from `principal.canonical_owner_id` (unless admin).
- Zero raw `sqlite3.connect()`; only `DualDatabaseAdapter` with `?` placeholders.
"""

from __future__ import annotations

from datetime import datetime
import json
import logging
from pathlib import Path
import re
import unicodedata
from typing import Any
from uuid import uuid4

from src.core.settings import PROJECT_ROOT
from src.core.user_auth import AuthPrincipal, assert_owner_access, assert_permission
from src.knowledge.db_adapter import DualDatabaseAdapter

DEFAULT_SALES_MIGRATION = PROJECT_ROOT / "migrations" / "002_add_sales_domain_and_rbac.sql"
logger = logging.getLogger("iso_agent.sales_repository")

SALES_TABLES: tuple[str, ...] = (
    "sales_companies",
    "sales_sessions",
    "sales_discount_approvals",
    "sales_pricing_audit_log",
    "sales_workflow_checkpoints",
    "sales_agent_traces",
    "sales_hs_catalog",
    "sales_rag_file_manifest",
)


def _nfc(val: Any) -> str:
    return unicodedata.normalize("NFC", str(val or "").strip())


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _safe_json(raw: Any, default: Any) -> Any:
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(str(raw or ""))
    except Exception:
        return default


def _json_dumps(obj: Any) -> str:
    return json.dumps(
        obj,
        ensure_ascii=False,
        default=lambda o: o.isoformat() if hasattr(o, "isoformat") else str(o),
    )


def _owner_filter_clause(principal: AuthPrincipal, filter_owner_id: str = "") -> tuple[str, list[Any]]:
    if principal.is_admin:
        if filter_owner_id and filter_owner_id.strip():
            return " WHERE owner_id = ?", [filter_owner_id.strip()]
        return "", []
    keys = sorted(principal.allowed_owner_ids)
    placeholders = ", ".join("?" for _ in keys)
    return " WHERE owner_id IN (" + placeholders + ")", list(keys)


def apply_sales_migration(db: DualDatabaseAdapter, migration_path: Path | None = None) -> None:
    m_path = migration_path or DEFAULT_SALES_MIGRATION
    clean_lines = [ln for ln in m_path.read_text(encoding="utf-8").splitlines() if not ln.strip().startswith("--")]
    stmts = [s.strip() for s in "\n".join(clean_lines).split(";") if s.strip()]
    with db.connect() as conn:
        cur = conn.cursor()
        for stmt in stmts:
            cur.execute(db._adapt_sql(stmt))
        if not db.is_postgres:
            cur.execute(
                """
                CREATE VIRTUAL TABLE IF NOT EXISTS sales_hs_catalog_fts USING fts5(
                    chunk_id UNINDEXED,
                    hs_code,
                    title,
                    content,
                    content_ascii,
                    tokenize = 'unicode61 remove_diacritics 2'
                )
                """
            )
        cur.execute(
            db._adapt_sql(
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
        )
    try:
        db.ensure_column("client_long_term_memory", "source_stage", "TEXT NOT NULL DEFAULT 'delivery'")
        db.ensure_column("client_long_term_memory", "owner_id", "TEXT NOT NULL DEFAULT ''")
    except Exception as exc:
        logger.debug("Skip adding optional columns on client_long_term_memory: %s", exc)


class SalesRepository:
    """Data access layer for Sales CRM, sessions, discount approvals, checkpoints, memory, and traces."""

    def __init__(self, adapter: DualDatabaseAdapter | None = None) -> None:
        self.db = adapter or DualDatabaseAdapter()
        self.init_schema()

    def init_schema(self) -> None:
        apply_sales_migration(self.db)

    # ------------------------------------------------------------------
    # Companies (strict owner_id isolation, prevents MST cross-tenant overwrite)
    # ------------------------------------------------------------------
    def upsert_company(
        self,
        principal: AuthPrincipal,
        *,
        company_key: str,
        company_name: str,
        tax_code: str = "",
        primary_group_key: str = "",
        scale_tier: str = "",
        site_count: int = 1,
        profile: dict[str, Any] | None = None,
        latest_session_id: str = "",
        latest_stage: str = "DRAFT_DEMO",
        owner_id_override: str = "",
    ) -> dict[str, Any]:
        ckey = _nfc(company_key).upper()
        existing = self.db.fetchone("SELECT owner_id, created_at FROM sales_companies WHERE company_key = ?", (ckey,))
        if existing is not None:
            assert_owner_access(principal, str(existing[0] or ""))
            created_at = str(existing[1] or _now())
            owner_id = str(existing[0] or principal.canonical_owner_id)
        else:
            created_at = _now()
            owner_id = (
                owner_id_override.strip()
                if (principal.is_admin and owner_id_override.strip())
                else principal.canonical_owner_id
            )
        now = _now()
        self.db.execute(
            """
            INSERT INTO sales_companies (
                company_key, owner_id, company_name, tax_code, primary_group_key,
                scale_tier, site_count, profile_json, latest_session_id, latest_stage,
                created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(company_key) DO UPDATE SET
                company_name = excluded.company_name,
                tax_code = excluded.tax_code,
                primary_group_key = excluded.primary_group_key,
                scale_tier = excluded.scale_tier,
                site_count = excluded.site_count,
                profile_json = excluded.profile_json,
                latest_session_id = excluded.latest_session_id,
                latest_stage = excluded.latest_stage,
                updated_at = excluded.updated_at
            """,
            (
                ckey,
                owner_id,
                _nfc(company_name),
                _nfc(tax_code),
                _nfc(primary_group_key),
                _nfc(scale_tier),
                max(1, int(site_count or 1)),
                _json_dumps(profile or {}),
                _nfc(latest_session_id),
                _nfc(latest_stage) or "DRAFT_DEMO",
                created_at,
                now,
            ),
        )
        return self.get_company(principal, ckey) or {}

    def get_company(self, principal: AuthPrincipal, company_key: str) -> dict[str, Any] | None:
        ckey = _nfc(company_key).upper()
        row = self.db.fetchone(
            """
            SELECT company_key, owner_id, company_name, tax_code, primary_group_key,
                   scale_tier, site_count, profile_json, latest_session_id, latest_stage,
                   created_at, updated_at
            FROM sales_companies WHERE company_key = ?
            """,
            (ckey,),
        )
        if row is None:
            return None
        assert_owner_access(principal, str(row[1] or ""))
        return {
            "company_key": str(row[0]),
            "owner_id": str(row[1]),
            "company_name": _nfc(row[2]),
            "tax_code": _nfc(row[3]),
            "primary_group_key": str(row[4] or ""),
            "scale_tier": str(row[5] or ""),
            "site_count": int(row[6] or 1),
            "profile": _safe_json(row[7], {}),
            "latest_session_id": str(row[8] or ""),
            "latest_stage": str(row[9] or ""),
            "created_at": str(row[10] or ""),
            "updated_at": str(row[11] or ""),
        }

    def list_companies(
        self,
        principal: AuthPrincipal,
        *,
        limit: int = 100,
        filter_owner_id: str = "",
    ) -> list[dict[str, Any]]:
        where_sql, params = _owner_filter_clause(principal, filter_owner_id)
        params.append(max(1, min(500, int(limit or 100))))
        rows = self.db.fetchall(
            """
            SELECT company_key, owner_id, company_name, tax_code, primary_group_key,
                   scale_tier, site_count, profile_json, latest_session_id, latest_stage,
                   created_at, updated_at
            FROM sales_companies
            """
            + where_sql
            + " ORDER BY updated_at DESC LIMIT ?",
            tuple(params),
        )
        return [
            {
                "company_key": str(r[0]),
                "owner_id": str(r[1]),
                "company_name": _nfc(r[2]),
                "tax_code": _nfc(r[3]),
                "primary_group_key": str(r[4] or ""),
                "scale_tier": str(r[5] or ""),
                "site_count": int(r[6] or 1),
                "profile": _safe_json(r[7], {}),
                "latest_session_id": str(r[8] or ""),
                "latest_stage": str(r[9] or ""),
                "created_at": str(r[10] or ""),
                "updated_at": str(r[11] or ""),
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Sessions & Lifecycle
    # ------------------------------------------------------------------
    def upsert_session(
        self,
        principal: AuthPrincipal,
        *,
        session_id: str,
        company_key: str,
        company_name: str = "",
        lifecycle_status: str = "DRAFT_DEMO",
        discount_pct: float = 0.0,
        total_vnd: float = 0.0,
        linked_delivery_task_id: str = "",
        payload: dict[str, Any] | None = None,
        milestones: dict[str, Any] | None = None,
        owner_id_override: str = "",
    ) -> dict[str, Any]:
        sid = _nfc(session_id)
        existing = self.db.fetchone("SELECT owner_id, created_at FROM sales_sessions WHERE session_id = ?", (sid,))
        if existing is not None:
            assert_owner_access(principal, str(existing[0] or ""))
            created_at = str(existing[1] or _now())
            owner_id = str(existing[0] or principal.canonical_owner_id)
        else:
            created_at = _now()
            owner_id = (
                owner_id_override.strip()
                if (principal.is_admin and owner_id_override.strip())
                else principal.canonical_owner_id
            )
        now = _now()
        self.db.execute(
            """
            INSERT INTO sales_sessions (
                session_id, owner_id, company_key, company_name, lifecycle_status,
                discount_pct, total_vnd, linked_delivery_task_id, payload_json,
                milestones_json, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                company_key = excluded.company_key,
                company_name = excluded.company_name,
                lifecycle_status = excluded.lifecycle_status,
                discount_pct = excluded.discount_pct,
                total_vnd = excluded.total_vnd,
                linked_delivery_task_id = excluded.linked_delivery_task_id,
                payload_json = excluded.payload_json,
                milestones_json = excluded.milestones_json,
                updated_at = excluded.updated_at
            """,
            (
                sid,
                owner_id,
                _nfc(company_key).upper(),
                _nfc(company_name),
                _nfc(lifecycle_status).upper() or "DRAFT_DEMO",
                float(discount_pct or 0.0),
                float(total_vnd or 0.0),
                _nfc(linked_delivery_task_id),
                _json_dumps(payload or {}),
                _json_dumps(milestones or {}),
                created_at,
                now,
            ),
        )
        session_record = self.get_session(principal, sid) or {}
        self._sync_session_to_crm_safe(session_record)
        return session_record

    def _sync_session_to_crm_safe(self, session_record: dict[str, Any]) -> None:
        """Non-fatal local-first write-through sync into CRM SSOT."""
        if not session_record:
            return
        try:
            from src.crm.unified_sync_service import sync_sales_session_to_crm

            sync_payload = dict(session_record)
            ckey = str(sync_payload.get("company_key") or "").strip().upper()
            if ckey:
                comp_row = self.db.fetchone(
                    "SELECT tax_code, primary_group_key, scale_tier FROM sales_companies WHERE company_key = ?",
                    (ckey,),
                )
                if comp_row is not None:
                    sync_payload.setdefault("tax_code", str(comp_row[0] or ""))
                    if comp_row[1]:
                        sync_payload.setdefault("primary_group_key", str(comp_row[1]))
                    if comp_row[2]:
                        sync_payload.setdefault("scale_tier", str(comp_row[2]))
            sync_sales_session_to_crm(self.db, sync_payload, provision_local_folders=True)
        except Exception as exc:
            logger.debug("Skip CRM SSOT sync on upsert_session (%s): %s", session_record.get("session_id"), exc)

    def get_session(self, principal: AuthPrincipal, session_id: str) -> dict[str, Any] | None:
        sid = _nfc(session_id)
        row = self.db.fetchone(
            """
            SELECT session_id, owner_id, company_key, company_name, lifecycle_status,
                   discount_pct, total_vnd, linked_delivery_task_id, payload_json,
                   milestones_json, created_at, updated_at
            FROM sales_sessions WHERE session_id = ?
            """,
            (sid,),
        )
        if row is None:
            return None
        assert_owner_access(principal, str(row[1] or ""))
        return {
            "session_id": str(row[0]),
            "owner_id": str(row[1]),
            "company_key": str(row[2]),
            "company_name": _nfc(row[3]),
            "lifecycle_status": str(row[4]),
            "discount_pct": float(row[5] or 0.0),
            "total_vnd": float(row[6] or 0.0),
            "linked_delivery_task_id": str(row[7] or ""),
            "payload": _safe_json(row[8], {}),
            "milestones": _safe_json(row[9], {}),
            "created_at": str(row[10] or ""),
            "updated_at": str(row[11] or ""),
        }

    def list_sessions(
        self,
        principal: AuthPrincipal,
        *,
        limit: int = 100,
        filter_owner_id: str = "",
    ) -> list[dict[str, Any]]:
        where_sql, params = _owner_filter_clause(principal, filter_owner_id)
        params.append(max(1, min(500, int(limit or 100))))
        rows = self.db.fetchall(
            """
            SELECT session_id, owner_id, company_key, company_name, lifecycle_status,
                   discount_pct, total_vnd, linked_delivery_task_id, payload_json,
                   milestones_json, created_at, updated_at
            FROM sales_sessions
            """
            + where_sql
            + " ORDER BY updated_at DESC LIMIT ?",
            tuple(params),
        )
        return [
            {
                "session_id": str(r[0]),
                "owner_id": str(r[1]),
                "company_key": str(r[2]),
                "company_name": _nfc(r[3]),
                "lifecycle_status": str(r[4]),
                "discount_pct": float(r[5] or 0.0),
                "total_vnd": float(r[6] or 0.0),
                "linked_delivery_task_id": str(r[7] or ""),
                "payload": _safe_json(r[8], {}),
                "milestones": _safe_json(r[9], {}),
                "created_at": str(r[10] or ""),
                "updated_at": str(r[11] or ""),
            }
            for r in rows
        ]

    def update_session_lifecycle(
        self,
        principal: AuthPrincipal,
        session_id: str,
        *,
        lifecycle_status: str,
        payload: dict[str, Any] | None = None,
        milestones: dict[str, Any] | None = None,
        discount_pct: float | None = None,
        total_vnd: float | None = None,
        linked_delivery_task_id: str | None = None,
    ) -> dict[str, Any]:
        sess = self.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        next_status = _nfc(lifecycle_status).upper() or sess["lifecycle_status"]
        next_payload = dict(payload) if payload is not None else dict(sess.get("payload") or {})
        next_payload["lifecycle_status"] = next_status
        next_milestones = dict(milestones) if milestones is not None else dict(sess.get("milestones") or {})
        next_disc = float(discount_pct) if discount_pct is not None else float(sess.get("discount_pct") or 0.0)
        next_total = float(total_vnd) if total_vnd is not None else float(sess.get("total_vnd") or 0.0)
        next_task = (
            _nfc(linked_delivery_task_id)
            if linked_delivery_task_id is not None
            else str(sess.get("linked_delivery_task_id") or "")
        )
        now = _now()
        self.db.execute(
            """
            UPDATE sales_sessions
            SET lifecycle_status = ?, discount_pct = ?, total_vnd = ?,
                linked_delivery_task_id = ?, payload_json = ?, milestones_json = ?, updated_at = ?
            WHERE session_id = ?
            """,
            (
                next_status,
                next_disc,
                next_total,
                next_task,
                _json_dumps(next_payload),
                _json_dumps(next_milestones),
                now,
                sess["session_id"],
            ),
        )
        if sess.get("company_key"):
            try:
                self.db.execute(
                    "UPDATE sales_companies SET latest_stage = ?, updated_at = ? WHERE company_key = ?",
                    (next_status, now, sess["company_key"]),
                )
            except Exception as exc:
                logger.debug("Skip syncing company latest_stage: %s", exc)
        return self.get_session(principal, sess["session_id"]) or {}

    # ------------------------------------------------------------------
    # Workflow Checkpoints (sales_workflow_checkpoints, owner_id-scoped)
    # ------------------------------------------------------------------
    def save_checkpoint(
        self,
        principal: AuthPrincipal,
        *,
        session_id: str,
        workflow_name: str = "iso_sales_lifecycle",
        current_node: str,
        completed_nodes: list[str] | None = None,
        hitl_status: str = "",
        critic_attempts: int = 1,
        critic_passed: bool = True,
        state_summary: dict[str, Any] | None = None,
        owner_id_override: str = "",
    ) -> dict[str, Any]:
        sid = _nfc(session_id)
        existing = self.db.fetchone(
            "SELECT owner_id, completed_nodes_json, state_summary_json FROM sales_workflow_checkpoints WHERE session_id = ?",
            (sid,),
        )
        prev_nodes: list[str] = []
        prev_summary: dict[str, Any] = {}
        if existing is not None:
            assert_owner_access(principal, str(existing[0] or ""))
            owner_id = str(existing[0] or principal.canonical_owner_id)
            prev_nodes = _safe_json(existing[1], [])
            prev_summary = _safe_json(existing[2], {})
        else:
            owner_id = (
                owner_id_override.strip()
                if (principal.is_admin and owner_id_override.strip())
                else principal.canonical_owner_id
            )

        merged_nodes = list(dict.fromkeys([*prev_nodes, *(completed_nodes or []), current_node]))
        merged_summary = {**prev_summary, **(state_summary or {})}
        cp_id = f"CP-{uuid4().hex[:10].upper()}"
        now = _now()
        self.db.execute(
            """
            INSERT INTO sales_workflow_checkpoints (
                session_id, owner_id, checkpoint_id, workflow_name, current_node,
                completed_nodes_json, hitl_status, critic_attempts, critic_passed,
                state_summary_json, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                checkpoint_id = excluded.checkpoint_id,
                workflow_name = excluded.workflow_name,
                current_node = excluded.current_node,
                completed_nodes_json = excluded.completed_nodes_json,
                hitl_status = excluded.hitl_status,
                critic_attempts = excluded.critic_attempts,
                critic_passed = excluded.critic_passed,
                state_summary_json = excluded.state_summary_json,
                updated_at = excluded.updated_at
            """,
            (
                sid,
                owner_id,
                cp_id,
                _nfc(workflow_name) or "iso_sales_lifecycle",
                _nfc(current_node),
                _json_dumps(merged_nodes),
                _nfc(hitl_status),
                max(0, int(critic_attempts or 0)),
                1 if critic_passed else 0,
                _json_dumps(merged_summary),
                now,
            ),
        )
        return {
            "session_id": sid,
            "owner_id": owner_id,
            "checkpoint_id": cp_id,
            "workflow_name": _nfc(workflow_name) or "iso_sales_lifecycle",
            "current_node": _nfc(current_node),
            "completed_nodes": merged_nodes,
            "hitl_status": _nfc(hitl_status),
            "critic_attempts": max(0, int(critic_attempts or 0)),
            "critic_passed": bool(critic_passed),
            "state_summary": merged_summary,
            "updated_at": now,
        }

    def load_checkpoints(
        self,
        principal: AuthPrincipal,
        *,
        session_id: str = "",
        limit: int = 50,
        filter_owner_id: str = "",
    ) -> list[dict[str, Any]]:
        where_sql, params = _owner_filter_clause(principal, filter_owner_id)
        if session_id and session_id.strip():
            where_sql = (where_sql + " AND session_id = ?") if where_sql else " WHERE session_id = ?"
            params.append(_nfc(session_id))
        params.append(max(1, min(500, int(limit or 50))))
        rows = self.db.fetchall(
            """
            SELECT session_id, owner_id, checkpoint_id, workflow_name, current_node,
                   completed_nodes_json, hitl_status, critic_attempts, critic_passed,
                   state_summary_json, updated_at
            FROM sales_workflow_checkpoints
            """
            + where_sql
            + " ORDER BY updated_at DESC LIMIT ?",
            tuple(params),
        )
        return [
            {
                "session_id": str(r[0]),
                "owner_id": str(r[1]),
                "checkpoint_id": str(r[2]),
                "workflow_name": str(r[3]),
                "current_node": str(r[4]),
                "completed_nodes": _safe_json(r[5], []),
                "hitl_status": str(r[6] or ""),
                "critic_attempts": int(r[7] or 0),
                "critic_passed": bool(r[8]),
                "state_summary": _safe_json(r[9], {}),
                "updated_at": str(r[10] or ""),
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Discount Approvals (Admin review + Member gate)
    # ------------------------------------------------------------------
    def create_discount_approval(
        self,
        principal: AuthPrincipal,
        *,
        session_id: str,
        requested_discount_pct: float,
        allowed_limit_pct: float,
        reason: str = "",
    ) -> dict[str, Any]:
        sess = self.get_session(principal, session_id)
        if sess is None:
            raise ValueError(f"Không tìm thấy phiên Sales '{session_id}'.")
        aid = f"DA-{uuid4().hex[:10].upper()}"
        now = _now()
        self.db.execute(
            """
            INSERT INTO sales_discount_approvals (
                approval_id, session_id, owner_id, requested_discount_pct, allowed_limit_pct,
                reason, status, requested_by, reviewed_by, review_note, created_at, reviewed_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, '', '', ?, '')
            """,
            (
                aid,
                sess["session_id"],
                sess["owner_id"],
                float(requested_discount_pct),
                float(allowed_limit_pct),
                _nfc(reason),
                principal.canonical_owner_id,
                now,
            ),
        )
        return {
            "approval_id": aid,
            "session_id": sess["session_id"],
            "owner_id": sess["owner_id"],
            "status": "pending",
        }

    def list_discount_approvals(
        self,
        principal: AuthPrincipal,
        *,
        status: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        where_sql, params = _owner_filter_clause(principal)
        if status and status.strip():
            where_sql = (where_sql + " AND status = ?") if where_sql else " WHERE status = ?"
            params.append(status.strip().lower())
        params.append(max(1, min(500, int(limit or 100))))
        rows = self.db.fetchall(
            """
            SELECT approval_id, session_id, owner_id, requested_discount_pct, allowed_limit_pct,
                   reason, status, requested_by, reviewed_by, review_note, created_at, reviewed_at
            FROM sales_discount_approvals
            """
            + where_sql
            + " ORDER BY created_at DESC LIMIT ?",
            tuple(params),
        )
        return [
            {
                "approval_id": str(r[0]),
                "session_id": str(r[1]),
                "owner_id": str(r[2]),
                "requested_discount_pct": float(r[3]),
                "allowed_limit_pct": float(r[4]),
                "reason": _nfc(r[5]),
                "status": str(r[6]),
                "requested_by": str(r[7]),
                "reviewed_by": str(r[8]),
                "review_note": _nfc(r[9]),
                "created_at": str(r[10]),
                "reviewed_at": str(r[11]),
            }
            for r in rows
        ]

    def has_pending_discount_approval(self, principal: AuthPrincipal, session_id: str) -> bool:
        sid = _nfc(session_id)
        if principal.is_admin:
            row = self.db.fetchone(
                "SELECT 1 FROM sales_discount_approvals WHERE session_id = ? AND status = 'pending' LIMIT 1",
                (sid,),
            )
            return row is not None
        keys = sorted(principal.allowed_owner_ids)
        placeholders = ", ".join("?" for _ in keys)
        row = self.db.fetchone(
            "SELECT 1 FROM sales_discount_approvals WHERE session_id = ? AND status = 'pending' AND owner_id IN ("
            + placeholders
            + ") LIMIT 1",
            (sid, *keys),
        )
        return row is not None

    def review_discount_approval(
        self,
        principal: AuthPrincipal,
        approval_id: str,
        *,
        decision: str,
        review_note: str = "",
    ) -> dict[str, Any] | None:
        if not principal.is_admin:
            raise PermissionError("Chỉ Quản trị viên (Admin) mới được duyệt chiết khấu vượt trần.")
        clean_dec = decision.strip().lower()
        if clean_dec not in ("approved", "rejected"):
            raise ValueError("Quyết định phải là `approved` hoặc `rejected`.")
        now = _now()
        self.db.execute(
            """
            UPDATE sales_discount_approvals
            SET status = ?, reviewed_by = ?, review_note = ?, reviewed_at = ?
            WHERE approval_id = ? AND status = 'pending'
            """,
            (clean_dec, principal.canonical_owner_id, _nfc(review_note), now, approval_id),
        )
        row = self.db.fetchone(
            "SELECT approval_id, session_id, owner_id, status, reviewed_by, reviewed_at FROM sales_discount_approvals WHERE approval_id = ?",
            (approval_id,),
        )
        if not row:
            return None
        return {
            "approval_id": str(row[0]),
            "session_id": str(row[1]),
            "owner_id": str(row[2]),
            "status": str(row[3]),
            "reviewed_by": str(row[4]),
            "reviewed_at": str(row[5]),
        }

    def resolve_discount_approval(
        self,
        principal: AuthPrincipal,
        approval_id: str,
        *,
        decision: str,
        review_note: str = "",
    ) -> dict[str, Any] | None:
        return self.review_discount_approval(principal, approval_id, decision=decision, review_note=review_note)

    # ------------------------------------------------------------------
    # Pricing Audit Log (sales_pricing_audit_log)
    # ------------------------------------------------------------------
    def record_pricing_audit(self, principal: AuthPrincipal, *, reason: str, snapshot: dict[str, Any]) -> str:
        if not principal.is_admin:
            raise PermissionError("Chỉ Quản trị viên (Admin) mới được ghi audit bảng giá.")
        aid = f"PA-{uuid4().hex[:10].upper()}"
        self.db.execute(
            """
            INSERT INTO sales_pricing_audit_log (audit_id, updated_by, reason, snapshot_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (aid, principal.canonical_owner_id, _nfc(reason), _json_dumps(snapshot), _now()),
        )
        return aid

    def list_pricing_audit_logs(
        self,
        principal: AuthPrincipal,
        *,
        limit: int = 20,
        include_snapshot: bool = False,
    ) -> list[dict[str, Any]]:
        if not principal.is_admin:
            assert_permission(principal, "can_view_pricing_catalog")
        lim = max(1, min(200, int(limit or 20)))
        rows = self.db.fetchall(
            """
            SELECT audit_id, updated_by, reason, snapshot_json, created_at
            FROM sales_pricing_audit_log
            ORDER BY created_at DESC LIMIT ?
            """,
            (lim,),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            item: dict[str, Any] = {
                "audit_id": str(r[0]),
                "updated_by": str(r[1]),
                "reason": _nfc(r[2]),
                "created_at": str(r[4]),
            }
            if include_snapshot and principal.is_admin:
                item["snapshot"] = _safe_json(r[3], {})
            out.append(item)
        return out

    def get_latest_pricing_snapshot(self) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT audit_id, updated_by, reason, snapshot_json, created_at
            FROM sales_pricing_audit_log
            ORDER BY created_at DESC LIMIT 1
            """
        )
        if row is None:
            return None
        snap = _safe_json(row[3], None)
        if not isinstance(snap, dict) or not snap:
            return None
        return {
            "audit_id": str(row[0]),
            "updated_by": str(row[1]),
            "reason": _nfc(row[2]),
            "snapshot": snap,
            "created_at": str(row[4]),
        }

    # ------------------------------------------------------------------
    # Observability Traces (sales_agent_traces)
    # ------------------------------------------------------------------
    def record_trace(
        self,
        principal: AuthPrincipal,
        *,
        session_id: str,
        workflow_name: str,
        node_name: str,
        status: str,
        provider: str = "",
        model: str = "",
        latency_ms: float = 0.0,
        est_input_tokens: int = 0,
        est_output_tokens: int = 0,
        input_summary: str = "",
        output_summary: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> str:
        tid = f"STR-{uuid4().hex[:12].upper()}"
        self.db.execute(
            """
            INSERT INTO sales_agent_traces (
                trace_id, session_id, owner_id, workflow_name, node_name, status,
                provider, model, latency_ms, est_input_tokens, est_output_tokens,
                input_summary, output_summary, metadata_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                tid,
                _nfc(session_id),
                principal.canonical_owner_id,
                _nfc(workflow_name),
                _nfc(node_name),
                _nfc(status),
                _nfc(provider),
                _nfc(model),
                float(latency_ms or 0.0),
                max(0, int(est_input_tokens or 0)),
                max(0, int(est_output_tokens or 0)),
                _nfc(input_summary)[:500],
                _nfc(output_summary)[:500],
                _json_dumps(metadata or {}),
                _now(),
            ),
        )
        return tid

    def list_traces(
        self,
        principal: AuthPrincipal,
        *,
        limit: int = 100,
        filter_owner_id: str = "",
        session_id: str = "",
    ) -> list[dict[str, Any]]:
        where_sql, params = _owner_filter_clause(principal, filter_owner_id)
        if session_id and session_id.strip():
            where_sql = (where_sql + " AND session_id = ?") if where_sql else " WHERE session_id = ?"
            params.append(_nfc(session_id))
        params.append(max(1, min(500, int(limit or 100))))
        rows = self.db.fetchall(
            """
            SELECT trace_id, session_id, owner_id, workflow_name, node_name, status,
                   provider, model, latency_ms, est_input_tokens, est_output_tokens,
                   input_summary, output_summary, metadata_json, created_at
            FROM sales_agent_traces
            """
            + where_sql
            + " ORDER BY created_at DESC LIMIT ?",
            tuple(params),
        )
        return [
            {
                "trace_id": str(r[0]),
                "session_id": str(r[1]),
                "owner_id": str(r[2]),
                "workflow_name": str(r[3]),
                "node_name": str(r[4]),
                "status": str(r[5]),
                "provider": str(r[6]),
                "model": str(r[7]),
                "latency_ms": float(r[8] or 0.0),
                "est_input_tokens": int(r[9] or 0),
                "est_output_tokens": int(r[10] or 0),
                "input_summary": str(r[11]),
                "output_summary": str(r[12]),
                "metadata": _safe_json(r[13], {}),
                "created_at": str(r[14]),
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Sales CRM Long-Term Memory (backed by client_long_term_memory)
    # ------------------------------------------------------------------
    def save_sales_memory_fact(
        self,
        principal: AuthPrincipal,
        *,
        client_key: str = "",
        company_key: str = "",
        company_name: str,
        fact: str,
        source_stage: str = "sales",
        category: str = "GENERAL",
        session_id: str | None = None,
        source: str = "sales_chat",
        owner_id_override: str = "",
    ) -> bool:
        """Persist a Sales fact directly into `client_long_term_memory` tagged with `owner_id` & `source_stage`."""
        clean_key = _nfc(company_key or client_key).upper()
        clean_fact = re.sub(r"\s+", " ", _nfc(fact)).strip()
        if not clean_key or not clean_fact:
            return False

        eff_owner = (
            owner_id_override.strip()
            if (principal.is_admin and owner_id_override.strip())
            else principal.canonical_owner_id
        )
        eff_stage = _nfc(source_stage) or "sales"
        mem_key = f"sales:{eff_owner}:{clean_key}"
        now = _now()
        try:
            existing = self.db.fetchone(
                "SELECT learned_facts_json, profile_json, owner_id FROM client_long_term_memory WHERE memory_key = ?",
                (mem_key,),
            )
            facts: list[str] = _safe_json(existing[0], []) if existing else []
            prof: dict[str, Any] = _safe_json(existing[1], {}) if existing else {}
            if existing is not None and str(existing[2] or "").strip():
                assert_owner_access(principal, str(existing[2]))

            seen_norm = {re.sub(r"\s+", " ", str(it)).strip().lower() for it in facts if str(it).strip()}
            facts_meta = list(prof.get("sales_facts") or [])
            if clean_fact.lower() not in seen_norm:
                facts.append(clean_fact)
                facts_meta.append(
                    {
                        "id": f"mem-{uuid4().hex[:10]}",
                        "company_key": clean_key,
                        "company_name": _nfc(company_name),
                        "session_id": session_id,
                        "category": _nfc(category) or "GENERAL",
                        "fact": clean_fact,
                        "source": _nfc(source) or "sales_chat",
                        "source_stage": eff_stage,
                        "created_at": now,
                    }
                )
            prof["company_key"] = clean_key
            prof["sales_facts"] = facts_meta[-80:]
            self.db.execute(
                """
                INSERT INTO client_long_term_memory (
                    memory_key, company_name, tax_code, profile_json,
                    learned_facts_json, source_stage, owner_id, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(memory_key) DO UPDATE SET
                    company_name = excluded.company_name,
                    tax_code = excluded.tax_code,
                    profile_json = excluded.profile_json,
                    learned_facts_json = excluded.learned_facts_json,
                    source_stage = excluded.source_stage,
                    owner_id = excluded.owner_id,
                    updated_at = excluded.updated_at
                """,
                (
                    mem_key,
                    _nfc(company_name) or clean_key,
                    clean_key,
                    _json_dumps(prof),
                    _json_dumps(facts[-80:]),
                    eff_stage,
                    eff_owner,
                    now,
                ),
            )
            return True
        except PermissionError:
            raise
        except Exception as exc:
            logger.warning("Không lưu được sales memory fact (%s): %s", clean_key, exc)
            return False

    def list_sales_memory_facts(
        self,
        principal: AuthPrincipal,
        *,
        company_key: str = "",
        client_key: str = "",
        limit: int = 50,
        filter_owner_id: str = "",
    ) -> list[dict[str, Any]]:
        """Read Sales memory facts from `client_long_term_memory` with strict `owner_id` isolation."""
        clean_key = _nfc(company_key or client_key).upper()
        where_parts = ["(source_stage = 'sales' OR source_stage LIKE 'sales%')"]
        params: list[Any] = []
        if principal.is_admin:
            if filter_owner_id and filter_owner_id.strip():
                where_parts.append("owner_id = ?")
                params.append(filter_owner_id.strip())
        else:
            keys = sorted(principal.allowed_owner_ids)
            placeholders = ", ".join("?" for _ in keys)
            where_parts.append("owner_id IN (" + placeholders + ")")
            params.extend(keys)

        if clean_key:
            where_parts.append("(UPPER(tax_code) = ? OR UPPER(memory_key) LIKE ?)")
            params.extend([clean_key, f"%:{clean_key}"])

        sql = (
            "SELECT memory_key, company_name, tax_code, profile_json, learned_facts_json, source_stage, owner_id, updated_at "
            "FROM client_long_term_memory WHERE "
            + " AND ".join(where_parts)
            + " ORDER BY updated_at DESC LIMIT ?"
        )
        params.append(max(1, min(200, int(limit or 50))))
        rows = self.db.fetchall(sql, tuple(params))

        items: list[dict[str, Any]] = []
        for r in rows:
            mkey = str(r[0])
            cname = _nfc(r[1])
            tcode = _nfc(r[2]).upper()
            prof = _safe_json(r[3], {})
            facts_list = _safe_json(r[4], [])
            stage = str(r[5] or "sales")
            owner = str(r[6] or "")
            upd = str(r[7] or "")
            ckey = str(prof.get("company_key") or tcode or mkey).upper()
            meta_list = prof.get("sales_facts") if isinstance(prof.get("sales_facts"), list) else []

            if meta_list:
                for meta in reversed(meta_list):
                    if isinstance(meta, dict) and str(meta.get("fact") or "").strip():
                        items.append(
                            {
                                "id": str(meta.get("id") or f"{mkey}:{len(items)}"),
                                "company_key": str(meta.get("company_key") or ckey),
                                "company_name": _nfc(meta.get("company_name") or cname),
                                "session_id": meta.get("session_id"),
                                "category": str(meta.get("category") or "GENERAL"),
                                "fact": _nfc(meta.get("fact")),
                                "source": str(meta.get("source") or "sales_chat"),
                                "source_stage": str(meta.get("source_stage") or stage),
                                "owner_id": owner,
                                "created_at": str(meta.get("created_at") or upd),
                            }
                        )
            else:
                for idx, f_txt in enumerate(reversed(facts_list)):
                    if str(f_txt or "").strip():
                        items.append(
                            {
                                "id": f"{mkey}:{idx}",
                                "company_key": ckey,
                                "company_name": cname,
                                "session_id": None,
                                "category": "GENERAL",
                                "fact": _nfc(f_txt),
                                "source": "sales_chat",
                                "source_stage": stage,
                                "owner_id": owner,
                                "created_at": upd,
                            }
                        )
        return items[: max(1, min(500, int(limit or 50)))]
