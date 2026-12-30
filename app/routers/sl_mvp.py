"""Safe Learners Ecosystem MVP API.

Mounted at ``/api``. It provides:

* Desktop auth: register, email OTP (Argon2id, 10 min, 5 attempts), login,
  refresh (HttpOnly cookie bound to the hardware Device ID), locked logout.
* Two-step activation: 6-digit activation code + admin approval (or a
  pre-approved code). Only an ACTIVE device gets a signed ACTIVE snapshot.
* Signed state snapshots, offline unlock tickets and subscription receipts
  (Ed25519, see ``app.core.sl_signing``).
* Dynamic plans + Paystack/Flutterwave checkout, verification and webhooks.
* Admin controls: fleet, activation codes, approve/deactivate, Chrome URL
  allowlist, force-open URL, monitoring, tamper feed, plans, transactions.
"""
from __future__ import annotations

import json
import logging
import re
import secrets
import uuid
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any, List, Optional
from urllib.parse import urlparse

import httpx
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.database import get_db
from app.core.sl_security import (
    create_access_token,
    create_refresh_token,
    decode_token,
    get_current_sl_admin,
    get_current_sl_user,
    hash_activation_code,
    hash_password,
    rate_limit,
    request_device_uid,
    verify_password,
)
from app.core.sl_signing import (
    PAYMENT_DOMAINS,
    STUDY_HOME_URL,
    key_id,
    public_key_b64,
    sign_document,
    sign_offline_unlock_ticket,
    sign_state_snapshot,
    sign_subscription_receipt,
)
from app.models.sl_mvp import (
    SLActivationCode,
    SLAllowedDomain,
    SLApprovedApp,
    SLAuditLog,
    SLBlockedApp,
    SLBlockedDomain,
    SLDevice,
    SLMonitoringSession,
    SLOtpVerification,
    SLPayment,
    SLRecordingFrame,
    SLSubscriptionPlan,
    SLTamperLog,
    SLUser,
)

logger = logging.getLogger("safe_learners.mvp")

router = APIRouter(tags=["Safe Learners MVP"])
REFRESH_COOKIE = "sl_refresh"
STATUSES = {"PENDING_ACTIVATION", "AWAITING_ADMIN_APPROVAL", "ACTIVE", "DEACTIVATED"}
DOMAIN_RE = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?)+$")


# ----------------------------------------------------------------- helpers

def _now() -> datetime:
    return datetime.utcnow()


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(tz=None).replace(tzinfo=None)
    return value.isoformat() + "Z"


def _parse_time(value: str | None) -> datetime:
    if not value:
        return _now()
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.replace(tzinfo=None)
    except ValueError:
        return _now()


def _client_ip(request: Request) -> str | None:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()[:64]
    return request.client.host if request.client else None


def _uuid(value: str | None, label: str = "Resource") -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except Exception:
        raise HTTPException(status_code=404, detail=f"{label} not found")


def _audit(
    db: AsyncSession,
    action: str,
    *,
    actor_type: str = "system",
    actor_id: str | None = None,
    target_type: str | None = None,
    target_id: str | None = None,
    detail: dict | None = None,
    ip: str | None = None,
) -> None:
    db.add(
        SLAuditLog(
            actor_type=actor_type,
            actor_id=str(actor_id) if actor_id else None,
            action=action,
            target_type=target_type,
            target_id=str(target_id) if target_id else None,
            ip_address=ip,
            detail=detail or {},
        )
    )


def _normalise_domain(value: str) -> str:
    raw = (value or "").strip().lower()
    if not raw:
        raise HTTPException(status_code=400, detail="Domain is required")
    if "://" in raw:
        parsed = urlparse(raw)
        raw = (parsed.hostname or "").lower()
    else:
        raw = raw.split("/")[0].split("?")[0].split("#")[0].split(":")[0].lower()
    if raw.startswith("www."):
        raw = raw[4:]
    if not raw or len(raw) > 253 or not DOMAIN_RE.match(raw):
        raise HTTPException(status_code=400, detail="Enter a valid domain such as khanacademy.org")
    return raw


def _user_json(user: SLUser) -> dict:
    return {
        "id": str(user.id),
        "full_name": user.full_name,
        "email": user.email,
        "role": user.role,
        "email_verified": bool(user.email_verified),
        "consent_monitored": bool(user.consent_monitored),
        "created_at": _iso(user.created_at),
    }


def _plan_json(plan: SLSubscriptionPlan) -> dict:
    return {
        "id": str(plan.id),
        "name": plan.name,
        "description": plan.description,
        "duration_days": int(plan.duration_days),
        "price_ngn": float(plan.price_ngn or 0),
        "price_display": f"₦{float(plan.price_ngn or 0):,.2f}",
        "trial_days": int(plan.trial_days),
        "grace_days": int(plan.grace_days),
        "is_active": bool(plan.is_active),
        "sort_order": int(plan.sort_order),
    }


async def _default_trial_days(db: AsyncSession) -> int:
    plan = (
        await db.execute(
            select(SLSubscriptionPlan)
            .where(SLSubscriptionPlan.is_active.is_(True))
            .order_by(SLSubscriptionPlan.sort_order.asc(), SLSubscriptionPlan.created_at.asc())
        )
    ).scalars().first()
    if plan is not None and int(plan.trial_days or 0) > 0:
        return int(plan.trial_days)
    return int(settings.SL_MVP_TRIAL_DAYS)


async def _active_plan(db: AsyncSession, plan_id: uuid.UUID | None) -> SLSubscriptionPlan | None:
    if plan_id is not None:
        plan = (
            await db.execute(select(SLSubscriptionPlan).where(SLSubscriptionPlan.id == plan_id))
        ).scalar_one_or_none()
        if plan is not None:
            return plan
    return (
        await db.execute(
            select(SLSubscriptionPlan)
            .where(SLSubscriptionPlan.is_active.is_(True))
            .order_by(SLSubscriptionPlan.sort_order.asc(), SLSubscriptionPlan.created_at.asc())
        )
    ).scalars().first()


async def _allowed_sites(db: AsyncSession, device: SLDevice) -> List[str]:
    rows = (
        await db.execute(
            select(SLAllowedDomain.domain).where(
                SLAllowedDomain.is_enabled.is_(True),
                (SLAllowedDomain.device_id == device.id) | (SLAllowedDomain.device_id.is_(None)),
            )
        )
    ).scalars().all()
    seen: list[str] = []
    for domain in sorted(set(rows or [])):
        if domain and domain not in seen:
            seen.append(domain)
    return seen


async def _blocked_apps(db: AsyncSession, device: SLDevice) -> List[str]:
    """Enabled admin-managed app denylist entries for this device (global + device)."""
    try:
        rows = (
            await db.execute(
                select(SLBlockedApp).where(
                    SLBlockedApp.is_enabled.is_(True),
                    (SLBlockedApp.device_id == device.id) | (SLBlockedApp.device_id.is_(None)),
                )
            )
        ).scalars().all()
    except Exception:
        return []
    seen: list[str] = []
    for row in rows or []:
        value = (row.executable_path or "").strip() or (row.name or "").strip()
        if value and value not in seen:
            seen.append(value)
    return seen


async def _blocked_domains(db: AsyncSession, device: SLDevice) -> List[str]:
    """Enabled admin-managed domain denylist entries for this device (global + device)."""
    try:
        rows = (
            await db.execute(
                select(SLBlockedDomain).where(
                    SLBlockedDomain.is_enabled.is_(True),
                    (SLBlockedDomain.device_id == device.id) | (SLBlockedDomain.device_id.is_(None)),
                )
            )
        ).scalars().all()
    except Exception:
        return []
    seen: list[str] = []
    for row in rows or []:
        domain = (row.domain or "").strip().lower()
        if domain and domain not in seen:
            seen.append(domain)
    return seen


async def _approved_apps(db: AsyncSession, device: SLDevice) -> List[str]:
    """Enabled admin-approved desktop apps for this device (global + device)."""
    try:
        rows = (
            await db.execute(
                select(SLApprovedApp.executable_path).where(
                    SLApprovedApp.is_enabled.is_(True),
                    (SLApprovedApp.device_id == device.id) | (SLApprovedApp.device_id.is_(None)),
                )
            )
        ).scalars().all()
    except Exception:
        # Older databases without the approved_apps table stay functional.
        return []
    seen: list[str] = []
    for path in sorted(set(rows or [])):
        if path and path not in seen:
            seen.append(path)
    return seen


_SL_NEVER_ALLOW_APP_NAMES = {
    "chrome.exe", "msedge.exe", "firefox.exe", "brave.exe", "opera.exe", "operagx.exe",
    "vivaldi.exe", "tor.exe", "chromium.exe", "yandex.exe", "yandexbrowser.exe",
    "baidu.exe", "safari.exe", "waterfox.exe", "librewolf.exe", "floorp.exe",
    "palemoon.exe", "seamonkey.exe", "maxthon.exe", "slimjet.exe", "avastbrowser.exe",
    "ccleanerbrowser.exe", "epic.exe", "ghostery.exe", "midori.exe", "arc.exe",
    "comet.exe", "duckduckgo.exe", "ecosia.exe", "microsoftedge.exe", "edge.exe",
    "tiktok.exe", "whatsapp.exe", "discord.exe", "telegram.exe", "signal.exe",
    "viber.exe", "line.exe", "wechat.exe", "qq.exe", "kakaotalk.exe", "snapchat.exe",
    "instagram.exe", "facebook.exe", "messenger.exe", "reddit.exe", "pinterest.exe",
    "threads.exe", "linkedin.exe", "tumblr.exe", "skype.exe", "teams.exe", "ms-teams.exe",
    "zoom.exe", "steam.exe", "steamwebhelper.exe", "epicgameslauncher.exe",
    "battlenet.exe", "riotclient.exe", "roblox.exe", "robloxplayerbeta.exe",
    "minecraft.exe", "spotify.exe", "netflix.exe", "primevideo.exe", "disneyplus.exe",
    "hulu.exe", "vlc.exe", "obs64.exe", "obs32.exe", "anydesk.exe", "teamviewer.exe",
    "wmplayer.exe", "mpv.exe", "mpc-hc.exe", "mpc-be.exe", "potplayermini.exe",
    "kmplayer.exe", "realplayer.exe", "quicktimeplayer.exe", "video.ui.exe",
    "microsoft.photos.exe", "photos.exe", "clipchamp.exe",
    "cmd.exe", "powershell.exe", "pwsh.exe", "taskmgr.exe", "regedit.exe", "explorer.exe",
}


def _normalise_app_path(value: str) -> str:
    path = (value or "").strip().strip('"')
    if not path or ".." in path or len(path) > 500:
        raise HTTPException(status_code=400, detail="Enter a valid approved app name or executable path")
    if not path.lower().endswith(".exe"):
        path += ".exe"
    if "\\" in path or "/" in path:
        if not re.match(r"^[A-Za-z]:\\[^<>:\"|?*\r\n]+$", path.replace("/", "\\")):
            raise HTTPException(status_code=400, detail="Use a full Windows path like C:\\Program Files\\App\\app.exe")
    elif not re.match(r"^[A-Za-z0-9 ._-]+\.exe$", path):
        raise HTTPException(status_code=400, detail="Enter an app name like notepad.exe or a full path")
    basename = path.replace("/", "\\").rsplit("\\", 1)[-1].lower()
    if basename in _SL_NEVER_ALLOW_APP_NAMES:
        raise HTTPException(
            status_code=400,
            detail="Browsers, social media apps and system tools cannot be approved. Use the managed Safe Learners browser or approve an educational app.",
        )
    return path


async def _subscription_info(db: AsyncSession, device: SLDevice) -> dict:
    now = _now()
    plan = await _active_plan(db, device.subscription_plan_id)
    expires = device.subscription_expires_at
    trial_ends = device.trial_ends_at
    grace_days = int(plan.grace_days) if plan is not None else 0
    grace_until = expires + timedelta(days=grace_days) if (expires and grace_days > 0) else None

    if expires and expires > now:
        sub_status = "ACTIVE_SUBSCRIPTION"
    elif trial_ends and trial_ends > now:
        sub_status = "TRIAL"
    else:
        sub_status = "EXPIRED"

    device.subscription_status = sub_status
    return {
        "status": sub_status,
        "expires_at": _iso(expires),
        "trial_ends_at": _iso(trial_ends),
        "grace_until": _iso(grace_until),
        "in_grace": bool(expires and expires <= now and grace_until and grace_until > now),
        "plan": _plan_json(plan) if plan is not None else None,
    }


