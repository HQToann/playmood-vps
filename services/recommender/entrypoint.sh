#!/bin/sh
# services/recommender/entrypoint.sh - Script khởi chạy Kafka Consumer Worker cho dịch vụ recommender
set -e

echo "==> [PlayMood Recommender] Khởi động Kafka Consumer Worker..."

exec python -m recommender.main
