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
    # Hybrid Chat Provider (Phương án A): Cho phép tách riêng nhà cung cấp cho Chat Web/Telegram
    # ("auto" = theo LLM_PROVIDER | "gemini" = dùng tri thức chung Gemini cho chat tự nhiên | "ollama" = Local)
    chat_llm_provider: str = Field(default="auto", alias="CHAT_LLM_PROVIDER")
    chat_model_tier: str = Field(default="gemini_flash", alias="CHAT_MODEL_TIER")
    # Sales Multi-Agent Provider ("auto" | "mock" | "gemini" | "openai" | "ollama")
    sales_llm_provider: str = Field(default="auto", alias="SALES_LLM_PROVIDER")
    openai_api_key: str = Field(default="", alias="OPENAI_API_KEY")
    openai_model: str = Field(default="gpt-4o-mini", alias="OPENAI_MODEL")
    openai_vision_model: str = Field(default="gpt-4o-mini", alias="OPENAI_VISION_MODEL")
    # P1.2 / P4B: Bật Native Tool-Calling (11 tools) khi Chat dùng Gemini
    enable_chat_tool_calling: bool = Field(default=True, alias="ENABLE_CHAT_TOOL_CALLING")
    # P4B: Kiểm duyệt tuân thủ ngữ nghĩa nhẹ (gemini_flash) trong QA Critic (tự bỏ qua khi dry_run hoặc Ollama Local)
    enable_semantic_qa_critic: bool = Field(default=True, alias="ENABLE_SEMANTIC_QA_CRITIC")

    # Gemini API (ID chính thức không có `.0`: `gemini-4-hydrogen`; tự chuẩn hóa nếu nhập `gemini-4.0-*`)
    gemini_api_key: str = Field(default="", alias="GEMINI_API_KEY")
    gemini_model_pro: str = Field(default="gemini-2.5-pro", alias="GEMINI_MODEL_PRO")
    gemini_model_flash: str = Field(default="gemini-2.5-flash", alias="GEMINI_MODEL_FLASH")
    gemini_fallback_models: str = Field(
        default="gemini-2.5-flash,gemini-4-hydrogen",
        alias="GEMINI_FALLBACK_MODELS",
    )
    gemini_model_embedding: str = Field(default="gemini-embedding-001", alias="GEMINI_MODEL_EMBEDDING")
    # Tùy chọn hạ cánh tự động sang Ollama Local khi mọi model Gemini Cloud đều gặp 429/503 (mặc định tắt)
    enable_ollama_fallback_on_429: bool = Field(default=False, alias="ENABLE_OLLAMA_FALLBACK_ON_429")
    # Tách riêng nhà cung cấp vector embedding ("auto" | "ollama" | "gemini") để giữ đồng nhất chiều 1024d `ollama:bge-m3`
    embedding_provider: str = Field(default="auto", alias="EMBEDDING_PROVIDER")
    dry_run: bool = Field(default=False, alias="ISO_AGENT_DRY_RUN")

    # Local LLM via Ollama hoặc llama-server (chạy trực tiếp bằng RAM + GPU NVIDIA/AMD trên máy cá nhân, 0 đồng API)
    local_backend: str = Field(default="ollama", alias="LOCAL_BACKEND")  # "ollama" | "llama_cpp"
    ollama_base_url: str = Field(default="http://127.0.0.1:11434", alias="OLLAMA_BASE_URL")
    llama_cpp_base_url: str = Field(default="http://127.0.0.1:8080", alias="LLAMA_CPP_BASE_URL")
    ollama_model_pro: str = Field(default="qwen2.5:7b", alias="OLLAMA_MODEL_PRO")
    ollama_model_flash: str = Field(default="qwen2.5:7b", alias="OLLAMA_MODEL_FLASH")
    ollama_model_vision: str = Field(default="", alias="OLLAMA_MODEL_VISION")
    ollama_model_embedding: str = Field(default="bge-m3", alias="OLLAMA_MODEL_EMBEDDING")
    ollama_num_ctx: int = Field(default=4096, alias="OLLAMA_NUM_CTX")
    ollama_keep_alive: str = Field(default="15m", alias="OLLAMA_KEEP_ALIVE")
    local_model_keep_alive: str = Field(default="", alias="LOCAL_MODEL_KEEP_ALIVE")
    ollama_timeout_seconds: int = Field(default=300, alias="OLLAMA_TIMEOUT_SECONDS")

    # Bảo mật tùy chọn khi chia sẻ Web Local qua Cloudflare Tunnel (để trống = mở tự do)
    access_password: str = Field(default="", alias="ACCESS_PASSWORD")
    admin_username: str = Field(default="admin", alias="ADMIN_USERNAME")
    # Danh sách CORS origins (phân tách bằng dấu phẩy; mặc định "*" để tương thích Quick Tunnel local)
    cors_allow_origins: str = Field(default="*", alias="CORS_ALLOW_ORIGINS")
    # Giới hạn dung lượng file upload API (MB) chống cạn RAM/đĩa
    max_upload_size_mb: int = Field(default=30, alias="MAX_UPLOAD_SIZE_MB")
    # Trần ngân sách token hàng ngày cho server chạy dài ngày (tự reset mỗi ngày; mỗi lượt workflow vẫn có trần riêng 400k)
    daily_token_budget: int = Field(default=4_000_000, alias="DAILY_TOKEN_BUDGET")

    # Đề xuất 4 (v3.0 Hybrid): Messaging Gateway Di động (Telegram) & Proactive Cron 48h
    enable_gateway: bool = Field(default=False, alias="ENABLE_GATEWAY")
    telegram_bot_token: str = Field(default="", alias="TELEGRAM_BOT_TOKEN")
    gateway_allowed_user_ids: str = Field(default="", alias="GATEWAY_ALLOWED_USER_IDS")
    gateway_admin_user_ids: str = Field(default="", alias="GATEWAY_ADMIN_USER_IDS")
    gateway_hmac_secret: str = Field(default="", alias="GATEWAY_HMAC_SECRET")
    cron_digest_hour: int = Field(default=8, alias="CRON_DIGEST_HOUR")
    cron_digest_minute: int = Field(default=30, alias="CRON_DIGEST_MINUTE")

    # Chế độ ghi nhớ hội thoại:
    # - "direct_long_term" (mặc định): tự động ghi nhớ thẳng vào Trí nhớ Dài hạn (client_long_term_memory + FTS5 vĩnh viễn),
    #   KHÔNG lưu tạm 7 ngày, KHÔNG hỏi duyệt, giữ 7 kho RAG sạch chỉ chứa tài liệu/luật gốc bạn nạp.
    # - "staging_7d": bật lại chế độ cũ lưu tạm 7 ngày chờ duyệt nạp RAG.
    chat_memory_mode: str = Field(default="direct_long_term", alias="CHAT_MEMORY_MODE")
    # Tắt nhắc duyệt chủ động (giữ duyệt tay thầm lặng trong Tab 3 cho bản vá Skill `skill_patch`, không spam chat/Telegram)
    enable_proactive_staging_reminders: bool = Field(default=False, alias="ENABLE_PROACTIVE_STAGING_REMINDERS")
    # Tự động chạy cổng kiểm duyệt học liên tục SK-18 (ngay sau SK-15 và cron 08:30 hằng ngày; KHÔNG tự sửa skills/*.md)
    enable_auto_learning_governor: bool = Field(default=True, alias="ENABLE_AUTO_LEARNING_GOVERNOR")
    # Housekeeping tự động dài hạn (tự dọn cache/backup/log/snapshot cũ & catch-up cron khi bật laptop sau 08:30)
    enable_auto_housekeeping: bool = Field(default=True, alias="ENABLE_AUTO_HOUSEKEEPING")
    enable_cron_catchup_on_boot: bool = Field(default=True, alias="ENABLE_CRON_CATCHUP_ON_BOOT")
    housekeeping_template_cache_days: int = Field(default=30, alias="HOUSEKEEPING_TEMPLATE_CACHE_DAYS")
    housekeeping_template_cache_max_mb: int = Field(default=150, alias="HOUSEKEEPING_TEMPLATE_CACHE_MAX_MB")
    housekeeping_output_dir_days: int = Field(default=30, alias="HOUSEKEEPING_OUTPUT_DIR_DAYS")
    housekeeping_keep_db_backups: int = Field(default=2, alias="HOUSEKEEPING_KEEP_DB_BACKUPS")
    housekeeping_log_retention_days: int = Field(default=14, alias="HOUSEKEEPING_LOG_RETENTION_DAYS")
    housekeeping_snapshot_retention_days: int = Field(default=90, alias="HOUSEKEEPING_SNAPSHOT_RETENTION_DAYS")
    housekeeping_audit_retention_days: int = Field(default=180, alias="HOUSEKEEPING_AUDIT_RETENTION_DAYS")
    housekeeping_staging_archive_days: int = Field(default=60, alias="HOUSEKEEPING_STAGING_ARCHIVE_DAYS")
    housekeeping_keep_skill_backups: int = Field(default=15, alias="HOUSEKEEPING_KEEP_SKILL_BACKUPS")
    housekeeping_report_retention_days: int = Field(default=90, alias="HOUSEKEEPING_REPORT_RETENTION_DAYS")
    housekeeping_report_csv_window_days: int = Field(default=365, alias="HOUSEKEEPING_REPORT_CSV_WINDOW_DAYS")
    enable_auto_secretary_report: bool = Field(default=True, alias="ENABLE_AUTO_SECRETARY_REPORT")
    # Token xác thực riêng (tùy chọn) cho Node.js Crawler Worker gọi POST /api/v1/learning/web-ingest (header X-Worker-Token)
    web_ingest_token: str = Field(default="", alias="WEB_INGEST_TOKEN")
    web_ingest_verify_dns: bool = Field(default=False, alias="WEB_INGEST_VERIFY_DNS")
    # Sales Lead Webhook (tùy chọn — bắt buộc đặt token để mở POST /api/v1/webhooks/lead)
    sales_webhook_token: str = Field(default="", alias="SALES_WEBHOOK_TOKEN")
    sales_default_owner_id: str = Field(default="admin", alias="SALES_DEFAULT_OWNER_ID")
    # Deep Research R2 — Chuỗi 3 API tìm kiếm web mở hợp pháp tự động fallback (KHÔNG scrape SERP)
    # 1) Tavily (1,000 credit/tháng miễn phí, không cần thẻ) | 2) Gemini Grounding (dùng sẵn GEMINI_API_KEY) | 3) SearXNG (tự host Docker)
    tavily_api_key: str = Field(default="", alias="TAVILY_API_KEY")
    enable_gemini_search_grounding: bool = Field(default=True, alias="ENABLE_GEMINI_SEARCH_GROUNDING")
    gemini_grounding_model: str = Field(default="", alias="GEMINI_GROUNDING_MODEL")
    searxng_base_url: str = Field(default="", alias="SEARXNG_BASE_URL")
    search_provider_order: str = Field(default="tavily,gemini_grounding,searxng", alias="SEARCH_PROVIDER_ORDER")
    # Legacy (chỉ giữ tương thích ngược): Google CSE đóng đăng ký mới & tắt 01/01/2027; Bing v7 đã ngừng 11/08/2025
    google_cse_api_key: str = Field(default="", alias="GOOGLE_CSE_API_KEY")
    google_cse_cx: str = Field(default="", alias="GOOGLE_CSE_CX")
    bing_search_api_key: str = Field(default="", alias="BING_SEARCH_API_KEY")
    enable_auto_deep_research: bool = Field(default=True, alias="ENABLE_AUTO_DEEP_RESEARCH")
    deep_research_daily_questions: int = Field(default=3, alias="DEEP_RESEARCH_DAILY_QUESTIONS")
    deep_research_max_pages_per_question: int = Field(default=8, alias="DEEP_RESEARCH_MAX_PAGES_PER_QUESTION")
    deep_research_max_run_seconds: int = Field(default=900, alias="DEEP_RESEARCH_MAX_RUN_SECONDS")
    deep_research_max_daily_tokens: int = Field(default=50000, alias="DEEP_RESEARCH_MAX_DAILY_TOKENS")
    deep_research_chat_gap_score: float = Field(default=0.42, alias="DEEP_RESEARCH_CHAT_GAP_SCORE")

    # Đề xuất 5 (v3.0 Hybrid): Sandboxed Programmatic Tool Calling (execute_code)
    sandbox_prefer_docker: bool = Field(default=False, alias="SANDBOX_PREFER_DOCKER")
    sandbox_timeout_seconds: float = Field(default=10.0, alias="SANDBOX_TIMEOUT_SECONDS")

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

    # External Tesseract OCR MCP (kết nối repo tesseract-ocr ngoài + binary Tesseract cục bộ 0đ API)
    tesseract_repo_dir: str = Field(
        default=r"C:\Users\hoang\.gemini\antigravity\scratch\clone\tesseract",
        alias="TESSERACT_REPO_DIR",
    )
    tesseract_cmd: str = Field(default="", alias="TESSERACT_CMD")
    tesseract_tessdata_dir: str = Field(default="", alias="TESSERACT_TESSDATA_DIR")
    tesseract_lang: str = Field(default="vie", alias="TESSERACT_LANG")
    tesseract_dpi: int = Field(default=300, alias="TESSERACT_DPI")
    ocr_prefer_tesseract: bool = Field(default=True, alias="OCR_PREFER_TESSERACT")
    tesseract_max_workers: int = Field(default=3, alias="TESSERACT_MAX_WORKERS")
    tesseract_checkpoint_batch_pages: int = Field(default=25, alias="TESSERACT_CHECKPOINT_BATCH_PAGES")
    tesseract_enable_checkpoint: bool = Field(default=True, alias="TESSERACT_ENABLE_CHECKPOINT")
    max_ocr_upload_size_mb: int = Field(default=250, alias="MAX_OCR_UPLOAD_SIZE_MB")

    # Storage, Cloud PostgreSQL (Neon / Supabase / Vercel Postgres) & RAG
    rag_backend: str = Field(default="local_sqlite", alias="RAG_BACKEND")
    sqlite_db_path: str = Field(default="data/iso_agent.db", alias="SQLITE_DB_PATH")
    database_url: str = Field(default="", alias="DATABASE_URL")
    postgres_url: str = Field(default="", alias="POSTGRES_URL")
    postgres_dsn: str = Field(default="", alias="POSTGRES_DSN")
    qdrant_url: str = Field(default="", alias="QDRANT_URL")

    # Observability & JSONL Tracing siêu nhẹ (outputs/traces/YYYY-MM-DD.jsonl) + tùy chọn HTTP Langfuse
    enable_trace_log: bool = Field(default=True, alias="ENABLE_TRACE_LOG")
    trace_retention_days: int = Field(default=30, alias="TRACE_RETENTION_DAYS")
    langfuse_enabled: bool = Field(default=False, alias="LANGFUSE_ENABLED")
    langfuse_public_key: str = Field(default="", alias="LANGFUSE_PUBLIC_KEY")
    langfuse_secret_key: str = Field(default="", alias="LANGFUSE_SECRET_KEY")
    langfuse_host: str = Field(default="", alias="LANGFUSE_HOST")
    langfuse_base_url: str = Field(default="", alias="LANGFUSE_BASE_URL")

    # API & Outputs
    api_host: str = Field(default="127.0.0.1", alias="API_HOST")
    api_port: int = Field(default=8000, alias="API_PORT")
    output_dir: str = Field(default="outputs", alias="OUTPUT_DIR")

    @property
    def effective_langfuse_host(self) -> str:
        """Hỗ trợ cả `LANGFUSE_HOST` (v2) và `LANGFUSE_BASE_URL` (chuẩn copy .env của Langfuse v3)."""
        return (self.langfuse_host or "").strip() or (self.langfuse_base_url or "").strip() or "http://localhost:3000"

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
    def has_valid_openai_api_key(self) -> bool:
        """Kiểm tra có OPENAI_API_KEY thật cho phân hệ Sales (khi dùng SALES_LLM_PROVIDER=openai)."""
        key = (self.openai_api_key or "").strip()
        return bool(key) and not key.startswith("your_")

    @property
    def effective_local_backend(self) -> str:
        raw = (self.local_backend or "ollama").strip().lower()
        if raw in ("llama_cpp", "llama-server", "llamacpp"):
            return "llama_cpp"
        return "ollama"

    @property
    def effective_keep_alive(self) -> str:
        return (self.local_model_keep_alive or self.ollama_keep_alive or "15m").strip()

    @property
    def effective_llm_provider(self) -> str:
        """Trả về 'ollama' (Local RAM/GPU — hỗ trợ Ollama & llama-server) hoặc 'gemini' (Cloud API)."""
        raw = (self.llm_provider or "auto").strip().lower()
        if raw in ("ollama", "local", "local_ollama", "llama_cpp", "llama-server"):
            return "ollama"
        return "gemini"

    @property
    def effective_chat_llm_provider(self) -> str:
        """Trả về provider dành riêng cho hội thoại (Web Chat & Telegram).
        Nếu `CHAT_LLM_PROVIDER=gemini` nhưng thiếu `GEMINI_API_KEY`, tự động hạ cánh an toàn về `effective_llm_provider`."""
        raw = (self.chat_llm_provider or "auto").strip().lower()
        if raw in ("gemini", "cloud", "google"):
            return "gemini" if self.has_valid_gemini_api_key else self.effective_llm_provider
        if raw in ("ollama", "local", "local_ollama", "llama_cpp", "llama-server"):
            return "ollama"
        return self.effective_llm_provider

    @property
    def effective_sales_llm_provider(self) -> str:
        """Trả về provider cho phân hệ Sales: 'mock' | 'openai' | 'gemini' | 'ollama'."""
        if self.dry_run:
            return "mock"
        raw = (self.sales_llm_provider or "auto").strip().lower()
        if raw in ("mock", "dry_run", "offline"):
            return "mock"
        if raw in ("openai", "gpt", "chatgpt", "openai_gemini"):
            if self.has_valid_openai_api_key:
                return "openai"
            if raw == "openai_gemini" and self.has_valid_gemini_api_key:
                return "gemini"
            return "gemini" if self.has_valid_gemini_api_key else "mock"
        if raw in ("gemini", "cloud", "google"):
            if self.has_valid_gemini_api_key:
                return "gemini"
            return "openai" if self.has_valid_openai_api_key else "mock"
        if raw in ("ollama", "local", "local_ollama", "llama_cpp", "llama-server"):
            base = self.llama_cpp_base_url if self.effective_local_backend == "llama_cpp" else self.ollama_base_url
            return "ollama" if bool((base or "").strip()) else "mock"
        # "auto" / "": ưu tiên chuỗi ChatGPT (OpenAI) -> Gemini -> Ollama cho Sales Copilot
        raw_global = (self.llm_provider or "auto").strip().lower()
        if raw_global in ("mock", "dry_run", "offline"):
            return "mock"
        if self.has_valid_openai_api_key:
            return "openai"
        if self.has_valid_gemini_api_key:
            return "gemini"
        if self.effective_llm_provider == "ollama":
            base = self.llama_cpp_base_url if self.effective_local_backend == "llama_cpp" else self.ollama_base_url
            return "ollama" if bool((base or "").strip()) else "mock"
        return "mock"

    @property
    def effective_embedding_provider(self) -> str:
        """Trả về 'ollama', 'gemini', hoặc 'auto' (mặc định theo LLM_PROVIDER / tự khớp chiều vector DB)."""
        raw = (self.embedding_provider or "auto").strip().lower()
        if raw in ("ollama", "local", "local_ollama", "llama_cpp", "llama-server"):
            return "ollama"
        if raw in ("gemini", "cloud", "google"):
            return "gemini"
        return "auto"

    @property
    def effective_chat_memory_mode(self) -> str:
        """Trả về 'direct_long_term' (mặc định: ghi nhớ dài hạn tự động) hoặc 'staging_7d' (chờ duyệt 7 ngày cũ)."""
        raw = (self.chat_memory_mode or "direct_long_term").strip().lower()
        if raw in ("staging", "staging_7d", "7d", "buffer"):
            return "staging_7d"
        return "direct_long_term"

    @property
    def parsed_cors_origins(self) -> list[str]:
        """Tách CORS_ALLOW_ORIGINS thành danh sách origin sạch cho FastAPI CORSMiddleware."""
        raw = (self.cors_allow_origins or "*").strip()
        if not raw or raw == "*":
            return ["*"]
        items = [part.strip().rstrip("/") for part in raw.replace(";", ",").split(",") if part.strip()]
        return items or ["*"]

    @property
    def effective_dry_run(self) -> bool:
        """Tự động chạy dry-run an toàn nếu bật ISO_AGENT_DRY_RUN hoặc chọn Gemini nhưng chưa có GEMINI_API_KEY."""
        if self.dry_run:
            return True
        if self.effective_llm_provider == "ollama":
            base = self.llama_cpp_base_url if self.effective_local_backend == "llama_cpp" else self.ollama_base_url
            return not bool((base or "").strip())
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
