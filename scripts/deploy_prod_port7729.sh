#!/usr/bin/env bash
# Script: deploy_prod_port7729.sh
# Description: Validates production env & secrets, builds frontend SPA bundle,
#              provisions podman network/volumes, builds images, runs SQLx migrations
#              and production-only seeding, and starts the hardened stack on Port 7729.
set -euo pipefail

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
    tmp_log="$(mktemp "${TMPDIR:-/tmp}/tyyoj_prod_XXXXXX.log")"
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
PROJECT_DIR="$TYYOJ_ROOT"
FRONTEND_DIR="$PROJECT_DIR/tyyoj-frontend"
ENV_FILE="$INFRA_DIR/.env.production"

echo "=== TYYOJ PRODUCTION DEPLOYMENT (PORT 7729, PODMAN-FIRST, compact=${TYYOJ_COMPACT_LOG}) ==="

# ── 1. Guard: require & export .env.production ──────────────────────────────
if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: $ENV_FILE not found."
  echo "       Copy .env.production.example to .env.production and fill in real secrets."
  exit 1
fi

set -a
# shellcheck source=/dev/null
source "$ENV_FILE"
set +a

if [[ "${TYYOJ_ENV:-}" != "production" ]]; then
  echo "ERROR: TYYOJ_ENV must be 'production' in .env.production (got: '${TYYOJ_ENV:-unset}')."
  echo "       This script only runs against production data."
  exit 1
fi

# ── 2. Guard: required secrets & initial owner validation ──────────────────
_require_secret() {
  local name="$1" value="$2"
  if [[ -z "$value" || "$value" == *"REPLACE_WITH"* || "$value" == *"CHANGE_ME"* ]]; then
    echo "ERROR: $name is unset or still a placeholder. Set a real secret before deploying."
    exit 1
  fi
}

_require_secret "TYYOJ_SESSION_SECRET"             "${TYYOJ_SESSION_SECRET:-}"
_require_secret "TYYOJ_BRIDGE_AUTH_KEY"            "${TYYOJ_BRIDGE_AUTH_KEY:-}"
_require_secret "TYYOJ_INTERNAL_BROADCAST_SECRET"  "${TYYOJ_INTERNAL_BROADCAST_SECRET:-}"
_require_secret "TYYOJ_CLOUDFLARED_ENCRYPTION_KEY" "${TYYOJ_CLOUDFLARED_ENCRYPTION_KEY:-}"
_require_secret "CAMO_KEY"                         "${CAMO_KEY:-}"
_require_secret "TYYOJ_PG_PASSWORD"                "${TYYOJ_PG_PASSWORD:-}"

if [[ -z "${IDE_RUNNER_SECRET:-}" || "${IDE_RUNNER_SECRET}" == *"REPLACE_WITH"* || "${IDE_RUNNER_SECRET}" == *"CHANGE_ME"* ]]; then
  if command -v openssl >/dev/null 2>&1; then
    GENERATED_IDE_SECRET="$(openssl rand -hex 32)"
  else
    GENERATED_IDE_SECRET="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"
  fi
  python3 - "$ENV_FILE" "$GENERATED_IDE_SECRET" <<'PYEOF'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
lines = p.read_text().splitlines()
out = []
replaced = False
for line in lines:
    if re.match(r'^\s*IDE_RUNNER_SECRET=', line):
        out.append(f"IDE_RUNNER_SECRET={sys.argv[2]}")
        replaced = True
    else:
        out.append(line)
if not replaced:
    out.append(f"IDE_RUNNER_SECRET={sys.argv[2]}")
p.write_text("\n".join(out) + "\n")
PYEOF
  export IDE_RUNNER_SECRET="$GENERATED_IDE_SECRET"
  echo "[ok] Generated missing IDE_RUNNER_SECRET in $ENV_FILE"
fi
export IDE_RUNNER_URL="${IDE_RUNNER_URL:-http://tyyoj-ide-runner:8090}"

