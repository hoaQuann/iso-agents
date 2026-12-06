/**
 * Tiện ích giải mã charset (tránh vỡ dấu tiếng Việt), trích xuất Open Graph / `<meta>`,
 * chuyển đổi HTML -> Markdown (tự ưu tiên `turndown` nếu đã cài, có fallback thuần Node),
 * parse Sitemap XML, RSS 2.0 / Atom và chuẩn hóa JSON API.
 */

export interface ExtractedHtmlDocument {
    title: string;
    description: string;
    publishedDate: string;
    canonicalUrl: string;
    markdown: string;
    links: string[];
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

export function decodeResponseBytes(bytes: Uint8Array, contentTypeHeader = ''): string {
    let charset = '';
    const ctMatch = /charset\s*=\s*["']?([a-z0-9._\-]+)/i.exec(contentTypeHeader || '');
    if (ctMatch) charset = ctMatch[1].toLowerCase();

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

function stripChromeTags(html: string): string {
    return html
        .replace(/<!--[\s\S]*?-->/g, ' ')
        .replace(/<(script|style|noscript|svg|canvas|iframe|nav|footer|header|aside|form)\b[^>]*>[\s\S]*?<\/\1>/gi, ' ');
}

function extractMainFragment(html: string): string {
    const cleaned = stripChromeTags(html);
    for (const tag of ['article', 'main']) {
        const re = new RegExp(`<${tag}\\b[^>]*>([\\s\\S]*?)<\\/${tag}>`, 'i');
        const m = re.exec(cleaned);
        if (m && m[1] && m[1].replace(/<[^>]+>/g, '').trim().length >= 120) {
            return m[1];
        }
    }
    const bodyM = /<body\b[^>]*>([\s\S]*?)<\/body>/i.exec(cleaned);
    return bodyM?.[1] ?? cleaned;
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

export function extractLinksFromHtml(html: string, baseUrl: string): string[] {
    const out = new Set<string>();
    const re = /<a\s+[^>]*href\s*=\s*(?:"([^"#][^"]*)"|'([^'#][^']*)')/gi;
    let m: RegExpExecArray | null;
    while ((m = re.exec(html)) !== null) {
        const href = decodeHtmlEntities((m[1] || m[2] || '').trim());
        if (!href || /^(mailto:|tel:|javascript:|data:)/i.test(href)) continue;
        try {
            const abs = new URL(href, baseUrl);
            if (abs.protocol === 'http:' || abs.protocol === 'https:') {
                abs.hash = '';
                out.add(abs.toString());
            }
        } catch {
            // bỏ qua URL không hợp lệ
        }
    }
    return Array.from(out);
}

export async function extractHtmlDocument(html: string, pageUrl: string): Promise<ExtractedHtmlDocument> {
    const ogTitle = getMetaContent(html, ['og:title', 'twitter:title', 'dc.title']);
    const h1M = /<h1\b[^>]*>([\s\S]*?)<\/h1>/i.exec(html);
    const titleM = /<title\b[^>]*>([\s\S]*?)<\/title>/i.exec(html);
    const h1Text = h1M ? decodeHtmlEntities(h1M[1].replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim() : '';
    const titleTagText = titleM ? decodeHtmlEntities(titleM[1].replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim() : '';
    const title = (h1Text || ogTitle || titleTagText || pageUrl).normalize('NFC').slice(0, 220);

    const description = getMetaContent(html, ['og:description', 'description', 'twitter:description']).normalize('NFC').slice(0, 1200);
    const timeM = /<time\b[^>]*datetime\s*=\s*(?:"([^"]+)"|'([^']+)')/i.exec(html);
    const publishedDate = (
        getMetaContent(html, ['article:published_time', 'og:updated_time', 'datepublished', 'dc.date', 'pubdate']) ||
        timeM?.[1] ||
        timeM?.[2] ||
        ''
    ).trim().slice(0, 64);

    const canonM = /<link\b[^>]*rel\s*=\s*["']canonical["'][^>]*href\s*=\s*["']([^"']+)["']/i.exec(html);
    let canonicalUrl = pageUrl;
    if (canonM?.[1]) {
        try {
            const c = new URL(decodeHtmlEntities(canonM[1].trim()), pageUrl);
            if (c.protocol === 'http:' || c.protocol === 'https:') {
                c.hash = '';
                canonicalUrl = c.toString();
            }
        } catch {
            canonicalUrl = pageUrl;
        }
    }

    const fragment = extractMainFragment(html);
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

    return {
        title,
        description,
        publishedDate,
        canonicalUrl,
        markdown,
        links: extractLinksFromHtml(html, pageUrl),
    };
}

export function parseSitemapXml(xml: string): { urls: string[]; nestedSitemaps: string[] } {
    const urls: string[] = [];
    const nestedSitemaps: string[] = [];

    const smRe = /<sitemap\b[^>]*>[\s\S]*?<loc>\s*([\s\S]*?)\s*<\/loc>[\s\S]*?<\/sitemap>/gi;
    let m: RegExpExecArray | null;
    while ((m = smRe.exec(xml)) !== null) {
        const loc = decodeHtmlEntities(m[1].replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1').trim());
        if (/^https?:\/\//i.test(loc)) nestedSitemaps.push(loc);
    }

    const urlRe = /<url\b[^>]*>[\s\S]*?<loc>\s*([\s\S]*?)\s*<\/loc>[\s\S]*?<\/url>/gi;
    while ((m = urlRe.exec(xml)) !== null) {
        const loc = decodeHtmlEntities(m[1].replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1').trim());
        if (/^https?:\/\//i.test(loc)) urls.push(loc);
    }

    return {
        urls: Array.from(new Set(urls)),
        nestedSitemaps: Array.from(new Set(nestedSitemaps)),
    };
}

function readXmlTag(block: string, tag: string): string {
    const re = new RegExp(`<${tag}\\b[^>]*>([\\s\\S]*?)<\\/${tag}>`, 'i');
    const m = re.exec(block);
    if (!m) return '';
    const inner = m[1].replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, '$1');
    return decodeHtmlEntities(inner.replace(/<[^>]+>/g, ' ')).replace(/\s+/g, ' ').trim().normalize('NFC');
}

export function parseRssOrAtomXml(xml: string): FeedItem[] {
    const items: FeedItem[] = [];
    // RSS 2.0 <item>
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

    // Atom <entry>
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
