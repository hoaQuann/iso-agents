import { apiFetch, downloadProtectedFile, escapeHtml } from "./api.js";

const _state = {
  sessions: [],
  activeSessionId: "",
  deckTitle: "",
  companyName: "",
  lifecycleStatus: "",
  slides: [],
  currentIndex: 0,
  showNotes: false,
  busy: false,
  touchStartX: null,
  touchStartY: null,
};

function _formatVnd(val) {
  const num = Number(val || 0);
  if (!Number.isFinite(num) || num <= 0) return "";
  return `${Math.round(num).toLocaleString("vi-VN")} đ`;
}

function _sessionLabel(s) {
  const cname = s.company_name || s.session_id;
  const status = s.lifecycle_status || "DRAFT_DEMO";
  const total = _formatVnd(s.total_vnd);
  return `${cname} • ${status}${total ? ` • ${total}` : ""}`;
}

function _isAgreedOrLater(status) {
  return [
    "AGREED_FINAL",
    "AGREED",
    "CONTRACTED",
    "PROJECT_ACTIVE",
    "HANDED_OFF_TO_DELIVERY",
    "COMPLETED",
  ].includes(String(status || "").toUpperCase());
}

function _canExportFiles(ctx) {
  return Boolean(ctx?.user?.is_admin || ctx?.user?.permissions?.can_export_sales_files);
}

async function _loadSessions(ctx) {
  const res = await apiFetch("/api/v1/sales/sessions?limit=50");
  _state.sessions = Array.isArray(res?.sessions) ? res.sessions : [];
  if (!_state.activeSessionId && _state.sessions.length > 0) {
    _state.activeSessionId = _state.sessions[0].session_id;
  } else if (
    _state.activeSessionId &&
    _state.sessions.length > 0 &&
    !_state.sessions.some((s) => s.session_id === _state.activeSessionId) &&
    !ctx.activeSessionId
  ) {
    _state.activeSessionId = _state.sessions[0].session_id;
  }
}

async function _loadSlides() {
  if (!_state.activeSessionId) {
    _state.slides = [];
    _state.deckTitle = "";
    _state.companyName = "";
    _state.lifecycleStatus = "";
    _state.currentIndex = 0;
    return;
  }

  let data = null;
  try {
    data = await apiFetch(
      `/api/v1/tg-webapp/sales/${encodeURIComponent(_state.activeSessionId)}/slides`
    );
  } catch (err) {
    if (err.status !== 404) throw err;
    // Fallback to full session detail if /tg-webapp/sales/{id}/slides is unavailable.
    const detail = await apiFetch(
      `/api/v1/sales/sessions/${encodeURIComponent(_state.activeSessionId)}`
    );
    const sess = detail?.session || {};
    const payload = sess?.payload || {};
    const deck = payload?.deck || {};
    data = {
      session_id: _state.activeSessionId,
      company_name: sess.company_name || payload?.customer_profile?.company_name || "",
      lifecycle_status: sess.lifecycle_status || payload?.lifecycle_status || "",
      deck_title: deck.deck_title || `Pitch Deck — ${sess.company_name || _state.activeSessionId}`,
      slides: Array.isArray(deck.slides) ? deck.slides : [],
    };
  }

  _state.deckTitle = data?.deck_title || "";
  _state.companyName = data?.company_name || "";
  _state.lifecycleStatus = data?.lifecycle_status || "";
  _state.slides = Array.isArray(data?.slides) ? data.slides : [];
  if (_state.currentIndex >= _state.slides.length) {
    _state.currentIndex = 0;
  }
}

function _jumpToSlideId(targetSlideId, container, ctx) {
  const idx = _state.slides.findIndex((s) => s.slide_id === targetSlideId);
  if (idx >= 0) {
    _state.currentIndex = idx;
    ctx.haptic("light");
    _renderView(container, ctx);
  } else {
    ctx.toast(`Không tìm thấy slide '${targetSlideId}'.`, "warn");
  }
}

