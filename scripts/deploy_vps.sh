#!/usr/bin/env bash
set -euo pipefail

# ==============================================================================
# ISO AGENT PLATFORM — Script triển khai 1 lệnh lên VPS Việt Nam / Singapore
# Hỗ trợ: Ubuntu 22.04/24.04 & Debian 12+ (Docker Compose + Caddy HTTPS / Tunnel)
# ==============================================================================

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
cd "${PROJECT_ROOT}"

COMPOSE_FILE="docker-compose.vps.yml"
DOMAIN=""
BIND_HOST="0.0.0.0"
APP_PORT="8000"
INSTALL_LIBREOFFICE="false"
DO_UPDATE="false"
DO_BACKUP="false"

print_help() {
  cat <<'EOF'
ISO Agent Platform — Triển khai 1 lệnh lên VPS Việt Nam / Singapore

Cách dùng:
  bash scripts/deploy_vps.sh [tùy chọn]

Tùy chọn:
  --domain <ten-mien>   Bật Caddy Auto-HTTPS cho tên miền (cần trỏ A record về IP VPS)
  --localhost-only      Chỉ mở cổng trên 127.0.0.1:8000 (khuyên dùng với Cloudflare Tunnel)
  --port <cong>         Cổng ngoài của FastAPI (mặc định: 8000)
  --libreoffice         Cài thêm LibreOffice trong Docker để bật Visual QA (VPS >= 4 GB RAM)
  --update              Chạy git pull --ff-only rồi build & khởi động lại không mất dữ liệu
  --backup              Sao lưu SQLite (data/iso_agent.db) & skills/ vào thư mục backups/
  -h, --help            Hiển thị hướng dẫn này

Ví dụ phổ biến:
  1) Triển khai có tên miền riêng (HTTPS tự động):
     bash scripts/deploy_vps.sh --domain iso.congtyban.vn

  2) Triển khai ẩn sau Cloudflare Tunnel (không mở cổng 80/443/8000 công khai):
     bash scripts/deploy_vps.sh --localhost-only

  3) Chạy nhanh kiểm thử bằng IP VPS trên cổng 8000:
     bash scripts/deploy_vps.sh
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain)
      DOMAIN="${2:-}"
      if [[ -z "${DOMAIN}" ]]; then
        echo "[LỖI] Thiếu tên miền sau cờ --domain." >&2
        exit 1
      fi
      shift 2
      ;;
    --localhost-only)
      BIND_HOST="127.0.0.1"
      shift
      ;;
    --port)
      APP_PORT="${2:-8000}"
      shift 2
      ;;
    --libreoffice)
      INSTALL_LIBREOFFICE="true"
      shift
      ;;
    --update)
      DO_UPDATE="true"
      shift
      ;;
    --backup)
      DO_BACKUP="true"
      shift
      ;;
    -h|--help)
      print_help
      exit 0
      ;;
    *)
      echo "[LỖI] Tham số không hợp lệ: $1" >&2
      print_help
      exit 1
      ;;
  esac
done

run_priv() {
  if [[ "${EUID}" -eq 0 ]]; then
    "$@"
  elif command -v sudo >/dev/null 2>&1; then
    sudo "$@"
  else
    echo "[LỖI] Cần quyền root hoặc sudo để thực hiện: $*" >&2
    exit 1
  fi
}

ensure_docker() {
  if ! command -v docker >/dev/null 2>&1; then
    echo "[1/5] Đang cài đặt Docker Engine chính thức..."
    if ! command -v curl >/dev/null 2>&1; then
      run_priv apt-get update
      run_priv apt-get install -y curl ca-certificates
    fi
    curl -fsSL https://get.docker.com | run_priv sh
    if [[ "${EUID}" -ne 0 ]]; then
      run_priv usermod -aG docker "${USER}" || true
    fi
  fi

  if ! docker compose version >/dev/null 2>&1; then
    echo "[1/5] Đang cài đặt docker-compose-plugin..."
    run_priv apt-get update
    run_priv apt-get install -y docker-compose-plugin
  fi
}

docker_compose() {
  if docker info >/dev/null 2>&1; then
    docker compose -f "${COMPOSE_FILE}" "$@"
  else
    run_priv docker compose -f "${COMPOSE_FILE}" "$@"
  fi
}

read_env_value() {
  local key="$1"
  if [[ ! -f .env ]]; then
    return 0
  fi
  local line
  line="$(grep -E "^${key}=" .env | tail -n 1 || true)"
  line="${line#*=}"
  line="${line%\"}"
  line="${line#\"}"
  line="${line%\'}"
  line="${line#\'}"
  printf '%s' "${line}" | tr -d '\r'
}

upsert_env_key() {
  local key="$1"
  local value="$2"
  local file=".env"
  if grep -qE "^${key}=" "${file}"; then
    sed -i "s|^${key}=.*|${key}=${value}|" "${file}"
  else
    printf '\n%s=%s\n' "${key}" "${value}" >> "${file}"
  fi
}

