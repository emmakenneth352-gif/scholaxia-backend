"""Check the no-code activation flow on the local server."""
import sqlite3
import time
import uuid

import requests

BASE = "http://127.0.0.1:8000"
DB = "local_dev.db"
tag = uuid.uuid4().hex[:6]


def ok(label, condition, extra=""):
    print(("PASS " if condition else "FAIL ") + label + (" " + str(extra) if extra else ""))


for _ in range(60):
    try:
        if requests.get(BASE + "/health", timeout=3).status_code == 200:
            break
    except requests.RequestException:
        pass
    time.sleep(2)

admin_email = f"auto{tag}@example.com"
r = requests.post(
    BASE + "/api/safe-learners/admin-signup",
    json={"email": admin_email, "password": "AdminPass123", "full_name": "Auto Admin", "school_name": "Auto School"},
    timeout=30,
)
ok("admin signup", r.status_code == 201, r.status_code)
admin = r.json()["access_token"]
H = {"Authorization": "Bearer " + admin}

student_email = f"kid{tag}@example.com"
r = requests.post(
    BASE + "/api/safe-learners/students",
    headers=H,
    json={"full_name": "Emmy Test", "class_name": "ss1", "email": student_email, "password": "KidPass1234"},
    timeout=30,
)
ok("add student", r.status_code == 201, r.status_code)
student = r.json()["student"]
sid = student["id"]

# Make the login look like a student who signed up in the app: no school, no profile.
con = sqlite3.connect(DB)
con.execute("UPDATE users SET school_id = NULL WHERE lower(email) = ?", (student_email,))
con.execute("DELETE FROM student_profiles WHERE user_id = (SELECT id FROM users WHERE lower(email) = ?)", (student_email,))
con.commit()
con.close()
ok("login unlinked", True, student_email)

r = requests.post(BASE + "/api/v1/auth/login", json={"email": student_email, "password": "KidPass1234"}, timeout=30)
ok("student login", r.status_code == 200, r.status_code)
kid = r.json()["access_token"]
KH = {"Authorization": "Bearer " + kid}

r = requests.post(
    BASE + "/api/devices/self-activate",
    headers=KH,
    json={"hardware_uuid": "AUTOTEST-" + tag, "display_name": "AUTOTEST", "os_version": "Win", "edition": ""},
    timeout=60,
)
ok("before allow blocked", r.status_code == 403, r.status_code)

r = requests.post(BASE + f"/api/safe-learners/students/{sid}/allow", headers=H, json={"allowed": True}, timeout=30)
ok("activate toggle", r.status_code == 200, r.status_code)

r = requests.post(
    BASE + "/api/devices/self-activate",
    headers=KH,
    json={"hardware_uuid": "AUTOTEST-" + tag, "display_name": "AUTOTEST", "os_version": "Win", "edition": ""},
    timeout=60,
)
body = r.json()
ok("self activate after allow", r.status_code == 201 and body.get("already") is False, (r.status_code, body))
print("   detail:", {k: body.get(k) for k in ("device_code", "student_name", "school_name")})

r = requests.post(
    BASE + "/api/devices/self-activate",
    headers=KH,
    json={"hardware_uuid": "AUTOTEST-" + tag, "display_name": "AUTOTEST", "os_version": "Win", "edition": ""},
    timeout=60,
)
ok("second call is idempotent", r.status_code == 201 and r.json().get("already") is True, r.status_code)

r = requests.get(BASE + "/api/safe-learners/students", headers=H, timeout=30)
rows = r.json()
row = [s for s in rows["students"] if s["id"] == sid][0]
ok("dashboard shows computer", bool(row["device_code"]) and row["device_code"] == body.get("device_code"), row)

r = requests.post(BASE + "/api/safe-learners/students", headers=H,
                  json={"full_name": "Other Kid", "class_name": "ss1"}, timeout=30)
ok("add second student", r.status_code == 201, r.status_code)

