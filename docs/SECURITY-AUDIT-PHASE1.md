# Scholaxia Security Hardening — Phase 1 Audit Report

Date: 2026-12-29
Scope: backend code in `Scholaxia1-1` (FastAPI), static front ends, deployment config.
Mode: code review only. No code was changed. No production system was tested or touched.
No secret values are shown in this report.

## 1. What was audited, and what was not

Inspected:

- `app/main.py` (routing, CORS, debug routes, static serving)
- `app/core/` (`security.py`, `deps.py`, `config.py`, `database.py`, `api_key_auth.py`, `school_pin.py`, `sl_security.py`, `device_tickets.py`)
- `app/routers/auth.py`, `school_office.py`, `school_cbt.py` (student login), `admin.py` (bootstrap), `sl_mvp.py` (auth, cookies, webhooks), `paystack_payments.py`, `paystack_service.py`, `flutterwave_payments.py`, `external_exams.py`, `school_uploads.py`, `sl_admin.py` (monitoring socket)
- `app/websockets/live_class_ws.py`
- `app/services/otp_service.py`, `app/models/auth_transient.py`
- `requirements.txt`, `render.yaml`, `.env.example`, tracked files list
- Existing tests (`test/` has 1 Flutter widget test; backend tests exist as ad-hoc scripts at repo root, not a pytest suite)

Not yet done (needs Phase 2+ or staging):

- Automated scanners were not run (Bandit, pip-audit, Semgrep, Gitleaks, ZAP are not installed in `.venv`).
- No live endpoint was probed for SQL injection, XSS, IDOR, or privilege escalation.
- No systematic review of every one of ~48k lines of router code. Payment, CBT, marketplace, library, AI tutor and multi-tenant isolation need targeted review in their phases.
- No database, Render dashboard or Cloudflare configuration was inspected (no credentials, and I did not open external accounts).

## 2. Hosting reality check (important)

The PRD says Hostinger. The repository and the live checks point to **Render** instead:

- `render.yaml` defines the web service `scholaxia-api`, a Render PostgreSQL database `scholaxia-db`, and Redis.
- Live responses come from `scholaxia1.onrender.com` with `x-render-origin-server: uvicorn` and `server: cloudflare`. Cloudflare already sits in front.
- No Hostinger config, VPS, SSH or firewall files exist in the repo.

So Phase 3 "Hostinger server hardening" (SSH keys, firewall, fail2ban, OS updates) cannot be done on this PC. Render and the Render database are managed. Server hardening must be done with the controls Render gives (env vars, private networking, health checks, plan-level backups), plus Cloudflare rules. I need you to confirm whether the production backend is Render-only, or if a Hostinger VPS also runs a copy.

## 3. Findings

Severity scale: Critical = take over accounts or data now; High = serious risk, fix first; Medium = real weakness; Low = hardening.

### CRITICAL

**C-1. Live class WebSocket trusts the client for identity and role**
- Files: `app/main.py` `live_class_ws` (query params `user_id`, `role`, `display_name`); `app/websockets/live_class_ws.py` `live_class_endpoint`, `connect`.
- Issue: The WebSocket accepts any `user_id` and `role` from the URL. It never checks a JWT. A student (or anyone) can connect as `role=teacher` or as another user, join any `room_id`, read chat/whiteboard, get teacher controls, and appear as that user.
- Fix: Require the access token (header or query token) on connect, verify it with `decode_token` + DB user check + `token_version`, derive `user_id` and `role` from the DB, and check room membership/school.
- Verify: Connect without a token → rejected. Connect with a student token and `role=teacher` → treated as student. Connect with another user's id → rejected.

**C-2. Unauthenticated debug endpoints expose database schema, data and stack traces**
- File: `app/main.py` — `GET /db-check`, `GET /debug-posts`, `GET /debug-sia`. `GET /health` also returns `database_host` and `student_ui_dir`.
- Issue: `/db-check` lists every table name. `/debug-posts` returns community rows and a full traceback. `/debug-sia` returns a traceback. None need login. On a public host this is free reconnaissance and leaks internal paths.
- Fix: Delete `/db-check`, `/debug-posts`, `/debug-sia`. Reduce `/health` to `{"status": "ok"}` (keep DB check internal).
- Verify: The three paths return 404; `/health` has no host or path fields.

