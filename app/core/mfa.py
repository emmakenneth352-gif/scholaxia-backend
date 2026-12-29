"""TOTP multi-factor authentication helpers (RFC 6238, SHA-1, 6 digits, 30s).

Secrets and enabled flags live in ``auth_transient_records`` so no schema
migration is required. Keys are namespaced as ``mfa:<user_id>`` and expire
far in the future. The feature is opt-in per account; once enabled, the
password login for that account requires a valid TOTP code.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import struct
import time
from datetime import datetime, timedelta, timezone
from typing import Optional

from sqlalchemy import delete

from app.core.database import AsyncSessionLocal
from app.models.auth_transient import AuthTransientRecord

_MFA_TTL_DAYS = 3650
_ISSUER = "Scholaxia"


def _key(user_id: str) -> str:
    return f"mfa:{str(user_id).lower()}"


def new_secret() -> str:
    """Base32 secret (160 bits) suitable for authenticator apps."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _decode_secret(secret: str) -> bytes:
    s = (secret or "").strip().replace(" ", "").upper()
    pad = (-len(s)) % 8
    return base64.b32decode(s + "=" * pad)


def totp_code(secret: str, for_time: Optional[float] = None, step: int = 30) -> str:
    counter = int((for_time if for_time is not None else time.time()) // step)
    digest = hmac.new(_decode_secret(secret), struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(value % 1000000).zfill(6)


def verify_totp(secret: str, code: str, window: int = 1) -> bool:
    code = (code or "").strip().replace(" ", "")
    if len(code) != 6 or not code.isdigit():
        return False
    now = time.time()
    for drift in range(-window, window + 1):
        try:
            expected = totp_code(secret, now + drift * 30)
        except Exception:
            return False
        if hmac.compare_digest(expected, code):
            return True
    return False


def provisioning_uri(account_label: str, secret: str) -> str:
    from urllib.parse import quote

    label = quote(f"{_ISSUER}:{account_label or 'account'}")
    return f"otpauth://totp/{label}?secret={secret}&issuer={_ISSUER}&digits=6&period=30"


async def _load(user_id: str) -> Optional[dict]:
    try:
        async with AsyncSessionLocal() as db:
            rec = await db.get(AuthTransientRecord, _key(user_id))
            if rec is None:
                return None
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            if rec.expires_at <= now:
                return None
            return json.loads(rec.value)
    except Exception:
        return None


async def _save(user_id: str, data: dict) -> None:
    async with AsyncSessionLocal() as db:
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        rec = await db.get(AuthTransientRecord, _key(user_id))
        value = json.dumps(data)
        expires = now + timedelta(days=_MFA_TTL_DAYS)
        if rec is None:
            db.add(AuthTransientRecord(key=_key(user_id), value=value, expires_at=expires))
        else:
            rec.value = value
            rec.expires_at = expires
        await db.execute(delete(AuthTransientRecord).where(AuthTransientRecord.expires_at <= now))
        await db.commit()


async def _delete(user_id: str) -> None:
    async with AsyncSessionLocal() as db:
        await db.execute(delete(AuthTransientRecord).where(AuthTransientRecord.key == _key(user_id)))
        await db.commit()


async def mfa_status(user_id: str) -> dict:
    data = await _load(user_id) or {}
    return {
        "enabled": bool(data.get("enabled")),
        "pending": bool(data.get("pending_secret")),
    }


async def mfa_enabled(user_id: str) -> bool:
    data = await _load(user_id) or {}
    return bool(data.get("enabled") and data.get("secret"))


async def start_setup(user_id: str, account_label: str) -> dict:
    data = await _load(user_id) or {}
    if data.get("enabled"):
        return {"already_enabled": True}
    secret = new_secret()
    data["pending_secret"] = secret
    await _save(user_id, data)
    return {
        "already_enabled": False,
        "secret": secret,
        "otpauth_uri": provisioning_uri(account_label, secret),
        "digits": 6,
        "period": 30,
    }


async def enable(user_id: str, code: str) -> bool:
    data = await _load(user_id) or {}
    secret = data.get("pending_secret") or data.get("secret")
    if not secret or not verify_totp(secret, code):
        return False
    data["secret"] = secret
    data["enabled"] = True
    data.pop("pending_secret", None)
    await _save(user_id, data)
    return True


async def disable(user_id: str, code: str) -> bool:
    data = await _load(user_id) or {}
    secret = data.get("secret")
    if not secret or not verify_totp(secret, code):
        return False
    await _delete(user_id)
    return True


async def verify_for_user(user_id: str, code: str) -> bool:
    data = await _load(user_id) or {}
    secret = data.get("secret")
    if not data.get("enabled") or not secret:
        return False
    return verify_totp(secret, code)
