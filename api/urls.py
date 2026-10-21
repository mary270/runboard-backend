"""URLs for the REST API, under /api/v1/.

A router builds the URLs from the viewsets. DefaultRouter also adds a root page at
/api/v1/ that lists them, and DRF's browsable API shows every address as a web page.
"""

from rest_framework.routers import DefaultRouter

from . import views

app_name = 'api'

router = DefaultRouter()
router.register('runs', views.RunViewSet, basename='run')
router.register('projects', views.ProjectViewSet, basename='project')
router.register('models', views.MLModelViewSet, basename='mlmodel')
router.register('datasets', views.DatasetViewSet, basename='dataset')

urlpatterns = router.urls
