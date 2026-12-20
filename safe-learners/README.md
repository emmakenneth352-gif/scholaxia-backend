# Safe Learners Ecosystem MVP

A unified Safe Learners codebase: hardened FastAPI + PostgreSQL backend,
Windows desktop control app (`SafeLearners.exe`), LocalSystem guard service
(`SafeLearnersGuard.exe`), production installer (`SafeLearners_Setup.exe`),
emergency recovery utility (`SafeLearners_EmergencyRestore.exe`) and an Admin
Web Control Dashboard in Deep Forest Green `#0B3D2E` + White `#FFFFFF`.

Google Chrome is enforced through Windows Chrome Enterprise Policies
(`HKLM\SOFTWARE\Policies\Google\Chrome`) and the guard service.

## Repository layout

```
safe-learners/
  src/
    SafeLearners.sln
    SafeLearners.Core/            shared Ed25519 verification, models, API client,
                                  DPAPI vault, Chrome policy writer, OS lockdown/rollback
    SafeLearners.ControlApp/      -> SafeLearners.exe (login, OTP, activation, buy plans,
                                     status bar, offline unlock, locked window behaviour)
    SafeLearners.Guard/           -> SafeLearnersGuard.exe (--service LocalSystem guard,
                                     --session keyboard hook + study bar, --set-pin)
    SafeLearners.EmergencyRestore/ -> SafeLearners_EmergencyRestore.exe
    SafeLearners.SelfTest/        cross-language crypto/state contract checks
    SafeLearners.Browser/policy.sample.json   backend policy contract sample
  extension/                      Chrome extension "Safe Learners Browser Guard" (MV3)
  ui/study-home.html              always-allowed local landing page (empty allowlist)
  installer/SafeLearners.iss      Inno Setup script (SafeLearners_Setup.exe)
  scripts/build-installer.ps1     publish EXEs + compile installer (+ optional signtool)
  scripts/embed-public-key.py     embed backend Ed25519 public key after key rotation
  backend/migrations/001_sl_mvp.sql  safe_learners schema, indexes, RLS, append-only audit
  backend/migrations/002_sl_approved_apps.sql  admin-approved desktop apps
  tests/
    test_backend_contract.py      existing control-plane contract checks
    test_safe_learners_backend.py existing v3 management checks
    test_sl_mvp.py                MVP API end-to-end checks (SQLite in-memory)
    test_zero_bypass_policy.py    offline installer/UI packaging safety checks
  dist/                           built SafeLearners_Setup.exe + published EXEs
```

Backend integration lives in the main Scholaxia app:

* `app/core/sl_signing.py` — Ed25519 state snapshots, offline unlock tickets, receipts
* `app/core/sl_security.py` — Argon2id passwords/OTPs, 15-minute JWTs, refresh cookie bound to hardware Device ID, rate limiting
* `app/models/sl_mvp.py` — `safe_learners` schema tables: `users`, `otp_verifications`, `devices`, `activation_codes`, `allowed_domains`, `monitoring_sessions`, `tamper_logs`, `subscription_plans`, `payments`, `audit_logs`
* `app/routers/sl_mvp.py` — mounted at `/api` (desktop + admin API + payments)
* `static/safe-learners-admin/mvp.html` + `mvp.css` + `mvp.js` — MVP Admin Control Dashboard at `/safe-learners-admin/mvp.html`

## Anti-trap guarantees

* **No lockdown before ACTIVE**: the installer and `SafeLearners.exe` never
  write Chrome policies, Winlogon Shell, DisableTaskMgr, bcdedit, auto-launch
  or hotkey blockers. Until activation the window is a normal resizable window
  with Minimize, Maximize, Close and `Alt+F4`. The guard service starts idle.
* **Signed ACTIVE only**: `SafeLearnersGuard.exe` locks only for a verified
  Ed25519 `STATE_SNAPSHOT` with `status == ACTIVE` and `is_activated == true`.
  Activation requires BOTH a valid 6-digit user Activation Code AND admin
  approval (or an admin pre-approved code).
* **Empty allowlist never traps**: while ACTIVE, `URLAllowlist` always includes
  `file:///C:/ProgramData/SafeLearners/ui/*` plus the internal schemes
  `about:*`, `data:*`, `blob:*` and `app://*`. With 0 allowed sites Chrome opens
  `study-home.html` ("Study Mode Active — Waiting for Admin Approved Sites")
  and never loops on `blocked://`.
