"""Sales Knowledge Base Scanner & Upload Ingestor (`kb_sales_playbook` & `kb_org_products`).

- Restricts uploads strictly to `{"kb_sales_playbook", "kb_org_products"}` (Admin-only).
- Validates filename (`Path(name).name` + regex whitelist, zero path traversal) & byte size (`max_upload_size_mb`).
- Converts `.docx`/`.pdf`/`.xlsx`/`.txt` via `convert_file_to_structured_markdown`, handles `.md` (NFC + frontmatter/chunk check)
  and `.html`/`.htm` (tag stripping -> structured Markdown), and ingests via `ingest_text_to_bucket(..., caller_agent="librarian")`.
"""

from __future__ import annotations

from datetime import datetime
import html as html_lib
import logging
from pathlib import Path
import re
import tempfile
import unicodedata
from typing import Any

import yaml

from src.core.settings import PROJECT_ROOT, get_settings
from src.core.user_auth import AuthPrincipal
from src.formatting.tcvn6909_validator import normalize_tcvn6909
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.ingestion import ingest_text_to_bucket, init_rag_schema
from src.knowledge.rag_pipeline import clear_rag_vector_cache
from src.sales.exporters.tcvn6909 import is_strict_nfc
from src.tools.markdown_converter import convert_file_to_structured_markdown

logger = logging.getLogger("iso_agent.sales_rag_ingestor")

ALLOWED_SALES_UPLOAD_BUCKETS: frozenset[str] = frozenset({"kb_sales_playbook", "kb_org_products"})
SUPPORTED_UPLOAD_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".docx",
        ".doc",
        ".pdf",
        ".xlsx",
        ".xls",
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".bmp",
        ".tif",
        ".tiff",
        ".txt",
        ".md",
        ".html",
        ".htm",
    }
)
_SAFE_FILENAME_RE = re.compile(r"^[A-Za-z0-9\u00C0-\u1EF9._\- ]{1,160}$")

R2_SALES_RAG_DOCS: dict[str, tuple[str, str]] = {
    "giao_trinh_nscl_dh_bach_khoa.md": ("kb_productivity_tools", "02_productivity_tools"),
    "hang_nhap_khau_hop_quy_kiem_tra_nha_nuoc_2026.md": ("kb_conformity_regulations", "03_conformity_regulations"),
    "phan_loai_ma_hs_va_hang_hoa_nhom_2_hop_quy.md": ("kb_conformity_regulations", "03_conformity_regulations"),
    "tieu_chuan_phap_ly_nong_nghiep_vietgap_huu_co_2026.md": ("kb_conformity_regulations", "03_conformity_regulations"),
    "phap_ly_an_toan_thuc_pham_ghp_haccp_2026.md": ("kb_vietnam_laws", "07_vietnam_laws"),
    "phap_ly_chung_chat_luong_sphh_moi_truong_2026.md": ("kb_vietnam_laws", "07_vietnam_laws"),
    "sample_luat_78_2025_qh15_rag.md": ("kb_vietnam_laws", "07_vietnam_laws"),
}

SALES_BUCKET_DIRS: dict[str, str] = {
    "kb_org_products": "08_org_products",
    "kb_sales_playbook": "09_sales_playbook",
}


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text or "")


def validate_safe_upload_filename(raw_filename: str | None) -> str:
    """Validate upload filename against path traversal and unsafe characters."""
    raw = str(raw_filename or "").strip()
    if not raw:
        raise ValueError("Tên tệp tải lên không được để trống.")
    if "\x00" in raw or "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError("Tên tệp không hợp lệ (phát hiện ký tự đường dẫn hoặc `..`).")
    leaf = Path(raw).name.strip()
    if not leaf or leaf in (".", "..") or leaf.startswith("."):
        raise ValueError("Tên tệp không hợp lệ.")
    norm_leaf = _nfc(leaf)
    if not _SAFE_FILENAME_RE.fullmatch(norm_leaf):
        raise ValueError(
            "Tên tệp chỉ được chứa chữ cái, chữ số, dấu cách, `.`, `_`, `-` (tối đa 160 ký tự)."
        )
    ext = Path(norm_leaf).suffix.lower()
    if ext not in SUPPORTED_UPLOAD_EXTENSIONS:
        raise ValueError(
            f"Định dạng '{ext or '(trống)'}' không được hỗ trợ. Chỉ chấp nhận: {', '.join(sorted(SUPPORTED_UPLOAD_EXTENSIONS))}."
        )
    return norm_leaf


