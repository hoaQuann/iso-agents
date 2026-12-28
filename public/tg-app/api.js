/**
 * Shared ES Module API & Auth client for Telegram Mini App (`public/tg-app`).
 * Pure native ES Module — zero build step, passes `node --check`.
 */

const TOKEN_STORAGE_KEY = "tg_app_iso_token";
const USER_STORAGE_KEY = "tg_app_iso_user";

let _memoryToken = "";
let _memoryUser = null;
let _authInvalidatedHandler = null;

export class ApiError extends Error {
  constructor(message, { status = 0, detail = "", payload = null, isRevoked = false } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail || message;
    this.payload = payload;
    this.isRevoked = isRevoked;
  }
}

export function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function getApiBaseUrl() {
  if (typeof window === "undefined") return "";
  const cfg = window.ISO_AGENT_CONFIG;
  const raw = cfg && typeof cfg.API_BASE_URL === "string" ? cfg.API_BASE_URL.trim() : "";
  return raw.replace(/\/+$/, "");
}

export function buildApiUrl(path) {
  const cleanPath = String(path || "");
  if (/^https?:\/\//i.test(cleanPath)) return cleanPath;
  const base = getApiBaseUrl();
  if (!base) return cleanPath;
  return cleanPath.startsWith("/") ? `${base}${cleanPath}` : `${base}/${cleanPath}`;
}

export function getTelegramWebApp() {
  if (typeof window === "undefined") return null;
  return window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
}

export function isRunningInTelegramWebView() {
  const tg = getTelegramWebApp();
  return Boolean(tg && typeof tg.initData === "string" && tg.initData.trim().length > 0);
}

export function getSessionToken() {
  if (_memoryToken) return _memoryToken;
  try {
    if (typeof sessionStorage !== "undefined") {
      const stored = sessionStorage.getItem(TOKEN_STORAGE_KEY) || "";
      if (stored) _memoryToken = stored;
      return stored;
    }
  } catch (_) {
    // Ignore restricted WebView storage errors; in-memory token remains active.
  }
  return _memoryToken;
}

export function setSessionToken(token, user = null) {
  _memoryToken = String(token || "").trim();
  if (user !== undefined) {
    _memoryUser = user || null;
  }
  try {
    if (typeof sessionStorage !== "undefined") {
      if (_memoryToken) {
        sessionStorage.setItem(TOKEN_STORAGE_KEY, _memoryToken);
      } else {
        sessionStorage.removeItem(TOKEN_STORAGE_KEY);
      }
      if (_memoryUser) {
        sessionStorage.setItem(USER_STORAGE_KEY, JSON.stringify(_memoryUser));
      } else if (!_memoryToken) {
        sessionStorage.removeItem(USER_STORAGE_KEY);
      }
    }
  } catch (_) {
    // Ignore storage quota/privacy mode failures.
  }
}

export function getCachedUser() {
  if (_memoryUser) return _memoryUser;
  try {
    if (typeof sessionStorage !== "undefined") {
      const raw = sessionStorage.getItem(USER_STORAGE_KEY);
      if (raw) {
        _memoryUser = JSON.parse(raw);
        return _memoryUser;
      }
    }
  } catch (_) {
    // Ignore malformed JSON.
  }
  return null;
}

export function clearSession() {
  _memoryToken = "";
  _memoryUser = null;
  try {
    if (typeof sessionStorage !== "undefined") {
      sessionStorage.removeItem(TOKEN_STORAGE_KEY);
      sessionStorage.removeItem(USER_STORAGE_KEY);
    }
  } catch (_) {
    // Ignore storage errors.
  }
}

export function onAuthInvalidated(handler) {
  _authInvalidatedHandler = typeof handler === "function" ? handler : null;
}

function _formatErrorDetail(payload, fallback) {
  if (!payload) return fallback;
  if (typeof payload === "string") return payload;
  if (typeof payload.detail === "string") return payload.detail;
  if (Array.isArray(payload.detail)) {
    return payload.detail
      .map((item) => {
        if (typeof item === "string") return item;
        const loc = Array.isArray(item?.loc) ? item.loc.join(".") : "";
        const msg = item?.msg || JSON.stringify(item);
        return loc ? `${loc}: ${msg}` : msg;
      })
      .join("; ");
  }
  if (typeof payload.message === "string") return payload.message;
  return fallback;
}

function _looksRevoked(detail) {
  const txt = String(detail || "").toLowerCase();
  return (
    txt.includes("vô hiệu hóa") ||
    txt.includes("thu hồi") ||
    txt.includes("is_active") ||
    txt.includes("revoked") ||
    txt.includes("bị khóa")
  );
}

async function _parseErrorResponse(res) {
  const fallback = res.statusText || `HTTP ${res.status}`;
  let payload = null;
  let detail = fallback;
  try {
    const ct = res.headers.get("Content-Type") || "";
    if (ct.includes("application/json")) {
      payload = await res.json();
      detail = _formatErrorDetail(payload, fallback);
    } else {
      const txt = (await res.text()).trim();
      if (txt) detail = txt;
    }
  } catch (_) {
    // Keep fallback status text.
  }
  return { payload, detail };
}

function _normalizeAuthFailureMessage(status, detail) {
  if (status === 401) {
    if (_looksRevoked(detail)) {
      return `Tài khoản đã bị thu hồi quyền truy cập (is_active=False): ${detail}`;
    }
    return detail || "Phiên đăng nhập đã hết hạn hoặc bị thu hồi (401).";
  }
  if (status === 403) {
    return detail || "Bạn không có quyền truy cập chức năng hoặc hồ sơ này (403).";
  }
  return detail;
}

/**
 * Authenticate inside Telegram Mini App via verified `initData` HMAC.
 */
export async function authenticateMiniApp(initData) {
  const rawInit = String(initData || "").trim();
  if (!rawInit) {
    throw new ApiError("Thiếu Telegram WebApp initData để xác thực.", { status: 401 });
  }
  const res = await fetch(buildApiUrl("/api/v1/tg-webapp/auth"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ init_data: rawInit }),
  });
  if (!res.ok) {
    const { payload, detail } = await _parseErrorResponse(res);
    const isRevoked = _looksRevoked(detail);
    clearSession();
    throw new ApiError(_normalizeAuthFailureMessage(res.status, detail), {
      status: res.status,
      detail,
      payload,
      isRevoked,
    });
  }
  const data = await res.json();
  if (!data?.token || !data?.user) {
    throw new ApiError("Phản hồi xác thực Mini App không hợp lệ.", { status: 500, payload: data });
  }
  setSessionToken(data.token, data.user);
  return data;
}

