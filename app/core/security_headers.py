"""Security headers, request size cap, and Host allow-list middleware."""
from __future__ import annotations

import fnmatch
import logging
import time

from fastapi import Request
from fastapi.responses import JSONResponse, PlainTextResponse
from starlette.middleware.base import BaseHTTPMiddleware

from app.core.config import settings

logger = logging.getLogger(__name__)

# SPAs use inline scripts/styles, so CSP starts in report-only mode.
_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' 'unsafe-eval' https:; "
    "style-src 'self' 'unsafe-inline' https:; "
    "img-src 'self' data: blob: https:; "
    "media-src 'self' blob: https:; "
    "connect-src 'self' https: wss:; "
    "frame-src 'self' https:; "
    "font-src 'self' data: https:; "
    "frame-ancestors 'self'"
)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add baseline browser security headers to every response."""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)
        headers = response.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("X-Frame-Options", "SAMEORIGIN")
        headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        headers.setdefault("Permissions-Policy", "camera=(self), microphone=(self), geolocation=()")
        headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
        headers.setdefault(
            "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
        )
        if "text/html" in (headers.get("content-type") or "").lower():
            headers.setdefault("Content-Security-Policy-Report-Only", _CSP)
        return response


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    """Reject oversized write requests before the app reads the body."""

    async def dispatch(self, request: Request, call_next):
        if request.method in ("POST", "PUT", "PATCH"):
            raw_len = request.headers.get("content-length")
            if raw_len:
                try:
                    if int(raw_len) > int(settings.UPLOAD_MAX_REQUEST_BYTES):
                        return JSONResponse(
                            {"detail": "Request body is too large."}, status_code=413
                        )
                except ValueError:
                    pass
        return await call_next(request)


_CUSTOM_DOMAIN_CACHE: dict[str, object] = {"expires": 0.0, "hosts": set()}


def _host_matches(host: str) -> bool:
    patterns = [str(p).strip().lower() for p in (settings.TRUSTED_HOSTS or []) if str(p).strip()]
    for pattern in patterns:
        if pattern == "*":
            return True
        if fnmatch.fnmatch(host, pattern):
            return True
    return False


async def _is_custom_school_domain(host: str) -> bool:
    now = time.monotonic()
    expires = float(_CUSTOM_DOMAIN_CACHE.get("expires") or 0)
    hosts = _CUSTOM_DOMAIN_CACHE.get("hosts") or set()
    if now < expires:
        return host in hosts
    try:
        from sqlalchemy import select

        from app.core.database import AsyncSessionLocal
        from app.models.school_campus import SchoolCampus

        async with AsyncSessionLocal() as db:
            rows = (
                await db.execute(
                    select(SchoolCampus.custom_domain).where(
                        SchoolCampus.custom_domain.isnot(None),
                        SchoolCampus.is_active.is_(True),
                    )
                )
            ).scalars().all()
        fresh = {str(r).strip().lower() for r in rows if str(r or "").strip()}
        _CUSTOM_DOMAIN_CACHE["hosts"] = fresh
        _CUSTOM_DOMAIN_CACHE["expires"] = now + 300
        return host in fresh
    except Exception:
        logger.debug("custom domain check failed", exc_info=True)
        return False


class HostGuardMiddleware(BaseHTTPMiddleware):
    """Only serve known hosts: platform domains plus active school custom domains."""

    async def dispatch(self, request: Request, call_next):
        host = (request.headers.get("host") or "").strip().lower().split(":")[0]
        if not host or _host_matches(host):
            return await call_next(request)
        if await _is_custom_school_domain(host):
            return await call_next(request)
        return PlainTextResponse("Invalid host", status_code=400)