# A student who signed up in the app keeps an empty profile. The admin adds
# that email again in the dashboard: it must adopt the account, not answer 409.
adopt_email = f"adopt{tag}@example.com"
r = requests.post(BASE + "/api/safe-learners/students", headers=H,
                  json={"full_name": "Adopt Kid", "class_name": "ss1", "email": adopt_email,
                        "password": "OldPass1234"}, timeout=30)
ok("add adopt student", r.status_code == 201, r.status_code)
adopt_sid = r.json()["student"]["id"]
requests.delete(BASE + f"/api/safe-learners/students/{adopt_sid}", headers=H, timeout=30)
con = sqlite3.connect(DB)
con.execute("UPDATE users SET school_id = NULL WHERE lower(email) = ?", (adopt_email,))
con.execute("UPDATE student_profiles SET school_student_id = NULL WHERE user_id = (SELECT id FROM users WHERE lower(email) = ?)", (adopt_email,))
con.commit()
con.close()
r = requests.post(BASE + "/api/safe-learners/students", headers=H,
                  json={"full_name": "emm", "class_name": "ss1", "email": adopt_email,
                        "password": "NewPass1234"}, timeout=30)
ok("adopt existing app account", r.status_code == 201, (r.status_code, r.text[:200]))
r = requests.post(BASE + "/api/v1/auth/login", json={"email": adopt_email, "password": "NewPass1234"}, timeout=30)
ok("login after adopt with new password", r.status_code == 200, r.status_code)

# Two-step activation: the student types a code, then the admin approves.
code_email = f"code{tag}@example.com"
r = requests.post(BASE + "/api/safe-learners/students", headers=H,
                  json={"full_name": "Code Kid", "class_name": "ss1", "email": code_email,
                        "password": "CodePass1234"}, timeout=30)
ok("add code student", r.status_code == 201, r.status_code)
code_sid = r.json()["student"]["id"]
r = requests.post(BASE + f"/api/safe-learners/students/{code_sid}/activation-code", headers=H, timeout=30)
ok("generate activation code", r.status_code == 200, r.status_code)
code = r.json()["activation_code"]
r = requests.post(BASE + "/api/v1/auth/login", json={"email": code_email, "password": "CodePass1234"}, timeout=30)
ok("code student login", r.status_code == 200, r.status_code)
CH = {"Authorization": "Bearer " + r.json()["access_token"]}
hw = "CODETEST-" + tag
r = requests.post(BASE + "/api/devices/activate-code", headers=CH,
                  json={"code": "000000" if code != "000000" else "111111", "hardware_uuid": hw,
                        "display_name": "CODETEST", "os_version": "Win", "edition": ""}, timeout=30)
ok("wrong code refused", r.status_code == 404, r.status_code)
r = requests.post(BASE + "/api/devices/activate-code", headers=CH,
                  json={"code": code, "hardware_uuid": hw, "display_name": "CODETEST",
                        "os_version": "Win", "edition": ""}, timeout=30)
