"""Pipeline nạp (Ingestion) tài liệu đa định dạng (MD, DOCX, PDF chữ/scan, XLSX) qua Agent chuyển đổi Markdown (SK-13) vào 7 kho tri thức RAG phân luồng (SQLite & PostgreSQL)."""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
import re
from typing import Any

from src.agents.drive_markdown_agent import run_drive_file_to_markdown_agent
from src.core.llm_router import GeminiRouter, get_gemini_router
from src.core.settings import PROJECT_ROOT, load_yaml_config
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.tools.markdown_converter import (
    chunk_markdown_by_headings,
    convert_file_to_structured_markdown,
)

logger = logging.getLogger("iso_agent.ingestion")

_SEPARATOR_ONLY_RE = re.compile(r"^[\-\=\*_~•·\|\s\d\./\\:]+$")
_RUNNING_FOOTER_RE = re.compile(
    r"(?:©\s*.*20\d{2}|bản chuyển ngữ của sgs.*\d+\s*$|all rights reserved\.?\s*\d*\s*$)",
    flags=re.IGNORECASE,
)


def _is_toc_dotted_chunk(text: str) -> bool:
    txt = (text or "").strip()
    if len(txt) < 50:
        return False
    dot_ratio = (txt.count(".") + txt.count("…") * 3) / max(1, len(txt))
    if dot_ratio > 0.22:
        return True
    runs = len(re.findall(r"\.{5,}|…{3,}", txt))
    if runs >= 3:
        return True
    head_low = txt[:180].lower()
    if ("mục lục" in head_low or "muc luc" in head_low or "table of contents" in head_low) and runs >= 1:
        return True
    return False


def filter_noisy_rag_chunks(
    chunks: list[str],
    *,
    min_chars: int = 40,
) -> tuple[list[str], dict[str, int]]:
    """Lọc tự động chunk rác (Mục lục toàn dấu chấm, `---`, footer PDF ngắn, trùng lặp) trước khi tạo embedding."""
    stats = {"dropped_short": 0, "dropped_toc": 0, "dropped_footer": 0, "dropped_duplicate": 0}
    kept: list[str] = []
    seen_hashes: set[str] = set()
    for raw in chunks:
        txt = (raw or "").strip()
        if not txt or _SEPARATOR_ONLY_RE.match(txt):
            stats["dropped_short"] += 1
            continue
        if _is_toc_dotted_chunk(txt):
            stats["dropped_toc"] += 1
            continue
        if len(txt) < 120 and _RUNNING_FOOTER_RE.search(txt.replace("\n", " ")):
            stats["dropped_footer"] += 1
            continue
        if len(txt) < min_chars:
            stats["dropped_short"] += 1
            continue
        norm_key = hashlib.sha256(re.sub(r"\s+", " ", txt.lower()).encode("utf-8")).hexdigest()[:20]
        if norm_key in seen_hashes:
            stats["dropped_duplicate"] += 1
            continue
        seen_hashes.add(norm_key)
        kept.append(txt)

    # Lưới an toàn: nếu tài liệu ghi chú cực ngắn bị lọc sạch hết, giữ lại đoạn hợp lệ >= 10 ký tự (trừ TOC / separator)
    if not kept and chunks:
        for raw in chunks:
            txt = (raw or "").strip()
            if len(txt) >= 10 and (not _SEPARATOR_ONLY_RE.match(txt)) and (not _is_toc_dotted_chunk(txt)):
                kept.append(txt)
    return kept, stats


def _read_document_text(file_path: Path, router: GeminiRouter | None = None) -> str:
    """Chuyển đổi và trích xuất văn bản Markdown sạch chuẩn TCVN 6909:2001 (NFC) từ MD, TXT, DOCX, PDF (chữ & scan) hoặc XLSX."""
    return convert_file_to_structured_markdown(file_path, router=router).markdown_body


def _chunk_text(text: str, chunk_size: int = 1200, overlap: int = 200) -> list[str]:
    """Chia văn bản Markdown thông minh theo ranh giới đề mục (#, ##, ###) để không cắt đứt bảng biểu hoặc Điều luật."""
    return chunk_markdown_by_headings(text, chunk_size=chunk_size, overlap=overlap)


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


