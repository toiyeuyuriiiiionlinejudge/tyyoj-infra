#!/usr/bin/env bash
# Script: rebaseline_sqlx_migrations.sh
# Description: Safely upgrades existing TYYOJ PostgreSQL databases from fragmented 001..018
#              migrations to the consolidated 001_consolidated_schema.sql baseline without
#              _sqlx_migrations checksum mismatch errors.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_INFRA_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
if [ -n "${TYYOJ_ROOT:-}" ]; then
    TYYOJ_ROOT="$(cd -- "$TYYOJ_ROOT" && pwd)"
    INFRA_DIR="${TYYOJ_INFRA_DIR:-$TYYOJ_ROOT/tyyoj-infra}"
else
    INFRA_DIR="${TYYOJ_INFRA_DIR:-$SCRIPT_INFRA_DIR}"
    TYYOJ_ROOT="$(cd -- "$INFRA_DIR/.." && pwd)"
fi
PROJECT_DIR="$TYYOJ_ROOT"
BACKEND_DIR="$PROJECT_DIR/tyyoj-backend"

DB_URL="${TYYOJ_DATABASE_URL:-${DATABASE_URL:-}}"
ASSUME_YES="${TYYOJ_REBASELINE_YES:-0}"

while [ "$#" -gt 0 ]; do
    case "$1" in
        --yes|-y)
            ASSUME_YES=1
            shift
            ;;
        --database-url)
            DB_URL="${2:-}"
            shift 2
            ;;
        -h|--help)
            cat <<EOF
Usage: $(basename "$0") [--yes] [--database-url URL]

Safely re-baselines an existing TYYOJ PostgreSQL database from incremental
migrations 001..018 to the consolidated 001_consolidated_schema.sql baseline:
  1. Converts legacy problems.difficulty (1..5 stars) -> problems.difficulty_rating (800..2400)
  2. Drops obsolete unused columns/views/duplicate indexes
  3. Archives and clears legacy 1..18 rows in _sqlx_migrations (if present)
  4. Runs consolidated baseline migration via tyyoj-backend --migrate-only (or sqlx migrate run)
EOF
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            exit 1
            ;;
    esac
done

if [ -z "$DB_URL" ]; then
    DB_URL="postgres://tyyoj:tyyoj@localhost:5432/tyyoj"
fi

DB_TAIL="${DB_URL%%\?*}"
DB_NAME="${DB_TAIL##*/}"

if [ "$ASSUME_YES" != "1" ]; then
    if [ ! -t 0 ]; then
        echo "ABORT: Non-interactive mode requires --yes or TYYOJ_REBASELINE_YES=1 to modify '$DB_NAME'." >&2
        exit 1
    fi
    printf "Re-baseline database '%s' to 001_consolidated_schema.sql? [y/N] " "$DB_NAME"
    read -r CONFIRM
    case "$CONFIRM" in
        y|Y|yes|YES) ;;
        *)
            echo "Aborted by operator."
            exit 1
            ;;
    esac
fi

command -v psql >/dev/null || { echo "ERROR: psql client is required." >&2; exit 1; }

echo "=== TYYOJ SQLX MIGRATION RE-BASELINE (DB: $DB_NAME) ==="

psql "$DB_URL" -v ON_ERROR_STOP=1 <<'SQL'
BEGIN;

-- 1. Convert problems.difficulty (1..5 stars) -> problems.difficulty_rating (800..2400)
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = 'problems'
    ) THEN
        IF NOT EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_name = 'problems' AND column_name = 'difficulty_rating'
        ) THEN
            ALTER TABLE problems ADD COLUMN difficulty_rating INTEGER NOT NULL DEFAULT 800;
        END IF;

        IF EXISTS (
            SELECT 1 FROM information_schema.columns
            WHERE table_name = 'problems' AND column_name = 'difficulty'
        ) THEN
            UPDATE problems
            SET difficulty_rating = CASE difficulty
                WHEN 1 THEN 800
                WHEN 2 THEN 1200
                WHEN 3 THEN 1600
                WHEN 4 THEN 2000
                WHEN 5 THEN 2400
                ELSE 800
            END
            WHERE difficulty IS NOT NULL;
            ALTER TABLE problems DROP CONSTRAINT IF EXISTS problems_difficulty_check;
            ALTER TABLE problems DROP COLUMN IF EXISTS difficulty;
        END IF;

        IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'chk_problems_difficulty_rating') THEN
            ALTER TABLE problems
                ADD CONSTRAINT chk_problems_difficulty_rating
                CHECK (difficulty_rating BETWEEN 0 AND 4000);
        END IF;
        CREATE INDEX IF NOT EXISTS idx_problems_difficulty_rating ON problems(difficulty_rating);
    END IF;
