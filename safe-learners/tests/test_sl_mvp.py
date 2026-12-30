"""End-to-end API tests for the Safe Learners Ecosystem MVP backend.

Runs against an in-memory SQLite database (the ``safe_learners`` schema is
attached in memory) with the FastAPI app's ``get_db`` dependency overridden,
plus pure contract checks for Ed25519 signing, OTP rules and policy shape.

    .venv/Scripts/python.exe safe-learners/tests/test_sl_mvp.py
"""
import asyncio
import base64
import json
import os
import sys
import uuid
from datetime import datetime, timedelta

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

os.environ.setdefault("SL_MVP_EXPOSE_OTP", "true")
os.environ.setdefault("SL_MVP_MOCK_PAYMENTS", "true")
os.environ.setdefault("SL_ADMIN_SETUP_KEY", "test-admin-key")

import httpx  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from sqlalchemy import event, text  # noqa: E402
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

from app.core.config import settings  # noqa: E402
from app.core.database import Base, get_db  # noqa: E402
from app.core import sl_signing  # noqa: E402
from app.models import sl_mvp as m  # noqa: E402
from app.routers import sl_mvp as router_mod  # noqa: E402

settings.SL_MVP_MOCK_PAYMENTS = True
settings.SL_MVP_EXPOSE_OTP = True
settings.SL_ADMIN_SETUP_KEY = "test-admin-key"

failures = []


def check(name, ok):
    print(("PASS" if ok else "FAIL") + "  " + name)
    if not ok:
        failures.append(name)


async def wait_notice(_=None):
    await asyncio.sleep(0)


async def register_user(client, email, role="student", name="Test User", password="StrongPass123!"):
    r = await client.post(
        "/api/sl/auth/register",
        json={
            "full_name": name,
            "email": email,
            "password": password,
            "role": role,
            "consent_monitored": True,
        },
        headers={"x-admin-setup-key": "test-admin-key"} if role == "admin" else None,
    )
    assert r.status_code == 201, r.text
    otp = r.json().get("dev_otp")
    r2 = await client.post("/api/sl/auth/verify-otp", json={"email": email, "otp": otp})
    assert r2.status_code == 200, r2.text
    r3 = await client.post("/api/sl/auth/login", json={"email": email, "password": password}, headers={"X-Device-ID": "device-" + email})
    assert r3.status_code == 200, r3.text
    return r3.json()


async def main():
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _attach(dbapi_connection, _record):
        cur = dbapi_connection.cursor()
        cur.execute("ATTACH DATABASE ':memory:' AS safe_learners")
        cur.close()

    sl_tables = [t for t in Base.metadata.sorted_tables if t.schema == "safe_learners"]
    async with engine.begin() as conn:
        await conn.run_sync(lambda sync_conn: Base.metadata.create_all(sync_conn, tables=sl_tables))

    Session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    app = FastAPI()

    async def _override_db():
        async with Session() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_db] = _override_db
    app.include_router(router_mod.router, prefix="/api")

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        await run_flow(client, Session)
    await engine.dispose()

    print()
    if failures:
        print(f"{len(failures)} CHECK(S) FAILED")
        sys.exit(1)
    print("ALL CHECKS PASSED")


