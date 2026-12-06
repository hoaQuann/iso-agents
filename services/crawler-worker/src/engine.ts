/**
 * Compliant Dual-Engine Runner v1.1 (kết hợp Crawlee v4.0.0 + 12 kỹ thuật lõi Scrapy v2.20.0):
 * - Streaming abort theo `Content-Length` & đếm byte chunk-by-chunk (`headers_received`/`bytes_received`).
 * - Trần RAM tổng `ResponseMemoryBudget` (`RESPONSE_MAX_ACTIVE_SIZE`, CVE-2017-14158).
 * - `AutoThrottle` bất đối xứng theo độ trễ server đích + wall-clock `_delay_deadline` bền qua restart.
 * - 4 cầu chì ngắt mạch `CloseSpiderGuard` (`timeout`, `timeout_no_item`, `error_count`, `item_count`).
 * - Sitemap `.xml.gz` (chống gzip bomb) + lọc `<lastmod>` + auto-discover từ `robots.txt` + chống XML bomb.
 * - `max_depth` (BFS/DFS) + `max_url_length` chống spider trap.
 * - Chuẩn hóa/sắp xếp query string & loại `utm_*` + RFC 9111 `Cache-Control`/`Expires`.
 * - Tùy chọn tải tệp đính kèm `.pdf`/`.docx`/`.xlsx` đẩy sang `POST /api/v1/learning/web-ingest-file` (`SK-14`/`SK-13`).
 * - Kiểm định JSON chặt (`JsonValidationMiddleware`) & Health Contract phát hiện web đổi layout.
 * - Tuyệt đối KHÔNG đăng nhập, KHÔNG đẩy phiên, KHÔNG stealth (`useFingerprints: false`), KHÔNG vượt CAPTCHA.
 */

import path from 'node:path';
import { performance } from 'node:perf_hooks';
import {
    canonicalizeUrl,
    getAttachmentExtension,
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
    CloseSpiderGuard,
    DecompressionLimitError,
    JsonValidationError,
    PerDomainThrottler,
    ResponseMemoryBudget,
    ResponseSizeLimitError,
    TwoGenerationDedupCache,
    parseHttpCacheExpiryMs,
    type CloseSpiderReason,
} from './dedup-and-throttle.ts';
import {
    decodeResponseBytes,
    extractHtmlDocument,
    gunzipWithLimit,
    isGzipBytes,
    parseAndValidateJsonResponse,
    parseRssOrAtomXml,
    parseSitemapXml,
} from './extract.ts';
import {
    RecoverableCheckpoint,
    submitDocumentsToStaging,
    type BridgeSubmitSummary,
    type StagedAttachmentFile,
    type StagedWebDocument,
} from './bridge-client.ts';

export interface SourceRunStats {
    sourceId: string;
    mode: string;
    fetched: number;
    collected: number;
    attachmentsCollected: number;
    notModified304: number;
    skippedCacheFresh: number;
    skippedLastmodOld: number;
    skippedDepth: number;
    skippedSizeLimit: number;
    unchangedCheckpoint: number;
    skippedRobots: number;
    skippedAllowlist: number;
    skippedRestrictedHttp: number;
    rateLimited: number;
    errors: number;
    closeReason: CloseSpiderReason;
    finalAdaptiveDelaySecs: number;
    healthWarnings: string[];
    note?: string;
}

export interface WorkerRunReport {
    workerRunId: string;
    startedAt: string;
    finishedAt: string;
    allowlistEnabled: boolean;
    sourceStats: SourceRunStats[];
    collectedCount: number;
    attachmentsCollectedCount: number;
    healthWarnings: string[];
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
    _testMinDelaySecs?: number;
}

function makeStats(source: AuthorizedWebSource): SourceRunStats {
    return {
        sourceId: source.id,
        mode: source.mode,
        fetched: 0,
        collected: 0,
        attachmentsCollected: 0,
        notModified304: 0,
        skippedCacheFresh: 0,
        skippedLastmodOld: 0,
        skippedDepth: 0,
        skippedSizeLimit: 0,
        unchangedCheckpoint: 0,
        skippedRobots: 0,
        skippedAllowlist: 0,
        skippedRestrictedHttp: 0,
        rateLimited: 0,
        errors: 0,
        closeReason: 'finished',
        finalAdaptiveDelaySecs: source.min_crawl_delay_secs,
        healthWarnings: [],
    };
}

