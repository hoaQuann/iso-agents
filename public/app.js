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
  storageMode: "local_sqlite",
  storageLabel: "SQLite cục bộ (data/iso_agent.db)",
  selectedChatBuckets: new Set(),
  uploadedOrgTree: null,
  uploadedOrgPdfPath: null,
  uploadedFlowchart: null,
  uploadedFlowchartPath: null,
};

function getApiBase() {
  const paramUrl = new URLSearchParams(window.location.search).get("backend");
  if (paramUrl !== null) {
    const cleanParam = paramUrl.trim().replace(/\/+$/, "");
    localStorage.setItem("iso_backend_url", cleanParam);
    return cleanParam;
  }
  const saved = (localStorage.getItem("iso_backend_url") || "").trim().replace(/\/+$/, "");
  if (saved) return saved;
  const cfg = (window.ISO_AGENT_CONFIG && window.ISO_AGENT_CONFIG.API_BASE_URL) || "";
  return String(cfg).trim().replace(/\/+$/, "");
}

function getAccessPassword() {
  return sessionStorage.getItem("iso_access_pw") || "";
}

function apiUrl(path) {
  const base = getApiBase();
  const full = base ? `${base}${path}` : path;
  const pw = getAccessPassword();
  if (pw && path.startsWith("/api/v1/download/")) {
    const sep = full.includes("?") ? "&" : "?";
    return `${full}${sep}pw=${encodeURIComponent(pw)}`;
  }
  return full;
}

