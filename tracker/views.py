"""Class-based views.

Django ships ready-made view classes for the common jobs: TemplateView shows a template,
ListView lists rows, DetailView shows one row, CreateView / UpdateView / DeleteView change
rows through a form. A view is customised by setting attributes (model, paginate_by) and
by overriding methods (get_queryset, get_context_data, get_initial).

Naming conventions do a lot of the work. For a model called Run, ListView looks for the
template tracker/run_list.html, DetailView for tracker/run_detail.html, CreateView and
UpdateView for tracker/run_form.html, and DeleteView for tracker/run_confirm_delete.html.
"""

from functools import cached_property

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.db import transaction
from django.http import HttpResponseRedirect, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.http import require_GET
from django.views.generic import (
    CreateView,
    DeleteView,
    DetailView,
    ListView,
    RedirectView,
    TemplateView,
    UpdateView,
)

from .comparison import compare_runs
from .decorators import redirect_on, server_timing
from .exceptions import IncompatibleRunsError, InvalidComparisonRequest
from .forms import ProjectForm, RunFilterForm, RunForm, TrainingJobForm
from .models import TOP_ACCURACY, Dataset, Optimizer, Project, Run, TrainingJob
from .tasks import start_training


class ReadOnlyMixin:
    """Only answer GET and HEAD: the class-based version of @require_safe.

    View.dispatch() checks the method against http_method_names, and answers anything else
    with a 405 Method Not Allowed. These pages only read, so POST, PUT, and DELETE have no
    business here.
    """

    http_method_names = ['get', 'head']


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


class OwnProjectsMixin:
    """Only let a user reach their own projects.

    Someone else's project is a 404, not a 403. A 403 would confirm that it exists.
    """

    def get_queryset(self):
        return Project.objects.for_user(self.request.user)


class OwnRunsMixin:
    """Only let a user reach their own runs. Someone else's run is a 404."""

    def get_queryset(self):
        return Run.objects.for_user(self.request.user).with_related()


class HomeView(ReadOnlyMixin, NavSectionMixin, TemplateView):
    template_name = 'tracker/home.html'
    nav_section = 'home'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['datasets'] = Dataset.objects.all()
        # Runs are private, so the count is the logged-in user's own. It is None for a
        # visitor who is not logged in.
        user = self.request.user
        context['run_count'] = Run.objects.for_user(user).count() if user.is_authenticated else None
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
    """One dataset and the current user's runs trained on it.

    Datasets are shared, so anyone can see them. Runs are private, so only the logged-in
    user's own runs are listed. DetailView looks the dataset up with the `slug` from the
    URL, and answers with the 404 page if there is none.
    """

    model = Dataset
    context_object_name = 'dataset'
    nav_section = 'datasets'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # for_user() already returns no runs for a visitor who is not logged in.
        context['runs'] = (
            Run.objects.for_user(self.request.user).on_dataset(self.object).with_related()
        )
        return context


class ProjectListView(
    LoginRequiredMixin, ReadOnlyMixin, NavSectionMixin, OwnProjectsMixin, ListView
):
    model = Project
    context_object_name = 'projects'
    nav_section = 'projects'

    def get_queryset(self):
        # Each card shows the dataset name and the owner, so both come in the same query.
        return super().get_queryset().select_related('dataset', 'owner')


class ProjectDetailView(
    LoginRequiredMixin, ReadOnlyMixin, NavSectionMixin, OwnProjectsMixin, DetailView
):
    model = Project
    context_object_name = 'project'
    nav_section = 'projects'

    def get_queryset(self):
        return super().get_queryset().select_related('dataset', 'owner')

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # runs is the related_name on Run.project, so this is the project's own runs. A
        # related manager is a RunManager too, so with_related() works on it.
        context['runs'] = self.object.runs.with_related()
        context['training_jobs'] = self.object.training_jobs.select_related('ml_model', 'run')[:5]
        return context


