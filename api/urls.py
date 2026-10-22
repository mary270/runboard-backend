"""URLs for the REST API, under /api/v1/.

A router builds the URLs from the viewsets. DefaultRouter also adds a root page at
/api/v1/ that lists them, and DRF's browsable API shows every address as a web page. The
login views are plain APIViews, so they get their own path()s.
"""

from django.urls import path
from rest_framework.routers import DefaultRouter

from . import auth_views, views

app_name = 'api'

router = DefaultRouter()
router.register('runs', views.RunViewSet, basename='run')
router.register('projects', views.ProjectViewSet, basename='project')
router.register('models', views.MLModelViewSet, basename='mlmodel')
router.register('datasets', views.DatasetViewSet, basename='dataset')

urlpatterns = [
    path('auth/csrf/', auth_views.CsrfView.as_view(), name='auth-csrf'),
    path('auth/login/', auth_views.LoginView.as_view(), name='auth-login'),
    path('auth/logout/', auth_views.LogoutView.as_view(), name='auth-logout'),
    path('auth/me/', auth_views.MeView.as_view(), name='auth-me'),
    path('auth/signup/', auth_views.SignUpView.as_view(), name='auth-signup'),
    *router.urls,
]
