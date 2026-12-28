import { apiFetch, downloadProtectedFile, escapeHtml } from "./api.js";

const PAGE_LIMIT = 20;

const _state = {
  bundles: [],
  activeTaskId: "",
  docs: [],
  total: 0,
  passedCount: 0,
  failedCount: 0,
  pendingCount: 0,
  review: null,
  statusFilter: "all",
  searchQuery: "",
  offset: 0,
  executing: false,
  cancelExecution: false,
  execDone: 0,
  execTotal: 0,
  execLabel: "",
  searchTimer: null,
};

function _statusLabel(status) {
  switch (status) {
    case "passed":
      return { text: "QA Đạt", cls: "ok" };
    case "failed":
      return { text: "QA Cảnh báo", cls: "err" };
    case "pending_execution":
    default:
      return { text: "Chưa xuất", cls: "warn" };
  }
}

function _reviewBadge(reviewStatus) {
  switch (reviewStatus) {
    case "approved":
      return { text: "Đã ký duyệt", cls: "ok" };
    case "rejected":
    case "changes_requested":
      return { text: "Cần sửa", cls: "err" };
    default:
      return { text: "Chờ ký HITL #2", cls: "info" };
  }
}

function _bundleLabel(b) {
  const cname = b.company_name || b.task_id;
  const sys = Array.isArray(b.systems) && b.systems.length ? ` • ${b.systems.join(", ")}` : "";
  const counts = `${b.qa_passed_count ?? 0}/${b.doc_count ?? 0} QA đạt`;
  return `${cname}${sys} (${counts})`;
}

async function _loadBundles(ctx) {
  const res = await apiFetch("/api/v1/tg-webapp/hitl2/bundles");
  _state.bundles = Array.isArray(res?.bundles) ? res.bundles : [];
  if (!_state.activeTaskId && _state.bundles.length > 0) {
    _state.activeTaskId = _state.bundles[0].task_id;
  } else if (
    _state.activeTaskId &&
    _state.bundles.length > 0 &&
    !_state.bundles.some((b) => b.task_id === _state.activeTaskId)
  ) {
    // Keep URL-supplied task_id if provided, otherwise fallback safely.
    if (!ctx.initialTaskId) {
      _state.activeTaskId = _state.bundles[0].task_id;
    }
  }
}

async function _loadDocs() {
  if (!_state.activeTaskId) {
    _state.docs = [];
    _state.total = 0;
    _state.passedCount = 0;
    _state.failedCount = 0;
    _state.pendingCount = 0;
    _state.review = null;
    return;
  }
  const params = new URLSearchParams({
    status: _state.statusFilter,
    offset: String(_state.offset),
    limit: String(PAGE_LIMIT),
  });
  if (_state.searchQuery.trim()) {
    params.set("q", _state.searchQuery.trim());
  }
  const data = await apiFetch(
    `/api/v1/tg-webapp/hitl2/${encodeURIComponent(_state.activeTaskId)}/docs?${params.toString()}`
  );
  _state.docs = Array.isArray(data?.docs) ? data.docs : [];
  _state.total = Number(data?.total ?? _state.docs.length);
  _state.passedCount = Number(data?.passed_count ?? 0);
  _state.failedCount = Number(data?.failed_count ?? 0);
  _state.pendingCount = Number(data?.pending_count ?? 0);
  _state.review = data?.review || null;
}

