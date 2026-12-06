# Sidecar Crawler Worker (`iso-agent-crawler-worker` v1.1 — Giai đoạn 2)

Dịch vụ **Node.js / TypeScript tách biệt hoàn toàn** khỏi lõi Python (`pyproject.toml` giữ `< 120 MB` cho Vercel Serverless), kết hợp kiến trúc của **Crawlee v4.0.0** và **12 kỹ thuật lõi của Scrapy v2.20.0** để thu thập tài liệu + tệp đính kèm (`.pdf`/`.docx`/`.xlsx`/`.md`/`.txt`) từ **các website / RSS / Sitemap / JSON API được cấp phép** rồi đẩy vào hàng chờ phê duyệt **`SK-18` → `knowledge_staging_buffer` → báo cáo sáng `08:30` (Tab 3 / Telegram)**.

## Ràng buộc an toàn & tuân thủ (cưỡng chế cứng trong mã)
- **Fail-Closed Allowlist:** đọc từ [`../../configs/authorized_web_sources.yaml`](../../configs/authorized_web_sources.yaml) *(mặc định `enabled: false`, `sources: []`)*. Cả worker lẫn backend FastAPI đều từ chối mọi hostname không nằm trong danh sách được bật.
- **Chống SSRF:** chặn `localhost`, `*.local`, `*.internal`, IP loopback / private RFC1918 / link-local / cloud metadata (`169.254.169.254`), kiểm tra lại **cả sau HTTP redirect**.
- **Tuân thủ `robots.txt` bắt buộc:** kiểm tra `isAllowed()`, tôn trọng `Crawl-delay` (sàn tối thiểu `min_crawl_delay_secs >= 2.0`), định danh minh bạch bằng `User-Agent`.
- **Không vượt rào chắn truy cập:** **không** hỗ trợ đăng nhập tài khoản bên thứ ba, đẩy phiên, giả lập fingerprint (`useFingerprints: false`), proxy evasion hay vượt CAPTCHA. Mọi mã HTTP `401 / 403 / 407 / 451` được dừng/bỏ qua ngay (`AccessRestrictedError`).
- **Không ghi thẳng 7 kho RAG:** toàn bộ dữ liệu đi qua `POST /api/v1/learning/web-ingest` (Markdown) hoặc `POST /api/v1/learning/web-ingest-file` (tệp đính kèm `.pdf`/`.docx`/`.xlsx`/`.md`/`.txt` → `SK-14`/`SK-13` kể cả OCR PDF `8→4→2→1`) → chuẩn hóa NFC TCVN 6909 → lọc nhiễu → kiểm định **`SK-18`** → nằm ở **`knowledge_staging_buffer`** chờ bạn bấm duyệt tay tại **Tab 3** hoặc **Telegram `/digest`**.

## Kiến trúc kết hợp Crawlee v4.0.0 + 12 cải tiến từ Scrapy v2.20.0
- `TwoGenerationDedupCache` (`src/dedup-and-throttle.ts`): cache chống trùng URL `O(1)` 2 thế hệ (Crawlee v4), không bao giờ gây *false hit*.
- `PerDomainThrottler` (`src/dedup-and-throttle.ts`): hàng đợi điều tiết riêng từng hostname + **AutoThrottle bất đối xứng** (`recordResponseLatency`, tăng ngay khi server chậm, giảm từ từ khi HTTP `200`, không giảm khi lỗi) + **wall-clock `_delay_deadline`** lưu bền qua restart (`domainDeadlines`).
- **Mid-stream Abort & Trần RAM tổng:** `readResponseBytesWithLimit` hủy `ReadableStream` ngay giữa dòng khi vượt `max_response_mb` / `max_attachment_mb`; `ResponseMemoryBudget` giới hạn tổng RAM response/attachment đang giữ (`max_active_response_mb: 32`, chống OOM kiểu `RESPONSE_MAX_ACTIVE_SIZE`).
- **4 cầu chì ngắt mạch `CloseSpiderGuard`:** `max_run_secs`, `timeout_no_item_secs`, `max_error_count`, `max_items_per_run` (`closeReason`).
- **Sitemap nâng cao & chống bom giải nén:** hỗ trợ `.xml.gz` (`gunzipWithLimit` chống gzip bomb `DecompressionLimitError`), lọc `<lastmod>` trước khi tải, `auto_discover_sitemaps` (hoặc seed `/robots.txt`), và `assertSafeXml` chặn `<!DOCTYPE`/`<!ENTITY>` (XXE / XML bomb).
- **Chống Spider Trap:** giới hạn `max_depth` (`bfs` / `dfs`) và `max_url_length` (`2048`).
- **Pipeline tệp đính kèm (`collect_attachments`):** tải `.pdf`/`.docx`/`.xlsx`/`.md`/`.txt` cùng `allowed_hostnames` → gửi multipart sang `POST /api/v1/learning/web-ingest-file` (tái sử dụng `convert_file_to_structured_markdown`, khử trùng SHA-256).
- **Chuẩn hóa URL đồng bộ Python ↔ Node.js:** loại tham số theo dõi (`utm_*`, `fbclid`, `gclid`, `msclkid`, ...) và sắp xếp query string giống hệt nhau.
- **RFC 9111 HTTP Cache & kiểm định chất lượng:** `parseHttpCacheExpiryMs` (`Cache-Control` `max-age`/`s-maxage`/`no-store`/`no-cache` + `Expires`, trần 7 ngày); `parseAndValidateJsonResponse` (`JsonValidationError` chặn HTML lỗi trả HTTP `200`); Health Contract (`min_items_expected`, `min_markdown_chars` → `healthWarnings`).
- **Error taxonomy:** `NonRetryableError`, `AccessRestrictedError`, `AfterCommitError`, `ResponseSizeLimitError`, `DecompressionLimitError`, `JsonValidationError`.
- `RecoverableCheckpoint` (`src/bridge-client.ts`, schema `v1.1`): lưu nguyên tử (`tmp` + `rename`) tại `./storage/state/checkpoint.json` kèm `ETag` / `If-Modified-Since`, `lastmod`, `cacheExpiresAtMs` và `domainDeadlines`.
- Dual-Engine (`src/engine.ts`):
  - **`http_cheerio` / `sitemap` / `rss` / `json_api`:** chạy ngay trên **Node.js ≥ 22.15** (native `fetch` + detect charset tiếng Việt + Open Graph + HTML→Markdown), **không bắt buộc cài `playwright`**.
  - **`playwright`:** nạp động `crawlee` `PlaywrightCrawler` (`headless: true`, `useFingerprints: false`) khi nguồn được cấp phép bắt buộc render JavaScript SPA.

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
node src/index.ts --once                    # Đẩy ứng viên vào Staging API (SK-18 -> Tab 3 / 08:30)
node src/index.ts --interval-hours 12       # Chạy nền định kỳ mỗi 12 giờ
```

## Chạy bằng Docker Compose (tùy chọn)
```powershell
docker compose --profile crawler up -d --build crawler-worker
```