def _strip_html_to_markdown(raw_html: str) -> str:
    cleaned = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", raw_html, flags=re.IGNORECASE | re.DOTALL)
    for lvl in range(1, 7):
        cleaned = re.sub(
            rf"<h{lvl}[^>]*>(.*?)</h{lvl}>",
            lambda m, lv=lvl: f"\n\n{'#' * lv} {re.sub(r'<[^>]+>', ' ', m.group(1)).strip()}\n\n",
            cleaned,
            flags=re.IGNORECASE | re.DOTALL,
        )
    cleaned = re.sub(r"<li[^>]*>(.*?)</li>", lambda m: f"\n- {re.sub(r'<[^>]+>', ' ', m.group(1)).strip()}", cleaned, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"</?(?:p|div|br|tr|section|article|table|thead|tbody)[^>]*>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<t[hd][^>]*>(.*?)</t[hd]>", lambda m: f" {re.sub(r'<[^>]+>', ' ', m.group(1)).strip()} |", cleaned, flags=re.IGNORECASE | re.DOTALL)
    plain = re.sub(r"<[^>]+>", " ", cleaned)
    plain = html_lib.unescape(plain)
    lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in plain.splitlines()]
    return normalize_tcvn6909("\n".join(ln for ln in lines if ln)).strip()


def _validate_and_prepare_markdown(raw_text: str, filename: str) -> tuple[str, dict[str, Any], list[str]]:
    """Normalize Markdown to NFC, validate optional YAML frontmatter and chunk structure."""
    warnings: list[str] = []
    if not is_strict_nfc(raw_text):
        warnings.append("Đã tự động chuẩn hóa văn bản sang Unicode NFC (TCVN 6909:2001).")
    text_nfc = normalize_tcvn6909(raw_text).lstrip("\ufeff").strip()
    if not text_nfc:
        raise ValueError(f"Tệp Markdown '{filename}' không có nội dung.")

    meta_out: dict[str, Any] = {}
    body = text_nfc
    if text_nfc.startswith("---"):
        parts = re.split(r"^---\s*$", text_nfc, maxsplit=2, flags=re.MULTILINE)
        if len(parts) < 3:
            raise ValueError("YAML Frontmatter trong tệp Markdown thiếu dấu đóng `---`.")
        try:
            parsed_fm = yaml.safe_load(parts[1])
        except yaml.YAMLError as exc:
            raise ValueError(f"Lỗi cú pháp YAML Frontmatter: {exc}") from exc
        if parsed_fm is not None and not isinstance(parsed_fm, dict):
            raise ValueError("YAML Frontmatter phải là đối tượng key-value hợp lệ.")
        if isinstance(parsed_fm, dict):
            meta_out = {str(k): v for k, v in parsed_fm.items()}
        body = parts[2].strip()
        if not body:
            raise ValueError("Phần nội dung sau YAML Frontmatter không được để trống.")

    headings = re.findall(r"^#{1,3}\s+(.+)$", body, flags=re.MULTILINE)
    if not headings:
        stem_title = _nfc(Path(filename).stem.replace("_", " ").replace("-", " ").strip()) or filename
        body = f"# {stem_title}\n\n## CHUNK: Nội dung tài liệu\n\n{body}"
        warnings.append("Tệp Markdown chưa có đề mục `#`/`##` — đã tự động bọc cấu trúc chunk chuẩn.")

    return body, meta_out, warnings


