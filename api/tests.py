from django.core.cache import caches
from django.test import TestCase, override_settings
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.models import ApiKey, User
from accounts.roles import ADMIN, REVIEWER, assign_role
from tracker.models import MLModel, Project, Run, Tag
from tracker.tests import make_dataset, make_project, make_run

from .throttling import RateLimitThrottle


def run_data(project, ml_model, **overrides):
    values = {
        'project': project.pk,
        'ml_model': ml_model.pk,
        'name': 'mlp-64-sgd',
        'optimizer': 'sgd',
        'learning_rate': 0.05,
        'batch_size': 64,
        'epochs': 20,
        'accuracy': 93.5,
        'loss': 0.2,
    }
    values.update(overrides)
    return values


class ApiTestCase(TestCase):
    """Two researchers with a project each, and a client logged in as the first one."""

    def setUp(self):
        self.digits = make_dataset()
        self.maryam = User.objects.create_user(username='maryam')
        self.other = User.objects.create_user(username='other')
        self.project = make_project(owner=self.maryam, dataset=self.digits)
        self.others_project = make_project(owner=self.other, dataset=self.digits, name='Theirs')
        self.mlp = MLModel.objects.create(name='MLP 64', hidden_layers='64')
        self.run = make_run(self.project, name='mine', accuracy=97.0)
        self.others_run = make_run(self.others_project, name='theirs', accuracy=99.0)
        self.client = APIClient()
        self.client.force_authenticate(self.maryam)

    def login_as(self, role):
        user = User.objects.create_user(username=role.lower())
        assign_role(user, role)
        self.client.force_authenticate(user)
        return user

    def names(self, response):
        return [run['name'] for run in response.json()['results']]


class LoggedOutTests(TestCase):
    def test_every_address_needs_a_login_and_says_so_with_401(self):
        client = APIClient()
        for name in ('api:run-list', 'api:project-list', 'api:mlmodel-list', 'api:dataset-list'):
            with self.subTest(name=name):
                response = client.get(reverse(name))

                self.assertEqual(response.status_code, 401)
                self.assertEqual(response['WWW-Authenticate'], 'Bearer')


class RunListTests(ApiTestCase):
    def test_a_researcher_sees_only_their_own_runs(self):
        response = self.client.get(reverse('api:run-list'))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.names(response), ['mine'])
        self.assertEqual(response.json()['count'], 1)

    def test_a_reviewer_and_an_admin_see_everyones_runs_best_first(self):
        for role in (REVIEWER, ADMIN):
            with self.subTest(role=role):
                self.login_as(role)

                self.assertEqual(
                    self.names(self.client.get(reverse('api:run-list'))), ['theirs', 'mine']
                )

    def test_a_run_has_what_a_table_shows_without_more_requests(self):
        self.run.tags.add(Tag.objects.create(name='Adam'))

        run = self.client.get(reverse('api:run-detail', args=[self.run.pk])).json()

        self.assertEqual(run['project_name'], 'Digits baseline')
        self.assertEqual(run['dataset'], 'digits')
        self.assertEqual(run['owner'], 'maryam')
        self.assertEqual(run['ml_model_name'], 'MLP 32')
        self.assertEqual(run['tags'], ['Adam'])
        self.assertEqual((run['is_top'], run['can_edit']), (False, True))

    def test_someone_elses_run_is_not_found_rather_than_forbidden(self):
        response = self.client.get(reverse('api:run-detail', args=[self.others_run.pk]))

        self.assertEqual(response.status_code, 404)

    def test_a_reviewer_reads_any_run_but_may_not_edit_it(self):
        self.login_as(REVIEWER)

        run = self.client.get(reverse('api:run-detail', args=[self.run.pk])).json()

        self.assertFalse(run['can_edit'])

    def test_the_filters(self):
        self.login_as(ADMIN)
        make_run(self.others_project, name='slow-sgd', accuracy=80.0, optimizer='sgd')
        url = reverse('api:run-list')

        cases = {
            f'project={self.project.pk}': ['mine'],
            'dataset=digits': ['theirs', 'mine', 'slow-sgd'],
            'dataset=nothing': [],
            'optimizer=sgd': ['slow-sgd'],
            'top=true': ['theirs'],
        }
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(self.names(self.client.get(f'{url}?{query}')), expected)

    def test_a_project_that_is_not_a_number_is_a_400(self):
        response = self.client.get(reverse('api:run-list'), {'project': 'abc'})

        self.assertEqual(response.status_code, 400)
        self.assertIn('project', response.json())

    def test_the_list_comes_in_pages_with_the_total(self):
        for number in range(4):
            make_run(self.project, name=f'extra-{number}', accuracy=50.0 + number)

        page = self.client.get(reverse('api:run-list'), {'page_size': 2, 'page': 2}).json()

        self.assertEqual(page['count'], 5)
        self.assertEqual(len(page['results']), 2)
        self.assertIsNotNone(page['previous'])
        self.assertIsNotNone(page['next'])

    def test_the_number_of_queries_does_not_grow_with_the_runs(self):
        url = reverse('api:run-list')
        self.client.get(url)  # the first request loads the permissions into the cache
        # The total, one page of runs with their project, dataset, owner and model, the tags.
        with self.assertNumQueries(3) as few:
            self.client.get(url)

        tag = Tag.objects.create(name='Adam')
        for number in range(10):
            make_run(self.project, name=f'extra-{number}').tags.add(tag)

        with self.assertNumQueries(len(few.captured_queries)):
            response = self.client.get(url)
        self.assertEqual(response.json()['count'], 11)


