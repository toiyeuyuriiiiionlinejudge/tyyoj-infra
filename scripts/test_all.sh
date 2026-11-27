#!/usr/bin/env bash
# Script: test_all.sh
# Description: Runs zero-warning build gates across all repos and executes all 24 verification suites on Port 80.
set -e

echo "=========================================================="
echo "   TOI YÊU YURI ONLINE JUDGE (TYYOJ) TEST SUITE"
echo "=========================================================="

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INFRA_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PROJECT_DIR="$(cd "$INFRA_DIR/.." && pwd)"

flush_rate_limits() {
    redis-cli --scan --pattern 'tyyoj:rl:*' 2>/dev/null | xargs -r redis-cli DEL >/dev/null 2>&1 || true
    redis-cli --scan --pattern 'tyyoj:lock:*' 2>/dev/null | xargs -r redis-cli DEL >/dev/null 2>&1 || true
}

flush_rate_limits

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

echo "Checking Frontend TypeScript, ESLint (--max-warnings=0) & Vite build..."
(cd "$PROJECT_DIR/tyyoj-frontend" && npx tsc --noEmit && npm run lint && npm run build >/tmp/tyyoj-vite-check.log 2>&1)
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
sudo nginx -t -c "$INFRA_DIR/nginx.conf"
podman-compose -f "$INFRA_DIR/podman-compose.yml" config >/dev/null
podman-compose -f "$INFRA_DIR/podman/podman-compose.yml" config >/dev/null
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

# 5. Auth, Tokens, RBAC (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_auth_and_2fa.py"
echo ""

# 6. Route Security & Privilege Escalation Guards (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_route_security.py"
echo ""

# 7. Socket.IO & TCP Bridge (Port 80 & :9999)
flush_rate_limits
python3 "$SCRIPT_DIR/test_socketio_and_bridge.py"
echo ""

# 8. Offline LaTeX & KaTeX Rendering (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_latex_rendering.py"
echo ""

# 9. End-to-End Features, Scoreboard, Elo & Moderation (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_e2e_features.py"
echo ""

# 10. Security, Error Sanitization & Anti-Fingerprinting (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_security_and_public_content.py"
echo ""

# 11. SQL Injection Hardening, Password Strength & Auth Form Audit (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_sqli_and_auth_hardening.py"
echo ""

# 12. Memory Limit Enforcement (MLE), 6-Language Support & Branding Audit (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_mle_and_languages.py"
echo ""

# 13. Submissions/Status Routes, Role-Based Judge Telemetry, User Profile & Bilingual Support (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_routes_profile_and_status.py"
echo ""

# 14. Full Bilingual Parity, Content Translations Schema & Management API (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_bilingual_and_translations.py"
echo ""

# 15. Podman-Isolated Live IDE, Resource Enforcement & Admin Management Dashboard (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_liveide_and_admin.py"
echo ""

# 16. WPAdmin Problem Creation/Editing, 5-Star Difficulty, Roles, Bans & Embedded PDF Statement (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_problem_admin_and_pdf.py"
echo ""

# 17. Testcase ZIP Uploads (Themis & Codeforces/Polygon), Editing Data UI, File I/O & Live Judging (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_testcase_uploads.py"
echo ""

# 18. Full Organization Subsystem (Directory, Workspace, Join Requests, Quotas, Tags & Admin UI) (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_organizations.py"
echo ""

# 19. Strict 3-Form Brand Allowlist & Native WebP Logo Pipeline Verification (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_brand_and_webp.py"
echo ""

# 20. User Settings (/settings), Custom Script Isolation & Navbar/Page Toggle Cleanup (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_user_settings.py"
echo ""

# 21. Admin Hierarchy, Tier Quotas & Universal Media Library (64-Char IDs, Base URL, Safe Serving) (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_media_and_admin_hierarchy.py"
echo ""

# 22. Security Hardening, Multi-Layer Rate Limiting, 2FA Anti-Replay, SSRF & Chunked File Uploads (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_security_hardening_and_chunk_upload.py"
echo ""

# 23. Responsive Layout, Navbar Single-Line & Anti-Overflow Verification Across Viewports (Port 80)
flush_rate_limits
node "$SCRIPT_DIR/test_responsive_layout.mjs"
echo ""

# 24. Full Contest Subsystem (Hub, Detail View, Access Gating, Submission Limits, Admin Manager) (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_contests_full.py"
echo ""

# 25. User Avatar System (1:1 WebP Pipeline) & Script Injection / CSP Hardening (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_avatar_and_xss_protection.py"
echo ""

# 26. Active Script-Injection Rejection & Web GUI Judge Server Creation/Rotation (Port 80)
flush_rate_limits
python3 "$SCRIPT_DIR/test_script_blocking_and_judge_gui.py"
echo ""

echo "=========================================================="
echo "  ALL VERIFICATION TESTS PASSED SUCCESSFULLY ON PORT 80!  "
echo "=========================================================="
