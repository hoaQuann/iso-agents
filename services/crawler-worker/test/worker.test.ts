/**
 * Bộ kiểm thử đơn vị & tích hợp cục bộ cho `iso-agent-crawler-worker`
 * Chạy trực tiếp bằng Node >= 22.15 built-in runner: `node --test test/worker.test.ts` (0 deps ngoài).
 */

import test from 'node:test';
import assert from 'node:assert/strict';
import http from 'node:http';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import { gzipSync } from 'node:zlib';
import {
    canonicalizeUrl,
    getAttachmentExtension,
    isRestrictedHttpStatus,
    isSafePublicUrl,
    isUrlAllowedForSource,
    loadAllowlistFromFile,
    normalizeConfig,
    normalizeHostname,
    parseSimpleYaml,
} from '../src/policy.ts';
import { parseRobotsTxt } from '../src/robots.ts';
import {
    CloseSpiderGuard,
    DecompressionLimitError,
    JsonValidationError,
    PerDomainThrottler,
    ResponseMemoryBudget,
    ResponseSizeLimitError,
    TwoGenerationDedupCache,
    parseHttpCacheExpiryMs,
} from '../src/dedup-and-throttle.ts';
import {
    assertSafeXml,
    decodeResponseBytes,
    extractHtmlDocument,
    gunzipWithLimit,
    isGzipBytes,
    parseAndValidateJsonResponse,
    parseRssOrAtomXml,
    parseSitemapXml,
} from '../src/extract.ts';
import { RecoverableCheckpoint } from '../src/bridge-client.ts';
import { readResponseBytesWithLimit, runAuthorizedCrawlerOnce } from '../src/engine.ts';

test('SSRF guard blocks localhost, RFC1918, metadata, embedded creds and non-http schemes', () => {
    const blocked = [
        'http://localhost:8000/secret',
        'http://127.0.0.1/admin',
        'http://10.0.0.1/internal',
        'http://172.16.5.4/',
        'http://192.168.1.10/',
        'http://169.254.169.254/latest/meta-data/',
        'http://[::1]:8080/',
        'http://service.internal/api',
        'http://intranet/docs',
        'file:///etc/passwd',
        'javascript:alert(1)',
        'https://user:pass@example.org/doc',
    ];
    for (const u of blocked) {
        assert.equal(isSafePublicUrl(u).ok, false, `Expected blocked: ${u}`);
    }
    assert.equal(isSafePublicUrl('https://vbpl.example.org/van-ban/123').ok, true);
    assert.equal(normalizeHostname('Example.ORG.'), 'example.org');
    assert.equal(canonicalizeUrl('HTTPS://Example.ORG:443/doc/a/#sec1'), 'https://example.org/doc/a');
});

test('Real repo configs/authorized_web_sources.yaml starts fail-closed (enabled=false, sources=[])', async () => {
    const cfgPath = path.resolve(import.meta.dirname, '../../../configs/authorized_web_sources.yaml');
    const cfg = await loadAllowlistFromFile(cfgPath);
    assert.equal(cfg.enabled, false);
    assert.equal(cfg.defaults.respect_robots_txt, true);
    assert.ok(cfg.defaults.min_crawl_delay_secs >= 2.0);
    assert.equal(cfg.sources.length, 0);
    assert.equal(isRestrictedHttpStatus(401, cfg.defaults), true);
    assert.equal(isRestrictedHttpStatus(403, cfg.defaults), true);
    assert.equal(isRestrictedHttpStatus(451, cfg.defaults), true);
});

