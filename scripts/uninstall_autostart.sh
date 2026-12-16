#!/usr/bin/env bash
# Script: uninstall_autostart.sh
# Description: Cleanly disables and removes tyyoj-stack.service without stopping running
#              services or touching PostgreSQL/Redis/Podman volumes unless --stop is passed.
set -euo pipefail

SCOPE="auto"
STOP_FIRST=0

usage() {
  cat <<'EOF'
Usage: uninstall_autostart.sh [--user | --system | --all] [--stop]

Options:
  --user       Remove only user unit (~/.config/systemd/user/tyyoj-stack.service)
  --system     Remove only system unit (/etc/systemd/system/tyyoj-stack.service)
  --all        Remove both user and system units if present
  --stop       Also stop tyyoj-stack.service before removing (volumes remain intact)
  -h, --help   Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --user) SCOPE="user"; shift ;;
    --system) SCOPE="system"; shift ;;
    --all) SCOPE="all"; shift ;;
    --stop) STOP_FIRST=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

USER_UNIT="${HOME}/.config/systemd/user/tyyoj-stack.service"
SYS_UNIT="/etc/systemd/system/tyyoj-stack.service"

remove_user() {
  if [[ "$STOP_FIRST" -eq 1 ]]; then
    systemctl --user stop tyyoj-stack.service >/dev/null 2>&1 || true
  fi
  if systemctl --user list-unit-files tyyoj-stack.service >/dev/null 2>&1; then
    systemctl --user disable tyyoj-stack.service >/dev/null 2>&1 || true
  fi
  if [[ -f "$USER_UNIT" ]]; then
    rm -f "$USER_UNIT"
    systemctl --user daemon-reload
    echo "[ok] Removed user auto-startup unit: $USER_UNIT"
  else
    echo "[skip] No user unit found at $USER_UNIT"
  fi
}

remove_system() {
  if [[ -f "$SYS_UNIT" ]]; then
    if [[ "$(id -u)" -eq 0 ]]; then
      [[ "$STOP_FIRST" -eq 1 ]] && systemctl stop tyyoj-stack.service >/dev/null 2>&1 || true
      systemctl disable tyyoj-stack.service >/dev/null 2>&1 || true
      rm -f "$SYS_UNIT"
      systemctl daemon-reload
      echo "[ok] Removed system auto-startup unit: $SYS_UNIT"
    elif sudo -n true 2>/dev/null; then
      [[ "$STOP_FIRST" -eq 1 ]] && sudo systemctl stop tyyoj-stack.service >/dev/null 2>&1 || true
      sudo systemctl disable tyyoj-stack.service >/dev/null 2>&1 || true
      sudo rm -f "$SYS_UNIT"
      sudo systemctl daemon-reload
      echo "[ok] Removed system auto-startup unit: $SYS_UNIT"
    else
      echo "ERROR: Removing $SYS_UNIT requires root/sudo privileges." >&2
      exit 1
    fi
  else
    echo "[skip] No system unit found at $SYS_UNIT"
  fi
}

case "$SCOPE" in
  user) remove_user ;;
  system) remove_system ;;
  all) remove_user; remove_system ;;
  auto)
    if [[ -f "$USER_UNIT" ]]; then remove_user; fi
    if [[ -f "$SYS_UNIT" ]]; then remove_system; fi
    if [[ ! -f "$USER_UNIT" && ! -f "$SYS_UNIT" ]]; then
      echo "No installed tyyoj-stack.service unit found in user or system scope."
    fi
    ;;
esac

echo "Database and Podman volumes were NOT modified."
