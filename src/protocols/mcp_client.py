"""MCP Client chuẩn hóa cho các Agent gọi Google Drive Tree-First và công cụ ngoài Tesseract OCR MCP."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import mimetypes
from pathlib import Path
import re
from typing import Any, Sequence
import unicodedata
from uuid import uuid4

import httpx

from src.protocols.tesseract_ocr_mcp_server import (
    dispatch_tesseract_mcp_tool,
    handle_tesseract_mcp_jsonrpc,
)
from src.tools.drive_tree_tools import (
    DRIVE_API_BASE,
    DRIVE_UPLOAD_BASE,
    GoogleDriveTreeService,
    extract_gdrive_folder_id,
)
from src.tools.tesseract_ocr_tools import (
    is_tesseract_ocr_ready,
    ocr_image_to_markdown_tesseract,
    ocr_pdf_to_markdown_tesseract,
)

WORKSPACE_DRIVE_ROOT_LABEL = "99_DU_AN_KHACH_HANG_DAU_RA"
LOCAL_WORKSPACE_PREFIX = "local_ws::"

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


def _ascii_fold(raw: str) -> str:
    nfc = unicodedata.normalize("NFC", raw.strip()).replace("đ", "d").replace("Đ", "D")
    nfkd = unicodedata.normalize("NFKD", nfc)
    plain = "".join(ch for ch in nfkd if not unicodedata.combining(ch))
    return re.sub(r"\s+", " ", plain).strip().lower()


def _assert_no_forbidden_workspace_target(text: str) -> None:
    folded = _ascii_fold(text).replace(" ", "_").replace("-", "_")
    compact = re.sub(r"[^a-z0-9_]+", "_", folded).strip("_")
    if (
        compact == "templates"
        or compact.startswith("templates_")
        or compact.endswith("_templates")
        or "_templates_" in compact
    ):
        raise ValueError(f"Từ chối truy cập/ghi vào khu vực cấm (Templates): {text!r}")
    for pat in _FORBIDDEN_PILLAR1_PATTERNS:
        if pat in compact:
            raise ValueError(f"Từ chối truy cập/ghi vào khu vực cấm ({pat}): {text!r}")


def _validate_workspace_token(raw: Any, *, reject_invalid_chars: bool) -> str:
    if not isinstance(raw, str):
        raise ValueError("Tên tệp/thư mục workspace phải là chuỗi.")
    if "\x00" in raw or any(ord(ch) < 32 for ch in raw):
        raise ValueError("Tên tệp/thư mục workspace chứa ký tự điều khiển hoặc null byte.")
    if "/" in raw or "\\" in raw or ".." in raw:
        raise ValueError(f"Phát hiện ký tự đường dẫn không hợp lệ (path traversal): {raw!r}")
    if re.match(r"^[A-Za-z]:", raw.strip()):
        raise ValueError(f"Phát hiện ký tự ổ đĩa không hợp lệ: {raw!r}")

    nfc = unicodedata.normalize("NFC", raw.strip())
    if not nfc or nfc in {".", ".."}:
        raise ValueError("Tên tệp/thư mục workspace không được để trống hoặc là '.' / '..'.")
    if nfc.startswith(".") or nfc.startswith("_"):
        raise ValueError(f"Từ chối tên ẩn hoặc tiền tố '_' bị cấm: {nfc!r}")
    _assert_no_forbidden_workspace_target(nfc)

    stem_upper = Path(nfc).stem.upper().strip()
    if nfc.upper() in _WINDOWS_RESERVED_NAMES or stem_upper in _WINDOWS_RESERVED_NAMES:
        raise ValueError(f"Tên tệp/thư mục trùng tên dành riêng của hệ điều hành: {nfc!r}")
    if reject_invalid_chars and re.search(r'[<>:"|?*]', nfc):
        raise ValueError(f"Segment workspace chứa ký tự cấm: {nfc!r}")
    return nfc


def assert_workspace_path_isolated(segments: str | Sequence[str]) -> list[str]:
    """Kiểm tra cô lập tuyệt đối đường dẫn workspace (chặn Trụ cột 01, _HET_HIEU_LUC, ẩn, traversal)."""
    if isinstance(segments, str):
        items = [segments]
    elif isinstance(segments, Sequence):
        items = list(segments)
    else:
        raise ValueError("path_segments phải là chuỗi hoặc danh sách chuỗi.")
    return [_validate_workspace_token(seg, reject_invalid_chars=True) for seg in items]


def sanitize_workspace_filename(raw_name: str) -> str:
    """Chuẩn hóa và kiểm tra an toàn tên tệp workspace (fail-closed với path traversal và vùng cấm)."""
    nfc = _validate_workspace_token(raw_name, reject_invalid_chars=False)
    cleaned = re.sub(r'[<>:"|?*]+', "_", nfc).strip()
    if not cleaned or cleaned in {".", ".."} or cleaned.startswith((".", "_")):
        raise ValueError(f"Tên tệp sau chuẩn hóa không hợp lệ: {raw_name!r}")
    _assert_no_forbidden_workspace_target(cleaned)
    return cleaned[:180]


def _resolve_within_base(base_dir: Path, *parts: str) -> Path:
    resolved_base = base_dir.resolve()
    candidate = resolved_base
    for part in parts:
        candidate = candidate / part
    resolved_cand = candidate.resolve()
    if not resolved_cand.is_relative_to(resolved_base):
        raise ValueError(f"Đường dẫn vượt ra ngoài thư mục workspace cho phép: {resolved_cand}")
    return resolved_cand


def _assert_safe_drive_id(raw_id: str, *, label: str = "id") -> str:
    if not isinstance(raw_id, str):
        raise ValueError(f"{label} phải là chuỗi.")
    if "\x00" in raw_id or any(ord(ch) < 32 for ch in raw_id):
        raise ValueError(f"{label} chứa ký tự điều khiển hoặc null byte.")
    clean = raw_id.strip()
    if not clean or clean in {".", ".."} or ".." in clean or "/" in clean or "\\" in clean:
        raise ValueError(f"{label} không hợp lệ: {raw_id!r}")
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", clean):
        raise ValueError(f"{label} chứa ký tự không hợp lệ cho Drive API: {raw_id!r}")
    return clean


def _escape_drive_query(value: str) -> str:
    return value.replace("\\", "\\\\").replace("'", "\\'")


def _build_multipart_body(
    metadata: dict[str, Any],
    content_bytes: bytes,
    mime_type: str,
) -> tuple[str, bytes]:
    boundary = f"iso_ws_{uuid4().hex}"
    meta_bytes = json.dumps(metadata, ensure_ascii=False).encode("utf-8")
    body = (
        f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode("utf-8")
        + meta_bytes
        + f"\r\n--{boundary}\r\nContent-Type: {mime_type}\r\n\r\n".encode("utf-8")
        + content_bytes
        + f"\r\n--{boundary}--\r\n".encode("utf-8")
    )
    return boundary, body


class DriveMCPClient:
    """Lớp trừu tượng gọi các tool MCP Google Drive (Tree-First & Workspace-Isolated)."""

    def __init__(self) -> None:
        self._service = GoogleDriveTreeService()

    def get_directory_tree(self, max_depth: int = 10, *, folder_id_override: str = "") -> dict[str, Any]:
        return self._service.get_directory_tree(max_depth=max_depth, folder_id_override=folder_id_override)

    def search_tree_nodes(
        self,
        nodes: list[dict[str, Any]],
        keywords: list[str],
        top_k: int = 5,
        *,
        role_filter: str | None = "template",
    ) -> list[dict[str, Any]]:
        return self._service.search_tree_nodes(nodes, keywords=keywords, top_k=top_k, role_filter=role_filter)

    def download_file_to_local(self, file_id: str) -> Any:
        return self._service.download_file_to_local(file_id)

    def fetch_and_inspect_template(self, file_id: str) -> dict[str, Any]:
        return self._service.fetch_and_inspect_template(file_id)

    def upload_deliverables(self, local_files: list[str], project_folder_name: str) -> list[str]:
        return self._service.upload_deliverables(local_files=local_files, project_folder_name=project_folder_name)

    def _is_remote_workspace_enabled(self) -> bool:
        settings = self._service.settings
        mode = (settings.gdrive_auth_mode or "").strip().lower()
        output_id = extract_gdrive_folder_id(settings.gdrive_output_folder_id or "")
        return mode in ("oauth2", "service_account") and bool(output_id)

    def _workspace_base_dir(self) -> Path:
        base = self._service.settings.resolved_output_dir / "crm_workspaces"
        base.mkdir(parents=True, exist_ok=True)
        return base.resolve()

    def _parse_local_ws_path(self, raw_id: str, *, expect_file: bool) -> Path:
        if not isinstance(raw_id, str) or not raw_id.startswith(LOCAL_WORKSPACE_PREFIX):
            raise ValueError(f"ID workspace cục bộ phải bắt đầu bằng '{LOCAL_WORKSPACE_PREFIX}': {raw_id!r}")
        rel = raw_id[len(LOCAL_WORKSPACE_PREFIX) :]
        if not rel or "\\" in rel or "\x00" in rel:
            raise ValueError(f"ID workspace cục bộ không hợp lệ: {raw_id!r}")
        parts = rel.split("/")
        if any(not p for p in parts):
            raise ValueError(f"ID workspace cục bộ chứa segment rỗng: {raw_id!r}")
        if expect_file:
            if len(parts) < 2:
                raise ValueError(f"ID tệp workspace cục bộ thiếu tên tệp: {raw_id!r}")
            folder_segs = assert_workspace_path_isolated(parts[:-1])
            file_seg = sanitize_workspace_filename(parts[-1])
            if file_seg != parts[-1].strip():
                raise ValueError(f"Tên tệp trong ID workspace không hợp lệ: {parts[-1]!r}")
            return _resolve_within_base(self._workspace_base_dir(), *folder_segs, file_seg)
        safe_segs = assert_workspace_path_isolated(parts)
        return _resolve_within_base(self._workspace_base_dir(), *safe_segs)

    def _ensure_drive_child_folder(
        self,
        client: httpx.Client,
        parent_id: str,
        folder_name: str,
    ) -> tuple[str, str, bool]:
        query = (
            f"'{_escape_drive_query(parent_id)}' in parents and "
            f"name = '{_escape_drive_query(folder_name)}' and "
            "mimeType = 'application/vnd.google-apps.folder' and trashed = false"
        )
        list_resp = client.get(
            f"{DRIVE_API_BASE}/files",
            params={
                "q": query,
                "fields": "files(id,name,webViewLink)",
                "pageSize": 5,
                "supportsAllDrives": "true",
                "includeItemsFromAllDrives": "true",
            },
        )
        list_resp.raise_for_status()
        existing = list_resp.json().get("files", [])
        if existing:
            item = existing[0]
            fid = str(item["id"])
            link = str(item.get("webViewLink") or f"https://drive.google.com/drive/folders/{fid}")
            return fid, link, False

        create_resp = client.post(
            f"{DRIVE_API_BASE}/files",
            params={"fields": "id,name,webViewLink", "supportsAllDrives": "true"},
            json={
                "name": folder_name,
                "mimeType": "application/vnd.google-apps.folder",
                "parents": [parent_id],
            },
        )
        create_resp.raise_for_status()
        created = create_resp.json()
        fid = str(created["id"])
        link = str(created.get("webViewLink") or f"https://drive.google.com/drive/folders/{fid}")
        return fid, link, True

    def ensure_folder_path(
        self,
        path_segments: list[str],
        *,
        parent_label: str = WORKSPACE_DRIVE_ROOT_LABEL,
    ) -> dict[str, str]:
        """Tạo hoặc lấy lại đường dẫn thư mục workspace (idempotent, không tạo trùng, cô lập vùng cấm)."""
        if not isinstance(path_segments, list):
            raise ValueError("path_segments phải là list[str].")
        raw_parent = parent_label.strip() if isinstance(parent_label, str) and parent_label.strip() else WORKSPACE_DRIVE_ROOT_LABEL
        safe_parent = assert_workspace_path_isolated(raw_parent)[0]
        safe_segments = assert_workspace_path_isolated(path_segments)
        full_segments = [safe_parent, *safe_segments]
        rel_path = "/".join(full_segments)

        if not self._is_remote_workspace_enabled():
            target_dir = _resolve_within_base(self._workspace_base_dir(), *full_segments)
            existed = target_dir.is_dir()
            target_dir.mkdir(parents=True, exist_ok=True)
            return {
                "folder_id": f"{LOCAL_WORKSPACE_PREFIX}{rel_path}",
                "web_link": target_dir.resolve().as_uri(),
                "path": rel_path,
                "created": "false" if existed else "true",
                "mode": "local",
            }

        headers = self._service._get_auth_headers()
        current_id = _assert_safe_drive_id(
            extract_gdrive_folder_id(self._service.settings.gdrive_output_folder_id),
            label="gdrive_output_folder_id",
        )
        current_link = f"https://drive.google.com/drive/folders/{current_id}"
        any_created = False
        with httpx.Client(headers=headers, timeout=30.0) as client:
            for seg in full_segments:
                current_id, current_link, created = self._ensure_drive_child_folder(client, current_id, seg)
                any_created = any_created or created
        return {
            "folder_id": current_id,
            "web_link": current_link,
            "path": rel_path,
            "created": "true" if any_created else "false",
            "mode": (self._service.settings.gdrive_auth_mode or "remote").strip().lower(),
        }

    def list_folder_files(self, folder_id: str) -> list[dict[str, Any]]:
        """Liệt kê tệp trong thư mục workspace (hỗ trợ cả Drive API v3 và local fallback)."""
        if isinstance(folder_id, str) and folder_id.startswith(LOCAL_WORKSPACE_PREFIX):
            return self._list_folder_files_local(folder_id)
        if not self._is_remote_workspace_enabled():
            self._parse_local_ws_path(folder_id, expect_file=False)
            return []

        safe_folder_id = _assert_safe_drive_id(folder_id, label="folder_id")
        headers = self._service._get_auth_headers()
        query = (
            f"'{_escape_drive_query(safe_folder_id)}' in parents and "
            "trashed = false and mimeType != 'application/vnd.google-apps.folder'"
        )
        results: list[dict[str, Any]] = []
        page_token = ""
        with httpx.Client(headers=headers, timeout=30.0) as client:
            for _ in range(20):
                params: dict[str, Any] = {
                    "q": query,
                    "fields": "nextPageToken,files(id,name,mimeType,size,webViewLink,modifiedTime)",
                    "pageSize": 200,
                    "supportsAllDrives": "true",
                    "includeItemsFromAllDrives": "true",
                }
                if page_token:
                    params["pageToken"] = page_token
                resp = client.get(f"{DRIVE_API_BASE}/files", params=params)
                resp.raise_for_status()
                payload = resp.json()
                for item in payload.get("files", []):
                    fid = str(item.get("id", ""))
                    link = str(item.get("webViewLink") or (f"https://drive.google.com/file/d/{fid}/view" if fid else ""))
                    results.append(
                        {
                            "id": fid,
                            "name": str(item.get("name", "")),
                            "mime_type": str(item.get("mimeType", "")),
                            "size_bytes": int(item.get("size") or 0),
                            "web_link": link,
                            "web_view_link": link,
                            "modified_time": str(item.get("modifiedTime", "")),
                        }
                    )
                page_token = str(payload.get("nextPageToken") or "")
                if not page_token:
                    break
        return results

    def _list_folder_files_local(self, folder_id: str) -> list[dict[str, Any]]:
        folder_dir = self._parse_local_ws_path(folder_id, expect_file=False)
        if not folder_dir.is_dir():
            return []
        prefix = folder_id.rstrip("/")
        entries: list[dict[str, Any]] = []
        for entry in sorted(folder_dir.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_file() or entry.name.startswith((".", "~$")):
                continue
            stat = entry.stat()
            mime = mimetypes.guess_type(entry.name)[0] or "application/octet-stream"
            uri = entry.resolve().as_uri()
            mod_time = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc).isoformat(timespec="seconds")
            entries.append(
                {
                    "id": f"{prefix}/{entry.name}",
                    "name": entry.name,
                    "mime_type": mime,
                    "size_bytes": int(stat.st_size),
                    "web_link": uri,
                    "web_view_link": uri,
                    "modified_time": mod_time,
                }
            )
        return entries

    def upload_file_to_folder(
        self,
        folder_id: str,
        file_name: str,
        content_bytes: bytes,
        mime_type: str = "application/octet-stream",
    ) -> dict[str, str]:
        """Tải lên hoặc cập nhật idempotent một tệp vào thư mục workspace."""
        safe_name = sanitize_workspace_filename(file_name)
        if not isinstance(content_bytes, (bytes, bytearray)):
            raise ValueError("content_bytes phải là bytes hoặc bytearray.")
        raw_bytes = bytes(content_bytes)
        eff_mime = (mime_type or "").strip() or (mimetypes.guess_type(safe_name)[0] or "application/octet-stream")

        if isinstance(folder_id, str) and folder_id.startswith(LOCAL_WORKSPACE_PREFIX):
            return self._upload_file_local(folder_id, safe_name, raw_bytes)
        if not self._is_remote_workspace_enabled():
            self._parse_local_ws_path(folder_id, expect_file=False)
            return {}

        safe_folder_id = _assert_safe_drive_id(folder_id, label="folder_id")
        headers = self._service._get_auth_headers()
        query = (
            f"'{_escape_drive_query(safe_folder_id)}' in parents and "
            f"name = '{_escape_drive_query(safe_name)}' and "
            "trashed = false and mimeType != 'application/vnd.google-apps.folder'"
        )
        with httpx.Client(headers=headers, timeout=60.0) as client:
            find_resp = client.get(
                f"{DRIVE_API_BASE}/files",
                params={
                    "q": query,
                    "fields": "files(id,name,webViewLink)",
                    "pageSize": 5,
                    "supportsAllDrives": "true",
                    "includeItemsFromAllDrives": "true",
                },
            )
            find_resp.raise_for_status()
            existing = find_resp.json().get("files", [])
            if existing:
                existing_id = str(existing[0]["id"])
                boundary, body = _build_multipart_body({"name": safe_name}, raw_bytes, eff_mime)
                up_resp = client.patch(
                    f"{DRIVE_UPLOAD_BASE}/files/{existing_id}",
                    params={"uploadType": "multipart", "fields": "id,name,webViewLink", "supportsAllDrives": "true"},
                    headers={**headers, "Content-Type": f"multipart/related; boundary={boundary}"},
                    content=body,
                )
            else:
                existing_id = ""
                boundary, body = _build_multipart_body(
                    {"name": safe_name, "parents": [safe_folder_id]},
                    raw_bytes,
                    eff_mime,
                )
                up_resp = client.post(
                    f"{DRIVE_UPLOAD_BASE}/files",
                    params={"uploadType": "multipart", "fields": "id,name,webViewLink", "supportsAllDrives": "true"},
                    headers={**headers, "Content-Type": f"multipart/related; boundary={boundary}"},
                    content=body,
                )
            up_resp.raise_for_status()
            data = up_resp.json()
        fid = str(data.get("id") or existing_id)
        link = str(data.get("webViewLink") or (f"https://drive.google.com/file/d/{fid}/view" if fid else ""))
        return {
            "file_id": fid,
            "web_link": link,
            "name": safe_name,
            "size_bytes": str(len(raw_bytes)),
            "mode": (self._service.settings.gdrive_auth_mode or "remote").strip().lower(),
        }

    def _upload_file_local(self, folder_id: str, safe_name: str, raw_bytes: bytes) -> dict[str, str]:
        folder_dir = self._parse_local_ws_path(folder_id, expect_file=False)
        folder_dir.mkdir(parents=True, exist_ok=True)
        target_file = _resolve_within_base(folder_dir, safe_name)
        existed = target_file.exists()
        target_file.write_bytes(raw_bytes)
        file_id = f"{folder_id.rstrip('/')}/{safe_name}"
        return {
            "file_id": file_id,
            "web_link": target_file.resolve().as_uri(),
            "name": safe_name,
            "size_bytes": str(len(raw_bytes)),
            "mode": "local",
            "updated": "true" if existed else "false",
        }

    def get_file_web_link(self, file_id: str) -> str:
        """Lấy đường dẫn xem tệp (webViewLink trên Drive hoặc file:// URI cục bộ)."""
        if isinstance(file_id, str) and file_id.startswith(LOCAL_WORKSPACE_PREFIX):
            target = self._parse_local_ws_path(file_id, expect_file=True)
            return target.resolve().as_uri() if target.is_file() else ""
        if not self._is_remote_workspace_enabled():
            self._parse_local_ws_path(file_id, expect_file=True)
            return ""

        safe_file_id = _assert_safe_drive_id(file_id, label="file_id")
        headers = self._service._get_auth_headers()
        with httpx.Client(headers=headers, timeout=30.0) as client:
            resp = client.get(
                f"{DRIVE_API_BASE}/files/{safe_file_id}",
                params={"fields": "id,webViewLink", "supportsAllDrives": "true"},
            )
            resp.raise_for_status()
            data = resp.json()
        fid = str(data.get("id") or safe_file_id)
        return str(data.get("webViewLink") or (f"https://drive.google.com/file/d/{fid}/view" if fid else ""))


class TesseractMCPClient:
    """MCP Client gọi công cụ ngoài `tesseract_ocr_mcp` (repo `clone/tesseract` + binary Tesseract cục bộ)."""

    def is_ready(self) -> bool:
        return is_tesseract_ocr_ready()

    def health(self) -> dict[str, Any]:
        return dispatch_tesseract_mcp_tool("tesseract_ocr_health")

    def call_tool(self, tool_name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return dispatch_tesseract_mcp_tool(tool_name, arguments)

    def handle_jsonrpc(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        return handle_tesseract_mcp_jsonrpc(payload)

    def ocr_pdf_to_markdown(
        self,
        pdf_path: str | Path,
        *,
        dpi: int = 0,
        lang: str = "",
        min_digital_chars: int = 80,
        force_ocr_all_pages: bool = False,
    ) -> tuple[str, dict[str, Any]]:
        return ocr_pdf_to_markdown_tesseract(
            pdf_path,
            dpi=dpi,
            lang=lang,
            min_digital_chars=min_digital_chars,
            force_ocr_all_pages=force_ocr_all_pages,
        )

    def ocr_image_to_markdown(
        self,
        image_path: str | Path,
        *,
        lang: str = "",
        psm: int = 6,
    ) -> tuple[str, dict[str, Any]]:
        return ocr_image_to_markdown_tesseract(image_path, lang=lang, psm=psm)
