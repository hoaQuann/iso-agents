"""Proactive Cron Engine (Đề xuất 4 — Blueprint v3.0 Hybrid).

Tác vụ nền siêu nhẹ chạy trong FastAPI lifespan (không yêu cầu daemon bên ngoài):
- Hằng ngày lúc 08:30 (cấu hình được qua `CRON_DIGEST_HOUR` / `CRON_DIGEST_MINUTE`):
  1. Tự động dọn các mục Staging quá hạn 7 ngày (`expire_overdue_items`).
  2. Quét các mục sắp hết hạn `<= 48h` (cả `rag_fact` lẫn `skill_patch`).
  3. Đẩy bản tóm tắt kèm nút duyệt ký số HMAC về Messaging Gateway (Telegram) nếu Gateway đang bật.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any

from api.gateways.base_gateway import BaseMessagingGateway
from src.knowledge.staging_memory import KnowledgeStagingStore, get_staging_store

logger = logging.getLogger("iso_agent.scheduler")


async def run_daily_staging_digest_once(
    *,
    gateway: BaseMessagingGateway | None = None,
    staging_store: KnowledgeStagingStore | None = None,
    warn_before_hours: int = 48,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Chạy 1 chu kỳ quét Staging 48h + dọn mục quá 7 ngày + gửi thông báo Gateway (dùng cho Cron, API và unit test)."""
    store = staging_store or get_staging_store()
    digest = store.build_weekly_digest(warn_before_hours=warn_before_hours, now=now)
    notified = 0
    if gateway is not None and digest["expiring_soon_count"] > 0:
        notified = await gateway.notify_staging_digest(digest)
    return {
        "ran_at": (now or datetime.now()).isoformat(timespec="seconds"),
        "total_pending": digest["total_pending"],
        "expiring_soon_count": digest["expiring_soon_count"],
        "newly_expired_count": digest["newly_expired_count"],
        "notifications_sent": notified,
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
    ) -> None:
        self.gateway = gateway
        self.digest_hour = max(0, min(23, int(digest_hour)))
        self.digest_minute = max(0, min(59, int(digest_minute)))
        self.warn_before_hours = warn_before_hours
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
        logger.info("ProactiveCronEngine started (daily digest at %02d:%02d)", self.digest_hour, self.digest_minute)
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
