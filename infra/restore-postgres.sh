#!/usr/bin/env bash
# restore-postgres.sh - Kiểm tra và khôi phục bản sao lưu PostgreSQL (.dump) cho diễn tập hoặc phục hồi sự cố
# Ví dụ diễn tập an toàn (vào DB test): sudo ./restore-postgres.sh /var/backups/playmood/postgres/playmood_db_XXXX.dump --replace-target

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ENV_FILE="${BACKUP_ENV_FILE:-$SCRIPT_DIR/backup.env}"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

CONTAINER_NAME="${PG_CONTAINER_NAME:-playmood-postgres}"
PROD_DB_NAME="${PLAYMOOD_DB_NAME:-playmood_db}"
TARGET_DB="playmood_restore_test"
VERIFY_ONLY=false
REPLACE_TARGET=false
ALLOW_PRODUCTION=false
GLOBALS_FILE=""
DUMP_FILE=""

usage() {
  cat <<EOF
Cách dùng:
  $0 <duong_dan_file.dump> [tuy_chon]

Tùy chọn:
  --verify-only              Chỉ kiểm tra SHA-256 và danh sách object (pg_restore -l), không ghi DB
  --target-db <ten_db>       Database đích để khôi phục (mặc định: playmood_restore_test)
  --replace-target           Xóa và tạo lại database đích trước khi restore
  --allow-production         Cho phép restore trực tiếp lên '$PROD_DB_NAME' (chỉ dùng khi xử lý sự cố thật)
  --globals <globals.sql.gz> Nạp thêm file globals roles trước khi restore DB
  -h, --help                 Hiện hướng dẫn
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --verify-only) VERIFY_ONLY=true; shift ;;
    --target-db) TARGET_DB="${2:-}"; shift 2 ;;
    --replace-target) REPLACE_TARGET=true; shift ;;
    --allow-production) ALLOW_PRODUCTION=true; shift ;;
    --globals) GLOBALS_FILE="${2:-}"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    -*) echo "[ERROR] Tùy chọn không hợp lệ: $1" >&2; usage; exit 1 ;;
    *)
      [[ -z "$DUMP_FILE" ]] || { echo "[ERROR] Chỉ truyền 1 file dump." >&2; exit 1; }
      DUMP_FILE="$1"
      shift
      ;;
  esac
done

[[ -n "$DUMP_FILE" ]] || { usage; exit 1; }
[[ -f "$DUMP_FILE" ]] || { echo "[ERROR] Không tìm thấy file dump: $DUMP_FILE" >&2; exit 1; }
[[ "$TARGET_DB" =~ ^[a-zA-Z_][a-zA-Z0-9_]*$ ]] || { echo "[ERROR] Tên TARGET_DB không hợp lệ: '$TARGET_DB'" >&2; exit 1; }

if [[ "$(docker inspect -f '{{.State.Running}}' "$CONTAINER_NAME" 2>/dev/null || echo false)" != "true" ]]; then
  echo "[ERROR] Container '$CONTAINER_NAME' không chạy." >&2
  exit 1
fi

if [[ -f "${DUMP_FILE}.sha256" ]]; then
  echo "==> Kiểm tra checksum ${DUMP_FILE}.sha256"
  sha256sum -c "${DUMP_FILE}.sha256"
fi

echo "==> Kiểm tra cấu trúc dump (pg_restore -l)"
docker exec -i -u postgres "$CONTAINER_NAME" pg_restore -l < "$DUMP_FILE" >/dev/null
echo "[OK] File dump đọc hợp lệ."

if [[ "$VERIFY_ONLY" == "true" ]]; then
  exit 0
fi

if [[ "$TARGET_DB" == "$PROD_DB_NAME" && "$ALLOW_PRODUCTION" != "true" ]]; then
  echo "[ERROR] Từ chối ghi đè lên database production '$PROD_DB_NAME' khi chưa truyền --allow-production." >&2
  echo "        Để diễn tập an toàn, hãy bỏ --target-db (dùng mặc định 'playmood_restore_test')." >&2
  exit 1
fi

if [[ -n "$GLOBALS_FILE" ]]; then
  [[ -f "$GLOBALS_FILE" ]] || { echo "[ERROR] Không tìm thấy globals file: $GLOBALS_FILE" >&2; exit 1; }
  echo "==> Kiểm tra và nạp globals từ $GLOBALS_FILE"
  gzip -t "$GLOBALS_FILE"
  gzip -dc "$GLOBALS_FILE" | docker exec -i -u postgres "$CONTAINER_NAME" psql -U postgres -v ON_ERROR_STOP=0
fi

if [[ "$REPLACE_TARGET" == "true" ]]; then
  echo "==> Tạo lại database '$TARGET_DB'"
  docker exec -u postgres "$CONTAINER_NAME" psql -U postgres -v ON_ERROR_STOP=1 \
    -v target_db="$TARGET_DB" <<'SQL'
SELECT pg_terminate_backend(pid)
  FROM pg_stat_activity
 WHERE datname = :'target_db' AND pid <> pg_backend_pid();
SELECT format('DROP DATABASE IF EXISTS %I', :'target_db') \gexec
SELECT format('CREATE DATABASE %I', :'target_db') \gexec
SQL
else
  docker exec -u postgres "$CONTAINER_NAME" psql -U postgres -v ON_ERROR_STOP=1 \
    -v target_db="$TARGET_DB" <<'SQL'
SELECT format('CREATE DATABASE %I', :'target_db')
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = :'target_db') \gexec
SQL
fi

echo "==> Đang khôi phục '$DUMP_FILE' vào database '$TARGET_DB'..."
docker exec -i -u postgres "$CONTAINER_NAME" \
  pg_restore -U postgres -d "$TARGET_DB" --no-owner --exit-on-error < "$DUMP_FILE"

echo "==> Kiểm tra nhanh số dòng các bảng chính trong '$TARGET_DB':"
docker exec -u postgres "$CONTAINER_NAME" psql -U postgres -d "$TARGET_DB" -c "
SELECT table_name,
       (xpath('/row/cnt/text()', query_to_xml(format('SELECT count(*) AS cnt FROM %I.%I', table_schema, table_name), false, true, '')))[1]::text::int AS row_count
  FROM information_schema.tables
 WHERE table_schema = 'public'
   AND table_name IN ('accounts_user', 'music_song', 'notifications_notification', 'chat_message')
 ORDER BY table_name;
"

echo "[OK] Khôi phục và kiểm tra '$TARGET_DB' thành công."
