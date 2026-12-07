#!/usr/bin/env bash
# Script: deploy_port7729.sh
# Description: Starts the live TYYOJ stack (PostgreSQL, Redis, backend, realtime, media, judge, Nginx :7729).
set -e

TYYOJ_COMPACT_LOG="${TYYOJ_COMPACT_LOG:-0}"
for arg in "$@"; do
    case "$arg" in
        --quiet-log|--compact) TYYOJ_COMPACT_LOG=1 ;;
    esac
done
export TYYOJ_COMPACT_LOG

_run_quietable() {
    local label="$1"
    shift
    if [[ "${TYYOJ_COMPACT_LOG:-0}" = "1" ]]; then
        local tmp_log rc=0
        tmp_log="$(mktemp "${TMPDIR:-/tmp}/tyyoj_deploy_XXXXXX.log")"
        "$@" >"$tmp_log" 2>&1 || rc=$?
        if [[ "$rc" -eq 0 ]]; then
            local lines
            lines="$(wc -l < "$tmp_log")"
            rm -f "$tmp_log"
            echo "[ok] ${label} (${lines} lines)"
        else
            echo "[FAIL] ${label} (rc=${rc})" >&2
            tail -n 60 "$tmp_log" >&2
            rm -f "$tmp_log"
            return "$rc"
        fi
    else
        "$@"
    fi
}

echo "=== TYYOJ DEPLOY PORT 7729 (compact=${TYYOJ_COMPACT_LOG}) ==="
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
SCRIPT_INFRA_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
if [[ -n "${TYYOJ_ROOT:-}" ]]; then
    TYYOJ_ROOT="$(cd -- "$TYYOJ_ROOT" && pwd)"
    INFRA_DIR="${TYYOJ_INFRA_DIR:-$TYYOJ_ROOT/tyyoj-infra}"
else
    INFRA_DIR="${TYYOJ_INFRA_DIR:-$SCRIPT_INFRA_DIR}"
    TYYOJ_ROOT="$(cd -- "$INFRA_DIR/.." && pwd)"
fi
PROJECT_DIR="$TYYOJ_ROOT"

# 1. Ensure unprivileged ingress and required runtime directories
sudo mkdir -p /var/problems /var/media/avatars /var/media/backgrounds /var/cloudflared /tmp/tyyoj_uploads /tmp/tyyoj_nginx_cache
sudo chown -R "${USER}":"${USER}" /var/problems /var/media /var/cloudflared /tmp/tyyoj_uploads /tmp/tyyoj_nginx_cache 2>/dev/null || sudo chmod -R 777 /var/problems /var/media /tmp/tyyoj_uploads /tmp/tyyoj_nginx_cache 2>/dev/null || true
chmod 700 /var/cloudflared 2>/dev/null || true

# 2. Cleanup stale processes on legacy Port 80 and active stack ports (7729, 8000, 3000, 8081, 9999)
echo "Cleaning up any stale processes on ports 80, 7729, 8000, 3000, 8081, 9999..."
sudo nginx -s stop 2>/dev/null || true
pkill -x tyyoj-judge 2>/dev/null || true
pkill -x tyyoj-backend 2>/dev/null || true
pkill -f "node src/server.js" 2>/dev/null || true
sudo fuser -k 80/tcp 2>/dev/null || true
sudo fuser -k 7729/tcp 2>/dev/null || true
fuser -k 7729/tcp 2>/dev/null || true
fuser -k 8000/tcp 2>/dev/null || true
fuser -k 3000/tcp 2>/dev/null || true
fuser -k 8081/tcp 2>/dev/null || true
fuser -k 9999/tcp 2>/dev/null || true
sleep 1

