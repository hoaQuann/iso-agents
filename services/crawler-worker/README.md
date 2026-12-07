# Sidecar Crawler Worker (`iso-agent-crawler-worker` v1.3 — Giai đoạn 2+)

Dịch vụ **Node.js / TypeScript tách biệt hoàn toàn** khỏi lõi Python (`pyproject.toml` giữ `< 120 MB` cho Vercel Serverless). Các module TS tự cài đặt (chạy 0 dependency cho chế độ HTTP-first) lấy cảm hứng từ **Crawlee v4.0.0**, **12 kỹ thuật lõi Scrapy v2.20.0** và **10 cải tiến tuân thủ Scrapling v0.5.2** *(khi bật mode `playwright` tùy chọn, `package.json` đang pin `crawlee@^3.13.0`; loại bỏ hoàn toàn stealth/fingerprint/vượt CAPTCHA)* để thu thập tài liệu + tệp đính kèm (`.pdf`/`.docx`/`.xlsx`/`.md`/`.txt`) từ **các website / RSS / Sitemap / JSON API / CSV Feed được cấp phép** rồi đẩy vào hàng chờ phê duyệt **`SK-18` → `knowledge_staging_buffer` → báo cáo sáng `08:30` (Tab 3 / Telegram)**.

## Ràng buộc an toàn & tuân thủ (cưỡng chế cứng trong mã)
- **Fail-Closed Allowlist:** đọc từ [`../../configs/authorized_web_sources.yaml`](../../configs/authorized_web_sources.yaml) *(mặc định `enabled: false`, `sources: []`)*. Cả worker lẫn backend FastAPI đều từ chối mọi hostname không nằm trong danh sách được bật.
- **Chống SSRF & DNS-Rebinding (`v1.3`):** chặn `localhost`, `*.local`, `*.internal`, IP loopback / private RFC1918 / link-local / CGNAT (`100.64.0.0/10`) / cloud metadata (`169.254.169.254`); phân giải DNS (`isSafePublicUrlWithDns`) và dùng **`redirect: 'manual'`** kiểm tra từng hop (tối đa 4 hop) ở cả `engine.ts` lẫn `robots.ts`.
- **Khóa loại trừ tài nguyên (`Playwright` ↔ `Ollama`):** kiểm tra `data/.resource_mutex.json` trước khi mở trình duyệt để bảo vệ laptop ~16 GB RAM.
- **Tuân thủ `robots.txt` bắt buộc:** kiểm tra `isAllowed()`, tôn trọng `Crawl-delay` (sàn tối thiểu `min_crawl_delay_secs >= 2.0`), định danh minh bạch bằng `User-Agent`.
- **Không vượt rào chắn truy cập:** **không** hỗ trợ đăng nhập tài khoản bên thứ ba, đẩy phiên, giả lập fingerprint (`useFingerprints: false`), proxy evasion hay vượt CAPTCHA. Mọi mã HTTP `401 / 403 / 407 / 451` được dừng/bỏ qua ngay (`AccessRestrictedError`).
- **Không ghi thẳng 7 kho RAG:** toàn bộ dữ liệu đi qua `POST /api/v1/learning/web-ingest` (Markdown) hoặc `POST /api/v1/learning/web-ingest-file` (tệp đính kèm `.pdf`/`.docx`/`.xlsx`/`.md`/`.txt` → `SK-14`/`SK-13` kể cả OCR PDF `8→4→2→1`) → chuẩn hóa NFC TCVN 6909 → lọc nhiễu → kiểm định **`SK-18`** → nằm ở **`knowledge_staging_buffer`** chờ bạn bấm duyệt tay tại **Tab 3** hoặc **Telegram `/digest`**.

