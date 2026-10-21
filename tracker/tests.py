import hashlib
import re
import tempfile
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.core.management import call_command
from django.test import SimpleTestCase, override_settings
from django.urls import resolve, reverse

from . import views
from .datasets import get_dataset


class UrlTests(SimpleTestCase):
    def test_names_reverse_to_the_expected_addresses(self):
        self.assertEqual(reverse('tracker:home'), '/')
        self.assertEqual(reverse('tracker:about'), '/about/')
        self.assertEqual(reverse('tracker:dataset_list'), '/datasets/')
        self.assertEqual(reverse('tracker:dataset_detail', args=['digits']), '/datasets/digits/')
        self.assertEqual(reverse('tracker:health'), '/health/')

    def test_addresses_resolve_to_the_expected_views(self):
        self.assertIs(resolve('/').func, views.home)
        self.assertIs(resolve('/datasets/').func, views.dataset_list)

    def test_slug_is_captured_from_the_address(self):
        match = resolve('/datasets/breast-cancer/')

        self.assertIs(match.func, views.dataset_detail)
        self.assertEqual(match.kwargs, {'slug': 'breast-cancer'})


class PageViewTests(SimpleTestCase):
    def test_home_page(self):
        response = self.client.get(reverse('tracker:home'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/home.html')
        self.assertContains(response, 'Track and compare your machine learning training runs')
        self.assertContains(response, '2 real datasets')

    def test_about_page(self):
        response = self.client.get(reverse('tracker:about'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/about.html')
        self.assertContains(response, 'experiment tracker')

    def test_legacy_home_redirects_to_home_permanently(self):
        response = self.client.get(reverse('tracker:legacy_home'))

        self.assertRedirects(response, reverse('tracker:home'), status_code=301)


class DatasetViewTests(SimpleTestCase):
    def test_list_shows_a_card_for_every_dataset(self):
        response = self.client.get(reverse('tracker:dataset_list'))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/dataset_list.html')
        self.assertTemplateUsed(response, 'tracker/_dataset_card.html')
        self.assertContains(response, 'Breast cancer diagnosis')
        self.assertContains(response, reverse('tracker:dataset_detail', args=['digits']))

    def test_list_formats_numbers_and_describes_the_task(self):
        response = self.client.get(reverse('tracker:dataset_list'))

        self.assertContains(response, '1,797 samples')
        self.assertContains(response, 'binary')
        self.assertContains(response, '10 classes')

    def test_detail_shows_the_dataset_from_the_url(self):
        response = self.client.get(reverse('tracker:dataset_detail', args=['digits']))

        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, 'tracker/dataset_detail.html')
        self.assertEqual(response.context['dataset'], get_dataset('digits'))
        self.assertContains(response, 'Handwritten digits')
        self.assertContains(response, 'Multi-class')

    def test_detail_returns_a_styled_404_for_an_unknown_dataset(self):
        response = self.client.get(reverse('tracker:dataset_detail', args=['imagenet']))

        self.assertEqual(response.status_code, 404)
        self.assertTemplateUsed(response, '404.html')
        self.assertContains(response, '/datasets/imagenet/', status_code=404)


class BaseLayoutTests(SimpleTestCase):
    """Every page extends base.html, so they all share the header, nav, and footer."""

    def test_every_page_uses_the_shared_layout(self):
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

    def test_nav_marks_datasets_on_a_dataset_detail_page(self):
        response = self.client.get(reverse('tracker:dataset_detail', args=['digits']))
        nav = response.content.decode().split('<nav', 1)[1].split('</nav>', 1)[0]
        current_link = nav.split('aria-current="page"', 1)[1]

        self.assertIn('Datasets</a>', current_link.split('<a', 1)[0])

    def test_values_are_escaped_automatically(self):
        response = self.client.get('/<script>alert(1)</script>/')

        self.assertEqual(response.status_code, 404)
        self.assertNotContains(response, '<script>alert(1)</script>', status_code=404)
        self.assertContains(response, '&lt;script&gt;', status_code=404)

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

    def test_posting_to_health_is_a_405(self):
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
        ]
        for url in urls:
            for method in ('post', 'put', 'delete'):
                with self.subTest(url=url, method=method):
                    response = getattr(self.client, method)(url)
                    self.assertEqual(response.status_code, 405)
