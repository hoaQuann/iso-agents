/**
 * Compliant Dual-Engine Runner v1.2 (kết hợp Crawlee v4.0.0 + 12 kỹ thuật Scrapy v2.20.0 + 10 kỹ thuật Scrapling v0.5.2):
 * - Streaming abort theo `Content-Length` & đếm byte chunk-by-chunk (`headers_received`/`bytes_received`).
 * - Trần RAM tổng `ResponseMemoryBudget` (`RESPONSE_MAX_ACTIVE_SIZE`, CVE-2017-14158).
 * - `AutoThrottle` bất đối xứng + `Retry-After` HTTP-date (RFC 9110) + wall-clock `_delay_deadline` bền qua restart.
 * - 4 cầu chì ngắt mạch `CloseSpiderGuard` + Graceful Pause/Resume 2 nấc `Ctrl+C` (JSON nguyên tử, KHÔNG dùng `pickle`).
 * - Sitemap `.xml.gz` (chỉ kiểm magic bytes `0x1f 0x8b`, tránh lỗi double-gunzip) + `<lastmod>` + `<xhtml:link rel="alternate">` + auto-discover `robots.txt` (gỡ BOM + `Request-rate`).
 * - Lọc HTML chống Indirect Prompt Injection (CSS ẩn, `aria-hidden`, `<template>`, zero-width/control chars).
 * - `content_selector`/`title_selector`/`date_selector` + Adaptive Self-Healing Relocation (`selectors.json`).
 * - `max_depth` (BFS/DFS) + `max_url_length` + `<base href>` + lọc sẵn đuôi tệp tĩnh + `csv_feed` (gỡ BOM).
 * - Playwright chuẩn (`useFingerprints: false`): chặn tài nguyên thừa (`disable_resources`) + open Shadow DOM flatten + retry `page.content()` trên Windows.
 * - Offline Response Replay Cache (`--dev-cache`) + thống kê `responseStatusCounts` / `domainResponseBytes`.
 * - Tùy chọn tải tệp đính kèm `.pdf`/`.docx`/`.xlsx` đẩy sang `POST /api/v1/learning/web-ingest-file` (`SK-14`/`SK-13`).
 * - Tuyệt đối KHÔNG đăng nhập, KHÔNG đẩy phiên, KHÔNG stealth (`useFingerprints: false`), KHÔNG vượt CAPTCHA.
 */

import fs from 'node:fs/promises';
import path from 'node:path';
import { performance } from 'node:perf_hooks';
import {
    canonicalizeUrl,
    getAttachmentExtension,
    isDomainInSuffixSet,
    isRestrictedHttpStatus,
    isSafePublicUrl,
    isSafePublicUrlWithDns,
    isUrlAllowedForSource,
    normalizeHostname,
    sha256Short,
    type AuthorizedSourcesConfig,
    type AuthorizedWebSource,
    type DnsLookupFn,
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
    parseCsvFeed,
    parseRssOrAtomXml,
    parseSitemapXml,
    stripZeroWidthAndControlChars,
} from './extract.ts';
import { SelectorSignatureStore } from './adaptive-selector.ts';
import {
    RecoverableCheckpoint,
    ResponseReplayCache,
    submitDocumentsToStaging,
    type BridgeSubmitSummary,
    type PersistedQueueNode,
    type StagedAttachmentFile,
    type StagedWebDocument,
} from './bridge-client.ts';

/** Các loại tài nguyên phụ có thể chặn khi chạy Playwright để tiết kiệm 60–85% băng thông (không phải stealth). */
export const EXTRA_RESOURCE_TYPES: ReadonlySet<string> = new Set([
    'font',
    'image',
    'media',
    'beacon',
    'object',
    'imageset',
    'texttrack',
    'websocket',
    'csp_report',
    'stylesheet',
]);

/** Trải phẳng open Shadow DOM + `<slot>` `assignedNodes()` thành thẻ `<shadow-root>` (học từ `Scrapling convertor.py`). */
export const SHADOW_SNAPSHOT_JS = `(() => {
    if (!Array.from(document.querySelectorAll('*')).some((n) => n.shadowRoot)) return null;
    const docCopy = document.implementation.createHTMLDocument('');
    let roots = 0;
    function copy(node, pierce = true) {
        if (node.nodeType !== Node.ELEMENT_NODE) return node.cloneNode(true);
        const name = node.prefix ? node.prefix + ':' + node.localName : node.localName;
        const target = docCopy.createElementNS(node.namespaceURI, name);
        for (const attr of node.attributes) target.setAttributeNS(attr.namespaceURI, attr.name, attr.value);
        if (pierce && node instanceof HTMLSlotElement && node.getRootNode() instanceof ShadowRoot) {
            const assigned = node.assignedNodes();
            for (const child of assigned.length ? assigned : node.childNodes) target.append(copy(child));
            return target;
        }
        if (pierce && node.shadowRoot) {
            roots += 1;
            const shadow = docCopy.createElement('shadow-root');
            for (const child of node.shadowRoot.childNodes) shadow.append(copy(child));
            target.append(shadow);
        } else {
            const isTpl = node instanceof HTMLTemplateElement;
            const src = isTpl ? node.content : node;
            const dst = isTpl ? target.content : target;
            for (const child of src.childNodes) dst.append(copy(child, pierce && !isTpl));
        }
        return target;
    }
    const root = copy(document.documentElement);
    if (!roots) return null;
    const doctype = document.doctype ? new XMLSerializer().serializeToString(document.doctype) : '';
    return doctype + root.outerHTML;
})()`;

