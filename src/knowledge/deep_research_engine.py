"""Luồng Deep Research 6 Giai đoạn Fail-Closed (R2) nuôi 7 kho RAG thường xuyên.

Kiến trúc tuân thủ 100% (0 SERP scraping, 0 stealth/evasion, chỉ dùng JSON nguyên tử — cấm pickle):
1. `DiscoveryStage`           : Chỉ dùng API tìm kiếm công khai hợp pháp (Google CSE, Bing, SearXNG).
                                Thiếu key/quota -> trả `DiscoveryUnavailable`, hạ cấp nhập tay `seed_urls`.
2. `HumanApprovalGate`        : Hàng đợi `web_source_approval_queue` (`pending_approval` -> `approved`/`rejected`).
3. `CompliantFetchStage`      : `follow_redirects=False` (tối đa 4 hop) + DNS-SSRF từng hop + BOM-safe `robots.txt`
                                + dừng ngay `401/403/407/451` (`AccessRestrictedError`) + magic-bytes gzip + chống XXE.
4. `Sanitization & SK-18 Gate`: Lọc DOM/CSS ẩn (gồm `clip-path`, `<script>/<style>/<template>`, `aria-hidden`)
                                + quét trượt toàn văn `SK-18` trên toàn bộ `120,000` ký tự.
5. `MultiRoundSynthesisStage` : 3 vòng (Phân rã -> Xác minh chéo ưu tiên `.gov.vn` -> Evergreen Markdown chuẩn
                                `EXTERNAL_AI_KB_INGESTION_PROMPT.md`) -> đẩy vào `knowledge_staging_buffer`.
6. `PeriodicRefreshStage`     : Quét `web_crawl_registry` đến hạn (`next_refresh_at <= now()`),
                                xử lý `304 Not Modified` (0 token LLM) & đánh dấu `superseded` khi đổi hash.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import json
import logging
import re
import socket
import ssl
import time
from typing import Any, Callable, Literal
import unicodedata
from urllib.parse import urljoin, urlparse
from urllib.robotparser import RobotFileParser
from uuid import uuid4
import zlib

import httpx
from pydantic import BaseModel, Field

from src.core.settings import get_settings
from src.core.telemetry import record_trace_event
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.staging_memory import KnowledgeStagingStore
from src.knowledge.web_staging_bridge import (
    ALLOWED_CRAWLER_MODES,
    VALID_RAG_BUCKETS,
    WebCrawlRegistryStore,
    canonicalize_url,
    compute_content_hash,
    compute_url_hash,
    is_safe_public_url,
    load_authorized_web_sources,
    normalize_hostname,
    scan_full_text_with_sk18,
    strip_invisible_ai_chars,
    validate_url_against_allowlist,
)

logger = logging.getLogger("iso_agent.deep_research")

AuthorityTier = Literal["gov_official", "standards_body", "academic_vendor", "community"]
EffectiveStatus = Literal["in_force", "amended", "superseded", "unknown"]

AUTHORITY_RANK: dict[str, int] = {
    "gov_official": 4,
    "standards_body": 3,
    "academic_vendor": 2,
    "community": 1,
}
STOP_AUTH_STATUSES: frozenset[int] = frozenset({401, 403, 407, 451})
REDIRECT_STATUSES: frozenset[int] = frozenset({301, 302, 303, 307, 308})
DEFAULT_USER_AGENT = "ISOAgentPlatform-ResearchBot/0.3 (+authorized-allowlist)"
RESTRICTED_COOLDOWN_DAYS = 7
MAX_CRAWL_DELAY_SLEEP_SECS = 5.0
DEFAULT_EXCLUDED_SEARCH_DOMAINS: tuple[str, ...] = (
    "facebook.com",
    "tiktok.com",
    "youtube.com",
    "instagram.com",
    "x.com",
    "twitter.com",
    "pinterest.com",
    "reddit.com",
)

MAX_SOURCE_CHARS_ROUND1 = 24_000  # ~6,000 tokens/nguồn
MAX_DECOMPRESSED_BYTES = 10 * 1024 * 1024
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
_UNSAFE_XML_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)

# Biểu thức làm sạch HTML/CSS chống Indirect Prompt Injection (đồng bộ 1:1 với extract.ts)
_HIDING_DECLS = frozenset({("display", "none"), ("visibility", "hidden")})
_ZERO_PROPS = frozenset({"opacity", "font-size", "height", "width", "max-height", "max-width"})
_CSS_NL_RE = re.compile(r"\r\n?|\f")
_STYLE_TOK_RE = re.compile(
    r"""(\\.)|"(?:[^"\\\n]|\\.)*"?|'(?:[^'\\\n]|\\.)*'?"""
    r"""|(?<![\w-])url\((?![ \t\n]*["'])(?:[^)\\]|\\.?)*\)?|(/\*.*?(?:\*/|\Z))""",
    re.DOTALL | re.IGNORECASE,
)
_ZERO_VAL_RE = re.compile(r"[+-]?(?:0+(?:\.0+)?|\.0+)(?:e[+-]?[0-9]+)?[a-z%]*")
_IMPORTANT_RE = re.compile(r"![ \t\n]*important$")
_CLIP_PATH_HIDE_RE = re.compile(
    r"^(?:inset\(\s*(?:5[0-9]|[6-9]\d|\d{3,})(?:\.\d+)?%(?:\s|$|\))"
    r"|circle\(\s*(?:0+(?:\.0+)?|\.0+)[a-z%]*(?:\s+at\b|\s*\))"
    r"|ellipse\(\s*(?:(?:0+(?:\.0+)?|\.0+)[a-z%]*\s+[\d.a-z%+-]+|[\d.a-z%+-]+\s+(?:0+(?:\.0+)?|\.0+)[a-z%]*)(?:\s+at\b|\s*\))"
    r"|polygon\(\s*(?:(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+){2,}(?:0+(?:\.0+)?|\.0+)[a-z%]*\s*\)"
    r"|rect\(\s*(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*\s*\))$"
)
_LEGACY_CLIP_ZERO_RE = re.compile(
    r"^rect\(\s*(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*\s*\)$"
)
_VOID_TAGS = frozenset({"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"})
_NOISE_TAGS = frozenset({"script", "style", "noscript", "svg", "template", "nav", "header", "footer", "aside", "menu"})
_ASPNET_ROOT_FORM_IDS = frozenset({"form1", "aspnetform"})
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_LEGAL_CODE_RE = re.compile(r"\b(\d{1,4}/\d{4})(?:/[a-z0-9-]+)?\b", re.IGNORECASE)
_STD_CODE_RE = re.compile(r"\b((?:iso|tcvn|qcvn|iec|iatf|astm)\s*\d+)(?:[-:]\d+)*\b", re.IGNORECASE)
_DOMAIN_ACRONYMS = frozenset({
    "5s", "oee", "tpm", "vsm", "fmea", "ncr", "ims", "hls", "aql", "cpk", "dpmo", "nfc",
    "pt1", "pt2", "pt3", "pt4", "pt5", "pt6", "pt7", "pt8", "lean", "kaizen", "haccp",
    "5-why", "ishikawa", "timwood", "aiag-vda", "pareto", "audit", "tccs", "unicode",
})
_RELEVANCE_STOPWORDS = frozenset({
    "theo", "trong", "ngoai", "duoc", "nhung", "cung", "hoac", "nham", "viec", "tren", "duoi",
    "quy", "yeu", "cau", "huong", "dan", "cua", "cho", "voi", "cac", "tai", "viet", "nam",
    "doanh", "nghiep", "luat", "nghi", "thong", "cach", "phuong", "phap", "trinh", "nguyen",
    "tac", "tieu", "chi", "danh", "gia", "quan", "thuc", "hien", "xay", "dung", "phan", "biet",
    "cap", "nhat", "lien", "email", "sdt", "mst", "dieu", "khoan", "noi", "thay", "doi", "ban",
    "hanh", "ngay", "thang", "mot", "hai", "khong", "phai", "va", "den", "khi", "nhu", "sau",
    "truoc", "can", "co", "de", "so", "he", "ly", "an", "gi", "la",
})
_GENERIC_VN_BIGRAMS = frozenset({
    "quy dinh", "nghi dinh", "thong tu", "doanh nghiep", "viet nam", "he thong", "quan ly",
    "huong dan", "tieu chuan", "yeu cau", "phuong phap", "danh gia", "noi dung", "ban hanh",
    "ap dung", "thuc hien", "dieu khoan", "xay dung", "co quan", "phap luat", "van ban",
})


# ==============================================================================
# CÁC LỖI FAIL-CLOSED THEO MA TRẬN R2 (SECTION 2.3D)
# ==============================================================================
class DeepResearchError(RuntimeError):
    error_code: str = "DeepResearchError"

    def __init__(self, message: str, *, error_code: str | None = None, http_status: int = 0) -> None:
        super().__init__(message)
        if error_code:
            self.error_code = error_code
        self.http_status = http_status


class SSRFBlockedError(DeepResearchError):
    error_code = "SSRFBlocked"


class RobotsDisallowedError(DeepResearchError):
    error_code = "RobotsDisallowed"


class TLSVerificationError(DeepResearchError):
    error_code = "TLSVerificationError"


class AccessRestrictedError(DeepResearchError):
    error_code = "AccessRestrictedError"


class RateLimitedError(DeepResearchError):
    error_code = "RateLimited"


class GzipBombError(DeepResearchError):
    error_code = "GzipBomb"


class XXEBlockedError(DeepResearchError):
    error_code = "XXEBlocked"


# ==============================================================================
# HỢP ĐỒNG PYDANTIC (SECTION 2.3C)
# ==============================================================================
class SynthesisSourceInput(BaseModel):
    url: str = Field(..., min_length=8, max_length=2048)
    title: str = Field(default="", max_length=240)
    content_markdown: str = Field(..., min_length=40, max_length=120_000)
    authority_tier: AuthorityTier | None = None
    effective_status: EffectiveStatus = "in_force"
    effective_date: str = Field(default="", max_length=32)
    legal_doc_no: str = Field(default="", max_length=80)
    fetched_at: str = Field(default="")


class ResearchSynthesisBundle(BaseModel):
    bundle_id: str
    topic_query: str
    target_bucket: str
    source_records: list[dict[str, Any]]
    round1_claims_count: int
    round2_conflicts_resolved: int
    round2_authority_winner: str
    evergreen_markdown_frontmatter: dict[str, Any]
    evergreen_markdown: str
    sk18_full_scan_passed: bool
    sk18_violations: list[str] = Field(default_factory=list)
    synthesis_mode: str = "extractive_deterministic"
    rag_eval_delta: dict[str, float] | None = None
    staged_candidate_id: str = ""


def _build_strict_ssl_context() -> ssl.SSLContext | bool:
    """Khởi tạo SSLContext nghiêm ngặt ưu tiên kho CA hệ điều hành (`truststore`).

    Khắc phục `CERTIFICATE_VERIFY_FAILED` cho các cổng `.gov.vn` (VD `tcvn.gov.vn`) trên Windows
    mà TUYỆT ĐỐI không tắt kiểm chứng chứng chỉ TLS. Fallback về xác thực TLS mặc định (`certifi`) khi thiếu gói.
    """
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:
        return True
    except Exception as exc:
        logger.debug("Không khởi tạo được truststore SSLContext, fallback certifi mặc định: %s", exc)
        return True


