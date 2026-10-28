import os
import subprocess
import sys

from django.conf import settings
from django.test import Client, SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from accounts.models import User
from accounts.roles import RESEARCHER, REVIEWER, assign_role
from accounts.tests import dotenv_setting_names
from tracker.test_robustness import RateLimitTestCase

PASSWORD = 'a-strong-passphrase'


class BrowserClient:
    """A browser-like client: it checks CSRF, and sends the token the way React will."""

    def __init__(self):
        self.client = Client(enforce_csrf_checks=True)
        self.token = None

    def fetch_token(self):
        self.token = self.client.get(reverse('api:auth-csrf')).json()['csrf_token']
        return self.token

    def get(self, name):
        return self.client.get(reverse(name))

    def post(self, name, data=None, token=True):
        headers = {'HTTP_X_CSRFTOKEN': self.token} if token else {}
        response = self.client.post(
            reverse(name), data or {}, content_type='application/json', **headers
        )
        if response.status_code in (200, 201) and 'csrf_token' in response.json():
            self.token = response.json()['csrf_token']  # login gives a new one
        return response

    def login(self, username='maryam', password=PASSWORD):
        self.fetch_token()
        return self.post('api:auth-login', {'username': username, 'password': password})


class AuthTestCase(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='maryam', password=PASSWORD, display_name='Maryam'
        )
        self.browser = BrowserClient()


class CsrfTests(AuthTestCase):
    def test_it_sets_the_cookie_and_returns_the_same_token(self):
        response = self.browser.get('api:auth-csrf')

        self.assertEqual(response.status_code, 200)
        self.assertIn('csrftoken', response.cookies)
        self.assertTrue(response.json()['csrf_token'])


class LoginTests(AuthTestCase):
    def test_a_correct_password_logs_in_and_returns_the_user(self):
        response = self.browser.login()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json()['user'],
            {
                'id': self.user.pk,
                'username': 'maryam',
                'display_name': 'Maryam',
                'role': RESEARCHER,
                'permissions': {
                    'add_project': True,
                    'add_run': True,
                    'change_run': True,
                    'delete_run': True,
                    'view_all_runs': False,
                },
            },
        )
        self.assertIn('sessionid', response.cookies)
        self.assertEqual(self.browser.get('api:auth-me').json()['username'], 'maryam')

    def test_after_login_the_new_token_works_for_writes(self):
        old_token = self.browser.fetch_token()
        self.browser.post('api:auth-login', {'username': 'maryam', 'password': PASSWORD})

        self.assertNotEqual(self.browser.token, old_token)
        self.assertEqual(self.browser.post('api:auth-logout').status_code, 204)

    def test_a_wrong_password_is_a_400_and_logs_nobody_in(self):
        response = self.browser.login(password='wrong')

        self.assertEqual(response.status_code, 400)
        self.assertIn('non_field_errors', response.json())
        self.assertEqual(self.browser.get('api:auth-me').status_code, 401)

    def test_missing_fields_are_reported_per_field(self):
        self.browser.fetch_token()

        response = self.browser.post('api:auth-login', {})

        self.assertEqual(response.status_code, 400)
        self.assertEqual(set(response.json()), {'username', 'password'})

    def test_an_inactive_user_cannot_log_in(self):
        self.user.is_active = False
        self.user.save()

        self.assertEqual(self.browser.login().status_code, 400)

    def test_logging_in_needs_the_csrf_token(self):
        self.browser.fetch_token()

        response = self.browser.post(
            'api:auth-login', {'username': 'maryam', 'password': PASSWORD}, token=False
        )

        self.assertEqual(response.status_code, 403)
        self.assertIn('CSRF', response.json()['detail'])
        self.assertEqual(self.browser.get('api:auth-me').status_code, 401)


