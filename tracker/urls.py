from django.urls import path

from . import views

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
    # <int:pk> is the primary key. DetailView looks for a `pk` argument.
    path('projects/<int:pk>/', views.ProjectDetailView.as_view(), name='project_detail'),
    path('runs/', views.RunListView.as_view(), name='run_list'),
    path('runs/<int:pk>/', views.RunDetailView.as_view(), name='run_detail'),
    path('health/', views.HealthView.as_view(), name='health'),
]
