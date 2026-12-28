import { apiFetch, downloadProtectedFile, escapeHtml } from "./api.js";

const PAGE_LIMIT = 20;
const FIELD_TYPES = ["text", "date", "number", "checkbox", "paragraph"];

const _state = {
  bundles: [],
  activeTaskId: "",
  forms: [],
  statusFilter: "pending_review",
  searchQuery: "",
  page: 0,
  busy: false,
  loadError: "",
};

function _formStatusBadge(status) {
  switch (status) {
    case "approved":
      return { text: "Đã duyệt", cls: "ok" };
    case "rejected":
      return { text: "Đã từ chối", cls: "err" };
    case "pending_review":
    default:
      return { text: "Chờ duyệt", cls: "warn" };
  }
}

function _normalizeFieldType(raw) {
  const val = String(raw || "text").trim().toLowerCase();
  return FIELD_TYPES.includes(val) ? val : "text";
}

function _sanitizeFields(rawFields) {
  const list = Array.isArray(rawFields) ? rawFields : [];
  return list
    .map((f) => ({
      field_name: String(f?.field_name || "").trim(),
      field_type: _normalizeFieldType(f?.field_type),
      required: Boolean(f?.required),
      source_excerpt: String(f?.source_excerpt || ""),
      needs_confirmation: f?.needs_confirmation !== false,
    }))
    .filter((f) => f.field_name.length > 0)
    .slice(0, 40);
}

async function _loadBundles(ctx) {
  const res = await apiFetch("/api/v1/tg-webapp/hitl2/bundles");
  _state.bundles = Array.isArray(res?.bundles) ? res.bundles : [];
  if (!_state.activeTaskId && _state.bundles.length > 0) {
    _state.activeTaskId = _state.bundles[0].task_id;
  } else if (
    _state.activeTaskId &&
    _state.bundles.length > 0 &&
    !_state.bundles.some((b) => b.task_id === _state.activeTaskId) &&
    !ctx.initialTaskId
  ) {
    _state.activeTaskId = _state.bundles[0].task_id;
  }
}

async function _loadForms() {
  _state.loadError = "";
  if (!_state.activeTaskId) {
    _state.forms = [];
    return;
  }
  try {
    const res = await apiFetch(
      `/api/v1/tg-webapp/hitl3/${encodeURIComponent(_state.activeTaskId)}/forms`
    );
    _state.forms = Array.isArray(res?.forms) ? res.forms : [];
  } catch (err) {
    if (err.status === 404) {
      _state.forms = [];
      _state.loadError = err.message || "Chưa có dữ liệu biểu mẫu cho task này.";
    } else {
      throw err;
    }
  }
}

function _filteredForms() {
  const q = _state.searchQuery.trim().toLowerCase();
  return _state.forms.filter((f) => {
    if (_state.statusFilter !== "all" && f.status !== _state.statusFilter) {
      return false;
    }
    if (!q) return true;
    const hay = `${f.form_code || ""} ${f.form_title || ""} ${f.responsible_department || ""} ${
      f.source_doc_code || ""
    }`.toLowerCase();
    return hay.includes(q);
  });
}