/**
 * Browser fallback login ONLY allowed outside Telegram WebView (`!Telegram.WebApp.initData`).
 */
export async function loginWithPassword(username, password) {
  if (isRunningInTelegramWebView()) {
    throw new ApiError(
      "Đang chạy trong Telegram WebView; chỉ chấp nhận xác thực qua initData HMAC.",
      { status: 403 }
    );
  }
  const res = await fetch(buildApiUrl("/api/v1/auth/login"), {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      username: String(username || "").trim(),
      password: String(password || ""),
    }),
  });
  if (!res.ok) {
    const { payload, detail } = await _parseErrorResponse(res);
    throw new ApiError(_normalizeAuthFailureMessage(res.status, detail), {
      status: res.status,
      detail,
      payload,
      isRevoked: _looksRevoked(detail),
    });
  }
  const data = await res.json();
  if (!data?.token || !data?.user) {
    throw new ApiError("Phản hồi đăng nhập không hợp lệ.", { status: 500, payload: data });
  }
  setSessionToken(data.token, data.user);
  return data;
}

/**
 * Core authenticated fetch wrapper attaching `Authorization: Bearer <token>`.
 */
export async function apiFetch(path, opts = {}) {
  const {
    method = "GET",
    headers: customHeaders = {},
    body = undefined,
    rawResponse = false,
  } = opts;

  const headers = new Headers(customHeaders);
  const token = getSessionToken();
  if (token && !headers.has("Authorization")) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  if (body && typeof body === "object" && !(body instanceof FormData) && !(body instanceof Blob) && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  const normalizedBody =
    body && typeof body === "object" && !(body instanceof FormData) && !(body instanceof Blob) && typeof body !== "string"
      ? JSON.stringify(body)
      : body;

  const res = await fetch(buildApiUrl(path), {
    method,
    headers,
    body: normalizedBody,
  });

  if (!res.ok) {
    const { payload, detail } = await _parseErrorResponse(res);
    const isRevoked = res.status === 401 || _looksRevoked(detail);
    const msg = _normalizeAuthFailureMessage(res.status, detail);
    const err = new ApiError(msg, {
      status: res.status,
      detail,
      payload,
      isRevoked: res.status === 401 && _looksRevoked(detail),
    });
    if (res.status === 401) {
      clearSession();
      if (_authInvalidatedHandler) {
        _authInvalidatedHandler(err);
      }
    } else if (isRevoked && _authInvalidatedHandler && _looksRevoked(detail)) {
      _authInvalidatedHandler(err);
    }
    throw err;
  }

  if (rawResponse) return res;

  const ct = res.headers.get("Content-Type") || "";
  if (ct.includes("application/json")) {
    return res.json();
  }
  return res.text();
}

export async function fetchBootstrap() {
  return apiFetch("/api/v1/tg-webapp/bootstrap");
}

function _extractFilenameFromDisposition(headerVal, fallback) {
  const raw = String(headerVal || "");
  const utf8Match = raw.match(/filename\*=UTF-8''([^;]+)/i);
  if (utf8Match && utf8Match[1]) {
    try {
      return decodeURIComponent(utf8Match[1].trim());
    } catch (_) {
      return utf8Match[1].trim();
    }
  }
  const plainMatch = raw.match(/filename="?([^";]+)"?/i);
  if (plainMatch && plainMatch[1]) {
    return plainMatch[1].trim();
  }
  return fallback || "download";
}

