"""Function-based views.

A view is a Python function that takes a request and returns a response. These views
build their HTML by hand to keep the focus on URLs and views. Templates replace the
hand-written HTML in the next PR.

Every view here only reads, so each has @require_safe: GET and HEAD are allowed, and any
other method (POST, PUT, DELETE) gets a 405 Method Not Allowed instead of a page.
"""

from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from django.utils.safestring import mark_safe
from django.views.decorators.http import require_safe

from .datasets import DATASETS


def page(title, body):
    """Wrap some HTML in a minimal page with links to the main pages."""
    html = format_html(
        '<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{} | RunBoard</title>'
        '</head><body>'
        '<nav><a href="{}">Home</a> | <a href="{}">Datasets</a> | <a href="{}">About</a></nav>'
        '<h1>{}</h1>{}</body></html>',
        title,
        reverse('tracker:home'),
        reverse('tracker:dataset_list'),
        reverse('tracker:about'),
        title,
        body,
    )
    return HttpResponse(html)


@require_safe
def home(request):
    body = format_html(
        '<p>Track and compare your machine learning training runs.</p>'
        '<p>Start with the <a href="{}">datasets</a> the experiments are trained on.</p>',
        reverse('tracker:dataset_list'),
    )
    return page('RunBoard', body)


@require_safe
def about(request):
    # mark_safe tells Django this fixed HTML is trusted. Anything that comes from a user or
    # the URL goes through format_html instead, which escapes it.
    body = mark_safe(
        '<p>RunBoard is an experiment tracker. You log the settings and results of each '
        'training run, then find your best run and see what changed between experiments.</p>'
    )
    return page('About', body)


@require_safe
def legacy_home(request):
    """Send the old /home/ address to the real home page.

    The move is for good, so the redirect is permanent: a 301, not redirect()'s default
    302. Browsers and search engines then update their bookmarks to the new address.
    """
    return redirect('tracker:home', permanent=True)


@require_safe
def dataset_list(request):
    items = format_html_join(
        '',
        '<li><a href="{}">{}</a> ({} samples)</li>',
        (
            (reverse('tracker:dataset_detail', args=[slug]), dataset['name'], dataset['samples'])
            for slug, dataset in DATASETS.items()
        ),
    )
    return page('Datasets', format_html('<ul>{}</ul>', items))


@require_safe
def dataset_detail(request, slug):
    """Show one dataset. `slug` comes from the URL, for example /datasets/digits/."""
    dataset = DATASETS.get(slug)
    if dataset is None:
        raise Http404(f'No dataset called "{slug}".')

    body = format_html(
        '<p>{}</p>'
        '<ul><li>Source: {}</li><li>Samples: {}</li><li>Features: {}</li><li>Classes: {}</li></ul>'
        '<p><a href="{}">Back to all datasets</a></p>',
        dataset['task'],
        dataset['source'],
        dataset['samples'],
        dataset['features'],
        dataset['classes'],
        reverse('tracker:dataset_list'),
    )
    return page(dataset['name'], body)


@require_safe
def health(request):
    """A tiny JSON endpoint that monitoring tools can call to check the site is up."""
    return JsonResponse({'status': 'ok'})
