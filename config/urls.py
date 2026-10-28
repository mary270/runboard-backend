"""Root URL configuration.

Django starts here for every request. Each app keeps its own urls.py, and include()
plugs those URLs in, so this file stays short as the project grows.
https://docs.djangoproject.com/en/6.1/topics/http/urls/
"""

from django.contrib import admin
from django.urls import include, path

urlpatterns = [
    path('admin/', admin.site.urls),
    path('accounts/', include('accounts.urls')),
    path('api/v1/', include('api.urls')),
    path('', include('tracker.urls')),
]
