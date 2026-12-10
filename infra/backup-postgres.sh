#!/usr/bin/env bash
# backup-postgres.sh - Sao lưu PostgreSQL hằng ngày bằng pg_dump nén (.dump), xoay vòng và đồng bộ ra ngoài VM3
# Chạy thủ công hoặc qua cron: sudo /opt/playmood/vm3/backup-postgres.sh

set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${BACKUP_ENV_FILE:-$SCRIPT_DIR/backup.env}"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
elif [[ -f "$SCRIPT_DIR/.env" ]]; then
  set -a
  # shellcheck disable=SC1091
  source "$SCRIPT_DIR/.env"
  set +a
fi

CONTAINER_NAME="${PG_CONTAINER_NAME:-playmood-postgres}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/playmood/postgres}"
BACKUP_RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
PLAYMOOD_DB_NAME="${PLAYMOOD_DB_NAME:-playmood_db}"
RECSYS_DB_NAME="${RECSYS_DB_NAME:-playmood_db}"
BACKUP_REMOTE_TARGET="${BACKUP_REMOTE_TARGET:-}"
BACKUP_SSH_KEY="${BACKUP_SSH_KEY:-/root/.ssh/playmood_backup_ed25519}"
BACKUP_RCLONE_REMOTE="${BACKUP_RCLONE_REMOTE:-}"

TIMESTAMP="$(date -u +%Y%m%dT%H%M%SZ)"
LOCK_FILE="/var/lock/playmood-pg-backup.lock"

log()  { echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] [INFO] $*"; }
warn() { echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] [WARN] $*" >&2; }
die()  { echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] [ERROR] $*" >&2; exit 1; }

if ! [[ "$BACKUP_RETENTION_DAYS" =~ ^[0-9]+$ ]] || [[ "$BACKUP_RETENTION_DAYS" -lt 1 ]]; then
  die "BACKUP_RETENTION_DAYS phải là số nguyên dương (hiện tại: '$BACKUP_RETENTION_DAYS')"
fi

mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

# Chống chạy chồng chéo giữa các lần cron
if command -v flock >/dev/null 2>&1; then
  mkdir -p "$(dirname "$LOCK_FILE")"
  exec 9>"$LOCK_FILE"
  flock -n 9 || die "Tiến trình backup PostgreSQL khác đang chạy ($LOCK_FILE)"
fi

if [[ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER_NAME" 2>/dev/null || echo false)" != "true" ]]; then
  die "Container '$CONTAINER_NAME' không ở trạng thái Running."
fi

# 1. Sao lưu roles & globals trước
GLOBALS_TMP="$BACKUP_DIR/.globals_${TIMESTAMP}.sql.gz.tmp"
GLOBALS_FINAL="$BACKUP_DIR/globals_${TIMESTAMP}.sql.gz"
trap 'rm -f "$GLOBALS_TMP" "$BACKUP_DIR"/.*.dump.tmp' EXIT

log "Bắt đầu dump PostgreSQL globals..."
docker exec -u postgres "$CONTAINER_NAME" pg_dumpall -U postgres --globals-only | gzip -c > "$GLOBALS_TMP"
gzip -t "$GLOBALS_TMP" || die "File globals gzip bị hỏng: $GLOBALS_TMP"
mv "$GLOBALS_TMP" "$GLOBALS_FINAL"
chmod 600 "$GLOBALS_FINAL"
sha256sum "$GLOBALS_FINAL" > "${GLOBALS_FINAL}.sha256"
chmod 600 "${GLOBALS_FINAL}.sha256"

# 2. Lọc danh sách DB duy nhất và chạy pg_dump định dạng custom nén
declare -A SEEN_DBS=()
DATABASES=()
for db in "$PLAYMOOD_DB_NAME" "$RECSYS_DB_NAME"; do
  [[ -n "$db" ]] || continue
  if [[ -z "${SEEN_DBS[$db]:-}" ]]; then
    SEEN_DBS["$db"]=1
    DATABASES+=("$db")
  fi
