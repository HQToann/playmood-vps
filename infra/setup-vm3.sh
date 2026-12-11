#!/usr/bin/env bash
# setup-vm3.sh - Dựng VM3: PostgreSQL 15 + Redis 7.4 (Docker Compose)
# File Docker/Compose: /opt/playmood/vm3
# Thư mục Data riêng:  /srv/playmood-data/postgres, /srv/playmood-data/redis
# Chạy: sudo ./setup-vm3.sh

set -euo pipefail

DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck disable=SC1091
source "$DIR/common.sh"

ROLE="vm3"
HOST="playmood-vm3"

require_root "setup-vm3.sh"
load_env "$DIR"
require_vars VM1_IP VM2_IP VM3_IP VM4_IP \
  POSTGRES_ADMIN_PASSWORD \
  PLAYMOOD_DB_NAME PLAYMOOD_DB_USER PLAYMOOD_DB_PASSWORD \
  RECSYS_DB_NAME RECSYS_DB_USER RECSYS_DB_PASSWORD \
  REDIS_PASSWORD

if [[ "$POSTGRES_ADMIN_PASSWORD" == "change_me_postgres_admin_pw" ]]; then
  die "POSTGRES_ADMIN_PASSWORD vẫn đang là giá trị mẫu trong .env"
fi
if [[ "$POSTGRES_ADMIN_PASSWORD" == "$PLAYMOOD_DB_PASSWORD" || "$POSTGRES_ADMIN_PASSWORD" == "$RECSYS_DB_PASSWORD" ]]; then
  die "POSTGRES_ADMIN_PASSWORD phải khác PLAYMOOD_DB_PASSWORD và RECSYS_DB_PASSWORD"
fi

common_setup "$ROLE" "$VM3_IP" "$HOST"
apt-get install -y cron rsync logrotate
systemctl enable cron
systemctl start cron
install_docker "$ROLE"

COMPOSE_DIR="/opt/playmood/vm3"
PG_DATA="/srv/playmood-data/postgres"
REDIS_DATA="/srv/playmood-data/redis"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/playmood/postgres}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
BACKUP_REMOTE_TARGET="${BACKUP_REMOTE_TARGET:-}"
BACKUP_SSH_KEY="${BACKUP_SSH_KEY:-/root/.ssh/playmood_backup_ed25519}"
BACKUP_RCLONE_REMOTE="${BACKUP_RCLONE_REMOTE:-}"

log "[$ROLE] Tạo thư mục Docker ($COMPOSE_DIR), data ($PG_DATA, $REDIS_DATA) và backup ($BACKUP_DIR)"
mkdir -p "$COMPOSE_DIR" "$PG_DATA" "$REDIS_DATA" "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

cat > "$COMPOSE_DIR/.env" <<EOF
POSTGRES_ADMIN_PASSWORD=$POSTGRES_ADMIN_PASSWORD
REDIS_PASSWORD=$REDIS_PASSWORD
EOF
chmod 600 "$COMPOSE_DIR/.env"

cat > "$COMPOSE_DIR/backup.env" <<EOF
PG_CONTAINER_NAME=playmood-postgres
PLAYMOOD_DB_NAME=$PLAYMOOD_DB_NAME
RECSYS_DB_NAME=$RECSYS_DB_NAME
BACKUP_DIR=$BACKUP_DIR
BACKUP_RETENTION_DAYS=$BACKUP_RETENTION_DAYS
BACKUP_REMOTE_TARGET=$BACKUP_REMOTE_TARGET
BACKUP_SSH_KEY=$BACKUP_SSH_KEY
BACKUP_RCLONE_REMOTE=$BACKUP_RCLONE_REMOTE
EOF
chmod 600 "$COMPOSE_DIR/backup.env"

install -m 700 "$DIR/backup-postgres.sh" "$COMPOSE_DIR/backup-postgres.sh"
install -m 700 "$DIR/restore-postgres.sh" "$COMPOSE_DIR/restore-postgres.sh"

cat > /etc/cron.d/playmood-pg-backup <<EOF
SHELL=/bin/bash
PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
30 2 * * * root $COMPOSE_DIR/backup-postgres.sh >> /var/log/playmood-pg-backup.log 2>&1
EOF
chmod 644 /etc/cron.d/playmood-pg-backup

cat > /etc/logrotate.d/playmood-pg-backup <<EOF
/var/log/playmood-pg-backup.log {
    weekly
    rotate 8
    compress
    missingok
    notifempty
    create 0640 root root
}
EOF
chmod 644 /etc/logrotate.d/playmood-pg-backup

cat > "$COMPOSE_DIR/pg_hba.conf" <<EOF
# Local Unix socket bên trong container (chỉ user OS postgres dùng peer)
local   all             postgres                                peer
local   all             all                                     scram-sha-256
# Chặn hoàn toàn đăng nhập superuser postgres qua TCP từ bên ngoài
host    all             postgres        0.0.0.0/0               reject
host    all             postgres        ::/0                    reject
# Loopback nội bộ container
host    all             all             127.0.0.1/32            scram-sha-256
host    all             all             ::1/128                 scram-sha-256
# Chỉ cho phép VM1 và VM2 kết nối đúng DB bằng scram-sha-256
host    $PLAYMOOD_DB_NAME  $PLAYMOOD_DB_USER  $VM1_IP/32        scram-sha-256
host    $RECSYS_DB_NAME    $RECSYS_DB_USER    $VM2_IP/32        scram-sha-256
# Từ chối mọi kết nối TCP còn lại
host    all             all             0.0.0.0/0               reject
host    all             all             ::/0                    reject
EOF
chmod 644 "$COMPOSE_DIR/pg_hba.conf"

