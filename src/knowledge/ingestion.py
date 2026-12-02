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
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS drive_sync_registry (
                drive_file_id TEXT PRIMARY KEY,
                file_path TEXT NOT NULL,
                bucket TEXT NOT NULL,
                content_sha256 TEXT NOT NULL,
                chunks_count INTEGER NOT NULL DEFAULT 0,
                synced_at TEXT NOT NULL
            )
            """
        )


def _infer_legal_domain(path_hint: str, text_preview: str) -> str:
    combined = f"{path_hint} {text_preview[:1200]}".lower()
    if any(k in combined for k in ("môi trường", "moi_truong", "14001", "btnmt", "chất thải", "72/2020")):
        return "environmental"
    if any(k in combined for k in ("an toàn lao động", "atvsld", "45001", "pccc", "84/2015", "44/2016")):
        return "ohs_safety"
    if any(k in combined for k in ("an toàn thực phẩm", "attp", "22000", "haccp", "15/2018", "55/2010")):
        return "food_safety"
    if any(k in combined for k in ("hợp chuẩn", "hợp quy", "hop_chuan", "hop_quy", "bkhcn", "28/2012", "02/2017", "qcvn", "68/2006")):
        return "conformity"
    if any(k in combined for k in ("văn thư", "van_thu", "30/2020", "lưu trữ")):
        return "document_admin"
    return "general"


def classify_document_to_bucket(
    *,
    path_hint: str = "",
    file_name: str = "",
    text_preview: str = "",
    asset_role: str = "",
) -> str:
    """Phân loại khoa học tự động 1 tài liệu vào đúng 1 trong 7 kho tri thức RAG dựa trên 3 Trụ cột Drive + nội dung."""
    path_low = f"{path_hint} {file_name}".lower()
    content_low = text_preview[:2500].lower()

    # Tầng 0: Ưu tiên tuyệt đối Trụ cột 03 (Văn bản Pháp luật Việt Nam)
    if asset_role == "vietnam_law":
        if "02_quy_chuan_ky_thuat_qcvn" in path_low or file_name.upper().startswith("QCVN_"):
            return "kb_conformity_regulations"
        return "kb_vietnam_laws"

    # Tầng 1: Ưu tiên khớp chính xác nhánh thư mục / tên mã tài liệu theo ngữ nghĩa (không khớp cứng số thứ tự thư mục)
    path_rules: list[tuple[str, tuple[str, ...]]] = [
        ("kb_formatting_tcvn6909", ("6909", "tcvn6909", "tcvn_6909", "banner", "trinh_bay", "formatting", "dinh_dang")),
        ("kb_vietnam_laws", ("van_ban_phap_luat", "phap_luat", "luat_", "nd_", "tt_", "nghi_dinh", "thong_tu", "nđ-cp", "tt-bkhcn", "tt-btnmt")),
        ("kb_training_audit", ("dao_tao", "training", "19011", "danh_gia_noi_bo", "hoc_vien", "diem_danh", "dt-iso")),
        ("kb_conformity_regulations", ("hop_chuan", "hop_quy", "qcvn", "cong_bo", "hs-hchq", "pt5", "pt7", "tt28", "tt02", "tieu_chuan_san_pham")),
        ("kb_productivity_tools", ("cong_cu_nscl", "nscl", "5s", "kaizen", "lean", "kpi", "mfca", "tpm", "six_sigma", "qt-nscl")),
        ("kb_doc_control_and_ims", ("he_thong_ims", "doc_control", "ims", "hls", "annex_sl", "tich_hop", "kiem_soat_tai_lieu", "st-ims", "qt-ims")),
        ("kb_iso_standards", ("iso_standards", "iso_goc", "iso_9001", "iso_14001", "iso_45001", "iso_22000", "9001", "14001", "45001", "22000", "haccp", "17025", "27001", "50001", "iatf", "qt-sx", "hira")),
    ]
    for bucket_id, tokens in path_rules:
        if any(tok in path_low for tok in tokens):
            return bucket_id

    # Tầng 2: Chấm điểm theo trigger_keywords trong configs/knowledge_buckets.yaml trên nội dung văn bản
    kb_cfg = load_yaml_config("knowledge_buckets.yaml")
    best_bucket = "kb_iso_standards"
    best_score = 0
    combined = f"{path_low} {content_low}"
    for bucket_id, info in kb_cfg.get("buckets", {}).items():
        kws = info.get("trigger_keywords", [])
        score = sum(2 if str(kw).lower() in path_low else 1 for kw in kws if str(kw).lower() in combined)
        if score > best_score:
            best_score = score
            best_bucket = bucket_id
    return best_bucket


def ingest_text_to_bucket(
    *,
    raw_text: str,
    source_name: str,
    bucket_id: str,
    extra_metadata: dict[str, Any] | None = None,
    db: DualDatabaseAdapter | None = None,
    router: GeminiRouter | None = None,
) -> int:
    """Chuẩn hóa TCVN 6909:2001, cắt chunk, tạo embedding và nạp trực tiếp 1 chuỗi văn bản vào kho RAG đích."""
    kb_cfg = load_yaml_config("knowledge_buckets.yaml")
    if bucket_id not in kb_cfg.get("buckets", {}):
        raise ValueError(f"Kho tri thức '{bucket_id}' không hợp lệ.")
    defaults = kb_cfg.get("retrieval_defaults", {})
    chunk_size = int(defaults.get("chunk_size_chars", 1200))
    overlap = int(defaults.get("chunk_overlap_chars", 200))

    adapter = db or DualDatabaseAdapter()
    init_rag_schema(adapter)
    llm_router = router or get_gemini_router()

    clean_text = normalize_tcvn6909(raw_text)
    chunks = _chunk_text(clean_text, chunk_size=chunk_size, overlap=overlap)
    if not chunks:
        return 0

    embeddings = llm_router.embed_texts(chunks)
    # Xóa chunk cũ cùng (bucket, source_file) nếu cập nhật lại tài liệu trùng tên
    adapter.execute("DELETE FROM rag_chunks WHERE bucket = ? AND source_file = ?", (bucket_id, source_name))

    base_meta: dict[str, Any] = {
        "bucket": bucket_id,
        "source_file": source_name,
        **(extra_metadata or {}),
    }
    for idx, (chunk_text, emb) in enumerate(zip(chunks, embeddings)):
        cid = hashlib.sha1(f"{bucket_id}:{source_name}:{idx}:{chunk_text[:80]}".encode("utf-8")).hexdigest()[:20]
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
                source_name,
                idx,
                chunk_text,
                json.dumps(meta, ensure_ascii=False),
                json.dumps(emb),
            ),
        )
    return len(chunks)


def sync_drive_folder_to_rag(
    folder_link_or_id: str = "",
    *,
    override_bucket: str | None = None,
    sync_scope: str = "auto",
    force_resync: bool = False,
    max_depth: int = 5,
    db: DualDatabaseAdapter | None = None,
    router: GeminiRouter | None = None,
) -> dict[str, Any]:
    """Đọc toàn bộ sơ đồ cây thư mục Google Drive (3 Trụ cột) -> Tự bỏ qua _HET_HIEU_LUC & 99_DAU_RA -> Nạp bền vững vào 7 kho RAG.
    - sync_scope='standards_and_laws': Chỉ nạp Trụ cột 02 (Tiêu chuẩn/PP) & Trụ cột 03 (Pháp luật VN), giữ Trụ cột 01 riêng làm file Mẫu.
    - sync_scope='all_except_ignored': Nạp cả Trụ cột 01 + 02 + 03 (vẫn chặn _HET_HIEU_LUC & 99_DU_AN_KHACH_HANG_DAU_RA).
    - sync_scope='auto': Nếu cây có Trụ cột 02/03 thì ưu tiên chỉ nạp 02 & 03 (chống rò rỉ tên DN mẫu cũ); ngược lại nạp toàn bộ file hợp lệ.
    """
    from datetime import datetime
    from src.protocols.mcp_client import DriveMCPClient
    from src.tools.drive_tree_tools import classify_drive_asset_role

    adapter = db or DualDatabaseAdapter()
    init_rag_schema(adapter)
    llm_router = router or get_gemini_router()
    drive = DriveMCPClient()

    tree = drive.get_directory_tree(max_depth=max_depth, folder_id_override=folder_link_or_id)
    file_nodes = [n for n in tree.get("nodes", []) if n.get("kind") == "file"]

    has_pillar_2_or_3 = any(
        (n.get("asset_role") or classify_drive_asset_role(str(n.get("path", "")), str(n.get("name", ""))))
        in ("standard_methodology", "vietnam_law")
        for n in file_nodes
    )
    effective_scope = sync_scope
    if sync_scope == "auto":
        effective_scope = "standards_and_laws" if (has_pillar_2_or_3 and not override_bucket) else "all_except_ignored"

    synced_files: list[dict[str, Any]] = []
    skipped_files: list[dict[str, Any]] = []
    failed_files: list[dict[str, Any]] = []
    chunks_per_bucket: dict[str, int] = {}

    for node in file_nodes:
        fid = str(node["id"])
        rel_path = str(node.get("path", node.get("name", "")))
        fname = str(node.get("name", fid))
        asset_role = str(node.get("asset_role") or classify_drive_asset_role(rel_path, fname))

        # 1. Tuyệt đối chặn thư mục _HET_HIEU_LUC/ và 99_DU_AN_KHACH_HANG_DAU_RA/
        if asset_role == "ignored":
            skipped_files.append(
                {
                    "file": rel_path,
                    "asset_role": "ignored",
                    "reason": "Tự động bỏ qua (_HET_HIEU_LUC hoặc 99_DU_AN_KHACH_HANG_DAU_RA)",
                }
            )
            continue

        # 2. Nếu chỉ nạp Trụ cột 02 & 03 -> giữ nguyên file Mẫu Trụ cột 01 cho Drive Navigator (không trộn tên DN mẫu cũ vào RAG)
        if effective_scope == "standards_and_laws" and asset_role == "template":
            skipped_files.append(
                {
                    "file": rel_path,
                    "asset_role": "template",
                    "reason": "Giữ riêng tại Trụ cột 01 (Tài liệu Mẫu cho Drive Navigator, không trộn vào RAG chuẩn)",
                }
            )
            continue

        try:
            local_file = drive.download_file_to_local(fid)
            if local_file is None or not Path(local_file).exists():
                skipped_files.append({"file": rel_path, "asset_role": asset_role, "reason": "Định dạng không hỗ trợ trích xuất văn bản"})
                continue

            raw_text = _read_document_text(Path(local_file))
            if not raw_text.strip():
                skipped_files.append({"file": rel_path, "asset_role": asset_role, "reason": "File không có nội dung văn bản"})
                continue

            content_hash = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
            target_bucket = override_bucket or classify_document_to_bucket(
                path_hint=rel_path,
                file_name=fname,
                text_preview=raw_text[:2500],
                asset_role=asset_role,
            )

            existing = adapter.fetchone(
                "SELECT bucket, content_sha256, chunks_count FROM drive_sync_registry WHERE drive_file_id = ?",
                (fid,),
            )
            if (
                not force_resync
                and existing is not None
                and str(existing[0]) == target_bucket
                and str(existing[1]) == content_hash
            ):
                skipped_files.append({"file": rel_path, "asset_role": asset_role, "bucket": target_bucket, "reason": "Không thay đổi (đã đồng bộ trước đó)"})
                continue

            if existing is not None and str(existing[0]) != target_bucket:
                adapter.execute(
                    "DELETE FROM rag_chunks WHERE bucket = ? AND source_file = ?",
                    (str(existing[0]), rel_path),
                )

            extra_meta: dict[str, Any] = {
                "origin": "google_drive_sync",
                "asset_role": asset_role,
                "drive_file_id": fid,
                "drive_path": rel_path,
            }
            if asset_role == "vietnam_law":
                extra_meta["legal_domain"] = _infer_legal_domain(rel_path, raw_text[:1200])
                extra_meta["effective_status"] = "in_force"

            added = ingest_text_to_bucket(
                raw_text=raw_text,
                source_name=rel_path,
                bucket_id=target_bucket,
                extra_metadata=extra_meta,
                db=adapter,
                router=llm_router,
            )

            now = datetime.now().isoformat(timespec="seconds")
            adapter.execute(
                """
                INSERT INTO drive_sync_registry
                (drive_file_id, file_path, bucket, content_sha256, chunks_count, synced_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(drive_file_id) DO UPDATE SET
                    file_path = excluded.file_path,
                    bucket = excluded.bucket,
                    content_sha256 = excluded.content_sha256,
                    chunks_count = excluded.chunks_count,
                    synced_at = excluded.synced_at
                """,
                (fid, rel_path, target_bucket, content_hash, added, now),
            )

            chunks_per_bucket[target_bucket] = chunks_per_bucket.get(target_bucket, 0) + added
            synced_files.append({"file": rel_path, "asset_role": asset_role, "bucket": target_bucket, "chunks_added": added})
        except Exception as exc:
            failed_files.append({"file": rel_path, "asset_role": asset_role, "error": str(exc)})

    return {
        "status": "completed",
        "drive_mode": tree.get("mode", "local"),
        "root": tree.get("root", ""),
        "effective_scope": effective_scope,
        "total_scanned_files": len(file_nodes),
        "synced_count": len(synced_files),
        "skipped_count": len(skipped_files),
        "failed_count": len(failed_files),
        "chunks_per_bucket": chunks_per_bucket,
        "synced_files": synced_files,
        "skipped_files": skipped_files,
        "failed_files": failed_files,
        "ascii_tree": tree.get("ascii_tree", ""),
    }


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
