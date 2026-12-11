# services/web/Dockerfile - Multi-stage Docker image cho ứng dụng Django web (bỏ gcc khỏi runtime, non-root user, cổng 8000)
# 1. Stage Builder: biên dịch dependencies vào /install
FROM python:3.11-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --upgrade pip && \
    pip install --no-cache-dir --prefix=/install -r requirements.txt

# 2. Stage Runtime: image gọn, không chứa trình biên dịch gcc
FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8000

# Chỉ cài thư viện runtime cần thiết (libpq5 cho psycopg2, curl cho health check)
RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    curl \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY --from=builder /install /usr/local
COPY . .

# Chạy collectstatic lúc build với Dummy Environment Variables
RUN DJANGO_SETTINGS_MODULE="music_platform.settings.prod" \
    SECRET_KEY="build-time-dummy-secret-key-not-for-production" \
    DEBUG="False" \
    ALLOWED_HOSTS="*" \
    CSRF_TRUSTED_ORIGINS="http://localhost" \
    FRONTEND_URL="http://localhost:3000" \
    CORS_ALLOWED_ORIGINS="http://localhost:3000" \
    KAFKA_ENABLED="False" \
    KAFKA_BOOTSTRAP_SERVERS="localhost:9092" \
    CLOUDINARY_PREFIX="playmood" \
    SESSION_COOKIE_AGE="86400" \
    RESEND_API_KEY="dummy-resend-key" \
    DEFAULT_FROM_EMAIL="noreply@playmood.local" \
    RATELIMIT_ENABLE="False" \
    python manage.py collectstatic --noinput

# Tạo Non-Root User (appuser) để đảm bảo an toàn bảo mật trên Kubernetes
RUN addgroup --system --gid 1001 appgroup && \
    adduser --system --uid 1001 --ingroup appgroup --no-create-home appuser && \
    chown -R appuser:appgroup /app && \
    chmod +x /app/entrypoint.sh

USER appuser

EXPOSE 8000

ENTRYPOINT [ "/app/entrypoint.sh" ]