class RunWriteTests(ApiTestCase):
    def test_a_researcher_adds_a_run_to_their_project(self):
        Tag.objects.create(name='SGD')

        response = self.client.post(
            reverse('api:run-list'), run_data(self.project, self.mlp, tags=['SGD']), format='json'
        )

        self.assertEqual(response.status_code, 201, response.json())
        run = Run.objects.get(name='mlp-64-sgd')
        self.assertEqual(run.project, self.project)
        self.assertEqual(list(run.tags.values_list('name', flat=True)), ['SGD'])
        self.assertEqual(response.json()['id'], run.pk)

    def test_adding_a_run_updates_the_projects_summary(self):
        self.client.post(
            reverse('api:run-list'), run_data(self.project, self.mlp, accuracy=99.5), format='json'
        )

        self.project.refresh_from_db()
        self.assertEqual((self.project.run_count, self.project.best_accuracy), (2, 99.5))

    def test_a_run_cannot_be_added_to_someone_elses_project(self):
        response = self.client.post(
            reverse('api:run-list'), run_data(self.others_project, self.mlp), format='json'
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('project', response.json())
        self.assertFalse(Run.objects.filter(name='mlp-64-sgd').exists())

    def test_the_models_rules_come_back_as_400_with_a_message_per_field(self):
        cases = {
            'batch_size': {'batch_size': 5000},  # bigger than the 1797 samples: Run.clean()
            'accuracy': {'accuracy': 150},
            'learning_rate': {'learning_rate': 2},
            'name': {'name': 'has spaces'},
            'tags': {'tags': ['No such tag']},
        }
        for field, change in cases.items():
            with self.subTest(field=field):
                response = self.client.post(
                    reverse('api:run-list'),
                    run_data(self.project, self.mlp, **change),
                    format='json',
                )

                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.json())
        self.assertEqual(Run.objects.count(), 2)

    def test_a_name_used_twice_in_a_project_is_a_400_not_a_500(self):
        response = self.client.post(
            reverse('api:run-list'), run_data(self.project, self.mlp, name='mine'), format='json'
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn('already exists', str(response.json()))

    def test_the_owner_changes_and_deletes_their_run(self):
        url = reverse('api:run-detail', args=[self.run.pk])

        changed = self.client.patch(url, {'accuracy': 98.5, 'notes': 'Tuned.'}, format='json')
        self.assertEqual(changed.status_code, 200, changed.json())
        self.run.refresh_from_db()
        self.assertEqual((self.run.accuracy, self.run.notes), (98.5, 'Tuned.'))

        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertFalse(Run.objects.filter(pk=self.run.pk).exists())

    def test_a_change_is_checked_against_the_rules_too(self):
        response = self.client.patch(
            reverse('api:run-detail', args=[self.run.pk]), {'batch_size': 5000}, format='json'
        )

        self.assertEqual(response.status_code, 400)
        self.run.refresh_from_db()
        self.assertEqual(self.run.batch_size, 32)

    def test_a_reviewer_cannot_add_change_or_delete(self):
        self.login_as(REVIEWER)
        url = reverse('api:run-detail', args=[self.run.pk])

        self.assertEqual(
            self.client.post(
                reverse('api:run-list'), run_data(self.project, self.mlp), format='json'
            ).status_code,
            403,
        )
        self.assertEqual(self.client.patch(url, {'accuracy': 10}, format='json').status_code, 403)
        self.assertEqual(self.client.delete(url).status_code, 403)
        self.assertTrue(Run.objects.filter(pk=self.run.pk).exists())

    def test_an_admin_sees_other_peoples_runs_but_only_the_owner_edits_them(self):
        self.login_as(ADMIN)

        response = self.client.patch(
            reverse('api:run-detail', args=[self.run.pk]), {'accuracy': 10}, format='json'
        )

        self.assertEqual(response.status_code, 403)

    def test_someone_elses_run_cant_be_changed_or_deleted(self):
        url = reverse('api:run-detail', args=[self.others_run.pk])

        self.assertEqual(self.client.patch(url, {'accuracy': 10}, format='json').status_code, 404)
        self.assertEqual(self.client.delete(url).status_code, 404)


class ImportTests(ApiTestCase):
    url = reverse('api:run-import')

    def rows(self, *changes):
        base = run_data(self.project, self.mlp)
        del base['project']
        return [{**base, **change} for change in changes]

    def test_valid_runs_are_added_to_the_chosen_project(self):
        response = self.client.post(
            self.url,
            {'project': self.project.pk, 'runs': self.rows({'name': 'one'}, {'name': 'two'})},
            format='json',
        )

        self.assertEqual(response.status_code, 201, response.json())
        self.assertEqual([run['name'] for run in response.json()['created']], ['one', 'two'])
        self.assertEqual(response.json()['skipped'], [])
        self.assertEqual(
            set(self.project.runs.values_list('name', flat=True)), {'mine', 'one', 'two'}
        )
        self.project.refresh_from_db()
        self.assertEqual(self.project.run_count, 3)

    def test_bad_runs_are_skipped_with_their_reasons(self):
        rows = self.rows(
            {'name': 'good'},
            {'name': 'too-big', 'batch_size': 5000},
            {'name': 'good'},  # the same name twice in the file
            {'name': 'mine'},  # already in the project
        ) + ['not a run']

        response = self.client.post(
            self.url, {'project': self.project.pk, 'runs': rows}, format='json'
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual([run['name'] for run in response.json()['created']], ['good'])
        skipped = response.json()['skipped']
        self.assertEqual([row['index'] for row in skipped], [1, 2, 3, 4])
        self.assertIn('batch_size', skipped[0]['errors'])
        self.assertIn('already exists', str(skipped[1]['errors']))
        self.assertIsNone(skipped[3]['name'])

    def test_a_project_in_a_row_is_ignored(self):
        rows = self.rows({'name': 'sneaky', 'project': self.others_project.pk})

        self.client.post(self.url, {'project': self.project.pk, 'runs': rows}, format='json')

        self.assertTrue(self.project.runs.filter(name='sneaky').exists())
        self.assertFalse(self.others_project.runs.filter(name='sneaky').exists())

    def test_nothing_valid_is_a_200_with_everything_skipped(self):
        rows = self.rows({'accuracy': 150})

        response = self.client.post(
            self.url, {'project': self.project.pk, 'runs': rows}, format='json'
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.json()['skipped']), 1)

    def test_the_request_itself_is_checked(self):
        cases = {
            'someone elses project': ({'project': self.others_project.pk, 'runs': []}, 'project'),
            'no project': ({'runs': []}, 'project'),
            'runs not a list': ({'project': self.project.pk, 'runs': 'x'}, 'runs'),
            'too many': ({'project': self.project.pk, 'runs': [{}] * 501}, 'runs'),
        }
        for label, (data, field) in cases.items():
            with self.subTest(label):
                response = self.client.post(self.url, data, format='json')

                self.assertEqual(response.status_code, 400)
                self.assertIn(field, response.json())
        self.assertEqual(Run.objects.count(), 2)

    def test_a_reviewer_cannot_import(self):
        self.login_as(REVIEWER)

        response = self.client.post(
            self.url, {'project': self.project.pk, 'runs': self.rows({})}, format='json'
        )

        self.assertEqual(response.status_code, 403)


class OtherEndpointTests(ApiTestCase):
    def test_projects_are_the_users_own_or_everyones_for_a_reviewer(self):
        mine = self.client.get(reverse('api:project-list')).json()['results']
        self.assertEqual([project['name'] for project in mine], ['Digits baseline'])
        self.assertEqual(mine[0]['owner'], 'maryam')
        self.assertEqual(mine[0]['dataset'], 'digits')

        self.login_as(REVIEWER)
        everyone = self.client.get(reverse('api:project-list')).json()['results']
        self.assertEqual(len(everyone), 2)

    def test_a_researcher_creates_a_project_of_their_own(self):
        response = self.client.post(
            reverse('api:project-list'),
            # An owner in the request is ignored: a new project is always the user's own.
            {'name': 'Digits deeper', 'dataset': 'digits', 'owner': 'other'},
            format='json',
        )

        self.assertEqual(response.status_code, 201, response.json())
        project = Project.objects.get(name='Digits deeper')
        self.assertEqual((project.owner, project.dataset), (self.maryam, self.digits))
        self.assertEqual(response.json()['owner'], 'maryam')
        self.assertEqual(response.json()['dataset'], 'digits')

    def test_a_new_project_is_checked(self):
        cases = {
            'name': {'name': 'Digits baseline', 'dataset': 'digits'},  # already hers
            'dataset': {'name': 'Fine', 'dataset': 'imagenet'},
            'name ': {'name': '', 'dataset': 'digits'},
        }
        for field, data in cases.items():
            with self.subTest(field=field):
                response = self.client.post(reverse('api:project-list'), data, format='json')

                self.assertEqual(response.status_code, 400)
                self.assertIn(field.strip(), response.json())
        self.assertEqual(Project.objects.count(), 2)

    def test_the_same_name_is_fine_for_another_user(self):
        response = self.client.post(
            reverse('api:project-list'), {'name': 'Theirs', 'dataset': 'digits'}, format='json'
        )

        self.assertEqual(response.status_code, 201)

    def test_a_reviewer_cannot_create_a_project(self):
        self.login_as(REVIEWER)

        response = self.client.post(
            reverse('api:project-list'), {'name': 'Review', 'dataset': 'digits'}, format='json'
        )

        self.assertEqual(response.status_code, 403)
        self.assertEqual(Project.objects.count(), 2)

    def test_projects_cannot_be_changed_or_deleted_through_this_api(self):
        url = reverse('api:project-detail', args=[self.project.pk])

        self.assertEqual(
            self.client.patch(url, {'name': 'Renamed'}, format='json').status_code, 405
        )
        self.assertEqual(self.client.delete(url).status_code, 405)
        self.assertTrue(Project.objects.filter(name='Digits baseline').exists())

    def test_models_and_datasets_are_listed_for_everyone_logged_in(self):
        models = self.client.get(reverse('api:mlmodel-list')).json()['results']
        dataset = self.client.get(reverse('api:dataset-detail', args=['digits'])).json()

        self.assertIn(
            {'id': self.mlp.pk, 'name': 'MLP 64', 'hidden_layers': '64', 'layer_sizes': [64]},
            models,
        )
        self.assertEqual((dataset['name'], dataset['samples']), ('Handwritten digits', 1797))


class AuthenticationTests(ApiTestCase):
    def test_an_api_key_reads_and_writes_without_a_csrf_token(self):
        _, raw_key = ApiKey.generate(self.maryam, 'script')
        client = APIClient(enforce_csrf_checks=True)
        client.credentials(HTTP_AUTHORIZATION=f'Bearer {raw_key}')

        self.assertEqual(self.names(client.get(reverse('api:run-list'))), ['mine'])
        response = client.post(
            reverse('api:run-list'), run_data(self.project, self.mlp), format='json'
        )
        self.assertEqual(response.status_code, 201)

    def test_a_wrong_key_is_refused(self):
        client = APIClient()
        client.credentials(HTTP_AUTHORIZATION='Bearer rb_not-a-real-key')

        self.assertEqual(client.get(reverse('api:run-list')).status_code, 401)

    def test_a_browser_session_must_send_the_csrf_token_to_write(self):
        client = APIClient(enforce_csrf_checks=True)
        client.force_login(self.maryam)

        self.assertEqual(client.get(reverse('api:run-list')).status_code, 200)
        response = client.post(
            reverse('api:run-list'), run_data(self.project, self.mlp), format='json'
        )
        self.assertEqual(response.status_code, 403)
        self.assertIn('CSRF', response.json()['detail'])


@override_settings(RATE_LIMITS={'api_v1': (2, 60)})
class ThrottleTests(ApiTestCase):
    def setUp(self):
        super().setUp()
        caches['ratelimit'].clear()
        self.addCleanup(caches['ratelimit'].clear)
        # In the middle of a window, so a slow test doesn't start a new one.
        original = RateLimitThrottle.timer
        RateLimitThrottle.timer = staticmethod(lambda: 1_000_020.0)
        self.addCleanup(setattr, RateLimitThrottle, 'timer', original)

    def test_past_the_limit_the_answer_is_429_with_retry_after(self):
        url = reverse('api:run-list')
        statuses = [self.client.get(url).status_code for _ in range(3)]

        self.assertEqual(statuses, [200, 200, 429])
        self.assertIn('Retry-After', self.client.get(url))

    def test_each_user_has_their_own_count(self):
        url = reverse('api:run-list')
        for _ in range(2):
            self.client.get(url)

        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(url).status_code, 200)