/**
 * Đọc body HTTP theo luồng (`ReadableStream`), hủy kết nối **NGAY GIỮA DÒNG** nếu `Content-Length`
 * hoặc tổng byte đã nhận vượt `maxBytes` (tương đương `headers_received` + `bytes_received` của Scrapy).
 */
export async function readResponseBytesWithLimit(
    res: Response,
    url: string,
    maxBytes: number,
): Promise<Uint8Array> {
    const cl = res.headers.get('content-length');
    if (cl !== null) {
        const expected = Number(cl);
        if (Number.isFinite(expected) && expected > maxBytes) {
            await res.body?.cancel().catch(() => undefined);
            throw new ResponseSizeLimitError(url, maxBytes);
        }
    }
    if (!res.body) {
        return new Uint8Array(0);
    }
    const reader = res.body.getReader();
    const chunks: Uint8Array[] = [];
    let total = 0;
    try {
        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            if (!value) continue;
            total += value.byteLength;
            if (total > maxBytes) {
                await reader.cancel('ResponseSizeLimitError').catch(() => undefined);
                throw new ResponseSizeLimitError(url, maxBytes);
            }
            chunks.push(value);
        }
    } finally {
        reader.releaseLock();
    }
    const merged = new Uint8Array(total);
    let offset = 0;
    for (const c of chunks) {
        merged.set(c, offset);
        offset += c.byteLength;
    }
    return merged;
}

function safeDecodeFilename(name: string): string {
    try {
        return decodeURIComponent(name);
    } catch {
        return name;
    }
}

