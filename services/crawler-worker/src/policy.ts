/**
 * Fail-Closed Allowlist Policy, SSRF Guard & URL Canonicalization
 * (Áp dụng mẫu `normalizeHostname` của Crawlee v4 + kiểm soát phạm vi nghiêm ngặt).
 *
 * Bảo đảm an toàn cứng:
 * - Mặc định từ chối mọi URL khi `enabled !== true` hoặc hostname không có trong `allowed_hostnames`.
 * - Luôn chặn SSRF (`localhost`, `*.local`, `*.internal`, IP loopback/private/link-local/metadata).
 * - Luôn chặn scheme ngoài `http:` / `https:` và URL nhúng `user:pass@`.
 * - Cưỡng chế `respect_robots_txt = true` và `min_crawl_delay_secs >= 1.0`.
 */

import fs from 'node:fs/promises';
import net from 'node:net';
import path from 'node:path';
import { createHash } from 'node:crypto';

export type CrawlerMode = 'http_cheerio' | 'playwright' | 'sitemap' | 'rss' | 'json_api';

export interface PolicyDefaults {
    user_agent: string;
    respect_robots_txt: boolean;
    min_crawl_delay_secs: number;
    max_requests_per_minute: number;
    max_concurrency: number;
    max_pages_per_source_per_run: number;
    max_document_chars: number;
    request_timeout_secs: number;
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
    min_crawl_delay_secs: number;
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
]);

const DEFAULT_POLICY: PolicyDefaults = {
    user_agent: 'ISOAgentPlatform-ResearchBot/0.3 (+authorized-allowlist)',
    respect_robots_txt: true,
    min_crawl_delay_secs: 2.0,
    max_requests_per_minute: 15,
    max_concurrency: 2,
    max_pages_per_source_per_run: 30,
    max_document_chars: 120_000,
    request_timeout_secs: 25,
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

export function normalizeHostname(hostname: string): string {
    let raw = String(hostname || '').trim().toLowerCase().replace(/\.$/, '');
    if (raw.startsWith('[') && raw.endsWith(']')) {
        raw = raw.slice(1, -1);
    }
    if (!raw) return '';
    try {
        // Node URL tự chuyển IDNA punycode (ví dụ: miền có dấu -> xn--...)
        const u = new URL(`http://${raw.includes(':') ? `[${raw}]` : raw}/`);
        return u.hostname.toLowerCase().replace(/\.$/, '').replace(/^\[|\]$/g, '');
    } catch {
        return raw;
    }
}

export function canonicalizeUrl(rawUrl: string): string {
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
    return `${scheme}//${netloc}${pathname}${u.search}`;
}

export function sha256Short(text: string, len = 32): string {
    return createHash('sha256').update(text, 'utf8').digest('hex').slice(0, len);
}

function isNonPublicIpv4(ip: string): boolean {
    const parts = ip.split('.').map((p) => Number(p));
    if (parts.length !== 4 || parts.some((n) => !Number.isInteger(n) || n < 0 || n > 255)) {
        return true;
    }
    const [a, b] = parts;
    if (a === 0 || a === 10 || a === 127) return true; // unspecified, RFC1918, loopback
    if (a === 169 && b === 254) return true; // link-local / cloud metadata 169.254.169.254
    if (a === 172 && b >= 16 && b <= 31) return true; // RFC1918
    if (a === 192 && b === 168) return true; // RFC1918
    if (a === 100 && b >= 64 && b <= 127) return true; // CGNAT
    if (a >= 224) return true; // multicast / reserved
    return false;
}

function isNonPublicIpv6(ip: string): boolean {
    const low = ip.toLowerCase();
    if (low === '::' || low === '::1') return true;
    if (low.startsWith('fc') || low.startsWith('fd')) return true; // ULA fc00::/7
    if (low.startsWith('fe8') || low.startsWith('fe9') || low.startsWith('fea') || low.startsWith('feb')) return true; // link-local
    if (low.startsWith('ff')) return true; // multicast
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
    options?: { allowLoopbackForTest?: boolean },
): SafetyCheckResult {
    const trimmed = String(rawUrl || '').trim();
    if (!trimmed || trimmed.length > 2048) {
        return { ok: false, reason: 'URL rỗng hoặc vượt quá 2,048 ký tự.' };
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
    options?: { allowLoopbackForTest?: boolean },
): SafetyCheckResult {
    const pub = isSafePublicUrl(rawUrl, options);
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
    if (source.include_patterns.length > 0 && !source.include_patterns.some((p) => matchesPattern(rawUrl, p))) {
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

export function normalizeConfig(raw: Record<string, unknown> | null | undefined): AuthorizedSourcesConfig {
    const obj = raw && typeof raw === 'object' ? raw : {};
    const rd = (obj.defaults && typeof obj.defaults === 'object' ? obj.defaults : {}) as Record<string, unknown>;
    const minDelay = Math.max(1.0, Number(rd.min_crawl_delay_secs ?? DEFAULT_POLICY.min_crawl_delay_secs) || 2.0);
    const maxRpm = Math.max(1, Math.min(60, Math.floor(Number(rd.max_requests_per_minute ?? DEFAULT_POLICY.max_requests_per_minute) || 15)));
    const maxConc = Math.max(1, Math.min(4, Math.floor(Number(rd.max_concurrency ?? DEFAULT_POLICY.max_concurrency) || 2)));
    const rejectStatuses = Array.isArray(rd.reject_http_statuses)
        ? rd.reject_http_statuses.map((n) => Number(n)).filter((n) => Number.isInteger(n) && n >= 400 && n < 600)
        : DEFAULT_POLICY.reject_http_statuses;

    const defaults: PolicyDefaults = {
        user_agent: String(rd.user_agent || DEFAULT_POLICY.user_agent),
        respect_robots_txt: true, // Cưỡng chế cứng — không cho phép tắt robots.txt
        min_crawl_delay_secs: minDelay,
        max_requests_per_minute: maxRpm,
        max_concurrency: maxConc,
        max_pages_per_source_per_run: Math.max(1, Math.min(200, Math.floor(Number(rd.max_pages_per_source_per_run ?? 30) || 30))),
        max_document_chars: Math.max(2000, Math.min(200_000, Math.floor(Number(rd.max_document_chars ?? 120_000) || 120_000))),
        request_timeout_secs: Math.max(5, Math.min(60, Math.floor(Number(rd.request_timeout_secs ?? 25) || 25))),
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
            min_crawl_delay_secs: Math.max(defaults.min_crawl_delay_secs, Number(s.min_crawl_delay_secs ?? defaults.min_crawl_delay_secs) || defaults.min_crawl_delay_secs),
            content_selector: String(s.content_selector || 'main, article').slice(0, 200),
            title_selector: String(s.title_selector || 'h1, title').slice(0, 200),
            date_selector: String(s.date_selector || 'time').slice(0, 200),
        });
    }

    return {
        version: String(obj.version || '1.0'),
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