function _renderView(container, ctx) {
  const totalAll = _state.passedCount + _state.failedCount + _state.pendingCount;
  const pageStart = _state.total === 0 ? 0 : _state.offset + 1;
  const pageEnd = Math.min(_state.offset + _state.docs.length, _state.total);
  const hasPrev = _state.offset > 0;
  const hasNext = _state.offset + PAGE_LIMIT < _state.total;
  const bundleStatus = _state.review?.decision || _state.review?.bundle_status || "pending";
  const bundleRevBadge = _reviewBadge(bundleStatus);

  const bundleOptions = _state.bundles.length
    ? _state.bundles
        .map(
          (b) =>
            `<option value="${escapeHtml(b.task_id)}" ${
              b.task_id === _state.activeTaskId ? "selected" : ""
            }>${escapeHtml(_bundleLabel(b))}</option>`
        )
        .join("")
    : `<option value="">Chưa có đợt hồ sơ nào</option>`;

  const filterChips = [
    { id: "all", label: `Tất cả (${totalAll})` },
    { id: "pending_execution", label: `Chưa xuất (${_state.pendingCount})` },
    { id: "passed", label: `QA Đạt (${_state.passedCount})` },
    { id: "failed", label: `QA Lỗi (${_state.failedCount})` },
  ]
    .map(
      (c) =>
        `<button type="button" class="chip ${_state.statusFilter === c.id ? "active" : ""}" data-hitl2-filter="${c.id}">${escapeHtml(c.label)}</button>`
    )
    .join("");

  const execPct =
    _state.execTotal > 0 ? Math.min(100, Math.round((_state.execDone / _state.execTotal) * 100)) : 0;

  const progressBlock = _state.executing
    ? `<div class="progress-wrap">
         <div class="section-header" style="margin-bottom:0;">
           <strong>Đang xuất tuần tự: ${_state.execDone}/${_state.execTotal} (${execPct}%)</strong>
           <button type="button" class="btn btn-danger" id="btnStopSeqExec" style="min-height:36px;padding:4px 10px;">Dừng</button>
         </div>
         <div class="progress-track"><div class="progress-fill" style="width:${execPct}%"></div></div>
         <p class="hint-text">${escapeHtml(_state.execLabel)}</p>
       </div>`
    : "";

  const docCards = !_state.activeTaskId
    ? `<div class="panel-card"><p class="hint-text">Hãy chọn hoặc tạo một đợt hồ sơ để duyệt HITL #2.</p></div>`
    : _state.docs.length === 0
      ? `<div class="panel-card"><p class="hint-text">Không có tài liệu nào khớp bộ lọc hiện tại.</p></div>`
      : _state.docs
          .map((doc) => {
            const st = _statusLabel(doc.status);
            const rv = _reviewBadge(doc.review_status);
            const issuesHtml =
              Array.isArray(doc.qa_issues) && doc.qa_issues.length
                ? `<ul class="issue-list">${doc.qa_issues
                    .slice(0, 4)
                    .map((iss) => `<li>${escapeHtml(iss)}</li>`)
                    .join("")}</ul>`
                : "";
            const canDownload = doc.status === "passed" || doc.status === "failed";
            const dlBtn = canDownload
              ? `<button type="button" class="btn btn-success" data-hitl2-download-doc="${escapeHtml(doc.doc_code)}">Tải .docx</button>`
              : "";
            const execBtnLabel = doc.status === "pending_execution" ? "Xuất tài liệu" : "Chạy lại";
            return `
              <article class="doc-card" data-doc-code="${escapeHtml(doc.doc_code)}">
                <div class="doc-card-head">
                  <div>
                    <span class="doc-code">${escapeHtml(doc.doc_code)}</span>
                    <h3 class="doc-title">${escapeHtml(doc.doc_title || doc.doc_code)}</h3>
                  </div>
                  <span class="status-pill ${st.cls}">${escapeHtml(st.text)}</span>
                </div>
                <div class="doc-meta">
                  <span>Thư mục: ${escapeHtml(doc.subfolder || "—")}</span>
                  <span>Loại: ${escapeHtml(doc.doc_type || "—")}</span>
                  <span class="status-pill ${rv.cls}">${escapeHtml(rv.text)}</span>
                </div>
                ${issuesHtml}
                <div class="btn-row">
                  <button type="button" class="btn btn-secondary" data-hitl2-exec-doc="${escapeHtml(doc.doc_code)}" ${_state.executing ? "disabled" : ""}>${execBtnLabel}</button>
                  ${dlBtn}
                  <button type="button" class="btn btn-ghost" data-hitl2-review-doc="${escapeHtml(doc.doc_code)}" data-decision="approve">Duyệt</button>
                  <button type="button" class="btn btn-ghost" data-hitl2-review-doc="${escapeHtml(doc.doc_code)}" data-decision="reject">Từ chối</button>
                </div>
              </article>
            `;
          })
          .join("");

  container.innerHTML = `
    <section class="panel-card">
      <div class="section-header">
        <div>
          <h2 class="section-title">HITL #2 — Hồ sơ & Tài liệu (76+ docs)</h2>
          <p class="hint-text">Xuất tuần tự chống timeout Vercel, tải .docx / .zip và ký duyệt QA.</p>
        </div>
        <span class="status-pill ${bundleRevBadge.cls}">${escapeHtml(bundleRevBadge.text)}</span>
      </div>

      <label class="field-group">
        <span>Đợt hồ sơ (Task Bundle)</span>
        <div class="btn-row" style="align-items:center;">
          <select id="hitl2BundleSelect" class="control-input" style="flex:1 1 220px;">${bundleOptions}</select>
          <button type="button" id="btnHitl2Reload" class="btn btn-secondary" style="flex:0 0 auto;">Tải lại</button>
        </div>
      </label>

      <div class="kpi-strip">
        <div class="kpi-cell"><span class="kpi-val">${totalAll}</span><span class="kpi-lbl">Tổng TL</span></div>
        <div class="kpi-cell"><span class="kpi-val">${_state.passedCount}</span><span class="kpi-lbl">QA Đạt</span></div>
        <div class="kpi-cell"><span class="kpi-val">${_state.failedCount}</span><span class="kpi-lbl">Cảnh báo</span></div>
        <div class="kpi-cell"><span class="kpi-val">${_state.pendingCount}</span><span class="kpi-lbl">Chưa xuất</span></div>
      </div>

      ${progressBlock}

      <div class="btn-row" style="margin-top:10px;">
        <button type="button" id="btnHitl2SeqExec" class="btn btn-primary" ${
          !_state.activeTaskId || _state.executing ? "disabled" : ""
        }>Xuất tuần tự (${_state.pendingCount} chờ)</button>
        <button type="button" id="btnHitl2DownloadZip" class="btn btn-success" ${
          !_state.activeTaskId || _state.passedCount + _state.failedCount === 0 ? "disabled" : ""
        }>Tải gói .ZIP</button>
        <button type="button" id="btnHitl2BatchExec" class="btn btn-secondary" ${
          !_state.activeTaskId || _state.executing ? "disabled" : ""
        }>Batch nhanh (tùy chọn)</button>
      </div>
    </section>

    <section class="panel-card toolbar-stack">
      <input
        id="hitl2SearchInput"
        type="search"
        class="control-input"
        placeholder="Tìm theo mã tài liệu (SOP-01) hoặc tiêu đề..."
        value="${escapeHtml(_state.searchQuery)}"
      />
      <div class="chip-row">${filterChips}</div>
      <div class="pager-bar">
        <button type="button" id="btnHitl2Prev" class="btn btn-secondary" ${hasPrev ? "" : "disabled"}>← Trước</button>
        <span class="pager-info">Hiển thị ${pageStart}–${pageEnd} / ${_state.total}</span>
        <button type="button" id="btnHitl2Next" class="btn btn-secondary" ${hasNext ? "" : "disabled"}>Sau →</button>
      </div>
    </section>

    <section class="item-list">${docCards}</section>

    <section class="sticky-action-bar">
      <label class="field-group" style="margin-bottom:0;">
        <span>Ghi chú ký duyệt HITL #2</span>
        <input
          id="hitl2ReviewerNote"
          type="text"
          class="control-input"
          placeholder="Nhận xét kiểm tra QA bộ hồ sơ..."
          value="${escapeHtml(_state.review?.reviewer_note || "")}"
        />
      </label>
      <div class="btn-row">
        <button type="button" id="btnHitl2ApproveBundle" class="btn btn-success" ${
          !_state.activeTaskId ? "disabled" : ""
        }>Ký duyệt Bộ hồ sơ</button>
        <button type="button" id="btnHitl2RejectBundle" class="btn btn-danger" ${
          !_state.activeTaskId ? "disabled" : ""
        }>Yêu cầu sửa lại</button>
      </div>
    </section>
  `;

  _bindEvents(container, ctx);
}

