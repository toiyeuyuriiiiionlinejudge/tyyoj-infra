#!/usr/bin/env bash
# Script: install_systemd_quadlet.sh
# Description: Renders and installs TYYOJ rootless Podman Quadlet service units and reloads systemd user daemons.
set -euo pipefail

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_INFRA_DIR="$(cd -- "$SCRIPT_DIR/../.." && pwd)"

ROOT_ARG=""
DRY_RUN=0
while [[ $# -gt 0 ]]; do
    case "$1" in
        --root-dir)
            [[ $# -ge 2 ]] || { echo "ERROR: --root-dir requires an argument" >&2; exit 1; }
            ROOT_ARG="$2"; shift 2 ;;
        --root-dir=*)
            ROOT_ARG="${1#--root-dir=}"; shift ;;
        --dry-run)
            DRY_RUN=1; shift ;;
        -h|--help)
            echo "Usage: $0 [--root-dir <path>] [--dry-run]"
            exit 0 ;;
        *)
            echo "Unknown option: $1" >&2; exit 1 ;;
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
TARGET_USER="${TYYOJ_USER:-${SUDO_USER:-${USER:-$(id -un)}}}"

echo "=== Installing TYYOJ Podman Quadlet Units (TYYOJ_ROOT=$TYYOJ_ROOT) ==="
QUADLET_DEST="$HOME/.config/containers/systemd"
ENV_DEST="$HOME/.config/tyyoj/prod.env"
[[ "$DRY_RUN" -eq 0 ]] && mkdir -p "$QUADLET_DEST" "$HOME/.config/tyyoj"

render_quadlet_tpl() {
    local tpl="$1"
    local out="$2"
    python3 - "$tpl" "$out" "$TYYOJ_ROOT" "$INFRA_DIR" "$TARGET_USER" <<'PYEOF'
import sys

tpl_path, out_path, root_dir, infra_dir, user_name = sys.argv[1:]
with open(tpl_path, "r", encoding="utf-8") as f:
    txt = f.read()
for k, v in {
    "@TYYOJ_ROOT@": root_dir,
    "@TYYOJ_INFRA_DIR@": infra_dir,
    "@TYYOJ_USER@": user_name,
}.items():
    txt = txt.replace(k, v)
with open(out_path, "w", encoding="utf-8") as f:
    f.write(txt)
PYEOF
}

if [[ "$DRY_RUN" -eq 1 ]]; then
    for tpl in "$SCRIPT_DIR"/*.container.in; do
        [[ -f "$tpl" ]] || continue
        TMP_Q="$(mktemp)"
        render_quadlet_tpl "$tpl" "$TMP_Q"
        echo "--- $(basename "${tpl%.in}") ---"
        cat "$TMP_Q"
        rm -f "$TMP_Q"
    done
    echo "DRY-RUN complete."
    exit 0
fi

cp -f "$SCRIPT_DIR"/*.container "$QUADLET_DEST/" 2>/dev/null || true
cp -f "$SCRIPT_DIR"/*.network "$QUADLET_DEST/" 2>/dev/null || true
cp -f "$SCRIPT_DIR"/*.volume "$QUADLET_DEST/" 2>/dev/null || true
for tpl in "$SCRIPT_DIR"/*.container.in; do
    [[ -f "$tpl" ]] || continue
    render_quadlet_tpl "$tpl" "$QUADLET_DEST/$(basename "${tpl%.in}")"
done

if [[ ! -f "$ENV_DEST" ]]; then
    echo "NOTE: $ENV_DEST does not exist yet."
    echo "      Copy tyyoj-infra/.env.production.example to $ENV_DEST and populate real secrets before starting units."
fi

systemctl --user daemon-reload
echo "Quadlet units installed and systemd reloaded."
