/**
 * Bộ chọn CSS nhẹ & tự phục hồi khi website đổi bố cục (Adaptive Element Relocation)
 * Thuần TypeScript (0 dependency ngoài, chạy trực tiếp trên Node >= 22.15).
 * Học ý tưởng chữ ký cấu trúc DOM (`tag`, `attributes`, `path`, `parent`, `siblings`, `children`)
 * từ `Scrapling v0.5.2` (`scrapling/parser.py` + `core/storage.py`), lưu nguyên tử bằng JSON
 * tại `<storageDir>/state/selectors.json` (KHÔNG dùng `pickle`).
 */

import fs from 'node:fs/promises';
import path from 'node:path';
import { normalizeHostname } from './policy.ts';

const VOID_TAGS: ReadonlySet<string> = new Set([
    'area',
    'base',
    'br',
    'col',
    'embed',
    'hr',
    'img',
    'input',
    'link',
    'meta',
    'param',
    'source',
    'track',
    'wbr',
]);

const SKIP_RAW_TAGS: ReadonlySet<string> = new Set(['script', 'style', 'noscript', 'svg', 'textarea']);
const WRAPPER_TAGS: ReadonlySet<string> = new Set(['html', 'head', 'body']);

export interface ElementSignature {
    tag: string;
    attributes: Record<string, string>;
    textSnippet: string;
    path: string[];
    parentName: string;
    parentAttribs: Record<string, string>;
    siblings: string[];
    children: string[];
    originalSelector: string;
    savedAt: string;
}

interface ParsedElement {
    idx: number;
    parentIdx: number;
    tag: string;
    attrs: Record<string, string>;
    classes: string[];
    path: string[];
    children: string[];
    openEnd: number;
    closeStart: number;
    innerHtml: string;
    plainText: string;
}

export interface AdaptiveSelectResult {
    matched: boolean;
    relocated: boolean;
    similarityPct: number;
    matchedSelector: string;
    innerHtml: string;
    text: string;
    attrs: Record<string, string>;
}

interface SelectorStoreFile {
    version: string;
    updatedAt: string;
    signatures: Record<string, ElementSignature>;
}

export class SelectorSignatureStore {
    readonly #filePath: string;
    #signatures: Record<string, ElementSignature> = {};
    #dirty = false;

    constructor(storageDir: string) {
        this.#filePath = path.join(path.resolve(storageDir), 'state', 'selectors.json');
    }

    static makeKey(hostname: string, identifier: string): string {
        return `${normalizeHostname(hostname) || 'default'}::${identifier.trim().toLowerCase()}`;
    }

