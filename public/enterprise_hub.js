/* Enterprise ISO CRM Hub (4 Pillars: CRM Folders, Knowledge Hub, Multi-Org Capabilities, Multi-Org Pricing)
 * Mounted below #salesConsoleRoot inside Tab 5 (#tab-sales) — keeps 5 top-level tabs intact.
 * Reuses globals from app.js: api(), escapeHtml().
 */
(function () {
  "use strict";

  const _state = {
    subTab: "crm",
    customers: [],
    engagements: [],
    activeTree: null,
    knowledgeHits: [],
    orgs: [],
    capHits: [],
    pricingData: null,
    pricingError: "",
    statusMsg: "",
    mounted: false,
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

  function _safeUrl(raw) {
    const s = String(raw || "").trim();
    return s.startsWith("https://") || s.startsWith("http://") ? s : "";
  }

  function _fmtVnd(n) {
    const num = Math.round(Number(n || 0));
    return `${num.toString().replace(/\B(?=(\d{3})+(?!\d))/g, ".")} đ`;
  }

  async function _req(path, opts) {
    if (typeof window.api === "function") return window.api(path, opts);
    const resp = await fetch(path, opts);
    if (!resp.ok) {
      const txt = await resp.text();
      throw new Error(txt || `HTTP ${resp.status}`);
    }
    return resp.json();
  }

  function _setStatus(msg) {
    _state.statusMsg = msg || "";
    const el = document.getElementById("entStatusText");
    if (el) el.textContent = _state.statusMsg;
  }

  function _renderCrmTab() {
    const custOpts = _state.customers
      .map((c) => `<option value="${_esc(c.customer_id)}">${_esc(c.customer_code)} — ${_esc(c.company_name)}</option>`)
      .join("");
    const engRows = _state.engagements
      .map(
        (e) => `<tr>
          <td><code>${_esc(e.engagement_code)}</code></td>
          <td>${_esc(e.service_type)} (${_esc(e.activity_group)})</td>
          <td><code>${_esc(e.folder_name)}</code></td>
          <td>${_esc(e.hitl_stage)} · ${_esc(e.sync_status)}</td>
          <td><button type="button" class="btn btn-secondary btn-sm ent-open-tree" data-eid="${_esc(e.engagement_id)}">Cây thư mục</button></td>
        </tr>`
      )
      .join("");
    const treeHtml = _state.activeTree
      ? `<div class="sub-box" style="margin-top:10px;">
          <div class="sub-box-title">Cây thư mục: ${_esc(_state.activeTree.engagement?.engagement_code)}</div>
          <ul style="margin:6px 0 0 18px;font-size:0.86rem;">
            ${(_state.activeTree.folders || [])
              .map((f) => `<li><code>${_esc(f.relative_path)}</code> [${_esc(f.subfolder_role)}] — ${_esc(f.sync_status)}</li>`)
              .join("")}
          </ul>
        </div>`
      : "";
    return `
      <div class="grid-2">
        <div class="sub-box">
          <div class="sub-box-title">Thêm Khách hàng CRM</div>
          <form id="entCustForm" class="field">
            <input name="customer_code" placeholder="Mã DN (VD: KH01)" required />
            <input name="short_name" placeholder="Tên viết tắt (VD: MinhPhat)" required style="margin-top:6px;" />
            <input name="company_name" placeholder="Tên đầy đủ công ty" required style="margin-top:6px;" />
            <input name="tax_code" placeholder="Mã số thuế (tùy chọn)" style="margin-top:6px;" />
            <button type="submit" class="btn btn-primary btn-sm" style="margin-top:8px;">Lưu khách hàng</button>
          </form>
        </div>
        <div class="sub-box">
          <div class="sub-box-title">Tạo Nghiệp vụ &amp; 6 Thư mục 2 Tầng</div>
          <form id="entEngForm" class="field">
            <select name="customer_id" required>${custOpts || '<option value="">-- Tạo khách hàng trước --</option>'}</select>
            <input name="engagement_code" placeholder="Mã nghiệp vụ (VD: NV2601)" required style="margin-top:6px;" />
            <input name="service_type" placeholder="Loại DV (VD: ISO9001)" required style="margin-top:6px;" />
            <select name="activity_group" style="margin-top:6px;">
              <option value="CONSULTING">CONSULTING</option>
              <option value="CERTIFICATION">CERTIFICATION</option>
              <option value="TESTING">TESTING</option>
              <option value="TRAINING">TRAINING</option>
            </select>
            <button type="submit" class="btn btn-primary btn-sm" style="margin-top:8px;">Tạo nghiệp vụ + Cây thư mục</button>
          </form>
        </div>
      </div>
      <div style="overflow-x:auto;margin-top:10px;">
        <table class="data-table" style="width:100%;">
          <thead><tr><th>Mã NV</th><th>Dịch vụ</th><th>Thư mục</th><th>Trạng thái</th><th></th></tr></thead>
          <tbody>${engRows || '<tr><td colspan="5">Chưa có nghiệp vụ CRM nào.</td></tr>'}</tbody>
        </table>
      </div>
      ${treeHtml}`;
  }

  function _renderKnowledgeTab() {
    const rows = _state.knowledgeHits
      .map((d) => {
        const url = _safeUrl(d.drive_web_link);
        const link = url ? `<a href="${_esc(url)}" target="_blank" rel="noopener noreferrer">Mở Drive</a>` : "-";
        return `<tr>
          <td><code>${_esc(d.doc_code || d.doc_id)}</code></td>
          <td><strong>${_esc(d.title)}</strong><div class="hint-text">${_esc(d.summary_vi)}</div></td>
          <td>${_esc(d.validity_status)}</td>
          <td>${link}</td>
        </tr>`;
      })
      .join("");
    return `
      <div class="action-bar" style="gap:8px;flex-wrap:wrap;">
        <input id="entKnowledgeQ" type="text" placeholder="Tìm tiêu chuẩn, pháp lý, văn bản năng lực..." style="flex:1;min-width:220px;" />
        <button type="button" id="entKnowledgeBtn" class="btn btn-primary btn-sm">Tra cứu Knowledge Hub</button>
        <button type="button" id="entSyncDriveBtn" class="btn btn-secondary btn-sm">Đồng bộ Drive → Catalog (Admin)</button>
      </div>
      <div style="overflow-x:auto;margin-top:10px;">
        <table class="data-table" style="width:100%;">
          <thead><tr><th>Mã</th><th>Tiêu đề &amp; Tóm tắt</th><th>Hiệu lực</th><th>Liên kết</th></tr></thead>
          <tbody>${rows || '<tr><td colspan="4">Nhập từ khóa để tra cứu tài liệu kèm link Google Drive.</td></tr>'}</tbody>
        </table>
      </div>`;
  }

  function _renderCapabilitiesTab() {
    const orgOpts = _state.orgs
      .map((o) => `<option value="${_esc(o.org_code)}">${_esc(o.org_code)} — ${_esc(o.org_name)}</option>`)
      .join("");
    const rows = _state.capHits
      .map((c) => {
        const url = _safeUrl(c.attachment_pdf_url || c.drive_web_link);
        const link = url ? `<a href="${_esc(url)}" target="_blank" rel="noopener noreferrer">PDF/Drive</a>` : "-";
        return `<tr>
          <td><strong>${_esc(c.org_code)}</strong></td>
          <td><code>${_esc(c.cert_number)}</code></td>
          <td>${_esc(c.capability_name_vi)}<div class="hint-text">${_esc(c.standard_code)}</div></td>
          <td>${_esc(c.expiry_date || c.validity_status)}</td>
          <td>${link}</td>
        </tr>`;
      })
      .join("");
    return `
      <div class="action-bar" style="gap:8px;flex-wrap:wrap;">
        <select id="entCapOrg"><option value="">Tất cả tổ chức</option>${orgOpts}</select>
        <input id="entCapQ" type="text" placeholder="Tìm phép thử, sản phẩm, TCVN/QCVN..." style="flex:1;min-width:200px;" />
        <button type="button" id="entCapBtn" class="btn btn-primary btn-sm">Tra cứu năng lực</button>
      </div>
      <form id="entIssqUploadForm" class="action-bar" style="gap:8px;flex-wrap:wrap;margin-top:8px;">
        <input id="entIssqFile" type="file" accept=".xlsx" required />
        <label class="check-label"><input id="entIssqDryRun" type="checkbox" checked /> Dry-Run</label>
        <button type="submit" class="btn btn-secondary btn-sm">Import Excel 20 sheet (ISSQ/Đối tác)</button>
      </form>
      <div style="overflow-x:auto;margin-top:10px;">
        <table class="data-table" style="width:100%;">
          <thead><tr><th>Tổ chức</th><th>Số GCN</th><th>Phạm vi năng lực</th><th>Hạn</th><th>Văn bản</th></tr></thead>
          <tbody>${rows || '<tr><td colspan="5">Nhập từ khóa để tra cứu danh mục năng lực đa tổ chức.</td></tr>'}</tbody>
        </table>
      </div>`;
  }

  function _renderPricingTab() {
    if (_state.pricingError) {
      return `<div class="sub-box"><p class="hint-text">⛔ ${_esc(_state.pricingError)}</p></div>`;
    }
    const items = (_state.pricingData && _state.pricingData.items) || [];
    const showCost = items.some((it) => Object.prototype.hasOwnProperty.call(it, "cost_price"));
    const fx = (_state.pricingData && _state.pricingData.fx_rate) || {};
    const rows = items
      .map(
        (it) => `<tr>
          <td><strong>${_esc(it.org_code)}</strong></td>
          <td>${_esc(it.activity_group)}</td>
          <td>${_esc(it.service_name_vi)}<div class="hint-text"><code>${_esc(it.service_code)}</code></div></td>
          ${showCost ? `<td>${_fmtVnd(it.cost_price)}</td>` : ""}
          <td><strong>${_fmtVnd(it.sell_price)}</strong></td>
          <td>${Number(it.max_discount_pct || 0).toFixed(1)}%</td>
        </tr>`
      )
      .join("");
    return `
      <div class="action-bar" style="gap:8px;flex-wrap:wrap;">
        <select id="entPriceAct">
          <option value="">Tất cả 4 nhóm</option>
          <option value="TESTING">TESTING</option>
          <option value="CERTIFICATION">CERTIFICATION</option>
          <option value="TRAINING">TRAINING</option>
          <option value="CONSULTING">CONSULTING</option>
        </select>
        <input id="entPriceQ" type="text" placeholder="Tìm dịch vụ..." style="flex:1;min-width:180px;" />
        <button type="button" id="entPriceBtn" class="btn btn-primary btn-sm">So sánh giá</button>
        <span class="hint-text">VCB: ${_fmtVnd(fx.sell || 25940)}/USD (${_esc(fx.source || "OFFLINE")})</span>
      </div>
      <div style="overflow-x:auto;margin-top:10px;">
        <table class="data-table" style="width:100%;">
          <thead><tr><th>Tổ chức</th><th>Nhóm</th><th>Dịch vụ</th>${showCost ? "<th>Giá vốn (Admin)</th>" : ""}<th>Giá bán</th><th>CK max</th></tr></thead>
          <tbody>${rows || '<tr><td colspan="6">Chưa có mục giá nào trong danh mục đa tổ chức.</td></tr>'}</tbody>
        </table>
      </div>`;
  }

  function _render() {
    const root = document.getElementById("enterpriseHubRoot");
    if (!root) return;
    const tabs = [
      ["crm", "CRM & Thư mục 2 tầng"],
      ["knowledge", "AI Knowledge Hub"],
      ["capabilities", "Năng lực đa tổ chức"],
      ["pricing", "So sánh giá 4 nhóm"],
    ];
    const body =
      _state.subTab === "crm"
        ? _renderCrmTab()
        : _state.subTab === "knowledge"
          ? _renderKnowledgeTab()
          : _state.subTab === "capabilities"
            ? _renderCapabilitiesTab()
            : _renderPricingTab();
    root.innerHTML = `
      <div class="card">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
          <h3 style="margin:0;">Enterprise ISO CRM Hub (4 Trụ cột)</h3>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            ${tabs
              .map(
                ([k, lbl]) =>
                  `<button type="button" class="btn btn-sm ${_state.subTab === k ? "btn-primary" : "btn-secondary"} ent-subtab" data-sub="${k}">${lbl}</button>`
              )
              .join("")}
          </div>
        </div>
        <div id="entStatusText" class="hint-text" style="min-height:18px;margin-top:6px;">${_esc(_state.statusMsg)}</div>
        <div style="margin-top:8px;">${body}</div>
      </div>`;
    _bindEvents(root);
  }

  function _bindEvents(root) {
    root.querySelectorAll(".ent-subtab").forEach((btn) =>
      btn.addEventListener("click", () => {
        _state.subTab = btn.getAttribute("data-sub") || "crm";
        _render();
        reload();
      })
    );
    root.querySelectorAll(".ent-open-tree").forEach((btn) =>
      btn.addEventListener("click", async () => {
        const eid = btn.getAttribute("data-eid");
        if (!eid) return;
        try {
          _state.activeTree = await _req(`/api/v1/enterprise/crm/engagements/${encodeURIComponent(eid)}/folders`);
          _render();
        } catch (err) {
          _setStatus(`Lỗi tải cây thư mục: ${err.message}`);
        }
      })
    );
    const custForm = document.getElementById("entCustForm");
    if (custForm) {
      custForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(custForm);
        try {
          await _req("/api/v1/enterprise/crm/customers", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(Object.fromEntries(fd.entries())),
          });
          _setStatus("Đã lưu khách hàng CRM.");
          await reload();
        } catch (err) {
          _setStatus(`Lỗi lưu khách hàng: ${err.message}`);
        }
      });
    }
    const engForm = document.getElementById("entEngForm");
    if (engForm) {
      engForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const fd = new FormData(engForm);
        try {
          const res = await _req("/api/v1/enterprise/crm/engagements", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(Object.fromEntries(fd.entries())),
          });
          _state.activeTree = res;
          _setStatus("Đã tạo nghiệp vụ kèm 6 thư mục 2 tầng.");
          await reload();
        } catch (err) {
          _setStatus(`Lỗi tạo nghiệp vụ: ${err.message}`);
        }
      });
    }
    const knBtn = document.getElementById("entKnowledgeBtn");
    if (knBtn) {
      knBtn.addEventListener("click", async () => {
        const q = (document.getElementById("entKnowledgeQ")?.value || "").trim();
        try {
          const res = await _req(`/api/v1/enterprise/knowledge/search?q=${encodeURIComponent(q)}&limit=15`);
          _state.knowledgeHits = res.items || [];
          _render();
        } catch (err) {
          _setStatus(`Lỗi tra cứu Knowledge Hub: ${err.message}`);
        }
      });
    }
    const syncBtn = document.getElementById("entSyncDriveBtn");
    if (syncBtn) {
      syncBtn.addEventListener("click", async () => {
        try {
          const res = await _req("/api/v1/enterprise/knowledge/sync-drive-catalog", { method: "POST" });
          _setStatus(`Đã đồng bộ Drive=${res.synced_drive}, Pháp lý=${res.synced_legal}.`);
        } catch (err) {
          _setStatus(`Lỗi đồng bộ (chỉ Admin): ${err.message}`);
        }
      });
    }
    const capBtn = document.getElementById("entCapBtn");
    if (capBtn) {
      capBtn.addEventListener("click", async () => {
        const q = (document.getElementById("entCapQ")?.value || "").trim();
        const org = document.getElementById("entCapOrg")?.value || "";
        try {
          const res = await _req(
            `/api/v1/enterprise/capabilities/search?q=${encodeURIComponent(q)}&org_code=${encodeURIComponent(org)}&limit=20`
          );
          _state.capHits = res.items || [];
          _render();
        } catch (err) {
          _setStatus(`Lỗi tra cứu năng lực: ${err.message}`);
        }
      });
    }
    const upForm = document.getElementById("entIssqUploadForm");
    if (upForm) {
      upForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const fileEl = document.getElementById("entIssqFile");
        const dryEl = document.getElementById("entIssqDryRun");
        if (!fileEl?.files?.[0]) return;
        const fd = new FormData();
        fd.append("file", fileEl.files[0]);
        fd.append("org_code", "ISSQ");
        fd.append("dry_run", dryEl?.checked ? "true" : "false");
        try {
          const res = await _req("/api/v1/enterprise/capabilities/import-issq", { method: "POST", body: fd });
          _setStatus(`Import xong: ${JSON.stringify(res)}`);
        } catch (err) {
          _setStatus(`Lỗi import Excel: ${err.message}`);
        }
      });
    }
    const prBtn = document.getElementById("entPriceBtn");
    if (prBtn) {
      prBtn.addEventListener("click", async () => {
        const act = document.getElementById("entPriceAct")?.value || "";
        const q = (document.getElementById("entPriceQ")?.value || "").trim();
        try {
          _state.pricingError = "";
          _state.pricingData = await _req(
            `/api/v1/enterprise/pricing/compare?activity_group=${encodeURIComponent(act)}&q=${encodeURIComponent(q)}`
          );
          _render();
        } catch (err) {
          _state.pricingError = err.message || "Không có quyền xem giá thương mại.";
          _render();
        }
      });
    }
  }

  async function reload() {
    try {
      if (_state.subTab === "crm") {
        const [c, e] = await Promise.all([
          _req("/api/v1/enterprise/crm/customers?limit=100"),
          _req("/api/v1/enterprise/crm/engagements?limit=100"),
        ]);
        _state.customers = c.items || [];
        _state.engagements = e.items || [];
      } else if (_state.subTab === "capabilities") {
        const o = await _req("/api/v1/enterprise/capabilities/organizations");
        _state.orgs = o.items || [];
      } else if (_state.subTab === "pricing") {
        try {
          _state.pricingError = "";
          _state.pricingData = await _req("/api/v1/enterprise/pricing/compare");
        } catch (err) {
          _state.pricingError = err.message || "Tài khoản không có quyền xem giá thương mại.";
        }
      }
      _render();
    } catch (err) {
      _setStatus(`Chưa tải được dữ liệu Enterprise Hub: ${err.message}`);
    }
  }

  function mount() {
    if (_state.mounted) return;
    const root = document.getElementById("enterpriseHubRoot");
    if (!root) return;
    _state.mounted = true;
    _render();
    const tabBtn = document.getElementById("tabBtnSales");
    if (tabBtn) tabBtn.addEventListener("click", () => reload());
  }

  window.EnterpriseHub = { mount, reload };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount);
  } else {
    mount();
  }
})();
