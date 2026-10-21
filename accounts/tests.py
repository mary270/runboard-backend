import os
import subprocess
import sys

from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.core.exceptions import ValidationError
from django.test import Client, SimpleTestCase, TestCase
from django.urls import reverse

from tracker.models import Dataset, MLModel, Optimizer, Project, Run

from .models import API_KEY_PREFIX, ApiKey, User, hash_api_key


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


class ProfileFieldTests(TestCase):
    """The custom user model has extra fields on top of Django's AbstractUser."""

    def test_the_profile_fields_are_optional_and_blank_by_default(self):
        user = User.objects.create_user(username='maryam', password=PASSWORD)
        user.full_clean()

        self.assertEqual((user.display_name, user.institution, user.bio), ('', '', ''))

    def test_the_built_in_user_fields_are_still_there(self):
        user = User.objects.create_user(username='maryam', password=PASSWORD, email='m@example.com')

        self.assertEqual(user.email, 'm@example.com')
        self.assertTrue(user.check_password(PASSWORD))
        self.assertTrue(user.is_active)

    def test_get_short_name_uses_the_display_name_and_falls_back_to_the_username(self):
        self.assertEqual(User(username='maryam').get_short_name(), 'maryam')
        self.assertEqual(
            User(username='maryam', display_name='Maryam R.').get_short_name(), 'Maryam R.'
        )

    def test_the_profile_address(self):
        self.assertEqual(User(username='maryam').get_absolute_url(), '/accounts/profile/')

    def test_a_display_name_that_is_too_long_is_invalid(self):
        user = User(username='maryam', display_name='x' * 61)

        with self.assertRaises(ValidationError) as caught:
            user.full_clean(exclude=['password'])

        self.assertIn('display_name', caught.exception.message_dict)


class ProfileViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='maryam',
            password=PASSWORD,
            display_name='Maryam R.',
            institution='NUST',
            bio='ML student.',
        )
        self.url = reverse('accounts:profile')

    def test_visitors_are_sent_to_the_login_page(self):
        response = self.client.get(self.url)

        self.assertRedirects(
            response, f'{reverse("accounts:login")}?next={self.url}', fetch_redirect_response=False
        )

    def test_the_profile_shows_the_users_details(self):
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/profile.html')
        self.assertContains(response, 'Maryam R.')
        self.assertContains(response, '@maryam')
        self.assertContains(response, 'NUST')
        self.assertContains(response, 'ML student.')

    def test_an_empty_profile_shows_placeholders(self):
        self.client.force_login(User.objects.create_user(username='plain', password=PASSWORD))

        response = self.client.get(self.url)

        self.assertContains(response, "You haven't written a bio yet.")
        self.assertNotContains(response, '@plain')

    def test_the_counts_only_include_the_users_own_projects_and_runs(self):
        dataset = Dataset.objects.create(
            slug='digits', name='Digits', source='s', task='t', samples=1000, features=1, classes=10
        )
        model = MLModel.objects.create(name='MLP 32', hidden_layers='32')
        mine = Project.objects.create(owner=self.user, dataset=dataset, name='Mine')
        other = Project.objects.create(
            owner=User.objects.create_user(username='other', password=PASSWORD),
            dataset=dataset,
            name='Theirs',
        )
        for project, name, accuracy in [(mine, 'a', 90), (mine, 'b', 97.5), (other, 'c', 99)]:
            Run.objects.create(
                project=project,
                ml_model=model,
                name=name,
                optimizer=Optimizer.ADAM,
                learning_rate=0.01,
                batch_size=32,
                epochs=10,
                accuracy=accuracy,
            )
        self.client.force_login(self.user)

        response = self.client.get(self.url)

        self.assertEqual(response.context['project_count'], 1)
        self.assertEqual(response.context['run_count'], 2)
        self.assertEqual(response.context['best_run'].name, 'b')
        self.assertContains(response, '97.5%')

    def test_each_user_sees_their_own_profile_because_the_address_has_no_id(self):
        other = User.objects.create_user(
            username='other', password=PASSWORD, display_name='Someone Else'
        )
        self.client.force_login(other)

        response = self.client.get(self.url)

        self.assertContains(response, 'Someone Else')
        self.assertNotContains(response, 'Maryam R.')


class ProfileUpdateViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password=PASSWORD)
        self.client.force_login(self.user)
        self.url = reverse('accounts:profile_edit')

    def test_visitors_are_sent_to_the_login_page(self):
        self.client.logout()

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse('accounts:login'), response['Location'])

    def test_the_form_starts_with_the_current_values(self):
        self.user.institution = 'NUST'
        self.user.save()

        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/profile_form.html')
        self.assertEqual(response.context['form'].initial['institution'], 'NUST')
        self.assertEqual(
            list(response.context['form'].fields), ['display_name', 'institution', 'bio']
        )

    def test_saving_updates_the_profile_and_the_header(self):
        data = {'display_name': 'Maryam R.', 'institution': 'NUST', 'bio': 'ML student.'}

        response = self.client.post(self.url, data, follow=True)

        self.user.refresh_from_db()
        self.assertEqual((self.user.display_name, self.user.institution), ('Maryam R.', 'NUST'))
        self.assertRedirects(response, reverse('accounts:profile'))
        self.assertEqual(
            [str(message) for message in response.context['messages']],
            ['Your profile was updated.'],
        )
        self.assertContains(response, 'Signed in as')
        self.assertContains(response, 'Maryam R.')

    def test_too_long_values_show_an_error_and_save_nothing(self):
        response = self.client.post(self.url, {'display_name': 'x' * 61})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'at most 60 characters')
        self.user.refresh_from_db()
        self.assertEqual(self.user.display_name, '')

    def test_the_form_cannot_change_the_username_or_make_someone_staff(self):
        data = {'display_name': 'M', 'username': 'hacker', 'is_staff': 'on', 'is_superuser': 'on'}

        self.client.post(self.url, data)

        self.user.refresh_from_db()
        self.assertEqual(self.user.username, 'maryam')
        self.assertFalse(self.user.is_staff)
        self.assertFalse(self.user.is_superuser)

    def test_a_user_can_only_edit_their_own_profile(self):
        other = User.objects.create_user(username='other', password=PASSWORD)

        self.client.post(self.url, {'display_name': 'Changed'})

        other.refresh_from_db()
        self.assertEqual(other.display_name, '')


class UserAdminProfileTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(username='admin', password=PASSWORD)
        self.client.force_login(self.admin)

    def test_the_change_page_has_a_profile_section(self):
        response = self.client.get(reverse('admin:accounts_user_change', args=[self.admin.pk]))

        self.assertContains(response, 'Profile')
        self.assertContains(response, 'name="display_name"')
        self.assertContains(response, 'name="institution"')
        self.assertContains(response, 'name="bio"')

    def test_the_add_page_asks_for_the_profile_fields_too(self):
        response = self.client.get(reverse('admin:accounts_user_add'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="display_name"')

    def test_the_list_shows_and_searches_the_new_fields(self):
        User.objects.create_user(username='maryam', password=PASSWORD, institution='NUST')
        url = reverse('admin:accounts_user_changelist')

        self.assertContains(self.client.get(url), 'NUST')
        self.assertContains(self.client.get(url, {'q': 'NUST'}), 'maryam')
        self.assertNotContains(self.client.get(url, {'q': 'MIT'}), 'maryam')


class HeaderProfileLinkTests(TestCase):
    def test_the_header_shows_the_display_name_and_links_to_the_profile(self):
        user = User.objects.create_user(
            username='maryam', password=PASSWORD, display_name='Maryam R.'
        )
        self.client.force_login(user)

        response = self.client.get(reverse('tracker:about'))

        self.assertContains(response, f'href="{reverse("accounts:profile")}"')
        self.assertContains(response, 'Maryam R.')


def bearer(raw_key):
    return {'HTTP_AUTHORIZATION': f'Bearer {raw_key}'}


class ApiKeyModelTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam')

    def test_generate_returns_the_raw_key_and_stores_only_its_hash(self):
        api_key, raw_key = ApiKey.generate(self.user, 'laptop')

        self.assertTrue(raw_key.startswith(API_KEY_PREFIX))
        self.assertGreater(len(raw_key), 40)
        self.assertEqual(api_key.hashed_key, hash_api_key(raw_key))
        self.assertNotIn(raw_key, [api_key.hashed_key, api_key.prefix, api_key.name])
        self.assertEqual(api_key.prefix, raw_key[:10])

    def test_every_key_is_different(self):
        keys = {ApiKey.generate(self.user, f'key {n}')[1] for n in range(5)}

        self.assertEqual(len(keys), 5)

    def test_find_active_finds_the_key_from_the_raw_value(self):
        api_key, raw_key = ApiKey.generate(self.user, 'laptop')

        self.assertEqual(ApiKey.find_active(raw_key), api_key)
        self.assertIsNone(ApiKey.find_active(raw_key + 'x'))
        self.assertIsNone(ApiKey.find_active('not-a-key'))
        self.assertIsNone(ApiKey.find_active(''))

    def test_a_revoked_key_or_an_inactive_user_is_not_found(self):
        api_key, raw_key = ApiKey.generate(self.user, 'laptop')
        api_key.revoke()

        self.assertFalse(api_key.is_active)
        self.assertIsNone(ApiKey.find_active(raw_key))

        other_key, other_raw = ApiKey.generate(self.user, 'desktop')
        self.user.is_active = False
        self.user.save()
        self.assertIsNone(ApiKey.find_active(other_raw))

    def test_str_shows_the_name_and_prefix_only(self):
        api_key, raw_key = ApiKey.generate(self.user, 'laptop')

        self.assertEqual(str(api_key), f'laptop ({raw_key[:10]}…)')


class ApiKeyMiddlewareTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam')
        self.api_key, self.raw_key = ApiKey.generate(self.user, 'laptop')

    def test_it_comes_right_after_the_session_authentication(self):
        middleware = settings.MIDDLEWARE
        position = middleware.index('accounts.middleware.ApiKeyAuthenticationMiddleware')

        self.assertEqual(
            middleware[position - 1], 'django.contrib.auth.middleware.AuthenticationMiddleware'
        )

    def api(self, **headers):
        return self.client.get(reverse('tracker:api_runs'), **headers)

    def test_a_valid_key_logs_an_api_request_in_as_its_user(self):
        response = self.api(**bearer(self.raw_key))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.user, self.user)
        self.assertEqual(response.wsgi_request.api_key, self.api_key)

    def test_a_key_does_not_log_in_to_the_sites_pages(self):
        # Only the API takes keys. The profile page needs a login, so it sends the key's
        # owner to the login page as if there were no key.
        response = self.client.get(reverse('accounts:profile'), **bearer(self.raw_key))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse('accounts:login')))
        self.assertIsNone(response.wsgi_request.api_key)

    def test_a_leaked_key_cannot_create_a_new_key(self):
        url = reverse('accounts:api_key_create')

        page = self.client.get(url, **bearer(self.raw_key))
        posted = self.client.post(url, {'name': 'attacker'}, **bearer(self.raw_key))

        self.assertEqual(page.status_code, 302)
        self.assertEqual(posted.status_code, 302)
        self.assertEqual(list(self.user.api_keys.values_list('name', flat=True)), ['laptop'])

    def test_a_wrong_key_on_a_page_is_ignored_not_refused(self):
        response = self.client.get(reverse('tracker:home'), **bearer('rb_wrong'))

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['user'].is_authenticated)

    def test_it_records_when_the_key_was_last_used(self):
        self.assertIsNone(self.api_key.last_used_at)

        self.api(**bearer(self.raw_key))

        self.api_key.refresh_from_db()
        self.assertIsNotNone(self.api_key.last_used_at)

    def test_a_wrong_or_revoked_key_is_a_401_before_any_view_runs(self):
        revoked, revoked_raw = ApiKey.generate(self.user, 'old')
        revoked.revoke()
        for raw_key in ['rb_wrong', revoked_raw, '']:
            with self.subTest(raw_key=raw_key):
                response = self.api(**bearer(raw_key))

                self.assertEqual(response.status_code, 401)
                self.assertEqual(response['WWW-Authenticate'], 'Bearer')
                self.assertIn('error', response.json())

    def test_without_a_key_the_session_is_used_as_before(self):
        self.client.force_login(self.user)

        response = self.client.get(reverse('accounts:profile'))

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.wsgi_request.api_key)

    def test_another_scheme_is_ignored(self):
        response = self.client.get(reverse('tracker:home'), HTTP_AUTHORIZATION='Basic abc')

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.context['user'].is_authenticated)

    def test_the_key_wins_over_a_session_of_another_user(self):
        other = User.objects.create_user(username='other')
        self.client.force_login(other)

        response = self.api(**bearer(self.raw_key))

        self.assertEqual(response.wsgi_request.user, self.user)

    def test_the_scheme_is_not_case_sensitive(self):
        response = self.api(HTTP_AUTHORIZATION=f'bearer {self.raw_key}')

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.wsgi_request.api_key, self.api_key)


class ApiKeyPageTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(username='maryam', password='a-strong-passphrase')
        self.client.force_login(self.user)

    def test_creating_a_key_shows_it_once(self):
        response = self.client.post(reverse('accounts:api_key_create'), {'name': 'laptop'})

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/api_key_created.html')
        raw_key = response.context['raw_key']
        self.assertContains(response, raw_key)
        self.assertEqual(ApiKey.find_active(raw_key).user, self.user)
        self.assertIn('no-cache', response['Cache-Control'])
        # Both Windows terminals are shown: PowerShell's set is a different command.
        self.assertContains(response, f'$env:RUNBOARD_API_KEY="{raw_key}"')
        self.assertContains(response, f'set RUNBOARD_API_KEY={raw_key}')

        profile = self.client.get(reverse('accounts:profile'))
        self.assertContains(profile, 'laptop')
        self.assertContains(profile, raw_key[:10])
        self.assertNotContains(profile, raw_key)

    def test_a_key_needs_a_name(self):
        response = self.client.post(reverse('accounts:api_key_create'), {'name': ''})

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'accounts/api_key_form.html')
        self.assertFalse(ApiKey.objects.exists())

    def test_revoking_a_key(self):
        api_key, raw_key = ApiKey.generate(self.user, 'laptop')

        response = self.client.post(
            reverse('accounts:api_key_revoke', args=[api_key.pk]), follow=True
        )

        self.assertRedirects(response, reverse('accounts:profile'))
        self.assertContains(response, 'The key &quot;laptop&quot; was revoked.')
        self.assertIsNone(ApiKey.find_active(raw_key))

    def test_revoking_needs_a_post(self):
        api_key, _ = ApiKey.generate(self.user, 'laptop')

        response = self.client.get(reverse('accounts:api_key_revoke', args=[api_key.pk]))

        self.assertEqual(response.status_code, 405)

    def test_someone_elses_key_is_a_404(self):
        other = User.objects.create_user(username='other')
        api_key, raw_key = ApiKey.generate(other, 'theirs')

        response = self.client.post(reverse('accounts:api_key_revoke', args=[api_key.pk]))

        self.assertEqual(response.status_code, 404)
        self.assertIsNotNone(ApiKey.find_active(raw_key))

    def test_the_pages_need_login(self):
        anonymous = Client()

        response = anonymous.post(reverse('accounts:api_key_create'), {'name': 'x'})

        self.assertEqual(response.status_code, 302)
        self.assertFalse(ApiKey.objects.exists())

    def test_the_admin_can_list_keys_but_not_add_them(self):
        admin = User.objects.create_superuser(username='admin', password='a-strong-passphrase')
        self.client.force_login(admin)
        ApiKey.generate(self.user, 'laptop')

        self.assertContains(self.client.get(reverse('admin:accounts_apikey_changelist')), 'laptop')
        self.assertEqual(self.client.get(reverse('admin:accounts_apikey_add')).status_code, 403)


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
