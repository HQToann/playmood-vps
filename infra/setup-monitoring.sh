#!/usr/bin/env bash
# setup-monitoring.sh - Dựng stack giám sát trung tâm (Prometheus, Blackbox Exporter, Loki, Grafana) cho 4 VM
# Mặc định chạy trên VM4 (hoặc host đặt trong MONITORING_IP): sudo ./setup-monitoring.sh

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$DIR/common.sh"

require_root "setup-monitoring.sh"
load_env "$DIR"
require_vars VM1_IP VM2_IP VM3_IP VM4_IP K3S_ADMIN_IPS GRAFANA_ADMIN_PASSWORD

if [[ "$GRAFANA_ADMIN_PASSWORD" == "change_me_grafana_pw" ]]; then
  die "GRAFANA_ADMIN_PASSWORD vẫn đang là giá trị mẫu trong .env"
fi

MONITORING_IP="${MONITORING_IP:-$VM4_IP}"
GRAFANA_ADMIN_USER="${GRAFANA_ADMIN_USER:-admin}"
MON_DIR="/opt/playmood/monitoring"
MON_DATA="/srv/playmood-data/monitoring"

install_docker "monitoring"

log "[monitoring] Sao chép cấu hình vào $MON_DIR và tạo dữ liệu $MON_DATA"
mkdir -p "$MON_DIR" \
  "$MON_DATA/prometheus" "$MON_DATA/loki" "$MON_DATA/grafana"

# nobody(65534) cho prometheus, grafana(472), loki(10001)
chown -R 65534:65534 "$MON_DATA/prometheus"
chown -R 10001:10001 "$MON_DATA/loki"
chown -R 472:472 "$MON_DATA/grafana"

rm -rf "$MON_DIR/prometheus" "$MON_DIR/loki" "$MON_DIR/grafana"
cp -r "$DIR/monitoring/prometheus" "$MON_DIR/prometheus"
cp -r "$DIR/monitoring/loki" "$MON_DIR/loki"
cp -r "$DIR/monitoring/grafana" "$MON_DIR/grafana"
cp "$DIR/monitoring/docker-compose.yml" "$MON_DIR/docker-compose.yml"

sed -e "s|__VM1_IP__|$VM1_IP|g" \
    -e "s|__VM2_IP__|$VM2_IP|g" \
    -e "s|__VM3_IP__|$VM3_IP|g" \
    -e "s|__VM4_IP__|$VM4_IP|g" \
    "$DIR/monitoring/prometheus/prometheus.yml.tmpl" > "$MON_DIR/prometheus/prometheus.yml"

cat > "$MON_DIR/.env" <<EOF
GRAFANA_ADMIN_USER=$GRAFANA_ADMIN_USER
GRAFANA_ADMIN_PASSWORD=$GRAFANA_ADMIN_PASSWORD
EOF
chmod 600 "$MON_DIR/.env"

log "[monitoring] Khởi động Prometheus, Blackbox Exporter, Loki và Grafana"
docker compose -f "$MON_DIR/docker-compose.yml" --env-file "$MON_DIR/.env" up -d --force-recreate

EXT_IFACE="$(detect_ext_iface "$MONITORING_IP")"
[[ -n "$EXT_IFACE" ]] || die "Không xác định được card mạng ngoài cho $MONITORING_IP"

IFS=',' read -ra ADMIN_ADDRS <<< "$K3S_ADMIN_IPS"
CLEAN_ADMINS=()
for raw_addr in "${ADMIN_ADDRS[@]}"; do
  addr="${raw_addr//[[:space:]]/}"
  [[ -n "$addr" ]] || continue
  case "${addr,,}" in
    "0.0.0.0/0"|"::/0"|"*"|"any"|"anywhere")
      die "K3S_ADMIN_IPS không được phép chứa '$addr'."
      ;;
  esac
  CLEAN_ADMINS+=("$addr")
done
[[ ${#CLEAN_ADMINS[@]} -gt 0 ]] || die "K3S_ADMIN_IPS không hợp lệ."

log "[monitoring] Mở UFW & chain iptables riêng PLAYMOOD-MON (không xóa rule dịch vụ sẵn có)"
ufw allow from "$VM1_IP" to any port 3100 proto tcp
ufw allow from "$VM2_IP" to any port 3100 proto tcp
ufw allow from "$VM3_IP" to any port 3100 proto tcp
ufw allow from "$VM4_IP" to any port 3100 proto tcp
ufw route allow from 172.16.0.0/12 to any port 3100 proto tcp
for admin_addr in "${CLEAN_ADMINS[@]}"; do
  ufw allow from "$admin_addr" to any port 3000 proto tcp
done
ufw --force enable

MON_FW="$MON_DIR/apply-monitoring-firewall.sh"
{
  cat <<EOF
#!/usr/bin/env bash
set -euo pipefail
EXT_IFACE="$EXT_IFACE"
iptables -N DOCKER-USER 2>/dev/null || true
iptables -N PLAYMOOD-MON 2>/dev/null || true
iptables -F PLAYMOOD-MON
while iptables -C DOCKER-USER -j PLAYMOOD-MON 2>/dev/null; do
  iptables -D DOCKER-USER -j PLAYMOOD-MON
done
iptables -I DOCKER-USER 1 -j PLAYMOOD-MON
iptables -A PLAYMOOD-MON -i "\$EXT_IFACE" -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
for src_ip in "$VM1_IP" "$VM2_IP" "$VM3_IP" "$VM4_IP"; do
  iptables -A PLAYMOOD-MON -i "\$EXT_IFACE" -s "\$src_ip" -p tcp --dport 3100 -j RETURN
done
iptables -A PLAYMOOD-MON -i "\$EXT_IFACE" -p tcp --dport 3100 -j DROP
EOF
  for admin_addr in "${CLEAN_ADMINS[@]}"; do
    echo "iptables -A PLAYMOOD-MON -i \"\$EXT_IFACE\" -s \"$admin_addr\" -p tcp --dport 3000 -j RETURN"
  done
  cat <<'EOF'
iptables -A PLAYMOOD-MON -i "$EXT_IFACE" -p tcp --dport 3000 -j DROP
iptables -A PLAYMOOD-MON -j RETURN
EOF
} > "$MON_FW"
chmod 700 "$MON_FW"
"$MON_FW"

cat > /etc/systemd/system/playmood-monitoring-firewall.service <<EOF
[Unit]
Description=PlayMood Monitoring Firewall Rules
After=docker.service playmood-docker-firewall.service
Requires=docker.service

[Service]
Type=oneshot
ExecStart=$MON_FW
RemainAfterExit=yes

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable playmood-monitoring-firewall.service >/dev/null

log "[monitoring] XONG. Grafana: http://$MONITORING_IP:3000 (chỉ mở cho K3S_ADMIN_IPS)"
echo "  Nhớ chạy sudo ./setup-monitoring-agent.sh trên từng VM (VM1..VM4) để đẩy metrics & logs."
