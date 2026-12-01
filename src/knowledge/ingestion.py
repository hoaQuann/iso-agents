"""Pipeline nạp (Ingestion) tài liệu đa định dạng (MD, DOCX, PDF, XLSX) vào 6 kho tri thức RAG phân luồng."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.settings import PROJECT_ROOT, get_settings, load_yaml_config
from src.formatting.tcvn6909_validator import normalize_tcvn6909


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
        import fitz

        parts: list[str] = []
        with fitz.open(str(file_path)) as pdf:
            for page in pdf:
                parts.append(page.get_text("text"))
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
    """Tự động trích xuất metadata (standard_code, doc_type, tool_name...) từ tên file & nội dung."""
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


def init_rag_schema(conn: sqlite3.Connection) -> None:
    conn.execute(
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
    conn.execute("CREATE INDEX IF NOT EXISTS idx_rag_bucket ON rag_chunks(bucket)")
    conn.commit()


def ingest_all_knowledge_buckets(
    *,
    db_path: Path | None = None,
    router: GeminiRouter | None = None,
    clear_existing: bool = True,
) -> dict[str, int]:
    """Quét và nạp toàn bộ 6 thư mục kho tri thức phân luồng vào CSDL RAG cục bộ (SQLite)."""
    settings = get_settings()
    kb_cfg = load_yaml_config("knowledge_buckets.yaml")
    defaults = kb_cfg.get("retrieval_defaults", {})
    chunk_size = int(defaults.get("chunk_size_chars", 1200))
    overlap = int(defaults.get("chunk_overlap_chars", 200))

    target_db = db_path or settings.resolved_sqlite_path
    target_db.parent.mkdir(parents=True, exist_ok=True)
    llm_router = router or get_gemini_router()

    counts: dict[str, int] = {}
    with sqlite3.connect(str(target_db)) as conn:
        init_rag_schema(conn)
        if clear_existing:
            conn.execute("DELETE FROM rag_chunks")
            conn.commit()

        for bucket_id, bucket_info in kb_cfg.get("buckets", {}).items():
            src_dir = PROJECT_ROOT / bucket_info["source_dir"]
            src_dir.mkdir(parents=True, exist_ok=True)
            bucket_chunks = 0

            files = [
                f for f in sorted(src_dir.rglob("*"))
                if f.is_file() and f.suffix.lower() in (".md", ".txt", ".docx", ".pdf", ".xlsx")
            ]
            for fpath in files:
                raw_text = _read_document_text(fpath)
                chunks = _chunk_text(raw_text, chunk_size=chunk_size, overlap=overlap)
                if not chunks:
                    continue
                embeddings = llm_router.embed_texts(chunks)
                base_meta = _infer_metadata(fpath, bucket_id, raw_text[:600])

                for idx, (chunk_text, emb) in enumerate(zip(chunks, embeddings)):
                    cid = hashlib.sha1(f"{bucket_id}:{fpath.name}:{idx}:{chunk_text[:80]}".encode("utf-8")).hexdigest()[:20]
                    meta = {**base_meta, "chunk_index": idx}
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO rag_chunks
                        (chunk_id, bucket, source_file, chunk_index, content, metadata_json, embedding_json)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            cid,
                            bucket_id,
                            fpath.name,
                            idx,
                            chunk_text,
                            json.dumps(meta, ensure_ascii=False),
                            json.dumps(emb),
                        ),
                    )
                    bucket_chunks += 1
            conn.commit()
            counts[bucket_id] = bucket_chunks

    return counts


if __name__ == "__main__":
    result = ingest_all_knowledge_buckets()
    print("Kết quả nạp 6 kho tri thức phân luồng:")
    for bucket, cnt in result.items():
        print(f"  - {bucket}: {cnt} chunks")
