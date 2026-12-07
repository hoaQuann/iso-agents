"""Kho lưu trữ hạ tầng cho Vòng Lặp Tự Học Có Kiểm Duyệt (SK-18, SK-15 v2, SK-20).

Các bảng nhẹ trên `DualDatabaseAdapter` (tương thích cả SQLite WAL cục bộ & PostgreSQL Cloud):
1. `template_slot_maps`: Bộ nhớ ánh xạ slot `.docx` mẫu theo `template_sha256`
   (tự học từ lượt `template_clone_llm` thành công hoặc từ `edit_delta` của người dùng,
   giúp lượt khách hàng kế tiếp và chế độ fallback `429` vẫn điền đúng 100% ô trống/tiêu đề).
2. `learning_audit_reports`: Sổ cái kiểm toán minh bạch mọi phiên kiểm duyệt của `SK-18`
   gửi báo cáo lên Agent Mẹ (`boss_agent` / `HandoffMessage`).
3. `skill_metrics_snapshots`: Ảnh chụp Scorecard hiệu quả từng `SK-01..SK-20`.
4. `skill_failure_clusters`: Gom cụm lỗi QA theo chữ ký ngữ nghĩa cho `SK-15 v2`.
5. `code_improvement_proposals`: Đề xuất cải tiến mã nguồn/cấu hình **CHỈ ĐỌC** từ `SK-20`
   (chống trùng theo `fingerprint`, tôn trọng trạng thái `dismissed`, không bao giờ tự sửa code lõi).
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from typing import Any
from uuid import uuid4

from src.knowledge.db_adapter import DualDatabaseAdapter


class LearningGovernanceStore:
    """Quản lý `template_slot_maps` và `learning_audit_reports` trên SQLite / PostgreSQL."""

    def __init__(self, adapter: DualDatabaseAdapter | None = None) -> None:
        self.db = adapter or DualDatabaseAdapter()
        self._init_schema()

    def _init_schema(self) -> None:
        with self.db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS template_slot_maps (
                    template_sha256 TEXT PRIMARY KEY,
                    template_name TEXT NOT NULL,
                    slot_map_json TEXT NOT NULL,
                    total_slots INTEGER NOT NULL DEFAULT 0,
                    hit_count INTEGER NOT NULL DEFAULT 0,
                    verified_by TEXT NOT NULL DEFAULT 'auto_llm',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS learning_audit_reports (
                    report_id TEXT PRIMARY KEY,
                    trigger_source TEXT NOT NULL DEFAULT 'manual',
                    reviewed_count INTEGER NOT NULL DEFAULT 0,
                    auto_approved_count INTEGER NOT NULL DEFAULT 0,
                    recommended_count INTEGER NOT NULL DEFAULT 0,
                    rejected_count INTEGER NOT NULL DEFAULT 0,
                    deferred_count INTEGER NOT NULL DEFAULT 0,
                    governance_score INTEGER NOT NULL DEFAULT 100,
                    status TEXT NOT NULL DEFAULT 'completed',
                    handoff_summary_vi TEXT NOT NULL DEFAULT '',
                    report_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_learning_reports_created
                ON learning_audit_reports(created_at)
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS skill_metrics_snapshots (
                    snapshot_id TEXT PRIMARY KEY,
                    skill_id TEXT NOT NULL,
                    skill_version TEXT NOT NULL DEFAULT '1.0.0',
                    window_label TEXT NOT NULL DEFAULT 'recent_200',
                    first_pass_qa_rate REAL NOT NULL DEFAULT 1.0,
                    qa_samples INTEGER NOT NULL DEFAULT 0,
                    avg_retry_count REAL NOT NULL DEFAULT 0.0,
                    edit_delta_count INTEGER NOT NULL DEFAULT 0,
                    edit_delta_severity REAL NOT NULL DEFAULT 0.0,
                    avg_latency_ms REAL NOT NULL DEFAULT 0.0,
                    avg_total_tokens REAL NOT NULL DEFAULT 0.0,
                    patch_approved_count INTEGER NOT NULL DEFAULT 0,
                    patch_rejected_count INTEGER NOT NULL DEFAULT 0,
                    patch_pending_count INTEGER NOT NULL DEFAULT 0,
                    patch_acceptance_rate REAL NOT NULL DEFAULT 0.0,
                    line_count INTEGER NOT NULL DEFAULT 0,
                    patch_blocks_count INTEGER NOT NULL DEFAULT 0,
                    needs_compaction INTEGER NOT NULL DEFAULT 0,
                    health_grade TEXT NOT NULL DEFAULT 'insufficient_data',
                    details_json TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_sms_skill_created
                ON skill_metrics_snapshots(skill_id, created_at DESC)
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS skill_failure_clusters (
                    cluster_id TEXT PRIMARY KEY,
                    target_skill_id TEXT NOT NULL,
                    root_cause_category TEXT NOT NULL DEFAULT 'edge_case_sop',
                    proposed_section TEXT NOT NULL DEFAULT 'SOP',
                    normalized_signature TEXT NOT NULL,
                    sample_error TEXT NOT NULL DEFAULT '',
                    occurrence_count INTEGER NOT NULL DEFAULT 1,
                    distinct_tasks_json TEXT NOT NULL DEFAULT '[]',
                    distinct_docs_json TEXT NOT NULL DEFAULT '[]',
                    status TEXT NOT NULL DEFAULT 'collecting',
                    staged_candidate_id TEXT NOT NULL DEFAULT '',
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_sfc_skill_status
                ON skill_failure_clusters(target_skill_id, status, last_seen_at DESC)
                """
            )
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS code_improvement_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    fingerprint TEXT NOT NULL UNIQUE,
                    category TEXT NOT NULL,
                    severity TEXT NOT NULL DEFAULT 'P2',
                    title TEXT NOT NULL,
                    file_path TEXT NOT NULL DEFAULT '',
                    line_number INTEGER NOT NULL DEFAULT 0,
                    metric_summary TEXT NOT NULL DEFAULT '',
                    evidence_json TEXT NOT NULL DEFAULT '{}',
                    rationale_vi TEXT NOT NULL DEFAULT '',
                    unified_diff_draft TEXT NOT NULL DEFAULT '',
                    verify_command TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'open',
                    occurrences INTEGER NOT NULL DEFAULT 1,
                    scan_id TEXT NOT NULL DEFAULT '',
                    first_seen_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_cip_status_sev
                ON code_improvement_proposals(status, severity, last_seen_at DESC)
                """
            )

    # ------------------------------------------------------------------
    # 1. Template Field-Mapping Cache (`template_slot_maps`)
    # ------------------------------------------------------------------

    def upsert_template_slot_map(
        self,
        *,
        template_sha256: str,
        template_name: str,
        slot_map: dict[str, dict[str, str]],
        total_slots: int = 0,
        verified_by: str = "auto_llm",
    ) -> dict[str, Any]:
        """Lưu/gộp bản đồ ánh xạ `slot_id -> {role, mode, label_prefix}` theo SHA-256 của file `.docx` mẫu."""
        sha = (template_sha256 or "").strip().lower()
        if not sha or not slot_map:
            return {}
        now_iso = datetime.now().isoformat(timespec="seconds")
        existing = self.db.fetchone(
            "SELECT slot_map_json, hit_count, verified_by, created_at FROM template_slot_maps WHERE template_sha256 = ?",
            (sha,),
        )
        merged_map: dict[str, dict[str, str]] = {}
        hit_count = 0
        created_at = now_iso
        final_verifier = verified_by
        if existing is not None:
            try:
                merged_map = json.loads(existing[0] or "{}")
            except Exception:
                merged_map = {}
            hit_count = int(existing[1] or 0)
            old_verifier = str(existing[2] or "auto_llm")
            created_at = str(existing[3] or now_iso)
            # Bản đồ xác nhận bởi edit_delta người dùng có độ ưu tiên cao hơn auto_llm
            if old_verifier == "user_edit_delta" and verified_by == "auto_llm":
                for sid, meta in slot_map.items():
                    merged_map.setdefault(sid, meta)
                final_verifier = old_verifier
            else:
                merged_map.update(slot_map)
        else:
            merged_map = dict(slot_map)

        payload_json = json.dumps(merged_map, ensure_ascii=False)
        if existing is not None:
            self.db.execute(
                """
                UPDATE template_slot_maps
                SET template_name = ?, slot_map_json = ?, total_slots = ?, verified_by = ?, updated_at = ?
                WHERE template_sha256 = ?
                """,
                (template_name[:180], payload_json, int(total_slots), final_verifier, now_iso, sha),
            )
        else:
            self.db.execute(
                """
                INSERT INTO template_slot_maps
                (template_sha256, template_name, slot_map_json, total_slots, hit_count, verified_by, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sha, template_name[:180], payload_json, int(total_slots), hit_count, final_verifier, created_at, now_iso),
            )
        return {
            "template_sha256": sha,
            "template_name": template_name[:180],
            "mapped_slots": len(merged_map),
            "total_slots": int(total_slots),
            "hit_count": hit_count,
            "verified_by": final_verifier,
            "updated_at": now_iso,
        }

    def get_template_slot_map(self, template_sha256: str) -> dict[str, Any] | None:
        sha = (template_sha256 or "").strip().lower()
        if not sha:
            return None
        row = self.db.fetchone(
            """
            SELECT template_sha256, template_name, slot_map_json, total_slots, hit_count, verified_by, updated_at
            FROM template_slot_maps WHERE template_sha256 = ?
            """,
            (sha,),
        )
        if row is None:
            return None
        try:
            smap = json.loads(row[2] or "{}")
        except Exception:
            smap = {}
        return {
            "template_sha256": row[0],
            "template_name": row[1],
            "slot_map": smap,
            "total_slots": int(row[3] or 0),
            "hit_count": int(row[4] or 0),
            "verified_by": row[5],
            "updated_at": row[6],
        }

    def increment_template_map_hit(self, template_sha256: str) -> None:
        sha = (template_sha256 or "").strip().lower()
        if not sha:
            return
        self.db.execute(
            "UPDATE template_slot_maps SET hit_count = hit_count + 1, updated_at = ? WHERE template_sha256 = ?",
            (datetime.now().isoformat(timespec="seconds"), sha),
        )

    def list_template_slot_maps(self, limit: int = 100) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT template_sha256, template_name, slot_map_json, total_slots, hit_count, verified_by, updated_at
            FROM template_slot_maps
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            (max(1, min(limit, 500)),),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                smap = json.loads(r[2] or "{}")
            except Exception:
                smap = {}
            out.append(
                {
                    "template_sha256": r[0],
                    "template_name": r[1],
                    "mapped_slots": len(smap),
                    "roles": sorted({str(v.get("role", "")) for v in smap.values() if isinstance(v, dict)}),
                    "total_slots": int(r[3] or 0),
                    "hit_count": int(r[4] or 0),
                    "verified_by": r[5],
                    "updated_at": r[6],
                }
            )
        return out

    # ------------------------------------------------------------------
    # 2. Learning Governor Audit Reports (`learning_audit_reports`)
    # ------------------------------------------------------------------

    def save_audit_report(self, report_dict: dict[str, Any]) -> str:
        rid = str(report_dict.get("report_id") or f"GOV-{uuid4().hex[:8].upper()}")
        now_iso = str(report_dict.get("created_at") or datetime.now().isoformat(timespec="seconds"))
        self.db.execute(
            """
            INSERT INTO learning_audit_reports
            (report_id, trigger_source, reviewed_count, auto_approved_count, recommended_count,
             rejected_count, deferred_count, governance_score, status, handoff_summary_vi, report_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rid,
                str(report_dict.get("trigger_source") or "manual")[:64],
                int(report_dict.get("reviewed_count") or 0),
                int(report_dict.get("auto_approved_count") or 0),
                int(report_dict.get("recommended_count") or 0),
                int(report_dict.get("rejected_count") or 0),
                int(report_dict.get("deferred_count") or 0),
                int(report_dict.get("governance_score") or 0),
                str(report_dict.get("status") or "completed")[:32],
                str(report_dict.get("handoff_summary_vi") or "")[:1200],
                json.dumps(report_dict, ensure_ascii=False),
                now_iso,
            ),
        )
        return rid

    def list_audit_reports(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.fetchall(
            """
            SELECT report_id, trigger_source, reviewed_count, auto_approved_count, recommended_count,
                   rejected_count, deferred_count, governance_score, status, handoff_summary_vi, created_at
            FROM learning_audit_reports
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (max(1, min(limit, 100)),),
        )
        return [
            {
                "report_id": r[0],
                "trigger_source": r[1],
                "reviewed_count": int(r[2] or 0),
                "auto_approved_count": int(r[3] or 0),
                "recommended_count": int(r[4] or 0),
                "rejected_count": int(r[5] or 0),
                "deferred_count": int(r[6] or 0),
                "governance_score": int(r[7] or 0),
                "status": r[8],
                "handoff_summary_vi": r[9],
                "created_at": r[10],
            }
            for r in rows
        ]

    def get_audit_report(self, report_id: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            "SELECT report_json FROM learning_audit_reports WHERE report_id = ?",
            (report_id,),
        )
        if row is None:
            return None
        try:
            return json.loads(row[0] or "{}")
        except Exception:
            return None

    # ------------------------------------------------------------------
    # 3. Skill Effectiveness Scorecard Snapshots (`skill_metrics_snapshots`)
    # ------------------------------------------------------------------

    def save_skill_metrics_snapshot(
        self,
        card: dict[str, Any],
        *,
        window_label: str = "recent_200",
        created_at: str | None = None,
    ) -> str:
        sid = str(card.get("skill_id") or "UNKNOWN")[:16]
        snap_id = f"SMS-{sid}-{uuid4().hex[:8].upper()}"
        ts_iso = created_at or str(card.get("created_at") or datetime.now().isoformat(timespec="seconds"))
        self.db.execute(
            """
            INSERT INTO skill_metrics_snapshots
            (snapshot_id, skill_id, skill_version, window_label, first_pass_qa_rate, qa_samples,
             avg_retry_count, edit_delta_count, edit_delta_severity, avg_latency_ms, avg_total_tokens,
             patch_approved_count, patch_rejected_count, patch_pending_count, patch_acceptance_rate,
             line_count, patch_blocks_count, needs_compaction, health_grade, details_json, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snap_id,
                sid,
                str(card.get("skill_version") or "1.0.0")[:24],
                str(window_label)[:32],
                float(card.get("first_pass_qa_rate", 1.0) or 0.0),
                int(card.get("qa_samples", 0) or 0),
                float(card.get("avg_retry_count", 0.0) or 0.0),
                int(card.get("edit_delta_count", 0) or 0),
                float(card.get("edit_delta_severity", 0.0) or 0.0),
                float(card.get("avg_latency_ms", 0.0) or 0.0),
                float(card.get("avg_total_tokens", 0.0) or 0.0),
                int(card.get("patch_approved_count", 0) or 0),
                int(card.get("patch_rejected_count", 0) or 0),
                int(card.get("patch_pending_count", 0) or 0),
                float(card.get("patch_acceptance_rate", 0.0) or 0.0),
                int(card.get("line_count", 0) or 0),
                int(card.get("patch_blocks_count", 0) or 0),
                1 if card.get("needs_compaction") else 0,
                str(card.get("health_grade") or "insufficient_data")[:32],
                json.dumps(card, ensure_ascii=False),
                ts_iso,
            ),
        )
        return snap_id

    def list_skill_metrics_snapshots(
        self,
        *,
        skill_id: str = "",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        cap = max(1, min(200, int(limit or 50)))
        if skill_id.strip():
            rows = self.db.fetchall(
                """
                SELECT snapshot_id, skill_id, skill_version, window_label, first_pass_qa_rate, qa_samples,
                       avg_retry_count, edit_delta_count, edit_delta_severity, avg_latency_ms, avg_total_tokens,
                       patch_approved_count, patch_rejected_count, patch_pending_count, patch_acceptance_rate,
                       line_count, patch_blocks_count, needs_compaction, health_grade, created_at
                FROM skill_metrics_snapshots
                WHERE skill_id = ?
                ORDER BY created_at DESC, snapshot_id DESC
                LIMIT ?
                """,
                (skill_id.strip().upper(), cap),
            )
        else:
            rows = self.db.fetchall(
                """
                SELECT snapshot_id, skill_id, skill_version, window_label, first_pass_qa_rate, qa_samples,
                       avg_retry_count, edit_delta_count, edit_delta_severity, avg_latency_ms, avg_total_tokens,
                       patch_approved_count, patch_rejected_count, patch_pending_count, patch_acceptance_rate,
                       line_count, patch_blocks_count, needs_compaction, health_grade, created_at
                FROM skill_metrics_snapshots
                ORDER BY created_at DESC, snapshot_id DESC
                LIMIT ?
                """,
                (cap,),
            )
        return [
            {
                "snapshot_id": r[0],
                "skill_id": r[1],
                "skill_version": r[2],
                "window_label": r[3],
                "first_pass_qa_rate": float(r[4] or 0.0),
                "qa_samples": int(r[5] or 0),
                "avg_retry_count": float(r[6] or 0.0),
                "edit_delta_count": int(r[7] or 0),
                "edit_delta_severity": float(r[8] or 0.0),
                "avg_latency_ms": float(r[9] or 0.0),
                "avg_total_tokens": float(r[10] or 0.0),
                "patch_approved_count": int(r[11] or 0),
                "patch_rejected_count": int(r[12] or 0),
                "patch_pending_count": int(r[13] or 0),
                "patch_acceptance_rate": float(r[14] or 0.0),
                "line_count": int(r[15] or 0),
                "patch_blocks_count": int(r[16] or 0),
                "needs_compaction": bool(r[17]),
                "health_grade": r[18],
                "created_at": r[19],
            }
            for r in rows
        ]

    # ------------------------------------------------------------------
    # 4. QA Failure Clusters (`skill_failure_clusters` — SK-15 v2)
    # ------------------------------------------------------------------

    def create_failure_cluster(
        self,
        *,
        cluster_id: str,
        target_skill_id: str,
        root_cause_category: str,
        proposed_section: str,
        normalized_signature: str,
        sample_error: str,
        occurrence_count: int,
        distinct_tasks: list[str],
        distinct_docs: list[str],
        status: str = "collecting",
        staged_candidate_id: str = "",
        now_iso: str | None = None,
    ) -> str:
        ts = now_iso or datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            """
            INSERT INTO skill_failure_clusters
            (cluster_id, target_skill_id, root_cause_category, proposed_section, normalized_signature,
             sample_error, occurrence_count, distinct_tasks_json, distinct_docs_json,
             status, staged_candidate_id, first_seen_at, last_seen_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cluster_id,
                target_skill_id.strip().upper(),
                root_cause_category[:64],
                proposed_section[:64],
                normalized_signature[:260],
                sample_error[:400],
                int(occurrence_count),
                json.dumps(list(distinct_tasks), ensure_ascii=False),
                json.dumps(list(distinct_docs), ensure_ascii=False),
                status[:32],
                staged_candidate_id[:64],
                ts,
                ts,
            ),
        )
        return cluster_id

    def update_failure_cluster(
        self,
        *,
        cluster_id: str,
        occurrence_count: int,
        distinct_tasks: list[str],
        distinct_docs: list[str],
        sample_error: str,
        status: str,
        staged_candidate_id: str | None = None,
        last_seen_at: str | None = None,
    ) -> None:
        ts = last_seen_at or datetime.now().isoformat(timespec="seconds")
        if staged_candidate_id is not None:
            self.db.execute(
                """
                UPDATE skill_failure_clusters
                SET occurrence_count = ?, distinct_tasks_json = ?, distinct_docs_json = ?,
                    sample_error = ?, status = ?, staged_candidate_id = ?, last_seen_at = ?
                WHERE cluster_id = ?
                """,
                (
                    int(occurrence_count),
                    json.dumps(list(distinct_tasks), ensure_ascii=False),
                    json.dumps(list(distinct_docs), ensure_ascii=False),
                    sample_error[:400],
                    status[:32],
                    staged_candidate_id[:64],
                    ts,
                    cluster_id,
                ),
            )
        else:
            self.db.execute(
                """
                UPDATE skill_failure_clusters
                SET occurrence_count = ?, distinct_tasks_json = ?, distinct_docs_json = ?,
                    sample_error = ?, status = ?, last_seen_at = ?
                WHERE cluster_id = ?
                """,
                (
                    int(occurrence_count),
                    json.dumps(list(distinct_tasks), ensure_ascii=False),
                    json.dumps(list(distinct_docs), ensure_ascii=False),
                    sample_error[:400],
                    status[:32],
                    ts,
                    cluster_id,
                ),
            )

    def mark_cluster_staged(self, cluster_id: str, candidate_id: str) -> None:
        self.db.execute(
            """
            UPDATE skill_failure_clusters
            SET status = 'promoted_to_staging', staged_candidate_id = ?, last_seen_at = ?
            WHERE cluster_id = ?
            """,
            (candidate_id[:64], datetime.now().isoformat(timespec="seconds"), cluster_id),
        )

    def list_failure_clusters(
        self,
        *,
        target_skill_id: str = "",
        status: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        cap = max(1, min(300, int(limit or 100)))
        clauses: list[str] = []
        params: list[Any] = []
        if target_skill_id.strip():
            clauses.append("target_skill_id = ?")
            params.append(target_skill_id.strip().upper())
        if status.strip():
            clauses.append("status = ?")
            params.append(status.strip())
        where_sql = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(cap)
        rows = self.db.fetchall(
            f"""
            SELECT cluster_id, target_skill_id, root_cause_category, proposed_section,
                   normalized_signature, sample_error, occurrence_count,
                   distinct_tasks_json, distinct_docs_json, status, staged_candidate_id,
                   first_seen_at, last_seen_at
            FROM skill_failure_clusters
            {where_sql}
            ORDER BY last_seen_at DESC
            LIMIT ?
            """,
            tuple(params),
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                tasks = json.loads(str(r[7] or "[]"))
            except Exception:
                tasks = []
            try:
                docs = json.loads(str(r[8] or "[]"))
            except Exception:
                docs = []
            out.append(
                {
                    "cluster_id": r[0],
                    "target_skill_id": r[1],
                    "root_cause_category": r[2],
                    "proposed_section": r[3],
                    "normalized_signature": r[4],
                    "sample_error": r[5],
                    "occurrence_count": int(r[6] or 1),
                    "distinct_tasks": list(tasks) if isinstance(tasks, list) else [],
                    "distinct_docs": list(docs) if isinstance(docs, list) else [],
                    "status": r[9],
                    "staged_candidate_id": r[10] or "",
                    "first_seen_at": r[11] or "",
                    "last_seen_at": r[12] or "",
                }
            )
        return out

    # ------------------------------------------------------------------
    # 5. SK-20 Read-Only Core Code Advisor (`code_improvement_proposals`)
    # ------------------------------------------------------------------

    @staticmethod
    def _row_to_code_proposal(r: Any) -> dict[str, Any]:
        try:
            evidence = json.loads(str(r[8] or "{}"))
        except Exception:
            evidence = {}
        return {
            "proposal_id": str(r[0]),
            "fingerprint": str(r[1]),
            "category": str(r[2]),
            "severity": str(r[3]),
            "title": str(r[4]),
            "file_path": str(r[5] or ""),
            "line_number": int(r[6] or 0),
            "metric_summary": str(r[7] or ""),
            "evidence": evidence if isinstance(evidence, dict) else {},
            "rationale_vi": str(r[9] or ""),
            "unified_diff_draft": str(r[10] or ""),
            "verify_command": str(r[11] or ""),
            "status": str(r[12] or "open"),
            "occurrences": int(r[13] or 1),
            "scan_id": str(r[14] or ""),
            "first_seen_at": str(r[15] or ""),
            "last_seen_at": str(r[16] or ""),
            "updated_at": str(r[17] or ""),
        }

    def upsert_code_proposal(
        self,
        *,
        fingerprint: str,
        category: str,
        severity: str,
        title: str,
        file_path: str = "",
        line_number: int = 0,
        metric_summary: str = "",
        evidence: dict[str, Any] | None = None,
        rationale_vi: str = "",
        unified_diff_draft: str = "",
        verify_command: str = "",
        scan_id: str = "",
        reopen_dismissed: bool = False,
        now_iso: str | None = None,
    ) -> dict[str, Any]:
        """Lưu/chống trùng đề xuất `SK-20` theo `fingerprint`.

        - Nếu đã có bản `open`: gộp (`occurrences += 1`), cập nhật metric/diff mới nhất.
        - Nếu đã `dismissed`: tôn trọng quyết định người dùng (giữ `dismissed`) trừ khi `reopen_dismissed=True`.
        - Nếu đã `accepted`: giữ `accepted` và chỉ cập nhật `last_seen_at`/`occurrences`.
        - Nếu đã `deferred`: giữ `deferred` (trừ khi `reopen_dismissed=True` hoặc mức độ tăng lên `P0`).
        - Tuyệt đối CHỈ ghi DB — không bao giờ ghi/sửa tệp mã nguồn.
        """
        fp = (fingerprint or "").strip().lower()[:96]
        if not fp:
            raise ValueError("fingerprint không được rỗng.")
        sev = str(severity or "P2").strip().upper()
        if sev not in ("P0", "P1", "P2"):
            sev = "P2"
        cat = str(category or "code_quality").strip().lower()[:48]
        ts = now_iso or datetime.now().isoformat(timespec="seconds")
        ev_json = json.dumps(evidence or {}, ensure_ascii=False)[:8000]
        diff_txt = str(unified_diff_draft or "")[:8000]
        cmd_txt = str(verify_command or "")[:600]

        existing = self.db.fetchone(
            "SELECT proposal_id, status, occurrences FROM code_improvement_proposals WHERE fingerprint = ?",
            (fp,),
        )
        if existing is not None:
            pid = str(existing[0])
            old_status = str(existing[1] or "open").lower()
            new_occ = int(existing[2] or 1) + 1
            if old_status == "dismissed" and not reopen_dismissed:
                self.db.execute(
                    """
                    UPDATE code_improvement_proposals
                    SET occurrences = ?, scan_id = ?, last_seen_at = ?
                    WHERE proposal_id = ?
                    """,
                    (new_occ, scan_id[:64], ts, pid),
                )
                return {"proposal_id": pid, "fingerprint": fp, "status": "dismissed", "action": "kept_dismissed", "occurrences": new_occ}
            if old_status == "accepted" and not reopen_dismissed:
                self.db.execute(
                    """
                    UPDATE code_improvement_proposals
                    SET occurrences = ?, scan_id = ?, last_seen_at = ?
                    WHERE proposal_id = ?
                    """,
                    (new_occ, scan_id[:64], ts, pid),
                )
                return {"proposal_id": pid, "fingerprint": fp, "status": "accepted", "action": "kept_accepted", "occurrences": new_occ}
            if old_status == "deferred" and not reopen_dismissed and sev != "P0":
                self.db.execute(
                    """
                    UPDATE code_improvement_proposals
                    SET occurrences = ?, scan_id = ?, last_seen_at = ?
                    WHERE proposal_id = ?
                    """,
                    (new_occ, scan_id[:64], ts, pid),
                )
                return {"proposal_id": pid, "fingerprint": fp, "status": "deferred", "action": "kept_deferred", "occurrences": new_occ}

            action = "reopened" if old_status in ("dismissed", "accepted", "deferred") else "dedup_updated"
            self.db.execute(
                """
                UPDATE code_improvement_proposals
                SET category = ?, severity = ?, title = ?, file_path = ?, line_number = ?,
                    metric_summary = ?, evidence_json = ?, rationale_vi = ?,
                    unified_diff_draft = ?, verify_command = ?, status = 'open',
                    occurrences = ?, scan_id = ?, last_seen_at = ?, updated_at = ?
                WHERE proposal_id = ?
                """,
                (
                    cat,
                    sev,
                    str(title)[:240],
                    str(file_path)[:320],
                    max(0, int(line_number or 0)),
                    str(metric_summary)[:320],
                    ev_json,
                    str(rationale_vi)[:2000],
                    diff_txt,
                    cmd_txt,
                    new_occ,
                    scan_id[:64],
                    ts,
                    ts,
                    pid,
                ),
            )
            return {"proposal_id": pid, "fingerprint": fp, "status": "open", "action": action, "occurrences": new_occ}

        pid = f"CIP-{uuid4().hex[:8].upper()}"
        self.db.execute(
            """
            INSERT INTO code_improvement_proposals
            (proposal_id, fingerprint, category, severity, title, file_path, line_number,
             metric_summary, evidence_json, rationale_vi, unified_diff_draft, verify_command,
             status, occurrences, scan_id, first_seen_at, last_seen_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'open', 1, ?, ?, ?, ?)
            """,
            (
                pid,
                fp,
                cat,
                sev,
                str(title)[:240],
                str(file_path)[:320],
                max(0, int(line_number or 0)),
                str(metric_summary)[:320],
                ev_json,
                str(rationale_vi)[:2000],
                diff_txt,
                cmd_txt,
                scan_id[:64],
                ts,
                ts,
                ts,
            ),
        )
        return {"proposal_id": pid, "fingerprint": fp, "status": "open", "action": "created", "occurrences": 1}

    def list_code_proposals(
        self,
        *,
        status: str = "",
        severity: str = "",
        category: str = "",
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Liệt kê đề xuất cải tiến mã nguồn `SK-20` theo bộ lọc trạng thái/mức độ/nhóm."""
        cap = max(1, min(300, int(limit or 100)))
        clauses: list[str] = []
        params: list[Any] = []
        st = (status or "").strip().lower()
        if st and st != "all":
            clauses.append("status = ?")
            params.append(st)
        sev = (severity or "").strip().upper()
        if sev and sev != "ALL":
            clauses.append("severity = ?")
            params.append(sev)
        cat = (category or "").strip().lower()
        if cat and cat != "all":
            clauses.append("category = ?")
            params.append(cat)
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(cap)
        rows = self.db.fetchall(
            f"""
            SELECT proposal_id, fingerprint, category, severity, title, file_path, line_number,
                   metric_summary, evidence_json, rationale_vi, unified_diff_draft, verify_command,
                   status, occurrences, scan_id, first_seen_at, last_seen_at, updated_at
            FROM code_improvement_proposals
            {where_sql}
            ORDER BY
                CASE severity WHEN 'P0' THEN 0 WHEN 'P1' THEN 1 ELSE 2 END ASC,
                last_seen_at DESC,
                proposal_id ASC
            LIMIT ?
            """,
            tuple(params),
        )
        return [self._row_to_code_proposal(r) for r in rows]

    def get_code_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        pid = (proposal_id or "").strip().upper()
        if not pid:
            return None
        row = self.db.fetchone(
            """
            SELECT proposal_id, fingerprint, category, severity, title, file_path, line_number,
                   metric_summary, evidence_json, rationale_vi, unified_diff_draft, verify_command,
                   status, occurrences, scan_id, first_seen_at, last_seen_at, updated_at
            FROM code_improvement_proposals
            WHERE proposal_id = ?
            """,
            (pid,),
        )
        return self._row_to_code_proposal(row) if row is not None else None

    def update_code_proposal_status(self, proposal_id: str, status: str) -> dict[str, Any] | None:
        """Cập nhật cờ trạng thái (`open | accepted | dismissed | deferred`) trong DB — 0 ghi tệp mã nguồn."""
        st = (status or "").strip().lower()
        if st not in ("open", "accepted", "dismissed", "deferred"):
            raise ValueError(
                f"Trạng thái không hợp lệ '{status}'. Chỉ chấp nhận: open, accepted, dismissed, deferred."
            )
        pid = (proposal_id or "").strip().upper()
        existing = self.get_code_proposal(pid)
        if existing is None:
            return None
        now_iso = datetime.now().isoformat(timespec="seconds")
        self.db.execute(
            "UPDATE code_improvement_proposals SET status = ?, updated_at = ? WHERE proposal_id = ?",
            (st, now_iso, pid),
        )
        existing["status"] = st
        existing["updated_at"] = now_iso
        return existing

    def count_code_proposals_by_status(self) -> dict[str, int]:
        rows = self.db.fetchall(
            "SELECT status, COUNT(*) FROM code_improvement_proposals GROUP BY status"
        )
        counts = {"open": 0, "accepted": 0, "dismissed": 0, "deferred": 0, "total": 0}
        for st, cnt in rows:
            k = str(st or "").lower()
            n = int(cnt or 0)
            if k in counts:
                counts[k] = n
            elif k:
                counts[k] = counts.get(k, 0) + n
            counts["total"] += n
        return counts

    # ------------------------------------------------------------------
    # 6. Automatic Long-Term Housekeeping & Cron Catch-Up Helpers
    # ------------------------------------------------------------------

    def get_last_cron_run_at(self) -> str:
        """Trả về mốc ISO gần nhất mà chu kỳ cron nền (`cron_*`) đã chạy (phục vụ catch-up khi mở laptop)."""
        row = self.db.fetchone(
            """
            SELECT MAX(created_at)
            FROM learning_audit_reports
            WHERE trigger_source LIKE 'cron_%'
            """
        )
        if row and row[0]:
            return str(row[0])
        return ""

    def prune_old_records(
        self,
        *,
        snapshot_retention_days: int = 90,
        audit_retention_days: int = 180,
        staging_archive_days: int = 60,
        dry_run: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Tỉa bản ghi lịch sử quá hạn trong DB mà vẫn bảo toàn dữ liệu hiện hành & quyết định người dùng.

        - `skill_metrics_snapshots`: xóa bản ghi cũ hơn `snapshot_retention_days`, luôn giữ bản mới nhất mỗi `skill_id`.
        - `learning_audit_reports`: xóa bản ghi cũ hơn `audit_retention_days`, luôn giữ 10 báo cáo gần nhất.
        - `knowledge_staging_buffer`: chỉ xóa bản ghi `status IN ('expired', 'rejected')` cũ hơn `staging_archive_days`
          (KHÔNG bao giờ chạm `pending` hoặc `approved`).
        - KHÔNG xóa `code_improvement_proposals` (giữ cờ `dismissed` để `SK-20` không nhắc lại).
        """
        ref = now or datetime.now()
        snap_cut = (ref - timedelta(days=max(7, int(snapshot_retention_days)))).isoformat(timespec="seconds")
        audit_cut = (ref - timedelta(days=max(14, int(audit_retention_days)))).isoformat(timespec="seconds")
        stg_cut = (ref - timedelta(days=max(7, int(staging_archive_days)))).isoformat(timespec="seconds")

        # 1. skill_metrics_snapshots (bảo vệ snapshot mới nhất của từng skill_id)
        snap_rows = self.db.fetchall(
            """
            SELECT snapshot_id
            FROM skill_metrics_snapshots
            WHERE created_at < ?
              AND snapshot_id NOT IN (
                  SELECT s1.snapshot_id
                  FROM skill_metrics_snapshots s1
                  WHERE s1.created_at = (
                      SELECT MAX(s2.created_at)
                      FROM skill_metrics_snapshots s2
                      WHERE s2.skill_id = s1.skill_id
                  )
              )
            """,
            (snap_cut,),
        )
        snap_cnt = len(snap_rows)
        if snap_cnt > 0 and not dry_run:
            for (sid_row,) in snap_rows:
                self.db.execute("DELETE FROM skill_metrics_snapshots WHERE snapshot_id = ?", (str(sid_row),))

        # 2. learning_audit_reports (luôn giữ tối thiểu 10 báo cáo gần nhất)
        audit_rows = self.db.fetchall(
            """
            SELECT report_id
            FROM learning_audit_reports
            WHERE created_at < ?
              AND report_id NOT IN (
                  SELECT report_id
                  FROM learning_audit_reports
                  ORDER BY created_at DESC
                  LIMIT 10
              )
            """,
            (audit_cut,),
        )
        audit_cnt = len(audit_rows)
        if audit_cnt > 0 and not dry_run:
            for (rid_row,) in audit_rows:
                self.db.execute("DELETE FROM learning_audit_reports WHERE report_id = ?", (str(rid_row),))

        # 3. knowledge_staging_buffer (chỉ expired/rejected cũ — nếu bảng đã được khởi tạo)
        stg_cnt = 0
        try:
            stg_rows = self.db.fetchall(
                """
                SELECT candidate_id
                FROM knowledge_staging_buffer
                WHERE status IN ('expired', 'rejected')
                  AND expires_at < ?
                """,
                (stg_cut,),
            )
            stg_cnt = len(stg_rows)
            if stg_cnt > 0 and not dry_run:
                self.db.execute(
                    """
                    DELETE FROM knowledge_staging_buffer
                    WHERE status IN ('expired', 'rejected')
                      AND expires_at < ?
                    """,
                    (stg_cut,),
                )
        except Exception as exc:
            # Bảng staging chưa tạo trên DB trống mới tinh
            stg_cnt = 0
            _ = exc

        return {
            "dry_run": bool(dry_run),
            "skill_metrics_snapshots_pruned": snap_cnt,
            "learning_audit_reports_pruned": audit_cnt,
            "staging_archive_pruned": stg_cnt,
            "total_rows_pruned": snap_cnt + audit_cnt + stg_cnt,
        }


_DEFAULT_LEARNING_STORE: LearningGovernanceStore | None = None


def get_learning_store() -> LearningGovernanceStore:
    global _DEFAULT_LEARNING_STORE
    if _DEFAULT_LEARNING_STORE is None:
        _DEFAULT_LEARNING_STORE = LearningGovernanceStore()
    return _DEFAULT_LEARNING_STORE
