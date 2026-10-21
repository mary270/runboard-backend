import os
import subprocess
import sys

from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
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


PASSWORD = 'a-strong-passphrase-42'


class LoginViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password=PASSWORD)
        self.url = reverse('accounts:login')

    def test_the_login_page_is_shown(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/login.html')
        self.assertContains(response, 'csrfmiddlewaretoken')
        self.assertContains(response, 'Sign up')

    def test_a_valid_login_signs_the_user_in_and_goes_home_with_a_message(self):
        response = self.client.post(
            self.url, {'username': 'maryam', 'password': PASSWORD}, follow=True
        )

        self.assertRedirects(response, reverse('tracker:home'))
        self.assertEqual(self.client.session[SESSION_KEY], str(self.user.pk))
        self.assertEqual(
            [str(message) for message in response.context['messages']], ['Welcome back, maryam.']
        )

    def test_a_wrong_password_shows_an_error_and_does_not_sign_in(self):
        response = self.client.post(
            self.url, {'username': 'maryam', 'password': 'not-the-password'}
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Please enter a correct username and password')
        self.assertNotIn(SESSION_KEY, self.client.session)

    def test_an_unknown_user_gets_the_same_error(self):
        response = self.client.post(self.url, {'username': 'nobody', 'password': PASSWORD})

        self.assertContains(response, 'Please enter a correct username and password')

    def test_the_next_address_survives_the_form(self):
        response = self.client.get(self.url, {'next': '/runs/'})

        self.assertContains(response, 'name="next" value="/runs/"')

    def test_a_valid_login_goes_to_the_next_address(self):
        data = {'username': 'maryam', 'password': PASSWORD, 'next': '/runs/'}

        response = self.client.post(self.url, data)

        self.assertRedirects(response, '/runs/', fetch_redirect_response=False)

    def test_an_address_on_another_site_is_not_followed(self):
        data = {'username': 'maryam', 'password': PASSWORD, 'next': 'https://evil.example/steal/'}

        response = self.client.post(self.url, data)

        self.assertRedirects(response, reverse('tracker:home'), fetch_redirect_response=False)

    def test_a_protected_page_sends_you_here_and_back(self):
        response = self.client.get('/runs/')
        self.assertRedirects(response, f'{self.url}?next=/runs/', fetch_redirect_response=False)

        response = self.client.post(
            f'{self.url}?next=/runs/',
            {'username': 'maryam', 'password': PASSWORD, 'next': '/runs/'},
            follow=True,
        )

        self.assertRedirects(response, '/runs/')
        self.assertContains(response, 'Runs')

    def test_someone_who_is_already_logged_in_is_sent_on(self):
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        self.assertRedirects(response, reverse('tracker:home'), fetch_redirect_response=False)


class LogoutViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password=PASSWORD)
        self.url = reverse('accounts:logout')

    def test_a_post_logs_the_user_out_and_goes_home_with_a_message(self):
        self.client.force_login(self.user)

        response = self.client.post(self.url, follow=True)

        self.assertRedirects(response, reverse('tracker:home'))
        self.assertNotIn(SESSION_KEY, self.client.session)
        self.assertEqual(
            [str(message) for message in response.context['messages']],
            ['You have been logged out.'],
        )

    def test_a_get_cannot_log_the_user_out(self):
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 405)
        self.assertIn(SESSION_KEY, self.client.session)

    def test_logging_out_when_not_logged_in_is_harmless(self):
        response = self.client.post(self.url)

        self.assertRedirects(response, reverse('tracker:home'), fetch_redirect_response=False)

    def test_a_logout_post_without_the_csrf_token_is_rejected(self):
        from django.test import Client

        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)

        response = strict.post(self.url)

        self.assertEqual(response.status_code, 403)
        self.assertIn(SESSION_KEY, strict.session)


