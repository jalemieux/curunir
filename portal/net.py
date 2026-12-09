"""The caller's address, for rate limits and analytics.

Render's proxy appends the address it saw to the end of `X-Forwarded-For`; whatever the caller
wrote stays in front of it. So the first value is the caller's own claim and the last one (behind
one proxy) is the proxy's. `trusted_proxy_hops` is how many proxies sit in front of the app.
"""

import re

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
