# Scholaxia Security Hardening — Phases 2–12 Report

Date: 2026-12-29
Branch: `security-hardening` (local only; not pushed, not deployed)
Base: `main` at `35b0dbc`

This report lists what changed in code, what was checked, and what still needs a
manual step on Render, Cloudflare, or by a person. No production system was
changed. No secret values are written here.

## Phase 2 — Safety net

- New branch `security-hardening` created from `main`. Unrelated local work
  (Study Devices, Flutter edits, zips, screenshots) stayed uncommitted.
- Automated scanners (Bandit, pip-audit, Gitleaks, Semgrep, ZAP) are not
  installed on this PC and were not run. `pip-audit` / `bandit` / `gitleaks`
  should be run in CI or a dev machine before deploy.
- Dependency pins tightened in `requirements.txt`:
  - `python-jose` 3.3.0 → 3.4.0 (jose advisories)
  - `python-multipart` 0.0.9 → 0.0.18 (multipart DoS advisories)
  - `stripe` → `==17.1.0`, `Pillow` → `==13.0.0`, `livekit-api` → `==2.0.1`
  - These match versions already present in `.venv`.
- Backup helper added: `scripts/backup_db.sh` (pg_dump → gzip → GPG AES-256,
  keeps newest 14). Usage:
  ```
  DATABASE_URL="..." BACKUP_DIR="/secure/backups" BACKUP_PASSPHRASE="..." scripts/backup_db.sh
  ```
  Restore test: `gpg --decrypt file.dump.gpg | gunzip | pg_restore --clean -d <scratch_db>`
- Checks that were run (see "Verification" below): `compileall`, helper smoke
  test, HTTP TestClient smoke test.

## Phase 3 — Deployment hardening (mostly manual)

Done in repo:
- `render.yaml`: `healthCheckPath: /health`; `ADMIN_SETUP_KEY` and
  `SL_ADMIN_SETUP_KEY` listed as dashboard-only secrets; `ALLOWED_ORIGINS` set
  to the Scholaxia origins instead of `["*"]`.
- Startup now logs a warning when `SL_ADMIN_SETUP_KEY`, `ADMIN_SETUP_KEY` or
  `SECRET_KEY` (under 32 chars) are missing/weak in non-DEBUG mode.

Manual steps (cannot be done from code):
1. Render → `scholaxia-api` → Environment:
   - Set `ADMIN_SETUP_KEY` and `SL_ADMIN_SETUP_KEY` to long random values.
     Confirm they are NOT `change-me` or blank.
   - Confirm `SECRET_KEY` is a generated 32+ character value.
   - Set `ALLOWED_ORIGINS` to the JSON list of allowed origins if it is still
     `["*"]`.
2. Render → `scholaxia-db`: free plan has limited backup retention. Upgrade to
   a paid plan with managed backups, or run `scripts/backup_db.sh` on a daily
   schedule from a secure machine and store the file off-site.
3. Cloudflare (if the domain is on Cloudflare): enforce HTTPS (Always Use
   HTTPS), add rate-limit rules on `/api/v1/auth/login`, `/api/v1/auth/otp/send`
   and `/api/v1/school-portal/*/login`, enable WAF managed rules, and set
   `CF-Connecting-IP` handling (the app already prefers that header).

## Phase 4 — Authentication (C-1..C-5, H-1, H-2, M-1, M-3)

- **Debug routes removed** (C-2): `/db-check`, `/debug-posts`, `/debug-sia`
  deleted from `app/main.py`; the SPA catch-all returns 404 for them.
  `/health` now returns only `{"status": "ok" | "degraded"}`.
- **Login rate limits** (C-3): new `app/core/rate_limit.py` (Redis counter with
  in-process fallback). Applied to:
  - `POST /api/v1/auth/login` and `/auth/login-form`: 5 failures / 15 min per
    account, 20 / 15 min per IP. Successful login clears the account counter.
  - `POST /api/v1/school-portal/{slug}/login`: same limits per school+account
    and per IP. Successful portal login now bumps `token_version` so old portal
    sessions stop working.
  - Login error messages are now generic ("Incorrect login details…").
- **OTP hardening** (C-4):
  - `_generate_otp` uses `secrets.randbelow` (was `random.choices`).
  - `verify_otp` counts wrong guesses; after `OTP_MAX_ATTEMPTS` (default 5) the
    code is destroyed.
  - `/auth/otp/send`: 5 requests / 15 min per email and 20 / 15 min per IP.
    Unknown email for login/reset returns the same generic "if the account
    exists" answer (no enumeration).
  - `/auth/password/reset`: unknown email returns the same "Invalid or expired
    OTP" answer, enforces the password policy, and bumps `token_version` so
    old sessions fail.
  - `/auth/otp/send` and signup no longer leak email-provider error text to the
    client.
