"""One test that walks through the whole site the way people use it.

The other tests check one piece at a time. This one checks that the pieces work together:
every step goes through the real URLs, middleware, forms, permissions, signals, and (with
eager Celery) the training task, and the next step uses what the previous one created.
"""

import re
from io import StringIO

from django.core.management import call_command
from django.urls import reverse

from accounts.models import User

from .models import Dataset, MLModel, Project, Run, TrainingJob
from .tests import LoggedInTestCase, change_celery_settings, make_dataset

PASSWORD = 'a-strong-passphrase'


class EndToEndTests(LoggedInTestCase):
    def setUp(self):
        # LoggedInTestCase logs in a user. This journey starts logged out, from sign-up.
        super().setUp()
        self.client.logout()
        self.addCleanup(change_celery_settings(CELERY_TASK_ALWAYS_EAGER=True))
        self.dataset = make_dataset()
        self.model = MLModel.objects.create(name='MLP 64', hidden_layers='64')

    def test_a_researcher_and_a_reviewer_use_the_site(self):
        # 1. A visitor can't see runs, and is sent to log in.
        response = self.client.get(reverse('tracker:run_list'))
        self.assertRedirects(
            response, f'{reverse("accounts:login")}?next={reverse("tracker:run_list")}'
        )

        # 2. They sign up, which logs them in as a Researcher.
        self.client.post(
            reverse('accounts:signup'),
            {'username': 'amina', 'password1': PASSWORD, 'password2': PASSWORD},
        )
        amina = User.objects.get(username='amina')
        self.assertEqual(amina.role, 'Researcher')
        self.assertContains(self.client.get(reverse('tracker:home')), '>Researcher</span>')

        # 3. They create a project.
        response = self.client.post(
            reverse('tracker:project_create'),
            {'name': 'Digits study', 'dataset': self.dataset.pk},
            follow=True,
        )
        project = Project.objects.get(owner=amina)
        self.assertContains(response, 'Project &quot;Digits study&quot; created.')

        # 4. They type in a run by hand.
        self.client.post(
            reverse('tracker:run_create'),
            {
                'project': project.pk,
                'ml_model': self.model.pk,
                'name': 'mlp-64-by-hand',
                'optimizer': 'adam',
                'learning_rate': 0.001,
                'batch_size': 32,
                'epochs': 20,
                'accuracy': 95.5,
                'loss': 0.1,
            },
        )
        self.assertTrue(Run.objects.filter(name='mlp-64-by-hand', project=project).exists())

        # 5. They train a network in the background (eager Celery runs it straight away).
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(
                reverse('tracker:training_job_create', args=[project.pk]),
                {
                    'ml_model': self.model.pk,
                    'optimizer': 'adam',
                    'learning_rate': 0.01,
                    'max_epochs': 5,
                },
            )
        job = TrainingJob.objects.get(project=project)
        self.assertEqual(job.status, TrainingJob.Status.SUCCEEDED, job.error)
        trained = job.run

        # 6. The project page shows both runs, and the signals updated its summary.
        project.refresh_from_db()
        self.assertEqual(project.run_count, 2)
        page = self.client.get(project.get_absolute_url())
        self.assertContains(page, 'mlp-64-by-hand')
        self.assertContains(page, trained.name)

        # 7. They compare the two runs.
        hand = Run.objects.get(name='mlp-64-by-hand')
        compare = f'{reverse("tracker:run_compare")}?a={hand.pk}&b={trained.pk}'
        self.assertEqual(self.client.get(compare).status_code, 200)

        # 8. They create an API key. The page shows it once.
        response = self.client.post(reverse('accounts:api_key_create'), {'name': 'laptop'})
        raw_key = re.search(r'data-api-key>(rb_[^<]+)<', response.content.decode()).group(1)

        # 9. A script on another computer sends a run with the key, and no session.
        script = self.client_class()
        response = script.post(
            reverse('tracker:api_runs'),
            data={
                'project': 'Digits study',
                'ml_model': 'MLP 64',
                'name': 'mlp-64-from-script',
                'optimizer': 'sgd',
                'learning_rate': 0.01,
                'batch_size': 64,
                'epochs': 50,
                'accuracy': 93.0,
            },
            content_type='application/json',
            HTTP_AUTHORIZATION=f'Bearer {raw_key}',
        )
        self.assertEqual(response.status_code, 201, response.content)
        listed = script.get(reverse('tracker:api_runs'), HTTP_AUTHORIZATION=f'Bearer {raw_key}')
        self.assertEqual(len(listed.json()['runs']), 3)

        # 10. Another researcher can't see any of it.
        other = self.client_class()
        other.force_login(User.objects.create_user(username='bilal', password=PASSWORD))
        self.assertEqual(other.get(project.get_absolute_url()).status_code, 404)
        self.assertNotContains(other.get(reverse('tracker:run_list')), 'mlp-64-by-hand')

        # 11. An admin makes their supervisor a Reviewer, from the terminal.
        supervisor = User.objects.create_user(username='dr-khan', password=PASSWORD)
        call_command('set_role', 'dr-khan', 'reviewer', stdout=StringIO())
        reviewer = self.client_class()
        reviewer.force_login(supervisor)

        # 12. The Reviewer sees everything with its owner, and can change nothing.
        runs_page = reviewer.get(reverse('tracker:run_list'))
        self.assertContains(runs_page, 'mlp-64-from-script')
        self.assertContains(runs_page, '>Owner<')
        self.assertEqual(reviewer.get(project.get_absolute_url()).status_code, 200)
        delete = reverse('tracker:run_delete', args=[hand.pk])
        self.assertEqual(reviewer.post(delete).status_code, 403)
        self.assertTrue(Run.objects.filter(pk=hand.pk).exists())

        # 13. The owner deletes their hand-typed run, and the summary follows.
        self.client.post(delete)
        project.refresh_from_db()
        self.assertEqual(project.run_count, 2)

        # 14. They log out, and the pages are closed again.
        self.client.post(reverse('accounts:logout'))
        self.assertEqual(self.client.get(reverse('tracker:run_list')).status_code, 302)
        self.assertEqual(Dataset.objects.count(), 1)
