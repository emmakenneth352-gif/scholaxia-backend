"""Contract checks for the Safe Learners v3 management API.

    .venv/Scripts/python.exe safe-learners/tests/test_safe_learners_backend.py

Shape, classification and signing checks — no database is touched. The
endpoints themselves still need an end-to-end run against a school account.
"""
import os
import sys
import uuid
from datetime import datetime, timedelta

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from fastapi import HTTPException  # noqa: E402

from app.models.device import EnrolledDevice  # noqa: E402
from app.models.safe_learners import (  # noqa: E402
    SafeLearnerAssignment,
    SafeLearnerGroup,
    SafeLearnerIncident,
    SafeLearnerMonitoringSession,
    SafeLearnerRecording,
    SafeLearnerSchedule,
    SafeLearnerStudent,
)
from app.routers import safe_learners as sl  # noqa: E402

failures = []


def check(name: str, ok: bool) -> None:
    print(("PASS" if ok else "FAIL") + "  " + name)
    if not ok:
        failures.append(name)


# ------------------------------------------------------------------ routes

from app.main import app  # noqa: E402

paths = {getattr(route, "path", "") for route in app.routes}
required = [
    "/api/v1/commands/{command_id}",
    "/api/v1/device-groups",
    "/api/v1/device-groups/{group_id}",
    "/api/v1/device-groups/{group_id}/devices",
    "/api/v1/device-groups/{group_id}/members",
    "/api/v1/device-groups/{group_id}/members/{device_id}",
    "/api/v1/device-groups/{group_id}/commands",
    "/api/v1/students",
    "/api/v1/students/{student_id}",
    "/api/v1/students/{student_id}/assign-device",
    "/api/v1/schedules",
    "/api/v1/schedules/{schedule_id}",
    "/api/v1/schedules/{schedule_id}/apply",
    "/api/v1/security/incidents",
    "/api/v1/security/incidents/{incident_id}",
    "/api/v1/security/incidents/{incident_id}/notes",
    "/api/v1/devices/{device_id}/security/events",
    "/api/v1/monitoring/sessions",
    "/api/v1/monitoring/sessions/{session_id}",
    "/api/v1/monitoring/sessions/{session_id}/end",
    "/api/v1/monitoring/sessions/{session_id}/stream",
    "/api/v1/devices/{device_id}/monitoring/sessions",
    "/api/v1/recordings",
    "/api/v1/recordings/{recording_id}",
    "/api/v1/recordings/{recording_id}/content",
    "/api/v1/recordings/{recording_id}/authorize-playback",
    "/api/v1/policies",
    "/api/v1/policies/{policy_id}",
    "/api/v1/policies/{policy_id}/assign",
    "/api/v1/reports/devices",
    "/api/v1/reports/students",
    "/api/v1/reports/security",
    "/api/v1/reports/recordings",
]
for path in required:
    check(f"route mounted: {path}", path in paths)

check("device-token routes are not behind the admin PIN", sl.device_router.dependencies == [])
check("live stream routes are not behind the admin PIN", sl.stream_router.dependencies == [])
check(
    "admin routes keep the school-PIN write guard",
    any(getattr(dep.dependency, "__name__", "") == "require_write_pin" for dep in sl.router.dependencies),
)


# ------------------------------------------------------- event classification

check("guard death is critical", sl._severity_for("guard_stop") == "CRITICAL")
check("policy tampering is high", sl._severity_for("policy_change") == "HIGH")
check("a blocked site is medium", sl._severity_for("blocked_site") == "MEDIUM")
check("a sync warning is low", sl._severity_for("sync_failed") == "LOW")
check("unknown kinds are treated as medium", sl._severity_for("mystery_event") == "MEDIUM")
check("kind matching ignores case", sl._severity_for("GUARD_STOP") == "CRITICAL")

check("browser events are categorised", sl._category_for("unauthorized_navigation") == "browser")
check("policy events are categorised", sl._category_for("policy_integrity") == "policy")
check("clock tampering is a Windows event", sl._category_for("clock_tamper") == "windows")
check("credential misuse is an identity event", sl._category_for("credential_rejected") == "identity")
check("network loss is a network event", sl._category_for("network_unavailable") == "network")
check("USB is physical", sl._category_for("usb_mount") == "physical")
check("unknown kinds fall back to guard", sl._category_for("mystery_event") == "guard")


# ------------------------------------------------------------ schedule shape

