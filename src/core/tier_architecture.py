"""Chuẩn hóa Kiến trúc Vận hành 3 Tầng (R3) & Khóa Tài nguyên Loại trừ `Playwright` vs `Ollama`.

Ánh xạ đầy đủ 17 agent modules (`16` hiện có + `secretary_reporter_agent`):
- **Tầng 1 — Thủ thư (`tier_1_librarian`):** Độc quyền ghi vào `rag_chunks` / `rag_chunks_fts`; cấp phát
  tri thức read-only qua hợp đồng `KnowledgeQuery` -> `KnowledgePacket`.
- **Tầng 2 — Lớp Chuyên gia & Trưởng phòng QA (`tier_2_expert_horizontal`, `tier_2_expert_vertical`,
  `tier_2_qa_director`):** Soạn thảo theo khung `configs/field_applicability.yaml` (9 `document_types`),
  kiểm duyệt 2 cấp (`Blocking Gates` tối đa 3 vòng -> `escalate_hitl` vs `Non-Blocking Gates`).
- **Tầng 3 — Thư ký (`tier_3_secretary`):** Chỉ đọc traces/DB/eval; xuất báo cáo & biểu đồ vào `outputs/reports/`.
- **ResourceMutex (`data/.resource_mutex.json`):** Khóa loại trừ lẫn nhau xuyên tiến trình (Python <-> Node sidecar)
  để `Playwright` (`~900 MB` RAM) không chạy đồng thời với `Ollama` local (`~5,400 MB` RAM / `3,600 MB` VRAM)
  trên laptop cá nhân ~16 GB RAM.
"""

from __future__ import annotations

from contextlib import contextmanager
import ctypes
from datetime import datetime
import json
import logging
import os
from pathlib import Path
import threading
import time
from typing import Any, Iterator, Literal
from uuid import uuid4

from pydantic import BaseModel, Field

from src.core.settings import PROJECT_ROOT, load_yaml_config
from src.knowledge.web_staging_bridge import VALID_RAG_BUCKETS

logger = logging.getLogger("iso_agent.tier_architecture")

TierId = Literal[
    "tier_1_librarian",
    "tier_2_expert_horizontal",
    "tier_2_expert_vertical",
    "tier_2_qa_director",
    "tier_3_secretary",
]

MAX_QA_BLOCKING_ROUNDS = 3
DEFAULT_MUTEX_PATH = PROJECT_ROOT / "data" / ".resource_mutex.json"

