import hashlib
import importlib
import importlib.util
import io
import json
import os
import re
import tempfile
import time
import urllib.error
from datetime import timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from celery.contrib.testing.worker import start_worker
from django import forms
from django.apps import apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import get_messages
from django.contrib.messages.storage.fallback import FallbackStorage
from django.contrib.staticfiles import finders
from django.core.exceptions import BadRequest, ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, connection, transaction
from django.db.migrations.executor import MigrationExecutor
from django.db.models import ProtectedError
from django.db.models.signals import post_delete, post_save, pre_save
from django.http import HttpResponse
from django.template import Context, Template, TemplateSyntaxError
from django.template.loader import render_to_string
from django.template.response import TemplateResponse
from django.test import (
    Client,
    LiveServerTestCase,
    RequestFactory,
    SimpleTestCase,
    TestCase,
    TransactionTestCase,
    override_settings,
)
from django.test.utils import CaptureQueriesContext
from django.urls import resolve, reverse
from django.utils import timezone
from kombu import pools as kombu_pools

from accounts.models import ApiKey
from config.celery import app as celery_app

from . import api, decorators, signals, tasks, training, views
from .comparison import compare_runs
from .decorators import redirect_on, server_timing
from .exceptions import IncompatibleRunsError, InvalidComparisonRequest, RunBoardError
from .forms import ProjectForm, RunFilterForm, RunForm
from .managers import ProjectQuerySet, RunManager, RunQuerySet, TopRunManager
from .models import (
    TOP_ACCURACY,
    Dataset,
    ImageDataset,
    MLModel,
    Optimizer,
    Project,
    Run,
    Tag,
    TimeStampedModel,
    TopRun,
    TrainingJob,
)
from .templatetags.runboard import GOOD_ACCURACY, NAV_LINK_CLASSES, percent

User = get_user_model()


def make_dataset(slug='digits', name='Handwritten digits', **overrides):
    values = {
        'slug': slug,
        'name': name,
        'source': 'scikit-learn',
        'task': 'Recognise digits.',
        'samples': 1797,
        'features': 64,
        'classes': 10,
    }
    values.update(overrides)
    return Dataset.objects.create(**values)


def make_project(owner=None, dataset=None, name='Digits baseline'):
    owner = owner or User.objects.get_or_create(username='maryam')[0]
    return Project.objects.create(owner=owner, dataset=dataset or make_dataset(), name=name)


def make_run(project, ml_model=None, name='mlp-32-adam', accuracy=95.0, **overrides):
    ml_model = ml_model or MLModel.objects.get_or_create(name='MLP 32', hidden_layers='32')[0]
    values = {
        'project': project,
        'ml_model': ml_model,
        'name': name,
        'optimizer': Optimizer.ADAM,
        'learning_rate': 0.01,
        'batch_size': 32,
        'epochs': 30,
        'accuracy': accuracy,
        'loss': 0.05,
    }
    values.update(overrides)
    return Run.objects.create(**values)


def duplicate_run_values(project, name, **overrides):
    """Keyword values for a Run, for code paths that skip save() such as bulk_create()."""
    values = {
        'project': project,
        'ml_model': MLModel.objects.get_or_create(name='MLP 32', hidden_layers='32')[0],
        'name': name,
        'optimizer': Optimizer.ADAM,
        'learning_rate': 0.01,
        'batch_size': 32,
        'epochs': 30,
        'accuracy': 95.0,
    }
    values.update(overrides)
    return values


class LoggedInTestCase(TestCase):
    """A TestCase whose client is logged in as "maryam", the default owner of make_project()."""

    def setUp(self):
        super().setUp()
        self.owner = User.objects.create_user(username='maryam', password='a-strong-passphrase')
        self.client.force_login(self.owner)


class UrlTests(SimpleTestCase):
    def test_names_reverse_to_the_expected_addresses(self):
        self.assertEqual(reverse('tracker:home'), '/')
        self.assertEqual(reverse('tracker:about'), '/about/')
        self.assertEqual(reverse('tracker:dataset_list'), '/datasets/')
        self.assertEqual(reverse('tracker:dataset_detail', args=['digits']), '/datasets/digits/')
        self.assertEqual(reverse('tracker:project_list'), '/projects/')
        self.assertEqual(reverse('tracker:project_detail', args=[3]), '/projects/3/')
        self.assertEqual(reverse('tracker:run_list'), '/runs/')
        self.assertEqual(reverse('tracker:run_detail', args=[7]), '/runs/7/')
        self.assertEqual(reverse('tracker:health'), '/health/')

    def test_addresses_resolve_to_class_based_views(self):
        # as_view() returns a function that remembers its class in view_class.
        self.assertIs(resolve('/').func.view_class, views.HomeView)
        self.assertIs(resolve('/datasets/').func.view_class, views.DatasetListView)
        self.assertIs(resolve('/runs/').func.view_class, views.RunListView)
        self.assertIs(resolve('/health/').func.view_class, views.HealthView)

    def test_slug_is_captured_from_the_address(self):
        match = resolve('/datasets/breast-cancer/')

        self.assertIs(match.func.view_class, views.DatasetDetailView)
        self.assertEqual(match.kwargs, {'slug': 'breast-cancer'})

    def test_primary_key_is_captured_as_an_integer(self):
        match = resolve('/runs/12/')

        self.assertIs(match.func.view_class, views.RunDetailView)
        self.assertEqual(match.kwargs, {'pk': 12})

    def test_a_non_numeric_primary_key_does_not_match(self):
        self.assertEqual(self.client.get('/runs/abc/').status_code, 404)


class HiddenLayersValidationTests(TestCase):
    def test_bad_layer_sizes_are_refused_before_they_can_crash_training(self):
        for value in ('wide', '128,64,', '', '0', '128, 64', '-5'):
            with self.subTest(value=value):
                with self.assertRaises(ValidationError) as caught:
                    MLModel(name='Broken', hidden_layers=value).full_clean()
                self.assertIn('hidden_layers', caught.exception.message_dict)

    def test_good_layer_sizes_are_accepted(self):
        for value in ('64', '128,64', '256,128,64'):
            with self.subTest(value=value):
                MLModel(name=f'MLP {value}', hidden_layers=value).full_clean()


class ModelStrAndPropertyTests(TestCase):
    def test_str_of_each_model(self):
        project = make_project()
        run = make_run(project, accuracy=96.54)
        tag = Tag.objects.create(name='Adam')

        self.assertEqual(str(project.dataset), 'Handwritten digits')
        self.assertEqual(str(run.ml_model), 'MLP 32')
        self.assertEqual(str(project), 'Digits baseline')
        self.assertEqual(str(tag), 'Adam')
        self.assertEqual(str(run), 'mlp-32-adam (96.5%)')

    def test_dataset_is_binary_property(self):
        self.assertTrue(Dataset(classes=2).is_binary)
        self.assertFalse(Dataset(classes=10).is_binary)

    def test_dataset_absolute_url(self):
        self.assertEqual(make_dataset().get_absolute_url(), '/datasets/digits/')

    def test_ml_model_layer_sizes_property(self):
        self.assertEqual(MLModel(hidden_layers='32').layer_sizes, (32,))
        self.assertEqual(MLModel(hidden_layers='128,64').layer_sizes, (128, 64))

    def test_run_accuracy_percent_property(self):
        self.assertEqual(Run(accuracy=97.86).accuracy_percent, '97.9%')

    def test_project_best_run_is_the_highest_accuracy(self):
        project = make_project()
        make_run(project, name='low', accuracy=90)
        best = make_run(project, name='high', accuracy=99)
        make_run(project, name='middle', accuracy=95)

        self.assertEqual(project.best_run, best)

    def test_project_best_run_breaks_a_tie_by_name_like_the_tables(self):
        project = make_project()
        # Created in the opposite order to the names, so insertion order can't hide a bug.
        make_run(project, name='b-run', accuracy=96.5)
        first_by_name = make_run(project, name='a-run', accuracy=96.5)

        self.assertEqual(project.best_run, first_by_name)
        self.assertEqual(project.best_run, project.runs.all().first())

    def test_project_best_run_is_none_without_runs(self):
        self.assertIsNone(make_project().best_run)

    def test_get_display_method_comes_from_field_choices(self):
        run = make_run(make_project(), optimizer=Optimizer.SGD)

        self.assertEqual(run.get_optimizer_display(), 'SGD')


class FieldOptionTests(TestCase):
    def test_loss_may_be_null_and_notes_may_be_empty(self):
        run = make_run(make_project(), loss=None)
        run.full_clean()
        run.refresh_from_db()

        self.assertIsNone(run.loss)
        self.assertEqual(run.notes, '')

    def test_validators_reject_out_of_range_values(self):
        run = make_run(make_project())
        run.accuracy = 150
        run.batch_size = 0

        with self.assertRaises(ValidationError) as caught:
            run.full_clean()

        self.assertEqual(set(caught.exception.message_dict), {'accuracy', 'batch_size'})

    def test_default_ordering_is_best_accuracy_first(self):
        project = make_project()
        make_run(project, name='b', accuracy=90)
        make_run(project, name='a', accuracy=99)

        self.assertEqual([run.name for run in Run.objects.all()], ['a', 'b'])


class RelationshipTests(TestCase):
    def test_reverse_relations_use_related_name(self):
        project = make_project()
        run = make_run(project)

        self.assertEqual(list(project.runs.all()), [run])
        self.assertEqual(list(run.ml_model.runs.all()), [run])
        self.assertEqual(list(project.owner.projects.all()), [project])

    def test_many_to_many_tags_work_in_both_directions(self):
        run = make_run(make_project())
        adam = Tag.objects.create(name='Adam')
        run.tags.add(adam)

        self.assertEqual(list(run.tags.all()), [adam])
        self.assertEqual(list(adam.runs.all()), [run])

    def test_deleting_a_project_cascades_to_its_runs(self):
        project = make_project()
        make_run(project)

        project.delete()

        self.assertEqual(Run.objects.count(), 0)

    def test_deleting_the_owner_cascades_to_their_projects(self):
        project = make_project()

        project.owner.delete()

        self.assertFalse(Project.objects.filter(pk=project.pk).exists())

    def test_a_model_used_by_runs_is_protected_from_deletion(self):
        run = make_run(make_project())

        with self.assertRaises(ProtectedError):
            run.ml_model.delete()

    def test_a_dataset_used_by_projects_is_protected_from_deletion(self):
        project = make_project()

        with self.assertRaises(ProtectedError):
            project.dataset.delete()

    def test_run_names_are_unique_within_a_project_only(self):
        project = make_project()
        make_run(project, name='same-name')

        # Run.save() validates, so a duplicate is a ValidationError before it reaches the
        # database. The database constraint is the backstop for code that skips save().
        with self.assertRaises(ValidationError):
            make_run(project, name='same-name')
        with self.assertRaises(IntegrityError), transaction.atomic():
            Run.objects.bulk_create([Run(**duplicate_run_values(project, 'same-name'))])

        other_project = make_project(
            owner=project.owner, dataset=project.dataset, name='Another project'
        )
        make_run(other_project, name='same-name')
        self.assertEqual(Run.objects.filter(name='same-name').count(), 2)


class FilterVersusGetTests(TestCase):
    """filter() returns a QuerySet of zero or more rows. get() returns exactly one."""

    def setUp(self):
        project = make_project()
        self.adam_a = make_run(project, name='a', optimizer=Optimizer.ADAM)
        self.adam_b = make_run(project, name='b', optimizer=Optimizer.ADAM)
        self.sgd = make_run(project, name='c', optimizer=Optimizer.SGD)

    def test_filter_returns_every_match(self):
        self.assertEqual(Run.objects.filter(optimizer=Optimizer.ADAM).count(), 2)

    def test_filter_with_no_match_returns_an_empty_queryset(self):
        self.assertEqual(list(Run.objects.filter(optimizer='rmsprop')), [])

    def test_get_returns_one_object(self):
        self.assertEqual(Run.objects.get(name='c'), self.sgd)

    def test_get_with_no_match_raises_does_not_exist(self):
        with self.assertRaises(Run.DoesNotExist):
            Run.objects.get(name='missing')

    def test_get_with_several_matches_raises_multiple_objects_returned(self):
        with self.assertRaises(Run.MultipleObjectsReturned):
            Run.objects.get(optimizer=Optimizer.ADAM)

    def test_first_returns_none_instead_of_raising(self):
        self.assertIsNone(Run.objects.filter(name='missing').first())

    def test_lookups_across_relationships_and_operators(self):
        self.assertEqual(Run.objects.filter(project__dataset__slug='digits').count(), 3)
        self.assertEqual(Run.objects.filter(accuracy__gte=95).count(), 3)
        self.assertEqual(Run.objects.exclude(optimizer=Optimizer.ADAM).get(), self.sgd)


