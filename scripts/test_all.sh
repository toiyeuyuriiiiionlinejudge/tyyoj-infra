#!/usr/bin/env bash
set -e

echo "=========================================================="
echo "   TOI YÊU YURIIIII ONLINE JUDGE (TYYOJ) TEST SUITE"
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

# 6. Socket.IO & TCP Bridge (Port 80 & :9999)
python3 "$SCRIPT_DIR/test_socketio_and_bridge.py"
echo ""

echo "=========================================================="
echo "  ALL VERIFICATION TESTS PASSED SUCCESSFULLY ON PORT 80!  "
echo "=========================================================="
