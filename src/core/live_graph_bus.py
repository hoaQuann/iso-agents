"""Thread-safe Event Bus phát trạng thái Live Agent Topology theo thời gian thực cho LangGraph & FastAPI."""

from __future__ import annotations

import asyncio
from collections import OrderedDict, defaultdict, deque
from functools import wraps
import logging
import threading
import time
from typing import Any, AsyncGenerator, Callable, Deque, Dict, List, Optional, Tuple

logger = logging.getLogger("iso_agent.live_graph_bus")


class LiveGraphBus:
    """Event Bus thread-safe truyền trạng thái node/edge theo thời gian thực từ cả async lẫn sync thread."""

    def __init__(self, max_history: int = 150, max_tasks: int = 64) -> None:
        self._lock = threading.Lock()
        self._max_history = max(20, int(max_history))
        self._max_tasks = max(1, int(max_tasks))
        self._subscribers: Dict[str, List[Tuple[asyncio.AbstractEventLoop, asyncio.Queue[Dict[str, Any]]]]] = defaultdict(list)
        self._history: OrderedDict[str, Deque[Dict[str, Any]]] = OrderedDict()

    def emit_sync(
        self,
        task_id: str,
        node_id: str,
        status: str,
        *,
        view: str = "iso_pipeline",
        edge_from: Optional[str] = None,
        edge_to: Optional[str] = None,
        meta: Optional[Dict[str, Any]] = None,
    ) -> None:
        """Phát 1 sự kiện graph_update an toàn từ cả hàm `def` đồng bộ lẫn `async def`."""
        tid = str(task_id or "").strip()
        if not tid:
            return
        event: Dict[str, Any] = {
            "type": "graph_update",
            "ts": round(time.time(), 3),
            "task_id": tid,
            "view": view,
            "node_id": str(node_id or "").strip(),
            "status": str(status or "idle").strip(),
            "edge_from": edge_from,
            "edge_to": edge_to,
            "meta": dict(meta or {}),
        }

        with self._lock:
            buf = self._history.get(tid)
            if buf is None:
                buf = deque(maxlen=self._max_history)
                self._history[tid] = buf
            else:
                self._history.move_to_end(tid)
            buf.append(event)

            # Cắt LRU những task cũ không còn subscriber nào để tránh rò rỉ RAM dài hạn
            while len(self._history) > self._max_tasks:
                oldest_tid, _ = next(iter(self._history.items()))
                if oldest_tid == tid or self._subscribers.get(oldest_tid):
                    break
                self._history.pop(oldest_tid, None)

            targets = list(self._subscribers.get(tid, []))

        for loop, queue in targets:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(self._safe_put, queue, event)
            except RuntimeError as exc:
                logger.debug("Bỏ qua gửi event vì event loop đã đóng (%s): %s", tid, exc)

    @staticmethod
    def _safe_put(queue: asyncio.Queue[Dict[str, Any]], event: Dict[str, Any]) -> None:
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                logger.debug("LiveGraphBus queue đã rỗng khi xả bớt phần tử cũ.")
        queue.put_nowait(event)

    def get_snapshot(self, task_id: str) -> List[Dict[str, Any]]:
        """Trả danh sách sự kiện đã lưu cho REST fallback hoặc khi người dùng tải lại trang."""
        tid = str(task_id or "").strip()
        if not tid:
            return []
        with self._lock:
            return list(self._history.get(tid, []))

    def subscriber_count(self, task_id: str) -> int:
        with self._lock:
            return len(self._subscribers.get(str(task_id or "").strip(), []))

    async def subscribe(
        self,
        task_id: str,
        *,
        heartbeat_seconds: Optional[float] = None,
    ) -> AsyncGenerator[Optional[Dict[str, Any]], None]:
        tid = str(task_id or "").strip()
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[Dict[str, Any]] = asyncio.Queue(maxsize=250)
        entry = (loop, queue)

        with self._lock:
            past_events = list(self._history.get(tid, []))
            self._subscribers[tid].append(entry)

        try:
            for past in past_events:
                yield past
            while True:
                if heartbeat_seconds is not None and heartbeat_seconds > 0:
                    try:
                        yield await asyncio.wait_for(queue.get(), timeout=heartbeat_seconds)
                    except asyncio.TimeoutError:
                        yield None
                else:
                    yield await queue.get()
        finally:
            with self._lock:
                subs = self._subscribers.get(tid, [])
                if entry in subs:
                    subs.remove(entry)
                if not subs:
                    self._subscribers.pop(tid, None)


live_graph_bus = LiveGraphBus()


def trace_live_node(
    node_id: str,
    *,
    view: str = "iso_pipeline",
    edge_from: Optional[str] = None,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator bọc node LangGraph đồng bộ để tự phát sự kiện running -> done/error kèm elapsed_ms."""

    def _decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        @wraps(fn)
        def _wrapper(*args: Any, **kwargs: Any) -> Any:
            state = args[0] if args and isinstance(args[0], dict) else (kwargs.get("state") if isinstance(kwargs.get("state"), dict) else {})
            tid = str(state.get("task_id") or state.get("session_id") or "").strip()
            t0 = time.perf_counter()
            if tid:
                live_graph_bus.emit_sync(
                    tid,
                    node_id,
                    "running",
                    view=view,
                    edge_from=edge_from,
                    edge_to=node_id if edge_from else None,
                )
            try:
                out = fn(*args, **kwargs)
            except Exception as exc:
                if tid:
                    live_graph_bus.emit_sync(
                        tid,
                        node_id,
                        "error",
                        view=view,
                        meta={"elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1), "error": str(exc)[:180]},
                    )
                raise
            if tid:
                has_errors = isinstance(out, dict) and bool(out.get("validation_errors"))
                live_graph_bus.emit_sync(
                    tid,
                    node_id,
                    "error" if has_errors else "done",
                    view=view,
                    meta={"elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 1)},
                )
            return out

        return _wrapper

    return _decorator
