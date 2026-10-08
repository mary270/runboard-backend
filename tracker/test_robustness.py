import os
import subprocess
import sys
from datetime import timedelta
from unittest.mock import patch

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.core.cache import caches
from django.http import HttpResponse
from django.test import RequestFactory, SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from accounts.models import ApiKey, User
from config import ratelimit
from config.ratelimit import client_ip, rate_limit

from . import tasks
from .models import Run, TrainingJob
from .tests import api_run_values, make_dataset, make_job, make_project

PASSWORD = 'a-strong-passphrase'


class RateLimitTestCase(TestCase):
    """The tests switch rate limiting off (settings.TESTING). These switch it back on."""

    def setUp(self):
        caches['ratelimit'].clear()
        self.addCleanup(caches['ratelimit'].clear)


@override_settings(RATE_LIMITS={'test': (2, 60)})
class RateLimitDecoratorTests(RateLimitTestCase):
    def setUp(self):
        super().setUp()
        self.factory = RequestFactory()
        self.view = rate_limit('test', key=client_ip)(lambda request: HttpResponse('ok'))

    def request(self, address='10.0.0.1'):
        return self.view(self.factory.get('/somewhere/', REMOTE_ADDR=address))

    def test_requests_over_the_limit_get_a_429_with_retry_after(self):
        self.assertEqual(self.request().status_code, 200)
        self.assertEqual(self.request().status_code, 200)

        with self.assertLogs('config.ratelimit', level='WARNING') as logs:
            response = self.request()

        self.assertEqual(response.status_code, 429)
        self.assertTrue(1 <= int(response['Retry-After']) <= 60)
        self.assertIn('Rate limit "test" reached by 10.0.0.1', logs.output[0])

    def test_each_client_has_its_own_count(self):
        self.request()
        self.request()

        self.assertEqual(self.request(address='10.0.0.2').status_code, 200)

    def test_the_count_starts_again_in_the_next_window(self):
        with patch.object(ratelimit.time, 'time', return_value=1_000_020.0):
            self.request()
            self.request()
            self.assertEqual(self.request().status_code, 429)
        with patch.object(ratelimit.time, 'time', return_value=1_000_080.0):
            self.assertEqual(self.request().status_code, 200)

    def test_a_limit_that_is_not_in_the_settings_is_not_applied(self):
        view = rate_limit('unknown', key=client_ip)(lambda request: HttpResponse('ok'))

        for _ in range(5):
            self.assertEqual(view(self.factory.get('/')).status_code, 200)

    def test_only_the_named_methods_are_counted(self):
        view = rate_limit('test', key=client_ip, methods=['POST'])(lambda r: HttpResponse('ok'))

        for _ in range(5):
            self.assertEqual(view(self.factory.get('/')).status_code, 200)


class RateLimitSettingsTests(SimpleTestCase):
    def test_the_limits_are_off_during_the_tests_and_set_for_the_site(self):
        from config import settings as project_settings

        self.assertTrue(settings.TESTING)
        self.assertEqual(settings.RATE_LIMITS, {})
        self.assertEqual(project_settings.TESTING, True)
        self.assertIn('ratelimit', settings.CACHES)


@override_settings(RATE_LIMITS={'login': (3, 300), 'signup': (2, 3600)})
class LoginAndSignUpRateLimitTests(RateLimitTestCase):
    def test_the_fourth_login_attempt_is_refused_with_the_429_page(self):
        User.objects.create_user(username='maryam', password=PASSWORD)
        url = reverse('accounts:login')
        for _ in range(3):
            self.client.post(url, {'username': 'maryam', 'password': 'wrong-password'})

        with self.assertLogs('config.ratelimit', level='WARNING'):
            response = self.client.post(url, {'username': 'maryam', 'password': PASSWORD})

        self.assertEqual(response.status_code, 429)
        self.assertTemplateUsed(response, '429.html')
        self.assertContains(response, 'Please wait', status_code=429)
        # Even the right password: the limit is checked before the password.
        self.assertNotIn('_auth_user_id', self.client.session)

    def test_looking_at_the_login_form_is_not_counted(self):
        for _ in range(10):
            self.assertEqual(self.client.get(reverse('accounts:login')).status_code, 200)

    def test_sign_ups_are_limited_per_address(self):
        url = reverse('accounts:signup')
        for number in range(2):
            self.client.post(
                url, {'username': f'user{number}', 'password1': PASSWORD, 'password2': PASSWORD}
            )
            self.client.logout()

        with self.assertLogs('config.ratelimit', level='WARNING'):
            response = self.client.post(
                url, {'username': 'user9', 'password1': PASSWORD, 'password2': PASSWORD}
            )

        self.assertEqual(response.status_code, 429)
        self.assertFalse(User.objects.filter(username='user9').exists())


