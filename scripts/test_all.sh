#!/usr/bin/env bash
# Script: test_all.sh
# Description: Enforces production isolation guards, runs zero-warning build gates across
#              all repos, and executes all verification suites against an ephemeral isolated
#              test stack (DB: tyyoj_test, Redis DB: 1, Port: 17729).
set -e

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
export TYYOJ_ROOT TYYOJ_INFRA_DIR="$INFRA_DIR"

TYYOJ_COMPACT_LOG="${TYYOJ_COMPACT_LOG:-0}"
ISOLATED_MODE=0
for arg in "$@"; do
    case "$arg" in
        --quiet-log|--compact) TYYOJ_COMPACT_LOG=1 ;;
        --isolated-suites) ISOLATED_MODE=1 ;;
    esac
done
export TYYOJ_COMPACT_LOG

run_compact_step() {
    local label="$1"
    shift
    if [ "${TYYOJ_COMPACT_LOG:-0}" = "1" ]; then
        local tmp_log rc=0
        tmp_log="$(mktemp "${TMPDIR:-/tmp}/tyyoj_test_step_XXXXXX.log")"
        "$@" >"$tmp_log" 2>&1 || rc=$?
        if [ "$rc" -eq 0 ]; then
            local lines
            lines="$(wc -l < "$tmp_log")"
            rm -f "$tmp_log"
            echo "[PASS] ${label} (${lines} lines)"
        else
            echo "[FAIL] ${label} (exit=${rc})" >&2
            tail -n 80 "$tmp_log" >&2
            rm -f "$tmp_log"
            return "$rc"
        fi
    else
        "$@"
    fi
}

run_suite() {
    local label="$1"
    shift
    flush_rate_limits
    run_compact_step "$label" "$@"
    if [ "${TYYOJ_COMPACT_LOG:-0}" != "1" ]; then
        echo ""
    fi
}

# Production Safety Guard: Abort immediately if targeting production env or non-test DB
for VAR_VAL in "${TYYOJ_ENV:-}" "${NODE_ENV:-}"; do
    LOWER_VAL="$(printf '%s' "$VAR_VAL" | tr '[:upper:]' '[:lower:]')"
    if [ "$LOWER_VAL" = "production" ] || [ "$LOWER_VAL" = "prod" ]; then
        echo "ABORT: test_all.sh refuses to run when TYYOJ_ENV/NODE_ENV='$VAR_VAL'." >&2
        exit 1
    fi
done

for DB_VAR in "${TYYOJ_DATABASE_URL:-}" "${DATABASE_URL:-}"; do
    if [ -n "$DB_VAR" ]; then
        DB_TAIL="${DB_VAR%%\?*}"
        DB_NAME="${DB_TAIL##*/}"
        if [ "$DB_NAME" != "tyyoj_test" ]; then
            echo "ABORT: Database URL targets '$DB_NAME' instead of isolated 'tyyoj_test'." >&2
            exit 1
        fi
    fi
done

flush_rate_limits() {
    local rdb="${TYYOJ_REDIS_DB:-1}"
    redis-cli -n "$rdb" --scan --pattern 'tyyoj:rl:*' 2>/dev/null | xargs -r redis-cli -n "$rdb" DEL >/dev/null 2>&1 || true
    redis-cli -n "$rdb" --scan --pattern 'tyyoj:lock:*' 2>/dev/null | xargs -r redis-cli -n "$rdb" DEL >/dev/null 2>&1 || true
}

