# accounts/signals.py - Thu hồi toàn bộ phiên đăng nhập khi tài khoản bị khóa (is_active=False)

import logging
from django.db.models.signals import post_save
from django.dispatch import receiver

from accounts.models import User

logger = logging.getLogger(__name__)


@receiver(post_save, sender=User)
def revoke_sessions_on_user_deactivate(sender, instance: User, **kwargs):
    """Thu hồi toàn bộ phiên DB ngay khi tài khoản bị khóa (is_active=False)."""
    if instance.is_active:
        return
    from accounts.services import revoke_user_sessions
    revoked = revoke_user_sessions(instance.id)
    if revoked:
        logger.info('Revoked %d session(s) for deactivated user %s', revoked, instance.username)
