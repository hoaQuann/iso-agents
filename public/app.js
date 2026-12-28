/* ISO Agent Platform — Vercel SPA Controller với Trí Nhớ Hội Thoại Bền Vững */

const MGMT_OPTIONS = [
  "ISO 9001:2015",
  "ISO 9001:2026",
  "ISO 14001:2015",
  "ISO 14001:2026",
  "ISO 45001:2018",
  "ISO 22000:2018",
  "HACCP (TCVN 5603:2023)",
  "ISO 13485:2017",
  "ISO/IEC 17025:2017",
  "ISO/IEC 27001:2022",
  "ISO 50001:2018",
  "SA 8000:2026",
  "VietGAP (TCVN 11892-1:2026)",
];

const DEFAULT_MGMT_CHECKED = new Set(["ISO 9001:2015", "ISO 14001:2015"]);

const PROD_TOOL_OPTIONS = ["5S", "Kaizen", "Lean", "KPI", "MFCA", "TPM", "Six Sigma", "7 QC Tools"];

const state = {
  activeSessionId: null,
  activeTaskId: null,
  activePlan: null,
  operationalForms: [],
  storageMode: "local_sqlite",
  storageLabel: "SQLite cục bộ (data/iso_agent.db)",
  selectedChatBuckets: new Set(),
  chatDepth: "standard",
  uploadedOrgTree: null,
  uploadedOrgPdfPath: null,
  uploadedFlowchart: null,
  uploadedFlowchartPath: null,
};

function isAllowedQueryBackendUrl(rawUrl) {
  const clean = String(rawUrl || "").trim().replace(/\/+$/, "");
  if (!clean) return true;
  try {
    const parsed = new URL(clean, window.location.origin);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
    if (parsed.username || parsed.password || parsed.search || parsed.hash) return false;
    if (parsed.origin === window.location.origin) return true;
    const host = (parsed.hostname || "").toLowerCase();
    return parsed.protocol === "http:" && (host === "localhost" || host === "127.0.0.1");
  } catch (_) {
    return false;
  }
}

function isSafeHttpBackendUrl(rawUrl) {
  const clean = String(rawUrl || "").trim().replace(/\/+$/, "");
  if (!clean) return true;
  try {
    const parsed = new URL(clean);
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") return false;
    if (parsed.username || parsed.password || parsed.search || parsed.hash) return false;
    return true;
  } catch (_) {
    return false;
  }
}

function getApiBase() {
  const paramUrl = new URLSearchParams(window.location.search).get("backend");
  if (paramUrl !== null) {
    const cleanParam = paramUrl.trim().replace(/\/+$/, "");
    if (isAllowedQueryBackendUrl(cleanParam)) {
      if (cleanParam) {
        const normalized = new URL(cleanParam, window.location.origin).href.replace(/\/+$/, "");
        localStorage.setItem("iso_backend_url", normalized);
        return normalized;
      }
      localStorage.removeItem("iso_backend_url");
      return "";
    }
    console.warn("Bỏ qua tham số ?backend= ngoài origin cho phép (chỉ chấp nhận cùng origin hoặc http://localhost|127.0.0.1).");
  }
  const saved = (localStorage.getItem("iso_backend_url") || "").trim().replace(/\/+$/, "");
  if (saved && isSafeHttpBackendUrl(saved)) return saved;
  const cfg = (window.ISO_AGENT_CONFIG && window.ISO_AGENT_CONFIG.API_BASE_URL) || "";
  const cleanCfg = String(cfg).trim().replace(/\/+$/, "");
  return cleanCfg && isSafeHttpBackendUrl(cleanCfg) ? cleanCfg : "";
}

function getAccessPassword() {
  return sessionStorage.getItem("iso_access_pw") || "";
}

function getAuthToken() {
  return sessionStorage.getItem("iso_auth_token") || "";
}

