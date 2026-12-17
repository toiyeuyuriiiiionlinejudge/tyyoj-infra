#!/usr/bin/env bash
# Script: deploy_prod_port7729.sh
# Description: Validates production env & secrets, builds frontend SPA bundle,
#              provisions podman network/volumes, builds images, runs SQLx migrations
#              and production-only seeding, and starts the hardened stack on Port 7729.
set -euo pipefail

TYYOJ_COMPACT_LOG="${TYYOJ_COMPACT_LOG:-0}"
SKIP_MIGRATE=0
FAST_MODE=0
for arg in "$@"; do
  case "$arg" in
    --quiet-log|--compact) TYYOJ_COMPACT_LOG=1 ;;
    --skip-migrate) SKIP_MIGRATE=1 ;;
    --fast) FAST_MODE=1 ;;
    -h|--help)
      cat <<'EOF'
Usage: deploy_prod_port7729.sh [--skip-migrate] [--fast] [--compact|--quiet-log]

Canonical TYYOJ production build, migration, UID storage sync, and deploy entrypoint (Port 7729).
  --skip-migrate   Skip SQLx --migrate-only and --seed-only (fast code/UI redeploy).
  --fast           Reuse frontend node_modules when package-lock.json hash matches and leverage Podman layer cache.
  --compact        Condense step output logs.
EOF
      exit 0
      ;;
    *)
      echo "Unknown option: $arg" >&2
      exit 2
      ;;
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

bundle_stage=""
_cleanup_deploy_stage() {
  if [[ -n "${bundle_stage:-}" ]]; then
    rm -rf -- "$bundle_stage" 2>/dev/null || true
  fi
}
trap _cleanup_deploy_stage EXIT

source "$SCRIPT_DIR/maintenance_lock.sh"

echo "=== TYYOJ PRODUCTION DEPLOYMENT (PORT 7729, PODMAN-FIRST, compact=${TYYOJ_COMPACT_LOG}, skip_migrate=${SKIP_MIGRATE}, fast=${FAST_MODE}) ==="

# Guard: require & export .env.production
if [[ ! -f "$ENV_FILE" ]]; then
  echo "ERROR: $ENV_FILE not found."
  echo "       Copy .env.production.example to .env.production and fill in real secrets."
  exit 1
fi

eval "$(python3 - "$ENV_FILE" <<'PYEOF'
import pathlib, re, shlex, sys
for line in pathlib.Path(sys.argv[1]).read_text().splitlines():
    s = line.strip()
    if not s or s.startswith("#") or "=" not in s:
        continue
    k, v = s.split("=", 1)
    k = k.strip()
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
        continue
    v = v.strip()
    if len(v) >= 2 and ((v[0] == '"' and v[-1] == '"') or (v[0] == "'" and v[-1] == "'")):
        v = v[1:-1]
    print(f"export {k}={shlex.quote(v)}")
PYEOF
)"

# Support canonical aliases from .env.production alongside legacy names.
export REDIS_PASSWORD="${REDIS_PASSWORD:-${TYYOJ_REDIS_PASSWORD:-}}"
export TYYOJ_REDIS_PASSWORD="${TYYOJ_REDIS_PASSWORD:-${REDIS_PASSWORD:-}}"
export TYYOJ_SESSION_SECRET="${TYYOJ_SESSION_SECRET:-${TYYOJ_JWT_SECRET:-}}"
export TYYOJ_BRIDGE_AUTH_KEY="${TYYOJ_BRIDGE_AUTH_KEY:-${TYYOJ_BRIDGE_SECRET:-}}"
export CAMO_KEY="${CAMO_KEY:-${TYYOJ_CAMO_KEY:-}}"
export INITIAL_OWNER_USERNAME="${INITIAL_OWNER_USERNAME:-${TYYOJ_OWNER_USERNAME:-}}"
export INITIAL_OWNER_EMAIL="${INITIAL_OWNER_EMAIL:-${TYYOJ_OWNER_EMAIL:-}}"
export INITIAL_OWNER_PASSWORD="${INITIAL_OWNER_PASSWORD:-${TYYOJ_OWNER_PASSWORD:-}}"
if [[ -z "${TYYOJ_PUBLIC_BASE_URL:-}" && -n "${TYYOJ_PUBLIC_DOMAIN:-}" ]]; then
  _scheme="${TYYOJ_PUBLIC_SCHEME:-}"
  if [[ -z "$_scheme" ]]; then
    case "${TYYOJ_PUBLIC_DOMAIN}" in
      localhost|localhost:*|127.0.0.1|127.0.0.1:*) _scheme="http" ;;
      *) _scheme="https" ;;
    esac
  fi
  export TYYOJ_PUBLIC_BASE_URL="${_scheme}://${TYYOJ_PUBLIC_DOMAIN}"
