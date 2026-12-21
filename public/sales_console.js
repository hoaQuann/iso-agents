/* ISO Sales Multi-Agent Console (Tab 5 — Modular, RBAC-aware)
 * Reuses globals from app.js: api(), apiUrl(), applyAuthHeaders(), downloadProtectedFile(), escapeHtml().
 */
(function () {
  "use strict";

  const _state = {
    principal: null,
    subTab: "intake",
    sessions: [],
    activeSession: null,
    pricingCatalog: null,
    pricingAudit: [],
    discountApprovals: [],
  };

  function _esc(v) {
    return typeof window.escapeHtml === "function"
      ? window.escapeHtml(v)
      : String(v ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  function _isAdmin() {
    return !_state.principal || _state.principal.role === "admin" || _state.principal.is_admin === true;
  }

  function _perm(name, fallback = true) {
    if (_isAdmin()) return true;
    const p = (_state.principal && _state.principal.permissions) || {};
    return typeof p[name] === "boolean" ? p[name] : fallback;
  }

  function _fmtVnd(n) {
    return Number(n || 0).toLocaleString("vi-VN") + " VND";
  }

  function _renderShell() {
    const root = document.getElementById("salesConsoleRoot");
    if (!root) return;
    const canViewPricing = _perm("can_view_pricing_catalog", true);
    root.innerHTML = `
      <div class="card" style="margin-bottom:12px;">
        <div class="sub-box-header" style="align-items:center;flex-wrap:wrap;gap:8px;">
          <div>
            <h3 style="margin:0;">Tư vấn &amp; Bán hàng ISO (Sales Multi-Agent)</h3>
            <p class="hint-text" style="margin:2px 0 0;">8 Agent bán hàng, Quét mã HS FTS5 (2.424 đoạn), Báo giá khung dual-scale, QA Critic 7 bất biến &amp; Chuyển giao HITL #1.</p>
          </div>
          <div class="inline-checks" style="gap:6px;">
            <button type="button" class="btn btn-sm ${ _state.subTab === "intake" ? "btn-primary" : "btn-secondary" }" data-sales-sub="intake">1. Intake &amp; Quét mã</button>
            <button type="button" class="btn btn-sm ${ _state.subTab === "demo" ? "btn-primary" : "btn-secondary" }" data-sales-sub="demo">2. Chat, Demo &amp; 8 Tệp</button>
            <button type="button" class="btn btn-sm ${ _state.subTab === "crm" ? "btn-primary" : "btn-secondary" }" data-sales-sub="crm">3. CRM &amp; Chuyển giao</button>
            ${ canViewPricing ? `<button type="button" class="btn btn-sm ${ _state.subTab === "pricing" ? "btn-primary" : "btn-secondary" }" data-sales-sub="pricing">4. Bảng Giá Khung</button>` : "" }
          </div>
        </div>
      </div>
      <div id="salesSubBody"></div>
    `;
    root.querySelectorAll("[data-sales-sub]").forEach((btn) => {
      btn.onclick = () => {
        _state.subTab = btn.dataset.salesSub;
        _renderShell();
        _renderSubBody();
      };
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
  }

  function _renderIntake(body) {
    const maxDisc = _isAdmin() ? 50 : Number((_state.principal?.permissions?.max_discount_pct) ?? 10);
    body.innerHTML = `
      <div class="card">
        <h4>Nhập thông tin khách hàng (6 nhóm) &amp; Quét mã HS/VSIC/IAF</h4>
        <form id="salesIntakeForm" class="grid-3" style="gap:10px;align-items:end;">
          <div class="field"><label>Tên doanh nghiệp *</label><input id="sCompanyName" required placeholder="VD: Công ty Thực phẩm ABC" /></div>
          <div class="field"><label>Mã số thuế</label><input id="sTaxCode" placeholder="0109123456" /></div>
          <div class="field"><label>Địa chỉ trụ sở</label><input id="sHqAddr" placeholder="TP.HCM / Hà Nội" /></div>
          <div class="field" style="grid-column:span 2;"><label>Mô tả ngành nghề / sản phẩm *</label><input id="sScope" required placeholder="VD: Sản xuất chế biến nước yến sào đóng lọ, xuất khẩu" /></div>
          <div class="field"><label>Cơ sở tính quy mô</label>
            <select id="sScaleBasis">
              <option value="EMPLOYEES_AND_DEPTS">Nhân sự &amp; Phòng ban</option>
              <option value="FARMING_AREA_HA">Diện tích vùng trồng (Ha — VietGAP/Hữu cơ)</option>
            </select>
          </div>
          <div class="field" id="sEmpWrap"><label>Số nhân sự</label><input id="sEmpCount" type="number" min="1" value="30" /></div>
          <div class="field" id="sDeptWrap"><label>Số phòng ban</label><input id="sDeptCount" type="number" min="1" value="4" /></div>
          <div class="field hidden" id="sHaWrap"><label>Diện tích vùng trồng (Ha)</label><input id="sHaCount" type="number" min="0" step="0.1" value="10" /></div>
          <div class="field"><label>Số địa điểm đánh giá</label><input id="sSiteCount" type="number" min="1" value="1" /></div>
          <div class="field"><label>Tiêu chuẩn (cách nhau dấu phẩy)</label><input id="sStandards" value="ISO 9001:2015" /></div>
          <div class="field"><label>Chiết khấu (%) — Trần trực tiếp: ${maxDisc}%</label><input id="sDiscount" type="number" min="0" max="50" step="0.5" value="0" /></div>
          <div class="field"><label>Số học viên chứng chỉ nhận thức</label><input id="sTrainees" type="number" min="0" value="0" /></div>
          <div class="field"><label>Ảnh ĐKKD (OCR tùy chọn)</label><input id="sDkkdFile" type="file" accept="image/*,.pdf" /></div>
          <div class="field">
            <label class="check-label"><input id="sIafMark" type="checkbox" checked /> Kèm dấu công nhận IAF</label>
            <label class="check-label"><input id="sNeedLayout" type="checkbox" /> Tư vấn Layout xưởng/kho (+5M/cơ sở)</label>
          </div>
          <div class="field" style="grid-column:span 3;display:flex;gap:8px;flex-wrap:wrap;">
            <button type="button" id="btnSalesScanCodes" class="btn btn-secondary">Quét mã HS / VSIC / IAF</button>
            <button type="submit" id="btnSalesAnalyze" class="btn btn-primary">Phân tích &amp; Lập Báo Giá (Demo)</button>
          </div>
        </form>
        <div id="salesIntakeStatus" class="hint-text" style="margin-top:8px;"></div>
        <div id="salesScanResult" style="margin-top:8px;"></div>
      </div>
    `;
    const basisEl = document.getElementById("sScaleBasis");
    basisEl.onchange = () => {
      const isHa = basisEl.value === "FARMING_AREA_HA";
      document.getElementById("sHaWrap")?.classList.toggle("hidden", !isHa);
      document.getElementById("sEmpWrap")?.classList.toggle("hidden", isHa);
      document.getElementById("sDeptWrap")?.classList.toggle("hidden", isHa);
    };
    document.getElementById("btnSalesScanCodes").onclick = async () => {
      const scope = document.getElementById("sScope").value.trim();
      const box = document.getElementById("salesScanResult");
      if (!scope) { box.innerHTML = `<p class="hint-text">Vui lòng nhập mô tả ngành nghề/sản phẩm trước.</p>`; return; }
      box.innerHTML = `<p class="hint-text">Đang quét mã HS FTS5...</p>`;
      try {
        const res = await window.api("/api/v1/sales/scan-codes", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ business_description: scope }),
        });
        const r = res.result || {};
        box.innerHTML = `<div class="summary-banner">
          <strong>HS:</strong> <code>${_esc((r.primary_hs_codes || []).join(", ") || "—")}</code> •
          <strong>VSIC:</strong> <code>${_esc((r.primary_vsic_codes || []).join(", ") || "—")}</code> •
          <strong>IAF EA:</strong> <code>${_esc((r.primary_iaf_ea_codes || []).join(", ") || "—")}</code>
          ${(r.iso22003_categories || []).length ? ` • <strong>ISO 22003:</strong> <code>${_esc(r.iso22003_categories.join(", "))}</code>` : ""}
          <div class="hint-text">${_esc(r.confidence_note_vi || "")}</div>
        </div>`;
      } catch (err) {
        box.innerHTML = `<p class="hint-text" style="color:#f87171;">Lỗi quét mã: ${_esc(err.message)}</p>`;
      }
    };
    document.getElementById("salesIntakeForm").onsubmit = async (e) => {
      e.preventDefault();
      const st = document.getElementById("salesIntakeStatus");
      st.textContent = "Đang chạy 8 Agent Sales (Intake → Classifier → HS → Roadmap → Quotation → Deck → QA Critic)...";
      try {
        const fd = new FormData();
        fd.append("company_name", document.getElementById("sCompanyName").value.trim());
        fd.append("tax_code", document.getElementById("sTaxCode").value.trim());
        fd.append("headquarters_address", document.getElementById("sHqAddr").value.trim());
        fd.append("business_scope", document.getElementById("sScope").value.trim());
        const isHa = basisEl.value === "FARMING_AREA_HA";
        fd.append("employee_count", document.getElementById("sEmpCount").value || "15");
        fd.append("department_count", document.getElementById("sDeptCount").value || "3");
        if (isHa) fd.append("farming_area_ha", document.getElementById("sHaCount").value || "10");
        fd.append("site_count", document.getElementById("sSiteCount").value || "1");
        fd.append("requested_standards", document.getElementById("sStandards").value.trim());
        fd.append("discount_pct", document.getElementById("sDiscount").value || "0");
        fd.append("awareness_cert_trainees", document.getElementById("sTrainees").value || "0");
        fd.append("include_iaf_mark", document.getElementById("sIafMark").checked ? "true" : "false");
        fd.append("include_layout_consulting", document.getElementById("sNeedLayout").checked ? "true" : "false");
        const f = document.getElementById("sDkkdFile")?.files?.[0];
        if (f) fd.append("dkkd_file", f);
        const res = await window.api("/api/v1/sales/intake", { method: "POST", body: fd });
        _state.activeSession = res.session;
        st.textContent = `Đã tạo phiên ${res.session.session_id} (${res.session.lifecycle_status}).`;
        _state.subTab = "demo";
        await loadSalesData();
        _renderShell();
      } catch (err) {
        st.textContent = `Lỗi: ${err.message}`;
      }
    };
  }

  function _renderDemo(body) {
    const s = _state.activeSession;
    if (!s) {
      body.innerHTML = `<div class="card"><p class="hint-text">Chưa chọn phiên Sales nào. Hãy tạo phiên ở mục <strong>1. Intake &amp; Quét mã</strong> hoặc chọn từ <strong>3. CRM &amp; Chuyển giao</strong>.</p></div>`;
      return;
    }
    const payload = s.payload || s;
    const q = payload.quotation || {};
    const t1 = q.option_1_totals || {};
    const t2 = q.option_2_totals || {};
    const files = payload.exported_files || {};
    const canExport = _perm("can_export_sales_files", true);
    const canHandoff = _perm("can_handoff_to_delivery", true);
    const fileButtons = canExport
      ? Object.keys(files).map((k) => `<button type="button" class="btn btn-secondary btn-sm btn-sales-dl" data-fkey="${_esc(k)}">Tải ${_esc(k)}</button>`).join(" ")
      : `<span class="hint-text">Tài khoản không có quyền xuất/tải tệp Sales.</span>`;
    body.innerHTML = `
      <div class="card" style="margin-bottom:12px;">
        <div class="sub-box-header">
          <div>
            <h4 style="margin:0;">Phiên <code>${_esc(s.session_id)}</code> — ${_esc(payload.customer_profile?.company_name || s.company_name || "")}</h4>
            <p class="hint-text" style="margin:2px 0 0;">Trạng thái: <span class="pill pill-info">${_esc(s.lifecycle_status)}</span> • Tỷ giá VCB: ${_esc(q.exchange_rate_sell || "—")} (${_esc(q.exchange_rate_source || "")})</p>
          </div>
          <div class="inline-checks" style="gap:6px;">
            ${ canExport ? `<button type="button" id="btnSalesFinalize" class="btn btn-primary btn-sm">Chốt &amp; Xuất Bộ 8 Tệp (QC 8/8)</button>` : "" }
            ${ canHandoff && ["AGREED_FINAL", "CONTRACTED"].includes(s.lifecycle_status) ? `<button type="button" id="btnSalesHandoffNow" class="btn btn-secondary btn-sm">Chuyển giao HITL #1</button>` : "" }
          </div>
        </div>
        <div class="grid-2" style="gap:10px;margin-top:8px;">
          <div class="summary-banner"><strong>PA1 — Chuyên sâu:</strong><br/>${_fmtVnd(t1.grand_total_vnd)} (~$${Number(t1.grand_total_usd || 0).toFixed(2)})<br/><span class="hint-text">CK: ${t1.discount_pct || 0}% • Duy trì năm: ${_fmtVnd(t1.annual_surveillance_vnd)}</span></div>
          <div class="summary-banner"><strong>PA2 — Tiêu chuẩn:</strong><br/>${_fmtVnd(t2.grand_total_vnd)} (~$${Number(t2.grand_total_usd || 0).toFixed(2)})<br/><span class="hint-text">CK: ${t2.discount_pct || 0}% • Duy trì năm: ${_fmtVnd(t2.annual_surveillance_vnd)}</span></div>
        </div>
        <div style="margin-top:8px;"><strong>Tệp đã xuất:</strong> ${fileButtons || `<span class="hint-text">Chưa xuất (nhấn "Chốt &amp; Xuất Bộ 8 Tệp").</span>`}</div>
        <div id="salesDemoStatus" class="hint-text" style="margin-top:6px;"></div>
      </div>
      <div class="card">
        <h4>Chat tinh chỉnh báo giá / lộ trình (SSE)</h4>
        <div class="inline-checks" style="gap:8px;">
          <input id="salesRefineInput" type="text" style="flex:1;" placeholder="VD: Bỏ dấu IAF, thêm tư vấn Layout 2 cơ sở..." />
          <button type="button" id="btnSalesRefineSend" class="btn btn-primary btn-sm">Gửi tinh chỉnh</button>
        </div>
        <pre id="salesRefineLog" class="code-preview" style="margin-top:8px;max-height:220px;overflow:auto;"></pre>
      </div>
    `;
    body.querySelectorAll(".btn-sales-dl").forEach((btn) => {
      btn.onclick = () => window.downloadProtectedFile(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/files/${encodeURIComponent(btn.dataset.fkey)}`, btn.dataset.fkey, btn);
    });
    document.getElementById("btnSalesFinalize")?.addEventListener("click", async () => {
      const st = document.getElementById("salesDemoStatus");
      st.textContent = "Đang xuất MD/HTML/DOCX/PPTX/SVG và kiểm định PDCA QC 8/8...";
      try {
        const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/finalize`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ export_formats: ["md", "html", "docx", "pptx", "charts"] }),
        });
        _state.activeSession = res.session;
        _renderDemo(body);
      } catch (err) {
        st.textContent = `Lỗi xuất tệp: ${err.message}`;
      }
    });
    document.getElementById("btnSalesHandoffNow")?.addEventListener("click", async () => {
      const st = document.getElementById("salesDemoStatus");
      try {
        const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/handoff`, { method: "POST" });
        st.textContent = res.message_vi || `Đã bàn giao -> ${res.delivery_task_id}`;
        await loadSalesData();
      } catch (err) {
        st.textContent = `Lỗi bàn giao: ${err.message}`;
      }
    });
    document.getElementById("btnSalesRefineSend")?.addEventListener("click", async () => {
      const msg = document.getElementById("salesRefineInput").value.trim();
      const log = document.getElementById("salesRefineLog");
      if (!msg) return;
      log.textContent = "Đang kết nối SSE...\n";
      try {
        const headers = new Headers({ "Content-Type": "application/json" });
        if (typeof window.applyAuthHeaders === "function") window.applyAuthHeaders(headers);
        const res = await fetch(window.apiUrl(`/api/v1/sales/sessions/${encodeURIComponent(s.session_id)}/chat/stream`), {
          method: "POST",
          headers,
          body: JSON.stringify({ message: msg }),
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const reader = res.body.getReader();
        const dec = new TextDecoder();
        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          log.textContent += dec.decode(value, { stream: true });
        }
        await loadSalesData();
      } catch (err) {
        log.textContent += `Lỗi SSE: ${err.message}\n`;
      }
    });
  }

  function _renderCrm(body) {
    const canHandoff = _perm("can_handoff_to_delivery", true);
    const rows = (_state.sessions || []).map((s) => `<tr>
      <td><code>${_esc(s.session_id)}</code></td>
      <td>${_esc(s.company_name)}</td>
      ${_isAdmin() ? `<td><code>${_esc(s.owner_id)}</code></td>` : ""}
      <td><span class="pill pill-info">${_esc(s.lifecycle_status)}</span></td>
      <td>${_fmtVnd(s.total_vnd)} (CK ${Number(s.discount_pct || 0).toFixed(1)}%)</td>
      <td>
        <button type="button" class="btn btn-secondary btn-sm btn-s-open" data-sid="${_esc(s.session_id)}">Mở</button>
        ${canHandoff && ["AGREED_FINAL", "CONTRACTED"].includes(s.lifecycle_status) ? `<button type="button" class="btn btn-primary btn-sm btn-s-hand" data-sid="${_esc(s.session_id)}">→ HITL #1</button>` : ""}
      </td>
    </tr>`).join("");
    const approvalHtml = _isAdmin() && (_state.discountApprovals || []).length
      ? `<div class="card" style="margin-top:12px;"><h4>Yêu cầu duyệt chiết khấu vượt trần (Admin)</h4>
         <table class="data-table"><thead><tr><th>Mã</th><th>Phiên</th><th>Owner</th><th>CK xin / Trần</th><th>Trạng thái</th><th>Thao tác</th></tr></thead>
         <tbody>${_state.discountApprovals.map((a) => `<tr>
           <td><code>${_esc(a.approval_id)}</code></td><td><code>${_esc(a.session_id)}</code></td><td><code>${_esc(a.owner_id)}</code></td>
           <td>${a.requested_discount_pct}% / ${a.allowed_limit_pct}%</td><td>${_esc(a.status)}</td>
           <td>${a.status === "pending" ? `<button type="button" class="btn btn-primary btn-sm btn-da-rev" data-aid="${_esc(a.approval_id)}" data-dec="approved">Duyệt</button> <button type="button" class="btn btn-secondary btn-sm btn-da-rev" data-aid="${_esc(a.approval_id)}" data-dec="rejected">Từ chối</button>` : "—"}</td>
         </tr>`).join("")}</tbody></table></div>`
      : "";
    body.innerHTML = `<div class="card">
      <div class="sub-box-header"><h4 style="margin:0;">CRM Phiên Sales (${_state.sessions.length})</h4><button type="button" id="btnSalesRefreshCrm" class="btn btn-secondary btn-sm">Làm mới</button></div>
      <table class="data-table"><thead><tr><th>Phiên</th><th>Doanh nghiệp</th>${_isAdmin() ? "<th>Owner</th>" : ""}<th>Trạng thái</th><th>Tổng PA1</th><th>Thao tác</th></tr></thead>
      <tbody>${rows || `<tr><td colspan="6" class="hint-text">Chưa có phiên Sales nào.</td></tr>`}</tbody></table>
    </div>${approvalHtml}`;
    document.getElementById("btnSalesRefreshCrm")?.addEventListener("click", async () => { await loadSalesData(); _renderCrm(body); });
    body.querySelectorAll(".btn-s-open").forEach((b) => {
      b.onclick = async () => {
        const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(b.dataset.sid)}`);
        _state.activeSession = res.session;
        _state.subTab = "demo";
        _renderShell();
      };
    });
    body.querySelectorAll(".btn-s-hand").forEach((b) => {
      b.onclick = async () => {
        try {
          const res = await window.api(`/api/v1/sales/sessions/${encodeURIComponent(b.dataset.sid)}/handoff`, { method: "POST" });
          alert(res.message_vi || `Đã bàn giao ${res.delivery_task_id}`);
          await loadSalesData();
          _renderCrm(body);
        } catch (err) { alert(`Lỗi: ${err.message}`); }
      };
    });
    body.querySelectorAll(".btn-da-rev").forEach((b) => {
      b.onclick = async () => {
        await window.api(`/api/v1/sales/discount-approvals/${encodeURIComponent(b.dataset.aid)}/review`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ decision: b.dataset.dec, note: "Duyệt qua Web UI" }),
        });
        await loadSalesData();
        _renderCrm(body);
      };
    });
  }

  function _renderPricing(body) {
    const editable = _isAdmin();
    const jsonTxt = JSON.stringify(_state.pricingCatalog || {}, null, 2);
    body.innerHTML = `<div class="card">
      <div class="sub-box-header"><h4 style="margin:0;">Bảng Giá Khung &amp; Combo (${editable ? "Admin có thể sửa" : "Chỉ đọc"})</h4>
      ${editable ? `<button type="button" id="btnSavePricing" class="btn btn-primary btn-sm">Lưu bảng giá &amp; Ghi Audit</button>` : ""}</div>
      <textarea id="salesPricingJson" rows="16" style="width:100%;font-family:monospace;" ${editable ? "" : "readonly"}>${_esc(jsonTxt)}</textarea>
      <div id="salesPricingStatus" class="hint-text" style="margin-top:6px;"></div>
    </div>`;
    document.getElementById("btnSavePricing")?.addEventListener("click", async () => {
      const st = document.getElementById("salesPricingStatus");
      try {
        const parsed = JSON.parse(document.getElementById("salesPricingJson").value);
        const res = await window.api("/api/v1/sales/pricing-catalog", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ catalog: parsed, reason: "Cập nhật từ Web Tab 5 Sales" }),
        });
        _state.pricingCatalog = res.catalog;
        st.textContent = `Đã lưu bảng giá thành công (Audit: ${res.audit_id}).`;
      } catch (err) {
        st.textContent = `Lỗi: ${err.message}`;
      }
    });
  }

  async function loadSalesData() {
    if (!_perm("can_use_sales", true)) return;
    try {
      const sessRes = await window.api("/api/v1/sales/sessions?limit=50");
      _state.sessions = sessRes.sessions || [];
    } catch (_) {}
    if (_isAdmin()) {
      try {
        const da = await window.api("/api/v1/sales/discount-approvals");
        _state.discountApprovals = da.approvals || [];
      } catch (_) {}
    }
    if (_perm("can_view_pricing_catalog", true)) {
      try {
        const pc = await window.api("/api/v1/sales/pricing-catalog");
        _state.pricingCatalog = pc.catalog || {};
        _state.pricingAudit = pc.audit_log || [];
      } catch (_) {}
    }
    if (_state.subTab === "crm" || _state.subTab === "pricing") _renderSubBody();
  }

  window.initSalesConsole = function (principal) {
    _state.principal = principal || null;
    _renderShell();
  };
  window.loadSalesConsoleData = loadSalesData;
})();