* **Global offline Admin Unlock (`Ctrl + Shift + Alt + U`)**: wired in both
  `SafeLearners.exe` (`RegisterHotKey`) and the guard session agent
  (`WH_KEYBOARD_LL`, never blocked). Opens the Admin Offline Unlock modal.
  A valid Ed25519-signed Offline Unlock Ticket or the local Master Recovery PIN
  immediately removes all Chrome policies, restores `explorer.exe`, sets
  `DisableTaskMgr = 0`, restores `bcdedit` recovery, unlocks closing and
  transitions state to `DEACTIVATED`. Old ACTIVE snapshots issued before the
  unlock are rejected (replay protection), and the next heartbeat reports the
  unlock to the backend.

## Desktop flow

1. Install `SafeLearners_Setup.exe` (optionally set a Master Recovery PIN in
   the wizard). It silently installs the bundled Google Chrome Enterprise
   64-bit MSI first, then opens `SafeLearners.exe` as a normal window.
2. Create an account (Full Name, Email, Password, Role, monitored-session
   consent), receive the 6-digit OTP (10-minute expiry, Argon2id hash, max 5
   attempts), verify it, then sign in.
3. On the dashboard enter the 6-digit Activation Code generated in the Admin
   Dashboard. Device binds to the hardware fingerprint (MachineGuid + BIOS +
   baseboard + CPU hash). Status becomes `AWAITING_ADMIN_APPROVAL`.
4. Admin clicks **Approve / Activate** (or the code was pre-approved) → the
   device gets a signed `ACTIVE` snapshot. Within about 2 seconds:
   Sign Out is hidden/disabled and logout API returns 409; the guard applies
   Chrome Enterprise Policies, opens managed Chrome as a normal resizable
   window with `--user-data-dir="C:\ProgramData\SafeLearners\ChromeData"`,
   starts the study bar/session agent and **Flexible Managed Desktop**
   enforcement. `explorer.exe`, the Start menu, documents and approved apps
   stay usable. The control app is a normal window with **Open Browser**,
   **Minimize**, **Shut Down** and **Restart** buttons; the persistent study
   bar has **Safe Learners**, **Browser**, **Shut Down** and **Restart**.
   Admin can also queue a clean shut down or restart from the dashboard.
5. Buying a plan opens an isolated payment window; payment domains
   (`checkout.paystack.com`, `standard.paystack.co`, `checkout.flutterwave.com`)
   are whitelisted only for the checkout session and removed when it closes.
   Subscription days are added only after server-side verification or a
   verified webhook, and the device receives a signed receipt.
6. Admin **Deactivate Computer** sends a signed `DEACTIVATED` snapshot → guard
   removes Chrome policies, restores Explorer shell/Task Manager/Registry/
   bcdedit/USB/monitors/AppLocker, restores the saved video file associations,
   kills the managed browser and session agent, re-enables Sign Out and window
   Close. Uninstall runs the emergency restore silently.

## Guard enforcement details (`SafeLearnersGuard.exe`)

* Windows service (`sc create ... binPath= "\"...\SafeLearnersGuard.exe\" --service" start= auto`),
  `sc failure ... actions= restart/0/restart/0/restart/0` instant restart.
* Watchdog every 250 ms (50 ms enforcement tick + WMI `Win32_ProcessStartTrace`
  interceptor): relaunches `SafeLearners.exe`, the session agent and
  `explorer.exe` if they stop; reopens managed Chrome only when asked (startup,
  **Browser** / **Open Browser**, or Admin Open URL), so closing the browser
  does not trap the desktop. Kills unmanaged Chrome browser processes and every
  unapproved process with a default-deny policy (consoles, Task Manager,
  Registry tools, MMC snap-ins, script hosts, other browsers, Edge/Firefox/
  Brave/Opera/TikTok/WhatsApp/Discord/Telegram/Steam/Store/Settings/Control
  Panel/remote tools/recorders/VPNs/video players). Only Safe Learners,
  managed Chrome, Explorer/core Windows processes and admin-approved desktop
  apps (`approved_apps` in the signed snapshot, e.g. Microsoft Office,
  CorelDRAW) can run.
* Chrome policies: `URLBlocklist 1="*"`, dynamic `URLAllowlist` (landing page,
  internal schemes `about:*`, `data:*`, `blob:*`, `app://*`, allowed domains,
  temporary payment domains), `IncognitoModeAvailability=1`,
  `DeveloperToolsAvailability=2`, `BrowserAddPersonEnabled=0`,
  `BrowserGuestModeEnabled=0`, `ExtensionInstallBlocklist 1="*"`,
  `DownloadRestrictions=3`, `PrintingEnabled=0`,
  `DefaultBrowserSettingEnabled=0`, `PasswordManagerEnabled=0`.
  Allowlist updates are written live (Chrome re-reads policies without restart).
