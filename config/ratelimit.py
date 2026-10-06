"""Rate limiting: refuse a client that sends too many requests in a short time.

It stops someone guessing passwords at the login page, creating accounts in a loop, or a
broken script flooding the API. Each limit is a number of requests per period, counted
per client in Django's cache:

    @rate_limit('login', key=client_ip, methods=['POST'])

The numbers live in settings.RATE_LIMITS, e.g. {'login': (10, 300)}: 10 per 5 minutes.
A name missing from RATE_LIMITS has no limit. Over the limit, the answer is a 429 Too
Many Requests with a Retry-After header, which says how many seconds to wait.

The count uses fixed windows: the period is cut into slots (minute 0-1, 1-2, ...) and each
slot has its own counter, which the cache forgets when the slot is over.
"""

import logging
import time
from functools import wraps

from django.conf import settings
from django.core.cache import caches
from django.http import JsonResponse
from django.shortcuts import render

logger = logging.getLogger(__name__)


def client_ip(request):
    """The address the request came from.

    Behind a proxy every request comes from the proxy, and the real address is in a header
    such as X-Forwarded-For. That header can be faked by anyone, so it is only trusted
    when the deployment says so (not needed for this project yet).
    """
    return request.META.get('REMOTE_ADDR') or 'unknown'


def api_key_id(request):
    """Count each API key on its own, so one busy script doesn't block the others."""
    api_key = getattr(request, 'api_key', None)
    return f'key-{api_key.pk}' if api_key else f'ip-{client_ip(request)}'


def too_many_requests(request, retry_after):
    headers = {'Retry-After': str(retry_after)}
    if request.path.startswith('/api/'):
        return JsonResponse(
            {'error': f'Too many requests. Try again in {retry_after} seconds.'},
            status=429,
            headers=headers,
        )
    response = render(request, '429.html', {'retry_after': retry_after}, status=429)
    response['Retry-After'] = headers['Retry-After']
    return response


def rate_limit(name, key, methods=None):
    """A view decorator. key(request) names the client; methods limits which are counted."""

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            limit = settings.RATE_LIMITS.get(name)
            if limit is None or (methods and request.method not in methods):
                return view(request, *args, **kwargs)

            count, period = limit
            now = time.time()
            window = int(now // period)
            cache_key = f'ratelimit:{name}:{key(request)}:{window}'
            cache = caches['ratelimit']
            # add() only sets the key if it isn't there yet, so the first request of a
            # window starts the counter, and incr() adds one in a single cache operation.
            cache.add(cache_key, 0, timeout=period)
            try:
                used = cache.incr(cache_key)
            except ValueError:  # the key expired between add() and incr()
                cache.set(cache_key, 1, timeout=period)
                used = 1

            if used > count:
                retry_after = max(1, int((window + 1) * period - now))
                logger.warning(
                    'Rate limit "%s" reached by %s (%s requests in %s s).',
                    name,
                    key(request),
                    used,
                    period,
                )
                return too_many_requests(request, retry_after)
            return view(request, *args, **kwargs)

        return wrapper

    return decorator