function isLastmodUnchanged(lastmod: string, prevUpdatedOrLastmod: string | undefined): boolean {
    if (!lastmod || !prevUpdatedOrLastmod) return false;
    const tNew = Date.parse(lastmod);
    const tOld = Date.parse(prevUpdatedOrLastmod);
    if (!Number.isFinite(tNew) || !Number.isFinite(tOld)) return lastmod === prevUpdatedOrLastmod;
    return tNew <= tOld;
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
        maxBytes: number;
        accept?: string;
        skipIncludePattern?: boolean;
        allowLoopbackForTest?: boolean;
        testMinDelaySecs?: number;
    },
): Promise<{
    response: Response;
    finalUrl: string;
    bytes: Uint8Array;
    latencySecs: number;
} | null> {
    const allowRes = isUrlAllowedForSource(url, cfg, source, {
        allowLoopbackForTest: opts.allowLoopbackForTest,
        skipIncludePatternForAttachment: opts.skipIncludePattern,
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
    const floorDelay = Math.max(source.min_crawl_delay_secs, robots.crawlDelaySecs, cfg.defaults.min_crawl_delay_secs);
    const delayToUse = opts.testMinDelaySecs !== undefined ? opts.testMinDelaySecs : floorDelay;
    await throttler.acquire(host, delayToUse);

    const headers: Record<string, string> = {
        'User-Agent': cfg.defaults.user_agent,
        Accept: opts.accept || 'text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.5',
        'Accept-Language': 'vi-VN,vi;q=0.9,en;q=0.6',
    };
    if (opts.etag) headers['If-None-Match'] = opts.etag;
    if (opts.lastModified) headers['If-Modified-Since'] = opts.lastModified;

    const t0 = performance.now();
    const res = await fetch(url, {
        headers,
        redirect: 'follow',
        signal: AbortSignal.timeout(cfg.defaults.request_timeout_secs * 1000),
    });
    const latencySecs = (performance.now() - t0) / 1000;

    const finalUrl = res.url || url;
    const postAllow = isUrlAllowedForSource(finalUrl, cfg, source, {
        allowLoopbackForTest: opts.allowLoopbackForTest,
        skipIncludePatternForAttachment: opts.skipIncludePattern,
    });
    if (!postAllow.ok) {
        await res.body?.cancel().catch(() => undefined);
        stats.skippedAllowlist += 1;
        return null;
    }

    if (res.status === 304) {
        await res.body?.cancel().catch(() => undefined);
        throttler.recordSuccess(host);
        stats.notModified304 += 1;
        return null;
    }

    if (isRestrictedHttpStatus(res.status, cfg.defaults)) {
        await res.body?.cancel().catch(() => undefined);
        stats.skippedRestrictedHttp += 1;
        throw new AccessRestrictedError(finalUrl, res.status);
    }

    if (res.status === 429 || res.status === 503) {
        await res.body?.cancel().catch(() => undefined);
        stats.rateLimited += 1;
        throttler.recordRateLimit(host, res.headers.get('retry-after'));
        return null;
    }

    if (!res.ok) {
        await res.body?.cancel().catch(() => undefined);
        stats.errors += 1;
        if (cfg.defaults.autothrottle_enabled && opts.testMinDelaySecs === undefined) {
            throttler.recordResponseLatency(host, latencySecs, {
                minDelaySecs: floorDelay,
                maxDelaySecs: cfg.defaults.max_crawl_delay_secs,
                targetConcurrency: cfg.defaults.autothrottle_target_concurrency,
                status: res.status,
            });
        }
        return null;
    }

    // AutoThrottle bất đối xứng theo độ trễ thực của server đích
    if (cfg.defaults.autothrottle_enabled && opts.testMinDelaySecs === undefined) {
        stats.finalAdaptiveDelaySecs = throttler.recordResponseLatency(host, latencySecs, {
            minDelaySecs: floorDelay,
            maxDelaySecs: cfg.defaults.max_crawl_delay_secs,
            targetConcurrency: cfg.defaults.autothrottle_target_concurrency,
            status: res.status,
        });
    } else {
        throttler.recordSuccess(host);
    }

    stats.fetched += 1;
    const bytes = await readResponseBytesWithLimit(res, finalUrl, opts.maxBytes);
    return { response: res, finalUrl, bytes, latencySecs };
}

interface QueueNode {
    url: string;
    depth: number;
    lastmod?: string;
    isAttachment?: boolean;
    parentPageUrl?: string;
}

function evaluateHealthContract(source: AuthorizedWebSource, stats: SourceRunStats): void {
    const totalProduced = stats.collected + stats.attachmentsCollected;
    const allUnchanged = stats.notModified304 + stats.skippedCacheFresh + stats.skippedLastmodOld + stats.unchangedCheckpoint;
    if (source.min_items_expected > 0 && totalProduced < source.min_items_expected && allUnchanged === 0) {
        stats.healthWarnings.push(
            `[CONTRACT] Nguồn '${source.id}' chỉ thu được ${totalProduced} mục (< kỳ vọng ${source.min_items_expected}, 0 bản cache/304) — kiểm tra khả năng website đã đổi cấu trúc HTML/API.`,
        );
    }
    if (stats.closeReason !== 'finished' && stats.closeReason !== 'item_count') {
        stats.healthWarnings.push(
            `[CLOSESPIDER] Nguồn '${source.id}' dừng sớm do cầu chì '${stats.closeReason}' (errors=${stats.errors}).`,
        );
    }
}

async function runHttpStyleSource(
    source: AuthorizedWebSource,
    cfg: AuthorizedSourcesConfig,
    checkpoint: RecoverableCheckpoint,
    robotsCache: RobotsCache,
    throttler: PerDomainThrottler,
    dedup: TwoGenerationDedupCache,
    memBudget: ResponseMemoryBudget,
    maxPages: number,
    opts: RunWorkerOptions,
): Promise<{ docs: StagedWebDocument[]; attachments: StagedAttachmentFile[]; stats: SourceRunStats }> {
    const stats = makeStats(source);
    const docs: StagedWebDocument[] = [];
    const attachments: StagedAttachmentFile[] = [];
    const queue: QueueNode[] = [];
    const feedMeta = new Map<string, { title: string; summary: string; publishedDate: string }>();

    const stripTracking = cfg.defaults.strip_tracking_params;
    const maxHtmlBytes = Math.floor(cfg.defaults.max_response_mb * 1024 * 1024);
    const maxXmlBytes = Math.floor(cfg.defaults.max_decompressed_xml_mb * 1024 * 1024);
    const maxAttBytes = Math.floor(source.max_attachment_mb * 1024 * 1024);

    const guard = new CloseSpiderGuard({
        maxRunSecs: cfg.defaults.max_run_secs,
        timeoutNoItemSecs: cfg.defaults.timeout_no_item_secs,
        maxErrorCount: cfg.defaults.max_error_count,
        maxItems: maxPages,
    });

    const enqueue = (
        rawUrl: string,
        depth: number,
        extra?: { lastmod?: string; isAttachment?: boolean; parentPageUrl?: string },
    ): void => {
        if (depth > source.max_depth) {
            stats.skippedDepth += 1;
            return;
        }
        try {
            const canon = canonicalizeUrl(rawUrl, { stripTracking });
            const h = sha256Short(canon);
            if (dedup.has(h)) return;
            const chk = isUrlAllowedForSource(canon, cfg, source, {
                allowLoopbackForTest: opts._allowLoopbackForTest,
                skipIncludePatternForAttachment: Boolean(extra?.isAttachment),
            });
            if (!chk.ok) {
                stats.skippedAllowlist += 1;
                return;
            }
            // Lọc `<lastmod>` trước khi đưa vào hàng đợi để tiết kiệm request
            if (extra?.lastmod) {
                const prev = checkpoint.get(h);
                if (prev && isLastmodUnchanged(extra.lastmod, prev.lastmod || prev.updatedAt)) {
                    stats.skippedLastmodOld += 1;
                    return;
                }
            }
            dedup.add(h, source.id);
            queue.push({
                url: canon,
                depth,
                lastmod: extra?.lastmod,
                isAttachment: extra?.isAttachment,
                parentPageUrl: extra?.parentPageUrl,
            });
        } catch {
            stats.skippedAllowlist += 1;
        }
    };

    if (source.mode === 'sitemap') {
        const sitemapQueue = [...source.seed_urls];
        // Auto-discover Sitemap từ robots.txt nếu bật hoặc seed là `/robots.txt`
        if (source.auto_discover_sitemaps && source.allowed_hostnames.length > 0 && source.seed_urls.length > 0) {
            try {
                const rb = await robotsCache.getForUrl(source.seed_urls[0]);
                for (const sm of rb.sitemaps) {
                    if (!sitemapQueue.includes(sm)) sitemapQueue.push(sm);
                }
            } catch {
                // bỏ qua
            }
        }
        const seenSm = new Set<string>();
        while (sitemapQueue.length > 0 && queue.length < maxPages * 3 && seenSm.size < 12) {
            const smUrl = sitemapQueue.shift()!;
            if (seenSm.has(smUrl)) continue;
            seenSm.add(smUrl);
            try {
                const smSafe = isSafePublicUrl(smUrl, {
                    allowLoopbackForTest: opts._allowLoopbackForTest,
                    maxUrlLength: source.max_url_length,
                });
                if (!smSafe.ok) {
                    stats.skippedAllowlist += 1;
                    continue;
                }
                const smHost = normalizeHostname(new URL(smUrl).hostname);
                if (!source.allowed_hostnames.includes(smHost)) {
                    stats.skippedAllowlist += 1;
                    continue;
                }
                if (new URL(smUrl).pathname.toLowerCase() === '/robots.txt') {
                    const rb = await robotsCache.getForUrl(smUrl);
                    for (const sm of rb.sitemaps) sitemapQueue.push(sm);
                    continue;
                }
                const smRobots = await robotsCache.getForUrl(smUrl);
                if (!smRobots.isAllowed(smUrl)) {
                    stats.skippedRobots += 1;
                    continue;
                }
                await throttler.acquire(smHost, opts._testMinDelaySecs ?? source.min_crawl_delay_secs);
                const r = await fetch(smUrl, {
                    headers: { 'User-Agent': cfg.defaults.user_agent, Accept: 'application/xml,text/xml,application/gzip,*/*;q=0.5' },
                    redirect: 'follow',
                    signal: AbortSignal.timeout(cfg.defaults.request_timeout_secs * 1000),
                });
                const finalSmHost = normalizeHostname(new URL(r.url || smUrl).hostname);
                if (!source.allowed_hostnames.includes(finalSmHost)) {
                    await r.body?.cancel().catch(() => undefined);
                    stats.skippedAllowlist += 1;
                    continue;
                }
                if (!r.ok) {
                    await r.body?.cancel().catch(() => undefined);
                    stats.errors += 1;
                    guard.recordError();
                    continue;
                }
                const rawBytes = await readResponseBytesWithLimit(r, smUrl, maxXmlBytes);
                const plainBytes =
                    isGzipBytes(rawBytes) || smUrl.toLowerCase().endsWith('.gz')
                        ? await gunzipWithLimit(rawBytes, maxXmlBytes)
                        : rawBytes;
                const xml = decodeResponseBytes(plainBytes, r.headers.get('content-type') || 'application/xml');
                const parsed = parseSitemapXml(xml, maxXmlBytes);
                for (const nested of parsed.nestedSitemaps) sitemapQueue.push(nested);
                for (const entry of parsed.entries) {
                    if (queue.length >= maxPages * 3) break;
                    const attExt = source.collect_attachments
                        ? getAttachmentExtension(entry.url, source.allowed_attachment_exts)
                        : null;
                    enqueue(entry.url, 0, { lastmod: entry.lastmod, isAttachment: Boolean(attExt) });
                }
            } catch (err) {
                if (err instanceof ResponseSizeLimitError || err instanceof DecompressionLimitError) {
                    stats.skippedSizeLimit += 1;
                } else {
                    stats.errors += 1;
                    guard.recordError();
                }
            }
        }
    } else if (source.mode === 'rss') {
        for (const feedUrl of source.seed_urls) {
            try {
                const fSafe = isSafePublicUrl(feedUrl, {
                    allowLoopbackForTest: opts._allowLoopbackForTest,
                    maxUrlLength: source.max_url_length,
                });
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
                    redirect: 'follow',
                    signal: AbortSignal.timeout(cfg.defaults.request_timeout_secs * 1000),
                });
                if (!r.ok) {
                    await r.body?.cancel().catch(() => undefined);
                    stats.errors += 1;
                    guard.recordError();
                    continue;
                }
                const rawBytes = await readResponseBytesWithLimit(r, feedUrl, maxXmlBytes);
                const xml = decodeResponseBytes(rawBytes, r.headers.get('content-type') || 'application/xml');
                for (const item of parseRssOrAtomXml(xml, maxXmlBytes)) {
                    if (queue.length >= maxPages) break;
                    const canon = canonicalizeUrl(item.url, { stripTracking });
                    feedMeta.set(canon, {
                        title: item.title,
                        summary: item.summary,
                        publishedDate: item.publishedDate,
                    });
                    enqueue(canon, 0, { lastmod: item.publishedDate });
                }
            } catch (err) {
                if (err instanceof ResponseSizeLimitError || err instanceof DecompressionLimitError) {
                    stats.skippedSizeLimit += 1;
                } else {
                    stats.errors += 1;
                    guard.recordError();
                }
            }
        }
    } else if (source.mode === 'json_api') {
        for (const apiUrl of source.seed_urls) {
            const reason = guard.shouldClose();
            if (reason) {
                stats.closeReason = reason;
                break;
            }
            if (docs.length >= maxPages) break;
            try {
                const fetched = await fetchPolite(apiUrl, cfg, source, robotsCache, throttler, stats, {
                    maxBytes: maxHtmlBytes,
                    accept: 'application/json',
                    allowLoopbackForTest: opts._allowLoopbackForTest,
                    testMinDelaySecs: opts._testMinDelaySecs,
                });
                if (!fetched) continue;
                const ct = fetched.response.headers.get('content-type') || '';
                const text = decodeResponseBytes(fetched.bytes, ct);
                // JsonValidationMiddleware (Scrapy 2.20)
                const parsed = parseAndValidateJsonResponse(text, ct);
                const rows = Array.isArray(parsed)
                    ? parsed
                    : Array.isArray((parsed as Record<string, unknown>).items)
                      ? ((parsed as Record<string, unknown>).items as unknown[])
                      : [parsed];
                const cacheExp = cfg.defaults.respect_http_cache
                    ? parseHttpCacheExpiryMs(fetched.response.headers.get('cache-control'), fetched.response.headers.get('expires'))
                    : 0;
                for (const row of rows.slice(0, maxPages - docs.length)) {
                    if (!row || typeof row !== 'object') continue;
                    const rec = row as Record<string, unknown>;
                    const itemUrl = canonicalizeUrl(String(rec.url || rec.link || fetched.finalUrl), { stripTracking });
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
                    if (body.length < source.min_markdown_chars) continue;
                    const uHash = sha256Short(itemUrl);
                    const cHash = sha256Short(body.replace(/\s+/g, ' ').trim());
                    if (checkpoint.get(uHash)?.contentHash === cHash) {
                        stats.unchangedCheckpoint += 1;
                        continue;
                    }
                    const byteCost = Buffer.byteLength(body, 'utf8');
                    if (!memBudget.tryReserve(byteCost)) {
                        stats.closeReason = 'memory_budget';
                        break;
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
                        cacheExpiresAtMs: cacheExp || undefined,
                        updatedAt: new Date().toISOString(),
                    });
                    stats.collected += 1;
                    guard.recordItem();
                }
            } catch (err) {
                if (err instanceof JsonValidationError) {
                    stats.errors += 1;
                    stats.healthWarnings.push(`[JSON] ${apiUrl}: ${err.message}`);
                    guard.recordError();
                } else if (err instanceof ResponseSizeLimitError) {
                    stats.skippedSizeLimit += 1;
                } else if (!(err instanceof AccessRestrictedError)) {
                    stats.errors += 1;
                    guard.recordError();
                }
            }
        }
        evaluateHealthContract(source, stats);
        return { docs, attachments, stats };
    } else {
        for (const seed of source.seed_urls) enqueue(seed, 0);
    }

    while (queue.length > 0 && stats.fetched < maxPages) {
        const closeReason = guard.shouldClose();
        if (closeReason) {
            stats.closeReason = closeReason;
            break;
        }
        // BFS (shift) hoặc DFS (pop) giống DEPTH_PRIORITY của Scrapy
        const node = source.depth_strategy === 'dfs' ? queue.pop()! : queue.shift()!;
        const targetUrl = node.url;
        const uHash = sha256Short(targetUrl);
        const prev = checkpoint.get(uHash);

        // RFC 9111 Cache-Control / Expires freshness check
        if (cfg.defaults.respect_http_cache && prev?.cacheExpiresAtMs && prev.cacheExpiresAtMs > Date.now()) {
            stats.skippedCacheFresh += 1;
            continue;
        }

        const attExt =
            node.isAttachment && source.collect_attachments
                ? getAttachmentExtension(targetUrl, source.allowed_attachment_exts)
                : source.collect_attachments
                  ? getAttachmentExtension(targetUrl, source.allowed_attachment_exts)
                  : null;

        try {
            const fetched = await fetchPolite(targetUrl, cfg, source, robotsCache, throttler, stats, {
                etag: prev?.etag,
                lastModified: prev?.lastModified,
                maxBytes: attExt ? maxAttBytes : maxHtmlBytes,
                accept: attExt ? 'application/pdf,application/vnd.openxmlformats-officedocument.*,*/*;q=0.5' : undefined,
                skipIncludePattern: Boolean(attExt),
                allowLoopbackForTest: opts._allowLoopbackForTest,
                testMinDelaySecs: opts._testMinDelaySecs,
            });
            if (!fetched) continue;

            const ct = (fetched.response.headers.get('content-type') || '').toLowerCase();
            const cacheExp = cfg.defaults.respect_http_cache
                ? parseHttpCacheExpiryMs(fetched.response.headers.get('cache-control'), fetched.response.headers.get('expires'))
                : 0;
            const etag = fetched.response.headers.get('etag') || '';
            const lastMod = fetched.response.headers.get('last-modified') || '';

            // Nhánh tải tệp đính kèm (.pdf / .docx / .xlsx) kiểu Scrapy FilesPipeline -> SK-14/SK-13
            if (attExt && source.collect_attachments) {
                const fSha = sha256Short(fetched.bytes);
                if (prev && prev.contentHash === fSha) {
                    stats.unchangedCheckpoint += 1;
                    continue;
                }
                if (!memBudget.tryReserve(fetched.bytes.byteLength)) {
                    stats.closeReason = 'memory_budget';
                    break;
                }
                const baseName = path.posix.basename(new URL(fetched.finalUrl).pathname) || `attachment${attExt}`;
                attachments.push({
                    source_id: source.id,
                    url: canonicalizeUrl(fetched.finalUrl, { stripTracking }),
                    filename: baseName.slice(0, 140),
                    ext: attExt,
                    contentType: ct.split(';')[0].trim() || 'application/octet-stream',
                    bytes: fetched.bytes,
                    fileSha256: fSha,
                    parentPageUrl: node.parentPageUrl || '',
                    title: safeDecodeFilename(baseName).replace(/[_-]+/g, ' ').slice(0, 200),
                    publishedDate: node.lastmod || '',
                    etag: etag || `sha256:${fSha}`,
                    lastModified: lastMod,
                    crawlerMode: source.mode,
                });
                checkpoint.set(uHash, {
                    url: canonicalizeUrl(fetched.finalUrl, { stripTracking }),
                    sourceId: source.id,
                    contentHash: fSha,
                    etag: etag || `sha256:${fSha}`,
                    lastModified: lastMod,
                    lastmod: node.lastmod,
                    cacheExpiresAtMs: cacheExp || undefined,
                    updatedAt: new Date().toISOString(),
                });
                stats.attachmentsCollected += 1;
                guard.recordItem();
                continue;
            }

            if (!ct.includes('text/html') && !ct.includes('application/xhtml') && !ct.includes('text/plain')) {
                continue;
            }

            const html = decodeResponseBytes(fetched.bytes, ct);
            const extracted = await extractHtmlDocument(html, fetched.finalUrl);
            const fm = feedMeta.get(targetUrl);
            const md = extracted.markdown.slice(0, cfg.defaults.max_document_chars);

            // Enqueue liên kết con (tôn trọng max_depth) + liên kết tệp đính kèm (.pdf/.docx/.xlsx)
            if (stats.fetched + queue.length < maxPages * 3) {
                for (const lnk of extracted.links) {
                    if (stats.fetched + queue.length >= maxPages * 3) break;
                    const linkedAttExt = source.collect_attachments
                        ? getAttachmentExtension(lnk, source.allowed_attachment_exts)
                        : null;
                    if (linkedAttExt) {
                        enqueue(lnk, node.depth + 1, {
                            isAttachment: true,
                            parentPageUrl: canonicalizeUrl(fetched.finalUrl, { stripTracking }),
                        });
                    } else if (source.mode === 'http_cheerio') {
                        enqueue(lnk, node.depth + 1);
                    }
                }
            }

            if (md.length < source.min_markdown_chars) continue;
            const cHash = sha256Short(md.replace(/\s+/g, ' ').trim());
            if (prev && prev.contentHash === cHash) {
                stats.unchangedCheckpoint += 1;
                continue;
            }
            const mdBytes = Buffer.byteLength(md, 'utf8');
            if (!memBudget.tryReserve(mdBytes)) {
                stats.closeReason = 'memory_budget';
                break;
            }

            const canonFinal = canonicalizeUrl(fetched.finalUrl, { stripTracking });
            docs.push({
                source_id: source.id,
                url: canonFinal,
                title: (fm?.title || extracted.title).slice(0, 220),
                content_markdown: md,
                summary_vi: (fm?.summary || extracted.description).slice(0, 1200),
                target_bucket: source.target_bucket,
                knowledge_category: source.knowledge_category,
                published_date: (fm?.publishedDate || extracted.publishedDate || node.lastmod || '').slice(0, 64),
                etag,
                last_modified: lastMod,
                crawler_mode: source.mode,
                confidence_score: 0.82,
                robots_checked: true,
                metadata: { canonical_tag: extracted.canonicalUrl, depth: node.depth },
            });
            checkpoint.set(uHash, {
                url: canonFinal,
                sourceId: source.id,
                contentHash: cHash,
                etag,
                lastModified: lastMod,
                lastmod: node.lastmod,
                cacheExpiresAtMs: cacheExp || undefined,
                updatedAt: new Date().toISOString(),
            });
            stats.collected += 1;
            guard.recordItem();
        } catch (err) {
            if (err instanceof ResponseSizeLimitError) {
                stats.skippedSizeLimit += 1;
            } else if (!(err instanceof AccessRestrictedError)) {
                stats.errors += 1;
                guard.recordError();
            }
        }
    }

    evaluateHealthContract(source, stats);
    return { docs, attachments, stats };
}

