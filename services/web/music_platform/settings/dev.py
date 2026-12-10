# music_platform/settings/dev.py - Cấu hình Django cho môi trường phát triển cục bộ (DEBUG=True)
from .base import *


# Chế độ debug khi chạy local
DEBUG = True

# Cho phép mọi host
ALLOWED_HOSTS = ['*']

# Cookie không bắt buộc HTTPS ở local
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False

# Local dev/test luôn dùng StaticFilesStorage thường (không đòi collectstatic manifest)
STORAGES = {
    **STORAGES,
    'staticfiles': {
        'BACKEND': 'django.contrib.staticfiles.storage.StaticFilesStorage',
    },
}
