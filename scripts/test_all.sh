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
    echo "=== RUNNING ALL 38 ISOLATED E2E VERIFICATION SUITES (ENV=${TYYOJ_ENV}, URL=${TYYOJ_BASE_URL}) ==="

    # 5. Auth, Tokens, RBAC
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_auth_and_2fa.py"
    echo ""

    # 6. Route Security & Privilege Escalation Guards
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_route_security.py"
    echo ""

    # 7. Socket.IO & TCP Bridge
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_socketio_and_bridge.py"
    echo ""

    # 8. Offline LaTeX & KaTeX Rendering
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_latex_rendering.py"
    echo ""

    # 9. End-to-End Features, Scoreboard, Elo & Moderation
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_e2e_features.py"
    echo ""

    # 10. Security, Error Sanitization & Anti-Fingerprinting
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_security_and_public_content.py"
    echo ""

    # 11. SQL Injection Hardening, Password Strength & Auth Form Audit
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_sqli_and_auth_hardening.py"
    echo ""

    # 12. Memory Limit Enforcement (MLE), 6-Language Support & Branding Audit
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_mle_and_languages.py"
    echo ""

    # 13. Submissions/Status Routes, Role-Based Judge Telemetry, User Profile & Bilingual Support
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_routes_profile_and_status.py"
    echo ""

    # 14. Full Bilingual Parity, Content Translations Schema & Management API
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_bilingual_and_translations.py"
    echo ""

    # 15. Podman-Isolated Live IDE, Resource Enforcement & Admin Management Dashboard
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_liveide_and_admin.py"
    echo ""

    # 16. WPAdmin Problem Creation/Editing, Numeric Difficulty Rating, Roles, Bans & Embedded PDF Statement
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_problem_admin_and_pdf.py"
    echo ""

    # 17. Testcase ZIP Uploads (Themis & Codeforces/Polygon), Editing Data UI, File I/O & Live Judging
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_testcase_uploads.py"
    echo ""

    # 18. Full Organization Subsystem (Directory, Workspace, Join Requests, Quotas, Tags & Admin UI)
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_organizations.py"
    echo ""

    # 19. Strict 3-Form Brand Allowlist & Native WebP Logo Pipeline Verification
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_brand_and_webp.py"
    echo ""

    # 20. User Settings (/settings), Custom Script Isolation & Navbar/Page Toggle Cleanup
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_user_settings.py"
    echo ""

    # 21. Admin Hierarchy, Tier Quotas & Universal Media Library (64-Char IDs, Base URL, Safe Serving)
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_media_and_admin_hierarchy.py"
    echo ""

    # 22. Security Hardening, Multi-Layer Rate Limiting, 2FA Anti-Replay, SSRF & Chunked File Uploads
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_security_hardening_and_chunk_upload.py"
    echo ""

    # 23. Responsive Layout, Navbar Single-Line & Anti-Overflow Verification Across Viewports
    flush_rate_limits
    node "$SCRIPT_DIR/test_responsive_layout.mjs"
    echo ""

    # 24. Full Contest Subsystem (Hub, Detail View, Access Gating, Submission Limits, Admin Manager)
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_contests_full.py"
    echo ""

    # 25. User Avatar System (1:1 WebP Pipeline) & Script Injection / CSP Hardening
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_avatar_and_xss_protection.py"
    echo ""

    # 26. Active Script-Injection Rejection & Web GUI Judge Server Creation/Rotation
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_script_blocking_and_judge_gui.py"
    echo ""

    # 27. Full Blog Subsystem (Blog CRUD, Bilingual, Tags, Comments, XSS Blocking)
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_blog_full.py"
    echo ""

    # 28. Phase 1: Health, Real Problem Samples, Redis Cache/Single-Flight, Pagination & UX Quick Wins
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_phase1_ux_and_cache.py"
    echo ""

    # 29. Cloudflared Web UI Configuration, Podman Lifecycle, Port 7729 Ingress & Production Isolation Guards
    flush_rate_limits
    python3 "$SCRIPT_DIR/test_cloudflared_and_prod_isolation.py"
    echo ""

    # 30. One-Time .env Owner Bootstrap Lock, Admin Users/Groups CRUD & Strict Owner Protection
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_admin_accounts_and_bootstrap.py"
    echo ""

    # 31. Organization RBAC, Capability Flags, Cross-Org IDOR & Admin Promotion/Demotion
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_organization_permissions.py"
    echo ""

    # 32. Full-Site 5-Tier RBAC, Isolation, Scoreboard Freeze & Realtime/Media Security Audit
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_full_rbac_audit.py"
    echo ""

    # 33. Auth Login/Register, Contest Similarity Anti-Cheat & Full-Page Screenshot Shield
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_auth_anticheat_and_shield.py"
    echo ""

    # 34. Rebuilt Live IDE, Markdown/LaTeX Directives, Server Track Totals & Custom User Background
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_ide_markdown_and_background.py"
    echo ""

    # 35. Unified Problem/LiveIDE Multi-Testcase Runner & Cloud Code Storage API
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_ide_cloud_and_runner.py"
    echo ""

    # 36. Inline Live Judging Progress, Redis Pub/Sub, Socket.IO & Score Card E2E
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_inline_live_judging.py"
    echo ""

    # 37. No Implicit SC, Non-Stuck Priority Rejudge Queue & Configurable Submission Visibility
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_rejudge_no_sc_and_visibility.py"
    echo ""

    # 38. DB Error Logging, Secret Redaction, RBAC Diagnostics & Cloudflared Socket Control
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_error_logging_and_cloudflared.py"
    echo ""

    # 39. Dedicated tyyoj-ide-runner, Judge Grading, Media Magic Bytes, Profile Settings & Admin BASE_URL
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_ide_profile_media_and_base_url.py"
    echo ""

    # 40. Bundled testlib.h Custom Checker, Unrated Problem Creation, Last-Code Auto-Load & 64-char Sub Hashes
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_custom_checker_unrated_last_code_and_sub_hash.py"
    echo ""

    # 41. Pretest Judging, Virtual Full Exception, Auto/Manual System Testing & Pretest Point Normalization
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_pretest_and_system_test.py"
    echo ""

    # 42. Per-Judge Auto-Start Watchdog, Crash Reporting & Automatic Circuit Breaker
    flush_rate_limits
    python3 -W error::SyntaxWarning -W error::DeprecationWarning "$SCRIPT_DIR/test_judge_autostart_circuit_breaker.py"
    echo ""
}