def scan_sales_rag_docs(
    db: DualDatabaseAdapter | None = None,
    *,
    check_nfc: bool = True,
    knowledge_dir: Path | None = None,
) -> dict[str, Any]:
    """Scan Sales KB folders (`08_org_products`, `09_sales_playbook`) + 7 R2 KB docs & `rag_chunks` counts."""
    adapter = db or DualDatabaseAdapter()
    init_rag_schema(adapter)
    kb_root = knowledge_dir or (PROJECT_ROOT / "knowledge_base")

    chunk_counts: dict[tuple[str, str], int] = {}
    bucket_totals: dict[str, int] = {}
    try:
        rows = adapter.fetchall(
            "SELECT bucket, source_file, COUNT(*) FROM rag_chunks GROUP BY bucket, source_file"
        )
        for bkt, src, cnt in rows:
            b_s = str(bkt)
            s_s = _nfc(str(src))
            c_i = int(cnt or 0)
            chunk_counts[(b_s, s_s)] = c_i
            bucket_totals[b_s] = bucket_totals.get(b_s, 0) + c_i
    except Exception as exc:
        logger.debug("Không truy vấn được rag_chunks khi scan Sales KB: %s", exc)

    results: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    def _inspect_disk_file(fp: Path, bucket_id: str, category: str) -> None:
        fname = _nfc(fp.name)
        seen_pairs.add((bucket_id, fname))
        errors: list[str] = []
        warnings: list[str] = []
        nfc_ok = True
        if check_nfc and fp.suffix.lower() in (".md", ".txt", ".html", ".htm"):
            try:
                raw = fp.read_text(encoding="utf-8")
                if not is_strict_nfc(raw):
                    nfc_ok = False
                    errors.append("Chưa chuẩn hóa Unicode NFC (TCVN 6909:2001).")
            except UnicodeDecodeError:
                nfc_ok = False
                errors.append("Không phải tệp UTF-8 hợp lệ.")
        cnt = chunk_counts.get((bucket_id, fname), 0)
        if cnt == 0:
            warnings.append("Chưa có chunk nào trong `rag_chunks` (chưa nạp/reindex).")
        results.append(
            {
                "filename": fname,
                "bucket_id": bucket_id,
                "category": category,
                "file_path": str(fp),
                "exists_on_disk": True,
                "size_bytes": int(fp.stat().st_size),
                "rag_chunks_count": cnt,
                "chunks_count": cnt,
                "nfc_valid": nfc_ok,
                "passed": len(errors) == 0,
                "errors": errors,
                "warnings": warnings,
            }
        )

    for bucket_id, subdir in SALES_BUCKET_DIRS.items():
        bdir = kb_root / subdir
        if bdir.is_dir():
            for fp in sorted(bdir.rglob("*")):
                if (
                    fp.is_file()
                    and "_converted_markdown" not in fp.parts
                    and fp.suffix.lower() in SUPPORTED_UPLOAD_EXTENSIONS
                    and not fp.name.upper().startswith("README")
                ):
                    _inspect_disk_file(fp, bucket_id, "sales_bucket")

    for fname, (bucket_id, subdir) in R2_SALES_RAG_DOCS.items():
        fp = kb_root / subdir / fname
        if fp.is_file():
            _inspect_disk_file(fp, bucket_id, "r2_kb_doc")
        else:
            cnt = chunk_counts.get((bucket_id, _nfc(fname)), 0)
            seen_pairs.add((bucket_id, _nfc(fname)))
            results.append(
                {
                    "filename": _nfc(fname),
                    "bucket_id": bucket_id,
                    "category": "r2_kb_doc",
                    "file_path": str(fp),
                    "exists_on_disk": False,
                    "size_bytes": 0,
                    "rag_chunks_count": cnt,
                    "chunks_count": cnt,
                    "nfc_valid": True,
                    "passed": False,
                    "errors": [f"Thiếu tệp nguồn tại `{subdir}/{fname}`."],
                    "warnings": [],
                }
            )

    # Also include uploaded DB-only sources in kb_sales_playbook / kb_org_products
    for (bkt, src), cnt in sorted(chunk_counts.items()):
        if bkt in ALLOWED_SALES_UPLOAD_BUCKETS and (bkt, src) not in seen_pairs:
            results.append(
                {
                    "filename": src,
                    "bucket_id": bkt,
                    "category": "uploaded_db_doc",
                    "file_path": "",
                    "exists_on_disk": False,
                    "size_bytes": 0,
                    "rag_chunks_count": cnt,
                    "chunks_count": cnt,
                    "nfc_valid": True,
                    "passed": True,
                    "errors": [],
                    "warnings": [],
                }
            )

    passed_files = sum(1 for r in results if r["passed"])
    return {
        "ok": True,
        "total_files": len(results),
        "passed_files": passed_files,
        "failed_files": len(results) - passed_files,
        "total_rag_chunks": sum(int(r["rag_chunks_count"]) for r in results),
        "bucket_counts": {
            b: bucket_totals.get(b, 0)
            for b in ("kb_sales_playbook", "kb_org_products", "kb_productivity_tools", "kb_conformity_regulations", "kb_vietnam_laws")
        },
        "results": results,
    }


