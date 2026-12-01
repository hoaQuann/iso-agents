"""Quản lý cấu hình môi trường (.env) và tải các tệp YAML cấu hình chuẩn của hệ thống."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]


class PlatformSettings(BaseSettings):
    """Cấu hình runtime nạp từ biến môi trường hoặc file .env."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Gemini API
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model_pro: str = Field(default="gemini-2.5-pro", alias="GEMINI_MODEL_PRO")
    gemini_model_flash: str = Field(default="gemini-2.5-flash", alias="GEMINI_MODEL_FLASH")
    gemini_model_embedding: str = Field(default="gemini-embedding-001", alias="GEMINI_MODEL_EMBEDDING")
    dry_run: bool = Field(default=False, alias="ISO_AGENT_DRY_RUN")

    # Google Drive MCP
    gdrive_auth_mode: str = Field(default="local", alias="GDRIVE_AUTH_MODE")
    gdrive_root_folder_id: str = Field(default="", alias="GDRIVE_ROOT_FOLDER_ID")
    gdrive_output_folder_id: str = Field(default="", alias="GDRIVE_OUTPUT_FOLDER_ID")
    gdrive_credentials_path: str = Field(default="secrets/credentials.json", alias="GDRIVE_CREDENTIALS_PATH")
    gdrive_token_path: str = Field(default="secrets/token.json", alias="GDRIVE_TOKEN_PATH")
    gdrive_service_account_path: str = Field(default="secrets/service_account.json", alias="GDRIVE_SERVICE_ACCOUNT_PATH")
    gdrive_local_mirror_dir: str = Field(default="sample_drive_templates", alias="GDRIVE_LOCAL_MIRROR_DIR")

    # Storage & RAG
    rag_backend: str = Field(default="local_sqlite", alias="RAG_BACKEND")
    sqlite_db_path: str = Field(default="data/iso_agent.db", alias="SQLITE_DB_PATH")
    postgres_dsn: str = Field(default="", alias="POSTGRES_DSN")
    qdrant_url: str = Field(default="", alias="QDRANT_URL")

    # Observability
    langfuse_enabled: bool = Field(default=False, alias="LANGFUSE_ENABLED")
    langfuse_public_key: str = Field(default="", alias="LANGFUSE_PUBLIC_KEY")
    langfuse_secret_key: str = Field(default="", alias="LANGFUSE_SECRET_KEY")
    langfuse_host: str = Field(default="http://localhost:3000", alias="LANGFUSE_HOST")

    # API & Outputs
    api_host: str = Field(default="127.0.0.1", alias="API_HOST")
    api_port: int = Field(default=8000, alias="API_PORT")
    output_dir: str = Field(default="outputs", alias="OUTPUT_DIR")

    @property
    def resolved_output_dir(self) -> Path:
        path = Path(self.output_dir)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def resolved_sqlite_path(self) -> Path:
        path = Path(self.sqlite_db_path)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def resolved_local_drive_dir(self) -> Path:
        path = Path(self.gdrive_local_mirror_dir)
        if not path.is_absolute():
            path = PROJECT_ROOT / path
        return path

    @property
    def effective_dry_run(self) -> bool:
        """Tự động chạy chế độ dry-run an toàn nếu chưa cấu hình GEMINI_API_KEY."""
        return self.dry_run or not self.gemini_api_key.strip() or self.gemini_api_key == "your_gemini_api_key_here"


@lru_cache(maxsize=1)
def get_settings() -> PlatformSettings:
    return PlatformSettings()


@lru_cache(maxsize=16)
def load_yaml_config(filename: str) -> dict[str, Any]:
    """Đọc file cấu hình YAML từ thư mục configs/."""
    config_path = PROJECT_ROOT / "configs" / filename
    if not config_path.exists():
        raise FileNotFoundError(f"Không tìm thấy file cấu hình: {config_path}")
    with config_path.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}