async function _executePendingSequentially(container, ctx) {
  if (!_state.activeTaskId || _state.executing) return;
  let pendingDocs = [];
  try {
    const res = await apiFetch(
      `/api/v1/tg-webapp/hitl2/${encodeURIComponent(_state.activeTaskId)}/docs?status=pending_execution&offset=0&limit=200`
    );
    pendingDocs = Array.isArray(res?.docs) ? res.docs : [];
  } catch (err) {
    ctx.toast(err.message || "Không tải được danh sách tài liệu chờ xuất.", "err");
    return;
  }

  if (!pendingDocs.length) {
    ctx.toast("Không còn tài liệu nào đang chờ xuất.", "info");
    return;
  }

  _state.executing = true;
  _state.cancelExecution = false;
  _state.execDone = 0;
  _state.execTotal = pendingDocs.length;
  _state.execLabel = "Đang khởi tạo...";
  _renderView(container, ctx);

  let okCount = 0;
  let failCount = 0;

  for (const doc of pendingDocs) {
    if (_state.cancelExecution) break;
    _state.execLabel = `${doc.doc_code} — ${doc.doc_title || ""}`;
    _renderView(container, ctx);
    try {
      await apiFetch(
        `/api/v1/execute/${encodeURIComponent(_state.activeTaskId)}/doc/${encodeURIComponent(doc.doc_code)}`,
        { method: "POST" }
      );
      okCount += 1;
    } catch (err) {
      failCount += 1;
      ctx.toast(`Lỗi xuất ${doc.doc_code}: ${err.message}`, "err");
      if (err.status === 401 || err.status === 403) break;
    }
    _state.execDone += 1;
  }

  const stopped = _state.cancelExecution;
  _state.executing = false;
  _state.cancelExecution = false;
  ctx.haptic("success");
  ctx.toast(
    stopped
      ? `Đã dừng xuất tuần tự (${okCount} thành công, ${failCount} lỗi).`
      : `Hoàn tất xuất tuần tự: ${okCount}/${pendingDocs.length} tài liệu.`,
    failCount > 0 ? "warn" : "ok"
  );

  await _loadBundles(ctx);
  await _loadDocs();
  _renderView(container, ctx);
}

