"""Cầu nối tiếp nhận tri thức từ Sidecar Crawler Worker (Giai đoạn 2 — Fail-Closed Allowlist + SK-18).

Mọi tài liệu thu từ `services/crawler-worker/` (chỉ website/RSS/Sitemap/API được cấp phép):
1. Kiểm tra chống SSRF (`http(s)` công khai, chặn `localhost`/loopback/RFC1918/link-local/metadata).
2. Kiểm tra **Fail-Closed Allowlist** từ `configs/authorized_web_sources.yaml` (cấm tuyệt đối domain ngoài danh sách
   hoặc khi `enabled: false`).
3. Chuẩn hóa tiếng Việt TCVN 6909:2001 (Unicode NFC) & lọc nhiễu (`filter_noisy_rag_chunks`).
4. Khử trùng lặp bền vững bằng `web_crawl_registry` (`url_hash` + `content_hash`, tương tự `uniqueKey` của Crawlee v4).
5. Kiểm duyệt qua các **cổng cứng của Agent 13 (`SK-18`)**: chặn Knowledge Poisoning, Prompt Injection, Secret, PII.
6. Chỉ đẩy vào **`knowledge_staging_buffer`** (`entry_type='rag_fact'`, chờ bạn duyệt tại Tab 3 / Telegram `08:30`) —
   **KHÔNG BAO GIỜ** ghi thẳng vào 7 kho RAG (`rag_chunks`) chưa qua phê duyệt.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import ipaddress
import logging
from pathlib import Path
import re
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field
import yaml

from src.core.settings import PROJECT_ROOT
from src.core.telemetry import record_trace_event
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import filter_noisy_rag_chunks
from src.knowledge.staging_memory import CATEGORY_LABELS, KnowledgeStagingStore

logger = logging.getLogger("iso_agent.web_staging_bridge")

DEFAULT_ALLOWLIST_PATH = PROJECT_ROOT / "configs" / "authorized_web_sources.yaml"

VALID_RAG_BUCKETS: tuple[str, ...] = (
    "kb_iso_standards",
    "kb_productivity_tools",
    "kb_conformity_regulations",
    "kb_training_audit",
    "kb_doc_control_and_ims",
    "kb_formatting_tcvn6909",
    "kb_vietnam_laws",
)

ALLOWED_CRAWLER_MODES: tuple[str, ...] = (
    "http_cheerio",
    "playwright",
    "sitemap",
    "rss",
    "json_api",
)

_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (
    ".local",
    ".localhost",
    ".internal",
    ".localdomain",
    ".home.arpa",
)
_BLOCKED_EXACT_HOSTS: frozenset[str] = frozenset(
    {
        "localhost",
        "ip6-localhost",
        "ip6-loopback",
        "metadata.google.internal",
        "metadata",
    }
)


def normalize_hostname(hostname: str) -> str:
    """Chuẩn hóa hostname (tương đương `normalizeHostname` của Crawlee v4): chữ thường, bỏ dấu `.` gốc, hỗ trợ IDNA."""
    raw = (hostname or "").strip().lower().rstrip(".")
    if not raw:
        return ""
    # Bỏ ngoặc vuông của IPv6 literal như [::1]
    if raw.startswith("[") and raw.endswith("]"):
        raw = raw[1:-1]
    try:
        return raw.encode("idna").decode("ascii").lower()
    except Exception:
        return raw


def canonicalize_url(url: str) -> str:
    """Chuẩn hóa URL cơ bản (bỏ fragment `#...`, chuẩn hóa scheme/hostname) để tạo `url_hash` ổn định."""
    parsed = urlparse((url or "").strip())
    scheme = (parsed.scheme or "").lower()
    host = normalize_hostname(parsed.hostname or "")
    port = parsed.port
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = host if (port is None or default_port) else f"{host}:{port}"
    path = parsed.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query = f"?{parsed.query}" if parsed.query else ""
    return f"{scheme}://{netloc}{path}{query}"


def compute_url_hash(url: str) -> str:
    return hashlib.sha256(canonicalize_url(url).encode("utf-8")).hexdigest()[:32]


def compute_content_hash(text: str) -> str:
    norm = re.sub(r"\s+", " ", normalize_tcvn6909(text or "")).strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


def is_safe_public_url(url: str) -> tuple[bool, str]:
    """Kiểm tra URL `http(s)` công khai an toàn, chặn SSRF tới localhost/IP nội bộ/cloud metadata."""
    raw = (url or "").strip()
    if not raw or len(raw) > 2048:
        return False, "URL rỗng hoặc vượt quá 2,048 ký tự."
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        return False, f"Scheme '{parsed.scheme}' không hợp lệ (chỉ cho phép http/https)."
    if parsed.username or parsed.password:
        return False, "Cấm nhúng thông tin đăng nhập (user:pass@) trong URL."
    host = normalize_hostname(parsed.hostname or "")
    if not host:
        return False, "URL thiếu hostname."
    if host in _BLOCKED_EXACT_HOSTS or any(host.endswith(suf) for suf in _BLOCKED_HOST_SUFFIXES):
        return False, f"Hostname nội bộ '{host}' bị chặn (bảo vệ SSRF)."
    try:
        ip = ipaddress.ip_address(host)
        if (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        ):
            return False, f"Địa chỉ IP không công khai '{host}' bị chặn (bảo vệ SSRF)."
    except ValueError:
        # Không phải IP literal -> kiểm tra có ít nhất 1 dấu chấm (tránh single-label intranet host)
        if "." not in host:
            return False, f"Hostname nội bộ '{host}' không phải tên miền công khai."
    return True, ""


def load_authorized_web_sources(config_path: Path | None = None) -> dict[str, Any]:
    """Đọc `configs/authorized_web_sources.yaml` (fail-closed: nếu thiếu/lỗi trả `enabled: False, sources: []`)."""
    path = config_path or DEFAULT_ALLOWLIST_PATH
    fallback: dict[str, Any] = {
        "version": "1.0",
        "enabled": False,
        "defaults": {
            "user_agent": "ISOAgentPlatform-ResearchBot/0.3 (+authorized-allowlist)",
            "respect_robots_txt": True,
            "min_crawl_delay_secs": 2.0,
            "max_requests_per_minute": 15,
            "max_concurrency": 2,
            "max_pages_per_source_per_run": 30,
            "max_document_chars": 120000,
            "request_timeout_secs": 25,
            "reject_http_statuses": [401, 403, 407, 451],
            "staging_ttl_days": 7,
        },
        "sources": [],
    }
    if not path.is_file():
        return fallback
    try:
        loaded = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(loaded, dict):
            return fallback
    except Exception as exc:
        logger.warning("Không đọc được allowlist '%s' (giữ fail-closed): %s", path, exc)
        return fallback

    merged_defaults = {**fallback["defaults"], **(loaded.get("defaults") or {})}
    # Cưỡng chế các ngưỡng an toàn tối thiểu (không cho hạ crawl delay < 1.0s hoặc tắt robots.txt mặc định)
    merged_defaults["min_crawl_delay_secs"] = max(1.0, float(merged_defaults.get("min_crawl_delay_secs", 2.0)))
    merged_defaults["max_requests_per_minute"] = max(1, min(60, int(merged_defaults.get("max_requests_per_minute", 15))))
    merged_defaults["max_concurrency"] = max(1, min(4, int(merged_defaults.get("max_concurrency", 2))))
    merged_defaults["respect_robots_txt"] = True  # Bắt buộc tuân thủ robots.txt

    raw_sources = loaded.get("sources") or []
    clean_sources: list[dict[str, Any]] = []
    if isinstance(raw_sources, list):
        for s in raw_sources:
            if not isinstance(s, dict):
                continue
            sid = str(s.get("id") or "").strip()
            if not sid:
                continue
            hosts = [normalize_hostname(h) for h in (s.get("allowed_hostnames") or []) if str(h).strip()]
            tb = str(s.get("target_bucket") or "kb_vietnam_laws").strip()
            if tb not in VALID_RAG_BUCKETS:
                tb = "kb_vietnam_laws"
            mode = str(s.get("mode") or "http_cheerio").strip()
            if mode not in ALLOWED_CRAWLER_MODES:
                mode = "http_cheerio"
            cat = str(s.get("knowledge_category") or "domain_best_practice").strip()
            if cat not in CATEGORY_LABELS:
                cat = "domain_best_practice"
            clean_sources.append(
                {
                    "id": sid,
                    "name": str(s.get("name") or sid)[:160],
                    "enabled": bool(s.get("enabled", False)),
                    "mode": mode,
                    "allowed_hostnames": sorted({h for h in hosts if h}),
                    "seed_urls": [str(u).strip() for u in (s.get("seed_urls") or []) if str(u).strip()],
                    "include_patterns": [str(p) for p in (s.get("include_patterns") or []) if str(p).strip()],
                    "exclude_patterns": [str(p) for p in (s.get("exclude_patterns") or []) if str(p).strip()],
                    "target_bucket": tb,
                    "knowledge_category": cat,
                    "license_note": str(s.get("license_note") or "")[:300],
                    "max_pages": max(1, min(200, int(s.get("max_pages") or merged_defaults["max_pages_per_source_per_run"]))),
                    "min_crawl_delay_secs": max(
                        merged_defaults["min_crawl_delay_secs"],
                        float(s.get("min_crawl_delay_secs") or merged_defaults["min_crawl_delay_secs"]),
                    ),
                    "content_selector": str(s.get("content_selector") or "main, article")[:200],
                    "title_selector": str(s.get("title_selector") or "h1, title")[:200],
                    "date_selector": str(s.get("date_selector") or "time")[:200],
                }
            )
    return {
        "version": str(loaded.get("version") or "1.0"),
        "enabled": bool(loaded.get("enabled", False)),
        "defaults": merged_defaults,
        "sources": clean_sources,
    }


def _matches_pattern(url: str, pattern: str) -> bool:
    pat = (pattern or "").strip()
    if not pat:
        return False
    if pat.startswith("re:"):
        try:
            return bool(re.search(pat[3:], url, re.IGNORECASE))
        except re.error:
            return False
    return pat.lower() in url.lower()


def validate_url_against_allowlist(
    url: str,
    cfg: dict[str, Any],
    source_id: str = "",
) -> tuple[bool, dict[str, Any] | None, str]:
    """Kiểm định **Fail-Closed**: URL bắt buộc công khai + allowlist đang bật + thuộc `allowed_hostnames` của nguồn đang bật."""
    ok_pub, pub_err = is_safe_public_url(url)
    if not ok_pub:
        return False, None, pub_err

    if not cfg.get("enabled", False):
        return False, None, "Allowlist thu thập web đang tắt (`enabled: false` trong configs/authorized_web_sources.yaml)."

    sources = [s for s in (cfg.get("sources") or []) if s.get("enabled", False)]
    if not sources:
        return False, None, "Chưa có nguồn web/API nào được bật (`enabled: true`) trong allowlist."

    host = normalize_hostname(urlparse(url).hostname or "")
    candidates = [s for s in sources if (not source_id or s["id"] == source_id)]
    if source_id and not candidates:
        return False, None, f"Nguồn '{source_id}' không tồn tại hoặc đang tắt trong allowlist."

    for src in candidates:
        allowed_hosts = src.get("allowed_hostnames") or []
        if host not in allowed_hosts:
            continue
        inc = src.get("include_patterns") or []
        exc = src.get("exclude_patterns") or []
        if exc and any(_matches_pattern(url, p) for p in exc):
            return False, src, f"URL khớp mẫu loại trừ (`exclude_patterns`) của nguồn '{src['id']}'."
        if inc and not any(_matches_pattern(url, p) for p in inc):
            return False, src, f"URL không khớp `include_patterns` của nguồn '{src['id']}'."
        return True, src, ""

    return False, None, f"Hostname '{host}' không nằm trong `allowed_hostnames` được cấp phép."


class WebIngestDocument(BaseModel):
    """Một tài liệu chuẩn hóa Markdown gửi từ `services/crawler-worker/` vào hàng chờ duyệt Staging."""

    source_id: str = Field(..., min_length=1, max_length=80)
    url: str = Field(..., min_length=8, max_length=2048)
    title: str = Field(..., min_length=3, max_length=240)
    content_markdown: str = Field(..., min_length=40, max_length=120_000)
    summary_vi: str = Field(default="", max_length=1500)
    target_bucket: str = Field(default="", max_length=64)
    knowledge_category: str = Field(default="", max_length=64)
    published_date: str = Field(default="", max_length=64)
    etag: str = Field(default="", max_length=160)
    last_modified: str = Field(default="", max_length=120)
    crawler_mode: Literal["http_cheerio", "playwright", "sitemap", "rss", "json_api"] = "http_cheerio"
    confidence_score: float = Field(default=0.82, ge=0.0, le=1.0)
    robots_checked: bool = Field(default=True)
    metadata: dict[str, Any] = Field(default_factory=dict)


class WebIngestBatchRequest(BaseModel):
    """Lô tối đa 50 tài liệu do Crawler Worker đẩy lên mỗi lần đồng bộ."""

    worker_run_id: str = Field(default="", max_length=80)
    documents: list[WebIngestDocument] = Field(default_factory=list, max_length=50)


class WebCrawlRegistryStore:
    """Sổ cái URL đã thu thập (`web_crawl_registry` — tương thích SQLite WAL & PostgreSQL Pooler)."""

    def __init__(self, adapter: DualDatabaseAdapter | None = None) -> None:
        self.db = adapter or DualDatabaseAdapter()
        self._init_schema()

    def _init_schema(self) -> None:
        with self.db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS web_crawl_registry (
                    url_hash TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    canonical_url TEXT NOT NULL,
                    hostname TEXT NOT NULL,
                    title TEXT NOT NULL DEFAULT '',
                    content_hash TEXT NOT NULL DEFAULT '',
                    etag TEXT NOT NULL DEFAULT '',
                    last_modified TEXT NOT NULL DEFAULT '',
                    target_bucket TEXT NOT NULL DEFAULT '',
                    candidate_id TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'staged',
                    crawler_mode TEXT NOT NULL DEFAULT 'http_cheerio',
                    note TEXT NOT NULL DEFAULT '',
                    fetched_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_web_registry_source_status
                ON web_crawl_registry(source_id, status, updated_at)
                """
            )

    def get_by_url_hash(self, url_hash: str) -> dict[str, Any] | None:
        row = self.db.fetchone(
            """
            SELECT url_hash, source_id, canonical_url, hostname, title, content_hash, etag,
                   last_modified, target_bucket, candidate_id, status, crawler_mode, note, fetched_at, updated_at
            FROM web_crawl_registry WHERE url_hash = ?
            """,
            (url_hash,),
        )
        if row is None:
            return None
        return {
            "url_hash": row[0],
            "source_id": row[1],
            "canonical_url": row[2],
            "hostname": row[3],
            "title": row[4],
            "content_hash": row[5],
            "etag": row[6],
            "last_modified": row[7],
            "target_bucket": row[8],
            "candidate_id": row[9],
            "status": row[10],
            "crawler_mode": row[11],
            "note": row[12],
            "fetched_at": row[13],
            "updated_at": row[14],
        }

    def upsert_record(
        self,
        *,
        url_hash: str,
        source_id: str,
        canonical_url: str,
        hostname: str,
        title: str,
        content_hash: str,
        etag: str,
        last_modified: str,
        target_bucket: str,
        candidate_id: str,
        status: str,
        crawler_mode: str,
        note: str = "",
        now_iso: str = "",
    ) -> None:
        ts = now_iso or datetime.now().isoformat(timespec="seconds")
        existing = self.db.fetchone("SELECT fetched_at FROM web_crawl_registry WHERE url_hash = ?", (url_hash,))
        if existing is not None:
            self.db.execute(
                """
                UPDATE web_crawl_registry
                SET source_id = ?, canonical_url = ?, hostname = ?, title = ?, content_hash = ?,
                    etag = ?, last_modified = ?, target_bucket = ?, candidate_id = ?, status = ?,
                    crawler_mode = ?, note = ?, updated_at = ?
                WHERE url_hash = ?
                """,
                (
                    source_id[:80],
                    canonical_url[:2048],
                    hostname[:255],
                    title[:240],
                    content_hash[:64],
                    etag[:160],
                    last_modified[:120],
                    target_bucket[:64],
                    candidate_id[:64],
                    status[:32],
                    crawler_mode[:32],
                    note[:400],
                    ts,
                    url_hash,
                ),
            )
        else:
            self.db.execute(
                """
                INSERT INTO web_crawl_registry
                (url_hash, source_id, canonical_url, hostname, title, content_hash, etag,
                 last_modified, target_bucket, candidate_id, status, crawler_mode, note, fetched_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    url_hash,
                    source_id[:80],
                    canonical_url[:2048],
                    hostname[:255],
                    title[:240],
                    content_hash[:64],
                    etag[:160],
                    last_modified[:120],
                    target_bucket[:64],
                    candidate_id[:64],
                    status[:32],
                    crawler_mode[:32],
                    note[:400],
                    ts,
                    ts,
                ),
            )

    def list_records(
        self,
        *,
        limit: int = 50,
        source_id: str = "",
        status: str = "",
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if source_id.strip():
            clauses.append("source_id = ?")
            params.append(source_id.strip())
        if status.strip():
            clauses.append("status = ?")
            params.append(status.strip())
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        lim = max(1, min(int(limit), 200))
        params.append(lim)
        rows = self.db.fetchall(
            f"""
            SELECT url_hash, source_id, canonical_url, hostname, title, content_hash, etag,
                   last_modified, target_bucket, candidate_id, status, crawler_mode, note, fetched_at, updated_at
            FROM web_crawl_registry
            {where_sql}
            ORDER BY updated_at DESC
            LIMIT ?
            """,
            tuple(params),
        )
        return [
            {
                "url_hash": r[0],
                "source_id": r[1],
                "canonical_url": r[2],
                "hostname": r[3],
                "title": r[4],
                "content_hash": r[5],
                "etag": r[6],
                "last_modified": r[7],
                "target_bucket": r[8],
                "candidate_id": r[9],
                "status": r[10],
                "crawler_mode": r[11],
                "note": r[12],
                "fetched_at": r[13],
                "updated_at": r[14],
            }
            for r in rows
        ]


def ingest_web_candidates_to_staging(
    documents: list[WebIngestDocument],
    *,
    worker_run_id: str = "",
    config_path: Path | None = None,
    allowlist_cfg: dict[str, Any] | None = None,
    db: DualDatabaseAdapter | None = None,
    emit_trace: bool = True,
) -> dict[str, Any]:
    """Xác thực Allowlist (fail-closed) + lọc nhiễu + khử trùng + cổng cứng `SK-18` → đưa vào `knowledge_staging_buffer`."""
    from src.agents.learning_governor_agent import (
        evaluate_learning_candidate_policy,
        load_governance_rules,
    )

    cfg = allowlist_cfg if allowlist_cfg is not None else load_authorized_web_sources(config_path=config_path)
    adapter = db or DualDatabaseAdapter()
    registry = WebCrawlRegistryStore(adapter=adapter)
    staging = KnowledgeStagingStore(adapter=adapter)
    gov_rules = load_governance_rules()

    ttl_days = max(1, min(30, int((cfg.get("defaults") or {}).get("staging_ttl_days", 7))))
    max_doc_chars = max(2000, int((cfg.get("defaults") or {}).get("max_document_chars", 120_000)))
    now_dt = datetime.now()
    now_iso = now_dt.isoformat(timespec="seconds")

    staged_count = 0
    duplicate_count = 0
    blocked_allowlist_count = 0
    blocked_policy_count = 0
    noise_skipped_count = 0
    results: list[dict[str, Any]] = []

    for doc in documents:
        if not doc.robots_checked:
            blocked_allowlist_count += 1
            results.append(
                {
                    "url": doc.url,
                    "source_id": doc.source_id,
                    "status": "rejected_allowlist",
                    "reason": "Bắt buộc xác nhận đã kiểm tra `robots.txt` (`robots_checked=true`).",
                }
            )
            continue

        ok_allow, src_cfg, allow_err = validate_url_against_allowlist(doc.url, cfg, source_id=doc.source_id)
        if not ok_allow or src_cfg is None:
            blocked_allowlist_count += 1
            results.append(
                {
                    "url": doc.url,
                    "source_id": doc.source_id,
                    "status": "rejected_allowlist",
                    "reason": allow_err,
                }
            )
            continue

        canon_url = canonicalize_url(doc.url)
        host = normalize_hostname(urlparse(canon_url).hostname or "")
        url_h = compute_url_hash(canon_url)
        clean_title = normalize_tcvn6909(doc.title).strip()[:220]
        clean_md = normalize_tcvn6909(doc.content_markdown).strip()[:max_doc_chars]
        content_h = compute_content_hash(clean_md)

        target_bucket = doc.target_bucket.strip() if doc.target_bucket.strip() in VALID_RAG_BUCKETS else src_cfg["target_bucket"]
        category = (
            doc.knowledge_category.strip()
            if doc.knowledge_category.strip() in CATEGORY_LABELS
            else src_cfg["knowledge_category"]
        )

        # Kiểm tra trùng lặp trong `web_crawl_registry` (giống uniqueKey + content_hash)
        prev = registry.get_by_url_hash(url_h)
        if prev is not None and prev["content_hash"] == content_h and prev["status"] == "staged":
            duplicate_count += 1
            results.append(
                {
                    "url": canon_url,
                    "source_id": doc.source_id,
                    "status": "duplicate_skipped",
                    "candidate_id": prev["candidate_id"],
                    "reason": "Nội dung không thay đổi so với lần thu thập trước.",
                }
            )
            continue

        # Lọc nhiễu Mục lục dấu chấm / phân cách / rỗng
        raw_paragraphs = [p.strip() for p in re.split(r"\n{2,}", clean_md) if p.strip()]
        kept_chunks, _drop_stats = filter_noisy_rag_chunks(raw_paragraphs or [clean_md])
        filtered_md = "\n\n".join(kept_chunks).strip()
        if len(filtered_md) < 40:
            noise_skipped_count += 1
            registry.upsert_record(
                url_hash=url_h,
                source_id=doc.source_id,
                canonical_url=canon_url,
                hostname=host,
                title=clean_title,
                content_hash=content_h,
                etag=doc.etag,
                last_modified=doc.last_modified,
                target_bucket=target_bucket,
                candidate_id="",
                status="noise_skipped",
                crawler_mode=doc.crawler_mode,
                note="Nội dung sau khi lọc nhiễu quá ngắn (< 40 ký tự).",
                now_iso=now_iso,
            )
            results.append(
                {
                    "url": canon_url,
                    "source_id": doc.source_id,
                    "status": "noise_skipped",
                    "reason": "Nội dung bị lọc là nhiễu hoặc quá ngắn (< 40 ký tự).",
                }
            )
            continue

        # Cổng cứng SK-18: chặn Poisoning / Prompt Injection / Secret / PII trước khi vào hàng chờ
        policy_chk = evaluate_learning_candidate_policy(
            content=filtered_md[:12000],
            title=clean_title,
            trigger_error=doc.summary_vi[:300],
            entry_type="rag_fact",
            target_skill_id=target_bucket,
            confidence_score=doc.confidence_score,
            occurrence_count=1,
            origin="authorized_web_worker",
            rules=gov_rules,
        )
        if not policy_chk.passed_hard_gates:
            blocked_policy_count += 1
            v_str = ", ".join(policy_chk.violation_codes)
            registry.upsert_record(
                url_hash=url_h,
                source_id=doc.source_id,
                canonical_url=canon_url,
                hostname=host,
                title=clean_title,
                content_hash=content_h,
                etag=doc.etag,
                last_modified=doc.last_modified,
                target_bucket=target_bucket,
                candidate_id="",
                status="blocked_policy",
                crawler_mode=doc.crawler_mode,
                note=f"SK-18 chặn: {v_str}",
                now_iso=now_iso,
            )
            results.append(
                {
                    "url": canon_url,
                    "source_id": doc.source_id,
                    "status": "blocked_policy",
                    "violations": list(policy_chk.violation_codes),
                    "reason": f"SK-18 từ chối tự động: {v_str}",
                }
            )
            continue

        # Đóng gói Markdown kèm provenance nguồn rõ ràng để duyệt tại Tab 3 / Telegram 08:30
        header_lines = [
            f"- Nguồn được cấp phép: `{src_cfg['name']}` (`{doc.source_id}`)",
            f"- Liên kết gốc: {canon_url}",
            f"- Giấy phép / ghi chú: {src_cfg.get('license_note') or 'Allowlist nội bộ'}",
        ]
        if doc.published_date.strip():
            header_lines.append(f"- Ngày công bố: {normalize_tcvn6909(doc.published_date.strip())}")
        if doc.summary_vi.strip():
            header_lines.append(f"- Tóm tắt: {normalize_tcvn6909(doc.summary_vi.strip())}")
        staged_body = "\n".join(header_lines) + "\n\n" + filtered_md

        payload = {
            "origin": "authorized_web_worker",
            "worker_run_id": worker_run_id,
            "source_id": doc.source_id,
            "source_name": src_cfg["name"],
            "canonical_url": canon_url,
            "hostname": host,
            "url_hash": url_h,
            "content_hash": content_h,
            "crawler_mode": doc.crawler_mode,
            "published_date": doc.published_date.strip(),
            "license_note": src_cfg.get("license_note") or "",
            "etag": doc.etag.strip(),
            "last_modified": doc.last_modified.strip(),
            "extra_metadata": doc.metadata,
        }
        staged_item = staging.stage_web_candidate(
            session_id=f"WEB-{doc.source_id}",
            title=f"[Web: {host}] {clean_title}"[:220],
            synthesized_content=staged_body,
            knowledge_category=category,
            suggested_bucket=target_bucket,
            confidence_score=doc.confidence_score,
            source_excerpt=f"{canon_url} | {src_cfg['name']}"[:400],
            dedup_hash=f"web_{url_h[:12]}_{content_h[:12]}",
            payload=payload,
            now=now_dt,
            ttl_days=ttl_days,
        )
        if staged_item is None:
            duplicate_count += 1
            results.append(
                {
                    "url": canon_url,
                    "source_id": doc.source_id,
                    "status": "duplicate_skipped",
                    "reason": "Ứng viên đã tồn tại trong hàng chờ duyệt (dedup_hash).",
                }
            )
            continue

        cid = str(staged_item["candidate_id"])
        staged_count += 1
        registry.upsert_record(
            url_hash=url_h,
            source_id=doc.source_id,
            canonical_url=canon_url,
            hostname=host,
            title=clean_title,
            content_hash=content_h,
            etag=doc.etag,
            last_modified=doc.last_modified,
            target_bucket=target_bucket,
            candidate_id=cid,
            status="staged",
            crawler_mode=doc.crawler_mode,
            note="Đã qua allowlist + SK-18, chờ duyệt tại Tab 3 / Telegram 08:30.",
            now_iso=now_iso,
        )
        results.append(
            {
                "url": canon_url,
                "source_id": doc.source_id,
                "status": "staged",
                "candidate_id": cid,
                "target_bucket": target_bucket,
            }
        )

    summary = {
        "ok": True,
        "worker_run_id": worker_run_id,
        "allowlist_enabled": bool(cfg.get("enabled", False)),
        "received_count": len(documents),
        "staged_count": staged_count,
        "duplicate_count": duplicate_count,
        "blocked_allowlist_count": blocked_allowlist_count,
        "blocked_policy_count": blocked_policy_count,
        "noise_skipped_count": noise_skipped_count,
        "results": results,
    }
    if emit_trace:
        record_trace_event(
            "web_research",
            payload={
                "worker_run_id": worker_run_id,
                "received_count": len(documents),
                "staged_count": staged_count,
                "duplicate_count": duplicate_count,
                "blocked_allowlist_count": blocked_allowlist_count,
                "blocked_policy_count": blocked_policy_count,
                "noise_skipped_count": noise_skipped_count,
            },
        )
    return summary


_DEFAULT_WEB_REGISTRY: WebCrawlRegistryStore | None = None


def get_web_crawl_registry() -> WebCrawlRegistryStore:
    global _DEFAULT_WEB_REGISTRY
    if _DEFAULT_WEB_REGISTRY is None:
        _DEFAULT_WEB_REGISTRY = WebCrawlRegistryStore()
    return _DEFAULT_WEB_REGISTRY