@override_settings(RATE_LIMITS={'api': (2, 60)})
class ApiRateLimitTests(RateLimitTestCase):
    def setUp(self):
        super().setUp()
        self.user = User.objects.create_user(username='maryam', password=PASSWORD)
        make_project(owner=self.user, dataset=make_dataset())
        _, self.key = ApiKey.generate(self.user, 'script')
        _, self.other_key = ApiKey.generate(self.user, 'other script')
        self.url = reverse('tracker:api_runs')

    def get(self, key):
        return self.client.get(self.url, HTTP_AUTHORIZATION=f'Bearer {key}')

    def test_the_api_answers_a_429_in_json(self):
        self.get(self.key)
        self.get(self.key)

        with self.assertLogs('config.ratelimit', level='WARNING'):
            response = self.get(self.key)

        self.assertEqual(response.status_code, 429)
        self.assertIn('Too many requests', response.json()['error'])
        self.assertIn('Retry-After', response)

    def test_each_key_is_counted_on_its_own(self):
        self.get(self.key)
        self.get(self.key)

        self.assertEqual(self.get(self.other_key).status_code, 200)

    def test_a_refused_post_saves_nothing(self):
        self.get(self.key)
        self.get(self.key)

        with self.assertLogs('config.ratelimit', level='WARNING'):
            response = self.client.post(
                self.url,
                data=api_run_values(),
                content_type='application/json',
                HTTP_AUTHORIZATION=f'Bearer {self.key}',
            )

        self.assertEqual(response.status_code, 429)
        self.assertFalse(Run.objects.exists())


class LoggingTests(TestCase):
    def test_the_logging_settings_send_each_app_to_the_console(self):
        loggers = settings.LOGGING['loggers']

        for name in ('accounts', 'tracker', 'config'):
            self.assertEqual(loggers[name]['handlers'], ['console'])
        self.assertIn('{asctime}', settings.LOGGING['formatters']['line']['format'])

    def test_a_failed_login_is_logged_without_the_password(self):
        with self.assertLogs('accounts.signals', level='WARNING') as logs:
            self.client.post(
                reverse('accounts:login'), {'username': 'maryam', 'password': 'secret-guess'}
            )

        self.assertIn("Failed login for 'maryam' from 127.0.0.1", logs.output[0])
        self.assertNotIn('secret-guess', ''.join(logs.output))

    def test_a_login_is_logged(self):
        User.objects.create_user(username='maryam', password=PASSWORD)

        with self.assertLogs('accounts.signals', level='INFO') as logs:
            self.client.post(
                reverse('accounts:login'), {'username': 'maryam', 'password': PASSWORD}
            )

        self.assertIn('maryam logged in from 127.0.0.1', logs.output[0])

    def test_a_refused_api_key_is_logged_by_its_start_only(self):
        bad_key = 'rb_' + 'x' * 40

        with self.assertLogs('accounts.middleware', level='WARNING') as logs:
            self.client.get(reverse('tracker:api_runs'), HTTP_AUTHORIZATION=f'Bearer {bad_key}')

        self.assertIn("starting 'rb_xxxxxxx'", logs.output[0])
        self.assertNotIn(bad_key, ''.join(logs.output))


class TrainingJobRobustnessTests(TestCase):
    def setUp(self):
        self.job = make_job(make_project(dataset=make_dataset()))

    def test_the_task_has_a_time_limit_from_the_settings(self):
        self.assertEqual(tasks.train_run.soft_time_limit, settings.TRAINING_TIME_LIMIT)
        self.assertGreater(tasks.train_run.time_limit, tasks.train_run.soft_time_limit)

    def test_a_job_over_the_time_limit_fails_with_a_reason(self):
        with (
            patch.object(tasks.training, 'fit', side_effect=SoftTimeLimitExceeded()),
            self.assertLogs('tracker.tasks', level='WARNING'),
        ):
            tasks.train_run.apply(args=[self.job.pk])

        self.job.refresh_from_db()
        self.assertEqual(self.job.status, TrainingJob.Status.FAILED)
        self.assertIn(f'longer than {settings.TRAINING_TIME_LIMIT} seconds', self.job.error)
        self.assertIsNotNone(self.job.finished_at)

    def test_a_job_deleted_before_the_worker_got_it_is_skipped(self):
        job_id = self.job.pk
        self.job.delete()

        with self.assertLogs('tracker.tasks', level='WARNING'):
            result = tasks.train_run.apply(args=[job_id])

        self.assertEqual(result.get(), 'missing')

    def test_a_job_another_worker_claimed_is_not_trained_again(self):
        # As if a second worker had run the claiming UPDATE first.
        TrainingJob.objects.filter(pk=self.job.pk).update(status=TrainingJob.Status.RUNNING)

        with patch.object(tasks.training, 'fit') as fit:
            result = tasks.train_run.apply(args=[self.job.pk])

        fit.assert_not_called()
        self.assertEqual(result.get(), TrainingJob.Status.RUNNING)


