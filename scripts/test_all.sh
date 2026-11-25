#!/usr/bin/env bash
set -e

echo "=========================================================="
echo "   TOI YÊU YURI ONLINE JUDGE (TYYOJ) TEST SUITE"
echo "=========================================================="

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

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
python3 "$SCRIPT_DIR/test_auth_and_2fa.py"
echo ""

# 6. Route Security & Privilege Escalation Guards (Port 80)
python3 "$SCRIPT_DIR/test_route_security.py"
echo ""

# 7. Socket.IO & TCP Bridge (Port 80 & :9999)
python3 "$SCRIPT_DIR/test_socketio_and_bridge.py"
echo ""

# 8. Offline LaTeX & KaTeX Rendering (Port 80)
python3 "$SCRIPT_DIR/test_latex_rendering.py"
echo ""

# 9. End-to-End Features, Scoreboard, Elo & Moderation (Port 80)
python3 "$SCRIPT_DIR/test_e2e_features.py"
echo ""

# 10. Security, Error Sanitization & Anti-Fingerprinting (Port 80)
python3 "$SCRIPT_DIR/test_security_and_public_content.py"
echo ""

# 11. SQL Injection Hardening, Password Strength & Auth Form Audit (Port 80)
python3 "$SCRIPT_DIR/test_sqli_and_auth_hardening.py"
echo ""

# 12. Memory Limit Enforcement (MLE), 6-Language Support & Branding Audit (Port 80)
python3 "$SCRIPT_DIR/test_mle_and_languages.py"
echo ""

# 13. Submissions/Status Routes, Role-Based Judge Telemetry, User Profile & Bilingual Support (Port 80)
python3 "$SCRIPT_DIR/test_routes_profile_and_status.py"
echo ""

# 14. Full Bilingual Parity, Content Translations Schema & Management API (Port 80)
python3 "$SCRIPT_DIR/test_bilingual_and_translations.py"
echo ""

# 15. Podman-Isolated Live IDE, Resource Enforcement & Admin Management Dashboard (Port 80)
python3 "$SCRIPT_DIR/test_liveide_and_admin.py"
echo ""

# 16. WPAdmin Problem Creation/Editing, 5-Star Difficulty, Roles, Bans & Embedded PDF Statement (Port 80)
python3 "$SCRIPT_DIR/test_problem_admin_and_pdf.py"
echo ""

# 17. Testcase ZIP Uploads (Themis & Codeforces/Polygon), Editing Data UI, File I/O & Live Judging (Port 80)
python3 "$SCRIPT_DIR/test_testcase_uploads.py"
echo ""

# 18. Full Organization Subsystem (Directory, Workspace, Join Requests, Quotas, Tags & Admin UI) (Port 80)
python3 "$SCRIPT_DIR/test_organizations.py"
echo ""

# 19. Strict 3-Form Brand Allowlist & Native WebP Logo Pipeline Verification (Port 80)
python3 "$SCRIPT_DIR/test_brand_and_webp.py"
echo ""

# 20. User Settings (/settings), Custom Script Isolation & Navbar/Page Toggle Cleanup (Port 80)
python3 "$SCRIPT_DIR/test_user_settings.py"
echo ""

echo "=========================================================="
echo "  ALL VERIFICATION TESTS PASSED SUCCESSFULLY ON PORT 80!  "
echo "=========================================================="
