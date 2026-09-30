from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase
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

        self.assertTrue(admin.is_staff)
        self.assertTrue(admin.is_superuser)

    def test_str_is_the_username(self):
        self.assertEqual(str(User(username='maryam')), 'maryam')


class AdminSiteTests(TestCase):
    def test_admin_requires_login(self):
        response = self.client.get(reverse('admin:index'))

        self.assertRedirects(response, f'{reverse("admin:login")}?next={reverse("admin:index")}')

    def test_superuser_sees_users_in_the_admin(self):
        admin = User.objects.create_superuser(username='admin', password='a-strong-passphrase')
        self.client.force_login(admin)

        response = self.client.get(reverse('admin:accounts_user_changelist'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'admin')
