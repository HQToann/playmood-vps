#!/usr/bin/env bash
# =============================================================
# setup-vm4.sh - Dựng VM4: Apache Kafka KRaft (Docker Compose)
# File Docker/Compose: /opt/playmood/vm4
# Thư mục Data riêng:  /srv/playmood-data/kafka
# Chạy: sudo ./setup-vm4.sh
# =============================================================
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$DIR/common.sh"

ROLE="vm4"
HOST="playmood-vm4"

require_root "setup-vm4.sh"
load_env "$DIR"
require_vars VM1_IP VM2_IP VM3_IP VM4_IP \
  KAFKA_VERSION KAFKA_TOPICS KAFKA_PARTITIONS

common_setup "$ROLE" "$VM4_IP" "$HOST"
install_docker "$ROLE"

COMPOSE_DIR="/opt/playmood/vm4"
KAFKA_DATA="/srv/playmood-data/kafka"

log "[$ROLE] Tạo thư mục Docker ($COMPOSE_DIR) và thư mục data riêng ($KAFKA_DATA)"
mkdir -p "$COMPOSE_DIR" "$KAFKA_DATA"
# Image apache/kafka chạy bằng user appuser (UID 1000)
chown -R 1000:1000 "$KAFKA_DATA"

cat > "$COMPOSE_DIR/docker-compose.yml" <<EOF
services:
  kafka:
    image: apache/kafka:${KAFKA_VERSION}
    container_name: playmood-kafka
    restart: unless-stopped
    ports:
      - "9092:9092"
    environment:
      KAFKA_NODE_ID: 1
      KAFKA_PROCESS_ROLES: broker,controller
      KAFKA_LISTENERS: PLAINTEXT://0.0.0.0:9092,CONTROLLER://localhost:9093
      KAFKA_ADVERTISED_LISTENERS: PLAINTEXT://${VM4_IP}:9092
      KAFKA_CONTROLLER_LISTENER_NAMES: CONTROLLER
      KAFKA_LISTENER_SECURITY_PROTOCOL_MAP: CONTROLLER:PLAINTEXT,PLAINTEXT:PLAINTEXT
      KAFKA_CONTROLLER_QUORUM_VOTERS: 1@localhost:9093
      KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR: 1
      KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR: 1
      KAFKA_TRANSACTION_STATE_LOG_MIN_ISR: 1
      KAFKA_NUM_PARTITIONS: ${KAFKA_PARTITIONS}
      KAFKA_AUTO_CREATE_TOPICS_ENABLE: "true"
      KAFKA_LOG_RETENTION_HOURS: 168
      KAFKA_LOG_DIRS: /var/lib/kafka/data
      KAFKA_HEAP_OPTS: "-Xms512m -Xmx512m"
      CLUSTER_ID: "MkU3OEVBNTcwNTJENDM2Qk"
    volumes:
      - /srv/playmood-data/kafka:/var/lib/kafka/data
EOF

log "[$ROLE] Khởi động Kafka KRaft bằng Docker Compose (image apache/kafka:${KAFKA_VERSION})"
docker compose -f "$COMPOSE_DIR/docker-compose.yml" up -d

log "[$ROLE] Đợi broker lên rồi tạo topic"
for i in $(seq 1 30); do
  docker exec playmood-kafka /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server localhost:9092 --list >/dev/null 2>&1 && break
  sleep 2
  [[ $i -eq 30 ]] && die "Kafka không lên. Xem: docker logs playmood-kafka"
done

for t in $KAFKA_TOPICS; do
  docker exec playmood-kafka /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server localhost:9092 \
    --create --if-not-exists --topic "$t" \
    --partitions "$KAFKA_PARTITIONS" --replication-factor 1
done

log "[$ROLE] Firewall: chỉ cho vm1, vm2 vào cổng 9092"
ufw allow from "$VM1_IP" to any port 9092 proto tcp
ufw allow from "$VM2_IP" to any port 9092 proto tcp
ufw --force enable

log "[$ROLE] XONG. Kiểm tra nhanh:"
echo "  docker ps"
echo "  docker exec playmood-kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 --list"