**C-3. No brute-force protection on the main login and school portal login**
- Files: `app/routers/auth.py` `_login_user` / `/auth/login` / `/auth/login-form`; `app/routers/school_office.py` `portal_login` (`POST /school-portal/{slug}/login`).
- Issue: There is no rate limit, lockout, attempt counter or delay. Passwords can be guessed without limit for any account, including school admins and platform admins. Only the school CBT slip login (`school_cbt.py`) has a counter.
- Fix: Redis-backed limits per account and per IP (for example 5 failures / 15 min per account, 20 / 15 min per IP), generic 401 messages, temporary lockout, log failed attempts. Fail closed if the limiter is down for admin accounts.
- Verify: 6 wrong passwords in a row → 429/lock. Correct password from another IP still works (or is held until window ends, your choice). Normal login still works.

**C-4. OTP codes are weak and can be brute-forced**
- Files: `app/services/otp_service.py` (`_generate_otp` uses `random.choices`; `verify_otp` has no attempt counter); `app/routers/auth.py` `/auth/password/reset`, `/auth/otp/send`.
- Issue: A 6-digit code is made with a non-cryptographic RNG, and `verify_otp` lets an attacker try unlimited codes for 10 minutes. `POST /auth/password/reset` needs only email + OTP + new password, so a guessed OTP takes over the account. `/auth/otp/send` has no rate limit (email bombing), and `reset_password` returns 404 for unknown emails (account enumeration).
- Fix: Use `secrets.randbelow`. Track failed attempts per OTP (max 5, then delete). Rate-limit `/otp/send` per email and IP. Return the same generic message for unknown emails. On reset, bump `token_version` to kill old sessions.
- Verify: 6 wrong OTPs invalidate the code. `/otp/send` after the limit returns 429. Password reset makes old tokens fail with 401.

**C-5. Default/blank admin setup secrets allow admin takeover**
- Files: `app/core/config.py` (`SL_ADMIN_SETUP_KEY: str = "change-me"`, `ADMIN_PASSWORD: str = "changeme"`, `ADMIN_INVITE_CODE: str = "SCHOLAXIA_ADMIN_2026"`); `app/routers/sl_mvp.py` line ~712; `app/routers/admin.py` `admin_register`.
- Issue: Safe Learners admin registration accepts the literal default header key `change-me` unless Render env overrides it. The main admin bootstrap allows signup with no setup key when the admin table is empty, and a short default invite code is hard-coded.
- Fix: Remove all default secret values (make them required in prod, or refuse to start with defaults). Force `ADMIN_SETUP_KEY` and `SL_ADMIN_SETUP_KEY` via env. Check the Render env values directly (not visible to me) to confirm they are not still the defaults.
- Verify: With defaults unset, admin registration returns 403/500-config error, not a created account.

### HIGH

**H-1. Passwords use bcrypt, not Argon2id; policy is weak**
- Files: `app/core/security.py` (`hash_password` / `verify_password`, bcrypt with 72-byte cut); `app/routers/auth.py` (`StudentSignupRequest.password` has no minimum; `signup_start` only enforces 8 chars; no complexity or common-password check); `app/routers/admin.py` admin register (only max 72).
- Issue: PRD requires Argon2id. `argon2-cffi` is already in `requirements.txt` but unused. Legacy student signup accepts a 1-character password. bcrypt silently truncates after 72 bytes.
- Fix: Add Argon2id hashing with a version prefix; support verifying old bcrypt hashes and rehash on next successful login. Add a shared password policy (min 8–10, block common passwords) to all signup/admin/teacher creation paths. Keep the 72-byte guard only for legacy bcrypt verify.
- Verify: New users store `$argon2id$...`; old bcrypt users can still log in and are upgraded; short password signup returns 400/422.

