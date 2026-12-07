/**
 * Giải mã charset (tránh vỡ dấu tiếng Việt), trích xuất Open Graph / `<meta>`,
 * chuyển đổi HTML -> Markdown (`turndown` hoặc fallback thuần Node),
 * giải nén `.xml.gz` chống gzip bomb, chống XML entity bomb (`<!DOCTYPE`/`<!ENTITY`),
 * parse Sitemap XML (kèm `<lastmod>`), RSS 2.0 / Atom & kiểm định JSON (`JsonValidationMiddleware`).
 */

import { createGunzip } from 'node:zlib';
import { DecompressionLimitError, JsonValidationError } from './dedup-and-throttle.ts';
import {
    findTagCloseIndex,
    parseTagAttributes,
    selectWithAdaptiveFallback,
    type SelectorSignatureStore,
} from './adaptive-selector.ts';

export interface ExtractedHtmlDocument {
    title: string;
    description: string;
    publishedDate: string;
    canonicalUrl: string;
    markdown: string;
    links: string[];
    removedHiddenCount: number;
    removedInvisibleChars: number;
    relocatedFields: string[];
}

export interface ExtractHtmlOptions {
    sanitizeForAi?: boolean;
    contentSelector?: string;
    titleSelector?: string;
    dateSelector?: string;
    adaptiveSelectors?: boolean;
    selectorStore?: SelectorSignatureStore;
    hostname?: string;
    sourceId?: string;
    keepAttachmentExts?: string[];
}

const VOID_HTML_TAGS: ReadonlySet<string> = new Set([
    'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr',
]);

