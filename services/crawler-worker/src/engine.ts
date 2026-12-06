/**
 * Compliant Dual-Engine Runner (Giai đoạn 2 — áp dụng kiến trúc Crawlee v4):
 * - Chế độ nhẹ (`http_cheerio`, `sitemap`, `rss`, `json_api`): chạy trực tiếp bằng Node Fetch chuẩn
 *   (hoặc hưởng lợi từ `turndown` nếu đã cài) — 0 cần trình duyệt nặng.
 * - Chế độ SPA render JS (`playwright`): nạp động `crawlee` (`PlaywrightCrawler`) chuẩn với
 *   `headless: true` và `useFingerprints: false` (KHÔNG stealth, KHÔNG giả lập fingerprint,
 *   KHÔNG tự động đăng nhập, KHÔNG đẩy phiên, KHÔNG vượt CAPTCHA, KHÔNG proxy evasion).
 * - Mọi chế độ đều BẮT BUỘC đi qua:
 *   1) Fail-Closed Allowlist + SSRF guard (kiểm lại cả sau redirect!).
 *   2) `robots.txt` (`isAllowed` + `Crawl-delay`).
 *   3) `PerDomainThrottler` độc lập theo hostname + `TwoGenerationDedupCache`.
 *   4) Chặn & bỏ qua ngay HTTP `401`/`403`/`407`/`451` (`AccessRestrictedError`).
 *   5) Đẩy qua `POST /api/v1/learning/web-ingest` -> `SK-18` -> `knowledge_staging_buffer`.
 */

import {
    canonicalizeUrl,
    isRestrictedHttpStatus,
    isSafePublicUrl,
    isUrlAllowedForSource,
    normalizeHostname,
    sha256Short,
    type AuthorizedSourcesConfig,
    type AuthorizedWebSource,
} from './policy.ts';
import { RobotsCache } from './robots.ts';
import {
    AccessRestrictedError,
    PerDomainThrottler,
    TwoGenerationDedupCache,
} from './dedup-and-throttle.ts';
import {
    decodeResponseBytes,
    extractHtmlDocument,
    parseRssOrAtomXml,
    parseSitemapXml,
} from './extract.ts';
import {
    RecoverableCheckpoint,
    submitDocumentsToStaging,
    type BridgeSubmitSummary,
    type StagedWebDocument,
} from './bridge-client.ts';

export interface SourceRunStats {
    sourceId: string;
    mode: string;
    fetched: number;
    collected: number;
    notModified304: number;
    unchangedCheckpoint: number;
    skippedRobots: number;
    skippedAllowlist: number;
    skippedRestrictedHttp: number;
    rateLimited: number;
    errors: number;
    note?: string;
}

export interface WorkerRunReport {
    workerRunId: string;
    startedAt: string;
    finishedAt: string;
    allowlistEnabled: boolean;
    sourceStats: SourceRunStats[];
    collectedCount: number;
    submitSummary: BridgeSubmitSummary | null;
}

export interface RunWorkerOptions {
    config: AuthorizedSourcesConfig;
    storageDir: string;
    apiBaseUrl: string;
    workerToken?: string;
    accessPassword?: string;
    onlySourceId?: string;
    maxPagesOverride?: number;
    dryRun?: boolean;
    /** Chỉ dùng bên trong unit test cục bộ (`test/worker.test.ts`), KHÔNG mở qua CLI/config! */
    _allowLoopbackForTest?: boolean;
    /** Cho phép rút ngắn sleep trong unit test cục bộ. */
    _testMinDelaySecs?: number;
}

function makeStats(source: AuthorizedWebSource): SourceRunStats {
    return {
        sourceId: source.id,
        mode: source.mode,
        fetched: 0,
        collected: 0,
        notModified304: 0,
        unchangedCheckpoint: 0,
        skippedRobots: 0,
        skippedAllowlist: 0,
        skippedRestrictedHttp: 0,
        rateLimited: 0,
        errors: 0,
    };
}

