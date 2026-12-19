"""Seed demo data for the Safe Learners Safe UI Preview.

Creates (through the public API only):
  * a demo admin account + session
  * a demo student account + a device kept in AWAITING_ADMIN_APPROVAL
  * default NGN plans and example approved study domains

It never approves a device, so NO device ever becomes ACTIVE.
Writes safe-learners/preview/demo.json (demo tokens + credentials).
"""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import winreg
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
PREVIEW_DIR = ROOT / "safe-learners" / "preview"
PREVIEW_DIR.mkdir(parents=True, exist_ok=True)

BASE = os.environ.get("SL_PREVIEW_API", "http://127.0.0.1:8000")
ADMIN_SETUP_KEY = os.environ.get("SL_ADMIN_SETUP_KEY") or "preview-admin-key"
ADMIN_EMAIL = "admin@demo.safelearners.local"
ADMIN_PASSWORD = "AdminDemo123!"
STUDENT_EMAIL = "student@demo.safelearners.local"
STUDENT_PASSWORD = "StudentDemo123!"


def hardware_profile() -> dict:
    """Replicate SafeLearners.Core.Hardware.GetProfile() on Windows."""
    ps = r"""
$ErrorActionPreference = 'SilentlyContinue'
$bios = (Get-CimInstance Win32_BIOS | Select-Object -First 1).SerialNumber
if (-not $bios) { $bios = (Get-CimInstance Win32_ComputerSystemProduct | Select-Object -First 1).UUID }
$board = (Get-CimInstance Win32_BaseBoard | Select-Object -First 1).SerialNumber
if (-not $board) { $board = (Get-CimInstance Win32_BaseBoard | Select-Object -First 1).Product }
$cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1).ProcessorId
$uuid = (Get-CimInstance Win32_ComputerSystemProduct | Select-Object -First 1).UUID
$chrome = @(
  'C:\Program Files\Google\Chrome\Application\chrome.exe',
  'C:\Program Files (x86)\Google\Chrome\Application\chrome.exe',
  (Join-Path $env:LOCALAPPDATA 'Google\Chrome\Application\chrome.exe')
) | Where-Object { Test-Path $_ } | Select-Object -First 1
$cv = ''
if ($chrome) { $cv = (Get-Item $chrome).VersionInfo.FileVersion }
@{
  bios = "$bios"; board = "$board"; cpu = "$cpu"; uuid = "$uuid";
  hostname = "$env:COMPUTERNAME"; chrome_installed = [bool]$chrome;
  chrome_version = "$cv"
} | ConvertTo-Json -Compress
"""
    out = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", ps],
        capture_output=True, text=True, timeout=40,
    ).stdout.strip()
    hw = json.loads(out) if out.startswith("{") else {}

    def reg(path: str, name: str, default: str = "") -> str:
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as k:
                v, _ = winreg.QueryValueEx(k, name)
                return str(v)
        except Exception:
            return default

    machine_guid = reg(r"SOFTWARE\Microsoft\Cryptography", "MachineGuid")
    bios = hw.get("bios") or ""
    board = hw.get("board") or ""
    cpu = hw.get("cpu") or ""
    composite = f"{machine_guid}|{bios}|{board}|{cpu}"
    device_uid = hashlib.sha256(composite.encode("utf-8")).hexdigest().lower()[:32]

    edition_raw = reg(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "EditionID") or reg(
        r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "ProductName"
    )
    low = edition_raw.lower()
    if low.startswith("core"):
        edition = f"Home ({edition_raw})"
    elif low.startswith("professional"):
        edition = "Pro"
    elif low.startswith("education"):
        edition = "Education"
    elif low.startswith("enterprise"):
        edition = "Enterprise"
    else:
        edition = edition_raw or "Windows"
    display_version = reg(r"SOFTWARE\Microsoft\Windows NT\CurrentVersion", "DisplayVersion")
    return {
        "device_uid": device_uid,
        "motherboard_uuid": board or hw.get("uuid") or "",
        "cpu_uuid": cpu,
        "hostname": hw.get("hostname") or os.environ.get("COMPUTERNAME", "Windows PC"),
        "windows_edition": edition,
        "os_version": f"Windows {display_version}".strip(),
        "chrome_version": hw.get("chrome_version") or "",
        "chrome_installed": bool(hw.get("chrome_installed")),
    }


