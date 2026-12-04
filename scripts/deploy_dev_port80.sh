#!/usr/bin/env bash
# Script: deploy_dev_port80.sh
# Description: Legacy entrypoint preserved for compatibility; forwards deployment to Port 7729 (`deploy_port7729.sh`).
set -e

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
echo "[NOTICE] Port 80 has been replaced by Port 7729; invoking deploy_port7729.sh..."
exec "$SCRIPT_DIR/deploy_port7729.sh" "$@"
