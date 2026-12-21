"""Partitioned Agentic RAG Pipeline (SQLite FTS5 không dấu + PostgreSQL): Hybrid Search (Vector + FTS5/BM25 + RRF) + Standard-Code Boost."""

from __future__ import annotations

from collections import Counter, OrderedDict
from dataclasses import dataclass
import hashlib
import json
import logging
import math
import operator
from pathlib import Path
import re
import threading
from typing import Any
import unicodedata

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.settings import load_yaml_config
from src.knowledge.db_adapter import DualDatabaseAdapter, get_sqlite_write_epoch
from src.knowledge.ingestion import ingest_all_knowledge_buckets, init_rag_schema

logger = logging.getLogger("iso_agent.rag_pipeline")
_WARNED_DIM_MISMATCH_BUCKETS: set[tuple[str, int]] = set()

_BUCKET_CACHE_MAX_ENTRIES = 16
_QUERY_EMBED_CACHE_MAXSIZE = 128
_RAG_CACHE_LOCK = threading.Lock()


@dataclass
class _BucketVectorSnapshot:
    fast_tag: tuple[Any, ...]
    fingerprint: tuple[Any, ...]
    records: list[dict[str, Any]]
    vec_norms: list[float]
    corpus_tokens: list[list[str]]
    bm25: Any


_BUCKET_VECTOR_CACHE: OrderedDict[tuple[str, str, bool], _BucketVectorSnapshot] = OrderedDict()
_QUERY_EMBED_CACHE: OrderedDict[tuple[str, str, str], list[float]] = OrderedDict()
_BUCKET_EMB_SIG_CACHE: dict[tuple[str, str], tuple[tuple[Any, ...], str, int]] = {}
_RAG_CACHE_STATS: dict[str, int] = {
    "bucket_hits": 0,
    "bucket_misses": 0,
    "query_hits": 0,
    "query_misses": 0,
}


def clear_rag_vector_cache() -> None:
    """Xóa sạch RAM cache của bucket vector/BM25, chữ ký embedding và query-embedding LRU cache."""
    with _RAG_CACHE_LOCK:
        _BUCKET_VECTOR_CACHE.clear()
        _QUERY_EMBED_CACHE.clear()
        _BUCKET_EMB_SIG_CACHE.clear()
        for k in _RAG_CACHE_STATS:
            _RAG_CACHE_STATS[k] = 0


def get_rag_cache_stats() -> dict[str, int]:
    """Trả về thống kê hit/miss và kích thước hiện tại của RAG RAM cache."""
    with _RAG_CACHE_LOCK:
        return {
            "bucket_entries": len(_BUCKET_VECTOR_CACHE),
            "query_embed_entries": len(_QUERY_EMBED_CACHE),
            **_RAG_CACHE_STATS,
        }

_VI_STOPWORDS: frozenset[str] = frozenset(
    {
        "va", "cua", "cho", "la", "co", "khong", "cac", "nhung", "mot", "trong",
        "theo", "ve", "voi", "khi", "tai", "duoc", "de", "tu", "den", "hay",
        "hoac", "nhu", "cung", "nay", "kia", "do", "gi", "nao", "sao", "the",
        "bao", "nhieu", "can", "phai", "ban", "toi", "minh", "chung", "giup",
        "hoi", "xin", "ve", "roi", "ma", "thi", "neu", "vi", "tren", "duoi",
    }
)

_KNOWN_STD_CODES: tuple[str, ...] = (
    "9001", "14001", "45001", "22000", "13485", "17025", "27001",
    "50001", "19011", "6909", "8000", "16949", "11892", "haccp",
)
_KNOWN_STD_REGEXES: dict[str, re.Pattern[str]] = {
    code: re.compile(rf"(?<![0-9a-z]){re.escape(code)}(?![0-9a-z])")
    for code in _KNOWN_STD_CODES
}
_YEAR_20XX_RE = re.compile(r"20\d{2}")


def _strip_vi_accents(text: str) -> str:
    """Bỏ dấu tiếng Việt (kể cả đ/Đ -> d) để khớp cả câu hỏi gõ không dấu trên Telegram/Web."""
    s = (text or "").replace("đ", "d").replace("Đ", "D")
    nfd = unicodedata.normalize("NFD", s)
    return "".join(ch for ch in nfd if unicodedata.category(ch) != "Mn").lower()


def _tokenize_vi(text: str) -> list[str]:
    """Tách từ tiếng Việt đã bỏ dấu (giữ nguyên mã số như 9001, 7.5 -> 7, 5, 72, 2020)."""
    return re.findall(r"[0-9a-z]+", _strip_vi_accents(text))


def _extract_query_standards_and_laws(query: str) -> tuple[set[str], set[str], set[str]]:
    """Tách (mã tiêu chuẩn ISO/HACCP, số hiệu văn bản luật XX/YYYY, mã điều khoản X.Y) từ câu hỏi."""
    q_ascii = _strip_vi_accents(query)
    stds: set[str] = set()
    for code in _KNOWN_STD_CODES:
        if re.search(rf"(?<![0-9a-z]){re.escape(code)}(?![0-9a-z])", q_ascii):
            stds.add(code)
    laws = set(re.findall(r"\b\d{1,4}/\d{4}\b", q_ascii))
    # Bắt cả mã QCVN XX:YYYY hoặc QCVN XX
    for m in re.findall(r"\bqcvn\s*[-_]?\s*(\d{1,3}(?::\d{4})?)\b", q_ascii):
        laws.add(f"qcvn {m}")
    clauses = set(re.findall(r"\b\d{1,2}\.\d{1,2}(?:\.\d{1,2})?\b", q_ascii))
    for m in re.findall(r"\bdieu\s+(\d{1,3})\b", q_ascii):
        clauses.add(f"dieu {m}")
    return stds, laws, clauses


_STARTER_GUIDE_FILES: frozenset[str] = frozenset(
    {
        "iso_standards_core_guide.md",
        "ims_hls_merge_matrix.md",
        "productivity_tools_guide.md",
        "conformity_tcvn_qcvn_guide.md",
        "training_and_internal_audit_guide.md",
        "tcvn6909_formatting_rules.md",
        "vietnam_iso_legal_framework.md",
    }
)


def is_toc_or_dotted_noise(content: str) -> bool:
    """Nhận diện chunk Mục lục/dòng dẫn toàn dấu chấm (`.....` / `……`) dễ cướp top-1 khi tra cứu điều khoản."""
    txt = (content or "").strip()
    if len(txt) < 50:
        return False
    dot_ratio = (txt.count(".") + txt.count("…") * 3) / max(1, len(txt))
    if dot_ratio > 0.22:
        return True
    dotted_runs = len(re.findall(r"\.{5,}|…{3,}", txt))
    if dotted_runs >= 3:
        return True
    head_ascii = _strip_vi_accents(txt[:180])
    if ("muc luc" in head_ascii or "table of contents" in head_ascii) and dotted_runs >= 1:
        return True
    return False


def _is_template_source(source_file: str, metadata: dict[str, Any]) -> bool:
    if str(metadata.get("asset_role") or "").lower() == "template":
        return True
    src_ascii = _strip_vi_accents(source_file)
    if any(tok in src_ascii for tok in ("01_tai_lieu_mau", "/templates/", "tai_lieu_mau_templates")):
        return True
    leaf = src_ascii.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    return leaf.startswith(("bm.", "bm_", "mau_", "template_"))


