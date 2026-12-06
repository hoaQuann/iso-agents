/**
 * Các mẫu điều phối, kiểm soát RAM, ngắt mạch & phân loại lỗi kết hợp Crawlee v4.0.0 + Scrapy v2.20.0:
 * 1. Error taxonomy (`NonRetryableError`, `AccessRestrictedError`, `AfterCommitError`,
 *    `ResponseSizeLimitError`, `DecompressionLimitError`, `JsonValidationError`).
 * 2. `TwoGenerationDedupCache` (Crawlee v4): cache chống trùng URL O(1) 2 thế hệ (không false hit).
 * 3. `PerDomainThrottler` (Crawlee v4 + Scrapy `AutoThrottle` bất đối xứng + wall-clock `_delay_deadline`).
 * 4. `ResponseMemoryBudget` (Scrapy 2.20 `RESPONSE_MAX_ACTIVE_SIZE`, vá CVE-2017-14158).
 * 5. `CloseSpiderGuard` (Scrapy `CloseSpider`: 4 cầu chì cứng cho vận hành 24/7).
 * 6. `parseHttpCacheExpiryMs` (Scrapy `HttpCache` / RFC 9111 `Cache-Control` + `Expires`).
 */

import { normalizeHostname } from './policy.ts';

export class NonRetryableError extends Error {
    constructor(message: string) {
        super(message);
        this.name = 'NonRetryableError';
    }
}

/** Tài nguyên yêu cầu đăng nhập / bị giới hạn truy cập (HTTP 401/403/407/451) — DỪNG NGAY, không bypass. */
export class AccessRestrictedError extends NonRetryableError {
    readonly statusCode: number;
    constructor(url: string, statusCode: number) {
        super(`Bỏ qua tài nguyên hạn chế truy cập (HTTP ${statusCode}): ${url}`);
        this.name = 'AccessRestrictedError';
        this.statusCode = statusCode;
    }
}

/** Lỗi xảy ra sau khi dữ liệu đã commit sang Staging API — không retry để tránh nhân đôi bản ghi. */
export class AfterCommitError extends NonRetryableError {
    constructor(message: string) {
        super(message);
        this.name = 'AfterCommitError';
    }
}

/** Ngắt stream giữa dòng khi vượt trần dung lượng (kiểu `bytes_received` / `DOWNLOAD_MAXSIZE` của Scrapy). */
export class ResponseSizeLimitError extends NonRetryableError {
    readonly maxBytes: number;
    constructor(url: string, maxBytes: number) {
        super(`Hủy tải giữa dòng do vượt trần ${maxBytes} bytes: ${url}`);
        this.name = 'ResponseSizeLimitError';
        this.maxBytes = maxBytes;
    }
}

/** Chặn gzip bomb / XML entity bomb (`<!DOCTYPE`/`<!ENTITY` hoặc vượt trần sau giải nén). */
export class DecompressionLimitError extends NonRetryableError {
    constructor(message: string) {
        super(message);
        this.name = 'DecompressionLimitError';
    }
}

/** `JsonValidationMiddleware` (Scrapy 2.20): phản hồi API HTTP 200 nhưng body không phải JSON hợp lệ. */
export class JsonValidationError extends NonRetryableError {
    constructor(message: string) {
        super(message);
        this.name = 'JsonValidationError';
    }
}

export class TwoGenerationDedupCache {
    #current = new Map<string, string>();
    #previous = new Map<string, string>();
    readonly #generationSize: number;

    constructor(maxEntries = 100_000) {
        this.#generationSize = Math.max(1, Math.ceil(maxEntries / 2));
    }

    has(key: string): boolean {
        return this.#current.has(key) || this.#previous.has(key);
    }

    get(key: string): string | null {
        return this.#current.get(key) ?? this.#previous.get(key) ?? null;
    }

    add(key: string, value = '1'): void {
        if (this.#current.size >= this.#generationSize && !this.#current.has(key)) {
            this.#previous = this.#current;
            this.#current = new Map();
        }
        this.#current.set(key, value);
    }

    get size(): number {
        return this.#current.size + this.#previous.size;
    }

    clear(): void {
        this.#current = new Map();
        this.#previous = new Map();
    }
}

