"""The REST API's views.

A ViewSet is one class for all the actions on a kind of row: list, retrieve, create,
update, partial_update and destroy. The router in urls.py turns it into URLs:

    GET /runs/       list      POST /runs/        create
    GET /runs/7/     retrieve  PATCH /runs/7/     partial_update
    PUT /runs/7/     update    DELETE /runs/7/    destroy

Each viewset only says which rows (get_queryset), how to turn them into JSON
(serializer_class), and who may do what (permission_classes).
"""

from rest_framework import viewsets
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import IsAuthenticated

from tracker.models import Dataset, MLModel, Project, Run

from .permissions import OwnerCanChange, RolePermissions
from .serializers import DatasetSerializer, MLModelSerializer, ProjectSerializer, RunSerializer


class RunViewSet(viewsets.ModelViewSet):
    """Runs, best first. Filters: ?project=<id>, ?dataset=<slug>, ?optimizer=adam, ?top=true."""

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


class ProjectViewSet(viewsets.ReadOnlyModelViewSet):
    """Projects the user can see, for example to choose one when adding a run."""

    serializer_class = ProjectSerializer
    permission_classes = [RolePermissions]

    def get_queryset(self):
        return Project.objects.visible_to(self.request.user).select_related('dataset', 'owner')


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
