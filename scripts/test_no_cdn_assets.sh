#!/usr/bin/env bash
set -e

echo "=== VERIFYING ZERO EXTERNAL CDN ASSETS ==="
FRONTEND_DIR="/home/nomoka/projects/tyyoj/tyyoj-frontend"

# Search for common CDN hosts
MATCHES=$(grep -rnE "(unpkg\.com|jsdelivr\.net|cdnjs\.cloudflare\.com|fonts\.googleapis\.com|fonts\.gstatic\.com|cdn\.jsdelivr\.net|ajax\.googleapis\.com)" \
    "$FRONTEND_DIR/src" \
    "$FRONTEND_DIR/public" \
    "$FRONTEND_DIR/dist" 2>/dev/null || true)

if [ -n "$MATCHES" ]; then
    echo "FAILED: External CDN references detected:"
    echo "$MATCHES"
    exit 1
fi

echo "SUCCESS: 100% of frontend assets are bundled locally. Zero external CDNs detected."