done
[[ ${#DATABASES[@]} -gt 0 ]] || die "Không có tên database nào để sao lưu."

for db in "${DATABASES[@]}"; do
  DB_TMP="$BACKUP_DIR/.${db}_${TIMESTAMP}.dump.tmp"
  DB_FINAL="$BACKUP_DIR/${db}_${TIMESTAMP}.dump"

  log "Đang sao lưu database '$db' -> $DB_FINAL"
  docker exec -u postgres "$CONTAINER_NAME" pg_dump -U postgres -Fc -Z 6 "$db" > "$DB_TMP"
  [[ -s "$DB_TMP" ]] || die "File dump rỗng cho database '$db'"

  # Kiểm tra TOC của dump ngay trong container postgres để bảo đảm khôi phục được
  docker exec -i -u postgres "$CONTAINER_NAME" pg_restore -l < "$DB_TMP" >/dev/null \
    || die "Kiểm tra pg_restore -l thất bại cho '$DB_TMP'"

  mv "$DB_TMP" "$DB_FINAL"
  chmod 600 "$DB_FINAL"
  sha256sum "$DB_FINAL" > "${DB_FINAL}.sha256"
  chmod 600 "${DB_FINAL}.sha256"
  log "Sao lưu thành công '$db' ($(du -h "$DB_FINAL" | awk '{print $1}'))"
done

# 3. Xoay vòng bản sao lưu cũ hơn BACKUP_RETENTION_DAYS ngày (chỉ sau khi dump mới thành công)
log "Xoay vòng các bản sao lưu cũ hơn ${BACKUP_RETENTION_DAYS} ngày tại $BACKUP_DIR..."
find "$BACKUP_DIR" -maxdepth 1 -type f \
  \( -name '*.dump' -o -name '*.dump.sha256' -o -name 'globals_*.sql.gz' -o -name 'globals_*.sql.gz.sha256' \) \
  -mtime +"$BACKUP_RETENTION_DAYS" -delete

# 4. Đồng bộ ra ngoài VM3 (off-site)
if [[ -n "$BACKUP_REMOTE_TARGET" ]]; then
  command -v rsync >/dev/null 2>&1 || die "Cần cài rsync để đồng bộ BACKUP_REMOTE_TARGET"
  [[ -f "$BACKUP_SSH_KEY" ]] || die "Thiếu SSH private key để sync ngoài VM3: $BACKUP_SSH_KEY"
  log "Đang đồng bộ bản sao lưu ra ngoài VM3 -> $BACKUP_REMOTE_TARGET"
  rsync -az --delete-after \
    -e "ssh -i $BACKUP_SSH_KEY -o BatchMode=yes -o ConnectTimeout=15 -o StrictHostKeyChecking=accept-new" \
    "$BACKUP_DIR/" "$BACKUP_REMOTE_TARGET/"
  log "Đồng bộ off-site qua rsync hoàn tất."
elif [[ -n "$BACKUP_RCLONE_REMOTE" ]]; then
  command -v rclone >/dev/null 2>&1 || die "Cần cài rclone để đồng bộ BACKUP_RCLONE_REMOTE"
  log "Đang đồng bộ bản sao lưu ra ngoài VM3 qua rclone -> $BACKUP_RCLONE_REMOTE"
  rclone sync "$BACKUP_DIR" "$BACKUP_RCLONE_REMOTE" --transfers 2 --checkers 4
  log "Đồng bộ off-site qua rclone hoàn tất."
else
  warn "Chưa cấu hình BACKUP_REMOTE_TARGET hoặc BACKUP_RCLONE_REMOTE — bản sao lưu mới chỉ nằm cục bộ trên VM3!"
fi

log "Hoàn tất quy trình sao lưu PostgreSQL ($TIMESTAMP)."
