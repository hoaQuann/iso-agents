"""Dual-Track HS Code FTS5 catalog (isolated from the 7 core bge-m3 RAG buckets).

Parses `danh_muc_ma_hs_code.md` (31,233 lines / 3.62 MB) in incremental batches into
`sales_hs_catalog` + `sales_hs_catalog_fts` (BM25 + accent-insensitive matching),
leaving `rag_chunks` completely untouched.
"""

from __future__ import annotations

from datetime import datetime
import hashlib
import logging
from pathlib import Path
import re
import time
import unicodedata
from typing import Any

from src.knowledge.db_adapter import DualDatabaseAdapter
from src.sales.repository import apply_sales_migration

logger = logging.getLogger("iso_agent.sales_hs_catalog")

_HS_CODE_RE = re.compile(r"\b(\d{2}\.\d{2}|\d{4}\.\d{2}(?:\.\d{2})?)\b")
_CHAPTER_RE = re.compile(r"(?:Chương|Chapter)\s+(\d{1,2})", re.IGNORECASE)
_CHUNK_HEAD_RE = re.compile(r"^##\s+(?:CHUNK:\s*)?(.+)$", re.MULTILINE)
_FTS_TOKEN_RE = re.compile(r"[0-9a-zA-ZÀ-ỹ]+")
_ASCII_TOKEN_RE = re.compile(r"[a-z0-9]+")
_DASH_LEVEL_RE = re.compile(r"^(?:-\s+)+")

# Stopwords / business boilerplate that carry zero HS tariff discrimination
# (e.g. "kinh doanh" -> ASCII "kinh" used to match "kính" Chapter 70 glass 7002.32!)
_VN_BOILERPLATE_PHRASES: tuple[str, ...] = (
    "lĩnh vực hoạt động",
    "phạm vi chứng nhận",
    "hệ thống quản lý",
    "tiêu chuẩn quốc tế",
    "tiêu chuẩn cơ sở",
    "chứng nhận hợp quy",
    "chứng nhận hợp chuẩn",
    "sản xuất kinh doanh",
    "kinh doanh thương mại",
    "xuất nhập khẩu",
    "cung cấp dịch vụ",
    "cung ứng dịch vụ",
    "công ty cổ phần",
    "công ty tnhh",
    "trách nhiệm hữu hạn",
)

_HS_STOPWORDS_ACCENTED: frozenset[str] = frozenset({
    "sản", "xuất", "kinh", "doanh", "cung", "cấp", "ứng", "dịch", "vụ",
    "thương", "mại", "phân", "phối", "bán", "buôn", "lẻ", "nhập", "khẩu",
    "gia", "công", "chế", "biến", "lắp", "đặt", "vận", "hành", "quản", "lý",
    "phạm", "vi", "chứng", "nhận", "tiêu", "chuẩn", "quy", "hợp", "hệ", "thống",
    "lĩnh", "vực", "hoạt", "động", "ngành", "nghề", "nhóm", "loại", "hạng", "mục",
    "sản", "phẩm", "hàng", "hóa", "vật", "tư", "thiết", "bị", "dụng", "cụ", "phụ", "trợ",
    "tinh", "thô", "sơ", "sẵn", "tươi", "khô", "đóng", "gói", "chai", "hũ", "hộp", "lon", "túi",
    "công", "ty", "doanh", "nghiệp", "tổ", "chức", "đơn", "vị", "cơ", "sở", "nhà", "máy",
    "xưởng", "chi", "nhánh", "trung", "tâm", "tập", "đoàn",
    "các", "những", "một", "hai", "ba", "cho", "của", "theo", "tại", "với", "trong",
    "ngoài", "trên", "dưới", "cùng", "hoặc", "và", "như", "là", "có", "được", "để",
    "từ", "đến", "về", "khác", "chuyên", "nghiệp", "cao", "tổng", "hợp", "kèm",
    "iso", "iec", "tcvn", "qcvn", "tccs", "haccp", "gmp", "fssc", "vietgap", "globalgap",
    "halal", "ocop", "ims", "qhse",
})