function _toAbsoluteHttpsUrl(url) {
  const resolved = buildApiUrl(url);
  if (typeof window === "undefined") return resolved;
  try {
    return new URL(resolved, window.location.origin).href;
  } catch (_) {
    return resolved;
  }
}

/**
 * Download protected binary files cleanly inside Telegram WebView or desktop browsers.
 * Uses `Telegram.WebApp.downloadFile` when available on tokenized HTTPS URLs, otherwise
 * fetches via Bearer token and handles mobile WebView Blob/Share download limitations.
 */
export async function downloadProtectedFile(url, filename = "download", opts = {}) {
  const tg = getTelegramWebApp();
  const absUrl = _toAbsoluteHttpsUrl(url);
  const hasQueryToken = /[?&](token|dl_token|sig)=/i.test(absUrl);

  if (
    tg &&
    typeof tg.downloadFile === "function" &&
    /^https:\/\//i.test(absUrl) &&
    (hasQueryToken || opts.preferTelegramNative === true)
  ) {
    return new Promise((resolve) => {
      try {
        tg.downloadFile({ url: absUrl, file_name: filename }, (accepted) => {
          resolve({ method: "telegram_downloadFile", accepted: Boolean(accepted), filename });
        });
      } catch (_) {
        resolve({ method: "telegram_downloadFile_error", accepted: false, filename });
      }
    });
  }

  const res = await apiFetch(url, { method: "GET", rawResponse: true });
  const blob = await res.blob();
  const finalName = _extractFilenameFromDisposition(res.headers.get("Content-Disposition"), filename);

  // Mobile WebViews (especially iOS WKWebView inside Telegram) often block `<a download>` on blob URLs.
  // Prefer Web Share API with File when running on mobile WebView and supported.
  const platform = String(tg?.platform || "").toLowerCase();
  const isMobileTg = Boolean(tg && (platform === "ios" || platform === "android"));
  if (isMobileTg && typeof navigator !== "undefined" && typeof navigator.canShare === "function" && typeof File !== "undefined") {
    try {
      const shareFile = new File([blob], finalName, {
        type: blob.type || "application/octet-stream",
      });
      if (navigator.canShare({ files: [shareFile] })) {
        await navigator.share({ files: [shareFile], title: finalName });
        return { method: "navigator_share", filename: finalName };
      }
    } catch (shareErr) {
      if (shareErr && shareErr.name === "AbortError") {
        return { method: "navigator_share_cancelled", filename: finalName };
      }
      // Fall through to anchor / blob URL fallback.
    }
  }

  const blobUrl = URL.createObjectURL(blob);
  try {
    const a = document.createElement("a");
    a.href = blobUrl;
    a.download = finalName;
    a.rel = "noopener";
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    a.remove();
  } catch (_) {
    if (typeof window !== "undefined") {
      window.open(blobUrl, "_blank", "noopener");
    }
  } finally {
    // Keep blob URL alive long enough for mobile WebViews to initiate transfer.
    setTimeout(() => URL.revokeObjectURL(blobUrl), 60000);
  }

  return { method: "blob_anchor", filename: finalName };
}

export const downloadAuthorizedFile = downloadProtectedFile;
