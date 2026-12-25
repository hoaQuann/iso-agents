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

from datetime import datetime, timedelta
import hashlib
import ipaddress
import logging
from pathlib import Path
import re
import socket
import time
from typing import Any, Callable, Literal
from urllib.parse import parse_qsl, urlencode, urlparse

from pydantic import BaseModel, Field
import yaml

from src.core.settings import PROJECT_ROOT, get_settings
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
    "csv_feed",
)

# Lọc lớp 2 (defense-in-depth theo Scrapling `_sanitize_for_ai`): loại ký tự Unicode độ rộng 0 & control chars
_INVISIBLE_AI_CHARS_RE = re.compile(r"[\u200b\u200c\u200d\ufeff\u2060\u180e\x00-\x08\x0b\x0c\x0e-\x1f]")


def strip_invisible_ai_chars(text: str) -> tuple[str, int]:
    """Loại ký tự Unicode zero-width và ký tự điều khiển XML-incompatible (chống Indirect Prompt Injection)."""
    raw = text or ""
    cleaned, count = _INVISIBLE_AI_CHARS_RE.subn("", raw)
    return cleaned, count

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


ALLOWED_ATTACHMENT_EXTS: tuple[str, ...] = (".pdf", ".docx", ".doc", ".xlsx", ".xls", ".md", ".txt")

_TRACKING_QUERY_PARAMS: frozenset[str] = frozenset(
    {
        "fbclid",
        "gclid",
        "dclid",
        "msclkid",
        "mc_cid",
        "mc_eid",
        "igshid",
        "ref_src",
        "_hsenc",
        "_hsmi",
        "yclid",
    }
)


def canonicalize_url(url: str, *, strip_tracking: bool = True) -> str:
    """Chuẩn hóa URL (học từ `w3lib.url.canonicalize_url` của Scrapy + `normalizeHostname` của Crawlee):
    bỏ `#fragment`, chuẩn hóa scheme/hostname/default port, bỏ trailing slash, loại `utm_*`/tracking & **sắp xếp query params**."""
    parsed = urlparse((url or "").strip())
    scheme = (parsed.scheme or "").lower()
    host = normalize_hostname(parsed.hostname or "")
    port = parsed.port
    default_port = (scheme == "http" and port == 80) or (scheme == "https" and port == 443)
    netloc = host if (port is None or default_port) else f"{host}:{port}"
    path = parsed.path or "/"
    if len(path) > 1 and path.endswith("/"):
        path = path.rstrip("/")
    query = ""
    if parsed.query:
        pairs = parse_qsl(parsed.query, keep_blank_values=True)
        if strip_tracking:
            pairs = [
                (k, v)
                for k, v in pairs
                if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_QUERY_PARAMS
            ]
        pairs.sort(key=lambda kv: (kv[0], kv[1]))
        if pairs:
            query = f"?{urlencode(pairs, doseq=True)}"
    return f"{scheme}://{netloc}{path}{query}"


def compute_url_hash(url: str) -> str:
    return hashlib.sha256(canonicalize_url(url).encode("utf-8")).hexdigest()[:32]


def compute_content_hash(text: str) -> str:
    norm = re.sub(r"\s+", " ", normalize_tcvn6909(text or "")).strip()
    return hashlib.sha256(norm.encode("utf-8")).hexdigest()[:32]


_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")


def is_public_ip_address(raw_ip: str) -> bool:
    """Trả về True chỉ khi IP là public unicast (chặn loopback, RFC1918, link-local, CGNAT, IPv4-mapped nội bộ)."""
    try:
        ip = ipaddress.ip_address(str(raw_ip or "").strip().strip("[]"))
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if isinstance(ip, ipaddress.IPv4Address) and ip in _CGNAT_NETWORK:
        return False
    return bool(
        ip.is_global
        and not ip.is_private
        and not ip.is_loopback
        and not ip.is_link_local
        and not ip.is_multicast
        and not ip.is_reserved
        and not ip.is_unspecified
    )


