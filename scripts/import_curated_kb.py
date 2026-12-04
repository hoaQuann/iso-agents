"""CLI nạp nhanh tài liệu đã được AI khác (hoặc con người) biên soạn chuẩn RAG vào 7 kho tri thức.

Hỗ trợ:
- File cục bộ: `.md`, `.docx`, `.txt`, `.xlsx`, `.pdf`
- Thư mục chứa nhiều file (tự quét đệ quy với `--recursive`)
- Link Google Docs (`https://docs.google.com/document/d/<ID>/...`) hoặc Google Drive file (`.../file/d/<ID>/...`)
- Tự động đọc YAML Frontmatter (`target_bucket`, `source_title`, `doc_code`, `standard_codes`, `legal_domain`, `effective_status`, `keywords`, `summary`) ở đầu file `.md` HOẶC đầu file Google Docs / `.docx`!
- An toàn: KHÔNG xóa các tài liệu khác trong `data/iso_agent.db` (chỉ cập nhật lại đúng file trùng `(bucket, source_file)`).

Ví dụ sử dụng:
    # 1. Xem thống kê 7 kho hiện tại
    uv run python scripts/import_curated_kb.py --stats

    # 2. Kiểm tra trước (dry-run) 1 file Markdown AI vừa soạn (chưa ghi DB)
    uv run python scripts/import_curated_kb.py "C:\\path\\to\\ISO_9001_2015_curated.md" --dry-run

    # 3. Nạp thật 1 file Markdown (tự đọc target_bucket từ YAML Frontmatter) + lưu bản sao vào knowledge_base/
    uv run python scripts/import_curated_kb.py "C:\\path\\to\\LUAT_BVMT_72_2020.md" --save-copy

    # 4. Nạp trực tiếp từ link Google Docs (ưu tiên Service Account trong .env, tự fallback link chia sẻ công khai)
    uv run python scripts/import_curated_kb.py "https://docs.google.com/document/d/1ABC.../edit" --bucket kb_vietnam_laws --save-copy

    # 5. Nạp hàng loạt cả thư mục file .md / .docx
    uv run python scripts/import_curated_kb.py "D:\\TaiLieu_Curated" --recursive --save-copy
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path
from typing import Any

import httpx
import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.core.llm_router import get_gemini_router
from src.core.settings import load_yaml_config
from src.formatting.tcvn6909_validator import normalize_tcvn6909, validate_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import (
    classify_document_to_bucket,
    ingest_text_to_bucket,
    init_rag_schema,
)
from src.tools.drive_tree_tools import GoogleDriveTreeService
from src.tools.markdown_converter import (
    build_frontmatter_markdown,
    chunk_markdown_by_headings,
    convert_file_to_structured_markdown,
)

SUPPORTED_EXTS = {".md", ".docx", ".txt", ".xlsx", ".pdf"}
GOOGLE_DOC_RE = re.compile(r"docs\.google\.com/document/d/([a-zA-Z0-9_-]{10,})")
GOOGLE_FILE_RE = re.compile(r"drive\.google\.com/file/d/([a-zA-Z0-9_-]{10,})")
GOOGLE_OPEN_ID_RE = re.compile(r"drive\.google\.com/open\?[^#]*\bid=([a-zA-Z0-9_-]{10,})")


def extract_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Tách YAML Frontmatter (`--- ... ---`) ở đầu nội dung Markdown/Google Docs (chịu được lỗi smart-quote của Google Docs)."""
    norm = normalize_tcvn6909(text).lstrip("\ufeff").strip()
    match = re.match(
        r"^(?:---+|—\s*-*)\s*\r?\n([\s\S]*?)\r?\n(?:---+|—\s*-*)\s*(?:\r?\n|$)([\s\S]*)$",
        norm,
    )
    if not match:
        return {}, norm
    raw_yaml, body = match.group(1), match.group(2).strip()
    normalized_yaml = (
        raw_yaml.replace("\u201c", '"')
        .replace("\u201d", '"')
        .replace("\u2018", "'")
        .replace("\u2019", "'")
    )
    for candidate in (normalized_yaml, raw_yaml):
        try:
            parsed = yaml.safe_load(candidate)
            if isinstance(parsed, dict) and any(
                k in parsed for k in ("target_bucket", "bucket", "source_title", "doc_code", "keywords", "summary")
            ):
                return parsed, body
        except Exception:
            continue
    return {}, norm