function _renderView(container, ctx) {
  const totalAll = _state.forms.length;
  const pendingCount = _state.forms.filter((f) => f.status === "pending_review").length;
  const approvedCount = _state.forms.filter((f) => f.status === "approved").length;
  const rejectedCount = _state.forms.filter((f) => f.status === "rejected").length;

  const filtered = _filteredForms();
  const maxPage = Math.max(0, Math.ceil(filtered.length / PAGE_LIMIT) - 1);
  if (_state.page > maxPage) _state.page = maxPage;
  const start = _state.page * PAGE_LIMIT;
  const pageItems = filtered.slice(start, start + PAGE_LIMIT);
  const pageStart = filtered.length === 0 ? 0 : start + 1;
  const pageEnd = Math.min(start + pageItems.length, filtered.length);

  const bundleOptions = _state.bundles.length
    ? _state.bundles
        .map((b) => {
          const cname = b.company_name || b.task_id;
          const cnt = `${b.form_approved_count ?? 0}/${b.form_count ?? 0} BM`;
          return `<option value="${escapeHtml(b.task_id)}" ${
            b.task_id === _state.activeTaskId ? "selected" : ""
          }>${escapeHtml(`${cname} (${cnt})`)}</option>`;
        })
        .join("")
    : `<option value="">Chưa có đợt hồ sơ nào</option>`;

  const filterChips = [
    { id: "pending_review", label: `Chờ duyệt (${pendingCount})` },
    { id: "approved", label: `Đã duyệt (${approvedCount})` },
    { id: "rejected", label: `Từ chối (${rejectedCount})` },
    { id: "all", label: `Tất cả (${totalAll})` },
  ]
    .map(
      (c) =>
        `<button type="button" class="chip ${_state.statusFilter === c.id ? "active" : ""}" data-hitl3-filter="${c.id}">${escapeHtml(c.label)}</button>`
    )
    .join("");

  const cardsHtml = !_state.activeTaskId
    ? `<div class="panel-card"><p class="hint-text">Hãy chọn một đợt hồ sơ để xem và duyệt biểu mẫu HITL #3.</p></div>`
    : _state.loadError && _state.forms.length === 0
      ? `<div class="panel-card"><p class="hint-text">${escapeHtml(_state.loadError)}</p></div>`
      : pageItems.length === 0
        ? `<div class="panel-card"><p class="hint-text">${
            totalAll === 0
              ? "Chưa có bản nháp biểu mẫu. Nhấn 'Tạo bản nháp HITL #3' để trích xuất từ tài liệu QA đạt."
              : "Không có biểu mẫu nào khớp bộ lọc hiện tại."
          }</p></div>`
        : pageItems
            .map((form) => {
              const badge = _formStatusBadge(form.status);
              const fields = Array.isArray(form.fields) ? form.fields : [];
              const fieldsPreview = fields.length
                ? `<div class="field-preview-list">${fields
                    .slice(0, 6)
                    .map(
                      (fld) =>
                        `<span class="field-tag">${escapeHtml(fld.field_name)}${
                          fld.required ? " *" : ""
                        }</span>`
                    )
                    .join("")}${
                    fields.length > 6
                      ? `<span class="field-tag">+${fields.length - 6} trường</span>`
                      : ""
                  }</div>`
                : `<p class="hint-text">Chưa có trường dữ liệu</p>`;

              const actionsHtml =
                form.status === "pending_review"
                  ? `<div class="btn-row">
                       <button type="button" class="btn btn-secondary" data-hitl3-edit="${escapeHtml(form.form_id)}" ${_state.busy ? "disabled" : ""}>Sửa</button>
                       <button type="button" class="btn btn-success" data-hitl3-approve="${escapeHtml(form.form_id)}" ${_state.busy ? "disabled" : ""}>Duyệt</button>
                       <button type="button" class="btn btn-danger" data-hitl3-reject="${escapeHtml(form.form_id)}" ${_state.busy ? "disabled" : ""}>Từ chối</button>
                     </div>`
                  : form.status === "approved"
                    ? `<div class="btn-row">
                         <button type="button" class="btn btn-success" data-hitl3-dl="${escapeHtml(form.form_id)}" data-fmt="docx">Tải .docx</button>
                         <button type="button" class="btn btn-primary" data-hitl3-dl="${escapeHtml(form.form_id)}" data-fmt="xlsx">Tải .xlsx</button>
                       </div>`
                    : `<p class="hint-text">Ghi chú: ${escapeHtml(form.reviewer_note || "Đã từ chối")}</p>`;

              return `
                <article class="doc-card" data-form-id="${escapeHtml(form.form_id)}">
                  <div class="doc-card-head">
                    <div>
                      <span class="doc-code">${escapeHtml(form.form_code)}</span>
                      <h3 class="doc-title">${escapeHtml(form.form_title)}</h3>
                    </div>
                    <span class="status-pill ${badge.cls}">${escapeHtml(badge.text)}</span>
                  </div>
                  <div class="doc-meta">
                    <span>Nguồn: ${escapeHtml(form.source_doc_code || "—")}</span>
                    <span>Bộ phận: ${escapeHtml(form.responsible_department || "—")}</span>
                    <span>Lưu trữ: ${escapeHtml(form.retention_period || "—")}</span>
                  </div>
                  ${fieldsPreview}
                  ${actionsHtml}
                </article>
              `;
            })
            .join("");

  container.innerHTML = `
    <section class="panel-card">
      <div class="section-header">
        <div>
          <h2 class="section-title">HITL #3 — Biểu mẫu Vận hành (50+ BM)</h2>
          <p class="hint-text">Chỉnh sửa trường dữ liệu, duyệt 1 chạm hoặc duyệt hàng loạt xuất DOCX/XLSX.</p>
        </div>
      </div>

      <label class="field-group">
        <span>Đợt hồ sơ (Task Bundle)</span>
        <div class="btn-row" style="align-items:center;">
          <select id="hitl3BundleSelect" class="control-input" style="flex:1 1 220px;">${bundleOptions}</select>
          <button type="button" id="btnHitl3Reload" class="btn btn-secondary" style="flex:0 0 auto;">Tải lại</button>
        </div>
      </label>

      <div class="kpi-strip">
        <div class="kpi-cell"><span class="kpi-val">${totalAll}</span><span class="kpi-lbl">Tổng BM</span></div>
        <div class="kpi-cell"><span class="kpi-val">${pendingCount}</span><span class="kpi-lbl">Chờ duyệt</span></div>
        <div class="kpi-cell"><span class="kpi-val">${approvedCount}</span><span class="kpi-lbl">Đã duyệt</span></div>
        <div class="kpi-cell"><span class="kpi-val">${rejectedCount}</span><span class="kpi-lbl">Từ chối</span></div>
      </div>

      <div class="btn-row" style="margin-top:10px;">
        <button type="button" id="btnHitl3GenerateDrafts" class="btn btn-secondary" ${
          !_state.activeTaskId || _state.busy ? "disabled" : ""
        }>Tạo bản nháp HITL #3</button>
      </div>
    </section>

    <section class="panel-card toolbar-stack">
      <input
        id="hitl3SearchInput"
        type="search"
        class="control-input"
        placeholder="Tìm mã biểu mẫu (BM-01), tên hoặc bộ phận..."
        value="${escapeHtml(_state.searchQuery)}"
      />
      <div class="chip-row">${filterChips}</div>
      <div class="pager-bar">
        <button type="button" id="btnHitl3Prev" class="btn btn-secondary" ${_state.page > 0 ? "" : "disabled"}>← Trước</button>
        <span class="pager-info">Hiển thị ${pageStart}–${pageEnd} / ${filtered.length}</span>
        <button type="button" id="btnHitl3Next" class="btn btn-secondary" ${_state.page < maxPage ? "" : "disabled"}>Sau →</button>
      </div>
    </section>

    <section class="item-list">${cardsHtml}</section>

    ${
      pendingCount > 0
        ? `<section class="sticky-action-bar">
             <button type="button" id="btnHitl3ApproveAll" class="btn btn-success btn-block" ${_state.busy ? "disabled" : ""}>
               1-Tap Duyệt tất cả (${pendingCount} biểu mẫu đang chờ)
             </button>
           </section>`
        : ""
    }
  `;

  _bindEvents(container, ctx);
}

