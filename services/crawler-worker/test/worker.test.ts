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
import {
    canonicalizeUrl,
    isRestrictedHttpStatus,
    isSafePublicUrl,
    isUrlAllowedForSource,
    loadAllowlistFromFile,
    normalizeConfig,
    normalizeHostname,
    parseSimpleYaml,
} from '../src/policy.ts';
import { parseRobotsTxt } from '../src/robots.ts';
import { PerDomainThrottler, TwoGenerationDedupCache } from '../src/dedup-and-throttle.ts';
import {
    decodeResponseBytes,
    extractHtmlDocument,
    parseRssOrAtomXml,
    parseSitemapXml,
} from '../src/extract.ts';
import { RecoverableCheckpoint } from '../src/bridge-client.ts';
import { runAuthorizedCrawlerOnce } from '../src/engine.ts';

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
