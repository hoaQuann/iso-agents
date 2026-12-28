/* Enterprise ISO CRM 360 — Accounts 360 & 7-Folder Drive Workspace
 * Registers "accounts" view on window.ISOCrmUI (#crmViewAccounts).
 * Pure vanilla ES6+, zero external dependencies, strict esc() & safeUrl() hygiene.
 */
(function () {
  "use strict";

  const ACCOUNT_STATUS_OPTIONS = [
    { value: "ACTIVE", label: "ACTIVE — Đang hoạt động" },
    { value: "LEAD", label: "LEAD — Tiềm năng" },
    { value: "INACTIVE", label: "INACTIVE — Tạm ngưng" },
    { value: "ARCHIVED", label: "ARCHIVED — Đã đóng / Lưu trữ" },
  ];

  const BUSINESS_LINE_OPTIONS = [
    { value: "CONSULTING", label: "CONSULTING — Tư vấn HTQL" },
    { value: "CERTIFICATION", label: "CERTIFICATION — Chứng nhận" },
    { value: "TESTING", label: "TESTING — Thử nghiệm / Lab" },
    { value: "TRAINING", label: "TRAINING — Đào tạo" },
    { value: "INSPECTION", label: "INSPECTION — Giám định / Kiểm định" },
  ];

  const HITL_STAGE_OPTIONS = [
    "NONE",
    "HITL_1_PLAN",
    "HITL_2_DOCS",
    "HITL_3_FORMS",
    "HANDED_OVER",
  ];

  const LIFECYCLE_STATUS_OPTIONS = [
    "LEAD",
    "QUOTED",
    "CONTRACTED",
    "IN_DELIVERY",
    "COMPLETED",
    "ARCHIVED",
  ];

  const ACTIVITY_TYPE_OPTIONS = [
    { value: "NOTE", label: "Ghi chú (NOTE)" },
    { value: "CALL", label: "Cuộc gọi (CALL)" },
    { value: "EMAIL", label: "Email (EMAIL)" },
    { value: "MEETING", label: "Họp / Khảo sát (MEETING)" },
    { value: "HANDOFF", label: "Bàn giao (HANDOFF)" },
  ];

  const ACTIVITY_CHANNEL_OPTIONS = ["WEB", "PHONE", "EMAIL", "ZALO", "TELEGRAM", "ONSITE"];

  const WORKSPACE_FOLDERS = [
    { key: "00_LEGAL", name: "00_Ho_So_Phap_Ly_Doanh_Nghiep", title: "00 · Pháp lý DN", desc: "ĐKKD, MST, hồ sơ năng lực" },
    { key: "01_CONSULTING", name: "01_Tu_Van_Xay_Dung_He_Thong", title: "01 · Tư vấn HTQL", desc: "Quy trình, sổ tay, HITL #2/#3" },
    { key: "02_CERTIFICATION", name: "02_Chung_Nhan_HTQL_Hop_Chuan_Hop_Quy", title: "02 · Chứng nhận", desc: "Đánh giá, GCN ISO/HC/HQ" },
    { key: "03_TESTING", name: "03_Thu_Nghiem_Hieu_Chuan_Lab", title: "03 · Thử nghiệm & Lab", desc: "Kết quả thử nghiệm, hiệu chuẩn" },
    { key: "04_TRAINING", name: "04_Dao_Tao_Nhan_Thuc_DGNB", title: "04 · Đào tạo", desc: "Học viên, chứng chỉ ĐGNB" },
    { key: "05_INSPECTION", name: "05_Giam_Dinh_Kiem_Dinh", title: "05 · Giám định", desc: "Chứng thư giám định, kiểm định" },
    { key: "06_SALES", name: "06_Bao_Gia_Hop_Dong_Nghiem_Thu", title: "06 · Sales & Hợp đồng", desc: "Báo giá, hợp đồng, nghiệm thu" },
  ];

  const _state = {
    panelEl: null,
    accounts: [],
    selectedAccountId: "",
    selectedAccount: null,
    activeInnerTab: "profile",
    searchQuery: "",
    statusFilter: "",
    contacts: [],
    engagements: [],
    engagementFilterLine: "",
    folders: [],
    allFiles: [],
    folderFiles: [],
    selectedFolderKey: "00_LEGAL",
    activities: [],
    salesSessions: [],
    deliveryProjects: [],
    memoryFacts: [],
    listLoading: false,
    detailLoading: false,
    filesLoading: false,
    listSeq: 0,
    selectSeq: 0,
    forbiddenMessage: "",
    detailForbiddenMessage: "",
    adminUsers: [],
    adminUsersLoaded: false,
    searchDebounceTimer: null,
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

  function _fmtDate(iso) {
    const fn = _ui().fmtDate;
    return typeof fn === "function" ? fn(iso) : String(iso || "—");
  }

  function _fmtBytes(bytes) {
    const fn = _ui().fmtBytes;
    return typeof fn === "function" ? fn(bytes) : `${Number(bytes || 0)} B`;
  }

  function _fmtVnd(val) {
    const fn = _ui().fmtVnd;
    return typeof fn === "function" ? fn(val) : `${Math.round(Number(val || 0)).toLocaleString("vi-VN")} đ`;
  }

  function _toast(msg, type = "info") {
    const fn = _ui().toast;
    if (typeof fn === "function") fn(msg, type);
  }

  function _setKpi(key, val, sub) {
    const fn = _ui().setKpi;
    if (typeof fn === "function") fn(key, val, sub);
  }

  function _isForbidden(err) {
    if (!err) return false;
    if (Number(err.status) === 403) return true;
    const msg = String(err.message || err || "");
    return /\b403\b|forbidden|khong co quyen|không có quyền|chi admin|chỉ admin|chỉ quản trị/i.test(msg);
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
    if (document.getElementById("crmAccountsWorkspaceStyles")) return;
    const style = document.createElement("style");
    style.id = "crmAccountsWorkspaceStyles";
    style.textContent = `
      .crm-acc-master-head { display:flex; flex-direction:column; gap:8px; margin-bottom:10px; }
      .crm-acc-master-top { display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; }
      .crm-acc-master-top h4 { margin:0; font-size:15px; font-weight:800; color:var(--text); }
      .crm-acc-filter-row { display:grid; grid-template-columns:minmax(0,1fr) 132px; gap:6px; }
      .crm-acc-input, .crm-acc-select, .crm-acc-textarea {
        width:100%; min-width:0; border:1px solid var(--crm-border); border-radius:9px;
        padding:7px 10px; font-size:13px; font-weight:600; background:var(--crm-surface-alt); color:var(--text);
      }
      .crm-acc-input:focus, .crm-acc-select:focus, .crm-acc-textarea:focus {
        outline:none; border-color:var(--primary); box-shadow:0 0 0 3px var(--focus-ring);
      }
      .crm-acc-list-title { font-size:13.5px; font-weight:800; color:var(--text); line-height:1.3; }
      .crm-acc-list-meta { display:flex; align-items:center; justify-content:space-between; gap:6px; flex-wrap:wrap; font-size:11.5px; color:var(--muted); font-weight:600; }
      .crm-acc-detail-head {
        display:flex; align-items:flex-start; justify-content:space-between; gap:12px; flex-wrap:wrap;
        padding-bottom:12px; margin-bottom:12px; border-bottom:1px solid var(--crm-border);
      }
      .crm-acc-detail-title { margin:0; font-size:18px; font-weight:800; color:var(--text); line-height:1.25; }
      .crm-acc-meta-pills { display:flex; align-items:center; gap:6px; flex-wrap:wrap; margin-top:6px; }
      .crm-acc-bridge-bar { display:flex; align-items:center; gap:6px; flex-wrap:wrap; }
      .crm-acc-section-bar { display:flex; align-items:center; justify-content:space-between; gap:10px; flex-wrap:wrap; margin-bottom:10px; }
      .crm-acc-form-grid { display:grid; grid-template-columns:repeat(2, minmax(0,1fr)); gap:10px; }
      .crm-acc-field { display:flex; flex-direction:column; gap:4px; min-width:0; }
      .crm-acc-field label { font-size:12px; font-weight:700; color:var(--muted); }
      .crm-acc-field-full { grid-column:1 / -1; }
      .crm-acc-actions { display:flex; align-items:center; gap:8px; flex-wrap:wrap; margin-top:12px; }
      .crm-acc-upload-box {
        display:flex; align-items:center; gap:8px; flex-wrap:wrap; padding:10px 12px; margin:12px 0;
        border-radius:var(--crm-radius-sm); background:var(--crm-surface-alt); border:1px dashed var(--crm-border-strong);
      }
      .crm-acc-timeline { display:flex; flex-direction:column; gap:8px; margin-top:10px; }
      .crm-acc-timeline-item {
        padding:10px 12px; border-radius:var(--crm-radius-sm); background:var(--crm-surface-alt);
        border:1px solid var(--crm-border); display:flex; flex-direction:column; gap:4px;
      }
      .crm-acc-timeline-head { display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; font-size:12px; }
      .crm-acc-error-box {
        padding:9px 12px; border-radius:9px; font-size:12.5px; font-weight:700; margin-bottom:10px;
        background:rgba(239,68,68,0.14); color:#dc2626; border:1px solid rgba(239,68,68,0.45);
      }
      html[data-theme="dark"] .crm-acc-error-box { color:#fecaca; }
      .crm-btn-danger {
        background:rgba(239,68,68,0.14); color:#dc2626; border:1px solid rgba(239,68,68,0.42);
      }
      html[data-theme="dark"] .crm-btn-danger { color:#fecaca; }
      .crm-btn-danger:hover:not(:disabled) { background:rgba(239,68,68,0.24); }
      .crm-acc-ssot-grid {
        display:grid; grid-template-columns:repeat(3, minmax(0,1fr)); gap:10px; margin-bottom:14px;
      }
      .crm-acc-ssot-card {
        display:flex; flex-direction:column; gap:6px; padding:11px 12px;
        border-radius:var(--crm-radius-sm); background:var(--crm-surface-alt); border:1px solid var(--crm-border);
      }
      .crm-acc-ssot-head { display:flex; align-items:center; justify-content:space-between; gap:6px; font-size:12.5px; font-weight:800; }
      .crm-acc-ssot-list { display:flex; flex-direction:column; gap:6px; max-height:175px; overflow-y:auto; }
      .crm-acc-ssot-item {
        padding:6px 8px; border-radius:8px; background:var(--crm-surface); border:1px solid var(--crm-border);
        font-size:12px; display:flex; flex-direction:column; gap:2px;
      }
      .crm-acc-facts { display:flex; flex-direction:column; gap:4px; margin:0; padding-left:16px; font-size:12px; color:var(--text); }
      @media (max-width:920px) {
        .crm-acc-ssot-grid { grid-template-columns:minmax(0,1fr); }
      }
      @media (max-width:720px) {
        .crm-acc-filter-row, .crm-acc-form-grid { grid-template-columns:minmax(0,1fr); }
      }
    `;
    document.head.appendChild(style);
  }

  function _statusBadgeClass(status) {
    const s = String(status || "").toUpperCase();
    if (s === "ACTIVE" || s === "SYNCED" || s === "COMPLETED") return "crm-badge-success";
    if (s === "LEAD" || s === "PROSPECT" || s === "QUOTED" || s === "CONTRACTED" || s === "IN_DELIVERY") return "crm-badge-primary";
    if (s === "INACTIVE" || s === "ON_HOLD" || s === "LOCAL_ONLY" || s === "PENDING") return "crm-badge-warn";
    if (s === "ARCHIVED" || s === "CLOSED") return "crm-badge-muted";
    return "crm-badge-muted";
  }

  function _renderLockedCard(title, message) {
    return `
      <div class="crm-locked-card">
        <h4>${_esc(title)}</h4>
        <p>${_esc(message || "Tài khoản hiện tại chưa được cấp quyền truy cập dữ liệu này.")}</p>
      </div>
    `;
  }

  function _renderEmptyState(title, message, actionHtml = "") {
    return `
      <div class="crm-empty-state">
        <h4>${_esc(title)}</h4>
        <p>${_esc(message)}</p>
        ${actionHtml}
      </div>
    `;
  }

  function _updateKpis() {
    const total = _state.accounts.length;
    const activeCount = _state.accounts.filter((a) => String(a.status).toUpperCase() === "ACTIVE").length;
    const leadCount = _state.accounts.filter((a) => String(a.status).toUpperCase() === "LEAD").length;
    _setKpi("accounts", total, `${activeCount} hoạt động • ${leadCount} tiềm năng`);

    if (_state.selectedAccount) {
      const engTotal = _state.engagements.length;
      const running = _state.engagements.filter((e) =>
        ["CONTRACTED", "IN_DELIVERY"].includes(String(e.lifecycle_status || "").toUpperCase())
      ).length;
      const label = _state.selectedAccount.short_name || _state.selectedAccount.company_name;
      _setKpi("engagements", engTotal, `${running} đang triển khai • ${label}`);
    } else {
      _setKpi("engagements", 0, total ? "Chọn doanh nghiệp để xem" : "Chưa có nghiệp vụ");
    }
  }

  function _renderShell() {
    if (!_state.panelEl) return;
    _state.panelEl.innerHTML = `
      <div class="crm-master-detail">
        <div class="crm-master-pane">
          <div class="crm-acc-master-head">
            <div class="crm-acc-master-top">
              <h4>Danh bạ Doanh nghiệp 360</h4>
              <button type="button" id="crmAccBtnCreate" class="btn btn-primary btn-sm">+ Tạo Doanh nghiệp 360</button>
            </div>
            <div class="crm-acc-filter-row">
              <input id="crmAccSearchInput" class="crm-acc-input" type="search" value="${_esc(_state.searchQuery)}" placeholder="Tìm tên, MST, mã KH..." aria-label="Tìm doanh nghiệp CRM" />
              <select id="crmAccStatusFilter" class="crm-acc-select" aria-label="Lọc trạng thái doanh nghiệp">
                <option value="" ${_state.statusFilter === "" ? "selected" : ""}>Tất cả</option>
                ${ACCOUNT_STATUS_OPTIONS.map(
                  (opt) => `<option value="${_esc(opt.value)}" ${_state.statusFilter === opt.value ? "selected" : ""}>${_esc(opt.value)}</option>`
                ).join("")}
              </select>
            </div>
          </div>
          <div id="crmAccMasterList" class="crm-master-list"></div>
        </div>
        <div id="crmAccDetailPane" class="crm-detail-pane"></div>
      </div>
      <div id="crmAccModalHost"></div>
    `;
    _bindShellEvents();
  }

  function _renderMasterList() {
    const listEl = document.getElementById("crmAccMasterList");
    if (!listEl) return;

    if (_state.forbiddenMessage) {
      listEl.innerHTML = _renderLockedCard("Không có quyền truy cập CRM 360", _state.forbiddenMessage);
      return;
    }
    if (_state.listLoading) {
      listEl.innerHTML = `<div class="crm-muted" style="padding:12px;">Đang tải danh sách doanh nghiệp...</div>`;
      return;
    }
    if (!_state.accounts.length) {
      listEl.innerHTML = _renderEmptyState(
        "Chưa có hồ sơ doanh nghiệp",
        _state.searchQuery || _state.statusFilter
          ? "Không tìm thấy doanh nghiệp khớp bộ lọc hiện tại."
          : "Nhấn '+ Tạo Doanh nghiệp 360' để thêm khách hàng đầu tiên.",
        `<button type="button" class="btn btn-primary btn-sm" id="crmAccEmptyCreateBtn">+ Tạo Doanh nghiệp 360</button>`
      );
      document.getElementById("crmAccEmptyCreateBtn")?.addEventListener("click", _openCreateAccountModal);
      return;
    }

    listEl.innerHTML = _state.accounts
      .map((acc) => {
        const active = acc.account_id === _state.selectedAccountId;
        const expertsCount = Array.isArray(acc.assigned_expert_ids) ? acc.assigned_expert_ids.length : 0;
        const driveTag = acc.drive_root_folder_id ? "Drive SYNCED" : acc.local_root_path ? "Local Workspace" : "Chưa tạo Drive";
        return `
          <button type="button" class="crm-list-item ${active ? "active" : ""}" data-acc-id="${_esc(acc.account_id)}">
            <div class="crm-acc-list-title">${_esc(acc.company_name)}</div>
            <div class="crm-acc-list-meta">
              <span>MST: <code>${_esc(acc.tax_code || "—")}</code></span>
              <span class="crm-badge ${_statusBadgeClass(acc.status)}">${_esc(acc.status)}</span>
            </div>
            <div class="crm-acc-list-meta">
              <span>Chủ sở hữu: ${_esc(acc.owner_id || "—")}</span>
              <span>${expertsCount ? `${expertsCount} CG` : driveTag}</span>
            </div>
          </button>
        `;
      })
      .join("");
  }

  function _renderDetailPane() {
    const pane = document.getElementById("crmAccDetailPane");
    if (!pane) return;

    if (_state.forbiddenMessage) {
      pane.innerHTML = _renderLockedCard("Phân hệ Khách hàng 360 bị hạn chế", _state.forbiddenMessage);
      return;
    }
    if (_state.detailForbiddenMessage) {
      pane.innerHTML = _renderLockedCard("Không có quyền xem chi tiết doanh nghiệp", _state.detailForbiddenMessage);
      return;
    }
    if (_state.detailLoading && !_state.selectedAccount) {
      pane.innerHTML = `<div class="crm-muted" style="padding:18px;">Đang tải chi tiết doanh nghiệp 360...</div>`;
      return;
    }

    const acc = _state.selectedAccount;
    if (!acc) {
      pane.innerHTML = _renderEmptyState(
        "Chọn một doanh nghiệp ở cột bên trái",
        "Xem thông tin 360°, người liên hệ, 5 nhóm nghiệp vụ, cây 7 thư mục Drive và nhật ký tương tác."
      );
      return;
    }

    const experts = Array.isArray(acc.assigned_expert_ids) ? acc.assigned_expert_ids : [];
    const expertHtml = experts.length
      ? experts.map((e) => `<span class="crm-badge crm-badge-primary">${_esc(e)}</span>`).join("")
      : `<span class="crm-muted">Chưa gán chuyên gia</span>`;
    const safeSite = _safeUrl(acc.website);
    const siteHtml = safeSite
      ? `<a class="crm-badge" href="${_esc(safeSite)}" target="_blank" rel="noopener noreferrer">Website ↗</a>`
      : "";

    const tabs = [
      ["profile", "Hồ sơ & Chỉnh sửa"],
      ["contacts", `Liên hệ (${_state.contacts.length})`],
      ["engagements", `Nghiệp vụ (${_state.engagements.length})`],
      ["workspace", `7 Thư mục Drive (${_state.allFiles.length})`],
      ["activities", `Nhật ký (${_state.activities.length})`],
    ];

    pane.innerHTML = `
      <div class="crm-acc-detail-head">
        <div>
          <h3 class="crm-acc-detail-title">${_esc(acc.company_name)}</h3>
          <div class="crm-acc-meta-pills">
            <span class="crm-badge ${_statusBadgeClass(acc.status)}">${_esc(acc.status)}</span>
            <span class="crm-badge">MST: ${_esc(acc.tax_code || "Chưa có")}</span>
            <span class="crm-badge">Mã: ${_esc(acc.account_code)}</span>
            <span class="crm-badge">Owner: ${_esc(acc.owner_id)}</span>
            <span class="crm-badge crm-badge-primary">Sales: ${_esc(_state.salesSessions.length)} · HITL: ${_esc(_state.deliveryProjects.length)} · Trí nhớ: ${_esc(_state.memoryFacts.length)}</span>
            ${siteHtml}
          </div>
          <div class="crm-acc-meta-pills" style="margin-top:8px;">
            <span class="crm-muted">Chuyên gia phụ trách:</span>
            ${expertHtml}
          </div>
        </div>
        <div class="crm-acc-bridge-bar">
          <button type="button" class="btn btn-secondary btn-sm" id="crmAccBridgeSales">Mở ở Sales</button>
          <button type="button" class="btn btn-secondary btn-sm" id="crmAccBridgeBuilder">Tạo Hồ sơ HITL</button>
          <button type="button" class="btn btn-secondary btn-sm" id="crmAccBridgeChat">Hỏi Chatbot</button>
          <button type="button" class="btn btn-primary btn-sm" id="crmAccBtnAssignExpert">+ Gán Chuyên gia</button>
        </div>
      </div>

      <div class="crm-inner-tabs" role="tablist" aria-label="Chi tiết doanh nghiệp 360">
        ${tabs
          .map(
            ([k, lbl]) => `
              <button type="button" class="crm-inner-tab-btn ${_state.activeInnerTab === k ? "active" : ""}" data-inner-tab="${_esc(k)}" aria-selected="${_state.activeInnerTab === k}">
                ${_esc(lbl)}
              </button>
            `
          )
          .join("")}
      </div>

      <div id="crmAccTabBody" style="margin-top:12px;"></div>
    `;

    _bindDetailHeaderEvents(acc);
    _renderInnerTabBody(acc);
  }

  function _renderInnerTabBody(acc) {
    const body = document.getElementById("crmAccTabBody");
    if (!body) return;
    if (_state.activeInnerTab === "profile") {
      body.innerHTML = _renderProfileTab(acc);
      _bindProfileTabEvents(acc);
    } else if (_state.activeInnerTab === "contacts") {
      body.innerHTML = _renderContactsTab(acc);
      _bindContactsTabEvents(acc);
    } else if (_state.activeInnerTab === "engagements") {
      body.innerHTML = _renderEngagementsTab(acc);
      _bindEngagementsTabEvents(acc);
    } else if (_state.activeInnerTab === "workspace") {
      body.innerHTML = _renderWorkspaceTab(acc);
      _bindWorkspaceTabEvents(acc);
    } else if (_state.activeInnerTab === "activities") {
      body.innerHTML = _renderActivitiesTab(acc);
      _bindActivitiesTabEvents(acc);
    }
  }

  function _renderUnifiedSsotCards() {
    const salesHtml = _state.salesSessions.length
      ? _state.salesSessions
          .map(
            (s) => `
              <div class="crm-acc-ssot-item">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;">
                  <code>${_esc(s.session_id)}</code>
                  <span class="crm-badge ${_statusBadgeClass(s.lifecycle_status)}">${_esc(s.lifecycle_status || "LEAD")}</span>
                </div>
                <div class="crm-muted">Giá trị: <strong>${_esc(_fmtVnd(s.total_vnd))}</strong>${Number(s.discount_pct || 0) > 0 ? ` · CK ${_esc(s.discount_pct)}%` : ""}</div>
              </div>
            `
          )
          .join("")
      : `<div class="crm-muted">Chưa có phiên Sales liên kết.</div>`;

    const delivHtml = _state.deliveryProjects.length
      ? _state.deliveryProjects
          .map(
            (d) => `
              <div class="crm-acc-ssot-item">
                <div style="display:flex;align-items:center;justify-content:space-between;gap:6px;flex-wrap:wrap;">
                  <code>${_esc(d.task_id)}</code>
                  <span class="crm-badge ${_statusBadgeClass(d.status)}">${_esc(d.status || "IN_DELIVERY")}</span>
                </div>
                <div class="crm-muted">Phụ trách: ${_esc(d.owner_id || "—")}</div>
              </div>
            `
          )
          .join("")
      : `<div class="crm-muted">Chưa có dự án Chuyên gia HITL #1–#3.</div>`;

    const factsHtml = _state.memoryFacts.length
      ? `<ul class="crm-acc-facts">${_state.memoryFacts.map((f) => `<li>${_esc(f)}</li>`).join("")}</ul>`
      : `<div class="crm-muted">Chưa có trí nhớ dài hạn AI được ghi nhận.</div>`;

    return `
      <div class="crm-acc-ssot-grid" aria-label="Dữ liệu liên kết SSOT">
        <div class="crm-acc-ssot-card">
          <div class="crm-acc-ssot-head">
            <span>Phiên Sales</span>
            <span class="crm-badge">${_esc(_state.salesSessions.length)}</span>
          </div>
          <div class="crm-acc-ssot-list">${salesHtml}</div>
        </div>
        <div class="crm-acc-ssot-card">
          <div class="crm-acc-ssot-head">
            <span>Dự án Chuyên gia HITL #1–#3</span>
            <span class="crm-badge">${_esc(_state.deliveryProjects.length)}</span>
          </div>
          <div class="crm-acc-ssot-list">${delivHtml}</div>
        </div>
        <div class="crm-acc-ssot-card">
          <div class="crm-acc-ssot-head">
            <span>Trí nhớ Dài hạn AI</span>
            <span class="crm-badge">${_esc(_state.memoryFacts.length)}</span>
          </div>
          <div class="crm-acc-ssot-list">${factsHtml}</div>
        </div>
      </div>
    `;
  }

  function _renderProfileTab(acc) {
    const safeDriveRoot = _safeUrl(acc.drive_root_web_link);
    return `
      ${_renderUnifiedSsotCards()}
      <form id="crmAccProfileForm" class="crm-acc-form-grid">
        <div class="crm-acc-field crm-acc-field-full">
          <label for="crmEdCompanyName">Tên đầy đủ doanh nghiệp *</label>
          <input id="crmEdCompanyName" name="company_name" class="crm-acc-input" type="text" value="${_esc(acc.company_name)}" required />
        </div>
        <div class="crm-acc-field">
          <label for="crmEdShortName">Tên viết tắt</label>
          <input id="crmEdShortName" name="short_name" class="crm-acc-input" type="text" value="${_esc(acc.short_name)}" />
        </div>
        <div class="crm-acc-field">
          <label for="crmEdTaxCode">Mã số thuế (MST)</label>
          <input id="crmEdTaxCode" name="tax_code" class="crm-acc-input" type="text" value="${_esc(acc.tax_code)}" />
        </div>
        <div class="crm-acc-field">
          <label for="crmEdStatus">Trạng thái</label>
          <select id="crmEdStatus" name="status" class="crm-acc-select">
            ${ACCOUNT_STATUS_OPTIONS.map(
              (o) => `<option value="${_esc(o.value)}" ${acc.status === o.value ? "selected" : ""}>${_esc(o.label)}</option>`
            ).join("")}
          </select>
        </div>
        <div class="crm-acc-field">
          <label for="crmEdIndustry">Ngành nghề / Lĩnh vực</label>
          <input id="crmEdIndustry" name="industry_sector" class="crm-acc-input" type="text" value="${_esc(acc.industry_sector)}" />
        </div>
        <div class="crm-acc-field">
          <label for="crmEdWebsite">Website (http/https)</label>
          <input id="crmEdWebsite" name="website" class="crm-acc-input" type="text" value="${_esc(acc.website)}" placeholder="https://example.com" />
        </div>
        <div class="crm-acc-field">
          <label for="crmEdSalesKey">Mã định danh Sales Key</label>
          <input id="crmEdSalesKey" name="sales_company_key" class="crm-acc-input" type="text" value="${_esc(acc.sales_company_key)}" />
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <label for="crmEdAddress">Địa chỉ trụ sở / nhà xưởng</label>
          <textarea id="crmEdAddress" name="address" class="crm-acc-textarea" rows="2">${_esc(acc.address)}</textarea>
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <div class="crm-muted">
            Cập nhật lần cuối: ${_esc(_fmtDate(acc.updated_at))} · Thư mục cục bộ: <code>${_esc(acc.local_root_path || "Chưa khởi tạo")}</code>
            ${safeDriveRoot ? ` · <a href="${_esc(safeDriveRoot)}" target="_blank" rel="noopener noreferrer">Mở gốc Google Drive ↗</a>` : ""}
          </div>
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <div id="crmAccProfileError" class="crm-acc-error-box hidden"></div>
          <div class="crm-acc-actions">
            <button type="submit" class="btn btn-primary btn-sm" id="crmAccProfileSaveBtn">Lưu hồ sơ doanh nghiệp</button>
            <button type="button" class="btn btn-sm crm-btn-danger" id="crmAccDeleteBtn">Xóa doanh nghiệp</button>
          </div>
        </div>
      </form>
    `;
  }

  function _renderContactsTab() {
    const header = `
      <div class="crm-acc-section-bar">
        <span class="crm-muted">Danh sách đầu mối liên hệ của doanh nghiệp</span>
        <button type="button" class="btn btn-primary btn-sm" id="crmAccBtnAddContact">+ Thêm Liên hệ</button>
      </div>
    `;
    if (!_state.contacts.length) {
      return `${header}${_renderEmptyState("Chưa có người liên hệ", "Thêm đầu mối phụ trách ISO, mua hàng hoặc ban giám đốc.")}`;
    }
    const rows = _state.contacts
      .map((ct) => `
        <tr>
          <td>
            <strong>${_esc(ct.full_name)}</strong>
            ${ct.is_primary ? `<span class="crm-badge crm-badge-success" style="margin-left:4px;">Chính</span>` : ""}
            <div class="crm-muted">${_esc(ct.role_title || "—")}</div>
          </td>
          <td>${_esc(ct.phone || "—")}</td>
          <td>${_esc(ct.email || "—")}</td>
          <td>${_esc(ct.zalo_or_telegram || "—")}</td>
          <td>${_esc(ct.notes_vi || "—")}</td>
          <td style="white-space:nowrap;">
            <button type="button" class="btn btn-secondary btn-sm crm-ct-edit" data-cid="${_esc(ct.contact_id)}">Sửa</button>
            <button type="button" class="btn btn-sm crm-btn-danger crm-ct-del" data-cid="${_esc(ct.contact_id)}">Xóa</button>
          </td>
        </tr>
      `)
      .join("");
    return `
      ${header}
      <div class="crm-table-wrap">
        <table class="crm-table">
          <thead>
            <tr><th>Họ tên &amp; Chức danh</th><th>Điện thoại</th><th>Email</th><th>Zalo / Telegram</th><th>Ghi chú</th><th>Thao tác</th></tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    `;
  }

  function _renderEngagementsTab() {
    const filtered = _state.engagementFilterLine
      ? _state.engagements.filter((e) => e.business_line === _state.engagementFilterLine)
      : _state.engagements;

    const header = `
      <div class="crm-acc-section-bar">
        <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
          <select id="crmAccEngLineFilter" class="crm-acc-select" style="width:auto;min-width:210px;" aria-label="Lọc nhóm nghiệp vụ">
            <option value="">Tất cả 5 nhóm dịch vụ</option>
            ${BUSINESS_LINE_OPTIONS.map(
              (b) => `<option value="${_esc(b.value)}" ${_state.engagementFilterLine === b.value ? "selected" : ""}>${_esc(b.label)}</option>`
            ).join("")}
          </select>
        </div>
        <button type="button" class="btn btn-primary btn-sm" id="crmAccBtnAddEngagement">+ Tạo Nghiệp vụ</button>
      </div>
    `;
    if (!filtered.length) {
      return `${header}${_renderEmptyState("Chưa có nghiệp vụ phù hợp", "Tạo nghiệp vụ mới cho Tư vấn, Chứng nhận, Thử nghiệm, Đào tạo hoặc Giám định.")}`;
    }

    const rows = filtered
      .map((eng) => {
        const stds = Array.isArray(eng.standards) && eng.standards.length
          ? eng.standards.map((s) => `<span class="crm-badge">${_esc(s)}</span>`).join(" ")
          : `<span class="crm-muted">—</span>`;
        const salesPill = eng.sales_session_id
          ? `<span class="crm-badge crm-badge-primary" title="Sales Session ID">Sales: ${_esc(eng.sales_session_id)}</span>`
          : "";
        const delivPill = eng.delivery_task_id
          ? `<span class="crm-badge crm-badge-success" title="Delivery Task ID">HITL: ${_esc(eng.delivery_task_id)}</span>`
          : "";
        return `
          <tr>
            <td>
              <code>${_esc(eng.engagement_code)}</code>
              <div class="crm-muted">${_esc(eng.service_type || eng.business_line)}</div>
            </td>
            <td><span class="crm-badge crm-badge-primary">${_esc(eng.business_line)}</span></td>
            <td>${stds}</td>
            <td>
              <span class="crm-badge ${_statusBadgeClass(eng.lifecycle_status)}">${_esc(eng.lifecycle_status)}</span>
              <span class="crm-badge">${_esc(eng.hitl_stage)}</span>
            </td>
            <td>
              <div style="display:flex;gap:4px;flex-wrap:wrap;">
                ${salesPill}${delivPill}
                ${!salesPill && !delivPill ? `<span class="crm-muted">Chưa liên kết</span>` : ""}
              </div>
              <div class="crm-muted">CG: ${_esc(eng.assigned_expert_id || "—")}</div>
            </td>
            <td>
              <button type="button" class="btn btn-secondary btn-sm crm-eng-edit" data-eid="${_esc(eng.engagement_id)}">Cập nhật</button>
            </td>
          </tr>
        `;
      })
      .join("");

    return `
      ${header}
      <div class="crm-table-wrap">
        <table class="crm-table">
          <thead>
            <tr><th>Mã NV &amp; Dịch vụ</th><th>Nhóm DV</th><th>Tiêu chuẩn</th><th>Vòng đời / HITL</th><th>Liên kết &amp; Chuyên gia</th><th>Thao tác</th></tr>
          </thead>
          <tbody>${rows}</tbody>
        </table>
      </div>
    `;
  }

  function _renderWorkspaceTab(acc) {
    const folderMap = new Map(_state.folders.map((f) => [f.folder_key, f]));
    const countsByFolderId = new Map();
    _state.allFiles.forEach((f) => {
      countsByFolderId.set(f.folder_id, (countsByFolderId.get(f.folder_id) || 0) + 1);
    });

    const safeRootUrl = _safeUrl(acc.drive_root_web_link);
    const activeMeta = WORKSPACE_FOLDERS.find((w) => w.key === _state.selectedFolderKey) || WORKSPACE_FOLDERS[0];
    const engOpts = _state.engagements
      .map((e) => `<option value="${_esc(e.engagement_id)}">${_esc(e.engagement_code)} (${_esc(e.business_line)})</option>`)
      .join("");

    const folderCards = WORKSPACE_FOLDERS.map((wf) => {
      const rec = folderMap.get(wf.key);
      const count = rec ? (countsByFolderId.get(rec.folder_id) || 0) : 0;
      const syncStatus = rec ? rec.sync_status : "LOCAL_ONLY";
      const active = _state.selectedFolderKey === wf.key;
      const safeFolderLink = rec ? _safeUrl(rec.drive_web_link) : "";
      return `
        <div class="crm-folder-card ${active ? "active" : ""}" role="button" tabindex="0" data-folder-key="${_esc(wf.key)}">
          <div class="crm-folder-head">
            <span class="crm-folder-title">${_esc(wf.title)}</span>
            <span class="crm-folder-count">${count} tệp</span>
          </div>
          <div class="crm-muted">${_esc(wf.desc)}</div>
          <div class="crm-folder-meta">
            <span class="crm-folder-sync">${_esc(syncStatus)}</span>
            ${safeFolderLink ? `<a href="${_esc(safeFolderLink)}" target="_blank" rel="noopener noreferrer">Drive ↗</a>` : `<span>${_esc(rec ? "Sẵn sàng" : "Chưa sync")}</span>`}
          </div>
        </div>
      `;
    }).join("");

    let filesHtml = "";
    if (_state.filesLoading) {
      filesHtml = `<div class="crm-muted" style="padding:12px;">Đang tải tệp trong thư mục ${_esc(activeMeta.title)}...</div>`;
    } else if (!_state.folderFiles.length) {
      filesHtml = _renderEmptyState(
        `Thư mục ${activeMeta.title} đang trống`,
        "Tải tệp lên trực tiếp bên trên hoặc đồng bộ từ đầu ra Sales / Delivery HITL."
      );
    } else {
      const rows = _state.folderFiles
        .map((f) => {
          const safeLink = _safeUrl(f.drive_web_link);
          return `
            <tr>
              <td>
                <strong>${_esc(f.file_name)}</strong>
                <div class="crm-muted"><code>${_esc(f.source_origin || "MANUAL_UPLOAD")}</code> · ${_esc(_fmtBytes(f.size_bytes))}</div>
              </td>
              <td><span class="crm-badge ${_statusBadgeClass(f.sync_status)}">${_esc(f.sync_status)}</span></td>
              <td>${_esc(_fmtDate(f.created_at))}<div class="crm-muted">${_esc(f.uploaded_by || "—")}</div></td>
              <td style="white-space:nowrap;">
                <button type="button" class="btn btn-secondary btn-sm crm-ws-download" data-fid="${_esc(f.file_id)}" data-fname="${_esc(f.file_name)}">Tải về</button>
                ${
                  safeLink
                    ? `<a class="btn btn-secondary btn-sm" href="${_esc(safeLink)}" target="_blank" rel="noopener noreferrer">Drive ↗</a>`
                    : `<button type="button" class="btn btn-secondary btn-sm crm-ws-drivelink" data-fid="${_esc(f.file_id)}">Link Drive</button>`
                }
                <button type="button" class="btn btn-sm crm-btn-danger crm-ws-delete" data-fid="${_esc(f.file_id)}">Xóa</button>
              </td>
            </tr>
          `;
        })
        .join("");
      filesHtml = `
        <div class="crm-table-wrap">
          <table class="crm-table">
            <thead><tr><th>Tên tệp &amp; Kích thước</th><th>Đồng bộ</th><th>Ngày tải</th><th>Thao tác</th></tr></thead>
            <tbody>${rows}</tbody>
          </table>
        </div>
      `;
    }

    return `
      <div class="crm-acc-section-bar">
        <div>
          <strong>Cây 7 Thư mục Khách hàng</strong>
          <div class="crm-muted">Chuẩn hóa <code>00_LEGAL .. 06_SALES</code> dưới <code>99_DU_AN_KHACH_HANG_DAU_RA</code></div>
        </div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center;">
          <span class="crm-badge crm-badge-success">Lưu cục bộ máy chủ — Bảo mật nội bộ</span>
          ${safeRootUrl ? `<a class="btn btn-secondary btn-sm" href="${_esc(safeRootUrl)}" target="_blank" rel="noopener noreferrer">Mở Thư mục Gốc Drive ↗</a>` : ""}
          <button type="button" class="btn btn-primary btn-sm" id="crmAccBtnProvisionWs">Khởi tạo / Đồng bộ 7 Thư mục</button>
        </div>
      </div>

      <div class="crm-folder-grid">${folderCards}</div>

      <form id="crmAccUploadForm" class="crm-acc-upload-box">
        <strong style="font-size:12.5px;">Tải tệp lên:</strong>
        <select id="crmAccUploadFolder" class="crm-acc-select" style="width:auto;min-width:190px;" aria-label="Chọn thư mục tải lên">
          ${WORKSPACE_FOLDERS.map(
            (wf) => `<option value="${_esc(wf.key)}" ${wf.key === _state.selectedFolderKey ? "selected" : ""}>${_esc(wf.title)}</option>`
          ).join("")}
        </select>
        <select id="crmAccUploadEng" class="crm-acc-select" style="width:auto;min-width:160px;" aria-label="Gắn nghiệp vụ (tùy chọn)">
          <option value="">Không gắn nghiệp vụ</option>
          ${engOpts}
        </select>
        <input id="crmAccUploadFile" type="file" style="flex:1;min-width:200px;" required />
        <button type="submit" class="btn btn-primary btn-sm" id="crmAccUploadSubmitBtn">Tải tệp lên</button>
      </form>

      <div class="crm-acc-section-bar" style="margin-top:8px;">
        <strong>Tệp trong ${_esc(activeMeta.title)}</strong>
        <span class="crm-muted"><code>${_esc(activeMeta.name)}</code></span>
      </div>
      ${filesHtml}
    `;
  }

  function _renderActivitiesTab() {
    const engOpts = _state.engagements
      .map((e) => `<option value="${_esc(e.engagement_id)}">${_esc(e.engagement_code)} (${_esc(e.business_line)})</option>`)
      .join("");

    const formHtml = `
      <form id="crmAccActivityForm" class="crm-card" style="padding:12px 14px;">
        <div class="crm-acc-form-grid">
          <div class="crm-acc-field">
            <label for="crmActType">Loại tương tác</label>
            <select id="crmActType" name="activity_type" class="crm-acc-select">
              ${ACTIVITY_TYPE_OPTIONS.map((a) => `<option value="${_esc(a.value)}">${_esc(a.label)}</option>`).join("")}
            </select>
          </div>
          <div class="crm-acc-field">
            <label for="crmActChannel">Kênh liên lạc</label>
            <select id="crmActChannel" name="channel" class="crm-acc-select">
              ${ACTIVITY_CHANNEL_OPTIONS.map((c) => `<option value="${_esc(c)}">${_esc(c)}</option>`).join("")}
            </select>
          </div>
          <div class="crm-acc-field crm-acc-field-full">
            <label for="crmActEng">Nghiệp vụ liên quan (tùy chọn)</label>
            <select id="crmActEng" name="engagement_id" class="crm-acc-select">
              <option value="">Chung toàn doanh nghiệp</option>
              ${engOpts}
            </select>
          </div>
          <div class="crm-acc-field crm-acc-field-full">
            <label for="crmActSummary">Nội dung tương tác / Ghi chú *</label>
            <textarea id="crmActSummary" name="summary_vi" class="crm-acc-textarea" rows="2" placeholder="Nhập nội dung cuộc gọi, email, cuộc họp hoặc ghi chú bàn giao..." required></textarea>
          </div>
        </div>
        <div class="crm-acc-actions">
          <button type="submit" class="btn btn-primary btn-sm" id="crmActSubmitBtn">+ Ghi nhật ký tương tác</button>
        </div>
      </form>
    `;

    if (!_state.activities.length) {
      return `${formHtml}<div style="margin-top:10px;">${_renderEmptyState("Chưa có nhật ký tương tác", "Mọi ghi chú, cuộc gọi, email và bàn giao HITL sẽ hiển thị tại đây.")}</div>`;
    }

    const timeline = _state.activities
      .map((log) => `
        <div class="crm-acc-timeline-item">
          <div class="crm-acc-timeline-head">
            <div style="display:flex;align-items:center;gap:6px;flex-wrap:wrap;">
              <span class="crm-badge crm-badge-primary">${_esc(log.activity_type)}</span>
              <span class="crm-badge">${_esc(log.channel)}</span>
              ${log.engagement_id ? `<span class="crm-badge crm-badge-muted">NV: ${_esc(log.engagement_id)}</span>` : ""}
            </div>
            <span class="crm-muted">${_esc(_fmtDate(log.created_at))} · ${_esc(log.actor_id || "system")}</span>
          </div>
          <div style="font-size:13.5px;font-weight:600;color:var(--text);">${_esc(log.summary_vi)}</div>
        </div>
      `)
      .join("");

    return `${formHtml}<div class="crm-acc-timeline">${timeline}</div>`;
  }

  let _modalEscHandler = null;

  function _closeModal() {
    if (_modalEscHandler) {
      document.removeEventListener("keydown", _modalEscHandler);
      _modalEscHandler = null;
    }
    const host = document.getElementById("crmAccModalHost");
    if (host) host.innerHTML = "";
  }

  function _openModal(title, bodyHtml, onMount) {
    _closeModal();
    const host = document.getElementById("crmAccModalHost");
    if (!host) return;
    host.innerHTML = `
      <div class="crm-modal-backdrop" id="crmAccModalBackdrop" role="dialog" aria-modal="true" aria-labelledby="crmAccModalTitle">
        <div class="crm-modal-card">
          <div class="crm-card-header">
            <h3 id="crmAccModalTitle">${_esc(title)}</h3>
            <button type="button" class="btn btn-secondary btn-sm" id="crmAccModalCloseBtn">Đóng</button>
          </div>
          ${bodyHtml}
        </div>
      </div>
    `;
    document.getElementById("crmAccModalCloseBtn")?.addEventListener("click", _closeModal);
    document.getElementById("crmAccModalBackdrop")?.addEventListener("click", (e) => {
      if (e.target && e.target.id === "crmAccModalBackdrop") _closeModal();
    });
    _modalEscHandler = (e) => {
      if (e.key === "Escape") _closeModal();
    };
    document.addEventListener("keydown", _modalEscHandler);
    if (typeof onMount === "function") onMount();
  }

  function _openCreateAccountModal() {
    const body = `
      <form id="crmAccCreateForm" class="crm-acc-form-grid">
        <div class="crm-acc-field crm-acc-field-full">
          <div id="crmAccCreateError" class="crm-acc-error-box hidden"></div>
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <label for="crmNewCompanyName">Tên đầy đủ doanh nghiệp *</label>
          <input id="crmNewCompanyName" name="company_name" class="crm-acc-input" type="text" placeholder="VD: Công ty TNHH Sản xuất Minh Phát" required />
        </div>
        <div class="crm-acc-field">
          <label for="crmNewTaxCode">Mã số thuế (MST)</label>
          <input id="crmNewTaxCode" name="tax_code" class="crm-acc-input" type="text" placeholder="VD: 0109876543" />
        </div>
        <div class="crm-acc-field">
          <label for="crmNewShortName">Tên viết tắt</label>
          <input id="crmNewShortName" name="short_name" class="crm-acc-input" type="text" placeholder="VD: MinhPhat" />
        </div>
        <div class="crm-acc-field">
          <label for="crmNewStatus">Trạng thái</label>
          <select id="crmNewStatus" name="status" class="crm-acc-select">
            ${ACCOUNT_STATUS_OPTIONS.map((o) => `<option value="${_esc(o.value)}" ${o.value === "ACTIVE" ? "selected" : ""}>${_esc(o.label)}</option>`).join("")}
          </select>
        </div>
        <div class="crm-acc-field">
          <label for="crmNewIndustry">Ngành nghề / Lĩnh vực</label>
          <input id="crmNewIndustry" name="industry_sector" class="crm-acc-input" type="text" placeholder="VD: Cơ khí, Thực phẩm, Xây dựng" />
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <label for="crmNewAddress">Địa chỉ</label>
          <input id="crmNewAddress" name="address" class="crm-acc-input" type="text" placeholder="Trụ sở chính / Nhà xưởng" />
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <label for="crmNewWebsite">Website (tùy chọn)</label>
          <input id="crmNewWebsite" name="website" class="crm-acc-input" type="text" placeholder="https://..." />
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <label class="check-label">
            <input id="crmNewProvisionWs" name="provision_workspace" type="checkbox" checked />
            Tự động tạo 7 thư mục Drive (00_LEGAL .. 06_SALES)
          </label>
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <div class="crm-acc-actions" style="justify-content:flex-end;">
            <button type="button" class="btn btn-secondary btn-sm" id="crmNewCancelBtn">Hủy</button>
            <button type="submit" class="btn btn-primary btn-sm" id="crmNewSubmitBtn">Tạo Doanh nghiệp 360</button>
          </div>
        </div>
      </form>
    `;
    _openModal("Tạo Doanh nghiệp 360 mới", body, () => {
      document.getElementById("crmNewCancelBtn")?.addEventListener("click", _closeModal);
      document.getElementById("crmNewCompanyName")?.focus();
      document.getElementById("crmAccCreateForm")?.addEventListener("submit", async (e) => {
        e.preventDefault();
        const errBox = document.getElementById("crmAccCreateError");
        const submitBtn = document.getElementById("crmNewSubmitBtn");
        if (errBox) {
          errBox.classList.add("hidden");
          errBox.textContent = "";
        }
        const fd = new FormData(e.target);
        const payload = {
          company_name: String(fd.get("company_name") || "").trim(),
          tax_code: String(fd.get("tax_code") || "").trim(),
          short_name: String(fd.get("short_name") || "").trim(),
          status: String(fd.get("status") || "ACTIVE"),
          industry_sector: String(fd.get("industry_sector") || "").trim(),
          address: String(fd.get("address") || "").trim(),
          website: String(fd.get("website") || "").trim(),
          provision_workspace: Boolean(document.getElementById("crmNewProvisionWs")?.checked),
        };
        if (submitBtn) submitBtn.disabled = true;
        try {
          const created = await _api("/api/v1/crm/accounts", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
          });
          _closeModal();
          _toast(`Đã tạo doanh nghiệp "${created.company_name}"${payload.provision_workspace ? " kèm 7 thư mục Drive" : ""}.`, "success");
          _state.selectedAccountId = created.account_id;
          await _loadAccounts();
        } catch (err) {
          const msg = err?.message || "Không thể tạo doanh nghiệp.";
          const isDupMst = Number(err?.status) === 400 && /tax_code|mã số thuế|ma so thue|da ton tai|đã tồn tại/i.test(msg);
          const displayMsg = isDupMst
            ? `Trùng Mã số thuế (HTTP 400): ${msg}`
            : `Lỗi (${err?.status || "API"}): ${msg}`;
          if (errBox) {
            errBox.textContent = displayMsg;
            errBox.classList.remove("hidden");
          }
          _toast(displayMsg, "error");
        } finally {
          if (submitBtn) submitBtn.disabled = false;
        }
      });
    });
  }

  async function _ensureAdminUsers() {
    if (_state.adminUsersLoaded) return _state.adminUsers;
    _state.adminUsersLoaded = true;
    const p = typeof _ui().getPrincipal === "function" ? _ui().getPrincipal() : null;
    const isAdmin = !p || p.role === "admin" || p.is_admin === true;
    if (!isAdmin) return [];
    try {
      const res = await _api("/api/v1/admin/users");
      _state.adminUsers = Array.isArray(res?.users) ? res.users : [];
    } catch (_) {
      _state.adminUsers = [];
    }
    return _state.adminUsers;
  }

  async function _openAssignExpertModal(acc) {
    const users = await _ensureAdminUsers();
    const userOptions = users
      .map((u) => `<option value="${_esc(u.user_id || u.username)}">${_esc(u.display_name || u.username)} (${_esc(u.username)})</option>`)
      .join("");
    const body = `
      <form id="crmAssignExpertForm" class="crm-acc-form-grid">
        <div class="crm-acc-field crm-acc-field-full">
          <div id="crmAssignExpertError" class="crm-acc-error-box hidden"></div>
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <label for="crmExpertUserId">User ID / Username Chuyên gia Delivery *</label>
          <input id="crmExpertUserId" class="crm-acc-input" list="crmExpertUserList" type="text" placeholder="Nhập user_id chuyên gia (VD: expert_01)" required />
          <datalist id="crmExpertUserList">${userOptions}</datalist>
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <div class="crm-muted">Hiện đang phụ trách: ${_esc((acc.assigned_expert_ids || []).join(", ") || "Chưa có")}</div>
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <div class="crm-acc-actions" style="justify-content:flex-end;">
            <button type="button" class="btn btn-secondary btn-sm" id="crmExpertCancelBtn">Hủy</button>
            <button type="submit" class="btn btn-primary btn-sm" id="crmExpertSubmitBtn">Phân công chuyên gia</button>
          </div>
        </div>
      </form>
    `;
    _openModal(`Gán chuyên gia — ${acc.short_name || acc.company_name}`, body, () => {
      document.getElementById("crmExpertCancelBtn")?.addEventListener("click", _closeModal);
      document.getElementById("crmExpertUserId")?.focus();
      document.getElementById("crmAssignExpertForm")?.addEventListener("submit", async (e) => {
        e.preventDefault();
        const errBox = document.getElementById("crmAssignExpertError");
        const expertId = String(document.getElementById("crmExpertUserId")?.value || "").trim();
        if (!expertId) return;
        try {
          const updated = await _api(`/api/v1/crm/accounts/${encodeURIComponent(acc.account_id)}/assign-expert`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ expert_user_id: expertId }),
          });
          _closeModal();
          _toast(`Đã gán chuyên gia "${expertId}" cho doanh nghiệp.`, "success");
          _state.selectedAccount = updated;
          await _loadAccounts();
        } catch (err) {
          const msg = err?.message || "Không thể phân công chuyên gia.";
          if (errBox) {
            errBox.textContent = _isForbidden(err) ? `Từ chối phân quyền (403): ${msg}` : msg;
            errBox.classList.remove("hidden");
          }
          _toast(msg, "error");
        }
      });
    });
  }

  function _openContactModal(acc, existing = null) {
    const isEdit = Boolean(existing);
    const ct = existing || {};
    const body = `
      <form id="crmContactModalForm" class="crm-acc-form-grid">
        <div class="crm-acc-field crm-acc-field-full">
          <div id="crmContactError" class="crm-acc-error-box hidden"></div>
        </div>
        <div class="crm-acc-field">
          <label for="crmCtName">Họ và tên *</label>
          <input id="crmCtName" name="full_name" class="crm-acc-input" type="text" value="${_esc(ct.full_name || "")}" required />
        </div>
        <div class="crm-acc-field">
          <label for="crmCtRole">Chức danh</label>
          <input id="crmCtRole" name="role_title" class="crm-acc-input" type="text" value="${_esc(ct.role_title || "")}" />
        </div>
        <div class="crm-acc-field">
          <label for="crmCtPhone">Số điện thoại</label>
          <input id="crmCtPhone" name="phone" class="crm-acc-input" type="text" value="${_esc(ct.phone || "")}" />
        </div>
        <div class="crm-acc-field">
          <label for="crmCtEmail">Email</label>
          <input id="crmCtEmail" name="email" class="crm-acc-input" type="email" value="${_esc(ct.email || "")}" />
        </div>
        <div class="crm-acc-field">
          <label for="crmCtZalo">Zalo / Telegram</label>
          <input id="crmCtZalo" name="zalo_or_telegram" class="crm-acc-input" type="text" value="${_esc(ct.zalo_or_telegram || "")}" />
        </div>
        <div class="crm-acc-field" style="justify-content:flex-end;">
          <label class="check-label">
            <input id="crmCtPrimary" name="is_primary" type="checkbox" ${ct.is_primary ? "checked" : ""} />
            Đặt làm liên hệ chính
          </label>
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <label for="crmCtNotes">Ghi chú</label>
          <textarea id="crmCtNotes" name="notes_vi" class="crm-acc-textarea" rows="2">${_esc(ct.notes_vi || "")}</textarea>
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <div class="crm-acc-actions" style="justify-content:flex-end;">
            <button type="button" class="btn btn-secondary btn-sm" id="crmCtCancelBtn">Hủy</button>
            <button type="submit" class="btn btn-primary btn-sm" id="crmCtSubmitBtn">${isEdit ? "Cập nhật liên hệ" : "Thêm liên hệ"}</button>
          </div>
        </div>
      </form>
    `;
    _openModal(isEdit ? `Sửa liên hệ — ${ct.full_name}` : "Thêm người liên hệ mới", body, () => {
      document.getElementById("crmCtCancelBtn")?.addEventListener("click", _closeModal);
      document.getElementById("crmCtName")?.focus();
      document.getElementById("crmContactModalForm")?.addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const payload = {
          full_name: String(fd.get("full_name") || "").trim(),
          role_title: String(fd.get("role_title") || "").trim(),
          phone: String(fd.get("phone") || "").trim(),
          email: String(fd.get("email") || "").trim(),
          zalo_or_telegram: String(fd.get("zalo_or_telegram") || "").trim(),
          is_primary: Boolean(document.getElementById("crmCtPrimary")?.checked),
          notes_vi: String(fd.get("notes_vi") || "").trim(),
        };
        try {
          if (isEdit) {
            await _api(`/api/v1/crm/contacts/${encodeURIComponent(ct.contact_id)}`, {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(payload),
            });
            _toast("Đã cập nhật người liên hệ.", "success");
          } else {
            await _api(`/api/v1/crm/accounts/${encodeURIComponent(acc.account_id)}/contacts`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(payload),
            });
            _toast("Đã thêm người liên hệ.", "success");
          }
          _closeModal();
          await _loadAccountContacts(acc.account_id);
          _renderDetailPane();
        } catch (err) {
          const errBox = document.getElementById("crmContactError");
          if (errBox) {
            errBox.textContent = err?.message || "Lỗi lưu liên hệ.";
            errBox.classList.remove("hidden");
          }
        }
      });
    });
  }

  function _openEngagementModal(acc, existing = null) {
    const isEdit = Boolean(existing);
    const eng = existing || {};
    const stdsText = Array.isArray(eng.standards) ? eng.standards.join(", ") : "";
    const body = `
      <form id="crmEngModalForm" class="crm-acc-form-grid">
        <div class="crm-acc-field crm-acc-field-full">
          <div id="crmEngError" class="crm-acc-error-box hidden"></div>
        </div>
        <div class="crm-acc-field">
          <label for="crmEngLine">Nhóm dịch vụ (5 Business Lines)</label>
          <select id="crmEngLine" name="business_line" class="crm-acc-select">
            ${BUSINESS_LINE_OPTIONS.map(
              (b) => `<option value="${_esc(b.value)}" ${(eng.business_line || "CONSULTING") === b.value ? "selected" : ""}>${_esc(b.label)}</option>`
            ).join("")}
          </select>
        </div>
        <div class="crm-acc-field">
          <label for="crmEngService">Loại hình / Tên dịch vụ</label>
          <input id="crmEngService" name="service_type" class="crm-acc-input" type="text" value="${_esc(eng.service_type || "")}" placeholder="VD: Tư vấn ISO 9001:2015" />
        </div>
        ${
          isEdit
            ? ""
            : `<div class="crm-acc-field">
                 <label for="crmEngCode">Mã nghiệp vụ (để trống = tự sinh)</label>
                 <input id="crmEngCode" name="engagement_code" class="crm-acc-input" type="text" placeholder="VD: NV_2026_01" />
               </div>`
        }
        <div class="crm-acc-field ${isEdit ? "crm-acc-field-full" : ""}">
          <label for="crmEngStds">Tiêu chuẩn áp dụng (phân cách bằng dấu phẩy)</label>
          <input id="crmEngStds" name="standards" class="crm-acc-input" type="text" value="${_esc(stdsText)}" placeholder="ISO 9001:2015, ISO 14001:2015" />
        </div>
        <div class="crm-acc-field">
          <label for="crmEngLifecycle">Trạng thái vòng đời</label>
          <select id="crmEngLifecycle" name="lifecycle_status" class="crm-acc-select">
            ${LIFECYCLE_STATUS_OPTIONS.map(
              (s) => `<option value="${_esc(s)}" ${(eng.lifecycle_status || "LEAD") === s ? "selected" : ""}>${_esc(s)}</option>`
            ).join("")}
          </select>
        </div>
        <div class="crm-acc-field">
          <label for="crmEngHitl">Giai đoạn HITL</label>
          <select id="crmEngHitl" name="hitl_stage" class="crm-acc-select">
            ${HITL_STAGE_OPTIONS.map(
              (h) => `<option value="${_esc(h)}" ${(eng.hitl_stage || "NONE") === h ? "selected" : ""}>${_esc(h)}</option>`
            ).join("")}
          </select>
        </div>
        <div class="crm-acc-field">
          <label for="crmEngSalesSid">Sales Session ID</label>
          <input id="crmEngSalesSid" name="sales_session_id" class="crm-acc-input" type="text" value="${_esc(eng.sales_session_id || "")}" placeholder="SAL-..." />
        </div>
        <div class="crm-acc-field">
          <label for="crmEngDelivTid">Delivery Task ID</label>
          <input id="crmEngDelivTid" name="delivery_task_id" class="crm-acc-input" type="text" value="${_esc(eng.delivery_task_id || "")}" placeholder="TASK-..." />
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <label for="crmEngExpert">Chuyên gia phụ trách (User ID)</label>
          <input id="crmEngExpert" name="assigned_expert_id" class="crm-acc-input" type="text" value="${_esc(eng.assigned_expert_id || "")}" placeholder="expert_01" />
        </div>
        <div class="crm-acc-field crm-acc-field-full">
          <div class="crm-acc-actions" style="justify-content:flex-end;">
            <button type="button" class="btn btn-secondary btn-sm" id="crmEngCancelBtn">Hủy</button>
            <button type="submit" class="btn btn-primary btn-sm" id="crmEngSubmitBtn">${isEdit ? "Lưu nghiệp vụ" : "Tạo nghiệp vụ"}</button>
          </div>
        </div>
      </form>
    `;
    _openModal(isEdit ? `Cập nhật Nghiệp vụ ${eng.engagement_code}` : "Tạo Nghiệp vụ CRM mới", body, () => {
      document.getElementById("crmEngCancelBtn")?.addEventListener("click", _closeModal);
      document.getElementById("crmEngModalForm")?.addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(e.target);
        const standards = String(fd.get("standards") || "")
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean);
        const payload = {
          business_line: String(fd.get("business_line") || "CONSULTING"),
          service_type: String(fd.get("service_type") || "").trim(),
          standards,
          lifecycle_status: String(fd.get("lifecycle_status") || "LEAD"),
          hitl_stage: String(fd.get("hitl_stage") || "NONE"),
          sales_session_id: String(fd.get("sales_session_id") || "").trim(),
          delivery_task_id: String(fd.get("delivery_task_id") || "").trim(),
          assigned_expert_id: String(fd.get("assigned_expert_id") || "").trim(),
        };
        if (!isEdit) {
          payload.engagement_code = String(fd.get("engagement_code") || "").trim();
        }
        try {
          if (isEdit) {
            await _api(`/api/v1/crm/engagements/${encodeURIComponent(eng.engagement_id)}`, {
              method: "PUT",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(payload),
            });
            _toast("Đã cập nhật nghiệp vụ.", "success");
          } else {
            await _api(`/api/v1/crm/accounts/${encodeURIComponent(acc.account_id)}/engagements`, {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify(payload),
            });
            _toast("Đã tạo nghiệp vụ mới.", "success");
          }
          _closeModal();
          await _loadAccountEngagements(acc.account_id);
          _updateKpis();
          _renderDetailPane();
        } catch (err) {
          const errBox = document.getElementById("crmEngError");
          if (errBox) {
            errBox.textContent = err?.message || "Lỗi lưu nghiệp vụ.";
            errBox.classList.remove("hidden");
          }
        }
      });
    });
  }

  function _bindShellEvents() {
    document.getElementById("crmAccBtnCreate")?.addEventListener("click", _openCreateAccountModal);
    document.getElementById("crmAccStatusFilter")?.addEventListener("change", async (e) => {
      _state.statusFilter = String(e.target.value || "");
      await _loadAccounts();
    });
    const searchEl = document.getElementById("crmAccSearchInput");
    if (searchEl) {
      searchEl.addEventListener("input", (e) => {
        _state.searchQuery = String(e.target.value || "");
        clearTimeout(_state.searchDebounceTimer);
        _state.searchDebounceTimer = setTimeout(() => _loadAccounts(), 260);
      });
      searchEl.addEventListener("keydown", async (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          clearTimeout(_state.searchDebounceTimer);
          _state.searchQuery = String(searchEl.value || "");
          await _loadAccounts();
        }
      });
    }
    document.getElementById("crmAccMasterList")?.addEventListener("click", async (e) => {
      const btn = e.target.closest("[data-acc-id]");
      if (!btn) return;
      const aid = btn.dataset.accId;
      if (!aid || aid === _state.selectedAccountId) return;
      await _selectAccount(aid);
    });
  }

  function _bindDetailHeaderEvents(acc) {
    document.getElementById("crmAccBridgeSales")?.addEventListener("click", () => {
      if (typeof _ui().openAccountInSales === "function") _ui().openAccountInSales(acc);
    });
    document.getElementById("crmAccBridgeBuilder")?.addEventListener("click", () => {
      if (typeof _ui().openAccountInBuilder === "function") _ui().openAccountInBuilder(acc);
    });
    document.getElementById("crmAccBridgeChat")?.addEventListener("click", () => {
      if (typeof _ui().openAccountInChat === "function") _ui().openAccountInChat(acc);
    });
    document.getElementById("crmAccBtnAssignExpert")?.addEventListener("click", () => _openAssignExpertModal(acc));

    document.querySelectorAll("#crmAccDetailPane [data-inner-tab]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const nextTab = btn.dataset.innerTab || "profile";
        _state.activeInnerTab = nextTab;
        if (nextTab === "workspace" && _state.selectedAccount) {
          await _loadFolderFiles(acc.account_id, _state.selectedFolderKey);
        }
        _renderDetailPane();
      });
    });
  }

  function _bindProfileTabEvents(acc) {
    document.getElementById("crmAccProfileForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const errBox = document.getElementById("crmAccProfileError");
      if (errBox) {
        errBox.classList.add("hidden");
        errBox.textContent = "";
      }
      const fd = new FormData(e.target);
      const payload = {
        company_name: String(fd.get("company_name") || "").trim(),
        short_name: String(fd.get("short_name") || "").trim(),
        tax_code: String(fd.get("tax_code") || "").trim(),
        status: String(fd.get("status") || "ACTIVE"),
        industry_sector: String(fd.get("industry_sector") || "").trim(),
        website: String(fd.get("website") || "").trim(),
        sales_company_key: String(fd.get("sales_company_key") || "").trim(),
        address: String(fd.get("address") || "").trim(),
      };
      try {
        const updated = await _api(`/api/v1/crm/accounts/${encodeURIComponent(acc.account_id)}`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        _state.selectedAccount = updated;
        _toast("Đã lưu thông tin doanh nghiệp.", "success");
        await _loadAccounts();
      } catch (err) {
        const msg = err?.message || "Lỗi cập nhật hồ sơ.";
        if (errBox) {
          errBox.textContent = _isForbidden(err) ? `Từ chối quyền sửa (403): ${msg}` : msg;
          errBox.classList.remove("hidden");
        }
        _toast(msg, "error");
      }
    });

    document.getElementById("crmAccDeleteBtn")?.addEventListener("click", async () => {
      if (!window.confirm(`Xóa doanh nghiệp "${acc.company_name}" và toàn bộ dữ liệu liên quan?`)) return;
      try {
        await _api(`/api/v1/crm/accounts/${encodeURIComponent(acc.account_id)}`, { method: "DELETE" });
        _toast(`Đã xóa doanh nghiệp "${acc.company_name}".`, "success");
        _state.selectedAccountId = "";
        _state.selectedAccount = null;
        await _loadAccounts();
      } catch (err) {
        const msg = err?.message || "Không thể xóa doanh nghiệp.";
        if (_isForbidden(err)) {
          const body = document.getElementById("crmAccTabBody");
          if (body) body.insertAdjacentHTML("afterbegin", _renderLockedCard("Không đủ quyền xóa doanh nghiệp (403)", msg));
        }
        _toast(msg, "error");
      }
    });
  }

  function _bindContactsTabEvents(acc) {
    document.getElementById("crmAccBtnAddContact")?.addEventListener("click", () => _openContactModal(acc, null));
    document.querySelectorAll("#crmAccTabBody .crm-ct-edit").forEach((btn) => {
      btn.addEventListener("click", () => {
        const ct = _state.contacts.find((c) => c.contact_id === btn.dataset.cid);
        if (ct) _openContactModal(acc, ct);
      });
    });
    document.querySelectorAll("#crmAccTabBody .crm-ct-del").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const cid = btn.dataset.cid;
        if (!cid || !window.confirm("Xóa người liên hệ này?")) return;
        try {
          await _api(`/api/v1/crm/contacts/${encodeURIComponent(cid)}`, { method: "DELETE" });
          _toast("Đã xóa người liên hệ.", "success");
          await _loadAccountContacts(acc.account_id);
          _renderDetailPane();
        } catch (err) {
          _toast(`Lỗi xóa liên hệ: ${err?.message || err}`, "error");
        }
      });
    });
  }

  function _bindEngagementsTabEvents(acc) {
    document.getElementById("crmAccEngLineFilter")?.addEventListener("change", (e) => {
      _state.engagementFilterLine = String(e.target.value || "");
      _renderInnerTabBody(acc);
    });
    document.getElementById("crmAccBtnAddEngagement")?.addEventListener("click", () => _openEngagementModal(acc, null));
    document.querySelectorAll("#crmAccTabBody .crm-eng-edit").forEach((btn) => {
      btn.addEventListener("click", () => {
        const eng = _state.engagements.find((item) => item.engagement_id === btn.dataset.eid);
        if (eng) _openEngagementModal(acc, eng);
      });
    });
  }

  function _bindWorkspaceTabEvents(acc) {
    document.getElementById("crmAccBtnProvisionWs")?.addEventListener("click", async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        const res = await _api(`/api/v1/crm/accounts/${encodeURIComponent(acc.account_id)}/workspace/provision`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ engagement_id: "" }),
        });
        _toast(`Đã khởi tạo/đồng bộ 7 thư mục (${res.sync_status || "LOCAL_ONLY"}).`, "success");
        await _selectAccount(acc.account_id);
      } catch (err) {
        _toast(`Lỗi khởi tạo 7 thư mục: ${err?.message || err}`, "error");
      } finally {
        btn.disabled = false;
      }
    });

    document.querySelectorAll("#crmAccTabBody .crm-folder-card").forEach((card) => {
      const selectFolder = async () => {
        const fKey = card.dataset.folderKey;
        if (!fKey) return;
        _state.selectedFolderKey = fKey;
        await _loadFolderFiles(acc.account_id, fKey);
        _renderInnerTabBody(acc);
      };
      card.addEventListener("click", (e) => {
        if (e.target && e.target.closest("a")) return;
        selectFolder();
      });
      card.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          selectFolder();
        }
      });
    });

    document.getElementById("crmAccUploadForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fileEl = document.getElementById("crmAccUploadFile");
      const folderEl = document.getElementById("crmAccUploadFolder");
      const engEl = document.getElementById("crmAccUploadEng");
      const btn = document.getElementById("crmAccUploadSubmitBtn");
      const fileObj = fileEl?.files?.[0];
      if (!fileObj) return;

      const targetKey = String(folderEl?.value || _state.selectedFolderKey || "00_LEGAL");
      const fd = new FormData();
      fd.append("file", fileObj);
      fd.append("folder_key", targetKey);
      fd.append("engagement_id", String(engEl?.value || ""));

      if (btn) btn.disabled = true;
      try {
        await _api(`/api/v1/crm/accounts/${encodeURIComponent(acc.account_id)}/workspace/files/upload`, {
          method: "POST",
          body: fd,
        });
        _state.selectedFolderKey = targetKey;
        _toast(`Đã tải "${fileObj.name}" vào ${targetKey}.`, "success");
        await _loadAccountWorkspace(acc.account_id);
        _renderDetailPane();
      } catch (err) {
        _toast(`Lỗi tải tệp lên: ${err?.message || err}`, "error");
      } finally {
        if (btn) btn.disabled = false;
      }
    });

    document.querySelectorAll("#crmAccTabBody .crm-ws-download").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const fid = btn.dataset.fid;
        const fname = btn.dataset.fname || "workspace_file";
        if (!fid || typeof _ui().downloadFile !== "function") return;
        await _ui().downloadFile(`/api/v1/crm/files/${encodeURIComponent(fid)}/download`, fname, btn);
      });
    });

    document.querySelectorAll("#crmAccTabBody .crm-ws-drivelink").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const fid = btn.dataset.fid;
        if (!fid) return;
        try {
          const info = await _api(`/api/v1/crm/files/${encodeURIComponent(fid)}/drive-link`);
          const safeLink = _safeUrl(info?.drive_web_link);
          if (safeLink) {
            window.open(safeLink, "_blank", "noopener,noreferrer");
          } else {
            _toast(`Tệp đang lưu cục bộ (${info?.sync_status || "LOCAL_ONLY"}), chưa có link Google Drive.`, "warn");
          }
        } catch (err) {
          _toast(`Lỗi lấy link Drive: ${err?.message || err}`, "error");
        }
      });
    });

    document.querySelectorAll("#crmAccTabBody .crm-ws-delete").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const fid = btn.dataset.fid;
        if (!fid || !window.confirm("Xóa tệp này khỏi workspace?")) return;
        try {
          await _api(`/api/v1/crm/files/${encodeURIComponent(fid)}`, { method: "DELETE" });
          _toast("Đã xóa tệp workspace.", "success");
          await _loadAccountWorkspace(acc.account_id);
          _renderDetailPane();
        } catch (err) {
          _toast(`Lỗi xóa tệp: ${err?.message || err}`, "error");
        }
      });
    });
  }

  function _bindActivitiesTabEvents(acc) {
    document.getElementById("crmAccActivityForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const fd = new FormData(e.target);
      const summary = String(fd.get("summary_vi") || "").trim();
      if (!summary) return;
      const btn = document.getElementById("crmActSubmitBtn");
      if (btn) btn.disabled = true;
      try {
        await _api(`/api/v1/crm/accounts/${encodeURIComponent(acc.account_id)}/activities`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            activity_type: String(fd.get("activity_type") || "NOTE"),
            channel: String(fd.get("channel") || "WEB"),
            engagement_id: String(fd.get("engagement_id") || ""),
            summary_vi: summary,
          }),
        });
        _toast("Đã ghi nhật ký tương tác.", "success");
        await _loadAccountActivities(acc.account_id);
        _renderDetailPane();
      } catch (err) {
        _toast(`Lỗi ghi nhật ký: ${err?.message || err}`, "error");
      } finally {
        if (btn) btn.disabled = false;
      }
    });
  }

  async function _loadAccountContacts(accountId) {
    const res = await _api(`/api/v1/crm/accounts/${encodeURIComponent(accountId)}/contacts`);
    _state.contacts = Array.isArray(res?.items) ? res.items : [];
  }

  async function _loadAccountEngagements(accountId) {
    const res = await _api(`/api/v1/crm/accounts/${encodeURIComponent(accountId)}/engagements?limit=100`);
    _state.engagements = Array.isArray(res?.items) ? res.items : [];
  }

  async function _loadFolderFiles(accountId, folderKey) {
    _state.filesLoading = true;
    try {
      const res = await _api(
        `/api/v1/crm/accounts/${encodeURIComponent(accountId)}/workspace/files?folder_key=${encodeURIComponent(folderKey)}`
      );
      _state.folderFiles = Array.isArray(res?.items) ? res.items : [];
    } catch (_) {
      _state.folderFiles = [];
    } finally {
      _state.filesLoading = false;
    }
  }

  async function _loadAccountWorkspace(accountId) {
    const [foldersRes, allFilesRes] = await Promise.all([
      _api(`/api/v1/crm/accounts/${encodeURIComponent(accountId)}/workspace/folders`),
      _api(`/api/v1/crm/accounts/${encodeURIComponent(accountId)}/workspace/files`),
    ]);
    _state.folders = Array.isArray(foldersRes?.items) ? foldersRes.items : [];
    _state.allFiles = Array.isArray(allFilesRes?.items) ? allFilesRes.items : [];
    await _loadFolderFiles(accountId, _state.selectedFolderKey);
  }

  async function _loadAccountActivities(accountId) {
    const res = await _api(`/api/v1/crm/accounts/${encodeURIComponent(accountId)}/activities?limit=100`);
    _state.activities = Array.isArray(res?.items) ? res.items : [];
  }

  function _applyFolderFilesFromAll(folderKey) {
    const folderRec = _state.folders.find((f) => f.folder_key === folderKey);
    _state.folderFiles = folderRec
      ? _state.allFiles.filter((file) => file.folder_id === folderRec.folder_id)
      : [];
  }

  async function _selectAccount(accountId) {
    const seq = ++_state.selectSeq;
    _state.selectedAccountId = accountId;
    _state.detailForbiddenMessage = "";
    _state.detailLoading = true;
    _renderMasterList();
    _renderDetailPane();

    try {
      let loadedUnified = false;
      try {
        const unified = await _api(`/api/v1/crm/accounts/${encodeURIComponent(accountId)}/unified-360`);
        if (seq !== _state.selectSeq) return;
        if (unified && unified.account) {
          _state.selectedAccount = unified.account;
          _state.contacts = Array.isArray(unified.contacts) ? unified.contacts : [];
          _state.engagements = Array.isArray(unified.engagements) ? unified.engagements : [];
          _state.salesSessions = Array.isArray(unified.sales_sessions) ? unified.sales_sessions : [];
          _state.deliveryProjects = Array.isArray(unified.delivery_projects) ? unified.delivery_projects : [];
          _state.memoryFacts = Array.isArray(unified.long_term_memory_facts) ? unified.long_term_memory_facts : [];
          _state.folders = Array.isArray(unified.workspace_folders) ? unified.workspace_folders : [];
          _state.allFiles = Array.isArray(unified.workspace_files) ? unified.workspace_files : [];
          _applyFolderFilesFromAll(_state.selectedFolderKey);
          _state.activities = Array.isArray(unified.activity_logs) ? unified.activity_logs : [];
          loadedUnified = true;
        }
      } catch (uErr) {
        if (_isForbidden(uErr)) throw uErr;
      }

      if (!loadedUnified) {
        const acc = await _api(`/api/v1/crm/accounts/${encodeURIComponent(accountId)}`);
        if (seq !== _state.selectSeq) return;
        _state.selectedAccount = acc;
        _state.salesSessions = [];
        _state.deliveryProjects = [];
        _state.memoryFacts = [];
        await Promise.all([
          _loadAccountContacts(accountId),
          _loadAccountEngagements(accountId),
          _loadAccountWorkspace(accountId),
          _loadAccountActivities(accountId),
        ]);
        if (seq !== _state.selectSeq) return;
      }
      _updateKpis();
    } catch (err) {
      if (seq !== _state.selectSeq) return;
      if (_isForbidden(err)) {
        _state.detailForbiddenMessage = err?.message || "Bạn không có quyền truy cập hồ sơ doanh nghiệp này.";
      } else {
        _toast(`Lỗi tải hồ sơ doanh nghiệp: ${err?.message || err}`, "error");
      }
      _state.selectedAccount = null;
      _state.salesSessions = [];
      _state.deliveryProjects = [];
      _state.memoryFacts = [];
    } finally {
      if (seq === _state.selectSeq) {
        _state.detailLoading = false;
        _renderMasterList();
        _renderDetailPane();
      }
    }
  }

  async function _loadAccounts() {
    const seq = ++_state.listSeq;
    _state.listLoading = true;
    _state.forbiddenMessage = "";
    _renderMasterList();

    const params = new URLSearchParams({ limit: "100", offset: "0" });
    if (_state.searchQuery.trim()) params.set("query", _state.searchQuery.trim());
    if (_state.statusFilter) params.set("status", _state.statusFilter);

    try {
      const res = await _api(`/api/v1/crm/accounts?${params.toString()}`);
      if (seq !== _state.listSeq) return;
      _state.accounts = Array.isArray(res?.items) ? res.items : [];
      if (_state.accounts.length) {
        const stillExists = _state.accounts.some((a) => a.account_id === _state.selectedAccountId);
        const targetId = stillExists ? _state.selectedAccountId : _state.accounts[0].account_id;
        _state.listLoading = false;
        await _selectAccount(targetId);
      } else {
        _state.selectedAccountId = "";
        _state.selectedAccount = null;
        _state.contacts = [];
        _state.engagements = [];
        _state.folders = [];
        _state.allFiles = [];
        _state.folderFiles = [];
        _state.activities = [];
        _state.salesSessions = [];
        _state.deliveryProjects = [];
        _state.memoryFacts = [];
        _updateKpis();
      }
    } catch (err) {
      if (seq !== _state.listSeq) return;
      if (_isForbidden(err)) {
        _state.forbiddenMessage = err?.message || "Tài khoản không có quyền truy cập CRM 360.";
      } else {
        _toast(`Lỗi tải danh sách doanh nghiệp: ${err?.message || err}`, "error");
      }
      _state.accounts = [];
      _state.selectedAccount = null;
      _updateKpis();
    } finally {
      if (seq === _state.listSeq) {
        _state.listLoading = false;
        _renderMasterList();
        _renderDetailPane();
      }
    }
  }

  function registerAccountsView() {
    if (!window.ISOCrmUI || typeof window.ISOCrmUI.registerView !== "function") return;
    window.ISOCrmUI.registerView("accounts", {
      async init(panelEl, opts = {}) {
        _state.panelEl = panelEl;
        if (opts && typeof opts.query === "string") {
          _state.searchQuery = opts.query.trim();
        }
        _injectStyles();
        _renderShell();
      },
      async load(opts = {}) {
        if (opts && typeof opts.query === "string") {
          _state.searchQuery = opts.query.trim();
          const input = document.getElementById("crmAccSearchInput");
          if (input) input.value = _state.searchQuery;
        }
        await _loadAccounts();
      },
      async onSearch(query) {
        _state.searchQuery = String(query || "").trim();
        const input = document.getElementById("crmAccSearchInput");
        if (input) input.value = _state.searchQuery;
        await _loadAccounts();
      },
      onPrincipalChange() {
        _state.adminUsersLoaded = false;
        _state.adminUsers = [];
        if (_state.panelEl && _state.panelEl.classList.contains("active")) {
          _loadAccounts();
        }
      },
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", registerAccountsView);
  } else {
    registerAccountsView();
  }
})();
