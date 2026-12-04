#!/usr/bin/env bash
# Script: test_no_cdn_assets.sh
# Description: Verifies frontend sources, dist bundles, and offline docs assets are 100% self-hosted with zero external CDNs.
set -e

echo "=== VERIFYING ZERO EXTERNAL CDN ASSETS ==="
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
INFRA_DIR="${TYYOJ_INFRA_DIR:-$(cd -- "$SCRIPT_DIR/.." && pwd)}"
TYYOJ_ROOT="${TYYOJ_ROOT:-$(cd -- "$INFRA_DIR/.." && pwd)}"
FRONTEND_DIR="$TYYOJ_ROOT/tyyoj-frontend"
DOCS_DIR="$TYYOJ_ROOT/tyyoj-docs/docs"

# Search for common CDN hosts across frontend and offline docs assets
MATCHES=$(grep -rnE "(unpkg\.com|jsdelivr\.net|cdnjs\.cloudflare\.com|fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net|ajax\.googleapis\.com)" \
    "$FRONTEND_DIR/src" \
    "$FRONTEND_DIR/public" \
    "$FRONTEND_DIR/dist" \
    "$DOCS_DIR/index.html" \
    "$DOCS_DIR/docsify-init.js" \
    "$DOCS_DIR/vendor" 2>/dev/null || true)

if [ -n "$MATCHES" ]; then
    echo "FAILED: External CDN references detected:"
    echo "$MATCHES"
    exit 1
fi

echo "SUCCESS: 100% of frontend and docs assets are bundled locally. Zero external CDNs detected."