class SignUpViewTests(TestCase):
    def setUp(self):
        self.url = reverse('accounts:signup')

    def data(self, **overrides):
        values = {'username': 'newuser', 'password1': PASSWORD, 'password2': PASSWORD}
        values.update(overrides)
        return values

    def test_the_login_pages_sign_up_link_keeps_the_next_address(self):
        response = self.client.get(reverse('accounts:login'), {'next': '/runs/'})

        self.assertContains(response, f'href="{self.url}?next=/runs/"')

    def test_the_sign_up_form_keeps_the_next_address(self):
        response = self.client.get(self.url, {'next': '/runs/'})

        self.assertContains(response, 'name="next" value="/runs/"')

    def test_after_signing_up_the_visitor_goes_where_they_were_going(self):
        response = self.client.post(self.url, self.data(next='/runs/'))

        self.assertRedirects(response, '/runs/', fetch_redirect_response=False)

    def test_an_address_on_another_site_is_not_followed_after_sign_up(self):
        response = self.client.post(self.url, self.data(next='https://evil.example/steal/'))

        self.assertRedirects(response, reverse('tracker:home'), fetch_redirect_response=False)

    def test_the_sign_up_page_shows_the_password_rules(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/signup.html')
        self.assertContains(response, 'at least 8 characters')

    def test_a_valid_sign_up_creates_a_user_with_a_hashed_password_and_logs_in(self):
        response = self.client.post(self.url, self.data(), follow=True)

        user = User.objects.get(username='newuser')
        self.assertNotEqual(user.password, PASSWORD)
        self.assertTrue(user.check_password(PASSWORD))
        self.assertEqual(self.client.session[SESSION_KEY], str(user.pk))
        self.assertRedirects(response, reverse('tracker:home'))
        self.assertEqual(
            [str(message) for message in response.context['messages']],
            ['Welcome, newuser. Your account is ready.'],
        )

    def test_the_new_account_uses_the_custom_user_model(self):
        self.client.post(self.url, self.data())

        self.assertIsInstance(User.objects.get(username='newuser'), User)

    def test_the_password_rules_are_enforced(self):
        weak_passwords = {
            'too short': 'abc123X',
            'too common': 'password',
            'only digits': '84736251094',
            'like the username': 'newuser1',
        }
        for reason, password in weak_passwords.items():
            with self.subTest(reason):
                response = self.client.post(
                    self.url, self.data(password1=password, password2=password)
                )

                self.assertEqual(response.status_code, 200)
                self.assertTrue(response.context['form'].errors['password2'])
                self.assertFalse(User.objects.filter(username='newuser').exists())

    def test_the_two_passwords_must_match(self):
        response = self.client.post(self.url, self.data(password2='something-different-42'))

        self.assertContains(response, 'The two password fields')
        self.assertFalse(User.objects.filter(username='newuser').exists())

    def test_a_username_that_is_taken_is_an_error(self):
        User.objects.create_user(username='newuser', password=PASSWORD)

        response = self.client.post(self.url, self.data())

        self.assertContains(response, 'A user with that username already exists.')
        self.assertEqual(User.objects.filter(username='newuser').count(), 1)

    def test_someone_who_is_already_logged_in_is_sent_on(self):
        self.client.force_login(User.objects.create_user(username='maryam', password=PASSWORD))

        response = self.client.get(self.url)

        self.assertRedirects(response, reverse('tracker:home'), fetch_redirect_response=False)


class HeaderTests(TestCase):
    def test_visitors_see_log_in_and_sign_up_links(self):
        response = self.client.get(reverse('tracker:about'))

        self.assertContains(response, reverse('accounts:login'))
        self.assertContains(response, reverse('accounts:signup'))
        self.assertNotContains(response, 'Signed in as')

    def test_logged_in_users_see_their_name_and_a_logout_form(self):
        self.client.force_login(User.objects.create_user(username='maryam', password=PASSWORD))

        response = self.client.get(reverse('tracker:about'))

        self.assertContains(response, 'Signed in as')
        self.assertContains(response, 'maryam')
        self.assertContains(response, f'action="{reverse("accounts:logout")}"')
        self.assertContains(response, 'method="post"')
        self.assertNotContains(response, reverse('accounts:signup'))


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
