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
    DEFAULT_EXCLUDED_SEARCH_DOMAINS,
    DEFAULT_USER_AGENT,
    RESTRICTED_COOLDOWN_DAYS,
    AccessRestrictedError,
    DeepResearchError,
    SearchProviderName,
    SynthesisSourceInput,
    WebSourceApprovalQueueStore,
    _build_strict_ssl_context,
    apply_conditional_refresh_result,
    fetch_authorized_url_fail_closed,
    get_configured_search_providers,
    infer_authority_tier,
    sanitize_and_scan_web_content,
    scan_due_periodic_refreshes,
    search_web_with_fallback,
    synthesize_evergreen_markdown_bundle,
)
from src.knowledge.web_staging_bridge import (
    VALID_RAG_BUCKETS,
    WebCrawlRegistryStore,
    canonicalize_url,
    compute_content_hash,
    compute_url_hash,
    is_hostname_allowed,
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
DEFAULT_RETRY_DELAY_HOURS = 20
STALE_RUNNING_MINUTES = 30
_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)

# Biểu thức ẩn PII trước khi lưu câu hỏi từ Chat vào `research_question_queue`
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_API_TOKEN_RE = re.compile(
    r"(?:\bAIza[0-9A-Za-z_-]{20,}|\btvly-[0-9A-Za-z_-]{12,}|\bsk-[0-9A-Za-z_-]{16,}|\bghp_[0-9A-Za-z]{20,}|\bbot\d+:[A-Za-z0-9_-]{20,})",
    re.IGNORECASE,
)
_PHONE_RE = re.compile(r"(?<!\d)(?:\+84|0)(?:[\s.-]?\d){8,10}(?!\d)")
_MST_RE = re.compile(r"\b(?:MST|mã số thuế)\s*[:#]?\s*\d{10}(?:-\d{3})?\b", re.IGNORECASE)
_ID_NUMBER_RE = re.compile(r"(?<![/\d.-])\d{9,14}(?![/\d.-])")
_COMPANY_NAME_RE = re.compile(
    r"\b(?:Công ty|Cty)\s+(?:TNHH|CP|Cổ phần|MTV|TNHH MTV)\s+[^,;?.!\n]{2,60}",
    re.IGNORECASE,
)
_ADDRESS_RE = re.compile(
    r"\b(?:Số|SN)\s+\d+[A-Za-z0-9/-]*\s+(?:đường|phố|ngõ|hẻm|tổ|khu phố)\s+[^,;?.!\n]{2,60}",
    re.IGNORECASE,
)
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
    s = _API_TOKEN_RE.sub("[TOKEN]", s)
    s = _EMAIL_RE.sub("[EMAIL]", s)
    s = _MST_RE.sub("MST [ẨN]", s)
    s = _PHONE_RE.sub("[SĐT]", s)
    s = _ID_NUMBER_RE.sub("[SỐ_ĐỊNH_DANH]", s)
    s = _COMPANY_NAME_RE.sub("[DOANH_NGHIỆP]", s)
    s = _ADDRESS_RE.sub("[ĐỊA_CHỈ]", s)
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
                    next_retry_at TEXT NOT NULL DEFAULT '',
                    target_url TEXT NOT NULL DEFAULT ''
                )
                """
            )
            self._ensure_question_columns(cur)
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_rq_status_priority
                ON research_question_queue(status, priority DESC, created_at ASC)
                """
            )

    def _ensure_question_columns(self, cur: Any) -> None:
        if getattr(self.db, "is_postgres", False):
            cur.execute("ALTER TABLE research_question_queue ADD COLUMN IF NOT EXISTS target_url TEXT NOT NULL DEFAULT ''")
            return
        cur.execute("PRAGMA table_info(research_question_queue)")
        existing = {str(r[1]) for r in cur.fetchall()}
        if "target_url" not in existing:
            cur.execute("ALTER TABLE research_question_queue ADD COLUMN target_url TEXT NOT NULL DEFAULT ''")

    def enqueue_question(
        self,
        *,
        question_text: str,
        target_bucket: str,
        origin: QuestionOrigin = "manual",
        priority: int = 50,
        max_attempts: int = 3,
        target_url: str = "",
        now_iso: str = "",
    ) -> dict[str, Any]:
        """Thêm 1 câu hỏi vào hàng đợi (ẩn PII + chống trùng theo `question_hash`)."""
        if target_bucket not in VALID_RAG_BUCKETS:
            raise ValueError(f"target_bucket không hợp lệ: '{target_bucket}'")
        cleaned = _redact_question_pii(question_text)
        if len(cleaned) < 10:
            raise ValueError("Câu hỏi nghiên cứu cần tối thiểu 10 ký tự.")
        clean_turl = ""
        raw_turl = str(target_url or "").strip()
        if raw_turl and is_safe_public_url(raw_turl)[0]:
            clean_turl = canonicalize_url(raw_turl)[:2048]
        qh = _question_hash(cleaned, target_bucket)
        prio = max(1, min(100, int(priority)))
        ts = now_iso or datetime.now().isoformat(timespec="seconds")

        existing = self.db.fetchone(
            "SELECT question_id, status, priority, target_url FROM research_question_queue WHERE question_hash = ?",
            (qh,),
        )
        if existing is not None:
            qid, cur_status, cur_prio, cur_turl = (
                str(existing[0]),
                str(existing[1]),
                int(existing[2] or 50),
                str(existing[3] or ""),
            )
            upd_prio = max(prio, cur_prio) if cur_status in ("queued", "deferred_no_source", "awaiting_source_approval", "failed") else cur_prio
            upd_turl = cur_turl or clean_turl
            if upd_prio != cur_prio or upd_turl != cur_turl:
                self.db.execute(
                    "UPDATE research_question_queue SET priority = ?, target_url = ?, updated_at = ? WHERE question_id = ?",
                    (upd_prio, upd_turl, ts, qid),
                )
            return {
                "question_id": qid,
                "status": cur_status,
                "deduplicated": True,
                "target_bucket": target_bucket,
                "target_url": upd_turl,
                "question_text": cleaned,
            }

        qid = f"RQ-{datetime.now().strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"
        self.db.execute(
            """
            INSERT INTO research_question_queue
            (question_id, question_hash, question_text, target_bucket, origin, priority, status,
             attempts, max_attempts, created_at, updated_at, target_url)
            VALUES (?, ?, ?, ?, ?, ?, 'queued', 0, ?, ?, ?, ?)
            """,
            (qid, qh, cleaned, target_bucket, origin, prio, max(1, min(5, int(max_attempts))), ts, ts, clean_turl),
        )
        return {
            "question_id": qid,
            "status": "queued",
            "deduplicated": False,
            "target_bucket": target_bucket,
            "origin": origin,
            "priority": prio,
            "target_url": clean_turl,
            "question_text": cleaned,
        }

    def release_stale_running(self, *, now_iso: str = "", stale_minutes: int = STALE_RUNNING_MINUTES) -> int:
        """Tự giải phóng bản ghi `running` bị treo quá `stale_minutes` phút về `queued`."""
        ref_dt = datetime.fromisoformat(now_iso[:19]) if now_iso else datetime.now()
        cutoff_iso = (ref_dt - timedelta(minutes=max(1, int(stale_minutes)))).isoformat(timespec="seconds")
        now_s = ref_dt.isoformat(timespec="seconds")
        stale_rows = self.db.fetchall(
            "SELECT question_id FROM research_question_queue WHERE status = 'running' AND updated_at <= ?",
            (cutoff_iso,),
        )
        if not stale_rows:
            return 0
        note = f"Tự giải phóng trạng thái running quá hạn (>{int(stale_minutes)} phút)."
        for (qid,) in stale_rows:
            self.db.execute(
                """
                UPDATE research_question_queue
                SET status = 'queued',
                    last_error = CASE WHEN last_error = '' THEN ? ELSE last_error END,
                    updated_at = ?
                WHERE question_id = ? AND status = 'running'
                """,
                (note, now_s, str(qid)),
            )
        return len(stale_rows)

    def count_runs_on_date(self, day_prefix: str) -> int:
        row = self.db.fetchone(
            "SELECT COUNT(*) FROM research_question_queue WHERE last_run_at LIKE ?",
            (f"{day_prefix[:10]}%",),
        )
        return int(row[0] or 0) if row else 0

    def pick_next_questions(self, *, limit: int = 3, now_iso: str = "") -> list[dict[str, Any]]:
        """Lấy tối đa `limit` câu hỏi đến hạn chạy (gồm cả `failed` retry), rải round-robin theo bucket tránh starvation."""
        ref = now_iso or datetime.now().isoformat(timespec="seconds")
        lim = max(1, min(HARD_MAX_QUESTIONS_PER_DAY, int(limit)))
        pool_lim = min(80, lim * 8)
        rows = self.db.fetchall(
            """
            SELECT question_id, question_text, target_bucket, origin, priority, status, attempts, max_attempts, target_url
            FROM research_question_queue
            WHERE (
                status = 'queued'
                OR (status IN ('deferred_no_source', 'awaiting_source_approval', 'failed')
                    AND (next_retry_at = '' OR next_retry_at <= ?))
            )
              AND attempts < max_attempts
            ORDER BY priority DESC, created_at ASC
            LIMIT ?
            """,
            (ref, pool_lim),
        )
        items = [
            {
                "question_id": str(r[0]),
                "question_text": str(r[1]),
                "target_bucket": str(r[2]),
                "origin": str(r[3]),
                "priority": int(r[4] or 50),
                "status": str(r[5]),
                "attempts": int(r[6] or 0),
                "max_attempts": int(r[7] or 3),
                "target_url": str(r[8] or ""),
            }
            for r in rows
        ]
        if len(items) <= 1 or lim == 1:
            return items[:lim]
        # Round-robin theo bucket theo thứ tự ưu tiên bucket có câu hỏi priority cao nhất trước
        by_bucket: dict[str, list[dict[str, Any]]] = {}
        bucket_order: list[str] = []
        for it in items:
            b = it["target_bucket"]
            if b not in by_bucket:
                by_bucket[b] = []
                bucket_order.append(b)
            by_bucket[b].append(it)
        picked: list[dict[str, Any]] = []
        while len(picked) < lim and bucket_order:
            next_order: list[str] = []
            for b in bucket_order:
                if len(picked) >= lim:
                    break
                lst = by_bucket[b]
                if lst:
                    picked.append(lst.pop(0))
                if lst:
                    next_order.append(b)
            bucket_order = next_order
        return picked

    def update_status(
        self,
        question_id: str,
        *,
        status: QuestionStatus,
        priority: int | None = None,
        increment_attempts: bool = False,
        reset_attempts: bool | None = None,
        approved_urls_fetched: int | None = None,
        new_domains_queued: int | None = None,
        staged_candidate_id: str | None = None,
        last_error: str | None = None,
        last_run_at: str | None = None,
        next_retry_at: str | None = None,
        now_iso: str = "",
    ) -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT status, attempts, max_attempts, priority, approved_urls_fetched, new_domains_queued, staged_candidate_id, last_error, last_run_at, next_retry_at FROM research_question_queue WHERE question_id = ?",
            (question_id,),
        )
        if row is None:
            raise KeyError(f"Không tìm thấy question_id '{question_id}'.")
        prev_status = str(row[0] or "")
        prev_att = int(row[1] or 0)
        prev_max_att = int(row[2] or 3)
        ts = now_iso or datetime.now().isoformat(timespec="seconds")
        auto_reset = (
            reset_attempts is None
            and status == "queued"
            and not increment_attempts
            and (
                prev_status in ("skipped", "failed")
                or (prev_status in ("deferred_no_source", "awaiting_source_approval") and prev_att >= prev_max_att)
            )
        )
        if reset_attempts is True or auto_reset:
            new_att = 0
        else:
            new_att = prev_att + (1 if increment_attempts else 0)
        new_prio = max(1, min(100, int(priority))) if priority is not None else int(row[3] or 50)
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
                int(approved_urls_fetched if approved_urls_fetched is not None else (row[4] or 0)),
                int(new_domains_queued if new_domains_queued is not None else (row[5] or 0)),
                str(staged_candidate_id if staged_candidate_id is not None else (row[6] or ""))[:64],
                str(last_error if last_error is not None else (row[7] or ""))[:400],
                str(last_run_at if last_run_at is not None else (row[8] or ""))[:64],
                str(next_retry_at if next_retry_at is not None else (row[9] or ""))[:64],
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
                   staged_candidate_id, last_error, created_at, updated_at, last_run_at, next_retry_at, target_url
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
                "target_url": r[16] or "",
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
    provider: SearchProviderName = "auto",
    include_domains: list[str] | tuple[str, ...] | None = None,
    exclude_domains: list[str] | tuple[str, ...] | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Ủy quyền sang chuỗi tự động fallback 3 API hợp pháp (`tavily -> gemini_grounding -> searxng`)."""
    return search_web_with_fallback(
        query,
        max_results=max_results,
        provider=provider,
        include_domains=include_domains,
        exclude_domains=exclude_domains,
        http_client=http_client,
    )


def _is_homepage_or_root_url(url: str) -> bool:
    """Trả True nếu URL là trang chủ gốc (`/` hoặc rỗng/index mặc định không có query định danh)."""
    parsed = urlparse(str(url or "").strip())
    path = (parsed.path or "/").strip().lower()
    if path in ("", "/", "/index.html", "/index.htm", "/index.php", "/default.aspx", "/home", "/trang-chu"):
        return not bool((parsed.query or "").strip())
    return False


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


def _match_approved_source(
    hostname: str,
    host_to_src: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    """Khớp chính xác hostname, hoặc subdomain chính thức của host `.gov.vn`/`chinhphu.vn`/`quochoi.vn` đã duyệt."""
    nh = normalize_hostname(hostname)
    if not nh:
        return None
    if nh in host_to_src:
        return host_to_src[nh]
    for allowed_h, src in host_to_src.items():
        if is_hostname_allowed(nh, (allowed_h,)):
            return src
    return None


def _extract_embedded_target_url(q_item: dict[str, Any]) -> str:
    direct = str(q_item.get("target_url") or "").strip()
    if direct and is_safe_public_url(direct)[0]:
        return canonicalize_url(direct)
    if str(q_item.get("origin") or "") == "refresh_superseded":
        m = _URL_IN_TEXT_RE.search(str(q_item.get("question_text") or ""))
        if m:
            cand = m.group(0).rstrip(".,;:")
            if is_safe_public_url(cand)[0]:
                return canonicalize_url(cand)
    return ""


def _process_single_question(
    *,
    q_item: dict[str, Any],
    qstore: ResearchQuestionQueueStore,
    src_queue: WebSourceApprovalQueueStore,
    rt_cfg: dict[str, Any],
    db: DualDatabaseAdapter,
    max_pages: int,
    use_open_search_api: bool,
    search_provider: SearchProviderName,
    http_client: httpx.Client | None,
    dns_resolver: Callable[[str, int], list[str]] | None,
    now_dt: datetime,
    robots_cache: dict[str, dict[str, Any]] | None = None,
    blocked_hosts: set[str] | None = None,
    last_host_fetch_at: dict[str, float] | None = None,
    cooldown_days: int = RESTRICTED_COOLDOWN_DAYS,
) -> dict[str, Any]:
    qid = q_item["question_id"]
    qtext = q_item["question_text"]
    bucket = q_item["target_bucket"]
    now_iso = now_dt.isoformat(timespec="seconds")
    retry_iso = (now_dt + timedelta(hours=DEFAULT_RETRY_DELAY_HOURS)).isoformat(timespec="seconds")
    cycle_blocked = blocked_hosts if blocked_hosts is not None else set()
    reg_store = WebCrawlRegistryStore(adapter=db)

    # Đánh dấu `running` trong suốt phiên xử lý; nếu ngoại lệ bất ngờ, hạ về `failed` có `next_retry_at`
    qstore.update_status(qid, status="running", last_run_at=now_iso, now_iso=now_iso)
    try:
        return _execute_single_question_body(
            q_item=q_item,
            qstore=qstore,
            src_queue=src_queue,
            reg_store=reg_store,
            rt_cfg=rt_cfg,
            db=db,
            max_pages=max_pages,
            use_open_search_api=use_open_search_api,
            search_provider=search_provider,
            http_client=http_client,
            dns_resolver=dns_resolver,
            now_dt=now_dt,
            now_iso=now_iso,
            retry_iso=retry_iso,
            robots_cache=robots_cache,
            cycle_blocked=cycle_blocked,
            last_host_fetch_at=last_host_fetch_at,
            cooldown_days=cooldown_days,
        )
    except Exception as exc:
        err_note = f"{type(exc).__name__}: {str(exc)[:300]}"
        logger.warning("Lỗi không mong đợi khi xử lý câu hỏi %s: %s", qid, err_note)
        qstore.update_status(
            qid,
            status="failed",
            increment_attempts=True,
            last_error=err_note[:380],
            last_run_at=now_iso,
            next_retry_at=retry_iso,
            now_iso=now_iso,
        )
        return {"question_id": qid, "status": "failed", "target_bucket": bucket, "error": err_note}


def _execute_single_question_body(
    *,
    q_item: dict[str, Any],
    qstore: ResearchQuestionQueueStore,
    src_queue: WebSourceApprovalQueueStore,
    reg_store: WebCrawlRegistryStore,
    rt_cfg: dict[str, Any],
    db: DualDatabaseAdapter,
    max_pages: int,
    use_open_search_api: bool,
    search_provider: SearchProviderName,
    http_client: httpx.Client | None,
    dns_resolver: Callable[[str, int], list[str]] | None,
    now_dt: datetime,
    now_iso: str,
    retry_iso: str,
    robots_cache: dict[str, dict[str, Any]] | None,
    cycle_blocked: set[str],
    last_host_fetch_at: dict[str, float] | None,
    cooldown_days: int,
) -> dict[str, Any]:
    qid = q_item["question_id"]
    qtext = q_item["question_text"]
    bucket = q_item["target_bucket"]

    host_to_src, bucket_seeds = _collect_approved_hosts_and_seeds(rt_cfg, bucket)
    urls_to_fetch: list[tuple[str, str]] = []
    seen_fetch: set[str] = set()
    seen_search_urls: set[str] = set()
    fetch_errors: list[str] = []
    new_domains_queued = 0
    discovery_code = "skipped"

    def _enqueue_if_fetchable(canon_url: str, src_id: str) -> bool:
        if canon_url in seen_fetch or len(urls_to_fetch) >= max_pages:
            return False
        if _is_homepage_or_root_url(canon_url):
            fetch_errors.append(f"SkippedHomepageHit({canon_url})")
            seen_fetch.add(canon_url)
            return False
        h = normalize_hostname(urlparse(canon_url).hostname or "")
        if h in cycle_blocked or reg_store.is_host_in_restricted_cooldown(h, now_dt=now_dt, cooldown_days=cooldown_days):
            cycle_blocked.add(h)
            fetch_errors.append(f"HostRestrictedCooldown({h})")
            seen_fetch.add(canon_url)
            return False
        if reg_store.is_url_in_restricted_cooldown(compute_url_hash(canon_url), now_dt=now_dt, cooldown_days=cooldown_days):
            fetch_errors.append(f"UrlRestrictedCooldown({canon_url})")
            seen_fetch.add(canon_url)
            return False
        seen_fetch.add(canon_url)
        urls_to_fetch.append((canon_url, src_id))
        return True

    def _consume_search_hits(sres: dict[str, Any], *, queue_unapproved: bool) -> None:
        nonlocal new_domains_queued
        prov_label = str(sres.get("provider") or "search_api")
        for hit in sres.get("hits") or []:
            u = str(hit.get("url") or "").strip()
            if not u or not is_safe_public_url(u)[0]:
                continue
            canon = canonicalize_url(u)
            if canon in seen_search_urls:
                continue
            seen_search_urls.add(canon)
            h = normalize_hostname(urlparse(canon).hostname or "")
            matched = _match_approved_source(h, host_to_src)
            if matched is not None:
                _enqueue_if_fetchable(canon, str(matched["id"]))
            elif queue_unapproved:
                try:
                    sub = src_queue.submit_candidate(
                        topic_query=qtext,
                        target_bucket=bucket,
                        seed_urls=[canon],
                        snippet_preview=f"{hit.get('title', '')} — {hit.get('snippet', '')}".strip(" —"),
                        discovery_provider=prov_label,
                        rationale=f"Tự động phát hiện từ câu hỏi `{qid}` (chờ duyệt tay trước khi tải).",
                    )
                    if not sub.get("deduplicated"):
                        new_domains_queued += 1
                except Exception as exc:
                    logger.debug("Bỏ qua nguồn ứng viên không hợp lệ '%s': %s", canon, exc)

    # 0) Ưu tiên fetch trực tiếp `target_url` (đặc biệt cho câu hỏi `refresh_superseded`)
    embedded_url = _extract_embedded_target_url(q_item)
    if embedded_url:
        emb_host = normalize_hostname(urlparse(embedded_url).hostname or "")
        emb_src = _match_approved_source(emb_host, host_to_src)
        if emb_src is not None:
            _enqueue_if_fetchable(embedded_url, str(emb_src["id"]))

    # A) Tìm kiếm 2 pha qua API hợp pháp:
    #    - Pha 1 (Tavily `include_domains`): ưu tiên domain đã duyệt (không nằm trong cooldown 403)
    #    - Pha 2 (mở + `exclude_domains` MXH rác): chạy khi Pha 1 chưa đủ hit approved (< min(2, max_pages))
    if use_open_search_api and not (q_item.get("origin") == "refresh_superseded" and urls_to_fetch):
        configured_provs = get_configured_search_providers()
        can_tavily_pass1 = "tavily" in configured_provs and search_provider in ("auto", "tavily")
        eligible_approved_hosts = [
            h
            for h in sorted(host_to_src.keys())
            if h not in cycle_blocked
            and not reg_store.is_host_in_restricted_cooldown(h, now_dt=now_dt, cooldown_days=cooldown_days)
        ]
        pass1_ok = False
        if can_tavily_pass1 and eligible_approved_hosts:
            sres_p1 = search_web_via_official_api(
                qtext,
                max_results=6,
                provider="tavily",
                include_domains=eligible_approved_hosts,
                exclude_domains=DEFAULT_EXCLUDED_SEARCH_DOMAINS,
                http_client=http_client,
            )
            pass1_ok = bool(sres_p1.get("ok"))
            discovery_code = "ok" if pass1_ok else str(sres_p1.get("error_code") or "DiscoveryUnavailable")
            if pass1_ok:
                _consume_search_hits(sres_p1, queue_unapproved=False)

        if len(urls_to_fetch) < min(2, max_pages):
            sres_p2 = search_web_via_official_api(
                qtext,
                max_results=6,
                provider=search_provider,
                exclude_domains=DEFAULT_EXCLUDED_SEARCH_DOMAINS,
                http_client=http_client,
            )
            if sres_p2.get("ok"):
                discovery_code = "ok"
                _consume_search_hits(sres_p2, queue_unapproved=True)
            elif not pass1_ok:
                discovery_code = str(sres_p2.get("error_code") or "DiscoveryUnavailable")

    # B) CHỈ bổ sung deep seed URLs (tuyệt đối KHÔNG nhồi trang chủ gốc `/`) khi tắt open search API
    #    hoặc toàn bộ chuỗi Search API không khả dụng (`DiscoveryUnavailable`), tránh đầu độc Staging bằng rác trang chủ.
    if (not use_open_search_api) or discovery_code == "DiscoveryUnavailable":
        for su, sid in bucket_seeds:
            if len(urls_to_fetch) >= max_pages:
                break
            canon = canonicalize_url(su)
            if _is_homepage_or_root_url(canon):
                continue
            _enqueue_if_fetchable(canon, sid)

    # C) Thu thập fail-closed + làm sạch + quét trượt toàn văn SK-18
    synth_inputs: list[SynthesisSourceInput] = []
    for target_url, sid in urls_to_fetch[:max_pages]:
        thost = normalize_hostname(urlparse(target_url).hostname or "")
        if thost in cycle_blocked:
            fetch_errors.append(f"HostRestrictedCooldown({thost})")
            continue
        try:
            fres = fetch_authorized_url_fail_closed(
                target_url,
                allowlist_cfg=rt_cfg,
                source_id=sid,
                db=db,
                http_client=http_client,
                dns_resolver=dns_resolver,
                robots_cache=robots_cache,
                last_host_fetch_at=last_host_fetch_at,
                now_iso=now_iso,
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
                else:
                    fetch_errors.append(f"EmptyContent({target_url}, len={len(san['clean_markdown'])})")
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
        except AccessRestrictedError as exc:
            if thost:
                cycle_blocked.add(thost)
            fetch_errors.append(f"{exc.error_code}: {str(exc)[:100]}")
        except DeepResearchError as exc:
            fetch_errors.append(f"{exc.error_code}: {str(exc)[:100]}")
        except Exception as exc:
            fetch_errors.append(f"{type(exc).__name__}: {str(exc)[:100]}")

    # D) Tổng hợp trích xuất tất định (3 vòng + relevance gate) -> Evergreen Markdown -> `knowledge_staging_buffer`
    relevance_mismatch_note = ""
    if synth_inputs:
        syn = synthesize_evergreen_markdown_bundle(
            topic_query=qtext,
            target_bucket=bucket,
            sources=synth_inputs,
            stage_to_buffer=True,
            require_topic_relevance=True,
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
                now_iso=now_iso,
            )
            return {
                "question_id": qid,
                "status": "completed",
                "target_bucket": bucket,
                "discovery": discovery_code,
                "synthesis_mode": str(syn.get("synthesis_mode") or "extractive_deterministic"),
                "approved_urls_fetched": len(synth_inputs),
                "new_domains_queued": new_domains_queued,
                "staged_candidate_id": staged_cid,
            }
        err_code = str(syn.get("error_code") or "")
        err_msg = str(syn.get("reason") or err_code or "synthesis_failed")
        if err_code == "TopicRelevanceMismatch":
            relevance_mismatch_note = err_msg
            fetch_errors.append(f"TopicRelevanceMismatch: {err_msg[:140]}")
        else:
            qstore.update_status(
                qid,
                status="failed",
                increment_attempts=True,
                approved_urls_fetched=len(synth_inputs),
                new_domains_queued=new_domains_queued,
                last_error=err_msg[:380],
                last_run_at=now_iso,
                next_retry_at=retry_iso,
                now_iso=now_iso,
            )
            return {"question_id": qid, "status": "failed", "discovery": discovery_code, "error": err_msg}

    if new_domains_queued > 0 or relevance_mismatch_note:
        parts: list[str] = []
        if new_domains_queued > 0:
            parts.append(f"Đã đưa {new_domains_queued} domain mới vào hàng chờ duyệt Tab 3.")
        if relevance_mismatch_note:
            parts.append("Nguồn đã duyệt không đủ liên quan chủ đề — chờ bổ sung/duyệt nguồn chi tiết.")
        if fetch_errors:
            parts.append(f"Chi tiết: {'; '.join(fetch_errors)}")
        status_note = " ".join(parts)[:380]
        # KHÔNG đốt `attempts` khi đang chờ người dùng duyệt nguồn Tab 3
        qstore.update_status(
            qid,
            status="awaiting_source_approval",
            increment_attempts=False,
            approved_urls_fetched=len(synth_inputs),
            new_domains_queued=new_domains_queued,
            last_error=status_note,
            last_run_at=now_iso,
            next_retry_at=retry_iso,
            now_iso=now_iso,
        )
        return {
            "question_id": qid,
            "status": "awaiting_source_approval",
            "target_bucket": bucket,
            "discovery": discovery_code,
            "new_domains_queued": new_domains_queued,
            "note": status_note,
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
        now_iso=now_iso,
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
    robots_cache: dict[str, dict[str, Any]] | None = None,
    blocked_hosts: set[str] | None = None,
    last_host_fetch_at: dict[str, float] | None = None,
    cooldown_days: int = RESTRICTED_COOLDOWN_DAYS,
) -> dict[str, int]:
    """Chạy conditional GET cho tối đa `limit` URL đến hạn; đổi hash -> tự xếp câu hỏi nghiên cứu lại kèm `target_url`."""
    summary = {"checked": 0, "not_modified_304": 0, "superseded_requeued": 0, "restricted_stopped": 0, "errors": 0}
    if not rt_cfg.get("enabled", False):
        return summary
    cycle_blocked = blocked_hosts if blocked_hosts is not None else set()
    reg_store = WebCrawlRegistryStore(adapter=db)
    now_iso = now_dt.isoformat(timespec="seconds")
    due = scan_due_periodic_refreshes(db=db, now=now_dt, limit=max(1, min(10, int(limit))))
    for item in due.get("items") or []:
        ihost = normalize_hostname(urlparse(str(item.get("canonical_url") or "")).hostname or "")
        if ihost in cycle_blocked or reg_store.is_host_in_restricted_cooldown(ihost, now_dt=now_dt, cooldown_days=cooldown_days):
            cycle_blocked.add(ihost)
            summary["restricted_stopped"] += 1
            continue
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
                robots_cache=robots_cache,
                last_host_fetch_at=last_host_fetch_at,
                now_iso=now_iso,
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
                    new_etag=str(fres.get("etag") or ""),
                    new_last_modified=str(fres.get("last_modified") or ""),
                    sk18_blocked=bool(san.get("quarantined")),
                    db=db,
                    now=now_dt,
                )
                if act.get("action") == "marked_superseded_resynthesis_required":
                    summary["superseded_requeued"] += 1
                    tb = item["target_bucket"] if item["target_bucket"] in VALID_RAG_BUCKETS else "kb_vietnam_laws"
                    c_url = str(item["canonical_url"])
                    label = str(item.get("title") or "").strip()
                    q_txt = f"Cập nhật nội dung mới thay đổi tại {label} ({c_url})" if label else f"Cập nhật nội dung mới thay đổi tại {c_url}"
                    qstore.enqueue_question(
                        question_text=q_txt,
                        target_bucket=tb,
                        origin="refresh_superseded",
                        priority=85,
                        target_url=c_url,
                        now_iso=now_iso,
                    )
                elif act.get("action") == "extended_not_modified":
                    summary["not_modified_304"] += 1
                elif act.get("action") == "quarantined_sk18":
                    summary["errors"] += 1
        except DeepResearchError as exc:
            if exc.error_code == "AccessRestrictedError":
                if ihost:
                    cycle_blocked.add(ihost)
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
    search_provider: SearchProviderName = "auto",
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
    ref_iso = ref_dt.isoformat(timespec="seconds")

    rt_cfg = src_queue.build_runtime_allowlist(base_cfg=base_allowlist_cfg, enable_approved_db_sources=True)
    approved_sources_count = sum(1 for s in (rt_cfg.get("sources") or []) if s.get("enabled", False))
    configured_providers = get_configured_search_providers(settings)
    search_api_configured = bool(configured_providers)

    if dry_run:
        # Strict read-only: KHÔNG ghi/replenish `research_question_queue` khi `dry_run=True`
        cur_counts = qstore.summary_counts()
        ran_today = qstore.count_runs_on_date(day_prefix)
        remaining = max(0, daily_cap - ran_today)
        picked_preview = qstore.pick_next_questions(limit=remaining, now_iso=ref_iso) if remaining > 0 else []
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
            "configured_search_providers": configured_providers,
            "replenished_count": 0,
            "would_replenish": int(cur_counts.get("queued", 0)) < daily_cap * 2,
            "planned_questions": picked_preview,
            "queue_counts": cur_counts,
            "hardware_fit": hw_fit,
        }

    # Giải phóng bản ghi `running` treo quá 30 phút & tự bổ sung câu hỏi nếu `queued` mỏng (CHỈ khi live run)
    stale_released = qstore.release_stale_running(now_iso=ref_iso, stale_minutes=STALE_RUNNING_MINUTES)
    cur_counts = qstore.summary_counts()
    replenished = {"added_count": 0, "added": []}
    if int(cur_counts.get("queued", 0)) < daily_cap * 2:
        replenished = replenish_research_question_queue(db=adapter, max_new_questions=max(4, daily_cap * 2))

    ran_today = qstore.count_runs_on_date(day_prefix)
    remaining = max(0, daily_cap - ran_today)
    picked = qstore.pick_next_questions(limit=remaining, now_iso=ref_iso) if remaining > 0 else []

    owns_client = http_client is None
    shared_client = http_client or httpx.Client(
        timeout=20.0,
        headers={"User-Agent": DEFAULT_USER_AGENT},
        verify=_build_strict_ssl_context(),
    )
    robots_cache: dict[str, dict[str, Any]] = {}
    blocked_hosts: set[str] = set()
    last_host_fetch_at: dict[str, float] = {}

    processed: list[dict[str, Any]] = []
    staged_ids: list[str] = []
    total_new_domains = 0
    try:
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
                http_client=shared_client,
                dns_resolver=dns_resolver,
                now_dt=ref_dt,
                robots_cache=robots_cache,
                blocked_hosts=blocked_hosts,
                last_host_fetch_at=last_host_fetch_at,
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
                http_client=shared_client,
                dns_resolver=dns_resolver,
                now_dt=ref_dt,
                limit=5,
                robots_cache=robots_cache,
                blocked_hosts=blocked_hosts,
                last_host_fetch_at=last_host_fetch_at,
            )
            if run_due_refreshes and (time.perf_counter() - t0) < time_cap
            else {"checked": 0, "not_modified_304": 0, "superseded_requeued": 0, "restricted_stopped": 0, "errors": 0}
        )
    finally:
        if owns_client:
            shared_client.close()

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
        "configured_search_providers": configured_providers,
        "replenished_count": int(replenished.get("added_count", 0)),
        "stale_running_released": stale_released,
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
