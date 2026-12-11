#!/usr/bin/env bash
# Script: test_db_consolidated_migrations.sh
# Description: Verifies consolidated SQLx baseline migration (001_consolidated_schema.sql)
#              on both a fresh ephemeral DB (via tyyoj-backend --migrate-only) and a simulated
#              legacy 001..018 DB (via scripts/rebaseline_sqlx_migrations.sh --yes).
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
SCHEMA_FILE="$BACKEND_DIR/migrations/001_consolidated_schema.sql"

# Strict Production Data Isolation Guard
for VAR_VAL in "${TYYOJ_ENV:-}" "${NODE_ENV:-}"; do
    LOWER_VAL="$(printf '%s' "$VAR_VAL" | tr '[:upper:]' '[:lower:]')"
    if [ "$LOWER_VAL" = "production" ] || [ "$LOWER_VAL" = "prod" ]; then
        echo "ABORT: test_db_consolidated_migrations.sh refuses to run when TYYOJ_ENV/NODE_ENV='$VAR_VAL'." >&2
        exit 1
    fi
done

command -v psql >/dev/null || { echo "ERROR: psql client is required." >&2; exit 1; }
command -v python3 >/dev/null || { echo "ERROR: python3 is required." >&2; exit 1; }

if [ ! -f "$SCHEMA_FILE" ]; then
    echo "ERROR: Consolidated schema file not found at $SCHEMA_FILE" >&2
    exit 1
fi

BACKEND_BIN=""
if [ -n "${TYYOJ_BACKEND_BIN:-}" ] && [ -x "${TYYOJ_BACKEND_BIN}" ]; then
    BACKEND_BIN="$TYYOJ_BACKEND_BIN"
elif [ -x "$BACKEND_DIR/target/release/tyyoj-backend" ]; then
    BACKEND_BIN="$BACKEND_DIR/target/release/tyyoj-backend"
elif [ -x "$BACKEND_DIR/target/debug/tyyoj-backend" ]; then
    BACKEND_BIN="$BACKEND_DIR/target/debug/tyyoj-backend"
fi

if [ -z "$BACKEND_BIN" ]; then
    echo "ERROR: Built tyyoj-backend binary not found (checked TYYOJ_BACKEND_BIN, target/release, target/debug)." >&2
    exit 1
fi

EXPECTED_SHA384="$(python3 -c '
import hashlib, sys
with open(sys.argv[1], "rb") as fh:
    print(hashlib.sha384(fh.read()).hexdigest().lower())
' "$SCHEMA_FILE")"

FRESH_DB="tyyoj_mig_fresh_$$"
REBASELINE_DB="tyyoj_mig_rebaseline_$$"
PG_HOST=""
PG_PORT=""
PG_USER=""
PG_PASSWORD=""
ADMIN_DB_URL=""

build_db_url() {
    local db_name="$1"
    python3 -c '
import sys, urllib.parse
user, pwd, host, port, db = sys.argv[1:6]
qu = urllib.parse.quote(user, safe="")
qp = urllib.parse.quote(pwd, safe="")
print(f"postgres://{qu}:{qp}@{host}:{port}/{db}")
' "$PG_USER" "$PG_PASSWORD" "$PG_HOST" "$PG_PORT" "$db_name"
}

drop_temp_db() {
    local db_name="$1"
    [ -n "$ADMIN_DB_URL" ] || return 0
    psql "$ADMIN_DB_URL" -v ON_ERROR_STOP=0 -c "DROP DATABASE IF EXISTS \"$db_name\" WITH (FORCE);" >/dev/null 2>&1 || {
        psql "$ADMIN_DB_URL" -v ON_ERROR_STOP=0 -c \
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$db_name' AND pid <> pg_backend_pid();" >/dev/null 2>&1 || true
        psql "$ADMIN_DB_URL" -v ON_ERROR_STOP=0 -c "DROP DATABASE IF EXISTS \"$db_name\";" >/dev/null 2>&1 || true
    }
}

cleanup() {
    set +e
    drop_temp_db "$FRESH_DB"
    drop_temp_db "$REBASELINE_DB"
}
trap cleanup EXIT