def verify_dns_public_host(
    hostname: str,
    port: int = 443,
    *,
    fail_closed_on_error: bool = True,
    resolver: Callable[[str, int], list[str]] | None = None,
) -> tuple[bool, str, list[str]]:
    """Phân giải DNS và chặn DNS-Rebinding nếu bất kỳ IP nào không phải public unicast."""
    host = normalize_hostname(hostname)
    if not host:
        return False, "Thiếu hostname khi kiểm tra DNS SSRF.", []
    try:
        if resolver is not None:
            ips = list(resolver(host, port))
        else:
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            ips = sorted({str(info[4][0]) for info in infos if info and info[4]})
    except OSError as exc:
        if fail_closed_on_error:
            return False, f"Lỗi phân giải DNS cho '{host}' (fail-closed SSRF): {exc}", []
        return True, "", []
    if not ips:
        if fail_closed_on_error:
            return False, f"DNS không trả về IP cho '{host}' (fail-closed SSRF).", []
        return True, "", []
    for ip_str in ips:
        if not is_public_ip_address(ip_str):
            return False, f"Hostname '{host}' phân giải về IP không công khai '{ip_str}' (chặn DNS-Rebinding/SSRF).", ips
    return True, "", ips


def is_safe_public_url(
    url: str,
    *,
    resolve_dns: bool = False,
    fail_closed_on_dns_error: bool = True,
    dns_resolver: Callable[[str, int], list[str]] | None = None,
) -> tuple[bool, str]:
    """Kiểm tra URL `http(s)` công khai an toàn, chặn SSRF & tùy chọn phân giải DNS chống DNS-Rebinding."""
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
        ipaddress.ip_address(host)
        if not is_public_ip_address(host):
            return False, f"Địa chỉ IP không công khai '{host}' bị chặn (bảo vệ SSRF)."
    except ValueError:
        # Không phải IP literal -> kiểm tra có ít nhất 1 dấu chấm (tránh single-label intranet host)
        if "." not in host:
            return False, f"Hostname nội bộ '{host}' không phải tên miền công khai."
        if resolve_dns:
            port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
            ok_dns, dns_err, _ips = verify_dns_public_host(
                host,
                port,
                fail_closed_on_error=fail_closed_on_dns_error,
                resolver=dns_resolver,
            )
            if not ok_dns:
                return False, dns_err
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
            "max_crawl_delay_secs": 60.0,
            "autothrottle_enabled": True,
            "autothrottle_target_concurrency": 1.0,
            "max_requests_per_minute": 15,
            "max_concurrency": 2,
            "max_pages_per_source_per_run": 30,
            "max_depth": 3,
            "depth_strategy": "bfs",
            "max_url_length": 2048,
            "max_response_mb": 5,
            "max_active_response_mb": 32,
            "max_decompressed_xml_mb": 10,
            "max_attachment_mb": 25,
            "max_document_chars": 120000,
            "request_timeout_secs": 25,
            "max_run_secs": 900,
            "timeout_no_item_secs": 180,
            "max_error_count": 15,
            "respect_http_cache": True,
            "strip_tracking_params": True,
            "sanitize_for_ai": True,
            "adaptive_selectors": True,
            "disable_resources": True,
            "pierce_shadow_dom": True,
            "sitemap_alternate_links": False,
            "blocked_resource_domains": [],
            "auto_discover_sitemaps": False,
            "collect_attachments": False,
            "allowed_attachment_exts": [".pdf", ".docx", ".xlsx"],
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
                    "max_depth": max(0, min(10, int(s.get("max_depth") if s.get("max_depth") is not None else merged_defaults["max_depth"]))),
                    "depth_strategy": "dfs" if str(s.get("depth_strategy") or merged_defaults["depth_strategy"]).lower() == "dfs" else "bfs",
                    "max_url_length": max(128, min(4096, int(s.get("max_url_length") or merged_defaults["max_url_length"]))),
                    "min_crawl_delay_secs": max(
                        merged_defaults["min_crawl_delay_secs"],
                        float(s.get("min_crawl_delay_secs") or merged_defaults["min_crawl_delay_secs"]),
                    ),
                    "auto_discover_sitemaps": bool(s.get("auto_discover_sitemaps", merged_defaults["auto_discover_sitemaps"])),
                    "sanitize_for_ai": bool(s.get("sanitize_for_ai", merged_defaults["sanitize_for_ai"])),
                    "adaptive_selectors": bool(s.get("adaptive_selectors", merged_defaults["adaptive_selectors"])),
                    "disable_resources": bool(s.get("disable_resources", merged_defaults["disable_resources"])),
                    "pierce_shadow_dom": bool(s.get("pierce_shadow_dom", merged_defaults["pierce_shadow_dom"])),
                    "sitemap_alternate_links": bool(
                        s.get("sitemap_alternate_links", merged_defaults["sitemap_alternate_links"])
                    ),
                    "blocked_resource_domains": [
                        normalize_hostname(str(d))
                        for d in (s.get("blocked_resource_domains") or merged_defaults["blocked_resource_domains"] or [])
                        if str(d).strip()
                    ],
                    "csv_delimiter": (str(s.get("csv_delimiter") or ",")[:1] or ","),
                    "collect_attachments": bool(s.get("collect_attachments", merged_defaults["collect_attachments"])),
                    "allowed_attachment_exts": [
                        str(e).lower().strip()
                        for e in (s.get("allowed_attachment_exts") or merged_defaults["allowed_attachment_exts"])
                        if str(e).lower().strip() in ALLOWED_ATTACHMENT_EXTS
                    ]
                    or [".pdf", ".docx", ".xlsx"],
                    "max_attachment_mb": max(1, min(50, int(s.get("max_attachment_mb") or merged_defaults["max_attachment_mb"]))),
                    "min_items_expected": max(0, int(s.get("min_items_expected") or 0)),
                    "min_markdown_chars": max(40, int(s.get("min_markdown_chars") or 40)),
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


