"""Vòng lặp Tự đặt câu hỏi & Deep Research Hằng ngày có Ranh giới (`Bounded Autonomy`).

Kết hợp **nguồn đã duyệt** (`web_source_approval_queue` `approved` + `authorized_web_sources.yaml`)
với **API tìm kiếm web mở hợp pháp** (Google CSE / Bing Web Search / SearXNG tự host — cấm scrape SERP):
- URL thuộc domain **đã duyệt**: tự tải fail-closed (`follow_redirects=False`, DNS-SSRF, `robots.txt`,
  dừng ngay `401/403/407/451`), lọc HTML (`clip-path`) + quét trượt toàn văn `SK-18` (120k chars),
  tổng hợp 3 vòng thành Evergreen Markdown -> đẩy vào **`knowledge_staging_buffer`** chờ duyệt tay 1 chạm!
- URL thuộc domain **MỚI (chưa duyệt)**: tự động đưa vào **`web_source_approval_queue`** (`pending_approval`),
  KHÔNG bao giờ tự tải trước khi người dùng bấm duyệt.
- **3 nguồn tự sinh câu hỏi thực chất** vào bảng `research_question_queue`:
  1. `chat_rag_gap` (ưu tiên `90`): câu hỏi thật trong Chat bị hụt tri thức (ẩn PII trước khi lưu).
  2. `qa_citation_gap` (ưu tiên `80`): lỗi `qa_critic` gần đây thiếu dẫn chiếu tiêu chuẩn/luật.
  3. `thin_bucket_syllabus` (ưu tiên `50–70`): rút từ `configs/research_syllabus.yaml` cho kho `< 50` chunks.
- **Ngân sách cứng mỗi ngày:** tối đa `3` câu hỏi/ngày (mặc định), `<= 8` trang/câu (`<= 10` cứng),
  `<= 900s` (15 phút), và tự tạm hoãn nếu `HardwareProfile.hardware_fit == 'red'`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import hashlib
import logging
import re
import time
from typing import Any, Callable, Literal
from urllib.parse import urlparse
from uuid import uuid4

import httpx

from src.core.hardware_profiler import get_current_hardware_profile
from src.core.settings import get_settings, load_yaml_config
from src.core.telemetry import record_trace_event
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.deep_research_engine import (
    DEFAULT_USER_AGENT,
    DeepResearchError,
    SynthesisSourceInput,
    WebSourceApprovalQueueStore,
    apply_conditional_refresh_result,
    fetch_authorized_url_fail_closed,
    infer_authority_tier,
    sanitize_and_scan_web_content,
    scan_due_periodic_refreshes,
    synthesize_evergreen_markdown_bundle,
)
from src.knowledge.web_staging_bridge import (
    VALID_RAG_BUCKETS,
    WebCrawlRegistryStore,
    canonicalize_url,
    compute_content_hash,
    compute_url_hash,
    is_safe_public_url,
    normalize_hostname,
)

logger = logging.getLogger("iso_agent.autonomous_research")

QuestionOrigin = Literal["thin_bucket_syllabus", "chat_rag_gap", "qa_citation_gap", "refresh_superseded", "manual"]
QuestionStatus = Literal[
    "queued",
    "running",
    "completed",
    "awaiting_source_approval",
    "deferred_no_source",
    "failed",
    "skipped",
]

HARD_MAX_QUESTIONS_PER_DAY = 10
HARD_MAX_PAGES_PER_QUESTION = 10
HARD_MAX_RUN_SECONDS = 900

# Biểu thức ẩn PII cơ bản trước khi lưu câu hỏi từ Chat vào `research_question_queue`
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\d)(?:\+84|0)(?:[\s.-]?\d){8,10}(?!\d)")
_MST_RE = re.compile(r"\b(?:MST|mã số thuế)\s*[:#]?\s*\d{10}(?:-\d{3})?\b", re.IGNORECASE)
_DOMAIN_HINT_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("kb_vietnam_laws", ("luật", "nghị định", "thông tư", "nđ-cp", "qh14", "qh15", "pháp luật", "môi trường", "atvsld", "bảo vệ dữ liệu")),
    ("kb_conformity_regulations", ("tcvn", "qcvn", "hợp quy", "hợp chuẩn", "pt1", "pt5", "pt7", "nhãn hàng hóa", "thông tư 28", "chứng nhận")),
    ("kb_productivity_tools", ("5s", "kaizen", "lean", "oee", "fmea", "six sigma", "cpk", "dpmo", "pareto", "aql", "tpm", "vsm", "qc tools")),
    ("kb_training_audit", ("19011", "đánh giá nội bộ", "ncr", "đào tạo", "nguyên nhân gốc", "5-why", "ishikawa", "audit", "ngày công")),
    ("kb_doc_control_and_ims", ("ims", "hls", "tích hợp", "kiểm soát tài liệu", "thông tin dạng văn bản", "7.5", "xem xét lãnh đạo", "9.3")),
    ("kb_formatting_tcvn6909", ("6909", "unicode", "nfc", "thể thức", "nghị định 30", "căn lề", "trình bày văn bản")),
    ("kb_iso_standards", ("iso 9001", "iso 14001", "iso 45001", "iso 22000", "iso 27001", "iso 13485", "iso 50001", "iatf", "haccp", "điều khoản")),
)


def _redact_question_pii(text: str) -> str:
    s = normalize_tcvn6909(str(text or "")).strip()
    s = _EMAIL_RE.sub("[EMAIL]", s)
    s = _MST_RE.sub("MST [ẨN]", s)
    s = _PHONE_RE.sub("[SĐT]", s)
    return " ".join(s.split())[:300]


def _question_hash(question_text: str, target_bucket: str) -> str:
    norm = re.sub(r"\s+", " ", normalize_tcvn6909(question_text or "").lower()).strip()
    return hashlib.sha256(f"{target_bucket}|{norm}".encode("utf-8")).hexdigest()[:32]


def infer_target_bucket_for_question(question_text: str) -> str | None:
    """Xác định kho RAG phù hợp cho 1 câu hỏi; trả `None` nếu là tán gẫu ngoài chuyên môn ISO/NSCL/Luật."""
    low = normalize_tcvn6909(question_text or "").lower()
    for bucket_id, kws in _DOMAIN_HINT_KEYWORDS:
        if any(kw in low for kw in kws):
            return bucket_id
    return None


# ==============================================================================
# BẢNG `research_question_queue` (SQLite WAL & PostgreSQL)
# ==============================================================================
class ResearchQuestionQueueStore:
    """Quản trị hàng đợi câu hỏi nghiên cứu tự động (`research_question_queue`)."""

    def __init__(self, adapter: DualDatabaseAdapter | None = None) -> None:
        self.db = adapter or DualDatabaseAdapter()
        self._init_schema()

    def _init_schema(self) -> None:
        with self.db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS research_question_queue (
                    question_id TEXT PRIMARY KEY,
                    question_hash TEXT UNIQUE NOT NULL,
                    question_text TEXT NOT NULL,
                    target_bucket TEXT NOT NULL,
                    origin TEXT NOT NULL,
                    priority INTEGER NOT NULL DEFAULT 50,
                    status TEXT NOT NULL DEFAULT 'queued',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    approved_urls_fetched INTEGER NOT NULL DEFAULT 0,
                    new_domains_queued INTEGER NOT NULL DEFAULT 0,
                    staged_candidate_id TEXT NOT NULL DEFAULT '',
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    last_run_at TEXT NOT NULL DEFAULT '',
                    next_retry_at TEXT NOT NULL DEFAULT ''
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_rq_status_priority
                ON research_question_queue(status, priority DESC, created_at ASC)
                """
            )

    def enqueue_question(
        self,
        *,
        question_text: str,
        target_bucket: str,
        origin: QuestionOrigin = "manual",
        priority: int = 50,
        max_attempts: int = 3,
        now_iso: str = "",
    ) -> dict[str, Any]:
        """Thêm 1 câu hỏi vào hàng đợi (ẩn PII + chống trùng theo `question_hash`)."""
        if target_bucket not in VALID_RAG_BUCKETS:
            raise ValueError(f"target_bucket không hợp lệ: '{target_bucket}'")
        cleaned = _redact_question_pii(question_text)
        if len(cleaned) < 10:
            raise ValueError("Câu hỏi nghiên cứu cần tối thiểu 10 ký tự.")
        qh = _question_hash(cleaned, target_bucket)
        prio = max(1, min(100, int(priority)))
        ts = now_iso or datetime.now().isoformat(timespec="seconds")

        existing = self.db.fetchone(
            "SELECT question_id, status, priority FROM research_question_queue WHERE question_hash = ?",
            (qh,),
        )
        if existing is not None:
            qid, cur_status, cur_prio = str(existing[0]), str(existing[1]), int(existing[2] or 50)
            if prio > cur_prio and cur_status in ("queued", "deferred_no_source", "awaiting_source_approval"):
                self.db.execute(
                    "UPDATE research_question_queue SET priority = ?, updated_at = ? WHERE question_id = ?",
                    (prio, ts, qid),
                )
            return {
                "question_id": qid,
                "status": cur_status,
                "deduplicated": True,
                "target_bucket": target_bucket,
                "question_text": cleaned,
            }

        qid = f"RQ-{datetime.now().strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"
        self.db.execute(
            """
            INSERT INTO research_question_queue
            (question_id, question_hash, question_text, target_bucket, origin, priority, status,
             attempts, max_attempts, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?)
            """,
            (qid, qh, cleaned, target_bucket, origin, prio, max(1, min(5, int(max_attempts))), ts, ts),
        )
        return {
            "question_id": qid,
            "status": "queued",
            "deduplicated": False,
            "target_bucket": target_bucket,
            "origin": origin,
            "priority": prio,
            "question_text": cleaned,
        }

    def count_runs_on_date(self, day_prefix: str) -> int:
        row = self.db.fetchone(
            "SELECT COUNT(*) FROM research_question_queue WHERE last_run_at LIKE ?",
            (f"{day_prefix[:10]}%",),
        )
        return int(row[0] or 0) if row else 0

    def pick_next_questions(self, *, limit: int = 3, now_iso: str = "") -> list[dict[str, Any]]:
        """Lấy tối đa `limit` câu hỏi đến hạn chạy, ưu tiên `priority DESC`."""
        ref = now_iso or datetime.now().isoformat(timespec="seconds")
        lim = max(1, min(HARD_MAX_QUESTIONS_PER_DAY, int(limit)))
        rows = self.db.fetchall(
            """
            SELECT question_id, question_text, target_bucket, origin, priority, status, attempts, max_attempts
            FROM research_question_queue
            WHERE (
                status = 'queued'
                OR (status IN ('deferred_no_source', 'awaiting_source_approval')
                    AND (next_retry_at = '' OR next_retry_at <= ?))
            )
              AND attempts < max_attempts
            ORDER BY priority DESC, created_at ASC
            LIMIT ?
            """,
            (ref, lim),
        )
        return [
            {
                "question_id": str(r[0]),
                "question_text": str(r[1]),
                "target_bucket": str(r[2]),
                "origin": str(r[3]),
                "priority": int(r[4] or 50),
                "status": str(r[5]),
                "attempts": int(r[6] or 0),
                "max_attempts": int(r[7] or 3),
            }
            for r in rows
        ]

    def update_status(
        self,
        question_id: str,
        *,
        status: QuestionStatus,
        priority: int | None = None,
        increment_attempts: bool = False,
        approved_urls_fetched: int | None = None,
        new_domains_queued: int | None = None,
        staged_candidate_id: str | None = None,
        last_error: str | None = None,
        last_run_at: str | None = None,
        next_retry_at: str | None = None,
    ) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT attempts, priority, approved_urls_fetched, new_domains_queued, staged_candidate_id, last_error, last_run_at, next_retry_at FROM research_question_queue WHERE question_id = ?",
            (question_id,),
        )
        if row is None:
            raise KeyError(f"Không tìm thấy question_id '{question_id}'.")
        ts = datetime.now().isoformat(timespec="seconds")
        new_att = int(row[0] or 0) + (1 if increment_attempts else 0)
        new_prio = max(1, min(100, int(priority))) if priority is not None else int(row[1] or 50)
        self.db.execute(
            """
            UPDATE research_question_queue
            SET status = ?, priority = ?, attempts = ?, approved_urls_fetched = ?, new_domains_queued = ?,
                staged_candidate_id = ?, last_error = ?, last_run_at = ?, next_retry_at = ?, updated_at = ?
            WHERE question_id = ?
            """,
            (
                status,
                new_prio,
                new_att,
                int(approved_urls_fetched if approved_urls_fetched is not None else (row[2] or 0)),
                int(new_domains_queued if new_domains_queued is not None else (row[3] or 0)),
                str(staged_candidate_id if staged_candidate_id is not None else (row[4] or ""))[:64],
                str(last_error if last_error is not None else (row[5] or ""))[:400],
                str(last_run_at if last_run_at is not None else (row[6] or ""))[:64],
                str(next_retry_at if next_retry_at is not None else (row[7] or ""))[:64],
                ts,
                question_id,
            ),
        )
        return {"ok": True, "question_id": question_id, "status": status, "priority": new_prio, "attempts": new_att}

    def list_questions(
        self,
        *,
        status: str = "",
        target_bucket: str = "",
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if status.strip():
            clauses.append("status = ?")
            params.append(status.strip())
        if target_bucket.strip():
            clauses.append("target_bucket = ?")
            params.append(target_bucket.strip())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(max(1, min(200, int(limit))))
        rows = self.db.fetchall(
            f"""
            SELECT question_id, question_text, target_bucket, origin, priority, status,
                   attempts, max_attempts, approved_urls_fetched, new_domains_queued,
                   staged_candidate_id, last_error, created_at, updated_at, last_run_at, next_retry_at
            FROM research_question_queue
            {where_sql}
            ORDER BY priority DESC, created_at DESC
            LIMIT ?
            """,
            tuple(params),
        )
        return [
            {
                "question_id": r[0],
                "question_text": r[1],
                "target_bucket": r[2],
                "origin": r[3],
                "priority": int(r[4] or 50),
                "status": r[5],
                "attempts": int(r[6] or 0),
                "max_attempts": int(r[7] or 3),
                "approved_urls_fetched": int(r[8] or 0),
                "new_domains_queued": int(r[9] or 0),
                "staged_candidate_id": r[10] or "",
                "last_error": r[11] or "",
                "created_at": r[12],
                "updated_at": r[13],
                "last_run_at": r[14] or "",
                "next_retry_at": r[15] or "",
            }
            for r in rows
        ]

    def summary_counts(self) -> dict[str, int]:
        rows = self.db.fetchall("SELECT status, COUNT(*) FROM research_question_queue GROUP BY status")
        return {str(r[0]): int(r[1] or 0) for r in rows}


# ==============================================================================
# 3 NGUỒN TỰ SINH CÂU HỎI NGHIÊN CỨU
# ==============================================================================
def record_chat_rag_gap_if_needed(
    *,
    user_message: str,
    rag_hits: list[dict[str, Any]],
    routed_buckets: list[str] | None = None,
    min_score_threshold: float = 0.42,
    db: DualDatabaseAdapter | None = None,
) -> dict[str, Any] | None:
    """Tự ghi câu hỏi từ Chat vào `research_question_queue` nếu thuộc chuyên môn nhưng RAG thiếu dữ liệu."""
    msg = _redact_question_pii(user_message)
    if len(msg) < 16 or msg.startswith("/"):
        return None
    top_score = max((float(h.get("score") or 0.0) for h in (rag_hits or []) if isinstance(h, dict)), default=0.0)
    if rag_hits and top_score >= float(min_score_threshold):
        return None

    inferred = infer_target_bucket_for_question(msg)
    if inferred is None:
        return None  # bỏ qua câu hỏi xã giao ngoài phạm vi ISO/NSCL/Luật
    chosen_bucket = inferred
    if routed_buckets and routed_buckets[0] in VALID_RAG_BUCKETS and routed_buckets[0] == inferred:
        chosen_bucket = routed_buckets[0]

    store = ResearchQuestionQueueStore(adapter=db)
    return store.enqueue_question(
        question_text=msg,
        target_bucket=chosen_bucket,
        origin="chat_rag_gap",
        priority=90,
    )


def _get_rag_bucket_counts(db: DualDatabaseAdapter) -> dict[str, int]:
    counts = {b: 0 for b in VALID_RAG_BUCKETS}
    try:
        rows = db.fetchall("SELECT bucket, COUNT(*) FROM rag_chunks GROUP BY bucket")
        for bid, cnt in rows:
            if str(bid) in counts:
                counts[str(bid)] = int(cnt or 0)
    except Exception as exc:
        logger.debug("Chưa đọc được số chunk rag_chunks: %s", exc)
    return counts


def replenish_research_question_queue(
    *,
    db: DualDatabaseAdapter | None = None,
    max_new_questions: int = 6,
    syllabus_data: dict[str, Any] | None = None,
    include_qa_gaps: bool = True,
) -> dict[str, Any]:
    """Tự sinh câu hỏi mới từ (a) cụm lỗi QA / `skill_failure_clusters` & (b) `configs/research_syllabus.yaml` (kho mỏng trước)."""
    adapter = db or DualDatabaseAdapter()
    qstore = ResearchQuestionQueueStore(adapter=adapter)
    cap = max(1, min(25, int(max_new_questions)))
    added: list[dict[str, Any]] = []

    # 1) Từ cụm lỗi QA / `skill_failure_clusters` (nếu có)
    if include_qa_gaps and len(added) < cap:
        try:
            rows = adapter.fetchall(
                "SELECT sample_error_vi FROM skill_failure_clusters WHERE occurrence_count >= 2 ORDER BY updated_at DESC LIMIT 8"
            )
            for (err_text,) in rows:
                if len(added) >= cap:
                    break
                b_hit = infer_target_bucket_for_question(str(err_text or ""))
                if not b_hit:
                    continue
                q_txt = f"Quy định và dẫn chiếu chuẩn để khắc phục lỗi: {str(err_text)[:180]}"
                rec = qstore.enqueue_question(
                    question_text=q_txt,
                    target_bucket=b_hit,
                    origin="qa_citation_gap",
                    priority=80,
                )
                if not rec.get("deduplicated"):
                    added.append(rec)
        except Exception as exc:
            logger.debug("Bỏ qua quét skill_failure_clusters khi sinh câu hỏi: %s", exc)

    # 2) Từ `configs/research_syllabus.yaml` — ưu tiên kho ít chunk nhất trước
    if len(added) < cap:
        syl = syllabus_data
        if syl is None:
            try:
                syl = load_yaml_config("research_syllabus.yaml") or {}
            except Exception as exc:
                logger.warning("Không đọc được configs/research_syllabus.yaml: %s", exc)
                syl = {}
        threshold = int(syl.get("thin_bucket_threshold") or 50)
        bucket_entries = syl.get("buckets") if isinstance(syl.get("buckets"), dict) else {}
        counts = _get_rag_bucket_counts(adapter)

        # Sắp xếp kho mỏng (< threshold) trước, từ ít chunk nhất -> nhiều chunk nhất
        ordered_buckets = sorted(
            [b for b in VALID_RAG_BUCKETS if b in bucket_entries],
            key=lambda b: (0 if counts.get(b, 0) < threshold else 1, counts.get(b, 0), b),
        )
        # Rải đều round-robin qua các kho mỏng để 6 kho đều tăng dần thay vì dồn 1 kho
        bucket_iters = {b: list(bucket_entries.get(b) or []) for b in ordered_buckets}
        idx = 0
        while len(added) < cap and any(bucket_iters.values()):
            progressed = False
            for b in ordered_buckets:
                if len(added) >= cap:
                    break
                lst = bucket_iters.get(b) or []
                while lst:
                    item = lst.pop(0)
                    q_text = str(item.get("question") if isinstance(item, dict) else item or "").strip()
                    q_prio = int(item.get("priority", 60)) if isinstance(item, dict) else 60
                    if counts.get(b, 0) < threshold:
                        q_prio = min(78, q_prio + 5)
                    if len(q_text) < 10:
                        continue
                    rec = qstore.enqueue_question(
                        question_text=q_text,
                        target_bucket=b,
                        origin="thin_bucket_syllabus",
                        priority=q_prio,
                    )
                    if not rec.get("deduplicated"):
                        added.append(rec)
                        progressed = True
                        break
            idx += 1
            if not progressed or idx > 50:
                break

    return {
        "ok": True,
        "added_count": len(added),
        "added": added,
        "queue_counts": qstore.summary_counts(),
    }


# ==============================================================================
# API TÌM KIẾM WEB MỞ HỢP PHÁP (KHÔNG SCRAPE SERP)
# ==============================================================================
def search_web_via_official_api(
    query: str,
    *,
    max_results: int = 6,
    provider: Literal["auto", "google_cse", "bing", "searxng"] = "auto",
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Gọi 1 trong 3 API tìm kiếm hợp pháp (Google CSE / Bing / SearXNG). Thiếu key -> `DiscoveryUnavailable`."""
    settings = get_settings()
    chosen = provider
    if chosen == "auto":
        if settings.google_cse_api_key.strip() and settings.google_cse_cx.strip():
            chosen = "google_cse"
        elif settings.bing_search_api_key.strip():
            chosen = "bing"
        elif settings.searxng_base_url.strip():
            chosen = "searxng"
        else:
            return {"ok": False, "error_code": "DiscoveryUnavailable", "provider": "none", "hits": []}

    lim = max(1, min(10, int(max_results)))
    hits: list[dict[str, str]] = []
    owns = http_client is None
    client = http_client or httpx.Client(timeout=15.0, headers={"User-Agent": DEFAULT_USER_AGENT})
    try:
        if chosen == "google_cse":
            r = client.get(
                "https://www.googleapis.com/customsearch/v1",
                params={"key": settings.google_cse_api_key.strip(), "cx": settings.google_cse_cx.strip(), "q": query, "num": lim},
            )
            r.raise_for_status()
            for it in (r.json().get("items") or [])[:lim]:
                hits.append({"url": str(it.get("link") or ""), "title": str(it.get("title") or ""), "snippet": str(it.get("snippet") or "")})
        elif chosen == "bing":
            r = client.get(
                "https://api.bing.microsoft.com/v7.0/search",
                params={"q": query, "count": lim, "mkt": "vi-VN"},
                headers={"Ocp-Apim-Subscription-Key": settings.bing_search_api_key.strip()},
            )
            r.raise_for_status()
            for it in ((r.json().get("webPages") or {}).get("value") or [])[:lim]:
                hits.append({"url": str(it.get("url") or ""), "title": str(it.get("name") or ""), "snippet": str(it.get("snippet") or "")})
        else:
            base = settings.searxng_base_url.strip().rstrip("/")
            r = client.get(f"{base}/search", params={"q": query, "format": "json"})
            r.raise_for_status()
            for it in (r.json().get("results") or [])[:lim]:
                hits.append({"url": str(it.get("url") or ""), "title": str(it.get("title") or ""), "snippet": str(it.get("content") or "")})
        return {"ok": True, "error_code": "", "provider": chosen, "hits": hits}
    except Exception as exc:
        logger.warning("Open search API (%s) lỗi: %s", chosen, exc)
        return {"ok": False, "error_code": "DiscoveryUnavailable", "provider": chosen, "hits": [], "detail": type(exc).__name__}
    finally:
        if owns:
            client.close()


def _collect_approved_hosts_and_seeds(
    rt_cfg: dict[str, Any], target_bucket: str
) -> tuple[dict[str, dict[str, Any]], list[tuple[str, str]]]:
    host_to_src: dict[str, dict[str, Any]] = {}
    bucket_seeds: list[tuple[str, str]] = []
    if not rt_cfg.get("enabled", False):
        return host_to_src, bucket_seeds
    for src in rt_cfg.get("sources") or []:
        if not src.get("enabled", False):
            continue
        sid = str(src.get("id") or "")
        for h in src.get("allowed_hostnames") or []:
            nh = normalize_hostname(str(h))
            if nh:
                host_to_src[nh] = src
        if str(src.get("target_bucket") or "") == target_bucket:
            for su in src.get("seed_urls") or []:
                bucket_seeds.append((str(su), sid))
    return host_to_src, bucket_seeds


def _process_single_question(
    *,
    q_item: dict[str, Any],
    qstore: ResearchQuestionQueueStore,
    src_queue: WebSourceApprovalQueueStore,
    rt_cfg: dict[str, Any],
    db: DualDatabaseAdapter,
    max_pages: int,
    use_open_search_api: bool,
    search_provider: Literal["auto", "google_cse", "bing", "searxng"],
    http_client: httpx.Client | None,
    dns_resolver: Callable[[str, int], list[str]] | None,
    now_dt: datetime,
) -> dict[str, Any]:
    qid = q_item["question_id"]
    qtext = q_item["question_text"]
    bucket = q_item["target_bucket"]
    now_iso = now_dt.isoformat(timespec="seconds")
    retry_iso = (now_dt + timedelta(hours=24)).isoformat(timespec="seconds")

    host_to_src, bucket_seeds = _collect_approved_hosts_and_seeds(rt_cfg, bucket)
    urls_to_fetch: list[tuple[str, str]] = []
    seen_fetch: set[str] = set()
    new_domains_queued = 0
    discovery_code = "skipped"

    # A) Tìm kiếm web mở qua API hợp pháp -> chia đôi: domain ĐÃ duyệt (fetch) vs domain MỚI (pending_approval)
    if use_open_search_api:
        sres = search_web_via_official_api(qtext, max_results=6, provider=search_provider, http_client=http_client)
        discovery_code = "ok" if sres["ok"] else str(sres.get("error_code") or "DiscoveryUnavailable")
        for hit in sres.get("hits") or []:
            u = str(hit.get("url") or "").strip()
            if not u or not is_safe_public_url(u)[0]:
                continue
            canon = canonicalize_url(u)
            h = normalize_hostname(urlparse(canon).hostname or "")
            if h in host_to_src:
                if canon not in seen_fetch and len(urls_to_fetch) < max_pages:
                    seen_fetch.add(canon)
                    urls_to_fetch.append((canon, str(host_to_src[h]["id"])))
            else:
                try:
                    sub = src_queue.submit_candidate(
                        topic_query=qtext,
                        target_bucket=bucket,
                        seed_urls=[canon],
                        snippet_preview=f"{hit.get('title', '')} — {hit.get('snippet', '')}".strip(" —"),
                        discovery_provider=str(sres.get("provider") or "search_api"),
                        rationale=f"Tự động phát hiện từ câu hỏi `{qid}` (chờ duyệt tay trước khi tải).",
                    )
                    if not sub.get("deduplicated"):
                        new_domains_queued += 1
                except Exception as exc:
                    logger.debug("Bỏ qua nguồn ứng viên không hợp lệ '%s': %s", canon, exc)

    # B) Bổ sung seed URLs của các nguồn ĐÃ duyệt thuộc cùng `target_bucket`
    for su, sid in bucket_seeds:
        if len(urls_to_fetch) >= max_pages:
            break
        canon = canonicalize_url(su)
        if canon not in seen_fetch:
            seen_fetch.add(canon)
            urls_to_fetch.append((canon, sid))

    # C) Thu thập fail-closed + làm sạch + quét trượt toàn văn SK-18
    reg_store = WebCrawlRegistryStore(adapter=db)
    synth_inputs: list[SynthesisSourceInput] = []
    fetch_errors: list[str] = []
    for target_url, sid in urls_to_fetch[:max_pages]:
        try:
            fres = fetch_authorized_url_fail_closed(
                target_url,
                allowlist_cfg=rt_cfg,
                source_id=sid,
                db=db,
                http_client=http_client,
                dns_resolver=dns_resolver,
            )
            if fres.get("not_modified") or not fres.get("ok"):
                continue
            raw_txt = (fres.get("body") or b"").decode("utf-8", errors="replace")
            is_html = "html" in str(fres.get("content_type") or "") or "<html" in raw_txt[:400].lower()
            san = sanitize_and_scan_web_content(
                raw_content=raw_txt,
                title="",
                target_bucket=bucket,
                is_html=is_html,
            )
            if not san["ok"] or len(san["clean_markdown"]) < 40:
                if san.get("quarantined"):
                    fetch_errors.append(f"SK18InjectionHit({target_url})")
                continue
            c_url = canonicalize_url(fres["final_url"])
            ref_days = 30 if bucket in ("kb_vietnam_laws", "kb_conformity_regulations") else 90
            reg_store.upsert_record(
                url_hash=compute_url_hash(c_url),
                source_id=sid,
                canonical_url=c_url,
                hostname=normalize_hostname(urlparse(c_url).hostname or ""),
                title=san["title"] or qtext[:120],
                content_hash=compute_content_hash(san["clean_markdown"]),
                etag=str(fres.get("etag") or ""),
                last_modified=str(fres.get("last_modified") or ""),
                target_bucket=bucket,
                candidate_id="",
                status="fetched_for_synthesis",
                crawler_mode="http_cheerio",
                note=f"Thu thập tự động cho câu hỏi {qid}",
                now_iso=now_iso,
                next_refresh_at=(now_dt + timedelta(days=ref_days)).isoformat(timespec="seconds"),
                refresh_interval_days=ref_days,
                effective_status="in_force",
                last_http_status=int(fres.get("status_code") or 200),
            )
            synth_inputs.append(
                SynthesisSourceInput(
                    url=c_url,
                    title=san["title"] or c_url,
                    content_markdown=san["clean_markdown"],
                    authority_tier=infer_authority_tier(c_url),
                    effective_status="in_force",
                )
            )
        except DeepResearchError as exc:
            fetch_errors.append(f"{exc.error_code}: {str(exc)[:100]}")
        except Exception as exc:
            fetch_errors.append(f"{type(exc).__name__}: {str(exc)[:100]}")

    # D) Tổng hợp 3 vòng -> Evergreen Markdown -> đẩy `knowledge_staging_buffer` (CHỜ DUYỆT TAY!)
    if synth_inputs:
        syn = synthesize_evergreen_markdown_bundle(
            topic_query=qtext,
            target_bucket=bucket,
            sources=synth_inputs,
            stage_to_buffer=True,
            db=db,
            emit_trace=False,
        )
        if syn.get("ok"):
            staged_cid = str((syn.get("bundle") or {}).get("staged_candidate_id") or "")
            qstore.update_status(
                qid,
                status="completed",
                increment_attempts=True,
                approved_urls_fetched=len(synth_inputs),
                new_domains_queued=new_domains_queued,
                staged_candidate_id=staged_cid,
                last_error="; ".join(fetch_errors)[:380],
                last_run_at=now_iso,
                next_retry_at="",
            )
            return {
                "question_id": qid,
                "status": "completed",
                "target_bucket": bucket,
                "discovery": discovery_code,
                "approved_urls_fetched": len(synth_inputs),
                "new_domains_queued": new_domains_queued,
                "staged_candidate_id": staged_cid,
            }
        err_msg = str(syn.get("reason") or syn.get("error_code") or "synthesis_failed")
        qstore.update_status(
            qid,
            status="failed",
            increment_attempts=True,
            approved_urls_fetched=len(synth_inputs),
            new_domains_queued=new_domains_queued,
            last_error=err_msg[:380],
            last_run_at=now_iso,
            next_retry_at=retry_iso,
        )
        return {"question_id": qid, "status": "failed", "discovery": discovery_code, "error": err_msg}

    if new_domains_queued > 0:
        qstore.update_status(
            qid,
            status="awaiting_source_approval",
            increment_attempts=True,
            new_domains_queued=new_domains_queued,
            last_error=f"Đã đưa {new_domains_queued} domain mới vào hàng chờ duyệt Tab 3.",
            last_run_at=now_iso,
            next_retry_at=retry_iso,
        )
        return {
            "question_id": qid,
            "status": "awaiting_source_approval",
            "target_bucket": bucket,
            "discovery": discovery_code,
            "new_domains_queued": new_domains_queued,
        }

    note = "; ".join(fetch_errors)[:320] or (
        "Chưa có nguồn được duyệt cho kho đích & chưa cấu hình Search API key (DiscoveryUnavailable)."
    )
    qstore.update_status(
        qid,
        status="deferred_no_source",
        increment_attempts=True,
        last_error=note,
        last_run_at=now_iso,
        next_retry_at=retry_iso,
    )
    return {
        "question_id": qid,
        "status": "deferred_no_source",
        "target_bucket": bucket,
        "discovery": discovery_code,
        "note": note,
    }


def _run_due_refresh_batch(
    *,
    db: DualDatabaseAdapter,
    qstore: ResearchQuestionQueueStore,
    rt_cfg: dict[str, Any],
    http_client: httpx.Client | None,
    dns_resolver: Callable[[str, int], list[str]] | None,
    now_dt: datetime,
    limit: int = 5,
) -> dict[str, int]:
    """Chạy conditional GET cho tối đa `limit` URL đến hạn; đổi hash -> tự xếp câu hỏi nghiên cứu lại."""
    summary = {"checked": 0, "not_modified_304": 0, "superseded_requeued": 0, "restricted_stopped": 0, "errors": 0}
    if not rt_cfg.get("enabled", False):
        return summary
    due = scan_due_periodic_refreshes(db=db, now=now_dt, limit=max(1, min(10, int(limit))))
    for item in due.get("items") or []:
        summary["checked"] += 1
        try:
            fres = fetch_authorized_url_fail_closed(
                item["canonical_url"],
                allowlist_cfg=rt_cfg,
                source_id=item["source_id"],
                etag=item["etag"],
                last_modified=item["last_modified"],
                db=db,
                http_client=http_client,
                dns_resolver=dns_resolver,
            )
            if fres.get("not_modified"):
                apply_conditional_refresh_result(
                    url_hash=item["url_hash"],
                    http_status=304,
                    new_etag=str(fres.get("etag") or ""),
                    new_last_modified=str(fres.get("last_modified") or ""),
                    db=db,
                    now=now_dt,
                )
                summary["not_modified_304"] += 1
            elif fres.get("ok"):
                body_txt = (fres.get("body") or b"").decode("utf-8", errors="replace")
                san = sanitize_and_scan_web_content(
                    raw_content=body_txt,
                    title=item["title"],
                    target_bucket=item["target_bucket"] or "kb_vietnam_laws",
                    is_html="html" in str(fres.get("content_type") or ""),
                )
                new_h = compute_content_hash(san["clean_markdown"]) if san["ok"] else ""
                act = apply_conditional_refresh_result(
                    url_hash=item["url_hash"],
                    http_status=200,
                    new_content_hash=new_h,
                    db=db,
                    now=now_dt,
                )
                if act.get("action") == "marked_superseded_resynthesis_required":
                    summary["superseded_requeued"] += 1
                    tb = item["target_bucket"] if item["target_bucket"] in VALID_RAG_BUCKETS else "kb_vietnam_laws"
                    qstore.enqueue_question(
                        question_text=f"Cập nhật nội dung mới thay đổi tại {item['title'] or item['canonical_url']}",
                        target_bucket=tb,
                        origin="refresh_superseded",
                        priority=85,
                    )
                elif act.get("action") == "extended_not_modified":
                    summary["not_modified_304"] += 1
        except DeepResearchError as exc:
            if exc.error_code == "AccessRestrictedError":
                summary["restricted_stopped"] += 1
            else:
                summary["errors"] += 1
        except Exception as exc:
            logger.debug("Lỗi refresh URL '%s': %s", item.get("canonical_url"), exc)
            summary["errors"] += 1
    return summary


def run_daily_autonomous_research_cycle(
    *,
    db: DualDatabaseAdapter | None = None,
    dry_run: bool = False,
    max_questions_per_day: int | None = None,
    max_pages_per_question: int | None = None,
    max_run_seconds: int | None = None,
    use_open_search_api: bool = True,
    search_provider: Literal["auto", "google_cse", "bing", "searxng"] = "auto",
    run_due_refreshes: bool = True,
    base_allowlist_cfg: dict[str, Any] | None = None,
    http_client: httpx.Client | None = None,
    dns_resolver: Callable[[str, int], list[str]] | None = None,
    bypass_hardware_guard: bool = False,
    emit_trace: bool = True,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Chạy 1 chu kỳ Tự đặt câu hỏi + Deep Research có ranh giới (mặc định 3 câu/ngày, đẩy Staging duyệt tay)."""
    t0 = time.perf_counter()
    settings = get_settings()
    adapter = db or DualDatabaseAdapter()
    ref_dt = now or datetime.now()
    day_prefix = ref_dt.date().isoformat()

    daily_cap = max(
        1,
        min(
            HARD_MAX_QUESTIONS_PER_DAY,
            int(settings.deep_research_daily_questions if max_questions_per_day is None else max_questions_per_day),
        ),
    )
    page_cap = max(
        1,
        min(
            HARD_MAX_PAGES_PER_QUESTION,
            int(
                settings.deep_research_max_pages_per_question
                if max_pages_per_question is None
                else max_pages_per_question
            ),
        ),
    )
    time_cap = max(
        10,
        min(
            HARD_MAX_RUN_SECONDS,
            int(settings.deep_research_max_run_seconds if max_run_seconds is None else max_run_seconds),
        ),
    )

    hw = get_current_hardware_profile()
    hw_fit = str(getattr(hw, "hardware_fit", "unknown"))
    if not bypass_hardware_guard and not dry_run and hw_fit == "red":
        return {
            "ok": True,
            "status": "deferred_low_ram",
            "hardware_fit": hw_fit,
            "ram_free_mb": int(getattr(hw, "ram_free_mb", 0) or 0),
            "reason": "Tạm hoãn Deep Research tự động vì máy đang ở ngưỡng RAM `red`.",
            "processed": [],
        }

    qstore = ResearchQuestionQueueStore(adapter=adapter)
    src_queue = WebSourceApprovalQueueStore(adapter=adapter)

    # Tự bổ sung câu hỏi nếu hàng chờ `queued` còn mỏng
    cur_counts = qstore.summary_counts()
    replenished = {"added_count": 0, "added": []}
    if int(cur_counts.get("queued", 0)) < daily_cap * 2:
        replenished = replenish_research_question_queue(db=adapter, max_new_questions=max(4, daily_cap * 2))

    ran_today = qstore.count_runs_on_date(day_prefix)
    remaining = max(0, daily_cap - ran_today)
    picked = qstore.pick_next_questions(limit=remaining, now_iso=ref_dt.isoformat(timespec="seconds")) if remaining > 0 else []

    rt_cfg = src_queue.build_runtime_allowlist(base_cfg=base_allowlist_cfg, enable_approved_db_sources=True)
    approved_sources_count = sum(1 for s in (rt_cfg.get("sources") or []) if s.get("enabled", False))
    search_api_configured = bool(
        (settings.google_cse_api_key.strip() and settings.google_cse_cx.strip())
        or settings.bing_search_api_key.strip()
        or settings.searxng_base_url.strip()
    )

    if dry_run:
        return {
            "ok": True,
            "dry_run": True,
            "status": "quota_reached" if remaining == 0 else "preview_ready",
            "report_date": day_prefix,
            "daily_cap": daily_cap,
            "ran_today": ran_today,
            "remaining_today": remaining,
            "max_pages_per_question": page_cap,
            "max_run_seconds": time_cap,
            "approved_sources_count": approved_sources_count,
            "search_api_configured": search_api_configured,
            "replenished_count": int(replenished.get("added_count", 0)),
            "planned_questions": picked,
            "queue_counts": qstore.summary_counts(),
            "hardware_fit": hw_fit,
        }

    processed: list[dict[str, Any]] = []
    staged_ids: list[str] = []
    total_new_domains = 0
    for q_item in picked:
        if (time.perf_counter() - t0) >= time_cap:
            break
        res = _process_single_question(
            q_item=q_item,
            qstore=qstore,
            src_queue=src_queue,
            rt_cfg=rt_cfg,
            db=adapter,
            max_pages=page_cap,
            use_open_search_api=use_open_search_api,
            search_provider=search_provider,
            http_client=http_client,
            dns_resolver=dns_resolver,
            now_dt=ref_dt,
        )
        processed.append(res)
        if res.get("staged_candidate_id"):
            staged_ids.append(str(res["staged_candidate_id"]))
        total_new_domains += int(res.get("new_domains_queued", 0))

    refresh_summary = (
        _run_due_refresh_batch(
            db=adapter,
            qstore=qstore,
            rt_cfg=rt_cfg,
            http_client=http_client,
            dns_resolver=dns_resolver,
            now_dt=ref_dt,
            limit=5,
        )
        if run_due_refreshes and (time.perf_counter() - t0) < time_cap
        else {"checked": 0, "not_modified_304": 0, "superseded_requeued": 0, "restricted_stopped": 0, "errors": 0}
    )

    latency_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    status_label = "quota_reached" if (remaining == 0 and not processed) else "completed"
    out = {
        "ok": True,
        "dry_run": False,
        "status": status_label,
        "report_date": day_prefix,
        "daily_cap": daily_cap,
        "ran_today_after": ran_today + len(processed),
        "remaining_today": max(0, daily_cap - (ran_today + len(processed))),
        "approved_sources_count": approved_sources_count,
        "search_api_configured": search_api_configured,
        "replenished_count": int(replenished.get("added_count", 0)),
        "processed_count": len(processed),
        "staged_count": len(staged_ids),
        "staged_candidate_ids": staged_ids,
        "new_domains_queued": total_new_domains,
        "refresh_summary": refresh_summary,
        "processed": processed,
        "queue_counts": qstore.summary_counts(),
        "latency_ms": latency_ms,
        "hardware_fit": hw_fit,
    }
    if emit_trace:
        record_trace_event(
            "autonomous_research",
            payload={
                "report_date": day_prefix,
                "status": status_label,
                "processed_count": len(processed),
                "staged_count": len(staged_ids),
                "new_domains_queued": total_new_domains,
                "replenished_count": int(replenished.get("added_count", 0)),
                "approved_sources_count": approved_sources_count,
                "search_api_configured": search_api_configured,
                "latency_ms": latency_ms,
                "total_tokens": 0,
            },
        )
    return out
