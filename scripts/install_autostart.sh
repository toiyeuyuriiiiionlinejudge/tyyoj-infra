#!/usr/bin/env bash
# Script: install_autostart.sh
# Description: Installs and enables systemd auto-startup (tyyoj-stack.service) for Rootless Podman
#              (--user + loginctl enable-linger, default) or system-wide (/etc/systemd/system/).
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_INFRA_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
TEMPLATE_FILE="$SCRIPT_INFRA_DIR/systemd/tyyoj-stack.service.in"

TARGET_SCOPE=""
AUTOSTART_MODE="auto"
ROOT_ARG=""
DRY_RUN=0
ENABLE_NOW=0

usage() {
  cat <<'EOF'
Usage: install_autostart.sh [--user | --system] [--mode auto|prod|dev] [--root-dir <path>] [--start] [--dry-run]

Options:
  --user             Install rootless user unit (~/.config/systemd/user/tyyoj-stack.service) + enable linger
  --system           Install system-wide unit (/etc/systemd/system/tyyoj-stack.service)
  --mode <mode>      Deployment topology: auto (default), prod (podman-compose.prod.yml), dev (deploy_port7729.sh)
  --root-dir <path>  Override workspace root path TYYOJ_ROOT (default: auto-detected parent of tyyoj-infra)
  --start            Also start tyyoj-stack.service immediately after enabling
  --dry-run          Render unit & validate syntax without modifying system configuration
  -h, --help         Show this help message
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --user) TARGET_SCOPE="user"; shift ;;
    --system) TARGET_SCOPE="system"; shift ;;
    --mode)
      [[ $# -ge 2 ]] || { echo "ERROR: --mode requires an argument" >&2; exit 1; }
      AUTOSTART_MODE="$2"; shift 2 ;;
    --root-dir)
      [[ $# -ge 2 ]] || { echo "ERROR: --root-dir requires an argument" >&2; exit 1; }
      ROOT_ARG="$2"; shift 2 ;;
    --root-dir=*)
      ROOT_ARG="${1#--root-dir=}"; shift ;;
    --start|--enable-now) ENABLE_NOW=1; shift ;;
    --dry-run) DRY_RUN=1; shift ;;
    -h|--help) usage; exit 0 ;;
    *) echo "Unknown option: $1" >&2; usage; exit 1 ;;
  esac
done

normalize_abs_path() {
  python3 -c 'import os, sys; print(os.path.abspath(sys.argv[1]))' "$1"
}

if [[ -n "$ROOT_ARG" ]]; then
  TYYOJ_ROOT="$(normalize_abs_path "$ROOT_ARG")"
  INFRA_DIR="${TYYOJ_ROOT}/tyyoj-infra"
elif [[ -n "${TYYOJ_ROOT:-}" ]]; then
  TYYOJ_ROOT="$(normalize_abs_path "$TYYOJ_ROOT")"
  INFRA_DIR="${TYYOJ_INFRA_DIR:-${TYYOJ_ROOT}/tyyoj-infra}"
else
  INFRA_DIR="${TYYOJ_INFRA_DIR:-$SCRIPT_INFRA_DIR}"
  TYYOJ_ROOT="$(cd -- "$INFRA_DIR/.." && pwd)"
fi
PROJECT_DIR="$TYYOJ_ROOT"

if [[ "$DRY_RUN" -eq 0 ]] && [[ ! -d "$INFRA_DIR" ]]; then
  echo "ERROR: Expected tyyoj-infra directory not found under workspace root: $INFRA_DIR" >&2
  exit 1
fi

case "$AUTOSTART_MODE" in
  auto|prod|dev) ;;
  *) echo "ERROR: Invalid --mode '$AUTOSTART_MODE' (expected auto, prod, or dev)." >&2; exit 1 ;;
esac

if [[ -z "$TARGET_SCOPE" ]]; then
  if [[ "$(id -u)" -eq 0 ]]; then
    TARGET_SCOPE="system"
  else
    TARGET_SCOPE="user"
  fi
fi

