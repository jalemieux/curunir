"""The caller's address, for rate limits and analytics.

Render's proxy appends the address it saw to the end of `X-Forwarded-For`; whatever the caller
wrote stays in front of it. So the first value is the caller's own claim and the last one (behind
one proxy) is the proxy's. `trusted_proxy_hops` is how many proxies sit in front of the app.
"""

import re
import time
from collections import defaultdict, deque

from fastapi import Request

from portal.config import settings

_IP_SHAPE_RE = re.compile(r"^[0-9a-fA-F:.]{1,45}$")


def client_ip(request: Request) -> str:
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        parts = [p.strip() for p in fwd.split(",")]
        hops = max(settings.trusted_proxy_hops, 1)
        value = parts[-hops] if len(parts) >= hops else parts[0]
        return value if _IP_SHAPE_RE.match(value) else "unknown"
    return request.client.host if request.client else "unknown"


class RateLimit:
    """Per-address limit: `settings.rate_limit_per_min` calls in any 60 seconds.

    Each route group makes its own, so page views cannot use up a sign-up's allowance.
    """

    def __init__(self) -> None:
        self.buckets: dict[str, deque[float]] = defaultdict(lambda: deque(maxlen=64))
        self._next_sweep = 0.0

    def __call__(self, ip: str) -> bool:
        now = time.monotonic()
        if now >= self._next_sweep:  # an address that stopped calling must not stay in the dict
            for key in [k for k, b in self.buckets.items() if not b or now - b[-1] > 60]:
                del self.buckets[key]
            self._next_sweep = now + 60
        bucket = self.buckets[ip]
        while bucket and now - bucket[0] > 60:
            bucket.popleft()
        if len(bucket) >= settings.rate_limit_per_min:
            return True
        bucket.append(now)
        return False
