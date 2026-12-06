"""Device authentication.

Device tokens are opaque random strings, stored only as SHA-256. They are not
user JWTs: a device token authenticates one machine to its own endpoints and
can be revoked by flipping a row, which a self-contained JWT cannot.
"""
import hashlib
import secrets

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.models.device import EnrolledDevice

device_scheme = HTTPBearer(auto_error=False)


def new_device_token() -> str:
    return secrets.token_urlsafe(32)


def hash_device_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


async def get_device(
    credentials: HTTPAuthorizationCredentials | None = Depends(device_scheme),
    db: AsyncSession = Depends(get_db),
) -> EnrolledDevice:
    if credentials is None or not credentials.credentials:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Not authenticated",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token_hash = hash_device_token(credentials.credentials)
    result = await db.execute(
        select(EnrolledDevice).where(EnrolledDevice.device_token_hash == token_hash)
    )
    device = result.scalar_one_or_none()
    if device is None or not device.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid device token")
    return device


def require_same_device(device: EnrolledDevice, device_id: str) -> None:
    """A device token may only ever touch its own row."""
    if str(device.id) != str(device_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Device token mismatch")


def school_scope(current_user: dict) -> str:
    school_id = str(current_user.get("school_id") or "").strip()
    if not school_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This account is not attached to a school.",
        )
    return school_id
