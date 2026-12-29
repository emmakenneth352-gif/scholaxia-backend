import re
from datetime import datetime, timedelta
from typing import Optional, Union

import bcrypt
from argon2 import PasswordHasher, Type
from jose import JWTError, jwt
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings

# Argon2id is the primary password hash. Legacy bcrypt hashes still verify and
# are upgraded on the next successful login.
_hasher = PasswordHasher(
    time_cost=3,
    memory_cost=65536,
    parallelism=2,
    hash_len=32,
    salt_len=16,
    type=Type.ID,
)

_COMMON_PASSWORDS = {
    "password", "password1", "password123", "passw0rd", "12345678",
    "123456789", "1234567890", "qwertyui", "qwerty123", "qwerty1234",
    "iloveyou", "welcome1", "welcome123", "admin123", "admin1234",
    "letmein1", "sunshine", "football", "monkey123", "abc12345",
    "scholaxia", "scholaxia1", "scholaxia123", "changeme", "changeme123",
    "student1", "teacher1", "school123", "00000000", "11111111",
    "1q2w3e4r", "zaq12wsx", "trustno1", "dragon123",
}


def hash_password(password: str) -> str:
    return _hasher.hash(password or "")


def verify_password(plain: str, hashed: str) -> bool:
    if not plain or not hashed:
        return False
    if hashed.startswith("$argon2"):
        try:
            _hasher.verify(hashed, plain)
            return True
        except Exception:
            return False
    # Legacy bcrypt (72-byte limit kept only for verifying old hashes).
    try:
        raw = plain.encode("utf-8")[:72]
        stored = hashed.encode("utf-8") if isinstance(hashed, str) else hashed
        return bcrypt.checkpw(raw, stored)
    except Exception:
        return False


def password_needs_rehash(hashed: str) -> bool:
    if not hashed:
        return False
    if not hashed.startswith("$argon2"):
        return True  # bcrypt (or unknown legacy format) → upgrade to Argon2id
    try:
        return _hasher.check_needs_rehash(hashed)
    except Exception:
        return True


def verify_password_and_rehash(plain: str, hashed: str) -> tuple[bool, Optional[str]]:
    """Verify a password and return (ok, new_hash_or_None) for hash upgrades."""
    if not verify_password(plain, hashed):
        return False, None
    if password_needs_rehash(hashed):
        try:
            return True, hash_password(plain)
        except Exception:
            return True, None
    return True, None


def validate_password(
    password: str,
    *,
    email: Optional[str] = None,
    full_name: Optional[str] = None,
) -> None:
    """Raise HTTPException 400 when a new password is too weak."""
    from fastapi import HTTPException

    pw = password or ""
    if len(pw) < 8:
        raise HTTPException(status_code=400, detail="Password must be at least 8 characters")
    if len(pw) > 128:
        raise HTTPException(status_code=400, detail="Password must be 128 characters or less")
    if pw.strip() != pw or " " in pw:
        raise HTTPException(status_code=400, detail="Password must not contain spaces")
    low = pw.lower()
    if low in _COMMON_PASSWORDS:
        raise HTTPException(status_code=400, detail="That password is too common. Choose a stronger one.")
    if len(set(low)) == 1:
        raise HTTPException(status_code=400, detail="Password is too easy to guess. Choose a stronger one.")
    sequences = ("0123456789", "abcdefghijklmnopqrstuvwxyz", "qwertyuiopasdfghjklzxcvbnm")
    if any(low in seq or low in seq[::-1] for seq in sequences) and len(low) >= 6:
        raise HTTPException(status_code=400, detail="Password is too easy to guess. Choose a stronger one.")
    if email:
        local = str(email).split("@")[0].strip().lower()
        if low == str(email).strip().lower() or (len(local) >= 4 and low == local):
            raise HTTPException(status_code=400, detail="Password must not match your email address.")
    if full_name:
        name = str(full_name).strip().lower()
        if len(name) >= 4 and low == name.replace(" ", ""):
            raise HTTPException(status_code=400, detail="Password must not match your name.")
    if not re.search(r"[A-Za-z]", pw) or not re.search(r"\d", pw):
        raise HTTPException(
            status_code=400,
            detail="Password must include at least one letter and one number",
        )


def _role_str(role: Union[str, object]) -> str:
    if role is None:
        return ""
    if isinstance(role, str):
        s = role
    else:
        s = str(getattr(role, "value", role))
    s = s.strip().lower()
    if s.startswith("userrole."):
        s = s[len("userrole.") :]
    return s


def _access_ttl(role: str) -> timedelta:
    minutes = int(settings.ACCESS_TOKEN_EXPIRE_MINUTES)
    if role == "admin":
        minutes = min(minutes, int(settings.ADMIN_ACCESS_TOKEN_EXPIRE_MINUTES))
    return timedelta(minutes=minutes)


def create_access_token(
    subject: str,
    role: Union[str, object],
    expires_delta: Optional[timedelta] = None,
    session_version: int = 0,
) -> str:
    role_s = _role_str(role)
    expire = datetime.utcnow() + (expires_delta or _access_ttl(role_s))
    payload = {
        "sub": subject,
        "role": role_s,
        "exp": expire,
        "iat": datetime.utcnow(),
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
        "type": "access",
        "sv": int(session_version or 0),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def create_refresh_token(subject: str, session_version: int = 0) -> str:
    expire = datetime.utcnow() + timedelta(days=settings.REFRESH_TOKEN_EXPIRE_DAYS)
    payload = {
        "sub": subject,
        "exp": expire,
        "iat": datetime.utcnow(),
        "iss": settings.JWT_ISSUER,
        "aud": settings.JWT_AUDIENCE,
        "type": "refresh",
        "sv": int(session_version or 0),
    }
    return jwt.encode(payload, settings.SECRET_KEY, algorithm=settings.ALGORITHM)


def decode_token(token: str) -> dict:
    if not token:
        return {}
    try:
        payload = jwt.decode(
            token,
            settings.SECRET_KEY,
            algorithms=[settings.ALGORITHM],
            options={"verify_aud": False},
        )
    except JWTError:
        return {}
    # Tokens issued before iss/aud existed still work until they expire.
    iss = payload.get("iss")
    if iss is not None and iss != settings.JWT_ISSUER:
        return {}
    aud = payload.get("aud")
    if aud is not None:
        if isinstance(aud, list):
            if settings.JWT_AUDIENCE not in aud:
                return {}
        elif aud != settings.JWT_AUDIENCE:
            return {}
    return payload


async def issue_auth_tokens(db: AsyncSession, user) -> tuple[str, str]:
    """Invalidate other sessions by bumping token_version, then mint new JWTs."""
    current = int(getattr(user, "token_version", 0) or 0)
    sv = current
    if hasattr(user, "_sa_instance_state"):
        try:
            user.token_version = current + 1
            await db.flush()
            sv = int(user.token_version or 0)
        except Exception:
            sv = current
    return (
        create_access_token(str(user.id), getattr(user, "role", "student"), session_version=sv),
        create_refresh_token(str(user.id), session_version=sv),
    )
