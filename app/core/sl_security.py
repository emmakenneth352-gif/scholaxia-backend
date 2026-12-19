"""Auth, hashing, device binding and rate limiting for the Safe Learners MVP."""
from __future__ import annotations

import hashlib
import hmac
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone
from typing import Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from jose import JWTError, jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.models.sl_mvp import SLUser

_bearer = HTTPBearer(auto_error=False)


# ------------------------------------------------------------------ hashing

def _argon2():
    from argon2 import PasswordHasher

    return PasswordHasher(
        time_cost=3, memory_cost=65536, parallelism=1, hash_len=32, salt_len=16
    )


def hash_password(password: str) -> str:
    """Argon2id PHC string for passwords and OTP codes."""
    return _argon2().hash(password)


def verify_password(password: str, stored: str) -> bool:
    if not password or not stored:
        return False
    try:
        _argon2().verify(stored, password)
        return True
    except Exception:
        return False


def hash_activation_code(code: str) -> str:
    """Keyed hash so a DB leak does not expose live 6-digit activation codes."""
    return hmac.new(
        str(settings.SECRET_KEY).encode("utf-8"),
        f"sl-activation-code:{code}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


# -------------------------------------------------------------------- tokens

def create_access_token(user_id: str, role: str, device_uid: str = "") -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "role": role,
        "type": "access",
        "did": device_uid or "",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=settings.SL_MVP_ACCESS_TOKEN_MINUTES)).timestamp()),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_refresh_token(user_id: str, device_uid: str = "") -> str:
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "type": "refresh",
        "did": device_uid or "",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(days=settings.SL_MVP_REFRESH_DAYS)).timestamp()),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_token(token: str) -> dict:
    try:
        return jwt.decode(token, settings.SECRET_KEY, algorithms=[settings.ALGORITHM])
    except JWTError:
        return {}


def request_device_uid(request: Request, fallback: str = "") -> str:
    return (
        request.headers.get("x-device-id")
        or request.headers.get("x-sl-device-id")
        or fallback
        or ""
    ).strip()[:160]


async def get_current_sl_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(_bearer),
    db: AsyncSession = Depends(get_db),
) -> SLUser:
    if credentials is None or not credentials.credentials:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")
    claims = decode_token(credentials.credentials)
    if not claims or claims.get("type") != "access":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired token")
    token_did = str(claims.get("did") or "")
    header_did = request_device_uid(request)
    if token_did and header_did and token_did != header_did:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token is bound to another device")
    try:
        import uuid

        user_id = uuid.UUID(str(claims.get("sub")))
    except Exception:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token subject")
    user = (await db.execute(select(SLUser).where(SLUser.id == user_id))).scalar_one_or_none()
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Account not found")
    if not user.email_verified:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Email is not verified")
    return user


async def get_current_sl_admin(user: SLUser = Depends(get_current_sl_user)) -> SLUser:
    if str(user.role).lower() != "admin":
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required")
    return user


# -------------------------------------------------------------- rate limits

_MEMORY_BUCKETS: dict[str, deque] = defaultdict(deque)


async def rate_limit(scope: str, key: str, limit: int, window_seconds: int) -> None:
    """Redis counter when available, in-process fallback otherwise."""
    if getattr(settings, "SL_MVP_TESTING", False):
        return
    bucket_key = f"sl:rl:{scope}:{key}"
    try:
        from app.core import redis as redis_core  # type: ignore

        client = None
        for attr in ("get_redis", "redis_client", "get_client"):
            candidate = getattr(redis_core, attr, None)
            if callable(candidate):
                client = candidate()
                break
        if client is not None:
            try:
                client = await client
            except TypeError:
                pass
            count = await client.incr(bucket_key)
            if count == 1:
                await client.expire(bucket_key, window_seconds)
            if int(count) > limit:
                raise HTTPException(status_code=429, detail="Too many requests. Try again later.")
            return
    except HTTPException:
        raise
    except Exception:
        pass

    now = time.monotonic()
    bucket = _MEMORY_BUCKETS[bucket_key]
    while bucket and now - bucket[0] > window_seconds:
        bucket.popleft()
    if len(bucket) >= limit:
        raise HTTPException(status_code=429, detail="Too many requests. Try again later.")
    bucket.append(now)