def _is_starter_guide_source(source_file: str) -> bool:
    leaf = (source_file or "").replace("\\", "/").rsplit("/", 1)[-1].strip().lower()
    return leaf in _STARTER_GUIDE_FILES


def _query_wants_template(query: str) -> bool:
    q_ascii = _strip_vi_accents(query)
    return any(tok in q_ascii for tok in ("bieu mau", "file mau", "template", "bm.", "mau bien ban", "mau phieu", "mau quyet dinh"))


def _extract_query_std_years(query: str) -> dict[str, str]:
    """Trích năm ban hành đi kèm mã tiêu chuẩn trong câu hỏi, VD: 'ISO 14001:2026' -> {'14001': '2026'}."""
    q_ascii = _strip_vi_accents(query)
    out: dict[str, str] = {}
    for code, yr in re.findall(r"\b(\d{4,5})\s*[:\-]\s*(20\d{2})\b", q_ascii):
        if code in _KNOWN_STD_CODES:
            out[code] = yr
    return out


def _build_chunk_adj_precomputed(source_file: str, content: str, metadata: dict[str, Any]) -> dict[str, Any]:
    """Tính sẵn 1 lần các trường ASCII & tập mã tiêu chuẩn cho RAM snapshot (tránh lặp NFD/regex 1.600+ lần/truy vấn)."""
    stripped = (content or "").strip()
    is_toc = is_toc_or_dotted_noise(stripped)
    is_tpl = _is_template_source(source_file, metadata)
    is_starter = _is_starter_guide_source(source_file)
    src_ascii = _strip_vi_accents(source_file)
    meta_stds_list = list(metadata.get("standards") or metadata.get("standard_codes") or [])
    use_meta_stds = (not is_starter) and len(meta_stds_list) <= 1
    meta_stds_txt = _strip_vi_accents(
        " ".join(
            [
                str(metadata.get("doc_code") or ""),
                str(metadata.get("legal_doc_no") or ""),
                str(metadata.get("source_title") or ""),
                *(str(x) for x in (meta_stds_list if use_meta_stds else [])),
            ]
        )
    )
    header_haystack = f"{src_ascii} {meta_stds_txt}"
    content_ascii_1600 = _strip_vi_accents(stripped[:1600])
    first_lines = " ".join(stripped.splitlines()[:2])[:180]
    chunk_head_ascii = _strip_vi_accents(first_lines)
    return {
        "is_toc": is_toc,
        "is_short": len(stripped) < 60,
        "is_tpl": is_tpl,
        "is_starter": is_starter,
        "src_ascii": src_ascii,
        "header_haystack": header_haystack,
        "content_ascii_1600": content_ascii_1600,
        "src_std_codes": frozenset(c for c, rx in _KNOWN_STD_REGEXES.items() if rx.search(src_ascii)),
        "header_std_codes": frozenset(c for c, rx in _KNOWN_STD_REGEXES.items() if rx.search(header_haystack)),
        "head_std_codes": frozenset(c for c, rx in _KNOWN_STD_REGEXES.items() if rx.search(chunk_head_ascii)),
        "body_std_codes": frozenset(c for c, rx in _KNOWN_STD_REGEXES.items() if rx.search(content_ascii_1600)),
        "src_has_year": bool(_YEAR_20XX_RE.search(src_ascii)),
    }


def _compute_standard_and_clause_adjustment(
    *,
    source_file: str,
    content: str,
    metadata: dict[str, Any],
    q_stds: set[str],
    q_laws: set[str],
    q_clauses: set[str],
    query_years: dict[str, str] | None = None,
    query_wants_template: bool = False,
    precomputed: dict[str, Any] | None = None,
    compiled_clause_res: list[tuple[re.Pattern[str], re.Pattern[str]]] | None = None,
) -> float:
    """Ưu tiên chunk đúng mã tiêu chuẩn/số hiệu luật/điều khoản gốc; phạt chunk Mục lục dấu chấm,
    rác siêu ngắn, biểu mẫu template (khi hỏi tiêu chuẩn) và chống boost nhầm mục khác trong file tóm tắt đa chuẩn."""
    adj = 0.0
    if precomputed is not None:
        is_toc = precomputed["is_toc"]
        is_short = precomputed["is_short"]
        is_tpl = precomputed["is_tpl"]
        is_starter = precomputed["is_starter"]
    else:
        stripped = (content or "").strip()
        is_toc = is_toc_or_dotted_noise(stripped)
        is_short = len(stripped) < 60
        is_tpl = _is_template_source(source_file, metadata)
        is_starter = _is_starter_guide_source(source_file)

    if is_toc:
        adj -= 0.65
    if is_short:
        adj -= 0.35

    if not q_stds and not q_laws and not q_clauses:
        return adj

    if precomputed is not None:
        src_ascii = precomputed["src_ascii"]
        header_haystack = precomputed["header_haystack"]
        content_ascii = precomputed["content_ascii_1600"]
        src_std_codes = precomputed["src_std_codes"]
        header_std_codes = precomputed["header_std_codes"]
        head_std_codes = precomputed["head_std_codes"]
        body_std_codes = precomputed["body_std_codes"]
        src_has_year = precomputed["src_has_year"]
    else:
        src_ascii = _strip_vi_accents(source_file)
        meta_stds_list = list(metadata.get("standards") or metadata.get("standard_codes") or [])
        use_meta_stds = (not is_starter) and len(meta_stds_list) <= 1
        meta_stds_txt = _strip_vi_accents(
            " ".join(
                [
                    str(metadata.get("doc_code") or ""),
                    str(metadata.get("legal_doc_no") or ""),
                    str(metadata.get("source_title") or ""),
                    *(str(x) for x in (meta_stds_list if use_meta_stds else [])),
                ]
            )
        )
        header_haystack = f"{src_ascii} {meta_stds_txt}"
        content_ascii = _strip_vi_accents(stripped[:1600])
        first_lines = " ".join(stripped.splitlines()[:2])[:180]
        chunk_head_ascii = _strip_vi_accents(first_lines)
        src_std_codes = frozenset(c for c, rx in _KNOWN_STD_REGEXES.items() if rx.search(src_ascii))
        header_std_codes = frozenset(c for c, rx in _KNOWN_STD_REGEXES.items() if rx.search(header_haystack))
        head_std_codes = frozenset(c for c, rx in _KNOWN_STD_REGEXES.items() if rx.search(chunk_head_ascii))
        body_std_codes = frozenset(c for c, rx in _KNOWN_STD_REGEXES.items() if rx.search(content_ascii))
        src_has_year = bool(_YEAR_20XX_RE.search(src_ascii))

    matched_std_in_src = False
    if q_stds:
        matched_in_header = bool(q_stds & header_std_codes)
        matched_std_in_src = bool(q_stds & src_std_codes)
        other_std_in_src = bool(src_std_codes - q_stds)
        matched_in_chunk_head = bool(q_stds & head_std_codes)
        other_std_in_chunk_head = bool(head_std_codes - q_stds)
        matched_in_body = bool(q_stds & body_std_codes)
        if matched_in_header:
            adj += 0.42
        elif is_starter and matched_in_chunk_head:
            adj += 0.28
        elif is_starter and other_std_in_chunk_head and not matched_in_chunk_head:
            adj -= 0.30
        elif matched_in_body and not other_std_in_src:
            adj += 0.16
        elif other_std_in_src and not matched_in_header:
            # VD: hỏi ISO 9001 nhưng file là TC_ISO_14001_2026 -> hạ hạng để 9001 lên đầu
            adj -= 0.25

    if query_years:
        for code, yr in query_years.items():
            if code in src_std_codes:
                if yr in src_ascii:
                    adj += 0.14
                elif src_has_year:
                    adj -= 0.08

    if q_laws:
        for law in q_laws:
            law_alt = law.replace("/", "-").replace(" ", "_")
            if law in header_haystack or law_alt in header_haystack or law.replace("/", "_") in header_haystack:
                adj += 0.42
                break
            if law in content_ascii:
                adj += 0.18
                break

    if q_clauses and not is_toc:
        if compiled_clause_res is not None:
            for head_rx, body_rx in compiled_clause_res:
                if head_rx.search(content_ascii):
                    adj += 0.06 if is_starter else 0.26
                    break
                if body_rx.search(content_ascii):
                    adj += 0.04 if is_starter else 0.16
                    break
        else:
            for cl in q_clauses:
                cl_pat = rf"(?<![0-9]){re.escape(cl)}(?![0-9])"
                if re.search(rf"(?:^|\n)\s*(?:#{{1,6}}\s*|dieu\s+|khoan\s+)?{re.escape(cl)}(?![0-9])", content_ascii):
                    adj += 0.06 if is_starter else 0.26
                    break
                if re.search(cl_pat, content_ascii):
                    adj += 0.04 if is_starter else 0.16
                    break
        # Khi hỏi điều khoản cụ thể (VD 5.2, 6.1.2, 10.2), ưu tiên tiêu chuẩn gốc hơn file tóm tắt khởi tạo
        if matched_std_in_src and (not is_starter) and (not is_tpl):
            adj += 0.22

    if is_tpl and (not query_wants_template) and (q_stds or q_clauses or q_laws):
        adj -= 0.35

    return adj