async function _executeSingleDoc(docCode, container, ctx) {
  if (!_state.activeTaskId || _state.executing) return;
  _state.executing = true;
  _state.execDone = 0;
  _state.execTotal = 1;
  _state.execLabel = `Đang xuất ${docCode}...`;
  _renderView(container, ctx);
  try {
    await apiFetch(
      `/api/v1/execute/${encodeURIComponent(_state.activeTaskId)}/doc/${encodeURIComponent(docCode)}`,
      { method: "POST" }
    );
    _state.execDone = 1;
    ctx.haptic("success");
    ctx.toast(`Đã xuất xong tài liệu ${docCode}.`, "ok");
  } catch (err) {
    ctx.toast(`Lỗi xuất ${docCode}: ${err.message}`, "err");
  } finally {
    _state.executing = false;
    await _loadDocs();
    _renderView(container, ctx);
  }
}

async function _executeBatchOptional(container, ctx) {
  if (!_state.activeTaskId || _state.executing) return;
  const totalAll = _state.passedCount + _state.failedCount + _state.pendingCount;
  const msg =
    totalAll > 15
      ? `Bộ hồ sơ có ${totalAll} tài liệu; chạy Batch 1 lần có thể bị timeout trên Vercel. Bạn vẫn muốn tiếp tục?`
      : "Chạy Batch xuất toàn bộ tài liệu trong 1 lượt?";
  if (typeof window !== "undefined" && !window.confirm(msg)) return;

  _state.executing = true;
  _state.execDone = 0;
  _state.execTotal = Math.max(1, _state.pendingCount || totalAll);
  _state.execLabel = "Đang chạy batch trên server...";
  _renderView(container, ctx);
  try {
    await apiFetch(`/api/v1/execute/${encodeURIComponent(_state.activeTaskId)}`, { method: "POST" });
    ctx.haptic("success");
    ctx.toast("Đã chạy xong Batch toàn bộ hồ sơ.", "ok");
  } catch (err) {
    ctx.toast(`Batch gặp lỗi: ${err.message}. Hãy dùng 'Xuất tuần tự' để an toàn.`, "err");
  } finally {
    _state.executing = false;
    await _loadBundles(ctx);
    await _loadDocs();
    _renderView(container, ctx);
  }
}