def _is_tls_verification_error(exc: BaseException) -> bool:
    """Nhận diện lỗi xác thực chứng chỉ SSL/TLS qua chuỗi nguyên nhân exception."""
    seen: set[int] = set()
    cur: BaseException | None = exc
    for _ in range(8):
        if cur is None or id(cur) in seen:
            break
        seen.add(id(cur))
        if isinstance(cur, ssl.SSLError) or type(cur).__name__ in ("SSLError", "SSLCertVerificationError"):
            return True
        msg = str(cur).lower()
        if "certificate_verify_failed" in msg or "[ssl:" in msg or "certificate verify failed" in msg:
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def infer_authority_tier(domain_or_url: str) -> AuthorityTier:
    """Phân loại độ tin cậy nguồn theo tên miền chính thức."""
    raw = str(domain_or_url or "").strip()
    host = normalize_hostname(urlparse(raw).hostname if "://" in raw else raw)
    if (
        host.endswith((".gov.vn", ".gov", ".chinhphu.vn", ".quochoi.vn"))
        or host
        in (
            "chinhphu.vn",
            "quochoi.vn",
            "vbpl.vn",
            "tcvn.gov.vn",
            "most.gov.vn",
            "moit.gov.vn",
            "monre.gov.vn",
            "moh.gov.vn",
        )
    ):
        return "gov_official"
    if host in ("iso.org", "www.iso.org", "iec.ch", "www.iec.ch", "astm.org", "iatfglobaloversight.org") or host.endswith(
        (".iso.org", ".tcvn.vn")
    ):
        return "standards_body"
    if host.endswith((".edu.vn", ".edu", ".ac.uk", ".ac.jp")):
        return "academic_vendor"
    return "community"


def _slugify_source_id(domain: str, bucket: str) -> str:
    clean_d = re.sub(r"[^a-z0-9]+", "_", normalize_hostname(domain)).strip("_")[:40]
    short_b = bucket.replace("kb_", "")[:18]
    return f"dr_{short_b}_{clean_d or 'src'}"[:64]