fi
if [[ -n "${TYYOJ_PUBLIC_BASE_URL:-}" ]]; then
  export TYYOJ_PUBLIC_URL="${TYYOJ_PUBLIC_URL:-$TYYOJ_PUBLIC_BASE_URL}"
  export MEDIA_BASE_URL="${MEDIA_BASE_URL:-$TYYOJ_PUBLIC_BASE_URL}"
fi

if [[ "${TYYOJ_ENV:-}" != "production" ]]; then
  echo "ERROR: TYYOJ_ENV must be 'production' in .env.production (got: '${TYYOJ_ENV:-unset}')."
  echo "       This script only runs against production data."
  exit 1
fi

# Guard: required secrets & initial owner validation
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

# Toolchain checks
command -v podman         >/dev/null || { echo "ERROR: podman is required"; exit 1; }
command -v podman-compose >/dev/null || { echo "ERROR: podman-compose is required"; exit 1; }
command -v npm            >/dev/null || { echo "ERROR: npm is required to build frontend dist/"; exit 1; }
command -v curl           >/dev/null || { echo "ERROR: curl is required for health verification"; exit 1; }

# Build frontend SPA bundle
bundle_stage="$(mktemp -d "$PROJECT_DIR/.deploy.XXXXXXXX")"
echo "Building frontend SPA bundle (tyyoj-frontend/dist)..."
_build_frontend_dist() (
  cd "$FRONTEND_DIR" || return 1
  local lock_marker="node_modules/.tyyoj-lock.sha256"
  local cur_lock_sha=""
  if [[ -f "package-lock.json" ]]; then
    cur_lock_sha="$(sha256sum package-lock.json | awk '{print $1}')"
  fi
  if [[ "$FAST_MODE" -eq 1 && -d "node_modules" && -n "$cur_lock_sha" && -f "$lock_marker" ]] \
    && [[ "$(cat "$lock_marker" 2>/dev/null || true)" == "$cur_lock_sha" ]]; then
    echo "[fast] node_modules matches package-lock.json; skipping npm ci"
  else
    # Never reuse dependencies installed against a different lockfile.
    npm ci --include=dev || return 1
    if [[ -n "$cur_lock_sha" && -d "node_modules" ]]; then
      printf '%s\n' "$cur_lock_sha" > "$lock_marker"
    fi
  fi
  npm run build -- --outDir "$bundle_stage/dist"
)
_run_quietable "Build tyyoj-frontend/dist" _build_frontend_dist
chmod -R a+rX "$bundle_stage/dist"
echo "[ok] Frontend dist/ bundle ready"