# Bản đồ đầy đủ 17 agent modules -> 3 tầng trách nhiệm (khớp R3 Section 3.1)
AGENT_TIER_REGISTRY: tuple[dict[str, Any], ...] = (
    # Tầng 1 — Thủ thư (độc quyền ghi RAG)
    {"module": "drive_router_agent.py", "agent_id": "drive_router_agent", "skills": ["SK-04"], "tier": "tier_1_librarian", "can_write_rag": True, "role_vi": "Định tuyến Drive & cấp phát template"},
    {"module": "drive_markdown_agent.py", "agent_id": "drive_markdown_agent", "skills": ["SK-13"], "tier": "tier_1_librarian", "can_write_rag": True, "role_vi": "Chuyển đổi tài liệu sang Markdown NFC"},
    {"module": "llm_modality_router_agent.py", "agent_id": "llm_modality_router_agent", "skills": ["SK-14"], "tier": "tier_1_librarian", "can_write_rag": True, "role_vi": "Phân luồng OCR / PDF scan"},
    # Tầng 2 — Chuyên gia Ngang
    {"module": "intake_agent.py", "agent_id": "intake_agent", "skills": ["SK-01"], "tier": "tier_2_expert_horizontal", "can_write_rag": False, "role_vi": "Tiếp nhận & chuẩn hóa CompanyProfile / OrgTree"},
    {"module": "boss_agent.py", "agent_id": "boss_agent", "skills": ["SK-03"], "tier": "tier_2_expert_horizontal", "can_write_rag": False, "role_vi": "Điều phối Hub, lập Master Plan HLS & HITL #1"},
    {"module": "sub_agent_runner.py", "agent_id": "sub_agent_runner", "skills": ["SK-02"], "tier": "tier_2_expert_horizontal", "can_write_rag": False, "role_vi": "Nghiên cứu song song có ranh giới (Read-Only)"},
    {"module": "formatter_agent.py", "agent_id": "formatter_agent", "skills": ["SK-09"], "tier": "tier_2_expert_horizontal", "can_write_rag": False, "role_vi": "Chuẩn hóa DOCX TCVN 6909:2001"},
    {"module": "chat_memory_agent.py", "agent_id": "chat_memory_agent", "skills": ["SK-11", "SK-16"], "tier": "tier_2_expert_horizontal", "can_write_rag": False, "role_vi": "Trợ lý hội thoại ngang (13 chat tools)"},
    # Tầng 2 — 4 Chuyên gia Dọc (`SPECIALIST_SKILL_MAP`)
    {"module": "specialist_agents.py", "agent_id": "specialist_agents", "skills": ["SK-05", "SK-06", "SK-07", "SK-08"], "tier": "tier_2_expert_vertical", "can_write_rag": False, "role_vi": "4 chuyên gia dọc (ISO, NSCL, Pháp chế/Hợp quy, Đào tạo)"},
    # Tầng 2 — Trưởng phòng QA
    {"module": "qa_critic_agent.py", "agent_id": "qa_critic_agent", "skills": ["SK-10"], "tier": "tier_2_qa_director", "can_write_rag": False, "role_vi": "Kiểm duyệt 3 tầng + Semantic + Cổng Chặn"},
    {"module": "coherence_reviewer_agent.py", "agent_id": "coherence_reviewer_agent", "skills": ["SK-17"], "tier": "tier_2_qa_director", "can_write_rag": False, "role_vi": "Kiểm tra đồng bộ toàn hệ thống & RAG Eval"},
    {"module": "learning_governor_agent.py", "agent_id": "learning_governor_agent", "skills": ["SK-18"], "tier": "tier_2_qa_director", "can_write_rag": False, "role_vi": "Cổng an toàn Injection/Secret/PII & SHA-256"},
    {"module": "skill_reflector.py", "agent_id": "skill_reflector", "skills": ["SK-15"], "tier": "tier_2_qa_director", "can_write_rag": False, "role_vi": "Phản tư cụm lỗi -> skill_patch (Non-Blocking)"},
    {"module": "skill_evolution_engine.py", "agent_id": "skill_evolution_engine", "skills": ["SK-15"], "tier": "tier_2_qa_director", "can_write_rag": False, "role_vi": "Scorecard, Shadow A/B & Skill Compaction"},
    {"module": "python_tool_optimizer_agent.py", "agent_id": "python_tool_optimizer_agent", "skills": ["SK-19"], "tier": "tier_2_qa_director", "can_write_rag": False, "role_vi": "Tối ưu/tự sửa Challenger-Champion Python Tool"},
    {"module": "code_advisor_agent.py", "agent_id": "code_advisor_agent", "skills": ["SK-20"], "tier": "tier_2_qa_director", "can_write_rag": False, "role_vi": "Cố vấn sức khỏe mã nguồn (Read-Only)"},
    {"module": "intent_dispatcher_agent.py", "agent_id": "intent_dispatcher_agent", "skills": ["SK-25"], "tier": "tier_2_expert_horizontal", "can_write_rag": False, "role_vi": "Điều phối đầu vào, khoanh vùng 3 lớp & phân rã task đa Agent"},
    # Tầng 3 — Thư ký
    {"module": "secretary_reporter_agent.py", "agent_id": "secretary_reporter_agent", "skills": [], "tier": "tier_3_secretary", "can_write_rag": False, "role_vi": "Tổng hợp 6 nhóm KPI, xuất .md/.json/.csv & biểu đồ"},
)

LIBRARIAN_RAG_WRITE_CALLERS: frozenset[str] = frozenset(
    {
        "librarian",
        "tier_1_librarian",
        "drive_router_agent",
        "drive_markdown_agent",
        "llm_modality_router_agent",
        "ingestion",
        "staging_approve",
        "web_staging_bridge",
        "deep_research_engine",
        "admin_api",
    }
)