/** Bộ điều khiển tạm dừng 2 nấc `Ctrl+C` (lần 1 chờ in-flight & lưu `pendingQueues` JSON; lần 2 hủy ngay). */
export class PauseController {
    #pauseRequested = false;
    #forceStop = false;
    #abort = new AbortController();

    requestPause(): 'graceful' | 'force' {
        if (this.#pauseRequested) {
            this.#forceStop = true;
            if (!this.#abort.signal.aborted) {
                this.#abort.abort(new Error('Force stop requested'));
            }
            return 'force';
        }
        this.#pauseRequested = true;
        return 'graceful';
    }

    get pauseRequested(): boolean {
        return this.#pauseRequested;
    }

    get forceStop(): boolean {
        return this.#forceStop;
    }

    get signal(): AbortSignal {
        return this.#abort.signal;
    }
}

/** Lấy HTML từ Playwright page kèm tùy chọn trải phẳng open Shadow DOM & retry lỗi navigation tạm thời trên Windows. */
export async function getPageContentWithShadow(
    page: {
        content: () => Promise<string>;
        evaluate?: (script: string) => Promise<unknown>;
        waitForTimeout?: (ms: number) => Promise<void>;
    },
    opts?: { pierceShadow?: boolean; maxRetries?: number; retryDelayMs?: number },
): Promise<string> {
    if (opts?.pierceShadow !== false && typeof page.evaluate === 'function') {
        try {
            const snap = await page.evaluate(SHADOW_SNAPSHOT_JS);
            if (typeof snap === 'string' && snap.trim().length > 0) {
                return snap;
            }
        } catch {
            // fallback sang page.content()
        }
    }
    const maxRetries = Math.max(1, opts?.maxRetries ?? 5);
    const delayMs = Math.max(0, opts?.retryDelayMs ?? 300);
    let lastErr: unknown;
    for (let attempt = 1; attempt <= maxRetries; attempt++) {
        try {
            return (await page.content()) || '';
        } catch (err) {
            lastErr = err;
            if (attempt < maxRetries) {
                if (typeof page.waitForTimeout === 'function') {
                    await page.waitForTimeout(delayMs);
                } else if (delayMs > 0) {
                    await new Promise((r) => setTimeout(r, delayMs));
                }
            }
        }
    }
    throw lastErr instanceof Error ? lastErr : new Error(String(lastErr || 'Failed to read page.content()'));
}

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
    devCacheHits: number;
    devCacheMisses: number;
    hiddenElementsStripped: number;
    invisibleCharsStripped: number;
    adaptiveRelocations: number;
    resumedFromCheckpoint: boolean;
    responseStatusCounts: Record<string, number>;
    domainResponseBytes: Record<string, number>;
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
    paused: boolean;
    devCacheEnabled: boolean;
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
    devCache?: boolean;
    pauseController?: PauseController;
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
        devCacheHits: 0,
        devCacheMisses: 0,
        hiddenElementsStripped: 0,
        invisibleCharsStripped: 0,
        adaptiveRelocations: 0,
        resumedFromCheckpoint: false,
        responseStatusCounts: {},
        domainResponseBytes: {},
        closeReason: 'finished',
        finalAdaptiveDelaySecs: source.min_crawl_delay_secs,
        healthWarnings: [],
    };
}

function recordStatusAndBytes(stats: SourceRunStats, host: string, status: number, byteLen = 0): void {
    const sk = `status_${status}`;
    stats.responseStatusCounts[sk] = (stats.responseStatusCounts[sk] || 0) + 1;
    if (byteLen > 0) {
        stats.domainResponseBytes[host] = (stats.domainResponseBytes[host] || 0) + byteLen;
    }
}