detect_postgres() {
    local src_url="${TYYOJ_DATABASE_URL:-${DATABASE_URL:-}}"

    if [ -n "${TYYOJ_TEST_PG_HOST:-${PGHOST:-}}" ] || [ -n "${TYYOJ_TEST_PG_PORT:-${PGPORT:-}}" ]; then
        PG_HOST="${TYYOJ_TEST_PG_HOST:-${PGHOST:-127.0.0.1}}"
        PG_PORT="${TYYOJ_TEST_PG_PORT:-${PGPORT:-5432}}"
        PG_USER="${TYYOJ_TEST_PG_USER:-${PGUSER:-tyyoj}}"
        PG_PASSWORD="${TYYOJ_TEST_PG_PASSWORD:-${PGPASSWORD:-tyyoj}}"
    elif [ -n "$src_url" ]; then
        local parsed
        parsed="$(python3 -c '
import sys, urllib.parse
u = urllib.parse.urlparse(sys.argv[1])
print(u.hostname or "127.0.0.1")
print(u.port or 5432)
print(urllib.parse.unquote(u.username or "tyyoj"))
print(urllib.parse.unquote(u.password or "tyyoj"))
' "$src_url")"
        PG_HOST="$(printf '%s\n' "$parsed" | sed -n '1p')"
        PG_PORT="$(printf '%s\n' "$parsed" | sed -n '2p')"
        PG_USER="$(printf '%s\n' "$parsed" | sed -n '3p')"
        PG_PASSWORD="$(printf '%s\n' "$parsed" | sed -n '4p')"
    elif command -v podman >/dev/null 2>&1 && podman ps --format '{{.Names}}' 2>/dev/null | grep -qx 'tyyoj-postgres'; then
        local port_mapping
        port_mapping="$(podman port tyyoj-postgres 5432/tcp 2>/dev/null | head -n1 || true)"
        if [ -n "$port_mapping" ]; then
            PG_PORT="${port_mapping##*:}"
            PG_HOST="${port_mapping%:*}"
            if [ -z "$PG_HOST" ] || [ "$PG_HOST" = "0.0.0.0" ] || [ "$PG_HOST" = "[::]" ] || [ "$PG_HOST" = "::" ]; then
                PG_HOST="127.0.0.1"
            fi
            PG_USER="${TYYOJ_TEST_PG_USER:-${PGUSER:-$(podman exec tyyoj-postgres printenv POSTGRES_USER 2>/dev/null || echo tyyoj)}}"
            PG_PASSWORD="${TYYOJ_TEST_PG_PASSWORD:-${PGPASSWORD:-$(podman exec tyyoj-postgres printenv POSTGRES_PASSWORD 2>/dev/null || echo tyyoj)}}"
        fi
    fi

    PG_HOST="${PG_HOST:-127.0.0.1}"
    PG_PORT="${PG_PORT:-5432}"
    PG_USER="${PG_USER:-tyyoj}"
    PG_PASSWORD="${PG_PASSWORD:-tyyoj}"

    ADMIN_DB_URL="$(build_db_url "postgres")"
    if ! psql "$ADMIN_DB_URL" -v ON_ERROR_STOP=1 -Atc "SELECT 1;" >/dev/null 2>&1; then
        sudo systemctl start postgresql >/dev/null 2>&1 || true
    fi

    if ! psql "$ADMIN_DB_URL" -v ON_ERROR_STOP=1 -Atc "SELECT 1;" >/dev/null 2>&1; then
        echo "ERROR: Cannot connect to PostgreSQL at ${PG_HOST}:${PG_PORT} as '${PG_USER}'." >&2
        exit 1
    fi
}

psql_val() {
    local db_url="$1"
    local sql="$2"
    psql "$db_url" -v ON_ERROR_STOP=1 -Atc "$sql"
}

assert_eq() {
    local label="$1"
    local actual="$2"
    local expected="$3"
    if [ "$actual" != "$expected" ]; then
        echo "FAILED [$label]: expected '$expected', got '$actual'" >&2
        exit 1
    fi
    echo "  [PASS] $label ($actual)"
}