* Flexible Managed Desktop OS policy: `explorer.exe` stays the shell and is
  NOT killed. `DisableTaskMgr=1`, `DisableRegistryTools=1`,
  `DisableLockWorkstation=1`, `NoRun=1`, `NoClose=0`, `NoWinKeys=0`,
  `NoViewContextMenu=0`, `DisableCMD=2`, `USBSTOR\Start=4` + Removable Storage
  `Deny_All=1` for removable disks, CD/DVD and WPD/MTP phones + mounted USB
  drives ejected with `mountvol /P`, `HiberbootEnabled=0` (Fast Startup off),
  `reagentc /disable`, `bcdedit {default} bootmenupolicy legacy`,
  `recoveryenabled No`, `{bootmgr} displaybootmenu no`, `SetDisplayConfig`
  Primary Display Only + `DisplaySwitch /internal`, NTFS ACLs (SYSTEM/Admins
  full, Users read/execute, vault and system state SYSTEM/Admins only). The
  low-level keyboard hook only blocks bypass keys (Ctrl+Shift+Esc, Ctrl+Esc,
  Ctrl+Shift+I, Win+R, Win+X, Win+L); Windows key, Start menu, Alt+Tab and
  Win+E stay available. On Pro/Education/Enterprise AppLocker default-deny
  allows Safe Learners, Chrome, Explorer/Notepad/WordPad, approved apps and
  core Windows processes, and removes any old Shell Launcher setting. Windows
  Home uses the WMI process interceptor default-deny fallback.
* **Safe shutdown/restart**: Shut Down and Restart buttons (control app +
  study bar + optional Admin dashboard command) send a pipe command to the
  guard, which runs `shutdown /s /t 0` or `shutdown /r /t 0` for a clean
  Windows shutdown. `DisableLockWorkstation=1` still blocks Win+L, but the
  Start menu power options stay enabled.
* **File-type lock**: while ACTIVE, `HKLM\SOFTWARE\Classes\.mp4` (and
  `.mkv .avi .mov .wmv .flv .webm .m4v .3gp`) point to the
  `SafeLearners.BlockedVideo` handler (`SafeLearners.exe --blocked-file`),
  which shows **Blocked by Study Policy** and logs the attempt. Video players
  and video-file command lines are also blocked. Document types (`.doc .docx
  .xls .xlsx .ppt .pptx .pdf .txt .rtf .csv`) keep their normal associations.
  The old associations are backed up in `C:\ProgramData\SafeLearners\system\
  media-assoc-backup.json` and restored on Deactivate/offline unlock/restore.
* While ACTIVE the control app stays a normal resizable window (no borderless
  kiosk wall), hides Sign Out and blocks window close. Deactivation or
  `Ctrl+Shift+Alt+U` unlocks roll back every registry value, Chrome policy,
  video association, boot/recovery setting, ACL and process rule.
* State is kept by the service in `C:\ProgramData\SafeLearners\vault.dat`
  (DPAPI `LocalMachine` scope, SYSTEM/Administrators-only ACL). It stores
  `is_activated`, `is_monitored`, allowed domains and `approved_apps`, so a
  reboot resumes lockdown and monitoring before user login while ACTIVE.
* Monitoring: when the admin turns **Active Monitoring** ON, the guard pushes
  the flag and the control app captures the primary screen (including the
  managed Chrome window) every 2 seconds, uploads JPEG frames to
  `/api/sl/device/monitoring/frame`, and the Admin Dashboard shows the live
  frame feed. The student bar shows the non-dismissible
  “Monitored Study Session Active” badge.

## Chrome extension — Safe Learners Browser Guard

The Chrome extension in `safe-learners/extension/` applies the browser policy
through Manifest V3 Declarative Net Request rules and a YouTube content
script. It does not need OS lockdown and does not change Windows policies.

* **Blocked categories:** adult / pornographic sites (186 domains + explicit
  URL/search regexes), social media, chat and dating sites (84 domains), ads
  and ad trackers (110 domains + `adservice.google.*`), and video streaming /
  short-video sites (72 domains). Adults also cover explicit search queries.