def extract_google_doc_or_file_id(raw: str) -> tuple[str, str]:
    """Trả về `(kind, file_id)` với `kind` là `'gdoc' | 'gdrive_file' | ''`."""
    s = raw.strip()
    m_doc = GOOGLE_DOC_RE.search(s)
    if m_doc:
        return "gdoc", m_doc.group(1)
    m_file = GOOGLE_FILE_RE.search(s)
    if m_file:
        return "gdrive_file", m_file.group(1)
    m_open = GOOGLE_OPEN_ID_RE.search(s)
    if m_open:
        return "gdrive_file", m_open.group(1)
    return "", ""


def fetch_google_source(url: str, tmp_dir: Path) -> tuple[Path, str]:
    """Tải Google Docs / Google Drive file qua Service Account (ưu tiên) hoặc link chia sẻ công khai (fallback)."""
    kind, file_id = extract_google_doc_or_file_id(url)
    if not file_id:
        raise ValueError(f"Không nhận diện được Google Docs/Drive File ID từ: {url}")

    # Cách 1: Dùng Service Account / OAuth đã cấu hình trong .env
    sa_err = ""
    try:
        svc = GoogleDriveTreeService()
        if svc.is_remote_enabled:
            downloaded = svc.download_file_to_local(file_id)
            if downloaded and downloaded.exists():
                return downloaded, downloaded.name
    except Exception as exc:
        sa_err = str(exc)

    # Cách 2: Fallback cho Google Docs mở công khai ("Bất kỳ ai có đường liên kết đều xem được")
    if kind == "gdoc":
        for fmt, ext in (("md", ".md"), ("docx", ".docx")):
            export_url = f"https://docs.google.com/document/d/{file_id}/export?format={fmt}"
            try:
                with httpx.Client(follow_redirects=True, timeout=45.0) as client:
                    resp = client.get(export_url)
                ctype = (resp.headers.get("content-type") or "").lower()
                if resp.status_code == 200 and "text/html" not in ctype and len(resp.content) > 20:
                    disp = resp.headers.get("content-disposition") or ""
                    fname_match = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";\r\n]+)"?', disp, flags=re.IGNORECASE)
                    raw_name = fname_match.group(1).strip() if fname_match else f"gdoc_{file_id}{ext}"
                    safe_name = re.sub(r'[<>:"/\\|?*]+', "_", raw_name)
                    if not safe_name.lower().endswith(ext):
                        safe_name = f"{Path(safe_name).stem}{ext}"
                    out_path = tmp_dir / safe_name
                    out_path.write_bytes(resp.content)
                    return out_path, safe_name
            except Exception:
                continue

    hint = (
        f"Không tải được tài liệu Google (ID={file_id}). "
        "Hãy chia sẻ quyền Xem (Viewer) cho email Service Account trong secrets/service_account.json "
        "hoặc bật 'Bất kỳ ai có đường liên kết đều xem được', hoặc tải về máy dạng .md/.docx rồi nạp."
    )
    if sa_err:
        hint += f" (Chi tiết Service Account: {sa_err})"
    raise RuntimeError(hint)


def print_bucket_stats(db: DualDatabaseAdapter, kb_cfg: dict[str, Any]) -> None:
    init_rag_schema(db)
    rows = db.fetchall(
        "SELECT bucket, COUNT(*), COUNT(DISTINCT source_file) FROM rag_chunks GROUP BY bucket"
    )
    stats = {str(r[0]): (int(r[1]), int(r[2])) for r in rows}
    total_chunks = sum(v[0] for v in stats.values())
    total_files = sum(v[1] for v in stats.values())
    print(f"\n=== THỐNG KÊ 7 KHO TRI THỨC RAG ({total_chunks} chunks | {total_files} tài liệu) ===")
    for bid, info in kb_cfg.get("buckets", {}).items():
        ch, fi = stats.get(bid, (0, 0))
        mark = "  [MỎNG - NÊN BỔ SUNG]" if ch < 10 else ""
        print(f"  - {bid:<28} : {ch:>5} chunks | {fi:>3} file  ({info.get('name', '')}){mark}")
    print()


def collect_local_targets(raw_path: str, recursive: bool) -> list[Path]:
    p = Path(raw_path).expanduser()
    if not p.exists():
        raise FileNotFoundError(f"Không tìm thấy đường dẫn: {p}")
    if p.is_file():
        if p.suffix.lower() not in SUPPORTED_EXTS:
            raise ValueError(f"Định dạng chưa hỗ trợ ({p.suffix}). Hỗ trợ: {', '.join(sorted(SUPPORTED_EXTS))}")
        return [p]
    iterator = p.rglob("*") if recursive else p.glob("*")
    return sorted(
        f for f in iterator
        if f.is_file()
        and not f.name.startswith("~$")
        and f.suffix.lower() in SUPPORTED_EXTS
    )