verify_consolidated_schema_state() {
    local db_url="$1"
    local label="$2"

    echo "Verifying consolidated schema assertions for $label..."

    assert_eq "$label: _sqlx_migrations total rows" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations;")" "19"
    assert_eq "$label: _sqlx_migrations version=1 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 1 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=2 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 2 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=3 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 3 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=4 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 4 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=5 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 5 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=6 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 6 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=7 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 7 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=8 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 8 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=9 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 9 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=10 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 10 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=11 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 11 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=12 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 12 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=13 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 13 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=14 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 14 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=15 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 15 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=16 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 16 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=17 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 17 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=18 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 18 AND success = TRUE;")" "1"
    assert_eq "$label: _sqlx_migrations version=19 success=true" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM _sqlx_migrations WHERE version = 19 AND success = TRUE;")" "1"
    assert_eq "$label: profiles.rating default is 0" \
        "$(psql_val "$db_url" "SELECT COALESCE(column_default, '') FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'profiles' AND column_name = 'rating';")" "0"
    assert_eq "$label: _sqlx_migrations checksum matches 001_consolidated_schema.sql" \
        "$(psql_val "$db_url" "SELECT lower(encode(checksum, 'hex')) FROM _sqlx_migrations WHERE version = 1;")" "$EXPECTED_SHA384"
    assert_eq "$label: auth_groups table exists" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'auth_groups';")" "1"
    for tbl in contest_anticheat_flags contest_anticheat_bans ide_cloud_files system_error_logs; do
        assert_eq "$label: ${tbl} table exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_name = '${tbl}';")" "1"
    done
    for idx in idx_system_error_logs_created_at idx_system_error_logs_subsystem_severity idx_system_error_logs_user_created idx_system_error_logs_error_id; do
        assert_eq "$label: ${idx} exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'system_error_logs' AND indexname = '${idx}';")" "1"
    done
    assert_eq "$label: idx_ide_cloud_files_user_pinned_updated exists" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'ide_cloud_files' AND indexname = 'idx_ide_cloud_files_user_pinned_updated';")" "1"
    assert_eq "$label: idx_ide_cloud_files_user_folder exists" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'ide_cloud_files' AND indexname = 'idx_ide_cloud_files_user_folder';")" "1"
    assert_eq "$label: contest_security_events table removed" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'contest_security_events';")" "0"
    for col in comment_mute internal_notes background_url background_opacity background_blur school website_url; do
        assert_eq "$label: profiles.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'profiles' AND column_name = '${col}';")" "1"
    done
    assert_eq "$label: misc_config base_url seeded" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM misc_config WHERE key = 'base_url';")" "1"
    for col in anticheat_enabled anticheat_auto_ban anticheat_similarity_threshold anticheat_flag_threshold anticheat_ban_duration_minutes testcase_visibility enable_pretests auto_system_test system_test_pretest_passed_only count_pretest_points system_test_status system_test_started_at system_test_finished_at system_test_total system_test_completed; do
        assert_eq "$label: contests.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'contests' AND column_name = '${col}';")" "1"
    done
    for col in total_cases passed_cases max_points case_points case_total compile_error judge_name rejudged_at grading_phase pretest_passed include_pretest_points is_virtual; do
        assert_eq "$label: submissions.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'submissions' AND column_name = '${col}';")" "1"
    done
    for col in case_number batch_id max_points checker_feedback input_preview expected_preview output_preview is_pretest; do
        assert_eq "$label: submission_testcases.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'submission_testcases' AND column_name = '${col}';")" "1"
    done
    for idx in idx_contests_auto_system_test idx_submissions_contest_sys_test; do
        assert_eq "$label: ${idx} exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND indexname = '${idx}';")" "1"
    done
    for col in short_circuit testcase_visibility; do
        assert_eq "$label: problems.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'problems' AND column_name = '${col}';")" "1"
    done

    for col in checker_status checker_compile_log checker_updated_at; do
        assert_eq "$label: problem_data.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'problem_data' AND column_name = '${col}';")" "1"
    done
    assert_eq "$label: submissions.public_id column exists" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'submissions' AND column_name = 'public_id';")" "1"
    assert_eq "$label: idx_submissions_public_id exists" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'submissions' AND indexname = 'idx_submissions_public_id';")" "1"

    assert_eq "$label: problems.difficulty_rating data_type" \
        "$(psql_val "$db_url" "SELECT data_type FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'problems' AND column_name = 'difficulty_rating';")" "integer"
    assert_eq "$label: problems.difficulty_rating is_nullable" \
        "$(psql_val "$db_url" "SELECT is_nullable FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'problems' AND column_name = 'difficulty_rating';")" "YES"

    local def_val
    def_val="$(psql_val "$db_url" "SELECT COALESCE(column_default, '') FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'problems' AND column_name = 'difficulty_rating';")"
    case "$def_val" in
        ""|NULL*)
            echo "  [PASS] $label: problems.difficulty_rating default is NULL (Unrated)"
            ;;
        *)
            echo "FAILED [$label: problems.difficulty_rating default]: expected NULL/empty, got '$def_val'" >&2
            exit 1
            ;;
    esac

    assert_eq "$label: idx_problems_difficulty_rating exists" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'problems' AND indexname = 'idx_problems_difficulty_rating';")" "1"

    assert_eq "$label: profiles.language_id removed" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'profiles' AND column_name = 'language_id';")" "0"
    assert_eq "$label: comments.contest_id removed" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'comments' AND column_name = 'contest_id';")" "0"
    assert_eq "$label: problems.difficulty removed" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'problems' AND column_name = 'difficulty';")" "0"
    assert_eq "$label: contest_participations view removed" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.views WHERE table_schema = 'public' AND table_name = 'contest_participations';")" "0"
    assert_eq "$label: idx_organization_members_org_user removed" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND indexname = 'idx_organization_members_org_user';")" "0"
    assert_eq "$label: idx_contest_registrations_contest removed" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND indexname = 'idx_contest_registrations_contest';")" "0"
    assert_eq "$label: contests_key_key constraint removed" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM pg_constraint WHERE conname = 'contests_key_key';")" "0"

    for col in auto_start container_name auto_start_disabled_by_crash last_auto_start_at last_crash_at last_crash_reason last_crash_error_id; do
        assert_eq "$label: judge_judge.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'judge_judge' AND column_name = '${col}';")" "1"
    done
    assert_eq "$label: idx_judge_judge_auto_start exists" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'judge_judge' AND indexname = 'idx_judge_judge_auto_start';")" "1"

    for col in audit_id actor_user_id actor_username actor_role client_ip action entity_type entity_id entity_label summary before_snapshot after_snapshot changed_fields revertible reverted_from_audit_id metadata_json created_at; do
        assert_eq "$label: admin_audit_logs.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'admin_audit_logs' AND column_name = '${col}';")" "1"
    done
    for idx in idx_admin_audit_logs_created_at idx_admin_audit_logs_entity idx_admin_audit_logs_actor idx_admin_audit_logs_action idx_admin_audit_logs_audit_id; do
        assert_eq "$label: ${idx} exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'admin_audit_logs' AND indexname = '${idx}';")" "1"
    done

    for col in pvp_points pvp_wins pvp_losses pvp_draws checkin_streak checkin_best_streak last_checkin_date pvp_ready_miss_count pvp_ready_miss_date pvp_queue_ban_until; do
        assert_eq "$label: users.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'users' AND column_name = '${col}';")" "1"
    done
    for tbl in user_daily_checkins pvp_point_ledger pvp_queue_entries pvp_matches pvp_match_participants pvp_ready_checks; do
        assert_eq "$label: ${tbl} table exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_name = '${tbl}';")" "1"
    done
    assert_eq "$label: pvp_queue_entries.priority_boost column exists" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'pvp_queue_entries' AND column_name = 'priority_boost';")" "1"
    assert_eq "$label: submissions.pvp_match_id column exists" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'submissions' AND column_name = 'pvp_match_id';")" "1"
    for cfg in pvp_enabled checkin_enabled pvp_1v1_stake_points pvp_1v1_draw_penalty_points pvp_1v1_duration_secs pvp_disconnect_grace_secs pvp_wrong_sub_penalty_secs pvp_ready_check_secs pvp_ready_penalty_base_secs pvp_ready_penalty_max_secs daily_checkin_rewards verified_storage_quota_bytes smtp_verification_status chat_enabled chat_global_enabled chat_dm_enabled chat_org_enabled chat_pvp_enabled chat_contest_enabled chat_max_message_len chat_rate_limit_count chat_rate_limit_window_secs; do
        assert_eq "$label: misc_config.${cfg} seeded" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM misc_config WHERE key = '${cfg}';")" "1"
    done
    for col in is_verified verified_at verified_by_user_id verified_method storage_quota_bytes chat_allow_dm chat_muted_until chat_mute_reason; do
        assert_eq "$label: users.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'users' AND column_name = '${col}';")" "1"
    done
    for col in owner_user_id source_context original_size_bytes size_bytes width height is_animated mime_type; do
        assert_eq "$label: media_files.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'media_files' AND column_name = '${col}';")" "1"
    done
    for col in lock_external_chat contest_chat_mode; do
        assert_eq "$label: contests.${col} column exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'contests' AND column_name = '${col}';")" "1"
    done
    for tbl in chat_channels chat_channel_members chat_messages chat_message_reactions chat_user_blocks chat_mutes; do
        assert_eq "$label: ${tbl} table exists" \
            "$(psql_val "$db_url" "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_name = '${tbl}';")" "1"
    done
    assert_eq "$label: global:lobby channel seeded" \
        "$(psql_val "$db_url" "SELECT COUNT(*) FROM chat_channels WHERE channel_key = 'global:lobby';")" "1"
}

