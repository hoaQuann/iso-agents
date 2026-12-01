"""Pipeline nạp (Ingestion) tài liệu đa định dạng (MD, DOCX, PDF, XLSX) vào 6 kho tri thức RAG phân luồng (SQLite & PostgreSQL)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.settings import PROJECT_ROOT, load_yaml_config
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter


def _read_document_text(file_path: Path) -> str:
    """Trích xuất văn bản sạch chuẩn TCVN 6909:2001 (NFC) từ MD, TXT, DOCX, PDF hoặc XLSX."""
    suffix = file_path.suffix.lower()
    if suffix in (".md", ".txt", ".yaml", ".yml", ".json"):
        return normalize_tcvn6909(file_path.read_text(encoding="utf-8", errors="ignore"))

    if suffix == ".docx":
        from docx import Document

        doc = Document(str(file_path))
        parts = [p.text for p in doc.paragraphs if p.text.strip()]
        for tbl in doc.tables:
            for row in tbl.rows:
                row_text = " | ".join(cell.text.strip() for cell in row.cells)
                if row_text.strip(" |"):
                    parts.append(row_text)
        return normalize_tcvn6909("\n".join(parts))

    if suffix == ".pdf":
        # Ưu tiên Docling (nếu bật trên Docker Backend nặng) -> PyMuPDF -> pypdf
        try:
            from docling.document_converter import DocumentConverter  # type: ignore

            conv = DocumentConverter().convert(str(file_path))
            md_text = conv.document.export_to_markdown()
            if md_text and md_text.strip():
                return normalize_tcvn6909(md_text)
        except Exception:
            pass

        try:
            import pymupdf  # type: ignore

            with pymupdf.open(str(file_path)) as pdf:
                parts = [page.get_text("text") for page in pdf]
            return normalize_tcvn6909("\n".join(parts))
        except Exception:
            pass

        from pypdf import PdfReader

        reader = PdfReader(str(file_path))
        parts = [page.extract_text() or "" for page in reader.pages]
        return normalize_tcvn6909("\n".join(parts))

    if suffix == ".xlsx":
        import openpyxl

        wb = openpyxl.load_workbook(str(file_path), data_only=True)
        parts = []
        for sheet in wb.sheetnames:
            ws = wb[sheet]
            parts.append(f"[Sheet: {sheet}]")
            for row in ws.iter_rows(values_only=True):
                vals = [str(v).strip() for v in row if v is not None and str(v).strip()]
                if vals:
                    parts.append(" | ".join(vals))
        return normalize_tcvn6909("\n".join(parts))

    return ""


def _chunk_text(text: str, chunk_size: int = 1200, overlap: int = 200) -> list[str]:
    """Chia văn bản thông minh ưu tiên cắt theo ranh giới đoạn/đề mục."""
    if not text.strip():
        return []
    paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
    chunks: list[str] = []
    cur = ""
    for para in paragraphs:
        if len(cur) + len(para) + 2 <= chunk_size:
            cur = f"{cur}\n\n{para}".strip()
        else:
            if cur:
                chunks.append(cur)
            if len(para) <= chunk_size:
                cur = para
            else:
                start = 0
                while start < len(para):
                    end = min(len(para), start + chunk_size)
                    chunks.append(para[start:end].strip())
                    if end >= len(para):
                        break
                    start = max(0, end - overlap)
                cur = ""
    if cur:
        chunks.append(cur)
    return chunks


def _infer_metadata(file_path: Path, bucket_id: str, text_preview: str) -> dict[str, Any]:
    name_upper = file_path.stem.upper()
    meta: dict[str, Any] = {
        "bucket": bucket_id,
        "source_file": file_path.name,
        "relative_path": str(file_path.relative_to(PROJECT_ROOT)) if file_path.is_relative_to(PROJECT_ROOT) else str(file_path),
    }
    for code in ("ISO 9001", "ISO 14001", "ISO 45001", "ISO 22000", "HACCP", "ISO 17025", "ISO 27001", "ISO 19011", "TCVN 6909"):
        compact = code.replace(" ", "_")
        if code in text_preview.upper() or compact in name_upper or code.replace(" ", "") in name_upper:
            meta.setdefault("standards", []).append(code)
    for tool in ("5S", "KAIZEN", "LEAN", "KPI", "MFCA", "TPM", "SIX SIGMA"):
        if tool in name_upper or tool in text_preview.upper():
            meta.setdefault("tools", []).append(tool)
    return meta


def init_rag_schema(db: DualDatabaseAdapter) -> None:
    with db.connect() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS rag_chunks (
                chunk_id TEXT PRIMARY KEY,
                bucket TEXT NOT NULL,
                source_file TEXT NOT NULL,
                chunk_index INTEGER NOT NULL,
                content TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                embedding_json TEXT NOT NULL
            )
            """
        )
        cur.execute("CREATE INDEX IF NOT EXISTS idx_rag_bucket ON rag_chunks(bucket)")


