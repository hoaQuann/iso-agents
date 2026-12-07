/**
 * Fail-Closed Allowlist Policy, SSRF Guard & URL Canonicalization
 * (Kết hợp `normalizeHostname` của Crawlee v4 + `w3lib.url.canonicalize_url` của Scrapy v2.20).
 *
 * Bảo đảm an toàn cứng:
 * - Mặc định từ chối mọi URL khi `enabled !== true` hoặc hostname không có trong `allowed_hostnames`.
 * - Luôn chặn SSRF (`localhost`, `*.local`, `*.internal`, IP loopback/private/link-local/metadata).
 * - Luôn chặn scheme ngoài `http:` / `https:` và URL nhúng `user:pass@`.
 * - Cưỡng chế `respect_robots_txt = true` và `min_crawl_delay_secs >= 1.0`.
 */

import dns from 'node:dns/promises';
import fs from 'node:fs/promises';
import net from 'node:net';
import path from 'node:path';
import { createHash } from 'node:crypto';

export type CrawlerMode = 'http_cheerio' | 'playwright' | 'sitemap' | 'rss' | 'json_api' | 'csv_feed';
export type DepthStrategy = 'bfs' | 'dfs';

export interface PolicyDefaults {
    user_agent: string;
    respect_robots_txt: boolean;
    min_crawl_delay_secs: number;
    max_crawl_delay_secs: number;
    autothrottle_enabled: boolean;
    autothrottle_target_concurrency: number;
    max_requests_per_minute: number;
    max_concurrency: number;
    max_pages_per_source_per_run: number;
    max_depth: number;
    depth_strategy: DepthStrategy;
    max_url_length: number;
    max_response_mb: number;
    max_active_response_mb: number;
    max_decompressed_xml_mb: number;
    max_attachment_mb: number;
    max_document_chars: number;
    request_timeout_secs: number;
    max_run_secs: number;
    timeout_no_item_secs: number;
    max_error_count: number;
    respect_http_cache: boolean;
    strip_tracking_params: boolean;
    sanitize_for_ai: boolean;
    adaptive_selectors: boolean;
    disable_resources: boolean;
    pierce_shadow_dom: boolean;
    sitemap_alternate_links: boolean;
    blocked_resource_domains: string[];
    auto_discover_sitemaps: boolean;
    collect_attachments: boolean;
    allowed_attachment_exts: string[];
    reject_http_statuses: number[];
    staging_ttl_days: number;
}

export interface AuthorizedWebSource {
    id: string;
    name: string;
    enabled: boolean;
    mode: CrawlerMode;
    allowed_hostnames: string[];
    seed_urls: string[];
    include_patterns: string[];
    exclude_patterns: string[];
    target_bucket: string;
    knowledge_category: string;
    license_note: string;
    max_pages: number;
    max_depth: number;
    depth_strategy: DepthStrategy;
    max_url_length: number;
    min_crawl_delay_secs: number;
    auto_discover_sitemaps: boolean;
    sanitize_for_ai: boolean;
    adaptive_selectors: boolean;
    disable_resources: boolean;
    pierce_shadow_dom: boolean;
    sitemap_alternate_links: boolean;
    blocked_resource_domains: string[];
    csv_delimiter: string;
    collect_attachments: boolean;
    allowed_attachment_exts: string[];
    max_attachment_mb: number;
    min_items_expected: number;
    min_markdown_chars: number;
    content_selector: string;
    title_selector: string;
    date_selector: string;
}

export interface AuthorizedSourcesConfig {
    version: string;
    enabled: boolean;
    defaults: PolicyDefaults;
    sources: AuthorizedWebSource[];
}

export const VALID_RAG_BUCKETS: ReadonlySet<string> = new Set([
    'kb_iso_standards',
    'kb_productivity_tools',
    'kb_conformity_regulations',
    'kb_training_audit',
    'kb_doc_control_and_ims',
    'kb_formatting_tcvn6909',
    'kb_vietnam_laws',
]);

export const VALID_MODES: ReadonlySet<string> = new Set([
    'http_cheerio',
    'playwright',
    'sitemap',
    'rss',
    'json_api',
    'csv_feed',
]);

export const SUPPORTED_ATTACHMENT_EXTS: ReadonlySet<string> = new Set([
    '.pdf',
    '.docx',
    '.xlsx',
    '.md',
    '.txt',
]);