if [ "${1:-}" = "--isolated-suites" ]; then
    run_isolated_suites
    echo "=========================================================="
    echo "  ALL 38 ISOLATED E2E SUITES PASSED (0 WARNINGS)!       "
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
    echo "Checking Rust workspace: $(basename "$CRATE_DIR")..."
    (cd "$CRATE_DIR" && cargo clippy --all-targets --all-features -- -D warnings && RUSTDOCFLAGS="-D warnings" cargo doc --no-deps --quiet)
done

echo "Checking Frontend TypeScript, ESLint (--max-warnings=0), unit tests & Vite build..."
(cd "$PROJECT_DIR/tyyoj-frontend" && npx tsc --noEmit && npm run lint && npm test && npm run build >/tmp/tyyoj-vite-check.log 2>&1)
if grep -qiE "chunks are larger than 500 kB|^\(!\)" /tmp/tyyoj-vite-check.log; then
    cat /tmp/tyyoj-vite-check.log
    echo "FAILED: Vite build emitted warnings or oversized chunks!"
    exit 1
fi
echo "Frontend zero-warning check passed."

echo "Checking Node.js, Shell, Python, Nginx & Podman Compose syntax/warnings..."
node --check "$PROJECT_DIR/tyyoj-realtime/src/server.js"
node --check "$PROJECT_DIR/tyyoj-media/src/server.js"
node --check "$SCRIPT_DIR/test_responsive_layout.mjs"
(cd "$PROJECT_DIR/tyyoj-realtime" && npm test)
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

# 1. No CDN assets
"$SCRIPT_DIR/test_no_cdn_assets.sh"
echo ""

# 2. Route & Template Parity
python3 "$SCRIPT_DIR/test_route_and_template_parity.py"
echo ""

# 3. Contest Scoring & Elo
python3 "$SCRIPT_DIR/test_contest_scoring_and_elo.py"
echo ""

# 4. Sandbox Isolation
"$SCRIPT_DIR/test_sandbox_isolation.sh"
echo ""

# Ensure release binaries used by isolated tests & migration suites match current source
(cd "$PROJECT_DIR/tyyoj-judge" && cargo build --release --quiet)
(cd "$PROJECT_DIR/tyyoj-backend" && cargo build --release --quiet)

# Execute Suites 5-41 inside isolated ephemeral test harness (DB: tyyoj_test, Redis DB 1, Port 17729)
"$SCRIPT_DIR/run_isolated_tests.sh" "$0" --isolated-suites

# 43. Consolidated SQLx Schema & Re-Baseline Migrations
"$SCRIPT_DIR/test_db_consolidated_migrations.sh"
echo ""

echo "=========================================================="
echo "  ALL 43 TYYOJ SUITES & QUALITY GATES PASSED 100%!       "
echo "=========================================================="
