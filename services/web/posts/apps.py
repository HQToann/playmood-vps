# posts/apps.py - Khai báo cấu hình ứng dụng Django cho app posts
from django.apps import AppConfig

class PostsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'posts'