test('parseSimpleYaml and fail-closed allowlist enforce hostname + include/exclude patterns', () => {
    const raw = parseSimpleYaml(`
version: "1.0"
enabled: true
defaults:
  respect_robots_txt: false # phải bị cưỡng chế về true!
  min_crawl_delay_secs: 0.1 # phải bị nâng lên >= 1.0!
sources:
  - id: "demo_gov"
    name: "Nguồn mẫu"
    enabled: true
    mode: "sitemap"
    allowed_hostnames:
      - "portal.example.org"
    seed_urls:
      - "https://portal.example.org/sitemap.xml"
    include_patterns:
      - "/van-ban/"
    exclude_patterns:
      - "/dang-nhap"
    target_bucket: "kb_vietnam_laws"
    license_note: "Public"
`);
    const cfg = normalizeConfig(raw);
    assert.equal(cfg.defaults.respect_robots_txt, true);
    assert.ok(cfg.defaults.min_crawl_delay_secs >= 1.0);
    const src = cfg.sources[0];
    assert.equal(isUrlAllowedForSource('https://portal.example.org/van-ban/iso-9001', cfg, src).ok, true);
    assert.equal(isUrlAllowedForSource('https://portal.example.org/van-ban/dang-nhap', cfg, src).ok, false);
    assert.equal(isUrlAllowedForSource('https://portal.example.org/tin-tuc/1', cfg, src).ok, false);
    assert.equal(isUrlAllowedForSource('https://other-site.example.org/van-ban/1', cfg, src).ok, false);
});

test('robots.txt parser enforces Disallow, Allow longest-match, Crawl-delay and same-host Sitemap', () => {
    const r = parseRobotsTxt(
        `
User-agent: *
Disallow: /private/
Allow: /private/public-summary
Crawl-delay: 4
Sitemap: https://portal.example.org/sitemap.xml
Sitemap: https://evil.example.net/sitemap.xml
`,
        'https://portal.example.org',
        'ISOAgentPlatform-ResearchBot/0.3',
    );
    assert.equal(r.isAllowed('https://portal.example.org/docs/1'), true);
    assert.equal(r.isAllowed('https://portal.example.org/private/secret'), false);
    assert.equal(r.isAllowed('https://portal.example.org/private/public-summary'), true);
    assert.equal(r.crawlDelaySecs, 4);
    assert.deepEqual(r.sitemaps, ['https://portal.example.org/sitemap.xml']);
});

test('TwoGenerationDedupCache rotates without false hits & PerDomainThrottler isolates pacing', async () => {
    const cache = new TwoGenerationDedupCache(4); // generationSize = 2
    cache.add('k1', '1');
    cache.add('k2', '2');
    cache.add('k3', '3'); // rotate: previous={k1,k2}, current={k3}
    assert.equal(cache.has('k1'), true);
    assert.equal(cache.has('k3'), true);
    cache.add('k4', '4');
    cache.add('k5', '5'); // rotate: previous={k3,k4}, current={k5}; k1 dropped (miss only, never false hit)
    assert.equal(cache.has('k1'), false);
    assert.equal(cache.has('k3'), true);
    assert.equal(cache.has('k5'), true);
    assert.equal(cache.has('never-seen'), false);

    const throttler = new PerDomainThrottler(0.05);
    const t0 = Date.now();
    await throttler.acquire('a.example.org', 0.06);
    await throttler.acquire('a.example.org', 0.06);
    const elapsed = Date.now() - t0;
    assert.ok(elapsed >= 45, `Expected delay >= 45ms, got ${elapsed}ms`);
});

