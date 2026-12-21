"""Dual-Track ingestion script for iso-sales-advisor-agent knowledge docs.

- Track 1 (HS Code 3.62 MB): `danh_muc_ma_hs_code.md` -> `sales_hs_catalog_fts` (isolated!).
- Track 2 (7 legal/methodology docs): routed into the 7 core RAG buckets via standard ingestion.

Usage:
    uv run python scripts/ingest_sales_rag_docs.py --hs-only
    uv run python scripts/ingest_sales_rag_docs.py --rag-only --dry-run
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

RAG_DOC_BUCKET_MAP: dict[str, str] = {
    "giao_trinh_nscl_dh_bach_khoa.md": "kb_productivity_tools",
    "hang_nhap_khau_hop_quy_kiem_tra_nha_nuoc_2026.md": "kb_conformity_regulations",
    "phan_loai_ma_hs_va_hang_hoa_nhom_2_hop_quy.md": "kb_conformity_regulations",
    "tieu_chuan_phap_ly_nong_nghiep_vietgap_huu_co_2026.md": "kb_conformity_regulations",
    "phap_ly_an_toan_thuc_pham_ghp_haccp_2026.md": "kb_vietnam_laws",
    "phap_ly_chung_chat_luong_sphh_moi_truong_2026.md": "kb_vietnam_laws",
    "sample_luat_78_2025_qh15_rag.md": "kb_vietnam_laws",
}


def _ingest_non_hs_docs(db: DualDatabaseAdapter, source_dir: Path, *, dry_run: bool) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    if not dry_run:
        from src.knowledge.ingestion import ingest_text_to_bucket

    for fname, bucket in RAG_DOC_BUCKET_MAP.items():
        fp = source_dir / fname
        if not fp.is_file():
            results.append({"file": fname, "bucket": bucket, "status": "missing"})
            continue
        existing = db.fetchone("SELECT COUNT(*) FROM rag_chunks WHERE source_file = ?", (fname,))
        if existing and int(existing[0]) > 0:
            results.append({"file": fname, "bucket": bucket, "status": "skipped_exists", "chunks": int(existing[0])})
            continue
        if dry_run:
            results.append({"file": fname, "bucket": bucket, "status": "would_ingest", "size_bytes": fp.stat().st_size})
            continue
        txt = fp.read_text(encoding="utf-8")
        cnt = ingest_text_to_bucket(txt, bucket=bucket, source_file=fname, db=db)
        results.append({"file": fname, "bucket": bucket, "status": "ingested", "chunks": int(cnt)})
    return results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Dual-Track ingest for Sales HS Catalog FTS5 & 7 RAG docs.")
    parser.add_argument("--source-dir", default=str(DEFAULT_SOURCE_DIR))
    parser.add_argument("--db", default="data/iso_agent.db")
    parser.add_argument("--hs-only", action="store_true")
    parser.add_argument("--rag-only", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)

    source_dir = Path(args.source_dir)
    db_path = Path(args.db)
    if not db_path.is_absolute():
        db_path = PROJECT_ROOT / db_path
    db = DualDatabaseAdapter(database_url="", sqlite_path=db_path)

    rag_before = db.fetchone("SELECT COUNT(*) FROM rag_chunks")
    out: dict[str, Any] = {"rag_chunks_before": int(rag_before[0]) if rag_before else 0}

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

    if not args.hs_only:
        out["rag_docs"] = _ingest_non_hs_docs(db, source_dir, dry_run=args.dry_run)

    rag_after = db.fetchone("SELECT COUNT(*) FROM rag_chunks")
    out["rag_chunks_after"] = int(rag_after[0]) if rag_after else 0
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
