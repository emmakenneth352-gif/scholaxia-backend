"""Safe Learners Admin Control API.

This is the control plane the Safe Learners Admin Dashboard calls. It sits on
top of the Windows device plane (``app.routers.devices``) and the school layer
(``app.routers.safe_learners``) and adds the pieces the dashboard needs:

* admin-set subscription pricing, read by the desktop Subscription screen;
* pairing-code validation used by the This PC > Activation screen;
* a temporary unlock ticket for a single computer;
* guard/policy settings (offline grace, screenshot sensitivity, PIN policy);
* browser / allowed-app / study-schedule rules stored once per school;
* one dashboard snapshot for the Overview, Devices and Reports pages;
* a relay socket that streams live frames and receives tamper alerts.

The routes the desktop already used keep working. These paths are mounted at
``/api`` (no ``/v1``) so the guard and the dashboard can use the exact paths
agreed in the product spec, while ``/api/v1/devices/...`` stays untouched.
"""

import asyncio
import hashlib
import json
import secrets
from datetime import datetime, timedelta
from typing import Dict, Set
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.database import get_db
from app.core.deps import get_current_user, require_school_staff
from app.core.security import _role_str, decode_token
from app.core.device_auth import (
    get_device,
    hash_device_token,
    new_device_token,
    require_same_device,
)
from app.core.device_tickets import new_recovery_secret
from app.core.device_tickets import sign_ticket
from app.models.device import DevicePairingCode, EnrolledDevice
from app.models.payment import Payment
from app.models.platform_setting import PlatformSetting
from app.models.school_campus import SchoolCampus
from app.models.safe_learners import (
    SafeLearnerAssignment,
    SafeLearnerIncident,
    SafeLearnerStudent,
)
from app.models.user import StudentProfile, User
from app.routers.devices import (
    PAIRING_CODE_TTL,
    _api_base,
    _bump_policy,
    _default_policy,
    _next_device_code,
    _policy_payload,
    _queue_command,
    _sockets,
)
from app.services.platform_settings import get_values, set_values

router = APIRouter(tags=["Safe Learners Admin"])

PRICING_KEY = "safe_learners_pricing"
PIN_KEY = "safe_learners_activation_pins"
GUARD_SETTINGS_KEY = "safe_learners_guard_settings"
RULES_KEY = "safe_learners_rules"

DEFAULT_PRICING = [
    {
        "id": "monthly",
        "name": "Monthly Student Plan",
        "price": 1500,
        "duration_days": 30,
        "description": "One computer, full guard and study browser, billed every month.",
        "is_active": True,
    },
    {
        "id": "termly",
        "name": "Termly Student Plan",
        "price": 4000,
        "duration_days": 90,
        "description": "One school term (about three months) for one computer.",
        "is_active": True,
    },
    {
        "id": "annual",
        "name": "Annual Student Plan",
        "price": 14000,
        "duration_days": 365,
        "description": "Twelve months for one computer, paid once.",
        "is_active": True,
    },
    {
        "id": "school",
        "name": "Bulk School License",
        "price": 250000,
        "duration_days": 90,
        "description": "Whole school, up to 100 computers, one term.",
        "is_active": True,
    },
]

DEFAULT_GUARD_SETTINGS = {
    "offline_grace_hours": 72,
    "tamper_screenshot_sensitivity": "medium",
    "master_pin_policy": "school_admin",
    "unlock_ticket_minutes": 30,
    "screenshot_retention_days": 30,
}

DEFAULT_RULES = {
    "browser": {
        "whitelist": [
            "khanacademy.org",
            "scholaxia.com",
            "classroom.google.com",
            "wikipedia.org",
        ],
        "block_external_links": True,
        "block_downloads": True,
        "disable_devtools": True,
        "youtube_embed_only": True,
    },
    "allowed_apps": [
        "C:/Windows/System32/calc.exe",
        "C:/Program Files/Adobe/Acrobat DC/Acrobat/Acrobat.exe",
        "C:/Program Files/Safe Learners/SafeLearnersBrowser.exe",
    ],
    "schedule": {
        "timezone": "Africa/Lagos",
        "days": {
            "mon": [["08:00", "16:00"]],
            "tue": [["08:00", "16:00"]],
            "wed": [["08:00", "16:00"]],
            "thu": [["08:00", "16:00"]],
            "fri": [["08:00", "16:00"]],
            "sat": [],
            "sun": [],
        },
        "evening_homework": ["19:00", "21:00"],
    },
}

# Live monitoring relay: admin viewers per device, and the devices publishing.
_monitor_viewers: Dict[str, Set[WebSocket]] = {}
_monitor_publishers: Dict[str, Set[WebSocket]] = {}


# --------------------------------------------------------------------- helpers


def _now() -> datetime:
    return datetime.utcnow()


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() + "Z" if value else None


def _scope(current_user: dict) -> str | None:
    """School id for the caller. A main admin gets ``None`` = every school."""
    return str(current_user.get("school_id") or "").strip() or None


async def _setting(db: AsyncSession, key: str) -> dict | list | None:
    row = (
        await db.execute(select(PlatformSetting).where(PlatformSetting.key == key))
    ).scalar_one_or_none()
    if row is None or not row.value:
        return None
    try:
        return json.loads(row.value)
    except (TypeError, ValueError):
        return None


async def _save_setting(db: AsyncSession, key: str, value) -> None:
    row = (
        await db.execute(select(PlatformSetting).where(PlatformSetting.key == key))
    ).scalar_one_or_none()
    text = json.dumps(value)
    if row is None:
        db.add(PlatformSetting(key=key, value=text))
    else:
        row.value = text
    await db.commit()


def _rules_key_for_school(school_id: str | None) -> str:
    school = str(school_id or "").strip()
    return f"{RULES_KEY}:{school}" if school else RULES_KEY


def _clean_domains(values) -> list[str]:
    """Normalises the admin whitelist: bare host names, no scheme or path."""
    out: list[str] = []
    seen = set()
    for raw in values if isinstance(values, (list, tuple)) else []:
        value = str(raw or "").strip().lower()
        value = value.replace("https://", "").replace("http://", "").split("/")[0]
        value = value.split(":")[0].strip(". ")
        if not value or len(value) > 160:
            continue
        if not all(ch.isalnum() or ch in ".-*" for ch in value):
            continue
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out[:200]


def _clean_home_url(value) -> str:
    url = str(value or "").strip()
    if not url:
        return ""
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    try:
        parsed = urlsplit(url)
    except ValueError:
        return ""
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    return url[:400]


def _rules_study_payload(rules) -> dict:
    """The study browser settings the Agent uses, built from the admin's rules."""
    base = rules if isinstance(rules, dict) and rules else DEFAULT_RULES
    browser = base.get("browser") if isinstance(base.get("browser"), dict) else {}
    return {
        "allowed_domains": _clean_domains(
            browser.get("whitelist") or browser.get("allowed_domains") or []
        ),
        "home_url": _clean_home_url(
            browser.get("home_url") or browser.get("homeUrl") or browser.get("start_url") or ""
        ),
        "block_external_links": bool(browser.get("block_external_links", True)),
        "block_downloads": bool(browser.get("block_downloads", True)),
        "disable_devtools": bool(browser.get("disable_devtools", True)),
        "youtube_embed_only": bool(browser.get("youtube_embed_only", True)),
    }


async def _study_for_school(db: AsyncSession, school_id: str | None) -> dict:
    rules = await _setting(db, _rules_key_for_school(school_id))
    if not isinstance(rules, dict):
        # Rules saved before they were kept per school.
        fallback = await _setting(db, RULES_KEY)
        if isinstance(fallback, dict):
            rules = fallback
    return _rules_study_payload(rules)


def _apply_study_to_policy(policy: dict, study: dict) -> dict:
    """Put the school's Browser & App Rules into a guard policy.

    No portal URL is ever added here. When the admin has not set a start page
    or a whitelist, the study browser shows its own start page instead.
    """
    out = dict(policy or {})
    browser = dict(out.get("browser") or {})
    browser["mode"] = "STRICT_ALLOWLIST"
    browser["safeSearch"] = True
    browser["allowedDomains"] = list(study.get("allowed_domains") or [])
    browser["homeUrl"] = study.get("home_url") or ""
    if "blockedKeywords" not in browser:
        browser["blockedKeywords"] = list(_default_policy()["browser"]["blockedKeywords"])
    out["browser"] = browser
    return out


def _device_status(device: EnrolledDevice) -> str:
    if str(device.id) in _sockets:
        return "Protected"
    if device.last_seen_at and (_now() - device.last_seen_at) < timedelta(minutes=10):
        return "Protected"
    if device.last_seen_at is None:
        return "Service Missing"
    return "Offline"


ACTIVATION_STATUSES = {
    "PENDING_ACTIVATION",
    "AWAITING_ADMIN_APPROVAL",
    "ACTIVE",
    "DEACTIVATED",
}


def _activation_status(device: EnrolledDevice | None) -> str:
    """Two-step activation state: code accepted, then admin approval."""
    if device is None:
        return "PENDING_ACTIVATION"
    policy = device.policy if isinstance(device.policy, dict) else {}
    status = str(policy.get("activation_status") or "").strip().upper()
    if status in ACTIVATION_STATUSES:
        return status
    # Devices enrolled before the approval step existed are already locked in.
    return "ACTIVE" if str(device.state or "").upper() == "LOCKED" else "PENDING_ACTIVATION"