RAM_BUDGET_PROFILES: dict[str, dict[str, Any]] = {
    "http_first_with_ollama": {
        "mode": "HTTP-first + Ollama local",
        "total_ram_cap_mb": 16384,
        "peak_ram_mb": 15150,
        "peak_vram_mb": 4000,
        "headroom_mb": 1234,
        "components_mb": {
            "windows_os": 4200,
            "ollama_local": 5400,
            "fastapi_backend": 700,
            "crawler_http_first": 250,
            "python_sandbox_preview": 600,
            "desktop_ide_headroom": 4000,
        },
    },
    "playwright_exclusive": {
        "mode": "Playwright headless (tạm dừng Ollama local)",
        "total_ram_cap_mb": 16384,
        "peak_ram_mb": 10400,
        "peak_vram_mb": 400,
        "headroom_mb": 5984,
        "components_mb": {
            "windows_os": 4200,
            "fastapi_backend": 700,
            "crawler_playwright_max2": 900,
            "python_sandbox_preview": 600,
            "desktop_ide_headroom": 4000,
        },
    },
}


def assert_librarian_rag_write_access(caller_agent: str) -> None:
    """Ràng buộc độc quyền ghi `rag_chunks`: chỉ Tầng 1 (Thủ thư) mới có quyền ghi."""
    norm = str(caller_agent or "").strip().lower()
    if norm not in LIBRARIAN_RAG_WRITE_CALLERS:
        raise PermissionError(
            f"Agent '{caller_agent}' không thuộc Tầng 1 Thủ thư — cấm ghi trực tiếp vào `rag_chunks` (chỉ đọc qua KnowledgePacket)."
        )


# ==============================================================================
# HỢP ĐỒNG CẤP PHÁT TRI THỨC TẦNG 1 -> TẦNG 2 (READ-ONLY)
# ==============================================================================
class KnowledgeQuery(BaseModel):
    query_id: str = Field(default_factory=lambda: f"kq_{uuid4().hex[:8]}")
    requester_agent: str = Field(..., min_length=1, max_length=80)
    query_text: str = Field(..., min_length=2, max_length=2000)
    buckets: list[str] = Field(default_factory=list)
    top_k: int = Field(default=5, ge=1, le=20)
    require_in_force: bool = True


class KnowledgePacketItem(BaseModel):
    chunk_id: str
    bucket: str
    source_file: str
    doc_code: str = ""
    effective_status: str = "in_force"
    provenance_url: str = ""
    confidence: float = 0.0
    content_excerpt: str = ""


class KnowledgePacket(BaseModel):
    query_id: str
    requester_agent: str
    buckets_searched: list[str]
    require_in_force: bool
    read_only: bool = True
    packet_items: list[KnowledgePacketItem] = Field(default_factory=list)
    filtered_out_superseded: int = 0


class LibrarianGateway:
    """Cổng cấp phát tri thức chỉ-đọc của Tầng 1 (Thủ thư) cho các agent Tầng 2."""

    def __init__(self, rag: Any | None = None) -> None:
        self._rag = rag

    def _get_rag(self) -> Any:
        if self._rag is None:
            from src.knowledge.rag_pipeline import PartitionedAgenticRAG

            self._rag = PartitionedAgenticRAG()
        return self._rag

    def query(self, kq: KnowledgeQuery) -> KnowledgePacket:
        target_buckets = [b for b in kq.buckets if b in VALID_RAG_BUCKETS] or list(VALID_RAG_BUCKETS)
        rag = self._get_rag()
        raw_hits = rag.multi_bucket_search(
            query=kq.query_text,
            buckets=target_buckets,
            top_k_per_bucket=kq.top_k,
        )

        scored_items: list[tuple[float, int, KnowledgePacketItem]] = []
        filtered_superseded = 0
        for idx, h in enumerate(raw_hits or []):
            meta = h.get("metadata") if isinstance(h, dict) else getattr(h, "metadata", {}) or {}
            if not isinstance(meta, dict):
                meta = {}
            eff_status = str(meta.get("effective_status") or "in_force").lower()
            if kq.require_in_force and eff_status == "superseded":
                filtered_superseded += 1
                continue
            chunk_id = str((h.get("chunk_id") or "") if isinstance(h, dict) else (getattr(h, "chunk_id", "") or ""))
            bucket = str(
                (h.get("bucket") or h.get("bucket_id") or "")
                if isinstance(h, dict)
                else (getattr(h, "bucket", None) or getattr(h, "bucket_id", "") or "")
            )
            source_file = str((h.get("source_file") or "") if isinstance(h, dict) else (getattr(h, "source_file", "") or ""))
            score = float((h.get("score") or 0.0) if isinstance(h, dict) else (getattr(h, "score", 0.0) or 0.0))
            content = str((h.get("content") or "") if isinstance(h, dict) else (getattr(h, "content", "") or ""))
            scored_items.append(
                (
                    score,
                    idx,
                    KnowledgePacketItem(
                        chunk_id=chunk_id,
                        bucket=bucket,
                        source_file=source_file,
                        doc_code=str(meta.get("doc_code") or ""),
                        effective_status=eff_status,
                        provenance_url=str(meta.get("provenance_url") or meta.get("url") or ""),
                        confidence=round(max(0.0, min(1.0, score)), 4),
                        content_excerpt=content[:900],
                    ),
                )
            )

        scored_items.sort(key=lambda entry: (-entry[0], entry[1]))
        items = [entry[2] for entry in scored_items[: kq.top_k]]

        return KnowledgePacket(
            query_id=kq.query_id,
            requester_agent=kq.requester_agent,
            buckets_searched=target_buckets,
            require_in_force=kq.require_in_force,
            read_only=True,
            packet_items=items,
            filtered_out_superseded=filtered_superseded,
        )