**H-2. No admin MFA, no sensitive-operation re-verification, 7-day admin tokens**
- Files: `app/core/config.py` (`ACCESS_TOKEN_EXPIRE_MINUTES = 10080`); `app/core/security.py`; `app/core/deps.py`; admin routers.
- Issue: Any admin access token is valid for 7 days. A stolen admin token gives full power with no second factor and no re-auth for destructive actions.
- Fix: Add TOTP MFA (pyotp or existing `verify_totp` helper pattern) for admin accounts. Shorter admin access tokens (15–60 min) with a refresh endpoint (currently refresh tokens are issued but no `/auth/refresh` route exists). Require MFA/re-auth for delete, refund, role change, and result edits.
- Verify: Admin login without MFA setup is forced into setup; expired admin token is refused; refresh works.

**H-3. No security headers, no host check, clickjacking possible**
- File: `app/main.py` — only `CORSMiddleware` is added; no CSP, HSTS, `X-Content-Type-Options`, `Referrer-Policy`, `frame-ancestors`, or `TrustedHostMiddleware`.
- Issue: HTML portals can be framed by other sites (clickjacking), and browsers get no XSS backstop. Static admin/portal pages are served with no security headers.
- Fix: Add a middleware that sets the standard headers. Because the SPAs use inline scripts/styles, add CSP in report-only first, then tighten. Add TrustedHost list for `scholaxia.com`, `*.scholaxia.com`, `scholaxia1.onrender.com`.
- Verify: `curl -I` shows the headers on API and static HTML.

**H-4. CORS is fully open**
- File: `app/main.py` `allow_origins=["*"]`, `allow_methods=["*"]`, `allow_headers=["*"]`; `render.yaml` `ALLOWED_ORIGINS ["*"]` (unused by the middleware).
- Issue: Any website can call the API from a victim's browser. Auth is Bearer-token based, so risk is lower than cookie auth, but malicious sites can still use reflected tokens or probe endpoints, and open CORS contradicts defence in depth.
- Fix: Allow list: `https://scholaxia.com`, `https://www.scholaxia.com`, `https://scholaxia1.onrender.com`, school subdomains if needed, and local dev origins. Check the Flutter desktop/mobile clients first: they send no Origin, so they are unaffected.
- Verify: Request with `Origin: https://evil.example` gets no `Access-Control-Allow-Origin`. The web portal and admin UI still work.

**H-5. No database backup, restore or TLS enforcement evidence**
- Files: `render.yaml` (`scholaxia-db` plan: free), `app/core/database.py` (no `ssl` in connect args).
- Issue: Render free PostgreSQL has limited/no managed backups depending on plan, there is no backup script, no restore test, no documented recovery plan. The connection does not force TLS on a remote database.
- Fix: Move the database to a plan with automatic backups, or add a scheduled encrypted `pg_dump` to off-site storage. Write and test a restore. For asyncpg, add `ssl="require"` (or verify-full with Render CA) for remote hosts only.
- Verify: A backup file exists off-server; a restore into a scratch DB works; removing `sslmode`/SSL fails to connect.

**H-6. Uploads: unbounded reads and uneven validation**
- Files: `app/routers/school_uploads.py` line ~530 `content = await file.read()`; 28 `UploadFile` routes across `admin.py`, `ai_tutor.py`, `cbt.py`, `community.py`, `marketplace.py`, `profiles.py`, `school_cbt.py`, `school_office.py`; `/uploads` is a public static mount.
- Issue: The bank-upload preview reads the whole file into memory with no size cap → memory DoS with a large file. Other routes were not all checked for type/size/signature checks. `app/uploads` is publicly mounted (currently empty in repo, but any file written there is world-readable).
- Fix: Enforce a max size (streaming/read with limit), allow-list extensions and MIME, check magic bytes, random file names, store private docs outside the public mount or serve via an authorizing route. Apply one shared helper to every upload route.
- Verify: 50 MB upload → 413. `.exe`/`.html` renamed to `.png` → rejected. Private files need a valid token to download.