const TRACKING_QUERY_PARAMS: ReadonlySet<string> = new Set([
    'fbclid',
    'gclid',
    'dclid',
    'msclkid',
    'mc_cid',
    'mc_eid',
    'igshid',
    'ref_src',
    '_hsenc',
    '_hsmi',
    'yclid',
]);

const DEFAULT_POLICY: PolicyDefaults = {
    user_agent: 'ISOAgentPlatform-ResearchBot/0.3 (+authorized-allowlist)',
    respect_robots_txt: true,
    min_crawl_delay_secs: 2.0,
    max_crawl_delay_secs: 60.0,
    autothrottle_enabled: true,
    autothrottle_target_concurrency: 1.0,
    max_requests_per_minute: 15,
    max_concurrency: 2,
    max_pages_per_source_per_run: 30,
    max_depth: 3,
    depth_strategy: 'bfs',
    max_url_length: 2048,
    max_response_mb: 5,
    max_active_response_mb: 32,
    max_decompressed_xml_mb: 10,
    max_attachment_mb: 25,
    max_document_chars: 120_000,
    request_timeout_secs: 25,
    max_run_secs: 900,
    timeout_no_item_secs: 180,
    max_error_count: 15,
    respect_http_cache: true,
    strip_tracking_params: true,
    sanitize_for_ai: true,
    adaptive_selectors: true,
    disable_resources: true,
    pierce_shadow_dom: true,
    sitemap_alternate_links: false,
    blocked_resource_domains: [],
    auto_discover_sitemaps: false,
    collect_attachments: false,
    allowed_attachment_exts: ['.pdf', '.docx', '.xlsx'],
    reject_http_statuses: [401, 403, 407, 451],
    staging_ttl_days: 7,
};

const BLOCKED_EXACT_HOSTS: ReadonlySet<string> = new Set([
    'localhost',
    'ip6-localhost',
    'ip6-loopback',
    'metadata',
    'metadata.google.internal',
]);

const BLOCKED_HOST_SUFFIXES = ['.local', '.localhost', '.internal', '.localdomain', '.home.arpa'];

/** Tra cứu hostname theo chuỗi hậu tố O(1) (học từ `scrapling/engines/toolbelt/navigation.py`). */
export function isDomainInSuffixSet(hostname: string, domains: ReadonlySet<string>): boolean {
    if (domains.size === 0) return false;
    const norm = normalizeHostname(hostname);
    if (!norm) return false;
    if (domains.has(norm)) return true;
    let idx = norm.indexOf('.');
    while (idx !== -1) {
        const suffix = norm.slice(idx + 1);
        if (suffix.includes('.') && domains.has(suffix)) return true;
        idx = norm.indexOf('.', idx + 1);
    }
    return false;
}

export function normalizeHostname(hostname: string): string {
    let raw = String(hostname || '').trim().toLowerCase().replace(/\.$/, '');
    if (raw.startsWith('[') && raw.endsWith(']')) {
        raw = raw.slice(1, -1);
    }
    if (!raw) return '';
    try {
        const u = new URL(`http://${raw.includes(':') ? `[${raw}]` : raw}/`);
        return u.hostname.toLowerCase().replace(/\.$/, '').replace(/^\[|\]$/g, '');
    } catch {
        return raw;
    }
}

/**
 * Chuẩn hóa URL đồng bộ 1:1 với `canonicalize_url()` bên Python:
 * bỏ `#fragment`, bỏ default port (`:80`/`:443`), bỏ trailing `/`, loại `utm_*`/tracking và **sắp xếp query params**.
 */
export function canonicalizeUrl(rawUrl: string, options?: { stripTracking?: boolean }): string {
    const stripTracking = options?.stripTracking ?? true;
    const u = new URL(String(rawUrl || '').trim());
    u.hash = '';
    const scheme = u.protocol.toLowerCase();
    const host = normalizeHostname(u.hostname);
    const isDefaultPort = (scheme === 'http:' && u.port === '80') || (scheme === 'https:' && u.port === '443');
    const hostPart = host.includes(':') ? `[${host}]` : host;
    const netloc = !u.port || isDefaultPort ? hostPart : `${hostPart}:${u.port}`;
    let pathname = u.pathname || '/';
    if (pathname.length > 1 && pathname.endsWith('/')) {
        pathname = pathname.replace(/\/+$/, '');
    }

    let search = '';
    if (u.search && u.search.length > 1) {
        const pairs: [string, string][] = [];
        for (const [k, v] of u.searchParams.entries()) {
            const lk = k.toLowerCase();
            if (stripTracking && (lk.startsWith('utm_') || TRACKING_QUERY_PARAMS.has(lk))) {
                continue;
            }
            pairs.push([k, v]);
        }
        pairs.sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : a[1] < b[1] ? -1 : a[1] > b[1] ? 1 : 0));
        if (pairs.length > 0) {
            const sp = new URLSearchParams();
            for (const [k, v] of pairs) sp.append(k, v);
            search = `?${sp.toString()}`;
        }
    }
    return `${scheme}//${netloc}${pathname}${search}`;
}

