#!/usr/bin/env bash
# Script: deploy_prod_podman.sh
# Description: Launches the full production TYYOJ multi-container stack using podman-compose on Port 7729.
set -e

echo "=== TYYOJ DEPLOY PRODUCTION (PODMAN-FIRST, PORT 7729) ==="
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_INFRA_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
if [[ -n "${TYYOJ_ROOT:-}" ]]; then
    TYYOJ_ROOT="$(cd -- "$TYYOJ_ROOT" && pwd)"
    INFRA_DIR="${TYYOJ_INFRA_DIR:-$TYYOJ_ROOT/tyyoj-infra}"
else
    INFRA_DIR="${TYYOJ_INFRA_DIR:-$SCRIPT_INFRA_DIR}"
    TYYOJ_ROOT="$(cd -- "$INFRA_DIR/.." && pwd)"
fi
PODMAN_DIR="$INFRA_DIR/podman"

# 1. Check podman and podman-compose
command -v podman >/dev/null || { echo "ERROR: podman is required"; exit 1; }
command -v podman-compose >/dev/null || { echo "ERROR: podman-compose is required"; exit 1; }

export TYYOJ_ENV="${TYYOJ_ENV:-production}"
export TYYOJ_PORT="${TYYOJ_PORT:-7729}"

# 2. Ensure Podman network matches Cloudflared integration
podman network exists tyyoj-net 2>/dev/null || podman network create tyyoj-net >/dev/null

# 3. Deploy via podman-compose
cd "$PODMAN_DIR"
echo "Launching production stack via podman-compose (TYYOJ_ENV=$TYYOJ_ENV, port=$TYYOJ_PORT)..."
podman-compose up -d

echo "Verifying running containers..."
podman ps --filter "name=tyyoj-"

echo "=== TYYOJ PODMAN PRODUCTION DEPLOYMENT ACTIVE ON http://localhost:7729/ ==="
