/**
 * Checkpoint phục hồi trạng thái nguyên tử (`RecoverableCheckpoint` — lấy cảm hứng từ `RecoverableState`
 * của Crawlee v4) & HTTP client gửi batch ứng viên tới `POST /api/v1/learning/web-ingest`
 * (qua cổng `SK-18` vào `knowledge_staging_buffer` chờ duyệt Tab 3 / Telegram 08:30).
 */

import fs from 'node:fs/promises';
import path from 'node:path';
import type { CrawlerMode } from './policy.ts';
import { AfterCommitError, NonRetryableError } from './dedup-and-throttle.ts';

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

export interface CheckpointEntry {
    url: string;
    sourceId: string;
    contentHash: string;
    etag: string;
    lastModified: string;
    updatedAt: string;
}

interface CheckpointFileShape {
    version: string;
    updatedAt: string;
    entries: Record<string, CheckpointEntry>;
}

export class RecoverableCheckpoint {
    readonly #filePath: string;
    #entries: Record<string, CheckpointEntry> = {};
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
        } catch {
            this.#entries = {};
        }
    }

    get(urlHash: string): CheckpointEntry | undefined {
        return this.#entries[urlHash];
    }

    set(urlHash: string, entry: CheckpointEntry): void {
        this.#entries[urlHash] = entry;
        this.#dirty = true;
    }

    get size(): number {
        return Object.keys(this.#entries).length;
    }

    /** Ghi nguyên tử bằng tệp tạm + `rename` để tránh hỏng checkpoint khi mất điện / kill giữa chừng. */
    async save(): Promise<void> {
        if (!this.#dirty) return;
        const dir = path.dirname(this.#filePath);
        await fs.mkdir(dir, { recursive: true });
        const payload: CheckpointFileShape = {
            version: '1.0',
            updatedAt: new Date().toISOString(),
            entries: this.#entries,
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
): Promise<BridgeSubmitSummary> {
    if (opts.dryRun) {
        const outDir = path.resolve(opts.storageDir);
        await fs.mkdir(outDir, { recursive: true });
        const outFile = path.join(outDir, 'dry-run-batch.json');
        await fs.writeFile(
            outFile,
            JSON.stringify({ worker_run_id: opts.workerRunId, count: documents.length, documents }, null, 2),
            'utf8',
        );
        return {
            mode: 'dry_run',
            totalSent: documents.length,
            stagedCount: 0,
            duplicateCount: 0,
            blockedAllowlistCount: 0,
            blockedPolicyCount: 0,
            noiseSkippedCount: 0,
            dryRunFile: outFile,
        };
    }

    const bSize = Math.max(1, Math.min(50, opts.batchSize ?? 25));
    const endpoint = `${opts.apiBaseUrl.replace(/\/+$/, '')}/api/v1/learning/web-ingest`;
    const headers: Record<string, string> = {
        'Content-Type': 'application/json',
        Accept: 'application/json',
    };
    if (opts.workerToken?.trim()) headers['X-Worker-Token'] = opts.workerToken.trim();
    if (opts.accessPassword?.trim()) headers['X-Access-Password'] = opts.accessPassword.trim();

    const summary: BridgeSubmitSummary = {
        mode: 'api',
        totalSent: 0,
        stagedCount: 0,
        duplicateCount: 0,
        blockedAllowlistCount: 0,
        blockedPolicyCount: 0,
        noiseSkippedCount: 0,
    };

    for (let i = 0; i < documents.length; i += bSize) {
        const chunk = documents.slice(i, i + bSize);
        let respJson: Record<string, unknown> | null = null;
        let lastErr: unknown;

        for (let attempt = 1; attempt <= 3; attempt++) {
            try {
                const res = await fetch(endpoint, {
                    method: 'POST',
                    headers,
                    body: JSON.stringify({ worker_run_id: opts.workerRunId, documents: chunk }),
                    signal: AbortSignal.timeout(30_000),
                });
                if (res.status >= 400 && res.status < 500) {
                    const text = (await res.text()).slice(0, 300);
                    throw new NonRetryableError(`Staging API từ chối batch (HTTP ${res.status}): ${text}`);
                }
                if (!res.ok) {
                    throw new Error(`Staging API lỗi tạm thời HTTP ${res.status}`);
                }
                respJson = (await res.json()) as Record<string, unknown>;
                break;
            } catch (err) {
                if (err instanceof NonRetryableError) throw err;
                lastErr = err;
                if (attempt < 3) {
                    await new Promise((r) => setTimeout(r, attempt * 1500));
                }
            }
        }

        if (!respJson) {
            throw new Error(`Không gửi được batch tới ${endpoint}: ${String(lastErr)}`);
        }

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

    return summary;
}