export function getAttachmentExtension(rawUrl: string, allowedExts: string[]): string | null {
    try {
        const pathname = new URL(rawUrl).pathname.toLowerCase();
        for (const ext of allowedExts) {
            const norm = ext.toLowerCase().trim();
            if (norm && SUPPORTED_ATTACHMENT_EXTS.has(norm) && pathname.endsWith(norm)) {
                return norm;
            }
        }
        return null;
    } catch {
        return null;
    }
}

export function sha256Short(text: string | Uint8Array, len = 32): string {
    const h = createHash('sha256');
    if (typeof text === 'string') h.update(text, 'utf8');
    else h.update(text);
    return h.digest('hex').slice(0, len);
}

function isNonPublicIpv4(ip: string): boolean {
    const parts = ip.split('.').map((p) => Number(p));
    if (parts.length !== 4 || parts.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) {
        return true;
    }
    const [a, b] = parts;
    if (a === 0 || a === 10 || a === 127) return true;
    if (a === 169 && b === 254) return true;
    if (a === 172 && b >= 16 && b <= 31) return true;
    if (a === 192 && b === 168) return true;
    if (a === 100 && b >= 64 && b <= 127) return true;
    if (a >= 224) return true;
    return false;
}

function isNonPublicIpv6(ip: string): boolean {
    const low = ip.toLowerCase();
    if (low === '::' || low === '::1') return true;
    if (low.startsWith('fc') || low.startsWith('fd')) return true;
    if (low.startsWith('fe8') || low.startsWith('fe9') || low.startsWith('fea') || low.startsWith('feb')) return true;
    if (low.startsWith('ff')) return true;
    if (low.startsWith('::ffff:')) {
        const mapped = low.slice(7);
        if (net.isIPv4(mapped)) return isNonPublicIpv4(mapped);
    }
    return false;
}

export interface SafetyCheckResult {
    ok: boolean;
    reason: string;
}

export function isSafePublicUrl(
    rawUrl: string,
    options?: { allowLoopbackForTest?: boolean; maxUrlLength?: number },
): SafetyCheckResult {
    const trimmed = String(rawUrl || '').trim();
    const maxLen = Math.max(128, Math.min(4096, options?.maxUrlLength ?? 2048));
    if (!trimmed || trimmed.length > maxLen) {
        return { ok: false, reason: `URL rỗng hoặc vượt quá trần ${maxLen} ký tự (UrlLengthMiddleware).` };
    }
    let parsed: URL;
    try {
        parsed = new URL(trimmed);
    } catch {
        return { ok: false, reason: 'URL không hợp lệ.' };
    }
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') {
        return { ok: false, reason: `Scheme '${parsed.protocol}' bị cấm (chỉ hỗ trợ http/https).` };
    }
    if (parsed.username || parsed.password) {
        return { ok: false, reason: 'Cấm nhúng thông tin đăng nhập (user:pass@) trong URL.' };
    }
    const host = normalizeHostname(parsed.hostname);
    if (!host) {
        return { ok: false, reason: 'URL thiếu hostname.' };
    }
    if (options?.allowLoopbackForTest && (host === '127.0.0.1' || host === '::1')) {
        return { ok: true, reason: '' };
    }
    if (BLOCKED_EXACT_HOSTS.has(host) || BLOCKED_HOST_SUFFIXES.some((s) => host.endsWith(s))) {
        return { ok: false, reason: `Hostname nội bộ '${host}' bị chặn (bảo vệ SSRF).` };
    }
    const ipVer = net.isIP(host);
    if (ipVer === 4 && isNonPublicIpv4(host)) {
        return { ok: false, reason: `IPv4 không công khai '${host}' bị chặn (bảo vệ SSRF).` };
    }
    if (ipVer === 6 && isNonPublicIpv6(host)) {
        return { ok: false, reason: `IPv6 không công khai '${host}' bị chặn (bảo vệ SSRF).` };
    }
    if (ipVer === 0 && !host.includes('.')) {
        return { ok: false, reason: `Hostname '${host}' không phải tên miền công khai.` };
    }
    return { ok: true, reason: '' };
}

