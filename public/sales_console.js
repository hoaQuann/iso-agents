/* ISO Sales Multi-Agent Studio Console (Tab 5 — 6 Sub-Tabs, RBAC-aware, Blob-Auth Preview)
 * Reuses globals from app.js: api(), apiUrl(), applyAuthHeaders(), downloadProtectedFile(), escapeHtml().
 * Reuses theme-aware classes & CSS variables from styles.css.
 */
(function () {
  "use strict";

  const _state = {
    principal: null,
    subTab: "intake",
    sessions: [],
    companies: [],
    activeSession: null,
    activeApprovals: [],
    pricingCatalog: null,
    pricingAudit: [],
    pricingOrgCode: "ISOCERT",
    pricingOrgName: "ISOCERT",
    pricingOrgType: "CERT_BODY",
    pricingOrgs: [],
    pricingPackageNaming: {},
    pricingEnabledActivities: ["CONSULTING", "TRAINING", "CERTIFICATION"],
    pricingPackages: [],
    pricingBranding: {},
    pricingAddOrgOpen: false,
    intakeOrgCode: "",
    intakeIsJv: false,
    intakePartnerOrgCode: "",
    intakePackageCode: "ALL",
    discountApprovals: [],
    pricingDisplayMode: "BOTH",
    vcbRate: {
      sell: 25940,
      buy_transfer: 25560,
      buy_cash: 25530,
      vcb_updated_at: "Tham chiếu",
      source: "FALLBACK_OFFLINE",
      is_live: false,
    },
    additionalAuditSites: [],
    ocrSourceFile: "",
    scanCodesResult: null,
    previewDocType: "methodology",
    previewBlobUrl: null,
    memoryFacts: [],
    ragSearchHits: [],
    ragSearchHsHits: [],
    ragSearchMemoryFacts: [],
    ragSearchQueried: false,
    ragSearchMeta: null,
    ragScanResult: null,
    knowledgeSummary: null,
    traces: [],
    evalReport: null,
    selectedRevisionNo: null,
    _loadingPreview: false,
  };

  function _esc(v) {
    if (typeof window.escapeHtml === "function") return window.escapeHtml(v);
    return String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function _isAdmin() {
    return !_state.principal || _state.principal.role === "admin" || _state.principal.is_admin === true;
  }

  function _perm(name, fallback = true) {
    if (_isAdmin()) return true;
    const p = (_state.principal && _state.principal.permissions) || {};
    return typeof p[name] === "boolean" ? p[name] : fallback;
  }

  function _maxDiscountPct() {
    if (_isAdmin()) return 50;
    const val = Number(_state.principal?.permissions?.max_discount_pct ?? 10);
    return Number.isFinite(val) ? val : 10;
  }

  function _fmtVndNum(n, decimals = 0) {
    if (n === null || n === undefined || Number.isNaN(Number(n))) return "0";
    const neg = Number(n) < 0;
    const val = Math.abs(Number(n));
    if (decimals <= 0) {
      const s = Math.round(val).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".");
      return neg ? "-" + s : s;
    }
    const fixed = val.toFixed(decimals);
    const parts = fixed.split(".");
    return (neg ? "-" : "") + parts[0].replace(/\B(?=(\d{3})+(?!\d))/g, ".") + "," + parts[1];
  }

  function _fmtVnd(n) {
    return `${_fmtVndNum(n, 0)} VND`;
  }

  function _fmtUsdFromVnd(vndAmount, rateOverride = null) {
    const rate = Number(rateOverride || _state.vcbRate?.sell || 25940);
    const eff = rate > 0 ? rate : 25940;
    const usd = Number(vndAmount || 0) / eff;
    return usd.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + " USD";
  }

  function _fmtMoneyByMode(vndAmount, mode = _state.pricingDisplayMode, rateOverride = null) {
    if (mode === "USD") return _fmtUsdFromVnd(vndAmount, rateOverride);
    if (mode === "BOTH") return `${_fmtVnd(vndAmount)} (≈ ${_fmtUsdFromVnd(vndAmount, rateOverride)})`;
    return _fmtVnd(vndAmount);
  }

  function _parseVndText(str, allowNull = false) {
    const s = String(str ?? "").trim();
    if (allowNull && s === "") return null;
    const cleaned = s.replace(/\./g, "").replace(/,/g, ".").replace(/[^\d.-]/g, "");
    const num = Number(cleaned);
    return Number.isNaN(num) ? 0 : Math.round(num);
  }

  function _revokePreviewBlobUrl() {
    if (_state.previewBlobUrl) {
      try {
        URL.revokeObjectURL(_state.previewBlobUrl);
      } catch (_) {}
      _state.previewBlobUrl = null;
    }
  }

  function _unwrapSession(raw) {
    if (!raw || typeof raw !== "object") return null;
    const obj = raw.session && typeof raw.session === "object" ? raw.session : raw;
    if (obj.payload && typeof obj.payload === "object" && obj.payload.customer_profile) {
      const merged = {
        ...obj.payload,
        session_id: obj.session_id || obj.payload.session_id,
        owner_id: obj.owner_id || obj.payload.owner_id || "",
        company_key: obj.company_key || obj.payload.company_key || "",
        lifecycle_status: obj.lifecycle_status || obj.payload.lifecycle_status || "DRAFT_DEMO",
        linked_delivery_task_id: obj.linked_delivery_task_id ?? obj.payload.linked_delivery_task_id ?? "",
        updated_at: obj.updated_at || obj.payload.updated_at || "",
      };
      return merged;
    }
    return obj;
  }

  function _stagePillClass(stage) {
    const st = String(stage || "").toUpperCase();
    if (["AGREED_FINAL", "CONTRACTED", "PROJECT_ACTIVE", "HANDED_OFF_TO_DELIVERY", "COMPLETED"].includes(st)) {
      return "pill-ok";
    }
    if (st === "PENDING_DISCOUNT_APPROVAL") return "pill-warn";
    return "pill-info";
  }

  function _ownerLiveSalesChannel() {
    const owner = _state.principal?.canonical_owner_id || _state.principal?.primary_owner_id || "admin";
    return `sales_live_${owner}`;
  }

  function _liveSalesTopoChannel() {
    if (_state.activeSession && _state.activeSession.session_id) {
      return _state.activeSession.session_id;
    }
    return _ownerLiveSalesChannel();
  }

  function _connectOwnerLiveSalesTopology() {
    if (!window.ISOLiveTopology) return;
    const ch = _ownerLiveSalesChannel();
    window.ISOLiveTopology.setChannel("sales_pipeline", ch);
    window.ISOLiveTopology.connect(ch, { view: "sales_pipeline", autoOpen: false });
  }

  function _connectSalesTopology(autoOpen = false) {
    if (!window.ISOLiveTopology) return;
    const ch = _liveSalesTopoChannel();
    window.ISOLiveTopology.setChannel("sales_pipeline", ch);
    window.ISOLiveTopology.connect(ch, { view: "sales_pipeline", autoOpen });
  }

  function _setSession(sessionObj) {
    const normalized = _unwrapSession(sessionObj);
    _state.activeSession = normalized;
    const revs = normalized?.revisions || [];
    _state.selectedRevisionNo = normalized?.agreed_revision || (revs.length ? revs[revs.length - 1].version_no : null);
    if (normalized?.session_id && window.ISOLiveTopology) {
      window.ISOLiveTopology.setChannel("sales_pipeline", normalized.session_id);
      if (window.ISOLiveTopology.isOpen && window.ISOLiveTopology.currentView === "sales_pipeline") {
        window.ISOLiveTopology.connect(normalized.session_id, { view: "sales_pipeline", autoOpen: false });
      }
    }
  }

  async function _openSessionById(sessionId, targetSubTab = null) {
    const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(sessionId)}`);
    _setSession(res.session || res);
    _state.activeApprovals = res.discount_approvals || [];
    if (targetSubTab) _state.subTab = targetSubTab;
    _renderShell();
  }

  function _renderShell() {
    const root = document.getElementById("salesConsoleRoot");
    if (!root) return;
    if (_state.subTab !== "demo") _revokePreviewBlobUrl();

    const isAdmin = _isAdmin();
    const canViewPricing = _perm("can_view_pricing_catalog", true);
    if (!canViewPricing && _state.subTab === "pricing") _state.subTab = "intake";
    if (!isAdmin && _state.subTab === "traces") _state.subTab = "intake";

    const active = _state.activeSession;
    const activeCompany = active?.customer_profile?.company_name || "";
    const rolePill = isAdmin
      ? `<span class="pill pill-ok">Admin (Toàn quyền)</span>`
      : `<span class="pill pill-info">Member (Trần CK: ${_esc(_maxDiscountPct())}%)</span>`;
    const fxSell = Number(_state.vcbRate?.sell || 25940);
    const fxUpdated = _state.vcbRate?.vcb_updated_at || "Tham chiếu";
    const fxPill = `<span class="pill ${_state.vcbRate?.is_live ? "pill-ok" : "pill-muted-dark"}" title="Tỷ giá bán ra Vietcombank • Cập nhật: ${_esc(fxUpdated)}">VCB: 1 USD = ${_esc(_fmtVnd(fxSell))}</span>`;
    const sessPill = active
      ? `<span class="pill ${_stagePillClass(active.lifecycle_status)}">${_esc(active.session_id)} • ${_esc(activeCompany)} (${_esc(active.lifecycle_status)})</span>`
      : `<span class="pill pill-muted-dark">Chưa chọn phiên Sales</span>`;

    root.innerHTML = `
      <div class="card" style="margin-bottom:12px;">
        <div class="sub-box-header" style="align-items:center;flex-wrap:wrap;gap:10px;margin-bottom:10px;">
          <div>
            <h3 style="margin:0;">ISO Sales Studio (8 Agent • OCR ĐKKD • Báo giá 4×7 • QA Critic • CRM)</h3>
            <p class="hint-text" style="margin:2px 0 0;">Quét mã HS/VSIC/IAF, Copilot SSE, Preview HTML xác thực, 8 tệp TCVN 6909:2001, Hợp đồng &amp; 10 mốc M1–M10.</p>
          </div>
          <div class="inline-checks" style="gap:6px;">
            <button type="button" id="btnOpenSalesTopology" class="btn btn-secondary btn-sm" title="Mở sơ đồ dòng chảy 8 Sales Agents & Cổng xác minh HS/VSIC/IAF thời gian thực">📡 Live Topology (8 Agents)</button>
            ${fxPill}
            ${rolePill}
            ${sessPill}
          </div>
        </div>
        <div class="inline-checks" style="gap:6px;flex-wrap:wrap;">
          <button type="button" class="btn btn-sm ${_state.subTab === "intake" ? "btn-primary" : "btn-secondary"}" data-sales-sub="intake">1. Nhập liệu &amp; OCR ĐKKD</button>
          <button type="button" class="btn btn-sm ${_state.subTab === "demo" ? "btn-primary" : "btn-secondary"}" data-sales-sub="demo">2. Workspace, Copilot &amp; Preview</button>
          <button type="button" class="btn btn-sm ${_state.subTab === "crm" ? "btn-primary" : "btn-secondary"}" data-sales-sub="crm">3. CRM, Hợp đồng &amp; M1–M10</button>
          ${canViewPricing ? `<button type="button" class="btn btn-sm ${_state.subTab === "pricing" ? "btn-primary" : "btn-secondary"}" data-sales-sub="pricing">4. Bảng giá &amp; Chiết khấu</button>` : ""}
          <button type="button" class="btn btn-sm ${_state.subTab === "knowledge" ? "btn-primary" : "btn-secondary"}" data-sales-sub="knowledge">5. Memory &amp; Kho Tri Thức</button>
          ${isAdmin ? `<button type="button" class="btn btn-sm ${_state.subTab === "traces" ? "btn-primary" : "btn-secondary"}" data-sales-sub="traces">6. Kiến trúc, Traces &amp; Evals</button>` : ""}
        </div>
      </div>
      <div id="salesSubBody"></div>
    `;

    root.querySelectorAll("[data-sales-sub]").forEach((btn) => {
      btn.onclick = () => {
        const nextTab = btn.dataset.salesSub;
        if (nextTab === "pricing" && !_perm("can_view_pricing_catalog", true)) return;
        if (nextTab === "traces" && !_isAdmin()) return;
        _state.subTab = nextTab;
        _renderShell();
      };
    });
    document.getElementById("btnOpenSalesTopology")?.addEventListener("click", () => {
      _connectSalesTopology(true);
    });
    _renderSubBody();
  }

  function _renderSubBody() {
    const body = document.getElementById("salesSubBody");
    if (!body) return;
    if (_state.subTab === "intake") _renderIntake(body);
    else if (_state.subTab === "demo") _renderDemo(body);
    else if (_state.subTab === "crm") _renderCrm(body);
    else if (_state.subTab === "pricing") _renderPricing(body);
    else if (_state.subTab === "knowledge") _renderKnowledge(body);
    else if (_state.subTab === "traces") {
      if (!_isAdmin()) {
        body.innerHTML = `<div class="card"><p class="hint-text">Chỉ Quản trị viên (Admin) mới có quyền truy cập khu vực Traces &amp; Evals.</p></div>`;
        return;
      }
      _renderTracesAndEvals(body);
    }
  }

  // =========================================================================
  // SUB-TAB 1: INTAKE, OCR ĐKKD, RAW TEXT PARSER, MULTI-SITE & HS/VSIC SCAN
  // =========================================================================
  function _renderProductCodesTable(pc) {
    if (!pc) return "";
    const items = Array.isArray(pc.items) ? pc.items : [];
    const hsSummary = (pc.primary_hs_codes || []).join(", ") || "—";
    const vsicSummary = (pc.primary_vsic_codes || []).join(", ") || "—";
    const iafSummary = (pc.primary_iaf_ea_codes || []).join(", ") || "—";
    const iso22k = (pc.iso22003_categories || []).join(", ");

    const rowsHtml = items.length
      ? items
          .map(
            (it) => `<tr>
              <td><strong>${_esc(it.product_name || it.product_or_service || "")}</strong></td>
              <td><code>${_esc(it.hs_code || "—")}</code>${it.hs_chapter_note ? `<div class="hint-text">${_esc(it.hs_chapter_note)}</div>` : ""}</td>
              <td>${_esc(it.vsic_code || "—")}</td>
              <td><strong>${_esc(it.iaf_ea_code || it.iso_applicability || "—")}</strong>${it.food_chain_category ? `<div class="hint-text">ISO 22003: ${_esc(it.food_chain_category)}</div>` : ""}</td>
              <td><span class="hint-text">${_esc(it.testing_or_conformity_note || it.regulatory_note || "")}</span></td>
            </tr>`
          )
          .join("")
      : "";

    return `
      <div class="summary-banner" style="margin-bottom:8px;">
        <strong>HS:</strong> <code>${_esc(hsSummary)}</code> •
        <strong>VSIC:</strong> <code>${_esc(vsicSummary)}</code> •
        <strong>IAF/EA:</strong> <code>${_esc(iafSummary)}</code>
        ${iso22k ? ` • <strong>ISO 22003:</strong> <code>${_esc(iso22k)}</code>` : ""}
        ${pc.confidence_note_vi ? `<div class="hint-text">${_esc(pc.confidence_note_vi)}</div>` : ""}
      </div>
      ${
        rowsHtml
          ? `<div class="table-scroll data-table-scroll">
              <table class="data-table">
                <thead><tr><th>Sản phẩm / Phạm vi</th><th>HS Code</th><th>Mã ngành VSIC</th><th>Mã IAF / EA</th><th>Lưu ý thử nghiệm / Hợp quy</th></tr></thead>
                <tbody>${rowsHtml}</tbody>
              </table>
            </div>`
          : ""
      }
    `;
  }

  const _ACT_LABELS_VI = {
    CONSULTING: "Tư vấn",
    TRAINING: "Đào tạo",
    CERTIFICATION: "Chứng nhận",
    TESTING: "Thử nghiệm",
  };
  const _DEFAULT_ACTS_BY_TYPE = {
    TRAINING_CONSULTING: ["CONSULTING", "TRAINING"],
    CERT_ONLY: ["CERTIFICATION"],
    CERT_BODY: ["CERTIFICATION", "TRAINING", "CONSULTING"],
    TESTING_LAB: ["TESTING"],
    INSPECTION_BODY: ["TESTING", "CERTIFICATION"],
    CALIBRATION_BODY: ["TESTING"],
    PARTNER: ["CONSULTING", "TRAINING", "CERTIFICATION"],
  };
  function _actBadgesHtml(acts) {
    const list = Array.isArray(acts) && acts.length ? acts : ["CONSULTING", "TRAINING", "CERTIFICATION"];
    return list.map((a) => `<span class="pill pill-info" style="font-size:11px;padding:1px 7px;">${_esc(_ACT_LABELS_VI[a] || a)}</span>`).join(" ");
  }
  function _getOrgEntry(code) {
    const c = String(code || "ISOCERT").trim().toUpperCase();
    const list = Array.isArray(_state.pricingOrgs) ? _state.pricingOrgs : [];
    return list.find((o) => String(o.org_code || "").toUpperCase() === c) || {
      org_code: c, org_name: c, org_type: "CERT_BODY",
      enabled_activities: ["CONSULTING", "TRAINING", "CERTIFICATION"], packages: [],
    };
  }
  function _effectiveIntakeActivities() {
    const prim = _getOrgEntry(_state.intakeOrgCode || _state.principal?.organization_code || "ISOCERT");
    const set = new Set(Array.isArray(prim.enabled_activities) && prim.enabled_activities.length ? prim.enabled_activities : ["CONSULTING", "TRAINING", "CERTIFICATION"]);
    if (_state.intakeIsJv && _state.intakePartnerOrgCode) {
      const part = _getOrgEntry(_state.intakePartnerOrgCode);
      (part.enabled_activities || []).forEach((a) => set.add(a));
    }
    return Array.from(set);
  }

  function _renderIntake(body) {
    const maxDisc = _maxDiscountPct();
    if (!_state.intakeOrgCode) {
      _state.intakeOrgCode = String(_state.principal?.organization_code || "ISOCERT").trim().toUpperCase() || "ISOCERT";
    }
    const orgList = Array.isArray(_state.pricingOrgs) && _state.pricingOrgs.length
      ? _state.pricingOrgs
      : [{ org_code: "ISOCERT", org_name: "ISOCERT", org_type: "CERT_BODY", enabled_activities: ["CONSULTING", "TRAINING", "CERTIFICATION"], packages: [] }];
    const primOrg = _getOrgEntry(_state.intakeOrgCode);
    const primOrgOpts = orgList.map((o) => {
      const oc = String(o.org_code || "").toUpperCase();
      return `<option value="${_esc(oc)}" ${oc === primOrg.org_code ? "selected" : ""}>${_esc(oc)} — ${_esc(o.org_name || oc)}</option>`;
    }).join("");
    const partOrgOpts = [`<option value="">-- Chọn tổ chức liên danh --</option>`].concat(
      orgList.filter((o) => String(o.org_code || "").toUpperCase() !== primOrg.org_code).map((o) => {
        const oc = String(o.org_code || "").toUpperCase();
        const tag = Array.isArray(o.enabled_activities) ? ` [${o.enabled_activities.map((a) => _ACT_LABELS_VI[a] || a).join(" / ")}]` : "";
        return `<option value="${_esc(oc)}" ${oc === String(_state.intakePartnerOrgCode || "").toUpperCase() ? "selected" : ""}>${_esc(oc)} — ${_esc(o.org_name || oc)}${_esc(tag)}</option>`;
      })
    ).join("");
    const primPkgs = (Array.isArray(primOrg.packages) ? primOrg.packages : []).filter((pk) => pk && pk.is_active !== false);
    const pkgOpts = [`<option value="ALL" ${_state.intakePackageCode === "ALL" ? "selected" : ""}>So sánh tất cả gói (${primPkgs.length || 2} gói)</option>`]
      .concat(primPkgs.map((pk) => `<option value="${_esc(pk.package_code)}" ${_state.intakePackageCode === pk.package_code ? "selected" : ""}>${_esc(pk.label_vi || pk.package_code)}</option>`))
      .join("");
    const effActs = _effectiveIntakeActivities();
    const hasCert = effActs.includes("CERTIFICATION");
    const hasTrain = effActs.includes("TRAINING");
    body.innerHTML = `
      <div class="grid-2" style="align-items:start;">
        <div class="card">
          <div class="sub-box-header" style="flex-wrap:wrap;">
            <h4 style="margin:0;">1A. Nhập 6 nhóm thông tin khách hàng &amp; Đa địa điểm</h4>
            <div class="inline-checks" style="gap:6px;">
              <button type="button" id="btnPresetFood" class="btn btn-secondary btn-sm">Mẫu 1: Thực phẩm / Yến sào</button>
              <button type="button" id="btnPresetAgri" class="btn btn-secondary btn-sm">Mẫu 2: VietGAP / Hữu cơ (25 Ha)</button>
              <button type="button" id="btnPresetMech" class="btn btn-secondary btn-sm">Mẫu 3: Cơ khí / CNTT (Đa địa điểm)</button>
            </div>
          </div>

          <form id="salesIntakeForm">
            <div class="sub-box" style="margin-bottom:10px;border-color:rgba(56,189,248,0.4);">
              <div class="sub-box-title">Đơn vị thực hiện &amp; Mô hình báo giá</div>
              <div class="grid-2" style="gap:10px;">
                <div class="field">
                  <label for="sProviderOrg">Tổ chức thực hiện chính</label>
                  <select id="sProviderOrg">${primOrgOpts}</select>
                  <div id="sPrimaryOrgActs" style="margin-top:4px;display:flex;gap:4px;flex-wrap:wrap;">${_actBadgesHtml(primOrg.enabled_activities)}</div>
                </div>
                <div class="field">
                  <label for="sPackageSelect">Gói dịch vụ áp dụng</label>
                  <select id="sPackageSelect">${pkgOpts}</select>
                </div>
              </div>
              <div class="inline-checks" style="margin-top:8px;gap:12px;flex-wrap:wrap;align-items:center;">
                <label class="check-label"><input id="sIsJointVenture" type="checkbox" ${_state.intakeIsJv ? "checked" : ""} /> <strong>Báo giá liên danh</strong> (ghép thêm tổ chức phối hợp)</label>
                <div id="sPartnerOrgWrap" class="${_state.intakeIsJv ? "" : "hidden"}" style="min-width:260px;flex:1;">
                  <select id="sPartnerOrg" style="width:100%;">${partOrgOpts}</select>
                </div>
              </div>
              <div id="sIntakeModelHint" class="hint-text" style="margin-top:4px;">${hasCert ? "Bao gồm đánh giá Chứng nhận & dấu IAF." : "Chế độ chỉ Tư vấn / Đào tạo — tự động ẩn các mục Chứng nhận, dấu IAF & giám sát bên thứ 3."}</div>
            </div>

            <div class="grid-2" style="gap:10px;">
              <div class="field"><label for="sCompanyName">Tên Doanh nghiệp / HTX / Nông hộ *</label><input id="sCompanyName" type="text" required placeholder="VD: Công ty TNHH Thực phẩm Yến Sào ABC" /></div>
              <div class="field"><label for="sTaxCode">Mã số thuế / Số ĐKKD</label><input id="sTaxCode" type="text" placeholder="0109123456" /></div>
            </div>

            <div class="field" style="margin-top:8px;">
              <label for="sHqAddr">Địa chỉ trụ sở chính (theo ĐKKD)</label>
              <input id="sHqAddr" type="text" placeholder="Số 12 Nguyễn Trãi, Q. Thanh Xuân, Hà Nội" />
              <label class="check-label" style="margin-top:4px;"><input id="sHqAuditSite" type="checkbox" checked /> Trụ sở chính là địa điểm đánh giá chứng nhận</label>
            </div>

            <div class="sub-box">
              <div class="sub-box-title">Địa điểm Xưởng / Cơ sở &amp; Chứng minh Pháp lý</div>
              <div class="field">
                <label for="sFactoryAddr">Địa chỉ xưởng sản xuất / cơ sở (ghi "trùng" nếu trùng trụ sở)</label>
                <input id="sFactoryAddr" type="text" value="trùng" placeholder='Ghi "trùng" nếu giống trụ sở' />
              </div>
              <div class="inline-checks" style="margin:6px 0;">
                <label class="check-label"><input id="sFactoryAuditSite" type="checkbox" checked /> Xưởng là địa điểm đánh giá</label>
                <label class="check-label"><input id="sFactoryLegalProof" type="checkbox" checked /> Có giấy tờ pháp lý chứng minh thuộc DN</label>
              </div>
              <div class="field">
                <input id="sFactoryLegalNote" type="text" placeholder="Ghi chú pháp lý (ĐKKD địa điểm KD, HĐ thuê xưởng, GCN QSDĐ...)" />
              </div>

              <div class="sub-box-header" style="margin-top:10px;">
                <span class="label-small">Địa điểm đánh giá bổ sung (Multi-site)</span>
                <button type="button" id="btnAddAuditSite" class="btn btn-secondary btn-sm">+ Thêm địa điểm</button>
              </div>
              <div id="sAdditionalSitesBox"></div>
              <div id="sAuditSitesPill" class="hint-text" style="font-weight:600;"></div>
            </div>

            <div class="field">
              <div class="sub-box-header" style="margin-bottom:4px;">
                <label for="sScope" style="margin:0;">Lĩnh vực hoạt động &amp; Sản phẩm / Phạm vi chứng nhận *</label>
                <button type="button" id="btnSalesScanCodes" class="btn btn-secondary btn-sm">Quét mã HS / VSIC / IAF</button>
              </div>
              <textarea id="sScope" rows="2" required placeholder="VD: Sản xuất chế biến nước yến sào đóng lọ, tổ yến tinh chế xuất khẩu"></textarea>
            </div>
            <div id="salesScanResult" style="margin:8px 0;"></div>

            <div class="grid-3" style="gap:10px;margin-top:8px;">
              <div class="field">
                <label for="sScaleBasis">Cơ sở tính quy mô</label>
                <select id="sScaleBasis">
                  <option value="EMPLOYEES_AND_DEPTS">Nhân sự &amp; Phòng ban</option>
                  <option value="FARMING_AREA_HA">Diện tích vùng trồng (Ha — VietGAP/Hữu cơ)</option>
                </select>
              </div>
              <div class="field"><label for="sOption">Phương án đề xuất</label>
                <select id="sOption">
                  <option value="COMPARE_BOTH">So sánh PA1 &amp; PA2</option>
                  <option value="OPTION_1_INTENSIVE">PA1 — Chuyên sâu (8 bước)</option>
                  <option value="OPTION_2_BASIC">PA2 — Tiêu chuẩn (5 bước)</option>
                </select>
              </div>
              <div class="field"><label for="sCurrency">Tiền tệ báo giá</label>
                <select id="sCurrency">
                  <option value="VND">VND (chuẩn VN)</option>
                  <option value="BOTH">Song tệ VND + USD (VCB)</option>
                  <option value="USD">USD (tỷ giá VCB)</option>
                </select>
              </div>
            </div>

            <div id="sEmpGroup" class="grid-3" style="gap:10px;margin-top:8px;">
              <div class="field"><label for="sOfficialEmp">Nhân sự chính thức</label><input id="sOfficialEmp" type="number" min="0" value="20" /></div>
              <div class="field"><label for="sContractEmp">Nhân lực thuê / thời vụ</label><input id="sContractEmp" type="number" min="0" value="10" /></div>
              <div class="field"><label for="sDeptCount">Số phòng ban</label><input id="sDeptCount" type="number" min="1" value="4" /></div>
            </div>
            <div id="sHaGroup" class="sub-box hidden">
              <div class="field">
                <label for="sHaCount">Diện tích vùng trồng / vùng nuôi (Ha)</label>
                <input id="sHaCount" type="number" min="0" step="0.5" value="25" />
                <div id="sHaTierHint" class="hint-text">≤ 10 Ha: Nhỏ | &gt;10–20 Ha: Nhỏ→Vừa | &gt;20–50 Ha: Vừa→Lớn | &gt;50 Ha: Lớn</div>
              </div>
            </div>

            <div class="field" style="margin-top:8px;">
              <label for="sDeptDetails">Chi tiết cơ cấu phòng ban (QA/QC, IT, HSE, Pháp chế...)</label>
              <input id="sDeptDetails" type="text" placeholder="VD: Ban Giám đốc, Kinh doanh, QA/QC, Sản xuất, Kho" />
            </div>

            <div class="grid-2" style="gap:10px;margin-top:8px;">
              <div class="field"><label for="sStandards">Tiêu chuẩn yêu cầu (cách nhau dấu phẩy)</label><input id="sStandards" type="text" value="ISO 9001:2015" placeholder="ISO 9001:2015, ISO 22000:2018..." /></div>
              <div class="field">
                <label for="sDiscount">Chiết khấu thêm (%) — Trần trực tiếp: ${maxDisc}%</label>
                <input id="sDiscount" type="number" min="0" max="50" step="0.5" value="0" />
                <div id="sDiscountWarn" class="hint-text hidden" style="color:#f59e0b;font-weight:600;"></div>
              </div>
            </div>

            <div class="grid-3" style="gap:10px;margin-top:8px;">
              <div class="field" data-req-act="TRAINING" style="${hasTrain ? "" : "display:none;"}"><label for="sAwarenessTrainees">HV cấp CC Nhận thức (&gt;10 tính thêm)</label><input id="sAwarenessTrainees" type="number" min="0" value="0" /></div>
              <div class="field" data-req-act="TRAINING" style="${hasTrain ? "" : "display:none;"}"><label for="sInternalAuditTrainees">HV cấp CC ĐGNB (&gt;5 tính thêm)</label><input id="sInternalAuditTrainees" type="number" min="0" value="0" /></div>
              <div class="field"><label for="sTccsCount">Số bộ sản phẩm TCCS (5M/SP)</label><input id="sTccsCount" type="number" min="0" value="0" /></div>
              <div class="field" data-req-act="CERTIFICATION" style="${hasCert ? "" : "display:none;"}"><label for="sConfGroups">Số nhóm SP Hợp quy QCVN / TCVN</label><input id="sConfGroups" type="number" min="0" value="0" /></div>
              <div class="field"><label for="sOcopCount">Số bộ hồ sơ OCOP (18M/bộ)</label><input id="sOcopCount" type="number" min="0" value="0" /></div>
              <div class="field"><label for="sLayoutCount">Số cơ sở Tư vấn Layout (5M/cơ sở)</label><input id="sLayoutCount" type="number" min="1" value="1" /></div>
            </div>

            <div class="sub-box" style="margin-top:10px;">
              <div class="inline-checks" style="gap:16px;">
                <label class="check-label" data-req-act="CERTIFICATION" style="${hasCert ? "" : "display:none;"}"><input id="sIafMark" type="checkbox" /> Kèm dấu công nhận IAF (6.000.000 VND/dấu)</label>
                <label class="check-label"><input id="sNeedLayout" type="checkbox" /> Kèm Tư vấn Layout xưởng/kho (5.000.000 VND/cơ sở)</label>
              </div>
            </div>

            <div class="action-bar">
              <button type="submit" id="btnSalesAnalyze" class="btn btn-primary">Phân tích 8 Agent &amp; Lập Báo Giá Demo</button>
            </div>
          </form>
          <div id="salesIntakeStatus" class="hint-text" style="margin-top:8px;"></div>
        </div>

        <div>
          <div class="card" style="margin-bottom:12px;">
            <h4>1B. Đọc bản scan Giấy ĐKKD / PDF bằng AI Vision OCR</h4>
            <p class="hint-text">Tải ảnh (JPG/PNG/WEBP) hoặc PDF Giấy ĐKKD để tự điền Tên công ty, MST, Trụ sở và Ngành nghề vào form bên trái.</p>
            <div class="field">
              <input id="sOcrFile" type="file" accept="image/*,.pdf" />
            </div>
            <div class="action-bar">
              <button type="button" id="btnRunSalesOcr" class="btn btn-secondary">Đọc OCR ĐKKD &amp; Tự điền Form</button>
            </div>
            <div id="sOcrStatus" class="hint-text" style="margin-top:8px;"></div>
          </div>

          <div class="card">
            <div class="sub-box-header">
              <h4 style="margin:0;">1C. Dán nhanh tin nhắn Zalo / Email của Sales</h4>
              <button type="button" id="btnFillRawSample" class="btn btn-secondary btn-sm">Điền mẫu tin nhắn</button>
            </div>
            <p class="hint-text">Hệ thống tự bóc tách 6 câu hỏi chuẩn Sales, kiểm tra missing fields, phân loại quy mô/ngành &amp; xuất bản Demo.</p>
            <div class="field">
              <textarea id="sRawMsg" rows="8" placeholder="Tên Công ty / Mã số thuế: ...&#10;Địa chỉ trụ sở: ...&#10;Địa chỉ xưởng sản xuất: trùng&#10;Lĩnh vực hoạt động: ...&#10;Số lượng nhân viên: ...&#10;Số lượng phòng ban: ..."></textarea>
            </div>
            <div class="action-bar">
              <button type="button" id="btnSubmitRawMsg" class="btn btn-success">AI Trích xuất Tin nhắn &amp; Lập Báo Giá</button>
            </div>
            <div id="sRawStatus" class="hint-text" style="margin-top:8px;"></div>
          </div>
        </div>
      </div>
    `;

    const basisEl = document.getElementById("sScaleBasis");
    const haCountEl = document.getElementById("sHaCount");
    const discEl = document.getElementById("sDiscount");

    function _syncOrgIntakeEvents() {
      const pSel = document.getElementById("sProviderOrg");
      const jChk = document.getElementById("sIsJointVenture");
      const jSel = document.getElementById("sPartnerOrg");
      const pkgSel = document.getElementById("sPackageSelect");
      pSel?.addEventListener("change", () => {
        _state.intakeOrgCode = String(pSel.value || "ISOCERT").trim().toUpperCase();
        _state.intakePackageCode = "ALL";
        if (_state.intakePartnerOrgCode === _state.intakeOrgCode) _state.intakePartnerOrgCode = "";
        _renderIntake(body);
      });
      jChk?.addEventListener("change", () => {
        _state.intakeIsJv = Boolean(jChk.checked);
        _renderIntake(body);
      });
      jSel?.addEventListener("change", () => {
        _state.intakePartnerOrgCode = String(jSel.value || "").trim().toUpperCase();
        _renderIntake(body);
      });
      pkgSel?.addEventListener("change", () => {
        _state.intakePackageCode = String(pkgSel.value || "ALL");
      });
    }
    _syncOrgIntakeEvents();

    function syncScaleBasisUi() {
      const isHa = basisEl.value === "FARMING_AREA_HA";
      document.getElementById("sHaGroup")?.classList.toggle("hidden", !isHa);
      document.getElementById("sEmpGroup")?.classList.toggle("hidden", isHa);
      if (isHa) updateHaTierHint();
    }

    function updateHaTierHint() {
      const ha = Number(haCountEl?.value || 0);
      const hintEl = document.getElementById("sHaTierHint");
      if (!hintEl) return;
      let tier = "Nhỏ (≤ 10 Ha)";
      if (ha > 50) tier = "Lớn (> 50 Ha)";
      else if (ha > 20) tier = "Vừa → Lớn (> 20–50 Ha)";
      else if (ha > 10) tier = "Nhỏ → Vừa (> 10–20 Ha)";
      hintEl.textContent = `${String(ha).replace(".", ",")} Ha → Phân hạng: ${tier} (bỏ qua nhân sự)`;
    }

    function updateDiscountWarning() {
      const warn = document.getElementById("sDiscountWarn");
      if (!warn || !discEl) return;
      const val = Number(discEl.value || 0);
      if (!_isAdmin() && val > maxDisc) {
        warn.textContent = `Cảnh báo RBAC: ${val}% vượt trần ${maxDisc}% — phiên sẽ chuyển PENDING_DISCOUNT_APPROVAL chờ Admin duyệt.`;
        warn.classList.remove("hidden");
      } else {
        warn.classList.add("hidden");
      }
    }

    function renderAdditionalSites() {
      const box = document.getElementById("sAdditionalSitesBox");
      if (!box) return;
      if (!_state.additionalAuditSites.length) {
        box.innerHTML = `<p class="hint-text">Chưa có địa điểm bổ sung. Nhấn "+ Thêm địa điểm" nếu có chi nhánh / kho / xưởng phụ cần đánh giá.</p>`;
      } else {
        box.innerHTML = _state.additionalAuditSites
          .map(
            (site, idx) => `
            <div class="sub-box" style="margin:6px 0;padding:8px;">
              <div class="grid-2" style="gap:6px;">
                <input type="text" class="s-extra-name" data-idx="${idx}" value="${_esc(site.name)}" placeholder="Tên địa điểm (VD: Kho Bình Dương)" />
                <div style="display:flex;gap:6px;">
                  <input type="text" class="s-extra-addr" data-idx="${idx}" value="${_esc(site.address)}" placeholder="Địa chỉ cụ thể *" style="flex:1;" />
                  <button type="button" class="btn btn-secondary btn-sm btn-rm-site" data-idx="${idx}">×</button>
                </div>
              </div>
              <div class="inline-checks" style="margin-top:6px;">
                <label class="check-label"><input type="checkbox" class="s-extra-proof" data-idx="${idx}" ${site.has_legal_proof ? "checked" : ""} /> Có pháp lý thuộc DN</label>
                <input type="text" class="s-extra-note" data-idx="${idx}" value="${_esc(site.legal_proof_note)}" placeholder="Giấy tờ pháp lý..." style="flex:1;" />
              </div>
            </div>`
          )
          .join("");
        box.querySelectorAll(".s-extra-name").forEach((el) => {
          el.oninput = () => { _state.additionalAuditSites[Number(el.dataset.idx)].name = el.value; };
        });
        box.querySelectorAll(".s-extra-addr").forEach((el) => {
          el.oninput = () => {
            _state.additionalAuditSites[Number(el.dataset.idx)].address = el.value;
            updateAuditSitesPill();
          };
        });
        box.querySelectorAll(".s-extra-proof").forEach((el) => {
          el.onchange = () => { _state.additionalAuditSites[Number(el.dataset.idx)].has_legal_proof = el.checked; };
        });
        box.querySelectorAll(".s-extra-note").forEach((el) => {
          el.oninput = () => { _state.additionalAuditSites[Number(el.dataset.idx)].legal_proof_note = el.value; };
        });
        box.querySelectorAll(".btn-rm-site").forEach((el) => {
          el.onclick = () => {
            _state.additionalAuditSites.splice(Number(el.dataset.idx), 1);
            renderAdditionalSites();
          };
        });
      }
      updateAuditSitesPill();
    }

    function updateAuditSitesPill() {
      const pill = document.getElementById("sAuditSitesPill");
      if (!pill) return;
      const hqOn = document.getElementById("sHqAuditSite")?.checked;
      const facOn = document.getElementById("sFactoryAuditSite")?.checked;
      const hqVal = (document.getElementById("sHqAddr")?.value || "").trim().toLowerCase();
      const facVal = (document.getElementById("sFactoryAddr")?.value || "").trim().toLowerCase();
      const sameMarkers = ["trùng", "trung", "trùng trụ sở", "trùng địa chỉ trụ sở", "giống trụ sở", "như trên", "nt", ""];
      const facSame = sameMarkers.includes(facVal) || (hqVal && facVal === hqVal);
      let count = 0;
      if (hqOn) count += 1;
      if (facOn && (!facSame || !hqOn)) count += 1;
      count += _state.additionalAuditSites.filter((s) => (s.address || "").trim().length > 0).length;
      if (count <= 0) {
        pill.textContent = "Cảnh báo: Chưa chọn địa điểm đánh giá nào!";
      } else if (count === 1) {
        pill.textContent = "Đang tính: 01 địa điểm đánh giá chính (chưa phát sinh phụ phí đa địa điểm).";
      } else {
        pill.textContent = `Đang tính: ${String(count).padStart(2, "0")} địa điểm đánh giá (cộng phụ phí +30% CN / +25% GS từ điểm thứ 2).`;
      }
    }

    basisEl.onchange = syncScaleBasisUi;
    haCountEl?.addEventListener("input", updateHaTierHint);
    discEl?.addEventListener("input", updateDiscountWarning);
    document.getElementById("sHqAddr")?.addEventListener("input", updateAuditSitesPill);
    document.getElementById("sHqAuditSite")?.addEventListener("change", updateAuditSitesPill);
    document.getElementById("sFactoryAddr")?.addEventListener("input", updateAuditSitesPill);
    document.getElementById("sFactoryAuditSite")?.addEventListener("change", updateAuditSitesPill);

    document.getElementById("btnAddAuditSite").onclick = () => {
      _state.additionalAuditSites.push({
        name: "",
        address: "",
        site_type: "ADDITIONAL",
        has_legal_proof: true,
        legal_proof_note: "",
        is_audit_site: true,
      });
      renderAdditionalSites();
    };
    renderAdditionalSites();

    if (_state.scanCodesResult) {
      document.getElementById("salesScanResult").innerHTML = _renderProductCodesTable(_state.scanCodesResult);
    }

    // 3 Sample Presets
    document.getElementById("btnPresetFood").onclick = () => {
      document.getElementById("sCompanyName").value = "Công ty TNHH Thực phẩm Yến Sào Khánh Hòa Demo";
      document.getElementById("sTaxCode").value = "4201688991";
      document.getElementById("sHqAddr").value = "Số 88 Trần Phú, TP. Nha Trang, Khánh Hòa";
      document.getElementById("sHqAuditSite").checked = true;
      document.getElementById("sFactoryAddr").value = "trùng";
      document.getElementById("sFactoryAuditSite").checked = true;
      document.getElementById("sFactoryLegalProof").checked = true;
      document.getElementById("sFactoryLegalNote").value = "ĐKKD kiêm địa điểm sản xuất";
      _state.additionalAuditSites = [];
      renderAdditionalSites();
      document.getElementById("sScope").value = "Sản xuất chế biến nước yến sào đóng lọ và tổ yến tinh chế xuất khẩu";
      basisEl.value = "EMPLOYEES_AND_DEPTS";
      syncScaleBasisUi();
      document.getElementById("sOfficialEmp").value = "22";
      document.getElementById("sContractEmp").value = "8";
      document.getElementById("sDeptCount").value = "4";
      document.getElementById("sDeptDetails").value = "Ban Giám đốc, Kinh doanh, QA/QC, Xưởng tiệt trùng đóng lọ";
      document.getElementById("sStandards").value = "ISO 22000:2018, HACCP (TCVN 5603:2023)";
      document.getElementById("sTccsCount").value = "2";
      document.getElementById("sIafMark").checked = true;
      document.getElementById("sNeedLayout").checked = true;
      document.getElementById("sLayoutCount").value = "1";
    };

    document.getElementById("btnPresetAgri").onclick = () => {
      document.getElementById("sCompanyName").value = "Hợp tác xã Nông nghiệp Hữu cơ & VietGAP Cao Nguyên Xanh";
      document.getElementById("sTaxCode").value = "5801223344";
      document.getElementById("sHqAddr").value = "Xã Đạ Sar, Huyện Lạc Dương, Tỉnh Lâm Đồng";
      document.getElementById("sHqAuditSite").checked = true;
      document.getElementById("sFactoryAddr").value = "trùng";
      document.getElementById("sFactoryAuditSite").checked = true;
      document.getElementById("sFactoryLegalProof").checked = true;
      document.getElementById("sFactoryLegalNote").value = "GCN QSDĐ vùng trồng 25 Ha & ĐKKD HTX";
      _state.additionalAuditSites = [];
      renderAdditionalSites();
      document.getElementById("sScope").value = "Trồng trọt rau củ quả sạch theo VietGAP và Nông nghiệp Hữu cơ TCVN 11401 (vùng trồng 25 ha)";
      basisEl.value = "FARMING_AREA_HA";
      syncScaleBasisUi();
      document.getElementById("sHaCount").value = "25";
      updateHaTierHint();
      document.getElementById("sDeptDetails").value = "Ban quản trị HTX, Tổ kỹ thuật canh tác và Khu sơ chế đóng gói";
      document.getElementById("sStandards").value = "VietGAP (TCVN 11892-1:2026), Nông nghiệp Hữu cơ (TCVN 11041 / TCVN 11401)";
      document.getElementById("sOcopCount").value = "1";
      document.getElementById("sIafMark").checked = false;
      document.getElementById("sNeedLayout").checked = false;
    };

    document.getElementById("btnPresetMech").onclick = () => {
      document.getElementById("sCompanyName").value = "Công ty Cổ phần Cơ khí Chính xác & Phần mềm Công nghiệp Việt";
      document.getElementById("sTaxCode").value = "0309887766";
      document.getElementById("sHqAddr").value = "Quận 1, TP. Hồ Chí Minh";
      document.getElementById("sHqAuditSite").checked = true;
      document.getElementById("sFactoryAddr").value = "KCN VSIP 2, TP. Thủ Dầu Một, Bình Dương";
      document.getElementById("sFactoryAuditSite").checked = true;
      document.getElementById("sFactoryLegalProof").checked = true;
      document.getElementById("sFactoryLegalNote").value = "GCN ĐKĐĐKD Bình Dương & HĐ thuê đất KCN";
      _state.additionalAuditSites = [
        {
          name: "Trung tâm Phần mềm & Data",
          address: "Khu Công nghệ cao, TP. Thủ Đức, TP.HCM",
          site_type: "ADDITIONAL",
          has_legal_proof: true,
          legal_proof_note: "HĐ thuê văn phòng & GCN ĐK chi nhánh",
          is_audit_site: true,
        },
      ];
      renderAdditionalSites();
      document.getElementById("sScope").value = "Gia công cơ khí chính xác, kết cấu thép và phát triển phần mềm điều khiển công nghiệp";
      basisEl.value = "EMPLOYEES_AND_DEPTS";
      syncScaleBasisUi();
      document.getElementById("sOfficialEmp").value = "110";
      document.getElementById("sContractEmp").value = "30";
      document.getElementById("sDeptCount").value = "8";
      document.getElementById("sDeptDetails").value = "Ban Giám đốc, IT & Data Center, QA/QC riêng, HSE nhà máy riêng, Gia công CNC, R&D";
      document.getElementById("sStandards").value = "ISO 9001:2015, ISO 14001:2015, ISO/IEC 27001:2022";
      document.getElementById("sIafMark").checked = true;
      document.getElementById("sNeedLayout").checked = true;
      document.getElementById("sLayoutCount").value = "2";
    };

    // OCR ĐKKD upload
    document.getElementById("btnRunSalesOcr").onclick = async () => {
      const inp = document.getElementById("sOcrFile");
      const st = document.getElementById("sOcrStatus");
      const file = inp?.files?.[0];
      if (!file) {
        st.textContent = "Vui lòng chọn tệp ảnh (JPG/PNG) hoặc PDF Giấy ĐKKD trước.";
        return;
      }
      st.textContent = "Đang đọc OCR ĐKKD bằng AI Vision...";
      _connectOwnerLiveSalesTopology();
      try {
        const fd = new FormData();
        fd.append("file", file);
        const res = await window.api("/api/v1/sales/intake/ocr", { method: "POST", body: fd });
        const ex = res.extracted || res.result || res;
        if (ex.company_name) document.getElementById("sCompanyName").value = ex.company_name;
        if (ex.tax_code) document.getElementById("sTaxCode").value = ex.tax_code;
        if (ex.headquarters_address) document.getElementById("sHqAddr").value = ex.headquarters_address;
        if (ex.business_scope) document.getElementById("sScope").value = ex.business_scope;
        _state.ocrSourceFile = res.filename || file.name || "";
        updateAuditSitesPill();
        st.textContent = `Đã trích xuất OCR từ "${_state.ocrSourceFile}" và tự điền vào Form.${ex.confidence_note ? " (" + ex.confidence_note + ")" : ""}`;
      } catch (err) {
        st.textContent = `Lỗi OCR: ${err.message}`;
      }
    };

    // Raw message parser
    document.getElementById("btnFillRawSample").onclick = () => {
      document.getElementById("sRawMsg").value =
        "Tên Công ty / Mã số thuế: Hợp tác xã Chè Đặc sản Tân Cương Xanh - 4601589234\n" +
        "Địa chỉ trụ sở: Xóm Hồng Thái 2, Xã Tân Cương, TP. Thái Nguyên, Tỉnh Thái Nguyên\n" +
        "Địa chỉ xưởng sản xuất: trùng\n" +
        "Lĩnh vực hoạt động: Kinh doanh, sản xuất và đóng gói Chè xanh, và chè sen\n" +
        "Số lượng nhân viên: 18 nhân sự chính thức và 14 nhân lực thuê thời vụ\n" +
        "Số lượng phòng ban: 3 (văn phòng kinh doanh, kế toán - hành chính và xưởng sản xuất đóng gói)";
    };

    document.getElementById("btnSubmitRawMsg").onclick = async () => {
      const raw = document.getElementById("sRawMsg").value.trim();
      const st = document.getElementById("sRawStatus");
      if (!raw) {
        st.textContent = "Vui lòng dán nội dung tin nhắn của Sales/Khách hàng trước.";
        return;
      }
      st.textContent = "Đang trích xuất tin nhắn & chạy 8 Agent Sales...";
      _connectOwnerLiveSalesTopology();
      try {
        const payload = {
          raw_sales_message: raw,
          include_iaf_mark: document.getElementById("sIafMark").checked,
          include_layout_consulting: document.getElementById("sNeedLayout").checked,
          layout_facility_count: Math.max(1, Number(document.getElementById("sLayoutCount").value || 1)),
          display_currency: document.getElementById("sCurrency").value || "VND",
          currency_mode: document.getElementById("sCurrency").value || "VND",
          selected_option: document.getElementById("sOption").value || "COMPARE_BOTH",
          discount_pct: Number(document.getElementById("sDiscount").value || 0),
        };
        const res = await window.api("/api/v1/sales/intake", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload),
        });
        _setSession(res.session || res);
        await loadSalesData();
        _state.subTab = "demo";
        _renderShell();
      } catch (err) {
        st.textContent = `Lỗi trích xuất tin nhắn: ${err.message}`;
      }
    };

    // Live HS / VSIC / IAF scan
    document.getElementById("btnSalesScanCodes").onclick = async () => {
      const scope = document.getElementById("sScope").value.trim();
      const box = document.getElementById("salesScanResult");
      if (!scope) {
        box.innerHTML = `<p class="hint-text">Vui lòng nhập mô tả ngành nghề / sản phẩm trước khi quét.</p>`;
        return;
      }
      box.innerHTML = `<p class="hint-text">Đang quét mã HS FTS5 / VSIC / IAF-EA...</p>`;
      _connectOwnerLiveSalesTopology();
      try {
        const res = await window.api("/api/v1/sales/scan-codes", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ business_description: scope }),
        });
        _state.scanCodesResult = res.result || res;
        box.innerHTML = _renderProductCodesTable(_state.scanCodesResult);
      } catch (err) {
        box.innerHTML = `<p class="hint-text" style="color:#f87171;">Lỗi quét mã: ${_esc(err.message)}</p>`;
      }
    };

    // Main Intake Submit
    document.getElementById("salesIntakeForm").onsubmit = async (e) => {
      e.preventDefault();
      const st = document.getElementById("salesIntakeStatus");
      st.textContent = "Đang chạy 8 Agent Sales (Intake → Classifier → HS → Roadmap → Quotation → Deck → QA Critic)...";
      _connectOwnerLiveSalesTopology();
      try {
        const isHa = basisEl.value === "FARMING_AREA_HA";
        const stds = document
          .getElementById("sStandards")
          .value.split(",")
          .map((x) => x.trim())
          .filter(Boolean);
        const extraSites = _state.additionalAuditSites.filter((s) => (s.address || "").trim().length > 0);
        const ocrFile = document.getElementById("sOcrFile")?.files?.[0];
        const currencyMode = document.getElementById("sCurrency").value || "VND";
        const offEmp = Number(document.getElementById("sOfficialEmp").value || 0);
        const conEmp = Number(document.getElementById("sContractEmp").value || 0);
        const estEmp = Math.max(1, offEmp + conEmp);

        let res;
        const pOrgCode = String(document.getElementById("sProviderOrg")?.value || _state.intakeOrgCode || "ISOCERT").trim().toUpperCase();
        const pOrgName = _getOrgEntry(pOrgCode).org_name || pOrgCode;
        const isJv = Boolean(document.getElementById("sIsJointVenture")?.checked);
        const jOrgCode = isJv ? String(document.getElementById("sPartnerOrg")?.value || "").trim().toUpperCase() : "";
        const jOrgName = jOrgCode ? (_getOrgEntry(jOrgCode).org_name || jOrgCode) : "";
        const pkgSelVal = String(document.getElementById("sPackageSelect")?.value || "ALL");
        const selPkgs = pkgSelVal && pkgSelVal !== "ALL" ? [pkgSelVal] : [];
        if (ocrFile) {
          const fd = new FormData();
          fd.append("provider_org_code", pOrgCode);
          fd.append("provider_org_name", pOrgName);
          fd.append("is_joint_venture", isJv && jOrgCode ? "true" : "false");
          fd.append("partner_org_code", jOrgCode);
          fd.append("partner_org_name", jOrgName);
          fd.append("selected_package_codes", JSON.stringify(selPkgs));
          fd.append("company_name", document.getElementById("sCompanyName").value.trim());
          fd.append("tax_code", document.getElementById("sTaxCode").value.trim());
          fd.append("headquarters_address", document.getElementById("sHqAddr").value.trim());
          fd.append("hq_is_audit_site", document.getElementById("sHqAuditSite").checked ? "true" : "false");
          fd.append("factory_address", document.getElementById("sFactoryAddr").value.trim() || "trùng");
          fd.append("factory_is_audit_site", document.getElementById("sFactoryAuditSite").checked ? "true" : "false");
          fd.append("factory_has_legal_proof", document.getElementById("sFactoryLegalProof").checked ? "true" : "false");
          fd.append("factory_legal_proof_note", document.getElementById("sFactoryLegalNote").value.trim());
          fd.append("additional_audit_sites", JSON.stringify(extraSites));
          fd.append("business_scope", document.getElementById("sScope").value.trim());
          fd.append("official_employees", String(offEmp));
          fd.append("contract_employees", String(conEmp));
          fd.append("employee_count", String(estEmp));
          fd.append("department_count", document.getElementById("sDeptCount").value || "3");
          fd.append("department_details", document.getElementById("sDeptDetails").value.trim());
          if (isHa) fd.append("farming_area_ha", document.getElementById("sHaCount").value || "10");
          fd.append("requested_standards", JSON.stringify(stds));
          fd.append("selected_option", document.getElementById("sOption").value || "COMPARE_BOTH");
          fd.append("currency_mode", currencyMode);
          fd.append("display_currency", currencyMode);
          fd.append("discount_pct", document.getElementById("sDiscount").value || "0");
          fd.append("awareness_cert_trainees", document.getElementById("sAwarenessTrainees").value || "0");
          fd.append("internal_audit_cert_trainees", document.getElementById("sInternalAuditTrainees").value || "0");
          fd.append("tccs_product_count", document.getElementById("sTccsCount").value || "0");
          fd.append("conformity_product_groups", document.getElementById("sConfGroups").value || "0");
          fd.append("ocop_product_count", document.getElementById("sOcopCount").value || "0");
          fd.append("include_iaf_mark", document.getElementById("sIafMark").checked ? "true" : "false");
          fd.append("include_layout_consulting", document.getElementById("sNeedLayout").checked ? "true" : "false");
          fd.append("layout_facility_count", document.getElementById("sLayoutCount").value || "1");
          fd.append("ocr_source_file", _state.ocrSourceFile || ocrFile.name);
          fd.append("dkkd_file", ocrFile);
          res = await window.api("/api/v1/sales/intake", { method: "POST", body: fd });
        } else {
          const bodyObj = {
            company_name: document.getElementById("sCompanyName").value.trim(),
            tax_code: document.getElementById("sTaxCode").value.trim(),
            headquarters_address: document.getElementById("sHqAddr").value.trim(),
            hq_is_audit_site: document.getElementById("sHqAuditSite").checked,
            factory_address: document.getElementById("sFactoryAddr").value.trim() || "trùng",
            factory_is_audit_site: document.getElementById("sFactoryAuditSite").checked,
            factory_has_legal_proof: document.getElementById("sFactoryLegalProof").checked,
            factory_legal_proof_note: document.getElementById("sFactoryLegalNote").value.trim(),
            additional_audit_sites: extraSites,
            business_scope: document.getElementById("sScope").value.trim(),
            official_employees: offEmp,
            contract_employees: conEmp,
            estimated_total_employees: estEmp,
            department_count: Number(document.getElementById("sDeptCount").value || 3),
            department_details: document.getElementById("sDeptDetails").value.trim(),
            farming_area_ha: isHa ? Number(document.getElementById("sHaCount").value || 10) : null,
            requested_standards: stds,
            selected_option: document.getElementById("sOption").value || "COMPARE_BOTH",
            currency_mode: currencyMode,
            display_currency: currencyMode,
            discount_pct: Number(document.getElementById("sDiscount").value || 0),
            awareness_cert_trainees: Number(document.getElementById("sAwarenessTrainees").value || 0),
            internal_audit_cert_trainees: Number(document.getElementById("sInternalAuditTrainees").value || 0),
            tccs_product_count: Number(document.getElementById("sTccsCount").value || 0),
            conformity_product_groups: Number(document.getElementById("sConfGroups").value || 0),
            ocop_product_count: Number(document.getElementById("sOcopCount").value || 0),
            include_iaf_mark: document.getElementById("sIafMark").checked,
            include_layout_consulting: document.getElementById("sNeedLayout").checked,
            layout_facility_count: Math.max(1, Number(document.getElementById("sLayoutCount").value || 1)),
            ocr_source_file: _state.ocrSourceFile || "",
            provider_org_code: pOrgCode,
            provider_org_name: pOrgName,
            is_joint_venture: Boolean(isJv && jOrgCode),
            partner_org_code: jOrgCode,
            partner_org_name: jOrgName,
            selected_package_codes: selPkgs,
          };
          res = await window.api("/api/v1/sales/intake", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(bodyObj),
          });
        }
        _setSession(res.session || res);
        await loadSalesData();
        _state.subTab = "demo";
        _renderShell();
      } catch (err) {
        st.textContent = `Lỗi lập báo giá: ${err.message}`;
      }
    };
  }

  // =========================================================================
  // SUB-TAB 2: WORKSPACE, COPILOT SSE CHAT, REVISIONS, BLOB IFRAME PREVIEW & EXPORT
  // =========================================================================
  const _EXPORT_LABELS = {
    methodology_md: "Phương pháp luận (.md)",
    methodology_html: "Phương pháp luận (.html)",
    methodology_docx: "Phương pháp luận (.docx)",
    quotation_md: "Báo giá (.md)",
    quotation_html: "Báo giá (.html)",
    quotation_docx: "Báo giá (.docx)",
    presentation_html: "Slide Web (.html)",
    presentation_pptx: "Slide PPTX (.pptx)",
    ROADMAP_FLOW: "Biểu đồ Lộ trình (.svg)",
    MANDAYS_INDEPENDENCE: "Biểu đồ Mandays (.svg)",
    GANTT_36M: "Biểu đồ Gantt 36T (.svg)",
  };

  async function _loadPreviewIntoIframe(sessionId, docType) {
    const frame = document.getElementById("salesPreviewFrame");
    const statusEl = document.getElementById("salesPreviewStatus");
    if (!frame) return;
    _state.previewDocType = docType;
    _state._loadingPreview = true;
    if (statusEl) statusEl.textContent = `Đang tải bản xem trước (${docType})...`;

    try {
      const path = `/api/v1/sales/sessions/${encodeURIComponent(sessionId)}/preview/${encodeURIComponent(docType)}`;
      const headers = new Headers();
      if (typeof window.applyAuthHeaders === "function") window.applyAuthHeaders(headers);
      let res = await fetch(window.apiUrl(path), { method: "GET", headers });
      if (res.status === 401 && typeof window.openLoginModal === "function") {
        const ok = await window.openLoginModal("Phiên đăng nhập hết hạn, vui lòng đăng nhập lại.");
        if (ok) {
          const retryHdrs = new Headers();
          if (typeof window.applyAuthHeaders === "function") window.applyAuthHeaders(retryHdrs);
          res = await fetch(window.apiUrl(path), { method: "GET", headers: retryHdrs });
        }
      }
      if (!res.ok) {
        let detail = `HTTP ${res.status}`;
        try {
          const errJson = await res.json();
          detail = errJson.detail || detail;
        } catch (_) {}
        throw new Error(detail);
      }
      const htmlBlob = await res.blob();
      const typedBlob = new Blob([htmlBlob], { type: "text/html; charset=utf-8" });
      _revokePreviewBlobUrl();
      const blobUrl = URL.createObjectURL(typedBlob);
      _state.previewBlobUrl = blobUrl;
      frame.src = blobUrl;
      if (statusEl) statusEl.textContent = `Đang hiển thị preview: ${docType}`;
    } catch (err) {
      if (statusEl) statusEl.textContent = `Lỗi tải preview: ${err.message}`;
    } finally {
      _state._loadingPreview = false;
    }
  }

  function _renderDemo(body) {
    const sessOptions = (_state.sessions || [])
      .map(
        (row) =>
          `<option value="${_esc(row.session_id)}" ${_state.activeSession?.session_id === row.session_id ? "selected" : ""}>${_esc(row.session_id)} — ${_esc(row.company_name)} (${_esc(row.lifecycle_status)})</option>`
      )
      .join("");

    const s = _state.activeSession;
    if (!s) {
      body.innerHTML = `
        <div class="card">
          <div class="sub-box-header">
            <h4 style="margin:0;">Chọn phiên Sales để mở Workspace</h4>
            ${sessOptions ? `<select id="wsSessionSelect" class="studio-select">${sessOptions}</select>` : ""}
          </div>
          <p class="hint-text">Chưa có phiên Sales nào đang mở. Hãy tạo mới ở mục <strong>1. Nhập liệu &amp; OCR ĐKKD</strong> hoặc chọn từ danh sách trên / <strong>3. CRM, Hợp đồng &amp; M1–M10</strong>.</p>
        </div>
      `;
      document.getElementById("wsSessionSelect")?.addEventListener("change", async (e) => {
        if (e.target.value) await _openSessionById(e.target.value, "demo");
      });
      return;
    }

    const prof = s.customer_profile || {};
    const ana = s.analysis || {};
    const scale = ana.scale || {};
    const q = s.quotation || {};
    const t1 = q.option_1_totals || {};
    const t2 = q.option_2_totals || {};
    const pCfg = s.pricing_config || {};
    const pc = s.product_codes || {};
    const qa = s.qa_critic || null;
    const qc = s.qc_report || null;
    const files = s.exported_files || {};
    const revisions = Array.isArray(s.revisions) ? s.revisions : [];
    const chatHistory = Array.isArray(s.chat_history) ? s.chat_history : [];
    const missingFields = Array.isArray(prof.missing_fields) ? prof.missing_fields : [];
    const followUps = Array.isArray(prof.follow_up_questions_for_sales) ? prof.follow_up_questions_for_sales : [];
    const canExport = _perm("can_export_sales_files", true);
    const canHandoff = _perm("can_handoff_to_delivery", true);
    const isPendingDiscount = String(s.lifecycle_status || "").toUpperCase() === "PENDING_DISCOUNT_APPROVAL";

    const fxRate = Number(q.exchange_rate_sell || _state.vcbRate?.sell || 25940);
    const qCurrency = q.currency_mode || pCfg.currency_mode || "VND";
    const moneyMode = qCurrency === "VND" ? "BOTH" : qCurrency;

    const orderedExportKeys = Object.keys(_EXPORT_LABELS).filter((k) => files[k]);
    const extraExportKeys = Object.keys(files).filter((k) => !_EXPORT_LABELS[k] && !["md", "html", "docx", "pptx"].includes(k));
    const allDownloadKeys = [...orderedExportKeys, ...extraExportKeys];
    const fileButtons = canExport
      ? allDownloadKeys
          .map(
            (k) =>
              `<button type="button" class="btn btn-secondary btn-sm btn-sales-dl" data-fkey="${_esc(k)}">${_esc(_EXPORT_LABELS[k] || k)}</button>`
          )
          .join(" ")
      : `<span class="hint-text">Tài khoản không có quyền xuất/tải tệp Sales.</span>`;

    const missingHtml =
      missingFields.length || followUps.length || prof.factory_legal_proof_warning
        ? `<div class="sub-box" style="border-color:#f59e0b;">
            <div class="sub-box-title">Checklist thông tin thiếu &amp; Câu hỏi bổ sung cho Sales (${missingFields.length} mục)</div>
            ${missingFields.length ? `<div><strong>Trường còn thiếu:</strong> ${missingFields.map((m) => `<code>${_esc(m)}</code>`).join(" ")}</div>` : ""}
            ${prof.factory_legal_proof_warning ? `<div class="hint-text" style="color:#f59e0b;margin-top:4px;">${_esc(prof.factory_legal_proof_warning)}</div>` : ""}
            ${followUps.length ? `<ul class="clean-list">${followUps.map((f) => `<li>${_esc(f)}</li>`).join("")}</ul>` : ""}
          </div>`
        : `<div class="summary-banner" style="margin-top:8px;"><strong>Checklist đầu vào:</strong> Đầy đủ 06 nhóm thông tin khách hàng.</div>`;

    const testingBanner = ana.requires_product_testing
      ? `<div class="sub-box" style="border-color:#ef4444;margin-top:8px;"><strong>Cảnh báo Thử nghiệm Sản phẩm:</strong> ${_esc(ana.testing_alert_vi || "Ngành thực phẩm/nông sản bắt buộc thử nghiệm mẫu tại phòng lab độc lập ISO/IEC 17025.")}</div>`
      : "";

    const revRows = revisions
      .slice()
      .reverse()
      .map(
        (rv) => `<tr>
          <td><input type="radio" name="salesAgreeRev" value="${Number(rv.version_no)}" ${Number(_state.selectedRevisionNo) === Number(rv.version_no) ? "checked" : ""} /> <strong>v${Number(rv.version_no)}</strong></td>
          <td>${_esc(rv.change_summary)}<div class="hint-text">${_esc(rv.changed_by)} • ${_esc(rv.selected_option)} • CK ${Number(rv.pricing_config?.discount_pct || 0)}%</div></td>
          <td>${rv.is_agreed_final ? `<span class="pill pill-ok">Bản chốt</span>` : `<span class="pill pill-muted-dark">Bản nháp</span>`}</td>
        </tr>`
      )
      .join("");

    const chatHtml = chatHistory.length
      ? chatHistory
          .map((m) => {
            const isUser = m.role === "sales";
            const changes = Array.isArray(m.applied_changes) && m.applied_changes.length
              ? `<div class="hint-text" style="margin-top:4px;"><strong>Thay đổi:</strong> ${m.applied_changes.map((c) => `<span class="pill pill-info">${_esc(c)}</span>`).join(" ")}</div>`
              : "";
            const mems = Array.isArray(m.extracted_memories) && m.extracted_memories.length
              ? `<div class="hint-text" style="margin-top:4px;"><strong>Ký ức đã lưu:</strong> ${m.extracted_memories.map((c) => `<span class="pill pill-ok">${_esc(c)}</span>`).join(" ")}</div>`
              : "";
            return `<div class="msg-row ${isUser ? "user" : "assistant"}">
              <div class="msg-meta">${isUser ? "Sales" : "Sales Copilot AI"}</div>
              <div class="msg-bubble">${_esc(m.content || "")}${changes}${mems}</div>
            </div>`;
          })
          .join("")
      : `<div class="hint-text">Bản Demo v1 cho <strong>${_esc(prof.company_name || "")}</strong> đã sẵn sàng. Dùng các chip gợi ý hoặc gõ lệnh tinh chỉnh bên dưới.</div>`;

    const qcBadge = qc
      ? `<span class="pill ${qc.all_passed ? "pill-ok" : "pill-warn"}">PDCA QC: ${qc.passed_count}/${qc.total_count} tiêu chí TCVN 6909</span>`
      : "";
    const qaBadge = qa
      ? `<span class="pill ${qa.passed ? "pill-ok" : "pill-warn"}">QA Critic (${qa.attempts} vòng, ${qa.checked_invariants || 7} bất biến): ${qa.passed ? "PASS" : "Cần rà soát"}</span>`
      : "";

    body.innerHTML = `
      <div class="card" style="margin-bottom:12px;">
        <div class="sub-box-header" style="flex-wrap:wrap;">
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            <label for="wsSessionSelect" class="label-small" style="margin:0;">Phiên đang mở:</label>
            <select id="wsSessionSelect" class="studio-select">${sessOptions || `<option value="${_esc(s.session_id)}">${_esc(s.session_id)}</option>`}</select>
            <span class="pill ${_stagePillClass(s.lifecycle_status)}">${_esc(s.lifecycle_status)}</span>
            ${s.agreed_revision ? `<span class="pill pill-ok">Đã chốt v${Number(s.agreed_revision)}</span>` : ""}
            ${qaBadge}
            ${qcBadge}
          </div>
          <div class="inline-checks" style="gap:6px;">
            ${canExport ? `<button type="button" id="btnSalesFinalize" class="btn btn-primary btn-sm" ${isPendingDiscount ? "disabled" : ""}>Chốt &amp; Xuất 8+ Tệp (QC 8/8)</button>` : ""}
            <button type="button" id="btnSalesAgreeFinal" class="btn btn-success btn-sm" ${isPendingDiscount ? "disabled" : ""}>Agree Final (Chốt bản v${Number(_state.selectedRevisionNo || 1)})</button>
            ${canHandoff ? `<button type="button" id="btnSalesHandoffNow" class="btn btn-secondary btn-sm" ${["AGREED_FINAL", "CONTRACTED"].includes(s.lifecycle_status) ? "" : "disabled"}>Handoff to Delivery (HITL #1)</button>` : ""}
          </div>
        </div>

        ${isPendingDiscount ? `<div class="sub-box" style="border-color:#f59e0b;margin-top:8px;"><strong>Đang chờ Admin duyệt chiết khấu (${Number(pCfg.discount_pct || 0)}%):</strong> Các thao tác Finalize / Agree Final / Hợp đồng / Dự án tạm khóa cho đến khi Admin duyệt ở Tab 4.</div>` : ""}

        <div class="grid-2" style="gap:10px;margin-top:10px;">
          <div class="summary-banner">
            <strong>${_esc(prof.company_name || "")}</strong> ${prof.tax_code ? `• MST: <code>${_esc(prof.tax_code)}</code>` : ""}<br/>
            <strong>Đơn vị:</strong> <code>${_esc(q.provider_org_code || pCfg.provider_org_code || "ISOCERT")}</code>${q.is_joint_venture && q.partner_org_code ? ` <span class="pill pill-ok">Liên danh: ${_esc(q.partner_org_code)}</span>` : ""} ${_actBadgesHtml(q.enabled_activities)}<br/>
            <strong>Quy mô:</strong> ${_esc(scale.scale_label_vi || scale.scale_tier || "")} (${_esc(scale.scale_basis || "")}) • <strong>Ngành:</strong> <code>${_esc(ana.primary_group_key || "")}</code><br/>
            <strong>Tiêu chuẩn:</strong> ${_esc((ana.recommended_standards || []).join(", "))}<br/>
            <strong>Địa điểm (${Number(prof.audit_sites_count || 1)}):</strong> ${_esc((prof.audit_sites_summary || []).join(" | ") || prof.headquarters_address || "—")}
          </div>
          <div class="grid-2" style="gap:8px;">
            ${(Array.isArray(q.dynamic_options) && q.dynamic_options.length
              ? q.dynamic_options.map((opt) => {
                  const tot = opt.totals || {};
                  const hasCertAct = Array.isArray(q.enabled_activities) ? q.enabled_activities.includes("CERTIFICATION") : true;
                  return `<div class="summary-banner">
                    <strong>${_esc(tot.option_name || opt.label_vi || opt.package_code)}${Number(tot.total_mandays || 0) > 0 ? ` (${Number(tot.total_mandays)} MD)` : ""}:</strong><br/>
                    <strong>${_esc(_fmtMoneyByMode(tot.grand_total_vnd, moneyMode, fxRate))}</strong><br/>
                    <span class="hint-text">CK: ${Number(tot.discount_pct || 0)}%${hasCertAct ? ` • IAF: ${_esc(_fmtVnd(tot.iaf_mark_vnd || 0))} • GS/năm: ${_esc(_fmtVnd(tot.annual_surveillance_vnd || 0))}` : " • Không gồm Chứng nhận/IAF"}</span>
                  </div>`;
                }).join("")
              : `<div class="summary-banner">
                  <strong>${_esc(t1.option_name || "PA1 — Chuyên sâu")} (${Number(t1.total_mandays || 0)} MD):</strong><br/>
                  <strong>${_esc(_fmtMoneyByMode(t1.grand_total_vnd, moneyMode, fxRate))}</strong><br/>
                  <span class="hint-text">CK: ${Number(t1.discount_pct || 0)}% • IAF: ${_esc(_fmtVnd(t1.iaf_mark_vnd || 0))} • GS/năm: ${_esc(_fmtVnd(t1.annual_surveillance_vnd || 0))}</span>
                </div>
                <div class="summary-banner">
                  <strong>${_esc(t2.option_name || "PA2 — Tiêu chuẩn")}:</strong><br/>
                  <strong>${_esc(_fmtMoneyByMode(t2.grand_total_vnd, moneyMode, fxRate))}</strong><br/>
                  <span class="hint-text">CK: ${Number(t2.discount_pct || 0)}% • Chuẩn hóa HT: ${_esc(_fmtVnd(t2.system_standardization_vnd || 0))} • GS/năm: ${_esc(_fmtVnd(t2.annual_surveillance_vnd || 0))}</span>
                </div>`)}
          </div>
        </div>

        ${testingBanner}
        ${missingHtml}

        ${pc.items && pc.items.length ? `<details class="gov-details" style="margin-top:8px;"><summary>Mã HS Code / VSIC / IAF-EA đã quét (${pc.items.length} dòng)</summary><div style="margin-top:8px;">${_renderProductCodesTable(pc)}</div></details>` : ""}

        <div style="margin-top:10px;">
          <strong>Tệp thành phẩm (TCVN 6909:2001):</strong>
          <div class="inline-checks" style="gap:6px;margin-top:6px;">${fileButtons || `<span class="hint-text">Chưa xuất — nhấn "Chốt &amp; Xuất 8+ Tệp".</span>`}</div>
        </div>
        <div id="salesDemoStatus" class="hint-text" style="margin-top:6px;"></div>
      </div>

      <div class="grid-2" style="align-items:start;">
        <div>
          <div class="card" style="margin-bottom:12px;">
            <div class="sub-box-header">
              <h4 style="margin:0;">Copilot AI Tinh chỉnh Báo giá &amp; Phương pháp luận (SSE)</h4>
              <div class="inline-checks" style="gap:6px;">
                <select id="salesLlmProviderSelect" class="studio-select" style="padding:3px 6px;font-size:12px;" title="Chọn mô hình AI cho Sales Copilot (mặc định ưu tiên ChatGPT -> Gemini -> Ollama)">
                  <option value="auto">Tự động (ChatGPT → Gemini)</option>
                  <option value="openai">ChatGPT (OpenAI)</option>
                  <option value="gemini">Gemini</option>
                  <option value="ollama">Ollama Local</option>
                </select>
                <span class="pill pill-info" id="salesActiveLlmPill">${_esc(s.llm_provider_used || "auto")}</span>
              </div>
            </div>
            <div class="chip-row" style="margin-bottom:8px;">
              <button type="button" class="chip s-chip" data-prompt="Đổi sang Phương án 1 Chuyên sâu và áp dụng Combo Chuyên sâu">Chọn PA1</button>
              <button type="button" class="chip s-chip" data-prompt="Khách hàng có lấy dấu IAF cho các hệ thống thuộc phạm vi công nhận">Thêm dấu IAF</button>
              <button type="button" class="chip s-chip" data-prompt="Khách hàng không lấy dấu IAF, bỏ dấu IAF khỏi báo giá">Bỏ dấu IAF</button>
              <button type="button" class="chip s-chip" data-prompt="Chuyển báo giá sang song ngữ VND và USD theo tỷ giá Vietcombank">Chuyển tiền tệ BOTH</button>
              <button type="button" class="chip s-chip" data-prompt="Bán kèm gói tư vấn hướng dẫn bố trí Layout 2 cơ sở theo tiêu chuẩn">Tư vấn Layout 2 cơ sở</button>
              <button type="button" class="chip s-chip" data-prompt="Thêm 5 sản phẩm xây dựng Tiêu chuẩn Cơ sở TCCS">Thêm 5 sản phẩm TCCS</button>
              <button type="button" class="chip s-chip" data-prompt="Cấp chứng chỉ nhận thức chung cho 25 người và đánh giá nội bộ cho 10 người">CC Nhận thức 25 &amp; ĐGNB 10</button>
            </div>
            <div id="salesCopilotHistory" class="sub-box" style="max-height:300px;overflow-y:auto;display:flex;flex-direction:column;gap:8px;">
              ${chatHtml}
            </div>
            <div id="salesSseStatus" class="hint-text" style="min-height:18px;"></div>
            <div class="inline-checks" style="gap:8px;margin-top:6px;">
              <input id="salesRefineInput" type="text" style="flex:1;" placeholder="VD: Giảm phí chứng nhận xuống 15 triệu, tổng 45 triệu, viết lại tóm tắt ngắn gọn, bổ sung Layout 2 xưởng..." />
              <button type="button" id="btnSalesRefineSend" class="btn btn-primary btn-sm">Gửi Copilot</button>
            </div>
          </div>

          <div class="card">
            <h4 style="margin:0 0 8px;">Lịch sử Phiên bản (Revisions)</h4>
            <div class="table-scroll data-table-scroll" style="max-height:240px;">
              <table class="data-table">
                <thead><tr><th>Phiên bản</th><th>Thay đổi</th><th>Trạng thái</th></tr></thead>
                <tbody>${revRows || `<tr><td colspan="3" class="hint-text">Chưa có revision.</td></tr>`}</tbody>
              </table>
            </div>
          </div>
        </div>

        <div class="card">
          <div class="sub-box-header" style="flex-wrap:wrap;">
            <h4 style="margin:0;">Xem trước Tài liệu (Blob Auth Preview)</h4>
            <div class="inline-checks" style="gap:6px;">
              <button type="button" class="btn btn-sm ${_state.previewDocType === "methodology" ? "btn-primary" : "btn-secondary"} btn-prev-doc" data-doc="methodology">Phương pháp luận</button>
              <button type="button" class="btn btn-sm ${_state.previewDocType === "quotation" ? "btn-primary" : "btn-secondary"} btn-prev-doc" data-doc="quotation">Báo giá</button>
              <button type="button" class="btn btn-sm ${_state.previewDocType === "slides" ? "btn-primary" : "btn-secondary"} btn-prev-doc" data-doc="slides">Slide 12 trang</button>
            </div>
          </div>
          <div id="salesPreviewStatus" class="hint-text" style="margin-bottom:6px;">Đang chuẩn bị bản xem trước...</div>
          <iframe id="salesPreviewFrame" title="Sales Document Preview" style="width:100%;height:560px;border:1px solid var(--border);border-radius:8px;background:#fff;"></iframe>
        </div>
      </div>
    `;

    document.getElementById("wsSessionSelect")?.addEventListener("change", async (e) => {
      if (e.target.value) await _openSessionById(e.target.value, "demo");
    });

    body.querySelectorAll('input[name="salesAgreeRev"]').forEach((r) => {
      r.onchange = () => {
        _state.selectedRevisionNo = Number(r.value);
        const btn = document.getElementById("btnSalesAgreeFinal");
        if (btn) btn.textContent = `Agree Final (Chốt bản v${_state.selectedRevisionNo})`;
      };
    });

    body.querySelectorAll(".btn-sales-dl").forEach((btn) => {
      btn.onclick = () =>
        window.downloadProtectedFile(
          `/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/files/${encodeURIComponent(btn.dataset.fkey)}`,
          btn.dataset.fkey,
          btn
        );
    });

    body.querySelectorAll(".btn-prev-doc").forEach((btn) => {
      btn.onclick = () => {
        body.querySelectorAll(".btn-prev-doc").forEach((b) => {
          b.classList.toggle("btn-primary", b === btn);
          b.classList.toggle("btn-secondary", b !== btn);
        });
        _loadPreviewIntoIframe(s.session_id, btn.dataset.doc);
      };
    });

    body.querySelectorAll(".s-chip").forEach((chip) => {
      chip.onclick = () => {
        const inp = document.getElementById("salesRefineInput");
        if (inp) {
          inp.value = chip.dataset.prompt || "";
          document.getElementById("btnSalesRefineSend")?.click();
        }
      };
    });

    const histBox = document.getElementById("salesCopilotHistory");
    if (histBox) histBox.scrollTop = histBox.scrollHeight;

    // Load iframe preview automatically
    _loadPreviewIntoIframe(s.session_id, _state.previewDocType || "methodology");

    // Finalize
    document.getElementById("btnSalesFinalize")?.addEventListener("click", async () => {
      const st = document.getElementById("salesDemoStatus");
      st.textContent = "Đang xuất bộ 8+ tệp (MD/HTML/DOCX/PPTX/SVG) & chạy TCVN 6909:2001 QC Gate...";
      try {
        const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/finalize`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            selected_option: s.selected_option || "COMPARE_BOTH",
            export_formats: [
              "methodology_md",
              "methodology_html",
              "methodology_docx",
              "quotation_md",
              "quotation_html",
              "quotation_docx",
              "presentation_html",
              "presentation_pptx",
              "charts",
            ],
            currency_mode: pCfg.currency_mode || "VND",
          }),
        });
        _setSession(res.session || res);
        await loadSalesData();
        _renderShell();
      } catch (err) {
        st.textContent = `Lỗi xuất tệp: ${err.message}`;
      }
    });

    // Agree Final
    document.getElementById("btnSalesAgreeFinal")?.addEventListener("click", async () => {
      const st = document.getElementById("salesDemoStatus");
      st.textContent = "Đang khóa Bản thống nhất cuối cùng...";
      try {
        const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/agree`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            version_no: _state.selectedRevisionNo,
            approved_by: _state.principal?.display_name || _state.principal?.username || "Sales",
            notes: "Chốt bản thống nhất từ Sales Studio",
          }),
        });
        _setSession(res.session || res);
        await loadSalesData();
        _renderShell();
      } catch (err) {
        st.textContent = `Lỗi chốt bản: ${err.message}`;
      }
    });

    // Handoff to Delivery
    document.getElementById("btnSalesHandoffNow")?.addEventListener("click", async () => {
      const st = document.getElementById("salesDemoStatus");
      st.textContent = "Đang chuyển giao sang Delivery HITL #1...";
      try {
        const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/handoff`, { method: "POST" });
        await _openSessionById(s.session_id, "demo");
        const stAfter = document.getElementById("salesDemoStatus");
        if (stAfter) stAfter.textContent = res.message_vi || `Đã chuyển giao -> ${res.delivery_task_id}`;
      } catch (err) {
        st.textContent = `Lỗi chuyển giao: ${err.message}`;
      }
    });

    // SSE Copilot Chat
    const refineInp = document.getElementById("salesRefineInput");
    refineInp?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        document.getElementById("btnSalesRefineSend")?.click();
      }
    });

    document.getElementById("btnSalesRefineSend")?.addEventListener("click", async () => {
      const msg = (refineInp?.value || "").trim();
      const sseStatus = document.getElementById("salesSseStatus");
      if (!msg) return;
      const provSel = document.getElementById("salesLlmProviderSelect")?.value || "auto";
      const reqBody = provSel && provSel !== "auto"
        ? { message: msg, llm_provider_override: provSel }
        : { message: msg };
      if (refineInp) refineInp.value = "";
      sseStatus.textContent = `Đang kết nối SSE Copilot (${provSel === "auto" ? "ChatGPT → Gemini" : provSel})...`;
      try {
        const headers = new Headers({ "Content-Type": "application/json" });
        if (typeof window.applyAuthHeaders === "function") window.applyAuthHeaders(headers);
        let res = await fetch(window.apiUrl(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/chat/stream`), {
          method: "POST",
          headers,
          body: JSON.stringify(reqBody),
        });
        if (res.status === 401 && typeof window.openLoginModal === "function") {
          const ok = await window.openLoginModal("Phiên đăng nhập hết hạn.");
          if (ok) {
            const retryHdrs = new Headers({ "Content-Type": "application/json" });
            if (typeof window.applyAuthHeaders === "function") window.applyAuthHeaders(retryHdrs);
            res = await fetch(window.apiUrl(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/chat/stream`), {
              method: "POST",
              headers: retryHdrs,
              body: JSON.stringify(reqBody),
            });
          }
        }
        if (!res.ok) throw new Error(`HTTP ${res.status}`);

        const reader = res.body.getReader();
        const dec = new TextDecoder();
        let buffer = "";
        let lastResult = null;
        let streamError = null;

        const processBlock = (block) => {
          const lines = block.split(/\r?\n/);
          let evName = "message";
          const dataLines = [];
          for (const ln of lines) {
            if (ln.startsWith("event:")) evName = ln.slice(6).trim();
            else if (ln.startsWith("data:")) dataLines.push(ln.slice(5).trim());
          }
          if (!dataLines.length) return;
          const rawData = dataLines.join("\n");
          let parsed = null;
          try {
            parsed = JSON.parse(rawData);
          } catch (_) {
            parsed = { message: rawData };
          }
          if ((evName === "status" || evName === "progress") && parsed?.message) {
            sseStatus.textContent = parsed.message;
          } else if (evName === "result") {
            lastResult = parsed;
          } else if (evName === "error") {
            streamError = parsed?.detail || parsed?.message || "Lỗi SSE";
          } else if (evName === "done" && parsed?.session) {
            lastResult = parsed;
          }
        };

        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffer += dec.decode(value, { stream: true });
          const parts = buffer.split(/\r?\n\r?\n/);
          buffer = parts.pop() || "";
          for (const part of parts) {
            if (part.trim()) processBlock(part);
          }
        }
        if (buffer.trim()) processBlock(buffer);

        if (streamError) {
          sseStatus.textContent = `Lỗi Copilot: ${streamError}`;
          return;
        }
        if (lastResult?.session) {
          _setSession(lastResult.session);
          await loadSalesData();
          _renderShell();
          const pill = document.getElementById("salesActiveLlmPill");
          if (pill && (lastResult.llm_model_used || lastResult.llm_provider_used)) {
            const fbTag = lastResult.llm_fallback_warning ? " (fallback)" : "";
            pill.textContent = `${lastResult.llm_provider_used || "ai"}:${lastResult.llm_model_used || ""}${fbTag}`;
          }
        } else {
          await _openSessionById(s.session_id, "demo");
        }
      } catch (err) {
        sseStatus.textContent = `Lỗi SSE: ${err.message}`;
      }
    });
  }

  // =========================================================================
  // SUB-TAB 3: CRM COMPANIES, SESSIONS, CONTRACT & 10-MILESTONE TRACKER (M1-M10)
  // =========================================================================
  function _renderCrm(body) {
    const canHandoff = _perm("can_handoff_to_delivery", true);
    const s = _state.activeSession;
    const today = new Date().toISOString().slice(0, 10);

    const companyRows = (_state.companies || [])
      .map(
        (c) => `<tr>
          <td><strong>${_esc(c.company_name)}</strong><div class="hint-text"><code>${_esc(c.company_key)}</code> • MST: ${_esc(c.tax_code || "—")}</div></td>
          <td><code>${_esc(c.primary_group_key || "—")}</code> • ${_esc(c.scale_tier || "—")}</td>
          <td>${Number(c.site_count || 1)} địa điểm</td>
          <td><span class="pill ${_stagePillClass(c.latest_stage)}">${_esc(c.latest_stage || "—")}</span></td>
          <td>${c.latest_session_id ? `<button type="button" class="btn btn-secondary btn-sm btn-s-open" data-sid="${_esc(c.latest_session_id)}">Mở phiên mới nhất</button>` : "—"}</td>
        </tr>`
      )
      .join("");

    const sessionRows = (_state.sessions || [])
      .map(
        (row) => `<tr>
          <td><code>${_esc(row.session_id)}</code></td>
          <td>${_esc(row.company_name)}</td>
          ${_isAdmin() ? `<td><code>${_esc(row.owner_id)}</code></td>` : ""}
          <td><span class="pill ${_stagePillClass(row.lifecycle_status)}">${_esc(row.lifecycle_status)}</span></td>
          <td>${_esc(_fmtVnd(row.total_vnd))} (CK ${Number(row.discount_pct || 0).toFixed(1)}%)</td>
          <td style="display:flex;gap:4px;flex-wrap:wrap;">
            <button type="button" class="btn btn-secondary btn-sm btn-s-open" data-sid="${_esc(row.session_id)}">Demo</button>
            <button type="button" class="btn btn-primary btn-sm btn-s-crm" data-sid="${_esc(row.session_id)}">HĐ / M1–M10</button>
            ${canHandoff && ["AGREED_FINAL", "CONTRACTED"].includes(row.lifecycle_status) ? `<button type="button" class="btn btn-success btn-sm btn-s-hand" data-sid="${_esc(row.session_id)}">→ HITL #1</button>` : ""}
          </td>
        </tr>`
      )
      .join("");

    let lifecycleHtml = `<div class="card" style="margin-top:12px;"><p class="hint-text">Chọn một phiên từ bảng trên (nhấn <strong>HĐ / M1–M10</strong>) để lên Hợp đồng &amp; theo dõi 10 mốc triển khai.</p></div>`;
    if (s) {
      const ct = s.contract || null;
      const prj = s.project || null;
      const isPendingDiscount = String(s.lifecycle_status || "").toUpperCase() === "PENDING_DISCOUNT_APPROVAL";
      const defaultCtNum = ct?.contract_number || `2026/HĐTV-${String(s.session_id || "ISO").slice(-6).toUpperCase()}`;

      const msList = prj?.milestones || [];
      const msRows = msList
        .map(
          (m) => `<tr>
            <td><strong>${_esc(m.code)}</strong><div class="hint-text">${_esc(m.due_week || "")}</div></td>
            <td>${_esc(m.title)}</td>
            <td>
              <select class="ms-status" data-code="${_esc(m.code)}">
                <option value="NOT_STARTED" ${m.status === "NOT_STARTED" ? "selected" : ""}>Chưa làm</option>
                <option value="IN_PROGRESS" ${m.status === "IN_PROGRESS" ? "selected" : ""}>Đang làm</option>
                <option value="BLOCKED" ${m.status === "BLOCKED" ? "selected" : ""}>Vướng mắc</option>
                <option value="DONE" ${m.status === "DONE" ? "selected" : ""}>Hoàn thành</option>
              </select>
            </td>
            <td><input type="number" class="ms-pct" data-code="${_esc(m.code)}" min="0" max="100" value="${Number(m.progress_percent || 0)}" style="width:66px;" /></td>
            <td><input type="text" class="ms-owner" data-code="${_esc(m.code)}" value="${_esc(m.owner || "")}" placeholder="Phụ trách" /></td>
            <td><input type="text" class="ms-notes" data-code="${_esc(m.code)}" value="${_esc(m.notes || "")}" placeholder="Ghi chú..." /></td>
            <td><button type="button" class="btn btn-primary btn-sm btn-ms-save" data-code="${_esc(m.code)}">Lưu</button></td>
          </tr>`
        )
        .join("");

      lifecycleHtml = `
        <div class="grid-2" style="gap:12px;margin-top:12px;align-items:start;">
          <div class="card">
            <h4 style="margin:0 0 8px;">Hợp đồng (ContractRecord) — <code>${_esc(s.session_id)}</code></h4>
            ${isPendingDiscount ? `<div class="sub-box" style="border-color:#f59e0b;">Đang chờ Admin duyệt chiết khấu — chưa thể ký Hợp đồng.</div>` : ""}
            ${
              ct
                ? `<div class="summary-banner" style="margin-bottom:10px;">
                    <strong>Đã ký HĐ:</strong> <code>${_esc(ct.contract_number)}</code> (${_esc(ct.signed_date)}) • Bản chốt v${Number(ct.agreed_version_no || 1)}<br/>
                    <strong>Giá trị Năm 1:</strong> ${_esc(_fmtVnd(ct.contract_value_year1))} • <strong>GS/năm:</strong> ${_esc(_fmtVnd(ct.surveillance_annual_value))}
                  </div>`
                : `<div class="summary-banner" style="margin-bottom:10px;">Doanh nghiệp: <strong>${_esc(s.customer_profile?.company_name || "")}</strong> — Chưa lên Hợp đồng.</div>`
            }
            <form id="salesContractForm">
              <div class="grid-2" style="gap:8px;">
                <div class="field"><label for="ctNumber">Số Hợp đồng *</label><input id="ctNumber" type="text" required value="${_esc(defaultCtNum)}" /></div>
                <div class="field"><label for="ctDate">Ngày ký *</label><input id="ctDate" type="text" required value="${_esc(ct?.signed_date || today)}" placeholder="YYYY-MM-DD" /></div>
                <div class="field"><label for="ctValue">Giá trị Năm 1 (VND, trống = tự tính)</label><input id="ctValue" type="number" min="0" value="${ct ? Number(ct.contract_value_year1 || 0) : ""}" /></div>
                <div class="field"><label for="ctSurv">Phí Giám sát/năm (VND, trống = tự tính)</label><input id="ctSurv" type="number" min="0" value="${ct ? Number(ct.surveillance_annual_value || 0) : ""}" /></div>
              </div>
              <div class="inline-checks" style="margin:8px 0;">
                <label class="check-label"><input id="ctPay1" type="checkbox" ${ct?.payment_1_paid ? "checked" : ""} /> Đã thu Tạm ứng Đợt 1</label>
                <label class="check-label"><input id="ctPay2" type="checkbox" ${ct?.payment_2_paid ? "checked" : ""} /> Đã thu Quyết toán Đợt 2</label>
              </div>
              <div class="field"><label for="ctNotes">Ghi chú Hợp đồng</label><input id="ctNotes" type="text" value="${_esc(ct?.notes || "")}" placeholder="Điều khoản thanh toán, lịch khảo sát..." /></div>
              <div class="action-bar">
                <button type="submit" class="btn btn-primary btn-sm" ${isPendingDiscount ? "disabled" : ""}>Lưu / Tạo Hợp đồng</button>
              </div>
            </form>
            <div id="salesContractStatus" class="hint-text" style="margin-top:6px;"></div>
          </div>

          <div class="card">
            <h4 style="margin:0 0 8px;">Kích hoạt Dự án &amp; Tiến độ (M1–M10)</h4>
            ${
              prj
                ? `<div class="summary-banner" style="margin-bottom:8px;">
                    <strong>Dự án <code>${_esc(prj.project_code)}</code></strong> • Bắt đầu: ${_esc(prj.started_date)} • PM: ${_esc(prj.project_manager)} • Trạng thái: <span class="pill pill-info">${_esc(prj.status)}</span>
                  </div>
                  <div class="progress-wrap" style="margin-bottom:10px;">
                    <div class="progress-track"><div class="progress-fill" style="width:${Number(prj.overall_progress_percent || 0)}%;"></div></div>
                    <div class="hint-text">Tiến độ tổng: <strong>${Number(prj.overall_progress_percent || 0)}%</strong></div>
                  </div>
                  <div class="table-scroll data-table-scroll" style="max-height:360px;">
                    <table class="data-table">
                      <thead><tr><th>Mốc</th><th>Nội dung</th><th>Trạng thái</th><th>%</th><th>Phụ trách</th><th>Ghi chú</th><th>Lưu</th></tr></thead>
                      <tbody>${msRows}</tbody>
                    </table>
                  </div>`
                : `<form id="salesProjectForm">
                    <p class="hint-text">Sau khi ký Hợp đồng, khởi tạo Dự án để mở bảng theo dõi 10 mốc M1–M10 và đồng bộ bộ nhớ CRM.</p>
                    <div class="grid-2" style="gap:8px;">
                      <div class="field"><label for="prjStartDate">Ngày khởi động *</label><input id="prjStartDate" type="text" required value="${_esc(today)}" /></div>
                      <div class="field"><label for="prjManager">Chuyên gia / PM phụ trách</label><input id="prjManager" type="text" value="Hoàng Phương Quân" /></div>
                    </div>
                    <div class="action-bar">
                      <button type="submit" class="btn btn-success btn-sm" ${!ct || isPendingDiscount ? "disabled" : ""}>Kích hoạt Dự án (M1–M10)</button>
                    </div>
                  </form>`
            }
            <div id="salesProjectStatus" class="hint-text" style="margin-top:6px;"></div>
          </div>
        </div>
      `;
    }

    body.innerHTML = `
      <div class="card" style="margin-bottom:12px;">
        <div class="sub-box-header">
          <h4 style="margin:0;">CRM Doanh nghiệp (${(_state.companies || []).length})</h4>
          <button type="button" id="btnSalesRefreshCrm" class="btn btn-secondary btn-sm">Làm mới CRM</button>
        </div>
        <div class="table-scroll data-table-scroll" style="max-height:240px;">
          <table class="data-table">
            <thead><tr><th>Doanh nghiệp</th><th>Ngành &amp; Quy mô</th><th>Địa điểm</th><th>Giai đoạn gần nhất</th><th>Thao tác</th></tr></thead>
            <tbody>${companyRows || `<tr><td colspan="5" class="hint-text">Chưa có doanh nghiệp CRM nào.</td></tr>`}</tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="sub-box-header">
          <h4 style="margin:0;">Danh sách Phiên Sales (${(_state.sessions || []).length})</h4>
        </div>
        <div class="table-scroll data-table-scroll" style="max-height:260px;">
          <table class="data-table">
            <thead><tr><th>Phiên</th><th>Doanh nghiệp</th>${_isAdmin() ? "<th>Owner</th>" : ""}<th>Trạng thái</th><th>Tổng PA1</th><th>Thao tác</th></tr></thead>
            <tbody>${sessionRows || `<tr><td colspan="6" class="hint-text">Chưa có phiên Sales nào.</td></tr>`}</tbody>
          </table>
        </div>
      </div>

      ${lifecycleHtml}
    `;

    document.getElementById("btnSalesRefreshCrm")?.addEventListener("click", async () => {
      await loadSalesData();
      _renderCrm(body);
    });

    body.querySelectorAll(".btn-s-open").forEach((b) => {
      b.onclick = () => _openSessionById(b.dataset.sid, "demo");
    });

    body.querySelectorAll(".btn-s-crm").forEach((b) => {
      b.onclick = () => _openSessionById(b.dataset.sid, "crm");
    });

    body.querySelectorAll(".btn-s-hand").forEach((b) => {
      b.onclick = async () => {
        try {
          const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(b.dataset.sid)}/handoff`, { method: "POST" });
          await loadSalesData();
          if (_state.activeSession?.session_id === b.dataset.sid) {
            await _openSessionById(b.dataset.sid, "crm");
          } else {
            _renderCrm(body);
          }
          const pst = document.getElementById("salesProjectStatus");
          if (pst) pst.textContent = res.message_vi || `Đã chuyển giao ${res.delivery_task_id}`;
        } catch (err) {
          const pst = document.getElementById("salesProjectStatus");
          if (pst) pst.textContent = `Lỗi chuyển giao: ${err.message}`;
        }
      };
    });

    document.getElementById("salesContractForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!s) return;
      const st = document.getElementById("salesContractStatus");
      st.textContent = "Đang lưu Hợp đồng...";
      try {
        const valRaw = document.getElementById("ctValue").value.trim();
        const survRaw = document.getElementById("ctSurv").value.trim();
        const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/contract`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            contract_number: document.getElementById("ctNumber").value.trim(),
            signed_date: document.getElementById("ctDate").value.trim(),
            contract_value_year1: valRaw ? Number(valRaw) : null,
            surveillance_annual_value: survRaw ? Number(survRaw) : null,
            payment_1_paid: document.getElementById("ctPay1").checked,
            payment_2_paid: document.getElementById("ctPay2").checked,
            notes: document.getElementById("ctNotes").value.trim(),
          }),
        });
        _setSession(res.session || res);
        await loadSalesData();
        _renderShell();
      } catch (err) {
        st.textContent = `Lỗi tạo Hợp đồng: ${err.message}`;
      }
    });

    document.getElementById("salesProjectForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (!s) return;
      const st = document.getElementById("salesProjectStatus");
      st.textContent = "Đang khởi tạo Dự án M1–M10...";
      try {
        const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/project`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            started_date: document.getElementById("prjStartDate").value.trim(),
            project_manager: document.getElementById("prjManager").value.trim() || "Hoàng Phương Quân",
          }),
        });
        _setSession(res.session || res);
        await loadSalesData();
        _renderShell();
      } catch (err) {
        st.textContent = `Lỗi kích hoạt Dự án: ${err.message}`;
      }
    });

    body.querySelectorAll(".btn-ms-save").forEach((btn) => {
      btn.onclick = async () => {
        if (!s) return;
        const code = btn.dataset.code;
        const st = document.getElementById("salesProjectStatus");
        const statusEl = body.querySelector(`.ms-status[data-code="${CSS.escape(code)}"]`);
        const pctEl = body.querySelector(`.ms-pct[data-code="${CSS.escape(code)}"]`);
        const ownerEl = body.querySelector(`.ms-owner[data-code="${CSS.escape(code)}"]`);
        const notesEl = body.querySelector(`.ms-notes[data-code="${CSS.escape(code)}"]`);
        if (st) st.textContent = `Đang cập nhật mốc ${code}...`;
        try {
          const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/project/milestones`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              code,
              status: statusEl?.value || "IN_PROGRESS",
              progress_percent: Number(pctEl?.value || 0),
              actual_date: new Date().toISOString().slice(0, 10),
              owner: ownerEl?.value?.trim() || "",
              notes: notesEl?.value?.trim() || "",
            }),
          });
          _setSession(res.session || res);
          await loadSalesData();
          _renderShell();
        } catch (err) {
          if (st) st.textContent = `Lỗi cập nhật mốc ${code}: ${err.message}`;
        }
      };
    });
  }

  // =========================================================================
  // SUB-TAB 4: PRICING 4x7 MATRIX, COMBOS, VCB FX, DISCOUNT APPROVALS & AUDIT
  // =========================================================================
  function _defaultPkgNaming() {
    return {
      option_1_label_vi: "Phương án 1: Đào tạo & Tư vấn trọn gói + Chứng nhận",
      option_2_label_vi: "Phương án 2: Chuẩn hóa tinh gọn + Chứng nhận",
      standardization_label_vi: "Chuẩn hóa hệ thống (PA2)",
      training_package_label_vi: "Đào tạo & Chuyển giao hệ thống",
      certification_package_label_vi: "Chứng nhận Hệ thống & Sản phẩm",
      combo_section_label_vi: "Gói Combo tích hợp ưu đãi",
    };
  }

  async function _loadOrgPricingCatalog(orgCode) {
    const targetOrg = String(orgCode || _state.pricingOrgCode || "ISOCERT").trim().toUpperCase() || "ISOCERT";
    const r = await window.api(`/api/v1/sales/pricing-catalog?org_code=${encodeURIComponent(targetOrg)}`);
    _state.pricingOrgCode = r.org_code || targetOrg;
    _state.pricingOrgName = r.org_name || targetOrg;
    _state.pricingOrgType = r.org_type || "CERT_BODY";
    _state.pricingCatalog = r.catalog || {};
    _state.pricingAudit = r.audit_log || r.audit_logs || [];
    if (Array.isArray(r.organizations)) _state.pricingOrgs = r.organizations;
    _state.pricingEnabledActivities = Array.isArray(r.enabled_activities) && r.enabled_activities.length
      ? r.enabled_activities.slice()
      : (_DEFAULT_ACTS_BY_TYPE[_state.pricingOrgType] || ["CONSULTING", "TRAINING", "CERTIFICATION"]).slice();
    _state.pricingPackages = Array.isArray(r.packages) ? JSON.parse(JSON.stringify(r.packages)) : [];
    _state.pricingBranding = r.branding && typeof r.branding === "object" ? Object.assign({}, r.branding) : {};
    _state.pricingPackageNaming = Object.assign(_defaultPkgNaming(), r.package_naming || (_state.pricingCatalog && _state.pricingCatalog.package_naming) || {});
    return r;
  }

  function _renderPricing(body) {
    const editable = _isAdmin();
    const cat = _state.pricingCatalog || {};
    const pkgNaming = Object.assign(_defaultPkgNaming(), _state.pricingPackageNaming || cat.package_naming || {});
    const orgList = Array.isArray(_state.pricingOrgs) && _state.pricingOrgs.length
      ? _state.pricingOrgs
      : [{ org_code: "ISOCERT", org_name: "ISOCERT", org_type: "CERT_BODY", has_custom_catalog: false }];
    const activeOrgCode = String(_state.pricingOrgCode || "ISOCERT").toUpperCase();
    const orgOptsHtml = orgList
      .map((o) => {
        const oc = String(o.org_code || "").toUpperCase();
        const tag = o.has_custom_catalog ? " [Đã tùy chỉnh]" : "";
        return `<option value="${_esc(oc)}" ${oc === activeOrgCode ? "selected" : ""}>${_esc(oc)} — ${_esc(o.org_name || oc)}${_esc(tag)}</option>`;
      })
      .join("");
    const cloneOptsHtml = orgList
      .map((o) => {
        const oc = String(o.org_code || "").toUpperCase();
        return `<option value="${_esc(oc)}" ${oc === "ISOCERT" ? "selected" : ""}>${_esc(oc)} — ${_esc(o.org_name || oc)}</option>`;
      })
      .join("");
    const scales = ["SMALL", "SMALL_TO_MEDIUM", "MEDIUM_TO_LARGE", "LARGE"];
    const defaultAgri = {
      SMALL: "≤ 10 Ha",
      SMALL_TO_MEDIUM: "> 10–20 Ha",
      MEDIUM_TO_LARGE: "> 20–50 Ha",
      LARGE: "> 50 Ha",
    };
    const sched = cat.base_training_schedule || {};
    const isos = Array.isArray(cat.iso_pricing_matrix) ? cat.iso_pricing_matrix : [];
    const combos = Array.isArray(cat.combos) ? cat.combos : [];
    const discounts = Array.isArray(cat.discounts) ? cat.discounts : [];
    const pServices = Array.isArray(cat.product_services) ? cat.product_services : [];
    const iafCfg = cat.iaf_config || { default_fee_per_mark: 6000000 };
    const msCfg = cat.multi_site_config || { additional_site_cert_fee_percent: 30, additional_site_cert_fixed_fee: 0, additional_site_surveillance_percent: 25 };
    const disAttr = editable ? "" : "disabled";
    const fxInfo = _state.vcbRate || {};
    const usdSub = (vnd) =>
      _state.pricingDisplayMode === "VND" ? "" : `<div class="hint-text">≈ ${_esc(_fmtUsdFromVnd(vnd, fxInfo.sell))}</div>`;

    // 1. 4x7 Training schedule
    const trainRows = scales
      .map((sc) => {
        const row = sched[sc] || { scale_label: sc, training_mandays_breakdown: {}, training_retail_rate: 6000000, system_standardization_fee: null };
        const bd = row.training_mandays_breakdown || {};
        const m1 = Number(bd.process_building_training || 0);
        const m2 = Number(bd.awareness_training || 0);
        const m3 = Number(bd.implementation_training || 0);
        const m4 = Number(bd.internal_audit_training || 0);
        const totMd = Math.round((m1 + m2 + m3 + m4) * 10) / 10;
        const retail = Number(row.training_retail_rate || 6000000);
        const stdFee = row.system_standardization_fee;
        const stdVal = stdFee === null || stdFee === undefined ? "" : _fmtVndNum(stdFee);
        return `<tr>
          <td><strong>${_esc(row.scale_label || sc)}</strong><div class="hint-text">${_esc(row.agri_area_label || defaultAgri[sc])} • <code>${_esc(sc)}</code></div></td>
          <td><input type="number" step="0.5" min="0" class="prc-md" data-sc="${_esc(sc)}" data-k="process_building_training" value="${m1}" ${disAttr} /></td>
          <td><input type="number" step="0.5" min="0" class="prc-md" data-sc="${_esc(sc)}" data-k="awareness_training" value="${m2}" ${disAttr} /></td>
          <td><input type="number" step="0.5" min="0" class="prc-md" data-sc="${_esc(sc)}" data-k="implementation_training" value="${m3}" ${disAttr} /></td>
          <td><input type="number" step="0.5" min="0" class="prc-md" data-sc="${_esc(sc)}" data-k="internal_audit_training" value="${m4}" ${disAttr} /></td>
          <td><strong>${String(totMd).replace(".", ",")}</strong></td>
          <td><input type="text" class="prc-retail" data-sc="${_esc(sc)}" value="${_esc(_fmtVndNum(retail))}" ${disAttr} />${usdSub(retail)}</td>
          <td><strong>${_esc(_fmtMoneyByMode(totMd * retail, _state.pricingDisplayMode, fxInfo.sell))}</strong></td>
          <td><input type="text" class="prc-stdfee" data-sc="${_esc(sc)}" value="${_esc(stdVal)}" placeholder="Không áp dụng" ${disAttr} />${stdFee != null ? usdSub(stdFee) : ""}</td>
        </tr>`;
      })
      .join("");

    // 2. ISO Pricing Matrix (4 scales x N standards)
    const isoHeaders = isos
      .map((iso, idx) => {
        const iafOn = iso.iaf_eligible !== undefined ? Boolean(iso.iaf_eligible) : Number(iso.iaf_fee_per_mark || 0) > 0;
        return `<th style="min-width:170px;vertical-align:top;">
          <div style="display:flex;justify-content:space-between;gap:4px;align-items:center;">
            <input type="text" class="iso-label" data-idx="${idx}" value="${_esc(iso.short_label || iso.code)}" ${disAttr} />
            ${editable ? `<button type="button" class="btn btn-secondary btn-sm btn-iso-del" data-idx="${idx}" title="Xóa cột">×</button>` : ""}
          </div>
          <div class="hint-text">Mã: <input type="text" class="iso-code" data-idx="${idx}" value="${_esc(iso.code || "")}" ${disAttr} /></div>
          <div class="hint-text">ĐT/MD: <input type="text" class="iso-rate" data-idx="${idx}" value="${_esc(_fmtVndNum(iso.training_retail_rate || 6000000))}" ${disAttr} /></div>
          <label class="check-label" style="margin-top:4px;font-size:11px;">
            <input type="checkbox" class="iso-iaf-chk" data-idx="${idx}" ${iafOn ? "checked" : ""} ${disAttr} /> ${iafOn ? "Có dấu IAF" : "Chưa có IAF"}
          </label>
          ${iafOn ? `<input type="text" class="iso-iaf-fee" data-idx="${idx}" value="${_esc(_fmtVndNum(iso.iaf_fee_per_mark || iafCfg.default_fee_per_mark || 6000000))}" ${disAttr} />` : ""}
        </th>`;
      })
      .join("");

    const isoMatrixRows = scales
      .map((sc) => {
        const rowLabel = sched[sc]?.scale_label || sc;
        const cells = isos
          .map((iso, idx) => {
            const cell = (iso.scales && iso.scales[sc]) || { certification_fee: 12000000, annual_surveillance_fee: 7000000 };
            const cn = Number(cell.certification_fee || 0);
            const gs = Number(cell.annual_surveillance_fee || 0);
            return `<td>
              <div class="hint-text">CN lần đầu</div>
              <input type="text" class="iso-cell-cn" data-idx="${idx}" data-sc="${_esc(sc)}" value="${_esc(_fmtVndNum(cn))}" ${disAttr} />
              ${usdSub(cn)}
              <div class="hint-text">GS/năm</div>
              <input type="text" class="iso-cell-gs" data-idx="${idx}" data-sc="${_esc(sc)}" value="${_esc(_fmtVndNum(gs))}" ${disAttr} />
              ${usdSub(gs)}
            </td>`;
          })
          .join("");
        return `<tr><td><strong>${_esc(rowLabel)}</strong><div class="hint-text"><code>${_esc(sc)}</code></div></td>${cells}</tr>`;
      })
      .join("");

    // 3. Combos & Discounts & Product Services
    const comboRows = combos
      .map(
        (c, idx) => `<tr>
          <td><input type="text" class="cmb-code" data-idx="${idx}" value="${_esc(c.code || "")}" ${disAttr} /></td>
          <td><input type="text" class="cmb-name" data-idx="${idx}" value="${_esc(c.name || "")}" ${disAttr} /></td>
          <td><input type="number" step="0.5" class="cmb-disc" data-idx="${idx}" value="${Number(c.discount_percent || 0)}" style="width:68px;" ${disAttr} /></td>
          <td style="text-align:center;"><input type="checkbox" class="cmb-iaf" data-idx="${idx}" ${c.free_iaf_fee ? "checked" : ""} ${disAttr} /></td>
          ${editable ? `<td><button type="button" class="btn btn-secondary btn-sm btn-cmb-del" data-idx="${idx}">×</button></td>` : ""}
        </tr>`
      )
      .join("");

    const discRows = discounts
      .map(
        (d, idx) => `<tr>
          <td><input type="text" class="dsc-code" data-idx="${idx}" value="${_esc(d.code || "")}" ${disAttr} /></td>
          <td><input type="text" class="dsc-name" data-idx="${idx}" value="${_esc(d.name || "")}" ${disAttr} /></td>
          <td><input type="number" step="0.5" class="dsc-pct" data-idx="${idx}" value="${Number(d.percent || 0)}" style="width:68px;" ${disAttr} /></td>
          ${editable ? `<td><button type="button" class="btn btn-secondary btn-sm btn-dsc-del" data-idx="${idx}">×</button></td>` : ""}
        </tr>`
      )
      .join("");

    const psRows = pServices
      .map(
        (p, idx) => `<tr>
          <td><input type="text" class="ps-name" data-idx="${idx}" value="${_esc(p.name || p.code || "")}" ${disAttr} /></td>
          <td><code>${_esc(p.service_category || "")}</code></td>
          <td><input type="text" class="ps-price" data-idx="${idx}" value="${_esc(_fmtVndNum(p.unit_price || 0))}" ${disAttr} />${usdSub(p.unit_price || 0)}</td>
          <td><input type="text" class="ps-unit" data-idx="${idx}" value="${_esc(p.unit_label || "")}" ${disAttr} /></td>
        </tr>`
      )
      .join("");

    const approvalHtml = _isAdmin()
      ? `<div class="card" style="margin-top:12px;">
          <div class="sub-box-header">
            <h4 style="margin:0;">Hàng đợi Duyệt Chiết khấu vượt trần (Admin)</h4>
            <button type="button" id="btnRefreshApprovals" class="btn btn-secondary btn-sm">Làm mới</button>
          </div>
          <div class="table-scroll data-table-scroll">
            <table class="data-table">
              <thead><tr><th>Mã</th><th>Phiên</th><th>Owner</th><th>Xin / Trần</th><th>Lý do</th><th>Trạng thái</th><th>Thao tác</th></tr></thead>
              <tbody>${
                (_state.discountApprovals || []).length
                  ? _state.discountApprovals
                      .map(
                        (a) => `<tr>
                          <td><code>${_esc(a.approval_id)}</code></td>
                          <td><code>${_esc(a.session_id)}</code></td>
                          <td><code>${_esc(a.owner_id)}</code></td>
                          <td>${Number(a.requested_discount_pct)}% / ${Number(a.allowed_limit_pct)}%</td>
                          <td>${_esc(a.reason || "")}</td>
                          <td><span class="pill ${a.status === "approved" ? "pill-ok" : a.status === "rejected" ? "pill-danger" : "pill-warn"}">${_esc(a.status)}</span></td>
                          <td>${
                            a.status === "pending"
                              ? `<button type="button" class="btn btn-primary btn-sm btn-da-rev" data-aid="${_esc(a.approval_id)}" data-dec="approved">Duyệt</button> <button type="button" class="btn btn-secondary btn-sm btn-da-rev" data-aid="${_esc(a.approval_id)}" data-dec="rejected">Từ chối</button>`
                              : _esc(a.reviewed_by || "—")
                          }</td>
                        </tr>`
                      )
                      .join("")
                  : `<tr><td colspan="7" class="hint-text">Không có yêu cầu duyệt chiết khấu nào.</td></tr>`
              }</tbody>
            </table>
          </div>
        </div>`
      : "";

    const auditRows = (_state.pricingAudit || [])
      .map(
        (l) => `<tr>
          <td>${_esc(String(l.created_at || "").slice(0, 19).replace("T", " "))}</td>
          <td><code>${_esc(l.audit_id || "")}</code></td>
          <td><strong>${_esc(l.updated_by || "")}</strong></td>
          <td>${_esc(l.reason || "")}</td>
        </tr>`
      )
      .join("");

    body.innerHTML = `
      <div class="card" style="margin-bottom:12px;">
        <div class="sub-box-header" style="flex-wrap:wrap;gap:8px;">
          <div>
            <h4 style="margin:0;">Tổ chức áp dụng Bảng giá: <code>${_esc(activeOrgCode)}</code> — ${_esc(_state.pricingOrgName || activeOrgCode)}</h4>
            <p class="hint-text" style="margin:2px 0 0;">Chuyển đổi giữa ISOCERT, ISSQ, QUACERT, TQC hoặc tạo tổ chức mới; đổi tên gói phù hợp từng tổ chức và đồng bộ sang CRM Pricing Studio.</p>
          </div>
          <div class="inline-checks" style="gap:8px;flex-wrap:wrap;">
            <select id="salesPricingOrgSelect" class="studio-select" aria-label="Chọn tổ chức bảng giá">${orgOptsHtml}</select>
            <button type="button" id="btnJumpCrmPricing" class="btn btn-secondary btn-sm">Mở Studio So sánh Đa Tổ chức (CRM)</button>
            ${editable ? `<button type="button" id="btnToggleAddPricingOrg" class="btn btn-primary btn-sm">+ Thêm tổ chức mới</button>` : ""}
          </div>
        </div>
        <div class="sub-box" style="margin-top:10px;">
          <div class="sub-box-title">Hồ sơ Năng lực Hoạt động &amp; Thương hiệu (${_esc(activeOrgCode)})</div>
          <div class="grid-3" style="gap:10px;align-items:end;">
            <div class="field">
              <label for="curPrcOrgType">Loại hình tổ chức</label>
              <select id="curPrcOrgType" ${disAttr}>
                <option value="TRAINING_CONSULTING" ${_state.pricingOrgType === "TRAINING_CONSULTING" ? "selected" : ""}>Chuyên Đào tạo / Tư vấn (Không CN)</option>
                <option value="CERT_ONLY" ${_state.pricingOrgType === "CERT_ONLY" ? "selected" : ""}>Chuyên Chứng nhận (Không ĐT/TV)</option>
                <option value="CERT_BODY" ${_state.pricingOrgType === "CERT_BODY" ? "selected" : ""}>Chứng nhận + Đào tạo / Tư vấn</option>
                <option value="TESTING_LAB" ${_state.pricingOrgType === "TESTING_LAB" ? "selected" : ""}>Phòng thử nghiệm (Lab)</option>
                <option value="INSPECTION_BODY" ${_state.pricingOrgType === "INSPECTION_BODY" ? "selected" : ""}>Tổ chức giám định / kiểm định</option>
                <option value="PARTNER" ${_state.pricingOrgType === "PARTNER" ? "selected" : ""}>Đối tác khác</option>
              </select>
            </div>
            <div class="field" style="grid-column:span 2;">
              <label>Hoạt động cung cấp (tự động ẩn/hiện đúng bảng giá &amp; form báo giá)</label>
              <div class="inline-checks" style="gap:14px;flex-wrap:wrap;padding:6px 0;">
                ${["CONSULTING", "TRAINING", "CERTIFICATION", "TESTING"].map((act) => {
                  const chk = (_state.pricingEnabledActivities || []).includes(act) ? "checked" : "";
                  return `<label class="check-label"><input type="checkbox" class="cur-org-act-chk" value="${act}" ${chk} ${disAttr} /> ${_esc(_ACT_LABELS_VI[act])} (<code>${act}</code>)</label>`;
                }).join("")}
              </div>
            </div>
          </div>
          <div class="grid-3" style="gap:8px;margin-top:8px;">
            <div class="field"><label for="brDisplayName">Tên hiển thị trên DOCX/Báo giá</label><input id="brDisplayName" class="org-brand-inp" data-brk="display_name" type="text" value="${_esc((_state.pricingBranding || {}).display_name || _state.pricingOrgName || activeOrgCode)}" ${disAttr} /></div>
            <div class="field"><label for="brSlogan">Slogan / Khẩu hiệu</label><input id="brSlogan" class="org-brand-inp" data-brk="slogan" type="text" value="${_esc((_state.pricingBranding || {}).slogan || "")}" ${disAttr} /></div>
            <div class="field"><label for="brHotline">Hotline</label><input id="brHotline" class="org-brand-inp" data-brk="hotline" type="text" value="${_esc((_state.pricingBranding || {}).hotline || "")}" ${disAttr} /></div>
            <div class="field"><label for="brEmail">Email</label><input id="brEmail" class="org-brand-inp" data-brk="email" type="text" value="${_esc((_state.pricingBranding || {}).email || "")}" ${disAttr} /></div>
            <div class="field" style="grid-column:span 2;"><label for="brAddress">Địa chỉ hiển thị</label><input id="brAddress" class="org-brand-inp" data-brk="address" type="text" value="${_esc((_state.pricingBranding || {}).address || "")}" ${disAttr} /></div>
          </div>
        </div>
        ${
          editable && _state.pricingAddOrgOpen
            ? `<div id="addPricingOrgBox" class="sub-box" style="margin-top:10px;">
                <div class="sub-box-title">Khởi tạo Bảng giá cho Tổ chức Mới</div>
                <div class="grid-3" style="gap:8px;">
                  <div class="field"><label for="newPrcOrgCode">Mã tổ chức *</label><input id="newPrcOrgCode" type="text" placeholder="VD: TQC, QUACERT, LAB_HN" /></div>
                  <div class="field"><label for="newPrcOrgName">Tên đầy đủ tổ chức *</label><input id="newPrcOrgName" type="text" placeholder="VD: Trung tâm Kiểm nghiệm & CN TQC" /></div>
                  <div class="field"><label for="newPrcOrgType">Loại hình</label>
                    <select id="newPrcOrgType">
                      <option value="TRAINING_CONSULTING">Chuyên Đào tạo / Tư vấn (Không CN)</option>
                      <option value="CERT_ONLY">Chuyên Chứng nhận (Không ĐT/TV)</option>
                      <option value="CERT_BODY" selected>Tổ chức chứng nhận + Đào tạo</option>
                      <option value="TESTING_LAB">Phòng thử nghiệm (Lab)</option>
                      <option value="INSPECTION_BODY">Tổ chức giám định/kiểm định</option>
                      <option value="PARTNER">Đối tác khác</option>
                    </select>
                  </div>
                </div>
                <div class="inline-checks" style="gap:12px;margin-top:8px;flex-wrap:wrap;">
                  <span class="hint-text">Hoạt động bật:</span>
                  ${["CONSULTING", "TRAINING", "CERTIFICATION", "TESTING"].map((act) => {
                    const defOn = act !== "TESTING" ? "checked" : "";
                    return `<label class="check-label"><input type="checkbox" class="new-org-act-chk" value="${act}" ${defOn} /> ${_esc(_ACT_LABELS_VI[act])}</label>`;
                  }).join("")}
                </div>
                <div class="inline-checks" style="gap:8px;margin-top:8px;flex-wrap:wrap;">
                  <label class="hint-text">Nhân bản cấu trúc giá từ: <select id="newPrcCloneFrom" class="studio-select">${cloneOptsHtml}</select></label>
                  <button type="button" id="btnConfirmAddPricingOrg" class="btn btn-primary btn-sm">Tạo &amp; Mở bảng giá</button>
                  <button type="button" id="btnCancelAddPricingOrg" class="btn btn-secondary btn-sm">Đóng</button>
                </div>
                <div id="addPricingOrgStatus" class="hint-text" style="margin-top:6px;"></div>
              </div>`
            : ""
        }
      </div>

      <div class="card" style="margin-bottom:12px;">
        <div class="sub-box-header" style="flex-wrap:wrap;">
          <h4 style="margin:0;">0B. Danh sách Gói dịch vụ linh hoạt (${(_state.pricingPackages || []).length} gói — hỗ trợ 1 đến N gói)</h4>
          ${editable ? `<button type="button" id="btnAddOrgPackage" class="btn btn-secondary btn-sm">+ Thêm gói mới</button>` : ""}
        </div>
        <div class="table-scroll data-table-scroll">
          <table class="data-table">
            <thead><tr><th>Mã gói</th><th>Tên hiển thị gói</th><th>Chế độ tính giá</th><th>Hoạt động trong gói</th><th>Số bước</th>${editable ? "<th></th>" : ""}</tr></thead>
            <tbody>
              ${(_state.pricingPackages || []).map((pk, idx) => `
                <tr>
                  <td><input class="org-pkg-code" data-pidx="${idx}" type="text" value="${_esc(pk.package_code || "")}" style="width:130px;" ${disAttr} /></td>
                  <td><input class="org-pkg-label" data-pidx="${idx}" type="text" value="${_esc(pk.label_vi || "")}" style="min-width:220px;width:100%;" ${disAttr} /></td>
                  <td>
                    <select class="org-pkg-mode" data-pidx="${idx}" ${disAttr}>
                      ${["MANDAYS_TRAINING", "STANDARDIZATION_FLAT", "CERTIFICATION_ONLY", "TESTING_PER_SAMPLE", "CUSTOM_BUNDLE"].map((m) => `<option value="${m}" ${pk.pricing_mode === m ? "selected" : ""}>${m}</option>`).join("")}
                    </select>
                  </td>
                  <td>
                    <div class="inline-checks" style="gap:6px;flex-wrap:wrap;">
                      ${["CONSULTING", "TRAINING", "CERTIFICATION", "TESTING"].filter((a) => (_state.pricingEnabledActivities || []).includes(a)).map((a) => `<label class="check-label" style="font-size:11.5px;"><input type="checkbox" class="org-pkg-act" data-pidx="${idx}" value="${a}" ${(pk.included_activities || []).includes(a) ? "checked" : ""} ${disAttr} /> ${_esc(_ACT_LABELS_VI[a])}</label>`).join("")}
                    </div>
                  </td>
                  <td><input class="org-pkg-steps" data-pidx="${idx}" type="number" min="1" max="20" value="${Number(pk.steps_count || 6)}" style="width:58px;" ${disAttr} /></td>
                  ${editable ? `<td><button type="button" class="btn btn-secondary btn-sm btn-del-org-pkg" data-pidx="${idx}">×</button></td>` : ""}
                </tr>
              `).join("") || `<tr><td colspan="6" class="hint-text">Chưa có gói riêng — hệ thống sẽ dùng gói mặc định theo hoạt động.</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card" style="margin-bottom:12px;">
        <div class="sub-box-header">
          <h4 style="margin:0;">0. Tên gọi Gói dịch vụ theo đặc thù Tổ chức (${_esc(activeOrgCode)})</h4>
        </div>
        <div class="grid-2" style="gap:10px;margin-top:6px;">
          <div class="field"><label for="pkgNameOpt1">Tên Phương án 1 (PA1)</label><input id="pkgNameOpt1" class="pkg-name-input" data-pkgk="option_1_label_vi" type="text" value="${_esc(pkgNaming.option_1_label_vi)}" ${disAttr} /></div>
          <div class="field"><label for="pkgNameOpt2">Tên Phương án 2 (PA2)</label><input id="pkgNameOpt2" class="pkg-name-input" data-pkgk="option_2_label_vi" type="text" value="${_esc(pkgNaming.option_2_label_vi)}" ${disAttr} /></div>
          <div class="field"><label for="pkgNameStd">Tên gói Chuẩn hóa hệ thống (PA2)</label><input id="pkgNameStd" class="pkg-name-input" data-pkgk="standardization_label_vi" type="text" value="${_esc(pkgNaming.standardization_label_vi)}" ${disAttr} /></div>
          <div class="field"><label for="pkgNameTrain">Tên gói Đào tạo &amp; Chuyển giao</label><input id="pkgNameTrain" class="pkg-name-input" data-pkgk="training_package_label_vi" type="text" value="${_esc(pkgNaming.training_package_label_vi)}" ${disAttr} /></div>
          <div class="field"><label for="pkgNameCert">Tên gói Chứng nhận Hệ thống / SP</label><input id="pkgNameCert" class="pkg-name-input" data-pkgk="certification_package_label_vi" type="text" value="${_esc(pkgNaming.certification_package_label_vi)}" ${disAttr} /></div>
          <div class="field"><label for="pkgNameCombo">Tên nhóm Gói Combo</label><input id="pkgNameCombo" class="pkg-name-input" data-pkgk="combo_section_label_vi" type="text" value="${_esc(pkgNaming.combo_section_label_vi)}" ${disAttr} /></div>
        </div>
      </div>

      <div class="card" style="margin-bottom:12px;">
        <div class="sub-box-header" style="flex-wrap:wrap;">
          <div>
            <h4 style="margin:0;">Tỷ giá Vietcombank (USD/VND) &amp; Tham số Chung</h4>
            <p class="hint-text" style="margin:2px 0 0;">
              1 USD = <strong>${_esc(_fmtVnd(fxInfo.sell || 25940))}</strong> (Bán ra) • Mua CK: ${_esc(_fmtVnd(fxInfo.buy_transfer || 25560))} • Nguồn: <code>${_esc(fxInfo.source || "FALLBACK_OFFLINE")}</code> (${_esc(fxInfo.vcb_updated_at || "Tham chiếu")})
            </p>
          </div>
          <div class="inline-checks" style="gap:8px;">
            <select id="prcDisplayMode" class="studio-select">
              <option value="BOTH" ${_state.pricingDisplayMode === "BOTH" ? "selected" : ""}>Hiển thị VND + USD</option>
              <option value="VND" ${_state.pricingDisplayMode === "VND" ? "selected" : ""}>Chỉ VND</option>
              <option value="USD" ${_state.pricingDisplayMode === "USD" ? "selected" : ""}>Chỉ USD</option>
            </select>
            <button type="button" id="btnRefreshVcb" class="btn btn-secondary btn-sm">Cập nhật tỷ giá VCB</button>
          </div>
        </div>
        <div class="grid-3" style="gap:10px;margin-top:8px;">
          <div class="field"><label>VAT (%)</label><input id="prcVat" type="number" min="0" max="20" value="${Number(cat.vat_rate_percent ?? 5)}" ${disAttr} /></div>
          <div class="field"><label>Hệ số IMS (từ tiêu chuẩn 2)</label><input id="prcIms" type="number" step="0.05" min="0.2" max="1" value="${Number(cat.ims_additional_standard_factor ?? 0.6)}" ${disAttr} /></div>
          <div class="field"><label>Phí dấu IAF mặc định (VND)</label><input id="prcIafDef" type="text" value="${_esc(_fmtVndNum(iafCfg.default_fee_per_mark ?? 6000000))}" ${disAttr} /></div>
          <div class="field"><label>Multi-site + % Chứng nhận</label><input id="prcMsCert" type="number" min="0" max="100" value="${Number(msCfg.additional_site_cert_fee_percent ?? 30)}" ${disAttr} /></div>
          <div class="field"><label>Multi-site + % Giám sát/năm</label><input id="prcMsSurv" type="number" min="0" max="100" value="${Number(msCfg.additional_site_surveillance_percent ?? 25)}" ${disAttr} /></div>
          <div class="field"><label>Multi-site cố định (0 = dùng %)</label><input id="prcMsFix" type="text" value="${_esc(_fmtVndNum(msCfg.additional_site_cert_fixed_fee ?? 0))}" ${disAttr} /></div>
        </div>
      </div>

      <div class="card" style="margin-bottom:12px;${((_state.pricingEnabledActivities || []).includes("TRAINING") || (_state.pricingEnabledActivities || []).includes("CONSULTING")) ? "" : "display:none;"}">
        <div class="sub-box-header">
          <h4 style="margin:0;">1. Khung Phân bổ Mandays 4×7 &amp; Chuẩn hóa PA2 (${editable ? "Admin chỉnh sửa" : "Chỉ đọc"})</h4>
        </div>
        <div class="table-scroll data-table-scroll">
          <table class="data-table">
            <thead>
              <tr>
                <th>Quy mô</th><th>Quy trình</th><th>Nhận thức</th><th>Áp dụng</th><th>ĐGNB / NN</th><th>Tổng MD</th><th>Đơn giá/MD</th><th>Gói ĐT PA1</th><th>Chuẩn hóa PA2</th>
              </tr>
            </thead>
            <tbody>${trainRows}</tbody>
          </table>
        </div>
      </div>

      <div class="card" style="margin-bottom:12px;${(_state.pricingEnabledActivities || []).includes("CERTIFICATION") ? "" : "display:none;"}">
        <div class="sub-box-header">
          <h4 style="margin:0;">2. Ma trận Giá Chứng nhận, Dấu IAF &amp; Giám sát theo từng ISO (${isos.length} chuẩn × 4 quy mô)</h4>
          ${editable ? `<button type="button" id="btnAddIsoCol" class="btn btn-secondary btn-sm">+ Thêm cột ISO</button>` : ""}
        </div>
        <div class="table-scroll data-table-scroll">
          <table class="data-table">
            <thead><tr><th>Quy mô</th>${isoHeaders}</tr></thead>
            <tbody>${isoMatrixRows}</tbody>
          </table>
        </div>
      </div>

      <div class="grid-2" style="gap:12px;align-items:start;">
        <div class="card">
          <div class="sub-box-header">
            <h4 style="margin:0;">3. Gói Combo (${combos.length})</h4>
            ${editable ? `<button type="button" id="btnAddCombo" class="btn btn-secondary btn-sm">+ Thêm Combo</button>` : ""}
          </div>
          <div class="table-scroll data-table-scroll">
            <table class="data-table">
              <thead><tr><th>Mã</th><th>Tên Combo</th><th>Giảm %</th><th>Miễn IAF</th>${editable ? "<th></th>" : ""}</tr></thead>
              <tbody>${comboRows}</tbody>
            </table>
          </div>
        </div>

        <div class="card">
          <div class="sub-box-header">
            <h4 style="margin:0;">4. Chính sách Chiết khấu &amp; Dịch vụ Sản phẩm</h4>
            ${editable ? `<button type="button" id="btnAddDiscount" class="btn btn-secondary btn-sm">+ Thêm Chiết khấu</button>` : ""}
          </div>
          <div class="table-scroll data-table-scroll" style="margin-bottom:10px;">
            <table class="data-table">
              <thead><tr><th>Mã</th><th>Tên chính sách</th><th>%</th>${editable ? "<th></th>" : ""}</tr></thead>
              <tbody>${discRows}</tbody>
            </table>
          </div>
          <div class="table-scroll data-table-scroll">
            <table class="data-table">
              <thead><tr><th>Dịch vụ sản phẩm (TCCS/QCVN/OCOP/Layout)</th><th>Nhóm</th><th>Đơn giá</th><th>Đơn vị</th></tr></thead>
              <tbody>${psRows}</tbody>
            </table>
          </div>
        </div>
      </div>

      ${
        editable
          ? `<div class="card" style="margin-top:12px;">
              <div class="sub-box-header">
                <h4 style="margin:0;">Lưu Bảng giá Khung &amp; Ghi Nhật ký Audit</h4>
                <button type="button" id="btnSavePricing" class="btn btn-primary btn-sm">Lưu Bảng giá &amp; Ghi Audit</button>
              </div>
              <div class="field"><label for="prcAuditReason">Lý do điều chỉnh</label><input id="prcAuditReason" type="text" value="Cập nhật bảng giá khung từ Web Sales Studio" /></div>
              <div id="salesPricingStatus" class="hint-text" style="margin-top:6px;"></div>
            </div>`
          : ""
      }

      ${approvalHtml}

      <div class="card" style="margin-top:12px;">
        <h4 style="margin:0 0 8px;">Nhật ký Điều chỉnh Giá Khung (Pricing Audit Log)</h4>
        <div class="table-scroll data-table-scroll">
          <table class="data-table">
            <thead><tr><th>Thời gian</th><th>Mã Audit</th><th>Người sửa</th><th>Lý do</th></tr></thead>
            <tbody>${auditRows || `<tr><td colspan="4" class="hint-text">Chưa có lịch sử điều chỉnh bảng giá.</td></tr>`}</tbody>
          </table>
        </div>
      </div>
    `;

    document.getElementById("prcDisplayMode")?.addEventListener("change", (e) => {
      _state.pricingDisplayMode = e.target.value;
      _renderPricing(body);
    });

    document.getElementById("btnRefreshVcb")?.addEventListener("click", async () => {
      try {
        const fx = await window.api("/api/v1/sales/exchange-rate/usd?force_refresh=true");
        _state.vcbRate = fx.rate || fx;
        _renderShell();
      } catch (err) {
        const st = document.getElementById("salesPricingStatus");
        if (st) st.textContent = `Lỗi cập nhật VCB: ${err.message}`;
      }
    });

    if (editable) {
      document.getElementById("prcVat")?.addEventListener("change", (e) => { cat.vat_rate_percent = Number(e.target.value || 5); });
      document.getElementById("prcIms")?.addEventListener("change", (e) => { cat.ims_additional_standard_factor = Number(e.target.value || 0.6); });
      document.getElementById("prcIafDef")?.addEventListener("change", (e) => {
        cat.iaf_config = cat.iaf_config || {};
        cat.iaf_config.default_fee_per_mark = _parseVndText(e.target.value);
        _renderPricing(body);
      });
      document.getElementById("prcMsCert")?.addEventListener("change", (e) => {
        cat.multi_site_config = cat.multi_site_config || {};
        cat.multi_site_config.additional_site_cert_fee_percent = Number(e.target.value || 0);
      });
      document.getElementById("prcMsSurv")?.addEventListener("change", (e) => {
        cat.multi_site_config = cat.multi_site_config || {};
        cat.multi_site_config.additional_site_surveillance_percent = Number(e.target.value || 0);
      });
      document.getElementById("prcMsFix")?.addEventListener("change", (e) => {
        cat.multi_site_config = cat.multi_site_config || {};
        cat.multi_site_config.additional_site_cert_fixed_fee = _parseVndText(e.target.value);
      });

      body.querySelectorAll(".prc-md").forEach((el) => {
        el.onchange = () => {
          const sc = el.dataset.sc;
          cat.base_training_schedule[sc].training_mandays_breakdown[el.dataset.k] = Number(el.value || 0);
          _renderPricing(body);
        };
      });
      body.querySelectorAll(".prc-retail").forEach((el) => {
        el.onchange = () => {
          cat.base_training_schedule[el.dataset.sc].training_retail_rate = _parseVndText(el.value);
          _renderPricing(body);
        };
      });
      body.querySelectorAll(".prc-stdfee").forEach((el) => {
        el.onchange = () => {
          cat.base_training_schedule[el.dataset.sc].system_standardization_fee = _parseVndText(el.value, true);
          _renderPricing(body);
        };
      });

      body.querySelectorAll(".iso-label").forEach((el) => {
        el.onchange = () => { isos[Number(el.dataset.idx)].short_label = el.value; };
      });
      body.querySelectorAll(".iso-code").forEach((el) => {
        el.onchange = () => { isos[Number(el.dataset.idx)].code = el.value; };
      });
      body.querySelectorAll(".iso-rate").forEach((el) => {
        el.onchange = () => {
          isos[Number(el.dataset.idx)].training_retail_rate = _parseVndText(el.value);
          _renderPricing(body);
        };
      });
      body.querySelectorAll(".iso-iaf-chk").forEach((el) => {
        el.onchange = () => {
          const iso = isos[Number(el.dataset.idx)];
          const defFee = Number(cat.iaf_config?.default_fee_per_mark || 6000000);
          iso.iaf_eligible = el.checked;
          iso.iaf_fee_per_mark = el.checked ? (Number(iso.iaf_fee_per_mark || 0) > 0 ? iso.iaf_fee_per_mark : defFee) : 0;
          _renderPricing(body);
        };
      });
      body.querySelectorAll(".iso-iaf-fee").forEach((el) => {
        el.onchange = () => { isos[Number(el.dataset.idx)].iaf_fee_per_mark = _parseVndText(el.value); };
      });
      body.querySelectorAll(".iso-cell-cn").forEach((el) => {
        el.onchange = () => {
          const iso = isos[Number(el.dataset.idx)];
          iso.scales = iso.scales || {};
          iso.scales[el.dataset.sc] = iso.scales[el.dataset.sc] || {};
          iso.scales[el.dataset.sc].certification_fee = _parseVndText(el.value);
          _renderPricing(body);
        };
      });
      body.querySelectorAll(".iso-cell-gs").forEach((el) => {
        el.onchange = () => {
          const iso = isos[Number(el.dataset.idx)];
          iso.scales = iso.scales || {};
          iso.scales[el.dataset.sc] = iso.scales[el.dataset.sc] || {};
          iso.scales[el.dataset.sc].annual_surveillance_fee = _parseVndText(el.value);
          _renderPricing(body);
        };
      });
      body.querySelectorAll(".btn-iso-del").forEach((el) => {
        el.onclick = () => {
          isos.splice(Number(el.dataset.idx), 1);
          _renderPricing(body);
        };
      });
      document.getElementById("btnAddIsoCol")?.addEventListener("click", () => {
        const defFee = Number(cat.iaf_config?.default_fee_per_mark || 6000000);
        cat.iso_pricing_matrix = isos;
        isos.push({
          code: "ISO MỚI",
          short_label: "ISO Mới",
          name: "Hệ thống Quản lý mới",
          training_retail_rate: 6000000,
          iaf_eligible: true,
          iaf_fee_per_mark: defFee,
          iaf_accredited_categories: [],
          scales: {
            SMALL: { certification_fee: 15000000, iaf_fee: defFee, annual_surveillance_fee: 7000000 },
            SMALL_TO_MEDIUM: { certification_fee: 20000000, iaf_fee: defFee, annual_surveillance_fee: 9000000 },
            MEDIUM_TO_LARGE: { certification_fee: 28000000, iaf_fee: defFee, annual_surveillance_fee: 12000000 },
            LARGE: { certification_fee: 38000000, iaf_fee: defFee, annual_surveillance_fee: 16000000 },
          },
        });
        _renderPricing(body);
      });

      body.querySelectorAll(".cmb-code").forEach((el) => { el.onchange = () => { combos[Number(el.dataset.idx)].code = el.value; }; });
      body.querySelectorAll(".cmb-name").forEach((el) => { el.onchange = () => { combos[Number(el.dataset.idx)].name = el.value; }; });
      body.querySelectorAll(".cmb-disc").forEach((el) => { el.onchange = () => { combos[Number(el.dataset.idx)].discount_percent = Number(el.value || 0); }; });
      body.querySelectorAll(".cmb-iaf").forEach((el) => { el.onchange = () => { combos[Number(el.dataset.idx)].free_iaf_fee = el.checked; }; });
      body.querySelectorAll(".btn-cmb-del").forEach((el) => {
        el.onclick = () => { combos.splice(Number(el.dataset.idx), 1); _renderPricing(body); };
      });
      document.getElementById("btnAddCombo")?.addEventListener("click", () => {
        cat.combos = combos;
        combos.push({
          code: `COMBO_NEW_${combos.length + 1}`,
          name: "Gói Combo mới",
          applicable_options: ["OPTION_1_INTENSIVE", "OPTION_2_BASIC", "COMPARE_BOTH"],
          discount_percent: 10,
          free_iaf_fee: false,
          min_standards: 1,
        });
        _renderPricing(body);
      });

      body.querySelectorAll(".dsc-code").forEach((el) => { el.onchange = () => { discounts[Number(el.dataset.idx)].code = el.value; }; });
      body.querySelectorAll(".dsc-name").forEach((el) => { el.onchange = () => { discounts[Number(el.dataset.idx)].name = el.value; }; });
      body.querySelectorAll(".dsc-pct").forEach((el) => { el.onchange = () => { discounts[Number(el.dataset.idx)].percent = Number(el.value || 0); }; });
      body.querySelectorAll(".btn-dsc-del").forEach((el) => {
        el.onclick = () => { discounts.splice(Number(el.dataset.idx), 1); _renderPricing(body); };
      });
      document.getElementById("btnAddDiscount")?.addEventListener("click", () => {
        cat.discounts = discounts;
        discounts.push({ code: `DISC_${discounts.length + 1}`, name: "Chính sách chiết khấu mới", percent: 5, max_sales_authority: true });
        _renderPricing(body);
      });

      body.querySelectorAll(".ps-name").forEach((el) => { el.onchange = () => { pServices[Number(el.dataset.idx)].name = el.value; }; });
      body.querySelectorAll(".ps-price").forEach((el) => {
        el.onchange = () => { pServices[Number(el.dataset.idx)].unit_price = _parseVndText(el.value); _renderPricing(body); };
      });
      body.querySelectorAll(".ps-unit").forEach((el) => { el.onchange = () => { pServices[Number(el.dataset.idx)].unit_label = el.value; }; });

      body.querySelectorAll(".pkg-name-input").forEach((el) => {
        el.onchange = () => {
          _state.pricingPackageNaming = Object.assign(_defaultPkgNaming(), _state.pricingPackageNaming || {});
          _state.pricingPackageNaming[el.dataset.pkgk] = el.value.trim();
          cat.package_naming = _state.pricingPackageNaming;
        };
      });

      document.getElementById("btnJumpCrmPricing")?.addEventListener("click", () => {
        if (window.ISOCrmUI && typeof window.ISOCrmUI.openCrmView === "function") {
          window.ISOCrmUI.openCrmView("pricing");
        }
      });

      document.getElementById("curPrcOrgType")?.addEventListener("change", (e) => {
        _state.pricingOrgType = String(e.target.value || "CERT_BODY");
        const defs = _DEFAULT_ACTS_BY_TYPE[_state.pricingOrgType];
        if (defs) _state.pricingEnabledActivities = defs.slice();
        _renderPricing(body);
      });
      body.querySelectorAll(".cur-org-act-chk").forEach((chk) => {
        chk.onchange = () => {
          const picked = Array.from(body.querySelectorAll(".cur-org-act-chk:checked")).map((c) => c.value);
          if (!picked.length) {
            chk.checked = true;
            return;
          }
          _state.pricingEnabledActivities = picked;
          _renderPricing(body);
        };
      });
      body.querySelectorAll(".org-brand-inp").forEach((inp) => {
        inp.onchange = () => {
          _state.pricingBranding = Object.assign({}, _state.pricingBranding || {});
          _state.pricingBranding[inp.dataset.brk] = inp.value.trim();
        };
      });
      document.getElementById("btnAddOrgPackage")?.addEventListener("click", () => {
        _state.pricingPackages = Array.isArray(_state.pricingPackages) ? _state.pricingPackages : [];
        const n = _state.pricingPackages.length + 1;
        const acts = (_state.pricingEnabledActivities || ["CONSULTING"]).slice();
        _state.pricingPackages.push({
          package_code: `PKG_${n}`,
          label_vi: `Gói dịch vụ ${n}`,
          description_vi: "",
          included_activities: acts,
          pricing_mode: acts.includes("TRAINING") ? "MANDAYS_TRAINING" : (acts.includes("CERTIFICATION") && !acts.includes("CONSULTING") ? "CERTIFICATION_ONLY" : "STANDARDIZATION_FLAT"),
          steps_count: 6,
          is_default: n === 1,
          is_active: true,
        });
        _renderPricing(body);
      });
      body.querySelectorAll(".btn-del-org-pkg").forEach((btn) => {
        btn.onclick = () => {
          const idx = Number(btn.dataset.pidx);
          if ((_state.pricingPackages || []).length <= 1) return;
          _state.pricingPackages.splice(idx, 1);
          _renderPricing(body);
        };
      });
      body.querySelectorAll(".org-pkg-code").forEach((el) => { el.onchange = () => { _state.pricingPackages[Number(el.dataset.pidx)].package_code = el.value.trim().toUpperCase(); }; });
      body.querySelectorAll(".org-pkg-label").forEach((el) => { el.onchange = () => { _state.pricingPackages[Number(el.dataset.pidx)].label_vi = el.value.trim(); }; });
      body.querySelectorAll(".org-pkg-mode").forEach((el) => { el.onchange = () => { _state.pricingPackages[Number(el.dataset.pidx)].pricing_mode = el.value; }; });
      body.querySelectorAll(".org-pkg-steps").forEach((el) => { el.onchange = () => { _state.pricingPackages[Number(el.dataset.pidx)].steps_count = Math.max(1, Number(el.value || 6)); }; });
      body.querySelectorAll(".org-pkg-act").forEach((el) => {
        el.onchange = () => {
          const idx = Number(el.dataset.pidx);
          const pk = _state.pricingPackages[idx];
          const picked = Array.from(body.querySelectorAll(`.org-pkg-act[data-pidx="${idx}"]:checked`)).map((c) => c.value);
          if (!picked.length) { el.checked = true; return; }
          pk.included_activities = picked;
        };
      });

      document.getElementById("newPrcOrgType")?.addEventListener("change", (e) => {
        const defs = _DEFAULT_ACTS_BY_TYPE[String(e.target.value || "CERT_BODY")] || ["CONSULTING", "TRAINING", "CERTIFICATION"];
        body.querySelectorAll(".new-org-act-chk").forEach((c) => { c.checked = defs.includes(c.value); });
      });

      document.getElementById("salesPricingOrgSelect")?.addEventListener("change", async (e) => {
        const nextOrg = String(e.target.value || "ISOCERT").trim().toUpperCase();
        try {
          await _loadOrgPricingCatalog(nextOrg);
          _renderPricing(body);
        } catch (err) {
          alert(`Không tải được bảng giá ${nextOrg}: ${err.message}`);
        }
      });

      document.getElementById("btnToggleAddPricingOrg")?.addEventListener("click", () => {
        _state.pricingAddOrgOpen = !_state.pricingAddOrgOpen;
        _renderPricing(body);
      });
      document.getElementById("btnCancelAddPricingOrg")?.addEventListener("click", () => {
        _state.pricingAddOrgOpen = false;
        _renderPricing(body);
      });
      document.getElementById("btnConfirmAddPricingOrg")?.addEventListener("click", async () => {
        const stAdd = document.getElementById("addPricingOrgStatus");
        const orgCode = String(document.getElementById("newPrcOrgCode")?.value || "").trim().toUpperCase();
        const orgName = String(document.getElementById("newPrcOrgName")?.value || "").trim();
        const orgType = String(document.getElementById("newPrcOrgType")?.value || "CERT_BODY");
        const cloneFrom = String(document.getElementById("newPrcCloneFrom")?.value || "ISOCERT");
        const newActs = Array.from(body.querySelectorAll(".new-org-act-chk:checked")).map((c) => c.value);
        if (!orgCode || !orgName) {
          if (stAdd) stAdd.textContent = "Vui lòng nhập đầy đủ Mã tổ chức và Tên tổ chức.";
          return;
        }
        if (stAdd) stAdd.textContent = `Đang khởi tạo bảng giá cho ${orgCode}...`;
        try {
          const res = await window.api("/api/v1/sales/pricing-catalog/orgs", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ org_code: orgCode, org_name: orgName, org_type: orgType, clone_from_org: cloneFrom, enabled_activities: newActs.length ? newActs : undefined }),
          });
          _state.pricingAddOrgOpen = false;
          await _loadOrgPricingCatalog(res.org_code || orgCode);
          _renderPricing(body);
          const st2 = document.getElementById("salesPricingStatus");
          if (st2) st2.textContent = `Đã tạo & mở bảng giá tổ chức ${res.org_code || orgCode} (đồng bộ ${res.synced_items || 0} mục sang CRM Pricing).`;
        } catch (err) {
          if (stAdd) stAdd.textContent = `Lỗi tạo tổ chức: ${err.message}`;
        }
      });

      document.getElementById("btnSavePricing")?.addEventListener("click", async () => {
        const st = document.getElementById("salesPricingStatus");
        const curOrg = String(_state.pricingOrgCode || "ISOCERT").toUpperCase();
        st.textContent = `Đang lưu bảng giá ${curOrg} & ghi Audit Log...`;
        try {
          const reason = document.getElementById("prcAuditReason")?.value?.trim() || `Cập nhật bảng giá ${curOrg} từ Web Sales Studio`;
          const curNaming = Object.assign(_defaultPkgNaming(), _state.pricingPackageNaming || {});
          body.querySelectorAll(".pkg-name-input").forEach((el) => {
            curNaming[el.dataset.pkgk] = el.value.trim() || curNaming[el.dataset.pkgk];
          });
          cat.package_naming = curNaming;
          const res = await window.api("/api/v1/sales/pricing-catalog", {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              org_code: curOrg,
              org_name: _state.pricingOrgName || curOrg,
              org_type: _state.pricingOrgType || "CERT_BODY",
              enabled_activities: _state.pricingEnabledActivities,
              packages: _state.pricingPackages,
              branding: _state.pricingBranding,
              package_naming: curNaming,
              catalog: cat,
              reason,
            }),
          });
          _state.pricingCatalog = res.catalog || cat;
          _state.pricingPackageNaming = res.package_naming || curNaming;
          await _loadOrgPricingCatalog(curOrg);
          _renderPricing(body);
          const st2 = document.getElementById("salesPricingStatus");
          if (st2) st2.textContent = `Đã lưu bảng giá cho tổ chức ${curOrg} (Audit: ${res.audit_id || "OK"} • Đồng bộ CRM: ${res.synced_items || 0} mục).`;
        } catch (err) {
          st.textContent = `Lỗi lưu bảng giá: ${err.message}`;
        }
      });

      document.getElementById("btnRefreshApprovals")?.addEventListener("click", async () => {
        await loadSalesData();
        _renderPricing(body);
      });

      body.querySelectorAll(".btn-da-rev").forEach((b) => {
        b.onclick = async () => {
          await window.api(`/api/v1/sales/discount-approvals/${encodeURIComponent(b.dataset.aid)}/review`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ decision: b.dataset.dec, note: "Duyệt qua Sales Studio" }),
          });
          await loadSalesData();
          _renderPricing(body);
        };
      });
    }
  }

  // =========================================================================
  // SUB-TAB 5: MEMORY FACTS & DUAL-TRACK SALES RAG KNOWLEDGE BASE
  // =========================================================================
  function _renderKnowledge(body) {
    const isAdmin = _isAdmin();
    const s = _state.activeSession;
    const defaultCkey = s?.company_key || "GENERAL-SALES";
    const defaultCname = s?.customer_profile?.company_name || "Ghi nhớ chung toàn đội Sales";

    const memRows = (_state.memoryFacts || [])
      .map(
        (m) => `<tr>
          <td><strong>${_esc(m.company_name || m.company_key || "")}</strong><div class="hint-text"><code>${_esc(m.company_key || "")}</code></div></td>
          <td><span class="pill pill-info">${_esc(m.category || "GENERAL")}</span></td>
          <td>${_esc(m.fact || "")}</td>
          <td><span class="hint-text">${_esc(String(m.created_at || "").slice(0, 16).replace("T", " "))}</span></td>
        </tr>`
      )
      .join("");

    const hsHits = Array.isArray(_state.ragSearchHsHits) ? _state.ragSearchHsHits : [];
    const kbHits = Array.isArray(_state.ragSearchHits) ? _state.ragSearchHits : [];
    const ragMemHits = Array.isArray(_state.ragSearchMemoryFacts) ? _state.ragSearchMemoryFacts : [];

    const hsSectionHtml = hsHits.length
      ? `<div style="margin-bottom:10px;">
          <div class="sub-box-title">Mã HS FTS5 (${hsHits.length})</div>
          <div class="table-scroll data-table-scroll">
            <table class="data-table">
              <thead><tr><th>Nhóm / Tiêu đề</th><th>Chương</th><th>Mã HS</th><th>Điểm</th><th>Nội dung</th></tr></thead>
              <tbody>${hsHits
                .map(
                  (h) => `<tr>
                    <td><strong>${_esc(h.title || "HS Catalog")}</strong></td>
                    <td>${_esc(h.chapter || "—")}</td>
                    <td><code>${_esc(h.hs_code || "—")}</code></td>
                    <td>${Number(h.score || 0).toFixed(3)}</td>
                    <td><span class="hint-text" style="white-space:pre-wrap;">${_esc(h.content || "")}</span></td>
                  </tr>`
                )
                .join("")}</tbody>
            </table>
          </div>
        </div>`
      : "";

    const kbSectionHtml = kbHits.length
      ? `<div style="margin-bottom:10px;">
          <div class="sub-box-title">Kho Tri Thức RAG (${kbHits.length})</div>
          ${kbHits
            .map(
              (h) => `<div class="sub-box" style="margin:6px 0;">
                <div class="sub-box-header" style="margin-bottom:4px;">
                  <strong>${_esc(h.title || h.source_file || "Tài liệu RAG")}</strong>
                  <span class="pill pill-info">${_esc(h.source_type || h.bucket || "RAG")} • ${Number(h.score || 0).toFixed(3)}</span>
                </div>
                <div class="hint-text" style="white-space:pre-wrap;">${_esc(h.content || "")}</div>
              </div>`
            )
            .join("")}
        </div>`
      : "";

    const memSearchSectionHtml = ragMemHits.length
      ? `<div style="margin-bottom:10px;">
          <div class="sub-box-title">Ký ức CRM Liên quan (${ragMemHits.length})</div>
          <div class="table-scroll data-table-scroll">
            <table class="data-table">
              <thead><tr><th>Doanh nghiệp</th><th>Loại</th><th>Nội dung ghi nhớ</th><th>Thời gian</th></tr></thead>
              <tbody>${ragMemHits
                .map(
                  (m) => `<tr>
                    <td><strong>${_esc(m.company_name || m.company_key || "")}</strong><div class="hint-text"><code>${_esc(m.company_key || "")}</code></div></td>
                    <td><span class="pill pill-info">${_esc(m.category || "GENERAL")}</span></td>
                    <td>${_esc(m.fact || "")}</td>
                    <td><span class="hint-text">${_esc(String(m.created_at || "").slice(0, 16).replace("T", " "))}</span></td>
                  </tr>`
                )
                .join("")}</tbody>
            </table>
          </div>
        </div>`
      : "";

    const ragHitsHtml =
      hsSectionHtml || kbSectionHtml || memSearchSectionHtml
        ? `${hsSectionHtml}${kbSectionHtml}${memSearchSectionHtml}`
        : _state.ragSearchQueried
          ? `<p class="hint-text">Không tìm thấy kết quả phù hợp trong HS FTS5, Kho tri thức RAG hoặc Ký ức CRM.</p>`
          : `<p class="hint-text">Nhập từ khóa để tra cứu song song HS FTS5, Kho tri thức Sales &amp; Ký ức CRM.</p>`;

    const scanRows = (_state.ragScanResult?.results || _state.ragScanResult?.files || [])
      .map((r) => {
        const errs = Array.isArray(r.errors) ? r.errors : [];
        const warns = Array.isArray(r.warnings) ? r.warnings : [];
        const ok = r.passed !== undefined ? r.passed : errs.length === 0;
        return `<tr>
          <td><strong>${_esc(r.filename || r.source_file || "")}</strong></td>
          <td><code>${_esc(r.bucket_id || r.bucket || "—")}</code></td>
          <td>${Number(r.chunks_count ?? r.rag_chunks_count ?? r.chunk_count ?? 0)}</td>
          <td><span class="pill ${ok ? "pill-ok" : "pill-danger"}">${ok ? "PASS" : "FAIL"}</span></td>
          <td><span class="hint-text">${_esc([...errs, ...warns].join("; ") || "Đạt chuẩn NFC / RAG")}</span></td>
        </tr>`;
      })
      .join("");

    const adminUploadHtml = isAdmin
      ? `<div class="card" style="margin-bottom:12px;">
          <div class="sub-box-header">
            <h4 style="margin:0;">Nạp tài liệu Word / Excel / PDF scan / Ảnh scan / MD / HTML vào Kho Tri Thức Sales (Admin)</h4>
            <button type="button" id="btnScanSalesRagDocs" class="btn btn-secondary btn-sm">Quét kiểm tra tệp Sales KB</button>
          </div>
          <p class="hint-text">Chỉ nạp vào 2 kho được phép: <code>kb_sales_playbook</code> hoặc <code>kb_org_products</code>. Bản PDF scan &amp; ảnh scan được tự động quét đủ 100% trang qua công cụ ngoài <code>tesseract_ocr_mcp</code>.</p>
          <form id="salesRagUploadForm" class="grid-3" style="gap:10px;align-items:end;">
            <div class="field"><label for="sRagFile">Chọn tệp (.docx, .doc, .xlsx, .xls, .pdf, .png, .jpg, .tif, .md, .html, .txt) *</label><input id="sRagFile" type="file" accept=".docx,.doc,.xlsx,.xls,.pdf,.png,.jpg,.jpeg,.webp,.bmp,.tif,.tiff,.md,.html,.htm,.txt" required /></div>
            <div class="field"><label for="sRagBucket">Kho RAG đích *</label>
              <select id="sRagBucket">
                <option value="kb_sales_playbook">kb_sales_playbook (Kịch bản &amp; Playbook Sales)</option>
                <option value="kb_org_products">kb_org_products (Sản phẩm &amp; Hồ sơ DN)</option>
              </select>
            </div>
            <div class="field"><label for="sRagTitle">Tiêu đề tài liệu (tùy chọn)</label><input id="sRagTitle" type="text" placeholder="VD: Quy trình chứng nhận VietGAP 2026" /></div>
            <div class="field"><label for="sRagType">Loại tài liệu (tùy chọn)</label><input id="sRagType" type="text" placeholder="LEGAL_REGULATION / SALES_PLAYBOOK..." /></div>
            <div class="field"><label for="sRagGroups">Nhóm ngành (tùy chọn)</label><input id="sRagGroups" type="text" placeholder="all hoặc thuc_pham,nong_nghiep" /></div>
            <div class="field"><button type="submit" class="btn btn-primary">Chuẩn hóa &amp; Nạp vào Sales KB</button></div>
          </form>
          <div id="sRagUploadStatus" class="hint-text" style="margin-top:6px;"></div>
          ${
            _state.ragScanResult
              ? `<div class="table-scroll data-table-scroll" style="margin-top:8px;max-height:240px;">
                  <table class="data-table">
                    <thead><tr><th>Tệp</th><th>Kho</th><th>Chunks</th><th>Trạng thái</th><th>Chi tiết</th></tr></thead>
                    <tbody>${scanRows || `<tr><td colspan="5" class="hint-text">Không có tệp nào.</td></tr>`}</tbody>
                  </table>
                </div>`
              : ""
          }
        </div>`
      : "";

    body.innerHTML = `
      ${adminUploadHtml}
      <div class="grid-2" style="gap:12px;align-items:start;">
        <div class="card">
          <h4 style="margin:0 0 8px;">Tra cứu Dual-Track Sales RAG (HS FTS5 + Kho Tri Thức)</h4>
          <div class="inline-checks" style="gap:8px;margin-bottom:10px;">
            <input id="sRagSearchInput" type="text" style="flex:1;" placeholder="VD: chè sen, hợp quy VLXD, giá khung quy mô nhỏ..." />
            <button type="button" id="btnRunSalesRagSearch" class="btn btn-primary btn-sm">Tìm kiếm RAG</button>
          </div>
          <div id="sRagSearchResults" style="max-height:420px;overflow-y:auto;">${ragHitsHtml}</div>
        </div>

        <div class="card">
          <div class="sub-box-header">
            <h4 style="margin:0;">Ký ức CRM Dài hạn (Memory Facts)</h4>
            <button type="button" id="btnRefreshMemFacts" class="btn btn-secondary btn-sm">Làm mới</button>
          </div>
          <form id="salesMemFactForm" style="margin-bottom:10px;">
            <div class="grid-3" style="gap:8px;">
              <div class="field"><label for="sMemCkey">Mã DN (Company Key)</label><input id="sMemCkey" type="text" value="${_esc(defaultCkey)}" required /></div>
              <div class="field"><label for="sMemCname">Tên DN</label><input id="sMemCname" type="text" value="${_esc(defaultCname)}" required /></div>
              <div class="field"><label for="sMemCat">Phân loại</label>
                <select id="sMemCat">
                  <option value="PREFERENCE">PREFERENCE</option>
                  <option value="REQUIREMENT">REQUIREMENT</option>
                  <option value="PRICING">PRICING</option>
                  <option value="CONTRACT">CONTRACT</option>
                  <option value="PROJECT">PROJECT</option>
                  <option value="GENERAL">GENERAL</option>
                </select>
              </div>
            </div>
            <div class="inline-checks" style="gap:8px;margin-top:6px;">
              <input id="sMemText" type="text" style="flex:1;" placeholder="Ghi nhớ mới cho doanh nghiệp..." required />
              <button type="submit" class="btn btn-success btn-sm">Lưu Ký ức</button>
            </div>
          </form>
          <div id="sMemStatus" class="hint-text"></div>
          <div class="table-scroll data-table-scroll" style="max-height:360px;">
            <table class="data-table">
              <thead><tr><th>Doanh nghiệp</th><th>Loại</th><th>Nội dung ghi nhớ</th><th>Thời gian</th></tr></thead>
              <tbody>${memRows || `<tr><td colspan="4" class="hint-text">Chưa có ký ức CRM Sales nào.</td></tr>`}</tbody>
            </table>
          </div>
        </div>
      </div>
    `;

    document.getElementById("btnRefreshMemFacts")?.addEventListener("click", async () => {
      await loadKnowledgeAndMemoryData();
      _renderKnowledge(body);
    });

    document.getElementById("salesMemFactForm")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const st = document.getElementById("sMemStatus");
      st.textContent = "Đang lưu ký ức CRM...";
      try {
        await window.api("/api/v1/sales/memory/facts", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            company_key: document.getElementById("sMemCkey").value.trim(),
            company_name: document.getElementById("sMemCname").value.trim(),
            category: document.getElementById("sMemCat").value,
            fact: document.getElementById("sMemText").value.trim(),
            session_id: s?.session_id || null,
          }),
        });
        document.getElementById("sMemText").value = "";
        await loadKnowledgeAndMemoryData();
        _renderKnowledge(body);
      } catch (err) {
        st.textContent = `Lỗi lưu ký ức: ${err.message}`;
      }
    });

    const runRag = async () => {
      const q = document.getElementById("sRagSearchInput").value.trim();
      const resBox = document.getElementById("sRagSearchResults");
      if (!q) return;
      resBox.innerHTML = `<p class="hint-text">Đang truy xuất Dual-Track Sales RAG...</p>`;
      try {
        const res = await window.api(
          `/api/v1/sales/rag/search?q=${encodeURIComponent(q)}&company_key=${encodeURIComponent(s?.company_key || "")}&top_k=10`
        );
        _state.ragSearchHsHits = res.hs_hits || [];
        _state.ragSearchHits = res.hits || res.rag_hits || [];
        _state.ragSearchMemoryFacts = res.memory_facts || [];
        _state.ragSearchQueried = true;
        _renderKnowledge(body);
        const inp = document.getElementById("sRagSearchInput");
        if (inp) inp.value = q;
      } catch (err) {
        resBox.innerHTML = `<p class="hint-text" style="color:#f87171;">Lỗi tìm RAG: ${_esc(err.message)}</p>`;
      }
    };
    document.getElementById("btnRunSalesRagSearch")?.addEventListener("click", runRag);
    document.getElementById("sRagSearchInput")?.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        runRag();
      }
    });

    if (isAdmin) {
      document.getElementById("btnScanSalesRagDocs")?.addEventListener("click", async () => {
        const st = document.getElementById("sRagUploadStatus");
        st.textContent = "Đang quét thư mục Sales KB...";
        try {
          _state.ragScanResult = await window.api("/api/v1/sales/rag/docs/scan");
          _renderKnowledge(body);
        } catch (err) {
          st.textContent = `Lỗi quét KB: ${err.message}`;
        }
      });

      document.getElementById("salesRagUploadForm")?.addEventListener("submit", async (e) => {
        e.preventDefault();
        const st = document.getElementById("sRagUploadStatus");
        const file = document.getElementById("sRagFile")?.files?.[0];
        if (!file) return;
        st.textContent = "Đang chuyển đổi tài liệu & nạp vào Kho RAG Sales...";
        try {
          const fd = new FormData();
          fd.append("file", file);
          fd.append("bucket_id", document.getElementById("sRagBucket").value);
          const title = document.getElementById("sRagTitle").value.trim();
          const docType = document.getElementById("sRagType").value.trim();
          const groups = document.getElementById("sRagGroups").value.trim();
          if (title) fd.append("title", title);
          if (docType) fd.append("doc_type", docType);
          if (groups) fd.append("group_keys", groups);
          const res = await window.api("/api/v1/sales/rag/docs/upload", { method: "POST", body: fd });
          st.textContent = `Đã nạp thành công "${res.filename || file.name}" (${res.chunks_ingested ?? res.ingested_chunks ?? 0} chunks) vào ${res.bucket_id || document.getElementById("sRagBucket").value}.`;
          _state.ragScanResult = await window.api("/api/v1/sales/rag/docs/scan").catch(() => _state.ragScanResult);
        } catch (err) {
          st.textContent = `Lỗi nạp tài liệu: ${err.message}`;
        }
      });
    }
  }

  // =========================================================================
  // SUB-TAB 6: ARCHITECTURE, TRACES & GOLDEN EVALS E01-E12 (ADMIN ONLY)
  // =========================================================================
  function _renderTracesAndEvals(body) {
    const kSum = _state.knowledgeSummary || {};
    const traces = _state.traces || [];
    const evalRep = _state.evalReport || null;

    const traceRows = traces
      .map(
        (t) => `<tr>
          <td><code>${_esc(t.session_id || "")}</code></td>
          <td><code>${_esc(t.owner_id || "")}</code></td>
          <td>${_esc(t.workflow_name || "")} / <strong>${_esc(t.node_name || "")}</strong></td>
          <td><span class="pill ${t.status === "ok" ? "pill-ok" : t.status === "blocked" ? "pill-danger" : "pill-warn"}">${_esc(t.status || "")}</span></td>
          <td><code>${_esc(t.provider || "")}</code><div class="hint-text">${_esc(t.model || "")}</div></td>
          <td>${Number(t.latency_ms || 0).toFixed(1)} ms</td>
          <td><span class="hint-text">${_esc(t.output_summary || "")}</span></td>
          <td><span class="hint-text">${_esc(String(t.created_at || "").slice(0, 19).replace("T", " "))}</span></td>
        </tr>`
      )
      .join("");

    const evalRows = (evalRep?.results || [])
      .map(
        (c) => `<tr>
          <td><code>${_esc(c.case_id)}</code></td>
          <td>${_esc(c.layer || "")}</td>
          <td>${_esc(c.description || "")}</td>
          <td><span class="pill ${c.passed ? "pill-ok" : "pill-danger"}">${c.passed ? "PASS" : "FAIL"}</span></td>
          <td>${Number(c.latency_ms || 0).toFixed(1)} ms</td>
          <td><span class="hint-text">${_esc(c.details || "")}</span></td>
        </tr>`
      )
      .join("");

    body.innerHTML = `
      <div class="card" style="margin-bottom:12px;">
        <div class="sub-box-header" style="flex-wrap:wrap;">
          <div>
            <h4 style="margin:0;">Kiến trúc Sales 6 Lớp, Traces &amp; Golden Evals (E01–E12)</h4>
            <p class="hint-text" style="margin:2px 0 0;">Kiểm định end-to-end 8 Agents, RBAC Discount Cap, HS FTS5, VCB FX và 8/8 TCVN 6909:2001.</p>
          </div>
          <div class="inline-checks" style="gap:8px;">
            <button type="button" id="btnLoadTracesTab6" class="btn btn-secondary btn-sm">Tải Traces &amp; Summary</button>
            <button type="button" id="btnRunEvalsTab6" class="btn btn-primary btn-sm">Chạy 12 Golden Evals (E01–E12)</button>
          </div>
        </div>
        <div class="gov-kpi-grid" style="margin-top:8px;">
          <div class="gov-kpi-card"><div class="gov-kpi-val">${Number(kSum.hs_catalog_rows ?? kSum.sales_hs_catalog_count ?? 2424)}</div><div class="gov-kpi-lbl">Mã HS FTS5 Catalog</div></div>
          <div class="gov-kpi-card"><div class="gov-kpi-val">${(_state.sessions || []).length}</div><div class="gov-kpi-lbl">Phiên Sales CRM</div></div>
          <div class="gov-kpi-card"><div class="gov-kpi-val">${traces.length}</div><div class="gov-kpi-lbl">Traces đã nạp</div></div>
          <div class="gov-kpi-card"><div class="gov-kpi-val">${evalRep ? `${evalRep.passed_cases}/${evalRep.total_cases} (${evalRep.accuracy_percent}%)` : "Chưa chạy"}</div><div class="gov-kpi-lbl">Golden Evals E01–E12</div></div>
        </div>
        <div id="salesArchOpsStatus" class="hint-text" style="margin-top:8px;"></div>
      </div>

      ${
        evalRep
          ? `<div class="card" style="margin-bottom:12px;">
              <div class="summary-banner" style="margin-bottom:8px;">
                <strong>Kết quả Golden Evals: ${Number(evalRep.passed_cases || 0)}/${Number(evalRep.total_cases || 0)} PASS (${Number(evalRep.accuracy_percent || 0)}%)</strong>
              </div>
              <div class="table-scroll data-table-scroll">
                <table class="data-table">
                  <thead><tr><th>Mã</th><th>Lớp</th><th>Mô tả kiểm thử</th><th>Kết quả</th><th>Độ trễ</th><th>Chi tiết</th></tr></thead>
                  <tbody>${evalRows}</tbody>
                </table>
              </div>
            </div>`
          : ""
      }

      <div class="card">
        <h4 style="margin:0 0 8px;">Nhật ký Execution Traces (<code>sales_agent_traces</code>)</h4>
        <div class="table-scroll data-table-scroll" style="max-height:420px;">
          <table class="data-table">
            <thead><tr><th>Phiên</th><th>Owner</th><th>Workflow / Node</th><th>Trạng thái</th><th>Provider / Model</th><th>Độ trễ</th><th>Tóm tắt</th><th>Thời gian</th></tr></thead>
            <tbody>${traceRows || `<tr><td colspan="8" class="hint-text">Chưa có trace Sales nào. Nhấn "Tải Traces &amp; Summary" để nạp.</td></tr>`}</tbody>
          </table>
        </div>
      </div>
    `;

    document.getElementById("btnLoadTracesTab6")?.addEventListener("click", async () => {
      const st = document.getElementById("salesArchOpsStatus");
      st.textContent = "Đang tải Traces & Knowledge Summary...";
      try {
        const [trRes, ksRes] = await Promise.all([
          window.api("/api/v1/sales/traces?limit=100"),
          window.api("/api/v1/sales/knowledge/summary").catch(() => null),
        ]);
        _state.traces = trRes.traces || [];
        if (ksRes) _state.knowledgeSummary = ksRes;
        _renderTracesAndEvals(body);
      } catch (err) {
        st.textContent = `Lỗi tải traces: ${err.message}`;
      }
    });

    document.getElementById("btnRunEvalsTab6")?.addEventListener("click", async () => {
      const st = document.getElementById("salesArchOpsStatus");
      st.textContent = "Đang chạy 12 Golden Dataset Evals (E01–E12)...";
      try {
        const data = await window.api("/api/v1/sales/evals/run", { method: "POST" });
        _state.evalReport = data.report || data;
        const trRes = await window.api("/api/v1/sales/traces?limit=100").catch(() => null);
        if (trRes) _state.traces = trRes.traces || [];
        _renderTracesAndEvals(body);
      } catch (err) {
        st.textContent = `Lỗi chạy Golden Evals: ${err.message}`;
      }
    });
  }

  // =========================================================================
  // DATA LOADERS & GLOBAL HOOKS
  // =========================================================================
  async function loadKnowledgeAndMemoryData() {
    if (!_perm("can_use_sales", true)) return;
    const ckey = _state.activeSession?.company_key || "";
    const qs = ckey ? `?company_key=${encodeURIComponent(ckey)}&limit=80` : "?limit=80";
    try {
      const mf = await window.api(`/api/v1/sales/memory/facts${qs}`);
      _state.memoryFacts = mf.facts || (Array.isArray(mf) ? mf : []);
    } catch (_) {}
    if (_isAdmin()) {
      try {
        _state.ragScanResult = await window.api("/api/v1/sales/rag/docs/scan");
      } catch (_) {}
    }
  }

  async function loadSalesData() {
    if (!_perm("can_use_sales", true)) return;
    if (!document.getElementById("salesSubBody")) {
      _renderShell();
    }
    const tasks = [
      window.api("/api/v1/sales/sessions?limit=50").then((r) => { _state.sessions = r.sessions || []; }).catch(() => {}),
      window.api("/api/v1/sales/crm/companies?limit=100").then((r) => { _state.companies = r.companies || []; }).catch(() => {}),
      window.api("/api/v1/sales/exchange-rate/usd").then((r) => { _state.vcbRate = r.rate || r; }).catch(() => {}),
      window.api("/api/v1/sales/knowledge/summary").then((r) => { _state.knowledgeSummary = r; }).catch(() => {}),
      loadKnowledgeAndMemoryData(),
    ];
    if (_isAdmin()) {
      tasks.push(
        window.api("/api/v1/sales/discount-approvals").then((r) => { _state.discountApprovals = r.approvals || []; }).catch(() => {}),
        window.api("/api/v1/sales/traces?limit=100").then((r) => { _state.traces = r.traces || []; }).catch(() => {})
      );
    }
    if (_perm("can_view_pricing_catalog", true)) {
      tasks.push(
        _loadOrgPricingCatalog(_state.pricingOrgCode).catch(() => {})
      );
    }
    await Promise.allSettled(tasks);
    if (_state.subTab !== "demo" && _state.subTab !== "intake") {
      _renderShell();
    } else if (_state.subTab === "intake") {
      const compInp = document.getElementById("sCompanyName");
      const scopeInp = document.getElementById("sScope");
      if ((!compInp || !compInp.value.trim()) && (!scopeInp || !scopeInp.value.trim())) {
        _renderShell();
      }
    }
  }

  window.initSalesConsole = function (principal) {
    _state.principal = principal || null;
    if (principal && principal.organization_code && _state.pricingOrgCode === "ISOCERT" && !_state.pricingCatalog) {
      _state.pricingOrgCode = String(principal.organization_code).trim().toUpperCase();
    }
    const ch = _liveSalesTopoChannel();
    window.ISOLiveTopology?.setChannel("sales_pipeline", ch);
    _renderShell();
  };
  window.openSalesTopology = function (autoOpen = false) {
    _connectSalesTopology(autoOpen);
  };
  window.loadSalesConsoleData = loadSalesData;
})();
