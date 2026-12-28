/* Multi-Org Capabilities Registry & Knowledge Hub CRM Views
 * Registers "capabilities" (#crmViewCapabilities) and "knowledge" (#crmViewKnowledge)
 * with window.ISOCrmUI using strict XSS escaping, safeUrl validation, and RBAC fail-closed UI.
 */
(function () {
  "use strict";

  const CAP_CATEGORY_LABELS = Object.freeze({
    "": "Tất cả danh mục",
    STANDARD: "Tiêu chuẩn (ISO / TCVN)",
    LEGAL: "Văn bản pháp lý",
    CAPABILITY: "Hồ sơ năng lực (GCN / QĐ)",
    TEMPLATE: "Biểu mẫu & Tài liệu Drive",
    METHODOLOGY: "Phương pháp luận",
    SALES_PLAYBOOK: "Tài liệu Sales / Tư vấn",
    OTHER: "Khác",
  });

  const ORG_TYPE_LABELS = Object.freeze({
    CERT_BODY: "Tổ chức chứng nhận (CERT_BODY)",
    TESTING_LAB: "Phòng thử nghiệm (TESTING_LAB)",
    INSPECTION_BODY: "Tổ chức giám định (INSPECTION_BODY)",
    CALIBRATION_BODY: "Tổ chức hiệu chuẩn (CALIBRATION_BODY)",
    TRAINING_CONSULTING: "Đào tạo & Tư vấn (TRAINING_CONSULTING)",
    PARTNER: "Đối tác liên kết (PARTNER)",
  });

  const VISIBILITY_LABELS = Object.freeze({
    GENERAL: "Chung (GENERAL)",
    SALES_ONLY: "Nội bộ Sales",
    EXPERT_ONLY: "Chuyên gia (Delivery)",
    ADMIN_ONLY: "Chỉ Admin",
    RESTRICTED: "Hạn chế (Grant)",
  });

  const QUICK_KNOWLEDGE_TOPICS = ["ISO", "TCVN", "QCVN", "Nghị định", "Thông tư", "ISSQ"];

  const capState = {
    panelEl: null,
    initialized: false,
    loading: false,
    lockedMsg: "",
    orgs: [],
    groups: [],
    expiring: [],
    expiringExpanded: false,
    hits: [],
    total: 0,
    elapsedMs: null,
    filters: {
      q: "",
      org_code: "",
      group_code: "",
      standard_code: "",
      iaf_code: "",
      hs_code: "",
      test_parameter: "",
      only_active: true,
    },
  };

  const knowState = {
    panelEl: null,
    initialized: false,
    loading: false,
    syncing: false,
    lockedMsg: "",
    query: "",
    category: "",
    items: [],
    count: 0,
    elapsedMs: null,
    lastSyncResult: null,
  };

  let _modalEl = null;

  function _ui() {
    return window.ISOCrmUI || null;
  }

  function _esc(v) {
    const u = _ui();
    if (u && typeof u.esc === "function") return u.esc(v);
    return String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function _safeUrl(raw) {
    const u = _ui();
    if (u && typeof u.safeUrl === "function") return u.safeUrl(raw);
    const s = String(raw || "").trim();
    if (!s || s.startsWith("//")) return "";
    try {
      const parsed = new URL(s, window.location.origin);
      if (parsed.protocol === "http:" || parsed.protocol === "https:") {
        return s.startsWith("/") ? s : parsed.href;
      }
    } catch (_) {}
    return "";
  }

  function _fmtDate(iso) {
    const u = _ui();
    if (u && typeof u.fmtDate === "function") return u.fmtDate(iso);
    return iso ? String(iso) : "—";
  }

  function _toast(msg, type) {
    const u = _ui();
    if (u && typeof u.toast === "function") u.toast(msg, type);
  }

  function _setKpi(key, value, subtext) {
    const u = _ui();
    if (u && typeof u.setKpi === "function") u.setKpi(key, value, subtext);
  }

  function _getAccess() {
    const u = _ui();
    const user = u && typeof u.getPrincipal === "function" ? u.getPrincipal() : null;
    const isAdmin = !user || user.role === "admin" || user.is_admin === true;
    const perms = (user && user.permissions) || {};
    const canDelivery = isAdmin || perms.can_use_delivery !== false;
    return { user, isAdmin, canDelivery, canManageCerts: isAdmin || canDelivery };
  }

  function _isForbidden(err) {
    if (!err) return false;
    if (err.status === 403) return true;
    const msg = String(err.message || err || "");
    return /\b403\b|forbidden|không có quyền|từ chối|chỉ admin|chỉ chuyên gia/i.test(msg);
  }

  async function _apiJson(path, options) {
    const u = _ui();
    if (u && typeof u.api === "function") {
      return u.api(path, options);
    }
    const headers = new Headers((options && options.headers) || {});
    if (u && typeof u.applyAuthHeaders === "function") u.applyAuthHeaders(headers);
    const url = u && typeof u.apiUrl === "function" ? u.apiUrl(path) : path;
    const res = await fetch(url, { ...(options || {}), headers });
    if (!res.ok) {
      let detail = res.statusText || `HTTP ${res.status}`;
      try {
        const body = await res.json();
        detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail ?? body);
      } catch (_) {}
      const err = new Error(detail);
      err.status = res.status;
      throw err;
    }
    return res.json();
  }

  function _renderLockedCard(title, detail) {
    return `
      <div class="crm-locked-card">
        <h4>${_esc(title)}</h4>
        <p>${_esc(detail)}</p>
      </div>
    `;
  }

  function _renderValidityBadge(status, daysUntil, isPerpetual, expiryDate) {
    if (isPerpetual) {
      return `<span class="cap-badge-active">Vĩnh viễn</span>`;
    }
    const st = String(status || "").toUpperCase();
    const hasDays = typeof daysUntil === "number" && Number.isFinite(daysUntil);
    if (st === "EXPIRED" || (hasDays && daysUntil < 0)) {
      const suffix = hasDays ? ` (${Math.abs(daysUntil)} ngày trước)` : "";
      return `<span class="cap-badge-expired">Hết hạn${_esc(suffix)}</span>`;
    }
    if (st === "SUSPENDED" || st === "REVOKED") {
      const label = st === "SUSPENDED" ? "Tạm đình chỉ" : "Đã thu hồi";
      return `<span class="cap-badge-expired">${_esc(label)}</span>`;
    }
    if (st === "EXPIRING_SOON" || (hasDays && daysUntil >= 0 && daysUntil <= 60)) {
      const suffix = hasDays ? ` (còn ${daysUntil} ngày)` : expiryDate ? ` (${_fmtDate(expiryDate)})` : "";
      return `<span class="cap-badge-expiring">Sắp hết hạn${_esc(suffix)}</span>`;
    }
    if (st === "ACTIVE") {
      const suffix = hasDays ? ` (${daysUntil} ngày)` : expiryDate ? ` · ${_fmtDate(expiryDate)}` : "";
      return `<span class="cap-badge-active">Còn hiệu lực${_esc(suffix)}</span>`;
    }
    return `<span class="crm-badge crm-badge-muted">${_esc(st || "—")}</span>`;
  }

  function _renderSafeLink(rawUrl, label) {
    const safe = _safeUrl(rawUrl);
    if (!safe) return `<span class="crm-muted">—</span>`;
    return `<a href="${_esc(safe)}" target="_blank" rel="noopener noreferrer" class="crm-badge crm-badge-primary">${_esc(label)}</a>`;
  }

  function _closeModal() {
    if (_modalEl) {
      _modalEl.classList.add("hidden");
      _modalEl.innerHTML = "";
    }
  }

  function _ensureModal() {
    if (_modalEl) return _modalEl;
    const el = document.createElement("div");
    el.id = "crmCapHubModalBackdrop";
    el.className = "crm-modal-backdrop hidden";
    el.setAttribute("role", "dialog");
    el.setAttribute("aria-modal", "true");
    el.addEventListener("click", (ev) => {
      if (ev.target === el) _closeModal();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape" && _modalEl && !_modalEl.classList.contains("hidden")) {
        _closeModal();
      }
    });
    document.body.appendChild(el);
    _modalEl = el;
    return el;
  }

  function _openModal(title, bodyHtml) {
    const backdrop = _ensureModal();
    backdrop.innerHTML = `
      <div class="crm-modal-card">
        <div class="crm-card-header" style="margin-bottom:14px;">
          <h3>${_esc(title)}</h3>
          <button type="button" class="btn btn-secondary btn-sm" data-modal-close aria-label="Đóng hộp thoại">Đóng</button>
        </div>
        <div id="crmCapModalBody">${bodyHtml}</div>
      </div>
    `;
    backdrop.querySelector("[data-modal-close]")?.addEventListener("click", _closeModal);
    backdrop.classList.remove("hidden");
    return backdrop;
  }

  function _validateOptionalUrl(rawVal, fieldLabel) {
    const trimmed = String(rawVal || "").trim();
    if (!trimmed) return "";
    const safe = _safeUrl(trimmed);
    if (!safe || (!trimmed.startsWith("http://") && !trimmed.startsWith("https://"))) {
      throw new Error(`${fieldLabel} chỉ chấp nhận đường dẫn http:// hoặc https://.`);
    }
    return trimmed;
  }

  /* ============================================================================
   * VIEW 1: MULTI-ORG CAPABILITIES HUB (#crmViewCapabilities)
   * ============================================================================ */

  function _syncExpiringKpi() {
    const count = capState.expiring.length;
    if (count === 0) {
      _setKpi("expiring", 0, "Tất cả GCN còn hạn > 60 ngày");
      return;
    }
    const expiredCount = capState.expiring.filter(
      (c) => String(c.validity_status || "").toUpperCase() === "EXPIRED" || (typeof c.days_until_expiry === "number" && c.days_until_expiry < 0)
    ).length;
    const soonCount = Math.max(0, count - expiredCount);
    _setKpi("expiring", count, `${expiredCount} đã hết hạn · ${soonCount} sắp hết hạn`);
  }

  function _renderExpiringStrip() {
    const count = capState.expiring.length;
    const { canManageCerts } = _getAccess();
    const badgeCls = count > 0 ? "cap-badge-expiring" : "cap-badge-active";
    const statusLabel = count > 0 ? `${count} văn bản cần chú ý` : "Không có văn bản sắp hết hạn";

    let listHtml = "";
    if (capState.expiringExpanded) {
      if (count === 0) {
        listHtml = `<p class="crm-muted" style="margin:10px 0 0;">Tất cả giấy chứng nhận &amp; văn bản năng lực đều còn hiệu lực trên 60 ngày.</p>`;
      } else {
        const rows = capState.expiring
          .map((c) => {
            const url = c.attachment_pdf_url || c.drive_web_link;
            const editBtn =
              canManageCerts && c.cert_id
                ? `<button type="button" class="btn btn-secondary btn-sm" data-cap-drive-cert="${_esc(c.cert_id)}">Gắn/Sửa link Drive</button>`
                : "";
            return `
              <tr>
                <td><strong>${_esc(c.org_code)}</strong><div class="crm-muted">${_esc(c.org_name)}</div></td>
                <td><code>${_esc(c.cert_number)}</code><div class="crm-muted">${_esc(c.doc_type)}</div></td>
                <td>${_fmtDate(c.expiry_date)}</td>
                <td>${_renderValidityBadge(c.validity_status, c.days_until_expiry, c.is_perpetual, c.expiry_date)}</td>
                <td>${_renderSafeLink(url, "PDF/Drive")}</td>
                <td>${editBtn}</td>
              </tr>
            `;
          })
          .join("");
        listHtml = `
          <div class="crm-table-wrap" style="margin-top:12px;">
            <table class="crm-table">
              <thead>
                <tr>
                  <th>Tổ chức</th>
                  <th>Số văn bản / GCN</th>
                  <th>Ngày hết hạn</th>
                  <th>Trạng thái</th>
                  <th>Văn bản</th>
                  <th></th>
                </tr>
              </thead>
              <tbody>${rows}</tbody>
            </table>
          </div>
        `;
      }
    }

    return `
      <div class="crm-card">
        <div class="crm-card-header" style="margin-bottom:0;">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <h4>Cảnh báo Giấy chứng nhận / Văn bản sắp hết hạn (&le; 60 ngày)</h4>
            <span class="${badgeCls}">${_esc(statusLabel)}</span>
          </div>
          <button type="button" id="capToggleExpiringBtn" class="btn btn-secondary btn-sm">
            ${capState.expiringExpanded ? "Thu gọn" : `Xem chi tiết (${count})`}
          </button>
        </div>
        ${listHtml}
      </div>
    `;
  }

  function _renderCapSearchCard() {
    const { isAdmin, canManageCerts } = _getAccess();
    const orgOpts = capState.orgs
      .map(
        (o) =>
          `<option value="${_esc(o.org_code)}" ${capState.filters.org_code === o.org_code ? "selected" : ""}>${_esc(o.org_code)} — ${_esc(o.org_name)}${o.is_priority ? " ★" : ""}</option>`
      )
      .join("");
    const grpOpts = capState.groups
      .map(
        (g) =>
          `<option value="${_esc(g.group_code)}" ${capState.filters.group_code === g.group_code ? "selected" : ""}>${_esc(g.group_code)} — ${_esc(g.group_name_vi)}</option>`
      )
      .join("");
    const latencyText =
      typeof capState.elapsedMs === "number" && Number.isFinite(capState.elapsedMs)
        ? `${capState.elapsedMs.toFixed(1)} ms`
        : "— ms";

    return `
      <div class="crm-card">
        <div class="crm-card-header">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <h4>Tra cứu Năng lực Đa Tổ chức (FTS5)</h4>
            <span class="crm-latency-pill" title="Thời gian truy vấn FTS5 phía máy chủ">${_esc(latencyText)}</span>
            <span class="crm-muted">${_esc(capState.hits.length)} / ${_esc(capState.total)} kết quả</span>
          </div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            ${isAdmin ? `<button type="button" class="btn btn-secondary btn-sm" data-cap-action="open-org-modal">+ Tổ chức</button>` : ""}
            ${canManageCerts ? `<button type="button" class="btn btn-secondary btn-sm" data-cap-action="open-cert-modal">+ Văn bản / GCN năng lực</button>` : ""}
            ${canManageCerts ? `<button type="button" class="btn btn-primary btn-sm" data-cap-action="open-import-modal">Import Excel 20 sheet</button>` : ""}
          </div>
        </div>

        <form id="capSearchForm" style="display:flex;flex-direction:column;gap:10px;">
          <div class="crm-toolbar" style="padding:10px;gap:8px;">
            <input id="capFilterQ" type="search" value="${_esc(capState.filters.q)}" placeholder="Từ khóa năng lực, sản phẩm, tên phép thử..." style="flex:2;min-width:210px;" aria-label="Từ khóa năng lực" />
            <select id="capFilterOrg" style="flex:1;min-width:170px;" aria-label="Lọc theo tổ chức">
              <option value="">Tất cả tổ chức</option>
              ${orgOpts}
            </select>
            <select id="capFilterGroup" style="flex:1;min-width:170px;" aria-label="Lọc theo 7 nhóm hoạt động">
              <option value="">Tất cả 7 nhóm hoạt động</option>
              ${grpOpts}
            </select>
          </div>

          <div class="crm-toolbar" style="padding:10px;gap:8px;">
            <input id="capFilterStd" type="text" value="${_esc(capState.filters.standard_code)}" placeholder="Tiêu chuẩn (TCVN, QCVN, ISO...)" style="flex:1;min-width:155px;" aria-label="Tiêu chuẩn áp dụng" />
            <input id="capFilterIaf" type="text" value="${_esc(capState.filters.iaf_code)}" placeholder="Mã IAF (VD: 17)" style="width:125px;" aria-label="Mã IAF" />
            <input id="capFilterHs" type="text" value="${_esc(capState.filters.hs_code)}" placeholder="Mã HS (VD: 7213)" style="width:125px;" aria-label="Mã HS" />
            <input id="capFilterParam" type="text" value="${_esc(capState.filters.test_parameter)}" placeholder="Chỉ tiêu / phép thử..." style="flex:1;min-width:165px;" aria-label="Chỉ tiêu thử nghiệm" />
            <label class="check-label" style="white-space:nowrap;">
              <input id="capFilterOnlyActive" type="checkbox" ${capState.filters.only_active ? "checked" : ""} />
              Chỉ văn bản còn hiệu lực
            </label>
            <div style="display:flex;gap:6px;margin-left:auto;">
              <button type="submit" class="btn btn-primary btn-sm" ${capState.loading ? "disabled" : ""}>
                ${capState.loading ? "Đang tìm..." : "Tra cứu"}
              </button>
              <button type="button" id="capResetFilterBtn" class="btn btn-secondary btn-sm">Đặt lại</button>
            </div>
          </div>
        </form>
      </div>
    `;
  }

  function _renderCapResults() {
    if (capState.lockedMsg) {
      return _renderLockedCard("Không thể truy cập Danh mục Năng lực", capState.lockedMsg);
    }
    if (capState.loading && capState.hits.length === 0) {
      return `
        <div class="crm-empty-state">
          <h4>Đang tra cứu năng lực đa tổ chức...</h4>
          <p>Hệ thống đang truy vấn chỉ mục FTS5 và kiểm tra hiệu lực văn bản.</p>
        </div>
      `;
    }
    if (capState.hits.length === 0) {
      return `
        <div class="crm-empty-state">
          <h4>Chưa tìm thấy năng lực phù hợp</h4>
          <p>Thử điều chỉnh từ khóa, bỏ lọc nhóm/tổ chức, hoặc tắt bộ lọc "Chỉ văn bản còn hiệu lực" để xem cả văn bản hết hạn.</p>
        </div>
      `;
    }

    const { canManageCerts } = _getAccess();
    const rows = capState.hits
      .map((h) => {
        const codes = [
          h.standard_code ? `<span class="crm-badge crm-badge-primary">${_esc(h.standard_code)}</span>` : "",
          h.iaf_ea_code ? `<span class="crm-badge crm-badge-muted">IAF: ${_esc(h.iaf_ea_code)}</span>` : "",
          h.hs_code_hint ? `<span class="crm-badge crm-badge-muted">HS: ${_esc(h.hs_code_hint)}</span>` : "",
        ]
          .filter(Boolean)
          .join(" ");

        const driveUrl = h.attachment_pdf_url || h.drive_web_link;
        const driveAction =
          canManageCerts && h.cert_id
            ? `<button type="button" class="btn btn-secondary btn-sm" data-cap-drive-cert="${_esc(h.cert_id)}">Gắn/Sửa link Drive</button>`
            : "";

        return `
          <tr>
            <td>
              <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
                <strong>${_esc(h.org_code)}</strong>
                ${h.is_priority ? `<span class="crm-badge crm-badge-success">Ưu tiên</span>` : ""}
              </div>
              <div class="crm-muted">${_esc(h.org_name)}</div>
            </td>
            <td>
              <code>${_esc(h.cert_number || "—")}</code>
              <div style="margin-top:4px;display:flex;gap:4px;flex-wrap:wrap;">
                ${h.group_code ? `<span class="crm-badge">${_esc(h.group_code)}</span>` : ""}
                ${h.subtype_code ? `<span class="crm-badge crm-badge-muted">${_esc(h.subtype_code)}</span>` : ""}
              </div>
            </td>
            <td>
              <div style="font-weight:700;">${_esc(h.capability_name_vi)}</div>
              ${h.test_method_vi ? `<div class="crm-muted" style="margin-top:2px;">Chỉ tiêu / PP: ${_esc(h.test_method_vi)}</div>` : ""}
            </td>
            <td>
              <div style="display:flex;gap:4px;flex-wrap:wrap;">${codes || `<span class="crm-muted">—</span>`}</div>
            </td>
            <td>
              ${_renderValidityBadge(h.validity_status, h.days_until_expiry, h.is_perpetual, h.expiry_date)}
              ${!h.is_perpetual && h.expiry_date ? `<div class="crm-muted" style="margin-top:3px;">Hạn: ${_fmtDate(h.expiry_date)}</div>` : ""}
            </td>
            <td>${_renderSafeLink(driveUrl, "PDF/Drive")}</td>
            <td>${driveAction}</td>
          </tr>
        `;
      })
      .join("");

    return `
      <div class="crm-card">
        <div class="crm-table-wrap">
          <table class="crm-table">
            <thead>
              <tr>
                <th>Tổ chức</th>
                <th>Số GCN &amp; Nhóm</th>
                <th>Phạm vi năng lực</th>
                <th>Tiêu chuẩn / IAF / HS</th>
                <th>Hiệu lực</th>
                <th>Drive / PDF</th>
                <th>Thao tác</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function _renderCapabilitiesView() {
    if (!capState.panelEl) return;
    if (capState.lockedMsg && capState.orgs.length === 0) {
      capState.panelEl.innerHTML = _renderLockedCard("Phân hệ Năng lực Đa Tổ chức bị khóa", capState.lockedMsg);
      return;
    }
    capState.panelEl.innerHTML = `
      ${_renderExpiringStrip()}
      ${_renderCapSearchCard()}
      ${_renderCapResults()}
    `;
    _bindCapabilitiesEvents();
  }

  function _captureCapFiltersFromDom() {
    const qEl = document.getElementById("capFilterQ");
    const orgEl = document.getElementById("capFilterOrg");
    const grpEl = document.getElementById("capFilterGroup");
    const stdEl = document.getElementById("capFilterStd");
    const iafEl = document.getElementById("capFilterIaf");
    const hsEl = document.getElementById("capFilterHs");
    const paramEl = document.getElementById("capFilterParam");
    const activeEl = document.getElementById("capFilterOnlyActive");

    if (qEl) capState.filters.q = qEl.value.trim();
    if (orgEl) capState.filters.org_code = orgEl.value;
    if (grpEl) capState.filters.group_code = grpEl.value;
    if (stdEl) capState.filters.standard_code = stdEl.value.trim();
    if (iafEl) capState.filters.iaf_code = iafEl.value.trim();
    if (hsEl) capState.filters.hs_code = hsEl.value.trim();
    if (paramEl) capState.filters.test_parameter = paramEl.value.trim();
    if (activeEl) capState.filters.only_active = Boolean(activeEl.checked);
  }

  async function _fetchCapMetadata() {
    const [orgsRes, groupsRes, expRes] = await Promise.all([
      _apiJson("/api/v1/capabilities/organizations?active_only=true"),
      _apiJson("/api/v1/capabilities/groups"),
      _apiJson("/api/v1/capabilities/certificates/expiring?within_days=60"),
    ]);
    capState.orgs = Array.isArray(orgsRes.items) ? orgsRes.items : [];
    capState.groups = Array.isArray(groupsRes.items) ? groupsRes.items : [];
    capState.expiring = Array.isArray(expRes.items) ? expRes.items : [];
    _syncExpiringKpi();
  }

  async function _runCapSearch() {
    capState.loading = true;
    capState.lockedMsg = "";
    _renderCapabilitiesView();

    const params = new URLSearchParams();
    const f = capState.filters;
    if (f.q) params.set("q", f.q);
    if (f.org_code) params.set("org_code", f.org_code);
    if (f.group_code) params.set("group_code", f.group_code);
    if (f.standard_code) params.set("standard_code", f.standard_code);
    if (f.iaf_code) params.set("iaf_code", f.iaf_code);
    if (f.hs_code) params.set("hs_code", f.hs_code);
    if (f.test_parameter) params.set("test_parameter", f.test_parameter);
    params.set("only_active", f.only_active ? "true" : "false");
    params.set("limit", "50");

    try {
      const res = await _apiJson(`/api/v1/capabilities/search?${params.toString()}`);
      capState.hits = Array.isArray(res.items) ? res.items : [];
      capState.total = Number(res.total ?? capState.hits.length);
      capState.elapsedMs = typeof res.elapsed_ms === "number" ? res.elapsed_ms : null;
    } catch (err) {
      if (_isForbidden(err)) {
        capState.lockedMsg = err.message || "Tài khoản chưa được cấp quyền tra cứu năng lực.";
      } else {
        _toast(`Lỗi tra cứu năng lực: ${err?.message || err}`, "error");
      }
      capState.hits = [];
      capState.total = 0;
    } finally {
      capState.loading = false;
      _renderCapabilitiesView();
    }
  }

  function _openAddOrgModal() {
    const orgTypeOpts = Object.entries(ORG_TYPE_LABELS)
      .map(([k, label]) => `<option value="${_esc(k)}">${_esc(label)}</option>`)
      .join("");
    const backdrop = _openModal(
      "Thêm / Cập nhật Tổ chức Năng lực (Admin)",
      `
        <form id="capAddOrgForm" class="field" style="display:flex;flex-direction:column;gap:10px;">
          <div class="grid-2">
            <div class="field">
              <label for="orgModalCode">Mã tổ chức *</label>
              <input id="orgModalCode" name="org_code" placeholder="VD: ISSQ, QUATEST1" required />
            </div>
            <div class="field">
              <label for="orgModalType">Loại hình tổ chức</label>
              <select id="orgModalType" name="org_type">${orgTypeOpts}</select>
            </div>
          </div>
          <div class="field">
            <label for="orgModalName">Tên đầy đủ tổ chức *</label>
            <input id="orgModalName" name="org_name" placeholder="VD: Công ty Cổ phần Chứng nhận ISSQ" required />
          </div>
          <div class="grid-2">
            <div class="field">
              <label for="orgModalTax">Mã số thuế</label>
              <input id="orgModalTax" name="tax_code" placeholder="VD: 0101234567" />
            </div>
            <div class="field">
              <label for="orgModalRank">Thứ tự ưu tiên</label>
              <input id="orgModalRank" name="priority_rank" type="number" value="100" min="1" max="9999" />
            </div>
          </div>
          <div class="grid-2">
            <div class="field">
              <label for="orgModalWeb">Website (http/https)</label>
              <input id="orgModalWeb" name="website_url" type="url" placeholder="https://..." />
            </div>
            <div class="field">
              <label for="orgModalDriveId">Drive Folder ID</label>
              <input id="orgModalDriveId" name="drive_folder_id" placeholder="ID thư mục Google Drive" />
            </div>
          </div>
          <label class="check-label">
            <input id="orgModalPriority" name="is_priority" type="checkbox" />
            Tổ chức ưu tiên (hiển thị đầu danh sách tra cứu)
          </label>
          <div id="capOrgModalMsg" class="crm-muted" style="min-height:18px;"></div>
          <div style="display:flex;justify-content:flex-end;gap:8px;">
            <button type="submit" id="capOrgSubmitBtn" class="btn btn-primary btn-sm">Lưu tổ chức</button>
          </div>
        </form>
      `
    );

    const form = backdrop.querySelector("#capAddOrgForm");
    form?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const msgEl = backdrop.querySelector("#capOrgModalMsg");
      const btn = backdrop.querySelector("#capOrgSubmitBtn");
      const fd = new FormData(form);
      try {
        const websiteUrl = _validateOptionalUrl(fd.get("website_url"), "Website");
        if (btn) btn.disabled = true;
        if (msgEl) msgEl.textContent = "Đang lưu tổ chức...";
        await _apiJson("/api/v1/capabilities/organizations", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            org_code: String(fd.get("org_code") || "").trim(),
            org_name: String(fd.get("org_name") || "").trim(),
            org_type: String(fd.get("org_type") || "CERT_BODY"),
            is_priority: Boolean(backdrop.querySelector("#orgModalPriority")?.checked),
            priority_rank: Number(fd.get("priority_rank") || 100),
            tax_code: String(fd.get("tax_code") || "").trim(),
            website_url: websiteUrl,
            drive_folder_id: String(fd.get("drive_folder_id") || "").trim(),
            is_active: true,
          }),
        });
        _closeModal();
        _toast("Đã lưu tổ chức năng lực thành công.", "success");
        await _fetchCapMetadata();
        await _runCapSearch();
      } catch (err) {
        if (msgEl) msgEl.textContent = _isForbidden(err) ? `⛔ ${err.message}` : `Lỗi: ${err?.message || err}`;
      } finally {
        if (btn) btn.disabled = false;
      }
    });
  }

  function _openAddCertModal() {
    const orgOpts = capState.orgs
      .map((o) => `<option value="${_esc(o.org_code)}">${_esc(o.org_code)} — ${_esc(o.org_name)}</option>`)
      .join("");
    const backdrop = _openModal(
      "Thêm Văn bản / Giấy chứng nhận Năng lực",
      `
        <form id="capAddCertForm" class="field" style="display:flex;flex-direction:column;gap:10px;">
          <div class="grid-2">
            <div class="field">
              <label for="certModalOrg">Tổ chức *</label>
              <select id="certModalOrg" name="org_code" required>
                ${orgOpts || '<option value="">-- Chưa có tổ chức --</option>'}
              </select>
            </div>
            <div class="field">
              <label for="certModalNumber">Số văn bản / GCN *</label>
              <input id="certModalNumber" name="cert_number" placeholder="VD: 1026/TĐC-HCHQ" required />
            </div>
          </div>
          <div class="grid-2">
            <div class="field">
              <label for="certModalDocType">Loại văn bản</label>
              <input id="certModalDocType" name="doc_type" value="Giấy chứng nhận" />
            </div>
            <div class="field">
              <label for="certModalReg">Số đăng ký (VILAS / LAS / ĐK)</label>
              <input id="certModalReg" name="registration_number" placeholder="VD: VILAS 123" />
            </div>
          </div>
          <div class="grid-2">
            <div class="field">
              <label for="certModalIssuer">Cơ quan cấp</label>
              <input id="certModalIssuer" name="issuing_authority" placeholder="VD: Tổng cục TCĐLCL / BoA" />
            </div>
            <div class="field">
              <label for="certModalPublish">Trạng thái phát hành</label>
              <select id="certModalPublish" name="publish_status">
                <option value="PUBLISHED">PUBLISHED (Công khai nội bộ)</option>
                <option value="DRAFT">DRAFT (Nháp)</option>
                <option value="ARCHIVED">ARCHIVED (Lưu trữ)</option>
              </select>
            </div>
          </div>
          <div class="grid-2">
            <div class="field">
              <label for="certModalSigned">Ngày ký</label>
              <input id="certModalSigned" name="signed_date" type="date" />
            </div>
            <div class="field">
              <label for="certModalExpiry">Ngày hết hạn</label>
              <input id="certModalExpiry" name="expiry_date" type="date" />
            </div>
          </div>
          <div class="grid-2">
            <div class="field">
              <label for="certModalYears">Thời hạn (năm)</label>
              <input id="certModalYears" name="validity_years" type="number" step="0.5" min="0" placeholder="VD: 3 hoặc 5" />
            </div>
            <div class="field" style="display:flex;align-items:flex-end;padding-bottom:6px;">
              <label class="check-label">
                <input id="certModalPerpetual" name="is_perpetual" type="checkbox" />
                Vô thời hạn / Vĩnh viễn
              </label>
            </div>
          </div>
          <div class="grid-2">
            <div class="field">
              <label for="certModalDriveLink">Google Drive Web Link</label>
              <input id="certModalDriveLink" name="drive_web_link" type="url" placeholder="https://drive.google.com/..." />
            </div>
            <div class="field">
              <label for="certModalPdfUrl">Link PDF đính kèm</label>
              <input id="certModalPdfUrl" name="attachment_pdf_url" type="url" placeholder="https://..." />
            </div>
          </div>
          <div class="field">
            <label for="certModalNotes">Ghi chú</label>
            <textarea id="certModalNotes" name="notes_vi" rows="2" placeholder="Ghi chú phạm vi hoặc quyết định kèm theo..."></textarea>
          </div>
          <div id="capCertModalMsg" class="crm-muted" style="min-height:18px;"></div>
          <div style="display:flex;justify-content:flex-end;gap:8px;">
            <button type="submit" id="capCertSubmitBtn" class="btn btn-primary btn-sm">Lưu văn bản năng lực</button>
          </div>
        </form>
      `
    );

    const form = backdrop.querySelector("#capAddCertForm");
    form?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const msgEl = backdrop.querySelector("#capCertModalMsg");
      const btn = backdrop.querySelector("#capCertSubmitBtn");
      const fd = new FormData(form);
      try {
        const driveWebLink = _validateOptionalUrl(fd.get("drive_web_link"), "Google Drive Link");
        const pdfUrl = _validateOptionalUrl(fd.get("attachment_pdf_url"), "Link PDF");
        const rawYears = String(fd.get("validity_years") || "").trim();
        if (btn) btn.disabled = true;
        if (msgEl) msgEl.textContent = "Đang lưu văn bản năng lực...";
        await _apiJson("/api/v1/capabilities/certificates", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            org_code: String(fd.get("org_code") || "").trim(),
            cert_number: String(fd.get("cert_number") || "").trim(),
            doc_type: String(fd.get("doc_type") || "Giấy chứng nhận").trim(),
            registration_number: String(fd.get("registration_number") || "").trim(),
            issuing_authority: String(fd.get("issuing_authority") || "").trim(),
            signed_date: String(fd.get("signed_date") || "").trim(),
            validity_years: rawYears ? Number(rawYears) : null,
            is_perpetual: Boolean(backdrop.querySelector("#certModalPerpetual")?.checked),
            expiry_date: String(fd.get("expiry_date") || "").trim(),
            publish_status: String(fd.get("publish_status") || "PUBLISHED"),
            drive_web_link: driveWebLink,
            attachment_pdf_url: pdfUrl,
            notes_vi: String(fd.get("notes_vi") || "").trim(),
          }),
        });
        _closeModal();
        _toast("Đã lưu văn bản / GCN năng lực.", "success");
        await _fetchCapMetadata();
        await _runCapSearch();
      } catch (err) {
        if (msgEl) msgEl.textContent = _isForbidden(err) ? `⛔ ${err.message}` : `Lỗi: ${err?.message || err}`;
      } finally {
        if (btn) btn.disabled = false;
      }
    });
  }

  async function _openDriveLinkModal(certId) {
    if (!certId) return;
    let current = {};
    try {
      current = await _apiJson(`/api/v1/capabilities/certificates/${encodeURIComponent(certId)}/drive-link`);
    } catch (err) {
      if (_isForbidden(err)) {
        _toast(err.message || "Không có quyền sửa liên kết Drive.", "warn");
        return;
      }
      const fallback = capState.hits.find((h) => h.cert_id === certId) || capState.expiring.find((c) => c.cert_id === certId);
      current = fallback || { cert_id: certId };
    }

    const backdrop = _openModal(
      `Gắn / Sửa link Drive (${current.cert_number || certId})`,
      `
        <form id="capDriveLinkForm" class="field" style="display:flex;flex-direction:column;gap:10px;">
          <div class="crm-muted">
            Tổ chức: <strong>${_esc(current.org_code || "—")}</strong> · Số GCN: <code>${_esc(current.cert_number || certId)}</code>
          </div>
          <div class="field">
            <label for="dlDriveFileId">Google Drive File ID</label>
            <input id="dlDriveFileId" name="drive_file_id" value="${_esc(current.drive_file_id || "")}" placeholder="VD: 1AbCdEfGhIjKlMnOp..." />
          </div>
          <div class="field">
            <label for="dlDriveWebLink">Google Drive Web Link (https://...)</label>
            <input id="dlDriveWebLink" name="drive_web_link" type="url" value="${_esc(current.drive_web_link || "")}" placeholder="https://drive.google.com/file/d/.../view" />
          </div>
          <div class="field">
            <label for="dlPdfUrl">Link PDF đính kèm (https://...)</label>
            <input id="dlPdfUrl" name="attachment_pdf_url" type="url" value="${_esc(current.attachment_pdf_url || "")}" placeholder="https://..." />
          </div>
          <div id="capDriveLinkMsg" class="crm-muted" style="min-height:18px;"></div>
          <div style="display:flex;justify-content:flex-end;gap:8px;">
            <button type="submit" id="capDriveLinkSubmit" class="btn btn-primary btn-sm">Cập nhật liên kết Drive</button>
          </div>
        </form>
      `
    );

    const form = backdrop.querySelector("#capDriveLinkForm");
    form?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const msgEl = backdrop.querySelector("#capDriveLinkMsg");
      const btn = backdrop.querySelector("#capDriveLinkSubmit");
      const fd = new FormData(form);
      try {
        const driveWebLink = _validateOptionalUrl(fd.get("drive_web_link"), "Google Drive Web Link");
        const pdfUrl = _validateOptionalUrl(fd.get("attachment_pdf_url"), "Link PDF");
        if (btn) btn.disabled = true;
        if (msgEl) msgEl.textContent = "Đang cập nhật liên kết...";
        await _apiJson(`/api/v1/capabilities/certificates/${encodeURIComponent(certId)}/drive-link`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            drive_file_id: String(fd.get("drive_file_id") || "").trim(),
            drive_web_link: driveWebLink,
            attachment_pdf_url: pdfUrl,
          }),
        });
        _closeModal();
        _toast("Đã cập nhật liên kết Drive cho văn bản.", "success");
        await _fetchCapMetadata();
        await _runCapSearch();
      } catch (err) {
        if (msgEl) msgEl.textContent = _isForbidden(err) ? `⛔ ${err.message}` : `Lỗi: ${err?.message || err}`;
      } finally {
        if (btn) btn.disabled = false;
      }
    });
  }

  function _openImportModal() {
    const defaultOrg = capState.orgs.some((o) => o.org_code === "ISSQ")
      ? "ISSQ"
      : capState.orgs[0]?.org_code || "ISSQ";
    const orgOpts = capState.orgs.length
      ? capState.orgs
          .map(
            (o) =>
              `<option value="${_esc(o.org_code)}" ${o.org_code === defaultOrg ? "selected" : ""}>${_esc(o.org_code)} — ${_esc(o.org_name)}</option>`
          )
          .join("")
      : `<option value="ISSQ">ISSQ</option>`;

    const backdrop = _openModal(
      "Import Excel 20 sheet (ISSQ / Đối tác)",
      `
        <form id="capImportIssqForm" class="field" style="display:flex;flex-direction:column;gap:10px;">
          <div class="grid-2">
            <div class="field">
              <label for="importOrgCode">Tổ chức đích</label>
              <select id="importOrgCode" name="org_code">${orgOpts}</select>
            </div>
            <div class="field">
              <label for="importXlsxFile">Tệp bảng tính (.xlsx) *</label>
              <input id="importXlsxFile" name="file" type="file" accept=".xlsx" required />
            </div>
          </div>
          <label class="check-label">
            <input id="importDryRun" name="dry_run" type="checkbox" checked />
            Dry-Run (kiểm tra cấu trúc 20 sheet trước, chưa ghi vào CSDL)
          </label>
          <div id="capImportResultBox" class="crm-muted" style="min-height:18px;"></div>
          <div style="display:flex;justify-content:flex-end;gap:8px;">
            <button type="submit" id="capImportSubmitBtn" class="btn btn-primary btn-sm">Thực thi Import</button>
          </div>
        </form>
      `
    );

    const form = backdrop.querySelector("#capImportIssqForm");
    form?.addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const fileEl = backdrop.querySelector("#importXlsxFile");
      const orgEl = backdrop.querySelector("#importOrgCode");
      const dryEl = backdrop.querySelector("#importDryRun");
      const resBox = backdrop.querySelector("#capImportResultBox");
      const btn = backdrop.querySelector("#capImportSubmitBtn");
      const file = fileEl?.files?.[0];
      if (!file) return;

      const isDryRun = Boolean(dryEl?.checked);
      const fd = new FormData();
      fd.append("file", file);
      fd.append("org_code", orgEl?.value || "ISSQ");
      fd.append("dry_run", isDryRun ? "true" : "false");

      const u = _ui();
      const headers = new Headers();
      if (u && typeof u.applyAuthHeaders === "function") {
        u.applyAuthHeaders(headers);
      }
      const url = u && typeof u.apiUrl === "function"
        ? u.apiUrl("/api/v1/enterprise/capabilities/import-issq")
        : "/api/v1/enterprise/capabilities/import-issq";

      try {
        if (btn) btn.disabled = true;
        if (resBox) resBox.textContent = "Đang phân tích và import tệp Excel...";
        const resp = await fetch(url, { method: "POST", headers, body: fd });
        if (!resp.ok) {
          let detail = resp.statusText || `HTTP ${resp.status}`;
          try {
            const errJson = await resp.json();
            detail = typeof errJson.detail === "string" ? errJson.detail : JSON.stringify(errJson.detail ?? errJson);
          } catch (_) {}
          if (resp.status === 403) {
            if (resBox) resBox.innerHTML = _renderLockedCard("Không có quyền Import Excel", detail);
            return;
          }
          throw new Error(detail);
        }
        const report = await resp.json();
        const summary = isDryRun
          ? `Dry-Run thành công: ${report.sheet_count ?? 0} sheet · ${report.certificates_parsed ?? 0} GCN · ${report.legal_refs_parsed ?? 0} VB pháp lý · ${report.scopes_parsed ?? 0} phạm vi năng lực.`
          : `Import thành công: ${report.sheet_count ?? 0} sheet · ${report.certificates_imported ?? 0} GCN · ${report.scopes_imported ?? 0} phạm vi · ${report.catalog_docs_mirrored ?? 0} tài liệu Knowledge Hub.`;
        if (resBox) {
          resBox.innerHTML = `<div class="crm-card" style="padding:10px 12px;margin-top:4px;"><strong>${_esc(summary)}</strong></div>`;
        }
        _toast(summary, "success");
        if (!isDryRun) {
          await _fetchCapMetadata();
          await _runCapSearch();
        }
      } catch (err) {
        if (resBox) resBox.textContent = `Lỗi import Excel: ${err?.message || err}`;
        _toast(`Lỗi import Excel: ${err?.message || err}`, "error");
      } finally {
        if (btn) btn.disabled = false;
      }
    });
  }

  function _bindCapabilitiesEvents() {
    const panel = capState.panelEl;
    if (!panel) return;

    panel.querySelector("#capToggleExpiringBtn")?.addEventListener("click", () => {
      capState.expiringExpanded = !capState.expiringExpanded;
      _renderCapabilitiesView();
    });

    panel.querySelector('[data-cap-action="open-org-modal"]')?.addEventListener("click", _openAddOrgModal);
    panel.querySelector('[data-cap-action="open-cert-modal"]')?.addEventListener("click", _openAddCertModal);
    panel.querySelector('[data-cap-action="open-import-modal"]')?.addEventListener("click", _openImportModal);

    panel.querySelectorAll("[data-cap-drive-cert]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const cid = btn.getAttribute("data-cap-drive-cert");
        if (cid) _openDriveLinkModal(cid);
      });
    });

    panel.querySelector("#capSearchForm")?.addEventListener("submit", (ev) => {
      ev.preventDefault();
      _captureCapFiltersFromDom();
      _runCapSearch();
    });

    panel.querySelector("#capFilterOnlyActive")?.addEventListener("change", () => {
      _captureCapFiltersFromDom();
      _runCapSearch();
    });

    panel.querySelector("#capFilterOrg")?.addEventListener("change", () => {
      _captureCapFiltersFromDom();
      _runCapSearch();
    });

    panel.querySelector("#capFilterGroup")?.addEventListener("change", () => {
      _captureCapFiltersFromDom();
      _runCapSearch();
    });

    panel.querySelector("#capResetFilterBtn")?.addEventListener("click", () => {
      capState.filters = {
        q: "",
        org_code: "",
        group_code: "",
        standard_code: "",
        iaf_code: "",
        hs_code: "",
        test_parameter: "",
        only_active: true,
      };
      _runCapSearch();
    });
  }

  async function initCapabilities(panelEl) {
    capState.panelEl = panelEl;
    capState.initialized = true;
    _renderCapabilitiesView();
  }

  async function loadCapabilities(opts = {}) {
    if (!capState.panelEl) return;
    if (typeof opts.query === "string") {
      capState.filters.q = opts.query.trim();
    }
    capState.lockedMsg = "";
    try {
      await _fetchCapMetadata();
      await _runCapSearch();
    } catch (err) {
      if (_isForbidden(err)) {
        capState.lockedMsg = err.message || "Tài khoản chưa được cấp quyền truy cập Capability Registry.";
      } else {
        _toast(`Lỗi tải Capability Registry: ${err?.message || err}`, "error");
      }
      _renderCapabilitiesView();
    }
  }

  async function onCapabilitiesSearch(query) {
    capState.filters.q = String(query || "").trim();
    if (capState.orgs.length === 0 || capState.groups.length === 0) {
      try {
        await _fetchCapMetadata();
      } catch (err) {
        if (_isForbidden(err)) {
          capState.lockedMsg = err.message || "Tài khoản chưa được cấp quyền truy cập Capability Registry.";
          _renderCapabilitiesView();
          return;
        }
      }
    }
    await _runCapSearch();
  }

  function onCapabilitiesPrincipalChange() {
    if (capState.initialized) {
      _renderCapabilitiesView();
    }
  }

  /* ============================================================================
   * VIEW 2: KNOWLEDGE HUB & DRIVE (#crmViewKnowledge)
   * ============================================================================ */

  function _parseTags(tagsJson) {
    if (Array.isArray(tagsJson)) return tagsJson.map(String);
    try {
      const parsed = JSON.parse(String(tagsJson || "[]"));
      return Array.isArray(parsed) ? parsed.map(String) : [];
    } catch (_) {
      return [];
    }
  }

  function _renderKnowledgeToolbar() {
    const { isAdmin } = _getAccess();
    const catOpts = Object.entries(CAP_CATEGORY_LABELS)
      .map(
        ([k, lbl]) =>
          `<option value="${_esc(k)}" ${knowState.category === k ? "selected" : ""}>${_esc(lbl)}</option>`
      )
      .join("");
    const latencyText =
      typeof knowState.elapsedMs === "number" && Number.isFinite(knowState.elapsedMs)
        ? `${knowState.elapsedMs.toFixed(1)} ms`
        : "— ms";
    const topicChips = QUICK_KNOWLEDGE_TOPICS.map(
      (topic) =>
        `<button type="button" class="crm-inner-tab-btn ${knowState.query === topic ? "active" : ""}" data-know-topic="${_esc(topic)}">${_esc(topic)}</button>`
    ).join("");

    const syncBanner = knowState.lastSyncResult
      ? `<div class="crm-muted" style="margin-top:8px;">Đã đồng bộ: <strong>${_esc(knowState.lastSyncResult.synced_drive ?? 0)}</strong> tài liệu Drive · <strong>${_esc(knowState.lastSyncResult.synced_legal ?? 0)}</strong> văn bản pháp lý.</div>`
      : "";

    return `
      <div class="crm-card">
        <div class="crm-card-header">
          <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
            <h4>Kho Tri thức &amp; Tài liệu Google Drive</h4>
            <span class="crm-latency-pill">${_esc(latencyText)}</span>
            <span class="crm-muted">${_esc(knowState.count)} kết quả</span>
          </div>
          ${
            isAdmin
              ? `<button type="button" id="knowSyncDriveBtn" class="btn btn-secondary btn-sm" ${knowState.syncing ? "disabled" : ""}>
                  ${knowState.syncing ? "Đang đồng bộ..." : "Đồng bộ Drive → Catalog"}
                </button>`
              : ""
          }
        </div>

        <form id="knowSearchForm" class="crm-toolbar" style="padding:10px;gap:8px;">
          <input id="knowFilterQ" type="search" value="${_esc(knowState.query)}" placeholder="Tìm tiêu chuẩn ISO/TCVN/QCVN, văn bản pháp lý, hồ sơ năng lực, mẫu biểu..." style="flex:2;min-width:220px;" aria-label="Từ khóa Kho Tri thức" />
          <select id="knowFilterCategory" style="flex:1;min-width:190px;" aria-label="Danh mục tài liệu">
            ${catOpts}
          </select>
          <button type="submit" class="btn btn-primary btn-sm" ${knowState.loading ? "disabled" : ""}>
            ${knowState.loading ? "Đang tìm..." : "Tra cứu"}
          </button>
          <button type="button" id="knowClearBtn" class="btn btn-secondary btn-sm">Xóa lọc</button>
        </form>

        <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;margin-top:10px;">
          <span class="crm-muted">Gợi ý nhanh:</span>
          ${topicChips}
        </div>
        ${syncBanner}
      </div>
    `;
  }

  function _renderKnowledgeResults() {
    if (knowState.lockedMsg) {
      return _renderLockedCard("Không thể truy cập Kho Tri thức & Drive", knowState.lockedMsg);
    }
    if (knowState.loading && knowState.items.length === 0) {
      return `
        <div class="crm-empty-state">
          <h4>Đang tra cứu Kho Tri thức FTS5...</h4>
          <p>Đang kiểm tra danh mục tài liệu theo phân quyền RBAC.</p>
        </div>
      `;
    }
    if (knowState.items.length === 0) {
      const msg = knowState.query
        ? "Không tìm thấy tài liệu nào khớp từ khóa hoặc danh mục đã chọn."
        : "Nhập từ khóa hoặc chọn một chủ đề gợi ý phía trên để tra cứu tài liệu, tóm tắt tiếng Việt và liên kết Google Drive.";
      return `
        <div class="crm-empty-state">
          <h4>${knowState.query ? "Không có kết quả phù hợp" : "Sẵn sàng tra cứu Kho Tri thức"}</h4>
          <p>${_esc(msg)}</p>
        </div>
      `;
    }

    const rows = knowState.items
      .map((d) => {
        const catLabel = CAP_CATEGORY_LABELS[d.category] || d.category || "OTHER";
        const visLabel = VISIBILITY_LABELS[d.visibility_scope] || d.visibility_scope || "GENERAL";
        const tags = _parseTags(d.tags_json)
          .slice(0, 5)
          .map((t) => `<span class="crm-badge crm-badge-muted">#${_esc(t)}</span>`)
          .join(" ");
        const dateNote = [
          d.effective_date ? `Hiệu lực: ${_fmtDate(d.effective_date)}` : "",
          d.expiry_date ? `Hết hạn: ${_fmtDate(d.expiry_date)}` : "",
        ]
          .filter(Boolean)
          .join(" · ");

        return `
          <tr>
            <td>
              <code>${_esc(d.doc_code || d.doc_id)}</code>
              ${d.rag_bucket ? `<div class="crm-muted" style="margin-top:3px;">${_esc(d.rag_bucket)}</div>` : ""}
            </td>
            <td>
              <div style="font-weight:800;">${_esc(d.title)}</div>
              ${d.summary_vi ? `<div class="crm-muted" style="margin-top:4px;line-height:1.45;">${_esc(d.summary_vi)}</div>` : ""}
              ${d.issuer_org ? `<div class="crm-muted" style="margin-top:3px;">Ban hành: ${_esc(d.issuer_org)}</div>` : ""}
              ${tags ? `<div style="display:flex;gap:4px;flex-wrap:wrap;margin-top:5px;">${tags}</div>` : ""}
            </td>
            <td>
              <div style="display:flex;flex-direction:column;gap:4px;align-items:flex-start;">
                <span class="crm-badge crm-badge-primary">${_esc(catLabel)}</span>
                <span class="crm-badge">${_esc(visLabel)}</span>
              </div>
            </td>
            <td>
              ${_renderValidityBadge(d.validity_status, null, false, d.expiry_date)}
              ${dateNote ? `<div class="crm-muted" style="margin-top:4px;">${_esc(dateNote)}</div>` : ""}
            </td>
            <td>${_renderSafeLink(d.drive_web_link, "Mở Drive")}</td>
          </tr>
        `;
      })
      .join("");

    return `
      <div class="crm-card">
        <div class="crm-table-wrap">
          <table class="crm-table">
            <thead>
              <tr>
                <th>Mã tài liệu</th>
                <th>Tiêu đề &amp; Tóm tắt tiếng Việt</th>
                <th>Danh mục &amp; Phạm vi</th>
                <th>Hiệu lực</th>
                <th>Google Drive</th>
              </tr>
            </thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      </div>
    `;
  }

  function _renderKnowledgeView() {
    if (!knowState.panelEl) return;
    knowState.panelEl.innerHTML = `
      ${_renderKnowledgeToolbar()}
      ${_renderKnowledgeResults()}
    `;
    _bindKnowledgeEvents();
  }

  async function _runKnowledgeSearch() {
    knowState.loading = true;
    knowState.lockedMsg = "";
    _renderKnowledgeView();

    const params = new URLSearchParams();
    params.set("q", knowState.query);
    if (knowState.category) params.set("category", knowState.category);
    params.set("limit", "30");

    const t0 = typeof performance !== "undefined" ? performance.now() : Date.now();
    try {
      const res = await _apiJson(`/api/v1/enterprise/knowledge/search?${params.toString()}`);
      const t1 = typeof performance !== "undefined" ? performance.now() : Date.now();
      knowState.elapsedMs = Math.max(0, t1 - t0);
      knowState.items = Array.isArray(res.items) ? res.items : [];
      knowState.count = Number(res.count ?? knowState.items.length);
      _setKpi(
        "knowledge",
        knowState.count,
        knowState.query ? `Khớp từ khóa "${knowState.query}"` : "Nhập từ khóa để tra cứu"
      );
    } catch (err) {
      if (_isForbidden(err)) {
        knowState.lockedMsg = err.message || "Tài khoản chưa được cấp quyền xem Kho Tri thức.";
      } else {
        _toast(`Lỗi tra cứu Kho Tri thức: ${err?.message || err}`, "error");
      }
      knowState.items = [];
      knowState.count = 0;
    } finally {
      knowState.loading = false;
      _renderKnowledgeView();
    }
  }

  async function _runSyncDriveCatalog() {
    knowState.syncing = true;
    _renderKnowledgeView();
    try {
      const res = await _apiJson("/api/v1/enterprise/knowledge/sync-drive-catalog", {
        method: "POST",
      });
      knowState.lastSyncResult = res;
      const totalSynced = Number(res.synced_drive || 0) + Number(res.synced_legal || 0);
      _setKpi("knowledge", totalSynced, `Drive: ${res.synced_drive ?? 0} · Pháp lý: ${res.synced_legal ?? 0}`);
      _toast(`Đã đồng bộ Drive=${res.synced_drive ?? 0}, Pháp lý=${res.synced_legal ?? 0}.`, "success");
      if (knowState.query) {
        await _runKnowledgeSearch();
      }
    } catch (err) {
      if (_isForbidden(err)) {
        _toast(err.message || "Chỉ Admin mới có quyền đồng bộ Drive → Catalog.", "warn");
      } else {
        _toast(`Lỗi đồng bộ Drive → Catalog: ${err?.message || err}`, "error");
      }
    } finally {
      knowState.syncing = false;
      _renderKnowledgeView();
    }
  }

  function _bindKnowledgeEvents() {
    const panel = knowState.panelEl;
    if (!panel) return;

    panel.querySelector("#knowSearchForm")?.addEventListener("submit", (ev) => {
      ev.preventDefault();
      knowState.query = (panel.querySelector("#knowFilterQ")?.value || "").trim();
      knowState.category = panel.querySelector("#knowFilterCategory")?.value || "";
      _runKnowledgeSearch();
    });

    panel.querySelector("#knowFilterCategory")?.addEventListener("change", () => {
      knowState.query = (panel.querySelector("#knowFilterQ")?.value || "").trim();
      knowState.category = panel.querySelector("#knowFilterCategory")?.value || "";
      if (knowState.query) {
        _runKnowledgeSearch();
      } else {
        _renderKnowledgeView();
      }
    });

    panel.querySelector("#knowClearBtn")?.addEventListener("click", () => {
      knowState.query = "";
      knowState.category = "";
      knowState.items = [];
      knowState.count = 0;
      knowState.elapsedMs = null;
      _setKpi("knowledge", 0, "Nhập từ khóa để tra cứu");
      _renderKnowledgeView();
    });

    panel.querySelectorAll("[data-know-topic]").forEach((btn) => {
      btn.addEventListener("click", () => {
        knowState.query = btn.getAttribute("data-know-topic") || "";
        _runKnowledgeSearch();
      });
    });

    panel.querySelector("#knowSyncDriveBtn")?.addEventListener("click", _runSyncDriveCatalog);
  }

  async function initKnowledge(panelEl) {
    knowState.panelEl = panelEl;
    knowState.initialized = true;
    _renderKnowledgeView();
  }

  async function loadKnowledge(opts = {}) {
    if (!knowState.panelEl) return;
    if (typeof opts.query === "string") {
      knowState.query = opts.query.trim();
    }
    if (knowState.query) {
      await _runKnowledgeSearch();
    } else {
      _setKpi("knowledge", knowState.count, "Nhập từ khóa để tra cứu");
      _renderKnowledgeView();
    }
  }

  async function onKnowledgeSearch(query) {
    knowState.query = String(query || "").trim();
    await _runKnowledgeSearch();
  }

  function onKnowledgePrincipalChange() {
    if (knowState.initialized) {
      _renderKnowledgeView();
    }
  }

  function registerAll() {
    const u = _ui();
    if (!u || typeof u.registerView !== "function") {
      console.warn("[crm_capabilities_hub] window.ISOCrmUI.registerView is unavailable.");
      return;
    }
    u.registerView("capabilities", {
      init: initCapabilities,
      load: loadCapabilities,
      onSearch: onCapabilitiesSearch,
      onPrincipalChange: onCapabilitiesPrincipalChange,
    });
    u.registerView("knowledge", {
      init: initKnowledge,
      load: loadKnowledge,
      onSearch: onKnowledgeSearch,
      onPrincipalChange: onKnowledgePrincipalChange,
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", registerAll);
  } else {
    registerAll();
  }
})();