class PageViewTests(TestCase):
    def test_home_page(self):
        response = self.client.get(reverse('tracker:home'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/home.html')
        self.assertContains(response, 'Track and compare your machine learning training runs')

    def test_home_shows_a_message_when_there_is_no_data(self):
        response = self.client.get(reverse('tracker:home'))

        self.assertContains(response, 'No datasets yet.')
        self.assertContains(response, 'train_runs')

    def test_home_counts_the_logged_in_users_runs_and_the_datasets(self):
        project = make_project()
        make_run(project, name='a')
        make_run(project, name='b')
        self.client.force_login(project.owner)

        response = self.client.get(reverse('tracker:home'))

        self.assertContains(response, 'You have 2 runs, trained on 1 real dataset.')

    def test_home_asks_visitors_to_log_in_instead_of_counting_runs(self):
        make_run(make_project())

        response = self.client.get(reverse('tracker:home'))

        self.assertContains(response, '1 real dataset to train on.')
        self.assertContains(response, 'to see your own runs')
        self.assertNotContains(response, 'You have')

    def test_about_page(self):
        response = self.client.get(reverse('tracker:about'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/about.html')
        self.assertContains(response, 'experiment tracker')

    def test_legacy_home_redirects_to_home_permanently(self):
        response = self.client.get(reverse('tracker:legacy_home'))

        self.assertRedirects(response, reverse('tracker:home'), status_code=301)


class DatasetViewTests(LoggedInTestCase):
    def test_list_reads_datasets_from_the_database(self):
        make_dataset(slug='digits', name='Handwritten digits', samples=1797)
        make_dataset(slug='breast-cancer', name='Breast cancer diagnosis', classes=2)

        response = self.client.get(reverse('tracker:dataset_list'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/_dataset_card.html')
        self.assertContains(response, 'Breast cancer diagnosis')
        self.assertContains(response, '1,797 samples')
        self.assertContains(response, 'binary')
        self.assertContains(response, '10 classes')
        self.assertContains(response, reverse('tracker:dataset_detail', args=['digits']))

    def test_list_is_empty_until_datasets_exist(self):
        response = self.client.get(reverse('tracker:dataset_list'))

        self.assertContains(response, 'No datasets yet.')
        self.assertTemplateUsed(response, 'tracker/_no_data.html')

    def test_detail_lists_runs_best_first_and_marks_the_best(self):
        project = make_project()
        make_run(project, name='worse', accuracy=90)
        make_run(project, name='better', accuracy=99)

        response = self.client.get(reverse('tracker:dataset_detail', args=['digits']))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/dataset_detail.html')
        self.assertEqual([run.name for run in response.context['runs']], ['better', 'worse'])
        self.assertContains(response, '99.0%')
        self.assertContains(response, 'Best', count=1)

    def test_detail_only_shows_runs_for_that_dataset(self):
        other = make_dataset(slug='breast-cancer', name='Breast cancer diagnosis', classes=2)
        make_run(make_project(name='Digits baseline'), name='digits-run')
        make_run(
            make_project(dataset=other, owner=User.objects.get(username='maryam'), name='Cancer'),
            name='cancer-run',
        )

        response = self.client.get(reverse('tracker:dataset_detail', args=['digits']))

        self.assertContains(response, 'digits-run')
        self.assertNotContains(response, 'cancer-run')

    def test_detail_shows_a_dash_for_a_missing_loss(self):
        make_run(make_project(), loss=None)

        response = self.client.get(reverse('tracker:dataset_detail', args=['digits']))

        self.assertContains(response, '—')
        self.assertNotContains(response, 'None')

    def test_detail_without_runs_shows_a_message(self):
        make_dataset()

        response = self.client.get(reverse('tracker:dataset_detail', args=['digits']))

        self.assertContains(response, 'You have no runs on this dataset yet.')

    def test_detail_returns_a_styled_404_for_an_unknown_dataset(self):
        response = self.client.get(reverse('tracker:dataset_detail', args=['imagenet']))

        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, '404.html')
        self.assertContains(response, '/datasets/imagenet/', status_code=404)


class BaseLayoutTests(TestCase):
    """Every page extends base.html, so they all share the header, nav, and footer."""

    def test_every_page_uses_the_shared_layout(self):
        make_dataset(slug='breast-cancer', name='Breast cancer diagnosis', classes=2)
        addresses = [
            reverse('tracker:home'),
            reverse('tracker:about'),
            reverse('tracker:dataset_list'),
            reverse('tracker:dataset_detail', args=['breast-cancer']),
        ]
        for address in addresses:
            with self.subTest(address=address):
                response = self.client.get(address)

                self.assertTemplateUsed(response, 'base.html')
                self.assertTemplateUsed(response, '_nav.html')
                self.assertContains(response, 'RunBoard backend, built with Django.')

    def test_scripts_come_from_this_site_not_another_server(self):
        response = self.client.get(reverse('tracker:home'))
        page = response.content.decode()

        self.assertIn('/static/vendor/tailwindcss-browser-4.3.3.js', page)
        # A script from another server runs with full access to the page, so none is loaded.
        sources = re.findall(r'<script[^>]*\bsrc="([^"]+)"', page)
        self.assertTrue(sources)
        for source in sources:
            with self.subTest(source=source):
                self.assertTrue(source.startswith('/static/'), source)

    def test_collectstatic_gathers_the_files_for_a_real_server(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(STATIC_ROOT=folder):
            call_command('collectstatic', interactive=False, verbosity=0)
            gathered = Path(folder)

            self.assertTrue((gathered / 'favicon.svg').exists())
            self.assertTrue((gathered / 'vendor' / 'tailwindcss-browser-4.3.3.js').exists())

    def test_static_root_is_set_and_outside_the_source_folders(self):
        self.assertEqual(settings.STATIC_ROOT, settings.BASE_DIR / 'staticfiles')
        self.assertNotIn(settings.STATIC_ROOT, settings.STATICFILES_DIRS)

    def test_the_vendored_tailwind_file_is_the_published_one(self):
        path = finders.find('vendor/tailwindcss-browser-4.3.3.js')

        with open(path, 'rb') as file:
            digest = hashlib.sha256(file.read()).hexdigest()

        self.assertEqual(digest, 'a60c785630a06196808cbe79e6f7bdb4abcc8f4421a47b56f29338fc84805e3b')

    def test_child_templates_extend_the_page_title(self):
        response = self.client.get(reverse('tracker:dataset_list'))

        self.assertContains(response, '<title>Datasets | RunBoard</title>', html=True)

    def test_nav_marks_the_current_page(self):
        response = self.client.get(reverse('tracker:about'))

        self.assertContains(response, 'aria-current="page"', count=1)

    def test_values_are_escaped_automatically(self):
        make_dataset(name='<script>alert(1)</script>')

        response = self.client.get(reverse('tracker:dataset_list'))

        self.assertNotContains(response, '<script>alert(1)</script>')
        self.assertContains(response, '&lt;script&gt;')

    def test_favicon_is_found_in_the_static_folder(self):
        self.assertIsNotNone(finders.find('favicon.svg'))


class HealthViewTests(TestCase):
    # A TestCase, not a SimpleTestCase: the health check asks the database a question.
    def test_health_returns_json(self):
        response = self.client.get(reverse('tracker:health'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json')
        self.assertEqual(response.json(), {'status': 'ok', 'database': 'ok'})

    def test_an_unreachable_database_is_a_503(self):
        from django.db import OperationalError

        with (
            patch.object(views.connection, 'cursor', side_effect=OperationalError('down')),
            self.assertLogs('tracker.views', level='ERROR'),
        ):
            response = self.client.get(reverse('tracker:health'))

        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()['database'], 'unreachable')

    def test_head_requests_are_allowed(self):
        self.assertEqual(self.client.head(reverse('tracker:health')).status_code, 200)

    def test_other_methods_get_405(self):
        # A plain View only answers the methods that have a matching method or are listed.
        response = self.client.post(reverse('tracker:health'))

        self.assertEqual(response.status_code, 405)
        self.assertEqual(response['Allow'], 'GET, HEAD')


class ReadOnlyViewTests(TestCase):
    """Every page here only reads, so a method that would change something is refused.

    The client is logged in: a visitor is sent to the login page first (a 302), before
    the method is checked.
    """

    def test_every_page_refuses_post_put_and_delete(self):
        self.client.force_login(User.objects.create_user(username='maryam'))
        urls = [
            reverse('tracker:home'),
            reverse('tracker:about'),
            reverse('tracker:legacy_home'),
            reverse('tracker:dataset_list'),
            reverse('tracker:dataset_detail', args=['digits']),
            reverse('tracker:health'),
            reverse('tracker:project_list'),
            reverse('tracker:project_detail', args=[1]),
            reverse('tracker:run_list'),
            reverse('tracker:run_detail', args=[1]),
        ]
        for url in urls:
            for method in ('post', 'put', 'delete'):
                with self.subTest(url=url, method=method):
                    response = getattr(self.client, method)(url)
                    self.assertEqual(response.status_code, 405)


class AdminTests(TestCase):
    def setUp(self):
        admin = User.objects.create_superuser(username='admin', password='a-strong-passphrase')
        self.client.force_login(admin)
        self.run_ = make_run(make_project())

    def test_every_tracker_model_is_in_the_admin(self):
        for name in ['dataset', 'imagedataset', 'mlmodel', 'project', 'tag', 'run', 'toprun']:
            with self.subTest(model=name):
                response = self.client.get(reverse(f'admin:tracker_{name}_changelist'))

                self.assertEqual(response.status_code, 200)

    def test_training_jobs_are_listed_but_cannot_be_added_in_the_admin(self):
        # A job added here would never start: only the training page sends its task.
        changelist = self.client.get(reverse('admin:tracker_trainingjob_changelist'))
        add_page = self.client.get(reverse('admin:tracker_trainingjob_add'))

        self.assertEqual(changelist.status_code, 200)
        self.assertNotContains(changelist, reverse('admin:tracker_trainingjob_add'))
        self.assertEqual(add_page.status_code, 403)

    def test_run_admin_search_and_filter(self):
        url = reverse('admin:tracker_run_changelist')

        self.assertContains(self.client.get(url, {'q': 'mlp-32'}), 'mlp-32-adam')
        self.assertNotContains(self.client.get(url, {'q': 'nothing-like-this'}), 'mlp-32-adam')
        self.assertContains(self.client.get(url, {'optimizer__exact': 'adam'}), 'mlp-32-adam')


class TrainRunsCommandTests(TestCase):
    """These really train small networks, using the quick settings so they stay fast."""

    def setUp(self):
        self.owner = User.objects.create_user(username='maryam', password='a-strong-passphrase')

    def train(self, **options):
        out = StringIO()
        call_command('train_runs', username='maryam', quick=True, stdout=out, **options)
        return out.getvalue()

    def test_an_unknown_user_is_a_command_error(self):
        with self.assertRaisesMessage(CommandError, 'No user called "ghost"'):
            call_command('train_runs', username='ghost', quick=True, stdout=StringIO())

    def test_it_saves_real_datasets_projects_and_runs(self):
        output = self.train()

        self.assertIn('Saved 4 new runs', output)
        self.assertEqual(Dataset.objects.count(), 2)
        self.assertEqual(Project.objects.filter(owner=self.owner).count(), 2)
        self.assertEqual(Run.objects.count(), 4)

    def test_dataset_sizes_come_from_the_real_data(self):
        self.train()

        digits = Dataset.objects.get(slug='digits')
        cancer = Dataset.objects.get(slug='breast-cancer')

        self.assertEqual((digits.samples, digits.features, digits.classes), (1797, 64, 10))
        self.assertEqual((cancer.samples, cancer.features, cancer.classes), (569, 30, 2))

    def test_the_digits_are_an_image_dataset_and_the_cancer_data_is_not(self):
        self.train()

        self.assertEqual(Dataset.objects.get(slug='digits').image_size, (8, 8))
        self.assertIsNone(Dataset.objects.get(slug='breast-cancer').image_size)

    def test_run_results_are_measured_not_invented(self):
        self.train()

        for run in Run.objects.all():
            with self.subTest(run=run.name):
                self.assertGreater(run.accuracy, 80)
                self.assertLessEqual(run.accuracy, 100)
                self.assertIsNotNone(run.loss)
                self.assertGreaterEqual(run.loss, 0)
                self.assertLessEqual(run.epochs, 30)
                self.assertTrue(run.name.endswith('-quick'))
                run.full_clean()

    def test_runs_are_tagged_with_their_optimizer_and_depth(self):
        self.train()

        run = Run.objects.filter(optimizer=Optimizer.ADAM).first()

        self.assertEqual(
            sorted(run.tags.values_list('name', flat=True)), ['1 hidden layer', 'Adam']
        )

    def test_running_twice_does_not_duplicate_anything(self):
        self.train()
        output = self.train()

        self.assertIn('Saved 0 new runs, skipped 4', output)
        self.assertEqual(Run.objects.count(), 4)
        self.assertEqual(Dataset.objects.count(), 2)
        self.assertEqual(Tag.objects.count(), 3)

    def test_the_same_seed_gives_the_same_results(self):
        self.train()
        first = list(Run.objects.order_by('name').values_list('name', 'accuracy', 'loss', 'epochs'))
        Run.objects.all().delete()

        self.train()
        second = list(
            Run.objects.order_by('name').values_list('name', 'accuracy', 'loss', 'epochs')
        )

        self.assertEqual(first, second)


def current_nav_link(response):
    """The text of the navigation link marked aria-current="page", or None."""
    match = re.search(
        r'<a\b[^>]*aria-current="page"[^>]*>\s*(\w+)\s*</a>', response.content.decode(), re.S
    )
    return match.group(1) if match else None


class NavSectionMixinTests(LoggedInTestCase):
    """NavSectionMixin puts nav_section in the context, so the right link is highlighted."""

    def setUp(self):
        super().setUp()
        self.project = make_project()
        self.run = make_run(self.project)

    def test_each_page_highlights_its_own_section(self):
        pages = {
            reverse('tracker:home'): 'Home',
            reverse('tracker:about'): 'About',
            reverse('tracker:dataset_list'): 'Datasets',
            reverse('tracker:dataset_detail', args=['digits']): 'Datasets',
            reverse('tracker:project_list'): 'Projects',
            reverse('tracker:project_detail', args=[self.project.pk]): 'Projects',
            reverse('tracker:run_list'): 'Runs',
            reverse('tracker:run_detail', args=[self.run.pk]): 'Runs',
        }
        for address, expected in pages.items():
            with self.subTest(address=address):
                response = self.client.get(address)

                self.assertEqual(current_nav_link(response), expected)

    def test_the_mixin_adds_nav_section_to_the_context(self):
        response = self.client.get(reverse('tracker:project_list'))

        self.assertEqual(response.context['nav_section'], 'projects')

    def test_a_page_without_the_mixin_highlights_nothing(self):
        response = self.client.get('/no-such-page/')

        self.assertEqual(response.status_code, 404)
        self.assertIsNone(current_nav_link(response))

    def test_mixin_comes_before_the_generic_view_in_the_mro(self):
        order = views.DatasetListView.__mro__

        self.assertLess(order.index(views.NavSectionMixin), order.index(views.ListView))


class GenericViewBehaviourTests(TestCase):
    def test_a_list_view_answers_only_the_methods_it_defines(self):
        response = self.client.post(reverse('tracker:dataset_list'))

        self.assertEqual(response.status_code, 405)

    def test_the_default_template_name_follows_the_model_name(self):
        make_dataset()

        list_response = self.client.get(reverse('tracker:dataset_list'))
        detail_response = self.client.get(reverse('tracker:dataset_detail', args=['digits']))

        self.assertTemplateUsed(list_response, 'tracker/dataset_list.html')
        self.assertTemplateUsed(detail_response, 'tracker/dataset_detail.html')

    def test_context_object_name_renames_the_variable(self):
        make_dataset()

        response = self.client.get(reverse('tracker:dataset_list'))

        self.assertEqual(list(response.context['datasets']), list(Dataset.objects.all()))
        # The default names are still added by Django as well.
        self.assertEqual(list(response.context['object_list']), list(Dataset.objects.all()))


class ProjectViewTests(LoggedInTestCase):
    def test_list_shows_projects_with_run_count_and_best_accuracy(self):
        project = make_project()
        make_run(project, name='a', accuracy=90)
        make_run(project, name='b', accuracy=97.5)

        response = self.client.get(reverse('tracker:project_list'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/project_list.html')
        self.assertContains(response, 'Digits baseline')
        self.assertContains(response, '2 runs')
        self.assertContains(response, 'best 97.5%')
        self.assertContains(response, project.get_absolute_url())

    def test_list_is_empty_until_projects_exist(self):
        response = self.client.get(reverse('tracker:project_list'))

        self.assertContains(response, 'No projects yet.')

    def test_detail_shows_the_project_its_best_run_and_its_runs(self):
        project = make_project()
        make_run(project, name='worse', accuracy=90)
        best = make_run(project, name='better', accuracy=99)

        response = self.client.get(project.get_absolute_url())

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/_runs_table.html')
        self.assertEqual([run.name for run in response.context['runs']], ['better', 'worse'])
        self.assertContains(response, best.get_absolute_url())
        self.assertContains(response, '99.0%')

    def test_the_best_run_card_and_the_best_badge_name_the_same_run(self):
        project = make_project()
        make_run(project, name='b-run', accuracy=96.5)
        tied_best = make_run(project, name='a-run', accuracy=96.5)

        page = self.client.get(project.get_absolute_url()).content.decode()

        card = re.search(r'Best run</dt>\s*<dd[^>]*>\s*<a href="([^"]+)"', page)
        badge_row = re.search(r'<a href="([^"]+)"[^>]*>[^<]+</a>\s*<span[^>]*>Best</span>', page)
        self.assertEqual(card.group(1), tied_best.get_absolute_url())
        self.assertEqual(badge_row.group(1), tied_best.get_absolute_url())

    def test_detail_only_lists_that_projects_runs(self):
        project = make_project(name='First')
        other = make_project(owner=project.owner, dataset=project.dataset, name='Second')
        make_run(project, name='mine')
        make_run(other, name='theirs')

        response = self.client.get(project.get_absolute_url())

        self.assertContains(response, 'mine')
        self.assertNotContains(response, 'theirs')

    def test_detail_without_runs_shows_a_message(self):
        response = self.client.get(make_project().get_absolute_url())

        self.assertContains(response, 'No runs in this project yet.')

    def test_detail_returns_404_for_an_unknown_project(self):
        self.assertEqual(self.client.get('/projects/999/').status_code, 404)


class RunListViewTests(LoggedInTestCase):
    def setUp(self):
        super().setUp()
        self.project = make_project()
        for number in range(12):
            make_run(self.project, name=f'run-{number:02d}', accuracy=80 + number)

    def test_the_list_is_paginated_ten_at_a_time(self):
        response = self.client.get(reverse('tracker:run_list'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/run_list.html')
        self.assertTrue(response.context['is_paginated'])
        self.assertEqual(len(response.context['runs']), 10)
        self.assertEqual(response.context['page_obj'].paginator.count, 12)
        self.assertContains(response, 'Page 1 of 2')

    def test_runs_are_ordered_best_accuracy_first_across_pages(self):
        first_page = self.client.get(reverse('tracker:run_list'))
        second_page = self.client.get(reverse('tracker:run_list'), {'page': 2})

        self.assertEqual(first_page.context['runs'][0].name, 'run-11')
        self.assertEqual([run.name for run in second_page.context['runs']], ['run-01', 'run-00'])

    def test_a_page_that_does_not_exist_is_a_404(self):
        self.assertEqual(
            self.client.get(reverse('tracker:run_list'), {'page': 99}).status_code, 404
        )

    def test_the_last_page_can_be_asked_for_by_name(self):
        response = self.client.get(reverse('tracker:run_list'), {'page': 'last'})

        self.assertEqual(response.context['page_obj'].number, 2)

    def test_filtering_by_optimizer(self):
        make_run(self.project, name='sgd-run', optimizer=Optimizer.SGD)

        response = self.client.get(reverse('tracker:run_list'), {'optimizer': 'sgd'})

        self.assertEqual([run.name for run in response.context['runs']], ['sgd-run'])
        self.assertContains(response, '1 run')

    def test_filtering_by_dataset(self):
        other_dataset = make_dataset(slug='breast-cancer', name='Breast cancer diagnosis')
        other_project = make_project(owner=self.project.owner, dataset=other_dataset, name='Other')
        make_run(other_project, name='cancer-run')

        response = self.client.get(reverse('tracker:run_list'), {'dataset': 'breast-cancer'})

        self.assertEqual([run.name for run in response.context['runs']], ['cancer-run'])

    def test_an_invalid_optimizer_shows_an_error_and_is_not_applied(self):
        response = self.client.get(reverse('tracker:run_list'), {'optimizer': 'rmsprop'})

        self.assertEqual(response.context['page_obj'].paginator.count, 12)
        self.assertContains(response, 'Select a valid choice')

    def test_a_valid_dataset_still_applies_when_the_optimizer_is_invalid(self):
        other_dataset = make_dataset(slug='breast-cancer', name='Breast cancer diagnosis')
        other_project = make_project(owner=self.project.owner, dataset=other_dataset, name='Other')
        make_run(other_project, name='cancer-run')

        response = self.client.get(
            reverse('tracker:run_list'), {'dataset': 'digits', 'optimizer': 'rmsprop'}
        )

        names = [run.name for run in response.context['page_obj'].paginator.object_list]
        self.assertNotIn('cancer-run', names)
        self.assertEqual(len(names), 12)
        self.assertContains(response, 'Select a valid choice')

    def test_the_top_filter_still_applies_when_the_optimizer_is_invalid(self):
        make_run(self.project, name='top-run', accuracy=99.0)

        response = self.client.get(
            reverse('tracker:run_list'), {'top': 'on', 'optimizer': 'rmsprop'}
        )

        self.assertEqual([run.name for run in response.context['runs']], ['top-run'])
        self.assertContains(response, 'Select a valid choice')

    def test_a_valid_optimizer_still_applies_when_the_dataset_is_invalid(self):
        make_run(self.project, name='sgd-run', optimizer=Optimizer.SGD)

        response = self.client.get(
            reverse('tracker:run_list'), {'dataset': 'imagenet', 'optimizer': 'sgd'}
        )

        self.assertEqual([run.name for run in response.context['runs']], ['sgd-run'])
        self.assertContains(response, 'Select a valid choice')

    def test_filters_with_no_match_show_a_message(self):
        make_dataset(slug='breast-cancer', name='Breast cancer diagnosis')  # no runs on it

        response = self.client.get(reverse('tracker:run_list'), {'dataset': 'breast-cancer'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No runs match these filters.')

    def test_a_new_user_without_runs_is_told_how_to_get_some(self):
        newcomer = User.objects.create_user(username='newcomer', password='a-strong-passphrase')
        self.client.force_login(newcomer)

        response = self.client.get(reverse('tracker:run_list'))

        self.assertContains(response, 'You have no runs yet.')
        self.assertContains(response, 'train_runs --username newcomer')
        self.assertNotContains(response, 'No runs match these filters.')

    def test_the_chosen_filters_stay_selected_in_the_form(self):
        response = self.client.get(reverse('tracker:run_list'), {'optimizer': 'adam'})

        self.assertIsInstance(response.context['filter_form'], RunFilterForm)
        self.assertEqual(response.context['filter_form']['optimizer'].value(), 'adam')
        self.assertContains(response, '<option value="adam" selected>Adam</option>', html=True)
        self.assertContains(response, 'Clear filters')

    def test_page_links_keep_the_filters_but_not_the_old_page_number(self):
        response = self.client.get(reverse('tracker:run_list'), {'optimizer': 'adam', 'page': 1})

        # The url_with tag builds the links from the address, so the view adds nothing.
        self.assertNotIn('query_string', response.context)
        self.assertContains(response, '?optimizer=adam&amp;page=2')


class RunDetailViewTests(LoggedInTestCase):
    def test_detail_shows_settings_results_tags_and_notes(self):
        run = make_run(make_project(), name='mlp-32-adam', accuracy=96.54, notes='A good run.')
        run.tags.add(Tag.objects.create(name='Adam'))

        response = self.client.get(run.get_absolute_url())

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/run_detail.html')
        self.assertEqual(response.context['run'], run)
        self.assertContains(response, 'mlp-32-adam')
        self.assertContains(response, '96.5%')
        self.assertContains(response, 'Adam')
        self.assertContains(response, 'A good run.')
        self.assertContains(response, 'Digits baseline')

    def test_detail_handles_a_missing_loss_tags_and_notes(self):
        run = make_run(make_project(), loss=None)

        response = self.client.get(run.get_absolute_url())

        self.assertContains(response, 'No tags.')
        self.assertContains(response, 'No notes.')
        self.assertContains(response, '—')
        self.assertNotContains(response, 'None')

    def test_detail_returns_404_for_an_unknown_run(self):
        self.assertEqual(self.client.get('/runs/999/').status_code, 404)


class RunFilterFormTests(TestCase):
    """A plain Form: not tied to a model, and it never saves anything."""

    def test_empty_data_is_valid_and_means_no_filters(self):
        form = RunFilterForm({})

        self.assertTrue(form.is_valid())
        self.assertFalse(form.has_changed())
        self.assertIsNone(form.cleaned_data['dataset'])
        self.assertEqual(form.cleaned_data['optimizer'], '')

    def test_a_dataset_slug_becomes_the_dataset_object(self):
        dataset = make_dataset()

        form = RunFilterForm({'dataset': 'digits'})

        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data['dataset'], dataset)
        self.assertTrue(form.has_changed())

    def test_unknown_values_are_errors(self):
        form = RunFilterForm({'dataset': 'imagenet', 'optimizer': 'rmsprop'})

        self.assertFalse(form.is_valid())
        self.assertEqual(set(form.errors), {'dataset', 'optimizer'})

    def test_the_top_box_is_optional(self):
        self.assertFalse(RunFilterForm({}).fields['top'].required)
        form = RunFilterForm({'top': 'on'})

        self.assertTrue(form.is_valid())
        self.assertTrue(form.cleaned_data['top'])

    def test_the_optimizer_choices_start_with_an_all_option(self):
        choices = RunFilterForm().fields['optimizer'].choices

        self.assertEqual(choices[0], ('', 'All optimizers'))
        self.assertIn(('adam', 'Adam'), choices)


class ProjectFormTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password='a-strong-passphrase')
        self.dataset = make_dataset()

    def test_a_valid_form_saves_once_the_owner_is_set(self):
        form = ProjectForm({'name': '  New project  ', 'dataset': self.dataset.pk}, user=self.user)

        self.assertTrue(form.is_valid())
        project = form.save(commit=False)  # not saved yet: the owner is missing
        project.owner = self.user
        project.save()

        self.assertEqual(project.name, 'New project')
        self.assertEqual(Project.objects.get(), project)

    def test_a_duplicate_name_for_the_same_owner_is_a_friendly_error(self):
        make_project(owner=self.user, dataset=self.dataset, name='Digits baseline')

        form = ProjectForm({'name': 'Digits baseline', 'dataset': self.dataset.pk}, user=self.user)

        self.assertFalse(form.is_valid())
        self.assertIn('already have a project', form.errors['name'][0])

    def test_the_same_name_for_another_owner_is_allowed(self):
        other = User.objects.create_user(username='other', password='a-strong-passphrase')
        make_project(owner=other, dataset=self.dataset, name='Digits baseline')

        form = ProjectForm({'name': 'Digits baseline', 'dataset': self.dataset.pk}, user=self.user)

        self.assertTrue(form.is_valid())

    def test_editing_a_project_does_not_clash_with_itself(self):
        project = make_project(owner=self.user, dataset=self.dataset, name='Digits baseline')

        form = ProjectForm(
            {'name': 'Digits baseline', 'dataset': self.dataset.pk},
            instance=project,
            user=self.user,
        )

        self.assertTrue(form.is_valid())


class RunFormTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password='a-strong-passphrase')
        self.project = make_project(owner=self.user)
        self.ml_model = MLModel.objects.create(name='MLP 32', hidden_layers='32')
        self.tag = Tag.objects.create(name='Adam')

    def data(self, **overrides):
        values = {
            'project': self.project.pk,
            'ml_model': self.ml_model.pk,
            'name': 'mlp-32-adam',
            'optimizer': 'adam',
            'learning_rate': '0.001',
            'batch_size': '32',
            'epochs': '30',
            'accuracy': '96.5',
            'loss': '',
            'notes': '',
            'tags': [self.tag.pk],
        }
        values.update(overrides)
        return values

    def form(self, **overrides):
        return RunForm(self.data(**overrides), user=self.user)

    def test_a_valid_form_saves_the_run_with_its_tags(self):
        form = self.form()

        self.assertTrue(form.is_valid(), form.errors)
        run = form.save()

        self.assertEqual(run.accuracy, 96.5)
        self.assertIsNone(run.loss)  # an empty optional number is stored as NULL
        self.assertEqual(list(run.tags.all()), [self.tag])

    def test_the_required_fields_are_reported(self):
        form = RunForm({}, user=self.user)

        self.assertFalse(form.is_valid())
        self.assertEqual(
            set(form.errors),
            {
                'project',
                'ml_model',
                'name',
                'optimizer',
                'learning_rate',
                'batch_size',
                'epochs',
                'accuracy',
            },
        )

    def test_a_name_with_spaces_is_rejected(self):
        form = self.form(name='mlp 32 adam')

        self.assertFalse(form.is_valid())
        self.assertIn('Use dashes instead of spaces', form.errors['name'][0])

    def test_the_name_is_stripped(self):
        form = self.form(name='  mlp-32-adam  ')

        self.assertTrue(form.is_valid())
        self.assertEqual(form.cleaned_data['name'], 'mlp-32-adam')

    def test_the_learning_rate_must_be_above_zero_and_at_most_one(self):
        for value, valid in [
            ('0', False),
            ('-0.1', False),
            ('2', False),
            ('1', True),
            ('0.001', True),
        ]:
            with self.subTest(learning_rate=value):
                self.assertEqual(self.form(learning_rate=value).is_valid(), valid)

    def test_the_models_validators_run_through_the_form(self):
        form = self.form(accuracy='150', batch_size='0')

        self.assertFalse(form.is_valid())
        self.assertIn('less than or equal to 100', form.errors['accuracy'][0])
        self.assertIn('greater than or equal to 1', form.errors['batch_size'][0])

    def test_a_duplicate_name_in_the_same_project_is_a_friendly_error(self):
        make_run(self.project, name='mlp-32-adam')

        form = self.form()

        self.assertFalse(form.is_valid())
        self.assertIn('already exists', ' '.join(form.errors['__all__']))

    def test_the_same_name_in_another_project_is_fine(self):
        make_run(self.project, name='mlp-32-adam')
        other = make_project(owner=self.user, dataset=self.project.dataset, name='Other')

        self.assertTrue(self.form(project=other.pk).is_valid())

    def test_only_the_users_own_projects_are_offered(self):
        stranger = User.objects.create_user(username='stranger', password='a-strong-passphrase')
        theirs = make_project(owner=stranger, dataset=self.project.dataset, name='Theirs')

        offered = RunForm(user=self.user).fields['project'].queryset

        self.assertEqual(list(offered), [self.project])
        self.assertIn('Select a valid choice', self.form(project=theirs.pk).errors['project'][0])

    def test_every_input_gets_the_shared_classes_except_the_checkboxes(self):
        form = RunForm(user=self.user)

        self.assertIn('rounded-lg', form.fields['name'].widget.attrs['class'])
        self.assertIn('rounded-lg', form.fields['project'].widget.attrs['class'])
        self.assertNotIn('class', form.fields['tags'].widget.attrs)

    def test_widgets_and_labels_come_from_the_form_meta(self):
        form = RunForm(user=self.user)

        self.assertEqual(form.fields['accuracy'].widget.attrs['max'], 100)
        self.assertEqual(form.fields['ml_model'].label, 'Model')
        self.assertEqual(form.fields['notes'].widget.attrs['rows'], 3)

    def test_an_instance_fills_the_starting_values(self):
        run = make_run(self.project, name='existing', accuracy=91.0)

        form = RunForm(instance=run, user=self.user)

        self.assertEqual(form.initial['name'], 'existing')
        self.assertEqual(form.initial['accuracy'], 91.0)


class WriteViewAccessTests(TestCase):
    def test_anonymous_visitors_are_sent_to_the_login_page(self):
        run = make_run(make_project())
        addresses = [
            reverse('tracker:project_list'),
            reverse('tracker:project_detail', args=[run.project.pk]),
            reverse('tracker:run_list'),
            reverse('tracker:run_detail', args=[run.pk]),
            reverse('tracker:project_create'),
            reverse('tracker:run_create'),
            reverse('tracker:run_update', args=[run.pk]),
            reverse('tracker:run_delete', args=[run.pk]),
        ]
        for address in addresses:
            for method in (self.client.get, self.client.post):
                with self.subTest(address=address, method=method.__name__):
                    response = method(address)

                    self.assertRedirects(
                        response,
                        f'{reverse("accounts:login")}?next={address}',
                        fetch_redirect_response=False,
                    )
        self.assertEqual(Run.objects.count(), 1)

    def test_the_login_check_comes_before_the_form_view_in_the_mro(self):
        order = views.RunCreateView.__mro__

        self.assertLess(order.index(LoginRequiredMixin), order.index(views.CreateView))


class RunCreateViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password='a-strong-passphrase')
        self.client.force_login(self.user)
        self.project = make_project(owner=self.user)
        self.ml_model = MLModel.objects.create(name='MLP 32', hidden_layers='32')
        self.url = reverse('tracker:run_create')

    def valid_data(self, **overrides):
        values = {
            'project': self.project.pk,
            'ml_model': self.ml_model.pk,
            'name': 'mlp-32-adam',
            'optimizer': 'adam',
            'learning_rate': '0.001',
            'batch_size': '32',
            'epochs': '30',
            'accuracy': '96.5',
        }
        values.update(overrides)
        return values

    def test_the_form_starts_with_default_values(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/run_form.html')
        self.assertEqual(
            response.context['form'].initial,
            {'optimizer': 'adam', 'learning_rate': 0.001, 'batch_size': 32, 'epochs': 30},
        )
        self.assertContains(response, 'value="0.001"')
        self.assertContains(response, 'csrfmiddlewaretoken')

    def test_the_project_can_be_chosen_from_the_address(self):
        response = self.client.get(self.url, {'project': self.project.pk})

        self.assertEqual(response.context['form'].initial['project'], self.project.pk)

    def test_someone_elses_project_or_a_bad_value_in_the_address_is_ignored(self):
        stranger = User.objects.create_user(username='stranger', password='a-strong-passphrase')
        theirs = make_project(owner=stranger, dataset=self.project.dataset, name='Theirs')

        for value in [str(theirs.pk), 'abc', '9999', '']:
            with self.subTest(project=value):
                response = self.client.get(self.url, {'project': value})

                self.assertNotIn('project', response.context['form'].initial)

    def test_the_default_dictionary_is_not_changed_by_a_request(self):
        self.client.get(self.url, {'project': self.project.pk})

        self.assertNotIn('project', views.DEFAULT_RUN_VALUES)

    def test_a_valid_post_creates_the_run_and_redirects_to_it(self):
        response = self.client.post(self.url, self.valid_data())

        run = Run.objects.get(name='mlp-32-adam')
        self.assertRedirects(response, run.get_absolute_url())
        self.assertEqual(run.project, self.project)

    def test_a_success_message_is_shown_on_the_next_page(self):
        response = self.client.post(self.url, self.valid_data(), follow=True)

        self.assertEqual(
            [str(message) for message in response.context['messages']],
            ['Run "mlp-32-adam" saved.'],
        )

    def test_an_invalid_post_shows_the_errors_keeps_the_input_and_saves_nothing(self):
        response = self.client.post(self.url, self.valid_data(name='has spaces', accuracy='150'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Use dashes instead of spaces')
        self.assertContains(response, 'less than or equal to 100')
        self.assertContains(response, 'value="has spaces"')
        self.assertEqual(Run.objects.count(), 0)

    def test_the_form_only_offers_the_users_own_projects(self):
        stranger = User.objects.create_user(username='stranger', password='a-strong-passphrase')
        make_project(owner=stranger, dataset=self.project.dataset, name='Theirs')

        response = self.client.get(self.url)

        offered = response.context['form'].fields['project'].queryset
        self.assertEqual(list(offered), [self.project])

    def test_posting_someone_elses_project_is_rejected(self):
        stranger = User.objects.create_user(username='stranger', password='a-strong-passphrase')
        theirs = make_project(owner=stranger, dataset=self.project.dataset, name='Theirs')

        response = self.client.post(self.url, self.valid_data(project=theirs.pk))

        self.assertContains(response, 'Select a valid choice')
        self.assertEqual(Run.objects.count(), 0)

    def test_a_user_without_projects_is_asked_to_create_one(self):
        self.client.force_login(User.objects.create_user(username='new', password='x-passphrase-1'))

        response = self.client.get(self.url)

        self.assertContains(response, 'You need a project before you can add a run.')

    def test_a_post_without_the_csrf_token_is_rejected(self):
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.user)

        response = strict.post(self.url, self.valid_data())

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Run.objects.count(), 0)


class RunUpdateViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password='a-strong-passphrase')
        self.client.force_login(self.user)
        self.project = make_project(owner=self.user)
        self.run = make_run(self.project, name='mlp-32-adam', accuracy=95.0, batch_size=32)
        self.url = reverse('tracker:run_update', args=[self.run.pk])

    def same_data(self, **overrides):
        values = {
            'project': self.project.pk,
            'ml_model': self.run.ml_model.pk,
            'name': 'mlp-32-adam',
            'optimizer': 'adam',
            'learning_rate': '0.01',
            'batch_size': '32',
            'epochs': '30',
            'accuracy': '95.0',
            'loss': '0.05',
            'notes': '',
        }
        values.update(overrides)
        return values

    def test_the_form_starts_with_the_runs_own_values(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/run_form.html')
        self.assertEqual(response.context['form'].initial['name'], 'mlp-32-adam')
        self.assertContains(response, 'value="mlp-32-adam"')
        self.assertContains(response, 'Save changes')

    def test_saving_changes_updates_the_run(self):
        response = self.client.post(self.url, self.same_data(accuracy='97.5'), follow=True)

        self.run.refresh_from_db()
        self.assertEqual(self.run.accuracy, 97.5)
        self.assertRedirects(response, self.run.get_absolute_url())
        self.assertEqual(
            [str(message) for message in response.context['messages']],
            ['Run "mlp-32-adam" updated.'],
        )

    def test_saving_without_changes_says_so(self):
        response = self.client.post(self.url, self.same_data(), follow=True)

        self.assertRedirects(response, self.run.get_absolute_url())
        self.assertEqual(
            [str(message) for message in response.context['messages']], ['No changes to save.']
        )

    def test_a_name_that_already_exists_in_the_project_is_an_error(self):
        make_run(self.project, name='taken')

        response = self.client.post(self.url, self.same_data(name='taken'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'already exists')
        self.run.refresh_from_db()
        self.assertEqual(self.run.name, 'mlp-32-adam')

    def test_someone_elses_run_is_a_404(self):
        stranger = User.objects.create_user(username='stranger', password='a-strong-passphrase')
        theirs = make_run(make_project(owner=stranger, dataset=self.project.dataset, name='Theirs'))
        url = reverse('tracker:run_update', args=[theirs.pk])

        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, self.same_data(accuracy='1')).status_code, 404)
        theirs.refresh_from_db()
        self.assertEqual(theirs.accuracy, 95.0)


class RunDeleteViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password='a-strong-passphrase')
        self.client.force_login(self.user)
        self.project = make_project(owner=self.user)
        self.run = make_run(self.project, name='to-delete')
        self.run.tags.add(Tag.objects.create(name='Adam'))
        self.url = reverse('tracker:run_delete', args=[self.run.pk])

    def test_a_get_asks_for_confirmation_and_deletes_nothing(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/run_confirm_delete.html')
        self.assertContains(response, 'to-delete')
        self.assertTrue(Run.objects.filter(pk=self.run.pk).exists())

    def test_a_post_deletes_the_run_and_shows_a_message(self):
        response = self.client.post(self.url, follow=True)

        self.assertRedirects(response, reverse('tracker:run_list'))
        self.assertFalse(Run.objects.filter(pk=self.run.pk).exists())
        self.assertEqual(Run.tags.through.objects.count(), 0)
        self.assertEqual(
            [str(message) for message in response.context['messages']],
            ['Run "to-delete" deleted.'],
        )

    def test_someone_elses_run_is_a_404_and_stays(self):
        stranger = User.objects.create_user(username='stranger', password='a-strong-passphrase')
        theirs = make_run(make_project(owner=stranger, dataset=self.project.dataset, name='Theirs'))
        url = reverse('tracker:run_delete', args=[theirs.pk])

        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url).status_code, 404)
        self.assertTrue(Run.objects.filter(pk=theirs.pk).exists())


class ProjectCreateViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password='a-strong-passphrase')
        self.client.force_login(self.user)
        self.dataset = make_dataset()
        self.url = reverse('tracker:project_create')

    def test_the_form_page_is_shown(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/project_form.html')
        self.assertContains(response, 'csrfmiddlewaretoken')

    def test_a_valid_post_creates_a_project_owned_by_the_user(self):
        response = self.client.post(
            self.url, {'name': 'My project', 'dataset': self.dataset.pk}, follow=True
        )

        project = Project.objects.get()
        self.assertEqual(project.owner, self.user)
        self.assertRedirects(response, project.get_absolute_url())
        self.assertEqual(
            [str(message) for message in response.context['messages']],
            ['Project "My project" created.'],
        )

    def test_a_duplicate_name_is_an_error_not_a_crash(self):
        make_project(owner=self.user, dataset=self.dataset, name='My project')

        response = self.client.post(self.url, {'name': 'My project', 'dataset': self.dataset.pk})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'You already have a project with this name.')
        self.assertEqual(Project.objects.count(), 1)

    def test_the_same_name_as_another_users_project_is_allowed(self):
        stranger = User.objects.create_user(username='stranger', password='a-strong-passphrase')
        make_project(owner=stranger, dataset=self.dataset, name='My project')

        self.client.post(self.url, {'name': 'My project', 'dataset': self.dataset.pk})

        self.assertEqual(Project.objects.filter(name='My project').count(), 2)


class WriteLinksTests(TestCase):
    """The add, edit, and delete links appear on the pages that only their owner can reach."""

    def setUp(self):
        self.owner = User.objects.create_user(username='maryam', password='a-strong-passphrase')
        self.client.force_login(self.owner)
        self.project = make_project(owner=self.owner)
        self.run = make_run(self.project)

    def test_the_owner_sees_edit_delete_and_add_links(self):
        run_page = self.client.get(self.run.get_absolute_url())
        project_page = self.client.get(self.project.get_absolute_url())

        self.assertContains(run_page, reverse('tracker:run_update', args=[self.run.pk]))
        self.assertContains(run_page, reverse('tracker:run_delete', args=[self.run.pk]))
        self.assertContains(
            project_page, f'{reverse("tracker:run_create")}?project={self.project.pk}'
        )

    def test_the_list_pages_have_add_buttons(self):
        runs = self.client.get(reverse('tracker:run_list'))
        projects = self.client.get(reverse('tracker:project_list'))

        self.assertContains(runs, reverse('tracker:run_create'))
        self.assertContains(projects, reverse('tracker:project_create'))


class InitialValuePrecedenceTests(TestCase):
    """When the same field has a value from more than one place, which one is shown?"""

    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password='a-strong-passphrase')
        self.run = make_run(make_project(owner=self.user), name='from-instance')

    def test_the_instance_fills_the_form_when_nothing_else_is_given(self):
        form = RunForm(instance=self.run, user=self.user)

        self.assertEqual(form['name'].value(), 'from-instance')

    def test_initial_passed_to_the_form_wins_over_the_instance(self):
        form = RunForm(instance=self.run, initial={'name': 'from-initial'}, user=self.user)

        self.assertEqual(form['name'].value(), 'from-initial')

    def test_the_forms_initial_wins_over_the_fields_own_initial(self):
        class Demo(forms.Form):
            colour = forms.CharField(initial='field-level')

        self.assertEqual(Demo()['colour'].value(), 'field-level')
        self.assertEqual(Demo(initial={'colour': 'form-level'})['colour'].value(), 'form-level')

    def test_the_update_view_sets_no_initial_so_the_runs_own_values_show(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('tracker:run_update', args=[self.run.pk]))

        self.assertEqual(response.context['form'].initial['name'], 'from-instance')


class PrivacyTests(TestCase):
    """Projects and runs belong to their owner. Datasets are shared."""

    def setUp(self):
        self.alice = User.objects.create_user(username='alice', password='a-strong-passphrase')
        self.bob = User.objects.create_user(username='bob', password='a-strong-passphrase')
        self.dataset = make_dataset()
        self.alice_project = make_project(
            owner=self.alice, dataset=self.dataset, name='Alice project'
        )
        self.bob_project = make_project(owner=self.bob, dataset=self.dataset, name='Bob project')
        self.alice_run = make_run(self.alice_project, name='alice-run')
        self.bob_run = make_run(self.bob_project, name='bob-run')

    def test_each_user_only_sees_their_own_projects_and_runs_in_the_lists(self):
        self.client.force_login(self.alice)

        projects = self.client.get(reverse('tracker:project_list'))
        runs = self.client.get(reverse('tracker:run_list'))

        self.assertEqual(list(projects.context['projects']), [self.alice_project])
        self.assertEqual(list(runs.context['runs']), [self.alice_run])
        self.assertNotContains(projects, 'Bob project')
        self.assertNotContains(runs, 'bob-run')

    def test_someone_elses_pages_are_a_404_not_a_403(self):
        self.client.force_login(self.alice)

        for address in [
            self.bob_project.get_absolute_url(),
            self.bob_run.get_absolute_url(),
            reverse('tracker:run_update', args=[self.bob_run.pk]),
            reverse('tracker:run_delete', args=[self.bob_run.pk]),
        ]:
            with self.subTest(address=address):
                self.assertEqual(self.client.get(address).status_code, 404)

    def test_the_dataset_page_only_lists_your_own_runs(self):
        self.client.force_login(self.alice)

        response = self.client.get(self.dataset.get_absolute_url())

        self.assertEqual(list(response.context['runs']), [self.alice_run])
        self.assertContains(response, 'alice-run')
        self.assertNotContains(response, 'bob-run')

    def test_the_dataset_page_is_public_but_asks_visitors_to_log_in_for_runs(self):
        response = self.client.get(self.dataset.get_absolute_url())

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, self.dataset.name)
        self.assertEqual(list(response.context['runs']), [])
        self.assertNotContains(response, 'alice-run')
        self.assertContains(
            response, f'{reverse("accounts:login")}?next={self.dataset.get_absolute_url()}'
        )

    def test_the_home_count_only_includes_your_own_runs(self):
        make_run(self.alice_project, name='alice-second')
        self.client.force_login(self.alice)

        response = self.client.get(reverse('tracker:home'))

        self.assertEqual(response.context['run_count'], 2)

    def test_the_public_pages_stay_public(self):
        for address in [
            reverse('tracker:home'),
            reverse('tracker:about'),
            reverse('tracker:dataset_list'),
            reverse('tracker:health'),
        ]:
            with self.subTest(address=address):
                self.assertEqual(self.client.get(address).status_code, 200)


class TimeStampedModelTests(TestCase):
    """An abstract base class: shared fields, written once, with no table of its own."""

    def test_the_base_class_is_abstract_and_has_no_table(self):
        self.assertTrue(TimeStampedModel._meta.abstract)
        self.assertNotIn('tracker_timestampedmodel', connection.introspection.table_names())

    def test_models_that_inherit_from_it_get_both_columns_in_their_own_table(self):
        for model in [Project, Run]:
            with self.subTest(model=model.__name__):
                self.assertTrue(issubclass(model, TimeStampedModel))
                names = {field.name for field in model._meta.get_fields()}
                self.assertLessEqual({'created_at', 'updated_at'}, names)

    def test_created_at_is_set_once_and_updated_at_on_every_save(self):
        run = make_run(make_project())
        created, updated = run.created_at, run.updated_at
        # The clock is controlled, because two calls can return the same instant on Windows.
        later = updated + timedelta(hours=1)

        with patch('django.utils.timezone.now', return_value=later):
            run.notes = 'changed'
            run.save()
        run.refresh_from_db()

        self.assertEqual(run.created_at, created)
        self.assertEqual(run.updated_at, later)

    def test_queryset_update_does_not_refresh_updated_at(self):
        run = make_run(make_project())
        before = run.updated_at

        Run.objects.filter(pk=run.pk).update(notes='changed by update()')
        run.refresh_from_db()

        self.assertEqual(run.notes, 'changed by update()')
        self.assertEqual(run.updated_at, before)

    def test_auto_fields_are_not_editable_in_forms(self):
        self.assertNotIn('created_at', RunForm.base_fields)
        self.assertFalse(Run._meta.get_field('updated_at').editable)


class ProxyModelTests(TestCase):
    """A proxy model: the same table, with different Python behaviour."""

    def setUp(self):
        project = make_project()
        self.top = make_run(project, name='top', accuracy=99.0, epochs=30)
        self.top_faster = make_run(project, name='top-faster', accuracy=99.0, epochs=10)
        self.near = make_run(project, name='near', accuracy=TOP_ACCURACY - 0.1)

    def test_a_proxy_has_no_table_of_its_own(self):
        self.assertTrue(TopRun._meta.proxy)
        self.assertEqual(TopRun._meta.db_table, Run._meta.db_table)

    def test_a_proxy_reads_the_same_rows_through_its_base_manager(self):
        # _base_manager is a plain Manager with no filtering, so it sees the whole table.
        self.assertEqual(
            {run.pk for run in TopRun._base_manager.all()}, {run.pk for run in Run.objects.all()}
        )

    def test_a_proxy_object_is_a_run(self):
        proxy_run = TopRun.objects.get(pk=self.top.pk)

        self.assertIsInstance(proxy_run, Run)
        self.assertEqual(proxy_run.name, 'top')

    def test_a_proxy_can_have_its_own_default_ordering(self):
        # Run orders by accuracy then name. TopRun orders by accuracy, then fewest epochs.
        self.assertEqual([run.name for run in Run.objects.all()], ['top', 'top-faster', 'near'])
        self.assertEqual([run.name for run in TopRun.objects.all()], ['top-faster', 'top'])

    def test_is_top_uses_the_threshold(self):
        self.assertTrue(self.top.is_top)
        self.assertFalse(self.near.is_top)


class TopRunAdminTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username='admin', password='a-strong-passphrase')
        self.client.force_login(self.admin)
        project = make_project()
        make_run(project, name='top-run', accuracy=99.0)
        make_run(project, name='ordinary-run', accuracy=90.0)

    def test_the_proxy_has_its_own_admin_section_that_lists_only_top_runs(self):
        response = self.client.get(reverse('admin:tracker_toprun_changelist'))

        self.assertContains(response, 'top-run')
        self.assertNotContains(response, 'ordinary-run')

    def test_editing_a_run_in_the_top_runs_admin_updates_the_project_summary(self):
        run = Run.objects.get(name='top-run')
        values = {
            'project': run.project_id,
            'ml_model': run.ml_model_id,
            'name': run.name,
            'optimizer': run.optimizer,
            'learning_rate': run.learning_rate,
            'batch_size': run.batch_size,
            'epochs': run.epochs,
            'accuracy': 92.0,
            'loss': run.loss,
            'notes': run.notes,
        }

        response = self.client.post(reverse('admin:tracker_toprun_change', args=[run.pk]), values)

        self.assertEqual(response.status_code, 302, getattr(response, 'context', None))
        run.project.refresh_from_db()
        self.assertEqual(run.project.best_accuracy, 92.0)

    def test_the_ordinary_run_section_lists_everything(self):
        response = self.client.get(reverse('admin:tracker_run_changelist'))

        self.assertContains(response, 'top-run')
        self.assertContains(response, 'ordinary-run')

    def test_top_runs_cannot_be_added_from_the_proxy_section(self):
        self.assertEqual(self.client.get(reverse('admin:tracker_toprun_add')).status_code, 403)

    def test_the_timestamps_are_shown_but_not_editable(self):
        run = Run.objects.get(name='top-run')

        response = self.client.get(reverse('admin:tracker_run_change', args=[run.pk]))

        self.assertContains(response, 'Created at')
        self.assertContains(response, 'Updated at')
        self.assertNotContains(response, 'name="updated_at"')


class MultiTableInheritanceTests(TestCase):
    """ImageDataset has its own table, linked one-to-one to its Dataset row."""

    def make_images(self, **overrides):
        values = {
            'slug': 'digits',
            'name': 'Handwritten digits',
            'source': 'scikit-learn',
            'task': 'Recognise digits.',
            'samples': 1797,
            'features': 64,
            'classes': 10,
            'image_width': 8,
            'image_height': 8,
        }
        values.update(overrides)
        return ImageDataset.objects.create(**values)

    def test_creating_a_child_creates_both_rows(self):
        self.make_images()

        self.assertEqual(Dataset.objects.count(), 1)
        self.assertEqual(ImageDataset.objects.count(), 1)

    def test_each_model_has_its_own_table(self):
        self.assertEqual(Dataset._meta.db_table, 'tracker_dataset')
        self.assertEqual(ImageDataset._meta.db_table, 'tracker_imagedataset')
        self.assertIn(Dataset, ImageDataset._meta.parents)

    def test_the_child_inherits_the_parents_fields_and_methods(self):
        images = self.make_images()

        self.assertEqual(images.name, 'Handwritten digits')
        self.assertEqual(str(images), 'Handwritten digits')
        self.assertEqual(images.get_absolute_url(), '/datasets/digits/')
        self.assertEqual(ImageDataset.objects.get(name='Handwritten digits'), images)

    def test_the_child_adds_its_own_fields_and_properties(self):
        images = self.make_images(image_width=28, image_height=28)

        self.assertEqual(images.pixels, 784)

    def test_the_parent_reaches_its_child_through_the_reverse_link(self):
        self.make_images()

        parent = Dataset.objects.get(slug='digits')

        self.assertEqual(parent.imagedataset.image_width, 8)
        self.assertEqual(parent.image_size, (8, 8))

    def test_a_plain_dataset_has_no_image_size(self):
        plain = make_dataset(slug='breast-cancer', name='Breast cancer diagnosis', classes=2)

        self.assertIsNone(plain.image_size)
        # Reading the reverse link of a dataset that has no child row raises an error.
        with self.assertRaises(ImageDataset.DoesNotExist):
            _ = plain.imagedataset

    def test_datasets_can_be_filtered_by_whether_they_have_a_child(self):
        self.make_images()
        make_dataset(slug='breast-cancer', name='Breast cancer diagnosis', classes=2)

        with_images = Dataset.objects.filter(imagedataset__isnull=False)
        without_images = Dataset.objects.filter(imagedataset__isnull=True)

        self.assertEqual([dataset.slug for dataset in with_images], ['digits'])
        self.assertEqual([dataset.slug for dataset in without_images], ['breast-cancer'])

    def test_deleting_the_parent_deletes_the_child(self):
        self.make_images()

        Dataset.objects.get(slug='digits').delete()

        self.assertEqual(ImageDataset.objects.count(), 0)

    def test_a_project_points_at_the_parent_table(self):
        images = self.make_images()
        project = make_project(dataset=images)

        reloaded = Project.objects.get(pk=project.pk)

        self.assertEqual(type(reloaded.dataset), Dataset)
        self.assertEqual(reloaded.dataset.image_size, (8, 8))

    def test_the_dataset_page_shows_the_image_size_only_for_image_datasets(self):
        self.make_images()
        make_dataset(slug='breast-cancer', name='Breast cancer diagnosis', classes=2)

        images = self.client.get(reverse('tracker:dataset_detail', args=['digits']))
        table = self.client.get(reverse('tracker:dataset_detail', args=['breast-cancer']))

        self.assertContains(images, 'Images: 8×8 pixels')
        self.assertContains(table, 'A table of numbers')
        self.assertNotContains(table, 'Images:')


class DigitsMigrationTests(TransactionTestCase):
    """The data migration that gives an existing digits dataset its image size."""

    before = [('tracker', '0002_imagedataset_toprun_project_updated_at_and_more')]
    after = [('tracker', '0003_digits_is_an_image_dataset')]

    def migrate_to(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def tearDown(self):
        # Leave the test database fully migrated for whatever runs next.
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def make_plain_dataset(self, apps, slug, classes):
        return apps.get_model('tracker', 'Dataset').objects.create(
            slug=slug,
            name=slug,
            source='scikit-learn',
            task='A task.',
            samples=100,
            features=10,
            classes=classes,
        )

    def test_existing_projects_and_runs_keep_their_creation_time_as_last_updated(self):
        old_apps = self.migrate_to([('tracker', '0001_initial')])
        # The user table is not part of this rollback, so the current model creates the user.
        owner = User.objects.create_user(username='old-owner')
        dataset = self.make_plain_dataset(old_apps, 'digits', 10)
        project = old_apps.get_model('tracker', 'Project').objects.create(
            owner_id=owner.pk, dataset=dataset, name='Old project'
        )
        model = old_apps.get_model('tracker', 'MLModel').objects.create(
            name='MLP 32', hidden_layers='32'
        )
        long_ago = timezone.now() - timedelta(days=30)
        old_apps.get_model('tracker', 'Run').objects.create(
            project=project,
            ml_model=model,
            name='old-run',
            optimizer='adam',
            learning_rate=0.01,
            batch_size=32,
            epochs=5,
            accuracy=90.0,
        )
        for name in ('Project', 'Run'):
            old_apps.get_model('tracker', name).objects.update(created_at=long_ago)

        new_apps = self.migrate_to(self.after)

        for name in ('Project', 'Run'):
            with self.subTest(model=name):
                row = new_apps.get_model('tracker', name).objects.get()
                self.assertEqual(row.updated_at, row.created_at)
                self.assertEqual(row.created_at, long_ago)

    def test_an_existing_digits_dataset_gets_an_8_by_8_image_size(self):
        old_apps = self.migrate_to(self.before)
        self.make_plain_dataset(old_apps, 'digits', 10)
        self.make_plain_dataset(old_apps, 'breast-cancer', 2)

        new_apps = self.migrate_to(self.after)

        ImageDatasetOld = new_apps.get_model('tracker', 'ImageDataset')
        child = ImageDatasetOld.objects.get(slug='digits')
        self.assertEqual((child.image_width, child.image_height), (8, 8))
        # The parent row is untouched, and the other dataset gets no child row.
        self.assertEqual(
            new_apps.get_model('tracker', 'Dataset').objects.get(slug='digits').samples, 100
        )
        self.assertFalse(ImageDatasetOld.objects.filter(slug='breast-cancer').exists())

    def test_running_it_on_an_empty_database_does_nothing(self):
        self.migrate_to(self.before)

        new_apps = self.migrate_to(self.after)

        self.assertEqual(new_apps.get_model('tracker', 'ImageDataset').objects.count(), 0)

    def test_running_it_twice_does_not_add_a_second_child_row(self):
        old_apps = self.migrate_to(self.before)
        self.make_plain_dataset(old_apps, 'digits', 10)
        new_apps = self.migrate_to(self.after)
        module = importlib.import_module('tracker.migrations.0003_digits_is_an_image_dataset')

        module.attach_image_size_to_digits(new_apps, None)

        self.assertEqual(new_apps.get_model('tracker', 'ImageDataset').objects.count(), 1)


class ModelValidatorTests(TestCase):
    """Rules on the model are followed by every code path that validates it."""

    def setUp(self):
        self.project = make_project()

    def test_the_learning_rate_validator_allows_only_values_above_zero_up_to_one(self):
        for value, valid in [(0, False), (-0.5, False), (1.5, False), (1, True), (0.001, True)]:
            with self.subTest(learning_rate=value):
                run = Run(**duplicate_run_values(self.project, 'x', learning_rate=value))
                try:
                    run.full_clean()
                except ValidationError as error:
                    self.assertFalse(valid)
                    self.assertIn('learning_rate', error.message_dict)
                else:
                    self.assertTrue(valid)

    def test_the_run_name_validator_rejects_spaces_with_a_code(self):
        run = Run(**duplicate_run_values(self.project, 'has spaces'))

        with self.assertRaises(ValidationError) as caught:
            run.full_clean()

        error = caught.exception.error_dict['name'][0]
        self.assertEqual(error.code, 'spaces_in_name')
        self.assertIn('Use dashes instead of spaces', error.message)

    def test_the_batch_size_cannot_be_larger_than_the_number_of_samples(self):
        samples = self.project.dataset.samples
        run = Run(**duplicate_run_values(self.project, 'big-batch', batch_size=samples + 1))

        with self.assertRaises(ValidationError) as caught:
            run.full_clean()

        # The error is attached to the field, so forms and the admin show it there.
        self.assertIn('batch_size', caught.exception.message_dict)
        self.assertIn(str(samples), caught.exception.message_dict['batch_size'][0])

    def test_a_batch_size_equal_to_the_number_of_samples_is_fine(self):
        run = Run(
            **duplicate_run_values(
                self.project, 'whole-dataset', batch_size=self.project.dataset.samples
            )
        )

        run.full_clean()

    def test_the_batch_size_rule_is_skipped_when_there_is_no_project_yet(self):
        run = Run(**duplicate_run_values(self.project, 'x'))
        run.project = None

        with self.assertRaises(ValidationError) as caught:
            run.full_clean()

        self.assertIn('project', caught.exception.message_dict)
        self.assertNotIn('batch_size', caught.exception.message_dict)

    def test_the_model_rules_apply_to_the_form_without_any_form_code(self):
        user = self.project.owner
        data = {
            'project': self.project.pk,
            'ml_model': duplicate_run_values(self.project, 'x')['ml_model'].pk,
            'name': 'big-batch',
            'optimizer': 'adam',
            'learning_rate': '0.01',
            'batch_size': str(self.project.dataset.samples + 5),
            'epochs': '10',
            'accuracy': '90',
        }

        form = RunForm(data, user=user)

        self.assertFalse(form.is_valid())
        self.assertIn('larger than the number of samples', form.errors['batch_size'][0])

    def test_an_image_dataset_needs_one_feature_per_pixel(self):
        wrong = ImageDataset(
            slug='d',
            name='D',
            source='s',
            task='t',
            samples=10,
            features=63,
            classes=10,
            image_width=8,
            image_height=8,
        )
        right = ImageDataset(
            slug='e',
            name='E',
            source='s',
            task='t',
            samples=10,
            features=64,
            classes=10,
            image_width=8,
            image_height=8,
        )

        with self.assertRaises(ValidationError) as caught:
            wrong.full_clean()
        right.full_clean()

        self.assertIn('features', caught.exception.message_dict)
        self.assertIn('8x8 images have 64 features', caught.exception.message_dict['features'][0])


class DatabaseConstraintTests(TestCase):
    """The same rules, enforced by the database even when validation is skipped."""

    def setUp(self):
        self.project = make_project()

    def insert_without_validation(self, name='sneaky', **overrides):
        # bulk_create() does not call save() or full_clean().
        Run.objects.bulk_create([Run(**duplicate_run_values(self.project, name, **overrides))])

    def test_the_database_rejects_bad_values_that_skip_validation(self):
        bad_values = {
            'accuracy over 100': {'accuracy': 150},
            'negative accuracy': {'accuracy': -1},
            'learning rate of zero': {'learning_rate': 0},
            'learning rate above one': {'learning_rate': 2},
            'batch size of zero': {'batch_size': 0},
            'zero epochs': {'epochs': 0},
            'negative loss': {'loss': -0.5},
        }
        for reason, overrides in bad_values.items():
            with self.subTest(reason), self.assertRaises(IntegrityError), transaction.atomic():
                self.insert_without_validation(**overrides)

        self.assertEqual(Run.objects.count(), 0)

    def test_good_values_and_a_missing_loss_pass(self):
        self.insert_without_validation(loss=None)
        self.insert_without_validation(name='sneaky-2', accuracy=100, loss=0, learning_rate=1)

        self.assertEqual(Run.objects.count(), 2)

    def test_a_constraint_can_validate_an_object_with_its_friendly_message(self):
        # The field validators catch these values first when full_clean() runs, so the
        # constraint is asked directly. Its message is what violation_error_message sets.
        constraint = next(c for c in Run._meta.constraints if c.name == 'run_loss_not_negative')
        run = Run(**duplicate_run_values(self.project, 'x', loss=-0.5))

        with self.assertRaises(ValidationError) as caught:
            constraint.validate(Run, run)

        self.assertEqual(caught.exception.messages, ['The loss cannot be negative.'])

    def test_a_constraint_accepts_a_good_object(self):
        constraint = next(c for c in Run._meta.constraints if c.name == 'run_loss_not_negative')

        constraint.validate(Run, Run(**duplicate_run_values(self.project, 'x', loss=0.1)))
        constraint.validate(Run, Run(**duplicate_run_values(self.project, 'y', loss=None)))


class RunSaveTests(TestCase):
    """Run.save() tidies the name and validates before it saves."""

    def setUp(self):
        self.project = make_project()

    def test_save_validates_every_time(self):
        with self.assertRaises(ValidationError):
            Run.objects.create(**duplicate_run_values(self.project, 'x', accuracy=150))

        self.assertEqual(Run.objects.count(), 0)

    def test_save_removes_spaces_at_the_ends_of_the_name_before_validating(self):
        run = Run.objects.create(**duplicate_run_values(self.project, '  tidy-name  '))

        self.assertEqual(run.name, 'tidy-name')
        self.assertTrue(Run.objects.filter(name='tidy-name').exists())

    def test_a_name_with_spaces_inside_is_still_rejected(self):
        with self.assertRaises(ValidationError):
            Run.objects.create(**duplicate_run_values(self.project, 'two words'))

    def test_a_name_of_only_spaces_is_rejected_as_blank(self):
        with self.assertRaises(ValidationError) as caught:
            Run.objects.create(**duplicate_run_values(self.project, '   '))

        self.assertIn('name', caught.exception.message_dict)

    def test_updating_a_valid_run_still_works(self):
        run = make_run(self.project, name='keep', accuracy=90)

        run.accuracy = 95
        run.save()
        run.refresh_from_db()

        self.assertEqual(run.accuracy, 95)

    def test_bulk_create_skips_save_and_its_validation(self):
        # Nothing checks the name here, which is why the database constraints matter.
        Run.objects.bulk_create([Run(**duplicate_run_values(self.project, ' padded '))])

        self.assertTrue(Run.objects.filter(name=' padded ').exists())

    def test_save_works_through_the_proxy_model_too(self):
        run = TopRun.objects.create(**duplicate_run_values(self.project, 'via-proxy', accuracy=99))

        self.assertEqual(Run.objects.get(name='via-proxy').pk, run.pk)
        with self.assertRaises(ValidationError):
            TopRun.objects.create(**duplicate_run_values(self.project, 'bad', accuracy=999))


class DatasetSlugTests(TestCase):
    """Dataset.save() builds the slug from the name when there is none."""

    def test_a_long_name_gives_a_slug_that_fits_and_passes_validation(self):
        long_name = 'A dataset with a really long descriptive name ' * 2  # 94 characters
        first = self.make(long_name)
        second = self.make(long_name)

        for dataset in (first, second):
            with self.subTest(slug=dataset.slug):
                self.assertLessEqual(len(dataset.slug), 50)
                dataset.full_clean()
        self.assertNotEqual(first.slug, second.slug)
        self.assertTrue(second.slug.endswith('-2'))

    def make(self, name, slug='', **overrides):
        values = {
            'name': name,
            'slug': slug,
            'source': 's',
            'task': 't',
            'samples': 10,
            'features': 2,
            'classes': 2,
        }
        values.update(overrides)
        return Dataset.objects.create(**values)

    def test_a_blank_slug_is_built_from_the_name(self):
        self.assertEqual(self.make('Handwritten digits').slug, 'handwritten-digits')

    def test_a_slug_that_is_given_is_kept(self):
        self.assertEqual(self.make('Handwritten digits', slug='my-own-slug').slug, 'my-own-slug')

    def test_a_taken_slug_gets_a_number(self):
        first = self.make('Digits')
        second = self.make('Digits')
        third = self.make('digits')

        self.assertEqual([first.slug, second.slug, third.slug], ['digits', 'digits-2', 'digits-3'])

    def test_saving_again_does_not_change_the_slug(self):
        dataset = self.make('Digits')

        dataset.name = 'Handwritten digits'
        dataset.save()
        dataset.refresh_from_db()

        self.assertEqual(dataset.slug, 'digits')

    def test_a_name_with_no_letters_still_gets_a_slug(self):
        self.assertEqual(self.make('!!!').slug, 'dataset')

    def test_the_child_model_uses_the_same_save(self):
        images = ImageDataset.objects.create(
            name='Tiny images',
            source='s',
            task='t',
            samples=10,
            features=4,
            classes=2,
            image_width=2,
            image_height=2,
        )

        self.assertEqual(images.slug, 'tiny-images')
        self.assertEqual(Dataset.objects.get(slug='tiny-images').image_size, (2, 2))


class ProjectSummarySignalTests(TestCase):
    """Saving and deleting runs keeps run_count and best_accuracy on the project right."""

    def setUp(self):
        self.project = make_project()

    def summary(self, project=None):
        project = project or self.project
        project.refresh_from_db()
        return project.run_count, project.best_accuracy

    def test_a_new_project_has_an_empty_summary(self):
        self.assertEqual(self.summary(), (0, None))

    def test_creating_runs_updates_the_count_and_the_best_accuracy(self):
        make_run(self.project, name='a', accuracy=90)
        self.assertEqual(self.summary(), (1, 90))

        make_run(self.project, name='b', accuracy=97.5)
        make_run(self.project, name='c', accuracy=80)

        self.assertEqual(self.summary(), (3, 97.5))

    def test_changing_a_runs_accuracy_updates_the_best(self):
        run = make_run(self.project, name='a', accuracy=90)
        make_run(self.project, name='b', accuracy=95)

        run.accuracy = 99
        run.save()

        self.assertEqual(self.summary(), (2, 99))

    def test_lowering_the_best_run_lowers_the_best_accuracy(self):
        best = make_run(self.project, name='a', accuracy=99)
        make_run(self.project, name='b', accuracy=95)

        best.accuracy = 50
        best.save()

        self.assertEqual(self.summary(), (2, 95))

    def test_deleting_a_run_updates_the_summary(self):
        best = make_run(self.project, name='a', accuracy=99)
        make_run(self.project, name='b', accuracy=95)

        best.delete()

        self.assertEqual(self.summary(), (1, 95))

    def test_deleting_the_last_run_resets_the_summary(self):
        run = make_run(self.project, name='a', accuracy=99)

        run.delete()

        self.assertEqual(self.summary(), (0, None))

    def test_moving_a_run_updates_both_projects(self):
        other = make_project(owner=self.project.owner, dataset=self.project.dataset, name='Other')
        run = make_run(self.project, name='a', accuracy=99)
        make_run(self.project, name='b', accuracy=90)
        self.assertEqual(self.summary(), (2, 99))

        run.project = other
        run.save()

        # pre_save remembered the old project, so it is refreshed as well as the new one.
        self.assertEqual(self.summary(), (1, 90))
        self.assertEqual(self.summary(other), (1, 99))

    def test_lowering_a_run_through_the_top_run_proxy_updates_the_summary(self):
        run = make_run(self.project, name='a', accuracy=99)
        make_run(self.project, name='b', accuracy=95)
        top = TopRun.objects.get(pk=run.pk)

        top.accuracy = 90
        top.save()

        self.assertEqual(self.summary(), (2, 95))

    def test_deleting_a_run_through_the_top_run_proxy_updates_the_summary(self):
        run = make_run(self.project, name='a', accuracy=99)
        make_run(self.project, name='b', accuracy=95)

        TopRun.objects.get(pk=run.pk).delete()

        self.assertEqual(self.summary(), (1, 95))

    def test_moving_a_run_through_the_top_run_proxy_updates_both_projects(self):
        other = make_project(owner=self.project.owner, dataset=self.project.dataset, name='Other')
        run = make_run(self.project, name='a', accuracy=99)
        top = TopRun.objects.get(pk=run.pk)

        top.project = other
        top.save()

        self.assertEqual(self.summary(), (0, None))
        self.assertEqual(self.summary(other), (1, 99))

    def test_deleting_a_project_with_runs_does_not_fail(self):
        make_run(self.project, name='a')
        make_run(self.project, name='b')

        self.project.delete()

        self.assertEqual(Run.objects.count(), 0)

    def test_deleting_runs_through_a_queryset_still_sends_the_signal(self):
        make_run(self.project, name='a', accuracy=90)
        make_run(self.project, name='b', accuracy=95)

        Run.objects.filter(name='b').delete()

        self.assertEqual(self.summary(), (1, 90))

    def test_the_summary_refresh_does_not_change_the_projects_updated_at(self):
        before = Project.objects.get(pk=self.project.pk).updated_at

        make_run(self.project, name='a')

        self.assertEqual(Project.objects.get(pk=self.project.pk).updated_at, before)

    def test_bulk_create_sends_no_signals_so_the_summary_goes_stale(self):
        Run.objects.bulk_create([Run(**duplicate_run_values(self.project, 'bulk-1', accuracy=96))])

        self.assertEqual(self.summary(), (0, None))

        Project.refresh_summary(self.project.pk)

        self.assertEqual(self.summary(), (1, 96))

    def test_queryset_update_sends_no_signals_either(self):
        make_run(self.project, name='a', accuracy=90)

        Run.objects.filter(name='a').update(accuracy=99)

        self.assertEqual(self.summary(), (1, 90))

    def test_refreshing_a_project_that_does_not_exist_does_nothing(self):
        Project.refresh_summary(999999)

    def test_fixture_loading_is_ignored(self):
        run = make_run(self.project, name='a', accuracy=90)
        Run.objects.filter(pk=run.pk).update(accuracy=99)

        # raw=True is what Django passes while it loads a fixture.
        signals.refresh_summary_after_save(sender=Run, instance=run, created=False, raw=True)
        self.assertEqual(self.summary(), (1, 90))

        signals.refresh_summary_after_save(sender=Run, instance=run, created=False, raw=False)
        self.assertEqual(self.summary(), (1, 99))

    def test_pre_save_remembers_the_previous_project(self):
        other = make_project(owner=self.project.owner, dataset=self.project.dataset, name='Other')
        run = make_run(self.project, name='a')

        run.project = other
        signals.remember_previous_project(sender=Run, instance=run, raw=False)

        self.assertEqual(run._previous_project_id, self.project.pk)

    def test_pre_save_remembers_nothing_for_a_new_run(self):
        run = Run(**duplicate_run_values(self.project, 'new'))

        signals.remember_previous_project(sender=Run, instance=run, raw=False)

        self.assertIsNone(run._previous_project_id)


class SignalRegistrationTests(TestCase):
    def test_the_receivers_are_connected_to_the_run_model(self):
        self.assertTrue(pre_save.has_listeners(Run))
        self.assertTrue(post_save.has_listeners(Run))
        self.assertTrue(post_delete.has_listeners(Run))

    def test_the_receivers_are_connected_to_every_proxy_of_run_too(self):
        proxies = [
            model
            for model in apps.get_app_config('tracker').get_models()
            if model._meta.proxy and issubclass(model, Run)
        ]

        self.assertIn(TopRun, proxies)
        for model in proxies:
            for signal in (pre_save, post_save, post_delete):
                with self.subTest(model=model.__name__, signal=signal):
                    self.assertTrue(signal.has_listeners(model))

    def test_a_run_save_refreshes_the_summary_once_not_once_per_model(self):
        project = make_project()

        with patch.object(Project, 'refresh_summary') as refresh:
            make_run(project, name='a', accuracy=90)

        refresh.assert_called_once_with(project.pk)

    def test_receivers_can_be_disconnected_which_shows_the_model_does_not_depend_on_them(self):
        project = make_project()
        post_save.disconnect(
            sender=Run, dispatch_uid=signals.dispatch_uid('refresh_summary_after_save', Run)
        )
        try:
            make_run(project, name='quiet', accuracy=90)
            project.refresh_from_db()
            self.assertEqual(project.run_count, 0)
        finally:
            post_save.connect(
                signals.refresh_summary_after_save,
                sender=Run,
                dispatch_uid=signals.dispatch_uid('refresh_summary_after_save', Run),
            )

        make_run(project, name='loud', accuracy=95)
        project.refresh_from_db()
        self.assertEqual(project.run_count, 2)

    def test_connecting_with_the_same_dispatch_uid_twice_registers_it_once(self):
        project = make_project()
        post_save.connect(
            signals.refresh_summary_after_save,
            sender=Run,
            dispatch_uid=signals.dispatch_uid('refresh_summary_after_save', Run),
        )

        make_run(project, name='a')

        project.refresh_from_db()
        self.assertEqual(project.run_count, 1)


class ProjectSummaryPageTests(LoggedInTestCase):
    def test_the_project_list_shows_the_stored_summary_without_touching_the_runs_table(self):
        first = make_project(name='First')
        second = make_project(owner=first.owner, dataset=first.dataset, name='Second')
        make_run(first, name='a', accuracy=90)
        make_run(first, name='b', accuracy=97.5)
        make_run(second, name='c', accuracy=80)

        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(reverse('tracker:project_list'))

        # Before the summary was stored, every project cost a count and a best-run query.
        run_queries = [q['sql'] for q in queries.captured_queries if 'tracker_run' in q['sql']]
        self.assertEqual(run_queries, [])
        self.assertContains(response, '2 runs')
        self.assertContains(response, 'best 97.5%')
        self.assertContains(response, '1 run')

    def test_a_project_without_runs_shows_no_best_accuracy(self):
        make_project()

        response = self.client.get(reverse('tracker:project_list'))

        self.assertContains(response, '0 runs')
        self.assertNotContains(response, 'best')

    def test_the_summary_is_read_only_in_the_admin(self):
        project = make_project()
        make_run(project, name='a', accuracy=90)
        admin = User.objects.create_superuser(username='admin', password='a-strong-passphrase')
        self.client.force_login(admin)

        response = self.client.get(reverse('admin:tracker_project_change', args=[project.pk]))

        self.assertContains(response, 'Run count')
        self.assertNotContains(response, 'name="run_count"')


class ProjectSummaryMigrationTests(TransactionTestCase):
    """The data migration that fills the summary for projects that already have runs."""

    users = ('accounts', '0002_user_bio_user_display_name_user_institution')
    before = [('tracker', '0004_validation_and_project_summary'), users]
    after = [('tracker', '0005_backfill_project_summaries'), users]

    def migrate_to(self, targets):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(targets)
        return executor.loader.project_state(targets).apps

    def tearDown(self):
        executor = MigrationExecutor(connection)
        executor.loader.build_graph()
        executor.migrate(executor.loader.graph.leaf_nodes())

    def test_existing_projects_get_their_run_count_and_best_accuracy(self):
        old_apps = self.migrate_to(self.before)
        User = old_apps.get_model('accounts', 'User')
        Dataset = old_apps.get_model('tracker', 'Dataset')
        Project = old_apps.get_model('tracker', 'Project')
        Run = old_apps.get_model('tracker', 'Run')
        MLModel = old_apps.get_model('tracker', 'MLModel')
        owner = User.objects.create(username='maryam')
        dataset = Dataset.objects.create(
            slug='d', name='D', source='s', task='t', samples=100, features=2, classes=2
        )
        model = MLModel.objects.create(name='MLP 32', hidden_layers='32')
        full = Project.objects.create(owner=owner, dataset=dataset, name='Full')
        empty = Project.objects.create(owner=owner, dataset=dataset, name='Empty')
        for name, accuracy in [('a', 90.0), ('b', 97.5)]:
            Run.objects.create(
                project=full,
                ml_model=model,
                name=name,
                optimizer='adam',
                learning_rate=0.01,
                batch_size=32,
                epochs=10,
                accuracy=accuracy,
            )

        new_apps = self.migrate_to(self.after)

        Project = new_apps.get_model('tracker', 'Project')
        filled = Project.objects.get(pk=full.pk)
        self.assertEqual((filled.run_count, filled.best_accuracy), (2, 97.5))
        untouched = Project.objects.get(pk=empty.pk)
        self.assertEqual((untouched.run_count, untouched.best_accuracy), (0, None))


class RunQuerySetTests(TestCase):
    """Custom QuerySet methods: named filters that chain with each other and with filter()."""

    def setUp(self):
        self.maryam = User.objects.create_user(username='maryam')
        self.other = User.objects.create_user(username='other')
        self.digits = make_dataset()
        self.cancer = make_dataset(slug='breast-cancer', name='Breast cancer', samples=569)
        self.mine = make_project(owner=self.maryam, dataset=self.digits)
        self.mine_cancer = make_project(owner=self.maryam, dataset=self.cancer, name='Cancer')
        self.theirs = make_project(owner=self.other, dataset=self.digits)
        make_run(self.mine, name='my-top', accuracy=99.0)
        make_run(self.mine, name='my-exact', accuracy=TOP_ACCURACY)
        make_run(self.mine, name='my-low', accuracy=90.0)
        make_run(self.mine_cancer, name='my-cancer', accuracy=97.0)
        make_run(self.theirs, name='their-top', accuracy=99.5)

    def names(self, queryset):
        return sorted(run.name for run in queryset)

    def test_run_objects_is_a_run_manager_that_returns_run_querysets(self):
        self.assertIsInstance(Run.objects, RunManager)
        self.assertIsInstance(Run.objects.all(), RunQuerySet)
        self.assertIs(Run._default_manager, Run.objects)

    def test_for_user_returns_only_runs_in_the_users_projects(self):
        self.assertEqual(
            self.names(Run.objects.for_user(self.maryam)),
            ['my-cancer', 'my-exact', 'my-low', 'my-top'],
        )
        self.assertEqual(self.names(Run.objects.for_user(self.other)), ['their-top'])

    def test_for_user_returns_nothing_for_a_visitor_and_runs_no_query(self):
        with self.assertNumQueries(0):
            self.assertEqual(list(Run.objects.for_user(AnonymousUser())), [])

    def test_top_includes_the_threshold_itself(self):
        self.assertEqual(self.names(Run.objects.top()), ['my-exact', 'my-top', 'their-top'])

    def test_on_dataset_follows_the_project_to_its_dataset(self):
        self.assertEqual(self.names(Run.objects.on_dataset(self.cancer)), ['my-cancer'])

    def test_the_methods_chain_in_any_order(self):
        expected = ['my-exact', 'my-top']

        self.assertEqual(self.names(Run.objects.for_user(self.maryam).top()), expected)
        self.assertEqual(self.names(Run.objects.top().for_user(self.maryam)), expected)
        self.assertEqual(
            self.names(Run.objects.for_user(self.maryam).top().on_dataset(self.digits)), expected
        )

    def test_the_methods_chain_after_django_methods_too(self):
        queryset = Run.objects.filter(optimizer=Optimizer.ADAM).exclude(name='my-top').top()

        self.assertEqual(self.names(queryset), ['my-exact', 'their-top'])

    def test_a_chain_is_still_one_query(self):
        with self.assertNumQueries(1):
            list(Run.objects.for_user(self.maryam).top().on_dataset(self.digits))

    def test_related_managers_have_the_methods_too(self):
        # project.runs is built from Run's default manager, so it is a RunManager as well.
        self.assertEqual(self.names(self.mine.runs.top()), ['my-exact', 'my-top'])
        self.assertEqual(self.names(self.mine_cancer.runs.top()), [])

    def test_the_methods_keep_the_default_ordering(self):
        self.assertEqual(
            [run.name for run in Run.objects.for_user(self.maryam).top()], ['my-top', 'my-exact']
        )


class ProjectQuerySetTests(TestCase):
    def setUp(self):
        self.maryam = User.objects.create_user(username='maryam')
        self.other = User.objects.create_user(username='other')
        dataset = make_dataset()
        make_project(owner=self.maryam, dataset=dataset, name='Mine')
        make_project(owner=self.other, dataset=dataset, name='Theirs')

    def test_as_manager_gives_the_manager_the_queryset_methods(self):
        self.assertIsInstance(Project.objects.all(), ProjectQuerySet)
        self.assertEqual(
            [project.name for project in Project.objects.for_user(self.maryam)], ['Mine']
        )

    def test_a_visitor_has_no_projects(self):
        self.assertFalse(Project.objects.for_user(AnonymousUser()).exists())

    def test_the_users_related_manager_and_for_user_agree(self):
        self.assertEqual(
            list(Project.objects.for_user(self.maryam)), list(self.maryam.projects.all())
        )


class TopRunManagerTests(TestCase):
    """A manager that overrides get_queryset() changes every query made through it."""

    def setUp(self):
        project = make_project()
        self.top = make_run(project, name='top', accuracy=99.0)
        self.low = make_run(project, name='low', accuracy=90.0)

    def test_toprun_objects_is_the_filtering_manager(self):
        self.assertIsInstance(TopRun.objects, TopRunManager)
        self.assertIs(TopRun._default_manager, TopRun.objects)

    def test_all_count_and_filter_only_see_top_runs(self):
        self.assertEqual([run.name for run in TopRun.objects.all()], ['top'])
        self.assertEqual(TopRun.objects.count(), 1)
        self.assertFalse(TopRun.objects.filter(name='low').exists())

    def test_get_cannot_find_a_run_below_the_threshold(self):
        with self.assertRaises(TopRun.DoesNotExist):
            TopRun.objects.get(pk=self.low.pk)
        self.assertEqual(TopRun.objects.get(pk=self.top.pk).name, 'top')

    def test_it_still_has_the_queryset_methods(self):
        # TopRunManager is a RunManager, so for_user() and the rest still chain.
        self.assertEqual(
            [run.name for run in TopRun.objects.for_user(self.top.project.owner)], ['top']
        )

    def test_the_run_manager_is_not_affected(self):
        self.assertEqual(Run.objects.count(), 2)

    def test_a_run_that_improves_appears_through_the_manager(self):
        self.low.accuracy = 98.5
        self.low.save()

        self.assertEqual(TopRun.objects.count(), 2)


class RunListTopFilterTests(LoggedInTestCase):
    def setUp(self):
        super().setUp()
        project = make_project(owner=self.owner)
        make_run(project, name='top-run', accuracy=99.0)
        make_run(project, name='ordinary-run', accuracy=90.0)

    def test_the_top_box_shows_only_top_runs(self):
        response = self.client.get(reverse('tracker:run_list'), {'top': 'on'})

        self.assertEqual([run.name for run in response.context['runs']], ['top-run'])
        self.assertContains(response, '1 run')

    def test_without_the_box_every_run_is_listed(self):
        response = self.client.get(reverse('tracker:run_list'))

        self.assertEqual(len(response.context['runs']), 2)

    def test_the_box_shows_the_threshold_and_stays_ticked(self):
        response = self.client.get(reverse('tracker:run_list'), {'top': 'on'})

        self.assertContains(response, 'Only top runs (98% or more)')
        self.assertContains(response, 'id="id_top" checked')

    def test_the_box_combines_with_the_other_filters(self):
        response = self.client.get(reverse('tracker:run_list'), {'top': 'on', 'optimizer': 'sgd'})

        self.assertEqual(list(response.context['runs']), [])
        self.assertContains(response, 'No runs match these filters.')


def render(source, **context):
    """Render a template string with {% load runboard %} in front of it."""
    return Template('{% load runboard %}' + source).render(Context(context))


class PercentFilterTests(SimpleTestCase):
    def test_a_number_gets_one_decimal_and_a_percent_sign(self):
        self.assertEqual(render('{{ value|percent }}', value=98.666), '98.7%')

    def test_the_argument_sets_the_number_of_decimals(self):
        self.assertEqual(render('{{ value|percent:0 }}', value=98.666), '99%')
        self.assertEqual(render('{{ value|percent:2 }}', value=98.666), '98.67%')

    def test_a_missing_value_is_a_dash(self):
        self.assertEqual(render('{{ value|percent }}', value=None), '—')
        # An unknown variable is an empty string in a template, and gets the dash too.
        self.assertEqual(render('{{ nothing|percent }}'), '—')

    def test_a_value_that_is_not_a_number_does_not_break_the_page(self):
        self.assertEqual(percent('abc'), '')
        self.assertEqual(percent(97, 'x'), '')

    def test_it_is_a_plain_function_too(self):
        self.assertEqual(percent(97), '97.0%')


class NavLinkTagTests(SimpleTestCase):
    def test_the_current_section_is_marked(self):
        html = render("{% nav_link 'tracker:run_list' 'Runs' 'runs' %}", nav_section='runs')

        self.assertInHTML(
            f'<a href="/runs/" aria-current="page" class="{NAV_LINK_CLASSES}">Runs</a>', html
        )

    def test_another_section_is_not_marked(self):
        html = render("{% nav_link 'tracker:run_list' 'Runs' 'runs' %}", nav_section='home')

        self.assertNotIn('aria-current', html)
        self.assertIn('href="/runs/"', html)

    def test_a_template_without_nav_section_marks_nothing(self):
        self.assertNotIn('aria-current', render("{% nav_link 'tracker:home' 'Home' 'home' %}"))

    def test_the_label_is_escaped(self):
        html = render("{% nav_link 'tracker:home' label 'home' %}", label='<b>Home</b>')

        self.assertIn('&lt;b&gt;Home&lt;/b&gt;', html)
        self.assertNotIn('<b>', html)


class UrlWithTagTests(SimpleTestCase):
    def render_for(self, address, source):
        request = RequestFactory().get(address)
        return render(source, request=request)

    def test_it_keeps_the_other_parameters_and_sets_the_new_one(self):
        html = self.render_for('/runs/?dataset=digits&page=1', '{% url_with page=2 %}')

        self.assertEqual(html, '?dataset=digits&amp;page=2')

    def test_it_adds_a_parameter_that_was_not_there(self):
        self.assertEqual(self.render_for('/runs/', '{% url_with page=3 %}'), '?page=3')

    def test_none_removes_a_parameter(self):
        html = self.render_for('/runs/?top=on&page=4', '{% url_with page=None %}')

        self.assertEqual(html, '?top=on')

    def test_values_are_encoded_and_escaped(self):
        html = self.render_for('/runs/', "{% url_with q='a&b <c>' %}")

        # urlencode() turns & into %26 and < into %3C, so nothing can break out of the href.
        self.assertEqual(html, '?q=a%26b+%3Cc%3E')

    def test_it_uses_variables_from_the_template(self):
        request = RequestFactory().get('/runs/?optimizer=adam')
        html = render('{% url_with page=number %}', request=request, number=5)

        self.assertEqual(html, '?optimizer=adam&amp;page=5')


class AccuracyBadgeTagTests(SimpleTestCase):
    def level(self, accuracy):
        html = render('{% accuracy_badge value %}', value=accuracy)
        return re.search(r'data-level="(\w+)"', html).group(1)

    def test_the_level_depends_on_the_thresholds(self):
        self.assertEqual(self.level(TOP_ACCURACY), 'top')
        self.assertEqual(self.level(99.5), 'top')
        self.assertEqual(self.level(TOP_ACCURACY - 0.01), 'good')
        self.assertEqual(self.level(GOOD_ACCURACY), 'good')
        self.assertEqual(self.level(GOOD_ACCURACY - 0.01), 'low')
        self.assertEqual(self.level(None), 'none')

    def test_it_renders_its_own_template_with_the_formatted_value(self):
        html = render('{% accuracy_badge value %}', value=98.666)

        self.assertIn('98.7%', html)
        self.assertIn('title="Top run: 98% or more"', html)
        self.assertIn('bg-emerald-100', html)

    def test_the_badge_only_sees_the_values_the_tag_returns(self):
        # An inclusion tag renders its template with a new context, not the page's one.
        html = render('{% accuracy_badge value %}{{ level }}', value=50, level='outside')

        self.assertIn('data-level="low"', html)
        self.assertTrue(html.strip().endswith('outside'))


class TemplateLibraryTests(SimpleTestCase):
    def test_a_template_must_load_the_library_first(self):
        with self.assertRaises(TemplateSyntaxError):
            Template('{{ 97|percent }}')

        with self.assertRaises(TemplateSyntaxError):
            Template("{% nav_link 'tracker:home' 'Home' 'home' %}")

    def test_the_library_is_found_by_its_module_name(self):
        Template('{% load runboard %}')


class TemplateTagPageTests(LoggedInTestCase):
    """The tags on the real pages."""

    def setUp(self):
        super().setUp()
        self.project = make_project(owner=self.owner)
        self.top = make_run(self.project, name='top-run', accuracy=98.5)
        make_run(self.project, name='low-run', accuracy=70.0)

    def test_the_runs_table_shows_a_badge_for_each_run(self):
        response = self.client.get(reverse('tracker:run_list'))

        self.assertContains(response, 'data-level="top"', count=1)
        self.assertContains(response, 'data-level="low"', count=1)
        self.assertTemplateUsed(response, 'tracker/_accuracy_badge.html')

    def test_the_project_list_uses_the_percent_filter(self):
        response = self.client.get(reverse('tracker:project_list'))

        self.assertContains(response, 'best 98.5%')

    def test_a_run_name_is_escaped_on_the_page(self):
        make_run(self.project, name='<script>alert(1)</script>', accuracy=60.0)

        response = self.client.get(reverse('tracker:run_list'))

        self.assertNotContains(response, '<script>alert(1)</script>')
        self.assertContains(response, '&lt;script&gt;alert(1)&lt;/script&gt;')

    def test_a_project_without_runs_shows_a_dash_for_the_best_accuracy(self):
        empty = make_project(owner=self.owner, dataset=self.project.dataset, name='Empty')

        response = self.client.get(reverse('tracker:project_detail', args=[empty.pk]))

        self.assertContains(response, '—')
        self.assertNotContains(response, 'None%')


class CustomExceptionTests(SimpleTestCase):
    def test_the_exceptions_form_a_family(self):
        self.assertTrue(issubclass(RunBoardError, Exception))
        self.assertTrue(issubclass(IncompatibleRunsError, RunBoardError))
        # A broken address is Django's BadRequest, not one of RunBoard's own errors, so
        # Django answers it with a 400 and @redirect_on(RunBoardError) would not catch it.
        self.assertTrue(issubclass(InvalidComparisonRequest, BadRequest))
        self.assertFalse(issubclass(InvalidComparisonRequest, RunBoardError))

    def test_a_default_message_is_used_when_none_is_given(self):
        self.assertEqual(str(RunBoardError()), 'Something went wrong.')
        self.assertEqual(str(IncompatibleRunsError()), 'These runs cannot be compared.')
        self.assertEqual(str(IncompatibleRunsError('Not these two.')), 'Not these two.')

    def test_an_exception_can_carry_extra_details(self):
        error = IncompatibleRunsError('No.', left='a', right='b')

        self.assertEqual((error.left, error.right), ('a', 'b'))

    def test_catching_the_base_class_catches_its_subclasses(self):
        with self.assertRaises(RunBoardError):
            raise IncompatibleRunsError()


class CompareRunsFunctionTests(TestCase):
    def setUp(self):
        self.project = make_project()
        self.better = make_run(self.project, name='better', accuracy=97.0, loss=0.02)
        self.worse = make_run(self.project, name='worse', accuracy=93.0, loss=0.08)

    def rows(self, left, right):
        return {row.label: row for row in compare_runs(left, right)}

    def test_the_better_accuracy_and_loss_are_marked(self):
        rows = self.rows(self.better, self.worse)

        self.assertEqual(rows['Accuracy'].better, 'left')
        self.assertEqual(rows['Loss'].better, 'left')
        self.assertEqual(self.rows(self.worse, self.better)['Accuracy'].better, 'right')

    def test_settings_are_shown_but_not_judged(self):
        rows = self.rows(self.better, self.worse)

        self.assertEqual((rows['Epochs'].left, rows['Epochs'].right), (30, 30))
        self.assertIsNone(rows['Epochs'].better)
        self.assertIsNone(rows['Learning rate'].better)

    def test_a_tie_or_a_missing_loss_marks_nothing(self):
        self.worse.accuracy = 97.0
        self.worse.loss = None
        self.worse.save()

        rows = self.rows(self.better, self.worse)

        self.assertIsNone(rows['Accuracy'].better)
        self.assertIsNone(rows['Loss'].better)

    def test_the_same_run_twice_raises(self):
        with self.assertRaisesMessage(IncompatibleRunsError, 'Choose two different runs'):
            compare_runs(self.better, self.better)

    def test_runs_on_different_datasets_raise_with_the_details(self):
        cancer = make_dataset(slug='breast-cancer', name='Breast cancer', samples=569)
        other = make_run(
            make_project(owner=self.project.owner, dataset=cancer, name='Cancer'), name='c'
        )

        with self.assertRaises(IncompatibleRunsError) as caught:
            compare_runs(self.better, other)

        self.assertIn('Handwritten digits', str(caught.exception))
        self.assertIn('Breast cancer', str(caught.exception))
        self.assertEqual(caught.exception.left, self.better)
        self.assertEqual(caught.exception.right, other)


def with_messages(request):
    """Give a RequestFactory request what messages.error() needs."""
    request.session = {}
    request._messages = FallbackStorage(request)
    return request


class ServerTimingDecoratorTests(TestCase):
    def test_it_adds_the_header_and_keeps_the_response(self):
        @server_timing
        def view(request):
            return HttpResponse('hello')

        response = view(RequestFactory().get('/'))

        self.assertEqual(response.content, b'hello')
        self.assertRegex(response['Server-Timing'], r'^view;dur=\d+\.\d$')

    def test_a_template_response_is_timed_after_it_is_rendered(self):
        @server_timing
        def view(request):
            return TemplateResponse(request, 'tracker/about.html')

        response = view(RequestFactory().get('/'))

        self.assertFalse(response.is_rendered)
        self.assertNotIn('Server-Timing', response)
        response.render()
        self.assertRegex(response['Server-Timing'], r'^view;dur=\d+\.\d$')

    def test_the_time_includes_rendering_the_template(self):
        # A fake clock: 0 s when the view starts, 1 s when it returns, 3 s after rendering.
        clock = [0.0]

        @server_timing
        def view(request):
            response = TemplateResponse(request, 'tracker/about.html')
            # Registered before the decorator's own callback, so it runs first.
            response.add_post_render_callback(lambda rendered: clock.__setitem__(0, 3.0))
            clock[0] = 1.0
            return response

        with patch.object(decorators.time, 'perf_counter', side_effect=lambda: clock[0]):
            response = view(RequestFactory().get('/')).render()

        self.assertEqual(response['Server-Timing'], 'view;dur=3000.0')

    def test_the_run_list_header_is_sent_after_rendering(self):
        user = User.objects.create_user(username='timing-user', password='a-strong-passphrase')
        self.client.force_login(user)

        response = self.client.get(reverse('tracker:run_list'))

        self.assertTrue(response.is_rendered)
        self.assertRegex(response['Server-Timing'], r'^view;dur=\d+\.\d$')

    def test_wraps_keeps_the_views_name_and_docstring(self):
        @server_timing
        def my_view(request):
            """My docstring."""

        self.assertEqual(my_view.__name__, 'my_view')
        self.assertEqual(my_view.__doc__, 'My docstring.')


class RedirectOnDecoratorTests(SimpleTestCase):
    def view_raising(self, error):
        @redirect_on(IncompatibleRunsError, to='tracker:run_list')
        def view(request):
            if error:
                raise error
            return HttpResponse('fine')

        return view

    def test_without_an_error_the_view_answers_as_usual(self):
        response = self.view_raising(None)(RequestFactory().get('/'))

        self.assertEqual(response.content, b'fine')

    def test_a_listed_error_becomes_a_message_and_a_redirect(self):
        request = with_messages(RequestFactory().get('/'))

        response = self.view_raising(IncompatibleRunsError('Nope.'))(request)

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.url, reverse('tracker:run_list'))
        self.assertEqual([str(m) for m in get_messages(request)], ['Nope.'])

    def test_it_goes_back_to_the_previous_page_on_this_site(self):
        request = with_messages(RequestFactory().get('/', HTTP_REFERER='http://testserver/runs/5/'))

        response = self.view_raising(IncompatibleRunsError())(request)

        self.assertEqual(response.url, 'http://testserver/runs/5/')

    def test_a_previous_page_on_another_site_is_ignored(self):
        request = with_messages(RequestFactory().get('/', HTTP_REFERER='https://evil.example/'))

        response = self.view_raising(IncompatibleRunsError())(request)

        self.assertEqual(response.url, reverse('tracker:run_list'))

    def test_other_errors_are_not_caught(self):
        with self.assertRaises(ZeroDivisionError):
            self.view_raising(ZeroDivisionError())(RequestFactory().get('/'))


class RunCompareViewTests(LoggedInTestCase):
    def setUp(self):
        super().setUp()
        self.project = make_project(owner=self.owner)
        self.left = make_run(self.project, name='left-run', accuracy=97.0, loss=0.02)
        self.right = make_run(self.project, name='right-run', accuracy=93.0, loss=0.08)
        cancer = make_dataset(slug='breast-cancer', name='Breast cancer', samples=569)
        self.cancer_run = make_run(
            make_project(owner=self.owner, dataset=cancer, name='Cancer'), name='cancer-run'
        )
        stranger = User.objects.create_user(username='stranger')
        self.strangers_run = make_run(
            make_project(owner=stranger, dataset=self.project.dataset), name='their-run'
        )

    def compare(self, a, b, **extra):
        return self.client.get(reverse('tracker:run_compare'), {'a': a, 'b': b}, **extra)

    def test_two_runs_are_shown_side_by_side(self):
        response = self.compare(self.left.pk, self.right.pk)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/run_compare.html')
        self.assertContains(response, 'left-run')
        self.assertContains(response, 'right-run')
        self.assertContains(response, '97.0%')
        self.assertContains(response, 'data-better', count=2)

    def test_the_response_has_the_server_timing_header(self):
        self.assertIn('Server-Timing', self.compare(self.left.pk, self.right.pk))

    def test_a_broken_address_is_a_400(self):
        for params in [{'a': 'abc', 'b': self.right.pk}, {'a': self.left.pk}, {}]:
            with self.subTest(params=params):
                response = self.client.get(reverse('tracker:run_compare'), params)

                self.assertEqual(response.status_code, 400)
                self.assertTemplateUsed(response, '400.html')

    def test_someone_elses_run_or_a_missing_one_is_a_404(self):
        self.assertEqual(self.compare(self.left.pk, self.strangers_run.pk).status_code, 404)
        self.assertEqual(self.compare(self.left.pk, 99999).status_code, 404)

    def test_runs_on_different_datasets_go_back_with_a_message(self):
        detail = reverse('tracker:run_detail', args=[self.left.pk])

        response = self.compare(
            self.left.pk, self.cancer_run.pk, HTTP_REFERER=f'http://testserver{detail}'
        )

        self.assertRedirects(response, f'http://testserver{detail}', fetch_redirect_response=False)
        page = self.client.get(detail)
        self.assertContains(page, 'Only runs on the same dataset can be compared.')

    def test_the_same_run_twice_goes_to_the_run_list_without_a_previous_page(self):
        response = self.compare(self.left.pk, self.left.pk, follow=True)

        self.assertRedirects(response, reverse('tracker:run_list'))
        self.assertContains(response, 'Choose two different runs to compare.')

    def test_only_get_is_allowed(self):
        response = self.client.post(reverse('tracker:run_compare'))

        self.assertEqual(response.status_code, 405)

    def test_login_is_checked_before_the_method(self):
        # login_required is the outermost decorator, so it answers first.
        self.client.logout()

        response = self.client.post(reverse('tracker:run_compare'))

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('accounts:login'), response.url)

    def test_the_view_keeps_its_name_through_the_decorators(self):
        self.assertEqual(views.run_compare.__name__, 'run_compare')


class RunCompareFormTests(LoggedInTestCase):
    def test_the_run_page_offers_the_users_other_runs(self):
        project = make_project(owner=self.owner)
        run = make_run(project, name='this-run')
        make_run(project, name='other-run')
        stranger = User.objects.create_user(username='stranger')
        make_run(make_project(owner=stranger, dataset=project.dataset), name='their-run')

        response = self.client.get(reverse('tracker:run_detail', args=[run.pk]))

        self.assertEqual([r.name for r in response.context['compare_choices']], ['other-run'])
        self.assertContains(response, f'action="{reverse("tracker:run_compare")}"')
        self.assertContains(response, f'name="a" value="{run.pk}"')
        self.assertNotContains(response, 'their-run')

    def test_a_single_run_has_nothing_to_compare_with(self):
        run = make_run(make_project(owner=self.owner), name='alone')

        response = self.client.get(reverse('tracker:run_detail', args=[run.pk]))

        self.assertContains(response, 'You have no other runs to compare with.')


class ErrorPageTests(LoggedInTestCase):
    def test_the_run_list_is_timed_through_method_decorator(self):
        self.assertIn('Server-Timing', self.client.get(reverse('tracker:run_list')))

    def test_the_500_page_renders_with_no_context_at_all(self):
        html = render_to_string('500.html')

        self.assertIn('Something went wrong', html)


def load_post_run_script():
    """Import scripts/post_run.py, which is a standalone script, not part of an app."""
    path = settings.BASE_DIR / 'scripts' / 'post_run.py'
    spec = importlib.util.spec_from_file_location('post_run', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def api_run_values(**overrides):
    values = {
        'project': 'Digits baseline',
        'ml_model': 'MLP 32',
        'name': 'from-a-script',
        'optimizer': 'adam',
        'learning_rate': 0.005,
        'batch_size': 32,
        'epochs': 40,
        'accuracy': 97.25,
        'loss': 0.03,
    }
    values.update(overrides)
    return values


class RunsApiTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user(username='maryam')
        self.project = make_project(owner=self.owner)
        make_run(self.project, name='existing', accuracy=95.0)
        MLModel.objects.get_or_create(name='MLP 32', hidden_layers='32')
        self.api_key, self.raw_key = ApiKey.generate(self.owner, 'script')
        self.url = reverse('tracker:api_runs')

    def post(self, values, **extra):
        headers = {'HTTP_AUTHORIZATION': f'Bearer {self.raw_key}', **extra}
        return self.client.post(
            self.url, json.dumps(values), content_type='application/json', **headers
        )

    def test_get_lists_the_key_owners_runs(self):
        stranger = User.objects.create_user(username='stranger')
        make_run(make_project(owner=stranger, dataset=self.project.dataset), name='theirs')

        response = self.client.get(self.url, HTTP_AUTHORIZATION=f'Bearer {self.raw_key}')

        self.assertEqual(response.status_code, 200)
        runs = response.json()['runs']
        self.assertEqual([run['name'] for run in runs], ['existing'])
        self.assertEqual(runs[0]['project'], 'Digits baseline')
        self.assertTrue(runs[0]['url'].startswith('http://testserver/runs/'))

    def test_get_says_when_the_list_was_cut_at_the_limit(self):
        make_run(self.project, name='second', accuracy=90.0)
        headers = {'HTTP_AUTHORIZATION': f'Bearer {self.raw_key}'}

        with patch.object(api, 'RUN_LIST_LIMIT', 1):
            cut = self.client.get(self.url, **headers).json()
        with patch.object(api, 'RUN_LIST_LIMIT', 2):
            whole = self.client.get(self.url, **headers).json()

        self.assertEqual(
            ([run['name'] for run in cut['runs']], cut['truncated']), (['existing'], True)
        )
        self.assertEqual(cut['limit'], 1)
        self.assertEqual((len(whole['runs']), whole['truncated']), (2, False))

    def test_post_adds_a_run_and_answers_201(self):
        response = self.post(api_run_values(tags=[]))

        self.assertEqual(response.status_code, 201, response.content)
        run = Run.objects.get(name='from-a-script')
        self.assertEqual(response.json()['id'], run.pk)
        self.assertEqual(response['Location'], run.get_absolute_url())
        self.assertEqual(run.project, self.project)
        self.assertEqual(run.ml_model.name, 'MLP 32')

    def test_a_new_run_updates_the_project_summary_through_the_signals(self):
        self.post(api_run_values(accuracy=99.1))

        self.project.refresh_from_db()
        self.assertEqual(self.project.run_count, 2)
        self.assertEqual(self.project.best_accuracy, 99.1)

    def test_tags_are_given_by_name(self):
        Tag.objects.create(name='Adam')

        response = self.post(api_run_values(tags=['Adam']))

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json()['tags'], ['Adam'])

    def test_the_model_rules_apply_and_come_back_as_field_errors(self):
        response = self.post(api_run_values(batch_size=5000, learning_rate=2, ml_model='MLP 999'))

        self.assertEqual(response.status_code, 400)
        errors = response.json()['errors']
        self.assertLessEqual({'ml_model', 'learning_rate'}, set(errors))
        self.assertFalse(Run.objects.filter(name='from-a-script').exists())

    def test_the_batch_size_rule_from_the_model_is_checked(self):
        response = self.post(api_run_values(batch_size=5000))

        self.assertEqual(response.status_code, 400)
        self.assertIn('batch_size', response.json()['errors'])

    def test_someone_elses_project_is_not_a_valid_choice(self):
        stranger = User.objects.create_user(username='stranger')
        make_project(owner=stranger, dataset=self.project.dataset, name='Their project')

        response = self.post(api_run_values(project='Their project'))

        self.assertEqual(response.status_code, 400)
        self.assertIn('project', response.json()['errors'])

    def test_a_body_that_is_not_a_json_object_is_a_400(self):
        for body in ['not json', '[1, 2]']:
            with self.subTest(body=body):
                response = self.client.post(
                    self.url,
                    body,
                    content_type='application/json',
                    HTTP_AUTHORIZATION=f'Bearer {self.raw_key}',
                )

                self.assertEqual(response.status_code, 400)
                self.assertIn('error', response.json())

    def test_a_logged_in_browser_session_is_not_enough(self):
        self.client.force_login(self.owner)

        response = self.client.post(
            self.url, json.dumps(api_run_values()), content_type='application/json'
        )

        self.assertEqual(response.status_code, 401)
        self.assertFalse(Run.objects.filter(name='from-a-script').exists())

    def test_a_key_works_without_a_csrf_token(self):
        strict = Client(enforce_csrf_checks=True)

        response = strict.post(
            self.url,
            json.dumps(api_run_values()),
            content_type='application/json',
            HTTP_AUTHORIZATION=f'Bearer {self.raw_key}',
        )

        self.assertEqual(response.status_code, 201)

    def test_other_methods_are_refused(self):
        response = self.client.delete(self.url, HTTP_AUTHORIZATION=f'Bearer {self.raw_key}')

        self.assertEqual(response.status_code, 405)

    def test_the_get_list_is_a_fixed_number_of_queries(self):
        for number in range(5):
            make_run(self.project, name=f'run-{number}')

        # The key lookup, last_used_at, the user's permissions and their groups'
        # permissions (has_perm() loads both once), the runs with their project, dataset
        # and model, and the tags in one go.
        with self.assertNumQueries(6):
            self.client.get(self.url, HTTP_AUTHORIZATION=f'Bearer {self.raw_key}')


class PostRunScriptTests(SimpleTestCase):
    def setUp(self):
        self.script = load_post_run_script()

    def test_the_model_name_matches_runboards_names(self):
        self.assertEqual(self.script.model_name('64'), 'MLP 64')
        self.assertEqual(self.script.model_name('128, 64'), 'MLP 128-64')

    def test_the_payload_has_every_field_the_api_needs(self):
        args = self.script.parse_args(
            ['--project', 'Digits baseline', '--dataset', 'digits', '--hidden', '128,64']
        )

        payload = self.script.build_payload(args, {'epochs': 9, 'accuracy': 97.1, 'loss': 0.1})

        self.assertEqual(payload['name'], 'mlp-128-64-adam-lr0.001-api')
        self.assertEqual(payload['ml_model'], 'MLP 128-64')
        self.assertEqual(payload['accuracy'], 97.1)
        self.assertEqual(set(api_run_values()) - set(payload), set())

    def test_training_returns_plain_python_numbers(self):
        result = self.script.train('digits', '32', 'adam', 0.01, max_epochs=3)

        self.assertEqual(result['epochs'], 3)
        self.assertIs(type(result['accuracy']), float)
        self.assertIs(type(result['loss']), float)

    def test_an_html_error_page_is_reported_not_a_traceback(self):
        page = io.BytesIO(b'<!doctype html><title>Not found</title>')
        error = urllib.error.HTTPError('http://x/api/runs/', 404, 'Not Found', {}, page)

        with patch.object(self.script.urllib.request, 'urlopen', side_effect=error):
            status, answer = self.script.post_run('http://x/api/runs/', 'rb_key', {})

        self.assertEqual(status, 404)
        self.assertIn('Not found', answer['error'])

    def test_without_a_key_it_stops_before_training(self):
        with (
            patch.dict('os.environ', {}, clear=True),
            patch.object(self.script, 'train') as train,
            patch('sys.stderr', new_callable=StringIO) as stderr,
        ):
            code = self.script.main(['--project', 'P', '--dataset', 'digits'])

        self.assertEqual(code, 2)
        self.assertIn('RUNBOARD_API_KEY', stderr.getvalue())
        train.assert_not_called()


class PostRunScriptLiveServerTests(LiveServerTestCase):
    """The script against a real running server, over real HTTP, through the middleware."""

    def setUp(self):
        owner = User.objects.create_user(username='maryam')
        self.project = make_project(owner=owner)
        MLModel.objects.get_or_create(name='MLP 32', hidden_layers='32')
        _, self.raw_key = ApiKey.generate(owner, 'script')
        self.script = load_post_run_script()
        self.url = self.live_server_url + reverse('tracker:api_runs')

    def test_the_script_saves_a_run(self):
        status, answer = self.script.post_run(self.url, self.raw_key, api_run_values())

        self.assertEqual(status, 201, answer)
        self.assertTrue(Run.objects.filter(project=self.project, name='from-a-script').exists())

    def test_the_script_gets_the_errors_back(self):
        status, answer = self.script.post_run(self.url, 'rb_wrong', api_run_values())

        self.assertEqual(status, 401)
        self.assertIn('error', answer)

        status, answer = self.script.post_run(self.url, self.raw_key, api_run_values(epochs=0))
        self.assertEqual(status, 400)
        self.assertIn('epochs', answer['errors'])


def make_tagged_runs(project, count, start=0):
    tag, _ = Tag.objects.get_or_create(name='Adam')
    for number in range(start, start + count):
        make_run(project, name=f'run-{number:02d}', accuracy=80 + number % 20).tags.add(tag)


class WithRelatedTests(TestCase):
    def setUp(self):
        self.project = make_project()
        make_tagged_runs(self.project, 3)

    def test_everything_a_row_shows_is_loaded_up_front(self):
        runs = list(Run.objects.with_related())

        with self.assertNumQueries(0):
            shown = [
                (run.project.name, run.project.dataset.name, run.ml_model.name)
                + tuple(tag.name for tag in run.tags.all())
                for run in runs
            ]

        self.assertEqual(shown[0][1:], ('Handwritten digits', 'MLP 32', 'Adam'))

    def test_it_is_two_queries_however_many_runs(self):
        # One query with the JOINs for project, dataset and model, and one for the tags.
        with self.assertNumQueries(2):
            list(Run.objects.with_related())

        make_tagged_runs(self.project, 10, start=3)
        with self.assertNumQueries(2):
            list(Run.objects.with_related())

    def test_without_it_every_row_costs_more_queries(self):
        runs = list(Run.objects.all())

        with CaptureQueriesContext(connection) as queries:
            shown = [(run.project.name, run.ml_model.name) for run in runs]

        # One query for each run's project and one for its model.
        self.assertEqual(len(shown), 3)
        self.assertEqual(len(queries), 2 * len(runs))

    def test_select_related_is_a_join_and_prefetch_related_is_a_second_query(self):
        with CaptureQueriesContext(connection) as queries:
            list(Run.objects.with_related())

        first, second = (q['sql'] for q in queries.captured_queries)
        self.assertIn('JOIN "tracker_project"', first)
        self.assertIn('JOIN "tracker_mlmodel"', first)
        self.assertIn('tracker_run_tags', second)

    def test_it_chains_with_the_other_methods(self):
        self.assertEqual(
            Run.objects.for_user(self.project.owner).top().with_related().count(),
            Run.objects.for_user(self.project.owner).top().count(),
        )


class PageQueryCountTests(LoggedInTestCase):
    """A page's number of queries should not grow with the number of rows it shows."""

    def setUp(self):
        super().setUp()
        self.project = make_project(owner=self.owner)
        make_tagged_runs(self.project, 2)

    def queries_for(self, url):
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return len(queries)

    def assert_constant(self, url, add_rows):
        before = self.queries_for(url)
        add_rows()
        self.assertEqual(self.queries_for(url), before)

    def test_the_runs_page(self):
        self.assert_constant(
            reverse('tracker:run_list'), lambda: make_tagged_runs(self.project, 6, start=2)
        )

    def test_a_project_page(self):
        self.assert_constant(
            reverse('tracker:project_detail', args=[self.project.pk]),
            lambda: make_tagged_runs(self.project, 6, start=2),
        )

    def test_a_dataset_page(self):
        self.assert_constant(
            reverse('tracker:dataset_detail', args=[self.project.dataset.slug]),
            lambda: make_tagged_runs(self.project, 6, start=2),
        )

    def test_the_projects_page(self):
        def add_projects():
            for number in range(4):
                make_project(owner=self.owner, dataset=self.project.dataset, name=f'P{number}')

        self.assert_constant(reverse('tracker:project_list'), add_projects)

    def test_the_runs_table_shows_the_tags(self):
        response = self.client.get(reverse('tracker:run_list'))

        self.assertContains(response, '>Adam</span>', count=2)


class RefreshSummaryAggregateTests(TestCase):
    def test_refresh_summary_is_one_aggregate_query_and_one_update(self):
        project = make_project()
        make_run(project, name='a', accuracy=91.0)
        make_run(project, name='b', accuracy=96.0)

        with CaptureQueriesContext(connection) as queries:
            Project.refresh_summary(project.pk)

        sql = [q['sql'] for q in queries.captured_queries]
        self.assertEqual(len(sql), 2)
        self.assertIn('COUNT(', sql[0])
        self.assertIn('MAX(', sql[0])
        self.assertTrue(sql[1].startswith('UPDATE'))
        project.refresh_from_db()
        self.assertEqual((project.run_count, project.best_accuracy), (2, 96.0))


class RefreshSummariesCommandTests(TestCase):
    def setUp(self):
        self.project = make_project()
        self.empty = make_project(owner=self.project.owner, dataset=self.project.dataset, name='E')
        make_run(self.project, name='signalled', accuracy=90.0)

    def run_command(self):
        out = StringIO()
        call_command('refresh_summaries', stdout=out)
        return out.getvalue()

    def test_it_fixes_a_summary_left_stale_by_bulk_create(self):
        Run.objects.bulk_create([Run(**duplicate_run_values(self.project, 'bulk', accuracy=99.0))])
        self.project.refresh_from_db()
        self.assertEqual(self.project.run_count, 1)

        output = self.run_command()

        self.assertIn('Checked 2 projects, fixed 1.', output)
        self.project.refresh_from_db()
        self.assertEqual((self.project.run_count, self.project.best_accuracy), (2, 99.0))
        self.empty.refresh_from_db()
        self.assertEqual((self.empty.run_count, self.empty.best_accuracy), (0, None))

    def test_nothing_to_fix(self):
        self.assertIn('Checked 2 projects, fixed 0.', self.run_command())

    def test_all_the_stale_projects_are_saved_with_one_bulk_update(self):
        Project.objects.update(run_count=50)

        with patch.object(
            Project.objects, 'bulk_update', wraps=Project.objects.bulk_update
        ) as bulk_update:
            self.run_command()

        bulk_update.assert_called_once()
        stale, fields = bulk_update.call_args.args
        self.assertEqual(len(stale), 2)
        self.assertEqual(fields, ['run_count', 'best_accuracy'])

    def test_the_number_of_queries_does_not_grow_with_the_projects(self):
        Project.objects.update(run_count=50)
        with CaptureQueriesContext(connection) as few:
            self.run_command()

        for number in range(5):
            make_project(owner=self.project.owner, dataset=self.project.dataset, name=f'P{number}')
        Project.objects.update(run_count=50)
        with CaptureQueriesContext(connection) as many:
            self.run_command()

        self.assertEqual(len(many), len(few))


class TrainRunsBulkTests(TestCase):
    """The training command saves its runs with bulk_create() (quick settings, real training)."""

    def setUp(self):
        self.owner = User.objects.create_user(username='maryam')

    def train(self):
        call_command('train_runs', username='maryam', quick=True, stdout=StringIO())

    def test_each_datasets_runs_are_inserted_with_one_bulk_create(self):
        with patch.object(Run.objects, 'bulk_create', wraps=Run.objects.bulk_create) as bulk:
            self.train()

        self.assertEqual(bulk.call_count, 2)
        self.assertEqual([len(call.args[0]) for call in bulk.call_args_list], [2, 2])

    def test_runs_are_not_saved_without_their_tags(self):
        with (
            patch.object(
                Run.tags.through.objects, 'bulk_create', side_effect=RuntimeError('database gone')
            ),
            self.assertRaises(RuntimeError),
        ):
            self.train()

        self.assertFalse(Run.objects.exists())

    def test_the_summaries_are_right_although_bulk_create_sends_no_signals(self):
        self.train()

        for project in Project.objects.all():
            with self.subTest(project=project.name):
                runs = project.runs.all()
                self.assertEqual(project.run_count, runs.count())
                self.assertEqual(project.best_accuracy, max(run.accuracy for run in runs))

    def test_update_or_create_puts_the_dataset_facts_back(self):
        self.train()
        Dataset.objects.filter(slug='digits').update(task='Edited by hand.', samples=1)

        self.train()

        digits = Dataset.objects.get(slug='digits')
        self.assertEqual(digits.samples, 1797)
        self.assertIn('Recognise which digit', digits.task)
        self.assertEqual(Dataset.objects.count(), 2)


def change_celery_settings(**values):
    """Change Celery settings, and return a function that puts the old values back.

    The Celery app read its settings from Django with the CELERY_ namespace, so it keeps
    them under their Django names (CELERY_TASK_ALWAYS_EAGER). Once a setting has been read,
    Celery may also hold it under its own name (task_always_eager), so both are changed.
    Otherwise a broker set in .env would win over the one a test asks for.
    """
    both = {}
    for name, value in values.items():
        both[name] = value
        both[name.removeprefix('CELERY_').lower()] = value
    previous = {name: celery_app.conf.get(name) for name in both}
    celery_app.conf.update(both)
    # Celery reads the CELERY_BROKER_URL environment variable before its own settings.
    env_patch = patch.dict(os.environ)
    env_patch.start()
    if 'CELERY_BROKER_URL' in values:
        os.environ['CELERY_BROKER_URL'] = values['CELERY_BROKER_URL']
    drop_celery_connections()

    def restore():
        celery_app.conf.update(previous)
        env_patch.stop()
        drop_celery_connections()

    return restore


def drop_celery_connections():
    """Close the pooled broker connections, so the next one uses the current broker setting.

    kombu keeps the pools in a registry shared by the whole process, so closing one pool
    alone leaves a closed pool for the next caller. pools.reset() closes and forgets them
    all. The app's own references are private attributes; Celery makes new ones when needed.
    """
    kombu_pools.reset()
    celery_app._pool = None
    celery_app.amqp._producer_pool = None


def make_job(project, **overrides):
    values = {
        'project': project,
        'ml_model': MLModel.objects.get_or_create(name='MLP 32', hidden_layers='32')[0],
        'optimizer': Optimizer.ADAM,
        'learning_rate': 0.01,
        'max_epochs': 5,
    }
    values.update(overrides)
    return TrainingJob.objects.create(**values)


class TrainingModuleTests(SimpleTestCase):
    def test_an_unknown_dataset_has_no_training_data(self):
        with self.assertRaisesMessage(training.NoTrainingDataError, '"imagenet"'):
            training.load('imagenet')

    def test_the_split_keeps_a_quarter_for_testing_and_scales_with_the_training_data(self):
        data_split = training.split(training.load('breast-cancer'))

        self.assertEqual((len(data_split.y_train), len(data_split.y_test)), (426, 143))
        # Scaled with the training data's statistics: mean 0 there, not on the test data.
        self.assertAlmostEqual(abs(data_split.x_train.mean()), 0, places=6)

    def test_fit_returns_plain_numbers(self):
        data_split = training.split(training.load('digits'))

        result = training.fit(data_split, (32,), 'adam', 0.01, max_epochs=3)

        self.assertEqual(result.epochs, 3)
        self.assertIs(type(result.accuracy), float)
        self.assertIs(type(result.loss), float)


class TrainingJobModelTests(TestCase):
    def setUp(self):
        self.project = make_project()

    def test_a_new_job_is_queued(self):
        job = make_job(self.project)

        self.assertEqual(job.status, TrainingJob.Status.QUEUED)
        self.assertFalse(job.is_finished)
        self.assertIsNone(job.run)

    def test_the_run_name_includes_the_job_id(self):
        job = make_job(self.project)

        self.assertEqual(job.run_name, f'mlp-32-adam-lr0.01-job{job.pk}')

    def test_for_user_only_returns_jobs_in_the_users_projects(self):
        job = make_job(self.project)
        stranger = User.objects.create_user(username='stranger')

        self.assertEqual(list(TrainingJob.objects.for_user(self.project.owner)), [job])
        self.assertEqual(list(TrainingJob.objects.for_user(stranger)), [])
        self.assertEqual(list(TrainingJob.objects.for_user(AnonymousUser())), [])

    def test_the_settings_are_validated(self):
        job = TrainingJob(
            project=self.project,
            ml_model=make_job(self.project).ml_model,
            optimizer='adam',
            learning_rate=5,
            max_epochs=0,
        )

        with self.assertRaises(ValidationError) as caught:
            job.full_clean()

        self.assertEqual(set(caught.exception.message_dict), {'learning_rate', 'max_epochs'})


class TrainRunTaskTests(TestCase):
    """The task, run in this process with apply(), as a worker would run it."""

    def setUp(self):
        self.project = make_project()

    def test_it_trains_saves_a_run_and_records_the_outcome(self):
        job = make_job(self.project)

        outcome = tasks.train_run.apply(args=[job.pk])

        self.assertEqual(outcome.result, TrainingJob.Status.SUCCEEDED)
        job.refresh_from_db()
        self.assertEqual(job.status, TrainingJob.Status.SUCCEEDED)
        self.assertEqual(job.run.name, job.run_name)
        self.assertEqual(job.run.epochs, 5)
        self.assertGreater(job.run.accuracy, 50)
        self.assertEqual(job.task_id, outcome.id)
        self.assertLessEqual(job.started_at, job.finished_at)

    def test_the_new_run_updates_the_project_through_the_signals(self):
        tasks.train_run.apply(args=[make_job(self.project).pk])

        self.project.refresh_from_db()
        self.assertEqual(self.project.run_count, 1)

    def test_a_job_that_is_not_queued_is_not_run_twice(self):
        job = make_job(self.project, status=TrainingJob.Status.SUCCEEDED)

        outcome = tasks.train_run.apply(args=[job.pk])

        self.assertEqual(outcome.result, TrainingJob.Status.SUCCEEDED)
        self.assertFalse(Run.objects.exists())

    def test_two_workers_with_the_same_message_train_the_job_once(self):
        job = make_job(self.project)
        other_worker = {'claimed': None}

        def second_worker_claims_after_the_first_query(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            # Right after this worker's first query on the job, the other worker claims it,
            # the way the task should: one conditional UPDATE.
            if other_worker['claimed'] is None and 'tracker_trainingjob' in sql:
                other_worker['claimed'] = 0  # stops this hook running for its own query
                other_worker['claimed'] = TrainingJob.objects.filter(
                    pk=job.pk, status=TrainingJob.Status.QUEUED
                ).update(status=TrainingJob.Status.RUNNING)
            return result

        with connection.execute_wrapper(second_worker_claims_after_the_first_query):
            tasks.train_run.apply(args=[job.pk])

        trained_here = Run.objects.filter(name=job.run_name).exists()
        # Exactly one of the two may own the job.
        self.assertNotEqual(bool(other_worker['claimed']), trained_here)

    def test_a_job_deleted_before_the_worker_got_it_is_skipped(self):
        job_id = make_job(self.project).pk
        TrainingJob.objects.filter(pk=job_id).delete()

        with self.assertLogs('tracker.tasks', level='WARNING'):
            outcome = tasks.train_run.apply(args=[job_id])

        self.assertEqual(outcome.result, 'missing')

    def test_a_failure_is_recorded_on_the_job(self):
        unknown = make_dataset(slug='imagenet', name='ImageNet')
        job = make_job(make_project(owner=self.project.owner, dataset=unknown, name='Other'))

        with self.assertLogs('tracker.tasks', level='ERROR'):
            outcome = tasks.train_run.apply(args=[job.pk])

        self.assertEqual(outcome.result, TrainingJob.Status.FAILED)
        job.refresh_from_db()
        self.assertIn('no training data', job.error)
        self.assertIsNotNone(job.finished_at)
        self.assertFalse(Run.objects.exists())


class StartTrainingTests(TestCase):
    def setUp(self):
        self.job = make_job(make_project())

    def test_it_puts_the_job_id_on_the_queue(self):
        with patch.object(tasks.train_run, 'delay') as delay:
            tasks.start_training(self.job.pk)

        delay.assert_called_once_with(self.job.pk)

    def test_an_unreachable_broker_fails_the_job_with_a_reason(self):
        from kombu.exceptions import OperationalError

        with (
            patch.object(tasks.train_run, 'delay', side_effect=OperationalError('refused')),
            self.assertLogs('tracker.tasks', level='ERROR'),
        ):
            tasks.start_training(self.job.pk)

        self.job.refresh_from_db()
        self.assertEqual(self.job.status, TrainingJob.Status.FAILED)
        self.assertIn('(OperationalError). Start Redis', self.job.error)

    def test_any_other_broker_problem_fails_the_job_too(self):
        # For example, the filesystem broker needs pywin32 on Windows.
        with (
            patch.object(tasks.train_run, 'delay', side_effect=ModuleNotFoundError('pywintypes')),
            self.assertLogs('tracker.tasks', level='ERROR'),
        ):
            tasks.start_training(self.job.pk)

        self.job.refresh_from_db()
        self.assertEqual(self.job.status, TrainingJob.Status.FAILED)
        self.assertIn('ModuleNotFoundError', self.job.error)


class TrainingJobViewTests(LoggedInTestCase):
    def setUp(self):
        super().setUp()
        self.project = make_project(owner=self.owner)
        self.model = MLModel.objects.get_or_create(name='MLP 32', hidden_layers='32')[0]
        self.url = reverse('tracker:training_job_create', args=[self.project.pk])

    def post_job(self, **overrides):
        data = {
            'ml_model': self.model.pk,
            'optimizer': 'adam',
            'learning_rate': 0.01,
            'max_epochs': 5,
        }
        data.update(overrides)
        return self.client.post(self.url, data)

    def test_the_form_starts_with_sensible_values(self):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['form']['max_epochs'].value(), 100)
        self.assertContains(response, self.project.dataset.name)

    def test_posting_saves_a_job_and_sends_it_after_the_commit(self):
        with (
            patch('tracker.views.start_training') as start,
            self.captureOnCommitCallbacks(execute=True) as callbacks,
        ):
            response = self.post_job()

        job = TrainingJob.objects.get()
        self.assertRedirects(response, job.get_absolute_url(), fetch_redirect_response=False)
        self.assertEqual(job.project, self.project)
        self.assertEqual(len(callbacks), 1)
        start.assert_called_once_with(job.pk)

    def test_nothing_is_sent_until_the_transaction_commits(self):
        # A TestCase never commits, so on_commit() callbacks wait unless they are run.
        with patch('tracker.views.start_training') as start:
            self.post_job()

        start.assert_not_called()

    def test_bad_settings_are_shown_on_the_form(self):
        response = self.post_job(learning_rate=3, max_epochs=0)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.context['form'].errors), {'learning_rate', 'max_epochs'})
        self.assertFalse(TrainingJob.objects.exists())

    def test_someone_elses_project_is_a_404(self):
        stranger = User.objects.create_user(username='stranger')
        theirs = make_project(owner=stranger, dataset=self.project.dataset)

        url = reverse('tracker:training_job_create', args=[theirs.pk])

        self.assertEqual(self.client.get(url).status_code, 404)

    def test_a_visitor_is_sent_to_log_in(self):
        self.client.logout()

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('accounts:login'), response.url)

    def test_an_unfinished_job_page_refreshes_itself(self):
        job = make_job(self.project)

        response = self.client.get(job.get_absolute_url())

        self.assertContains(response, '<meta http-equiv="refresh" content="2">')
        self.assertContains(response, 'data-status="queued"')

    def test_a_finished_job_shows_its_run_and_stops_refreshing(self):
        job = make_job(self.project)
        tasks.train_run.apply(args=[job.pk])
        job.refresh_from_db()

        response = self.client.get(job.get_absolute_url())

        self.assertNotContains(response, 'http-equiv="refresh"')
        self.assertContains(response, job.run.get_absolute_url())
        self.assertContains(response, 'data-status="succeeded"')

    def test_a_failed_job_shows_its_error(self):
        job = make_job(self.project, status=TrainingJob.Status.FAILED, error='Out of luck.')

        response = self.client.get(job.get_absolute_url())

        self.assertContains(response, 'Out of luck.')

    def test_someone_elses_job_is_a_404(self):
        stranger = User.objects.create_user(username='stranger')
        job = make_job(make_project(owner=stranger, dataset=self.project.dataset))

        self.assertEqual(self.client.get(job.get_absolute_url()).status_code, 404)

    def test_the_project_page_links_to_training_and_lists_recent_jobs(self):
        job = make_job(self.project)

        response = self.client.get(self.project.get_absolute_url())

        self.assertContains(response, self.url)
        self.assertContains(response, job.get_absolute_url())
        # The list is in the page body, not in the <title>.
        title, body = response.content.decode().split('</title>', 1)
        self.assertNotIn('Recent training jobs', title)
        self.assertIn('Recent training jobs', body)


