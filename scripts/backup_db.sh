#!/usr/bin/env bash
# Encrypted PostgreSQL backup for Scholaxia.
#
# Usage:
#   DATABASE_URL="postgresql://user:pass@host/db?sslmode=require" \
#   BACKUP_DIR="/secure/backups" \
#   BACKUP_PASSPHRASE="a-long-random-passphrase" \
#   scripts/backup_db.sh
#
# Writes a compressed, encrypted dump named scholaxia-YYYYmmdd-HHMMSS.dump.gpg.
# Keep the passphrase in a password manager, NOT next to the backups.
# Test a restore at least once a month (see docs/SECURITY-HARDENING-REPORT.md).
set -euo pipefail

if [ -z "${DATABASE_URL:-}" ]; then
  echo "DATABASE_URL is not set" >&2
  exit 1
fi
if [ -z "${BACKUP_PASSPHRASE:-}" ]; then
  echo "BACKUP_PASSPHRASE is not set" >&2
  exit 1
fi

BACKUP_DIR="${BACKUP_DIR:-./backups}"
mkdir -p "$BACKUP_DIR"
STAMP="$(date -u +%Y%m%d-%H%M%S)"
OUT="$BACKUP_DIR/scholaxia-$STAMP.dump.gpg"

# Render URLs start with postgres://; pg_dump accepts both forms.
pg_dump --format=custom --no-owner --no-privileges "$DATABASE_URL" \
  | gzip -9 \
  | gpg --batch --yes --symmetric --cipher-algo AES256 \
        --passphrase-fd 3 3<<<"$BACKUP_PASSPHRASE" \
        --output "$OUT"

echo "Backup written: $OUT ($(du -h "$OUT" | cut -f1))"

# Keep the newest 14 backups, delete older ones.
ls -1t "$BACKUP_DIR"/scholaxia-*.dump.gpg 2>/dev/null | tail -n +15 | xargs -r rm -f --