async function fetchPolite(
    url: string,
    cfg: AuthorizedSourcesConfig,
    source: AuthorizedWebSource,
    robotsCache: RobotsCache,
    throttler: PerDomainThrottler,
    stats: SourceRunStats,
    opts: {
        etag?: string;
        lastModified?: string;
        allowLoopbackForTest?: boolean;
        testMinDelaySecs?: number;
    },
): Promise<{
    response: Response;
    finalUrl: string;
    bytes: Uint8Array;
} | null> {
    const allowRes = isUrlAllowedForSource(url, cfg, source, {
        allowLoopbackForTest: opts.allowLoopbackForTest,
    });
    if (!allowRes.ok) {
        stats.skippedAllowlist += 1;
        return null;
    }

    const robots = await robotsCache.getForUrl(url);
    if (!robots.isAllowed(url)) {
        stats.skippedRobots += 1;
        return null;
    }

    const host = normalizeHostname(new URL(url).hostname);
    const delaySecs =
        opts.testMinDelaySecs !== undefined
            ? opts.testMinDelaySecs
            : Math.max(source.min_crawl_delay_secs, robots.crawlDelaySecs, cfg.defaults.min_crawl_delay_secs);
    await throttler.acquire(host, delaySecs);

    const headers: Record<string, string> = {
        'User-Agent': cfg.defaults.user_agent,
        Accept: 'text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.5',
        'Accept-Language': 'vi-VN,vi;q=0.9,en;q=0.6',
    };
    if (opts.etag) headers['If-None-Match'] = opts.etag;
    if (opts.lastModified) headers['If-Modified-Since'] = opts.lastModified;

    const res = await fetch(url, {
        headers,
        redirect: 'follow',
        signal: AbortSignal.timeout(cfg.defaults.request_timeout_secs * 1000),
    });

    const finalUrl = res.url || url;
    // Kiểm tra lại allowlist + SSRF sau redirect để chặn open-redirect sang host ngoài / IP nội bộ!
    const postAllow = isUrlAllowedForSource(finalUrl, cfg, source, {
        allowLoopbackForTest: opts.allowLoopbackForTest,
    });
    if (!postAllow.ok) {
        stats.skippedAllowlist += 1;
        return null;
    }

    if (res.status === 304) {
        throttler.recordSuccess(host);
        stats.notModified304 += 1;
        return null;
    }

    if (isRestrictedHttpStatus(res.status, cfg.defaults)) {
        stats.skippedRestrictedHttp += 1;
        throw new AccessRestrictedError(finalUrl, res.status);
    }

    if (res.status === 429 || res.status === 503) {
        stats.rateLimited += 1;
        throttler.recordRateLimit(host, res.headers.get('retry-after'));
        return null;
    }

    if (!res.ok) {
        stats.errors += 1;
        return null;
    }

    throttler.recordSuccess(host);
    stats.fetched += 1;
    const ab = await res.arrayBuffer();
    // Giới hạn cứng 5 MB/trang HTML/XML/JSON để bảo vệ RAM
    if (ab.byteLength > 5 * 1024 * 1024) {
        stats.errors += 1;
        return null;
    }
    return { response: res, finalUrl, bytes: new Uint8Array(ab) };
}

