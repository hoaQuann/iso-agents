"""Workspace Drive & Local Storage Service for CRM Khach hang 360.

Provisions and manages the 7 standard business-line folders under
``99_DU_AN_KHACH_HANG_DAU_RA/[MST]_[Ten_DN]/`` with strict path-traversal
isolation, Tru cot 01 template protection, DriveMCPClient integration,
clean local fallback, and fail-closed RBAC.
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import logging
import mimetypes
from pathlib import Path
import re
from typing import Any, Protocol, runtime_checkable
import unicodedata
from uuid import uuid4

from pydantic import BaseModel, Field

from src.core.settings import PROJECT_ROOT
from src.core.user_auth import AuthPrincipal
from src.crm.capability_service import ascii_fold, normalize_nfc
from src.crm.crm_service import (
    CrmAccountRecord,
    CrmService,
    assert_account_access,
    ensure_crm_360_schema,
)
from src.knowledge.db_adapter import DualDatabaseAdapter
from src.protocols.mcp_client import DriveMCPClient

logger = logging.getLogger("iso_agent.crm_workspace")

WORKSPACE_DRIVE_ROOT_LABEL = "99_DU_AN_KHACH_HANG_DAU_RA"

STANDARD_WORKSPACE_FOLDERS: tuple[tuple[str, str], ...] = (
    ("00_LEGAL", "00_Ho_So_Phap_Ly_Doanh_Nghiep"),
    ("01_CONSULTING", "01_Tu_Van_Xay_Dung_He_Thong"),
    ("02_CERTIFICATION", "02_Chung_Nhan_HTQL_Hop_Chuan_Hop_Quy"),
    ("03_TESTING", "03_Thu_Nghiem_Hieu_Chuan_Lab"),
    ("04_TRAINING", "04_Dao_Tao_Nhan_Thuc_DGNB"),
    ("05_INSPECTION", "05_Giam_Dinh_Kiem_Dinh"),
    ("06_SALES", "06_Bao_Gia_Hop_Dong_Nghiem_Thu"),
)

BUSINESS_LINE_TO_FOLDER_KEY: dict[str, str] = {
    "CONSULTING": "01_CONSULTING",
    "CERTIFICATION": "02_CERTIFICATION",
    "TESTING": "03_TESTING",
    "TRAINING": "04_TRAINING",
    "INSPECTION": "05_INSPECTION",
    "SALES": "06_SALES",
    "LEGAL": "00_LEGAL",
}

_FOLDER_KEY_TO_NAME: dict[str, str] = dict(STANDARD_WORKSPACE_FOLDERS)

_WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON", "PRN", "AUX", "NUL",
        "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8", "COM9",
        "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    }
)

_FORBIDDEN_PILLAR1_PATTERNS: tuple[str, ...] = (
    "01_tai_lieu_mau",
    "tai_lieu_mau",
    "02_he_thong_iso_don_le",
    "01_he_thong_ims",
    "02_tieu_chuan_goc",
    "03_van_ban_phap_luat",
    "het_hieu_luc",
)

_FOLDER_SELECT = """
    SELECT folder_id, account_id, engagement_id, parent_folder_id, folder_key,
           folder_name, relative_path, drive_parent_root_label, drive_folder_id,
           drive_web_link, local_path, sync_status, owner_id, created_at, updated_at
    FROM crm_workspace_folders
""".strip()

_FILE_SELECT = """
    SELECT file_id, account_id, folder_id, engagement_id, file_name,
           stored_rel_path, mime_type, size_bytes, sha256, source_origin,
           source_ref_id, drive_file_id, drive_web_link, local_file_path,
           sync_status, owner_id, uploaded_by, is_deleted, created_at, updated_at
    FROM crm_workspace_files
