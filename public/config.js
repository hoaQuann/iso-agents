/* Khi mở trực tiếp qua Local (localhost/127.0.0.1) hoặc tên miền riêng Cloudflare Named Tunnel
 * (VD: https://demo.iso-agents.com), giữ same-origin "" để gọi trực tiếp FastAPI không qua CORS.
 * Chỉ khi mở bản giao diện tĩnh trên *.vercel.app mới trỏ sang Named Tunnel cố định.
 */
const _host = (window.location.hostname || "").toLowerCase();
const _isVercelFrontend = _host.endsWith(".vercel.app");
window.ISO_AGENT_CONFIG = {
  API_BASE_URL: _isVercelFrontend ? "https://demo.iso-agents.com" : "",
};