_HS_STOPWORDS_ASCII: frozenset[str] = frozenset({
    "san", "xuat", "kinh", "doanh", "cung", "cap", "ung", "dich", "vu",
    "thuong", "mai", "phan", "phoi", "ban", "buon", "le", "nhap", "khau",
    "gia", "cong", "che", "bien", "lap", "dat", "van", "hanh", "quan", "ly",
    "pham", "vi", "chung", "nhan", "tieu", "chuan", "quy", "hop", "he", "thong",
    "linh", "vuc", "hoat", "dong", "nganh", "nghe", "nhom", "loai", "hang", "muc",
    "pham", "hoa", "vat", "tu", "thiet", "bi", "dung", "cu", "phu", "tro",
    "tinh", "tho", "san", "tuoi", "kho", "dong", "goi", "chai", "hu", "hop", "lon", "tui",
    "ty", "nghiep", "to", "chuc", "don", "co", "so", "nha", "may", "xuong",
    "cac", "nhung", "mot", "hai", "cho", "cua", "theo", "tai", "voi", "trong",
    "ngoai", "tren", "duoi", "cung", "hoac", "va", "nhu", "la", "duoc", "de",
    "tu", "den", "ve", "khac", "chuyen", "cao", "tong", "kem",
    "iso", "iec", "tcvn", "qcvn", "tccs", "haccp", "gmp", "fssc", "vietgap", "globalgap",
    "halal", "ocop", "ims", "qhse", "9001", "14001", "45001", "22000", "27001", "13485",
    "2015", "2018", "2022", "2023", "2026",
})

_BILINGUAL_SYNONYMS: dict[str, tuple[str, ...]] = {
    "golf": ("golf", "gôn", "gon"),
    "gôn": ("gôn", "golf"),
    "gon": ("golf", "gon"),
    "tennis": ("tennis", "quần vợt"),
    "nhựa": ("nhựa", "plastic"),
    "plastic": ("plastic", "nhựa"),
    "solar": ("solar", "quang điện"),
    "cement": ("xi măng", "cement"),
    "steel": ("thép", "steel"),
    "coffee": ("cà phê", "coffee"),
    "tea": ("chè", "tea"),
    "yến": ("yến", "tổ yến", "edible"),
    "seafood": ("thủy sản", "cá", "tôm"),
    "garment": ("quần áo", "may mặc"),
    "cosmetic": ("mỹ phẩm", "cosmetic"),
    "medical": ("y tế", "medical"),
}

_VEHICLE_QUERY_TOKENS: frozenset[str] = frozenset({
    "xe", "ô", "tô", "oto", "car", "cars", "buggy", "buggies", "vehicle", "vehicles", "motor",
})

_EXCLUSION_MARKERS: tuple[str, ...] = (
    "trừ ",
    "không kể ",
    "ngoại trừ ",
    "other than ",
    "excluding ",
    "except ",
)


