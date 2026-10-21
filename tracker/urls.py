from django.urls import path

from . import api, views

# The namespace for these URL names. Templates and views refer to them as
# "tracker:home", "tracker:dataset_detail", and so on.
app_name = 'tracker'

# Class-based views are added with as_view(), which returns a function Django can call.
urlpatterns = [
    path('', views.HomeView.as_view(), name='home'),
    path('home/', views.LegacyHomeView.as_view(), name='legacy_home'),
    path('about/', views.AboutView.as_view(), name='about'),
    path('datasets/', views.DatasetListView.as_view(), name='dataset_list'),
    # <slug:slug> captures part of the address. DetailView looks for a `slug` argument.
    path('datasets/<slug:slug>/', views.DatasetDetailView.as_view(), name='dataset_detail'),
    path('projects/', views.ProjectListView.as_view(), name='project_list'),
    path('projects/new/', views.ProjectCreateView.as_view(), name='project_create'),
    # <int:pk> is the primary key. DetailView looks for a `pk` argument.
    path('projects/<int:pk>/', views.ProjectDetailView.as_view(), name='project_detail'),
    path(
        'projects/<int:pk>/train/',
        views.TrainingJobCreateView.as_view(),
        name='training_job_create',
    ),
    path('jobs/<int:pk>/', views.TrainingJobDetailView.as_view(), name='training_job_detail'),
    path('runs/', views.RunListView.as_view(), name='run_list'),
    path('runs/new/', views.RunCreateView.as_view(), name='run_create'),
    path('runs/compare/', views.run_compare, name='run_compare'),
    path('runs/<int:pk>/', views.RunDetailView.as_view(), name='run_detail'),
    path('runs/<int:pk>/edit/', views.RunUpdateView.as_view(), name='run_update'),
    path('runs/<int:pk>/delete/', views.RunDeleteView.as_view(), name='run_delete'),
    path('health/', views.HealthView.as_view(), name='health'),
    path('api/runs/', api.runs_api, name='api_runs'),
]