def _sync_rag_fts5_linear(db: DualDatabaseAdapter) -> None:
    """Đồng bộ bảng ảo `rag_chunks_fts` tuyến tính O(N), 0 khóa ghi khi đã khớp số dòng."""
    with db.connect() as conn:
        cur = conn.cursor()
        cur.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS rag_chunks_fts USING fts5(
                chunk_id UNINDEXED,
                bucket UNINDEXED,
                source_file,
                content,
                tokenize = 'unicode61 remove_diacritics 2'
            )
            """
        )
        rag_cnt = int((cur.execute("SELECT COUNT(*) FROM rag_chunks").fetchone() or (0,))[0] or 0)
        fts_cnt = int((cur.execute("SELECT COUNT(*) FROM rag_chunks_fts").fetchone() or (0,))[0] or 0)
        if rag_cnt == fts_cnt:
            return
        if fts_cnt == 0 and rag_cnt > 0:
            cur.execute(
                """
                INSERT INTO rag_chunks_fts (chunk_id, bucket, source_file, content)
                SELECT chunk_id, bucket, source_file, content FROM rag_chunks
                """
            )
            return
        existing_ids = {str(r[0]) for r in cur.execute("SELECT chunk_id FROM rag_chunks_fts").fetchall()}
        missing_rows = [
            row
            for row in cur.execute("SELECT chunk_id, bucket, source_file, content FROM rag_chunks").fetchall()
            if str(row[0]) not in existing_ids
        ]
        if missing_rows:
            cur.executemany(
                "INSERT INTO rag_chunks_fts (chunk_id, bucket, source_file, content) VALUES (?, ?, ?, ?)",
                missing_rows,
            )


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
    # P0.2: Theo dõi model & số chiều vector embedding để tránh trộn ngầm (256 vs 1024 vs 3072)
    db.ensure_column("rag_chunks", "embedding_model", "TEXT NOT NULL DEFAULT ''")
    db.ensure_column("rag_chunks", "embedding_dim", "INTEGER NOT NULL DEFAULT 0")

    # P1.1: Chỉ mục SQLite FTS5 khớp tiếng Việt KHÔNG DẤU (tuyến tính O(N), tránh O(N^2) giữ khóa ghi DB)
    if not db.is_postgres:
        try:
            _sync_rag_fts5_linear(db)
        except Exception as exc:
            logger.debug("Bỏ qua khởi tạo bảng ảo SQLite rag_chunks_fts (môi trường không hỗ trợ FTS5): %s", exc)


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
        ("kb_sales_playbook", ("sales_playbook", "09_sales_playbook", "hop_dong", "bao_gia", "pitch_deck", "pitchdeck", "phuong_phap_luan", "combo_ban_hang", "goi_san_pham")),
        ("kb_org_products", ("org_products", "08_org_products", "san_pham_to_chuc", "ho_so_nang_luc", "nang_luc_chi_dinh", "dich_vu_isocert")),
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
    caller_agent: str = "librarian",
) -> int:
    """Chuẩn hóa TCVN 6909:2001, cắt chunk, tạo embedding và nạp 1 chuỗi văn bản vào kho RAG đích (độc quyền Tầng 1 Thủ thư)."""
    from src.core.tier_architecture import assert_librarian_rag_write_access

    assert_librarian_rag_write_access(caller_agent)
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
    raw_chunks = chunk_markdown_by_headings(clean_text, chunk_size=chunk_size, overlap=overlap)
    chunks, drop_stats = filter_noisy_rag_chunks(raw_chunks)
    if any(drop_stats.values()):
        logger.info("Lọc nhiễu khi nạp '%s' (%s): giữ %d/%d chunks (%s)", source_name, bucket_id, len(chunks), len(raw_chunks), drop_stats)
    if not chunks:
        return 0

    embeddings = llm_router.embed_texts(chunks)
    emb_model = str(getattr(llm_router, "last_embedding_model_used", "") or "")

    # Guard chống hạ cấp im lặng: khi không dry-run mà embedding rơi về `hash_fallback_*`,
    # KHÔNG ghi đè các chunk hiện có đang dùng vector ngữ nghĩa thật (`ollama:*` / `gemini:*` / `llama_cpp:*`).
    if (not getattr(llm_router, "is_dry_run", False)) and emb_model.startswith("hash_fallback"):
        prev_sem_row = adapter.fetchone(
            """
            SELECT COUNT(*) FROM rag_chunks
            WHERE bucket = ? AND source_file = ?
              AND COALESCE(embedding_model, '') <> ''
              AND embedding_model NOT LIKE 'hash_fallback%'
            """,
            (bucket_id, source_name),
        )
        prev_sem_cnt = int((prev_sem_row or (0,))[0] or 0)
        if prev_sem_cnt > 0:
            logger.warning(
                "Bỏ qua ghi đè '%s' (%s): embedding mới bị hạ cấp về '%s' — giữ nguyên %d chunks vector ngữ nghĩa cũ.",
                source_name,
                bucket_id,
                emb_model,
                prev_sem_cnt,
            )
            return 0

    base_meta: dict[str, Any] = {
        "bucket": bucket_id,
        "source_file": source_name,
        **(extra_metadata or {}),
    }
    # Xóa cũ & ghi mới trong CÙNG 1 transaction nguyên tử (tránh mất dữ liệu giữa chừng & giảm overhead SQLite/PG)
    with adapter.connect() as conn:
        cur = conn.cursor()
        if not adapter.is_postgres:
            try:
                cur.execute(
                    "DELETE FROM rag_chunks_fts WHERE bucket = ? AND source_file = ?",
                    (bucket_id, source_name),
                )
            except Exception as exc:
                logger.debug("Không xóa được rag_chunks_fts cũ cho '%s': %s", source_name, exc)
        cur.execute(
            adapter._adapt_sql("DELETE FROM rag_chunks WHERE bucket = ? AND source_file = ?"),
            (bucket_id, source_name),
        )

        upsert_sql = adapter._adapt_sql(
            """
            INSERT INTO rag_chunks
            (chunk_id, bucket, source_file, chunk_index, content, metadata_json, embedding_json, embedding_model, embedding_dim)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chunk_id) DO UPDATE SET
                content = excluded.content,
                metadata_json = excluded.metadata_json,
                embedding_json = excluded.embedding_json,
                embedding_model = excluded.embedding_model,
                embedding_dim = excluded.embedding_dim
            """
        )
        seen_cids: set[str] = set()
        for idx, (chunk_text, emb) in enumerate(zip(chunks, embeddings)):
            cid = hashlib.sha1(f"{bucket_id}:{source_name}:{idx}:{chunk_text[:80]}".encode("utf-8")).hexdigest()[:20]
            emb_dim = len(emb)
            meta = {**base_meta, "chunk_index": idx, "embedding_model": emb_model, "embedding_dim": emb_dim}
            cur.execute(
                upsert_sql,
                (
                    cid,
                    bucket_id,
                    source_name,
                    idx,
                    chunk_text,
                    json.dumps(meta, ensure_ascii=False),
                    json.dumps(emb),
                    emb_model,
                    emb_dim,
                ),
            )
            if not adapter.is_postgres and cid not in seen_cids:
                seen_cids.add(cid)
                try:
                    cur.execute(
                        "INSERT INTO rag_chunks_fts (chunk_id, bucket, source_file, content) VALUES (?, ?, ?, ?)",
                        (cid, bucket_id, source_name, chunk_text),
                    )
                except Exception as exc:
                    logger.debug("Không cập nhật được rag_chunks_fts cho chunk '%s': %s", cid, exc)
    return len(chunks)


def sync_drive_folder_to_rag(
    folder_link_or_id: str = "",
    *,
    override_bucket: str | None = None,
    sync_scope: str = "auto",
    force_resync: bool = False,
    max_depth: int = 10,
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

            # Chạy Agent 8 (SK-13) chuyển đổi file nguồn -> Markdown chuẩn TCVN 6909:2001 kèm YAML Frontmatter
            conv_res = run_drive_file_to_markdown_agent(
                Path(local_file),
                drive_file_id=fid,
                rel_path=rel_path,
                asset_role=asset_role,
                target_bucket=override_bucket or "",
                bucket_classifier=lambda body, _rp=rel_path, _fn=fname, _ar=asset_role: classify_document_to_bucket(
                    path_hint=_rp,
                    file_name=_fn,
                    text_preview=body[:2500],
                    asset_role=_ar,
                ),
                legal_domain_classifier=lambda body, _rp=rel_path: _infer_legal_domain(_rp, body[:1200]),
                save_markdown_copy=True,
                router=llm_router,
            )
            if not conv_res.get("success") or not conv_res.get("markdown_body", "").strip():
                skipped_files.append(
                    {
                        "file": rel_path,
                        "asset_role": asset_role,
                        "modality_tag": conv_res.get("modality_tag", ""),
                        "reason": conv_res.get("routing_reason") or "File không có nội dung văn bản hoặc định dạng không hỗ trợ",
                    }
                )
                continue

            content_hash = str(conv_res["content_sha256"])
            target_bucket = str(conv_res["target_bucket"])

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
                if not adapter.is_postgres:
                    try:
                        adapter.execute(
                            "DELETE FROM rag_chunks_fts WHERE bucket = ? AND source_file = ?",
                            (str(existing[0]), rel_path),
                        )
                    except Exception as exc:
                        logger.debug("Bỏ qua xóa FTS5 cũ cho '%s': %s", rel_path, exc)
                adapter.execute(
                    "DELETE FROM rag_chunks WHERE bucket = ? AND source_file = ?",
                    (str(existing[0]), rel_path),
                )

            extra_meta: dict[str, Any] = {
                "origin": "google_drive_sync",
                "asset_role": asset_role,
                "drive_file_id": fid,
                "drive_path": rel_path,
                "modality_tag": conv_res.get("modality_tag", ""),
                "routed_llm_provider": conv_res.get("routed_llm_provider", ""),
                "auto_switched_provider": bool(conv_res.get("auto_switched_provider", False)),
                "converter_engine": conv_res["converter_engine"],
                "used_gemini_ocr": conv_res["used_gemini_ocr"],
                "ocr_is_complete": bool(conv_res.get("ocr_is_complete", True)),
                "ocr_missing_pages": list(conv_res.get("ocr_missing_pages") or []),
                "detected_references": conv_res["detected_references"],
                "saved_markdown_path": conv_res["saved_markdown_path"],
            }
            if asset_role == "vietnam_law":
                extra_meta["legal_domain"] = conv_res.get("legal_domain") or "general"
                extra_meta["effective_status"] = "in_force"

            ocr_is_complete = bool(conv_res.get("ocr_is_complete", True))
            ocr_missing_pages = list(conv_res.get("ocr_missing_pages") or [])
            md_doc_text = str(conv_res["markdown_document"])
            if conv_res.get("used_gemini_ocr") and not ocr_is_complete:
                prev_row = adapter.fetchone(
                    "SELECT COUNT(*), COALESCE(SUM(LENGTH(content)), 0) FROM rag_chunks WHERE bucket = ? AND source_file = ?",
                    (target_bucket, rel_path),
                )
                prev_cnt = int(prev_row[0] or 0) if prev_row else 0
                prev_chars = int(prev_row[1] or 0) if prev_row else 0
                if prev_cnt > 0 and len(md_doc_text) < int(prev_chars * 0.90):
                    skipped_files.append(
                        {
                            "file": rel_path,
                            "asset_role": asset_role,
                            "bucket": target_bucket,
                            "reason": (
                                f"Giữ nguyên {prev_cnt} chunks cũ (đầy đủ hơn): OCR mới thiếu trang "
                                f"({', '.join(ocr_missing_pages[:8])}) chỉ thu được {len(md_doc_text):,} < {prev_chars:,} ký tự."
                            ),
                        }
                    )
                    logger.warning(
                        "Drive sync '%s': bỏ qua ghi đè OCR thiếu trang (%d chars < %d chars cũ / %d chunks).",
                        rel_path,
                        len(md_doc_text),
                        prev_chars,
                        prev_cnt,
                    )
                    continue

            added = ingest_text_to_bucket(
                raw_text=md_doc_text,
                source_name=rel_path,
                bucket_id=target_bucket,
                extra_metadata=extra_meta,
                db=adapter,
                router=llm_router,
            )

            used_emb_model = str(getattr(llm_router, "last_embedding_model_used", "") or "")
            embedding_degraded = (not getattr(llm_router, "is_dry_run", False)) and used_emb_model.startswith("hash_fallback")
            ocr_warning = ""
            embedding_warning = ""
            if (conv_res.get("used_gemini_ocr") or conv_res.get("converter_engine") == "tesseract_mcp_ocr") and not ocr_is_complete:
                # KHÔNG chốt `drive_sync_registry` khi OCR thiếu trang để lần đồng bộ kế tiếp tự động thử lại!
                ocr_warning = (
                    f"OCR thiếu trang ({', '.join(ocr_missing_pages)}) — chưa khóa `drive_sync_registry` "
                    "để lần đồng bộ tiếp theo tự động chạy bù."
                )
                logger.warning("Drive sync '%s': %s", rel_path, ocr_warning)
            elif embedding_degraded:
                # KHÔNG chốt `drive_sync_registry` khi embedding bị hạ cấp về `hash_fallback_*` (vd: Ollama timeout/tắt)!
                embedding_warning = (
                    f"Embedding rơi về `{used_emb_model}` — chưa khóa `drive_sync_registry` "
                    "để lần đồng bộ tiếp theo tự động tạo lại vector ngữ nghĩa."
                )
                logger.warning("Drive sync '%s': %s", rel_path, embedding_warning)
            else:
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
            synced_files.append(
                {
                    "file": rel_path,
                    "asset_role": asset_role,
                    "bucket": target_bucket,
                    "chunks_added": added,
                    "embedding_model": used_emb_model,
                    "embedding_degraded": embedding_degraded,
                    "embedding_warning": embedding_warning,
                    "modality_tag": conv_res.get("modality_tag", ""),
                    "routed_llm_provider": conv_res.get("routed_llm_provider", ""),
                    "auto_switched_provider": bool(conv_res.get("auto_switched_provider", False)),
                    "routing_reason": conv_res.get("routing_reason", ""),
                    "converter_engine": conv_res["converter_engine"],
                    "used_gemini_ocr": conv_res["used_gemini_ocr"],
                    "ocr_is_complete": ocr_is_complete,
                    "ocr_missing_pages": ocr_missing_pages,
                    "ocr_warning": ocr_warning,
                    "detected_references": conv_res["detected_references"],
                    "saved_markdown_path": conv_res["saved_markdown_path"],
                }
            )
        except Exception as exc:
            failed_files.append({"file": rel_path, "asset_role": asset_role, "error": str(exc)})

    return {
        "status": "completed",
        "drive_mode": tree.get("mode", "local"),
        "storage_mode": "postgresql" if adapter.is_postgres else "local_sqlite",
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
    """Chuyển 1 tệp người dùng tải lên web sang Markdown chuẩn TCVN 6909:2001 và nạp vào đúng 1 trong 7 kho tri thức RAG."""
    llm_router = router or get_gemini_router()
    conv = convert_file_to_structured_markdown(file_path, router=llm_router)
    if not conv.markdown_body.strip():
        return 0
    base_meta = _infer_metadata(file_path, bucket_id, conv.markdown_body[:600])
    base_meta["converter_engine"] = conv.converter_engine
    base_meta["used_gemini_ocr"] = conv.used_gemini_ocr
    base_meta["ocr_is_complete"] = conv.ocr_is_complete
    if conv.ocr_missing_pages:
        base_meta["ocr_missing_pages"] = list(conv.ocr_missing_pages)
    return ingest_text_to_bucket(
        raw_text=conv.markdown_body,
        source_name=file_path.name,
        bucket_id=bucket_id,
        extra_metadata=base_meta,
        db=db,
        router=llm_router,
    )


def ingest_all_knowledge_buckets(
    *,
    db_path: Path | None = None,
    db: DualDatabaseAdapter | None = None,
    router: GeminiRouter | None = None,
    clear_existing: bool = True,
) -> dict[str, int]:
    """Quét và nạp toàn bộ 7 thư mục kho tri thức phân luồng vào SQLite cục bộ hoặc PostgreSQL trên Cloud."""
    kb_cfg = load_yaml_config("knowledge_buckets.yaml")
    adapter = db or (DualDatabaseAdapter(database_url="", sqlite_path=db_path) if db_path else DualDatabaseAdapter())
    llm_router = router or get_gemini_router()

    init_rag_schema(adapter)
    if clear_existing:
        adapter.execute("DELETE FROM rag_chunks")
        if not adapter.is_postgres:
            try:
                adapter.execute("DELETE FROM rag_chunks_fts")
            except Exception as exc:
                logger.debug("Bỏ qua xóa toàn bộ rag_chunks_fts khi clear_existing: %s", exc)

    counts: dict[str, int] = {}
    for bucket_id, bucket_info in kb_cfg.get("buckets", {}).items():
        src_dir = PROJECT_ROOT / bucket_info["source_dir"]
        if not src_dir.exists():
            counts[bucket_id] = 0
            continue
        bucket_chunks = 0
        files = [
            f
            for f in sorted(src_dir.rglob("*"))
            if f.is_file()
            and "_converted_markdown" not in f.parts
            and f.suffix.lower()
            in (".md", ".txt", ".docx", ".doc", ".pdf", ".xlsx", ".xls", ".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff")
        ]
        for fpath in files:
            bucket_chunks += ingest_single_file_to_bucket(fpath, bucket_id, db=adapter, router=llm_router)
        counts[bucket_id] = bucket_chunks

    return counts


if __name__ == "__main__":
    result = ingest_all_knowledge_buckets()
    print("Kết quả nạp 7 kho tri thức phân luồng:")
    for bucket, cnt in result.items():
        print(f"  - {bucket}: {cnt} chunks")