def ensure_user(client: httpx.Client, email: str, password: str, full_name: str, role: str,
                device_uid: str, admin: bool = False) -> dict:
    headers = {"X-Device-ID": device_uid}
    r = client.post("/api/sl/auth/login", json={"email": email, "password": password}, headers=headers)
    if r.status_code == 200:
        return r.json()
    reg_headers = {"x-admin-setup-key": ADMIN_SETUP_KEY} if admin else {}
    r = client.post(
        "/api/sl/auth/register",
        json={
            "full_name": full_name,
            "email": email,
            "password": password,
            "role": role,
            "consent_monitored": True,
        },
        headers=reg_headers,
    )
    if r.status_code == 201:
        otp = r.json().get("dev_otp")
    else:
        rr = client.post("/api/sl/auth/resend-otp", json={"email": email})
        if rr.status_code != 200:
            raise SystemExit(f"Could not register {email}: {r.status_code} {r.text}")
        otp = rr.json().get("dev_otp")
    v = client.post("/api/sl/auth/verify-otp", json={"email": email, "otp": otp})
    if v.status_code != 200:
        raise SystemExit(f"OTP verify failed for {email}: {v.status_code} {v.text}")
    r = client.post("/api/sl/auth/login", json={"email": email, "password": password}, headers=headers)
    if r.status_code != 200:
        raise SystemExit(f"Login failed for {email}: {r.status_code} {r.text}")
    return r.json()


