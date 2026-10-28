"""Rate limits for the REST API.

DRF's throttles do the same job as config/ratelimit.py: count a client's requests in a time
window and answer 429 with a Retry-After header past the limit. This one takes its numbers
from settings.RATE_LIMITS and uses the same cache, so every limit is set in one place.
"""

from django.conf import settings
from django.core.cache import caches
from rest_framework.throttling import SimpleRateThrottle

from accounts.models import ApiKey
from config.ratelimit import client_ip


class RateLimitThrottle(SimpleRateThrottle):
    scope = 'api_v1'

    @property
    def cache(self):
        return caches['ratelimit']

    def get_rate(self):
        # RATE_LIMITS holds (requests, seconds). Missing: no limit, and DRF lets it through.
        return settings.RATE_LIMITS.get(self.scope)

    def parse_rate(self, rate):
        return (None, None) if rate is None else rate

    def get_cache_key(self, request, view):
        """Count each API key, each user, or else each address, on its own."""
        if isinstance(request.auth, ApiKey):
            ident = f'key-{request.auth.pk}'
        elif request.user.is_authenticated:
            ident = f'user-{request.user.pk}'
        else:
            ident = f'ip-{client_ip(request._request)}'
        return self.cache_format % {'scope': self.scope, 'ident': ident}