echo "=========================================================="
echo "  TYYOJ CONSOLIDATED SQLX MIGRATION & RE-BASELINE TESTS   "
echo "=========================================================="

detect_postgres
echo "Using PostgreSQL at ${PG_HOST}:${PG_PORT} as '${PG_USER}' (backend: $BACKEND_BIN)"

# ------------------------------------------------------------------------------
# Test A: Fresh DB migrated via tyyoj-backend --migrate-only
# ------------------------------------------------------------------------------
echo ""
echo "[Test A] Fresh DB migration ($FRESH_DB)..."
drop_temp_db "$FRESH_DB"
psql "$ADMIN_DB_URL" -v ON_ERROR_STOP=1 -c "CREATE DATABASE \"$FRESH_DB\" OWNER \"$PG_USER\";" >/dev/null
FRESH_DB_URL="$(build_db_url "$FRESH_DB")"

env -u DATABASE_URL \
    TYYOJ_ENV="${TYYOJ_ENV:-test}" \
    TYYOJ_DATABASE_URL="$FRESH_DB_URL" \
    "$BACKEND_BIN" --migrate-only

verify_consolidated_schema_state "$FRESH_DB_URL" "Test A (Fresh DB)"

# ------------------------------------------------------------------------------
# Test B: Legacy-simulated DB passed to scripts/rebaseline_sqlx_migrations.sh --yes
# ------------------------------------------------------------------------------
echo ""
echo "[Test B] Legacy 001..018 simulated DB re-baseline ($REBASELINE_DB)..."
drop_temp_db "$REBASELINE_DB"
psql "$ADMIN_DB_URL" -v ON_ERROR_STOP=1 -c "CREATE DATABASE \"$REBASELINE_DB\" OWNER \"$PG_USER\";" >/dev/null
REBASELINE_DB_URL="$(build_db_url "$REBASELINE_DB")"

# First bootstrap full tables cleanly, then morph back to legacy 001..018 schema state
env -u DATABASE_URL \
    TYYOJ_ENV="${TYYOJ_ENV:-test}" \
    TYYOJ_DATABASE_URL="$REBASELINE_DB_URL" \
    "$BACKEND_BIN" --migrate-only

psql "$REBASELINE_DB_URL" -v ON_ERROR_STOP=1 <<'SQL'
DROP INDEX IF EXISTS idx_problems_difficulty_rating;
ALTER TABLE problems DROP CONSTRAINT IF EXISTS chk_problems_difficulty_rating;
ALTER TABLE problems DROP COLUMN IF EXISTS difficulty_rating;
ALTER TABLE problems ADD COLUMN difficulty SMALLINT CONSTRAINT problems_difficulty_check CHECK (difficulty BETWEEN 1 AND 5);
INSERT INTO problems (code, name, description, difficulty) VALUES
    ('p1', 'Problem 1', '', 1),
    ('p2', 'Problem 2', '', 5);

ALTER TABLE profiles ADD COLUMN language_id INT;
ALTER TABLE comments ADD COLUMN contest_id INT;
ALTER TABLE contests ADD CONSTRAINT contests_key_key UNIQUE (key);
CREATE INDEX idx_organization_members_org_user ON organization_members(organization_id, user_id);
CREATE INDEX idx_contest_registrations_contest ON contest_registrations(contest_id);
CREATE VIEW contest_participations AS SELECT 1 AS id;