export interface PersistedDomainDeadline {
    nextAllowedAtMs: number;
    backoffSecs: number;
    adaptiveDelaySecs: number;
}

interface DomainState {
    nextAllowedAtMs: number;
    backoffSecs: number;
    adaptiveDelaySecs: number;
    chain: Promise<void>;
}

/**
 * Điều tiết tốc độ riêng từng hostname:
 * - Cô lập theo domain (Crawlee `ThrottlingRequestManager`).
 * - **AutoThrottle bất đối xứng** (Scrapy `extensions/throttle.py`):
 *   `target = latency / targetConcurrency`, `next = max(target, (old + target) / 2)`.
 *   Tăng delay *ngay lập tức* khi server đích chậm, giảm *từ từ* khi server khỏe lại.
 * - **Wall-clock `_delay_deadline`** (Scrapy `core/downloader`): xuất/nhập mốc thời gian thực vào checkpoint.
 */
export class PerDomainThrottler {
    #states = new Map<string, DomainState>();
    readonly #defaultMinDelaySecs: number;
    readonly #maxDelaySecs: number;

    constructor(defaultMinDelaySecs = 2.0, maxDelaySecs = 60.0) {
        this.#defaultMinDelaySecs = Math.max(0, defaultMinDelaySecs);
        this.#maxDelaySecs = Math.max(this.#defaultMinDelaySecs, maxDelaySecs);
    }