# Podman socket, production network & named volumes (idempotent)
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
export TYYOJ_IDE_NETWORK="${TYYOJ_IDE_NETWORK:-tyyoj-ide-net}"
export TYYOJ_PROD_NETWORK="${TYYOJ_PROD_NETWORK:-tyyoj-net-prod}"
export TYYOJ_JUDGE_IMAGE="${TYYOJ_JUDGE_IMAGE:-localhost/tyyoj-judge:latest}"
export TYYOJ_IDE_RUNNER_IMAGE="${TYYOJ_IDE_RUNNER_IMAGE:-localhost/tyyoj-ide-runner:latest}"
export TYYOJ_HTTP_BIND="${TYYOJ_HTTP_BIND:-127.0.0.1}"
export TYYOJ_HTTP_PORT="${TYYOJ_HTTP_PORT:-7729}"
export TYYOJ_BRIDGE_BIND="${TYYOJ_BRIDGE_BIND:-127.0.0.1}"
export TYYOJ_BRIDGE_PORT="${TYYOJ_BRIDGE_PORT:-9999}"
export REDIS_PASSWORD="${REDIS_PASSWORD:-${TYYOJ_REDIS_PASSWORD:-}}"
echo "[ok] $CLOUDFLARED_NETWORK + $TYYOJ_IDE_NETWORK networks ready"

for vol in pg_data redis_data problems_data media_data avatars_data cloudflared_data; do
  podman volume exists "tyyoj_${vol}" 2>/dev/null || podman volume create "tyyoj_${vol}" >/dev/null
  echo "[ok] volume tyyoj_${vol} ready"
done

export TYYOJ_BACKUP_HOST_DIR="${TYYOJ_BACKUP_HOST_DIR:-$HOME/backups/tyyoj}"
mkdir -p -- "$TYYOJ_BACKUP_HOST_DIR"
chmod 700 "$TYYOJ_BACKUP_HOST_DIR" 2>/dev/null || true
echo "[ok] backup host directory ready: $TYYOJ_BACKUP_HOST_DIR"

# Build images & start postgres + redis
cd "$PODMAN_DIR"
echo "Building production container images..."
_run_quietable "podman-compose prod build" podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml build
_run_quietable "podman build localhost/tyyoj-judge:latest" podman build -f "$PODMAN_DIR/Containerfile.judge" -t localhost/tyyoj-judge:latest "$PROJECT_DIR"
podman image exists localhost/tyyoj-judge:latest || { echo "ERROR: localhost/tyyoj-judge:latest missing after build"; exit 1; }
echo "[ok] Verified localhost/tyyoj-judge:latest in active Podman store"

_run_quietable "podman build localhost/tyyoj-ide-runner:latest" podman build -f "$PODMAN_DIR/Containerfile.ide-runner" -t localhost/tyyoj-ide-runner:latest "$PROJECT_DIR"
podman image exists localhost/tyyoj-ide-runner:latest || { echo "ERROR: localhost/tyyoj-ide-runner:latest missing after build"; exit 1; }
echo "[ok] Verified localhost/tyyoj-ide-runner:latest in active Podman store"

podman image exists localhost/tyyoj-backup:latest || { echo "ERROR: localhost/tyyoj-backup:latest missing after build"; exit 1; }
echo "[ok] Verified localhost/tyyoj-backup:latest in active Podman store"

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

# Sync PostgreSQL 'tyyoj' role password idempotently via local socket (handles existing volumes cleanly)
# and verify real TCP scram-sha-256 auth before running migrations.
printf '%s\n' "$TYYOJ_PG_PASSWORD" | podman exec -i tyyoj-postgres-prod sh -c '
  IFS= read -r pw
  psql -X -v ON_ERROR_STOP=1 -U tyyoj -d postgres -v pw="$pw" >/dev/null <<'\''SQL'\''
ALTER ROLE tyyoj WITH PASSWORD :'\''pw'\'';
SQL
' || {
  echo "ERROR: Failed to synchronize tyyoj PostgreSQL role password via local socket." >&2
  exit 1
}
if ! podman exec -e PGPASSWORD="$TYYOJ_PG_PASSWORD" tyyoj-postgres-prod \
  psql -X -v ON_ERROR_STOP=1 -h 127.0.0.1 -U tyyoj -d tyyoj -Atc "SELECT 1" >/dev/null; then
  echo "ERROR: PostgreSQL TCP scram-sha-256 auth check failed (28P01 guard). Check TYYOJ_PG_PASSWORD / TYYOJ_DATABASE_URL." >&2
  exit 1
fi
echo "[ok] PostgreSQL role password synced and TCP scram-sha-256 auth verified"