class _PurePythonBM25:
    """Thuật toán Okapi BM25 thuần Python (dùng trên PostgreSQL hoặc fallback khi FTS5 không khớp)."""

    def __init__(self, corpus: list[list[str]], k1: float = 1.5, b: float = 0.75) -> None:
        self.corpus = corpus
        self.k1 = k1
        self.b = b
        self.n_docs = len(corpus)
        self.doc_freqs = [Counter(doc) for doc in corpus]
        self.doc_lens = [len(doc) for doc in corpus]
        self.avgdl = (sum(self.doc_lens) / self.n_docs) if self.n_docs else 1.0
        df: Counter[str] = Counter()
        for freq_map in self.doc_freqs:
            for term in freq_map:
                df[term] += 1
        self.idf = {
            term: math.log(1.0 + (self.n_docs - freq + 0.5) / (freq + 0.5))
            for term, freq in df.items()
        }

    def get_scores(self, query_tokens: list[str]) -> list[float]:
        scores: list[float] = []
        for freq_map, dl in zip(self.doc_freqs, self.doc_lens):
            score = 0.0
            for q in query_tokens:
                tf = freq_map.get(q, 0)
                if tf == 0:
                    continue
                idf = self.idf.get(q, 0.0)
                denom = tf + self.k1 * (1.0 - self.b + self.b * (dl / (self.avgdl or 1.0)))
                score += idf * (tf * (self.k1 + 1.0)) / (denom or 1.0)
            scores.append(score)
        return scores


def _cosine_similarity(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _matches_metadata_filter(meta: dict[str, Any], metadata_filter: dict[str, str] | None) -> bool:
    if not metadata_filter:
        return True
    for fk, fv in metadata_filter.items():
        fv_norm = _strip_vi_accents(fv)
        mv = meta.get(fk)
        if isinstance(mv, list):
            if not any(fv_norm in _strip_vi_accents(str(x)) for x in mv):
                return False
        elif mv is not None and fv_norm not in _strip_vi_accents(str(mv)):
            return False
    return True


@dataclass
class RetrievedChunk:
    chunk_id: str
    bucket: str
    source_file: str
    content: str
    score: float
    metadata: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "chunk_id": self.chunk_id,
            "bucket": self.bucket,
            "source_file": self.source_file,
            "content": self.content,
            "score": round(self.score, 4),
            "metadata": self.metadata,
        }


def allowed_buckets_for_principal(
    principal: Any | None,
    kb_cfg: dict[str, Any] | None = None,
) -> list[str]:
    """Trả về danh sách bucket_id được phép truy cập theo RBAC 2 tầng (Tổng quát vs Nghiệp vụ)."""
    cfg = kb_cfg if kb_cfg is not None else load_yaml_config("knowledge_buckets.yaml")
    buckets = cfg.get("buckets") or {}
    if principal is None or bool(getattr(principal, "is_admin", False)):
        return list(buckets.keys())
    perms = getattr(principal, "permissions", None)
    allowed: list[str] = []
    for bid, info in buckets.items():
        tier = str((info or {}).get("tier") or "general").strip().lower()
        req_perm = (info or {}).get("required_permission")
        if tier == "general" or not req_perm:
            allowed.append(bid)
        elif perms is not None and bool(getattr(perms, str(req_perm), False)):
            allowed.append(bid)
    return allowed