# A function decorator can't go straight on a class. method_decorator() adapts it to a
# method, and name='dispatch' wraps dispatch(), which every request goes through.
@method_decorator(server_timing, name='dispatch')
class RunListView(LoginRequiredMixin, ReadOnlyMixin, NavSectionMixin, OwnRunsMixin, ListView):
    """The user's own runs, filterable from the address (/runs/?dataset=digits&top=on).

    paginate_by splits the rows into pages and adds `page_obj` and `is_paginated` to the
    context. Pagination needs a stable order, which Run.Meta.ordering provides.
    """

    model = Run
    context_object_name = 'runs'
    paginate_by = 10
    nav_section = 'runs'

    @cached_property
    def filter_form(self):
        # A plain Form bound to the address. It validates the filters and remembers which
        # choices are selected. cached_property builds it once per request.
        return RunFilterForm(self.request.GET)

    def get_queryset(self):
        queryset = super().get_queryset()
        # Each filter that passed is applied on its own, and an invalid one shows an error
        # in the form. is_valid() is False as soon as one field fails, but it still fills
        # cleaned_data with the fields that passed, so one bad value doesn't switch off the
        # good ones. A failed field is missing from cleaned_data, hence .get().
        self.filter_form.is_valid()
        filters = self.filter_form.cleaned_data
        # The queryset comes from Run.objects, so the RunQuerySet methods chain here.
        if filters.get('dataset'):
            queryset = queryset.on_dataset(filters['dataset'])
        if filters.get('optimizer'):
            queryset = queryset.filter(optimizer=filters['optimizer'])
        if filters.get('top'):
            queryset = queryset.top()
        return queryset

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['filter_form'] = self.filter_form
        context['top_accuracy'] = TOP_ACCURACY
        return context


class RunDetailView(LoginRequiredMixin, ReadOnlyMixin, NavSectionMixin, OwnRunsMixin, DetailView):
    model = Run
    context_object_name = 'run'
    nav_section = 'runs'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # The user's other runs, offered in the "compare with" box.
        others = Run.objects.for_user(self.request.user).exclude(pk=self.object.pk)
        context['compare_choices'] = others.select_related('project')
        return context


def _run_id_from(request, key):
    """The run id in ?a= or ?b=. A missing or non-number value is a bad request (400)."""
    value = request.GET.get(key, '')
    try:
        return int(value)
    except ValueError as error:
        # "from error" keeps the original ValueError attached, for the logs.
        raise InvalidComparisonRequest(f'"{key}" must be a run id, not "{value}".') from error


# Decorators run from the top down on the way in. login_required is first, so a visitor
# who is not logged in is sent to the login page before anything else happens.
@login_required
@require_GET
@server_timing
@redirect_on(IncompatibleRunsError, to='tracker:run_list')
def run_compare(request):
    """Compare two of the user's runs side by side: /runs/compare/?a=3&b=7.

    Each problem ends differently:
    - a broken address raises InvalidComparisonRequest, and Django answers with a 400
    - someone else's run, or one that doesn't exist, is a 404 from get_object_or_404()
    - two runs that can't be compared raise IncompatibleRunsError, and @redirect_on turns
      it into a message on the previous page
    """
    runs = Run.objects.for_user(request.user).select_related('project__dataset', 'ml_model')
    left = get_object_or_404(runs, pk=_run_id_from(request, 'a'))
    right = get_object_or_404(runs, pk=_run_id_from(request, 'b'))
    context = {
        'left': left,
        'right': right,
        'rows': compare_runs(left, right),
        'nav_section': 'runs',
    }
    return render(request, 'tracker/run_compare.html', context)


# Starting values for the "add a run" form.
DEFAULT_RUN_VALUES = {
    'optimizer': Optimizer.ADAM,
    'learning_rate': 0.001,
    'batch_size': 32,
    'epochs': 30,
}