async def run_flow(client, Session):
    # ------------------------------------------------------------ crypto contract
    env = sl_signing.sign_document({"purpose": "TEST", "x": 1})
    check("envelope is Ed25519", env["alg"] == "Ed25519" and "." in env["token"])
    payload = sl_signing.verify_document(env["token"])
    check("signature verifies and payload round-trips", payload == {"purpose": "TEST", "x": 1})
    try:
        parts = env["token"].split(".")
        bad = parts[0] + "." + ("A" if parts[1][0] != "A" else "B") + parts[1][1:]
        sl_signing.verify_document(bad)
        tamper_rejected = False
    except Exception:
        tamper_rejected = True
    check("tampered token is rejected", tamper_rejected)
    check("public key is 32 raw bytes", len(base64.b64decode(sl_signing.public_key_b64())) == 32)

    pub = await client.get("/api/sl/keys")
    check("public key endpoint is published", pub.status_code == 200 and pub.json()["algorithm"] == "Ed25519")

    # ------------------------------------------------------------- registration
    no_consent = await client.post(
        "/api/sl/auth/register",
        json={"full_name": "No Consent", "email": "nc@example.com", "password": "StrongPass123!", "role": "student", "consent_monitored": False},
    )
    check("registration requires monitoring consent", no_consent.status_code in (400, 422))

    admin = await register_user(client, "admin@example.com", role="admin", name="Admin")
    check("admin registered and logged in", admin["user"]["role"] == "admin")

    bad_verify = await client.post("/api/sl/auth/verify-otp", json={"email": "student@example.com", "otp": "000000"})
    check("unknown email OTP is rejected", bad_verify.status_code == 400)

    reg = await client.post(
        "/api/sl/auth/register",
        json={"full_name": "Ada Student", "email": "student@example.com", "password": "StrongPass123!", "role": "student", "consent_monitored": True},
    )
    check("student registered", reg.status_code == 201)
    otp = reg.json()["dev_otp"]
    check("OTP is 6 digits", len(otp) == 6 and otp.isdigit())

    # OTP expiry: manually expire the row and check rejection.
    async with Session() as session:
        row = (await session.execute(m.SLOtpVerification.__table__.select().where(m.SLOtpVerification.email == "student@example.com"))).mappings().first()
        await session.execute(
            m.SLOtpVerification.__table__.update().where(m.SLOtpVerification.id == row["id"]).values(expires_at=datetime.utcnow() - timedelta(minutes=1))
        )
        await session.commit()
    expired = await client.post("/api/sl/auth/verify-otp", json={"email": "student@example.com", "otp": otp})
    check("expired OTP is rejected", expired.status_code == 400)

    # Resend and verify.
    resent = await client.post("/api/sl/auth/resend-otp", json={"email": "student@example.com"})
    otp2 = resent.json()["dev_otp"]
    bad_attempt = await client.post("/api/sl/auth/verify-otp", json={"email": "student@example.com", "otp": "000000" if otp2 != "000000" else "111111"})
    check("wrong OTP is rejected", bad_attempt.status_code == 400)
    verified = await client.post("/api/sl/auth/verify-otp", json={"email": "student@example.com", "otp": otp2})
    check("fresh OTP verifies", verified.status_code == 200)

    login = await client.post(
        "/api/sl/auth/login",
        json={"email": "student@example.com", "password": "StrongPass123!"},
        headers={"X-Device-ID": "student-hw-001"},
    )
    check("verified user can log in", login.status_code == 200)
    student_token = login.json()["access_token"]
    student_headers = {"Authorization": f"Bearer {student_token}", "X-Device-ID": "student-hw-001"}
    admin_token = admin["access_token"]
    admin_headers = {"Authorization": f"Bearer {admin_token}"}
    check("access token expires in 15 minutes", login.json()["expires_in"] == 900)

    bad_refresh = await client.post(
        "/api/sl/auth/refresh",
        json={"refresh_token": login.json()["refresh_token"]},
        headers={"X-Device-ID": "other-device"},
    )
    check("refresh token is bound to the hardware Device ID", bad_refresh.status_code == 401)

    # --------------------------------------------------------- activation flow
    plan = await client.post(
        "/api/sl/admin/plans",
        headers=admin_headers,
        json={"name": "Monthly", "description": "Monthly plan", "duration_days": 30, "price_ngn": 3500, "trial_days": 7, "grace_days": 3},
    )
    check("admin creates a dynamic NGN plan", plan.status_code == 201 and plan.json()["price_display"] == "₦3,500.00")
    plan_id = plan.json()["id"]
    public_plans = await client.get("/api/sl/plans")
    check("plans are public for the desktop app", public_plans.status_code == 200 and len(public_plans.json()["plans"]) == 1)

    code_resp = await client.post("/api/sl/admin/activation-codes", headers=admin_headers, json={"label": "Ada laptop"})
    check("admin generates 6-digit activation code", code_resp.status_code == 201 and len(code_resp.json()["code"]) == 6)
    activation_code = code_resp.json()["code"]

    hw = {"device_uid": "student-hw-001", "motherboard_uuid": "MB-1", "cpu_uuid": "CPU-1", "hostname": "ADA-PC", "windows_edition": "Home", "chrome_installed": True}
    act = await client.post(
        "/api/sl/device/activate",
        headers=student_headers,
        json={"activation_code": activation_code, "hardware": hw},
    )
    check("activation code moves device to AWAITING_ADMIN_APPROVAL", act.status_code == 200 and act.json()["device"]["status"] == "AWAITING_ADMIN_APPROVAL")
    snap = sl_signing.verify_document(act.json()["snapshot"]["token"])
    check("awaiting approval snapshot is NOT ACTIVE", snap["status"] == "AWAITING_ADMIN_APPROVAL" and snap["is_activated"] is False)
    device_id = act.json()["device"]["id"]

    reused = await client.post(
        "/api/sl/device/activate",
        headers={"Authorization": f"Bearer {login.json()['access_token']}", "X-Device-ID": "student-hw-002"},
        json={"activation_code": activation_code, "hardware": {**hw, "device_uid": "student-hw-002"}},
    )
    check("activation code cannot be reused on another PC", reused.status_code in (400, 401))

    # Admin approval -> signed ACTIVE snapshot.
    approve = await client.post(f"/api/sl/admin/devices/{device_id}/approve", headers=admin_headers, json={})
    check("admin approval returns signed ACTIVE snapshot", approve.status_code == 200)
    snap = sl_signing.verify_document(approve.json()["snapshot"]["token"])
    check("ACTIVE snapshot signed and bound to device", snap["status"] == "ACTIVE" and snap["is_activated"] is True and snap["device_id"] == device_id)
    check("empty allowlist returns local study home URL", snap["allowed_sites"] == [] and snap["study_home_url"].endswith("/ui/study-home.html"))
    check("ACTIVE snapshot always carries approved_apps", snap.get("approved_apps") == [])
    check("allowlist always includes landing-page rule in guard contract", snap["study_home_url"].startswith("file:///C:/ProgramData/SafeLearners/ui/"))

    # Logout is rejected while ACTIVE.
    logout = await client.post("/api/sl/auth/logout", headers=student_headers)
    check("logout rejected while device ACTIVE", logout.status_code == 409)

    # Empty allowlist must not trap: add a domain as admin, heartbeat sees it.
    dom = await client.post("/api/sl/admin/domains", headers=admin_headers, json={"domain": "https://www.khanacademy.org/"})
    check("admin adds allowed domain (normalised)", dom.status_code == 201 and dom.json()["domain"] == "khanacademy.org")
    hb = await client.post("/api/sl/device/heartbeat", headers=student_headers, json={"hostname": "ADA-PC"})
    snap = sl_signing.verify_document(hb.json()["snapshot"]["token"])
    check("heartbeat pushes updated allowlist to Chrome", snap["allowed_sites"] == ["khanacademy.org"])

    # Approved desktop apps sync through the signed snapshot (zero-bypass mode).
    bad_app = await client.post("/api/sl/admin/approved-apps", headers=admin_headers, json={"name": "Bad", "executable_path": "..\\evil.exe"})
    check("invalid approved app path rejected", bad_app.status_code == 400)
    for blocked_app in [
        "C:\\Program Files (x86)\\Microsoft\\Edge\\Application\\msedge.exe",
        "C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe",
        "TikTok.exe",
    ]:
        blocked_resp = await client.post(
            "/api/sl/admin/approved-apps",
            headers=admin_headers,
            json={"name": "Blocked app", "executable_path": blocked_app},
        )
        check("browser/social app cannot be approved: " + blocked_app.rsplit("\\", 1)[-1], blocked_resp.status_code == 400)
    app_add = await client.post(
        "/api/sl/admin/approved-apps",
        headers=admin_headers,
        json={"name": "Khan Academy", "executable_path": "C:\\Program Files\\Khan Academy\\Khan.exe"},
    )
    check("admin adds approved desktop app", app_add.status_code == 201 and app_add.json()["executable_path"].endswith("Khan.exe"))
    app_id = app_add.json()["id"]
    hb_apps = await client.post("/api/sl/device/heartbeat", headers=student_headers, json={})
    snap_apps = sl_signing.verify_document(hb_apps.json()["snapshot"]["token"])
    check("approved apps reach the signed snapshot", snap_apps.get("approved_apps") == ["C:\\Program Files\\Khan Academy\\Khan.exe"])
    apps_list = await client.get("/api/sl/admin/approved-apps", headers=admin_headers)
    check("admin lists approved apps", apps_list.status_code == 200 and len(apps_list.json()["apps"]) == 1)
    app_off = await client.patch(f"/api/sl/admin/approved-apps/{app_id}", headers=admin_headers, json={"is_enabled": False})
    check("admin disables approved app", app_off.status_code == 200 and app_off.json()["is_enabled"] is False)
    hb_apps2 = await client.post("/api/sl/device/heartbeat", headers=student_headers, json={})
    snap_apps2 = sl_signing.verify_document(hb_apps2.json()["snapshot"]["token"])
    check("disabled approved app leaves the snapshot", snap_apps2.get("approved_apps") == [])
    app_del = await client.delete(f"/api/sl/admin/approved-apps/{app_id}", headers=admin_headers)
    check("admin deletes approved app", app_del.status_code == 200 and app_del.json()["ok"] is True)

    # Background focus engine: admin-blocked apps, blocked domains and timer.
    bad_blocked = await client.post("/api/sl/admin/blocked-apps", headers=admin_headers, json={"executable_path": "..\\evil.exe"})
    check("invalid blocked app path rejected", bad_blocked.status_code == 400)
    bapp = await client.post("/api/sl/admin/blocked-apps", headers=admin_headers, json={"name": "Guessr", "executable_path": "GeoGuessr.exe"})
    check("admin adds blocked app", bapp.status_code == 201 and bapp.json()["executable_path"] == "GeoGuessr.exe")
    bapp_id = bapp.json()["id"]
    bdom = await client.post("/api/sl/admin/blocked-domains", headers=admin_headers, json={"domain": "https://www.games.example.com/"})
    check("admin adds blocked domain (normalised)", bdom.status_code == 201 and bdom.json()["domain"] == "games.example.com")
    bdom_id = bdom.json()["id"]
    hb_block = await client.post("/api/sl/device/heartbeat", headers=student_headers, json={})
    snap_block = sl_signing.verify_document(hb_block.json()["snapshot"]["token"])
    check("blocked apps and domains reach the signed snapshot",
          snap_block.get("blocked_apps") == ["GeoGuessr.exe"] and snap_block.get("blocked_domains") == ["games.example.com"])
    blast = await client.get("/api/sl/admin/blocked-apps", headers=admin_headers)
    check("admin lists blocked apps", blast.status_code == 200 and len(blast.json()["apps"]) == 1)
    boff = await client.patch(f"/api/sl/admin/blocked-apps/{bapp_id}", headers=admin_headers, json={"is_enabled": False})
    check("admin disables blocked app", boff.status_code == 200 and boff.json()["is_enabled"] is False)
    bdel = await client.delete(f"/api/sl/admin/blocked-apps/{bapp_id}", headers=admin_headers)
    check("admin deletes blocked app", bdel.status_code == 200 and bdel.json()["ok"] is True)
    bdlist = await client.get("/api/sl/admin/blocked-domains", headers=admin_headers)
    check("admin lists blocked domains", bdlist.status_code == 200 and len(bdlist.json()["domains"]) == 1)
    bdoff = await client.patch(f"/api/sl/admin/blocked-domains/{bdom_id}", headers=admin_headers, json={"is_enabled": False})
    check("admin disables blocked domain", bdoff.status_code == 200 and bdoff.json()["is_enabled"] is False)
    bddel = await client.delete(f"/api/sl/admin/blocked-domains/{bdom_id}", headers=admin_headers)
    check("admin deletes blocked domain", bddel.status_code == 200 and bddel.json()["ok"] is True)
    bad_timer = await client.post(f"/api/sl/admin/devices/{device_id}/timer", headers=admin_headers, json={"mode": "countdown", "minutes": 0})
    check("countdown timer needs at least 1 minute", bad_timer.status_code == 400)
    timer_set = await client.post(f"/api/sl/admin/devices/{device_id}/timer", headers=admin_headers, json={"mode": "countdown", "minutes": 25})
    check("admin sets countdown study timer", timer_set.status_code == 200 and timer_set.json()["timer_minutes"] == 25)
    hb_timer = await client.post("/api/sl/device/heartbeat", headers=student_headers, json={
        "timer_mode": "countdown", "timer_elapsed_seconds": 120, "timer_remaining_seconds": 1380, "timer_phase": "running"})
    snap_timer = sl_signing.verify_document(hb_timer.json()["snapshot"]["token"])
    dev_timer = hb_timer.json()["device"]
    check("timer config reaches signed snapshot", snap_timer.get("timer_mode") == "countdown" and snap_timer.get("timer_minutes") == 25)
    check("guard timer report stored on device", dev_timer.get("last_timer_elapsed_seconds") == 120 and dev_timer.get("last_timer_remaining_seconds") == 1380 and dev_timer.get("last_timer_phase") == "running")
    timer_off = await client.post(f"/api/sl/admin/devices/{device_id}/timer", headers=admin_headers, json={"mode": "none", "minutes": 0})
    check("admin can turn study timer off", timer_off.status_code == 200 and timer_off.json()["timer_mode"] == "none")

    # Force-open URL command.
    opened = await client.post(f"/api/sl/admin/devices/{device_id}/open-url", headers=admin_headers, json={"url": "https://www.khanacademy.org/math"})
    snap = sl_signing.verify_document(opened.json()["snapshot"]["token"])
    check("admin can force-open a study URL", snap["open_url"].endswith("/math") and snap["open_url_id"])
    hb2 = await client.post("/api/sl/device/heartbeat", headers=student_headers, json={"last_open_url_id": snap["open_url_id"]})
    snap2 = sl_signing.verify_document(hb2.json()["snapshot"]["token"])
    check("guard ack clears the forced URL", snap2["open_url"] == "")

    # Admin remote safe power commands (shutdown/restart) + guard ack.
    bad_power = await client.post(f"/api/sl/admin/devices/{device_id}/command", headers=admin_headers, json={"command": "hibernate"})
    check("invalid power command rejected", bad_power.status_code == 400)
    power = await client.post(f"/api/sl/admin/devices/{device_id}/command", headers=admin_headers, json={"command": "restart"})
    check("admin can queue a safe restart command", power.status_code == 200)
    snap_power = sl_signing.verify_document(power.json()["snapshot"]["token"])
    check("power command reaches signed snapshot", snap_power.get("power_command") == "restart" and bool(snap_power.get("power_command_id")))
    hb_power = await client.post("/api/sl/device/heartbeat", headers=student_headers, json={"last_power_command_id": snap_power["power_command_id"]})
    snap_power2 = sl_signing.verify_document(hb_power.json()["snapshot"]["token"])
    check("guard ack clears the power command", snap_power2.get("power_command") == "" and snap_power2.get("power_command_id") == "")

    # Monitoring toggle + frame upload + admin frame fetch.
    mon = await client.post(f"/api/sl/admin/devices/{device_id}/monitor", headers=admin_headers, json={"active": True})
    snap = sl_signing.verify_document(mon.json()["snapshot"]["token"])
    check("monitoring toggle reaches signed snapshot", snap["is_monitored"] is True)
    frame = await client.post(
        "/api/sl/device/monitoring/frame",
        headers=student_headers,
        json={"image_base64": base64.b64encode(b"fake-jpeg-frame-bytes").decode()},
    )
    check("device uploads monitoring frame", frame.status_code == 200)
    admin_frame = await client.get(f"/api/sl/admin/monitoring/{device_id}/frame", headers=admin_headers)
    check("admin dashboard reads live frame", admin_frame.status_code == 200 and admin_frame.json()["frame"] is not None)

    # Recording archive & replay: frames are stored per session, listed, paged,
    # fetched individually and can be deleted by an admin.
    frame2 = await client.post(
        "/api/sl/device/monitoring/frame",
        headers=student_headers,
        json={"image_base64": base64.b64encode(b"fake-jpeg-frame-bytes-2").decode(), "source": "primary_screen"},
    )
    check("monitoring frames are archived in session", frame.status_code == 200 and frame2.status_code == 200 and frame2.json()["archived"] == 2)
    rec_list = await client.get("/api/sl/admin/recordings", headers=admin_headers)
    recs = rec_list.json().get("recordings", [])
    check("admin lists session recordings", rec_list.status_code == 200 and len(recs) == 1 and recs[0]["frames_archived"] == 2)
    rec_id = recs[0]["session_id"]
    rec_detail = await client.get(f"/api/sl/admin/recordings/{rec_id}", headers=admin_headers)
    check("recording detail returns ordered frame timeline", rec_detail.status_code == 200 and rec_detail.json()["total"] == 2 and [f["index"] for f in rec_detail.json()["frames"]] == [0, 1])
    one_frame = await client.get(f"/api/sl/admin/recordings/{rec_id}/frames/1", headers=admin_headers)
    check("recording replay fetches one archived frame", one_frame.status_code == 200 and base64.b64decode(one_frame.json()["image_base64"]) == b"fake-jpeg-frame-bytes-2")
    page_frames = await client.get(f"/api/sl/admin/recordings/{rec_id}/frames?offset=0&limit=10&include_images=true", headers=admin_headers)
    check("recording frame range endpoint returns images", page_frames.status_code == 200 and page_frames.json()["total"] == 2 and "image_base64" in page_frames.json()["frames"][0])
    sessions_live = await client.get("/api/sl/admin/monitoring/sessions", headers=admin_headers)
    check("monitoring sessions show archived frame counts", sessions_live.status_code == 200 and sessions_live.json()["sessions"][0]["frames_archived"] == 2)
    rec_del = await client.delete(f"/api/sl/admin/recordings/{rec_id}", headers=admin_headers)
    check("admin can delete a recording", rec_del.status_code == 200 and rec_del.json()["frames_removed"] == 2)
    rec_list2 = await client.get("/api/sl/admin/recordings", headers=admin_headers)
    check("deleted recording leaves the archive", rec_list2.status_code == 200 and rec_list2.json()["count"] == 0)
    # Monitoring session row was deleted with its archive; re-enable monitoring
    # for the remaining checks.
    await client.post(f"/api/sl/admin/devices/{device_id}/monitor", headers=admin_headers, json={"active": True})

    tamper = await client.post(
        "/api/sl/device/tamper-logs",
        headers=student_headers,
        json={"events": [{"kind": "blocked_process", "detail": "msedge.exe"}]},
    )
    check("tamper events accepted", tamper.status_code == 201 and tamper.json()["accepted"] == 1)
    logs = await client.get("/api/sl/admin/tamper-logs", headers=admin_headers)
    check("admin sees tamper feed", logs.status_code == 200 and logs.json()["logs"][0]["kind"] == "blocked_process")

    policy_resp = await client.get("/api/sl/admin/browser-policy", headers=admin_headers)
    policy_json = policy_resp.json() if policy_resp.status_code == 200 else {}
    check(
        "admin sees Chrome extension browser policy summary",
        policy_resp.status_code == 200
        and policy_json.get("available") is True
        and {c["key"] for c in policy_json.get("categories", [])} == {"adult", "social", "ads", "video"}
        and policy_json.get("youtube", {}).get("educational_terms_count", 0) > 0
        and policy_json.get("extension_id") == "ldhlkgjahehcdgonejepofgckkcghedp",
    )
    no_auth_policy = await client.get("/api/sl/admin/browser-policy")
    check("browser policy endpoint requires admin auth", no_auth_policy.status_code == 401)

    # --------------------------------------------------------- offline unlock
    ticket = await client.post(f"/api/sl/admin/devices/{device_id}/offline-unlock-ticket", headers=admin_headers, json={"expires_minutes": 20})
    check("admin issues Ed25519 offline unlock ticket", ticket.status_code == 200)
    tclaims = sl_signing.verify_document(ticket.json()["token"])
    check("offline unlock ticket verifies with purpose/device/expiry",
          tclaims["purpose"] == "OFFLINE_UNLOCK" and tclaims["device_id"] == device_id and tclaims["expires_at"])

    # Local unlock reported on heartbeat -> DEACTIVATED snapshot; logout allowed again.
    hb3 = await client.post(
        "/api/sl/device/heartbeat",
        headers=student_headers,
        json={"local_unlock_at": datetime.utcnow().isoformat() + "Z"},
    )
    snap3 = sl_signing.verify_document(hb3.json()["snapshot"]["token"])
    check("offline unlock transitions device to DEACTIVATED", snap3["status"] == "DEACTIVATED" and snap3["is_activated"] is False)
    logout2 = await client.post("/api/sl/auth/logout", headers=student_headers)
    check("logout allowed after deactivation", logout2.status_code == 200)

    # Safe UI preview mode: non-ACTIVE devices can send preview frames, the
    # snapshot carries preview_mode, but it is NEVER ACTIVE / activated.
    settings.SL_MVP_SAFE_PREVIEW = True
    try:
        # Put the device back in AWAITING_ADMIN_APPROVAL using a fresh dual code.
        code_resp = await client.post("/api/sl/admin/activation-codes", headers=admin_headers, json={"label": "preview", "expires_minutes": 30, "pre_approved": False})
        act_prev = await client.post("/api/sl/device/activate", headers=student_headers, json={"activation_code": code_resp.json()["code"], "device_uid": "student-hw-001", "hardware": {**hw, "hostname": "PREVIEW-PC"}})
        check("preview device stays AWAITING_ADMIN_APPROVAL", act_prev.status_code == 200 and act_prev.json()["device"]["status"] == "AWAITING_ADMIN_APPROVAL")
        mon_prev = await client.post(f"/api/sl/admin/devices/{device_id}/monitor", headers=admin_headers, json={"active": True})
        snap_prev = sl_signing.verify_document(mon_prev.json()["snapshot"]["token"])
        check("preview mode snapshot is not ACTIVE and not activated", snap_prev["preview_mode"] is True and snap_prev["status"] != "ACTIVE" and snap_prev["is_activated"] is False)
        check("preview mode snapshot shows monitoring flag", snap_prev["is_monitored"] is True)
        prev_frame = await client.post("/api/sl/device/monitoring/frame", headers=student_headers, json={"image_base64": base64.b64encode(b"preview-frame").decode(), "source": "primary_screen"})
        check("preview mode accepts monitoring frames on non-ACTIVE device", prev_frame.status_code == 200 and prev_frame.json()["preview_mode"] is True)
        prev_page = await client.get("/api/sl/preview/study-home", headers={})
        check("preview study-home page renders with injected allowed sites", prev_page.status_code == 200 and "window.SL_PREVIEW" in prev_page.text and "khanacademy.org" in prev_page.text)
        settings.SL_MVP_SAFE_PREVIEW = False
        blocked_frame = await client.post("/api/sl/device/monitoring/frame", headers=student_headers, json={"image_base64": base64.b64encode(b"blocked-frame").decode()})
        check("without preview mode non-ACTIVE frames are rejected", blocked_frame.status_code == 409)
        no_preview_page = await client.get("/api/sl/preview/study-home")
        check("preview study-home disabled outside preview mode", no_preview_page.status_code == 404)
    finally:
        settings.SL_MVP_SAFE_PREVIEW = False

    # Re-approve then admin deactivate.
    await client.post(f"/api/sl/admin/devices/{device_id}/approve", headers=admin_headers, json={})
    deact = await client.post(f"/api/sl/admin/devices/{device_id}/deactivate", headers=admin_headers, json={})
    snap4 = sl_signing.verify_document(deact.json()["snapshot"]["token"])
    check("admin deactivation returns signed DEACTIVATED snapshot", snap4["status"] == "DEACTIVATED")

    # --------------------------------------------------------- payments
    await client.post(f"/api/sl/admin/devices/{device_id}/approve", headers=admin_headers, json={})
    init = await client.post(
        "/api/payments/initialize",
        headers=student_headers,
        json={"plan_id": plan_id, "provider": "paystack"},
    )
    check("payment initialize returns checkout URL in NGN", init.status_code == 200 and init.json()["currency"] == "NGN" and init.json()["checkout_url"])
    reference = init.json()["reference"]
    checkout = await client.get(f"/api/payments/mock/{reference}")
    check("checkout completion finalizes payment", checkout.status_code == 200)
    verify = await client.get(f"/api/payments/verify/{reference}", headers=student_headers)
    check("server-side verification returns success + signed receipt", verify.status_code == 200 and verify.json()["status"] == "SUCCESS")
    receipt = sl_signing.verify_document(verify.json()["receipt"]["token"])
    check("subscription receipt is signed and bound to device", receipt["purpose"] == "SUBSCRIPTION_RECEIPT" and receipt["device_id"] == device_id)
    hb4 = await client.post("/api/sl/device/heartbeat", headers=student_headers, json={})
    snap5 = sl_signing.verify_document(hb4.json()["snapshot"]["token"])
    check("device snapshot shows ACTIVE_SUBSCRIPTION", snap5["subscription"]["status"] == "ACTIVE_SUBSCRIPTION")

    tx = await client.get("/api/sl/admin/transactions", headers=admin_headers)
    check("admin sees transaction history", tx.status_code == 200 and len(tx.json()["transactions"]) >= 1)
    grant = await client.post(f"/api/sl/admin/subscriptions/{device_id}/grant", headers=admin_headers, json={"days": 10, "note": "goodwill"})
    check("admin can grant extra subscription days", grant.status_code == 200 and grant.json()["receipt"]["alg"] == "Ed25519")

    dash = await client.get("/api/sl/admin/dashboard", headers=admin_headers)
    check("admin dashboard aggregates fleet and revenue", dash.status_code == 200 and dash.json()["revenue_ngn"] >= 3500)

    # --------------------------------------------------------- security guards
    non_admin = await client.get("/api/sl/admin/dashboard", headers=student_headers)
    check("non-admin cannot access admin API", non_admin.status_code == 403)

    class FakeResponse:
        def __init__(self, data):
            self._data = data
            self.status_code = 200
            self.content = json.dumps(data).encode()
        def json(self):
            return self._data

    bad_plan = await client.post("/api/sl/admin/domains", headers=admin_headers, json={"domain": "not a domain!!"})
    check("invalid allowlist domain rejected", bad_plan.status_code == 400)

    # Audit log append-only at ORM layer.
    async with Session() as session:
        row = (await session.execute(m.SLAuditLog.__table__.select().limit(1))).mappings().first()
        obj = await session.get(m.SLAuditLog, row["id"])
        obj.action = "tampered"
        try:
            await session.flush()
            append_only = False
        except RuntimeError:
            append_only = True
            await session.rollback()
    check("audit_logs rejects ORM updates (append-only)", append_only)

    # Restore plan state for other runs (fresh DB each run anyway).


if __name__ == "__main__":
    asyncio.run(main())