async function _submitReview(decision, docCode, note, container, ctx) {
  if (!_state.activeTaskId) return;
  try {
    const res = await apiFetch(
      `/api/v1/tg-webapp/hitl2/${encodeURIComponent(_state.activeTaskId)}/review`,
      {
        method: "POST",
        body: {
          decision,
          doc_code: docCode || null,
          reviewer_note: String(note || "").trim(),
        },
      }
    );
    _state.review = res?.review || _state.review;
    ctx.haptic("success");
    ctx.toast(
      docCode
        ? `Đã ${decision === "approve" ? "duyệt" : "từ chối"} tài liệu ${docCode}.`
        : `Đã cập nhật ký duyệt HITL #2 (${decision === "approve" ? "Đạt" : "Từ chối"}).`,
      "ok"
    );
    await _loadDocs();
    _renderView(container, ctx);
  } catch (err) {
    const msg = err?.detail || err?.message || "Không thể lưu ký duyệt HITL #2.";
    ctx.toast(msg, err?.status === 409 ? "warn" : "err");
  }
}

function _bindEvents(container, ctx) {
  const selectEl = container.querySelector("#hitl2BundleSelect");
  if (selectEl) {
    selectEl.onchange = async (e) => {
      _state.activeTaskId = e.target.value;
      _state.offset = 0;
      ctx.setActiveTaskId(_state.activeTaskId);
      await _loadDocs();
      _renderView(container, ctx);
    };
  }

  const reloadBtn = container.querySelector("#btnHitl2Reload");
  if (reloadBtn) {
    reloadBtn.onclick = async () => {
      await _loadBundles(ctx);
      await _loadDocs();
      _renderView(container, ctx);
      ctx.toast("Đã làm mới danh sách HITL #2.", "info");
    };
  }

  const searchEl = container.querySelector("#hitl2SearchInput");
  if (searchEl) {
    searchEl.oninput = (e) => {
      _state.searchQuery = e.target.value;
      _state.offset = 0;
      if (_state.searchTimer) clearTimeout(_state.searchTimer);
      _state.searchTimer = setTimeout(async () => {
        await _loadDocs();
        _renderView(container, ctx);
      }, 280);
    };
  }

  container.querySelectorAll("[data-hitl2-filter]").forEach((btn) => {
    btn.onclick = async () => {
      _state.statusFilter = btn.dataset.hitl2Filter || "all";
      _state.offset = 0;
      await _loadDocs();
      _renderView(container, ctx);
    };
  });

  const prevBtn = container.querySelector("#btnHitl2Prev");
  if (prevBtn) {
    prevBtn.onclick = async () => {
      _state.offset = Math.max(0, _state.offset - PAGE_LIMIT);
      await _loadDocs();
      _renderView(container, ctx);
    };
  }

  const nextBtn = container.querySelector("#btnHitl2Next");
  if (nextBtn) {
    nextBtn.onclick = async () => {
      if (_state.offset + PAGE_LIMIT < _state.total) {
        _state.offset += PAGE_LIMIT;
        await _loadDocs();
        _renderView(container, ctx);
      }
    };
  }

  const seqBtn = container.querySelector("#btnHitl2SeqExec");
  if (seqBtn) seqBtn.onclick = () => _executePendingSequentially(container, ctx);

  const stopBtn = container.querySelector("#btnStopSeqExec");
  if (stopBtn) {
    stopBtn.onclick = () => {
      _state.cancelExecution = true;
      ctx.toast("Đang dừng sau tài liệu hiện tại...", "warn");
    };
  }

  const batchBtn = container.querySelector("#btnHitl2BatchExec");
  if (batchBtn) batchBtn.onclick = () => _executeBatchOptional(container, ctx);

  const zipBtn = container.querySelector("#btnHitl2DownloadZip");
  if (zipBtn) {
    zipBtn.onclick = async () => {
      try {
        zipBtn.disabled = true;
        await downloadProtectedFile(
          `/api/v1/download/${encodeURIComponent(_state.activeTaskId)}/bundle.zip`,
          `${_state.activeTaskId}_Bo_Ho_So_ISO.zip`
        );
        ctx.toast("Đang tải gói .ZIP bộ hồ sơ...", "ok");
      } catch (err) {
        ctx.toast(`Không tải được .ZIP: ${err.message}`, "err");
      } finally {
        zipBtn.disabled = false;
      }
    };
  }

  container.querySelectorAll("[data-hitl2-exec-doc]").forEach((btn) => {
    btn.onclick = () => _executeSingleDoc(btn.dataset.hitl2ExecDoc, container, ctx);
  });

  container.querySelectorAll("[data-hitl2-download-doc]").forEach((btn) => {
    btn.onclick = async () => {
      const code = btn.dataset.hitl2DownloadDoc;
      try {
        btn.disabled = true;
        await downloadProtectedFile(
          `/api/v1/download/${encodeURIComponent(_state.activeTaskId)}/doc/${encodeURIComponent(code)}`,
          `${code}.docx`
        );
        ctx.toast(`Đã tải ${code}.docx`, "ok");
      } catch (err) {
        ctx.toast(`Lỗi tải ${code}: ${err.message}`, "err");
      } finally {
        btn.disabled = false;
      }
    };
  });

  container.querySelectorAll("[data-hitl2-review-doc]").forEach((btn) => {
    btn.onclick = () => {
      const note = container.querySelector("#hitl2ReviewerNote")?.value || "";
      _submitReview(btn.dataset.hitl2ReviewDoc ? btn.dataset.decision : "approve", btn.dataset.hitl2ReviewDoc, note, container, ctx);
    };
  });

  const appBundleBtn = container.querySelector("#btnHitl2ApproveBundle");
  if (appBundleBtn) {
    appBundleBtn.onclick = () => {
      const note = container.querySelector("#hitl2ReviewerNote")?.value || "";
      _submitReview("approve", null, note, container, ctx);
    };
  }

  const rejBundleBtn = container.querySelector("#btnHitl2RejectBundle");
  if (rejBundleBtn) {
    rejBundleBtn.onclick = () => {
      const note = container.querySelector("#hitl2ReviewerNote")?.value || "";
      _submitReview("reject", null, note, container, ctx);
    };
  }
}

export async function mountHitl2View(container, ctx) {
  if (ctx.activeTaskId) {
    _state.activeTaskId = ctx.activeTaskId;
  }
  container.innerHTML = `<div class="panel-card"><div class="state-box"><div class="spinner"></div><p class="hint-text">Đang tải danh sách hồ sơ HITL #2...</p></div></div>`;
  try {
    await _loadBundles(ctx);
    if (_state.activeTaskId) {
      ctx.setActiveTaskId(_state.activeTaskId);
    }
    await _loadDocs();
    _renderView(container, ctx);
  } catch (err) {
    container.innerHTML = `<div class="panel-card"><p class="error-text">${escapeHtml(err.message || "Lỗi tải HITL #2")}</p></div>`;
  }
}
