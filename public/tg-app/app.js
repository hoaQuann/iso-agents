import {
  authenticateMiniApp,
  clearSession,
  fetchBootstrap,
  getSessionToken,
  getTelegramWebApp,
  isRunningInTelegramWebView,
  loginWithPassword,
  onAuthInvalidated,
} from "./api.js";
import { mountHitl2View } from "./hitl2.js";
import { mountHitl3View } from "./hitl3.js";
import { mountPitchDeckView } from "./pitch_deck.js";
import { mountAdminRbacView } from "./admin_rbac.js";

const _appState = {
  user: null,
  capabilities: { hitl2: false, hitl3: false, sales_deck: false, admin_rbac: false },
  activeView: "",
  initialView: "",
  initialTaskId: "",
  activeTaskId: "",
  activeSessionId: "",
  modalOpen: false,
};

const _els = {};

function _cacheDom() {
  if (typeof document === "undefined") return;
  _els.topSubtitle = document.getElementById("topSubtitle");
  _els.userRolePill = document.getElementById("userRolePill");
  _els.btnLogout = document.getElementById("btnLogout");
  _els.authGate = document.getElementById("authGate");
  _els.authLoadingBox = document.getElementById("authLoadingBox");
  _els.authErrorBox = document.getElementById("authErrorBox");
  _els.authErrorTitle = document.getElementById("authErrorTitle");
  _els.authErrorDetail = document.getElementById("authErrorDetail");
  _els.btnRetryAuth = document.getElementById("btnRetryAuth");
  _els.browserLoginForm = document.getElementById("browserLoginForm");
  _els.loginUsername = document.getElementById("loginUsername");
  _els.loginPassword = document.getElementById("loginPassword");
  _els.loginFormError = document.getElementById("loginFormError");
  _els.btnLoginSubmit = document.getElementById("btnLoginSubmit");
  _els.viewContainer = document.getElementById("viewContainer");
  _els.bottomNav = document.getElementById("bottomNav");
  _els.modalBackdrop = document.getElementById("modalBackdrop");
  _els.modalTitle = document.getElementById("modalTitle");
  _els.modalBody = document.getElementById("modalBody");
  _els.btnCloseModal = document.getElementById("btnCloseModal");
  _els.toastStack = document.getElementById("toastStack");
}

function _normalizeViewName(raw) {
  const v = String(raw || "").trim().toLowerCase();
  if (v === "hitl2" || v === "hitl_2" || v === "docs") return "hitl2";
  if (v === "hitl3" || v === "hitl_3" || v === "forms") return "hitl3";
  if (v === "sales" || v === "pitch" || v === "pitch_deck" || v === "deck") return "sales";
  if (v === "admin" || v === "admin_rbac" || v === "rbac") return "admin";
  return "";
}

export function parseLaunchParams(fallbackStartParam = "") {
  if (typeof window === "undefined") {
    return { view: "", taskId: "", sessionId: "" };
  }
  const urlParams = new URLSearchParams(window.location.search || "");
  let view = _normalizeViewName(urlParams.get("view"));
  let taskId = (urlParams.get("task_id") || "").trim();
  let sessionId = (urlParams.get("session_id") || "").trim();

  const tg = getTelegramWebApp();
  const startParam = String(
    tg?.initDataUnsafe?.start_param ||
      urlParams.get("tgWebAppStartParam") ||
      fallbackStartParam ||
      ""
  ).trim();

  if (startParam) {
    if (startParam.includes("=")) {
      const sp = new URLSearchParams(startParam);
      if (!view) view = _normalizeViewName(sp.get("view"));
      if (!taskId) taskId = (sp.get("task_id") || "").trim();
      if (!sessionId) sessionId = (sp.get("session_id") || "").trim();
    } else if (startParam.startsWith("hitl2_")) {
      if (!view) view = "hitl2";
      if (!taskId) taskId = startParam.slice(6).trim();
    } else if (startParam.startsWith("hitl3_")) {
      if (!view) view = "hitl3";
      if (!taskId) taskId = startParam.slice(6).trim();
    } else if (startParam.startsWith("sales_")) {
      if (!view) view = "sales";
      if (!sessionId) sessionId = startParam.slice(6).trim();
    } else if (!view) {
      view = _normalizeViewName(startParam);
    }
  }

  return { view, taskId, sessionId };
}

