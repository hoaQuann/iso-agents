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
_FTS_TOKEN_RE = re.compile(r"[a-z0-9]+")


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


def _build_fts_match_expr(query: str) -> str:
    ascii_q = _to_ascii(query)
    raw_tokens = [tok for tok in _FTS_TOKEN_RE.findall(ascii_q) if len(tok) >= 2]
    # Keep up to 8 unique tokens to keep BM25 fast and safe from FTS5 syntax errors
    uniq = list(dict.fromkeys(raw_tokens))[:8]
    if not uniq:
        return ""
    return " OR ".join(f'"{tok}"*' for tok in uniq)


def search_hs_catalog(
    db: DualDatabaseAdapter,
    query: str,
    *,
    top_k: int = 8,
) -> list[dict[str, Any]]:
    """Fast BM25 FTS5 search over sales_hs_catalog_fts (with LIKE fallback)."""
    q = _nfc(query)
    if not q:
        return []
    limit = max(1, min(30, int(top_k or 8)))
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
                    (expr, limit),
                )
                return [
                    {
                        "chunk_id": str(r[0]),
                        "hs_code": str(r[1]),
                        "chapter": str(r[2]),
                        "title": _nfc(r[3]),
                        "content": _nfc(r[4])[:1200],
                        "score": round(abs(float(r[5] or 0.0)), 4),
                    }
                    for r in rows
                ]
            except Exception as exc:
                logger.debug("FTS5 HS catalog query failed, falling back to LIKE: %s", exc)

    like_pat = f"%{_to_ascii(q)[:60]}%"
    rows = db.fetchall(
        """
        SELECT chunk_id, hs_code, chapter, title, content
        FROM sales_hs_catalog
        WHERE content_ascii LIKE ? OR hs_code LIKE ?
        LIMIT ?
        """,
        (like_pat, f"%{q[:20]}%", limit),
    )
    return [
        {
            "chunk_id": str(r[0]),
            "hs_code": str(r[1]),
            "chapter": str(r[2]),
            "title": _nfc(r[3]),
            "content": _nfc(r[4])[:1200],
            "score": 1.0,
        }
        for r in rows
    ]