export type DnsLookupFn = (hostname: string) => Promise<Array<{ address: string; family?: number }>>;

const defaultDnsLookup: DnsLookupFn = async (hostname: string) => {
    const records = await dns.lookup(hostname, { all: true, verbatim: true });
    return records.map((r) => ({ address: r.address, family: r.family }));
};

/** Kiểm tra 1 địa chỉ IP đã phân giải có phải public unicast hay không (chặn loopback/RFC1918/link-local/CGNAT/metadata). */
export function isPublicIpAddress(rawIp: string): boolean {
    const ip = String(rawIp || '').trim().replace(/^\[|\]$/g, '');
    const ver = net.isIP(ip);
    if (ver === 4) return !isNonPublicIpv4(ip);
    if (ver === 6) return !isNonPublicIpv6(ip);
    return false;
}

/**
 * Kiểm tra SSRF đầy đủ KÈM phân giải DNS (chống DNS-Rebinding & CNAME trỏ về IP nội bộ).
 * Fail-closed: mọi lỗi phân giải DNS hoặc bất kỳ IP nào không công khai đều bị từ chối.
 */
export async function isSafePublicUrlWithDns(
    rawUrl: string,
    options?: {
        allowLoopbackForTest?: boolean;
        maxUrlLength?: number;
        dnsLookup?: DnsLookupFn;
    },
): Promise<SafetyCheckResult & { resolvedIps?: string[] }> {
    const base = isSafePublicUrl(rawUrl, options);
    if (!base.ok) return base;

    const parsed = new URL(String(rawUrl).trim());
    const host = normalizeHostname(parsed.hostname);
    if (options?.allowLoopbackForTest && (host === '127.0.0.1' || host === '::1')) {
        return { ok: true, reason: '', resolvedIps: [host] };
    }
    if (net.isIP(host) !== 0) {
        return isPublicIpAddress(host)
            ? { ok: true, reason: '', resolvedIps: [host] }
            : { ok: false, reason: `IP không công khai '${host}' bị chặn (SSRF/DNS).` };
    }

    const lookup = options?.dnsLookup ?? defaultDnsLookup;
    try {
        const records = await lookup(host);
        if (!records || records.length === 0) {
            return { ok: false, reason: `DNS không trả về IP nào cho '${host}' (fail-closed SSRF).` };
        }
        const ips: string[] = [];
        for (const rec of records) {
            const addr = String(rec.address || '').trim();
            if (!isPublicIpAddress(addr)) {
                return {
                    ok: false,
                    reason: `Hostname '${host}' phân giải về IP không công khai '${addr}' (chặn DNS-Rebinding/SSRF).`,
                };
            }
            ips.push(addr);
        }
        return { ok: true, reason: '', resolvedIps: ips };
    } catch (err) {
        const msg = err instanceof Error ? err.message : String(err);
        return {
            ok: false,
            reason: `Lỗi phân giải DNS cho '${host}' (fail-closed SSRF): ${msg.slice(0, 140)}`,
        };
    }
}

function matchesPattern(url: string, pattern: string): boolean {
    const p = String(pattern || '').trim();
    if (!p) return false;
    if (p.startsWith('re:')) {
        try {
            return new RegExp(p.slice(3), 'i').test(url);
        } catch {
            return false;
        }
    }
    return url.toLowerCase().includes(p.toLowerCase());
}

