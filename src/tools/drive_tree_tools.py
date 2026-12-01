"""Công cụ Google Drive Tree-First: Quét sơ đồ cây trước -> tìm node phù hợp -> tải & khảo sát file mẫu."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from src.core.settings import get_settings
from src.tools.office_tools import inspect_template_file


SUPPORTED_EXTS = {".docx", ".xlsx", ".pdf", ".md", ".txt"}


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
        }


class GoogleDriveTreeService:
    """Dịch vụ đọc cây thư mục Google Drive có hệ thống (hỗ trợ cả Drive API thật lẫn thư mục cục bộ local mirror)."""

    def __init__(self) -> None:
        self.settings = get_settings()
        self._gdrive_service: Any | None = None

    def _get_real_gdrive_service(self) -> Any:
        if self._gdrive_service is not None:
            return self._gdrive_service

        from googleapiclient.discovery import build  # type: ignore

        mode = self.settings.gdrive_auth_mode.lower()
        if mode == "service_account":
            from google.oauth2 import service_account  # type: ignore

            if self.settings.gdrive_service_account_json.strip():
                info = json.loads(self.settings.gdrive_service_account_json)
                creds = service_account.Credentials.from_service_account_info(
                    info,
                    scopes=["https://www.googleapis.com/auth/drive"],
                )
            else:
                creds = service_account.Credentials.from_service_account_file(
                    self.settings.gdrive_service_account_path,
                    scopes=["https://www.googleapis.com/auth/drive"],
                )
        else:
            from google.auth.transport.requests import Request  # type: ignore
            from google.oauth2.credentials import Credentials  # type: ignore
            from google_auth_oauthlib.flow import InstalledAppFlow  # type: ignore

            scopes = ["https://www.googleapis.com/auth/drive"]
            token_path = Path(self.settings.gdrive_token_path)
            creds = None
            if token_path.exists():
                creds = Credentials.from_authorized_user_file(str(token_path), scopes)
            if not creds or not creds.valid:
                if creds and creds.expired and creds.refresh_token:
                    creds.refresh(Request())
                else:
                    flow = InstalledAppFlow.from_client_secrets_file(
                        self.settings.gdrive_credentials_path, scopes
                    )
                    creds = flow.run_local_server(port=0)
                token_path.parent.mkdir(parents=True, exist_ok=True)
                token_path.write_text(creds.to_json(), encoding="utf-8")

        self._gdrive_service = build("drive", "v3", credentials=creds)
        return self._gdrive_service

    def get_directory_tree(self, max_depth: int = 5) -> dict[str, Any]:
        """Bước 1 (BẮT BUỘC): Đọc toàn bộ sơ đồ cây thư mục mẫu trước khi lấy bất kỳ file nào."""
        if self.settings.gdrive_auth_mode.lower() in ("oauth2", "service_account") and self.settings.gdrive_root_folder_id:
            return self._scan_remote_gdrive_tree(self.settings.gdrive_root_folder_id, max_depth=max_depth)
        return self._scan_local_mirror_tree(self.settings.resolved_local_drive_dir, max_depth=max_depth)

    def _scan_local_mirror_tree(self, root_dir: Path, max_depth: int = 5) -> dict[str, Any]:
        root_dir.mkdir(parents=True, exist_ok=True)
        nodes: list[DriveTreeNode] = []
        ascii_lines: list[str] = [f"[ROOT] {root_dir.name}/"]

        def _walk(cur_dir: Path, rel_prefix: str, depth: int, indent: str) -> None:
            if depth > max_depth:
                return
            entries = sorted(cur_dir.iterdir(), key=lambda p: (p.is_file(), p.name.lower()))
            visible = [
                e for e in entries
                if e.is_dir() or e.suffix.lower() in SUPPORTED_EXTS
            ]
            for idx, entry in enumerate(visible):
                is_last = idx == len(visible) - 1
                branch = "└── " if is_last else "├── "
                rel_path = f"{rel_prefix}/{entry.name}".lstrip("/")
                if entry.is_dir():
                    nodes.append(
                        DriveTreeNode(
                            id=f"local::{rel_path}",
                            name=entry.name,
                            kind="folder",
                            path=rel_path,
                            parent_id=f"local::{rel_prefix}" if rel_prefix else "local::ROOT",
                            mime_type="application/vnd.google-apps.folder",
                        )
                    )
                    ascii_lines.append(f"{indent}{branch}{entry.name}/")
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
                        )
                    )
                    ascii_lines.append(f"{indent}{branch}{entry.name}  (id: local::{rel_path})")

        _walk(root_dir, "", 1, "")
        return {
            "mode": "local",
            "root": str(root_dir),
            "total_nodes": len(nodes),
            "ascii_tree": "\n".join(ascii_lines),
            "nodes": [n.to_dict() for n in nodes],
        }

    def _scan_remote_gdrive_tree(self, root_folder_id: str, max_depth: int = 5) -> dict[str, Any]:
        service = self._get_real_gdrive_service()
        nodes: list[DriveTreeNode] = []
        ascii_lines: list[str] = [f"[GDRIVE ROOT] {root_folder_id}/"]

        def _walk(folder_id: str, rel_prefix: str, depth: int, indent: str) -> None:
            if depth > max_depth:
                return
            query = f"'{folder_id}' in parents and trashed = false"
            resp = (
                service.files()
                .list(q=query, fields="files(id, name, mimeType, size)", pageSize=200)
                .execute()
            )
            items = sorted(
                resp.get("files", []),
                key=lambda x: (x.get("mimeType") != "application/vnd.google-apps.folder", x.get("name", "").lower()),
            )
            for idx, item in enumerate(items):
                is_last = idx == len(items) - 1
                branch = "└── " if is_last else "├── "
                name = item["name"]
                mime = item.get("mimeType", "")
                rel_path = f"{rel_prefix}/{name}".lstrip("/")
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
                    )
                )
                if is_folder:
                    ascii_lines.append(f"{indent}{branch}{name}/")
                    _walk(item["id"], rel_path, depth + 1, indent + ("    " if is_last else "│   "))
                else:
                    ascii_lines.append(f"{indent}{branch}{name}  (id: {item['id']})")

        _walk(root_folder_id, "", 1, "")
        return {
            "mode": self.settings.gdrive_auth_mode,
            "root": root_folder_id,
            "total_nodes": len(nodes),
            "ascii_tree": "\n".join(ascii_lines),
            "nodes": [n.to_dict() for n in nodes],
        }

    def search_tree_nodes(self, nodes: list[dict[str, Any]], keywords: list[str], top_k: int = 5) -> list[dict[str, Any]]:
        """Tìm chính xác các node file mẫu phù hợp từ sơ đồ cây đã đọc."""
        scored: list[tuple[float, dict[str, Any]]] = []
        kw_tokens = [k.lower() for k in keywords if k.strip()]

        for node in nodes:
            if node.get("kind") != "file":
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

    def fetch_and_inspect_template(self, file_id: str) -> dict[str, Any]:
        """Bước 3: Tải & phân tích cấu trúc file mẫu theo file_id đã chọn từ sơ đồ cây."""
        if file_id.startswith("local::"):
            rel = file_id.removeprefix("local::")
            local_path = self.settings.resolved_local_drive_dir / rel
            return inspect_template_file(local_path)

        # Tải từ Google Drive API thật vào bộ nhớ tạm
        import io
        from googleapiclient.http import MediaIoBaseDownload  # type: ignore

        service = self._get_real_gdrive_service()
        meta = service.files().get(fileId=file_id, fields="id,name,mimeType").execute()
        name = meta["name"]
        mime = meta["mimeType"]

        cache_dir = self.settings.resolved_output_dir / "_template_cache"
        cache_dir.mkdir(parents=True, exist_ok=True)

        if mime == "application/vnd.google-apps.document":
            request = service.files().export_media(
                fileId=file_id,
                mimeType="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
            target = cache_dir / f"{Path(name).stem}.docx"
        elif mime == "application/vnd.google-apps.spreadsheet":
            request = service.files().export_media(
                fileId=file_id,
                mimeType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
            target = cache_dir / f"{Path(name).stem}.xlsx"
        else:
            request = service.files().get_media(fileId=file_id)
            target = cache_dir / name

        fh = io.BytesIO()
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while not done:
            _, done = downloader.next_chunk()
        target.write_bytes(fh.getvalue())
        return inspect_template_file(target)

    def upload_deliverables(self, local_files: list[str], project_folder_name: str) -> list[str]:
        """Đẩy bộ file đầu ra lên Google Drive Output Folder (hoặc trả đường dẫn cục bộ nếu ở mode local)."""
        if self.settings.gdrive_auth_mode.lower() not in ("oauth2", "service_account") or not self.settings.gdrive_output_folder_id:
            return local_files

        from googleapiclient.http import MediaFileUpload  # type: ignore

        service = self._get_real_gdrive_service()
        folder_meta = {
            "name": project_folder_name,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [self.settings.gdrive_output_folder_id],
        }
        folder = service.files().create(body=folder_meta, fields="id").execute()
        folder_id = folder["id"]

        uploaded_links: list[str] = []
        for fpath in local_files:
            p = Path(fpath)
            if not p.exists():
                continue
            file_meta = {"name": p.name, "parents": [folder_id]}
            media = MediaFileUpload(str(p), resumable=True)
            created = service.files().create(body=file_meta, media_body=media, fields="id,webViewLink").execute()
            uploaded_links.append(created.get("webViewLink", created["id"]))
        return uploaded_links