async function _submitSingleReview(form, decision, overrides, container, ctx) {
  if (!_state.activeTaskId || !form) return;
  const payloadFields = _sanitizeFields(
    overrides?.fields !== undefined ? overrides.fields : form.fields
  );
  if (decision === "approve" && payloadFields.length === 0) {
    ctx.toast("Biểu mẫu cần ít nhất 1 trường dữ liệu trước khi duyệt.", "warn");
    return false;
  }

  // CRITICAL: Always include `fields` array in PATCH /review body (api/main.py returns 422 if omitted on approve).
  const body = {
    decision,
    form_code: String(overrides?.form_code ?? form.form_code ?? "").trim() || form.form_code,
    form_title: String(overrides?.form_title ?? form.form_title ?? "").trim() || form.form_title,
    responsible_department: String(
      overrides?.responsible_department ?? form.responsible_department ?? ""
    ).trim(),
    retention_period: String(
      overrides?.retention_period ?? form.retention_period ?? ""
    ).trim(),
    fields: payloadFields.length > 0 ? payloadFields : _sanitizeFields(form.fields),
    reviewer_note: String(overrides?.reviewer_note ?? "").trim(),
  };

  _state.busy = true;
  try {
    const res = await apiFetch(
      `/api/v1/forms/${encodeURIComponent(_state.activeTaskId)}/${encodeURIComponent(form.form_id)}/review`,
      { method: "PATCH", body }
    );
    const updatedForm = res?.form;
    if (updatedForm) {
      _state.forms = _state.forms.map((item) =>
        item.form_id === form.form_id ? updatedForm : item
      );
    } else {
      await _loadForms();
    }
    ctx.haptic("success");
    ctx.toast(
      decision === "approve"
        ? `Đã duyệt biểu mẫu ${body.form_code} và xuất DOCX/XLSX.`
        : `Đã từ chối biểu mẫu ${body.form_code}.`,
      "ok"
    );
    return true;
  } catch (err) {
    if (err.status === 409 || err.status === 404) {
      ctx.toast(`${err.message} Đang đồng bộ lại danh sách...`, "warn");
      await _loadForms();
    } else {
      ctx.toast(err.message || "Lỗi cập nhật biểu mẫu HITL #3.", "err");
    }
    return false;
  } finally {
    _state.busy = false;
    _renderView(container, ctx);
  }
}

