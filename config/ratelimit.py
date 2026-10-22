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

import hashlib
import ipaddress
import json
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

    Behind a proxy or load balancer, REMOTE_ADDR is the proxy's address for every request,
    so a limit per address would be one limit for the whole site. Each proxy adds the
    address it received the request from to the end of X-Forwarded-For. With NUM_PROXIES
    trusted proxies, the last NUM_PROXIES entries were written by them, and the first of
    those is the real client. Anything further left came from the client and can be faked,
    so it is never used. Without NUM_PROXIES the header is ignored.
    """
    proxies = settings.NUM_PROXIES
    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    if proxies and forwarded:
        addresses = [address.strip() for address in forwarded.split(',') if address.strip()]
        if len(addresses) >= proxies:
            candidate = addresses[-proxies]
            try:
                ipaddress.ip_address(candidate)
            except ValueError:
                pass
            else:
                return candidate
    return request.META.get('REMOTE_ADDR') or 'unknown'


def posted_username(request):
    """The username sent to log in: from the login form, or from the JSON body that the
    REST API's login gets (request.POST is empty for JSON)."""
    name = request.POST.get('username')
    if name is None and request.content_type == 'application/json':
        try:
            data = json.loads(request.body or b'{}')
        except (ValueError, UnicodeDecodeError):
            return ''
        name = data.get('username') if isinstance(data, dict) else None
    return name if isinstance(name, str) else ''


def login_account(request):
    """The account being tried: the lower-cased username, hashed for the cache key.

    No username means nothing to count.
    """
    name = posted_username(request).strip().lower()
    if not name:
        return None
    return 'user-' + hashlib.sha256(name.encode()).hexdigest()[:32]


def login_account_and_ip(request):
    """The account being tried, from this address.

    Counting per username alone would let anyone who knows a username keep its owner
    locked out, by sending wrong passwords for it. Counted per username and address, the
    tries only limit the address they come from.
    """
    account = login_account(request)
    return None if account is None else f'{account}-ip-{client_ip(request)}'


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


def _cache_key(name, identity, period, now):
    return f'ratelimit:{name}:{identity}:{int(now // period)}'


def _retry_after(period, now):
    return max(1, int((int(now // period) + 1) * period - now))


def count_failed_login(request):
    """Count one failed login for the account, from any address.

    Called from the user_login_failed signal, so only real failures count: a correct
    password never adds to it.
    """
    limit = settings.RATE_LIMITS.get('login_failures')
    account = login_account(request)
    if limit is None or account is None:
        return
    _count, period = limit
    cache_key = _cache_key('login_failures', account, period, time.time())
    cache = caches['ratelimit']
    cache.add(cache_key, 0, timeout=period)
    try:
        cache.incr(cache_key)
    except ValueError:
        cache.set(cache_key, 1, timeout=period)


def limit_failed_logins(view):
    """A per-account backstop: refuse logins to an account that failed too often.

    It is much looser than the per-address limits (RATE_LIMITS['login_failures']) and
    counts only failures, so mistyping never gets near it. It stops someone with many
    addresses from guessing one account's password.
    """

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        limit = settings.RATE_LIMITS.get('login_failures')
        account = login_account(request) if request.method == 'POST' else None
        if limit is not None and account is not None:
            count, period = limit
            now = time.time()
            failures = caches['ratelimit'].get(
                _cache_key('login_failures', account, period, now), 0
            )
            if failures >= count:
                logger.warning(
                    'Too many failed logins for %s (%s in %s s).', account, failures, period
                )
                return too_many_requests(request, _retry_after(period, now))
        return view(request, *args, **kwargs)

    return wrapper


def rate_limit(name, key, methods=None):
    """A view decorator. key(request) names the client (None: not counted); methods limits
    which methods are counted.
    """

    def decorator(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            limit = settings.RATE_LIMITS.get(name)
            if limit is None or (methods and request.method not in methods):
                return view(request, *args, **kwargs)

            identity = key(request)
            if identity is None:
                return view(request, *args, **kwargs)
            count, period = limit
            now = time.time()
            cache_key = _cache_key(name, identity, period, now)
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
                retry_after = _retry_after(period, now)
                logger.warning(
                    'Rate limit "%s" reached by %s (%s requests in %s s).',
                    name,
                    identity,
                    used,
                    period,
                )
                return too_many_requests(request, retry_after)
            return view(request, *args, **kwargs)

        return wrapper

    return decorator