### MEDIUM

**M-1. Secret defaults and fail-open helpers**
- `app/routers/auth.py` `/auth/login` returns exception class name to the client; `/otp/send` returns up to 120 chars of email-provider error text to the client. These can leak provider details.
- `app/services/otp_service.py` falls back to an in-memory OTP store if Redis/DB fails (`_MEMORY_STORE`) — in multi-worker deploys OTPs would not be shared. It does raise `OtpStoreUnavailable` for production paths, but confirm the fallback is off when `DEBUG` is false.
- `app/main.py` `_school_host_response` catches DB errors and "fails open"; `_request_host` trusts `X-Forwarded-Host` without a trusted proxy list.
- Fix: Return generic messages; log details server-side only. Confirm OTP fail-closed behaviour in prod. Validate host against an allow list; only trust forwarded headers from Render/Cloudflare.

**M-2. No security audit log or alerting**
- Only Safe Learners (`app/models/sl_mvp.py`, `app/routers/sl_mvp.py`) has audit-style records. There is no central record of failed logins, admin logins, password/MFA/permission changes, result changes, wallet/payment changes, or suspicious API calls.
- Fix: Add an append-only `security_events` table (or structured log sink) with UTC time, actor, IP, action, target, result. Redact tokens/passwords. Add alert hooks for repeated failures, admin role changes, result edits after publish, wallet credits.

**M-3. JWT design gaps**
- HS256 with a single env secret; no `iss`/`aud`; access tokens last 7 days; refresh tokens (30 days) are issued but there is no refresh endpoint and no rotation/revocation store; `portal_login` does not bump `token_version`, so an old token stays valid after a new portal login; password reset does not bump `token_version`.
- Fix: Add `iss`/`aud`, implement refresh rotation, bump `token_version` on portal login and password reset, shorten admin access token lifetime, consider asymmetric keys later.

**M-4. Dependency hygiene**
- Three packages use open-ended ranges: `stripe>=9.5.0`, `Pillow>=10.4.0`, `livekit-api>=1.0.0`.
- Several pinned packages are old: `fastapi==0.111.0`, `python-jose[cryptography]==3.3.0`, `python-multipart==0.0.9`, `bcrypt==4.1.3`, `python-socketio==5.11.2`, `aiofiles==23.2.1`. Known advisories exist for `python-jose` 3.3.0 (algorithm confusion / JWT bomb, fixed 3.4.0) and `python-multipart` 0.0.9 (ReDoS / DoS, fixed in 0.0.18+). Confirm with a scanner before upgrading; run tests after.
- Fix: Pin all versions, run `pip-audit`, upgrade in a staging branch, run the app smoke tests.

**M-5. School isolation and IDOR need systematic tests**
- Spot checks: `school_cbt.py`, `school_office.py`, `school_uploads.py` consistently call `require_school_staff` and `_campus(...)` / `_staff_school_id(...)`, and return 403 on cross-school ids. `portal_login` scopes by `school_id`. This looks well built, but I did not check every route (notably marketplace, community, live class REST, library, notifications).
- Fix: Phase 5: add automated two-school tests (school A token reading/updating school B records on every resource family) and fix any misses.

**M-6. Payment verification (partial review)**
- Paystack (main): webhook validates HMAC-SHA512 with `compare_digest` (`app/services/paystack_service.py` `validate_webhook_signature`). Good.
- Safe Learners Paystack/Flutterwave webhooks verify signatures/hash (`app/routers/sl_mvp.py` lines ~1576–1625). Good.
- `flutterwave_payments.py`: no webhook in that router; flows call `verify_transaction` / `verify_transaction_by_reference` server-side and check status and amount (lines ~386–395). Need full review of every grant path for amount check, idempotency and atomic transactions in Phase 8.
- Fix: Review all grant paths; add idempotency keys and unique constraints on payment references.

