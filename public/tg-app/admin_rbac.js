import { apiFetch, escapeHtml } from "./api.js";

const MEMBER_PERM_FIELDS = [
  { key: "can_use_chat", label: "Chat AI" },
  { key: "can_use_delivery", label: "Delivery (HITL #1–#3)" },
  { key: "can_use_sales", label: "Sales & Pitch Deck" },
  { key: "can_export_sales_files", label: "Xuất PPTX / DOCX" },
  { key: "can_handoff_to_delivery", label: "Handoff sang Delivery" },
  { key: "can_view_pricing_catalog", label: "Xem bảng giá" },
];

const _state = {
  users: [],
  envAdminUsername: "admin",
  envAllowedIds: [],
  envAdminIds: [],
  searchQuery: "",
  busy: false,
};

function _defaultMemberPerms() {
  return {
    can_use_chat: true,
    can_use_delivery: true,
    can_use_sales: true,
    can_export_sales_files: true,
    can_handoff_to_delivery: true,
    can_view_pricing_catalog: true,
    max_discount_pct: 10,
  };
}

function _isProtectedAdminAccount(targetUser, ctx) {
  const isSelf =
    Boolean(targetUser?.user_id && targetUser.user_id === ctx?.user?.user_id) ||
    Boolean(targetUser?.username && targetUser.username === ctx?.user?.username);
  const activeAdmins = _state.users.filter((u) => u.role === "admin" && u.is_active);
  const isLastActiveAdmin =
    targetUser?.role === "admin" && Boolean(targetUser?.is_active) && activeAdmins.length <= 1;
  return {
    isSelf,
    isLastActiveAdmin,
    lockedReason: isSelf
      ? "Không thể tự khóa, hạ quyền hoặc xóa tài khoản đang đăng nhập."
      : isLastActiveAdmin
        ? "Không thể khóa, hạ quyền hoặc xóa Admin hoạt động cuối cùng."
        : "",
  };
}

async function _loadUsers() {
  const res = await apiFetch("/api/v1/admin/users");
  _state.users = Array.isArray(res?.users) ? res.users : [];
  _state.envAdminUsername = res?.env_admin_username || "admin";
  _state.envAllowedIds = Array.isArray(res?.gateway_allowed_user_ids)
    ? res.gateway_allowed_user_ids
    : [];
  _state.envAdminIds = Array.isArray(res?.gateway_admin_user_ids)
    ? res.gateway_admin_user_ids
    : [];
}

function _renderPermBadges(u) {
  const perms = u?.permissions || {};
  if (u?.role === "admin") {
    return `<div class="badge-row"><span class="status-pill ok">Toàn quyền Admin (Max CK: 50%)</span></div>`;
  }
  const pills = MEMBER_PERM_FIELDS.map((item) => {
    const on = Boolean(perms[item.key]);
    return `<span class="field-tag" style="opacity:${on ? "1" : "0.45"};">${
      on ? "✓" : "✕"
    } ${escapeHtml(item.label)}</span>`;
  });
  const maxDisc = Number(perms.max_discount_pct ?? 10);
  pills.push(`<span class="field-tag">Max CK: ${Number.isFinite(maxDisc) ? maxDisc : 10}%</span>`);
  return `<div class="field-preview-list">${pills.join("")}</div>`;
}