run_isolated_suites() {
    echo "=== RUNNING ALL 39 ISOLATED E2E VERIFICATION SUITES (ENV=${TYYOJ_ENV}, URL=${TYYOJ_BASE_URL}) ==="

    run_suite "5. Auth, Tokens, RBAC" python3 "$SCRIPT_DIR/test_auth_and_2fa.py"
    run_suite "6. Route Security & Privilege Guards" python3 "$SCRIPT_DIR/test_route_security.py"
    run_suite "7. Socket.IO & TCP Bridge" python3 "$SCRIPT_DIR/test_socketio_and_bridge.py"
    run_suite "8. Offline LaTeX & KaTeX Rendering" python3 "$SCRIPT_DIR/test_latex_rendering.py"
    run_suite "9. End-to-End Features, Scoreboard & Elo" python3 "$SCRIPT_DIR/test_e2e_features.py"
    run_suite "10. Security, Error Sanitization & Content" python3 "$SCRIPT_DIR/test_security_and_public_content.py"
    run_suite "11. SQLi Hardening & Auth Audit" python3 "$SCRIPT_DIR/test_sqli_and_auth_hardening.py"
    run_suite "12. MLE, 6-Language Support & Branding" python3 "$SCRIPT_DIR/test_mle_and_languages.py"
    run_suite "13. Submissions, Judge Telemetry & Bilingual" python3 "$SCRIPT_DIR/test_routes_profile_and_status.py"
    run_suite "14. Bilingual Parity & Content Translations" python3 "$SCRIPT_DIR/test_bilingual_and_translations.py"
    run_suite "15. Podman Live IDE & Admin Dashboard" python3 "$SCRIPT_DIR/test_liveide_and_admin.py"
    run_suite "16. Problem Admin & Embedded PDF" python3 "$SCRIPT_DIR/test_problem_admin_and_pdf.py"
    run_suite "17. Testcase ZIPs, Data UI & Live Judging" python3 "$SCRIPT_DIR/test_testcase_uploads.py"
    run_suite "18. Organizations Subsystem & Quotas" python3 "$SCRIPT_DIR/test_organizations.py"
    run_suite "19. 3-Form Brand Allowlist & WebP Logo" python3 "$SCRIPT_DIR/test_brand_and_webp.py"
    run_suite "20. User Settings & Custom Script Isolation" python3 "$SCRIPT_DIR/test_user_settings.py"
    run_suite "21. Admin Hierarchy & Universal Media" python3 "$SCRIPT_DIR/test_media_and_admin_hierarchy.py"
    run_suite "22. Rate Limiting, 2FA Anti-Replay & Uploads" python3 "$SCRIPT_DIR/test_security_hardening_and_chunk_upload.py"
    run_suite "23. Responsive Layout & Anti-Overflow" node "$SCRIPT_DIR/test_responsive_layout.mjs"
    run_suite "24. Full Contest Subsystem" python3 "$SCRIPT_DIR/test_contests_full.py"
    run_suite "25. Avatar WebP Pipeline & CSP Hardening" python3 "$SCRIPT_DIR/test_avatar_and_xss_protection.py"
    run_suite "26. Script-Injection Rejection & Judge GUI" python3 "$SCRIPT_DIR/test_script_blocking_and_judge_gui.py"
    run_suite "27. Full Blog Subsystem" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_blog_full.py"
    run_suite "28. Health, Samples, Cache & UX Wins" python3 "$SCRIPT_DIR/test_phase1_ux_and_cache.py"
    run_suite "29. Cloudflared, Podman Lifecycle & Port 7729" python3 "$SCRIPT_DIR/test_cloudflared_and_prod_isolation.py"
    run_suite "30. Owner Bootstrap, Admin Users & Groups" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_admin_accounts_and_bootstrap.py"
    run_suite "31. Org RBAC, Capabilities & Cross-Org IDOR" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_organization_permissions.py"
    run_suite "32. Full-Site 5-Tier RBAC & Realtime Audit" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_full_rbac_audit.py"
    run_suite "33. Auth, Contest Similarity & Shield" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_auth_anticheat_and_shield.py"
    run_suite "34. Live IDE, Markdown/LaTeX & Background" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_ide_markdown_and_background.py"
    run_suite "35. Unified Runner & Cloud Code Storage" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_ide_cloud_and_runner.py"
    run_suite "36. Inline Live Judging & Socket.IO" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_inline_live_judging.py"
    run_suite "37. No Implicit SC, Priority Rejudge & Vis" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_rejudge_no_sc_and_visibility.py"
    run_suite "38. DB Error Logging & Cloudflared Control" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_error_logging_and_cloudflared.py"
    run_suite "39. IDE Runner, Judge Grading & Base URL" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_ide_profile_media_and_base_url.py"
    run_suite "40. Custom Checker, Unrated & Sub Hash" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_custom_checker_unrated_last_code_and_sub_hash.py"
    run_suite "41. Pretest Judging & System Testing" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_pretest_and_system_test.py"
    run_suite "42. Judge Auto-Start & Circuit Breaker" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_judge_autostart_circuit_breaker.py"
    run_suite "43. Problem Edit RBAC, Audit Log & Safe Revert" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_admin_audit_and_revert.py"
    run_suite "44. Problem Progress Column, Filters & Sort" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_problem_progress_column.py"
    run_suite "45. PvP Arena & Daily Check-In Streak" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_pvp_and_checkin.py"
    run_suite "46. Verified User, 50MB Quota & Lossless WebP" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_verified_media_webp.py"
    run_suite "47. 5-Channel Chat & Anti-Cheat Locks" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_chat_system.py"
}

