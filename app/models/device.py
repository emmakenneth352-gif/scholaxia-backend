"""Safe Learners Windows endpoint control plane (device enrolment, policy, audit)."""
import uuid
from datetime import datetime

from sqlalchemy import (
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


class EnrolledDevice(Base):
    """One Windows machine enrolled by a school."""

    __tablename__ = "safe_learner_devices"
    __table_args__ = (
        Index("ix_safe_learner_devices_school", "school_id"),
        Index("ix_safe_learner_devices_token", "device_token_hash", unique=True),
        Index("ix_safe_learner_devices_hardware", "hardware_uuid"),
        Index("ix_safe_learner_devices_code", "device_code"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    school_id: Mapped[str] = mapped_column(String(120), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    # Permanent per-school asset number (SL-000001). Renaming the device never
    # changes it; reports and recordings are keyed on the device id behind it.
    device_code: Mapped[str | None] = mapped_column(String(20), nullable=True)
    hardware_uuid: Mapped[str] = mapped_column(String(120), nullable=False)
    tpm_ek_hash: Mapped[str | None] = mapped_column(String(160), nullable=True)
    os_version: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    edition: Mapped[str] = mapped_column(String(60), nullable=False, default="")

    # SHA-256 of the opaque device token. The raw token is shown once at enrolment.
    device_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    admin_pin_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    recovery_secret: Mapped[str | None] = mapped_column(String(80), nullable=True)

    state: Mapped[str] = mapped_column(String(20), nullable=False, default="LOCKED")
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    policy: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)

    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    battery_pct: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Reported by the guard from firmware/model/NIC signatures. Informational:
    # a virtual machine is still locked down, it is just worth knowing about.
    is_virtual_machine: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    unenrolled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DevicePairingCode(Base):
    """Six-digit, single-use, ten-minute enrolment code."""

    __tablename__ = "safe_learner_pairing_codes"
    __table_args__ = (Index("ix_safe_learner_pairing_code", "code", unique=True),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(6), nullable=False)
    school_id: Mapped[str] = mapped_column(String(120), nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    device_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class DeviceAuditEvent(Base):
    """Tamper / bypass / unlock records queued by the device while offline."""

    __tablename__ = "safe_learner_audit_events"
    __table_args__ = (
        UniqueConstraint("device_id", "event_id", name="uq_safe_learner_audit_event"),
        Index("ix_safe_learner_audit_device_time", "device_id", "occurred_at"),
        Index("ix_safe_learner_audit_kind", "kind"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_devices.id", ondelete="CASCADE"), nullable=False
    )
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class DeviceCommand(Base):
    """WebSocket push with delivery/ack evidence, so the portal never lies."""

    __tablename__ = "safe_learner_device_commands"
    __table_args__ = (Index("ix_safe_learner_command_device", "device_id", "created_at"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("safe_learner_devices.id", ondelete="CASCADE"), nullable=False
    )
    command: Mapped[str] = mapped_column(String(24), nullable=False)
    # Command-specific data (an unlock ticket for UNLOCK_NOW), frozen at issue time.
    payload: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    issued_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    applied_policy_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
