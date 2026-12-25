import json
import os
import re
import signal
import subprocess
import sys
from datetime import datetime, timezone

import requests
from dotenv import load_dotenv

# Nạp biến môi trường từ tệp .env để bảo mật API Token
load_dotenv()

CF_ACCOUNT_ID = os.getenv("CF_ACCOUNT_ID")
CF_KV_NAMESPACE_ID = os.getenv("CF_KV_NAMESPACE_ID")
CF_API_TOKEN = os.getenv("CF_API_TOKEN")
LOCAL_AGENT_URL = os.getenv("LOCAL_AGENT_URL", "http://127.0.0.1:8000")
KV_KEY_NAME = "ACTIVE_TUNNEL"

# Biểu thức chính quy nhận diện chính xác URL Quick Tunnel do cloudflared sinh ra
TUNNEL_URL_PATTERN = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")

# Tái sử dụng kết nối TCP qua Session để giảm độ trễ khi gửi nhiều yêu cầu HTTP
http_session = requests.Session()
http_session.headers.update({
    "Authorization": f"Bearer {CF_API_TOKEN}",
    "Content-Type": "text/plain; charset=utf-8",
})


def update_cloudflare_kv(status: str, tunnel_url: str = "") -> bool:
    """
    Ghi đè trạng thái và URL động của Quick Tunnel lên Cloudflare KV thông qua REST API.
    """
    endpoint = (
        f"https://api.cloudflare.com/client/v4/accounts/{CF_ACCOUNT_ID}"
        f"/storage/kv/namespaces/{CF_KV_NAMESPACE_ID}/values/{KV_KEY_NAME}"
    )
    payload = {
        "status": status,
        "url": tunnel_url,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }

    try:
        # Đặt timeout=10 giây để tránh treo tiến trình nếu mạng gặp sự cố
        response = http_session.put(
            endpoint,
            data=json.dumps(payload),
            timeout=10,
        )
        response.raise_for_status()
        print(f"[KV SYNC OK] Trạng thái: {status.upper()} | Đích: {tunnel_url or 'N/A'}")
        return True
    except requests.RequestException as exc:
        print(f"[KV SYNC ERROR] Không thể cập nhật Cloudflare KV: {exc}")
        return False


def run_quick_tunnel() -> None:
    """
    Khởi chạy tiến trình cloudflared Quick Tunnel, đọc luồng log theo thời gian thực
    để bắt URL động và duy trì đường hầm cho tới khi nhận tín hiệu dừng.
    """
    # Kiểm tra cấu hình bắt buộc trước khi khởi chạy đường hầm
    if not all([CF_ACCOUNT_ID, CF_KV_NAMESPACE_ID, CF_API_TOKEN]):
        print("[ERROR] Thiếu biến môi trường CF_ACCOUNT_ID, CF_KV_NAMESPACE_ID hoặc CF_API_TOKEN.")
        sys.exit(1)

    cmd = ["cloudflared", "tunnel", "--url", LOCAL_AGENT_URL]
    print(f"[START] Đang mở Quick Tunnel cho {LOCAL_AGENT_URL}...")

    # Gộp stderr vào stdout vì cloudflared xuất URL đường hầm qua luồng stderr
    process = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
        encoding="utf-8",
        errors="replace",
    )

    def handle_shutdown(signum, frame):
        """Bắt tín hiệu đóng tiến trình (Ctrl+C hoặc tắt máy) để chuyển trạng thái về offline."""
        print("\n[STOP] Đang đóng Quick Tunnel và cập nhật trạng thái Offline...")
        update_cloudflare_kv(status="offline", tunnel_url="")
        process.terminate()
        sys.exit(0)

    # Đăng ký hàm dọn dẹp cho cả tín hiệu ngắt bàn phím và tắt hệ thống
    signal.signal(signal.SIGINT, handle_shutdown)
    signal.signal(signal.SIGTERM, handle_shutdown)

    url_synced = False

    try:
        # Đọc liên tục từng dòng log để: (1) bắt URL tức thì, (2) không làm đầy bộ đệm OS pipe
        for line in iter(process.stdout.readline, ""):
            if not url_synced:
                match = TUNNEL_URL_PATTERN.search(line)
                if match:
                    dynamic_url = match.group(0)
                    print(f"[FOUND] Quick Tunnel URL mới: {dynamic_url}")
                    url_synced = update_cloudflare_kv(status="online", tunnel_url=dynamic_url)
            # In lại các dòng quan trọng để theo dõi kết nối nếu cần
            if "ERR" in line or "Registered tunnel connection" in line:
                print(f"[cloudflared] {line.strip()}")

        process.wait()
    finally:
        # Đảm bảo luôn đặt trạng thái offline nếu cloudflared tự thoát đột ngột
        update_cloudflare_kv(status="offline", tunnel_url="")
        if process.poll() is None:
            process.terminate()


if __name__ == "__main__":
    run_quick_tunnel()