# 3. Ensure PostgreSQL and Redis are active
sudo systemctl start postgresql 2>/dev/null || true
sudo systemctl start redis-server 2>/dev/null || true
export TYYOJ_ENV="development"
export TYYOJ_PORT="7729"
export TYYOJ_API_PORT="8000"
export TYYOJ_BRIDGE_PORT="9999"
export TYYOJ_DATABASE_URL="postgres://tyyoj:tyyoj@localhost:5432/tyyoj"
export TYYOJ_REDIS_URL="redis://127.0.0.1:6379/0"
export TYYOJ_PROBLEMS_DIR="/var/problems"
export TYYOJ_MEDIA_DIR="/var/media"
export TYYOJ_AVATARS_DIR="/var/media/avatars"
export TYYOJ_BACKGROUNDS_DIR="/var/media/backgrounds"
export TYYOJ_UPLOAD_TMP_DIR="/tmp/tyyoj_uploads"
export TYYOJ_CLOUDFLARED_DIR="/var/cloudflared"
export MEDIA_BASE_URL="http://localhost:7729"
if [ "$(id -u)" -eq 0 ]; then
    systemctl enable --now podman.socket >/dev/null 2>&1 || true
    ACTIVE_PODMAN_SOCK="/run/podman/podman.sock"
else
    systemctl --user enable --now podman.socket >/dev/null 2>&1 || true
    ACTIVE_PODMAN_SOCK="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/podman/podman.sock"
fi
export TYYOJ_PODMAN_SOCK="${TYYOJ_PODMAN_SOCK:-$ACTIVE_PODMAN_SOCK}"

# 3b. Ensure localhost/tyyoj-judge:latest exists in the active Podman store
echo "Ensuring localhost/tyyoj-judge:latest exists in active Podman store ($TYYOJ_PODMAN_SOCK)..."
for ALT_IMG in $(podman images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '(^|/|_)tyyoj-judge:latest$' || true); do
    if [ "$ALT_IMG" != "localhost/tyyoj-judge:latest" ]; then
        podman tag "$ALT_IMG" localhost/tyyoj-judge:latest >/dev/null 2>&1 || true
    fi
done
NEED_JUDGE_BUILD=0
if ! podman image exists localhost/tyyoj-judge:latest || [ "${TYYOJ_REBUILD_JUDGE:-0}" = "1" ]; then
    NEED_JUDGE_BUILD=1
elif python3 - "$PROJECT_DIR" <<'PYEOF'
import os, subprocess, sys
root = sys.argv[1]
try:
    ts = int(subprocess.check_output(
        ["podman", "image", "inspect", "localhost/tyyoj-judge:latest", "--format", "{{.Created.Unix}}"],
        text=True,
    ).strip())
except Exception:
    sys.exit(0)
for sub in ("tyyoj-shared", "tyyoj-judge"):
    for dp, dns, fns in os.walk(os.path.join(root, sub)):
        dns[:] = [d for d in dns if d not in (".git", "target", "docs")]
        for fn in fns:
            if fn.endswith((".rs", ".toml", ".lock")) and os.path.getmtime(os.path.join(dp, fn)) > ts:
                sys.exit(0)
sys.exit(1)
PYEOF
then
    NEED_JUDGE_BUILD=1
fi
if [ "$NEED_JUDGE_BUILD" = "1" ]; then
    _run_quietable "Build localhost/tyyoj-judge:latest" podman build -f "$INFRA_DIR/podman/Containerfile.judge" -t localhost/tyyoj-judge:latest "$PROJECT_DIR"
else
    echo "localhost/tyyoj-judge:latest is already up to date with tyyoj-shared & tyyoj-judge sources."
fi
for ALT_IMG in $(podman images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '(^|/|_)tyyoj-judge:latest$' || true); do
    if [ "$ALT_IMG" != "localhost/tyyoj-judge:latest" ]; then
        podman tag "$ALT_IMG" localhost/tyyoj-judge:latest >/dev/null 2>&1 || true
    fi
done
podman image exists localhost/tyyoj-judge:latest

redis-cli --scan --pattern 'tyyoj:rl:*' | xargs -r redis-cli DEL >/dev/null 2>&1 || true
redis-cli --scan --pattern 'tyyoj:lock:*' | xargs -r redis-cli DEL >/dev/null 2>&1 || true
redis-cli --scan --pattern 'tyyoj:cache:*' | xargs -r redis-cli DEL >/dev/null 2>&1 || true