def _device_monitored(device: EnrolledDevice | None) -> bool:
    if device is None:
        return False
    policy = device.policy if isinstance(device.policy, dict) else {}
    return bool(policy.get("active_monitoring"))


async def _scoped_device(db: AsyncSession, device_id: str, current_user: dict) -> EnrolledDevice:
    from uuid import UUID as _UUID

    try:
        parsed = _UUID(str(device_id))
    except ValueError:
        raise HTTPException(status_code=404, detail="Device not found")
    device = await db.get(EnrolledDevice, parsed)
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")
    school = _scope(current_user)
    if school is not None and str(device.school_id) != school:
        raise HTTPException(status_code=404, detail="Device not found")
    return device


def _student_name_map(assignments, students) -> Dict[str, SafeLearnerStudent]:
    names = {str(row.id): row for row in students}
    out = {}
    for link in assignments:
        student = names.get(str(link.student_id))
        if student is not None:
            out[str(link.device_id)] = student
    return out


# --------------------------------------------------------------------- pricing


@router.get("/config/pricing")
async def get_pricing(db: AsyncSession = Depends(get_db)):
    """Current plans and prices. The desktop app reads this, so no login."""
    stored = await _setting(db, PRICING_KEY)
    plans = [dict(plan) for plan in (stored if isinstance(stored, list) and stored else DEFAULT_PRICING)]
    # The desktop Subscription screen and the membership service both read
    # ``membership_monthly_price``; keep the monthly plan on that one number.
    values = await get_values(db)
    monthly_price = int(float(values.get("membership_monthly_price", 0)))
    for plan in plans:
        if plan.get("id") == "monthly" and monthly_price:
            plan["price"] = monthly_price
    return {"currency": "NGN", "plans": plans, "updated_at": _iso(_now())}


@router.put("/config/pricing")
async def update_pricing(
    body: dict,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    plans = body.get("plans")
    if not isinstance(plans, list) or not plans:
        raise HTTPException(status_code=400, detail="Send a list of plans")
    cleaned = []
    for plan in plans:
        try:
            price = int(float(plan.get("price")))
            days = int(plan.get("duration_days") or 30)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="Each plan needs a number price and duration")
        name = str(plan.get("name") or "").strip()
        if not name:
            raise HTTPException(status_code=400, detail="Each plan needs a name")
        cleaned.append(
            {
                "id": str(plan.get("id") or secrets.token_hex(4)),
                "name": name[:120],
                "price": max(price, 0),
                "duration_days": max(days, 1),
                "description": str(plan.get("description") or "")[:300],
                "is_active": bool(plan.get("is_active", True)),
            }
        )
    await _save_setting(db, PRICING_KEY, cleaned)
    monthly = next((plan for plan in cleaned if plan.get("id") == "monthly"), None)
    if monthly is not None:
        await set_values(db, {"membership_monthly_price": monthly["price"]})
        await db.commit()
    return {"ok": True, "plans": cleaned}


# -------------------------------------------------------------------- pairing


class PairIn(BaseModel):
    pairing_code: str = Field(min_length=4, max_length=8)
    device_id: str | None = Field(default=None, max_length=120)
    display_name: str | None = Field(default=None, max_length=120)