def upload_sales_rag_document(
    *,
    filename: str,
    content_bytes: bytes,
    bucket_id: str = "kb_sales_playbook",
    principal: AuthPrincipal | None = None,
    db: DualDatabaseAdapter | None = None,
    router: Any | None = None,
    extra_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Validate and ingest an uploaded `.docx/.pdf/.xlsx/.txt/.md/.html` document into a Sales KB bucket."""
    if principal is not None and not principal.is_admin:
        raise PermissionError("Chỉ Quản trị viên (Admin) mới được phép tải tài liệu lên Kho Tri Thức Sales.")

    clean_bucket = str(bucket_id or "").strip()
    if clean_bucket not in ALLOWED_SALES_UPLOAD_BUCKETS:
        raise ValueError(
            f"Chỉ cho phép nạp tài liệu Sales vào các kho {sorted(ALLOWED_SALES_UPLOAD_BUCKETS)}, nhận được '{clean_bucket}'."
        )

    safe_name = validate_safe_upload_filename(filename)
    if not content_bytes:
        raise ValueError("Tệp tải lên bị rỗng.")

    settings = get_settings()
    max_mb = max(1, int(settings.max_upload_size_mb))
    max_bytes = max_mb * 1024 * 1024
    if len(content_bytes) > max_bytes:
        raise ValueError(f"Tệp '{safe_name}' vượt quá giới hạn dung lượng {max_mb} MB.")

    adapter = db or DualDatabaseAdapter()
    init_rag_schema(adapter)
    ext = Path(safe_name).suffix.lower()
    warnings: list[str] = []
    meta_extra: dict[str, Any] = {
        "origin": "sales_rag_upload",
        "uploaded_at": datetime.now().isoformat(timespec="seconds"),
        **(extra_metadata or {}),
    }

    if ext == ".md":
        try:
            raw_md = content_bytes.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Tệp Markdown '{safe_name}' phải dùng mã hóa UTF-8.") from exc
        md_body, fm_meta, md_warns = _validate_and_prepare_markdown(raw_md, safe_name)
        warnings.extend(md_warns)
        if fm_meta:
            meta_extra["frontmatter"] = fm_meta
        converter_engine = "markdown_direct_nfc"
    elif ext in (".html", ".htm"):
        try:
            raw_html = content_bytes.decode("utf-8")
        except UnicodeDecodeError:
            raw_html = content_bytes.decode("utf-8", errors="replace")
            warnings.append("Đã tự động khôi phục ký tự lỗi UTF-8 trong tệp HTML.")
        md_body = _strip_html_to_markdown(raw_html)
        if not md_body:
            raise ValueError(f"Tệp HTML '{safe_name}' không có nội dung văn bản trích xuất được.")
        converter_engine = "html_strip_structured_md"
    else:
        with tempfile.TemporaryDirectory(prefix="sales_rag_up_") as td:
            base_dir = Path(td).resolve()
            tmp_file = (base_dir / safe_name).resolve()
            if not tmp_file.is_relative_to(base_dir):
                raise ValueError("Đường dẫn tệp tải lên không hợp lệ.")
            tmp_file.write_bytes(content_bytes)
            conv = convert_file_to_structured_markdown(tmp_file, router=router)
            md_body = normalize_tcvn6909(conv.markdown_body or "").strip()
            converter_engine = conv.converter_engine
            meta_extra["used_gemini_ocr"] = bool(conv.used_gemini_ocr)
            if not md_body:
                raise ValueError(f"Không trích xuất được nội dung văn bản từ tệp '{safe_name}'.")

    chunks_count = ingest_text_to_bucket(
        raw_text=md_body,
        source_name=safe_name,
        bucket_id=clean_bucket,
        extra_metadata=meta_extra,
        db=adapter,
        router=router,
        caller_agent="librarian",
    )
    clear_rag_vector_cache()

    return {
        "ok": True,
        "filename": safe_name,
        "bucket_id": clean_bucket,
        "size_bytes": len(content_bytes),
        "chunks_ingested": int(chunks_count),
        "converter_engine": converter_engine,
        "warnings": warnings,
    }