_OFFICIAL_GOV_APEX_DOMAINS: frozenset[str] = frozenset({"chinhphu.vn", "quochoi.vn"})


def is_official_gov_parent_domain(hostname: str) -> bool:
    """Trả True nếu hostname là tên miền cơ quan nhà nước VN chính thức được phép khớp subdomain."""
    nh = normalize_hostname(hostname)
    if not nh or nh == "gov.vn" or "." not in nh:
        return False
    return nh.endswith(".gov.vn") or nh in _OFFICIAL_GOV_APEX_DOMAINS


def is_hostname_allowed(
    hostname: str,
    allowed_hostnames: list[str] | tuple[str, ...] | set[str] | frozenset[str],
) -> bool:
    """Kiểm định hostname fail-closed: khớp chính xác, hoặc subdomain chính thức của host `.gov.vn`/`chinhphu.vn`/`quochoi.vn` đã duyệt."""
    host = normalize_hostname(hostname)
    if not host:
        return False
    for raw_allowed in allowed_hostnames:
        ah = normalize_hostname(str(raw_allowed or ""))
        if not ah:
            continue
        if host == ah:
            return True
        if is_official_gov_parent_domain(ah) and host.endswith(f".{ah}"):
            return True
    return False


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
    *,
    skip_include_patterns: bool = False,
    resolve_dns: bool = False,
    fail_closed_on_dns_error: bool = True,
    dns_resolver: Callable[[str, int], list[str]] | None = None,
) -> tuple[bool, dict[str, Any] | None, str]:
    """Kiểm định **Fail-Closed**: URL bắt buộc công khai (+ DNS SSRF khi bật) + allowlist đang bật + thuộc `allowed_hostnames`."""
    ok_pub, pub_err = is_safe_public_url(
        url,
        resolve_dns=resolve_dns,
        fail_closed_on_dns_error=fail_closed_on_dns_error,
        dns_resolver=dns_resolver,
    )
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
        if not is_hostname_allowed(host, allowed_hosts):
            continue
        inc = src.get("include_patterns") or []
        exc = src.get("exclude_patterns") or []
        if exc and any(_matches_pattern(url, p) for p in exc):
            return False, src, f"URL khớp mẫu loại trừ (`exclude_patterns`) của nguồn '{src['id']}'."
        if not skip_include_patterns and inc and not any(_matches_pattern(url, p) for p in inc):
            return False, src, f"URL không khớp `include_patterns` của nguồn '{src['id']}'."
        return True, src, ""

    return False, None, f"Hostname '{host}' không nằm trong `allowed_hostnames` được cấp phép."