function _openUserFormModal(existingUser, container, ctx) {
  const isEdit = Boolean(existingUser);
  const guard = isEdit
    ? _isProtectedAdminAccount(existingUser, ctx)
    : { isSelf: false, isLastActiveAdmin: false, lockedReason: "" };

  const initialPerms = {
    ..._defaultMemberPerms(),
    ...(existingUser?.permissions || {}),
  };

  ctx.openModal(
    isEdit ? `Chỉnh sửa: ${existingUser.username}` : "Tạo tài khoản RBAC mới",
    (bodyEl) => {
      const roleVal = existingUser?.role === "admin" ? "admin" : "member";
      const activeVal = existingUser ? Boolean(existingUser.is_active) : true;
      const lockRoleOrActive = guard.isSelf || guard.isLastActiveAdmin;

      const permTogglesHtml = MEMBER_PERM_FIELDS.map((fld) => {
        const checked = Boolean(initialPerms[fld.key]);
        return `
          <label class="perm-toggle">
            <input type="checkbox" data-perm-key="${fld.key}" ${checked ? "checked" : ""} />
            <span>${escapeHtml(fld.label)}</span>
          </label>
        `;
      }).join("");

      const initDiscount = Math.min(50, Math.max(0, Number(initialPerms.max_discount_pct ?? 10)));

      bodyEl.innerHTML = `
        ${
          !isEdit
            ? `<label class="field-group">
                 <span>Tên đăng nhập (username, 3–40 ký tự)</span>
                 <input id="rbacUsername" type="text" placeholder="vd: sales_lan" required />
               </label>`
            : `<div class="doc-meta">
                 <span>Username: <strong>${escapeHtml(existingUser.username)}</strong></span>
                 <span>Owner ID: <code>usr:${escapeHtml(existingUser.username)}</code></span>
               </div>`
        }

        <label class="field-group">
          <span>${isEdit ? "Mật khẩu mới (để trống nếu giữ nguyên)" : "Mật khẩu (tối thiểu 6 ký tự)"}</span>
          <input id="rbacPassword" type="password" placeholder="${isEdit ? "Để trống nếu không đổi" : "Ít nhất 6 ký tự"}" />
        </label>

        <label class="field-group">
          <span>Tên hiển thị</span>
          <input id="rbacDisplayName" type="text" value="${escapeHtml(existingUser?.display_name || "")}" placeholder="Nguyễn Văn A" />
        </label>

        <label class="field-group">
          <span>Telegram User ID (số nguyên)</span>
          <input id="rbacTgId" type="text" inputmode="numeric" value="${escapeHtml(existingUser?.telegram_user_id || "")}" placeholder="VD: 123456789" />
        </label>

        <label class="field-group">
          <span>Vai trò (Role)</span>
          <select id="rbacRole" ${lockRoleOrActive ? "disabled" : ""}>
            <option value="member" ${roleVal === "member" ? "selected" : ""}>member (Phân quyền chi tiết)</option>
            <option value="admin" ${roleVal === "admin" ? "selected" : ""}>admin (Quản trị viên)</option>
          </select>
        </label>

        <label class="perm-toggle" style="margin-bottom:8px;">
          <input id="rbacIsActive" type="checkbox" ${activeVal ? "checked" : ""} ${lockRoleOrActive ? "disabled" : ""} />
          <span>Tài khoản đang hoạt động (is_active)</span>
        </label>
        ${lockRoleOrActive ? `<p class="hint-text">${escapeHtml(guard.lockedReason)}</p>` : ""}

        <div id="rbacPermsSection">
          <div class="section-header" style="margin-top:6px;">
            <strong>Phân quyền Granular (UserPermissions)</strong>
          </div>
          <div class="perm-grid">${permTogglesHtml}</div>

          <label class="field-group" style="margin-top:10px;">
            <span>Trần chiết khấu Sales tối đa: <strong id="rbacDiscountVal">${initDiscount}%</strong></span>
            <div class="range-row">
              <span>0%</span>
              <input id="rbacMaxDiscount" type="range" min="0" max="50" step="1" value="${initDiscount}" />
              <span>50%</span>
            </div>
          </label>
        </div>

        <button type="button" id="btnRbacSaveUser" class="btn btn-primary btn-block">
          ${isEdit ? "Lưu thay đổi RBAC" : "Tạo tài khoản"}
        </button>
      `;

      const roleSel = bodyEl.querySelector("#rbacRole");
      const permsSec = bodyEl.querySelector("#rbacPermsSection");
      const syncRoleUi = () => {
        const isAdm = roleSel?.value === "admin";
        if (permsSec) permsSec.style.opacity = isAdm ? "0.55" : "1";
      };
      syncRoleUi();
      if (roleSel) roleSel.onchange = syncRoleUi;

      const slider = bodyEl.querySelector("#rbacMaxDiscount");
      const sliderVal = bodyEl.querySelector("#rbacDiscountVal");
      if (slider && sliderVal) {
        slider.oninput = () => {
          sliderVal.textContent = `${slider.value}%`;
        };
      }

      bodyEl.querySelector("#btnRbacSaveUser").onclick = async () => {
        const nextRole = lockRoleOrActive ? roleVal : roleSel?.value || "member";
        const nextActive = lockRoleOrActive ? true : Boolean(bodyEl.querySelector("#rbacIsActive")?.checked);
        const password = bodyEl.querySelector("#rbacPassword")?.value || "";
        const displayName = bodyEl.querySelector("#rbacDisplayName")?.value?.trim() || "";
        const tgId = bodyEl.querySelector("#rbacTgId")?.value?.trim() || "";

        if (isEdit && lockRoleOrActive && (!nextActive || nextRole !== "admin")) {
          ctx.toast(guard.lockedReason, "err");
          return;
        }

        const permsPayload = {};
        bodyEl.querySelectorAll("[data-perm-key]").forEach((cb) => {
          permsPayload[cb.dataset.permKey] = Boolean(cb.checked);
        });
        permsPayload.max_discount_pct = Math.min(50, Math.max(0, Number(slider?.value ?? 10)));

        const saveBtn = bodyEl.querySelector("#btnRbacSaveUser");
        saveBtn.disabled = true;
        try {
          if (isEdit) {
            const patchBody = {
              display_name: displayName,
              role: nextRole,
              telegram_user_id: tgId,
              is_active: nextActive,
              permissions: permsPayload,
            };
            if (password.trim().length > 0) {
              if (password.length < 6) {
                ctx.toast("Mật khẩu mới phải có ít nhất 6 ký tự.", "warn");
                saveBtn.disabled = false;
                return;
              }
              patchBody.new_password = password;
            }
            await apiFetch(`/api/v1/admin/users/${encodeURIComponent(existingUser.user_id)}`, {
              method: "PATCH",
              body: patchBody,
            });
            ctx.toast(`Đã cập nhật quyền cho ${existingUser.username}.`, "ok");
          } else {
            const uname = bodyEl.querySelector("#rbacUsername")?.value?.trim() || "";
            if (uname.length < 3) {
              ctx.toast("Tên đăng nhập phải từ 3 ký tự trở lên.", "warn");
              saveBtn.disabled = false;
              return;
            }
            if (password.length < 6) {
              ctx.toast("Mật khẩu phải có ít nhất 6 ký tự.", "warn");
              saveBtn.disabled = false;
              return;
            }
            await apiFetch("/api/v1/admin/users", {
              method: "POST",
              body: {
                username: uname,
                password,
                display_name: displayName || uname,
                role: nextRole,
                telegram_user_id: tgId,
                is_active: nextActive,
                permissions: permsPayload,
              },
            });
            ctx.toast(`Đã tạo tài khoản ${uname}.`, "ok");
          }
          ctx.haptic("success");
          ctx.closeModal();
          await _loadUsers();
          _renderView(container, ctx);
        } catch (err) {
          ctx.toast(err.message || "Không thể lưu tài khoản RBAC.", "err");
          saveBtn.disabled = false;
        }
      };
    }
  );
}

