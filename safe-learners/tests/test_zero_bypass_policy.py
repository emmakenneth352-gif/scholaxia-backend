"""Offline verification for zero-bypass packaging safety.

Checks the installer script and admin UI source only. It never runs the
installer, the guard service or any Windows policy command.

    .venv/Scripts/python.exe safe-learners/tests/test_zero_bypass_policy.py
"""
import os
import re
import sys

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
ISS = os.path.join(ROOT, "safe-learners", "installer", "SafeLearners.iss")
ADMIN_JS = os.path.join(ROOT, "static", "safe-learners-admin", "mvp.js")
ADMIN_HTML = os.path.join(ROOT, "static", "safe-learners-admin", "mvp.html")
MIGRATION = os.path.join(ROOT, "safe-learners", "backend", "migrations", "002_sl_approved_apps.sql")
MIGRATION_POWER = os.path.join(ROOT, "safe-learners", "backend", "migrations", "003_sl_power_command.sql")
PLANNER = os.path.join(ROOT, "safe-learners", "src", "SafeLearners.Core", "EnforcementPlan.cs")
CONSTANTS = os.path.join(ROOT, "safe-learners", "src", "SafeLearners.Core", "Constants.cs")
CONTROL_UI = os.path.join(ROOT, "safe-learners", "src", "SafeLearners.ControlApp", "MainForm.Ui.cs")
CONTROL_FORM = os.path.join(ROOT, "safe-learners", "src", "SafeLearners.ControlApp", "MainForm.cs")
SESSION_AGENT = os.path.join(ROOT, "safe-learners", "src", "SafeLearners.Guard", "SessionAgent.cs")
BACKEND = os.path.join(ROOT, "app", "routers", "sl_mvp.py")

failures = []


def check(name, ok):
    print(("PASS" if ok else "FAIL") + "  " + name)
    if not ok:
        failures.append(name)