""".strip()


# ---------------------------------------------------------------------------
# Drive Backend Protocol & Path Security
# ---------------------------------------------------------------------------


@runtime_checkable
class WorkspaceDriveBackend(Protocol):
    """Protocol for Drive backends compatible with WorkspaceDriveService."""

    def ensure_folder_path(
        self,
        path_segments: list[str],
        *,
        parent_label: str = WORKSPACE_DRIVE_ROOT_LABEL,
    ) -> dict[str, str]: ...

    def list_folder_files(self, folder_id: str) -> list[dict[str, Any]]: ...

    def upload_file_to_folder(
        self,
        folder_id: str,
        file_name: str,
        content_bytes: bytes,
        mime_type: str,
    ) -> dict[str, str]: ...

    def get_file_web_link(self, file_id: str) -> str: ...


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _check_forbidden_target(text: str) -> None:
    folded = ascii_fold(text).replace(" ", "_").replace("-", "_")
    compact = re.sub(r"[^a-z0-9_]+", "_", folded).strip("_")
    if compact == "templates" or compact.startswith("templates_"):
        raise ValueError(f"Tu choi ten thu muc/tep thuoc khu vuc cam (Templates): {text!r}")
    for pat in _FORBIDDEN_PILLAR1_PATTERNS:
        if pat in compact:
            raise ValueError(f"Tu choi truy cap/ghi vao khu vuc cam ({pat}): {text!r}")


def _check_common_unsafe_name(raw: str, *, allow_spaces: bool) -> str:
    if not isinstance(raw, str):
        raise ValueError("Ten tep/thu muc phai la chuoi.")
    if "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        raise ValueError("Ten tep/thu muc chua ky tu dieu khien hoac null byte.")
    if "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError(f"Phat hien ky tu duong dan khong hop le (path traversal): {raw!r}")
    if re.match(r"^[A-Za-z]:", raw.strip()):
        raise ValueError(f"Phat hien ky tu o dia khong hop le: {raw!r}")

    nfc = normalize_nfc(raw)
    if not nfc or nfc in {".", ".."}:
        raise ValueError("Ten tep/thu muc khong duoc de trong hoac la '.' / '..'.")
    if nfc.startswith(".") or nfc.startswith("_"):
        raise ValueError(f"Tu choi ten an hoac tien to '_' cam: {nfc!r}")
    _check_forbidden_target(nfc)

    stem_upper = Path(nfc).stem.upper().strip()
    if nfc.upper() in _WINDOWS_RESERVED_NAMES or stem_upper in _WINDOWS_RESERVED_NAMES:
        raise ValueError(f"Ten tep/thu muc trung ten danh rieng cua he dieu hanh: {nfc!r}")
    if not allow_spaces and re.search(r"\s", nfc):
        raise ValueError(f"Ten segment khong duoc chua khoang trang: {nfc!r}")
    return nfc


def assert_safe_workspace_segment(seg: str) -> str:
    """Validate a workspace folder segment strictly (fail-closed)."""
    nfc = _check_common_unsafe_name(seg, allow_spaces=False)
    if re.search(r'[<>:"|?*]', nfc):
        raise ValueError(f"Segment chua ky tu cam: {nfc!r}")
    return nfc


def sanitize_workspace_filename(raw_name: str) -> str:
    """Validate and sanitize a workspace filename while rejecting path traversal."""
    nfc = _check_common_unsafe_name(raw_name, allow_spaces=True)
    cleaned = re.sub(r'[<>:"|?*]+', "_", nfc).strip()
    if not cleaned or cleaned in {".", ".."} or cleaned.startswith((".", "_")):
        raise ValueError(f"Ten tep sau chuan hoa khong hop le: {raw_name!r}")
    _check_forbidden_target(cleaned)
    return cleaned[:180]


def _make_safe_root_part(raw: Any, fallback: str) -> str:
    text = normalize_nfc(raw).replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", text)
    ascii_only = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    cleaned = re.sub(r"[^A-Za-z0-9-]+", "_", ascii_only).strip("._-")
    cleaned = re.sub(r"_+", "_", cleaned)
    return cleaned[:50] or fallback


def _resolve_within_base(base_dir: Path, *parts: str) -> Path:
    resolved_base = base_dir.resolve()
    candidate = resolved_base
    for part in parts:
        candidate = candidate / part
    resolved_cand = candidate.resolve()
    if not resolved_cand.is_relative_to(resolved_base):
        raise ValueError(f"Duong dan vuot ra ngoai thu muc goc cho phep: {resolved_cand}")
    return resolved_cand


def _resolve_folder_key(raw_key: str) -> str:
    clean = normalize_nfc(raw_key).upper()
    if clean in _FOLDER_KEY_TO_NAME:
        return clean
    if clean in BUSINESS_LINE_TO_FOLDER_KEY:
        return BUSINESS_LINE_TO_FOLDER_KEY[clean]
    raise ValueError(f"folder_key khong hop le: {raw_key!r}")


# ---------------------------------------------------------------------------
# Pydantic v2 Models
# ---------------------------------------------------------------------------


class WorkspaceFolderRecord(BaseModel):
    folder_id: str
    account_id: str
    engagement_id: str = ""
    parent_folder_id: str = ""
    folder_key: str
    folder_name: str
    relative_path: str
    drive_parent_root_label: str = WORKSPACE_DRIVE_ROOT_LABEL
    drive_folder_id: str = ""
    drive_web_link: str = ""
    local_path: str = ""
    sync_status: str = "LOCAL_ONLY"
    owner_id: str = ""
    created_at: str = ""
    updated_at: str = ""


class WorkspaceFileRecord(BaseModel):
    file_id: str
    account_id: str
    folder_id: str
    engagement_id: str = ""
    file_name: str
    stored_rel_path: str = ""
    mime_type: str = "application/octet-stream"
    size_bytes: int = 0
    sha256: str = ""
    source_origin: str = "MANUAL_UPLOAD"
    source_ref_id: str = ""
    drive_file_id: str = ""
    drive_web_link: str = ""
    local_file_path: str = ""
    sync_status: str = "LOCAL_ONLY"
    owner_id: str = ""
    uploaded_by: str = ""
    is_deleted: bool = False
    created_at: str = ""
    updated_at: str = ""


class WorkspaceProvisionResult(BaseModel):
    account_id: str
    engagement_id: str = ""
    root_folder_name: str
    drive_parent_root_label: str = WORKSPACE_DRIVE_ROOT_LABEL
    drive_root_folder_id: str = ""
    drive_root_web_link: str = ""
    local_root_path: str = ""
    sync_status: str = "LOCAL_ONLY"
    folders: list[WorkspaceFolderRecord] = Field(default_factory=list)


def _row_to_folder(row: tuple[Any, ...]) -> WorkspaceFolderRecord:
    return WorkspaceFolderRecord(
        folder_id=str(row[0]),
        account_id=str(row[1]),
        engagement_id=str(row[2] or ""),
        parent_folder_id=str(row[3] or ""),
        folder_key=str(row[4] or ""),
        folder_name=str(row[5]),
        relative_path=str(row[6]),
        drive_parent_root_label=str(row[7] or WORKSPACE_DRIVE_ROOT_LABEL),
        drive_folder_id=str(row[8] or ""),
        drive_web_link=str(row[9] or ""),
        local_path=str(row[10] or ""),
        sync_status=str(row[11] or "LOCAL_ONLY"),
        owner_id=str(row[12] or ""),
        created_at=str(row[13] or ""),
        updated_at=str(row[14] or ""),
    )


def _row_to_file(row: tuple[Any, ...]) -> WorkspaceFileRecord:
    return WorkspaceFileRecord(
        file_id=str(row[0]),
        account_id=str(row[1]),
        folder_id=str(row[2]),
        engagement_id=str(row[3] or ""),
        file_name=str(row[4]),
        stored_rel_path=str(row[5] or ""),
        mime_type=str(row[6] or "application/octet-stream"),
        size_bytes=int(row[7] or 0),
        sha256=str(row[8] or ""),
        source_origin=str(row[9] or "MANUAL_UPLOAD"),
        source_ref_id=str(row[10] or ""),
        drive_file_id=str(row[11] or ""),
        drive_web_link=str(row[12] or ""),
        local_file_path=str(row[13] or ""),
        sync_status=str(row[14] or "LOCAL_ONLY"),
        owner_id=str(row[15] or ""),
        uploaded_by=str(row[16] or ""),
        is_deleted=bool(row[17]),
        created_at=str(row[18] or ""),
        updated_at=str(row[19] or ""),
    )


def _select_drive_backend(explicit_client: Any) -> WorkspaceDriveBackend | None:
    if explicit_client is not None:
        return explicit_client if isinstance(explicit_client, WorkspaceDriveBackend) else None
    try:
        candidate = DriveMCPClient()
    except Exception as exc:
        logger.debug("Khoi tao DriveMCPClient fallback sang local: %s", exc)
        return None
    return candidate if isinstance(candidate, WorkspaceDriveBackend) else None


# ---------------------------------------------------------------------------
# WorkspaceDriveService
# ---------------------------------------------------------------------------


class WorkspaceDriveService:
    """Service provisioning & managing 7-folder customer workspaces on Drive/local."""

    def __init__(
        self,
        db: DualDatabaseAdapter | None = None,
        *,
        drive_client: Any = None,
        local_root: Path | str | None = None,
    ) -> None:
        self.db = db or DualDatabaseAdapter()
        ensure_crm_360_schema(self.db)
        self._crm = CrmService(self.db)
        self.drive_client: WorkspaceDriveBackend | None = _select_drive_backend(drive_client)
        base_dir = Path(local_root) if local_root is not None else (PROJECT_ROOT / "outputs" / "crm_workspaces")
        self.local_root = base_dir.resolve()
        self.local_root.mkdir(parents=True, exist_ok=True)

    def _require_account_access(
        self,
        principal: AuthPrincipal | None,
        account_id: str,
        *,
        require_write: bool,
    ) -> CrmAccountRecord:
        if principal is None:
            raise PermissionError("Tu choi truy cap workspace CRM: thieu thong tin xac thuc.")
        account = self._crm._fetch_account_raw(account_id)
        if account is None:
            raise ValueError(f"Khong tim thay khach hang CRM: {account_id!r}")
        assert_account_access(self.db, principal, account, require_write=require_write)
        return account

    def _determine_root_folder_name(self, account: CrmAccountRecord) -> str:
        existing = self.db.fetchone(
            "SELECT relative_path FROM crm_workspace_folders WHERE account_id = ? ORDER BY folder_key ASC LIMIT 1",
            (account.account_id,),
        )
        if existing is not None and "/" in str(existing[0]):
            return assert_safe_workspace_segment(str(existing[0]).split("/", 1)[0])
        mst = _make_safe_root_part(account.tax_code or account.account_code, "KH")
        dn = _make_safe_root_part(account.short_name or account.company_name, "DN")
        return assert_safe_workspace_segment(f"{mst}_{dn}")

    def _ensure_drive_folder(self, segments: list[str]) -> tuple[str, str, str]:
        if self.drive_client is None:
            return "", "", "LOCAL_ONLY"
        try:
            res = self.drive_client.ensure_folder_path(
                segments,
                parent_label=WORKSPACE_DRIVE_ROOT_LABEL,
            ) or {}
            fid = normalize_nfc(res.get("folder_id") or "")
            link = normalize_nfc(res.get("web_link") or "")
            return fid, link, ("SYNCED" if fid else "LOCAL_ONLY")
        except Exception as exc:
            logger.warning("Drive ensure_folder_path that bai cho %s, fallback local: %s", segments, exc)
            return "", "", "LOCAL_ONLY"

    def _upsert_workspace_folder(
        self,
        *,
        account: CrmAccountRecord,
        engagement_id: str,
        parent_folder_id: str,
        folder_key: str,
        folder_name: str,
        relative_path: str,
        local_path: str,
        drive_folder_id: str,
        drive_web_link: str,
        sync_status: str,
    ) -> WorkspaceFolderRecord:
        now = _now_iso()
        existing = self.db.fetchone(
            f"{_FOLDER_SELECT} WHERE account_id = ? AND folder_key = ? LIMIT 1",
            (account.account_id, folder_key),
        )
        if existing is None:
            existing = self.db.fetchone(
                f"{_FOLDER_SELECT} WHERE relative_path = ? LIMIT 1",
                (relative_path,),
            )
        if existing is not None:
            rec = _row_to_folder(existing)
            eff_drive_id = drive_folder_id or rec.drive_folder_id
            eff_link = drive_web_link or rec.drive_web_link
            eff_sync = "SYNCED" if eff_drive_id else sync_status
            eff_eng = engagement_id or rec.engagement_id
            self.db.execute(
                """
                UPDATE crm_workspace_folders
                SET engagement_id = ?, parent_folder_id = ?, local_path = ?,
                    drive_folder_id = ?, drive_web_link = ?, sync_status = ?, updated_at = ?
                WHERE folder_id = ?
                """,
                (
                    eff_eng,
                    parent_folder_id or rec.parent_folder_id,
                    local_path,
                    eff_drive_id,
                    eff_link,
                    eff_sync,
                    now,
                    rec.folder_id,
                ),
            )
            row = self.db.fetchone(f"{_FOLDER_SELECT} WHERE folder_id = ?", (rec.folder_id,))
            return _row_to_folder(row)  # type: ignore[arg-type]

        fid = f"CRM-WSF-{uuid4().hex[:10].upper()}"
        self.db.execute(
            """
            INSERT INTO crm_workspace_folders (
                folder_id, account_id, engagement_id, parent_folder_id, folder_key,
                folder_name, relative_path, drive_parent_root_label, drive_folder_id,
                drive_web_link, local_path, sync_status, owner_id, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fid, account.account_id, engagement_id, parent_folder_id, folder_key,
                folder_name, relative_path, WORKSPACE_DRIVE_ROOT_LABEL, drive_folder_id,
                drive_web_link, local_path, sync_status, account.owner_id, now, now,
            ),
        )
        row = self.db.fetchone(f"{_FOLDER_SELECT} WHERE folder_id = ?", (fid,))
        return _row_to_folder(row)  # type: ignore[arg-type]

    def provision_account_workspace(
        self,
        principal: AuthPrincipal | None,
        account_id: str,
        *,
        engagement_id: str = "",
    ) -> WorkspaceProvisionResult:
        """Idempotently provision root ``[MST]_[Ten_DN]`` + 7 standard folders."""
        account = self._require_account_access(principal, account_id, require_write=True)
        root_name = self._determine_root_folder_name(account)
        root_dir = _resolve_within_base(self.local_root, root_name)
        root_dir.mkdir(parents=True, exist_ok=True)

        root_drive_id, root_drive_link, root_sync = self._ensure_drive_folder([root_name])
        eff_root_drive_id = root_drive_id or account.drive_root_folder_id
        eff_root_link = root_drive_link or account.drive_root_web_link
        eff_root_sync = "SYNCED" if eff_root_drive_id else root_sync

        now = _now_iso()
        self.db.execute(
            """
            UPDATE crm_accounts
            SET drive_root_folder_id = ?, drive_root_web_link = ?, local_root_path = ?, updated_at = ?
            WHERE account_id = ?
            """,
            (eff_root_drive_id, eff_root_link, str(root_dir), now, account.account_id),
        )
        self.db.execute(
            """
            UPDATE crm_customers
            SET drive_root_folder_name = ?, drive_root_folder_id = ?, local_root_path = ?,
                sync_status = ?, updated_at = ?
            WHERE customer_id = ?
            """,
            (
                root_name,
                eff_root_drive_id,
                str(root_dir),
                "SYNCED" if eff_root_drive_id else "DRY_RUN",
                now,
                account.account_id,
            ),
        )

        clean_eid = normalize_nfc(engagement_id)
        folders: list[WorkspaceFolderRecord] = []
        for folder_key, folder_name in STANDARD_WORKSPACE_FOLDERS:
            assert_safe_workspace_segment(folder_name)
            sub_dir = _resolve_within_base(root_dir, folder_name)
            sub_dir.mkdir(parents=True, exist_ok=True)
            sub_drive_id, sub_drive_link, sub_sync = self._ensure_drive_folder([root_name, folder_name])
            rec = self._upsert_workspace_folder(
                account=account,
                engagement_id=clean_eid,
                parent_folder_id=eff_root_drive_id or root_name,
                folder_key=folder_key,
                folder_name=folder_name,
                relative_path=f"{root_name}/{folder_name}",
                local_path=str(sub_dir),
                drive_folder_id=sub_drive_id,
                drive_web_link=sub_drive_link,
                sync_status=sub_sync,
            )
            folders.append(rec)

        return WorkspaceProvisionResult(
            account_id=account.account_id,
            engagement_id=clean_eid,
            root_folder_name=root_name,
            drive_parent_root_label=WORKSPACE_DRIVE_ROOT_LABEL,
            drive_root_folder_id=eff_root_drive_id,
            drive_root_web_link=eff_root_link,
            local_root_path=str(root_dir),
            sync_status=eff_root_sync,
            folders=folders,
        )

    def list_account_folders(
        self,
        principal: AuthPrincipal | None,
        account_id: str,
        *,
        engagement_id: str = "",
    ) -> list[WorkspaceFolderRecord]:
        account = self._require_account_access(principal, account_id, require_write=False)
        clean_eid = normalize_nfc(engagement_id)
        if clean_eid:
            rows = self.db.fetchall(
                f"{_FOLDER_SELECT} WHERE account_id = ? AND (engagement_id = ? OR engagement_id = '') ORDER BY folder_key ASC",
                (account.account_id, clean_eid),
            )
        else:
            rows = self.db.fetchall(
                f"{_FOLDER_SELECT} WHERE account_id = ? ORDER BY folder_key ASC",
                (account.account_id,),
            )
        return [_row_to_folder(r) for r in rows]

    def _get_or_provision_folder(
        self,
        principal: AuthPrincipal,
        account: CrmAccountRecord,
        folder_key: str,
        engagement_id: str,
    ) -> WorkspaceFolderRecord:
        target_key = _resolve_folder_key(folder_key)
        row = self.db.fetchone(
            f"{_FOLDER_SELECT} WHERE account_id = ? AND folder_key = ? LIMIT 1",
            (account.account_id, target_key),
        )
        if row is not None:
            return _row_to_folder(row)
        provisioned = self.provision_account_workspace(
            principal, account.account_id, engagement_id=engagement_id
        )
        for folder in provisioned.folders:
            if folder.folder_key == target_key:
                return folder
        raise RuntimeError(f"Khong tim thay thu muc chuan {target_key!r} sau khi khoi tao.")

    def _upload_to_drive(
        self,
        folder: WorkspaceFolderRecord,
        file_name: str,
        content_bytes: bytes,
        mime_type: str,
    ) -> tuple[str, str, str]:
        if self.drive_client is None or not folder.drive_folder_id:
            return "", "", "LOCAL_ONLY"
        try:
            res = self.drive_client.upload_file_to_folder(
                folder.drive_folder_id, file_name, content_bytes, mime_type
            ) or {}
            fid = normalize_nfc(res.get("file_id") or "")
            link = normalize_nfc(res.get("web_link") or "")
            return fid, link, ("SYNCED" if fid else "LOCAL_ONLY")
        except Exception as exc:
            logger.warning("Drive upload_file_to_folder that bai cho %s, luu local: %s", file_name, exc)
            return "", "", "LOCAL_ONLY"

    def upload_workspace_file(
        self,
        principal: AuthPrincipal | None,
        account_id: str,
        *,
        folder_key: str = "00_LEGAL",
        file_name: str,
        content_bytes: bytes,
        mime_type: str = "application/octet-stream",
        engagement_id: str = "",
        source_origin: str = "MANUAL_UPLOAD",
        source_ref_id: str = "",
    ) -> WorkspaceFileRecord:
        account = self._require_account_access(principal, account_id, require_write=True)
        assert principal is not None
        safe_name = sanitize_workspace_filename(file_name)
        clean_eid = normalize_nfc(engagement_id)
        folder = self._get_or_provision_folder(principal, account, folder_key, clean_eid)

        sha256 = hashlib.sha256(content_bytes).hexdigest()
        dup = self.db.fetchone(
            f"{_FILE_SELECT} WHERE folder_id = ? AND file_name = ? AND sha256 = ? AND is_deleted = 0 LIMIT 1",
            (folder.folder_id, safe_name, sha256),
        )
        if dup is not None:
            return _row_to_file(dup)

        root_seg, folder_seg = folder.relative_path.split("/", 1)
        assert_safe_workspace_segment(root_seg)
        assert_safe_workspace_segment(folder_seg)
        target_dir = _resolve_within_base(self.local_root, root_seg, folder_seg)
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = _resolve_within_base(target_dir, safe_name)
        target_file.write_bytes(content_bytes)

        eff_mime = normalize_nfc(mime_type) or (
            mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
        )
        drive_file_id, drive_web_link, sync_status = self._upload_to_drive(
            folder, safe_name, content_bytes, eff_mime
        )

        file_id = f"CRM-FILE-{uuid4().hex[:10].upper()}"
        now = _now_iso()
        stored_rel = f"{folder.relative_path}/{safe_name}"
        self.db.execute(
            """
            INSERT INTO crm_workspace_files (
                file_id, account_id, folder_id, engagement_id, file_name,
                stored_rel_path, mime_type, size_bytes, sha256, source_origin,
                source_ref_id, drive_file_id, drive_web_link, local_file_path,
                sync_status, owner_id, uploaded_by, is_deleted, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
            """,
            (
                file_id, account.account_id, folder.folder_id, clean_eid, safe_name,
                stored_rel, eff_mime, len(content_bytes), sha256,
                normalize_nfc(source_origin).upper() or "MANUAL_UPLOAD",
                normalize_nfc(source_ref_id), drive_file_id, drive_web_link,
                str(target_file), sync_status, account.owner_id, principal.user_id, now, now,
            ),
        )
        row = self.db.fetchone(f"{_FILE_SELECT} WHERE file_id = ?", (file_id,))
        return _row_to_file(row)  # type: ignore[arg-type]

    def list_workspace_files(
        self,
        principal: AuthPrincipal | None,
        account_id: str,
        *,
        folder_key: str = "",
        engagement_id: str = "",
    ) -> list[WorkspaceFileRecord]:
        account = self._require_account_access(principal, account_id, require_write=False)
        clean_eid = normalize_nfc(engagement_id)
        folder_id_filter = ""
        if normalize_nfc(folder_key):
            resolved_key = _resolve_folder_key(folder_key)
            frow = self.db.fetchone(
                "SELECT folder_id FROM crm_workspace_folders WHERE account_id = ? AND folder_key = ? LIMIT 1",
                (account.account_id, resolved_key),
            )
            if frow is None:
                return []
            folder_id_filter = str(frow[0])

        clauses = ["account_id = ?", "is_deleted = 0"]
        params: list[Any] = [account.account_id]
        if folder_id_filter:
            clauses.append("folder_id = ?")
            params.append(folder_id_filter)
        if clean_eid:
            clauses.append("engagement_id = ?")
            params.append(clean_eid)
        where_sql = " AND ".join(clauses)
        rows = self.db.fetchall(
            f"{_FILE_SELECT} WHERE {where_sql} ORDER BY created_at DESC",
            tuple(params),
        )
        return [_row_to_file(r) for r in rows]

    def get_workspace_file(
        self,
        principal: AuthPrincipal | None,
        file_id: str,
    ) -> WorkspaceFileRecord | None:
        if principal is None:
            raise PermissionError("Tu choi truy cap tep workspace: thieu thong tin xac thuc.")
        clean_id = normalize_nfc(file_id)
        if not clean_id:
            return None
        row = self.db.fetchone(f"{_FILE_SELECT} WHERE file_id = ? AND is_deleted = 0", (clean_id,))
        if row is None:
            return None
        rec = _row_to_file(row)
        self._require_account_access(principal, rec.account_id, require_write=False)
        return rec

    def get_file_download_info(
        self,
        principal: AuthPrincipal | None,
        file_id: str,
    ) -> dict[str, Any]:
        rec = self.get_workspace_file(principal, file_id)
        if rec is None:
            raise FileNotFoundError(f"Khong tim thay tep workspace: {file_id!r}")
        local_path: Path | None = None
        if rec.local_file_path:
            cand = Path(rec.local_file_path).resolve()
            if cand.is_relative_to(self.local_root) and cand.is_file():
                local_path = cand
        web_link = rec.drive_web_link
        if not web_link and rec.drive_file_id and self.drive_client is not None:
            try:
                web_link = normalize_nfc(self.drive_client.get_file_web_link(rec.drive_file_id))
            except Exception as exc:
                logger.warning("Khong lay duoc Drive web link cho %s: %s", rec.drive_file_id, exc)
        return {
            "file_id": rec.file_id,
            "account_id": rec.account_id,
            "folder_id": rec.folder_id,
            "file_name": rec.file_name,
            "mime_type": rec.mime_type,
            "size_bytes": rec.size_bytes,
            "sha256": rec.sha256,
            "local_path": local_path,
            "local_file_path": str(local_path) if local_path else "",
            "drive_file_id": rec.drive_file_id,
            "drive_web_link": web_link,
            "sync_status": rec.sync_status,
        }

    def delete_workspace_file(
        self,
        principal: AuthPrincipal | None,
        file_id: str,
    ) -> bool:
        if principal is None:
            raise PermissionError("Tu choi xoa tep workspace: thieu thong tin xac thuc.")
        clean_id = normalize_nfc(file_id)
        if not clean_id:
            return False
        row = self.db.fetchone(f"{_FILE_SELECT} WHERE file_id = ? AND is_deleted = 0", (clean_id,))
        if row is None:
            return False
        rec = _row_to_file(row)
        self._require_account_access(principal, rec.account_id, require_write=True)
        now = _now_iso()
        self.db.execute(
            "UPDATE crm_workspace_files SET is_deleted = 1, updated_at = ? WHERE file_id = ?",
            (now, rec.file_id),
        )
        if rec.local_file_path:
            other = self.db.fetchone(
                "SELECT 1 FROM crm_workspace_files WHERE local_file_path = ? AND is_deleted = 0 LIMIT 1",
                (rec.local_file_path,),
            )
            if other is None:
                cand = Path(rec.local_file_path).resolve()
                if cand.is_relative_to(self.local_root) and cand.is_file():
                    cand.unlink()
        return True

    def _auto_link_paths(
        self,
        principal: AuthPrincipal | None,
        account_id: str,
        local_file_paths: list[str | Path],
        *,
        folder_key: str,
        source_origin: str,
        source_ref_id: str,
        engagement_id: str,
    ) -> list[WorkspaceFileRecord]:
        self._require_account_access(principal, account_id, require_write=True)
        out: list[WorkspaceFileRecord] = []
        for raw_path in local_file_paths:
            src = Path(raw_path)
            if not src.is_file():
                raise FileNotFoundError(f"Khong tim thay tep dau ra de lien ket workspace: {src}")
            content = src.read_bytes()
            mime = mimetypes.guess_type(src.name)[0] or "application/octet-stream"
            rec = self.upload_workspace_file(
                principal,
                account_id,
                folder_key=folder_key,
                file_name=src.name,
                content_bytes=content,
                mime_type=mime,
                engagement_id=engagement_id,
                source_origin=source_origin,
                source_ref_id=source_ref_id,
            )
            out.append(rec)
        return out

    def auto_link_sales_outputs(
        self,
        principal: AuthPrincipal | None,
        account_id: str,
        local_file_paths: list[str | Path],
        *,
        sales_session_id: str = "",
        engagement_id: str = "",
    ) -> list[WorkspaceFileRecord]:
        """Auto-save/link Sales 8-file bundle into ``06_Bao_Gia_Hop_Dong_Nghiem_Thu``."""
        return self._auto_link_paths(
            principal,
            account_id,
            local_file_paths,
            folder_key="06_SALES",
            source_origin="SALES_EXPORT",
            source_ref_id=sales_session_id,
            engagement_id=engagement_id,
        )

    def auto_link_delivery_outputs(
        self,
        principal: AuthPrincipal | None,
        account_id: str,
        local_file_paths: list[str | Path],
        *,
        delivery_task_id: str = "",
        hitl_stage: str = "HITL_2_DOCS",
        engagement_id: str = "",
    ) -> list[WorkspaceFileRecord]:
        """Auto-save/link HITL #2/#3 deliverables into ``01_Tu_Van_Xay_Dung_He_Thong``."""
        return self._auto_link_paths(
            principal,
            account_id,
            local_file_paths,
            folder_key="01_CONSULTING",
            source_origin=normalize_nfc(hitl_stage).upper() or "HITL_2_DOCS",
            source_ref_id=delivery_task_id,
            engagement_id=engagement_id,
        )