body = r.json() if r.status_code == 201 else r.text
ok("code accepted -> awaiting approval", r.status_code == 201 and body.get("status") == "AWAITING_ADMIN_APPROVAL", (r.status_code, body))
code_dev = body["device_id"] if r.status_code == 201 else None
r = requests.get(BASE + "/api/devices/activation-status", headers=CH, params={"hardware_uuid": hw}, timeout=30)
ok("status waiting", r.status_code == 200 and r.json().get("status") == "AWAITING_ADMIN_APPROVAL", r.text[:200])
r = requests.get(BASE + "/api/safe-learners/students", headers=H, timeout=30)
row = [s for s in r.json()["students"] if s["id"] == code_sid][0]
ok("admin sees pending device", row["device_id"] == code_dev and row["activation_status"] == "AWAITING_ADMIN_APPROVAL", row)
r = requests.post(BASE + f"/api/safe-learners/devices/{code_dev}/approve", headers=H, json={}, timeout=30)
ok("admin approves", r.status_code == 200 and r.json().get("activation_status") == "ACTIVE", r.text[:200])
r = requests.get(BASE + "/api/devices/activation-status", headers=CH, params={"hardware_uuid": hw}, timeout=30)
ok("status active", r.status_code == 200 and r.json().get("status") == "ACTIVE", r.text[:200])
r = requests.post(BASE + f"/api/safe-learners/devices/{code_dev}/monitor", headers=H, json={"active": True}, timeout=30)
ok("admin turns monitoring on", r.status_code == 200, r.text[:160])
r = requests.get(BASE + "/api/devices/activation-status", headers=CH, params={"hardware_uuid": hw}, timeout=30)
ok("app sees monitoring flag", r.status_code == 200 and r.json().get("active_monitoring") is True, r.text[:200])
r = requests.post(BASE + f"/api/safe-learners/devices/{code_dev}/monitor", headers=H, json={"active": False}, timeout=30)
ok("admin turns monitoring off", r.status_code == 200, r.text[:160])
r = requests.get(BASE + "/api/devices/activation-status", headers=CH, params={"hardware_uuid": hw}, timeout=30)
ok("app sees monitoring off", r.status_code == 200 and r.json().get("active_monitoring") is False, r.text[:200])
r = requests.post(BASE + "/api/v1/auth/logout", headers=CH, json={}, timeout=30)
ok("logout refused while active", r.status_code == 409, (r.status_code, r.text[:160]))
r = requests.get(BASE + "/api/devices/activation-status", headers=CH, params={"hardware_uuid": hw}, timeout=30)
ok("token still valid after refused logout", r.status_code == 200, r.status_code)
r = requests.post(BASE + f"/api/safe-learners/devices/{code_dev}/deactivate", headers=H, json={}, timeout=30)
ok("admin deactivates", r.status_code == 200 and r.json().get("activation_status") == "DEACTIVATED", r.text[:200])
r = requests.get(BASE + "/api/devices/activation-status", headers=CH, params={"hardware_uuid": hw}, timeout=30)
ok("status deactivated", r.status_code == 200 and r.json().get("status") == "DEACTIVATED", r.text[:200])
r = requests.get(BASE + "/api/safe-learners/students", headers=H, timeout=30)
row = [s for s in r.json()["students"] if s["id"] == code_sid][0]
ok("deactivate turns Activate off", row["activation_allowed"] is False and row["device_id"] is None, row)
r = requests.post(BASE + "/api/v1/auth/logout", headers=CH, json={}, timeout=30)
ok("logout allowed after deactivation", r.status_code == 200, (r.status_code, r.text[:160]))
r = requests.post(BASE + "/api/v1/auth/login", json={"email": code_email, "password": "CodePass1234"}, timeout=30)
ok("sign in again after logout", r.status_code == 200, r.status_code)

# Another school also has STU-00001. Its student must not inherit a lock from
# the active STU-00001 computer in the first school.
r = requests.post(BASE + "/api/safe-learners/admin-signup",
                  json={"email": f"adminb{tag}@example.com", "password": "AdminPass123",
                        "full_name": "School B Admin", "school_name": "School B"}, timeout=30)
ok("second school signup", r.status_code == 201, r.status_code)
HB = {"Authorization": "Bearer " + r.json()["access_token"]}
b_email = f"schoolb{tag}@example.com"
r = requests.post(BASE + "/api/safe-learners/students", headers=HB,
                  json={"full_name": "School B Kid", "class_name": "ss1", "email": b_email,
                        "password": "KidPass1234"}, timeout=30)
ok("add second school student", r.status_code == 201, (r.status_code, r.text[:160]))
r = requests.post(BASE + "/api/v1/auth/login", json={"email": b_email, "password": "KidPass1234"}, timeout=30)
BH = {"Authorization": "Bearer " + r.json()["access_token"]}
r = requests.post(BASE + "/api/v1/auth/logout", headers=BH, json={}, timeout=30)
ok("logout of other school student allowed", r.status_code == 200, (r.status_code, r.text[:160]))