TARGET_USER="${TYYOJ_USER:-${SUDO_USER:-${USER:-$(id -un)}}}"
TARGET_HOME="$(eval echo "~${TARGET_USER}")"
TARGET_UID="$(id -u "$TARGET_USER")"
NODE_BIN_DIR="$(dirname "$(command -v node 2>/dev/null || echo /usr/local/bin/node)")"

if [[ "$TARGET_SCOPE" == "user" ]]; then
  SERVICE_HOME="%h"
  CARGO_BIN_EXPR="%h/.cargo/bin"
  NODE_BIN_EXPR="${NODE_BIN_DIR/#$TARGET_HOME/%h}"
  PODMAN_SOCK="%t/podman/podman.sock"
  UNIT_WANTS_LINE="Wants=podman.socket"
  UNIT_AFTER_LINE="After=podman.socket default.target"
  WANTED_BY="default.target"
  UNIT_DEST="${TARGET_HOME}/.config/systemd/user/tyyoj-stack.service"
  UNIT_DEST_LABEL="~/.config/systemd/user/tyyoj-stack.service"
else
  SERVICE_HOME="/root"
  CARGO_BIN_EXPR="${TARGET_HOME}/.cargo/bin"
  NODE_BIN_EXPR="${NODE_BIN_DIR}"
  PODMAN_SOCK="/run/podman/podman.sock"
  UNIT_WANTS_LINE="Wants=network-online.target podman.socket postgresql.service redis-server.service"
  UNIT_AFTER_LINE="After=network-online.target podman.socket postgresql.service redis-server.service"
  WANTED_BY="multi-user.target"
  UNIT_DEST="/etc/systemd/system/tyyoj-stack.service"
  UNIT_DEST_LABEL="/etc/systemd/system/tyyoj-stack.service"
fi

TARGET_PATH="${CARGO_BIN_EXPR}:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
case ":$TARGET_PATH:" in
  *":${NODE_BIN_EXPR}:"*) ;;
  *) TARGET_PATH="${NODE_BIN_EXPR}:${TARGET_PATH}" ;;
esac

PODMAN_ROOTLESS="$(podman info --format '{{.Host.Security.Rootless}}' 2>/dev/null || echo "unknown")"

echo "=== TYYOJ Auto-Startup Installer ==="
echo "  Workspace      : $TYYOJ_ROOT"
echo "  Podman Rootless: $PODMAN_ROOTLESS"
echo "  Target Mode    : $TARGET_SCOPE ($UNIT_DEST_LABEL)"
echo "  Stack Mode     : $AUTOSTART_MODE"
echo "  Target User    : $TARGET_USER (uid=$TARGET_UID)"

render_unit() {
  local dest="$1"
  python3 - "$TEMPLATE_FILE" "$dest" \
    "$UNIT_WANTS_LINE" "$UNIT_AFTER_LINE" "$SERVICE_HOME" "$TARGET_PATH" \
    "$TYYOJ_ROOT" "$INFRA_DIR" "$TARGET_USER" "$AUTOSTART_MODE" "$PODMAN_SOCK" "$WANTED_BY" <<'PYEOF'
import sys

tpl_path, out_path, wants, after, home, path_v, root_dir, infra_dir, user_name, mode, sock, wanted = sys.argv[1:]
with open(tpl_path, "r", encoding="utf-8") as f:
    text = f.read()

repl = {
    "@UNIT_WANTS_LINE@": wants,
    "@UNIT_AFTER_LINE@": after,
    "@TARGET_HOME@": home,
    "@TARGET_PATH@": path_v,
    "@TYYOJ_ROOT@": root_dir,
    "@TYYOJ_INFRA_DIR@": infra_dir,
    "@TYYOJ_USER@": user_name,
    "@AUTOSTART_MODE@": mode,
    "@PODMAN_SOCK@": sock,
    "@WANTED_BY@": wanted,
}
for k, v in repl.items():
    text = text.replace(k, v)

with open(out_path, "w", encoding="utf-8") as f:
    f.write(text)
PYEOF
}

