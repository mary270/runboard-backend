"""View decorators.

A decorator is a function that takes a function and returns a new one that wraps it:

    @server_timing
    def my_view(request): ...

is the same as `my_view = server_timing(my_view)`. The wrapper can run code before the
view, after it, or instead of it. functools.wraps copies the view's name and docstring to
the wrapper, so error messages and debugging still show the real view.

A decorator that takes arguments, such as @redirect_on(SomeError, to='...'), is one more
level: a function that returns the decorator.
"""

import time
from functools import wraps

from django.contrib import messages
from django.shortcuts import redirect
from django.utils.http import url_has_allowed_host_and_scheme


def server_timing(view):
    """Measure how long the view takes and send it in a Server-Timing header.

    The browser's developer tools show it under Network > Timing.

    A class-based view such as ListView returns a TemplateResponse, which is rendered
    after the view has returned, and its main query only runs when the template reads
    the rows (QuerySets are lazy). Most of the time is spent there, so for an unrendered
    response the clock stops in a post-render callback, once the HTML exists.
    """

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        start = time.perf_counter()
        response = view(request, *args, **kwargs)

        def add_header(rendered):
            milliseconds = (time.perf_counter() - start) * 1000
            rendered['Server-Timing'] = f'view;dur={milliseconds:.1f}'

        # A plain HttpResponse has no is_rendered: it is finished already.
        if getattr(response, 'is_rendered', True):
            add_header(response)
        else:
            response.add_post_render_callback(add_header)
        return response

    return wrapper


def redirect_on(*exception_classes, to):
    """Catch these exceptions, show their message, and send the user back.

    "Back" is the page the user came from (the Referer header) when it is on this site,
    and the URL name `to` otherwise. The Referer is checked like ?next= at login: it can be
    set by anyone, so it must not send users to another site.
    """

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            try:
                return view(request, *args, **kwargs)
            except exception_classes as error:
                messages.error(request, str(error))
                previous = request.headers.get('referer', '')
                if url_has_allowed_host_and_scheme(
                    previous, allowed_hosts={request.get_host()}, require_https=request.is_secure()
                ):
                    return redirect(previous)
                return redirect(to)

        return wrapper

    return decorator
