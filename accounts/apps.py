from django.apps import AppConfig
from django.db.models.signals import post_migrate


class AccountsConfig(AppConfig):
    name = 'accounts'

    def ready(self):
        from . import signals  # noqa: F401
        from .roles import setup_roles

        # After every migrate (and every test database), make the role groups match
        # accounts/roles.py. sender=self runs it once, not once per app.
        post_migrate.connect(setup_roles, sender=self, dispatch_uid='setup_roles')
