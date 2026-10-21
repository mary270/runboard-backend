from django.urls import path

from . import views

# The namespace for these URL names. Templates and views refer to them as
# "tracker:home", "tracker:dataset_detail", and so on.
app_name = 'tracker'

urlpatterns = [
    path('', views.home, name='home'),
    path('home/', views.legacy_home, name='legacy_home'),
    path('about/', views.about, name='about'),
    path('datasets/', views.dataset_list, name='dataset_list'),
    # <slug:slug> captures part of the address and passes it to the view as `slug`.
    path('datasets/<slug:slug>/', views.dataset_detail, name='dataset_detail'),
    path('health/', views.health, name='health'),
]