async function _toggleUserLock(user, container, ctx) {
  const guard = _isProtectedAdminAccount(user, ctx);
  if (user.is_active && (guard.isSelf || guard.isLastActiveAdmin)) {
    ctx.toast(guard.lockedReason, "err");
    return;
  }
  const targetState = !user.is_active;
  if (
    !targetState &&
    typeof window !== "undefined" &&
    !window.confirm(
      `Khóa tài khoản '${user.username}' (is_active=False)? Quyền truy cập Web, Mini App và Telegram sẽ bị thu hồi tức thì.`
    )
  ) {
    return;
  }
  _state.busy = true;
  _renderView(container, ctx);
  try {
    await apiFetch(`/api/v1/admin/users/${encodeURIComponent(user.user_id)}`, {
      method: "PATCH",
      body: { is_active: targetState },
    });
    ctx.haptic("success");
    ctx.toast(
      targetState
        ? `Đã mở khóa tài khoản ${user.username}.`
        : `Đã khóa tức thì tài khoản ${user.username} (is_active=False).`,
      "ok"
    );
    await _loadUsers();
  } catch (err) {
    ctx.toast(err.message || "Không thể thay đổi trạng thái khóa.", "err");
  } finally {
    _state.busy = false;
    _renderView(container, ctx);
  }
}