DELETE FROM _sqlx_migrations;
INSERT INTO _sqlx_migrations (version, description, success, checksum, execution_time)
SELECT gs, 'legacy_migration_' || gs, TRUE, decode(repeat('00', 48), 'hex'), 1
FROM generate_series(1, 18) AS gs;
SQL

env -u TYYOJ_DATABASE_URL \
    TYYOJ_ENV="${TYYOJ_ENV:-test}" \
    DATABASE_URL="$REBASELINE_DB_URL" \
    TYYOJ_BACKEND_BIN="$BACKEND_BIN" \
    "$SCRIPT_DIR/rebaseline_sqlx_migrations.sh" --yes

verify_consolidated_schema_state "$REBASELINE_DB_URL" "Test B (Re-baselined Legacy DB)"

assert_eq "Test B: p1 legacy star 1 converted to difficulty_rating 800" \
    "$(psql_val "$REBASELINE_DB_URL" "SELECT difficulty_rating FROM problems WHERE code = 'p1';")" "800"
assert_eq "Test B: p2 legacy star 5 converted to difficulty_rating 2400" \
    "$(psql_val "$REBASELINE_DB_URL" "SELECT difficulty_rating FROM problems WHERE code = 'p2';")" "2400"
assert_eq "Test B: _sqlx_migrations_legacy_backup archived 18 legacy rows" \
    "$(psql_val "$REBASELINE_DB_URL" "SELECT COUNT(*) FROM _sqlx_migrations_legacy_backup WHERE version BETWEEN 1 AND 18;")" "18"

# ------------------------------------------------------------------------------
# Test C: Migration 012 default-0 & untouched-1500 reset (preserving rated users)
# ------------------------------------------------------------------------------
echo ""
echo "[Test C] Migration 012 unrated 1500 reset & rated history preservation..."
psql "$FRESH_DB_URL" -v ON_ERROR_STOP=1 <<'SQL'
DELETE FROM _sqlx_migrations WHERE version = 12;
ALTER TABLE profiles ALTER COLUMN rating SET DEFAULT 1500;
INSERT INTO users (username, email, password_hash, is_active, is_staff, is_superuser) VALUES
    ('mig_unrated', 'mig_unrated@test.local', 'x', TRUE, FALSE, FALSE),
    ('mig_rated_1500', 'mig_rated_1500@test.local', 'x', TRUE, FALSE, FALSE),
    ('mig_rated_1820', 'mig_rated_1820@test.local', 'x', TRUE, FALSE, FALSE);
INSERT INTO profiles (user_id, rating) VALUES
    ((SELECT id FROM users WHERE username = 'mig_unrated'), 1500),
    ((SELECT id FROM users WHERE username = 'mig_rated_1500'), 1500),
    ((SELECT id FROM users WHERE username = 'mig_rated_1820'), 1820);
INSERT INTO contests (key, name, start_time, end_time, format, is_rated)
VALUES ('mig_c1', 'Migration Rated Contest', NOW() - INTERVAL '2 hours', NOW() - INTERVAL '1 hour', 'ICPC', TRUE);
INSERT INTO contest_registrations (contest_id, user_id, rating_delta)
VALUES ((SELECT id FROM contests WHERE key = 'mig_c1'), (SELECT id FROM users WHERE username = 'mig_rated_1500'), 0);
SQL

env -u DATABASE_URL \
    TYYOJ_ENV="${TYYOJ_ENV:-test}" \
    TYYOJ_DATABASE_URL="$FRESH_DB_URL" \
    "$BACKEND_BIN" --migrate-only

assert_eq "Test C: profiles.rating default restored to 0" \
    "$(psql_val "$FRESH_DB_URL" "SELECT COALESCE(column_default, '') FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'profiles' AND column_name = 'rating';")" "0"
assert_eq "Test C: unrated 1500 account reset to 0" \
    "$(psql_val "$FRESH_DB_URL" "SELECT p.rating FROM profiles p JOIN users u ON u.id = p.user_id WHERE u.username = 'mig_unrated';")" "0"
assert_eq "Test C: rated 1500 account with contest history preserved" \
    "$(psql_val "$FRESH_DB_URL" "SELECT p.rating FROM profiles p JOIN users u ON u.id = p.user_id WHERE u.username = 'mig_rated_1500';")" "1500"
assert_eq "Test C: higher rated account preserved" \
    "$(psql_val "$FRESH_DB_URL" "SELECT p.rating FROM profiles p JOIN users u ON u.id = p.user_id WHERE u.username = 'mig_rated_1820';")" "1820"

# ------------------------------------------------------------------------------
# Test D: Migration 013 nullable problem ratings, checker cols & 64-char hash backfill
# ------------------------------------------------------------------------------
echo ""
echo "[Test D] Migration 013 nullable problem ratings & submission public_id backfill..."
psql "$FRESH_DB_URL" -v ON_ERROR_STOP=1 <<'SQL'
DELETE FROM _sqlx_migrations WHERE version = 13;
ALTER TABLE problems DROP CONSTRAINT IF EXISTS chk_problems_difficulty_rating;
ALTER TABLE problems ALTER COLUMN difficulty_rating SET DEFAULT 800;
DROP INDEX IF EXISTS idx_submissions_public_id;
ALTER TABLE submissions DROP COLUMN IF EXISTS public_id;
INSERT INTO problems (code, name, description, difficulty_rating) VALUES
    ('mig013_zero', 'Legacy Zero Problem', '', 0),
    ('mig013_rated', 'Legacy Rated Problem', '', 1600);