@router.post("/devices/pair")
async def pair_device(body: PairIn, db: AsyncSession = Depends(get_db)):
    """Check a pairing code and bind the computer to the school.

    The code is single use. A real enrolment still calls
    ``POST /api/v1/devices/enroll`` for the device token; this route is what
    the Activation screen uses to show the school name and mark the code used.
    """
    code = "".join(ch for ch in str(body.pairing_code) if ch.isdigit())
    row = (
        await db.execute(select(DevicePairingCode).where(DevicePairingCode.code == code))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=404, detail="That pairing code is not valid")
    if row.used_at is not None:
        raise HTTPException(status_code=409, detail="That pairing code was already used")
    if row.expires_at < _now():
        raise HTTPException(status_code=410, detail="That pairing code has expired")

    device = None
    if body.device_id:
        device = (
            await db.execute(
                select(EnrolledDevice).where(
                    EnrolledDevice.hardware_uuid == body.device_id,
                    EnrolledDevice.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()

    row.used_at = _now()
    row.device_id = device.id if device is not None else None
    await db.commit()
    return {
        "ok": True,
        "school_id": row.school_id,
        "device_id": str(row.device_id) if row.device_id else None,
        "paired_at": _iso(row.used_at),
    }


# ---------------------------------------------------------- admin signup


class AdminSignupIn(BaseModel):
    school_name: str = Field(min_length=2, max_length=255)
    full_name: str = Field(min_length=2, max_length=255)
    email: str = Field(min_length=5, max_length=255)
    password: str = Field(min_length=8, max_length=128)


@router.post("/safe-learners/admin-signup", status_code=201)
async def create_school_admin(body: AdminSignupIn, db: AsyncSession = Depends(get_db)):
    """Create a school and its admin in one step, then sign the admin in.

    The dashboard uses this so a new school can start without waiting for an
    email code. The school is approved at once, because the person who fills
    the form becomes its admin.
    """
    from app.core.security import hash_password, issue_auth_tokens
    from app.models.user import User, UserRole

    email = body.email.strip().lower()
    if "@" not in email or email.endswith("@"):
        raise HTTPException(status_code=400, detail="Enter a valid email address")

    existing = (
        await db.execute(select(User).where(func.lower(User.email) == email))
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="That email already has an account. Sign in instead.")

    campus = SchoolCampus(
        name=body.school_name.strip()[:255],
        code="SCH-" + secrets.token_hex(3).upper(),
        contact_email=email,
        approval_status="approved",
        approved_at=_now(),
        is_active=True,
    )
    db.add(campus)
    await db.flush()

    user = User(
        email=email,
        hashed_password=hash_password(body.password),
        full_name=body.full_name.strip()[:255],
        role=UserRole.school_admin,
        is_verified=True,
        is_active=True,
        school_id=campus.id,
    )
    db.add(user)
    await db.commit()

    access_token, refresh_token = await issue_auth_tokens(db, user)
    return {
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "role": "school_admin",
        "user": {
            "id": str(user.id),
            "email": user.email,
            "full_name": user.full_name,
            "role": "school_admin",
            "school_id": str(campus.id),
            "school_name": campus.name,
        },
    }


# ------------------------------------------------------------- activation PIN


class PinIn(BaseModel):
    pin: str = Field(min_length=6, max_length=6)


def _pin_hash(pin: str, salt: str) -> str:
    return hashlib.sha256((salt + pin).encode("utf-8")).hexdigest()


def _valid_pin(pin: str) -> str:
    value = "".join(ch for ch in str(pin or "") if ch.isdigit())
    if len(value) != 6 or value != str(pin or "").strip():
        raise HTTPException(status_code=400, detail="The activation PIN must be exactly 6 digits")
    return value


async def _school_name(db: AsyncSession, school_id: str) -> str | None:
    return (
        await db.execute(select(SchoolCampus.name).where(SchoolCampus.id == str(school_id)))
    ).scalar_one_or_none()


async def _pin_records(db: AsyncSession) -> dict:
    stored = await _setting(db, PIN_KEY)
    return stored if isinstance(stored, dict) else {}


@router.get("/safe-learners/activation-pin")
async def get_activation_pin(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Does this school have an activation PIN yet, and how many PCs use it?"""
    school = _scope(current_user)
    if school is None:
        raise HTTPException(status_code=400, detail="Sign in with a school admin account.")
    records = await _pin_records(db)
    record = records.get(school) or {}
    device_count = int(
        (
            await db.execute(
                select(func.count(EnrolledDevice.id)).where(
                    EnrolledDevice.school_id == school, EnrolledDevice.is_active.is_(True)
                )
            )
        ).scalar_one()
    )
    return {
        "has_pin": bool(record.get("hash")),
        "school_id": school,
        "school_name": await _school_name(db, school),
        "devices": device_count,
        "updated_at": record.get("updated_at"),
    }


@router.post("/safe-learners/activation-pin")
async def set_activation_pin(
    body: PinIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Create or change the 6-digit PIN that activates this school's computers."""
    school = _scope(current_user)
    if school is None:
        raise HTTPException(status_code=400, detail="Sign in with a school admin account.")
    pin = _valid_pin(body.pin)
    salt = secrets.token_hex(8)
    digest = _pin_hash(pin, salt)

    records = await _pin_records(db)
    for other_school, record in records.items():
        if other_school == school or not isinstance(record, dict):
            continue
        if record.get("salt") and record.get("hash") == _pin_hash(pin, record["salt"]):
            raise HTTPException(status_code=409, detail="That PIN is used by another school. Pick a different one.")

    records[school] = {"salt": salt, "hash": digest, "updated_at": _iso(_now())}
    await _save_setting(db, PIN_KEY, records)
    return {"ok": True, "has_pin": True, "school_id": school}


# ---------------------------------------------------------------- students

STUDENT_CODES_KEY = "safe_learners_student_codes"
STUDENT_CODE_TTL = timedelta(hours=24)
ALLOW_KEY = "safe_learners_student_allow"


class AllowIn(BaseModel):
    allowed: bool = True


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


@router.post("/safe-learners/change-password")
async def change_admin_password(
    body: ChangePasswordIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Change the signed-in admin's password. No email code is needed."""
    from uuid import UUID as _UUID

    from app.core.security import hash_password, verify_password

    user = await db.get(User, _UUID(str(current_user.get("sub"))))
    if user is None:
        raise HTTPException(status_code=404, detail="Account not found")
    if not verify_password(body.current_password, user.hashed_password or ""):
        raise HTTPException(status_code=400, detail="The current password is not correct.")
    user.hashed_password = hash_password(body.new_password)
    await db.commit()
    return {"ok": True, "message": "Password changed. Use the new password next time."}


class StudentIn(BaseModel):
    full_name: str = Field(min_length=2, max_length=160)
    class_name: str | None = Field(default=None, max_length=60)
    admission_no: str | None = Field(default=None, max_length=60)
    guardian_contact: str | None = Field(default=None, max_length=120)
    email: str | None = Field(default=None, max_length=255)
    password: str | None = Field(default=None, max_length=128)


class StudentPasswordIn(BaseModel):
    password: str = Field(min_length=8, max_length=128)
    email: str | None = Field(default=None, max_length=255)


def _student_login_email(school: str, student_code: str) -> str:
    """A private address the student never needs to see or type."""
    return f"{student_code.lower()}-{str(school)[:8]}@students.safelearners.local"


def _public_student_email(value) -> str | None:
    """Hide the private placeholder address from the dashboard."""
    text = str(value or "").strip()
    if not text or text.endswith("@students.safelearners.local"):
        return None
    return text


async def _find_student_login(db: AsyncSession, school: str, student_code: str):
    from app.models.user import User

    return (
        await db.execute(
            select(User)
            .join(StudentProfile, StudentProfile.user_id == User.id)
            .where(
                StudentProfile.school_student_id == student_code,
                User.school_id == school,
            )
        )
    ).scalars().first()


async def _create_student_login(
    db: AsyncSession,
    school: str,
    student: SafeLearnerStudent,
    password: str,
    email: str | None = None,
) -> None:
    """Give the student a real Scholaxia login.

    With an email they sign in with email + password. Without one they sign in
    with their Student ID instead, and a private address is used behind it.
    """
    from app.core.security import hash_password
    from app.models.user import User, UserRole

    address = (email or "").strip().lower() or _student_login_email(school, student.student_code)
    if (email or "").strip():
        taken = (
            await db.execute(select(User).where(func.lower(User.email) == address))
        ).scalar_one_or_none()
        if taken is not None:
            # A student who signed up in the app has no school register row yet.
            # Take that account over instead of refusing the email, so one click
            # links it to this school.
            has_profile = (
                await db.execute(
                    select(StudentProfile).where(StudentProfile.user_id == taken.id)
                )
            ).scalar_one_or_none()
            on_register = False
            if has_profile is not None and getattr(has_profile, "school_student_id", None):
                linked = (
                    await db.execute(
                        select(SafeLearnerStudent).where(
                            SafeLearnerStudent.student_code == has_profile.school_student_id,
                            SafeLearnerStudent.is_active.is_(True),
                        )
                    )
                ).scalars().first()
                on_register = linked is not None
            can_adopt = (
                str(getattr(taken, "role", "")).lower().endswith("student")
                and not on_register
            )
            if can_adopt:
                taken.school_id = school
                taken.hashed_password = hash_password(password)
                taken.full_name = student.full_name
                taken.is_active = True
                taken.is_verified = True
                if has_profile is None:
                    db.add(
                        StudentProfile(
                            user_id=taken.id,
                            selected_subjects=[],
                            school_student_id=student.student_code,
                            education_level=(student.class_name or None),
                        )
                    )
                else:
                    has_profile.school_student_id = student.student_code
                    has_profile.education_level = student.class_name or None
                await db.flush()
                return
            raise HTTPException(status_code=409, detail="That email already has an account. Use another one.")

    user = User(
        email=address,
        hashed_password=hash_password(password),
        full_name=student.full_name,
        role=UserRole.student,
        is_verified=True,
        is_active=True,
        school_id=school,
    )
    db.add(user)
    await db.flush()
    db.add(
        StudentProfile(
            user_id=user.id,
            selected_subjects=[],
            school_student_id=student.student_code,
            education_level=(student.class_name or None),
        )
    )


async def _next_student_code(db: AsyncSession, school: str) -> str:
    total = int(
        (
            await db.execute(
                select(func.count(SafeLearnerStudent.id)).where(SafeLearnerStudent.school_id == school)
            )
        ).scalar_one()
    )
    for offset in range(1, 5000):
        candidate = f"STU-{total + offset:05d}"
        taken = (
            await db.execute(
                select(SafeLearnerStudent.id).where(
                    SafeLearnerStudent.school_id == school,
                    SafeLearnerStudent.student_code == candidate,
                )
            )
        ).scalar_one_or_none()
        if taken is None:
            return candidate
    raise HTTPException(status_code=503, detail="Could not allocate a student number")


def _iso_to_dt(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", ""))
    except (TypeError, ValueError):
        return None


@router.get("/safe-learners/students")
async def list_students(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """The school register plus the computer each student sits at."""
    school = _scope(current_user)
    if school is None:
        raise HTTPException(status_code=400, detail="Sign in with a school admin account.")

    students = (
        await db.execute(
            select(SafeLearnerStudent)
            .where(SafeLearnerStudent.school_id == school)
            .order_by(SafeLearnerStudent.created_at.asc())
        )
    ).scalars().all()
    devices = (
        await db.execute(
            select(EnrolledDevice).where(
                EnrolledDevice.school_id == school, EnrolledDevice.is_active.is_(True)
            )
        )
    ).scalars().all()
    assignments = (
        await db.execute(
            select(SafeLearnerAssignment).where(
                SafeLearnerAssignment.school_id == school,
                SafeLearnerAssignment.is_active.is_(True),
            )
        )
    ).scalars().all()

    device_map = {str(row.id): row for row in devices}
    by_student = {str(link.student_id): link for link in assignments}

    from app.models.user import User, UserRole

    login_rows = (
        await db.execute(
            select(StudentProfile.school_student_id, User.email)
            .join(User, User.id == StudentProfile.user_id)
            .where(User.school_id == school, User.role == UserRole.student)
        )
    ).all()
    login_ids = {row[0] for row in login_rows}
    login_emails = {row[0]: row[1] for row in login_rows}

    allow_stored = await _setting(db, ALLOW_KEY)
    allowed_ids = set(allow_stored.keys()) if isinstance(allow_stored, dict) else set()

    codes = await _setting(db, STUDENT_CODES_KEY)
    codes = codes if isinstance(codes, dict) else {}
    now = _now()
    pending = {}
    for code, info in codes.items():
        if not isinstance(info, dict) or str(info.get("school_id")) != school:
            continue
        expires = _iso_to_dt(info.get("expires_at"))
        if expires is not None and expires < now:
            continue
        pending[str(info.get("student_id"))] = code

    out = []
    for student in students:
        link = by_student.get(str(student.id))
        device = device_map.get(str(link.device_id)) if link is not None else None
        out.append(
            {
                "id": str(student.id),
                "student_code": student.student_code,
                "full_name": student.full_name,
                "class_name": student.class_name,
                "admission_no": student.admission_no,
                "guardian_contact": student.guardian_contact,
                "is_active": bool(student.is_active),
                "device_id": str(device.id) if device is not None else None,
                "device_name": device.display_name if device is not None else None,
                "device_code": device.device_code if device is not None else None,
                "guard_status": _device_status(device) if device is not None else None,
                "activation_status": _activation_status(device),
                "active_monitoring": _device_monitored(device),
                "activation_code": pending.get(str(student.id)),
                "login_id": student.student_code,
                "has_login": student.student_code in login_ids,
                "login_email": _public_student_email(login_emails.get(student.student_code)),
                "activation_allowed": str(student.id) in allowed_ids,
            }
        )

    return {
        "students": out,
        "devices": [
            {
                "id": str(device.id),
                "display_name": device.display_name,
                "device_code": device.device_code,
                "guard_status": _device_status(device),
                "activation_status": _activation_status(device),
                "active_monitoring": _device_monitored(device),
            }
            for device in devices
        ],
    }


@router.post("/safe-learners/students", status_code=201)
async def add_student(
    body: StudentIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Put one student on the school register."""
    school = _scope(current_user)
    if school is None:
        raise HTTPException(status_code=400, detail="Sign in with a school admin account.")

    password = (body.password or "").strip()
    if password and len(password) < 8:
        raise HTTPException(status_code=400, detail="The login password needs at least 8 characters")

    student = SafeLearnerStudent(
        school_id=school,
        student_code=await _next_student_code(db, school),
        full_name=body.full_name.strip()[:160],
        class_name=(body.class_name or "").strip()[:60] or None,
        admission_no=(body.admission_no or "").strip()[:60] or None,
        guardian_contact=(body.guardian_contact or "").strip()[:120] or None,
        is_active=True,
    )
    db.add(student)
    await db.flush()

    if password:
        await _create_student_login(db, school, student, password, body.email)

    await db.commit()
    return {
        "ok": True,
        "student": {
            "id": str(student.id),
            "student_code": student.student_code,
            "full_name": student.full_name,
            "class_name": student.class_name,
            "admission_no": student.admission_no,
            "device_id": None,
            "device_name": None,
            "activation_code": None,
            "has_login": bool(password),
            "login_id": student.student_code,
            "login_email": (body.email or "").strip().lower() or None,
        },
    }


@router.post("/safe-learners/students/{student_id}/password")
async def set_student_password(
    student_id: str,
    body: StudentPasswordIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Create or change the login the student uses in the Safe Learners app."""
    school = _scope(current_user)
    if school is None:
        raise HTTPException(status_code=400, detail="Sign in with a school admin account.")
    student = (
        await db.execute(
            select(SafeLearnerStudent).where(
                SafeLearnerStudent.id == str(student_id), SafeLearnerStudent.school_id == school
            )
        )
    ).scalar_one_or_none()
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found")

    password = body.password.strip()
    new_email = (body.email or "").strip().lower()
    user = await _find_student_login(db, school, student.student_code)
    if user is None:
        await _create_student_login(db, school, student, password, new_email)
    else:
        from app.core.security import hash_password

        if new_email and new_email != str(user.email or "").lower():
            from app.models.user import User as _User

            taken = (
                await db.execute(select(_User).where(func.lower(_User.email) == new_email))
            ).scalar_one_or_none()
            if taken is not None and str(taken.id) != str(user.id):
                raise HTTPException(status_code=409, detail="That email already has an account. Use another one.")
            user.email = new_email
        user.hashed_password = hash_password(password)
        user.is_active = True
        user.full_name = student.full_name
    await db.commit()
    return {
        "ok": True,
        "student_id": str(student.id),
        "login_id": student.student_code,
        "message": "Student can sign in with " + student.student_code + " and this password.",
    }


@router.post("/safe-learners/students/{student_id}/allow")
async def allow_student_activation(
    student_id: str,
    body: AllowIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Turn activation on for one student.

    When it is on, the student signs in on their computer and the app activates
    that computer by itself. No code is typed anywhere.
    """
    school = _scope(current_user)
    if school is None:
        raise HTTPException(status_code=400, detail="Sign in with a school admin account.")
    student = (
        await db.execute(
            select(SafeLearnerStudent).where(
                SafeLearnerStudent.id == str(student_id), SafeLearnerStudent.school_id == school
            )
        )
    ).scalar_one_or_none()
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found")

    stored = await _setting(db, ALLOW_KEY)
    allowed = dict(stored) if isinstance(stored, dict) else {}
    if body.allowed:
        allowed[str(student.id)] = True
    else:
        allowed.pop(str(student.id), None)
    await _save_setting(db, ALLOW_KEY, allowed)
    return {"ok": True, "student_id": str(student.id), "allowed": body.allowed}


@router.post("/safe-learners/students/{student_id}/activation-code")
async def student_activation_code(
    student_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Give this student a 6-digit code that activates a computer for them."""
    school = _scope(current_user)
    if school is None:
        raise HTTPException(status_code=400, detail="Sign in with a school admin account.")
    student = (
        await db.execute(
            select(SafeLearnerStudent).where(
                SafeLearnerStudent.id == str(student_id), SafeLearnerStudent.school_id == school
            )
        )
    ).scalar_one_or_none()
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found")

    codes = await _setting(db, STUDENT_CODES_KEY)
    codes = dict(codes) if isinstance(codes, dict) else {}
    now = _now()
    # Drop this student's old code and every expired code.
    codes = {
        code: info
        for code, info in codes.items()
        if isinstance(info, dict)
        and str(info.get("student_id")) != str(student.id)
        and (_iso_to_dt(info.get("expires_at")) or now) > now
    }
    for _ in range(40):
        code = f"{secrets.randbelow(900000) + 100000}"
        if code not in codes:
            break
    else:
        raise HTTPException(status_code=503, detail="Could not allocate an activation code")

    expires = now + STUDENT_CODE_TTL
    codes[code] = {
        "school_id": school,
        "student_id": str(student.id),
        "expires_at": _iso(expires),
    }
    await _save_setting(db, STUDENT_CODES_KEY, codes)
    return {
        "ok": True,
        "student_id": str(student.id),
        "student_name": student.full_name,
        "activation_code": code,
        "expires_at": _iso(expires),
        "instruction": (
            "Open Safe Learners on the student's computer, go to This PC, type this code in the "
            "Activation box and press Activate. The computer joins your school and this student is "
            "put on it."
        ),
    }


@router.delete("/safe-learners/students/{student_id}")
async def remove_student(
    student_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = _scope(current_user)
    if school is None:
        raise HTTPException(status_code=400, detail="Sign in with a school admin account.")
    student = (
        await db.execute(
            select(SafeLearnerStudent).where(
                SafeLearnerStudent.id == str(student_id), SafeLearnerStudent.school_id == school
            )
        )
    ).scalar_one_or_none()
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found")

    student.is_active = False
    student.updated_at = _now()
    links = (
        await db.execute(
            select(SafeLearnerAssignment).where(
                SafeLearnerAssignment.student_id == student.id,
                SafeLearnerAssignment.is_active.is_(True),
            )
        )
    ).scalars().all()
    for link in links:
        link.is_active = False
        link.ended_at = _now()
    await db.commit()
    return {"ok": True}


class AssignIn(BaseModel):
    student_id: str = Field(min_length=6, max_length=64)


@router.post("/safe-learners/devices/{device_id}/assign")
async def assign_student(
    device_id: str,
    body: AssignIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Put one student on one computer. The old links are ended, not deleted."""
    school = _scope(current_user)
    if school is None:
        raise HTTPException(status_code=400, detail="Sign in with a school admin account.")
    device = (
        await db.execute(
            select(EnrolledDevice).where(
                EnrolledDevice.id == str(device_id), EnrolledDevice.school_id == school
            )
        )
    ).scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Computer not found")
    student = (
        await db.execute(
            select(SafeLearnerStudent).where(
                SafeLearnerStudent.id == str(body.student_id), SafeLearnerStudent.school_id == school
            )
        )
    ).scalar_one_or_none()
    if student is None:
        raise HTTPException(status_code=404, detail="Student not found")

    now = _now()
    open_links = (
        await db.execute(
            select(SafeLearnerAssignment).where(
                SafeLearnerAssignment.is_active.is_(True),
                (SafeLearnerAssignment.device_id == device.id)
                | (SafeLearnerAssignment.student_id == student.id),
            )
        )
    ).scalars().all()
    for link in open_links:
        link.is_active = False
        link.ended_at = now

    db.add(
        SafeLearnerAssignment(
            school_id=school,
            student_id=student.id,
            device_id=device.id,
            context="classroom",
            assigned_by=str(current_user.get("email") or current_user.get("sub") or "admin"),
            is_active=True,
        )
    )
    await db.commit()
    return {
        "ok": True,
        "device_id": str(device.id),
        "student_id": str(student.id),
        "student_name": student.full_name,
    }


@router.post("/safe-learners/devices/{device_id}/unassign")
async def unassign_student(
    device_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = _scope(current_user)
    if school is None:
        raise HTTPException(status_code=400, detail="Sign in with a school admin account.")
    links = (
        await db.execute(
            select(SafeLearnerAssignment).where(
                SafeLearnerAssignment.device_id == str(device_id),
                SafeLearnerAssignment.school_id == school,
                SafeLearnerAssignment.is_active.is_(True),
            )
        )
    ).scalars().all()
    for link in links:
        link.is_active = False
        link.ended_at = _now()
    await db.commit()
    return {"ok": True, "ended": len(links)}


class ActivateIn(BaseModel):
    pin: str = Field(min_length=6, max_length=6)
    hardware_uuid: str = Field(min_length=4, max_length=120)
    display_name: str | None = Field(default=None, max_length=120)
    os_version: str = Field(default="", max_length=160)
    edition: str = Field(default="", max_length=60)


@router.post("/devices/activate", status_code=201)
async def activate_with_pin(
    body: ActivateIn,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Activate one computer with the school's 6-digit PIN.

    The desktop app sends the PIN the admin read out. On a match the computer is
    enrolled into that admin's school, so it appears on the admin dashboard at
    once. The device token is returned once and stored by the guard.
    """
    pin = _valid_pin(body.pin)
    records = await _pin_records(db)
    school = None
    for school_id, record in records.items():
        if isinstance(record, dict) and record.get("salt") and record.get("hash"):
            if record["hash"] == _pin_hash(pin, record["salt"]):
                school = school_id
                break

    # A student code also activates a computer, and puts that student on it.
    student_hit: dict | None = None
    if school is None:
        stored_codes = await _setting(db, STUDENT_CODES_KEY)
        if isinstance(stored_codes, dict) and pin in stored_codes:
            info = stored_codes.get(pin)
            expires = _iso_to_dt(info.get("expires_at")) if isinstance(info, dict) else None
            if isinstance(info, dict) and (expires is None or expires > _now()):
                school = str(info.get("school_id") or "") or None
                student_hit = info
    if school is None:
        raise HTTPException(status_code=404, detail="That activation PIN or student code is not correct.")

    existing = (
        await db.execute(
            select(EnrolledDevice).where(
                EnrolledDevice.hardware_uuid == body.hardware_uuid,
                EnrolledDevice.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail="This computer is already activated. Ask your admin to remove it first.")

    token = new_device_token()
    secret = new_recovery_secret()
    device = EnrolledDevice(
        school_id=school,
        display_name=(body.display_name or body.hardware_uuid)[:120],
        device_code=await _next_device_code(db, school),
        hardware_uuid=body.hardware_uuid,
        os_version=body.os_version[:160],
        edition=body.edition[:60],
        device_token_hash=hash_device_token(token),
        recovery_secret=secret,
        state="LOCKED",
        policy_version=1,
        policy=_apply_study_to_policy(_default_policy(), await _study_for_school(db, school)),
        last_seen_at=_now(),
    )
    db.add(device)
    await db.flush()

    student_name = None
    if student_hit is not None:
        student = (
            await db.execute(
                select(SafeLearnerStudent).where(
                    SafeLearnerStudent.id == str(student_hit.get("student_id")),
                    SafeLearnerStudent.school_id == school,
                )
            )
        ).scalar_one_or_none()
        if student is not None:
            student_name = student.full_name
            db.add(
                SafeLearnerAssignment(
                    school_id=school,
                    student_id=student.id,
                    device_id=device.id,
                    context="classroom",
                    assigned_by="activation code",
                    is_active=True,
                )
            )
        stored_codes = await _setting(db, STUDENT_CODES_KEY)
        if isinstance(stored_codes, dict) and pin in stored_codes:
            stored_codes.pop(pin, None)
            row = (
                await db.execute(select(PlatformSetting).where(PlatformSetting.key == STUDENT_CODES_KEY))
            ).scalar_one_or_none()
            if row is not None:
                row.value = json.dumps(stored_codes)

    await db.commit()

    return {
        "ok": True,
        "device_id": str(device.id),
        "device_code": device.device_code,
        "device_token": token,
        "totp_recovery_secret": secret,
        "school_id": school,
        "school_name": await _school_name(db, school),
        "student_name": student_name,
        "state": device.state,
        "policy_version": device.policy_version,
        "api_base_url": _api_base(request),
        "warning": "The app stores this token. Do not share it.",
    }


async def _register_student_for_login(
    db: AsyncSession,
    school: str,
    student_code: str,
    allowed_ids: set[str],
    name: str,
    email: str,
):
    """Find the register row this app login belongs to.

    A student who signed up in the app has no school yet, so the row is found
    by the student code first, then by the row the admin turned activation on
    for. That way the admin's Activate click is enough; no code is typed.
    """
    if student_code:
        row = None
        if school:
            row = (
                await db.execute(
                    select(SafeLearnerStudent).where(
                        SafeLearnerStudent.school_id == school,
                        SafeLearnerStudent.student_code == student_code,
                    )
                )
            ).scalar_one_or_none()
        if row is None:
            row = (
                await db.execute(
                    select(SafeLearnerStudent).where(
                        SafeLearnerStudent.student_code == student_code
                    )
                )
            ).scalars().first()
        if row is not None:
            return row

    rows = list(
        (
            await db.execute(
                select(SafeLearnerStudent).where(SafeLearnerStudent.is_active.is_(True))
            )
        ).scalars().all()
    )
    if not rows:
        return None

    wanted_name = (name or "").strip().lower()
    wanted_email = (email or "").strip().lower()
    allowed_rows = [row for row in rows if str(row.id) in allowed_ids]

    def named(row) -> bool:
        text = str(row.full_name or "").strip().lower()
        return bool(wanted_name) and (wanted_name in text or text in wanted_name)

    allowed_named = [row for row in allowed_rows if named(row)]
    if len(allowed_named) == 1:
        return allowed_named[0]

    named_rows = [row for row in rows if named(row)]
    if len(named_rows) == 1 and not allowed_ids:
        return named_rows[0]

    if school:
        same_school = [row for row in allowed_rows if str(row.school_id) == school]
        if len(same_school) == 1:
            return same_school[0]
    if len(allowed_rows) == 1:
        return allowed_rows[0]

    return None


class SelfActivateIn(BaseModel):
    hardware_uuid: str = Field(min_length=4, max_length=120)
    display_name: str | None = Field(default=None, max_length=120)
    os_version: str = Field(default="", max_length=160)
    edition: str = Field(default="", max_length=60)


@router.post("/devices/self-activate", status_code=201)
async def self_activate(
    body: SelfActivateIn,
    request: Request,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """A signed-in student activates this computer with no code.

    The admin turns activation on for the student in the dashboard. From then
    on the student's login on a computer activates it and links the student to
    it, so the admin sees the computer at once.
    """
    role = str(current_user.get("role") or "").lower()
    if role != "student":
        raise HTTPException(
            status_code=403, detail="Only a student account on a school can activate a computer."
        )

    from uuid import UUID as _UUID

    from app.models.user import User as _User

    user_id = str(current_user.get("sub") or "")
    school = str(current_user.get("school_id") or "").strip()
    user_row = await db.get(_User, _UUID(user_id)) if user_id else None

    profile = (
        await db.execute(
            select(StudentProfile).where(StudentProfile.user_id == user_id)
        )
    ).scalar_one_or_none()
    student_code = str(getattr(profile, "school_student_id", "") or "").strip()

    allow_stored = await _setting(db, ALLOW_KEY)
    allowed_ids = set(allow_stored.keys()) if isinstance(allow_stored, dict) else set()

    student = await _register_student_for_login(
        db,
        school,
        student_code,
        allowed_ids,
        str(getattr(user_row, "full_name", "") or ""),
        str(getattr(user_row, "email", "") or ""),
    )
    if student is None:
        raise HTTPException(
            status_code=404,
            detail=(
                "Your school does not have you on its Safe Learners register yet. "
                "Ask your admin to add you in Students & Devices."
            ),
        )

    allowed = str(student.id) in allowed_ids
    if not allowed:
        raise HTTPException(
            status_code=403,
            detail="Your school has not activated this computer yet. Ask your admin to press Activate for you.",
        )

    # The register row is the truth: tie this login to its school so the admin
    # sees the student and the computer together.
    school = str(student.school_id)
    if user_row is not None and str(getattr(user_row, "school_id", "") or "") != school:
        try:
            user_row.school_id = _UUID(school)
        except ValueError:
            pass
    if profile is None:
        db.add(
            StudentProfile(
                user_id=user_id,
                selected_subjects=[],
                school_student_id=student.student_code,
                education_level=(student.class_name or None),
            )
        )
    elif str(profile.school_student_id or "") != student.student_code:
        profile.school_student_id = student.student_code

    existing = (
        await db.execute(
            select(EnrolledDevice).where(
                EnrolledDevice.hardware_uuid == body.hardware_uuid,
                EnrolledDevice.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        link = (
            await db.execute(
                select(SafeLearnerAssignment).where(
                    SafeLearnerAssignment.device_id == existing.id,
                    SafeLearnerAssignment.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        if link is None:
            db.add(
                SafeLearnerAssignment(
                    school_id=school,
                    student_id=student.id,
                    device_id=existing.id,
                    context="classroom",
                    assigned_by="student login",
                    is_active=True,
                )
            )
        if _activation_status(existing) != "ACTIVE":
            study = await _study_for_school(db, school)
            existing.policy = _apply_study_to_policy(dict(existing.policy or {}), study)
            _bump_policy(existing, activation_status="ACTIVE", browser=existing.policy["browser"])
        await db.commit()
        return {
            "ok": True,
            "already": True,
            "status": "ACTIVE",
            "device_id": str(existing.id),
            "device_code": existing.device_code,
            "school_name": await _school_name(db, school),
            "student_name": student.full_name,
            "message": "This computer is already activated.",
        }

    token = new_device_token()
    fresh_policy = _apply_study_to_policy(_default_policy(), await _study_for_school(db, school))
    fresh_policy["activation_status"] = "ACTIVE"
    device = EnrolledDevice(
        school_id=school,
        display_name=(body.display_name or body.hardware_uuid)[:120],
        device_code=await _next_device_code(db, school),
        hardware_uuid=body.hardware_uuid,
        os_version=body.os_version[:160],
        edition=body.edition[:60],
        device_token_hash=hash_device_token(token),
        recovery_secret=new_recovery_secret(),
        state="LOCKED",
        policy_version=1,
        policy=fresh_policy,
        last_seen_at=_now(),
    )
    db.add(device)
    await db.flush()
    db.add(
        SafeLearnerAssignment(
            school_id=school,
            student_id=student.id,
            device_id=device.id,
            context="classroom",
            assigned_by="student login",
            is_active=True,
        )
    )
    await db.commit()
    return {
        "ok": True,
        "already": False,
        "status": "ACTIVE",
        "device_id": str(device.id),
        "device_code": device.device_code,
        "device_token": token,
        "school_name": await _school_name(db, school),
        "student_name": student.full_name,
        "state": device.state,
        "policy_version": device.policy_version,
        "api_base_url": _api_base(request),
    }


async def _consume_student_code(db: AsyncSession, code: str) -> None:
    stored_codes = await _setting(db, STUDENT_CODES_KEY)
    if not isinstance(stored_codes, dict) or code not in stored_codes:
        return
    stored_codes.pop(code, None)
    row = (
        await db.execute(select(PlatformSetting).where(PlatformSetting.key == STUDENT_CODES_KEY))
    ).scalar_one_or_none()
    if row is not None:
        row.value = json.dumps(stored_codes)


class ActivateCodeIn(BaseModel):
    code: str = Field(min_length=6, max_length=12)
    hardware_uuid: str = Field(min_length=4, max_length=120)
    display_name: str | None = Field(default=None, max_length=120)
    os_version: str = Field(default="", max_length=160)
    edition: str = Field(default="", max_length=60)


@router.post("/devices/activate-code", status_code=201)
async def activate_with_code(
    body: ActivateCodeIn,
    request: Request,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Step one of the two-step activation: the student types the admin's code.

    A valid code binds this login and computer to the student on the register,
    but the computer stays unlocked in ``AWAITING_ADMIN_APPROVAL`` until the
    school admin presses Approve / Activate Device in the dashboard.
    """
    from uuid import UUID as _UUID

    role = str(current_user.get("role") or "").lower()
    if role != "student":
        raise HTTPException(status_code=403, detail="Only a student account can activate a computer with a code.")

    code = "".join(ch for ch in (body.code or "") if ch.isdigit())
    stored_codes = await _setting(db, STUDENT_CODES_KEY)
    info = stored_codes.get(code) if isinstance(stored_codes, dict) else None
    expires = _iso_to_dt(info.get("expires_at")) if isinstance(info, dict) else None
    if not isinstance(info, dict) or (expires is not None and expires < _now()):
        raise HTTPException(
            status_code=404,
            detail="That activation code is not correct or has expired. Ask your school admin for a new one.",
        )

    school = str(info.get("school_id") or "").strip()
    student = (
        await db.execute(
            select(SafeLearnerStudent).where(
                SafeLearnerStudent.id == str(info.get("student_id")),
                SafeLearnerStudent.school_id == school,
                SafeLearnerStudent.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if student is None:
        raise HTTPException(
            status_code=404, detail="That activation code is no longer valid. Ask your school admin for a new one."
        )

    # The code names the student. Tie this login to that student and school so
    # the admin sees one person on the register and on the computer.
    user_id = str(current_user.get("sub") or "")
    user_row = await db.get(User, _UUID(user_id)) if user_id else None
    if user_row is not None and str(getattr(user_row, "school_id", "") or "") != school:
        try:
            user_row.school_id = _UUID(school)
        except ValueError:
            pass
    profile = (
        await db.execute(select(StudentProfile).where(StudentProfile.user_id == user_id))
    ).scalar_one_or_none()
    if profile is None:
        db.add(
            StudentProfile(
                user_id=user_id,
                selected_subjects=[],
                school_student_id=student.student_code,
                education_level=(student.class_name or None),
            )
        )
    elif str(profile.school_student_id or "") != student.student_code:
        profile.school_student_id = student.student_code

    existing = (
        await db.execute(
            select(EnrolledDevice).where(
                EnrolledDevice.hardware_uuid == body.hardware_uuid,
                EnrolledDevice.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        link = (
            await db.execute(
                select(SafeLearnerAssignment).where(
                    SafeLearnerAssignment.device_id == existing.id,
                    SafeLearnerAssignment.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
        if link is None or str(link.student_id) != str(student.id):
            raise HTTPException(
                status_code=409,
                detail="This computer is already activated for another student. Ask your school admin to remove it first.",
            )
        await _consume_student_code(db, code)
        await db.commit()
        return {
            "ok": True,
            "already": True,
            "status": _activation_status(existing),
            "device_id": str(existing.id),
            "device_code": existing.device_code,
            "school_name": await _school_name(db, school),
            "student_name": student.full_name,
            "message": "This computer is already approved for you.",
        }

    token = new_device_token()
    pending_policy = _apply_study_to_policy(_default_policy(), await _study_for_school(db, school))
    pending_policy["state"] = "unlocked"
    pending_policy["activation_status"] = "AWAITING_ADMIN_APPROVAL"
    pending_policy["active_monitoring"] = False
    device = EnrolledDevice(
        school_id=school,
        display_name=(body.display_name or body.hardware_uuid)[:120],
        device_code=await _next_device_code(db, school),
        hardware_uuid=body.hardware_uuid,
        os_version=body.os_version[:160],
        edition=body.edition[:60],
        device_token_hash=hash_device_token(token),
        recovery_secret=new_recovery_secret(),
        state="UNLOCKED",
        policy_version=1,
        policy=pending_policy,
        last_seen_at=_now(),
    )
    db.add(device)
    await db.flush()
    db.add(
        SafeLearnerAssignment(
            school_id=school,
            student_id=student.id,
            device_id=device.id,
            context="classroom",
            assigned_by="activation code",
            is_active=True,
        )
    )
    await _consume_student_code(db, code)
    await db.commit()
    return {
        "ok": True,
        "already": False,
        "status": "AWAITING_ADMIN_APPROVAL",
        "device_id": str(device.id),
        "device_code": device.device_code,
        "device_token": token,
        "school_name": await _school_name(db, school),
        "student_name": student.full_name,
        "message": "Code accepted. Waiting for your school admin to approve this computer.",
    }


@router.get("/devices/activation-status")
async def activation_status_for_student(
    hardware_uuid: str = Query(default="", max_length=120),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """What the app shows on the Activate Device screen for this login."""
    role = str(current_user.get("role") or "").lower()
    if role != "student":
        raise HTTPException(status_code=403, detail="Sign in with a student account.")

    viewer_school = str(current_user.get("school_id") or "") or None
    empty = {
        "status": "PENDING_ACTIVATION",
        "device_id": None,
        "device_code": None,
        "school_name": None,
        "student_name": None,
        "active_monitoring": False,
        "monitored": False,
        "study": await _study_for_school(db, viewer_school),
    }
    if not hardware_uuid:
        return empty

    device = (
        await db.execute(
            select(EnrolledDevice).where(
                EnrolledDevice.hardware_uuid == hardware_uuid,
                EnrolledDevice.is_active.is_(True),
            )
        )
    ).scalar_one_or_none()
    if device is None:
        return empty

    # Only the student on this computer may read its state.
    user_id = str(current_user.get("sub") or "")
    profile = (
        await db.execute(select(StudentProfile).where(StudentProfile.user_id == user_id))
    ).scalar_one_or_none()
    student_code = str(getattr(profile, "school_student_id", "") or "")
    student = None
    if student_code:
        student = (
            await db.execute(
                select(SafeLearnerStudent).where(
                    SafeLearnerStudent.school_id == device.school_id,
                    SafeLearnerStudent.student_code == student_code,
                    SafeLearnerStudent.is_active.is_(True),
                )
            )
        ).scalar_one_or_none()
    if student is None:
        return empty
    # The computer must have belonged to this student (also after a deactivation,
    # when the active link has already ended).
    owned = (
        await db.execute(
            select(SafeLearnerAssignment.id).where(
                SafeLearnerAssignment.device_id == device.id,
                SafeLearnerAssignment.student_id == student.id,
            )
        )
    ).first()
    if owned is None:
        return empty

    status = _activation_status(device)
    monitored = _device_monitored(device)
    return {
        "status": status,
        "device_id": str(device.id),
        "device_code": device.device_code,
        "school_name": await _school_name(db, device.school_id),
        "student_name": student.full_name,
        "active_monitoring": monitored,
        "monitored": monitored,
        "study": await _study_for_school(db, str(device.school_id or "")),
    }


@router.post("/safe-learners/devices/{device_id}/approve")
async def approve_device(
    device_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Step two of activation: the admin approves the pending computer.

    Only now does lockdown start. The state becomes ACTIVE and LOCK_NOW is
    queued so the guard locks the machine on its next check.
    """
    device = await _scoped_device(db, device_id, current_user)
    study = await _study_for_school(db, str(device.school_id or ""))
    policy = _apply_study_to_policy(dict(device.policy or {}), study)
    device.policy = policy
    _bump_policy(device, activation_status="ACTIVE", state="locked", browser=policy["browser"])
    device.state = "LOCKED"
    await _queue_command(db, device, "LOCK_NOW", str(current_user.get("sub") or ""))
    await db.commit()
    return {
        "ok": True,
        "device_id": str(device.id),
        "activation_status": "ACTIVE",
        "state": device.state,
        "policy_version": device.policy_version,
    }


@router.post("/safe-learners/devices/{device_id}/deactivate")
async def deactivate_device(
    device_id: str,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Deactivate one computer: unlock Windows and free the student to sign out."""
    device = await _scoped_device(db, device_id, current_user)
    _bump_policy(device, activation_status="DEACTIVATED", state="unlocked")
    device.state = "UNLOCKED"
    ticket = sign_ticket(str(device.id), device.policy_version)
    payload = {
        "ticket": ticket["ticket"],
        "expires_at": ticket["expires_at"],
        "nonce": ticket["nonce"],
    }
    await _queue_command(db, device, "UNLOCK_NOW", str(current_user.get("sub") or ""), payload)

    links = (
        await db.execute(
            select(SafeLearnerAssignment).where(
                SafeLearnerAssignment.device_id == device.id,
                SafeLearnerAssignment.is_active.is_(True),
            )
        )
    ).scalars().all()
    now = _now()
    student_ids = set()
    for link in links:
        student_ids.add(str(link.student_id))
        link.is_active = False
        link.ended_at = now

    # Deactivation turns Activate off for those students too, so the next
    # login does not lock the computer again until an admin presses Activate.
    allow_stored = await _setting(db, ALLOW_KEY)
    if isinstance(allow_stored, dict) and any(sid in allow_stored for sid in student_ids):
        allowed = dict(allow_stored)
        for sid in student_ids:
            allowed.pop(sid, None)
        row = (
            await db.execute(select(PlatformSetting).where(PlatformSetting.key == ALLOW_KEY))
        ).scalar_one_or_none()
        if row is not None:
            row.value = json.dumps(allowed)
    await db.commit()
    return {
        "ok": True,
        "device_id": str(device.id),
        "activation_status": "DEACTIVATED",
        "state": device.state,
        "policy_version": device.policy_version,
    }


@router.get("/devices/{device_id}/policy")
async def get_device_policy(
    device_id: str,
    request: Request,
    device: EnrolledDevice = Depends(get_device),
    db: AsyncSession = Depends(get_db),
):
    """Policy for one computer. Uses the same device token as ``/api/v1``."""
    require_same_device(device, device_id)
    study = await _study_for_school(db, str(device.school_id or "") or None)
    return _apply_study_to_policy(_policy_payload(device, request), study)


class UnlockTicketIn(BaseModel):
    minutes: int = Field(default=30, ge=1, le=240)
    reason: str | None = Field(default=None, max_length=300)


@router.post("/devices/{device_id}/unlock-ticket")
async def issue_unlock_ticket(
    device_id: str,
    body: UnlockTicketIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Time-limited unlock grant for one computer, signed by the server key.

    The admin never types the guard PIN on the student machine: the parent or
    school IT staff types this ticket instead.
    """
    device = (
        await db.execute(select(EnrolledDevice).where(EnrolledDevice.id == str(device_id)))
    ).scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")
    school = _scope(current_user)
    if school is not None and str(device.school_id) != school:
        raise HTTPException(status_code=404, detail="Device not found")

    ticket = sign_ticket(str(device.id), device.policy_version, minutes=body.minutes)
    return {
        **ticket,
        "device_id": str(device.id),
        "student_pc": device.display_name or device.device_code,
        "minutes": body.minutes,
        "issued_by": str(current_user.get("full_name") or current_user.get("email") or "admin"),
        "reason": (body.reason or "").strip() or None,
    }


# ------------------------------------------------------------------ monitoring


@router.websocket("/ws/monitoring")
async def monitoring_socket(
    websocket: WebSocket,
    device_id: str = Query(default=""),
    token: str = Query(default=""),
    device_token: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
):
    """Live screen relay plus tamper alerts.

    The desktop app connects as the publisher with its device token and sends
    ``{"type":"frame","image":"data:image/jpeg;base64,..."}`` messages.
    Admin browsers connect with ``?device_id=...&token=<admin login>`` and
    receive them. Frames stay in memory only; nothing is written to disk.
    """
    key = str(device_id or "").strip()
    is_viewer = bool(token)

    if is_viewer:
        payload = decode_token(token) or {}
        user = None
        user_id = str(payload.get("sub") or "")
        if user_id and payload.get("type") == "access":
            try:
                user = (
                    await db.execute(select(User).where(User.id == UUID(user_id)))
                ).scalar_one_or_none()
            except Exception:
                user = None
        if (
            user is None
            or not user.is_active
            or int(user.token_version or 0) != int(payload.get("sv", -1))
        ):
            await websocket.close(code=4401)
            return
        role = _role_str(getattr(user, "role", "") or "").lower()
        if role not in {"admin", "school_admin", "teacher"}:
            await websocket.close(code=4403)
            return
        if not key:
            await websocket.close(code=4400)
            return
        try:
            device = await db.get(EnrolledDevice, UUID(key))
        except Exception:
            device = None
        if device is None:
            await websocket.close(code=4404)
            return
        if role != "admin" and str(device.school_id) != str(user.school_id or ""):
            await websocket.close(code=4403)
            return
    else:
        # Device publisher: only a computer with its own valid device token.
        if not key or not device_token:
            await websocket.close(code=4401)
            return
        try:
            device = await db.get(EnrolledDevice, UUID(key))
        except Exception:
            device = None
        if (
            device is None
            or not device.is_active
            or not device.device_token_hash
            or hash_device_token(device_token) != device.device_token_hash
        ):
            await websocket.close(code=4401)
            return

    await websocket.accept()
    bucket = _monitor_viewers if is_viewer else _monitor_publishers
    bucket.setdefault(key, set()).add(websocket)
    try:
        while True:
            message = await websocket.receive_text()
            if is_viewer:
                continue
            viewers = _monitor_viewers.get(key, set())
            if not viewers:
                continue
            if len(message) > 2_000_000:
                continue
            for viewer in list(viewers):
                try:
                    await viewer.send_text(message)
                except Exception:
                    _monitor_viewers[key].discard(viewer)
    except WebSocketDisconnect:
        pass
    finally:
        bucket.get(key, set()).discard(websocket)


@router.get("/safe-learners/monitor/{device_id}")
async def monitor_state(device_id: str, current_user: dict = Depends(require_school_staff)):
    """Whether an admin is watching this computer right now."""
    return {
        "device_id": device_id,
        "active_monitoring": device_id in _monitor_viewers,
        "viewers": len(_monitor_viewers.get(device_id, ())),
        "publishers": len(_monitor_publishers.get(device_id, ())),
    }


# --------------------------------------------------------------- rules / guard


@router.get("/safe-learners/rules")
async def get_rules(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    stored = await _setting(db, _rules_key_for_school(_scope(current_user)))
    if not (isinstance(stored, dict) and stored):
        stored = await _setting(db, _rules_key_for_school(_scope(current_user)) if _scope(current_user) is None else RULES_KEY)
    return stored if isinstance(stored, dict) and stored else DEFAULT_RULES


@router.put("/safe-learners/rules")
async def save_rules(
    body: dict,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Store the school rules and push them to every guard in the school."""
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Send a rules object")
    clean_body = dict(body)
    browser_in = dict(body.get("browser") or {})
    browser_in["whitelist"] = _clean_domains(browser_in.get("whitelist") or [])
    browser_in["home_url"] = _clean_home_url(
        browser_in.get("home_url") or browser_in.get("homeUrl") or ""
    )
    clean_body["browser"] = browser_in
    school = _scope(current_user)
    await _save_setting(db, _rules_key_for_school(school), clean_body)

    stmt = select(EnrolledDevice).where(EnrolledDevice.is_active.is_(True))
    if school is not None:
        stmt = stmt.where(EnrolledDevice.school_id == school)
    devices = (await db.execute(stmt.limit(2000))).scalars().all()

    study = _rules_study_payload(clean_body)
    for device in devices:
        policy = dict(device.policy or {})
        old_browser = policy.get("browser") if isinstance(policy.get("browser"), dict) else {}
        merged_browser = dict(old_browser)
        merged_browser.update({
            "mode": "STRICT_ALLOWLIST",
            "safeSearch": True,
            "allowedDomains": list(study["allowed_domains"]),
            "homeUrl": study["home_url"],
        })
        if "blockedKeywords" not in merged_browser:
            merged_browser["blockedKeywords"] = list(
                _default_policy()["browser"]["blockedKeywords"]
            )
        policy["browser"] = merged_browser
        policy["allowed_process_paths"] = body.get("allowed_apps") or []
        policy["schedule"] = body.get("schedule") or {}
        device.policy = policy
        _bump_policy(device, browser=merged_browser, allowed_process_paths=body.get("allowed_apps") or [])
        await _queue_command(db, device, "SYNC_POLICY", str(current_user.get("sub") or ""))
    await db.commit()
    return {"ok": True, "devices": len(devices), "policy_version_pushed": True, "study": study}


@router.get("/safe-learners/guard-settings")
async def get_guard_settings(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    stored = await _setting(db, GUARD_SETTINGS_KEY)
    merged = dict(DEFAULT_GUARD_SETTINGS)
    if isinstance(stored, dict):
        merged.update(stored)
    return merged


@router.put("/safe-learners/guard-settings")
async def save_guard_settings(
    body: dict,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    merged = dict(DEFAULT_GUARD_SETTINGS)
    if isinstance(body, dict):
        merged.update({key: body[key] for key in body if key in DEFAULT_GUARD_SETTINGS})
    await _save_setting(db, GUARD_SETTINGS_KEY, merged)
    return {"ok": True, "settings": merged}


# ------------------------------------------------------------------ dashboard


async def _school_devices(db: AsyncSession, school: str | None, limit: int = 500):
    stmt = select(EnrolledDevice).where(EnrolledDevice.is_active.is_(True))
    if school is not None:
        stmt = stmt.where(EnrolledDevice.school_id == school)
    return (await db.execute(stmt.order_by(EnrolledDevice.display_name).limit(limit))).scalars().all()


@router.get("/safe-learners/dashboard")
async def dashboard(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """One snapshot for the six dashboard pages."""
    school = _scope(current_user)
    devices = await _school_devices(db, school)

    device_ids = [device.id for device in devices]
    assignments = []
    if device_ids:
        assignments = (
            await db.execute(
                select(SafeLearnerAssignment).where(
                    SafeLearnerAssignment.device_id.in_(device_ids),
                    SafeLearnerAssignment.is_active.is_(True),
                )
            )
        ).scalars().all()
    students = []
    if assignments:
        students = (
            await db.execute(
                select(SafeLearnerStudent).where(
                    SafeLearnerStudent.id.in_([link.student_id for link in assignments])
                )
            )
        ).scalars().all()
    by_device = _student_name_map(assignments, students)

    incident_stmt = select(SafeLearnerIncident).order_by(SafeLearnerIncident.occurred_at.desc()).limit(40)
    if school is not None:
        incident_stmt = incident_stmt.where(SafeLearnerIncident.school_id == school)
    incidents = (await db.execute(incident_stmt)).scalars().all()

    today = _now().replace(hour=0, minute=0, second=0, microsecond=0)
    blocked_today = sum(1 for row in incidents if row.occurred_at and row.occurred_at >= today)

    active_students = int(
        (
            await db.execute(
                select(func.count(SafeLearnerStudent.id)).where(SafeLearnerStudent.is_active.is_(True))
            )
        ).scalar_one()
    )

    pricing = await _setting(db, PRICING_KEY) or DEFAULT_PRICING
    monthly = next((p for p in pricing if p.get("id") == "monthly"), pricing[0])
    paid = int(
        (
            await db.execute(
                select(func.count(StudentProfile.id)).where(StudentProfile.has_active_subscription.is_(True))
            )
        ).scalar_one()
    )

    online = sum(1 for device in devices if _device_status(device) == "Protected")
    fleet = []
    for device in devices:
        student = by_device.get(str(device.id))
        fleet.append(
            {
                "id": str(device.id),
                "device_code": device.device_code,
                "display_name": device.display_name,
                "hardware_uuid": device.hardware_uuid,
                "student_name": student.full_name if student else None,
                "student_id": str(student.id) if student else None,
                "class_name": student.class_name if student else None,
                "guard_status": _device_status(device),
                "state": device.state,
                "policy_version": device.policy_version,
                "subscription_status": "Active" if student else "Unassigned",
                "active_monitoring": str(device.id) in _monitor_viewers,
                "last_sync": _iso(device.last_seen_at),
                "os_version": device.os_version,
            }
        )

    watch = []
    for row in incidents[:25]:
        student = next((s for s in students if row.student_id and str(s.id) == str(row.student_id)), None)
        watch.append(
            {
                "id": str(row.id),
                "device_id": str(row.device_id),
                "device_name": next(
                    (d.display_name for d in devices if str(d.id) == str(row.device_id)), str(row.device_id)
                ),
                "student_name": student.full_name if student else None,
                "kind": row.kind,
                "description": row.description,
                "severity": row.severity,
                "status": row.status,
                "occurred_at": _iso(row.occurred_at),
            }
        )

    return {
        "school_id": school,
        "kpi": {
            "students": active_students,
            "online_devices": online,
            "total_devices": len(devices),
            "blocked_today": blocked_today,
            "monthly_revenue": int(monthly.get("price", 0)) * paid,
            "active_subscriptions": paid,
        },
        "devices": fleet,
        "alerts": watch,
        "pricing": pricing,
        "currency": "NGN",
    }


@router.get("/safe-learners/subscriptions")
async def subscription_ledger(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    rows = (
        await db.execute(
            select(StudentProfile, User)
            .join(User, User.id == StudentProfile.user_id)
            .order_by(StudentProfile.has_active_subscription.desc(), User.full_name)
            .limit(300)
        )
    ).all()
    now = _now()
    ledger = []
    for profile, user in rows:
        expires = profile.live_plan_expires_at
        if profile.has_active_subscription:
            status = "Active" if not expires or expires > now else "Expired"
        else:
            status = "Inactive"
        ledger.append(
            {
                "user_id": str(user.id),
                "name": user.full_name,
                "email": user.email,
                "plan": profile.live_plan_id or "Monthly Student Plan",
                "status": status,
                "expires_at": _iso(expires),
                "sessions_used": profile.live_plan_sessions_used or 0,
            }
        )

    payments = (
        await db.execute(select(Payment).order_by(Payment.created_at.desc()).limit(25))
    ).scalars().all()
    return {
        "subscriptions": ledger,
        "payments": [
            {
                "id": str(row.id),
                "amount": row.amount,
                "currency": row.currency,
                "status": getattr(row.status, "value", str(row.status)),
                "provider": row.provider or "Paystack",
                "reference": row.provider_reference or row.stripe_payment_intent_id,
                "description": row.description,
                "created_at": _iso(row.created_at),
            }
            for row in payments
        ],
    }


class ExtendIn(BaseModel):
    days: int = Field(default=30, ge=1, le=400)
    plan_id: str | None = Field(default=None, max_length=80)


@router.post("/safe-learners/subscriptions/{user_id}/extend")
async def extend_subscription(
    user_id: str,
    body: ExtendIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Manual activation for a cash or bank-transfer school payment."""
    profile = (
        await db.execute(select(StudentProfile).where(StudentProfile.user_id == user_id))
    ).scalar_one_or_none()
    if profile is None:
        raise HTTPException(status_code=404, detail="Student profile not found")
    base = profile.live_plan_expires_at if profile.live_plan_expires_at and profile.live_plan_expires_at > _now() else _now()
    profile.live_plan_expires_at = base + timedelta(days=body.days)
    profile.has_active_subscription = True
    if body.plan_id:
        profile.live_plan_id = body.plan_id
    await db.commit()
    return {
        "ok": True,
        "user_id": user_id,
        "expires_at": _iso(profile.live_plan_expires_at),
    }


# ------------------------------------------------------------------- commands


class CommandIn(BaseModel):
    command: str
    reason: str | None = Field(default=None, max_length=300)


class MonitorIn(BaseModel):
    active: bool = True


@router.post("/safe-learners/devices/{device_id}/monitor")
async def set_monitoring(
    device_id: str,
    body: MonitorIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Turn the persistent proctoring flag on or off for one computer.

    The flag is stored in the device policy and pushed with a policy bump, so
    the guard keeps showing the monitoring banner even after a restart.
    """
    device = (
        await db.execute(select(EnrolledDevice).where(EnrolledDevice.id == str(device_id)))
    ).scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")
    school = _scope(current_user)
    if school is not None and str(device.school_id) != school:
        raise HTTPException(status_code=404, detail="Device not found")

    policy = dict(device.policy or {})
    policy["active_monitoring"] = bool(body.active)
    device.policy = policy
    _bump_policy(device, active_monitoring=bool(body.active))
    await _queue_command(db, device, "SYNC_POLICY", str(current_user.get("sub") or ""))
    await db.commit()
    return {"ok": True, "device_id": str(device.id), "active_monitoring": bool(body.active)}


@router.post("/safe-learners/devices/{device_id}/command")
async def device_command(
    device_id: str,
    body: CommandIn,
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Lock, unlock or force a policy refresh on one computer."""
    command = str(body.command or "").strip().upper()
    if command not in {"LOCK_NOW", "UNLOCK_NOW", "SYNC_POLICY"}:
        raise HTTPException(status_code=400, detail="Command must be LOCK_NOW, UNLOCK_NOW or SYNC_POLICY")

    device = (
        await db.execute(select(EnrolledDevice).where(EnrolledDevice.id == str(device_id)))
    ).scalar_one_or_none()
    if device is None:
        raise HTTPException(status_code=404, detail="Device not found")
    school = _scope(current_user)
    if school is not None and str(device.school_id) != school:
        raise HTTPException(status_code=404, detail="Device not found")

    payload = None
    if command in {"LOCK_NOW", "UNLOCK_NOW"}:
        device.state = "LOCKED" if command == "LOCK_NOW" else "UNLOCKED"
        _bump_policy(device, state=device.state.lower())
    if command == "UNLOCK_NOW":
        ticket = sign_ticket(str(device.id), device.policy_version)
        payload = {"ticket": ticket["ticket"], "expires_at": ticket["expires_at"], "nonce": ticket["nonce"]}

    row = await _queue_command(db, device, command, str(current_user.get("sub") or ""), payload)
    await db.commit()
    return {
        "ok": True,
        "command": command,
        "command_id": str(row.id),
        "delivered": row.delivered_at is not None,
        "policy_version": device.policy_version,
    }


@router.post("/safe-learners/emergency-lock")
async def emergency_lock(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    """Lock every online computer in the school at once."""
    school = _scope(current_user)
    devices = await _school_devices(db, school)
    touched = 0
    for device in devices:
        device.state = "LOCKED"
        _bump_policy(device, state="locked")
        await _queue_command(db, device, "LOCK_NOW", str(current_user.get("sub") or ""))
        touched += 1
    await db.commit()
    return {"ok": True, "devices": touched}


@router.get("/safe-learners/pairing-codes")
async def list_pairing_codes(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = _scope(current_user)
    stmt = select(DevicePairingCode).order_by(DevicePairingCode.created_at.desc()).limit(30)
    if school is not None:
        stmt = stmt.where(DevicePairingCode.school_id == school)
    rows = (await db.execute(stmt)).scalars().all()
    return {
        "codes": [
            {
                "code": row.code,
                "school_id": row.school_id,
                "expires_at": _iso(row.expires_at),
                "used_at": _iso(row.used_at),
                "created_at": _iso(row.created_at),
            }
            for row in rows
        ]
    }


@router.post("/safe-learners/pairing-codes", status_code=201)
async def create_pairing_code(
    current_user: dict = Depends(require_school_staff),
    db: AsyncSession = Depends(get_db),
):
    school = _scope(current_user)
    if school is None:
        raise HTTPException(status_code=400, detail="Pairing codes belong to a school account")
    for _ in range(8):
        code = f"{secrets.randbelow(900000) + 100000:06d}"
        if (
            await db.execute(select(DevicePairingCode).where(DevicePairingCode.code == code))
        ).scalar_one_or_none() is None:
            break
    else:
        raise HTTPException(status_code=503, detail="Could not allocate a pairing code")
    row = DevicePairingCode(
        code=code,
        school_id=school,
        created_by=str(current_user.get("sub") or ""),
        expires_at=_now() + PAIRING_CODE_TTL,
    )
    db.add(row)
    await db.commit()
    return {
        "pairing_code": code,
        "expires_at": _iso(row.expires_at),
        "ttl_minutes": int(PAIRING_CODE_TTL.total_seconds() // 60),
    }