function buildFetchSignal(timeoutSecs: number, pauseController?: PauseController): AbortSignal {
    const tSig = AbortSignal.timeout(timeoutSecs * 1000);
    if (!pauseController) return tSig;
    return AbortSignal.any([tSig, pauseController.signal]);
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

const REDIRECT_STATUSES: ReadonlySet<number> = new Set([301, 302, 303, 307, 308]);

export interface SafeRedirectFetchOptions {
    headers: Record<string, string>;
    signal?: AbortSignal;
    maxHops?: number;
    allowLoopbackForTest?: boolean;
    maxUrlLength?: number;
    dnsLookup?: DnsLookupFn;
    fetchImpl?: typeof fetch;
    validateHop?: (hopUrl: string) => { ok: boolean; reason: string };
}

export type SafeRedirectFetchResult =
    | { ok: true; response: Response; finalUrl: string; hops: number }
    | { ok: false; reason: string; blockedUrl: string; hops: number };

/**
 * Tải HTTP `redirect: 'manual'` từng hop (tối đa `maxHops = 4`).
 * Trước mỗi request và tại mọi header `Location`, cưỡng chế kiểm tra `isSafePublicUrlWithDns`
 * (chặn DNS-Rebinding / SSRF tới IP nội bộ) và `validateHop` (allowlist).
 */
export async function fetchWithSafeRedirects(
    initialUrl: string,
    opts: SafeRedirectFetchOptions,
): Promise<SafeRedirectFetchResult> {
    const maxHops = Math.max(0, Math.min(8, opts.maxHops ?? 4));
    const doFetch = opts.fetchImpl ?? fetch;
    let currentUrl = initialUrl;

    for (let hop = 0; hop <= maxHops; hop += 1) {
        const dnsChk = await isSafePublicUrlWithDns(currentUrl, {
            allowLoopbackForTest: opts.allowLoopbackForTest,
            maxUrlLength: opts.maxUrlLength,
            dnsLookup: opts.dnsLookup,
        });
        if (!dnsChk.ok) {
            return { ok: false, reason: dnsChk.reason, blockedUrl: currentUrl, hops: hop };
        }
        if (opts.validateHop) {
            const hopChk = opts.validateHop(currentUrl);
            if (!hopChk.ok) {
                return { ok: false, reason: hopChk.reason, blockedUrl: currentUrl, hops: hop };
            }
        }
        const res = await doFetch(currentUrl, {
            headers: opts.headers,
            redirect: 'manual',
            signal: opts.signal,
        });
        if (REDIRECT_STATUSES.has(res.status)) {
            const loc = res.headers.get('location');
            await res.body?.cancel().catch(() => undefined);
            if (!loc) {
                return { ok: false, reason: `HTTP ${res.status} thiếu header Location.`, blockedUrl: currentUrl, hops: hop };
            }
            if (hop >= maxHops) {
                return { ok: false, reason: `Vượt quá ${maxHops} bước redirect cho phép.`, blockedUrl: currentUrl, hops: hop };
            }
            try {
                currentUrl = new URL(loc, currentUrl).toString();
            } catch {
                return { ok: false, reason: `Header Location không hợp lệ: ${loc.slice(0, 120)}`, blockedUrl: currentUrl, hops: hop };
            }
            continue;
        }
        return { ok: true, response: res, finalUrl: currentUrl, hops: hop };
    }
    return { ok: false, reason: `Vượt quá ${maxHops} bước redirect cho phép.`, blockedUrl: currentUrl, hops: maxHops };
}

/**
 * Khóa loại trừ lẫn nhau xuyên tiến trình (`data/.resource_mutex.json`) giữa `playwright` và `ollama`
 * để bảo vệ ngân sách RAM/VRAM trên laptop ~16 GB (tương thích 1:1 với `src/core/tier_architecture.py`).
 */
export async function tryAcquirePlaywrightMutex(
    mutexPath: string,
    ttlSecs = 900,
): Promise<(() => Promise<void>) | null> {
    const now = Date.now() / 1000;
    try {
        const raw = await fs.readFile(mutexPath, 'utf8');
        const data = JSON.parse(raw) as { holder?: string; pid?: number; expires_at?: number };
        if (data && data.holder && data.holder !== 'playwright' && Number(data.expires_at || 0) > now) {
            return null;
        }
    } catch {
        // Chưa có lock file hoặc file cũ hỏng -> được phép lấy khóa mới
    }
    try {
        await fs.mkdir(path.dirname(mutexPath), { recursive: true });
        const payload = JSON.stringify(
            {
                holder: 'playwright',
                pid: process.pid,
                acquired_at: new Date().toISOString(),
                expires_at: now + Math.max(60, ttlSecs),
            },
            null,
            2,
        );
        const tmp = `${mutexPath}.${process.pid}.tmp`;
        await fs.writeFile(tmp, payload, 'utf8');
        await fs.rename(tmp, mutexPath);
    } catch {
        return null;
    }
    return async () => {
        try {
            const raw = await fs.readFile(mutexPath, 'utf8');
            const data = JSON.parse(raw) as { holder?: string; pid?: number };
            if (data.holder === 'playwright' && data.pid === process.pid) {
                await fs.unlink(mutexPath);
            }
        } catch {
            // Đã được giải phóng
        }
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
        maxBytes: number;
        accept?: string;
        skipIncludePattern?: boolean;
        replayCache?: ResponseReplayCache | null;
        pauseController?: PauseController;
        allowLoopbackForTest?: boolean;
        testMinDelaySecs?: number;
    },
): Promise<{
    headers: Headers;
    status: number;
    finalUrl: string;
    bytes: Uint8Array;
    latencySecs: number;
    fromDevCache?: boolean;
} | null> {
    const allowRes = isUrlAllowedForSource(url, cfg, source, {
        allowLoopbackForTest: opts.allowLoopbackForTest,
        skipIncludePatternForAttachment: opts.skipIncludePattern,
    });
    if (!allowRes.ok) {
        stats.skippedAllowlist += 1;
        return null;
    }

    const host = normalizeHostname(new URL(url).hostname);
    // Offline replay cache (`--dev-cache`): phát lại response đã lưu, 0 request ra server nguồn
    if (opts.replayCache) {
        const cached = await opts.replayCache.get(url);
        if (cached) {
            stats.devCacheHits += 1;
            stats.fetched += 1;
            recordStatusAndBytes(stats, host, cached.status, cached.bytes.byteLength);
            return {
                headers: new Headers(cached.headers),
                status: cached.status,
                finalUrl: cached.finalUrl,
                bytes: cached.bytes,
                latencySecs: 0,
                fromDevCache: true,
            };
        }
        stats.devCacheMisses += 1;
    }

    const robots = await robotsCache.getForUrl(url);
    if (!robots.isAllowed(url)) {
        stats.skippedRobots += 1;
        return null;
    }

    const floorDelay = Math.max(source.min_crawl_delay_secs, robots.crawlDelaySecs, cfg.defaults.min_crawl_delay_secs);
    const delayToUse = opts.testMinDelaySecs !== undefined ? opts.testMinDelaySecs : floorDelay;
    await throttler.acquire(host, delayToUse);

    const headers: Record<string, string> = {
        'User-Agent': cfg.defaults.user_agent,
        Accept: opts.accept || 'text/html,application/xhtml+xml,application/xml,application/json;q=0.9,*/*;q=0.5',
        'Accept-Language': 'vi-VN,vi;q=0.9,en;q=0.6',
    };
    if (!opts.replayCache) {
        if (opts.etag) headers['If-None-Match'] = opts.etag;
        if (opts.lastModified) headers['If-Modified-Since'] = opts.lastModified;
    }

    const t0 = performance.now();
    const safeFetch = await fetchWithSafeRedirects(url, {
        headers,
        signal: buildFetchSignal(cfg.defaults.request_timeout_secs, opts.pauseController),
        maxHops: 4,
        allowLoopbackForTest: opts.allowLoopbackForTest,
        maxUrlLength: source.max_url_length,
        validateHop: (hopUrl) =>
            isUrlAllowedForSource(hopUrl, cfg, source, {
                allowLoopbackForTest: opts.allowLoopbackForTest,
                skipIncludePatternForAttachment: opts.skipIncludePattern,
            }),
    });
    const latencySecs = (performance.now() - t0) / 1000;
    if (!safeFetch.ok) {
        stats.skippedAllowlist += 1;
        return null;
    }
    const res = safeFetch.response;
    const finalUrl = safeFetch.finalUrl;

    if (res.status === 304) {
        await res.body?.cancel().catch(() => undefined);
        throttler.recordSuccess(host);
        stats.notModified304 += 1;
        recordStatusAndBytes(stats, host, 304, 0);
        return null;
    }

    if (isRestrictedHttpStatus(res.status, cfg.defaults)) {
        await res.body?.cancel().catch(() => undefined);
        stats.skippedRestrictedHttp += 1;
        recordStatusAndBytes(stats, host, res.status, 0);
        throw new AccessRestrictedError(finalUrl, res.status);
    }

    if (res.status === 429 || res.status === 503) {
        await res.body?.cancel().catch(() => undefined);
        stats.rateLimited += 1;
        recordStatusAndBytes(stats, host, res.status, 0);
        throttler.recordRateLimit(host, res.headers.get('retry-after'));
        stats.finalAdaptiveDelaySecs = throttler.getAdaptiveDelaySecs(host);
        return null;
    }

    if (!res.ok) {
        await res.body?.cancel().catch(() => undefined);
        stats.errors += 1;
        recordStatusAndBytes(stats, host, res.status, 0);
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
    recordStatusAndBytes(stats, host, res.status, bytes.byteLength);
    if (opts.replayCache) {
        const hdrObj: Record<string, string> = {};
        res.headers.forEach((v, k) => {
            hdrObj[k] = v;
        });
        await opts.replayCache.put(url, { finalUrl, status: res.status, headers: hdrObj, bytes });
    }
    return { headers: res.headers, status: res.status, finalUrl, bytes, latencySecs };
}

type QueueNode = PersistedQueueNode;

function evaluateHealthContract(source: AuthorizedWebSource, stats: SourceRunStats): void {
    const totalProduced = stats.collected + stats.attachmentsCollected;
    const allUnchanged = stats.notModified304 + stats.skippedCacheFresh + stats.skippedLastmodOld + stats.unchangedCheckpoint;
    if (
        stats.closeReason !== 'paused' &&
        source.min_items_expected > 0 &&
        totalProduced < source.min_items_expected &&
        allUnchanged === 0
    ) {
        stats.healthWarnings.push(
            `[CONTRACT] Nguồn '${source.id}' chỉ thu được ${totalProduced} mục (< kỳ vọng ${source.min_items_expected}, 0 bản cache/304) — kiểm tra khả năng website đã đổi cấu trúc HTML/API.`,
        );
    }
    if (stats.closeReason !== 'finished' && stats.closeReason !== 'item_count' && stats.closeReason !== 'paused') {
        stats.healthWarnings.push(
            `[CLOSESPIDER] Nguồn '${source.id}' dừng sớm do cầu chì '${stats.closeReason}' (errors=${stats.errors}).`,
        );
    }
}

async function runHttpStyleSource(
    source: AuthorizedWebSource,
    cfg: AuthorizedSourcesConfig,
    checkpoint: RecoverableCheckpoint,
    selectorStore: SelectorSignatureStore,
    replayCache: ResponseReplayCache | null,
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
    const warnedRelocated = new Set<string>();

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

    // Khôi phục hàng đợi chờ (Pause/Resume JSON nguyên tử — KHÔNG dùng pickle) nếu lượt trước bị tạm dừng
    const savedPending = checkpoint.getPendingQueue(source.id);
    if (savedPending.length > 0 && source.mode !== 'json_api' && source.mode !== 'csv_feed') {
        for (const item of savedPending) {
            if (!item || typeof item.url !== 'string') continue;
            const h = sha256Short(canonicalizeUrl(item.url, { stripTracking }));
            if (dedup.has(h)) continue;
            dedup.add(h, source.id);
            queue.push(item);
        }
        stats.resumedFromCheckpoint = true;
    } else if (source.mode === 'sitemap') {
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
                const smFetch = await fetchWithSafeRedirects(smUrl, {
                    headers: { 'User-Agent': cfg.defaults.user_agent, Accept: 'application/xml,text/xml,application/gzip,*/*;q=0.5' },
                    signal: AbortSignal.timeout(cfg.defaults.request_timeout_secs * 1000),
                    maxHops: 4,
                    allowLoopbackForTest: opts._allowLoopbackForTest,
                    maxUrlLength: source.max_url_length,
                    validateHop: (hopUrl) => {
                        const hHost = normalizeHostname(new URL(hopUrl).hostname);
                        return source.allowed_hostnames.includes(hHost)
                            ? { ok: true, reason: '' }
                            : { ok: false, reason: `Sitemap redirect ngoài allowlist: ${hHost}` };
                    },
                });
                if (!smFetch.ok) {
                    stats.skippedAllowlist += 1;
                    continue;
                }
                const r = smFetch.response;
                if (isRestrictedHttpStatus(r.status, cfg.defaults)) {
                    await r.body?.cancel().catch(() => undefined);
                    stats.skippedRestrictedHttp += 1;
                    recordStatusAndBytes(stats, smHost, r.status, 0);
                    throw new AccessRestrictedError(smFetch.finalUrl, r.status);
                }
                if (!r.ok) {
                    await r.body?.cancel().catch(() => undefined);
                    stats.errors += 1;
                    guard.recordError();
                    continue;
                }
                const rawBytes = await readResponseBytesWithLimit(r, smUrl, maxXmlBytes);
                recordStatusAndBytes(stats, smHost, r.status, rawBytes.byteLength);
                // Vá lỗi double-gunzip (học từ Scrapling `_utils.py:18-21`): CHỈ tin magic bytes 0x1f 0x8b,
                // vì `fetch()` có thể đã tự bung `Content-Encoding: gzip` cho URL đuôi `.gz`!
                const plainBytes = isGzipBytes(rawBytes) ? await gunzipWithLimit(rawBytes, maxXmlBytes) : rawBytes;
                const xml = decodeResponseBytes(plainBytes, r.headers.get('content-type') || 'application/xml');
                const parsed = parseSitemapXml(xml, maxXmlBytes, {
                    includeAlternateLinks: source.sitemap_alternate_links,
                });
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
                const rssFetch = await fetchWithSafeRedirects(feedUrl, {
                    headers: { 'User-Agent': cfg.defaults.user_agent, Accept: 'application/rss+xml,application/atom+xml,application/xml,text/xml' },
                    signal: AbortSignal.timeout(cfg.defaults.request_timeout_secs * 1000),
                    maxHops: 4,
                    allowLoopbackForTest: opts._allowLoopbackForTest,
                    maxUrlLength: source.max_url_length,
                    validateHop: (hopUrl) => {
                        const hHost = normalizeHostname(new URL(hopUrl).hostname);
                        return source.allowed_hostnames.includes(hHost)
                            ? { ok: true, reason: '' }
                            : { ok: false, reason: `RSS redirect ngoài allowlist: ${hHost}` };
                    },
                });
                if (!rssFetch.ok) {
                    stats.skippedAllowlist += 1;
                    continue;
                }
                const r = rssFetch.response;
                if (isRestrictedHttpStatus(r.status, cfg.defaults)) {
                    await r.body?.cancel().catch(() => undefined);
                    stats.skippedRestrictedHttp += 1;
                    recordStatusAndBytes(stats, fHost, r.status, 0);
                    throw new AccessRestrictedError(rssFetch.finalUrl, r.status);
                }
                if (!r.ok) {
                    await r.body?.cancel().catch(() => undefined);
                    stats.errors += 1;
                    guard.recordError();
                    continue;
                }
                const rawBytes = await readResponseBytesWithLimit(r, feedUrl, maxXmlBytes);
                recordStatusAndBytes(stats, fHost, r.status, rawBytes.byteLength);
                const plainBytes = isGzipBytes(rawBytes) ? await gunzipWithLimit(rawBytes, maxXmlBytes) : rawBytes;
                const xml = decodeResponseBytes(plainBytes, r.headers.get('content-type') || 'application/xml');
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
                    replayCache,
                    pauseController: opts.pauseController,
                    allowLoopbackForTest: opts._allowLoopbackForTest,
                    testMinDelaySecs: opts._testMinDelaySecs,
                });
                if (!fetched) continue;
                const ct = fetched.headers.get('content-type') || '';
                const text = decodeResponseBytes(fetched.bytes, ct);
                // JsonValidationMiddleware (Scrapy 2.20)
                const parsed = parseAndValidateJsonResponse(text, ct);
                const rows = Array.isArray(parsed)
                    ? parsed
                    : Array.isArray((parsed as Record<string, unknown>).items)
                      ? ((parsed as Record<string, unknown>).items as unknown[])
                      : [parsed];
                const cacheExp = cfg.defaults.respect_http_cache
                    ? parseHttpCacheExpiryMs(fetched.headers.get('cache-control'), fetched.headers.get('expires'))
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
                    const rawTitle = String(rec.title || rec.name || itemUrl).trim();
                    const rawBody = String(rec.content_markdown || rec.content || rec.body || JSON.stringify(rec, null, 2))
                        .trim()
                        .slice(0, cfg.defaults.max_document_chars);
                    const cleanTitleRes = source.sanitize_for_ai ? stripZeroWidthAndControlChars(rawTitle) : { text: rawTitle, removed: 0 };
                    const cleanBodyRes = source.sanitize_for_ai ? stripZeroWidthAndControlChars(rawBody) : { text: rawBody, removed: 0 };
                    stats.invisibleCharsStripped += cleanTitleRes.removed + cleanBodyRes.removed;
                    const title = cleanTitleRes.text.slice(0, 220);
                    const body = cleanBodyRes.text;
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
                        title: title.normalize('NFC'),
                        content_markdown: body.normalize('NFC'),
                        summary_vi: (source.sanitize_for_ai
                            ? stripZeroWidthAndControlChars(String(rec.summary || rec.description || '')).text
                            : String(rec.summary || rec.description || '')
                        )
                            .slice(0, 1200)
                            .normalize('NFC'),
                        target_bucket: source.target_bucket,
                        knowledge_category: source.knowledge_category,
                        published_date: String(rec.published_date || rec.date || '').slice(0, 64),
                        etag: fetched.headers.get('etag') || '',
                        last_modified: fetched.headers.get('last-modified') || '',
                        crawler_mode: 'json_api',
                        confidence_score: 0.85,
                        robots_checked: true,
                        metadata: { endpoint: fetched.finalUrl },
                    });
                    checkpoint.set(uHash, {
                        url: itemUrl,
                        sourceId: source.id,
                        contentHash: cHash,
                        etag: fetched.headers.get('etag') || '',
                        lastModified: fetched.headers.get('last-modified') || '',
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
    } else if (source.mode === 'csv_feed') {
        for (const csvUrl of source.seed_urls) {
            if (opts.pauseController?.pauseRequested) {
                stats.closeReason = 'paused';
                break;
            }
            const reason = guard.shouldClose();
            if (reason) {
                stats.closeReason = reason;
                break;
            }
            if (docs.length >= maxPages) break;
            try {
                const fetched = await fetchPolite(csvUrl, cfg, source, robotsCache, throttler, stats, {
                    maxBytes: maxXmlBytes,
                    accept: 'text/csv,text/plain,application/gzip,*/*;q=0.5',
                    replayCache,
                    pauseController: opts.pauseController,
                    allowLoopbackForTest: opts._allowLoopbackForTest,
                    testMinDelaySecs: opts._testMinDelaySecs,
                });
                if (!fetched) continue;
                const plainBytes = isGzipBytes(fetched.bytes)
                    ? await gunzipWithLimit(fetched.bytes, maxXmlBytes)
                    : fetched.bytes;
                const csvText = decodeResponseBytes(plainBytes, fetched.headers.get('content-type') || 'text/csv');
                const rows = parseCsvFeed(csvText, { delimiter: source.csv_delimiter });
                const cacheExp = cfg.defaults.respect_http_cache
                    ? parseHttpCacheExpiryMs(fetched.headers.get('cache-control'), fetched.headers.get('expires'))
                    : 0;
                for (let idx = 0; idx < rows.length && docs.length < maxPages; idx++) {
                    const rec = rows[idx];
                    const rowUrlRaw = rec.url || rec.link || `${fetched.finalUrl}?row=${idx + 1}`;
                    const itemUrl = canonicalizeUrl(rowUrlRaw, { stripTracking });
                    const chk = isUrlAllowedForSource(itemUrl, cfg, source, {
                        allowLoopbackForTest: opts._allowLoopbackForTest,
                    });
                    if (!chk.ok) {
                        stats.skippedAllowlist += 1;
                        continue;
                    }
                    const rawTitle = (rec.title || rec.name || rec.ten || rec.so_hieu || itemUrl).trim();
                    const rawBody = (
                        rec.content_markdown ||
                        rec.content ||
                        rec.body ||
                        Object.entries(rec)
                            .filter(([, v]) => Boolean(v))
                            .map(([k, v]) => `- **${k}:** ${v}`)
                            .join('\n')
                    )
                        .trim()
                        .slice(0, cfg.defaults.max_document_chars);
                    const ctRes = source.sanitize_for_ai ? stripZeroWidthAndControlChars(rawTitle) : { text: rawTitle, removed: 0 };
                    const cbRes = source.sanitize_for_ai ? stripZeroWidthAndControlChars(rawBody) : { text: rawBody, removed: 0 };
                    stats.invisibleCharsStripped += ctRes.removed + cbRes.removed;
                    if (cbRes.text.length < source.min_markdown_chars) continue;
                    const uHash = sha256Short(itemUrl);
                    const cHash = sha256Short(cbRes.text.replace(/\s+/g, ' ').trim());
                    if (checkpoint.get(uHash)?.contentHash === cHash) {
                        stats.unchangedCheckpoint += 1;
                        continue;
                    }
                    if (!memBudget.tryReserve(Buffer.byteLength(cbRes.text, 'utf8'))) {
                        stats.closeReason = 'memory_budget';
                        break;
                    }
                    docs.push({
                        source_id: source.id,
                        url: itemUrl,
                        title: ctRes.text.slice(0, 220).normalize('NFC'),
                        content_markdown: cbRes.text.normalize('NFC'),
                        summary_vi: (rec.summary || rec.description || rec.trich_yeu || '').slice(0, 1200).normalize('NFC'),
                        target_bucket: source.target_bucket,
                        knowledge_category: source.knowledge_category,
                        published_date: (rec.published_date || rec.date || rec.ngay_ban_hanh || '').slice(0, 64),
                        etag: fetched.headers.get('etag') || '',
                        last_modified: fetched.headers.get('last-modified') || '',
                        crawler_mode: 'csv_feed',
                        confidence_score: 0.84,
                        robots_checked: true,
                        metadata: { endpoint: fetched.finalUrl, row_index: idx + 1 },
                    });
                    checkpoint.set(uHash, {
                        url: itemUrl,
                        sourceId: source.id,
                        contentHash: cHash,
                        etag: fetched.headers.get('etag') || '',
                        lastModified: fetched.headers.get('last-modified') || '',
                        cacheExpiresAtMs: cacheExp || undefined,
                        updatedAt: new Date().toISOString(),
                    });
                    stats.collected += 1;
                    guard.recordItem();
                }
            } catch (err) {
                if (err instanceof ResponseSizeLimitError || err instanceof DecompressionLimitError) {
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
        if (opts.pauseController?.pauseRequested) {
            stats.closeReason = 'paused';
            checkpoint.setPendingQueue(source.id, queue);
            break;
        }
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

        // RFC 9111 Cache-Control / Expires freshness check (bỏ qua nếu đang chạy --dev-cache để debug offline)
        if (!replayCache && cfg.defaults.respect_http_cache && prev?.cacheExpiresAtMs && prev.cacheExpiresAtMs > Date.now()) {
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
                replayCache,
                pauseController: opts.pauseController,
                allowLoopbackForTest: opts._allowLoopbackForTest,
                testMinDelaySecs: opts._testMinDelaySecs,
            });
            if (!fetched) continue;

            const ct = (fetched.headers.get('content-type') || '').toLowerCase();
            const cacheExp = cfg.defaults.respect_http_cache
                ? parseHttpCacheExpiryMs(fetched.headers.get('cache-control'), fetched.headers.get('expires'))
                : 0;
            const etag = fetched.headers.get('etag') || '';
            const lastMod = fetched.headers.get('last-modified') || '';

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
            const extracted = await extractHtmlDocument(html, fetched.finalUrl, {
                sanitizeForAi: source.sanitize_for_ai,
                contentSelector: source.content_selector,
                titleSelector: source.title_selector,
                dateSelector: source.date_selector,
                adaptiveSelectors: source.adaptive_selectors,
                selectorStore,
                sourceId: source.id,
                keepAttachmentExts: source.collect_attachments ? source.allowed_attachment_exts : [],
            });
            stats.hiddenElementsStripped += extracted.removedHiddenCount;
            stats.invisibleCharsStripped += extracted.removedInvisibleChars;
            if (extracted.relocatedFields.length > 0) {
                stats.adaptiveRelocations += extracted.relocatedFields.length;
                for (const fld of extracted.relocatedFields) {
                    if (!warnedRelocated.has(fld)) {
                        warnedRelocated.add(fld);
                        stats.healthWarnings.push(
                            `[ADAPTIVE_RELOCATED] Nguồn '${source.id}' đã tự phục hồi '${fld}' do website đổi cấu trúc DOM — nên rà soát lại selector trong authorized_web_sources.yaml.`,
                        );
                    }
                }
            }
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
            if (opts.pauseController?.forceStop) {
                stats.closeReason = 'paused';
                queue.unshift(node);
                checkpoint.setPendingQueue(source.id, queue);
                break;
            }
            if (err instanceof ResponseSizeLimitError) {
                stats.skippedSizeLimit += 1;
            } else if (!(err instanceof AccessRestrictedError)) {
                stats.errors += 1;
                guard.recordError();
            }
        }
    }

    if (stats.closeReason === 'paused') {
        checkpoint.setPendingQueue(source.id, queue);
    } else {
        checkpoint.setPendingQueue(source.id, []);
    }

    evaluateHealthContract(source, stats);
    return { docs, attachments, stats };
}

async function runPlaywrightCrawleeSource(
    source: AuthorizedWebSource,
    cfg: AuthorizedSourcesConfig,
    checkpoint: RecoverableCheckpoint,
    selectorStore: SelectorSignatureStore,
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
    const blockedDomainSet = new Set(source.blocked_resource_domains || []);
    const routedPages = new WeakSet<object>();
    const warnedRelocated = new Set<string>();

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

    const mutexPath = path.resolve(opts.storageDir, '..', '..', '..', 'data', '.resource_mutex.json');
    const releaseMutex = await tryAcquirePlaywrightMutex(mutexPath);
    if (!releaseMutex) {
        stats.note =
            'Tạm hoãn mode `playwright` do khóa loại trừ RAM/VRAM (`ollama` đang giữ `.resource_mutex.json` — bảo vệ laptop 16 GB RAM).';
        return { docs, attachments, stats };
    }

    let PlaywrightCrawlerCtor: new (options: Record<string, unknown>) => { run: (urls: string[]) => Promise<void> };
    try {
        const modName = 'crawlee';
        const mod = (await import(modName)) as { PlaywrightCrawler?: typeof PlaywrightCrawlerCtor };
        if (!mod.PlaywrightCrawler) throw new Error('PlaywrightCrawler missing');
        PlaywrightCrawlerCtor = mod.PlaywrightCrawler;
    } catch {
        await releaseMutex();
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
            async (ctx: {
                page: {
                    setExtraHTTPHeaders: (h: Record<string, string>) => Promise<void>;
                    route?: (
                        pattern: string,
                        handler: (route: {
                            request: () => { resourceType: () => string; url: () => string };
                            abort: () => Promise<void>;
                            continue: () => Promise<void>;
                        }) => Promise<void>,
                    ) => Promise<void>;
                };
                request: { url: string };
            }) => {
                // Chặn tài nguyên phụ (image/font/media/stylesheet/beacon) để tiết kiệm 60–85% băng thông
                if ((source.disable_resources || blockedDomainSet.size > 0) && typeof ctx.page.route === 'function' && !routedPages.has(ctx.page)) {
                    routedPages.add(ctx.page);
                    await ctx.page.route('**/*', async (route) => {
                        const r = route.request();
                        if (source.disable_resources && EXTRA_RESOURCE_TYPES.has(r.resourceType())) {
                            await route.abort();
                            return;
                        }
                        if (blockedDomainSet.size > 0) {
                            try {
                                const h = new URL(r.url()).hostname;
                                if (isDomainInSuffixSet(h, blockedDomainSet)) {
                                    await route.abort();
                                    return;
                                }
                            } catch {
                                // bỏ qua URL đặc biệt
                            }
                        }
                        await route.continue();
                    });
                }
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
            page: {
                content: () => Promise<string>;
                evaluate?: (script: string) => Promise<unknown>;
                waitForTimeout?: (ms: number) => Promise<void>;
            };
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
            const loadedHost = normalizeHostname(new URL(loaded).hostname);
            if (isRestrictedHttpStatus(status, cfg.defaults)) {
                stats.skippedRestrictedHttp += 1;
                recordStatusAndBytes(stats, loadedHost, status, 0);
                return;
            }
            stats.fetched += 1;
            const html = await getPageContentWithShadow(ctx.page, { pierceShadow: source.pierce_shadow_dom });
            recordStatusAndBytes(stats, loadedHost, status, Buffer.byteLength(html, 'utf8'));
            const extracted = await extractHtmlDocument(html, loaded, {
                sanitizeForAi: source.sanitize_for_ai,
                contentSelector: source.content_selector,
                titleSelector: source.title_selector,
                dateSelector: source.date_selector,
                adaptiveSelectors: source.adaptive_selectors,
                selectorStore,
                sourceId: source.id,
                keepAttachmentExts: source.collect_attachments ? source.allowed_attachment_exts : [],
            });
            stats.hiddenElementsStripped += extracted.removedHiddenCount;
            stats.invisibleCharsStripped += extracted.removedInvisibleChars;
            if (extracted.relocatedFields.length > 0) {
                stats.adaptiveRelocations += extracted.relocatedFields.length;
                for (const fld of extracted.relocatedFields) {
                    if (!warnedRelocated.has(fld)) {
                        warnedRelocated.add(fld);
                        stats.healthWarnings.push(
                            `[ADAPTIVE_RELOCATED] Nguồn '${source.id}' đã tự phục hồi '${fld}' (Playwright).`,
                        );
                    }
                }
            }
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

    try {
        await crawler.run(allowedSeeds);
    } finally {
        await releaseMutex();
    }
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
            paused: false,
            devCacheEnabled: Boolean(opts.devCache),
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
    const selectorStore = new SelectorSignatureStore(opts.storageDir);
    await selectorStore.load();
    const replayCache = opts.devCache ? new ResponseReplayCache(opts.storageDir) : null;

    const robotsCache = new RobotsCache(cfg.defaults.user_agent, cfg.defaults.request_timeout_secs * 1000, {
        allowLoopbackForTest: opts._allowLoopbackForTest,
    });
    // Pre-warm robots.txt song song cho tất cả origin hợp lệ (chỉ khi không chạy thuần từ dev-cache)
    if (!replayCache) {
        const safeSeeds = activeSources
            .flatMap((s) => s.seed_urls)
            .filter((u) => isSafePublicUrl(u, { allowLoopbackForTest: opts._allowLoopbackForTest }).ok);
        await robotsCache.prefetch(safeSeeds);
    }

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
        if (opts.pauseController?.pauseRequested) break;
        const maxPages = opts.maxPagesOverride ? Math.max(1, Math.min(opts.maxPagesOverride, src.max_pages)) : src.max_pages;
        const { docs, attachments, stats } =
            src.mode === 'playwright'
                ? await runPlaywrightCrawleeSource(src, cfg, checkpoint, selectorStore, robotsCache, throttler, memBudget, maxPages, opts)
                : await runHttpStyleSource(src, cfg, checkpoint, selectorStore, replayCache, robotsCache, throttler, dedup, memBudget, maxPages, opts);
        allDocs.push(...docs);
        allAttachments.push(...attachments);
        sourceStats.push(stats);
        allWarnings.push(...stats.healthWarnings);
    }

    const paused = Boolean(opts.pauseController?.pauseRequested || sourceStats.some((s) => s.closeReason === 'paused'));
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
        await selectorStore.save();
    }

    return {
        workerRunId,
        startedAt,
        finishedAt: new Date().toISOString(),
        allowlistEnabled: true,
        paused,
        devCacheEnabled: Boolean(opts.devCache),
        sourceStats,
        collectedCount: allDocs.length,
        attachmentsCollectedCount: allAttachments.length,
        healthWarnings: allWarnings,
        submitSummary,
    };
}