INSERT INTO submissions (problem_id, user_id, language, source_code) VALUES
    ((SELECT id FROM problems WHERE code = 'mig013_zero'), (SELECT id FROM users WHERE username = 'mig_unrated'), 'CPP14', 'int main(){}');
SQL

env -u DATABASE_URL \
    TYYOJ_ENV="${TYYOJ_ENV:-test}" \
    TYYOJ_DATABASE_URL="$FRESH_DB_URL" \
    "$BACKEND_BIN" --migrate-only

assert_eq "Test D: problems.difficulty_rating nullable restored" \
    "$(psql_val "$FRESH_DB_URL" "SELECT is_nullable FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'problems' AND column_name = 'difficulty_rating';")" "YES"
assert_eq "Test D: difficulty_rating <= 0 reset to NULL (Unrated)" \
    "$(psql_val "$FRESH_DB_URL" "SELECT COALESCE(difficulty_rating::TEXT, 'NULL') FROM problems WHERE code = 'mig013_zero';")" "NULL"
assert_eq "Test D: rated 1600 problem preserved" \
    "$(psql_val "$FRESH_DB_URL" "SELECT difficulty_rating FROM problems WHERE code = 'mig013_rated';")" "1600"
assert_eq "Test D: submission null public_id backfilled to 64-char SHA-256 hex" \
    "$(psql_val "$FRESH_DB_URL" "SELECT LENGTH(public_id) FROM submissions WHERE problem_id = (SELECT id FROM problems WHERE code = 'mig013_zero');")" "64"

# ------------------------------------------------------------------------------
# Test E: Migration 014 contest pretests, auto system test & virtual backfill
# ------------------------------------------------------------------------------
echo ""
echo "[Test E] Migration 014 pretests, system-test cols & backfill..."
psql "$FRESH_DB_URL" -v ON_ERROR_STOP=1 <<'SQL'
DELETE FROM _sqlx_migrations WHERE version = 14;
DROP INDEX IF EXISTS idx_contests_auto_system_test;
DROP INDEX IF EXISTS idx_submissions_contest_sys_test;
ALTER TABLE contests DROP CONSTRAINT IF EXISTS chk_contests_system_test_status;
ALTER TABLE contests
    DROP COLUMN IF EXISTS enable_pretests,
    DROP COLUMN IF EXISTS auto_system_test,
    DROP COLUMN IF EXISTS system_test_pretest_passed_only,
    DROP COLUMN IF EXISTS count_pretest_points,
    DROP COLUMN IF EXISTS system_test_status,
    DROP COLUMN IF EXISTS system_test_started_at,
    DROP COLUMN IF EXISTS system_test_finished_at,
    DROP COLUMN IF EXISTS system_test_total,
    DROP COLUMN IF EXISTS system_test_completed;
ALTER TABLE submissions DROP CONSTRAINT IF EXISTS chk_submissions_grading_phase;
ALTER TABLE submissions
    DROP COLUMN IF EXISTS grading_phase,
    DROP COLUMN IF EXISTS pretest_passed,
    DROP COLUMN IF EXISTS include_pretest_points,
    DROP COLUMN IF EXISTS is_virtual;
ALTER TABLE submission_testcases DROP COLUMN IF EXISTS is_pretest;

INSERT INTO contests (key, name, start_time, end_time, format, run_pretests_only)
VALUES ('mig014_pt', 'Migration Pretest Contest', NOW() - INTERVAL '2 hours', NOW() + INTERVAL '1 hour', 'OI', TRUE);
INSERT INTO contest_registrations (contest_id, user_id, is_virtual) VALUES
    ((SELECT id FROM contests WHERE key = 'mig014_pt'), (SELECT id FROM users WHERE username = 'mig_unrated'), FALSE),
    ((SELECT id FROM contests WHERE key = 'mig014_pt'), (SELECT id FROM users WHERE username = 'mig_rated_1500'), TRUE);
INSERT INTO submissions (problem_id, user_id, contest_id, language, source_code, verdict) VALUES
    ((SELECT id FROM problems WHERE code = 'mig013_zero'), (SELECT id FROM users WHERE username = 'mig_unrated'), (SELECT id FROM contests WHERE key = 'mig014_pt'), 'CPP14', 'int main(){}', 'AC'),
    ((SELECT id FROM problems WHERE code = 'mig013_zero'), (SELECT id FROM users WHERE username = 'mig_rated_1500'), (SELECT id FROM contests WHERE key = 'mig014_pt'), 'CPP14', 'int main(){}', 'AC');
SQL

env -u DATABASE_URL \
    TYYOJ_ENV="${TYYOJ_ENV:-test}" \
    TYYOJ_DATABASE_URL="$FRESH_DB_URL" \
    "$BACKEND_BIN" --migrate-only

assert_eq "Test E: contests.enable_pretests backfilled TRUE from legacy run_pretests_only" \
    "$(psql_val "$FRESH_DB_URL" "SELECT enable_pretests FROM contests WHERE key = 'mig014_pt';")" "t"
