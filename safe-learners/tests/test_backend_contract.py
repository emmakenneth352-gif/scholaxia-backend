"""Contract checks for the Safe Learners device control plane.

Run with the repository virtualenv:

    .venv/Scripts/python.exe safe-learners/tests/test_backend_contract.py

These are shape and crypto checks that need no database. They do not replace
an end-to-end enrolment test against a real device.
"""
import json
import os
import sys

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from app.core.device_tickets import (  # noqa: E402
    _hotp,
    hash_pin,
    new_recovery_secret,
    public_key_b64,
    sign_ticket,
    verify_pin_hash,
    verify_totp,
)
from app.routers import devices  # noqa: E402

failures = []


def check(name: str, ok: bool) -> None:
    print(("PASS" if ok else "FAIL") + "  " + name)
    if not ok:
        failures.append(name)


# --------------------------------------------------------------------- PIN hash

phc = hash_pin("482913")
check("PIN hash is argon2id PHC", phc.startswith("$argon2id$"))
check("correct PIN verifies", verify_pin_hash("482913", phc))
check("wrong PIN is rejected", not verify_pin_hash("000000", phc))
check("garbage hash is rejected", not verify_pin_hash("482913", "nonsense"))


# ------------------------------------------------------------------------- TOTP

secret = new_recovery_secret()
check("recovery secret is base32", secret.isalnum() and secret.upper() == secret)

import base64  # noqa: E402
import datetime as _dt  # noqa: E402

padded = secret + "=" * ((8 - len(secret) % 8) % 8)
key = base64.b32decode(padded)
step = int(_dt.datetime.now(_dt.timezone.utc).timestamp()) // 30
check("current TOTP verifies", verify_totp(secret, _hotp(key, step)))
check("previous TOTP verifies", verify_totp(secret, _hotp(key, step - 1)))
check("stale TOTP is rejected", not verify_totp(secret, _hotp(key, step - 5)))
check("non-numeric TOTP is rejected", not verify_totp(secret, "abcdef"))


# ---------------------------------------------------------------------- tickets

ticket = sign_ticket("dev_101", 7)
parts = ticket["ticket"].split(".")
check("ticket has payload and signature", len(parts) == 2 and all(parts))
check("ticket carries a nonce", bool(ticket["nonce"]))
check("ticket has an expiry", bool(ticket["expires_at"]))
check("public key is published", len(base64.b64decode(public_key_b64())) > 40)

from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402


def _unb64(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


anchor = serialization.load_der_public_key(base64.b64decode(public_key_b64()))
signed_body = _unb64(parts[0])
try:
    anchor.verify(_unb64(parts[1]), signed_body, ec.ECDSA(hashes.SHA256()))
    signature_ok = True
except Exception:
    signature_ok = False

claims = json.loads(signed_body.decode("utf-8"))
check("ticket signature verifies against the published key", signature_ok)
check("the published key is a P-256 key", isinstance(anchor, ec.EllipticCurvePublicKey) and
      anchor.curve.name == "secp256r1")
check("ticket is bound to the device", claims["device_id"] == "dev_101")
check("ticket carries the policy version", claims["policy_version"] == 7)
check("ticket lives inside the ten-minute window",
      0 < (_dt.datetime.fromisoformat(claims["not_after"]) -
           _dt.datetime.fromisoformat(claims["not_before"])).total_seconds() <= 600)
check("no shared secret is embedded in the ticket", "secret" not in claims)


# ---------------------------------------------------------------- policy shape

sample_path = os.path.join(REPO_ROOT, "safe-learners", "src", "SafeLearners.Browser", "policy.sample.json")
with open(sample_path, "r", encoding="utf-8") as handle:
    sample = json.load(handle)

default = devices._default_policy()
check("default policy matches the sample's top-level keys",
      set(default.keys()) == set(sample.keys()))
check("default policy matches the sample's browser keys",
      set(default["browser"].keys()) == set(sample["browser"].keys()))
check("default policy matches the sample's hardening keys",
      set(default["hardening"].keys()) == set(sample["hardening"].keys()))
check("hardening defaults to on",
      all(default["hardening"][key] is True for key in devices.HARDENING_SWITCHES))
check("a partial hardening update keeps the other switches on",
      devices._validate_hardening({"blockLolbas": False})["blockNonHttpsSchemes"] is True and
      devices._validate_hardening({"blockLolbas": False})["blockLolbas"] is False)
check("default policy state is a C# enum name",
      default["state"] in {"locked", "unlocked", "unlockPending", "tampered", "retired"})
check("version is an int", isinstance(default["version"], int))
check("schedules is a list", isinstance(default["schedules"], list))


# ------------------------------------------------------------------- route table

from app.main import app  # noqa: E402

paths = {getattr(route, "path", "") for route in app.routes}
required = [
    "/api/v1/devices/pairing-codes",
    "/api/v1/devices/enroll",
    "/api/v1/devices/{device_id}/policy",
    "/api/v1/devices/{device_id}/telemetry",
    "/api/v1/devices/{device_id}/audit",
    "/api/v1/devices/{device_id}/stream",
    "/api/v1/devices/{device_id}/commands",
    "/api/v1/devices/{device_id}/commands/pending",
    "/api/v1/devices/{device_id}/commands/{command_id}/ack",
    "/api/v1/devices/{device_id}/unlock-tickets",
    "/api/v1/devices/ticket-public-key",
]
for path in required:
    check(f"route mounted: {path}", path in paths)

from app.models.device import DeviceCommand  # noqa: E402

check("queued commands can carry a ticket", "payload" in DeviceCommand.__table__.columns)
check("commands record acknowledgement", "acknowledged_at" in DeviceCommand.__table__.columns)
check("UNLOCK_NOW is an accepted command", "UNLOCK_NOW" in devices.ALLOWED_COMMANDS)

print()
if failures:
    print(f"{len(failures)} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
