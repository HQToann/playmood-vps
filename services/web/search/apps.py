# search/apps.py - Khai báo cấu hình ứng dụng Django cho app search
from django.apps import AppConfig


class SearchConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'search'
    label = 'search'
    verbose_name = 'Tìm kiếm'