backup_data() {
  mkdir -p backups
  local stamp
  stamp="$(date +%Y%m%d_%H%M%S)"
  local tmp_db="backups/iso_agent_${stamp}.db"
  local out_tar="backups/iso_backup_${stamp}.tar.gz"

  if [[ -f data/iso_agent.db ]]; then
    if command -v sqlite3 >/dev/null 2>&1; then
      sqlite3 data/iso_agent.db ".backup '${tmp_db}'"
    else
      cp -f data/iso_agent.db "${tmp_db}"
    fi
  fi

  tar -czf "${out_tar}" \
    $( [[ -f "${tmp_db}" ]] && echo "${tmp_db}" ) \
    $( [[ -d skills ]] && echo "skills" ) \
    $( [[ -d secrets ]] && echo "secrets" )

  rm -f "${tmp_db}"
  echo "[OK] Đã sao lưu toàn bộ dữ liệu vào: ${out_tar}"
}

if [[ "${DO_BACKUP}" == "true" ]]; then
  backup_data
  exit 0
fi

ensure_docker
mkdir -p data outputs knowledge_base skills secrets backups deploy

if [[ ! -f .env ]]; then
  echo "[2/5] Tạo tệp .env từ .env.example cho môi trường VPS (Cloud Gemini + RBAC)..."
  cp .env.example .env
  upsert_env_key "LLM_PROVIDER" "gemini"
  upsert_env_key "CHAT_LLM_PROVIDER" "gemini"
  upsert_env_key "EMBEDDING_PROVIDER" "gemini"
  upsert_env_key "ENABLE_OLLAMA_FALLBACK_ON_429" "false"
  cat <<'EOF'

[CHÚ Ý] Hệ thống vừa tạo mới tệp .env. Hãy điền ít nhất các biến sau rồi chạy lại lệnh này:
  nano .env
  - GEMINI_API_KEY=<khóa API Gemini của bạn>
  - ACCESS_PASSWORD=<mật khẩu quản trị viên Web (khuyên >= 12 ký tự)>
  - ADMIN_USERNAME=admin
  - ENABLE_GATEWAY=true (nếu dùng Telegram)
  - TELEGRAM_BOT_TOKEN=<token bot> & GATEWAY_ADMIN_USER_IDS=<Telegram ID Admin>

EOF
  exit 0
fi

GEMINI_KEY_VAL="$(read_env_value "GEMINI_API_KEY")"
ACCESS_PW_VAL="$(read_env_value "ACCESS_PASSWORD")"
if [[ -z "${GEMINI_KEY_VAL}" || "${GEMINI_KEY_VAL}" == "your_gemini_api_key_here" ]]; then
  echo "[LỖI] GEMINI_API_KEY trong .env đang trống hoặc còn giá trị mẫu. Hãy cập nhật .env trước khi triển khai." >&2
  exit 1
fi
if [[ -z "${ACCESS_PW_VAL}" ]]; then
  echo "[LỖI] ACCESS_PASSWORD trong .env không được để trống khi chạy trên VPS công khai." >&2
  exit 1
fi

if [[ "${DO_UPDATE}" == "true" ]]; then
  echo "[2/5] Đang kéo mã nguồn mới nhất (git pull --ff-only)..."
  git pull --ff-only
fi

PROFILE_ARGS=()
if [[ -n "${DOMAIN}" ]]; then
  BIND_HOST="127.0.0.1"
  PROFILE_ARGS=(--profile caddy)
  if [[ ! -f deploy/Caddyfile ]]; then
    cp deploy/Caddyfile.example deploy/Caddyfile
  fi
fi

export VPS_DOMAIN="${DOMAIN:-localhost}"
export VPS_BIND_HOST="${BIND_HOST}"
export VPS_APP_PORT="${APP_PORT}"
export VPS_INSTALL_LIBREOFFICE="${INSTALL_LIBREOFFICE}"

echo "[3/5] Đang build và khởi chạy container 24/7 (${COMPOSE_FILE})..."
docker_compose "${PROFILE_ARGS[@]}" up -d --build

echo "[4/5] Đang chờ máy chủ sẵn sàng tại /health..."
HEALTH_OK="false"
for _ in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${APP_PORT}/health" >/dev/null 2>&1; then
    HEALTH_OK="true"
    break
  fi
  sleep 2
done

if [[ "${HEALTH_OK}" != "true" ]]; then
  echo "[LỖI] Dịch vụ chưa phản hồi /health sau 60s. 40 dòng log gần nhất:" >&2
  docker_compose logs --tail=40 iso-agent || true
  exit 1
fi

echo "[5/5] Triển khai thành công!"
echo "----------------------------------------------------------------------"
if [[ -n "${DOMAIN}" ]]; then
  echo "  Web App HTTPS : https://${DOMAIN}"
elif [[ "${BIND_HOST}" == "127.0.0.1" ]]; then
  echo "  Local App     : http://127.0.0.1:${APP_PORT} (trỏ Cloudflare Tunnel vào đây)"
else
  echo "  Web App HTTP  : http://<IP_VPS>:${APP_PORT}"
fi
echo "  Xem log live  : docker compose -f ${COMPOSE_FILE} logs -f iso-agent"
echo "  Sao lưu DB    : bash scripts/deploy_vps.sh --backup"
echo "  Cập nhật code : bash scripts/deploy_vps.sh --update"
echo "----------------------------------------------------------------------"
