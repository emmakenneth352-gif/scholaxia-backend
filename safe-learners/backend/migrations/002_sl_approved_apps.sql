-- Safe Learners Ecosystem MVP — approved desktop apps (zero-bypass ACTIVE mode).
-- Run after 001_sl_mvp.sql:
--   psql "$DATABASE_URL" -f safe-learners/backend/migrations/002_sl_approved_apps.sql
--
-- While a device is ACTIVE the guard only allows Safe Learners, the managed
-- Chrome browser and these admin-approved desktop apps. Global rows
-- (device_id IS NULL) apply to every device; device rows apply to one device.

BEGIN;

CREATE SCHEMA IF NOT EXISTS safe_learners;
SET LOCAL search_path TO safe_learners, public;

CREATE TABLE IF NOT EXISTS safe_learners.approved_apps (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    device_id UUID REFERENCES safe_learners.devices(id) ON DELETE CASCADE,
    name VARCHAR(160) NOT NULL DEFAULT '',
    executable_path VARCHAR(500) NOT NULL,
    is_enabled BOOLEAN NOT NULL DEFAULT TRUE,
    created_by VARCHAR(120),
    created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc')
);

CREATE INDEX IF NOT EXISTS ix_sl_approved_apps_device ON safe_learners.approved_apps (device_id);
CREATE UNIQUE INDEX IF NOT EXISTS uq_sl_approved_app
    ON safe_learners.approved_apps (executable_path, COALESCE(device_id, '00000000-0000-0000-0000-000000000000'::uuid));

-- Row-Level Security: global rows are readable by authenticated users;
-- device rows are readable by the owning user; only admins write.
ALTER TABLE safe_learners.approved_apps ENABLE ROW LEVEL SECURITY;

DROP POLICY IF EXISTS sl_approved_apps_read ON safe_learners.approved_apps;
CREATE POLICY sl_approved_apps_read ON safe_learners.approved_apps
    FOR SELECT
    USING (
        current_setting('app.user_role', true) = 'admin'
        OR device_id IS NULL
        OR device_id IN (
            SELECT d.id FROM safe_learners.devices d
            WHERE d.user_id::text = current_setting('app.current_user_id', true)
        )
    );

DROP POLICY IF EXISTS sl_approved_apps_admin_write ON safe_learners.approved_apps;
CREATE POLICY sl_approved_apps_admin_write ON safe_learners.approved_apps
    FOR ALL
    USING (current_setting('app.user_role', true) = 'admin')
    WITH CHECK (current_setting('app.user_role', true) = 'admin');

COMMIT;
