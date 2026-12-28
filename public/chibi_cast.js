/* ============================================================================
 * ISO AGENT PLATFORM — CHIBI CAST SVG LIBRARY & SKY STUDIO CONTROLLER (DOT 1)
 * 7 flat-vector 2.5D soft-shaded Chibi mascots x 6 states (+ covering_eyes)
 * Pure vanilla JS, zero external dependencies, exposes window.ISOChibiStudio
 * ============================================================================ */
(() => {
  "use strict";

  const CHIBI_ROSTER = Object.freeze({
    advisor: {
      id: "advisor",
      name: "Chibi Cố Vấn",
      code: "Tab 1 • SK-11/12",
      propDesc: "Tai nghe thông minh + mây nhỏ + sách ISO",
      detailDesc: "Đồng hành ở Tab 1 (Trò chuyện có trí nhớ): điều phối 22 công cụ, tra cứu 9 kho RAG 2 tầng, đối chiếu pháp lý SQL Multi-CTE và hỗ trợ xuất file Word / biểu đồ.",
      primary: "#38bdf8",
      secondary: "#2563eb",
      accent: "#fde047",
      hair: "#1e3a5f",
      outfit: "#e0f2fe",
      skin: "#ffe4d0",
      greeting: "Sẵn sàng tra 9 kho RAG & pháp lý VN!",
    },
    boss: {
      id: "boss",
      name: "Chibi Sếp",
      code: "Tab 2 • HITL #1 (SK-03)",
      propDesc: "Mũ thuyền trưởng + bảng kế hoạch clipboard",
      detailDesc: "Chỉ huy Tab 2 (HITL #1 → #2 → #3): soát thông tin 3 khối A/B/C, lập kế hoạch xây dựng bộ hồ sơ ISO và điều phối sản xuất & phê duyệt hàng loạt.",
      primary: "#60a5fa",
      secondary: "#1d4ed8",
      accent: "#fbbf24",
      hair: "#334155",
      outfit: "#dbeafe",
      skin: "#ffe3cc",
      greeting: "Đã sẵn sàng lập kế hoạch & duyệt HITL!",
    },
    artisan: {
      id: "artisan",
      name: "Chibi Nghệ Nhân",
      code: "Tab 2 • HITL #2 (SK-05..08)",
      propDesc: "Bút thiết kế + tờ hồ sơ Word TCVN 6909",
      detailDesc: "Phụ trách soạn thảo và định dạng tài liệu Word/Excel chuẩn Unicode NFC (TCVN 6909:2001) từ các mẫu sạch trên Google Drive.",
      primary: "#a78bfa",
      secondary: "#6d28d9",
      accent: "#f472b6",
      hair: "#4c1d95",
      outfit: "#ede9fe",
      skin: "#ffe6d5",
      greeting: "Đang trau chuốt hồ sơ Word chuẩn TCVN!",
    },
    qa: {
      id: "qa",
      name: "Chibi Thanh Tra QA",
      code: "SK-10 & SK-24",
      propDesc: "Kính lúp + con dấu xanh ĐẠT",
      detailDesc: "Kiểm định chéo chất lượng tài liệu ISO & 7 bất biến báo giá Sales (chống rò rỉ dữ liệu mẫu, kiểm tra XML/TCVN 6909) trước khi bàn giao.",
      primary: "#34d399",
      secondary: "#059669",
      accent: "#a7f3d0",
      hair: "#064e3b",
      outfit: "#d1fae5",
      skin: "#ffe5d1",
      greeting: "Soi kỹ 100% lỗi trước khi đóng dấu ĐẠT!",
    },
    guardian: {
      id: "guardian",
      name: "Chibi Vệ Binh",
      code: "Login & Tab 3 • SK-18",
      propDesc: "Khiên phát sáng + huy hiệu khóa RBAC",
      detailDesc: "Canh gác cổng đăng nhập, phân quyền RBAC Fail-Closed, kiểm duyệt hàng chờ tri thức SK-18 và vận hành quét OCR Tesseract 500+ trang ở Tab 3.",
      primary: "#38bdf8",
      secondary: "#0284c7",
      accent: "#fbbf24",
      hair: "#1e293b",
      outfit: "#cffafe",
      skin: "#ffe4d0",
      greeting: "Kho tri thức & phiên làm việc được bảo vệ.",
    },
    sales: {
      id: "sales",
      name: "Chibi Tư Vấn Sales",
      code: "Tab 5 • SK-21..23",
      propDesc: "Blazer pastel + máy tính + pitch deck",
      detailDesc: "Điều phối Tab 5 (Tư vấn & Bán hàng): OCR ĐKKD, tra mã HS/VSIC/IAF, cảnh báo ISO/IEC 17025, lập báo giá 2 phương án & chuyển giao HITL #1.",
      primary: "#f472b6",
      secondary: "#db2777",
      accent: "#fde047",
      hair: "#581c87",
      outfit: "#fce7f3",
      skin: "#ffe6d6",
      greeting: "Báo giá 2 phương án & HS-code trong tích tắc!",
    },
    secretary: {
      id: "secretary",
      name: "Chibi Thư Ký",
      code: "Tab 4 • Cron 08:30",
      propDesc: "Kính tròn + cà phê (ngày) / trà hoa cúc (đêm)",
      detailDesc: "Tổng hợp sức khỏe 24 Skills, điểm SK-17, trí nhớ dài hạn khách hàng và bản tin Cron 08:30 mỗi ngày tại Tab 4.",
      primary: "#fbbf24",
      secondary: "#d97706",
      accent: "#fef08a",
      hair: "#78350f",
      outfit: "#fef3c7",
      skin: "#ffe5d2",
      greeting: "Tổng hợp 24 Skills & báo cáo mỗi sáng!",
    },
  });

  const CHIBI_STATES = Object.freeze([
    { id: "idle_day", label: "Idle / Day" },
    { id: "idle_night", label: "Idle / Night" },
    { id: "thinking", label: "Thinking" },
    { id: "success", label: "Success" },
    { id: "alert", label: "Alert / Guard" },
    { id: "handoff", label: "Handoff" },
  ]);

  const TAB_TO_COMPANION = {
    crm: "sales",
    chat: "advisor",
    builder: "boss",
    knowledge: "guardian",
    skills: "secretary",
    sales: "sales",
  };

  const TAB_GREETING_OVERRIDES = {
    crm: "CRM 360 sẵn sàng: Hồ sơ DN, Năng lực & Bảng giá!",
  };

  function _greetingForTab(tabName, roleId) {
    return TAB_GREETING_OVERRIDES[tabName] || CHIBI_ROSTER[roleId].greeting;
  }

  let _uidCounter = 0;

  function _isDarkTheme() {
    return document.documentElement.dataset.theme !== "light";
  }

  function _defaultIdleState() {
    return _isDarkTheme() ? "idle_night" : "idle_day";
  }

  function _renderHatOrHeadgear(role, cfg) {
    if (role === "boss") {
      return `
        <path d="M29 36 C32 22, 88 22, 91 36 L85 40 L35 40 Z" fill="#1e3a8a" stroke="#0f172a" stroke-width="1.6"/>
        <ellipse cx="60" cy="39" rx="30" ry="6" fill="#0f172a" opacity="0.28"/>
        <path d="M31 37 Q60 28 89 37" fill="none" stroke="${cfg.accent}" stroke-width="2.6"/>
        <circle cx="60" cy="31" r="4.2" fill="${cfg.accent}" stroke="#78350f" stroke-width="1"/>
      `;
    }
    if (role === "advisor") {
      return `
        <path d="M27 52 C26 24, 94 24, 93 52" fill="none" stroke="${cfg.secondary}" stroke-width="4.5" stroke-linecap="round"/>
        <rect x="22" y="49" width="11" height="17" rx="5.5" fill="${cfg.primary}" stroke="#0f172a" stroke-width="1.4"/>
        <rect x="87" y="49" width="11" height="17" rx="5.5" fill="${cfg.primary}" stroke="#0f172a" stroke-width="1.4"/>
        <path d="M28 63 Q34 72 44 71" fill="none" stroke="#0f172a" stroke-width="1.8" stroke-linecap="round"/>
        <circle cx="45" cy="71" r="2.6" fill="${cfg.accent}"/>
        <path d="M84 22 C84 18, 92 17, 94 21 C99 20, 103 24, 100 28 L82 28 C78 27, 79 22, 84 22 Z" fill="#ffffff" stroke="${cfg.primary}" stroke-width="1.2" opacity="0.95"/>
      `;
    }
    if (role === "guardian") {
      return `
        <path d="M48 25 L60 15 L72 25 L67 30 L53 30 Z" fill="${cfg.primary}" stroke="#0f172a" stroke-width="1.4"/>
        <circle cx="60" cy="23" r="3" fill="${cfg.accent}"/>
      `;
    }
    if (role === "artisan") {
      return `
        <path d="M28 40 C30 22, 86 19, 92 37 C79 31, 40 31, 28 40 Z" fill="${cfg.secondary}" stroke="#0f172a" stroke-width="1.4"/>
        <circle cx="61" cy="20" r="4" fill="${cfg.accent}"/>
      `;
    }
    if (role === "qa") {
      return `
        <path d="M35 32 L60 20 L85 32 Q60 28 35 32 Z" fill="${cfg.secondary}" stroke="#0f172a" stroke-width="1.3"/>
        <circle cx="60" cy="25" r="3.4" fill="#ffffff"/>
        <path d="M58 25 L59.6 26.8 L62.6 23.4" fill="none" stroke="${cfg.secondary}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/>
      `;
    }
    if (role === "sales") {
      return `
        <path d="M74 28 C82 22, 88 26, 84 34" fill="none" stroke="${cfg.primary}" stroke-width="3" stroke-linecap="round"/>
        <circle cx="80" cy="29" r="3.4" fill="${cfg.accent}" stroke="#0f172a" stroke-width="1"/>
      `;
    }
    // secretary
    return `
      <circle cx="41" cy="28" r="8" fill="${cfg.hair}" stroke="#0f172a" stroke-width="1.2"/>
      <circle cx="79" cy="28" r="8" fill="${cfg.hair}" stroke="#0f172a" stroke-width="1.2"/>
      <circle cx="41" cy="28" r="3.5" fill="${cfg.accent}"/>
      <circle cx="79" cy="28" r="3.5" fill="${cfg.accent}"/>
    `;
  }

  function _renderEyesAndMouth(role, state, cfg) {
    const glasses = role === "secretary"
      ? `<circle cx="48" cy="56" r="8.5" fill="none" stroke="#92400e" stroke-width="2"/>
         <circle cx="72" cy="56" r="8.5" fill="none" stroke="#92400e" stroke-width="2"/>
         <line x1="56.5" y1="56" x2="63.5" y2="56" stroke="#92400e" stroke-width="2"/>`
      : "";

    if (state === "covering_eyes") {
      return `
        ${glasses}
        <path d="M54 68 Q60 72 66 68" fill="none" stroke="#9a3412" stroke-width="2" stroke-linecap="round"/>
        <ellipse cx="47" cy="56" rx="9" ry="7.5" fill="${cfg.skin}" stroke="#0f172a" stroke-width="1.5"/>
        <ellipse cx="73" cy="56" rx="9" ry="7.5" fill="${cfg.skin}" stroke="#0f172a" stroke-width="1.5"/>
        <path d="M41 55 Q47 51 53 55 M67 55 Q73 51 79 55" fill="none" stroke="#c2410c" stroke-width="1.4" stroke-linecap="round"/>
      `;
    }

    if (state === "success") {
      return `
        ${glasses}
        <path d="M42 56 Q48 49 54 56" fill="none" stroke="#0f172a" stroke-width="2.8" stroke-linecap="round"/>
        <path d="M66 56 Q72 49 78 56" fill="none" stroke="#0f172a" stroke-width="2.8" stroke-linecap="round"/>
        <path d="M53 66 Q60 76 67 66 Z" fill="#fb7185" stroke="#881337" stroke-width="1.4" stroke-linejoin="round"/>
      `;
    }

    if (state === "alert") {
      return `
        ${glasses}
        <circle cx="48" cy="56" r="4.6" fill="#0f172a"/>
        <circle cx="72" cy="56" r="4.6" fill="#0f172a"/>
        <circle cx="49.5" cy="54.2" r="1.6" fill="#ffffff"/>
        <circle cx="73.5" cy="54.2" r="1.6" fill="#ffffff"/>
        <path d="M41 48 L53 50 M79 48 L67 50" fill="none" stroke="#0f172a" stroke-width="2.2" stroke-linecap="round"/>
        <ellipse cx="60" cy="69" rx="4.2" ry="3.2" fill="#f87171" stroke="#7f1d1d" stroke-width="1.2"/>
      `;
    }

    if (state === "idle_night") {
      return `
        ${glasses}
        <path d="M43 56 Q48 60 53 56" fill="none" stroke="#0f172a" stroke-width="2.4" stroke-linecap="round"/>
        <path d="M67 56 Q72 60 77 56" fill="none" stroke="#0f172a" stroke-width="2.4" stroke-linecap="round"/>
        <path d="M56 67 Q60 70 64 67" fill="none" stroke="#9a3412" stroke-width="1.8" stroke-linecap="round"/>
      `;
    }

    const pupilShift = state === "thinking" ? 1.8 : 0;
    const mouth = state === "thinking"
      ? `<circle cx="60" cy="68" r="2.8" fill="#fb923c" stroke="#9a3412" stroke-width="1.2"/>`
      : `<path d="M54 66 Q60 72 66 66" fill="none" stroke="#9a3412" stroke-width="2" stroke-linecap="round"/>`;
    return `
      ${glasses}
      <circle cx="${48 + pupilShift}" cy="56" r="5" fill="#0f172a"/>
      <circle cx="${72 + pupilShift}" cy="56" r="5" fill="#0f172a"/>
      <circle cx="${49.6 + pupilShift}" cy="54" r="1.8" fill="#ffffff"/>
      <circle cx="${73.6 + pupilShift}" cy="54" r="1.8" fill="#ffffff"/>
      <circle cx="${46.2 + pupilShift}" cy="58" r="0.9" fill="#ffffff" opacity="0.75"/>
      <circle cx="${70.2 + pupilShift}" cy="58" r="0.9" fill="#ffffff" opacity="0.75"/>
      ${mouth}
    `;
  }

  function _renderProp(role, state, cfg) {
    if (role === "advisor") {
      return `
        <rect x="74" y="79" width="22" height="17" rx="3" fill="${cfg.secondary}" stroke="#0f172a" stroke-width="1.3"/>
        <line x1="78" y1="84" x2="92" y2="84" stroke="#ffffff" stroke-width="1.5" stroke-linecap="round"/>
        <line x1="78" y1="89" x2="89" y2="89" stroke="#bae6fd" stroke-width="1.5" stroke-linecap="round"/>
      `;
    }
    if (role === "boss") {
      return `
        <rect x="76" y="77" width="21" height="24" rx="3" fill="#fef3c7" stroke="#78350f" stroke-width="1.3"/>
        <rect x="82" y="74" width="9" height="5" rx="1.5" fill="#64748b"/>
        <line x1="80" y1="85" x2="93" y2="85" stroke="#2563eb" stroke-width="1.6" stroke-linecap="round"/>
        <line x1="80" y1="90" x2="90" y2="90" stroke="#94a3b8" stroke-width="1.5" stroke-linecap="round"/>
        <line x1="80" y1="95" x2="92" y2="95" stroke="#10b981" stroke-width="1.5" stroke-linecap="round"/>
      `;
    }
    if (role === "artisan") {
      return `
        <rect x="78" y="79" width="18" height="21" rx="2.5" fill="#ffffff" stroke="#6d28d9" stroke-width="1.3"/>
        <line x1="81" y1="85" x2="93" y2="85" stroke="#a78bfa" stroke-width="1.5"/>
        <line x1="81" y1="90" x2="91" y2="90" stroke="#cbd5e1" stroke-width="1.4"/>
        <path d="M26 92 L41 77 L46 82 L31 97 L24 99 Z" fill="#f59e0b" stroke="#0f172a" stroke-width="1.2"/>
      `;
    }
    if (role === "qa") {
      return `
        <circle cx="84" cy="84" r="9" fill="rgba(209,250,229,0.85)" stroke="#059669" stroke-width="2.5"/>
        <line x1="91" y1="91" x2="98" y2="98" stroke="#065f46" stroke-width="3.2" stroke-linecap="round"/>
        <path d="M80 84 L83 87 L88.5 81" fill="none" stroke="#059669" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
      `;
    }
    if (role === "guardian") {
      return `
        <path d="M84 74 L97 79 L95 92 Q89 99 84 102 Q79 99 73 92 L71 79 Z" fill="${cfg.primary}" stroke="#0f172a" stroke-width="1.4"/>
        <rect x="80" y="85" width="8" height="7" rx="1.6" fill="${cfg.accent}" stroke="#78350f" stroke-width="1"/>
        <path d="M82 85 V83 A2 2 0 0 1 86 83 V85" fill="none" stroke="#78350f" stroke-width="1.3"/>
      `;
    }
    if (role === "sales") {
      return `
        <rect x="76" y="79" width="21" height="17" rx="3" fill="#ffffff" stroke="#db2777" stroke-width="1.3"/>
        <rect x="80" y="88" width="3.5" height="5" fill="#f472b6"/>
        <rect x="85" y="84" width="3.5" height="9" fill="#38bdf8"/>
        <rect x="90" y="86" width="3.5" height="7" fill="#34d399"/>
      `;
    }
    // secretary: coffee cup (Day) vs chamomile tea (Night)
    const isNightCup = state === "idle_night" || (state !== "idle_day" && _isDarkTheme());
    const drinkFill = isNightCup ? "#fde68a" : "#78350f";
    const cupColor = isNightCup ? "#fef3c7" : "#ffffff";
    return `
      <rect x="78" y="84" width="16" height="14" rx="3" fill="${cupColor}" stroke="#92400e" stroke-width="1.3"/>
      <path d="M94 87 C99 87, 99 95, 94 95" fill="none" stroke="#92400e" stroke-width="1.5"/>
      <ellipse cx="86" cy="84.5" rx="7" ry="2.2" fill="${drinkFill}"/>
      <path d="M83 80 Q81 76 84 73 M88 80 Q86 76 89 73" fill="none" stroke="#fbbf24" stroke-width="1.4" stroke-linecap="round" opacity="0.85"/>
    `;
  }

  function _renderStateFx(state) {
    if (state === "success") {
      return `
        <g class="chibi-fx-spark">
          <path d="M18 32 L20 26 L22 32 L28 34 L22 36 L20 42 L18 36 L12 34 Z" fill="#fbbf24"/>
          <path d="M100 26 L101.6 21 L103.2 26 L108 27.6 L103.2 29.2 L101.6 34 L100 29.2 L95 27.6 Z" fill="#34d399"/>
          <circle cx="28" cy="18" r="3" fill="#f472b6"/>
          <circle cx="92" cy="18" r="2.5" fill="#38bdf8"/>
        </g>
      `;
    }
    if (state === "thinking") {
      return `
        <g class="chibi-fx-spark">
          <circle cx="94" cy="28" r="4.5" fill="#ffffff" stroke="#38bdf8" stroke-width="1.4"/>
          <circle cx="101" cy="21" r="2.6" fill="#ffffff" stroke="#38bdf8" stroke-width="1.2"/>
          <text x="91.5" y="31" font-size="7" font-weight="700" fill="#0284c7">?</text>
        </g>
      `;
    }
    if (state === "alert") {
      return `
        <g class="chibi-fx-spark">
          <path d="M98 18 L108 35 H88 Z" fill="#fbbf24" stroke="#92400e" stroke-width="1.4" stroke-linejoin="round"/>
          <text x="96.5" y="32.5" font-size="11" font-weight="800" fill="#78350f">!</text>
        </g>
      `;
    }
    if (state === "handoff") {
      return `
        <g class="chibi-fx-spark">
          <path d="M10 62 H24 M14 70 H26" stroke="#38bdf8" stroke-width="2.4" stroke-linecap="round"/>
          <rect x="20" y="79" width="22" height="10" rx="5" fill="#fef08a" stroke="#b45309" stroke-width="1.3"/>
          <circle cx="24" cy="84" r="3" fill="#fde047" stroke="#b45309" stroke-width="1"/>
        </g>
      `;
    }
    if (state === "idle_night") {
      return `
        <g class="chibi-fx-spark">
          <text x="92" y="29" font-size="10" font-weight="700" fill="#bae6fd">z</text>
          <text x="99" y="21" font-size="8" font-weight="700" fill="#93c5fd">z</text>
        </g>
      `;
    }
    return "";
  }

  function renderChibiSVG(roleId, stateId, opts = {}) {
    const role = CHIBI_ROSTER[roleId] ? roleId : "advisor";
    const cfg = CHIBI_ROSTER[role];
    const state = stateId || _defaultIdleState();
    const uid = `chibi_${role}_${++_uidCounter}`;
    const label = opts.label || `${cfg.name} (${state})`;

    return `
      <svg class="chibi-svg chibi-state-${state}" viewBox="0 0 120 120" role="img" aria-label="${label}" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <radialGradient id="${uid}_head" cx="38%" cy="32%" r="68%">
            <stop offset="0%" stop-color="#fff4eb"/>
            <stop offset="100%" stop-color="${cfg.skin}"/>
          </radialGradient>
          <linearGradient id="${uid}_suit" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stop-color="${cfg.outfit}"/>
            <stop offset="100%" stop-color="${cfg.primary}"/>
          </linearGradient>
        </defs>
        <ellipse cx="60" cy="109" rx="28" ry="6" fill="rgba(15,23,42,0.16)"/>
        <g class="chibi-body-group">
          ${_renderStateFx(state)}
          <!-- Little body (1:2 chibi proportion) -->
          <path d="M40 105 C40 82, 46 76, 60 76 C74 76, 80 82, 80 105 Z" fill="url(#${uid}_suit)" stroke="#0f172a" stroke-width="1.6"/>
          <path d="M51 77 L60 88 L69 77" fill="#ffffff" opacity="0.88" stroke="#0f172a" stroke-width="1.1"/>
          <path d="M58 84 L62 84 L63 97 L60 101 L57 97 Z" fill="${cfg.secondary}"/>
          <!-- Hair back -->
          <circle cx="60" cy="52" r="31" fill="${cfg.hair}" stroke="#0f172a" stroke-width="1.5"/>
          <!-- Chibi Head -->
          <ellipse cx="60" cy="55" rx="28" ry="25" fill="url(#${uid}_head)" stroke="#0f172a" stroke-width="1.6"/>
          <!-- Rosy cheeks -->
          <ellipse cx="39" cy="63" rx="5.5" ry="3.2" fill="#fda4af" opacity="0.6"/>
          <ellipse cx="81" cy="63" rx="5.5" ry="3.2" fill="#fda4af" opacity="0.6"/>
          <!-- Hair bangs -->
          <path d="M32 50 C34 30, 86 30, 88 50 C80 41, 69 40, 62 47 C55 39, 43 40, 32 50 Z" fill="${cfg.hair}" stroke="#0f172a" stroke-width="1.4" stroke-linejoin="round"/>
          ${_renderEyesAndMouth(role, state, cfg)}
          ${_renderHatOrHeadgear(role, cfg)}
          ${_renderProp(role, state, cfg)}
        </g>
      </svg>
    `;
  }

  /* ==========================================================================
   * SKY BACKDROP BUILDER
   * ========================================================================== */
  function _mountSkyBackdrop() {
    if (document.getElementById("skyBackdrop")) return;
    const backdrop = document.createElement("div");
    backdrop.id = "skyBackdrop";
    backdrop.setAttribute("aria-hidden", "true");

    let starsHtml = "";
    for (let i = 0; i < 26; i++) {
      const top = (i * 19 + 7) % 78;
      const left = (i * 37 + 11) % 97;
      const size = (i % 3) + 1.6;
      const dur = (2.4 + (i % 5) * 0.65).toFixed(2);
      const delay = ((i * 0.43) % 4).toFixed(2);
      starsHtml += `<span class="sky-star" style="top:${top}%;left:${left}%;width:${size}px;height:${size}px;--tw-dur:${dur}s;--tw-delay:${delay}s;"></span>`;
    }

    let firefliesHtml = "";
    for (let i = 0; i < 8; i++) {
      const top = 38 + ((i * 17) % 52);
      const left = 10 + ((i * 23) % 82);
      const dur = (9 + (i % 4) * 2.4).toFixed(1);
      const delay = ((i * 1.1) % 5).toFixed(1);
      firefliesHtml += `<span class="sky-firefly" style="top:${top}%;left:${left}%;--ff-dur:${dur}s;--ff-delay:${delay}s;"></span>`;
    }

    backdrop.innerHTML = `
      <div class="sky-sunbeam"></div>
      <div class="sky-celestial">
        <div class="sky-sun"></div>
        <div class="sky-moon"></div>
      </div>
      <div class="sky-stars">${starsHtml}</div>
      <div class="sky-cloud" style="--c-top:10%;--c-w:250px;--c-h:68px;--c-op:0.68;--c-dur:78s;--c-delay:-18s;"></div>
      <div class="sky-cloud" style="--c-top:26%;--c-w:180px;--c-h:52px;--c-op:0.52;--c-dur:96s;--c-delay:-42s;"></div>
      <div class="sky-cloud" style="--c-top:60%;--c-w:280px;--c-h:74px;--c-op:0.46;--c-dur:64s;--c-delay:-8s;"></div>
      <div class="sky-cloud" style="--c-top:78%;--c-w:210px;--c-h:58px;--c-op:0.42;--c-dur:84s;--c-delay:-54s;"></div>
      <div class="sky-fireflies">${firefliesHtml}</div>
      <div class="sky-cloud-deck"></div>
    `;
    document.body.prepend(backdrop);
  }

  /* ==========================================================================
   * ANIMATED 5-TAB SLIDING INDICATOR
   * ========================================================================== */
  function _initSlidingTabs() {
    const nav = document.querySelector(".tabs.sky-tabs");
    if (!nav) return;
    let indicator = nav.querySelector(".tab-sliding-indicator");
    if (!indicator) {
      indicator = document.createElement("span");
      indicator.className = "tab-sliding-indicator";
      indicator.setAttribute("aria-hidden", "true");
      nav.prepend(indicator);
    }

    const syncIndicator = () => {
      const active = nav.querySelector(".tab-btn.active");
      if (!active || active.offsetParent === null) {
        indicator.style.opacity = "0";
        return;
      }
      indicator.style.opacity = "1";
      indicator.style.width = `${active.offsetWidth}px`;
      indicator.style.height = `${active.offsetHeight}px`;
      indicator.style.transform = `translate(${active.offsetLeft}px, ${active.offsetTop}px)`;
    };

    const classObs = new MutationObserver(() => {
      requestAnimationFrame(syncIndicator);
      const active = nav.querySelector(".tab-btn.active");
      if (active?.dataset?.tab) {
        const role = TAB_TO_COMPANION[active.dataset.tab] || "advisor";
        setCompanion(role, _defaultIdleState(), _greetingForTab(active.dataset.tab, role));
      }
    });
    nav.querySelectorAll(".tab-btn").forEach((btn) => {
      classObs.observe(btn, { attributes: true, attributeFilter: ["class", "style"] });
      btn.addEventListener("click", () => requestAnimationFrame(syncIndicator));
    });

    if (typeof ResizeObserver === "function") {
      new ResizeObserver(() => requestAnimationFrame(syncIndicator)).observe(nav);
    }
    window.addEventListener("resize", () => requestAnimationFrame(syncIndicator));
    if (document.fonts && document.fonts.ready) {
      document.fonts.ready.then(() => requestAnimationFrame(syncIndicator));
    }
    setTimeout(syncIndicator, 60);
    setTimeout(syncIndicator, 280);
  }

  /* ==========================================================================
   * MOTION TOGGLE (Giảm chuyển động / Tập trung)
   * ========================================================================== */
  function _initMotionToggle() {
    const btn = document.getElementById("motionToggle");
    const apply = (reduced) => {
      document.documentElement.dataset.reduceMotion = reduced ? "true" : "false";
      if (btn) {
        btn.setAttribute("aria-pressed", String(reduced));
        btn.textContent = reduced ? "Tập trung: BẬT" : "Tập trung";
        btn.title = reduced ? "Bật lại hiệu ứng mây trôi & Chibi" : "Giảm chuyển động nền để tập trung";
      }
    };
    const saved = localStorage.getItem("iso_ui_reduce_motion") === "true";
    apply(saved);
    if (btn) {
      btn.addEventListener("click", () => {
        const next = document.documentElement.dataset.reduceMotion !== "true";
        localStorage.setItem("iso_ui_reduce_motion", String(next));
        apply(next);
      });
    }
  }

  /* ==========================================================================
   * LOGIN SKY GATE CHIBI REACTIONS
   * ========================================================================== */
  function _initLoginSkyGate() {
    const modal = document.getElementById("loginModal");
    const guardianSlot = document.getElementById("loginChibiGuardian");
    const advisorSlot = document.getElementById("loginChibiAdvisor");
    const bubble = document.getElementById("loginChibiBubble");
    const userInput = document.getElementById("loginUsername");
    const passInput = document.getElementById("loginPassword");
    const eyeBtn = document.getElementById("btnToggleLoginPassword");
    const loginThemeBtn = document.getElementById("loginThemeToggle");
    const errText = document.getElementById("loginErrorText");
    if (!modal || !guardianSlot || !advisorSlot) return;

    const setLoginMood = (guardState, advState, msg) => {
      guardianSlot.innerHTML = renderChibiSVG("guardian", guardState);
      advisorSlot.innerHTML = renderChibiSVG("advisor", advState);
      if (bubble && msg) bubble.textContent = msg;
    };

    const refreshThemeLabel = () => {
      if (loginThemeBtn) {
        loginThemeBtn.textContent = _isDarkTheme() ? "☀️ Bình minh" : "🌙 Đêm sao";
      }
    };

    setLoginMood(_defaultIdleState(), _defaultIdleState(), "Xin chào! Đăng nhập nhé");
    refreshThemeLabel();

    if (loginThemeBtn) {
      loginThemeBtn.addEventListener("click", () => {
        document.getElementById("themeToggle")?.click();
        setTimeout(refreshThemeLabel, 40);
      });
    }

    if (eyeBtn && passInput) {
      eyeBtn.addEventListener("click", () => {
        const reveal = passInput.type === "password";
        passInput.type = reveal ? "text" : "password";
        eyeBtn.textContent = reveal ? "🙈" : "👁";
        eyeBtn.setAttribute("aria-label", reveal ? "Ẩn mật khẩu" : "Hiện mật khẩu");
        if (reveal) {
          setLoginMood("thinking", "idle_day", "Đang hiện mật khẩu...");
        } else {
          setLoginMood("covering_eyes", "covering_eyes", "Tớ che mắt lại rồi!");
        }
        passInput.focus();
      });
    }

    userInput?.addEventListener("focus", () => {
      setLoginMood("thinking", "idle_day", "Chào bạn! Nhập username nhé");
    });
    userInput?.addEventListener("input", () => {
      setLoginMood("thinking", "idle_day", "Mình đang canh cửa đây!");
    });
    passInput?.addEventListener("focus", () => {
      if (passInput.type === "password") {
        setLoginMood("covering_eyes", "covering_eyes", "Không nhìn trộm đâu nha!");
      }
    });
    passInput?.addEventListener("input", () => {
      if (passInput.type === "password") {
        setLoginMood("covering_eyes", "covering_eyes", "Mật khẩu được giữ bí mật!");
      }
    });

    const loginForm = document.getElementById("loginForm");
    loginForm?.addEventListener("focusout", (ev) => {
      if (!loginForm.contains(ev.relatedTarget)) {
        setLoginMood(_defaultIdleState(), _defaultIdleState(), "Sẵn sàng mở cổng AI!");
      }
    });

    if (errText) {
      new MutationObserver(() => {
        const txt = (errText.textContent || "").trim();
        if (txt) {
          setLoginMood("alert", "alert", "Kiểm tra lại thông tin nhé!");
        }
      }).observe(errText, { childList: true, characterData: true, subtree: true });
    }

    let wasOpen = !modal.classList.contains("hidden");
    new MutationObserver(() => {
      const isOpen = !modal.classList.contains("hidden");
      if (wasOpen && !isOpen) {
        const activeTab = document.querySelector(".tab-btn.active")?.dataset?.tab || "chat";
        const role = TAB_TO_COMPANION[activeTab] || "advisor";
        setCompanion("guardian", "success", "Chào mừng trở lại Sky Studio!");
        setTimeout(() => {
          setCompanion(role, _defaultIdleState(), _greetingForTab(activeTab, role));
        }, 2600);
      } else if (!wasOpen && isOpen) {
        setLoginMood(_defaultIdleState(), _defaultIdleState(), "Xin chào! Đăng nhập nhé");
      }
      wasOpen = isOpen;
    }).observe(modal, { attributes: true, attributeFilter: ["class"] });

    new MutationObserver(() => {
      refreshThemeLabel();
      if (!modal.classList.contains("hidden")) {
        const activeEl = document.activeElement;
        if (activeEl !== userInput && activeEl !== passInput) {
          setLoginMood(_defaultIdleState(), _defaultIdleState(), "Chào bạn!");
        }
      }
    }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }

  /* ==========================================================================
   * 5-SCENE LIVING CHIBI DIORAMA + VIETNAM REAL-TIME CLOCK & AUTO THEME
   * Sáng (05:30–10:59): Công viên tươi mát
   * Trưa (11:00–13:29): Cà phê, băng ghế đá dưới tán cây
   * Chiều (13:30–17:59): Văn phòng sinh hoạt & máy photo
   * Tối (18:00–21:59): Cùng nhau đi bộ dưới ánh đèn đường
   * Đêm (22:00–05:29): Đi ngủ yên bình
   * ========================================================================== */
  const _vnTimeFormatter = new Intl.DateTimeFormat("en-GB", {
    timeZone: "Asia/Ho_Chi_Minh",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });

  const SCENE_META = Object.freeze({
    morning: { label: "🌳 Buổi sáng — Công viên tươi mát", short: "Công viên", isDay: true, icon: "🌳" },
    noon: { label: "☕ Buổi trưa — Cà phê ghế đá", short: "Cà phê", isDay: true, icon: "☕" },
    afternoon: { label: "🏢 Buổi chiều — Văn phòng & Photo", short: "Văn phòng", isDay: true, icon: "🏢" },
    evening: { label: "🏮 Buổi tối — Dạo phố đèn đường", short: "Đèn đường", isDay: false, icon: "🏮" },
    night: { label: "😴 Ban đêm — Đi ngủ yên bình", short: "Đi ngủ", isDay: false, icon: "🌙" },
  });

  function _getVietnamClock() {
    const formatted = _vnTimeFormatter.format(new Date());
    const [hhStr, mmStr, ssStr] = formatted.split(":");
    const hour = Number(hhStr || 0);
    const minute = Number(mmStr || 0);
    const totalMin = hour * 60 + minute;

    let scene = "night";
    if (totalMin >= 330 && totalMin < 660) scene = "morning";        // 05:30–10:59
    else if (totalMin >= 660 && totalMin < 810) scene = "noon";      // 11:00–13:29
    else if (totalMin >= 810 && totalMin < 1080) scene = "afternoon";// 13:30–17:59
    else if (totalMin >= 1080 && totalMin < 1320) scene = "evening"; // 18:00–21:59

    const meta = SCENE_META[scene];
    return {
      text: formatted,
      hour,
      minute,
      second: Number(ssStr || 0),
      scene,
      isDay: meta.isDay,
      periodLabel: meta.label,
      periodIcon: meta.icon,
    };
  }

  function _miniChibiSVG(roleId, pose) {
    const cfg = CHIBI_ROSTER[roleId] || CHIBI_ROSTER.advisor;
    if (pose === "bike") {
      return `
        <svg viewBox="0 0 88 52" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
          <g class="chibi-wheel">
            <circle cx="22" cy="39" r="10" fill="none" stroke="#1e293b" stroke-width="2.4"/>
            <line x1="22" y1="29" x2="22" y2="49" stroke="#64748b" stroke-width="1.2"/>
            <line x1="12" y1="39" x2="32" y2="39" stroke="#64748b" stroke-width="1.2"/>
          </g>
          <g class="chibi-wheel">
            <circle cx="64" cy="39" r="10" fill="none" stroke="#1e293b" stroke-width="2.4"/>
            <line x1="64" y1="29" x2="64" y2="49" stroke="#64748b" stroke-width="1.2"/>
            <line x1="54" y1="39" x2="74" y2="39" stroke="#64748b" stroke-width="1.2"/>
          </g>
          <path d="M22 39 L38 39 L52 26 L34 28 Z M38 39 L52 26 L64 39" fill="none" stroke="${cfg.secondary}" stroke-width="2.4" stroke-linejoin="round"/>
          <path d="M52 26 L56 18 L63 18" fill="none" stroke="#0f172a" stroke-width="2.2" stroke-linecap="round"/>
          <rect x="30" y="21" width="14" height="12" rx="4" fill="${cfg.primary}" stroke="#0f172a" stroke-width="1.3"/>
          <circle cx="39" cy="14" r="9.5" fill="${cfg.skin}" stroke="#0f172a" stroke-width="1.5"/>
          <path d="M29.5 13 C31 4, 47 4, 48.5 13 C43 9, 34 9, 29.5 13 Z" fill="${cfg.hair}"/>
          <circle cx="37" cy="14.5" r="1.4" fill="#0f172a"/>
          <circle cx="43.5" cy="14.5" r="1.4" fill="#0f172a"/>
          <path d="M38 18 Q40.5 20.5 43 18" fill="none" stroke="#9a3412" stroke-width="1.2" stroke-linecap="round"/>
        </svg>
      `;
    }
    if (pose === "sleep") {
      return `
        <svg viewBox="0 0 64 46" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
          <rect x="6" y="26" width="52" height="14" rx="7" fill="${cfg.primary}" stroke="#0f172a" stroke-width="1.4"/>
          <path d="M22 26 Q38 19 54 26 L56 38 L22 38 Z" fill="${cfg.outfit}" stroke="#0f172a" stroke-width="1.2" opacity="0.95"/>
          <ellipse cx="16" cy="24" rx="9" ry="7" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.2"/>
          <circle cx="20" cy="21" r="9.5" fill="${cfg.skin}" stroke="#0f172a" stroke-width="1.4"/>
          <path d="M10.5 19 C12 10, 28 10, 29.5 19 C24 15, 16 15, 10.5 19 Z" fill="${cfg.hair}"/>
          <path d="M15.5 22 Q18 24 20.5 22" fill="none" stroke="#0f172a" stroke-width="1.4" stroke-linecap="round"/>
          <path d="M22.5 22 Q25 24 27.5 22" fill="none" stroke="#0f172a" stroke-width="1.4" stroke-linecap="round"/>
          <circle cx="21" cy="26" r="1.4" fill="#fda4af"/>
        </svg>
      `;
    }

    let extraProp = "";
    if (pose === "sit_coffee") {
      extraProp = `<rect x="38" y="29" width="9" height="9" rx="2" fill="#fffbeb" stroke="#78350f" stroke-width="1.2"/><path d="M40 26 Q39 23 41 21 M44 26 Q43 23 45 21" fill="none" stroke="#f59e0b" stroke-width="1.1" stroke-linecap="round"/>`;
    } else if (pose === "carry_tray") {
      extraProp = `<rect x="35" y="28" width="16" height="3" rx="1.5" fill="#78350f"/><rect x="37" y="22" width="5" height="6" rx="1" fill="#ffffff" stroke="#92400e" stroke-width="1"/><rect x="44" y="22" width="5" height="6" rx="1" fill="#fef08a" stroke="#92400e" stroke-width="1"/>`;
    } else if (pose === "carry_files") {
      extraProp = `<rect x="35" y="25" width="13" height="10" rx="1.5" fill="#ffffff" stroke="#2563eb" stroke-width="1.2"/><line x1="37" y1="28" x2="46" y2="28" stroke="#60a5fa" stroke-width="1.1"/><line x1="37" y1="31" x2="44" y2="31" stroke="#94a3b8" stroke-width="1.1"/>`;
    } else if (pose === "inspect") {
      extraProp = `<circle cx="43" cy="28" r="5" fill="rgba(209,250,229,0.8)" stroke="#059669" stroke-width="1.6"/><line x1="47" y1="32" x2="51" y2="36" stroke="#065f46" stroke-width="2" stroke-linecap="round"/>`;
    } else if (pose === "stroll_wave") {
      extraProp = `<path d="M40 28 L47 20" stroke="${cfg.skin}" stroke-width="3" stroke-linecap="round"/>`;
    } else if (pose === "sit_desk") {
      extraProp = `<rect x="36" y="30" width="14" height="9" rx="2" fill="#334155"/><rect x="38" y="32" width="10" height="5" rx="1" fill="#38bdf8"/>`;
    }

    const legs = pose === "sit_coffee" || pose === "sit_desk"
      ? `<path d="M22 40 L20 45 M34 40 L36 45" stroke="#0f172a" stroke-width="3.2" stroke-linecap="round"/>`
      : pose === "jog"
        ? `<path d="M22 39 L15 47 M33 39 L40 46" stroke="#0f172a" stroke-width="3.2" stroke-linecap="round"/>`
        : `<path d="M23 39 L20 47 M32 39 L35 47" stroke="#0f172a" stroke-width="3.2" stroke-linecap="round"/>`;

    return `
      <svg viewBox="0 0 56 50" xmlns="http://www.w3.org/2000/svg" aria-hidden="true">
        ${legs}
        <path d="M18 40 C18 28, 21 25, 28 25 C35 25, 38 28, 38 40 Z" fill="${cfg.primary}" stroke="#0f172a" stroke-width="1.4"/>
        <circle cx="28" cy="15" r="11.5" fill="${cfg.skin}" stroke="#0f172a" stroke-width="1.5"/>
        <path d="M16.5 14 C18 2, 38 2, 39.5 14 C34 9, 22 9, 16.5 14 Z" fill="${cfg.hair}"/>
        <ellipse cx="20.5" cy="18.5" rx="2.6" ry="1.5" fill="#fda4af" opacity="0.65"/>
        <ellipse cx="35.5" cy="18.5" rx="2.6" ry="1.5" fill="#fda4af" opacity="0.65"/>
        <circle cx="24" cy="15.5" r="1.7" fill="#0f172a"/>
        <circle cx="32" cy="15.5" r="1.7" fill="#0f172a"/>
        <path d="M25.5 20 Q28 22.8 30.5 20" fill="none" stroke="#9a3412" stroke-width="1.3" stroke-linecap="round"/>
        ${extraProp}
      </svg>
    `;
  }

  function _treeSVG(fill = "#22c55e") {
    return `<svg viewBox="0 0 32 40" xmlns="http://www.w3.org/2000/svg"><rect x="13" y="24" width="6" height="14" rx="2" fill="#78350f"/><circle cx="16" cy="17" r="12" fill="${fill}"/><circle cx="9" cy="21" r="7" fill="${fill}" opacity="0.9"/><circle cx="23" cy="21" r="7" fill="${fill}" opacity="0.9"/></svg>`;
  }

  function renderDioramaSceneHTML(sceneId) {
    if (sceneId === "morning") {
      return `
        <div class="diorama-bg">
          <div class="dio-tree" style="left:6%;">${_treeSVG("#22c55e")}</div>
          <div class="dio-tree" style="left:28%;">${_treeSVG("#4ade80")}</div>
          <div class="dio-tree" style="right:20%;">${_treeSVG("#22c55e")}</div>
          <div class="dio-tree" style="right:4%;">${_treeSVG("#16a34a")}</div>
          <span class="dio-bird" style="animation-delay:0s;">︵</span>
          <span class="dio-bird" style="top:13px;animation-delay:-7s;">︵</span>
          <span class="dio-flower" style="left:16%;">🌼</span>
          <span class="dio-flower" style="left:41%;animation-delay:-1s;">🌷</span>
          <span class="dio-flower" style="left:75%;animation-delay:-2s;">🌼</span>
          <span class="dio-ball"></span>
        </div>
        <div class="diorama-stage">
          <div class="diorama-actor dio-cruise-jog"><div class="dio-bob">${_miniChibiSVG("advisor", "jog")}</div></div>
          <div class="diorama-actor actor-wide dio-cruise-bike">${_miniChibiSVG("boss", "bike")}</div>
          <div class="diorama-actor" style="left:55%;"><div class="dio-bob">${_miniChibiSVG("sales", "stroll_wave")}</div></div>
          <div class="diorama-actor" style="left:71%;transform:scaleX(-1);"><div class="dio-bob" style="animation-delay:-0.35s;">${_miniChibiSVG("qa", "stroll_wave")}</div></div>
        </div>
      `;
    }
    if (sceneId === "noon") {
      return `
        <div class="diorama-bg">
          <div class="dio-cafe-awning">
            <svg viewBox="0 0 96 46" xmlns="http://www.w3.org/2000/svg">
              <rect x="6" y="14" width="84" height="32" rx="4" fill="#fef3c7" stroke="#92400e" stroke-width="1.4"/>
              <path d="M2 14 L12 4 H84 L94 14 Z" fill="#ef4444" stroke="#7f1d1d" stroke-width="1.2"/>
              <path d="M22 4 L18 14 H32 L34 4 Z M48 4 L48 14 H62 L60 4 Z M74 4 L76 14 H88 L82 4 Z" fill="#ffffff"/>
              <text x="48" y="29" text-anchor="middle" font-size="9" font-weight="800" fill="#78350f">ISO CAFÉ</text>
              <rect x="34" y="34" width="28" height="12" rx="2" fill="#92400e"/>
            </svg>
          </div>
          <div class="dio-tree" style="left:41%;width:42px;height:48px;">${_treeSVG("#65a30d")}</div>
          <div class="dio-tree" style="right:6%;width:36px;height:44px;">${_treeSVG("#4d7c0f")}</div>
          <div class="dio-bench"></div>
          <span class="dio-leaf" style="left:44%;">🍃</span>
          <span class="dio-leaf" style="left:58%;animation-delay:-2.4s;">🍃</span>
          <span class="dio-leaf" style="left:82%;animation-delay:-4s;">🍂</span>
        </div>
        <div class="diorama-stage">
          <div class="diorama-actor" style="left:44%;"><div class="dio-bob-slow">${_miniChibiSVG("secretary", "sit_coffee")}</div></div>
          <div class="diorama-actor" style="left:51%;transform:scaleX(-1);"><div class="dio-bob-slow" style="animation-delay:-0.9s;">${_miniChibiSVG("guardian", "sit_coffee")}</div></div>
          <div class="diorama-actor dio-pace-cafe">${_miniChibiSVG("advisor", "carry_tray")}</div>
          <div class="diorama-actor dio-pace-noon-walk">${_miniChibiSVG("artisan", "walk")}</div>
        </div>
      `;
    }
    if (sceneId === "afternoon") {
      return `
        <div class="diorama-bg">
          <div class="dio-window" style="left:28%;"></div>
          <div class="dio-window" style="left:52%;"></div>
          <div class="dio-desk-prop">
            <svg viewBox="0 0 60 30" xmlns="http://www.w3.org/2000/svg">
              <rect x="4" y="16" width="52" height="14" rx="2" fill="#b45309" stroke="#78350f" stroke-width="1.2"/>
              <rect x="20" y="2" width="22" height="14" rx="2" fill="#1e293b"/>
              <rect x="22" y="4" width="18" height="10" rx="1" fill="#38bdf8"/>
            </svg>
          </div>
          <div class="dio-photocopier">
            <svg viewBox="0 0 56 38" xmlns="http://www.w3.org/2000/svg">
              <rect x="6" y="10" width="38" height="26" rx="3" fill="#f1f5f9" stroke="#334155" stroke-width="1.4"/>
              <rect x="6" y="4" width="38" height="7" rx="2" fill="#cbd5e1" stroke="#334155" stroke-width="1.2"/>
              <circle class="dio-scan-led" cx="38" cy="17" r="2.6" fill="#22c55e"/>
              <text x="12" y="29" font-size="6.5" font-weight="800" fill="#475569">PHOTO</text>
              <rect class="dio-paper-eject" x="40" y="18" width="12" height="7" rx="1" fill="#ffffff" stroke="#2563eb" stroke-width="1"/>
            </svg>
          </div>
          <div class="dio-tree" style="right:2%;width:22px;height:30px;">${_treeSVG("#10b981")}</div>
        </div>
        <div class="diorama-stage">
          <div class="diorama-actor" style="left:11%;"><div class="dio-bob-slow">${_miniChibiSVG("boss", "sit_desk")}</div></div>
          <div class="diorama-actor dio-pace-office">${_miniChibiSVG("artisan", "carry_files")}</div>
          <div class="diorama-actor dio-pace-qa">${_miniChibiSVG("qa", "inspect")}</div>
          <div class="diorama-actor dio-pace-sales">${_miniChibiSVG("sales", "walk")}</div>
        </div>
      `;
    }
    if (sceneId === "evening") {
      const lamp = (left) => `
        <div class="dio-lamp" style="left:${left};">
          <svg viewBox="0 0 60 50" xmlns="http://www.w3.org/2000/svg">
            <polygon class="dio-lamp-cone" points="30,10 2,50 58,50" fill="rgba(253,224,71,0.34)"/>
            <rect x="28.5" y="10" width="3" height="39" fill="#0f172a"/>
            <circle cx="30" cy="9" r="5" fill="#fef08a" stroke="#f59e0b" stroke-width="1.2"/>
          </svg>
        </div>
      `;
      return `
        <div class="diorama-bg">
          ${lamp("10%")}
          ${lamp("46%")}
          ${lamp("80%")}
          <span class="dio-firefly" style="left:28%;top:22%;"></span>
          <span class="dio-firefly" style="left:66%;top:18%;animation-delay:-2s;"></span>
          <span class="dio-firefly" style="left:90%;top:28%;animation-delay:-3.8s;"></span>
        </div>
        <div class="diorama-stage">
          <div class="diorama-actor actor-wide dio-stroll-pair-a" style="display:flex;width:76px;">
            <div class="dio-bob">${_miniChibiSVG("advisor", "stroll_wave")}</div>
            <div class="dio-bob" style="margin-left:-12px;animation-delay:-0.35s;">${_miniChibiSVG("sales", "walk")}</div>
          </div>
          <div class="diorama-actor actor-wide dio-stroll-pair-b" style="display:flex;width:76px;">
            <div class="dio-bob">${_miniChibiSVG("secretary", "stroll_wave")}</div>
            <div class="dio-bob" style="margin-left:-12px;animation-delay:-0.35s;">${_miniChibiSVG("guardian", "walk")}</div>
          </div>
        </div>
      `;
    }
    // night: sleeping peacefully
    return `
      <div class="diorama-bg">
        <span class="dio-star" style="left:8%;top:10px;"></span>
        <span class="dio-star" style="left:24%;top:6px;animation-delay:-1s;"></span>
        <span class="dio-star" style="left:48%;top:12px;animation-delay:-1.7s;"></span>
        <span class="dio-star" style="left:70%;top:8px;animation-delay:-0.5s;"></span>
        <span class="dio-star" style="left:88%;top:14px;animation-delay:-2.1s;"></span>
        <span class="dio-shooting-star"></span>
        <span class="dio-zzz" style="left:16%;">Z</span>
        <span class="dio-zzz" style="left:36%;animation-delay:-1s;">z</span>
        <span class="dio-zzz" style="left:60%;animation-delay:-1.8s;">Z</span>
        <span class="dio-zzz" style="left:80%;animation-delay:-0.6s;">z</span>
      </div>
      <div class="diorama-stage">
        <div class="diorama-actor" style="left:10%;width:58px;"><div class="dio-breathe">${_miniChibiSVG("advisor", "sleep")}</div></div>
        <div class="diorama-actor" style="left:30%;width:58px;"><div class="dio-breathe" style="animation-delay:-0.8s;">${_miniChibiSVG("boss", "sleep")}</div></div>
        <div class="diorama-actor" style="left:54%;width:58px;"><div class="dio-breathe" style="animation-delay:-1.4s;">${_miniChibiSVG("sales", "sleep")}</div></div>
        <div class="diorama-actor" style="left:74%;width:58px;"><div class="dio-breathe" style="animation-delay:-2s;">${_miniChibiSVG("secretary", "sleep")}</div></div>
        <div class="diorama-actor dio-cloud-drift" style="left:43%;bottom:20px;width:44px;height:30px;opacity:0.92;">${_miniChibiSVG("guardian", "sleep")}</div>
      </div>
    `;
  }

  /* ==========================================================================
   * TOP-RIGHT CHIBI ORB, DETAIL POPOVER & SCENE CONTROLLER
   * ========================================================================== */
  let _companionRole = "advisor";
  let _companionState = "idle_day";
  let _companionMsg = CHIBI_ROSTER.advisor.greeting;
  let _galleryState = "idle_day";
  let _scenePref = localStorage.getItem("iso_chibi_scene_pref") || "auto";
  let _themeMode = localStorage.getItem("iso_ui_theme_mode") || "auto_vn";
  let _renderedSceneKey = "";
  let _suppressThemeObserver = false;

  function _effectiveScene() {
    if (SCENE_META[_scenePref]) return _scenePref;
    const vn = _getVietnamClock();
    const isDark = _isDarkTheme();
    if (_themeMode === "manual") {
      if (isDark) return vn.isDay ? "evening" : vn.scene;
      return !vn.isDay ? "morning" : vn.scene;
    }
    return vn.scene;
  }

  function _applyThemeSilently(targetTheme) {
    const cur = document.documentElement.dataset.theme;
    if (cur !== targetTheme) {
      _suppressThemeObserver = true;
      document.documentElement.dataset.theme = targetTheme;
      localStorage.setItem("iso_ui_theme", targetTheme);
      const toggleBtn = document.getElementById("themeToggle");
      if (toggleBtn) {
        const isDark = targetTheme === "dark";
        toggleBtn.setAttribute("aria-label", isDark ? "Chuyển sang giao diện sáng" : "Chuyển sang giao diện tối");
        toggleBtn.title = isDark ? "Chuyển sang giao diện sáng" : "Chuyển sang giao diện tối";
        toggleBtn.setAttribute("aria-pressed", String(isDark));
      }
      setTimeout(() => { _suppressThemeObserver = false; }, 0);
    }
  }

  function _refreshRunway(forceRender = false) {
    const el = document.getElementById("topbarChibiRunway");
    if (!el) return;
    const scene = _effectiveScene();
    if (forceRender || _renderedSceneKey !== scene) {
      _renderedSceneKey = scene;
      el.className = `topbar-chibi-runway scene-${scene}`;
      el.innerHTML = renderDioramaSceneHTML(scene);
    }
    _updatePopoverContent();
  }

  function _updateClockUI() {
    const vn = _getVietnamClock();
    const timeEl = document.getElementById("vnClockTime");
    const periodEl = document.getElementById("vnClockPeriod");
    const badge = document.getElementById("vnClockBadge");
    if (timeEl) timeEl.textContent = vn.text;
    if (periodEl) periodEl.textContent = vn.periodIcon;
    if (badge) {
      const isAuto = _themeMode === "auto_vn";
      badge.classList.toggle("manual-override", !isAuto);
      badge.title = isAuto
        ? `Giờ Việt Nam thực tế (UTC+7): ${vn.periodLabel} — Tự động đồng bộ Ngày (06:00–17:59) / Đêm (18:00–05:59).`
        : `Đang tạm chỉnh tay Ngày/Đêm. Nhấn để đồng bộ lại theo giờ Việt Nam thực tế (${vn.text}).`;
    }
    if (_themeMode === "auto_vn") {
      _applyThemeSilently(vn.isDay ? "light" : "dark");
    }
  }

  function _initVietnamClockAndAutoTheme() {
    _updateClockUI();
    _refreshRunway(true);
    setInterval(() => {
      const prevScene = _effectiveScene();
      _updateClockUI();
      if (_effectiveScene() !== prevScene) _refreshRunway();
    }, 1000);

    document.getElementById("vnClockBadge")?.addEventListener("click", () => {
      _themeMode = "auto_vn";
      _scenePref = "auto";
      localStorage.setItem("iso_ui_theme_mode", "auto_vn");
      localStorage.setItem("iso_chibi_scene_pref", "auto");
      _updateClockUI();
      _refreshRunway();
    });

    document.getElementById("themeToggle")?.addEventListener("click", () => {
      if (_suppressThemeObserver) return;
      _themeMode = "manual";
      localStorage.setItem("iso_ui_theme_mode", "manual");
      setTimeout(() => {
        _updateClockUI();
        _refreshRunway();
      }, 20);
    });
  }

  function _updatePopoverContent() {
    const pop = document.getElementById("chibiDetailPopover");
    if (!pop) return;
    const cfg = CHIBI_ROSTER[_companionRole] || CHIBI_ROSTER.advisor;
    const vn = _getVietnamClock();
    const scene = _effectiveScene();
    const meta = SCENE_META[scene] || SCENE_META.afternoon;

    const stage = pop.querySelector("#chibiPopoverStage");
    const nameEl = pop.querySelector("#chibiPopoverName");
    const codeEl = pop.querySelector("#chibiPopoverCode");
    const descEl = pop.querySelector("#chibiPopoverDesc");
    const metaEl = pop.querySelector("#chibiPopoverMeta");
    if (stage) stage.innerHTML = renderChibiSVG(_companionRole, _companionState);
    if (nameEl) nameEl.textContent = cfg.name;
    if (codeEl) codeEl.textContent = cfg.code;
    if (descEl) descEl.textContent = cfg.detailDesc || cfg.propDesc;
    if (metaEl) {
      metaEl.innerHTML = `
        <span>Giờ VN hiện tại: <strong>${vn.text}</strong></span>
        <span>Ngày/Đêm: <strong>${_themeMode === "auto_vn" ? "Tự động theo giờ VN" : "Đang chỉnh tay"}</strong></span>
        <span>Khung cảnh: <strong>${meta.label}</strong></span>
        <span>Trạng thái: <strong>${_companionMsg}</strong></span>
      `;
    }
    pop.querySelectorAll(".chibi-travel-pill").forEach((b) => {
      b.classList.toggle("active", b.dataset.scene === _scenePref);
    });
  }

  function _ensureDetailPopover() {
    let pop = document.getElementById("chibiDetailPopover");
    if (pop) return pop;
    pop = document.createElement("div");
    pop.id = "chibiDetailPopover";
    pop.className = "chibi-detail-popover hidden";
    pop.setAttribute("role", "dialog");
    pop.setAttribute("aria-label", "Chi tiết Chibi Agent");
    pop.innerHTML = `
      <div class="chibi-popover-head">
        <div id="chibiPopoverStage" class="chibi-popover-stage"></div>
        <div class="chibi-popover-title">
          <h4 id="chibiPopoverName"></h4>
          <span id="chibiPopoverCode" class="chibi-popover-code"></span>
        </div>
        <button type="button" id="btnCloseChibiPopover" class="chibi-popover-close" aria-label="Đóng">×</button>
      </div>
      <p id="chibiPopoverDesc" class="chibi-popover-desc"></p>
      <div id="chibiPopoverMeta" class="chibi-popover-meta"></div>
      <div class="chibi-travel-pills" role="group" aria-label="Chọn khung cảnh Chibi trên thanh công cụ">
        <button type="button" class="chibi-travel-pill" data-scene="auto">Tự động</button>
        <button type="button" class="chibi-travel-pill" data-scene="morning">🌳 Sáng</button>
        <button type="button" class="chibi-travel-pill" data-scene="noon">☕ Trưa</button>
        <button type="button" class="chibi-travel-pill" data-scene="afternoon">🏢 Chiều</button>
        <button type="button" class="chibi-travel-pill" data-scene="evening">🏮 Tối</button>
        <button type="button" class="chibi-travel-pill" data-scene="night">😴 Đêm</button>
      </div>
      <div class="chibi-popover-actions">
        <button type="button" id="btnPopoverSyncVn" class="btn btn-secondary btn-sm" style="flex:1;">Đồng bộ giờ VN</button>
        <button type="button" id="btnPopoverOpenGallery" class="btn btn-primary btn-sm" style="flex:1;">Xem đủ 7 Chibi</button>
      </div>
    `;
    document.body.appendChild(pop);

    pop.querySelector("#btnCloseChibiPopover")?.addEventListener("click", () => _togglePopover(false));
    pop.querySelector("#btnPopoverOpenGallery")?.addEventListener("click", () => {
      _togglePopover(false);
      openGallery();
    });
    pop.querySelector("#btnPopoverSyncVn")?.addEventListener("click", () => {
      _themeMode = "auto_vn";
      _scenePref = "auto";
      localStorage.setItem("iso_ui_theme_mode", "auto_vn");
      localStorage.setItem("iso_chibi_scene_pref", "auto");
      _updateClockUI();
      _refreshRunway();
    });
    pop.querySelectorAll(".chibi-travel-pill").forEach((pill) => {
      pill.addEventListener("click", () => {
        _scenePref = pill.dataset.scene || "auto";
        localStorage.setItem("iso_chibi_scene_pref", _scenePref);
        if (SCENE_META[_scenePref]) {
          _themeMode = "manual";
          localStorage.setItem("iso_ui_theme_mode", "manual");
          _applyThemeSilently(SCENE_META[_scenePref].isDay ? "light" : "dark");
        } else {
          _themeMode = "auto_vn";
          localStorage.setItem("iso_ui_theme_mode", "auto_vn");
        }
        _updateClockUI();
        _refreshRunway();
      });
    });
    return pop;
  }

  function _togglePopover(forceOpen) {
    const pop = _ensureDetailPopover();
    const orb = document.getElementById("chibiOrbBtn");
    const open = typeof forceOpen === "boolean" ? forceOpen : pop.classList.contains("hidden");
    pop.classList.toggle("hidden", !open);
    if (orb) orb.setAttribute("aria-expanded", String(open));
    if (open) _updatePopoverContent();
  }

  function _mountCompanionDock() {
    _ensureDetailPopover();
    const orb = document.getElementById("chibiOrbBtn");
    if (orb) {
      orb.addEventListener("click", (ev) => {
        ev.stopPropagation();
        _togglePopover();
      });
    }
    document.addEventListener("click", (ev) => {
      const pop = document.getElementById("chibiDetailPopover");
      if (!pop || pop.classList.contains("hidden")) return;
      if (!pop.contains(ev.target) && !ev.target.closest?.("#chibiOrbBtn")) {
        _togglePopover(false);
      }
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") _togglePopover(false);
    });

    const activeTab = document.querySelector(".tab-btn.active")?.dataset?.tab || "chat";
    const startRole = TAB_TO_COMPANION[activeTab] || "advisor";
    setCompanion(startRole, _defaultIdleState(), _greetingForTab(activeTab, startRole));
  }

  function setCompanion(roleId, stateId, message) {
    const role = CHIBI_ROSTER[roleId] ? roleId : _companionRole;
    const state = stateId || _defaultIdleState();
    _companionRole = role;
    _companionState = state;
    if (typeof message === "string") _companionMsg = message;

    const orbAvatar = document.getElementById("chibiOrbAvatar");
    const orbBtn = document.getElementById("chibiOrbBtn");
    if (orbAvatar) orbAvatar.innerHTML = renderChibiSVG(role, state);
    if (orbBtn) orbBtn.title = `${CHIBI_ROSTER[role].name} — Nhấn để xem chi tiết`;
    _refreshRunway();
  }

  function _renderGalleryCards() {
    const grid = document.getElementById("chibiGalleryGrid");
    if (!grid) return;
    grid.innerHTML = Object.values(CHIBI_ROSTER)
      .map(
        (c) => `
          <div class="chibi-card">
            <div class="chibi-card-stage">${renderChibiSVG(c.id, _galleryState)}</div>
            <div class="chibi-card-name">${c.name}</div>
            <div class="chibi-card-role">${c.code}</div>
            <div class="chibi-card-prop">${c.propDesc}</div>
          </div>
        `
      )
      .join("");
  }

  function openGallery(initialState) {
    let modal = document.getElementById("chibiGalleryModal");
    if (!modal) {
      modal = document.createElement("div");
      modal.id = "chibiGalleryModal";
      modal.className = "chibi-gallery-modal hidden";
      modal.setAttribute("role", "dialog");
      modal.setAttribute("aria-modal", "true");
      modal.setAttribute("aria-label", "Thư viện 7 nhân vật Chibi Sky Studio");
      modal.innerHTML = `
        <div class="chibi-gallery-panel">
          <div class="chibi-gallery-header">
            <div>
              <h3>Thư viện 7 Nhân vật Chibi Sky Studio</h3>
              <p class="hint-text" style="margin:2px 0 0;">Đợt 1 — Vector SVG 2.5D siêu nhẹ, tự thích ứng Day ↔ Night & 6 trạng thái động.</p>
            </div>
            <div style="display:flex; gap:8px; align-items:center;">
              <button type="button" id="btnGalleryThemeFlip" class="btn btn-secondary btn-sm">Đổi Day / Night</button>
              <button type="button" id="btnCloseChibiGallery" class="btn btn-primary btn-sm">Đóng</button>
            </div>
          </div>
          <div id="chibiStatePills" class="chibi-state-pills"></div>
          <div id="chibiGalleryGrid" class="chibi-gallery-grid"></div>
        </div>
      `;
      document.body.appendChild(modal);

      modal.addEventListener("click", (ev) => {
        if (ev.target === modal) modal.classList.add("hidden");
      });
      document.getElementById("btnCloseChibiGallery")?.addEventListener("click", () => {
        modal.classList.add("hidden");
      });
      document.getElementById("btnGalleryThemeFlip")?.addEventListener("click", () => {
        document.getElementById("themeToggle")?.click();
      });

      const pillsEl = document.getElementById("chibiStatePills");
      if (pillsEl) {
        pillsEl.innerHTML = CHIBI_STATES.map(
          (st) => `<button type="button" class="chibi-state-pill" data-state="${st.id}">${st.label}</button>`
        ).join("");
        pillsEl.querySelectorAll(".chibi-state-pill").forEach((pill) => {
          pill.addEventListener("click", () => {
            _galleryState = pill.dataset.state;
            pillsEl.querySelectorAll(".chibi-state-pill").forEach((p) => p.classList.toggle("active", p === pill));
            _renderGalleryCards();
          });
        });
      }
    }

    _galleryState = initialState || _defaultIdleState();
    modal.querySelectorAll(".chibi-state-pill").forEach((p) => {
      p.classList.toggle("active", p.dataset.state === _galleryState);
    });
    _renderGalleryCards();
    modal.classList.remove("hidden");
  }

  function initSkyStudio() {
    _mountSkyBackdrop();
    _initMotionToggle();
    _initVietnamClockAndAutoTheme();
    _mountCompanionDock();
    _initSlidingTabs();
    _initLoginSkyGate();

    new MutationObserver(() => {
      if (_companionState === "idle_day" || _companionState === "idle_night") {
        setCompanion(_companionRole, _defaultIdleState());
      } else {
        _refreshRunway();
      }
      const gallery = document.getElementById("chibiGalleryModal");
      if (gallery && !gallery.classList.contains("hidden")) {
        _renderGalleryCards();
      }
    }).observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
  }

  window.ISOChibiStudio = Object.freeze({
    CHIBI_ROSTER,
    CHIBI_STATES,
    SCENE_META,
    renderChibiSVG,
    renderDioramaSceneHTML,
    setCompanion,
    openGallery,
  });

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initSkyStudio);
  } else {
    initSkyStudio();
  }
})();
