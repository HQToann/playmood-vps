# services/recommender/Dockerfile - Multi-stage Docker image cho dịch vụ gợi ý bài hát (bỏ gcc khỏi runtime, Python 3.11)
FROM python:3.11-slim AS builder

RUN apt-get update && apt-get install -y --no-install-recommends \
    gcc \
    libpq-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build
COPY requirements.txt .
RUN pip install --no-cache-dir --prefix=/install -r requirements.txt

FROM python:3.11-slim

RUN apt-get update && apt-get install -y --no-install-recommends \
    libpq5 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY --from=builder /install /usr/local
COPY . .

RUN useradd -r -u 1001 appuser && chown -R appuser /app
USER appuser

HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
    CMD python -c "import os, sys, time; p = os.getenv('RECSYS_HEALTH_FILE', '/tmp/recommender_healthy'); sys.exit(0 if os.path.exists(p) and (time.time() - os.path.getmtime(p)) < 120 else 1)"

ENTRYPOINT ["sh", "entrypoint.sh"]
