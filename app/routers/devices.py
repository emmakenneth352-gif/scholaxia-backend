"""Safe Learners device control plane.

Mounted at /api/v1/devices. School staff manage devices; the Windows client
authenticates with its own opaque device token on the endpoints it owns.

Policy is a JSON document whose shape matches the C# PolicyDocument:
version, state, adminPinHash, schedules, browser, allowedProcessPaths,
apiBaseUrl, networkIsolationEnabled, issuedAtUtc.
"""
import json
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Set

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user, require_admin, require_school_staff
from app.core.device_auth import (
    get_device,
    hash_device_token,
    new_device_token,
    require_same_device,
    school_scope,
)
from app.core.device_tickets import (
    hash_pin,
    new_recovery_secret,
    public_key_b64,
    sign_ticket,
    verify_pin_hash,
    verify_totp,
)
from app.models.device import (
    DeviceAuditEvent,
    DeviceCommand,
    DevicePairingCode,
    EnrolledDevice,
)

router = APIRouter(prefix="/devices", tags=["Safe Learners Devices"])

PAIRING_CODE_TTL = timedelta(minutes=10)
MAX_AUDIT_BATCH = 200
ALLOWED_COMMANDS = {"LOCK_NOW", "UNLOCK_NOW", "SYNC_POLICY", "UNENROLL"}

# device_id -> connected command sockets. Single-process deployment only;
# Render runs one web instance, and a reconnect re-syncs from the REST policy.
_sockets: Dict[str, Set[WebSocket]] = {}


# --------------------------------------------------------------------- models


class PairingCodeRequest(BaseModel):
    label: str = ""


class EnrollRequest(BaseModel):
    pairing_code: str = Field(min_length=6, max_length=6)
    hardware_uuid: str = Field(min_length=8, max_length=120)
    tpm_ek_hash: str | None = None
    os_version: str = ""
    edition: str = ""
    display_name: str = ""


class TelemetryRequest(BaseModel):
    state: str = "LOCKED"
    battery_pct: int | None = None
    ip_address: str | None = None
    policy_version: int = 0
    vm_detected: bool | None = None


class AuditEventIn(BaseModel):
    event_id: str = Field(min_length=8, max_length=64)
    kind: str = Field(min_length=2, max_length=48)
    detail: str | None = None
    occurred_at: str | None = None
    policy_version: int = 0


class AuditBatchRequest(BaseModel):
    events: List[AuditEventIn] = []


class CommandRequest(BaseModel):
    command: str


class PinRequest(BaseModel):
    pin: str = Field(min_length=4, max_length=12)


class UnlockTicketRequest(BaseModel):
    pin: str | None = None
    totp: str | None = None


class CommandAckRequest(BaseModel):
    applied_policy_version: int | None = None


class PolicyUpdateRequest(BaseModel):
    state: str | None = None
    browser: dict | None = None
    hardening: dict | None = None
    schedules: List[dict] | None = None
    allowed_process_paths: List[str] | None = None
    network_isolation_enabled: bool | None = None


# -------------------------------------------------------------------- helpers


def _now() -> datetime:
    return datetime.utcnow()


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def _api_base(request: Request) -> str:
    return str(request.base_url).rstrip("/") + "/api/v1"


def _default_policy() -> dict:
    return {
        "version": 1,
        "state": "locked",
        "adminPinHash": None,
        "schedules": [],
        "browser": {
            "mode": "STRICT_ALLOWLIST",
            "safeSearch": True,
            # Empty by default: the study browser shows its own start page until
            # the school admin sets a whitelist in Browser & App Rules.
            "allowedDomains": [],
            "blockedKeywords": ["vpn", "proxy", "unblocked games"],
            "downloadDomains": [],
            "homeUrl": "",
            "blockedPageHtml": "",
        },
        "hardening": _default_hardening(),
        "allowedProcessPaths": [],
        "apiBaseUrl": "",
        "networkIsolationEnabled": False,
        "issuedAtUtc": None,
    }


