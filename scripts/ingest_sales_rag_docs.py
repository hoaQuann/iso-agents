"""Dual-Track ingestion script for iso-sales-advisor-agent knowledge docs.

- Track 1 (HS Code 3.62 MB): `danh_muc_ma_hs_code.md` -> `sales_hs_catalog_fts` (isolated!).
- Track 2 (7 legal/methodology docs): routed into the core RAG buckets via `ingest_text_to_bucket`.

Usage:
    python scripts/ingest_sales_rag_docs.py --hs-only
    python scripts/ingest_sales_rag_docs.py --rag-only --dry-run
    python scripts/ingest_sales_rag_docs.py --rag-only --force
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.knowledge.db_adapter import DualDatabaseAdapter  # noqa: E402
from src.sales.hs_catalog_fts import ingest_hs_catalog_file  # noqa: E402

DEFAULT_SOURCE_DIR = Path(
    r"C:\Users\hoang\.gemini\antigravity\scratch\iso-sales-advisor-agent\knowledge_base\rag_docs"
)
HS_FILENAME = "danh_muc_ma_hs_code.md"

RAG_DOC_BUCKET_DIRS: dict[str, tuple[str, str]] = {
    "giao_trinh_nscl_dh_bach_khoa.md": ("kb_productivity_tools", "02_productivity_tools"),
    "hang_nhap_khau_hop_quy_kiem_tra_nha_nuoc_2026.md": ("kb_conformity_regulations", "03_conformity_regulations"),
    "phan_loai_ma_hs_va_hang_hoa_nhom_2_hop_quy.md": ("kb_conformity_regulations", "03_conformity_regulations"),
    "tieu_chuan_phap_ly_nong_nghiep_vietgap_huu_co_2026.md": ("kb_conformity_regulations", "03_conformity_regulations"),
    "phap_ly_an_toan_thuc_pham_ghp_haccp_2026.md": ("kb_vietnam_laws", "07_vietnam_laws"),
    "phap_ly_chung_chat_luong_sphh_moi_truong_2026.md": ("kb_vietnam_laws", "07_vietnam_laws"),
    "sample_luat_78_2025_qh15_rag.md": ("kb_vietnam_laws", "07_vietnam_laws"),
}

RAG_DOC_BUCKET_MAP: dict[str, str] = {k: v[0] for k, v in RAG_DOC_BUCKET_DIRS.items()}


def _resolve_rag_source_path(
    fname: str,
    bucket_subdir: str,
    source_dir: Path,
    *,
    source_dir_overridden: bool,
) -> Path | None:
    local_bucket_path = PROJECT_ROOT / "knowledge_base" / bucket_subdir / fname
    override_path = source_dir / fname
    fallback_path = DEFAULT_SOURCE_DIR / fname
    candidates = (
        [override_path, local_bucket_path, fallback_path]
        if source_dir_overridden
        else [local_bucket_path, override_path, fallback_path]
    )
    for cand in candidates:
        if cand.is_file():
            return cand
    return None


def _count_existing_chunks(db: DualDatabaseAdapter, bucket: str, fname: str) -> int:
    try:
        row = db.fetchone(
            "SELECT COUNT(*) FROM rag_chunks WHERE bucket = ? AND source_file = ?",
            (bucket, fname),
        )
        return int(row[0]) if row else 0
    except Exception:
        return 0


def _count_total_rag_chunks(db: DualDatabaseAdapter) -> int:
    try:
        row = db.fetchone("SELECT COUNT(*) FROM rag_chunks")
        return int(row[0]) if row else 0
    except Exception:
        return 0


def _delete_scoped_chunks(db: DualDatabaseAdapter, bucket: str, fname: str) -> None:
    """Delete ONLY chunks belonging to `(bucket, fname)` — never bulk delete or clear_existing."""
    with db.connect() as conn:
        cur = conn.cursor()
        if not db.is_postgres:
            try:
                cur.execute(
                    "DELETE FROM rag_chunks_fts WHERE bucket = ? AND source_file = ?",
                    (bucket, fname),
                )
            except Exception:
                pass
        cur.execute(
            db._adapt_sql("DELETE FROM rag_chunks WHERE bucket = ? AND source_file = ?"),
            (bucket, fname),
        )


def _preflight_non_hash_router(*, allow_hash_fallback: bool) -> tuple[Any, str | None]:
    from src.core.llm_router import get_gemini_router

    router = get_gemini_router()
    if allow_hash_fallback:
        return router, None
    if getattr(router, "is_dry_run", False):
        return router, (
            "Aborted non-dry-run RAG ingestion: active router is in dry-run/offline mode "
            "(would produce hash_fallback_* vectors). Pass --allow-hash-fallback on a temp DB to override."
        )
    router.embed_texts(["Kiểm tra vector ngữ nghĩa thực trước khi nạp Sales RAG."])
    emb_model = str(getattr(router, "last_embedding_model_used", "") or "")
    if not emb_model or emb_model.startswith("hash_fallback"):
        return router, (
            f"Aborted non-dry-run RAG ingestion: embedding fell back to '{emb_model or 'unknown'}'. "
            "Activate Ollama bge-m3 or GEMINI_API_KEY, or pass --allow-hash-fallback on a temp DB."
        )
    return router, None


def _ingest_non_hs_docs(
    db: DualDatabaseAdapter,
    source_dir: Path,
    *,
    source_dir_overridden: bool,
    force: bool,
    dry_run: bool,
    allow_hash_fallback: bool,
) -> tuple[list[dict[str, Any]], str | None]:
    results: list[dict[str, Any]] = []
    router = None
    if not dry_run:
        from src.knowledge.ingestion import ingest_text_to_bucket, init_rag_schema

        router, err = _preflight_non_hash_router(allow_hash_fallback=allow_hash_fallback)
        if err:
            return results, err
        init_rag_schema(db)

    for fname, (bucket, bucket_subdir) in RAG_DOC_BUCKET_DIRS.items():
        fp = _resolve_rag_source_path(
            fname,
            bucket_subdir,
            source_dir,
            source_dir_overridden=source_dir_overridden,
        )
        if fp is None:
            results.append({"file": fname, "bucket": bucket, "status": "missing"})
            continue

        existing_cnt = _count_existing_chunks(db, bucket, fname)
        if existing_cnt > 0 and not force:
            results.append(
                {
                    "file": fname,
                    "bucket": bucket,
                    "source_path": str(fp),
                    "status": "skipped_exists",
                    "chunks": existing_cnt,
                }
            )
            continue

        if dry_run:
            results.append(
                {
                    "file": fname,
                    "bucket": bucket,
                    "source_path": str(fp),
                    "status": "would_reingest" if (existing_cnt > 0 and force) else "would_ingest",
                    "existing_chunks": existing_cnt,
                    "size_bytes": fp.stat().st_size,
                }
            )
            continue

        if force and existing_cnt > 0:
            _delete_scoped_chunks(db, bucket, fname)

        txt = fp.read_text(encoding="utf-8")
        cnt = ingest_text_to_bucket(
            raw_text=txt,
            source_name=fname,
            bucket_id=bucket,
            db=db,
            router=router,
            caller_agent="librarian",
        )
        results.append(
            {
                "file": fname,
                "bucket": bucket,
                "source_path": str(fp),
                "status": "reingested" if (force and existing_cnt > 0) else "ingested",
                "chunks": int(cnt),
                "embedding_model": str(getattr(router, "last_embedding_model_used", "") or ""),
            }
        )
    return results, None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dual-Track ingest for Sales HS Catalog FTS5 & 7 RAG docs.")
    parser.add_argument("--source-dir", default=None)
    parser.add_argument("--db", default="data/iso_agent.db")
    parser.add_argument("--hs-only", action="store_true")
    parser.add_argument("--rag-only", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--allow-hash-fallback",
        action="store_true",
        help="Allow hash_fallback_* embeddings (for isolated temp DB tests only).",
    )
    args = parser.parse_args(argv)

    source_dir_overridden = args.source_dir is not None
    source_dir = Path(args.source_dir) if source_dir_overridden else DEFAULT_SOURCE_DIR
    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path
    db = DualDatabaseAdapter(database_url="", sqlite_path=db_path)

    rag_before = _count_total_rag_chunks(db)
    out: dict[str, Any] = {"rag_chunks_before": rag_before}

    if not args.rag_only:
        hs_path = source_dir / HS_FILENAME
        if hs_path.is_file():
            out["hs_catalog"] = (
                {"ok": True, "dry_run": True, "filename": HS_FILENAME, "size_bytes": hs_path.stat().st_size}
                if args.dry_run
                else ingest_hs_catalog_file(db, hs_path, force=args.force)
            )
        else:
            out["hs_catalog"] = {"ok": False, "error": f"Missing {hs_path}"}

    exit_code = 0
    if not args.hs_only:
        rag_docs_res, err = _ingest_non_hs_docs(
            db,
            source_dir,
            source_dir_overridden=source_dir_overridden,
            force=args.force,
            dry_run=args.dry_run,
            allow_hash_fallback=args.allow_hash_fallback,
        )
        out["rag_docs"] = rag_docs_res
        if err:
            out["ok"] = False
            out["error"] = err
            exit_code = 2

    out["rag_chunks_after"] = _count_total_rag_chunks(db)
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
