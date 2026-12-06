# Sidecar Crawler Worker (`iso-agent-crawler-worker` v0.3.0 — Giai đoạn 2)

Dịch vụ **Node.js / TypeScript tách biệt hoàn toàn** khỏi lõi Python (`pyproject.toml` giữ `< 120 MB` cho Vercel Serverless), áp dụng các mẫu kỹ thuật chuẩn của **Crawlee v4.0.0** để thu thập tài liệu từ **các website / RSS / Sitemap / JSON API được cấp phép** rồi đẩy vào hàng chờ phê duyệt **`SK-18` → `knowledge_staging_buffer` → báo cáo sáng `08:30` (Tab 3 / Telegram)**.

## Ràng buộc an toàn & tuân thủ (cưỡng chế cứng trong mã)
- **Fail-Closed Allowlist:** đọc từ [`../../configs/authorized_web_sources.yaml`](../../configs/authorized_web_sources.yaml) *(mặc định `enabled: false`, `sources: []`)*. Cả worker lẫn backend FastAPI đều từ chối mọi hostname không nằm trong danh sách được bật.
- **Chống SSRF:** chặn `localhost`, `*.local`, `*.internal`, IP loopback / private RFC1918 / link-local / cloud metadata (`169.254.169.254`), kiểm tra lại **cả sau HTTP redirect**.
- **Tuân thủ `robots.txt` bắt buộc:** kiểm tra `isAllowed()`, tôn trọng `Crawl-delay` (sàn tối thiểu `min_crawl_delay_secs >= 2.0`), định danh minh bạch bằng `User-Agent`.
- **Không vượt rào chắn truy cập:** **không** hỗ trợ đăng nhập tài khoản bên thứ ba, đẩy phiên, giả lập fingerprint (`useFingerprints: false`), proxy evasion hay vượt CAPTCHA. Mọi mã HTTP `401 / 403 / 407 / 451` được dừng/bỏ qua ngay (`AccessRestrictedError`).
- **Không ghi thẳng 7 kho RAG:** toàn bộ dữ liệu đi qua `POST /api/v1/learning/web-ingest` → chuẩn hóa NFC TCVN 6909 → lọc nhiễu → kiểm định **`SK-18`** → nằm ở **`knowledge_staging_buffer`** chờ bạn bấm duyệt tay tại **Tab 3** hoặc **Telegram `/digest`**.

## Kiến trúc áp dụng từ Crawlee v4
- `TwoGenerationDedupCache` (`src/dedup-and-throttle.ts`): cache chống trùng URL `O(1)` 2 thế hệ, không bao giờ gây *false hit*.
- `PerDomainThrottler` (`src/dedup-and-throttle.ts`): hàng đợi điều tiết riêng từng hostname + backoff khi gặp `429`/`503` (1 site chậm không kẹt site khác).
- `NonRetryableError` / `AccessRestrictedError` / `AfterCommitError`: phân loại lỗi rõ ràng, tránh retry vô ích hay nhân đôi bản ghi.
- `RecoverableCheckpoint` (`src/bridge-client.ts`): lưu checkpoint nguyên tử (`tmp` + `rename`) tại `./storage/state/checkpoint.json` kèm `ETag` / `If-Modified-Since` (`304 Not Modified`).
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
