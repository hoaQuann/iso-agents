# SearXNG cục bộ (Tùy chọn — Lớp dự phòng thứ 3)

Gói Docker tối giản này giúp chạy máy tìm kiếm tổng hợp **SearXNG** miễn phí, không giới hạn quota ngay trên máy cá nhân để làm lớp dự phòng thứ 3 trong chuỗi `tavily -> gemini_grounding -> searxng` của Deep Research R2.

- **Bảo mật:** chỉ lắng nghe tại `127.0.0.1:8888`, không public ra mạng ngoài.
- **Tài nguyên:** giới hạn `mem_limit: 384m`, `1` worker (`0 MB` RAM khi tắt bằng `docker compose down`).
- **Yêu cầu:** Docker Desktop đang chạy. (Nếu chưa cần, bạn có thể bỏ qua — hệ thống vẫn dùng `gemini_grounding` và `tavily` bình thường.)

## 1. Tạo khóa bí mật ngẫu nhiên & bật container (PowerShell 5.1)

```powershell
Set-Location 'services\searxng'
$bytes = New-Object byte[] 32
[System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
$secret = ($bytes | ForEach-Object { $_.ToString('x2') }) -join ''
"SEARXNG_SECRET=$secret" | Set-Content -Path '.env.searxng' -Encoding ASCII

docker compose --env-file .env.searxng up -d
```

> Lưu ý: không commit tệp `.env.searxng` lên Git (đã nằm trong quy tắc `.env*` của `.gitignore`).

## 2. Kiểm tra endpoint JSON cục bộ

```powershell
$res = Invoke-RestMethod -Uri "http://127.0.0.1:8888/search?q=ISO+9001&format=json"
$res.results | Select-Object -First 3 title, url
```

## 3. Kích hoạt trong `.env` gốc của dự án

Mở tệp `.env` ở thư mục gốc `iso-agent-platform` và điền:

```env
SEARXNG_BASE_URL=http://127.0.0.1:8888
```

Sau đó khởi động lại backend (`ISOAgentPlatform`):

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\install_autostart_task.ps1 -Action restart
```

## 4. Tắt để giải phóng RAM khi không dùng

```powershell
Set-Location 'services\searxng'
docker compose down
```

Khi tắt, Deep Research R2 vẫn **tự động bỏ qua** lỗi kết nối SearXNG nếu Tavily hoặc Gemini Grounding khả dụng.
