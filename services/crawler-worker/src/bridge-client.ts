/**
 * Checkpoint phục hồi trạng thái nguyên tử (`RecoverableCheckpoint` — lưu kèm `domainDeadlines`
 * wall-clock kiểu Scrapy `_delay_deadline`, `cacheExpiresAtMs` RFC 9111 & `lastmod`)
 * và client đẩy batch Markdown (`/api/v1/learning/web-ingest`) + tệp đính kèm (`/api/v1/learning/web-ingest-file`).
 */

import fs from 'node:fs/promises';
import path from 'node:path';
import type { CrawlerMode } from './policy.ts';
import {
    AfterCommitError,
    NonRetryableError,
    type PersistedDomainDeadline,
} from './dedup-and-throttle.ts';

export interface StagedWebDocument {
    source_id: string;
    url: string;
    title: string;
    content_markdown: string;
    summary_vi: string;
    target_bucket: string;
    knowledge_category: string;
    published_date: string;
    etag: string;
    last_modified: string;
    crawler_mode: CrawlerMode;
    confidence_score: number;
    robots_checked: true;
    metadata: Record<string, unknown>;
}

export interface StagedAttachmentFile {
    source_id: string;
    url: string;
    filename: string;
    ext: string;
    contentType: string;
    bytes: Uint8Array;
    fileSha256: string;
    parentPageUrl: string;
    title: string;
    publishedDate: string;
    etag: string;
    lastModified: string;
    crawlerMode: CrawlerMode;
}

export interface CheckpointEntry {
    url: string;
    sourceId: string;
    contentHash: string;
    etag: string;
    lastModified: string;
    lastmod?: string;
    cacheExpiresAtMs?: number;
    updatedAt: string;
}

interface CheckpointFileShape {
    version: string;
    updatedAt: string;
    entries: Record<string, CheckpointEntry>;
    domainDeadlines?: Record<string, PersistedDomainDeadline>;
}

export class RecoverableCheckpoint {
    readonly #filePath: string;
    #entries: Record<string, CheckpointEntry> = {};
    #domainDeadlines: Record<string, PersistedDomainDeadline> = {};
    #dirty = false;

    constructor(storageDir: string) {
        this.#filePath = path.join(path.resolve(storageDir), 'state', 'checkpoint.json');
    }

