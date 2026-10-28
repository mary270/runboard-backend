"""How the REST API knows who is asking.

DRF tries each class in REST_FRAMEWORK['DEFAULT_AUTHENTICATION_CLASSES'] in order, and the
first one that returns (user, auth) wins:

1. ApiKeyAuthentication: "Authorization: Bearer rb_...", for scripts.
2. SessionAuthentication: the session cookie Django sets at login, for the browser. DRF
   checks the CSRF token on every write made this way, because a browser sends the cookie
   by itself, even with a request another site made it send.
"""

from rest_framework.authentication import BaseAuthentication


class ApiKeyAuthentication(BaseAuthentication):
    """Use the API key that ApiKeyAuthenticationMiddleware already checked.

    The middleware runs first, for every address under /api/: it finds the key, answers a
    wrong one with 401, and sets request.api_key. This class only hands that result to
    DRF, so a key is checked in one place. A key is sent in a header that a browser never
    adds on its own, so these requests need no CSRF token.
    """

    def authenticate(self, request):
        # request is DRF's Request. The Django request it wraps is request._request.
        api_key = getattr(request._request, 'api_key', None)
        if api_key is None:
            return None  # no key: let the next class try
        return api_key.user, api_key

    def authenticate_header(self, request):
        # With a WWW-Authenticate value, DRF answers "not logged in" with 401, not 403.
        # The frontend uses 401 to send the visitor to the login page.
        return 'Bearer'
