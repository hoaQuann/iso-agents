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

  /* Định nghĩa 4 góc nhìn (Views) khớp chính xác với kiến trúc repo hoaquann/iso-agents */
  const VIEWS = {
    sales_pipeline: {
      label: "Tư vấn Sales (8 Agents)",
      viewBox: "0 0 1320 430",
      zones: [
        { x: 16, y: 18, w: 432, h: 266, label: "1. Intake, OCR & 4D HS/VSIC/IAF Verifier (SK-21..22)" },
        { x: 468, y: 18, w: 386, h: 266, label: "2. Lộ trình, Báo giá 4×7 & 12-Slide Deck (SK-23)" },
        { x: 874, y: 18, w: 430, h: 266, label: "3. QA Critic, CRM Gate, TCVN 6909 & Handoff (SK-24)" },
        { x: 168, y: 312, w: 984, h: 100, label: "4. Dual-Track Knowledge, CRM Memory & Local/Cloud LLM Bridge" },
      ],
      nodes: [
        { id: "sales_guardrails", title: "Guardrails & PII", sub: "Che CCCD · Giữ MST", x: 32, y: 54, w: 182, h: 48, desc: "Kiểm tra prompt injection, che CCCD/thẻ/API key và bảo toàn Mã số thuế doanh nghiệp." },
        { id: "sales_intake_ocr", title: "SK-21 Intake & OCR", sub: "6 Nhóm · Vision ĐKKD", x: 32, y: 130, w: 182, h: 48, desc: "Chuẩn hóa 6 nhóm thông tin khách hàng, bóc tách tin nhắn thô, OCR ảnh/PDF ĐKKD & kiểm tra đa địa điểm." },
        { id: "sales_classifier", title: "SK-21 Classifier", sub: "Quy mô Ha/NV · 8 Ngành", x: 248, y: 54, w: 184, h: 48, desc: "Phân hạng quy mô kép (Ha nông nghiệp hoặc Nhân sự/Phòng ban) & khớp ranh giới từ Unicode trên 8 nhóm ngành + IT/HSE boost." },
        { id: "sales_hs_scanner", title: "SK-22 HS / FTS5", sub: "2,424 Dòng Thuế · 28 Ngành", x: 248, y: 130, w: 184, h: 48, desc: "Lọc từ dừng nghiệp vụ, mở rộng song ngữ Việt–Anh, loại dòng 'trừ/other than' và trích đúng mã nhánh trên cây Biểu thuế XNK." },
        { id: "sales_code_verifier", title: "4D Code Verifier", sub: "HS↔VSIC↔IAF↔ISO22003", x: 248, y: 206, w: 184, h: 48, desc: "Cổng xác minh 4 chiều: tách Dịch vụ phi hàng hóa vs Hàng hóa, khóa khớp Heading 4 số Chương HS ↔ VSIC ↔ IAF và chặn rò rỉ ISO 22003 sang ngành phi thực phẩm." },

        { id: "sales_roadmap", title: "SK-23 Roadmap", sub: "PDCA · Mốc M1–M10", x: 488, y: 54, w: 168, h: 48, desc: "Xây dựng Phương pháp luận triển khai PA1 (Chuyên sâu 8 bước) / PA2 (Cơ bản 5 bước) và lịch trình M1–M10." },
        { id: "sales_pricing_fx", title: "Pricing 4×7 & FX", sub: "PA1/PA2 · VAT 5% · VCB", x: 488, y: 130, w: 168, h: 48, desc: "Tính mandays theo quy mô, phí chuẩn hóa PA2, IMS 80%/60%, phụ cấp học viên, IAF, Layout, TCCS/QCVN/OCOP, VAT 5% & tỷ giá VCB." },
        { id: "sales_deck", title: "SK-23 Slide Deck", sub: "12 Slides Thuyết trình", x: 676, y: 92, w: 162, h: 52, desc: "Tổng hợp bộ Pitch Deck 12 trang chuẩn tư vấn doanh nghiệp gắn mã HS/VSIC/IAF đã xác minh." },
        { id: "sales_copilot", title: "SK-24 Copilot SSE", sub: "Tinh chỉnh & Ghi nhớ", x: 580, y: 206, w: 174, h: 48, desc: "Nhận yêu cầu đột biến báo giá/tiêu chuẩn/chiết khấu qua SSE, lưu SessionRevision và trích ký ức dài hạn." },

        { id: "sales_qa_critic", title: "SK-24 QA Critic", sub: "7 Bất biến · Tự sửa <=3x", x: 892, y: 92, w: 174, h: 52, desc: "Kiểm định 7 bất biến tất định (toán học PA1/PA2, khóa IAF=0, Layout, học viên, trần CK RBAC, gỡ rò rỉ ISO 22003, NFC & 12 slides) kèm vòng tự sửa <= 3 lần." },
        { id: "sales_hitl_crm", title: "RBAC & CRM Gate", sub: "Duyệt CK · Hợp đồng · M1–10", x: 892, y: 206, w: 174, h: 48, desc: "Kiểm soát trần chiết khấu RBAC (Admin duyệt vượt trần), chốt phiên bản, ký Hợp đồng và theo dõi M1–M10." },
        { id: "sales_exporters", title: "TCVN 6909 Export", sub: "QC 8/8 · DOCX/PPTX/ZIP", x: 1102, y: 74, w: 184, h: 52, desc: "Xuất 9+ định dạng (DOCX 3 section Portrait/Landscape/Portrait, PPTX 12 slides, SVG/PNG 300 DPI, ZIP) qua cổng PDCA QC 8/8." },
        { id: "sales_handoff", title: "Handoff HITL #1", sub: "Chuyển giao sang Tab 2", x: 1102, y: 190, w: 184, h: 52, desc: "Chuyển giao toàn bộ hồ sơ khách hàng, phạm vi & tiêu chuẩn đã chốt sang luồng xây dựng tài liệu ISO (Tab 2 HITL #1)." },

        { id: "sales_hs_fts_db", title: "HS FTS5 & 28 Catalog", sub: "Lọc từ dừng · Dịch vụ/Hàng", x: 194, y: 344, w: 288, h: 52, desc: "Bảng độc lập sales_hs_catalog_fts (2,424 chunks Biểu thuế XNK) + từ điển 28 nhóm ngành VSIC 2018 / 39 mã IAF ID 1." },
        { id: "sales_rag_memory", title: "2-Tier RAG & CRM Mem", sub: "9 Kho RBAC · Ký ức KH", x: 516, y: 344, w: 288, h: 52, desc: "Truy xuất song song kho Tổng quát (Luật, ISO, Hợp quy, Sản phẩm) + Kho Sales Playbook + client_long_term_memory theo owner_id." },
        { id: "sales_llm_bridge", title: "SalesLLMBridge", sub: "Ollama Qwen/Gemma · Gemini", x: 838, y: 344, w: 288, h: 52, desc: "Cầu nối đa mô hình hỗ trợ chạy Local Ollama (qwen2.5:7b / gemma3:12b), Gemini Cloud Vision OCR và chế độ Mock tất định." },
      ],
      edges: [
        { from: "sales_guardrails", to: "sales_intake_ocr", d: "M 123 102 L 123 130" },
        { from: "sales_guardrails", to: "sales_hs_scanner", d: "M 214 78 C 232 78, 232 146, 248 146" },
        { from: "sales_guardrails", to: "sales_copilot", d: "M 214 86 C 430 245, 500 230, 580 230", kind: "resource" },
        { from: "sales_intake_ocr", to: "sales_classifier", d: "M 214 146 C 232 146, 232 78, 248 78" },
        { from: "sales_intake_ocr", to: "sales_rag_memory", d: "M 150 178 C 150 296, 560 296, 610 344", kind: "resource" },
        { from: "sales_classifier", to: "sales_hs_scanner", d: "M 340 102 L 340 130" },
        { from: "sales_hs_scanner", to: "sales_code_verifier", d: "M 340 178 L 340 206" },
        { from: "sales_hs_scanner", to: "sales_hs_fts_db", d: "M 304 178 C 280 260, 290 300, 310 344", kind: "resource" },
        { from: "sales_classifier", to: "sales_llm_bridge", d: "M 432 70 C 660 32, 920 280, 940 344", kind: "resource" },
        { from: "sales_intake_ocr", to: "sales_llm_bridge", d: "M 182 178 C 260 305, 840 305, 890 344", kind: "resource" },

        { from: "sales_code_verifier", to: "sales_roadmap", d: "M 432 222 C 462 222, 456 78, 488 78" },
        { from: "sales_code_verifier", to: "sales_pricing_fx", d: "M 432 230 C 462 230, 462 154, 488 154" },
        { from: "sales_roadmap", to: "sales_deck", d: "M 656 78 C 666 78, 666 110, 676 110" },
        { from: "sales_pricing_fx", to: "sales_deck", d: "M 656 154 C 666 154, 666 128, 676 128" },
        { from: "sales_copilot", to: "sales_roadmap", d: "M 610 206 C 590 140, 580 112, 572 102" },
        { from: "sales_copilot", to: "sales_pricing_fx", d: "M 620 206 C 600 185, 585 182, 572 178" },
        { from: "sales_copilot", to: "sales_rag_memory", d: "M 660 254 L 660 344", kind: "resource" },
        { from: "sales_copilot", to: "sales_llm_bridge", d: "M 754 236 C 830 268, 910 305, 955 344", kind: "resource" },

        { from: "sales_deck", to: "sales_qa_critic", d: "M 838 118 L 892 118" },
        { from: "sales_qa_critic", to: "sales_pricing_fx", d: "M 940 92 C 870 30, 650 30, 572 130", kind: "retry" },
        { from: "sales_qa_critic", to: "sales_exporters", d: "M 1066 108 L 1102 100" },
        { from: "sales_qa_critic", to: "sales_hitl_crm", d: "M 979 144 L 979 206" },
        { from: "sales_hitl_crm", to: "sales_handoff", d: "M 1066 226 L 1102 216" },
      ],
    },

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
        { id: "tool_dispatcher", title: "Tool Loop <= 4", sub: "22 Native RBAC Tools", x: 462, y: 170, w: 162, h: 56 },

        { id: "deep_research", title: "Deep Research", sub: "deep_research_engine", x: 714, y: 58, w: 174, h: 52 },
        { id: "searxng", title: "SearXNG / Legal CTE", sub: "Web + 6 Bảng Pháp lý", x: 924, y: 58, w: 150, h: 52 },

        { id: "rag_7_buckets", title: "2-Tier 9-Bucket RAG", sub: "RRF + HS FTS5 (2,424)", x: 714, y: 172, w: 174, h: 52 },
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
        sales_pipeline: null,
        iso_pipeline: null,
        chat_research: null,
        evolution: "evolution",
      };
      this.nodeStatesByView = {
        sales_pipeline: new Map(),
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
      if (targetView === "sales_pipeline") {
        const isSeq = mode !== "parallel";
        const provLabel = isSeq ? "ollama:qwen2.5:7b + gemma3:12b" : "gemini + parallel";
        timeline = [
          [0, { node_id: "sales_guardrails", status: "done", meta: { execution_mode: isSeq ? "sequential_ollama" : "parallel", pii_masked: 0, mst_preserved: true } }],
          [220, { node_id: "sales_intake_ocr", status: "running", edge_from: "sales_guardrails", edge_to: "sales_intake_ocr", meta: { scope: "Vận hành sân golf & kinh doanh gậy golf, bóng golf" } }],
          [520, { node_id: "sales_intake_ocr", status: "done", meta: { audit_sites: 2, employees: 85, elapsed_ms: 290 } }],
          [600, { node_id: "sales_rag_memory", status: "running", edge_from: "sales_intake_ocr", edge_to: "sales_rag_memory", meta: { buckets: ["kb_sales_playbook", "kb_org_products", "kb_iso_standards"] } }],
          [750, { node_id: "sales_classifier", status: "running", edge_from: "sales_intake_ocr", edge_to: "sales_classifier", meta: { provider: provLabel } }],
          [920, { node_id: "sales_llm_bridge", status: "waiting_tool", edge_from: "sales_classifier", edge_to: "sales_llm_bridge", meta: { model: provLabel } }],
          [1250, { node_id: "sales_rag_memory", status: "done", meta: { rag_hits: 4, crm_memories: 2 } }],
          [1450, { node_id: "sales_llm_bridge", status: "done", meta: { structured_ok: true } }],
          [1550, { node_id: "sales_classifier", status: "done", meta: { scale: "SMALL_TO_MEDIUM", group_key: "co_ban", standards: ["ISO 9001:2015", "ISO 14001:2015"] } }],
          [1680, { node_id: "sales_hs_scanner", status: "running", edge_from: "sales_classifier", edge_to: "sales_hs_scanner", meta: { stopwords_filtered: true } }],
          [1850, { node_id: "sales_hs_fts_db", status: "waiting_tool", edge_from: "sales_hs_scanner", edge_to: "sales_hs_fts_db", meta: { table: "sales_hs_catalog_fts (2,424 rows)", catalog_domains: 28 } }],
          [2250, { node_id: "sales_hs_fts_db", status: "done", meta: { chapter: "Chương 95", matched_lines: 3 } }],
          [2400, { node_id: "sales_hs_scanner", status: "done", meta: { hs_codes: ["9506.31.00", "9506.32.00", "9506.39.00", "Không áp dụng (Dịch vụ sân golf)"] } }],
          [2580, { node_id: "sales_code_verifier", status: "done", edge_from: "sales_hs_scanner", edge_to: "sales_code_verifier", meta: { verdict: "[ĐÃ XÁC MINH HS/VSIC/IAF] Chương 95 ↔ VSIC 3230/9311 ↔ IAF 23/39", iso22003_stripped: true } }],
          [2800, { node_id: "sales_roadmap", status: "running", edge_from: "sales_code_verifier", edge_to: "sales_roadmap", meta: { option: "OPTION_1_INTENSIVE" } }],
          [2950, { node_id: "sales_pricing_fx", status: "running", edge_from: "sales_code_verifier", edge_to: "sales_pricing_fx", meta: { vcb_usd: 25940, vat_pct: 5 } }],
          [3400, { node_id: "sales_roadmap", status: "done", meta: { stages: 6, milestones: "M1–M10" } }],
          [3550, { node_id: "sales_pricing_fx", status: "done", meta: { ims_discount: "80%", multi_site: 2 } }],
          [3700, { node_id: "sales_deck", status: "running", edge_from: "sales_roadmap", edge_to: "sales_deck", meta: { slides: 12 } }],
          [4200, { node_id: "sales_deck", status: "done", edge_from: "sales_pricing_fx", edge_to: "sales_deck", meta: { slides_ready: 12 } }],
          [4400, { node_id: "sales_qa_critic", status: "running", edge_from: "sales_deck", edge_to: "sales_qa_critic", meta: { invariants: 7 } }],
          [4850, { node_id: "sales_qa_critic", status: "done", meta: { passed: true, checked_invariants: 7, attempts: 1 } }],
          [5100, { node_id: "sales_exporters", status: "done", edge_from: "sales_qa_critic", edge_to: "sales_exporters", meta: { tcvn6909_qc: "8/8 PASS", formats: ["DOCX", "PPTX", "HTML", "SVG", "ZIP"] } }],
          [5300, { node_id: "sales_hitl_crm", status: "hitl_paused", edge_from: "sales_qa_critic", edge_to: "sales_hitl_crm", meta: { lifecycle: "DRAFT_DEMO -> Chờ chốt Hợp đồng / Handoff" } }],
        ];
      } else if (targetView === "chat_research") {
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
      const roleDesc = nodeDef && nodeDef.desc ? nodeDef.desc : "";
      const status = ev ? ev.status : "idle";
      const metaText = ev ? JSON.stringify(ev.meta || {}, null, 2) : "Chưa có sự kiện trực tiếp cho khung này (hãy thao tác trên tab hoặc bấm Mô phỏng).";
      const isHitl = ["hitl_1", "hitl_2", "hitl_3", "hitl_tab3", "sales_hitl_crm", "sales_code_verifier", "sales_handoff"].includes(nodeId);
      const targetTab = nodeId === "hitl_tab3" ? "knowledge" : (nodeId.startsWith("sales_") ? "sales" : "builder");
      const jumpBtnHtml = isHitl
        ? `<button type="button" class="iso-topo-jump-btn" id="iso-topo-jump-hitl" data-jump-tab="${targetTab}">Đi tới khu vực thao tác</button>`
        : "";

      this.els.inspector.innerHTML = `
        <h4>Node Inspector</h4>
        <div><strong>${escapeHtml(title)}</strong></div>
        ${roleDesc ? `<div style="font-size:12px;opacity:0.88;margin:4px 0 6px;line-height:1.45;">${escapeHtml(roleDesc)}</div>` : ""}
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