test('HTML extraction (NFC Vietnamese), Sitemap XML & RSS 2.0 parsing work cleanly', async () => {
    const html = `<!doctype html><html><head>
      <meta charset="utf-8">
      <title>Thông tư hướng dẫn</title>
      <meta property="og:description" content="Tóm tắt quy định đánh giá sự phù hợp PT5">
      <meta property="article:published_time" content="2026-05-01">
    </head><body>
      <nav>Menu bỏ qua</nav>
      <main>
        <h1>Hướng dẫn ISO 9001:2026</h1>
        <p>Doanh nghiệp áp dụng kiểm soát tài liệu theo điều khoản 7.5 và chuẩn TCVN 6909:2001.</p>
        <a href="/van-ban/chi-tiet-1">Xem chi tiết</a>
      </main>
    </body></html>`;
    const decoded = decodeResponseBytes(new TextEncoder().encode(html), 'text/html');
    const doc = await extractHtmlDocument(decoded, 'https://portal.example.org/van-ban/index');
    assert.equal(doc.title, 'Hướng dẫn ISO 9001:2026');
    assert.equal(doc.publishedDate, '2026-05-01');
    assert.match(doc.markdown, /điều khoản 7\.5/);
    assert.ok(!doc.markdown.includes('Menu bỏ qua'));
    assert.deepEqual(doc.links, ['https://portal.example.org/van-ban/chi-tiet-1']);

    const sm = parseSitemapXml(
        `<urlset><url><loc>https://portal.example.org/van-ban/1</loc></url></urlset>`,
    );
    assert.deepEqual(sm.urls, ['https://portal.example.org/van-ban/1']);

    const rss = parseRssOrAtomXml(
        `<rss><channel><item><title>Nghị định mới</title><link>https://portal.example.org/van-ban/nd1</link><description>Nội dung tóm tắt hợp quy</description><pubDate>2026-06-01</pubDate></item></channel></rss>`,
    );
    assert.equal(rss.length, 1);
    assert.equal(rss[0].title, 'Nghị định mới');
});

test('End-to-end compliant crawl over ephemeral local fixture honors robots.txt, 403 stop, 304 ETag & Staging API batch', async () => {
    const receivedBatches: unknown[] = [];
    const server = http.createServer(async (req, res) => {
        const url = req.url || '/';
        if (url === '/robots.txt') {
            res.writeHead(200, { 'Content-Type': 'text/plain' });
            res.end('User-agent: *\nDisallow: /blocked-by-robots/\nCrawl-delay: 0\n');
            return;
        }
        if (url === '/sitemap.xml') {
            const addr = server.address();
            const port = typeof addr === 'object' && addr ? addr.port : 0;
            res.writeHead(200, { 'Content-Type': 'application/xml' });
            res.end(`<?xml version="1.0"?><urlset>
              <url><loc>http://127.0.0.1:${port}/van-ban/ok-doc</loc></url>
              <url><loc>http://127.0.0.1:${port}/blocked-by-robots/secret</loc></url>
              <url><loc>http://127.0.0.1:${port}/van-ban/paywalled-403</loc></url>
            </urlset>`);
            return;
        }
        if (url === '/van-ban/ok-doc') {
            if (req.headers['if-none-match'] === '"v1-etag"') {
                res.writeHead(304);
                res.end();
                return;
            }
            res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8', ETag: '"v1-etag"' });
            res.end(
                '<html><body><main><h1>Tiêu chuẩn ISO 9001:2026 công khai</h1><p>Tài liệu hướng dẫn kiểm soát quá trình, đánh giá rủi ro và cải tiến liên tục cho doanh nghiệp sản xuất.</p></main></body></html>',
            );
            return;
        }
        if (url === '/van-ban/paywalled-403') {
            res.writeHead(403, { 'Content-Type': 'text/plain' });
            res.end('Forbidden');
            return;
        }
        if (url === '/api/v1/learning/web-ingest' && req.method === 'POST') {
            assert.equal(req.headers['x-worker-token'], 'unit-test-token');
            const chunks: Buffer[] = [];
            for await (const c of req) chunks.push(Buffer.from(c));
            const payload = JSON.parse(Buffer.concat(chunks).toString('utf8')) as { documents: unknown[] };
            receivedBatches.push(payload);
            res.writeHead(200, { 'Content-Type': 'application/json' });
            res.end(
                JSON.stringify({
                    ok: true,
                    staged_count: payload.documents.length,
                    duplicate_count: 0,
                    blocked_allowlist_count: 0,
                    blocked_policy_count: 0,
                    noise_skipped_count: 0,
                }),
            );
            return;
        }
        res.writeHead(404);
        res.end('Not found');
    });

    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', () => resolve()));
    const addr = server.address();
    const port = typeof addr === 'object' && addr ? addr.port : 0;
    const tmpDir = await fs.mkdtemp(path.join(os.tmpdir(), 'iso-cw-test-'));

    try {
        const cfg = normalizeConfig({
            version: '1.0',
            enabled: true,
            defaults: { min_crawl_delay_secs: 1.0, max_requests_per_minute: 60 },
            sources: [
                {
                    id: 'fixture_sm',
                    name: 'Fixture Sitemap',
                    enabled: true,
                    mode: 'sitemap',
                    allowed_hostnames: ['127.0.0.1'],
                    seed_urls: [`http://127.0.0.1:${port}/sitemap.xml`],
                    target_bucket: 'kb_iso_standards',
                    knowledge_category: 'iso_requirement',
                    license_note: 'Local unit test fixture',
                    max_pages: 10,
                },
            ],
        });

        // Lượt 1: thu được đúng 1 doc hợp lệ; chặn 1 doc robots.txt; dừng 1 doc HTTP 403
        const run1 = await runAuthorizedCrawlerOnce({
            config: cfg,
            storageDir: tmpDir,
            apiBaseUrl: `http://127.0.0.1:${port}`,
            workerToken: 'unit-test-token',
            _allowLoopbackForTest: true,
            _testMinDelaySecs: 0,
        });
        assert.equal(run1.collectedCount, 1);
        assert.equal(run1.sourceStats[0].skippedRobots, 1);
        assert.equal(run1.sourceStats[0].skippedRestrictedHttp, 1);
        assert.equal(run1.submitSummary?.stagedCount, 1);
        assert.equal(receivedBatches.length, 1);

        // Xác nhận checkpoint đã lưu nguyên tử
        const cp = new RecoverableCheckpoint(tmpDir);
        await cp.load();
        assert.equal(cp.size, 1);

        // Lượt 2: trả HTTP 304 Not Modified -> không gửi trùng lên API!
        const run2 = await runAuthorizedCrawlerOnce({
            config: cfg,
            storageDir: tmpDir,
            apiBaseUrl: `http://127.0.0.1:${port}`,
            workerToken: 'unit-test-token',
            _allowLoopbackForTest: true,
            _testMinDelaySecs: 0,
        });
        assert.equal(run2.collectedCount, 0);
        assert.equal(run2.sourceStats[0].notModified304, 1);
        assert.equal(receivedBatches.length, 1);
    } finally {
        await new Promise<void>((resolve) => server.close(() => resolve()));
        await fs.rm(tmpDir, { recursive: true, force: true });
    }
});