def extract_domain_keywords(query: str) -> tuple[list[str], list[str]]:
    """Return (accented_domain_tokens, ascii_domain_tokens) stripped of business/ISO boilerplate."""
    cleaned = _nfc(query).lower()
    # Direct numeric HS code query (e.g. "9506.31" or "0410")
    direct_codes = _HS_CODE_RE.findall(cleaned)
    for phrase in _VN_BOILERPLATE_PHRASES:
        cleaned = cleaned.replace(phrase, " ")

    raw_acc = [t for t in _FTS_TOKEN_RE.findall(cleaned) if len(t) >= 2]
    acc_tokens: list[str] = []
    ascii_tokens: list[str] = []

    for tok in raw_acc:
        if tok.isdigit() and len(tok) == 4 and tok not in _HS_STOPWORDS_ASCII:
            acc_tokens.append(tok)
            ascii_tokens.append(tok)
            continue
        if tok.isdigit():
            continue
        asc = _to_ascii(tok)
        has_diacritics = tok != asc
        # If input has Vietnamese diacritics, evaluate against accented stopwords so "kính" != "kinh"
        if has_diacritics:
            if tok in _HS_STOPWORDS_ACCENTED:
                continue
        else:
            if tok in _HS_STOPWORDS_ACCENTED or asc in _HS_STOPWORDS_ASCII:
                continue
        if tok not in acc_tokens:
            acc_tokens.append(tok)
        if asc and len(asc) >= 2 and asc not in ascii_tokens:
            ascii_tokens.append(asc)
        for syn in _BILINGUAL_SYNONYMS.get(tok, ()):
            syn_l = syn.lower()
            if " " not in syn_l and syn_l not in acc_tokens:
                acc_tokens.append(syn_l)
            syn_a = _to_ascii(syn_l)
            if " " not in syn_a and syn_a not in ascii_tokens:
                ascii_tokens.append(syn_a)

    for dc in direct_codes:
        digits = dc.replace(".", "")[:4]
        if digits and digits not in ascii_tokens:
            ascii_tokens.insert(0, digits)

    return acc_tokens[:10], ascii_tokens[:10]


def _build_fts_match_expr(query: str) -> str:
    acc_tokens, ascii_tokens = extract_domain_keywords(query)
    direct_codes = _HS_CODE_RE.findall(query)
    clauses: list[str] = []
    for dc in direct_codes[:3]:
        safe_dc = dc.replace('"', "")
        clauses.append(f'"{safe_dc}"*')
    for tok in acc_tokens[:8]:
        safe = tok.replace('"', "")
        if not safe:
            continue
        # Short tokens (<= 4 chars) use exact token match to avoid prefix explosion ("ca"* -> "cac", "kinh"* -> "kinh")
        clauses.append(f'"{safe}"' if len(safe) <= 4 else f'"{safe}"*')
    for tok in ascii_tokens[:6]:
        safe = tok.replace('"', "")
        if not safe:
            continue
        q_tok = f'"{safe}"' if len(safe) <= 4 else f'"{safe}"*'
        if q_tok not in clauses:
            clauses.append(q_tok)
    if not clauses:
        return ""
    return " OR ".join(dict.fromkeys(clauses))


def _word_hit(text_low: str, token: str) -> bool:
    if not token:
        return False
    return bool(re.search(rf"(?<![0-9a-zA-ZÀ-ỹ]){re.escape(token)}(?![0-9a-zA-ZÀ-ỹ])", text_low))


def _occurred_only_in_exclusion(line_low: str, token: str) -> bool:
    """True when `token` appears in `line_low` ONLY after an exclusion marker like 'trừ ...' / 'other than ...'."""
    if not _word_hit(line_low, token):
        return False
    cleaned = line_low
    for marker in _EXCLUSION_MARKERS:
        idx = cleaned.find(marker)
        if idx != -1:
            # Strip from exclusion marker to next semicolon/pipe/end-of-clause
            tail = cleaned[idx:]
            stop = len(tail)
            for sep in ("|", ";", "."):
                pos = tail.find(sep)
                if pos != -1:
                    stop = min(stop, pos)
            cleaned = cleaned[:idx] + " " + tail[stop:]
    return not _word_hit(cleaned, token)


def _dash_depth(desc_cell: str) -> int:
    m = _DASH_LEVEL_RE.match(desc_cell.strip())
    if not m:
        return 0
    return m.group(0).count("-")


