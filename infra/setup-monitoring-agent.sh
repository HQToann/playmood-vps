#!/usr/bin/env bash
# setup-monitoring-agent.sh - Cài Node Exporter (cổng 9100) và Promtail đẩy log về Loki trung tâm trên mỗi VM (VM1..VM4)
# Chạy: sudo ./setup-monitoring-agent.sh [vm1|vm2|vm3|vm4]

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$DIR/common.sh"

require_root "setup-monitoring-agent.sh"
load_env "$DIR"
require_vars VM1_IP VM2_IP VM3_IP VM4_IP

VM_ROLE="${1:-$(hostname -s)}"
HOST_NAME="$(hostname)"
MONITORING_IP="${MONITORING_IP:-$VM4_IP}"
AGENT_DIR="/opt/playmood/monitoring-agent"

install_docker "mon-agent"

mkdir -p "$AGENT_DIR"
sed -e "s|__MONITORING_IP__|$MONITORING_IP|g" \
    -e "s|__VM_ROLE__|$VM_ROLE|g" \
    -e "s|__HOST_NAME__|$HOST_NAME|g" \
    "$DIR/monitoring/promtail/promtail-config.yml.tmpl" > "$AGENT_DIR/promtail-config.yml"

cat > "$AGENT_DIR/docker-compose.yml" <<EOF
services:
  node-exporter:
    image: prom/node-exporter:v1.8.2
    container_name: playmood-node-exporter
    restart: unless-stopped
    network_mode: host
    pid: host
    mem_limit: 64m
    command:
      - "--path.rootfs=/host"
    volumes:
      - "/:/host:ro,rslave"

  promtail:
    image: grafana/promtail:3.3.2
    container_name: playmood-promtail
    restart: unless-stopped
    mem_limit: 128m
    command:
      - "-config.file=/etc/promtail/config.yml"
    volumes:
      - ./promtail-config.yml:/etc/promtail/config.yml:ro
      - /var/lib/docker/containers:/var/lib/docker/containers:ro
      - /var/log:/var/log:ro
EOF

log "[mon-agent] Khởi động node_exporter và promtail cho $VM_ROLE (đẩy về $MONITORING_IP:3100)"
docker compose -f "$AGENT_DIR/docker-compose.yml" up -d

log "[mon-agent] Chỉ mở cổng 9100/tcp cho Prometheus tại $MONITORING_IP"
ufw allow from "$MONITORING_IP" to any port 9100 proto tcp
local_ips="$(ip -o -4 addr show 2>/dev/null || true)"
if grep -qF " ${MONITORING_IP}/" <<< "$local_ips"; then
  # Prometheus chạy trong Docker bridge trên chính host MONITORING_IP cần gọi được node_exporter (network_mode: host)
  ufw allow from 172.16.0.0/12 to any port 9100 proto tcp
fi
ufw --force enable

log "[mon-agent] XONG trên $VM_ROLE."