class MeAndLogoutTests(AuthTestCase):
    def test_me_without_a_login_is_a_401(self):
        response = self.browser.get('api:auth-me')

        self.assertEqual(response.status_code, 401)

    def test_a_reviewer_sees_their_role_and_what_they_may_do(self):
        assign_role(self.user, REVIEWER)
        self.browser.login()

        me = self.browser.get('api:auth-me').json()

        self.assertEqual(me['role'], REVIEWER)
        self.assertEqual(
            me['permissions'],
            {
                'add_project': False,
                'add_run': False,
                'change_run': False,
                'delete_run': False,
                'view_all_runs': True,
            },
        )

    def test_logout_ends_the_session(self):
        self.browser.login()

        self.assertEqual(self.browser.post('api:auth-logout').status_code, 204)
        self.assertEqual(self.browser.get('api:auth-me').status_code, 401)

    def test_logout_needs_the_csrf_token(self):
        self.browser.login()

        self.assertEqual(self.browser.post('api:auth-logout', token=False).status_code, 403)
        self.assertEqual(self.browser.get('api:auth-me').status_code, 200)


class SignUpTests(AuthTestCase):
    def sign_up(self, **overrides):
        data = {'username': 'newuser', 'password1': PASSWORD, 'password2': PASSWORD}
        data.update(overrides)
        self.browser.fetch_token()
        return self.browser.post('api:auth-signup', data)

    def test_signing_up_creates_a_researcher_and_logs_them_in(self):
        response = self.sign_up()

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['user']['role'], RESEARCHER)
        self.assertTrue(User.objects.filter(username='newuser').exists())
        self.assertEqual(self.browser.get('api:auth-me').json()['username'], 'newuser')

    def test_the_sign_up_pages_rules_come_back_per_field(self):
        cases = {
            'password2': {'password2': 'something-else'},
            'username': {'username': 'maryam'},
        }
        for field, change in cases.items():
            with self.subTest(field=field):
                response = self.sign_up(**change)

                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.json())
        self.assertEqual(User.objects.count(), 1)

    def test_a_weak_password_is_refused(self):
        response = self.sign_up(password1='123', password2='123')

        self.assertEqual(response.status_code, 400)
        self.assertIn('password2', response.json())

    def test_someone_logged_in_cannot_sign_up_again(self):
        self.browser.login()

        response = self.browser.post(
            'api:auth-signup', {'username': 'second', 'password1': PASSWORD, 'password2': PASSWORD}
        )

        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.filter(username='second').exists())

    def test_signing_up_needs_the_csrf_token(self):
        self.browser.fetch_token()

        response = self.browser.post(
            'api:auth-signup',
            {'username': 'newuser', 'password1': PASSWORD, 'password2': PASSWORD},
            token=False,
        )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(User.objects.filter(username='newuser').exists())


class AuthRateLimitTests(RateLimitTestCase):
    """The login page's limits apply to the JSON login too."""

    def setUp(self):
        super().setUp()
        User.objects.create_user(username='maryam', password=PASSWORD)
        User.objects.create_user(username='other', password=PASSWORD)
        self.browser = BrowserClient()
        self.browser.fetch_token()

    def try_login(self, username='maryam', password='wrong'):
        return self.browser.post('api:auth-login', {'username': username, 'password': password})

    @override_settings(RATE_LIMITS={'login': (2, 300)})
    def test_too_many_tries_from_one_address_get_a_json_429(self):
        statuses = [self.try_login().status_code for _ in range(3)]

        self.assertEqual(statuses, [400, 400, 429])
        response = self.try_login()
        self.assertIn('Retry-After', response)
        self.assertIn('Too many requests', response.json()['error'])

    @override_settings(RATE_LIMITS={'login_user': (2, 900)})
    def test_the_per_username_limit_reads_the_json_username(self):
        for _ in range(2):
            self.try_login('maryam')

        self.assertEqual(self.try_login('maryam').status_code, 429)
        self.assertEqual(self.try_login('other').status_code, 400)

    @override_settings(RATE_LIMITS={'login_failures': (2, 3600)})
    def test_failed_json_logins_count_for_the_backstop(self):
        for _ in range(2):
            self.try_login('maryam')

        self.assertEqual(self.try_login('maryam', PASSWORD).status_code, 429)

    @override_settings(RATE_LIMITS={'signup': (1, 3600)})
    def test_sign_ups_are_limited_per_address(self):
        data = {'username': 'first', 'password1': PASSWORD, 'password2': PASSWORD}
        self.assertEqual(self.browser.post('api:auth-signup', data).status_code, 201)
        self.browser.post('api:auth-logout')
        self.browser.fetch_token()

        response = self.browser.post('api:auth-signup', {**data, 'username': 'second'})

        self.assertEqual(response.status_code, 429)
        self.assertFalse(User.objects.filter(username='second').exists())