def _score_and_extract_tariff_lines(
    content: str,
    chapter: str,
    acc_tokens: list[str],
    ascii_tokens: list[str],
    raw_query_low: str,
) -> tuple[float, list[str], list[str]]:
    """Parse Markdown tariff rows inside a chunk, score true product lines, and extract exact subheading HS codes."""
    lines = content.splitlines()
    parsed_rows: list[dict[str, Any]] = []
    for raw_ln in lines:
        ln = raw_ln.strip()
        if not ln.startswith("|") or "---" in ln:
            continue
        cells = [c.strip() for c in ln.strip("|").split("|")]
        if len(cells) < 2:
            continue
        code_cell = cells[0]
        desc_vi = cells[1]
        desc_en = cells[4] if len(cells) >= 5 else ""
        codes = _HS_CODE_RE.findall(code_cell)
        depth = _dash_depth(desc_vi)
        parsed_rows.append({
            "raw": ln,
            "code": codes[0] if codes else "",
            "depth": depth,
            "text_low": f"{code_cell} {desc_vi} {desc_en}".lower(),
            "text_ascii": _to_ascii(f"{code_cell} {desc_vi} {desc_en}"),
        })

    if not parsed_rows:
        # Fallback plain-text scoring
        low = content.lower()
        asc = _to_ascii(content)
        hits = sum(1 for t in acc_tokens if _word_hit(low, t)) + 0.5 * sum(1 for t in ascii_tokens if _word_hit(asc, t))
        return hits, _HS_CODE_RE.findall(content)[:6], []

    query_wants_vehicle = any(_word_hit(raw_query_low, vt) for vt in _VEHICLE_QUERY_TOKENS)
    total_score = 0.0
    matched_codes: list[str] = []
    matched_lines: list[str] = []

    for idx, row in enumerate(parsed_rows):
        row_low = row["text_low"]
        row_asc = row["text_ascii"]
        row_score = 0.0
        matched_tok_count = 0
        for tok in acc_tokens:
            if _word_hit(row_low, tok):
                if _occurred_only_in_exclusion(row_low, tok):
                    row_score -= 1.5
                else:
                    row_score += 3.0
                    matched_tok_count += 1
        if row_score == 0.0:
            for tok in ascii_tokens:
                if _word_hit(row_asc, tok):
                    if _occurred_only_in_exclusion(row_asc, tok):
                        row_score -= 1.0
                    else:
                        row_score += 1.8
                        matched_tok_count += 1
        if matched_tok_count >= 2:
            row_score *= 1.8

        if row_score <= 0:
            continue

        # De-prioritize Chapter 87 vehicle/chassis rows ("xe chơi gôn", "dùng cho xe") when query isn't asking about vehicles
        if not query_wants_vehicle and (
            chapter.endswith(" 87")
            or "xe chơi gôn" in row_low
            or "golf car" in row_low
            or "golf buggies" in row_low
            or "dùng cho xe" in row_low
        ):
            row_score *= 0.28

        total_score += row_score
        if len(matched_lines) < 5:
            matched_lines.append(row["raw"][:220])

        if row["code"] and row["code"] not in matched_codes:
            matched_codes.append(row["code"])
        elif not row["code"] and row["depth"] > 0:
            # Group header line (e.g. "- Gậy chơi gôn và các thiết bị chơi gôn khác:"):
            # collect immediate child tariff codes until next sibling of <= depth
            parent_depth = row["depth"]
            for child in parsed_rows[idx + 1 :]:
                if child["depth"] > 0 and child["depth"] <= parent_depth:
                    break
                if child["code"] and child["code"] not in matched_codes:
                    matched_codes.append(child["code"])
                if len(matched_codes) >= 6:
                    break

    return round(total_score, 4), matched_codes[:6], matched_lines