# ==============================================================================
# GIAI ĐOẠN 2: HÀNG ĐỢI PHÊ DUYỆT NGUỒN (`web_source_approval_queue`)
# ==============================================================================
class WebSourceApprovalQueueStore:
    """Quản trị hàng đợi duyệt tay domain/nguồn ứng viên (fail-closed)."""

    def __init__(self, adapter: DualDatabaseAdapter | None = None) -> None:
        self.db = adapter or DualDatabaseAdapter()
        # Bảo đảm bảng `web_source_approval_queue` & 4 cột mới của `web_crawl_registry` tồn tại
        WebCrawlRegistryStore(adapter=self.db)

    def submit_candidate(
        self,
        *,
        topic_query: str,
        target_bucket: str,
        seed_urls: list[str],
        domain: str = "",
        proposed_source_id: str = "",
        snippet_preview: str = "",
        authority_tier: AuthorityTier | None = None,
        discovery_provider: str = "manual_seed",
        rationale: str = "",
        refresh_interval_days: int | None = None,
    ) -> dict[str, Any]:
        """Nạp 1 nguồn ứng viên ở trạng thái `pending_approval` (CHƯA thu thập nội dung)."""
        if target_bucket not in VALID_RAG_BUCKETS:
            raise ValueError(f"target_bucket không hợp lệ: '{target_bucket}'")
        clean_urls: list[str] = []
        for raw_u in seed_urls:
            u = str(raw_u or "").strip()
            if not u:
                continue
            ok, err = is_safe_public_url(u)
            if not ok:
                raise SSRFBlockedError(f"seed_url không an toàn '{u}': {err}")
            canon = canonicalize_url(u)
            if canon not in clean_urls:
                clean_urls.append(canon)
        if not clean_urls:
            raise ValueError("Cần ít nhất 1 seed_url http(s) công khai hợp lệ.")

        dom = normalize_hostname(domain or (urlparse(clean_urls[0]).hostname or ""))
        if not dom:
            raise ValueError("Không xác định được domain công khai.")
        tier: AuthorityTier = authority_tier or infer_authority_tier(dom)
        if tier not in AUTHORITY_RANK:
            tier = "community"
        src_id = (proposed_source_id or _slugify_source_id(dom, target_bucket)).strip()[:64]
        default_refresh = 30 if target_bucket in ("kb_vietnam_laws", "kb_conformity_regulations") else 90
        ref_days = max(1, min(365, int(refresh_interval_days or default_refresh)))

        # Chặn re-submit domain đã bị từ chối (`rejected`) để không spam lại `pending_approval`
        rejected = self.db.fetchone(
            """
            SELECT candidate_id, reviewed_at FROM web_source_approval_queue
            WHERE domain = ? AND status = 'rejected'
            LIMIT 1
            """,
            (dom,),
        )
        if rejected is not None:
            return {
                "candidate_id": str(rejected[0]),
                "status": "rejected",
                "deduplicated": True,
                "skipped_rejected": True,
                "domain": dom,
                "seed_urls": clean_urls[:20],
                "reason": f"Domain '{dom}' đã bị từ chối trước đó ({rejected[1] or 'rejected'}) — không đưa lại vào pending_approval.",
            }

        # Khử trùng `pending_approval` theo `domain` (tránh lặp cùng 1 domain qua nhiều bucket)
        existing = self.db.fetchone(
            """
            SELECT candidate_id, seed_urls_json, target_bucket FROM web_source_approval_queue
            WHERE domain = ? AND status = 'pending_approval'
            LIMIT 1
            """,
            (dom,),
        )
        now_iso = datetime.now().isoformat(timespec="seconds")
        if existing is not None:
            cid = str(existing[0])
            prev_urls = json.loads(existing[1] or "[]")
            merged = list(dict.fromkeys([*prev_urls, *clean_urls]))[:20]
            self.db.execute(
                """
                UPDATE web_source_approval_queue
                SET seed_urls_json = ?, snippet_preview = CASE WHEN snippet_preview='' THEN ? ELSE snippet_preview END
                WHERE candidate_id = ?
                """,
                (json.dumps(merged, ensure_ascii=False), normalize_tcvn6909(snippet_preview)[:600], cid),
            )
            return {
                "candidate_id": cid,
                "status": "pending_approval",
                "deduplicated": True,
                "domain": dom,
                "target_bucket": str(existing[2] or target_bucket),
                "seed_urls": merged,
            }

        cid = f"SRCQ-{datetime.now().strftime('%Y%m%d')}-{uuid4().hex[:6].upper()}"
        self.db.execute(
            """
            INSERT INTO web_source_approval_queue
            (candidate_id, topic_query, target_bucket, proposed_source_id, domain, seed_urls_json,
             snippet_preview, authority_tier, discovery_provider, rationale, status,
             allowed_hostnames_json, refresh_interval_days, discovered_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending_approval', ?, ?, ?)
            """,
            (
                cid,
                normalize_tcvn6909(topic_query)[:300],
                target_bucket,
                src_id,
                dom,
                json.dumps(clean_urls[:20], ensure_ascii=False),
                normalize_tcvn6909(snippet_preview)[:600],
                tier,
                str(discovery_provider or "manual_seed")[:64],
                normalize_tcvn6909(rationale)[:500],
                json.dumps([dom], ensure_ascii=False),
                ref_days,
                now_iso,
            ),
        )
        return {
            "candidate_id": cid,
            "status": "pending_approval",
            "deduplicated": False,
            "domain": dom,
            "authority_tier": tier,
            "target_bucket": target_bucket,
            "proposed_source_id": src_id,
            "seed_urls": clean_urls[:20],
        }

    def list_candidates(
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
        params.append(max(1, min(int(limit), 200)))
        rows = self.db.fetchall(
            f"""
            SELECT candidate_id, topic_query, target_bucket, proposed_source_id, domain, seed_urls_json,
                   snippet_preview, authority_tier, discovery_provider, rationale, status,
                   approved_mode, allowed_hostnames_json, include_patterns_json, exclude_patterns_json,
                   max_depth, max_pages, refresh_interval_days, effective_until, approved_by,
                   discovered_at, reviewed_at
            FROM web_source_approval_queue
            {where_sql}
            ORDER BY discovered_at DESC
            LIMIT ?
            """,
            tuple(params),
        )
        items: list[dict[str, Any]] = []
        for r in rows:
            items.append(
                {
                    "candidate_id": r[0],
                    "topic_query": r[1],
                    "target_bucket": r[2],
                    "proposed_source_id": r[3],
                    "domain": r[4],
                    "seed_urls": json.loads(r[5] or "[]"),
                    "snippet_preview": r[6],
                    "authority_tier": r[7],
                    "discovery_provider": r[8],
                    "rationale": r[9],
                    "status": r[10],
                    "approved_mode": r[11] or "http_cheerio",
                    "allowed_hostnames": json.loads(r[12] or "[]"),
                    "include_patterns": json.loads(r[13] or "[]"),
                    "exclude_patterns": json.loads(r[14] or "[]"),
                    "max_depth": int(r[15] or 2),
                    "max_pages": int(r[16] or 25),
                    "refresh_interval_days": int(r[17] or 30),
                    "effective_until": r[18] or "",
                    "approved_by": r[19] or "",
                    "discovered_at": r[20],
                    "reviewed_at": r[21] or "",
                }
            )
        return items

    def approve_candidate(
        self,
        candidate_id: str,
        *,
        approved_by: str,
        target_bucket: str = "",
        allowed_hostnames: list[str] | None = None,
        include_patterns: list[str] | None = None,
        exclude_patterns: list[str] | None = None,
        approved_mode: str = "http_cheerio",
        max_depth: int = 2,
        max_pages: int = 25,
        refresh_interval_days: int = 30,
        effective_until: str = "",
    ) -> dict[str, Any]:
        """Khóa tham số an toàn khi con người phê duyệt nguồn ứng viên (`max_depth <= 2`, `max_pages <= 30`)."""
        row = self.db.fetchone(
            "SELECT domain, target_bucket, proposed_source_id FROM web_source_approval_queue WHERE candidate_id = ?",
            (candidate_id,),
        )
        if row is None:
            raise KeyError(f"Không tìm thấy candidate_id '{candidate_id}'.")
        dom = str(row[0])
        bucket = target_bucket.strip() or str(row[1])
        if bucket not in VALID_RAG_BUCKETS:
            raise ValueError(f"target_bucket không hợp lệ: '{bucket}'")
        mode = approved_mode if approved_mode in ALLOWED_CRAWLER_MODES else "http_cheerio"
        hosts = sorted({normalize_hostname(h) for h in (allowed_hostnames or [dom]) if str(h).strip()})
        for h in hosts:
            ok, err = is_safe_public_url(f"https://{h}/")
            if not ok:
                raise SSRFBlockedError(f"Hostname duyệt không hợp lệ '{h}': {err}")
        if not hosts:
            raise ValueError("allowed_hostnames không được rỗng.")

        safe_depth = max(0, min(2, int(max_depth)))
        safe_pages = max(1, min(30, int(max_pages)))
        safe_refresh = max(1, min(365, int(refresh_interval_days)))
        actor = (approved_by or "").strip()[:80]
        if not actor:
            raise ValueError("Bắt buộc ghi rõ `approved_by` khi duyệt nguồn.")
        now_iso = datetime.now().isoformat(timespec="seconds")

        self.db.execute(
            """
            UPDATE web_source_approval_queue
            SET status = 'approved', target_bucket = ?, approved_mode = ?,
                allowed_hostnames_json = ?, include_patterns_json = ?, exclude_patterns_json = ?,
                max_depth = ?, max_pages = ?, refresh_interval_days = ?, effective_until = ?,
                approved_by = ?, reviewed_at = ?
            WHERE candidate_id = ?
            """,
            (
                bucket,
                mode,
                json.dumps(hosts, ensure_ascii=False),
                json.dumps([str(p).strip() for p in (include_patterns or []) if str(p).strip()], ensure_ascii=False),
                json.dumps([str(p).strip() for p in (exclude_patterns or []) if str(p).strip()], ensure_ascii=False),
                safe_depth,
                safe_pages,
                safe_refresh,
                effective_until.strip()[:32],
                actor,
                now_iso,
                candidate_id,
            ),
        )
        return {
            "ok": True,
            "candidate_id": candidate_id,
            "status": "approved",
            "source_id": str(row[2]),
            "target_bucket": bucket,
            "approved_mode": mode,
            "allowed_hostnames": hosts,
            "max_depth": safe_depth,
            "max_pages": safe_pages,
            "refresh_interval_days": safe_refresh,
            "approved_by": actor,
            "reviewed_at": now_iso,
        }

    def reject_candidate(self, candidate_id: str, *, reviewed_by: str, reason: str = "") -> dict[str, Any]:
        row = self.db.fetchone(
            "SELECT rationale FROM web_source_approval_queue WHERE candidate_id = ?",
            (candidate_id,),
        )
        if row is None:
            raise KeyError(f"Không tìm thấy candidate_id '{candidate_id}'.")
        now_iso = datetime.now().isoformat(timespec="seconds")
        note = normalize_tcvn6909(f"{row[0]} | Rejected by {reviewed_by}: {reason}".strip(" |"))[:500]
        self.db.execute(
            "UPDATE web_source_approval_queue SET status = 'rejected', rationale = ?, approved_by = ?, reviewed_at = ? WHERE candidate_id = ?",
            (note, (reviewed_by or "reviewer")[:80], now_iso, candidate_id),
        )
        return {"ok": True, "candidate_id": candidate_id, "status": "rejected", "reviewed_at": now_iso}

    def build_runtime_allowlist(
        self,
        *,
        base_cfg: dict[str, Any] | None = None,
        enable_approved_db_sources: bool = False,
    ) -> dict[str, Any]:
        """Ghép YAML `authorized_web_sources.yaml` với các nguồn đã được duyệt còn hiệu lực.

        Giữ fail-closed: chỉ bật `enabled=True` nếu YAML gốc bật HOẶC caller tường minh truyền
        `enable_approved_db_sources=True` (khi có ít nhất 1 nguồn đã `approved`).
        """
        cfg = dict(base_cfg if base_cfg is not None else load_authorized_web_sources())
        sources = list(cfg.get("sources") or [])
        existing_ids = {str(s.get("id")) for s in sources}
        today_iso = datetime.now().date().isoformat()
        approved_added = 0

        for cand in self.list_candidates(status="approved", limit=200):
            eff_until = str(cand.get("effective_until") or "").strip()
            if eff_until and eff_until[:10] < today_iso:
                continue
            sid = str(cand["proposed_source_id"])
            if sid in existing_ids:
                continue
            sources.append(
                {
                    "id": sid,
                    "name": f"Approved ({cand['authority_tier']}): {cand['domain']}",
                    "enabled": True,
                    "mode": cand["approved_mode"],
                    "allowed_hostnames": cand["allowed_hostnames"] or [cand["domain"]],
                    "seed_urls": cand["seed_urls"],
                    "include_patterns": cand["include_patterns"],
                    "exclude_patterns": cand["exclude_patterns"],
                    "target_bucket": cand["target_bucket"],
                    "knowledge_category": "vietnam_law_compliance"
                    if cand["target_bucket"] == "kb_vietnam_laws"
                    else "domain_best_practice",
                    "license_note": f"Approved by {cand['approved_by']} ({cand['candidate_id']})",
                    "max_pages": cand["max_pages"],
                    "max_depth": cand["max_depth"],
                    "refresh_interval_days": cand["refresh_interval_days"],
                    "min_crawl_delay_secs": 2.0,
                }
            )
            existing_ids.add(sid)
            approved_added += 1

        cfg["sources"] = sources
        if enable_approved_db_sources and approved_added > 0:
            cfg["enabled"] = True
        return cfg


# ==============================================================================
# GIAI ĐOẠN 1: CHUỖI 3 API TÌM KIẾM WEB MỞ TỰ ĐỘNG FALLBACK (`DiscoveryStage`)
# ==============================================================================
SearchProviderName = Literal["auto", "tavily", "gemini_grounding", "searxng", "google_cse", "bing"]
VALID_SEARCH_PROVIDERS: tuple[str, ...] = ("auto", "tavily", "gemini_grounding", "searxng", "google_cse", "bing")
_DEFAULT_PROVIDER_ORDER: tuple[str, ...] = ("tavily", "gemini_grounding", "searxng")
_GROUNDING_REDIRECT_HOST = "vertexaisearch.cloud.google.com"


def _is_provider_configured(name: str, settings: Any) -> bool:
    if name == "tavily":
        return bool(str(getattr(settings, "tavily_api_key", "") or "").strip())
    if name == "gemini_grounding":
        return bool(getattr(settings, "enable_gemini_search_grounding", True)) and bool(
            getattr(settings, "has_valid_gemini_api_key", False)
        )
    if name == "searxng":
        base = str(getattr(settings, "searxng_base_url", "") or "").strip()
        return base.startswith(("http://", "https://"))
    if name == "google_cse":
        return bool(str(getattr(settings, "google_cse_api_key", "") or "").strip()) and bool(
            str(getattr(settings, "google_cse_cx", "") or "").strip()
        )
    return False


def get_configured_search_providers(settings: Any | None = None) -> list[str]:
    """Trả về danh sách các nhà cung cấp tìm kiếm web mở ĐÃ sẵn sàng theo đúng thứ tự fallback.

    Mặc định: `tavily -> gemini_grounding -> searxng` (+ legacy `google_cse` nếu còn key cũ trước 01/01/2027).
    Bing v7 đã ngừng hoạt động từ 11/08/2025 nên không đưa vào chuỗi tự động.
    """
    cfg = settings if settings is not None else get_settings()
    raw_order = str(getattr(cfg, "search_provider_order", "") or "")
    parsed_order = [p.strip().lower() for p in re.split(r"[,;\s]+", raw_order) if p.strip()]
    ordered_candidates: list[str] = []
    for p in (*parsed_order, *_DEFAULT_PROVIDER_ORDER, "google_cse"):
        if p in ("tavily", "gemini_grounding", "searxng", "google_cse") and p not in ordered_candidates:
            ordered_candidates.append(p)
    return [p for p in ordered_candidates if _is_provider_configured(p, cfg)]


def _resolve_grounding_redirect_url(
    client: httpx.Client,
    raw_uri: str,
    *,
    fallback_title_or_domain: str = "",
) -> str:
    """Giải mã an toàn URL redirect của Gemini Grounding (1 hop `follow_redirects=False`, kiểm SSRF)."""
    uri = str(raw_uri or "").strip()
    if not uri:
        return ""
    host = normalize_hostname(urlparse(uri).hostname or "")
    if host != _GROUNDING_REDIRECT_HOST:
        return uri if is_safe_public_url(uri)[0] else ""

    # Thử đọc header Location không đi theo redirect (HEAD trước, 405 -> GET stream đóng ngay)
    for method in ("HEAD", "GET"):
        try:
            with client.stream(method, uri, follow_redirects=False, timeout=5.0) as r:
                loc = (r.headers.get("location") or "").strip()
                if r.status_code in REDIRECT_STATUSES and loc:
                    resolved = urljoin(uri, loc)
                    if not is_safe_public_url(resolved)[0]:
                        return ""
                    if normalize_hostname(urlparse(resolved).hostname or "") != _GROUNDING_REDIRECT_HOST:
                        return resolved
                if method == "HEAD" and r.status_code in (405, 403, 400):
                    continue
                break
        except Exception as exc:
            logger.debug("Không giải mã được redirect grounding (%s): %s", method, exc)
            break

    # Fallback cuối: nếu title/domain là tên miền công khai hợp lệ (VD: `vbpl.vn`) -> trả homepage https://domain/
    dom_cand = normalize_hostname(fallback_title_or_domain)
    if dom_cand and "." in dom_cand and " " not in dom_cand and dom_cand != _GROUNDING_REDIRECT_HOST:
        candidate_url = f"https://{dom_cand}/"
        if is_safe_public_url(candidate_url)[0]:
            return candidate_url
    return ""


def _normalize_domain_filter_list(domains: list[str] | tuple[str, ...] | None) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for raw in domains or ():
        d = normalize_hostname(str(raw or ""))
        if d and "." in d and d not in seen:
            seen.add(d)
            out.append(d)
    return out[:50]


def _is_url_in_excluded_domains(url: str, excluded_domains: list[str] | tuple[str, ...]) -> bool:
    if not excluded_domains:
        return False
    host = normalize_hostname(urlparse(str(url or "")).hostname or "")
    if not host:
        return False
    return any(host == d or host.endswith(f".{d}") for d in excluded_domains)


def _search_via_tavily(
    client: httpx.Client,
    api_key: str,
    query: str,
    limit: int,
    *,
    include_domains: list[str] | None = None,
    exclude_domains: list[str] | None = None,
) -> list[dict[str, str]]:
    payload: dict[str, Any] = {
        "query": query,
        "max_results": limit,
        "search_depth": "basic",
        "include_answer": False,
        "include_raw_content": False,
    }
    clean_inc = _normalize_domain_filter_list(include_domains)
    clean_exc = _normalize_domain_filter_list(exclude_domains)
    if clean_inc:
        payload["include_domains"] = clean_inc
    if clean_exc:
        payload["exclude_domains"] = clean_exc
    resp = client.post(
        "https://api.tavily.com/search",
        headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
        json=payload,
        timeout=18.0,
    )
    resp.raise_for_status()
    hits: list[dict[str, str]] = []
    for item in (resp.json().get("results") or [])[:limit]:
        u = str(item.get("url") or "").strip()
        if u and is_safe_public_url(u)[0] and not _is_url_in_excluded_domains(u, clean_exc):
            hits.append(
                {
                    "url": u,
                    "title": str(item.get("title") or "").strip()[:200],
                    "snippet": str(item.get("content") or "").strip()[:400],
                }
            )
    return hits


def _search_via_gemini_grounding(
    client: httpx.Client,
    api_key: str,
    models: list[str],
    query: str,
    limit: int,
) -> tuple[list[dict[str, str]], str]:
    prompt = (
        f"Tìm tối đa {limit} nguồn tài liệu công khai, chính thức, uy tín (ưu tiên .gov.vn, chinhphu.vn, vbpl.vn, "
        f"tcvn.gov.vn, iso.org) trả lời chủ đề: {query}. Tóm tắt ngắn 2 câu tiếng Việt có dẫn nguồn Google Search."
    )
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "tools": [{"google_search": {}}],
        "generationConfig": {"temperature": 0.0, "maxOutputTokens": 256},
    }
    last_err: Exception | None = None
    for model_id in models:
        clean_m = str(model_id or "").strip()
        if not clean_m:
            continue
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{clean_m}:generateContent"
        try:
            resp = client.post(
                url,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json=payload,
                timeout=25.0,
            )
            resp.raise_for_status()
            data = resp.json()
            cands = data.get("candidates") or []
            gm = (cands[0].get("groundingMetadata") if cands and isinstance(cands[0], dict) else None) or {}
            chunks = gm.get("groundingChunks") or []
            text_parts = (
                ((cands[0].get("content") or {}).get("parts") or [])
                if cands and isinstance(cands[0], dict)
                else []
            )
            summary_snip = " ".join(str(p.get("text") or "").strip() for p in text_parts if isinstance(p, dict))[:260]
            hits: list[dict[str, str]] = []
            seen_u: set[str] = set()
            for ch in chunks:
                web = ch.get("web") if isinstance(ch, dict) else None
                if not isinstance(web, dict):
                    continue
                raw_uri = str(web.get("uri") or "").strip()
                title = str(web.get("title") or "").strip()[:200]
                domain_hint = str(web.get("domain") or title).strip()
                resolved = _resolve_grounding_redirect_url(client, raw_uri, fallback_title_or_domain=domain_hint)
                if not resolved or resolved in seen_u:
                    continue
                seen_u.add(resolved)
                hits.append({"url": resolved, "title": title or resolved, "snippet": summary_snip})
                if len(hits) >= limit:
                    break
            return hits, clean_m
        except Exception as exc:
            last_err = exc
            logger.debug("Gemini Grounding model '%s' lỗi (thử fallback kế tiếp): %s", clean_m, type(exc).__name__)
    if last_err is not None:
        raise last_err
    return [], ""


