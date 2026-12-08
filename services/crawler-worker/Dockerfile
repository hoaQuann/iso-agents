# Sidecar Crawler Worker (Giai đoạn 2 — tách biệt hoàn toàn khỏi Vercel Python <120 MB)
# - Mặc định nhẹ (HTTP / Sitemap / RSS / JSON API): node:22-slim
# - Nếu cần chạy mode `playwright` cho SPA render JS được cấp phép, build với:
#   docker build --build-arg BASE_IMAGE=apify/actor-node-playwright-chrome:22 --build-arg INSTALL_PLAYWRIGHT=true .

ARG BASE_IMAGE=node:22.14-slim
FROM ${BASE_IMAGE}

WORKDIR /app/services/crawler-worker

COPY services/crawler-worker/package.json ./
COPY services/crawler-worker/package-lock.json ./
COPY services/crawler-worker/tsconfig.json ./

ARG INSTALL_PLAYWRIGHT=false
RUN if [ "$INSTALL_PLAYWRIGHT" = "true" ]; then \
      npm ci --omit=dev; \
    else \
      npm ci --omit=dev --omit=optional; \
    fi

COPY services/crawler-worker/src ./src
COPY configs/authorized_web_sources.yaml /app/configs/authorized_web_sources.yaml

ENV NODE_ENV=production
ENV ALLOWLIST_CONFIG_PATH=/app/configs/authorized_web_sources.yaml
ENV CRAWLER_STORAGE_DIR=/app/services/crawler-worker/storage
ENV ISO_API_BASE_URL=http://host.docker.internal:8000

RUN mkdir -p /app/services/crawler-worker/storage && chown -R node:node /app
USER node

CMD ["node", "src/index.ts", "--interval-hours", "12"]