function _toast(message, kind = "info") {
  if (!_els.toastStack || !message) return;
  const el = document.createElement("div");
  el.className = `toast ${kind}`;
  el.textContent = String(message);
  _els.toastStack.appendChild(el);
  setTimeout(() => {
    el.remove();
  }, 3600);
}

function _haptic(type = "light") {
  const tg = getTelegramWebApp();
  try {
    if (!tg?.HapticFeedback) return;
    if (type === "success" || type === "warning" || type === "error") {
      tg.HapticFeedback.notificationOccurred(type);
    } else {
      tg.HapticFeedback.impactOccurred("light");
    }
  } catch (_) {
    // Ignore unsupported Telegram WebApp versions.
  }
}

function _openModal(title, renderFn) {
  if (!_els.modalBackdrop || !_els.modalTitle || !_els.modalBody) return;
  _els.modalTitle.textContent = title || "Chi tiết";
  _els.modalBody.innerHTML = "";
  if (typeof renderFn === "function") {
    renderFn(_els.modalBody);
  }
  _els.modalBackdrop.classList.remove("hidden");
  _appState.modalOpen = true;
  _syncTelegramBackButton();
}

function _closeModal() {
  if (!_els.modalBackdrop) return;
  _els.modalBackdrop.classList.add("hidden");
  if (_els.modalBody) _els.modalBody.innerHTML = "";
  _appState.modalOpen = false;
  _syncTelegramBackButton();
}

function _syncTelegramBackButton() {
  const tg = getTelegramWebApp();
  if (!tg?.BackButton) return;
  try {
    if (_appState.modalOpen) {
      tg.BackButton.show();
    } else {
      tg.BackButton.hide();
    }
  } catch (_) {
    // Ignore on desktop / older clients.
  }
}

function _computeAllowedViews(user, capabilities) {
  const perms = user?.permissions || {};
  const isAdmin = Boolean(user?.is_admin);
  const canDelivery = Boolean(isAdmin || perms.can_use_delivery || capabilities?.hitl2 || capabilities?.hitl3);
  const canSales = Boolean(isAdmin || perms.can_use_sales || capabilities?.sales_deck);
  const canAdmin = Boolean(isAdmin || capabilities?.admin_rbac);
  return {
    hitl2: canDelivery,
    hitl3: canDelivery,
    sales: canSales,
    admin: canAdmin,
  };
}

function _showAuthLoading() {
  _els.authGate.classList.remove("hidden");
  _els.authLoadingBox.classList.remove("hidden");
  _els.authErrorBox.classList.add("hidden");
  _els.browserLoginForm.classList.add("hidden");
  _els.viewContainer.classList.add("hidden");
  _els.bottomNav.classList.add("hidden");
}

function _showAuthError(title, detail, { showRetry = true } = {}) {
  _els.authGate.classList.remove("hidden");
  _els.authLoadingBox.classList.add("hidden");
  _els.authErrorBox.classList.remove("hidden");
  _els.browserLoginForm.classList.add("hidden");
  _els.viewContainer.classList.add("hidden");
  _els.bottomNav.classList.add("hidden");
  _els.authErrorTitle.textContent = title || "Không thể xác thực";
  _els.authErrorDetail.textContent = detail || "";
  _els.btnRetryAuth.classList.toggle("hidden", !showRetry);
}

function _showBrowserLogin(errorMessage = "") {
  _els.authGate.classList.remove("hidden");
  _els.authLoadingBox.classList.add("hidden");
  _els.authErrorBox.classList.add("hidden");
  _els.browserLoginForm.classList.remove("hidden");
  _els.viewContainer.classList.add("hidden");
  _els.bottomNav.classList.add("hidden");
  _els.topSubtitle.textContent = "Chế độ Web Fallback (ngoài Telegram)";
  if (errorMessage) {
    _els.loginFormError.textContent = errorMessage;
    _els.loginFormError.classList.remove("hidden");
  } else {
    _els.loginFormError.classList.add("hidden");
  }
}

