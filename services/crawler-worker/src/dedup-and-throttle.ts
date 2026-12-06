/**
 * Các mẫu điều phối & phân loại lỗi rút trực tiếp từ Crawlee v4.0.0:
 * 1. Error taxonomy (`NonRetryableError`, `AccessRestrictedError`, `AfterCommitError`).
 * 2. `TwoGenerationDedupCache`: cache chống trùng URL O(1) 2 thế hệ (không bao giờ gây false hit).
 * 3. `PerDomainThrottler`: pacing độc lập theo từng hostname + backoff khi gặp 429/503.
 */

import { normalizeHostname } from './policy.ts';

/** Lỗi không được retry (sai allowlist, robots.txt disallow, schema hỏng, v.v.). */
export class NonRetryableError extends Error {
    constructor(message: string) {
        super(message);
        this.name = 'NonRetryableError';
    }
}

/** Tài nguyên yêu cầu đăng nhập / bị giới hạn truy cập (HTTP 401/403/407/451) — DỪNG NGAY, không cố vượt qua. */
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

/**
 * Bounded 2-generation deduplication cache (mô phỏng `RequestDeduplicationCache` của Crawlee v4).
 * Khi `#current` đạt `size / 2` thì chuyển sang `#previous` và vứt thế hệ cũ nhất trong O(1).
 * Đảm bảo không bao giờ tạo *false hit* (không bỏ sót URL mới).
 */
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

interface DomainState {
    nextAllowedAtMs: number;
    backoffSecs: number;
    chain: Promise<void>;
}

/**
 * Điều tiết tốc độ truy vấn riêng từng hostname (mô phỏng `ThrottlingRequestManager` của Crawlee v4).
 * Một domain phản hồi chậm / `429` / `503` chỉ tự backoff riêng nó, không làm kẹt domain khác.
 */
export class PerDomainThrottler {
    #states = new Map<string, DomainState>();
    readonly #defaultMinDelayMs: number;
    readonly #maxBackoffSecs: number;

    constructor(defaultMinDelaySecs = 2.0, maxBackoffSecs = 120) {
        this.#defaultMinDelayMs = Math.max(0, defaultMinDelaySecs * 1000);
        this.#maxBackoffSecs = Math.max(5, maxBackoffSecs);
    }

    #get(host: string): DomainState {
        const key = normalizeHostname(host);
        let st = this.#states.get(key);
        if (!st) {
            st = { nextAllowedAtMs: 0, backoffSecs: 0, chain: Promise.resolve() };
            this.#states.set(key, st);
        }
        return st;
    }

    async acquire(host: string, minDelaySecs?: number): Promise<void> {
        const st = this.#get(host);
        const delayMs = minDelaySecs !== undefined ? Math.max(0, minDelaySecs * 1000) : this.#defaultMinDelayMs;

        const turn = st.chain.then(async () => {
            const now = Date.now();
            const waitMs = Math.max(0, st.nextAllowedAtMs - now);
            if (waitMs > 0) {
                await new Promise((r) => setTimeout(r, waitMs));
            }
            const extraBackoffMs = st.backoffSecs * 1000;
            st.nextAllowedAtMs = Date.now() + Math.max(delayMs, extraBackoffMs);
        });
        st.chain = turn.catch(() => undefined);
        await turn;
    }

    recordSuccess(host: string): void {
        const st = this.#get(host);
        st.backoffSecs = 0;
    }

    recordRateLimit(host: string, retryAfterHeader?: string | null): number {
        const st = this.#get(host);
        const parsedRetry = retryAfterHeader ? Number(retryAfterHeader) : NaN;
        if (Number.isFinite(parsedRetry) && parsedRetry > 0) {
            st.backoffSecs = Math.min(this.#maxBackoffSecs, parsedRetry);
        } else {
            st.backoffSecs = Math.min(this.#maxBackoffSecs, st.backoffSecs > 0 ? st.backoffSecs * 2 : 5);
        }
        st.nextAllowedAtMs = Math.max(st.nextAllowedAtMs, Date.now() + st.backoffSecs * 1000);
        return st.backoffSecs;
    }
}
