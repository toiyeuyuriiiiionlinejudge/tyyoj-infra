#!/usr/bin/env bash
# Script: install_systemd_quadlet.sh
# Description: Installs TYYOJ rootless Podman Quadlet service units and reloads systemd user daemons.
set -e

echo "=== Installing TYYOJ Podman Quadlet Units to ~/.config/containers/systemd/ ==="
QUADLET_DEST="$HOME/.config/containers/systemd"
mkdir -p "$QUADLET_DEST"

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cp -f "$SCRIPT_DIR"/*.container "$QUADLET_DEST/" 2>/dev/null || true
cp -f "$SCRIPT_DIR"/*.network "$QUADLET_DEST/" 2>/dev/null || true
cp -f "$SCRIPT_DIR"/*.volume "$QUADLET_DEST/" 2>/dev/null || true

systemctl --user daemon-reload
echo "Quadlet units installed and systemd reloaded."
