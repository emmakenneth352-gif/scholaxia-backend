"""Unlock tickets and offline recovery codes.

A ticket is a short-lived, device-bound grant signed with ECDSA P-256. The
guard verifies it with an embedded public key, so no shared unlocking secret
has to live on a machine the student controls.

The signing key is derived from SECRET_KEY with HKDF, so no new deployment
secret is required and nothing is written to disk.
"""
import base64
import hashlib
import hmac
import json
import struct
import secrets
from datetime import datetime, timedelta, timezone

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.core.config import settings

# Order of the P-256 curve, used to fold the derived seed into a valid scalar.
_P256_ORDER = 0xFFFFFFFF00000000FFFFFFFFFFFFFFFFBCE6FAADA7179E84F3B9CAC2FC632551
_HKDF_SALT = b"safe-learners-unlock-ticket-v1"


def _signing_key() -> ec.EllipticCurvePrivateKey:
    seed = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=_HKDF_SALT,
        info=b"device-unlock-ticket",
    ).derive(str(settings.SECRET_KEY).encode("utf-8"))

    scalar = int.from_bytes(seed, "big") % (_P256_ORDER - 1) + 1
    return ec.derive_private_key(scalar, ec.SECP256R1())


def public_key_b64() -> str:
    der = _signing_key().public_key().public_bytes(
        encoding=serialization.Encoding.DER,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return base64.b64encode(der).decode("ascii")


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def sign_command(device_id: str, command_id: str, command: str) -> str:
    """Signature over ``v1|deviceId|commandId|COMMAND`` for queued admin commands.

    The guard verifies this with the same public trust anchor it uses for
    unlock tickets, so a forged row in the command table (or a message on the
    socket) cannot enqueue a privileged action. The unlock grant is still a
    separate, device-bound, single-use ticket.
    """
    body = f"v1|{device_id}|{command_id}|{str(command).strip().upper()}".encode("utf-8")
    signature = _signing_key().sign(body, ec.ECDSA(hashes.SHA256()))
    return _b64url(signature)


def sign_ticket(
    device_id: str, policy_version: int, nonce: str | None = None, minutes: int = 10
) -> dict:
    """Returns {ticket, expires_at, nonce}. Valid for ``minutes`` (default ten).

    The admin portal can issue a longer ticket (up to four hours) so a parent
    or IT staff can unlock a laptop for a whole lesson. The guard reads the
    lifetime from the signed payload, so no shared secret changes.
    """
    now = datetime.now(timezone.utc)
    payload = {
        "device_id": str(device_id),
        "policy_version": int(policy_version),
        "not_before": now.isoformat(),
        "not_after": (now + timedelta(minutes=max(1, int(minutes)))).isoformat(),
        "nonce": nonce or secrets.token_hex(16),
    }
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    signature = _signing_key().sign(body, ec.ECDSA(hashes.SHA256()))
    return {
        "ticket": f"{_b64url(body)}.{_b64url(signature)}",
        "expires_at": payload["not_after"],
        "nonce": payload["nonce"],
    }


def new_recovery_secret() -> str:
    """Base32, 160 bits — the format authenticator apps expect."""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def _hotp(secret: bytes, counter: int) -> str:
    digest = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{binary % 1_000_000:06d}"


def verify_totp(base32_secret: str | None, code: str | None, window: int = 1) -> bool:
    """RFC 6238, 30-second step, +/- one step."""
    if not base32_secret or not code:
        return False

    normalised = "".join(ch for ch in str(code) if ch.isdigit())
    if len(normalised) != 6:
        return False

    padded = base32_secret.strip().upper()
    padded += "=" * ((8 - len(padded) % 8) % 8)
    try:
        key = base64.b32decode(padded)
    except Exception:
        return False

    step = int(datetime.now(timezone.utc).timestamp()) // 30
    for offset in range(-window, window + 1):
        if hmac.compare_digest(_hotp(key, step + offset), normalised):
            return True
    return False


def verify_pin_hash(pin: str | None, stored_hash: str | None) -> bool:
    """Accepts the Argon2id PHC strings the portal writes; falls back to bcrypt."""
    if not pin or not stored_hash:
        return False

    if stored_hash.startswith("$argon2"):
        try:
            import argon2
            from argon2.exceptions import VerifyMismatchError

            argon2.PasswordHasher().verify(stored_hash, pin)
            return True
        except VerifyMismatchError:
            return False
        except Exception:
            return False

    if stored_hash.startswith("$2"):
        try:
            import bcrypt

            return bcrypt.checkpw(pin.encode("utf-8"), stored_hash.encode("utf-8"))
        except Exception:
            return False

    return False


def hash_pin(pin: str) -> str:
    """Argon2id (m=64 MiB, t=3, p=1), matching the guard's verifier."""
    try:
        import argon2

        return argon2.PasswordHasher(
            time_cost=3, memory_cost=65536, parallelism=1, hash_len=32, salt_len=16
        ).hash(pin)
    except Exception:
        import bcrypt

        return bcrypt.hashpw(pin.encode("utf-8"), bcrypt.gensalt(rounds=12)).decode("utf-8")