HARDENING_SWITCHES = (
    "blockNonHttpsSchemes",
    "disablePrintAndSave",
    "sandboxedUploads",
    "blockLolbas",
    "disableRecovery",
    "terminateUserAppsOnLock",
    "detectVirtualMachine",
)


def _default_hardening() -> dict:
    """Anti-bypass mandate. Every switch defaults to on."""
    return {
        "blockNonHttpsSchemes": True,
        "disablePrintAndSave": True,
        "sandboxedUploads": True,
        "uploadSandboxFolder": r"C:\ProgramData\SafeLearners\uploads",
        "blockLolbas": True,
        "disableRecovery": True,
        "terminateUserAppsOnLock": True,
        "detectVirtualMachine": True,
        "extraBlockedProcesses": [],
    }


def _policy_payload(device: EnrolledDevice, request: Request) -> dict:
    policy = dict(device.policy or _default_policy())
    policy["version"] = int(device.policy_version or 1)
    policy["state"] = (device.state or "LOCKED").lower()
    policy["adminPinHash"] = device.admin_pin_hash
    policy["apiBaseUrl"] = _api_base(request)
    return policy


def _bump_policy(device: EnrolledDevice, **overrides) -> dict:
    policy = dict(device.policy or _default_policy())
    policy.update(overrides)
    version = int(device.policy_version or 0) + 1
    policy["version"] = version
    policy["issuedAtUtc"] = _iso(_now())
    device.policy = policy
    device.policy_version = version
    return policy


def _normalise_state(value: str) -> str:
    candidate = str(value or "").strip().upper()
    if candidate not in {"LOCKED", "UNLOCKED", "UNLOCK_PENDING", "TAMPERED", "RETIRED"}:
        raise HTTPException(status_code=400, detail="Invalid device state")
    return candidate