- **Default secrets removed** (C-5): `ADMIN_PASSWORD`, `ADMIN_INVITE_CODE`,
  `SL_ADMIN_SETUP_KEY` defaults are now empty. Main admin bootstrap now refuses
  to run unless `ADMIN_SETUP_KEY` is set in the environment; the setup key is
  compared with `secrets.compare_digest`. Safe Learners admin signup already
  rejected an empty key.
- **Passwords** (H-1): `app/core/security.py` now hashes with Argon2id
  (`argon2-cffi`). Old bcrypt hashes still verify and are upgraded on the next
  successful login (student login and school portal login). New shared password
  policy (`validate_password`: 8–128 chars, letter + number, blocks common
  passwords, sequences, email/name matches) is applied to signup start, legacy
  student/kind signup, password reset, developer signup, admin register,
  sub-admin create, school admin registration and school teacher create/edit.
- **Admin tokens & refresh** (H-2, M-3):
  - Admin access tokens now expire in `ADMIN_ACCESS_TOKEN_EXPIRE_MINUTES`
    (default 60) instead of 7 days.
  - New `POST /api/v1/auth/refresh`: validates the refresh token, checks
    `sv` against `token_version`, rotates both tokens.
  - JWTs now carry `iss` and `aud`. Older tokens without them still work until
    they expire.
- **MFA (TOTP, opt-in per account)**: new `app/core/mfa.py` and endpoints
  `GET /auth/mfa/status`, `POST /auth/mfa/setup`, `POST /auth/mfa/enable`,
  `POST /auth/mfa/disable`. When enabled, password login requires `mfa_code`
  (returns `{"code": "MFA_REQUIRED"}` first). Secrets are stored in
  `auth_transient_records` under `mfa:<user_id>` (no schema migration needed).
  MFA is NOT forced for admins. Force-enrolment and step-up re-auth for
  destructive admin actions are still open (see Residual work).
- **Security events** (M-2): new `security_events` table model and
  `app/core/security_events.py` helper. Login success/failure, portal login,
  OTP failures, password resets and MFA changes are recorded (DB row + log
  line). Redaction: only ids, emails, IPs and reason codes are stored.

## Phase 5 — Access control

- **Live-class WebSocket (C-1)**: `/ws/live-class/{room_id}` now requires
  `?token=<access JWT>` or `Authorization: Bearer <JWT>`. The server verifies
  the token, loads the user from the DB, checks `is_active` and
  `token_version`, derives role from the DB, looks up the class by `room_id`,
  and allows only: the class teacher, admins, approved teachers, or students
  with an active attendance row / invite / delivered access code / passing the
  same visibility rules as the REST join endpoint. Query params `user_id`,
  `role`, `display_name` are ignored. Invalid calls are closed with code 4401.
- Clients updated to send the token: `static/app/js/classroom.js`,
  `website/js/classroom.js`, `scholaxia-desktop/renderer/js/classroom.js`,
  `lib/api/api_endpoints.dart`, `lib/screens/student/classes/live_class_screen.dart`.
  The Flutter app must be rebuilt for the new query parameter.
- **Automated cross-school IDOR tests**: not added (no backend pytest harness
  in the repo). The code review spot check found consistent `require_school_staff`
  + `_campus` checks. Run the two-school test matrix in Phase 11 before relying
  on it.

## Phase 6 — Database

- `app/core/database.py` now sets `ssl="require"` for remote PostgreSQL hosts
  (hostname contains a dot and is not localhost). Render's internal hostname has
  no dot, so internal connections are unchanged.
- Backup script and restore steps: see Phase 2.
- Least-privilege DB role check: not done (Render gives one app role). Review
  on the Render dashboard if the plan allows custom roles.

## Phase 7 — API / web hardening

- **Security headers** (H-3): new `SecurityHeadersMiddleware`: nosniff,
  `X-Frame-Options: SAMEORIGIN`, Referrer-Policy, Permissions-Policy,
  Cross-Origin-Opener-Policy, HSTS, and report-only CSP on HTML responses.
- **Host allow-list** (H-3/M-1): `HostGuardMiddleware`. Allows
  `TRUSTED_HOSTS` patterns (default `scholaxia.com`, `*.scholaxia.com`,
  `scholaxia1.onrender.com`, localhost/127.0.0.1/testserver) plus active school
  custom domains (cached 5 min). Other hosts get 400. `X-Forwarded-Host` is no
  longer trusted.
- **CORS allow-list** (H-4): default origins are scholaxia.com,
  www.scholaxia.com, scholaxia1.onrender.com and local dev origins, plus regex
  for `https://*.scholaxia.com`. `["*"]` in `ALLOWED_ORIGINS` still re-enables
  wildcard if an operator needs it.
