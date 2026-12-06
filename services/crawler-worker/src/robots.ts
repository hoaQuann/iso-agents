/**
 * Bộ đọc & kiểm tra `robots.txt` nhẹ, thuần Node Fetch (tương đương `RobotsTxtFile` trong Crawlee v4).
 * Hỗ trợ `User-agent`, `Allow`, `Disallow` (ưu tiên mẫu dài nhất), `Crawl-delay`, `Sitemap`.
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
    sitemaps: string[];
    isAllowed: (url: string) => boolean;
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
    const lines = String(body || '').split(/\r?\n/);

    interface Group {
        agents: string[];
        rules: Rule[];
        crawlDelay: number;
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
                current = { agents: [], rules: [], crawlDelay: 0 };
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
        }
    }

    // Chọn nhóm khớp User-Agent cụ thể trước; nếu không có thì dùng `*`
    const specific = groups.filter((g) => g.agents.some((a) => a !== '*' && uaToken.includes(a)));
    const wildcard = groups.filter((g) => g.agents.includes('*'));
    const activeGroups = specific.length > 0 ? specific : wildcard;

    const rules = activeGroups.flatMap((g) => g.rules);
    const crawlDelaySecs = activeGroups.reduce((mx, g) => Math.max(mx, g.crawlDelay), 0);

    // Chặn an toàn nếu origin của robots.txt khác scheme http(s)
    const cleanOriginHost = normalizeHostname(new URL(origin).hostname);

    return {
        origin,
        fetchedStatus,
        crawlDelaySecs,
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

export class RobotsCache {
    #cache = new Map<string, ParsedRobotsTxt>();
    readonly #userAgent: string;
    readonly #timeoutMs: number;

    constructor(userAgent: string, timeoutMs = 10_000) {
        this.#userAgent = userAgent;
        this.#timeoutMs = timeoutMs;
    }

    async getForUrl(rawUrl: string): Promise<ParsedRobotsTxt> {
        const origin = new URL(rawUrl).origin;
        const cached = this.#cache.get(origin);
        if (cached) return cached;

        const robotsUrl = `${origin}/robots.txt`;
        try {
            const res = await fetch(robotsUrl, {
                headers: { 'User-Agent': this.#userAgent, Accept: 'text/plain,*/*;q=0.5' },
                redirect: 'follow',
                signal: AbortSignal.timeout(this.#timeoutMs),
            });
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
