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
from datetime import datetime, timedelta
import logging
from pathlib import Path
import socket
from typing import Any
from weakref import WeakKeyDictionary

from api.gateways.base_gateway import BaseMessagingGateway
from src.core.housekeeping import (
    compute_cron_expected_slot,
    get_cron_slot_checkpoints,
    mark_cron_stage_checkpoint,
    should_run_startup_catchup,
)
from src.core.settings import get_settings
from src.core.tier_architecture import (
    DEFAULT_MUTEX_PATH,
    acquire_resource_mutex,
    release_resource_mutex,
)
from src.knowledge.staging_memory import KnowledgeStagingStore, get_staging_store

logger = logging.getLogger("iso_agent.scheduler")

_CRON_STAGE_ORDER: tuple[str, ...] = ("deep_research", "sk18", "digest", "secretary", "housekeeping")
_LOOP_DIGEST_LOCKS: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()


def _get_digest_run_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _LOOP_DIGEST_LOCKS.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _LOOP_DIGEST_LOCKS[loop] = lock
    return lock


def _resolve_mutex_path_for_db(db: Any) -> Path:
    """Dùng `.resource_mutex.json` cùng thư mục SQLite (`data/` ở production, `tmp_path/` trong test cô lập)."""
    if not getattr(db, "is_postgres", False):
        raw = str(getattr(db, "sqlite_path", "") or "")
        if raw and raw != ":memory:":
            return Path(raw).resolve().parent / ".resource_mutex.json"
    return DEFAULT_MUTEX_PATH


def _safe_mark_checkpoint(
    db: Any,
    *,
    enabled: bool,
    slot_date: str,
    stage: str,
    status: str,
    trigger_source: str,
    detail: str = "",
    now: datetime | None = None,
) -> None:
    if not enabled:
        return
    try:
        mark_cron_stage_checkpoint(
            db,
            slot_date=slot_date,
            stage=stage,
            status=status,
            trigger_source=trigger_source,
            detail=detail,
            now=now,
        )
    except Exception as exc:
        logger.debug("Không lưu được cron checkpoint (%s/%s=%s): %s", slot_date, stage, status, exc)


async def _notify_research_activity(
    gateway: BaseMessagingGateway,
    *,
    research_summary: dict[str, Any],
    governor_summary: dict[str, Any] | None,
    refresh_due_count: int,
) -> int:
    """Đẩy tóm tắt ngắn về Telegram khi Deep Research tạo mục staging mới hoặc xếp hàng domain mới."""
    staged = int(research_summary.get("staged_count", 0) or 0)
    new_domains = int(research_summary.get("new_domains_queued", 0) or 0)
    if staged <= 0 and new_domains <= 0:
        return 0
    processed = int(research_summary.get("processed_count", 0) or 0)
    lines = [
        "[TỔNG HỢP DEEP RESEARCH 08:30]",
        f"- Đã xử lý: {processed} câu hỏi · Staging mới: {staged} · Domain chờ duyệt mới: {new_domains}",
    ]
    if refresh_due_count > 0:
        lines.append(f"- Nguồn đến hạn rà soát định kỳ: {refresh_due_count}")
    if isinstance(governor_summary, dict) and "governance_score" in governor_summary:
        lines.append(
            f"- SK-18: {governor_summary.get('governance_score')}/100 · "
            f"từ chối {governor_summary.get('rejected_count', 0)} "
            f"(poisoning: {governor_summary.get('poisoning_blocked_count', 0)}) · "
            f"khuyến nghị duyệt {governor_summary.get('recommended_count', 0)}"
        )
    lines.append("Mở Tab 3 Web UI hoặc gửi `/digest` để duyệt nguồn/tri thức mới.")
    body = "\n".join(lines)

    sent = 0
    for uid in sorted(getattr(gateway.config, "allowed_user_ids", set()) or ()):
        try:
            if await gateway.send_text(str(uid), body):
                sent += 1
        except Exception as exc:
            logger.warning("Không gửi được tóm tắt Deep Research qua Telegram cho user %s: %s", uid, exc)
    return sent


