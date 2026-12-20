-- Safe Learners Ecosystem MVP — admin remote safe power commands.
-- Run after 002_sl_approved_apps.sql:
--   psql "$DATABASE_URL" -f safe-learners/backend/migrations/003_sl_power_command.sql
--
-- While a device is ACTIVE an admin can queue a clean Windows shutdown or
-- restart. The guard executes it once and the desktop app acknowledges the
-- command id on the next heartbeat so it never repeats after a reboot.

BEGIN;

CREATE SCHEMA IF NOT EXISTS safe_learners;

ALTER TABLE safe_learners.devices
    ADD COLUMN IF NOT EXISTS pending_power_command VARCHAR(16) NULL;
ALTER TABLE safe_learners.devices
    ADD COLUMN IF NOT EXISTS pending_power_command_id VARCHAR(64) NULL;

COMMIT;