def main():
    iss = open(ISS, encoding="utf-8-sig").read()
    code = "\n".join(line for line in iss.splitlines() if not line.lstrip().startswith(";"))

    # Installer must install files + idle auto-start service only. Zero policies.
    for token in ["reg add", "HKLM\\SOFTWARE\\Policies", "SOFTWARE\\Policies\\Google\\Chrome",
                  "USBSTOR", "bcdedit", "reagentc", "DisableTaskMgr", "DisableRegistryTools",
                  "DisableCMD", "NoRun", "Winlogon", "RemovableStorageDevices", "AppLocker"]:
        check("installer does not apply pre-activation rule: " + token, token.lower() not in code.lower())

    check("installer registers SafeLearnersGuard as AUTO_START LocalSystem service",
          "sc.exe" in code and "create SafeLearnersGuard" in code and "start= auto" in code)
    check("installer sets 0ms instant service restart",
          "failure SafeLearnersGuard reset= 0 actions= restart/0/restart/0/restart/0" in code)
    check("installer installs control app, guard and emergency restore",
          "SafeLearners.exe" in code and "SafeLearnersGuard.exe" in code and "SafeLearners_EmergencyRestore.exe" in code)
    check("installer installs the local study-home landing page",
          "study-home.html" in code and "study-home.html" in iss)
    msi_lines = [line for line in code.splitlines() if "msiexec.exe" in line]
    check("installer bundles Chrome Enterprise MSI",
          "vendor\\chrome_enterprise.msi" in code and bool(msi_lines))
    check("installer runs Chrome MSI silently and before the guard service starts",
          bool(msi_lines) and "chrome_enterprise.msi" in msi_lines[0] and
          "/qn" in msi_lines[0] and "/norestart" in msi_lines[0] and
          code.find(msi_lines[0]) < code.find("create SafeLearnersGuard"))
    check("installer does not auto-launch the guard at install except via the service",
          "SafeLearnersGuard.exe" in code and "--session" not in code and "--service" in code)
    check("installer keeps vault/system folders limited to SYSTEM + Administrators",
          "*S-1-5-18:(OI)(CI)F *S-1-5-32-544:(OI)(CI)F" in code and
          "SafeLearners\\system" in code and "*S-1-5-32-545" not in code.split("SafeLearners\\system", 1)[1][:220])

    # Admin dashboard can manage approved apps (live sync source).
    js = open(ADMIN_JS, encoding="utf-8").read()
    html = open(ADMIN_HTML, encoding="utf-8").read()
    check("admin dashboard lists/adds/toggles/deletes approved apps",
          "/sl/admin/approved-apps" in js and "delete-app" in js and "toggle-app" in js and "appForm" in js)
    check("admin nav exposes Approved Sites & Apps", "Approved Sites &amp; Apps" in html)

    migration = open(MIGRATION, encoding="utf-8").read()
    check("migration 002 creates safe_learners.approved_apps",
          "CREATE TABLE IF NOT EXISTS safe_learners.approved_apps" in migration and
          "executable_path" in migration and "uuid" in migration.lower())
    check("migration 002 enables RLS and admin-only writes on approved_apps",
          "ENABLE ROW LEVEL SECURITY" in migration and
          "sl_approved_apps_read" in migration and
          "sl_approved_apps_admin_write" in migration)

    constants = open(CONSTANTS, encoding="utf-8").read()
    planner = open(PLANNER, encoding="utf-8").read()
    check("background engine replaces the [*] allowlist wall with a smart denylist",
          all(p in constants for p in ["about:*", "data:*", "blob:*", "app://*"]) and
          "DefaultBlockedDomains" in planner and "ForceYouTubeRestrict" in planner and
          "DnsOverHttpsMode" in planner and '"URLBlocklist", "1", RegistryValueKind.String, "*"' not in planner)
    check("planner writes hosts fallback for blocked domains",
          "WriteHostsBlock" in open(os.path.join(ROOT, "safe-learners", "src", "SafeLearners.Core", "WindowsPolicies.cs"), encoding="utf-8").read())
    check("emergency restore is allowed while ACTIVE",
          "safelearners_emergencyrestore" in planner)
    check("managed Chrome check parses --user-data-dir instead of substring match",
          "IsManagedChromeCommandLine" in planner and
          "--user-data-dir=" in planner and
          "cmd.Contains(managedChromeDataDir" not in planner)

    # Flexible Managed Desktop + safe power + video lock contract.
    check("planner keeps explorer.exe usable (no explorer kill, no custom shell)",
          "taskkill.exe\", \"/F /IM explorer.exe" not in planner and
          "SetCustomShell(" not in planner and
          "%WINDIR%\\explorer.exe" in planner)
    check("planner defines video file lock and document list",
          "BuildVideoLockValues" in planner and "BlockedVideoProgId" in planner and
          ".mp4" in constants and ".docx" in constants)
    session_agent = open(SESSION_AGENT, encoding="utf-8").read()
    control_ui = open(CONTROL_UI, encoding="utf-8").read()
    control_form = open(CONTROL_FORM, encoding="utf-8").read()
    guard_engine = open(os.path.join(ROOT, "safe-learners", "src", "SafeLearners.Guard", "GuardEngine.cs"), encoding="utf-8").read()
    check("guard has clean shutdown/restart pipe command",
          "PipeCommands.Power" in session_agent and "PipeCommands.Power" in guard_engine)
    check("desktop UI has Shut Down and Restart actions",
          "Shut Down" in control_ui and "Restart" in control_ui and
          "RequestPower" in control_form)
    check("study bar has Shut Down, Restart and Browser buttons",
          "Shut Down" in session_agent and "Restart" in session_agent and "Browser" in session_agent)
    check("desktop app shows Video Locked by Safe Learners Policy for video files",
          "Video Locked by Safe Learners Policy" in open(os.path.join(ROOT, "safe-learners", "src", "SafeLearners.ControlApp", "Program.cs"), encoding="utf-8").read() and
          ".ts" in constants)
    check("admin dashboard manages blocked apps, blocked sites and study timer",
          "/sl/admin/blocked-apps" in js and "/sl/admin/blocked-domains" in js and
          "/timer" in js and "Blocked Apps &amp; Sites" in html)
    check("guard runs a guard-owned study timer in the DPAPI vault",
          "TimerElapsedSeconds" in open(os.path.join(ROOT, "safe-learners", "src", "SafeLearners.Core", "Models.cs"), encoding="utf-8").read() and
          "AdvanceTimer" in guard_engine and "STUDY TIMER COMPLETE" in guard_engine)
    check("companion app shows protection status and timer with tray icon",
          "Protected • Restrictions Active" in control_ui and "TimerText" in control_form and
          "NotifyIcon" in control_form and "HideToTray" in control_form)
    migration_focus = open(os.path.join(ROOT, "safe-learners", "backend", "migrations", "004_sl_focus_engine.sql"), encoding="utf-8").read()
    check("migration 004 adds blocked apps/domains and timer columns",
          "CREATE TABLE IF NOT EXISTS safe_learners.blocked_apps" in migration_focus and
          "CREATE TABLE IF NOT EXISTS safe_learners.blocked_domains" in migration_focus and
          "timer_mode" in migration_focus and "last_timer_elapsed_seconds" in migration_focus)
    check("admin dashboard offers power commands and suite presets",
          "/command" in js and "data-action=\"power\"" in js and "appPreset" in js and "CorelDRAW" in js and "Microsoft Word" in js)
    migration_power = open(MIGRATION_POWER, encoding="utf-8").read()
    check("migration 003 adds pending power command columns",
          "pending_power_command" in migration_power and "pending_power_command_id" in migration_power)
    backend = open(BACKEND, encoding="utf-8").read()
    check("backend queues admin shutdown/restart and clears it on ack",
          "/sl/admin/devices/{device_id}/command" in backend and
          "last_power_command_id" in backend and
          "device.power_command_queued" in backend)
    check("backend refuses to approve video player apps",
          "wmplayer.exe" in backend and "clipchamp.exe" in backend)

    print()
    if failures:
        print(f"{len(failures)} CHECK(S) FAILED")
        sys.exit(1)
    print("ALL ZERO-BYPASS PACKAGING CHECKS PASSED")


if __name__ == "__main__":
    main()
