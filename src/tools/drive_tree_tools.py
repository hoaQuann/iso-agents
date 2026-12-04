"""Công cụ Google Drive Tree-First: Quét sơ đồ cây trước -> tìm node phù hợp -> tải & khảo sát file mẫu (dùng httpx + google-auth siêu gọn cho Vercel)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

from src.core.settings import PROJECT_ROOT, get_settings
from src.tools.office_tools import inspect_template_file


SUPPORTED_EXTS = {".docx", ".xlsx", ".pdf", ".md", ".txt"}
DRIVE_API_BASE = "https://www.googleapis.com/drive/v3"
DRIVE_UPLOAD_BASE = "https://www.googleapis.com/upload/drive/v3"


def extract_gdrive_folder_id(link_or_id: str) -> str:
    """Trích xuất Google Drive Folder ID từ đường dẫn chia sẻ hoặc chuỗi ID thuần."""
    raw = (link_or_id or "").strip()
    if not raw:
        return ""
    # Dạng: https://drive.google.com/drive/folders/<ID>?usp=sharing hoặc /drive/u/0/folders/<ID>
    m_folder = re.search(r"/folders/([a-zA-Z0-9_-]{10,})", raw)
    if m_folder:
        return m_folder.group(1)
    # Dạng: https://drive.google.com/open?id=<ID>
    m_id = re.search(r"[?&]id=([a-zA-Z0-9_-]{10,})", raw)
    if m_id:
        return m_id.group(1)
    # Dạng local::<path> hoặc ID thuần
    return raw.strip("/")


def classify_drive_asset_role(rel_path: str, name: str = "") -> str:
    """Phân loại vai trò tài nguyên theo Cấu trúc Google Drive 3 Trụ cột:
    - 'ignored': Thư mục bắt đầu bằng '_' (VD: _HET_HIEU_LUC/) hoặc thư mục đầu ra khách hàng (99_DU_AN_KHACH_HANG_DAU_RA/)
    - 'vietnam_law': Trụ cột 03 — Văn bản Pháp luật Việt Nam (Luật, Nghị định, Thông tư)
    - 'standard_methodology': Trụ cột 02 — Tiêu chuẩn gốc & Phương pháp áp dụng ISO/NSCL
    - 'template': Trụ cột 01 — Tài liệu Mẫu của từng hệ thống/công cụ để thay biến cho khách hàng
    """
    norm_path = rel_path.replace("\\", "/").strip("/")
    segments = [seg.strip() for seg in norm_path.split("/") if seg.strip()]
    low_path = norm_path.lower()
    upper_name = (name or (segments[-1] if segments else "")).upper()

    # 1. Quy tắc loại trừ tuyệt đối (không nạp RAG, không chọn làm mẫu)
    for seg in segments:
        seg_low = seg.lower()
        if seg.startswith("_"):
            return "ignored"
        if any(
            skip in seg_low
            for skip in (
                "het_hieu_luc",
                "99_du_an_khach_hang",
                "du_an_khach_hang_dau_ra",
                "khach_hang_dau_ra",
                "archive_cu",
            )
        ):
            return "ignored"

    # 2. Trụ cột 03: Văn bản Pháp luật Việt Nam
    if any(
        kw in low_path
        for kw in ("03_van_ban_phap_luat", "van_ban_phap_luat", "phap_luat_viet_nam", "van_ban_luat")
    ) or upper_name.startswith(("LUAT_", "ND_", "TT_")):
        return "vietnam_law"

    # 3. Trụ cột 02: Tiêu chuẩn gốc & Phương pháp áp dụng
    if any(
        kw in low_path
        for kw in (
            "02_tieu_chuan_va_phuong_phap",
            "tieu_chuan_iso_goc",
            "phuong_phap_ap_dung",
            "phuong_phap_tich_hop",
            "phuong_phap_cong_cu",
            "chuan_trinh_bay_tcvn",
        )
    ) or upper_name.startswith(("TC_", "PP_")):
        return "standard_methodology"

    # 4. Trụ cột 01: Tài liệu Mẫu (Templates)
    return "template"


@dataclass
class DriveTreeNode:
    id: str
    name: str
    kind: str  # "folder" | "file"
    path: str
    parent_id: str | None = None
    mime_type: str = ""
    extension: str = ""
    size_bytes: int = 0
    asset_role: str = "template"  # "template" | "standard_methodology" | "vietnam_law" | "ignored"

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "kind": self.kind,
            "path": self.path,
            "parent_id": self.parent_id,
            "mime_type": self.mime_type,
            "extension": self.extension,
            "size_bytes": self.size_bytes,
            "asset_role": self.asset_role,
        }


class GoogleDriveTreeService:
    """Dịch vụ đọc cây thư mục Google Drive có hệ thống (hỗ trợ cả Drive v3 REST API thật lẫn local mirror)."""

    def __init__(self) -> None:
        self.settings = get_settings()

    def _get_auth_headers(self) -> dict[str, str]:
        """Lấy Bearer Access Token cho Google Drive API v3 (Service Account JSON trên Vercel hoặc OAuth2 desktop)."""
        from google.auth.transport.requests import Request  # type: ignore

        scopes = ["https://www.googleapis.com/auth/drive"]
        mode = self.settings.gdrive_auth_mode.lower()
        creds: Any = None

        if mode == "service_account":
            from google.oauth2 import service_account  # type: ignore

            raw_sa = self.settings.gdrive_service_account_json.strip()
            if raw_sa:
                if raw_sa.startswith("{"):
                    try:
                        info = json.loads(raw_sa)
                    except json.JSONDecodeError as exc:
                        raise ValueError(
                            f"Biến GDRIVE_SERVICE_ACCOUNT_JSON không phải JSON hợp lệ ({exc}). "
                            "Hãy dán nguyên chuỗi JSON bắt đầu bằng '{' hoặc để trống và dùng GDRIVE_SERVICE_ACCOUNT_PATH."
                        ) from exc
                    creds = service_account.Credentials.from_service_account_info(info, scopes=scopes)
                else:
                    # Hỗ trợ tự nhận diện khi người dùng điền đường dẫn file (VD: secrets/service_account.json)
                    # hoặc chuỗi JSON mã hóa base64 vào GDRIVE_SERVICE_ACCOUNT_JSON.
                    candidate_path = Path(raw_sa.strip('"').strip("'"))
                    if not candidate_path.is_absolute():
                        candidate_path = PROJECT_ROOT / candidate_path
                    if candidate_path.is_file():
                        creds = service_account.Credentials.from_service_account_file(str(candidate_path), scopes=scopes)
                    else:
                        import base64

                        try:
                            decoded = base64.b64decode(raw_sa, validate=True).decode("utf-8")
                            info = json.loads(decoded)
                            creds = service_account.Credentials.from_service_account_info(info, scopes=scopes)
                        except Exception as exc:
                            raise ValueError(
                                "GDRIVE_SERVICE_ACCOUNT_JSON không hợp lệ: không phải JSON ('{...}'), "
                                "không phải base64 JSON, và không tìm thấy tệp tại đường dẫn đã khai báo. "
                                "Khi chạy cục bộ, hãy để trống GDRIVE_SERVICE_ACCOUNT_JSON và dùng "
                                "GDRIVE_SERVICE_ACCOUNT_PATH=secrets/service_account.json."
                            ) from exc
            else:
                sa_path = Path(self.settings.gdrive_service_account_path)
                if not sa_path.is_absolute():
                    sa_path = PROJECT_ROOT / sa_path
                if not sa_path.is_file():
                    raise FileNotFoundError(
                        f"Không tìm thấy tệp Service Account tại '{sa_path}'. "
                        "Kiểm tra lại GDRIVE_SERVICE_ACCOUNT_PATH trong .env."
                    )
                creds = service_account.Credentials.from_service_account_file(str(sa_path), scopes=scopes)
            creds.refresh(Request())
        else:
            from google.oauth2.credentials import Credentials  # type: ignore

            token_path = Path(self.settings.gdrive_token_path)
            if token_path.exists():
                creds = Credentials.from_authorized_user_file(str(token_path), scopes)
            if not creds or not creds.valid:
                if creds and creds.expired and creds.refresh_token:
                    creds.refresh(Request())
                else:
                    from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore

                    flow = InstalledAppFlow.from_client_secrets_file(self.settings.gdrive_credentials_path, scopes)
                    creds = flow.run_local_server(port=0)
                token_path.parent.mkdir(parents=True, exist_ok=True)
                token_path.write_text(creds.to_json(), encoding="utf-8")

        return {"Authorization": f"Bearer {creds.token}"}

    def get_directory_tree(self, max_depth: int = 5, *, folder_id_override: str = "") -> dict[str, Any]:
        """Bước 1 (BẮT BUỘC): Đọc toàn bộ sơ đồ cây thư mục mẫu trước khi lấy bất kỳ file nào."""
        override_id = extract_gdrive_folder_id(folder_id_override)
        target_folder_id = override_id or self.settings.gdrive_root_folder_id
        if self.settings.gdrive_auth_mode.lower() in ("oauth2", "service_account") and target_folder_id:
            return self._scan_remote_gdrive_tree(target_folder_id, max_depth=max_depth)
        if override_id and Path(override_id).exists() and Path(override_id).is_dir():
            return self._scan_local_mirror_tree(Path(override_id), max_depth=max_depth)
        return self._scan_local_mirror_tree(self.settings.resolved_local_drive_dir, max_depth=max_depth)

    def _scan_local_mirror_tree(self, root_dir: Path, max_depth: int = 5) -> dict[str, Any]:
        if not root_dir.exists():
            return {"mode": "local", "root": str(root_dir), "total_nodes": 0, "ascii_tree": "(Trống)", "nodes": []}
        nodes: list[DriveTreeNode] = []
        ascii_lines: list[str] = [f"[ROOT] {root_dir.name}/"]

        def _walk(cur_dir: Path, rel_prefix: str, depth: int, indent: str) -> None:
            if depth > max_depth:
                return
            entries = sorted(cur_dir.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
            visible = [e for e in entries if e.is_dir() or e.suffix.lower() in SUPPORTED_EXTS]
            for idx, entry in enumerate(visible):
                is_last = idx == len(visible) - 1
                branch = "└── " if is_last else "├── "
                rel_path = f"{rel_prefix}/{entry.name}".lstrip("/")
                role = classify_drive_asset_role(rel_path, entry.name)
                role_tag = f" [{role}]" if role != "template" else ""
                if entry.is_dir():
                    nodes.append(
                        DriveTreeNode(
                            id=f"local::{rel_path}",
                            name=entry.name,
                            kind="folder",
                            path=rel_path,
                            parent_id=f"local::{rel_prefix}" if rel_prefix else "local::ROOT",
                            mime_type="application/vnd.google-apps.folder",
                            asset_role=role,
                        )
                    )
                    ascii_lines.append(f"{indent}{branch}{entry.name}/{role_tag}")
                    _walk(entry, rel_path, depth + 1, indent + ("    " if is_last else "│   "))
                else:
                    nodes.append(
                        DriveTreeNode(
                            id=f"local::{rel_path}",
                            name=entry.name,
                            kind="file",
                            path=rel_path,
                            parent_id=f"local::{rel_prefix}" if rel_prefix else "local::ROOT",
                            extension=entry.suffix.lower(),
                            size_bytes=entry.stat().st_size,
                            asset_role=role,
                        )
                    )
                    ascii_lines.append(f"{indent}{branch}{entry.name}{role_tag}  (id: local::{rel_path})")

        _walk(root_dir, "", 1, "")
        return {
            "mode": "local",
            "root": str(root_dir),
            "total_nodes": len(nodes),
            "ascii_tree": "\n".join(ascii_lines),
            "nodes": [n.to_dict() for n in nodes],
        }

    def _scan_remote_gdrive_tree(self, root_folder_id: str, max_depth: int = 5) -> dict[str, Any]:
        headers = self._get_auth_headers()
        nodes: list[DriveTreeNode] = []
        ascii_lines: list[str] = [f"[GDRIVE ROOT] {root_folder_id}/"]

        with httpx.Client(headers=headers, timeout=30.0) as client:

            def _walk(folder_id: str, rel_prefix: str, depth: int, indent: str) -> None:
                if depth > max_depth:
                    return
                query = f"'{folder_id}' in parents and trashed = false"
                resp = client.get(
                    f"{DRIVE_API_BASE}/files",
                    params={
                        "q": query,
                        "fields": "files(id,name,mimeType,size)",
                        "pageSize": 200,
                        "supportsAllDrives": "true",
                        "includeItemsFromAllDrives": "true",
                    },
                )
                resp.raise_for_status()
                items = sorted(
                    resp.json().get("files", []),
                    key=lambda x: (x.get("mimeType") != "application/vnd.google-apps.folder", x.get("name", "").lower()),
                )
                for idx, item in enumerate(items):
                    is_last = idx == len(items) - 1
                    branch = "└── " if is_last else "├── "
                    name = item["name"]
                    mime = item.get("mimeType", "")
                    rel_path = f"{rel_prefix}/{name}".lstrip("/")
                    role = classify_drive_asset_role(rel_path, name)
                    role_tag = f" [{role}]" if role != "template" else ""
                    is_folder = mime == "application/vnd.google-apps.folder"
                    nodes.append(
                        DriveTreeNode(
                            id=item["id"],
                            name=name,
                            kind="folder" if is_folder else "file",
                            path=rel_path,
                            parent_id=folder_id,
                            mime_type=mime,
                            extension=Path(name).suffix.lower(),
                            size_bytes=int(item.get("size", 0) or 0),
                            asset_role=role,
                        )
                    )
                    if is_folder:
                        ascii_lines.append(f"{indent}{branch}{name}/{role_tag}")
                        _walk(item["id"], rel_path, depth + 1, indent + ("    " if is_last else "│   "))
                    else:
                        ascii_lines.append(f"{indent}{branch}{name}{role_tag}  (id: {item['id']})")

            _walk(root_folder_id, "", 1, "")

        return {
            "mode": self.settings.gdrive_auth_mode,
            "root": root_folder_id,
            "total_nodes": len(nodes),
            "ascii_tree": "\n".join(ascii_lines),
            "nodes": [n.to_dict() for n in nodes],
        }

    def search_tree_nodes(
        self,
        nodes: list[dict[str, Any]],
        keywords: list[str],
        top_k: int = 5,
        *,
        role_filter: str | None = "template",
    ) -> list[dict[str, Any]]:
        """Tìm file phù hợp từ cây Drive. Mặc định role_filter='template' để Drive Navigator CHỈ lấy mẫu, không lấy nhầm file Luật/Tiêu chuẩn gốc."""
        scored: list[tuple[float, dict[str, Any]]] = []
        kw_tokens = [k.lower() for k in keywords if k.strip()]

        for node in nodes:
            if node.get("kind") != "file":
                continue
            role = node.get("asset_role") or classify_drive_asset_role(str(node.get("path", "")), str(node.get("name", "")))
            if role == "ignored":
                continue
            if role_filter is not None and role != role_filter:
                continue
            haystack = f"{node.get('path', '')} {node.get('name', '')}".lower()
            score = 0.0
            for kw in kw_tokens:
                if kw in haystack:
                    score += 2.0
                else:
                    for part in kw.replace("_", " ").replace("-", " ").split():
                        if len(part) >= 2 and part in haystack:
                            score += 0.5
            if node.get("extension") == ".docx":
                score += 0.3
            if score > 0:
                scored.append((score, node))

        scored.sort(key=lambda x: x[0], reverse=True)
        return [n for _, n in scored[:top_k]]

    def download_file_to_local(self, file_id: str) -> Path | None:
        """Tải (hoặc trỏ đường dẫn cục bộ) 1 tệp từ Google Drive về máy/tmp để phục vụ nạp RAG hoặc đọc mẫu."""
        if file_id.startswith("local::"):
            rel = file_id.removeprefix("local::")
            local_path = self.settings.resolved_local_drive_dir / rel
            return local_path if local_path.exists() else None

        headers = self._get_auth_headers()
        cache_dir = self.settings.resolved_output_dir / "_template_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)

        with httpx.Client(headers=headers, timeout=60.0) as client:
            meta_resp = client.get(
                f"{DRIVE_API_BASE}/files/{file_id}",
                params={"fields": "id,name,mimeType", "supportsAllDrives": "true"},
            )
            meta_resp.raise_for_status()
            meta = meta_resp.json()
            name = re.sub(r'[<>:"/\\|?*]+', "_", str(meta["name"])).strip() or f"{file_id}.bin"
            mime = meta["mimeType"]

            if mime == "application/vnd.google-apps.document":
                dl_resp = client.get(
                    f"{DRIVE_API_BASE}/files/{file_id}/export",
                    params={"mimeType": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"},
                )
                target = cache_dir / f"{Path(name).stem}.docx"
            elif mime == "application/vnd.google-apps.spreadsheet":
                dl_resp = client.get(
                    f"{DRIVE_API_BASE}/files/{file_id}/export",
                    params={"mimeType": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"},
                )
                target = cache_dir / f"{Path(name).stem}.xlsx"
            elif mime.startswith("application/vnd.google-apps."):
                # Bỏ qua các định dạng Google Forms / Slides / Shortcuts không trích xuất văn bản trực tiếp
                return None
            else:
                if Path(name).suffix.lower() not in SUPPORTED_EXTS:
                    return None
                dl_resp = client.get(
                    f"{DRIVE_API_BASE}/files/{file_id}",
                    params={"alt": "media", "supportsAllDrives": "true"},
                )
                target = cache_dir / name

            dl_resp.raise_for_status()
            target.write_bytes(dl_resp.content)
        return target

    def fetch_and_inspect_template(self, file_id: str) -> dict[str, Any]:
        """Bước 3: Tải & phân tích cấu trúc file mẫu theo file_id đã chọn từ sơ đồ cây."""
        target = self.download_file_to_local(file_id)
        if target is None:
            return {"exists": False, "path": file_id, "text": "", "legacy_company_names": [], "placeholders": []}
        return inspect_template_file(target)

    def upload_deliverables(self, local_files: list[str], project_folder_name: str) -> list[str]:
        """Đẩy bộ file đầu ra lên Google Drive Output Folder (hoặc trả đường dẫn cục bộ nếu ở mode local)."""
        if self.settings.gdrive_auth_mode.lower() not in ("oauth2", "service_account") or not self.settings.gdrive_output_folder_id:
            return local_files

        headers = self._get_auth_headers()
        uploaded_links: list[str] = []

        with httpx.Client(headers=headers, timeout=60.0) as client:
            folder_resp = client.post(
                f"{DRIVE_API_BASE}/files",
                params={"fields": "id"},
                json={
                    "name": project_folder_name,
                    "mimeType": "application/vnd.google-apps.folder",
                    "parents": [self.settings.gdrive_output_folder_id],
                },
            )
            folder_resp.raise_for_status()
            folder_id = folder_resp.json()["id"]

            for fpath in local_files:
                p = Path(fpath)
                if not p.exists():
                    continue
                boundary = f"iso_agent_{uuid4().hex}"
                meta_part = json.dumps({"name": p.name, "parents": [folder_id]}, ensure_ascii=False).encode("utf-8")
                body = (
                    f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n".encode("utf-8")
                    + meta_part
                    + f"\r\n--{boundary}\r\nContent-Type: application/vnd.openxmlformats-officedocument.wordprocessingml.document\r\n\r\n".encode("utf-8")
                    + p.read_bytes()
                    + f"\r\n--{boundary}--\r\n".encode("utf-8")
                )
                up_resp = client.post(
                    f"{DRIVE_UPLOAD_BASE}/files",
                    params={"uploadType": "multipart", "fields": "id,webViewLink"},
                    headers={**headers, "Content-Type": f"multipart/related; boundary={boundary}"},
                    content=body,
                )
                up_resp.raise_for_status()
                data = up_resp.json()
                uploaded_links.append(data.get("webViewLink", data["id"]))

        return uploaded_links
