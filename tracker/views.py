"""Function-based views.

A view takes a request and returns a response. Each view asks the database for the data
the page needs, puts it in a context dictionary, and hands it to a template with
render(); the HTML itself lives in the templates.
"""

from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render

from .models import Dataset, Run


def home(request):
    return render(
        request,
        'tracker/home.html',
        {'datasets': Dataset.objects.all(), 'run_count': Run.objects.count()},
    )


def about(request):
    return render(request, 'tracker/about.html')


def legacy_home(request):
    """Send the old /home/ address to the real home page."""
    return redirect('tracker:home')


def dataset_list(request):
    return render(request, 'tracker/dataset_list.html', {'datasets': Dataset.objects.all()})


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


def health(request):
    """A tiny JSON endpoint that monitoring tools can call to check the site is up."""
    return JsonResponse({'status': 'ok'})