function applyAuthHeaders(headers) {
  const tok = getAuthToken();
  if (tok && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${tok}`);
    return;
  }
  const pw = getAccessPassword();
  if (pw && !headers.has("X-Access-Password")) {
    headers.set("X-Access-Password", pw);
  }
}

let _loginWaiters = [];
let _currentPrincipal = null;
let _activateTabHandler = null;
let _crmInitialAutoLandDone = false;
let _userManuallySelectedTab = false;

const _CRM_VIEW_IDS = Object.freeze({
  accounts: "crmViewAccounts",
  capabilities: "crmViewCapabilities",
  pricing: "crmViewPricing",
  knowledge: "crmViewKnowledge",
  analytics: "crmViewAnalytics",
});

const _crmUiState = {
  activeView: "accounts",
  views: new Map(),
  loadingViews: new Set(),
};

function _getPrincipalAccess(user = _currentPrincipal) {
  const isAdmin = !user || user.role === "admin" || user.is_admin === true;
  const perms = (user && user.permissions) || {};
  const canSales = isAdmin || perms.can_use_sales !== false;
  const canDelivery = isAdmin || perms.can_use_delivery !== false;
  const canCrm = isAdmin || canSales || canDelivery;
  const canPricing = isAdmin || (canSales && perms.can_view_pricing_catalog !== false);
  return { isAdmin, perms, canSales, canDelivery, canCrm, canPricing };
}

function _safeUrl(raw) {
  const s = String(raw || "").trim();
  if (!s || s.startsWith("//")) return "";
  try {
    const u = new URL(s, window.location.origin);
    if (u.protocol === "http:" || u.protocol === "https:") {
      return s.startsWith("/") ? s : u.href;
    }
  } catch (_) {}
  return "";
}

function _fmtVnd(n) {
  if (n === null || n === undefined || n === "" || Number.isNaN(Number(n))) return "0 đ";
  const num = Math.round(Number(n));
  const neg = num < 0;
  const formatted = Math.abs(num).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".");
  return `${neg ? "-" : ""}${formatted} đ`;
}

function _fmtUsd(n) {
  if (n === null || n === undefined || n === "" || Number.isNaN(Number(n))) return "$0.00";
  const num = Number(n);
  const neg = num < 0;
  const formatted = Math.abs(num).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return `${neg ? "-" : ""}$${formatted}`;
}

function _fmtDate(iso) {
  if (iso === null || iso === undefined || iso === "") return "—";
  const raw = String(iso).trim();
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  const dd = String(d.getDate()).padStart(2, "0");
  const mm = String(d.getMonth() + 1).padStart(2, "0");
  const yyyy = d.getFullYear();
  return `${dd}/${mm}/${yyyy}`;
}

function _fmtBytes(n) {
  const num = Number(n);
  if (!Number.isFinite(num) || num <= 0) return "0 B";
  const units = ["B", "KB", "MB", "GB", "TB"];
  const idx = Math.min(Math.floor(Math.log(num) / Math.log(1024)), units.length - 1);
  const val = num / Math.pow(1024, idx);
  return `${idx === 0 ? Math.round(val) : val.toFixed(1)} ${units[idx]}`;
}

function _showCrmToast(message, type = "info") {
  const container = document.getElementById("crmToastContainer");
  if (!container) return;
  const safeType = ["info", "success", "warn", "error"].includes(type) ? type : "info";
  while (container.children.length >= 5) {
    container.firstElementChild?.remove();
  }
  const el = document.createElement("div");
  el.className = `crm-toast crm-toast-${safeType}`;
  el.setAttribute("role", "status");
  el.innerHTML = `
    <span>${escapeHtml(String(message ?? ""))}</span>
    <button type="button" class="crm-toast-close" aria-label="Đóng thông báo">×</button>
  `;
  const remove = () => {
    if (el.parentNode) el.remove();
  };
  el.querySelector(".crm-toast-close")?.addEventListener("click", remove);
  container.appendChild(el);
  setTimeout(remove, 4200);
}

function _setCrmKpi(key, value, subtext) {
  const card = document.querySelector(`#crmKpiStrip [data-kpi="${key}"]`);
  if (card) {
    const valEl = card.querySelector(".crm-kpi-value");
    const subEl = card.querySelector(".crm-kpi-sub");
    if (valEl) valEl.textContent = value !== undefined && value !== null && value !== "" ? String(value) : "—";
    if (subEl && subtext !== undefined) subEl.textContent = String(subtext);
  }
  const badgeMap = {
    accounts: "crmNavBadgeAccounts",
    expiring: "crmNavBadgeExpiring",
    knowledge: "crmNavBadgeKnowledge",
  };
  const badgeId = badgeMap[key];
  if (badgeId && value !== undefined && value !== null && value !== "") {
    const badgeEl = document.getElementById(badgeId);
    if (badgeEl) {
      badgeEl.textContent = String(value);
      if (key === "expiring") {
        const num = Number(String(value).replace(/[^\d.-]/g, ""));
        badgeEl.classList.toggle("is-warn", Number.isFinite(num) && num > 0);
      }
    }
  }
}

function _syncCrmNavChrome(viewName) {
  document.querySelectorAll("#crmSubNav [data-crm-view]").forEach((btn) => {
    const active = btn.dataset.crmView === viewName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-pressed", String(active));
  });
  document.querySelectorAll(".sidebar-crm-nav [data-crm-nav]").forEach((btn) => {
    const active = btn.dataset.crmNav === viewName;
    btn.classList.toggle("active", active);
    btn.setAttribute("aria-current", active ? "page" : "false");
  });
  Object.entries(_CRM_VIEW_IDS).forEach(([k, id]) => {
    const panel = document.getElementById(id);
    if (!panel) return;
    const active = k === viewName;
    panel.classList.toggle("active", active);
    panel.classList.toggle("hidden", !active);
  });
}

function _renderLockedPricingPanel() {
  const panel = document.getElementById(_CRM_VIEW_IDS.pricing);
  if (!panel) return;
  panel.innerHTML = `
    <div class="crm-locked-card">
      <h4>Bảng giá 4 Hoạt động bị khóa theo phân quyền</h4>
      <p>Tài khoản hiện tại chưa được cấp quyền <code>can_view_pricing_catalog</code>. Vui lòng liên hệ Quản trị viên (Admin) nếu cần mở quyền xem danh mục giá đa tổ chức.</p>
    </div>
  `;
}

function _openTopTab(tabName, opts = {}) {
  const btn = document.querySelector(`.tab-btn[data-tab="${tabName}"]`);
  if (!btn || btn.classList.contains("hidden")) return false;
  if (typeof _activateTabHandler === "function") {
    _activateTabHandler(btn, Boolean(opts.moveFocus), {
      autoLand: Boolean(opts.autoLand),
      skipCrmAutoLoad: Boolean(opts.skipCrmAutoLoad),
    });
  } else {
    btn.click();
  }
  return true;
}

async function _runCrmViewLifecycle(viewName, opts = {}) {
  const panelId = _CRM_VIEW_IDS[viewName];
  const panelEl = panelId ? document.getElementById(panelId) : null;
  if (!panelEl) return;
  const { canPricing } = _getPrincipalAccess();
  if (viewName === "pricing" && !canPricing) {
    _renderLockedPricingPanel();
    return;
  }
  const entry = _crmUiState.views.get(viewName);
  if (!entry) {
    if (!panelEl.children.length) {
      panelEl.innerHTML = `
        <div class="crm-empty-state">
          <h4>Đang khởi tạo phân hệ CRM...</h4>
          <p>Dữ liệu phân hệ <strong>${escapeHtml(viewName)}</strong> sẽ hiển thị ngay sau khi mô-đun hoàn tất nạp.</p>
        </div>
      `;
    }
    return;
  }
  if (_crmUiState.loadingViews.has(viewName) && !opts.force) return;
  _crmUiState.loadingViews.add(viewName);
  try {
    if (!entry._initialized && typeof entry.init === "function") {
      entry._initialized = true;
      await entry.init(panelEl, opts);
    }
    if (!opts.skipLoad && typeof entry.load === "function") {
      await entry.load(opts);
    }
  } catch (err) {
    _showCrmToast(`Lỗi tải phân hệ ${viewName}: ${err?.message || err}`, "error");
  } finally {
    _crmUiState.loadingViews.delete(viewName);
  }
}

async function _openCrmView(viewName, opts = {}) {
  const targetView = _CRM_VIEW_IDS[viewName] ? viewName : "accounts";
  const { canCrm, canPricing } = _getPrincipalAccess();
  if (!canCrm) return false;

  if (targetView === "pricing" && !canPricing) {
    _showCrmToast("Tài khoản chưa có quyền xem Bảng giá 4 Hoạt động.", "warn");
    if (!opts.allowLockedPreview) {
      if (_crmUiState.activeView === "pricing") {
        _crmUiState.activeView = "accounts";
      }
      _syncCrmNavChrome(_crmUiState.activeView);
      return false;
    }
  }

  _crmUiState.activeView = targetView;
  _syncCrmNavChrome(targetView);

  if (!opts.stayOnTab) {
    const activeTopTab = document.querySelector(".tab-btn.active")?.dataset?.tab;
    if (activeTopTab !== "crm") {
      _openTopTab("crm", { skipCrmAutoLoad: true, autoLand: Boolean(opts.autoLand) });
    }
  }

  await _runCrmViewLifecycle(targetView, opts);
  return true;
}

function _registerCrmView(viewName, handlers = {}) {
  if (!_CRM_VIEW_IDS[viewName]) {
    console.warn(`[ISOCrmUI] Unknown CRM view: ${viewName}`);
    return;
  }
  const entry = {
    init: typeof handlers.init === "function" ? handlers.init : null,
    load: typeof handlers.load === "function" ? handlers.load : null,
    onSearch: typeof handlers.onSearch === "function" ? handlers.onSearch : null,
    onPrincipalChange: typeof handlers.onPrincipalChange === "function" ? handlers.onPrincipalChange : null,
    _initialized: false,
  };
  _crmUiState.views.set(viewName, entry);

  const isCrmTabActive = document.getElementById("tab-crm")?.classList.contains("active");
  if (isCrmTabActive && _crmUiState.activeView === viewName) {
    Promise.resolve().then(() => _runCrmViewLifecycle(viewName));
  }
}

function _openAccountInBuilder(account = {}) {
  const name = account.company_name || account.company_full_name || account.short_name || "";
  const tax = account.tax_code || "";
  const hq = account.hq_address || account.address || "";
  const factories = Array.isArray(account.factory_addresses)
    ? account.factory_addresses.join("; ")
    : (account.factory_address || "");
  const scope = account.assessment_scope || account.scope || account.scope_vi || account.business_scope || "";
  const certScope = account.certification_scope || "";

  if (name) {
    const el = document.getElementById("fCompanyName");
    if (el) el.value = name;
  }
  if (tax) {
    const el = document.getElementById("fTaxCode");
    if (el) el.value = tax;
  }
  if (hq) {
    const el = document.getElementById("fHqAddr");
    if (el) el.value = hq;
  }
  if (factories) {
    const el = document.getElementById("fFactoryAddr");
    if (el) el.value = factories;
  }
  if (scope) {
    const el = document.getElementById("fScopeAssess");
    if (el) el.value = scope;
  }
  if (certScope) {
    const el = document.getElementById("fScopeCert");
    if (el) el.value = certScope;
  }

  if (!_openTopTab("builder")) {
    _showCrmToast("Tài khoản không có quyền mở Tab Tư vấn, đào tạo.", "warn");
    return false;
  }
  _showCrmToast(`Đã chuyển hồ sơ${name ? ` "${name}"` : ""} sang Tab 2 (Tư vấn, đào tạo).`, "success");
  return true;
}

function _openAccountInSales(account = {}) {
  if (!_openTopTab("sales")) {
    _showCrmToast("Tài khoản không có quyền mở Tab Sales.", "warn");
    return false;
  }
  const name = account.company_name || account.company_full_name || "";
  const tax = account.tax_code || "";
  const fillSalesInputs = () => {
    const nameEl = document.getElementById("sCompanyName");
    const taxEl = document.getElementById("sTaxCode");
    if (nameEl && name) nameEl.value = name;
    if (taxEl && tax) taxEl.value = tax;
  };
  fillSalesInputs();
  setTimeout(fillSalesInputs, 120);
  window.dispatchEvent(new CustomEvent("iso-crm-open-sales", { detail: account }));
  _showCrmToast(`Đã chuyển${name ? ` "${name}"` : " doanh nghiệp"} sang Tab 5 (Sales).`, "success");
  return true;
}

function _openAccountInChat(account = {}) {
  if (!_openTopTab("chat")) return false;
  const name = account.company_name || account.company_full_name || "";
  const tax = account.tax_code || "";
  const chatInput = document.getElementById("chatInput");
  if (chatInput) {
    if (!chatInput.value.trim() && name) {
      chatInput.value = `Tư vấn tiêu chuẩn ISO & năng lực triển khai cho ${name}${tax ? ` (MST: ${tax})` : ""}: `;
    }
    chatInput.focus();
  }
  _showCrmToast(`Đã mở Chatbot AI${name ? ` cho "${name}"` : ""}.`, "info");
  return true;
}

window.ISOCrmUI = {
  api: (...args) => api(...args),
  apiUrl: (...args) => apiUrl(...args),
  applyAuthHeaders: (...args) => applyAuthHeaders(...args),
  downloadFile: (...args) => downloadProtectedFile(...args),
  esc: (...args) => escapeHtml(...args),
  safeUrl: _safeUrl,
  fmtVnd: _fmtVnd,
  fmtUsd: _fmtUsd,
  fmtDate: _fmtDate,
  fmtBytes: _fmtBytes,
  getPrincipal: () => _currentPrincipal,
  toast: _showCrmToast,
  setKpi: _setCrmKpi,
  openTab: _openTopTab,
  openCrmView: _openCrmView,
  registerView: _registerCrmView,
  openAccountInBuilder: _openAccountInBuilder,
  openAccountInSales: _openAccountInSales,
  openAccountInChat: _openAccountInChat,
  _onPrincipalChange(user) {
    const { canCrm, canPricing } = _getPrincipalAccess(user);
    const pricingSubBtn = document.querySelector('#crmSubNav [data-crm-view="pricing"]');
    const pricingSideBtn = document.querySelector('.sidebar-crm-nav [data-crm-nav="pricing"]');
    [pricingSubBtn, pricingSideBtn].forEach((btn) => {
      if (!btn) return;
      btn.classList.toggle("hidden", !canPricing);
      btn.classList.toggle("locked", !canPricing);
      btn.disabled = !canPricing;
    });
    if (!canPricing) {
      _renderLockedPricingPanel();
      if (_crmUiState.activeView === "pricing" && canCrm) {
        _crmUiState.activeView = "accounts";
        _syncCrmNavChrome("accounts");
      }
    }
    _crmUiState.views.forEach((entry) => {
      if (typeof entry.onPrincipalChange === "function") {
        try {
          entry.onPrincipalChange(user);
        } catch (err) {
          console.warn("[ISOCrmUI] onPrincipalChange error:", err);
        }
      }
    });
  },
  _onTabActivated(tabName) {
    if (tabName === "crm") {
      _syncCrmNavChrome(_crmUiState.activeView);
      _runCrmViewLifecycle(_crmUiState.activeView);
    }
  },
};

function openLoginModal(message = "") {
  const modal = document.getElementById("loginModal");
  const errEl = document.getElementById("loginErrorText");
  if (errEl) errEl.textContent = message || "";
  if (modal) modal.classList.remove("hidden");
  document.getElementById("loginUsername")?.focus();
  return new Promise((resolve) => {
    _loginWaiters.push(resolve);
  });
}

function resolveLoginWaiters(ok) {
  const pending = _loginWaiters.splice(0);
  pending.forEach((fn) => fn(ok));
}

function applyPrincipalUi(user) {
  _currentPrincipal = user || null;
  const { isAdmin, canSales, canDelivery, canCrm } = _getPrincipalAccess(user);
  document.getElementById("tabBtnCrm")?.classList.toggle("hidden", !canCrm);
  document.getElementById("tab-crm")?.classList.toggle("hidden", !canCrm);
  document.querySelector(".sidebar-crm-nav")?.classList.toggle("hidden", !canCrm);
  document.querySelector(".sidebar-crm-search")?.classList.toggle("hidden", !canCrm);
  document.getElementById("tabBtnKnowledge")?.classList.toggle("hidden", !isAdmin);
  document.getElementById("tab-knowledge")?.classList.toggle("hidden", !isAdmin);
  document.getElementById("tabBtnSkills")?.classList.toggle("hidden", !isAdmin);
  document.getElementById("tab-skills")?.classList.toggle("hidden", !isAdmin);
  document.getElementById("tabBtnSales")?.classList.toggle("hidden", !canSales);
  document.getElementById("tab-sales")?.classList.toggle("hidden", !canSales);
  document.getElementById("tabBtnBuilder")?.classList.toggle("hidden", !canDelivery);
  document.getElementById("tab-builder")?.classList.toggle("hidden", !canDelivery);
  if (!isAdmin) {
    document.getElementById("stagingAlertBanner")?.classList.add("hidden");
  }
  document.querySelector(".backend-config-box")?.classList.toggle("hidden", !isAdmin);

  const userBox = document.getElementById("currentUserBox");
  const userLbl = document.getElementById("currentUserLabel");
  const crmPill = document.getElementById("crmPrincipalPill");
  if (crmPill) {
    crmPill.textContent = user
      ? `${user.display_name || user.username || "User"} • ${isAdmin ? "Admin" : "Member"}`
      : "CRM Workspace";
  }
  if (userBox && userLbl) {
    if (user && (getAuthToken() || getAccessPassword())) {
      const roleTag = isAdmin ? "Admin" : "Member";
      const orgCode = String(user.organization_code || "").trim().toUpperCase();
      userLbl.textContent = orgCode
        ? `${user.display_name || user.username} (${roleTag} • ${orgCode})`
        : `${user.display_name || user.username} (${roleTag})`;
      userBox.classList.remove("hidden");
      const canSelfChangePw = Boolean(user.user_id && user.user_id !== "admin");
      document.getElementById("btnOpenChangePassword")?.classList.toggle("hidden", !canSelfChangePw);
    } else {
      userBox.classList.add("hidden");
      document.getElementById("btnOpenChangePassword")?.classList.add("hidden");
    }
  }
  const orgBanner = document.getElementById("chatAssignedOrgBanner");
  const builderOrgBanner = document.getElementById("builderAssignedOrgBanner");
  const oc = String(user?.organization_code || "").trim().toUpperCase();
  const on = String(user?.organization_name || oc).trim();
  const orgMsg = oc
    ? `Chuyên gia / Nhân sự đại diện tổ chức: ${on} (${oc}) — Tự động đồng nhất bối cảnh tư vấn, hồ sơ & CRM theo tổ chức này.`
    : "";
  [orgBanner, builderOrgBanner].forEach((el) => {
    if (!el) return;
    if (orgMsg) {
      el.textContent = orgMsg;
      el.classList.remove("hidden");
    } else {
      el.classList.add("hidden");
      el.textContent = "";
    }
  });

  window.ISOCrmUI?._onPrincipalChange(user);

  const activeTab = document.querySelector(".tab-btn.active")?.dataset?.tab || "";
  if (
    (!isAdmin && ["knowledge", "skills"].includes(activeTab)) ||
    (!canSales && activeTab === "sales") ||
    (!canDelivery && activeTab === "builder") ||
    (!canCrm && activeTab === "crm")
  ) {
    _openTopTab("chat", { autoLand: true });
  } else {
    const hasSessionQueryParam = Boolean(new URLSearchParams(window.location.search).get("session"));
    if (!_crmInitialAutoLandDone && !_userManuallySelectedTab && canCrm && !hasSessionQueryParam) {
      const crmBtn = document.getElementById("tabBtnCrm");
      if (crmBtn && !crmBtn.classList.contains("hidden")) {
        _crmInitialAutoLandDone = true;
        _openTopTab("crm", { autoLand: true });
      }
    }
  }

  if (typeof window.initSalesConsole === "function") {
    window.initSalesConsole(user);
  }
}

function apiUrl(path) {
  const base = getApiBase();
  return base ? `${base}${path}` : path;
}

function _formatApiErrorDetail(err, fallback) {
  if (!err || typeof err !== "object") return fallback;
  if (typeof err.detail === "string") return err.detail;
  return JSON.stringify(err.detail ?? err);
}

function _extractFilenameFromDisposition(headerVal, fallbackName) {
  const raw = String(headerVal || "");
  const utf8Match = raw.match(/filename\*\s*=\s*UTF-8''([^;]+)/i);
  if (utf8Match && utf8Match[1]) {
    try {
      return decodeURIComponent(utf8Match[1].trim().replace(/^["']|["']$/g, ""));
    } catch (_) {}
  }
  const asciiMatch = raw.match(/filename\s*=\s*("?)([^";]+)\1/i);
  if (asciiMatch && asciiMatch[2]) {
    return asciiMatch[2].trim();
  }
  return fallbackName;
}

async function downloadProtectedFile(path, fallbackFilename = "download", triggerEl = null) {
  if (!path || (triggerEl && triggerEl.dataset.downloading === "1")) return;
  if (triggerEl) {
    triggerEl.dataset.downloading = "1";
    triggerEl.classList.add("disabled");
    triggerEl.setAttribute("aria-busy", "true");
  }
  try {
    const headers = new Headers();
    applyAuthHeaders(headers);
    let res = await fetch(apiUrl(path), { method: "GET", headers });
    if (res.status === 401) {
      const ok = await openLoginModal("Phiên đăng nhập hết hạn hoặc chưa đăng nhập.");
      if (ok) {
        applyAuthHeaders(headers);
        res = await fetch(apiUrl(path), { method: "GET", headers });
      }
    }
    if (!res.ok) {
      let detail = res.statusText || `HTTP ${res.status}`;
      try {
        detail = _formatApiErrorDetail(await res.json(), detail);
      } catch (_) {}
      throw new Error(detail);
    }
    const blob = await res.blob();
    const fname = _extractFilenameFromDisposition(res.headers.get("Content-Disposition"), fallbackFilename);
    const blobUrl = URL.createObjectURL(blob);
    try {
      const a = document.createElement("a");
      a.href = blobUrl;
      a.download = fname;
      document.body.appendChild(a);
      a.click();
      a.remove();
    } finally {
      setTimeout(() => URL.revokeObjectURL(blobUrl), 10000);
    }
  } catch (err) {
    alert(`Lỗi tải tệp: ${err?.message || err}`);
  } finally {
    if (triggerEl) {
      delete triggerEl.dataset.downloading;
      triggerEl.classList.remove("disabled");
      triggerEl.removeAttribute("aria-busy");
    }
  }
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  applyAuthHeaders(headers);
  let res = await fetch(apiUrl(path), { ...options, headers });
  if (res.status === 401) {
    const ok = await openLoginModal("Vui lòng đăng nhập để tiếp tục.");
    if (ok) {
      const retryHeaders = new Headers(options.headers || {});
      applyAuthHeaders(retryHeaders);
      res = await fetch(apiUrl(path), { ...options, headers: retryHeaders });
    }
  }
  if (!res.ok) {
    let detail = res.statusText || `HTTP ${res.status}`;
    try {
      const err = await res.json();
      detail = typeof err.detail === "string" ? err.detail : JSON.stringify(err.detail ?? err);
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

function escapeHtml(text) {
  return String(text ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

function initCheckGrids() {
  const mgmtWrap = document.getElementById("mgmtSystemsGroup");
  mgmtWrap.innerHTML = MGMT_OPTIONS.map(
    (s) => `<label class="check-label"><input type="checkbox" name="mgmt_sys" value="${s}" ${DEFAULT_MGMT_CHECKED.has(s) ? "checked" : ""} /> ${s}</label>`
  ).join("");

  const prodWrap = document.getElementById("prodToolsGroup");
  prodWrap.innerHTML = PROD_TOOL_OPTIONS.map(
    (t, i) => `<label class="check-label"><input type="checkbox" name="prod_tool" value="${t}" ${i < 2 ? "checked" : ""} /> ${t}</label>`
  ).join("");
}

function addConformityRow(data = {}) {
  const tbody = document.getElementById("confTableBody");
  const tr = document.createElement("tr");
  tr.innerHTML = `
    <td>
      <select class="conf-type" aria-label="Loại tiêu chuẩn">
        <option value="Hợp quy (QCVN)" ${data.type === "Hợp quy (QCVN)" ? "selected" : ""}>Hợp quy (QCVN)</option>
        <option value="Hợp chuẩn (TCVN / TCCS)" ${data.type === "Hợp chuẩn (TCVN / TCCS)" ? "selected" : ""}>Hợp chuẩn (TCVN / TCCS)</option>
      </select>
    </td>
    <td><input class="conf-code" type="text" value="${escapeHtml(data.code || "")}" placeholder="VD: QCVN 16:2023/BXD" aria-label="Mã TCVN hoặc QCVN" /></td>
    <td><input class="conf-prod" type="text" value="${escapeHtml(data.product || "")}" placeholder="Tên sản phẩm áp dụng" aria-label="Sản phẩm hoặc hàng hóa áp dụng" /></td>
    <td><input class="conf-method" type="text" value="${escapeHtml(data.method || "Phương thức 5 (PT5)")}" aria-label="Phương thức đánh giá" /></td>
    <td><button type="button" class="btn btn-secondary btn-sm btn-rm-row" aria-label="Xóa dòng tiêu chuẩn">×</button></td>
  `;
  tr.querySelector(".btn-rm-row").onclick = () => tr.remove();
  tbody.appendChild(tr);
}

function addTraineeRow(data = {}) {
  const tbody = document.getElementById("traineeTableBody");
  const tr = document.createElement("tr");
  tr.innerHTML = `
    <td><input class="tr-name" type="text" value="${escapeHtml(data.full_name || "")}" placeholder="Họ và tên" aria-label="Họ và tên học viên" /></td>
    <td><input class="tr-pos" type="text" value="${escapeHtml(data.position || "")}" placeholder="Chức vụ" aria-label="Chức vụ học viên" /></td>
    <td><input class="tr-dept" type="text" value="${escapeHtml(data.department || "")}" placeholder="Phòng ban" aria-label="Phòng ban học viên" /></td>
    <td><input class="tr-note" type="text" value="${escapeHtml(data.note || "")}" placeholder="Ghi chú" aria-label="Ghi chú học viên" /></td>
    <td><button type="button" class="btn btn-secondary btn-sm btn-rm-row" aria-label="Xóa học viên">×</button></td>
  `;
  tr.querySelector(".btn-rm-row").onclick = () => tr.remove();
  tbody.appendChild(tr);
}

/* ============================================================================
 * 1. HEALTH, SESSIONS & PERSISTENT MEMORY SYNC
 * ============================================================================ */

async function loadHealth(retryOnWake = true) {
  const wrap = document.getElementById("healthBadges");
  wrap.innerHTML = `<span class="pill pill-muted">Đang kết nối Backend Docker...</span>`;

  for (let attempt = 1; attempt <= (retryOnWake ? 3 : 1); attempt++) {
    try {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 25000);
      const hdrs = new Headers();
      applyAuthHeaders(hdrs);
      const res = await fetch(apiUrl("/health"), { signal: ctrl.signal, headers: hdrs });
      clearTimeout(timer);
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const h = await res.json();

      state.storageMode = h.storage_mode || "local_sqlite";
      state.storageLabel =
        h.storage_label ||
        (state.storageMode === "postgresql" ? "Supabase / PostgreSQL Cloud" : "SQLite cục bộ (data/iso_agent.db)");

      const syncHeading = document.getElementById("driveSyncHeading");
      if (syncHeading) {
        syncHeading.textContent = `Đồng bộ trực tiếp thư mục Google Drive (3 Trụ cột) → 7 Kho Tri Thức RAG (${state.storageLabel})`;
      }
      const uploadHint = document.getElementById("ragUploadHint");
      if (uploadHint) {
        uploadHint.textContent = `Tải tệp .docx, .doc, .xlsx, .xls, .pdf (cả lớp chữ & scan ảnh), .md hoặc .txt trực tiếp — dữ liệu được lưu bền vững vào ${state.storageLabel}.`;
      }

      const dbBadge = h.storage_mode === "postgresql"
        ? `<span class="pill pill-ok">DB: Supabase/Postgres Cloud</span>`
        : `<span class="pill pill-ok">DB: ${escapeHtml(state.storageLabel)}</span>`;
      const llmLabel = h.dry_run_mode
        ? "LLM: Dry-Run"
        : h.gemini_auth_mode === "llama_cpp_local"
          ? `LLM: llama-server (${h.active_model_pro || "local"})`
          : h.gemini_auth_mode === "ollama_local"
            ? `LLM: Ollama Local (${h.active_model_pro || "local"})`
            : h.gemini_auth_mode === "vertex_express"
              ? "LLM: Vertex Express Live"
              : "LLM: Gemini Live";
      const llmBadge = h.dry_run_mode
        ? `<span class="pill pill-warn">${escapeHtml(llmLabel)}</span>`
        : `<span class="pill pill-ok">${escapeHtml(llmLabel)}</span>`;
      let hwBadge = "";
      if (h.hardware_fit && h.hardware_fit !== "cloud_managed") {
        const hwClass = h.hardware_fit === "green" ? "pill-ok" : h.hardware_fit === "yellow" ? "pill-warn" : "pill-danger";
        const vramTxt = h.vram_total_mb ? `${h.vram_free_mb}/${h.vram_total_mb}MB VRAM` : `${h.ram_free_mb || 0}MB RAM`;
        hwBadge = `<span class="pill ${hwClass}" title="${escapeHtml(h.hardware_recommendation || "")}">HW: ${escapeHtml(h.hardware_fit.toUpperCase())} • ${escapeHtml(vramTxt)} • ctx ${Number(h.effective_num_ctx || 4096)}</span>`;
      }
      const hybridOcrBadge =
        (h.gemini_auth_mode === "ollama_local" || h.gemini_auth_mode === "llama_cpp_local") && h.hybrid_gemini_ocr_ready
          ? `<span class="pill pill-info">SK-14 Hybrid OCR: Auto → Gemini</span>`
          : "";
      const gwBadge = h.gateway_enabled ? `<span class="pill pill-ok">Telegram Gateway ON</span>` : "";
      const sbBadge = h.sandbox_mode ? `<span class="pill pill-muted">Sandbox: ${escapeHtml(h.sandbox_mode)}</span>` : "";
      const caps = h.capabilities || {};
      const visBadge = caps.libreoffice_visual_qa
        ? `<span class="pill pill-ok">Visual QA: LibreOffice ON</span>`
        : `<span class="pill pill-muted">QA: XML + TCVN 6909</span>`;
      const doclingBadge = caps.docling ? `<span class="pill pill-ok">Docling ON</span>` : "";
      wrap.innerHTML = `${dbBadge} ${llmBadge} ${hwBadge} ${hybridOcrBadge} ${gwBadge} ${sbBadge} ${visBadge} ${doclingBadge}`;
      return true;
    } catch (_) {
      if (retryOnWake && attempt < 3) {
        wrap.innerHTML = `<span class="pill pill-warn">Đang đánh thức Render Free (${attempt}/3)...</span>`;
        await new Promise((r) => setTimeout(r, 3500));
      }
    }
  }

  wrap.innerHTML = `<span class="pill pill-warn">Chưa kết nối Backend</span>`;
  document.getElementById("sessionList").innerHTML =
    `<div class="empty-hint">Chưa kết nối tới Backend cục bộ / Cloudflare Tunnel. Hãy kiểm tra dịch vụ <code>ISOAgentPlatform</code> hoặc mở mục <strong>Kết nối Backend</strong> bên dưới để dán URL (VD: <code>https://demo.iso-agents.com</code>).</div>`;
  return false;
}

async function refreshSessionList(selectSessionId = null) {
  const sessions = await api("/api/v1/conversations");
  const listEl = document.getElementById("sessionList");

  if (!sessions.length) {
    const created = await api("/api/v1/conversations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: "Phiên tư vấn ISO đầu tiên" }),
    });
    return refreshSessionList(created.session_id);
  }

  const targetId =
    selectSessionId ||
    state.activeSessionId ||
    new URLSearchParams(window.location.search).get("session") ||
    localStorage.getItem("iso_active_session_id") ||
    sessions[0].session_id;

  const validTarget = sessions.some((s) => s.session_id === targetId) ? targetId : sessions[0].session_id;

  listEl.innerHTML = "";
  for (const s of sessions) {
    const div = document.createElement("div");
    div.className = `session-item ${s.session_id === validTarget ? "active" : ""}`;
    div.setAttribute("role", "listitem");
    div.innerHTML = `
      <button type="button" class="session-open" ${s.session_id === validTarget ? 'aria-current="page"' : ""} aria-label="Mở phiên ${escapeHtml(s.title)}">
        <div class="session-title">${escapeHtml(s.title)}</div>
        <div class="session-sub">${escapeHtml(s.status)} • ${(s.updated_at || "").replace("T", " ").slice(0, 16)}</div>
      </button>
      <button type="button" class="session-del" title="Xóa phiên" aria-label="Xóa phiên ${escapeHtml(s.title)}">×</button>
    `;
    div.querySelector(".session-open").onclick = () => {
      openSession(s.session_id).catch((err) => alert(`Lỗi mở phiên: ${err?.message || err}`));
    };
    const delBtn = div.querySelector(".session-del");
    delBtn.onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`Xóa phiên '${s.title}' và toàn bộ lịch sử trò chuyện của phiên này?`)) return;
      delBtn.disabled = true;
      try {
        await api(`/api/v1/conversations/${encodeURIComponent(s.session_id)}`, { method: "DELETE" });
        if (state.activeSessionId === s.session_id) state.activeSessionId = null;
        await refreshSessionList();
      } catch (err) {
        alert(`Lỗi xóa phiên: ${err?.message || err}`);
      } finally {
        delBtn.disabled = false;
      }
    };
    listEl.appendChild(div);
  }

  if (state.activeSessionId !== validTarget) {
    await openSession(validTarget, false);
  }
}

async function openSession(sessionId, refreshSidebar = true) {
  const detail = await api(`/api/v1/conversations/${sessionId}`);
  state.activeSessionId = sessionId;
  localStorage.setItem("iso_active_session_id", sessionId);
  const url = new URL(window.location.href);
  url.searchParams.set("session", sessionId);
  window.history.replaceState({}, "", url);

  const ses = detail.session;
  document.getElementById("activeSessionTitle").textContent = ses.title;
  document.getElementById("activeSessionMeta").textContent =
    `Mã phiên: ${ses.session_id}${ses.company_name ? " • " + ses.company_name : ""}${ses.active_task_id ? " • Task: " + ses.active_task_id : ""}`;

  renderChatMessages(detail.messages || []);

  // Khôi phục lại biểu mẫu & kế hoạch HITL nếu phiên này đã lập hồ sơ
  const wf = ses.workflow_state || {};
  if (wf.company_profile) {
    hydrateFormFromProfile(wf.company_profile);
  }
  if (wf.master_plan) {
    state.activeTaskId = ses.active_task_id || wf.task_id;
    state.activePlan = wf.master_plan;
    state.operationalForms = detail.operational_forms || [];
    renderHitlPlan(
      state.activeTaskId,
      wf.master_plan,
      detail.generated_documents || [],
      state.operationalForms
    );
    window.ISOLiveTopology?.setChannel("chat_research", state.activeSessionId);
    if (state.activeTaskId) {
      window.ISOLiveTopology?.setChannel("iso_pipeline", state.activeTaskId);
      window.ISOLiveTopology?.connect(state.activeTaskId, { view: "iso_pipeline", autoOpen: false });
    } else if (state.activeSessionId) {
      window.ISOLiveTopology?.connect(state.activeSessionId, { view: "chat_research", autoOpen: false });
    }
  } else {
    state.activeTaskId = null;
    state.activePlan = null;
    state.operationalForms = [];
    document.getElementById("hitlPanel").classList.add("hidden");
    window.ISOLiveTopology?.setChannel("chat_research", state.activeSessionId || null);
    window.ISOLiveTopology?.setChannel("iso_pipeline", null);
    if (state.activeSessionId) {
      window.ISOLiveTopology?.connect(state.activeSessionId, { view: "chat_research", autoOpen: false });
    } else {
      window.ISOLiveTopology?.disconnect();
    }
  }

  if (refreshSidebar) {
    await refreshSessionList(sessionId);
  }
}

function hydrateFormFromProfile(p) {
  if (p.company_full_name) document.getElementById("fCompanyName").value = p.company_full_name;
  if (p.tax_code) document.getElementById("fTaxCode").value = p.tax_code;
  if (p.hq_address) document.getElementById("fHqAddr").value = p.hq_address;
  if (Array.isArray(p.factory_addresses) && p.factory_addresses.length) {
    document.getElementById("fFactoryAddr").value = p.factory_addresses.join("; ");
  }
  if (p.scopes && p.scopes.assessment_scope) {
    document.getElementById("fScopeAssess").value = p.scopes.assessment_scope;
  }
  if (p.training_dates) document.getElementById("fTrainingDates").value = p.training_dates;
}

/* ============================================================================
 * 2. CHAT CÓ TRÍ NHỚ (PERSISTENT CONVERSATION)
 * ============================================================================ */

function _formatInlineMarkdown(escapedLine) {
  let out = escapedLine;
  out = out.replace(/`([^`]+?)`/g, "<code>$1</code>");
  out = out.replace(/\*\*([^*]+?)\*\*/g, "<strong>$1</strong>");
  out = out.replace(/(^|[^\*])\*([^*]+?)\*(?!\*)/g, "$1<em>$2</em>");
  out = out.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  return out;
}

function renderSafeChatMarkdown(rawText) {
  const src = String(rawText || "");
  if (!src.trim()) return "";

  const blocks = [];
  const withPlaceholders = src.replace(/```([a-zA-Z0-9_-]*)\r?\n([\s\S]*?)```/g, (_m, langRaw, body) => {
    const idx = blocks.length;
    const lang = String(langRaw || "").trim().toLowerCase();
    const code = String(body || "").trim();
    if (lang === "chart-json" || lang === "chart") {
      blocks.push(
        `<div class="chat-chart-card" data-chart-spec="${escapeHtml(code)}">` +
          `<div class="chat-visual-head"><strong class="chart-card-title">Biểu đồ số liệu</strong>` +
          `<button type="button" class="btn btn-secondary btn-sm btn-dl-chart-png hidden">Tải PNG</button></div>` +
          `<div class="chat-chart-canvas-wrap"><canvas></canvas><div class="chat-chart-fallback"></div></div>` +
        `</div>`
      );
    } else if (lang === "mermaid") {
      blocks.push(
        `<div class="chat-mermaid-card" data-mermaid-code="${escapeHtml(code)}">` +
          `<div class="chat-visual-head"><strong>Sơ đồ quy trình</strong>` +
          `<button type="button" class="btn btn-secondary btn-sm btn-dl-mermaid-svg hidden">Tải SVG</button></div>` +
          `<div class="chat-mermaid-svg"><pre class="chat-code-block"><code>${escapeHtml(code)}</code></pre></div>` +
        `</div>`
      );
    } else {
      blocks.push(`<pre class="chat-code-block"><code>${escapeHtml(code)}</code></pre>`);
    }
    return `\n@@CHATBLK_${idx}@@\n`;
  });

  const lines = escapeHtml(withPlaceholders).split(/\r?\n/);
  const htmlParts = [];
  let i = 0;

  while (i < lines.length) {
    const trimmed = lines[i].trim();
    if (!trimmed) {
      i += 1;
      continue;
    }
    const blkMatch = trimmed.match(/^@@CHATBLK_(\d+)@@$/);
    if (blkMatch) {
      htmlParts.push(blocks[Number(blkMatch[1])] || "");
      i += 1;
      continue;
    }
    if (/^#{1,4}\s+/.test(trimmed)) {
      const m = trimmed.match(/^(#{1,4})\s+(.*)$/);
      const lvl = m[1].length;
      htmlParts.push(`<h${lvl}>${_formatInlineMarkdown(m[2])}</h${lvl}>`);
      i += 1;
      continue;
    }
    if (/^(-{3,}|\*{3,})$/.test(trimmed)) {
      htmlParts.push("<hr />");
      i += 1;
      continue;
    }
    if (trimmed.startsWith("&gt;")) {
      const qLines = [];
      while (i < lines.length && lines[i].trim().startsWith("&gt;")) {
        qLines.push(_formatInlineMarkdown(lines[i].trim().replace(/^&gt;\s?/, "")));
        i += 1;
      }
      htmlParts.push(`<blockquote>${qLines.join("<br />")}</blockquote>`);
      continue;
    }
    if (
      trimmed.startsWith("|") &&
      i + 1 < lines.length &&
      /^\s*\|?[\s:|-]+\|[\s:|-]*$/.test(lines[i + 1])
    ) {
      const parseCells = (rowStr) =>
        rowStr
          .trim()
          .replace(/^\|/, "")
          .replace(/\|$/, "")
          .split("|")
          .map((c) => _formatInlineMarkdown(c.trim()));
      const headers = parseCells(lines[i]);
      i += 2;
      const bodyRows = [];
      while (i < lines.length && lines[i].trim().startsWith("|")) {
        bodyRows.push(parseCells(lines[i]));
        i += 1;
      }
      const thHtml = headers.map((h) => `<th>${h}</th>`).join("");
      const trHtml = bodyRows
        .map((r) => `<tr>${headers.map((_, ci) => `<td>${r[ci] ?? ""}</td>`).join("")}</tr>`)
        .join("");
      htmlParts.push(`<div class="table-scroll"><table class="chat-md-table"><thead><tr>${thHtml}</tr></thead><tbody>${trHtml}</tbody></table></div>`);
      continue;
    }
    if (/^[-*+]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^[-*+]\s+/.test(lines[i].trim())) {
        items.push(`<li>${_formatInlineMarkdown(lines[i].trim().replace(/^[-*+]\s+/, ""))}</li>`);
        i += 1;
      }
      htmlParts.push(`<ul>${items.join("")}</ul>`);
      continue;
    }
    if (/^\d+[.)]\s+/.test(trimmed)) {
      const items = [];
      while (i < lines.length && /^\d+[.)]\s+/.test(lines[i].trim())) {
        items.push(`<li>${_formatInlineMarkdown(lines[i].trim().replace(/^\d+[.)]\s+/, ""))}</li>`);
        i += 1;
      }
      htmlParts.push(`<ol>${items.join("")}</ol>`);
      continue;
    }
    const pLines = [];
    while (i < lines.length) {
      const cur = lines[i].trim();
      if (
        !cur ||
        /^@@CHATBLK_\d+@@$/.test(cur) ||
        /^#{1,4}\s+/.test(cur) ||
        cur.startsWith("&gt;") ||
        cur.startsWith("|") ||
        /^[-*+]\s+/.test(cur) ||
        /^\d+[.)]\s+/.test(cur)
      ) {
        break;
      }
      pLines.push(_formatInlineMarkdown(cur));
      i += 1;
    }
    if (pLines.length) {
      htmlParts.push(`<p>${pLines.join("<br />")}</p>`);
    }
  }
  return htmlParts.join("\n");
}

function renderChatArtifactsHtml(artifacts) {
  if (!Array.isArray(artifacts) || !artifacts.length) return "";
  const cards = artifacts
    .map((art) => {
      const kind = String(art.kind || "docx");
      const title = escapeHtml(art.title || art.filename || "Tệp đính kèm");
      const fname = escapeHtml(art.filename || "artifact");
      const dlPath = escapeHtml(art.download_path || `/api/v1/chat-artifacts/${encodeURIComponent(art.artifact_id || "")}/download`);
      if (kind === "chart_png") {
        return `
          <div class="chat-artifact-card">
            <div class="chat-artifact-head">
              <strong>Biểu đồ PNG: ${title}</strong>
              <button type="button" class="btn btn-secondary btn-sm" data-download-path="${dlPath}" data-download-name="${fname}">Tải ảnh (.png)</button>
            </div>
            <img class="chat-art-preview-img hidden" alt="${title}" data-art-path="${dlPath}" />
          </div>`;
      }
      const meta = art.metadata || {};
      const modeBadge = meta.template_used
        ? `Điền mẫu Drive: ${meta.template_used}`
        : meta.mode === "drive_template_clone"
          ? "Điền mẫu Drive"
          : "Chuẩn A4 TCVN 6909";
      const qaBadge = art.qa_passed !== false ? "QA Đạt" : "Có cảnh báo";
      return `
        <div class="chat-artifact-card">
          <div class="chat-artifact-head">
            <div>
              <strong>${title}</strong>
              <div class="hint-text" style="margin-top:2px;"><code>${fname}</code> • <span class="pill pill-info">${escapeHtml(modeBadge)}</span> • <span class="pill ${art.qa_passed !== false ? "pill-ok" : "pill-warn"}">${qaBadge}</span></div>
            </div>
            <button type="button" class="btn btn-success btn-sm" data-download-path="${dlPath}" data-download-name="${fname}">Tải file Word (.docx)</button>
          </div>
        </div>`;
    })
    .join("");
  return `<div class="chat-artifact-row">${cards}</div>`;
}

let _mermaidInited = false;

async function hydrateChatVisuals(wrap) {
  if (!wrap) return;

  // 1. Tải ảnh PNG artifact qua fetch có header X-Access-Password
  wrap.querySelectorAll("img.chat-art-preview-img[data-art-path]").forEach(async (img) => {
    if (img.dataset.loaded === "1") return;
    img.dataset.loaded = "1";
    const path = img.dataset.artPath;
    try {
      const headers = new Headers();
      applyAuthHeaders(headers);
      const res = await fetch(apiUrl(path), { headers });
      if (!res.ok) return;
      const blob = await res.blob();
      img.src = URL.createObjectURL(blob);
      img.classList.remove("hidden");
    } catch (_) {}
  });

  // 2. Render khối chart-json bằng Chart.js (hoặc fallback bảng khi offline)
  const palette = ["#1d4ed8", "#059669", "#d97706", "#dc2626", "#7c3aed", "#0891b2", "#db2777"];
  wrap.querySelectorAll(".chat-chart-card[data-chart-spec]").forEach((card) => {
    if (card.dataset.hydrated === "1") return;
    card.dataset.hydrated = "1";
    const titleEl = card.querySelector(".chart-card-title");
    const canvas = card.querySelector("canvas");
    const fb = card.querySelector(".chat-chart-fallback");
    const dlBtn = card.querySelector(".btn-dl-chart-png");
    let spec = null;
    try {
      spec = JSON.parse(card.dataset.chartSpec || "{}");
    } catch (_) {
      fb.innerHTML = `<pre class="chat-code-block"><code>${escapeHtml(card.dataset.chartSpec || "")}</code></pre>`;
      canvas.classList.add("hidden");
      return;
    }
    if (titleEl && spec.title) {
      titleEl.textContent = spec.unit ? `${spec.title} (${spec.unit})` : spec.title;
    }
    const labels = Array.isArray(spec.labels) ? spec.labels : [];
    const rawDatasets = Array.isArray(spec.datasets) ? spec.datasets : [];
    const ctypeRaw = String(spec.chart_type || spec.type || "bar").toLowerCase();

    if (typeof window.Chart !== "function" || !labels.length || !rawDatasets.length) {
      canvas.classList.add("hidden");
      const ths = `<th>Mục</th>` + rawDatasets.map((d) => `<th>${escapeHtml(d.label || "Giá trị")}</th>`).join("");
      const trs = labels
        .map((lb, idx) => `<tr><td>${escapeHtml(lb)}</td>${rawDatasets.map((d) => `<td>${escapeHtml((d.data || [])[idx] ?? "")}</td>`).join("")}</tr>`)
        .join("");
      fb.innerHTML = `<div class="table-scroll"><table class="chat-md-table"><thead><tr>${ths}</tr></thead><tbody>${trs}</tbody></table></div>`;
      return;
    }

    let chartCfg;
    if (ctypeRaw === "pareto" && rawDatasets.length >= 1) {
      const pairs = labels.map((l, i) => ({ label: l, val: Number((rawDatasets[0].data || [])[i] || 0) }));
      pairs.sort((a, b) => b.val - a.val);
      const total = pairs.reduce((s, p) => s + Math.max(0, p.val), 0) || 1;
      let run = 0;
      const cum = pairs.map((p) => {
        run += Math.max(0, p.val);
        return Number(((run / total) * 100).toFixed(1));
      });
      chartCfg = {
        data: {
          labels: pairs.map((p) => p.label),
          datasets: [
            { type: "bar", label: rawDatasets[0].label || "Tần suất", data: pairs.map((p) => p.val), backgroundColor: palette[0], yAxisID: "y" },
            { type: "line", label: "Tích lũy (%)", data: cum, borderColor: "#dc2626", backgroundColor: "#dc2626", tension: 0.2, yAxisID: "y1" },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          scales: {
            y: { beginAtZero: true, position: "left" },
            y1: { beginAtZero: true, max: 100, position: "right", grid: { drawOnChartArea: false } },
          },
        },
      };
    } else {
      const isHorizontal = ctypeRaw === "horizontal_bar";
      const mappedType = isHorizontal ? "bar" : (["bar", "line", "pie", "doughnut", "radar"].includes(ctypeRaw) ? ctypeRaw : "bar");
      const isPie = mappedType === "pie" || mappedType === "doughnut";
      chartCfg = {
        type: mappedType,
        data: {
          labels,
          datasets: rawDatasets.map((ds, si) => ({
            label: ds.label || `Dãy ${si + 1}`,
            data: Array.isArray(ds.data) ? ds.data.map((x) => Number(x || 0)) : [],
            backgroundColor: isPie ? labels.map((_, li) => palette[li % palette.length]) : palette[si % palette.length],
            borderColor: palette[si % palette.length],
            borderWidth: mappedType === "line" || mappedType === "radar" ? 2 : 1,
            fill: mappedType === "radar",
          })),
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          indexAxis: isHorizontal ? "y" : "x",
        },
      };
    }

    try {
      if (canvas._chartInst) canvas._chartInst.destroy();
      const chartStyles = getComputedStyle(document.documentElement);
      window.Chart.defaults.color = chartStyles.getPropertyValue("--text").trim();
      window.Chart.defaults.borderColor = chartStyles.getPropertyValue("--border").trim();
      canvas._chartInst = new window.Chart(canvas.getContext("2d"), chartCfg);
      if (dlBtn) {
        dlBtn.classList.remove("hidden");
        dlBtn.onclick = () => {
          const url = canvas.toDataURL("image/png");
          const a = document.createElement("a");
          a.href = url;
          a.download = `${(spec.title || "bieu-do").replace(/[^\w.-]+/g, "_")}.png`;
          a.click();
        };
      }
    } catch (_) {
      canvas.classList.add("hidden");
      fb.textContent = "Không khởi tạo được biểu đồ tương tác.";
    }
  });

  // 3. Render khối mermaid bằng Mermaid.js (securityLevel: strict)
  const mermaidCards = Array.from(wrap.querySelectorAll(".chat-mermaid-card[data-mermaid-code]"));
  if (mermaidCards.length && window.mermaid) {
    if (!_mermaidInited) {
      try {
        window.mermaid.initialize({
          startOnLoad: false,
          securityLevel: "strict",
          theme: document.documentElement.dataset.theme === "dark" ? "dark" : "default",
        });
        _mermaidInited = true;
      } catch (_) {}
    }
    for (const card of mermaidCards) {
      if (card.dataset.hydrated === "1") continue;
      card.dataset.hydrated = "1";
      const target = card.querySelector(".chat-mermaid-svg");
      const dlBtn = card.querySelector(".btn-dl-mermaid-svg");
      const code = card.dataset.mermaidCode || "";
      try {
        const uid = `mmd_${Math.random().toString(36).slice(2, 10)}`;
        const rendered = await window.mermaid.render(uid, code);
        if (target && rendered && rendered.svg) {
          target.innerHTML = rendered.svg;
          if (dlBtn) {
            dlBtn.classList.remove("hidden");
            dlBtn.onclick = () => {
              const blob = new Blob([rendered.svg], { type: "image/svg+xml;charset=utf-8" });
              const bUrl = URL.createObjectURL(blob);
              const a = document.createElement("a");
              a.href = bUrl;
              a.download = "so_do_quy_trinh.svg";
              a.click();
              setTimeout(() => URL.revokeObjectURL(bUrl), 5000);
            };
          }
        }
      } catch (_) {}
    }
  }
}

function renderChatMessages(messages) {
  const wrap = document.getElementById("chatMessages");
  if (!messages.length) {
    wrap.innerHTML = `
      <div class="empty-chat">
        <h3>Trợ lý ISO AI có trí nhớ bền vững</h3>
        <p>Hãy bắt đầu trò chuyện hoặc chuyển sang tab <strong>Tư vấn, đào tạo</strong> để lập bộ hồ sơ ISO. Toàn bộ hội thoại của bạn sẽ được lưu vĩnh viễn theo phiên này.</p>
      </div>`;
    return;
  }
  wrap.innerHTML = messages
    .map((m) => {
      const roleClass = m.role === "user" ? "user" : "assistant";
      const who = m.role === "user" ? "Bạn" : `AI Agent (${m.agent_name || "chat_memory_agent"})`;
      const cites = (m.metadata && m.metadata.citations && m.metadata.citations.length)
        ? `<div class="hint-text" style="margin-top:6px;">Nguồn RAG: ${escapeHtml(m.metadata.citations.join(" • "))}</div>`
        : "";
      const factSaved = (m.metadata && m.metadata.fact_saved)
        ? `<div class="pill pill-ok" style="margin-top:6px;">Đã lưu vào trí nhớ dài hạn</div>`
        : "";
      const stagedList = (m.metadata && Array.isArray(m.metadata.staged_candidates) && m.metadata.staged_candidates.length)
        ? `<div class="pill pill-info" style="margin-top:6px; margin-left:4px;">Đã đưa vào Bộ nhớ tạm 7 ngày (${escapeHtml(m.metadata.staged_candidates.map((x) => x.suggested_bucket.replace("kb_", "")).join(", "))})</div>`
        : "";
      const artifactsHtml = renderChatArtifactsHtml(m.metadata && m.metadata.artifacts);
      const bodyHtml = m.role === "user" ? escapeHtml(m.content) : renderSafeChatMarkdown(m.content);
      const bubbleCls = m.role === "user" ? "msg-bubble" : "msg-bubble chat-md";
      return `
        <div class="msg-row ${roleClass}">
          <div class="msg-meta">${escapeHtml(who)} • ${(m.created_at || "").replace("T", " ").slice(0, 19)}</div>
          <div class="${bubbleCls}">${bodyHtml}${artifactsHtml}${cites}${factSaved}${stagedList}</div>
        </div>`;
    })
    .join("");
  wrap.scrollTop = wrap.scrollHeight;
  hydrateChatVisuals(wrap);
}

async function sendChatMessage(e) {
  e.preventDefault();
  const input = document.getElementById("chatInput");
  const text = input.value.trim();
  if (!text || !state.activeSessionId) return;

  const btn = document.getElementById("btnSendChat");
  const wrap = document.getElementById("chatMessages");
  btn.disabled = true;
  input.value = "";

  // Hiện ngay tin nhắn người dùng + bong bóng chờ stream
  const emptyBox = wrap.querySelector(".empty-chat");
  if (emptyBox) emptyBox.remove();
  const tempUser = document.createElement("div");
  tempUser.className = "msg-row user";
  tempUser.innerHTML = `<div class="msg-meta">Bạn • vừa xong</div><div class="msg-bubble">${escapeHtml(text)}</div>`;
  const tempAi = document.createElement("div");
  tempAi.className = "msg-row assistant";
  tempAi.innerHTML =
    `<div class="msg-meta">AI Agent (${escapeHtml(state.chatDepth || "standard")}) • đang xử lý</div>` +
    `<div class="msg-bubble chat-md">` +
      `<div class="chat-stream-status">Đang kết nối AI Agent...</div>` +
      `<div class="stream-delta-body"></div>` +
      `<div class="stream-artifacts-body"></div>` +
    `</div>`;
  wrap.appendChild(tempUser);
  wrap.appendChild(tempAi);
  wrap.scrollTop = wrap.scrollHeight;

  const statusEl = tempAi.querySelector(".chat-stream-status");
  const deltaEl = tempAi.querySelector(".stream-delta-body");
  const artEl = tempAi.querySelector(".stream-artifacts-body");
  const streamedArtifacts = [];
  let accumulatedText = "";

  try {
    const buckets = Array.from(state.selectedChatBuckets);
    const payload = {
      message: text,
      buckets: buckets.length ? buckets : null,
      response_depth: state.chatDepth || "standard",
    };

    const headers = new Headers({ "Content-Type": "application/json" });
    applyAuthHeaders(headers);

    let streamCompleted = false;
    window.ISOLiveTopology?.connect(state.activeSessionId, { view: "chat_research", autoOpen: false });
    const res = await fetch(apiUrl(`/api/v1/conversations/${encodeURIComponent(state.activeSessionId)}/chat/stream`), {
      method: "POST",
      headers,
      body: JSON.stringify(payload),
    });

    if (res.status === 401) {
      throw new Error("Cần nhập đúng mã truy cập (ACCESS_PASSWORD) để trò chuyện.");
    }
    if (res.ok && res.body) {
      const reader = res.body.getReader();
      const decoder = new TextDecoder("utf-8");
      let buffer = "";
      let currentEvent = "message";

      const handleSseChunk = (evtName, rawData) => {
        if (!rawData) return;
        let dataObj = {};
        try {
          dataObj = JSON.parse(rawData);
        } catch (_) {
          dataObj = { text: rawData };
        }
        if (evtName === "status") {
          statusEl.textContent = dataObj.text || "Đang xử lý...";
        } else if (evtName === "artifact") {
          streamedArtifacts.push(dataObj);
          artEl.innerHTML = renderChatArtifactsHtml(streamedArtifacts);
          hydrateChatVisuals(artEl);
          wrap.scrollTop = wrap.scrollHeight;
        } else if (evtName === "delta") {
          statusEl.textContent = "Đang trình bày câu trả lời...";
          accumulatedText += String(dataObj.text || "");
          deltaEl.innerHTML = renderSafeChatMarkdown(accumulatedText);
          wrap.scrollTop = wrap.scrollHeight;
        } else if (evtName === "error") {
          throw new Error(dataObj.detail || "Lỗi trong luồng chat.");
        } else if (evtName === "done") {
          streamCompleted = true;
        }
      };

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split(/\r?\n/);
        buffer = lines.pop() || "";
        for (const line of lines) {
          if (line.startsWith("event:")) {
            currentEvent = line.slice(6).trim();
          } else if (line.startsWith("data:")) {
            handleSseChunk(currentEvent, line.slice(5).trim());
          } else if (!line.trim()) {
            currentEvent = "message";
          }
        }
      }
    }

    if (!streamCompleted) {
      // Fallback sang endpoint đồng bộ nếu stream không khả dụng
      await api(`/api/v1/conversations/${encodeURIComponent(state.activeSessionId)}/chat`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
    }

    await Promise.all([openSession(state.activeSessionId, true), loadStagingDigest()]);
  } catch (err) {
    tempAi.remove();
    tempUser.remove();
    alert("Lỗi gửi tin nhắn: " + (err?.message || err));
  } finally {
    btn.disabled = false;
    input.focus();
  }
}

/* ============================================================================
 * 3. BIỂU MẪU 3 KHỐI + HITL #1 + CHẠY TỪNG TÀI LIỆU CHỐNG TIMEOUT VERCEL
 * ============================================================================ */

function collectProfileFromForm() {
  const mgmtChecked = Array.from(document.querySelectorAll('input[name="mgmt_sys"]:checked')).map((el) => el.value);
  const mgmtCustomEl = document.getElementById("fMgmtCustom");
  const mgmtCustom = mgmtCustomEl
    ? mgmtCustomEl.value
        .split(/[,;]+/)
        .map((s) => s.trim())
        .filter(Boolean)
    : [];
  const mgmt = Array.from(new Set([...mgmtChecked, ...mgmtCustom]));
  const tools = Array.from(document.querySelectorAll('input[name="prod_tool"]:checked')).map((el) => el.value);

  const conformities = [];
  document.querySelectorAll("#confTableBody tr").forEach((tr) => {
    const code = tr.querySelector(".conf-code").value.trim();
    const prod = tr.querySelector(".conf-prod").value.trim();
    if (code && prod) {
      conformities.push({
        conformity_type: tr.querySelector(".conf-type").value,
        standard_code: code,
        product_scope: prod,
        assessment_method: tr.querySelector(".conf-method").value.trim() || "Phương thức 5 (PT5)",
      });
    }
  });

  const trainees = [];
  document.querySelectorAll("#traineeTableBody tr").forEach((tr) => {
    const full_name = tr.querySelector(".tr-name").value.trim();
    if (full_name) {
      trainees.push({
        full_name,
        position: tr.querySelector(".tr-pos").value.trim(),
        department: tr.querySelector(".tr-dept").value.trim(),
        note: tr.querySelector(".tr-note").value.trim(),
      });
    }
  });

  const modes = [];
  if (document.getElementById("fModeConsulting").checked) modes.push("consulting_docs");
  if (document.getElementById("fModeTraining").checked) modes.push("training_audit");

  const factories = document.getElementById("fFactoryAddr").value
    .split(";")
    .map((s) => s.trim())
    .filter(Boolean);
  const customExec = document.getElementById("fCustomExec").value.trim();
  const depts = document.getElementById("fDeptList").value
    .split("\n")
    .map((s) => s.trim())
    .filter(Boolean);
  const topics = document.getElementById("fTrainingTopics").value
    .split("\n")
    .map((s) => s.trim())
    .filter(Boolean);

  return {
    company_full_name: document.getElementById("fCompanyName").value.trim(),
    tax_code: document.getElementById("fTaxCode").value.trim(),
    hq_address: document.getElementById("fHqAddr").value.trim(),
    factory_addresses: factories,
    use_hq_as_execution: document.getElementById("fUseHq").checked,
    use_factory_as_execution: document.getElementById("fUseFactory").checked,
    custom_execution_addresses: customExec ? [customExec] : [],
    scopes: {
      assessment_scope: document.getElementById("fScopeAssess").value.trim(),
      certification_scope: document.getElementById("fScopeCert").value.trim(),
    },
    management_systems: mgmt,
    productivity_tools: tools,
    conformity_standards: conformities,
    integration_preference: document.getElementById("fIntegrationPref").value,
    template_mode: (document.getElementById("fTemplateMode") && document.getElementById("fTemplateMode").value) || "hls_scratch",
    template_folder_override: ((document.getElementById("fTemplateFolder") && document.getElementById("fTemplateFolder").value) || "").trim(),
    deliverable_modes: modes,
    employee_count: parseInt(document.getElementById("fEmpCount").value || "1", 10),
    department_count: parseInt(document.getElementById("fDeptCount").value || "1", 10),
    departments_raw: depts,
    org_tree: state.uploadedOrgTree,
    org_chart_pdf_path: state.uploadedOrgPdfPath,
    production_flowchart_image_path: state.uploadedFlowchartPath,
    production_flow: state.uploadedFlowchart,
    factory_area_m2: parseFloat(document.getElementById("fFactoryArea").value || "0"),
    trainees,
    training_contents: topics,
    training_dates: document.getElementById("fTrainingDates").value.trim() || null,
  };
}

function renderHitlPlan(taskId, plan, generatedDocs = [], operationalForms = []) {
  const panel = document.getElementById("hitlPanel");
  panel.classList.remove("hidden");
  document.getElementById("hitlTaskBadge").textContent = `Task: ${taskId}`;
  document.getElementById("hitlSummary").textContent = plan.summary_vi || "";

  const doneMap = new Map(generatedDocs.map((d) => [d.doc_code, d]));
  const tbody = document.getElementById("planTableBody");
  tbody.innerHTML = plan.documents
    .map((d) => {
      const done = doneMap.get(d.doc_code);
      const dlPath = `/api/v1/download/${encodeURIComponent(taskId)}/doc/${encodeURIComponent(d.doc_code)}`;
      const statusCell = done
        ? `<button type="button" class="btn btn-success btn-sm" data-download-path="${escapeHtml(dlPath)}" data-download-name="${escapeHtml(`${d.doc_code}.docx`)}">Tải .docx (${done.qa_passed ? "QA Đạt" : "Cảnh báo"})</button>`
        : `<span class="pill pill-info" id="doc-status-${escapeHtml(d.doc_code)}">Chờ phê duyệt</span>`;
      const tplHint = d.selected_template_path
        ? `<div class="hint-text" style="margin-top:2px;font-size:11px;opacity:0.85;">Mẫu Drive: <code>${escapeHtml(d.selected_template_path)}</code></div>`
        : "";
      const actionBadge = d.action === "CLONE_TEMPLATE" ? "CLONE MẪU GỐC" : d.action;
      return `
        <tr>
          <td data-label=""><input type="checkbox" class="plan-doc-check" value="${escapeHtml(d.doc_code)}" checked aria-label="Chọn tài liệu ${escapeHtml(d.doc_code)}" /></td>
          <td data-label="Mã tài liệu"><strong>${escapeHtml(d.doc_code)}</strong></td>
          <td data-label="Tên tài liệu & file mẫu">${escapeHtml(d.doc_title)}${tplHint}</td>
          <td data-label="Hành động"><span class="pill pill-info">${escapeHtml(actionBadge)}</span></td>
          <td data-label="Agent">${escapeHtml(d.owner_specialist)}</td>
          <td data-label="Kho RAG">${escapeHtml((d.rag_buckets || []).join(", "))}</td>
          <td data-label="Trạng thái / Tải về">${statusCell}</td>
        </tr>`;
    })
    .join("");

  const selectAllEl = document.getElementById("chkPlanSelectAll");
  if (selectAllEl) {
    selectAllEl.checked = true;
    selectAllEl.onchange = () => {
      document.querySelectorAll(".plan-doc-check").forEach((cb) => {
        cb.checked = selectAllEl.checked;
      });
    };
  }

  const dedupBox = document.getElementById("dedupBox");
  const dedupList = document.getElementById("dedupList");
  if (plan.deduplicated_items && plan.deduplicated_items.length) {
    dedupBox.classList.remove("hidden");
    dedupList.innerHTML = plan.deduplicated_items
      .map((x) => `<li><strong>${escapeHtml(x.removed_doc_title)}</strong> → gộp vào <code>${escapeHtml(x.merged_into_doc_code)}</code> (${escapeHtml(x.reason)})</li>`)
      .join("");
  } else {
    dedupBox.classList.add("hidden");
  }

  const zipBtn = document.getElementById("btnDownloadZip");
  if (generatedDocs.length > 0) {
    const zipPath = `/api/v1/download/${encodeURIComponent(taskId)}/bundle.zip`;
    zipBtn.dataset.downloadPath = zipPath;
    zipBtn.dataset.downloadName = `${taskId}_Bo_Ho_So_ISO.zip`;
    zipBtn.classList.remove("hidden");
  } else {
    zipBtn.classList.add("hidden");
  }

  const qaReady = generatedDocs.some((doc) => doc.qa_passed);
  const hitl3Button = document.getElementById("btnGenerateOperationalForms");
  hitl3Button.disabled = !qaReady;
  document.getElementById("hitl3Status").textContent = qaReady
    ? "Có tài liệu QA đạt. Bạn có thể tạo và duyệt các biểu mẫu được liệt kê trong tài liệu nguồn."
    : "Hoàn tất ít nhất một tài liệu QA đạt ở Bước 2 để bắt đầu.";
  renderOperationalForms(operationalForms);
}

function renderOperationalForms(forms) {
  state.operationalForms = forms || [];
  const approveAllBtn = document.getElementById("btnApproveAllOperationalForms");
  const pendingCount = state.operationalForms.filter((f) => f.status === "pending_review").length;
  if (approveAllBtn) {
    approveAllBtn.classList.toggle("hidden", pendingCount === 0);
    approveAllBtn.disabled = pendingCount === 0;
    if (pendingCount > 0) approveAllBtn.textContent = `Duyệt tất cả (${pendingCount})`;
  }
  const list = document.getElementById("hitl3FormList");
  if (!list) return;
  if (!state.operationalForms.length) {
    list.innerHTML = "";
    return;
  }
  list.innerHTML = state.operationalForms.map((form) => {
    const editable = form.status === "pending_review";
    const fieldLines = (form.fields || []).map((field) => field.field_name).join("\n");
    const downloadButtons = form.status === "approved"
      ? ["docx", "xlsx"].map((format) => {
          const path = `/api/v1/forms/${encodeURIComponent(form.task_id)}/${encodeURIComponent(form.form_id)}/download/${format}`;
          return `<button type="button" class="btn btn-success btn-sm" data-download-path="${escapeHtml(path)}" data-download-name="${escapeHtml(`${form.form_code}.${format}`)}">Tải ${format.toUpperCase()}</button>`;
        }).join(" ")
      : "";
    const reviewActions = editable
      ? `<div class="inline-checks" style="margin-top:8px;"><button type="button" class="btn btn-success btn-sm" data-form-action="approve" data-form-id="${escapeHtml(form.form_id)}">Duyệt &amp; tạo DOCX/XLSX</button><button type="button" class="btn btn-secondary btn-sm" data-form-action="reject" data-form-id="${escapeHtml(form.form_id)}">Từ chối</button></div>`
      : downloadButtons;
    return `
      <article class="sub-box" data-operational-form="${escapeHtml(form.form_id)}">
        <div class="sub-box-header">
          <strong>${escapeHtml(form.form_code)} — ${escapeHtml(form.form_title)}</strong>
          <span class="pill ${form.status === "approved" ? "pill-ok" : form.status === "rejected" ? "pill-danger" : "pill-info"}">${escapeHtml(form.status === "approved" ? "Đã duyệt" : form.status === "rejected" ? "Từ chối" : "Chờ duyệt")}</span>
        </div>
        <div class="hint-text">Nguồn: ${escapeHtml(form.source_doc_code)} — ${escapeHtml(form.source_doc_title)} · ${escapeHtml(form.source_section || "Danh mục biểu mẫu")}</div>
        <div class="hint-text">${escapeHtml(form.source_excerpt || "")}</div>
        <div class="grid-2" style="margin-top:8px;">
          <label class="field">Mã biểu mẫu<input type="text" data-form-code value="${escapeHtml(form.form_code)}" ${editable ? "" : "disabled"} /></label>
          <label class="field">Tên biểu mẫu<input type="text" data-form-title value="${escapeHtml(form.form_title)}" ${editable ? "" : "disabled"} /></label>
          <label class="field">Bộ phận lưu<input type="text" data-form-department value="${escapeHtml(form.responsible_department || "")}" ${editable ? "" : "disabled"} /></label>
          <label class="field">Thời hạn lưu<input type="text" data-form-retention value="${escapeHtml(form.retention_period || "")}" ${editable ? "" : "disabled"} /></label>
        </div>
        <label class="field" style="margin-top:8px;">Các trường dữ liệu — mỗi dòng là một trường<textarea rows="5" data-form-fields ${editable ? "" : "disabled"}>${escapeHtml(fieldLines)}</textarea></label>
        ${editable ? '<div class="hint-text">Các trường mặc định là gợi ý chung, không được trích nguyên văn từ quy trình; hãy chỉnh/xác nhận trước khi duyệt.</div>' : ""}
        ${form.reviewer_note ? `<div class="hint-text">Ghi chú duyệt: ${escapeHtml(form.reviewer_note)}</div>` : ""}
        ${reviewActions}
      </article>`;
  }).join("");
}

async function runStep1Plan() {
  const btn = document.getElementById("btnRunPlan");
  btn.disabled = true;
  btn.textContent = "Đang đọc cây Google Drive & lập kế hoạch IMS...";
  try {
    const profile = collectProfileFromForm();
    const res = await api("/api/v1/plan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ profile, session_id: state.activeSessionId }),
    });
    if (res.validation_errors && res.validation_errors.length) {
      alert("Thiếu thông tin:\n- " + res.validation_errors.join("\n- "));
      return;
    }
    state.activeTaskId = res.task_id;
    state.activePlan = res.master_plan;
    renderHitlPlan(res.task_id, res.master_plan, []);
    window.ISOLiveTopology?.connect(res.task_id, { view: "iso_pipeline", autoOpen: false });
    await refreshSessionList(state.activeSessionId);
  } catch (err) {
    alert("Lỗi lập kế hoạch HITL #1: " + err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = "Bước 1 — Đọc cây Drive & Lập kế hoạch tích hợp (HITL #1)";
  }
}

async function runStep2PerDocExecution() {
  if (!state.activeTaskId || !state.activePlan) return;
  const btn = document.getElementById("btnApproveExecute");
  const wrap = document.getElementById("progressBarWrap");
  const fill = document.getElementById("progressBarFill");
  const text = document.getElementById("progressText");

  const checkedCodes = new Set(
    Array.from(document.querySelectorAll(".plan-doc-check:checked")).map((cb) => cb.value)
  );
  const allDocs = state.activePlan.documents || [];
  const docs = checkedCodes.size > 0 ? allDocs.filter((d) => checkedCodes.has(d.doc_code)) : [];
  if (docs.length === 0) {
    alert("Vui lòng tích chọn ít nhất 1 tài liệu trong bảng HITL #1 để xuất.");
    return;
  }

  btn.disabled = true;
  wrap.classList.remove("hidden");
  fill.style.width = "0%";
  window.ISOLiveTopology?.connect(state.activeTaskId, { view: "iso_pipeline", autoOpen: false });

  let completed = 0;

  try {
    for (const d of docs) {
      const cell = document.getElementById(`doc-status-${d.doc_code}`);
      if (cell) cell.textContent = d.action === "CLONE_TEMPLATE" ? "Đang clone & sửa mẫu..." : "Đang soạn & QA...";
      text.textContent = `Đang sản xuất ${completed + 1}/${docs.length}: ${d.doc_code} — ${d.doc_title}...`;

      const res = await api(`/api/v1/execute/${state.activeTaskId}/doc/${encodeURIComponent(d.doc_code)}`, {
        method: "POST",
      });
      completed += 1;
      const pct = Math.round((completed / docs.length) * 100);
      fill.style.width = `${pct}%`;

      if (cell) {
        const qaOk = res.qa_report && res.qa_report.passed;
        const warnCount = ((res.qa_report && res.qa_report.issues) || []).length;
        const badge = qaOk ? "QA Đạt" : `Cảnh báo (${warnCount})`;
        const dlPath = `/api/v1/download/${encodeURIComponent(state.activeTaskId)}/doc/${encodeURIComponent(d.doc_code)}`;
        cell.outerHTML = `<button type="button" class="btn btn-success btn-sm" data-download-path="${escapeHtml(dlPath)}" data-download-name="${escapeHtml(`${d.doc_code}.docx`)}">Tải .docx (${escapeHtml(badge)})</button>`;
      }
    }

    text.textContent = `Hoàn tất ${completed}/${docs.length} tài liệu Word chuẩn TCVN 6909:2001 và đã lưu bền vững vào DB!`;
    const zipBtn = document.getElementById("btnDownloadZip");
    const zipPath = `/api/v1/download/${encodeURIComponent(state.activeTaskId)}/bundle.zip`;
    zipBtn.dataset.downloadPath = zipPath;
    zipBtn.dataset.downloadName = `${state.activeTaskId}_Bo_Ho_So_ISO.zip`;
    zipBtn.classList.remove("hidden");
    await openSession(state.activeSessionId, true);
  } catch (err) {
    alert("Lỗi khi xuất tài liệu: " + err.message);
  } finally {
    btn.disabled = false;
  }
}

async function generateOperationalForms() {
  if (!state.activeTaskId) return;
  const button = document.getElementById("btnGenerateOperationalForms");
  const status = document.getElementById("hitl3Status");
  button.disabled = true;
  status.textContent = "Đang lấy danh mục biểu mẫu từ tài liệu QA đạt...";
  window.ISOLiveTopology?.connect(state.activeTaskId, { view: "iso_pipeline", autoOpen: false });
  try {
    const result = await api(`/api/v1/forms/${encodeURIComponent(state.activeTaskId)}/drafts`, {
      method: "POST",
    });
    renderOperationalForms(result.forms || []);
    status.textContent = `Đã nạp ${result.forms.length} bản nháp. Hãy rà soát nguồn và trường dữ liệu trước khi duyệt.`;
  } catch (err) {
    status.textContent = `Không thể tạo bản nháp: ${err.message}`;
  } finally {
    button.disabled = false;
  }
}

async function submitOperationalFormReview(button) {
  const card = button.closest("[data-operational-form]");
  const formId = card && card.dataset.operationalForm;
  if (!formId || !state.activeTaskId) return;
  const decision = button.dataset.formAction;
  const original = state.operationalForms.find((form) => form.form_id === formId);
  const originalFields = original ? original.fields || [] : [];
  const fields = card.querySelector("[data-form-fields]").value
    .split(/\r?\n/)
    .map((field_name) => field_name.trim())
    .filter(Boolean)
    .map((field_name, index) => {
      const prior = originalFields.find((field) => field.field_name === field_name) || originalFields[index];
      return {
        ...(prior || {}),
        field_name,
        field_type: (prior && prior.field_type) || "text",
        needs_confirmation: true,
      };
    });
  const payload = {
    decision,
    form_code: card.querySelector("[data-form-code]").value.trim(),
    form_title: card.querySelector("[data-form-title]").value.trim(),
    responsible_department: card.querySelector("[data-form-department]").value.trim(),
    retention_period: card.querySelector("[data-form-retention]").value.trim(),
    fields,
  };
  button.disabled = true;
  try {
    const result = await api(
      `/api/v1/forms/${encodeURIComponent(state.activeTaskId)}/${encodeURIComponent(formId)}/review`,
      {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      }
    );
    state.operationalForms = state.operationalForms.map((form) =>
      form.form_id === formId ? result.form : form
    );
    renderOperationalForms(state.operationalForms);
  } catch (err) {
    alert(`Không thể cập nhật HITL #3: ${err.message}`);
    button.disabled = false;
  }
}

