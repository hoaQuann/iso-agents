/* Tự động dùng Backend Render khi mở trên Vercel (tránh trần upload 4.5MB & timeout proxy của Vercel Free),
 * và tự giữ same-origin "" khi chạy cục bộ trên localhost / 127.0.0.1.
 */
const _isLocalHost = ["localhost", "127.0.0.1"].includes(window.location.hostname);
window.ISO_AGENT_CONFIG = {
  API_BASE_URL: _isLocalHost ? "" : "https://iso-agent-backend.onrender.com",
};
