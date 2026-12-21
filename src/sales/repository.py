"""RBAC-enforced repository for all sales_* tables (DualDatabaseAdapter compatible).

SECURITY INVARIANT:
- Every read/write method accepts `principal: AuthPrincipal`.
- Non-admin queries ALWAYS enforce `owner_id IN (...)` from `principal.allowed_owner_ids`.
- Writes always attribute `owner_id` from `principal.canonical_owner_id` (unless admin).
- Zero SQL f-strings; only static queries or parameterized `placeholders` variable.
"""

from __future__ import annotations

from datetime import datetime
import json
import logging
from pathlib import Path
import unicodedata
from typing import Any
from uuid import uuid4

from src.core.settings import PROJECT_ROOT
from src.core.user_auth import AuthPrincipal, assert_owner_access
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
    try:
        db.ensure_column("client_long_term_memory", "source_stage", "TEXT NOT NULL DEFAULT 'delivery'")
        db.ensure_column("client_long_term_memory", "owner_id", "TEXT NOT NULL DEFAULT ''")
    except Exception as exc:
        logger.debug("Skip adding optional columns on client_long_term_memory: %s", exc)


class SalesRepository:
    """Data access layer for Sales CRM, sessions, discount approvals, checkpoints, and traces."""

    def __init__(self, adapter: DualDatabaseAdapter | None = None) -> None:
        self.db = adapter or DualDatabaseAdapter()
        self.init_schema()

    def init_schema(self) -> None:
        apply_sales_migration(self.db)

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
            owner_id = (owner_id_override.strip() if (principal.is_admin and owner_id_override.strip()) else principal.canonical_owner_id)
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
                json.dumps(profile or {}, ensure_ascii=False),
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
            owner_id = (owner_id_override.strip() if (principal.is_admin and owner_id_override.strip()) else principal.canonical_owner_id)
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
                json.dumps(payload or {}, ensure_ascii=False),
                json.dumps(milestones or {}, ensure_ascii=False),
                created_at,
                now,
            ),
        )
        return self.get_session(principal, sid) or {}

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
        return {"approval_id": aid, "session_id": sess["session_id"], "owner_id": sess["owner_id"], "status": "pending"}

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
            WHERE approval_id = ?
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

    def record_pricing_audit(self, principal: AuthPrincipal, *, reason: str, snapshot: dict[str, Any]) -> str:
        if not principal.is_admin:
            raise PermissionError("Chỉ Quản trị viên (Admin) mới được ghi audit bảng giá.")
        aid = f"PA-{uuid4().hex[:10].upper()}"
        self.db.execute(
            """
            INSERT INTO sales_pricing_audit_log (audit_id, updated_by, reason, snapshot_json, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (aid, principal.canonical_owner_id, _nfc(reason), json.dumps(snapshot, ensure_ascii=False), _now()),
        )
        return aid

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
        input_summary: str = "",
        output_summary: str = "",
        metadata: dict[str, Any] | None = None,
    ) -> str:
        tid = f"STR-{uuid4().hex[:12].upper()}"
        self.db.execute(
            """
            INSERT INTO sales_agent_traces (
                trace_id, session_id, owner_id, workflow_name, node_name, status,
                provider, model, latency_ms, input_summary, output_summary,
                metadata_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                _nfc(input_summary)[:500],
                _nfc(output_summary)[:500],
                json.dumps(metadata or {}, ensure_ascii=False),
                _now(),
            ),
        )
        return tid

    def list_traces(self, principal: AuthPrincipal, *, limit: int = 100, filter_owner_id: str = "") -> list[dict[str, Any]]:
        where_sql, params = _owner_filter_clause(principal, filter_owner_id)
        params.append(max(1, min(500, int(limit or 100))))
        rows = self.db.fetchall(
            """
            SELECT trace_id, session_id, owner_id, workflow_name, node_name, status,
                   provider, model, latency_ms, input_summary, output_summary, created_at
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
                "input_summary": str(r[9]),
                "output_summary": str(r[10]),
                "created_at": str(r[11]),
            }
            for r in rows
        ]

    def save_sales_memory_fact(
        self,
        principal: AuthPrincipal,
        *,
        client_key: str,
        company_name: str,
        fact: str,
        source_stage: str = "sales",
    ) -> bool:
        """Persist a Sales fact directly into client_long_term_memory tagged with owner_id & source_stage."""
        clean_key = _nfc(client_key).upper()
        clean_fact = _nfc(fact)
        if not clean_key or not clean_fact:
            return False
        now = _now()
        try:
            self.db.execute(
                """
                INSERT INTO client_long_term_memory (client_key, company_name, fact, source_stage, owner_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (clean_key, _nfc(company_name), clean_fact, _nfc(source_stage) or "sales", principal.canonical_owner_id, now),
            )
            return True
        except Exception:
            return False
