from django.contrib import messages
from django.contrib.auth import login
from django.contrib.auth import views as auth_views
from django.contrib.auth.mixins import LoginRequiredMixin
from django.contrib.messages.views import SuccessMessageMixin
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse_lazy
from django.utils.decorators import method_decorator
from django.utils.http import url_has_allowed_host_and_scheme
from django.views import View
from django.views.decorators.cache import never_cache
from django.views.generic import CreateView, DetailView, FormView, UpdateView

from config.ratelimit import client_ip, limit_failed_logins, login_account_and_ip, rate_limit
from tracker.models import Run

from .forms import ApiKeyForm, LoginForm, ProfileForm, SignUpForm
from .models import ApiKey, User


# Only POSTs count: looking at the form is free, trying a password is not. Three limits:
# per address; per username from that address (so nobody can lock another user out); and a
# loose backstop per account that counts only failed logins (so many addresses can't keep
# guessing one account's password).
@method_decorator(rate_limit('login', key=client_ip, methods=['POST']), name='dispatch')
@method_decorator(
    rate_limit('login_user', key=login_account_and_ip, methods=['POST']), name='dispatch'
)
@method_decorator(limit_failed_logins, name='dispatch')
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


@method_decorator(rate_limit('signup', key=client_ip, methods=['POST']), name='dispatch')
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
        runs = Run.objects.for_user(self.request.user)
        context['project_count'] = self.request.user.projects.count()
        context['run_count'] = runs.count()
        context['best_run'] = runs.first()  # Run is ordered best accuracy first
        context['api_keys'] = self.request.user.api_keys.all()
        context['api_key_form'] = ApiKeyForm()
        return context


class ProfileUpdateView(LoginRequiredMixin, SuccessMessageMixin, UpdateView):
    form_class = ProfileForm
    template_name = 'accounts/profile_form.html'
    success_url = reverse_lazy('accounts:profile')
    success_message = 'Your profile was updated.'

    def get_object(self, queryset=None):
        return self.request.user


# never_cache: the page with the new key must not be kept by the browser or a proxy.
@method_decorator(never_cache, name='dispatch')
class ApiKeyCreateView(LoginRequiredMixin, FormView):
    """Create an API key and show it once.

    The page is rendered straight from the POST, not after a redirect, so the key is never
    stored anywhere: not in the database, the session, or a message.
    """

    form_class = ApiKeyForm
    template_name = 'accounts/api_key_form.html'

    def form_valid(self, form):
        api_key, raw_key = ApiKey.generate(self.request.user, form.cleaned_data['name'])
        context = {'api_key': api_key, 'raw_key': raw_key}
        return render(self.request, 'accounts/api_key_created.html', context)


class ApiKeyRevokeView(LoginRequiredMixin, View):
    """Revoke one of the user's own keys. POST only, because it changes data."""

    http_method_names = ['post']

    def post(self, request, pk):
        api_key = get_object_or_404(request.user.api_keys, pk=pk, revoked_at__isnull=True)
        api_key.revoke()
        messages.success(request, f'The key "{api_key.name}" was revoked.')
        return redirect('accounts:profile')
