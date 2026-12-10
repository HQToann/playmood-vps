#!/bin/sh
# services/web/entrypoint.sh - Chờ PostgreSQL sẵn sàng, chạy migration đồng bộ với advisory lock và khởi động server
set -e

echo "==> [PlayMood] Kiểm tra kết nối tới Database ($DB_HOST:$DB_PORT)..."
python << 'EOF'
import os
import socket
import time

host = os.environ.get('DB_HOST', '127.0.0.1')
port = int(os.environ.get('DB_PORT', 5432))

# Chờ tối đa 30s để DB sẵn sàng
for i in range(30):
    try:
        with socket.create_connection((host, port), timeout=2):
            print(f"===> [PlayMood Web] Kết nối Database ({host}:{port}) thành công !")
            break
    except (socket.error, ConnectionRefusedError):
        print(f"===> [PlayMood Web] Đang chờ Database ({host}:{port}) ... ({i+1}/30)")
        time.sleep(1)
else:
    print("===> [PlayMood Web] LỖI: Hết thời gian chờ Database!")
    exit(1)
EOF

echo "===> [PlayMood Web] Chạy Database Migrations (có khóa đồng bộ)..."
python << 'EOF'
import os
import subprocess
import sys

db_name = os.environ.get('DB_NAME')
if db_name:
    import psycopg2
    conn = psycopg2.connect(
        dbname=db_name,
        user=os.environ.get('DB_USER'),
        password=os.environ.get('DB_PASSWORD'),
        host=os.environ.get('DB_HOST'),
        port=os.environ.get('DB_PORT', '5432'),
    )
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            # Advisory lock tránh 2 Pod chạy migrate cùng lúc khi scale replicas > 1
            cur.execute("SELECT pg_advisory_lock(74202601);")
            subprocess.check_call([sys.executable, "manage.py", "migrate", "--noinput"])
    finally:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_unlock(74202601);")
        conn.close()
else:
    subprocess.check_call([sys.executable, "manage.py", "migrate", "--noinput"])
EOF

echo "===> [PlayMood Web] Khởi chạy Gunicorn WSGI..."
exec gunicorn music_platform.wsgi:application \
    --bind 0.0.0.0:${PORT:-8000} \
    --workers ${GUNICORN_WORKERS:-2} \
    --threads 2 \
    --timeout 120 \
    --access-logfile - \
    --error-logfile -