# 4. Start backend (runs SQLx migrations and one-time initial owner bootstrap lock if DB is uninitialized;
#    subsequent starts skip .env/dev owner credential seeding completely once locked)
echo "Starting tyyoj-backend on port 8000 & TCP bridge :9999 (TYYOJ_ENV=$TYYOJ_ENV)..."
cd "$PROJECT_DIR/tyyoj-backend"
if [ -f "$HOME/.cargo/env" ]; then
    # shellcheck disable=SC1091
    source "$HOME/.cargo/env"
fi
BACKEND_BIN="./target/release/tyyoj-backend"
if [ ! -f "$BACKEND_BIN" ]; then
    BACKEND_BIN="./target/debug/tyyoj-backend"
fi
setsid "$BACKEND_BIN" </dev/null > /tmp/tyyoj-backend.log 2>&1 &
sleep 2

# 5. Start realtime
echo "Starting tyyoj-realtime on port 3000..."
cd "$PROJECT_DIR/tyyoj-realtime"
PORT=3000 setsid node src/server.js </dev/null > /tmp/tyyoj-realtime.log 2>&1 &
sleep 1

# 6. Start media
echo "Starting tyyoj-media on port 8081..."
cd "$PROJECT_DIR/tyyoj-media"
PORT=8081 setsid node src/server.js </dev/null > /tmp/tyyoj-media.log 2>&1 &
sleep 1

# 7. Start judge daemon
echo "Starting tyyoj-judge connecting to :9999..."
cd "$PROJECT_DIR/tyyoj-judge"
JUDGE_BIN="./target/release/tyyoj-judge"
if [ ! -f "$JUDGE_BIN" ]; then
    JUDGE_BIN="./target/debug/tyyoj-judge"
fi
setsid "$JUDGE_BIN" </dev/null > /tmp/tyyoj-judge.log 2>&1 &
sleep 1

disown -a 2>/dev/null || true

# 8. Start Nginx on Port 7729
echo "Starting Nginx Reverse Proxy on port 7729 (prefix=$TYYOJ_ROOT)..."
sudo nginx -p "$TYYOJ_ROOT" -c "$INFRA_DIR/nginx.conf"

# 9. Sync enabled Cloudflared restart policy & check auto-startup registration
if podman container exists tyyoj-cloudflared 2>/dev/null; then
    CF_EN="$(psql "$TYYOJ_DATABASE_URL" -Atc "SELECT COALESCE(enabled, false)::text FROM cloudflared_config WHERE id = 1;" 2>/dev/null || echo 'false')"
    if [ "$CF_EN" = "t" ] || [ "$CF_EN" = "true" ]; then
        podman update --restart=unless-stopped tyyoj-cloudflared >/dev/null 2>&1 || true
        if [ "$(podman inspect tyyoj-cloudflared --format '{{.State.Status}}' 2>/dev/null || echo '')" != "running" ]; then
            podman start tyyoj-cloudflared >/dev/null 2>&1 || true
        fi
    fi
fi

if [ -f "${HOME}/.config/systemd/user/tyyoj-stack.service" ]; then
    systemctl --user daemon-reload >/dev/null 2>&1 || true
    echo "[ok] Systemd user auto-startup unit detected (tyyoj-stack.service)"
elif [ -f "/etc/systemd/system/tyyoj-stack.service" ]; then
    sudo -n systemctl daemon-reload >/dev/null 2>&1 || true
    echo "[ok] Systemd system auto-startup unit detected (/etc/systemd/system/tyyoj-stack.service)"
else
    echo "Tip: Run '$INFRA_DIR/scripts/install_autostart.sh' to enable full-system auto-startup on reboot."
fi

echo "=== TYYOJ PORT 7729 DEPLOYMENT SUCCESSFUL ==="
echo "Live URLs ready for browser testing:"
echo "  - Web App:      http://localhost:7729/"
echo "  - Docs Site:    http://localhost:7729/docs/"
echo "  - REST API:     http://localhost:7729/api/v2/problems"
echo "  - Health Check: http://localhost:7729/api/health"
echo "  - Real-time:    http://localhost:7729/socket.io/"
echo "  - Logo Asset:   http://localhost:7729/logo.webp"