def _search_via_searxng(client: httpx.Client, base_url: str, query: str, limit: int) -> list[dict[str, str]]:
    base = base_url.strip().rstrip("/")
    parsed = urlparse(base)
    host = (parsed.hostname or "").strip().lower()
    is_mock = isinstance(getattr(client, "_transport", None), httpx.MockTransport)
    if not is_mock and host in ("127.0.0.1", "localhost", "::1"):
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            with socket.create_connection((host, port), timeout=0.3):
                pass
        except OSError as exc:
            raise httpx.ConnectError(f"SearXNG localhost {host}:{port} không phản hồi (fast probe 0.3s): {exc}") from exc
    resp = client.get(f"{base}/search", params={"q": query, "format": "json", "language": "vi"}, timeout=15.0)
    resp.raise_for_status()
    hits: list[dict[str, str]] = []
    for item in (resp.json().get("results") or [])[:limit]:
        u = str(item.get("url") or "").strip()
        if u and is_safe_public_url(u)[0]:
            hits.append(
                {
                    "url": u,
                    "title": str(item.get("title") or "").strip()[:200],
                    "snippet": str(item.get("content") or "").strip()[:400],
                }
            )
    return hits


def _search_via_legacy_google_cse(
    client: httpx.Client, api_key: str, cx: str, query: str, limit: int
) -> list[dict[str, str]]:
    resp = client.get(
        "https://www.googleapis.com/customsearch/v1",
        params={"key": api_key, "cx": cx, "q": query, "num": limit},
        timeout=15.0,
    )
    resp.raise_for_status()
    hits: list[dict[str, str]] = []
    for item in (resp.json().get("items") or [])[:limit]:
        u = str(item.get("link") or "").strip()
        if u and is_safe_public_url(u)[0]:
            hits.append(
                {
                    "url": u,
                    "title": str(item.get("title") or "").strip()[:200],
                    "snippet": str(item.get("snippet") or "").strip()[:400],
                }
            )
    return hits