function _openFormEditorDrawer(form, container, ctx) {
  let workingFields = _sanitizeFields(form.fields);
  if (workingFields.length === 0) {
    workingFields = [{ field_name: "Ngày thực hiện", field_type: "date", required: true, source_excerpt: "", needs_confirmation: true }];
  }

  const renderDrawerContent = (bodyEl) => {
    const rowsHtml = workingFields
      .map(
        (fld, idx) => `
          <div class="field-editor-row" data-field-idx="${idx}">
            <input type="text" class="control-input" data-fld-name value="${escapeHtml(fld.field_name)}" placeholder="Tên trường dữ liệu" />
            <select class="control-input" data-fld-type>
              ${FIELD_TYPES.map(
                (t) => `<option value="${t}" ${fld.field_type === t ? "selected" : ""}>${t}</option>`
              ).join("")}
            </select>
            <div style="display:flex;align-items:center;gap:6px;justify-content:space-between;">
              <label class="field-editor-req">
                <input type="checkbox" data-fld-req ${fld.required ? "checked" : ""} />
                <span>Bắt buộc</span>
              </label>
              <button type="button" class="btn-icon" data-fld-del="${idx}" title="Xóa trường">Xóa</button>
            </div>
          </div>
        `
      )
      .join("");

    bodyEl.innerHTML = `
      <label class="field-group">
        <span>Mã biểu mẫu (form_code)</span>
        <input id="editFormCode" type="text" value="${escapeHtml(form.form_code)}" />
      </label>
      <label class="field-group">
        <span>Tên biểu mẫu (form_title)</span>
        <input id="editFormTitle" type="text" value="${escapeHtml(form.form_title)}" />
      </label>
      <label class="field-group">
        <span>Bộ phận phụ trách (responsible_department)</span>
        <input id="editFormDept" type="text" value="${escapeHtml(form.responsible_department || "")}" />
      </label>
      <label class="field-group">
        <span>Thời hạn lưu trữ (retention_period)</span>
        <input id="editFormRetention" type="text" value="${escapeHtml(form.retention_period || "")}" />
      </label>

      <div class="section-header" style="margin-top:6px;">
        <strong>Trường dữ liệu (${workingFields.length})</strong>
        <button type="button" id="btnAddFormField" class="btn btn-secondary">+ Thêm trường</button>
      </div>
      <div id="drawerFieldList" class="item-list">${rowsHtml}</div>

      <label class="field-group" style="margin-top:8px;">
        <span>Ghi chú người duyệt</span>
        <input id="editFormNote" type="text" value="${escapeHtml(form.reviewer_note || "")}" placeholder="Ghi chú tùy chọn..." />
      </label>

      <div class="btn-row">
        <button type="button" id="btnDrawerApprove" class="btn btn-success">Lưu & Duyệt</button>
        <button type="button" id="btnDrawerReject" class="btn btn-danger">Từ chối</button>
      </div>
    `;

    const syncWorkingFromDom = () => {
      const updated = [];
      bodyEl.querySelectorAll("[data-field-idx]").forEach((row, idx) => {
        const prev = workingFields[idx] || {};
        const name = row.querySelector("[data-fld-name]")?.value?.trim() || "";
        const ftype = _normalizeFieldType(row.querySelector("[data-fld-type]")?.value);
        const req = Boolean(row.querySelector("[data-fld-req]")?.checked);
        updated.push({
          ...prev,
          field_name: name,
          field_type: ftype,
          required: req,
          needs_confirmation: true,
        });
      });
      workingFields = updated;
    };

    bodyEl.querySelector("#btnAddFormField").onclick = () => {
      syncWorkingFromDom();
      if (workingFields.length >= 40) {
        ctx.toast("Tối đa 40 trường cho mỗi biểu mẫu.", "warn");
        return;
      }
      workingFields.push({
        field_name: "",
        field_type: "text",
        required: false,
        source_excerpt: "",
        needs_confirmation: true,
      });
      renderDrawerContent(bodyEl);
    };

    bodyEl.querySelectorAll("[data-fld-del]").forEach((btn) => {
      btn.onclick = () => {
        syncWorkingFromDom();
        const delIdx = Number(btn.dataset.fldDel);
        workingFields.splice(delIdx, 1);
        renderDrawerContent(bodyEl);
      };
    });

    const collectOverrides = () => {
      syncWorkingFromDom();
      return {
        form_code: bodyEl.querySelector("#editFormCode")?.value?.trim(),
        form_title: bodyEl.querySelector("#editFormTitle")?.value?.trim(),
        responsible_department: bodyEl.querySelector("#editFormDept")?.value?.trim(),
        retention_period: bodyEl.querySelector("#editFormRetention")?.value?.trim(),
        reviewer_note: bodyEl.querySelector("#editFormNote")?.value?.trim(),
        fields: workingFields.filter((f) => f.field_name.length > 0),
      };
    };

    bodyEl.querySelector("#btnDrawerApprove").onclick = async () => {
      const ov = collectOverrides();
      const ok = await _submitSingleReview(form, "approve", ov, container, ctx);
      if (ok) ctx.closeModal();
    };

    bodyEl.querySelector("#btnDrawerReject").onclick = async () => {
      const ov = collectOverrides();
      const ok = await _submitSingleReview(form, "reject", ov, container, ctx);
      if (ok) ctx.closeModal();
    };
  };

  ctx.openModal(`Chỉnh sửa ${form.form_code}`, renderDrawerContent);
}

