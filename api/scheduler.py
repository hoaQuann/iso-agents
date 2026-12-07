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
    run_housekeeping: bool | None = None,
    send_notifications: bool = True,
    emit_trace: bool = True,
    trigger_source: str = "cron_daily_0830",
) -> dict[str, Any]:
    """Chạy 1 chu kỳ SK-18 -> Scorecard snapshot -> Housekeeping tự động -> dọn Staging 7 ngày -> nhắc 48h."""
    store = staging_store or get_staging_store()
    settings = get_settings()
    effective_run_governor = (
        settings.enable_auto_learning_governor if run_governor is None else bool(run_governor)
    )
    effective_run_housekeeping = (
        settings.enable_auto_housekeeping if run_housekeeping is None else bool(run_housekeeping)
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

    housekeeping_summary: dict[str, Any] | None = None
    if effective_run_housekeeping:
        try:
            from src.core.housekeeping import run_housekeeping as _run_hk

            hk = await asyncio.to_thread(
                _run_hk,
                db=store.db,
                dry_run=False,
                emit_trace=emit_trace,
                trigger_source=trigger_source,
                now=now,
            )
            housekeeping_summary = {
                "files_removed": hk["total_files_removed"],
                "dirs_removed": hk["total_dirs_removed"],
                "mb_freed": hk["total_mb_freed"],
                "db_rows_pruned": hk["total_db_rows_pruned"],
                "wal_checkpointed": bool((hk.get("wal_checkpoint") or {}).get("executed")),
                "latency_ms": hk["latency_ms"],
            }
            logger.info(
                "Cron Housekeeping [%s]: files=%s dirs=%s freed=%.2fMB db_rows=%s",
                trigger_source,
                hk["total_files_removed"],
                hk["total_dirs_removed"],
                hk["total_mb_freed"],
                hk["total_db_rows_pruned"],
            )
        except Exception as exc:
            logger.warning("Cron Housekeeping lỗi (bỏ qua không chặn digest): %s", exc)
            housekeeping_summary = {"error": str(exc)[:180]}

    secretary_summary: dict[str, Any] | None = None
    refresh_due_count = 0
    try:
        from src.core.settings import get_settings as _get_cfg

        if _get_cfg().enable_auto_secretary_report and effective_run_housekeeping:
            from src.agents.secretary_reporter_agent import generate_secretary_operations_report

            sec_rep = await asyncio.to_thread(
                generate_secretary_operations_report,
                db=store.db,
                window_days=30,
                write_files=True,
                emit_trace=emit_trace,
                now=now,
            )
            secretary_summary = {
                "report_date": sec_rep["report_date"],
                "first_pass_qa_rate_pct": sec_rep["kpi_1_2_quality"]["first_pass_qa_rate_pct"],
                "rag_total_chunks": sec_rep["kpi_4_rag_health"]["total_chunks"],
                "thin_buckets_count": sec_rep["kpi_4_rag_health"]["thin_buckets_count"],
                "proposals_open_total": sec_rep["kpi_5_evolution_tools"]["proposals_open_total"],
                "exported_files": sec_rep.get("exported_files") or {},
            }
    except Exception as exc:
        logger.warning("Cron Secretary report lỗi (bỏ qua không chặn digest): %s", exc)
        secretary_summary = {"error": str(exc)[:180]}

    autonomous_research_summary: dict[str, Any] | None = None
    try:
        from src.core.settings import get_settings as _get_ar_cfg

        _ar_cfg = _get_ar_cfg()
        if _ar_cfg.enable_auto_deep_research and effective_run_housekeeping and trigger_source.startswith("cron_"):
            from src.knowledge.autonomous_research_loop import run_daily_autonomous_research_cycle

            ar_res = await asyncio.to_thread(
                run_daily_autonomous_research_cycle,
                db=store.db,
                dry_run=False,
                use_open_search_api=True,
                run_due_refreshes=True,
                emit_trace=emit_trace,
                now=now,
            )
            autonomous_research_summary = {
                "status": ar_res.get("status"),
                "processed_count": int(ar_res.get("processed_count", 0)),
                "staged_count": int(ar_res.get("staged_count", 0)),
                "new_domains_queued": int(ar_res.get("new_domains_queued", 0)),
                "replenished_count": int(ar_res.get("replenished_count", 0)),
                "search_api_configured": bool(ar_res.get("search_api_configured", False)),
            }
    except Exception as exc:
        logger.warning("Cron Autonomous Deep Research lỗi (bỏ qua không chặn digest): %s", exc)
        autonomous_research_summary = {"error": str(exc)[:180]}

    try:
        from src.knowledge.deep_research_engine import scan_due_periodic_refreshes

        due_res = await asyncio.to_thread(scan_due_periodic_refreshes, db=store.db, now=now, limit=50)
        refresh_due_count = int(due_res.get("due_count", 0))
    except Exception as exc:
        logger.debug("Cron kiểm tra refresh-due Deep Research lỗi: %s", exc)

    notified = 0
    if send_notifications and gateway is not None and digest["expiring_soon_count"] > 0:
        notified = await gateway.notify_staging_digest(digest)
    return {
        "ran_at": (now or datetime.now()).isoformat(timespec="seconds"),
        "trigger_source": trigger_source,
        "total_pending": digest["total_pending"],
        "expiring_soon_count": digest["expiring_soon_count"],
        "newly_expired_count": digest["newly_expired_count"],
        "notifications_sent": notified,
        "notifications_enabled": bool(send_notifications),
        "governor_enabled": effective_run_governor,
        "housekeeping_enabled": effective_run_housekeeping,
        "governor_report": governor_summary,
        "scorecard_summary": scorecard_summary,
        "housekeeping_summary": housekeeping_summary,
        "secretary_summary": secretary_summary,
        "autonomous_research_summary": autonomous_research_summary,
        "deep_research_refresh_due": refresh_due_count,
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
        run_housekeeping: bool = True,
        catchup_on_boot: bool = True,
        catchup_delay_seconds: float = 15.0,
        send_gateway_notifications: bool = True,
    ) -> None:
        self.gateway = gateway
        self.digest_hour = max(0, min(23, int(digest_hour)))
        self.digest_minute = max(0, min(59, int(digest_minute)))
        self.warn_before_hours = warn_before_hours
        self.run_governor = bool(run_governor)
        self.run_vault_audit = bool(run_vault_audit)
        self.run_housekeeping = bool(run_housekeeping)
        self.catchup_on_boot = bool(catchup_on_boot)
        self.catchup_delay_seconds = max(0.0, float(catchup_delay_seconds))
        self.send_gateway_notifications = bool(send_gateway_notifications)
        self.last_run_report: dict[str, Any] | None = None
        self.last_catchup_check: dict[str, Any] | None = None
        self._task: asyncio.Task[Any] | None = None
        self._stop_event = asyncio.Event()

    def _seconds_until_next_run(self, now: datetime | None = None) -> float:
        cur = now or datetime.now()
        target = cur.replace(hour=self.digest_hour, minute=self.digest_minute, second=0, microsecond=0)
        if target <= cur:
            target = target + timedelta(days=1)
        return max(1.0, (target - cur).total_seconds())

    async def _maybe_run_startup_catchup(self) -> None:
        if not self.catchup_on_boot:
            return
        if self.catchup_delay_seconds > 0:
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.catchup_delay_seconds)
                return
            except asyncio.TimeoutError:
                logger.debug("Hết độ trễ khởi động %.1fs, bắt đầu kiểm tra catch-up cron.", self.catchup_delay_seconds)
        if self._stop_event.is_set():
            return
        try:
            from src.core.housekeeping import should_run_startup_catchup

            store = get_staging_store()
            check = await asyncio.to_thread(
                should_run_startup_catchup,
                store.db,
                digest_hour=self.digest_hour,
                digest_minute=self.digest_minute,
            )
            self.last_catchup_check = check
            if check.get("due"):
                logger.info(
                    "ProactiveCronEngine chạy bù sau khi bật máy (reason=%s, slot=%s, last=%s)",
                    check.get("reason"),
                    check.get("expected_slot"),
                    check.get("last_cron_run_at") or "none",
                )
                self.last_run_report = await run_daily_staging_digest_once(
                    gateway=self.gateway,
                    staging_store=store,
                    warn_before_hours=self.warn_before_hours,
                    run_governor=self.run_governor,
                    run_vault_audit=self.run_vault_audit,
                    run_housekeeping=self.run_housekeeping,
                    send_notifications=self.send_gateway_notifications,
                    trigger_source="cron_catchup_boot",
                )
        except Exception as exc:
            logger.warning("ProactiveCronEngine startup catch-up error: %s", exc)

    async def _loop(self) -> None:
        logger.info(
            "ProactiveCronEngine started (daily at %02d:%02d | sk18=%s | hk=%s | catchup=%s | telegram_reminders=%s)",
            self.digest_hour,
            self.digest_minute,
            self.run_governor,
            self.run_housekeeping,
            self.catchup_on_boot,
            self.send_gateway_notifications,
        )
        await self._maybe_run_startup_catchup()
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
                        run_housekeeping=self.run_housekeeping,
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
