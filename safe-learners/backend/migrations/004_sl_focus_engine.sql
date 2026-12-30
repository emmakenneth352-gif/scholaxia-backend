-- Safe Learners Ecosystem MVP — background focus engine (VPN-style denylist).
-- Run after 003_sl_power_command.sql:
--   psql "$DATABASE_URL" -f safe-learners/backend/migrations/004_sl_focus_engine.sql
--
-- Adds:
--   * study timer settings + last guard timer report on devices
--   * admin-managed blocked apps (social/video/bypass denylist additions)
--   * admin-managed blocked domains (Chrome URLBlocklist + hosts fallback)

BEGIN;

CREATE SCHEMA IF NOT EXISTS safe_learners;
SET LOCAL search_path TO safe_learners, public;

ALTER TABLE safe_learners.devices
    ADD COLUMN IF NOT EXISTS timer_mode VARCHAR(16) NOT NULL DEFAULT 'none';
ALTER TABLE safe_learners.devices
    ADD COLUMN IF NOT EXISTS timer_minutes INTEGER NOT NULL DEFAULT 0;
ALTER TABLE safe_learners.devices
    ADD COLUMN IF NOT EXISTS last_timer_elapsed_seconds BIGINT NOT NULL DEFAULT 0;
ALTER TABLE safe_learners.devices
    ADD COLUMN IF NOT EXISTS last_timer_remaining_seconds BIGINT NOT NULL DEFAULT 0;
ALTER TABLE safe_learners.devices
    ADD COLUMN IF NOT EXISTS last_timer_phase VARCHAR(16) NOT NULL DEFAULT 'idle';

CREATE TABLE IF NOT EXISTS safe_learners.blocked_apps (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id UUID REFERENCES safe_learners.devices(id) ON DELETE CASCADE,
    name VARCHAR(160) NOT NULL DEFAULT '',
    executable_path VARCHAR(500) NOT NULL DEFAULT '',
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_by VARCHAR(120),
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);

CREATE INDEX IF NOT EXISTS ix_sl_blocked_apps_device ON safe_learners.blocked_apps (device_id);

ALTER TABLE safe_learners.blocked_apps ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS sl_blocked_apps_read ON safe_learners.blocked_apps;
CREATE POLICY sl_blocked_apps_read ON safe_learners.blocked_apps
    FOR SELECT
    USING (
        current_setting('app.user_role', true) = 'admin'
        OR device_id IS NULL
        OR device_id IN (
            SELECT d.id FROM safe_learners.devices d
            WHERE d.user_id::text = current_setting('app.current_user_id', true)
        )
    );

DROP POLICY IF EXISTS sl_blocked_apps_admin_write ON safe_learners.blocked_apps;
CREATE POLICY sl_blocked_apps_admin_write ON safe_learners.blocked_apps
    FOR ALL
    USING (current_setting('app.user_role', true) = 'admin')
    WITH CHECK (current_setting('app.user_role', true) = 'admin');

CREATE TABLE IF NOT EXISTS safe_learners.blocked_domains (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id UUID REFERENCES safe_learners.devices(id) ON DELETE CASCADE,
    domain VARCHAR(255) NOT NULL,
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_by VARCHAR(120),
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);

CREATE INDEX IF NOT EXISTS ix_sl_blocked_domains_device ON safe_learners.blocked_domains (device_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_sl_blocked_domain
    ON safe_learners.blocked_domains (domain, COALESCE(device_id, '00000000-0000-0000-0000-000000000000'::uuid));

ALTER TABLE safe_learners.blocked_domains ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS sl_blocked_domains_read ON safe_learners.blocked_domains;
CREATE POLICY sl_blocked_domains_read ON safe_learners.blocked_domains
    FOR SELECT
    USING (
        current_setting('app.user_role', true) = 'admin'
        OR device_id IS NULL
        OR device_id IN (
            SELECT d.id FROM safe_learners.devices d
            WHERE d.user_id::text = current_setting('app.current_user_id', true)
        )
    );

DROP POLICY IF EXISTS sl_blocked_domains_admin_write ON safe_learners.blocked_domains;
CREATE POLICY sl_blocked_domains_admin_write ON safe_learners.blocked_domains
    FOR ALL
    USING (current_setting('app.user_role', true) = 'admin')
    WITH CHECK (current_setting('app.user_role', true) = 'admin');

COMMIT;
