# music_platform/settings/prod.py - Cấu hình Django production (HTTPS cookie flags, HSTS và reverse-proxy headers)
from .base import *

DEBUG = config('DEBUG', default=False, cast=bool)
RATELIMIT_ENABLE = config('RATELIMIT_ENABLE', default=True, cast=bool)

# Bật các cờ HTTPS (Secure cookies + HSTS) theo mặc định ở production;
# đặt HTTPS_ENABLED=False khi kiểm thử nội bộ qua HTTP thuần (vd: k6 LAN)
HTTPS_ENABLED = config('HTTPS_ENABLED', default=True, cast=bool)

# Tin tưởng header X-Forwarded-Proto/Host từ Cloudflare / Traefik Ingress
SECURE_PROXY_SSL_HEADER = ('HTTP_X_FORWARDED_PROTO', 'https')
USE_X_FORWARDED_HOST = config('USE_X_FORWARDED_HOST', default=True, cast=bool)
SECURE_CONTENT_TYPE_NOSNIFF = True
SECURE_REFERRER_POLICY = config('SECURE_REFERRER_POLICY', default='strict-origin-when-cross-origin')

if HTTPS_ENABLED:
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_SECONDS = config('SECURE_HSTS_SECONDS', default=31536000, cast=int)
    SECURE_HSTS_INCLUDE_SUBDOMAINS = config('SECURE_HSTS_INCLUDE_SUBDOMAINS', default=True, cast=bool)
    SECURE_HSTS_PRELOAD = config('SECURE_HSTS_PRELOAD', default=False, cast=bool)
    SECURE_SSL_REDIRECT = config('SECURE_SSL_REDIRECT', default=False, cast=bool)
    # Miễn chuyển hướng HTTPS cho /health/ để kubelet probe nội bộ HTTP luôn nhận 200
    SECURE_REDIRECT_EXEMPT = [r'^health/$']
else:
    SESSION_COOKIE_SECURE = False
    CSRF_COOKIE_SECURE = False
    SECURE_HSTS_SECONDS = 0
    SECURE_SSL_REDIRECT = False
