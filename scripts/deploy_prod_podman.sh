#!/usr/bin/env bash
# Script: deploy_prod_podman.sh
# Description: Launches the full production TYYOJ multi-container stack using podman-compose.
set -e

echo "=== TYYOJ DEPLOY PRODUCTION (PODMAN-FIRST) ==="
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PODMAN_DIR="$SCRIPT_DIR/../podman"

# 1. Check podman and podman-compose
command -v podman >/dev/null || { echo "ERROR: podman is required"; exit 1; }
command -v podman-compose >/dev/null || { echo "ERROR: podman-compose is required"; exit 1; }

# 2. Deploy via podman-compose
cd "$PODMAN_DIR"
echo "Launching production stack via podman-compose..."
podman-compose up -d

echo "Verifying running containers..."
podman ps --filter "name=tyyoj-"

echo "=== TYYOJ PODMAN PRODUCTION DEPLOYMENT ACTIVE ==="
