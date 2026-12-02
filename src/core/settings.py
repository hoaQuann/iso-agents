"""Quản lý cấu hình môi trường (.env), tự động nhận diện Vercel Serverless (/tmp & Cloud Postgres) và tải YAML configs."""

from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def is_vercel_runtime() -> bool:
    """Nhận diện đang chạy trong môi trường Vercel Serverless (chỉ /tmp có quyền ghi)."""
    return os.environ.get("VERCEL") == "1" or bool(os.environ.get("VERCEL_ENV"))


class PlatformSettings(BaseSettings):
    """Cấu hình runtime nạp từ biến môi trường hoặc file .env."""

    model_config = SettingsConfigDict(
        env_file=str(PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # LLM Provider: "auto" (mặc định Gemini) | "gemini" | "ollama" (Local LLM trên RAM/GPU)
    llm_provider: str = Field(default="auto", alias="LLM_PROVIDER")

    # Gemini API
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model_pro: str = Field(default="gemini-2.5-pro", alias="GEMINI_MODEL_PRO")
    gemini_model_flash: str = Field(default="gemini-2.5-flash", alias="GEMINI_MODEL_FLASH")
    gemini_model_embedding: str = Field(default="gemini-embedding-001", alias="GEMINI_MODEL_EMBEDDING")
    dry_run: bool = Field(default=False, alias="ISO_AGENT_DRY_RUN")

    # Local LLM via Ollama (chạy trực tiếp bằng RAM + GPU NVIDIA/AMD trên máy cá nhân, 0 đồng API)
    ollama_base_url: str = Field(default="http://127.0.0.1:11434", alias="OLLAMA_BASE_URL")
    ollama_model_pro: str = Field(default="qwen2.5:7b", alias="OLLAMA_MODEL_PRO")
    ollama_model_flash: str = Field(default="qwen2.5:7b", alias="OLLAMA_MODEL_FLASH")
    ollama_model_vision: str = Field(default="", alias="OLLAMA_MODEL_VISION")
    ollama_model_embedding: str = Field(default="bge-m3", alias="OLLAMA_MODEL_EMBEDDING")
    ollama_num_ctx: int = Field(default=8192, alias="OLLAMA_NUM_CTX")
    ollama_keep_alive: str = Field(default="15m", alias="OLLAMA_KEEP_ALIVE")
    ollama_timeout_seconds: int = Field(default=300, alias="OLLAMA_TIMEOUT_SECONDS")

    # Bảo mật tùy chọn khi chia sẻ Web Local qua Cloudflare Tunnel (để trống = mở tự do)
    access_password: str = Field(default="", alias="ACCESS_PASSWORD")

    # Google Drive MCP
    gdrive_auth_mode: str = Field(default="local", alias="GDRIVE_AUTH_MODE")
    gdrive_root_folder_id: str = Field(default="", alias="GDRIVE_ROOT_FOLDER_ID")
    gdrive_output_folder_id: str = Field(default="", alias="GDRIVE_OUTPUT_FOLDER_ID")
    gdrive_credentials_path: str = Field(default="secrets/credentials.json", alias="GDRIVE_CREDENTIALS_PATH")
    gdrive_token_path: str = Field(default="secrets/token.json", alias="GDRIVE_TOKEN_PATH")
    gdrive_service_account_path: str = Field(default="secrets/service_account.json", alias="GDRIVE_SERVICE_ACCOUNT_PATH")
    gdrive_service_account_json: str = Field(
        default="",
        alias="GDRIVE_SERVICE_ACCOUNT_JSON",
        description="Chuỗi JSON Service Account nạp qua Vercel Env Var (không cần commit file lên GitHub)",
    )
    gdrive_local_mirror_dir: str = Field(default="sample_drive_templates", alias="GDRIVE_LOCAL_MIRROR_DIR")

    # Storage, Cloud PostgreSQL (Neon / Supabase / Vercel Postgres) & RAG
    rag_backend: str = Field(default="local_sqlite", alias="RAG_BACKEND")
    sqlite_db_path: str = Field(default="data/iso_agent.db", alias="SQLITE_DB_PATH")
    database_url: str = Field(default="", alias="DATABASE_URL")
    postgres_url: str = Field(default="", alias="POSTGRES_URL")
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
    def is_vercel(self) -> bool:
        return is_vercel_runtime()

    @property
    def effective_database_url(self) -> str:
        """Ưu tiên chuỗi kết nối PostgreSQL từ Vercel/Neon/Supabase (DATABASE_URL / POSTGRES_URL)."""
        for candidate in (self.database_url, self.postgres_url):
            val = (candidate or "").strip()
            if val.startswith(("postgres://", "postgresql://")):
                if val.startswith("postgres://"):
                    return "postgresql://" + val[len("postgres://") :]
                return val
        # Chỉ dùng POSTGRES_DSN nếu người dùng thay bằng DSN thật (khác chuỗi mẫu docker-compose)
        dsn = (self.postgres_dsn or "").strip()
        if dsn.startswith(("postgres://", "postgresql://")) and "iso_user:iso_pass@localhost" not in dsn:
            if dsn.startswith("postgres://"):
                return "postgresql://" + dsn[len("postgres://") :]
            return dsn
        return ""

    @property
    def storage_mode(self) -> str:
        return "postgresql" if self.effective_database_url else ("vercel_tmp_sqlite" if self.is_vercel else "local_sqlite")

    @property
    def resolved_output_dir(self) -> Path:
        if self.is_vercel:
            path = Path("/tmp/iso_agent_outputs")
        else:
            path = Path(self.output_dir)
            if not path.is_absolute():
                path = PROJECT_ROOT / path
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def resolved_sqlite_path(self) -> Path:
        if self.is_vercel:
            path = Path("/tmp/iso_agent.db")
        else:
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
    def has_valid_gemini_api_key(self) -> bool:
        """Kiểm tra có GEMINI_API_KEY thật (AI Studio hoặc Vertex Express) để phục vụ Hybrid OCR ngay cả khi mặc định dùng Ollama."""
        key = (self.gemini_api_key or "").strip()
        return bool(key) and key != "your_gemini_api_key_here"

    @property
    def effective_llm_provider(self) -> str:
        """Trả về 'ollama' (Local RAM/GPU) hoặc 'gemini' (Cloud API)."""
        raw = (self.llm_provider or "auto").strip().lower()
        if raw in ("ollama", "local", "local_ollama"):
            return "ollama"
        return "gemini"

    @property
    def effective_dry_run(self) -> bool:
        """Tự động chạy dry-run an toàn nếu bật ISO_AGENT_DRY_RUN hoặc chọn Gemini nhưng chưa có GEMINI_API_KEY."""
        if self.dry_run:
            return True
        if self.effective_llm_provider == "ollama":
            return not bool((self.ollama_base_url or "").strip())
        return not self.has_valid_gemini_api_key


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