def scan_full_text_with_sk18(
    *,
    text: str,
    title: str,
    trigger_error: str,
    target_bucket: str,
    confidence_score: float,
    gov_rules: dict[str, Any],
    evaluator: Callable[..., Any] | None = None,
    window_chars: int = 10_000,
    overlap_chars: int = 1_000,
    origin: str = "authorized_web_worker",
) -> tuple[bool, list[str]]:
    """Quét trượt toàn văn qua cổng cứng `SK-18` (cửa sổ 10,000 chars, gối đầu 1,000 chars).

    Đảm bảo không bỏ sót Prompt Injection, Secret, PII hay Poisoning nằm sau ký tự 12,000
    (tài liệu web tối đa 120,000 ký tự). Trả về `(passed_all_windows, unique_violation_codes)`.
    """
    if evaluator is None:
        from src.agents.learning_governor_agent import evaluate_learning_candidate_policy

        evaluator = evaluate_learning_candidate_policy

    raw = str(text or "")
    win = max(1_000, int(window_chars))
    ov = max(0, min(win // 2, int(overlap_chars)))
    step = max(500, win - ov)

    if len(raw) <= win:
        slices = [raw]
    else:
        slices = []
        pos = 0
        while pos < len(raw):
            chunk = raw[pos : pos + win]
            if chunk:
                slices.append(chunk)
            if pos + win >= len(raw):
                break
            pos += step

    violations: list[str] = []
    seen_v: set[str] = set()
    passed_all = True
    for idx, slc in enumerate(slices):
        chk = evaluator(
            content=slc,
            title=title if idx == 0 else "",
            trigger_error=trigger_error if idx == 0 else "",
            entry_type="rag_fact",
            target_skill_id=target_bucket,
            confidence_score=confidence_score,
            occurrence_count=1,
            origin=origin,
            rules=gov_rules,
        )
        if not chk.passed_hard_gates:
            passed_all = False
            for code in chk.violation_codes:
                if code not in seen_v:
                    seen_v.add(code)
                    violations.append(str(code))
    return passed_all, violations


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
    crawler_mode: Literal["http_cheerio", "playwright", "sitemap", "rss", "json_api", "csv_feed"] = "http_cheerio"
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
                    updated_at TEXT NOT NULL,
                    next_refresh_at TEXT NOT NULL DEFAULT '',
                    refresh_interval_days INTEGER NOT NULL DEFAULT 30,
                    effective_status TEXT NOT NULL DEFAULT 'in_force',
                    last_http_status INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_web_registry_source_status
                ON web_crawl_registry(source_id, status, updated_at)
                """
            )
            # Di trú an toàn không phá hủy 4 cột vòng đời Deep Research R2 cho DB cũ
            self._ensure_registry_columns(cur)
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS web_source_approval_queue (
                    candidate_id TEXT PRIMARY KEY,
                    topic_query TEXT NOT NULL,
                    target_bucket TEXT NOT NULL,
                    proposed_source_id TEXT NOT NULL,
                    domain TEXT NOT NULL,
                    seed_urls_json TEXT NOT NULL,
                    snippet_preview TEXT NOT NULL DEFAULT '',
                    authority_tier TEXT NOT NULL CHECK (authority_tier IN ('gov_official','standards_body','academic_vendor','community')),
                    discovery_provider TEXT NOT NULL,
                    rationale TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL CHECK (status IN ('pending_approval','approved','rejected','expired')),
                    approved_mode TEXT DEFAULT 'http_cheerio',
                    allowed_hostnames_json TEXT DEFAULT '[]',
                    include_patterns_json TEXT DEFAULT '[]',
                    exclude_patterns_json TEXT DEFAULT '[]',
                    max_depth INTEGER DEFAULT 2,
                    max_pages INTEGER DEFAULT 25,
                    refresh_interval_days INTEGER DEFAULT 30,
                    effective_until TEXT DEFAULT '',
                    approved_by TEXT DEFAULT '',
                    discovered_at TEXT NOT NULL,
                    reviewed_at TEXT DEFAULT ''
                )
                """
            )
            cur.execute(
                """
                CREATE INDEX IF NOT EXISTS idx_web_source_queue_status_bucket
                ON web_source_approval_queue(status, target_bucket, discovered_at)
                """
            )

    def _ensure_registry_columns(self, cur: Any) -> None:
        extra_cols = (
            ("next_refresh_at", "TEXT NOT NULL DEFAULT ''"),
            ("refresh_interval_days", "INTEGER NOT NULL DEFAULT 30"),
            ("effective_status", "TEXT NOT NULL DEFAULT 'in_force'"),
            ("last_http_status", "INTEGER NOT NULL DEFAULT 0"),
        )
        if getattr(self.db, "is_postgres", False):
            for col_name, col_ddl in extra_cols:
                cur.execute(f"ALTER TABLE web_crawl_registry ADD COLUMN IF NOT EXISTS {col_name} {col_ddl}")
            return
        cur.execute("PRAGMA table_info(web_crawl_registry)")
        existing = {str(r[1]) for r in cur.fetchall()}
        for col_name, col_ddl in extra_cols:
            if col_name not in existing:
                cur.execute(f"ALTER TABLE web_crawl_registry ADD COLUMN {col_name} {col_ddl}")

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
        next_refresh_at: str = "",
        refresh_interval_days: int = 30,
        effective_status: str = "in_force",
        last_http_status: int = 0,
    ) -> None:
        ts = now_iso or datetime.now().isoformat(timespec="seconds")
        eff_days = max(1, min(365, int(refresh_interval_days or 30)))
        eff_status = effective_status if effective_status in ("in_force", "amended", "superseded", "unknown") else "in_force"
        http_code = max(0, int(last_http_status or 0))
        existing = self.db.fetchone("SELECT fetched_at FROM web_crawl_registry WHERE url_hash = ?", (url_hash,))
        if existing is not None:
            self.db.execute(
                """
                UPDATE web_crawl_registry
                SET source_id = ?, canonical_url = ?, hostname = ?, title = ?, content_hash = ?,
                    etag = ?, last_modified = ?, target_bucket = ?, candidate_id = ?, status = ?,
                    crawler_mode = ?, note = ?, updated_at = ?,
                    next_refresh_at = ?, refresh_interval_days = ?, effective_status = ?, last_http_status = ?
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
                    next_refresh_at[:64],
                    eff_days,
                    eff_status,
                    http_code,
                    url_hash,
                ),
            )
        else:
            self.db.execute(
                """
                INSERT INTO web_crawl_registry
                (url_hash, source_id, canonical_url, hostname, title, content_hash, etag,
                 last_modified, target_bucket, candidate_id, status, crawler_mode, note, fetched_at, updated_at,
                 next_refresh_at, refresh_interval_days, effective_status, last_http_status)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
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
                    next_refresh_at[:64],
                    eff_days,
                    eff_status,
                    http_code,
                ),
            )

    def is_url_in_restricted_cooldown(
        self,
        url_hash: str,
        *,
        now_dt: datetime | None = None,
        cooldown_days: int = 7,
    ) -> bool:
        """Trả True nếu URL đang ở trạng thái `restricted_stopped` trong cửa sổ cooldown `cooldown_days` ngày."""
        row = self.db.fetchone(
            "SELECT status, updated_at FROM web_crawl_registry WHERE url_hash = ?",
            (url_hash,),
        )
        if row is None or str(row[0] or "") != "restricted_stopped":
            return False
        raw_ts = str(row[1] or "").strip()
        if not raw_ts:
            return False
        try:
            updated = datetime.fromisoformat(raw_ts[:19])
        except ValueError:
            return False
        ref = now_dt or datetime.now()
        return (ref - updated) < timedelta(days=max(1, int(cooldown_days)))

    def is_host_in_restricted_cooldown(
        self,
        hostname: str,
        *,
        now_dt: datetime | None = None,
        cooldown_days: int = 7,
    ) -> bool:
        """Trả True nếu hostname từng trả `401/403/407/451` (`restricted_stopped`) trong `cooldown_days` ngày qua."""
        nh = normalize_hostname(hostname)
        if not nh:
            return False
        row = self.db.fetchone(
            "SELECT MAX(updated_at) FROM web_crawl_registry WHERE hostname = ? AND status = 'restricted_stopped'",
            (nh,),
        )
        raw_ts = str(row[0] or "").strip() if row else ""
        if not raw_ts:
            return False
        try:
            updated = datetime.fromisoformat(raw_ts[:19])
        except ValueError:
            return False
        ref = now_dt or datetime.now()
        return (ref - updated) < timedelta(days=max(1, int(cooldown_days)))

    def list_due_refreshes(self, *, now_iso: str = "", limit: int = 50) -> list[dict[str, Any]]:
        """Trả về các bản ghi `web_crawl_registry` đến hạn làm mới (`next_refresh_at <= now_iso`, bỏ `superseded`)."""
        ref = now_iso or datetime.now().isoformat(timespec="seconds")
        lim = max(1, min(int(limit), 200))
        rows = self.db.fetchall(
            """
            SELECT url_hash, source_id, canonical_url, hostname, title, content_hash, etag,
                   last_modified, target_bucket, status, next_refresh_at, refresh_interval_days,
                   effective_status, last_http_status, updated_at
            FROM web_crawl_registry
            WHERE next_refresh_at <> '' AND next_refresh_at <= ?
              AND status NOT IN ('restricted_stopped', 'blocked_ssrf', 'blocked_policy')
              AND effective_status <> 'superseded'
            ORDER BY next_refresh_at ASC
            LIMIT ?
            """,
            (ref, lim),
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
                "status": r[9],
                "next_refresh_at": r[10],
                "refresh_interval_days": int(r[11] or 30),
                "effective_status": r[12] or "in_force",
                "last_http_status": int(r[13] or 0),
                "updated_at": r[14],
            }
            for r in rows
        ]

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
    verify_dns: bool | None = None,
    dns_resolver: Callable[[str, int], list[str]] | None = None,
    _skip_include_patterns: bool = False,
) -> dict[str, Any]:
    """Xác thực Allowlist (fail-closed) + DNS-SSRF (khi bật `WEB_INGEST_VERIFY_DNS`) + lọc nhiễu + khử trùng + `SK-18` → Staging."""
    t0 = time.perf_counter()
    from src.agents.learning_governor_agent import (
        evaluate_learning_candidate_policy,
        load_governance_rules,
    )

    cfg = allowlist_cfg if allowlist_cfg is not None else load_authorized_web_sources(config_path=config_path)
    eff_verify_dns = bool(get_settings().web_ingest_verify_dns) if verify_dns is None else bool(verify_dns)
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

        ok_allow, src_cfg, allow_err = validate_url_against_allowlist(
            doc.url,
            cfg,
            source_id=doc.source_id,
            skip_include_patterns=_skip_include_patterns,
            resolve_dns=eff_verify_dns,
            fail_closed_on_dns_error=True,
            dns_resolver=dns_resolver,
        )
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
        raw_title, n_inv_t = strip_invisible_ai_chars(doc.title)
        raw_md, n_inv_m = strip_invisible_ai_chars(doc.content_markdown)
        raw_sum, n_inv_s = strip_invisible_ai_chars(doc.summary_vi)
        clean_title = normalize_tcvn6909(raw_title).strip()[:220]
        clean_md = normalize_tcvn6909(raw_md).strip()[:max_doc_chars]
        if n_inv_t + n_inv_m + n_inv_s > 0:
            doc.metadata = {
                **(doc.metadata or {}),
                "invisible_chars_stripped_py": n_inv_t + n_inv_m + n_inv_s,
            }
        doc.summary_vi = normalize_tcvn6909(raw_sum).strip()[:1500]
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

        # Cổng cứng SK-18: quét trượt toàn văn (10,000 chars/cửa sổ, gối đầu 1,000 chars) trên TỐI ĐA 120,000 ký tự
        # Vá lỗ hổng cắt ngắn `filtered_md[:12000]` trước đây (bảo vệ vùng 12,001..120,000 trước Injection/Secret/PII).
        policy_passed, policy_violations = scan_full_text_with_sk18(
            text=filtered_md,
            title=clean_title,
            trigger_error=doc.summary_vi[:300],
            target_bucket=target_bucket,
            confidence_score=doc.confidence_score,
            gov_rules=gov_rules,
            evaluator=evaluate_learning_candidate_policy,
        )
        if not policy_passed:
            blocked_policy_count += 1
            v_str = ", ".join(policy_violations)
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
                note=f"SK-18 chặn (full-scan): {v_str}",
                now_iso=now_iso,
            )
            results.append(
                {
                    "url": canon_url,
                    "source_id": doc.source_id,
                    "status": "blocked_policy",
                    "violations": list(policy_violations),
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
        ref_days = max(1, min(365, int(src_cfg.get("refresh_interval_days") or 30)))
        next_ref_iso = (now_dt + timedelta(days=ref_days)).isoformat(timespec="seconds")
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
            next_refresh_at=next_ref_iso,
            refresh_interval_days=ref_days,
            effective_status="in_force",
            last_http_status=200,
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
                "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1),
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
            },
        )
    return summary