export function isUrlAllowedForSource(
    rawUrl: string,
    cfg: AuthorizedSourcesConfig,
    source: AuthorizedWebSource,
    options?: { allowLoopbackForTest?: boolean; skipIncludePatternForAttachment?: boolean },
): SafetyCheckResult {
    const pub = isSafePublicUrl(rawUrl, {
        allowLoopbackForTest: options?.allowLoopbackForTest,
        maxUrlLength: source.max_url_length || cfg.defaults.max_url_length,
    });
    if (!pub.ok) return pub;
    if (!cfg.enabled) {
        return { ok: false, reason: 'Allowlist toàn cục đang tắt (`enabled: false`).' };
    }
    if (!source.enabled) {
        return { ok: false, reason: `Nguồn '${source.id}' đang tắt (\`enabled: false\`).` };
    }
    const host = normalizeHostname(new URL(rawUrl).hostname);
    if (!source.allowed_hostnames.includes(host)) {
        return { ok: false, reason: `Hostname '${host}' không thuộc allowed_hostnames của '${source.id}'.` };
    }
    if (source.exclude_patterns.some((p) => matchesPattern(rawUrl, p))) {
        return { ok: false, reason: `URL khớp exclude_patterns của '${source.id}'.` };
    }
    if (
        !options?.skipIncludePatternForAttachment &&
        source.include_patterns.length > 0 &&
        !source.include_patterns.some((p) => matchesPattern(rawUrl, p))
    ) {
        return { ok: false, reason: `URL không khớp include_patterns của '${source.id}'.` };
    }
    return { ok: true, reason: '' };
}

export function isRestrictedHttpStatus(status: number, defaults: PolicyDefaults): boolean {
    return status === 401 || status === 403 || status === 407 || status === 451 || defaults.reject_http_statuses.includes(status);
}

/** Bộ parse YAML tối giản tích hợp (fallback khi chưa chạy `npm install js-yaml`). */
function parseScalar(raw: string): unknown {
    const t = raw.trim();
    if (t === 'true') return true;
    if (t === 'false') return false;
    if (t === 'null' || t === '~' || t === '') return null;
    if (t === '[]') return [];
    if (t === '{}') return {};
    if (t.startsWith('[') && t.endsWith(']')) {
        const inner = t.slice(1, -1).trim();
        if (!inner) return [];
        return inner.split(',').map((s) => parseScalar(s));
    }
    if ((t.startsWith('"') && t.endsWith('"')) || (t.startsWith("'") && t.endsWith("'"))) {
        return t.slice(1, -1);
    }
    if (/^-?\d+(\.\d+)?$/.test(t)) return Number(t);
    return t;
}

function stripInlineComment(line: string): string {
    let inSingle = false;
    let inDouble = false;
    for (let i = 0; i < line.length; i++) {
        const ch = line[i];
        if (ch === "'" && !inDouble) inSingle = !inSingle;
        else if (ch === '"' && !inSingle) inDouble = !inDouble;
        else if (ch === '#' && !inSingle && !inDouble && (i === 0 || /\s/.test(line[i - 1]))) {
            return line.slice(0, i);
        }
    }
    return line;
}

export function parseSimpleYaml(text: string): Record<string, unknown> {
    const root: Record<string, unknown> = {};
    const lines = text.split(/\r?\n/);
    let section: 'root' | 'defaults' | 'sources' = 'root';
    const defaultsObj: Record<string, unknown> = {};
    const sourcesArr: Record<string, unknown>[] = [];
    let curSource: Record<string, unknown> | null = null;
    let curListKey: string | null = null;

    for (const origLine of lines) {
        const cleaned = stripInlineComment(origLine);
        if (!cleaned.trim()) continue;
        const indent = cleaned.length - cleaned.trimStart().length;
        const trimmed = cleaned.trim();

        if (indent === 0) {
            curSource = null;
            curListKey = null;
            const sep = trimmed.indexOf(':');
            if (sep === -1) continue;
            const key = trimmed.slice(0, sep).trim();
            const valRaw = trimmed.slice(sep + 1).trim();
            if (key === 'defaults' && !valRaw) {
                section = 'defaults';
                root.defaults = defaultsObj;
            } else if (key === 'sources') {
                section = 'sources';
                root.sources = valRaw === '[]' ? [] : sourcesArr;
            } else {
                section = 'root';
                root[key] = parseScalar(valRaw);
            }
            continue;
        }

        if (section === 'defaults') {
            const sep = trimmed.indexOf(':');
            if (sep !== -1) {
                const key = trimmed.slice(0, sep).trim();
                const valRaw = trimmed.slice(sep + 1).trim();
                defaultsObj[key] = parseScalar(valRaw);
            }
            continue;
        }

        if (section === 'sources') {
            if (trimmed.startsWith('- ') && indent <= 4) {
                curSource = {};
                curListKey = null;
                sourcesArr.push(curSource);
                root.sources = sourcesArr;
                const rest = trimmed.slice(2).trim();
                const sep = rest.indexOf(':');
                if (sep !== -1) {
                    curSource[rest.slice(0, sep).trim()] = parseScalar(rest.slice(sep + 1).trim());
                }
            } else if (trimmed.startsWith('- ') && curSource && curListKey) {
                const arr = (curSource[curListKey] as unknown[]) ?? [];
                arr.push(parseScalar(trimmed.slice(2).trim()));
                curSource[curListKey] = arr;
            } else if (curSource) {
                const sep = trimmed.indexOf(':');
                if (sep !== -1) {
                    const key = trimmed.slice(0, sep).trim();
                    const valRaw = trimmed.slice(sep + 1).trim();
                    if (!valRaw) {
                        curSource[key] = [];
                        curListKey = key;
                    } else {
                        curSource[key] = parseScalar(valRaw);
                        curListKey = null;
                    }
                }
            }
        }
    }
    return root;
}