async function api(path, options = {}) {
  const headers = new Headers(options.headers || {});
  const pw = getAccessPassword();
  if (pw && !headers.has("X-Access-Password")) {
    headers.set("X-Access-Password", pw);
  }
  let res = await fetch(apiUrl(path), { ...options, headers });
  if (res.status === 401) {
    const entered = window.prompt("Hệ thống đang bật mã bảo vệ Cloudflare Tunnel. Vui lòng nhập mã truy cập (ACCESS_PASSWORD):");
    if (entered !== null && entered.trim()) {
      sessionStorage.setItem("iso_access_pw", entered.trim());
      headers.set("X-Access-Password", entered.trim());
      res = await fetch(apiUrl(path), { ...options, headers });
    }
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const err = await res.json();
      detail = err.detail || JSON.stringify(err);
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

function escapeHtml(text) {
  return String(text || "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;");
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
      <select class="conf-type">
        <option value="Hợp quy (QCVN)" ${data.type === "Hợp quy (QCVN)" ? "selected" : ""}>Hợp quy (QCVN)</option>
        <option value="Hợp chuẩn (TCVN / TCCS)" ${data.type === "Hợp chuẩn (TCVN / TCCS)" ? "selected" : ""}>Hợp chuẩn (TCVN / TCCS)</option>
      </select>
    </td>
    <td><input class="conf-code" type="text" value="${escapeHtml(data.code || "")}" placeholder="VD: QCVN 16:2023/BXD" /></td>
    <td><input class="conf-prod" type="text" value="${escapeHtml(data.product || "")}" placeholder="Tên sản phẩm áp dụng" /></td>
    <td><input class="conf-method" type="text" value="${escapeHtml(data.method || "Phương thức 5 (PT5)")}" /></td>
    <td><button type="button" class="btn btn-secondary btn-sm btn-rm-row">×</button></td>
  `;
  tr.querySelector(".btn-rm-row").onclick = () => tr.remove();
  tbody.appendChild(tr);
}

function addTraineeRow(data = {}) {
  const tbody = document.getElementById("traineeTableBody");
  const tr = document.createElement("tr");
  tr.innerHTML = `
    <td><input class="tr-name" type="text" value="${escapeHtml(data.full_name || "")}" placeholder="Họ và tên" /></td>
    <td><input class="tr-pos" type="text" value="${escapeHtml(data.position || "")}" placeholder="Chức vụ" /></td>
    <td><input class="tr-dept" type="text" value="${escapeHtml(data.department || "")}" placeholder="Phòng ban" /></td>
    <td><input class="tr-note" type="text" value="${escapeHtml(data.note || "")}" placeholder="Ghi chú" /></td>
    <td><button type="button" class="btn btn-secondary btn-sm btn-rm-row">×</button></td>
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
      const res = await fetch(apiUrl("/health"), { signal: ctrl.signal });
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
        uploadHint.textContent = `Tải tệp .md, .txt, .docx, .pdf (cả lớp chữ & scan ảnh) hoặc .xlsx trực tiếp — dữ liệu được lưu bền vững vào ${state.storageLabel}.`;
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
        ? `<span class="pill pill-warn">${llmLabel}</span>`
        : `<span class="pill pill-ok">${llmLabel}</span>`;
      let hwBadge = "";
      if (h.hardware_fit && h.hardware_fit !== "cloud_managed") {
        const hwClass = h.hardware_fit === "green" ? "pill-ok" : h.hardware_fit === "yellow" ? "pill-warn" : "pill-danger";
        const vramTxt = h.vram_total_mb ? `${h.vram_free_mb}/${h.vram_total_mb}MB VRAM` : `${h.ram_free_mb || 0}MB RAM`;
        hwBadge = `<span class="pill ${hwClass}" title="${escapeHtml(h.hardware_recommendation || "")}">HW: ${escapeHtml(h.hardware_fit.toUpperCase())} • ${vramTxt} • ctx ${h.effective_num_ctx || 4096}</span>`;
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

  wrap.innerHTML = `<span class="pill pill-warn">Chưa kết nối Backend Docker</span>`;
  document.getElementById("sessionList").innerHTML =
    `<div class="empty-hint">Chưa kết nối tới Backend Docker. Hãy mở mục <strong>Kết nối Backend Docker</strong> bên dưới để dán URL Render (<code>https://iso-agent-backend.onrender.com</code>) hoặc cập nhật <code>vercel.json</code>.</div>`;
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
    div.innerHTML = `
      <div style="flex:1; min-width:0;">
        <div class="session-title">${escapeHtml(s.title)}</div>
        <div class="session-sub">${escapeHtml(s.status)} • ${(s.updated_at || "").replace("T", " ").slice(0, 16)}</div>
      </div>
      <button class="session-del" title="Xóa phiên">×</button>
    `;
    div.onclick = (e) => {
      if (e.target.classList.contains("session-del")) return;
      openSession(s.session_id);
    };
    div.querySelector(".session-del").onclick = async (e) => {
      e.stopPropagation();
      if (!confirm(`Xóa phiên '${s.title}' và toàn bộ lịch sử trò chuyện của phiên này?`)) return;
      await api(`/api/v1/conversations/${s.session_id}`, { method: "DELETE" });
      if (state.activeSessionId === s.session_id) state.activeSessionId = null;
      await refreshSessionList();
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
    renderHitlPlan(state.activeTaskId, wf.master_plan, detail.generated_documents || []);
  } else {
    state.activeTaskId = null;
    state.activePlan = null;
    document.getElementById("hitlPanel").classList.add("hidden");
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

function renderChatMessages(messages) {
  const wrap = document.getElementById("chatMessages");
  if (!messages.length) {
    wrap.innerHTML = `
      <div class="empty-chat">
        <h3>Trợ lý ISO AI có trí nhớ bền vững</h3>
        <p>Hãy bắt đầu trò chuyện hoặc chuyển sang tab <strong>Biểu mẫu 3 Khối & HITL</strong> để lập bộ hồ sơ ISO. Toàn bộ hội thoại của bạn sẽ được lưu vĩnh viễn theo phiên này.</p>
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
      return `
        <div class="msg-row ${roleClass}">
          <div class="msg-meta">${escapeHtml(who)} • ${(m.created_at || "").replace("T", " ").slice(0, 19)}</div>
          <div class="msg-bubble">${escapeHtml(m.content)}${cites}${factSaved}${stagedList}</div>
        </div>`;
    })
    .join("");
  wrap.scrollTop = wrap.scrollHeight;
}

async function sendChatMessage(e) {
  e.preventDefault();
  const input = document.getElementById("chatInput");
  const text = input.value.trim();
  if (!text || !state.activeSessionId) return;

  const btn = document.getElementById("btnSendChat");
  btn.disabled = true;
  input.value = "";

  try {
    const buckets = Array.from(state.selectedChatBuckets);
    await api(`/api/v1/conversations/${state.activeSessionId}/chat`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ message: text, buckets: buckets.length ? buckets : null }),
    });
    await Promise.all([openSession(state.activeSessionId, true), loadStagingDigest()]);
  } catch (err) {
    alert("Lỗi gửi tin nhắn: " + err.message);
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

function renderHitlPlan(taskId, plan, generatedDocs = []) {
  const panel = document.getElementById("hitlPanel");
  panel.classList.remove("hidden");
  document.getElementById("hitlTaskBadge").textContent = `Task: ${taskId}`;
  document.getElementById("hitlSummary").textContent = plan.summary_vi || "";

  const doneMap = new Map(generatedDocs.map((d) => [d.doc_code, d]));
  const tbody = document.getElementById("planTableBody");
  tbody.innerHTML = plan.documents
    .map((d) => {
      const done = doneMap.get(d.doc_code);
      const statusCell = done
        ? `<a class="btn btn-success btn-sm" href="${apiUrl(`/api/v1/download/${taskId}/doc/${encodeURIComponent(d.doc_code)}`)}">Tải .docx (${done.qa_passed ? "QA Đạt" : "Cảnh báo"})</a>`
        : `<span class="pill pill-info" id="doc-status-${escapeHtml(d.doc_code)}">Chờ phê duyệt</span>`;
      const tplHint = d.selected_template_path
        ? `<div class="hint-text" style="margin-top:2px;font-size:11px;opacity:0.85;">Mẫu Drive: <code>${escapeHtml(d.selected_template_path)}</code></div>`
        : "";
      const actionBadge = d.action === "CLONE_TEMPLATE" ? "CLONE MẪU GỐC" : d.action;
      return `
        <tr>
          <td style="text-align:center;"><input type="checkbox" class="plan-doc-check" value="${escapeHtml(d.doc_code)}" checked /></td>
          <td><strong>${escapeHtml(d.doc_code)}</strong></td>
          <td>${escapeHtml(d.doc_title)}${tplHint}</td>
          <td><span class="pill pill-info">${escapeHtml(actionBadge)}</span></td>
          <td>${escapeHtml(d.owner_specialist)}</td>
          <td>${escapeHtml((d.rag_buckets || []).join(", "))}</td>
          <td>${statusCell}</td>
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
    zipBtn.href = apiUrl(`/api/v1/download/${taskId}/bundle.zip`);
    zipBtn.classList.remove("hidden");
  } else {
    zipBtn.classList.add("hidden");
  }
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
        cell.outerHTML = `<a class="btn btn-success btn-sm" href="${apiUrl(`/api/v1/download/${state.activeTaskId}/doc/${encodeURIComponent(d.doc_code)}`)}">Tải .docx (${badge})</a>`;
      }
    }

    text.textContent = `Hoàn tất ${completed}/${docs.length} tài liệu Word chuẩn TCVN 6909:2001 và đã lưu bền vững vào DB!`;
    const zipBtn = document.getElementById("btnDownloadZip");
    zipBtn.href = apiUrl(`/api/v1/download/${state.activeTaskId}/bundle.zip`);
    zipBtn.classList.remove("hidden");
    await openSession(state.activeSessionId, true);
  } catch (err) {
    alert("Lỗi khi xuất tài liệu: " + err.message);
  } finally {
    btn.disabled = false;
  }
}

/* ============================================================================
 * 4. KNOWLEDGE HUB (DRIVE TREE, 6 BUCKETS RAG, SKILLS & LONG-TERM MEMORY)
 * ============================================================================ */

let cachedBucketEntries = [];

async function loadKnowledgeTab() {
  const [tree, bucketsInfo] = await Promise.all([api("/api/v1/drive/tree"), api("/api/v1/rag/buckets")]);
  document.getElementById("driveMeta").textContent = `Chế độ: ${tree.mode} • Tổng số nút: ${tree.total_nodes}`;
  document.getElementById("driveTreePre").textContent = tree.ascii_tree || "(Trống)";

  const sel = document.getElementById("ragUploadBucket");
  const syncSel = document.getElementById("driveSyncBucketOverride");
  const chips = document.getElementById("chatBucketChips");
  const entries = Object.entries(bucketsInfo.buckets || {});
  cachedBucketEntries = entries;

  sel.innerHTML = entries
    .map(([id, info]) => `<option value="${id}">${id} — ${escapeHtml(info.name)} (${(bucketsInfo.stats || {})[id] || 0} chunks)</option>`)
    .join("");

  if (syncSel) {
    syncSel.innerHTML =
      `<option value="">Tự động phân loại khoa học vào 7 kho (Khuyên dùng)</option>` +
      entries
        .map(([id, info]) => `<option value="${id}">Ép nạp toàn bộ vào: ${id} — ${escapeHtml(info.name)}</option>`)
        .join("");
  }

  chips.innerHTML = "";
  for (const [id] of entries) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = `chip ${state.selectedChatBuckets.has(id) ? "selected" : ""}`;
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

  await Promise.all([loadStagingDigest(), loadLearningGovernorHub()]);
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

async function loadStagingDigest() {
  try {
    const digest = await api("/api/v1/staging/digest?warn_before_hours=48");
    const banner = document.getElementById("stagingAlertBanner");
    const bannerText = document.getElementById("stagingAlertText");
    const tabBtn = document.getElementById("tabBtnKnowledge");

    if (tabBtn) {
      tabBtn.textContent = digest.total_pending > 0
        ? `3. Drive, RAG & Vá Skill (${digest.total_pending})`
        : "3. Drive, RAG & Vá Skill";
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
        "Trí nhớ hội thoại hiện đang TỰ ĐỘNG lưu thẳng vĩnh viễn vào Trí nhớ Dài hạn (Tab 4) và FTS5 — không lưu tạm 7 ngày, không làm bẩn 7 kho RAG gốc. Mục này hiện không có đề xuất vá Skill (skills/*.md) nào chờ duyệt.";
      listEl.innerHTML = "";
      return;
    }

    metaEl.textContent =
      `Hiện có ${digest.total_pending} mục chờ duyệt thủ công (chủ yếu là đề xuất vá file Skill sau khi QA tự sửa lỗi — không tự động ghi đè để đảm bảo an toàn).`;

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
        const isSkillPatch = it.entry_type === "skill_patch";
        const typePill = isSkillPatch
          ? `<span class="pill pill-warn">SKILL PATCH (SK-15)</span>`
          : `<span class="pill pill-info">TRI THỨC RAG</span>`;
        const expPill = it.expiring_soon
          ? `<span class="pill pill-danger">SẮP HẾT HẠN — còn ${it.hours_remaining}h</span>`
          : `<span class="pill pill-info">Còn ${it.days_remaining} ngày (${it.hours_remaining}h)</span>`;
        const bSelHtml = isSkillPatch
          ? `<option value="skill_evolution" selected>Thư viện Skills (Backup + Khóa Frontmatter)</option>`
          : bucketOpts
              .map(([bid, binfo]) => `<option value="${bid}" ${bid === it.suggested_bucket ? "selected" : ""}>${bid} — ${escapeHtml(binfo.name)}</option>`)
              .join("");
        const approveLabel = isSkillPatch ? "Duyệt vá Skill (tự backup _history/)" : "Lưu vĩnh viễn vào Kho RAG";
        return `
          <div class="staging-item-box ${it.expiring_soon ? "urgent" : ""}" data-cid="${escapeHtml(it.candidate_id)}">
            <div class="staging-item-head">
              <div>
                ${typePill} <strong>[${escapeHtml(it.candidate_id)}] ${escapeHtml(it.title)}</strong>
                <div class="hint-text">Phân loại: <strong>${escapeHtml(it.category_label)}</strong> • Độ tin cậy: ${Math.round(it.confidence_score * 100)}% • Phiên: <code>${escapeHtml(it.session_id)}</code></div>
              </div>
              <div>${expPill}</div>
            </div>
            <div class="hint-text" style="color:#1e293b; white-space:pre-wrap; margin-top:6px;">${escapeHtml(it.synthesized_content)}</div>
            <div class="staging-item-controls">
              <label class="label-small">${isSkillPatch ? "Đích áp dụng:" : "Kho RAG đích:"}</label>
              <select class="stg-bucket" ${isSkillPatch ? "disabled" : ""}>${bSelHtml}</select>
              <label class="label-small">Quyết định:</label>
              <select class="stg-decision">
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

async function runSyncDriveToRag() {
  const btn = document.getElementById("btnSyncDriveToRag");
  const statusEl = document.getElementById("driveSyncStatus");
  const resBox = document.getElementById("driveSyncResultBox");
  btn.disabled = true;
  statusEl.textContent = `Đang quét cây Google Drive → Agent 9 (SK-14) nhận diện tag & tự chuyển Gemini OCR cho PDF scan → nạp vào ${state.storageLabel}...`;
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
    alert("Bạn hãy chọn 'Lưu vĩnh viễn vào Kho RAG' hoặc 'Không lưu (Loại bỏ)' cho ít nhất 1 mục.");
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
        <h4>${escapeHtml(s.skill_id)} — ${escapeHtml(s.name)}</h4>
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
  initCheckGrids();
  addConformityRow({ type: "Hợp quy (QCVN)", code: "QCVN 16:2023/BXD", product: "Cấu kiện kim loại xây dựng", method: "Phương thức 5 (PT5)" });
  addConformityRow({ type: "Hợp chuẩn (TCVN / TCCS)", code: "TCVN 7570:2006", product: "Cốt liệu cho bê tông và vữa", method: "Phương thức 5 (PT5)" });
  addTraineeRow({ full_name: "Nguyễn Văn An", position: "Trưởng phòng QA/QC", department: "Phòng Quản lý Chất lượng (QA/QC)", note: "Đánh giá viên trưởng" });
  addTraineeRow({ full_name: "Trần Thị Bình", position: "Quản đốc phân xưởng", department: "Phân xưởng Sản xuất", note: "" });

  // Tab switching
  document.querySelectorAll(".tab-btn").forEach((btn) => {
    btn.onclick = () => {
      document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
      if (btn.dataset.tab === "knowledge") loadKnowledgeTab();
      if (btn.dataset.tab === "skills") loadSkillsAndMemory();
    };
  });

  // Conditional branch toggles
  document.getElementById("fModeConsulting").onchange = (e) =>
    document.getElementById("consultingSection").classList.toggle("hidden", !e.target.checked);
  document.getElementById("fModeTraining").onchange = (e) =>
    document.getElementById("trainingSection").classList.toggle("hidden", !e.target.checked);

  document.getElementById("btnAddConfRow").onclick = () => addConformityRow();
  document.getElementById("btnAddTraineeRow").onclick = () => addTraineeRow();
  document.getElementById("btnRunPlan").onclick = runStep1Plan;
  document.getElementById("btnApproveExecute").onclick = runStep2PerDocExecution;
  document.getElementById("chatForm").onsubmit = sendChatMessage;
  document.getElementById("btnRefreshDrive").onclick = loadKnowledgeTab;
  document.getElementById("btnSyncDriveToRag").onclick = runSyncDriveToRag;
  document.getElementById("btnRefreshStaging").onclick = loadStagingDigest;
  document.getElementById("btnRefreshGovernor").onclick = loadLearningGovernorHub;
  document.getElementById("btnRunLearningGovernor").onclick = runLearningGovernorNow;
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

  document.getElementById("btnNewSession").onclick = async () => {
    const created = await api("/api/v1/conversations", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ title: "Phiên tư vấn ISO mới" }),
    });
    await refreshSessionList(created.session_id);
  };

  // Multimodal file uploads
  document.getElementById("fOrgPdf").onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    const res = await api("/api/v1/upload/org-pdf", { method: "POST", body: fd });
    state.uploadedOrgTree = res.org_tree;
    state.uploadedOrgPdfPath = res.saved_path;
    const pre = document.getElementById("orgTreePreview");
    pre.textContent = res.ascii_tree;
    pre.classList.remove("hidden");
  };

  document.getElementById("fFlowImg").onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    const res = await api("/api/v1/upload/flowchart-image", { method: "POST", body: fd });
    state.uploadedFlowchart = res.production_flow;
    state.uploadedFlowchartPath = res.saved_path;
    document.getElementById("flowStatus").textContent = `Đã scan lưu đồ sản xuất (${res.production_flow.steps.length} công đoạn).`;
  };

  document.getElementById("fTraineeFile").onchange = async (e) => {
    const file = e.target.files[0];
    if (!file) return;
    const fd = new FormData();
    fd.append("file", file);
    const res = await api("/api/v1/upload/trainees", { method: "POST", body: fd });
    document.getElementById("traineeTableBody").innerHTML = "";
    res.trainees.forEach((t) => addTraineeRow(t));
  };

  // RAG upload & search
  document.getElementById("ragUploadForm").onsubmit = async (e) => {
    e.preventDefault();
    const file = document.getElementById("ragUploadFile").files[0];
    const bucket = document.getElementById("ragUploadBucket").value;
    if (!file) return;
    const fd = new FormData();
    fd.append("bucket", bucket);
    fd.append("file", file);
    const res = await api("/api/v1/rag/upload", { method: "POST", body: fd });
    document.getElementById("ragUploadStatus").textContent = `Đã nạp thành công '${res.file_name}' vào ${res.bucket} (${res.chunks_added} chunks).`;
    await loadKnowledgeTab();
  };

  document.getElementById("btnTestRag").onclick = async () => {
    const q = document.getElementById("ragQueryInput").value.trim();
    if (!q) return;
    const res = await api("/api/v1/rag/search", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ query: q, top_k_per_bucket: 2 }),
    });
    document.getElementById("ragSearchResults").innerHTML = res.results
      .map(
        (h) => `
        <div class="sub-box">
          <div class="sub-box-title">${escapeHtml(h.bucket)} • ${escapeHtml(h.source_file)} (Score: ${h.score})</div>
          <div class="hint-text">${escapeHtml(h.content.slice(0, 350))}...</div>
        </div>`
      )
      .join("");
  };

  const backendInput = document.getElementById("backendUrlInput");
  if (backendInput) {
    backendInput.value = getApiBase();
    document.getElementById("btnSaveBackendUrl").onclick = async () => {
      const clean = backendInput.value.trim().replace(/\/+$/, "");
      localStorage.setItem("iso_backend_url", clean);
      const ok = await loadHealth();
      if (ok) {
        await Promise.all([loadKnowledgeTab(), refreshSessionList()]);
      }
    };
  }

  const healthy = await loadHealth();
  if (healthy) {
    await Promise.all([loadKnowledgeTab(), refreshSessionList()]);
  }
});