async def run_daily_staging_digest_once(
    *,
    gateway: BaseMessagingGateway | None = None,
    staging_store: KnowledgeStagingStore | None = None,
    warn_before_hours: int = 48,
    now: datetime | None = None,
    run_deep_research: bool | None = None,
    run_governor: bool | None = None,
    run_vault_audit: bool = True,
    run_scorecard: bool = True,
    run_secretary: bool | None = None,
    run_housekeeping: bool | None = None,
    send_notifications: bool = True,
    emit_trace: bool = True,
    trigger_source: str = "cron_daily_0830",
    skip_completed_stages: bool = False,
    slot_date: str | None = None,
) -> dict[str, Any]:
    """Chạy 1 chu kỳ: Deep Research -> SK-18 -> Scorecard -> Digest (to_thread) -> Secretary -> Housekeeping."""
    async with _get_digest_run_lock():
        return await _execute_daily_digest_pipeline(
            gateway=gateway,
            staging_store=staging_store,
            warn_before_hours=warn_before_hours,
            now=now,
            run_deep_research=run_deep_research,
            run_governor=run_governor,
            run_vault_audit=run_vault_audit,
            run_scorecard=run_scorecard,
            run_secretary=run_secretary,
            run_housekeeping=run_housekeeping,
            send_notifications=send_notifications,
            emit_trace=emit_trace,
            trigger_source=trigger_source,
            skip_completed_stages=skip_completed_stages,
            slot_date=slot_date,
        )


