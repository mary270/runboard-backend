import importlib
import json
from io import StringIO

from django.apps import apps
from django.contrib.auth.models import Group, Permission
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.urls import reverse

from tracker.models import Run
from tracker.tests import make_dataset, make_job, make_project, make_run

from . import roles
from .models import ApiKey, User
from .roles import ADMIN, RESEARCHER, REVIEWER, assign_role, role_of, setup_roles

PASSWORD = 'a-strong-passphrase'


def codenames(role):
    return set(Group.objects.get(name=role).permissions.values_list('codename', flat=True))


class RoleSetupTests(TestCase):
    """The groups that setup_roles() creates after migrate."""

    def test_the_three_roles_exist(self):
        self.assertEqual(
            set(Group.objects.values_list('name', flat=True)), {RESEARCHER, REVIEWER, ADMIN}
        )

    def test_a_researcher_works_on_their_own_data_but_cannot_see_everyone(self):
        permissions = codenames(RESEARCHER)

        for codename in ('add_run', 'change_run', 'delete_run', 'view_run', 'add_trainingjob'):
            self.assertIn(codename, permissions)
        self.assertNotIn('view_all_runs', permissions)
        self.assertNotIn('change_user', permissions)

    def test_a_reviewer_only_reads_but_reads_everyone(self):
        permissions = codenames(REVIEWER)

        self.assertEqual(
            permissions, {'view_project', 'view_run', 'view_trainingjob', 'view_all_runs'}
        )

    def test_an_admin_has_every_permission_of_the_apps(self):
        permissions = codenames(ADMIN)

        for codename in ('view_all_runs', 'delete_project', 'change_user', 'change_group'):
            self.assertIn(codename, permissions)
        expected = Permission.objects.filter(content_type__app_label__in=roles.ADMIN_APPS)
        self.assertEqual(len(permissions), expected.count())

    def test_running_it_again_puts_back_a_permission_removed_by_hand(self):
        reviewer = Group.objects.get(name=REVIEWER)
        reviewer.permissions.remove(Permission.objects.get(codename='view_all_runs'))
        reviewer.permissions.add(Permission.objects.get(codename='delete_run'))

        setup_roles()

        self.assertIn('view_all_runs', codenames(REVIEWER))
        self.assertNotIn('delete_run', codenames(REVIEWER))
        self.assertEqual(Group.objects.count(), 3)

    def test_the_custom_permission_is_on_the_run_model(self):
        permission = Permission.objects.get(codename='view_all_runs')

        self.assertEqual(permission.content_type.model, 'run')
        self.assertIn('every user', permission.name)


class NewUserRoleTests(TestCase):
    def test_a_new_user_is_a_researcher(self):
        user = User.objects.create_user(username='maryam', password=PASSWORD)

        self.assertEqual(user.role, RESEARCHER)
        self.assertTrue(user.has_perm('tracker.add_run'))
        self.assertFalse(user.has_perm('tracker.view_all_runs'))

    def test_a_new_superuser_is_an_admin(self):
        user = User.objects.create_superuser(username='boss', password=PASSWORD)

        self.assertEqual(user.role, ADMIN)
        self.assertTrue(user.groups.filter(name=ADMIN).exists())

    def test_signing_up_makes_a_researcher(self):
        self.client.post(
            reverse('accounts:signup'),
            {'username': 'newuser', 'password1': PASSWORD, 'password2': PASSWORD},
        )

        self.assertEqual(User.objects.get(username='newuser').role, RESEARCHER)

    def test_saving_an_existing_user_again_does_not_change_their_role(self):
        user = User.objects.create_user(username='maryam', password=PASSWORD)
        assign_role(user, REVIEWER)

        user.bio = 'Supervisor'
        user.save()

        self.assertEqual(User.objects.get(pk=user.pk).role, REVIEWER)


class RoleOfTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password=PASSWORD)

    def test_a_user_with_no_role_group_has_no_role(self):
        self.user.groups.clear()

        self.assertIsNone(role_of(self.user))

    def test_the_most_powerful_group_wins(self):
        self.user.groups.add(Group.objects.get(name=REVIEWER))

        self.assertEqual(role_of(self.user), REVIEWER)

    def test_a_superuser_is_an_admin_whatever_their_groups(self):
        self.user.is_superuser = True

        self.assertEqual(role_of(self.user), ADMIN)


class AssignRoleTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password=PASSWORD)

    def test_a_user_has_exactly_one_role_afterwards(self):
        assign_role(self.user, REVIEWER)

        self.assertEqual(list(self.user.groups.values_list('name', flat=True)), [REVIEWER])

    def test_the_new_permissions_count_straight_away(self):
        self.assertTrue(self.user.has_perm('tracker.add_run'))  # fills the cache

        assign_role(self.user, REVIEWER)

        self.assertFalse(self.user.has_perm('tracker.add_run'))
        self.assertTrue(self.user.has_perm('tracker.view_all_runs'))

    def test_an_admin_can_log_in_to_the_admin_site_and_loses_it_with_the_role(self):
        assign_role(self.user, ADMIN)
        self.assertTrue(User.objects.get(pk=self.user.pk).is_staff)

        assign_role(self.user, RESEARCHER)
        self.assertFalse(User.objects.get(pk=self.user.pk).is_staff)

    def test_other_groups_are_kept(self):
        team = Group.objects.create(name='Vision team')
        self.user.groups.add(team)

        assign_role(self.user, REVIEWER)

        self.assertTrue(self.user.groups.filter(name='Vision team').exists())

    def test_an_unknown_role_is_an_error(self):
        with self.assertRaisesMessage(ValueError, 'Unknown role "Owner"'):
            assign_role(self.user, 'Owner')


class SetRoleCommandTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password=PASSWORD)

    def test_it_gives_the_role(self):
        out = StringIO()

        call_command('set_role', 'maryam', 'reviewer', stdout=out)

        self.assertEqual(User.objects.get(pk=self.user.pk).role, REVIEWER)
        self.assertIn('maryam is now a Reviewer.', out.getvalue())

    def test_an_unknown_user_is_an_error(self):
        with self.assertRaisesMessage(CommandError, 'There is no user called "nobody"'):
            call_command('set_role', 'nobody', 'admin')

    def test_an_unknown_role_is_refused(self):
        with self.assertRaises(CommandError):
            call_command('set_role', 'maryam', 'owner')


class ExistingUsersMigrationTests(TestCase):
    """accounts/0004 gives a role to the users who existed before roles."""

    def setUp(self):
        self.migration = importlib.import_module(
            'accounts.migrations.0004_give_existing_users_a_role'
        )

    def test_old_users_become_researchers_and_superusers_admins(self):
        old = User.objects.create_user(username='old', password=PASSWORD)
        boss = User.objects.create_superuser(username='boss', password=PASSWORD)
        old.groups.clear()
        boss.groups.clear()

        self.migration.give_roles(apps, None)

        self.assertEqual(User.objects.get(pk=old.pk).role, RESEARCHER)
        self.assertTrue(boss.groups.filter(name=ADMIN).exists())

    def test_a_user_who_already_has_a_role_keeps_it(self):
        reviewer = User.objects.create_user(username='reviewer', password=PASSWORD)
        assign_role(reviewer, REVIEWER)

        self.migration.give_roles(apps, None)

        self.assertEqual(list(reviewer.groups.values_list('name', flat=True)), [REVIEWER])


class RoleTestCase(TestCase):
    """A researcher's project with two runs and a job, and a client for another user."""

    role = RESEARCHER

    def setUp(self):
        self.owner = User.objects.create_user(username='maryam', password=PASSWORD)
        self.project = make_project(owner=self.owner, dataset=make_dataset())
        self.run = make_run(self.project, name='mlp-32-adam', accuracy=96.0)
        self.other_run = make_run(self.project, name='mlp-64-sgd', accuracy=91.0)
        self.job = make_job(self.project)
        self.user = User.objects.create_user(username='visitor', password=PASSWORD)
        assign_role(self.user, self.role)
        self.client.force_login(self.user)


class ResearcherCannotSeeOthersTests(RoleTestCase):
    def test_someone_elses_rows_are_still_404(self):
        for url in (
            self.project.get_absolute_url(),
            self.run.get_absolute_url(),
            self.job.get_absolute_url(),
            reverse('tracker:run_update', args=[self.run.pk]),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 404)

    def test_the_lists_only_show_their_own(self):
        response = self.client.get(reverse('tracker:run_list'))

        self.assertNotContains(response, 'mlp-32-adam')
        self.assertNotContains(response, '>Owner<')

    def test_the_header_shows_the_role(self):
        response = self.client.get(reverse('tracker:home'))

        self.assertContains(response, '>Researcher</span>')