async def _staff_device(db: AsyncSession, device_id: str, current_user: dict) -> EnrolledDevice:
    try:
        parsed = uuid.UUID(str(device_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Device not found")

    result = await db.execute(select(EnrolledDevice).where(EnrolledDevice.id == parsed))
    device = result.scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")

    role = str(current_user.get("role") or "").lower()
    if role != "admin" and str(device.school_id) != str(current_user.get("school_id") or ""):
        raise HTTPException(status_code=403, detail="This device belongs to another school")
    return device


async def _device_audit_row(db: AsyncSession, device_id: str, school_id: str) -> EnrolledDevice:
    """Device-token lookups still verify the caller's own id inside the route."""
    result = await db.execute(select(EnrolledDevice).where(EnrolledDevice.id == uuid.UUID(str(device_id))))
    device = result.scalar_one_or_none()
    if device is None or str(device.school_id) != str(school_id):
        raise HTTPException(status_code=404, detail="Device not found")
    return device


async def _broadcast(device_id: str, command: str, command_id: str, payload: dict | None) -> int:
    sockets = list(_sockets.get(str(device_id), set()))
    delivered = 0
    message = {
        "id": command_id,
        "command": command,
        "payload": payload,
        "timestamp": _iso(_now()),
    }
    for socket in sockets:
        try:
            await socket.send_json(message)
            delivered += 1
        except Exception:
            _sockets.get(str(device_id), set()).discard(socket)
    return delivered


async def _queue_command(
    db: AsyncSession,
    device: EnrolledDevice,
    command: str,
    issued_by: str | None,
    payload: dict | None = None,
) -> DeviceCommand:
    row = DeviceCommand(
        device_id=device.id,
        command=command,
        payload=payload,
        issued_by=issued_by,
    )
    db.add(row)
    await db.flush()
    delivered = await _broadcast(str(device.id), command, str(row.id), payload)
    if delivered:
        row.delivered_at = _now()
    return row


# ------------------------------------------------------------------ enrolment


@router.post("/pairing-codes", status_code=201)
async def create_pairing_code(
    body: PairingCodeRequest,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Creates a six-digit code a technician types into the Windows installer."""
    school_id = school_scope(current_user)

    for _ in range(8):
        code = f"{secrets.randbelow(900000) + 100000:06d}"
        existing = await db.execute(select(DevicePairingCode).where(DevicePairingCode.code == code))
        if existing.scalar_one_or_none() is None:
            break
    else:
        raise HTTPException(status_code=503, detail="Could not allocate a pairing code")

    row = DevicePairingCode(
        code=code,
        school_id=school_id,
        created_by=str(current_user.get("sub") or ""),
        expires_at=_now() + PAIRING_CODE_TTL,
    )
    db.add(row)
    await db.commit()
    return {
        "pairing_code": code,
        "label": body.label,
        "expires_at": _iso(row.expires_at),
        "ttl_minutes": int(PAIRING_CODE_TTL.total_seconds() // 60),
    }


async def _next_device_code(db: AsyncSession, school_id: str) -> str:
    """Permanent, human-readable asset number: SL-000001 per school."""
    total = int(
        (await db.execute(select(func.count()).select_from(EnrolledDevice).where(EnrolledDevice.school_id == school_id))).scalar_one()
    )
    for offset in range(1, 500):
        candidate = f"SL-{total + offset:06d}"
        taken = (
            await db.execute(
                select(EnrolledDevice.id).where(
                    EnrolledDevice.school_id == school_id, EnrolledDevice.device_code == candidate
                )
            )
        ).scalar_one_or_none()
        if taken is None:
            return candidate
    raise HTTPException(status_code=503, detail="Could not allocate a device number")


@router.post("/enroll", status_code=201)
async def enroll_device(body: EnrollRequest, request: Request, db: AsyncSession = Depends(get_db)):
    """One-time pairing. The raw device token and recovery secret are returned once."""
    code_row = (
        await db.execute(select(DevicePairingCode).where(DevicePairingCode.code == body.pairing_code))
    ).scalar_one_or_none()

    if code_row is None:
        raise HTTPException(status_code=400, detail="Invalid pairing code")
    if code_row.used_at is not None:
        raise HTTPException(status_code=409, detail="This pairing code has already been used")
    if code_row.expires_at < _now():
        raise HTTPException(status_code=410, detail="This pairing code has expired")

    duplicate = (
        await db.execute(
            select(EnrolledDevice).where(
                EnrolledDevice.hardware_uuid == body.hardware_uuid,
                EnrolledDevice.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="This machine is already enrolled")

    token = new_device_token()
    secret = new_recovery_secret()

    device = EnrolledDevice(
        school_id=code_row.school_id,
        display_name=(body.display_name or body.hardware_uuid)[:120],
        device_code=await _next_device_code(db, code_row.school_id),
        hardware_uuid=body.hardware_uuid,
        tpm_ek_hash=body.tpm_ek_hash,
        os_version=body.os_version[:160],
        edition=body.edition[:60],
        device_token_hash=hash_device_token(token),
        recovery_secret=secret,
        state="LOCKED",
        policy_version=1,
        policy=_default_policy(),
    )
    db.add(device)
    await db.flush()

    code_row.used_at = _now()
    code_row.device_id = device.id
    await db.commit()

    return {
        "device_id": str(device.id),
        "device_code": device.device_code,
        "device_token": token,
        "totp_recovery_secret": secret,
        "state": "LOCKED",
        "policy_version": device.policy_version,
        "api_base_url": _api_base(request),
        "warning": "Store the token and recovery secret now — they are never returned again.",
    }


@router.get("/ticket-public-key")
async def ticket_public_key():
    """Public half of the unlock-ticket key, written into the device at install."""
    return {"algorithm": "ECDSA-P256-SHA256", "public_key_b64": public_key_b64()}


@router.get("")
async def list_devices(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school_id = school_scope(current_user)
    rows = (
        await db.execute(
            select(EnrolledDevice)
            .where(EnrolledDevice.school_id == school_id)
            .order_by(EnrolledDevice.created_at.desc())
        )
    ).scalars().all()

    return {
        "devices": [
            {
                "id": str(device.id),
                "device_code": device.device_code,
                "display_name": device.display_name,
                "hardware_uuid": device.hardware_uuid,
                "state": device.state,
                "policy_version": device.policy_version,
                "edition": device.edition,
                "os_version": device.os_version,
                "is_active": device.is_active,
                "last_seen_at": _iso(device.last_seen_at),
                "last_ip": device.last_ip,
                "battery_pct": device.battery_pct,
                "is_virtual_machine": bool(device.is_virtual_machine),
                "has_pin": bool(device.admin_pin_hash),
                "online": str(device.id) in _sockets,
            }
            for device in rows
        ]
    }


# ------------------------------------------------------------------- device app


@router.get("/{device_id}/policy")
async def get_policy(
    device_id: str,
    request: Request,
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    require_same_device(device, device_id)

    etag = f'"v{device.policy_version}"'
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304)

    # The study browser always follows the school admin's Browser & App Rules.
    # When the admin set no whitelist or start page, the browser shows its own
    # start page instead of a hard-coded portal.
    from app.routers.sl_admin import _apply_study_to_policy, _study_for_school

    study = await _study_for_school(db, str(device.school_id or "") or None)
    payload = json.dumps(_apply_study_to_policy(_policy_payload(device, request), study))
    return Response(
        content=payload,
        media_type="application/json",
        headers={
            "ETag": etag,
            "X-Server-Time": datetime.utcnow().isoformat() + "Z",
            "Cache-Control": "no-store",
        },
    )


@router.post("/{device_id}/telemetry")
async def post_telemetry(
    device_id: str,
    body: TelemetryRequest,
    request: Request,
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    require_same_device(device, device_id)

    device.last_seen_at = _now()
    device.last_ip = body.ip_address or (request.client.host if request.client else None)
    device.battery_pct = body.battery_pct
    if body.vm_detected is not None:
        device.is_virtual_machine = bool(body.vm_detected)
    if body.state:
        device.state = _normalise_state(body.state)
    await db.commit()
    return {"ok": True, "server_time": datetime.utcnow().isoformat() + "Z"}


@router.post("/{device_id}/audit")
async def post_audit(
    device_id: str,
    body: AuditBatchRequest,
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    require_same_device(device, device_id)

    events = body.events[:MAX_AUDIT_BATCH]
    if not events:
        return {"accepted": 0, "duplicates": 0}

    existing = set(
        (
            await db.execute(
                select(DeviceAuditEvent.event_id).where(
                    DeviceAuditEvent.device_id == device.id,
                    DeviceAuditEvent.event_id.in_([event.event_id for event in events]),
                )
            )
        ).scalars().all()
    )

    accepted = 0
    for event in events:
        if event.event_id in existing:
            continue
        occurred = _parse_time(event.occurred_at)
        db.add(
            DeviceAuditEvent(
                device_id=device.id,
                event_id=event.event_id[:64],
                kind=event.kind[:48],
                detail=(event.detail or "")[:2000] or None,
                occurred_at=occurred,
                policy_version=int(event.policy_version or 0),
            )
        )
        existing.add(event.event_id)
        accepted += 1

    device.last_seen_at = _now()
    await db.commit()
    return {"accepted": accepted, "duplicates": len(events) - accepted}


def _parse_time(value: str | None) -> datetime:
    if not value:
        return _now()
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=None)
    except ValueError:
        return _now()


@router.post("/{device_id}/unlock-tickets")
async def request_unlock_ticket(
    device_id: str,
    body: UnlockTicketRequest,
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    """Offline-capable unlock grant, bound to this device and ten minutes long."""
    require_same_device(device, device_id)

    verified = verify_pin_hash(body.pin, device.admin_pin_hash) or verify_totp(
        device.recovery_secret, body.totp
    )
    if not verified:
        raise HTTPException(status_code=401, detail="PIN or recovery code is incorrect")

    ticket = sign_ticket(str(device.id), device.policy_version)
    return {
        **ticket,
        "device_id": str(device.id),
        "policy_version": device.policy_version,
    }


@router.websocket("/{device_id}/stream")
async def device_stream(websocket: WebSocket, device_id: str, token: str = Query(default="")):
    """Instant LOCK_NOW / UNLOCK_NOW / SYNC_POLICY push."""
    from app.core.database import AsyncSessionLocal

    device_key = str(device_id)
    if not token:
        await websocket.close(code=4401)
        return

    async with AsyncSessionLocal() as db:
        result = await db.execute(
            select(EnrolledDevice).where(EnrolledDevice.device_token_hash == hash_device_token(token))
        )
        device = result.scalar_one_or_none()
        if device is None or not device.is_active or str(device.id) != device_key:
            await websocket.close(code=4401)
            return
        device.last_seen_at = _now()
        await db.commit()

    await websocket.accept()
    _sockets.setdefault(device_key, set()).add(websocket)

    try:
        await websocket.send_json(
            {"command": "SYNC_POLICY", "timestamp": datetime.utcnow().isoformat() + "Z"}
        )
        while True:
            # The client sends nothing but keepalive frames; receiving keeps
            # the socket open and surfaces disconnects promptly.
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        _sockets.get(device_key, set()).discard(websocket)
        if not _sockets.get(device_key):
            _sockets.pop(device_key, None)


# ----------------------------------------------------------------- school admin


@router.get("/{device_id}")
async def get_device_summary(
    device_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    device = await _staff_device(db, device_id, current_user)
    return {
        "id": str(device.id),
        "device_code": device.device_code,
        "display_name": device.display_name,
        "hardware_uuid": device.hardware_uuid,
        "school_id": device.school_id,
        "state": device.state,
        "policy": device.policy or {},
        "policy_version": device.policy_version,
        "os_version": device.os_version,
        "edition": device.edition,
        "is_active": device.is_active,
        "online": str(device.id) in _sockets,
        "last_seen_at": _iso(device.last_seen_at),
        "last_ip": device.last_ip,
        "battery_pct": device.battery_pct,
        "is_virtual_machine": bool(device.is_virtual_machine),
        "created_at": _iso(device.created_at),
    }


@router.put("/{device_id}/policy")
async def update_policy(
    device_id: str,
    body: PolicyUpdateRequest,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    device = await _staff_device(db, device_id, current_user)

    overrides: dict = {}
    if body.state is not None:
        overrides["state"] = _normalise_state(body.state).lower()
        device.state = _normalise_state(body.state)
    if body.browser is not None:
        overrides["browser"] = _validate_browser_policy(body.browser)
    if body.hardening is not None:
        overrides["hardening"] = _validate_hardening(body.hardening)
    if body.schedules is not None:
        overrides["schedules"] = _validate_schedules(body.schedules)
    if body.allowed_process_paths is not None:
        overrides["allowedProcessPaths"] = [path[:260] for path in body.allowed_process_paths[:64]]
    if body.network_isolation_enabled is not None:
        overrides["networkIsolationEnabled"] = bool(body.network_isolation_enabled)

    _bump_policy(device, **overrides)
    await _queue_command(db, device, "SYNC_POLICY", str(current_user.get("sub") or ""))
    await db.commit()
    return {"policy_version": device.policy_version, "state": device.state}


def _validate_browser_policy(browser: dict) -> dict:
    mode = str(browser.get("mode") or "STRICT_ALLOWLIST").upper()
    if mode not in {"STRICT_ALLOWLIST", "FILTERED_SEARCH"}:
        raise HTTPException(status_code=400, detail="mode must be STRICT_ALLOWLIST or FILTERED_SEARCH")

    def domains(key: str) -> list[str]:
        values = browser.get(key) or []
        return [str(value).strip().lower()[:160] for value in values[:200] if str(value).strip()]

    return {
        "mode": mode,
        "safeSearch": bool(browser.get("safeSearch", True)),
        "allowedDomains": domains("allowedDomains"),
        "blockedKeywords": [str(value).strip()[:60] for value in (browser.get("blockedKeywords") or [])[:200]],
        "downloadDomains": domains("downloadDomains"),
        "homeUrl": str(browser.get("homeUrl") or "")[:400],
        "blockedPageHtml": str(browser.get("blockedPageHtml") or "")[:20000],
    }


def _validate_hardening(hardening: dict) -> dict:
    """Merges a partial update onto the mandate defaults."""
    merged = _default_hardening()
    for key in HARDENING_SWITCHES:
        if key in hardening:
            merged[key] = bool(hardening[key])

    folder = str(hardening.get("uploadSandboxFolder") or "").strip()
    if folder:
        merged["uploadSandboxFolder"] = folder[:260]

    extra = hardening.get("extraBlockedProcesses")
    if isinstance(extra, list):
        merged["extraBlockedProcesses"] = [
            str(value).strip()[:80] for value in extra[:64] if str(value).strip()
        ]
    return merged


def _validate_schedules(schedules: list[dict]) -> list[dict]:
    cleaned = []
    for entry in schedules[:24]:
        try:
            lock_at = _parse_time(str(entry.get("lockAt") or entry.get("lock_at") or ""))
            unlock_at = _parse_time(str(entry.get("unlockAt") or entry.get("unlock_at") or ""))
        except Exception:
            continue
        if unlock_at <= lock_at:
            raise HTTPException(status_code=400, detail="Each schedule needs unlockAt after lockAt")
        cleaned.append(
            {
                "term": str(entry.get("term") or "")[:80],
                "lockAt": lock_at.isoformat() + "Z",
                "unlockAt": unlock_at.isoformat() + "Z",
            }
        )
    return cleaned


@router.post("/{device_id}/pin")
async def set_device_pin(
    device_id: str,
    body: PinRequest,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    device = await _staff_device(db, device_id, current_user)
    if not body.pin.isdigit():
        raise HTTPException(status_code=400, detail="The PIN must be digits only")

    device.admin_pin_hash = hash_pin(body.pin)
    policy = dict(device.policy or _default_policy())
    policy["adminPinHash"] = device.admin_pin_hash
    _bump_policy(device, adminPinHash=device.admin_pin_hash)
    await _queue_command(db, device, "SYNC_POLICY", str(current_user.get("sub") or ""))
    await db.commit()
    return {"ok": True, "policy_version": device.policy_version}


@router.post("/{device_id}/commands")
async def send_command(
    device_id: str,
    body: CommandRequest,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    device = await _staff_device(db, device_id, current_user)
    command = body.command.strip().upper()
    if command not in ALLOWED_COMMANDS:
        raise HTTPException(status_code=400, detail="Unsupported command")

    payload: dict | None = None
    if command in {"LOCK_NOW", "UNLOCK_NOW"}:
        device.state = "LOCKED" if command == "LOCK_NOW" else "UNLOCKED"
        _bump_policy(device, state=device.state.lower())
    elif command == "UNENROLL":
        device.state = "RETIRED"
        device.is_active = False
        device.unenrolled_at = _now()
        _bump_policy(device, state="retired")

    if command == "UNLOCK_NOW":
        # The guard will not unlock on a bare command: it needs a signed,
        # device-bound, ten-minute, single-use ticket. A stolen device token
        # therefore cannot open a machine.
        grant = sign_ticket(str(device.id), device.policy_version)
        payload = {
            "ticket": grant["ticket"],
            "expires_at": grant["expires_at"],
            "nonce": grant["nonce"],
        }

    row = await _queue_command(db, device, command, str(current_user.get("sub") or ""), payload)
    await db.commit()
    return {
        "ok": True,
        "command": command,
        "delivered": row.delivered_at is not None,
        "policy_version": device.policy_version,
        "state": device.state,
    }


@router.get("/{device_id}/audit")
async def list_audit(
    device_id: str,
    limit: int = Query(default=100, ge=1, le=500),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    device = await _staff_device(db, device_id, current_user)
    rows = (
        await db.execute(
            select(DeviceAuditEvent)
            .where(DeviceAuditEvent.device_id == device.id)
            .order_by(DeviceAuditEvent.occurred_at.desc())
            .limit(limit)
        )
    ).scalars().all()

    return {
        "events": [
            {
                "kind": row.kind,
                "detail": row.detail,
                "occurred_at": _iso(row.occurred_at),
                "policy_version": row.policy_version,
            }
            for row in rows
        ]
    }


@router.post("/{device_id}/unenroll")
async def unenroll_device(
    device_id: str,
    current_user: dict = Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    device = await _staff_device(db, device_id, current_user)
    device.is_active = False
    device.state = "RETIRED"
    device.unenrolled_at = _now()
    _bump_policy(device, state="retired")
    await _queue_command(db, device, "UNENROLL", str(current_user.get("sub") or ""))
    await db.commit()
    return {"ok": True}


@router.get("/{device_id}/commands/pending")
async def pending_commands(
    device_id: str,
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    """Poll fallback for the command stream: queued but unacknowledged work.

    A command stays here until the device acks it, so a machine that was
    offline when staff pressed Unlock still receives its ticket when it
    reconnects (and the ticket is rejected if it has expired).
    """
    require_same_device(device, device_id)

    rows = (
        await db.execute(
            select(DeviceCommand)
            .where(
                DeviceCommand.device_id == device.id,
                DeviceCommand.acknowledged_at.is_(None),
            )
            .order_by(DeviceCommand.created_at.asc())
            .limit(20)
        )
    ).scalars().all()

    if rows:
        now = _now()
        for row in rows:
            if row.delivered_at is None:
                row.delivered_at = now
        device.last_seen_at = now
        await db.commit()

    return {
        "commands": [
            {
                "id": str(row.id),
                "command": row.command,
                "payload": row.payload,
                "created_at": _iso(row.created_at),
            }
            for row in rows
        ]
    }


@router.post("/{device_id}/commands/{command_id}/ack")
async def ack_command(
    device_id: str,
    command_id: str,
    body: CommandAckRequest,
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    require_same_device(device, device_id)

    try:
        parsed = uuid.UUID(command_id)
    except ValueError:
        raise HTTPException(status_code=404, detail="Command not found")

    row = (
        await db.execute(
            select(DeviceCommand).where(
                DeviceCommand.id == parsed,
                DeviceCommand.device_id == device.id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Command not found")

    row.acknowledged_at = _now()
    if body.applied_policy_version is not None:
        row.applied_policy_version = int(body.applied_policy_version)
    await db.commit()
    return {"ok": True}


@router.get("/{device_id}/commands")
async def list_commands(
    device_id: str,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    device = await _staff_device(db, device_id, current_user)
    rows = (
        await db.execute(
            select(DeviceCommand)
            .where(DeviceCommand.device_id == device.id)
            .order_by(DeviceCommand.created_at.desc())
            .limit(50)
        )
    ).scalars().all()

    return {
        "commands": [
            {
                "command": row.command,
                "issued_by": row.issued_by,
                "created_at": _iso(row.created_at),
                "delivered_at": _iso(row.delivered_at),
            }
            for row in rows
        ]
    }