async function approveAllOperationalForms() {
  if (!state.activeTaskId) return;
  const pending = (state.operationalForms || []).filter((f) => f.status === "pending_review");
  if (!pending.length) return;
  if (!window.confirm(`Xác nhận duyệt hàng loạt tất cả ${pending.length} biểu mẫu đang chờ và tạo sẵn file Word (.docx) + Excel (.xlsx)?`)) {
    return;
  }
  const btn = document.getElementById("btnApproveAllOperationalForms");
  const status = document.getElementById("hitl3Status");
  const overrides = {};
  document.querySelectorAll("#hitl3FormList [data-operational-form]").forEach((card) => {
    const formId = card.dataset.operationalForm;
    const orig = pending.find((f) => f.form_id === formId);
    if (!orig) return;
    const origFields = orig.fields || [];
    const fields = card.querySelector("[data-form-fields]").value
      .split(/\r?\n/)
      .map((field_name) => field_name.trim())
      .filter(Boolean)
      .map((field_name, index) => {
        const prior = origFields.find((fld) => fld.field_name === field_name) || origFields[index];
        return { ...(prior || {}), field_name, field_type: (prior && prior.field_type) || "text", needs_confirmation: true };
      });
    overrides[formId] = {
      form_code: card.querySelector("[data-form-code]").value.trim(),
      form_title: card.querySelector("[data-form-title]").value.trim(),
      responsible_department: card.querySelector("[data-form-department]").value.trim(),
      retention_period: card.querySelector("[data-form-retention]").value.trim(),
      fields,
    };
  });
  if (btn) {
    btn.disabled = true;
    btn.textContent = "Đang duyệt & xuất DOCX/XLSX...";
  }
  if (status) status.textContent = `Đang duyệt hàng loạt ${pending.length} biểu mẫu HITL #3...`;
  try {
    const result = await api(`/api/v1/forms/${encodeURIComponent(state.activeTaskId)}/approve-all`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reviewer_note: "Duyệt hàng loạt từ Web HITL #3", overrides }),
    });
    renderOperationalForms(result.forms || []);
    if (status) {
      const skipNote = result.skipped_count ? ` (bỏ qua ${result.skipped_count} biểu mẫu lỗi/trùng mã)` : "";
      status.textContent = `Đã duyệt hàng loạt ${result.approved_count} biểu mẫu và tạo sẵn file Word (.docx) + Excel (.xlsx)${skipNote}.`;
    }
  } catch (err) {
    if (status) status.textContent = `Lỗi duyệt hàng loạt HITL #3: ${err.message}`;
    alert(`Không thể duyệt hàng loạt HITL #3: ${err.message}`);
    renderOperationalForms(state.operationalForms);
  }
}

