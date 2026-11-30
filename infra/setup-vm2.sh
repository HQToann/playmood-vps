#!/usr/bin/env bash
# =============================================================
# setup-vm2.sh - Dựng VM2: Docker cho Recommender
# Chạy: sudo ./setup-vm2.sh
# =============================================================
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$DIR/common.sh"

ROLE="vm2"
HOST="playmood-vm2"
REAL_USER="${SUDO_USER:-root}"

require_root "setup-vm2.sh"
load_env "$DIR"
require_vars VM1_IP VM2_IP VM3_IP VM4_IP

common_setup "$ROLE" "$VM2_IP" "$HOST"
install_docker "$ROLE"

APP_DIR="/opt/playmood/vm2"
DATA_DIR="/srv/playmood-data/recommender"

log "[$ROLE] Tạo thư mục cấu hình ($APP_DIR) và thư mục data riêng ($DATA_DIR)"
mkdir -p "$APP_DIR" "$DATA_DIR"
chown -R "$REAL_USER":"$REAL_USER" "$APP_DIR" "$DATA_DIR"

# Máy 2 chỉ nhận SSH; container tự kết nối ra Kafka (vm4:9092) và PostgreSQL (vm3:5432)
ufw --force enable

log "[$ROLE] XONG. Kiểm tra nhanh:"
echo "  docker --version ; nc -zv $VM4_IP 9092 ; nc -zv $VM3_IP 5432"
