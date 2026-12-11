#!/usr/bin/env bash
# setup-vm4.sh - Dựng VM4: Apache Kafka KRaft (Docker Compose, >= 3 partitions, tùy chọn SASL_PLAINTEXT)
# File Docker/Compose: /opt/playmood/vm4
# Thư mục Data riêng:  /srv/playmood-data/kafka
# Chạy: sudo ./setup-vm4.sh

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

if ! [[ "$KAFKA_PARTITIONS" =~ ^[0-9]+$ ]] || [[ "$KAFKA_PARTITIONS" -lt 3 ]]; then
  die "KAFKA_PARTITIONS phải >= 3 để hỗ trợ consumer group song song (hiện tại: '$KAFKA_PARTITIONS')"
fi

KAFKA_SASL_ENABLED="${KAFKA_SASL_ENABLED:-no}"
KAFKA_SASL_USERNAME="${KAFKA_SASL_USERNAME:-}"
KAFKA_SASL_PASSWORD="${KAFKA_SASL_PASSWORD:-}"

common_setup "$ROLE" "$VM4_IP" "$HOST"
install_docker "$ROLE"

COMPOSE_DIR="/opt/playmood/vm4"
KAFKA_DATA="/srv/playmood-data/kafka"

log "[$ROLE] Tạo thư mục Docker ($COMPOSE_DIR) và thư mục data riêng ($KAFKA_DATA)"
mkdir -p "$COMPOSE_DIR" "$KAFKA_DATA"
# Image apache/kafka chạy bằng user appuser (UID 1000)
chown -R 1000:1000 "$KAFKA_DATA"