/* ============================================================================
 * 4. KNOWLEDGE HUB (DRIVE TREE, 6 BUCKETS RAG, SKILLS & LONG-TERM MEMORY)
 * ============================================================================ */

let cachedBucketEntries = [];

async function loadChatBucketChips() {
  const bucketsInfo = await api("/api/v1/rag/buckets");
  const chips = document.getElementById("chatBucketChips");
  const entries = Object.entries(bucketsInfo.buckets || {});
  cachedBucketEntries = entries;
  if (!chips) return bucketsInfo;
  chips.innerHTML = "";

  const tierGroups = [
    { label: "Tổng quát:", filter: ([, info]) => (info.tier || "general") === "general" },
    { label: "Chuyên gia:", filter: ([, info]) => info.domain === "delivery" },
    { label: "Sales:", filter: ([, info]) => info.domain === "sales" },
  ];
  for (const grp of tierGroups) {
    const items = entries.filter(grp.filter);
    if (!items.length) continue;
    const tag = document.createElement("span");
    tag.className = "hint-text";
    tag.style.margin = "0 2px 0 6px";
    tag.style.fontWeight = "600";
    tag.textContent = grp.label;
    chips.appendChild(tag);
    for (const [id, info] of items) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `chip ${state.selectedChatBuckets.has(id) ? "selected" : ""}`;
      btn.title = info.name || id;
      btn.textContent = id.replace("kb_", "");
      btn.onclick = () => {
        if (state.selectedChatBuckets.has(id)) {
          state.selectedChatBuckets.delete(id);
          btn.classList.remove("selected");
        } else {
          state.selectedChatBuckets.add(id);
          btn.classList.add("selected");
        }
      };
      chips.appendChild(btn);
    }
  }
  const hsCount = bucketsInfo.taxonomy?.shared_catalogs?.sales_hs_catalog_fts;
  if (typeof hsCount === "number" && hsCount > 0) {
    const hsPill = document.createElement("span");
    hsPill.className = "chip";
    hsPill.style.opacity = "0.75";
    hsPill.style.cursor = "default";
    hsPill.title = "Danh mục Mã HS-code dùng chung (Kiến thức Tổng quát — FTS5)";
    hsPill.textContent = `hs_code (${hsCount})`;
    chips.appendChild(hsPill);
  }
  return bucketsInfo;
}

let _adminUsersCache = [];
let _adminAvailableOrgs = [];

function _buildOrgSelectOptions(selectedCode) {
  const want = String(selectedCode || "").trim().toUpperCase();
  const base = ['<option value="">-- Chưa gán tổ chức --</option>'];
  const seen = new Set();
  for (const o of _adminAvailableOrgs) {
    const code = String(o.org_code || "").trim().toUpperCase();
    if (!code || seen.has(code)) continue;
    seen.add(code);
    base.push(`<option value="${escapeHtml(code)}" ${code === want ? "selected" : ""}>${escapeHtml(code)} — ${escapeHtml(o.org_name || code)}</option>`);
  }
  if (want && !seen.has(want)) {
    base.push(`<option value="${escapeHtml(want)}" selected>${escapeHtml(want)}</option>`);
  }
  return base.join("");
}

async function loadAdminUsersTable() {
  const wrap = document.getElementById("adminUsersTableWrap");
  if (!wrap) return;
  try {
    const data = await api("/api/v1/admin/users");
    const users = data.users || [];
    _adminUsersCache = users;
    _adminAvailableOrgs = Array.isArray(data.available_organizations) ? data.available_organizations : [];
    const newOrgSel = document.getElementById("newUserOrg");
    if (newOrgSel) newOrgSel.innerHTML = _buildOrgSelectOptions(newOrgSel.value);
    if (!users.length) {
      wrap.innerHTML = `<p class="hint-text">Chưa có tài khoản riêng trong DB (đang dùng tài khoản Admin mặc định <code>${escapeHtml(data.env_admin_username || "admin")}</code>).</p>`;
      return;
    }
    const rows = users.map((u) => {
      const toggleTxt = u.is_active ? "Khóa" : "Mở khóa";
      const p = u.permissions || {};
      const tags = [
        p.can_use_chat !== false ? "Chat" : "",
        p.can_use_delivery !== false ? "Delivery" : "",
        p.can_use_sales !== false ? "Sales" : "",
        p.can_export_sales_files !== false ? "Export" : "",
        p.can_handoff_to_delivery !== false ? "Handoff" : "",
        `CK≤${Number(p.max_discount_pct ?? 10)}%`,
      ].filter(Boolean).join(" · ");
      const orgBadge = u.organization_code
        ? `<span class="pill pill-muted">${escapeHtml(u.organization_code)}</span>`
        : `<span class="hint-text">—</span>`;
      return `<tr>
        <td><code>${escapeHtml(u.username)}</code></td>
        <td>${escapeHtml(u.display_name || "—")}</td>
        <td><span class="pill ${u.role === "admin" ? "pill-warn" : "pill-ok"}">${escapeHtml(u.role)}</span></td>
        <td>${orgBadge}</td>
        <td><code>${escapeHtml(u.telegram_user_id || "—")}</code></td>
        <td><span class="hint-text">${escapeHtml(tags)}</span></td>
        <td>${u.is_active ? "Hoạt động" : "Đã khóa"}</td>
        <td>
          <button type="button" class="btn btn-secondary btn-sm btn-usr-perms" data-uid="${escapeHtml(u.user_id)}">Sửa / Quyền</button>
          <button type="button" class="btn btn-secondary btn-sm btn-usr-toggle" data-uid="${escapeHtml(u.user_id)}" data-active="${u.is_active ? "1" : "0"}">${toggleTxt}</button>
          <button type="button" class="btn btn-secondary btn-sm btn-usr-del" data-uid="${escapeHtml(u.user_id)}">Xóa</button>
        </td>
      </tr>`;
    }).join("");
    wrap.innerHTML = `<table class="data-table"><thead><tr><th>Username</th><th>Tên hiển thị</th><th>Vai trò</th><th>Tổ chức</th><th>Telegram ID</th><th>Quyền hạn</th><th>Trạng thái</th><th>Thao tác</th></tr></thead><tbody>${rows}</tbody></table>`;
  } catch (err) {
    wrap.innerHTML = `<p class="hint-text">Không tải được danh sách người dùng: ${escapeHtml(err?.message || err)}</p>`;
  }
}

async function loadKnowledgeTab() {
  if (_currentPrincipal && _currentPrincipal.role !== "admin" && !_currentPrincipal.is_admin) return;
  const [tree, bucketsInfo] = await Promise.all([api("/api/v1/drive/tree"), loadChatBucketChips()]);
  document.getElementById("driveMeta").textContent = `Chế độ: ${tree.mode} • Tổng số nút: ${tree.total_nodes}`;
  document.getElementById("driveTreePre").textContent = tree.ascii_tree || "(Trống)";

  const sel = document.getElementById("ragUploadBucket");
  const syncSel = document.getElementById("driveSyncBucketOverride");
  const entries = Object.entries(bucketsInfo.buckets || {});
  const stats = bucketsInfo.stats || {};
  const optGroups = [
    { label: "1. Kiến thức Tổng quát (Dùng chung)", items: entries.filter(([, i]) => (i.tier || "general") === "general") },
    { label: "2. Nghiệp vụ — Chuyên gia (Delivery)", items: entries.filter(([, i]) => i.domain === "delivery") },
    { label: "3. Nghiệp vụ — Sales", items: entries.filter(([, i]) => i.domain === "sales") },
  ].filter((g) => g.items.length > 0);
  const renderOptGroups = (prefix = "") => optGroups
    .map((g) => `<optgroup label="${escapeHtml(g.label)}">${g.items.map(([id, info]) => `<option value="${id}">${prefix}${id} — ${escapeHtml(info.name)} (${stats[id] || 0} chunks)</option>`).join("")}</optgroup>`)
    .join("");

  sel.innerHTML = renderOptGroups("");

  if (syncSel) {
    syncSel.innerHTML =
      `<option value="">Tự động phân loại khoa học vào các kho (Khuyên dùng)</option>` +
      renderOptGroups("Ép nạp: ");
  }
  const driveMetaEl = document.getElementById("driveMeta");
  const hsCnt = bucketsInfo.taxonomy?.shared_catalogs?.sales_hs_catalog_fts || 0;
  const planned = (bucketsInfo.taxonomy?.planned_domains || []).map((d) => d.label_vi).join(", ");
  if (driveMetaEl) {
    driveMetaEl.textContent = `Chế độ: ${tree.mode} • Tổng nút: ${tree.total_nodes} • HS-code chung: ${hsCnt} đoạn${planned ? ` • Dự kiến: ${planned}` : ""}`;
  }

  await Promise.allSettled([
    loadAdminUsersTable(),
    loadStagingDigest(),
    loadLearningGovernorHub(),
    loadSkillScorecard(),
    loadPythonToolVault(),
    loadCodeAdvisorProposals(),
  ]);
}

function _govStatusBadge(status) {
  const s = String(status || "").toLowerCase();
  if (s === "healthy") return '<span class="pill pill-ok">HEALTHY</span>';
  if (s === "blocked_poisoning") return '<span class="pill pill-danger">ĐÃ CHẶN POISONING</span>';
  if (s === "action_required") return '<span class="pill pill-warn">CẦN DUYỆT</span>';
  return `<span class="pill pill-info">${escapeHtml(status || "—")}</span>`;
}

function _govVerdictBadge(verdict) {
  const v = String(verdict || "").toLowerCase();
  if (v === "reject_auto") return '<span class="pill pill-danger">reject_auto</span>';
  if (v === "approve_recommended") return '<span class="pill pill-ok">approve_recommended</span>';
  if (v === "auto_approved") return '<span class="pill pill-info">auto_approved</span>';
  return `<span class="pill pill-warn">${escapeHtml(verdict || "defer")}</span>`;
}

function renderGovernorVerdicts(report) {
  const box = document.getElementById("govVerdictsBox");
  if (!box || !report) return;
  const verdicts = report.candidate_verdicts || [];
  const pyAudit = report.python_audit || {};
  const ragH = report.rag_health || {};
  const recs = report.recommendations_vi || [];
  const metaBits = [
    `Phiên: <code>${escapeHtml(report.report_id || "—")}</code>`,
    `Nguồn: <code>${escapeHtml(report.trigger_source || "—")}</code>`,
    pyAudit.details_vi ? `Vault: ${escapeHtml(pyAudit.details_vi)}` : "",
    typeof ragH.total_chunks === "number"
      ? `RAG: ${ragH.total_chunks} chunks (FTS5=${ragH.fts5_synced ? "OK" : "LỆCH"}, hash=${((ragH.hash_fallback_ratio || 0) * 100).toFixed(1)}%)`
      : "",
  ].filter(Boolean).join(" &bull; ");

  const rowsHtml = verdicts.length
    ? verdicts.map((v) => {
        const viols = (v.violation_codes || []).length
          ? `<div style="margin-top:2px;"><span class="pill pill-danger">${escapeHtml(v.violation_codes.join(", "))}</span></div>`
          : "";
        const reasons = (v.reasons_vi || []).slice(0, 2).map((r) => escapeHtml(r)).join(" • ");
        return `<tr>
          <td><code>${escapeHtml(v.candidate_id)}</code><br/><span class="hint-text">${escapeHtml(v.entry_type)} → ${escapeHtml(v.target_id || "")}</span></td>
          <td>${_govVerdictBadge(v.verdict)}<br/><span class="hint-text">action=${escapeHtml(v.executed_action || "none")} • ×${escapeHtml(v.occurrence_count || 1)}</span></td>
          <td>${Math.round(Number(v.confidence_score || 0) * 100)}%</td>
          <td>${reasons || "—"}${viols}</td>
        </tr>`;
      }).join("")
    : '<tr><td colspan="4" class="hint-text">Không có ứng viên pending nào trong phiên kiểm duyệt này.</td></tr>';

  const recsHtml = recs.length
    ? `<ul class="clean-list" style="margin-top:6px;">${recs.map((r) => `<li>${escapeHtml(r)}</li>`).join("")}</ul>`
    : "";

  box.innerHTML = `
    <div class="sub-box">
      <div class="sub-box-title">Chi tiết kiểm duyệt SK-18 (${escapeHtml(report.report_id || "")})</div>
      <div class="hint-text" style="margin-bottom:6px;">${metaBits}</div>
      <table class="data-table">
        <thead><tr><th>Ứng viên</th><th>Phán quyết SK-18</th><th>Tin cậy</th><th>Lý do / Mã vi phạm</th></tr></thead>
        <tbody>${rowsHtml}</tbody>
      </table>
      ${recsHtml}
    </div>`;
  box.classList.remove("hidden");
}

async function viewGovernorReportDetail(reportId) {
  const statusEl = document.getElementById("govStatusText");
  try {
    if (statusEl) statusEl.textContent = `Đang tải chi tiết báo cáo ${reportId}...`;
    const res = await api(`/api/v1/learning/governor/reports?report_id=${encodeURIComponent(reportId)}`);
    if (res && res.report) {
      renderGovernorVerdicts(res.report);
      const banner = document.getElementById("govSummaryBanner");
      if (banner && res.report.handoff_summary_vi) {
        banner.textContent = res.report.handoff_summary_vi;
      }
    }
    if (statusEl) statusEl.textContent = "";
  } catch (err) {
    if (statusEl) statusEl.textContent = `Lỗi tải báo cáo ${reportId}: ${err.message}`;
  }
}

async function loadLearningGovernorHub() {
  const scoreEl = document.getElementById("govKpiScore");
  const stEl = document.getElementById("govKpiStatus");
  const statsEl = document.getElementById("govKpiStats");
  const mapsEl = document.getElementById("govKpiMaps");
  const bannerEl = document.getElementById("govSummaryBanner");
  const repWrap = document.getElementById("govReportsTableWrap");
  const mapWrap = document.getElementById("govSlotMapsWrap");
  if (!scoreEl || !repWrap || !mapWrap) return;

  try {
    const [repRes, mapRes] = await Promise.all([
      api("/api/v1/learning/governor/reports?limit=10"),
      api("/api/v1/learning/template-maps?limit=30"),
    ]);
    const reports = repRes.reports || [];
    const maps = mapRes.template_maps || [];
    mapsEl.textContent = String(maps.length);

    if (reports.length) {
      const latest = reports[0];
      scoreEl.textContent = `${latest.governance_score}/100`;
      stEl.innerHTML = _govStatusBadge(latest.status);
      statsEl.textContent = `${latest.reviewed_count} / ${latest.recommended_count} / ${latest.rejected_count}`;
      bannerEl.textContent =
        latest.handoff_summary_vi ||
        `Phiên ${latest.report_id} (${latest.trigger_source}, ${latest.created_at}): ${latest.governance_score}/100.`;

      repWrap.innerHTML = `
        <table class="data-table">
          <thead><tr><th>Mã / Thời gian</th><th>Nguồn</th><th>Điểm</th><th>Rà / KN / Chặn</th><th></th></tr></thead>
          <tbody>
            ${reports.map((r) => `
              <tr>
                <td><code>${escapeHtml(r.report_id)}</code><br/><span class="hint-text">${escapeHtml(String(r.created_at || "").replace("T", " "))}</span></td>
                <td><code>${escapeHtml(r.trigger_source)}</code></td>
                <td><strong>${escapeHtml(r.governance_score)}</strong> ${_govStatusBadge(r.status)}</td>
                <td>${r.reviewed_count} / ${r.recommended_count} / ${r.rejected_count}</td>
                <td><button type="button" class="btn btn-secondary btn-sm btn-gov-detail" data-rid="${escapeHtml(r.report_id)}">Xem</button></td>
              </tr>`).join("")}
          </tbody>
        </table>`;
      repWrap.querySelectorAll(".btn-gov-detail").forEach((b) => {
        b.onclick = () => viewGovernorReportDetail(b.dataset.rid);
      });
    } else {
      scoreEl.textContent = "—";
      stEl.innerHTML = '<span class="pill pill-info">CHƯA CHẠY</span>';
      statsEl.textContent = "0 / 0 / 0";
      bannerEl.textContent = "Chưa có báo cáo SK-18 nào. Bấm «Chạy kiểm duyệt SK-18 ngay» hoặc chờ cron 08:30 hằng ngày.";
      repWrap.innerHTML = '<p class="hint-text">Chưa có lịch sử kiểm toán.</p>';
    }

    if (maps.length) {
      mapWrap.innerHTML = `
        <table class="data-table">
          <thead><tr><th>File mẫu <code>.docx</code></th><th>Slots</th><th>Tái dùng</th><th>Nguồn</th></tr></thead>
          <tbody>
            ${maps.map((m) => `
              <tr>
                <td title="${escapeHtml(m.template_sha256)}">${escapeHtml(m.template_name)}<br/><span class="hint-text">${escapeHtml((m.roles || []).join(", ") || "—")}</span></td>
                <td>${m.mapped_slots}/${m.total_slots}</td>
                <td><strong>${m.hit_count}×</strong></td>
                <td><code>${escapeHtml(m.verified_by)}</code></td>
              </tr>`).join("")}
          </tbody>
        </table>`;
    } else {
      mapWrap.innerHTML = '<p class="hint-text">Chưa có bản đồ slot nào. Sẽ tự học sau khi bạn xuất file <code>.docx</code> ở chế độ Clone (Tab 2) hoặc nạp Edit-Delta bên dưới.</p>';
    }
  } catch (err) {
    bannerEl.textContent = `Không tải được dữ liệu SK-18: ${err.message}`;
  }
}

async function runLearningGovernorNow() {
  const btn = document.getElementById("btnRunLearningGovernor");
  const statusEl = document.getElementById("govStatusText");
  const autoReject = Boolean(document.getElementById("govAutoReject")?.checked);
  const vaultAudit = Boolean(document.getElementById("govVaultAudit")?.checked);

  btn.disabled = true;
  statusEl.textContent = "Đang chạy Agent 13 (SK-18 Learning Governor)...";
  window.ISOLiveTopology?.connect("evolution", { view: "evolution", autoOpen: false });
  try {
    const rep = await api("/api/v1/learning/governor/review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        trigger_source: "web_tab3",
        auto_reject_blocked: autoReject,
        allow_auto_apply_low_risk: false,
        run_vault_audit: vaultAudit,
      }),
    });
    renderGovernorVerdicts(rep);
    statusEl.textContent = `Hoàn tất phiên ${rep.report_id}: điểm ${rep.governance_score}/100 | rà ${rep.reviewed_count} | tự chặn ${rep.rejected_count} (poisoning: ${rep.poisoning_blocked_count}) | khuyến nghị duyệt ${rep.recommended_count}.`;
    await Promise.all([loadStagingDigest(), loadLearningGovernorHub()]);
  } catch (err) {
    statusEl.textContent = `Lỗi chạy SK-18: ${err.message}`;
  } finally {
    btn.disabled = false;
  }
}

async function submitEditDeltaForm(e) {
  e.preventDefault();
  const approvedInput = document.getElementById("edApprovedFile");
  const aiInput = document.getElementById("edAiFile");
  const tplInput = document.getElementById("edSourceTplFile");
  const taskId = (document.getElementById("edTaskId")?.value || "").trim();
  const docCode = (document.getElementById("edDocCode")?.value || "").trim();
  const targetSkill = document.getElementById("edTargetSkill")?.value || "SK-05";
  const companyName = (document.getElementById("edCompanyName")?.value || "").trim();
  const taxCode = (document.getElementById("edTaxCode")?.value || "").trim();
  const statusEl = document.getElementById("editDeltaStatus");
  const resBox = document.getElementById("editDeltaResultBox");
  const btn = document.getElementById("btnSubmitEditDelta");

  const approvedFile = approvedInput?.files?.[0];
  const aiFile = aiInput?.files?.[0];
  if (!approvedFile) {
    statusEl.textContent = "Vui lòng chọn file .docx bạn đã chỉnh tay & duyệt.";
    return;
  }
  if (!aiFile && !(taskId && docCode)) {
    statusEl.textContent = "Vui lòng chọn kèm file .docx AI đã xuất HOẶC nhập đủ cả Task ID và Mã tài liệu.";
    return;
  }

  const fd = new FormData();
  fd.append("approved_file", approvedFile);
  if (aiFile) fd.append("ai_file", aiFile);
  if (tplInput?.files?.[0]) fd.append("source_template_file", tplInput.files[0]);
  fd.append("task_id", taskId);
  fd.append("doc_code", docCode);
  fd.append("target_skill_id", targetSkill);
  if (companyName) fd.append("company_full_name", companyName);
  if (taxCode) fd.append("tax_code", taxCode);

  btn.disabled = true;
  statusEl.textContent = "Đang so sánh diff .docx, ẩn PII và kiểm duyệt qua SK-18...";
  resBox.classList.add("hidden");
  try {
    const res = await api("/api/v1/learning/edit-delta", { method: "POST", body: fd });
    const delta = res.delta || {};
    const diffs = delta.deltas || [];
    const stagedIds = res.staged_candidate_ids || [];
    const blocked = res.blocked_patches || [];
    const smap = res.saved_template_map || {};

    statusEl.textContent = `Hoàn tất Edit-Delta: phát hiện ${delta.changed_slots_count || 0} slot thay đổi | đã lưu ${smap.mapped_slots || 0} slot vào template_slot_maps | đẩy ${stagedIds.length} đề xuất vào hàng chờ | SK-18 chặn ${blocked.length}.`;

    const diffRows = diffs.slice(0, 20).map((d) => `
      <tr>
        <td><code>${escapeHtml(d.slot_id)}</code><br/><span class="hint-text">${escapeHtml(d.change_type || d.inferred_role || "")}</span></td>
        <td class="diff-excerpt">${escapeHtml(d.before_excerpt || "")}</td>
        <td class="diff-excerpt">${escapeHtml(d.after_excerpt || "")}</td>
      </tr>`).join("");

    const badges = [
      smap.template_name ? `<span class="pill pill-ok">Đã cập nhật slot map: ${escapeHtml(smap.template_name)} (${smap.mapped_slots}/${smap.total_slots} slots)</span>` : "",
      stagedIds.length ? `<span class="pill pill-info">Đề xuất chờ duyệt Tab 3: ${escapeHtml(stagedIds.join(", "))}</span>` : "",
      blocked.length ? `<span class="pill pill-danger">SK-18 đã chặn ${blocked.length} mục vi phạm chính sách</span>` : "",
    ].filter(Boolean).join(" ");

    resBox.innerHTML = `
      <div class="sub-box">
        <div class="sub-box-title">Kết quả Edit-Delta (đã tự động ẩn PII)</div>
        ${badges ? `<div style="margin-bottom:8px; display:flex; flex-wrap:wrap; gap:6px;">${badges}</div>` : ""}
        ${diffRows
          ? `<table class="data-table"><thead><tr><th>Slot</th><th>Trước (AI xuất — ẩn PII)</th><th>Sau (Bạn duyệt — ẩn PII)</th></tr></thead><tbody>${diffRows}</tbody></table>`
          : '<p class="hint-text">Hai tệp không có chênh lệch nội dung text đáng kể.</p>'}
      </div>`;
    resBox.classList.remove("hidden");
    await Promise.all([loadStagingDigest(), loadLearningGovernorHub()]);
  } catch (err) {
    statusEl.textContent = `Lỗi Edit-Delta: ${err.message}`;
  } finally {
    btn.disabled = false;
  }
}

