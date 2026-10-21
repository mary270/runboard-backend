from django.urls import path

from . import views

app_name = 'accounts'

urlpatterns = [
    path('login/', views.LoginView.as_view(), name='login'),
    path('logout/', views.LogoutView.as_view(), name='logout'),
    path('signup/', views.SignUpView.as_view(), name='signup'),
    path('profile/', views.ProfileView.as_view(), name='profile'),
    path('profile/edit/', views.ProfileUpdateView.as_view(), name='profile_edit'),
    path('api-keys/new/', views.ApiKeyCreateView.as_view(), name='api_key_create'),
    path('api-keys/<int:pk>/revoke/', views.ApiKeyRevokeView.as_view(), name='api_key_revoke'),
]