* **YouTube (not blocked, filtered):** home, feeds, Trending, Gaming,
  Playables, Shorts and YouTube Music are redirected to Safe Learners study
  pages. Search is allowed only when the query names an educational subject,
  exam or topic (`algebra tutorial`, `WAEC physics revision`, `JAMB past
  questions`). Search results and related videos are filtered to educational
  items. Watch, playlist and `/live` pages are checked by title, channel and
  description. Educational channels and subject keywords are in
  `extension/policy/policy-data.json`.
* **Ads on YouTube:** ad slots and Shorts shelves are hidden with CSS and
  `content/youtube-guard.js` clicks skip buttons and mutes or skips video ads
  while the ad is showing.
* **Approved study sites:** the options page stores the school allowlist
  (default: khanacademy.org, wikipedia.org, openstax.org, desmos.com, plus
  more). An approved domain overrides a category block and is shown on blocked
  pages, the popup and the study search.
* **Counters:** the popup shows blocked counts per category. The service
  worker serializes dynamic allowlist rule updates and stores counters and
  recent blocks in `chrome.storage.local`.

### Load the extension in Chrome (test)

1. Open `chrome://extensions`.
2. Turn on **Developer mode**.
3. Click **Load unpacked** and select the `safe-learners/extension` folder.
4. Open the extension popup and use **YouTube Study Search**.

The manifest has a fixed public `key`, so the extension ID is always
`ldhlkgjahehcdgonejepofgckkcghedp`. The private signing key is local only in
`safe-learners/extension/.keys/` (ignored by git).

### Edit the policy and rebuild

Edit `extension/policy/policy-data.json`, then run:

```bash
.venv/Scripts/python.exe safe-learners/scripts/build_extension_rules.py
.venv/Scripts/python.exe safe-learners/scripts/test_extension.py
```

The build script validates the data and generates `policy/policy-data.js`,
`rules/{adult,social,ads,video,youtube}.json` and the blocked pages. The test
script checks the manifest, rule schema, regex safety, protected YouTube
domains and sample URLs, then runs 81 policy-engine checks in headless Chrome.

### Managed Chrome note

For a device in ACTIVE mode, the guard still applies Chrome Enterprise
policies. `ExtensionInstallBlocklist` currently blocks all extensions, so this
extension is not yet force-installed in the managed Chrome profile. The next
step is to pack the extension as a CRX, host it (or the backend) for Chrome
`ExtensionSettings` force-install, and allowlist its ID in
`WindowsPolicies.ApplyChromePolicy`. Until then, install it for testing only
with **Load unpacked** on a normal Chrome profile.

### Known MVP limitations / next steps

* Live monitoring currently uses encrypted HTTPS JPEG frame upload + 2-second
  polling instead of WebRTC/HLS media streaming. The backend endpoints are
  isolated so an SFU/WebRTC transport can replace frame polling without
  changing the dashboard or activation contract.
* **Windows Home vs Pro/Enterprise caveats**:
  * Windows Pro/Enterprise/Education: AppLocker is kernel-enforced at process
    start, so unapproved apps are stopped before they run. Explorer stays the
    shell and cannot bypass AppLocker or Chrome `URLBlocklist`; Chrome is
    still restricted to the approved site list. AppLocker depends on the
    AppLocker cmdlets/service being present (not on Windows Home).
  * Windows Home: AppLocker is not available. App blocking relies on the WMI
    process-start interceptor + 50/250 ms watchdog (a short flash of a blocked
    window is possible before it is killed). Explorer stays usable, so the
    Start menu/desktop are available; Chrome policies are still enforced by
    Chrome Enterprise policy registry keys, and approved apps are allowed by
    the process policy. Video file associations and process-command checks
    work on Home and Pro; however a renamed video file or a video played
    inside an approved app cannot be fully prevented on Home without AppLocker
    or a kernel filter. Do not treat Home as a hard security boundary.
  * Explorer is intentionally allowed in both editions. Bypass protection
    comes from Chrome Enterprise policies (managed profile only for Chrome),
    the default-deny process policy, blocked Task Manager/Registry/CMD/Run,
    disabled USB/boot recovery, and the admin-controlled allowlists.
* `SafeLearnersGuard.exe` was compiled and its crypto/state code was tested on
  this machine, but the live lockdown was not executed on the host machine
  (to avoid locking the developer computer). Validate the full ACTIVE → unlock
  cycle on a disposable Windows 10/11 VM before fleet rollout.
* The desktop control app and dashboard share the Prelude/backend API; existing
  Scholaxia admin endpoints remain available at `/api/safe-learners/*`.

## Backend setup

