#!/usr/bin/env bash
# =============================================================
# setup-vm3.sh - Dựng VM3: PostgreSQL 15 + Redis 7.4 (Docker Compose)
# File Docker/Compose: /opt/playmood/vm3
# Thư mục Data riêng:  /srv/playmood-data/postgres, /srv/playmood-data/redis
# Chạy: sudo ./setup-vm3.sh
# =============================================================
set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$DIR/common.sh"

ROLE="vm3"
HOST="playmood-vm3"

require_root "setup-vm3.sh"
load_env "$DIR"
require_vars VM1_IP VM2_IP VM3_IP VM4_IP \
  PLAYMOOD_DB_NAME PLAYMOOD_DB_USER PLAYMOOD_DB_PASSWORD \
  RECSYS_DB_NAME RECSYS_DB_USER RECSYS_DB_PASSWORD \
  REDIS_PASSWORD

common_setup "$ROLE" "$VM3_IP" "$HOST"
install_docker "$ROLE"

COMPOSE_DIR="/opt/playmood/vm3"
PG_DATA="/srv/playmood-data/postgres"
REDIS_DATA="/srv/playmood-data/redis"

log "[$ROLE] Tạo thư mục Docker ($COMPOSE_DIR) và thư mục data riêng ($PG_DATA, $REDIS_DATA)"
mkdir -p "$COMPOSE_DIR" "$PG_DATA" "$REDIS_DATA"

cat > "$COMPOSE_DIR/.env" <<EOF
POSTGRES_ADMIN_PASSWORD=${POSTGRES_ADMIN_PASSWORD:-$PLAYMOOD_DB_PASSWORD}
REDIS_PASSWORD=$REDIS_PASSWORD
EOF
chmod 600 "$COMPOSE_DIR/.env"

cat > "$COMPOSE_DIR/docker-compose.yml" <<EOF
services:
  postgres:
    image: postgres:15
    container_name: playmood-postgres
    restart: unless-stopped
    environment:
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: \${POSTGRES_ADMIN_PASSWORD}
      POSTGRES_INITDB_ARGS: "--auth-host=scram-sha-256 --auth-local=scram-sha-256"
    ports:
      - "5432:5432"
    volumes:
      - /srv/playmood-data/postgres:/var/lib/postgresql/data
    healthcheck:
      test: ["CMD-SHELL", "pg_isready -U postgres"]
      interval: 5s
      timeout: 5s
      retries: 10

  redis:
    image: redis:7.4-alpine
    container_name: playmood-redis
    restart: unless-stopped
    command: >
      redis-server
      --requirepass \${REDIS_PASSWORD}
      --maxmemory 512mb
      --maxmemory-policy volatile-lru
      --appendonly yes
    ports:
      - "6379:6379"
    volumes:
      - /srv/playmood-data/redis:/data
    healthcheck:
      test: ["CMD", "redis-cli", "-a", "\${REDIS_PASSWORD}", "ping"]
      interval: 5s
      timeout: 5s
      retries: 10
EOF

log "[$ROLE] Khởi động PostgreSQL 15 + Redis 7.4 bằng Docker Compose"
docker compose -f "$COMPOSE_DIR/docker-compose.yml" --env-file "$COMPOSE_DIR/.env" up -d

log "[$ROLE] Đợi PostgreSQL sẵn sàng"
for i in $(seq 1 30); do
  docker exec playmood-postgres pg_isready -U postgres >/dev/null 2>&1 && break
  sleep 2
  [[ $i -eq 30 ]] && die "PostgreSQL không lên. Xem: docker logs playmood-postgres"
done

log "[$ROLE] Tạo user + database (idempotent)"
docker exec -i playmood-postgres psql -U postgres -v ON_ERROR_STOP=1 \
  -v pm_user="$PLAYMOOD_DB_USER" -v pm_pw="$PLAYMOOD_DB_PASSWORD" -v pm_db="$PLAYMOOD_DB_NAME" \
  -v rs_user="$RECSYS_DB_USER"   -v rs_pw="$RECSYS_DB_PASSWORD"   -v rs_db="$RECSYS_DB_NAME" <<'SQL'
SELECT format('CREATE ROLE %I LOGIN', :'pm_user')
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'pm_user') \gexec
SELECT format('CREATE ROLE %I LOGIN', :'rs_user')
  WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'rs_user') \gexec

ALTER ROLE :"pm_user" PASSWORD :'pm_pw';
ALTER ROLE :"rs_user" PASSWORD :'rs_pw';

SELECT format('CREATE DATABASE %I OWNER %I', :'pm_db', :'pm_user')
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'pm_db') \gexec
SELECT format('CREATE DATABASE %I OWNER %I', :'rs_db', :'rs_user')
  WHERE :'rs_db' <> :'pm_db'
    AND NOT EXISTS (SELECT FROM pg_database WHERE datname = :'rs_db') \gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'pm_db', :'rs_user') \gexec
SQL

# Cấp quyền cho recsys_user đọc bảng music_song/accounts_user trong playmood_db và tự tạo bảng recsys_interactions
docker exec -i playmood-postgres psql -U postgres -d "$PLAYMOOD_DB_NAME" -v ON_ERROR_STOP=1 \
  -v pm_user="$PLAYMOOD_DB_USER" -v rs_user="$RECSYS_DB_USER" <<'SQL'
SELECT format('GRANT USAGE, CREATE ON SCHEMA public TO %I', :'rs_user') \gexec
SELECT format('GRANT SELECT ON ALL TABLES IN SCHEMA public TO %I', :'rs_user') \gexec
SELECT format(
  'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT ON TABLES TO %I',
  :'pm_user', :'rs_user'
) \gexec
SQL

log "[$ROLE] Firewall: cho vm1/vm2 vào DB (5432) và Redis (6379)"
ufw allow from "$VM1_IP" to any port 5432 proto tcp
ufw allow from "$VM2_IP" to any port 5432 proto tcp
ufw allow from "$VM1_IP" to any port 6379 proto tcp
ufw allow from "$VM2_IP" to any port 6379 proto tcp
ufw --force enable

log "[$ROLE] XONG. Kiểm tra nhanh:"
echo "  docker ps"
echo "  docker exec -it playmood-postgres psql -U postgres -c '\\l'"
echo "  docker exec -it playmood-redis redis-cli -a '\$REDIS_PASSWORD' ping"