test('Scrapy v2.20 upgrades: URL canonicalization (tracking strip + query sort), max_url_length & attachment ext', () => {
    const c1 = canonicalizeUrl(
        'HTTPS://Portal.Example.ORG:443/van-ban/a/?z=9&utm_source=fb&a=1&fbclid=abc&b=2&gclid=xyz#top',
    );
    const c2 = canonicalizeUrl('https://portal.example.org/van-ban/a?a=1&b=2&z=9');
    assert.equal(c1, 'https://portal.example.org/van-ban/a?a=1&b=2&z=9');
    assert.equal(c1, c2);
    // Khi tắt stripTracking thì vẫn giữ utm_* nhưng vẫn sort tham số
    assert.equal(
        canonicalizeUrl('https://portal.example.org/doc?utm_source=mail&id=5', { stripTracking: false }),
        'https://portal.example.org/doc?id=5&utm_source=mail',
    );
    const longUrl = `https://portal.example.org/van-ban/${'a'.repeat(400)}`;
    assert.equal(isSafePublicUrl(longUrl, { maxUrlLength: 256 }).ok, false);
    assert.equal(isSafePublicUrl(longUrl, { maxUrlLength: 1024 }).ok, true);
    assert.equal(getAttachmentExtension('https://portal.example.org/files/ND-08.PDF?v=2', ['.pdf', '.docx']), '.pdf');
    assert.equal(getAttachmentExtension('https://portal.example.org/files/run.exe', ['.pdf', '.docx']), null);
});

