# accounts/apps.py - Khai báo cấu hình ứng dụng Django cho app accounts
"""accounts/apps.py"""
from django.apps import AppConfig


class AccountsConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name  = 'accounts'
    label = 'accounts'
    verbose_name = 'Quản lý tài khoản'

    def ready(self):
        import accounts.signals  # noqa: F401