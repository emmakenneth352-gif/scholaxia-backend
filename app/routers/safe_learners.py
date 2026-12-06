"""Safe Learners v3 management API.

The Windows control plane is ``app.routers.devices``. This module is the
school-side layer the admin platform calls:

* device groups (laboratories, classrooms, libraries …) and bulk commands;
* the student register and student ↔ device assignment history;
* academic lock schedules, pushed into the device policy so the guard can
  enforce them offline;
* security incidents raised from the guard's audit stream, with triage;
* monitoring sessions and a live frame relay for the CCTV-style grid;
* recording metadata, authorised playback/download and an access trail;
* reusable browser/hardening policy templates;
* device, student, security and recording reports with CSV export.

Every route is scoped by the caller's school. A device token may only ever
touch its own device, and playback links are signed, short-lived and logged.
"""

import csv
import hashlib
import hmac
import io
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Set

from fastapi import (
    APIRouter,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import AsyncSessionLocal, get_db
from app.core.deps import require_school_staff
from app.core.device_auth import get_device, hash_device_token, require_same_device, school_scope
from app.core.device_tickets import sign_ticket
from app.core.school_pin import require_write_pin
from app.core.security import decode_token
from app.models.device import DeviceAuditEvent, DeviceCommand, EnrolledDevice
from app.models.safe_learners import (
    SafeLearnerAssignment,
    SafeLearnerGroup,
    SafeLearnerGroupMember,
    SafeLearnerIncident,
    SafeLearnerIncidentNote,
    SafeLearnerMonitoringSession,
    SafeLearnerPolicyTemplate,
    SafeLearnerRecording,
    SafeLearnerRecordingAccess,
    SafeLearnerSchedule,
    SafeLearnerStudent,
)
from app.models.user import User
from app.routers.devices import (
    ALLOWED_COMMANDS,
    _bump_policy,
    _queue_command,
    _sockets,
    _validate_browser_policy,
    _validate_hardening,
)

router = APIRouter(tags=["Safe Learners"], dependencies=[Depends(require_write_pin)])
# Device-token routes are deliberately outside the admin-PIN guard: the guard
# service has no user session and must be able to upload its own evidence.
device_router = APIRouter(tags=["Safe Learners Devices"])
stream_router = APIRouter(tags=["Safe Learners Live"])

# Relay only: frames are never written to disk or the database here.
_monitor_viewers: Dict[str, Set[WebSocket]] = {}
_monitor_publishers: Dict[str, Set[WebSocket]] = {}

_RECORDING_DIR = Path(__file__).resolve().parent.parent / "uploads" / "safe_learners_recordings"
_MAX_RECORDING_BYTES = 512 * 1024 * 1024
_GROUP_KINDS = {"laboratory", "classroom", "library", "exam_room", "office", "home", "custom"}
_SCHEDULE_MODES = {"STUDY", "EXAMINATION", "RESTRICTED"}
_INCIDENT_STATUSES = {"OPEN", "ACKNOWLEDGED", "INVESTIGATING", "RESOLVED"}
_SEVERITIES = {"CRITICAL", "HIGH", "MEDIUM", "LOW"}

# What the guard reports → how serious it is. Anything unlisted is a Medium:
# the device told us something unauthorised happened and blocked it.
_SEVERITY_BY_KIND = {
    "guard_stop": "CRITICAL",
    "guard_unavailable": "CRITICAL",
    "service_stop": "CRITICAL",
    "protection_unavailable": "CRITICAL",
    "policy_integrity": "CRITICAL",
    "tamper": "CRITICAL",
    "tampered": "CRITICAL",
    "kiosk_change": "HIGH",
    "policy_change": "HIGH",
    "config_change": "HIGH",
    "clock_tamper": "HIGH",
    "appcontrol_violation": "HIGH",
    "network_unavailable": "HIGH",
    "credential_rejected": "HIGH",
    "enrollment_reuse": "HIGH",
    "blocked_site": "MEDIUM",
    "blocked_app": "MEDIUM",
    "unauthorized_navigation": "MEDIUM",
    "download_blocked": "MEDIUM",
    "usb": "MEDIUM",
    "lodbas": "MEDIUM",
    "lodbas_blocked": "MEDIUM",
    "vm_detected": "MEDIUM",
    "sync_failed": "LOW",
    "heartbeat_missed": "LOW",
    "warning": "LOW",
    "info": "LOW",
}

_CATEGORY_PREFIXES = (
    ("browser", ("browser", "navigation", "download", "page")),
    ("policy", ("policy",)),
    ("windows", ("appcontrol", "kiosk", "lodbas", "recovery", "clock")),
    ("network", ("network", "proxy", "vpn", "firewall")),
    ("identity", ("credential", "enroll", "clone", "identity", "ticket")),
    ("physical", ("vm", "boot", "firmware", "usb")),
    ("guard", ("guard", "service", "watchdog", "protection", "sync", "heartbeat")),
)


# --------------------------------------------------------------------- helpers


def _now() -> datetime:
    return datetime.utcnow()


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def _uid(current_user: dict) -> str:
    return str(current_user.get("sub") or "")


def _name(current_user: dict) -> str:
    return str(current_user.get("full_name") or "")


def _as_uuid(value, what: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (ValueError, TypeError, AttributeError):
        raise HTTPException(status_code=404, detail=f"{what} not found")


def _severity_for(kind: str) -> str:
    return _SEVERITY_BY_KIND.get(str(kind or "").strip().lower(), "MEDIUM")


def _category_for(kind: str) -> str:
    lowered = str(kind or "").strip().lower()
    for category, markers in _CATEGORY_PREFIXES:
        if any(marker in lowered for marker in markers):
            return category
    return "guard"


def _schedule_entries(rows: List[SafeLearnerSchedule]) -> List[dict]:
    """The shape the C# guard caches: term + lockAt + unlockAt."""
    entries = []
    for row in rows:
        entries.append(
            {
                "term": (row.term or row.title or "")[:80],
                "lockAt": _iso(row.lock_at),
                "unlockAt": _iso(row.unlock_at),
            }
        )
    return entries


def _playback_signature(recording_id: str, action: str, user_id: str, expires: int) -> str:
    message = f"{recording_id}:{action}:{user_id}:{expires}".encode("utf-8")
    key = str(settings.SECRET_KEY).encode("utf-8") + b":safe-learners-recordings"
    return hmac.new(key, message, hashlib.sha256).hexdigest()


def _playback_token(recording_id: str, action: str, user_id: str, minutes: int = 10) -> tuple[str, int]:
    expires = int(_now().timestamp()) + minutes * 60
    signature = _playback_signature(recording_id, action, user_id, expires)
    return f"{expires}.{user_id}.{signature}", expires


def _verify_playback(recording_id: str, action: str, token: str) -> None:
    try:
        raw_expires, user_id, signature = str(token or "").split(".", 2)
        expires = int(raw_expires)
    except (ValueError, AttributeError):
        raise HTTPException(status_code=403, detail="Invalid playback token")
    if expires < int(_now().timestamp()):
        raise HTTPException(status_code=403, detail="This playback link has expired")
    expected = _playback_signature(recording_id, action, user_id, expires)
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=403, detail="Invalid playback token")


async def _device_row(db: AsyncSession, device_id, school_id: str) -> EnrolledDevice:
    parsed = _as_uuid(device_id, "Device")
    device = (
        await db.execute(select(EnrolledDevice).where(EnrolledDevice.id == parsed))
    ).scalar_one_or_none()
    if device is None or str(device.school_id) != str(school_id):
        raise HTTPException(status_code=404, detail="Device not found")
    return device


async def _group_row(db: AsyncSession, group_id, school_id: str) -> SafeLearnerGroup:
    parsed = _as_uuid(group_id, "Group")
    group = (
        await db.execute(
            select(SafeLearnerGroup).where(
                SafeLearnerGroup.id == parsed, SafeLearnerGroup.school_id == str(school_id)
            )
        )
    ).scalar_one_or_none()
    if group is None:
        raise HTTPException(status_code=404, detail="Device group not found")
    return group


async def _student_row(db: AsyncSession, student_id, school_id: str) -> SafeLearnerStudent:
    parsed = _as_uuid(student_id, "Student")
    student = (
        await db.execute(
            select(SafeLearnerStudent).where(
                SafeLearnerStudent.id == parsed, SafeLearnerStudent.school_id == str(school_id)
            )
        )
    ).scalar_one_or_none()
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found")
    return student


async def _incident_row(db: AsyncSession, incident_id, school_id: str) -> SafeLearnerIncident:
    parsed = _as_uuid(incident_id, "Incident")
    incident = (
        await db.execute(
            select(SafeLearnerIncident).where(
                SafeLearnerIncident.id == parsed, SafeLearnerIncident.school_id == str(school_id)
            )
        )
    ).scalar_one_or_none()
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return incident


async def _recording_row(db: AsyncSession, recording_id, school_id: str) -> SafeLearnerRecording:
    parsed = _as_uuid(recording_id, "Recording")
    recording = (
        await db.execute(
            select(SafeLearnerRecording).where(
                SafeLearnerRecording.id == parsed,
                SafeLearnerRecording.school_id == str(school_id),
                SafeLearnerRecording.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if recording is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    return recording


def _group_json(row: SafeLearnerGroup, device_count: int = 0) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "kind": row.kind,
        "campus_id": str(row.campus_id) if row.campus_id else None,
        "is_active": bool(row.is_active),
        "device_count": device_count,
        "created_at": _iso(row.created_at),
    }


def _student_json(row: SafeLearnerStudent) -> dict:
    return {
        "id": str(row.id),
        "student_code": row.student_code,
        "full_name": row.full_name,
        "admission_no": row.admission_no,
        "class_name": row.class_name,
        "department": row.department,
        "campus_id": str(row.campus_id) if row.campus_id else None,
        "classroom": row.classroom,
        "guardian_contact": row.guardian_contact,
        "is_active": bool(row.is_active),
        "created_at": _iso(row.created_at),
    }


def _incident_json(row: SafeLearnerIncident) -> dict:
    return {
        "id": str(row.id),
        "device_id": str(row.device_id),
        "student_id": str(row.student_id) if row.student_id else None,
        "kind": row.kind,
        "category": row.category,
        "description": row.description,
        "severity": row.severity,
        "status": row.status,
        "enforcement_result": row.enforcement_result,
        "protection_state": row.protection_state,
        "assigned_to": row.assigned_to,
        "resolution_note": row.resolution_note,
        "recording_id": str(row.recording_id) if row.recording_id else None,
        "occurred_at": _iso(row.occurred_at),
        "resolved_at": _iso(row.resolved_at),
    }


def _session_json(row: SafeLearnerMonitoringSession) -> dict:
    remaining = None
    if row.unlock_at and row.status != "ENDED":
        remaining = max(int((row.unlock_at - _now()).total_seconds()), 0)
    return {
        "id": str(row.id),
        "device_id": str(row.device_id),
        "student_id": str(row.student_id) if row.student_id else None,
        "status": row.status,
        "is_recording": bool(row.is_recording),
        "current_url": row.current_url,
        "current_activity": row.current_activity,
        "lock_reason": row.lock_reason,
        "unlock_at": _iso(row.unlock_at),
        "seconds_remaining": remaining,
        "started_at": _iso(row.started_at),
        "last_frame_at": _iso(row.last_frame_at),
        "ended_at": _iso(row.ended_at),
        "live": str(row.id) in _monitor_viewers,
    }


def _recording_json(row: SafeLearnerRecording) -> dict:
    return {
        "id": str(row.id),
        "device_id": str(row.device_id),
        "student_id": str(row.student_id) if row.student_id else None,
        "session_id": str(row.session_id) if row.session_id else None,
        "incident_id": str(row.incident_id) if row.incident_id else None,
        "status": row.status,
        "quality": row.quality,
        "content_type": row.content_type,
        "size_bytes": row.size_bytes,
        "duration_seconds": row.duration_seconds,
        "started_at": _iso(row.started_at),
        "retention_until": _iso(row.retention_until),
    }


def _csv_response(rows: List[dict], filename: str) -> StreamingResponse:
    buffer = io.StringIO()
    if rows:
        writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    buffer.seek(0)
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


def _wants_csv(fmt: str | None) -> bool:
    return str(fmt or "").lower() in {"csv", "excel", "xls"}


# ------------------------------------------------------------------ pydantic


class GroupIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: str = "custom"
    campus_id: uuid.UUID | None = None


class GroupPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    kind: str | None = None
    campus_id: uuid.UUID | None = None
    is_active: bool | None = None


class GroupMembersIn(BaseModel):
    device_ids: List[uuid.UUID] = []


class DeviceRenameIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=120)


class CommandIn(BaseModel):
    command: str


class StudentIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    student_code: str | None = None
    admission_no: str | None = None
    class_name: str | None = None
    department: str | None = None
    campus_id: uuid.UUID | None = None
    classroom: str | None = None
    guardian_contact: str | None = None


class StudentPatch(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=160)
    admission_no: str | None = None
    class_name: str | None = None
    department: str | None = None
    classroom: str | None = None
    guardian_contact: str | None = None
    is_active: bool | None = None


class AssignDeviceIn(BaseModel):
    device_id: uuid.UUID
    context: str = "classroom"


class ScheduleIn(BaseModel):
    title: str = ""
    academic_year: str | None = None
    term: str | None = None
    mode: str = "STUDY"
    lock_at: datetime
    unlock_at: datetime
    timezone: str = "Africa/Lagos"
    campus_id: uuid.UUID | None = None
    group_id: uuid.UUID | None = None


class SchedulePatch(BaseModel):
    title: str | None = None
    academic_year: str | None = None
    term: str | None = None
    mode: str | None = None
    lock_at: datetime | None = None
    unlock_at: datetime | None = None
    timezone: str | None = None
    group_id: uuid.UUID | None = None
    is_active: bool | None = None


class DeviceEventIn(BaseModel):
    event_id: str = Field(min_length=4, max_length=64)
    kind: str = Field(min_length=2, max_length=48)
    detail: str | None = None
    occurred_at: datetime | None = None
    policy_version: int = 0
    protection_state: str | None = None
    enforcement_result: str | None = None


class IncidentPatch(BaseModel):
    status: str | None = None
    severity: str | None = None
    assigned_to: str | None = None
    resolution_note: str | None = None


class NoteIn(BaseModel):
    body: str = Field(min_length=1, max_length=4000)


class SessionIn(BaseModel):
    device_id: uuid.UUID
    student_id: uuid.UUID | None = None
    is_recording: bool = False
    lock_reason: str | None = None
    unlock_at: datetime | None = None


class DeviceSessionIn(BaseModel):
    student_id: uuid.UUID | None = None
    is_recording: bool = False
    lock_reason: str | None = None
    unlock_at: datetime | None = None
    current_url: str | None = None


class DeviceSessionPatch(BaseModel):
    status: str | None = None
    current_url: str | None = None
    current_activity: str | None = None


class RecordingIn(BaseModel):
    student_id: uuid.UUID | None = None
    session_id: uuid.UUID | None = None
    incident_id: uuid.UUID | None = None
    quality: str = "720p"
    content_type: str = "video/webm"
    duration_seconds: int | None = None
    retention_days: int = 30


class PolicyIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    browser: dict = {}
    hardening: dict = {}
    allowed_process_paths: List[str] | None = None
    network_isolation_enabled: bool = False


class PolicyPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    browser: dict | None = None
    hardening: dict | None = None
    allowed_process_paths: List[str] | None = None
    network_isolation_enabled: bool | None = None


class PolicyAssignIn(BaseModel):
    device_id: uuid.UUID | None = None
    group_id: uuid.UUID | None = None


# --------------------------------------------------------------- device groups


@router.post("/device-groups", status_code=201)
async def create_group(
    body: GroupIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    kind = str(body.kind or "custom").strip().lower()
    if kind not in _GROUP_KINDS:
        raise HTTPException(status_code=400, detail=f"kind must be one of {sorted(_GROUP_KINDS)}")
    name = body.name.strip()
    existing = (
        await db.execute(
            select(SafeLearnerGroup).where(
                SafeLearnerGroup.school_id == school, func.lower(SafeLearnerGroup.name) == name.lower()
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="A group with that name already exists")
    row = SafeLearnerGroup(
        school_id=school, name=name, kind=kind, campus_id=body.campus_id, created_by=_uid(current_user)
    )
    db.add(row)
    await db.commit()
    return _group_json(row)


@router.get("/device-groups")
async def list_groups(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    rows = (
        await db.execute(
            select(SafeLearnerGroup)
            .where(SafeLearnerGroup.school_id == school)
            .order_by(SafeLearnerGroup.name)
        )
    ).scalars().all()
    counts = {}
    if rows:
        counts = dict(
            (
                await db.execute(
                    select(SafeLearnerGroupMember.group_id, func.count(SafeLearnerGroupMember.id))
                    .where(SafeLearnerGroupMember.group_id.in_([row.id for row in rows]))
                    .group_by(SafeLearnerGroupMember.group_id)
                )
            ).all()
        )
    return {"groups": [_group_json(row, int(counts.get(row.id, 0))) for row in rows]}


@router.patch("/device-groups/{group_id}")
async def patch_group(
    group_id: str,
    body: GroupPatch,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    group = await _group_row(db, group_id, school_scope(current_user))
    if body.name is not None:
        group.name = body.name.strip()
    if body.kind is not None:
        kind = body.kind.strip().lower()
        if kind not in _GROUP_KINDS:
            raise HTTPException(status_code=400, detail=f"kind must be one of {sorted(_GROUP_KINDS)}")
        group.kind = kind
    if body.campus_id is not None:
        group.campus_id = body.campus_id
    if body.is_active is not None:
        group.is_active = bool(body.is_active)
    await db.commit()
    return _group_json(group)


@router.get("/device-groups/{group_id}/devices")
async def list_group_devices(
    group_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    group = await _group_row(db, group_id, school_scope(current_user))
    rows = (
        await db.execute(
            select(EnrolledDevice)
            .join(SafeLearnerGroupMember, SafeLearnerGroupMember.device_id == EnrolledDevice.id)
            .where(SafeLearnerGroupMember.group_id == group.id)
            .order_by(EnrolledDevice.display_name)
        )
    ).scalars().all()
    return {
        "group": _group_json(group, len(rows)),
        "devices": [
            {
                "id": str(device.id),
                "display_name": device.display_name,
                "state": device.state,
                "online": str(device.id) in _sockets,
                "policy_version": device.policy_version,
                "last_seen_at": _iso(device.last_seen_at),
            }
            for device in rows
        ],
    }


@router.post("/device-groups/{group_id}/members")
async def add_group_members(
    group_id: str,
    body: GroupMembersIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    group = await _group_row(db, group_id, school)
    wanted = {str(value) for value in body.device_ids[:500]}
    if not wanted:
        return {"added": 0, "total": 0}
    devices = (
        await db.execute(
            select(EnrolledDevice).where(
                EnrolledDevice.id.in_([uuid.UUID(value) for value in wanted]),
                EnrolledDevice.school_id == school,
            )
        )
    ).scalars().all()
    if len(devices) != len(wanted):
        raise HTTPException(status_code=404, detail="One or more devices are not in this school")

    present = {
        str(member.device_id)
        for member in (
            await db.execute(
                select(SafeLearnerGroupMember).where(SafeLearnerGroupMember.group_id == group.id)
            )
        ).scalars().all()
    }
    added = 0
    for device in devices:
        if str(device.id) in present:
            continue
        db.add(
            SafeLearnerGroupMember(
                group_id=group.id, device_id=device.id, added_by=_uid(current_user)
            )
        )
        added += 1
    await db.commit()
    total = int(
        (
            await db.execute(
                select(func.count(SafeLearnerGroupMember.id)).where(
                    SafeLearnerGroupMember.group_id == group.id
                )
            )
        ).scalar_one()
    )
    return {"added": added, "total": total}


@router.delete("/device-groups/{group_id}/members/{device_id}")
async def remove_group_member(
    group_id: str,
    device_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    group = await _group_row(db, group_id, school_scope(current_user))
    member = (
        await db.execute(
            select(SafeLearnerGroupMember).where(
                SafeLearnerGroupMember.group_id == group.id,
                SafeLearnerGroupMember.device_id == _as_uuid(device_id, "Device"),
            )
        )
    ).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=404, detail="Device is not in this group")
    await db.delete(member)
    await db.commit()
    return {"ok": True}


@router.post("/device-groups/{group_id}/commands")
async def group_command(
    group_id: str,
    body: CommandIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Lock, unlock or re-sync every device in a group.

    Only the reversible commands are allowed here: one misplaced click must
    not retire a whole laboratory, so UNENROLL stays a per-device action.
    """
    group = await _group_row(db, group_id, school_scope(current_user))
    command = str(body.command or "").strip().upper()
    if command not in {"LOCK_NOW", "UNLOCK_NOW", "SYNC_POLICY"}:
        raise HTTPException(status_code=400, detail="Group commands are LOCK_NOW, UNLOCK_NOW and SYNC_POLICY")
    if command not in ALLOWED_COMMANDS:
        raise HTTPException(status_code=400, detail="Unsupported command")

    devices = (
        await db.execute(
            select(EnrolledDevice)
            .join(SafeLearnerGroupMember, SafeLearnerGroupMember.device_id == EnrolledDevice.id)
            .where(SafeLearnerGroupMember.group_id == group.id, EnrolledDevice.is_active.is_(True))
        )
    ).scalars().all()

    results = []
    for device in devices:
        payload = None
        if command in {"LOCK_NOW", "UNLOCK_NOW"}:
            device.state = "LOCKED" if command == "LOCK_NOW" else "UNLOCKED"
            _bump_policy(device, state=device.state.lower())
        if command == "UNLOCK_NOW":
            grant = sign_ticket(str(device.id), device.policy_version)
            payload = {
                "ticket": grant["ticket"],
                "expires_at": grant["expires_at"],
                "nonce": grant["nonce"],
            }
        row = await _queue_command(db, device, command, _uid(current_user), payload)
        results.append({"device_id": str(device.id), "delivered": row.delivered_at is not None})
    await db.commit()
    return {
        "ok": True,
        "command": command,
        "devices": len(results),
        "delivered": sum(1 for row in results if row["delivered"]),
        "results": results,
    }


# ------------------------------------------------------------- per-device detail


@router.patch("/devices/{device_id}")
async def rename_device(
    device_id: str,
    body: DeviceRenameIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Rename a computer (`GLA-PORT-LAB01-PC001`) without touching its identity.

    The permanent device code and the UUID are never derived from the name, so
    reports and recordings survive a rename.
    """
    device = await _device_row(db, device_id, school_scope(current_user))
    device.display_name = body.display_name.strip()[:120]
    await db.commit()
    return {
        "id": str(device.id),
        "device_code": device.device_code,
        "display_name": device.display_name,
    }


@router.get("/commands/{command_id}")
async def get_command(
    command_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Delivery state of one remote action.

    A command is only APPLIED once the device acknowledged it. An unclaimed
    command expires rather than looking successful because it was sent.
    """
    school = school_scope(current_user)
    command = (
        await db.execute(
            select(DeviceCommand).where(DeviceCommand.id == _as_uuid(command_id, "Command"))
        )
    ).scalar_one_or_none()
    if command is None:
        raise HTTPException(status_code=404, detail="Command not found")
    device = (
        await db.execute(select(EnrolledDevice).where(EnrolledDevice.id == command.device_id))
    ).scalar_one_or_none()
    if device is None or str(device.school_id) != school:
        raise HTTPException(status_code=404, detail="Command not found")

    if command.acknowledged_at:
        state = "APPLIED"
    elif command.delivered_at:
        state = "RECEIVED"
    elif command.created_at and _now() - command.created_at > timedelta(minutes=15):
        state = "EXPIRED"
    else:
        state = "PENDING"
    return {
        "id": str(command.id),
        "device_id": str(command.device_id),
        "command": command.command,
        "state": state,
        "has_payload": bool(command.payload),
        "issued_by": command.issued_by,
        "created_at": _iso(command.created_at),
        "delivered_at": _iso(command.delivered_at),
        "acknowledged_at": _iso(command.acknowledged_at),
        "applied_policy_version": command.applied_policy_version,
    }


# --------------------------------------------------------------------- students


async def _next_student_code(db: AsyncSession, school: str) -> str:
    total = int(
        (
            await db.execute(
                select(func.count(SafeLearnerStudent.id)).where(SafeLearnerStudent.school_id == school)
            )
        ).scalar_one()
    )
    for offset in range(1, 500):
        code = f"STU-{total + offset:05d}"
        taken = (
            await db.execute(
                select(SafeLearnerStudent.id).where(
                    SafeLearnerStudent.school_id == school, SafeLearnerStudent.student_code == code
                )
            )
        ).scalar_one_or_none()
        if taken is None:
            return code
    raise HTTPException(status_code=503, detail="Could not allocate a student code")


@router.post("/students", status_code=201)
async def create_student(
    body: StudentIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    code = (body.student_code or "").strip() or await _next_student_code(db, school)
    duplicate = (
        await db.execute(
            select(SafeLearnerStudent.id).where(
                SafeLearnerStudent.school_id == school, SafeLearnerStudent.student_code == code
            )
        )
    ).scalar_one_or_none()
    if duplicate is not None:
        raise HTTPException(status_code=409, detail="That student code is already used")
    row = SafeLearnerStudent(
        school_id=school,
        student_code=code,
        full_name=body.full_name.strip(),
        admission_no=(body.admission_no or "").strip() or None,
        class_name=(body.class_name or "").strip() or None,
        department=(body.department or "").strip() or None,
        campus_id=body.campus_id,
        classroom=(body.classroom or "").strip() or None,
        guardian_contact=(body.guardian_contact or "").strip() or None,
    )
    db.add(row)
    await db.commit()
    return _student_json(row)


@router.get("/students")
async def list_students(
    q: str | None = None,
    class_name: str | None = None,
    active_only: bool = True,
    limit: int = Query(default=200, ge=1, le=1000),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    stmt = select(SafeLearnerStudent).where(SafeLearnerStudent.school_id == school)
    if active_only:
        stmt = stmt.where(SafeLearnerStudent.is_active.is_(True))
    if class_name:
        stmt = stmt.where(SafeLearnerStudent.class_name == class_name)
    if q:
        like = f"%{q.strip()}%"
        stmt = stmt.where(
            SafeLearnerStudent.full_name.ilike(like)
            | SafeLearnerStudent.student_code.ilike(like)
            | SafeLearnerStudent.admission_no.ilike(like)
        )
    rows = (
        await db.execute(stmt.order_by(SafeLearnerStudent.full_name).limit(limit).offset(offset))
    ).scalars().all()

    links = {}
    if rows:
        assignments = (
            await db.execute(
                select(SafeLearnerAssignment).where(
                    SafeLearnerAssignment.student_id.in_([row.id for row in rows]),
                    SafeLearnerAssignment.is_active.is_(True),
                )
            )
        ).scalars().all()
        links = {assignment.student_id: assignment for assignment in assignments}

    students = []
    for row in rows:
        payload = _student_json(row)
        link = links.get(row.id)
        payload["device_id"] = str(link.device_id) if link else None
        students.append(payload)
    return {"students": students, "count": len(students)}


@router.get("/students/{student_id}")
async def get_student(
    student_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    student = await _student_row(db, student_id, school_scope(current_user))
    history = (
        await db.execute(
            select(SafeLearnerAssignment)
            .where(SafeLearnerAssignment.student_id == student.id)
            .order_by(SafeLearnerAssignment.assigned_at.desc())
            .limit(50)
        )
    ).scalars().all()
    payload = _student_json(student)
    payload["assignments"] = [
        {
            "id": str(row.id),
            "device_id": str(row.device_id),
            "context": row.context,
            "is_active": bool(row.is_active),
            "assigned_at": _iso(row.assigned_at),
            "ended_at": _iso(row.ended_at),
        }
        for row in history
    ]
    return payload


@router.patch("/students/{student_id}")
async def patch_student(
    student_id: str,
    body: StudentPatch,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    student = await _student_row(db, student_id, school_scope(current_user))
    for field in ("full_name", "admission_no", "class_name", "department", "classroom", "guardian_contact"):
        value = getattr(body, field)
        if value is not None:
            setattr(student, field, value.strip() or None)
    if body.is_active is not None:
        student.is_active = bool(body.is_active)
    student.updated_at = _now()
    await db.commit()
    return _student_json(student)


@router.post("/students/{student_id}/assign-device", status_code=201)
async def assign_device(
    student_id: str,
    body: AssignDeviceIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Assign a student to a computer, ending the previous active links.

    Both sides are closed first (the student's old computer and whoever used
    this computer before), so a device can never have two active owners.
    """
    school = school_scope(current_user)
    student = await _student_row(db, student_id, school)
    device = await _device_row(db, body.device_id, school)

    active = (
        await db.execute(
            select(SafeLearnerAssignment).where(
                SafeLearnerAssignment.is_active.is_(True),
                (SafeLearnerAssignment.student_id == student.id)
                | (SafeLearnerAssignment.device_id == device.id),
            )
        )
    ).scalars().all()
    for row in active:
        row.is_active = False
        row.ended_at = _now()

    row = SafeLearnerAssignment(
        school_id=school,
        student_id=student.id,
        device_id=device.id,
        context=str(body.context or "classroom")[:24],
        assigned_by=_uid(current_user),
    )
    db.add(row)
    await db.commit()
    return {
        "id": str(row.id),
        "student_id": str(student.id),
        "device_id": str(device.id),
        "context": row.context,
        "assigned_at": _iso(row.assigned_at),
    }


# -------------------------------------------------------------------- schedules


@router.post("/schedules", status_code=201)
async def create_schedule(
    body: ScheduleIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    mode = str(body.mode or "STUDY").strip().upper()
    if mode not in _SCHEDULE_MODES:
        raise HTTPException(status_code=400, detail=f"mode must be one of {sorted(_SCHEDULE_MODES)}")
    if body.unlock_at <= body.lock_at:
        raise HTTPException(status_code=400, detail="unlock_at must be after lock_at")
    if body.group_id is not None:
        await _group_row(db, body.group_id, school)
    row = SafeLearnerSchedule(
        school_id=school,
        title=(body.title or body.term or "Study schedule")[:160],
        academic_year=(body.academic_year or "")[:20] or None,
        term=(body.term or "")[:60] or None,
        mode=mode,
        lock_at=body.lock_at,
        unlock_at=body.unlock_at,
        timezone=(body.timezone or "Africa/Lagos")[:64],
        campus_id=body.campus_id,
        group_id=body.group_id,
        created_by=_uid(current_user),
    )
    db.add(row)
    await db.commit()
    return _schedule_json(row)


def _schedule_json(row: SafeLearnerSchedule) -> dict:
    return {
        "id": str(row.id),
        "title": row.title,
        "academic_year": row.academic_year,
        "term": row.term,
        "mode": row.mode,
        "lock_at": _iso(row.lock_at),
        "unlock_at": _iso(row.unlock_at),
        "timezone": row.timezone,
        "group_id": str(row.group_id) if row.group_id else None,
        "is_active": bool(row.is_active),
    }


@router.get("/schedules")
async def list_schedules(
    group_id: str | None = None,
    active_only: bool = False,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    stmt = select(SafeLearnerSchedule).where(SafeLearnerSchedule.school_id == school)
    if active_only:
        stmt = stmt.where(SafeLearnerSchedule.is_active.is_(True))
    if group_id:
        stmt = stmt.where(SafeLearnerSchedule.group_id == _as_uuid(group_id, "Group"))
    rows = (await db.execute(stmt.order_by(SafeLearnerSchedule.lock_at.desc()).limit(200))).scalars().all()
    return {"schedules": [_schedule_json(row) for row in rows]}


@router.patch("/schedules/{schedule_id}")
async def patch_schedule(
    schedule_id: str,
    body: SchedulePatch,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    schedule = (
        await db.execute(
            select(SafeLearnerSchedule).where(
                SafeLearnerSchedule.id == _as_uuid(schedule_id, "Schedule"),
                SafeLearnerSchedule.school_id == school,
            )
        )
    ).scalar_one_or_none()
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")

    if body.mode is not None:
        mode = body.mode.strip().upper()
        if mode not in _SCHEDULE_MODES:
            raise HTTPException(status_code=400, detail=f"mode must be one of {sorted(_SCHEDULE_MODES)}")
        schedule.mode = mode
    for field in ("title", "academic_year", "term", "timezone"):
        value = getattr(body, field)
        if value is not None:
            setattr(schedule, field, value.strip() or None)
    if body.lock_at is not None:
        schedule.lock_at = body.lock_at
    if body.unlock_at is not None:
        schedule.unlock_at = body.unlock_at
    if body.group_id is not None:
        await _group_row(db, body.group_id, school)
        schedule.group_id = body.group_id
    if body.is_active is not None:
        schedule.is_active = bool(body.is_active)
    if schedule.unlock_at <= schedule.lock_at:
        raise HTTPException(status_code=400, detail="unlock_at must be after lock_at")
    schedule.updated_at = _now()
    await db.commit()
    return _schedule_json(schedule)


@router.delete("/schedules/{schedule_id}")
async def delete_schedule(
    schedule_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    schedule = (
        await db.execute(
            select(SafeLearnerSchedule).where(
                SafeLearnerSchedule.id == _as_uuid(schedule_id, "Schedule"),
                SafeLearnerSchedule.school_id == school_scope(current_user),
            )
        )
    ).scalar_one_or_none()
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")
    schedule.is_active = False
    schedule.updated_at = _now()
    await db.commit()
    return {"ok": True}


@router.post("/schedules/{schedule_id}/apply")
async def apply_schedule(
    schedule_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Push the school's active schedules into each device's cached policy.

    The guard keeps its own copy, so a laptop that is offline when the term
    starts still locks on time. Only the schedules in this schedule's scope
    (its group, or the whole school) are sent.
    """
    school = school_scope(current_user)
    schedule = (
        await db.execute(
            select(SafeLearnerSchedule).where(
                SafeLearnerSchedule.id == _as_uuid(schedule_id, "Schedule"),
                SafeLearnerSchedule.school_id == school,
            )
        )
    ).scalar_one_or_none()
    if schedule is None:
        raise HTTPException(status_code=404, detail="Schedule not found")

    schedules = (
        await db.execute(
            select(SafeLearnerSchedule).where(
                SafeLearnerSchedule.school_id == school,
                SafeLearnerSchedule.is_active.is_(True),
                SafeLearnerSchedule.group_id == schedule.group_id,
            )
        )
    ).scalars().all()
    entries = _schedule_entries(schedules)

    if schedule.group_id is not None:
        devices = (
            await db.execute(
                select(EnrolledDevice)
                .join(SafeLearnerGroupMember, SafeLearnerGroupMember.device_id == EnrolledDevice.id)
                .where(
                    SafeLearnerGroupMember.group_id == schedule.group_id,
                    EnrolledDevice.school_id == school,
                    EnrolledDevice.is_active.is_(True),
                )
            )
        ).scalars().all()
    else:
        devices = (
            await db.execute(
                select(EnrolledDevice).where(
                    EnrolledDevice.school_id == school, EnrolledDevice.is_active.is_(True)
                )
            )
        ).scalars().all()

    for device in devices:
        _bump_policy(device, schedules=entries)
        await _queue_command(db, device, "SYNC_POLICY", _uid(current_user))
    await db.commit()
    return {"ok": True, "devices": len(devices), "schedules": len(entries)}


# -------------------------------------------------------------------- incidents


async def _record_incident(
    db: AsyncSession,
    device: EnrolledDevice,
    event_id: str,
    kind: str,
    detail: str | None,
    occurred_at: datetime | None,
    protection_state: str | None,
    enforcement_result: str | None,
) -> SafeLearnerIncident | None:
    """One incident per reported event id; Low warnings stay audit-only."""
    existing = (
        await db.execute(
            select(SafeLearnerIncident).where(
                SafeLearnerIncident.device_id == device.id, SafeLearnerIncident.event_id == event_id
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return existing
    severity = _severity_for(kind)
    if severity == "LOW":
        return None

    assignment = (
        await db.execute(
            select(SafeLearnerAssignment).where(
                SafeLearnerAssignment.device_id == device.id, SafeLearnerAssignment.is_active.is_(True)
            )
        )
    ).scalar_one_or_none()
    row = SafeLearnerIncident(
        school_id=str(device.school_id),
        device_id=device.id,
        student_id=assignment.student_id if assignment else None,
        event_id=event_id,
        kind=str(kind)[:48],
        category=_category_for(kind),
        description=(detail or f"{kind} reported by the device")[:4000],
        severity=severity,
        enforcement_result=(enforcement_result or "blocked")[:120],
        protection_state=(protection_state or device.state or "")[:40] or None,
        detail={"kind": kind, "detail": detail},
        occurred_at=occurred_at or _now(),
    )
    db.add(row)
    await db.flush()
    return row


@device_router.post("/devices/{device_id}/security/events", status_code=201)
async def device_security_event(
    device_id: str,
    body: DeviceEventIn,
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    """The guard reports a security event; this keeps it and opens an incident.

    A Low-severity event is stored in the audit stream only — the portal should
    not page anyone because a sync retried.
    """
    require_same_device(device, device_id)
    occurred = body.occurred_at or _now()
    duplicate = (
        await db.execute(
            select(DeviceAuditEvent.id).where(
                DeviceAuditEvent.device_id == device.id, DeviceAuditEvent.event_id == body.event_id
            )
        )
    ).scalar_one_or_none()
    if duplicate is None:
        db.add(
            DeviceAuditEvent(
                device_id=device.id,
                event_id=body.event_id,
                kind=body.kind[:48],
                detail=body.detail,
                occurred_at=occurred,
                policy_version=body.policy_version,
            )
        )
    incident = await _record_incident(
        db, device, body.event_id, body.kind, body.detail, occurred,
        body.protection_state, body.enforcement_result,
    )
    await db.commit()
    return {
        "ok": True,
        "severity": _severity_for(body.kind),
        "incident_id": str(incident.id) if incident else None,
    }


@router.get("/security/incidents")
async def list_incidents(
    severity: str | None = None,
    status: str | None = None,
    device_id: str | None = None,
    student_id: str | None = None,
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    limit: int = Query(default=200, ge=1, le=1000),
    fmt: str | None = Query(default=None, alias="format"),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    stmt = select(SafeLearnerIncident).where(SafeLearnerIncident.school_id == school)
    if severity:
        stmt = stmt.where(SafeLearnerIncident.severity == severity.strip().upper())
    if status:
        stmt = stmt.where(SafeLearnerIncident.status == status.strip().upper())
    if device_id:
        stmt = stmt.where(SafeLearnerIncident.device_id == _as_uuid(device_id, "Device"))
    if student_id:
        stmt = stmt.where(SafeLearnerIncident.student_id == _as_uuid(student_id, "Student"))
    if date_from:
        stmt = stmt.where(SafeLearnerIncident.occurred_at >= date_from)
    if date_to:
        stmt = stmt.where(SafeLearnerIncident.occurred_at <= date_to)
    rows = (
        await db.execute(stmt.order_by(SafeLearnerIncident.occurred_at.desc()).limit(limit))
    ).scalars().all()
    payload = [_incident_json(row) for row in rows]
    if _wants_csv(fmt):
        return _csv_response(payload, "safe-learners-incidents.csv")
    return {"incidents": payload, "count": len(payload)}


@router.get("/security/incidents/{incident_id}")
async def get_incident(
    incident_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    incident = await _incident_row(db, incident_id, school_scope(current_user))
    notes = (
        await db.execute(
            select(SafeLearnerIncidentNote)
            .where(SafeLearnerIncidentNote.incident_id == incident.id)
            .order_by(SafeLearnerIncidentNote.created_at)
        )
    ).scalars().all()
    payload = _incident_json(incident)
    payload["notes"] = [
        {
            "id": str(note.id),
            "author_id": note.author_id,
            "author_name": note.author_name,
            "body": note.body,
            "created_at": _iso(note.created_at),
        }
        for note in notes
    ]
    payload["device"] = None
    device = (
        await db.execute(select(EnrolledDevice).where(EnrolledDevice.id == incident.device_id))
    ).scalar_one_or_none()
    if device is not None:
        payload["device"] = {
            "id": str(device.id),
            "display_name": device.display_name,
            "state": device.state,
            "policy_version": device.policy_version,
        }
    return payload


@router.patch("/security/incidents/{incident_id}")
async def patch_incident(
    incident_id: str,
    body: IncidentPatch,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    incident = await _incident_row(db, incident_id, school_scope(current_user))
    if body.severity is not None:
        severity = body.severity.strip().upper()
        if severity not in _SEVERITIES:
            raise HTTPException(status_code=400, detail=f"severity must be one of {sorted(_SEVERITIES)}")
        incident.severity = severity
    if body.status is not None:
        status = body.status.strip().upper()
        if status not in _INCIDENT_STATUSES:
            raise HTTPException(status_code=400, detail=f"status must be one of {sorted(_INCIDENT_STATUSES)}")
        incident.status = status
        incident.resolved_at = _now() if status == "RESOLVED" else None
    if body.assigned_to is not None:
        incident.assigned_to = body.assigned_to.strip() or None
    if body.resolution_note is not None:
        incident.resolution_note = body.resolution_note.strip() or None
        db.add(
            SafeLearnerIncidentNote(
                incident_id=incident.id,
                author_id=_uid(current_user),
                author_name=_name(current_user),
                body=body.resolution_note.strip() or "note cleared",
            )
        )
    await db.commit()
    return _incident_json(incident)


@router.post("/security/incidents/{incident_id}/notes", status_code=201)
async def add_incident_note(
    incident_id: str,
    body: NoteIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    incident = await _incident_row(db, incident_id, school_scope(current_user))
    note = SafeLearnerIncidentNote(
        incident_id=incident.id,
        author_id=_uid(current_user),
        author_name=_name(current_user),
        body=body.body.strip(),
    )
    db.add(note)
    await db.commit()
    return {"id": str(note.id), "created_at": _iso(note.created_at)}


# ------------------------------------------------------------ monitoring sessions


@router.post("/monitoring/sessions", status_code=201)
async def start_monitoring(
    body: SessionIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    device = await _device_row(db, body.device_id, school)
    student_id = body.student_id
    if student_id is None:
        assignment = (
            await db.execute(
                select(SafeLearnerAssignment).where(
                    SafeLearnerAssignment.device_id == device.id,
                    SafeLearnerAssignment.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        student_id = assignment.student_id if assignment else None
    elif student_id is not None:
        await _student_row(db, student_id, school)

    existing = (
        await db.execute(
            select(SafeLearnerMonitoringSession).where(
                SafeLearnerMonitoringSession.device_id == device.id,
                SafeLearnerMonitoringSession.status.in_(["LIVE", "PAUSED"]),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        return _session_json(existing)

    row = SafeLearnerMonitoringSession(
        school_id=school,
        device_id=device.id,
        student_id=student_id,
        status="LIVE",
        is_recording=bool(body.is_recording),
        lock_reason=(body.lock_reason or "")[:160] or None,
        unlock_at=body.unlock_at,
        created_by=_uid(current_user),
    )
    db.add(row)
    await db.commit()
    return _session_json(row)


@router.get("/monitoring/sessions")
async def list_monitoring(
    status: str | None = None,
    device_id: str | None = None,
    student_id: str | None = None,
    limit: int = Query(default=200, ge=1, le=1000),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    stmt = select(SafeLearnerMonitoringSession).where(SafeLearnerMonitoringSession.school_id == school)
    if status:
        stmt = stmt.where(SafeLearnerMonitoringSession.status == status.strip().upper())
    if device_id:
        stmt = stmt.where(SafeLearnerMonitoringSession.device_id == _as_uuid(device_id, "Device"))
    if student_id:
        stmt = stmt.where(SafeLearnerMonitoringSession.student_id == _as_uuid(student_id, "Student"))
    rows = (
        await db.execute(stmt.order_by(SafeLearnerMonitoringSession.started_at.desc()).limit(limit))
    ).scalars().all()
    return {"sessions": [_session_json(row) for row in rows], "count": len(rows)}


@router.get("/monitoring/sessions/{session_id}")
async def get_monitoring(
    session_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    session = (
        await db.execute(
            select(SafeLearnerMonitoringSession).where(
                SafeLearnerMonitoringSession.id == _as_uuid(session_id, "Monitoring session"),
                SafeLearnerMonitoringSession.school_id == school_scope(current_user),
            )
        )
    ).scalar_one_or_none()
    if session is None:
        raise HTTPException(status_code=404, detail="Monitoring session not found")
    payload = _session_json(session)
    device = (
        await db.execute(select(EnrolledDevice).where(EnrolledDevice.id == session.device_id))
    ).scalar_one_or_none()
    payload["device"] = (
        {
            "id": str(device.id),
            "display_name": device.display_name,
            "state": device.state,
            "online": str(device.id) in _sockets,
            "battery_pct": device.battery_pct,
            "last_seen_at": _iso(device.last_seen_at),
        }
        if device
        else None
    )
    return payload


@router.post("/monitoring/sessions/{session_id}/end")
async def end_monitoring(
    session_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    session = (
        await db.execute(
            select(SafeLearnerMonitoringSession).where(
                SafeLearnerMonitoringSession.id == _as_uuid(session_id, "Monitoring session"),
                SafeLearnerMonitoringSession.school_id == school_scope(current_user),
            )
        )
    ).scalar_one_or_none()
    if session is None:
        raise HTTPException(status_code=404, detail="Monitoring session not found")
    session.status = "ENDED"
    session.ended_at = _now()
    await db.commit()
    return _session_json(session)


@device_router.post("/devices/{device_id}/monitoring/sessions", status_code=201)
async def device_start_monitoring(
    device_id: str,
    body: DeviceSessionIn,
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    """The guard opens (or refreshes) the monitoring channel when it locks."""
    require_same_device(device, device_id)
    row = (
        await db.execute(
            select(SafeLearnerMonitoringSession).where(
                SafeLearnerMonitoringSession.device_id == device.id,
                SafeLearnerMonitoringSession.status.in_(["LIVE", "PAUSED"]),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        assignment = (
            await db.execute(
                select(SafeLearnerAssignment).where(
                    SafeLearnerAssignment.device_id == device.id,
                    SafeLearnerAssignment.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        row = SafeLearnerMonitoringSession(
            school_id=str(device.school_id),
            device_id=device.id,
            student_id=body.student_id or (assignment.student_id if assignment else None),
            status="LIVE",
            is_recording=bool(body.is_recording),
            lock_reason=(body.lock_reason or "")[:160] or None,
            unlock_at=body.unlock_at,
            current_url=(body.current_url or "")[:600] or None,
            created_by="device",
        )
    else:
        row.is_recording = bool(body.is_recording) or row.is_recording
        row.unlock_at = body.unlock_at or row.unlock_at
        row.current_url = (body.current_url or "")[:600] or row.current_url
    db.add(row)
    await db.commit()
    return _session_json(row)


@device_router.patch("/devices/{device_id}/monitoring/sessions/{session_id}")
async def device_update_monitoring(
    device_id: str,
    session_id: str,
    body: DeviceSessionPatch,
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    require_same_device(device, device_id)
    row = (
        await db.execute(
            select(SafeLearnerMonitoringSession).where(
                SafeLearnerMonitoringSession.id == _as_uuid(session_id, "Monitoring session"),
                SafeLearnerMonitoringSession.device_id == device.id,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Monitoring session not found")
    if body.status is not None:
        status = body.status.strip().upper()
        if status not in {"LIVE", "PAUSED", "ENDED", "OFFLINE"}:
            raise HTTPException(status_code=400, detail="Invalid session status")
        row.status = status
        if status == "ENDED":
            row.ended_at = _now()
    if body.current_url is not None:
        row.current_url = body.current_url[:600] or None
    if body.current_activity is not None:
        row.current_activity = body.current_activity[:120] or None
    await db.commit()
    return _session_json(row)


async def _ws_staff(token: str, session: SafeLearnerMonitoringSession) -> dict | None:
    payload = decode_token(token)
    if not payload or payload.get("type") != "access":
        return None
    try:
        user_id = uuid.UUID(str(payload.get("sub")))
    except (ValueError, TypeError):
        return None
    async with AsyncSessionLocal() as db:
        user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
        if user is None or not user.is_active:
            return None
        if str(getattr(user, "role", "")).lower().replace("userrole.", "") == "admin":
            return {"user": user}
        if str(getattr(user, "school_id", "") or "") != str(session.school_id):
            return None
        return {"user": user}


@stream_router.websocket("/monitoring/sessions/{session_id}/stream")
async def monitoring_stream(websocket: WebSocket, session_id: str, token: str = Query(default="")):
    """Live screen relay for one channel.

    The device authenticates with its device token and publishes frames; a
    signed-in member of the same school subscribes with their JWT. Nothing is
    stored here — the recording path is separate and explicit.
    """
    await websocket.accept()
    key = str(session_id)
    role = "viewer"
    try:
        session_uuid = uuid.UUID(str(session_id))
    except (ValueError, TypeError):
        await websocket.close(code=4404)
        return
    async with AsyncSessionLocal() as db:
        session = (
            await db.execute(
                select(SafeLearnerMonitoringSession).where(SafeLearnerMonitoringSession.id == session_uuid)
            )
        ).scalar_one_or_none()
        if session is None:
            await websocket.close(code=4404)
            return
        device = (
            await db.execute(
                select(EnrolledDevice).where(EnrolledDevice.device_token_hash == hash_device_token(token))
            )
        ).scalar_one_or_none()
        if device is not None and device.id == session.device_id:
            role = "publisher"
        elif device is not None:
            await websocket.close(code=4403)
            return
        else:
            if await _ws_staff(token, session) is None:
                await websocket.close(code=4401)
                return

    if role == "publisher":
        _monitor_publishers.setdefault(key, set()).add(websocket)
        try:
            while True:
                frame = await websocket.receive_text()
                for viewer in list(_monitor_viewers.get(key, set())):
                    try:
                        await viewer.send_text(frame)
                    except Exception:
                        _monitor_viewers.get(key, set()).discard(viewer)
        except WebSocketDisconnect:
            pass
        finally:
            _monitor_publishers.get(key, set()).discard(websocket)
            async with AsyncSessionLocal() as db:
                row = (
                    await db.execute(
                        select(SafeLearnerMonitoringSession).where(
                            SafeLearnerMonitoringSession.id == _as_uuid(session_id, "Monitoring session")
                        )
                    )
                ).scalar_one_or_none()
                if row is not None:
                    row.last_frame_at = _now()
                    await db.commit()
        return

    _monitor_viewers.setdefault(key, set()).add(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        _monitor_viewers.get(key, set()).discard(websocket)


# -------------------------------------------------------------------- recordings


@device_router.post("/recordings", status_code=201)
async def create_recording(
    body: RecordingIn,
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    """Register a recording before the file is uploaded."""
    session = None
    if body.session_id is not None:
        session = (
            await db.execute(
                select(SafeLearnerMonitoringSession).where(
                    SafeLearnerMonitoringSession.id == body.session_id,
                    SafeLearnerMonitoringSession.device_id == device.id,
                )
            )
        ).scalar_one_or_none()
        if session is None:
            raise HTTPException(status_code=404, detail="Monitoring session not found")

    student_id = body.student_id or (session.student_id if session else None)
    row = SafeLearnerRecording(
        school_id=str(device.school_id),
        device_id=device.id,
        student_id=student_id,
        session_id=session.id if session else None,
        incident_id=body.incident_id,
        quality=(body.quality or "720p")[:12],
        content_type=(body.content_type or "video/webm")[:80],
        duration_seconds=body.duration_seconds,
        retention_until=_now() + timedelta(days=max(1, min(body.retention_days, 365))),
        status="UPLOADING",
    )
    db.add(row)
    await db.commit()
    return {"id": str(row.id), "upload": f"/api/v1/recordings/{row.id}/content", "status": row.status}


@device_router.put("/recordings/{recording_id}/content")
async def upload_recording(
    recording_id: str,
    file: UploadFile = File(...),
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    """Store the recording body. Local disk in a single-node deployment."""
    row = (
        await db.execute(
            select(SafeLearnerRecording).where(
                SafeLearnerRecording.id == _as_uuid(recording_id, "Recording"),
                SafeLearnerRecording.device_id == device.id,
                SafeLearnerRecording.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Recording not found")

    _RECORDING_DIR.mkdir(parents=True, exist_ok=True)
    target = _RECORDING_DIR / f"{row.id}.bin"
    digest = hashlib.sha256()
    written = 0
    try:
        with target.open("wb") as handle:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                written += len(chunk)
                if written > _MAX_RECORDING_BYTES:
                    raise HTTPException(status_code=413, detail="Recording exceeds the size limit")
                digest.update(chunk)
                handle.write(chunk)
    except HTTPException:
        target.unlink(missing_ok=True)
        raise
    finally:
        await file.close()

    row.storage_key = target.name
    row.size_bytes = written
    row.checksum = digest.hexdigest()
    row.status = "READY"
    await db.commit()
    return {"ok": True, "id": str(row.id), "size_bytes": written, "checksum": row.checksum}


@router.get("/recordings")
async def list_recordings(
    student_id: str | None = None,
    device_id: str | None = None,
    incident_id: str | None = None,
    status: str | None = None,
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    limit: int = Query(default=200, ge=1, le=1000),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    stmt = select(SafeLearnerRecording).where(
        SafeLearnerRecording.school_id == school, SafeLearnerRecording.deleted_at.is_(None)
    )
    if student_id:
        stmt = stmt.where(SafeLearnerRecording.student_id == _as_uuid(student_id, "Student"))
    if device_id:
        stmt = stmt.where(SafeLearnerRecording.device_id == _as_uuid(device_id, "Device"))
    if incident_id:
        stmt = stmt.where(SafeLearnerRecording.incident_id == _as_uuid(incident_id, "Incident"))
    if status:
        stmt = stmt.where(SafeLearnerRecording.status == status.strip().upper())
    if date_from:
        stmt = stmt.where(SafeLearnerRecording.started_at >= date_from)
    if date_to:
        stmt = stmt.where(SafeLearnerRecording.started_at <= date_to)
    rows = (
        await db.execute(stmt.order_by(SafeLearnerRecording.started_at.desc()).limit(limit))
    ).scalars().all()
    return {"recordings": [_recording_json(row) for row in rows], "count": len(rows)}


@router.get("/recordings/{recording_id}")
async def get_recording(
    recording_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    recording = await _recording_row(db, recording_id, school_scope(current_user))
    payload = _recording_json(recording)
    access = (
        await db.execute(
            select(SafeLearnerRecordingAccess)
            .where(SafeLearnerRecordingAccess.recording_id == recording.id)
            .order_by(SafeLearnerRecordingAccess.created_at.desc())
            .limit(50)
        )
    ).scalars().all()
    payload["access_log"] = [
        {
            "user_id": row.user_id,
            "user_name": row.user_name,
            "action": row.action,
            "created_at": _iso(row.created_at),
        }
        for row in access
    ]
    if recording.incident_id:
        incident = (
            await db.execute(select(SafeLearnerIncident).where(SafeLearnerIncident.id == recording.incident_id))
        ).scalar_one_or_none()
        payload["incident"] = _incident_json(incident) if incident else None
    return payload


@router.post("/recordings/{recording_id}/authorize-playback")
async def authorize_playback(
    recording_id: str,
    request: Request,
    action: str = "playback",
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Issue a short-lived, signed link for playback or download.

    The authorisation itself is audited, not just the stream request, so the
    access report shows who asked for a student's footage and when.
    """
    recording = await _recording_row(db, recording_id, school_scope(current_user))
    if recording.status != "READY" or not recording.storage_key:
        raise HTTPException(status_code=409, detail="This recording has no stored file yet")
    action = "download" if str(action).lower() == "download" else "playback"
    token, expires = _playback_token(str(recording.id), action, _uid(current_user))
    db.add(
        SafeLearnerRecordingAccess(
            recording_id=recording.id,
            school_id=recording.school_id,
            user_id=_uid(current_user),
            user_name=_name(current_user),
            action=action,
            ip_address=(request.client.host if request.client else None),
        )
    )
    await db.commit()
    return {
        "url": f"/api/v1/recordings/{recording.id}/content?token={token}&action={action}",
        "token": token,
        "expires_at": _iso(datetime.utcfromtimestamp(expires)),
        "action": action,
    }


@router.get("/recordings/{recording_id}/content")
async def recording_content(
    recording_id: str,
    token: str = Query(default=""),
    action: str = Query(default="playback"),
    db: AsyncSession = Depends(get_db),
):
    # No bearer header: this URL is consumed by a <video> element. The signed,
    # short-lived token is the authorisation, and issuing it was audited.
    recording = (
        await db.execute(
            select(SafeLearnerRecording).where(
                SafeLearnerRecording.id == _as_uuid(recording_id, "Recording"),
                SafeLearnerRecording.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if recording is None:
        raise HTTPException(status_code=404, detail="Recording not found")
    _verify_playback(str(recording.id), "download" if action == "download" else "playback", token)
    if not recording.storage_key:
        raise HTTPException(status_code=404, detail="Recording file not found")
    target = (_RECORDING_DIR / recording.storage_key).resolve()
    try:
        target.relative_to(_RECORDING_DIR.resolve())
    except ValueError:
        raise HTTPException(status_code=404, detail="Recording file not found")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="Recording file is not on this server")
    return FileResponse(
        target,
        media_type=recording.content_type or "application/octet-stream",
        filename=f"{recording.id}{'.webm' if 'webm' in (recording.content_type or '') else '.bin'}",
    )


@router.delete("/recordings/{recording_id}")
async def delete_recording(
    recording_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Retire footage from the library. Metadata is kept for the audit trail."""
    recording = await _recording_row(db, recording_id, school_scope(current_user))
    recording.deleted_at = _now()
    recording.status = "EXPIRED"
    await db.commit()
    return {"ok": True}


# ---------------------------------------------------------------------- policies


@router.post("/policies", status_code=201)
async def create_policy(
    body: PolicyIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    browser = _validate_browser_policy(body.browser or {})
    name = body.name.strip()
    existing = (
        await db.execute(
            select(SafeLearnerPolicyTemplate).where(
                SafeLearnerPolicyTemplate.school_id == school,
                func.lower(SafeLearnerPolicyTemplate.name) == name.lower(),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="A policy with that name already exists")
    row = SafeLearnerPolicyTemplate(
        school_id=school,
        name=name,
        mode=browser["mode"],
        browser=browser,
        hardening=_validate_hardening(body.hardening or {}),
        allowed_process_paths=[path[:260] for path in (body.allowed_process_paths or [])[:64]],
        network_isolation_enabled=bool(body.network_isolation_enabled),
        created_by=_uid(current_user),
    )
    db.add(row)
    await db.commit()
    return _policy_json(row)


def _policy_json(row: SafeLearnerPolicyTemplate) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "mode": row.mode,
        "browser": row.browser,
        "hardening": row.hardening,
        "allowed_process_paths": row.allowed_process_paths or [],
        "network_isolation_enabled": bool(row.network_isolation_enabled),
        "updated_at": _iso(row.updated_at),
    }


@router.get("/policies")
async def list_policies(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(SafeLearnerPolicyTemplate)
            .where(SafeLearnerPolicyTemplate.school_id == school_scope(current_user))
            .order_by(SafeLearnerPolicyTemplate.name)
        )
    ).scalars().all()
    return {"policies": [_policy_json(row) for row in rows]}


@router.patch("/policies/{policy_id}")
async def patch_policy(
    policy_id: str,
    body: PolicyPatch,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    row = await _policy_row(db, policy_id, school_scope(current_user))
    if body.name is not None:
        name = body.name.strip()
        clash = (
            await db.execute(
                select(SafeLearnerPolicyTemplate).where(
                    SafeLearnerPolicyTemplate.school_id == row.school_id,
                    func.lower(SafeLearnerPolicyTemplate.name) == name.lower(),
                    SafeLearnerPolicyTemplate.id != row.id,
                )
            )
        ).scalar_one_or_none()
        if clash is not None:
            raise HTTPException(status_code=409, detail="A policy with that name already exists")
        row.name = name
    if body.browser is not None:
        browser = _validate_browser_policy(body.browser)
        row.browser = browser
        row.mode = browser["mode"]
    if body.hardening is not None:
        row.hardening = _validate_hardening(body.hardening)
    if body.allowed_process_paths is not None:
        row.allowed_process_paths = [path[:260] for path in body.allowed_process_paths[:64]]
    if body.network_isolation_enabled is not None:
        row.network_isolation_enabled = bool(body.network_isolation_enabled)
    row.updated_at = _now()
    await db.commit()
    return _policy_json(row)


async def _policy_row(db: AsyncSession, policy_id, school: str) -> SafeLearnerPolicyTemplate:
    row = (
        await db.execute(
            select(SafeLearnerPolicyTemplate).where(
                SafeLearnerPolicyTemplate.id == _as_uuid(policy_id, "Policy"),
                SafeLearnerPolicyTemplate.school_id == school,
            )
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Policy not found")
    return row


@router.post("/policies/{policy_id}/assign")
async def assign_policy(
    policy_id: str,
    body: PolicyAssignIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    policy = await _policy_row(db, policy_id, school)
    if body.device_id is None and body.group_id is None:
        raise HTTPException(status_code=400, detail="Choose a device_id or a group_id")

    if body.device_id is not None:
        devices = [await _device_row(db, body.device_id, school)]
    else:
        group = await _group_row(db, body.group_id, school)
        devices = (
            await db.execute(
                select(EnrolledDevice)
                .join(SafeLearnerGroupMember, SafeLearnerGroupMember.device_id == EnrolledDevice.id)
                .where(
                    SafeLearnerGroupMember.group_id == group.id,
                    EnrolledDevice.is_active.is_(True),
                )
            )
        ).scalars().all()

    for device in devices:
        _bump_policy(
            device,
            browser=policy.browser,
            hardening=policy.hardening,
            allowedProcessPaths=policy.allowed_process_paths or [],
            networkIsolationEnabled=bool(policy.network_isolation_enabled),
        )
        await _queue_command(db, device, "SYNC_POLICY", _uid(current_user))
    await db.commit()
    return {"ok": True, "devices": len(devices), "policy": _policy_json(policy)}


# ------------------------------------------------------------------------ reports


@router.get("/reports/devices")
async def report_devices(
    fmt: str | None = Query(default=None, alias="format"),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    rows = (
        await db.execute(select(EnrolledDevice).where(EnrolledDevice.school_id == school))
    ).scalars().all()
    links = {
        row.device_id: row.student_id
        for row in (
            await db.execute(
                select(SafeLearnerAssignment).where(
                    SafeLearnerAssignment.school_id == school,
                    SafeLearnerAssignment.is_active.is_(True),
                )
            )
        ).scalars().all()
    }
    cutoff = _now() - timedelta(minutes=15)
    summary = []
    for device in rows:
        assignment = links.get(device.id)
        summary.append(
            {
                "device_id": str(device.id),
                "display_name": device.display_name,
                "state": device.state,
                "online": str(device.id) in _sockets,
                "protection_ok": bool(device.last_seen_at and device.last_seen_at >= cutoff),
                "policy_version": device.policy_version,
                "student_id": str(assignment) if assignment else "",
                "last_seen_at": _iso(device.last_seen_at) or "",
            }
        )
    if _wants_csv(fmt):
        return _csv_response(summary, "safe-learners-devices.csv")
    open_incidents = int(
        (
            await db.execute(
                select(func.count(SafeLearnerIncident.id)).where(
                    SafeLearnerIncident.school_id == school,
                    SafeLearnerIncident.status != "RESOLVED",
                )
            )
        ).scalar_one()
    )
    return {
        "totals": {
            "devices": len(rows),
            "active": sum(1 for device in rows if device.is_active),
            "online": sum(1 for device in rows if str(device.id) in _sockets),
            "locked": sum(1 for device in rows if device.state == "LOCKED"),
            "degraded": sum(1 for device in rows if not device.last_seen_at or device.last_seen_at < cutoff),
            "open_incidents": open_incidents,
        },
        "devices": summary,
    }


@router.get("/reports/students")
async def report_students(
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    fmt: str | None = Query(default=None, alias="format"),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    start = date_from or (_now() - timedelta(days=7))
    end = date_to or _now()
    students = (
        await db.execute(
            select(SafeLearnerStudent).where(SafeLearnerStudent.school_id == school)
        )
    ).scalars().all()
    sessions = (
        await db.execute(
            select(SafeLearnerMonitoringSession).where(
                SafeLearnerMonitoringSession.school_id == school,
                SafeLearnerMonitoringSession.started_at >= start,
                SafeLearnerMonitoringSession.started_at <= end,
            )
        )
    ).scalars().all()
    incidents = (
        await db.execute(
            select(SafeLearnerIncident).where(
                SafeLearnerIncident.school_id == school,
                SafeLearnerIncident.occurred_at >= start,
                SafeLearnerIncident.occurred_at <= end,
            )
        )
    ).scalars().all()

    rows = []
    for student in students:
        own_sessions = [row for row in sessions if row.student_id == student.id]
        minutes = 0
        for row in own_sessions:
            end_at = row.ended_at or end
            minutes += max(int((end_at - row.started_at).total_seconds() // 60), 0)
        rows.append(
            {
                "student_id": str(student.id),
                "student_code": student.student_code,
                "full_name": student.full_name,
                "class_name": student.class_name or "",
                "sessions": len(own_sessions),
                "study_minutes": minutes,
                "incidents": sum(1 for row in incidents if row.student_id == student.id),
            }
        )
    if _wants_csv(fmt):
        return _csv_response(rows, "safe-learners-students.csv")
    return {"from": _iso(start), "to": _iso(end), "students": rows}


@router.get("/reports/security")
async def report_security(
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    fmt: str | None = Query(default=None, alias="format"),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    start = date_from or (_now() - timedelta(days=30))
    end = date_to or _now()
    incidents = (
        await db.execute(
            select(SafeLearnerIncident).where(
                SafeLearnerIncident.school_id == school,
                SafeLearnerIncident.occurred_at >= start,
                SafeLearnerIncident.occurred_at <= end,
            )
        )
    ).scalars().all()

    by_severity = {key: 0 for key in sorted(_SEVERITIES)}
    by_category: dict[str, int] = {}
    by_status: dict[str, int] = {}
    by_kind: dict[str, int] = {}
    for row in incidents:
        by_severity[row.severity] = by_severity.get(row.severity, 0) + 1
        by_category[row.category] = by_category.get(row.category, 0) + 1
        by_status[row.status] = by_status.get(row.status, 0) + 1
        by_kind[row.kind] = by_kind.get(row.kind, 0) + 1

    summary = [
        {"kind": kind, "count": count}
        for kind, count in sorted(by_kind.items(), key=lambda item: item[1], reverse=True)
    ]
    if _wants_csv(fmt):
        return _csv_response(summary, "safe-learners-security.csv")
    return {
        "from": _iso(start),
        "to": _iso(end),
        "total": len(incidents),
        "by_severity": by_severity,
        "by_category": by_category,
        "by_status": by_status,
        "top_kinds": summary[:20],
    }


@router.get("/reports/recordings")
async def report_recordings(
    date_from: datetime | None = Query(default=None, alias="from"),
    date_to: datetime | None = Query(default=None, alias="to"),
    fmt: str | None = Query(default=None, alias="format"),
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = school_scope(current_user)
    start = date_from or (_now() - timedelta(days=30))
    end = date_to or _now()
    rows = (
        await db.execute(
            select(SafeLearnerRecording).where(
                SafeLearnerRecording.school_id == school,
                SafeLearnerRecording.deleted_at.is_(None),
                SafeLearnerRecording.started_at >= start,
                SafeLearnerRecording.started_at <= end,
            )
        )
    ).scalars().all()
    by_day: dict[str, dict] = {}
    for row in rows:
        day = row.started_at.strftime("%Y-%m-%d")
        bucket = by_day.setdefault(day, {"date": day, "recordings": 0, "seconds": 0, "bytes": 0})
        bucket["recordings"] += 1
        bucket["seconds"] += int(row.duration_seconds or 0)
        bucket["bytes"] += int(row.size_bytes or 0)
    daily = [by_day[key] for key in sorted(by_day)]
    if _wants_csv(fmt):
        return _csv_response(daily, "safe-learners-recordings.csv")
    return {
        "from": _iso(start),
        "to": _iso(end),
        "totals": {
            "recordings": len(rows),
            "ready": sum(1 for row in rows if row.status == "READY"),
            "seconds": sum(int(row.duration_seconds or 0) for row in rows),
            "bytes": sum(int(row.size_bytes or 0) for row in rows),
        },
        "daily": daily,
    }