## Kiến trúc kết hợp Crawlee v4.0.0 + Scrapy v2.20.0 + Scrapling v0.5.2
- `TwoGenerationDedupCache` (`src/dedup-and-throttle.ts`): cache chống trùng URL `O(1)` 2 thế hệ (Crawlee v4), không bao giờ gây *false hit*.
- `PerDomainThrottler` (`src/dedup-and-throttle.ts`): hàng đợi điều tiết riêng từng hostname + **AutoThrottle bất đối xứng** + **`Retry-After` HTTP-date (RFC 9110 §5.6.7)** + **wall-clock `_delay_deadline`** lưu bền qua restart (`domainDeadlines`).
- **`robots.txt` nâng cao (`src/robots.ts`):** tự gỡ **UTF-8 BOM (`\uFEFF`)** đầu tệp (tránh mất dòng `User-agent: *` trên cổng IIS/`.gov.vn`), hỗ trợ **`Request-rate`** (`req/period[s|m|h]`), in-flight promise lock per-origin & `prefetch()` song song.
- **Lọc chống Indirect Prompt Injection 2 lớp (`sanitize_for_ai`):** bóc `<template>`, `aria-hidden="true"`, `[hidden]`, phần tử CSS inline ẩn (phân tích từng declaration, đổi `/*...*/` thành khoảng trắng để không xóa nhầm `opacity:0.95`/`display:no/**/ne`), ký tự zero-width Unicode (`\u200b`...) & control chars ở cả Node.js (`src/extract.ts`) lẫn Python (`web_staging_bridge.py`).
- **Adaptive Self-Healing Selectors (`src/adaptive-selector.ts`):** kích hoạt `content_selector`/`title_selector`/`date_selector`, lưu chữ ký cấu trúc DOM vào `./storage/state/selectors.json` và tự phục hồi khi website đổi `class`/`id` (kèm cảnh báo `[ADAPTIVE_RELOCATED]`).
- **Mid-stream Abort & Trần RAM tổng:** `readResponseBytesWithLimit` hủy `ReadableStream` ngay giữa dòng khi vượt `max_response_mb` / `max_attachment_mb`; `ResponseMemoryBudget` giới hạn tổng RAM response/attachment (`max_active_response_mb: 32`).
- **4 cầu chì `CloseSpiderGuard` + Pause/Resume 2 nấc `Ctrl+C`:** `SIGINT` lần 1 chờ request hiện tại xong và lưu `pendingQueues` nguyên tử dạng **JSON** *(không dùng `pickle`)* trong `./storage/state/checkpoint.json` (`v1.2`); `SIGINT` lần 2 dừng ngay.
- **Sitemap / RSS / CSV Feed & chống bom giải nén:** kiểm magic bytes `0x1f 0x8b` *(tránh lỗi double-gunzip khi `fetch()` đã tự bung `Content-Encoding: gzip`)*, `gunzipWithLimit`, lọc `<lastmod>`, tùy chọn `<xhtml:link rel="alternate">`, `auto_discover_sitemaps`, `assertSafeXml` chặn `<!DOCTYPE`/`<!ENTITY>`, và mode `csv_feed` (gỡ UTF-8 BOM Excel).
- **Khám phá link sạch & Chống Spider Trap:** `max_depth` (`bfs`/`dfs`), `max_url_length` (`2048`), tôn trọng **`<base href>`** ngoài `<template>`, tự bỏ qua đuôi tệp tĩnh (`.png`, `.mp4`, `.css`, `.js`, `.tar.gz`...), giải mã charset RFC 2231.
- **Offline Response Replay Cache (`--dev-cache` / `--clear-dev-cache`):** lưu nguyên response JSON + base64 nguyên tử tại `./storage/dev-cache/` để debug selector/Markdown mà không gọi lại server nguồn.
- **Pipeline tệp đính kèm (`collect_attachments`):** tải `.pdf`/`.docx`/`.xlsx`/`.md`/`.txt` cùng `allowed_hostnames` → gửi multipart sang `POST /api/v1/learning/web-ingest-file` (tái sử dụng `convert_file_to_structured_markdown`, khử trùng SHA-256).
- **Chuẩn hóa URL đồng bộ Python ↔ Node.js:** loại tham số theo dõi (`utm_*`, `fbclid`, `gclid`, `msclkid`, ...) và sắp xếp query string giống hệt nhau.
- **RFC 9111 HTTP Cache, kiểm định chất lượng & thống kê:** `parseHttpCacheExpiryMs` (`max-age`/`s-maxage`/`no-store`/`no-cache` + `Expires`, trần 7 ngày); `parseAndValidateJsonResponse` (`JsonValidationError`); Health Contract (`min_items_expected`, `min_markdown_chars`); `responseStatusCounts` & `domainResponseBytes`.
- Dual-Engine (`src/engine.ts`):
  - **`http_cheerio` / `sitemap` / `rss` / `json_api` / `csv_feed`:** chạy ngay trên **Node.js ≥ 22.15**, **không bắt buộc cài `playwright`**.
  - **`playwright`:** nạp động `crawlee` `PlaywrightCrawler` (`headless: true`, `useFingerprints: false`), tự **chặn tài nguyên thừa** (`disable_resources` + `blocked_resource_domains` suffix `O(1)`), **trải phẳng open Shadow DOM** (`pierce_shadow_dom`) & retry `page.content()` trên Windows.

## Chạy nhanh (Windows PowerShell)

```powershell
cd services/crawler-worker

# 1. Kiểm tra allowlist & chạy bộ unit test (chạy ngay trên Node 22.15+/24, chưa cần npm install!)
node src/index.ts --check-config
node --test test/worker.test.ts

# 2. (Tùy chọn) Tạo .env riêng nếu đặt WEB_INGEST_TOKEN hoặc ACCESS_PASSWORD
copy .env.example .env

# 3. (Chỉ khi cần chuyển Markdown bằng turndown hoặc mode `playwright` cho SPA render JS)
npm install
npx playwright install chromium

# 4. Khi bạn đã thêm website/API được cấp phép vào configs/authorized_web_sources.yaml (enabled: true):
node src/index.ts --once --dry-run          # Xem trước JSON tại ./storage/dry-run-batch.json
node src/index.ts --once --dev-cache        # Lưu & phát lại response offline (./storage/dev-cache) để chỉnh selector
node src/index.ts --clear-dev-cache         # Dọn cache replay offline
node src/index.ts --once                    # Đẩy ứng viên vào Staging API (SK-18 -> Tab 3 / 08:30)
node src/index.ts --interval-hours 12       # Chạy nền định kỳ mỗi 12 giờ (Ctrl+C lần 1 = pause & lưu pending queue JSON)
```

## Chạy bằng Docker Compose (tùy chọn)
```powershell
docker compose --profile crawler up -d --build crawler-worker
```