async function _openHtmlPreviewDrawer(ctx) {
  if (!_state.activeSessionId) return;
  try {
    const res = await apiFetch(
      `/api/v1/sales/sessions/${encodeURIComponent(_state.activeSessionId)}/preview/slides`,
      { rawResponse: true }
    );
    const html = await res.text();
    ctx.openModal(`Xem trước HTML Slides (${_state.companyName || _state.activeSessionId})`, (bodyEl) => {
      const iframe = document.createElement("iframe");
      iframe.className = "preview-iframe";
      iframe.setAttribute("sandbox", "allow-scripts allow-same-origin");
      iframe.setAttribute("title", "Sales Pitch Deck Preview");
      iframe.srcdoc = html;
      bodyEl.appendChild(iframe);
    });
  } catch (err) {
    ctx.toast(err.message || "Không tải được bản xem trước HTML.", "err");
  }
}

async function _agreeSession(container, ctx) {
  if (!_state.activeSessionId || _state.busy) return;
  if (
    typeof window !== "undefined" &&
    !window.confirm(`Xác nhận chốt trạng thái AGREED cho phiên ${_state.companyName || _state.activeSessionId}?`)
  ) {
    return;
  }
  _state.busy = true;
  _renderView(container, ctx);
  try {
    const res = await apiFetch(
      `/api/v1/sales/sessions/${encodeURIComponent(_state.activeSessionId)}/agree`,
      {
        method: "POST",
        body: {
          approved_by: ctx.user?.display_name || ctx.user?.username || "Sales",
          notes: "Chốt Agreed từ Telegram Mini App",
        },
      }
    );
    const nextStatus = res?.session?.lifecycle_status || "AGREED_FINAL";
    _state.lifecycleStatus = nextStatus;
    _state.sessions = _state.sessions.map((s) =>
      s.session_id === _state.activeSessionId ? { ...s, lifecycle_status: nextStatus } : s
    );
    ctx.haptic("success");
    ctx.toast(`Đã chốt trạng thái ${nextStatus}.`, "ok");
  } catch (err) {
    ctx.toast(err.message || "Không thể chốt Agreed.", "err");
  } finally {
    _state.busy = false;
    _renderView(container, ctx);
  }
}

async function _finalizeAndDownload(kind, container, ctx) {
  if (!_state.activeSessionId || _state.busy || !_canExportFiles(ctx)) return;
  _state.busy = true;
  _renderView(container, ctx);
  try {
    const finRes = await apiFetch(
      `/api/v1/sales/sessions/${encodeURIComponent(_state.activeSessionId)}/finalize`,
      {
        method: "POST",
        body: { export_formats: ["md", "html", "docx", "pptx", "charts"] },
      }
    );
    const exported = finRes?.session?.exported_files || finRes?.session?.generated_files || {};
    const candidates =
      kind === "pptx"
        ? ["presentation_pptx", "pptx"]
        : ["methodology_docx", "docx", "quotation_docx"];
    const fileKey = candidates.find((k) => Boolean(exported[k])) || (kind === "pptx" ? "pptx" : "docx");
    const safeName = (_state.companyName || _state.activeSessionId)
      .replace(/[^a-zA-Z0-9_\-\u00C0-\u1EF9 ]+/g, "_")
      .trim()
      .replace(/\s+/g, "_");
    const ext = kind === "pptx" ? "pptx" : "docx";
    await downloadProtectedFile(
      `/api/v1/sales/sessions/${encodeURIComponent(_state.activeSessionId)}/files/${encodeURIComponent(fileKey)}`,
      `${safeName}_PitchDeck.${ext}`
    );
    ctx.haptic("success");
    ctx.toast(`Đã xuất & tải tệp ${ext.toUpperCase()} (${fileKey}).`, "ok");
  } catch (err) {
    ctx.toast(err.message || `Không xuất được tệp ${kind.toUpperCase()}.`, "err");
  } finally {
    _state.busy = false;
    _renderView(container, ctx);
  }
}