mkdir -p -- "$FRONTEND_DIR/dist"
# Run migrations & initial owner/language seed
source "$SCRIPT_DIR/prod_containers.sh"
if [[ "$SKIP_MIGRATE" -eq 1 ]]; then
  echo "[ok] --skip-migrate specified: skipping SQLx migrations and baseline seed"
else
  echo "Running PostgreSQL migrations..."
  _run_quietable "SQLx production migrations" podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml run --rm --no-deps -T tyyoj-backend /app/tyyoj-backend --migrate-only </dev/null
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
  _run_quietable "Production baseline seed" podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml run --rm --no-deps -T tyyoj-backend /app/tyyoj-backend --seed-only </dev/null
  echo "[ok] Production seed complete"
fi

# Start core production stack (preserving all managed 1-to-1 Judge & IDE Runner containers)
echo "Recreating core application containers..."
stop_prod_apps
if [[ -d "$FRONTEND_DIR/dist" ]]; then mv "$FRONTEND_DIR/dist" "$bundle_stage/previous"; fi
mv "$bundle_stage/dist" "$FRONTEND_DIR/dist"
for APP_C in "${prod_apps[@]}"; do
  podman rm --ignore "$APP_C"
done
podman-compose --env-file "$ENV_FILE" -f podman-compose.prod.yml up -d --no-build --no-deps \
  tyyoj-backend tyyoj-realtime tyyoj-media tyyoj-docs tyyoj-backup nginx
check_prod_ports

# Wait for Nginx/Backend health on Port 7729 (0-judge / 0-runner initial state is healthy)
echo "Waiting for health check at $(prod_http_url)/api/v2/health..."
for i in $(seq 1 90); do
  health_body="$(curl -sf "$(prod_http_url)/api/v2/health" 2>/dev/null || true)"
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
)
sys.exit(0 if ok else 1)
PYEOF
  then
    echo "[ok] TYYOJ core production stack healthy after ${i}s"
    break
  fi
  if [[ $i -eq 90 ]]; then
    echo "ERROR: TYYOJ stack did not become healthy within 90s"
    curl -s "$(prod_http_url)/api/v2/health" || true
    echo ""
    podman logs tyyoj-backend-prod 2>/dev/null | tail -30 || true
    podman logs tyyoj-nginx-prod 2>/dev/null | tail -30 || true
    exit 1
  fi
  sleep 1
done

# Give backend startup reconciler time to reconnect configured Judges & IDE Runners if present
for w in $(seq 1 25); do
  hb="$(curl -sf "$(prod_http_url)/api/v2/health" 2>/dev/null || true)"
  if [[ -n "$hb" ]] && python3 - "$hb" <<'PYEOF'
import json, sys
try:
    d = json.loads(sys.argv[1])
except Exception:
    sys.exit(1)
need_j = int(d.get("configured_judges", 0)) > 0 and int(d.get("online_judges", 0)) == 0
need_r = int(d.get("configured_ide_runners", 0)) > 0 and int(d.get("online_ide_runners", 0)) == 0
sys.exit(1 if (need_j or need_r) else 0)
PYEOF
  then
    echo "[ok] Managed workers reconciled: $(printf '%s' "$hb")"
    break
  fi
  sleep 1
done

# Ensure restart policies on core infrastructure, optional Cloudflared sync & autostart status
for c in tyyoj-postgres-prod tyyoj-redis-prod tyyoj-backend-prod tyyoj-realtime-prod tyyoj-media-prod tyyoj-docs-prod tyyoj-backup-prod tyyoj-nginx-prod; do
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

# Final status
echo ""
echo "=== Running TYYOJ production containers ==="
podman ps --filter "name=tyyoj-" --format "table {{.Names}}\t{{.Status}}\t{{.Ports}}"
echo ""
echo "=== TYYOJ PRODUCTION DEPLOYMENT COMPLETE ==="
echo "    Public ingress: $(prod_http_url)/"
echo "    Configure Cloudflared tunnel in Admin -> Cloudflared tab for public HTTPS."
echo ""
