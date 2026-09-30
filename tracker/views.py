"""Function-based views.

A view takes a request and returns a response. Each view collects the data the page
needs into a context dictionary and hands it to a template with render(); the HTML
itself lives in the templates.
"""

from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render

from .datasets import DATASETS, get_dataset


def home(request):
    return render(request, 'tracker/home.html', {'datasets': DATASETS})


def about(request):
    return render(request, 'tracker/about.html')


def legacy_home(request):
    """Send the old /home/ address to the real home page."""
    return redirect('tracker:home')


def dataset_list(request):
    return render(request, 'tracker/dataset_list.html', {'datasets': DATASETS})


def dataset_detail(request, slug):
    """Show one dataset. `slug` comes from the URL, for example /datasets/digits/."""
    dataset = get_dataset(slug)
    if dataset is None:
        raise Http404(f'No dataset called "{slug}".')
    return render(request, 'tracker/dataset_detail.html', {'dataset': dataset})


def health(request):
    """A tiny JSON endpoint that monitoring tools can call to check the site is up."""
    return JsonResponse({'status': 'ok'})