assert_eq "Test E: contests.system_test_status defaulted to idle" \
    "$(psql_val "$FRESH_DB_URL" "SELECT system_test_status FROM contests WHERE key = 'mig014_pt';")" "idle"
assert_eq "Test E: official contest submission kept is_virtual=false" \
    "$(psql_val "$FRESH_DB_URL" "SELECT s.is_virtual FROM submissions s JOIN users u ON u.id = s.user_id WHERE s.contest_id = (SELECT id FROM contests WHERE key = 'mig014_pt') AND u.username = 'mig_unrated' ORDER BY s.id DESC LIMIT 1;")" "f"
assert_eq "Test E: virtual contest submission backfilled is_virtual=true" \
    "$(psql_val "$FRESH_DB_URL" "SELECT s.is_virtual FROM submissions s JOIN users u ON u.id = s.user_id WHERE s.contest_id = (SELECT id FROM contests WHERE key = 'mig014_pt') AND u.username = 'mig_rated_1500' ORDER BY s.id DESC LIMIT 1;")" "t"
assert_eq "Test E: submission_testcases.is_pretest restored" \
    "$(psql_val "$FRESH_DB_URL" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'submission_testcases' AND column_name = 'is_pretest';")" "1"

# ------------------------------------------------------------------------------
# Test F: Migration 015 per-judge auto-start & crash circuit-breaker columns
# ------------------------------------------------------------------------------
echo ""
echo "[Test F] Migration 015 judge_judge auto-start & crash tracking..."
psql "$FRESH_DB_URL" -v ON_ERROR_STOP=1 <<'SQL'
DELETE FROM _sqlx_migrations WHERE version = 15;
DROP INDEX IF EXISTS idx_judge_judge_auto_start;
ALTER TABLE judge_judge
    DROP COLUMN IF EXISTS auto_start,
    DROP COLUMN IF EXISTS container_name,
    DROP COLUMN IF EXISTS auto_start_disabled_by_crash,
    DROP COLUMN IF EXISTS last_auto_start_at,
    DROP COLUMN IF EXISTS last_crash_at,
    DROP COLUMN IF EXISTS last_crash_reason,
    DROP COLUMN IF EXISTS last_crash_error_id;
SQL

env -u DATABASE_URL \
    TYYOJ_ENV="${TYYOJ_ENV:-test}" \
    TYYOJ_DATABASE_URL="$FRESH_DB_URL" \
    "$BACKEND_BIN" --migrate-only

assert_eq "Test F: judge_judge.auto_start restored" \
    "$(psql_val "$FRESH_DB_URL" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'judge_judge' AND column_name = 'auto_start';")" "1"
assert_eq "Test F: judge_judge.auto_start_disabled_by_crash restored" \
    "$(psql_val "$FRESH_DB_URL" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'judge_judge' AND column_name = 'auto_start_disabled_by_crash';")" "1"
assert_eq "Test F: judge_judge.last_crash_error_id restored" \
    "$(psql_val "$FRESH_DB_URL" "SELECT COUNT(*) FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'judge_judge' AND column_name = 'last_crash_error_id';")" "1"
assert_eq "Test F: idx_judge_judge_auto_start restored" \
    "$(psql_val "$FRESH_DB_URL" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'judge_judge' AND indexname = 'idx_judge_judge_auto_start';")" "1"

# ------------------------------------------------------------------------------
# Test G: Migration 016 immutable admin_audit_logs table & indexes
# ------------------------------------------------------------------------------
echo ""
echo "[Test G] Migration 016 admin_audit_logs idempotent restoration..."
psql "$FRESH_DB_URL" -v ON_ERROR_STOP=1 <<'SQL'
DELETE FROM _sqlx_migrations WHERE version = 16;
DROP TABLE IF EXISTS admin_audit_logs CASCADE;
SQL

env -u DATABASE_URL \
    TYYOJ_ENV="${TYYOJ_ENV:-test}" \
    TYYOJ_DATABASE_URL="$FRESH_DB_URL" \
    "$BACKEND_BIN" --migrate-only

assert_eq "Test G: admin_audit_logs table restored" \
    "$(psql_val "$FRESH_DB_URL" "SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_name = 'admin_audit_logs';")" "1"
for idx in idx_admin_audit_logs_created_at idx_admin_audit_logs_entity idx_admin_audit_logs_actor idx_admin_audit_logs_action idx_admin_audit_logs_audit_id; do
    assert_eq "Test G: ${idx} restored" \
        "$(psql_val "$FRESH_DB_URL" "SELECT COUNT(*) FROM pg_indexes WHERE schemaname = 'public' AND tablename = 'admin_audit_logs' AND indexname = '${idx}';")" "1"
done