class EagerTrainingTests(LoggedInTestCase):
    """With task_always_eager, .delay() runs the task at once, with no broker or worker."""

    def setUp(self):
        super().setUp()
        self.addCleanup(change_celery_settings(CELERY_TASK_ALWAYS_EAGER=True))
        self.project = make_project(owner=self.owner)
        model = MLModel.objects.get_or_create(name='MLP 32', hidden_layers='32')[0]
        self.data = {
            'ml_model': model.pk,
            'optimizer': 'adam',
            'learning_rate': 0.01,
            'max_epochs': 5,
        }

    def test_the_job_has_finished_when_the_page_loads(self):
        url = reverse('tracker:training_job_create', args=[self.project.pk])

        # In a TestCase the on_commit() callback runs when this block ends. On the real
        # site there is no open transaction, so it runs before the redirect.
        with self.captureOnCommitCallbacks(execute=True):
            self.client.post(url, self.data)

        job = TrainingJob.objects.get()
        self.assertEqual(job.status, TrainingJob.Status.SUCCEEDED)
        self.assertContains(self.client.get(job.get_absolute_url()), job.run.name)


class CeleryWorkerTests(TransactionTestCase):
    """A real Celery worker, in a thread, taking the task from a queue.

    The broker is memory://, so no Redis is needed. Everything else is what happens in
    production: .delay() puts a message on the queue, and the worker runs the task.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.restore_settings = change_celery_settings(CELERY_BROKER_URL='memory://')
        cls.worker = start_worker(
            celery_app, pool='solo', perform_ping_check=False, shutdown_timeout=30
        )
        cls.worker.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.worker.__exit__(None, None, None)
        cls.restore_settings()
        super().tearDownClass()

    def test_a_worker_trains_the_queued_job(self):
        job = make_job(make_project())

        tasks.start_training(job.pk)

        for _ in range(300):
            job.refresh_from_db()
            if job.is_finished:
                break
            time.sleep(0.1)
        self.assertEqual(job.status, TrainingJob.Status.SUCCEEDED, job.error)
        self.assertTrue(Run.objects.filter(name=job.run_name).exists())


class CelerySettingsTests(SimpleTestCase):
    def test_redis_is_the_default_broker(self):
        # The test checks the default, not the setting: .env may choose another broker.
        from config import settings as project_settings

        self.assertEqual(project_settings.DEFAULT_CELERY_BROKER_URL, 'redis://localhost:6379/0')
        expected = os.environ.get('CELERY_BROKER_URL', 'redis://localhost:6379/0')
        self.assertEqual(settings.CELERY_BROKER_URL, expected)

    def test_tasks_are_found_and_beat_has_a_nightly_job(self):
        self.assertIn('tracker.tasks.train_run', celery_app.tasks)
        schedule = settings.CELERY_BEAT_SCHEDULE['refresh-project-summaries-every-night']
        self.assertEqual(schedule['task'], 'tracker.tasks.refresh_all_summaries')
        self.assertIn('tracker.tasks.refresh_all_summaries', celery_app.tasks)


class RefreshAllSummariesTaskTests(TestCase):
    def test_it_runs_the_command_and_returns_its_report(self):
        make_project()

        self.assertEqual(tasks.refresh_all_summaries.apply().result, 'Checked 1 projects, fixed 0.')
