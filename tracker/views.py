"""Function-based views.

A view takes a request and returns a response. Each view collects the data the page
needs into a context dictionary and hands it to a template with render(); the HTML
itself lives in the templates.

Every view here only reads, so each has @require_safe: GET and HEAD are allowed, and any
other method (POST, PUT, DELETE) gets a 405 Method Not Allowed instead of a page.
"""

from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_safe

from .datasets import DATASETS, get_dataset


@require_safe
def home(request):
    return render(request, 'tracker/home.html', {'datasets': DATASETS})


@require_safe
def about(request):
    return render(request, 'tracker/about.html')


@require_safe
def legacy_home(request):
    """Send the old /home/ address to the real home page.

    The move is for good, so the redirect is permanent: a 301, not redirect()'s default
    302. Browsers and search engines then update their bookmarks to the new address.
    """
    return redirect('tracker:home', permanent=True)


@require_safe
def dataset_list(request):
    return render(request, 'tracker/dataset_list.html', {'datasets': DATASETS})


@require_safe
def dataset_detail(request, slug):
    """Show one dataset. `slug` comes from the URL, for example /datasets/digits/."""
    dataset = get_dataset(slug)
    if dataset is None:
        raise Http404(f'No dataset called "{slug}".')
    return render(request, 'tracker/dataset_detail.html', {'dataset': dataset})


@require_safe
def health(request):
    """A tiny JSON endpoint that monitoring tools can call to check the site is up."""
    return JsonResponse({'status': 'ok'})
