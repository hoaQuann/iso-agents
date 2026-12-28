# ==============================================================================
# ISO AGENT PLATFORM — DOCKER BACKEND (Render Free 512MB / Cloud Run / Railway)
# ==============================================================================
# Tùy chọn Build Args:
# - Render Free (512 MB RAM): mặc định gọn nhẹ (~140 MB RAM, build ~60s, không lo OOM)
# - Cloud Run / Render Starter (>= 2 GB RAM): bật INSTALL_LIBREOFFICE=true INSTALL_DOCKER_FULL=true
#   (và tùy chọn INSTALL_DOCLING=true để phân tích bảng PDF siêu phức tạp)
FROM python:3.12-slim

ARG INSTALL_LIBREOFFICE=false
ARG INSTALL_DOCKER_FULL=false
ARG INSTALL_DOCLING=false
ARG INSTALL_SALES=true

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    PORT=10000

# 1. Cài Font tiếng Việt chuẩn Unicode (nhẹ ~5MB) + tùy chọn LibreOffice khi bật Visual QA
RUN apt-get update && apt-get install -y --no-install-recommends \
    fonts-liberation \
    fonts-dejavu-core \
    fontconfig \
    curl \
    ca-certificates \
    && if [ "$INSTALL_LIBREOFFICE" = "true" ]; then \
        apt-get install -y --no-install-recommends libreoffice-writer libreoffice-core fonts-noto-core; \
    fi \
    && fc-cache -fv \
    && rm -rf /var/lib/apt/lists/*

# 2. Cài uv tốc độ cao
COPY --from=ghcr.io/astral-sh/uv:latest /uv /usr/local/bin/uv

WORKDIR /app

# 3. Cài đặt dependencies theo cấu hình RAM mục tiêu
COPY pyproject.toml uv.lock README.md ./
RUN EXTRA_FLAGS="" && \
    if [ "$INSTALL_DOCKER_FULL" = "true" ]; then EXTRA_FLAGS="$EXTRA_FLAGS --extra docker-full"; fi && \
    if [ "$INSTALL_DOCLING" = "true" ]; then EXTRA_FLAGS="$EXTRA_FLAGS --extra rag-prod"; fi && \
    if [ "$INSTALL_SALES" = "true" ]; then EXTRA_FLAGS="$EXTRA_FLAGS --extra sales"; fi && \
    uv sync --frozen --no-dev --no-install-project $EXTRA_FLAGS

# 4. Copy mã nguồn, cấu hình, 11 Skills Markdown và 6 Kho tri thức RAG
COPY configs ./configs
COPY skills ./skills
COPY knowledge_base ./knowledge_base
COPY sample_drive_templates ./sample_drive_templates
COPY src ./src
COPY api ./api
COPY public ./public

RUN EXTRA_FLAGS="" && \
    if [ "$INSTALL_DOCKER_FULL" = "true" ]; then EXTRA_FLAGS="$EXTRA_FLAGS --extra docker-full"; fi && \
    if [ "$INSTALL_DOCLING" = "true" ]; then EXTRA_FLAGS="$EXTRA_FLAGS --extra rag-prod"; fi && \
    if [ "$INSTALL_SALES" = "true" ]; then EXTRA_FLAGS="$EXTRA_FLAGS --extra sales"; fi && \
    uv sync --frozen --no-dev $EXTRA_FLAGS && \
    mkdir -p /app/data /app/outputs

EXPOSE 10000

HEALTHCHECK --interval=30s --timeout=10s --start-period=20s --retries=3 \
    CMD curl -fsS http://127.0.0.1:${PORT:-10000}/health || exit 1

# Tự động nhận diện biến PORT của Render (10000), Cloud Run (8080) hoặc Railway
CMD ["sh", "-c", "uv run --no-sync uvicorn api.main:app --host 0.0.0.0 --port ${PORT:-10000}"]