def _device_json(device: SLDevice, user: SLUser | None = None, allowed_count: int | None = None) -> dict:
    data = {
        "id": str(device.id),
        "device_uid": device.device_uid,
        "hostname": device.hostname,
        "windows_edition": device.windows_edition,
        "os_version": device.os_version,
        "chrome_installed": bool(device.chrome_installed),
        "chrome_version": device.chrome_version,
        "status": device.status,
        "is_activated": bool(device.is_activated),
        "is_monitored": bool(device.is_monitored),
        "policy_version": int(device.policy_version or 0),
        "subscription_status": device.subscription_status,
        "subscription_expires_at": _iso(device.subscription_expires_at),
        "trial_ends_at": _iso(device.trial_ends_at),
        "pending_open_url": device.pending_open_url,
        "pending_open_url_id": device.pending_open_url_id,
        "pending_power_command": getattr(device, "pending_power_command", None),
        "pending_power_command_id": getattr(device, "pending_power_command_id", None),
        "timer_mode": getattr(device, "timer_mode", "none") or "none",
        "timer_minutes": int(getattr(device, "timer_minutes", 0) or 0),
        "last_timer_elapsed_seconds": int(getattr(device, "last_timer_elapsed_seconds", 0) or 0),
        "last_timer_remaining_seconds": int(getattr(device, "last_timer_remaining_seconds", 0) or 0),
        "last_timer_phase": getattr(device, "last_timer_phase", "idle") or "idle",
        "last_seen_at": _iso(device.last_seen_at),
        "last_ip": device.last_ip,
        "local_unlock_at": _iso(device.local_unlock_at),
        "activated_at": _iso(device.activated_at),
        "deactivated_at": _iso(device.deactivated_at),
        "created_at": _iso(device.created_at),
        "hardware": device.hardware_info or {},
        "motherboard_uuid": device.motherboard_uuid,
        "cpu_uuid": device.cpu_uuid,
        "user_id": str(device.user_id) if device.user_id else None,
        "online": bool(device.last_seen_at and (_now() - device.last_seen_at).total_seconds() < 90),
    }
    if user is not None:
        data["user"] = {
            "id": str(user.id),
            "full_name": user.full_name,
            "email": user.email,
            "role": user.role,
        }
    if allowed_count is not None:
        data["allowed_sites_count"] = allowed_count
    return data


async def _snapshot_envelope(db: AsyncSession, device: SLDevice) -> dict:
    sites = await _allowed_sites(db, device)
    subscription = await _subscription_info(db, device)
    apps = await _approved_apps(db, device)
    blocked_apps = await _blocked_apps(db, device)
    blocked_domains = await _blocked_domains(db, device)
    return sign_state_snapshot(
        device, sites, subscription, apps, blocked_apps, blocked_domains
    )


async def _device_response(db: AsyncSession, device: SLDevice) -> dict:
    return {
        "device": _device_json(device),
        "snapshot": await _snapshot_envelope(db, device),
        "study_home_url": STUDY_HOME_URL,
        "payment_domains": list(PAYMENT_DOMAINS),
        "preview_mode": bool(settings.SL_MVP_SAFE_PREVIEW),
    }


async def _get_user_device(db: AsyncSession, user: SLUser, device_uid: str) -> SLDevice:
    if not device_uid:
        raise HTTPException(status_code=400, detail="X-Device-ID header is required")
    device = (
        await db.execute(select(SLDevice).where(SLDevice.device_uid == device_uid))
    ).scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device is not activated yet")
    if device.user_id != user.id:
        raise HTTPException(status_code=403, detail="This computer is bound to another account")
    return device


async def _bump_policy(device: SLDevice) -> None:
    device.policy_version = int(device.policy_version or 0) + 1
    device.updated_at = _now()


async def _append_tamper(db: AsyncSession, device: SLDevice, kind: str, detail: str | None) -> None:
    db.add(
        SLTamperLog(
            device_id=device.id,
            kind=(kind or "unknown")[:64],
            detail=(detail or "")[:2000] or None,
            occurred_at=_now(),
        )
    )


async def _send_otp_email(email: str, full_name: str, code: str) -> None:
    """Best-effort email delivery through the existing OTP email providers."""
    try:
        from app.services.otp_service import send_transactional_email

        subject = "Your Safe Learners verification code"
        text = (
            f"Hello {full_name or 'there'},\n\n"
            f"Your Safe Learners verification code is {code}. "
            f"It expires in {settings.SL_OTP_EXPIRE_MINUTES} minutes.\n\n"
            "If you did not create a Safe Learners account, ignore this email."
        )
        html = (
            f"<p>Hello {full_name or 'there'},</p>"
            f"<p>Your Safe Learners verification code is <b style=\"font-size:22px\">{code}</b>.</p>"
            f"<p>It expires in {settings.SL_OTP_EXPIRE_MINUTES} minutes.</p>"
            "<p>If you did not create a Safe Learners account, ignore this email.</p>"
        )
        await send_transactional_email(email, full_name or "Safe Learners user", subject, html, text)
    except Exception as exc:  # email outage must not break signup in dev
        logger.warning("Safe Learners OTP email was not sent: %s", exc)


# ------------------------------------------------------------------ models

class RegisterRequest(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=8, max_length=128)
    role: str = Field(default="student", pattern="^(student|parent|school|admin)$")
    consent_monitored: bool


class OtpVerifyRequest(BaseModel):
    email: str
    otp: str = Field(min_length=4, max_length=8)


class EmailRequest(BaseModel):
    email: str


class LoginRequest(BaseModel):
    email: str
    password: str


class RefreshRequest(BaseModel):
    refresh_token: str | None = None


class HardwareInfo(BaseModel):
    device_uid: str | None = None
    motherboard_uuid: str = ""
    cpu_uuid: str = ""
    hostname: str = ""
    windows_edition: str = ""
    os_version: str = ""
    chrome_version: str = ""
    chrome_installed: bool = False


class ActivateRequest(BaseModel):
    activation_code: str = Field(min_length=6, max_length=6)
    hardware: HardwareInfo = Field(default_factory=HardwareInfo)
    device_uid: str | None = None


class HeartbeatRequest(BaseModel):
    device_uid: str | None = None
    hostname: str | None = None
    windows_edition: str | None = None
    os_version: str | None = None
    chrome_version: str | None = None
    chrome_installed: bool | None = None
    hardware: dict | None = None
    last_open_url_id: str | None = None
    last_power_command_id: str | None = None
    local_unlock_at: str | None = None
    tamper_events: list[dict] = Field(default_factory=list)
    # Guard-owned study timer report (monotonic, survives reboot).
    timer_mode: str | None = None
    timer_elapsed_seconds: int | None = None
    timer_remaining_seconds: int | None = None
    timer_phase: str | None = None


class TamperEvent(BaseModel):
    kind: str = "unknown"
    detail: str | None = None
    occurred_at: str | None = None


class TamperBatchRequest(BaseModel):
    events: List[TamperEvent] = Field(default_factory=list)


class FrameRequest(BaseModel):
    image_base64: str = Field(min_length=16)
    captured_at: str | None = None
    # primary_screen = primary desktop (includes the managed Chrome/browser view)
    source: str = Field(default="primary_screen", max_length=40)


class PaymentInitRequest(BaseModel):
    plan_id: str
    provider: str = Field(default="paystack", pattern="^(paystack|flutterwave|Paystack|Flutterwave)$")
    device_uid: str | None = None


class ActivationCodeRequest(BaseModel):
    label: str = Field(default="", max_length=160)
    expires_minutes: int = Field(default=60, ge=5, le=10080)
    pre_approved: bool = False


class ApproveRequest(BaseModel):
    note: str = ""


class OfflineTicketRequest(BaseModel):
    expires_minutes: int = Field(default=30, ge=1, le=1440)


class MonitorRequest(BaseModel):
    active: bool


class OpenUrlRequest(BaseModel):
    url: str


class PowerCommandRequest(BaseModel):
    command: str = Field(min_length=3, max_length=16)


class DomainRequest(BaseModel):
    domain: str
    device_id: str | None = None
    is_enabled: bool = True


class DomainUpdate(BaseModel):
    is_enabled: bool | None = None
    domain: str | None = None