async def _execute_daily_digest_pipeline(
    *,
    gateway: BaseMessagingGateway | None,
    staging_store: KnowledgeStagingStore | None,
    warn_before_hours: int,
    now: datetime | None,
    run_deep_research: bool | None,
    run_governor: bool | None,
    run_vault_audit: bool,
    run_scorecard: bool,
    run_secretary: bool | None,
    run_housekeeping: bool | None,
    send_notifications: bool,
    emit_trace: bool,
    trigger_source: str,
    skip_completed_stages: bool,
    slot_date: str | None,
) -> dict[str, Any]:
    store = staging_store or get_staging_store()
    settings = get_settings()
    ref_dt = now or datetime.now()
    is_cron_trigger = str(trigger_source or "").startswith("cron_")
    _, _, default_slot_date = compute_cron_expected_slot(
        digest_hour=settings.cron_digest_hour,
        digest_minute=settings.cron_digest_minute,
        now=ref_dt,
    )
    eff_slot_date = slot_date or default_slot_date
    mutex_path = _resolve_mutex_path_for_db(store.db)

    effective_run_governor = (
        settings.enable_auto_learning_governor if run_governor is None else bool(run_governor)
    )
    effective_run_housekeeping = (
        settings.enable_auto_housekeeping if run_housekeeping is None else bool(run_housekeeping)
    )
    effective_run_secretary = (
        settings.enable_auto_secretary_report if run_secretary is None else bool(run_secretary)
    )
    effective_run_deep_research = (
        (settings.enable_auto_deep_research and is_cron_trigger)
        if run_deep_research is None
        else bool(run_deep_research)
    )

    prior_checkpoints = (
        await asyncio.to_thread(get_cron_slot_checkpoints, store.db, eff_slot_date)
        if (skip_completed_stages and is_cron_trigger)
        else {}
    )
    skipped_stages: list[str] = []

    def _stage_already_done(stage: str) -> bool:
        info = prior_checkpoints.get(stage)
        return bool(info and info.get("status") in ("completed", "skipped"))

    # 1. Autonomous Deep Research (chạy TRƯỚC SK-18 & Digest để kiểm duyệt ngay ứng viên mới)
    autonomous_research_summary: dict[str, Any] | None = None
    if not effective_run_deep_research:
        await asyncio.to_thread(
            _safe_mark_checkpoint,
            store.db,
            enabled=is_cron_trigger,
            slot_date=eff_slot_date,
            stage="deep_research",
            status="skipped",
            trigger_source=trigger_source,
            detail="disabled",
            now=ref_dt,
        )
    elif _stage_already_done("deep_research"):
        skipped_stages.append("deep_research")
        autonomous_research_summary = {"status": "skipped_checkpoint", "processed_count": 0, "staged_count": 0, "new_domains_queued": 0, "replenished_count": 0}
    else:
        await asyncio.to_thread(
            _safe_mark_checkpoint,
            store.db,
            enabled=is_cron_trigger,
            slot_date=eff_slot_date,
            stage="deep_research",
            status="started",
            trigger_source=trigger_source,
            now=ref_dt,
        )
        dr_ttl = max(120, int(getattr(settings, "deep_research_max_run_seconds", 900) or 900))
        dr_locked, dr_lock_info = await asyncio.to_thread(
            acquire_resource_mutex, "playwright", ttl_secs=dr_ttl, mutex_path=mutex_path
        )
        if not dr_locked:
            reason = str(dr_lock_info.get("reason") or "Resource mutex đang bận.")
            logger.warning("Cron Autonomous Deep Research tạm hoãn do ResourceMutex: %s", reason)
            autonomous_research_summary = {
                "status": "deferred_resource_mutex",
                "reason": reason[:200],
                "processed_count": 0,
                "staged_count": 0,
                "new_domains_queued": 0,
                "replenished_count": 0,
            }
            await asyncio.to_thread(
                _safe_mark_checkpoint,
                store.db,
                enabled=is_cron_trigger,
                slot_date=eff_slot_date,
                stage="deep_research",
                status="failed",
                trigger_source=trigger_source,
                detail=reason[:200],
                now=ref_dt,
            )
        else:
            try:
                from src.knowledge.autonomous_research_loop import run_daily_autonomous_research_cycle

                dr_is_dry = bool(settings.dry_run)
                ar_res = await asyncio.to_thread(
                    run_daily_autonomous_research_cycle,
                    db=store.db,
                    dry_run=dr_is_dry,
                    use_open_search_api=not dr_is_dry,
                    run_due_refreshes=not dr_is_dry,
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
                await asyncio.to_thread(
                    _safe_mark_checkpoint,
                    store.db,
                    enabled=is_cron_trigger,
                    slot_date=eff_slot_date,
                    stage="deep_research",
                    status="completed",
                    trigger_source=trigger_source,
                    detail=f"status={ar_res.get('status')} staged={autonomous_research_summary['staged_count']}",
                    now=ref_dt,
                )
            except Exception as exc:
                logger.warning("Cron Autonomous Deep Research lỗi (tiếp tục SK-18 & digest): %s", exc)
                autonomous_research_summary = {"error": str(exc)[:180]}
                await asyncio.to_thread(
                    _safe_mark_checkpoint,
                    store.db,
                    enabled=is_cron_trigger,
                    slot_date=eff_slot_date,
                    stage="deep_research",
                    status="failed",
                    trigger_source=trigger_source,
                    detail=str(exc)[:180],
                    now=ref_dt,
                )
            finally:
                await asyncio.to_thread(release_resource_mutex, "playwright", mutex_path=mutex_path)

    # 2. SK-18 Auto-Learning Governor (kiểm duyệt ngay cả ứng viên vừa được Deep Research stage)
    governor_summary: dict[str, Any] | None = None
    if not effective_run_governor:
        await asyncio.to_thread(
            _safe_mark_checkpoint,
            store.db,
            enabled=is_cron_trigger,
            slot_date=eff_slot_date,
            stage="sk18",
            status="skipped",
            trigger_source=trigger_source,
            detail="disabled",
            now=ref_dt,
        )
    elif _stage_already_done("sk18"):
        skipped_stages.append("sk18")
        governor_summary = {"status": "skipped_checkpoint"}
    else:
        await asyncio.to_thread(
            _safe_mark_checkpoint,
            store.db,
            enabled=is_cron_trigger,
            slot_date=eff_slot_date,
            stage="sk18",
            status="started",
            trigger_source=trigger_source,
            now=ref_dt,
        )
        gov_locked, gov_lock_info = await asyncio.to_thread(
            acquire_resource_mutex, "ollama", ttl_secs=300, mutex_path=mutex_path
        )
        if not gov_locked:
            reason = str(gov_lock_info.get("reason") or "Resource mutex đang bận.")
            logger.warning("Cron SK-18 tạm hoãn do ResourceMutex: %s", reason)
            governor_summary = {"status": "deferred_resource_mutex", "reason": reason[:200]}
            await asyncio.to_thread(
                _safe_mark_checkpoint,
                store.db,
                enabled=is_cron_trigger,
                slot_date=eff_slot_date,
                stage="sk18",
                status="failed",
                trigger_source=trigger_source,
                detail=reason[:200],
                now=ref_dt,
            )
        else:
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
                await asyncio.to_thread(
                    _safe_mark_checkpoint,
                    store.db,
                    enabled=is_cron_trigger,
                    slot_date=eff_slot_date,
                    stage="sk18",
                    status="completed",
                    trigger_source=trigger_source,
                    detail=f"report={gov_rep.report_id}",
                    now=ref_dt,
                )
            except Exception as exc:
                logger.warning("Cron SK-18 auto-governor error (tiếp tục dọn Staging): %s", exc)
                governor_summary = {"error": str(exc)[:200]}
                await asyncio.to_thread(
                    _safe_mark_checkpoint,
                    store.db,
                    enabled=is_cron_trigger,
                    slot_date=eff_slot_date,
                    stage="sk18",
                    status="failed",
                    trigger_source=trigger_source,
                    detail=str(exc)[:180],
                    now=ref_dt,
                )
            finally:
                await asyncio.to_thread(release_resource_mutex, "ollama", mutex_path=mutex_path)

    # Scorecard snapshot (nhẹ, không chặn digest)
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

    # 3. Gom Digest Staging 7 ngày (bọc asyncio.to_thread để không chặn event loop!)
    digest = await asyncio.to_thread(
        store.build_weekly_digest,
        warn_before_hours=warn_before_hours,
        now=now,
    )
    if governor_summary and "report_id" in governor_summary:
        digest["governor_summary"] = governor_summary

    refresh_due_count = 0
    try:
        from src.knowledge.deep_research_engine import scan_due_periodic_refreshes

        due_res = await asyncio.to_thread(scan_due_periodic_refreshes, db=store.db, now=now, limit=50)
        refresh_due_count = int(due_res.get("due_count", 0))
    except Exception as exc:
        logger.debug("Cron kiểm tra refresh-due Deep Research lỗi: %s", exc)

    # 4. Secretary Reporter (Tầng 3 — phản ánh cả Deep Research & SK-18 vừa chạy)
    secretary_summary: dict[str, Any] | None = None
    if not effective_run_secretary:
        await asyncio.to_thread(
            _safe_mark_checkpoint,
            store.db,
            enabled=is_cron_trigger,
            slot_date=eff_slot_date,
            stage="secretary",
            status="skipped",
            trigger_source=trigger_source,
            detail="disabled",
            now=ref_dt,
        )
    elif _stage_already_done("secretary"):
        skipped_stages.append("secretary")
        secretary_summary = {"status": "skipped_checkpoint"}
    else:
        await asyncio.to_thread(
            _safe_mark_checkpoint,
            store.db,
            enabled=is_cron_trigger,
            slot_date=eff_slot_date,
            stage="secretary",
            status="started",
            trigger_source=trigger_source,
            now=ref_dt,
        )
        try:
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
            await asyncio.to_thread(
                _safe_mark_checkpoint,
                store.db,
                enabled=is_cron_trigger,
                slot_date=eff_slot_date,
                stage="secretary",
                status="completed",
                trigger_source=trigger_source,
                detail=f"report_date={sec_rep['report_date']}",
                now=ref_dt,
            )
        except Exception as exc:
            logger.warning("Cron Secretary report lỗi (bỏ qua không chặn housekeeping): %s", exc)
            secretary_summary = {"error": str(exc)[:180]}
            await asyncio.to_thread(
                _safe_mark_checkpoint,
                store.db,
                enabled=is_cron_trigger,
                slot_date=eff_slot_date,
                stage="secretary",
                status="failed",
                trigger_source=trigger_source,
                detail=str(exc)[:180],
                now=ref_dt,
            )

    # 5. Housekeeping & SQLite WAL Checkpoint (chạy cuối sau mọi ghi DB/báo cáo)
    housekeeping_summary: dict[str, Any] | None = None
    if not effective_run_housekeeping:
        await asyncio.to_thread(
            _safe_mark_checkpoint,
            store.db,
            enabled=is_cron_trigger,
            slot_date=eff_slot_date,
            stage="housekeeping",
            status="skipped",
            trigger_source=trigger_source,
            detail="disabled",
            now=ref_dt,
        )
    elif _stage_already_done("housekeeping"):
        skipped_stages.append("housekeeping")
        housekeeping_summary = {"status": "skipped_checkpoint"}
    else:
        await asyncio.to_thread(
            _safe_mark_checkpoint,
            store.db,
            enabled=is_cron_trigger,
            slot_date=eff_slot_date,
            stage="housekeeping",
            status="started",
            trigger_source=trigger_source,
            now=ref_dt,
        )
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
            await asyncio.to_thread(
                _safe_mark_checkpoint,
                store.db,
                enabled=is_cron_trigger,
                slot_date=eff_slot_date,
                stage="housekeeping",
                status="completed",
                trigger_source=trigger_source,
                detail=f"freed_mb={hk['total_mb_freed']}",
                now=ref_dt,
            )
        except Exception as exc:
            logger.warning("Cron Housekeeping lỗi (bỏ qua không chặn digest): %s", exc)
            housekeeping_summary = {"error": str(exc)[:180]}
            await asyncio.to_thread(
                _safe_mark_checkpoint,
                store.db,
                enabled=is_cron_trigger,
                slot_date=eff_slot_date,
                stage="housekeeping",
                status="failed",
                trigger_source=trigger_source,
                detail=str(exc)[:180],
                now=ref_dt,
            )

    # 6. Thông báo Telegram: nhắc mục sắp hết hạn <= 48h VÀ báo ngay khi có staging/domain mới từ Deep Research
    notified = 0
    research_notified = 0
    if send_notifications and gateway is not None:
        if digest["expiring_soon_count"] > 0:
            notified += await gateway.notify_staging_digest(digest)
        if isinstance(autonomous_research_summary, dict):
            research_notified = await _notify_research_activity(
                gateway,
                research_summary=autonomous_research_summary,
                governor_summary=governor_summary,
                refresh_due_count=refresh_due_count,
            )
            notified += research_notified

    return {
        "ran_at": ref_dt.isoformat(timespec="seconds"),
        "slot_date": eff_slot_date,
        "stage_order": list(_CRON_STAGE_ORDER),
        "skipped_stages": skipped_stages,
        "trigger_source": trigger_source,
        "total_pending": digest["total_pending"],
        "expiring_soon_count": digest["expiring_soon_count"],
        "newly_expired_count": digest["newly_expired_count"],
        "notifications_sent": notified,
        "research_notifications_sent": research_notified,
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

    def _next_run_datetime(self, now: datetime | None = None) -> datetime:
        cur = now or datetime.now()
        target = cur.replace(hour=self.digest_hour, minute=self.digest_minute, second=0, microsecond=0)
        if target <= cur:
            target = target + timedelta(days=1)
        return target

    def _seconds_until_next_run(self, now: datetime | None = None) -> float:
        cur = now or datetime.now()
        target = self._next_run_datetime(cur)
        return max(1.0, (target - cur).total_seconds())

    @staticmethod
    def _probe_tcp_reachable(host: str = "1.1.1.1", port: int = 443, timeout: float = 2.0) -> bool:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                return True
        except OSError:
            return False

    async def _wait_for_network_ready(self, max_wait_seconds: float = 25.0) -> bool:
        """Đợi nhẹ kết nối mạng ổn định sau boot/sleep (chỉ khi không dry_run và có delay khởi động)."""
        deadline = datetime.now() + timedelta(seconds=max(0.0, float(max_wait_seconds)))
        while not self._stop_event.is_set():
            ok = await asyncio.to_thread(self._probe_tcp_reachable)
            if ok:
                return True
            remaining = (deadline - datetime.now()).total_seconds()
            if remaining <= 0:
                logger.debug("Hết %.0fs chờ mạng sau khởi động — tiếp tục chạy catch-up.", max_wait_seconds)
                return False
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=min(5.0, remaining))
                return False
            except asyncio.TimeoutError:
                continue
        return False

    async def _maybe_run_startup_catchup(self) -> None:
        if not self.catchup_on_boot:
            return
        if self.catchup_delay_seconds > 0:
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.catchup_delay_seconds)
                return
            except asyncio.TimeoutError:
                logger.debug("Hết độ trễ khởi động %.1fs, bắt đầu kiểm tra catch-up cron.", self.catchup_delay_seconds)
            if not get_settings().effective_dry_run:
                await self._wait_for_network_ready(max_wait_seconds=25.0)
        if self._stop_event.is_set():
            return
        try:
            store = get_staging_store()
            cfg = get_settings()
            req_stages: list[str] = []
            if cfg.enable_auto_deep_research:
                req_stages.append("deep_research")
            if self.run_governor:
                req_stages.append("sk18")
            if cfg.enable_auto_secretary_report:
                req_stages.append("secretary")
            if self.run_housekeeping:
                req_stages.append("housekeeping")

            check = await asyncio.to_thread(
                should_run_startup_catchup,
                store.db,
                digest_hour=self.digest_hour,
                digest_minute=self.digest_minute,
                required_stages=req_stages,
            )
            self.last_catchup_check = check
            if check.get("due"):
                logger.info(
                    "ProactiveCronEngine chạy bù sau khi bật máy (reason=%s, slot=%s, pending=%s, last=%s)",
                    check.get("reason"),
                    check.get("expected_slot"),
                    check.get("pending_stages"),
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
                    skip_completed_stages=True,
                    slot_date=str(check.get("slot_date") or "") or None,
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
        next_target = self._next_run_datetime()
        while not self._stop_event.is_set():
            now_dt = datetime.now()
            if now_dt >= next_target:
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
                next_target = self._next_run_datetime()
                continue

            # Tick tối đa 60s để so trực tiếp datetime.now(), tránh lệch đồng hồ khi Windows Sleep/Hibernate
            tick_sec = min(60.0, max(1.0, (next_target - now_dt).total_seconds()))
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=tick_sec)
                break
            except asyncio.TimeoutError:
                continue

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