# ------------------------------------------------------------------------------
# Test H: Migration 017 PvP Arena & Daily Check-In Streak idempotent restoration
# ------------------------------------------------------------------------------
echo ""
echo "[Test H] Migration 017 + 018 PvP Arena & Daily Check-In idempotent restoration..."
psql "$FRESH_DB_URL" -v ON_ERROR_STOP=1 <<'SQL'
DELETE FROM _sqlx_migrations WHERE version IN (17, 18);
ALTER TABLE submissions DROP COLUMN IF EXISTS pvp_match_id;
DROP TABLE IF EXISTS pvp_ready_checks CASCADE;
DROP TABLE IF EXISTS pvp_match_participants CASCADE;
DROP TABLE IF EXISTS pvp_matches CASCADE;
DROP TABLE IF EXISTS pvp_queue_entries CASCADE;
DROP TABLE IF EXISTS pvp_point_ledger CASCADE;
DROP TABLE IF EXISTS user_daily_checkins CASCADE;
ALTER TABLE users DROP CONSTRAINT IF EXISTS chk_users_pvp_points_non_negative;
ALTER TABLE users
    DROP COLUMN IF EXISTS pvp_points,
    DROP COLUMN IF EXISTS pvp_wins,
    DROP COLUMN IF EXISTS pvp_losses,
    DROP COLUMN IF EXISTS pvp_draws,
    DROP COLUMN IF EXISTS checkin_streak,
    DROP COLUMN IF EXISTS checkin_best_streak,
    DROP COLUMN IF EXISTS last_checkin_date,
    DROP COLUMN IF EXISTS pvp_ready_miss_count,
    DROP COLUMN IF EXISTS pvp_ready_miss_date,
    DROP COLUMN IF EXISTS pvp_queue_ban_until;
SQL

env -u DATABASE_URL \
    TYYOJ_ENV="${TYYOJ_ENV:-test}" \
    TYYOJ_DATABASE_URL="$FRESH_DB_URL" \
    "$BACKEND_BIN" --migrate-only

verify_consolidated_schema_state "$FRESH_DB_URL" "Test H (Migration 017+018 restored)"

# ------------------------------------------------------------------------------
# Test I: Migration 018 Ready-Check & Dodge Penalty idempotent restoration
# ------------------------------------------------------------------------------
echo ""
echo "[Test I] Migration 018 PvP Ready-Check & Priority Queue idempotent restoration..."
psql "$FRESH_DB_URL" -v ON_ERROR_STOP=1 <<'SQL'
DELETE FROM _sqlx_migrations WHERE version = 18;
DROP TABLE IF EXISTS pvp_ready_checks CASCADE;
ALTER TABLE pvp_queue_entries DROP COLUMN IF EXISTS priority_boost;
ALTER TABLE users
    DROP COLUMN IF EXISTS pvp_ready_miss_count,
    DROP COLUMN IF EXISTS pvp_ready_miss_date,
    DROP COLUMN IF EXISTS pvp_queue_ban_until;
SQL

env -u DATABASE_URL \
    TYYOJ_ENV="${TYYOJ_ENV:-test}" \
    TYYOJ_DATABASE_URL="$FRESH_DB_URL" \
    "$BACKEND_BIN" --migrate-only

verify_consolidated_schema_state "$FRESH_DB_URL" "Test I (Migration 018 restored)"

# ------------------------------------------------------------------------------
# Test J: Migration 019 Verified Role, Media Quota & 5-Channel Chat restoration
# ------------------------------------------------------------------------------
echo ""
echo "[Test J] Migration 019 Verified Role, Media Quota & 5-Channel Chat idempotent restoration..."
psql "$FRESH_DB_URL" -v ON_ERROR_STOP=1 <<'SQL'
DELETE FROM _sqlx_migrations WHERE version = 19;
DROP TABLE IF EXISTS chat_mutes CASCADE;
DROP TABLE IF EXISTS chat_user_blocks CASCADE;
DROP TABLE IF EXISTS chat_message_reactions CASCADE;
DROP TABLE IF EXISTS chat_messages CASCADE;
DROP TABLE IF EXISTS chat_channel_members CASCADE;
DROP TABLE IF EXISTS chat_channels CASCADE;
ALTER TABLE contests
    DROP CONSTRAINT IF EXISTS chk_contests_chat_mode,
    DROP COLUMN IF EXISTS lock_external_chat,
    DROP COLUMN IF EXISTS contest_chat_mode;
ALTER TABLE media_files
    DROP CONSTRAINT IF EXISTS chk_media_files_source_context,
    DROP COLUMN IF EXISTS owner_user_id,
    DROP COLUMN IF EXISTS source_context,
    DROP COLUMN IF EXISTS original_size_bytes,
    DROP COLUMN IF EXISTS size_bytes,
    DROP COLUMN IF EXISTS width,
    DROP COLUMN IF EXISTS height,
    DROP COLUMN IF EXISTS is_animated,
    DROP COLUMN IF EXISTS mime_type;
ALTER TABLE users
    DROP COLUMN IF EXISTS is_verified,
    DROP COLUMN IF EXISTS verified_at,
    DROP COLUMN IF EXISTS verified_by_user_id,
    DROP COLUMN IF EXISTS verified_method,
    DROP COLUMN IF EXISTS storage_quota_bytes,
    DROP COLUMN IF EXISTS chat_allow_dm,
    DROP COLUMN IF EXISTS chat_muted_until,
    DROP COLUMN IF EXISTS chat_mute_reason;
SQL

env -u DATABASE_URL \
    TYYOJ_ENV="${TYYOJ_ENV:-test}" \
    TYYOJ_DATABASE_URL="$FRESH_DB_URL" \
    "$BACKEND_BIN" --migrate-only

verify_consolidated_schema_state "$FRESH_DB_URL" "Test J (Migration 019 restored)"

echo ""
echo "ALL CONSOLIDATED SQLX MIGRATION & RE-BASELINE TESTS PASSED!"