def process_one_source(
    *,
    raw_source: str,
    local_file: Path,
    display_name: str,
    override_bucket: str | None,
    override_source_name: str | None,
    chunk_size: int,
    overlap: int,
    save_copy: bool,
    dry_run: bool,
    api_url: str | None,
    access_password: str,
    db: DualDatabaseAdapter,
    kb_cfg: dict[str, Any],
    router: Any,
) -> dict[str, Any]:
    valid_buckets = set(kb_cfg.get("buckets", {}).keys())

    # 1. Đọc & chuyển sang Markdown chuẩn TCVN 6909:2001 (NFC)
    if local_file.suffix.lower() in (".md", ".txt"):
        raw_text = local_file.read_text(encoding="utf-8", errors="replace")
        engine = "curated_markdown_direct"
    else:
        conv = convert_file_to_structured_markdown(local_file, router=router)
        raw_text = conv.markdown_body
        engine = conv.converter_engine

    if not raw_text.strip():
        return {"source": raw_source, "status": "empty", "chunks": 0, "error": "Tài liệu rỗng hoặc không trích được chữ."}

    fm_meta, body_md = extract_frontmatter(raw_text)
    tcvn_before = validate_tcvn6909(body_md)
    body_nfc = normalize_tcvn6909(body_md)

    # 2. Xác định bucket đích: CLI --bucket > YAML target_bucket/bucket > tự động phân loại
    fm_bucket = str(fm_meta.get("target_bucket") or fm_meta.get("bucket") or "").strip()
    if override_bucket:
        bucket_id = override_bucket.strip()
        bucket_source = "cli_flag"
    elif fm_bucket in valid_buckets:
        bucket_id = fm_bucket
        bucket_source = "yaml_frontmatter"
    else:
        bucket_id = classify_document_to_bucket(
            path_hint=str(fm_meta.get("source_title") or ""),
            file_name=display_name,
            text_preview=body_nfc[:2500],
            asset_role="vietnam_law" if str(fm_meta.get("legal_doc_no") or "").strip() else "",
        )
        bucket_source = "auto_classified"

    if bucket_id not in valid_buckets:
        raise ValueError(
            f"Bucket '{bucket_id}' không hợp lệ. Chỉ chấp nhận 1 trong 7 kho: {', '.join(sorted(valid_buckets))}"
        )

    # 3. Tên source_file chuẩn hóa để chống trùng lặp khi nạp lại
    doc_code = str(fm_meta.get("doc_code") or "").strip()
    if override_source_name:
        source_name = override_source_name.strip()
    elif doc_code:
        safe_code = re.sub(r"[^0-9A-Za-zÀ-ỹ._-]+", "_", doc_code).strip("_")
        source_name = f"{safe_code}.md" if not safe_code.lower().endswith(".md") else safe_code
    else:
        source_name = f"{Path(display_name).stem}.md" if local_file.suffix.lower() in (".md", ".txt") else display_name

    # 4. Băm chunk theo ranh giới tiêu đề Markdown (#, ##, ###) & kiểm định chất lượng
    chunks = chunk_markdown_by_headings(body_nfc, chunk_size=chunk_size, overlap=overlap)
    lengths = [len(c) for c in chunks]
    short_chunks = sum(1 for n in lengths if n < 150)
    long_chunks = sum(1 for n in lengths if n > chunk_size + 250)
    warnings: list[str] = []
    if not fm_meta:
        warnings.append("Thiếu YAML Frontmatter (`--- target_bucket: ... ---`) — hệ thống đang tự suy luận kho.")
    if fm_bucket and fm_bucket not in valid_buckets:
        warnings.append(f"`target_bucket: {fm_bucket}` trong YAML không thuộc 7 kho hợp lệ — đã tự phân loại lại.")
    if not tcvn_before.valid:
        warnings.append("Phát hiện ký tự NFD/chưa dựng sẵn — đã tự chuẩn hóa sang TCVN 6909:2001 (NFC).")
    if short_chunks > 0:
        warnings.append(f"Có {short_chunks}/{len(chunks)} chunk hơi ngắn (<150 ký tự).")
    if long_chunks > 0:
        warnings.append(f"Có {long_chunks}/{len(chunks)} chunk hơi dài (>{chunk_size + 250} ký tự).")

    merged_meta: dict[str, Any] = {
        **{k: v for k, v in fm_meta.items() if k not in ("bucket", "source_file")},
        "target_bucket": bucket_id,
        "source_origin": raw_source,
        "converter_engine": engine,
        "ingested_via": "scripts/import_curated_kb.py",
    }

    saved_copy_path = ""
    if dry_run:
        return {
            "source": raw_source,
            "source_name": source_name,
            "bucket": bucket_id,
            "bucket_source": bucket_source,
            "status": "dry_run_ok",
            "chunks": len(chunks),
            "min_chars": min(lengths) if lengths else 0,
            "avg_chars": round(sum(lengths) / len(lengths)) if lengths else 0,
            "max_chars": max(lengths) if lengths else 0,
            "frontmatter_keys": sorted(fm_meta.keys()),
            "warnings": warnings,
            "sample_chunk_0": chunks[0][:240] if chunks else "",
        }

    # 5. Lưu bản sao Markdown sạch vào `knowledge_base/0X_.../` nếu bật --save-copy
    full_md_doc = build_frontmatter_markdown(markdown_body=body_nfc, metadata=merged_meta)
    if save_copy:
        bucket_dir = PROJECT_ROOT / kb_cfg["buckets"][bucket_id]["source_dir"]
        bucket_dir.mkdir(parents=True, exist_ok=True)
        copy_name = f"{Path(source_name).stem}.md"
        copy_path = bucket_dir / copy_name
        copy_path.write_text(full_md_doc, encoding="utf-8")
        saved_copy_path = str(copy_path)

    # 6. Nạp qua HTTP API (nếu chỉ định --api) HOẶC nạp trực tiếp vào SQLite/PostgreSQL
    if api_url:
        endpoint = f"{api_url.rstrip('/')}/api/v1/rag/upload"
        headers = {"X-Access-Password": access_password} if access_password else {}
        upload_name = f"{Path(source_name).stem}.md"
        with httpx.Client(timeout=180.0) as client:
            resp = client.post(
                endpoint,
                headers=headers,
                data={"bucket": bucket_id},
                files={"file": (upload_name, full_md_doc.encode("utf-8"), "text/markdown; charset=utf-8")},
            )
            resp.raise_for_status()
            payload = resp.json()
            added = int(payload.get("chunks_added", len(chunks)))
    else:
        added = ingest_text_to_bucket(
            raw_text=body_nfc,
            source_name=source_name,
            bucket_id=bucket_id,
            extra_metadata=merged_meta,
            db=db,
            router=router,
        )

    return {
        "source": raw_source,
        "source_name": source_name,
        "bucket": bucket_id,
        "bucket_source": bucket_source,
        "status": "ingested",
        "chunks": added,
        "saved_copy": saved_copy_path,
        "warnings": warnings,
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Nạp tài liệu Markdown / DOCX / Google Docs đã chuẩn hóa vào 7 kho tri thức RAG của ISO Agent Platform."
    )
    parser.add_argument(
        "sources",
        nargs="*",
        help="Đường dẫn file (.md/.docx/.txt/.xlsx/.pdf), thư mục, hoặc URL Google Docs / Google Drive.",
    )
    parser.add_argument("--bucket", default=None, help="Ép chọn 1 trong 7 bucket_id (ghi đè YAML frontmatter).")
    parser.add_argument("--source-name", default=None, help="Đặt tên source_file tùy chỉnh (chỉ dùng khi nạp 1 tài liệu).")
    parser.add_argument("--recursive", action="store_true", help="Quét đệ quy thư mục con.")
    parser.add_argument("--save-copy", action="store_true", help="Lưu kèm 1 bản .md chuẩn vào thư mục knowledge_base/<kho>/.")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ kiểm tra chất lượng chunk & metadata, KHÔNG ghi DB.")
    parser.add_argument("--api", default=None, help="Nạp qua FastAPI URL (VD: http://localhost:8000) thay vì ghi DB trực tiếp.")
    parser.add_argument("--password", default="", help="ACCESS_PASSWORD nếu server FastAPI có đặt mật khẩu.")
    parser.add_argument("--stats", action="store_true", help="In thống kê 7 kho RAG hiện tại.")
    parser.add_argument("--json", action="store_true", help="Xuất kết quả dạng JSON (tiện cho AI Agent khác đọc).")
    args = parser.parse_args()

    kb_cfg = load_yaml_config("knowledge_buckets.yaml")
    defaults = kb_cfg.get("retrieval_defaults", {})
    chunk_size = int(defaults.get("chunk_size_chars", 1200))
    overlap = int(defaults.get("chunk_overlap_chars", 200))

    db = DualDatabaseAdapter()
    init_rag_schema(db)

    if args.stats and not args.sources:
        print_bucket_stats(db, kb_cfg)
        return 0

    if not args.sources:
        parser.print_help()
        print("\n7 bucket_id hợp lệ:")
        for bid, info in kb_cfg.get("buckets", {}).items():
            print(f"  - {bid:<28} : {info.get('name', '')}")
        return 1

    if args.source_name and len(args.sources) > 1:
        print("Lỗi: --source-name chỉ dùng khi nạp 1 nguồn duy nhất.", file=sys.stderr)
        return 2

    router = None if (args.dry_run or args.api) else get_gemini_router()
    if router is not None and router.is_ollama and not router.is_dry_run and not args.json:
        try:
            check_url = (
                f"{router.settings.llama_cpp_base_url.rstrip('/')}/v1/models"
                if router.is_llama_cpp
                else f"{router.settings.ollama_base_url.rstrip('/')}/api/tags"
            )
            with httpx.Client(timeout=2.0) as _c:
                _c.get(check_url)
        except Exception:
            print(
                "[LƯU Ý] Local Ollama chưa chạy — script vẫn nạp sạch văn bản (tìm kiếm BM25 hoạt động bình thường) "
                "nhưng vector sẽ dùng hash dự phòng. Bật Ollama (hoặc start_local_tunnel.ps1) rồi nạp lại nếu muốn vector bge-m3 thật.",
                file=sys.stderr,
            )
    results: list[dict[str, Any]] = []

    with tempfile.TemporaryDirectory(prefix="iso_kb_import_") as td:
        tmp_dir = Path(td)
        for raw_src in args.sources:
            kind, _ = extract_google_doc_or_file_id(raw_src)
            try:
                if kind:
                    local_path, disp = fetch_google_source(raw_src, tmp_dir)
                    res = process_one_source(
                        raw_source=raw_src,
                        local_file=local_path,
                        display_name=disp,
                        override_bucket=args.bucket,
                        override_source_name=args.source_name,
                        chunk_size=chunk_size,
                        overlap=overlap,
                        save_copy=args.save_copy,
                        dry_run=args.dry_run,
                        api_url=args.api,
                        access_password=args.password,
                        db=db,
                        kb_cfg=kb_cfg,
                        router=router,
                    )
                    results.append(res)
                else:
                    files = collect_local_targets(raw_src, recursive=args.recursive)
                    if not files:
                        results.append({"source": raw_src, "status": "empty", "chunks": 0, "error": "Không có file hợp lệ trong thư mục."})
                    for fpath in files:
                        res = process_one_source(
                            raw_source=str(fpath),
                            local_file=fpath,
                            display_name=fpath.name,
                            override_bucket=args.bucket,
                            override_source_name=args.source_name if len(files) == 1 else None,
                            chunk_size=chunk_size,
                            overlap=overlap,
                            save_copy=args.save_copy,
                            dry_run=args.dry_run,
                            api_url=args.api,
                            access_password=args.password,
                            db=db,
                            kb_cfg=kb_cfg,
                            router=router,
                        )
                        results.append(res)
            except Exception as exc:
                results.append({"source": raw_src, "status": "error", "chunks": 0, "error": str(exc)})

    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        for r in results:
            st = r["status"]
            if st == "error":
                print(f"[LỖI] {r['source']} -> {r['error']}")
            elif st == "empty":
                print(f"[BỎ QUA] {r['source']} -> {r['error']}")
            elif st == "dry_run_ok":
                print(
                    f"[DRY-RUN OK] {r['source_name']} -> kho `{r['bucket']}` ({r['bucket_source']}) | "
                    f"{r['chunks']} chunks (min={r['min_chars']}, avg={r['avg_chars']}, max={r['max_chars']} ký tự)"
                )
                for w in r.get("warnings") or []:
                    print(f"    ! Lưu ý: {w}")
            else:
                extra = f" | Đã lưu bản sao: {r['saved_copy']}" if r.get("saved_copy") else ""
                print(f"[ĐÃ NẠP] {r['source_name']} -> kho `{r['bucket']}` ({r['bucket_source']}) | +{r['chunks']} chunks{extra}")
                for w in r.get("warnings") or []:
                    print(f"    ! Lưu ý: {w}")

        if args.stats or any(r["status"] == "ingested" for r in results):
            print_bucket_stats(db, kb_cfg)

    return 1 if any(r["status"] == "error" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