async function _deleteUser(user, container, ctx) {
  const guard = _isProtectedAdminAccount(user, ctx);
  if (guard.isSelf || guard.isLastActiveAdmin) {
    ctx.toast(guard.lockedReason, "err");
    return;
  }
  if (
    typeof window !== "undefined" &&
    !window.confirm(`Xóa vĩnh viễn tài khoản '${user.username}' (${user.user_id})?`)
  ) {
    return;
  }
  _state.busy = true;
  _renderView(container, ctx);
  try {
    await apiFetch(`/api/v1/admin/users/${encodeURIComponent(user.user_id)}`, {
      method: "DELETE",
    });
    ctx.haptic("success");
    ctx.toast(`Đã xóa tài khoản ${user.username}.`, "ok");
    await _loadUsers();
  } catch (err) {
    ctx.toast(err.message || "Không thể xóa tài khoản.", "err");
  } finally {
    _state.busy = false;
    _renderView(container, ctx);
  }
}

function _renderView(container, ctx) {
  if (!ctx?.user?.is_admin) {
    container.innerHTML = `<div class="panel-card"><p class="error-text">Chỉ Quản trị viên (Admin) mới được phép truy cập Admin RBAC.</p></div>`;
    return;
  }

  const q = _state.searchQuery.trim().toLowerCase();
  const filtered = _state.users.filter((u) => {
    if (!q) return true;
    const hay = `${u.username || ""} ${u.display_name || ""} ${u.telegram_user_id || ""} ${
      u.user_id || ""
    }`.toLowerCase();
    return hay.includes(q);
  });

  const activeCount = _state.users.filter((u) => u.is_active).length;
  const lockedCount = _state.users.length - activeCount;
  const adminCount = _state.users.filter((u) => u.role === "admin" && u.is_active).length;

  const userCardsHtml =
    filtered.length === 0
      ? `<div class="panel-card"><p class="hint-text">Không có tài khoản nào khớp từ khóa.</p></div>`
      : filtered
          .map((u) => {
            const guard = _isProtectedAdminAccount(u, ctx);
            const lockDisabled = _state.busy || (u.is_active && (guard.isSelf || guard.isLastActiveAdmin));
            const delDisabled = _state.busy || guard.isSelf || guard.isLastActiveAdmin;
            return `
              <article class="doc-card" data-user-id="${escapeHtml(u.user_id)}">
                <div class="doc-card-head">
                  <div>
                    <span class="doc-code">${escapeHtml(u.user_id)}</span>
                    <h3 class="doc-title">${escapeHtml(u.display_name || u.username)}</h3>
                  </div>
                  <div class="badge-row">
                    <span class="status-pill ${u.role === "admin" ? "info" : "ok"}">${escapeHtml(u.role)}</span>
                    <span class="status-pill ${u.is_active ? "ok" : "err"}">${
                      u.is_active ? "Active" : "Locked"
                    }</span>
                  </div>
                </div>

                <div class="doc-meta">
                  <span>Username: <strong>${escapeHtml(u.username)}</strong></span>
                  <span>Canonical: <code>usr:${escapeHtml(u.username)}</code></span>
                  <span>TG ID: <strong>${escapeHtml(u.telegram_user_id || "Chưa gắn")}</strong></span>
                </div>

                ${_renderPermBadges(u)}

                ${
                  guard.lockedReason
                    ? `<p class="hint-text">${escapeHtml(guard.lockedReason)}</p>`
                    : ""
                }

                <div class="btn-row">
                  <button type="button" class="btn btn-secondary" data-rbac-edit="${escapeHtml(u.user_id)}" ${_state.busy ? "disabled" : ""}>Phân quyền</button>
                  <button type="button" class="btn ${u.is_active ? "btn-danger" : "btn-success"}" data-rbac-lock="${escapeHtml(u.user_id)}" ${lockDisabled ? "disabled" : ""}>
                    ${u.is_active ? "Khóa tức thì" : "Mở khóa"}
                  </button>
                  <button type="button" class="btn btn-ghost" data-rbac-del="${escapeHtml(u.user_id)}" ${delDisabled ? "disabled" : ""}>Xóa</button>
                </div>
              </article>
            `;
          })
          .join("");

  container.innerHTML = `
    <section class="panel-card">
      <div class="section-header">
        <div>
          <h2 class="section-title">Quản trị RBAC & Thu hồi tức thì</h2>
          <p class="hint-text">Đồng bộ quyền giữa Web, Telegram Bot & Mini App (is_active=False có hiệu lực ngay).</p>
        </div>
        <button type="button" id="btnRbacReload" class="btn btn-secondary">Tải lại</button>
      </div>

      <div class="kpi-strip">
        <div class="kpi-cell"><span class="kpi-val">${_state.users.length}</span><span class="kpi-lbl">Tổng User</span></div>
        <div class="kpi-cell"><span class="kpi-val">${activeCount}</span><span class="kpi-lbl">Đang mở</span></div>
        <div class="kpi-cell"><span class="kpi-val">${lockedCount}</span><span class="kpi-lbl">Đã khóa</span></div>
        <div class="kpi-cell"><span class="kpi-val">${adminCount}</span><span class="kpi-lbl">Admin mở</span></div>
      </div>

      <div class="doc-meta" style="margin-top:10px;">
        <span>Env Admin: <code>${escapeHtml(_state.envAdminUsername)}</code></span>
        <span>Env TG Allowed: ${escapeHtml(_state.envAllowedIds.join(", ") || "—")}</span>
        <span>Env TG Admins: ${escapeHtml(_state.envAdminIds.join(", ") || "—")}</span>
      </div>
    </section>

    <section class="panel-card toolbar-stack">
      <input
        id="rbacSearchInput"
        type="search"
        class="control-input"
        placeholder="Tìm theo username, tên hiển thị hoặc Telegram ID..."
        value="${escapeHtml(_state.searchQuery)}"
      />
    </section>

    <section class="item-list">${userCardsHtml}</section>

    <section class="sticky-action-bar">
      <button type="button" id="btnRbacCreateUser" class="btn btn-primary btn-block" ${
        _state.busy ? "disabled" : ""
      }>+ Tạo tài khoản RBAC mới</button>
    </section>
  `;

  _bindEvents(container, ctx);
}

