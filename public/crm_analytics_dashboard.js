/* Enterprise ISO CRM 360 — Executive BI Analytics & SSOT Sync Dashboard
 * Registers "analytics" view on window.ISOCrmUI (#crmViewAnalytics).
 * Pure vanilla ES6+, 100% Nunito Day/Night high contrast, Chart.js with HTML table fallback,
 * strict ISOCrmUI.esc() & safeUrl() hygiene, zero eval/inline handlers.
 */
(function () {
  "use strict";

  const EXPORT_DATASETS = [
    { key: "accounts_360", label: "Khách hàng 360", desc: "MST, doanh nghiệp, liên hệ, doanh thu & tệp" },
    { key: "sales_pipeline", label: "Phễu Sales", desc: "Phiên báo giá, chiết khấu, trạng thái & VND" },
    { key: "delivery_performance", label: "Triển khai Chuyên gia", desc: "Dự án HITL #1–#3 & tiến độ hoàn thành" },
    { key: "monthly_trend", label: "Xu hướng theo Tháng", desc: "Mùa vụ bán hàng, tỷ lệ chốt & doanh thu" },
    { key: "standards_strength", label: "Thế mạnh ISO / TCVN", desc: "Sản lượng & win-rate theo từng tiêu chuẩn" },
  ];

  const FUNNEL_STAGE_LABELS = {
    LEAD: "LEAD — Tiềm năng",
    QUOTED: "QUOTED — Đã báo giá",
    CONTRACTED: "CONTRACTED — Đã ký HĐ",
    IN_DELIVERY: "IN_DELIVERY — Đang triển khai",
    COMPLETED: "COMPLETED — Hoàn thành",
    ARCHIVED: "ARCHIVED — Lưu trữ",
  };

  const _state = {
    panelEl: null,
    yearFilter: "",
    ownerFilter: "",
    searchFilter: "",
    loading: false,
    backfillRunning: false,
    backfillReport: null,
    overview: null,
    sqlViews: [],
    forbiddenMessage: "",
    errorMessage: "",
    loadSeq: 0,
    charts: {
      monthly: null,
      standards: null,
      industry: null,
    },
    themeObserver: null,
  };

  function _ui() {
    return window.ISOCrmUI || {};
  }

  function _esc(val) {
    const fn = _ui().esc;
    if (typeof fn === "function") return fn(val);
    return String(val ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function _safeUrl(raw) {
    const fn = _ui().safeUrl;
    if (typeof fn === "function") return fn(raw);
    const s = String(raw || "").trim();
    if (!s || s.startsWith("//")) return "";
    try {
      const u = new URL(s, window.location.origin);
      return u.protocol === "http:" || u.protocol === "https:" ? (s.startsWith("/") ? s : u.href) : "";
    } catch (_) {
      return "";
    }
  }

  function _fmtVnd(val) {
    const fn = _ui().fmtVnd;
    if (typeof fn === "function") return fn(val);
    return `${Math.round(Number(val || 0)).toLocaleString("vi-VN")} đ`;
  }

  function _toast(msg, type = "info") {
    const fn = _ui().toast;
    if (typeof fn === "function") fn(msg, type);
  }

  function _isAdmin() {
    const p = typeof _ui().getPrincipal === "function" ? _ui().getPrincipal() : null;
    return !p || p.role === "admin" || p.is_admin === true;
  }

  function _isForbidden(err) {
    if (!err) return false;
    if (Number(err.status) === 403) return true;
    const msg = String(err.message || err || "");
    return /\b403\b|forbidden|khong co quyen|không có quyền|tu choi|từ chối/i.test(msg);
  }

  async function _api(path, options = {}) {
    const ui = _ui();
    if (typeof ui.apiUrl !== "function" || typeof ui.applyAuthHeaders !== "function") {
      return ui.api(path, options);
    }
    const headers = new Headers(options.headers || {});
    ui.applyAuthHeaders(headers);
    const res = await fetch(ui.apiUrl(path), { ...options, headers });
    if (res.status === 401 && typeof ui.api === "function") {
      return ui.api(path, options);
    }
    if (!res.ok) {
      let detail = res.statusText || `HTTP ${res.status}`;
      try {
        const body = await res.json();
        if (body && typeof body.detail === "string") detail = body.detail;
        else if (body && body.detail !== undefined) detail = JSON.stringify(body.detail);
      } catch (_) {}
      const err = new Error(detail);
      err.status = res.status;
      throw err;
    }
    return res.json();
  }

  function _injectStyles() {
    if (document.getElementById("crmAnalyticsDashboardStyles")) return;
    const style = document.createElement("style");
    style.id = "crmAnalyticsDashboardStyles";
    style.textContent = `
      .crm-bi-root { display:flex; flex-direction:column; gap:16px; min-width:0; }
      .crm-bi-toolbar-left, .crm-bi-toolbar-right {
        display:flex; align-items:center; gap:8px; flex-wrap:wrap;
      }
      .crm-bi-kpi-grid {
        display:grid; grid-template-columns:repeat(auto-fit, minmax(195px, 1fr)); gap:12px;
      }
      .crm-bi-kpi-card {
        display:flex; flex-direction:column; gap:4px; padding:14px 16px;
        border-radius:var(--crm-radius); background:var(--crm-surface);
        border:1px solid var(--crm-border); box-shadow:var(--crm-shadow);
      }
      .crm-bi-kpi-label {
        font-size:11.5px; font-weight:700; color:var(--muted); text-transform:uppercase; letter-spacing:0.03em;
      }
      .crm-bi-kpi-value {
        font-size:20px; font-weight:800; color:var(--text); line-height:1.25; font-variant-numeric:tabular-nums;
      }
      .crm-bi-kpi-sub { font-size:12px; font-weight:600; color:var(--muted); }
      .crm-bi-grid-2 {
        display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:16px;
      }
      .crm-bi-chart-box { position:relative; width:100%; height:290px; margin-bottom:12px; }
      .crm-bi-funnel-list { display:flex; flex-direction:column; gap:10px; }
      .crm-bi-funnel-row {
        display:flex; flex-direction:column; gap:4px; padding:9px 11px;
        border-radius:var(--crm-radius-sm); background:var(--crm-surface-alt); border:1px solid var(--crm-border);
      }
      .crm-bi-funnel-head {
        display:flex; align-items:center; justify-content:space-between; gap:8px; font-size:12.5px; font-weight:700;
      }
      .crm-bi-funnel-track {
        width:100%; height:8px; border-radius:999px; background:var(--crm-border); overflow:hidden;
      }
      .crm-bi-funnel-fill {
        height:100%; border-radius:999px; background:linear-gradient(90deg, var(--primary-fill), var(--primary));
      }
      .crm-bi-export-grid {
        display:grid; grid-template-columns:repeat(auto-fit, minmax(225px, 1fr)); gap:10px;
      }
      .crm-bi-export-card {
        display:flex; flex-direction:column; justify-content:space-between; gap:10px; padding:12px 14px;
        border-radius:var(--crm-radius-sm); background:var(--crm-surface-alt); border:1px solid var(--crm-border);
      }
      .crm-bi-sql-list { display:flex; flex-direction:column; gap:10px; }
      .crm-bi-sql-card {
        display:flex; flex-direction:column; gap:8px; padding:12px 14px;
        border-radius:var(--crm-radius-sm); background:var(--crm-surface-alt); border:1px solid var(--crm-border);
      }
      .crm-bi-sql-pre {
        margin:0; padding:9px 11px; border-radius:8px; overflow-x:auto; font-size:12px; line-height:1.45;
        background:var(--crm-surface); border:1px solid var(--crm-border); color:var(--text);
        font-family:ui-monospace, SFMono-Regular, Menlo, Consolas, monospace !important;
      }
      .crm-bi-banner {
        padding:12px 14px; border-radius:var(--crm-radius-sm); border:1px solid var(--crm-border-strong);
        background:var(--crm-surface-alt); font-size:13px; font-weight:600;
      }
      @media (max-width:1020px) {
        .crm-bi-grid-2 { grid-template-columns:minmax(0, 1fr); }
      }
    `;
    document.head.appendChild(style);
  }

  function _destroyCharts() {
    Object.keys(_state.charts).forEach((k) => {
      const inst = _state.charts[k];
      if (inst && typeof inst.destroy === "function") {
        try {
          inst.destroy();
        } catch (_) {}
      }
      _state.charts[k] = null;
    });
  }

  function _chartColors() {
    const isDark = document.documentElement.getAttribute("data-theme") !== "light";
    return {
      text: isDark ? "#f1f5f9" : "#0f172a",
      muted: isDark ? "#94a3b8" : "#334155",
      grid: isDark ? "rgba(148, 163, 184, 0.16)" : "rgba(15, 23, 42, 0.1)",
      quotedBg: isDark ? "rgba(56, 189, 248, 0.55)" : "rgba(37, 99, 235, 0.55)",
      quotedBorder: isDark ? "#38bdf8" : "#2563eb",
      contractedBg: isDark ? "rgba(16, 185, 129, 0.78)" : "rgba(5, 150, 105, 0.8)",
      contractedBorder: isDark ? "#34d399" : "#059669",
      lineColor: isDark ? "#fbbf24" : "#d97706",
      barAltBg: isDark ? "rgba(167, 139, 250, 0.72)" : "rgba(124, 58, 237, 0.72)",
      barAltBorder: isDark ? "#a78bfa" : "#7c3aed",
    };
  }

  function _filterRowsBySearch(rows, fields) {
    const q = _state.searchFilter.trim().toLowerCase();
    if (!q) return rows;
    return rows.filter((row) =>
      fields.some((f) => String(row?.[f] ?? "").toLowerCase().includes(q))
    );
  }

  function _renderBackfillBanner() {
    const rep = _state.backfillReport;
    if (!rep) return "";
    if (rep.dry_run) {
      return `
        <div class="crm-bi-banner" role="status">
          <strong>Xem trước đồng bộ (Dry-Run — 0 bản ghi bị ghi):</strong>
          DN Sales: <strong>${_esc(rep.sales_companies_found)}</strong> ·
          Phiên Sales: <strong>${_esc(rep.sales_sessions_found)}</strong> ·
          Dự án Delivery: <strong>${_esc(rep.delivery_projects_found)}</strong> ·
          Trí nhớ AI: <strong>${_esc(rep.memory_records_found)}</strong> ·
          Mục giá ISOCERT dự kiến: <strong>${_esc(rep.pricing_items_planned)}</strong>
          (${_esc(rep.elapsed_ms)} ms)
        </div>
      `;
    }
    return `
      <div class="crm-bi-banner" role="status">
        <strong>Đồng bộ SSOT hoàn tất (Lưu cục bộ máy chủ):</strong>
        DN đồng bộ: <strong>${_esc(rep.accounts_synced)}</strong> ·
        Nghiệp vụ: <strong>${_esc(rep.engagements_synced)}</strong> ·
        Thư mục cục bộ: <strong>${_esc(rep.folders_provisioned)}</strong> ·
        Tệp liên kết: <strong>${_esc(rep.files_linked)}</strong> ·
        Trí nhớ AI gộp: <strong>${_esc(rep.memory_merged)}</strong> ·
        Bảng giá ISOCERT: <strong>${_esc(rep.pricing_items_seeded)}</strong> ·
        SQL Views: <strong>${_esc(rep.views_created)}</strong>
        (${_esc(rep.elapsed_ms)} ms)
      </div>
    `;
  }

  function _renderKpis(kpis) {
    const dDone = Number(kpis.delivery_completed || 0);
    const dTotal = Number(kpis.delivery_total || 0);
    const cards = [
      {
        label: "Tổng giá trị đã báo giá",
        value: _fmtVnd(kpis.total_quoted_vnd || 0),
        sub: `${Number(kpis.total_sales_sessions || 0)} phiên Sales · ${Number(kpis.total_accounts || 0)} DN`,
      },
      {
        label: "Doanh thu đã chốt HĐ",
        value: _fmtVnd(kpis.contracted_vnd || 0),
        sub: `${Number(kpis.total_engagements || 0)} nghiệp vụ CRM`,
      },
      {
        label: "Tỷ lệ chốt (Win-Rate)",
        value: `${Number(kpis.win_rate_pct || 0).toFixed(1)}%`,
        sub: `Chiết khấu TB: ${Number(kpis.avg_discount_pct || 0).toFixed(1)}%`,
      },
      {
        label: "Tháng cao điểm bán hàng",
        value: kpis.peak_month || "—",
        sub: "Mùa vụ doanh số cao nhất",
      },
      {
        label: "Tiêu chuẩn thế mạnh #1",
        value: kpis.top_standard || "—",
        sub: "Hệ thống ISO/TCVN dẫn đầu",
      },
      {
        label: "Triển khai Chuyên gia HITL",
        value: `${dDone} / ${dTotal}`,
        sub: `${Number(kpis.workspace_files_count || 0)} tệp hồ sơ cục bộ`,
      },
    ];
    return `
      <div class="crm-bi-kpi-grid">
        ${cards
          .map(
            (c) => `
              <div class="crm-bi-kpi-card">
                <span class="crm-bi-kpi-label">${_esc(c.label)}</span>
                <span class="crm-bi-kpi-value">${_esc(c.value)}</span>
                <span class="crm-bi-kpi-sub">${_esc(c.sub)}</span>
              </div>
            `
          )
          .join("")}
      </div>
    `;
  }

  function _renderMonthlySection(trend) {
    const hasChart = typeof window.Chart === "function";
    const rowsHtml = trend.length
      ? trend
          .map(
            (m) => `
              <tr>
                <td><strong>${_esc(m.year_month)}</strong></td>
                <td>${_esc(m.sessions_count)}</td>
                <td>${_esc(m.contracted_count)}</td>
                <td>${_esc(_fmtVnd(m.quoted_vnd))}</td>
                <td><strong>${_esc(_fmtVnd(m.contracted_vnd))}</strong></td>
                <td>${_esc(Number(m.avg_discount_pct || 0).toFixed(1))}%</td>
              </tr>
            `
          )
          .join("")
      : `<tr><td colspan="6" class="crm-muted">Chưa có dữ liệu doanh thu theo tháng.</td></tr>`;

    return `
      <section class="crm-card">
        <div class="crm-card-header">
          <h4>Xu hướng Doanh thu &amp; Thời điểm bán theo Tháng</h4>
          <span class="crm-badge">${_esc(trend.length)} tháng ghi nhận</span>
        </div>
        ${
          hasChart && trend.length
            ? `<div class="crm-bi-chart-box"><canvas id="crmBiMonthlyChart" aria-label="Biểu đồ xu hướng doanh thu theo tháng"></canvas></div>`
            : !hasChart
              ? `<div class="crm-muted" style="margin-bottom:8px;">Chế độ bảng HTML (Chart.js chưa nạp).</div>`
              : ""
        }
        <div class="crm-table-wrap">
          <table class="crm-table">
            <thead>
              <tr>
                <th>Tháng</th>
                <th>Phiên báo giá</th>
                <th>Đã ký HĐ</th>
                <th>Giá trị báo giá</th>
                <th>Doanh thu đã ký</th>
                <th>Chiết khấu TB</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      </section>
    `;
  }

  function _renderStandardsAndIndustrySection(standards, industries) {
    const hasChart = typeof window.Chart === "function";
    const filteredStd = _filterRowsBySearch(standards, ["standard_name"]);
    const filteredInd = _filterRowsBySearch(industries, ["industry_key"]);

    const stdRows = filteredStd.length
      ? filteredStd
          .map(
            (s) => `
              <tr>
                <td><strong>${_esc(s.standard_name)}</strong></td>
                <td>${_esc(s.total_deals)}</td>
                <td>${_esc(s.contracted_deals)}</td>
                <td><span class="crm-badge crm-badge-success">${_esc(Number(s.win_rate_pct || 0).toFixed(1))}%</span></td>
                <td>${_esc(_fmtVnd(s.total_vnd))}</td>
              </tr>
            `
          )
          .join("")
      : `<tr><td colspan="5" class="crm-muted">Chưa có dữ liệu tiêu chuẩn ISO/TCVN.</td></tr>`;

    const indRows = filteredInd.length
      ? filteredInd
          .map(
            (ind) => `
              <tr>
                <td><strong>${_esc(ind.industry_key)}</strong></td>
                <td>${_esc(ind.accounts_count)}</td>
                <td>${_esc(ind.sessions_count)}</td>
                <td>${_esc(_fmtVnd(ind.total_vnd))}</td>
              </tr>
            `
          )
          .join("")
      : `<tr><td colspan="4" class="crm-muted">Chưa có dữ liệu ngành nghề.</td></tr>`;

    return `
      <div class="crm-bi-grid-2">
        <section class="crm-card">
          <div class="crm-card-header">
            <h4>Thế mạnh Hệ thống ISO / TCVN / QCVN</h4>
            <span class="crm-badge crm-badge-primary">${_esc(filteredStd.length)} tiêu chuẩn</span>
          </div>
          ${
            hasChart && filteredStd.length
              ? `<div class="crm-bi-chart-box"><canvas id="crmBiStandardsChart" aria-label="Biểu đồ thế mạnh tiêu chuẩn ISO"></canvas></div>`
              : ""
          }
          <div class="crm-table-wrap">
            <table class="crm-table">
              <thead>
                <tr><th>Tiêu chuẩn</th><th>Tổng Deal</th><th>Đã ký</th><th>Win-Rate</th><th>Giá trị VND</th></tr>
              </thead>
              <tbody>${stdRows}</tbody>
            </table>
          </div>
        </section>

        <section class="crm-card">
          <div class="crm-card-header">
            <h4>Phân bổ Ngành nghề Doanh nghiệp</h4>
            <span class="crm-badge">${_esc(filteredInd.length)} ngành</span>
          </div>
          ${
            hasChart && filteredInd.length
              ? `<div class="crm-bi-chart-box"><canvas id="crmBiIndustryChart" aria-label="Biểu đồ doanh thu theo ngành nghề"></canvas></div>`
              : ""
          }
          <div class="crm-table-wrap">
            <table class="crm-table">
              <thead>
                <tr><th>Ngành nghề</th><th>Số DN</th><th>Phiên Sales</th><th>Giá trị VND</th></tr>
              </thead>
              <tbody>${indRows}</tbody>
            </table>
          </div>
        </section>
      </div>
    `;
  }

  function _renderExpertsAndFunnelSection(experts, funnel) {
    const filteredExp = _filterRowsBySearch(experts, ["expert_or_owner_id"]);
    const expRows = filteredExp.length
      ? filteredExp
          .map(
            (e) => `
              <tr>
                <td><strong>${_esc(e.expert_or_owner_id)}</strong></td>
                <td>${_esc(e.engagements_total)}</td>
                <td>${_esc(e.projects_completed)} / ${_esc(e.projects_total)}</td>
                <td><span class="crm-badge crm-badge-primary">${_esc(Number(e.completion_rate_pct || 0).toFixed(1))}%</span></td>
                <td>${_esc(e.hitl1_count)} / ${_esc(e.hitl2_count)} / ${_esc(e.hitl3_count)}</td>
              </tr>
            `
          )
          .join("")
      : `<tr><td colspan="5" class="crm-muted">Chưa có dữ liệu triển khai chuyên gia.</td></tr>`;

    const maxCount = Math.max(1, ...funnel.map((f) => Number(f.count || 0)));
    const funnelHtml = funnel.length
      ? funnel
          .map((f) => {
            const cnt = Number(f.count || 0);
            const pct = Math.max(cnt > 0 ? 8 : 0, Math.round((cnt / maxCount) * 100));
            const label = FUNNEL_STAGE_LABELS[f.stage] || f.stage;
            return `
              <div class="crm-bi-funnel-row">
                <div class="crm-bi-funnel-head">
                  <span>${_esc(label)}</span>
                  <span><strong>${_esc(cnt)}</strong> nghiệp vụ · ${_esc(_fmtVnd(f.total_vnd))}</span>
                </div>
                <div class="crm-bi-funnel-track">
                  <div class="crm-bi-funnel-fill" style="width:${pct}%;"></div>
                </div>
              </div>
            `;
          })
          .join("")
      : `<div class="crm-muted">Chưa có dữ liệu phễu CRM.</div>`;

    return `
      <div class="crm-bi-grid-2">
        <section class="crm-card">
          <div class="crm-card-header">
            <h4>Hiệu quả Triển khai Chuyên gia (HITL #1–#3)</h4>
            <span class="crm-badge">${_esc(filteredExp.length)} nhân sự</span>
          </div>
          <div class="crm-table-wrap">
            <table class="crm-table">
              <thead>
                <tr>
                  <th>Chuyên gia / Owner</th>
                  <th>Nghiệp vụ</th>
                  <th>Hoàn thành</th>
                  <th>Tỷ lệ HT</th>
                  <th>HITL 1/2/3</th>
                </tr>
              </thead>
              <tbody>${expRows}</tbody>
            </table>
          </div>
        </section>

        <section class="crm-card">
          <div class="crm-card-header">
            <h4>Phễu Chuyển đổi CRM (Lifecycle Funnel)</h4>
            <span class="crm-badge">6 giai đoạn</span>
          </div>
          <div class="crm-bi-funnel-list">${funnelHtml}</div>
        </section>
      </div>
    `;
  }

  function _renderExportsSection() {
    return `
      <section class="crm-card">
        <div class="crm-card-header">
          <h4>Xuất Dữ liệu BI &amp; Marketing (CSV Excel UTF-8-BOM / JSON)</h4>
          <span class="crm-badge crm-badge-success">5 bộ dữ liệu chuẩn SSOT</span>
        </div>
        <div class="crm-bi-export-grid">
          ${EXPORT_DATASETS.map(
            (ds) => `
              <div class="crm-bi-export-card">
                <div>
                  <strong style="font-size:13.5px;">${_esc(ds.label)}</strong>
                  <div class="crm-muted">${_esc(ds.desc)}</div>
                </div>
                <div style="display:flex;gap:6px;flex-wrap:wrap;">
                  <button type="button" class="btn btn-primary btn-sm crm-bi-export-btn" data-dataset="${_esc(ds.key)}" data-fmt="csv">CSV Excel</button>
                  <button type="button" class="btn btn-secondary btn-sm crm-bi-export-btn" data-dataset="${_esc(ds.key)}" data-fmt="json">JSON</button>
                </div>
              </div>
            `
          ).join("")}
        </div>
      </section>
    `;
  }

  function _renderSqlViewsSection() {
    const views = _filterRowsBySearch(_state.sqlViews, ["view_name", "description_vi"]);
    const body = views.length
      ? views
          .map(
            (v, idx) => `
              <div class="crm-bi-sql-card">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
                  <div>
                    <code><strong>${_esc(v.view_name)}</strong></code>
                    <div class="crm-muted">${_esc(v.description_vi)}</div>
                  </div>
                  <button type="button" class="btn btn-secondary btn-sm crm-bi-copy-sql" data-sql-idx="${idx}">Copy SQL</button>
                </div>
                <pre class="crm-bi-sql-pre">${_esc(v.sample_sql)}</pre>
                <div class="crm-muted">Cột: ${(v.columns || []).map((c) => `<code>${_esc(c)}</code>`).join(", ")}</div>
              </div>
            `
          )
          .join("")
      : `<div class="crm-muted">Chưa có danh mục SQL Views.</div>`;

    return `
      <section class="crm-card">
        <div class="crm-card-header">
          <h4>Danh mục 5 SQL Views sẵn sàng truy vấn (BI / Metabase / Excel)</h4>
          <span class="crm-badge">${_esc(views.length)} views</span>
        </div>
        <div class="crm-bi-sql-list">${body}</div>
      </section>
    `;
  }

  function _renderByOrganizationSection(rows) {
    const items = Array.isArray(rows) ? rows : [];
    const bodyHtml = items.length
      ? items.map((r) => `
          <tr>
            <td><strong>${_esc(r.org_code || "ISOCERT")}</strong></td>
            <td>${Number(r.engagements_count || 0)}</td>
            <td>${Number(r.sessions_count || 0)}</td>
            <td>${Number(r.contracted_count || 0)}</td>
            <td>${Number(r.joint_venture_count || 0)}</td>
            <td>${_esc(_fmtVnd(r.quoted_vnd || 0))}</td>
            <td><strong>${_esc(_fmtVnd(r.contracted_vnd || 0))}</strong></td>
          </tr>`).join("")
      : `<tr><td colspan="7" class="crm-muted">Chưa có dữ liệu phân bổ theo tổ chức.</td></tr>`;
    return `
      <div class="crm-card" style="margin-top:12px;">
        <div class="crm-card-header">
          <h4>Phân bổ Doanh thu &amp; Nghiệp vụ theo Tổ chức</h4>
          <span class="crm-muted">${items.length} tổ chức</span>
        </div>
        <div class="crm-table-wrap">
          <table class="crm-table">
            <thead>
              <tr>
                <th>Tổ chức</th><th>Nghiệp vụ</th><th>Phiên Sales</th><th>Đã chốt</th><th>Liên danh</th><th>Tổng báo giá</th><th>Doanh thu đã ký</th>
              </tr>
            </thead>
            <tbody>${bodyHtml}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function _mountCharts(overview) {
    _destroyCharts();
    if (typeof window.Chart !== "function" || !overview) return;
    const c = _chartColors();
    const fontFamily = "Nunito, system-ui, sans-serif";

    const monthly = overview.monthly_trend || [];
    const monthlyCanvas = document.getElementById("crmBiMonthlyChart");
    if (monthlyCanvas && monthly.length) {
      _state.charts.monthly = new window.Chart(monthlyCanvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: monthly.map((m) => m.year_month),
          datasets: [
            {
              label: "Giá trị báo giá (VND)",
              data: monthly.map((m) => Number(m.quoted_vnd || 0)),
              backgroundColor: c.quotedBg,
              borderColor: c.quotedBorder,
              borderWidth: 1.5,
              borderRadius: 6,
            },
            {
              label: "Doanh thu đã ký (VND)",
              data: monthly.map((m) => Number(m.contracted_vnd || 0)),
              backgroundColor: c.contractedBg,
              borderColor: c.contractedBorder,
              borderWidth: 1.5,
              borderRadius: 6,
            },
            {
              type: "line",
              label: "Số phiên Sales",
              data: monthly.map((m) => Number(m.sessions_count || 0)),
              borderColor: c.lineColor,
              backgroundColor: c.lineColor,
              yAxisID: "y1",
              tension: 0.28,
              pointRadius: 4,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: c.text, font: { family: fontFamily, weight: "700" } } } },
          scales: {
            x: { ticks: { color: c.muted, font: { family: fontFamily } }, grid: { color: c.grid } },
            y: {
              position: "left",
              ticks: {
                color: c.muted,
                font: { family: fontFamily },
                callback: (val) => `${Math.round(Number(val) / 1000000)}M`,
              },
              grid: { color: c.grid },
            },
            y1: {
              position: "right",
              beginAtZero: true,
              ticks: { color: c.lineColor, precision: 0, font: { family: fontFamily } },
              grid: { drawOnChartArea: false },
            },
          },
        },
      });
    }

    const stds = _filterRowsBySearch(overview.standards_strength || [], ["standard_name"]).slice(0, 10);
    const stdCanvas = document.getElementById("crmBiStandardsChart");
    if (stdCanvas && stds.length) {
      _state.charts.standards = new window.Chart(stdCanvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: stds.map((s) => s.standard_name),
          datasets: [
            {
              label: "Tổng Deal",
              data: stds.map((s) => Number(s.total_deals || 0)),
              backgroundColor: c.quotedBg,
              borderColor: c.quotedBorder,
              borderWidth: 1.5,
              borderRadius: 6,
            },
            {
              label: "Đã ký HĐ",
              data: stds.map((s) => Number(s.contracted_deals || 0)),
              backgroundColor: c.contractedBg,
              borderColor: c.contractedBorder,
              borderWidth: 1.5,
              borderRadius: 6,
            },
          ],
        },
        options: {
          indexAxis: "y",
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: c.text, font: { family: fontFamily, weight: "700" } } } },
          scales: {
            x: { beginAtZero: true, ticks: { color: c.muted, precision: 0, font: { family: fontFamily } }, grid: { color: c.grid } },
            y: { ticks: { color: c.text, font: { family: fontFamily, weight: "700" } }, grid: { color: c.grid } },
          },
        },
      });
    }

    const inds = _filterRowsBySearch(overview.industry_strength || [], ["industry_key"]).slice(0, 10);
    const indCanvas = document.getElementById("crmBiIndustryChart");
    if (indCanvas && inds.length) {
      _state.charts.industry = new window.Chart(indCanvas.getContext("2d"), {
        type: "bar",
        data: {
          labels: inds.map((i) => i.industry_key),
          datasets: [
            {
              label: "Doanh số theo Ngành (VND)",
              data: inds.map((i) => Number(i.total_vnd || 0)),
              backgroundColor: c.barAltBg,
              borderColor: c.barAltBorder,
              borderWidth: 1.5,
              borderRadius: 6,
            },
          ],
        },
        options: {
          indexAxis: "y",
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: c.text, font: { family: fontFamily, weight: "700" } } } },
          scales: {
            x: {
              beginAtZero: true,
              ticks: {
                color: c.muted,
                font: { family: fontFamily },
                callback: (val) => `${Math.round(Number(val) / 1000000)}M`,
              },
              grid: { color: c.grid },
            },
            y: { ticks: { color: c.text, font: { family: fontFamily, weight: "700" } }, grid: { color: c.grid } },
          },
        },
      });
    }
  }

  function _render() {
    if (!_state.panelEl) return;
    _destroyCharts();

    const isAdmin = _isAdmin();
    const toolbarHtml = `
      <div class="crm-toolbar">
        <div class="crm-bi-toolbar-left">
          <input id="crmBiYearInput" type="text" value="${_esc(_state.yearFilter)}" placeholder="Lọc năm (VD: 2026)" maxlength="4" style="width:140px;" aria-label="Lọc năm BI" />
          <input id="crmBiOwnerInput" type="text" value="${_esc(_state.ownerFilter)}" placeholder="Lọc nhân sự (owner_id)" style="width:170px;" aria-label="Lọc nhân sự BI" />
          <button type="button" id="crmBiRefreshBtn" class="btn btn-primary btn-sm" ${_state.loading ? "disabled" : ""}>Làm mới BI</button>
        </div>
        <div class="crm-bi-toolbar-right">
          <span class="crm-badge crm-badge-success">Lưu cục bộ máy chủ — Bảo mật nội bộ</span>
          ${
            isAdmin
              ? `
                <button type="button" id="crmBiDryRunBtn" class="btn btn-secondary btn-sm" ${_state.backfillRunning ? "disabled" : ""}>Xem trước đồng bộ (Dry-Run)</button>
                <button type="button" id="crmBiCommitBtn" class="btn btn-primary btn-sm" ${_state.backfillRunning ? "disabled" : ""}>Đồng bộ Sales &amp; Chuyên gia → CRM</button>
              `
              : ""
          }
        </div>
      </div>
    `;

    let contentHtml = "";
    if (_state.forbiddenMessage) {
      contentHtml = `
        <div class="crm-locked-card">
          <h4>Phân hệ Phân tích &amp; BI bị hạn chế</h4>
          <p>${_esc(_state.forbiddenMessage)}</p>
        </div>
      `;
    } else if (_state.loading && !_state.overview) {
      contentHtml = `<div class="crm-card"><div class="crm-muted">Đang tải dữ liệu BI &amp; 5 SQL Views...</div></div>`;
    } else if (_state.errorMessage && !_state.overview) {
      contentHtml = `
        <div class="crm-empty-state">
          <h4>Không thể tải dữ liệu BI</h4>
          <p>${_esc(_state.errorMessage)}</p>
          <button type="button" id="crmBiRetryBtn" class="btn btn-primary btn-sm">Thử tải lại</button>
        </div>
      `;
    } else if (_state.overview) {
      const ov = _state.overview;
      contentHtml = [
        _renderBackfillBanner(),
        _renderKpis(ov.kpis || {}),
        _renderMonthlySection(ov.monthly_trend || []),
        _renderStandardsAndIndustrySection(ov.standards_strength || [], ov.industry_strength || []),
        _renderExpertsAndFunnelSection(ov.expert_performance || [], ov.lifecycle_funnel || []),
        _renderByOrganizationSection(ov.by_organization || []),
        _renderExportsSection(),
        _renderSqlViewsSection(),
      ].join("");
    }

    _state.panelEl.innerHTML = `<div class="crm-bi-root">${toolbarHtml}${contentHtml}</div>`;
    _bindEvents();
    if (_state.overview && !_state.forbiddenMessage) {
      _mountCharts(_state.overview);
    }
  }

  async function _runBackfill(dryRun) {
    if (!_isAdmin()) {
      _toast("Chỉ Quản trị viên (Admin) mới được phép đồng bộ SSOT.", "warn");
      return;
    }
    _state.backfillRunning = true;
    _render();
    try {
      const rep = await _api("/api/v1/crm/sync/backfill", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dry_run: Boolean(dryRun), provision_local_folders: true, seed_pricing: true }),
      });
      _state.backfillReport = rep;
      _toast(
        dryRun
          ? "Đã chạy xem trước đồng bộ (Dry-Run — 0 ghi vào CSDL)."
          : `Đã đồng bộ ${rep.accounts_synced || 0} DN & ${rep.engagements_synced || 0} nghiệp vụ vào CRM SSOT.`,
        "success"
      );
      if (!dryRun) {
        await _loadAll();
        return;
      }
    } catch (err) {
      _toast(`Lỗi đồng bộ SSOT: ${err?.message || err}`, _isForbidden(err) ? "warn" : "error");
    } finally {
      _state.backfillRunning = false;
      _render();
    }
  }

  async function _copySql(idx, btn) {
    const views = _filterRowsBySearch(_state.sqlViews, ["view_name", "description_vi"]);
    const viewObj = views[Number(idx)];
    const sqlText = String(viewObj?.sample_sql || "");
    if (!sqlText) return;
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
        await navigator.clipboard.writeText(sqlText);
      } else {
        const ta = document.createElement("textarea");
        ta.value = sqlText;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        document.execCommand("copy");
        ta.remove();
      }
      _toast(`Đã sao chép SQL cho ${viewObj.view_name}.`, "success");
      if (btn) {
        const orig = btn.textContent;
        btn.textContent = "Đã chép ✓";
        setTimeout(() => {
          btn.textContent = orig;
        }, 1400);
      }
    } catch (_) {
      _toast("Không thể sao chép tự động; vui lòng chọn và copy thủ công.", "warn");
    }
  }

  function _bindEvents() {
    const yearEl = document.getElementById("crmBiYearInput");
    const ownerEl = document.getElementById("crmBiOwnerInput");
    const applyFilter = () => {
      _state.yearFilter = String(yearEl?.value || "").trim();
      _state.ownerFilter = String(ownerEl?.value || "").trim();
      _loadAll();
    };
    document.getElementById("crmBiRefreshBtn")?.addEventListener("click", applyFilter);
    document.getElementById("crmBiRetryBtn")?.addEventListener("click", applyFilter);
    [yearEl, ownerEl].forEach((el) => {
      el?.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          applyFilter();
        }
      });
    });

    document.getElementById("crmBiDryRunBtn")?.addEventListener("click", () => _runBackfill(true));
    document.getElementById("crmBiCommitBtn")?.addEventListener("click", () => _runBackfill(false));

    document.querySelectorAll("#crmViewAnalytics .crm-bi-export-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const dataset = String(btn.dataset.dataset || "");
        const fmt = String(btn.dataset.fmt || "csv");
        const rawUrl = `/api/v1/crm/analytics/export?dataset=${encodeURIComponent(dataset)}&fmt=${encodeURIComponent(fmt)}`;
        const safe = _safeUrl(rawUrl);
        if (!safe || typeof _ui().downloadFile !== "function") return;
        await _ui().downloadFile(safe, `crm_${dataset}.${fmt}`, btn);
      });
    });

    document.querySelectorAll("#crmViewAnalytics .crm-bi-copy-sql").forEach((btn) => {
      btn.addEventListener("click", () => _copySql(btn.dataset.sqlIdx, btn));
    });
  }

  async function _loadAll() {
    const seq = ++_state.loadSeq;
    _state.loading = true;
    _state.forbiddenMessage = "";
    _state.errorMessage = "";
    _render();

    const params = new URLSearchParams();
    if (_state.yearFilter) params.set("year", _state.yearFilter);
    if (_state.ownerFilter) params.set("owner_id", _state.ownerFilter);
    const qs = params.toString() ? `?${params.toString()}` : "";

    try {
      const [overview, viewsRes] = await Promise.all([
        _api(`/api/v1/crm/analytics/overview${qs}`),
        _api("/api/v1/crm/analytics/sql-views"),
      ]);
      if (seq !== _state.loadSeq) return;
      _state.overview = overview;
      _state.sqlViews = Array.isArray(viewsRes) ? viewsRes : (Array.isArray(viewsRes?.items) ? viewsRes.items : []);
    } catch (err) {
      if (seq !== _state.loadSeq) return;
      if (_isForbidden(err)) {
        _state.forbiddenMessage = err?.message || "Tài khoản chưa được cấp quyền xem Phân tích & BI.";
      } else {
        _state.errorMessage = err?.message || "Lỗi kết nối dịch vụ BI.";
        _toast(`Lỗi tải BI Analytics: ${_state.errorMessage}`, "error");
      }
    } finally {
      if (seq === _state.loadSeq) {
        _state.loading = false;
        _render();
      }
    }
  }

  function _ensureThemeWatcher() {
    if (_state.themeObserver || typeof MutationObserver !== "function") return;
    _state.themeObserver = new MutationObserver(() => {
      if (_state.panelEl && _state.panelEl.classList.contains("active") && _state.overview) {
        _mountCharts(_state.overview);
      }
    });
    _state.themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }

  function registerAnalyticsView() {
    if (!window.ISOCrmUI || typeof window.ISOCrmUI.registerView !== "function") return;
    window.ISOCrmUI.registerView("analytics", {
      async init(panelEl, opts = {}) {
        _state.panelEl = panelEl;
        if (opts && typeof opts.query === "string") {
          _state.searchFilter = opts.query.trim();
        }
        _injectStyles();
        _ensureThemeWatcher();
        _render();
      },
      async load(opts = {}) {
        if (opts && typeof opts.query === "string") {
          _state.searchFilter = opts.query.trim();
        }
        await _loadAll();
      },
      async onSearch(query) {
        _state.searchFilter = String(query || "").trim();
        _render();
      },
      onPrincipalChange() {
        _state.backfillReport = null;
        if (_state.panelEl && _state.panelEl.classList.contains("active")) {
          _loadAll();
        }
      },
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", registerAnalyticsView);
  } else {
    registerAnalyticsView();
  }
})();
