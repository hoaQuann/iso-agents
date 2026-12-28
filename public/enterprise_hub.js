/* Enterprise ISO CRM 360 Quick-Access Banner (Tab 5 #tab-sales)
 * Keeps #enterpriseHubRoot mount intact while routing users to the full CRM 360 Workspace.
 */
(function () {
  "use strict";

  const QUICK_VIEWS = Object.freeze([
    { view: "accounts", label: "Khách hàng 360 & Drive", requiresPricing: false },
    { view: "capabilities", label: "Năng lực Đa Tổ chức", requiresPricing: false },
    { view: "pricing", label: "Bảng giá 4 Hoạt động", requiresPricing: true },
    { view: "knowledge", label: "Kho Tri thức & Drive", requiresPricing: false },
  ]);

  const _state = {
    mounted: false,
  };

  function _esc(v) {
    if (window.ISOCrmUI && typeof window.ISOCrmUI.esc === "function") {
      return window.ISOCrmUI.esc(v);
    }
    return String(v ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function _canViewPricing() {
    const user = window.ISOCrmUI && typeof window.ISOCrmUI.getPrincipal === "function"
      ? window.ISOCrmUI.getPrincipal()
      : null;
    if (!user) return true;
    const isAdmin = user.role === "admin" || user.is_admin === true;
    if (isAdmin) return true;
    const perms = user.permissions || {};
    return perms.can_use_sales !== false && perms.can_view_pricing_catalog !== false;
  }

  function _render() {
    const root = document.getElementById("enterpriseHubRoot");
    if (!root) return;
    const canPricing = _canViewPricing();

    const buttonsHtml = QUICK_VIEWS.map((item) => {
      const locked = item.requiresPricing && !canPricing;
      return `<button
        type="button"
        class="btn btn-sm ${locked ? "btn-secondary" : "btn-primary"}"
        data-ent-crm-jump="${_esc(item.view)}"
        ${locked ? 'disabled title="Tài khoản chưa được cấp quyền xem Bảng giá 4 Hoạt động"' : ""}
      >${_esc(item.label)}${locked ? " 🔒" : ""}</button>`;
    }).join("");

    root.innerHTML = `
      <div class="card" style="padding:14px 18px;">
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap;">
          <div>
            <h3 style="margin:0;font-size:1rem;">CRM 360 Quick-Access</h3>
            <p class="hint-text" style="margin:3px 0 0;">Tra cứu nhanh hồ sơ khách hàng, năng lực đa tổ chức, bảng giá 4 hoạt động và kho tri thức ngay trong không gian CRM 360.</p>
          </div>
          <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
            ${buttonsHtml}
          </div>
        </div>
      </div>
    `;

    root.querySelectorAll("[data-ent-crm-jump]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = btn.getAttribute("data-ent-crm-jump");
        if (target && window.ISOCrmUI && typeof window.ISOCrmUI.openCrmView === "function") {
          window.ISOCrmUI.openCrmView(target);
        }
      });
    });
  }

  function reload() {
    _render();
  }

  function mount() {
    const root = document.getElementById("enterpriseHubRoot");
    if (!root) return;
    if (!_state.mounted) {
      _state.mounted = true;
      const tabBtn = document.getElementById("tabBtnSales");
      if (tabBtn) {
        tabBtn.addEventListener("click", reload);
      }
    }
    _render();
  }

  window.EnterpriseHub = { mount, reload };
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", mount);
  } else {
    mount();
  }
})();
