# ==============================================================================
# ISO AGENT PLATFORM — HIGH-CAPACITY DOCKER BACKEND
# Tương thích 100% với Google Cloud Run, Railway, Render và VPS Docker
# Bao gồm: Python 3.12 + LibreOffice (Visual QA DOCX->PDF->PNG) + Font tiếng Việt + PyMuPDF + PostgreSQL
# ==============================================================================
FROM python:3.12-slim

ARG INSTALL_DOCLING=false

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    PORT=8080

# 1. Cài hệ thống: LibreOffice (render DOCX->PDF kiểm tra Banner), Font tiếng Việt chuẩn Unicode
RUN apt-get update && apt-get install -y --no-install-recommends \
    libreoffice-writer \
    libreoffice-core \
    fonts-liberation \
    fonts-dejavu-core \
    fonts-noto-core \
    fontconfig \
    curl \
    ca-certificates \
    && fc-cache -fv \
    && rm -rf /var/lib/apt/lists/*

# 2. Cài uv tốc độ cao
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# 3. Cài đặt dependencies dung lượng cao (không bị trần 500MB của Vercel!)
COPY pyproject.toml uv.lock README.md ./
RUN if [ "$INSTALL_DOCLING" = "true" ]; then \
        uv sync --frozen --no-dev --no-install-project --extra docker-full --extra rag-prod; \
    else \
        uv sync --frozen --no-dev --no-install-project --extra docker-full; \
    fi

# 4. Copy toàn bộ mã nguồn, cấu hình, 11 Skills Markdown và 6 Kho tri thức RAG
COPY configs ./configs
COPY skills ./skills
COPY knowledge_base ./knowledge_base
COPY sample_drive_templates ./sample_drive_templates
COPY src ./src
COPY api ./api
COPY public ./public

RUN if [ "$INSTALL_DOCLING" = "true" ]; then \
        uv sync --frozen --no-dev --extra docker-full --extra rag-prod; \
    else \
        uv sync --frozen --no-dev --extra docker-full; \
    fi && mkdir -p /app/data /app/outputs

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${PORT:-8080}/health || exit 1

# Tự động nhận diện biến PORT của Google Cloud Run (8080), Railway hoặc Render (10000)
CMD ["sh", "-c", "uv run --no-sync uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-8080}"]