function _renderSlideStage(slide, total, container, ctx) {
  if (!slide) {
    return `<div class="panel-card"><p class="hint-text">Phiên Sales này chưa có dữ liệu Pitch Deck.</p></div>`;
  }

  const kpis = Array.isArray(slide.kpi_cards) ? slide.kpi_cards : [];
  const kpiHtml = kpis.length
    ? `<div class="slide-kpi-grid">${kpis
        .map((c) => {
          const lbl = c?.label || c?.title || "";
          const val = c?.value || c?.val || "";
          const note = c?.note || c?.hint || "";
          return `<div class="slide-kpi-card">
            <span class="slide-kpi-label">${escapeHtml(lbl)}</span>
            <span class="slide-kpi-value">${escapeHtml(val)}</span>
            ${note ? `<span class="slide-kpi-note">${escapeHtml(note)}</span>` : ""}
          </div>`;
        })
        .join("")}</div>`
    : "";

  const bullets = Array.isArray(slide.bullets) ? slide.bullets : [];
  const bulletsHtml = bullets.length
    ? `<ul class="slide-bullets">${bullets.map((b) => `<li>${escapeHtml(b)}</li>`).join("")}</ul>`
    : "";

  const headers = Array.isArray(slide.table_headers) ? slide.table_headers : [];
  const rows = Array.isArray(slide.table_rows) ? slide.table_rows : [];
  const tableHtml = headers.length
    ? `<div class="table-scroll">
         <table class="slide-table">
           <thead><tr>${headers.map((h) => `<th>${escapeHtml(h)}</th>`).join("")}</tr></thead>
           <tbody>${rows
             .map((r) => `<tr>${(Array.isArray(r) ? r : []).map((cell) => `<td>${escapeHtml(cell)}</td>`).join("")}</tr>`)
             .join("")}</tbody>
         </table>
       </div>`
    : "";

  const navBtns = Array.isArray(slide.nav_buttons) ? slide.nav_buttons : [];
  const navHtml = navBtns.length
    ? `<div class="btn-row">${navBtns
        .map(
          (b) =>
            `<button type="button" class="btn btn-secondary" data-jump-slide="${escapeHtml(
              b.target_slide_id || ""
            )}">${escapeHtml(b.label || b.target_slide_id || "Đi tới")}</button>`
        )
        .join("")}</div>`
    : "";

  const calloutHtml = slide.callout
    ? `<div class="slide-callout">${escapeHtml(slide.callout)}</div>`
    : "";

  const notesHtml = slide.speaker_notes
    ? `<div>
         <button type="button" id="btnToggleSpeakerNotes" class="btn btn-ghost btn-block">
           ${_state.showNotes ? "Ẩn gợi ý lời thoại Sales" : "Hiện gợi ý lời thoại Sales"}
         </button>
         ${
           _state.showNotes
             ? `<div class="speaker-notes-box" style="margin-top:8px;">${escapeHtml(slide.speaker_notes)}</div>`
             : ""
         }
       </div>`
    : "";

  return `
    <article id="slideSwipeStage" class="slide-stage">
      <div class="slide-header-meta">
        <span class="doc-code">Slide ${_state.currentIndex + 1} / ${total}</span>
        <div class="badge-row">
          ${slide.option_tag ? `<span class="status-pill info">${escapeHtml(slide.option_tag)}</span>` : ""}
          ${slide.slide_id ? `<span class="status-pill ok">${escapeHtml(slide.slide_id)}</span>` : ""}
        </div>
      </div>

      <div>
        <h3 class="slide-title">${escapeHtml(slide.title || `Slide ${_state.currentIndex + 1}`)}</h3>
        ${slide.subtitle ? `<p class="slide-subtitle">${escapeHtml(slide.subtitle)}</p>` : ""}
      </div>

      ${kpiHtml}
      ${bulletsHtml}
      ${tableHtml}
      ${calloutHtml}
      ${navHtml}
      ${notesHtml}

      <div class="pager-bar">
        <button type="button" id="btnSlidePrev" class="btn btn-secondary" ${_state.currentIndex <= 0 ? "disabled" : ""}>← Trước</button>
        <span class="pager-info">Vuốt ngang hoặc chạm</span>
        <button type="button" id="btnSlideNext" class="btn btn-secondary" ${_state.currentIndex >= total - 1 ? "disabled" : ""}>Sau →</button>
      </div>
    </article>
  `;
}

function _renderView(container, ctx) {
  const canExport = _canExportFiles(ctx);
  const total = _state.slides.length;
  const currentSlide = _state.slides[_state.currentIndex] || null;

  const sessionOptions = _state.sessions.length
    ? _state.sessions
        .map(
          (s) =>
            `<option value="${escapeHtml(s.session_id)}" ${
              s.session_id === _state.activeSessionId ? "selected" : ""
            }>${escapeHtml(_sessionLabel(s))}</option>`
        )
        .join("")
    : `<option value="">Chưa có phiên Sales nào</option>`;

  const quickTargets = [
    { id: "cover", label: "Bìa" },
    { id: "exec_summary", label: "Tóm tắt" },
    { id: "method_pa1", label: "PA1 (08 bước)" },
    { id: "method_pa2", label: "PA2 (05 bước)" },
    { id: "compare_hub", label: "So sánh PA1/PA2" },
    { id: "timeline", label: "Lộ trình" },
    { id: "pricing_summary", label: "Báo giá" },
  ].filter((t) => _state.slides.some((s) => s.slide_id === t.id));

  const quickPillsHtml = quickTargets.length
    ? `<div class="chip-row">${quickTargets
        .map((t) => {
          const isActive = currentSlide?.slide_id === t.id;
          return `<button type="button" class="chip ${isActive ? "active" : ""}" data-jump-slide="${escapeHtml(
            t.id
          )}">${escapeHtml(t.label)}</button>`;
        })
        .join("")}</div>`
    : "";

  const slideDotsHtml = total
    ? `<div class="slide-dots">${_state.slides
        .map(
          (s, idx) =>
            `<button type="button" class="slide-dot-btn ${
              idx === _state.currentIndex ? "active" : ""
            }" data-slide-idx="${idx}" aria-label="Slide ${idx + 1}">${idx + 1}</button>`
        )
        .join("")}</div>`
    : "";

  const exportButtonsHtml = canExport
    ? `<button type="button" id="btnExportPptx" class="btn btn-primary" ${
         !_state.activeSessionId || _state.busy ? "disabled" : ""
       }>Xuất & Tải PPTX</button>
       <button type="button" id="btnExportDocx" class="btn btn-secondary" ${
         !_state.activeSessionId || _state.busy ? "disabled" : ""
       }>Xuất & Tải DOCX</button>`
    : "";

  container.innerHTML = `
    <section class="panel-card toolbar-stack">
      <div class="section-header" style="margin-bottom:0;">
        <div>
          <h2 class="section-title">Sales Pitch Deck (10–12 Slides)</h2>
          <p class="hint-text">${escapeHtml(_state.deckTitle || "Trình chiếu di động & xuất hồ sơ chào giá")}</p>
        </div>
        ${
          _state.lifecycleStatus
            ? `<span class="status-pill ${
                _isAgreedOrLater(_state.lifecycleStatus) ? "ok" : "info"
              }">${escapeHtml(_state.lifecycleStatus)}</span>`
            : ""
        }
      </div>

      <label class="field-group" style="margin-bottom:0;">
        <span>Phiên Sales (CRM Session)</span>
        <div class="btn-row" style="align-items:center;">
          <select id="salesSessionSelect" class="control-input" style="flex:1 1 220px;">${sessionOptions}</select>
          <button type="button" id="btnSalesReload" class="btn btn-secondary" style="flex:0 0 auto;">Tải lại</button>
        </div>
      </label>

      ${quickPillsHtml}
      ${slideDotsHtml}
    </section>

    ${_renderSlideStage(currentSlide, total, container, ctx)}

    <section class="sticky-action-bar">
      <div class="btn-row">
        <button type="button" id="btnPreviewSlidesHtml" class="btn btn-secondary" ${
          !_state.activeSessionId || _state.busy ? "disabled" : ""
        }>Xem bản HTML</button>
        <button type="button" id="btnAgreeSalesSession" class="btn btn-success" ${
          !_state.activeSessionId || _state.busy || _isAgreedOrLater(_state.lifecycleStatus) ? "disabled" : ""
        }>${_isAgreedOrLater(_state.lifecycleStatus) ? "Đã chốt Agreed" : "Chốt Agreed"}</button>
        ${exportButtonsHtml}
      </div>
    </section>
  `;

  _bindEvents(container, ctx);
}

function _bindEvents(container, ctx) {
  const sel = container.querySelector("#salesSessionSelect");
  if (sel) {
    sel.onchange = async (e) => {
      _state.activeSessionId = e.target.value;
      _state.currentIndex = 0;
      ctx.setActiveSessionId(_state.activeSessionId);
      await _loadSlides();
      _renderView(container, ctx);
    };
  }

  const reloadBtn = container.querySelector("#btnSalesReload");
  if (reloadBtn) {
    reloadBtn.onclick = async () => {
      await _loadSessions(ctx);
      await _loadSlides();
      _renderView(container, ctx);
      ctx.toast("Đã làm mới Pitch Deck.", "info");
    };
  }

  container.querySelectorAll("[data-slide-idx]").forEach((btn) => {
    btn.onclick = () => {
      const idx = Number(btn.dataset.slideIdx);
      if (Number.isInteger(idx) && idx >= 0 && idx < _state.slides.length) {
        _state.currentIndex = idx;
        ctx.haptic("light");
        _renderView(container, ctx);
      }
    };
  });

  container.querySelectorAll("[data-jump-slide]").forEach((btn) => {
    btn.onclick = () => _jumpToSlideId(btn.dataset.jumpSlide, container, ctx);
  });

  const prevBtn = container.querySelector("#btnSlidePrev");
  if (prevBtn) {
    prevBtn.onclick = () => {
      if (_state.currentIndex > 0) {
        _state.currentIndex -= 1;
        ctx.haptic("light");
        _renderView(container, ctx);
      }
    };
  }

  const nextBtn = container.querySelector("#btnSlideNext");
  if (nextBtn) {
    nextBtn.onclick = () => {
      if (_state.currentIndex < _state.slides.length - 1) {
        _state.currentIndex += 1;
        ctx.haptic("light");
        _renderView(container, ctx);
      }
    };
  }

  const notesBtn = container.querySelector("#btnToggleSpeakerNotes");
  if (notesBtn) {
    notesBtn.onclick = () => {
      _state.showNotes = !_state.showNotes;
      _renderView(container, ctx);
    };
  }

  const stage = container.querySelector("#slideSwipeStage");
  if (stage) {
    stage.addEventListener(
      "touchstart",
      (e) => {
        const t = e.touches?.[0];
        if (!t) return;
        _state.touchStartX = t.clientX;
        _state.touchStartY = t.clientY;
      },
      { passive: true }
    );
    stage.addEventListener(
      "touchend",
      (e) => {
        if (_state.touchStartX === null) return;
        const t = e.changedTouches?.[0];
        if (!t) return;
        const dx = t.clientX - _state.touchStartX;
        const dy = t.clientY - (_state.touchStartY ?? t.clientY);
        _state.touchStartX = null;
        _state.touchStartY = null;
        if (Math.abs(dx) < 48 || Math.abs(dx) < Math.abs(dy)) return;
        if (dx < 0 && _state.currentIndex < _state.slides.length - 1) {
          _state.currentIndex += 1;
          ctx.haptic("light");
          _renderView(container, ctx);
        } else if (dx > 0 && _state.currentIndex > 0) {
          _state.currentIndex -= 1;
          ctx.haptic("light");
          _renderView(container, ctx);
        }
      },
      { passive: true }
    );
  }

  const previewBtn = container.querySelector("#btnPreviewSlidesHtml");
  if (previewBtn) previewBtn.onclick = () => _openHtmlPreviewDrawer(ctx);

  const agreeBtn = container.querySelector("#btnAgreeSalesSession");
  if (agreeBtn) agreeBtn.onclick = () => _agreeSession(container, ctx);

  const pptxBtn = container.querySelector("#btnExportPptx");
  if (pptxBtn) pptxBtn.onclick = () => _finalizeAndDownload("pptx", container, ctx);

  const docxBtn = container.querySelector("#btnExportDocx");
  if (docxBtn) docxBtn.onclick = () => _finalizeAndDownload("docx", container, ctx);
}

export async function mountPitchDeckView(container, ctx) {
  if (!ctx?.user?.is_admin && !ctx?.user?.permissions?.can_use_sales) {
    container.innerHTML = `<div class="panel-card"><p class="error-text">Tài khoản không có quyền truy cập Sales Pitch Deck.</p></div>`;
    return;
  }
  if (ctx.activeSessionId) {
    _state.activeSessionId = ctx.activeSessionId;
  }
  container.innerHTML = `<div class="panel-card"><div class="state-box"><div class="spinner"></div><p class="hint-text">Đang tải Sales Pitch Deck...</p></div></div>`;
  try {
    await _loadSessions(ctx);
    if (_state.activeSessionId) {
      ctx.setActiveSessionId(_state.activeSessionId);
    }
    await _loadSlides();
    _renderView(container, ctx);
  } catch (err) {
    container.innerHTML = `<div class="panel-card"><p class="error-text">${escapeHtml(err.message || "Lỗi tải Sales Pitch Deck")}</p></div>`;
  }
}

export const mountSalesDeckView = mountPitchDeckView;