cat > "$COMPOSE_DIR/docker-compose.yml" <<EOF
services:
  postgres:
    image: postgres:15
    container_name: playmood-postgres
    restart: unless-stopped
    command: ["postgres", "-c", "hba_file=/etc/postgresql/pg_hba.conf"]
    environment:
      POSTGRES_USER: postgres
      POSTGRES_PASSWORD: \${POSTGRES_ADMIN_PASSWORD}
      POSTGRES_INITDB_ARGS: "--auth-host=scram-sha-256 --auth-local=scram-sha-256"
    ports:
      - "5432:5432"
    volumes:
      - /srv/playmood-data/postgres:/var/lib/postgresql/data
      - $COMPOSE_DIR/pg_hba.conf:/etc/postgresql/pg_hba.conf:ro
    healthcheck:
      test: ["CMD-SHELL", "su -s /bin/sh postgres -c 'pg_isready -U postgres'"]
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
  docker exec -u postgres playmood-postgres pg_isready -U postgres >/dev/null 2>&1 && break
  sleep 2
  [[ $i -eq 30 ]] && die "PostgreSQL không lên. Xem: docker logs playmood-postgres"
done

log "[$ROLE] Tạo user + database & đồng bộ mật khẩu admin (idempotent)"
docker exec -i -u postgres playmood-postgres psql -U postgres -v ON_ERROR_STOP=1 \
  -v pg_admin_pw="$POSTGRES_ADMIN_PASSWORD" \
  -v pm_user="$PLAYMOOD_DB_USER" -v pm_pw="$PLAYMOOD_DB_PASSWORD" -v pm_db="$PLAYMOOD_DB_NAME" \
  -v rs_user="$RECSYS_DB_USER"   -v rs_pw="$RECSYS_DB_PASSWORD"   -v rs_db="$RECSYS_DB_NAME" <<'SQL'
ALTER ROLE postgres PASSWORD :'pg_admin_pw';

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
SELECT pg_reload_conf();
SQL

# Cấp quyền tối thiểu (least-privilege): tách schema riêng 'recsys' cho recsys_user và chỉ cho đọc các cột cần thiết
docker exec -i -u postgres playmood-postgres psql -U postgres -d "$PLAYMOOD_DB_NAME" -v ON_ERROR_STOP=1 \
  -v pm_user="$PLAYMOOD_DB_USER" -v rs_user="$RECSYS_DB_USER" <<'SQL'
SELECT format('CREATE SCHEMA IF NOT EXISTS recsys AUTHORIZATION %I', :'rs_user') \gexec
SELECT format('REVOKE CREATE ON SCHEMA public FROM %I', :'rs_user') \gexec
SELECT format('REVOKE ALL PRIVILEGES ON ALL TABLES IN SCHEMA public FROM %I', :'rs_user') \gexec
SELECT format(
  'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public REVOKE SELECT ON TABLES FROM %I',
  :'pm_user', :'rs_user'
) \gexec
SELECT format('GRANT USAGE ON SCHEMA public TO %I', :'rs_user') \gexec
SELECT format('GRANT USAGE, CREATE ON SCHEMA recsys TO %I', :'rs_user') \gexec

SELECT format('ALTER TABLE public.recsys_interactions SET SCHEMA recsys')
  WHERE to_regclass('public.recsys_interactions') IS NOT NULL
    AND to_regclass('recsys.recsys_interactions') IS NULL \gexec
SELECT format('ALTER TABLE recsys.recsys_interactions OWNER TO %I', :'rs_user')
  WHERE to_regclass('recsys.recsys_interactions') IS NOT NULL \gexec

SELECT format('GRANT SELECT (id, title, artist_id, status) ON public.music_song TO %I', :'rs_user')
  WHERE to_regclass('public.music_song') IS NOT NULL \gexec
SELECT format('GRANT SELECT (id, username) ON public.accounts_user TO %I', :'rs_user')
  WHERE to_regclass('public.accounts_user') IS NOT NULL \gexec
SELECT format('GRANT SELECT (user_id, song_id) ON public.music_listen_history TO %I', :'rs_user')
  WHERE to_regclass('public.music_listen_history') IS NOT NULL \gexec
SELECT format('GRANT SELECT (user_id, song_id) ON public.music_like TO %I', :'rs_user')
  WHERE to_regclass('public.music_like') IS NOT NULL \gexec
SELECT format('GRANT SELECT (user_id, song_id, score) ON public.music_rating TO %I', :'rs_user')
  WHERE to_regclass('public.music_rating') IS NOT NULL \gexec
SQL

log "[$ROLE] Lưu ý: Nếu Web chưa chạy migrate lần đầu, hãy chạy lại GRANT SELECT trên music_song/accounts_user (hoặc chạy lại setup-vm3.sh) sau khi Web migrate xong."

log "[$ROLE] Firewall: cho vm1/vm2 vào DB (5432) và Redis (6379) ở cả UFW và DOCKER-USER"
ufw allow from "$VM1_IP" to any port 5432 proto tcp
ufw allow from "$VM2_IP" to any port 5432 proto tcp
ufw allow from "$VM1_IP" to any port 6379 proto tcp
ufw allow from "$VM2_IP" to any port 6379 proto tcp
ufw --force enable
setup_docker_firewall "$ROLE" "$VM3_IP" "$COMPOSE_DIR" "5432,6379" "$VM1_IP,$VM2_IP"

log "[$ROLE] XONG. Kiểm tra nhanh:"
echo "  docker ps"
echo "  docker exec -it playmood-postgres psql -U postgres -c '\\l'"
echo "  docker exec -it playmood-redis redis-cli -a '\$REDIS_PASSWORD' ping"
echo "  $COMPOSE_DIR/backup-postgres.sh   # Chạy thử sao lưu ngay"
