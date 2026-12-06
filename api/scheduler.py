"""Proactive Cron Engine (Đề xuất 4 — Blueprint v3.0 Hybrid + SK-18 Auto-Governor).

Tác vụ nền siêu nhẹ chạy trong FastAPI lifespan (không yêu cầu daemon bên ngoài):
- Hằng ngày lúc 08:30 (cấu hình được qua `CRON_DIGEST_HOUR` / `CRON_DIGEST_MINUTE`):
  1. Chạy tự động cổng kiểm duyệt tự học **SK-18** (`ENABLE_AUTO_LEARNING_GOVERNOR=true`):
     tự từ chối ứng viên Knowledge Poisoning / Prompt Injection / Secret / PII / leo thang Frontmatter,
     kiểm định hồi quy AST + Sandbox `python_tool_vault`, lưu báo cáo `learning_audit_reports`
     & `HandoffMessage` về `boss_agent` (**KHÔNG** tự sửa `skills/*.md`).
  2. Tự động dọn các mục Staging quá hạn 7 ngày (`expire_overdue_items`).
  3. Quét các mục sạch còn lại sắp hết hạn `<= 48h` (cả `rag_fact` lẫn `skill_patch`).
  4. Đẩy bản tóm tắt kèm nút duyệt ký số HMAC về Messaging Gateway (Telegram) khi bật `send_notifications`.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any

from api.gateways.base_gateway import BaseMessagingGateway
from src.core.settings import get_settings
from src.knowledge.staging_memory import KnowledgeStagingStore, get_staging_store

logger = logging.getLogger("iso_agent.scheduler")


async def run_daily_staging_digest_once(
    *,
    gateway: BaseMessagingGateway | None = None,
    staging_store: KnowledgeStagingStore | None = None,
    warn_before_hours: int = 48,
    now: datetime | None = None,
    run_governor: bool | None = None,
    run_vault_audit: bool = True,
    run_scorecard: bool = True,
    send_notifications: bool = True,
    emit_trace: bool = True,
    trigger_source: str = "cron_daily_0830",
) -> dict[str, Any]:
    """Chạy 1 chu kỳ kiểm duyệt SK-18 -> dọn Staging 7 ngày -> quét 48h -> gửi thông báo Gateway (tùy chọn)."""
    store = staging_store or get_staging_store()
    effective_run_governor = (
        get_settings().enable_auto_learning_governor if run_governor is None else bool(run_governor)
    )

    governor_summary: dict[str, Any] | None = None
    if effective_run_governor:
        try:
            from src.agents.learning_governor_agent import run_learning_governor

            gov_rep = await asyncio.to_thread(
                run_learning_governor,
                trigger_source=trigger_source,
                auto_reject_blocked=True,
                allow_auto_apply_low_risk=False,
                run_vault_audit=run_vault_audit,
                enable_llm_brief=False,
                save_report=True,
                emit_trace=emit_trace,
                db=store.db,
                now=now,
            )
            governor_summary = {
                "report_id": gov_rep.report_id,
                "status": gov_rep.status,
                "governance_score": gov_rep.governance_score,
                "reviewed_count": gov_rep.reviewed_count,
                "auto_approved_count": gov_rep.auto_approved_count,
                "recommended_count": gov_rep.recommended_count,
                "deferred_count": gov_rep.deferred_count,
                "rejected_count": gov_rep.rejected_count,
                "poisoning_blocked_count": gov_rep.poisoning_blocked_count,
                "vault_ok": bool(gov_rep.python_audit.ok) if gov_rep.python_audit else None,
                "handoff_summary_vi": gov_rep.handoff_summary_vi,
                "handoff_to": (gov_rep.handoff_message or {}).get("to_agent", "boss_agent"),
            }
            logger.info(
                "Cron SK-18 [%s]: score=%s/100 reviewed=%s rejected=%s poisoning=%s recommended=%s",
                gov_rep.report_id,
                gov_rep.governance_score,
                gov_rep.reviewed_count,
                gov_rep.rejected_count,
                gov_rep.poisoning_blocked_count,
                gov_rep.recommended_count,
            )
        except Exception as exc:
            logger.warning("Cron SK-18 auto-governor error (tiếp tục dọn Staging): %s", exc)
            governor_summary = {"error": str(exc)[:200]}

    scorecard_summary: dict[str, Any] | None = None
    if run_scorecard:
        try:
            from src.agents.skill_evolution_engine import compute_skill_scorecards

            sc = await asyncio.to_thread(
                compute_skill_scorecards,
                db=store.db,
                save_snapshot=True,
                emit_trace=emit_trace,
                now=now,
            )
            scorecard_summary = {
                "total_skills": sc["total_skills"],
                "saved_snapshots_count": sc["saved_snapshots_count"],
                "global_first_pass_qa_rate": sc["global_first_pass_qa_rate"],
                "compaction_due_skills": sc["compaction_due_skills"],
            }
        except Exception as exc:
            logger.warning("Cron Skill Scorecard snapshot lỗi (bỏ qua không chặn digest): %s", exc)
            scorecard_summary = {"error": str(exc)[:180]}

    digest = store.build_weekly_digest(warn_before_hours=warn_before_hours, now=now)
    if governor_summary and "report_id" in governor_summary:
        digest["governor_summary"] = governor_summary

    notified = 0
    if send_notifications and gateway is not None and digest["expiring_soon_count"] > 0:
        notified = await gateway.notify_staging_digest(digest)
    return {
        "ran_at": (now or datetime.now()).isoformat(timespec="seconds"),
        "total_pending": digest["total_pending"],
        "expiring_soon_count": digest["expiring_soon_count"],
        "newly_expired_count": digest["newly_expired_count"],
        "notifications_sent": notified,
        "notifications_enabled": bool(send_notifications),
        "governor_enabled": effective_run_governor,
        "governor_report": governor_summary,
        "scorecard_summary": scorecard_summary,
    }


class ProactiveCronEngine:
    """Bộ lập lịch chủ động thuần asyncio cho FastAPI lifespan (nhẹ 0 MB dependency)."""

    def __init__(
        self,
        *,
        gateway: BaseMessagingGateway | None = None,
        digest_hour: int = 8,
        digest_minute: int = 30,
        warn_before_hours: int = 48,
        run_governor: bool = True,
        run_vault_audit: bool = True,
        send_gateway_notifications: bool = True,
    ) -> None:
        self.gateway = gateway
        self.digest_hour = max(0, min(23, int(digest_hour)))
        self.digest_minute = max(0, min(59, int(digest_minute)))
        self.warn_before_hours = warn_before_hours
        self.run_governor = bool(run_governor)
        self.run_vault_audit = bool(run_vault_audit)
        self.send_gateway_notifications = bool(send_gateway_notifications)
        self.last_run_report: dict[str, Any] | None = None
        self._task: asyncio.Task[Any] | None = None
        self._stop_event = asyncio.Event()

    def _seconds_until_next_run(self, now: datetime | None = None) -> float:
        cur = now or datetime.now()
        target = cur.replace(hour=self.digest_hour, minute=self.digest_minute, second=0, microsecond=0)
        if target <= cur:
            target = target + timedelta(days=1)
        return max(1.0, (target - cur).total_seconds())

    async def _loop(self) -> None:
        logger.info(
            "ProactiveCronEngine started (daily at %02d:%02d | sk18=%s | telegram_reminders=%s)",
            self.digest_hour,
            self.digest_minute,
            self.run_governor,
            self.send_gateway_notifications,
        )
        while not self._stop_event.is_set():
            wait_sec = self._seconds_until_next_run()
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=wait_sec)
                break
            except asyncio.TimeoutError:
                try:
                    self.last_run_report = await run_daily_staging_digest_once(
                        gateway=self.gateway,
                        warn_before_hours=self.warn_before_hours,
                        run_governor=self.run_governor,
                        run_vault_audit=self.run_vault_audit,
                        send_notifications=self.send_gateway_notifications,
                        trigger_source="cron_daily_0830",
                    )
                except Exception as exc:
                    logger.warning("Daily staging digest error: %s", exc)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
