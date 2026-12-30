"""Safe Learners MVP tables (PostgreSQL schema ``safe_learners``).

Table names follow the MVP specification: users, otp_verifications, devices,
activation_codes, allowed_domains, monitoring_sessions, tamper_logs,
subscription_plans, payments, audit_logs. They live in their own schema so
they do not collide with the existing Scholaxia public tables.
"""
from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    event,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

SCHEMA = "safe_learners"


class SLUser(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index("ix_sl_users_email", "email", unique=True),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    full_name: Mapped[str] = mapped_column(String(160), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    # student | parent | school | admin
    role: Mapped[str] = mapped_column(String(20), nullable=False, default="student")
    consent_monitored: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SLOtpVerification(Base):
    __tablename__ = "otp_verifications"
    __table_args__ = (
        Index("ix_sl_otp_email", "email", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="CASCADE"), nullable=True
    )
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    code_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    purpose: Mapped[str] = mapped_column(String(32), nullable=False, default="email_verify")
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SLActivationCode(Base):
    __tablename__ = "activation_codes"
    __table_args__ = (
        Index("ix_sl_activation_codes_hash", "code_hash", unique=True),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    code_hint: Mapped[str] = mapped_column(String(4), nullable=False, default="")
    label: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    pre_approved: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    used_by_device_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SLDevice(Base):
    __tablename__ = "devices"
    __table_args__ = (
        UniqueConstraint("device_uid", name="uq_sl_device_uid"),
        Index("ix_sl_devices_user", "user_id"),
        Index("ix_sl_devices_status", "status"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    user_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.users.id", ondelete="SET NULL"), nullable=True
    )
    # Hardware fingerprint: Device ID + motherboard UUID + CPU UUID hash.
    device_uid: Mapped[str] = mapped_column(String(160), nullable=False)
    motherboard_uuid: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    cpu_uuid: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    hostname: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    windows_edition: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    os_version: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    chrome_version: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    chrome_installed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    # PENDING_ACTIVATION | AWAITING_ADMIN_APPROVAL | ACTIVE | DEACTIVATED
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="PENDING_ACTIVATION")
    is_activated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_monitored: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    policy_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    activation_code_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    trial_ends_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    subscription_expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    subscription_status: Mapped[str] = mapped_column(String(24), nullable=False, default="TRIAL")
    subscription_plan_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)

    pending_open_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    pending_open_url_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    pending_power_command: Mapped[str | None] = mapped_column(String(16), nullable=True)
    pending_power_command_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    # Background focus engine: admin-set study timer and last guard report.
    timer_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="none")
    timer_minutes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_timer_elapsed_seconds: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    last_timer_remaining_seconds: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    last_timer_phase: Mapped[str] = mapped_column(String(16), nullable=False, default="idle")

    hardware_info: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    local_unlock_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    activated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SLAllowedDomain(Base):
    __tablename__ = "allowed_domains"
    __table_args__ = (
        Index("ix_sl_allowed_domains_device", "device_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.devices.id", ondelete="CASCADE"), nullable=True
    )
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SLApprovedApp(Base):
    """Admin-approved desktop app allowed to run while a device is ACTIVE."""

    __tablename__ = "approved_apps"
    __table_args__ = (
        Index("ix_sl_approved_apps_device", "device_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.devices.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    executable_path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SLBlockedApp(Base):
    """Admin-managed app denylist entry for the background focus engine."""

    __tablename__ = "blocked_apps"
    __table_args__ = (
        Index("ix_sl_blocked_apps_device", "device_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.devices.id", ondelete="CASCADE"), nullable=True
    )
    name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    executable_path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SLBlockedDomain(Base):
    """Admin-managed domain denylist entry (Chrome URLBlocklist + hosts)."""

    __tablename__ = "blocked_domains"
    __table_args__ = (
        Index("ix_sl_blocked_domains_device", "device_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.devices.id", ondelete="CASCADE"), nullable=True
    )
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SLMonitoringSession(Base):
    __tablename__ = "monitoring_sessions"
    __table_args__ = (
        Index("ix_sl_monitoring_device", "device_id", "started_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.devices.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    stream_status: Mapped[str] = mapped_column(String(24), nullable=False, default="WAITING")
    started_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_frame_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    latest_frame_b64: Mapped[str | None] = mapped_column(Text, nullable=True)
    frames_received: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)


class SLRecordingFrame(Base):
    """One archived screen frame of a monitoring session (recording replay)."""

    __tablename__ = "recording_frames"
    __table_args__ = (
        Index("ix_sl_recording_session_time", "session_id", "captured_at"),
        Index("ix_sl_recording_device_time", "device_id", "captured_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    session_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(f"{SCHEMA}.monitoring_sessions.id", ondelete="CASCADE"),
        nullable=False,
    )
    device_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    source: Mapped[str] = mapped_column(String(40), nullable=False, default="primary_screen")
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    image_b64: Mapped[str] = mapped_column(Text, nullable=False)


class SLTamperLog(Base):
    __tablename__ = "tamper_logs"
    __table_args__ = (
        Index("ix_sl_tamper_device_time", "device_id", "occurred_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    device_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{SCHEMA}.devices.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=datetime.utcnow)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SLSubscriptionPlan(Base):
    __tablename__ = "subscription_plans"
    __table_args__ = ({"schema": SCHEMA},)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    duration_days: Mapped[int] = mapped_column(Integer, nullable=False, default=30)
    price_ngn: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0"))
    trial_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    grace_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class SLPayment(Base):
    __tablename__ = "payments"
    __table_args__ = (
        Index("ix_sl_payments_reference", "reference", unique=True),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    reference: Mapped[str] = mapped_column(String(80), nullable=False)
    user_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    device_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    plan_id: Mapped[uuid.UUID | None] = mapped_column(Uuid(as_uuid=True), nullable=True)
    provider: Mapped[str] = mapped_column(String(24), nullable=False, default="paystack")
    amount_ngn: Mapped[Decimal] = mapped_column(Numeric(12, 2), nullable=False, default=Decimal("0"))
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="NGN")
    # PENDING | SUCCESS | FAILED | ABANDONED
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    checkout_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    provider_reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    provider_payload: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class SLAuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_sl_audit_created", "created_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    actor_type: Mapped[str] = mapped_column(String(24), nullable=False, default="system")
    actor_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    action: Mapped[str] = mapped_column(String(80), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    target_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


# Append-only guard at the ORM layer. The SQL migration adds the database-level
# trigger and REVOKE UPDATE/DELETE for the application role.
def _forbid_audit_mutation(mapper, connection, target):  # noqa: ANN001
    raise RuntimeError("audit_logs is append-only")


event.listen(SLAuditLog, "before_update", _forbid_audit_mutation)
event.listen(SLAuditLog, "before_delete", _forbid_audit_mutation)