class FrontendOriginTests(AuthTestCase):
    """What the CSRF check does with the Origin header a browser sends on every POST."""

    def login_from(self, origin, host='localhost:5173'):
        # Through Vite's proxy the request keeps the dev server's Host, as a browser sent it.
        client = Client(enforce_csrf_checks=True, HTTP_HOST=host, HTTP_ORIGIN=origin)
        token = client.get(reverse('api:auth-csrf')).json()['csrf_token']
        return client.post(
            reverse('api:auth-login'),
            {'username': 'maryam', 'password': PASSWORD},
            content_type='application/json',
            HTTP_X_CSRFTOKEN=token,
        )

    def test_the_vite_dev_server_proxy_needs_no_extra_setting(self):
        self.assertEqual(self.login_from('http://localhost:5173').status_code, 200)

    def test_another_site_is_refused_even_with_a_valid_token(self):
        response = self.login_from('http://evil.example')

        self.assertEqual(response.status_code, 403)
        self.assertIn('Origin checking failed', response.json()['detail'])

    @override_settings(CSRF_TRUSTED_ORIGINS=['https://runboard.example.com'])
    def test_a_frontend_on_its_own_site_works_once_it_is_trusted(self):
        response = self.login_from('https://runboard.example.com', host='localhost:8000')

        self.assertEqual(response.status_code, 200)


class TrustedOriginsSettingTests(SimpleTestCase):
    def read_setting(self, script=None, **env):
        environment = {
            key: value for key, value in os.environ.items() if not key.startswith('DJANGO_')
        }
        for name in dotenv_setting_names():
            environment[name] = ''  # so the developer's own .env can't fill them in
        environment.update(DJANGO_DEBUG='true', **env)
        return subprocess.run(
            [
                sys.executable,
                'manage.py',
                'shell',
                '-c',
                script or 'from django.conf import settings; print(settings.CSRF_TRUSTED_ORIGINS)',
            ],
            cwd=settings.BASE_DIR,
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def last_line(self, result):
        # shell prints a line about its automatic imports first.
        lines = result.stdout.strip().splitlines()
        return lines[-1] if lines else result.stderr

    def test_it_is_empty_unless_set(self):
        self.assertEqual(self.last_line(self.read_setting()), '[]')

    def test_the_database_file_can_be_moved_for_end_to_end_tests(self):
        script = 'from django.conf import settings; print(settings.DATABASES["default"]["NAME"])'

        default = self.last_line(self.read_setting(script=script))
        moved = self.last_line(self.read_setting(script=script, DJANGO_DB_PATH='/tmp/e2e.sqlite3'))

        self.assertEqual(default, str(settings.BASE_DIR / 'db.sqlite3'))
        self.assertEqual(moved, '/tmp/e2e.sqlite3')

    def test_it_reads_a_comma_separated_list(self):
        result = self.read_setting(
            DJANGO_CSRF_TRUSTED_ORIGINS='https://a.example, https://b.example'
        )

        self.assertEqual(self.last_line(result), "['https://a.example', 'https://b.example']")
