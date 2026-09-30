from django.contrib import admin

from .models import Dataset, MLModel, Project, Run, Tag


@admin.register(Dataset)
class DatasetAdmin(admin.ModelAdmin):
    list_display = ['name', 'slug', 'samples', 'features', 'classes']
    search_fields = ['name', 'slug']
    # Fill in the slug from the name while typing it.
    prepopulated_fields = {'slug': ['name']}


@admin.register(MLModel)
class MLModelAdmin(admin.ModelAdmin):
    list_display = ['name', 'hidden_layers']
    search_fields = ['name']


@admin.register(Project)
class ProjectAdmin(admin.ModelAdmin):
    list_display = ['name', 'owner', 'dataset', 'created_at']
    list_filter = ['dataset']
    search_fields = ['name', 'owner__username']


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
    # A two-list picker instead of a long multi-select box.
    filter_horizontal = ['tags']
