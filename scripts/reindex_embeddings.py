"""CLI chuẩn hóa đồng nhất vector embedding, đồng bộ FTS5 và tùy chọn dọn chunk nhiễu trong `rag_chunks`.

Ví dụ:
    # 1. Xem báo cáo tình trạng hiện tại (KHÔNG sửa DB)
    uv run python scripts/reindex_embeddings.py --dry-run

    # 2. Đồng nhất các chunk đang bị hash_fallback_256 về Ollama `bge-m3` (1024-dim, 0đ API — cần bật Ollama trước)
    uv run python scripts/reindex_embeddings.py --provider ollama --only-mismatched

    # 3. Đồng nhất toàn bộ 100% kho về Gemini `gemini-embedding-001` (Cloud API)
    uv run python scripts/reindex_embeddings.py --provider gemini

    # 4. Dọn file mẫu Trụ cột 01 bị lọt & chunk rác < 150 ký tự (chỉ chạy khi bạn chủ động truyền cờ!)
    uv run python scripts/reindex_embeddings.py --clean-templates --clean-short --dry-run
    uv run python scripts/reindex_embeddings.py --clean-templates --clean-short --skip-embed
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import urllib.request

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.llm_router import GeminiRouter
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import init_rag_schema
from src.knowledge.rag_pipeline import is_toc_or_dotted_noise


def _ollama_is_ready(base_url: str) -> bool:
    url = f"{base_url.rstrip('/')}/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=2.0) as resp:
            return resp.status == 200
    except Exception:
        return False


def _resolve_ollama_exe() -> str | None:
    found = shutil.which("ollama")
    if found:
        return found
    local_app = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(local_app) / "Programs" / "Ollama" / "ollama.exe" if local_app else None,
        Path(r"C:\Program Files\Ollama\ollama.exe"),
    ]
    for p in candidates:
        if p is not None and p.exists():
            return str(p)
    return None


def _ensure_ollama_running(base_url: str, models_dir: str) -> subprocess.Popen | None:
    """Khởi động Ollama Server cục bộ tạm thời nếu chưa chạy (giữ nguyên OLLAMA_MODELS=D:\\OllamaModels nếu có)."""
    if _ollama_is_ready(base_url):
        print(f"[OLLAMA] Đang sẵn sàng tại {base_url}.", flush=True)
        return None
    exe = _resolve_ollama_exe()
    if not exe:
        print("[LỖI] Không tìm thấy `ollama.exe` để tự khởi động.", file=sys.stderr, flush=True)
        return None
    env = os.environ.copy()
    if models_dir and Path(models_dir).exists():
        env["OLLAMA_MODELS"] = models_dir
    env.setdefault("OLLAMA_FLASH_ATTENTION", "1")
    env.setdefault("OLLAMA_KV_CACHE_TYPE", "q8_0")
    env.setdefault("OLLAMA_NUM_PARALLEL", "1")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    print(f"[OLLAMA] Đang tự khởi động `{exe} serve` (OLLAMA_MODELS={env.get('OLLAMA_MODELS', 'default')})...", flush=True)
    proc = subprocess.Popen(
        [exe, "serve"],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        creationflags=creationflags,
    )
    for _ in range(40):
        time.sleep(0.5)
        if _ollama_is_ready(base_url):
            print(f"[OLLAMA] Đã sẵn sàng tại {base_url} (PID={proc.pid}).", flush=True)
            return proc
        if proc.poll() is not None:
            break
    print(f"[LỖI] Ollama không phản hồi tại {base_url} sau 20 giây.", file=sys.stderr, flush=True)
    return proc


def rebuild_fts5(db: DualDatabaseAdapter) -> int:
    if db.is_postgres:
        return 0
    with db.connect() as conn:
        cur = conn.cursor()
        cur.execute("DELETE FROM rag_chunks_fts")
        cur.execute(
            """
            INSERT INTO rag_chunks_fts (chunk_id, bucket, source_file, content)
            SELECT chunk_id, bucket, source_file, content FROM rag_chunks
            """
        )
        return int(cur.execute("SELECT COUNT(*) FROM rag_chunks_fts").fetchone()[0])


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    default_models_dir = r"D:\OllamaModels" if Path(r"D:\OllamaModels").exists() else os.environ.get("OLLAMA_MODELS", "")
    parser = argparse.ArgumentParser(description="Đồng nhất vector embedding & kiểm tra/dọn nhiễu kho `rag_chunks`.")
    parser.add_argument("--provider", choices=("ollama", "gemini"), default="ollama", help="Provider tạo vector chuẩn (mặc định: ollama / bge-m3).")
    parser.add_argument("--batch-size", type=int, default=16, help="Số chunk mỗi batch embedding (mặc định: 16, tối ưu cho GPU 4 GB).")
    parser.add_argument("--only-mismatched", action="store_true", help="Chỉ re-index những chunk chưa khớp model/số chiều đích.")
    parser.add_argument("--auto-start-ollama", action="store_true", help="Tự khởi động `ollama serve` nếu chưa chạy (tự tắt khi xong trừ khi truyền --keep-ollama-running).")
    parser.add_argument("--keep-ollama-running", action="store_true", help="Giữ tiến trình Ollama vừa tự bật chạy tiếp sau khi xong.")
    parser.add_argument("--ollama-models-dir", default=default_models_dir, help="Thư mục OLLAMA_MODELS (mặc định D:\\OllamaModels nếu tồn tại).")
    parser.add_argument("--clean-templates", action="store_true", help="Gỡ các chunk thuộc Trụ cột 01 (`01_TAI_LIEU_MAU_TEMPLATES/`).")
    parser.add_argument("--clean-toc", action="store_true", help="Gỡ các chunk Mục lục / dòng dẫn toàn dấu chấm (`is_toc_or_dotted_noise`).")
    parser.add_argument("--clean-short", action="store_true", help="Gỡ các chunk rác quá ngắn (< --min-chars ký tự).")
    parser.add_argument("--clean-dups", action="store_true", help="Gỡ các chunk trùng lặp nội dung tuyệt đối (chuẩn hóa khoảng trắng/hoa thường, giữ lại bản đầu).")
    parser.add_argument("--min-chars", type=int, default=150, help="Ngưỡng tối thiểu ký tự cho --clean-short (mặc định: 150).")
    parser.add_argument("--vacuum", action="store_true", help="Chạy SQLite VACUUM sau khi dọn để thu hồi dung lượng tệp .db.")
    parser.add_argument("--skip-embed", action="store_true", help="Chỉ dọn/đồng bộ FTS5, không gọi model embedding.")
    parser.add_argument("--backup", action="store_true", help="Tự động sao lưu file SQLite sang `.bak` trước khi ghi.")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ xem trước thống kê, KHÔNG chỉnh sửa DB.")
    args = parser.parse_args()

    db = DualDatabaseAdapter()
    init_rag_schema(db)

    total = int((db.fetchone("SELECT COUNT(*) FROM rag_chunks") or (0,))[0])
    dist = db.fetchall(
        "SELECT COALESCE(embedding_model, ''), COALESCE(embedding_dim, 0), COUNT(*) "
        "FROM rag_chunks GROUP BY embedding_model, embedding_dim ORDER BY COUNT(*) DESC"
    )
    tpl_cnt = int(
        (
            db.fetchone(
                "SELECT COUNT(*) FROM rag_chunks WHERE source_file LIKE '01_TAI_LIEU_MAU_TEMPLATES/%' OR source_file LIKE '%/01_TAI_LIEU_MAU_TEMPLATES/%'"
            )
            or (0,)
        )[0]
    )
    short_cnt = int((db.fetchone("SELECT COUNT(*) FROM rag_chunks WHERE length(trim(content)) < ?", (args.min_chars,)) or (0,))[0])
    all_scan = db.fetchall("SELECT chunk_id, content FROM rag_chunks ORDER BY bucket, source_file, chunk_index")
    toc_ids = [str(cid) for cid, txt in all_scan if is_toc_or_dotted_noise(str(txt or ""))]
    seen_hashes: set[str] = set()
    dup_ids: list[str] = []
    for cid, txt in all_scan:
        h = hashlib.sha256(re.sub(r"\s+", " ", str(txt or "").strip().lower()).encode("utf-8")).hexdigest()[:20]
        if h in seen_hashes:
            dup_ids.append(str(cid))
        else:
            seen_hashes.add(h)

    print(f"\n=== TÌNH TRẠNG KHO RAG ({total} chunks) ===")
    for emod, edim, cnt in dist:
        print(f"  - model={emod or '(trống)':<28} | dim={edim:<5} | {cnt:>5} chunks")
    print(f"  - Chunk từ file Mẫu Trụ cột 01 (`01_TAI_LIEU_MAU_TEMPLATES/`): {tpl_cnt}")
    print(f"  - Chunk Mục lục dấu chấm (`.....`): {len(toc_ids)}")
    print(f"  - Chunk ngắn (< {args.min_chars} ký tự): {short_cnt}")
    print(f"  - Chunk trùng lặp nội dung (bản thừa): {len(dup_ids)}")

    router = GeminiRouter(provider_override=args.provider)
    target_model = f"{args.provider}:{router.resolve_model_name('gemini_embedding')}"
    print(f"  - Model đích: {target_model} (dry_run_router={router.is_dry_run})\n")

    if args.dry_run:
        if args.clean_templates:
            print(f"[DRY-RUN] Sẽ gỡ {tpl_cnt} chunks thuộc `01_TAI_LIEU_MAU_TEMPLATES/`.")
        if args.clean_toc:
            print(f"[DRY-RUN] Sẽ gỡ {len(toc_ids)} chunks Mục lục dấu chấm.")
        if args.clean_short:
            print(f"[DRY-RUN] Sẽ gỡ {short_cnt} chunks có độ dài < {args.min_chars} ký tự.")
        if args.clean_dups:
            print(f"[DRY-RUN] Sẽ gỡ {len(dup_ids)} chunks trùng lặp nội dung (bản thừa).")
        if not args.skip_embed:
            to_re = sum(c for m, _, c in dist if (not args.only_mismatched) or m != target_model)
            print(f"[DRY-RUN] Sẽ tạo lại embedding cho ~{to_re} chunks bằng `{target_model}`.")
        print("[DRY-RUN] Hoàn tất kiểm tra — chưa ghi bất kỳ thay đổi nào vào DB.")
        return 0

    if args.backup and not db.is_postgres and db.sqlite_path.exists():
        bak_path = db.sqlite_path.with_suffix(f".db.bak_{time.strftime('%Y%m%d_%H%M%S')}")
        # Dùng sqlite3.backup() an toàn khi DB đang chạy WAL với FastAPI nền
        src_conn = sqlite3.connect(str(db.sqlite_path), timeout=15.0)
        dst_conn = sqlite3.connect(str(bak_path))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()
        print(f"[BACKUP] Đã sao lưu DB (WAL-safe sqlite3.backup) tại: {bak_path}", flush=True)

    def _delete_chunk_ids(cids: list[str], label: str) -> int:
        if not cids:
            return 0
        removed = 0
        with db.connect() as conn:
            cur = conn.cursor()
            for start in range(0, len(cids), 100):
                grp = cids[start : start + 100]
                placeholders = ",".join("?" for _ in grp)
                cur.execute(db._adapt_sql(f"DELETE FROM rag_chunks WHERE chunk_id IN ({placeholders})"), tuple(grp))
                removed += int(cur.rowcount or 0)
        print(f"[CLEAN] Đã gỡ {removed} chunks ({label}).", flush=True)
        return removed

    if args.clean_templates and tpl_cnt > 0:
        with db.connect() as conn:
            cur = conn.cursor()
            cur.execute(
                db._adapt_sql(
                    "DELETE FROM rag_chunks WHERE source_file LIKE '01_TAI_LIEU_MAU_TEMPLATES/%' OR source_file LIKE '%/01_TAI_LIEU_MAU_TEMPLATES/%'"
                )
            )
            rm_tpl = int(cur.rowcount or 0)
        print(f"[CLEAN] Đã gỡ {rm_tpl} chunks từ `01_TAI_LIEU_MAU_TEMPLATES/`.", flush=True)

    if args.clean_toc and toc_ids:
        _delete_chunk_ids(toc_ids, "Mục lục dấu chấm")

    if args.clean_short and short_cnt > 0:
        with db.connect() as conn:
            cur = conn.cursor()
            cur.execute(db._adapt_sql("DELETE FROM rag_chunks WHERE length(trim(content)) < ?"), (args.min_chars,))
            rm_short = int(cur.rowcount or 0)
        print(f"[CLEAN] Đã gỡ {rm_short} chunks có độ dài < {args.min_chars} ký tự.", flush=True)

    if args.clean_dups and dup_ids:
        _delete_chunk_ids(dup_ids, "trùng lặp nội dung")

    started_ollama: subprocess.Popen | None = None
    updated = 0
    try:
        if not args.skip_embed:
            if router.is_dry_run:
                print("[LỖI] Router đang ở chế độ dry-run (kiểm tra ISO_AGENT_DRY_RUN / GEMINI_API_KEY / OLLAMA_BASE_URL).", file=sys.stderr)
                return 2

            if args.provider == "ollama" and args.auto_start_ollama:
                started_ollama = _ensure_ollama_running(router.settings.ollama_base_url, args.ollama_models_dir)

            # Kiểm tra thử 1 mẫu nhỏ để chắc chắn model thật đang hoạt động (tránh ghi đè bằng hash_fallback_256!)
            probe_vec = router.embed_texts(["kiểm tra kết nối embedding ISO 9001"])[0]
            actual_model = router.last_embedding_model_used
            if actual_model.startswith("hash_fallback_"):
                print(
                    f"[LỖI] Không kết nối được model embedding thật cho `--provider {args.provider}` "
                    f"(rơi về `{actual_model}`). Hãy bật Ollama hoặc kiểm tra GEMINI_API_KEY trước khi re-index!",
                    file=sys.stderr,
                )
                return 3
            print(f"[OK] Đã kết nối `{actual_model}` (dim={len(probe_vec)}). Bắt đầu re-index...", flush=True)

            if args.only_mismatched:
                rows = db.fetchall(
                    "SELECT chunk_id, content, metadata_json FROM rag_chunks WHERE embedding_model <> ? OR embedding_dim <> ?",
                    (actual_model, len(probe_vec)),
                )
            else:
                rows = db.fetchall("SELECT chunk_id, content, metadata_json FROM rag_chunks")

            bsize = max(1, int(args.batch_size))
            t0 = time.perf_counter()
            for start in range(0, len(rows), bsize):
                batch = rows[start : start + bsize]
                texts = [str(r[1]) for r in batch]
                vecs = router.embed_texts(texts)
                if router.last_embedding_model_used.startswith("hash_fallback_"):
                    print(f"[DỪNG AN TOÀN] Mất kết nối `{actual_model}` tại batch {start}. Đã cập nhật {updated}/{len(rows)} chunks.", file=sys.stderr, flush=True)
                    return 4
                with db.connect() as conn:
                    cur = conn.cursor()
                    for (cid, _, meta_j), vec in zip(batch, vecs):
                        meta = json.loads(meta_j or "{}")
                        meta["embedding_model"] = actual_model
                        meta["embedding_dim"] = len(vec)
                        cur.execute(
                            db._adapt_sql(
                                "UPDATE rag_chunks SET embedding_json = ?, embedding_model = ?, embedding_dim = ?, metadata_json = ? WHERE chunk_id = ?"
                            ),
                            (json.dumps(vec), actual_model, len(vec), json.dumps(meta, ensure_ascii=False), cid),
                        )
                updated += len(batch)
                if updated % (bsize * 4) == 0 or updated == len(rows):
                    print(f"  -> {updated}/{len(rows)} chunks ({time.perf_counter() - t0:.1f}s)", flush=True)

        fts_cnt = rebuild_fts5(db)
        remaining = int((db.fetchone("SELECT COUNT(*) FROM rag_chunks") or (0,))[0])
        if args.vacuum and not db.is_postgres and db.sqlite_path.exists():
            size_before = db.sqlite_path.stat().st_size / (1024 * 1024)
            vconn = sqlite3.connect(str(db.sqlite_path), isolation_level=None, timeout=15.0)
            try:
                vconn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                vconn.execute("VACUUM")
            finally:
                vconn.close()
            size_after = db.sqlite_path.stat().st_size / (1024 * 1024)
            print(f"[VACUUM] Đã nén SQLite: {size_before:.2f} MB -> {size_after:.2f} MB.", flush=True)
        print(
            f"[HOÀN TẤT] Còn lại {remaining}/{total} chunks (đã gỡ {total - remaining}) | "
            f"re-index {updated} | FTS5 `rag_chunks_fts` đồng bộ {fts_cnt} dòng.",
            flush=True,
        )
        return 0
    finally:
        if started_ollama is not None and (not args.keep_ollama_running) and started_ollama.poll() is None:
            print(f"[OLLAMA] Đang tắt tiến trình Ollama tạm (PID={started_ollama.pid}) để giải phóng RAM/VRAM...", flush=True)
            started_ollama.terminate()
            try:
                started_ollama.wait(timeout=8)
            except Exception:
                started_ollama.kill()


if __name__ == "__main__":
    raise SystemExit(main())