async function runPlaywrightCrawleeSource(
    source: AuthorizedWebSource,
    cfg: AuthorizedSourcesConfig,
    checkpoint: RecoverableCheckpoint,
    robotsCache: RobotsCache,
    throttler: PerDomainThrottler,
    memBudget: ResponseMemoryBudget,
    maxPages: number,
    opts: RunWorkerOptions,
): Promise<{ docs: StagedWebDocument[]; attachments: StagedAttachmentFile[]; stats: SourceRunStats }> {
    const stats = makeStats(source);
    const docs: StagedWebDocument[] = [];
    const attachments: StagedAttachmentFile[] = [];
    const stripTracking = cfg.defaults.strip_tracking_params;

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
        allowedSeeds.push(canonicalizeUrl(seed, { stripTracking }));
    }
    if (allowedSeeds.length === 0) {
        stats.note = 'Không có seed URL nào vượt qua allowlist & robots.txt.';
        return { docs, attachments, stats };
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
        return { docs, attachments, stats };
    }

    const crawler = new PlaywrightCrawlerCtor({
        headless: true,
        maxRequestsPerCrawl: maxPages,
        maxConcurrency: Math.min(2, cfg.defaults.max_concurrency),
        maxRequestsPerMinute: cfg.defaults.max_requests_per_minute,
        maxRequestRetries: 1,
        navigationTimeoutSecs: cfg.defaults.request_timeout_secs,
        requestHandlerTimeoutSecs: 45,
        browserPoolOptions: { useFingerprints: false },
        launchContext: { launchOptions: { headless: true } },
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
            request: { loadedUrl?: string; url: string; userData?: Record<string, unknown> };
            response?: { status: () => number };
            page: { content: () => Promise<string> };
            enqueueLinks: (args: Record<string, unknown>) => Promise<unknown>;
        }) => {
            const loaded = ctx.request.loadedUrl || ctx.request.url;
            const depth = Number(ctx.request.userData?.depth || 0);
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
            if (md.length >= source.min_markdown_chars) {
                const canon = canonicalizeUrl(loaded, { stripTracking });
                const uHash = sha256Short(canon);
                const cHash = sha256Short(md.replace(/\s+/g, ' ').trim());
                if (checkpoint.get(uHash)?.contentHash === cHash) {
                    stats.unchangedCheckpoint += 1;
                } else if (memBudget.tryReserve(Buffer.byteLength(md, 'utf8'))) {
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
                        metadata: { canonical_tag: extracted.canonicalUrl, renderer: 'playwright_standard', depth },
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
                } else {
                    stats.closeReason = 'memory_budget';
                    return;
                }
            }
            if (depth < source.max_depth) {
                await ctx.enqueueLinks({
                    strategy: 'same-hostname',
                    transformRequestFunction: (req: { url: string; userData?: Record<string, unknown> }) => {
                        const ok = isUrlAllowedForSource(req.url, cfg, source, {
                            allowLoopbackForTest: opts._allowLoopbackForTest,
                        }).ok;
                        if (!ok) return false;
                        req.userData = { ...(req.userData || {}), depth: depth + 1 };
                        return req;
                    },
                });
            }
        },
        failedRequestHandler: async () => {
            stats.errors += 1;
        },
    });

    await crawler.run(allowedSeeds);
    evaluateHealthContract(source, stats);
    return { docs, attachments, stats };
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
            attachmentsCollectedCount: 0,
            healthWarnings: [],
            submitSummary: null,
        };
    }

    const activeSources = cfg.sources.filter(
        (s) => s.enabled && (!opts.onlySourceId || s.id === opts.onlySourceId),
    );
    const checkpoint = new RecoverableCheckpoint(opts.storageDir);
    await checkpoint.load();

    const robotsCache = new RobotsCache(cfg.defaults.user_agent, cfg.defaults.request_timeout_secs * 1000);
    const throttler = new PerDomainThrottler(cfg.defaults.min_crawl_delay_secs, cfg.defaults.max_crawl_delay_secs);
    // Khôi phục wall-clock `_delay_deadline` giữa các lần restart
    throttler.importDeadlines(checkpoint.getDomainDeadlines());

    const dedup = new TwoGenerationDedupCache(100_000);
    const memBudget = new ResponseMemoryBudget(cfg.defaults.max_active_response_mb * 1024 * 1024);

    const allDocs: StagedWebDocument[] = [];
    const allAttachments: StagedAttachmentFile[] = [];
    const sourceStats: SourceRunStats[] = [];
    const allWarnings: string[] = [];

    for (const src of activeSources) {
        const maxPages = opts.maxPagesOverride ? Math.max(1, Math.min(opts.maxPagesOverride, src.max_pages)) : src.max_pages;
        const { docs, attachments, stats } =
            src.mode === 'playwright'
                ? await runPlaywrightCrawleeSource(src, cfg, checkpoint, robotsCache, throttler, memBudget, maxPages, opts)
                : await runHttpStyleSource(src, cfg, checkpoint, robotsCache, throttler, dedup, memBudget, maxPages, opts);
        allDocs.push(...docs);
        allAttachments.push(...attachments);
        sourceStats.push(stats);
        allWarnings.push(...stats.healthWarnings);
    }

    let submitSummary: BridgeSubmitSummary | null = null;
    if (allDocs.length > 0 || allAttachments.length > 0 || opts.dryRun) {
        submitSummary = await submitDocumentsToStaging(
            allDocs,
            {
                apiBaseUrl: opts.apiBaseUrl,
                workerRunId,
                workerToken: opts.workerToken,
                accessPassword: opts.accessPassword,
                dryRun: opts.dryRun,
                storageDir: opts.storageDir,
            },
            allAttachments,
        );
        memBudget.reset();
    }

    if (!opts.dryRun) {
        checkpoint.setDomainDeadlines(throttler.exportDeadlines());
        await checkpoint.save();
    }

    return {
        workerRunId,
        startedAt,
        finishedAt: new Date().toISOString(),
        allowlistEnabled: true,
        sourceStats,
        collectedCount: allDocs.length,
        attachmentsCollectedCount: allAttachments.length,
        healthWarnings: allWarnings,
        submitSummary,
    };
}