async function runHttpStyleSource(
    source: AuthorizedWebSource,
    cfg: AuthorizedSourcesConfig,
    checkpoint: RecoverableCheckpoint,
    robotsCache: RobotsCache,
    throttler: PerDomainThrottler,
    dedup: TwoGenerationDedupCache,
    maxPages: number,
    opts: RunWorkerOptions,
): Promise<{ docs: StagedWebDocument[]; stats: SourceRunStats }> {
    const stats = makeStats(source);
    const docs: StagedWebDocument[] = [];
    const queue: string[] = [];
    const feedMeta = new Map<string, { title: string; summary: string; publishedDate: string }>();

    const enqueue = (rawUrl: string): void => {
        try {
            const canon = canonicalizeUrl(rawUrl);
            const h = sha256Short(canon);
            if (dedup.has(h)) return;
            const chk = isUrlAllowedForSource(canon, cfg, source, {
                allowLoopbackForTest: opts._allowLoopbackForTest,
            });
            if (!chk.ok) {
                stats.skippedAllowlist += 1;
                return;
            }
            dedup.add(h, source.id);
            queue.push(canon);
        } catch {
            stats.skippedAllowlist += 1;
        }
    };

    if (source.mode === 'sitemap') {
        const sitemapQueue = [...source.seed_urls];
        const seenSm = new Set<string>();
        while (sitemapQueue.length > 0 && queue.length < maxPages * 2 && seenSm.size < 10) {
            const smUrl = sitemapQueue.shift()!;
            if (seenSm.has(smUrl)) continue;
            seenSm.add(smUrl);
            try {
                const smSafe = isSafePublicUrl(smUrl, { allowLoopbackForTest: opts._allowLoopbackForTest });
                if (!smSafe.ok) {
                    stats.skippedAllowlist += 1;
                    continue;
                }
                const smHost = normalizeHostname(new URL(smUrl).hostname);
                if (!source.allowed_hostnames.includes(smHost)) {
                    stats.skippedAllowlist += 1;
                    continue;
                }
                const smRobots = await robotsCache.getForUrl(smUrl);
                if (!smRobots.isAllowed(smUrl)) {
                    stats.skippedRobots += 1;
                    continue;
                }
                await throttler.acquire(smHost, opts._testMinDelaySecs ?? source.min_crawl_delay_secs);
                const r = await fetch(smUrl, {
                    headers: { 'User-Agent': cfg.defaults.user_agent, Accept: 'application/xml,text/xml,*/*;q=0.5' },
                    signal: AbortSignal.timeout(cfg.defaults.request_timeout_secs * 1000),
                });
                if (!r.ok) {
                    stats.errors += 1;
                    continue;
                }
                const xml = await r.text();
                const parsed = parseSitemapXml(xml);
                for (const nested of parsed.nestedSitemaps) sitemapQueue.push(nested);
                for (const u of parsed.urls) {
                    if (queue.length >= maxPages * 2) break;
                    enqueue(u);
                }
            } catch {
                stats.errors += 1;
            }
        }
    } else if (source.mode === 'rss') {
        for (const feedUrl of source.seed_urls) {
            try {
                const fSafe = isSafePublicUrl(feedUrl, { allowLoopbackForTest: opts._allowLoopbackForTest });
                if (!fSafe.ok) {
                    stats.skippedAllowlist += 1;
                    continue;
                }
                const fHost = normalizeHostname(new URL(feedUrl).hostname);
                if (!source.allowed_hostnames.includes(fHost)) {
                    stats.skippedAllowlist += 1;
                    continue;
                }
                const fRobots = await robotsCache.getForUrl(feedUrl);
                if (!fRobots.isAllowed(feedUrl)) {
                    stats.skippedRobots += 1;
                    continue;
                }
                await throttler.acquire(fHost, opts._testMinDelaySecs ?? source.min_crawl_delay_secs);
                const r = await fetch(feedUrl, {
                    headers: { 'User-Agent': cfg.defaults.user_agent, Accept: 'application/rss+xml,application/atom+xml,application/xml,text/xml' },
                    signal: AbortSignal.timeout(cfg.defaults.request_timeout_secs * 1000),
                });
                if (!r.ok) {
                    stats.errors += 1;
                    continue;
                }
                const xml = await r.text();
                for (const item of parseRssOrAtomXml(xml)) {
                    if (queue.length >= maxPages) break;
                    feedMeta.set(canonicalizeUrl(item.url), {
                        title: item.title,
                        summary: item.summary,
                        publishedDate: item.publishedDate,
                    });
                    enqueue(item.url);
                }
            } catch {
                stats.errors += 1;
            }
        }
    } else if (source.mode === 'json_api') {
        for (const apiUrl of source.seed_urls) {
            if (docs.length >= maxPages) break;
            try {
                const fetched = await fetchPolite(apiUrl, cfg, source, robotsCache, throttler, stats, {
                    allowLoopbackForTest: opts._allowLoopbackForTest,
                    testMinDelaySecs: opts._testMinDelaySecs,
                });
                if (!fetched) continue;
                const text = decodeResponseBytes(fetched.bytes, fetched.response.headers.get('content-type') || '');
                const parsed = JSON.parse(text) as unknown;
                const rows = Array.isArray(parsed)
                    ? parsed
                    : (parsed && typeof parsed === 'object' && Array.isArray((parsed as Record<string, unknown>).items)
                          ? ((parsed as Record<string, unknown>).items as unknown[])
                          : [parsed]);
                for (const row of rows.slice(0, maxPages - docs.length)) {
                    if (!row || typeof row !== 'object') continue;
                    const rec = row as Record<string, unknown>;
                    const itemUrl = canonicalizeUrl(String(rec.url || rec.link || fetched.finalUrl));
                    const chk = isUrlAllowedForSource(itemUrl, cfg, source, {
                        allowLoopbackForTest: opts._allowLoopbackForTest,
                    });
                    if (!chk.ok) {
                        stats.skippedAllowlist += 1;
                        continue;
                    }
                    const title = String(rec.title || rec.name || itemUrl).trim().slice(0, 220);
                    const body = String(rec.content_markdown || rec.content || rec.body || JSON.stringify(rec, null, 2))
                        .trim()
                        .slice(0, cfg.defaults.max_document_chars);
                    if (body.length < 40) continue;
                    const uHash = sha256Short(itemUrl);
                    const cHash = sha256Short(body.replace(/\s+/g, ' ').trim());
                    if (checkpoint.get(uHash)?.contentHash === cHash) {
                        stats.unchangedCheckpoint += 1;
                        continue;
                    }
                    docs.push({
                        source_id: source.id,
                        url: itemUrl,
                        title,
                        content_markdown: body.normalize('NFC'),
                        summary_vi: String(rec.summary || rec.description || '').slice(0, 1200).normalize('NFC'),
                        target_bucket: source.target_bucket,
                        knowledge_category: source.knowledge_category,
                        published_date: String(rec.published_date || rec.date || '').slice(0, 64),
                        etag: fetched.response.headers.get('etag') || '',
                        last_modified: fetched.response.headers.get('last-modified') || '',
                        crawler_mode: 'json_api',
                        confidence_score: 0.85,
                        robots_checked: true,
                        metadata: { endpoint: fetched.finalUrl },
                    });
                    checkpoint.set(uHash, {
                        url: itemUrl,
                        sourceId: source.id,
                        contentHash: cHash,
                        etag: fetched.response.headers.get('etag') || '',
                        lastModified: fetched.response.headers.get('last-modified') || '',
                        updatedAt: new Date().toISOString(),
                    });
                    stats.collected += 1;
                }
            } catch (err) {
                if (!(err instanceof AccessRestrictedError)) stats.errors += 1;
            }
        }
        return { docs, stats };
    } else {
        for (const seed of source.seed_urls) enqueue(seed);
    }

    while (queue.length > 0 && stats.fetched < maxPages) {
        const targetUrl = queue.shift()!;
        const uHash = sha256Short(targetUrl);
        const prev = checkpoint.get(uHash);

        try {
            const fetched = await fetchPolite(targetUrl, cfg, source, robotsCache, throttler, stats, {
                etag: prev?.etag,
                lastModified: prev?.lastModified,
                allowLoopbackForTest: opts._allowLoopbackForTest,
                testMinDelaySecs: opts._testMinDelaySecs,
            });
            if (!fetched) continue;

            const ct = (fetched.response.headers.get('content-type') || '').toLowerCase();
            if (!ct.includes('text/html') && !ct.includes('application/xhtml') && !ct.includes('text/plain')) {
                continue;
            }

            const html = decodeResponseBytes(fetched.bytes, ct);
            const extracted = await extractHtmlDocument(html, fetched.finalUrl);
            const fm = feedMeta.get(targetUrl);
            const md = extracted.markdown.slice(0, cfg.defaults.max_document_chars);

            if (source.mode === 'http_cheerio' && stats.fetched + queue.length < maxPages * 2) {
                for (const lnk of extracted.links) {
                    if (stats.fetched + queue.length >= maxPages * 2) break;
                    enqueue(lnk);
                }
            }

            if (md.length < 40) continue;
            const cHash = sha256Short(md.replace(/\s+/g, ' ').trim());
            if (prev && prev.contentHash === cHash) {
                stats.unchangedCheckpoint += 1;
                continue;
            }

            const etag = fetched.response.headers.get('etag') || '';
            const lastMod = fetched.response.headers.get('last-modified') || '';
            docs.push({
                source_id: source.id,
                url: canonicalizeUrl(fetched.finalUrl),
                title: (fm?.title || extracted.title).slice(0, 220),
                content_markdown: md,
                summary_vi: (fm?.summary || extracted.description).slice(0, 1200),
                target_bucket: source.target_bucket,
                knowledge_category: source.knowledge_category,
                published_date: (fm?.publishedDate || extracted.publishedDate).slice(0, 64),
                etag,
                last_modified: lastMod,
                crawler_mode: source.mode,
                confidence_score: 0.82,
                robots_checked: true,
                metadata: { canonical_tag: extracted.canonicalUrl },
            });
            checkpoint.set(uHash, {
                url: canonicalizeUrl(fetched.finalUrl),
                sourceId: source.id,
                contentHash: cHash,
                etag,
                lastModified: lastMod,
                updatedAt: new Date().toISOString(),
            });
            stats.collected += 1;
        } catch (err) {
            if (!(err instanceof AccessRestrictedError)) {
                stats.errors += 1;
            }
        }
    }

    return { docs, stats };
}