class ApprovedAppRequest(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    executable_path: str = Field(min_length=1, max_length=500)
    device_id: str | None = None
    is_enabled: bool = True


class ApprovedAppUpdate(BaseModel):
    name: str | None = None
    executable_path: str | None = None
    is_enabled: bool | None = None


class TimerRequest(BaseModel):
    mode: str = Field(default="none", pattern="^(none|countdown|elapsed)$")
    minutes: int = Field(default=0, ge=0, le=1440)


class BlockedAppRequest(BaseModel):
    name: str = Field(default="", max_length=160)
    executable_path: str = Field(min_length=1, max_length=500)
    device_id: str | None = None
    is_enabled: bool = True


class BlockedAppUpdate(BaseModel):
    name: str | None = None
    executable_path: str | None = None
    is_enabled: bool | None = None


class BlockedDomainRequest(BaseModel):
    domain: str
    device_id: str | None = None
    is_enabled: bool = True


class BlockedDomainUpdate(BaseModel):
    is_enabled: bool | None = None
    domain: str | None = None


class PlanRequest(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    description: str = Field(default="", max_length=400)
    duration_days: int = Field(ge=1, le=3650)
    price_ngn: float = Field(ge=0)
    trial_days: int = Field(default=0, ge=0, le=365)
    grace_days: int = Field(default=0, ge=0, le=90)
    is_active: bool = True
    sort_order: int = 0


class PlanUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    duration_days: int | None = Field(default=None, ge=1, le=3650)
    price_ngn: float | None = Field(default=None, ge=0)
    trial_days: int | None = Field(default=None, ge=0, le=365)
    grace_days: int | None = Field(default=None, ge=0, le=90)
    is_active: bool | None = None
    sort_order: int | None = None


class GrantRequest(BaseModel):
    plan_id: str | None = None
    days: int | None = Field(default=None, ge=1, le=3650)
    note: str = ""


# -------------------------------------------------------------------- keys

@router.get("/sl/keys")
async def sl_public_keys():
    return {"algorithm": "Ed25519", "kid": key_id(), "public_key_b64": public_key_b64()}


@router.get("/sl/preview/study-home", response_class=HTMLResponse)
async def sl_preview_study_home(
    device_id: str | None = None,
    db: AsyncSession = Depends(get_db),
):
    """Serve study-home.html with live preview data (SAFE PREVIEW MODE only).

    This route returns 404 unless SL_MVP_SAFE_PREVIEW is enabled. It never
    exposes secrets; it only renders the allowlist, monitoring flag and a few
    example blocked-site cards for the local UI preview.
    """
    if not settings.SL_MVP_SAFE_PREVIEW:
        raise HTTPException(status_code=404, detail="Preview mode is not enabled")
    page = Path(__file__).resolve().parents[2] / "safe-learners" / "ui" / "study-home.html"
    if not page.is_file():
        raise HTTPException(status_code=404, detail="study-home.html not found")
    device: SLDevice | None = None
    if device_id:
        try:
            device = await db.get(SLDevice, uuid.UUID(device_id))
        except ValueError:
            device = None
    if device is None:
        device = (
            await db.execute(
                select(SLDevice).order_by(SLDevice.last_seen_at.desc().nullslast(), SLDevice.created_at.desc()).limit(1)
            )
        ).scalars().first()
    allowed: list[str] = []
    subscription = None
    if device is not None:
        allowed = await _allowed_sites(db, device)
        subscription = await _subscription_info(db, device)
    preview = {
        "mode": "safe_preview",
        "preview_mode": True,
        "os_lockdown": False,
        "device_id": str(device.id) if device else None,
        "hostname": device.hostname if device else "Preview PC",
        "device_status": device.status if device else "PENDING_ACTIVATION",
        "is_monitored": bool(device.is_monitored) if device else False,
        "allowed_sites": allowed,
        "policy_version": int(device.policy_version or 0) if device else 0,
        "subscription": subscription,
        "blocked_examples": [
            {"domain": "tiktok.com", "category": "Social media & short videos"},
            {"domain": "discord.com", "category": "Chat & gaming communities"},
            {"domain": "roblox.com", "category": "Games"},
            {"domain": "netflix.com", "category": "Entertainment streaming"},
        ],
        "generated_at": _iso(_now()),
    }
    inline = json.dumps(preview, ensure_ascii=False).replace("</", "<\\/")
    html = page.read_text(encoding="utf-8").replace(
        "</head>", f"  <script>window.SL_PREVIEW = {inline};</script>\n</head>", 1
    )
    return HTMLResponse(html)


# -------------------------------------------------------------------- auth

def _valid_email(value: str) -> bool:
    return bool(re.match(r"^[^@\s]{1,64}@[^@\s]+\.[A-Za-z]{2,}$", (value or "").strip()))


async def _issue_otp(db: AsyncSession, user: SLUser) -> str:
    # Invalidate any older unconsumed OTPs for this email.
    old = (
        await db.execute(
            select(SLOtpVerification).where(
                SLOtpVerification.email == user.email.lower(),
                SLOtpVerification.consumed_at.is_(None),
            )
        )
    ).scalars().all()
    for row in old:
        row.consumed_at = _now()

    code = f"{secrets.randbelow(1_000_000):06d}"
    db.add(
        SLOtpVerification(
            user_id=user.id,
            email=user.email.lower(),
            code_hash=hash_password(code),
            purpose="email_verify",
            expires_at=_now() + timedelta(minutes=int(settings.SL_OTP_EXPIRE_MINUTES)),
            attempts=0,
            max_attempts=int(settings.SL_OTP_MAX_ATTEMPTS),
        )
    )
    await _send_otp_email(user.email, user.full_name, code)
    return code


@router.post("/sl/auth/register", status_code=201)
async def sl_register(
    body: RegisterRequest,
    request: Request,
    x_admin_setup_key: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
):
    email = body.email.strip().lower()
    if not _valid_email(email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")
    if not body.consent_monitored:
        raise HTTPException(
            status_code=400,
            detail="Consent to monitored study sessions is required to create an account",
        )
    if body.role == "admin":
        expected = str(settings.SL_ADMIN_SETUP_KEY or "")
        if not expected or not x_admin_setup_key or not secrets.compare_digest(expected, x_admin_setup_key):
            raise HTTPException(status_code=403, detail="Invalid admin setup key")
    await rate_limit("register", _client_ip(request) or email, 20, 3600)

    existing = (await db.execute(select(SLUser).where(SLUser.email == email))).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="An account with this email already exists")

    user = SLUser(
        full_name=body.full_name.strip(),
        email=email,
        password_hash=hash_password(body.password),
        role=body.role,
        consent_monitored=True,
        email_verified=False,
    )
    db.add(user)
    await db.flush()
    code = await _issue_otp(db, user)
    _audit(
        db,
        "user.register",
        actor_type="user",
        actor_id=str(user.id),
        target_type="user",
        target_id=str(user.id),
        detail={"role": body.role},
        ip=_client_ip(request),
    )
    await db.commit()
    payload = {
        "message": "Verification code sent to your email",
        "email": email,
        "expires_in": int(settings.SL_OTP_EXPIRE_MINUTES) * 60,
        "max_attempts": int(settings.SL_OTP_MAX_ATTEMPTS),
    }
    if settings.DEBUG or settings.SL_MVP_EXPOSE_OTP:
        payload["dev_otp"] = code
    return payload


@router.post("/sl/auth/verify-otp")
async def sl_verify_otp(body: OtpVerifyRequest, request: Request, db: AsyncSession = Depends(get_db)):
    email = body.email.strip().lower()
    await rate_limit("verify-otp", _client_ip(request) or email, 20, 900)
    row = (
        await db.execute(
            select(SLOtpVerification)
            .where(
                SLOtpVerification.email == email,
                SLOtpVerification.purpose == "email_verify",
                SLOtpVerification.consumed_at.is_(None),
            )
            .order_by(SLOtpVerification.created_at.desc())
        )
    ).scalars().first()
    if row is None:
        raise HTTPException(status_code=400, detail="No active verification code. Request a new one.")
    if row.expires_at <= _now():
        raise HTTPException(status_code=400, detail="Verification code expired. Request a new one.")
    if int(row.attempts or 0) >= int(row.max_attempts or settings.SL_OTP_MAX_ATTEMPTS):
        raise HTTPException(status_code=429, detail="Too many attempts. Request a new code.")
    if not verify_password(body.otp.strip(), row.code_hash):
        row.attempts = int(row.attempts or 0) + 1
        await db.commit()
        raise HTTPException(status_code=400, detail="Invalid verification code")

    row.consumed_at = _now()
    user = (await db.execute(select(SLUser).where(SLUser.email == email))).scalar_one_or_none()
    if user is not None:
        user.email_verified = True
        _audit(
            db,
            "user.email_verified",
            actor_type="user",
            actor_id=str(user.id),
            target_type="user",
            target_id=str(user.id),
            ip=_client_ip(request),
        )
    await db.commit()
    return {"verified": True, "email": email, "message": "Email verified. You can now sign in."}


@router.post("/sl/auth/resend-otp")
async def sl_resend_otp(body: EmailRequest, request: Request, db: AsyncSession = Depends(get_db)):
    email = body.email.strip().lower()
    await rate_limit("resend-otp", _client_ip(request) or email, 5, 600)
    user = (await db.execute(select(SLUser).where(SLUser.email == email))).scalar_one_or_none()
    if user is None:
        # Do not leak whether the account exists.
        return {"message": "If the account exists, a new code was sent."}
    if user.email_verified:
        return {"message": "Email is already verified."}
    code = await _issue_otp(db, user)
    await db.commit()
    payload = {"message": "If the account exists, a new code was sent."}
    if settings.DEBUG or settings.SL_MVP_EXPOSE_OTP:
        payload["dev_otp"] = code
    return payload


def _set_refresh_cookie(response: Response, request: Request, token: str) -> None:
    response.set_cookie(
        key=REFRESH_COOKIE,
        value=token,
        max_age=int(settings.SL_MVP_REFRESH_DAYS) * 86400,
        httponly=True,
        secure=request.url.scheme == "https",
        samesite="lax",
        path="/api",
    )


@router.post("/sl/auth/login")
async def sl_login(
    body: LoginRequest,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    email = body.email.strip().lower()
    await rate_limit("login", f"{_client_ip(request)}:{email}", 20, 300)
    user = (await db.execute(select(SLUser).where(SLUser.email == email))).scalar_one_or_none()
    if user is None or not user.is_active or not verify_password(body.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Incorrect email or password")
    if not user.email_verified:
        raise HTTPException(status_code=403, detail="Verify your email with the OTP before signing in")

    device_uid = request_device_uid(request)
    access = create_access_token(str(user.id), user.role, device_uid)
    refresh = create_refresh_token(str(user.id), device_uid)
    _set_refresh_cookie(response, request, refresh)
    _audit(
        db,
        "user.login",
        actor_type="user",
        actor_id=str(user.id),
        target_type="user",
        target_id=str(user.id),
        detail={"device_uid": device_uid},
        ip=_client_ip(request),
    )
    await db.commit()
    return {
        "access_token": access,
        "token_type": "bearer",
        "expires_in": int(settings.SL_MVP_ACCESS_TOKEN_MINUTES) * 60,
        "refresh_token": refresh,
        "user": _user_json(user),
    }


@router.post("/sl/auth/refresh")
async def sl_refresh(
    request: Request,
    response: Response,
    body: RefreshRequest | None = None,
    db: AsyncSession = Depends(get_db),
):
    token = (body.refresh_token if body else None) or request.cookies.get(REFRESH_COOKIE) or ""
    claims = decode_token(token)
    if not claims or claims.get("type") != "refresh":
        raise HTTPException(status_code=401, detail="Invalid refresh token")
    token_did = str(claims.get("did") or "")
    header_did = request_device_uid(request)
    if token_did and header_did != token_did:
        raise HTTPException(status_code=401, detail="Refresh token is bound to another device")
    try:
        user_id = uuid.UUID(str(claims.get("sub")))
    except Exception:
        raise HTTPException(status_code=401, detail="Invalid refresh token")
    user = (await db.execute(select(SLUser).where(SLUser.id == user_id))).scalar_one_or_none()
    if user is None or not user.is_active or not user.email_verified:
        raise HTTPException(status_code=401, detail="Account is not available")

    access = create_access_token(str(user.id), user.role, token_did or header_did)
    new_refresh = create_refresh_token(str(user.id), token_did or header_did)
    _set_refresh_cookie(response, request, new_refresh)
    return {
        "access_token": access,
        "token_type": "bearer",
        "expires_in": int(settings.SL_MVP_ACCESS_TOKEN_MINUTES) * 60,
        "refresh_token": new_refresh,
        "user": _user_json(user),
    }


@router.post("/sl/auth/logout")
async def sl_logout(
    request: Request,
    response: Response,
    user: SLUser = Depends(get_current_sl_user),
    db: AsyncSession = Depends(get_db),
):
    active = (
        await db.execute(
            select(SLDevice).where(SLDevice.user_id == user.id, SLDevice.status == "ACTIVE")
        )
    ).scalars().first()
    if active is not None:
        _audit(
            db,
            "user.logout_blocked",
            actor_type="user",
            actor_id=str(user.id),
            target_type="device",
            target_id=str(active.id),
            detail={"reason": "device ACTIVE lock state"},
            ip=_client_ip(request),
        )
        await db.commit()
        raise HTTPException(
            status_code=409,
            detail="Sign out is locked while this computer is ACTIVE. Ask an admin to deactivate it or use the Offline Unlock.",
        )
    response.delete_cookie(REFRESH_COOKIE, path="/api")
    _audit(
        db,
        "user.logout",
        actor_type="user",
        actor_id=str(user.id),
        target_type="user",
        target_id=str(user.id),
        ip=_client_ip(request),
    )
    await db.commit()
    return {"ok": True, "message": "Signed out"}


# --------------------------------------------------------- device lifecycle

@router.post("/sl/device/activate")
async def sl_activate_device(
    body: ActivateRequest,
    request: Request,
    user: SLUser = Depends(get_current_sl_user),
    db: AsyncSession = Depends(get_db),
):
    await rate_limit("activate", str(user.id), 10, 600)
    device_uid = (body.hardware.device_uid or body.device_uid or request_device_uid(request)).strip()
    if len(device_uid) < 8:
        raise HTTPException(status_code=400, detail="A valid hardware Device ID is required")

    existing = (
        await db.execute(select(SLDevice).where(SLDevice.device_uid == device_uid))
    ).scalar_one_or_none()
    if existing is not None and existing.user_id not in (None, user.id):
        raise HTTPException(status_code=409, detail="This computer is already bound to another account")

    code_digits = "".join(ch for ch in body.activation_code if ch.isdigit())
    if len(code_digits) != 6:
        raise HTTPException(status_code=400, detail="Activation code must be 6 digits")
    code_hash = hash_activation_code(code_digits)
    code_row = (
        await db.execute(select(SLActivationCode).where(SLActivationCode.code_hash == code_hash))
    ).scalar_one_or_none()
    if code_row is None or code_row.revoked_at is not None:
        raise HTTPException(status_code=400, detail="Invalid activation code")
    if code_row.expires_at <= _now():
        raise HTTPException(status_code=400, detail="This activation code has expired")
    if code_row.used_at is not None and (existing is None or code_row.used_by_device_id != existing.id):
        raise HTTPException(status_code=400, detail="This activation code has already been used")

    if existing is not None and existing.status == "ACTIVE" and existing.user_id == user.id:
        await db.commit()
        return await _device_response(db, existing)

    hw = body.hardware
    device = existing
    if device is None:
        device = SLDevice(user_id=user.id, device_uid=device_uid, status="PENDING_ACTIVATION")
        db.add(device)
        await db.flush()
    device.user_id = user.id
    device.motherboard_uuid = (hw.motherboard_uuid or device.motherboard_uuid or "")[:120]
    device.cpu_uuid = (hw.cpu_uuid or device.cpu_uuid or "")[:120]
    device.hostname = (hw.hostname or device.hostname or "")[:120]
    device.windows_edition = (hw.windows_edition or device.windows_edition or "")[:80]
    device.os_version = (hw.os_version or device.os_version or "")[:160]
    device.chrome_version = (hw.chrome_version or device.chrome_version or "")[:80]
    device.chrome_installed = bool(hw.chrome_installed)
    device.hardware_info = {
        "device_uid": device_uid,
        "motherboard_uuid": device.motherboard_uuid,
        "cpu_uuid": device.cpu_uuid,
        "hostname": device.hostname,
        "windows_edition": device.windows_edition,
        "os_version": device.os_version,
    }
    device.activation_code_id = code_row.id
    device.updated_at = _now()
    if code_row.used_at is None:
        code_row.used_at = _now()
        code_row.used_by_device_id = device.id

    if code_row.pre_approved:
        device.status = "ACTIVE"
        device.is_activated = True
        device.activated_at = device.activated_at or _now()
        device.deactivated_at = None
        if device.trial_ends_at is None:
            device.trial_ends_at = _now() + timedelta(days=await _default_trial_days(db))
        await _bump_policy(device)
        action = "device.activated_preapproved"
    else:
        device.status = "AWAITING_ADMIN_APPROVAL"
        device.is_activated = False
        # Preserve existing activation approvals (DEACTIVATED device re-submitting).
        if existing is None or existing.status != "AWAITING_ADMIN_APPROVAL":
            await _bump_policy(device)
        action = "device.awaiting_admin_approval"

    _audit(
        db,
        action,
        actor_type="user",
        actor_id=str(user.id),
        target_type="device",
        target_id=str(device.id),
        detail={"device_uid": device_uid, "code_id": str(code_row.id)},
        ip=_client_ip(request),
    )
    await db.commit()
    return await _device_response(db, device)


@router.get("/sl/device/status")
async def sl_device_status(
    request: Request,
    user: SLUser = Depends(get_current_sl_user),
    db: AsyncSession = Depends(get_db),
):
    device = await _get_user_device(db, user, request_device_uid(request))
    await _subscription_info(db, device)
    await db.commit()
    return await _device_response(db, device)


@router.post("/sl/device/heartbeat")
async def sl_device_heartbeat(
    body: HeartbeatRequest,
    request: Request,
    user: SLUser = Depends(get_current_sl_user),
    db: AsyncSession = Depends(get_db),
):
    device = await _get_user_device(db, user, request_device_uid(request, body.device_uid or ""))
    now = _now()
    device.last_seen_at = now
    device.last_ip = _client_ip(request)
    if body.hostname:
        device.hostname = body.hostname[:120]
    if body.windows_edition:
        device.windows_edition = body.windows_edition[:80]
    if body.os_version:
        device.os_version = body.os_version[:160]
    if body.chrome_version:
        device.chrome_version = body.chrome_version[:80]
    if body.chrome_installed is not None:
        device.chrome_installed = bool(body.chrome_installed)
    if body.hardware:
        merged = dict(device.hardware_info or {})
        merged.update({str(k)[:40]: str(v)[:200] for k, v in body.hardware.items()})
        device.hardware_info = merged
    if body.last_open_url_id and body.last_open_url_id == device.pending_open_url_id:
        device.pending_open_url = None
        device.pending_open_url_id = None
    if body.last_power_command_id and body.last_power_command_id == device.pending_power_command_id:
        device.pending_power_command = None
        device.pending_power_command_id = None

    if body.local_unlock_at and device.status == "ACTIVE":
        # Offline unlock performed locally: revoke ACTIVE server-side so the
        # next snapshot stays DEACTIVATED until an admin approves again.
        device.status = "DEACTIVATED"
        device.is_activated = False
        device.is_monitored = False
        device.local_unlock_at = _parse_time(body.local_unlock_at)
        device.deactivated_at = now
        await _bump_policy(device)
        sessions = (
            await db.execute(
                select(SLMonitoringSession).where(
                    SLMonitoringSession.device_id == device.id,
                    SLMonitoringSession.is_active.is_(True),
                )
            )
        ).scalars().all()
        for session in sessions:
            session.is_active = False
            session.ended_at = now
        _audit(
            db,
            "device.offline_unlock_reported",
            actor_type="device",
            actor_id=str(device.id),
            target_type="device",
            target_id=str(device.id),
            ip=_client_ip(request),
        )

    # Guard-reported study timer progress (admin dashboard shows it live).
    if body.timer_elapsed_seconds is not None:
        device.last_timer_elapsed_seconds = max(0, int(body.timer_elapsed_seconds))
    if body.timer_remaining_seconds is not None:
        device.last_timer_remaining_seconds = max(0, int(body.timer_remaining_seconds))
    if body.timer_phase:
        device.last_timer_phase = body.timer_phase[:16]

    for event in (body.tamper_events or [])[:50]:
        if isinstance(event, dict):
            await _append_tamper(db, device, str(event.get("kind") or "unknown"), str(event.get("detail") or ""))

    await _subscription_info(db, device)
    device.updated_at = now
    await db.commit()
    return await _device_response(db, device)


@router.post("/sl/device/tamper-logs", status_code=201)
async def sl_device_tamper_logs(
    body: TamperBatchRequest,
    request: Request,
    user: SLUser = Depends(get_current_sl_user),
    db: AsyncSession = Depends(get_db),
):
    device = await _get_user_device(db, user, request_device_uid(request))
    accepted = 0
    for event in body.events[:200]:
        db.add(
            SLTamperLog(
                device_id=device.id,
                kind=(event.kind or "unknown")[:64],
                detail=(event.detail or "")[:2000] or None,
                occurred_at=_parse_time(event.occurred_at),
            )
        )
        accepted += 1
    device.last_seen_at = _now()
    await db.commit()
    return {"accepted": accepted}


@router.post("/sl/device/monitoring/frame")
async def sl_device_monitoring_frame(
    body: FrameRequest,
    request: Request,
    user: SLUser = Depends(get_current_sl_user),
    db: AsyncSession = Depends(get_db),
):
    device = await _get_user_device(db, user, request_device_uid(request))
    live_monitoring = device.status == "ACTIVE" and device.is_monitored
    # Safe preview: non-ACTIVE demo devices may stream frames for UI testing
    # while SL_MVP_SAFE_PREVIEW is on. They never receive an ACTIVE snapshot.
    preview_monitoring = (
        bool(settings.SL_MVP_SAFE_PREVIEW)
        and device.is_monitored
        and device.status in ("PENDING_ACTIVATION", "AWAITING_ADMIN_APPROVAL")
    )
    if not live_monitoring and not preview_monitoring:
        raise HTTPException(status_code=409, detail="Monitoring is not active for this device")
    if len(body.image_base64) > 3_000_000:
        raise HTTPException(status_code=413, detail="Frame is too large")
    now = _now()
    session = (
        await db.execute(
            select(SLMonitoringSession)
            .where(
                SLMonitoringSession.device_id == device.id,
                SLMonitoringSession.is_active.is_(True),
            )
            .order_by(SLMonitoringSession.started_at.desc())
        )
    ).scalars().first()
    if session is None:
        session = SLMonitoringSession(
            device_id=device.id, user_id=device.user_id, is_active=True, stream_status="LIVE",
            started_at=now,
        )
        db.add(session)
        await db.flush()
    captured_at = _parse_time(body.captured_at) if body.captured_at else now
    source = (body.source or "primary_screen").strip()[:40] or "primary_screen"
    session.latest_frame_b64 = body.image_base64
    session.last_frame_at = captured_at
    session.frames_received = int(session.frames_received or 0) + 1
    session.stream_status = "LIVE"
    db.add(
        SLRecordingFrame(
            session_id=session.id,
            device_id=device.id,
            captured_at=captured_at,
            received_at=now,
            source=source,
            size_bytes=len(body.image_base64),
            image_b64=body.image_base64,
        )
    )
    await db.flush()
    # Cap the archive per session: prune the oldest frames beyond the limit.
    max_frames = max(10, int(settings.SL_MVP_RECORDING_MAX_FRAMES or 900))
    archived = int((
        await db.execute(
            select(func.count(SLRecordingFrame.id)).where(SLRecordingFrame.session_id == session.id)
        )
    ).scalar_one() or 0)
    if archived > max_frames:
        excess = archived - max_frames
        old_ids = (
            await db.execute(
                select(SLRecordingFrame.id)
                .where(SLRecordingFrame.session_id == session.id)
                .order_by(SLRecordingFrame.captured_at.asc(), SLRecordingFrame.id.asc())
                .limit(excess)
            )
        ).scalars().all()
        if old_ids:
            await db.execute(delete(SLRecordingFrame).where(SLRecordingFrame.id.in_(old_ids)))
            archived -= len(old_ids)
    device.last_seen_at = now
    await db.commit()
    return {
        "ok": True,
        "session_id": str(session.id),
        "frame": int(session.frames_received or 0),
        "archived": archived,
        "preview_mode": preview_monitoring,
        "source": source,
    }


# ------------------------------------------------------------------- plans

@router.get("/sl/plans")
async def sl_plans(db: AsyncSession = Depends(get_db)):
    rows = (
        await db.execute(
            select(SLSubscriptionPlan)
            .where(SLSubscriptionPlan.is_active.is_(True))
            .order_by(SLSubscriptionPlan.sort_order.asc(), SLSubscriptionPlan.created_at.asc())
        )
    ).scalars().all()
    return {"plans": [_plan_json(plan) for plan in rows], "currency": "NGN"}


# ---------------------------------------------------------------- payments

async def _paystack_initialize(email: str, amount_ngn: Decimal, reference: str, metadata: dict) -> dict:
    if not settings.PAYSTACK_SECRET_KEY:
        raise HTTPException(status_code=503, detail="Paystack is not configured on the server")
    callback = settings.SL_PAYSTACK_CALLBACK_URL or settings.PAYSTACK_CALLBACK_URL or None
    payload: dict[str, Any] = {
        "email": email,
        "amount": int(round(float(amount_ngn) * 100)),
        "currency": "NGN",
        "reference": reference,
        "metadata": metadata,
    }
    if callback:
        payload["callback_url"] = callback
    async with httpx.AsyncClient(timeout=25) as client:
        resp = await client.post(
            "https://api.paystack.co/transaction/initialize",
            headers={"Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}"},
            json=payload,
        )
    data = resp.json() if resp.content else {}
    if resp.status_code >= 400 or not data.get("status"):
        raise HTTPException(status_code=502, detail=str(data.get("message") or "Paystack initialization failed"))
    result = data.get("data") or {}
    return {
        "checkout_url": result.get("authorization_url") or "",
        "provider_reference": result.get("reference") or reference,
        "raw": data,
    }


async def _flutterwave_initialize(email: str, amount_ngn: Decimal, reference: str, metadata: dict) -> dict:
    if not settings.FLUTTERWAVE_SECRET_KEY:
        raise HTTPException(status_code=503, detail="Flutterwave is not configured on the server")
    callback = settings.SL_PAYSTACK_CALLBACK_URL or settings.PAYSTACK_CALLBACK_URL or "https://example.invalid"
    payload = {
        "tx_ref": reference,
        "amount": float(amount_ngn),
        "currency": "NGN",
        "redirect_url": callback,
        "customer": {"email": email},
        "customizations": {"title": "Safe Learners Subscription"},
        "meta": metadata,
    }
    async with httpx.AsyncClient(timeout=25) as client:
        resp = await client.post(
            "https://api.flutterwave.com/v3/payments",
            headers={"Authorization": f"Bearer {settings.FLUTTERWAVE_SECRET_KEY}"},
            json=payload,
        )
    data = resp.json() if resp.content else {}
    if resp.status_code >= 400 or str(data.get("status") or "").lower() != "success":
        raise HTTPException(status_code=502, detail=str(data.get("message") or "Flutterwave initialization failed"))
    result = data.get("data") or {}
    return {
        "checkout_url": result.get("link") or "",
        "provider_reference": reference,
        "raw": data,
    }


async def _verify_with_provider(payment: SLPayment) -> tuple[bool, bool, dict]:
    """Returns (verified_success, definitively_failed, raw)._"""
    provider = str(payment.provider).lower()
    if settings.SL_MVP_MOCK_PAYMENTS:
        return True, False, {"mock": True, "status": "success"}
    if provider == "paystack":
        if not settings.PAYSTACK_SECRET_KEY:
            raise HTTPException(status_code=503, detail="Paystack is not configured")
        async with httpx.AsyncClient(timeout=25) as client:
            resp = await client.get(
                f"https://api.paystack.co/transaction/verify/{payment.reference}",
                headers={"Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}"},
            )
        data = resp.json() if resp.content else {}
        result = data.get("data") or {}
        ok = bool(
            resp.status_code < 400
            and data.get("status")
            and str(result.get("status")).lower() == "success"
            and str(result.get("currency") or "").upper() == "NGN"
            and int(result.get("amount") or 0) >= int(round(float(payment.amount_ngn) * 100))
        )
        failed = str(result.get("status") or "").lower() in {"failed", "abandoned", "reversed"}
        return ok, failed, data
    if provider == "flutterwave":
        if not settings.FLUTTERWAVE_SECRET_KEY:
            raise HTTPException(status_code=503, detail="Flutterwave is not configured")
        async with httpx.AsyncClient(timeout=25) as client:
            resp = await client.get(
                "https://api.flutterwave.com/v3/transactions/verify_by_reference",
                params={"tx_ref": payment.reference},
                headers={"Authorization": f"Bearer {settings.FLUTTERWAVE_SECRET_KEY}"},
            )
        data = resp.json() if resp.content else {}
        result = data.get("data") or {}
        ok = bool(
            resp.status_code < 400
            and str(data.get("status") or "success").lower() == "success"
            and str(result.get("status") or "").lower() == "successful"
            and str(result.get("currency") or "").upper() == "NGN"
            and float(result.get("amount") or 0) >= float(payment.amount_ngn)
        )
        failed = str(result.get("status") or "").lower() in {"failed", "cancelled"}
        return ok, failed, data
    return False, True, {"error": "unknown provider"}


async def _finalize_payment(db: AsyncSession, payment: SLPayment, raw: dict | None = None, *, ip: str | None = None) -> dict | None:
    if payment.status == "SUCCESS":
        return None
    now = _now()
    payment.status = "SUCCESS"
    payment.paid_at = now
    payment.verified_at = now
    payment.provider_payload = raw or {}
    plan = (
        await db.execute(select(SLSubscriptionPlan).where(SLSubscriptionPlan.id == payment.plan_id))
    ).scalar_one_or_none()
    device = None
    if payment.device_id:
        device = (
            await db.execute(select(SLDevice).where(SLDevice.id == payment.device_id))
        ).scalar_one_or_none()
    receipt = None
    if device is not None and plan is not None:
        now = _now()
        base = device.subscription_expires_at if (device.subscription_expires_at and device.subscription_expires_at > now) else now
        device.subscription_expires_at = base + timedelta(days=int(plan.duration_days))
        device.subscription_status = "ACTIVE_SUBSCRIPTION"
        device.subscription_plan_id = plan.id
        await _bump_policy(device)
        receipt = sign_subscription_receipt(
            str(device.id), plan.name, payment.reference, device.subscription_expires_at
        )
    _audit(
        db,
        "payment.success",
        actor_type="payment_provider",
        actor_id=str(payment.provider),
        target_type="payment",
        target_id=str(payment.id),
        detail={
            "reference": payment.reference,
            "amount_ngn": float(payment.amount_ngn),
            "plan": plan.name if plan else None,
            "device_id": str(device.id) if device else None,
        },
        ip=ip,
    )
    return receipt


def _payment_json(payment: SLPayment) -> dict:
    return {
        "id": str(payment.id),
        "reference": payment.reference,
        "provider": payment.provider,
        "amount_ngn": float(payment.amount_ngn),
        "currency": payment.currency,
        "status": payment.status,
        "plan_id": str(payment.plan_id) if payment.plan_id else None,
        "device_id": str(payment.device_id) if payment.device_id else None,
        "checkout_url": payment.checkout_url,
        "paid_at": _iso(payment.paid_at),
        "verified_at": _iso(payment.verified_at),
        "created_at": _iso(payment.created_at),
    }


@router.post("/payments/initialize")
async def payments_initialize(
    body: PaymentInitRequest,
    request: Request,
    user: SLUser = Depends(get_current_sl_user),
    db: AsyncSession = Depends(get_db),
):
    await rate_limit("payment-init", str(user.id), 20, 600)
    plan_uuid = _uuid(body.plan_id, "Plan")
    plan = (
        await db.execute(
            select(SLSubscriptionPlan).where(
                SLSubscriptionPlan.id == plan_uuid, SLSubscriptionPlan.is_active.is_(True)
            )
        )
    ).scalar_one_or_none()
    if plan is None:
        raise HTTPException(status_code=404, detail="Subscription plan not found or inactive")

    device: SLDevice | None = None
    device_uid = request_device_uid(request, body.device_uid or "")
    if device_uid:
        device = (
            await db.execute(select(SLDevice).where(SLDevice.device_uid == device_uid))
        ).scalar_one_or_none()
        if device is not None and device.user_id != user.id:
            raise HTTPException(status_code=403, detail="This computer is bound to another account")
    if device is None:
        device = (
            await db.execute(
                select(SLDevice).where(SLDevice.user_id == user.id).order_by(SLDevice.created_at.desc())
            )
        ).scalars().first()

    provider = body.provider.lower()
    reference = f"SL-{uuid.uuid4().hex[:20].upper()}"
    payment = SLPayment(
        reference=reference,
        user_id=user.id,
        device_id=device.id if device is not None else None,
        plan_id=plan.id,
        provider=provider,
        amount_ngn=Decimal(str(plan.price_ngn)),
        currency="NGN",
        status="PENDING",
    )
    db.add(payment)
    await db.flush()

    metadata = {
        "payment_id": str(payment.id),
        "reference": reference,
        "plan_id": str(plan.id),
        "user_id": str(user.id),
        "device_id": str(device.id) if device is not None else None,
    }

    if settings.SL_MVP_MOCK_PAYMENTS:
        checkout_url = f"{str(request.base_url).rstrip('/')}/api/payments/mock/{reference}"
        provider_reference = reference
    else:
        if provider == "paystack":
            init = await _paystack_initialize(user.email, payment.amount_ngn, reference, metadata)
        else:
            init = await _flutterwave_initialize(user.email, payment.amount_ngn, reference, metadata)
        checkout_url = init.get("checkout_url") or ""
        provider_reference = init.get("provider_reference") or reference
        if not checkout_url:
            payment.status = "FAILED"
            await db.commit()
            raise HTTPException(status_code=502, detail="Payment provider did not return a checkout URL")

    payment.checkout_url = checkout_url
    payment.provider_reference = provider_reference
    _audit(
        db,
        "payment.initialized",
        actor_type="user",
        actor_id=str(user.id),
        target_type="payment",
        target_id=str(payment.id),
        detail={"reference": reference, "provider": provider, "plan": plan.name, "amount_ngn": float(payment.amount_ngn)},
        ip=_client_ip(request),
    )
    await db.commit()
    return {
        "reference": reference,
        "provider_reference": provider_reference,
        "checkout_url": checkout_url,
        "provider": provider,
        "amount_ngn": float(payment.amount_ngn),
        "currency": "NGN",
        "plan": _plan_json(plan),
        "payment": _payment_json(payment),
        "payment_domains": list(PAYMENT_DOMAINS),
    }


@router.get("/payments/mock/{reference}", response_class=HTMLResponse)
async def payments_mock_checkout(reference: str, db: AsyncSession = Depends(get_db)):
    if not settings.SL_MVP_MOCK_PAYMENTS:
        raise HTTPException(status_code=404, detail="Not found")
    payment = (
        await db.execute(select(SLPayment).where(SLPayment.reference == reference))
    ).scalar_one_or_none()
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")
    await _finalize_payment(db, payment, {"mock": True})
    await db.commit()
    return HTMLResponse(
        "<html><body style=\"font-family:sans-serif;background:#0B3D2E;color:#fff;padding:40px\">"
        "<h2>Payment successful (test mode)</h2>"
        "<p>You can close this window and return to Safe Learners.</p></body></html>"
    )


@router.get("/payments/verify/{reference}")
async def payments_verify(
    reference: str,
    request: Request,
    user: SLUser = Depends(get_current_sl_user),
    db: AsyncSession = Depends(get_db),
):
    payment = (
        await db.execute(select(SLPayment).where(SLPayment.reference == reference))
    ).scalar_one_or_none()
    if payment is None:
        raise HTTPException(status_code=404, detail="Payment not found")
    if payment.user_id != user.id and str(user.role) != "admin":
        raise HTTPException(status_code=403, detail="This payment belongs to another account")

    if payment.status != "SUCCESS":
        ok, failed, raw = await _verify_with_provider(payment)
        if ok:
            await _finalize_payment(db, payment, raw, ip=_client_ip(request))
        elif failed:
            payment.status = "FAILED"
            payment.provider_payload = raw or {}
        await db.commit()

    receipt = None
    if payment.status == "SUCCESS" and payment.device_id:
        device = (await db.execute(select(SLDevice).where(SLDevice.id == payment.device_id))).scalar_one_or_none()
        plan = (await db.execute(select(SLSubscriptionPlan).where(SLSubscriptionPlan.id == payment.plan_id))).scalar_one_or_none()
        if device is not None and plan is not None:
            receipt = sign_subscription_receipt(
                str(device.id), plan.name, payment.reference, device.subscription_expires_at
            )
    return {
        "status": payment.status,
        "verified": payment.status == "SUCCESS",
        "payment": _payment_json(payment),
        "receipt": receipt,
    }


@router.post("/payments/webhook/paystack")
async def paystack_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    raw_body = await request.body()
    secret = settings.PAYSTACK_SECRET_KEY or ""
    signature = request.headers.get("x-paystack-signature") or ""
    if secret:
        import hashlib
        import hmac

        expected = hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha512).hexdigest()
        if not hmac.compare_digest(expected, signature):
            raise HTTPException(status_code=401, detail="Invalid webhook signature")
    elif not settings.SL_MVP_MOCK_PAYMENTS:
        raise HTTPException(status_code=503, detail="Paystack is not configured")
    try:
        import json

        event = json.loads(raw_body.decode("utf-8") or "{}")
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    if str(event.get("event") or "") not in {"charge.success", "transfer.success"}:
        return {"status": "ignored"}
    data = event.get("data") or {}
    reference = str(data.get("reference") or "")
    payment = (
        await db.execute(select(SLPayment).where(SLPayment.reference == reference))
    ).scalar_one_or_none()
    if payment is None:
        return {"status": "ignored"}
    amount_ok = int(data.get("amount") or 0) >= int(round(float(payment.amount_ngn) * 100))
    currency_ok = str(data.get("currency") or "NGN").upper() == "NGN"
    if str(data.get("status") or "").lower() == "success" and amount_ok and currency_ok:
        await _finalize_payment(db, payment, event, ip=_client_ip(request))
        await db.commit()
    return {"status": "ok"}


@router.post("/payments/webhook/flutterwave")
async def flutterwave_webhook(request: Request, db: AsyncSession = Depends(get_db)):
    raw_body = await request.body()
    verif_hash = request.headers.get("verif-hash") or ""
    expected = settings.FLUTTERWAVE_SECRET_HASH or settings.FLUTTERWAVE_SECRET_KEY or ""
    if expected:
        import hmac

        if not hmac.compare_digest(expected, verif_hash):
            raise HTTPException(status_code=401, detail="Invalid webhook hash")
    elif not settings.SL_MVP_MOCK_PAYMENTS:
        raise HTTPException(status_code=503, detail="Flutterwave is not configured")
    try:
        import json

        event = json.loads(raw_body.decode("utf-8") or "{}")
    except Exception:
        raise HTTPException(status_code=400, detail="Invalid JSON")
    data = event.get("data") or {}
    reference = str(data.get("tx_ref") or event.get("txRef") or "")
    payment = (
        await db.execute(select(SLPayment).where(SLPayment.reference == reference))
    ).scalar_one_or_none()
    if payment is None:
        return {"status": "ignored"}
    ok = (
        str(data.get("status") or "").lower() == "successful"
        and str(data.get("currency") or "NGN").upper() == "NGN"
        and float(data.get("amount") or 0) >= float(payment.amount_ngn)
    )
    if ok:
        await _finalize_payment(db, payment, event, ip=_client_ip(request))
        await db.commit()
    return {"status": "ok"}


# -------------------------------------------------------------------- admin

@router.get("/sl/admin/dashboard")
async def admin_dashboard(
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    devices = (await db.execute(select(SLDevice))).scalars().all()
    now = _now()
    counts = {name: 0 for name in STATUSES}
    online = 0
    monitoring = 0
    for device in devices:
        counts[device.status] = counts.get(device.status, 0) + 1
        if device.last_seen_at and (now - device.last_seen_at).total_seconds() < 90:
            online += 1
        if device.is_monitored and (device.status == "ACTIVE" or settings.SL_MVP_SAFE_PREVIEW):
            monitoring += 1
    payments = (await db.execute(select(SLPayment).where(SLPayment.status == "SUCCESS"))).scalars().all()
    revenue = sum(float(p.amount_ngn or 0) for p in payments)
    users_count = (await db.execute(select(func.count(SLUser.id)))).scalar_one()
    plans = (await db.execute(select(SLSubscriptionPlan))).scalars().all()
    tamper = (
        await db.execute(select(SLTamperLog).order_by(SLTamperLog.received_at.desc()).limit(15))
    ).scalars().all()
    device_map = {d.id: d for d in devices}
    return {
        "devices": {"total": len(devices), "by_status": counts, "online": online, "monitoring": monitoring},
        "users_count": int(users_count or 0),
        "revenue_ngn": revenue,
        "payments_count": len(payments),
        "plans": [_plan_json(p) for p in plans],
        "recent_tamper": [
            {
                "id": str(t.id),
                "device_id": str(t.device_id),
                "hostname": device_map[t.device_id].hostname if t.device_id in device_map else "",
                "kind": t.kind,
                "detail": t.detail,
                "occurred_at": _iso(t.occurred_at),
                "received_at": _iso(t.received_at),
            }
            for t in tamper
        ],
    }


@router.get("/sl/admin/devices")
async def admin_devices(
    status_filter: str | None = None,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(SLDevice).order_by(SLDevice.created_at.desc())
    if status_filter:
        normalized = status_filter.strip().upper()
        if normalized in STATUSES:
            stmt = stmt.where(SLDevice.status == normalized)
    devices = (await db.execute(stmt)).scalars().all()
    users = (await db.execute(select(SLUser))).scalars().all()
    user_map = {u.id: u for u in users}
    domains = (await db.execute(select(SLAllowedDomain).where(SLAllowedDomain.is_enabled.is_(True)))).scalars().all()
    global_domains = {d.domain for d in domains if d.device_id is None}
    per_device: dict = {}
    for d in domains:
        if d.device_id is not None:
            per_device.setdefault(d.device_id, set()).add(d.domain)
    out = []
    for device in devices:
        sites = global_domains | per_device.get(device.id, set())
        item = _device_json(device, user_map.get(device.user_id), len(sites))
        out.append(item)
    return {"devices": out, "count": len(out)}


@router.post("/sl/admin/activation-codes", status_code=201)
async def admin_generate_activation_code(
    body: ActivationCodeRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    code = ""
    for _ in range(25):
        candidate = f"{secrets.randbelow(1_000_000):06d}"
        code_hash = hash_activation_code(candidate)
        exists = (
            await db.execute(select(SLActivationCode.id).where(SLActivationCode.code_hash == code_hash))
        ).scalar_one_or_none()
        if exists is None:
            code = candidate
            break
    if not code:
        raise HTTPException(status_code=500, detail="Could not allocate an activation code")
    expires_at = _now() + timedelta(minutes=int(body.expires_minutes))
    row = SLActivationCode(
        code_hash=hash_activation_code(code),
        code_hint=code[-2:],
        label=body.label.strip(),
        pre_approved=bool(body.pre_approved),
        created_by=str(admin.id),
        expires_at=expires_at,
    )
    db.add(row)
    await db.flush()
    _audit(
        db,
        "activation_code.generated",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="activation_code",
        target_id=str(row.id),
        detail={"label": row.label, "pre_approved": row.pre_approved, "expires_at": _iso(expires_at)},
        ip=_client_ip(request),
    )
    await db.commit()
    return {
        "id": str(row.id),
        "code": code,
        "code_hint": code[-2:],
        "label": row.label,
        "pre_approved": row.pre_approved,
        "expires_at": _iso(expires_at),
        "note": "Share this 6-digit code with the user. It is shown only once.",
    }


@router.get("/sl/admin/activation-codes")
async def admin_list_activation_codes(
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(select(SLActivationCode).order_by(SLActivationCode.created_at.desc()).limit(100))
    ).scalars().all()
    return {
        "codes": [
            {
                "id": str(r.id),
                "code_hint": r.code_hint,
                "label": r.label,
                "pre_approved": bool(r.pre_approved),
                "expires_at": _iso(r.expires_at),
                "used_at": _iso(r.used_at),
                "used_by_device_id": str(r.used_by_device_id) if r.used_by_device_id else None,
                "revoked_at": _iso(r.revoked_at),
                "created_at": _iso(r.created_at),
            }
            for r in rows
        ]
    }


@router.delete("/sl/admin/activation-codes/{code_id}")
async def admin_revoke_activation_code(
    code_id: str,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    row = (
        await db.execute(select(SLActivationCode).where(SLActivationCode.id == _uuid(code_id, "Activation code")))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Activation code not found")
    row.revoked_at = _now()
    _audit(
        db,
        "activation_code.revoked",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="activation_code",
        target_id=str(row.id),
        ip=_client_ip(request),
    )
    await db.commit()
    return {"ok": True}


async def _admin_device(db: AsyncSession, device_id: str) -> SLDevice:
    device = (
        await db.execute(select(SLDevice).where(SLDevice.id == _uuid(device_id, "Device")))
    ).scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


@router.post("/sl/admin/devices/{device_id}/approve")
async def admin_approve_device(
    device_id: str,
    body: ApproveRequest | None = None,
    request: Request = None,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    device = await _admin_device(db, device_id)
    if device.status == "DEACTIVATED" and device.local_unlock_at is not None:
        # Re-approval after an offline unlock is allowed.
        pass
    device.status = "ACTIVE"
    device.is_activated = True
    device.activated_at = device.activated_at or _now()
    device.deactivated_at = None
    if device.trial_ends_at is None:
        device.trial_ends_at = _now() + timedelta(days=await _default_trial_days(db))
    await _bump_policy(device)
    _audit(
        db,
        "device.admin_approved",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="device",
        target_id=str(device.id),
        detail={"note": (body.note if body else "")[:400]},
        ip=_client_ip(request) if request else None,
    )
    await db.commit()
    return await _device_response(db, device)


@router.post("/sl/admin/devices/{device_id}/deactivate")
async def admin_deactivate_device(
    device_id: str,
    body: ApproveRequest | None = None,
    request: Request = None,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    device = await _admin_device(db, device_id)
    now = _now()
    device.status = "DEACTIVATED"
    device.is_activated = False
    device.is_monitored = False
    device.pending_power_command = None
    device.pending_power_command_id = None
    device.deactivated_at = now
    await _bump_policy(device)
    sessions = (
        await db.execute(
            select(SLMonitoringSession).where(
                SLMonitoringSession.device_id == device.id,
                SLMonitoringSession.is_active.is_(True),
            )
        )
    ).scalars().all()
    for session in sessions:
        session.is_active = False
        session.ended_at = now
    _audit(
        db,
        "device.admin_deactivated",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="device",
        target_id=str(device.id),
        detail={"note": (body.note if body else "")[:400]},
        ip=_client_ip(request) if request else None,
    )
    await db.commit()
    return await _device_response(db, device)


@router.post("/sl/admin/devices/{device_id}/offline-unlock-ticket")
async def admin_offline_unlock_ticket(
    device_id: str,
    body: OfflineTicketRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    device = await _admin_device(db, device_id)
    envelope, expires_at = sign_offline_unlock_ticket(str(device.id), body.expires_minutes, str(admin.email))
    _audit(
        db,
        "device.offline_unlock_ticket_issued",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="device",
        target_id=str(device.id),
        detail={"expires_at": expires_at},
        ip=_client_ip(request),
    )
    await db.commit()
    return {
        "device_id": str(device.id),
        "ticket": envelope,
        "token": envelope["token"],
        "kid": envelope["kid"],
        "expires_at": expires_at,
    }


@router.post("/sl/admin/devices/{device_id}/monitor")
async def admin_toggle_monitor(
    device_id: str,
    body: MonitorRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    device = await _admin_device(db, device_id)
    now = _now()
    device.is_monitored = bool(body.active)
    if body.active:
        open_session = (
            await db.execute(
                select(SLMonitoringSession).where(
                    SLMonitoringSession.device_id == device.id,
                    SLMonitoringSession.is_active.is_(True),
                )
            )
        ).scalars().first()
        if open_session is None:
            db.add(
                SLMonitoringSession(
                    device_id=device.id,
                    user_id=device.user_id,
                    is_active=True,
                    stream_status="WAITING",
                    started_by=str(admin.email),
                )
            )
    else:
        sessions = (
            await db.execute(
                select(SLMonitoringSession).where(
                    SLMonitoringSession.device_id == device.id,
                    SLMonitoringSession.is_active.is_(True),
                )
            )
        ).scalars().all()
        for session in sessions:
            session.is_active = False
            session.ended_at = now
            session.stream_status = "ENDED"
    await _bump_policy(device)
    _audit(
        db,
        "device.monitoring_toggled",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="device",
        target_id=str(device.id),
        detail={"active": bool(body.active)},
        ip=_client_ip(request),
    )
    await db.commit()
    return await _device_response(db, device)


@router.post("/sl/admin/devices/{device_id}/open-url")
async def admin_open_url(
    device_id: str,
    body: OpenUrlRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    device = await _admin_device(db, device_id)
    url = body.url.strip()
    parsed = urlparse(url)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise HTTPException(status_code=400, detail="Enter a valid http(s) URL")
    device.pending_open_url = url[:1000]
    device.pending_open_url_id = uuid.uuid4().hex[:16]
    await _bump_policy(device)
    _audit(
        db,
        "device.open_url_queued",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="device",
        target_id=str(device.id),
        detail={"url": url[:300]},
        ip=_client_ip(request),
    )
    await db.commit()
    return await _device_response(db, device)


@router.post("/sl/admin/devices/{device_id}/command")
async def admin_device_command(
    device_id: str,
    body: PowerCommandRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    """Queue a clean Windows shutdown or restart for an ACTIVE device."""
    device = await _admin_device(db, device_id)
    command = (body.command or "").strip().lower()
    if command not in {"shutdown", "restart"}:
        raise HTTPException(status_code=400, detail="Command must be 'shutdown' or 'restart'")
    if device.status != "ACTIVE":
        raise HTTPException(status_code=409, detail="Power commands are available only while the device is ACTIVE")
    device.pending_power_command = command
    device.pending_power_command_id = uuid.uuid4().hex[:16]
    await _bump_policy(device)
    _audit(
        db,
        "device.power_command_queued",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="device",
        target_id=str(device.id),
        detail={"command": command},
        ip=_client_ip(request),
    )
    await db.commit()
    return await _device_response(db, device)


@router.get("/sl/admin/domains")
async def admin_list_domains(
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(select(SLAllowedDomain).order_by(SLAllowedDomain.created_at.desc()))
    ).scalars().all()
    return {
        "domains": [
            {
                "id": str(r.id),
                "domain": r.domain,
                "device_id": str(r.device_id) if r.device_id else None,
                "is_enabled": bool(r.is_enabled),
                "created_at": _iso(r.created_at),
            }
            for r in rows
        ]
    }


@router.post("/sl/admin/domains", status_code=201)
async def admin_add_domain(
    body: DomainRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    domain = _normalise_domain(body.domain)
    device: SLDevice | None = None
    if body.device_id:
        device = await _admin_device(db, body.device_id)
    existing = (
        await db.execute(
            select(SLAllowedDomain).where(
                SLAllowedDomain.domain == domain,
                SLAllowedDomain.device_id == (device.id if device else None),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        existing.is_enabled = bool(body.is_enabled)
        row = existing
    else:
        row = SLAllowedDomain(
            domain=domain,
            device_id=device.id if device else None,
            is_enabled=bool(body.is_enabled),
            created_by=str(admin.email),
        )
        db.add(row)
        await db.flush()
    # Bump policy version so guards refresh URLAllowlist on next heartbeat.
    if device is not None:
        await _bump_policy(device)
    else:
        for d in (await db.execute(select(SLDevice).where(SLDevice.status == "ACTIVE"))).scalars().all():
            await _bump_policy(d)
    _audit(
        db,
        "allowed_domain.saved",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="allowed_domain",
        target_id=str(row.id),
        detail={"domain": domain, "device_id": str(device.id) if device else None},
        ip=_client_ip(request),
    )
    await db.commit()
    return {"id": str(row.id), "domain": domain, "is_enabled": bool(row.is_enabled), "device_id": str(row.device_id) if row.device_id else None}


@router.patch("/sl/admin/domains/{domain_id}")
async def admin_update_domain(
    domain_id: str,
    body: DomainUpdate,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    row = (
        await db.execute(select(SLAllowedDomain).where(SLAllowedDomain.id == _uuid(domain_id, "Domain")))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Allowed domain not found")
    if body.domain is not None:
        row.domain = _normalise_domain(body.domain)
    if body.is_enabled is not None:
        row.is_enabled = bool(body.is_enabled)
    if row.device_id is not None:
        device = (await db.execute(select(SLDevice).where(SLDevice.id == row.device_id))).scalar_one_or_none()
        if device is not None:
            await _bump_policy(device)
    else:
        for d in (await db.execute(select(SLDevice).where(SLDevice.status == "ACTIVE"))).scalars().all():
            await _bump_policy(d)
    _audit(
        db,
        "allowed_domain.updated",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="allowed_domain",
        target_id=str(row.id),
        detail={"domain": row.domain, "is_enabled": bool(row.is_enabled)},
        ip=_client_ip(request),
    )
    await db.commit()
    return {"id": str(row.id), "domain": row.domain, "is_enabled": bool(row.is_enabled), "device_id": str(row.device_id) if row.device_id else None}


@router.delete("/sl/admin/domains/{domain_id}")
async def admin_delete_domain(
    domain_id: str,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    row = (
        await db.execute(select(SLAllowedDomain).where(SLAllowedDomain.id == _uuid(domain_id, "Domain")))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Allowed domain not found")
    domain, device_id = row.domain, row.device_id
    await db.delete(row)
    if device_id is not None:
        device = (await db.execute(select(SLDevice).where(SLDevice.id == device_id))).scalar_one_or_none()
        if device is not None:
            await _bump_policy(device)
    else:
        for d in (await db.execute(select(SLDevice).where(SLDevice.status == "ACTIVE"))).scalars().all():
            await _bump_policy(d)
    _audit(
        db,
        "allowed_domain.deleted",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="allowed_domain",
        target_id=str(domain_id),
        detail={"domain": domain},
        ip=_client_ip(request),
    )
    await db.commit()
    return {"ok": True}


# ------------------------------------------------------- approved desktop apps


def _approved_app_json(row: SLApprovedApp) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "executable_path": row.executable_path,
        "device_id": str(row.device_id) if row.device_id else None,
        "is_enabled": bool(row.is_enabled),
        "created_at": _iso(row.created_at),
    }


async def _bump_app_scope(db: AsyncSession, device_id: uuid.UUID | None) -> None:
    if device_id is not None:
        device = (await db.execute(select(SLDevice).where(SLDevice.id == device_id))).scalar_one_or_none()
        if device is not None:
            await _bump_policy(device)
    else:
        for d in (await db.execute(select(SLDevice).where(SLDevice.status == "ACTIVE"))).scalars().all():
            await _bump_policy(d)


@router.get("/sl/admin/approved-apps")
async def admin_list_approved_apps(
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    try:
        rows = (
            await db.execute(select(SLApprovedApp).order_by(SLApprovedApp.created_at.desc()))
        ).scalars().all()
    except Exception:
        rows = []
    return {"apps": [_approved_app_json(r) for r in rows]}


@router.post("/sl/admin/approved-apps", status_code=201)
async def admin_add_approved_app(
    body: ApprovedAppRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    path = _normalise_app_path(body.executable_path)
    name = (body.name or "").strip() or path
    device: SLDevice | None = None
    if body.device_id:
        device = await _admin_device(db, body.device_id)
    existing = (
        await db.execute(
            select(SLApprovedApp).where(
                SLApprovedApp.executable_path == path,
                SLApprovedApp.device_id == (device.id if device else None),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        existing.name = name
        existing.is_enabled = bool(body.is_enabled)
        row = existing
    else:
        row = SLApprovedApp(
            name=name,
            executable_path=path,
            device_id=device.id if device else None,
            is_enabled=bool(body.is_enabled),
            created_by=str(admin.email),
        )
        db.add(row)
        await db.flush()
    await _bump_app_scope(db, row.device_id)
    _audit(
        db,
        "approved_app.saved",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="approved_app",
        target_id=str(row.id),
        detail={"path": path, "device_id": str(device.id) if device else None},
        ip=_client_ip(request),
    )
    await db.commit()
    return _approved_app_json(row)


@router.patch("/sl/admin/approved-apps/{app_id}")
async def admin_update_approved_app(
    app_id: str,
    body: ApprovedAppUpdate,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    row = (
        await db.execute(select(SLApprovedApp).where(SLApprovedApp.id == _uuid(app_id, "Approved app")))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Approved app not found")
    if body.name is not None:
        row.name = body.name.strip() or row.name
    if body.executable_path is not None:
        row.executable_path = _normalise_app_path(body.executable_path)
    if body.is_enabled is not None:
        row.is_enabled = bool(body.is_enabled)
    await _bump_app_scope(db, row.device_id)
    _audit(
        db,
        "approved_app.updated",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="approved_app",
        target_id=str(row.id),
        detail={"path": row.executable_path, "is_enabled": bool(row.is_enabled)},
        ip=_client_ip(request),
    )
    await db.commit()
    return _approved_app_json(row)


@router.delete("/sl/admin/approved-apps/{app_id}")
async def admin_delete_approved_app(
    app_id: str,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    row = (
        await db.execute(select(SLApprovedApp).where(SLApprovedApp.id == _uuid(app_id, "Approved app")))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Approved app not found")
    path, device_id = row.executable_path, row.device_id
    await db.delete(row)
    await _bump_app_scope(db, device_id)
    _audit(
        db,
        "approved_app.deleted",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="approved_app",
        target_id=str(app_id),
        detail={"path": path},
        ip=_client_ip(request),
    )
    await db.commit()
    return {"ok": True}


# --------------------------------------------------- background focus engine


def _normalise_blocked_app(value: str) -> str:
    path = (value or "").strip().strip('"')
    if not path or ".." in path or len(path) > 500:
        raise HTTPException(status_code=400, detail="Enter a valid app name or executable path")
    if "\\" in path or "/" in path:
        if not path.lower().endswith(".exe"):
            path += ".exe"
        if not re.match(r"^[A-Za-z]:\\[^<>:\"|?*\r\n]+$", path.replace("/", "\\")):
            raise HTTPException(status_code=400, detail="Use a full Windows path like C:\\Program Files\\App\\app.exe")
        return path.replace("/", "\\")
    if not path.lower().endswith(".exe"):
        path += ".exe"
    if not re.match(r"^[A-Za-z0-9 ._-]+\.exe$", path):
        raise HTTPException(status_code=400, detail="Enter an app name like TikTok.exe or a full path")
    return path


def _blocked_app_json(row: SLBlockedApp) -> dict:
    return {
        "id": str(row.id),
        "name": row.name,
        "executable_path": row.executable_path,
        "device_id": str(row.device_id) if row.device_id else None,
        "is_enabled": bool(row.is_enabled),
        "created_at": _iso(row.created_at),
    }


@router.get("/sl/admin/blocked-apps")
async def admin_list_blocked_apps(
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    try:
        rows = (
            await db.execute(select(SLBlockedApp).order_by(SLBlockedApp.created_at.desc()))
        ).scalars().all()
    except Exception:
        rows = []
    return {"apps": [_blocked_app_json(r) for r in rows]}


@router.post("/sl/admin/blocked-apps", status_code=201)
async def admin_add_blocked_app(
    body: BlockedAppRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    path = _normalise_blocked_app(body.executable_path)
    name = (body.name or "").strip() or path
    device: SLDevice | None = None
    if body.device_id:
        device = await _admin_device(db, body.device_id)
    existing = (
        await db.execute(
            select(SLBlockedApp).where(
                SLBlockedApp.executable_path == path,
                SLBlockedApp.device_id == (device.id if device else None),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        existing.name = name
        existing.is_enabled = bool(body.is_enabled)
        row = existing
    else:
        row = SLBlockedApp(
            name=name,
            executable_path=path,
            device_id=device.id if device else None,
            is_enabled=bool(body.is_enabled),
            created_by=str(admin.email),
        )
        db.add(row)
        await db.flush()
    await _bump_app_scope(db, row.device_id)
    _audit(
        db,
        "blocked_app.saved",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="blocked_app",
        target_id=str(row.id),
        detail={"path": path, "device_id": str(device.id) if device else None},
        ip=_client_ip(request),
    )
    await db.commit()
    return _blocked_app_json(row)


@router.patch("/sl/admin/blocked-apps/{app_id}")
async def admin_update_blocked_app(
    app_id: str,
    body: BlockedAppUpdate,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    row = (
        await db.execute(select(SLBlockedApp).where(SLBlockedApp.id == _uuid(app_id, "Blocked app")))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Blocked app not found")
    if body.name is not None:
        row.name = body.name.strip() or row.name
    if body.executable_path is not None:
        row.executable_path = _normalise_blocked_app(body.executable_path)
    if body.is_enabled is not None:
        row.is_enabled = bool(body.is_enabled)
    await _bump_app_scope(db, row.device_id)
    _audit(
        db,
        "blocked_app.updated",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="blocked_app",
        target_id=str(row.id),
        detail={"path": row.executable_path, "is_enabled": bool(row.is_enabled)},
        ip=_client_ip(request),
    )
    await db.commit()
    return _blocked_app_json(row)


@router.delete("/sl/admin/blocked-apps/{app_id}")
async def admin_delete_blocked_app(
    app_id: str,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    row = (
        await db.execute(select(SLBlockedApp).where(SLBlockedApp.id == _uuid(app_id, "Blocked app")))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Blocked app not found")
    path, device_id = row.executable_path, row.device_id
    await db.delete(row)
    await _bump_app_scope(db, device_id)
    _audit(
        db,
        "blocked_app.deleted",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="blocked_app",
        target_id=str(app_id),
        detail={"path": path},
        ip=_client_ip(request),
    )
    await db.commit()
    return {"ok": True}


def _blocked_domain_json(row: SLBlockedDomain) -> dict:
    return {
        "id": str(row.id),
        "domain": row.domain,
        "device_id": str(row.device_id) if row.device_id else None,
        "is_enabled": bool(row.is_enabled),
        "created_at": _iso(row.created_at),
    }


@router.get("/sl/admin/blocked-domains")
async def admin_list_blocked_domains(
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    try:
        rows = (
            await db.execute(select(SLBlockedDomain).order_by(SLBlockedDomain.created_at.desc()))
        ).scalars().all()
    except Exception:
        rows = []
    return {"domains": [_blocked_domain_json(r) for r in rows]}


@router.post("/sl/admin/blocked-domains", status_code=201)
async def admin_add_blocked_domain(
    body: BlockedDomainRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    domain = _normalise_domain(body.domain)
    device: SLDevice | None = None
    if body.device_id:
        device = await _admin_device(db, body.device_id)
    existing = (
        await db.execute(
            select(SLBlockedDomain).where(
                SLBlockedDomain.domain == domain,
                SLBlockedDomain.device_id == (device.id if device else None),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        existing.is_enabled = bool(body.is_enabled)
        row = existing
    else:
        row = SLBlockedDomain(
            domain=domain,
            device_id=device.id if device else None,
            is_enabled=bool(body.is_enabled),
            created_by=str(admin.email),
        )
        db.add(row)
        await db.flush()
    await _bump_app_scope(db, row.device_id)
    _audit(
        db,
        "blocked_domain.saved",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="blocked_domain",
        target_id=str(row.id),
        detail={"domain": domain, "device_id": str(device.id) if device else None},
        ip=_client_ip(request),
    )
    await db.commit()
    return _blocked_domain_json(row)


@router.patch("/sl/admin/blocked-domains/{domain_id}")
async def admin_update_blocked_domain(
    domain_id: str,
    body: BlockedDomainUpdate,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    row = (
        await db.execute(select(SLBlockedDomain).where(SLBlockedDomain.id == _uuid(domain_id, "Blocked domain")))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Blocked domain not found")
    if body.domain is not None:
        row.domain = _normalise_domain(body.domain)
    if body.is_enabled is not None:
        row.is_enabled = bool(body.is_enabled)
    await _bump_app_scope(db, row.device_id)
    _audit(
        db,
        "blocked_domain.updated",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="blocked_domain",
        target_id=str(row.id),
        detail={"domain": row.domain, "is_enabled": bool(row.is_enabled)},
        ip=_client_ip(request),
    )
    await db.commit()
    return _blocked_domain_json(row)


@router.delete("/sl/admin/blocked-domains/{domain_id}")
async def admin_delete_blocked_domain(
    domain_id: str,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    row = (
        await db.execute(select(SLBlockedDomain).where(SLBlockedDomain.id == _uuid(domain_id, "Blocked domain")))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="Blocked domain not found")
    domain, device_id = row.domain, row.device_id
    await db.delete(row)
    await _bump_app_scope(db, device_id)
    _audit(
        db,
        "blocked_domain.deleted",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="blocked_domain",
        target_id=str(domain_id),
        detail={"domain": domain},
        ip=_client_ip(request),
    )
    await db.commit()
    return {"ok": True}


@router.post("/sl/admin/devices/{device_id}/timer")
async def admin_set_device_timer(
    device_id: str,
    body: TimerRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    device = await _admin_device(db, device_id)
    mode = (body.mode or "none").lower()
    minutes = 0 if mode == "none" else int(body.minutes or 0)
    if mode == "countdown" and minutes < 1:
        raise HTTPException(status_code=400, detail="Countdown timer needs at least 1 minute")
    device.timer_mode = mode
    device.timer_minutes = minutes
    device.last_timer_elapsed_seconds = 0
    device.last_timer_remaining_seconds = minutes * 60 if mode == "countdown" else 0
    device.last_timer_phase = "idle" if mode == "none" else "running"
    await _bump_policy(device)
    _audit(
        db,
        "device.timer_set",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="device",
        target_id=str(device.id),
        detail={"mode": mode, "minutes": minutes},
        ip=_client_ip(request),
    )
    await db.commit()
    return {"ok": True, "timer_mode": mode, "timer_minutes": minutes}


@router.get("/sl/admin/browser-policy")
async def admin_browser_policy(
    admin: SLUser = Depends(get_current_sl_admin),
):
    """Read-only summary of the Safe Learners Chrome extension policy.

    The Chrome extension source policy lives in
    safe-learners/extension/policy/policy-data.json. This endpoint lets the
    Admin Dashboard show the real browser rules (adult, social, ads, video,
    YouTube study filter) without exposing any filesystem path to the browser.
    """
    policy_path = Path(__file__).resolve().parents[2] / "safe-learners" / "extension" / "policy" / "policy-data.json"
    base = {
        "available": False,
        "extension_id": "ldhlkgjahehcdgonejepofgckkcghedp",
        "extension_name": "Safe Learners Browser Guard",
        "source": "safe-learners/extension/policy/policy-data.json",
    }
    try:
        data = json.loads(policy_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return base

    categories = []
    for key in ("adult", "social", "ads", "video"):
        cat = (data.get("categories") or {}).get(key) or {}
        domains = list(cat.get("domains") or [])
        categories.append({
            "key": key,
            "title": cat.get("title") or key.title(),
            "short_title": cat.get("shortTitle") or key.title(),
            "reason": cat.get("reason") or "",
            "domains_count": len(domains),
            "regex_count": len(cat.get("urlRegexes") or []),
            "sample_domains": domains[:12],
        })

    yt = data.get("youtube") or {}
    yt_policy = data.get("youtubePolicy") or {}
    yt_category = yt.get("category") or {}
    blocked_terms = list(yt_policy.get("alwaysBlockedTerms") or [])
    edu_terms = list(yt_policy.get("educationalTerms") or [])
    edu_channels = list(yt_policy.get("educationalChannels") or [])
    return {
        **base,
        "available": True,
        "policy_version": int(data.get("policyVersion") or 1),
        "categories": categories,
        "youtube": {
            "title": yt_category.get("title") or "YouTube study filter",
            "reason": yt_category.get("reason") or "",
            "protected_domains": list(yt.get("protectedDomains") or []),
            "blocked_hosts": list(yt.get("blockedHosts") or []),
            "blocked_path_rules": [
                {"reason": p.get("reason"), "action": p.get("action")}
                for p in (yt.get("blockedPathRegexes") or [])
            ],
            "always_blocked_count": len(blocked_terms),
            "always_blocked_sample": blocked_terms[:12],
            "educational_terms_count": len(edu_terms),
            "educational_terms_sample": edu_terms[:14],
            "educational_channels_count": len(edu_channels),
            "educational_channels_sample": edu_channels[:12],
        },
        "default_allowed_sites": list(data.get("allowedSites") or []),
    }


@router.get("/sl/admin/tamper-logs")
async def admin_tamper_logs(
    limit: int = 200,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(SLTamperLog).order_by(SLTamperLog.received_at.desc()).limit(min(max(limit, 1), 500))
        )
    ).scalars().all()
    devices = {d.id: d for d in (await db.execute(select(SLDevice))).scalars().all()}
    return {
        "logs": [
            {
                "id": str(r.id),
                "device_id": str(r.device_id),
                "hostname": devices[r.device_id].hostname if r.device_id in devices else "",
                "kind": r.kind,
                "detail": r.detail,
                "occurred_at": _iso(r.occurred_at),
                "received_at": _iso(r.received_at),
            }
            for r in rows
        ]
    }


async def _recording_stats(db: AsyncSession):
    return (
        select(
            SLRecordingFrame.session_id.label("session_id"),
            func.count(SLRecordingFrame.id).label("frames_archived"),
            func.min(SLRecordingFrame.captured_at).label("first_frame_at"),
            func.max(SLRecordingFrame.captured_at).label("last_frame_at"),
            func.coalesce(func.sum(SLRecordingFrame.size_bytes), 0).label("size_bytes"),
        )
        .group_by(SLRecordingFrame.session_id)
        .subquery()
    )


def _recording_summary(
    session: SLMonitoringSession,
    device: SLDevice | None,
    user: SLUser | None,
    frames_archived: int,
    first_frame_at: datetime | None,
    last_frame_at: datetime | None,
    size_bytes: int,
) -> dict:
    duration = 0
    if first_frame_at and last_frame_at:
        duration = max(0, int((last_frame_at - first_frame_at).total_seconds()))
    return {
        "id": str(session.id),
        "session_id": str(session.id),
        "device_id": str(session.device_id),
        "hostname": device.hostname if device else "",
        "device_uid": device.device_uid if device else "",
        "device_status": device.status if device else "",
        "user_email": user.email if user else "",
        "user_name": user.full_name if user else "",
        "status": "LIVE" if session.is_active else "ENDED",
        "is_active": bool(session.is_active),
        "stream_status": session.stream_status,
        "started_by": session.started_by,
        "started_at": _iso(session.started_at),
        "ended_at": _iso(session.ended_at),
        "frames_archived": int(frames_archived or 0),
        "frames_received": int(session.frames_received or 0),
        "first_frame_at": _iso(first_frame_at),
        "last_frame_at": _iso(last_frame_at),
        "duration_seconds": duration,
        "size_kb": int((int(size_bytes or 0) * 3 // 4) // 1024),
    }


@router.get("/sl/admin/monitoring/sessions")
async def admin_monitoring_sessions(
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    stats = await _recording_stats(db)
    rows = (
        await db.execute(
            select(
                SLMonitoringSession,
                func.coalesce(stats.c.frames_archived, 0),
                stats.c.first_frame_at,
                stats.c.last_frame_at,
                func.coalesce(stats.c.size_bytes, 0),
            )
            .outerjoin(stats, stats.c.session_id == SLMonitoringSession.id)
            .order_by(SLMonitoringSession.started_at.desc())
            .limit(100)
        )
    ).all()
    devices = {d.id: d for d in (await db.execute(select(SLDevice))).scalars().all()}
    users = {u.id: u for u in (await db.execute(select(SLUser))).scalars().all()}
    return {
        "sessions": [
            _recording_summary(
                r[0],
                devices.get(r[0].device_id),
                users.get(r[0].user_id),
                r[1],
                r[2],
                r[3],
                r[4],
            )
            for r in rows
        ]
    }


# ------------------------------------------------ recording archive & replay

@router.get("/sl/admin/recordings")
async def admin_recordings(
    limit: int = 100,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    """List recorded monitoring sessions that have archived frames."""
    stats = await _recording_stats(db)
    rows = (
        await db.execute(
            select(
                SLMonitoringSession,
                stats.c.frames_archived,
                stats.c.first_frame_at,
                stats.c.last_frame_at,
                stats.c.size_bytes,
            )
            .join(stats, stats.c.session_id == SLMonitoringSession.id)
            .order_by(SLMonitoringSession.started_at.desc())
            .limit(min(max(limit, 1), 200))
        )
    ).all()
    devices = {d.id: d for d in (await db.execute(select(SLDevice))).scalars().all()}
    users = {u.id: u for u in (await db.execute(select(SLUser))).scalars().all()}
    recordings = [
        _recording_summary(
            r[0], devices.get(r[0].device_id), users.get(r[0].user_id), r[1], r[2], r[3], r[4]
        )
        for r in rows
    ]
    return {"recordings": recordings, "count": len(recordings)}


async def _recording_session(db: AsyncSession, session_id: str) -> SLMonitoringSession:
    sid = _uuid(session_id, "Recording")
    session = await db.get(SLMonitoringSession, sid)
    if session is None:
        raise HTTPException(status_code=404, detail="Recording session not found")
    return session


@router.get("/sl/admin/recordings/{session_id}")
async def admin_recording_detail(
    session_id: str,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    """Recording metadata + ordered frame timeline (no image bytes)."""
    session = await _recording_session(db, session_id)
    device = await db.get(SLDevice, session.device_id)
    user = await db.get(SLUser, session.user_id) if session.user_id else None
    frames = (
        await db.execute(
            select(SLRecordingFrame)
            .where(SLRecordingFrame.session_id == session.id)
            .order_by(SLRecordingFrame.captured_at.asc(), SLRecordingFrame.id.asc())
        )
    ).scalars().all()
    total_size = sum(int(f.size_bytes or 0) for f in frames)
    first_at = frames[0].captured_at if frames else None
    last_at = frames[-1].captured_at if frames else None
    summary = _recording_summary(session, device, user, len(frames), first_at, last_at, total_size)
    timeline = []
    for idx, f in enumerate(frames):
        # Relative playback offset in milliseconds so the replayer can keep the
        # real capture timing (e.g. 2000 ms between frames).
        offset_ms = 0
        if frames and frames[0].captured_at is not None and f.captured_at is not None:
            offset_ms = max(0, int((f.captured_at - frames[0].captured_at).total_seconds() * 1000))
        timeline.append(
            {
                "index": idx,
                "captured_at": _iso(f.captured_at),
                "offset_ms": offset_ms,
                "source": f.source,
                "size_bytes": int(f.size_bytes or 0),
            }
        )
    return {
        "recording": summary,
        "frames": timeline,
        "total": len(timeline),
    }


@router.get("/sl/admin/recordings/{session_id}/frames")
async def admin_recording_frames(
    session_id: str,
    offset: int = 0,
    limit: int = 50,
    include_images: bool = False,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    """Paged frames of a recording. Set include_images=true for base64 JPEGs."""
    session = await _recording_session(db, session_id)
    frames = (
        await db.execute(
            select(SLRecordingFrame)
            .where(SLRecordingFrame.session_id == session.id)
            .order_by(SLRecordingFrame.captured_at.asc(), SLRecordingFrame.id.asc())
        )
    ).scalars().all()
    start = max(0, offset)
    end = start + min(max(limit, 1), 500)
    page = frames[start:end]
    out = []
    for idx, f in enumerate(page, start=start):
        item = {
            "index": idx,
            "captured_at": _iso(f.captured_at),
            "source": f.source,
            "size_bytes": int(f.size_bytes or 0),
        }
        if include_images:
            item["image_base64"] = f.image_b64
        out.append(item)
    return {"session_id": str(session.id), "offset": start, "limit": len(out), "total": len(frames), "frames": out}


@router.get("/sl/admin/recordings/{session_id}/frames/{index}")
async def admin_recording_frame(
    session_id: str,
    index: int,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    """Fetch one archived frame (JPEG base64) by 0-based index."""
    session = await _recording_session(db, session_id)
    if index < 0:
        raise HTTPException(status_code=404, detail="Frame not found")
    frame = (
        await db.execute(
            select(SLRecordingFrame)
            .where(SLRecordingFrame.session_id == session.id)
            .order_by(SLRecordingFrame.captured_at.asc(), SLRecordingFrame.id.asc())
            .offset(index)
            .limit(1)
        )
    ).scalars().first()
    if frame is None:
        raise HTTPException(status_code=404, detail="Frame not found")
    return {
        "session_id": str(session.id),
        "index": index,
        "captured_at": _iso(frame.captured_at),
        "source": frame.source,
        "size_bytes": int(frame.size_bytes or 0),
        "image_base64": frame.image_b64,
    }


@router.delete("/sl/admin/recordings/{session_id}")
async def admin_recording_delete(
    session_id: str,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    """Delete a recorded session archive (frames + session row)."""
    session = await _recording_session(db, session_id)
    removed = int((
        await db.execute(
            select(func.count(SLRecordingFrame.id)).where(SLRecordingFrame.session_id == session.id)
        )
    ).scalar_one() or 0)
    await db.execute(delete(SLRecordingFrame).where(SLRecordingFrame.session_id == session.id))
    await db.delete(session)
    _audit(
        db,
        "recording.deleted",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="recording",
        target_id=str(session_id),
        detail={"frames_removed": removed},
        ip=_client_ip(request),
    )
    await db.commit()
    return {"ok": True, "frames_removed": removed}


@router.get("/sl/admin/monitoring/{device_id}/frame")
async def admin_monitoring_frame(
    device_id: str,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    device = await _admin_device(db, device_id)
    session = (
        await db.execute(
            select(SLMonitoringSession)
            .where(SLMonitoringSession.device_id == device.id)
            .order_by(SLMonitoringSession.started_at.desc())
        )
    ).scalars().first()
    if session is None or not session.latest_frame_b64:
        return {"frame": None, "captured_at": None, "status": session.stream_status if session else "OFFLINE"}
    return {
        "frame": session.latest_frame_b64,
        "captured_at": _iso(session.last_frame_at),
        "status": session.stream_status,
        "is_active": bool(session.is_active),
    }


@router.get("/sl/admin/plans")
async def admin_list_plans(
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(SLSubscriptionPlan).order_by(SLSubscriptionPlan.sort_order.asc(), SLSubscriptionPlan.created_at.asc())
        )
    ).scalars().all()
    return {"plans": [_plan_json(p) for p in rows]}


@router.post("/sl/admin/plans", status_code=201)
async def admin_create_plan(
    body: PlanRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    plan = SLSubscriptionPlan(
        name=body.name.strip(),
        description=body.description.strip(),
        duration_days=int(body.duration_days),
        price_ngn=Decimal(str(body.price_ngn)),
        trial_days=int(body.trial_days),
        grace_days=int(body.grace_days),
        is_active=bool(body.is_active),
        sort_order=int(body.sort_order),
    )
    db.add(plan)
    await db.flush()
    _audit(
        db,
        "plan.created",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="plan",
        target_id=str(plan.id),
        detail=_plan_json(plan),
        ip=_client_ip(request),
    )
    await db.commit()
    return _plan_json(plan)


@router.put("/sl/admin/plans/{plan_id}")
async def admin_update_plan(
    plan_id: str,
    body: PlanUpdate,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    plan = (
        await db.execute(select(SLSubscriptionPlan).where(SLSubscriptionPlan.id == _uuid(plan_id, "Plan")))
    ).scalar_one_or_none()
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found")
    updates = body.model_dump(exclude_unset=True)
    if "name" in updates and updates["name"]:
        plan.name = str(updates["name"]).strip()
    if "description" in updates and updates["description"] is not None:
        plan.description = str(updates["description"]).strip()
    if "duration_days" in updates and updates["duration_days"] is not None:
        plan.duration_days = int(updates["duration_days"])
    if "price_ngn" in updates and updates["price_ngn"] is not None:
        plan.price_ngn = Decimal(str(updates["price_ngn"]))
    if "trial_days" in updates and updates["trial_days"] is not None:
        plan.trial_days = int(updates["trial_days"])
    if "grace_days" in updates and updates["grace_days"] is not None:
        plan.grace_days = int(updates["grace_days"])
    if "is_active" in updates and updates["is_active"] is not None:
        plan.is_active = bool(updates["is_active"])
    if "sort_order" in updates and updates["sort_order"] is not None:
        plan.sort_order = int(updates["sort_order"])
    plan.updated_at = _now()
    _audit(
        db,
        "plan.updated",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="plan",
        target_id=str(plan.id),
        detail=_plan_json(plan),
        ip=_client_ip(request),
    )
    await db.commit()
    return _plan_json(plan)


@router.delete("/sl/admin/plans/{plan_id}")
async def admin_deactivate_plan(
    plan_id: str,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    plan = (
        await db.execute(select(SLSubscriptionPlan).where(SLSubscriptionPlan.id == _uuid(plan_id, "Plan")))
    ).scalar_one_or_none()
    if plan is None:
        raise HTTPException(status_code=404, detail="Plan not found")
    plan.is_active = False
    plan.updated_at = _now()
    _audit(
        db,
        "plan.deactivated",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="plan",
        target_id=str(plan.id),
        ip=_client_ip(request),
    )
    await db.commit()
    return {"ok": True}


@router.get("/sl/admin/transactions")
async def admin_transactions(
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    payments = (
        await db.execute(select(SLPayment).order_by(SLPayment.created_at.desc()).limit(300))
    ).scalars().all()
    users = {u.id: u for u in (await db.execute(select(SLUser))).scalars().all()}
    plans = {p.id: p for p in (await db.execute(select(SLSubscriptionPlan))).scalars().all()}
    devices = {d.id: d for d in (await db.execute(select(SLDevice))).scalars().all()}
    out = []
    for payment in payments:
        item = _payment_json(payment)
        user = users.get(payment.user_id)
        plan = plans.get(payment.plan_id)
        device = devices.get(payment.device_id)
        item.update(
            {
                "user_email": user.email if user else None,
                "user_name": user.full_name if user else None,
                "plan_name": plan.name if plan else None,
                "device_hostname": device.hostname if device else None,
            }
        )
        out.append(item)
    return {"transactions": out}


@router.post("/sl/admin/subscriptions/{device_id}/grant")
async def admin_grant_subscription(
    device_id: str,
    body: GrantRequest,
    request: Request,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    device = await _admin_device(db, device_id)
    plan: SLSubscriptionPlan | None = None
    if body.plan_id:
        plan = await _active_plan(db, _uuid(body.plan_id, "Plan"))
    days = int(body.days or 0) or (int(plan.duration_days) if plan is not None else 30)
    now = _now()
    base = device.subscription_expires_at if (device.subscription_expires_at and device.subscription_expires_at > now) else now
    device.subscription_expires_at = base + timedelta(days=days)
    device.subscription_status = "ACTIVE_SUBSCRIPTION"
    if plan is not None:
        device.subscription_plan_id = plan.id
    await _bump_policy(device)
    _audit(
        db,
        "subscription.granted",
        actor_type="admin",
        actor_id=str(admin.id),
        target_type="device",
        target_id=str(device.id),
        detail={"days": days, "plan": plan.name if plan else body.plan_id, "note": body.note[:300]},
        ip=_client_ip(request),
    )
    await db.commit()
    receipt = sign_subscription_receipt(
        str(device.id),
        plan.name if plan else f"{days}-day grant",
        "ADMIN-GRANT",
        device.subscription_expires_at,
    )
    return {"device": _device_json(device), "receipt": receipt}


@router.get("/sl/admin/audit-logs")
async def admin_audit_logs(
    limit: int = 200,
    admin: SLUser = Depends(get_current_sl_admin),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(SLAuditLog).order_by(SLAuditLog.created_at.desc()).limit(min(max(limit, 1), 500))
        )
    ).scalars().all()
    return {
        "logs": [
            {
                "id": str(r.id),
                "actor_type": r.actor_type,
                "actor_id": r.actor_id,
                "action": r.action,
                "target_type": r.target_type,
                "target_id": r.target_id,
                "ip_address": r.ip_address,
                "detail": r.detail or {},
                "created_at": _iso(r.created_at),
            }
            for r in rows
        ]
    }
