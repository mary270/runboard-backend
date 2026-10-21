from django.contrib import admin

from .models import Dataset, ImageDataset, MLModel, Project, Run, Tag, TopRun, TrainingJob


@admin.register(Dataset)
class DatasetAdmin(admin.ModelAdmin):
    list_display = ['name', 'slug', 'samples', 'features', 'classes']
    search_fields = ['name', 'slug']
    # Fill in the slug from the name while typing it.
    prepopulated_fields = {'slug': ['name']}


@admin.register(ImageDataset)
class ImageDatasetAdmin(DatasetAdmin):
    """Image datasets have the same fields as datasets, plus a width and a height."""

    list_display = [*DatasetAdmin.list_display, 'image_width', 'image_height']


@admin.register(MLModel)
class MLModelAdmin(admin.ModelAdmin):
    list_display = ['name', 'hidden_layers']
    search_fields = ['name']


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ['name', 'owner', 'dataset', 'run_count', 'best_accuracy', 'updated_at']
    list_filter = ['dataset']
    search_fields = ['name', 'owner__username']
    # created_at and updated_at are set by Django, so they can be shown but not edited.
    readonly_fields = ['run_count', 'best_accuracy', 'created_at', 'updated_at']


@admin.register(Tag)
class TagAdmin(admin.ModelAdmin):
    search_fields = ['name']


@admin.register(Run)
class RunAdmin(admin.ModelAdmin):
    list_display = [
        'name',
        'project',
        'ml_model',
        'optimizer',
        'learning_rate',
        'epochs',
        'accuracy',
        'loss',
    ]
    list_filter = ['optimizer', 'project__dataset', 'ml_model']
    search_fields = ['name', 'notes']
    readonly_fields = ['created_at', 'updated_at']
    # A two-list picker instead of a long multi-select box.
    filter_horizontal = ['tags']


@admin.register(TopRun)
class TopRunAdmin(RunAdmin):
    """A second admin section over the same table, through the TopRun proxy model.

    It lists only the top runs because the admin starts from the model's default manager,
    and TopRun's manager (TopRunManager) already leaves the other runs out.
    """

    def has_add_permission(self, request):
        # A proxy is another view of existing runs. New runs are added as ordinary runs.
        return False


@admin.register(TrainingJob)
class TrainingJobAdmin(admin.ModelAdmin):
    """Jobs can be looked at here, but not added.

    A job only starts when its task is sent, which the project's "Train a network" page
    does (with transaction.on_commit). A job added here would wait in Queued for ever,
    with a read-only status that couldn't even be fixed by hand.
    """

    list_display = ['pk', 'project', 'ml_model', 'optimizer', 'learning_rate', 'status', 'run']
    list_filter = ['status']
    list_select_related = ['project', 'ml_model', 'run']
    readonly_fields = [
        'status',
        'task_id',
        'run',
        'error',
        'started_at',
        'finished_at',
        'created_at',
        'updated_at',
    ]

    def has_add_permission(self, request):
        return False
