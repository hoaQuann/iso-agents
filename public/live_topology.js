/**
 * public/live_topology.js
 * Module độc lập hiển thị sơ đồ dòng chảy Multi-Agent thời gian thực cho iso-agent-platform.
 *
 * Cách dùng từ public/app.js:
 *   window.ISOLiveTopology?.connect(taskId, { autoOpen: true });
 *   window.ISOLiveTopology?.open();
 */
(function () {
  "use strict";

  function escapeHtml(value) {
    if (typeof window.escapeHtml === "function") {
      return window.escapeHtml(String(value ?? ""));
    }
    return String(value ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function buildAuthHeaders() {
    const headers = {};
    try {
      const tok = sessionStorage.getItem("iso_auth_token");
      if (tok) {
        headers["Authorization"] = `Bearer ${tok}`;
      } else {
        const pw = sessionStorage.getItem("iso_access_pw");
        if (pw) headers["X-Access-Password"] = pw;
      }
    } catch (_) {
      // Bỏ qua nếu sessionStorage bị khóa
    }
    return headers;
  }

  function resolveApiBase() {
    if (typeof window.getApiBase === "function") {
      return String(window.getApiBase() || "").replace(/\/+$/, "");
    }
    try {
      const saved = (localStorage.getItem("iso_backend_url") || "").trim().replace(/\/+$/, "");
      if (saved) return saved;
    } catch (_) {
      // Bỏ qua nếu localStorage bị khóa
    }
    const cfgApi = window.ISO_AGENT_CONFIG && window.ISO_AGENT_CONFIG.API_BASE_URL;
    if (typeof cfgApi === "string" && cfgApi.trim()) {
      return cfgApi.replace(/\/+$/, "");
    }
    if (typeof window.API_BASE_URL === "string" && window.API_BASE_URL.trim()) {
      return window.API_BASE_URL.replace(/\/+$/, "");
    }
    if (window.ISO_CONFIG && typeof window.ISO_CONFIG.apiBaseUrl === "string") {
      return window.ISO_CONFIG.apiBaseUrl.replace(/\/+$/, "");
    }
    return "";
  }

  /* Định nghĩa 3 góc nhìn (Views) khớp chính xác với kiến trúc repo hoaquann/iso-agents */
  const VIEWS = {
    iso_pipeline: {
      label: "Hồ sơ ISO (LangGraph)",
      viewBox: "0 0 1288 405",
      zones: [
        { x: 598, y: 20, w: 194, h: 238, label: "LangGraph Send() <= 3" },
        { x: 1114, y: 84, w: 156, h: 176, label: "HITL #3 Biểu mẫu" },
        { x: 355, y: 292, w: 690, h: 96, label: "Shared Resources & Guardrails" },
      ],
      nodes: [
        { id: "intake", title: "SK-01 Intake", sub: "Profile & Org Scan", x: 18, y: 112, w: 122, h: 52 },
        { id: "boss", title: "SK-03 Boss", sub: "MasterDocumentPlan", x: 168, y: 112, w: 128, h: 52 },
        { id: "hitl_1", title: "HITL #1", sub: "Duyệt kế hoạch", x: 324, y: 112, w: 98, h: 52 },
        { id: "drive_router", title: "SK-02 Router", sub: "Drive Tree / Dispatch", x: 450, y: 112, w: 124, h: 52 },

        { id: "sub_agent_1", title: "Sub-Agent 1", sub: "Scope / Context", x: 614, y: 48, w: 162, h: 46 },
        { id: "sub_agent_2", title: "Sub-Agent 2", sub: "Clauses / Control", x: 614, y: 115, w: 162, h: 46 },
        { id: "sub_agent_3", title: "Sub-Agent 3", sub: "Ops / Compliance", x: 614, y: 182, w: 162, h: 46 },

        { id: "specialist", title: "SK-05..08 / Form", sub: "Draft & Tailor AST", x: 826, y: 48, w: 136, h: 48 },
        { id: "formatter", title: "SK-09 Formatter", sub: "TCVN6909 / Chart", x: 826, y: 116, w: 136, h: 48 },
        { id: "qa_critic", title: "SK-10 QA Critic", sub: "3-Tier Verification", x: 826, y: 184, w: 136, h: 48 },
        { id: "hitl_2", title: "HITL #2 / Out", sub: "DOCX BLOB & ZIP", x: 992, y: 184, w: 112, h: 48 },
        { id: "form_builder", title: "Form Builder", sub: "HITL #3 Extract", x: 1126, y: 112, w: 132, h: 48 },
        { id: "hitl_3", title: "HITL #3 Forms", sub: "DOCX / XLSX Gate", x: 1126, y: 192, w: 132, h: 48 },

        { id: "gemini_router", title: "GeminiRouter", sub: "Circuit Breaker / Ollama", x: 376, y: 322, w: 196, h: 50 },
        { id: "rag_7_buckets", title: "7-Bucket RAG", sub: "FTS5 + Vector RRF Cache", x: 602, y: 322, w: 196, h: 50 },
        { id: "python_sandbox", title: "Vault & Sandbox", sub: "AST / 384MB Limit", x: 828, y: 322, w: 196, h: 50 },
      ],
      edges: [
        { from: "intake", to: "boss", d: "M 140 138 L 168 138" },
        { from: "boss", to: "hitl_1", d: "M 296 138 L 324 138" },
        { from: "hitl_1", to: "drive_router", d: "M 422 138 L 450 138" },
        { from: "drive_router", to: "sub_agent_1", d: "M 574 138 C 594 138, 594 71, 614 71" },
        { from: "drive_router", to: "sub_agent_2", d: "M 574 138 L 614 138" },
        { from: "drive_router", to: "sub_agent_3", d: "M 574 138 C 594 138, 594 205, 614 205" },

        { from: "sub_agent_1", to: "specialist", d: "M 776 71 L 826 71" },
        { from: "sub_agent_2", to: "specialist", d: "M 776 138 C 800 138, 800 71, 826 71" },
        { from: "sub_agent_3", to: "specialist", d: "M 776 205 C 804 205, 804 71, 826 71" },

        { from: "specialist", to: "formatter", d: "M 894 96 L 894 116" },
        { from: "formatter", to: "qa_critic", d: "M 894 164 L 894 184" },
        { from: "qa_critic", to: "hitl_2", d: "M 962 208 L 992 208" },
        { from: "qa_critic", to: "specialist", d: "M 962 196 C 986 160, 986 112, 962 74", kind: "retry" },

        { from: "sub_agent_1", to: "gemini_router", d: "M 650 94 C 650 278, 474 265, 474 322", kind: "resource" },
        { from: "sub_agent_2", to: "gemini_router", d: "M 665 161 C 665 280, 474 270, 474 322", kind: "resource" },
        { from: "sub_agent_3", to: "gemini_router", d: "M 680 228 C 680 284, 474 278, 474 322", kind: "resource" },

        { from: "sub_agent_1", to: "rag_7_buckets", d: "M 695 94 L 695 322", kind: "resource" },
        { from: "sub_agent_2", to: "rag_7_buckets", d: "M 702 161 L 702 322", kind: "resource" },
        { from: "sub_agent_3", to: "rag_7_buckets", d: "M 709 228 L 709 322", kind: "resource" },

        { from: "sub_agent_1", to: "python_sandbox", d: "M 740 94 C 740 276, 926 268, 926 322", kind: "resource" },
        { from: "sub_agent_2", to: "python_sandbox", d: "M 748 161 C 748 280, 926 274, 926 322", kind: "resource" },
        { from: "sub_agent_3", to: "python_sandbox", d: "M 756 228 C 756 286, 926 280, 926 322", kind: "resource" },
        { from: "specialist", to: "gemini_router", d: "M 826 84 C 792 84, 792 296, 510 322", kind: "resource" },
        { from: "qa_critic", to: "gemini_router", d: "M 826 216 C 790 250, 560 288, 520 322", kind: "resource" },
        { from: "hitl_2", to: "form_builder", d: "M 1048 184 C 1048 136, 1086 136, 1126 136" },
        { from: "form_builder", to: "hitl_3", d: "M 1192 160 L 1192 192" },
        { from: "form_builder", to: "gemini_router", d: "M 1126 150 C 1068 294, 622 302, 572 322", kind: "resource" },
      ],
    },

    chat_research: {
      label: "Chat & Deep Research",
      viewBox: "0 0 1120 405",
      zones: [
        { x: 690, y: 24, w: 405, h: 355, label: "Research & Tool Engines" },
      ],
      nodes: [
        { id: "gateway", title: "Web / Telegram", sub: "Per-Chat asyncio.Lock", x: 24, y: 170, w: 158, h: 56 },
        { id: "chat_memory", title: "SK-11 Chat Agent", sub: "Hot Memory + FTS5", x: 236, y: 170, w: 172, h: 56 },
        { id: "tool_dispatcher", title: "Tool Loop <= 4", sub: "15 Native Tools", x: 462, y: 170, w: 162, h: 56 },

        { id: "deep_research", title: "Deep Research", sub: "deep_research_engine", x: 714, y: 58, w: 174, h: 52 },
        { id: "searxng", title: "SearXNG / Web", sub: "Search & Crawler", x: 924, y: 58, w: 150, h: 52 },

        { id: "rag_7_buckets", title: "7-Bucket RAG", sub: "Hybrid RRF + Boost", x: 714, y: 172, w: 174, h: 52 },
        { id: "autonomous_loop", title: "Research Loop", sub: "autonomous_research", x: 924, y: 172, w: 150, h: 52 },

        { id: "python_sandbox", title: "Vault & Sandbox", sub: "Python Execution", x: 714, y: 288, w: 174, h: 52 },
        { id: "gemini_router", title: "GeminiRouter", sub: "Cloud / Local Ollama", x: 924, y: 288, w: 150, h: 52 },
      ],
      edges: [
        { from: "gateway", to: "chat_memory", d: "M 182 198 L 236 198" },
        { from: "chat_memory", to: "tool_dispatcher", d: "M 408 198 L 462 198" },
        { from: "tool_dispatcher", to: "deep_research", d: "M 624 198 C 665 198, 665 84, 714 84" },
        { from: "tool_dispatcher", to: "rag_7_buckets", d: "M 624 198 L 714 198", kind: "resource" },
        { from: "tool_dispatcher", to: "python_sandbox", d: "M 624 198 C 665 198, 665 314, 714 314", kind: "resource" },
        { from: "deep_research", to: "searxng", d: "M 888 84 L 924 84", kind: "resource" },
        { from: "deep_research", to: "autonomous_loop", d: "M 888 94 C 906 94, 906 188, 924 188" },
        { from: "rag_7_buckets", to: "autonomous_loop", d: "M 888 198 L 924 198" },
        { from: "python_sandbox", to: "gemini_router", d: "M 888 314 L 924 314", kind: "resource" },
        { from: "chat_memory", to: "gemini_router", d: "M 322 226 C 322 365, 999 378, 999 340", kind: "resource" },
      ],
    },

    evolution: {
      label: "Tự tiến hóa & Quản trị",
      viewBox: "0 0 1120 405",
      zones: [
        { x: 254, y: 22, w: 236, h: 356, label: "Gated Evolution Analyzers" },
      ],
      nodes: [
        { id: "telemetry", title: "Telemetry v2", sub: "20+ Events + Cron 08:30", x: 24, y: 170, w: 172, h: 56 },
        { id: "sk15_evol", title: "SK-15 v2 Skill", sub: "Jaccard & Shadow A/B", x: 274, y: 48, w: 196, h: 48 },
        { id: "sk19_tool_opt", title: "SK-19 Tool Opt", sub: "Repair & Benchmark", x: 274, y: 128, w: 196, h: 48 },
        { id: "sk17_coherence", title: "SK-17 Coherence", sub: "4-Dim Audit (Read-Only)", x: 274, y: 208, w: 196, h: 48 },
        { id: "sk20_advisor", title: "SK-20 Advisor", sub: "AST Code Advisor (0 Write)", x: 274, y: 288, w: 196, h: 48 },

        { id: "sk18_governor", title: "SK-18 Governor", sub: "8-Regex / PII / Policy Gate", x: 556, y: 170, w: 182, h: 56 },
        { id: "secretary", title: "Secretary Agent", sub: "Digest & Scorecard", x: 782, y: 170, w: 146, h: 56 },
        { id: "hitl_tab3", title: "HITL Tab 3", sub: "Human Diff Approval", x: 966, y: 170, w: 132, h: 56 },
      ],
      edges: [
        { from: "telemetry", to: "sk15_evol", d: "M 196 198 C 232 198, 232 72, 274 72" },
        { from: "telemetry", to: "sk19_tool_opt", d: "M 196 198 C 232 198, 232 152, 274 152" },
        { from: "telemetry", to: "sk17_coherence", d: "M 196 198 C 232 198, 232 232, 274 232" },
        { from: "telemetry", to: "sk20_advisor", d: "M 196 198 C 232 198, 232 312, 274 312" },

        { from: "sk15_evol", to: "sk18_governor", d: "M 470 72 C 512 72, 512 198, 556 198" },
        { from: "sk19_tool_opt", to: "sk18_governor", d: "M 470 152 C 512 152, 512 198, 556 198" },
        { from: "sk17_coherence", to: "sk18_governor", d: "M 470 232 C 512 232, 512 198, 556 198" },
        { from: "sk20_advisor", to: "hitl_tab3", d: "M 470 312 C 740 338, 1032 332, 1032 226", kind: "resource" },

        { from: "sk18_governor", to: "secretary", d: "M 738 198 L 782 198" },
        { from: "secretary", to: "hitl_tab3", d: "M 928 198 L 966 198" },
      ],
    },
  };

  class ISOLiveTopology {
    constructor() {
      this.currentView = "iso_pipeline";
      this.currentTaskId = null;
      this.viewChannels = {
        iso_pipeline: null,
        chat_research: null,
        evolution: "evolution",
      };
      this.nodeStatesByView = {
        iso_pipeline: new Map(),
        chat_research: new Map(),
        evolution: new Map(),
      };
      this.nodeStates = this.nodeStatesByView.iso_pipeline;
      this._abortCtrl = null;
      this.pollTimer = null;
      this.demoTimers = [];
      this.edgeTimers = new Map();
      this.selectedNodeId = null;
      this.isMounted = false;
      this.isOpen = false;
    }

    setChannel(viewKey, entityId) {
      if (!VIEWS[viewKey]) return;
      this.viewChannels[viewKey] = entityId ? String(entityId) : null;
    }

    mount() {
      if (this.isMounted) return;
      this.isMounted = true;

      // 1. Nút nổi bật/tắt sơ đồ (không can thiệp layout 4 Tab sẵn có)
      const fab = document.createElement("button");
      fab.id = "iso-topo-fab";
      fab.type = "button";
      fab.className = "iso-topo-fab";
      fab.innerHTML =
        '<span class="iso-topo-fab-dot" id="iso-topo-fab-dot"></span>' +
        '<span>Live Agents</span>';
      fab.addEventListener("click", () => this.toggle());
      document.body.appendChild(fab);

      // 2. Drawer hiển thị sơ đồ SVG + Inspector
      const drawer = document.createElement("aside");
      drawer.id = "iso-topo-drawer";
      drawer.className = "iso-topo-drawer";
      drawer.setAttribute("aria-label", "Live Agent Topology");
      drawer.innerHTML = `
        <div class="iso-topo-header">
          <div class="iso-topo-title-group">
            <h3 class="iso-topo-title">Live Agent Topology</h3>
            <span class="iso-topo-badge" id="iso-topo-task-badge">TASK: STANDBY</span>
            <span class="iso-topo-badge" id="iso-topo-hw-badge">HW: AUTO</span>
            <span class="iso-topo-badge iso-topo-counters" id="iso-topo-counters">RUN 0 · DONE 0 · HITL 0</span>
          </div>
          <div class="iso-topo-controls">
            <div class="iso-topo-tabs" id="iso-topo-tabs"></div>
            <button type="button" class="iso-topo-btn" id="iso-topo-demo-parallel">Mô phỏng Song song</button>
            <button type="button" class="iso-topo-btn" id="iso-topo-demo-seq">Mô phỏng GTX 1650</button>
            <button type="button" class="iso-topo-btn is-close" id="iso-topo-close">Đóng</button>
          </div>
        </div>
        <div class="iso-topo-body">
          <div class="iso-topo-canvas-wrap" id="iso-topo-canvas-wrap"></div>
          <div class="iso-topo-sidebar">
            <div class="iso-topo-inspector" id="iso-topo-inspector">
              <h4>Node Inspector</h4>
              <div>Bấm vào bất kỳ khung Agent nào để xem độ trễ, chế độ phần cứng và tài nguyên đang gọi.</div>
            </div>
            <div class="iso-topo-feed">
              <div class="iso-topo-feed-head">Dòng sự kiện thời gian thực</div>
              <div id="iso-topo-feed-list"></div>
            </div>
          </div>
        </div>
        <div class="iso-topo-legend">
          <span><i class="iso-topo-swatch" style="background:#38bdf8"></i>Đang chạy (Running)</span>
          <span><i class="iso-topo-swatch" style="background:#a78bfa"></i>Gọi RAG / Tool / LLM</span>
          <span><i class="iso-topo-swatch" style="background:#f59e0b"></i>Chờ duyệt HITL</span>
          <span><i class="iso-topo-swatch" style="background:#10b981"></i>Hoàn tất</span>
          <span><i class="iso-topo-swatch" style="background:#ef4444"></i>Lỗi / Vòng lặp Retry</span>
        </div>
      `;
      document.body.appendChild(drawer);

      this.els = {
        fabDot: document.getElementById("iso-topo-fab-dot"),
        drawer,
        taskBadge: document.getElementById("iso-topo-task-badge"),
        hwBadge: document.getElementById("iso-topo-hw-badge"),
        counters: document.getElementById("iso-topo-counters"),
        tabs: document.getElementById("iso-topo-tabs"),
        canvasWrap: document.getElementById("iso-topo-canvas-wrap"),
        inspector: document.getElementById("iso-topo-inspector"),
        feedList: document.getElementById("iso-topo-feed-list"),
      };

      document.getElementById("iso-topo-close").addEventListener("click", () => this.close());
      document.getElementById("iso-topo-demo-parallel").addEventListener("click", () => this.runSimulation("parallel"));
      document.getElementById("iso-topo-demo-seq").addEventListener("click", () => this.runSimulation("sequential"));

      this._renderTabs();
      this._renderSvg(this.currentView);
    }

    open() {
      this.mount();
      this.isOpen = true;
      this.els.drawer.classList.add("is-open");
    }

    close() {
      if (!this.isMounted) return;
      this.isOpen = false;
      this.els.drawer.classList.remove("is-open");
    }

    toggle() {
      if (this.isOpen) this.close();
      else this.open();
    }

    switchView(viewKey, options = {}) {
      if (!VIEWS[viewKey]) return;
      this.currentView = viewKey;
      this.nodeStates = this.nodeStatesByView[viewKey];
      this.selectedNodeId = null;
      this._renderTabs();
      this._renderSvg(viewKey);
      this.nodeStates.forEach((ev) => {
        if (!ev.view || ev.view === viewKey) {
          this._paintNode(ev.node_id, ev.status);
        }
      });
      this._updateCounters();
      if (options.reconnect) {
        this._stopSimulation();
        const ch = this.viewChannels[viewKey];
        if (ch) {
          if (ch !== this.currentTaskId) {
            this.connect(ch, { view: viewKey, keepViewLock: true });
          } else {
            this.els.taskBadge.textContent = `TASK: ${ch.slice(0, 18)}`;
          }
        } else {
          this.disconnect();
          this.els.taskBadge.textContent = "STANDBY";
          this._showFeedNotice(
            viewKey === "chat_research"
              ? "Hãy mở 1 phiên Chat hoặc chạy Deep Research để xem trực tiếp — hoặc bấm Mô phỏng."
              : "Chưa có sự kiện đang chạy ở góc nhìn này — bấm Mô phỏng để xem trước."
          );
        }
      }
    }

    _showFeedNotice(msg) {
      if (!this.els || !this.els.feedList) return;
      const item = document.createElement("div");
      item.className = "iso-topo-feed-item";
      item.innerHTML = `<span>${escapeHtml(msg)}</span><span class="iso-topo-feed-time">${escapeHtml(new Date().toTimeString().slice(0, 8))}</span>`;
      this.els.feedList.prepend(item);
    }

    /**
     * Kết nối tới kênh SSE topology riêng biệt của backend cho một task_id.
     * Có dự phòng REST polling nếu môi trường proxy/serverless ngắt SSE.
     */
    connect(taskId, options = {}) {
      this.mount();
      this._stopSimulation();
      this.disconnect();
      if (!options.keepViewLock) {
        this._manualViewLocked = false;
      }
      const targetView = options.view && VIEWS[options.view] ? options.view : this.currentView;
      this.setChannel(targetView, taskId);
      this.currentView = targetView;
      this.nodeStates = this.nodeStatesByView[targetView];
      this.resetVisualState();

      this.currentTaskId = String(taskId || "default");
      this.els.taskBadge.textContent = `TASK: ${this.currentTaskId.slice(0, 18)}`;
      this.els.fabDot.classList.add("is-live");

      this.switchView(targetView);
      if (options.autoOpen) {
        this.open();
      }

      const apiBase = resolveApiBase();
      const streamUrl = `${apiBase}/api/v1/stream/${encodeURIComponent(this.currentTaskId)}/topology`;
      const ctrl = new AbortController();
      this._abortCtrl = ctrl;

      (async () => {
        try {
          const res = await fetch(streamUrl, {
            method: "GET",
            headers: buildAuthHeaders(),
            signal: ctrl.signal,
          });
          if (!res.ok || !res.body) {
            if (res.status === 401 || res.status === 403) {
              this.disconnect();
              this._showFeedNotice("Kênh trực tiếp này yêu cầu quyền Quản trị viên (hoặc đăng nhập lại). Bạn vẫn có thể bấm Mô phỏng.");
              return;
            }
            if (!ctrl.signal.aborted && !this.pollTimer && this.currentTaskId) {
              this._startRestFallback(this.currentTaskId);
            }
            return;
          }
          const reader = res.body.getReader();
          const decoder = new TextDecoder("utf-8");
          let buffer = "";
          let currentEvent = "message";

          while (!ctrl.signal.aborted) {
            const { value, done } = await reader.read();
            if (done) break;
            buffer += decoder.decode(value, { stream: true });
            let lineEnd;
            while ((lineEnd = buffer.indexOf("\n")) !== -1) {
              const rawLine = buffer.slice(0, lineEnd).replace(/\r$/, "");
              buffer = buffer.slice(lineEnd + 1);
              if (rawLine === "") {
                currentEvent = "message";
                continue;
              }
              if (rawLine.startsWith(":")) continue;
              if (rawLine.startsWith("event:")) {
                currentEvent = rawLine.slice(6).trim();
              } else if (rawLine.startsWith("data:")) {
                const payloadStr = rawLine.slice(5).trim();
                if (currentEvent === "graph_update" && payloadStr) {
                  try {
                    const ev = JSON.parse(payloadStr);
                    this.applyEvent(ev);
                  } catch (_) {
                    // Bỏ qua frame lỗi cú pháp
                  }
                }
              }
            }
          }
          if (!ctrl.signal.aborted && !this.pollTimer && this.currentTaskId) {
            this._startRestFallback(this.currentTaskId);
          }
        } catch (err) {
          if (err && err.name === "AbortError") return;
          if (!ctrl.signal.aborted && !this.pollTimer && this.currentTaskId) {
            this._startRestFallback(this.currentTaskId);
          }
        }
      })();
    }

    disconnect() {
      if (this._abortCtrl) {
        this._abortCtrl.abort();
        this._abortCtrl = null;
      }
      if (this.pollTimer) {
        clearInterval(this.pollTimer);
        this.pollTimer = null;
      }
      if (this.els && this.els.fabDot) {
        this.els.fabDot.classList.remove("is-live");
      }
    }

    applyEvent(ev) {
      if (!ev || !ev.node_id) return;
      const evView = ev.view && VIEWS[ev.view] ? ev.view : this.currentView;
      if (evView !== this.currentView && !this._manualViewLocked) {
        this.switchView(evView);
      }

      const store = this.nodeStatesByView[evView] || this.nodeStates;
      store.set(ev.node_id, ev);
      if (evView === this.currentView) {
        this._paintNode(ev.node_id, ev.status);
        if (ev.edge_from && ev.edge_to) {
          this._pulseEdge(ev.edge_from, ev.edge_to);
        }
        this._updateCounters();
      }

      if (ev.meta && ev.meta.execution_mode) {
        this._updateHwBadge(ev.meta.execution_mode);
      }

      this._appendFeed(ev);

      if (this.selectedNodeId === ev.node_id && evView === this.currentView) {
        this._renderInspector(ev.node_id);
      }
    }

    resetVisualState() {
      this.nodeStates = this.nodeStatesByView[this.currentView];
      this.nodeStates.clear();
      this.edgeTimers.forEach((t) => clearTimeout(t));
      this.edgeTimers.clear();
      if (!this.els) return;
      this.els.feedList.innerHTML = "";
      this._updateCounters();
      this.els.canvasWrap.querySelectorAll(".iso-topo-node").forEach((el) => {
        el.classList.remove(
          "status-running",
          "status-waiting_tool",
          "status-hitl_paused",
          "status-done",
          "status-error"
        );
      });
      this.els.canvasWrap.querySelectorAll(".iso-topo-edge").forEach((el) => {
        el.classList.remove("is-flowing");
      });
    }

    /**
     * Chế độ mô phỏng nhanh theo đúng tab đang chọn (Hồ sơ ISO / Chat & Deep Research / Tự tiến hóa).
     */
    runSimulation(mode = "parallel") {
      const targetView = this.currentView || "iso_pipeline";
      this._stopSimulation();
      this.disconnect();
      this.switchView(targetView);
      this.resetVisualState();
      this.els.taskBadge.textContent = `DEMO: ${targetView.toUpperCase()} (${mode.toUpperCase()})`;
      this.els.fabDot.classList.add("is-live");

      let timeline = [];
      if (targetView === "chat_research") {
        timeline =
          mode === "parallel"
            ? [
                [0, { node_id: "gateway", status: "done", meta: { channel: "web", execution_mode: "parallel" } }],
                [250, { node_id: "chat_memory", status: "running", edge_from: "gateway", edge_to: "chat_memory", meta: { hot_facts: 6 } }],
                [750, { node_id: "tool_dispatcher", status: "waiting_tool", edge_from: "chat_memory", edge_to: "tool_dispatcher", meta: { tools: 15 } }],
                [1100, { node_id: "rag_7_buckets", status: "running", edge_from: "tool_dispatcher", edge_to: "rag_7_buckets", meta: { buckets: ["kb_iso_standards", "kb_vietnam_laws"] } }],
                [1250, { node_id: "deep_research", status: "running", edge_from: "tool_dispatcher", edge_to: "deep_research", meta: { stage: "discover" } }],
                [1400, { node_id: "python_sandbox", status: "running", edge_from: "tool_dispatcher", edge_to: "python_sandbox", meta: { vault_tool: "calc_pareto_80_20" } }],
                [1900, { node_id: "searxng", status: "waiting_tool", edge_from: "deep_research", edge_to: "searxng", meta: { provider: "tavily -> gemini" } }],
                [2500, { node_id: "rag_7_buckets", status: "done", meta: { hits: 8, latency_ms: 194 } }],
                [2650, { node_id: "python_sandbox", status: "done", meta: { status: "ok" } }],
                [2850, { node_id: "searxng", status: "done" }],
                [3000, { node_id: "autonomous_loop", status: "done", edge_from: "deep_research", edge_to: "autonomous_loop", meta: { staged: 2 } }],
                [3150, { node_id: "tool_dispatcher", status: "done" }],
                [3350, { node_id: "gemini_router", status: "running", edge_from: "chat_memory", edge_to: "gemini_router", meta: { model: "gemini-2.5-flash" } }],
                [4200, { node_id: "gemini_router", status: "done", meta: { tokens: 1240 } }],
                [4400, { node_id: "chat_memory", status: "done", meta: { saved_fts5: true } }],
              ]
            : [
                [0, { node_id: "gateway", status: "done", meta: { channel: "telegram", execution_mode: "sequential_gtx1650" } }],
                [300, { node_id: "chat_memory", status: "running", edge_from: "gateway", edge_to: "chat_memory" }],
                [900, { node_id: "tool_dispatcher", status: "waiting_tool", edge_from: "chat_memory", edge_to: "tool_dispatcher" }],
                [1300, { node_id: "rag_7_buckets", status: "running", edge_from: "tool_dispatcher", edge_to: "rag_7_buckets", meta: { embed: "ollama:bge-m3" } }],
                [2100, { node_id: "rag_7_buckets", status: "done" }],
                [2300, { node_id: "tool_dispatcher", status: "done" }],
                [2500, { node_id: "gemini_router", status: "running", edge_from: "chat_memory", edge_to: "gemini_router", meta: { provider: "ollama:qwen2.5:7b" } }],
                [3600, { node_id: "gemini_router", status: "done" }],
                [3800, { node_id: "chat_memory", status: "done" }],
              ];
      } else if (targetView === "evolution") {
        timeline = [
          [0, { node_id: "telemetry", status: "done", meta: { events_24h: 48, execution_mode: mode === "parallel" ? "parallel" : "sequential_gtx1650" } }],
          [350, { node_id: "sk15_evol", status: "running", edge_from: "telemetry", edge_to: "sk15_evol", meta: { clusters: 2 } }],
          [550, { node_id: "sk19_tool_opt", status: "running", edge_from: "telemetry", edge_to: "sk19_tool_opt", meta: { challenger: "N=5" } }],
          [750, { node_id: "sk17_coherence", status: "running", edge_from: "telemetry", edge_to: "sk17_coherence" }],
          [950, { node_id: "sk20_advisor", status: "running", edge_from: "telemetry", edge_to: "sk20_advisor", meta: { read_only: true } }],
          [1700, { node_id: "sk15_evol", status: "done", meta: { shadow_delta: "+6.4%" } }],
          [1950, { node_id: "sk19_tool_opt", status: "done", meta: { winner: "challenger" } }],
          [2200, { node_id: "sk17_coherence", status: "done", meta: { score: 97 } }],
          [2450, { node_id: "sk20_advisor", status: "done", meta: { files_written: 0, critical: 0 } }],
          [2700, { node_id: "sk18_governor", status: "running", edge_from: "sk17_coherence", edge_to: "sk18_governor", meta: { checks: "8-regex + PII" } }],
          [3400, { node_id: "sk18_governor", status: "done", meta: { governance_score: 98 } }],
          [3650, { node_id: "secretary", status: "running", edge_from: "sk18_governor", edge_to: "secretary" }],
          [4200, { node_id: "secretary", status: "done", meta: { exported: "outputs/reports" } }],
          [4450, { node_id: "hitl_tab3", status: "hitl_paused", edge_from: "secretary", edge_to: "hitl_tab3", meta: { pending_review: 2 } }],
        ];
      } else {
        timeline =
          mode === "parallel"
          ? [
              [0, { node_id: "intake", status: "running", meta: { execution_mode: "parallel", doc_code: "QT-IMS-01" } }],
              [500, { node_id: "intake", status: "done", meta: { elapsed_ms: 480 } }],
              [550, { node_id: "boss", status: "running", edge_from: "intake", edge_to: "boss", meta: { execution_mode: "parallel" } }],
              [1100, { node_id: "boss", status: "done", meta: { elapsed_ms: 540 } }],
              [1150, { node_id: "hitl_1", status: "hitl_paused", edge_from: "boss", edge_to: "hitl_1", meta: { note: "Chờ duyệt MasterDocumentPlan" } }],
              [1900, { node_id: "hitl_1", status: "done", meta: { approved: true } }],
              [1950, { node_id: "drive_router", status: "running", edge_from: "hitl_1", edge_to: "drive_router" }],
              [2400, { node_id: "drive_router", status: "done", meta: { fan_out: 3 } }],
              // 3 Sub-Agents chạy SONG SONG đồng thời
              [2450, { node_id: "sub_agent_1", status: "running", edge_from: "drive_router", edge_to: "sub_agent_1", meta: { execution_mode: "parallel", domain: "ISO 9001" } }],
              [2480, { node_id: "sub_agent_2", status: "running", edge_from: "drive_router", edge_to: "sub_agent_2", meta: { execution_mode: "parallel", domain: "ISO 14001" } }],
              [2510, { node_id: "sub_agent_3", status: "running", edge_from: "drive_router", edge_to: "sub_agent_3", meta: { execution_mode: "parallel", domain: "ISO 45001" } }],
              [3000, { node_id: "sub_agent_1", status: "waiting_tool", edge_from: "sub_agent_1", edge_to: "rag_7_buckets", meta: { bucket: "01_iso_standards", latency_ms: 55.4 } }],
              [3050, { node_id: "sub_agent_2", status: "waiting_tool", edge_from: "sub_agent_2", edge_to: "gemini_router", meta: { model: "gemini-flash" } }],
              [3100, { node_id: "sub_agent_3", status: "waiting_tool", edge_from: "sub_agent_3", edge_to: "python_sandbox", meta: { limit_mb: 384 } }],
              [4200, { node_id: "sub_agent_1", status: "done", meta: { elapsed_ms: 1750 } }],
              [4350, { node_id: "sub_agent_2", status: "done", meta: { elapsed_ms: 1870 } }],
              [4500, { node_id: "sub_agent_3", status: "done", meta: { elapsed_ms: 1990 } }],
              [4600, { node_id: "specialist", status: "running", edge_from: "sub_agent_2", edge_to: "specialist", meta: { mode: "drive_template_clone" } }],
              [5400, { node_id: "specialist", status: "done", meta: { elapsed_ms: 800 } }],
              [5450, { node_id: "formatter", status: "running", edge_from: "specialist", edge_to: "formatter", meta: { standard: "TCVN 6909:2001" } }],
              [6000, { node_id: "formatter", status: "done", meta: { elapsed_ms: 550 } }],
              [6050, { node_id: "qa_critic", status: "error", edge_from: "formatter", edge_to: "qa_critic", meta: { issue: "Rò rỉ tên công ty mẫu cũ", retry: "1/3" } }],
              [6650, { node_id: "specialist", status: "running", edge_from: "qa_critic", edge_to: "specialist", meta: { retry: "1/3" } }],
              [7350, { node_id: "specialist", status: "done", meta: { fixed: true } }],
              [7400, { node_id: "formatter", status: "done", edge_from: "specialist", edge_to: "formatter" }],
              [7600, { node_id: "qa_critic", status: "done", edge_from: "formatter", edge_to: "qa_critic", meta: { passed: true, score: 96 } }],
              [7850, { node_id: "hitl_2", status: "done", edge_from: "qa_critic", edge_to: "hitl_2", meta: { ready_docx: "QT-IMS-01.docx" } }],
              [8150, { node_id: "form_builder", status: "running", edge_from: "hitl_2", edge_to: "form_builder", meta: { mode: "drive_template_clone" } }],
              [8750, { node_id: "form_builder", status: "done", meta: { draft_count: 2 } }],
              [8900, { node_id: "hitl_3", status: "hitl_paused", edge_from: "form_builder", edge_to: "hitl_3", meta: { note: "Chờ duyệt biểu mẫu BM-01" } }],
            ]
          : [
              [0, { node_id: "drive_router", status: "done", meta: { execution_mode: "sequential_gtx1650", vram_gb: 4 } }],
              // 3 Sub-Agents chạy TUẦN TỰ từng làn (GTX 1650 4GB VRAM)
              [200, { node_id: "sub_agent_1", status: "running", edge_from: "drive_router", edge_to: "sub_agent_1", meta: { execution_mode: "sequential_gtx1650", queue: "1/3" } }],
              [800, { node_id: "sub_agent_1", status: "waiting_tool", edge_from: "sub_agent_1", edge_to: "rag_7_buckets", meta: { ollama_parallel: 1 } }],
              [1500, { node_id: "sub_agent_1", status: "done", meta: { elapsed_ms: 1300 } }],
              [1600, { node_id: "sub_agent_2", status: "running", edge_from: "drive_router", edge_to: "sub_agent_2", meta: { execution_mode: "sequential_gtx1650", queue: "2/3" } }],
              [2200, { node_id: "sub_agent_2", status: "waiting_tool", edge_from: "sub_agent_2", edge_to: "gemini_router", meta: { provider: "ollama:qwen" } }],
              [2900, { node_id: "sub_agent_2", status: "done", meta: { elapsed_ms: 1300 } }],
              [3000, { node_id: "sub_agent_3", status: "running", edge_from: "drive_router", edge_to: "sub_agent_3", meta: { execution_mode: "sequential_gtx1650", queue: "3/3" } }],
              [3600, { node_id: "sub_agent_3", status: "waiting_tool", edge_from: "sub_agent_3", edge_to: "python_sandbox" }],
              [4300, { node_id: "sub_agent_3", status: "done", meta: { elapsed_ms: 1300 } }],
              [4450, { node_id: "specialist", status: "done", edge_from: "sub_agent_3", edge_to: "specialist" }],
              [4850, { node_id: "formatter", status: "done", edge_from: "specialist", edge_to: "formatter" }],
              [5250, { node_id: "qa_critic", status: "done", edge_from: "formatter", edge_to: "qa_critic" }],
              [5550, { node_id: "hitl_2", status: "done", edge_from: "qa_critic", edge_to: "hitl_2" }],
              [5850, { node_id: "form_builder", status: "running", edge_from: "hitl_2", edge_to: "form_builder" }],
              [6350, { node_id: "form_builder", status: "done", meta: { draft_count: 1 } }],
              [6500, { node_id: "hitl_3", status: "hitl_paused", edge_from: "form_builder", edge_to: "hitl_3" }],
            ];
      }

      timeline.forEach(([delay, ev]) => {
        const timer = setTimeout(() => {
          this.applyEvent({ ts: Date.now() / 1000, view: targetView, ...ev });
        }, delay);
        this.demoTimers.push(timer);
      });
    }

    _stopSimulation() {
      this.demoTimers.forEach((t) => clearTimeout(t));
      this.demoTimers = [];
    }

    _startRestFallback(taskId) {
      const apiBase = resolveApiBase();
      let seenCount = 0;
      const poll = async () => {
        try {
          const res = await fetch(`${apiBase}/api/v1/topology/${encodeURIComponent(taskId)}`, {
            headers: buildAuthHeaders(),
          });
          if (res.status === 401 || res.status === 403) {
            clearInterval(this.pollTimer);
            this.pollTimer = null;
            this.disconnect();
            this._showFeedNotice("Kênh trực tiếp này yêu cầu quyền Quản trị viên (hoặc đăng nhập lại).");
            return;
          }
          if (!res.ok) return;
          const data = await res.json();
          const events = Array.isArray(data.events) ? data.events : [];
          for (let i = seenCount; i < events.length; i++) {
            this.applyEvent(events[i]);
          }
          seenCount = events.length;
        } catch (_) {
          // Thử lại ở chu kỳ tiếp theo
        }
      };
      poll();
      this.pollTimer = setInterval(poll, 1800);
    }

    _renderTabs() {
      this.els.tabs.innerHTML = "";
      Object.entries(VIEWS).forEach(([key, cfg]) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `iso-topo-tab ${key === this.currentView ? "is-active" : ""}`;
        btn.textContent = cfg.label;
        btn.addEventListener("click", () => {
          this._manualViewLocked = true;
          this.switchView(key, { reconnect: true });
        });
        this.els.tabs.appendChild(btn);
      });
    }

    _renderSvg(viewKey) {
      const cfg = VIEWS[viewKey];
      const zonesSvg = cfg.zones
        .map(
          (z) => `
          <rect x="${z.x}" y="${z.y}" width="${z.w}" height="${z.h}" rx="10" class="iso-topo-zone"></rect>
          <text x="${z.x + 12}" y="${z.y + 18}" class="iso-topo-zone-label">${escapeHtml(z.label)}</text>
        `
        )
        .join("");

      const edgesSvg = cfg.edges
        .map((e) => {
          const kindClass = e.kind ? `is-${e.kind}` : "";
          return `<path data-edge="${escapeHtml(e.from)}->${escapeHtml(e.to)}" d="${e.d}" class="iso-topo-edge ${kindClass}" marker-end="url(#iso-topo-arrow)"></path>`;
        })
        .join("");

      const nodesSvg = cfg.nodes
        .map(
          (n) => `
          <g class="iso-topo-node" data-node-id="${escapeHtml(n.id)}">
            <rect x="${n.x}" y="${n.y}" width="${n.w}" height="${n.h}" rx="8"></rect>
            <circle cx="${n.x + 12}" cy="${n.y + 15}" r="4" class="iso-topo-status-dot"></circle>
            <text x="${n.x + 22}" y="${n.y + 19}" class="iso-topo-node-title">${escapeHtml(n.title)}</text>
            <text x="${n.x + 12}" y="${n.y + 37}" class="iso-topo-node-sub">${escapeHtml(n.sub)}</text>
          </g>
        `
        )
        .join("");

      this.els.canvasWrap.innerHTML = `
        <svg class="iso-topo-svg" viewBox="${cfg.viewBox}" xmlns="http://www.w3.org/2000/svg">
          <defs>
            <marker id="iso-topo-arrow" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" markerHeight="6" orient="auto-start-reverse">
              <path d="M 0 1 L 10 5 L 0 9 z" fill="#475569"></path>
            </marker>
          </defs>
          ${zonesSvg}
          ${edgesSvg}
          ${nodesSvg}
        </svg>
      `;

      this.els.canvasWrap.querySelectorAll(".iso-topo-node").forEach((el) => {
        el.addEventListener("click", () => {
          const nodeId = el.getAttribute("data-node-id");
          this.selectedNodeId = nodeId;
          this.els.canvasWrap.querySelectorAll(".iso-topo-node").forEach((n) => n.classList.remove("is-selected"));
          el.classList.add("is-selected");
          this._renderInspector(nodeId);
        });
      });
    }

    _paintNode(nodeId, status) {
      const el = this.els.canvasWrap.querySelector(`.iso-topo-node[data-node-id="${CSS.escape(nodeId)}"]`);
      if (!el) return;
      el.classList.remove(
        "status-running",
        "status-waiting_tool",
        "status-hitl_paused",
        "status-done",
        "status-error"
      );
      if (status && status !== "idle") {
        el.classList.add(`status-${status}`);
      }
    }

    _pulseEdge(from, to) {
      const key = `${from}->${to}`;
      const el = this.els.canvasWrap.querySelector(`.iso-topo-edge[data-edge="${CSS.escape(key)}"]`);
      if (!el) return;
      el.classList.add("is-flowing");
      clearTimeout(this.edgeTimers.get(key));
      const timer = setTimeout(() => {
        el.classList.remove("is-flowing");
      }, 1800);
      this.edgeTimers.set(key, timer);
    }

    _updateHwBadge(mode) {
      const text = String(mode).toUpperCase();
      this.els.hwBadge.textContent = `HW: ${text}`;
      this.els.hwBadge.classList.remove("mode-parallel", "mode-sequential");
      if (text.includes("SEQ") || text.includes("YELLOW") || text.includes("1650")) {
        this.els.hwBadge.classList.add("mode-sequential");
      } else {
        this.els.hwBadge.classList.add("mode-parallel");
      }
    }

    _updateCounters() {
      if (!this.els || !this.els.counters) return;
      let runCount = 0;
      let doneCount = 0;
      let hitlCount = 0;
      this.nodeStates.forEach((ev) => {
        if (ev.status === "running" || ev.status === "waiting_tool") runCount += 1;
        else if (ev.status === "done") doneCount += 1;
        else if (ev.status === "hitl_paused") hitlCount += 1;
      });
      this.els.counters.textContent = `RUN ${runCount} · DONE ${doneCount} · HITL ${hitlCount}`;
    }

    _renderInspector(nodeId) {
      const ev = this.nodeStates.get(nodeId);
      const nodeDef = VIEWS[this.currentView]?.nodes.find((n) => n.id === nodeId);
      const title = nodeDef ? `${nodeDef.title} (${nodeDef.sub})` : nodeId;
      const status = ev ? ev.status : "idle";
      const metaText = ev ? JSON.stringify(ev.meta || {}, null, 2) : "Chưa có sự kiện cho khung này.";
      const isHitl = ["hitl_1", "hitl_2", "hitl_3", "hitl_tab3"].includes(nodeId);
      const targetTab = nodeId === "hitl_tab3" ? "knowledge" : "builder";
      const jumpBtnHtml = isHitl
        ? `<button type="button" class="iso-topo-jump-btn" id="iso-topo-jump-hitl" data-jump-tab="${targetTab}">Đi tới khu vực duyệt</button>`
        : "";

      this.els.inspector.innerHTML = `
        <h4>Node Inspector</h4>
        <div><strong>${escapeHtml(title)}</strong></div>
        <div class="iso-topo-inspector-status">Trạng thái: <code>${escapeHtml(status)}</code></div>
        ${jumpBtnHtml}
        <pre>${escapeHtml(metaText)}</pre>
      `;

      const jumpBtn = document.getElementById("iso-topo-jump-hitl");
      if (jumpBtn) {
        jumpBtn.addEventListener("click", () => {
          this.close();
          const tabBtn = document.querySelector(`.tab-btn[data-tab="${targetTab}"]`);
          if (tabBtn) tabBtn.click();
          const panel =
            nodeId === "hitl_3"
              ? document.getElementById("hitl3Panel") || document.getElementById("hitlPanel")
              : document.getElementById("hitlPanel");
          if (panel && typeof panel.scrollIntoView === "function") {
            panel.scrollIntoView({ behavior: "smooth", block: "start" });
          }
        });
      }
    }

    _appendFeed(ev) {
      const item = document.createElement("div");
      item.className = "iso-topo-feed-item";
      const d = ev.ts ? new Date(ev.ts * 1000) : new Date();
      const timeStr = d.toTimeString().slice(0, 8);
      const edgeStr = ev.edge_from && ev.edge_to ? ` (${ev.edge_from} -> ${ev.edge_to})` : "";
      item.innerHTML = `
        <span><strong>${escapeHtml(ev.node_id)}</strong>: ${escapeHtml(ev.status)}${escapeHtml(edgeStr)}</span>
        <span class="iso-topo-feed-time">${escapeHtml(timeStr)}</span>
      `;
      this.els.feedList.prepend(item);
      while (this.els.feedList.children.length > 40) {
        this.els.feedList.removeChild(this.els.feedList.lastChild);
      }
    }
  }

  const instance = new ISOLiveTopology();
  window.ISOLiveTopology = instance;

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => instance.mount());
  } else {
    instance.mount();
  }
})();