test('Scrapy v2.20 upgrades: asymmetric AutoThrottle, wall-clock deadlines, RAM budget, CloseSpider & RFC 9111 cache', () => {
    const th = new PerDomainThrottler(2.0, 30.0);
    // Server chậm (latency=10s) -> tăng ngay lên 10s
    const d1 = th.recordResponseLatency('slow.example.org', 10.0, {
        minDelaySecs: 2.0,
        maxDelaySecs: 30.0,
        targetConcurrency: 1.0,
        status: 200,
    });
    assert.equal(d1, 10.0);
    // Lỗi HTTP 500 dù trả nhanh (0.5s) -> KHÔNG giảm delay!
    const dErr = th.recordResponseLatency('slow.example.org', 0.5, {
        minDelaySecs: 2.0,
        maxDelaySecs: 30.0,
        targetConcurrency: 1.0,
        status: 500,
    });
    assert.equal(dErr, 10.0);
    // HTTP 200 nhanh (2.0s) -> giảm từ từ: (10 + 2) / 2 = 6.0s
    const d2 = th.recordResponseLatency('slow.example.org', 2.0, {
        minDelaySecs: 2.0,
        maxDelaySecs: 30.0,
        targetConcurrency: 1.0,
        status: 200,
    });
    assert.equal(d2, 6.0);

    // Wall-clock deadline export/import xuyên restart
    const now = Date.now();
    const exported = th.exportDeadlines(now);
    assert.equal(exported['slow.example.org'].adaptiveDelaySecs, 6);
    const th2 = new PerDomainThrottler(2.0, 30.0);
    th2.importDeadlines(exported, now);
    assert.equal(th2.getAdaptiveDelaySecs('slow.example.org'), 6);

    // ResponseMemoryBudget (RESPONSE_MAX_ACTIVE_SIZE)
    const mb = new ResponseMemoryBudget(2048);
    assert.equal(mb.tryReserve(1500), true);
    assert.equal(mb.tryReserve(600), false);
    mb.release(1000);
    assert.equal(mb.tryReserve(1200), true);
    mb.reset();
    assert.equal(mb.activeBytes, 0);

    // CloseSpiderGuard (4 cầu chì)
    const gItem = new CloseSpiderGuard({ maxRunSecs: 60, timeoutNoItemSecs: 30, maxErrorCount: 3, maxItems: 2, nowMs: 0 });
    assert.equal(gItem.shouldClose(1000), null);
    gItem.recordItem(1000);
    gItem.recordItem(2000);
    assert.equal(gItem.shouldClose(2500), 'item_count');

    const gErr = new CloseSpiderGuard({ maxRunSecs: 60, timeoutNoItemSecs: 30, maxErrorCount: 2, nowMs: 0 });
    gErr.recordError();
    gErr.recordError();
    assert.equal(gErr.shouldClose(1000), 'error_count');

    const gTime = new CloseSpiderGuard({ maxRunSecs: 10, timeoutNoItemSecs: 5, maxErrorCount: 5, nowMs: 0 });
    assert.equal(gTime.shouldClose(5000), 'timeout_no_item');
    gTime.recordItem(4000);
    gTime.recordItem(8000);
    assert.equal(gTime.shouldClose(10000), 'timeout');

    // RFC 9111 Cache-Control & Expires (giới hạn tối đa 7 ngày)
    const tBase = 1_700_000_000_000;
    assert.equal(parseHttpCacheExpiryMs('public, max-age=3600', null, tBase), tBase + 3600_000);
    assert.equal(parseHttpCacheExpiryMs('s-maxage=99999999', null, tBase), tBase + 7 * 86400 * 1000);
    assert.equal(parseHttpCacheExpiryMs('no-store, max-age=3600', null, tBase), 0);
    assert.equal(parseHttpCacheExpiryMs('no-cache', null, tBase), 0);
    const futureExp = new Date(tBase + 1800_000).toUTCString();
    assert.equal(parseHttpCacheExpiryMs(null, futureExp, tBase), tBase + 1800_000);
});