async function _generateDrafts(container, ctx) {
  if (!_state.activeTaskId || _state.busy) return;
  _state.busy = true;
  _renderView(container, ctx);
  try {
    const res = await apiFetch(
      `/api/v1/forms/${encodeURIComponent(_state.activeTaskId)}/drafts`,
      { method: "POST" }
    );
    _state.forms = Array.isArray(res?.forms) ? res.forms : [];
    _state.loadError = "";
    _state.page = 0;
    ctx.haptic("success");
    ctx.toast(`Đã trích xuất ${_state.forms.length} biểu mẫu HITL #3.`, "ok");
  } catch (err) {
    ctx.toast(err.message || "Không thể tạo bản nháp biểu mẫu.", "err");
  } finally {
    _state.busy = false;
    _renderView(container, ctx);
  }
}

async function _approveAllPending(container, ctx) {
  if (!_state.activeTaskId || _state.busy) return;
  const pending = _state.forms.filter((f) => f.status === "pending_review");
  if (!pending.length) return;
  if (
    typeof window !== "undefined" &&
    !window.confirm(
      `Duyệt hàng loạt ${pending.length} biểu mẫu đang chờ và tạo sẵn tệp .docx + .xlsx?`
    )
  ) {
    return;
  }

  _state.busy = true;
  _renderView(container, ctx);
  try {
    const res = await apiFetch(
      `/api/v1/forms/${encodeURIComponent(_state.activeTaskId)}/approve-all`,
      {
        method: "POST",
        body: { reviewer_note: "Duyệt hàng loạt từ Telegram Mini App", overrides: {} },
      }
    );
    if (Array.isArray(res?.forms)) {
      _state.forms = res.forms;
    } else {
      await _loadForms();
    }
    ctx.haptic("success");
    const skipNote = res?.skipped_count ? ` (bỏ qua ${res.skipped_count} biểu mẫu)` : "";
    ctx.toast(`Đã duyệt ${res?.approved_count ?? pending.length} biểu mẫu${skipNote}.`, "ok");
  } catch (err) {
    ctx.toast(err.message || "Lỗi khi duyệt hàng loạt HITL #3.", "err");
  } finally {
    _state.busy = false;
    _renderView(container, ctx);
  }
}

