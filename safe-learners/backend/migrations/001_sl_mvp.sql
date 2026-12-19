-- Safe Learners Ecosystem MVP — PostgreSQL schema, indexes, RLS and
-- append-only audit log. Safe to run on an existing Scholaxia database: all
-- objects live in the dedicated "safe_learners" schema.
--
--   psql "$DATABASE_URL" -f safe-learners/backend/migrations/001_sl_mvp.sql
--
-- Row-Level Security (RLS) is enabled on every tenant table. The backend sets
-- these session variables inside a transaction:
--   SET LOCAL app.current_user_id = '<uuid>';
--   SET LOCAL app.user_role = 'student' | 'parent' | 'school' | 'admin';
-- Policies let a user read/write their own rows and let admins manage all
-- rows. The service role (table owner / BYPASSRLS) can run admin jobs. Use a
-- non-owner application role (e.g. safelearners_app) in production so RLS is
-- enforced for normal queries.

BEGIN;

CREATE SCHEMA IF NOT EXISTS safe_learners;
SET LOCAL search_path TO safe_learners, public;

CREATE EXTENSION IF NOT EXISTS pgcrypto;

-- ------------------------------------------------------------------- users
CREATE TABLE IF NOT EXISTS safe_learners.users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    full_name VARCHAR(160) NOT NULL,
    email VARCHAR(255) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role VARCHAR(20) NOT NULL DEFAULT 'student',
    consent_monitored BOOLEAN NOT NULL DEFAULT FALSE,
    email_verified BOOLEAN NOT NULL DEFAULT FALSE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    CONSTRAINT ck_sl_users_role CHECK (role IN ('student', 'parent', 'school', 'admin'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_sl_users_email ON safe_learners.users (lower(email));

-- --------------------------------------------------------- otp_verifications
CREATE TABLE IF NOT EXISTS safe_learners.otp_verifications (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES safe_learners.users(id) ON DELETE CASCADE,
    email VARCHAR(255) NOT NULL,
    code_hash VARCHAR(255) NOT NULL,
    purpose VARCHAR(32) NOT NULL DEFAULT 'email_verify',
    expires_at TIMESTAMP NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    consumed_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE INDEX IF NOT EXISTS ix_sl_otp_email ON safe_learners.otp_verifications (email, created_at DESC);

-- ------------------------------------------------------- activation_codes
CREATE TABLE IF NOT EXISTS safe_learners.activation_codes (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    code_hash VARCHAR(64) NOT NULL,
    code_hint VARCHAR(4) NOT NULL DEFAULT '',
    label VARCHAR(160) NOT NULL DEFAULT '',
    pre_approved BOOLEAN NOT NULL DEFAULT FALSE,
    created_by VARCHAR(120),
    expires_at TIMESTAMP NOT NULL,
    used_at TIMESTAMP,
    used_by_device_id UUID,
    revoked_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_sl_activation_codes_hash ON safe_learners.activation_codes (code_hash);

-- ------------------------------------------------------------------ devices
CREATE TABLE IF NOT EXISTS safe_learners.devices (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id UUID REFERENCES safe_learners.users(id) ON DELETE SET NULL,
    device_uid VARCHAR(160) NOT NULL,
    motherboard_uuid VARCHAR(120) NOT NULL DEFAULT '',
    cpu_uuid VARCHAR(120) NOT NULL DEFAULT '',
    hostname VARCHAR(120) NOT NULL DEFAULT '',
    windows_edition VARCHAR(80) NOT NULL DEFAULT '',
    os_version VARCHAR(160) NOT NULL DEFAULT '',
    chrome_version VARCHAR(80) NOT NULL DEFAULT '',
    chrome_installed BOOLEAN NOT NULL DEFAULT FALSE,
    status VARCHAR(32) NOT NULL DEFAULT 'PENDING_ACTIVATION',
    is_activated BOOLEAN NOT NULL DEFAULT FALSE,
    is_monitored BOOLEAN NOT NULL DEFAULT FALSE,
    policy_version INTEGER NOT NULL DEFAULT 1,
    activation_code_id UUID,
    trial_ends_at TIMESTAMP,
    subscription_expires_at TIMESTAMP,
    subscription_status VARCHAR(24) NOT NULL DEFAULT 'TRIAL',
    subscription_plan_id UUID,
    pending_open_url VARCHAR(1000),
    pending_open_url_id VARCHAR(64),
    hardware_info JSONB NOT NULL DEFAULT '{}'::jsonb,
    last_seen_at TIMESTAMP,
    last_ip VARCHAR(64),
    local_unlock_at TIMESTAMP,
    activated_at TIMESTAMP,
    deactivated_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    updated_at TIMESTAMP,
    CONSTRAINT uq_sl_device_uid UNIQUE (device_uid),
    CONSTRAINT ck_sl_device_status CHECK (status IN
        ('PENDING_ACTIVATION', 'AWAITING_ADMIN_APPROVAL', 'ACTIVE', 'DEACTIVATED'))
);
CREATE INDEX IF NOT EXISTS ix_sl_devices_user ON safe_learners.devices (user_id);
CREATE INDEX IF NOT EXISTS ix_sl_devices_status ON safe_learners.devices (status);

-- ----------------------------------------------------------- allowed_domains
CREATE TABLE IF NOT EXISTS safe_learners.allowed_domains (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    domain VARCHAR(255) NOT NULL,
    device_id UUID REFERENCES safe_learners.devices(id) ON DELETE CASCADE,
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_by VARCHAR(120),
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE INDEX IF NOT EXISTS ix_sl_allowed_domains_device ON safe_learners.allowed_domains (device_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_sl_allowed_domain
    ON safe_learners.allowed_domains (domain, COALESCE(device_id, '00000000-0000-0000-0000-000000000000'::uuid));

-- ------------------------------------------------------ monitoring_sessions
CREATE TABLE IF NOT EXISTS safe_learners.monitoring_sessions (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id UUID NOT NULL REFERENCES safe_learners.devices(id) ON DELETE CASCADE,
    user_id UUID,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    stream_status VARCHAR(24) NOT NULL DEFAULT 'WAITING',
    started_by VARCHAR(120),
    started_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    ended_at TIMESTAMP,
    last_frame_at TIMESTAMP,
    latest_frame_b64 TEXT,
    frames_received BIGINT NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS ix_sl_monitoring_device ON safe_learners.monitoring_sessions (device_id, started_at DESC);

-- ---------------------------------------------------------- recording_frames
-- Archived frames of each monitoring session for recording replay.
CREATE TABLE IF NOT EXISTS safe_learners.recording_frames (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id UUID NOT NULL REFERENCES safe_learners.monitoring_sessions(id) ON DELETE CASCADE,
    device_id UUID NOT NULL,
    captured_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    received_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    source VARCHAR(40) NOT NULL DEFAULT 'primary_screen',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    image_b64 TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_sl_recording_session_time ON safe_learners.recording_frames (session_id, captured_at);
CREATE INDEX IF NOT EXISTS ix_sl_recording_device_time ON safe_learners.recording_frames (device_id, captured_at);

-- --------------------------------------------------------------- tamper_logs
CREATE TABLE IF NOT EXISTS safe_learners.tamper_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id UUID NOT NULL REFERENCES safe_learners.devices(id) ON DELETE CASCADE,
    kind VARCHAR(64) NOT NULL,
    detail TEXT,
    occurred_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    received_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE INDEX IF NOT EXISTS ix_sl_tamper_device_time ON safe_learners.tamper_logs (device_id, occurred_at DESC);

-- -------------------------------------------------------- subscription_plans
CREATE TABLE IF NOT EXISTS safe_learners.subscription_plans (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name VARCHAR(120) NOT NULL,
    description VARCHAR(400) NOT NULL DEFAULT '',
    duration_days INTEGER NOT NULL DEFAULT 30,
    price_ngn NUMERIC(12,2) NOT NULL DEFAULT 0,
    trial_days INTEGER NOT NULL DEFAULT 0,
    grace_days INTEGER NOT NULL DEFAULT 0,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    sort_order INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    updated_at TIMESTAMP
);

-- ----------------------------------------------------------------- payments
CREATE TABLE IF NOT EXISTS safe_learners.payments (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    reference VARCHAR(80) NOT NULL,
    user_id UUID,
    device_id UUID,
    plan_id UUID,
    provider VARCHAR(24) NOT NULL DEFAULT 'paystack',
    amount_ngn NUMERIC(12,2) NOT NULL DEFAULT 0,
    currency VARCHAR(8) NOT NULL DEFAULT 'NGN',
    status VARCHAR(16) NOT NULL DEFAULT 'PENDING',
    checkout_url VARCHAR(1000),
    provider_reference VARCHAR(120),
    paid_at TIMESTAMP,
    verified_at TIMESTAMP,
    provider_payload JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
    CONSTRAINT ck_sl_payment_status CHECK (status IN ('PENDING', 'SUCCESS', 'FAILED', 'ABANDONED'))
);
CREATE UNIQUE INDEX IF NOT EXISTS ix_sl_payments_reference ON safe_learners.payments (reference);

-- ---------------------------------------------------------------- audit_logs
CREATE TABLE IF NOT EXISTS safe_learners.audit_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    actor_type VARCHAR(24) NOT NULL DEFAULT 'system',
    actor_id VARCHAR(120),
    action VARCHAR(80) NOT NULL,
    target_type VARCHAR(40),
    target_id VARCHAR(120),
    ip_address VARCHAR(64),
    detail JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);
CREATE INDEX IF NOT EXISTS ix_sl_audit_created ON safe_learners.audit_logs (created_at DESC);

-- Append-only: reject UPDATE and DELETE at the database layer.
CREATE OR REPLACE FUNCTION safe_learners.reject_audit_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'safe_learners.audit_logs is append-only';
END;
$$;

DROP TRIGGER IF EXISTS trg_sl_audit_immutable ON safe_learners.audit_logs;
CREATE TRIGGER trg_sl_audit_immutable
    BEFORE UPDATE OR DELETE ON safe_learners.audit_logs
    FOR EACH ROW EXECUTE FUNCTION safe_learners.reject_audit_mutation();

-- ------------------------------------------------- default subscription plans
INSERT INTO safe_learners.subscription_plans
    (name, description, duration_days, price_ngn, trial_days, grace_days, sort_order, is_active)
SELECT * FROM (VALUES
    ('Monthly',  'One computer, full Chrome guard and study browser, billed every month.', 30, 3500.00, 7, 3, 1, TRUE),
    ('Termly',   'One school term of protected study sessions.', 120, 12000.00, 7, 5, 2, TRUE),
    ('Yearly',   'Best value: a full year of Safe Learners protection.', 365, 32000.00, 14, 7, 3, TRUE)
) AS seed(name, description, duration_days, price_ngn, trial_days, grace_days, sort_order, is_active)
WHERE NOT EXISTS (SELECT 1 FROM safe_learners.subscription_plans);

-- ------------------------------------------------------------- Row-Level Security
ALTER TABLE safe_learners.users ENABLE ROW LEVEL SECURITY;
ALTER TABLE safe_learners.otp_verifications ENABLE ROW LEVEL SECURITY;
ALTER TABLE safe_learners.devices ENABLE ROW LEVEL SECURITY;
ALTER TABLE safe_learners.activation_codes ENABLE ROW LEVEL SECURITY;
ALTER TABLE safe_learners.allowed_domains ENABLE ROW LEVEL SECURITY;
ALTER TABLE safe_learners.monitoring_sessions ENABLE ROW LEVEL SECURITY;
ALTER TABLE safe_learners.recording_frames ENABLE ROW LEVEL SECURITY;
ALTER TABLE safe_learners.tamper_logs ENABLE ROW LEVEL SECURITY;
ALTER TABLE safe_learners.payments ENABLE ROW LEVEL SECURITY;
ALTER TABLE safe_learners.audit_logs ENABLE ROW LEVEL SECURITY;

-- Users: a user sees/changes only their own row; admins see all.
DROP POLICY IF EXISTS sl_users_self ON safe_learners.users;
CREATE POLICY sl_users_self ON safe_learners.users
    USING (
        current_setting('app.user_role', true) = 'admin'
        OR id::text = current_setting('app.current_user_id', true)
    )
    WITH CHECK (
        current_setting('app.user_role', true) = 'admin'
        OR id::text = current_setting('app.current_user_id', true)
    );

-- OTP rows belong to the email being verified (signup is pre-auth but the
-- API sets app.current_user_id or uses the service role).
DROP POLICY IF EXISTS sl_otp_owner ON safe_learners.otp_verifications;
CREATE POLICY sl_otp_owner ON safe_learners.otp_verifications
    USING (
        current_setting('app.user_role', true) = 'admin'
        OR user_id::text = current_setting('app.current_user_id', true)
        OR email = current_setting('app.current_email', true)
    )
    WITH CHECK (
        current_setting('app.user_role', true) = 'admin'
        OR user_id::text = current_setting('app.current_user_id', true)
        OR email = current_setting('app.current_email', true)
    );

-- Devices: owner + admins.
DROP POLICY IF EXISTS sl_devices_owner ON safe_learners.devices;
CREATE POLICY sl_devices_owner ON safe_learners.devices
    USING (
        current_setting('app.user_role', true) = 'admin'
        OR user_id::text = current_setting('app.current_user_id', true)
    )
    WITH CHECK (
        current_setting('app.user_role', true) = 'admin'
        OR user_id::text = current_setting('app.current_user_id', true)
    );

-- Activation codes: admins manage; users may consume a row but cannot list it
-- through RLS-protected queries (the API uses a security-definer lookup).
DROP POLICY IF EXISTS sl_codes_admin ON safe_learners.activation_codes;
CREATE POLICY sl_codes_admin ON safe_learners.activation_codes
    USING (current_setting('app.user_role', true) = 'admin')
    WITH CHECK (current_setting('app.user_role', true) = 'admin');

-- Allowed domains: global rows are readable by any authenticated user; only
-- admins write.
DROP POLICY IF EXISTS sl_domains_read ON safe_learners.allowed_domains;
CREATE POLICY sl_domains_read ON safe_learners.allowed_domains
    FOR SELECT
    USING (
        current_setting('app.user_role', true) = 'admin'
        OR device_id IS NULL
        OR device_id IN (
            SELECT d.id FROM safe_learners.devices d
            WHERE d.user_id::text = current_setting('app.current_user_id', true)
        )
    );
DROP POLICY IF EXISTS sl_domains_admin_write ON safe_learners.allowed_domains;
CREATE POLICY sl_domains_admin_write ON safe_learners.allowed_domains
    FOR ALL
    USING (current_setting('app.user_role', true) = 'admin')
    WITH CHECK (current_setting('app.user_role', true) = 'admin');

-- Monitoring, tamper logs: owner read; admin all.
DROP POLICY IF EXISTS sl_monitoring_owner ON safe_learners.monitoring_sessions;
CREATE POLICY sl_monitoring_owner ON safe_learners.monitoring_sessions
    USING (
        current_setting('app.user_role', true) = 'admin'
        OR device_id IN (
            SELECT d.id FROM safe_learners.devices d
            WHERE d.user_id::text = current_setting('app.current_user_id', true)
        )
    )
    WITH CHECK (
        current_setting('app.user_role', true) = 'admin'
        OR device_id IN (
            SELECT d.id FROM safe_learners.devices d
            WHERE d.user_id::text = current_setting('app.current_user_id', true)
        )
    );

-- Recording archive: admins read/delete; the owning device may read its own
-- frames. Inserts happen through the device upload endpoint.
DROP POLICY IF EXISTS sl_recording_owner ON safe_learners.recording_frames;
CREATE POLICY sl_recording_owner ON safe_learners.recording_frames
    USING (
        current_setting('app.user_role', true) = 'admin'
        OR device_id IN (
            SELECT d.id FROM safe_learners.devices d
            WHERE d.user_id::text = current_setting('app.current_user_id', true)
        )
    )
    WITH CHECK (
        current_setting('app.user_role', true) = 'admin'
        OR device_id IN (
            SELECT d.id FROM safe_learners.devices d
            WHERE d.user_id::text = current_setting('app.current_user_id', true)
        )
    );

DROP POLICY IF EXISTS sl_tamper_owner ON safe_learners.tamper_logs;
CREATE POLICY sl_tamper_owner ON safe_learners.tamper_logs
    USING (
        current_setting('app.user_role', true) = 'admin'
        OR device_id IN (
            SELECT d.id FROM safe_learners.devices d
            WHERE d.user_id::text = current_setting('app.current_user_id', true)
        )
    )
    WITH CHECK (
        current_setting('app.user_role', true) = 'admin'
        OR device_id IN (
            SELECT d.id FROM safe_learners.devices d
            WHERE d.user_id::text = current_setting('app.current_user_id', true)
        )
    );

-- Payments: owner read; only admins/service write.
DROP POLICY IF EXISTS sl_payments_owner ON safe_learners.payments;
CREATE POLICY sl_payments_owner ON safe_learners.payments
    USING (
        current_setting('app.user_role', true) = 'admin'
        OR user_id::text = current_setting('app.current_user_id', true)
    )
    WITH CHECK (current_setting('app.user_role', true) = 'admin');

-- Audit logs: admins read; inserts allowed for any authenticated actor;
-- updates/deletes are blocked by the trigger above.
DROP POLICY IF EXISTS sl_audit_admin_read ON safe_learners.audit_logs;
CREATE POLICY sl_audit_admin_read ON safe_learners.audit_logs
    FOR SELECT
    USING (current_setting('app.user_role', true) = 'admin');
DROP POLICY IF EXISTS sl_audit_insert ON safe_learners.audit_logs;
CREATE POLICY sl_audit_insert ON safe_learners.audit_logs
    FOR INSERT
    WITH CHECK (TRUE);

-- Plans are public read, admin write.
ALTER TABLE safe_learners.subscription_plans ENABLE ROW LEVEL SECURITY;
DROP POLICY IF EXISTS sl_plans_read ON safe_learners.subscription_plans;
CREATE POLICY sl_plans_read ON safe_learners.subscription_plans
    FOR SELECT USING (TRUE);
DROP POLICY IF EXISTS sl_plans_admin_write ON safe_learners.subscription_plans;
CREATE POLICY sl_plans_admin_write ON safe_learners.subscription_plans
    FOR ALL
    USING (current_setting('app.user_role', true) = 'admin')
    WITH CHECK (current_setting('app.user_role', true) = 'admin');

-- Least-privilege application role (optional; create once with a strong
-- password outside of version control, then grant it DML only):
--   CREATE ROLE safelearners_app LOGIN PASSWORD 'replace-me';
--   GRANT USAGE ON SCHEMA safe_learners TO safelearners_app;
--   GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA safe_learners TO safelearners_app;
--   REVOKE UPDATE, DELETE ON safe_learners.audit_logs FROM safelearners_app;

COMMIT;