END $$;

-- 2. Remove unused columns/views and redundant indexes
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'profiles') THEN
        ALTER TABLE profiles DROP COLUMN IF EXISTS language_id;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'comments') THEN
        ALTER TABLE comments DROP COLUMN IF EXISTS contest_id;
    END IF;
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'contests') THEN
        ALTER TABLE contests DROP CONSTRAINT IF EXISTS contests_key_key;
    END IF;
END $$;

DROP VIEW IF EXISTS contest_participations;
DROP INDEX IF EXISTS idx_organization_members_org_user;
DROP INDEX IF EXISTS idx_contest_registrations_contest;

-- 3. Archive and clear legacy 001..018 rows in _sqlx_migrations (if table already exists)
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = '_sqlx_migrations'
    ) THEN
        CREATE TABLE IF NOT EXISTS _sqlx_migrations_legacy_backup (
            version BIGINT,
            description TEXT,
            installed_on TIMESTAMPTZ,
            success BOOLEAN,
            checksum BYTEA,
            execution_time BIGINT,
            backed_up_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        INSERT INTO _sqlx_migrations_legacy_backup (version, description, installed_on, success, checksum, execution_time)
        SELECT version, description, installed_on, success, checksum, execution_time
        FROM _sqlx_migrations
        WHERE version BETWEEN 1 AND 18
          AND description <> 'consolidated schema';

        DELETE FROM _sqlx_migrations WHERE version BETWEEN 1 AND 18;
    END IF;
END $$;

COMMIT;
SQL

echo "[ok] Pre-migration cleanup and _sqlx_migrations reconciliation complete."

# 4. Apply consolidated schema via tyyoj-backend --migrate-only (or sqlx migrate run) to record canonical checksum
BACKEND_BIN=""
if [ -n "${TYYOJ_BACKEND_BIN:-}" ] && [ -x "${TYYOJ_BACKEND_BIN}" ]; then
    BACKEND_BIN="$TYYOJ_BACKEND_BIN"
elif [ -x "$BACKEND_DIR/target/release/tyyoj-backend" ]; then
    BACKEND_BIN="$BACKEND_DIR/target/release/tyyoj-backend"
elif [ -x "$BACKEND_DIR/target/debug/tyyoj-backend" ]; then
    BACKEND_BIN="$BACKEND_DIR/target/debug/tyyoj-backend"
fi

if [ -n "$BACKEND_BIN" ]; then
    echo "Applying consolidated SQLx baseline via $BACKEND_BIN --migrate-only..."
    TYYOJ_DATABASE_URL="$DB_URL" "$BACKEND_BIN" --migrate-only
elif command -v sqlx >/dev/null 2>&1; then
    echo "Applying consolidated SQLx baseline via sqlx migrate run..."
    (cd "$BACKEND_DIR" && sqlx migrate run --database-url "$DB_URL")
else
    echo "ERROR: Neither built tyyoj-backend binary nor sqlx CLI was found to record _sqlx_migrations checksum." >&2
    exit 1
fi

MIG_OK="$(psql "$DB_URL" -Atc "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 1 AND success = TRUE;")"
if [ "$MIG_OK" -lt 1 ]; then
    echo "ERROR: _sqlx_migrations missing successful baseline version 1 after re-baseline!" >&2
    exit 1
fi

echo "=== SQLX RE-BASELINE VERIFIED SUCCESSFULLY ==="
