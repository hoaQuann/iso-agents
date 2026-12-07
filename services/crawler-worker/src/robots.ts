/**
 * Bộ đọc & kiểm tra `robots.txt` nhẹ, thuần Node Fetch (Crawlee v4 + Scrapling v0.5.2):
 * - Gỡ UTF-8 BOM (`\uFEFF`) đầu tệp để không bỏ sót dòng `User-agent: *` đầu tiên trên cổng IIS/Windows.
 * - Hỗ trợ `User-agent`, `Allow`, `Disallow` (ưu tiên mẫu dài nhất), `Crawl-delay`, `Request-rate` (`req/period[s|m|h]`), `Sitemap`.
 * - In-flight promise lock per-origin + `prefetch()` song song tránh fetch trùng `GET /robots.txt`.
 */

import { normalizeHostname } from './policy.ts';

interface Rule {
    allow: boolean;
    pattern: string;
}

export interface ParsedRobotsTxt {
    origin: string;
    fetchedStatus: number;
    crawlDelaySecs: number;
    requestRateDelaySecs: number;
    sitemaps: string[];
    isAllowed: (url: string) => boolean;
}

function parseRequestRateDelaySecs(rawVal: string): number {
    // Ví dụ: "1/5", "6/1m", "120/1h", "1/5 0100-0800"
    const m = /^(\d+)\s*\/\s*(\d+(?:\.\d+)?)\s*([smh])?/i.exec(rawVal.trim());
    if (!m) return 0;
    const reqs = Number(m[1]);
    const period = Number(m[2]);
    if (!Number.isFinite(reqs) || reqs <= 0 || !Number.isFinite(period) || period <= 0) return 0;
    const unit = (m[3] || 's').toLowerCase();
    const mult = unit === 'h' ? 3600 : unit === 'm' ? 60 : 1;
    return Math.min(60, (period * mult) / reqs);
}

function escapeRegex(s: string): string {
    return s.replace(/[.+?^${}()|[\]\\]/g, '\\$&');
}

function matchRobotsPath(pathWithQuery: string, rulePattern: string): boolean {
    if (!rulePattern) return false;
    const anchoredEnd = rulePattern.endsWith('$');
    const core = anchoredEnd ? rulePattern.slice(0, -1) : rulePattern;
    const regexStr = '^' + core.split('*').map(escapeRegex).join('.*') + (anchoredEnd ? '$' : '');
    try {
        return new RegExp(regexStr).test(pathWithQuery);
    } catch {
        return pathWithQuery.startsWith(rulePattern);
    }
}