function cleanExtList(raw: unknown, fallback: string[]): string[] {
    if (!Array.isArray(raw)) return fallback;
    const out = raw
        .map((e) => String(e || '').toLowerCase().trim())
        .filter((e) => SUPPORTED_ATTACHMENT_EXTS.has(e));
    return out.length > 0 ? Array.from(new Set(out)) : fallback;
}

export function normalizeConfig(raw: Record<string, unknown> | null | undefined): AuthorizedSourcesConfig {
    const obj = raw && typeof raw === 'object' ? raw : {};
    const rd = (obj.defaults && typeof obj.defaults === 'object' ? obj.defaults : {}) as Record<string, unknown>;
    const minDelay = Math.max(1.0, Number(rd.min_crawl_delay_secs ?? DEFAULT_POLICY.min_crawl_delay_secs) || 2.0);
    const maxDelay = Math.max(minDelay, Math.min(300, Number(rd.max_crawl_delay_secs ?? DEFAULT_POLICY.max_crawl_delay_secs) || 60.0));
    const maxRpm = Math.max(1, Math.min(60, Math.floor(Number(rd.max_requests_per_minute ?? DEFAULT_POLICY.max_requests_per_minute) || 15)));
    const maxConc = Math.max(1, Math.min(4, Math.floor(Number(rd.max_concurrency ?? DEFAULT_POLICY.max_concurrency) || 2)));
    const rejectStatuses = Array.isArray(rd.reject_http_statuses)
        ? rd.reject_http_statuses.map((n) => Number(n)).filter((n) => Number.isInteger(n) && n >= 400 && n < 600)
        : DEFAULT_POLICY.reject_http_statuses;
    const defaultExts = cleanExtList(rd.allowed_attachment_exts, DEFAULT_POLICY.allowed_attachment_exts);
    const defaultDepthStrat: DepthStrategy = String(rd.depth_strategy || 'bfs').toLowerCase() === 'dfs' ? 'dfs' : 'bfs';

    const defaults: PolicyDefaults = {
        user_agent: String(rd.user_agent || DEFAULT_POLICY.user_agent),
        respect_robots_txt: true, // Cưỡng chế cứng — không cho phép tắt robots.txt
        min_crawl_delay_secs: minDelay,
        max_crawl_delay_secs: maxDelay,
        autothrottle_enabled: rd.autothrottle_enabled !== false,
        autothrottle_target_concurrency: Math.max(0.25, Math.min(4.0, Number(rd.autothrottle_target_concurrency ?? 1.0) || 1.0)),
        max_requests_per_minute: maxRpm,
        max_concurrency: maxConc,
        max_pages_per_source_per_run: Math.max(1, Math.min(200, Math.floor(Number(rd.max_pages_per_source_per_run ?? 30) || 30))),
        max_depth: Math.max(0, Math.min(10, Math.floor(Number(rd.max_depth ?? DEFAULT_POLICY.max_depth)))),
        depth_strategy: defaultDepthStrat,
        max_url_length: Math.max(128, Math.min(4096, Math.floor(Number(rd.max_url_length ?? 2048) || 2048))),
        max_response_mb: Math.max(1, Math.min(20, Number(rd.max_response_mb ?? 5) || 5)),
        max_active_response_mb: Math.max(4, Math.min(128, Number(rd.max_active_response_mb ?? 32) || 32)),
        max_decompressed_xml_mb: Math.max(1, Math.min(30, Number(rd.max_decompressed_xml_mb ?? 10) || 10)),
        max_attachment_mb: Math.max(1, Math.min(50, Number(rd.max_attachment_mb ?? 25) || 25)),
        max_document_chars: Math.max(2000, Math.min(200_000, Math.floor(Number(rd.max_document_chars ?? 120_000) || 120_000))),
        request_timeout_secs: Math.max(5, Math.min(60, Math.floor(Number(rd.request_timeout_secs ?? 25) || 25))),
        max_run_secs: Math.max(10, Math.min(7200, Math.floor(Number(rd.max_run_secs ?? 900) || 900))),
        timeout_no_item_secs: Math.max(5, Math.min(3600, Math.floor(Number(rd.timeout_no_item_secs ?? 180) || 180))),
        max_error_count: Math.max(1, Math.min(200, Math.floor(Number(rd.max_error_count ?? 15) || 15))),
        respect_http_cache: rd.respect_http_cache !== false,
        strip_tracking_params: rd.strip_tracking_params !== false,
        sanitize_for_ai: rd.sanitize_for_ai !== false,
        adaptive_selectors: rd.adaptive_selectors !== false,
        disable_resources: rd.disable_resources !== false,
        pierce_shadow_dom: rd.pierce_shadow_dom !== false,
        sitemap_alternate_links: Boolean(rd.sitemap_alternate_links ?? false),
        blocked_resource_domains: Array.isArray(rd.blocked_resource_domains)
            ? Array.from(
                  new Set(rd.blocked_resource_domains.map((d) => normalizeHostname(String(d || ''))).filter(Boolean)),
              )
            : [],
        auto_discover_sitemaps: Boolean(rd.auto_discover_sitemaps ?? false),
        collect_attachments: Boolean(rd.collect_attachments ?? false),
        allowed_attachment_exts: defaultExts,
        reject_http_statuses: Array.from(new Set([401, 403, 407, 451, ...rejectStatuses])),
        staging_ttl_days: Math.max(1, Math.min(30, Math.floor(Number(rd.staging_ttl_days ?? 7) || 7))),
    };

    const rawSources = Array.isArray(obj.sources) ? obj.sources : [];
    const sources: AuthorizedWebSource[] = [];
    for (const entry of rawSources) {
        if (!entry || typeof entry !== 'object') continue;
        const s = entry as Record<string, unknown>;
        const id = String(s.id || '').trim();
        if (!id) continue;
        const hosts = Array.from(
            new Set(
                (Array.isArray(s.allowed_hostnames) ? s.allowed_hostnames : [])
                    .map((h) => normalizeHostname(String(h || '')))
                    .filter(Boolean),
            ),
        );
        const modeRaw = String(s.mode || 'http_cheerio').trim();
        const mode: CrawlerMode = VALID_MODES.has(modeRaw) ? (modeRaw as CrawlerMode) : 'http_cheerio';
        const tbRaw = String(s.target_bucket || 'kb_vietnam_laws').trim();
        const targetBucket = VALID_RAG_BUCKETS.has(tbRaw) ? tbRaw : 'kb_vietnam_laws';
        const depthVal = s.max_depth !== undefined && s.max_depth !== null ? Number(s.max_depth) : defaults.max_depth;
        const dStrat: DepthStrategy = String(s.depth_strategy || defaults.depth_strategy).toLowerCase() === 'dfs' ? 'dfs' : 'bfs';

        sources.push({
            id,
            name: String(s.name || id).slice(0, 160),
            enabled: Boolean(s.enabled),
            mode,
            allowed_hostnames: hosts,
            seed_urls: (Array.isArray(s.seed_urls) ? s.seed_urls : []).map((u) => String(u || '').trim()).filter(Boolean),
            include_patterns: (Array.isArray(s.include_patterns) ? s.include_patterns : []).map((p) => String(p || '')).filter(Boolean),
            exclude_patterns: (Array.isArray(s.exclude_patterns) ? s.exclude_patterns : []).map((p) => String(p || '')).filter(Boolean),
            target_bucket: targetBucket,
            knowledge_category: String(s.knowledge_category || 'domain_best_practice').trim(),
            license_note: String(s.license_note || '').slice(0, 300),
            max_pages: Math.max(1, Math.min(200, Math.floor(Number(s.max_pages ?? defaults.max_pages_per_source_per_run) || defaults.max_pages_per_source_per_run))),
            max_depth: Math.max(0, Math.min(10, Math.floor(Number.isFinite(depthVal) ? depthVal : defaults.max_depth))),
            depth_strategy: dStrat,
            max_url_length: Math.max(128, Math.min(4096, Math.floor(Number(s.max_url_length ?? defaults.max_url_length) || defaults.max_url_length))),
            min_crawl_delay_secs: Math.max(defaults.min_crawl_delay_secs, Number(s.min_crawl_delay_secs ?? defaults.min_crawl_delay_secs) || defaults.min_crawl_delay_secs),
            auto_discover_sitemaps: s.auto_discover_sitemaps !== undefined ? Boolean(s.auto_discover_sitemaps) : defaults.auto_discover_sitemaps,
            sanitize_for_ai: s.sanitize_for_ai !== undefined ? Boolean(s.sanitize_for_ai) : defaults.sanitize_for_ai,
            adaptive_selectors: s.adaptive_selectors !== undefined ? Boolean(s.adaptive_selectors) : defaults.adaptive_selectors,
            disable_resources: s.disable_resources !== undefined ? Boolean(s.disable_resources) : defaults.disable_resources,
            pierce_shadow_dom: s.pierce_shadow_dom !== undefined ? Boolean(s.pierce_shadow_dom) : defaults.pierce_shadow_dom,
            sitemap_alternate_links:
                s.sitemap_alternate_links !== undefined
                    ? Boolean(s.sitemap_alternate_links)
                    : defaults.sitemap_alternate_links,
            blocked_resource_domains: Array.isArray(s.blocked_resource_domains)
                ? Array.from(
                      new Set(
                          s.blocked_resource_domains.map((d) => normalizeHostname(String(d || ''))).filter(Boolean),
                      ),
                  )
                : defaults.blocked_resource_domains,
            csv_delimiter: String(s.csv_delimiter || ',').slice(0, 1) || ',',
            collect_attachments: s.collect_attachments !== undefined ? Boolean(s.collect_attachments) : defaults.collect_attachments,
            allowed_attachment_exts: cleanExtList(s.allowed_attachment_exts, defaults.allowed_attachment_exts),
            max_attachment_mb: Math.max(1, Math.min(50, Number(s.max_attachment_mb ?? defaults.max_attachment_mb) || defaults.max_attachment_mb)),
            min_items_expected: Math.max(0, Math.floor(Number(s.min_items_expected ?? 0) || 0)),
            min_markdown_chars: Math.max(40, Math.floor(Number(s.min_markdown_chars ?? 40) || 40)),
            content_selector: String(s.content_selector || 'main, article').slice(0, 200),
            title_selector: String(s.title_selector || 'h1, title').slice(0, 200),
            date_selector: String(s.date_selector || 'time').slice(0, 200),
        });
    }

    return {
        version: String(obj.version || '1.2'),
        enabled: Boolean(obj.enabled),
        defaults,
        sources,
    };
}