test('Scrapy v2.20 upgrades: gunzipWithLimit (valid & gzip bomb), XML bomb guard, JsonValidation & streaming abort', async () => {
    const sampleXml = `<?xml version="1.0"?><urlset><url><loc>https://portal.example.org/van-ban/1</loc><lastmod>2026-06-15</lastmod></url></urlset>`;
    const gz = new Uint8Array(gzipSync(Buffer.from(sampleXml, 'utf8')));
    assert.equal(isGzipBytes(gz), true);
    const plain = await gunzipWithLimit(gz, 16 * 1024);
    const sm = parseSitemapXml(decodeResponseBytes(plain, 'application/xml'));
    assert.equal(sm.entries.length, 1);
    assert.equal(sm.entries[0].lastmod, '2026-06-15');

    // Gzip bomb: 20 KB zeros nén siêu nhỏ nhưng bung vượt trần 2048 bytes -> DecompressionLimitError
    const bombGz = new Uint8Array(gzipSync(Buffer.alloc(20 * 1024, 0x41)));
    await assert.rejects(() => gunzipWithLimit(bombGz, 2048), DecompressionLimitError);

    // XML entity bomb / XXE
    assert.throws(
        () => assertSafeXml('<!DOCTYPE foo [<!ENTITY xxe "boom">]><urlset/>'),
        DecompressionLimitError,
    );

    // JsonValidationMiddleware: chặn HTML ngụy trang HTTP 200 & JSON hỏng
    assert.deepEqual(parseAndValidateJsonResponse('{"items":[1,2]}', 'application/json'), { items: [1, 2] });
    assert.throws(
        () => parseAndValidateJsonResponse('<!doctype html><html><body>502 Bad Gateway</body></html>', 'text/html'),
        JsonValidationError,
    );
    assert.throws(() => parseAndValidateJsonResponse('{broken-json', 'application/json'), JsonValidationError);

    // Streaming abort giữa dòng (không cần Content-Length)
    const bigStream = new ReadableStream<Uint8Array>({
        start(controller) {
            controller.enqueue(new Uint8Array(1024));
            controller.enqueue(new Uint8Array(1024));
            controller.enqueue(new Uint8Array(1024));
            controller.close();
        },
    });
    const fakeRes = new Response(bigStream, { status: 200 });
    await assert.rejects(
        () => readResponseBytesWithLimit(fakeRes, 'https://portal.example.org/big', 1500),
        ResponseSizeLimitError,
    );
});