export function parseRobotsTxt(
    body: string,
    origin: string,
    userAgent: string,
    fetchedStatus = 200,
): ParsedRobotsTxt {
    const uaToken = (userAgent.split(/[\/\s(]/)[0] || '*').toLowerCase();
    // Gỡ UTF-8 BOM nếu có (nhiều server IIS / .gov.vn xuất robots.txt kèm BOM làm ẩn dòng User-agent đầu tiên)
    const cleanBody = String(body || '').replace(/^\uFEFF/, '');
    const lines = cleanBody.split(/\r?\n/);

    interface Group {
        agents: string[];
        rules: Rule[];
        crawlDelay: number;
        requestRateDelay: number;
    }

    const groups: Group[] = [];
    let current: Group | null = null;
    let seenDirectiveInGroup = false;
    const sitemaps: string[] = [];

    for (const rawLine of lines) {
        const line = rawLine.replace(/#.*$/, '').trim();
        if (!line) continue;
        const colon = line.indexOf(':');
        if (colon === -1) continue;
        const key = line.slice(0, colon).trim().toLowerCase();
        const val = line.slice(colon + 1).trim();

        if (key === 'sitemap' && /^https?:\/\//i.test(val)) {
            sitemaps.push(val);
            continue;
        }
        if (key === 'user-agent') {
            if (!current || seenDirectiveInGroup) {
                current = { agents: [], rules: [], crawlDelay: 0, requestRateDelay: 0 };
                groups.push(current);
                seenDirectiveInGroup = false;
            }
            current.agents.push(val.toLowerCase());
            continue;
        }
        if (!current) continue;
        seenDirectiveInGroup = true;
        if (key === 'disallow') {
            if (val) current.rules.push({ allow: false, pattern: val });
        } else if (key === 'allow') {
            if (val) current.rules.push({ allow: true, pattern: val });
        } else if (key === 'crawl-delay') {
            const parsed = Number(val);
            if (Number.isFinite(parsed) && parsed > 0) {
                current.crawlDelay = Math.min(60, parsed);
            }
        } else if (key === 'request-rate') {
            const rateDelay = parseRequestRateDelaySecs(val);
            if (rateDelay > 0) {
                current.requestRateDelay = Math.max(current.requestRateDelay, rateDelay);
            }
        }
    }

    // Chọn nhóm khớp User-Agent cụ thể trước; nếu không có thì dùng `*`
    const specific = groups.filter((g) => g.agents.some((a) => a !== '*' && uaToken.includes(a)));
    const wildcard = groups.filter((g) => g.agents.includes('*'));
    const activeGroups = specific.length > 0 ? specific : wildcard;

    const rules = activeGroups.flatMap((g) => g.rules);
    const rawCrawlDelay = activeGroups.reduce((mx, g) => Math.max(mx, g.crawlDelay), 0);
    const requestRateDelaySecs = activeGroups.reduce((mx, g) => Math.max(mx, g.requestRateDelay), 0);
    const crawlDelaySecs = Math.max(rawCrawlDelay, requestRateDelaySecs);

    // Chặn an toàn nếu origin của robots.txt khác scheme http(s)
    const cleanOriginHost = normalizeHostname(new URL(origin).hostname);

    return {
        origin,
        fetchedStatus,
        crawlDelaySecs,
        requestRateDelaySecs,
        sitemaps: Array.from(new Set(sitemaps)).filter((sm) => {
            try {
                const u = new URL(sm);
                return (u.protocol === 'http:' || u.protocol === 'https:') && normalizeHostname(u.hostname) === cleanOriginHost;
            } catch {
                return false;
            }
        }),
        isAllowed(rawUrl: string): boolean {
            try {
                const u = new URL(rawUrl);
                const target = `${u.pathname || '/'}${u.search || ''}`;
                let bestLen = -1;
                let bestAllow = true;
                for (const r of rules) {
                    if (matchRobotsPath(target, r.pattern)) {
                        const len = r.pattern.length;
                        if (len > bestLen || (len === bestLen && r.allow)) {
                            bestLen = len;
                            bestAllow = r.allow;
                        }
                    }
                }
                return bestAllow;
            } catch {
                return false;
            }
        },
    };
}

import { isSafePublicUrlWithDns, type DnsLookupFn } from './policy.ts';

export class RobotsCache {
    #cache = new Map<string, ParsedRobotsTxt>();
    #inflight = new Map<string, Promise<ParsedRobotsTxt>>();
    readonly #userAgent: string;
    readonly #timeoutMs: number;
    readonly #allowLoopbackForTest: boolean;
    readonly #dnsLookup?: DnsLookupFn;

    constructor(
        userAgent: string,
        timeoutMs = 10_000,
        options?: { allowLoopbackForTest?: boolean; dnsLookup?: DnsLookupFn },
    ) {
        this.#userAgent = userAgent;
        this.#timeoutMs = timeoutMs;
        this.#allowLoopbackForTest = Boolean(options?.allowLoopbackForTest);
        this.#dnsLookup = options?.dnsLookup;
    }

    async prefetch(urls: string[]): Promise<void> {
        const distinctOrigins = new Map<string, string>();
        for (const u of urls) {
            try {
                const parsed = new URL(u);
                if ((parsed.protocol === 'http:' || parsed.protocol === 'https:') && !distinctOrigins.has(parsed.origin)) {
                    distinctOrigins.set(parsed.origin, `${parsed.origin}/`);
                }
            } catch {
                // bỏ qua URL không hợp lệ
            }
        }
        await Promise.allSettled(Array.from(distinctOrigins.values()).map((u) => this.getForUrl(u)));
    }

    async getForUrl(rawUrl: string): Promise<ParsedRobotsTxt> {
        const origin = new URL(rawUrl).origin;
        const cached = this.#cache.get(origin);
        if (cached) return cached;

        const existing = this.#inflight.get(origin);
        if (existing) return existing;

        const pending = this.#fetchOrigin(origin).finally(() => {
            this.#inflight.delete(origin);
        });
        this.#inflight.set(origin, pending);
        return pending;
    }

    async #fetchOrigin(origin: string): Promise<ParsedRobotsTxt> {
        const robotsUrl = `${origin}/robots.txt`;
        const initialHost = normalizeHostname(new URL(origin).hostname);
        const allowLoopback = this.#allowLoopbackForTest || initialHost === '127.0.0.1' || initialHost === '::1';
        try {
            let currentUrl = robotsUrl;
            let res: Response | null = null;
            for (let hop = 0; hop <= 4; hop += 1) {
                const safe = await isSafePublicUrlWithDns(currentUrl, {
                    allowLoopbackForTest: allowLoopback,
                    dnsLookup: this.#dnsLookup,
                });
                if (!safe.ok) {
                    const denyAll = parseRobotsTxt('User-agent: *\nDisallow: /\n', origin, this.#userAgent, 0);
                    this.#cache.set(origin, denyAll);
                    return denyAll;
                }
                const r = await fetch(currentUrl, {
                    headers: { 'User-Agent': this.#userAgent, Accept: 'text/plain,*/*;q=0.5' },
                    redirect: 'manual',
                    signal: AbortSignal.timeout(this.#timeoutMs),
                });
                if (r.status >= 300 && r.status < 400 && r.headers.get('location')) {
                    const nextUrl = new URL(r.headers.get('location')!, currentUrl).toString();
                    await r.body?.cancel().catch(() => undefined);
                    currentUrl = nextUrl;
                    continue;
                }
                res = r;
                break;
            }
            if (!res) {
                const denyAll = parseRobotsTxt('User-agent: *\nDisallow: /\n', origin, this.#userAgent, 0);
                this.#cache.set(origin, denyAll);
                return denyAll;
            }
            if (res.status === 404 || res.status === 410) {
                const open = parseRobotsTxt('', origin, this.#userAgent, res.status);
                this.#cache.set(origin, open);
                return open;
            }
            if (res.status === 401 || res.status === 403 || res.status >= 500) {
                // Fail-closed: nếu robots.txt từ chối truy cập (401/403) hoặc lỗi máy chủ -> không crawl
                const denyAll = parseRobotsTxt('User-agent: *\nDisallow: /\n', origin, this.#userAgent, res.status);
                this.#cache.set(origin, denyAll);
                return denyAll;
            }
            const text = await res.text();
            const parsed = parseRobotsTxt(text.slice(0, 250_000), origin, this.#userAgent, res.status);
            this.#cache.set(origin, parsed);
            return parsed;
        } catch {
            // Không tải được robots.txt do lỗi mạng -> bảo thủ từ chối để tránh vượt quy tắc
            const denyAll = parseRobotsTxt('User-agent: *\nDisallow: /\n', origin, this.#userAgent, 0);
            this.#cache.set(origin, denyAll);
            return denyAll;
        }
    }
}