export async function loadAllowlistFromFile(configPath: string): Promise<AuthorizedSourcesConfig> {
    const abs = path.resolve(configPath);
    const rawText = await fs.readFile(abs, 'utf8');
    if (abs.toLowerCase().endsWith('.json')) {
        return normalizeConfig(JSON.parse(rawText) as Record<string, unknown>);
    }
    try {
        const modName = 'js-yaml';
        const jsYaml = (await import(modName)) as { load: (s: string) => unknown };
        const parsed = jsYaml.load(rawText);
        return normalizeConfig((parsed && typeof parsed === 'object' ? parsed : {}) as Record<string, unknown>);
    } catch {
        return normalizeConfig(parseSimpleYaml(rawText));
    }
}

export async function loadAllowlistFromApi(
    apiBaseUrl: string,
    accessPassword = '',
): Promise<AuthorizedSourcesConfig> {
    const headers: Record<string, string> = { Accept: 'application/json' };
    if (accessPassword.trim()) headers['X-Access-Password'] = accessPassword.trim();
    const url = `${apiBaseUrl.replace(/\/+$/, '')}/api/v1/learning/web-sources`;
    const res = await fetch(url, { headers, signal: AbortSignal.timeout(10_000) });
    if (!res.ok) {
        throw new Error(`Không tải được allowlist từ API (${res.status} ${res.statusText}).`);
    }
    const data = (await res.json()) as Record<string, unknown>;
    return normalizeConfig(data);
}