class FailStuckJobsTests(TestCase):
    def setUp(self):
        self.project = make_project(dataset=make_dataset())
        self.now = timezone.now()

    def job(self, status, started_ago=None, created_ago=0):
        job = make_job(self.project, status=status)
        values = {'created_at': self.now - timedelta(seconds=created_ago)}
        if started_ago is not None:
            values['started_at'] = self.now - timedelta(seconds=started_ago)
        TrainingJob.objects.filter(pk=job.pk).update(**values)
        return job

    def status_of(self, job):
        job.refresh_from_db()
        return job.status

    def test_only_jobs_stuck_too_long_are_failed(self):
        limit = settings.TRAINING_TIME_LIMIT
        stuck_running = self.job(TrainingJob.Status.RUNNING, started_ago=limit + 120)
        busy = self.job(TrainingJob.Status.RUNNING, started_ago=limit // 2)
        stuck_queued = self.job(
            TrainingJob.Status.QUEUED, created_ago=settings.TRAINING_QUEUE_TIMEOUT + 60
        )
        waiting = self.job(TrainingJob.Status.QUEUED, created_ago=30)
        old_success = self.job(TrainingJob.Status.SUCCEEDED, started_ago=limit * 10)

        with self.assertLogs('tracker.tasks', level='WARNING'):
            result = tasks.fail_stuck_jobs.apply().get()

        self.assertEqual(result, {'running': 1, 'queued': 1})
        self.assertEqual(self.status_of(stuck_running), TrainingJob.Status.FAILED)
        self.assertEqual(self.status_of(stuck_queued), TrainingJob.Status.FAILED)
        self.assertEqual(self.status_of(busy), TrainingJob.Status.RUNNING)
        self.assertEqual(self.status_of(waiting), TrainingJob.Status.QUEUED)
        self.assertEqual(self.status_of(old_success), TrainingJob.Status.SUCCEEDED)
        stuck_queued.refresh_from_db()
        self.assertIn('No worker picked the job up', stuck_queued.error)

    def test_nothing_stuck_logs_nothing(self):
        with self.assertNoLogs('tracker.tasks', level='WARNING'):
            self.assertEqual(tasks.fail_stuck_jobs.apply().get(), {'running': 0, 'queued': 0})

    def test_beat_runs_it_every_ten_minutes(self):
        entry = settings.CELERY_BEAT_SCHEDULE['fail-stuck-training-jobs']

        self.assertEqual(entry['task'], 'tracker.tasks.fail_stuck_jobs')
        self.assertEqual(entry['schedule'].minute, set(range(0, 60, 10)))


class ProductionSettingsTests(SimpleTestCase):
    """Start Django with the settings of a public site, in a separate process."""

    def manage(self, *args, **env):
        environment = {
            key: value for key, value in os.environ.items() if not key.startswith('DJANGO_')
        }
        environment.update(env)
        return subprocess.run(
            [sys.executable, 'manage.py', *args],
            cwd=settings.BASE_DIR,
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_the_deployment_check_passes_with_production_settings(self):
        result = self.manage(
            'check',
            '--deploy',
            '--fail-level',
            'WARNING',
            DJANGO_DEBUG='false',
            DJANGO_SECRET_KEY='a-test-only-secret-that-is-long-enough-0123456789-abcdefghij',
            DJANGO_ALLOWED_HOSTS='runboard.example.com',
        )

        self.assertEqual(result.returncode, 0, result.stderr)

    def test_it_refuses_to_start_without_debug_and_with_the_development_key(self):
        result = self.manage(
            'check',
            DJANGO_DEBUG='false',
            DJANGO_SECRET_KEY='django-insecure-local-development-only',
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn('Set DJANGO_SECRET_KEY to a long random value', result.stderr)

    def test_a_short_key_is_refused(self):
        result = self.manage('check', DJANGO_DEBUG='false', DJANGO_SECRET_KEY='too-short-0123')

        self.assertIn('at least 50 characters', result.stderr)

    def test_the_placeholder_from_env_example_is_refused_too(self):
        result = self.manage('check', DJANGO_DEBUG='false', DJANGO_SECRET_KEY='change-me')

        self.assertIn('Set DJANGO_SECRET_KEY', result.stderr)
