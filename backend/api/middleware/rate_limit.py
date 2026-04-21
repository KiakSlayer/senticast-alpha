"""
api/middleware/rate_limit.py — Redis fixed-window rate limiter.

Returns a FastAPI dependency factory. Usage:

    from api.middleware.rate_limit import rate_limit

    @router.get(
        "/v1/assets/{symbol}/sentiment",
        dependencies=[Depends(rate_limit(limit_per_minute=60, endpoint="sentiment"))],
    )

Keying: one counter per (client_ip, endpoint, minute_bucket). The minute
bucket is the UTC epoch minute — keys rotate naturally at the top of each
minute and auto-expire via the EXPIRE set on first INCR.

Client IP is taken from X-Forwarded-For (first hop) when present, falling
back to request.client.host. At Phase 1 the API is not behind a reverse
proxy, but Phase 4 adds one, so respecting X-Forwarded-For now keeps the
limiter correct end-to-end when that migration lands.

Redis key shape matches architecture.md §7.2:
    ratelimit:{ip}:{endpoint}:{minute_window}

Responses carry standard rate-limit headers:
    X-RateLimit-Limit        requests allowed per window
    X-RateLimit-Remaining    requests remaining in the current window
    X-RateLimit-Reset        unix seconds when the window rolls over
    Retry-After              (only on 429) seconds until the next window
"""
from __future__ import annotations

import time
from typing import Callable

from fastapi import HTTPException, Request, Response, status

from api.deps import get_redis

RATELIMIT_KEY = "ratelimit:{ip}:{endpoint}:{window}"


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        # First hop is the original client; rest are intermediate proxies.
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def rate_limit(*, limit_per_minute: int, endpoint: str) -> Callable:
    """
    Build a FastAPI dependency that enforces a fixed-window limit of
    `limit_per_minute` requests per minute per client IP for the given
    logical `endpoint` name.

    On limit exceeded: raises HTTPException(429) with Retry-After.
    On allowed request: attaches X-RateLimit-* headers to the response.
    """
    async def _dep(request: Request, response: Response) -> None:
        redis = await get_redis()
        now = int(time.time())
        window = now // 60
        window_reset = (window + 1) * 60
        ip = _client_ip(request)
        key = RATELIMIT_KEY.format(ip=ip, endpoint=endpoint, window=window)

        # Atomic INCR + EXPIRE. EXPIRE is idempotent-cheap; the key is
        # naturally windowed so a stale TTL is fine.
        pipe = redis.pipeline()
        pipe.incr(key)
        pipe.expire(key, 70)  # 70s > 60s window — covers clock skew on window edge
        count, _ = await pipe.execute()
        count = int(count)

        remaining = max(limit_per_minute - count, 0)
        response.headers["X-RateLimit-Limit"] = str(limit_per_minute)
        response.headers["X-RateLimit-Remaining"] = str(remaining)
        response.headers["X-RateLimit-Reset"] = str(window_reset)

        if count > limit_per_minute:
            retry_after = max(window_reset - now, 1)
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail={
                    "error": "rate limit exceeded",
                    "limit": limit_per_minute,
                    "window_seconds": 60,
                    "retry_after_seconds": retry_after,
                },
                headers={
                    "Retry-After": str(retry_after),
                    "X-RateLimit-Limit": str(limit_per_minute),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(window_reset),
                },
            )

    return _dep
