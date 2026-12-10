# artists/apps.py - Khai báo cấu hình ứng dụng Django cho app artists
from django.apps import AppConfig


class ArtistsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'artists'
    label = 'artists'
    verbose_name = 'Nghệ sĩ'