def ingest_single_file_to_bucket(
    file_path: Path,
    bucket_id: str,
    *,
    db: DualDatabaseAdapter | None = None,
    router: GeminiRouter | None = None,
) -> int:
    """Nạp 1 tệp tài liệu người dùng tải lên web trực tiếp vào đúng kho tri thức phân luồng (lưu bền vững trong DB)."""
    kb_cfg = load_yaml_config("knowledge_buckets.yaml")
    if bucket_id not in kb_cfg.get("buckets", {}):
        raise ValueError(f"Kho tri thức '{bucket_id}' không hợp lệ.")
    defaults = kb_cfg.get("retrieval_defaults", {})
    chunk_size = int(defaults.get("chunk_size_chars", 1200))
    overlap = int(defaults.get("chunk_overlap_chars", 200))

    adapter = db or DualDatabaseAdapter()
    init_rag_schema(adapter)
    llm_router = router or get_gemini_router()

    raw_text = _read_document_text(file_path)
    chunks = _chunk_text(raw_text, chunk_size=chunk_size, overlap=overlap)
    if not chunks:
        return 0

    embeddings = llm_router.embed_texts(chunks)
    base_meta = _infer_metadata(file_path, bucket_id, raw_text[:600])

    for idx, (chunk_text, emb) in enumerate(zip(chunks, embeddings)):
        cid = hashlib.sha1(f"{bucket_id}:{file_path.name}:{idx}:{chunk_text[:80]}".encode("utf-8")).hexdigest()[:20]
        meta = {**base_meta, "chunk_index": idx}
        adapter.execute(
            """
            INSERT INTO rag_chunks
            (chunk_id, bucket, source_file, chunk_index, content, metadata_json, embedding_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chunk_id) DO UPDATE SET
                content = excluded.content,
                metadata_json = excluded.metadata_json,
                embedding_json = excluded.embedding_json
            """,
            (
                cid,
                bucket_id,
                file_path.name,
                idx,
                chunk_text,
                json.dumps(meta, ensure_ascii=False),
                json.dumps(emb),
            ),
        )
    return len(chunks)


def ingest_all_knowledge_buckets(
    *,
    db_path: Path | None = None,
    db: DualDatabaseAdapter | None = None,
    router: GeminiRouter | None = None,
    clear_existing: bool = True,
) -> dict[str, int]:
    """Quét và nạp toàn bộ 6 thư mục kho tri thức phân luồng vào SQLite cục bộ hoặc PostgreSQL trên Vercel."""
    kb_cfg = load_yaml_config("knowledge_buckets.yaml")
    adapter = db or (DualDatabaseAdapter(database_url="", sqlite_path=db_path) if db_path else DualDatabaseAdapter())
    llm_router = router or get_gemini_router()

    init_rag_schema(adapter)
    if clear_existing:
        adapter.execute("DELETE FROM rag_chunks")

    counts: dict[str, int] = {}
    for bucket_id, bucket_info in kb_cfg.get("buckets", {}).items():
        src_dir = PROJECT_ROOT / bucket_info["source_dir"]
        if not src_dir.exists():
            counts[bucket_id] = 0
            continue
        bucket_chunks = 0
        files = [
            f for f in sorted(src_dir.rglob("*"))
            if f.is_file() and f.suffix.lower() in (".md", ".txt", ".docx", ".pdf", ".xlsx")
        ]
        for fpath in files:
            bucket_chunks += ingest_single_file_to_bucket(fpath, bucket_id, db=adapter, router=llm_router)
        counts[bucket_id] = bucket_chunks

    return counts


if __name__ == "__main__":
    result = ingest_all_knowledge_buckets()
    print("Kết quả nạp 6 kho tri thức phân luồng:")
    for bucket, cnt in result.items():
        print(f"  - {bucket}: {cnt} chunks")