function _renderAuthenticatedShell() {
  const user = _appState.user;
  const allowed = _computeAllowedViews(user, _appState.capabilities);

  _els.authGate.classList.add("hidden");
  _els.viewContainer.classList.remove("hidden");
  _els.bottomNav.classList.remove("hidden");

  const displayName = user?.display_name || user?.username || "Người dùng";
  _els.topSubtitle.textContent = user?.telegram_user_id
    ? `${displayName} • TG ${user.telegram_user_id}`
    : displayName;
  _els.userRolePill.textContent = user?.is_admin ? "Admin" : "Member";
  _els.userRolePill.className = `role-pill ${user?.is_admin ? "admin" : ""}`;
  _els.userRolePill.classList.remove("hidden");
  _els.btnLogout.classList.toggle("hidden", isRunningInTelegramWebView());

  const tabs = Array.from(_els.bottomNav.querySelectorAll(".nav-tab"));
  const enabledViews = [];
  for (const tab of tabs) {
    const viewKey = tab.dataset.view;
    const isOk = Boolean(allowed[viewKey]);
    tab.classList.toggle("hidden", !isOk);
    if (isOk) {
      enabledViews.push(viewKey);
      tab.onclick = () => _activateView(viewKey);
    }
  }

  if (enabledViews.length === 0) {
    _els.bottomNav.classList.add("hidden");
    _els.viewContainer.innerHTML = `
      <div class="panel-card state-box">
        <p class="state-title">Chưa được cấp quyền Mini App</p>
        <p class="state-hint">Tài khoản hiện tại chưa bật quyền Delivery (HITL #2/#3), Sales Pitch Deck hoặc Admin RBAC.</p>
      </div>
    `;
    return;
  }

  const targetView =
    _appState.initialView && allowed[_appState.initialView]
      ? _appState.initialView
      : enabledViews[0];
  _activateView(targetView);
}

function _buildContext() {
  return {
    user: _appState.user,
    capabilities: _appState.capabilities,
    initialTaskId: _appState.initialTaskId,
    activeTaskId: _appState.activeTaskId,
    activeSessionId: _appState.activeSessionId,
    setActiveTaskId: (tid) => {
      _appState.activeTaskId = String(tid || "").trim();
    },
    setActiveSessionId: (sid) => {
      _appState.activeSessionId = String(sid || "").trim();
    },
    toast: _toast,
    haptic: _haptic,
    openModal: _openModal,
    closeModal: _closeModal,
    navigate: (viewKey) => _activateView(viewKey),
  };
}

async function _activateView(viewKey) {
  const allowed = _computeAllowedViews(_appState.user, _appState.capabilities);
  if (!allowed[viewKey]) {
    _toast("Bạn không có quyền truy cập mục này.", "err");
    return;
  }

  _appState.activeView = viewKey;
  _els.bottomNav.querySelectorAll(".nav-tab").forEach((tab) => {
    tab.classList.toggle("active", tab.dataset.view === viewKey);
  });

  const ctx = _buildContext();
  if (viewKey === "hitl2") {
    await mountHitl2View(_els.viewContainer, ctx);
  } else if (viewKey === "hitl3") {
    await mountHitl3View(_els.viewContainer, ctx);
  } else if (viewKey === "sales") {
    await mountPitchDeckView(_els.viewContainer, ctx);
  } else if (viewKey === "admin") {
    await mountAdminRbacView(_els.viewContainer, ctx);
  }
}

async function _bootstrapAuthenticatedSession() {
  const boot = await fetchBootstrap();
  _appState.user = boot.user;
  _appState.capabilities = boot.capabilities || _appState.capabilities;
  _renderAuthenticatedShell();
}