chmod +x "$SCRIPT_INFRA_DIR/scripts/stack_autostart.sh"
if [[ -f "$INFRA_DIR/scripts/stack_autostart.sh" ]]; then
  chmod +x "$INFRA_DIR/scripts/stack_autostart.sh"
fi

TMP_RENDER="$(mktemp /tmp/tyyoj-stack.XXXXXX.service)"
trap 'rm -f "$TMP_RENDER"' EXIT
render_unit "$TMP_RENDER"

if [[ "$DRY_RUN" -eq 1 ]]; then
  echo "--- Rendered unit preview ($TARGET_SCOPE) ---"
  cat "$TMP_RENDER"
  echo "--- Syntax validation ---"
  if command -v systemd-analyze >/dev/null 2>&1; then
    if [[ "$TARGET_SCOPE" == "user" ]]; then
      systemd-analyze --user verify "$TMP_RENDER" 2>&1 || true
    else
      systemd-analyze verify "$TMP_RENDER" 2>&1 || true
    fi
  fi
  echo "DRY-RUN complete: no systemd unit or linger state modified."
  exit 0
fi

if [[ "$TARGET_SCOPE" == "user" ]]; then
  mkdir -p "$(dirname "$UNIT_DEST")"
  install -m 0644 "$TMP_RENDER" "$UNIT_DEST"

  # Enable linger so rootless systemd --user and Podman containers boot before interactive login
  linger_val="$(loginctl show-user "$TARGET_USER" -p Linger --value 2>/dev/null || echo "no")"
  if [[ "$linger_val" != "yes" ]]; then
    if loginctl enable-linger "$TARGET_USER" 2>/dev/null || sudo -n loginctl enable-linger "$TARGET_USER" 2>/dev/null; then
      echo "[ok] Enabled user lingering (loginctl enable-linger $TARGET_USER)."
    else
      echo "WARN: Could not enable linger non-interactively. Run this one-line command:"
      echo "      sudo loginctl enable-linger $TARGET_USER"
    fi
  else
    echo "[ok] User lingering already enabled ($TARGET_USER)."
  fi

  systemctl --user enable --now podman.socket >/dev/null 2>&1 || true
  systemctl --user daemon-reload
  systemctl --user enable tyyoj-stack.service
  echo "[ok] Enabled user service: $(systemctl --user is-enabled tyyoj-stack.service)"

  if command -v systemd-analyze >/dev/null 2>&1; then
    systemd-analyze --user verify "$UNIT_DEST" 2>&1 || true
  fi

  if [[ "$ENABLE_NOW" -eq 1 ]]; then
    systemctl --user restart tyyoj-stack.service
  fi
else
  if [[ "$(id -u)" -eq 0 ]]; then
    install -m 0644 "$TMP_RENDER" "$UNIT_DEST"
    systemctl enable --now podman.socket >/dev/null 2>&1 || true
    systemctl daemon-reload
    systemctl enable tyyoj-stack.service
    echo "[ok] Enabled system service: $(systemctl is-enabled tyyoj-stack.service)"
    if command -v systemd-analyze >/dev/null 2>&1; then
      systemd-analyze verify "$UNIT_DEST" 2>&1 || true
    fi
    if [[ "$ENABLE_NOW" -eq 1 ]]; then
      systemctl restart tyyoj-stack.service
    fi
  elif sudo -n true 2>/dev/null; then
    sudo install -m 0644 "$TMP_RENDER" "$UNIT_DEST"
    sudo systemctl enable --now podman.socket >/dev/null 2>&1 || true
    sudo systemctl daemon-reload
    sudo systemctl enable tyyoj-stack.service
    echo "[ok] Enabled system service: $(sudo systemctl is-enabled tyyoj-stack.service)"
    if command -v systemd-analyze >/dev/null 2>&1; then
      sudo systemd-analyze verify "$UNIT_DEST" 2>&1 || true
    fi
    if [[ "$ENABLE_NOW" -eq 1 ]]; then
      sudo systemctl restart tyyoj-stack.service
    fi
  else
    echo "ERROR: --system installation requires root privileges or passwordless sudo." >&2
    exit 1
  fi
fi

echo "=== Auto-Startup Installation Complete ==="