# ==============================================================================
# RUBRIC TRƯỞNG PHÒNG QA: BLOCKING GATES VS NON-BLOCKING GATES
# ==============================================================================
def load_field_applicability_doc_types() -> dict[str, Any]:
    """Đọc 9 `document_types` từ `configs/field_applicability.yaml`."""
    try:
        data = load_yaml_config("field_applicability.yaml") or {}
        dt = data.get("document_types")
        return dt if isinstance(dt, dict) else {}
    except Exception as exc:
        logger.warning("Không đọc được field_applicability.yaml: %s", exc)
        return {}


def classify_qa_director_gates(
    issues: list[Any],
    *,
    retry_count: int = 0,
    max_retries: int = MAX_QA_BLOCKING_ROUNDS,
    doc_type: str = "",
    rag_eval_regressed: bool = False,
    sk18_violations: list[str] | None = None,
) -> dict[str, Any]:
    """Phân định 2 cấp cổng Trưởng phòng QA (`Blocking` vs `Non-Blocking`) + quyết định escalate sau 3 vòng."""
    blocking: list[str] = []
    non_blocking: list[str] = []

    for iss in issues or []:
        layer = str(getattr(iss, "layer", None) or (iss.get("layer") if isinstance(iss, dict) else "")).lower()
        sev = str(getattr(iss, "severity", None) or (iss.get("severity") if isinstance(iss, dict) else "")).lower()
        msg = str(getattr(iss, "message", None) or (iss.get("message") if isinstance(iss, dict) else ""))
        low_msg = msg.lower()

        is_fabricated = "fabricated_citation" in low_msg or "bịa" in low_msg or "trích dẫn không tồn tại" in low_msg
        if sev == "error" and layer in ("content_leakage", "docx_layout_xml", "tcvn6909_charset", "visual_banner"):
            blocking.append(f"[{layer}] {msg}")
        elif layer == "semantic_compliance" and (sev == "error" or is_fabricated):
            blocking.append(f"[semantic_compliance] {msg}")
        else:
            non_blocking.append(f"[{layer or 'info'}] {msg}")

    for code in sk18_violations or []:
        blocking.append(f"[sk18_safety] Vi phạm cổng cứng SK-18: {code}")
    if rag_eval_regressed:
        blocking.append("[rag_eval] Suy thoái Hit@3 hoặc MRR@5 vượt quá 2%.")

    cap = max(1, int(max_retries))
    if not blocking:
        decision = "pass"
    elif int(retry_count) + 1 >= cap:
        decision = "escalate_hitl"
    else:
        decision = "retry_required"

    doc_types_map = load_field_applicability_doc_types()
    doc_type_known = bool(doc_type and doc_type in doc_types_map)
    return {
        "gate_decision": decision,
        "blocking_count": len(blocking),
        "non_blocking_count": len(non_blocking),
        "blocking_issues": blocking,
        "non_blocking_warnings": non_blocking,
        "max_retries": cap,
        "doc_type": doc_type,
        "doc_type_registered": doc_type_known,
    }


