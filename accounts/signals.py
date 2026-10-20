import logging

from django.conf import settings
from django.contrib.auth.models import Group
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.db.models.signals import post_save
from django.dispatch import receiver

from config.ratelimit import client_ip, count_failed_login

from .roles import ADMIN, DEFAULT_ROLE

logger = logging.getLogger(__name__)


def _address(request):
    return client_ip(request) if request is not None else None


@receiver(user_logged_in, dispatch_uid='log_login')
def log_login(sender, request, user, **kwargs):
    logger.info('%s logged in from %s.', user.username, _address(request))


@receiver(user_login_failed, dispatch_uid='log_failed_login')
def log_failed_login(sender, credentials, request=None, **kwargs):
    # Django has already removed the password from credentials. Only the username is left.
    logger.warning('Failed login for %r from %s.', credentials.get('username'), _address(request))
    if request is not None:
        count_failed_login(request)


@receiver(post_save, sender=settings.AUTH_USER_MODEL, dispatch_uid='give_new_user_a_role')
def give_new_user_a_role(sender, instance, created, raw=False, **kwargs):
    """Every new user starts with a role: sign-up, createsuperuser, and the admin alike.

    raw is True while loading fixtures, which should keep their own groups.
    """
    if not created or raw:
        return
    group = Group.objects.filter(name=ADMIN if instance.is_superuser else DEFAULT_ROLE).first()
    # The groups exist once `migrate` has run. In the middle of migrating they may not.
    if group is not None:
        instance.groups.add(group)
