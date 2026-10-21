"""Custom middleware.

Middleware is code that every request passes through on its way to the view, and every
response passes through on its way back. The classes in settings.MIDDLEWARE wrap each
other like layers: the first one listed sees the request first and the response last.

A middleware class gets the next layer (`get_response`) once, when the server starts,
and is then called once per request.
"""

import logging

from django.http import JsonResponse
from django.utils import timezone

from config.ratelimit import client_ip

from .models import ApiKey

logger = logging.getLogger(__name__)

# The only addresses where an API key logs a request in.
API_PREFIX = '/api/'


def unauthorized(message):
    """A 401 answer. WWW-Authenticate tells the client which kind of credentials to send."""
    return JsonResponse({'error': message}, status=401, headers={'WWW-Authenticate': 'Bearer'})


class ApiKeyAuthenticationMiddleware:
    """Log a request in with an API key: "Authorization: Bearer rb_...".

    Scripts can't fill in a login form or keep a session cookie, so they send a key with
    every request instead. This must come after Django's AuthenticationMiddleware, which
    sets request.user from the session first. When there is a key, its user replaces it.

    Keys only count under API_PREFIX. Everywhere else the header is ignored, so a key works
    for the API and nothing more: someone holding a leaked key can't open the site's pages,
    such as the one that creates new keys, and revoking the leaked key locks them out.

    On an API address:
    - No Authorization header, or another scheme: nothing changes.
    - A valid key: request.user is the key's user, and request.api_key is the key.
    - A wrong or revoked key: a 401 straight away. The view is never called, and the
      request does not fall back to a session.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Code before get_response() runs on the way in.
        request.api_key = None
        scheme, _, raw_key = request.headers.get('Authorization', '').partition(' ')
        # path_info is the address inside the site, so this holds under a URL prefix too.
        if request.path_info.startswith(API_PREFIX) and scheme.lower() == 'bearer':
            api_key = ApiKey.find_active(raw_key.strip())
            if api_key is None:
                # Only the start of the key is logged. A log must never hold a usable key.
                logger.warning(
                    'Refused an API key starting %r from %s.',
                    raw_key.strip()[:10],
                    client_ip(request),
                )
                return unauthorized('The API key is not valid, or it has been revoked.')
            # update() on a filter writes one column without loading or saving the row.
            ApiKey.objects.filter(pk=api_key.pk).update(last_used_at=timezone.now())
            request.user = api_key.user
            request.api_key = api_key

        response = self.get_response(request)
        # Code after get_response() runs on the way out. Nothing is needed here.
        return response