class ReviewerTests(RoleTestCase):
    role = REVIEWER

    def test_sees_everyones_projects_runs_and_jobs(self):
        for url in (
            reverse('tracker:project_list'),
            self.project.get_absolute_url(),
            reverse('tracker:run_list'),
            self.run.get_absolute_url(),
            self.job.get_absolute_url(),
            self.project.dataset.get_absolute_url(),
        ):
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)
        self.assertContains(self.client.get(reverse('tracker:project_list')), 'maryam')
        self.assertContains(self.client.get(self.run.get_absolute_url()), 'by maryam')

    def test_the_runs_table_says_whose_each_run_is(self):
        response = self.client.get(reverse('tracker:run_list'))

        self.assertContains(response, '>Owner<')
        self.assertContains(response, 'mlp-64-sgd')

    def test_can_compare_two_of_someone_elses_runs(self):
        url = f'{reverse("tracker:run_compare")}?a={self.run.pk}&b={self.other_run.pk}'

        self.assertEqual(self.client.get(url).status_code, 200)

    def test_is_offered_no_buttons_that_change_anything(self):
        pages = {
            reverse('tracker:project_list'): reverse('tracker:project_create'),
            reverse('tracker:run_list'): reverse('tracker:run_create'),
            self.project.get_absolute_url(): reverse(
                'tracker:training_job_create', args=[self.project.pk]
            ),
            self.run.get_absolute_url(): reverse('tracker:run_update', args=[self.run.pk]),
        }
        for page, link in pages.items():
            with self.subTest(page=page):
                self.assertNotContains(self.client.get(page), f'href="{link}')

    def test_every_page_that_changes_something_is_a_403(self):
        for url in (
            reverse('tracker:project_create'),
            reverse('tracker:run_create'),
            reverse('tracker:run_update', args=[self.run.pk]),
            reverse('tracker:run_delete', args=[self.run.pk]),
            reverse('tracker:training_job_create', args=[self.project.pk]),
        ):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 403)
                self.assertTemplateUsed(response, '403.html')

    def test_a_delete_post_is_refused_and_the_run_stays(self):
        response = self.client.post(reverse('tracker:run_delete', args=[self.run.pk]))

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Run.objects.filter(pk=self.run.pk).exists())

    def test_the_403_page_names_the_role(self):
        response = self.client.get(reverse('tracker:run_create'))

        self.assertContains(response, 'Your role (Reviewer)', status_code=403)

    def test_an_api_key_can_read_everyones_runs_but_not_add_one(self):
        _, raw_key = ApiKey.generate(self.user, 'reviewer script')
        self.client.logout()
        headers = {'HTTP_AUTHORIZATION': f'Bearer {raw_key}'}
        url = reverse('tracker:api_runs')

        listed = self.client.get(url, **headers)
        posted = self.client.post(url, data='{}', content_type='application/json', **headers)

        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()['runs']), 2)
        self.assertEqual(posted.status_code, 403)
        self.assertIn('add_run', json.loads(posted.content)['error'])


class AdminRoleTests(RoleTestCase):
    role = ADMIN

    def test_sees_everyone_and_can_use_the_admin_site(self):
        self.assertContains(self.client.get(reverse('tracker:run_list')), 'mlp-32-adam')
        self.assertEqual(self.client.get(reverse('admin:index')).status_code, 200)

    def test_the_admin_user_list_shows_roles(self):
        response = self.client.get(reverse('admin:accounts_user_changelist'))

        self.assertContains(response, '<td class="field-role">Researcher</td>', html=False)
        self.assertContains(response, '<td class="field-role">Admin</td>', html=False)

    def test_changes_someone_elses_run_in_the_admin_site_not_on_the_pages(self):
        # On the site, everyone changes only their own work, so the run is a 404 here.
        response = self.client.get(reverse('tracker:run_update', args=[self.run.pk]))
        page = self.client.get(self.run.get_absolute_url())

        self.assertEqual(response.status_code, 404)
        self.assertNotContains(page, reverse('tracker:run_update', args=[self.run.pk]))
        self.assertContains(page, 'by maryam')

    def test_can_still_add_their_own_runs(self):
        self.assertEqual(self.client.get(reverse('tracker:run_create')).status_code, 200)


class NoRoleTests(TestCase):
    def test_a_user_without_a_role_is_refused_and_a_visitor_sent_to_log_in(self):
        user = User.objects.create_user(username='nobody', password=PASSWORD)
        user.groups.clear()
        url = reverse('tracker:run_list')

        self.assertRedirects(self.client.get(url), f'{reverse("accounts:login")}?next={url}')
        self.client.force_login(user)
        response = self.client.get(url)

        self.assertEqual(response.status_code, 403)
        self.assertContains(response, 'Your role (none)', status_code=403)