// Hằng số & biểu thức lọc Indirect Prompt Injection (học từ `scrapling/core/shell.py` L73-125)
const ZERO_HIDING_PROPERTIES: ReadonlySet<string> = new Set([
    'opacity',
    'font-size',
    'height',
    'width',
    'max-height',
    'max-width',
]);
const STYLE_TOKEN_RE = /(\\.)|"(?:[^"\\\n]|\\.)*"?|'(?:[^'\\\n]|\\.)*'?|(?<![\w-])url\((?![ \t\n]*["'])(?:[^)\\]|\\.?)*\)?|(\/\*[\s\S]*?(?:\*\/|$))/gi;
const ZERO_VALUE_RE = /^[+-]?(?:0+(?:\.0+)?|\.0+)(?:e[+-]?[0-9]+)?[a-z%]*$/;
const IMPORTANT_SUFFIX_RE = /![ \t\n]*important$/;
const INVISIBLE_AI_CHARS_RE = /[\u200b\u200c\u200d\ufeff\u2060\u180e\x00-\x08\x0b\x0c\x0e-\x1f]/g;
const RAW_NOISE_TAGS: ReadonlySet<string> = new Set(['script', 'style', 'noscript']);
const ASPNET_ROOT_FORM_IDS: ReadonlySet<string> = new Set(['form1', 'aspnetform']);
const CLIP_PATH_HIDE_RE = /^(?:inset\(\s*(?:5[0-9]|[6-9]\d|\d{3,})(?:\.\d+)?%(?:\s|$|\))|circle\(\s*(?:0+(?:\.0+)?|\.0+)[a-z%]*(?:\s+at\b|\s*\))|ellipse\(\s*(?:(?:0+(?:\.0+)?|\.0+)[a-z%]*\s+[\d.a-z%+-]+|[\d.a-z%+-]+\s+(?:0+(?:\.0+)?|\.0+)[a-z%]*)(?:\s+at\b|\s*\))|polygon\(\s*(?:(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+){2,}(?:0+(?:\.0+)?|\.0+)[a-z%]*\s*\)|rect\(\s*(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*\s*\))$/;
const LEGACY_CLIP_ZERO_RE = /^rect\(\s*(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*[\s,]+(?:0+(?:\.0+)?|\.0+)[a-z%]*\s*\)$/;

/** Đuôi tệp tĩnh bỏ qua khi khám phá link HTML (học từ `scrapling/spiders/links.py` `IGNORED_EXTENSIONS`). */
export const STATIC_ASSET_DENY_EXTS: ReadonlySet<string> = new Set([
    '.7z', '.7zip', '.bz2', '.rar', '.tar', '.tar.gz', '.tgz', '.xz', '.zip',
    '.bmp', '.gif', '.jpg', '.jpeg', '.png', '.tif', '.tiff', '.svg', '.ico', '.webp', '.avif', '.eps', '.psd',
    '.mp3', '.wma', '.ogg', '.wav', '.aac', '.m4a', '.flac',
    '.3gp', '.avi', '.mov', '.mp4', '.mpg', '.mpeg', '.wmv', '.m4v', '.flv', '.webm', '.mkv',
    '.woff', '.woff2', '.ttf', '.otf', '.eot',
    '.css', '.js', '.mjs', '.map',
    '.exe', '.bin', '.dmg', '.iso', '.apk', '.jar', '.msi', '.bat', '.sh', '.dll',
]);

/** Xóa ký tự Unicode độ rộng 0 & control chars khỏi chuỗi (chống Indirect Prompt Injection). */
export function stripZeroWidthAndControlChars(input: string): { text: string; removed: number } {
    const raw = String(input || '');
    let removed = 0;
    const text = raw.replace(INVISIBLE_AI_CHARS_RE, () => {
        removed += 1;
        return '';
    });
    return { text, removed };
}

function checkHiddenInlineStyle(styleValue: string, allowDisplayNone: boolean): boolean {
    if (!styleValue) return false;
    const norm = styleValue.replace(/\r\n?|\f/g, '\n');
    const blanked = norm.replace(STYLE_TOKEN_RE, (_m, esc: string | undefined, comment: string | undefined) => {
        if (esc) return esc;
        return comment ? ' ' : '""';
    });
    for (const decl of blanked.split(';')) {
        const colon = decl.indexOf(':');
        if (colon === -1) continue;
        const prop = decl.slice(0, colon).trim().toLowerCase();
        const val = decl
            .slice(colon + 1)
            .trim()
            .toLowerCase()
            .replace(IMPORTANT_SUFFIX_RE, '')
            .trim();
        if (prop === 'display' && val === 'none') {
            if (allowDisplayNone) continue;
            return true;
        }
        if (prop === 'visibility' && val === 'hidden') {
            return true;
        }
        if (ZERO_HIDING_PROPERTIES.has(prop) && ZERO_VALUE_RE.test(val)) {
            return true;
        }
        if ((prop === 'clip-path' || prop === '-webkit-clip-path') && CLIP_PATH_HIDE_RE.test(val.replace(/\s+/g, ' '))) {
            return true;
        }
        if (prop === 'clip' && LEGACY_CLIP_ZERO_RE.test(val.replace(/\s+/g, ' '))) {
            return true;
        }
    }
    return false;
}

/**
 * Kiểm tra inline CSS `style` có ẩn phần tử khỏi người đọc không (từng declaration một):
 * đổi `/*...*\/` thành dấu cách (`no/**\/ne` KHÔNG biến thành `none`), bỏ `!important`,
 * giữ nguyên `opacity:0.95` hay `line-height:0.9`.
 */
export function isHiddenInlineStyle(styleValue: string): boolean {
    return checkHiddenInlineStyle(styleValue, false);
}

const ASPNET_VIEWSTATE_RE = /<input\b[^>]*\b(?:name|id)\s*=\s*(?:"__VIEWSTATE"|'__VIEWSTATE')/i;

function hasAspNetViewStateMarker(html: string): boolean {
    return ASPNET_VIEWSTATE_RE.test(String(html || ''));
}

function isAspNetRootFormWrapper(tag: string, attrs: Record<string, string>): boolean {
    if (tag !== 'form') return false;
    const fid = (attrs.id || '').trim().toLowerCase();
    return ASPNET_ROOT_FORM_IDS.has(fid);
}

function popOpenTag(stack: string[], tag: string, maxUnwind = 8): void {
    const floor = Math.max(0, stack.length - maxUnwind);
    for (let idx = stack.length - 1; idx >= floor; idx -= 1) {
        if (stack[idx] === tag) {
            stack.length = idx;
            return;
        }
    }
}

/**
 * Làm sạch HTML chống Indirect Prompt Injection (học từ `Scrapling Convertor._sanitize_for_ai`):
 * gỡ `<!-- comments -->`, `<template>`, `aria-hidden="true"`, thuộc tính `hidden` (kể cả `<slot hidden>`),
 * phần tử ẩn bằng inline CSS (quét cân bằng độ sâu thẻ để không cắt nhầm thẻ lồng nhau),
 * và xóa ký tự zero-width / control chars.
 */
export function sanitizeHtmlForAi(html: string): {
    html: string;
    removedHiddenCount: number;
    removedNoiseCount: number;
    removedInvisibleChars: number;
} {
    const src = String(html || '');
    const hasViewState = hasAspNetViewStateMarker(src);
    const openTags: string[] = [];
    let usedRootFormException = false;
    const out: string[] = [];
    const len = src.length;
    let i = 0;
    let removedHiddenCount = 0;
    let removedNoiseCount = 0;
    let skipTag = '';
    let skipDepth = 0;

    while (i < len) {
        const lt = src.indexOf('<', i);
        if (lt === -1) {
            if (skipDepth === 0) out.push(src.slice(i));
            break;
        }
        if (skipDepth === 0 && lt > i) {
            out.push(src.slice(i, lt));
        }

        if (src.startsWith('<!--', lt)) {
            const endC = src.indexOf('-->', lt + 4);
            i = endC === -1 ? len : endC + 3;
            continue;
        }
        if (src[lt + 1] === '!' || src[lt + 1] === '?') {
            const gt = src.indexOf('>', lt + 2);
            const next = gt === -1 ? len : gt + 1;
            if (skipDepth === 0) out.push(src.slice(lt, next));
            i = next;
            continue;
        }

        const gt = findTagCloseIndex(src, lt);
        if (gt === -1) {
            if (skipDepth === 0) out.push(src.slice(lt));
            break;
        }

        const inside = src.slice(lt + 1, gt).trim();
        if (inside.startsWith('/')) {
            const closeName = inside.slice(1).split(/\s+/)[0].toLowerCase();
            if (skipDepth > 0) {
                if (closeName === skipTag) {
                    skipDepth -= 1;
                    if (skipDepth === 0) skipTag = '';
                }
            } else {
                if (!VOID_HTML_TAGS.has(closeName) && openTags.length > 0) {
                    popOpenTag(openTags, closeName);
                }
                out.push(src.slice(lt, gt + 1));
            }
            i = gt + 1;
            continue;
        }

        const selfClosing = inside.endsWith('/');
        const tagM = /^([a-zA-Z][a-zA-Z0-9:_-]*)/.exec(inside);
        if (!tagM) {
            if (skipDepth === 0) out.push(src.slice(lt, gt + 1));
            i = gt + 1;
            continue;
        }
        const tag = tagM[1].toLowerCase();

        if (skipDepth > 0) {
            if (tag === skipTag && !selfClosing && !VOID_HTML_TAGS.has(tag)) {
                skipDepth += 1;
            }
            i = gt + 1;
            continue;
        }

        if (RAW_NOISE_TAGS.has(tag)) {
            removedNoiseCount += 1;
            if (!selfClosing) {
                const closeRe = new RegExp(`</${tag}\\b[^>]*>`, 'i');
                const rest = src.slice(gt + 1);
                const cm = closeRe.exec(rest);
                i = cm ? gt + 1 + cm.index + cm[0].length : len;
            } else {
                i = gt + 1;
            }
            out.push(' ');
            continue;
        }

        if (tag === 'body' && openTags.includes('head')) {
            popOpenTag(openTags, 'head');
        }
        const attrSlice = inside.slice(tagM[0].length, selfClosing ? inside.length - 1 : inside.length);
        const attrs = parseTagAttributes(attrSlice);
        const hiddenByTag = tag === 'template';
        const hiddenByAttr =
            (attrs['aria-hidden'] || '').toLowerCase() === 'true' ||
            ('hidden' in attrs && attrs.hidden.toLowerCase() !== 'false');
        const isDirectBodyChild = openTags.length > 0 && openTags[openTags.length - 1] === 'body';
        const isRootFormCandidate =
            hasViewState && !usedRootFormException && isDirectBodyChild && isAspNetRootFormWrapper(tag, attrs);
        const hiddenByStyle = 'style' in attrs && checkHiddenInlineStyle(attrs.style, isRootFormCandidate);

        if (hiddenByTag || hiddenByAttr || hiddenByStyle) {
            removedHiddenCount += 1;
            if (!selfClosing && !VOID_HTML_TAGS.has(tag)) {
                skipTag = tag;
                skipDepth = 1;
            }
            out.push(' ');
            i = gt + 1;
            continue;
        }

        if (isRootFormCandidate) {
            usedRootFormException = true;
        }
        if (!selfClosing && !VOID_HTML_TAGS.has(tag)) {
            openTags.push(tag);
        }
        out.push(src.slice(lt, gt + 1));
        i = gt + 1;
    }

    const joined = out.join('');
    const stripped = stripZeroWidthAndControlChars(joined);
    return {
        html: stripped.text.normalize('NFC'),
        removedHiddenCount,
        removedNoiseCount,
        removedInvisibleChars: stripped.removed,
    };
}

export interface SitemapEntry {
    url: string;
    lastmod: string;
}

export interface FeedItem {
    url: string;
    title: string;
    summary: string;
    publishedDate: string;
}

const HTML_ENTITIES: Record<string, string> = {
    amp: '&',
    lt: '<',
    gt: '>',
    quot: '"',
    apos: "'",
    nbsp: ' ',
    ndash: '–',
    mdash: '—',
    laquo: '«',
    raquo: '»',
    copy: '©',
    hellip: '...',
};

export function decodeHtmlEntities(input: string): string {
    return String(input || '').replace(/&(#x[0-9a-f]+|#\d+|[a-z]+);/gi, (m, code: string) => {
        const low = code.toLowerCase();
        if (low.startsWith('#x')) {
            const cp = Number.parseInt(low.slice(2), 16);
            return Number.isFinite(cp) && cp > 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : m;
        }
        if (low.startsWith('#')) {
            const cp = Number.parseInt(low.slice(1), 10);
            return Number.isFinite(cp) && cp > 0 && cp <= 0x10ffff ? String.fromCodePoint(cp) : m;
        }
        return HTML_ENTITIES[low] ?? m;
    });
}

/** Nhận diện gzip magic bytes `0x1f 0x8b` (giống `gzip_magic_number` của Scrapy). */
export function isGzipBytes(bytes: Uint8Array): boolean {
    return bytes.length >= 2 && bytes[0] === 0x1f && bytes[1] === 0x8b;
}

/** Giải nén `.gz` theo luồng có trần byte cứng — chặn **gzip bomb** (`_DecompressionMaxSizeExceeded`). */
export async function gunzipWithLimit(bytes: Uint8Array, maxDecompressedBytes = 10 * 1024 * 1024): Promise<Uint8Array> {
    const cap = Math.max(1024, Math.floor(maxDecompressedBytes));
    return new Promise<Uint8Array>((resolve, reject) => {
        const gunzip = createGunzip();
        const chunks: Buffer[] = [];
        let total = 0;
        let settled = false;

        const fail = (err: Error) => {
            if (settled) return;
            settled = true;
            gunzip.destroy();
            reject(err);
        };

        gunzip.on('data', (chunk: Buffer) => {
            total += chunk.length;
            if (total > cap) {
                fail(new DecompressionLimitError(`Dữ liệu gzip sau giải nén vượt trần ${cap} bytes (chặn gzip bomb).`));
                return;
            }
            chunks.push(chunk);
        });
        gunzip.on('end', () => {
            if (settled) return;
            settled = true;
            resolve(new Uint8Array(Buffer.concat(chunks, total)));
        });
        gunzip.on('error', (err) => fail(new DecompressionLimitError(`Lỗi giải nén gzip: ${err.message}`)));

        gunzip.end(Buffer.from(bytes.buffer, bytes.byteOffset, bytes.byteLength));
    });
}

/** Chặn XXE / XML entity bomb (`<!DOCTYPE` / `<!ENTITY`, tinh thần `defusedxml` của Scrapy). */
export function assertSafeXml(xml: string, maxBytes = 10 * 1024 * 1024): void {
    if (Buffer.byteLength(xml, 'utf8') > maxBytes) {
        throw new DecompressionLimitError(`Tệp XML vượt trần ${maxBytes} bytes.`);
    }
    if (/<!(?:DOCTYPE|ENTITY)\b/i.test(xml)) {
        throw new DecompressionLimitError('Từ chối XML chứa khai báo DOCTYPE/ENTITY (chống XML bomb / XXE).');
    }
}

/** `JsonValidationMiddleware` (Scrapy 2.20): từ chối trang HTML lỗi ngụy trang HTTP 200 hoặc JSON hỏng. */
export function parseAndValidateJsonResponse(text: string, contentTypeHeader = ''): unknown {
    const trimmed = String(text || '').trim();
    const ct = String(contentTypeHeader || '').toLowerCase();
    if (!trimmed) {
        throw new JsonValidationError('Phản hồi JSON API rỗng.');
    }
    if (ct.includes('text/html') || /^<(?:!doctype|html)\b/i.test(trimmed)) {
        throw new JsonValidationError('Phản hồi API là HTML (có thể trang lỗi 200 OK), không phải JSON.');
    }
    try {
        const parsed = JSON.parse(trimmed) as unknown;
        if (parsed === null || typeof parsed !== 'object') {
            throw new JsonValidationError('Phản hồi JSON API phải là object hoặc array.');
        }
        return parsed;
    } catch (err) {
        if (err instanceof JsonValidationError) throw err;
        throw new JsonValidationError(`JSON không hợp lệ: ${err instanceof Error ? err.message : String(err)}`);
    }
}

/** Trích charset từ `Content-Type` hỗ trợ cả chuẩn RFC 2231 (`charset*=UTF-8''...`). */
export function extractCharsetFromContentType(contentTypeHeader = ''): string {
    const raw = String(contentTypeHeader || '');
    const extM = /charset\*\s*=\s*([^;\s]+)/i.exec(raw);
    if (extM) {
        const val = extM[1].replace(/^["']|["']$/g, '');
        const parts = val.split("''");
        const candidate = parts.length >= 2 ? parts[parts.length - 1] : parts[0];
        try {
            return decodeURIComponent(candidate).trim().toLowerCase();
        } catch {
            return candidate.trim().toLowerCase();
        }
    }
    const ctMatch = /charset\s*=\s*(?:"([^"]+)"|'([^']+)'|([a-z0-9._\-]+))/i.exec(raw);
    return (ctMatch?.[1] || ctMatch?.[2] || ctMatch?.[3] || '').trim().toLowerCase();
}

export function decodeResponseBytes(bytes: Uint8Array, contentTypeHeader = ''): string {
    let charset = extractCharsetFromContentType(contentTypeHeader);

    if (!charset) {
        const headAscii = new TextDecoder('latin1').decode(bytes.subarray(0, 2048));
        const meta1 = /<meta[^>]+charset\s*=\s*["']?([a-z0-9._\-]+)/i.exec(headAscii);
        const meta2 = /<meta[^>]+content\s*=\s*["'][^"']*charset\s*=\s*([a-z0-9._\-]+)/i.exec(headAscii);
        charset = (meta1?.[1] || meta2?.[1] || 'utf-8').toLowerCase();
    }

    try {
        return new TextDecoder(charset, { fatal: false }).decode(bytes).normalize('NFC');
    } catch {
        return new TextDecoder('utf-8', { fatal: false }).decode(bytes).normalize('NFC');
    }
}

function getMetaContent(html: string, keys: string[]): string {
    const keySet = new Set(keys.map((k) => k.toLowerCase()));
    const tagRe = /<meta\s+[^>]*>/gi;
    let m: RegExpExecArray | null;
    while ((m = tagRe.exec(html)) !== null) {
        const tag = m[0];
        const nameM = /(?:property|name|itemprop)\s*=\s*(?:"([^"]+)"|'([^']+)'|([^\s>]+))/i.exec(tag);
        const name = (nameM?.[1] || nameM?.[2] || nameM?.[3] || '').trim().toLowerCase();
        if (!name || !keySet.has(name)) continue;
        const contM = /content\s*=\s*(?:"([^"]*)"|'([^']*)')/i.exec(tag);
        const val = decodeHtmlEntities((contM?.[1] ?? contM?.[2] ?? '').trim());
        if (val) return val;
    }
    return '';
}

/**
 * Gỡ các `<form>` chrome thông thường; CHỈ mở vỏ (unwrap) tối đa 1 `<form id="form1"|"aspnetForm">`
 * là con trực tiếp của `<body>` khi tài liệu có marker ASP.NET `__VIEWSTATE`.
 */
function stripNonRootForms(html: string, hasViewState: boolean): string {
    const out: string[] = [];
    const formStack: Array<'unwrap' | 'drop'> = [];
    const openTags: string[] = [];
    let unwrappedRoot = false;
    let dropDepth = 0;
    let i = 0;
    const len = html.length;
    while (i < len) {
        const lt = html.indexOf('<', i);
        if (lt === -1) {
            if (dropDepth === 0) out.push(html.slice(i));
            break;
        }
        if (dropDepth === 0 && lt > i) out.push(html.slice(i, lt));
        if (html[lt + 1] === '!' || html[lt + 1] === '?') {
            const gtDecl = html.indexOf('>', lt + 2);
            const next = gtDecl === -1 ? len : gtDecl + 1;
            if (dropDepth === 0) out.push(html.slice(lt, next));
            i = next;
            continue;
        }
        const gt = findTagCloseIndex(html, lt);
        if (gt === -1) {
            if (dropDepth === 0) out.push(html.slice(lt));
            break;
        }
        const inside = html.slice(lt + 1, gt).trim();
        if (inside.startsWith('/')) {
            const closeName = inside.slice(1).split(/\s+/)[0].toLowerCase();
            if (closeName === 'form') {
                const top = formStack.pop();
                if (top === 'drop') {
                    dropDepth = Math.max(0, dropDepth - 1);
                    if (dropDepth === 0) out.push(' ');
                } else if (top === 'unwrap' && dropDepth === 0) {
                    popOpenTag(openTags, 'form');
                }
                i = gt + 1;
                continue;
            }
            if (dropDepth === 0) {
                if (!VOID_HTML_TAGS.has(closeName) && openTags.length > 0) {
                    popOpenTag(openTags, closeName);
                }
                out.push(html.slice(lt, gt + 1));
            }
            i = gt + 1;
            continue;
        }
        const selfClosing = inside.endsWith('/');
        const tagM = /^([a-zA-Z][a-zA-Z0-9:_-]*)/.exec(inside);
        if (!tagM) {
            if (dropDepth === 0) out.push(html.slice(lt, gt + 1));
            i = gt + 1;
            continue;
        }
        const tag = tagM[1].toLowerCase();
        if (tag === 'form') {
            const attrSlice = inside.slice(tagM[0].length, selfClosing ? inside.length - 1 : inside.length);
            const attrs = parseTagAttributes(attrSlice);
            const isDirectBodyChild = openTags.length > 0 && openTags[openTags.length - 1] === 'body';
            const canUnwrap =
                hasViewState &&
                !unwrappedRoot &&
                formStack.length === 0 &&
                dropDepth === 0 &&
                isDirectBodyChild &&
                isAspNetRootFormWrapper('form', attrs);
            if (!selfClosing) {
                if (canUnwrap) {
                    unwrappedRoot = true;
                    formStack.push('unwrap');
                    openTags.push('form');
                } else {
                    formStack.push('drop');
                    dropDepth += 1;
                }
            }
            i = gt + 1;
            continue;
        }
        if (dropDepth === 0) {
            if (tag === 'body' && openTags.includes('head')) {
                popOpenTag(openTags, 'head');
            }
            if (!selfClosing && !VOID_HTML_TAGS.has(tag)) {
                openTags.push(tag);
            }
            out.push(html.slice(lt, gt + 1));
        }
        i = gt + 1;
    }
    return out.join('');
}

function stripChromeTags(html: string, hasViewState = hasAspNetViewStateMarker(html)): string {
    const preCleaned = html
        .replace(/<!--[\s\S]*?-->/g, ' ')
        .replace(/<\/?shadow-root\b[^>]*>/gi, '')
        .replace(/<(script|style|noscript)\b[^>]*>[\s\S]*?<\/\1>/gi, ' ');
    return stripNonRootForms(preCleaned, hasViewState).replace(
        /<(svg|canvas|iframe|nav|footer|header|aside|template)\b[^>]*>[\s\S]*?<\/\1>/gi,
        ' ',
    );
}

function extractMainFragment(
    cleanedHtml: string,
    opts?: ExtractHtmlOptions,
): { fragment: string; relocated: boolean } {
    const selectorList = (opts?.contentSelector || '').trim();
    const isCustom = Boolean(selectorList && selectorList.toLowerCase() !== 'main, article');
    if (selectorList && (isCustom || opts?.adaptiveSelectors)) {
        const selRes = selectWithAdaptiveFallback(cleanedHtml, selectorList, {
            store: opts?.selectorStore,
            hostname: opts?.hostname,
            identifier: `${opts?.sourceId || 'src'}:content`,
            adaptive: Boolean(opts?.adaptiveSelectors && opts?.selectorStore),
            autoSave: Boolean(opts?.adaptiveSelectors && opts?.selectorStore),
            minTextChars: 80,
            minSimilarityPct: 45,
        });
        if (selRes.matched && selRes.innerHtml) {
            return { fragment: selRes.innerHtml, relocated: selRes.relocated };
        }
    }

    for (const tag of ['article', 'main']) {
        const re = new RegExp(`<${tag}\\b[^>]*>([\\s\\S]*?)<\\/${tag}>`, 'i');
        const m = re.exec(cleanedHtml);
        if (m && m[1] && m[1].replace(/<[^>]+>/g, '').trim().length >= 120) {
            return { fragment: m[1], relocated: false };
        }
    }
    const bodyM = /<body\b[^>]*>([\s\S]*?)<\/body>/i.exec(cleanedHtml);
    return { fragment: bodyM?.[1] ?? cleanedHtml, relocated: false };
}

export function htmlToMarkdownBasic(fragment: string): string {
    let s = stripChromeTags(fragment);
    s = s.replace(/<h([1-6])\b[^>]*>([\s\S]*?)<\/h\1>/gi, (_m, lvl: string, inner: string) => {
        const text = decodeHtmlEntities(inner.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim();
        return text ? `\n\n${'#'.repeat(Number(lvl))} ${text}\n\n` : '\n';
    });
    s = s.replace(/<li\b[^>]*>([\s\S]*?)<\/li>/gi, (_m, inner: string) => {
        const text = decodeHtmlEntities(inner.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim();
        return text ? `\n- ${text}` : '';
    });
    s = s.replace(/<tr\b[^>]*>([\s\S]*?)<\/tr>/gi, (_m, inner: string) => {
        const cells: string[] = [];
        const cellRe = /<t[hd]\b[^>]*>([\s\S]*?)<\/t[hd]>/gi;
        let cm: RegExpExecArray | null;
        while ((cm = cellRe.exec(inner)) !== null) {
            cells.push(decodeHtmlEntities(cm[1].replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').replace(/\|/g, '\\|').trim());
        }
        return cells.length ? `\n| ${cells.join(' | ')} |` : '';
    });
    s = s.replace(/<br\s*\/?>/gi, '\n');
    s = s.replace(/<\/(p|div|section|blockquote|table|ul|ol|pre)>/gi, '\n\n');
    s = s.replace(/<[^>]+>/g, ' ');
    s = decodeHtmlEntities(s);
    const lines = s
        .split(/\r?\n/)
        .map((ln) => ln.replace(/[ \t\f\v]+/g, ' ').trim());
    const compacted: string[] = [];
    let prevBlank = false;
    for (const ln of lines) {
        if (!ln) {
            if (!prevBlank && compacted.length > 0) compacted.push('');
            prevBlank = true;
        } else {
            compacted.push(ln);
            prevBlank = false;
        }
    }
    return compacted.join('\n').trim().normalize('NFC');
}

type TurndownLike = { turndown: (html: string) => string };
let cachedTurndown: TurndownLike | null | undefined;

async function getTurndown(): Promise<TurndownLike | null> {
    if (cachedTurndown !== undefined) return cachedTurndown;
    try {
        const modName = 'turndown';
        const mod = (await import(modName)) as { default: new (opts?: Record<string, unknown>) => TurndownLike };
        cachedTurndown = new mod.default({ headingStyle: 'atx', bulletListMarker: '-' });
    } catch {
        cachedTurndown = null;
    }
    return cachedTurndown;
}

/**
 * Xác định URL gốc tài liệu theo thẻ `<base href="...">` đầu tiên **nằm ngoài `<template>`**
 * (học từ `scrapling/parser.py:76, 279-291`), chặn `javascript:`/`data:`.
 */
export function resolveDocumentBaseUrl(html: string, pageUrl: string): string {
    const withoutTemplate = String(html || '')
        .replace(/<!--[\s\S]*?-->/g, '')
        .replace(/<template\b[^>]*>[\s\S]*?<\/template>/gi, '');
    const m = /<base\b([^>]*)>/i.exec(withoutTemplate);
    if (!m) return pageUrl;
    const attrs = parseTagAttributes(m[1]);
    const href = decodeHtmlEntities((attrs.href || '').trim());
    if (!href || /^(?:javascript:|data:|vbscript:|file:)/i.test(href)) return pageUrl;
    try {
        const resolved = new URL(href, pageUrl);
        if (resolved.protocol === 'http:' || resolved.protocol === 'https:') {
            return resolved.toString();
        }
    } catch {
        // bỏ qua <base> hỏng
    }
    return pageUrl;
}

function isDeniedStaticAssetUrl(rawUrl: string, keepExts: ReadonlySet<string>): boolean {
    try {
        const pathname = new URL(rawUrl).pathname.toLowerCase();
        const base = pathname.slice(pathname.lastIndexOf('/') + 1);
        if (!base || !base.includes('.')) return false;
        const parts = base.split('.');
        for (let i = 1; i < parts.length; i++) {
            const ext = `.${parts.slice(i).join('.')}`;
            if (keepExts.has(ext)) return false;
            if (STATIC_ASSET_DENY_EXTS.has(ext)) return true;
        }
        return false;
    } catch {
        return false;
    }
}

export function extractLinksFromHtml(
    html: string,
    pageUrl: string,
    opts?: { keepAttachmentExts?: string[]; filterStaticAssets?: boolean },
): string[] {
    const out = new Set<string>();
    const effectiveBase = resolveDocumentBaseUrl(html, pageUrl);
    const keepExts = new Set((opts?.keepAttachmentExts || []).map((e) => e.toLowerCase().trim()).filter(Boolean));
    const filterAssets = opts?.filterStaticAssets !== false;
    const re = /<(?:a|area)\s+[^>]*href\s*=\s*(?:"([^"#][^"]*)"|'([^'#][^']*)')/gi;
    let m: RegExpExecArray | null;
    while ((m = re.exec(html)) !== null) {
        const href = decodeHtmlEntities((m[1] || m[2] || '').trim());
        if (!href || /^(mailto:|tel:|javascript:|data:)/i.test(href)) continue;
        try {
            const abs = new URL(href, effectiveBase);
            if (abs.protocol === 'http:' || abs.protocol === 'https:') {
                abs.hash = '';
                const str = abs.toString();
                if (filterAssets && isDeniedStaticAssetUrl(str, keepExts)) continue;
                out.add(str);
            }
        } catch {
            // bỏ qua URL không hợp lệ
        }
    }
    return Array.from(out);
}

export async function extractHtmlDocument(
    html: string,
    pageUrl: string,
    opts?: ExtractHtmlOptions,
): Promise<ExtractedHtmlDocument> {
    const shouldSanitize = opts?.sanitizeForAi !== false;
    const sanitized = shouldSanitize
        ? sanitizeHtmlForAi(html)
        : { html: String(html || ''), removedHiddenCount: 0, removedInvisibleChars: 0 };
    const safeHtml = sanitized.html;
    const relocatedFields: string[] = [];

    const hostname = opts?.hostname || (() => {
        try { return new URL(pageUrl).hostname; } catch { return ''; }
    })();
    const effectiveOpts: ExtractHtmlOptions = { ...opts, hostname };

    // Tiêu đề: thử `title_selector` tùy chỉnh (có adaptive fallback) trước khi fallback h1/og:title/<title>
    let customTitle = '';
    if (opts?.titleSelector && opts.titleSelector.trim().toLowerCase() !== 'h1, title') {
        const tr = selectWithAdaptiveFallback(safeHtml, opts.titleSelector, {
            store: opts.selectorStore,
            hostname,
            identifier: `${opts.sourceId || 'src'}:title`,
            adaptive: Boolean(opts.adaptiveSelectors && opts.selectorStore),
            autoSave: Boolean(opts.adaptiveSelectors && opts.selectorStore),
            minTextChars: 3,
            minSimilarityPct: 45,
        });
        if (tr.matched && tr.text) {
            customTitle = decodeHtmlEntities(tr.text);
            if (tr.relocated) relocatedFields.push('title_selector');
        }
    }

    const ogTitle = getMetaContent(safeHtml, ['og:title', 'twitter:title', 'dc.title']);
    const h1M = /<h1\b[^>]*>([\s\S]*?)<\/h1>/i.exec(safeHtml);
    const titleM = /<title\b[^>]*>([\s\S]*?)<\/title>/i.exec(safeHtml);
    const h1Text = h1M ? decodeHtmlEntities(h1M[1].replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim() : '';
    const titleTagText = titleM ? decodeHtmlEntities(titleM[1].replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim() : '';
    const title = (customTitle || h1Text || ogTitle || titleTagText || pageUrl).normalize('NFC').slice(0, 220);

    const description = getMetaContent(safeHtml, ['og:description', 'description', 'twitter:description'])
        .normalize('NFC')
        .slice(0, 1200);

    // Ngày ban hành: thử `date_selector` tùy chỉnh nếu có
    let customDate = '';
    if (opts?.dateSelector && opts.dateSelector.trim().toLowerCase() !== 'time') {
        const dr = selectWithAdaptiveFallback(safeHtml, opts.dateSelector, {
            store: opts.selectorStore,
            hostname,
            identifier: `${opts.sourceId || 'src'}:date`,
            adaptive: Boolean(opts.adaptiveSelectors && opts.selectorStore),
            autoSave: Boolean(opts.adaptiveSelectors && opts.selectorStore),
            minTextChars: 4,
            minSimilarityPct: 45,
        });
        if (dr.matched) {
            customDate = (dr.attrs.datetime || decodeHtmlEntities(dr.text)).trim();
            if (dr.relocated) relocatedFields.push('date_selector');
        }
    }
    const timeM = /<time\b[^>]*datetime\s*=\s*(?:"([^"]+)"|'([^']+)')/i.exec(safeHtml);
    const publishedDate = (
        customDate ||
        getMetaContent(safeHtml, ['article:published_time', 'og:updated_time', 'datepublished', 'dc.date', 'pubdate']) ||
        timeM?.[1] ||
        timeM?.[2] ||
        ''
    )
        .trim()
        .slice(0, 64);

    const effectiveBase = resolveDocumentBaseUrl(safeHtml, pageUrl);
    const canonM = /<link\b[^>]*rel\s*=\s*["']canonical["'][^>]*href\s*=\s*["']([^"']+)["']/i.exec(safeHtml);
    let canonicalUrl = pageUrl;
    if (canonM?.[1]) {
        try {
            const c = new URL(decodeHtmlEntities(canonM[1].trim()), effectiveBase);
            if (c.protocol === 'http:' || c.protocol === 'https:') {
                c.hash = '';
                canonicalUrl = c.toString();
            }
        } catch {
            canonicalUrl = pageUrl;
        }
    }

    const cleanedHtml = stripChromeTags(safeHtml, hasAspNetViewStateMarker(html));
    const mainPicked = extractMainFragment(cleanedHtml, effectiveOpts);
    if (mainPicked.relocated) relocatedFields.push('content_selector');
    const fragment = mainPicked.fragment;
    const td = await getTurndown();
    let markdown = '';
    if (td) {
        try {
            markdown = td.turndown(fragment).replace(/\n{3,}/g, '\n\n').trim().normalize('NFC');
        } catch {
            markdown = htmlToMarkdownBasic(fragment);
        }
    } else {
        markdown = htmlToMarkdownBasic(fragment);
    }
    if (shouldSanitize) {
        markdown = stripZeroWidthAndControlChars(markdown).text;
    }

    return {
        title,
        description,
        publishedDate,
        canonicalUrl,
        markdown,
        links: extractLinksFromHtml(safeHtml, pageUrl, { keepAttachmentExts: opts?.keepAttachmentExts }),
        removedHiddenCount: sanitized.removedHiddenCount,
        removedInvisibleChars: sanitized.removedInvisibleChars,
        relocatedFields,
    };
}

function readXmlTag(block: string, tag: string): string {
    const re = new RegExp(`<${tag}\\b[^>]*>([\\s\\S]*?)<\\/${tag}>`, 'i');
    const m = re.exec(block);
    if (!m) return '';
    const inner = m[1].replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1');
    return decodeHtmlEntities(inner.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim().normalize('NFC');
}

export function parseSitemapXml(
    xml: string,
    maxXmlBytes = 10 * 1024 * 1024,
    opts?: { includeAlternateLinks?: boolean },
): { urls: string[]; entries: SitemapEntry[]; nestedSitemaps: string[] } {
    assertSafeXml(xml, maxXmlBytes);
    const seen = new Set<string>();
    const entries: SitemapEntry[] = [];
    const nestedSitemaps: string[] = [];

    const smRe = /<sitemap\b[^>]*>([\s\S]*?)<\/sitemap>/gi;
    let m: RegExpExecArray | null;
    while ((m = smRe.exec(xml)) !== null) {
        const loc = readXmlTag(m[1], 'loc');
        if (/^https?:\/\//i.test(loc)) nestedSitemaps.push(loc);
    }

    const urlRe = /<url\b[^>]*>([\s\S]*?)<\/url>/gi;
    while ((m = urlRe.exec(xml)) !== null) {
        const blk = m[1];
        const loc = readXmlTag(blk, 'loc');
        const lastmod = readXmlTag(blk, 'lastmod').slice(0, 64);
        if (/^https?:\/\//i.test(loc) && !seen.has(loc)) {
            seen.add(loc);
            entries.push({ url: loc, lastmod });
        }
        // Tùy chọn thu thêm `<xhtml:link rel="alternate" href="..."/>` (học từ Scrapling `SitemapSpider`)
        if (opts?.includeAlternateLinks) {
            const altRe = /<(?:[a-z0-9_-]+:)?link\b([^>]*)\/?>/gi;
            let am: RegExpExecArray | null;
            while ((am = altRe.exec(blk)) !== null) {
                const attrs = parseTagAttributes(am[1]);
                const href = decodeHtmlEntities((attrs.href || '').trim());
                if ((attrs.rel || '').toLowerCase() === 'alternate' && /^https?:\/\//i.test(href) && !seen.has(href)) {
                    seen.add(href);
                    entries.push({ url: href, lastmod });
                }
            }
        }
    }

    return {
        urls: entries.map((e) => e.url),
        entries,
        nestedSitemaps: Array.from(new Set(nestedSitemaps)),
    };
}

/**
 * Phân tích CSV Feed (RFC 4180, hỗ trợ gỡ UTF-8 BOM `\uFEFF` từ file Excel / cổng dữ liệu mở,
 * học từ `Scrapling CSVFeedSpider`).
 */
export function parseCsvFeed(csvText: string, opts?: { delimiter?: string }): Record<string, string>[] {
    const delim = (opts?.delimiter || ',').slice(0, 1) || ',';
    const text = String(csvText || '').replace(/^\uFEFF/, '');
    if (!text.trim()) return [];

    const rows: string[][] = [];
    let row: string[] = [];
    let field = '';
    let inQuotes = false;
    for (let i = 0; i < text.length; i++) {
        const ch = text[i];
        if (inQuotes) {
            if (ch === '"') {
                if (text[i + 1] === '"') {
                    field += '"';
                    i += 1;
                } else {
                    inQuotes = false;
                }
            } else {
                field += ch;
            }
        } else if (ch === '"') {
            inQuotes = true;
        } else if (ch === delim) {
            row.push(field.trim());
            field = '';
        } else if (ch === '\r') {
            if (text[i + 1] === '\n') i += 1;
            row.push(field.trim());
            if (row.some((c) => c.length > 0)) rows.push(row);
            row = [];
            field = '';
        } else if (ch === '\n') {
            row.push(field.trim());
            if (row.some((c) => c.length > 0)) rows.push(row);
            row = [];
            field = '';
        } else {
            field += ch;
        }
    }
    row.push(field.trim());
    if (row.some((c) => c.length > 0)) rows.push(row);
    if (rows.length < 2) return [];

    const headers = rows[0].map((h, idx) => h.replace(/^\uFEFF/, '').trim().toLowerCase() || `col_${idx}`);
    const out: Record<string, string>[] = [];
    for (let r = 1; r < rows.length; r++) {
        const rec: Record<string, string> = {};
        for (let c = 0; c < headers.length; c++) {
            rec[headers[c]] = (rows[r][c] || '').normalize('NFC');
        }
        out.push(rec);
    }
    return out;
}

export function parseRssOrAtomXml(xml: string, maxXmlBytes = 10 * 1024 * 1024): FeedItem[] {
    assertSafeXml(xml, maxXmlBytes);
    const items: FeedItem[] = [];
    const itemRe = /<item\b[^>]*>([\s\S]*?)<\/item>/gi;
    let m: RegExpExecArray | null;
    while ((m = itemRe.exec(xml)) !== null) {
        const blk = m[1];
        const link = readXmlTag(blk, 'link');
        if (!/^https?:\/\//i.test(link)) continue;
        items.push({
            url: link,
            title: readXmlTag(blk, 'title') || link,
            summary: (readXmlTag(blk, 'description') || readXmlTag(blk, 'content:encoded')).slice(0, 1200),
            publishedDate: (readXmlTag(blk, 'pubDate') || readXmlTag(blk, 'dc:date')).slice(0, 64),
        });
    }
    if (items.length > 0) return items;

    const entryRe = /<entry\b[^>]*>([\s\S]*?)<\/entry>/gi;
    while ((m = entryRe.exec(xml)) !== null) {
        const blk = m[1];
        const hrefM = /<link\b[^>]*href\s*=\s*(?:"([^"]+)"|'([^']+)')/i.exec(blk);
        const link = decodeHtmlEntities((hrefM?.[1] || hrefM?.[2] || '').trim());
        if (!/^https?:\/\//i.test(link)) continue;
        items.push({
            url: link,
            title: readXmlTag(blk, 'title') || link,
            summary: (readXmlTag(blk, 'summary') || readXmlTag(blk, 'content')).slice(0, 1200),
            publishedDate: (readXmlTag(blk, 'published') || readXmlTag(blk, 'updated')).slice(0, 64),
        });
    }
    return items;
}