def search_hs_catalog(
    db: DualDatabaseAdapter,
    query: str,
    *,
    top_k: int = 8,
) -> list[dict[str, Any]]:
    """Precision 2-stage FTS5 + Tariff-Row Re-Ranking over `sales_hs_catalog_fts`."""
    q = _nfc(query)
    if not q:
        return []
    limit = max(1, min(30, int(top_k or 8)))
    candidate_pool = max(20, limit * 4)
    acc_tokens, ascii_tokens = extract_domain_keywords(q)
    direct_codes = _HS_CODE_RE.findall(q)
    if not acc_tokens and not ascii_tokens and not direct_codes:
        return []

    raw_candidates: list[dict[str, Any]] = []
    if not db.is_postgres:
        expr = _build_fts_match_expr(q)
        if expr:
            try:
                rows = db.fetchall(
                    """
                    SELECT c.chunk_id, c.hs_code, c.chapter, c.title, c.content, bm25(sales_hs_catalog_fts) AS rank_score
                    FROM sales_hs_catalog_fts
                    INNER JOIN sales_hs_catalog c ON c.chunk_id = sales_hs_catalog_fts.chunk_id
                    WHERE sales_hs_catalog_fts MATCH ?
                    ORDER BY rank_score ASC
                    LIMIT ?
                    """,
                    (expr, candidate_pool),
                )
                for r in rows:
                    raw_candidates.append({
                        "chunk_id": str(r[0]),
                        "hs_code": str(r[1]),
                        "chapter": str(r[2]),
                        "title": _nfc(r[3]),
                        "content": _nfc(r[4]),
                        "bm25": abs(float(r[5] or 0.0)),
                    })
            except Exception as exc:
                logger.debug("FTS5 HS catalog query failed, falling back to LIKE: %s", exc)

    if not raw_candidates:
        probe_tok = (ascii_tokens[0] if ascii_tokens else _to_ascii(q)[:40]).strip()
        if not probe_tok:
            return []
        rows = db.fetchall(
            """
            SELECT chunk_id, hs_code, chapter, title, content
            FROM sales_hs_catalog
            WHERE content_ascii LIKE ? OR hs_code LIKE ?
            LIMIT ?
            """,
            (f"%{probe_tok}%", f"%{q[:20]}%", candidate_pool),
        )
        for r in rows:
            raw_candidates.append({
                "chunk_id": str(r[0]),
                "hs_code": str(r[1]),
                "chapter": str(r[2]),
                "title": _nfc(r[3]),
                "content": _nfc(r[4]),
                "bm25": 1.0,
            })

    q_low = q.lower()
    scored_hits: list[dict[str, Any]] = []
    for cand in raw_candidates:
        line_score, line_codes, line_snippets = _score_and_extract_tariff_lines(
            cand["content"],
            cand["chapter"],
            acc_tokens,
            ascii_tokens,
            q_low,
        )
        if direct_codes:
            for dc in direct_codes:
                if dc in cand["hs_code"] or dc in cand["content"]:
                    line_score += 8.0
                    if dc not in line_codes:
                        line_codes.insert(0, dc)
        if line_score <= 0:
            continue
        combined_score = round(line_score + min(2.5, cand["bm25"] * 0.15), 4)
        effective_hs = ", ".join(line_codes) if line_codes else cand["hs_code"]
        scored_hits.append({
            "chunk_id": cand["chunk_id"],
            "hs_code": effective_hs,
            "matched_hs_codes": line_codes,
            "matched_lines": line_snippets,
            "chapter": cand["chapter"],
            "title": cand["title"],
            "content": cand["content"][:1200],
            "score": combined_score,
        })

    scored_hits.sort(key=lambda x: x["score"], reverse=True)
    return scored_hits[:limit]


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", str(text or "").strip())


def _to_ascii(text: str) -> str:
    s = unicodedata.normalize("NFD", str(text or "").lower())
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    return s.replace("đ", "d").replace("Đ", "d")


def _split_frontmatter_body(raw_text: str) -> str:
    stripped = raw_text.lstrip("\ufeff")
    if not stripped.startswith("---"):
        return stripped
    parts = re.split(r"^---\s*$", stripped, maxsplit=2, flags=re.MULTILINE)
    return parts[2].strip() if len(parts) >= 3 else stripped