function _bindEvents(container, ctx) {
  const selectEl = container.querySelector("#hitl3BundleSelect");
  if (selectEl) {
    selectEl.onchange = async (e) => {
      _state.activeTaskId = e.target.value;
      _state.page = 0;
      ctx.setActiveTaskId(_state.activeTaskId);
      await _loadForms();
      _renderView(container, ctx);
    };
  }

  const reloadBtn = container.querySelector("#btnHitl3Reload");
  if (reloadBtn) {
    reloadBtn.onclick = async () => {
      await _loadBundles(ctx);
      await _loadForms();
      _renderView(container, ctx);
      ctx.toast("Đã làm mới danh sách HITL #3.", "info");
    };
  }

  const genBtn = container.querySelector("#btnHitl3GenerateDrafts");
  if (genBtn) genBtn.onclick = () => _generateDrafts(container, ctx);

  const searchEl = container.querySelector("#hitl3SearchInput");
  if (searchEl) {
    searchEl.oninput = (e) => {
      _state.searchQuery = e.target.value;
      _state.page = 0;
      _renderView(container, ctx);
      const refocused = container.querySelector("#hitl3SearchInput");
      if (refocused) {
        refocused.focus();
        const len = refocused.value.length;
        refocused.setSelectionRange(len, len);
      }
    };
  }

  container.querySelectorAll("[data-hitl3-filter]").forEach((btn) => {
    btn.onclick = () => {
      _state.statusFilter = btn.dataset.hitl3Filter || "all";
      _state.page = 0;
      _renderView(container, ctx);
    };
  });

  const prevBtn = container.querySelector("#btnHitl3Prev");
  if (prevBtn) {
    prevBtn.onclick = () => {
      _state.page = Math.max(0, _state.page - 1);
      _renderView(container, ctx);
    };
  }

  const nextBtn = container.querySelector("#btnHitl3Next");
  if (nextBtn) {
    nextBtn.onclick = () => {
      _state.page += 1;
      _renderView(container, ctx);
    };
  }

  const appAllBtn = container.querySelector("#btnHitl3ApproveAll");
  if (appAllBtn) appAllBtn.onclick = () => _approveAllPending(container, ctx);

  container.querySelectorAll("[data-hitl3-edit]").forEach((btn) => {
    btn.onclick = () => {
      const form = _state.forms.find((f) => f.form_id === btn.dataset.hitl3Edit);
      if (form) _openFormEditorDrawer(form, container, ctx);
    };
  });

  container.querySelectorAll("[data-hitl3-approve]").forEach((btn) => {
    btn.onclick = () => {
      const form = _state.forms.find((f) => f.form_id === btn.dataset.hitl3Approve);
      if (form) _submitSingleReview(form, "approve", {}, container, ctx);
    };
  });

  container.querySelectorAll("[data-hitl3-reject]").forEach((btn) => {
    btn.onclick = () => {
      const form = _state.forms.find((f) => f.form_id === btn.dataset.hitl3Reject);
      if (form) _submitSingleReview(form, "reject", {}, container, ctx);
    };
  });

  container.querySelectorAll("[data-hitl3-dl]").forEach((btn) => {
    btn.onclick = async () => {
      const formId = btn.dataset.hitl3Dl;
      const fmt = btn.dataset.fmt || "docx";
      const form = _state.forms.find((f) => f.form_id === formId);
      const baseName = form ? `${form.form_code}_${form.form_title}` : formId;
      try {
        btn.disabled = true;
        await downloadProtectedFile(
          `/api/v1/forms/${encodeURIComponent(_state.activeTaskId)}/${encodeURIComponent(formId)}/download/${fmt}`,
          `${baseName}.${fmt}`
        );
        ctx.toast(`Đã tải ${baseName}.${fmt}`, "ok");
      } catch (err) {
        ctx.toast(`Lỗi tải biểu mẫu: ${err.message}`, "err");
      } finally {
        btn.disabled = false;
      }
    };
  });
}

export async function mountHitl3View(container, ctx) {
  if (ctx.activeTaskId) {
    _state.activeTaskId = ctx.activeTaskId;
  }
  container.innerHTML = `<div class="panel-card"><div class="state-box"><div class="spinner"></div><p class="hint-text">Đang tải danh sách biểu mẫu HITL #3...</p></div></div>`;
  try {
    await _loadBundles(ctx);
    if (_state.activeTaskId) {
      ctx.setActiveTaskId(_state.activeTaskId);
    }
    await _loadForms();
    _renderView(container, ctx);
  } catch (err) {
    container.innerHTML = `<div class="panel-card"><p class="error-text">${escapeHtml(err.message || "Lỗi tải HITL #3")}</p></div>`;
  }
}
