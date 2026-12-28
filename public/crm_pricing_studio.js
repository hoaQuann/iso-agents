/* ============================================================================
 * ISO AGENT PLATFORM — MULTI-ORG 4-ACTIVITY PRICING & COMPARISON STUDIO
 * View: "pricing" (#crmViewPricing) via window.ISOCrmUI.registerView
 * Pure vanilla ES6+, fail-closed RBAC, zero cost leakage, 100% Nunito Day/Night
 * ============================================================================ */
(() => {
  "use strict";

  const ACTIVITIES = Object.freeze(["TESTING", "CERTIFICATION", "TRAINING", "CONSULTING"]);
  const ACTIVITY_LABELS = Object.freeze({
    TESTING: "Thử nghiệm (TESTING)",
    CERTIFICATION: "Chứng nhận (CERTIFICATION)",
    TRAINING: "Đào tạo (TRAINING)",
    CONSULTING: "Tư vấn (CONSULTING)",
  });
  const SCALE_TIERS = Object.freeze([
    "ALL",
    "MICRO",
    "SMALL",
    "SMALL_TO_MEDIUM",
    "MEDIUM",
    "MEDIUM_TO_LARGE",
    "LARGE",
  ]);

  const state = {
    panelEl: null,
    subTab: "catalog",
    lockedReason: "",
    fxRate: null,
    orgs: [],
    catalogItems: [],
    catalogLoading: false,
    catalogFilters: {
      activity_type: "",
      org_codes: [],
      scale_tier: "",
      q: "",
    },
    calcActivity: "TESTING",
    calcResult: null,
    calcLoading: false,
    compareTitle: "Báo giá so sánh đa tổ chức",
    compareCurrency: "BOTH",
    compareDiscount: 0,
    compareOrgCodes: [],
    compareLines: [
      {
        activity_type: "CERTIFICATION",
        service_code: "ISO9001",
        scale_basis: "EMPLOYEES_AND_DEPTS",
        employee_count: 50,
        department_count: 5,
        farming_area_ha: 15,
        accreditation_mark: "IAF",
        include_surveillance_2_years: true,
        include_recertification: false,
        test_parameter: "",
        test_method: "",
        sample_matrix: "",
        standard_code: "",
        sample_count: 1,
        is_express: false,
        delivery_mode: "IN_HOUSE",
        billing_unit: "DAY",
        training_days: 2,
        trainee_count: 20,
        consulting_package: "SINGLE_MS",
      },
    ],
    compareResult: null,
    compareMarkdown: "",
    compareLoading: false,
    quotes: [],
    quotesLoading: false,
    activeQuoteModal: null,
    catalogModalItem: null,
  };

  function ui() {
    return window.ISOCrmUI;
  }

  function esc(val) {
    return ui().esc(val);
  }

  function safeUrl(raw) {
    return ui().safeUrl(raw);
  }

  function fmtVnd(val) {
    return ui().fmtVnd(val);
  }

  function fmtUsd(val) {
    return ui().fmtUsd(val);
  }

  function fmtDate(val) {
    return ui().fmtDate(val);
  }

  function getAccess() {
    const principal = ui().getPrincipal();
    const isAdmin = !principal || principal.role === "admin" || principal.is_admin === true;
    const perms = (principal && principal.permissions) || {};
    const canSales = isAdmin || perms.can_use_sales !== false;
    const canViewPricingCatalog = isAdmin || perms.can_view_pricing_catalog !== false;
    const allowed = isAdmin || (canSales && canViewPricingCatalog);
    return { principal, isAdmin, canSales, canViewPricingCatalog, allowed };
  }

  function isForbiddenError(err) {
    const msg = String(err?.message || err || "").toLowerCase();
    return (
      msg.includes("403") ||
      msg.includes("không có quyền") ||
      msg.includes("từ chối") ||
      msg.includes("permission")
    );
  }

  function ensureScopedStyles() {
    if (document.getElementById("crmPricingStudioStyles")) return;
    const style = document.createElement("style");
    style.id = "crmPricingStudioStyles";
    style.textContent = `
      .crm-pr-head { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; }
      .crm-pr-grid-2 { display:grid; grid-template-columns:repeat(2, minmax(0, 1fr)); gap:12px; }
      .crm-pr-grid-3 { display:grid; grid-template-columns:repeat(3, minmax(0, 1fr)); gap:10px; }
      .crm-pr-grid-4 { display:grid; grid-template-columns:repeat(4, minmax(0, 1fr)); gap:10px; }
      .crm-pr-field { display:flex; flex-direction:column; gap:4px; font-size:12.5px; font-weight:700; color:var(--text); }
      .crm-pr-field input, .crm-pr-field select, .crm-pr-field textarea {
        width:100%; border:1px solid var(--crm-border); border-radius:8px; padding:7px 10px;
        font-size:13px; background:var(--crm-surface-alt); color:var(--text); font-family:var(--sky-font-sans);
      }
      .crm-pr-pill-row { display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
      .crm-pr-pill-toggle {
        display:inline-flex; align-items:center; gap:5px; padding:5px 11px; border-radius:999px;
        border:1px solid var(--crm-border); background:var(--crm-surface-alt); color:var(--text);
        font-size:12px; font-weight:700; cursor:pointer; transition:all 150ms ease;
      }
      .crm-pr-pill-toggle.active { background:var(--primary-fill); color:#fff; border-color:transparent; }
      html[data-theme="dark"] .crm-pr-pill-toggle.active { color:#0b1124; }
      .crm-pr-line-card {
        padding:12px; border-radius:10px; border:1px solid var(--crm-border);
        background:var(--crm-surface-alt); display:flex; flex-direction:column; gap:10px;
      }
      .crm-pr-kv { display:flex; justify-content:space-between; gap:10px; padding:5px 0; border-bottom:1px dashed var(--crm-border); font-size:13px; }
      .crm-pr-kv:last-child { border-bottom:none; }
      .crm-pr-total-row { font-size:15px; font-weight:800; color:var(--text); padding-top:8px; }
      .crm-pr-md-pre {
        max-height:280px; overflow:auto; padding:12px; border-radius:10px;
        background:var(--crm-surface-alt); border:1px solid var(--crm-border);
        font-size:12.5px; white-space:pre-wrap; word-break:break-word; color:var(--text);
      }
      @media (max-width: 900px) {
        .crm-pr-grid-3, .crm-pr-grid-4 { grid-template-columns:repeat(2, minmax(0, 1fr)); }
      }
      @media (max-width: 640px) {
        .crm-pr-grid-2, .crm-pr-grid-3, .crm-pr-grid-4 { grid-template-columns:minmax(0, 1fr); }
      }
    `;
    document.head.appendChild(style);
  }

  function renderLockedCard(reason) {
    if (!state.panelEl) return;
    const msg = reason || "Tài khoản chưa được cấp quyền xem bảng giá thương mại";
    state.panelEl.innerHTML = `
      <div class="crm-locked-card">
        <h4>Truy cập Bảng giá 4 Hoạt động bị khóa</h4>
        <p>${esc(msg)}</p>
      </div>
    `;
  }

  function renderCapabilityBadge(badge) {
    if (!badge || badge.capability_status === "NOT_APPLICABLE") {
      return `<span class="crm-badge crm-badge-muted">Không áp dụng VILAS</span>`;
    }
    const status = badge.capability_status || "MISSING_OR_EXPIRED";
    let cls = "cap-badge-expired";
    let label = "MISSING_OR_EXPIRED";
    if (status === "VERIFIED_ACTIVE") {
      cls = "cap-badge-active";
      label = "VERIFIED_ACTIVE";
    } else if (status === "EXPIRING_SOON") {
      cls = "cap-badge-expiring";
      label = "EXPIRING_SOON";
    }
    const certs = Array.isArray(badge.matched_cert_numbers) && badge.matched_cert_numbers.length
      ? ` · ${esc(badge.matched_cert_numbers.join(", "))}`
      : "";
    const links = (Array.isArray(badge.matched_drive_links) ? badge.matched_drive_links : [])
      .map((raw) => safeUrl(raw))
      .filter(Boolean)
      .slice(0, 2)
      .map(
        (href, idx) =>
          `<a class="crm-badge crm-badge-primary" href="${esc(href)}" target="_blank" rel="noopener noreferrer">Drive #${idx + 1}</a>`
      )
      .join(" ");
    return `<span class="${cls}" title="${esc(badge.warning_vi || label)}">${esc(label)}${certs}</span> ${links}`;
  }

  function updateFxKpi(fx) {
    if (!fx || typeof fx !== "object") return;
    state.fxRate = fx;
    const sellNum = Number(fx.sell || 0);
    if (sellNum > 0) {
      const sub = `${fx.source || "Vietcombank"}${fx.updated_at ? ` • ${fmtDate(fx.updated_at)}` : ""}`;
      ui().setKpi("vcb", fmtVnd(sellNum), sub);
    }
  }

  async function ensureOrgsLoaded() {
    if (state.orgs.length) return;
    try {
      const res = await ui().api("/api/v1/capabilities/organizations?active_only=true");
      state.orgs = Array.isArray(res?.items) ? res.items : [];
      if (!state.compareOrgCodes.length && state.orgs.length) {
        state.compareOrgCodes = state.orgs.slice(0, 3).map((o) => o.org_code).filter(Boolean);
      }
    } catch (_) {
      state.orgs = [];
    }
  }

  function getAvailableOrgCodes() {
    const map = new Map();
    state.orgs.forEach((o) => {
      if (o?.org_code) map.set(o.org_code, o.org_name || o.org_code);
    });
    state.catalogItems.forEach((it) => {
      if (it?.org_code && !map.has(it.org_code)) {
        map.set(it.org_code, it.org_name || it.org_code);
      }
    });
    return Array.from(map.entries()).map(([org_code, org_name]) => ({ org_code, org_name }));
  }

  async function fetchCatalog() {
    const { allowed } = getAccess();
    if (!allowed) {
      state.lockedReason = "Tài khoản chưa được cấp quyền xem bảng giá thương mại";
      render();
      return;
    }
    state.catalogLoading = true;
    state.lockedReason = "";
    render();
    try {
      await ensureOrgsLoaded();
      const params = new URLSearchParams();
      if (state.catalogFilters.activity_type) params.set("activity_type", state.catalogFilters.activity_type);
      if (state.catalogFilters.org_codes.length) params.set("org_codes", state.catalogFilters.org_codes.join(","));
      if (state.catalogFilters.scale_tier) params.set("scale_tier", state.catalogFilters.scale_tier);
      if (state.catalogFilters.q) params.set("q", state.catalogFilters.q);
      params.set("limit", "200");
      const res = await ui().api(`/api/v1/pricing/catalog?${params.toString()}`);
      state.catalogItems = Array.isArray(res?.items) ? res.items : [];
      if (res?.fx_rate) updateFxKpi(res.fx_rate);
    } catch (err) {
      if (isForbiddenError(err)) {
        state.lockedReason = err?.message || "Tài khoản chưa được cấp quyền xem bảng giá thương mại";
      } else {
        ui().toast(`Lỗi tải bảng giá: ${err?.message || err}`, "error");
      }
    } finally {
      state.catalogLoading = false;
      render();
    }
  }

  async function fetchQuotes() {
    const { allowed } = getAccess();
    if (!allowed) return;
    state.quotesLoading = true;
    render();
    try {
      const res = await ui().api("/api/v1/pricing/quotes?limit=50");
      state.quotes = Array.isArray(res?.items) ? res.items : [];
    } catch (err) {
      if (isForbiddenError(err)) {
        state.lockedReason = err?.message || "Tài khoản chưa được cấp quyền xem bảng giá thương mại";
      } else {
        ui().toast(`Lỗi tải lịch sử báo giá: ${err?.message || err}`, "error");
      }
    } finally {
      state.quotesLoading = false;
      render();
    }
  }

  function renderHeaderBar(isAdmin) {
    const fx = state.fxRate;
    const fxText = fx && Number(fx.sell) > 0
      ? `VCB: 1 USD = ${fmtVnd(fx.sell)} (${fx.source || "Offline"})`
      : "VCB FX: Đang đồng bộ...";
    return `
      <div class="crm-card">
        <div class="crm-pr-head">
          <div>
            <h3 style="margin:0;">Studio Báo giá Đa Tổ chức — 4 Hoạt động ISO</h3>
            <div class="crm-muted">Thử nghiệm (VILAS) • Chứng nhận • Đào tạo • Tư vấn • Quy đổi VCB &amp; Khóa trần chiết khấu</div>
          </div>
          <div class="crm-pr-pill-row">
            <span class="crm-latency-pill">${esc(fxText)}</span>
            ${isAdmin ? `<button type="button" class="btn btn-primary btn-sm" data-pr-action="open-catalog-modal">+ Thêm / Cập nhật mục giá</button>` : ""}
            <button type="button" class="btn btn-secondary btn-sm" data-pr-action="refresh-all">Làm mới</button>
          </div>
        </div>
        <div class="crm-inner-tabs" style="margin-top:12px;">
          <button type="button" class="crm-inner-tab-btn ${state.subTab === "catalog" ? "active" : ""}" data-pr-subtab="catalog">Bảng giá 4 Hoạt động</button>
          <button type="button" class="crm-inner-tab-btn ${state.subTab === "calculator" ? "active" : ""}" data-pr-subtab="calculator">Máy tính Giá 4 Hoạt động</button>
          <button type="button" class="crm-inner-tab-btn ${state.subTab === "compare" ? "active" : ""}" data-pr-subtab="compare">So sánh Đa Tổ chức (1–4 đơn vị)</button>
          <button type="button" class="crm-inner-tab-btn ${state.subTab === "quotes" ? "active" : ""}" data-pr-subtab="quotes">Lịch sử Báo giá</button>
        </div>
      </div>
    `;
  }

  function renderCatalogSection(isAdmin) {
    const orgList = getAvailableOrgCodes();
    const items = state.catalogItems || [];
    const showCostCol = isAdmin && items.some((it) => it.cost_price !== undefined && it.cost_price !== null);
    const orgPills = orgList
      .map((o) => {
        const active = state.catalogFilters.org_codes.includes(o.org_code);
        const acts = Array.isArray(o.enabled_activities) && o.enabled_activities.length
          ? o.enabled_activities.map((a) => ({ CONSULTING: "TV", TRAINING: "ĐT", CERTIFICATION: "CN", TESTING: "TN" }[a] || a)).join("·")
          : "";
        return `<button type="button" class="crm-pr-pill-toggle ${active ? "active" : ""}" data-pr-filter-org="${esc(o.org_code)}" title="${esc((o.org_name || o.org_code) + (acts ? ` (${acts})` : ""))}">${esc(o.org_code)}${acts ? ` <small style="opacity:0.78;">[${esc(acts)}]</small>` : ""}</button>`;
      })
      .join("");

    const rowsHtml = items
      .map((it) => {
        const meta = it.metadata || {};
        const metaBits = [
          meta.test_parameter ? `Chỉ tiêu: ${meta.test_parameter}` : "",
          meta.test_method ? `PP: ${meta.test_method}` : "",
          meta.delivery_mode ? `Hình thức: ${meta.delivery_mode}` : "",
          meta.consulting_package ? `Gói: ${meta.consulting_package}` : "",
        ].filter(Boolean);
        const capHtml = it.activity_type === "TESTING"
          ? renderCapabilityBadge(it.capability_check || { capability_status: it.capability_status })
          : `<span class="crm-muted">—</span>`;
        const costCell = showCostCol
          ? `<td><strong>${fmtVnd(it.cost_price)}</strong>${it.annual_surveillance_cost ? `<div class="crm-muted">GS: ${fmtVnd(it.annual_surveillance_cost)}</div>` : ""}</td>`
          : "";
        return `
          <tr>
            <td>
              <strong>${esc(it.org_code)}</strong>
              ${it.is_priority ? `<span class="crm-badge crm-badge-success">Ưu tiên</span>` : ""}
              <div class="crm-muted">${esc(it.org_name || "")}</div>
            </td>
            <td><span class="crm-badge crm-badge-primary">${esc(it.activity_type)}</span></td>
            <td>
              <strong>${esc(it.service_name_vi)}</strong>
              <div class="crm-muted"><code>${esc(it.service_code)}</code>${metaBits.length ? ` · ${esc(metaBits.join(" | "))}` : ""}</div>
            </td>
            <td><code>${esc(it.scale_tier || "ALL")}</code><div class="crm-muted">${esc(it.unit_label || "Gói")}</div></td>
            ${costCell}
            <td>
              <strong>${fmtVnd(it.sell_price_vnd ?? it.sell_price)}</strong>
              <div class="crm-muted">${fmtUsd(it.sell_price_usd)}</div>
            </td>
            <td>
              ${it.annual_surveillance_sell ? `<div>GS: ${fmtVnd(it.annual_surveillance_sell)}</div>` : ""}
              ${it.iaf_fee_vnd ? `<div class="crm-muted">IAF: ${fmtVnd(it.iaf_fee_vnd)}</div>` : `<div class="crm-muted">—</div>`}
            </td>
            <td>${Number(it.max_discount_pct || 0).toFixed(1)}%<div class="crm-muted">VAT ${Number(it.vat_rate_percent || 0).toFixed(0)}%</div></td>
            <td>${capHtml}</td>
            <td>
              <div class="crm-pr-pill-row">
                <button type="button" class="btn btn-secondary btn-sm" data-pr-calc-item="${esc(it.catalog_item_id)}">Tính giá</button>
                ${isAdmin ? `<button type="button" class="btn btn-secondary btn-sm" data-pr-edit-item="${esc(it.catalog_item_id)}">Sửa</button>` : ""}
                ${isAdmin ? `<button type="button" class="btn btn-secondary btn-sm" data-pr-del-item="${esc(it.catalog_item_id)}">Xóa</button>` : ""}
              </div>
            </td>
          </tr>
        `;
      })
      .join("");

    return `
      <div class="crm-toolbar">
        <div class="crm-pr-pill-row" style="flex:1;">
          <select id="prCatActFilter" aria-label="Lọc theo hoạt động">
            <option value="">Tất cả 4 hoạt động</option>
            ${ACTIVITIES.map((a) => `<option value="${a}" ${state.catalogFilters.activity_type === a ? "selected" : ""}>${esc(ACTIVITY_LABELS[a])}</option>`).join("")}
          </select>
          <select id="prCatTierFilter" aria-label="Lọc quy mô">
            <option value="">Mọi quy mô</option>
            ${SCALE_TIERS.map((t) => `<option value="${t}" ${state.catalogFilters.scale_tier === t ? "selected" : ""}>${esc(t)}</option>`).join("")}
          </select>
          <input id="prCatQueryInput" type="search" value="${esc(state.catalogFilters.q)}" placeholder="Tìm dịch vụ, mã, chỉ tiêu VILAS..." style="min-width:210px;flex:1;" />
          <button type="button" class="btn btn-primary btn-sm" data-pr-action="apply-catalog-filter">Lọc bảng giá</button>
        </div>
        <div class="crm-pr-pill-row" style="width:100%;">
          <span class="crm-muted">Lọc tổ chức:</span>
          ${orgPills || `<span class="crm-muted">Chưa có danh sách tổ chức</span>`}
          ${state.catalogFilters.org_codes.length ? `<button type="button" class="btn btn-secondary btn-sm" data-pr-action="clear-org-filter">Bỏ lọc tổ chức</button>` : ""}
        </div>
      </div>

      <div class="crm-card">
        <div class="crm-card-header">
          <h4>Danh mục Bảng giá Đa Tổ chức (${items.length} mục)</h4>
          <span class="crm-muted">${state.catalogLoading ? "Đang tải..." : "Sẵn sàng"}</span>
        </div>
        <div class="crm-table-wrap">
          <table class="crm-table">
            <thead>
              <tr>
                <th>Tổ chức</th>
                <th>Hoạt động</th>
                <th>Dịch vụ</th>
                <th>Quy mô / ĐVT</th>
                ${showCostCol ? "<th>Giá vốn (Admin)</th>" : ""}
                <th>Giá bán</th>
                <th>Giám sát / IAF</th>
                <th>CK tối đa</th>
                <th>Kiểm tra VILAS</th>
                <th>Thao tác</th>
              </tr>
            </thead>
            <tbody>
              ${rowsHtml || `<tr><td colspan="${showCostCol ? 10 : 9}" class="crm-muted">Không tìm thấy hạng mục bảng giá phù hợp bộ lọc.</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderCalculatorFields(orgList) {
    const act = state.calcActivity;
    const orgOpts = orgList.length
      ? orgList.map((o) => `<option value="${esc(o.org_code)}">${esc(o.org_code)} — ${esc(o.org_name)}</option>`).join("")
      : `<option value="ISOCERT">ISOCERT</option><option value="ISSQ">ISSQ</option>`;

    let specificHtml = "";
    if (act === "TESTING") {
      specificHtml = `
        <div class="crm-pr-grid-3">
          <label class="crm-pr-field">Chỉ tiêu thử nghiệm
            <input id="prCalcTestParam" type="text" placeholder="VD: pH, Pb, Độ bền kéo" />
          </label>
          <label class="crm-pr-field">Phương pháp thử
            <input id="prCalcTestMethod" type="text" placeholder="VD: TCVN 6492:2011" />
          </label>
          <label class="crm-pr-field">Nền mẫu
            <input id="prCalcSampleMatrix" type="text" placeholder="VD: Nước thải, Thực phẩm" />
          </label>
          <label class="crm-pr-field">Tiêu chuẩn / QCVN
            <input id="prCalcStdCode" type="text" placeholder="VD: QCVN 40:2011/BTNMT" />
          </label>
          <label class="crm-pr-field">Số lượng mẫu
            <input id="prCalcSampleCount" type="number" min="1" value="1" />
          </label>
          <label class="crm-pr-field">Phụ thu làm nhanh (%)
            <input id="prCalcExpressPct" type="number" min="0" max="100" placeholder="Mặc định theo catalog" />
          </label>
        </div>
        <label style="display:inline-flex;align-items:center;gap:6px;margin-top:8px;font-size:13px;font-weight:700;">
          <input id="prCalcIsExpress" type="checkbox" /> Yêu cầu thử nghiệm nhanh (Express)
        </label>
      `;
    } else if (act === "CERTIFICATION") {
      specificHtml = `
        <div class="crm-pr-grid-3">
          <label class="crm-pr-field">Cơ sở tính quy mô (Dual-scale)
            <select id="prCalcScaleBasis">
              <option value="EMPLOYEES_AND_DEPTS">Nhân sự &amp; Phòng ban</option>
              <option value="FARMING_AREA_HA">Diện tích canh tác (Ha)</option>
            </select>
          </label>
          <label class="crm-pr-field">Số nhân sự
            <input id="prCalcEmpCount" type="number" min="0" value="45" />
          </label>
          <label class="crm-pr-field">Số phòng ban
            <input id="prCalcDeptCount" type="number" min="0" value="5" />
          </label>
          <label class="crm-pr-field">Diện tích (Ha — nếu chọn Ha)
            <input id="prCalcAreaHa" type="number" min="0" step="0.1" value="15" />
          </label>
          <label class="crm-pr-field">Dấu công nhận
            <select id="prCalcMark">
              <option value="IAF">IAF</option>
              <option value="BOA">BOA (BoA)</option>
              <option value="MINISTRY">MINISTRY (Bộ ngành)</option>
              <option value="NONE">NONE</option>
            </select>
          </label>
          <label class="crm-pr-field">Ép bậc quy mô (tùy chọn)
            <select id="prCalcTierOverride">
              <option value="">Tự động tính</option>
              ${SCALE_TIERS.map((t) => `<option value="${t}">${esc(t)}</option>`).join("")}
            </select>
          </label>
        </div>
        <div class="crm-pr-pill-row" style="margin-top:8px;">
          <label style="display:inline-flex;align-items:center;gap:6px;font-size:13px;font-weight:700;">
            <input id="prCalcSurv2y" type="checkbox" checked /> Bao gồm giám sát 2 năm (Năm 1 + Năm 2)
          </label>
          <label style="display:inline-flex;align-items:center;gap:6px;font-size:13px;font-weight:700;">
            <input id="prCalcRecert" type="checkbox" /> Bao gồm tái chứng nhận (năm 3)
          </label>
        </div>
      `;
    } else if (act === "TRAINING") {
      specificHtml = `
        <div class="crm-pr-grid-4">
          <label class="crm-pr-field">Hình thức đào tạo
            <select id="prCalcDeliveryMode">
              <option value="IN_HOUSE">IN_HOUSE (Tại doanh nghiệp)</option>
              <option value="PUBLIC">PUBLIC (Lớp công khai)</option>
              <option value="ONLINE">ONLINE (Trực tuyến)</option>
            </select>
          </label>
          <label class="crm-pr-field">Đơn vị tính phí
            <select id="prCalcBillingUnit">
              <option value="DAY">Theo Ngày (DAY)</option>
              <option value="TRAINEE">Theo Học viên (TRAINEE)</option>
            </select>
          </label>
          <label class="crm-pr-field">Số ngày đào tạo
            <input id="prCalcTrainDays" type="number" min="1" value="2" />
          </label>
          <label class="crm-pr-field">Số học viên
            <input id="prCalcTrainees" type="number" min="1" value="20" />
          </label>
        </div>
      `;
    } else {
      specificHtml = `
        <div class="crm-pr-grid-4">
          <label class="crm-pr-field">Gói tư vấn
            <select id="prCalcConsPkg">
              <option value="SINGLE_MS">SINGLE_MS (1 HTQL)</option>
              <option value="IMS">IMS (Tích hợp nhiều HTQL)</option>
              <option value="PRODUCTIVITY">PRODUCTIVITY (Công cụ NSCL)</option>
              <option value="TCCS">TCCS / Hợp chuẩn / Hợp quy</option>
              <option value="LAB_17025">LAB_17025 (ISO/IEC 17025)</option>
            </select>
          </label>
          <label class="crm-pr-field">Cơ sở quy mô
            <select id="prCalcScaleBasis">
              <option value="EMPLOYEES_AND_DEPTS">Nhân sự &amp; Phòng ban</option>
              <option value="FARMING_AREA_HA">Diện tích trang trại (Ha)</option>
            </select>
          </label>
          <label class="crm-pr-field">Số nhân sự / Diện tích Ha
            <input id="prCalcEmpCount" type="number" min="0" value="45" />
          </label>
          <label class="crm-pr-field">Số phòng ban
            <input id="prCalcDeptCount" type="number" min="0" value="5" />
          </label>
        </div>
      `;
    }

    return `
      <div class="crm-pr-grid-3" style="margin-bottom:10px;">
        <label class="crm-pr-field">Tổ chức cung cấp
          <select id="prCalcOrgCode">${orgOpts}</select>
        </label>
        <label class="crm-pr-field">Mã dịch vụ (tùy chọn)
          <input id="prCalcSvcCode" type="text" placeholder="Để trống = tự khớp dịch vụ phù hợp" />
        </label>
        <label class="crm-pr-field">Chiết khấu đề xuất (%)
          <input id="prCalcDiscount" type="number" min="0" max="100" step="0.5" value="0" />
        </label>
      </div>
      ${specificHtml}
    `;
  }

  function renderBreakdownCard(bd, isAdmin) {
    if (!bd) {
      return `
        <div class="crm-empty-state">
          <h4>Chưa có kết quả tính giá</h4>
          <p>Chọn loại hoạt động, nhập thông số và nhấn <strong>Tính giá ngay</strong> để xem bảng chiết tính VND/USD &amp; kiểm tra năng lực VILAS.</p>
        </div>
      `;
    }
    const lockedBanner = bd.status === "PENDING_DISCOUNT_APPROVAL" || bd.requires_discount_approval
      ? `<div class="crm-discount-lock-banner" style="margin-bottom:12px;">
           <span>⚠️ PENDING_DISCOUNT_APPROVAL — Chiết khấu đề xuất (${Number(bd.requested_discount_pct || 0).toFixed(1)}%) vượt trần cho phép (${Number(bd.max_allowed_discount_pct || 0).toFixed(1)}%).</span>
           <span class="crm-badge crm-badge-warn">Cần Admin phê duyệt</span>
         </div>`
      : "";
    const testingCap = bd.activity_type === "TESTING"
      ? `<div style="margin:8px 0;"><strong>Kiểm tra năng lực VILAS/Bộ ngành:</strong> ${renderCapabilityBadge(bd.capability_check)}</div>`
      : "";
    const adminCostHtml = isAdmin && bd.cost_breakdown && typeof bd.cost_breakdown === "object"
      ? `<div class="crm-card" style="margin-top:10px;background:var(--crm-surface-alt);">
           <strong style="font-size:12.5px;">Chi tiết Giá vốn nội bộ (chỉ Admin)</strong>
           ${Object.entries(bd.cost_breakdown)
             .map(([k, v]) => `<div class="crm-pr-kv"><span>${esc(k)}</span><strong>${fmtVnd(v)}</strong></div>`)
             .join("")}
         </div>`
      : "";
    const warningsHtml = Array.isArray(bd.warnings_vi) && bd.warnings_vi.length
      ? `<div style="margin-top:10px;">
           ${bd.warnings_vi.map((w) => `<div class="crm-badge crm-badge-warn" style="white-space:normal;margin-bottom:4px;">${esc(w)}</div>`).join("")}
         </div>`
      : "";

    return `
      <div class="crm-card">
        ${lockedBanner}
        <div class="crm-card-header">
          <div>
            <h4>${esc(bd.service_name_vi)} (<code>${esc(bd.service_code)}</code>)</h4>
            <div class="crm-muted">${esc(bd.org_code)} — ${esc(bd.org_name || "")} · Nhóm ${esc(bd.activity_type)} · Quy mô ${esc(bd.scale_tier)} · Thời gian ${Number(bd.lead_time_days || 0)} ngày</div>
          </div>
          <span class="crm-badge ${bd.status === "PENDING_DISCOUNT_APPROVAL" ? "crm-badge-warn" : "crm-badge-success"}">${esc(bd.status)}</span>
        </div>
        ${testingCap}
        <div class="crm-pr-kv"><span>Đơn giá gốc (${esc(bd.quantity)} ${esc(bd.unit_label)})</span><span>${fmtVnd(bd.base_sell_vnd)}</span></div>
        ${bd.surcharges_vnd ? `<div class="crm-pr-kv"><span>Phụ thu làm nhanh (Express)</span><span>${fmtVnd(bd.surcharges_vnd)}</span></div>` : ""}
        ${bd.initial_audit_vnd ? `<div class="crm-pr-kv"><span>Đánh giá chứng nhận lần đầu</span><span>${fmtVnd(bd.initial_audit_vnd)}</span></div>` : ""}
        ${bd.surveillance_year1_vnd ? `<div class="crm-pr-kv"><span>Giám sát năm 1</span><span>${fmtVnd(bd.surveillance_year1_vnd)}</span></div>` : ""}
        ${bd.surveillance_year2_vnd ? `<div class="crm-pr-kv"><span>Giám sát năm 2</span><span>${fmtVnd(bd.surveillance_year2_vnd)}</span></div>` : ""}
        ${bd.recertification_vnd ? `<div class="crm-pr-kv"><span>Tái chứng nhận</span><span>${fmtVnd(bd.recertification_vnd)}</span></div>` : ""}
        ${bd.accreditation_fee_vnd ? `<div class="crm-pr-kv"><span>Phí dấu công nhận</span><span>${fmtVnd(bd.accreditation_fee_vnd)}</span></div>` : ""}
        <div class="crm-pr-kv"><span>Tạm tính trước chiết khấu</span><strong>${fmtVnd(bd.subtotal_before_discount_vnd)}</strong></div>
        <div class="crm-pr-kv"><span>Chiết khấu áp dụng (${Number(bd.effective_discount_pct || 0).toFixed(1)}% / trần ${Number(bd.max_allowed_discount_pct || 0).toFixed(1)}%)</span><span>-${fmtVnd(bd.discount_amount_vnd)}</span></div>
        <div class="crm-pr-kv"><span>Trước VAT</span><span>${fmtVnd(bd.subtotal_before_vat_vnd)}</span></div>
        <div class="crm-pr-kv"><span>VAT (${Number(bd.vat_rate_percent || 0).toFixed(0)}%)</span><span>${fmtVnd(bd.vat_amount_vnd)}</span></div>
        <div class="crm-pr-kv crm-pr-total-row"><span>TỔNG THANH TOÁN (VND / USD)</span><span>${fmtVnd(bd.total_after_vat_vnd)} · ${fmtUsd(bd.total_usd)}</span></div>
        ${warningsHtml}
        ${adminCostHtml}
      </div>
    `;
  }

  function renderCalculatorSection(isAdmin) {
    const orgList = getAvailableOrgCodes();
    const actBtns = ACTIVITIES.map(
      (a) =>
        `<button type="button" class="crm-pr-pill-toggle ${state.calcActivity === a ? "active" : ""}" data-pr-calc-act="${a}">${esc(ACTIVITY_LABELS[a])}</button>`
    ).join("");
    return `
      <div class="crm-card">
        <div class="crm-card-header">
          <h4>Máy tính Giá 4 Hoạt động</h4>
          <div class="crm-pr-pill-row">${actBtns}</div>
        </div>
        <form id="prCalculatorForm">
          ${renderCalculatorFields(orgList)}
          <div class="crm-pr-pill-row" style="margin-top:12px;">
            <button type="submit" class="btn btn-primary btn-sm" ${state.calcLoading ? "disabled" : ""}>${state.calcLoading ? "Đang tính..." : "Tính giá ngay"}</button>
          </div>
        </form>
      </div>
      ${renderBreakdownCard(state.calcResult, isAdmin)}
    `;
  }

  function renderCompareLineRow(ln, idx) {
    let extra = "";
    if (ln.activity_type === "TESTING") {
      extra = `
        <label class="crm-pr-field">Chỉ tiêu thử
          <input type="text" data-pr-line-field="test_parameter" data-line-idx="${idx}" value="${esc(ln.test_parameter)}" placeholder="VD: pH, Pb" />
        </label>
        <label class="crm-pr-field">Số mẫu
          <input type="number" min="1" data-pr-line-field="sample_count" data-line-idx="${idx}" value="${esc(ln.sample_count)}" />
        </label>
        <label class="crm-pr-field">Làm nhanh
          <select data-pr-line-field="is_express" data-line-idx="${idx}">
            <option value="false" ${!ln.is_express ? "selected" : ""}>Thường</option>
            <option value="true" ${ln.is_express ? "selected" : ""}>Express</option>
          </select>
        </label>
      `;
    } else if (ln.activity_type === "CERTIFICATION") {
      extra = `
        <label class="crm-pr-field">Nhân sự
          <input type="number" min="0" data-pr-line-field="employee_count" data-line-idx="${idx}" value="${esc(ln.employee_count)}" />
        </label>
        <label class="crm-pr-field">Dấu công nhận
          <select data-pr-line-field="accreditation_mark" data-line-idx="${idx}">
            <option value="IAF" ${ln.accreditation_mark === "IAF" ? "selected" : ""}>IAF</option>
            <option value="BOA" ${ln.accreditation_mark === "BOA" ? "selected" : ""}>BOA</option>
            <option value="MINISTRY" ${ln.accreditation_mark === "MINISTRY" ? "selected" : ""}>MINISTRY</option>
            <option value="NONE" ${ln.accreditation_mark === "NONE" ? "selected" : ""}>NONE</option>
          </select>
        </label>
        <label class="crm-pr-field">Giám sát 2 năm
          <select data-pr-line-field="include_surveillance_2_years" data-line-idx="${idx}">
            <option value="true" ${ln.include_surveillance_2_years ? "selected" : ""}>Có</option>
            <option value="false" ${!ln.include_surveillance_2_years ? "selected" : ""}>Không</option>
          </select>
        </label>
      `;
    } else if (ln.activity_type === "TRAINING") {
      extra = `
        <label class="crm-pr-field">Hình thức
          <select data-pr-line-field="delivery_mode" data-line-idx="${idx}">
            <option value="IN_HOUSE" ${ln.delivery_mode === "IN_HOUSE" ? "selected" : ""}>IN_HOUSE</option>
            <option value="PUBLIC" ${ln.delivery_mode === "PUBLIC" ? "selected" : ""}>PUBLIC</option>
            <option value="ONLINE" ${ln.delivery_mode === "ONLINE" ? "selected" : ""}>ONLINE</option>
          </select>
        </label>
        <label class="crm-pr-field">Đơn vị
          <select data-pr-line-field="billing_unit" data-line-idx="${idx}">
            <option value="DAY" ${ln.billing_unit === "DAY" ? "selected" : ""}>DAY</option>
            <option value="TRAINEE" ${ln.billing_unit === "TRAINEE" ? "selected" : ""}>TRAINEE</option>
          </select>
        </label>
        <label class="crm-pr-field">Ngày / Học viên
          <input type="number" min="1" data-pr-line-field="${ln.billing_unit === "TRAINEE" ? "trainee_count" : "training_days"}" data-line-idx="${idx}" value="${esc(ln.billing_unit === "TRAINEE" ? ln.trainee_count : ln.training_days)}" />
        </label>
      `;
    } else {
      extra = `
        <label class="crm-pr-field">Gói tư vấn
          <select data-pr-line-field="consulting_package" data-line-idx="${idx}">
            <option value="SINGLE_MS" ${ln.consulting_package === "SINGLE_MS" ? "selected" : ""}>SINGLE_MS</option>
            <option value="IMS" ${ln.consulting_package === "IMS" ? "selected" : ""}>IMS</option>
            <option value="PRODUCTIVITY" ${ln.consulting_package === "PRODUCTIVITY" ? "selected" : ""}>PRODUCTIVITY</option>
            <option value="TCCS" ${ln.consulting_package === "TCCS" ? "selected" : ""}>TCCS</option>
            <option value="LAB_17025" ${ln.consulting_package === "LAB_17025" ? "selected" : ""}>LAB_17025</option>
          </select>
        </label>
        <label class="crm-pr-field">Nhân sự
          <input type="number" min="0" data-pr-line-field="employee_count" data-line-idx="${idx}" value="${esc(ln.employee_count)}" />
        </label>
        <label class="crm-pr-field">Phòng ban
          <input type="number" min="0" data-pr-line-field="department_count" data-line-idx="${idx}" value="${esc(ln.department_count)}" />
        </label>
      `;
    }

    return `
      <div class="crm-pr-line-card">
        <div class="crm-pr-head">
          <strong>Hạng mục #${idx + 1}</strong>
          ${state.compareLines.length > 1 ? `<button type="button" class="btn btn-secondary btn-sm" data-pr-rm-line="${idx}">Xóa dòng</button>` : ""}
        </div>
        <div class="crm-pr-grid-4">
          <label class="crm-pr-field">Hoạt động
            <select data-pr-line-field="activity_type" data-line-idx="${idx}">
              ${ACTIVITIES.map((a) => `<option value="${a}" ${ln.activity_type === a ? "selected" : ""}>${esc(a)}</option>`).join("")}
            </select>
          </label>
          <label class="crm-pr-field">Mã dịch vụ (tùy chọn)
            <input type="text" data-pr-line-field="service_code" data-line-idx="${idx}" value="${esc(ln.service_code)}" placeholder="VD: ISO9001" />
          </label>
          ${extra}
        </div>
      </div>
    `;
  }

  function renderCompareResults(isAdmin) {
    const res = state.compareResult;
    if (!res) return "";
    const banner = res.requires_discount_approval || res.status === "PENDING_DISCOUNT_APPROVAL"
      ? `<div class="crm-discount-lock-banner">
           <span>⚠️ PENDING_DISCOUNT_APPROVAL — Chiết khấu (${Number(res.requested_discount_pct || 0).toFixed(1)}%) vượt trần (${Number(res.max_allowed_discount_pct || 0).toFixed(1)}%).</span>
           ${res.quote_code ? `<span class="crm-badge crm-badge-warn">Mã BG: ${esc(res.quote_code)}</span>` : ""}
         </div>`
      : "";

    const cols = (res.options || [])
      .map((opt) => {
        const isBest = res.recommended_org_code && opt.org_code === res.recommended_org_code;
        const showAdminCost = isAdmin && opt.total_cost_vnd !== undefined && opt.total_cost_vnd !== null;
        const itemsHtml = (opt.items || [])
          .map(
            (it) => `
              <div class="crm-pr-kv">
                <span>
                  <strong>${esc(it.service_code)}</strong> · ${esc(it.service_name_vi)}
                  ${it.activity_type === "TESTING" ? `<div>${renderCapabilityBadge(it.capability_check)}</div>` : ""}
                </span>
                <strong>${fmtVnd(it.total_after_vat_vnd)}</strong>
              </div>
            `
          )
          .join("");
        const gapHtml = opt.has_capability_gap
          ? `<div class="crm-badge crm-badge-danger" style="white-space:normal;">Thiếu / Hết hạn năng lực: ${esc((opt.missing_services || []).join(", ") || "Xem cảnh báo")}</div>`
          : `<div class="crm-badge crm-badge-success">Đủ năng lực triển khai</div>`;
        const warnHtml = (opt.capability_warnings || [])
          .map((w) => `<div class="crm-muted" style="color:#d97706;">• ${esc(w)}</div>`)
          .join("");

        return `
          <div class="crm-compare-col ${isBest ? "crm-compare-best" : ""}">
            <div class="crm-pr-head">
              <strong>#${Number(opt.rank_by_price || 1)} · ${esc(opt.org_code)}</strong>
              ${isBest ? `<span class="crm-badge crm-badge-success">Đề xuất tốt nhất</span>` : ""}
            </div>
            <div class="crm-muted">${esc(opt.org_name || opt.org_code)}${opt.is_priority ? " • Tổ chức ưu tiên" : ""}</div>
            ${gapHtml}
            <div style="margin:4px 0;">${itemsHtml || `<div class="crm-muted">Không có hạng mục khớp biểu giá.</div>`}</div>
            <div class="crm-pr-kv"><span>Trước VAT</span><span>${fmtVnd(opt.total_before_vat_vnd)}</span></div>
            <div class="crm-pr-kv crm-pr-total-row"><span>Sau VAT</span><span>${fmtVnd(opt.total_after_vat_vnd)} · ${fmtUsd(opt.total_usd)}</span></div>
            ${showAdminCost ? `<div class="crm-pr-kv"><span>Giá vốn tổng (Admin)</span><strong>${fmtVnd(opt.total_cost_vnd)}</strong></div>` : ""}
            ${warnHtml}
          </div>
        `;
      })
      .join("");

    const mdHtml = state.compareMarkdown
      ? `<div class="crm-card">
           <div class="crm-card-header">
             <h4>Báo giá Xuất Markdown</h4>
             <div class="crm-pr-pill-row">
               <button type="button" class="btn btn-secondary btn-sm" data-pr-action="copy-md">Sao chép Markdown</button>
               <button type="button" class="btn btn-secondary btn-sm" data-pr-action="download-md">Tải .md</button>
             </div>
           </div>
           <pre class="crm-pr-md-pre">${esc(state.compareMarkdown)}</pre>
         </div>`
      : "";

    return `
      ${banner}
      <div class="crm-compare-grid">${cols}</div>
      ${mdHtml}
    `;
  }

  function renderCompareSection(isAdmin) {
    const orgList = getAvailableOrgCodes();
    const orgPills = orgList
      .map((o) => {
        const selected = state.compareOrgCodes.includes(o.org_code);
        return `<button type="button" class="crm-pr-pill-toggle ${selected ? "active" : ""}" data-pr-cmp-org="${esc(o.org_code)}">${selected ? "✓ " : ""}${esc(o.org_code)}</button>`;
      })
      .join("");
    return `
      <div class="crm-card">
        <div class="crm-card-header">
          <h4>So sánh Đa Tổ chức (1–4 đơn vị)</h4>
          <span class="crm-muted">Đã chọn ${state.compareOrgCodes.length}/4 tổ chức</span>
        </div>
        <div class="crm-pr-grid-3" style="margin-bottom:10px;">
          <label class="crm-pr-field">Tiêu đề báo giá
            <input id="prCmpTitle" type="text" value="${esc(state.compareTitle)}" />
          </label>
          <label class="crm-pr-field">Tiền tệ hiển thị
            <select id="prCmpCurrency">
              <option value="BOTH" ${state.compareCurrency === "BOTH" ? "selected" : ""}>VND + USD</option>
              <option value="VND" ${state.compareCurrency === "VND" ? "selected" : ""}>VND</option>
              <option value="USD" ${state.compareCurrency === "USD" ? "selected" : ""}>USD</option>
            </select>
          </label>
          <label class="crm-pr-field">Chiết khấu đề xuất (%)
            <input id="prCmpDiscount" type="number" min="0" max="100" step="0.5" value="${esc(state.compareDiscount)}" />
          </label>
        </div>
        <div style="margin-bottom:10px;">
          <div class="crm-muted" style="margin-bottom:5px;">Chọn 1–4 tổ chức so sánh song song:</div>
          <div class="crm-pr-pill-row">${orgPills || `<span class="crm-muted">Chưa có tổ chức khả dụng</span>`}</div>
        </div>
        <div style="display:flex;flex-direction:column;gap:8px;">
          ${state.compareLines.map((ln, idx) => renderCompareLineRow(ln, idx)).join("")}
        </div>
        <div class="crm-pr-pill-row" style="margin-top:12px;">
          <button type="button" class="btn btn-secondary btn-sm" data-pr-action="add-cmp-line">+ Thêm hạng mục</button>
          <button type="button" class="btn btn-primary btn-sm" data-pr-action="run-compare" ${state.compareLoading ? "disabled" : ""}>${state.compareLoading ? "Đang so sánh..." : "So sánh song song"}</button>
          <button type="button" class="btn btn-secondary btn-sm" data-pr-action="save-quote" ${state.compareLoading ? "disabled" : ""}>Lưu báo giá</button>
          <button type="button" class="btn btn-secondary btn-sm" data-pr-action="export-md" ${state.compareLoading ? "disabled" : ""}>Xuất Markdown</button>
        </div>
      </div>
      ${renderCompareResults(isAdmin)}
    `;
  }

  function renderQuotesSection(isAdmin) {
    const quotes = state.quotes || [];
    const showCost = isAdmin && quotes.some((q) => q.total_cost_vnd !== undefined && q.total_cost_vnd !== null);
    const rows = quotes
      .map((q) => {
        const badgeCls = q.status === "PENDING_DISCOUNT_APPROVAL" ? "crm-badge-warn" : "crm-badge-primary";
        const costTd = showCost ? `<td>${fmtVnd(q.total_cost_vnd)}</td>` : "";
        return `
          <tr>
            <td><code>${esc(q.quote_code || q.quote_id)}</code></td>
            <td><strong>${esc(q.title_vi || "—")}</strong></td>
            <td><span class="crm-badge ${badgeCls}">${esc(q.status)}</span></td>
            <td>${Number(q.requested_discount_pct || 0).toFixed(1)}% / ${Number(q.max_allowed_discount_pct || 0).toFixed(1)}%</td>
            ${costTd}
            <td><strong>${fmtVnd(q.total_sell_after_vat_vnd)}</strong><div class="crm-muted">${fmtUsd(q.total_sell_usd)}</div></td>
            <td>${esc(fmtDate(q.created_at))}</td>
            <td><button type="button" class="btn btn-secondary btn-sm" data-pr-view-quote="${esc(q.quote_id)}">Xem chi tiết</button></td>
          </tr>
        `;
      })
      .join("");
    return `
      <div class="crm-card">
        <div class="crm-card-header">
          <h4>Lịch sử Báo giá Đa Tổ chức (${quotes.length})</h4>
          <button type="button" class="btn btn-secondary btn-sm" data-pr-action="reload-quotes">Tải lại</button>
        </div>
        <div class="crm-table-wrap">
          <table class="crm-table">
            <thead>
              <tr>
                <th>Mã BG</th>
                <th>Tiêu đề</th>
                <th>Trạng thái</th>
                <th>CK (Đề xuất / Trần)</th>
                ${showCost ? "<th>Giá vốn (Admin)</th>" : ""}
                <th>Tổng sau VAT</th>
                <th>Ngày tạo</th>
                <th></th>
              </tr>
            </thead>
            <tbody>
              ${rows || `<tr><td colspan="${showCost ? 8 : 7}" class="crm-muted">${state.quotesLoading ? "Đang tải..." : "Chưa có báo giá nào được lưu."}</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderQuoteModal(isAdmin) {
    const q = state.activeQuoteModal;
    if (!q) return "";
    const items = Array.isArray(q.items) ? q.items : [];
    const showCost = isAdmin && (q.total_cost_vnd !== undefined && q.total_cost_vnd !== null || items.some((it) => it.line_cost_vnd !== undefined && it.line_cost_vnd !== null));
    const rows = items
      .map(
        (it) => `
          <tr>
            <td><span class="crm-badge crm-badge-primary">${esc(it.activity_group)}</span></td>
            <td><strong>${esc(it.service_name_vi)}</strong><div class="crm-muted"><code>${esc(it.service_code)}</code></div></td>
            <td>${esc(it.quantity)} ${esc(it.unit_label)}</td>
            ${showCost ? `<td>${fmtVnd(it.line_cost_vnd)}</td>` : ""}
            <td><strong>${fmtVnd(it.line_sell_vnd)}</strong><div class="crm-muted">${fmtUsd(it.line_sell_usd)}</div></td>
          </tr>
        `
      )
      .join("");
    return `
      <div class="crm-modal-backdrop" role="dialog" aria-modal="true" aria-label="Chi tiết báo giá">
        <div class="crm-modal-card">
          <div class="crm-card-header">
            <h4>Báo giá ${esc(q.quote_code || q.quote_id)} — ${esc(q.title_vi || "")}</h4>
            <button type="button" class="btn btn-secondary btn-sm" data-pr-action="close-quote-modal">Đóng</button>
          </div>
          ${q.status === "PENDING_DISCOUNT_APPROVAL" ? `<div class="crm-discount-lock-banner" style="margin-bottom:10px;">⚠️ Trạng thái PENDING_DISCOUNT_APPROVAL (CK ${Number(q.requested_discount_pct || 0).toFixed(1)}% &gt; ${Number(q.max_allowed_discount_pct || 0).toFixed(1)}%)</div>` : ""}
          <div class="crm-muted" style="margin-bottom:10px;">VCB Sell: ${fmtVnd(q.vcb_sell_rate)} (${esc(q.vcb_rate_source || "")}) · Sau VAT: <strong>${fmtVnd(q.total_sell_after_vat_vnd)}</strong> (${fmtUsd(q.total_sell_usd)})</div>
          <div class="crm-table-wrap">
            <table class="crm-table">
              <thead>
                <tr><th>Nhóm</th><th>Dịch vụ</th><th>SL</th>${showCost ? "<th>Giá vốn</th>" : ""}<th>Thành tiền</th></tr>
              </thead>
              <tbody>${rows || `<tr><td colspan="${showCost ? 5 : 4}" class="crm-muted">Không có hạng mục.</td></tr>`}</tbody>
            </table>
          </div>
        </div>
      </div>
    `;
  }

  function renderCatalogModal() {
    const it = state.catalogModalItem;
    if (!it) return "";
    const meta = it.metadata || {};
    const orgCodes = getAvailableOrgCodes();
    const orgOpts = orgCodes.length
      ? orgCodes.map((o) => `<option value="${esc(o.org_code)}" ${it.org_code === o.org_code ? "selected" : ""}>${esc(o.org_code)} — ${esc(o.org_name)}</option>`).join("")
      : `<option value="ISOCERT">ISOCERT</option><option value="ISSQ">ISSQ</option>`;
    return `
      <div class="crm-modal-backdrop" role="dialog" aria-modal="true" aria-label="Thêm hoặc cập nhật mục giá">
        <div class="crm-modal-card">
          <div class="crm-card-header">
            <h4>${it.catalog_item_id ? "Cập nhật mục giá" : "Thêm mục giá mới (Admin)"}</h4>
            <button type="button" class="btn btn-secondary btn-sm" data-pr-action="close-catalog-modal">Đóng</button>
          </div>
          <form id="prCatalogUpsertForm" class="crm-pr-grid-2">
            <label class="crm-pr-field">Tổ chức *
              <select name="org_code" required>${orgOpts}</select>
            </label>
            <label class="crm-pr-field">Hoạt động *
              <select name="activity_type" required>
                ${ACTIVITIES.map((a) => `<option value="${a}" ${it.activity_type === a ? "selected" : ""}>${esc(a)}</option>`).join("")}
              </select>
            </label>
            <label class="crm-pr-field">Mã dịch vụ *
              <input name="service_code" type="text" required value="${esc(it.service_code || "")}" placeholder="VD: ISO9001" />
            </label>
            <label class="crm-pr-field">Tên dịch vụ (Tiếng Việt) *
              <input name="service_name_vi" type="text" required value="${esc(it.service_name_vi || "")}" placeholder="VD: Chứng nhận ISO 9001:2015" />
            </label>
            <label class="crm-pr-field">Bậc quy mô
              <select name="scale_tier">
                ${SCALE_TIERS.map((t) => `<option value="${t}" ${(it.scale_tier || "ALL") === t ? "selected" : ""}>${esc(t)}</option>`).join("")}
              </select>
            </label>
            <label class="crm-pr-field">Đơn vị tính
              <input name="unit_label" type="text" value="${esc(it.unit_label || "Gói")}" />
            </label>
            <label class="crm-pr-field">Giá vốn (Admin)
              <input name="cost_price" type="number" min="0" step="1000" value="${esc(it.cost_price ?? 0)}" />
            </label>
            <label class="crm-pr-field">Giá bán *
              <input name="sell_price" type="number" min="0" step="1000" required value="${esc(it.sell_price ?? 0)}" />
            </label>
            <label class="crm-pr-field">Giám sát năm (Giá vốn)
              <input name="annual_surveillance_cost" type="number" min="0" step="1000" value="${esc(it.annual_surveillance_cost ?? 0)}" />
            </label>
            <label class="crm-pr-field">Giám sát năm (Giá bán)
              <input name="annual_surveillance_sell" type="number" min="0" step="1000" value="${esc(it.annual_surveillance_sell ?? 0)}" />
            </label>
            <label class="crm-pr-field">Phí dấu IAF (VND)
              <input name="iaf_fee_vnd" type="number" min="0" step="1000" value="${esc(it.iaf_fee_vnd ?? 0)}" />
            </label>
            <label class="crm-pr-field">Chiết khấu tối đa (%)
              <input name="max_discount_pct" type="number" min="0" max="100" step="0.5" value="${esc(it.max_discount_pct ?? 10)}" />
            </label>
            <label class="crm-pr-field">VAT (%)
              <input name="vat_rate_percent" type="number" min="0" max="100" step="0.5" value="${esc(it.vat_rate_percent ?? 5)}" />
            </label>
            <label class="crm-pr-field">Thời gian thực hiện (ngày)
              <input name="lead_time_days" type="number" min="0" value="${esc(it.lead_time_days ?? 7)}" />
            </label>
            <label class="crm-pr-field">Chỉ tiêu thử (nếu TESTING)
              <input name="test_parameter" type="text" value="${esc(meta.test_parameter || "")}" />
            </label>
            <label class="crm-pr-field">Gói tư vấn / Hình thức ĐT
              <input name="consulting_package" type="text" value="${esc(meta.consulting_package || meta.delivery_mode || "")}" placeholder="SINGLE_MS / IMS / IN_HOUSE" />
            </label>
            <label class="crm-pr-field" style="grid-column:1 / -1;">Ghi chú tiếng Việt
              <textarea name="notes_vi" rows="2">${esc(it.notes_vi || "")}</textarea>
            </label>
            <div class="crm-pr-pill-row" style="grid-column:1 / -1;justify-content:flex-end;">
              <button type="button" class="btn btn-secondary btn-sm" data-pr-action="close-catalog-modal">Hủy</button>
              <button type="submit" class="btn btn-primary btn-sm">Lưu mục giá</button>
            </div>
          </form>
        </div>
      </div>
    `;
  }

  function render() {
    if (!state.panelEl) return;
    const { isAdmin, allowed } = getAccess();
    if (!allowed || state.lockedReason) {
      renderLockedCard(state.lockedReason);
      return;
    }

    let bodyHtml = "";
    if (state.subTab === "catalog") bodyHtml = renderCatalogSection(isAdmin);
    else if (state.subTab === "calculator") bodyHtml = renderCalculatorSection(isAdmin);
    else if (state.subTab === "compare") bodyHtml = renderCompareSection(isAdmin);
    else bodyHtml = renderQuotesSection(isAdmin);

    state.panelEl.innerHTML = `
      ${renderHeaderBar(isAdmin)}
      ${bodyHtml}
      ${renderQuoteModal(isAdmin)}
      ${isAdmin ? renderCatalogModal() : ""}
    `;
    bindEvents();
  }

  function readCalcPayload() {
    const num = (id, def = 0) => {
      const val = Number(document.getElementById(id)?.value);
      return Number.isFinite(val) ? val : def;
    };
    const str = (id) => String(document.getElementById(id)?.value || "").trim();
    const base = {
      org_code: str("prCalcOrgCode"),
      service_code: str("prCalcSvcCode"),
      discount_pct: num("prCalcDiscount", 0),
    };
    if (state.calcActivity === "TESTING") {
      const expRaw = document.getElementById("prCalcExpressPct")?.value;
      return {
        endpoint: "/api/v1/pricing/calculate/testing",
        payload: {
          ...base,
          test_parameter: str("prCalcTestParam"),
          test_method: str("prCalcTestMethod"),
          sample_matrix: str("prCalcSampleMatrix"),
          standard_code: str("prCalcStdCode"),
          sample_count: Math.max(1, Math.round(num("prCalcSampleCount", 1))),
          is_express: Boolean(document.getElementById("prCalcIsExpress")?.checked),
          express_surcharge_pct: expRaw !== "" && expRaw !== undefined ? Number(expRaw) : null,
        },
      };
    }
    if (state.calcActivity === "CERTIFICATION") {
      const basis = str("prCalcScaleBasis") || "EMPLOYEES_AND_DEPTS";
      return {
        endpoint: "/api/v1/pricing/calculate/certification",
        payload: {
          ...base,
          scale_basis: basis,
          employee_count: Math.max(0, Math.round(num("prCalcEmpCount", 30))),
          department_count: Math.max(0, Math.round(num("prCalcDeptCount", 4))),
          farming_area_ha: basis === "FARMING_AREA_HA" ? num("prCalcAreaHa", 10) : null,
          scale_tier: str("prCalcTierOverride"),
          accreditation_mark: str("prCalcMark") || "IAF",
          include_surveillance_2_years: Boolean(document.getElementById("prCalcSurv2y")?.checked),
          include_recertification: Boolean(document.getElementById("prCalcRecert")?.checked),
        },
      };
    }
    if (state.calcActivity === "TRAINING") {
      return {
        endpoint: "/api/v1/pricing/calculate/training",
        payload: {
          ...base,
          delivery_mode: str("prCalcDeliveryMode") || "IN_HOUSE",
          billing_unit: str("prCalcBillingUnit") || "DAY",
          training_days: Math.max(1, Math.round(num("prCalcTrainDays", 2))),
          trainee_count: Math.max(1, Math.round(num("prCalcTrainees", 20))),
        },
      };
    }
    const cBasis = str("prCalcScaleBasis") || "EMPLOYEES_AND_DEPTS";
    const empOrHa = num("prCalcEmpCount", 30);
    return {
      endpoint: "/api/v1/pricing/calculate/consulting",
      payload: {
        ...base,
        consulting_package: str("prCalcConsPkg") || "SINGLE_MS",
        scale_basis: cBasis,
        employee_count: cBasis === "EMPLOYEES_AND_DEPTS" ? Math.max(0, Math.round(empOrHa)) : 30,
        department_count: Math.max(0, Math.round(num("prCalcDeptCount", 4))),
        farming_area_ha: cBasis === "FARMING_AREA_HA" ? empOrHa : null,
      },
    };
  }

  async function runCalculation() {
    state.calcLoading = true;
    render();
    try {
      const { endpoint, payload } = readCalcPayload();
      state.calcResult = await ui().api(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    } catch (err) {
      if (isForbiddenError(err)) state.lockedReason = err?.message || "";
      ui().toast(`Lỗi tính giá: ${err?.message || err}`, "error");
    } finally {
      state.calcLoading = false;
      render();
    }
  }

  async function runCompare({ persistQuote = false, exportMd = false } = {}) {
    if (!state.compareOrgCodes.length) {
      ui().toast("Vui lòng chọn ít nhất 1 tổ chức để so sánh.", "warn");
      return;
    }
    state.compareLoading = true;
    render();
    try {
      const payload = {
        title_vi: state.compareTitle || "Báo giá so sánh đa tổ chức",
        org_codes: state.compareOrgCodes.slice(0, 4),
        lines: state.compareLines,
        display_currency: state.compareCurrency || "BOTH",
        requested_discount_pct: Number(state.compareDiscount || 0),
        persist_quote: Boolean(persistQuote),
      };
      if (exportMd) {
        const expRes = await ui().api("/api/v1/pricing/export?format=markdown", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ ...payload, format: "markdown" }),
        });
        state.compareResult = expRes?.comparison || null;
        state.compareMarkdown = expRes?.markdown || "";
        ui().toast("Đã xuất bảng so sánh Markdown.", "success");
      } else {
        const cmpRes = await ui().api("/api/v1/pricing/compare", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        state.compareResult = cmpRes;
        state.compareMarkdown = "";
        if (cmpRes?.fx_rate) updateFxKpi(cmpRes.fx_rate);
        if (persistQuote && cmpRes?.quote_code) {
          ui().toast(`Đã lưu báo giá ${cmpRes.quote_code}.`, "success");
          fetchQuotes();
        }
      }
    } catch (err) {
      if (isForbiddenError(err)) state.lockedReason = err?.message || "";
      ui().toast(`Lỗi so sánh giá: ${err?.message || err}`, "error");
    } finally {
      state.compareLoading = false;
      render();
    }
  }

  function bindEvents() {
    const root = state.panelEl;
    if (!root) return;

    root.querySelectorAll("[data-pr-subtab]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.subTab = btn.dataset.prSubtab || "catalog";
        if (state.subTab === "quotes" && !state.quotes.length) fetchQuotes();
        else render();
      });
    });

    root.querySelectorAll("[data-pr-filter-org]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const code = btn.dataset.prFilterOrg;
        if (!code) return;
        const idx = state.catalogFilters.org_codes.indexOf(code);
        if (idx >= 0) state.catalogFilters.org_codes.splice(idx, 1);
        else state.catalogFilters.org_codes.push(code);
        fetchCatalog();
      });
    });

    root.querySelectorAll("[data-pr-calc-act]").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.calcActivity = btn.dataset.prCalcAct || "TESTING";
        state.calcResult = null;
        render();
      });
    });

    root.querySelectorAll("[data-pr-calc-item]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.dataset.prCalcItem;
        const item = state.catalogItems.find((x) => x.catalog_item_id === id);
        if (!item) return;
        state.calcActivity = item.activity_type;
        state.subTab = "calculator";
        state.calcResult = null;
        render();
        const orgEl = document.getElementById("prCalcOrgCode");
        const svcEl = document.getElementById("prCalcSvcCode");
        if (orgEl) orgEl.value = item.org_code;
        if (svcEl) svcEl.value = item.service_code;
      });
    });

    root.querySelectorAll("[data-pr-edit-item]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const id = btn.dataset.prEditItem;
        const item = state.catalogItems.find((x) => x.catalog_item_id === id);
        if (item) {
          state.catalogModalItem = { ...item };
          render();
        }
      });
    });

    root.querySelectorAll("[data-pr-del-item]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.prDelItem;
        if (!id || !window.confirm(`Xóa hạng mục bảng giá ${id}?`)) return;
        try {
          await ui().api(`/api/v1/pricing/catalog/${encodeURIComponent(id)}`, { method: "DELETE" });
          ui().toast("Đã xóa hạng mục bảng giá.", "success");
          await fetchCatalog();
        } catch (err) {
          ui().toast(`Lỗi xóa mục giá: ${err?.message || err}`, "error");
        }
      });
    });

    root.querySelectorAll("[data-pr-cmp-org]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const code = btn.dataset.prCmpOrg;
        if (!code) return;
        const idx = state.compareOrgCodes.indexOf(code);
        if (idx >= 0) {
          state.compareOrgCodes.splice(idx, 1);
        } else if (state.compareOrgCodes.length >= 4) {
          ui().toast("Tối đa so sánh 4 tổ chức cùng lúc.", "warn");
          return;
        } else {
          state.compareOrgCodes.push(code);
        }
        render();
      });
    });

    root.querySelectorAll("[data-pr-line-field]").forEach((el) => {
      el.addEventListener("change", () => {
        const idx = Number(el.dataset.lineIdx);
        const field = el.dataset.prLineField;
        if (!Number.isInteger(idx) || !state.compareLines[idx] || !field) return;
        let val = el.value;
        if (["sample_count", "employee_count", "department_count", "training_days", "trainee_count"].includes(field)) {
          val = Math.max(0, Number(val || 0));
        } else if (["is_express", "include_surveillance_2_years"].includes(field)) {
          val = val === "true";
        }
        state.compareLines[idx][field] = val;
        if (field === "activity_type" || field === "billing_unit") render();
      });
    });

    root.querySelectorAll("[data-pr-rm-line]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number(btn.dataset.prRmLine);
        if (state.compareLines.length > 1 && Number.isInteger(idx)) {
          state.compareLines.splice(idx, 1);
          render();
        }
      });
    });

    root.querySelectorAll("[data-pr-view-quote]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const qid = btn.dataset.prViewQuote;
        if (!qid) return;
        try {
          state.activeQuoteModal = await ui().api(`/api/v1/pricing/quotes/${encodeURIComponent(qid)}`);
          render();
        } catch (err) {
          ui().toast(`Lỗi xem chi tiết báo giá: ${err?.message || err}`, "error");
        }
      });
    });

    const cmpTitle = document.getElementById("prCmpTitle");
    if (cmpTitle) cmpTitle.addEventListener("input", () => { state.compareTitle = cmpTitle.value; });
    const catSearch = document.getElementById("prCatQueryInput");
    if (catSearch) {
      catSearch.addEventListener("keydown", (ev) => {
        if (ev.key === "Enter") {
          ev.preventDefault();
          handleAction("apply-catalog-filter");
        }
      });
    }
    const cmpCurr = document.getElementById("prCmpCurrency");
    if (cmpCurr) cmpCurr.addEventListener("change", () => { state.compareCurrency = cmpCurr.value; });
    const cmpDisc = document.getElementById("prCmpDiscount");
    if (cmpDisc) cmpDisc.addEventListener("input", () => { state.compareDiscount = Number(cmpDisc.value || 0); });

    const calcForm = document.getElementById("prCalculatorForm");
    if (calcForm) {
      calcForm.addEventListener("submit", (ev) => {
        ev.preventDefault();
        runCalculation();
      });
    }

    const upsertForm = document.getElementById("prCatalogUpsertForm");
    if (upsertForm) {
      upsertForm.addEventListener("submit", async (ev) => {
        ev.preventDefault();
        const fd = new FormData(upsertForm);
        const raw = Object.fromEntries(fd.entries());
        const payload = {
          org_code: String(raw.org_code || "").trim(),
          activity_type: String(raw.activity_type || "CERTIFICATION"),
          service_code: String(raw.service_code || "").trim(),
          service_name_vi: String(raw.service_name_vi || "").trim(),
          scale_tier: String(raw.scale_tier || "ALL"),
          unit_label: String(raw.unit_label || "Gói").trim(),
          cost_price: Number(raw.cost_price || 0),
          sell_price: Number(raw.sell_price || 0),
          annual_surveillance_cost: Number(raw.annual_surveillance_cost || 0),
          annual_surveillance_sell: Number(raw.annual_surveillance_sell || 0),
          iaf_fee_vnd: Number(raw.iaf_fee_vnd || 0),
          max_discount_pct: Number(raw.max_discount_pct || 10),
          vat_rate_percent: Number(raw.vat_rate_percent || 5),
          lead_time_days: Math.max(0, Math.round(Number(raw.lead_time_days || 0))),
          notes_vi: String(raw.notes_vi || "").trim(),
          test_parameter: String(raw.test_parameter || "").trim() || null,
          consulting_package: String(raw.consulting_package || "").trim() || null,
        };
        try {
          await ui().api("/api/v1/pricing/catalog", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          state.catalogModalItem = null;
          ui().toast("Đã lưu hạng mục bảng giá.", "success");
          await fetchCatalog();
        } catch (err) {
          ui().toast(`Lỗi lưu mục giá: ${err?.message || err}`, "error");
        }
      });
    }

    root.querySelectorAll("[data-pr-action]").forEach((btn) => {
      btn.addEventListener("click", () => handleAction(btn.dataset.prAction));
    });
  }

  function handleAction(action) {
    if (action === "refresh-all") {
      fetchCatalog();
      if (state.subTab === "quotes") fetchQuotes();
    } else if (action === "apply-catalog-filter") {
      state.catalogFilters.activity_type = document.getElementById("prCatActFilter")?.value || "";
      state.catalogFilters.scale_tier = document.getElementById("prCatTierFilter")?.value || "";
      state.catalogFilters.q = (document.getElementById("prCatQueryInput")?.value || "").trim();
      fetchCatalog();
    } else if (action === "clear-org-filter") {
      state.catalogFilters.org_codes = [];
      fetchCatalog();
    } else if (action === "open-catalog-modal") {
      state.catalogModalItem = {
        activity_type: state.catalogFilters.activity_type || "CERTIFICATION",
        scale_tier: "ALL",
        unit_label: "Gói",
        vat_rate_percent: 5,
        max_discount_pct: 10,
        lead_time_days: 7,
      };
      render();
    } else if (action === "close-catalog-modal") {
      state.catalogModalItem = null;
      render();
    } else if (action === "close-quote-modal") {
      state.activeQuoteModal = null;
      render();
    } else if (action === "add-cmp-line") {
      state.compareLines.push({
        activity_type: "TESTING",
        service_code: "",
        test_parameter: "",
        sample_count: 1,
        is_express: false,
        employee_count: 50,
        department_count: 5,
        accreditation_mark: "IAF",
        include_surveillance_2_years: true,
        delivery_mode: "IN_HOUSE",
        billing_unit: "DAY",
        training_days: 2,
        trainee_count: 20,
        consulting_package: "SINGLE_MS",
      });
      render();
    } else if (action === "run-compare") {
      runCompare({ persistQuote: false, exportMd: false });
    } else if (action === "save-quote") {
      runCompare({ persistQuote: true, exportMd: false });
    } else if (action === "export-md") {
      runCompare({ persistQuote: false, exportMd: true });
    } else if (action === "reload-quotes") {
      fetchQuotes();
    } else if (action === "copy-md") {
      if (state.compareMarkdown && navigator.clipboard) {
        navigator.clipboard.writeText(state.compareMarkdown).then(() => ui().toast("Đã sao chép Markdown.", "success"));
      }
    } else if (action === "download-md") {
      if (!state.compareMarkdown) return;
      const blob = new Blob([state.compareMarkdown], { type: "text/markdown;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "so_sanh_bao_gia_da_to_chuc.md";
      document.body.appendChild(a);
      a.click();
      a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
    }
  }

  function init(panelEl) {
    state.panelEl = panelEl;
    ensureScopedStyles();
    render();
  }

  async function load(opts = {}) {
    if (opts.query !== undefined) {
      state.catalogFilters.q = String(opts.query || "").trim();
      state.subTab = "catalog";
    }
    await fetchCatalog();
  }

  async function onSearch(q) {
    state.catalogFilters.q = String(q || "").trim();
    state.subTab = "catalog";
    await fetchCatalog();
  }

  function onPrincipalChange() {
    state.lockedReason = "";
    state.catalogItems = [];
    state.calcResult = null;
    state.compareResult = null;
    state.quotes = [];
    if (state.panelEl) {
      render();
    }
  }

  if (window.ISOCrmUI && typeof window.ISOCrmUI.registerView === "function") {
    window.ISOCrmUI.registerView("pricing", { init, load, onSearch, onPrincipalChange });
  }
})();