if [ "$ISOLATED_MODE" -eq 1 ]; then
    run_isolated_suites
    echo "=========================================================="
    echo "  ALL 43 ISOLATED E2E SUITES PASSED (0 WARNINGS)!       "
    echo "=========================================================="
    exit 0
fi

echo "=========================================================="
echo "   TOI YÊU YURI ONLINE JUDGE (TYYOJ) TEST SUITE"
echo "=========================================================="

# 0. Automated Zero-Warning Compiler, Linter, Bundler & Config Quality Gate
echo "=== 0. ZERO-WARNING QUALITY GATE ==="
if [ -f "$HOME/.cargo/env" ]; then
    # shellcheck disable=SC1091
    source "$HOME/.cargo/env"
fi
for CRATE_DIR in "$PROJECT_DIR/tyyoj-shared" "$PROJECT_DIR/tyyoj-judge" "$PROJECT_DIR/tyyoj-backend"; do
    crate_name="$(basename "$CRATE_DIR")"
    if [ "${TYYOJ_COMPACT_LOG:-0}" = "1" ]; then
        run_compact_step "Rust clippy+doc ($crate_name)" bash -c 'cd "$1" && cargo clippy --quiet --all-targets --all-features -- -D warnings && RUSTDOCFLAGS="-D warnings" cargo doc --no-deps --quiet' _ "$CRATE_DIR"
    else
        echo "Checking Rust workspace: ${crate_name}..."
        (cd "$CRATE_DIR" && cargo clippy --all-targets --all-features -- -D warnings && RUSTDOCFLAGS="-D warnings" cargo doc --no-deps --quiet)
    fi
done

if [ "${TYYOJ_COMPACT_LOG:-0}" = "1" ]; then
    run_compact_step "Frontend tsc+eslint+vitest+vite" bash -c 'cd "$1" && npx tsc --noEmit && npm run lint && npm test && npm run build >/tmp/tyyoj-vite-check.log 2>&1 && ! grep -qiE "chunks are larger than 500 kB|^\(!\)" /tmp/tyyoj-vite-check.log || { cat /tmp/tyyoj-vite-check.log; exit 1; }' _ "$PROJECT_DIR/tyyoj-frontend"
else
    echo "Checking Frontend TypeScript, ESLint (--max-warnings=0), unit tests & Vite build..."
    (cd "$PROJECT_DIR/tyyoj-frontend" && npx tsc --noEmit && npm run lint && npm test && npm run build >/tmp/tyyoj-vite-check.log 2>&1)
    if grep -qiE "chunks are larger than 500 kB|^\(!\)" /tmp/tyyoj-vite-check.log; then
        cat /tmp/tyyoj-vite-check.log
        echo "FAILED: Vite build emitted warnings or oversized chunks!"
        exit 1
    fi
    echo "Frontend zero-warning check passed."
fi

