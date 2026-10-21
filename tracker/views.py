"""Class-based views.

Django ships ready-made view classes for the common jobs: TemplateView shows a template,
ListView lists rows, DetailView shows one row, RedirectView redirects. A view is
customised by setting attributes (model, paginate_by) and by overriding methods
(get_queryset, get_context_data).

Naming conventions do a lot of the work. For a model called Run, ListView looks for the
template tracker/run_list.html and DetailView for tracker/run_detail.html.
"""

from django.http import JsonResponse
from django.views import View
from django.views.generic import DetailView, ListView, RedirectView, TemplateView

from .models import Dataset, Optimizer, Project, Run


class NavSectionMixin:
    """Tell the template which navigation link to highlight.

    A mixin adds one small behaviour to a view. It is listed before the main view class,
    for example NavSectionMixin, ListView, so Python finds its get_context_data() first.
    super() then carries on down the chain to the ListView's own get_context_data().
    """

    nav_section = ''

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['nav_section'] = self.nav_section
        return context


class ReadOnlyMixin:
    """Only answer GET and HEAD: the class-based version of @require_safe.

    View.dispatch() checks the method against http_method_names, and answers anything else
    with a 405 Method Not Allowed. These pages only read, so POST, PUT, and DELETE have no
    business here.
    """

    http_method_names = ['get', 'head']


class HomeView(ReadOnlyMixin, NavSectionMixin, TemplateView):
    template_name = 'tracker/home.html'
    nav_section = 'home'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['datasets'] = Dataset.objects.all()
        context['run_count'] = Run.objects.count()
        return context


class AboutView(ReadOnlyMixin, NavSectionMixin, TemplateView):
    template_name = 'tracker/about.html'
    nav_section = 'about'


class LegacyHomeView(ReadOnlyMixin, RedirectView):
    """Send the old /home/ address to the real home page."""

    pattern_name = 'tracker:home'
    # The move is for good: a 301, so browsers and search engines update their bookmarks.
    permanent = True


class HealthView(View):
    """A tiny JSON endpoint that monitoring tools can call to check the site is up.

    A plain View has no template or model. Django calls the method that matches the
    request, so only get() and head() are answered and anything else gets a 405.
    """

    http_method_names = ['get', 'head']

    def get(self, request, *args, **kwargs):
        return JsonResponse({'status': 'ok'})


class DatasetListView(ReadOnlyMixin, NavSectionMixin, ListView):
    # With no template_name, ListView uses <app>/<model>_list.html: tracker/dataset_list.html.
    model = Dataset
    context_object_name = 'datasets'
    nav_section = 'datasets'


class DatasetDetailView(ReadOnlyMixin, NavSectionMixin, DetailView):
    """One dataset and the runs trained on it.

    DetailView looks the dataset up with the `slug` from the URL, and answers with the
    404 page if there is none. Its default template is tracker/dataset_detail.html.
    """

    model = Dataset
    context_object_name = 'dataset'
    nav_section = 'datasets'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # "project__dataset" follows the foreign keys from Run to Project to Dataset.
        context['runs'] = Run.objects.filter(project__dataset=self.object)
        return context


class ProjectListView(ReadOnlyMixin, NavSectionMixin, ListView):
    model = Project
    context_object_name = 'projects'
    nav_section = 'projects'


class ProjectDetailView(ReadOnlyMixin, NavSectionMixin, DetailView):
    model = Project
    context_object_name = 'project'
    nav_section = 'projects'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # runs is the related_name on Run.project, so this is the project's own runs.
        context['runs'] = self.object.runs.all()
        return context


class RunListView(ReadOnlyMixin, NavSectionMixin, ListView):
    """Every run, filterable from the address (/runs/?dataset=digits&optimizer=adam).

    paginate_by splits the rows into pages and adds `page_obj` and `is_paginated` to the
    context. Pagination needs a stable order, which Run.Meta.ordering provides.
    """

    model = Run
    context_object_name = 'runs'
    paginate_by = 10
    nav_section = 'runs'

    def get_queryset(self):
        queryset = super().get_queryset()
        dataset = self.request.GET.get('dataset', '')
        optimizer = self.request.GET.get('optimizer', '')

        if dataset:
            queryset = queryset.filter(project__dataset__slug=dataset)
        # Anything that is not a real optimizer is ignored instead of causing an error.
        if optimizer in Optimizer.values:
            queryset = queryset.filter(optimizer=optimizer)
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['datasets'] = Dataset.objects.all()
        context['optimizers'] = Optimizer.choices
        context['selected_dataset'] = self.request.GET.get('dataset', '')
        context['selected_optimizer'] = self.request.GET.get('optimizer', '')
        # The current filters without the page number, so the page links can keep them.
        params = self.request.GET.copy()
        params.pop('page', None)
        context['query_string'] = params.urlencode()
        return context


class RunDetailView(ReadOnlyMixin, NavSectionMixin, DetailView):
    model = Run
    context_object_name = 'run'
    nav_section = 'runs'
