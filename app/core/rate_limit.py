"""Shared rate limiting for auth and other sensitive endpoints.

Uses Redis when it is configured and reachable, and falls back to a bounded
in-process counter store when Redis is absent (local dev, unit tests, or a
Redis outage). The in-process store is per worker; Redis is shared.
"""
from __future__ import annotations

import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request

_MEMORY: dict[str, deque] = defaultdict(deque)
_MEMORY_LOCK = threading.RLock()
_MEMORY_MAX_KEYS = 50000


def client_ip(request: Request | None) -> str:
    """Best-effort client IP behind Cloudflare/Render."""
    if request is None:
        return "unknown"
    try:
        cf = (request.headers.get("cf-connecting-ip") or "").strip()
        if cf:
            return cf.split(",")[0].strip()[:64]
        xff = (request.headers.get("x-forwarded-for") or "").strip()
        if xff:
            return xff.split(",")[0].strip()[:64]
        if request.client and request.client.host:
            return str(request.client.host)[:64]
    except Exception:
        pass
    return "unknown"


async def _redis():
    try:
        from app.core import redis as redis_core

        client = getattr(redis_core, "redis_client", None)
        if client is None:
            return None
        return client
    except Exception:
        return None


def _memory_get(key: str, window: int) -> deque:
    now = time.monotonic()
    with _MEMORY_LOCK:
        if len(_MEMORY) > _MEMORY_MAX_KEYS:
            # Drop stale keys so the store cannot grow without bound.
            for k in list(_MEMORY.keys())[: _MEMORY_MAX_KEYS // 2]:
                bucket = _MEMORY.get(k)
                if not bucket or now - bucket[-1] > window:
                    _MEMORY.pop(k, None)
        bucket = _MEMORY[key]
        while bucket and now - bucket[0] > window:
            bucket.popleft()
        return bucket


async def rate_limit_record(key: str, window: int) -> int:
    """Record one hit for key in the sliding window and return the new count."""
    client = await _redis()
    if client is not None:
        try:
            count = await client.incr(key)
            if int(count) == 1:
                await client.expire(key, int(window))
            return int(count)
        except Exception:
            pass
    with _MEMORY_LOCK:
        bucket = _memory_get(key, window)
        bucket.append(time.monotonic())
        return len(bucket)


async def rate_limit_peek(key: str, window: int) -> int:
    """Return the current hit count without adding a hit."""
    client = await _redis()
    if client is not None:
        try:
            raw = await client.get(key)
            return int(raw or 0)
        except Exception:
            pass
    with _MEMORY_LOCK:
        bucket = _memory_get(key, window)
        return len(bucket)


async def rate_limit_clear(key: str) -> None:
    client = await _redis()
    if client is not None:
        try:
            await client.delete(key)
        except Exception:
            pass
    with _MEMORY_LOCK:
        _MEMORY.pop(key, None)


async def rate_limit_hit(
    key: str,
    limit: int,
    window: int,
    detail: str = "Too many requests. Try again later.",
) -> None:
    """Count this request and raise 429 once the limit is passed."""
    count = await rate_limit_record(key, window)
    if count > limit:
        raise HTTPException(
            status_code=429,
            detail=detail,
            headers={"Retry-After": str(int(window))},
        )


async def rate_limit_guard(
    key: str,
    limit: int,
    window: int,
    detail: str = "Too many attempts. Try again later.",
) -> None:
    """Raise 429 when the sliding window already holds at least `limit` hits."""
    if await rate_limit_peek(key, window) >= limit:
        raise HTTPException(
            status_code=429,
            detail=detail,
            headers={"Retry-After": str(int(window))},
        )
