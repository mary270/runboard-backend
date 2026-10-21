"""Class-based views.

Django ships ready-made view classes for the common jobs: TemplateView shows a template,
ListView lists rows, DetailView shows one row, CreateView / UpdateView / DeleteView change
rows through a form. A view is customised by setting attributes (model, paginate_by) and
by overriding methods (get_queryset, get_context_data, get_initial).

Naming conventions do a lot of the work. For a model called Run, ListView looks for the
template tracker/run_list.html, DetailView for tracker/run_detail.html, CreateView and
UpdateView for tracker/run_form.html, and DeleteView for tracker/run_confirm_delete.html.
"""

import logging
from functools import cached_property

from django.contrib import messages
from django.contrib.auth.decorators import login_required, permission_required
from django.contrib.auth.mixins import LoginRequiredMixin, PermissionRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.db import DatabaseError, connection, transaction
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

logger = logging.getLogger(__name__)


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


class RoleRequiredMixin(LoginRequiredMixin, PermissionRequiredMixin):
    """Log in first, then have the permission the view names in permission_required.

    A visitor who is not logged in is sent to the login page. A logged-in user whose role
    lacks the permission gets a 403 (templates/403.html): they may know the page exists,
    they just can't use it. Someone else's private row is still a 404, from the querysets
    below, because a 403 there would confirm that it exists.
    """


class VisibleProjectsMixin:
    """The projects the user may look at: their own, or everyone's for a Reviewer or Admin."""

    def get_queryset(self):
        return Project.objects.visible_to(self.request.user)


class VisibleRunsMixin:
    def get_queryset(self):
        return Run.objects.visible_to(self.request.user).with_related()


class OwnRunsMixin:
    """Only the user's own runs, for changing them. Someone else's run is a 404."""

    def get_queryset(self):
        return Run.objects.for_user(self.request.user).with_related()


class OwnerContextMixin:
    """Put is_owner in the context, so the page only offers buttons the user can use."""

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['is_owner'] = self.get_owner() == self.request.user
        return context


class HomeView(ReadOnlyMixin, NavSectionMixin, TemplateView):
    template_name = 'tracker/home.html'
    nav_section = 'home'

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['datasets'] = Dataset.objects.all()
        # The runs the user can see: their own, or everyone's for a Reviewer or Admin. It is
        # None for a visitor who is not logged in.
        user = self.request.user
        runs = Run.objects.visible_to(user)
        context['run_count'] = runs.count() if user.is_authenticated else None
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

    It also asks the database a trivial question. A site that answers but can't reach its
    database is not healthy, so that is a 503, which tells a monitor or load balancer.
    """

    http_method_names = ['get', 'head']

    def get(self, request, *args, **kwargs):
        try:
            with connection.cursor() as cursor:
                cursor.execute('SELECT 1')
        except DatabaseError:
            logger.exception('The health check could not reach the database.')
            return JsonResponse({'status': 'error', 'database': 'unreachable'}, status=503)
        return JsonResponse({'status': 'ok', 'database': 'ok'})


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
        # visible_to() returns no runs for a visitor who is not logged in.
        context['runs'] = (
            Run.objects.visible_to(self.request.user).on_dataset(self.object).with_related()
        )
        return context


class ProjectListView(
    RoleRequiredMixin, ReadOnlyMixin, NavSectionMixin, VisibleProjectsMixin, ListView
):
    permission_required = 'tracker.view_project'
    model = Project
    context_object_name = 'projects'
    nav_section = 'projects'

    def get_queryset(self):
        # Each card shows the dataset name and the owner, so both come in the same query.
        return super().get_queryset().select_related('dataset', 'owner')


class ProjectDetailView(
    RoleRequiredMixin,
    ReadOnlyMixin,
    NavSectionMixin,
    VisibleProjectsMixin,
    OwnerContextMixin,
    DetailView,
):
    permission_required = 'tracker.view_project'
    model = Project
    context_object_name = 'project'
    nav_section = 'projects'

    def get_owner(self):
        return self.object.owner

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
class RunListView(RoleRequiredMixin, ReadOnlyMixin, NavSectionMixin, VisibleRunsMixin, ListView):
    """The user's own runs, filterable from the address (/runs/?dataset=digits&top=on).

    paginate_by splits the rows into pages and adds `page_obj` and `is_paginated` to the
    context. Pagination needs a stable order, which Run.Meta.ordering provides.
    """

    permission_required = 'tracker.view_run'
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


class RunDetailView(
    RoleRequiredMixin,
    ReadOnlyMixin,
    NavSectionMixin,
    VisibleRunsMixin,
    OwnerContextMixin,
    DetailView,
):
    permission_required = 'tracker.view_run'
    model = Run
    context_object_name = 'run'
    nav_section = 'runs'

    def get_owner(self):
        return self.object.project.owner

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        # The other runs the user can see, offered in the "compare with" box.
        others = Run.objects.visible_to(self.request.user).exclude(pk=self.object.pk)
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
# who is not logged in is sent to the login page before anything else happens. Then
# permission_required answers a logged-in user without the permission with a 403.
@login_required
@permission_required('tracker.view_run', raise_exception=True)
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
    runs = Run.objects.visible_to(request.user).select_related('project__dataset', 'ml_model')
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


class ProjectCreateView(RoleRequiredMixin, NavSectionMixin, SuccessMessageMixin, CreateView):
    """Add a project.

    RoleRequiredMixin is listed first so its checks run before anything else: anonymous
    visitors go to settings.LOGIN_URL, and a Reviewer gets a 403.
    """

    permission_required = 'tracker.add_project'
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


class RunCreateView(RoleRequiredMixin, NavSectionMixin, SuccessMessageMixin, CreateView):
    """Add a run, with sensible starting values.

    After a successful save, CreateView redirects to the new run's get_absolute_url().
    """

    permission_required = 'tracker.add_run'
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
    RoleRequiredMixin, NavSectionMixin, OwnRunsMixin, SuccessMessageMixin, UpdateView
):
    """Edit a run. The form starts filled with the run's own values (its instance)."""

    permission_required = 'tracker.change_run'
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