function _bindEvents(container, ctx) {
  const reloadBtn = container.querySelector("#btnRbacReload");
  if (reloadBtn) {
    reloadBtn.onclick = async () => {
      await _loadUsers();
      _renderView(container, ctx);
      ctx.toast("Đã làm mới danh sách RBAC.", "info");
    };
  }

  const createBtn = container.querySelector("#btnRbacCreateUser");
  if (createBtn) {
    createBtn.onclick = () => _openUserFormModal(null, container, ctx);
  }

  const searchEl = container.querySelector("#rbacSearchInput");
  if (searchEl) {
    searchEl.oninput = (e) => {
      _state.searchQuery = e.target.value;
      _renderView(container, ctx);
      const refocused = container.querySelector("#rbacSearchInput");
      if (refocused) {
        refocused.focus();
        const len = refocused.value.length;
        refocused.setSelectionRange(len, len);
      }
    };
  }

  container.querySelectorAll("[data-rbac-edit]").forEach((btn) => {
    btn.onclick = () => {
      const target = _state.users.find((u) => u.user_id === btn.dataset.rbacEdit);
      if (target) _openUserFormModal(target, container, ctx);
    };
  });

  container.querySelectorAll("[data-rbac-lock]").forEach((btn) => {
    btn.onclick = () => {
      const target = _state.users.find((u) => u.user_id === btn.dataset.rbacLock);
      if (target) _toggleUserLock(target, container, ctx);
    };
  });

  container.querySelectorAll("[data-rbac-del]").forEach((btn) => {
    btn.onclick = () => {
      const target = _state.users.find((u) => u.user_id === btn.dataset.rbacDel);
      if (target) _deleteUser(target, container, ctx);
    };
  });
}

export async function mountAdminRbacView(container, ctx) {
  if (!ctx?.user?.is_admin) {
    container.innerHTML = `<div class="panel-card"><p class="error-text">Chỉ Quản trị viên (Admin) mới được phép truy cập Admin RBAC.</p></div>`;
    return;
  }
  container.innerHTML = `<div class="panel-card"><div class="state-box"><div class="spinner"></div><p class="hint-text">Đang tải danh sách tài khoản RBAC...</p></div></div>`;
  try {
    await _loadUsers();
    _renderView(container, ctx);
  } catch (err) {
    container.innerHTML = `<div class="panel-card"><p class="error-text">${escapeHtml(err.message || "Lỗi tải Admin RBAC")}</p></div>`;
  }
}

export const mountAdminView = mountAdminRbacView;
