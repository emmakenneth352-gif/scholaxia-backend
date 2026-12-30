"""Ed25519 command / ticket signing for the Safe Learners MVP.

All state snapshots, offline unlock tickets and subscription receipts share
one envelope format:

    token = base64url(payload_json).base64url(ed25519_signature)

The signature covers the ASCII bytes of the base64url payload. The public
key is embedded in ``SafeLearners.exe`` and ``SafeLearnersGuard.exe`` (and
also published at ``GET /api/sl/keys``), so forging a status row in the
database or a message on the wire cannot activate or unlock a device.

The key pair is derived from SECRET_KEY with HKDF; rotating SECRET_KEY
rotates the signing key. Set ``SL_SIGNING_KEY_SEED`` (base64, 32 bytes) to
pin a stable key across deployments that share SECRET_KEY.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import settings

_HKDF_SALT = b"safe-learners-ed25519-v1"
_HKDF_INFO = b"command-signing"

STUDY_HOME_URL = "file:///C:/ProgramData/SafeLearners/ui/study-home.html"
PAYMENT_DOMAINS = [
    "checkout.paystack.com",
    "standard.paystack.co",
    "checkout.flutterwave.com",
]


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64url(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _private_key() -> Ed25519PrivateKey:
    seed_override = os.environ.get("SL_SIGNING_KEY_SEED", "").strip()
    if seed_override:
        seed = base64.b64decode(seed_override)
        if len(seed) != 32:
            raise RuntimeError("SL_SIGNING_KEY_SEED must be 32 bytes (base64)")
    else:
        seed = HKDF(
            algorithm=hashes.SHA256(), length=32, salt=_HKDF_SALT, info=_HKDF_INFO
        ).derive(str(settings.SECRET_KEY).encode("utf-8"))
    return Ed25519PrivateKey.from_private_bytes(seed)


def public_key_raw() -> bytes:
    return _private_key().public_key().public_bytes(
        encoding=serialization.Encoding.Raw,
        format=serialization.PublicFormat.Raw,
    )


def public_key_b64() -> str:
    return base64.b64encode(public_key_raw()).decode("ascii")


def key_id() -> str:
    return hashlib.sha256(public_key_raw()).hexdigest()[:16]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def sign_document(payload: dict) -> dict:
    """Sign a JSON payload and return the transport envelope."""
    body = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    payload_b64 = _b64url(body)
    signature = _private_key().sign(payload_b64.encode("ascii"))
    return {
        "alg": "Ed25519",
        "kid": key_id(),
        "public_key_b64": public_key_b64(),
        "token": f"{payload_b64}.{_b64url(signature)}",
    }


def verify_document(token: str, public_key: Ed25519PublicKey | None = None) -> dict:
    """Verify an envelope token and return the decoded payload (tests/tools)."""
    key = public_key or _private_key().public_key()
    if not token or token.count(".") != 1:
        raise ValueError("Malformed token")
    payload_b64, sig_b64 = token.split(".", 1)
    key.verify(_unb64url(sig_b64), payload_b64.encode("ascii"))
    return json.loads(_unb64url(payload_b64).decode("utf-8"))


def sign_state_snapshot(
    device,
    allowed_sites: list[str],
    subscription: dict,
    approved_apps: list[str] | None = None,
    blocked_apps: list[str] | None = None,
    blocked_domains: list[str] | None = None,
) -> dict:
    """Signed device state. The guard locks ONLY for a verified ACTIVE snapshot."""
    now = datetime.now(timezone.utc)
    status = str(device.status or "PENDING_ACTIVATION").upper()
    preview_mode = bool(getattr(settings, "SL_MVP_SAFE_PREVIEW", False))
    payload = {
        "purpose": "STATE_SNAPSHOT",
        "device_id": str(device.id),
        "device_uid": str(device.device_uid or ""),
        "status": status,
        "is_activated": status == "ACTIVE",
        # preview_mode only drives the UI badge + frame capture for non-ACTIVE
        # demo devices. The guard still locks ONLY for status ACTIVE, so a
        # preview device never triggers OS lockdown.
        "is_monitored": bool(device.is_monitored) and (status == "ACTIVE" or preview_mode),
        "preview_mode": preview_mode,
        "allowed_sites": list(allowed_sites or []),
        # Admin-approved desktop apps stay in the snapshot for compatibility.
        # The background engine is a denylist: productive apps run normally.
        "approved_apps": list(approved_apps or []),
        # Admin-managed denylist additions (social/video/bypass apps and domains).
        "blocked_apps": list(blocked_apps or []),
        "blocked_domains": list(blocked_domains or []),
        # Guard-owned monotonic study timer: none | countdown | elapsed.
        "timer_mode": str(getattr(device, "timer_mode", "none") or "none"),
        "timer_minutes": int(getattr(device, "timer_minutes", 0) or 0),
        "study_home_url": STUDY_HOME_URL,
        "policy_version": int(device.policy_version or 0),
        "subscription": subscription,
        "open_url": device.pending_open_url or "",
        "open_url_id": device.pending_open_url_id or "",
        "power_command": getattr(device, "pending_power_command", "") or "",
        "power_command_id": getattr(device, "pending_power_command_id", "") or "",
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": (now + timedelta(hours=24)).isoformat().replace("+00:00", "Z"),
        "nonce": secrets.token_hex(12),
    }
    return sign_document(payload)


def sign_offline_unlock_ticket(
    device_id: str, minutes: int = 30, issued_by: str = ""
) -> tuple[dict, str]:
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=max(1, int(minutes)))
    payload = {
        "purpose": "OFFLINE_UNLOCK",
        "device_id": str(device_id),
        "ticket_id": secrets.token_hex(12),
        "issued_by": issued_by,
        "issued_at": now.isoformat().replace("+00:00", "Z"),
        "expires_at": expires.isoformat().replace("+00:00", "Z"),
    }
    return sign_document(payload), payload["expires_at"]


def sign_subscription_receipt(
    device_id: str,
    plan_name: str,
    reference: str,
    expires_at: datetime | None,
) -> dict:
    payload = {
        "purpose": "SUBSCRIPTION_RECEIPT",
        "device_id": str(device_id),
        "plan": plan_name,
        "reference": reference,
        "subscription_expires_at": (
            expires_at.isoformat().replace("+00:00", "Z") if expires_at else None
        ),
        "issued_at": _now_iso(),
    }
    return sign_document(payload)