class PartitionedAgenticRAG:
    """Bộ truy xuất RAG phân 7 kho độc lập (SQLite FTS5 không dấu + Hybrid Vector/RRF + Standard-Code Boost)."""

    def __init__(
        self,
        db_path: Path | None = None,
        db: DualDatabaseAdapter | None = None,
        router: GeminiRouter | None = None,
    ) -> None:
        self.kb_cfg = load_yaml_config("knowledge_buckets.yaml")
        self.defaults = self.kb_cfg.get("retrieval_defaults", {})
        self.db = db or (DualDatabaseAdapter(database_url="", sqlite_path=db_path) if db_path else DualDatabaseAdapter())
        self.router = router or get_gemini_router()
        self._ensure_seeded()

    def _ensure_seeded(self) -> None:
        init_rag_schema(self.db)
        row = self.db.fetchone("SELECT COUNT(*) FROM rag_chunks")
        count = int(row[0]) if row else 0
        if count == 0:
            ingest_all_knowledge_buckets(db=self.db, router=self.router, clear_existing=False)

    def list_buckets(self, *, allowed_buckets: list[str] | set[str] | None = None) -> dict[str, dict[str, Any]]:
        all_bkts = dict(self.kb_cfg.get("buckets", {}))
        if allowed_buckets is None:
            return all_bkts
        allow_set = set(allowed_buckets)
        return {k: v for k, v in all_bkts.items() if k in allow_set}

    def bucket_stats(self, *, allowed_buckets: list[str] | set[str] | None = None) -> dict[str, int]:
        rows = self.db.fetchall("SELECT bucket, COUNT(*) FROM rag_chunks GROUP BY bucket")
        counts = {b: 0 for b in self.kb_cfg.get("buckets", {})}
        for bkt, cnt in rows:
            counts[str(bkt)] = int(cnt)
        if allowed_buckets is None:
            return counts
        allow_set = set(allowed_buckets)
        return {k: v for k, v in counts.items() if k in allow_set}

    def _safe_table_count(self, table_name: str) -> int:
        allowed_tables = {"sales_hs_catalog_fts", "legal_documents"}
        if table_name not in allowed_tables:
            return 0
        try:
            row = self.db.fetchone(
                "SELECT COUNT(*) FROM sales_hs_catalog_fts"
                if table_name == "sales_hs_catalog_fts"
                else "SELECT COUNT(*) FROM legal_documents"
            )
            return int(row[0]) if row else 0
        except Exception as exc:
            logger.debug("Bỏ qua đếm bảng %s: %s", table_name, exc)
            return 0

    @staticmethod
    def _filter_taxonomy_domains(
        raw_domains: list[dict[str, Any]],
        allow_set: set[str],
        principal: Any | None,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        visible: list[dict[str, Any]] = []
        planned: list[dict[str, Any]] = []
        is_admin = principal is None or bool(getattr(principal, "is_admin", False))
        perms = getattr(principal, "permissions", None)
        for dom in raw_domains:
            if str(dom.get("status") or "active") == "planned":
                planned.append(dom)
                visible.append({**dom, "buckets": []})
                continue
            req_perm = dom.get("required_permission")
            if is_admin or (not req_perm) or bool(perms is not None and getattr(perms, str(req_perm), False)):
                visible.append({**dom, "buckets": [b for b in (dom.get("buckets") or []) if b in allow_set]})
        return visible, planned

    def taxonomy_summary(self, *, principal: Any | None = None) -> dict[str, Any]:
        """Trả về cấu trúc phân tầng 2 lớp (Tổng quát vs Nghiệp vụ) đã lọc theo RBAC của principal."""
        allowed = allowed_buckets_for_principal(principal, self.kb_cfg)
        allow_set = set(allowed)
        raw_tiers = (self.kb_cfg.get("taxonomy") or {}).get("tiers") or {}
        general_cfg = raw_tiers.get("general") or {}
        domain_cfg = raw_tiers.get("domain") or {}
        gen_groups = [
            {**g, "buckets": [b for b in (g.get("buckets") or []) if b in allow_set]}
            for g in (general_cfg.get("groups") or [])
        ]
        visible_domains, planned_domains = self._filter_taxonomy_domains(
            list(domain_cfg.get("domains") or []), allow_set, principal
        )
        return {
            "allowed_buckets": allowed,
            "general_tier": {
                "label_vi": general_cfg.get("label_vi", "Kiến thức Tổng quát (Dùng chung)"),
                "groups": gen_groups,
            },
            "domain_tier": {
                "label_vi": domain_cfg.get("label_vi", "Kiến thức Nghiệp vụ (Theo phân hệ)"),
                "domains": visible_domains,
            },
            "planned_domains": planned_domains,
            "shared_catalogs": {
                "sales_hs_catalog_fts": self._safe_table_count("sales_hs_catalog_fts"),
                "legal_documents": self._safe_table_count("legal_documents"),
            },
            "stats": self.bucket_stats(allowed_buckets=allow_set),
        }

    def route_buckets_for_query(
        self,
        query: str,
        *,
        allowed_buckets: list[str] | set[str] | None = None,
    ) -> list[str]:
        q_ascii = _strip_vi_accents(query)
        allow_set = set(allowed_buckets) if allowed_buckets is not None else None
        selected: list[str] = []
        for bucket_id, info in self.kb_cfg.get("buckets", {}).items():
            if allow_set is not None and bucket_id not in allow_set:
                continue
            keywords = info.get("trigger_keywords", [])
            if any(_strip_vi_accents(str(kw)) in q_ascii for kw in keywords):
                selected.append(bucket_id)
        if selected:
            return selected
        defaults = ["kb_iso_standards", "kb_doc_control_and_ims"]
        if allow_set is None:
            return defaults
        kept_defaults = [b for b in defaults if b in allow_set]
        if kept_defaults:
            return kept_defaults
        return sorted(allow_set)[:2]

    def has_domain_bucket_match(self, query: str) -> bool:
        """Kiểm tra nhanh (hỗ trợ cả tiếng Việt KHÔNG DẤU) câu hỏi có thuộc 7 kho RAG hay không."""
        q_ascii = _strip_vi_accents(query)
        for info in self.kb_cfg.get("buckets", {}).values():
            keywords = info.get("trigger_keywords", [])
            if any(_strip_vi_accents(str(kw)) in q_ascii for kw in keywords):
                return True
        extra_signals = (
            "iso", "tcvn", "qcvn", "hop chuan", "hop quy", "5s", "kaizen", "lean", "kpi",
            "haccp", "luat", "nghi dinh", "thong tu", "dieu khoan", "so tay", "quy trinh",
            "ho so", "danh gia", "dao tao", "chung nhan", "tich hop", "ims", "tieu chuan",
            "sa 8000", "iatf", "mfca", "tpm", "six sigma",
        )
        return any(sig in q_ascii for sig in extra_signals)

    def _should_skip_local_vector_embedding(self) -> bool:
        """Trên GPU Local VRAM hạn chế (YELLOW/RED như GTX 1650 4 GB), tránh nạp bge-m3 lúc chat
        vì Ollama sẽ đẩy qwen2.5:7b khỏi VRAM rồi nạp lại tốn 25-35 giây mỗi lượt hỏi."""
        if not self.router.is_ollama or self.router.is_dry_run:
            return False
        try:
            hp_attr = getattr(self.router, "hardware_profile", None)
            prof = hp_attr() if callable(hp_attr) else hp_attr
            fit = str(getattr(prof, "hardware_fit", "") or "").lower()
            return fit in ("yellow", "red")
        except Exception as exc:
            logger.debug("Không đọc được hardware_profile để kiểm guard swap VRAM: %s", exc)
            return False

    def _dominant_bucket_embedding(self, bucket: str) -> tuple[str, int]:
        """Lấy `(embedding_model, embedding_dim)` chiếm đa số trong `rag_chunks` của 1 kho (có cache nhẹ theo fast_tag)."""
        fast_tag = self._sqlite_fast_tag()
        sig_key = (self._db_cache_key(), bucket)
        if fast_tag is not None:
            with _RAG_CACHE_LOCK:
                cached = _BUCKET_EMB_SIG_CACHE.get(sig_key)
                if cached is not None and cached[0] == fast_tag:
                    return cached[1], cached[2]
        try:
            row = self.db.fetchone(
                """
                SELECT COALESCE(embedding_model, ''), COALESCE(embedding_dim, 0), COUNT(*) AS c
                FROM rag_chunks
                WHERE bucket = ? AND COALESCE(embedding_dim, 0) > 0
                GROUP BY embedding_model, embedding_dim
                ORDER BY c DESC
                LIMIT 1
                """,
                (bucket,),
            )
            emb_model = str(row[0] or "").strip().lower() if row else ""
            emb_dim = int(row[1] or 0) if row else 0
        except Exception as exc:
            logger.debug("Không đọc được chữ ký embedding kho '%s': %s", bucket, exc)
            return "", 0
        if fast_tag is not None:
            with _RAG_CACHE_LOCK:
                _BUCKET_EMB_SIG_CACHE[sig_key] = (fast_tag, emb_model, emb_dim)
        return emb_model, emb_dim

    def _resolve_vector_query_plan(
        self,
        buckets: list[str],
        *,
        use_vector: bool | None,
        has_precomputed_embedding: bool = False,
    ) -> tuple[bool, bool]:
        """Trả về `(vector_enabled, force_local_ollama_embed)` bảo vệ đồng nhất chiều vector `1024d` (`ollama:bge-m3`)."""
        base_enabled = (not self._should_skip_local_vector_embedding()) if use_vector is None else bool(use_vector)
        if not base_enabled or has_precomputed_embedding or self.router.is_dry_run:
            return base_enabled, False

        eff_emb_fn = getattr(self.router, "effective_embedding_provider", None)
        eff_emb_prov = str(eff_emb_fn() if callable(eff_emb_fn) else self.router.provider).lower()
        if eff_emb_prov != "gemini":
            return True, False

        # Khi đang chạy Gemini Cloud nhưng kho RAG lưu `ollama:*` (VD: `ollama:bge-m3`, 1024 chiều),
        # tránh gọi `gemini-embedding-001` lệch chiều: ưu tiên dùng `ollama:bge-m3` cục bộ khi `EMBEDDING_PROVIDER=auto`,
        # hoặc chuyển thẳng sang nhánh FTS5/BM25 siêu tốc nếu Ollama tắt.
        local_bkts: list[tuple[str, int]] = []
        non_local_bkts: list[str] = []
        for bkt in buckets:
            em, edim = self._dominant_bucket_embedding(bkt)
            if em.startswith(("ollama:", "llama_cpp:")) and edim >= 512:
                local_bkts.append((bkt, edim))
            elif em or edim > 0:
                non_local_bkts.append(bkt)
        if not local_bkts or non_local_bkts:
            return True, False
        first_local_bkt, first_local_dim = local_bkts[0]

        cfg_emb = str(getattr(getattr(self.router, "settings", None), "effective_embedding_provider", "auto") or "auto").lower()
        probe_fn = getattr(self.router, "_is_local_ollama_reachable", None)
        if cfg_emb == "auto" and callable(probe_fn) and probe_fn():
            return True, True

        warn_key = (first_local_bkt, -first_local_dim)
        if warn_key not in _WARNED_DIM_MISMATCH_BUCKETS:
            _WARNED_DIM_MISMATCH_BUCKETS.add(warn_key)
            logger.warning(
                "Kho '%s' dùng embedding local %d chiều (`ollama:bge-m3`), không khớp Gemini embedding "
                "(Ollama cục bộ không sẵn sàng hoặc EMBEDDING_PROVIDER=gemini) — tự chuyển sang FTS5/BM25 để không trộn vector lệch chiều.",
                first_local_bkt,
                first_local_dim,
            )
        return False, False

    def _search_bucket_fts5_candidates(
        self,
        bucket: str,
        query: str,
        *,
        limit: int = 40,
        metadata_filter: dict[str, str] | None = None,
    ) -> list[tuple[dict[str, Any], float]]:
        """Truy xuất ứng viên siêu tốc (<5ms) bằng SQLite FTS5 `remove_diacritics 2` (khớp cả không dấu)."""
        if self.db.is_postgres:
            return []
        raw_tokens = [t for t in _tokenize_vi(query) if len(t) >= 2]
        content_tokens = [t for t in raw_tokens if t not in _VI_STOPWORDS] or raw_tokens
        if not content_tokens:
            return []

        q_stds, q_laws, q_clauses = _extract_query_standards_and_laws(query)
        # Ghép danh sách token ưu tiên (đặt mã tiêu chuẩn/số điều lên đầu)
        prioritized = list(dict.fromkeys([*sorted(q_stds), *content_tokens]))[:10]

        expr_candidates: list[str] = []
        if len(prioritized) >= 2:
            expr_candidates.append(" AND ".join(f'"{t}"' for t in prioritized[:5]))
        expr_candidates.append(" OR ".join(f'"{t}"' for t in prioritized[:10]))

        seen: dict[str, tuple[dict[str, Any], float]] = {}
        fetch_lim = max(limit, 32)
        for fts_expr in expr_candidates:
            try:
                rows = self.db.fetchall(
                    """
                    SELECT r.chunk_id, r.bucket, r.source_file, r.content, r.metadata_json,
                           bm25(rag_chunks_fts, 2.0, 1.0) AS rank_score
                    FROM rag_chunks_fts f
                    JOIN rag_chunks r ON r.chunk_id = f.chunk_id
                    WHERE f.bucket = ? AND rag_chunks_fts MATCH ?
                    ORDER BY rank_score ASC
                    LIMIT ?
                    """,
                    (bucket, fts_expr, fetch_lim),
                )
            except Exception:
                return []
            for cid, bkt, src, content, meta_j, rank_score in rows:
                if cid in seen:
                    continue
                meta = json.loads(meta_j or "{}")
                if not _matches_metadata_filter(meta, metadata_filter):
                    continue
                # Trong SQLite FTS5, bm25() âm hơn = khớp tốt hơn -> đảo dấu thành dương
                pos_score = abs(float(rank_score or 0.0)) + 0.01
                seen[cid] = (
                    {
                        "chunk_id": cid,
                        "bucket": bkt,
                        "source_file": src,
                        "content": content,
                        "metadata": meta,
                    },
                    pos_score,
                )
            if len(seen) >= limit:
                break

        # Nếu câu hỏi nhắc rõ mã tiêu chuẩn/số điều khoản (vd '9001' + '5.2'), kéo thêm ứng viên đích danh để không bị TOC/template lấn mất slot!
        extra_fts_exprs: list[tuple[str, int, float]] = []
        if q_clauses:
            cl_or = " OR ".join(f'"{c}"' for c in sorted(q_clauses)[:4])
            if q_stds:
                std_or = " OR ".join(f'"{s}"' for s in sorted(q_stds)[:3])
                extra_fts_exprs.append((f"({std_or}) AND ({cl_or})", 32, 0.90))
            extra_fts_exprs.append((cl_or, 24, 0.72))
        if q_stds and len(seen) < fetch_lim * 2:
            extra_fts_exprs.append((" OR ".join(f'"{s}"' for s in sorted(q_stds)), 28, 0.60))

        for ex_expr, ex_lim, weight in extra_fts_exprs:
            try:
                std_rows = self.db.fetchall(
                    """
                    SELECT r.chunk_id, r.bucket, r.source_file, r.content, r.metadata_json,
                           bm25(rag_chunks_fts, 2.0, 1.0) AS rank_score
                    FROM rag_chunks_fts f
                    JOIN rag_chunks r ON r.chunk_id = f.chunk_id
                    WHERE f.bucket = ? AND rag_chunks_fts MATCH ?
                    ORDER BY rank_score ASC
                    LIMIT ?
                    """,
                    (bucket, ex_expr, ex_lim),
                )
                for cid, bkt, src, content, meta_j, rank_score in std_rows:
                    if cid in seen:
                        continue
                    meta = json.loads(meta_j or "{}")
                    if not _matches_metadata_filter(meta, metadata_filter):
                        continue
                    seen[cid] = (
                        {
                            "chunk_id": cid,
                            "bucket": bkt,
                            "source_file": src,
                            "content": content,
                            "metadata": meta,
                        },
                        abs(float(rank_score or 0.0)) * weight + 0.01,
                    )
            except Exception as exc:
                logger.debug("Bỏ qua nhánh FTS5 mở rộng '%s' trên kho '%s': %s", ex_expr[:60], bucket, exc)

        return list(seen.values())

    def _db_cache_key(self) -> str:
        if self.db.is_postgres:
            digest = hashlib.sha256(self.db.database_url.encode("utf-8")).hexdigest()[:16]
            return f"pg:{digest}"
        raw = str(self.db.sqlite_path)
        if raw == ":memory:":
            return f"sqlite:mem:{id(self.db)}"
        try:
            return f"sqlite:{self.db.sqlite_path.resolve()}"
        except Exception:
            return f"sqlite:{raw}"

    def _sqlite_fast_tag(self) -> tuple[Any, ...] | None:
        """Nhãn siêu nhẹ (~0.1 ms, không mở SQLite) phát hiện mọi commit trong hoặc ngoài tiến trình."""
        if self.db.is_postgres or str(self.db.sqlite_path) == ":memory:":
            return None
        try:
            st = self.db.sqlite_path.stat()
            change_ctr = b""
            if st.st_size >= 28:
                with self.db.sqlite_path.open("rb") as fh:
                    fh.seek(24)
                    change_ctr = fh.read(4)
            wal = Path(f"{self.db.sqlite_path}-wal")
            wst = wal.stat() if wal.exists() else None
            return (
                get_sqlite_write_epoch(self.db.sqlite_path),
                int(st.st_mtime_ns),
                int(st.st_size),
                change_ctr,
                int(wst.st_mtime_ns) if wst is not None else 0,
                int(wst.st_size) if wst is not None else 0,
            )
        except OSError:
            return None

    def _bucket_fingerprint(self, bucket: str, *, include_vectors: bool) -> tuple[Any, ...]:
        if self.db.is_postgres:
            if include_vectors:
                row = self.db.fetchone(
                    """
                    SELECT COUNT(*),
                           COALESCE(MAX(chunk_id), ''),
                           COALESCE(SUM(LENGTH(content)), 0),
                           COALESCE(SUM(LENGTH(embedding_json)), 0),
                           COALESCE(MAX(embedding_model), ''),
                           COALESCE(MIN(SUBSTR(embedding_json, 1, 24)), ''),
                           COALESCE(MAX(SUBSTR(embedding_json, 1, 24)), '')
                    FROM rag_chunks WHERE bucket = ?
                    """,
                    (bucket,),
                )
            else:
                row = self.db.fetchone(
                    "SELECT COUNT(*), COALESCE(MAX(chunk_id), ''), COALESCE(SUM(LENGTH(content)), 0) FROM rag_chunks WHERE bucket = ?",
                    (bucket,),
                )
            return tuple(row or ())

        if include_vectors:
            row = self.db.fetchone(
                """
                SELECT COUNT(*),
                       COALESCE(MAX(rowid), 0),
                       COALESCE(SUM(LENGTH(content)), 0),
                       COALESCE(SUM(LENGTH(embedding_json)), 0),
                       COALESCE(MAX(embedding_model), ''),
                       COALESCE(SUM(rowid * COALESCE(UNICODE(SUBSTR(embedding_json, 2, 1)), 0)), 0),
                       COALESCE(SUM(rowid * COALESCE(UNICODE(SUBSTR(embedding_json, 7, 1)), 0)), 0)
                FROM rag_chunks WHERE bucket = ?
                """,
                (bucket,),
            )
        else:
            row = self.db.fetchone(
                "SELECT COUNT(*), COALESCE(MAX(rowid), 0), COALESCE(SUM(LENGTH(content)), 0) FROM rag_chunks WHERE bucket = ?",
                (bucket,),
            )
        return tuple(row or ())

    def _get_or_load_bucket_snapshot(
        self,
        bucket: str,
        *,
        include_vectors: bool,
    ) -> _BucketVectorSnapshot | None:
        cache_key = (self._db_cache_key(), bucket, bool(include_vectors))
        fast_tag = self._sqlite_fast_tag()
        if fast_tag is not None:
            with _RAG_CACHE_LOCK:
                cached_fast = _BUCKET_VECTOR_CACHE.get(cache_key)
                if cached_fast is not None and cached_fast.fast_tag == fast_tag:
                    _BUCKET_VECTOR_CACHE.move_to_end(cache_key)
                    _RAG_CACHE_STATS["bucket_hits"] += 1
                    return cached_fast

        fp = self._bucket_fingerprint(bucket, include_vectors=include_vectors)
        if not fp or int(fp[0] or 0) == 0:
            with _RAG_CACHE_LOCK:
                _BUCKET_VECTOR_CACHE.pop(cache_key, None)
            return None

        with _RAG_CACHE_LOCK:
            cached = _BUCKET_VECTOR_CACHE.get(cache_key)
            if cached is not None and cached.fingerprint == fp:
                if fast_tag is not None:
                    cached.fast_tag = fast_tag
                _BUCKET_VECTOR_CACHE.move_to_end(cache_key)
                _RAG_CACHE_STATS["bucket_hits"] += 1
                return cached
            _RAG_CACHE_STATS["bucket_misses"] += 1

        if include_vectors:
            rows = self.db.fetchall(
                "SELECT chunk_id, bucket, source_file, content, metadata_json, embedding_json FROM rag_chunks WHERE bucket = ?",
                (bucket,),
            )
        else:
            rows = self.db.fetchall(
                "SELECT chunk_id, bucket, source_file, content, metadata_json, '' FROM rag_chunks WHERE bucket = ?",
                (bucket,),
            )
        if not rows:
            return None

        records: list[dict[str, Any]] = []
        vec_norms: list[float] = []
        corpus_tokens: list[list[str]] = []
        for cid, bkt, src, content, meta_j, emb_j in rows:
            meta = json.loads(meta_j or "{}")
            emb = json.loads(emb_j) if (include_vectors and emb_j) else []
            norm = math.sqrt(sum(map(operator.mul, emb, emb))) if emb else 0.0
            content_ascii = _strip_vi_accents(content)
            adj_pre = _build_chunk_adj_precomputed(src, content, meta)
            records.append(
                {
                    "chunk_id": cid,
                    "bucket": bkt,
                    "source_file": src,
                    "content": content,
                    "content_ascii": content_ascii,
                    "adj_pre": adj_pre,
                    "metadata": meta,
                    "embedding": emb,
                }
            )
            vec_norms.append(norm)
            corpus_tokens.append(re.findall(r"[0-9a-z]+", f"{content_ascii} {adj_pre['src_ascii']}"))

        snap = _BucketVectorSnapshot(
            fast_tag=fast_tag or (),
            fingerprint=fp,
            records=records,
            vec_norms=vec_norms,
            corpus_tokens=corpus_tokens,
            bm25=_PurePythonBM25(corpus_tokens),
        )
        with _RAG_CACHE_LOCK:
            _BUCKET_VECTOR_CACHE[cache_key] = snap
            _BUCKET_VECTOR_CACHE.move_to_end(cache_key)
            while len(_BUCKET_VECTOR_CACHE) > _BUCKET_CACHE_MAX_ENTRIES:
                _BUCKET_VECTOR_CACHE.popitem(last=False)
        return snap

    def _embed_query_cached(self, query: str, *, force_local_ollama: bool = False) -> list[float]:
        """LRU cache (`maxsize=128`) cho vector truy vấn đã chuẩn hóa; bỏ qua lưu cache nếu rơi về `hash_fallback` khi chạy thật."""
        norm_q = re.sub(r"\s+", " ", (query or "").strip().lower())
        if force_local_ollama:
            emb_prov = "ollama"
            embed_model = str(getattr(getattr(self.router, "settings", None), "ollama_model_embedding", "bge-m3"))
        else:
            eff_fn = getattr(self.router, "effective_embedding_provider", None)
            emb_prov = str(eff_fn() if callable(eff_fn) else self.router.provider)
            embed_model = self.router.resolve_model_name("gemini_embedding")
        cache_key = (emb_prov, str(embed_model), norm_q)
        with _RAG_CACHE_LOCK:
            hit = _QUERY_EMBED_CACHE.get(cache_key)
            if hit is not None:
                _QUERY_EMBED_CACHE.move_to_end(cache_key)
                _RAG_CACHE_STATS["query_hits"] += 1
                return hit
            _RAG_CACHE_STATS["query_misses"] += 1

        if force_local_ollama:
            local_fn = getattr(self.router, "_embed_texts_local", None)
            local_vecs = local_fn([query]) if callable(local_fn) else None
            if local_vecs:
                vec = local_vecs[0]
            else:
                return []
        else:
            vec = self.router.embed_texts([query])[0]
        last_used = str(getattr(self.router, "last_embedding_model_used", "") or "")
        if (not self.router.is_dry_run) and last_used.startswith("hash_fallback_"):
            return vec
        with _RAG_CACHE_LOCK:
            _QUERY_EMBED_CACHE[cache_key] = vec
            _QUERY_EMBED_CACHE.move_to_end(cache_key)
            while len(_QUERY_EMBED_CACHE) > _QUERY_EMBED_CACHE_MAXSIZE:
                _QUERY_EMBED_CACHE.popitem(last=False)
        return vec

    def search_bucket(
        self,
        bucket: str,
        query: str,
        *,
        top_k: int | None = None,
        metadata_filter: dict[str, str] | None = None,
        query_embedding: list[float] | None = None,
        use_vector: bool | None = None,
    ) -> list[RetrievedChunk]:
        final_top_k = top_k or int(self.defaults.get("rerank_top_k", 5))
        vec_w = float(self.defaults.get("vector_weight", 0.6))
        bm25_w = float(self.defaults.get("bm25_weight", 0.4))
        vector_enabled, force_local_embed = self._resolve_vector_query_plan(
            [bucket],
            use_vector=use_vector,
            has_precomputed_embedding=(query_embedding is not None),
        )

        q_tokens_all = _tokenize_vi(query)
        q_tokens = [t for t in q_tokens_all if t not in _VI_STOPWORDS] or q_tokens_all
        q_stds, q_laws, q_clauses = _extract_query_standards_and_laws(query)
        q_years = _extract_query_std_years(query)
        wants_tpl = _query_wants_template(query)

        # Nhánh siêu tốc SQLite FTS5 (<5ms, không full-table-scan, khớp tiếng Việt không dấu!) khi chạy BM25-only
        if not vector_enabled and not self.db.is_postgres:
            fts_hits = self._search_bucket_fts5_candidates(
                bucket,
                query,
                limit=max(30, final_top_k * 8),
                metadata_filter=metadata_filter,
            )
            if fts_hits:
                max_pos = max(sc for _, sc in fts_hits) or 1.0
                # Sắp xếp lại với BM25 cục bộ trên tập ứng viên nhỏ (<=50 chunks) + Standard-Code Boost
                cand_recs = [r for r, _ in fts_hits]
                cand_bm25 = _PurePythonBM25(
                    [_tokenize_vi(r["content"] + " " + r["source_file"]) for r in cand_recs]
                ).get_scores(q_tokens) if q_tokens else [0.0] * len(cand_recs)
                max_cb = max(cand_bm25) if cand_bm25 and max(cand_bm25) > 0 else 1.0

                scored_fts: list[RetrievedChunk] = []
                for (rec, fts_pos), cb_score in zip(fts_hits, cand_bm25):
                    norm_fts = float(fts_pos) / float(max_pos)
                    norm_cb = (float(cb_score) / float(max_cb)) if cb_score > 0 else 0.0
                    lex = 0.45 * norm_fts + 0.55 * norm_cb
                    content_ascii = _strip_vi_accents(rec["content"])
                    exact_boost = sum(0.03 for tok in q_tokens if len(tok) >= 4 and tok in content_ascii)
                    std_adj = _compute_standard_and_clause_adjustment(
                        source_file=rec["source_file"],
                        content=rec["content"],
                        metadata=rec["metadata"],
                        q_stds=q_stds,
                        q_laws=q_laws,
                        q_clauses=q_clauses,
                        query_years=q_years,
                        query_wants_template=wants_tpl,
                    )
                    total = max(0.0, lex + min(0.2, exact_boost) + std_adj)
                    scored_fts.append(
                        RetrievedChunk(
                            chunk_id=rec["chunk_id"],
                            bucket=rec["bucket"],
                            source_file=rec["source_file"],
                            content=rec["content"],
                            score=total,
                            metadata=rec["metadata"],
                        )
                    )
                scored_fts.sort(key=lambda x: x.score, reverse=True)
                return scored_fts[:final_top_k]

        # Nhánh Hybrid (Vector + BM25 + RRF) hoặc fallback PostgreSQL / FTS5 trống (tận dụng RAM bucket cache tự động invalidate)
        snapshot = self._get_or_load_bucket_snapshot(bucket, include_vectors=vector_enabled)
        if snapshot is None:
            return []

        if metadata_filter:
            kept_idx = [
                i for i, r in enumerate(snapshot.records)
                if _matches_metadata_filter(r["metadata"], metadata_filter)
            ]
            if not kept_idx:
                return []
            records = [snapshot.records[i] for i in kept_idx]
            rec_norms = [snapshot.vec_norms[i] for i in kept_idx]
            bm25 = _PurePythonBM25([snapshot.corpus_tokens[i] for i in kept_idx])
        else:
            records = snapshot.records
            rec_norms = snapshot.vec_norms
            bm25 = snapshot.bm25

        raw_bm25 = bm25.get_scores(q_tokens) if q_tokens else [0.0] * len(records)
        max_bm25 = max(raw_bm25) if len(raw_bm25) > 0 and max(raw_bm25) > 0 else 1.0

        q_emb: list[float] | None = None
        if vector_enabled:
            if query_embedding is not None:
                q_emb = query_embedding
            else:
                cand_emb = self._embed_query_cached(query, force_local_ollama=force_local_embed)
                q_emb = cand_emb if cand_emb else None

        # Tính thứ hạng RRF (Reciprocal Rank Fusion) ổn định khi có vector tương thích chiều
        bm25_order = sorted(range(len(records)), key=lambda i: raw_bm25[i], reverse=True)
        bm25_rank = {idx: rank + 1 for rank, idx in enumerate(bm25_order)}

        vec_scores: list[float | None] = [None] * len(records)
        mismatched_dim_count = 0
        if vector_enabled and q_emb is not None:
            q_len = len(q_emb)
            q_norm = math.sqrt(sum(map(operator.mul, q_emb, q_emb))) if q_emb else 0.0
            for idx, rec in enumerate(records):
                rec_emb = rec["embedding"]
                if rec_emb and len(rec_emb) != q_len:
                    mismatched_dim_count += 1
                    vec_scores[idx] = None
                elif not rec_emb or q_norm == 0.0 or rec_norms[idx] == 0.0:
                    vec_scores[idx] = 0.0
                else:
                    dot = sum(map(operator.mul, q_emb, rec_emb))
                    vec_scores[idx] = max(0.0, dot / (q_norm * rec_norms[idx]))

        compat_indices = [i for i, v in enumerate(vec_scores) if v is not None]
        vec_order = sorted(compat_indices, key=lambda i: float(vec_scores[i] or 0.0), reverse=True)
        vec_rank = {idx: rank + 1 for rank, idx in enumerate(vec_order)}
        max_rrf = (1.0 / 61.0) * 2.0

        compiled_clause_res: list[tuple[re.Pattern[str], re.Pattern[str]]] | None = (
            [
                (
                    re.compile(rf"(?:^|\n)\s*(?:#{{1,6}}\s*|dieu\s+|khoan\s+)?{re.escape(cl)}(?![0-9])"),
                    re.compile(rf"(?<![0-9]){re.escape(cl)}(?![0-9])"),
                )
                for cl in q_clauses
            ]
            if q_clauses
            else None
        )
        scored: list[RetrievedChunk] = []
        for idx, (rec, b_score) in enumerate(zip(records, raw_bm25)):
            norm_b = (float(b_score) / float(max_bm25)) if (max_bm25 > 0 and b_score > 0) else 0.0
            content_ascii = rec.get("content_ascii") or _strip_vi_accents(rec["content"])
            exact_boost = sum(0.03 for tok in q_tokens if len(tok) >= 4 and tok in content_ascii)
            std_adj = _compute_standard_and_clause_adjustment(
                source_file=rec["source_file"],
                content=rec["content"],
                metadata=rec["metadata"],
                q_stds=q_stds,
                q_laws=q_laws,
                q_clauses=q_clauses,
                query_years=q_years,
                query_wants_template=wants_tpl,
                precomputed=rec.get("adj_pre"),
                compiled_clause_res=compiled_clause_res,
            )
            if vector_enabled and q_emb is not None and vec_scores[idx] is not None:
                v_score = float(vec_scores[idx] or 0.0)
                rrf_norm = ((1.0 / (60.0 + bm25_rank[idx])) + (1.0 / (60.0 + vec_rank[idx]))) / max_rrf
                base_hybrid = 0.75 * (vec_w * v_score + bm25_w * norm_b) + 0.25 * rrf_norm
                hybrid = max(0.0, base_hybrid + min(0.2, exact_boost) + std_adj)
            elif vector_enabled and q_emb is not None and compat_indices:
                # Chuẩn hóa thang điểm chunk lệch chiều embedding về cùng biên với nhánh hybrid (tránh ưu ái oan chunk chưa reindex!)
                rrf_bm_norm = (1.0 / (60.0 + bm25_rank[idx])) / (1.0 / 61.0)
                base_fb = 0.72 * norm_b + 0.12 * rrf_bm_norm
                hybrid = max(0.0, base_fb + min(0.2, exact_boost) + std_adj)
            else:
                # Thuần BM25 (hoặc toàn bộ kho chưa cùng chiều embedding)
                hybrid = max(0.0, norm_b + min(0.2, exact_boost) + std_adj)
            scored.append(
                RetrievedChunk(
                    chunk_id=rec["chunk_id"],
                    bucket=rec["bucket"],
                    source_file=rec["source_file"],
                    content=rec["content"],
                    score=hybrid,
                    metadata=rec["metadata"],
                )
            )

        if mismatched_dim_count > 0 and q_emb is not None:
            warn_key = (bucket, len(q_emb))
            if warn_key not in _WARNED_DIM_MISMATCH_BUCKETS:
                _WARNED_DIM_MISMATCH_BUCKETS.add(warn_key)
                logger.warning(
                    "Kho '%s' có %d/%d chunks lệch số chiều embedding so với query (%d chiều) — đã tự rơi về BM25 cho các chunk lệch; chạy `scripts/reindex_embeddings.py` để đồng nhất.",
                    bucket,
                    mismatched_dim_count,
                    len(records),
                    len(q_emb),
                )

        scored.sort(key=lambda x: x.score, reverse=True)
        return scored[:final_top_k]

    def multi_bucket_search(
        self,
        query: str,
        buckets: list[str] | None = None,
        *,
        top_k_per_bucket: int = 3,
        allowed_buckets: list[str] | set[str] | None = None,
    ) -> list[RetrievedChunk]:
        allow_set = set(allowed_buckets) if allowed_buckets is not None else None
        if buckets is not None:
            target_buckets = [b for b in buckets if allow_set is None or b in allow_set]
            if not target_buckets:
                return []
        else:
            target_buckets = self.route_buckets_for_query(query, allowed_buckets=allow_set)
        bucket_plans: dict[str, tuple[bool, bool]] = {
            bkt: self._resolve_vector_query_plan(
                [bkt],
                use_vector=None,
                has_precomputed_embedding=False,
            )
            for bkt in target_buckets
        }
        needs_local = any(vec_on and use_loc for vec_on, use_loc in bucket_plans.values())
        needs_default = any(vec_on and (not use_loc) for vec_on, use_loc in bucket_plans.values())

        emb_local: list[float] | None = None
        if needs_local:
            emb_local = self._embed_query_cached(query, force_local_ollama=True) or None

        emb_default: list[float] | None = None
        if needs_default:
            emb_default = self._embed_query_cached(query, force_local_ollama=False) or None

        merged: list[RetrievedChunk] = []
        seen_ids: set[str] = set()
        any_vector_used = False
        for bkt in target_buckets:
            vec_on, use_loc = bucket_plans[bkt]
            bkt_emb = (emb_local if use_loc else emb_default) if vec_on else None
            bkt_vec_enabled = bool(vec_on and bkt_emb is not None)
            if bkt_vec_enabled:
                any_vector_used = True
            hits = self.search_bucket(
                bkt,
                query,
                top_k=top_k_per_bucket,
                query_embedding=bkt_emb,
                use_vector=bkt_vec_enabled,
            )
            for h in hits:
                if h.chunk_id not in seen_ids:
                    seen_ids.add(h.chunk_id)
                    merged.append(h)

        min_score = float(self.defaults.get("min_relevance_score", 0.25))
        if merged and merged[0].score < min_score and (any_vector_used or merged[0].score > 0.0):
            expanded = f"{query} huong dan ap dung yeu cau tai lieu bieu mau"
            exp_local = (
                (self._embed_query_cached(expanded, force_local_ollama=True) or None)
                if (needs_local and emb_local is not None)
                else None
            )
            exp_default = (
                (self._embed_query_cached(expanded, force_local_ollama=False) or None)
                if (needs_default and emb_default is not None)
                else None
            )
            for bkt in target_buckets:
                vec_on, use_loc = bucket_plans[bkt]
                bkt_exp_emb = (exp_local if use_loc else exp_default) if vec_on else None
                bkt_exp_enabled = bool(vec_on and bkt_exp_emb is not None)
                for h in self.search_bucket(
                    bkt,
                    expanded,
                    top_k=2,
                    query_embedding=bkt_exp_emb,
                    use_vector=bkt_exp_enabled,
                ):
                    if h.chunk_id not in seen_ids:
                        seen_ids.add(h.chunk_id)
                        merged.append(h)

        merged.sort(key=lambda x: x.score, reverse=True)
        return merged


_DEFAULT_RAG: PartitionedAgenticRAG | None = None


def get_rag_pipeline() -> PartitionedAgenticRAG:
    global _DEFAULT_RAG
    if _DEFAULT_RAG is None:
        _DEFAULT_RAG = PartitionedAgenticRAG()
    return _DEFAULT_RAG
