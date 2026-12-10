#!/usr/bin/env bash
# setup-vm1.sh - Dựng VM1: Docker + K3s + Ingress (Traefik)
# Chạy: sudo ./setup-vm1.sh

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$DIR/common.sh"

ROLE="vm1"
HOST="playmood-vm1"
REAL_USER="${SUDO_USER:-root}"

require_root "setup-vm1.sh"
load_env "$DIR"
require_vars VM1_IP VM2_IP VM3_IP VM4_IP K3S_ADMIN_IPS

K3S_VERSION="${K3S_VERSION:-v1.31.6+k3s1}"

# Chặn cấu hình mở rộng cổng 6443 ra toàn Internet
IFS=',' read -ra ADMIN_ADDRS <<< "$K3S_ADMIN_IPS"
CLEAN_ADMIN_ADDRS=()
for raw_addr in "${ADMIN_ADDRS[@]}"; do
  addr="${raw_addr//[[:space:]]/}"
  [[ -n "$addr" ]] || continue
  case "${addr,,}" in
    "0.0.0.0/0"|"::/0"|"*"|"any"|"anywhere")
      die "K3S_ADMIN_IPS không được phép chứa '$addr'. Hãy chỉ định IP hoặc CIDR quản trị cụ thể."
      ;;
  esac
  CLEAN_ADMIN_ADDRS+=("$addr")
done
[[ ${#CLEAN_ADMIN_ADDRS[@]} -gt 0 ]] || die "K3S_ADMIN_IPS phải có ít nhất một IP hoặc CIDR quản trị hợp lệ."

common_setup "$ROLE" "$VM1_IP" "$HOST"
install_docker "$ROLE"

if ! command -v k3s >/dev/null 2>&1; then
  log "[$ROLE] Cài K3s phiên bản $K3S_VERSION"
  curl -sfL https://get.k3s.io | INSTALL_K3S_VERSION="$K3S_VERSION" INSTALL_K3S_EXEC="--write-kubeconfig-mode 600 --tls-san $VM1_IP" sh -
else
  log "[$ROLE] K3s đã có, giữ nguyên bản hiện tại và siết quyền kubeconfig 600"
  chmod 600 /etc/rancher/k3s/k3s.yaml 2>/dev/null || true
fi

log "[$ROLE] Đợi node Ready"
for _ in $(seq 1 30); do
  k3s kubectl get nodes 2>/dev/null | grep -q ' Ready' && break
  sleep 4
done
k3s kubectl wait --for=condition=Ready node --all --timeout=120s

if [[ "$REAL_USER" != "root" ]]; then
  UHOME="$(getent passwd "$REAL_USER" | cut -d: -f6)"
  mkdir -p "$UHOME/.kube"
  chmod 700 "$UHOME/.kube"
  cp /etc/rancher/k3s/k3s.yaml "$UHOME/.kube/config"
  chmod 600 "$UHOME/.kube/config"
  chown -R "$REAL_USER":"$REAL_USER" "$UHOME/.kube"
  grep -qF 'KUBECONFIG' "$UHOME/.bashrc" || echo 'export KUBECONFIG=$HOME/.kube/config' >> "$UHOME/.bashrc"
fi

log "[$ROLE] Tạo namespace playmood (nếu chưa có)"
k3s kubectl create namespace playmood --dry-run=client -o yaml | k3s kubectl apply -f -

if [[ -f "$DIR/../k3s/ingress.yaml" ]]; then
  log "[$ROLE] Apply k3s/ingress.yaml"
  k3s kubectl apply -f "$DIR/../k3s/ingress.yaml"
fi

log "[$ROLE] Firewall: 80 (Cloudflare), 443, 6443 (chỉ IP quản trị: ${CLEAN_ADMIN_ADDRS[*]}), cho pod/service CIDR của K3s"
ufw allow 80/tcp
ufw allow 443/tcp
ufw allow from "$VM1_IP" to any port 6443 proto tcp
for admin_addr in "${CLEAN_ADMIN_ADDRS[@]}"; do
  ufw allow from "$admin_addr" to any port 6443 proto tcp
done
ufw allow from 10.42.0.0/16
ufw allow from 10.43.0.0/16
ufw default allow routed
ufw --force enable

log "[$ROLE] XONG. Kiểm tra nhanh:"
echo "  docker --version ; kubectl get nodes ; kubectl get pods -A"
echo "  Nhớ tạo secret playmood-env trước khi deploy pod:"
echo "    kubectl create secret generic playmood-env --from-env-file=app.env -n playmood"