    async load(): Promise<void> {
        try {
            const raw = await fs.readFile(this.#filePath, 'utf8');
            const parsed = JSON.parse(raw) as Partial<CheckpointFileShape>;
            if (parsed && parsed.entries && typeof parsed.entries === 'object') {
                this.#entries = parsed.entries;
            }
            if (parsed && parsed.domainDeadlines && typeof parsed.domainDeadlines === 'object') {
                this.#domainDeadlines = parsed.domainDeadlines;
            }
        } catch {
            this.#entries = {};
            this.#domainDeadlines = {};
        }
    }

    get(urlHash: string): CheckpointEntry | undefined {
        return this.#entries[urlHash];
    }

    set(urlHash: string, entry: CheckpointEntry): void {
        this.#entries[urlHash] = entry;
        this.#dirty = true;
    }

    getDomainDeadlines(): Record<string, PersistedDomainDeadline> {
        return this.#domainDeadlines;
    }

    setDomainDeadlines(deadlines: Record<string, PersistedDomainDeadline>): void {
        if (Object.keys(deadlines).length > 0 || Object.keys(this.#domainDeadlines).length > 0) {
            this.#domainDeadlines = deadlines;
            this.#dirty = true;
        }
    }

    get size(): number {
        return Object.keys(this.#entries).length;
    }

    async save(): Promise<void> {
        if (!this.#dirty) return;
        const dir = path.dirname(this.#filePath);
        await fs.mkdir(dir, { recursive: true });
        const payload: CheckpointFileShape = {
            version: '1.1',
            updatedAt: new Date().toISOString(),
            entries: this.#entries,
            domainDeadlines: this.#domainDeadlines,
        };
        const tmpPath = `${this.#filePath}.tmp.${process.pid}`;
        await fs.writeFile(tmpPath, JSON.stringify(payload, null, 2), 'utf8');
        await fs.rename(tmpPath, this.#filePath);
        this.#dirty = false;
    }
}

export interface BridgeSubmitOptions {
    apiBaseUrl: string;
    workerRunId: string;
    workerToken?: string;
    accessPassword?: string;
    dryRun?: boolean;
    storageDir: string;
    batchSize?: number;
}

export interface BridgeSubmitSummary {
    mode: 'dry_run' | 'api';
    totalSent: number;
    attachmentsSent: number;
    stagedCount: number;
    duplicateCount: number;
    blockedAllowlistCount: number;
    blockedPolicyCount: number;
    noiseSkippedCount: number;
    dryRunFile?: string;
}

export async function submitDocumentsToStaging(
    documents: StagedWebDocument[],
    opts: BridgeSubmitOptions,
    attachments: StagedAttachmentFile[] = [],
): Promise<BridgeSubmitSummary> {
    if (opts.dryRun) {
        const outDir = path.resolve(opts.storageDir);
        await fs.mkdir(outDir, { recursive: true });
        const outFile = path.join(outDir, 'dry-run-batch.json');
        const attPreview = attachments.map((a) => ({
            source_id: a.source_id,
            url: a.url,
            filename: a.filename,
            ext: a.ext,
            bytes_len: a.bytes.byteLength,
            file_sha256: a.fileSha256,
            parent_page_url: a.parentPageUrl,
        }));
        await fs.writeFile(
            outFile,
            JSON.stringify(
                {
                    worker_run_id: opts.workerRunId,
                    count: documents.length,
                    attachments_count: attachments.length,
                    documents,
                    attachments: attPreview,
                },
                null,
                2,
            ),
            'utf8',
        );
        return {
            mode: 'dry_run',
            totalSent: documents.length,
            attachmentsSent: attachments.length,
            stagedCount: 0,
            duplicateCount: 0,
            blockedAllowlistCount: 0,
            blockedPolicyCount: 0,
            noiseSkippedCount: 0,
            dryRunFile: outFile,
        };
    }

    const base = opts.apiBaseUrl.replace(/\/+$/, '');
    const authHeaders: Record<string, string> = { Accept: 'application/json' };
    if (opts.workerToken?.trim()) authHeaders['X-Worker-Token'] = opts.workerToken.trim();
    if (opts.accessPassword?.trim()) authHeaders['X-Access-Password'] = opts.accessPassword.trim();

    const summary: BridgeSubmitSummary = {
        mode: 'api',
        totalSent: 0,
        attachmentsSent: 0,
        stagedCount: 0,
        duplicateCount: 0,
        blockedAllowlistCount: 0,
        blockedPolicyCount: 0,
        noiseSkippedCount: 0,
    };

    // 1) Gửi lô tài liệu Markdown
    const bSize = Math.max(1, Math.min(50, opts.batchSize ?? 25));
    const docEndpoint = `${base}/api/v1/learning/web-ingest`;
    for (let i = 0; i < documents.length; i += bSize) {
        const chunk = documents.slice(i, i + bSize);
        let respJson: Record<string, unknown> | null = null;
        let lastErr: unknown;

        for (let attempt = 1; attempt <= 3; attempt++) {
            try {
                const res = await fetch(docEndpoint, {
                    method: 'POST',
                    headers: { ...authHeaders, 'Content-Type': 'application/json' },
                    body: JSON.stringify({ worker_run_id: opts.workerRunId, documents: chunk }),
                    signal: AbortSignal.timeout(30_000),
                });
                if (res.status >= 400 && res.status < 500) {
                    const text = (await res.text()).slice(0, 300);
                    throw new NonRetryableError(`Staging API từ chối batch (HTTP ${res.status}): ${text}`);
                }
                if (!res.ok) throw new Error(`Staging API lỗi tạm thời HTTP ${res.status}`);
                respJson = (await res.json()) as Record<string, unknown>;
                break;
            } catch (err) {
                if (err instanceof NonRetryableError) throw err;
                lastErr = err;
                if (attempt < 3) await new Promise((r) => setTimeout(r, attempt * 1500));
            }
        }
        if (!respJson) throw new Error(`Không gửi được batch tới ${docEndpoint}: ${String(lastErr)}`);

        try {
            summary.totalSent += chunk.length;
            summary.stagedCount += Number(respJson.staged_count || 0);
            summary.duplicateCount += Number(respJson.duplicate_count || 0);
            summary.blockedAllowlistCount += Number(respJson.blocked_allowlist_count || 0);
            summary.blockedPolicyCount += Number(respJson.blocked_policy_count || 0);
            summary.noiseSkippedCount += Number(respJson.noise_skipped_count || 0);
        } catch (err) {
            throw new AfterCommitError(`Lỗi tổng hợp phản hồi sau khi API đã ghi batch: ${String(err)}`);
        }
    }

    // 2) Gửi từng tệp đính kèm (.pdf/.docx/.xlsx) tới SK-14/SK-13 -> SK-18 -> Staging
    const fileEndpoint = `${base}/api/v1/learning/web-ingest-file`;
    for (const att of attachments) {
        const fd = new FormData();
        const blob = new Blob([Buffer.from(att.bytes.buffer, att.bytes.byteOffset, att.bytes.byteLength)], {
            type: att.contentType || 'application/octet-stream',
        });
        fd.append('file', blob, att.filename);
        fd.append('source_id', att.source_id);
        fd.append('url', att.url);
        fd.append('title', att.title);
        fd.append('parent_page_url', att.parentPageUrl);
        fd.append('published_date', att.publishedDate);
        fd.append('etag', att.etag);
        fd.append('last_modified', att.lastModified);
        fd.append('worker_run_id', opts.workerRunId);
        fd.append('robots_checked', 'true');
        fd.append('crawler_mode', att.crawlerMode);

        const res = await fetch(fileEndpoint, {
            method: 'POST',
            headers: authHeaders,
            body: fd,
            signal: AbortSignal.timeout(120_000),
        });
        if (res.status === 401 || res.status === 403 || res.status === 400 || res.status === 413) {
            summary.blockedAllowlistCount += 1;
            continue;
        }
        if (!res.ok) continue;
        const rj = (await res.json()) as Record<string, unknown>;
        summary.attachmentsSent += 1;
        const st = String(rj.status || '');
        if (st === 'staged') summary.stagedCount += 1;
        else if (st === 'duplicate_skipped') summary.duplicateCount += 1;
        else if (st === 'blocked_policy') summary.blockedPolicyCount += 1;
        else if (st === 'noise_skipped') summary.noiseSkippedCount += 1;
    }

    return summary;
}