function renderUnifiedDiffHtml(diffText) {
  const raw = String(diffText || "").trim();
  if (!raw) return "";
  const lines = raw.split(/\r?\n/).slice(0, 220);
  const body = lines
    .map((line) => {
      let cls = "diff-ctx";
      if (line.startsWith("+++") || line.startsWith("---")) cls = "diff-meta";
      else if (line.startsWith("@@")) cls = "diff-hunk";
      else if (line.startsWith("+")) cls = "diff-add";
      else if (line.startsWith("-")) cls = "diff-del";
      return `<span class="diff-line ${cls}">${escapeHtml(line || " ")}</span>`;
    })
    .join("");
  return `<div class="diff-viewer">${body}</div>`;
}

function _renderShadowBadge(sh) {
  if (!sh || typeof sh.score_before !== "number" || typeof sh.score_after !== "number") return "";
  const delta = typeof sh.delta === "number" ? sh.delta : sh.score_after - sh.score_before;
  const sign = delta >= 0 ? "+" : "";
  const ok = Boolean(sh.passed_gate);
  const cls = ok ? "pill-ok" : "pill-warn";
  const gTxt =
    typeof sh.golden_cases_checked === "number" && sh.golden_cases_checked > 0
      ? ` &bull; Golden ${sh.golden_before_passed ?? "?"}&rarr;${sh.golden_after_passed ?? "?"}/${sh.golden_cases_checked}`
      : "";
  return `<span class="pill ${cls} shadow-ab-badge">Shadow A/B: ${sh.score_before.toFixed(1)} &rarr; ${sh.score_after.toFixed(1)}/100 (${sign}${delta.toFixed(1)})${gTxt}</span>`;
}

function _renderStagingStructuredPreview(it) {
  const et = String(it.entry_type || "rag_fact");
  const p = it.payload && typeof it.payload === "object" ? it.payload : {};

  if (et === "skill_patch") {
    const shBadge = _renderShadowBadge(p.shadow_eval);
    const addition = String(p.markdown_addition || p.proposed_rule || "").trim();
    const fakeDiff = addition
      ? `--- a/skills/${p.target_skill_id || "SK"}.md\n+++ b/skills/${p.target_skill_id || "SK"}.md\n@@ +${p.proposed_section || "SOP"} @@\n` +
        addition
          .split(/\r?\n/)
          .map((l) => `+${l}`)
          .join("\n")
      : "";
    const meta = `Skill đích: <code>${escapeHtml(p.target_skill_id || "—")}</code> &bull; Mục: <strong>${escapeHtml(p.proposed_section || "SOP")}</strong> &bull; Tần suất: <strong>&times;${escapeHtml(String(p.occurrence_count || 1))}</strong>`;
    return `
      <div class="hint-text" style="margin-top:6px;">${meta} ${shBadge}</div>
      ${p.trigger_error_summary ? `<div class="hint-text" style="color:#1e293b;"><strong>Lỗi kích hoạt:</strong> ${escapeHtml(p.trigger_error_summary)}</div>` : ""}
      ${fakeDiff ? renderUnifiedDiffHtml(fakeDiff) : `<div class="hint-text" style="color:#1e293b; white-space:pre-wrap; margin-top:6px;">${escapeHtml(it.synthesized_content)}</div>`}
    `;
  }

  if (et === "skill_compaction") {
    const shBadge = _renderShadowBadge(p.shadow_eval);
    const lineDelta = (Number(p.after_lines) || 0) - (Number(p.before_lines) || 0);
    const tokDelta = (Number(p.after_tokens_est) || 0) - (Number(p.before_tokens_est) || 0);
    const statLine = `Skill: <code>${escapeHtml(p.target_skill_id || p.skill_id || "—")}</code> &bull; Patch: <strong>${p.before_patch_blocks ?? "?"}&rarr;${p.after_patch_blocks ?? "?"}</strong> &bull; Dòng: <strong>${p.before_lines ?? "?"}&rarr;${p.after_lines ?? "?"} (${lineDelta >= 0 ? "+" : ""}${lineDelta})</strong> &bull; Token ước lượng: <strong>~${p.before_tokens_est ?? "?"}&rarr;${p.after_tokens_est ?? "?"} (${tokDelta >= 0 ? "+" : ""}${tokDelta})</strong> &bull; Khử trùng: <strong>${p.duplicates_removed ?? 0}</strong>`;
    const diffHtml = p.unified_diff
      ? `<details class="gov-details" style="margin-top:6px;" open><summary>Xem Unified Diff nén Skill</summary>${renderUnifiedDiffHtml(p.unified_diff)}</details>`
      : "";
    return `<div class="hint-text" style="margin-top:6px;">${statLine} ${shBadge}</div>${diffHtml}`;
  }

  if (et === "tool_upgrade") {
    const ev = p.eval_summary && typeof p.eval_summary === "object" ? p.eval_summary : {};
    const ch = ev.champion || {};
    const cl = ev.challenger || {};
    const wins = Array.isArray(p.winning_criteria) ? p.winning_criteria : [];
    const winPills = wins.map((w) => `<span class="pill pill-ok">${escapeHtml(w)}</span>`).join(" ");
    const hasBench = Object.keys(ch).length > 0 || Object.keys(cl).length > 0;
    const fmtNum = (v, unit = "") => (typeof v === "number" ? `${v.toFixed(1)}${unit}` : escapeHtml(String(v ?? "—")));
    const fmtPct = (v) => (typeof v === "number" ? `${Math.round(v * 100)}%` : "—");
    const benchTable = hasBench
      ? `<table class="data-table mini-bench-table" style="margin-top:6px;">
          <thead><tr><th>Phiên bản</th><th>Pass Rate</th><th>p50 (ms)</th><th>p95 (ms)</th><th>AST LOC</th><th>AST Complexity</th></tr></thead>
          <tbody>
            <tr><td><strong>Champion v${escapeHtml(String(p.from_version ?? "?"))}</strong></td><td>${fmtPct(ch.pass_rate)}</td><td>${fmtNum(ch.p50_ms)}</td><td>${fmtNum(ch.p95_ms)}</td><td>${escapeHtml(String(ch.ast_loc ?? "—"))}</td><td>${escapeHtml(String(ch.ast_complexity ?? "—"))}</td></tr>
            <tr class="bench-winner"><td><strong>Challenger v${escapeHtml(String(p.candidate_version ?? "?"))}</strong></td><td>${fmtPct(cl.pass_rate)}</td><td>${fmtNum(cl.p50_ms)}</td><td>${fmtNum(cl.p95_ms)}</td><td>${escapeHtml(String(cl.ast_loc ?? "—"))}</td><td>${escapeHtml(String(cl.ast_complexity ?? "—"))}</td></tr>
          </tbody>
        </table>`
      : "";
    const diffHtml = p.unified_diff
      ? `<details class="gov-details" style="margin-top:6px;"><summary>Xem Unified Diff nâng cấp Python Tool</summary>${renderUnifiedDiffHtml(p.unified_diff)}</details>`
      : "";
    return `
      <div class="hint-text" style="margin-top:6px;">Tool: <code>${escapeHtml(p.tool_name || "—")}</code> &bull; Phiên bản: <strong>v${escapeHtml(String(p.from_version ?? "?"))} &rarr; v${escapeHtml(String(p.candidate_version ?? "?"))}</strong> (${escapeHtml(p.role || "challenger")}) ${winPills}</div>
      ${p.change_reason ? `<div class="hint-text" style="color:#1e293b;"><strong>Lý do:</strong> ${escapeHtml(p.change_reason)}</div>` : ""}
      ${benchTable}
      ${diffHtml}
    `;
  }

  return `<div class="hint-text" style="color:#1e293b; white-space:pre-wrap; margin-top:6px;">${escapeHtml(it.synthesized_content)}</div>`;
}

async function loadStagingDigest() {
  try {
    const digest = await api("/api/v1/staging/digest?warn_before_hours=48");
    const banner = document.getElementById("stagingAlertBanner");
    const tabBtn = document.getElementById("tabBtnKnowledge");

    if (tabBtn) {
      tabBtn.textContent = digest.total_pending > 0
        ? `3. Admin zone (${digest.total_pending})`
        : "3. Admin zone";
    }

    // Duyệt tay thầm lặng cho bản vá Skill — luôn ẩn thanh cảnh báo spam ở đầu trang
    if (banner) {
      banner.classList.add("hidden");
    }

    const metaEl = document.getElementById("stagingDigestMeta");
    const listEl = document.getElementById("stagingReviewList");
    if (!metaEl || !listEl) return;

    if (!digest.items || !digest.items.length) {
      metaEl.textContent =
        "Hiện không có đề xuất vá Skill (SK-15), nén Skill (SKC), nâng cấp Python Tool (SK-19) hay mục tri thức tạm nào chờ duyệt. Trí nhớ hội thoại vẫn tự động lưu thẳng vào Trí nhớ Dài hạn (Tab 4).";
      listEl.innerHTML = "";
      return;
    }

    metaEl.textContent =
      `Hiện có ${digest.total_pending} đề xuất chờ duyệt thủ công trong Diff Studio (không bao giờ tự ghi đè Champion hay skills/*.md).`;

    const bucketOpts = cachedBucketEntries.length
      ? cachedBucketEntries
      : [
          ["kb_iso_standards", { name: "Kho 1: Tiêu chuẩn ISO/HACCP" }],
          ["kb_productivity_tools", { name: "Kho 2: Công cụ NSCL" }],
          ["kb_conformity_regulations", { name: "Kho 3: Hợp chuẩn / Hợp quy" }],
          ["kb_training_audit", { name: "Kho 4: Đào tạo & Đánh giá nội bộ" }],
          ["kb_doc_control_and_ims", { name: "Kho 5: Kiểm soát TL & Tích hợp IMS" }],
          ["kb_formatting_tcvn6909", { name: "Kho 6: Chuẩn TCVN 6909:2001" }],
          ["kb_vietnam_laws", { name: "Kho 7: Văn bản Pháp luật Việt Nam" }],
        ];

    listEl.innerHTML = digest.items
      .map((it) => {
        const et = String(it.entry_type || "rag_fact");
        const isSkillPatch = et === "skill_patch";
        const isSkillComp = et === "skill_compaction";
        const isToolUp = et === "tool_upgrade";
        const lockBucket = isSkillPatch || isSkillComp || isToolUp;

        let typePill = `<span class="pill pill-info">TRI THỨC RAG</span>`;
        if (isSkillPatch) typePill = `<span class="pill pill-warn">SKILL PATCH (SK-15)</span>`;
        else if (isSkillComp) typePill = `<span class="pill pill-purple">SKILL COMPACTION</span>`;
        else if (isToolUp) typePill = `<span class="pill pill-ok">TOOL UPGRADE (SK-19)</span>`;

        const expPill = it.expiring_soon
          ? `<span class="pill pill-danger">SẮP HẾT HẠN — còn ${it.hours_remaining}h</span>`
          : `<span class="pill pill-info">Còn ${it.days_remaining} ngày (${it.hours_remaining}h)</span>`;

        let bSelHtml = "";
        if (isSkillPatch || isSkillComp) {
          bSelHtml = `<option value="skill_evolution" selected>Thư viện Skills (Backup _history/ + Khóa Frontmatter)</option>`;
        } else if (isToolUp) {
          bSelHtml = `<option value="python_tool_vault" selected>Python Tool Vault (Promote Champion + Lưu Archived)</option>`;
        } else {
          bSelHtml = bucketOpts
            .map(([bid, binfo]) => `<option value="${bid}" ${bid === it.suggested_bucket ? "selected" : ""}>${bid} — ${escapeHtml(binfo.name)}</option>`)
            .join("");
        }

        let approveLabel = "Lưu vĩnh viễn vào Kho RAG";
        if (isSkillPatch) approveLabel = "Duyệt vá Skill (tự backup _history/)";
        else if (isSkillComp) approveLabel = "Duyệt nén Skill (tự backup _history/)";
        else if (isToolUp) approveLabel = "Promote thành Champion mới";

        return `
          <div class="staging-item-box ${it.expiring_soon ? "urgent" : ""}" data-cid="${escapeHtml(it.candidate_id)}">
            <div class="staging-item-head">
              <div>
                ${typePill} <strong>[${escapeHtml(it.candidate_id)}] ${escapeHtml(it.title)}</strong>
                <div class="hint-text">Phân loại: <strong>${escapeHtml(it.category_label)}</strong> &bull; Độ tin cậy: ${Math.round(it.confidence_score * 100)}% &bull; Phiên: <code>${escapeHtml(it.session_id)}</code></div>
              </div>
              <div>${expPill}</div>
            </div>
            ${_renderStagingStructuredPreview(it)}
            <div class="staging-item-controls">
              <label class="label-small">${lockBucket ? "Đích áp dụng:" : "Kho RAG đích:"}</label>
              <select class="stg-bucket" aria-label="${lockBucket ? "Đích áp dụng" : "Kho RAG đích"}" ${lockBucket ? "disabled" : ""}>${bSelHtml}</select>
              <label class="label-small">Quyết định:</label>
              <select class="stg-decision" aria-label="Quyết định duyệt">
                <option value="skip">Để lại xem sau</option>
                <option value="approve">${approveLabel}</option>
                <option value="reject">Không lưu (Loại bỏ)</option>
              </select>
            </div>
          </div>`;
      })
      .join("");
  } catch (_) {}
}

/* ============================================================================
 * PHA 4 GOVERNANCE STUDIO: SKILL SCORECARD, PYTHON VAULT v2, SK-20 CODE ADVISOR
 * ============================================================================ */

function _gradeBadge(grade) {
  const g = String(grade || "").toLowerCase();
  if (g === "healthy") return '<span class="pill pill-ok">healthy</span>';
  if (g === "compaction_due") return '<span class="pill pill-purple">compaction_due</span>';
  if (g === "needs_tuning") return '<span class="pill pill-danger">needs_tuning</span>';
  if (g === "watch") return '<span class="pill pill-warn">watch</span>';
  return `<span class="pill pill-info">${escapeHtml(g || "insufficient_data")}</span>`;
}

async function loadSkillScorecard() {
  const wrap = document.getElementById("skillScorecardTableWrap");
  const statusEl = document.getElementById("scorecardStatus");
  if (!wrap) return;
  try {
    const res = await api("/api/v1/learning/skills/scorecard?trace_limit=200");
    const docRate = typeof res.global_first_pass_qa_rate_per_doc === "number" ? res.global_first_pass_qa_rate_per_doc : res.global_first_pass_qa_rate;
    const finalDocRate = typeof res.global_final_pass_qa_rate_per_doc === "number" ? res.global_final_pass_qa_rate_per_doc : 1.0;
    const roundRate = typeof res.global_first_pass_qa_rate === "number" ? res.global_first_pass_qa_rate : 1.0;
    const docCnt = Number(res.qa_docs_count || 0);
    const roundCnt = Number(res.qa_samples || 0);
    const elT = document.getElementById("scKpiTaskFp");
    const elR = document.getElementById("scKpiRoundFp");
    const elRet = document.getElementById("scKpiRetry");
    const elC = document.getElementById("scKpiCompact");
    if (elT) elT.textContent = docCnt > 0 ? `${(docRate * 100).toFixed(1)}% (${docCnt} doc · final ${(finalDocRate * 100).toFixed(0)}%)` : "Chưa có QA";
    if (elR) elR.textContent = roundCnt > 0 ? `${(roundRate * 100).toFixed(1)}% (${roundCnt} vòng)` : "Chưa có QA";
    if (elRet) elRet.textContent = `${Number(res.global_avg_retry_count || 0).toFixed(2)} / ${res.traces_analyzed || 0}`;
    if (elC) elC.textContent = String(res.compaction_due_count || 0);

    const rows = (res.skills || [])
      .map((s) => {
        const qaCell = s.qa_samples > 0
          ? `${(Number(s.first_pass_qa_rate_per_doc ?? s.first_pass_qa_rate) * 100).toFixed(0)}% doc · ${(Number(s.first_pass_qa_rate) * 100).toFixed(0)}% round`
          : "—";
        const patchCell = `${s.patch_approved_count || 0}/${s.patch_rejected_count || 0}/${s.patch_pending_count || 0}`;
        return `
          <tr>
            <td><code>${escapeHtml(s.skill_id)}</code> <span class="hint-text">v${escapeHtml(s.skill_version || "1.0.0")}</span></td>
            <td>${escapeHtml(s.name)}</td>
            <td>${s.line_count || 0} dòng (${s.patch_blocks_count || 0} patch)</td>
            <td>${qaCell}</td>
            <td>${patchCell}</td>
            <td>${_gradeBadge(s.health_grade)}</td>
            <td class="inline-checks">
              <button type="button" class="btn btn-secondary btn-sm btn-sk-compact" data-sid="${escapeHtml(s.skill_id)}">Compact</button>
              <button type="button" class="btn btn-secondary btn-sm btn-sk-history" data-sid="${escapeHtml(s.skill_id)}">Lịch sử (${s.history_count || 0})</button>
            </td>
          </tr>`;
      })
      .join("");
    wrap.innerHTML = `<table class="data-table"><thead><tr><th>Skill</th><th>Tên</th><th>Kích thước</th><th>First-pass QA</th><th>Patch (A/R/P)</th><th>Trạng thái</th><th>Thao tác</th></tr></thead><tbody>${rows}</tbody></table>`;
    if (statusEl) statusEl.textContent = `Đã tải Scorecard ${res.total_skills || 0} Skills (${res.traces_analyzed || 0} traces gần nhất).`;
  } catch (err) {
    if (statusEl) statusEl.textContent = `Không tải được Scorecard: ${err.message}`;
  }
}

async function saveSkillScorecardSnapshot() {
  const btn = document.getElementById("btnSnapshotScorecard");
  const statusEl = document.getElementById("scorecardStatus");
  if (btn) btn.disabled = true;
  try {
    const res = await api("/api/v1/learning/skills/scorecard/snapshot?trace_limit=200", { method: "POST" });
    if (statusEl) statusEl.textContent = `Đã lưu snapshot ${res.saved_snapshots_count || 0}/${res.total_skills || 0} Skills vào skill_metrics_snapshots.`;
    await loadSkillScorecard();
  } catch (err) {
    if (statusEl) statusEl.textContent = `Lỗi lưu snapshot: ${err.message}`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function compactSkillNow(skillId) {
  const statusEl = document.getElementById("scorecardStatus");
  if (statusEl) statusEl.textContent = `Đang kiểm toán nén Skill ${skillId}...`;
  try {
    const res = await api(`/api/v1/learning/skills/${encodeURIComponent(skillId)}/compact`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ force: false, stage_to_hitl: true }),
    });
    if (statusEl) statusEl.textContent = res.summary_vi || `Hoàn tất kiểm toán nén ${skillId} (${res.decision}).`;
    if (res.staged_candidate_id) await loadStagingDigest();
  } catch (err) {
    if (statusEl) statusEl.textContent = `Lỗi nén ${skillId}: ${err.message}`;
  }
}

async function openSkillHistory(skillId) {
  const drawer = document.getElementById("skillHistoryDrawer");
  if (!drawer) return;
  drawer.classList.remove("hidden");
  drawer.innerHTML = `<div class="hint-text">Đang tải lịch sử backup <code>${escapeHtml(skillId)}</code>...</div>`;
  try {
    const res = await api(`/api/v1/learning/skills/${encodeURIComponent(skillId)}/history?limit=15`);
    const backups = res.backups || [];
    const clusters = res.failure_clusters || [];
    const bHtml = backups.length
      ? backups
          .map((b) => {
            const fname = b.filename || b.backup_filename || "";
            return `<tr><td><code>${escapeHtml(fname)}</code></td><td>${escapeHtml(b.modified_at || b.created_at || "—")}</td><td>${escapeHtml(String(b.size_bytes || "—"))} B</td><td><button type="button" class="btn btn-secondary btn-sm btn-sk-rollback" data-sid="${escapeHtml(skillId)}" data-backup="${escapeHtml(fname)}">Rollback bản này</button></td></tr>`;
          })
          .join("")
      : `<tr><td colspan="4" class="hint-text">Chưa có bản backup trong <code>skills/_history/</code> (tự tạo khi duyệt bản vá Skill đầu tiên).</td></tr>`;
    const cHtml = clusters.length
      ? `<ul class="clean-list">${clusters.map((c) => `<li><code>${escapeHtml(c.status)}</code> (&times;${c.occurrence_count}) — ${escapeHtml(c.sample_error || c.normalized_signature)}</li>`).join("")}</ul>`
      : `<div class="hint-text">Không có cụm lỗi QA đang gom cho <code>${escapeHtml(skillId)}</code>.</div>`;
    drawer.innerHTML = `
      <div class="sub-box-header">
        <strong>Lịch sử &amp; Rollback 1 chạm: <code>${escapeHtml(skillId)}</code></strong>
        <button type="button" class="btn btn-secondary btn-sm btn-close-drawer" data-target="skillHistoryDrawer">Đóng</button>
      </div>
      <table class="data-table"><thead><tr><th>Tệp backup (_history/)</th><th>Thời điểm</th><th>Kích thước</th><th>Khôi phục</th></tr></thead><tbody>${bHtml}</tbody></table>
      <div style="margin-top:8px;"><strong>Cụm lỗi QA (${clusters.length}):</strong>${cHtml}</div>
    `;
  } catch (err) {
    drawer.innerHTML = `<div class="hint-text">Lỗi tải lịch sử ${escapeHtml(skillId)}: ${escapeHtml(err.message)}</div>`;
  }
}

async function rollbackSkillNow(skillId, backupFilename) {
  const statusEl = document.getElementById("scorecardStatus");
  if (!confirm(`Khôi phục ${skillId} về bản backup '${backupFilename}'? Hệ thống sẽ tự lưu bản pre_rollback trước khi ghi.`)) return;
  try {
    const res = await api(`/api/v1/learning/skills/${encodeURIComponent(skillId)}/rollback`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ backup_filename: backupFilename, reason: "Tab 3 1-click rollback" }),
    });
    if (statusEl) statusEl.textContent = `Đã rollback ${skillId} thành công (${res.restored_from || backupFilename}).`;
    await Promise.allSettled([loadSkillScorecard(), openSkillHistory(skillId)]);
  } catch (err) {
    if (statusEl) statusEl.textContent = `Lỗi rollback ${skillId}: ${err.message}`;
  }
}

async function loadPythonToolVault() {
  const wrap = document.getElementById("pyVaultTableWrap");
  const statusEl = document.getElementById("pyVaultStatus");
  if (!wrap) return;
  try {
    const res = await api("/api/v1/tools/python-vault");
    const tools = res.tools || [];
    const verified = tools.filter((t) => String(t.status || "").toLowerCase() === "verified").length;
    const quar = tools.filter((t) => String(t.status || "").toLowerCase() === "quarantined").length;
    const totRuns = tools.reduce((acc, t) => acc + Number(t.usage_count || 0), 0);
    const totFails = tools.reduce((acc, t) => acc + Number(t.failure_count || 0), 0);
    const elTot = document.getElementById("pvKpiTotal");
    const elVer = document.getElementById("pvKpiVerified");
    const elQ = document.getElementById("pvKpiQuarantined");
    const elR = document.getElementById("pvKpiRuns");
    if (elTot) elTot.textContent = String(tools.length);
    if (elVer) elVer.textContent = String(verified);
    if (elQ) elQ.textContent = String(quar);
    if (elR) elR.textContent = `${totRuns} / ${totFails}`;

    const rows = tools
      .map((t) => {
        const st = String(t.status || "verified").toLowerCase();
        const stPill = st === "verified" ? '<span class="pill pill-ok">verified</span>' : `<span class="pill pill-danger">${escapeHtml(st)}</span>`;
        return `
          <tr>
            <td><code>${escapeHtml(t.tool_name)}</code></td>
            <td>v${escapeHtml(String(t.version || 1))}</td>
            <td>${stPill}</td>
            <td>${escapeHtml(t.category || "iso")}</td>
            <td>${Number(t.usage_count || 0)} chạy · ${Number(t.failure_count || 0)} lỗi</td>
            <td class="inline-checks">
              <button type="button" class="btn btn-secondary btn-sm btn-pv-versions" data-tool="${escapeHtml(t.tool_name)}">Phiên bản &amp; Lỗi</button>
              <button type="button" class="btn btn-secondary btn-sm btn-pv-rollback" data-tool="${escapeHtml(t.tool_name)}">Rollback</button>
            </td>
          </tr>`;
      })
      .join("");
    wrap.innerHTML = tools.length
      ? `<table class="data-table"><thead><tr><th>Tool</th><th>Ver</th><th>Trạng thái</th><th>Nhóm</th><th>Vận hành</th><th>Thao tác</th></tr></thead><tbody>${rows}</tbody></table>`
      : `<div class="hint-text">Chưa có Python tool nào trong Vault.</div>`;
    if (statusEl) statusEl.textContent = `Vault hiện có ${tools.length} tool (${verified} verified, ${quar} quarantined).`;
  } catch (err) {
    if (statusEl) statusEl.textContent = `Không tải được Python Tool Vault: ${err.message}`;
  }
}