    async load(): Promise<void> {
        try {
            const raw = await fs.readFile(this.#filePath, 'utf8');
            const parsed = JSON.parse(raw) as Partial<SelectorStoreFile>;
            if (parsed && parsed.signatures && typeof parsed.signatures === 'object') {
                this.#signatures = parsed.signatures;
            }
        } catch {
            this.#signatures = {};
        }
    }

    get(hostname: string, identifier: string): ElementSignature | undefined {
        return this.#signatures[SelectorSignatureStore.makeKey(hostname, identifier)];
    }

    set(hostname: string, identifier: string, sig: ElementSignature): void {
        this.#signatures[SelectorSignatureStore.makeKey(hostname, identifier)] = sig;
        this.#dirty = true;
    }

    get size(): number {
        return Object.keys(this.#signatures).length;
    }

    async save(): Promise<void> {
        if (!this.#dirty) return;
        const dir = path.dirname(this.#filePath);
        await fs.mkdir(dir, { recursive: true });
        const payload: SelectorStoreFile = {
            version: '1.0',
            updatedAt: new Date().toISOString(),
            signatures: this.#signatures,
        };
        const tmpPath = `${this.#filePath}.tmp.${process.pid}`;
        await fs.writeFile(tmpPath, JSON.stringify(payload, null, 2), 'utf8');
        await fs.rename(tmpPath, this.#filePath);
        this.#dirty = false;
    }
}

/** Phân tích danh sách thuộc tính trong thẻ mở HTML (`id="x"`, `class='a b'`, `hidden`). */
export function parseTagAttributes(rawAttrs: string): Record<string, string> {
    const out: Record<string, string> = {};
    const s = rawAttrs || '';
    const len = s.length;
    let i = 0;
    while (i < len) {
        while (i < len && /[\s/]/.test(s[i])) i += 1;
        if (i >= len) break;
        const nameStart = i;
        while (i < len && !/[\s=/>]/.test(s[i])) i += 1;
        const name = s.slice(nameStart, i).toLowerCase();
        if (!name) {
            i += 1;
            continue;
        }
        while (i < len && /\s/.test(s[i])) i += 1;
        let val = '';
        if (i < len && s[i] === '=') {
            i += 1;
            while (i < len && /\s/.test(s[i])) i += 1;
            if (i < len && (s[i] === '"' || s[i] === "'")) {
                const quote = s[i++];
                const valStart = i;
                while (i < len && s[i] !== quote) i += 1;
                val = s.slice(valStart, i);
                if (i < len && s[i] === quote) i += 1;
            } else {
                const valStart = i;
                while (i < len && !/[\s>]/.test(s[i])) i += 1;
                val = s.slice(valStart, i);
            }
        }
        out[name] = val.trim();
    }
    return out;
}

/** Tìm vị trí dấu `>` kết thúc thẻ mở (bỏ qua `>` nằm trong chuỗi trích dẫn `"..."` hoặc `'...'`). */
export function findTagCloseIndex(html: string, startLt: number): number {
    let i = startLt + 1;
    let quote: string | null = null;
    const len = html.length;
    while (i < len) {
        const ch = html[i];
        if (quote) {
            if (ch === quote) quote = null;
        } else if (ch === '"' || ch === "'") {
            quote = ch;
        } else if (ch === '>') {
            return i;
        }
        i += 1;
    }
    return -1;
}

function stripTagsQuick(fragment: string): string {
    return fragment
        .replace(/<!--[\s\S]*?-->/g, ' ')
        .replace(/<(script|style|noscript|svg)\b[^>]*>[\s\S]*?<\/\1>/gi, ' ')
        .replace(/<[^>]+>/g, ' ')
        .replace(/\s+/g, ' ')
        .trim();
}

function parseHtmlElements(html: string, maxNodes = 4000): ParsedElement[] {
    const nodes: ParsedElement[] = [];
    const stack: number[] = [];
    const len = html.length;
    let i = 0;

    while (i < len && nodes.length < maxNodes) {
        const lt = html.indexOf('<', i);
        if (lt === -1) break;

        if (html.startsWith('<!--', lt)) {
            const endC = html.indexOf('-->', lt + 4);
            i = endC === -1 ? len : endC + 3;
            continue;
        }
        if (html[lt + 1] === '!' || html[lt + 1] === '?') {
            const gt = html.indexOf('>', lt + 2);
            i = gt === -1 ? len : gt + 1;
            continue;
        }

        const gt = findTagCloseIndex(html, lt);
        if (gt === -1) break;
        const inside = html.slice(lt + 1, gt).trim();
        if (!inside) {
            i = gt + 1;
            continue;
        }

        if (inside[0] === '/') {
            const closeTag = inside.slice(1).split(/\s+/)[0].toLowerCase();
            // Đóng khớp từ đỉnh stack trở xuống (giới hạn 8 tầng để chịu HTML lỗi nhẹ)
            for (let s = stack.length - 1; s >= Math.max(0, stack.length - 8); s--) {
                if (nodes[stack[s]].tag === closeTag) {
                    while (stack.length > s) {
                        const popped = stack.pop()!;
                        nodes[popped].closeStart = lt;
                    }
                    break;
                }
            }
            i = gt + 1;
            continue;
        }

        const selfClosing = inside.endsWith('/');
        const tagM = /^([a-zA-Z][a-zA-Z0-9:_-]*)/.exec(inside);
        if (!tagM) {
            i = gt + 1;
            continue;
        }
        const tag = tagM[1].toLowerCase();

        if (SKIP_RAW_TAGS.has(tag) && !selfClosing) {
            const closeRe = new RegExp(`</${tag}\\s*>`, 'i');
            const tail = html.slice(gt + 1);
            const cm = closeRe.exec(tail);
            i = cm ? gt + 1 + cm.index + cm[0].length : len;
            continue;
        }

        const attrSlice = inside.slice(tagM[0].length, selfClosing ? inside.length - 1 : inside.length);
        const attrs = parseTagAttributes(attrSlice);
        const parentIdx = stack.length > 0 ? stack[stack.length - 1] : -1;
        const pathTags = parentIdx >= 0 ? [...nodes[parentIdx].path, tag] : [tag];
        const idx = nodes.length;

        const node: ParsedElement = {
            idx,
            parentIdx,
            tag,
            attrs,
            classes: attrs.class ? attrs.class.split(/\s+/).filter(Boolean) : [],
            path: pathTags,
            children: [],
            openEnd: gt + 1,
            closeStart: selfClosing || VOID_TAGS.has(tag) ? gt + 1 : len,
            innerHtml: '',
            plainText: '',
        };
        nodes.push(node);
        if (parentIdx >= 0) {
            nodes[parentIdx].children.push(tag);
        }
        if (!selfClosing && !VOID_TAGS.has(tag)) {
            stack.push(idx);
        }
        i = gt + 1;
    }

    for (const n of nodes) {
        if (n.closeStart > n.openEnd) {
            n.innerHtml = html.slice(n.openEnd, n.closeStart);
            n.plainText = stripTagsQuick(n.innerHtml);
        }
    }
    return nodes;
}

interface SimpleSelectorPart {
    tag: string | null;
    id: string | null;
    classes: string[];
    attrChecks: { name: string; op: '' | '=' | '*=' | '^=' | '$=' | '~='; val: string }[];
}

function parseSimpleSelector(raw: string): SimpleSelectorPart | null {
    const s = raw.trim();
    if (!s) return null;
    const part: SimpleSelectorPart = { tag: null, id: null, classes: [], attrChecks: [] };
    let i = 0;
    const len = s.length;
    if (s[i] === '*') {
        i += 1;
    } else if (/[a-zA-Z]/.test(s[i])) {
        const m = /^[a-zA-Z][a-zA-Z0-9:_-]*/.exec(s);
        if (m) {
            part.tag = m[0].toLowerCase();
            i += m[0].length;
        }
    }
    while (i < len) {
        if (s[i] === '#') {
            const m = /^#([a-zA-Z0-9_-]+)/.exec(s.slice(i));
            if (!m) return null;
            part.id = m[1];
            i += m[0].length;
        } else if (s[i] === '.') {
            const m = /^\.([a-zA-Z0-9_-]+)/.exec(s.slice(i));
            if (!m) return null;
            part.classes.push(m[1]);
            i += m[0].length;
        } else if (s[i] === '[') {
            const endB = s.indexOf(']', i + 1);
            if (endB === -1) return null;
            const inner = s.slice(i + 1, endB).trim();
            const am = /^([a-zA-Z0-9:_-]+)(?:\s*([*^$~]?=)\s*(?:"([^"]*)"|'([^']*)'|([^\s\]]+)))?$/.exec(inner);
            if (!am) return null;
            part.attrChecks.push({
                name: am[1].toLowerCase(),
                op: (am[2] as SimpleSelectorPart['attrChecks'][number]['op']) || '',
                val: am[3] ?? am[4] ?? am[5] ?? '',
            });
            i = endB + 1;
        } else if (s[i] === ':') {
            // Bỏ qua pseudo đơn giản không ảnh hưởng matching cơ bản
            const m = /^::?[a-zA-Z0-9_-]+(?:\([^)]*\))?/.exec(s.slice(i));
            if (!m) return null;
            i += m[0].length;
        } else {
            return null;
        }
    }
    return part;
}

function matchesSimple(node: ParsedElement, part: SimpleSelectorPart): boolean {
    if (part.tag && node.tag !== part.tag) return false;
    if (part.id && node.attrs.id !== part.id) return false;
    for (const cls of part.classes) {
        if (!node.classes.includes(cls)) return false;
    }
    for (const ac of part.attrChecks) {
        if (!(ac.name in node.attrs)) return false;
        const actual = node.attrs[ac.name] || '';
        if (ac.op === '=' && actual !== ac.val) return false;
        if (ac.op === '*=' && !actual.includes(ac.val)) return false;
        if (ac.op === '^=' && !actual.startsWith(ac.val)) return false;
        if (ac.op === '$=' && !actual.endsWith(ac.val)) return false;
        if (ac.op === '~=' && !actual.split(/\s+/).includes(ac.val)) return false;
    }
    return true;
}

interface SelectorStep {
    part: SimpleSelectorPart;
    combinatorFromPrev: 'desc' | 'child' | null;
}

function parseSingleSelectorChain(selector: string): SelectorStep[] | null {
    const tokens = selector
        .trim()
        .replace(/\s*>\s*/g, ' > ')
        .split(/\s+/)
        .filter(Boolean);
    if (tokens.length === 0) return null;
    const steps: SelectorStep[] = [];
    let nextComb: 'desc' | 'child' | null = null;
    for (const tok of tokens) {
        if (tok === '>') {
            nextComb = 'child';
            continue;
        }
        const parsed = parseSimpleSelector(tok);
        if (!parsed) return null;
        steps.push({ part: parsed, combinatorFromPrev: steps.length === 0 ? null : nextComb || 'desc' });
        nextComb = null;
    }
    return steps.length > 0 ? steps : null;
}

function matchesChain(node: ParsedElement, nodes: ParsedElement[], chain: SelectorStep[]): boolean {
    const last = chain[chain.length - 1];
    if (!matchesSimple(node, last.part)) return false;

    const matchUp = (curIdx: number, stepIdx: number): boolean => {
        if (stepIdx < 0) return true;
        const comb = chain[stepIdx + 1].combinatorFromPrev;
        const targetPart = chain[stepIdx].part;
        const parentIdx = nodes[curIdx].parentIdx;
        if (parentIdx < 0) return false;
        if (comb === 'child') {
            return matchesSimple(nodes[parentIdx], targetPart) && matchUp(parentIdx, stepIdx - 1);
        }
        let anc = parentIdx;
        while (anc >= 0) {
            if (matchesSimple(nodes[anc], targetPart) && matchUp(anc, stepIdx - 1)) return true;
            anc = nodes[anc].parentIdx;
        }
        return false;
    };

    return matchUp(node.idx, chain.length - 2);
}

/** Độ tương đồng chuỗi nhanh O(L) (Sørensen–Dice bigram). */
export function stringSimilarity(a: string, b: string): number {
    const s1 = String(a || '').trim().toLowerCase();
    const s2 = String(b || '').trim().toLowerCase();
    if (!s1 && !s2) return 1.0;
    if (!s1 || !s2) return 0.0;
    if (s1 === s2) return 1.0;
    if (s1.length < 2 || s2.length < 2) {
        return s1[0] === s2[0] ? 0.5 : 0.0;
    }
    const bg1 = new Map<string, number>();
    for (let i = 0; i < s1.length - 1; i++) {
        const bg = s1.slice(i, i + 2);
        bg1.set(bg, (bg1.get(bg) || 0) + 1);
    }
    let overlap = 0;
    for (let i = 0; i < s2.length - 1; i++) {
        const bg = s2.slice(i, i + 2);
        const cnt = bg1.get(bg) || 0;
        if (cnt > 0) {
            overlap += 1;
            bg1.set(bg, cnt - 1);
        }
    }
    return (2 * overlap) / (s1.length - 1 + (s2.length - 1));
}

function tokenListSimilarity(a: string[], b: string[]): number {
    if (a.length === 0 && b.length === 0) return 1.0;
    if (a.length === 0 || b.length === 0) return 0.0;
    const bag = new Map<string, number>();
    for (const x of a) bag.set(x, (bag.get(x) || 0) + 1);
    let common = 0;
    for (const y of b) {
        const c = bag.get(y) || 0;
        if (c > 0) {
            common += 1;
            bag.set(y, c - 1);
        }
    }
    const dice = (2 * common) / (a.length + b.length);
    const minLen = Math.min(a.length, b.length);
    let posEq = 0;
    for (let i = 0; i < minLen; i++) {
        if (a[i] === b[i]) posEq += 1;
    }
    const posRatio = posEq / Math.max(a.length, b.length);
    return dice * 0.65 + posRatio * 0.35;
}

function dictSimilarity(d1: Record<string, string>, d2: Record<string, string>): number {
    const k1 = Object.keys(d1).sort();
    const k2 = Object.keys(d2).sort();
    const keySim = tokenListSimilarity(k1, k2);
    if (k1.length === 0 && k2.length === 0) return 1.0;
    const unionKeys = Array.from(new Set([...k1, ...k2]));
    let valSum = 0;
    for (const k of unionKeys) {
        if (k in d1 && k in d2) {
            valSum += stringSimilarity(d1[k], d2[k]);
        }
    }
    return keySim * 0.5 + (valSum / unionKeys.length) * 0.5;
}

function buildSignature(node: ParsedElement, nodes: ParsedElement[], originalSelector: string): ElementSignature {
    const parent = node.parentIdx >= 0 ? nodes[node.parentIdx] : null;
    const siblings = parent
        ? parent.children.filter((_t, idx) => idx < 20)
        : [];
    const cleanAttrs: Record<string, string> = {};
    for (const [k, v] of Object.entries(node.attrs)) {
        if (k === 'style') continue;
        cleanAttrs[k] = v.slice(0, 160);
    }
    const parentAttribs: Record<string, string> = {};
    if (parent) {
        for (const [k, v] of Object.entries(parent.attrs)) {
            if (k === 'style') continue;
            parentAttribs[k] = v.slice(0, 160);
        }
    }
    return {
        tag: node.tag,
        attributes: cleanAttrs,
        textSnippet: node.plainText.slice(0, 120),
        path: node.path.slice(-10),
        parentName: parent ? parent.tag : '',
        parentAttribs,
        siblings: siblings.slice(0, 16),
        children: node.children.slice(0, 20),
        originalSelector,
        savedAt: new Date().toISOString(),
    };
}

/** Chấm điểm tương đồng 0..100% giữa chữ ký cũ và node ứng viên (mô phỏng `Scrapling Selector.__calculate_similarity_score`). */
export function calculateElementSimilarity(saved: ElementSignature, candidate: ElementSignature): number {
    let score = 0;
    let checks = 0;

    score += saved.tag === candidate.tag ? 1.0 : 0.0;
    checks += 1;

    score += dictSimilarity(saved.attributes, candidate.attributes);
    checks += 1;

    for (const attr of ['class', 'id', 'role', 'itemprop']) {
        if (saved.attributes[attr]) {
            score += stringSimilarity(saved.attributes[attr], candidate.attributes[attr] || '');
            checks += 1;
        }
    }

    score += tokenListSimilarity(saved.path, candidate.path);
    checks += 1;

    if (saved.parentName) {
        score += saved.parentName === candidate.parentName ? 1.0 : 0.0;
        checks += 1;
        score += dictSimilarity(saved.parentAttribs, candidate.parentAttribs);
        checks += 1;
    }

    if (saved.siblings.length > 0) {
        score += tokenListSimilarity(saved.siblings, candidate.siblings);
        checks += 1;
    }

    if (saved.children.length > 0) {
        score += tokenListSimilarity(saved.children, candidate.children);
        checks += 1;
    }

    // Chỉ so sánh text nếu nhãn ngắn (tránh phạt nhầm khi tái sử dụng chữ ký giữa các bài viết khác nhau)
    if (saved.textSnippet && saved.textSnippet.length <= 60) {
        score += stringSimilarity(saved.textSnippet, candidate.textSnippet) * 0.5;
        checks += 0.5;
    }

    return Math.round((score / Math.max(1, checks)) * 10000) / 100;
}

export function selectWithAdaptiveFallback(
    html: string,
    selectorList: string,
    opts?: {
        store?: SelectorSignatureStore;
        hostname?: string;
        identifier?: string;
        adaptive?: boolean;
        autoSave?: boolean;
        minTextChars?: number;
        minSimilarityPct?: number;
    },
): AdaptiveSelectResult {
    const empty: AdaptiveSelectResult = {
        matched: false,
        relocated: false,
        similarityPct: 0,
        matchedSelector: '',
        innerHtml: '',
        text: '',
        attrs: {},
    };
    const rawSelectors = String(selectorList || '')
        .split(',')
        .map((s) => s.trim())
        .filter(Boolean);
    if (rawSelectors.length === 0) return empty;

    const minText = Math.max(0, opts?.minTextChars ?? 0);
    const nodes = parseHtmlElements(html);
    if (nodes.length === 0) return empty;

    // 1) Khớp trực tiếp theo danh sách CSS selector cấu hình
    for (const sel of rawSelectors) {
        const chain = parseSingleSelectorChain(sel);
        if (!chain) continue;
        for (const node of nodes) {
            if (matchesChain(node, nodes, chain) && node.plainText.length >= minText) {
                if (opts?.autoSave !== false && opts?.store && opts.hostname && opts.identifier) {
                    opts.store.set(opts.hostname, opts.identifier, buildSignature(node, nodes, sel));
                }
                return {
                    matched: true,
                    relocated: false,
                    similarityPct: 100,
                    matchedSelector: sel,
                    innerHtml: node.innerHtml,
                    text: node.plainText,
                    attrs: node.attrs,
                };
            }
        }
    }

    // 2) Tự phục hồi (Adaptive Relocation) nếu web đổi class/id và có chữ ký đã lưu
    if (opts?.adaptive && opts?.store && opts.hostname && opts.identifier) {
        const saved = opts.store.get(opts.hostname, opts.identifier);
        if (!saved) return empty;
        const threshold = Math.max(25, Math.min(95, opts.minSimilarityPct ?? 45));
        let bestNode: ParsedElement | null = null;
        let bestScore = -1;

        for (const node of nodes) {
            if (WRAPPER_TAGS.has(node.tag) && saved.tag !== node.tag) continue;
            if (node.plainText.length < minText) continue;
            const candSig = buildSignature(node, nodes, saved.originalSelector);
            const sc = calculateElementSimilarity(saved, candSig);
            if (sc > bestScore) {
                bestScore = sc;
                bestNode = node;
            }
        }
        if (bestNode && bestScore >= threshold) {
            if (opts.autoSave !== false) {
                opts.store.set(opts.hostname, opts.identifier, buildSignature(bestNode, nodes, saved.originalSelector));
            }
            return {
                matched: true,
                relocated: true,
                similarityPct: bestScore,
                matchedSelector: `adaptive(${saved.originalSelector})`,
                innerHtml: bestNode.innerHtml,
                text: bestNode.plainText,
                attrs: bestNode.attrs,
            };
        }
    }

    return empty;
}