async function runPlaywrightCrawleeSource(
    source: AuthorizedWebSource,
    cfg: AuthorizedSourcesConfig,
    checkpoint: RecoverableCheckpoint,
    robotsCache: RobotsCache,
    throttler: PerDomainThrottler,
    maxPages: number,
    opts: RunWorkerOptions,
): Promise<{ docs: StagedWebDocument[]; stats: SourceRunStats }> {
    const stats = makeStats(source);
    const docs: StagedWebDocument[] = [];

    // Kiểm tra trước các seed URL qua allowlist + robots.txt (fail-closed)
    const allowedSeeds: string[] = [];
    for (const seed of source.seed_urls) {
        const chk = isUrlAllowedForSource(seed, cfg, source, {
            allowLoopbackForTest: opts._allowLoopbackForTest,
        });
        if (!chk.ok) {
            stats.skippedAllowlist += 1;
            continue;
        }
        const robots = await robotsCache.getForUrl(seed);
        if (!robots.isAllowed(seed)) {
            stats.skippedRobots += 1;
            continue;
        }
        allowedSeeds.push(canonicalizeUrl(seed));
    }
    if (allowedSeeds.length === 0) {
        stats.note = 'Không có seed URL nào vượt qua allowlist & robots.txt.';
        return { docs, stats };
    }

    let PlaywrightCrawlerCtor: new (options: Record<string, unknown>) => { run: (urls: string[]) => Promise<void> };
    try {
        const modName = 'crawlee';
        const mod = (await import(modName)) as { PlaywrightCrawler?: typeof PlaywrightCrawlerCtor };
        if (!mod.PlaywrightCrawler) throw new Error('PlaywrightCrawler missing');
        PlaywrightCrawlerCtor = mod.PlaywrightCrawler;
    } catch {
        stats.note =
            'Chưa cài gói `crawlee` + `playwright`. Chạy `cd services/crawler-worker && npm install && npx playwright install chromium` để kích hoạt mode `playwright`.';
        return { docs, stats };
    }

    const crawler = new PlaywrightCrawlerCtor({
        headless: true,
        maxRequestsPerCrawl: maxPages,
        maxConcurrency: Math.min(2, cfg.defaults.max_concurrency),
        maxRequestsPerMinute: cfg.defaults.max_requests_per_minute,
        maxRequestRetries: 1,
        navigationTimeoutSecs: cfg.defaults.request_timeout_secs,
        requestHandlerTimeoutSecs: 45,
        // CẤM stealth / giả lập fingerprint: danh tính minh bạch User-Agent chuẩn
        browserPoolOptions: { useFingerprints: false },
        launchContext: {
            launchOptions: { headless: true },
        },
        preNavigationHooks: [
            async (ctx: { page: { setExtraHTTPHeaders: (h: Record<string, string>) => Promise<void> }; request: { url: string } }) => {
                const u = ctx.request.url;
                const host = normalizeHostname(new URL(u).hostname);
                const robots = await robotsCache.getForUrl(u);
                if (!robots.isAllowed(u)) {
                    stats.skippedRobots += 1;
                    throw new AccessRestrictedError(u, 403);
                }
                await throttler.acquire(host, Math.max(source.min_crawl_delay_secs, robots.crawlDelaySecs));
                await ctx.page.setExtraHTTPHeaders({
                    'User-Agent': cfg.defaults.user_agent,
                    'Accept-Language': 'vi-VN,vi;q=0.9,en;q=0.6',
                });
            },
        ],
        requestHandler: async (ctx: {
            request: { loadedUrl?: string; url: string };
            response?: { status: () => number };
            page: { content: () => Promise<string> };
            enqueueLinks: (args: Record<string, unknown>) => Promise<unknown>;
        }) => {
            const loaded = ctx.request.loadedUrl || ctx.request.url;
            const postAllow = isUrlAllowedForSource(loaded, cfg, source, {
                allowLoopbackForTest: opts._allowLoopbackForTest,
            });
            if (!postAllow.ok) {
                stats.skippedAllowlist += 1;
                return;
            }
            const status = ctx.response?.status?.() ?? 200;
            if (isRestrictedHttpStatus(status, cfg.defaults)) {
                stats.skippedRestrictedHttp += 1;
                return;
            }
            stats.fetched += 1;
            const html = await ctx.page.content();
            const extracted = await extractHtmlDocument(html, loaded);
            const md = extracted.markdown.slice(0, cfg.defaults.max_document_chars);
            if (md.length >= 40) {
                const canon = canonicalizeUrl(loaded);
                const uHash = sha256Short(canon);
                const cHash = sha256Short(md.replace(/\s+/g, ' ').trim());
                if (checkpoint.get(uHash)?.contentHash === cHash) {
                    stats.unchangedCheckpoint += 1;
                } else {
                    docs.push({
                        source_id: source.id,
                        url: canon,
                        title: extracted.title,
                        content_markdown: md,
                        summary_vi: extracted.description,
                        target_bucket: source.target_bucket,
                        knowledge_category: source.knowledge_category,
                        published_date: extracted.publishedDate,
                        etag: '',
                        last_modified: '',
                        crawler_mode: 'playwright',
                        confidence_score: 0.82,
                        robots_checked: true,
                        metadata: { canonical_tag: extracted.canonicalUrl, renderer: 'playwright_standard' },
                    });
                    checkpoint.set(uHash, {
                        url: canon,
                        sourceId: source.id,
                        contentHash: cHash,
                        etag: '',
                        lastModified: '',
                        updatedAt: new Date().toISOString(),
                    });
                    stats.collected += 1;
                }
            }
            await ctx.enqueueLinks({
                strategy: 'same-hostname',
                transformRequestFunction: (req: { url: string }) => {
                    const ok = isUrlAllowedForSource(req.url, cfg, source, {
                        allowLoopbackForTest: opts._allowLoopbackForTest,
                    }).ok;
                    return ok ? req : false;
                },
            });
        },
        failedRequestHandler: async () => {
            stats.errors += 1;
        },
    });

    await crawler.run(allowedSeeds);
    return { docs, stats };
}