if [[ "$KAFKA_SASL_ENABLED" == "yes" ]]; then
  require_vars KAFKA_SASL_USERNAME KAFKA_SASL_PASSWORD
  if [[ "$KAFKA_SASL_USERNAME$KAFKA_SASL_PASSWORD" =~ [[:space:]\"\'\\] ]]; then
    die "KAFKA_SASL_USERNAME/KAFKA_SASL_PASSWORD không được chứa khoảng trắng hoặc dấu nháy."
  fi

  cat > "$COMPOSE_DIR/kafka_server_jaas.conf" <<EOF
KafkaServer {
    org.apache.kafka.common.security.plain.PlainLoginModule required
    username="$KAFKA_SASL_USERNAME"
    password="$KAFKA_SASL_PASSWORD"
    user_${KAFKA_SASL_USERNAME}="$KAFKA_SASL_PASSWORD";
};
EOF
  chmod 600 "$COMPOSE_DIR/kafka_server_jaas.conf"
  chown 1000:1000 "$COMPOSE_DIR/kafka_server_jaas.conf"

  cat > "$COMPOSE_DIR/admin-client.properties" <<EOF
security.protocol=SASL_PLAINTEXT
sasl.mechanism=PLAIN
sasl.jaas.config=org.apache.kafka.common.security.plain.PlainLoginModule required username="$KAFKA_SASL_USERNAME" password="$KAFKA_SASL_PASSWORD";
EOF
  chmod 600 "$COMPOSE_DIR/admin-client.properties"
  chown 1000:1000 "$COMPOSE_DIR/admin-client.properties"

  cat > "$COMPOSE_DIR/docker-compose.yml" <<EOF
services:
  kafka:
    image: apache/kafka:${KAFKA_VERSION}
    container_name: playmood-kafka
    restart: unless-stopped
    mem_limit: 768m
    ports:
      - "9092:9092"
    environment:
      KAFKA_NODE_ID: 1
      KAFKA_PROCESS_ROLES: broker,controller
      KAFKA_LISTENERS: CLIENT://0.0.0.0:9092,CONTROLLER://localhost:9093
      KAFKA_ADVERTISED_LISTENERS: CLIENT://${VM4_IP}:9092
      KAFKA_CONTROLLER_LISTENER_NAMES: CONTROLLER
      KAFKA_INTER_BROKER_LISTENER_NAME: CLIENT
      KAFKA_LISTENER_SECURITY_PROTOCOL_MAP: CONTROLLER:PLAINTEXT,CLIENT:SASL_PLAINTEXT
      KAFKA_SASL_ENABLED_MECHANISMS: PLAIN
      KAFKA_SASL_MECHANISM_INTER_BROKER_PROTOCOL: PLAIN
      KAFKA_OPTS: "-Djava.security.auth.login.config=/etc/kafka/kafka_server_jaas.conf"
      KAFKA_CONTROLLER_QUORUM_VOTERS: 1@localhost:9093
      KAFKA_OFFSETS_TOPIC_REPLICATION_FACTOR: 1
      KAFKA_TRANSACTION_STATE_LOG_REPLICATION_FACTOR: 1
      KAFKA_TRANSACTION_STATE_LOG_MIN_ISR: 1
      KAFKA_NUM_PARTITIONS: ${KAFKA_PARTITIONS}
      KAFKA_AUTO_CREATE_TOPICS_ENABLE: "false"
      KAFKA_LOG_RETENTION_HOURS: 168
      KAFKA_LOG_DIRS: /var/lib/kafka/data
      KAFKA_HEAP_OPTS: "-Xms512m -Xmx512m"
      CLUSTER_ID: "MkU3OEVBNTcwNTJENDM2Qk"
    volumes:
      - /srv/playmood-data/kafka:/var/lib/kafka/data
      - $COMPOSE_DIR/kafka_server_jaas.conf:/etc/kafka/kafka_server_jaas.conf:ro
      - $COMPOSE_DIR/admin-client.properties:/etc/kafka/admin-client.properties:ro
    healthcheck:
      test: ["CMD", "/opt/kafka/bin/kafka-topics.sh", "--bootstrap-server", "localhost:9092", "--command-config", "/etc/kafka/admin-client.properties", "--list"]
      interval: 10s
      timeout: 5s
      retries: 12
EOF
  KAFKA_ADMIN_ARGS=(--command-config /etc/kafka/admin-client.properties)
else
  cat > "$COMPOSE_DIR/docker-compose.yml" <<EOF
services:
  kafka:
    image: apache/kafka:${KAFKA_VERSION}
    container_name: playmood-kafka
    restart: unless-stopped
    mem_limit: 768m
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
      KAFKA_AUTO_CREATE_TOPICS_ENABLE: "false"
      KAFKA_LOG_RETENTION_HOURS: 168
      KAFKA_LOG_DIRS: /var/lib/kafka/data
      KAFKA_HEAP_OPTS: "-Xms512m -Xmx512m"
      CLUSTER_ID: "MkU3OEVBNTcwNTJENDM2Qk"
    volumes:
      - /srv/playmood-data/kafka:/var/lib/kafka/data
    healthcheck:
      test: ["CMD", "/opt/kafka/bin/kafka-topics.sh", "--bootstrap-server", "localhost:9092", "--list"]
      interval: 10s
      timeout: 5s
      retries: 12
EOF
  KAFKA_ADMIN_ARGS=()
fi

log "[$ROLE] Khởi động Kafka KRaft bằng Docker Compose (image apache/kafka:${KAFKA_VERSION}, SASL=$KAFKA_SASL_ENABLED)"
docker compose -f "$COMPOSE_DIR/docker-compose.yml" up -d

log "[$ROLE] Đợi broker lên rồi tạo/nâng cấp topic (>= ${KAFKA_PARTITIONS} partitions)"
for i in $(seq 1 30); do
  docker exec playmood-kafka /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server localhost:9092 "${KAFKA_ADMIN_ARGS[@]}" --list >/dev/null 2>&1 && break
  sleep 2
  [[ $i -eq 30 ]] && die "Kafka không lên. Xem: docker logs playmood-kafka"
done

for t in $KAFKA_TOPICS; do
  docker exec playmood-kafka /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server localhost:9092 "${KAFKA_ADMIN_ARGS[@]}" \
    --create --if-not-exists --topic "$t" \
    --partitions "$KAFKA_PARTITIONS" --replication-factor 1

  describe_out="$(docker exec playmood-kafka /opt/kafka/bin/kafka-topics.sh \
    --bootstrap-server localhost:9092 "${KAFKA_ADMIN_ARGS[@]}" \
    --describe --topic "$t")"
  current_parts="$(awk -F'PartitionCount:[[:space:]]*' 'NF>1 {split($2,a,"[[:space:]]+"); print a[1]; exit}' <<< "$describe_out")"
  if [[ -n "$current_parts" && "$current_parts" -lt "$KAFKA_PARTITIONS" ]]; then
    log "[$ROLE] Tăng partition cho topic '$t': $current_parts -> $KAFKA_PARTITIONS"
    docker exec playmood-kafka /opt/kafka/bin/kafka-topics.sh \
      --bootstrap-server localhost:9092 "${KAFKA_ADMIN_ARGS[@]}" \
      --alter --topic "$t" --partitions "$KAFKA_PARTITIONS"
  fi
done

log "[$ROLE] Firewall: chỉ cho vm1, vm2 (và nội bộ Docker/VM4 cho advertised listener) vào cổng 9092 ở cả UFW và DOCKER-USER"
ufw allow from "$VM1_IP" to any port 9092 proto tcp
ufw allow from "$VM2_IP" to any port 9092 proto tcp
ufw allow from "$VM4_IP" to any port 9092 proto tcp
ufw allow from 172.16.0.0/12 to any port 9092 proto tcp
ufw route allow from 172.16.0.0/12 to any port 9092 proto tcp
ufw --force enable
setup_docker_firewall "$ROLE" "$VM4_IP" "$COMPOSE_DIR" "9092" "$VM1_IP,$VM2_IP"

log "[$ROLE] XONG. Kiểm tra nhanh:"
echo "  docker ps"
echo "  docker exec playmood-kafka /opt/kafka/bin/kafka-topics.sh --bootstrap-server localhost:9092 ${KAFKA_ADMIN_ARGS[*]} --describe"