- **Request size cap** (H-6): `BodySizeLimitMiddleware` rejects POST/PUT/PATCH
  bodies over `UPLOAD_MAX_REQUEST_BYTES` (default 25 MB) with 413.
- **Upload helper** (H-6): `app/core/upload_guard.py`
  (`read_upload_limited`: byte cap via streaming read, extension allow-list,
  magic-byte check). Applied to the school question-bank preview
  (`/school-uploads/.../preview`), which previously did an unbounded
  `await file.read()`. Limit default 10 MB (`UPLOAD_MAX_BYTES`).
- `/uploads` is still a public static mount (residual risk).

## Phase 8 — Payments

- No payment grant code was changed in this pass. The earlier review found
  Paystack HMAC-SHA512 verification with constant-time compare and Flutterwave
  server-side verification with amount checks. Full grant-path review,
  idempotency audit and reconciliation report remain open (Phase 11/Residual).

## Phase 9 — CBT / AI / files

- No code change in this pass beyond the upload guard. AI quotas, prompt
  injection controls, CBT server-side timing checks and moving private uploads
  out of the public `/uploads` mount remain open.

## Phase 10 — Monitoring

- `security_events` table + structured `SECURITY action=...` log lines added
  (Phase 4). Alert rules are not configured: on Render, add a log alert for
  `SECURITY action=auth.login result=fail` volume and for `auth.mfa_disable`.
  Review `security_events` during incident response.

## Phase 11 — Testing

Checks run on this machine (Python 3.11 venv):
1. `compileall -q app` → OK.
2. Helper smoke: Argon2id hash/verify, bcrypt legacy verify + upgrade,
   password policy rejects weak samples, TOTP generate/verify, JWT `iss`/`aud`,
   admin token shorter than student token, rate limiter record/peek/clear/guard,
   app import, routes removed, middleware present → `SMOKE_OK`.
3. HTTP TestClient (SQLite URL, no production data):
   - `/health` 200 `{"status": "ok"}`
   - `/db-check`, `/debug-posts`, `/debug-sia` → 404
   - security headers present
   - CORS: evil origin gets no allow-origin; scholaxia.com and school subdomain allowed
   - Host header `evil.example` → 400
   - live-class WebSocket without token → closed (`WebSocketDisconnect`)
   → `HTTP_CHECK_OK`

Not tested: PostgreSQL-specific paths (Argon2 rehash inside login, MFA storage,
WS token flow against a real room, uploads, payments), browser UI, live site.

Pen-test checklist for staging before production (not run here):
- SQLi: login identifier, admin search, school filters.
- XSS: community post, profile name, school site fields.
- CSRF: state-changing cookie routes (Safe Learners refresh cookie).
- SSRF: URL import/upload fields, webhooks.
- IDOR: school A token reading school B students, exams, teachers, uploads.
- Authz bypass: student calling teacher/admin endpoints; sub-admin scope.
- Privilege escalation: role fields in signup/profile update.
- Payment replay: Paystack/Flutterwave webhook replay, amount tampering.
- Tenant leakage: search/live-class/community across schools.
- Rate limits: 6 wrong passwords → 429; 6 wrong OTPs → code destroyed.
- WS: no token, student token with `role=teacher`, other user's id → rejected.

An independent external tester is still recommended.

## Phase 12 — Production deploy (manual, not done)

Do not deploy until the Render env steps above are done and the branch is
reviewed. Suggested order:
1. Back up the database (`scripts/backup_db.sh` or Render backup).
2. Merge `security-hardening` and deploy on Render.
3. Immediately check: `/health`, login for a test student, school portal login,
   school landing page, live class join (web + rebuilt app), an upload preview.
4. Rollback: Render → Deploys → choose previous deploy, or
   `git revert` the merge commit.

Note: all users keep their passwords (bcrypt hashes upgrade on next login).
Existing JWTs without `iss`/`aud` keep working until they expire. Old live
class clients that do not send `?token=` will fail to connect until updated.

## Residual work (not done in this pass)

- Force MFA enrolment for admin accounts; step-up re-auth for delete/refund/
  role change/result edits.
- Refresh-token revocation store / reuse detection beyond `sv` rotation.
- OTP store uses DB; confirm Redis-based limiter is shared in production
  (in-process fallback is per worker).
- Cross-school IDOR automated tests and any fixes they reveal.
- Payment grant-path review, idempotency keys, reconciliation report.
- AI quotas, prompt-injection controls, CBT timing/duplicate-submit checks.
- Move private uploads out of public `/uploads`; stream-read every upload route
  with `read_upload_limited`.
- Cloudflare WAF/rate-limit rules, Render DB backup plan, log alerts.
- Independent penetration test.
