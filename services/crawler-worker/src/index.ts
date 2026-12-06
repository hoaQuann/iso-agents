/**
 * CLI Entrypoint cho Sidecar Crawler Worker (`services/crawler-worker/`).
 * Chạy trực tiếp trên Node >= 22.15 (`node src/index.ts --check-config`).
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import {
    isSafePublicUrl,
    loadAllowlistFromApi,
    loadAllowlistFromFile,
    type AuthorizedSourcesConfig,
} from './policy.ts';
import { PauseController, runAuthorizedCrawlerOnce } from './engine.ts';
import { ResponseReplayCache } from './bridge-client.ts';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const WORKER_ROOT = path.resolve(__dirname, '..');

function loadLocalDotEnvIfPresent(): void {
    const envPath = path.join(WORKER_ROOT, '.env');
    if (!fs.existsSync(envPath)) return;
    const lines = fs.readFileSync(envPath, 'utf8').split(/\r?\n/);
    for (const raw of lines) {
        const line = raw.trim();
        if (!line || line.startsWith('#')) continue;
        const eq = line.indexOf('=');
        if (eq <= 0) continue;
        const k = line.slice(0, eq).trim();
        let v = line.slice(eq + 1).trim();
        if ((v.startsWith('"') && v.endsWith('"')) || (v.startsWith("'") && v.endsWith("'"))) {
            v = v.slice(1, -1);
        }
        if (!(k in process.env)) process.env[k] = v;
    }
}

interface CliArgs {
    configPath: string;
    fromApi: boolean;
    onlySourceId: string;
    dryRun: boolean;
    devCache: boolean;
    clearDevCache: boolean;
    checkConfig: boolean;
    once: boolean;
    intervalHours: number;
    maxPages?: number;
    help: boolean;
}

function parseCliArgs(argv: string[]): CliArgs {
    const defaultCfg = path.resolve(
        WORKER_ROOT,
        process.env.ALLOWLIST_CONFIG_PATH || '../../configs/authorized_web_sources.yaml',
    );
    const out: CliArgs = {
        configPath: defaultCfg,
        fromApi: (process.env.LOAD_CONFIG_FROM_API || '').toLowerCase() === 'true',
        onlySourceId: '',
        dryRun: false,
        devCache: false,
        clearDevCache: false,
        checkConfig: false,
        once: false,
        intervalHours: Math.max(1, Number(process.env.CRAWLER_INTERVAL_HOURS || 12) || 12),
        help: false,
    };

    for (let i = 0; i < argv.length; i++) {
        const a = argv[i];
        if (a === '--help' || a === '-h') out.help = true;
        else if (a === '--dry-run') out.dryRun = true;
        else if (a === '--dev-cache') out.devCache = true;
        else if (a === '--clear-dev-cache') out.clearDevCache = true;
        else if (a === '--check-config') out.checkConfig = true;
        else if (a === '--once') out.once = true;
        else if (a === '--from-api') out.fromApi = true;
        else if (a === '--config' && argv[i + 1]) out.configPath = path.resolve(argv[++i]);
        else if (a === '--source' && argv[i + 1]) out.onlySourceId = argv[++i].trim();
        else if (a === '--interval-hours' && argv[i + 1]) {
            out.intervalHours = Math.max(1, Number(argv[++i]) || 12);
        } else if (a === '--max-pages' && argv[i + 1]) {
            out.maxPages = Math.max(1, Math.floor(Number(argv[++i]) || 1));
        }
    }
    return out;
}

function printHelp(): void {
    console.log(`iso-agent-crawler-worker v1.2 (Sidecar Giai đoạn 2 — Fail-Closed Allowlist + robots.txt)

Cách dùng:
  node src/index.ts --check-config              Kiểm tra cấu hình allowlist (an toàn, không gọi web)
  node src/index.ts --once --dry-run            Chạy thử 1 lượt & lưu JSON tại ./storage/dry-run-batch.json
  node src/index.ts --once --dev-cache          Phát lại response offline (./storage/dev-cache) để debug parser
  node src/index.ts --once [--source <id>]      Chạy 1 lượt & đẩy ứng viên vào Staging API (SK-18)
  node src/index.ts --interval-hours 12         Chạy nền định kỳ mỗi 12 giờ (Ctrl+C lần 1 = pause & lưu queue)

Tùy chọn:
  --config <path>    Đường dẫn authorized_web_sources.yaml (mặc định ../../configs/authorized_web_sources.yaml)
  --from-api         Tải allowlist JSON trực tiếp từ GET /api/v1/learning/web-sources
  --source <id>      Chỉ chạy 1 nguồn theo id trong allowlist
  --max-pages <N>    Giới hạn tạm số trang/nguồn cho lượt chạy này
  --dry-run          Không đẩy lên API & không ghi đè checkpoint
  --dev-cache        Lưu & phát lại HTTP response ra ./storage/dev-cache/ (không gọi lại server nguồn)
  --clear-dev-cache  Xóa toàn bộ ./storage/dev-cache/*.json rồi thoát
`);
}

function printConfigAudit(cfg: AuthorizedSourcesConfig, originLabel: string): void {
    const enabledList = cfg.sources.filter((s) => s.enabled);
    console.log('=== KIỂM TRA ALLOWLIST NGUỒN WEB ĐƯỢC CẤP PHÉP ===');
    console.log(`Nguồn cấu hình : ${originLabel}`);
    console.log(`Trạng thái     : ${cfg.enabled ? 'ENABLED (đang bật)' : 'DISABLED (fail-closed — an toàn)'}`);
    console.log(`User-Agent     : ${cfg.defaults.user_agent}`);
    console.log(`robots.txt     : BẮT BUỘC (respect_robots_txt=${cfg.defaults.respect_robots_txt})`);
    console.log(
        `Giới hạn tốc độ: delay ${cfg.defaults.min_crawl_delay_secs}s..${cfg.defaults.max_crawl_delay_secs}s | AutoThrottle=${cfg.defaults.autothrottle_enabled} (target=${cfg.defaults.autothrottle_target_concurrency}) | <= ${cfg.defaults.max_requests_per_minute} req/phút | concurrency <= ${cfg.defaults.max_concurrency}`,
    );
    console.log(
        `Chống bẫy & RAM: max_depth=${cfg.defaults.max_depth} (${cfg.defaults.depth_strategy.toUpperCase()}) | max_url_len=${cfg.defaults.max_url_length} | max_resp=${cfg.defaults.max_response_mb}MB | max_active_RAM=${cfg.defaults.max_active_response_mb}MB | max_xml_gunzip=${cfg.defaults.max_decompressed_xml_mb}MB`,
    );
    console.log(
        `CloseSpider    : timeout=${cfg.defaults.max_run_secs}s | no_item=${cfg.defaults.timeout_no_item_secs}s | max_err=${cfg.defaults.max_error_count} | HTTP_cache=${cfg.defaults.respect_http_cache} | strip_utm=${cfg.defaults.strip_tracking_params}`,
    );
    console.log(
        `AI & DOM v1.2  : sanitize_for_ai=${cfg.defaults.sanitize_for_ai} | adaptive_selectors=${cfg.defaults.adaptive_selectors} | disable_resources=${cfg.defaults.disable_resources} | shadow_dom=${cfg.defaults.pierce_shadow_dom} | sitemap_alt=${cfg.defaults.sitemap_alternate_links}`,
    );
    console.log(`Mã HTTP dừng   : ${cfg.defaults.reject_http_statuses.join(', ')} (AccessRestrictedError — không bypass)`);
    console.log(`Số nguồn       : ${enabledList.length} đang bật / ${cfg.sources.length} tổng cộng`);

    let warnings = 0;
    for (const s of cfg.sources) {
        console.log(
            `  - [${s.enabled ? 'ON ' : 'OFF'}] ${s.id} | mode=${s.mode} | bucket=${s.target_bucket} | hosts=${s.allowed_hostnames.join(', ') || '(trống)'} | seeds=${s.seed_urls.length}`,
        );
        for (const u of s.seed_urls) {
            const chk = isSafePublicUrl(u);
            if (!chk.ok) {
                console.log(`      [CẢNH BÁO SSRF/URL] ${u} -> ${chk.reason}`);
                warnings += 1;
            }
        }
        if (s.enabled && !s.license_note) {
            console.log(`      [LƯU Ý] Nên bổ sung license_note ghi rõ căn cứ cấp phép cho '${s.id}'.`);
        }
    }
    if (!cfg.enabled || enabledList.length === 0) {
        console.log('-> Worker sẵn sàng ở trạng thái chờ. Khi có danh sách web/API được cấp phép, điền vào configs/authorized_web_sources.yaml và đặt enabled: true.');
    } else if (warnings > 0) {
        console.log(`-> Phát hiện ${warnings} seed URL không hợp lệ (sẽ tự động bị chặn).`);
    }
}

async function main(): Promise<void> {
    loadLocalDotEnvIfPresent();
    const args = parseCliArgs(process.argv.slice(2));
    if (args.help) {
        printHelp();
        return;
    }

    const apiBaseUrl = process.env.ISO_API_BASE_URL || 'http://127.0.0.1:8000';
    const workerToken = process.env.WEB_INGEST_TOKEN || '';
    const accessPassword = process.env.ISO_ACCESS_PASSWORD || '';
    const storageDir = path.resolve(WORKER_ROOT, process.env.CRAWLER_STORAGE_DIR || './storage');
    if (args.clearDevCache) {
        const removed = await new ResponseReplayCache(storageDir).clear();
        console.log(`[dev-cache] Đã xóa ${removed} tệp cache trong ${path.join(storageDir, 'dev-cache')}.`);
        return;
    }

    const loadCfg = async (): Promise<{ cfg: AuthorizedSourcesConfig; label: string }> => {
        if (args.fromApi) {
            return {
                cfg: await loadAllowlistFromApi(apiBaseUrl, accessPassword),
                label: `${apiBaseUrl}/api/v1/learning/web-sources`,
            };
        }
        return {
            cfg: await loadAllowlistFromFile(args.configPath),
            label: args.configPath,
        };
    };

    const { cfg, label } = await loadCfg();
    if (args.checkConfig) {
        printConfigAudit(cfg, label);
        return;
    }

    const pauseController = new PauseController();
    const handleStopSignal = () => {
        const mode = pauseController.requestPause();
        if (mode === 'graceful') {
            console.error('[crawler-worker] Đã nhận tín hiệu tạm dừng — chờ request hiện tại xong & lưu pending queue JSON (nhấn Ctrl+C lần nữa để dừng ngay)...');
        } else {
            console.error('[crawler-worker] Đang hủy ngay request hiện tại (force stop)...');
        }
    };
    process.on('SIGINT', handleStopSignal);
    process.on('SIGTERM', handleStopSignal);

    const runCycle = async (): Promise<void> => {
        const latest = await loadCfg();
        const report = await runAuthorizedCrawlerOnce({
            config: latest.cfg,
            storageDir,
            apiBaseUrl,
            workerToken,
            accessPassword,
            onlySourceId: args.onlySourceId || undefined,
            maxPagesOverride: args.maxPages,
            dryRun: args.dryRun,
            devCache: args.devCache,
            pauseController,
        });
        console.log(JSON.stringify(report, null, 2));
    };

    await runCycle();
    if (args.once || args.dryRun || pauseController.pauseRequested) return;

    const intervalMs = args.intervalHours * 3600 * 1000;
    console.log(`[scheduler] Chế độ định kỳ đang bật — lượt kế tiếp sau ${args.intervalHours} giờ.`);
    setInterval(() => {
        runCycle().catch((err) => {
            console.error('[scheduler] Lỗi lượt crawl:', err instanceof Error ? err.message : String(err));
        });
    }, intervalMs);
}

main().catch((err) => {
    console.error('[crawler-worker] Lỗi:', err instanceof Error ? err.message : String(err));
    process.exitCode = 1;
});
