/* Cấu hình URL của Backend Docker (Google Cloud Run / Railway / Render)
 * - Để trống "" khi chạy cùng nguồn (local uvicorn hoặc đã bật proxy rewrites trong vercel.json)
 * - Hoặc điền trực tiếp URL Backend: VD "https://iso-agent-backend-xxxxx.a.run.app" (không có dấu / ở cuối)
 */
window.ISO_AGENT_CONFIG = {
  API_BASE_URL: "",
};
