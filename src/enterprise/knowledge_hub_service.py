"""Pillar 2: AI Knowledge Hub Document Catalog (Summaries + Valid Drive Links + RBAC)."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import re
from typing import Any
import unicodedata
from uuid import uuid4

from src.core.enterprise_rbac import filter_knowledge_docs_for_principal
from src.core.user_auth import AuthPrincipal
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.knowledge.schema_migrations import search_knowledge_catalog_fts

logger = logging.getLogger("iso_agent.enterprise_knowledge_hub")

_VALID_CATEGORIES: frozenset[str] = frozenset(
    {"STANDARD", "LEGAL", "CAPABILITY", "TEMPLATE", "METHODOLOGY", "SALES_PLAYBOOK", "OTHER"}
)
_VALID_VALIDITY: frozenset[str] = frozenset({"ACTIVE", "EXPIRING_SOON", "EXPIRED", "DRAFT", "ARCHIVED"})
_VALID_PUBLISH: frozenset[str] = frozenset({"DRAFT", "PUBLISHED", "INTERNAL_ONLY", "ARCHIVED"})
_VALID_VISIBILITY: frozenset[str] = frozenset({"GENERAL", "SALES_ONLY", "EXPERT_ONLY", "ADMIN_ONLY", "RESTRICTED"})


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _nfc(raw: Any) -> str:
    return unicodedata.normalize("NFC", str(raw or "").strip())


def _ascii_fold(raw: str) -> str:
    text = _nfc(raw).replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", text)
    plain = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", plain).strip().lower()


def _drive_link_from_id(drive_file_id: str) -> str:
    fid = _nfc(drive_file_id)
    if not fid:
        return ""
    if fid.startswith(("https://", "http://")):
        return fid
    return f"https://drive.google.com/file/d/{fid}/view"


def _assert_can_write_knowledge_doc(principal: AuthPrincipal | None) -> None:
    if principal is None:
        raise PermissionError("Từ chối cập nhật danh mục tri thức: thiếu thông tin xác thực.")
    if principal.is_admin or principal.permissions.can_use_delivery:
        return
    raise PermissionError("Chỉ Admin hoặc Chuyên gia có quyền Delivery mới được cập nhật danh mục tài liệu.")


def upsert_knowledge_doc(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    *,
    doc_id: str = "",
    doc_code: str = "",
    title: str,
    category: str = "STANDARD",
    rag_bucket: str = "",
    tags: list[str] | None = None,
    summary_vi: str = "",
    drive_file_id: str = "",
    drive_web_link: str = "",
    source_file_path: str = "",
    issuer_org: str = "",
    effective_date: str = "",
    expiry_date: str = "",
    validity_status: str = "ACTIVE",
    publish_status: str = "PUBLISHED",
    visibility_scope: str = "GENERAL",
    required_permission: str = "",
    content_sha256: str = "",
) -> dict[str, Any]:
    """Tạo hoặc cập nhật tài liệu trong `knowledge_document_catalog` (đồng bộ FTS5 qua trigger)."""
    _assert_can_write_knowledge_doc(principal)
    assert principal is not None
    clean_title = _nfc(title)
    if not clean_title:
        raise ValueError("title tài liệu không được để trống.")

    cat = _nfc(category).upper() or "STANDARD"
    val_st = _nfc(validity_status).upper() or "ACTIVE"
    pub_st = _nfc(publish_status).upper() or "PUBLISHED"
    vis = _nfc(visibility_scope).upper() or "GENERAL"
    if cat not in _VALID_CATEGORIES:
        raise ValueError(f"category không hợp lệ: {category!r}")
    if val_st not in _VALID_VALIDITY:
        raise ValueError(f"validity_status không hợp lệ: {validity_status!r}")
    if pub_st not in _VALID_PUBLISH:
        raise ValueError(f"publish_status không hợp lệ: {publish_status!r}")
    if vis not in _VALID_VISIBILITY:
        raise ValueError(f"visibility_scope không hợp lệ: {visibility_scope!r}")

    clean_id = _nfc(doc_id) or f"KDC-{uuid4().hex[:10].upper()}"
    clean_drive_id = _nfc(drive_file_id)
    clean_link = _nfc(drive_web_link) or _drive_link_from_id(clean_drive_id)
    tags_list = [_nfc(t) for t in (tags or []) if _nfc(t)]
    tags_json = json.dumps(tags_list, ensure_ascii=False)
    clean_code = _nfc(doc_code)
    clean_summary = _nfc(summary_vi)
    search_ascii = _ascii_fold(" ".join([clean_code, clean_title, clean_summary, " ".join(tags_list), _nfc(issuer_org)]))
    now = _now_iso()

    db.execute(
        """
        INSERT INTO knowledge_document_catalog (
            doc_id, doc_code, title, category, rag_bucket, tags_json, summary_vi,
            drive_file_id, drive_web_link, source_file_path, issuer_org,
            effective_date, expiry_date, validity_status, publish_status,
            visibility_scope, required_permission, owner_id, content_sha256,
            search_text_ascii, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(doc_id) DO UPDATE SET
            doc_code = excluded.doc_code,
            title = excluded.title,
            category = excluded.category,
            rag_bucket = excluded.rag_bucket,
            tags_json = excluded.tags_json,
            summary_vi = excluded.summary_vi,
            drive_file_id = excluded.drive_file_id,
            drive_web_link = excluded.drive_web_link,
            source_file_path = excluded.source_file_path,
            issuer_org = excluded.issuer_org,
            effective_date = excluded.effective_date,
            expiry_date = excluded.expiry_date,
            validity_status = excluded.validity_status,
            publish_status = excluded.publish_status,
            visibility_scope = excluded.visibility_scope,
            required_permission = excluded.required_permission,
            content_sha256 = excluded.content_sha256,
            search_text_ascii = excluded.search_text_ascii,
            updated_at = excluded.updated_at
        """,
        (
            clean_id, clean_code, clean_title, cat, _nfc(rag_bucket), tags_json, clean_summary,
            clean_drive_id, clean_link, _nfc(source_file_path), _nfc(issuer_org),
            _nfc(effective_date), _nfc(expiry_date), val_st, pub_st,
            vis, _nfc(required_permission), principal.canonical_owner_id, _nfc(content_sha256),
            search_ascii, now, now,
        ),
    )
    return {
        "doc_id": clean_id, "doc_code": clean_code, "title": clean_title, "category": cat,
        "summary_vi": clean_summary, "drive_file_id": clean_drive_id, "drive_web_link": clean_link,
        "validity_status": val_st, "publish_status": pub_st, "visibility_scope": vis,
        "required_permission": _nfc(required_permission),
    }


def search_knowledge_hub(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
    query: str,
    *,
    category: str = "",
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Tra cứu AI Knowledge Hub qua FTS5 và lọc cứng bằng Granular RBAC (fail-closed)."""
    if principal is None:
        return []
    safe_limit = max(1, min(50, int(limit or 10)))
    raw_hits = search_knowledge_catalog_fts(db, query, category=category, limit=safe_limit * 3)
    allowed = filter_knowledge_docs_for_principal(raw_hits, principal, db)
    return allowed[:safe_limit]


def _infer_visibility_for_bucket(bucket: str) -> str:
    low = str(bucket or "").strip().lower()
    if "sales" in low:
        return "SALES_ONLY"
    if "doc_control" in low or "formatting" in low:
        return "EXPERT_ONLY"
    return "GENERAL"


def _category_for_bucket(bucket: str) -> str:
    low = bucket.lower()
    if "iso" in low:
        return "STANDARD"
    if "law" in low:
        return "LEGAL"
    return "TEMPLATE"


def _sync_drive_rows(db: DualDatabaseAdapter, principal: AuthPrincipal) -> int:
    try:
        drive_rows = db.fetchall(
            "SELECT drive_file_id, COALESCE(file_path, ''), COALESCE(bucket, ''), COALESCE(content_sha256, '') FROM drive_sync_registry"
        )
    except Exception as exc:
        logger.debug("Bỏ qua drive_sync_registry khi đồng bộ Knowledge Hub: %s", exc)
        return 0
    count = 0
    for r in drive_rows:
        fid, fpath, bucket, sha = (str(r[i] or "") for i in range(4))
        fname = fpath.replace("\\", "/").rsplit("/", 1)[-1] or fid
        if not fid:
            continue
        upsert_knowledge_doc(
            db, principal, doc_id=f"DRV-{fid[:24]}", doc_code=fname[:40], title=fname,
            category=_category_for_bucket(bucket), rag_bucket=bucket,
            summary_vi=f"Tài liệu đồng bộ từ Google Drive ({bucket}): {fname}.",
            drive_file_id=fid, drive_web_link=_drive_link_from_id(fid),
            source_file_path=fpath, visibility_scope=_infer_visibility_for_bucket(bucket),
            content_sha256=sha,
        )
        count += 1
    return count


def _sync_legal_rows(db: DualDatabaseAdapter, principal: AuthPrincipal) -> int:
    try:
        legal_rows = db.fetchall(
            "SELECT doc_code, title, COALESCE(issuing_body, ''), COALESCE(effective_date, ''), "
            "COALESCE(expiry_date, ''), COALESCE(validity_status, 'ACTIVE'), "
            "COALESCE(rag_bucket, 'kb_vietnam_laws'), COALESCE(summary_vi, '') FROM legal_documents"
        )
    except Exception as exc:
        logger.debug("Bỏ qua legal_documents khi đồng bộ Knowledge Hub: %s", exc)
        return 0
    count = 0
    for r in legal_rows:
        code, title, issuer, eff_date, exp_date, st, bucket, summ = (str(r[i] or "") for i in range(8))
        if not code or not title:
            continue
        val_st = st.upper() if st.upper() in _VALID_VALIDITY else ("EXPIRED" if "het" in st.lower() else "ACTIVE")
        upsert_knowledge_doc(
            db, principal, doc_id=f"LAW-{_ascii_fold(code).replace(' ', '_')[:32]}", doc_code=code, title=title,
            category="LEGAL", rag_bucket=bucket or "kb_vietnam_laws",
            summary_vi=summ or f"Văn bản pháp lý {code} ({issuer or 'Cơ quan ban hành'}) — {title}.",
            issuer_org=issuer, effective_date=eff_date, expiry_date=exp_date,
            validity_status=val_st, visibility_scope="GENERAL",
        )
        count += 1
    return count


def sync_drive_registry_to_catalog(
    db: DualDatabaseAdapter,
    principal: AuthPrincipal | None,
) -> dict[str, int]:
    """Đồng bộ idempotent `drive_sync_registry` & `legal_documents` sang `knowledge_document_catalog` (chỉ Admin)."""
    if principal is None or not principal.is_admin:
        raise PermissionError("Chỉ Admin mới có quyền đồng bộ danh mục Knowledge Hub.")
    return {
        "synced_drive": _sync_drive_rows(db, principal),
        "synced_legal": _sync_legal_rows(db, principal),
    }
