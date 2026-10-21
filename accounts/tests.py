import os
import subprocess
import sys

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from .models import User


class CustomUserModelTests(TestCase):
    def test_project_uses_the_custom_user_model(self):
        self.assertEqual(settings.AUTH_USER_MODEL, 'accounts.User')
        self.assertIs(get_user_model(), User)

    def test_create_user_hashes_the_password(self):
        user = User.objects.create_user(username='maryam', password='a-strong-passphrase')

        self.assertNotEqual(user.password, 'a-strong-passphrase')
        self.assertTrue(user.check_password('a-strong-passphrase'))
        self.assertFalse(user.is_staff)
        self.assertFalse(user.is_superuser)

    def test_create_superuser_can_access_the_admin(self):
        admin = User.objects.create_superuser(username='admin', password='a-strong-passphrase')
        self.client.force_login(admin)

        response = self.client.get(reverse('admin:index'))

        self.assertTrue(admin.is_staff)
        self.assertTrue(admin.is_superuser)
        self.assertEqual(response.status_code, 200)


class AdminSiteTests(TestCase):
    def test_admin_requires_login(self):
        response = self.client.get(reverse('admin:index'))

        self.assertRedirects(response, f'{reverse("admin:login")}?next={reverse("admin:index")}')

    def test_superuser_sees_users_in_the_admin(self):
        admin = User.objects.create_superuser(username='admin', password='a-strong-passphrase')
        self.client.force_login(admin)

        # A name that only appears if the list really shows the users. "admin" would not
        # do: it is in every admin page's title, links, and stylesheet paths.
        User.objects.create_user(username='listed-user', password='a-strong-passphrase')

        response = self.client.get(reverse('admin:accounts_user_changelist'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'listed-user')


def dotenv_setting_names():
    """The DJANGO_ settings a developer's .env can hold, from .env.example."""
    example = settings.BASE_DIR / '.env.example'
    names = []
    for line in example.read_text(encoding='utf-8').splitlines():
        name = line.lstrip('# ').split('=', 1)[0].strip()
        if '=' in line and name.startswith('DJANGO_'):
            names.append(name)
    return names


class SecretKeySettingsTests(SimpleTestCase):
    """Start Django in a separate process, with the settings a server would have."""

    def check(self, **env):
        environment = {
            key: value for key, value in os.environ.items() if not key.startswith('DJANGO_')
        }
        # settings.py calls load_dotenv(), which would refill the DJANGO_ settings from the
        # developer's own .env. It never overrides a variable that is already set, even to
        # an empty string, so every DJANGO_ setting .env.example lists is set to '' here,
        # unless the test gives its own value.
        for name in dotenv_setting_names():
            environment[name] = ''
        environment.update(env)
        return subprocess.run(
            [sys.executable, 'manage.py', 'check'],
            cwd=settings.BASE_DIR,
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_without_debug_it_refuses_to_start_without_a_secret_key(self):
        result = self.check(DJANGO_DEBUG='false')

        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Set DJANGO_SECRET_KEY when DJANGO_DEBUG is false', result.stderr)

    def test_without_debug_it_starts_with_a_secret_key(self):
        result = self.check(DJANGO_DEBUG='false', DJANGO_SECRET_KEY='a-test-only-key-' + 'x' * 40)

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_debug_is_off_when_nothing_is_set(self):
        result = self.check()

        # No DJANGO_DEBUG and no key: debug stays off, so the app refuses to start.
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Set DJANGO_SECRET_KEY when DJANGO_DEBUG is false', result.stderr)

    def test_a_developers_env_file_cannot_leak_into_these_checks(self):
        self.assertIn('DJANGO_SECRET_KEY', dotenv_setting_names())
        self.assertIn('DJANGO_DEBUG', dotenv_setting_names())

    def test_in_development_the_fallback_key_is_allowed(self):
        result = self.check(DJANGO_DEBUG='true')

        self.assertEqual(result.returncode, 0, result.stderr)