async function _initAuth() {
  _showAuthLoading();
  const tg = getTelegramWebApp();
  if (tg) {
    try {
      tg.ready();
      tg.expand();
      if (tg.BackButton && typeof tg.BackButton.onClick === "function") {
        tg.BackButton.onClick(() => {
          if (_appState.modalOpen) _closeModal();
        });
      }
    } catch (_) {
      // Ignore WebApp bridge quirks.
    }
  }

  if (isRunningInTelegramWebView()) {
    try {
      const authRes = await authenticateMiniApp(tg.initData);
      _appState.user = authRes.user;
      if (authRes.start_param) {
        const spLaunch = parseLaunchParams(authRes.start_param);
        if (!_appState.initialView && spLaunch.view) _appState.initialView = spLaunch.view;
        if (!_appState.initialTaskId && spLaunch.taskId) {
          _appState.initialTaskId = spLaunch.taskId;
          _appState.activeTaskId = spLaunch.taskId;
        }
        if (!_appState.activeSessionId && spLaunch.sessionId) {
          _appState.activeSessionId = spLaunch.sessionId;
        }
      }
      await _bootstrapAuthenticatedSession();
    } catch (err) {
      _showAuthError(
        err.isRevoked ? "Tài khoản đã bị thu hồi quyền" : "Xác thực Telegram thất bại",
        err.message || "Không thể xác minh Telegram initData.",
        { showRetry: !err.isRevoked }
      );
    }
    return;
  }

  if (getSessionToken()) {
    try {
      await _bootstrapAuthenticatedSession();
      return;
    } catch (err) {
      clearSession();
      _showBrowserLogin(err.message || "");
      return;
    }
  }

  _showBrowserLogin("");
}

function _wireGlobalHandlers() {
  onAuthInvalidated((err) => {
    const isTg = isRunningInTelegramWebView();
    if (isTg) {
      _showAuthError(
        err?.isRevoked ? "Tài khoản đã bị khóa / thu hồi" : "Phiên làm việc hết hạn",
        err?.message || "Vui lòng mở lại Mini App từ bot Telegram.",
        { showRetry: !err?.isRevoked }
      );
    } else {
      _showBrowserLogin(err?.message || "Phiên đăng nhập hết hạn hoặc đã bị thu hồi.");
    }
  });

  if (_els.btnRetryAuth) {
    _els.btnRetryAuth.onclick = () => _initAuth();
  }

  if (_els.btnLogout) {
    _els.btnLogout.onclick = () => {
      clearSession();
      _els.userRolePill.classList.add("hidden");
      _els.btnLogout.classList.add("hidden");
      _showBrowserLogin("");
    };
  }

  if (_els.btnCloseModal) {
    _els.btnCloseModal.onclick = _closeModal;
  }
  if (_els.modalBackdrop) {
    _els.modalBackdrop.onclick = (e) => {
      if (e.target === _els.modalBackdrop) _closeModal();
    };
  }

  if (_els.browserLoginForm) {
    _els.browserLoginForm.onsubmit = async (e) => {
      e.preventDefault();
      if (isRunningInTelegramWebView()) return;
      _els.loginFormError.classList.add("hidden");
      _els.btnLoginSubmit.disabled = true;
      try {
        const res = await loginWithPassword(
          _els.loginUsername.value,
          _els.loginPassword.value
        );
        _appState.user = res.user;
        await _bootstrapAuthenticatedSession();
      } catch (err) {
        _els.loginFormError.textContent = err.message || "Đăng nhập thất bại.";
        _els.loginFormError.classList.remove("hidden");
      } finally {
        _els.btnLoginSubmit.disabled = false;
      }
    };
  }
}

export async function startMiniApp() {
  _cacheDom();
  const launch = parseLaunchParams();
  _appState.initialView = launch.view;
  _appState.initialTaskId = launch.taskId;
  _appState.activeTaskId = launch.taskId;
  _appState.activeSessionId = launch.sessionId;
  _wireGlobalHandlers();
  await _initAuth();
}

if (typeof document !== "undefined") {
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      startMiniApp();
    });
  } else {
    startMiniApp();
  }
}