class ProjectCreateView(LoginRequiredMixin, NavSectionMixin, SuccessMessageMixin, CreateView):
    """Add a project.

    LoginRequiredMixin is listed first so its login check runs before anything else, and
    sends anonymous visitors to settings.LOGIN_URL.
    """

    model = Project
    form_class = ProjectForm
    nav_section = 'projects'
    success_message = 'Project "%(name)s" created.'

    def get_form_kwargs(self):
        # Hand the logged-in user to the form, which needs it for its duplicate check.
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        return kwargs

    def form_valid(self, form):
        # The owner is not a field on the form. It is set on the unsaved object here.
        form.instance.owner = self.request.user
        return super().form_valid(form)


class RunCreateView(LoginRequiredMixin, NavSectionMixin, SuccessMessageMixin, CreateView):
    """Add a run, with sensible starting values.

    After a successful save, CreateView redirects to the new run's get_absolute_url().
    """

    model = Run
    form_class = RunForm
    nav_section = 'runs'
    success_message = 'Run "%(name)s" saved.'
    # Starting values shown before the user types. get_initial() copies this dictionary.
    initial = DEFAULT_RUN_VALUES

    def get_initial(self):
        initial = super().get_initial()
        # /runs/new/?project=3 picks project 3 in the form, but only if it is the user's.
        project_id = self.request.GET.get('project', '')
        if project_id.isdigit():
            if Project.objects.for_user(self.request.user).filter(pk=project_id).exists():
                initial['project'] = int(project_id)
        return initial

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        return kwargs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['has_projects'] = Project.objects.for_user(self.request.user).exists()
        return context


class RunUpdateView(
    LoginRequiredMixin, NavSectionMixin, OwnRunsMixin, SuccessMessageMixin, UpdateView
):
    """Edit a run. The form starts filled with the run's own values (its instance)."""

    model = Run
    form_class = RunForm
    nav_section = 'runs'
    success_message = 'Run "%(name)s" updated.'

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        kwargs['user'] = self.request.user
        return kwargs

    def form_valid(self, form):
        # has_changed() compares the submitted values with the starting ones.
        if not form.has_changed():
            messages.info(self.request, 'No changes to save.')
            return HttpResponseRedirect(self.get_success_url())
        return super().form_valid(form)


class RunDeleteView(LoginRequiredMixin, NavSectionMixin, OwnRunsMixin, DeleteView):
    """Ask for confirmation on GET, and delete on POST."""

    model = Run
    context_object_name = 'run'
    nav_section = 'runs'
    success_url = reverse_lazy('tracker:run_list')

    def form_valid(self, form):
        messages.success(self.request, f'Run "{self.object.name}" deleted.')
        return super().form_valid(form)


class TrainingJobCreateView(LoginRequiredMixin, NavSectionMixin, CreateView):
    """Ask for a network to be trained in the background, on one of the user's projects."""

    model = TrainingJob
    form_class = TrainingJobForm
    nav_section = 'projects'
    initial = {'optimizer': Optimizer.ADAM, 'learning_rate': 0.001, 'max_epochs': 100}

    def dispatch(self, request, *args, **kwargs):
        # Someone else's project is a 404, like everywhere else. A visitor who is not logged
        # in skips this, and LoginRequiredMixin's dispatch() sends them to log in.
        if request.user.is_authenticated:
            projects = Project.objects.for_user(request.user)
            self.project = get_object_or_404(projects, pk=kwargs['pk'])
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['project'] = self.project
        return context

    def form_valid(self, form):
        form.instance.project = self.project
        response = super().form_valid(form)  # saves the job, then redirects to its page
        job_id = self.object.pk
        # Send the task only once the job is really saved. Inside a transaction, a fast
        # worker could otherwise look for the job before it exists. Outside one, on_commit()
        # runs the function straight away.
        transaction.on_commit(lambda: start_training(job_id))
        messages.success(self.request, 'Training started in the background.')
        return response


class TrainingJobDetailView(LoginRequiredMixin, NavSectionMixin, DetailView):
    """A job's progress. The page reloads itself every few seconds until the job is done."""

    model = TrainingJob
    context_object_name = 'job'
    nav_section = 'projects'

    def get_queryset(self):
        return TrainingJob.objects.for_user(self.request.user).select_related(
            'project__dataset', 'ml_model', 'run'
        )
