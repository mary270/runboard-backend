import hashlib
import re
import tempfile
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import resolve, reverse

from . import views
from .management.commands import train_runs
from .models import Dataset, MLModel, Optimizer, Project, Run, Tag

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
    owner = owner or User.objects.create_user(username='maryam', password='a-strong-passphrase')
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

        with self.assertRaises(IntegrityError), transaction.atomic():
            make_run(project, name='same-name')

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

    def test_home_counts_runs_and_datasets(self):
        project = make_project()
        make_run(project, name='a')
        make_run(project, name='b')

        response = self.client.get(reverse('tracker:home'))

        self.assertContains(response, '2 runs trained on 1 real dataset.')

    def test_about_page(self):
        response = self.client.get(reverse('tracker:about'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/about.html')
        self.assertContains(response, 'experiment tracker')

    def test_legacy_home_redirects_to_home_permanently(self):
        response = self.client.get(reverse('tracker:legacy_home'))

        self.assertRedirects(response, reverse('tracker:home'), status_code=301)


class DatasetViewTests(TestCase):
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

        self.assertContains(response, 'No runs on this dataset yet.')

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


class HealthViewTests(SimpleTestCase):
    def test_health_returns_json(self):
        response = self.client.get(reverse('tracker:health'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/json')
        self.assertEqual(response.json(), {'status': 'ok'})

    def test_head_requests_are_allowed(self):
        self.assertEqual(self.client.head(reverse('tracker:health')).status_code, 200)

    def test_other_methods_get_405(self):
        # A plain View only answers the methods that have a matching method or are listed.
        response = self.client.post(reverse('tracker:health'))

        self.assertEqual(response.status_code, 405)
        self.assertEqual(response['Allow'], 'GET, HEAD')


class ReadOnlyViewTests(SimpleTestCase):
    """Every page here only reads, so a method that would change something is refused."""

    def test_every_page_refuses_post_put_and_delete(self):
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
        for name in ['dataset', 'mlmodel', 'project', 'tag', 'run']:
            with self.subTest(model=name):
                response = self.client.get(reverse(f'admin:tracker_{name}_changelist'))

                self.assertEqual(response.status_code, 200)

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

    def test_a_run_and_its_tags_are_saved_together_or_not_at_all(self):
        original = train_runs.find_or_create

        def tags_fail(model, defaults=None, **lookup):
            if model is Tag:
                raise RuntimeError('the database went away')
            return original(model, defaults, **lookup)

        with (
            patch.object(train_runs, 'find_or_create', side_effect=tags_fail),
            self.assertRaises(RuntimeError),
        ):
            self.train()

        self.assertFalse(Run.objects.exists())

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


class NavSectionMixinTests(TestCase):
    """NavSectionMixin puts nav_section in the context, so the right link is highlighted."""

    def setUp(self):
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


class ProjectViewTests(TestCase):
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


class RunListViewTests(TestCase):
    def setUp(self):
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

    def test_an_invalid_optimizer_is_ignored(self):
        response = self.client.get(reverse('tracker:run_list'), {'optimizer': 'rmsprop'})

        self.assertEqual(response.context['page_obj'].paginator.count, 12)

    def test_filters_with_no_match_show_a_message(self):
        response = self.client.get(reverse('tracker:run_list'), {'dataset': 'imagenet'})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'No runs match these filters.')

    def test_the_chosen_filters_stay_selected_in_the_form(self):
        response = self.client.get(reverse('tracker:run_list'), {'optimizer': 'adam'})

        self.assertEqual(response.context['selected_optimizer'], 'adam')
        self.assertContains(response, '<option value="adam" selected>Adam</option>', html=True)
        self.assertContains(response, 'Clear filters')

    def test_page_links_keep_the_filters_but_not_the_old_page_number(self):
        response = self.client.get(reverse('tracker:run_list'), {'optimizer': 'adam', 'page': 1})

        self.assertEqual(response.context['query_string'], 'optimizer=adam')
        self.assertContains(response, '?optimizer=adam&amp;page=2')


class RunDetailViewTests(TestCase):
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