# Validate non-empty INITIAL_OWNER_* early if provided; unbootstrapped DB check runs below before --seed-only
if [[ -n "${INITIAL_OWNER_PASSWORD:-}" ]]; then
  if [[ "${INITIAL_OWNER_PASSWORD}" == *"REPLACE_WITH"* || "${INITIAL_OWNER_PASSWORD}" == *"CHANGE_ME"* ]]; then
    echo "ERROR: INITIAL_OWNER_PASSWORD is still a placeholder. Set a strong password or clear INITIAL_OWNER_* after initial setup."
    exit 1
  fi
  if [[ "${INITIAL_OWNER_PASSWORD}" == "admin" || ${#INITIAL_OWNER_PASSWORD} -lt 12 ]]; then
    echo "ERROR: INITIAL_OWNER_PASSWORD must be at least 12 characters and must NOT be 'admin'."
    exit 1
  fi
fi

# ── 3. Toolchain checks ─────────────────────────────────────────────────────
command -v podman         >/dev/null || { echo "ERROR: podman is required"; exit 1; }
command -v podman-compose >/dev/null || { echo "ERROR: podman-compose is required"; exit 1; }
command -v npm            >/dev/null || { echo "ERROR: npm is required to build frontend dist/"; exit 1; }
command -v curl           >/dev/null || { echo "ERROR: curl is required for health verification"; exit 1; }

# ── 4. Build frontend SPA bundle ────────────────────────────────────────────
echo "Building frontend SPA bundle (tyyoj-frontend/dist)..."
_build_frontend_dist() {
  cd "$FRONTEND_DIR"
  if [[ ! -d node_modules ]]; then
    npm ci
  fi
  npm run build
}
_run_quietable "Build tyyoj-frontend/dist" _build_frontend_dist
echo "[ok] Frontend dist/ bundle ready"

# ── 5. Podman socket, production network & named volumes (idempotent) ───────
if [[ "$(id -u)" -eq 0 ]]; then
  systemctl enable --now podman.socket >/dev/null 2>&1 || true
  ACTIVE_PODMAN_SOCK="/run/podman/podman.sock"
else
  systemctl --user enable --now podman.socket >/dev/null 2>&1 || true
  ACTIVE_PODMAN_SOCK="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/podman/podman.sock"
fi
export PODMAN_SOCK="${PODMAN_SOCK:-${TYYOJ_PODMAN_SOCK:-$ACTIVE_PODMAN_SOCK}}"
export TYYOJ_PODMAN_SOCK="${TYYOJ_PODMAN_SOCK:-$PODMAN_SOCK}"
export PODMAN_SOCKET_PATH="${PODMAN_SOCKET_PATH:-/run/podman/podman.sock}"
echo "[ok] Podman socket configured: $PODMAN_SOCK -> $PODMAN_SOCKET_PATH"

podman network exists tyyoj-net-prod 2>/dev/null || podman network create tyyoj-net-prod >/dev/null
podman network exists tyyoj-ide-net 2>/dev/null || podman network create --internal tyyoj-ide-net >/dev/null
DETECTED_CF_NET=""
if podman container exists tyyoj-nginx-prod 2>/dev/null; then
  DETECTED_CF_NET="$(podman inspect tyyoj-nginx-prod --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' 2>/dev/null | awk '{print $1}')"
fi
export CLOUDFLARED_NETWORK="${CLOUDFLARED_NETWORK:-${DETECTED_CF_NET:-tyyoj-net-prod}}"
export TYYOJ_CLOUDFLARED_NETWORK="${TYYOJ_CLOUDFLARED_NETWORK:-$CLOUDFLARED_NETWORK}"
echo "[ok] $CLOUDFLARED_NETWORK network ready"

for vol in pg_data redis_data problems_data media_data avatars_data cloudflared_data; do
  podman volume exists "tyyoj_${vol}" 2>/dev/null || podman volume create "tyyoj_${vol}" >/dev/null
  echo "[ok] volume tyyoj_${vol} ready"
done

# ── 6. Build images & start postgres + redis ────────────────────────────────
cd "$PODMAN_DIR"
echo "Building production container images..."
_run_quietable "podman-compose prod build" podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml build
_run_quietable "podman build localhost/tyyoj-judge:latest" podman build -f "$PODMAN_DIR/Containerfile.judge" -t localhost/tyyoj-judge:latest "$PROJECT_DIR"
for ALT_IMG in $(podman images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '(^|/|_)tyyoj-judge:latest$' || true); do
  if [[ "$ALT_IMG" != "localhost/tyyoj-judge:latest" ]]; then
    podman tag "$ALT_IMG" localhost/tyyoj-judge:latest >/dev/null 2>&1 || true
  fi
done
podman image exists localhost/tyyoj-judge:latest || { echo "ERROR: localhost/tyyoj-judge:latest missing after build"; exit 1; }
echo "[ok] Verified localhost/tyyoj-judge:latest in active Podman store"

_run_quietable "podman build localhost/tyyoj-ide-runner:latest" podman build -f "$PODMAN_DIR/Containerfile.ide-runner" -t localhost/tyyoj-ide-runner:latest "$PROJECT_DIR"
for ALT_IMG in $(podman images --format '{{.Repository}}:{{.Tag}}' 2>/dev/null | grep -E '(^|/|_)tyyoj-ide-runner:latest$' || true); do
  if [[ "$ALT_IMG" != "localhost/tyyoj-ide-runner:latest" ]]; then
    podman tag "$ALT_IMG" localhost/tyyoj-ide-runner:latest >/dev/null 2>&1 || true
  fi
done
podman image exists localhost/tyyoj-ide-runner:latest || { echo "ERROR: localhost/tyyoj-ide-runner:latest missing after build"; exit 1; }
echo "[ok] Verified localhost/tyyoj-ide-runner:latest in active Podman store"

echo "Starting infrastructure containers (postgres, redis)..."
if podman container exists tyyoj-postgres-prod 2>/dev/null && podman container exists tyyoj-redis-prod 2>/dev/null; then
  podman start tyyoj-postgres-prod tyyoj-redis-prod >/dev/null 2>&1 || true
else
  podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml up -d --no-build --no-recreate postgres redis
fi

echo "Waiting for tyyoj-postgres-prod to be healthy..."
for i in $(seq 1 60); do
  if podman exec tyyoj-postgres-prod pg_isready -U tyyoj -d tyyoj -q 2>/dev/null; then
    echo "[ok] postgres healthy after ${i}s"
    break
  fi
  if [[ $i -eq 60 ]]; then
    echo "ERROR: tyyoj-postgres-prod did not become healthy within 60s"
    exit 1
  fi
  sleep 1
done

# ── 7. Run migrations & production-only initial owner/language seed ─────────
echo "Running PostgreSQL migrations..."
_run_quietable "SQLx production migrations" podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml run --rm --no-deps tyyoj-backend /app/tyyoj-backend --migrate-only
echo "[ok] Migrations complete"

# Strictly one-time .env owner bootstrap check: required ONLY on a brand-new uninitialized DB
OWNER_BOOTSTRAPPED="$(podman exec tyyoj-postgres-prod psql -U tyyoj -d tyyoj -Atc \
  "SELECT CASE WHEN EXISTS(SELECT 1 FROM misc_config WHERE key='initial_owner_bootstrapped' AND value='true') OR EXISTS(SELECT 1 FROM users WHERE admin_tier='owner') THEN '1' ELSE '0' END;" 2>/dev/null || echo '0')"
if [[ "$OWNER_BOOTSTRAPPED" == "1" ]]; then
  echo "[ok] Initial owner already bootstrapped — skipping .env INITIAL_OWNER_* requirement (safe to clear from .env.production)"
else
  _require_secret "INITIAL_OWNER_USERNAME" "${INITIAL_OWNER_USERNAME:-}"
  _require_secret "INITIAL_OWNER_EMAIL"    "${INITIAL_OWNER_EMAIL:-}"
  _require_secret "INITIAL_OWNER_PASSWORD" "${INITIAL_OWNER_PASSWORD:-}"
  if [[ "${INITIAL_OWNER_PASSWORD}" == "admin" || ${#INITIAL_OWNER_PASSWORD} -lt 12 ]]; then
    echo "ERROR: INITIAL_OWNER_PASSWORD must be at least 12 characters and must NOT be 'admin'."
    exit 1
  fi
fi

echo "Seeding production owner account & baseline languages (one-time owner bootstrap)..."
_run_quietable "Production baseline seed" podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml run --rm --no-deps tyyoj-backend /app/tyyoj-backend --seed-only
echo "[ok] Production seed complete"

# ── 8. Start full production stack ──────────────────────────────────────────
echo "Removing stale orphan judge containers (if any) and recreating application containers..."
for ORPHAN_J in $(podman ps -a --format '{{.Names}}' 2>/dev/null | grep -E '^tyyoj-judge-tyyoj-judge-' || true); do
  podman rm -f -t 2 "$ORPHAN_J" >/dev/null 2>&1 || true
done
for APP_C in tyyoj-nginx-prod tyyoj-judge-prod tyyoj-ide-runner-prod tyyoj-realtime-prod tyyoj-media-prod tyyoj-docs-prod tyyoj-backend-prod; do
  if podman container exists "$APP_C" 2>/dev/null; then
    podman rm -f -t 3 "$APP_C" >/dev/null
  fi
done
podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml up -d --no-build --no-deps \
  tyyoj-ide-runner tyyoj-backend tyyoj-judge tyyoj-realtime tyyoj-media tyyoj-docs nginx

# ── 9. Wait for Nginx/Backend health & online judge on Port 7729 ──────────
echo "Waiting for health check at http://localhost:7729/api/v2/health..."
for i in $(seq 1 90); do
  health_body="$(curl -sf "http://localhost:7729/api/v2/health" 2>/dev/null || true)"
  if [[ -n "$health_body" ]] && python3 - "$health_body" <<'PYEOF'
import json, sys
try:
    data = json.loads(sys.argv[1])
except Exception:
    sys.exit(1)
ok = (
    data.get("status") == "ok"
    and data.get("environment") == "production"
    and data.get("database") == "up"
    and data.get("redis") == "up"
    and data.get("ide_runner") == "up"
    and int(data.get("online_judges", 0)) >= 1
)
sys.exit(0 if ok else 1)
PYEOF
  then
    echo "[ok] TYYOJ production stack & judge healthy after ${i}s"
    break
  fi
  if [[ $i -eq 90 ]]; then
    echo "ERROR: TYYOJ stack did not become healthy with online_judges >= 1 within 90s"
    curl -s "http://localhost:7729/api/v2/health" || true
    echo ""
    podman logs tyyoj-backend-prod 2>/dev/null | tail -30 || true
    podman logs tyyoj-judge-prod 2>/dev/null | tail -30 || true
    podman logs tyyoj-nginx-prod 2>/dev/null | tail -30 || true
    exit 1
  fi
  sleep 1
done

# ── 10. Ensure restart policies, optional Cloudflared sync & autostart status
for c in tyyoj-postgres-prod tyyoj-redis-prod tyyoj-ide-runner-prod tyyoj-backend-prod tyyoj-judge-prod tyyoj-realtime-prod tyyoj-media-prod tyyoj-docs-prod tyyoj-nginx-prod; do
  podman update --restart=unless-stopped "$c" >/dev/null 2>&1 || true
done

if podman container exists tyyoj-cloudflared 2>/dev/null; then
  CF_EN="$(podman exec tyyoj-postgres-prod psql -U tyyoj -d tyyoj -Atc \
    "SELECT COALESCE(enabled, false)::text FROM cloudflared_config WHERE id = 1;" 2>/dev/null || echo 'false')"
  if [[ "$CF_EN" == "t" || "$CF_EN" == "true" ]]; then
    NGINX_NET="$(podman inspect tyyoj-nginx-prod --format '{{range $k,$v := .NetworkSettings.Networks}}{{$k}} {{end}}' 2>/dev/null | awk '{print $1}')"
    if [[ -n "$NGINX_NET" ]]; then
      podman network connect "$NGINX_NET" tyyoj-cloudflared >/dev/null 2>&1 || true
    fi
    podman update --restart=unless-stopped tyyoj-cloudflared >/dev/null 2>&1 || true
    if [[ "$(podman inspect tyyoj-cloudflared --format '{{.State.Status}}' 2>/dev/null || echo '')" != "running" ]]; then
      podman start tyyoj-cloudflared >/dev/null 2>&1 || true
    fi
  fi
fi

if [[ -f "${HOME}/.config/systemd/user/tyyoj-stack.service" ]]; then
  systemctl --user daemon-reload >/dev/null 2>&1 || true
  echo "[ok] Auto-startup user unit synced: ${HOME}/.config/systemd/user/tyyoj-stack.service"
elif [[ -f "/etc/systemd/system/tyyoj-stack.service" ]]; then
  sudo -n systemctl daemon-reload >/dev/null 2>&1 || true
  echo "[ok] Auto-startup system unit synced: /etc/systemd/system/tyyoj-stack.service"
else
  echo "Tip: Run '$SCRIPT_DIR/install_autostart.sh --mode prod' to enable full-system auto-startup on reboot."
fi

# ── 11. Final status ────────────────────────────────────────────────────────
echo ""
echo "=== Running TYYOJ production containers ==="
podman ps --filter "name=tyyoj-" --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
echo ""
echo "=== TYYOJ PRODUCTION DEPLOYMENT COMPLETE ==="
echo "    Public ingress: http://localhost:7729/"
echo "    Configure Cloudflared tunnel in Admin -> Cloudflared tab for public HTTPS."
echo ""
