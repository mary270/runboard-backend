from django.conf import settings
from django.contrib.auth.models import Group
from django.db.models.signals import post_save
from django.dispatch import receiver

from .roles import ADMIN, DEFAULT_ROLE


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