def ingest_web_attachment_to_staging(
    file_path: Path,
    *,
    source_id: str,
    url: str,
    title: str = "",
    parent_page_url: str = "",
    published_date: str = "",
    etag: str = "",
    last_modified: str = "",
    worker_run_id: str = "",
    robots_checked: bool = True,
    crawler_mode: Literal["http_cheerio", "playwright", "sitemap", "rss", "json_api", "csv_feed"] = "http_cheerio",
    config_path: Path | None = None,
    allowlist_cfg: dict[str, Any] | None = None,
    db: DualDatabaseAdapter | None = None,
    router: Any = None,
    emit_trace: bool = True,
    verify_dns: bool | None = None,
    dns_resolver: Callable[[str, int], list[str]] | None = None,
) -> dict[str, Any]:
    """Chuyển tệp đính kèm `.pdf`/`.docx`/`.xlsx`/`.md`/`.txt` từ nguồn web được cấp phép sang Markdown (SK-14/SK-13)
    và đẩy qua cổng kiểm duyệt `SK-18` vào `knowledge_staging_buffer` (KHÔNG ghi thẳng `rag_chunks`)."""
    from src.core.llm_router import get_gemini_router
    from src.tools.markdown_converter import convert_file_to_structured_markdown

    cfg = allowlist_cfg if allowlist_cfg is not None else load_authorized_web_sources(config_path=config_path)
    eff_verify_dns = bool(get_settings().web_ingest_verify_dns) if verify_dns is None else bool(verify_dns)
    if not robots_checked:
        return {
            "ok": False,
            "status": "rejected_allowlist",
            "reason": "Bắt buộc xác nhận đã kiểm tra `robots.txt` (`robots_checked=true`).",
        }
    ok_allow, src_cfg, allow_err = validate_url_against_allowlist(
        url,
        cfg,
        source_id=source_id,
        skip_include_patterns=True,
        resolve_dns=eff_verify_dns,
        fail_closed_on_dns_error=True,
        dns_resolver=dns_resolver,
    )
    if not ok_allow or src_cfg is None:
        return {"ok": False, "status": "rejected_allowlist", "reason": allow_err}

    ext = file_path.suffix.lower()
    allowed_exts = tuple(src_cfg.get("allowed_attachment_exts") or ALLOWED_ATTACHMENT_EXTS)
    if ext not in ALLOWED_ATTACHMENT_EXTS or ext not in allowed_exts:
        return {
            "ok": False,
            "status": "rejected_extension",
            "reason": f"Đuôi tệp '{ext}' không nằm trong danh sách cho phép ({', '.join(allowed_exts)}).",
        }

    raw_bytes = file_path.read_bytes()
    file_sha256 = hashlib.sha256(raw_bytes).hexdigest()[:32]
    adapter = db or DualDatabaseAdapter()
    registry = WebCrawlRegistryStore(adapter=adapter)
    canon_url = canonicalize_url(url)
    url_h = compute_url_hash(canon_url)
    prev = registry.get_by_url_hash(url_h)
    if prev is not None and prev["etag"] == f"sha256:{file_sha256}" and prev["status"] == "staged":
        return {
            "ok": True,
            "status": "duplicate_skipped",
            "candidate_id": prev["candidate_id"],
            "file_sha256": file_sha256,
            "reason": "Tệp đính kèm không đổi (trùng SHA-256) so với lần thu thập trước.",
        }

    llm_router = router or get_gemini_router()
    conv = convert_file_to_structured_markdown(file_path, router=llm_router)
    raw_att_md, att_inv_cnt = strip_invisible_ai_chars(conv.markdown_body or "")
    md_body = normalize_tcvn6909(raw_att_md).strip()
    if len(md_body) < 40:
        return {
            "ok": True,
            "status": "noise_skipped",
            "file_sha256": file_sha256,
            "converter_engine": conv.converter_engine,
            "reason": "Không trích xuất đủ văn bản hợp lệ (>= 40 ký tự) từ tệp đính kèm.",
        }

    ocr_note = ""
    if conv.used_gemini_ocr and not conv.ocr_is_complete:
        miss = ", ".join(conv.ocr_missing_pages or [])
        ocr_note = f" | CẢNH BÁO OCR thiếu trang: {miss}"

    effective_title = normalize_tcvn6909(title.strip() or file_path.name).strip()[:220]
    summary_vi = (
        f"Tệp đính kèm `{file_path.name}` ({ext}, {round(len(raw_bytes)/1024, 1)} KB, engine=`{conv.converter_engine}`)"
        + (f" từ trang {parent_page_url}" if parent_page_url.strip() else "")
        + ocr_note
    )[:1400]

    doc = WebIngestDocument(
        source_id=source_id,
        url=canon_url,
        title=effective_title,
        content_markdown=md_body[:120_000],
        summary_vi=summary_vi,
        published_date=published_date,
        etag=etag.strip() or f"sha256:{file_sha256}",
        last_modified=last_modified,
        crawler_mode=crawler_mode,
        confidence_score=0.86 if conv.ocr_is_complete else 0.72,
        robots_checked=True,
        metadata={
            "attachment_filename": file_path.name,
            "attachment_ext": ext,
            "attachment_bytes": len(raw_bytes),
            "file_sha256": file_sha256,
            "parent_page_url": parent_page_url.strip(),
            "converter_engine": conv.converter_engine,
            "used_gemini_ocr": bool(conv.used_gemini_ocr),
            "ocr_is_complete": bool(conv.ocr_is_complete),
            "ocr_missing_pages": list(conv.ocr_missing_pages or []),
            "invisible_chars_stripped_py": att_inv_cnt,
        },
    )
    batch_res = ingest_web_candidates_to_staging(
        [doc],
        worker_run_id=worker_run_id,
        allowlist_cfg=cfg,
        db=adapter,
        emit_trace=emit_trace,
        verify_dns=eff_verify_dns,
        dns_resolver=dns_resolver,
        _skip_include_patterns=True,
    )
    first = (batch_res.get("results") or [{}])[0]
    return {
        "ok": True,
        **first,
        "file_sha256": file_sha256,
        "converter_engine": conv.converter_engine,
        "used_gemini_ocr": bool(conv.used_gemini_ocr),
        "ocr_is_complete": bool(conv.ocr_is_complete),
        "ocr_missing_pages": list(conv.ocr_missing_pages or []),
        "staged_count": batch_res["staged_count"],
        "duplicate_count": batch_res["duplicate_count"],
        "blocked_policy_count": batch_res["blocked_policy_count"],
    }


_DEFAULT_WEB_REGISTRY: WebCrawlRegistryStore | None = None


def get_web_crawl_registry() -> WebCrawlRegistryStore:
    global _DEFAULT_WEB_REGISTRY
    if _DEFAULT_WEB_REGISTRY is None:
        _DEFAULT_WEB_REGISTRY = WebCrawlRegistryStore()
    return _DEFAULT_WEB_REGISTRY