async function verifyAllPythonTools() {
  const btn = document.getElementById("btnVerifyAllPyVault");
  const statusEl = document.getElementById("pyVaultStatus");
  if (btn) btn.disabled = true;
  if (statusEl) statusEl.textContent = "Đang chạy hồi quy AST + Sandbox toàn bộ Python Tool Vault...";
  try {
    const res = await api("/api/v1/tools/python-vault/verify-all", { method: "POST" });
    if (statusEl) statusEl.textContent = `Verify All: ${res.passed_tools ?? "?"}/${res.total_tools ?? "?"} tool đạt 100% test (healthy=${res.healthy ? "true" : "false"}).`;
    await loadPythonToolVault();
  } catch (err) {
    if (statusEl) statusEl.textContent = `Lỗi Verify All: ${err.message}`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function sweepPythonRepairs() {
  const btn = document.getElementById("btnSweepPyRepairs");
  const statusEl = document.getElementById("pyVaultStatus");
  if (btn) btn.disabled = true;
  if (statusEl) statusEl.textContent = "SK-19 đang quét tool lỗi/quarantined (tối đa 2 lượt/tool/ngày)...";
  try {
    const res = await api("/api/v1/tools/python-vault/sweep-repairs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ only_quarantined: false, enable_llm: false, stage_to_hitl: true }),
    });
    if (statusEl) statusEl.textContent = `SK-19 sweep xong: kiểm tra ${res.inspected_count ?? res.candidates_checked ?? 0} tool, đẩy Staging ${res.staged_count ?? 0} đề xuất.`;
    await Promise.allSettled([loadPythonToolVault(), loadStagingDigest()]);
  } catch (err) {
    if (statusEl) statusEl.textContent = `Lỗi sweep SK-19: ${err.message}`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function openPyToolVersions(toolName) {
  const drawer = document.getElementById("pyVaultDetailDrawer");
  if (!drawer) return;
  drawer.classList.remove("hidden");
  drawer.innerHTML = `<div class="hint-text">Đang tải lịch sử phiên bản <code>${escapeHtml(toolName)}</code>...</div>`;
  try {
    const res = await api(`/api/v1/tools/python-vault/${encodeURIComponent(toolName)}/versions?limit=15&failure_limit=10`);
    const vers = res.versions || [];
    const fails = res.failures || [];
    const vHtml = vers.length
      ? vers
          .map((v) => {
            const canRb = v.role === "archived" && Number(v.pass_rate || 0) >= 1.0;
            const rbBtn = canRb
              ? `<button type="button" class="btn btn-secondary btn-sm btn-pv-rollback" data-tool="${escapeHtml(toolName)}" data-ver="${escapeHtml(String(v.version))}">Rollback v${escapeHtml(String(v.version))}</button>`
              : "—";
            return `<tr><td>v${escapeHtml(String(v.version))}</td><td><code>${escapeHtml(v.role || "")}</code></td><td>${Math.round(Number(v.pass_rate || 0) * 100)}%</td><td>${typeof v.p50_ms === "number" ? v.p50_ms.toFixed(1) : "—"} ms</td><td>${escapeHtml(String(v.ast_loc ?? "—"))} / CC ${escapeHtml(String(v.ast_complexity ?? "—"))}</td><td>${escapeHtml(v.change_reason || "")}</td><td>${rbBtn}</td></tr>`;
          })
          .join("")
      : `<tr><td colspan="7" class="hint-text">Chưa có bản ghi phiên bản.</td></tr>`;
    const fHtml = fails.length
      ? `<ul class="clean-list">${fails.map((f) => `<li><code>${escapeHtml(f.created_at || "")}</code> [${escapeHtml(f.error_type || "err")}] ${escapeHtml(f.error_message || "")}</li>`).join("")}</ul>`
      : `<div class="hint-text">Không có sự kiện lỗi nào được ghi nhận (0 failures).</div>`;
    drawer.innerHTML = `
      <div class="sub-box-header">
        <strong>Tool <code>${escapeHtml(toolName)}</code> (v${escapeHtml(String(res.active_version || 1))} · lượt SK-19 hôm nay: ${res.attempts_today ?? 0}/${res.daily_limit ?? 2})</strong>
        <button type="button" class="btn btn-secondary btn-sm btn-close-drawer" data-target="pyVaultDetailDrawer">Đóng</button>
      </div>
      <table class="data-table"><thead><tr><th>Ver</th><th>Vai trò</th><th>Pass</th><th>p50</th><th>LOC / CC</th><th>Lý do</th><th>Rollback</th></tr></thead><tbody>${vHtml}</tbody></table>
      <div style="margin-top:8px;"><strong>Nhật ký lỗi đã ẩn PII (${fails.length}):</strong>${fHtml}</div>
    `;
  } catch (err) {
    drawer.innerHTML = `<div class="hint-text">Lỗi tải phiên bản: ${escapeHtml(err.message)}</div>`;
  }
}

async function rollbackPyToolNow(toolName, targetVersion) {
  const statusEl = document.getElementById("pyVaultStatus");
  const verLabel = targetVersion ? `v${targetVersion}` : "bản archived đạt 100% test gần nhất";
  if (!confirm(`Rollback Python tool '${toolName}' về ${verLabel}?`)) return;
  try {
    const body = { reason: "Tab 3 1-click rollback" };
    if (targetVersion) body.target_version = Number(targetVersion);
    const res = await api(`/api/v1/tools/python-vault/${encodeURIComponent(toolName)}/rollback`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    if (statusEl) statusEl.textContent = res.message_vi || `Đã rollback ${toolName} thành công.`;
    await Promise.allSettled([loadPythonToolVault(), openPyToolVersions(toolName)]);
  } catch (err) {
    if (statusEl) statusEl.textContent = `Rollback ${toolName} không thành công: ${err.message}`;
  }
}

function _sevBadge(sev) {
  const s = String(sev || "P2").toUpperCase();
  if (s === "P0") return '<span class="pill sev-p0">P0</span>';
  if (s === "P1") return '<span class="pill sev-p1">P1</span>';
  return '<span class="pill sev-p2">P2</span>';
}

function _renderCodeAdvisorItems(items) {
  const listEl = document.getElementById("codeAdvisorList");
  if (!listEl) return;
  if (!items || !items.length) {
    listEl.innerHTML = `<div class="hint-text">Chưa có đề xuất nào khớp bộ lọc. Nhấn <strong>Quét SK-20 ngay (Chỉ đọc)</strong> để chạy 4 bộ phân tích.</div>`;
    return;
  }
  listEl.innerHTML = items
    .map((p) => {
      const st = String(p.status || "open").toLowerCase();
      const stPill =
        st === "accepted"
          ? '<span class="pill pill-ok">accepted</span>'
          : st === "dismissed"
          ? '<span class="pill pill-muted-dark">dismissed</span>'
          : '<span class="pill pill-info">open</span>';
      const loc = p.file_path ? `<code>${escapeHtml(p.file_path)}${p.line_number ? `:${p.line_number}` : ""}</code>` : "";
      const diffBlock = p.unified_diff_draft
        ? `<details class="gov-details" style="margin-top:6px;"><summary>Xem nháp <code>unified_diff_draft</code> (CHỈ ĐỌC)</summary>${renderUnifiedDiffHtml(p.unified_diff_draft)}</details>`
        : "";
      const cmdBlock = p.verify_command
        ? `<div class="cmd-box"><span>Verify:</span> <code>${escapeHtml(p.verify_command)}</code></div>`
        : "";
      const actions =
        st === "open"
          ? `<button type="button" class="btn btn-secondary btn-sm btn-adv-status" data-pid="${escapeHtml(p.proposal_id)}" data-status="accepted">Accept (ghi nhận)</button>
             <button type="button" class="btn btn-secondary btn-sm btn-adv-status" data-pid="${escapeHtml(p.proposal_id)}" data-status="dismissed">Dismiss (bỏ qua)</button>`
          : `<button type="button" class="btn btn-secondary btn-sm btn-adv-status" data-pid="${escapeHtml(p.proposal_id)}" data-status="open">Mở lại (open)</button>`;
      return `
        <div class="advisor-item">
          <div class="staging-item-head">
            <div>
              ${_sevBadge(p.severity)} <span class="pill pill-info">${escapeHtml(p.category)}</span> ${stPill}
              <strong>[${escapeHtml(p.proposal_id)}] ${escapeHtml(p.title)}</strong>
              <div class="hint-text">${loc} ${p.metric_summary ? `&bull; <code>${escapeHtml(p.metric_summary)}</code>` : ""} &bull; Lặp: &times;${p.occurrences || 1}</div>
            </div>
            <div class="inline-checks">${actions}</div>
          </div>
          ${p.rationale_vi ? `<div class="hint-text" style="color:#1e293b; margin-top:4px;">${escapeHtml(p.rationale_vi)}</div>` : ""}
          ${cmdBlock}
          ${diffBlock}
        </div>`;
    })
    .join("");
}

async function loadCodeAdvisorProposals() {
  const statusEl = document.getElementById("codeAdvisorStatus");
  const st = document.getElementById("advFilterStatus")?.value ?? "open";
  const sev = document.getElementById("advFilterSeverity")?.value ?? "";
  const cat = document.getElementById("advFilterCategory")?.value ?? "";
  try {
    const qs = new URLSearchParams({ status: st, severity: sev, category: cat, limit: "100" });
    const res = await api(`/api/v1/learning/code-advisor/proposals?${qs.toString()}`);
    const sc = res.status_counts || {};
    const elCounts = document.getElementById("advKpiStatusCounts");
    if (elCounts) elCounts.textContent = `${sc.open || 0} / ${sc.accepted || 0} / ${sc.dismissed || 0}`;
    const items = res.proposals || [];
    const p0 = items.filter((i) => i.severity === "P0").length;
    const p1 = items.filter((i) => i.severity === "P1").length;
    const p2 = items.filter((i) => i.severity === "P2").length;
    const elSev = document.getElementById("advKpiSevCounts");
    if (elSev) elSev.textContent = `${p0} / ${p1} / ${p2}`;
    _renderCodeAdvisorItems(items);
    if (statusEl) statusEl.textContent = `Hiển thị ${items.length} đề xuất CHỈ ĐỌC (bộ lọc: ${st || "all"}).`;
  } catch (err) {
    if (statusEl) statusEl.textContent = `Không tải được đề xuất SK-20: ${err.message}`;
  }
}

async function runCodeAdvisorScanNow() {
  const btn = document.getElementById("btnRunCodeAdvisor");
  const statusEl = document.getElementById("codeAdvisorStatus");
  if (btn) btn.disabled = true;
  if (statusEl) statusEl.textContent = "SK-20 đang quét CHỈ ĐỌC (AST, Telemetry v2, Docs parity, Vercel budget)... 0 tệp bị sửa.";
  window.ISOLiveTopology?.connect("evolution", { view: "evolution", autoOpen: false });
  try {
    const res = await api("/api/v1/learning/code-advisor/scan", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ trace_limit: 200, reopen_dismissed: false, persist_to_db: true, emit_trace: true }),
    });
    const elScore = document.getElementById("advKpiScore");
    const elBudget = document.getElementById("advKpiBudget");
    if (elScore) elScore.textContent = `${res.advisor_score}/100`;
    if (elBudget) {
      const ok = res.dependency_summary?.budget_ok !== false;
      elBudget.textContent = ok ? `ĐẠT (${res.dependency_summary?.core_count ?? 0} gói)` : "VƯỢT TRẦN!";
    }
    const per = res.persistence || {};
    if (statusEl) {
      statusEl.textContent = `Quét ${res.scan_id} hoàn tất (${res.latency_ms} ms, files_written=0): ${res.total_findings} phát hiện (mới: ${per.created || 0}, gộp: ${per.dedup_updated || 0}, giữ dismissed: ${per.kept_dismissed || 0}).`;
    }
    await loadCodeAdvisorProposals();
  } catch (err) {
    if (statusEl) statusEl.textContent = `Lỗi quét SK-20: ${err.message}`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function runHousekeepingAction(dryRun) {
  const statusEl = document.getElementById("housekeepingStatus");
  const btnDry = document.getElementById("btnHousekeepingDryRun");
  const btnRun = document.getElementById("btnHousekeepingRun");
  if (!dryRun && !confirm("Chạy Housekeeping dọn cache/backup/log/snapshot quá hạn ngay bây giờ? (Không chạm data/iso_agent.db đang chạy, skills/*.md hay mục đang chờ duyệt.)")) {
    return;
  }
  if (btnDry) btnDry.disabled = true;
  if (btnRun) btnRun.disabled = true;
  if (statusEl) statusEl.textContent = dryRun ? "Đang mô phỏng Housekeeping (dry_run=true, 0 xóa file)..." : "Đang chạy Housekeeping & WAL checkpoint...";
  try {
    const res = await api("/api/v1/scheduler/housekeeping", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ dry_run: Boolean(dryRun), emit_trace: !dryRun }),
    });
    const modeTag = res.dry_run ? "[DRY-RUN — chưa xóa]" : "[ĐÃ DỌN]";
    const bak = res.db_backups || {};
    const tpl = res.template_cache || {};
    const iso = res.workflow_output_dirs || {};
    const dbr = res.db_retention || {};
    if (statusEl) {
      statusEl.textContent =
        `${modeTag} Giải phóng ${Number(res.total_mb_freed || 0).toFixed(2)} MB ` +
        `(${res.total_files_removed || 0} file, ${res.total_dirs_removed || 0} thư mục ISO, ${res.total_db_rows_pruned || 0} dòng DB) trong ${res.latency_ms || 0} ms — ` +
        `Backup: xóa ${bak.sets_removed || 0} bộ (giữ ${bak.sets_kept || 0}) · Template cache: ${tpl.files_removed || 0} file · ` +
        `Output tạm: ${iso.dirs_removed || 0} · DB prune: ${dbr.skill_metrics_snapshots_pruned || 0} snap / ${dbr.learning_audit_reports_pruned || 0} audit / ${dbr.staging_archive_pruned || 0} staging · ` +
        `WAL checkpoint: ${res.wal_checkpoint?.executed ? "OK" : (res.wal_checkpoint?.reason || "skip")}.`;
    }
  } catch (err) {
    if (statusEl) statusEl.textContent = `Lỗi Housekeeping: ${err.message}`;
  } finally {
    if (btnDry) btnDry.disabled = false;
    if (btnRun) btnRun.disabled = false;
  }
}

async function updateCodeProposalStatus(proposalId, status) {
  const statusEl = document.getElementById("codeAdvisorStatus");
  try {
    await api(`/api/v1/learning/code-advisor/proposals/${encodeURIComponent(proposalId)}/status`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status }),
    });
    if (statusEl) statusEl.textContent = `Đã cập nhật cờ DB ${proposalId} -> '${status}' (0 tệp mã nguồn bị thay đổi).`;
    await loadCodeAdvisorProposals();
  } catch (err) {
    if (statusEl) statusEl.textContent = `Lỗi cập nhật ${proposalId}: ${err.message}`;
  }
}

let _ocrJobPollTimer = null;
let _activeOcrJobId = null;

function _stopOcrJobPolling() {
  if (_ocrJobPollTimer) {
    clearInterval(_ocrJobPollTimer);
    _ocrJobPollTimer = null;
  }
}

async function pollOcrBackgroundJob(jobId, statusEl, doneCallback) {
  _stopOcrJobPolling();
  _activeOcrJobId = jobId;
  const box = document.getElementById("ocrJobProgressBox");
  const titleEl = document.getElementById("ocrJobProgressTitle");
  const barEl = document.getElementById("ocrJobProgressBarFill");
  const metaEl = document.getElementById("ocrJobProgressMeta");
  const cancelBtn = document.getElementById("btnCancelOcrJob");

  if (box) box.classList.remove("hidden");
  if (cancelBtn) {
    cancelBtn.disabled = false;
    cancelBtn.style.display = "inline-flex";
  }

  const renderSnapshot = async (snap) => {
    const pct = Math.max(0, Math.min(100, Number(snap.percent || 0)));
    const st = String(snap.status || "queued");
    const resumed = Number(snap.resumed_pages || 0);
    const etaTxt = snap.eta_seconds != null && st === "running" ? ` • ETA ~${snap.eta_seconds}s` : "";
    const resumedTxt = resumed > 0 ? ` • Khôi phục ${resumed} trang từ checkpoint` : "";
    const workersTxt = snap.workers_used ? ` • ${snap.workers_used} luồng CPU` : "";

    if (barEl) barEl.style.width = `${pct}%`;
    if (titleEl) titleEl.textContent = `OCR nền: ${snap.file_name || jobId} (${st.toUpperCase()})`;
    if (metaEl) {
      metaEl.textContent =
        `Tiến độ: ${snap.current_page || 0}/${snap.total_pages || "?"} trang (${pct.toFixed(1)}%)` +
        `${workersTxt}${resumedTxt}${etaTxt} • Đã chạy ${snap.elapsed_seconds || 0}s`;
    }

    if (st === "completed") {
      _stopOcrJobPolling();
      _activeOcrJobId = null;
      if (cancelBtn) cancelBtn.style.display = "none";
      const msg =
        `Hoàn tất OCR nền '${snap.file_name || jobId}': ${snap.current_page || 0}/${snap.total_pages || 0} trang ` +
        `(${snap.char_count || 0} ký tự${resumedTxt}) → Đã nạp ${snap.chunks_added || 0} chunks vào ${snap.bucket_id || "RAG"}.`;
      if (statusEl) statusEl.textContent = msg;
      if (metaEl) metaEl.textContent = msg;
      if (typeof doneCallback === "function") doneCallback();
      await loadKnowledgeTab();
    } else if (st === "cancelled") {
      _stopOcrJobPolling();
      _activeOcrJobId = null;
      if (cancelBtn) cancelBtn.style.display = "none";
      const msg = `Đã tạm dừng tác vụ OCR '${snap.file_name || jobId}' — checkpoint đã được lưu an toàn để chạy tiếp.`;
      if (statusEl) statusEl.textContent = msg;
      if (metaEl) metaEl.textContent = msg;
      if (typeof doneCallback === "function") doneCallback();
    } else if (st === "failed") {
      _stopOcrJobPolling();
      _activeOcrJobId = null;
      if (cancelBtn) cancelBtn.style.display = "none";
      const msg = `Lỗi OCR nền '${snap.file_name || jobId}': ${snap.error || "Không rõ nguyên nhân"}`;
      if (statusEl) statusEl.textContent = msg;
      if (metaEl) metaEl.textContent = msg;
      if (typeof doneCallback === "function") doneCallback();
    }
  };

  try {
    const initial = await api(`/api/v1/ocr/jobs/${encodeURIComponent(jobId)}`);
    await renderSnapshot(initial);
    if (!["completed", "cancelled", "failed"].includes(String(initial.status || ""))) {
      _ocrJobPollTimer = setInterval(async () => {
        try {
          const snap = await api(`/api/v1/ocr/jobs/${encodeURIComponent(jobId)}`);
          await renderSnapshot(snap);
        } catch (pollErr) {
          _stopOcrJobPolling();
          if (metaEl) metaEl.textContent = `Mất kết nối theo dõi tác vụ ${jobId}: ${pollErr?.message || pollErr}`;
        }
      }, 1500);
    }
  } catch (err) {
    if (statusEl) statusEl.textContent = `Không đọc được trạng thái job ${jobId}: ${err?.message || err}`;
    if (typeof doneCallback === "function") doneCallback();
  }
}

async function refreshTesseractMcpStatus() {
  const badge = document.getElementById("tesseractMcpBadge");
  if (!badge) return;
  try {
    const st = await api("/api/v1/ocr/status");
    if (st && st.available) {
      const repoTag = st.using_cloned_repo_tessdata ? "clone/tesseract" : "system";
      const wk = st.max_workers || 3;
      const maxMb = st.max_ocr_upload_size_mb || 250;
      badge.className = "pill pill-ok";
      badge.textContent = `Tesseract MCP ON (${repoTag} • ${st.default_lang || "vie"} • ${st.default_dpi || 300} DPI • ${wk} luồng • ${maxMb} MB)`;
      badge.title = `${st.version || ""} | Batch checkpoint: ${st.checkpoint_batch_pages || 25} trang | Binary: ${st.binary_path || ""}`;
    } else {
      badge.className = "pill pill-warn";
      badge.textContent = "Tesseract MCP: Chưa sẵn sàng (dùng Cloud OCR fallback)";
    }
  } catch (_) {
    badge.className = "pill pill-info";
    badge.textContent = "Tesseract MCP: Chỉ dành cho Admin";
  }
}

async function runSyncDriveToRag() {
  const btn = document.getElementById("btnSyncDriveToRag");
  const statusEl = document.getElementById("driveSyncStatus");
  const resBox = document.getElementById("driveSyncResultBox");
  btn.disabled = true;
  statusEl.textContent = `Đang quét cây Google Drive → Tesseract OCR MCP (clone/tesseract) quét 100% trang scan + Agent 8 (SK-13) nạp vào ${state.storageLabel}...`;
  resBox.classList.add("hidden");

  try {
    const link = document.getElementById("driveSyncLinkInput").value.trim();
    const syncScope = document.getElementById("driveSyncScope") ? document.getElementById("driveSyncScope").value : "auto";
    const overrideBucket = document.getElementById("driveSyncBucketOverride").value || null;
    const force = document.getElementById("driveSyncForce").checked;

    const res = await api("/api/v1/rag/sync-from-drive", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        folder_link_or_id: link,
        sync_scope: syncScope,
        override_bucket: overrideBucket,
        force_resync: force,
      }),
    });

    const targetDbName = res.storage_mode === "postgresql" ? "Supabase PostgreSQL" : state.storageLabel;
    statusEl.textContent =
      `Hoàn tất vào ${targetDbName} (Chế độ: ${res.effective_scope})! Quét ${res.total_scanned_files} file → Nạp mới/cập nhật: ${res.synced_count} • Bỏ qua: ${res.skipped_count} • Lỗi: ${res.failed_count}.`;

    const rowsHtml = (res.synced_files || [])
      .map((f) => {
        const providerBadge = f.auto_switched_provider
          ? `<span class="pill pill-warn">Auto → Gemini OCR</span>`
          : `<span class="pill pill-ok">${escapeHtml((f.routed_llm_provider || "local").toUpperCase())}</span>`;
        const tagBadge = f.modality_tag ? `<span class="pill pill-info">${escapeHtml(f.modality_tag)}</span>` : "";
        return `<tr><td>${escapeHtml(f.file)}</td><td>${tagBadge} ${providerBadge}</td><td><span class="pill pill-ok">${escapeHtml(f.bucket)}</span></td><td><code>${escapeHtml(f.converter_engine || "markdown")}</code></td><td>${f.chunks_added} chunks</td></tr>`;
      })
      .join("");
    const skippedHtml = (res.skipped_files || []).length
      ? `<details style="margin-top:8px;"><summary class="hint-text">Xem chi tiết ${res.skipped_files.length} file đã bỏ qua</summary><ul class="clean-list">${res.skipped_files
          .map((s) => `<li><code>${escapeHtml(s.file)}</code>${s.modality_tag ? ` [${escapeHtml(s.modality_tag)}]` : ""}: ${escapeHtml(s.reason || "")}</li>`)
          .join("")}</ul></details>`
      : "";
    resBox.innerHTML =
      (rowsHtml
        ? `<table class="data-table"><thead><tr><th>File trên Google Drive</th><th>Tag (SK-14) &amp; LLM</th><th>Kho RAG</th><th>Engine Markdown (SK-13)</th><th>Kết quả nạp</th></tr></thead><tbody>${rowsHtml}</tbody></table>`
        : `<div class="hint-text">Không có file mới cần nạp (các file đã đồng bộ sẵn hoặc thuộc nhóm Mẫu / _HET_HIEU_LUC / 99_DAU_RA).</div>`) +
      skippedHtml;
    resBox.classList.remove("hidden");
    await loadKnowledgeTab();
  } catch (err) {
    statusEl.textContent = "Lỗi đồng bộ Google Drive: " + err.message;
  } finally {
    btn.disabled = false;
  }
}

async function submitStagingDecisions() {
  const boxes = document.querySelectorAll("#stagingReviewList .staging-item-box");
  const decisions = [];
  boxes.forEach((box) => {
    const cid = box.dataset.cid;
    const decision = box.querySelector(".stg-decision").value;
    const target_bucket = box.querySelector(".stg-bucket").value;
    if (decision === "approve" || decision === "reject") {
      decisions.push({ candidate_id: cid, decision, target_bucket });
    }
  });
  if (!decisions.length) {
    alert("Bạn hãy chọn Duyệt (approve) hoặc Loại bỏ (reject) cho ít nhất 1 mục.");
    return;
  }
  const btn = document.getElementById("btnSubmitStagingReview");
  const statusEl = document.getElementById("stagingReviewStatus");
  btn.disabled = true;
  try {
    const res = await api("/api/v1/staging/review", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decisions }),
    });
    statusEl.textContent =
      `Đã áp dụng quyết định! Lưu vào Kho RAG (${state.storageLabel}): ${res.approved_count} mục (+${res.total_chunks_added} chunks) • Loại bỏ: ${res.rejected_count} mục.`;
    await loadKnowledgeTab();
  } catch (err) {
    statusEl.textContent = "Lỗi áp dụng quyết định duyệt: " + err.message;
  } finally {
    btn.disabled = false;
  }
}

async function loadSkillsAndMemory() {
  const [skills, memories] = await Promise.all([api("/api/v1/skills"), api("/api/v1/memory/clients")]);

  const memEl = document.getElementById("longTermMemoryList");
  if (!memories.length) {
    memEl.innerHTML = `<div class="hint-text">Chưa có hồ sơ khách hàng dài hạn nào được lưu.</div>`;
  } else {
    memEl.innerHTML = memories
      .map(
        (m) => `
        <div class="sub-box">
          <div class="sub-box-title">${escapeHtml(m.company_name)} ${m.tax_code ? `(MST: ${escapeHtml(m.tax_code)})` : ""}</div>
          <div class="hint-text">Cập nhật: ${escapeHtml(m.updated_at)}</div>
          ${
            (m.learned_facts || []).length
              ? `<ul class="clean-list">${m.learned_facts.map((f) => `<li>${escapeHtml(f)}</li>`).join("")}</ul>`
              : `<div class="hint-text">Đã lưu hồ sơ doanh nghiệp chuẩn hóa.</div>`
          }
        </div>`
      )
      .join("");
  }

  document.getElementById("skillsGrid").innerHTML = skills
    .map(
      (s) => `
      <div class="skill-card">
        <h4>${escapeHtml(s.skill_id)} — ${escapeHtml(s.name)} <span class="pill pill-info">v${escapeHtml(s.version || "1.0.0")}</span></h4>
        <div class="hint-text">Agent: <strong>${escapeHtml(s.owner_agent)}</strong> • Model: <code>${escapeHtml(s.model_tier)}</code></div>
        <div class="hint-text">Kho RAG: ${escapeHtml((s.knowledge_buckets || []).join(", ") || "Không yêu cầu")}</div>
        <div class="hint-text">Bàn giao tới: ${escapeHtml((s.handoff_targets || []).join(", ") || "-")}</div>
      </div>`
    )
    .join("");
}

/* ============================================================================
 * BOOTSTRAP & EVENT WIRING
 * ============================================================================ */

