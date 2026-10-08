"""Function-based views.

A view takes a request and returns a response. Each view asks the database for the data
the page needs, puts it in a context dictionary, and hands it to a template with
render(); the HTML itself lives in the templates.

Every view here only reads, so each has @require_safe: GET and HEAD are allowed, and any
other method (POST, PUT, DELETE) gets a 405 Method Not Allowed instead of a page.
"""

from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_safe

from .models import Dataset, Run


@require_safe
def home(request):
    return render(
        request,
        'tracker/home.html',
        {'datasets': Dataset.objects.all(), 'run_count': Run.objects.count()},
    )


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
    return render(request, 'tracker/dataset_list.html', {'datasets': Dataset.objects.all()})


@require_safe
def dataset_detail(request, slug):
    """Show one dataset and the runs trained on it, best accuracy first.

    `slug` comes from the URL, for example /datasets/digits/. get_object_or_404() calls
    get(), and shows the 404 page instead of raising DoesNotExist.
    """
    dataset = get_object_or_404(Dataset, slug=slug)
    # filter() returns a QuerySet: zero, one, or many runs. "project__dataset" follows the
    # foreign key from Run to Project and then to its Dataset.
    runs = Run.objects.filter(project__dataset=dataset).order_by('-accuracy', 'name')
    return render(request, 'tracker/dataset_detail.html', {'dataset': dataset, 'runs': runs})


@require_safe
def health(request):
    """A tiny JSON endpoint that monitoring tools can call to check the site is up."""
    return JsonResponse({'status': 'ok'})