def search_web_with_fallback(
    query: str,
    *,
    max_results: int = 6,
    provider: SearchProviderName = "auto",
    include_domains: list[str] | tuple[str, ...] | None = None,
    exclude_domains: list[str] | tuple[str, ...] | None = None,
    http_client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Tìm kiếm web mở qua chuỗi tự động fallback: `tavily -> gemini_grounding -> searxng` (+ legacy `google_cse`).

    Khi 1 provider lỗi (`429`/timeout/hết quota) hoặc trả 0 kết quả hợp lệ, tự chuyển sang provider kế tiếp.
    TUYỆT ĐỐI KHÔNG scrape SERP và KHÔNG ghi log API key.
    """
    settings = get_settings()
    req_prov = str(provider or "auto").strip().lower()
    if req_prov == "bing":
        return {
            "ok": False,
            "error_code": "ProviderRetired",
            "provider": "bing",
            "fallback_used": False,
            "configured_providers": get_configured_search_providers(settings),
            "attempts": [{"provider": "bing", "status": "retired", "detail": "Bing Web Search API v7 retired 2025-08-11"}],
            "hits": [],
            "message": "Bing Web Search API v7 đã ngừng hoạt động từ 11/08/2025. Hãy dùng `auto` (tavily -> gemini_grounding -> searxng).",
        }

    configured = get_configured_search_providers(settings)
    if req_prov == "auto":
        chain = configured
    elif req_prov in ("tavily", "gemini_grounding", "searxng", "google_cse"):
        if not _is_provider_configured(req_prov, settings):
            return {
                "ok": False,
                "error_code": "DiscoveryUnavailable",
                "provider": req_prov,
                "fallback_used": False,
                "configured_providers": configured,
                "attempts": [{"provider": req_prov, "status": "not_configured", "detail": "missing_env"}],
                "hits": [],
                "message": f"Chưa cấu hình biến môi trường cho provider '{req_prov}'.",
            }
        chain = [req_prov]
    else:
        chain = configured

    if not chain:
        return {
            "ok": False,
            "error_code": "DiscoveryUnavailable",
            "provider": "none",
            "fallback_used": False,
            "configured_providers": [],
            "attempts": [],
            "hits": [],
            "message": "Chưa cấu hình API tìm kiếm web mở (TAVILY_API_KEY, GEMINI_API_KEY với ENABLE_GEMINI_SEARCH_GROUNDING=true, hoặc SEARXNG_BASE_URL). Đang hạ cấp về nguồn đã duyệt / nhập tay seed_urls.",
        }

    lim = max(1, min(10, int(max_results)))
    eff_include = _normalize_domain_filter_list(include_domains)
    eff_exclude = _normalize_domain_filter_list(
        DEFAULT_EXCLUDED_SEARCH_DOMAINS if exclude_domains is None else exclude_domains
    )
    attempts: list[dict[str, str]] = []
    owns_client = http_client is None
    client = http_client or httpx.Client(
        timeout=20.0,
        headers={"User-Agent": DEFAULT_USER_AGENT},
        verify=_build_strict_ssl_context(),
    )
    try:
        for idx, prov in enumerate(chain):
            try:
                model_used = ""
                if prov == "tavily":
                    hits = _search_via_tavily(
                        client,
                        settings.tavily_api_key.strip(),
                        query,
                        lim,
                        include_domains=eff_include or None,
                        exclude_domains=eff_exclude or None,
                    )
                elif prov == "gemini_grounding":
                    g_models = list(
                        dict.fromkeys(
                            m.strip()
                            for m in (
                                settings.gemini_grounding_model,
                                getattr(settings, "gemini_model_flash", ""),
                                "gemini-2.5-flash",
                            )
                            if str(m or "").strip()
                        )
                    )
                    hits, model_used = _search_via_gemini_grounding(
                        client, settings.gemini_api_key.strip(), g_models, query, lim
                    )
                elif prov == "searxng":
                    hits = _search_via_searxng(client, settings.searxng_base_url, query, lim)
                else:
                    hits = _search_via_legacy_google_cse(
                        client, settings.google_cse_api_key.strip(), settings.google_cse_cx.strip(), query, lim
                    )

                if eff_exclude and hits:
                    hits = [h for h in hits if not _is_url_in_excluded_domains(str(h.get("url") or ""), eff_exclude)]
                if hits:
                    attempts.append({"provider": prov, "status": "ok", "detail": f"{len(hits)} hits" + (f" ({model_used})" if model_used else "")})
                    return {
                        "ok": True,
                        "error_code": "",
                        "provider": prov,
                        "model": model_used,
                        "fallback_used": idx > 0,
                        "configured_providers": configured,
                        "attempts": attempts,
                        "hits": hits,
                    }
                attempts.append({"provider": prov, "status": "empty", "detail": "0 valid public URLs"})
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code if exc.response is not None else 0
                logger.warning("Search provider '%s' trả HTTP %s — thử provider kế tiếp.", prov, code)
                attempts.append({"provider": prov, "status": "error", "detail": f"HTTP {code}"})
            except Exception as exc:
                logger.warning("Search provider '%s' lỗi (%s) — thử provider kế tiếp.", prov, type(exc).__name__)
                attempts.append({"provider": prov, "status": "error", "detail": type(exc).__name__})
    finally:
        if owns_client:
            client.close()

    return {
        "ok": False,
        "error_code": "DiscoveryUnavailable",
        "provider": chain[-1],
        "fallback_used": len(attempts) > 1,
        "configured_providers": configured,
        "attempts": attempts,
        "hits": [],
        "message": f"Toàn bộ chuỗi tìm kiếm ({' -> '.join(chain)}) đều không khả dụng hoặc không trả URL công khai hợp lệ. Hãy nhập tay seed_urls.",
    }


def discover_candidate_sources(
    *,
    topic_query: str,
    target_bucket: str,
    max_results: int = 8,
    provider: SearchProviderName = "auto",
    db: DualDatabaseAdapter | None = None,
    http_client: httpx.Client | None = None,
    emit_trace: bool = True,
) -> dict[str, Any]:
    """Tìm kiếm nguồn ứng viên qua chuỗi 3 API hợp pháp (tự động fallback) và đưa vào `web_source_approval_queue`.

    TUYỆT ĐỐI KHÔNG scrape SERP. Nếu tất cả provider lỗi/thiếu key -> trả `DiscoveryUnavailable`
    để hạ cấp an toàn sang chế độ nhập tay `seed_urls`.
    """
    if target_bucket not in VALID_RAG_BUCKETS:
        raise ValueError(f"target_bucket không hợp lệ: '{target_bucket}'")
    query = normalize_tcvn6909(topic_query).strip()
    if len(query) < 3:
        raise ValueError("topic_query cần tối thiểu 3 ký tự.")

    sres = search_web_with_fallback(query, max_results=max_results, provider=provider, http_client=http_client)
    if not sres.get("ok"):
        if emit_trace:
            record_trace_event(
                "web_research",
                payload={
                    "stage": "discovery",
                    "provider": sres.get("provider", "none"),
                    "status": "degraded",
                    "error_code": sres.get("error_code", "DiscoveryUnavailable"),
                    "attempts": sres.get("attempts", []),
                    "topic": query[:120],
                    "total_tokens": 0,
                },
            )
        return {
            "ok": False,
            "error_code": sres.get("error_code", "DiscoveryUnavailable"),
            "provider": sres.get("provider", "none"),
            "fallback_used": bool(sres.get("fallback_used")),
            "configured_providers": sres.get("configured_providers", []),
            "attempts": sres.get("attempts", []),
            "degraded_mode": "manual_seed_urls",
            "message": sres.get("message", "Không thể tìm kiếm web mở."),
            "queued": [],
        }

    chosen = str(sres["provider"])
    queue_store = WebSourceApprovalQueueStore(adapter=db)
    queued: list[dict[str, Any]] = []
    skipped_unsafe = 0
    for hit in sres.get("hits") or []:
        u = str(hit.get("url") or "").strip()
        if not u or not is_safe_public_url(u)[0]:
            skipped_unsafe += 1
            continue
        rec = queue_store.submit_candidate(
            topic_query=query,
            target_bucket=target_bucket,
            seed_urls=[u],
            snippet_preview=f"{hit.get('title', '')} — {hit.get('snippet', '')}".strip(" —"),
            discovery_provider=chosen,
            rationale=f"Phát hiện tự động qua API '{chosen}' cho chuyên đề '{query[:80]}' (chờ duyệt tay).",
        )
        queued.append(rec)

    if emit_trace:
        record_trace_event(
            "web_research",
            payload={
                "stage": "discovery",
                "provider": chosen,
                "fallback_used": bool(sres.get("fallback_used")),
                "status": "ok",
                "target_bucket": target_bucket,
                "queued_count": len(queued),
                "skipped_unsafe": skipped_unsafe,
                "total_tokens": 0,
            },
        )
    return {
        "ok": True,
        "provider": chosen,
        "fallback_used": bool(sres.get("fallback_used")),
        "configured_providers": sres.get("configured_providers", []),
        "attempts": sres.get("attempts", []),
        "topic_query": query,
        "target_bucket": target_bucket,
        "queued_count": len(queued),
        "skipped_unsafe": skipped_unsafe,
        "queued": queued,
    }


# ==============================================================================
# GIAI ĐOẠN 3: THU THẬP FAIL-CLOSED (`CompliantFetchStage`)
# ==============================================================================
def safe_gunzip_bytes(raw: bytes, *, max_bytes: int = MAX_DECOMPRESSED_BYTES) -> bytes:
    """Chỉ giải nén khi có magic bytes gzip `0x1f 0x8b` (tránh double-gunzip) + chặn gzip bomb."""
    if raw[:2] != b"\x1f\x8b":
        return raw
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = bytearray()
    view = memoryview(raw)
    for pos in range(0, len(view), 32_768):
        out.extend(dec.decompress(view[pos : pos + 32_768], max_bytes - len(out) + 1))
        if len(out) > max_bytes:
            raise GzipBombError(f"Kích thước sau giải nén vượt trần {max_bytes} bytes.")
    out.extend(dec.flush(max_bytes - len(out) + 1))
    if len(out) > max_bytes:
        raise GzipBombError(f"Kích thước sau giải nén vượt trần {max_bytes} bytes.")
    return bytes(out)


def assert_safe_xml_bytes(raw_xml: bytes) -> None:
    """Từ chối XML chứa `<!DOCTYPE` hoặc `<!ENTITY` (chống XXE / XML entity bomb)."""
    if _UNSAFE_XML_RE.search(raw_xml[:65_536]):
        raise XXEBlockedError("Phát hiện <!DOCTYPE hoặc <!ENTITY trong XML — đã chặn XXE.")


def parse_retry_after_seconds(header_value: str | None, *, max_secs: float = 300.0) -> float | None:
    if not header_value:
        return None
    raw = header_value.strip()
    if raw.isdigit():
        return min(max_secs, max(0.0, float(int(raw))))
    try:
        dt = parsedate_to_datetime(raw)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return min(max_secs, max(0.0, (dt - datetime.now(timezone.utc)).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return None


def _is_mock_http_client(client: httpx.Client) -> bool:
    return isinstance(getattr(client, "_transport", None), httpx.MockTransport)


def _eval_cached_robots_entry(
    entry: dict[str, Any],
    *,
    origin: str,
    url: str,
    user_agent: str,
) -> tuple[bool, float]:
    kind = entry.get("kind")
    if kind == "tls_error":
        raise TLSVerificationError(str(entry.get("message") or f"Lỗi xác thực chứng chỉ TLS ({origin})"))
    if kind == "allow_all":
        return True, 0.0
    if kind == "deny_all":
        return False, 0.0
    rp: RobotFileParser = entry["parser"]
    if not rp.can_fetch(user_agent, url):
        return False, 0.0
    return True, float(entry.get("delay") or 0.0)


def check_robots_txt_fail_closed(
    client: httpx.Client,
    url: str,
    *,
    user_agent: str = DEFAULT_USER_AGENT,
    dns_resolver: Callable[[str, int], list[str]] | None = None,
    robots_cache: dict[str, dict[str, Any]] | None = None,
) -> tuple[bool, float]:
    """Đọc `robots.txt` BOM-safe (có cache theo origin) + `Request-rate`/`Crawl-delay`; lỗi/timeout/401/403/>=500 -> từ chối."""
    parsed = urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if robots_cache is not None and origin in robots_cache:
        return _eval_cached_robots_entry(robots_cache[origin], origin=origin, url=url, user_agent=user_agent)

    robots_url = f"{origin}/robots.txt"
    ok_pub, _ = is_safe_public_url(robots_url, resolve_dns=True, fail_closed_on_dns_error=True, dns_resolver=dns_resolver)
    if not ok_pub:
        if robots_cache is not None:
            robots_cache[origin] = {"kind": "deny_all"}
        return False, 0.0
    try:
        r = client.get(robots_url, follow_redirects=False, timeout=10.0)
        if r.status_code in (404, 410):
            if robots_cache is not None:
                robots_cache[origin] = {"kind": "allow_all"}
            return True, 0.0
        if r.status_code in STOP_AUTH_STATUSES or r.status_code >= 500 or r.status_code in REDIRECT_STATUSES:
            if robots_cache is not None:
                robots_cache[origin] = {"kind": "deny_all"}
            return False, 0.0
        clean = (r.text or "").lstrip("\ufeff")[:250_000]
        rp = RobotFileParser()
        rp.parse(clean.splitlines())
        delays: list[float] = []
        cd = rp.crawl_delay(user_agent)
        if cd is not None:
            delays.append(float(cd))
        rr = rp.request_rate(user_agent)
        if rr is not None and rr.requests > 0:
            delays.append(float(rr.seconds) / float(rr.requests))
        eff_delay = max(delays) if delays else 0.0
        if robots_cache is not None:
            robots_cache[origin] = {"kind": "parsed", "parser": rp, "delay": eff_delay}
        if not rp.can_fetch(user_agent, url):
            return False, 0.0
        return True, eff_delay
    except Exception as exc:
        if _is_tls_verification_error(exc):
            msg = f"Lỗi xác thực chứng chỉ TLS khi kiểm tra robots.txt ({origin}): {exc}"
            if robots_cache is not None:
                robots_cache[origin] = {"kind": "tls_error", "message": msg}
            logger.warning("robots.txt lỗi xác thực TLS cho %s: %s", origin, exc)
            raise TLSVerificationError(msg) from exc
        if robots_cache is not None:
            robots_cache[origin] = {"kind": "deny_all"}
        logger.debug("robots.txt fail-closed deny cho %s: %s", origin, exc)
        return False, 0.0


def fetch_authorized_url_fail_closed(
    url: str,
    *,
    allowlist_cfg: dict[str, Any],
    source_id: str = "",
    etag: str = "",
    last_modified: str = "",
    max_hops: int = 4,
    max_bytes: int = MAX_RESPONSE_BYTES,
    check_robots: bool = True,
    db: DualDatabaseAdapter | None = None,
    http_client: httpx.Client | None = None,
    dns_resolver: Callable[[str, int], list[str]] | None = None,
    robots_cache: dict[str, dict[str, Any]] | None = None,
    last_host_fetch_at: dict[str, float] | None = None,
    respect_crawl_delay: bool = True,
    sleep_fn: Callable[[float], None] | None = None,
    now_iso: str = "",
) -> dict[str, Any]:
    """Tải 1 URL tuân thủ: `follow_redirects=False` + DNS-SSRF từng hop + `robots.txt` + dừng `401/403/407/451`."""
    owns_client = http_client is None
    client = http_client or httpx.Client(
        timeout=20.0,
        headers={"User-Agent": DEFAULT_USER_AGENT},
        verify=_build_strict_ssl_context(),
    )
    registry = WebCrawlRegistryStore(adapter=db) if db is not None else None
    req_headers = {"User-Agent": DEFAULT_USER_AGENT, "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.6"}
    if etag.strip():
        req_headers["If-None-Match"] = etag.strip()
    if last_modified.strip():
        req_headers["If-Modified-Since"] = last_modified.strip()

    current_url = url
    matched_src: dict[str, Any] | None = None
    try:
        for hop in range(max(0, min(8, max_hops)) + 1):
            ok_allow, src_cfg, err = validate_url_against_allowlist(
                current_url,
                allowlist_cfg,
                source_id=source_id,
                resolve_dns=True,
                fail_closed_on_dns_error=True,
                dns_resolver=dns_resolver,
            )
            if not ok_allow or src_cfg is None:
                if registry is not None:
                    canon = canonicalize_url(current_url)
                    registry.upsert_record(
                        url_hash=compute_url_hash(canon),
                        source_id=source_id or "unknown",
                        canonical_url=canon,
                        hostname=normalize_hostname(urlparse(canon).hostname or ""),
                        title="",
                        content_hash="",
                        etag="",
                        last_modified="",
                        target_bucket=(src_cfg or {}).get("target_bucket", ""),
                        candidate_id="",
                        status="blocked_ssrf",
                        crawler_mode="http_cheerio",
                        note=err[:350],
                        last_http_status=0,
                    )
                raise SSRFBlockedError(err)
            matched_src = src_cfg

            crawl_delay = 0.0
            if check_robots and hop == 0:
                allowed_rb, crawl_delay = check_robots_txt_fail_closed(
                    client,
                    current_url,
                    dns_resolver=dns_resolver,
                    robots_cache=robots_cache,
                )
                if not allowed_rb:
                    raise RobotsDisallowedError(f"robots.txt từ chối hoặc không tải được (fail-closed): {current_url}")

            cur_host = normalize_hostname(urlparse(current_url).hostname or "")
            clamped_delay = min(MAX_CRAWL_DELAY_SLEEP_SECS, max(0.0, float(crawl_delay or 0.0)))
            should_sleep = respect_crawl_delay and clamped_delay > 0.0 and (sleep_fn is not None or not _is_mock_http_client(client))
            if should_sleep and cur_host:
                now_mono = time.monotonic()
                if last_host_fetch_at is not None:
                    prev_mono = last_host_fetch_at.get(cur_host)
                    wait_s = (clamped_delay - (now_mono - prev_mono)) if prev_mono is not None else 0.0
                else:
                    wait_s = clamped_delay
                if wait_s > 0.0:
                    (sleep_fn or time.sleep)(wait_s)
            if last_host_fetch_at is not None and cur_host:
                last_host_fetch_at[cur_host] = time.monotonic()

            try:
                with client.stream("GET", current_url, headers=req_headers, follow_redirects=False) as resp:
                    code = int(resp.status_code)
                    if code in REDIRECT_STATUSES:
                        loc = resp.headers.get("location")
                        if not loc:
                            raise SSRFBlockedError(f"HTTP {code} thiếu header Location: {current_url}")
                        if hop >= max_hops:
                            raise SSRFBlockedError(f"Vượt quá {max_hops} bước redirect: {current_url}")
                        current_url = urljoin(current_url, loc)
                        continue

                    if code in STOP_AUTH_STATUSES:
                        if registry is not None:
                            canon = canonicalize_url(current_url)
                            registry.upsert_record(
                                url_hash=compute_url_hash(canon),
                                source_id=str(matched_src["id"]),
                                canonical_url=canon,
                                hostname=normalize_hostname(urlparse(canon).hostname or ""),
                                title="",
                                content_hash="",
                                etag="",
                                last_modified="",
                                target_bucket=str(matched_src.get("target_bucket") or ""),
                                candidate_id="",
                                status="restricted_stopped",
                                crawler_mode=str(matched_src.get("mode") or "http_cheerio"),
                                note=f"Dừng ngay theo chính sách tuân thủ: HTTP {code}",
                                now_iso=now_iso,
                                last_http_status=code,
                            )
                        raise AccessRestrictedError(f"Nguồn từ chối truy cập HTTP {code} (dừng fail-closed): {current_url}", http_status=code)

                    if code == 304:
                        return {
                            "ok": True,
                            "not_modified": True,
                            "status_code": 304,
                            "final_url": current_url,
                            "source_id": str(matched_src["id"]),
                            "etag": resp.headers.get("etag") or etag,
                            "last_modified": resp.headers.get("last-modified") or last_modified,
                            "body": b"",
                            "content_type": "",
                        }

                    if code in (429, 503):
                        ra = parse_retry_after_seconds(resp.headers.get("retry-after"))
                        raise RateLimitedError(f"HTTP {code} (Retry-After={ra}s): {current_url}", http_status=code)

                    cl = resp.headers.get("content-length")
                    if cl and cl.isdigit() and int(cl) > max_bytes:
                        raise GzipBombError(f"Content-Length {cl} > trần {max_bytes} bytes.")

                    buf = bytearray()
                    for chunk in resp.iter_bytes(32_768):
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            raise GzipBombError(f"Stream vượt trần {max_bytes} bytes: {current_url}")

                    body = safe_gunzip_bytes(bytes(buf), max_bytes=max(max_bytes, MAX_DECOMPRESSED_BYTES))
                    ctype = (resp.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
                    if "xml" in ctype or body.lstrip()[:5] == b"<?xml":
                        assert_safe_xml_bytes(body)

                    return {
                        "ok": code == 200,
                        "not_modified": False,
                        "status_code": code,
                        "final_url": current_url,
                        "source_id": str(matched_src["id"]),
                        "target_bucket": str(matched_src.get("target_bucket") or ""),
                        "etag": (resp.headers.get("etag") or "")[:160],
                        "last_modified": (resp.headers.get("last-modified") or "")[:120],
                        "content_type": ctype,
                        "body": body,
                    }
            except DeepResearchError:
                raise
            except Exception as exc:
                if _is_tls_verification_error(exc):
                    raise TLSVerificationError(
                        f"Lỗi xác thực chứng chỉ TLS khi tải {current_url}: {exc}"
                    ) from exc
                raise
        raise SSRFBlockedError(f"Vượt quá {max_hops} bước redirect: {url}")
    finally:
        if owns_client:
            client.close()


# ==============================================================================
# GIAI ĐOẠN 4: LÀM SẠCH HTML (`clip-path` + CSS) & QUÉT `SK-18` TOÀN VĂN
# ==============================================================================
def _is_hidden_inline_style_py(style_raw: str, *, allow_display_none: bool = False) -> bool:
    """Kiểm tra inline CSS từng declaration (xử lý `/*comment*/` -> space, `!important`, `clip-path`)."""
    s = _CSS_NL_RE.sub("\n", style_raw or "")
    s = _STYLE_TOK_RE.sub(lambda m: m.group(1) if m.group(1) else (" " if m.group(2) else '""'), s)
    for decl in s.split(";"):
        prop, sep, val = decl.partition(":")
        if not sep:
            continue
        p = prop.strip(" \t\n").lower()
        v = _IMPORTANT_RE.sub("", val.strip(" \t\n").lower()).rstrip(" \t\n")
        if (p, v) in _HIDING_DECLS:
            if allow_display_none and p == "display" and v == "none":
                continue
            return True
        if p in _ZERO_PROPS and _ZERO_VAL_RE.fullmatch(v):
            return True
        norm_v = re.sub(r"\s+", " ", v)
        if p in ("clip-path", "-webkit-clip-path") and _CLIP_PATH_HIDE_RE.fullmatch(norm_v):
            return True
        if p == "clip" and _LEGACY_CLIP_ZERO_RE.fullmatch(norm_v):
            return True
    return False


def is_hidden_inline_style_py(style_raw: str) -> bool:
    """Kiểm tra inline CSS từng declaration (xử lý `/*comment*/` -> space, `!important`, `clip-path`)."""
    return _is_hidden_inline_style_py(style_raw, allow_display_none=False)


_ASPNET_VIEWSTATE_RE = re.compile(
    r"""<input\b[^>]*\b(?:name|id)\s*=\s*(?:"__VIEWSTATE"|'__VIEWSTATE')""",
    re.IGNORECASE,
)


def _has_aspnet_viewstate_marker(html: str) -> bool:
    """Kiểm tra tài liệu HTML có chứa marker ASP.NET WebForms `__VIEWSTATE` hay không."""
    return bool(_ASPNET_VIEWSTATE_RE.search(html or ""))


def _is_aspnet_root_form_wrapper(tag: str, amap: dict[str, str]) -> bool:
    """Nhận diện thẻ `<form>` bao trùm toàn trang ASP.NET WebForms CHỈ theo `id` (`form1`/`aspnetForm`)."""
    if tag != "form":
        return False
    return amap.get("id", "").strip().lower() in _ASPNET_ROOT_FORM_IDS


def _pop_open_tag(stack: list[str], tag: str, max_unwind: int = 8) -> None:
    for idx in range(len(stack) - 1, max(-1, len(stack) - 1 - max_unwind), -1):
        if stack[idx] == tag:
            del stack[idx:]
            return


class _SafeAiHtmlParser(HTMLParser):
    def __init__(self, *, has_aspnet_viewstate: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._skip_depth = 0
        self._skip_tag = ""
        self._open_tags: list[str] = []
        self._has_aspnet_viewstate = bool(has_aspnet_viewstate)
        self._used_root_form_exception = False
        self.parts: list[str] = []
        self.removed_hidden = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            if t == self._skip_tag and t not in _VOID_TAGS:
                self._skip_depth += 1
            return
        if t == "body" and "head" in self._open_tags:
            _pop_open_tag(self._open_tags, "head")
        amap = {k.lower(): (v or "") for k, v in attrs}
        is_direct_body_child = bool(self._open_tags) and self._open_tags[-1] == "body"
        is_root_form_candidate = (
            self._has_aspnet_viewstate
            and not self._used_root_form_exception
            and is_direct_body_child
            and _is_aspnet_root_form_wrapper(t, amap)
        )
        hidden = (
            t in _NOISE_TAGS
            or amap.get("aria-hidden", "").strip().lower() == "true"
            or ("hidden" in amap and amap["hidden"].strip().lower() != "false")
            or _is_hidden_inline_style_py(amap.get("style", ""), allow_display_none=is_root_form_candidate)
        )
        if hidden:
            self.removed_hidden += 1
            if t not in _VOID_TAGS:
                self._skip_tag = t
                self._skip_depth = 1
            return
        if is_root_form_candidate:
            self._used_root_form_exception = True
        if t not in _VOID_TAGS:
            self._open_tags.append(t)
        if t in ("p", "div", "section", "article", "h1", "h2", "h3", "h4", "li", "tr", "br"):
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if self._skip_depth > 0:
            if t == self._skip_tag and t not in _VOID_TAGS:
                self._skip_depth -= 1
                if self._skip_depth == 0:
                    self._skip_tag = ""
            return
        if t not in _VOID_TAGS and self._open_tags:
            _pop_open_tag(self._open_tags, t)

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data:
            self.parts.append(data)


def sanitize_html_for_ai_py(html: str) -> dict[str, Any]:
    """Trích văn bản sạch NFC chống Indirect Prompt Injection."""
    raw = html or ""
    tm = _TITLE_RE.search(raw)
    raw_title = tm.group(1) if tm else ""
    clean_title, t_inv = strip_invisible_ai_chars(raw_title)
    clean_title = normalize_tcvn6909(" ".join(clean_title.split()))[:240]

    p = _SafeAiHtmlParser(has_aspnet_viewstate=_has_aspnet_viewstate_marker(raw))
    p.feed(raw)
    p.close()
    clean_txt, inv = strip_invisible_ai_chars("".join(p.parts))
    clean_txt = normalize_tcvn6909(clean_txt)
    lines = [" ".join(ln.split()) for ln in clean_txt.splitlines()]
    md = "\n\n".join(ln for ln in lines if ln)
    return {
        "title": clean_title,
        "text": md,
        "removed_hidden": p.removed_hidden,
        "removed_invisible_chars": inv + t_inv,
    }


def sanitize_and_scan_web_content(
    *,
    raw_content: str,
    title: str,
    target_bucket: str,
    is_html: bool = False,
    confidence_score: float = 0.82,
) -> dict[str, Any]:
    """Giai đoạn 4 hoàn chỉnh: làm sạch HTML/invisible chars + quét trượt toàn văn `SK-18` (120k chars)."""
    from src.agents.learning_governor_agent import load_governance_rules

    removed_hidden = 0
    if is_html:
        san = sanitize_html_for_ai_py(raw_content)
        clean_text = san["text"][:120_000]
        eff_title = normalize_tcvn6909(title or san["title"])[:240]
        removed_hidden = san["removed_hidden"]
        removed_inv = san["removed_invisible_chars"]
    else:
        t_clean, removed_inv = strip_invisible_ai_chars(raw_content)
        clean_text = normalize_tcvn6909(t_clean).strip()[:120_000]
        eff_title = normalize_tcvn6909(title).strip()[:240]

    passed, violations = scan_full_text_with_sk18(
        text=clean_text,
        title=eff_title,
        trigger_error="",
        target_bucket=target_bucket,
        confidence_score=confidence_score,
        gov_rules=load_governance_rules(),
        origin="deep_research_stage4",
    )
    return {
        "ok": passed,
        "quarantined": not passed,
        "error_code": "" if passed else "SK18InjectionHit",
        "title": eff_title,
        "clean_markdown": clean_text,
        "violations": violations,
        "removed_hidden": removed_hidden,
        "removed_invisible_chars": removed_inv,
    }


# ==============================================================================
# GIAI ĐOẠN 5: TỔNG HỢP 3 VÒNG -> EVERGREEN MARKDOWN (`MultiRoundSynthesisStage`)
# ==============================================================================
def _split_into_rag_sections(claims: list[str], *, min_len: int = 600, max_len: int = 1100) -> list[str]:
    """Gom các đoạn nhận định thành mục tự đủ ngữ cảnh ~600–1,100 ký tự khớp `1200/200`."""
    sections: list[str] = []
    buf: list[str] = []
    cur_len = 0
    for cl in claims:
        seg = cl.strip()
        if not seg:
            continue
        if len(seg) > max_len:
            if buf:
                sections.append("\n\n".join(buf))
                buf, cur_len = [], 0
            for pos in range(0, len(seg), max_len - 100):
                sections.append(seg[pos : pos + max_len].strip())
            continue
        if cur_len + len(seg) + 2 > max_len and cur_len >= min_len:
            sections.append("\n\n".join(buf))
            buf, cur_len = [seg], len(seg)
        else:
            buf.append(seg)
            cur_len += len(seg) + 2
    if buf:
        sections.append("\n\n".join(buf))
    return sections


def _extract_keywords(topic_query: str, text: str, max_kw: int = 10) -> list[str]:
    tokens = re.findall(r"(?:ISO|TCVN|QCVN|NĐ|TT|QH)\s*[\d/-]+|[A-Za-zÀ-ỹà-ỹ0-9_-]{4,}", f"{topic_query} {text[:2500]}")
    stop = {"theo", "trong", "dành", "được", "những", "quyết", "thông", "cùng", "hoặc", "nhằm", "việc", "trên", "dưới"}
    out: list[str] = []
    seen: set[str] = set()
    for tok in tokens:
        t = " ".join(tok.split())
        low = t.lower()
        if low in stop or low in seen:
            continue
        seen.add(low)
        out.append(t)
        if len(out) >= max_kw:
            break
    return out


def _fold_vietnamese_ascii(text: str) -> str:
    """Chuyển tiếng Việt NFC sang chữ thường không dấu (đ -> d) để đối chiếu từ khóa tất định."""
    norm = normalize_tcvn6909(str(text or "")).replace("đ", "d").replace("Đ", "D")
    decomposed = unicodedata.normalize("NFD", norm)
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return " ".join(stripped.lower().split())


def evaluate_source_topic_relevance(
    topic_query: str,
    *,
    title: str = "",
    content_markdown: str = "",
    legal_doc_no: str = "",
) -> dict[str, Any]:
    """Cổng tất định kiểm tra mức liên quan giữa nguồn web đã tải và `topic_query` (chặn rác trang chủ)."""
    q_fold = _fold_vietnamese_ascii(topic_query)
    hay_fold = _fold_vietnamese_ascii(f"{title}\n{legal_doc_no}\n{content_markdown[:MAX_SOURCE_CHARS_ROUND1]}")

    legal_codes = sorted({m.group(1).lower() for m in _LEGAL_CODE_RE.finditer(q_fold)})
    std_codes = sorted({" ".join(m.group(1).lower().split()) for m in _STD_CODE_RE.finditer(q_fold)})
    explicit_codes = legal_codes + std_codes

    matched_codes: list[str] = []
    for code in legal_codes:
        if re.search(rf"(?<!\d){re.escape(code)}(?!\d)", hay_fold):
            matched_codes.append(code)
    for sc in std_codes:
        prefix, num = sc.split(None, 1) if " " in sc else ("", sc)
        if re.search(rf"\b{re.escape(prefix)}\s*{re.escape(num)}\b", hay_fold):
            matched_codes.append(sc)

    raw_tokens = re.findall(r"[a-z0-9]+(?:-[a-z0-9]+)?", q_fold)
    acronyms = sorted({tok for tok in raw_tokens if tok in _DOMAIN_ACRONYMS})
    matched_acronyms = [a for a in acronyms if re.search(rf"(?<![a-z0-9]){re.escape(a)}(?![a-z0-9])", hay_fold)]

    content_tokens: list[str] = []
    seen_tok: set[str] = set()
    for tok in raw_tokens:
        if len(tok) < 2 or tok.isdigit() or tok in _RELEVANCE_STOPWORDS or tok in _DOMAIN_ACRONYMS:
            continue
        if tok not in seen_tok:
            seen_tok.add(tok)
            content_tokens.append(tok)

    matched_tokens = [
        t for t in content_tokens if re.search(rf"(?<![a-z0-9]){re.escape(t)}(?![a-z0-9])", hay_fold)
    ]

    # Bigram tiếng Việt (ghép 2 âm tiết/từ chuyên môn liền kề, loại cụm hành chính chung chung)
    bigrams: list[str] = []
    seen_bg: set[str] = set()
    for i in range(len(raw_tokens) - 1):
        a, b = raw_tokens[i], raw_tokens[i + 1]
        if a in _RELEVANCE_STOPWORDS or b in _RELEVANCE_STOPWORDS:
            continue
        if a.isdigit() or b.isdigit() or len(a) < 2 or len(b) < 2:
            continue
        bg = f"{a} {b}"
        if bg in _GENERIC_VN_BIGRAMS or bg in seen_bg:
            continue
        seen_bg.add(bg)
        bigrams.append(bg)
    matched_bigrams = [bg for bg in bigrams if re.search(rf"(?<![a-z0-9]){re.escape(bg)}(?![a-z0-9])", hay_fold)]

    title_fold = _fold_vietnamese_ascii(f"{title} {legal_doc_no}")
    coverage = (len(matched_tokens) / len(content_tokens)) if content_tokens else 0.0
    # Đếm số đoạn văn (hoặc tiêu đề) thật sự nhắc tới cụm từ/mã chính -> chặn trang chủ tin tổng hợp chỉ có 1 headline lạc lõng
    body_paras = [_fold_vietnamese_ascii(p) for p in re.split(r"\n{2,}", content_markdown[:MAX_SOURCE_CHARS_ROUND1]) if len(p.strip()) >= 25]
    key_terms = matched_codes + matched_acronyms + matched_bigrams
    title_has_key = any(re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", title_fold) for k in key_terms) if key_terms else False
    para_term_counts = (
        [sum(1 for k in key_terms if re.search(rf"(?<![a-z0-9]){re.escape(k)}(?![a-z0-9])", p)) for p in body_paras]
        if key_terms
        else []
    )
    matching_paras = sum(1 for c in para_term_counts if c > 0)
    max_para_terms = max(para_term_counts, default=0)
    long_doc_scattered = len(content_markdown) > 3_000 and (not title_has_key) and (
        matching_paras < 2 or (not matched_codes and max_para_terms < 2)
    )

    if explicit_codes:
        passed = bool(matched_codes) and not long_doc_scattered
        reason = "matched_explicit_code" if passed else ("scattered_single_mention_in_long_page" if matched_codes else "missing_explicit_code")
    elif acronyms:
        has_acr_ctx = len(matched_acronyms) >= 1 and (len(matched_bigrams) >= 1 or len(matched_tokens) >= 2)
        passed = has_acr_ctx and not long_doc_scattered
        reason = "matched_acronym_and_context" if passed else ("scattered_single_mention_in_long_page" if has_acr_ctx else "missing_domain_acronym_or_context")
    elif len(bigrams) >= 2:
        has_bg = len(matched_bigrams) >= 2 and coverage >= 0.35
        passed = has_bg and not long_doc_scattered
        reason = "matched_topic_phrases" if passed else ("scattered_single_mention_in_long_page" if has_bg else "low_topic_phrase_overlap")
    elif len(content_tokens) >= 2:
        min_tok = min(3, len(content_tokens))
        passed = len(matched_bigrams) >= 1 or (len(matched_tokens) >= min_tok and coverage >= 0.50)
        reason = "matched_topic_keywords" if passed else "low_topic_keyword_overlap"
    else:
        passed = bool(matched_tokens) or not raw_tokens
        reason = "short_query_match" if passed else "short_query_mismatch"

    return {
        "passed": passed,
        "reason": reason,
        "explicit_codes": explicit_codes,
        "matched_codes": matched_codes,
        "matched_acronyms": matched_acronyms,
        "matched_bigrams_count": len(matched_bigrams),
        "title_has_key": title_has_key,
        "matching_paras_count": matching_paras,
        "matched_tokens_count": len(matched_tokens),
        "total_content_tokens": len(content_tokens),
        "keyword_coverage": round(coverage, 3),
    }


def synthesize_evergreen_markdown_bundle(
    *,
    topic_query: str,
    target_bucket: str,
    sources: list[SynthesisSourceInput],
    doc_code: str = "",
    stage_to_buffer: bool = False,
    require_topic_relevance: bool = True,
    db: DualDatabaseAdapter | None = None,
    emit_trace: bool = True,
) -> dict[str, Any]:
    """Chạy 3 vòng tổng hợp trích xuất tất định (Phân rã -> Xác minh chéo ưu tiên `.gov.vn` -> Evergreen Markdown).

    Fail-closed: nếu không có nguồn sạch, phát hiện `SK18InjectionHit`, toàn bộ nguồn `superseded`
    mà không có bản thay thế `in_force`/`amended`, hoặc toàn bộ nguồn lệch chủ đề (`TopicRelevanceMismatch`)
    -> hủy bundle, không đẩy rác vào Staging.
    """
    synthesis_mode = "extractive_deterministic"
    if target_bucket not in VALID_RAG_BUCKETS:
        raise ValueError(f"target_bucket không hợp lệ: '{target_bucket}'")
    if not sources:
        return {
            "ok": False,
            "error_code": "SynthesisConflictOrFailure",
            "reason": "Không có nguồn đầu vào để tổng hợp.",
        }

    # Vòng 0/4: Quét lại toàn văn SK-18 trên từng nguồn trước khi tổng hợp
    clean_sources: list[dict[str, Any]] = []
    for src in sources:
        scan = sanitize_and_scan_web_content(
            raw_content=src.content_markdown[:MAX_SOURCE_CHARS_ROUND1],
            title=src.title or src.url,
            target_bucket=target_bucket,
            is_html=False,
        )
        if not scan["ok"]:
            return {
                "ok": False,
                "error_code": "SK18InjectionHit",
                "reason": f"Nguồn '{src.url}' bị cách ly bởi SK-18: {', '.join(scan['violations'])}",
                "violations": scan["violations"],
            }
        tier = src.authority_tier or infer_authority_tier(src.url)
        clean_sources.append(
            {
                "url": canonicalize_url(src.url),
                "title": scan["title"],
                "authority_tier": tier,
                "authority_rank": AUTHORITY_RANK.get(tier, 1),
                "effective_status": src.effective_status,
                "effective_date": src.effective_date,
                "legal_doc_no": src.legal_doc_no,
                "content_sha256": hashlib.sha256(scan["clean_markdown"].encode("utf-8")).hexdigest()[:32],
                "fetched_at": src.fetched_at or datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "markdown": scan["clean_markdown"],
            }
        )

    # Vòng 1: Phân rã nhận định / điều khoản theo đoạn văn sạch
    all_claims: list[tuple[int, str, str]] = []  # (authority_rank, url, claim)
    seen_claim_hash: set[str] = set()
    for cs in sorted(clean_sources, key=lambda x: -x["authority_rank"]):
        paras = [p.strip() for p in re.split(r"\n{2,}", cs["markdown"]) if len(p.strip()) >= 30]
        for p in paras:
            ch = compute_content_hash(p)
            if ch in seen_claim_hash:
                continue
            seen_claim_hash.add(ch)
            all_claims.append((cs["authority_rank"], cs["url"], p))

    # Vòng 2: Xác minh chéo & giải quyết mâu thuẫn hiệu lực (ưu tiên gov_official `.gov.vn`)
    statuses = {cs["effective_status"] for cs in clean_sources}
    conflicts_resolved = 0
    if statuses == {"superseded"}:
        return {
            "ok": False,
            "error_code": "SynthesisConflictOrFailure",
            "reason": "Toàn bộ nguồn đều ở trạng thái `superseded` (hết hiệu lực) — fail-closed, không tạo tri thức cũ.",
        }
    active_sources = [cs for cs in clean_sources if cs["effective_status"] != "superseded"]
    if len(active_sources) < len(clean_sources):
        conflicts_resolved += len(clean_sources) - len(active_sources)

    # Cổng kiểm tra độ liên quan chủ đề tất định (chống đóng gói rác trang chủ/tin không liên quan)
    topic_nfc = normalize_tcvn6909(topic_query).strip()
    relevance_checks: list[dict[str, Any]] = []
    dropped_irrelevant_urls: list[str] = []
    if require_topic_relevance:
        relevant_sources: list[dict[str, Any]] = []
        for cs in active_sources:
            rel = evaluate_source_topic_relevance(
                topic_nfc,
                title=cs["title"],
                content_markdown=cs["markdown"],
                legal_doc_no=cs["legal_doc_no"],
            )
            relevance_checks.append({"url": cs["url"], **rel})
            if rel["passed"]:
                relevant_sources.append(cs)
            else:
                dropped_irrelevant_urls.append(cs["url"])
        if not relevant_sources:
            return {
                "ok": False,
                "error_code": "TopicRelevanceMismatch",
                "synthesis_mode": synthesis_mode,
                "reason": (
                    f"Nguồn đã tải không đủ độ liên quan với chủ đề '{topic_nfc[:120]}' "
                    f"(đã loại {len(dropped_irrelevant_urls)} nguồn lệch chủ đề — fail-closed, không đưa rác vào Staging)."
                ),
                "dropped_irrelevant_urls": dropped_irrelevant_urls,
                "relevance_checks": relevance_checks,
            }
        active_sources = relevant_sources

    top_source = max(active_sources, key=lambda x: x["authority_rank"])
    winner_tier = str(top_source["authority_tier"])
    if len({cs["effective_status"] for cs in active_sources}) > 1:
        conflicts_resolved += 1
    winning_status = str(top_source["effective_status"])

    # Vòng 3: Xuất Evergreen Markdown theo chuẩn EXTERNAL_AI_KB_INGESTION_PROMPT.md
    today_tag = datetime.now().strftime("%Y%m%d")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", topic_nfc).strip("_").lower()[:36] or "topic"
    bundle_id = f"rsb_{today_tag}_{slug}"
    final_doc_code = doc_code.strip() or f"TH_{slug.upper()[:28]}_{today_tag}"
    refresh_days = 30 if target_bucket in ("kb_vietnam_laws", "kb_conformity_regulations") else 90

    active_urls = {cs["url"] for cs in active_sources}
    ordered_claims = [c for _r, u, c in all_claims if u in active_urls]
    sections = _split_into_rag_sections(ordered_claims, min_len=600, max_len=1100)
    full_body_for_kw = "\n".join(ordered_claims)
    keywords = _extract_keywords(topic_nfc, full_body_for_kw, max_kw=10)
    std_codes = sorted(
        {
            m.group(0).strip()
            for m in re.finditer(r"\b(?:ISO|TCVN|QCVN)\s*\d+(?:[-:]\d+)*\b", f"{topic_nfc} {full_body_for_kw}")
        }
    )[:12]
    legal_no = next((cs["legal_doc_no"] for cs in active_sources if cs["legal_doc_no"]), "")
    eff_date = next((cs["effective_date"] for cs in active_sources if cs["effective_date"]), "")
    verified_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    md_sections: list[str] = []
    for idx, sec in enumerate(sections, 1):
        sec_kw = ", ".join(_extract_keywords(topic_nfc, sec, max_kw=5)) or ", ".join(keywords[:5])
        md_sections.extend(
            [
                f"## {idx}. Tổng hợp nội dung chuyên đề — Phần {idx}",
                "",
                sec,
                "",
                f"**Từ khóa tra cứu:** {sec_kw}",
                "",
            ]
        )

    src_table = [
        "## Nguồn tham chiếu & truy vết hiệu lực",
        "",
        "| URL nguồn | Hạng tin cậy | Hiệu lực | SHA-256 | Thời điểm thu thập |",
        "| :--- | :---: | :---: | :---: | :--- |",
    ]
    for cs in clean_sources:
        if cs["url"] in dropped_irrelevant_urls:
            continue
        src_table.append(
            f"| {cs['url']} | `{cs['authority_tier']}` | `{cs['effective_status']}` | `{cs['content_sha256'][:12]}` | `{cs['fetched_at']}` |"
        )

    body_text = "\n".join([f"# {topic_nfc}", "", *md_sections, *src_table, ""])
    body_sha = hashlib.sha256(body_text.encode("utf-8")).hexdigest()[:32]
    frontmatter: dict[str, Any] = {
        "target_bucket": target_bucket,
        "source_title": topic_nfc,
        "doc_code": final_doc_code,
        "standard_codes": std_codes,
        "legal_doc_no": legal_no,
        "effective_status": winning_status,
        "effective_date": eff_date,
        "keywords": keywords,
        "summary": normalize_tcvn6909((ordered_claims[0] if ordered_claims else topic_nfc)[:280]),
        "provenance_urls": [cs["url"] for cs in active_sources],
        "synthesis_mode": synthesis_mode,
        "verified_at": verified_at,
        "refresh_interval_days": refresh_days,
        "content_sha256": body_sha,
    }
    fm_lines = ["---"]
    for k, v in frontmatter.items():
        fm_lines.append(f"{k}: {json.dumps(v, ensure_ascii=False)}")
    fm_lines.extend(["---", ""])
    evergreen_md = normalize_tcvn6909("\n".join(fm_lines) + body_text)

    # Quét lại SK-18 toàn văn trên Evergreen Markdown thành phẩm
    final_scan = sanitize_and_scan_web_content(
        raw_content=evergreen_md,
        title=topic_nfc,
        target_bucket=target_bucket,
        is_html=False,
    )
    if not final_scan["ok"]:
        return {
            "ok": False,
            "error_code": "SK18InjectionHit",
            "reason": f"Evergreen Markdown bị SK-18 chặn: {', '.join(final_scan['violations'])}",
            "violations": final_scan["violations"],
        }

    staged_cid = ""
    if stage_to_buffer:
        adapter = db or DualDatabaseAdapter()
        staging = KnowledgeStagingStore(adapter=adapter)
        created = staging.stage_web_candidate(
            session_id=bundle_id,
            title=f"[DeepResearch] {topic_nfc}"[:200],
            synthesized_content=evergreen_md[:120_000],
            knowledge_category="vietnam_law_compliance" if target_bucket == "kb_vietnam_laws" else "domain_best_practice",
            suggested_bucket=target_bucket,
            confidence_score=0.86 if winner_tier in ("gov_official", "standards_body") else 0.78,
            source_excerpt=frontmatter["summary"][:300],
            dedup_hash=body_sha,
            payload={
                "bundle_id": bundle_id,
                "doc_code": final_doc_code,
                "provenance_urls": frontmatter["provenance_urls"],
                "synthesis_mode": synthesis_mode,
            },
            ttl_days=14,
        )
        staged_cid = str((created or {}).get("candidate_id") or "")

    kept_source_records = [
        {k: v for k, v in cs.items() if k not in ("markdown", "authority_rank")}
        for cs in clean_sources
        if cs["url"] not in dropped_irrelevant_urls
    ]
    bundle = ResearchSynthesisBundle(
        bundle_id=bundle_id,
        topic_query=topic_nfc,
        target_bucket=target_bucket,
        source_records=kept_source_records,
        round1_claims_count=len(all_claims),
        round2_conflicts_resolved=conflicts_resolved,
        round2_authority_winner=winner_tier,
        evergreen_markdown_frontmatter=frontmatter,
        evergreen_markdown=evergreen_md,
        sk18_full_scan_passed=True,
        synthesis_mode=synthesis_mode,
        staged_candidate_id=staged_cid,
    )
    if emit_trace:
        record_trace_event(
            "web_research",
            payload={
                "stage": "synthesis",
                "bundle_id": bundle_id,
                "target_bucket": target_bucket,
                "synthesis_mode": synthesis_mode,
                "sources_count": len(kept_source_records),
                "dropped_irrelevant_count": len(dropped_irrelevant_urls),
                "claims_count": len(all_claims),
                "conflicts_resolved": conflicts_resolved,
                "staged_candidate_id": staged_cid,
                "total_tokens": 0,
            },
        )
    return {
        "ok": True,
        "synthesis_mode": synthesis_mode,
        "dropped_irrelevant_urls": dropped_irrelevant_urls,
        "bundle": bundle.model_dump(),
    }


def check_rag_eval_regression_gate(
    *,
    baseline_hit3: float,
    baseline_mrr5: float,
    after_hit3: float,
    after_mrr5: float,
    chunks_added: int = 20,
    min_chunks_for_gate: int = 20,
    max_allowed_drop: float = 0.02,
) -> dict[str, Any]:
    """Cổng RAG Eval (chặn nâng cấp nếu nạp >= 20 chunks làm `Hit@3` hoặc `MRR@5` giảm > 2%)."""
    hit3_delta = round(float(after_hit3) - float(baseline_hit3), 4)
    mrr5_delta = round(float(after_mrr5) - float(baseline_mrr5), 4)
    enforced = int(chunks_added) >= int(min_chunks_for_gate)
    regressed = enforced and (hit3_delta < -abs(max_allowed_drop) or mrr5_delta < -abs(max_allowed_drop))
    return {
        "ok": not regressed,
        "enforced": enforced,
        "error_code": "RAGEvalRegression" if regressed else "",
        "hit3_delta": hit3_delta,
        "mrr5_delta": mrr5_delta,
        "max_allowed_drop": abs(max_allowed_drop),
    }


# ==============================================================================
# GIAI ĐOẠN 6: LÀM MỚI ĐỊNH KỲ (`PeriodicRefreshStage`)
# ==============================================================================
def scan_due_periodic_refreshes(
    *,
    db: DualDatabaseAdapter | None = None,
    now: datetime | None = None,
    limit: int = 50,
) -> dict[str, Any]:
    """Liệt kê các URL trong `web_crawl_registry` có `next_refresh_at <= now()` để chạy conditional GET."""
    ref_dt = now or datetime.now()
    registry = WebCrawlRegistryStore(adapter=db or DualDatabaseAdapter())
    due = registry.list_due_refreshes(now_iso=ref_dt.isoformat(timespec="seconds"), limit=limit)
    return {
        "ok": True,
        "checked_at": ref_dt.isoformat(timespec="seconds"),
        "due_count": len(due),
        "items": due,
    }


def apply_conditional_refresh_result(
    *,
    url_hash: str,
    http_status: int,
    new_content_hash: str = "",
    new_etag: str = "",
    new_last_modified: str = "",
    sk18_blocked: bool = False,
    db: DualDatabaseAdapter | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Cập nhật vòng đời bản ghi sau conditional GET (`304` -> gia hạn 0 token LLM; đổi hash -> `superseded`)."""
    adapter = db or DualDatabaseAdapter()
    WebCrawlRegistryStore(adapter=adapter)
    row = adapter.fetchone(
        "SELECT content_hash, refresh_interval_days, etag, last_modified FROM web_crawl_registry WHERE url_hash = ?",
        (url_hash,),
    )
    if row is None:
        raise KeyError(f"Không tìm thấy url_hash '{url_hash}'.")
    old_hash = str(row[0] or "")
    days = max(1, min(365, int(row[1] or 30)))
    ref_dt = now or datetime.now()
    now_iso = ref_dt.isoformat(timespec="seconds")
    next_iso = (ref_dt + timedelta(days=days)).isoformat(timespec="seconds")

    if http_status == 304 or (http_status == 200 and new_content_hash and new_content_hash == old_hash):
        adapter.execute(
            """
            UPDATE web_crawl_registry
            SET next_refresh_at = ?, last_http_status = ?, etag = ?, last_modified = ?, updated_at = ?
            WHERE url_hash = ?
            """,
            (next_iso, int(http_status), new_etag or str(row[2] or ""), new_last_modified or str(row[3] or ""), now_iso, url_hash),
        )
        return {"ok": True, "action": "extended_not_modified", "llm_tokens_used": 0, "next_refresh_at": next_iso}

    if http_status in STOP_AUTH_STATUSES:
        adapter.execute(
            "UPDATE web_crawl_registry SET status = 'restricted_stopped', last_http_status = ?, updated_at = ? WHERE url_hash = ?",
            (int(http_status), now_iso, url_hash),
        )
        return {"ok": False, "action": "restricted_stopped", "error_code": "AccessRestrictedError", "http_status": int(http_status)}

    if http_status == 200 and new_content_hash and new_content_hash != old_hash:
        adapter.execute(
            """
            UPDATE web_crawl_registry
            SET effective_status = 'superseded', next_refresh_at = ?, last_http_status = 200,
                etag = ?, last_modified = ?, updated_at = ?,
                note = 'Phát hiện content_hash thay đổi — cần chạy lại Giai đoạn 3–5 Deep Research.'
            WHERE url_hash = ?
            """,
            (
                next_iso,
                new_etag or str(row[2] or ""),
                new_last_modified or str(row[3] or ""),
                now_iso,
                url_hash,
            ),
        )
        return {
            "ok": True,
            "action": "marked_superseded_resynthesis_required",
            "old_hash": old_hash,
            "new_hash": new_content_hash,
            "next_refresh_at": next_iso,
        }

    if sk18_blocked:
        adapter.execute(
            """
            UPDATE web_crawl_registry
            SET status = 'blocked_policy', next_refresh_at = ?, last_http_status = ?, updated_at = ?,
                note = 'SK-18 cách ly nội dung khi làm mới định kỳ — gia hạn next_refresh_at tránh lặp vô hạn.'
            WHERE url_hash = ?
            """,
            (next_iso, int(http_status), now_iso, url_hash),
        )
        return {
            "ok": False,
            "action": "quarantined_sk18",
            "error_code": "SK18InjectionHit",
            "http_status": int(http_status),
            "next_refresh_at": next_iso,
        }

    adapter.execute(
        "UPDATE web_crawl_registry SET next_refresh_at = ?, last_http_status = ?, updated_at = ? WHERE url_hash = ?",
        (next_iso, int(http_status), now_iso, url_hash),
    )
    return {"ok": False, "action": "http_error_recorded", "http_status": int(http_status), "next_refresh_at": next_iso}