def _extract_hs_sections(file_path: Path) -> list[dict[str, str]]:
    raw = _nfc(file_path.read_text(encoding="utf-8"))
    body = _split_frontmatter_body(raw)
    matches = list(_CHUNK_HEAD_RE.finditer(body))
    if not matches:
        return []
    current_chapter = ""
    records: list[dict[str, str]] = []
    for idx, m in enumerate(matches):
        title = m.group(1).strip()
        start = m.end()
        end = matches[idx + 1].start() if idx + 1 < len(matches) else len(body)
        content = body[start:end].strip()
        if not content:
            continue
        ch_m = _CHAPTER_RE.search(content)
        if ch_m:
            current_chapter = f"Chương {ch_m.group(1)}"
        hs_codes = _HS_CODE_RE.findall(content)
        hs_str = ", ".join(dict.fromkeys(hs_codes[:12]))
        cid_raw = f"{file_path.name}::{idx}::{title}"
        cid = hashlib.sha256(cid_raw.encode("utf-8")).hexdigest()[:20]
        records.append({
            "chunk_id": cid,
            "hs_code": hs_str,
            "chapter": current_chapter,
            "title": title,
            "content": content,
            "content_ascii": _to_ascii(f"{title} {hs_str} {content}"),
            "source_file": file_path.name,
        })
    return records


def ingest_hs_catalog_file(
    db: DualDatabaseAdapter,
    file_path: Path,
    *,
    force: bool = False,
    batch_size: int = 500,
) -> dict[str, Any]:
    """Incrementally ingest danh_muc_ma_hs_code.md into sales_hs_catalog + FTS5."""
    apply_sales_migration(db)
    t0 = time.perf_counter()
    st = file_path.stat()
    fname = file_path.name
    if not force:
        row = db.fetchone(
            "SELECT mtime_ns, size_bytes, chunks_count FROM sales_rag_file_manifest WHERE filename = ?",
            (fname,),
        )
        if row and int(row[0]) == int(st.st_mtime_ns) and int(row[1]) == int(st.st_size):
            return {
                "ok": True,
                "skipped": True,
                "filename": fname,
                "chunks_count": int(row[2]),
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }

    records = _extract_hs_sections(file_path)
    now = datetime.now().isoformat(timespec="seconds")
    bsz = max(50, int(batch_size or 500))

    with db.connect() as conn:
        cur = conn.cursor()
        cur.execute(db._adapt_sql("DELETE FROM sales_hs_catalog WHERE source_file = ?"), (fname,))
        if not db.is_postgres:
            cur.execute("DELETE FROM sales_hs_catalog_fts")
        for i in range(0, len(records), bsz):
            batch = records[i : i + bsz]
            cur.executemany(
                db._adapt_sql(
                    """
                    INSERT INTO sales_hs_catalog
                    (chunk_id, hs_code, chapter, title, content, content_ascii, source_file, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(chunk_id) DO UPDATE SET
                        hs_code = excluded.hs_code,
                        chapter = excluded.chapter,
                        title = excluded.title,
                        content = excluded.content,
                        content_ascii = excluded.content_ascii,
                        updated_at = excluded.updated_at
                    """
                ),
                [
                    (r["chunk_id"], r["hs_code"], r["chapter"], r["title"], r["content"], r["content_ascii"], r["source_file"], now)
                    for r in batch
                ],
            )
            if not db.is_postgres:
                cur.executemany(
                    "INSERT INTO sales_hs_catalog_fts (chunk_id, hs_code, title, content, content_ascii) VALUES (?, ?, ?, ?, ?)",
                    [(r["chunk_id"], r["hs_code"], r["title"], r["content"], r["content_ascii"]) for r in batch],
                )
        cur.execute(
            db._adapt_sql(
                """
                INSERT INTO sales_rag_file_manifest (filename, mtime_ns, size_bytes, doc_id, chunks_count, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(filename) DO UPDATE SET
                    mtime_ns = excluded.mtime_ns,
                    size_bytes = excluded.size_bytes,
                    doc_id = excluded.doc_id,
                    chunks_count = excluded.chunks_count,
                    updated_at = excluded.updated_at
                """
            ),
            (fname, int(st.st_mtime_ns), int(st.st_size), "danh_muc_ma_hs_code", len(records), now),
        )

    return {
        "ok": True,
        "skipped": False,
        "filename": fname,
        "chunks_count": len(records),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }
