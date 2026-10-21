from functools import wraps

from .middleware import unauthorized


def api_key_required(view):
    """Only let in requests that the API key middleware logged in.

    A logged-in browser session is not enough. API views are exempt from the CSRF check
    (a script has no CSRF token), so accepting the session cookie there would let another
    website send requests as the user.
    """

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if getattr(request, 'api_key', None) is None:
            return unauthorized('Send an API key in the header: "Authorization: Bearer <key>".')
        return view(request, *args, **kwargs)

    return wrapper
