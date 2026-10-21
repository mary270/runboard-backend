from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth import views as auth_views
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.shortcuts import redirect
from django.urls import reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import CreateView, DetailView, UpdateView

from tracker.models import Run

from .forms import LoginForm, ProfileForm, SignUpForm
from .models import User


class LoginView(SuccessMessageMixin, auth_views.LoginView):
    """Show the login form and log the user in.

    After a successful login Django redirects to the ?next= address if there is a safe
    one (an address on this site), and to settings.LOGIN_REDIRECT_URL otherwise.
    """

    authentication_form = LoginForm
    template_name = 'accounts/login.html'
    # Someone who is already logged in is sent on instead of seeing the form again.
    redirect_authenticated_user = True
    success_message = 'Welcome back, %(username)s.'


class LogoutView(auth_views.LogoutView):
    """Log the user out. Django only allows this with a POST, so a link can't do it."""

    def post(self, request, *args, **kwargs):
        response = super().post(request, *args, **kwargs)
        # The session was cleared by logout(), so this message travels in a cookie.
        messages.success(request, 'You have been logged out.')
        return response


class SignUpView(CreateView):
    """Create an account, then log the new user in straight away.

    Like the login page, it keeps a ?next= address (passed on from the login page's "Sign
    up" link), and goes there afterwards if it is on this site.
    """

    form_class = SignUpForm
    template_name = 'accounts/signup.html'
    success_url = reverse_lazy('tracker:home')

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect(self.get_success_url())
        return super().dispatch(request, *args, **kwargs)

    def get_next_url(self):
        """The ?next= address, only if it is on this site (anyone can write a link)."""
        candidate = self.request.POST.get('next') or self.request.GET.get('next', '')
        if url_has_allowed_host_and_scheme(
            candidate,
            allowed_hosts={self.request.get_host()},
            require_https=self.request.is_secure(),
        ):
            return candidate
        return ''

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context['next'] = self.get_next_url()
        return context

    def get_success_url(self):
        return self.get_next_url() or str(self.success_url)

    def form_valid(self, form):
        response = super().form_valid(form)  # saves the user, hashing the password
        login(self.request, self.object)
        messages.success(self.request, f'Welcome, {self.object.username}. Your account is ready.')
        return response


class ProfileView(LoginRequiredMixin, DetailView):
    """The logged-in user's own profile.

    There is no id in the address. get_object() returns request.user, so a user can only
    ever see and edit their own profile.
    """

    model = User
    template_name = 'accounts/profile.html'
    context_object_name = 'profile'

    def get_object(self, queryset=None):
        return self.request.user

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        runs = Run.objects.filter(project__owner=self.request.user)
        context['project_count'] = self.request.user.projects.count()
        context['run_count'] = runs.count()
        context['best_run'] = runs.first()  # Run is ordered best accuracy first
        return context


class ProfileUpdateView(LoginRequiredMixin, SuccessMessageMixin, UpdateView):
    form_class = ProfileForm
    template_name = 'accounts/profile_form.html'
    success_url = reverse_lazy('accounts:profile')
    success_message = 'Your profile was updated.'

    def get_object(self, queryset=None):
        return self.request.user
