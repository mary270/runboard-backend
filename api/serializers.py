"""Serializers: rows to JSON for answers, and JSON to checked values for writes.

A ModelSerializer does for JSON what a ModelForm does for HTML forms. It builds its fields
from the model, checks the data a client sends, and saves it. Fields marked read_only are
only sent out; the client can't set them.
"""

import copy

from django.core.exceptions import ValidationError as DjangoValidationError
from rest_framework import serializers

from tracker.models import Dataset, MLModel, Project, Run, Tag


class DatasetSerializer(serializers.ModelSerializer):
    class Meta:
        model = Dataset
        fields = ['slug', 'name', 'source', 'task', 'samples', 'features', 'classes']


class MLModelSerializer(serializers.ModelSerializer):
    # A @property on the model, so it is named here and is read-only.
    layer_sizes = serializers.ListField(child=serializers.IntegerField(), read_only=True)

    class Meta:
        model = MLModel
        fields = ['id', 'name', 'hidden_layers', 'layer_sizes']


class ProjectSerializer(serializers.ModelSerializer):
    """A project. A new one takes a name and a dataset slug; its owner is whoever creates it."""

    # A slug both ways: "digits" in the answer, and "digits" to choose the dataset.
    dataset = serializers.SlugRelatedField(slug_field='slug', queryset=Dataset.objects.all())
    # source= follows a relation: project.owner.username.
    owner = serializers.CharField(source='owner.username', read_only=True)

    class Meta:
        model = Project
        fields = [
            'id',
            'name',
            'dataset',
            'owner',
            'run_count',
            'best_accuracy',
            'created_at',
            'updated_at',
        ]
        # The owner isn't sent, so DRF can't check "one name per owner" itself. validate_name
        # does, with the same message as the website's form.
        validators = []

    def validate_name(self, name):
        user = self.context['request'].user
        if (
            Project.objects.filter(owner=user, name=name)
            .exclude(pk=getattr(self.instance, 'pk', None))
            .exists()
        ):
            raise serializers.ValidationError('You already have a project with this name.')
        return name


class RunSerializer(serializers.ModelSerializer):
    """A run. Writes take ids for the project and the model, and names for the tags."""

    # Set in __init__ to the user's own projects: nobody adds runs to someone else's.
    project = serializers.PrimaryKeyRelatedField(queryset=Project.objects.none())
    ml_model = serializers.PrimaryKeyRelatedField(queryset=MLModel.objects.all())
    # Tags are given by name, like in the scripts API. Only existing tags are accepted.
    tags = serializers.SlugRelatedField(
        many=True, slug_field='name', queryset=Tag.objects.all(), required=False
    )

    # Extra values for showing a run without more requests.
    project_name = serializers.CharField(source='project.name', read_only=True)
    dataset = serializers.CharField(source='project.dataset.slug', read_only=True)
    owner = serializers.CharField(source='project.owner.username', read_only=True)
    ml_model_name = serializers.CharField(source='ml_model.name', read_only=True)
    is_top = serializers.BooleanField(read_only=True)
    can_edit = serializers.SerializerMethodField()

    class Meta:
        model = Run
        fields = [
            'id',
            'name',
            'project',
            'project_name',
            'dataset',
            'owner',
            'ml_model',
            'ml_model_name',
            'optimizer',
            'learning_rate',
            'batch_size',
            'epochs',
            'accuracy',
            'loss',
            'notes',
            'tags',
            'is_top',
            'can_edit',
            'created_at',
            'updated_at',
        ]
        # The model checks that a name is used once per project (full_clean, below), with
        # the same message as the forms. DRF's own copy of that check is not needed.
        validators = []

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get('request')
        if request is not None:
            self.fields['project'].queryset = Project.objects.for_user(request.user)

    def get_can_edit(self, run):
        """Whether this user may change the run, so the frontend knows which buttons to show."""
        user = self.context['request'].user
        return run.project.owner_id == user.id and user.has_perm('tracker.change_run')

    def validate(self, attrs):
        """Run the model's own rules, the same ones the forms and the admin use.

        DRF checks each field, but not Model.clean() (batch size against the dataset) or
        the constraints. Run.save() calls full_clean() and would raise them as a Django
        ValidationError, which DRF does not turn into a 400. So they are checked here, on a
        copy, and come back as a 400 with a message per field.
        """
        run = copy.copy(self.instance) if self.instance else Run()
        for name, value in attrs.items():
            if name != 'tags':  # many-to-many values can't be set before the run is saved
                setattr(run, name, value)
        try:
            run.full_clean()
        except DjangoValidationError as error:
            raise serializers.ValidationError(serializers.as_serializer_error(error)) from error
        return attrs
