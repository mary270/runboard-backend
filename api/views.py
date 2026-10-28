"""The REST API's views.

A ViewSet is one class for all the actions on a kind of row: list, retrieve, create,
update, partial_update and destroy. The router in urls.py turns it into URLs:

    GET /runs/       list      POST /runs/        create
    GET /runs/7/     retrieve  PATCH /runs/7/     partial_update
    PUT /runs/7/     update    DELETE /runs/7/    destroy

Each viewset only says which rows (get_queryset), how to turn them into JSON
(serializer_class), and who may do what (permission_classes).
"""

from django.db import transaction
from rest_framework import mixins, status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response

from tracker.models import Dataset, MLModel, Project, Run

from .permissions import OwnerCanChange, RolePermissions
from .serializers import DatasetSerializer, MLModelSerializer, ProjectSerializer, RunSerializer

# The most runs one import may hold, so one request can't keep the server busy for long.
IMPORT_LIMIT = 500


class RunViewSet(viewsets.ModelViewSet):
    """Runs, best first. Filters: ?project=<id>, ?dataset=<slug>, ?optimizer=adam, ?top=true.

    Also POST /runs/import/, for many runs at once (see import_runs).
    """

    serializer_class = RunSerializer
    permission_classes = [RolePermissions, OwnerCanChange]

    def get_queryset(self):
        # Only what the user may see: their own runs, or everyone's for a Reviewer or Admin.
        # A run they can't see is a 404, so its existence isn't given away.
        runs = Run.objects.visible_to(self.request.user).with_related()
        params = self.request.query_params
        if 'project' in params:
            if not params['project'].isdigit():
                raise ValidationError({'project': 'Give a project id, for example ?project=3.'})
            runs = runs.filter(project_id=int(params['project']))
        if 'dataset' in params:
            runs = runs.filter(project__dataset__slug=params['dataset'])
        if 'optimizer' in params:
            runs = runs.filter(optimizer=params['optimizer'])
        if params.get('top') == 'true':
            runs = runs.top()
        return runs

    @action(detail=False, methods=['post'], url_path='import', url_name='import')
    def import_runs(self, request):
        """Add many runs to one of the user's projects: {"project": 3, "runs": [{...}, ...]}.

        Each run is checked by the same RunSerializer as a single POST, so the same rules
        apply. A run that breaks one is skipped, not the whole file, and the answer says
        which and why: {"created": [...], "skipped": [{"index", "name", "errors"}]}.

        @action adds this address to the viewset, next to the ones the router makes. It is
        a POST on the Run model, so RolePermissions asks for add_run, as for one run.
        """
        project_id = request.data.get('project')
        rows = request.data.get('runs')
        if not Project.objects.for_user(request.user).filter(pk=project_id).exists():
            raise ValidationError({'project': 'Choose one of your own projects.'})
        if not isinstance(rows, list):
            raise ValidationError({'runs': 'Send a list of runs.'})
        if len(rows) > IMPORT_LIMIT:
            raise ValidationError({'runs': f'Import at most {IMPORT_LIMIT} runs at a time.'})

        created, skipped = [], []
        # Runs are saved one by one, so a run named like one earlier in the same file is
        # caught by the "one name per project" rule. The transaction keeps an unexpected
        # error from leaving half a file saved.
        with transaction.atomic():
            for index, row in enumerate(rows):
                data = {**row, 'project': project_id} if isinstance(row, dict) else row
                serializer = self.get_serializer(data=data)
                if serializer.is_valid():
                    created.append(serializer.save())
                else:
                    name = row.get('name') if isinstance(row, dict) else None
                    skipped.append({'index': index, 'name': name, 'errors': serializer.errors})

        status_code = status.HTTP_201_CREATED if created else status.HTTP_200_OK
        return Response(
            {'created': self.get_serializer(created, many=True).data, 'skipped': skipped},
            status=status_code,
        )


class ProjectViewSet(
    mixins.CreateModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """Projects the user can see, and new ones (POST), so a run has a project to go in.

    A viewset is built from mixins, one per action. These three give list, retrieve, and
    create; leaving out the update and destroy mixins means PUT, PATCH, and DELETE answer
    405. Creating needs the add_project permission, which a Reviewer doesn't have.
    """

    serializer_class = ProjectSerializer
    permission_classes = [RolePermissions]

    def get_queryset(self):
        return Project.objects.visible_to(self.request.user).select_related('dataset', 'owner')

    def perform_create(self, serializer):
        # The owner is never taken from the request: a new project is always the user's own.
        serializer.save(owner=self.request.user)


class MLModelViewSet(viewsets.ReadOnlyModelViewSet):
    """The network shapes a run can use. The same for everyone."""

    serializer_class = MLModelSerializer
    permission_classes = [IsAuthenticated]
    queryset = MLModel.objects.all()


class DatasetViewSet(viewsets.ReadOnlyModelViewSet):
    """The datasets, looked up by slug: /datasets/digits/."""

    serializer_class = DatasetSerializer
    permission_classes = [IsAuthenticated]
    queryset = Dataset.objects.all()
    lookup_field = 'slug'