**M-7. AI tutor and public AI API**
- AI keys are in env (good). Public AI API has API key auth with Redis rate limits, but rate limiting is skipped silently when Redis is down. `ai_tutor.py` has upload endpoints (audio/image) with no visible size cap in the grep. Need Phase 9 review: per-user quotas, cost monitoring, prompt-injection handling, output validation.

**M-8. `static/admin/` and `/app/` served without auth**
- Static files are public by design (login screen), but the admin UI HTML/JS reveals API paths and admin features. This is low risk if the API is locked down. Keep admin API strictly authorized; consider not shipping all admin JS to anonymous users later.

### LOW

- `GET /health` reveals whether the database is connected and the UI folder path (covered in C-2).
- Duplicate unreachable `return _static_file("portal-app.html")` in `_school_host_response`.
- `scholaxia.db` (0 bytes) is tracked in git; harmless now, remove from git to avoid future data commits. `local_dev.db` and `sx_up_test.db` are in the working folder (ignored/untracked) — ensure they never get committed.
- No `.env` or real API keys were found tracked. `.env.example` has only placeholders. Good.
- Non-ASCII/emoji in code is fine; no `eval`, `exec`, `subprocess`, `os.system`, `pickle` or dynamic SQL string building (`text(f"...")`) found in `app/`.

## 4. What is already good (keep it)

- JWT `sv` (`token_version`) check on every request; logout increments it.
- Role is read from the DB, not trusted from token payload; IDOR basics are enforced via `school_id`.
- Parameterized SQL for all `text()` queries; no f-string SQL found. ORM used elsewhere.
- Paystack main webhook HMAC verified with constant-time compare; Safe Learners webhooks also signed.
- Secrets live in env; `.env.example` only placeholders; no hard-coded live keys found in scanned files.
- OTPs are deleted after use and expire; signup stores pending data server-side.
- Safe Learners has rate limiting, device binding, signed tickets and audit records.

## 5. Proposed order of work after your approval

1. **Phase 2 — Safety net (no behaviour change):** create branch `security-hardening`; snapshot Render DB (dump) before any schema work; run Bandit + pip-audit + Gitleaks baseline; add a smoke test list (login, portal login, school landing, CBT, payments sandbox).
2. **Phase 3 — Deployment hardening:** confirm Render vs Hostinger; set/replace default secrets in Render env; confirm database plan/backups; add Cloudflare rules (WAF, rate limits, HTTPS enforcement) if you manage Cloudflare.
3. **Phase 4 — Auth:** remove debug routes, add login rate limits, fix OTP RNG/attempts, Argon2id with legacy upgrade, password policy, admin MFA, shorter admin tokens + refresh, session bump on reset/portal login.
4. **Phase 5 — Access control:** live-class WS auth (C-1) first; then automated cross-school IDOR tests and fixes.
5. **Phase 6 — Database:** TLS connect args, least-privilege DB role check, backup/restore runbook + test.
6. **Phase 7 — API/web:** security headers, CORS allow-list, upload size/type limits, generic error responses.
7. **Phase 8 — Payments:** full review of all grant paths, idempotency, reconciliation, immutable ledger records.
8. **Phase 9 — CBT/AI/files:** server-side timing and duplicate submit checks, AI quotas and prompt-injection controls, private upload storage.
9. **Phase 10 — Monitoring:** security event table, alerting, incident response runbook.
10. **Phase 11 — Testing:** staging pen-test checklist (SQLi, XSS, CSRF, SSRF, IDOR, authz bypass, privilege escalation, payment replay, tenant leakage) and an independent external tester.
11. **Phase 12 — Production:** deploy after review; verify live checks; keep rollback plan.

## 6. Limits of this report

- This is a code review, not a penetration test. I did not attack the live site.
- No system can be made "unhackable". The goal is to remove the known critical gaps, add monitoring and backups, and keep testing.
- Scanner results (dependency CVEs, static analysis) still need to be produced in Phase 2 with the real tools.