# ==============================================================================
# KHÓA LOẠI TRỪ TÀI NGUYÊN (`Playwright` vs `Ollama`) XUYÊN TIẾN TRÌNH (ATOMIC)
# ==============================================================================
_MUTEX_THREAD_LOCK = threading.Lock()
_MUTEX_REFCOUNTS: dict[tuple[str, str], int] = {}
_CORRUPT_GRACE_SECONDS = 0.5
_WIN_PROCESS_QUERY_LIMITED_INFO = 0x1000
_WIN_STILL_ACTIVE = 259
_WIN_ERROR_ACCESS_DENIED = 5
_WIN_ERROR_INVALID_PARAMETER = 87


def _mutex_key(path: Path) -> str:
    try:
        return str(path.resolve()).lower() if os.name == "nt" else str(path.resolve())
    except OSError:
        return str(path)


def _is_pid_alive(pid: int) -> bool:
    """Kiểm tra tiến trình `pid` còn sống (hỗ trợ Windows & POSIX; fail-safe nếu không đủ quyền)."""
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
            handle = kernel32.OpenProcess(_WIN_PROCESS_QUERY_LIMITED_INFO, False, int(pid))
            if not handle:
                err = ctypes.get_last_error()
                if err == _WIN_ERROR_ACCESS_DENIED:
                    return True
                if err == _WIN_ERROR_INVALID_PARAMETER:
                    return False
                return False
            try:
                exit_code = ctypes.c_ulong(0)
                if kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                    return int(exit_code.value) == _WIN_STILL_ACTIVE
                return True
            finally:
                kernel32.CloseHandle(handle)
        except Exception as exc:
            logger.debug("Không kiểm tra được PID=%s trên Windows: %s", pid, exc)
            return True
    try:
        os.kill(int(pid), 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError as exc:
        logger.debug("Không kiểm tra được PID=%s trên POSIX: %s", pid, exc)
        return True


def _read_mutex_payload(path: Path) -> tuple[str, dict[str, Any] | None]:
    """Đọc payload mutex an toàn (phân biệt `missing` / `busy` / `corrupt` / `ok`)."""
    for attempt in range(3):
        try:
            raw = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return "missing", None
        except OSError as exc:
            logger.debug("Mutex file %s đang bận (lần %d/3): %s", path, attempt + 1, exc)
            if attempt < 2:
                time.sleep(0.01)
                continue
            return "busy", None
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return "ok", parsed
            return "corrupt", None
        except (ValueError, TypeError):
            return "corrupt", None
    return "busy", None


def _reclaim_stale_mutex_file(path: Path) -> bool:
    """Thu hồi lockfile hết hạn/PID chết bằng rename nguyên tử để tránh xóa nhầm lock vừa tạo (ABA)."""
    stale_tmp = path.with_name(f"{path.name}.stale.{os.getpid()}.{uuid4().hex[:8]}")
    try:
        os.rename(path, stale_tmp)
    except FileNotFoundError:
        return True
    except OSError as exc:
        logger.debug("Không thể rename mutex cũ %s: %s", path, exc)
        return False
    try:
        stale_tmp.unlink(missing_ok=True)
    except OSError as exc:
        logger.debug("Không thể xóa tệp mutex stale tạm %s: %s", stale_tmp, exc)
    return True


def get_resource_mutex_status(mutex_path: Path | None = None) -> dict[str, Any]:
    """Đọc trạng thái hiện tại của `data/.resource_mutex.json` (tự nhận diện lock hết TTL hoặc PID đã chết)."""
    path = mutex_path or DEFAULT_MUTEX_PATH
    state, data = _read_mutex_payload(path)
    if state == "missing":
        return {"locked": False, "holder": "idle", "path": str(path)}
    if state == "busy":
        return {"locked": True, "holder": "busy", "path": str(path)}
    if state == "corrupt" or data is None:
        return {"locked": False, "holder": "idle", "stale_reason": "corrupt", "path": str(path)}
    try:
        exp = float(data.get("expires_at") or 0.0)
        pid = int(data.get("pid") or 0)
    except (ValueError, TypeError) as exc:
        logger.debug("Dữ liệu mutex %s không hợp lệ: %s", path, exc)
        return {"locked": False, "holder": "idle", "stale_reason": "corrupt", "path": str(path)}
    now = time.time()
    if exp <= now:
        return {
            "locked": False,
            "holder": "idle",
            "expired_holder": data.get("holder"),
            "stale_reason": "expired_ttl",
            "path": str(path),
        }
    if pid > 0 and not _is_pid_alive(pid):
        return {
            "locked": False,
            "holder": "idle",
            "expired_holder": data.get("holder"),
            "stale_pid": pid,
            "stale_reason": "dead_pid",
            "path": str(path),
        }
    return {
        "locked": True,
        "holder": str(data.get("holder") or "unknown"),
        "pid": pid,
        "acquired_at": str(data.get("acquired_at") or ""),
        "ttl_remaining_secs": round(exp - now, 1),
        "path": str(path),
    }


def acquire_resource_mutex(
    holder: Literal["ollama", "playwright"],
    *,
    ttl_secs: int = 900,
    mutex_path: Path | None = None,
) -> tuple[bool, dict[str, Any]]:
    """Chiếm khóa loại trừ RAM/VRAM nguyên tử (`O_CREAT | O_EXCL`), tự thu hồi lock hết TTL hoặc PID chết."""
    path = mutex_path or DEFAULT_MUTEX_PATH
    eff_ttl = max(30, int(ttl_secs))
    my_pid = os.getpid()
    mkey = (_mutex_key(path), holder)

    with _MUTEX_THREAD_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        for _attempt in range(6):
            now = time.time()
            payload = {
                "holder": holder,
                "pid": my_pid,
                "acquired_at": datetime.now().isoformat(timespec="seconds"),
                "expires_at": now + eff_ttl,
            }
            encoded = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
            try:
                fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                state, data = _read_mutex_payload(path)
                if state == "missing":
                    continue
                if state == "busy":
                    time.sleep(0.015)
                    continue
                if state == "corrupt" or data is None:
                    # Tránh thu hồi nhầm file 0 byte vừa được tiến trình khác tạo bằng O_EXCL chưa kịp write
                    try:
                        age = time.time() - path.stat().st_mtime
                    except OSError:
                        continue
                    if age < _CORRUPT_GRACE_SECONDS:
                        time.sleep(0.02)
                        continue
                    _reclaim_stale_mutex_file(path)
                    continue

                cur_holder = str(data.get("holder") or "unknown")
                try:
                    cur_pid = int(data.get("pid") or 0)
                    cur_exp = float(data.get("expires_at") or 0.0)
                except (ValueError, TypeError):
                    _reclaim_stale_mutex_file(path)
                    continue

                is_expired = cur_exp <= now
                is_dead = cur_pid > 0 and not _is_pid_alive(cur_pid)
                if is_expired or is_dead:
                    logger.info(
                        "Thu hồi resource mutex cũ tại %s (holder=%s, pid=%s, reason=%s).",
                        path.name,
                        cur_holder,
                        cur_pid,
                        "expired_ttl" if is_expired else "dead_pid",
                    )
                    _reclaim_stale_mutex_file(path)
                    continue

                # Cho phép re-entrant an toàn khi cùng holder trong cùng tiến trình (kèm refcount)
                if cur_holder == holder and cur_pid == my_pid:
                    tmp = path.with_name(f"{path.name}.{my_pid}.{uuid4().hex[:8]}.tmp")
                    try:
                        tmp.write_bytes(encoded)
                        os.replace(tmp, path)
                    except OSError as exc:
                        logger.debug("Không thể gia hạn mutex %s: %s", path, exc)
                        try:
                            tmp.unlink(missing_ok=True)
                        except OSError as clean_exc:
                            logger.debug("Không thể dọn tệp tạm %s: %s", tmp, clean_exc)
                        time.sleep(0.015)
                        continue
                    ref = _MUTEX_REFCOUNTS.get(mkey, 1) + 1
                    _MUTEX_REFCOUNTS[mkey] = ref
                    return True, {"ok": True, "holder": holder, "pid": my_pid, "ttl_secs": eff_ttl, "refcount": ref}

                ttl_rem = round(max(0.0, cur_exp - now), 1)
                cur_info = {
                    "locked": True,
                    "holder": cur_holder,
                    "pid": cur_pid,
                    "acquired_at": str(data.get("acquired_at") or ""),
                    "ttl_remaining_secs": ttl_rem,
                    "path": str(path),
                }
                return False, {
                    "ok": False,
                    "reason": (
                        f"Không thể khởi chạy '{holder}' vì '{cur_holder}' (PID {cur_pid}) "
                        f"đang giữ khóa RAM/VRAM (còn {ttl_rem}s)."
                    ),
                    "current": cur_info,
                }
            except OSError as exc:
                logger.debug("Lỗi tạo khóa mutex nguyên tử %s: %s", path, exc)
                time.sleep(0.015)
                continue

            # Đã chiếm thành công file mới bằng O_CREAT | O_EXCL -> ghi payload JSON
            wrote_ok = False
            try:
                os.write(fd, encoded)
                wrote_ok = True
            finally:
                os.close(fd)
                if not wrote_ok:
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as unlink_exc:
                        logger.debug("Không thể dọn mutex ghi dở %s: %s", path, unlink_exc)
            _MUTEX_REFCOUNTS[mkey] = 1
            return True, {"ok": True, "holder": holder, "pid": my_pid, "ttl_secs": eff_ttl, "refcount": 1}

    return False, {
        "ok": False,
        "reason": f"Tranh chấp khóa tài nguyên '{holder}' tại {path.name}; vui lòng thử lại.",
        "current": get_resource_mutex_status(path),
    }


def release_resource_mutex(
    holder: Literal["ollama", "playwright"],
    *,
    force: bool = False,
    mutex_path: Path | None = None,
) -> bool:
    """Giải phóng khóa khi đúng `holder` + `pid` (tôn trọng refcount re-entrant, hoặc `force=True`)."""
    path = mutex_path or DEFAULT_MUTEX_PATH
    mkey = (_mutex_key(path), holder)
    my_pid = os.getpid()

    with _MUTEX_THREAD_LOCK:
        state, data = _read_mutex_payload(path)
        if state == "missing":
            _MUTEX_REFCOUNTS.pop(mkey, None)
            return False
        if state == "busy":
            return False
        if state == "corrupt" or data is None:
            if force:
                _MUTEX_REFCOUNTS.pop(mkey, None)
                return _reclaim_stale_mutex_file(path)
            return False

        cur_holder = str(data.get("holder") or "")
        try:
            cur_pid = int(data.get("pid") or 0)
        except (ValueError, TypeError):
            cur_pid = 0

        same_owner = cur_holder == holder and (cur_pid in (0, my_pid) or not _is_pid_alive(cur_pid))
        if not force and not same_owner:
            return False

        if not force:
            rem = _MUTEX_REFCOUNTS.get(mkey, 1) - 1
            if rem > 0:
                _MUTEX_REFCOUNTS[mkey] = rem
                return True
        _MUTEX_REFCOUNTS.pop(mkey, None)
        try:
            path.unlink(missing_ok=True)
            return True
        except OSError as exc:
            logger.debug("Lỗi giải phóng mutex %s: %s", path, exc)
            return False


@contextmanager
def resource_mutex_context(
    holder: Literal["ollama", "playwright"],
    *,
    ttl_secs: int = 900,
    mutex_path: Path | None = None,
) -> Iterator[dict[str, Any]]:
    ok, info = acquire_resource_mutex(holder, ttl_secs=ttl_secs, mutex_path=mutex_path)
    if not ok:
        raise RuntimeError(str(info.get("reason") or "Resource mutex đang bị giữ bởi tiến trình khác."))
    try:
        yield info
    finally:
        release_resource_mutex(holder, mutex_path=mutex_path)


def get_three_tier_architecture_summary() -> dict[str, Any]:
    """Trả về ảnh chụp đầy đủ kiến trúc 3 tầng, 9 document types và ngân sách 16 GB RAM."""
    grouped: dict[str, list[dict[str, Any]]] = {
        "tier_1_librarian": [],
        "tier_2_expert_horizontal": [],
        "tier_2_expert_vertical": [],
        "tier_2_qa_director": [],
        "tier_3_secretary": [],
    }
    for item in AGENT_TIER_REGISTRY:
        grouped[item["tier"]].append(dict(item))
    doc_types = sorted(load_field_applicability_doc_types().keys())
    return {
        "ok": True,
        "total_agent_modules": len(AGENT_TIER_REGISTRY),
        "rag_write_owner_tier": "tier_1_librarian",
        "max_qa_blocking_rounds": MAX_QA_BLOCKING_ROUNDS,
        "field_applicability_document_types": doc_types,
        "tiers": grouped,
        "ram_budget_profiles": RAM_BUDGET_PROFILES,
        "resource_mutex": get_resource_mutex_status(),
    }