```bash
# from the repository root
.venv/Scripts/python.exe -m pip install -r requirements.txt aiosqlite
# 1. Create schema, RLS policies, append-only audit trigger and default plans
psql "$DATABASE_URL" -f safe-learners/backend/migrations/001_sl_mvp.sql
psql "$DATABASE_URL" -f safe-learners/backend/migrations/002_sl_approved_apps.sql
psql "$DATABASE_URL" -f safe-learners/backend/migrations/003_sl_power_command.sql
# 2. Configure env (see app/core/config.py):
#    SL_ADMIN_SETUP_KEY=<strong value>      (admin self-registration header)
#    PAYSTACK_SECRET_KEY / FLUTTERWAVE_SECRET_KEY / FLUTTERWAVE_SECRET_HASH
#    SL_MVP_MOCK_PAYMENTS=true   only for local testing
#    SL_MVP_EXPOSE_OTP=true      only for local testing (or DEBUG=true)
# 3. Run the backend
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Bootstrap the first admin account (verified OTP required), using the setup
key header:

```bash
curl -X POST http://127.0.0.1:8000/api/sl/auth/register \
  -H "Content-Type: application/json" -H "x-admin-setup-key: <SL_ADMIN_SETUP_KEY>" \
  -d '{"full_name":"School Admin","email":"admin@school.edu.ng","password":"StrongPass123!","role":"admin","consent_monitored":true}'
```

Then verify the OTP and sign in at `/safe-learners-admin/mvp.html`. The
desktop app tries `SL_API_URL` first, then the public Render backend
`https://scholaxia1.onrender.com`, then the LAN test backend
`http://192.168.96.202:8000`, then `http://127.0.0.1:8000`. Set `SL_API_URL`
to point a device at another backend.

### Key management

`app/core/sl_signing.py` derives the Ed25519 key from `SECRET_KEY` via HKDF
(or from 32-byte base64 `SL_SIGNING_KEY_SEED`). The matching public key is
embedded in `SafeLearners.Core/Constants.cs`
(`RrwrCKKFWb/hvAvshazosSnxkHyLHcOnvQvEdFq5TOQ=`, kid `644f651ad49ea805`).
After rotating the signing key, run:

```bash
.venv/Scripts/python.exe safe-learners/scripts/embed-public-key.py
powershell -NoProfile -ExecutionPolicy Bypass -File safe-learners/scripts/build-installer.ps1
```

### API summary

Auth: `POST /api/sl/auth/register`, `/verify-otp`, `/resend-otp`, `/login`,
`/refresh` (HttpOnly cookie bound to `X-Device-ID`), `/logout` (409 while a
device is ACTIVE).
Device: `POST /api/sl/device/activate`, `GET /api/sl/device/status`,
`POST /api/sl/device/heartbeat`, `/tamper-logs`, `/monitoring/frame`.
Plans/payments: `GET /api/sl/plans`, `POST /api/payments/initialize`,
`GET /api/payments/verify/{reference}`, `POST /api/payments/webhook/paystack`,
`POST /api/payments/webhook/flutterwave`.
Admin (`/api/sl/admin/...`): `dashboard`, `devices`, `devices/{id}/approve`,
`deactivate`, `offline-unlock-ticket`, `monitor`, `open-url`, `activation-codes`,
`domains`, `approved-apps`, `tamper-logs`, `monitoring/sessions`,
`monitoring/{id}/frame`, `plans`, `transactions`, `subscriptions/{id}/grant`,
`audit-logs`.

## Tests

```bash
.venv/Scripts/python.exe safe-learners/tests/test_backend_contract.py
.venv/Scripts/python.exe safe-learners/tests/test_safe_learners_backend.py
.venv/Scripts/python.exe safe-learners/tests/test_sl_mvp.py
.venv/Scripts/python.exe safe-learners/tests/test_zero_bypass_policy.py
# offline C# policy + rollback checks (in-memory registry, no host changes)
DOTNET_ROOT="$HOME/.dotnet" safe-learners/src/SafeLearners.SelfTest/bin/Release/net8.0-windows/SafeLearners.SelfTest.exe --policy
```

## Build & sign

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File safe-learners/scripts/build-installer.ps1
```

Set `SL_CERT_PFX` (and optionally `SL_CERT_PASSWORD`) to Authenticode-sign the
EXEs and installer with `signtool.exe` (SHA-256 + DigiCert timestamp).
The installer is produced at `safe-learners/dist/SafeLearners_Setup.exe`.