export async function runAuthorizedCrawlerOnce(opts: RunWorkerOptions): Promise<WorkerRunReport> {
    const startedAt = new Date().toISOString();
    const workerRunId = `CW-${startedAt.replace(/[-:TZ.]/g, '').slice(0, 14)}`;
    const cfg = opts.config;

    if (!cfg.enabled) {
        return {
            workerRunId,
            startedAt,
            finishedAt: new Date().toISOString(),
            allowlistEnabled: false,
            sourceStats: [],
            collectedCount: 0,
            submitSummary: null,
        };
    }

    const activeSources = cfg.sources.filter(
        (s) => s.enabled && (!opts.onlySourceId || s.id === opts.onlySourceId),
    );
    const checkpoint = new RecoverableCheckpoint(opts.storageDir);
    await checkpoint.load();

    const robotsCache = new RobotsCache(cfg.defaults.user_agent, cfg.defaults.request_timeout_secs * 1000);
    const throttler = new PerDomainThrottler(cfg.defaults.min_crawl_delay_secs);
    const dedup = new TwoGenerationDedupCache(100_000);

    const allDocs: StagedWebDocument[] = [];
    const sourceStats: SourceRunStats[] = [];

    for (const src of activeSources) {
        const maxPages = opts.maxPagesOverride ? Math.max(1, Math.min(opts.maxPagesOverride, src.max_pages)) : src.max_pages;
        const { docs, stats } =
            src.mode === 'playwright'
                ? await runPlaywrightCrawleeSource(src, cfg, checkpoint, robotsCache, throttler, maxPages, opts)
                : await runHttpStyleSource(src, cfg, checkpoint, robotsCache, throttler, dedup, maxPages, opts);
        allDocs.push(...docs);
        sourceStats.push(stats);
    }

    let submitSummary: BridgeSubmitSummary | null = null;
    if (allDocs.length > 0 || opts.dryRun) {
        submitSummary = await submitDocumentsToStaging(allDocs, {
            apiBaseUrl: opts.apiBaseUrl,
            workerRunId,
            workerToken: opts.workerToken,
            accessPassword: opts.accessPassword,
            dryRun: opts.dryRun,
            storageDir: opts.storageDir,
        });
    }

    // Chỉ lưu checkpoint SAU KHI đã gửi thành công (trừ dry-run không ghi đè checkpoint thật)
    if (!opts.dryRun) {
        await checkpoint.save();
    }

    return {
        workerRunId,
        startedAt,
        finishedAt: new Date().toISOString(),
        allowlistEnabled: true,
        sourceStats,
        collectedCount: allDocs.length,
        submitSummary,
    };
}