def main() -> None:
    hw = hardware_profile()
    device_uid = hw["device_uid"]
    with httpx.Client(base_url=BASE, timeout=30.0) as client:
        keys = client.get("/api/sl/keys")
        keys.raise_for_status()
        print(f"Backend OK. Signing kid: {keys.json()['kid']}")

        admin = ensure_user(client, ADMIN_EMAIL, ADMIN_PASSWORD, "Demo School Admin", "admin", "preview-admin", admin=True)
        admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}

        student = ensure_user(client, STUDENT_EMAIL, STUDENT_PASSWORD, "Ada Demo Student", "student", device_uid)
        student_headers = {"Authorization": f"Bearer {student['access_token']}", "X-Device-ID": device_uid}

        # Default NGN plans if the fresh preview DB has none.
        plans = client.get("/api/sl/plans").json().get("plans", [])
        if not plans:
            for p in (
                {"name": "Monthly", "description": "One computer, full Chrome guard and study browser, billed every month.", "duration_days": 30, "price_ngn": 3500, "trial_days": 7, "grace_days": 3, "sort_order": 1},
                {"name": "Termly", "description": "One school term of protected study sessions.", "duration_days": 120, "price_ngn": 12000, "trial_days": 7, "grace_days": 5, "sort_order": 2},
                {"name": "Yearly", "description": "Best value: a full year of Safe Learners protection.", "duration_days": 365, "price_ngn": 32000, "trial_days": 14, "grace_days": 7, "sort_order": 3},
            ):
                r = client.post("/api/sl/admin/plans", json=p, headers=admin_headers)
                if r.status_code >= 400:
                    print("Plan create failed:", r.status_code, r.text)
            plans = client.get("/api/sl/plans").json().get("plans", [])

        # Example approved study domains.
        existing_domains = {d["domain"] for d in client.get("/api/sl/admin/domains", headers=admin_headers).json().get("domains", [])}
        for domain in ("khanacademy.org", "wikipedia.org", "openstax.org", "desmos.com"):
            if domain not in existing_domains:
                r = client.post("/api/sl/admin/domains", json={"domain": domain, "device_id": None, "is_enabled": True}, headers=admin_headers)
                if r.status_code >= 400:
                    print(f"Domain {domain} add failed:", r.status_code, r.text)

        # Bind the demo student's real Windows hardware fingerprint, but keep
        # the device safely in AWAITING_ADMIN_APPROVAL. Never approve.
        devices = client.get("/api/sl/admin/devices", headers=admin_headers).json().get("devices", [])
        device = next((d for d in devices if d["device_uid"] == device_uid), None)
        activation_code = None
        if device is not None and device["status"] == "ACTIVE":
            print("WARNING: device is already ACTIVE; leaving it untouched (safety rule).")
        elif device is None or device["status"] != "AWAITING_ADMIN_APPROVAL":
            code_resp = client.post(
                "/api/sl/admin/activation-codes",
                json={"label": "Demo Student Laptop", "expires_minutes": 1440, "pre_approved": False},
                headers=admin_headers,
            )
            if code_resp.status_code != 201:
                raise SystemExit(f"Activation code failed: {code_resp.status_code} {code_resp.text}")
            activation_code = code_resp.json()["code"]
            act = client.post(
                "/api/sl/device/activate",
                json={"activation_code": activation_code, "device_uid": device_uid, "hardware": hw},
                headers=student_headers,
            )
            if act.status_code != 200:
                raise SystemExit(f"Device activate failed: {act.status_code} {act.text}")
            device = act.json()["device"]
            if device["status"] == "ACTIVE":
                raise SystemExit("SAFETY STOP: device unexpectedly became ACTIVE.")

        # Ensure monitoring is ON for the safe preview demo (non-ACTIVE device
        # only streams frames while SL_MVP_SAFE_PREVIEW is enabled).
        mon = client.post(f"/api/sl/admin/devices/{device['id']}/monitor", json={"active": True}, headers=admin_headers)
        if mon.status_code != 200:
            print("Monitoring toggle failed:", mon.status_code, mon.text)

        # Refresh the student status snapshot to confirm it is safe + preview.
        status = client.get("/api/sl/device/status", headers=student_headers).json()
        final_device = status.get("device", device)

        demo = {
            "api": BASE,
            "admin": {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD, "access_token": admin["access_token"], "user": admin["user"]},
            "student": {"email": STUDENT_EMAIL, "password": STUDENT_PASSWORD, "user": student["user"]},
            "device": {
                "id": final_device["id"],
                "device_uid": final_device["device_uid"],
                "hostname": final_device["hostname"],
                "status": final_device["status"],
                "is_activated": final_device["is_activated"],
                "is_monitored": final_device["is_monitored"],
            },
            "activation_code": activation_code,
            "plans": [{"name": p["name"], "price_ngn": p["price_ngn"], "duration_days": p["duration_days"]} for p in plans],
            "session_plain": {
                "AccessToken": student["access_token"],
                "RefreshToken": student["refresh_token"],
                "UserId": student["user"]["id"],
                "FullName": student["user"]["full_name"],
                "Email": student["user"]["email"],
                "Role": student["user"]["role"],
            },
        }
        (PREVIEW_DIR / "demo.json").write_text(json.dumps(demo, indent=2), encoding="utf-8")
        (PREVIEW_DIR / "session_plain.json").write_text(json.dumps(demo["session_plain"]), encoding="utf-8")
        print(json.dumps({
            "admin": ADMIN_EMAIL,
            "student": STUDENT_EMAIL,
            "device_status": final_device["status"],
            "is_activated": final_device["is_activated"],
            "is_monitored": final_device["is_monitored"],
            "hostname": final_device["hostname"],
            "device_id": final_device["id"],
            "preview_mode": status.get("preview_mode"),
            "plans": [p["name"] for p in plans],
        }, indent=2))


if __name__ == "__main__":
    main()
