from django.test import SimpleTestCase
from django.urls import resolve, reverse

from . import views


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
        self.assertContains(response, 'Track and compare your machine learning training runs.')
        self.assertContains(response, reverse('tracker:dataset_list'))

    def test_about_page(self):
        response = self.client.get(reverse('tracker:about'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'experiment tracker')

    def test_legacy_home_redirects_to_home_permanently(self):
        response = self.client.get(reverse('tracker:legacy_home'))

        self.assertRedirects(response, reverse('tracker:home'), status_code=301)


class DatasetViewTests(SimpleTestCase):
    def test_list_links_to_every_dataset(self):
        response = self.client.get(reverse('tracker:dataset_list'))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Breast cancer diagnosis')
        self.assertContains(response, reverse('tracker:dataset_detail', args=['digits']))

    def test_detail_shows_the_dataset_from_the_url(self):
        response = self.client.get(reverse('tracker:dataset_detail', args=['digits']))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Handwritten digits')
        self.assertContains(response, 'Samples: 1797')

    def test_detail_returns_404_for_an_unknown_dataset(self):
        response = self.client.get(reverse('tracker:dataset_detail', args=['imagenet']))

        self.assertEqual(response.status_code, 404)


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
