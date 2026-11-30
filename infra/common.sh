#!/usr/bin/env bash
# =============================================================
# common.sh - Hàm dùng chung cho 4 máy ảo PlayMood (Ubuntu 22.04)
# Được source bởi setup-vm1.sh .. setup-vm4.sh
# =============================================================

export DEBIAN_FRONTEND=noninteractive

log()  { echo -e "\n\033[1;32m==> $*\033[0m"; }
warn() { echo -e "\033[1;33m[!] $*\033[0m"; }
die()  { echo -e "\033[1;31m[x] $*\033[0m" >&2; exit 1; }

require_root() {
  local script_name="${1:-$(basename "$0")}"
  [[ $EUID -eq 0 ]] || die "Chạy bằng sudo:  sudo ./$script_name"
}

load_env() {
  local dir="$1"
  [[ -f "$dir/.env" ]] || die "Thiếu file .env (cp .env.example .env rồi sửa)"
  set -a
  # shellcheck disable=SC1091
  source "$dir/.env"
  set +a
}

require_vars() {
  local v
  for v in "$@"; do
    [[ -n "${!v:-}" ]] || die "Thiếu biến $v trong .env"
  done
}

set_static_ip() {
  local role="$1" my_ip="$2"
  require_vars NET_IFACE NET_PREFIX GATEWAY DNS1 DNS2

  log "[$role] Đặt IP tĩnh $my_ip/$NET_PREFIX trên $NET_IFACE"
  ip link show "$NET_IFACE" >/dev/null 2>&1 \
    || die "Không thấy card mạng $NET_IFACE. Chạy 'ip a' rồi sửa NET_IFACE trong .env"

  cat > /etc/netplan/99-playmood-static.yaml <<EOF
network:
  version: 2
  ethernets:
    $NET_IFACE:
      dhcp4: false
      addresses: [$my_ip/$NET_PREFIX]
      routes:
        - to: default
          via: $GATEWAY
      nameservers:
        addresses: [$DNS1, $DNS2]
EOF
  chmod 600 /etc/netplan/99-playmood-static.yaml
  netplan generate
  warn "netplan apply có thể làm rớt SSH nếu IP đổi. Nếu rớt, SSH lại bằng $my_ip"
  netplan apply || warn "netplan apply lỗi, kiểm tra lại file 99-playmood-static.yaml"
}

common_setup() {
  local role="$1" my_ip="$2" host="$3"
  require_vars VM1_IP VM2_IP VM3_IP VM4_IP

  log "[$role] Cập nhật hệ thống + cài gói cơ bản"
  apt-get update -y
  apt-get upgrade -y
  apt-get install -y curl wget gnupg lsb-release ca-certificates \
    ufw git vim htop net-tools chrony

  log "[$role] Đặt hostname = $host"
  hostnamectl set-hostname "$host"

  log "[$role] Cập nhật /etc/hosts"
  sed -i '/# BEGIN playmood/,/# END playmood/d' /etc/hosts
  cat >> /etc/hosts <<EOF
# BEGIN playmood
$VM1_IP playmood-vm1 k3s
$VM2_IP playmood-vm2 recsys
$VM3_IP playmood-vm3 db
$VM4_IP playmood-vm4 kafka
# END playmood
EOF

  if [[ "${SET_STATIC_IP:-no}" == "yes" ]]; then
    set_static_ip "$role" "$my_ip"
  else
    warn "Bỏ qua đặt IP tĩnh (SET_STATIC_IP != yes). Nhớ tự đặt IP $my_ip"
  fi

  log "[$role] Firewall: mặc định chặn vào, mở SSH"
  ufw --force reset >/dev/null
  ufw default deny incoming
  ufw default allow outgoing
  ufw allow 22/tcp
}

install_docker() {
  local role="$1"
  local real_user="${SUDO_USER:-root}"

  if command -v docker >/dev/null 2>&1 && docker compose version >/dev/null 2>&1; then
    log "[$role] Docker & Docker Compose đã có, bỏ qua"
  else
    log "[$role] Cài Docker Engine + Docker Compose plugin"
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor --yes -o /etc/apt/keyrings/docker.gpg
    chmod a+r /etc/apt/keyrings/docker.gpg

    echo \
      "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu \
      $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
      > /etc/apt/sources.list.d/docker.list

    apt-get update -y
    apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
    systemctl enable docker
    systemctl start docker
  fi

  if [[ "$real_user" != "root" ]]; then
    usermod -aG docker "$real_user" || true
  fi
}