    #get(host: string): DomainState {
        const key = normalizeHostname(host);
        let st = this.#states.get(key);
        if (!st) {
            st = {
                nextAllowedAtMs: 0,
                backoffSecs: 0,
                adaptiveDelaySecs: this.#defaultMinDelaySecs,
                chain: Promise.resolve(),
            };
            this.#states.set(key, st);
        }
        return st;
    }

    getAdaptiveDelaySecs(host: string): number {
        return this.#get(host).adaptiveDelaySecs;
    }

    importDeadlines(saved: Record<string, PersistedDomainDeadline> | undefined, nowMs = Date.now()): void {
        if (!saved || typeof saved !== 'object') return;
        for (const [host, rec] of Object.entries(saved)) {
            if (!rec || typeof rec !== 'object') continue;
            const st = this.#get(host);
            if (Number.isFinite(rec.nextAllowedAtMs) && rec.nextAllowedAtMs > nowMs) {
                // Giới hạn mốc khôi phục <= maxDelaySecs * 2 để tránh kẹt lâu nếu đồng hồ lệch
                st.nextAllowedAtMs = Math.min(rec.nextAllowedAtMs, nowMs + this.#maxDelaySecs * 2000);
            }
            if (Number.isFinite(rec.backoffSecs) && rec.backoffSecs >= 0) {
                st.backoffSecs = Math.min(this.#maxDelaySecs * 2, rec.backoffSecs);
            }
            if (Number.isFinite(rec.adaptiveDelaySecs) && rec.adaptiveDelaySecs >= 0) {
                st.adaptiveDelaySecs = Math.max(
                    this.#defaultMinDelaySecs,
                    Math.min(this.#maxDelaySecs, rec.adaptiveDelaySecs),
                );
            }
        }
    }

    exportDeadlines(nowMs = Date.now()): Record<string, PersistedDomainDeadline> {
        const out: Record<string, PersistedDomainDeadline> = {};
        for (const [host, st] of this.#states.entries()) {
            if (st.nextAllowedAtMs > nowMs || st.backoffSecs > 0 || st.adaptiveDelaySecs > this.#defaultMinDelaySecs) {
                out[host] = {
                    nextAllowedAtMs: st.nextAllowedAtMs,
                    backoffSecs: st.backoffSecs,
                    adaptiveDelaySecs: Number(st.adaptiveDelaySecs.toFixed(3)),
                };
            }
        }
        return out;
    }

    async acquire(host: string, minDelaySecs?: number): Promise<void> {
        const st = this.#get(host);
        const floorSecs = minDelaySecs !== undefined ? Math.max(0, minDelaySecs) : this.#defaultMinDelaySecs;

        const turn = st.chain.then(async () => {
            const now = Date.now();
            const waitMs = Math.max(0, st.nextAllowedAtMs - now);
            if (waitMs > 0) {
                await new Promise((r) => setTimeout(r, waitMs));
            }
            const effectiveSecs =
                minDelaySecs === 0
                    ? st.backoffSecs
                    : Math.max(floorSecs, st.adaptiveDelaySecs, st.backoffSecs);
            st.nextAllowedAtMs = Date.now() + effectiveSecs * 1000;
        });
        st.chain = turn.catch(() => undefined);
        await turn;
    }

    /** Công thức AutoThrottle bất đối xứng trích trực tiếp từ `scrapy/extensions/throttle.py`. */
    recordResponseLatency(
        host: string,
        latencySecs: number,
        opts?: { minDelaySecs?: number; maxDelaySecs?: number; targetConcurrency?: number; status?: number },
    ): number {
        const st = this.#get(host);
        const minD = Math.max(0, opts?.minDelaySecs ?? this.#defaultMinDelaySecs);
        const maxD = Math.max(minD, opts?.maxDelaySecs ?? this.#maxDelaySecs);
        const targetConc = Math.max(0.25, opts?.targetConcurrency ?? 1.0);
        const targetDelay = Math.max(0, latencySecs) / targetConc;

        let nextDelay = (st.adaptiveDelaySecs + targetDelay) / 2.0;
        // Tăng ngay khi targetDelay > old delay (phản ứng nhanh khi server bắt đầu nặng tải)
        nextDelay = Math.max(targetDelay, nextDelay);
        nextDelay = Math.max(minD, Math.min(maxD, nextDelay));

        // Không giảm delay nếu response là lỗi HTTP != 200 (đúng quy tắc Scrapy)
        if ((opts?.status ?? 200) !== 200 && nextDelay < st.adaptiveDelaySecs) {
            return st.adaptiveDelaySecs;
        }
        st.adaptiveDelaySecs = nextDelay;
        st.backoffSecs = 0;
        return nextDelay;
    }

    recordSuccess(host: string): void {
        this.#get(host).backoffSecs = 0;
    }

    recordRateLimit(host: string, retryAfterHeader?: string | null, nowMs = Date.now()): number {
        const st = this.#get(host);
        const parsedRetry = parseRetryAfterSecs(retryAfterHeader, nowMs);
        const cap = Math.max(this.#maxDelaySecs, 120);
        if (parsedRetry !== null && parsedRetry > 0) {
            st.backoffSecs = Math.min(cap, parsedRetry);
        } else {
            st.backoffSecs = Math.min(cap, st.backoffSecs > 0 ? st.backoffSecs * 2 : 5);
        }
        // Không bao giờ hạ adaptiveDelay khi bị rate-limit (block_backoff giống Scrapling)
        const nextAdaptive = Math.min(
            this.#maxDelaySecs,
            Math.max(st.adaptiveDelaySecs * 2, st.backoffSecs > 0 ? Math.min(st.backoffSecs, this.#maxDelaySecs) : 0),
        );
        st.adaptiveDelaySecs = Math.max(st.adaptiveDelaySecs, nextAdaptive);
        st.nextAllowedAtMs = Math.max(st.nextAllowedAtMs, nowMs + st.backoffSecs * 1000);
        return st.backoffSecs;
    }
}

/**
 * Phân tích header `Retry-After` theo RFC 9110 §5.6.7 (học từ `scrapling/spiders/throttle.py`):
 * hỗ trợ cả số giây (`"120"`) lẫn HTTP-date (`"Wed, 21 Oct 2026 07:28:00 GMT"` hoặc asctime UTC).
 */
export function parseRetryAfterSecs(headerValue: string | null | undefined, nowMs = Date.now()): number | null {
    const raw = String(headerValue || '').trim();
    if (!raw) return null;

    if (/^[+-]?\d+(?:\.\d+)?$/.test(raw)) {
        const secs = Number(raw);
        if (Number.isFinite(secs)) return Math.max(0, secs);
    }

    // HTTP-date (RFC 9110): nếu là asctime thiếu múi giờ thì xem là UTC
    const hasTz = /(?:GMT|UTC|[+-]\d{2}:?\d{2}|Z)$/i.test(raw);
    const parsedMs = Date.parse(hasTz ? raw : `${raw} GMT`);
    if (Number.isFinite(parsedMs)) {
        return Math.max(0, (parsedMs - nowMs) / 1000);
    }
    return null;
}

/** Trần tổng dung lượng response/attachment đang giữ trong RAM (kiểu `RESPONSE_MAX_ACTIVE_SIZE` của Scrapy 2.20). */
export class ResponseMemoryBudget {
    readonly #maxBytes: number;
    #activeBytes = 0;

    constructor(maxBytes: number) {
        this.#maxBytes = Math.max(1024, Math.floor(maxBytes));
    }

    tryReserve(bytes: number): boolean {
        const n = Math.max(0, Math.floor(bytes));
        if (this.#activeBytes + n > this.#maxBytes) return false;
        this.#activeBytes += n;
        return true;
    }

    release(bytes: number): void {
        this.#activeBytes = Math.max(0, this.#activeBytes - Math.max(0, Math.floor(bytes)));
    }

    reset(): void {
        this.#activeBytes = 0;
    }

    get activeBytes(): number {
        return this.#activeBytes;
    }

    get maxBytes(): number {
        return this.#maxBytes;
    }
}

export type CloseSpiderReason =
    | 'finished'
    | 'timeout'
    | 'timeout_no_item'
    | 'error_count'
    | 'item_count'
    | 'memory_budget'
    | 'paused';

/** 4 cầu chì ngắt mạch cứng cho vận hành 24/7 (rút từ `scrapy/extensions/closespider.py`). */
export class CloseSpiderGuard {
    readonly #startedAtMs: number;
    #lastItemAtMs: number;
    #errorCount = 0;
    #itemCount = 0;
    readonly #maxRunMs: number;
    readonly #timeoutNoItemMs: number;
    readonly #maxErrorCount: number;
    readonly #maxItems: number;

    constructor(opts: {
        maxRunSecs: number;
        timeoutNoItemSecs: number;
        maxErrorCount: number;
        maxItems?: number;
        nowMs?: number;
    }) {
        const now = opts.nowMs ?? Date.now();
        this.#startedAtMs = now;
        this.#lastItemAtMs = now;
        this.#maxRunMs = Math.max(1000, opts.maxRunSecs * 1000);
        this.#timeoutNoItemMs = Math.max(1000, opts.timeoutNoItemSecs * 1000);
        this.#maxErrorCount = Math.max(1, opts.maxErrorCount);
        this.#maxItems = opts.maxItems && opts.maxItems > 0 ? opts.maxItems : Number.POSITIVE_INFINITY;
    }

    recordItem(nowMs = Date.now()): void {
        this.#itemCount += 1;
        this.#lastItemAtMs = nowMs;
    }

    recordError(): void {
        this.#errorCount += 1;
    }

    shouldClose(nowMs = Date.now()): CloseSpiderReason | null {
        if (this.#itemCount >= this.#maxItems) return 'item_count';
        if (this.#errorCount >= this.#maxErrorCount) return 'error_count';
        if (nowMs - this.#startedAtMs >= this.#maxRunMs) return 'timeout';
        if (nowMs - this.#lastItemAtMs >= this.#timeoutNoItemMs) return 'timeout_no_item';
        return null;
    }
}

/** Phân tích RFC 9111 `Cache-Control` (`max-age`/`s-maxage`/`no-store`/`no-cache`) và `Expires`. */
export function parseHttpCacheExpiryMs(
    cacheControlHeader: string | null | undefined,
    expiresHeader: string | null | undefined,
    nowMs = Date.now(),
): number {
    const cc = String(cacheControlHeader || '').toLowerCase();
    if (cc.includes('no-store') || cc.includes('no-cache') || cc.includes('must-revalidate')) {
        return 0;
    }
    const maxAgeM = /(?:s-maxage|max-age)\s*=\s*(\d+)/.exec(cc);
    if (maxAgeM) {
        const secs = Number(maxAgeM[1]);
        if (Number.isFinite(secs) && secs > 0) {
            // Chặn tối đa 7 ngày để không bỏ lỡ cập nhật văn bản mới quá lâu
            return nowMs + Math.min(secs, 7 * 86400) * 1000;
        }
        return 0;
    }
    if (expiresHeader) {
        const parsed = Date.parse(expiresHeader);
        if (Number.isFinite(parsed) && parsed > nowMs) {
            return Math.min(parsed, nowMs + 7 * 86400 * 1000);
        }
    }
    return 0;
}