schedule = SafeLearnerSchedule(
    school_id="school-1",
    title="Term 1",
    term="Term 1",
    mode="STUDY",
    lock_at=datetime(2026, 9, 21, 7, 0),
    unlock_at=datetime(2026, 12, 18, 15, 0),
)
entries = sl._schedule_entries([schedule])
check("a schedule becomes one policy entry", len(entries) == 1)
check(
    "the entry has exactly the guard's keys",
    set(entries[0].keys()) == {"term", "lockAt", "unlockAt"},
)
check("the entry keeps the term", entries[0]["term"] == "Term 1")
check("timestamps are ISO with Z", entries[0]["lockAt"].endswith("Z") and entries[0]["unlockAt"].endswith("Z"))

untitled = SafeLearnerSchedule(
    school_id="school-1",
    title="Holiday lock",
    mode="RESTRICTED",
    lock_at=datetime(2026, 12, 19, 8, 0),
    unlock_at=datetime(2026, 12, 20, 8, 0),
)
check("a missing term falls back to the title", sl._schedule_entries([untitled])[0]["term"] == "Holiday lock")


# ----------------------------------------------------- policy bump + schedules

device = EnrolledDevice(
    school_id="school-1",
    display_name="GLA-PORT-LAB01-PC001",
    hardware_uuid="abc-123",
    device_token_hash="0" * 64,
    state="LOCKED",
    policy_version=4,
    policy={"version": 4, "schedules": [], "browser": {}, "hardening": {}},
)
sl._bump_policy(device, schedules=entries)
check("bumping the policy raises its version", device.policy_version == 5)
check("the cached policy carries the schedule", device.policy["schedules"] == entries)
check("the policy is stamped with an issue time", bool(device.policy.get("issuedAtUtc")))


# --------------------------------------------------------- playback signing

recording_id = str(uuid.uuid4())
token, expires = sl._playback_token(recording_id, "playback", "user-7")

try:
    sl._verify_playback(recording_id, "playback", token)
    accepted = True
except HTTPException:
    accepted = False
check("a fresh playback token verifies", accepted)

try:
    sl._verify_playback(recording_id, "download", token)
    replay_as_download = True
except HTTPException:
    replay_as_download = False
check("a playback token cannot be reused as a download", not replay_as_download)

try:
    sl._verify_playback(str(uuid.uuid4()), "playback", token)
    cross_recording = True
except HTTPException:
    cross_recording = False
check("a token is bound to its own recording", not cross_recording)

try:
    sl._verify_playback(recording_id, "playback", token[:-1] + ("0" if token[-1] != "0" else "1"))
    tampered = True
except HTTPException:
    tampered = False
check("a tampered signature is refused", not tampered)

past = int((datetime.utcnow() - timedelta(minutes=1)).timestamp())
stale = f"{past}.user-7.{sl._playback_signature(recording_id, 'playback', 'user-7', past)}"
try:
    sl._verify_playback(recording_id, "playback", stale)
    stale_ok = True
except HTTPException:
    stale_ok = False
check("an expired link is refused", not stale_ok)

try:
    sl._verify_playback(recording_id, "playback", "nonsense")
    garbage_ok = True
except HTTPException:
    garbage_ok = False
check("a garbage token is refused", not garbage_ok)


# --------------------------------------------------------------- data model

check("incidents carry a severity", "severity" in SafeLearnerIncident.__table__.columns)
check("incidents carry a status", "status" in SafeLearnerIncident.__table__.columns)
check("incidents can link a recording", "recording_id" in SafeLearnerIncident.__table__.columns)
check("an incident is deduplicated per device event", "event_id" in SafeLearnerIncident.__table__.columns)
check("recordings record their storage key", "storage_key" in SafeLearnerRecording.__table__.columns)
check("recordings carry retention", "retention_until" in SafeLearnerRecording.__table__.columns)
check("recordings are soft-deleted", "deleted_at" in SafeLearnerRecording.__table__.columns)
check("groups are typed", "kind" in SafeLearnerGroup.__table__.columns)
check("assignments can be ended without deletion", "ended_at" in SafeLearnerAssignment.__table__.columns)
check("students have a permanent code", "student_code" in SafeLearnerStudent.__table__.columns)
check("sessions expose the lock countdown", "unlock_at" in SafeLearnerMonitoringSession.__table__.columns)
check("schedules keep a time zone", "timezone" in SafeLearnerSchedule.__table__.columns)
check("devices get a permanent asset code", "device_code" in EnrolledDevice.__table__.columns)

print()
if failures:
    print(f"{len(failures)} CHECK(S) FAILED")
    sys.exit(1)
print("ALL CHECKS PASSED")