run_compact_step "tyyoj-realtime tests" bash -c 'cd "$1" && npm test' _ "$PROJECT_DIR/tyyoj-realtime"
run_compact_step "tyyoj-media tests" bash -c 'cd "$1" && npm test' _ "$PROJECT_DIR/tyyoj-media"
echo "Checking Node.js, Shell, Python, Nginx & Podman Compose syntax/warnings..."
node --check "$PROJECT_DIR/tyyoj-realtime/src/server.js"
node --check "$PROJECT_DIR/tyyoj-media/src/server.js"
node --check "$SCRIPT_DIR/test_responsive_layout.mjs"
for SH_FILE in "$SCRIPT_DIR"/*.sh; do
    bash -n "$SH_FILE"
done
python3 -W error::SyntaxWarning -W error::DeprecationWarning -c '
import glob, py_compile, sys
for p in sorted(glob.glob(sys.argv[1] + "/*.py")):
    py_compile.compile(p, doraise=True)
' "$SCRIPT_DIR"
sudo nginx -t -p "$TYYOJ_ROOT" -c "$INFRA_DIR/nginx.conf"
podman-compose -f "$INFRA_DIR/podman-compose.yml" config >/dev/null
podman-compose -f "$INFRA_DIR/podman/podman-compose.yml" config >/dev/null
podman-compose -f "$INFRA_DIR/podman/podman-compose.prod.yml" config >/dev/null
podman-compose -f "$INFRA_DIR/podman/podman-compose.test.yml" config >/dev/null
echo "Checking Workspace Portability across all 9 repositories (zero hardcoded personal/workspace paths)..."
python3 - "$TYYOJ_ROOT" <<'PYEOF'
import os
import re
import subprocess
import sys
from pathlib import Path

root = Path(sys.argv[1]).resolve()
repos = [
    "tyyoj",
    "tyyoj-docs",
    "tyyoj-shared",
    "tyyoj-backend",
    "tyyoj-judge",
    "tyyoj-realtime",
    "tyyoj-frontend",
    "tyyoj-media",
    "tyyoj-infra",
]

# Build matchers dynamically so test_all.sh itself stays free of forbidden literals.
forbidden_res = [
    re.compile(r"/" + "home/" + "nom" + "oka"),
    re.compile(r"/" + r"home/[a-zA-Z0-9._-]+/projects/tyy" + "oj"),
    re.compile(r"/" + "Users/"),
    re.compile(r"~/" + "projects/tyy" + "oj"),
    re.compile(r"\$HOME/" + "projects/tyy" + "oj"),
    re.compile(r"(?:^|[\s`'\"=:])/" + "projects/tyy" + "oj"),
]

violations = []
for repo in repos:
    repo_dir = root / repo
    if not (repo_dir / ".git").exists():
        continue
    tracked = subprocess.check_output(["git", "-C", str(repo_dir), "ls-files"], text=True).splitlines()
    for rel in tracked:
        if repo == "tyyoj-infra" and rel in (
            "systemd/tyyoj-stack.service",
            "podman/systemd/tyyoj-nginx.container",
        ):
            violations.append(f"{repo}/{rel}: generated systemd/Quadlet unit must not be tracked in Git (use *.in templates)")
            continue
        fp = repo_dir / rel
        if not fp.is_file():
            continue
        try:
            text = fp.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for idx, line in enumerate(text.splitlines(), 1):
            for pat in forbidden_res:
                if pat.search(line):
                    violations.append(f"{repo}/{rel}:{idx}: {line.strip()[:140]}")
                    break

if violations:
    print("FAILED: Workspace portability violations detected:", file=sys.stderr)
    for v in violations[:30]:
        print(f"  - {v}", file=sys.stderr)
    sys.exit(1)
print("Portability check passed: zero hardcoded personal/workspace paths across all 9 tracked repos.")
PYEOF
echo "SUCCESS: Zero-Warning Quality Gate passed!"
echo ""

# 0b. Split SQLite AI Brain & 9-Repo .gitignore Hygiene
run_compact_step "0b. AI Brain & 9-Repo Hygiene" python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_ai_brain_and_hygiene.py"

# 1. No CDN assets
run_compact_step "1. No CDN assets" "$SCRIPT_DIR/test_no_cdn_assets.sh"

# 2. Route & Template Parity
run_compact_step "2. Route & Template Parity" python3 "$SCRIPT_DIR/test_route_and_template_parity.py"

# 3. Contest Scoring & Elo
run_compact_step "3. Contest Scoring & Elo" python3 "$SCRIPT_DIR/test_contest_scoring_and_elo.py"

# 4. Sandbox Isolation
run_compact_step "4. Sandbox Isolation" "$SCRIPT_DIR/test_sandbox_isolation.sh"

# Ensure release binaries used by isolated tests & migration suites match current source
run_compact_step "Build release tyyoj-judge" bash -c 'cd "$1" && cargo build --release --quiet' _ "$PROJECT_DIR/tyyoj-judge"
run_compact_step "Build release tyyoj-backend" bash -c 'cd "$1" && cargo build --release --quiet' _ "$PROJECT_DIR/tyyoj-backend"

# Execute Suites 5-47 inside isolated ephemeral test harness (DB: tyyoj_test, Redis DB 1, Port 17729)
"$SCRIPT_DIR/run_isolated_tests.sh" "$0" --isolated-suites

# 48. Consolidated SQLx Schema & Re-Baseline Migrations
run_compact_step "48. Consolidated SQLx Migrations" "$SCRIPT_DIR/test_db_consolidated_migrations.sh"

echo "=========================================================="
echo "  ALL 48 TYYOJ SUITES & QUALITY GATES PASSED 100%!       "
echo "=========================================================="
