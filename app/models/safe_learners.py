"""Safe Learners v3 management layer.

The Windows control plane lives in ``app.models.device`` (enrolment, policy,
commands, telemetry, audit). This module adds what the school-side platform
needs on top of it: device groups, student records and assignment history,
academic lock schedules, security incidents, monitoring sessions, recordings
and reusable policy templates.

``school_id`` is stored as text because that is how ``EnrolledDevice``
stores it (the school's id rendered as a string). Every query in
``app.routers.safe_learners`` scopes on it, so one school can never read or
change another school's rows.
"""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class SafeLearnerGroup(Base):
    """A laboratory, classroom, library, exam room or custom device group."""

    __tablename__ = "safe_learner_groups"
    __table_args__ = (
        Index("ix_safe_learner_groups_school", "school_id"),
        UniqueConstraint("school_id", "name", name="uq_safe_learner_group_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    # laboratory | classroom | library | exam_room | office | home | custom
    kind: Mapped[str] = mapped_column(String(24), nullable=False, default="custom")
    campus_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SafeLearnerGroupMember(Base):
    """Which enrolled devices belong to a group."""

    __tablename__ = "safe_learner_group_members"
    __table_args__ = (
        UniqueConstraint("group_id", "device_id", name="uq_safe_learner_group_member"),
        Index("ix_safe_learner_group_members_device", "device_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    group_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_groups.id", ondelete="CASCADE"), nullable=False
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_devices.id", ondelete="CASCADE"), nullable=False
    )
    added_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SafeLearnerStudent(Base):
    """A student the school assigns to a managed computer.

    This is the school's register, not a Scholaxia login: a student may have
    no Scholaxia account at all, but the computer they sit at still needs an
    owner and a permanent student code for the reports.
    """

    __tablename__ = "safe_learner_students"
    __table_args__ = (
        Index("ix_safe_learner_students_school", "school_id"),
        UniqueConstraint("school_id", "student_code", name="uq_safe_learner_student_code"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[str] = mapped_column(String(120), nullable=False)
    # STU-00001, permanent per school.
    student_code: Mapped[str] = mapped_column(String(40), nullable=False)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    admission_no: Mapped[str | None] = mapped_column(String(60), nullable=True)
    class_name: Mapped[str | None] = mapped_column(String(60), nullable=True)
    department: Mapped[str | None] = mapped_column(String(80), nullable=True)
    campus_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    classroom: Mapped[str | None] = mapped_column(String(80), nullable=True)
    guardian_contact: Mapped[str | None] = mapped_column(String(120), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SafeLearnerAssignment(Base):
    """Student ↔ device link. Rows are ended, never deleted, so history stays."""

    __tablename__ = "safe_learner_assignments"
    __table_args__ = (
        Index("ix_safe_learner_assignments_student", "student_id", "is_active"),
        Index("ix_safe_learner_assignments_device", "device_id", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[str] = mapped_column(String(120), nullable=False)
    student_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_students.id", ondelete="CASCADE"), nullable=False
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_devices.id", ondelete="CASCADE"), nullable=False
    )
    # classroom | laboratory | library | home | temporary
    context: Mapped[str] = mapped_column(String(24), nullable=False, default="classroom")
    assigned_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    assigned_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class SafeLearnerSchedule(Base):
    """An authorised academic lock window the guard caches and enforces offline."""

    __tablename__ = "safe_learner_schedules"
    __table_args__ = (Index("ix_safe_learner_schedules_school", "school_id", "is_active"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[str] = mapped_column(String(120), nullable=False)
    title: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    academic_year: Mapped[str | None] = mapped_column(String(20), nullable=True)
    term: Mapped[str | None] = mapped_column(String(60), nullable=True)
    # STUDY | EXAMINATION | RESTRICTED
    mode: Mapped[str] = mapped_column(String(20), nullable=False, default="STUDY")
    lock_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    unlock_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), nullable=False, default="Africa/Lagos")
    campus_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    group_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_groups.id", ondelete="SET NULL"), nullable=True
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SafeLearnerIncident(Base):
    """A security event worth an administrator's attention.

    Medium and above come from the guard's audit stream; anything the guard
    reports is kept raw in ``detail`` as well, so the record can be reviewed
    without trusting the classification.
    """

    __tablename__ = "safe_learner_incidents"
    __table_args__ = (
        Index("ix_safe_learner_incidents_school", "school_id", "occurred_at"),
        Index("ix_safe_learner_incidents_device", "device_id", "occurred_at"),
        Index("ix_safe_learner_incidents_status", "status"),
        UniqueConstraint("device_id", "event_id", name="uq_safe_learner_incident_event"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[str] = mapped_column(String(120), nullable=False)
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_devices.id", ondelete="CASCADE"), nullable=False
    )
    student_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_students.id", ondelete="SET NULL"), nullable=True
    )
    event_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    # browser | guard | policy | windows | network | identity | physical
    category: Mapped[str] = mapped_column(String(20), nullable=False, default="guard")
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    severity: Mapped[str] = mapped_column(String(10), nullable=False, default="MEDIUM")
    # OPEN | ACKNOWLEDGED | INVESTIGATING | RESOLVED
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="OPEN")
    enforcement_result: Mapped[str | None] = mapped_column(String(120), nullable=True)
    protection_state: Mapped[str | None] = mapped_column(String(40), nullable=True)
    assigned_to: Mapped[str | None] = mapped_column(String(120), nullable=True)
    resolution_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    recording_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    detail: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SafeLearnerIncidentNote(Base):
    __tablename__ = "safe_learner_incident_notes"
    __table_args__ = (Index("ix_safe_learner_incident_notes_incident", "incident_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    incident_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_incidents.id", ondelete="CASCADE"), nullable=False
    )
    author_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    author_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SafeLearnerMonitoringSession(Base):
    """One authorised screen-monitoring channel for one device.

    The session is only a channel record: the frames themselves are relayed
    and never stored here. A recording is a separate, explicit object.
    """

    __tablename__ = "safe_learner_monitoring_sessions"
    __table_args__ = (
        Index("ix_safe_learner_monitor_school", "school_id", "started_at"),
        Index("ix_safe_learner_monitor_device", "device_id", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[str] = mapped_column(String(120), nullable=False)
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_devices.id", ondelete="CASCADE"), nullable=False
    )
    student_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_students.id", ondelete="SET NULL"), nullable=True
    )
    # LIVE | PAUSED | ENDED | OFFLINE
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="LIVE")
    is_recording: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    current_url: Mapped[str | None] = mapped_column(String(600), nullable=True)
    current_activity: Mapped[str | None] = mapped_column(String(120), nullable=True)
    lock_reason: Mapped[str | None] = mapped_column(String(160), nullable=True)
    unlock_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    last_frame_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)


class SafeLearnerRecording(Base):
    """Metadata for one authorised screen recording.

    The file itself is never inside Postgres: ``storage_key`` names an object
    in the configured store (or a file under the app's uploads folder in a
    single-node deployment). Playback and download need a short-lived signed
    token, and both are written to ``SafeLearnerRecordingAccess``.
    """

    __tablename__ = "safe_learner_recordings"
    __table_args__ = (
        Index("ix_safe_learner_recordings_school", "school_id", "started_at"),
        Index("ix_safe_learner_recordings_student", "student_id", "started_at"),
        Index("ix_safe_learner_recordings_device", "device_id", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[str] = mapped_column(String(120), nullable=False)
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_devices.id", ondelete="CASCADE"), nullable=False
    )
    student_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_students.id", ondelete="SET NULL"), nullable=True
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("safe_learner_monitoring_sessions.id", ondelete="SET NULL"),
        nullable=True,
    )
    incident_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    storage_key: Mapped[str | None] = mapped_column(String(400), nullable=True)
    content_type: Mapped[str] = mapped_column(String(80), nullable=False, default="video/webm")
    # UPLOADING | READY | EXPIRED | FAILED
    status: Mapped[str] = mapped_column(String(12), nullable=False, default="UPLOADING")
    quality: Mapped[str] = mapped_column(String(12), nullable=False, default="720p")
    size_bytes: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    duration_seconds: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checksum: Mapped[str | None] = mapped_column(String(80), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    retention_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SafeLearnerRecordingAccess(Base):
    """Every playback or download authorisation, for the access report."""

    __tablename__ = "safe_learner_recording_access"
    __table_args__ = (Index("ix_safe_learner_recording_access_recording", "recording_id"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    recording_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_recordings.id", ondelete="CASCADE"), nullable=False
    )
    school_id: Mapped[str] = mapped_column(String(120), nullable=False)
    user_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    user_name: Mapped[str | None] = mapped_column(String(160), nullable=True)
    # playback | download
    action: Mapped[str] = mapped_column(String(12), nullable=False, default="playback")
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SafeLearnerPolicyTemplate(Base):
    """A named browser/hardening policy assigned to a device, group or campus."""

    __tablename__ = "safe_learner_policy_templates"
    __table_args__ = (
        Index("ix_safe_learner_policy_templates_school", "school_id"),
        UniqueConstraint("school_id", "name", name="uq_safe_learner_policy_name"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    mode: Mapped[str] = mapped_column(String(24), nullable=False, default="STRICT_ALLOWLIST")
    browser: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    hardening: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    allowed_process_paths: Mapped[list | None] = mapped_column(JSON, nullable=True)
    network_isolation_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