test('E2E v1.1: robots auto-discover .xml.gz, <lastmod> & RFC 9111 cache skip, max_depth, attachment upload & healthWarnings', async () => {
    const uploadedAttachments: { filename: string; url: string; sourceId: string }[] = [];
    const uploadedDocs: unknown[] = [];
    let port = 0;

    const server = http.createServer(async (req, res) => {
        const u = req.url || '/';
        if (u === '/robots.txt') {
            res.writeHead(200, { 'Content-Type': 'text/plain' });
            res.end(`User-agent: *\nAllow: /\nSitemap: http://127.0.0.1:${port}/sitemap.xml.gz\n`);
            return;
        }
        if (u === '/sitemap.xml.gz') {
            const xml = `<?xml version="1.0"?><urlset>
              <url><loc>http://127.0.0.1:${port}/van-ban/root-doc?utm_source=zalo&amp;b=2&amp;a=1</loc><lastmod>2026-06-01</lastmod></url>
              <url><loc>http://127.0.0.1:${port}/van-ban/cached-doc</loc></url>
            </urlset>`;
            res.writeHead(200, { 'Content-Type': 'application/gzip' });
            res.end(gzipSync(Buffer.from(xml, 'utf8')));
            return;
        }
        if (u === '/van-ban/root-doc?a=1&b=2') {
            res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
            res.end(
                `<html><body><main>
                  <h1>Nghị định hướng dẫn đánh giá sự phù hợp 2026</h1>
                  <p>Nội dung đầy đủ hướng dẫn chứng nhận hợp quy phương thức 5 và kiểm soát quá trình sản xuất chuẩn TCVN 6909:2001.</p>
                  <a href="/files/huong_dan_100%25_iso.txt">Tải phụ lục TXT</a>
                  <a href="/van-ban/depth-1">Trang cấp 1</a>
                </main></body></html>`,
            );
            return;
        }
        if (u === '/van-ban/cached-doc') {
            res.writeHead(200, {
                'Content-Type': 'text/html; charset=utf-8',
                'Cache-Control': 'public, max-age=3600',
            });
            res.end(
                '<html><body><main><h1>Tài liệu có Cache-Control</h1><p>Văn bản ổn định có chính sách bộ nhớ đệm RFC 9111 trong 1 giờ để giảm tải máy chủ nguồn.</p></main></body></html>',
            );
            return;
        }
        if (u === '/files/huong_dan_100%25_iso.txt') {
            res.writeHead(200, { 'Content-Type': 'text/plain; charset=utf-8' });
            res.end('Phụ lục đính kèm chi tiết yêu cầu kiểm soát hồ sơ và thiết bị đo lường ISO 9001:2026.');
            return;
        }
        if (u === '/van-ban/depth-1') {
            res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
            res.end(
                '<html><body><main><h1>Trang cấp 1</h1><p>Nội dung trang cấp 1 hợp lệ chứa liên kết tới trang cấp 2 vượt max_depth=1.</p><a href="/van-ban/depth-2">Cấp 2</a></main></body></html>',
            );
            return;
        }
        if (u === '/van-ban/depth-2') {
            res.writeHead(200, { 'Content-Type': 'text/html; charset=utf-8' });
            res.end('<html><body><main><h1>Cấp 2 phải bị bỏ qua</h1><p>Nội dung vượt max_depth không được phép tải xuống.</p></main></body></html>');
            return;
        }
        if (u === '/api/v1/learning/web-ingest' && req.method === 'POST') {
            const chunks: Buffer[] = [];
            for await (const c of req) chunks.push(Buffer.from(c));
            const payload = JSON.parse(Buffer.concat(chunks).toString('utf8')) as { documents: unknown[] };
            uploadedDocs.push(...payload.documents);
            res.writeHead(200, { 'Content-Type': 'application/json' });
            res.end(JSON.stringify({ ok: true, staged_count: payload.documents.length, duplicate_count: 0 }));
            return;
        }
        if (u === '/api/v1/learning/web-ingest-file' && req.method === 'POST') {
            const chunks: Buffer[] = [];
            for await (const c of req) chunks.push(Buffer.from(c));
            const raw = Buffer.concat(chunks).toString('utf8');
            const fnM = /filename="([^"]+)"/.exec(raw);
            const urlM = /name="url"\r\n\r\n([^\r\n]+)/.exec(raw);
            const sidM = /name="source_id"\r\n\r\n([^\r\n]+)/.exec(raw);
            uploadedAttachments.push({
                filename: fnM?.[1] || '',
                url: urlM?.[1] || '',
                sourceId: sidM?.[1] || '',
            });
            res.writeHead(200, { 'Content-Type': 'application/json' });
            res.end(JSON.stringify({ ok: true, status: 'staged', candidate_id: 'WEB-ATT-01' }));
            return;
        }
        res.writeHead(404);
        res.end('Not found');
    });

    await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', () => resolve()));
    const addr = server.address();
    port = typeof addr === 'object' && addr ? addr.port : 0;
    const tmpDir = await fs.mkdtemp(path.join(os.tmpdir(), 'iso-cw-v11-'));

    try {
        // 1) Sitemap auto-discover qua /robots.txt -> .xml.gz + tải tệp đính kèm .txt (ngoài include_patterns /van-ban/)
        const cfgSm = normalizeConfig({
            version: '1.1',
            enabled: true,
            defaults: { min_crawl_delay_secs: 1.0, respect_http_cache: true, strip_tracking_params: true },
            sources: [
                {
                    id: 'v11_sm',
                    name: 'V1.1 Gzip Sitemap',
                    enabled: true,
                    mode: 'sitemap',
                    allowed_hostnames: ['127.0.0.1'],
                    seed_urls: [`http://127.0.0.1:${port}/robots.txt`],
                    include_patterns: ['/van-ban/'],
                    collect_attachments: true,
                    allowed_attachment_exts: ['.txt', '.pdf', '.docx'],
                    max_depth: 1,
                    max_pages: 10,
                    min_items_expected: 5, // cố tình > 3 để kích hoạt Health Contract warning
                },
            ],
        });

        const r1 = await runAuthorizedCrawlerOnce({
            config: cfgSm,
            storageDir: tmpDir,
            apiBaseUrl: `http://127.0.0.1:${port}`,
            _allowLoopbackForTest: true,
            _testMinDelaySecs: 0,
        });
        assert.equal(r1.collectedCount, 2);
        assert.equal(r1.attachmentsCollectedCount, 1);
        assert.equal(uploadedDocs.length, 2);
        assert.equal(uploadedAttachments.length, 1);
        assert.equal(uploadedAttachments[0].sourceId, 'v11_sm');
        assert.match(uploadedAttachments[0].url, /huong_dan_100%25_iso\.txt$/);
        assert.ok(r1.healthWarnings.some((w) => w.includes('[CONTRACT]')));

        // 2) Lượt 2: root-doc bị bỏ qua nhờ `<lastmod>`, cached-doc bị bỏ qua nhờ RFC 9111 `max-age=3600` (0 HTTP fetch trang!)
        const r2 = await runAuthorizedCrawlerOnce({
            config: cfgSm,
            storageDir: tmpDir,
            apiBaseUrl: `http://127.0.0.1:${port}`,
            _allowLoopbackForTest: true,
            _testMinDelaySecs: 0,
        });
        assert.equal(r2.sourceStats[0].skippedLastmodOld, 1);
        assert.equal(r2.sourceStats[0].skippedCacheFresh, 1);
        assert.equal(r2.sourceStats[0].fetched, 0);
        // Khi có bản cache/lastmod skip, KHÔNG báo động giả đổi layout!
        assert.equal(r2.healthWarnings.length, 0);

        // 3) Kiểm chứng max_depth=1 trong chế độ http_cheerio (bỏ qua depth-2)
        const tmpDir2 = await fs.mkdtemp(path.join(os.tmpdir(), 'iso-cw-depth-'));
        try {
            const cfgDepth = normalizeConfig({
                version: '1.1',
                enabled: true,
                sources: [
                    {
                        id: 'v11_depth',
                        name: 'Depth Guard',
                        enabled: true,
                        mode: 'http_cheerio',
                        allowed_hostnames: ['127.0.0.1'],
                        seed_urls: [`http://127.0.0.1:${port}/van-ban/root-doc?a=1&b=2`],
                        include_patterns: ['/van-ban/'],
                        max_depth: 1,
                        max_pages: 10,
                    },
                ],
            });
            const rd = await runAuthorizedCrawlerOnce({
                config: cfgDepth,
                storageDir: tmpDir2,
                apiBaseUrl: `http://127.0.0.1:${port}`,
                dryRun: true,
                _allowLoopbackForTest: true,
                _testMinDelaySecs: 0,
            });
            assert.equal(rd.collectedCount, 2); // root (depth 0) + depth-1 (depth 1)
            assert.ok(rd.sourceStats[0].skippedDepth >= 1); // depth-2 bị chặn
        } finally {
            await fs.rm(tmpDir2, { recursive: true, force: true });
        }
    } finally {
        await new Promise<void>((resolve) => server.close(() => resolve()));
        await fs.rm(tmpDir, { recursive: true, force: true });
    }
});