document.addEventListener("DOMContentLoaded", async () => {
  const themeToggle = document.getElementById("themeToggle");
  const initialTheme = localStorage.getItem("iso_ui_theme");
  document.documentElement.dataset.theme = initialTheme === "light" ? "light" : "dark";
  const updateThemeToggle = () => {
    const isDark = document.documentElement.dataset.theme === "dark";
    themeToggle.setAttribute("aria-label", isDark ? "Chuyển sang giao diện sáng" : "Chuyển sang giao diện tối");
    themeToggle.title = isDark ? "Chuyển sang giao diện sáng" : "Chuyển sang giao diện tối";
    themeToggle.setAttribute("aria-pressed", String(isDark));
  };
  updateThemeToggle();
  themeToggle.addEventListener("click", () => {
    const nextTheme = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
    document.documentElement.dataset.theme = nextTheme;
    localStorage.setItem("iso_ui_theme", nextTheme);
    updateThemeToggle();
    if (window.Chart?.instances) {
      const styles = getComputedStyle(document.documentElement);
      const textColor = styles.getPropertyValue("--text").trim();
      const borderColor = styles.getPropertyValue("--border").trim();
      Object.values(window.Chart.instances).forEach((chart) => {
        chart.options.color = textColor;
        Object.values(chart.options.scales || {}).forEach((scale) => {
          if (scale.ticks) scale.ticks.color = textColor;
          if (scale.grid) scale.grid.color = borderColor;
        });
        chart.update("none");
      });
    }
    const mermaidCards = document.querySelectorAll(".chat-mermaid-card[data-mermaid-code]");
    if (mermaidCards.length && window.mermaid) {
      _mermaidInited = false;
      mermaidCards.forEach((card) => {
        delete card.dataset.hydrated;
        const svg = card.querySelector(".chat-mermaid-svg");
        if (svg) svg.innerHTML = "";
      });
      hydrateChatVisuals(document.getElementById("chatMessages"));
    }
  });

  initCheckGrids();
  addConformityRow({ type: "Hợp quy (QCVN)", code: "QCVN 16:2023/BXD", product: "Cấu kiện kim loại xây dựng", method: "Phương thức 5 (PT5)" });
  addConformityRow({ type: "Hợp chuẩn (TCVN / TCCS)", code: "TCVN 7570:2006", product: "Cốt liệu cho bê tông và vữa", method: "Phương thức 5 (PT5)" });
  addTraineeRow({ full_name: "Nguyễn Văn An", position: "Trưởng phòng QA/QC", department: "Phòng Quản lý Chất lượng (QA/QC)", note: "Đánh giá viên trưởng" });
  addTraineeRow({ full_name: "Trần Thị Bình", position: "Quản đốc phân xưởng", department: "Phân xưởng Sản xuất", note: "" });

  // Tab switching
  const tabs = Array.from(document.querySelectorAll(".tab-btn[role='tab']"));
  const activateTab = (btn, moveFocus = false, opts = {}) => {
    if (!opts.autoLand) {
      _userManuallySelectedTab = true;
    }
    tabs.forEach((tab) => {
      const selected = tab === btn;
      tab.classList.toggle("active", selected);
      tab.setAttribute("aria-selected", String(selected));
      tab.tabIndex = selected ? 0 : -1;
    });
    document.querySelectorAll(".tab-panel").forEach((panel) => panel.classList.remove("active"));
    document.getElementById(`tab-${btn.dataset.tab}`)?.classList.add("active");
    if (btn.dataset.tab === "crm" && !opts.skipCrmAutoLoad) {
      window.ISOCrmUI?._onTabActivated("crm");
    } else if (btn.dataset.tab === "knowledge") {
      loadKnowledgeTab();
      window.ISOLiveTopology?.setChannel("evolution", "evolution");
      if (window.ISOLiveTopology?.isOpen) window.ISOLiveTopology.switchView("evolution", { reconnect: true });
    } else if (btn.dataset.tab === "chat") {
      if (state.activeSessionId) window.ISOLiveTopology?.setChannel("chat_research", state.activeSessionId);
      if (window.ISOLiveTopology?.isOpen) window.ISOLiveTopology.switchView("chat_research", { reconnect: true });
    } else if (btn.dataset.tab === "builder" && window.ISOLiveTopology?.isOpen) {
      window.ISOLiveTopology.switchView("iso_pipeline", { reconnect: true });
    }
    if (btn.dataset.tab === "skills") loadSkillsAndMemory();
    if (btn.dataset.tab === "sales") {
      window.loadSalesConsoleData?.();
      if (typeof window.openSalesTopology === "function") {
        window.openSalesTopology(false);
      } else if (window.ISOLiveTopology?.isOpen) {
        window.ISOLiveTopology.switchView("sales_pipeline", { reconnect: true });
      }
    }
    if (moveFocus) btn.focus();
  };
  _activateTabHandler = activateTab;

  tabs.forEach((btn, index) => {
    btn.onclick = () => activateTab(btn);
    btn.onkeydown = (event) => {
      let nextIndex = index;
      if (event.key === "ArrowRight") nextIndex = (index + 1) % tabs.length;
      else if (event.key === "ArrowLeft") nextIndex = (index - 1 + tabs.length) % tabs.length;
      else if (event.key === "Home") nextIndex = 0;
      else if (event.key === "End") nextIndex = tabs.length - 1;
      else return;
      event.preventDefault();
      activateTab(tabs[nextIndex], true);
    };
  });

  // CRM 360 Workspace Rail, SubNav, KPI Strip & Global Search (Ctrl+K + Enter)
  document.querySelectorAll(".sidebar-crm-nav [data-crm-nav]").forEach((btn) => {
    btn.addEventListener("click", () => {
      _userManuallySelectedTab = true;
      window.ISOCrmUI?.openCrmView(btn.dataset.crmNav);
    });
  });
  document.querySelectorAll("#crmSubNav [data-crm-view]").forEach((btn) => {
    btn.addEventListener("click", () => {
      _userManuallySelectedTab = true;
      window.ISOCrmUI?.openCrmView(btn.dataset.crmView);
    });
  });
  const kpiToViewMap = {
    accounts: "accounts",
    engagements: "accounts",
    expiring: "capabilities",
    vcb: "pricing",
    knowledge: "knowledge",
  };
  document.querySelectorAll("#crmKpiStrip [data-kpi]").forEach((card) => {
    card.addEventListener("click", () => {
      const targetView = kpiToViewMap[card.dataset.kpi];
      if (targetView) {
        _userManuallySelectedTab = true;
        window.ISOCrmUI?.openCrmView(targetView);
      }
    });
  });
  const crmSearchInput = document.getElementById("crmGlobalSearchInput");
  if (crmSearchInput) {
    document.addEventListener("keydown", (ev) => {
      if ((ev.ctrlKey || ev.metaKey) && String(ev.key || "").toLowerCase() === "k") {
        if (!crmSearchInput.closest(".hidden")) {
          ev.preventDefault();
          crmSearchInput.focus();
          crmSearchInput.select();
        }
      }
    });
    crmSearchInput.addEventListener("keydown", async (ev) => {
      if (ev.key === "Escape") {
        if (crmSearchInput.value) {
          crmSearchInput.value = "";
        } else {
          crmSearchInput.blur();
        }
        return;
      }
      if (ev.key !== "Enter") return;
      ev.preventDefault();
      const q = crmSearchInput.value.trim();
      _userManuallySelectedTab = true;
      const activeView = _crmUiState.activeView || "accounts";
      const activeEntry = _crmUiState.views.get(activeView);
      if (activeEntry && typeof activeEntry.onSearch === "function") {
        await window.ISOCrmUI.openCrmView(activeView, { query: q, skipLoad: true });
        await activeEntry.onSearch(q);
      } else {
        await window.ISOCrmUI.openCrmView("accounts", { query: q });
        const accEntry = _crmUiState.views.get("accounts");
        if (accEntry && typeof accEntry.onSearch === "function") {
          await accEntry.onSearch(q);
        }
      }
    });
  }

  // Conditional branch toggles
  document.getElementById("fModeConsulting").onchange = (e) =>
    document.getElementById("consultingSection").classList.toggle("hidden", !e.target.checked);
  document.getElementById("fModeTraining").onchange = (e) =>
    document.getElementById("trainingSection").classList.toggle("hidden", !e.target.checked);

  document.getElementById("btnAddConfRow").onclick = () => addConformityRow();
  document.getElementById("btnAddTraineeRow").onclick = () => addTraineeRow();
  document.getElementById("btnRunPlan").onclick = runStep1Plan;
  document.getElementById("btnApproveExecute").onclick = runStep2PerDocExecution;
  document.getElementById("btnGenerateOperationalForms").onclick = generateOperationalForms;
  const btnApproveAllForms = document.getElementById("btnApproveAllOperationalForms");
  if (btnApproveAllForms) btnApproveAllForms.onclick = approveAllOperationalForms;
  document.getElementById("hitl3FormList").addEventListener("click", (e) => {
    const button = e.target.closest("button[data-form-action]");
    if (button) submitOperationalFormReview(button);
  });
  document.getElementById("chatForm").onsubmit = sendChatMessage;
  document.getElementById("btnRefreshDrive").onclick = loadKnowledgeTab;
  document.getElementById("btnSyncDriveToRag").onclick = runSyncDriveToRag;
  document.getElementById("btnRefreshStaging").onclick = loadStagingDigest;
  document.getElementById("btnRefreshGovernor").onclick = loadLearningGovernorHub;
  document.getElementById("btnRunLearningGovernor").onclick = runLearningGovernorNow;
  document.getElementById("btnHousekeepingDryRun")?.addEventListener("click", () => runHousekeepingAction(true));
  document.getElementById("btnHousekeepingRun")?.addEventListener("click", () => runHousekeepingAction(false));
  document.getElementById("btnRefreshScorecard")?.addEventListener("click", loadSkillScorecard);
  document.getElementById("btnSnapshotScorecard")?.addEventListener("click", saveSkillScorecardSnapshot);
  document.getElementById("btnRefreshPyVault")?.addEventListener("click", loadPythonToolVault);
  document.getElementById("btnVerifyAllPyVault")?.addEventListener("click", verifyAllPythonTools);
  document.getElementById("btnSweepPyRepairs")?.addEventListener("click", sweepPythonRepairs);
  document.getElementById("btnRefreshCodeAdvisor")?.addEventListener("click", loadCodeAdvisorProposals);
  document.getElementById("btnRunCodeAdvisor")?.addEventListener("click", runCodeAdvisorScanNow);
  document.getElementById("advFilterStatus")?.addEventListener("change", loadCodeAdvisorProposals);
  document.getElementById("advFilterSeverity")?.addEventListener("change", loadCodeAdvisorProposals);
  document.getElementById("advFilterCategory")?.addEventListener("change", loadCodeAdvisorProposals);

  // Delegated click handlers (an toàn XSS, không inline onclick)
  document.getElementById("tab-knowledge")?.addEventListener("click", (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    if (btn.classList.contains("btn-close-drawer")) {
      document.getElementById(btn.dataset.target)?.classList.add("hidden");
    } else if (btn.classList.contains("btn-sk-compact")) {
      compactSkillNow(btn.dataset.sid);
    } else if (btn.classList.contains("btn-sk-history")) {
      openSkillHistory(btn.dataset.sid);
    } else if (btn.classList.contains("btn-sk-rollback")) {
      rollbackSkillNow(btn.dataset.sid, btn.dataset.backup);
    } else if (btn.classList.contains("btn-pv-versions")) {
      openPyToolVersions(btn.dataset.tool);
    } else if (btn.classList.contains("btn-pv-rollback")) {
      rollbackPyToolNow(btn.dataset.tool, btn.dataset.ver || null);
    } else if (btn.classList.contains("btn-adv-status")) {
      updateCodeProposalStatus(btn.dataset.pid, btn.dataset.status);
    }
  });
  document.getElementById("editDeltaForm").onsubmit = submitEditDeltaForm;
  document.getElementById("btnSubmitStagingReview").onclick = submitStagingDecisions;
  document.getElementById("btnApproveAllStaging").onclick = () => {
    document.querySelectorAll("#stagingReviewList .stg-decision").forEach((s) => {
      s.value = "approve";
    });
  };
  document.getElementById("btnOpenStagingReview").onclick = () => {
    document.querySelector('.tab-btn[data-tab="knowledge"]').click();
  };

  // Bộ chọn thủ công độ chi tiết trả lời (Nhanh / Chuẩn / Chuyên sâu)
  document.querySelectorAll(".chat-depth-bar .depth-btn").forEach((btn) => {
    btn.onclick = () => {
      state.chatDepth = btn.dataset.depth || "standard";
      document.querySelectorAll(".chat-depth-bar .depth-btn").forEach((b) => {
        b.classList.toggle("active", b === btn);
      });
    };
  });

  // Tải tệp có xác thực header X-Access-Password qua fetch + Blob (tránh IDM bắt link & không lộ mật khẩu trên URL `?pw=`)
  document.addEventListener("click", (e) => {
    const target = e.target && e.target.closest ? e.target.closest("[data-download-path]") : null;
    if (!target) return;
    e.preventDefault();
    const path = target.dataset.downloadPath || "";
    const fname = target.dataset.downloadName || "download";
    downloadProtectedFile(path, fname, target);
  });

  const btnNewSession = document.getElementById("btnNewSession");
  btnNewSession.onclick = async () => {
    btnNewSession.disabled = true;
    try {
      const created = await api("/api/v1/conversations", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ title: "Phiên tư vấn ISO mới" }),
      });
      await refreshSessionList(created.session_id);
    } catch (err) {
      alert(`Lỗi tạo phiên mới: ${err?.message || err}`);
    } finally {
      btnNewSession.disabled = false;
    }
  };

  // Multimodal file uploads
  const fOrgPdf = document.getElementById("fOrgPdf");
  fOrgPdf.onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const pre = document.getElementById("orgTreePreview");
    fOrgPdf.disabled = true;
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await api("/api/v1/upload/org-pdf", { method: "POST", body: fd });
      state.uploadedOrgTree = res.org_tree;
      state.uploadedOrgPdfPath = res.saved_path;
      pre.textContent = res.ascii_tree;
      pre.classList.remove("hidden");
    } catch (err) {
      if (pre) {
        pre.textContent = `Lỗi tải PDF sơ đồ tổ chức: ${err?.message || err}`;
        pre.classList.remove("hidden");
      } else {
        alert(`Lỗi tải PDF sơ đồ tổ chức: ${err?.message || err}`);
      }
    } finally {
      fOrgPdf.disabled = false;
    }
  };

  const fFlowImg = document.getElementById("fFlowImg");
  fFlowImg.onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const statusEl = document.getElementById("flowStatus");
    fFlowImg.disabled = true;
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await api("/api/v1/upload/flowchart-image", { method: "POST", body: fd });
      state.uploadedFlowchart = res.production_flow;
      state.uploadedFlowchartPath = res.saved_path;
      if (statusEl) statusEl.textContent = `Đã scan lưu đồ sản xuất (${res.production_flow.steps.length} công đoạn).`;
    } catch (err) {
      if (statusEl) statusEl.textContent = `Lỗi scan lưu đồ: ${err?.message || err}`;
      else alert(`Lỗi scan lưu đồ: ${err?.message || err}`);
    } finally {
      fFlowImg.disabled = false;
    }
  };

  const fTraineeFile = document.getElementById("fTraineeFile");
  fTraineeFile.onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    fTraineeFile.disabled = true;
    try {
      const fd = new FormData();
      fd.append("file", file);
      const res = await api("/api/v1/upload/trainees", { method: "POST", body: fd });
      document.getElementById("traineeTableBody").innerHTML = "";
      res.trainees.forEach((t) => addTraineeRow(t));
    } catch (err) {
      alert(`Lỗi tải danh sách học viên: ${err?.message || err}`);
    } finally {
      fTraineeFile.disabled = false;
    }
  };

  // RAG upload & search
  const ragUploadForm = document.getElementById("ragUploadForm");
  ragUploadForm.onsubmit = async (e) => {
    e.preventDefault();
    const file = document.getElementById("ragUploadFile").files[0];
    const bucket = document.getElementById("ragUploadBucket").value;
    const statusEl = document.getElementById("ragUploadStatus");
    const submitBtn = ragUploadForm.querySelector('button[type="submit"]');
    const bgChk = document.getElementById("ragUploadBackgroundMode");
    if (!file) return;

    const isPdf = file.name.toLowerCase().endsWith(".pdf");
    const useBackgroundJob = Boolean((bgChk && bgChk.checked) || (isPdf && file.size > 10 * 1024 * 1024));
    if (submitBtn) submitBtn.disabled = true;

    try {
      if (useBackgroundJob) {
        if (statusEl) statusEl.textContent = `Đang tải streaming '${file.name}' (${(file.size / 1048576).toFixed(1)} MB) vào hàng đợi OCR nền...`;
        const fd = new FormData();
        fd.append("file", file);
        fd.append("bucket_id", bucket);
        fd.append("ingest_to_rag", "true");
        const job = await api("/api/v1/ocr/jobs/upload", { method: "POST", body: fd });
        if (statusEl) statusEl.textContent = `Đã tạo tác vụ OCR nền ${job.job_id} — đang theo dõi tiến độ trực tiếp...`;
        await pollOcrBackgroundJob(job.job_id, statusEl, () => {
          if (submitBtn) submitBtn.disabled = false;
        });
        return;
      }

      if (statusEl) statusEl.textContent = `Đang nạp '${file.name}' vào ${bucket}...`;
      const fd = new FormData();
      fd.append("bucket", bucket);
      fd.append("file", file);
      const res = await api("/api/v1/rag/upload", { method: "POST", body: fd });
      if (statusEl) statusEl.textContent = `Đã nạp thành công '${res.file_name}' vào ${res.bucket} (${res.chunks_added} chunks).`;
      await loadKnowledgeTab();
    } catch (err) {
      if (statusEl) statusEl.textContent = `Lỗi nạp tài liệu RAG: ${err?.message || err}`;
      if (submitBtn) submitBtn.disabled = false;
    } finally {
      if (!useBackgroundJob && submitBtn) submitBtn.disabled = false;
    }
  };

  const btnCancelOcrJob = document.getElementById("btnCancelOcrJob");
  if (btnCancelOcrJob) {
    btnCancelOcrJob.onclick = async () => {
      if (!_activeOcrJobId) return;
      btnCancelOcrJob.disabled = true;
      try {
        await api(`/api/v1/ocr/jobs/${encodeURIComponent(_activeOcrJobId)}/cancel`, { method: "POST" });
      } catch (err) {
        const metaEl = document.getElementById("ocrJobProgressMeta");
        if (metaEl) metaEl.textContent = `Lỗi hủy tác vụ: ${err?.message || err}`;
        btnCancelOcrJob.disabled = false;
      }
    };
  }

  const btnRunTesseractDriveOcr = document.getElementById("btnRunTesseractDriveOcr");
  if (btnRunTesseractDriveOcr) {
    btnRunTesseractDriveOcr.onclick = async () => {
      const fidInput = document.getElementById("ocrDriveFileIdInput");
      const forceChk = document.getElementById("ocrForceAllPages");
      const bucketSel = document.getElementById("ragUploadBucket");
      const stEl = document.getElementById("ocrDriveMcpStatus");
      const fid = fidInput ? fidInput.value.trim() : "";
      if (!fid) {
        if (stEl) stEl.textContent = "Vui lòng nhập Google Drive File ID hoặc đường dẫn file trên Drive.";
        return;
      }
      btnRunTesseractDriveOcr.disabled = true;
      if (stEl) stEl.textContent = `Đang khởi tạo tác vụ nền OCR đa luồng cho Drive ID '${fid}'...`;
      try {
        const job = await api("/api/v1/ocr/jobs/drive", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            drive_file_id: fid,
            bucket_id: bucketSel ? bucketSel.value : "",
            force_ocr_all_pages: forceChk ? forceChk.checked : true,
            ingest_to_rag: true,
          }),
        });
        if (stEl) stEl.textContent = `Đã tạo tác vụ nền ${job.job_id} — đang quét đa luồng (không vướng timeout 100s)...`;
        await pollOcrBackgroundJob(job.job_id, stEl, () => {
          btnRunTesseractDriveOcr.disabled = false;
        });
      } catch (err) {
        if (stEl) stEl.textContent = `Lỗi Tesseract MCP: ${err?.message || err}`;
        btnRunTesseractDriveOcr.disabled = false;
      }
    };
  }
  refreshTesseractMcpStatus();

  const btnTestRag = document.getElementById("btnTestRag");
  btnTestRag.onclick = async () => {
    const q = document.getElementById("ragQueryInput").value.trim();
    const resEl = document.getElementById("ragSearchResults");
    if (!q) return;
    btnTestRag.disabled = true;
    try {
      const res = await api("/api/v1/rag/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ query: q, top_k_per_bucket: 2 }),
      });
      resEl.innerHTML = (res.results || [])
        .map(
          (h) => `
          <div class="sub-box">
            <div class="sub-box-title">${escapeHtml(h.bucket)} • ${escapeHtml(h.source_file)} (Score: ${escapeHtml(h.score)})</div>
            <div class="hint-text">${escapeHtml(String(h.content || "").slice(0, 350))}...</div>
          </div>`
        )
        .join("");
    } catch (err) {
      if (resEl) resEl.innerHTML = `<div class="hint-text">Lỗi tìm kiếm RAG: ${escapeHtml(err?.message || err)}</div>`;
    } finally {
      btnTestRag.disabled = false;
    }
  };

  const backendInput = document.getElementById("backendUrlInput");
  if (backendInput) {
    backendInput.value = getApiBase();
    const btnSaveBackend = document.getElementById("btnSaveBackendUrl");
    btnSaveBackend.onclick = async () => {
      const clean = backendInput.value.trim().replace(/\/+$/, "");
      if (!isSafeHttpBackendUrl(clean)) {
        alert("URL Backend không hợp lệ (chỉ chấp nhận http:// hoặc https:// không kèm thông tin đăng nhập/query).");
        return;
      }
      btnSaveBackend.disabled = true;
      try {
        if (clean) localStorage.setItem("iso_backend_url", clean);
        else localStorage.removeItem("iso_backend_url");
        const ok = await loadHealth();
        if (ok) {
          const settled = await Promise.allSettled([loadKnowledgeTab(), refreshSessionList()]);
          settled.forEach((r) => {
            if (r.status === "rejected") console.warn("Lỗi tải lại sau khi đổi Backend URL:", r.reason);
          });
        }
      } catch (err) {
        alert(`Lỗi kết nối Backend URL: ${err?.message || err}`);
      } finally {
        btnSaveBackend.disabled = false;
      }
    };
  }

  // Tầng 3: Thư ký Vận hành (biểu đồ SVG nhẹ, 0 thư viện ngoài)
  function renderRagSvgBars(buckets, totalChunks) {
    const host = document.getElementById("secretaryRagSvgChart");
    if (!host || !Array.isArray(buckets) || buckets.length === 0) return;
    const maxVal = Math.max(1, ...buckets.map((b) => Number(b.chunks || 0)));
    const rowH = 26;
    const width = 580;
    const labelW = 210;
    const barMaxW = 270;
    const height = buckets.length * rowH + 28;
    const rowsSvg = buckets
      .map((b, idx) => {
        const y = 20 + idx * rowH;
        const cnt = Number(b.chunks || 0);
        const w = Math.max(cnt > 0 ? 4 : 0, Math.round((cnt / maxVal) * barMaxW));
        const fill = b.is_thin ? "#f59e0b" : "#2563eb";
        const tag = b.is_thin ? " (mỏng)" : "";
        return `
          <text x="4" y="${y + 15}" font-size="11" fill="currentColor">${escapeHtml(b.bucket_id)}</text>
          <rect x="${labelW}" y="${y + 4}" width="${barMaxW}" height="14" rx="3" fill="rgba(148,163,184,0.2)" />
          <rect x="${labelW}" y="${y + 4}" width="${w}" height="14" rx="3" fill="${fill}" />
          <text x="${labelW + barMaxW + 8}" y="${y + 15}" font-size="11" fill="currentColor">${cnt} (${b.share_pct}%)${tag}</text>
        `;
      })
      .join("");
    host.innerHTML = `<svg width="100%" viewBox="0 0 ${width} ${height}" role="img" aria-label="Phân bố ${totalChunks} chunks RAG">${rowsSvg}</svg>`;
  }

  async function loadSecretaryOpsWidget() {
    const statusEl = document.getElementById("secretaryStatus");
    const gridEl = document.getElementById("secretaryKpiGrid");
    if (!statusEl || !gridEl) return;
    try {
      statusEl.textContent = "Đang tải KPI từ Tầng 3 Thư ký...";
      const rep = await api("/api/v1/observability/secretary-report?window_days=30");
      const qa = rep.kpi_1_2_quality || {};
      const llm = rep.kpi_3_llm_performance || {};
      const rag = rep.kpi_4_rag_health || {};
      const evo = rep.kpi_5_evolution_tools || {};
      const infra = rep.kpi_6_infrastructure || {};
      const mutexHolder = (infra.resource_mutex || {}).holder || "idle";
      gridEl.innerHTML = [
        ["QA vòng 1", `${qa.first_pass_qa_rate_pct ?? 0}%`, `${qa.qa_docs_checked ?? 0} docs · Final ${qa.final_pass_qa_rate_pct ?? 0}%`],
        ["Độ trễ p50/p95", `${llm.latency_p50_ms ?? 0} / ${llm.latency_p95_ms ?? 0} ms`, `${llm.traces_total ?? 0} traces`],
        ["Token coverage", `${llm.token_telemetry_coverage_pct ?? 0}%`, `measured: ${(llm.token_status_counts || {}).measured ?? 0}`],
        ["RAG bge-m3", `${rag.total_chunks ?? 0} chunks`, `${rag.thin_buckets_count ?? 0}/7 kho mỏng (<50)`],
        ["Backlog SK-20", `${evo.proposals_open_total ?? 0} open`, `P1=${(evo.proposals_open_by_severity || {}).P1 ?? 0} · P2=${(evo.proposals_open_by_severity || {}).P2 ?? 0}`],
        ["RAM / Mutex", `${infra.hardware_tier || "?"}`, `${infra.ram_available_mb ?? 0} MB trống · lock=${mutexHolder}`],
      ]
        .map(
          ([k, v, sub]) =>
            `<div class="sub-box"><div class="hint-text">${escapeHtml(k)}</div><div class="sub-box-title">${escapeHtml(v)}</div><div class="hint-text">${escapeHtml(sub)}</div></div>`
        )
        .join("");
      renderRagSvgBars(rag.buckets || [], rag.total_chunks || 0);
      statusEl.textContent = `Cập nhật lúc ${rep.generated_at || ""} · Nguồn web chờ duyệt: ${rag.source_approval_queue_pending ?? 0}.`;
    } catch (err) {
      statusEl.textContent = `Lỗi tải báo cáo Thư ký: ${err.message || err}`;
    }
  }

  async function loadDeepResearchQueue() {
    const listEl = document.getElementById("drQueueList");
    const statusEl = document.getElementById("drStatus");
    if (!listEl) return;
    try {
      const res = await api("/api/v1/deep-research/source-queue?limit=30");
      const items = res.items || [];
      if (!items.length) {
        listEl.innerHTML = `<div class="hint-text">Chưa có nguồn ứng viên nào trong <code>web_source_approval_queue</code>.</div>`;
        return;
      }
      listEl.innerHTML = items
        .map((it) => {
          const btns =
            it.status === "pending_approval"
              ? `<div style="display:flex;gap:6px;margin-top:6px;">
                   <button type="button" class="btn btn-primary btn-sm" data-dr-act="approve" data-dr-id="${escapeHtml(it.candidate_id)}">Duyệt nguồn</button>
                   <button type="button" class="btn btn-secondary btn-sm" data-dr-act="reject" data-dr-id="${escapeHtml(it.candidate_id)}">Từ chối</button>
                 </div>`
              : "";
          return `<div class="sub-box">
            <div class="sub-box-title">${escapeHtml(it.domain)} · [${escapeHtml(it.authority_tier)}] · <code>${escapeHtml(it.status)}</code></div>
            <div class="hint-text">Kho: <code>${escapeHtml(it.target_bucket)}</code> · Chủ đề: ${escapeHtml(it.topic_query)} · URLs: ${(it.seed_urls || []).length}</div>
            ${btns}
          </div>`;
        })
        .join("");
      listEl.querySelectorAll("button[data-dr-act]").forEach((btn) => {
        btn.onclick = async () => {
          const cid = btn.getAttribute("data-dr-id");
          const act = btn.getAttribute("data-dr-act");
          btn.disabled = true;
          try {
            await api(`/api/v1/deep-research/source-queue/${encodeURIComponent(cid)}/review`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ action: act, reviewer: "tab3_admin" }),
            });
            if (statusEl) statusEl.textContent = `Đã ${act === "approve" ? "phê duyệt" : "từ chối"} nguồn ${cid}.`;
            await loadDeepResearchQueue();
          } catch (err) {
            if (statusEl) statusEl.textContent = `Lỗi xử lý nguồn ${cid}: ${err?.message || err}`;
          } finally {
            btn.disabled = false;
          }
        };
      });
    } catch (err) {
      if (statusEl) statusEl.textContent = `Lỗi tải hàng chờ nguồn: ${err.message || err}`;
    }
  }

  const btnSecLoad = document.getElementById("btnLoadSecretaryReport");
  if (btnSecLoad) btnSecLoad.onclick = loadSecretaryOpsWidget;
  const btnSecExp = document.getElementById("btnExportSecretaryReport");
  if (btnSecExp) {
    btnSecExp.onclick = async () => {
      const statusEl = document.getElementById("secretaryStatus");
      btnSecExp.disabled = true;
      try {
        window.ISOLiveTopology?.connect("evolution", { view: "evolution", autoOpen: false });
        if (statusEl) statusEl.textContent = "Đang xuất báo cáo Thư ký (.md, .json, .csv)...";
        const res = await api("/api/v1/observability/secretary-report/export?window_days=30", { method: "POST" });
        if (statusEl) statusEl.textContent = `Đã xuất báo cáo ${res.report_date} vào outputs/reports/ (.md, .json, .csv).`;
        await loadSecretaryOpsWidget();
      } catch (err) {
        if (statusEl) statusEl.textContent = `Lỗi xuất báo cáo Thư ký: ${err?.message || err}`;
      } finally {
        btnSecExp.disabled = false;
      }
    };
  }
  const btnTriage = document.getElementById("btnTriageProposalsDry");
  if (btnTriage) {
    btnTriage.onclick = async () => {
      const statusEl = document.getElementById("secretaryStatus");
      btnTriage.disabled = true;
      try {
        if (statusEl) statusEl.textContent = "Đang phân loại backlog SK-20 (dry-run)...";
        const res = await api("/api/v1/observability/proposals/triage", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ dry_run: true }),
        });
        const c = res.counts || {};
        if (statusEl) {
          statusEl.textContent = `Triage (dry-run): ${res.open_total} open — P0=${c.P0_critical || 0}, P1 hotspot=${c.P1_hotspot || 0}, P1 refactor=${c.P1_refactor || 0}, P2 backlog=${c.P2_backlog || 0}.`;
        }
      } catch (err) {
        if (statusEl) statusEl.textContent = `Lỗi triage SK-20: ${err?.message || err}`;
      } finally {
        btnTriage.disabled = false;
      }
    };
  }
  const btnDrDiscover = document.getElementById("btnDrDiscover");
  if (btnDrDiscover) {
    btnDrDiscover.onclick = async () => {
      const topic = (document.getElementById("drTopicInput")?.value || "").trim();
      const bucket = document.getElementById("drBucketSelect")?.value || "kb_vietnam_laws";
      const seed = (document.getElementById("drSeedUrlInput")?.value || "").trim();
      const provider = document.getElementById("drProviderSelect")?.value || "auto";
      const statusEl = document.getElementById("drStatus");
      if (topic.length < 3) {
        if (statusEl) statusEl.textContent = "Vui lòng nhập chuyên đề tối thiểu 3 ký tự.";
        return;
      }
      btnDrDiscover.disabled = true;
      try {
        window.ISOLiveTopology?.connect("deep_research", { view: "chat_research", autoOpen: false });
        if (statusEl) {
          statusEl.textContent = seed
            ? "Đang gửi Seed URL vào hàng chờ duyệt..."
            : "Đang tìm nguồn công khai qua API (tự động fallback nếu lỗi)...";
        }
        const res = await api("/api/v1/deep-research/discover", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            topic_query: topic,
            target_bucket: bucket,
            seed_urls: seed ? [seed] : [],
            provider,
          }),
        });
        if (statusEl) {
          if (res.ok) {
            const provTag = res.provider ? ` · Nguồn API: ${res.provider}${res.fallback_used ? " (fallback)" : ""}` : "";
            statusEl.textContent = `Đã đưa ${res.queued_count} nguồn vào hàng chờ duyệt${provTag}.`;
          } else {
            statusEl.textContent = `${res.error_code || "Notice"}: ${res.message || "Chưa cấu hình search API — hãy nhập Seed URL thủ công."}`;
          }
        }
        await loadDeepResearchQueue();
      } catch (err) {
        if (statusEl) statusEl.textContent = `Lỗi tìm/nạp nguồn Deep Research: ${err?.message || err}`;
      } finally {
        btnDrDiscover.disabled = false;
      }
    };
  }
  const btnDrRef = document.getElementById("btnDrRefreshQueue");
  if (btnDrRef) btnDrRef.onclick = loadDeepResearchQueue;

  async function loadResearchQuestionsQueue() {
    const listEl = document.getElementById("rqList");
    const badgeEl = document.getElementById("rqQuotaBadge");
    const statusEl = document.getElementById("rqStatus");
    if (!listEl) return;
    try {
      const res = await api("/api/v1/deep-research/questions?limit=15");
      if (badgeEl) {
        const chain = Array.isArray(res.configured_search_providers) ? res.configured_search_providers : [];
        const apiState = chain.length
          ? `Chuỗi Search: ${chain.join(" → ")}`
          : (res.search_api_configured ? "Search API: Sẵn sàng" : "Search API: Chưa cài key (chỉ chạy nguồn đã duyệt)");
        badgeEl.textContent = `Hôm nay: ${res.ran_today}/${res.daily_cap} câu · ${apiState}`;
      }
      const items = res.items || [];
      if (!items.length) {
        listEl.innerHTML = `<div class="hint-text">Chưa có câu hỏi nào. Bấm <strong>AI tự đặt câu hỏi</strong> để nạp từ 6 kho RAG mỏng.</div>`;
        return;
      }
      listEl.innerHTML = items
        .map((q) => {
          const toggleAct = q.status === "skipped" ? "queued" : "skipped";
          const toggleLbl = q.status === "skipped" ? "Xếp lại" : "Bỏ qua";
          const btnHtml =
            q.status !== "completed"
              ? `<button type="button" class="btn btn-secondary btn-sm" data-rq-id="${escapeHtml(q.question_id)}" data-rq-st="${toggleAct}" style="margin-top:4px;">${toggleLbl}</button>`
              : `<span class="hint-text">Staged: <code>${escapeHtml(q.staged_candidate_id || "OK")}</code></span>`;
          return `<div class="sub-box">
            <div class="sub-box-title">[P${escapeHtml(q.priority)}] ${escapeHtml(q.question_text)}</div>
            <div class="hint-text">Kho: <code>${escapeHtml(q.target_bucket)}</code> · Nguồn: <code>${escapeHtml(q.origin)}</code> · Trạng thái: <code>${escapeHtml(q.status)}</code> (${escapeHtml(q.attempts)}/${escapeHtml(q.max_attempts)})</div>
            ${btnHtml}
          </div>`;
        })
        .join("");
      listEl.querySelectorAll("button[data-rq-id]").forEach((btn) => {
        btn.onclick = async () => {
          const qid = btn.getAttribute("data-rq-id");
          const st = btn.getAttribute("data-rq-st");
          btn.disabled = true;
          try {
            await api(`/api/v1/deep-research/questions/${encodeURIComponent(qid)}/status`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ status: st }),
            });
            await loadResearchQuestionsQueue();
          } catch (err) {
            if (statusEl) statusEl.textContent = `Lỗi cập nhật câu hỏi ${qid}: ${err?.message || err}`;
          } finally {
            btn.disabled = false;
          }
        };
      });
    } catch (err) {
      if (statusEl) statusEl.textContent = `Lỗi tải hàng đợi câu hỏi: ${err.message || err}`;
    }
  }

  const btnRqRep = document.getElementById("btnRqReplenish");
  if (btnRqRep) {
    btnRqRep.onclick = async () => {
      const statusEl = document.getElementById("rqStatus");
      btnRqRep.disabled = true;
      try {
        if (statusEl) statusEl.textContent = "Đang tự sinh câu hỏi mới từ các kho RAG mỏng...";
        const res = await api("/api/v1/deep-research/questions", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ replenish: true, max_new_questions: 6 }),
        });
        if (statusEl) statusEl.textContent = `AI đã tự bổ sung ${res.added_count || 0} câu hỏi mới vào hàng đợi.`;
        await loadResearchQuestionsQueue();
      } catch (err) {
        if (statusEl) statusEl.textContent = `Lỗi bổ sung câu hỏi: ${err?.message || err}`;
      } finally {
        btnRqRep.disabled = false;
      }
    };
  }
  const btnRqDry = document.getElementById("btnRqDryRun");
  if (btnRqDry) {
    btnRqDry.onclick = async () => {
      const statusEl = document.getElementById("rqStatus");
      const searchProvider = document.getElementById("drProviderSelect")?.value || "auto";
      btnRqDry.disabled = true;
      try {
        window.ISOLiveTopology?.connect("deep_research", { view: "chat_research", autoOpen: false });
        if (statusEl) statusEl.textContent = "Đang chạy thử (dry-run) chu kỳ Deep Research...";
        const res = await api("/api/v1/deep-research/autonomous/run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ dry_run: true, use_open_search_api: true, search_provider: searchProvider }),
        });
        if (statusEl) {
          const chain = Array.isArray(res.configured_search_providers) && res.configured_search_providers.length
            ? res.configured_search_providers.join(" → ")
            : (res.search_api_configured ? "có" : "chưa cài key");
          statusEl.textContent = `Dry-Run (${res.status}): dự kiến chạy ${(res.planned_questions || []).length} câu · Nguồn đã duyệt: ${res.approved_sources_count} · Chuỗi Search: ${chain}.`;
        }
        await loadResearchQuestionsQueue();
      } catch (err) {
        if (statusEl) statusEl.textContent = `Lỗi Dry-Run Deep Research: ${err?.message || err}`;
      } finally {
        btnRqDry.disabled = false;
      }
    };
  }
  const btnRqRun = document.getElementById("btnRqRunNow");
  if (btnRqRun) {
    btnRqRun.onclick = async () => {
      const statusEl = document.getElementById("rqStatus");
      const searchProvider = document.getElementById("drProviderSelect")?.value || "auto";
      btnRqRun.disabled = true;
      try {
        window.ISOLiveTopology?.connect("deep_research", { view: "chat_research", autoOpen: false });
        if (statusEl) statusEl.textContent = "Đang chạy chu kỳ Deep Research tự động (giới hạn 3 câu/ngày)...";
        const res = await api("/api/v1/deep-research/autonomous/run", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ dry_run: false, use_open_search_api: true, search_provider: searchProvider }),
        });
        if (statusEl) {
          statusEl.textContent = `Hoàn tất (${res.status}): xử lý ${res.processed_count || 0} câu · Đẩy Staging: ${res.staged_count || 0} · Domain mới chờ duyệt: ${res.new_domains_queued || 0}.`;
        }
        await Promise.allSettled([loadResearchQuestionsQueue(), loadDeepResearchQueue(), loadSecretaryOpsWidget()]);
      } catch (err) {
        if (statusEl) statusEl.textContent = `Lỗi chạy chu kỳ Deep Research: ${err?.message || err}`;
      } finally {
        btnRqRun.disabled = false;
      }
    };
  }

  const loginForm = document.getElementById("loginForm");
  if (loginForm) {
    loginForm.onsubmit = async (e) => {
      e.preventDefault();
      const errEl = document.getElementById("loginErrorText");
      const btn = document.getElementById("btnLoginSubmit");
      const username = (document.getElementById("loginUsername")?.value || "").trim();
      const password = document.getElementById("loginPassword")?.value || "";
      if (errEl) errEl.textContent = "";
      if (btn) btn.disabled = true;
      try {
        const res = await fetch(apiUrl("/api/v1/auth/login"), {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ username, password }),
        });
        const data = await res.json();
        if (!res.ok) {
          if (errEl) errEl.textContent = data?.detail || "Đăng nhập thất bại.";
          return;
        }
        sessionStorage.setItem("iso_auth_token", data.token);
        sessionStorage.removeItem("iso_access_pw");
        document.getElementById("loginModal")?.classList.add("hidden");
        document.getElementById("loginPassword").value = "";
        applyPrincipalUi(data.user);
        resolveLoginWaiters(true);
      } catch (err) {
        if (errEl) errEl.textContent = err?.message || "Lỗi kết nối máy chủ.";
      } finally {
        if (btn) btn.disabled = false;
      }
    };
  }

  document.getElementById("btnLogout")?.addEventListener("click", async () => {
    sessionStorage.removeItem("iso_auth_token");
    sessionStorage.removeItem("iso_access_pw");
    _currentPrincipal = null;
    applyPrincipalUi(null);
    const ok = await openLoginModal("Bạn đã đăng xuất.");
    if (ok) window.location.reload();
  });

  const cpModal = document.getElementById("changePasswordModal");
  const cpForm = document.getElementById("changePasswordForm");
  const cpMsg = document.getElementById("changePasswordMsg");
  document.getElementById("btnOpenChangePassword")?.addEventListener("click", () => {
    if (!cpModal) return;
    cpForm?.reset();
    if (cpMsg) {
      cpMsg.textContent = "";
      cpMsg.style.color = "";
    }
    cpModal.classList.remove("hidden");
    document.getElementById("cpCurrentPassword")?.focus();
  });
  document.getElementById("btnChangePasswordCancel")?.addEventListener("click", () => {
    cpModal?.classList.add("hidden");
  });
  cpForm?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const curPw = String(document.getElementById("cpCurrentPassword")?.value || "");
    const newPw = String(document.getElementById("cpNewPassword")?.value || "");
    const confirmPw = String(document.getElementById("cpConfirmPassword")?.value || "");
    if (newPw.length < 6) {
      if (cpMsg) { cpMsg.style.color = "#f87171"; cpMsg.textContent = "Mật khẩu mới phải có ít nhất 6 ký tự."; }
      return;
    }
    if (newPw !== confirmPw) {
      if (cpMsg) { cpMsg.style.color = "#f87171"; cpMsg.textContent = "Mật khẩu xác nhận không khớp."; }
      return;
    }
    try {
      await api("/api/v1/auth/change-password", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ current_password: curPw, new_password: newPw }),
      });
      if (cpMsg) { cpMsg.style.color = "#34d399"; cpMsg.textContent = "Đã đổi mật khẩu thành công!"; }
      cpForm.reset();
      setTimeout(() => cpModal?.classList.add("hidden"), 900);
    } catch (err) {
      if (cpMsg) { cpMsg.style.color = "#f87171"; cpMsg.textContent = `Lỗi: ${err?.message || err}`; }
    }
  });

  document.getElementById("btnLoadSalesTraces")?.addEventListener("click", async () => {
    const out = document.getElementById("salesAdminOpsOutput");
    if (!out) return;
    out.textContent = "Đang tải nhật ký sales_agent_traces...";
    try {
      const data = await api("/api/v1/sales/traces?limit=25");
      const rows = (data.traces || []).map((t) => `<tr><td><code>${escapeHtml(t.session_id)}</code></td><td><code>${escapeHtml(t.owner_id)}</code></td><td>${escapeHtml(t.node_name)}</td><td>${escapeHtml(t.status)}</td><td>${Number(t.latency_ms || 0).toFixed(0)} ms</td></tr>`).join("");
      out.innerHTML = rows ? `<table class="data-table" style="margin-top:8px;"><thead><tr><th>Phiên</th><th>Owner</th><th>Node</th><th>Trạng thái</th><th>Độ trễ</th></tr></thead><tbody>${rows}</tbody></table>` : "Chưa có trace Sales nào.";
    } catch (err) { out.textContent = `Lỗi: ${err?.message || err}`; }
  });
  document.getElementById("btnRunSalesGoldenEvals")?.addEventListener("click", async () => {
    const out = document.getElementById("salesAdminOpsOutput");
    if (!out) return;
    out.textContent = "Đang chạy 12 bài kiểm thử vàng Sales (E01–E12)...";
    try {
      const data = await api("/api/v1/sales/evals/run", { method: "POST" });
      const rep = data.report || {};
      const rows = (rep.results || []).map((c) => `<tr><td><code>${escapeHtml(c.case_id)}</code></td><td>${c.passed ? "✅ PASS" : "❌ FAIL"}</td><td>${Number(c.latency_ms || 0).toFixed(1)} ms</td><td>${escapeHtml(c.details)}</td></tr>`).join("");
      out.innerHTML = `<div class="summary-banner" style="margin-top:8px;"><strong>Kết quả: ${rep.passed_cases || 0}/${rep.total_cases || 0} PASS (${rep.accuracy_percent || 0}%)</strong></div><table class="data-table" style="margin-top:6px;"><thead><tr><th>Case</th><th>Trạng thái</th><th>Độ trễ</th><th>Chi tiết</th></tr></thead><tbody>${rows}</tbody></table>`;
    } catch (err) { out.textContent = `Lỗi: ${err?.message || err}`; }
  });

  document.getElementById("btnRefreshUsers")?.addEventListener("click", loadAdminUsersTable);
  const createUserForm = document.getElementById("createUserForm");
  if (createUserForm) {
    createUserForm.onsubmit = async (e) => {
      e.preventDefault();
      const stEl = document.getElementById("adminUserStatus");
      try {
        await api("/api/v1/admin/users", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            username: document.getElementById("newUserName").value.trim(),
            password: document.getElementById("newUserPass").value,
            display_name: document.getElementById("newUserDisplay").value.trim(),
            telegram_user_id: document.getElementById("newUserTgId").value.trim(),
            role: document.getElementById("newUserRole").value,
            organization_code: String(document.getElementById("newUserOrg")?.value || "").trim().toUpperCase(),
            permissions: {
              can_use_chat: document.getElementById("newPermChat")?.checked ?? true,
              can_use_delivery: document.getElementById("newPermDelivery")?.checked ?? true,
              can_use_sales: document.getElementById("newPermSales")?.checked ?? true,
              can_export_sales_files: document.getElementById("newPermExportSales")?.checked ?? true,
              can_handoff_to_delivery: document.getElementById("newPermHandoff")?.checked ?? true,
              can_view_pricing_catalog: document.getElementById("newPermViewPricing")?.checked ?? true,
              max_discount_pct: Number(document.getElementById("newPermMaxDiscount")?.value ?? 10),
            },
          }),
        });
        createUserForm.reset();
        if (stEl) stEl.textContent = "Đã tạo tài khoản thành công.";
        await loadAdminUsersTable();
      } catch (err) {
        if (stEl) stEl.textContent = `Lỗi: ${err?.message || err}`;
      }
    };
  }
  document.getElementById("adminUsersTableWrap")?.addEventListener("click", async (e) => {
    const permBtn = e.target.closest(".btn-usr-perms");
    if (permBtn) {
      const uid = permBtn.dataset.uid;
      const usr = _adminUsersCache.find((u) => u.user_id === uid);
      const stEl = document.getElementById("adminUserStatus");
      if (!usr || !stEl) return;
      const p = usr.permissions || {};
      stEl.innerHTML = `<div class="summary-banner" id="adminUserPermEditor" style="margin:8px 0;">
        <strong>Sửa thông tin &amp; quyền cho <code>${escapeHtml(usr.username)}</code></strong>
        <div class="inline-checks" style="flex-wrap:wrap;gap:10px;margin:10px 0;">
          <label style="display:flex;flex-direction:column;gap:3px;min-width:170px;">
            <span class="hint-text">Tên hiển thị</span>
            <input type="text" id="edUsrDisplayName" maxlength="100" value="${escapeHtml(usr.display_name || "")}" placeholder="Họ tên / Bộ phận" />
          </label>
          <label style="display:flex;flex-direction:column;gap:3px;min-width:150px;">
            <span class="hint-text">Telegram ID (số)</span>
            <input type="text" id="edUsrTelegramId" maxlength="24" value="${escapeHtml(usr.telegram_user_id || "")}" placeholder="Trống = gỡ liên kết" />
          </label>
          <label style="display:flex;flex-direction:column;gap:3px;min-width:120px;">
            <span class="hint-text">Vai trò</span>
            <select id="edUsrRole">
              <option value="member" ${usr.role === "member" ? "selected" : ""}>member</option>
              <option value="admin" ${usr.role === "admin" ? "selected" : ""}>admin</option>
            </select>
          </label>
          <label style="display:flex;flex-direction:column;gap:3px;min-width:190px;">
            <span class="hint-text">Tổ chức trực thuộc</span>
            <select id="edUsrOrg">${_buildOrgSelectOptions(usr.organization_code || "")}</select>
          </label>
          <label style="display:flex;flex-direction:column;gap:3px;min-width:210px;">
            <span class="hint-text">Đặt lại mật khẩu (đè trực tiếp)</span>
            <input type="password" id="edUsrNewPassword" autocomplete="new-password" minlength="6" maxlength="128" placeholder="Để trống nếu giữ nguyên" />
          </label>
        </div>
        <div class="inline-checks" style="flex-wrap:wrap;gap:10px;margin:8px 0;">
          <label class="check-label"><input type="checkbox" id="edPermChat" ${p.can_use_chat !== false ? "checked" : ""} /> Chat AI</label>
          <label class="check-label"><input type="checkbox" id="edPermDelivery" ${p.can_use_delivery !== false ? "checked" : ""} /> Delivery (Tab 2)</label>
          <label class="check-label"><input type="checkbox" id="edPermSales" ${p.can_use_sales !== false ? "checked" : ""} /> Sales (Tab 5)</label>
          <label class="check-label"><input type="checkbox" id="edPermExport" ${p.can_export_sales_files !== false ? "checked" : ""} /> Xuất tệp Sales</label>
          <label class="check-label"><input type="checkbox" id="edPermHandoff" ${p.can_handoff_to_delivery !== false ? "checked" : ""} /> Chuyển giao HITL #1</label>
          <label class="check-label"><input type="checkbox" id="edPermPricing" ${p.can_view_pricing_catalog !== false ? "checked" : ""} /> Xem bảng giá</label>
          <label>Trần CK (%) <input type="number" id="edPermMaxDisc" min="0" max="50" value="${Number(p.max_discount_pct ?? 10)}" style="width:68px;" /></label>
        </div>
        <div class="inline-checks" style="gap:6px;">
          <button type="button" id="btnSaveUserPerms" class="btn btn-primary btn-sm">Lưu thay đổi</button>
          <button type="button" id="btnCloseUserPerms" class="btn btn-secondary btn-sm">Đóng</button>
        </div>
      </div>`;
      document.getElementById("btnCloseUserPerms")?.addEventListener("click", () => { stEl.textContent = ""; });
      document.getElementById("btnSaveUserPerms")?.addEventListener("click", async () => {
        const nextPw = String(document.getElementById("edUsrNewPassword")?.value || "");
        if (nextPw && nextPw.length < 6) {
          alert("Mật khẩu mới phải có ít nhất 6 ký tự.");
          return;
        }
        const payload = {
          display_name: String(document.getElementById("edUsrDisplayName")?.value || "").trim(),
          telegram_user_id: String(document.getElementById("edUsrTelegramId")?.value || "").trim(),
          role: String(document.getElementById("edUsrRole")?.value || usr.role),
          organization_code: String(document.getElementById("edUsrOrg")?.value || "").trim().toUpperCase(),
          permissions: {
            can_use_chat: document.getElementById("edPermChat")?.checked ?? true,
            can_use_delivery: document.getElementById("edPermDelivery")?.checked ?? true,
            can_use_sales: document.getElementById("edPermSales")?.checked ?? true,
            can_export_sales_files: document.getElementById("edPermExport")?.checked ?? true,
            can_handoff_to_delivery: document.getElementById("edPermHandoff")?.checked ?? true,
            can_view_pricing_catalog: document.getElementById("edPermPricing")?.checked ?? true,
            max_discount_pct: Number(document.getElementById("edPermMaxDisc")?.value ?? 10),
          },
        };
        if (nextPw) payload.new_password = nextPw;
        try {
          await api(`/api/v1/admin/users/${encodeURIComponent(uid)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          stEl.textContent = nextPw
            ? `Đã cập nhật thông tin, quyền và reset mật khẩu cho ${usr.username}.`
            : `Đã cập nhật thông tin & quyền cho ${usr.username}.`;
          await loadAdminUsersTable();
        } catch (err) {
          stEl.textContent = `Lỗi lưu thay đổi: ${err?.message || err}`;
        }
      });
      return;
    }
    const toggleBtn = e.target.closest(".btn-usr-toggle");
    if (toggleBtn) {
      const active = toggleBtn.dataset.active === "1";
      await api(`/api/v1/admin/users/${encodeURIComponent(toggleBtn.dataset.uid)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ is_active: !active }),
      });
      await loadAdminUsersTable();
      return;
    }
    const delBtn = e.target.closest(".btn-usr-del");
    if (delBtn && window.confirm("Xóa tài khoản này? Dữ liệu hồ sơ cũ trong DB vẫn được giữ nguyên.")) {
      await api(`/api/v1/admin/users/${encodeURIComponent(delBtn.dataset.uid)}`, { method: "DELETE" });
      await loadAdminUsersTable();
    }
  });

  async function bootstrapAuthAndWorkspace() {
    try {
      const stRes = await fetch(apiUrl("/api/v1/auth/status"));
      const stData = stRes.ok ? await stRes.json() : { auth_required: false };
      if (stData.auth_required) {
        const hdrs = new Headers();
        applyAuthHeaders(hdrs);
        let meRes = await fetch(apiUrl("/api/v1/auth/me"), { headers: hdrs });
        if (meRes.status === 401) {
          const ok = await openLoginModal("");
          if (!ok) return;
          const retryHdrs = new Headers();
          applyAuthHeaders(retryHdrs);
          meRes = await fetch(apiUrl("/api/v1/auth/me"), { headers: retryHdrs });
        }
        if (meRes.ok) {
          const meData = await meRes.json();
          applyPrincipalUi(meData.user);
        }
      } else {
        applyPrincipalUi({ role: "admin", is_admin: true });
      }
    } catch (_) {
      applyPrincipalUi({ role: "admin", is_admin: true });
    }

    const healthy = await loadHealth();
    if (!healthy) return;
    const isAdmin = !_currentPrincipal || _currentPrincipal.role === "admin" || _currentPrincipal.is_admin === true;
    const tasks = isAdmin
      ? [loadKnowledgeTab(), refreshSessionList(), loadSecretaryOpsWidget(), loadDeepResearchQueue(), loadResearchQuestionsQueue()]
      : [loadChatBucketChips(), refreshSessionList()];
    const bootResults = await Promise.allSettled(tasks);
    bootResults.forEach((r) => {
      if (r.status === "rejected") console.warn("Lỗi khởi nạp tab lúc boot:", r.reason);
    });
  }

  await bootstrapAuthAndWorkspace();
});