class RunDeleteView(RoleRequiredMixin, NavSectionMixin, OwnRunsMixin, DeleteView):
    """Ask for confirmation on GET, and delete on POST."""

    permission_required = 'tracker.delete_run'
    model = Run
    context_object_name = 'run'
    nav_section = 'runs'
    success_url = reverse_lazy('tracker:run_list')

    def form_valid(self, form):
        messages.success(self.request, f'Run "{self.object.name}" deleted.')
        return super().form_valid(form)


class TrainingJobCreateView(RoleRequiredMixin, NavSectionMixin, CreateView):
    """Ask for a network to be trained in the background, on one of the user's projects."""

    permission_required = 'tracker.add_trainingjob'
    model = TrainingJob
    form_class = TrainingJobForm
    nav_section = 'projects'
    initial = {'optimizer': Optimizer.ADAM, 'learning_rate': 0.001, 'max_epochs': 100}

    @cached_property
    def project(self):
        # Looked up after the login and permission checks (get() and post() run after
        # dispatch()), so a Reviewer gets a 403, not a 404. Someone else's project is a 404.
        projects = Project.objects.for_user(self.request.user)
        return get_object_or_404(projects, pk=self.kwargs['pk'])

    def get(self, request, *args, **kwargs):
        self.project  # noqa: B018  (404 before the form is shown)
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        self.project  # noqa: B018
        return super().post(request, *args, **kwargs)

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
        logger.info('%s queued training job %s.', self.request.user.username, job_id)
        messages.success(self.request, 'Training started in the background.')
        return response


class TrainingJobDetailView(RoleRequiredMixin, ReadOnlyMixin, NavSectionMixin, DetailView):
    """A job's progress. The page reloads itself every few seconds until the job is done."""

    permission_required = 'tracker.view_trainingjob'
    model = TrainingJob
    context_object_name = 'job'
    nav_section = 'projects'

    def get_queryset(self):
        return TrainingJob.objects.visible_to(self.request.user).select_related(
            'project__dataset', 'ml_model', 'run'
        )
