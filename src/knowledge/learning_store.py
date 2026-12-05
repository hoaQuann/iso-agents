"""Kho lưu trữ hạ tầng cho Vòng Lặp Tự Học Có Kiểm Duyệt (SK-18 Learning Governor).

Hai bảng nhẹ trên `DualDatabaseAdapter` (tương thích cả SQLite WAL cục bộ & PostgreSQL Cloud):
1. `template_slot_maps`: Bộ nhớ ánh xạ slot `.docx` mẫu theo `template_sha256`
   (tự học từ lượt `template_clone_llm` thành công hoặc từ `edit_delta` của người dùng,
   giúp lượt khách hàng kế tiếp và chế độ fallback `429` vẫn điền đúng 100% ô trống/tiêu đề).
2. `learning_audit_reports`: Sổ cái kiểm toán minh bạch mọi phiên kiểm duyệt của `SK-18`
   gửi báo cáo lên Agent Mẹ (`boss_agent` / `HandoffMessage`).
"""

from __future__ import annotations

from datetime import datetime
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


_DEFAULT_LEARNING_STORE: LearningGovernanceStore | None = None


def get_learning_store() -> LearningGovernanceStore:
    global _DEFAULT_LEARNING_STORE
    if _DEFAULT_LEARNING_STORE is None:
        _DEFAULT_LEARNING_STORE = LearningGovernanceStore()
    return _DEFAULT_LEARNING_STORE
