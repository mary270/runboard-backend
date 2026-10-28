"""Logging in from the React frontend: /api/v1/auth/...

React can't use the login page: it needs JSON answers. These views do the same as the
pages in accounts/views.py, with the same forms, rate limits, and signals, and answer in
JSON. The login is still Django's session: after a login the browser holds the session
cookie and sends it with every request, so the rest of the API knows who is asking.

    GET  csrf/     sets the CSRF cookie, and returns the token to send back
    POST login/    {"username", "password"}       -> the user, and a new CSRF token
    POST logout/                                   -> 204
    GET  me/       the user who is logged in, or 401
    POST signup/   {"username", "password1", "password2"} -> 201, logged in

Every POST needs the CSRF token in the X-CSRFToken header. Without it another site could
make a visitor's browser log in or out here (login CSRF).
"""

from django.contrib.auth import login, logout
from django.middleware.csrf import get_token
from django.utils.decorators import method_decorator
from rest_framework import status
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.forms import LoginForm, SignUpForm
from accounts.roles import role_of
from config.ratelimit import client_ip, limit_failed_logins, login_account_and_ip, rate_limit

# The permissions the frontend needs to know which buttons to show.
SHOWN_PERMISSIONS = {
    'add_project': 'tracker.add_project',
    'add_run': 'tracker.add_run',
    'change_run': 'tracker.change_run',
    'delete_run': 'tracker.delete_run',
    'view_all_runs': 'tracker.view_all_runs',
}


def user_data(user):
    return {
        'id': user.pk,
        'username': user.username,
        'display_name': user.display_name,
        'role': role_of(user),
        'permissions': {name: user.has_perm(perm) for name, perm in SHOWN_PERMISSIONS.items()},
    }


def check_csrf(request):
    """Check the CSRF token, also for a visitor who isn't logged in yet.

    DRF's SessionAuthentication only checks it for a logged-in user, and DRF views are
    exempt from Django's own check, so the login and sign-up views call this. A missing or
    wrong token raises PermissionDenied, which DRF answers with a 403 in JSON.
    """
    SessionAuthentication().enforce_csrf(request)


def form_errors(form):
    """A form's errors in DRF's shape: {"field": ["message"], "non_field_errors": [...]}."""
    errors = {field: list(messages) for field, messages in form.errors.items()}
    if '__all__' in errors:
        errors['non_field_errors'] = errors.pop('__all__')
    return errors


class CsrfView(APIView):
    """Give the frontend a CSRF token before its first POST."""

    permission_classes = [AllowAny]

    def get(self, request):
        # get_token() also makes CsrfViewMiddleware set the csrftoken cookie on the answer.
        return Response({'csrf_token': get_token(request._request)})


# The same three limits as the login page (accounts/views.py). They read the username from
# the JSON body too (config/ratelimit.py, posted_username).
@method_decorator(rate_limit('login', key=client_ip, methods=['POST']), name='dispatch')
@method_decorator(
    rate_limit('login_user', key=login_account_and_ip, methods=['POST']), name='dispatch'
)
@method_decorator(limit_failed_logins, name='dispatch')
class LoginView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        check_csrf(request)
        # The login page's form: authenticate(), inactive users refused, and a failed try
        # sends user_login_failed, which counts it for the backstop limit.
        form = LoginForm(request._request, data=request.data)
        if not form.is_valid():
            return Response(form_errors(form), status=status.HTTP_400_BAD_REQUEST)
        login(request._request, form.get_user())
        # login() gives the session a new key and the visitor a new CSRF token, so the old
        # token no longer works. The new one is in the answer.
        return Response(
            {'user': user_data(form.get_user()), 'csrf_token': get_token(request._request)}
        )


class LogoutView(APIView):
    # Logged in with the session, so SessionAuthentication checks the CSRF token itself.
    permission_classes = [IsAuthenticated]

    def post(self, request):
        logout(request._request)
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    """Who is logged in. The frontend asks this when it starts: 401 means show the login."""

    def get(self, request):
        return Response(user_data(request.user))


@method_decorator(rate_limit('signup', key=client_ip, methods=['POST']), name='dispatch')
class SignUpView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        check_csrf(request)
        if request.user.is_authenticated:
            return Response(
                {'detail': 'You are already logged in.'}, status=status.HTTP_400_BAD_REQUEST
            )
        # The sign-up page's form: password rules, a unique username. The new user gets
        # the Researcher role from the post_save signal (accounts/signals.py).
        form = SignUpForm(data=request.data)
        if not form.is_valid():
            return Response(form_errors(form), status=status.HTTP_400_BAD_REQUEST)
        user = form.save()
        login(request._request, user)
        return Response(
            {'user': user_data(user), 'csrf_token': get_token(request._request)},
            status=status.HTTP_201_CREATED,
        )
